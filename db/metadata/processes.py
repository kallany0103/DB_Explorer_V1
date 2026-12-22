"""Metadata DB helpers for tracking background processes in ``usf_processes``."""

from __future__ import annotations

import datetime
import sqlite3
from typing import Any

from db.db_connections import DB_FILE

_TIMESTAMP_FMT = "%Y-%m-%d, %I:%M:%S %p"


def record_process_started(
    process_id: str,
    data: dict[str, Any],
    target_conn_id: Any = None,
) -> None:
    """Insert a newly started process row, clearing stale Running rows for the same server."""
    with sqlite3.connect(DB_FILE) as conn:
        cursor = conn.cursor()
        if target_conn_id:
            cursor.execute(
                """
                DELETE FROM usf_processes
                WHERE status = 'Running'
                  AND server = (
                      SELECT short_name FROM usf_connections WHERE id = ?
                  )
                """,
                (target_conn_id,),
            )
        cursor.execute(
            """
            INSERT OR REPLACE INTO usf_processes
            (pid, process_name, type, status, server, object, time_taken, start_time, end_time, details)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                process_id,
                data.get("process_name", ""),
                data.get("type", ""),
                "Running",
                data.get("server", ""),
                data.get("object", ""),
                0.0,
                datetime.datetime.now().strftime(_TIMESTAMP_FMT),
                "",
                data.get("details", ""),
            ),
        )


def mark_process_finished(process_id: str, message: str, time_taken: float) -> None:
    """Mark a process row as Successful, preserving Backup/Restore details."""
    with sqlite3.connect(DB_FILE) as conn:
        conn.execute(
            """
            UPDATE usf_processes
            SET status = ?,
                time_taken = ?,
                end_time = ?,
                details = CASE
                    WHEN type LIKE '%Backup%' OR type LIKE '%Restore%' THEN details
                    ELSE ?
                END
            WHERE pid = ?
            """,
            (
                "Successful",
                time_taken,
                datetime.datetime.now().strftime(_TIMESTAMP_FMT),
                message,
                process_id,
            ),
        )


def mark_process_error(process_id: str, error_message: str) -> None:
    """Mark a process row as Error with the supplied error details."""
    with sqlite3.connect(DB_FILE) as conn:
        conn.execute(
            """
            UPDATE usf_processes
            SET status = ?, end_time = ?, details = ?
            WHERE pid = ?
            """,
            (
                "Error",
                datetime.datetime.now().strftime(_TIMESTAMP_FMT),
                error_message,
                process_id,
            ),
        )


def list_processes() -> list[tuple[Any, ...]]:
    """Return all process rows ordered by most recent start_time."""
    with sqlite3.connect(DB_FILE) as conn:
        return conn.execute(
            """
            SELECT pid, process_name, type, status, server, object, time_taken, start_time, end_time, details
            FROM usf_processes
            ORDER BY start_time DESC
            """
        ).fetchall()
