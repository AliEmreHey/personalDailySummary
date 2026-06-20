"""LLM importance scoring for stored tweets.

Provider-agnostic: a ``Scorer`` turns a tweet's text into a ``Verdict``. The
DeepSeek implementation talks to DeepSeek's OpenAI-compatible API. Nothing else
in the app imports the ``openai`` SDK, so swapping providers means adding one
more ``Scorer`` - the CLI and storage do not change.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from typing import Any, Protocol

from pydantic import BaseModel, Field, ValidationError

from tweetscan.config import Settings, get_settings

log = logging.getLogger(__name__)

# JSON Schema describing a Verdict, for providers that support enforced
# structured output (e.g. the Claude CLI --json-schema flag).
VERDICT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "score": {"type": "integer", "minimum": 0, "maximum": 10},
        "worth_reading": {"type": "boolean"},
        "reason": {"type": "string"},
        "category": {"type": "string"},
    },
    "required": ["score", "worth_reading", "reason", "category"],
    "additionalProperties": False,
}


class MissingApiKey(RuntimeError):
    """Raised when scoring is attempted without a configured API key."""


class ScoringError(RuntimeError):
    """Raised when model output cannot be parsed into a valid Verdict."""


class Verdict(BaseModel):
    """The model's judgement of one tweet."""

    score: int = Field(ge=0, le=10, description="Importance 0 (noise) - 10 (must-read).")
    worth_reading: bool
    reason: str
    category: str


class Scorer(Protocol):
    """Anything that can score a tweet's text against a rubric.

    ``criteria`` is passed per call so different accounts (finance, football, ...)
    can be judged by different rubrics. ``model`` labels the provider.
    """

    model: str

    def score_text(self, text: str, criteria: str) -> Verdict: ...


def resolve_criteria(account: str, settings: Settings | None = None) -> str:
    """Return the importance rubric for an account.

    Uses ``criteria_overrides[account]`` if present, else ``importance_criteria``.
    """
    settings = settings or get_settings()
    return settings.criteria_overrides.get(account, settings.importance_criteria)


_SYSTEM_TEMPLATE = (
    "{criteria}\n\n"
    "Return ONLY a JSON object with these keys: "
    '"score" (integer 0-10), "worth_reading" (boolean), '
    '"reason" (string, at most ~200 chars), '
    '"category" (short lowercase label such as markets, crypto, politics, '
    "macro, tech, other). Output nothing but the JSON object."
)


def _verdict_from_text(content: str, source: str) -> Verdict:
    """Parse a Verdict from model text, tolerating surrounding prose/fences."""
    content = (content or "").strip()
    try:
        return Verdict.model_validate(json.loads(content))
    except (json.JSONDecodeError, ValidationError):
        match = re.search(r"\{.*\}", content, re.DOTALL)
        if match:
            try:
                return Verdict.model_validate(json.loads(match.group(0)))
            except (json.JSONDecodeError, ValidationError) as e:
                raise ScoringError(f"bad {source} output: {e}; raw={content[:200]!r}") from e
        raise ScoringError(f"bad {source} output: no JSON found; raw={content[:200]!r}")


class DeepSeekScorer:
    """Scores tweets via DeepSeek's OpenAI-compatible chat completions API."""

    def __init__(self, settings: Settings | None = None) -> None:
        settings = settings or get_settings()
        if not settings.deepseek_api_key:
            raise MissingApiKey(
                "DEEPSEEK_API_KEY is not set. Add it to .env before scoring."
            )
        # Imported here so the openai SDK loads only when scoring is actually used.
        from openai import OpenAI

        self.model = settings.deepseek_model
        self._client = OpenAI(
            api_key=settings.deepseek_api_key,
            base_url=settings.deepseek_base_url,
        )

    def score_text(self, text: str, criteria: str) -> Verdict:
        resp = self._client.chat.completions.create(
            model=self.model,
            messages=[
                {"role": "system", "content": _SYSTEM_TEMPLATE.format(criteria=criteria)},
                {"role": "user", "content": text},
            ],
            response_format={"type": "json_object"},
            temperature=0,
        )
        content = resp.choices[0].message.content or ""
        try:
            return Verdict.model_validate(json.loads(content))
        except (json.JSONDecodeError, ValidationError) as e:
            raise ScoringError(f"bad model output: {e}; raw={content[:200]!r}") from e


