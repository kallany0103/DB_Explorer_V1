"""Persisted lightweight metadata cache for Unified Data Plane (UDP) schemas.

Stores only schema/table/view names and status metadata in ``hierarchy.db`` so
opening a UDP workspace renders immediately while background revalidation checks
for live changes. Credentials and passwords are never persisted here.
"""

from datetime import datetime, timezone
import json
import sqlite3 as sqlite
from typing import Any

from db.db_connections import DB_FILE
from db.metadata.retrieval import get_data_sources_by_connection


def _sanitize_cache_payload(data: dict[str, Any]) -> dict[str, Any]:
    """Extract only non-sensitive schema metadata for disk persistence."""
    sources_meta: dict[str, dict[str, Any]] = {}
    for entry in data.get("data_sources") or []:
        ds_data = entry.get("ds_data") or {}
        ds_id = ds_data.get("id")
        alias = str(
            ds_data.get("alias")
            or ds_data.get("short_name")
            or ds_data.get("source_name")
            or ds_data.get("name")
            or ""
        )
        key = str(ds_id) if ds_id is not None else f"alias:{alias}"
        sources_meta[key] = {
            "id": ds_id,
            "alias": alias,
            "is_healthy": bool(ds_data.get("is_healthy", True)),
            "health_error": ds_data.get("health_error"),
            "mode_label": ds_data.get("mode_label"),
            "schemas": entry.get("schemas") or {},
            "foreign_tables": entry.get("foreign_tables") or [],
        }

    unified_views = [
        {
            "view_name": uv.get("view_name"),
            "schema_name": uv.get("schema_name", "uds_views"),
            "object_type": uv.get("object_type", "VIEW"),
            "is_virtual": bool(uv.get("is_virtual", False)),
            "select_sql": uv.get("select_sql", ""),
        }
        for uv in (data.get("unified_views") or [])
        if uv.get("view_name")
    ]
    return {
        "sources": sources_meta,
        "unified_views": unified_views,
    }


def save_udp_schema_cache(connection_id: int | None, data: dict[str, Any], db_file: str = DB_FILE) -> None:
    """Persist lightweight UDP schema metadata for *connection_id*."""
    if not connection_id or not isinstance(data, dict):
        return
    payload = _sanitize_cache_payload(data)
    now = datetime.now(timezone.utc).isoformat()
    try:
        with sqlite.connect(db_file) as conn:
            conn.execute(
                """
                INSERT INTO usf_udp_schema_cache (connection_id, payload_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(connection_id) DO UPDATE SET
                    payload_json = excluded.payload_json,
                    updated_at = excluded.updated_at
                """,
                (int(connection_id), json.dumps(payload), now),
            )
            conn.commit()
    except sqlite.Error:
        pass


def load_udp_schema_cache(
    connection_id: int | None,
    conn_data: dict[str, Any],
    db_file: str = DB_FILE,
) -> dict[str, Any] | None:
    """Load persisted UDP schema metadata merged onto live data source rows."""
    if not connection_id:
        return None
    try:
        with sqlite.connect(db_file) as conn:
            row = conn.execute(
                "SELECT payload_json FROM usf_udp_schema_cache WHERE connection_id = ?",
                (int(connection_id),),
            ).fetchone()
    except sqlite.Error:
        return None
    if not row or not row[0]:
        return None
    try:
        payload = json.loads(row[0])
    except (ValueError, TypeError):
        return None

    sources_meta = payload.get("sources") or {}
    raw_sources = get_data_sources_by_connection(connection_id) or conn_data.get("usf_data_sources") or []
    entries: list[dict[str, Any]] = []
    for ds in raw_sources:
        ds_copy = dict(ds)
        ds_id = ds_copy.get("id")
        alias = str(
            ds_copy.get("alias")
            or ds_copy.get("short_name")
            or ds_copy.get("source_name")
            or ds_copy.get("name")
            or ""
        )
        meta = sources_meta.get(str(ds_id)) if ds_id is not None else None
        if meta is None:
            meta = sources_meta.get(f"alias:{alias}")
        if meta:
            ds_copy["is_healthy"] = bool(meta.get("is_healthy", True))
            ds_copy["health_error"] = meta.get("health_error")
            if meta.get("mode_label"):
                ds_copy["mode_label"] = meta["mode_label"]
            if meta.get("alias"):
                ds_copy["alias"] = meta["alias"]
            entries.append({
                "ds_data": ds_copy,
                "schemas": meta.get("schemas") or {},
                "foreign_tables": meta.get("foreign_tables") or [],
            })
        else:
            ds_copy["mode_label"] = "Loading..."
            entries.append({
                "ds_data": ds_copy,
                "schemas": {},
                "foreign_tables": [],
            })

    if not entries and not payload.get("unified_views"):
        return None

    return {
        "conn_data": conn_data,
        "data_sources": entries,
        "unified_views": payload.get("unified_views") or [],
        "_from_disk_cache": True,
    }


def delete_udp_schema_cache(connection_id: int | None, db_file: str = DB_FILE) -> None:
    """Remove persisted UDP schema metadata for *connection_id*."""
    if not connection_id:
        return
    try:
        with sqlite.connect(db_file) as conn:
            conn.execute(
                "DELETE FROM usf_udp_schema_cache WHERE connection_id = ?",
                (int(connection_id),),
            )
            conn.commit()
    except sqlite.Error:
        pass
