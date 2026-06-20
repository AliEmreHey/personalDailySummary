"""Centralized logging configuration.

Every entry point - CLI commands now, fetch jobs / the Telegram bot later -
calls ``setup_logging()`` once so output is consistent and honors LOG_LEVEL.
Keeping this in one place is the modular contract: phases add log calls via
``logging.getLogger(__name__)``; none of them configure logging themselves.
"""

from __future__ import annotations

import logging

from tweetscan.config import get_settings

_configured = False


def setup_logging(level: str | None = None) -> None:
    """Configure root logging once. Idempotent.

    Args:
        level: log level name (e.g. "DEBUG"). Falls back to LOG_LEVEL from
            config, then INFO if that is not a valid level name.
    """
    global _configured
    if _configured:
        return

    name = (level or get_settings().log_level).upper()
    resolved = getattr(logging, name, logging.INFO)

    logging.basicConfig(
        level=resolved,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )

    # Quiet noisy third-party loggers unless we are explicitly debugging:
    # - Scweet logs a block per fetch.
    # - httpx logs the request URL at INFO, which for Telegram includes the bot
    #   token (.../bot<TOKEN>/sendMessage) - keep it out of logs.
    if resolved > logging.DEBUG:
        for name in ("Scweet", "httpx", "httpcore"):
            logging.getLogger(name).setLevel(logging.WARNING)

    _configured = True
