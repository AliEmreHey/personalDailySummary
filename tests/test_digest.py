"""Phase 4 tests: digest compose, Telegram transport, and the `digest` command.

All offline - httpx and notify are mocked; no real Telegram call.
"""

from __future__ import annotations

import pytest

from tweetscan import cli, digest, notify, storage
from tweetscan.config import Settings


def test_compose_digest() -> None:
    cands = [
        {"score": 8, "category": "markets", "account": "Foo",
         "text": "Big news https://t.co/abc " + "x " * 200, "tweet_url": "http://x/1"},
        {"score": 7, "category": "macro", "account": "Bar", "text": "short", "tweet_url": None},
    ]
    msg = digest.compose_digest(cands, "2026-06-05 12:00")
    assert "2 tweet(s)" in msg
    assert "2026-06-05 12:00" in msg  # scan timestamp in header
    assert "@Foo" in msg and "@Bar" in msg
    # Links are stripped from the digest entirely.
    assert "http" not in msg
    assert "t.co" not in msg
    assert ("-" * 32) in msg  # separator between entries
    assert "…" in msg  # the long tweet was truncated


def test_compose_decodes_html_entities() -> None:
    cands = [{"score": 7, "category": "macro", "account": "Foo", "text": "A &amp; B &gt; C"}]
    msg = digest.compose_digest(cands, "2026-06-05 12:00")
    assert "A & B > C" in msg
    assert "&amp;" not in msg


def test_digest_threshold_and_select() -> None:
    s = Settings(_env_file=None, digest_min_score=7)  # default overrides: demarkesports -> 5
    assert digest.digest_threshold("demarkesports", s) == 5
    assert digest.digest_threshold("Polymarket", s) == 7

    rows = [
        {"score": 8, "account": "Polymarket", "text": "a", "category": "x"},
        {"score": 6, "account": "Polymarket", "text": "b", "category": "x"},   # below 7 -> out
        {"score": 6, "account": "demarkesports", "text": "c", "category": "x"},  # >=5 -> in
        {"score": 4, "account": "demarkesports", "text": "d", "category": "x"},  # below 5 -> out
    ]
    picked = digest.select_for_digest(rows, s)
    accounts_scores = {(r["account"], r["score"]) for r in picked}
    assert accounts_scores == {("Polymarket", 8), ("demarkesports", 6)}

    # override_min forces one bar for all accounts.
    forced = digest.select_for_digest(rows, s, override_min=8)
    assert [r["score"] for r in forced] == [8]


def test_notify_missing_config() -> None:
    s = Settings(_env_file=None, telegram_bot_token=None, telegram_chat_id=None)
    with pytest.raises(notify.MissingTelegramConfig):
        notify.send_message("hi", s)


def test_notify_send_success(monkeypatch) -> None:
    s = Settings(_env_file=None, telegram_bot_token="t", telegram_chat_id="123")
    captured: dict = {}

    class _Resp:
        status_code = 200
        text = "{}"

        def json(self):
            return {"ok": True, "result": {}}

    def _post(url, json=None, timeout=None):
        captured["url"] = url
        captured["json"] = json
        return _Resp()

    monkeypatch.setattr(notify.httpx, "post", _post)
    notify.send_message("hello", s)
    assert "sendMessage" in captured["url"]
    assert captured["json"]["chat_id"] == "123"
    assert captured["json"]["text"] == "hello"


def test_split_message_short() -> None:
    assert notify.split_message("hi") == ["hi"]


def test_split_message_long() -> None:
    text = "\n".join("x" * 100 for _ in range(100))  # ~10k chars
    chunks = notify.split_message(text, limit=500)
    assert len(chunks) > 1
    assert all(len(c) <= 500 for c in chunks)


def test_notify_splits_long_message(monkeypatch) -> None:
    s = Settings(_env_file=None, telegram_bot_token="t", telegram_chat_id="1")
    sent: list[str] = []

    class _Resp:
        status_code = 200
        text = "{}"

        def json(self):
            return {"ok": True}

    def _post(url, json=None, timeout=None):
        sent.append(json["text"])
        return _Resp()

    monkeypatch.setattr(notify.httpx, "post", _post)
    long_text = "\n".join(f"line {i} " + "y" * 200 for i in range(60))  # > 4096
    notify.send_message(long_text, s)
    assert len(sent) > 1  # split across multiple messages
    assert all(len(c) <= 3800 for c in sent)


def test_notify_send_api_error(monkeypatch) -> None:
    s = Settings(_env_file=None, telegram_bot_token="t", telegram_chat_id="123")

    class _Resp:
        status_code = 400
        text = "bad request"

        def json(self):
            return {"ok": False}

    monkeypatch.setattr(notify.httpx, "post", lambda *a, **k: _Resp())
    with pytest.raises(notify.TelegramError):
        notify.send_message("x", s)


def test_notify_retries_on_429(monkeypatch) -> None:
    s = Settings(_env_file=None, telegram_bot_token="t", telegram_chat_id="1")
    monkeypatch.setattr(notify.time, "sleep", lambda *_: None)  # no real wait
    codes = iter([429, 200])
    calls = {"n": 0}

    class _Resp:
        def __init__(self, code):
            self.status_code = code
            self.text = "{}"

        def json(self):
            return {"ok": self.status_code == 200, "parameters": {"retry_after": 1}}

    def _post(url, json=None, timeout=None):
        calls["n"] += 1
        return _Resp(next(codes))

    monkeypatch.setattr(notify.httpx, "post", _post)
    notify.send_message("hi", s)
    assert calls["n"] == 2  # 429 then retried OK


