"""Phase 2 tests: tweet normalization, limit clamping, and the `tweets` command.

All offline - Scweet is never called; the client / fetch are monkeypatched.
"""

from __future__ import annotations

import json

from tweetscan import cli, scraper, storage
from tweetscan.config import Settings

SAMPLE_RAW = {
    "tweet_id": 123,
    "text": "hello world",
    "embedded_text": "hello world embedded",
    "timestamp": "2026-06-04",
    "likes": "1,234",  # Scweet sometimes returns formatted counts
    "retweets": 5,
    "comments": 2,
    "tweet_url": "https://x.com/Foo/status/123",
    "user": {"screen_name": "Foo", "name": "Foo"},
    "media": [],
}


def test_normalize_tweet() -> None:
    rec = scraper.normalize_tweet(SAMPLE_RAW, "Foo")
    assert rec["tweet_id"] == "123"  # coerced to str
    assert rec["account"] == "Foo"
    assert rec["likes"] == 1234  # "1,234" -> int
    assert rec["retweets"] == 5
    assert json.loads(rec["raw"])["text"] == "hello world"
    assert rec["fetched_at"]  # timestamp present


class _FakeClient:
    def __init__(self) -> None:
        self.calls: dict = {}

    def get_profile_tweets(self, users, limit=None):
        self.calls = {"users": users, "limit": limit}
        return [SAMPLE_RAW]


def test_fetch_clamps_limit(monkeypatch) -> None:
    fake = _FakeClient()
    monkeypatch.setattr(scraper, "build_client", lambda settings=None: fake)
    s = Settings(_env_file=None, fetch_limit=20, fetch_limit_max=50)

    recs = scraper.fetch_profile_tweets("Foo", limit=100_000, settings=s)
    assert fake.calls["limit"] == 50  # clamped to fetch_limit_max
    assert fake.calls["users"] == ["Foo"]
    assert len(recs) == 1


def test_fetch_uses_default_limit(monkeypatch) -> None:
    fake = _FakeClient()
    monkeypatch.setattr(scraper, "build_client", lambda settings=None: fake)
    s = Settings(_env_file=None, fetch_limit=7, fetch_limit_max=50)

    scraper.fetch_profile_tweets("Foo", settings=s)
    assert fake.calls["limit"] == 7  # default when no explicit limit


def test_cmd_tweets_offline(monkeypatch, tmp_path) -> None:
    db = tmp_path / "tw.db"
    fake_settings = Settings(_env_file=None, auth_token="x", db_path=db, accounts=["Foo"])
    monkeypatch.setattr(cli, "get_settings", lambda: fake_settings)
    monkeypatch.setattr(
        scraper,
        "fetch_profile_tweets",
        lambda handle, limit=None, settings=None: [scraper.normalize_tweet(SAMPLE_RAW, handle)],
    )

    assert cli.main(["tweets"]) == cli.EXIT_OK

    conn = storage.connect(db)
    assert storage.count_tweets(conn) == 1
    conn.close()


def test_cmd_tweets_skips_bad_account(monkeypatch, tmp_path) -> None:
    db = tmp_path / "t.db"
    fake = Settings(_env_file=None, db_path=db, auth_token="x", accounts=["good", "bad"])
    monkeypatch.setattr(cli, "get_settings", lambda: fake)

    def _fetch(handle, limit=None, settings=None):
        if handle == "bad":
            raise RuntimeError("user not found")  # account-specific
        return [scraper.normalize_tweet(SAMPLE_RAW, handle)]

    monkeypatch.setattr(scraper, "fetch_profile_tweets", _fetch)
    assert cli.main(["tweets"]) == cli.EXIT_OK  # bad skipped, run still OK
    conn = storage.connect(db)
    assert storage.count_tweets(conn) == 1  # only the good account stored
    conn.close()


def test_cmd_tweets_aborts_on_auth_error(monkeypatch, tmp_path) -> None:
    from Scweet import AuthError

    db = tmp_path / "t.db"
    fake = Settings(_env_file=None, db_path=db, auth_token="x", accounts=["a", "b"])
    monkeypatch.setattr(cli, "get_settings", lambda: fake)
    monkeypatch.setattr(
        scraper,
        "fetch_profile_tweets",
        lambda handle, limit=None, settings=None: (_ for _ in ()).throw(AuthError("bad")),
    )
    assert cli.main(["tweets"]) == cli.EXIT_AUTH  # session-wide -> abort
