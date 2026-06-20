"""Phase 3 tests: Verdict model, DeepSeek output parsing, and the `score`
command. All offline - the openai SDK is never actually called over the network.
"""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from tweetscan import cli, scoring, storage
from tweetscan.config import Settings
from tweetscan.scoring import Verdict, verdict_record


def _fake_client(content: str):
    """Build a stand-in for openai's client returning a fixed message content."""

    class _Msg:
        def __init__(self) -> None:
            self.content = content

    class _Choice:
        def __init__(self) -> None:
            self.message = _Msg()

    class _Resp:
        def __init__(self) -> None:
            self.choices = [_Choice()]

    class _Completions:
        def create(self, **_kw):
            return _Resp()

    class _Chat:
        completions = _Completions()

    class _Client:
        chat = _Chat()

    return _Client()


def test_verdict_validation() -> None:
    v = Verdict(score=8, worth_reading=True, reason="big news", category="markets")
    assert v.score == 8
    with pytest.raises(ValidationError):
        Verdict(score=99, worth_reading=True, reason="x", category="y")  # >10 rejected


def test_verdict_record() -> None:
    v = Verdict(score=5, worth_reading=False, reason="meh", category="other")
    rec = verdict_record("42", v, "deepseek-v4-flash")
    assert rec["tweet_id"] == "42"
    assert rec["worth_reading"] == 0  # bool -> int for SQLite
    assert rec["model"] == "deepseek-v4-flash"
    assert rec["scored_at"]


def test_build_scorer_deepseek_missing_key() -> None:
    s = Settings(_env_file=None, score_provider="deepseek", deepseek_api_key=None)
    with pytest.raises(scoring.MissingApiKey):
        scoring.build_scorer(s)


def test_build_scorer_dispatch() -> None:
    claude = scoring.build_scorer(Settings(_env_file=None, score_provider="claude_cli"))
    assert isinstance(claude, scoring.ClaudeCliScorer)

    deep = scoring.build_scorer(
        Settings(_env_file=None, score_provider="deepseek", deepseek_api_key="x")
    )
    assert isinstance(deep, scoring.DeepSeekScorer)

    codex = scoring.build_scorer(Settings(_env_file=None, score_provider="codex_cli"))
    assert isinstance(codex, scoring.CodexCliScorer)

    with pytest.raises(ValueError):
        scoring.build_scorer(Settings(_env_file=None, score_provider="bogus"))


def test_resolve_criteria_per_account() -> None:
    s = Settings(_env_file=None)
    football = scoring.resolve_criteria("demarkesports", s)
    finance = scoring.resolve_criteria("Polymarket", s)
    assert "football" in football.lower()  # override used
    assert finance == s.importance_criteria  # fallback to default
    assert football != finance


def test_deepseek_parses_json() -> None:
    s = Settings(_env_file=None, deepseek_api_key="x", deepseek_model="m")
    scorer = scoring.DeepSeekScorer(s)  # constructs client, makes no network call
    scorer._client = _fake_client(
        '{"score": 7, "worth_reading": true, "reason": "r", "category": "markets"}'
    )
    v = scorer.score_text("hello", "rate importance 0-10")
    assert v.score == 7 and v.worth_reading is True and v.category == "markets"


def test_deepseek_bad_output_raises() -> None:
    s = Settings(_env_file=None, deepseek_api_key="x")
    scorer = scoring.DeepSeekScorer(s)
    scorer._client = _fake_client("not json at all")
    with pytest.raises(scoring.ScoringError):
        scorer.score_text("hello", "rate importance 0-10")


def _seed_tweet(db, tweet_id: str = "1", text: str = "hello") -> None:
    conn = storage.connect(db)
    storage.init_db(conn)
    storage.store_tweets(
        conn,
        [{"tweet_id": tweet_id, "account": "a", "text": text, "fetched_at": "t"}],
    )
    conn.close()


def test_cmd_score_offline(monkeypatch, tmp_path) -> None:
    db = tmp_path / "s.db"
    _seed_tweet(db)
    fake_settings = Settings(_env_file=None, db_path=db, deepseek_api_key="x")
    monkeypatch.setattr(cli, "get_settings", lambda: fake_settings)

    class _FakeScorer:
        model = "fake"

        def score_text(self, _text: str, _criteria: str = "") -> Verdict:
            return Verdict(score=9, worth_reading=True, reason="r", category="markets")

    monkeypatch.setattr(scoring, "build_scorer", lambda settings=None: _FakeScorer())

    assert cli.main(["score"]) == cli.EXIT_OK
    conn = storage.connect(db)
    assert storage.count_verdicts(conn) == 1
    conn.close()

    # Re-run: nothing left unscored, still OK, no double-count.
    assert cli.main(["score"]) == cli.EXIT_OK
    conn = storage.connect(db)
    assert storage.count_verdicts(conn) == 1
    conn.close()


