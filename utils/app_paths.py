"""OS-appropriate application data, config, and log directory helpers."""

from __future__ import annotations

import sys
from pathlib import Path

import platformdirs

from app_info import APP_NAME

_APP_NAME = APP_NAME
_PROJECT_ROOT = Path(__file__).resolve().parent.parent


def get_user_data_dir() -> Path:
    """Return the writable data directory for databases and local caches."""
    if getattr(sys, "frozen", False):
        return Path(platformdirs.user_data_dir(_APP_NAME, appauthor=False, roaming=True))
    return _PROJECT_ROOT


def get_user_config_dir() -> Path:
    """Return the writable configuration directory (e.g. session_state.json)."""
    if getattr(sys, "frozen", False):
        return Path(platformdirs.user_config_dir(_APP_NAME, appauthor=False, roaming=True))
    return _PROJECT_ROOT


def get_user_log_dir() -> Path:
    """Return the writable directory for diagnostic log files."""
    if getattr(sys, "frozen", False):
        return Path(platformdirs.user_log_dir(_APP_NAME, appauthor=False))
    return _PROJECT_ROOT / "logs"


def get_history_dir() -> Path:
    """Return the writable directory for embedded terminal history files."""
    history_dir = get_user_data_dir() / "history"
    history_dir.mkdir(parents=True, exist_ok=True)
    return history_dir


def get_session_file_path() -> str:
    """Return the full path to session_state.json, ensuring its parent exists."""
    cfg_dir = get_user_config_dir()
    cfg_dir.mkdir(parents=True, exist_ok=True)
    return str(cfg_dir / "session_state.json")


def get_settings_file_path() -> str:
    """Return the full path to settings/settings.json, ensuring its folder exists."""
    settings_dir = get_user_config_dir() / "settings"
    settings_dir.mkdir(parents=True, exist_ok=True)
    return str(settings_dir / "settings.json")
