"""SQLite persistence for fetched tweets.

One table, keyed by ``tweet_id`` so re-fetching dedups for free
(``INSERT OR IGNORE``). The full Scweet payload is kept in ``raw`` (JSON) so
nothing is lost; the promoted columns are just for cheap querying/ranking.

A Phase 3 LLM verdict will be attached later (new columns or a sibling table) -
the schema does not need it yet.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Iterable

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tweets (
    tweet_id      TEXT PRIMARY KEY,
    account       TEXT NOT NULL,
    text          TEXT,
    embedded_text TEXT,
    timestamp     TEXT,
    likes         INTEGER,
    retweets      INTEGER,
    comments      INTEGER,
    tweet_url     TEXT,
    raw           TEXT,
    fetched_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS verdicts (
    tweet_id      TEXT PRIMARY KEY REFERENCES tweets(tweet_id),
    score         INTEGER,
    worth_reading INTEGER,
    reason        TEXT,
    category      TEXT,
    model         TEXT,
    scored_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sent (
    tweet_id  TEXT PRIMARY KEY REFERENCES tweets(tweet_id),
    sent_at   TEXT NOT NULL
);
"""

_VERDICT_COLUMNS = (
    "tweet_id",
    "score",
    "worth_reading",
    "reason",
    "category",
    "model",
    "scored_at",
)

_COLUMNS = (
    "tweet_id",
    "account",
    "text",
    "embedded_text",
    "timestamp",
    "likes",
    "retweets",
    "comments",
    "tweet_url",
    "raw",
    "fetched_at",
)


def connect(db_path: Path | str) -> sqlite3.Connection:
    """Open (creating parent dir if needed) and return a connection."""
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    """Create the tweets table if it does not exist."""
    conn.executescript(_SCHEMA)
    conn.commit()


def store_tweets(conn: sqlite3.Connection, records: Iterable[dict[str, Any]]) -> int:
    """Insert normalized tweet records, skipping ones already stored.

    Returns the number of NEW rows inserted (duplicates are ignored).
    """
    rows = [tuple(r.get(col) for col in _COLUMNS) for r in records]
    if not rows:
        return 0
    placeholders = ", ".join(["?"] * len(_COLUMNS))
    cols = ", ".join(_COLUMNS)
    before = conn.total_changes
    conn.executemany(
        f"INSERT OR IGNORE INTO tweets ({cols}) VALUES ({placeholders})",
        rows,
    )
    conn.commit()
    return conn.total_changes - before


def count_tweets(conn: sqlite3.Connection, account: str | None = None) -> int:
    """Total stored tweets, optionally for one account."""
    if account is None:
        cur = conn.execute("SELECT COUNT(*) FROM tweets")
    else:
        cur = conn.execute("SELECT COUNT(*) FROM tweets WHERE account = ?", (account,))
    return int(cur.fetchone()[0])


def get_unscored_tweets(
    conn: sqlite3.Connection, limit: int | None = None
) -> list[dict[str, Any]]:
    """Return tweets that have no verdict yet, newest first.

    ``limit`` caps how many come back (cost guardrail for scoring).
    """
    sql = (
        "SELECT t.* FROM tweets t "
        "LEFT JOIN verdicts v ON t.tweet_id = v.tweet_id "
        "WHERE v.tweet_id IS NULL "
        "ORDER BY t.fetched_at DESC, t.tweet_id DESC"
    )
    params: tuple = ()
    if limit is not None:
        sql += " LIMIT ?"
        params = (int(limit),)
    return [dict(row) for row in conn.execute(sql, params).fetchall()]


def store_verdict(conn: sqlite3.Connection, verdict: dict[str, Any]) -> int:
    """Insert one verdict, skipping if that tweet is already scored.

    Returns 1 if a new verdict was inserted, 0 if it already existed.
    """
    placeholders = ", ".join(["?"] * len(_VERDICT_COLUMNS))
    cols = ", ".join(_VERDICT_COLUMNS)
    row = tuple(verdict.get(col) for col in _VERDICT_COLUMNS)
    before = conn.total_changes
    conn.execute(
        f"INSERT OR IGNORE INTO verdicts ({cols}) VALUES ({placeholders})",
        row,
    )
    conn.commit()
    return conn.total_changes - before


def count_verdicts(conn: sqlite3.Connection) -> int:
    """Total stored verdicts."""
    return int(conn.execute("SELECT COUNT(*) FROM verdicts").fetchone()[0])