def test_cmd_score_rescore(monkeypatch, tmp_path) -> None:
    db = tmp_path / "s.db"
    _seed_tweet(db)
    monkeypatch.setattr(cli, "get_settings", lambda: Settings(_env_file=None, db_path=db))

    scores = iter([3, 8])

    class _FakeScorer:
        model = "fake"

        def score_text(self, _text: str, _criteria: str = "") -> Verdict:
            return Verdict(score=next(scores), worth_reading=True, reason="r", category="c")

    monkeypatch.setattr(scoring, "build_scorer", lambda settings=None: _FakeScorer())

    assert cli.main(["score"]) == cli.EXIT_OK  # initial score = 3
    assert cli.main(["score", "--rescore"]) == cli.EXIT_OK  # overwrite -> 8

    conn = storage.connect(db)
    assert storage.count_verdicts(conn) == 1  # not duplicated
    assert storage.get_scored(conn)[0]["score"] == 8
    conn.close()


def test_cmd_scores_runs(monkeypatch, tmp_path) -> None:
    db = tmp_path / "s.db"
    _seed_tweet(db)
    monkeypatch.setattr(cli, "get_settings", lambda: Settings(_env_file=None, db_path=db))
    # No verdicts yet -> still exits OK.
    assert cli.main(["scores"]) == cli.EXIT_OK


def _seed_tweets(db, items) -> None:
    """items: list of (tweet_id, text)."""
    conn = storage.connect(db)
    storage.init_db(conn)
    storage.store_tweets(
        conn,
        [{"tweet_id": i, "account": "a", "text": t, "fetched_at": "t"} for i, t in items],
    )
    conn.close()


def test_score_with_retry_recovers() -> None:
    n = {"calls": 0}

    class _S:
        model = "x"

        def score_text(self, text, criteria):
            n["calls"] += 1
            if n["calls"] == 1:
                raise RuntimeError("transient")
            return Verdict(score=5, worth_reading=True, reason="r", category="c")

    v = scoring.score_with_retry(_S(), "t", "c", retries=2, delay=0)
    assert v.score == 5 and n["calls"] == 2


def test_score_with_retry_no_retry_on_scoring_error() -> None:
    n = {"calls": 0}

    class _S:
        model = "x"

        def score_text(self, text, criteria):
            n["calls"] += 1
            raise scoring.ScoringError("bad output")

    with pytest.raises(scoring.ScoringError):
        scoring.score_with_retry(_S(), "t", "c", retries=3, delay=0)
    assert n["calls"] == 1  # deterministic error -> not retried


def test_cmd_score_skips_empty_text(monkeypatch, tmp_path) -> None:
    db = tmp_path / "s.db"
    _seed_tweets(db, [("1", "   "), ("2", "real text")])
    monkeypatch.setattr(
        cli, "get_settings", lambda: Settings(_env_file=None, db_path=db, score_retry_delay_s=0)
    )

    class _S:
        model = "fake"

        def score_text(self, text, criteria):
            return Verdict(score=8, worth_reading=True, reason="r", category="c")

    monkeypatch.setattr(scoring, "build_scorer", lambda settings=None: _S())
    assert cli.main(["score"]) == cli.EXIT_OK
    conn = storage.connect(db)
    assert storage.count_verdicts(conn) == 1  # empty one skipped, not scored
    conn.close()


def test_cmd_score_skips_one_bad_tweet(monkeypatch, tmp_path) -> None:
    db = tmp_path / "s.db"
    _seed_tweets(db, [("1", "ok one"), ("2", "bad"), ("3", "ok three")])
    monkeypatch.setattr(
        cli, "get_settings",
        lambda: Settings(_env_file=None, db_path=db, score_retries=0, score_retry_delay_s=0, score_fail_fast=5),
    )

    class _S:
        model = "fake"

        def score_text(self, text, criteria):
            if text == "bad":
                raise scoring.ScoringError("bad output")
            return Verdict(score=7, worth_reading=True, reason="r", category="c")

    monkeypatch.setattr(scoring, "build_scorer", lambda settings=None: _S())
    assert cli.main(["score"]) == cli.EXIT_OK  # one skipped, run still OK
    conn = storage.connect(db)
    assert storage.count_verdicts(conn) == 2
    conn.close()


def test_cmd_score_circuit_breaker(monkeypatch, tmp_path) -> None:
    db = tmp_path / "s.db"
    _seed_tweets(db, [(str(i), f"t{i}") for i in range(5)])
    monkeypatch.setattr(
        cli, "get_settings",
        lambda: Settings(_env_file=None, db_path=db, score_retries=0, score_retry_delay_s=0, score_fail_fast=2),
    )

    class _S:
        model = "fake"

        def score_text(self, text, criteria):
            raise RuntimeError("provider down")

    monkeypatch.setattr(scoring, "build_scorer", lambda settings=None: _S())
    assert cli.main(["score"]) == cli.EXIT_ERROR  # aborts after 2 consecutive failures
    conn = storage.connect(db)
    assert storage.count_verdicts(conn) == 0
    conn.close()


