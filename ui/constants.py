"""Shared UI timing, chunk-loading, and display cap constants."""

from __future__ import annotations



from db.constants import DEFAULT_QUERY_TIMEOUT_SEC

DEFAULT_QUERY_TIMEOUT_MS = DEFAULT_QUERY_TIMEOUT_SEC * 1000

DEFAULT_RESULT_CHUNK_PROFILES: list[dict[str, int | None]] = [
    {"max_rows": 2000, "initial_rows": 2000, "batch_rows": 2000},
    {"max_rows": 20000, "initial_rows": 500, "batch_rows": 500},
    {"max_rows": 100000, "initial_rows": 400, "batch_rows": 900},
    {"max_rows": None, "initial_rows": 300, "batch_rows": 1200},
]

RESULT_CHUNK_BACKPRESSURE_MS = 30
RESULT_CHUNK_IDLE_INTERVAL_MS = 0
RESULT_CHUNK_INACTIVE_TAB_MS = 60
PROCESS_REFRESH_DEBOUNCE_MS = 50
