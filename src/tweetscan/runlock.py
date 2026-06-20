"""Single-instance run lock via an exclusive lock file.

Prevents two overlapping runs (e.g. a slow run still going when the next cron
fires) from hitting the SQLite DB at once. Portable (no fcntl/msvcrt): relies on
``O_CREAT | O_EXCL``. A lock older than ``stale_after_s`` is assumed orphaned
(crashed run) and reclaimed.
"""

from __future__ import annotations

import contextlib
import os
import time
from collections.abc import Iterator
from pathlib import Path


class AlreadyRunning(RuntimeError):
    """Raised when another run already holds the lock."""


@contextlib.contextmanager
def single_instance(lock_path: Path | str, stale_after_s: float = 3600) -> Iterator[None]:
    """Hold an exclusive lock for the duration of the ``with`` block."""
    lock_path = Path(lock_path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)

    def _create() -> int:
        return os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)

    try:
        fd = _create()
    except FileExistsError:
        try:
            age = time.time() - lock_path.stat().st_mtime
        except FileNotFoundError:
            age = stale_after_s + 1  # vanished between checks - treat as free
        if age <= stale_after_s:
            raise AlreadyRunning(
                f"another run holds {lock_path} (age {int(age)}s); skipping"
            ) from None
        # Stale lock from a crashed run - reclaim it.
        with contextlib.suppress(FileNotFoundError):
            lock_path.unlink()
        try:
            fd = _create()
        except FileExistsError:  # lost a race to reclaim
            raise AlreadyRunning(f"another run holds {lock_path}; skipping") from None

    try:
        with os.fdopen(fd, "w") as f:
            f.write(f"{os.getpid()} {int(time.time())}")
        yield
    finally:
        with contextlib.suppress(FileNotFoundError):
            lock_path.unlink()
