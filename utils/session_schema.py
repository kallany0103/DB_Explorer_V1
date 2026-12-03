"""Validated Pydantic schema and orjson serialization for session_state.json."""

from __future__ import annotations

from typing import Any

import orjson
from pydantic import BaseModel, ConfigDict, Field, field_validator


class SessionState(BaseModel):
    """Typed schema for persisted MainWindow workspace/session state."""

    model_config = ConfigDict(extra="ignore")

    is_maximized: bool = False
    window_geometry: str = ""
    window_state: str = ""
    window_rect: list[int] | None = None

    saved_tree_paths: list[list[Any]] = Field(default_factory=list)
    saved_selection_name: str | None = None
    saved_selection_info: list[Any] | None = None
    current_conn_id: Any = None
    schema_states: dict[str, dict[str, Any]] = Field(default_factory=dict)
    tabs: list[dict[str, Any]] = Field(default_factory=list)
    active_tab_index: int = 0

    @field_validator("schema_states", mode="before")
    @classmethod
    def _coerce_schema_state_keys(cls, value: Any) -> dict[str, dict[str, Any]]:
        if not isinstance(value, dict):
            return {}
        return {str(k): v for k, v in value.items() if isinstance(v, dict)}


def loads_session(raw_bytes: bytes) -> SessionState:
    """Parse raw JSON bytes with orjson and validate via SessionState."""
    data = orjson.loads(raw_bytes)
    if not isinstance(data, dict):
        return SessionState()
    return SessionState.model_validate(data)


def dumps_session(payload: SessionState | dict[str, Any]) -> bytes:
    """Validate *payload* as SessionState and serialize with orjson."""
    model = payload if isinstance(payload, SessionState) else SessionState.model_validate(payload)
    return orjson.dumps(
        model.model_dump(mode="json"),
        option=orjson.OPT_INDENT_2 | orjson.OPT_NON_STR_KEYS,
    )
