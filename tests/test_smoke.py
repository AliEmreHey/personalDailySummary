"""Phase 0 smoke tests: the package imports and config loads with sane defaults.

These prove the scaffold is wired correctly before any Scweet / X code exists.
"""

from __future__ import annotations

from pathlib import Path

import tweetscan
from tweetscan.cli import main
from tweetscan.config import Settings, get_settings


def test_version_present() -> None:
    assert isinstance(tweetscan.__version__, str)
    assert tweetscan.__version__


def test_settings_load_with_defaults() -> None:
    settings = get_settings()
    assert isinstance(settings, Settings)
    assert settings.log_level  # default "INFO"
    assert isinstance(settings.data_dir, Path)
    assert isinstance(settings.db_path, Path)
    # auth_token is optional in Phase 0: None if no .env, str if the user set it.
    assert settings.auth_token is None or isinstance(settings.auth_token, str)


def test_get_settings_is_cached() -> None:
    assert get_settings() is get_settings()


def test_health_check_runs() -> None:
    # Pass explicit argv so argparse does not read pytest's sys.argv.
    assert main([]) == 0
    assert main(["health"]) == 0
