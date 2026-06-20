"""Phase 1 tests for the Scweet wrapper and the `check` CLI command.

All tests here are OFFLINE by default - no real X calls. The live check
against X is opt-in: set TWEETSCAN_LIVE=1 (and AUTH_TOKEN in .env) to run it,
or just run `uv run tweetscan check`.
"""

from __future__ import annotations

import os

import pytest

from Scweet import AuthError, RateLimitError, ScweetError

from tweetscan import cli, scraper
from tweetscan.config import Settings


def _settings_without_token() -> Settings:
    # _env_file=None ignores .env; explicit None overrides any env var.
    return Settings(_env_file=None, auth_token=None)


def test_build_client_missing_token_raises() -> None:
    with pytest.raises(scraper.MissingAuthToken):
        scraper.build_client(_settings_without_token())


def test_check_cmd_maps_missing_token(monkeypatch: pytest.MonkeyPatch) -> None:
    def _raise(*_a, **_k):
        raise scraper.MissingAuthToken("no token")

    monkeypatch.setattr(scraper, "check_connection", _raise)
    rc = cli.main(["check"])
    assert rc == cli.EXIT_NO_TOKEN


def test_check_cmd_maps_auth_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def _raise(*_a, **_k):
        raise AuthError("bad token")

    monkeypatch.setattr(scraper, "check_connection", _raise)
    assert cli.main(["check"]) == cli.EXIT_AUTH


def test_check_cmd_maps_rate_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    def _raise(*_a, **_k):
        raise RateLimitError("slow down")

    monkeypatch.setattr(scraper, "check_connection", _raise)
    assert cli.main(["check"]) == cli.EXIT_RATE_LIMIT


def test_check_cmd_maps_scweet_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def _raise(*_a, **_k):
        raise ScweetError("generic")

    monkeypatch.setattr(scraper, "check_connection", _raise)
    assert cli.main(["check"]) == cli.EXIT_SCWEET


def test_check_cmd_success(monkeypatch: pytest.MonkeyPatch) -> None:
    def _ok(*_a, **_k):
        return {"name": "Test User", "followers_count": 42}

    monkeypatch.setattr(scraper, "check_connection", _ok)
    assert cli.main(["check"]) == cli.EXIT_OK


@pytest.mark.skipif(
    not os.getenv("TWEETSCAN_LIVE"),
    reason="live X call; set TWEETSCAN_LIVE=1 and AUTH_TOKEN in .env to run",
)
def test_check_connection_live() -> None:
    info = scraper.check_connection()
    assert isinstance(info, dict) and info
