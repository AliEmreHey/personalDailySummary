"""Telegram transport: send a message to a chat via the Bot API.

Isolated here so nothing else in the app knows about Telegram. Send-only
(no polling) - a single HTTPS POST to sendMessage.
"""

from __future__ import annotations

import logging
import time

import httpx

from tweetscan.config import Settings, get_settings

log = logging.getLogger(__name__)

TELEGRAM_API = "https://api.telegram.org"
# Telegram hard limit is 4096 chars/message; stay under it with headroom.
_CHUNK_LIMIT = 3800
_MAX_RETRIES = 3          # for 429 / transient network errors
_NETWORK_BACKOFF_S = 2.0
_MAX_RETRY_AFTER_S = 30   # cap on a server-supplied 429 retry_after


class MissingTelegramConfig(RuntimeError):
    """Raised when the bot token or chat id is not configured."""


class TelegramError(RuntimeError):
    """Raised when the Telegram API call fails."""


def split_message(text: str, limit: int = _CHUNK_LIMIT) -> list[str]:
    """Split text into <=limit-char chunks on line boundaries (Telegram limit)."""
    chunks: list[str] = []
    current = ""
    for line in text.split("\n"):
        # A single over-long line: flush, then hard-split it.
        if len(line) > limit:
            if current:
                chunks.append(current)
                current = ""
            for i in range(0, len(line), limit):
                chunks.append(line[i : i + limit])
            continue
        if current and len(current) + 1 + len(line) > limit:
            chunks.append(current)
            current = line
        else:
            current = f"{current}\n{line}" if current else line
    if current:
        chunks.append(current)
    return chunks or [""]


def _retry_after(resp: httpx.Response) -> float:
    """Seconds to wait per a Telegram 429 response, capped."""
    try:
        secs = float(resp.json().get("parameters", {}).get("retry_after", 1))
    except Exception:  # noqa: BLE001 - any parse issue -> default
        secs = 1.0
    return min(max(secs, 1.0), _MAX_RETRY_AFTER_S)


def _post(text: str, settings: Settings, timeout: float) -> None:
    url = f"{TELEGRAM_API}/bot{settings.telegram_bot_token}/sendMessage"
    payload = {
        "chat_id": settings.telegram_chat_id,
        "text": text,
        "disable_web_page_preview": True,
    }
    for attempt in range(_MAX_RETRIES + 1):
        try:
            resp = httpx.post(url, json=payload, timeout=timeout)
        except httpx.HTTPError as e:  # transient network error - back off and retry
            if attempt < _MAX_RETRIES:
                time.sleep(_NETWORK_BACKOFF_S)
                continue
            raise TelegramError(f"request failed after retries: {e}") from e

        if resp.status_code == 429 and attempt < _MAX_RETRIES:  # rate limited
            time.sleep(_retry_after(resp))
            continue
        if resp.status_code != 200:
            raise TelegramError(f"Telegram API {resp.status_code}: {resp.text[:200]}")
        if not resp.json().get("ok"):
            raise TelegramError(f"Telegram API not ok: {resp.text[:200]}")
        return

    raise TelegramError("Telegram rate limit: retries exhausted")


def send_message(
    text: str, settings: Settings | None = None, *, timeout: float = 15.0
) -> None:
    """Send ``text`` to the configured chat, split across messages if too long."""
    settings = settings or get_settings()
    if not settings.telegram_bot_token or not settings.telegram_chat_id:
        raise MissingTelegramConfig(
            "TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID must be set in .env."
        )

    chunks = split_message(text)
    for chunk in chunks:
        _post(chunk, settings, timeout)
    log.info("Digest sent to Telegram chat (%d message(s)).", len(chunks))