def get_tweets(conn: sqlite3.Connection, limit: int | None = None) -> list[dict[str, Any]]:
    """Return stored tweets (newest first), scored or not. Used for re-scoring."""
    sql = "SELECT * FROM tweets ORDER BY fetched_at DESC, tweet_id DESC"
    params: tuple = ()
    if limit is not None:
        sql += " LIMIT ?"
        params = (int(limit),)
    return [dict(row) for row in conn.execute(sql, params).fetchall()]


def upsert_verdict(conn: sqlite3.Connection, verdict: dict[str, Any]) -> None:
    """Insert or overwrite a verdict (for re-scoring after criteria changes)."""
    placeholders = ", ".join(["?"] * len(_VERDICT_COLUMNS))
    cols = ", ".join(_VERDICT_COLUMNS)
    row = tuple(verdict.get(col) for col in _VERDICT_COLUMNS)
    conn.execute(
        f"INSERT OR REPLACE INTO verdicts ({cols}) VALUES ({placeholders})",
        row,
    )
    conn.commit()


def get_scored(
    conn: sqlite3.Connection,
    min_score: int | None = None,
    worth_only: bool = False,
) -> list[dict[str, Any]]:
    """Return scored tweets joined with their verdict, highest score first.

    For reviewing/tuning scores and (later) building digests.
    """
    sql = (
        "SELECT v.score, v.worth_reading, v.category, v.reason, "
        "t.account, t.text, t.tweet_url "
        "FROM verdicts v JOIN tweets t ON t.tweet_id = v.tweet_id WHERE 1=1"
    )
    params: list[Any] = []
    if min_score is not None:
        sql += " AND v.score >= ?"
        params.append(int(min_score))
    if worth_only:
        sql += " AND v.worth_reading = 1"
    sql += " ORDER BY v.score DESC, t.fetched_at DESC"
    return [dict(row) for row in conn.execute(sql, params).fetchall()]


def get_digest_candidates(
    conn: sqlite3.Connection, min_score: int, limit: int | None = None
) -> list[dict[str, Any]]:
    """Scored tweets with score >= min_score that have NOT been sent yet."""
    sql = (
        "SELECT v.score, v.category, v.reason, "
        "t.tweet_id, t.account, t.text, t.tweet_url "
        "FROM verdicts v "
        "JOIN tweets t ON t.tweet_id = v.tweet_id "
        "LEFT JOIN sent s ON s.tweet_id = t.tweet_id "
        "WHERE s.tweet_id IS NULL AND v.score >= ? "
        "ORDER BY v.score DESC, t.fetched_at DESC"
    )
    params: list[Any] = [int(min_score)]
    if limit is not None:
        sql += " LIMIT ?"
        params.append(int(limit))
    return [dict(row) for row in conn.execute(sql, params).fetchall()]


def stats(conn: sqlite3.Connection) -> dict[str, Any]:
    """Summary counts + last-activity timestamps, for the `status` command."""

    def _scalar(sql: str) -> Any:
        return conn.execute(sql).fetchone()[0]

    return {
        "tweets": _scalar("SELECT COUNT(*) FROM tweets"),
        "verdicts": _scalar("SELECT COUNT(*) FROM verdicts"),
        "sent": _scalar("SELECT COUNT(*) FROM sent"),
        "last_fetched_at": _scalar("SELECT MAX(fetched_at) FROM tweets"),
        "last_scored_at": _scalar("SELECT MAX(scored_at) FROM verdicts"),
    }


def get_unsent_scored(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """All scored-but-unsent tweets, highest score first.

    No score threshold here - callers apply per-account thresholds, since
    different accounts use different digest cutoffs.
    """
    sql = (
        "SELECT v.score, v.category, v.reason, "
        "t.tweet_id, t.account, t.text, t.tweet_url "
        "FROM verdicts v "
        "JOIN tweets t ON t.tweet_id = v.tweet_id "
        "LEFT JOIN sent s ON s.tweet_id = t.tweet_id "
        "WHERE s.tweet_id IS NULL "
        "ORDER BY v.score DESC, t.fetched_at DESC"
    )
    return [dict(row) for row in conn.execute(sql).fetchall()]


def mark_sent(conn: sqlite3.Connection, tweet_ids: Iterable[str], sent_at: str) -> int:
    """Record tweet_ids as delivered. Returns the number newly marked."""
    rows = [(tid, sent_at) for tid in tweet_ids]
    if not rows:
        return 0
    before = conn.total_changes
    conn.executemany("INSERT OR IGNORE INTO sent (tweet_id, sent_at) VALUES (?, ?)", rows)
    conn.commit()
    return conn.total_changes - before