class ClaudeCliScorer:
    """Scores tweets by shelling out to the local ``claude`` CLI in print mode.

    Uses the user's Claude subscription (OAuth) - no API key. Output is forced
    to the Verdict shape via the CLI's ``--json-schema`` flag and read from the
    result envelope's ``structured_output`` field.
    """

    def __init__(self, settings: Settings | None = None) -> None:
        settings = settings or get_settings()
        self._bin = settings.claude_cli_path
        self.model = settings.claude_cli_model
        self._timeout = settings.claude_cli_timeout_s
        self._schema = json.dumps(VERDICT_SCHEMA)
        # Run from a neutral dir (no project CLAUDE.md) and strip skills/hooks so
        # the call is as lean as the CLI allows. The CLI still loads its agent
        # harness (~26k tokens/call) - it cannot be made API-lean; use the
        # DeepSeek provider for genuinely cheap/fast scoring.
        self._cwd = str(settings.data_dir)
        settings.data_dir.mkdir(parents=True, exist_ok=True)

    def score_text(self, text: str, criteria: str) -> Verdict:
        cmd = [
            self._bin,
            "-p",
            f"Tweet to score:\n{text}",
            "--system-prompt",
            _SYSTEM_TEMPLATE.format(criteria=criteria),
            "--output-format",
            "json",
            "--json-schema",
            self._schema,
            "--model",
            self.model,
            "--disable-slash-commands",
            "--settings",
            '{"hooks":{}}',
        ]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",  # tweets contain non-Latin text (e.g. Turkish)
                timeout=self._timeout,
                cwd=self._cwd,
            )
        except subprocess.TimeoutExpired as e:
            raise ScoringError(f"claude CLI timed out after {self._timeout}s") from e
        # FileNotFoundError (claude not installed) intentionally propagates -
        # it is a setup error, not a per-tweet failure to skip.

        if proc.returncode != 0:
            raise ScoringError(
                f"claude CLI exited {proc.returncode}: {(proc.stderr or '')[:200]}"
            )
        try:
            envelope = json.loads(proc.stdout)
        except json.JSONDecodeError as e:
            raise ScoringError(f"claude CLI non-JSON output: {(proc.stdout or '')[:200]!r}") from e
        if envelope.get("is_error"):
            raise ScoringError(f"claude CLI reported error: {envelope.get('result')}")

        data = envelope.get("structured_output")
        if data is None:
            raise ScoringError(f"no structured_output in claude CLI result: {str(envelope)[:200]}")
        try:
            return Verdict.model_validate(data)
        except ValidationError as e:
            raise ScoringError(f"invalid verdict from claude CLI: {e}") from e


