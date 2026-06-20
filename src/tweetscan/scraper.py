"""Thin wrapper around the Scweet client.

Keeps the rest of the app decoupled from Scweet's API: configuration (the
auth_token, where the state DB lives) is centralized here, and Scweet is only
constructed when we actually have a token. Later phases call ``build_client``
and the fetch helpers rather than touching ``Scweet`` directly.

Verified against Scweet 5.3 (introspected 2026-06-04):
- ``Scweet(*, auth_token=..., db_path=..., proxy=..., ...)`` - keyword-only.
- Methods take ``users: list[str]`` and return ``list[dict]``.
- Exceptions subclass ``ScweetError`` (base); ``AuthError`` / ``RateLimitError``
  are the specific cases worth distinguishing.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any

from Scweet import Scweet, ScweetConfig

from tweetscan.config import Settings, get_settings

log = logging.getLogger(__name__)

# Default handle for the live connection check: a stable, public account.
DEFAULT_CHECK_HANDLE = "elonmusk"


class MissingAuthToken(RuntimeError):
    """Raised when a live Scweet call is attempted without an auth_token set."""


def build_client(settings: Settings | None = None) -> Scweet:
    """Construct a Scweet client from config.

    The Scweet state DB is placed inside ``data_dir`` so it stays out of git
    (``data/`` is gitignored) alongside our own database.

    Raises:
        MissingAuthToken: if no auth_token is configured.
    """
    settings = settings or get_settings()
    if not settings.auth_token:
        raise MissingAuthToken(
            "AUTH_TOKEN is not set. Add it to .env (see .env.example) "
            "before making live Scweet calls."
        )

    settings.data_dir.mkdir(parents=True, exist_ok=True)
    state_db = settings.data_dir / "scweet_state.db"
    cfg = ScweetConfig(
        db_path=str(state_db),
        daily_tweets_limit=settings.daily_tweets_limit,
        daily_requests_limit=settings.daily_requests_limit,
        requests_per_min=settings.requests_per_min,
        min_delay_s=settings.min_delay_s,
    )
    log.debug(
        "Building Scweet client (state db: %s, limits: %d req/day, %d tweets/day)",
        state_db,
        settings.daily_requests_limit,
        settings.daily_tweets_limit,
    )
    return Scweet(auth_token=settings.auth_token, config=cfg)


def check_connection(
    handle: str = DEFAULT_CHECK_HANDLE,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Fetch one public account's info to prove the connection works.

    Returns the raw user-info dict Scweet provides. Raises Scweet's own
    exceptions (``AuthError``, ``RateLimitError``, ``ScweetError``, ...) on
    failure; the caller decides how to present them.
    """
    client = build_client(settings)
    infos = client.get_user_info([handle])
    if not infos:
        raise RuntimeError(
            f"Scweet returned no data for @{handle}. "
            "The token may be invalid/expired, or the account is unavailable."
        )
    return infos[0]


def _to_int(value: Any) -> int | None:
    """Best-effort int coercion for like/retweet/comment counts."""
    if value is None:
        return None
    if isinstance(value, int):
        return value
    try:
        return int(str(value).replace(",", "").strip())
    except (ValueError, TypeError):
        return None


def normalize_tweet(raw: dict[str, Any], account: str) -> dict[str, Any]:
    """Map a raw Scweet tweet dict to our storage record.

    Keeps the full payload in ``raw`` (JSON) so nothing is lost; promotes the
    fields we query/rank on. ``account`` is the handle we fetched from.
    """
    return {
        "tweet_id": str(raw.get("tweet_id")),
        "account": account,
        "text": raw.get("text"),
        "embedded_text": raw.get("embedded_text"),
        "timestamp": raw.get("timestamp"),
        "likes": _to_int(raw.get("likes")),
        "retweets": _to_int(raw.get("retweets")),
        "comments": _to_int(raw.get("comments")),
        "tweet_url": raw.get("tweet_url"),
        "raw": json.dumps(raw, default=str, ensure_ascii=False),
        "fetched_at": datetime.now(timezone.utc).isoformat(),
    }


def fetch_profile_tweets(
    handle: str,
    limit: int | None = None,
    settings: Settings | None = None,
) -> list[dict[str, Any]]:
    """Fetch a handle's recent tweets and return normalized records.

    ``limit`` defaults to config ``fetch_limit`` and is clamped to
    ``[1, fetch_limit_max]`` so a typo cannot trigger a huge scrape.
    """
    settings = settings or get_settings()
    requested = settings.fetch_limit if limit is None else int(limit)
    clamped = max(1, min(requested, settings.fetch_limit_max))
    if clamped != requested:
        log.warning(
            "Requested limit %d clamped to %d (fetch_limit_max).", requested, clamped
        )

    client = build_client(settings)
    raws = client.get_profile_tweets([handle], limit=clamped)
    log.info("Fetched %d tweets from @%s (limit %d).", len(raws), handle, clamped)
    return [normalize_tweet(r, handle) for r in raws]
