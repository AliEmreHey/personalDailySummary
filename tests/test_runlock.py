"""Tests for the single-instance run lock."""

from __future__ import annotations

import os
import time

import pytest

from tweetscan import cli
from tweetscan.config import Settings
from tweetscan.runlock import AlreadyRunning, single_instance


def test_lock_blocks_second_holder(tmp_path) -> None:
    lock = tmp_path / "x.lock"
    with single_instance(lock):
        assert lock.exists()
        with pytest.raises(AlreadyRunning):
            with single_instance(lock):
                pass
    assert not lock.exists()  # released on exit


def test_lock_reacquire_after_release(tmp_path) -> None:
    lock = tmp_path / "x.lock"
    with single_instance(lock):
        pass
    with single_instance(lock):  # free again
        assert lock.exists()


def test_lock_reclaims_stale(tmp_path) -> None:
    lock = tmp_path / "x.lock"
    lock.write_text("999999 0")
    old = time.time() - 7200
    os.utime(lock, (old, old))  # make it look 2h old
    with single_instance(lock, stale_after_s=3600):  # stale -> reclaimed
        assert lock.exists()


def test_locked_command_exits_when_held(monkeypatch, tmp_path) -> None:
    (tmp_path / ".tweetscan.lock").write_text("1 0")  # fresh lock held by "another run"
    monkeypatch.setattr(
        cli, "get_settings",
        lambda: Settings(_env_file=None, data_dir=tmp_path, db_path=tmp_path / "db.sqlite"),
    )
    assert cli.main(["digest"]) == cli.EXIT_LOCKED