class CodexCliScorer:
    """Scores tweets via the local ``codex exec`` CLI.

    Uses the user's ChatGPT subscription (OAuth via codex login) - no API key.
    Output is enforced with ``--output-schema`` and read from the file written
    by ``--output-last-message``. Runs read-only and ephemeral. subprocess/CLI
    is isolated to this class.
    """

    def __init__(self, settings: Settings | None = None) -> None:
        settings = settings or get_settings()
        self._bin = settings.codex_cli_path
        self._model_flag = settings.codex_cli_model  # may be None -> codex default
        self.model = settings.codex_cli_model or "codex-cli"
        self._timeout = settings.codex_cli_timeout_s
        self._cwd = str(settings.data_dir)
        settings.data_dir.mkdir(parents=True, exist_ok=True)

    def score_text(self, text: str, criteria: str) -> Verdict:
        prompt = _SYSTEM_TEMPLATE.format(criteria=criteria) + f"\n\nTweet to score:\n{text}"
        with tempfile.TemporaryDirectory() as td:
            schema_path = os.path.join(td, "schema.json")
            out_path = os.path.join(td, "out.json")
            with open(schema_path, "w", encoding="utf-8") as f:
                json.dump(VERDICT_SCHEMA, f)

            # Resolve the binary: on Windows `codex` is a .cmd shim that
            # subprocess won't find from a bare name (PATHEXT is shell-only).
            codex_bin = shutil.which(self._bin) or self._bin
            cmd = [
                codex_bin, "exec",
                "--skip-git-repo-check",
                "--sandbox", "read-only",
                "--ephemeral",
                "--color", "never",
                "--output-schema", schema_path,
                "--output-last-message", out_path,
            ]
            if self._model_flag:
                cmd += ["-m", self._model_flag]
            # Pass the prompt via stdin ("-"), not as an argv: on Windows codex is
            # a .cmd shim run through cmd.exe, which mangles multiline / special
            # chars in command-line arguments.
            cmd.append("-")

            try:
                proc = subprocess.run(
                    cmd,
                    input=prompt,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",  # stdin prompt has non-Latin text (e.g. Turkish)
                    timeout=self._timeout,
                    cwd=self._cwd,
                )
            except subprocess.TimeoutExpired as e:
                raise ScoringError(f"codex CLI timed out after {self._timeout}s") from e
            # FileNotFoundError (codex not installed) intentionally propagates.

            if proc.returncode != 0:
                raise ScoringError(
                    f"codex CLI exited {proc.returncode}: "
                    f"{(proc.stderr or proc.stdout or '')[:200]}"
                )
            try:
                with open(out_path, encoding="utf-8") as f:
                    content = f.read()
            except FileNotFoundError as e:
                raise ScoringError("codex CLI wrote no output message") from e

        return _verdict_from_text(content, "codex CLI")


def build_scorer(settings: Settings | None = None) -> Scorer:
    """Construct the configured scorer based on ``score_provider``."""
    settings = settings or get_settings()
    provider = settings.score_provider.lower()
    if provider == "claude_cli":
        return ClaudeCliScorer(settings)
    if provider == "codex_cli":
        return CodexCliScorer(settings)
    if provider == "deepseek":
        return DeepSeekScorer(settings)
    raise ValueError(
        f"unknown score_provider {settings.score_provider!r} "
        "(use 'claude_cli', 'codex_cli', or 'deepseek')"
    )


def score_with_retry(
    scorer: Scorer, text: str, criteria: str, retries: int = 2, delay: float = 2.0
) -> Verdict:
    """Score one tweet, retrying transient errors (network/API).

    ``ScoringError`` (bad/malformed model output) is NOT retried - it is
    deterministic - and propagates so the caller can skip that tweet. Transient
    errors retry up to ``retries`` times with ``delay`` seconds between attempts;
    the last error propagates if all attempts fail.
    """
    last_error: Exception | None = None
    for attempt in range(retries + 1):
        try:
            return scorer.score_text(text, criteria)
        except ScoringError:
            raise
        except Exception as e:  # noqa: BLE001 - transient; retry then give up
            last_error = e
            if attempt < retries:
                time.sleep(delay)
    assert last_error is not None
    raise last_error


def verdict_record(tweet_id: str, verdict: Verdict, model: str) -> dict[str, Any]:
    """Turn a Verdict into a storage row dict for the verdicts table."""
    return {
        "tweet_id": tweet_id,
        "score": verdict.score,
        "worth_reading": int(verdict.worth_reading),
        "reason": verdict.reason,
        "category": verdict.category,
        "model": model,
        "scored_at": datetime.now(timezone.utc).isoformat(),
    }
