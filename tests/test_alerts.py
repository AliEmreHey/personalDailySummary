"""Tests for failure alerting and the digest heartbeat (G1, G2)."""

from __future__ import annotations

from tweetscan import cli, notify, storage
from tweetscan.config import Settings


def _settings(tmp, **kw) -> Settings:
    return Settings(
        _env_file=None,
        data_dir=tmp,
        db_path=tmp / "db.sqlite",
        telegram_bot_token="t",
        telegram_chat_id="1",
        **kw,
    )


def _seed_one(tmp) -> None:
    conn = storage.connect(tmp / "db.sqlite")
    storage.init_db(conn)
    storage.store_tweets(conn, [{"tweet_id": "1", "account": "a", "text": "hi", "fetched_at": "t"}])
    conn.close()


def test_failure_triggers_alert(monkeypatch, tmp_path) -> None:
    _seed_one(tmp_path)
    monkeypatch.setattr(
        cli, "get_settings",
        lambda: _settings(tmp_path, score_provider="deepseek", deepseek_api_key=None),
    )
    alerts: list[str] = []
    monkeypatch.setattr(notify, "send_message", lambda text, settings=None: alerts.append(text))
    assert cli.main(["score"]) == cli.EXIT_NO_API_KEY
    assert any("ALERT" in a and "exit 6" in a for a in alerts)


def test_success_no_alert(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(cli, "get_settings", lambda: _settings(tmp_path))
    alerts: list[str] = []
    monkeypatch.setattr(notify, "send_message", lambda text, settings=None: alerts.append(text))
    assert cli.main(["health"]) == cli.EXIT_OK
    assert alerts == []


def test_alert_disabled(monkeypatch, tmp_path) -> None:
    _seed_one(tmp_path)
    monkeypatch.setattr(
        cli, "get_settings",
        lambda: _settings(tmp_path, score_provider="deepseek", deepseek_api_key=None, alert_on_failure=False),
    )
    alerts: list[str] = []
    monkeypatch.setattr(notify, "send_message", lambda *a, **k: alerts.append(1))
    assert cli.main(["score"]) == cli.EXIT_NO_API_KEY
    assert alerts == []


def test_unhandled_exception_alerts(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(cli, "get_settings", lambda: _settings(tmp_path))

    def _boom(_args):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(cli, "cmd_digest", _boom)
    alerts: list[str] = []
    monkeypatch.setattr(notify, "send_message", lambda text, settings=None: alerts.append(text))
    assert cli.main(["digest"]) == cli.EXIT_ERROR
    assert any("crashed" in a for a in alerts)


def test_digest_heartbeat(monkeypatch, tmp_path) -> None:
    storage.connect(tmp_path / "db.sqlite").close()  # empty DB -> nothing queued
    monkeypatch.setattr(cli, "get_settings", lambda: _settings(tmp_path, digest_heartbeat=True))
    sent: list[str] = []
    monkeypatch.setattr(notify, "send_message", lambda text, settings=None: sent.append(text))
    assert cli.main(["digest"]) == cli.EXIT_OK
    assert any("no new items" in s for s in sent)
