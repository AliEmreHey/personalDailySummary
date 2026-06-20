"""Compose a digest message from scored tweets.

Pure formatting - no I/O, no network - so it is trivially testable. The CLI
queries candidates from storage, calls this to build the text, then hands it
to ``notify.send_message``.
"""

from __future__ import annotations

import html
import re
from typing import Any

from tweetscan.config import Settings, get_settings

# Per-tweet snippet length (tweets are short; no URLs are shown).
_SNIPPET = 280
# Separator between entries.
_SEP = "-" * 32
_URL_RE = re.compile(r"https?://\S+")


def _clean(text: str | None) -> str:
    """Decode HTML entities, strip URLs, collapse whitespace - for a tidy digest."""
    decoded = html.unescape(text or "")  # &amp; -> &, &gt; -> > etc.
    no_urls = _URL_RE.sub("", decoded)
    collapsed = " ".join(no_urls.split())
    if len(collapsed) > _SNIPPET:
        return collapsed[: _SNIPPET - 1] + "…"
    return collapsed


def digest_threshold(account: str, settings: Settings | None = None) -> int:
    """Minimum score for an account to enter the digest (per-account override)."""
    settings = settings or get_settings()
    return settings.digest_min_score_overrides.get(account, settings.digest_min_score)


def select_for_digest(
    rows: list[dict[str, Any]],
    settings: Settings | None = None,
    override_min: int | None = None,
) -> list[dict[str, Any]]:
    """Filter unsent-scored rows by per-account threshold, capped at digest_max_items.

    ``override_min`` (from a CLI --min) forces one threshold for all accounts.
    ``rows`` is assumed already sorted by score desc.
    """
    settings = settings or get_settings()

    def threshold(account: str) -> int:
        return override_min if override_min is not None else digest_threshold(account, settings)

    picked = [r for r in rows if (r.get("score") or 0) >= threshold(r.get("account", ""))]
    return picked[: settings.digest_max_items]


def compose_digest(candidates: list[dict[str, Any]], generated_at: str) -> str:
    """Render candidate tweets into a readable, link-free Telegram message.

    ``generated_at`` is shown in the header so it is obvious when the scan ran.
    """
    parts = [f"tweetscan digest - {generated_at} - {len(candidates)} tweet(s)"]
    for c in candidates:
        body = _clean(c.get("text")) or "(no text)"
        parts.append(_SEP)
        parts.append(f"[{c.get('score')}] {c.get('category') or '-'} | @{c.get('account')}")
        parts.append(body)
    return "\n".join(parts)
