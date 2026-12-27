"""Validated Pydantic model and orjson serialization for settings/settings.json."""

from __future__ import annotations

from typing import Any

import orjson
from pydantic import BaseModel, ConfigDict


class UserSettings(BaseModel):
    """Typed model for persistent user preferences (stored in settings/settings.json)."""

    model_config = ConfigDict(extra="ignore")

    pg_bin_path: str = ""
    oracle_bin_path: str = ""
    use_wsl: bool = False
    wsl_distro: str | None = None

    theme: str = "Grey (Default)"
    default_connection_id: int | str | None = None
    confirm_tab_close: bool = True
    restore_session_on_startup: bool = True

    editor_font_family: str = "JetBrains Mono"
    editor_font_size: int = 10
    editor_tab_size: int = 4
    editor_word_wrap: bool = False
    editor_line_numbers: bool = True
    editor_auto_uppercase: bool = True
    editor_autocomplete: bool = True
    editor_highlight_line: bool = True
    editor_keyword_casing: str = "UPPERCASE"
    editor_identifier_casing: str = "Preserve (As-is)"
    editor_auto_close_chars: bool = True
    editor_auto_indent: bool = True

    query_timeout_sec: int = 300
    default_row_limit: str = "No Limit"

    grid_null_text: str = "NULL"
    grid_datetime_format: str = "YYYY-MM-DD HH:mm:ss"
    grid_page_size: str = "100"
    grid_show_row_numbers: bool = True
    grid_copy_headers: bool = True

    ai_provider: str = "OpenAI"
    ai_model: str = ""
    ai_api_key: str = ""
    ai_base_url: str = ""

    def apply_to(self, main_window: Any) -> None:
        """Apply all preference fields onto *main_window*."""
        for field in self.__class__.model_fields:
            setattr(main_window, field, getattr(self, field))

    @classmethod
    def from_main_window(cls, main_window: Any) -> "UserSettings":
        """Build a UserSettings instance from attributes on *main_window*."""
        defaults = cls()
        payload = {
            field: getattr(main_window, field, getattr(defaults, field))
            for field in cls.model_fields
        }
        return cls.model_validate(payload)


def loads_settings(raw_bytes: bytes) -> UserSettings:
    """Parse raw JSON bytes with orjson and validate via UserSettings."""
    data = orjson.loads(raw_bytes)
    if not isinstance(data, dict):
        return UserSettings()
    return UserSettings.model_validate(data)


def dumps_settings(payload: UserSettings | dict[str, Any]) -> bytes:
    """Validate *payload* as UserSettings and serialize with orjson (secrets excluded)."""
    model = payload if isinstance(payload, UserSettings) else UserSettings.model_validate(payload)
    data = model.model_dump(mode="json")
    data.pop("ai_api_key", None)
    return orjson.dumps(
        data,
        option=orjson.OPT_INDENT_2 | orjson.OPT_NON_STR_KEYS,
    )
