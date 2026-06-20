"""Tests for storage.stats and the `status` command."""

from __future__ import annotations

from tweetscan import cli, storage
from tweetscan.config import Settings


def test_stats(tmp_path) -> None:
    conn = storage.connect(tmp_path / "db.sqlite")
    storage.init_db(conn)
    storage.store_tweets(
        conn,
        [{"tweet_id": "1", "account": "a", "text": "x", "fetched_at": "2026-06-05T10:00:00"}],
    )
    storage.store_verdict(
        conn,
        {"tweet_id": "1", "score": 8, "worth_reading": 1, "reason": "r", "category": "c",
         "model": "m", "scored_at": "2026-06-05T10:05:00"},
    )
    storage.mark_sent(conn, ["1"], "2026-06-05T10:06:00")

    s = storage.stats(conn)
    assert s["tweets"] == 1
    assert s["verdicts"] == 1
    assert s["sent"] == 1
    assert s["last_fetched_at"] == "2026-06-05T10:00:00"
    assert s["last_scored_at"] == "2026-06-05T10:05:00"
    conn.close()


def test_cmd_status_runs(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(
        cli, "get_settings",
        lambda: Settings(_env_file=None, data_dir=tmp_path, db_path=tmp_path / "db.sqlite"),
    )
    assert cli.main(["status"]) == cli.EXIT_OK