def test_cmd_score_missing_key(monkeypatch, tmp_path) -> None:
    db = tmp_path / "s.db"
    _seed_tweet(db)
    fake_settings = Settings(
        _env_file=None, db_path=db, score_provider="deepseek", deepseek_api_key=None
    )
    monkeypatch.setattr(cli, "get_settings", lambda: fake_settings)
    assert cli.main(["score"]) == cli.EXIT_NO_API_KEY


def test_cmd_score_unknown_provider(monkeypatch, tmp_path) -> None:
    db = tmp_path / "s.db"
    _seed_tweet(db)
    monkeypatch.setattr(
        cli, "get_settings", lambda: Settings(_env_file=None, db_path=db, score_provider="bogus")
    )
    assert cli.main(["score"]) == cli.EXIT_CONFIG


def test_main_reports_config_error(monkeypatch) -> None:
    # Build a real pydantic ValidationError and have get_settings raise it.
    from pydantic import BaseModel

    class _M(BaseModel):
        x: int

    try:
        _M(x="not-an-int")
        raise AssertionError("expected ValidationError")
    except ValidationError as ve:
        err = ve

    def _raise():
        raise err

    monkeypatch.setattr(cli, "get_settings", _raise)
    assert cli.main(["health"]) == cli.EXIT_CONFIG


# --- Claude CLI scorer (subprocess mocked; no real claude call) ---

import subprocess as _subprocess  # noqa: E402


def _completed(returncode: int, stdout: str, stderr: str = ""):
    return _subprocess.CompletedProcess(args=["claude"], returncode=returncode, stdout=stdout, stderr=stderr)


def _envelope(structured) -> str:
    return json.dumps(
        {"type": "result", "is_error": False, "result": "Done.", "structured_output": structured}
    )


def test_claude_cli_parses(monkeypatch) -> None:
    scorer = scoring.ClaudeCliScorer(Settings(_env_file=None))
    out = _envelope({"score": 6, "worth_reading": True, "reason": "r", "category": "markets"})
    monkeypatch.setattr(scoring.subprocess, "run", lambda *a, **k: _completed(0, out))
    v = scorer.score_text("hello", "rate importance 0-10")
    assert v.score == 6 and v.worth_reading is True and v.category == "markets"


def test_claude_cli_nonzero_exit(monkeypatch) -> None:
    scorer = scoring.ClaudeCliScorer(Settings(_env_file=None))
    monkeypatch.setattr(scoring.subprocess, "run", lambda *a, **k: _completed(1, "", "boom"))
    with pytest.raises(scoring.ScoringError):
        scorer.score_text("hello", "rate importance 0-10")


def test_claude_cli_missing_structured_output(monkeypatch) -> None:
    scorer = scoring.ClaudeCliScorer(Settings(_env_file=None))
    out = json.dumps({"type": "result", "is_error": False, "result": "no schema field"})
    monkeypatch.setattr(scoring.subprocess, "run", lambda *a, **k: _completed(0, out))
    with pytest.raises(scoring.ScoringError):
        scorer.score_text("hello", "rate importance 0-10")


# --- Codex CLI scorer (subprocess mocked; reads --output-last-message file) ---


def test_codex_parses(monkeypatch) -> None:
    scorer = scoring.CodexCliScorer(Settings(_env_file=None))

    def _run(cmd, **_kw):
        out = cmd[cmd.index("--output-last-message") + 1]
        with open(out, "w", encoding="utf-8") as f:
            f.write('{"score": 6, "worth_reading": true, "reason": "r", "category": "crypto"}')
        return _subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(scoring.subprocess, "run", _run)
    v = scorer.score_text("hello", "rate importance 0-10")
    assert v.score == 6 and v.worth_reading is True and v.category == "crypto"


def test_codex_nonzero_exit(monkeypatch) -> None:
    scorer = scoring.CodexCliScorer(Settings(_env_file=None))
    monkeypatch.setattr(
        scoring.subprocess,
        "run",
        lambda cmd, **_kw: _subprocess.CompletedProcess(cmd, 1, stdout="", stderr="boom"),
    )
    with pytest.raises(scoring.ScoringError):
        scorer.score_text("hello", "rate importance 0-10")


def test_codex_no_output_message(monkeypatch) -> None:
    scorer = scoring.CodexCliScorer(Settings(_env_file=None))
    # Exit 0 but writes no output file -> ScoringError.
    monkeypatch.setattr(
        scoring.subprocess,
        "run",
        lambda cmd, **_kw: _subprocess.CompletedProcess(cmd, 0, stdout="", stderr=""),
    )
    with pytest.raises(scoring.ScoringError):
        scorer.score_text("hello", "rate importance 0-10")
