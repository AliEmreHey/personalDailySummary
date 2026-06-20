"""Application configuration, loaded from environment variables / a .env file.

Phase 0 only declares generic settings. Secrets such as the Scweet auth
token arrive in Phase 1; they are declared here as optional so the app
loads cleanly before they are set.

Env var names are the field names upper-cased (e.g. ``auth_token`` -> ``AUTH_TOKEN``).
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# Repo root = two levels up from this file: src/tweetscan/config.py -> repo root.
REPO_ROOT = Path(__file__).resolve().parents[2]

# Per-account scoring rubric for Turkish football accounts (e.g. @demarkesports).
# Banded 0-10 scale + novelty bias: reward NEW confirmed developments, demote
# rumors, recaps, and off-topic posts.
_FOOTBALL_CRITERIA = (
    "Rate how important and worth-reading a tweet is for a Turkish football fan. "
    "Reward NEW, confirmed developments; penalize rumors, recaps, and off-topic posts. "
    "PRIORITY CLUBS - Galatasaray and Chelsea: any genuine news about either club is "
    "especially important. Score it at least 6 even for routine club news, and 8-10 for "
    "confirmed developments, so it always clears the digest. This does NOT apply to ads, "
    "memes, or posts that only mention the club in passing or as an opponent. "
    "8-10: confirmed or agreed transfers and signings (a deal reached or agreement "
    "must always be here), official club statements, manager hirings or sackings, "
    "serious injuries to key players, federation or disciplinary rulings, decisive "
    "match results or European competition outcomes - reported now. "
    "5-7: credible reporting from reputable sources on active, developing stories "
    "(advanced negotiations, official-source quotes, bids made). "
    "2-4: unsourced rumors, vague speculation, restating already-known results, "
    "minor squad news, and travel or arrival logistics (a player or manager landing, "
    "arriving in a city, or their arrival time - the trip itself, not the deal) "
    "unless it involves a priority club. "
    "0-1: off-topic (other sports), promotional or sponsored posts, memes, "
    "engagement-bait, daily schedule or summary posts with no football news."
)

# Per-account rubric for general news/agenda accounts (e.g. @bosunatiklama).
# Banded 0-10 scale + novelty bias: reward NEW high-impact developments.
_NEWS_CRITERIA = (
    "Rate how important and worth-reading a tweet is for someone following Turkish "
    "and world current-events news. Reward NEW, high-impact developments; penalize "
    "recycled, trivial, or clickbait content. "
    "8-10: breaking news, major political or economic developments, official "
    "announcements with concrete facts, events with broad immediate impact. "
    "5-7: relevant current-events with some specifics but narrower impact, or "
    "follow-ups to already-known stories. "
    "2-4: vague, minor, or recycled items, soft human-interest, speculation. "
    "0-1: clickbait, gossip, promotional or sponsored posts, memes, trivia, "
    "engagement-bait."
)


class Settings(BaseSettings):
    """Typed, validated configuration for tweetscan."""

    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- General ---
    log_level: str = Field(default="INFO", description="Python logging level.")
    data_dir: Path = Field(
        default=REPO_ROOT / "data",
        description="Directory for the SQLite DB and any local outputs.",
    )
    db_path: Path = Field(
        default=REPO_ROOT / "data" / "tweetscan.db",
        description="SQLite database path (created in later phases).",
    )

    # --- Scweet / X (Phase 1) ---
    auth_token: str | None = Field(
        default=None,
        description=(
            "X auth_token cookie from a logged-in dummy-account session. "
            "Set in .env, never committed."
        ),
    )

    # --- Fetch / accounts (Phase 2) ---
    accounts: list[str] = Field(
        default_factory=lambda: [
            "Polymarket",
            "PolymarketMoney",
            "demarkesports",
            "WatcherGuru",
            "bosunatiklama",
        ],
        description="Target X handles to fetch (no @). Override via ACCOUNTS in .env (JSON list).",
    )
    fetch_limit: int = Field(
        default=20,
        description="Default tweets fetched per account per run.",
    )
    fetch_limit_max: int = Field(
        default=200,
        description="Hard ceiling: any requested limit is clamped to this, so a typo cannot over-fetch.",
    )

    # Rate limits passed to Scweet's ScweetConfig (mirror its safe defaults, but explicit + tunable).
    daily_tweets_limit: int = Field(default=600, description="Max tweets/day per account.")
    daily_requests_limit: int = Field(default=30, description="Max API requests/day per account.")
    requests_per_min: int = Field(default=30, description="Throttle: max requests/minute.")
    min_delay_s: float = Field(default=2.0, description="Minimum delay (s) between requests.")

    # --- LLM scoring (Phase 3) ---
    score_provider: str = Field(
        default="claude_cli",
        description='Scoring backend: "claude_cli", "codex_cli" (both subscription, no key), or "deepseek".',
    )

    # Claude CLI provider (uses the local `claude` binary + your subscription).
    claude_cli_path: str = Field(default="claude", description="Path to the claude binary.")
    claude_cli_model: str = Field(
        default="claude-haiku-4-5",
        description="Model for CLI scoring (cheap+fast).",
    )
    claude_cli_timeout_s: int = Field(
        default=180,
        description="Per-tweet timeout (s) for a claude CLI call.",
    )

    # Codex CLI provider (uses the local `codex` binary + your ChatGPT subscription).
    codex_cli_path: str = Field(default="codex", description="Path to the codex binary.")
    codex_cli_model: str | None = Field(
        default=None,
        description="Model for codex scoring; None uses codex's configured default.",
    )
    codex_cli_timeout_s: int = Field(
        default=180,
        description="Per-tweet timeout (s) for a codex CLI call.",
    )

    # DeepSeek provider (OpenAI-compatible HTTP API).
    deepseek_api_key: str | None = Field(
        default=None,
        description="DeepSeek API key. Set in .env, never committed.",
    )
    deepseek_base_url: str = Field(
        default="https://api.deepseek.com",
        description="DeepSeek API base URL (OpenAI-compatible).",
    )
    deepseek_model: str = Field(
        default="deepseek-v4-flash",
        description="Model for scoring. Override if the name changes.",
    )
    score_batch_limit: int = Field(
        default=50,
        description="Max tweets scored per `score` run (cost guardrail).",
    )
    score_retries: int = Field(
        default=2,
        description="Retries per tweet on a transient scoring error (network/API).",
    )
    score_retry_delay_s: float = Field(
        default=2.0,
        description="Delay (s) between scoring retries.",
    )
    score_fail_fast: int = Field(
        default=5,
        description="Abort the score run after this many consecutive failures (systemic problem).",
    )
    importance_criteria: str = Field(
        default=(
            "Rate how important and worth-reading a tweet is for someone following "
            "prediction-market and financial news. Reward NEW, market-moving "
            "information; penalize anything recycled, routine, or already widely known. "
            "8-10: novel breaking news with concrete numbers or facts that moves "
            "markets or shifts a major prediction (regulatory action, large price or "
            "policy shock, confirmed major deal, surprising data release). "
            "5-7: relevant and timely but routine or partially known (ordinary price "
            "moves, follow-ups to known stories, specific commentary with some data). "
            "2-4: vague, recycled, or low-information (hype with no data, generic "
            "opinion, restating old news, engagement-bait). "
            "0-1: noise (promotional or sponsored, memes, off-topic, no real content)."
        ),
        description="Default guidance the scorer uses to judge importance. Edit to taste.",
    )
    criteria_overrides: dict[str, str] = Field(
        default_factory=lambda: {
            "demarkesports": _FOOTBALL_CRITERIA,
            "bosunatiklama": _NEWS_CRITERIA,
        },
        description=(
            "Per-account importance rubric (handle -> criteria text). Accounts not "
            "listed here use importance_criteria. Lets e.g. football/news accounts be "
            "judged differently from finance accounts."
        ),
    )
    digest_min_score: int = Field(
        default=7,
        description="Default minimum verdict score for a tweet to enter the digest.",
    )
    digest_min_score_overrides: dict[str, int] = Field(
        default_factory=lambda: {"demarkesports": 5},
        description=(
            "Per-account digest threshold (handle -> min score). Accounts not "
            "listed use digest_min_score. Football scores lower than finance, so "
            "it gets a lower bar."
        ),
    )

    # --- Telegram digest (Phase 4) ---
    telegram_bot_token: str | None = Field(
        default=None,
        description="Telegram bot token from BotFather. Set in .env, never committed.",
    )
    telegram_chat_id: str | None = Field(
        default=None,
        description="Chat id to send the digest to (your DM with the bot).",
    )
    digest_max_items: int = Field(
        default=20,
        description="Max tweets per digest message batch (Telegram has a 4096-char limit).",
    )
    alert_on_failure: bool = Field(
        default=True,
        description="On a failed run, send a Telegram alert (if telegram is configured).",
    )
    digest_heartbeat: bool = Field(
        default=False,
        description="When a digest run has nothing to send, still send a short 'no updates' ping.",
    )


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance (read env / .env once)."""
    return Settings()
