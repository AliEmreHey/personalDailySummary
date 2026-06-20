"""Tests for centralized logging setup."""

from __future__ import annotations

import logging

import tweetscan.logsetup as logsetup


def test_setup_logging_idempotent(monkeypatch) -> None:
    # Reset the module guard so the test controls configuration.
    monkeypatch.setattr(logsetup, "_configured", False)
    logsetup.setup_logging("DEBUG")
    assert logsetup._configured is True
    # Second call must not raise and must remain a no-op.
    logsetup.setup_logging("DEBUG")


def test_setup_logging_invalid_level_falls_back(monkeypatch) -> None:
    monkeypatch.setattr(logsetup, "_configured", False)
    # Should not raise on a nonsense level name.
    logsetup.setup_logging("NOT_A_LEVEL")
    assert isinstance(logging.getLogger().level, int)


def test_scweet_logger_quieted_at_info(monkeypatch) -> None:
    monkeypatch.setattr(logsetup, "_configured", False)
    logsetup.setup_logging("INFO")
    assert logging.getLogger("Scweet").level == logging.WARNING


def test_scweet_logger_verbose_at_debug(monkeypatch) -> None:
    monkeypatch.setattr(logsetup, "_configured", False)
    logging.getLogger("Scweet").setLevel(logging.NOTSET)
    logsetup.setup_logging("DEBUG")
    # At DEBUG we do not raise Scweet's floor; it stays unset (inherits root).
    assert logging.getLogger("Scweet").level != logging.WARNING