def test_notify_429_exhausts(monkeypatch) -> None:
    s = Settings(_env_file=None, telegram_bot_token="t", telegram_chat_id="1")
    monkeypatch.setattr(notify.time, "sleep", lambda *_: None)

    class _Resp:
        status_code = 429
        text = "{}"

        def json(self):
            return {"ok": False, "parameters": {"retry_after": 1}}

    monkeypatch.setattr(notify.httpx, "post", lambda *a, **k: _Resp())
    with pytest.raises(notify.TelegramError):
        notify.send_message("hi", s)


def test_notify_retries_network_then_ok(monkeypatch) -> None:
    s = Settings(_env_file=None, telegram_bot_token="t", telegram_chat_id="1")
    monkeypatch.setattr(notify.time, "sleep", lambda *_: None)
    state = {"n": 0}

    class _Resp:
        status_code = 200
        text = "{}"

        def json(self):
            return {"ok": True}

    def _post(url, json=None, timeout=None):
        state["n"] += 1
        if state["n"] == 1:
            raise notify.httpx.ConnectError("boom")
        return _Resp()

    monkeypatch.setattr(notify.httpx, "post", _post)
    notify.send_message("hi", s)
    assert state["n"] == 2  # network error then retried OK


def _seed_scored(db) -> None:
    conn = storage.connect(db)
    storage.init_db(conn)
    storage.store_tweets(
        conn,
        [
            {"tweet_id": str(i), "account": "a", "text": f"tweet {i}",
             "tweet_url": f"http://x/{i}", "fetched_at": "t"}
            for i in range(3)
        ],
    )
    for tid, score in (("0", 8), ("1", 7), ("2", 3)):
        storage.store_verdict(
            conn,
            {"tweet_id": tid, "score": score, "worth_reading": 1, "reason": "r",
             "category": "c", "model": "m", "scored_at": "t"},
        )
    conn.close()


def test_cmd_digest_dry_run(monkeypatch, tmp_path) -> None:
    db = tmp_path / "d.db"
    _seed_scored(db)
    monkeypatch.setattr(cli, "get_settings", lambda: Settings(_env_file=None, db_path=db, digest_min_score=7))
    assert cli.main(["digest", "--dry-run"]) == cli.EXIT_OK
    # dry-run marks nothing
    conn = storage.connect(db)
    assert len(storage.get_digest_candidates(conn, 7)) == 2
    conn.close()


def test_cmd_digest_sends_and_marks(monkeypatch, tmp_path) -> None:
    db = tmp_path / "d.db"
    _seed_scored(db)
    monkeypatch.setattr(
        cli,
        "get_settings",
        lambda: Settings(
            _env_file=None, db_path=db, digest_min_score=7,
            telegram_bot_token="t", telegram_chat_id="1",
        ),
    )
    sent: dict = {}
    monkeypatch.setattr(notify, "send_message", lambda text, settings=None: sent.update(text=text))

    assert cli.main(["digest"]) == cli.EXIT_OK
    assert "tweet(s)" in sent["text"]

    conn = storage.connect(db)
    assert len(storage.get_digest_candidates(conn, 7)) == 0  # both marked sent
    conn.close()

    # Re-run: nothing new to send.
    assert cli.main(["digest"]) == cli.EXIT_OK


def test_cmd_digest_drains_in_batches(monkeypatch, tmp_path) -> None:
    db = tmp_path / "d.db"
    conn = storage.connect(db)
    storage.init_db(conn)
    storage.store_tweets(
        conn,
        [{"tweet_id": str(i), "account": "a", "text": f"t{i}", "fetched_at": "t"} for i in range(5)],
    )
    for i in range(5):
        storage.store_verdict(
            conn,
            {"tweet_id": str(i), "score": 8, "worth_reading": 1, "reason": "r",
             "category": "c", "model": "m", "scored_at": "t"},
        )
    conn.close()

    # batch size 2, 5 queued -> 3 batches, all drained in one `digest` run.
    monkeypatch.setattr(
        cli, "get_settings",
        lambda: Settings(_env_file=None, db_path=db, digest_min_score=7,
                         digest_max_items=2, telegram_bot_token="t", telegram_chat_id="1"),
    )
    batches: list[str] = []
    monkeypatch.setattr(notify, "send_message", lambda text, settings=None: batches.append(text))

    assert cli.main(["digest"]) == cli.EXIT_OK
    assert len(batches) == 3  # 2 + 2 + 1
    conn = storage.connect(db)
    assert len(storage.get_unsent_scored(conn)) == 0  # queue fully drained
    conn.close()


def test_cmd_digest_missing_config(monkeypatch, tmp_path) -> None:
    db = tmp_path / "d.db"
    _seed_scored(db)
    monkeypatch.setattr(cli, "get_settings", lambda: Settings(_env_file=None, db_path=db, digest_min_score=7))
    assert cli.main(["digest"]) == cli.EXIT_NO_TELEGRAM
