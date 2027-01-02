"""Background QRunnable workers and fast cache helpers for Unified Views."""

from __future__ import annotations

import os
import re
import time
from typing import Any

import duckdb
from PySide6.QtCore import QObject, QRunnable, Signal

import db
from db.catalog import pg_queries
from db.inspection.query_builders import (
    build_create_unified_view_sql,
    build_drop_unified_object_sql,
    build_unified_view_preview_sql,
)
from db.connection_pool import invalidate_uds_pool
from db.connectors import (
    get_connector,
    is_oracle,
    is_postgres,
    normalize_connector_code,
)
from db.engines.duckdb_manager import DuckDBManager


def _format_sync_mode(ds: dict[str, Any]) -> str:
    stype = normalize_connector_code(ds.get("source_type") or "POSTGRES")
    spec = get_connector(stype)
    if spec and spec.is_file_based:
        return "File"
    if (is_oracle(stype) or stype in ("SERVICENOW", "SALESFORCE")) and (ds.get("sync_mode") or "live").lower() == "cached":
        return "Cached"
    return "Live"


def extract_sources_from_uds_cache(
    conn_data: dict[str, Any],
    cached_schema_data: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Build Sources Explorer payload directly from the UDP tree's already-loaded schema cache."""
    sources_payload: list[dict[str, Any]] = []

    if cached_schema_data and cached_schema_data.get("data_sources"):
        for entry in cached_schema_data.get("data_sources", []):
            ds = entry.get("ds_data") or {}
            raw_name = ds.get("alias") or ds.get("short_name") or ds.get("source_name") or ds.get("name") or "source"
            alias = DuckDBManager.sanitize_alias(raw_name)
            display_name = ds.get("display_name") or ds.get("name") or alias
            stype = (ds.get("source_type") or "POSTGRES").upper()
            mode = ds.get("mode_label") or _format_sync_mode(ds)
            if mode == "Local File":
                mode = "File"

            schemas_map = entry.get("schemas") or {}
            schemas_dict: dict[str, list[dict[str, Any]]] = {}
            for sch_name, tbls in schemas_map.items():
                schemas_dict[sch_name] = [
                    {
                        "name": t.get("name", ""),
                        "type": (t.get("type") or "TABLE").upper(),
                        "columns": [],
                    }
                    for t in (tbls or [])
                    if t.get("name")
                ]

            if not schemas_dict and entry.get("foreign_tables"):
                for ft in entry.get("foreign_tables", []):
                    t_name = ft.get("table_name", "")
                    if not t_name:
                        continue
                    sch_name = ft.get("schema_name") or "main"
                    schemas_dict.setdefault(sch_name, []).append({
                        "name": t_name,
                        "type": (ft.get("table_type") or "TABLE").upper(),
                        "columns": [],
                    })

            sources_payload.append({
                "alias": alias,
                "display_name": display_name,
                "source_type": stype,
                "sync_mode": mode,
                "ok": bool(ds.get("is_healthy", True)),
                "ds_data": ds,
                "schemas": schemas_dict,
            })
        return sources_payload

    # Fallback when opened without a preloaded tree cache: read only configured selected_tables.
    conn_id = conn_data.get("id")
    raw_sources = db.get_data_sources_by_connection(conn_id) if conn_id else []
    for ds in raw_sources:
        raw_name = ds.get("alias") or ds.get("short_name") or ds.get("source_name") or ds.get("name") or "source"
        alias = DuckDBManager.sanitize_alias(raw_name)
        stype = (ds.get("source_type") or "POSTGRES").upper()
        schemas_dict = {}
        for item in ds.get("selected_tables") or []:
            if not isinstance(item, dict):
                continue
            tbl = item.get("table") or item.get("name") or item.get("table_name") or ""
            if not tbl:
                continue
            sch = item.get("schema") or item.get("schema_name") or "main"
            schemas_dict.setdefault(sch, []).append({
                "name": tbl,
                "type": (item.get("type") or item.get("table_type") or "TABLE").upper(),
                "columns": [],
            })
        sources_payload.append({
            "alias": alias,
            "display_name": ds.get("display_name") or ds.get("name") or alias,
            "source_type": stype,
            "sync_mode": _format_sync_mode(ds),
            "ok": True,
            "ds_data": ds,
            "schemas": schemas_dict,
        })
    return sources_payload


class UnifiedViewWorkerSignals(QObject):
    """Qt signals emitted by unified view background workers."""

    finished = Signal(object)
    error = Signal(str)


class UnifiedViewTableColumnsWorker(QRunnable):
    """Lazily fetches column metadata for a single table added to the canvas."""

    def __init__(
        self,
        node_id: str,
        conn_data: dict[str, Any],
        ds_data: dict[str, Any],
        source_alias: str,
        schema_name: str,
        table_name: str,
    ) -> None:
        super().__init__()
        self.node_id = node_id
        self.conn_data = dict(conn_data or {})
        self.ds_data = dict(ds_data or {})
        self.source_alias = source_alias
        self.schema_name = schema_name
        self.table_name = table_name
        self.signals = UnifiedViewWorkerSignals()

    def run(self) -> None:
        try:
            cols = self._fetch_columns()
            self.signals.finished.emit({"node_id": self.node_id, "columns": cols})
        except Exception as exc:
            self.signals.error.emit(str(exc))

    def _fetch_columns(self) -> list[dict[str, str]]:
        stype = normalize_connector_code(self.ds_data.get("source_type") or self.ds_data.get("db_type") or "")
        sync_mode = (self.ds_data.get("sync_mode") or "live").lower()

        if is_postgres(stype) and sync_mode != "cached":
            pg_conn = None
            try:
                pg_conn = db.get_pooled_postgres_connection(self.ds_data)
                if pg_conn:
                    cur = pg_conn.cursor()
                    cur.execute(
                        pg_queries.GET_TABLE_COLUMN_NAMES_AND_TYPES,
                        (f'"{self.schema_name or "public"}"."{self.table_name}"',),
                    )
                    rows = cur.fetchall()
                    cur.close()
                    if rows:
                        return [{"name": str(r[0]), "type": str(r[1])} for r in rows]
            except Exception:
                pass
            finally:
                if pg_conn is not None:
                    try:
                        db.return_pooled_postgres_connection(self.ds_data, conn=pg_conn)
                    except Exception:
                        pass

        if is_oracle(stype) and sync_mode != "cached":
            try:
                ora_rows = DuckDBManager.describe_uds_oracle_table(
                    self.ds_data, self.schema_name, self.table_name
                )
                if ora_rows:
                    return [{"name": str(r[0]), "type": str(r[1])} for r in ora_rows]
            except Exception:
                pass

        if stype == "SERVICENOW":
            try:
                from db.engines.servicenow_metadata import fetch_servicenow_columns
                sn_cols = fetch_servicenow_columns(self.ds_data, self.table_name)
                if sn_cols:
                    return [{"name": str(c["name"]), "type": str(c.get("type", "VARCHAR"))} for c in sn_cols]
            except Exception:
                pass

        if stype == "SALESFORCE":
            try:
                linked_id = self.ds_data.get("linked_connection_id") or self.ds_data.get("id") or "default"
                sf_path = DuckDBManager.get_salesforce_duckdb_path(linked_id)
                if sf_path and os.path.exists(sf_path):
                    escaped_table = str(self.table_name).replace('"', '""')
                    with duckdb.connect(sf_path, read_only=True) as sf_conn:
                        sf_rows = sf_conn.execute(f'DESCRIBE main."{escaped_table}"').fetchall()
                    if sf_rows:
                        return [{"name": str(row[0]), "type": str(row[1] or "VARCHAR")} for row in sf_rows]
            except Exception:
                pass
            try:
                from db.engines.salesforce_metadata import (
                    extract_salesforce_params,
                    fetch_salesforce_columns,
                )
                sf_cols = fetch_salesforce_columns(
                    table_name=self.table_name,
                    **extract_salesforce_params(self.ds_data),
                )
                if sf_cols:
                    return [{"name": str(c["name"]), "type": str(c.get("type", "VARCHAR"))} for c in sf_cols]
            except Exception:
                pass

        uds_conn = None
        try:
            from db.engines.unified_view_builder import SourceTableNode

            cfg = dict(self.conn_data)
            if sync_mode != "cached":
                cfg["storage_mode"] = "memory"
            sources = [self.ds_data] if self.ds_data else None
            uds_conn, _ = DuckDBManager.create_uds_session(cfg, data_sources=sources)
            qual = SourceTableNode(
                node_id="tmp",
                source_alias=self.source_alias,
                source_type=stype or "POSTGRES",
                sync_mode=sync_mode,
                schema_name=self.schema_name,
                table_name=self.table_name,
                table_alias="t",
            ).qualified_name()
            rows = DuckDBManager.describe_uds_table(
                uds_conn, self.ds_data, self.schema_name, self.table_name, qual
            )
            return [{"name": str(r[0]), "type": str(r[1] or "ANY")} for r in rows]
        finally:
            if uds_conn is not None:
                try:
                    uds_conn.close()
                except Exception:
                    pass


class UnifiedViewValidateWorker(QRunnable):
    """Validates a unified view SELECT query and infers output columns."""

    def __init__(self, conn_data: dict[str, Any], select_sql: str) -> None:
        super().__init__()
        self.conn_data = dict(conn_data or {})
        self.select_sql = select_sql
        self.signals = UnifiedViewWorkerSignals()

    def run(self) -> None:
        uds_conn = None
        try:
            conn_id = self.conn_data.get("id")
            raw_sources = db.get_data_sources_by_connection(conn_id) if conn_id else []
            sources_to_mount = _filter_referenced_sources(raw_sources, self.select_sql) or raw_sources
            uds_conn = db.create_uds_connection(
                self.conn_data,
                data_sources=sources_to_mount,
                query=self.select_sql,
            )
            columns = DuckDBManager.validate_unified_view_sql(uds_conn, self.select_sql)
            self.signals.finished.emit({"columns": columns})
        except Exception as exc:
            self.signals.error.emit(str(exc))
        finally:
            if uds_conn is not None:
                try:
                    uds_conn.close()
                except Exception:
                    pass


class UnifiedViewPreviewWorker(QRunnable):
    """Executes a bounded preview query (LIMIT 50) for a unified view."""

    def __init__(self, conn_data: dict[str, Any], select_sql: str, limit: int = 50) -> None:
        super().__init__()
        self.conn_data = dict(conn_data or {})
        self.select_sql = select_sql
        self.limit = max(1, min(int(limit), 500))
        self.signals = UnifiedViewWorkerSignals()

    def run(self) -> None:
        uds_conn = None
        try:
            cleaned = (self.select_sql or "").strip().rstrip(";")
            if not cleaned:
                raise ValueError("SQL definition is empty.")
            conn_id = self.conn_data.get("id")
            raw_sources = db.get_data_sources_by_connection(conn_id) if conn_id else []
            sources_to_mount = _filter_referenced_sources(raw_sources, cleaned) or raw_sources
            uds_conn = db.create_uds_connection(
                self.conn_data,
                data_sources=sources_to_mount,
                query=cleaned,
            )

            t0 = time.perf_counter()
            cursor = uds_conn.execute(build_unified_view_preview_sql(cleaned, self.limit))
            columns = [desc[0] for desc in (cursor.description or [])]
            rows = cursor.fetchall()
            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            self.signals.finished.emit({
                "columns": columns,
                "rows": rows,
                "elapsed_ms": elapsed_ms,
            })
        except Exception as exc:
            self.signals.error.emit(str(exc))
        finally:
            if uds_conn is not None:
                try:
                    uds_conn.close()
                except Exception:
                    pass


def _filter_referenced_sources(
    raw_sources: list[dict[str, Any]],
    select_sql: str,
) -> list[dict[str, Any]]:
    """Return only data sources whose sanitized alias appears in select_sql."""
    sql_lower = (select_sql or "").lower()
    if not sql_lower:
        return []
    matched: list[dict[str, Any]] = []
    for ds in raw_sources:
        raw_name = ds.get("alias") or ds.get("short_name") or ds.get("source_name") or ds.get("name") or "source"
        alias = DuckDBManager.sanitize_alias(raw_name).lower()
        if alias and re.search(rf"\b{re.escape(alias)}\b", sql_lower):
            matched.append(ds)
    return matched


class UnifiedViewSaveWorker(QRunnable):
    """Persists a CREATE OR REPLACE VIEW / TABLE in the UDP DuckDB workspace."""

    def __init__(
        self,
        conn_data: dict[str, Any],
        view_name: str,
        schema_name: str,
        select_sql: str,
        is_cached: bool = False,
        original_view_name: str | None = None,
        original_schema_name: str | None = None,
    ) -> None:
        super().__init__()
        self.conn_data = dict(conn_data or {})
        self.view_name = view_name
        self.schema_name = schema_name
        self.select_sql = select_sql
        self.is_cached = is_cached
        self.original_view_name = (original_view_name or "").strip() or None
        self.original_schema_name = (original_schema_name or "").strip() or None
        self.signals = UnifiedViewWorkerSignals()

    def _check_name_conflict(
        self,
        conn_id: int | str | None,
        uds_conn: Any | None = None,
        raw_sources: list[dict[str, Any]] | None = None,
    ) -> None:
        """Raise ValueError if another unified view with the same name exists in this UDP connection."""
        if not conn_id:
            return
        target_name = self.view_name.strip()
        target_schema = (self.schema_name or "main").strip()
        target_key = (target_schema.lower(), target_name.lower())

        if self.original_view_name:
            orig_schema = (self.original_schema_name or target_schema).strip()
            if (orig_schema.lower(), self.original_view_name.lower()) == target_key:
                return

        existing_keys: set[tuple[str, str]] = {
            (
                str(v.get("schema_name") or "main").strip().lower(),
                str(v.get("view_name") or "").strip().lower(),
            )
            for v in db.get_unified_views_by_connection(conn_id)
            if v.get("view_name")
        }

        if uds_conn is not None:
            attached_aliases = {
                DuckDBManager.sanitize_alias(
                    d.get("alias") or d.get("short_name") or d.get("source_name") or d.get("name") or "source"
                )
                for d in (raw_sources or [])
            }
            catalog = DuckDBManager.list_uds_catalog(uds_conn, hide_system=False)
            for cat_name, sch_dict in catalog.items():
                if cat_name not in attached_aliases:
                    for sch_name in ("main", "uds_views"):
                        for obj in sch_dict.get(sch_name, []):
                            existing_keys.add((str(sch_name).lower(), str(obj["name"]).lower()))

        if target_key in existing_keys:
            raise ValueError(
                f"A unified view named '{target_name}' already exists in this UDP connection. "
                "Please choose a different name."
            )

    def run(self) -> None:
        uds_conn = None
        try:
            conn_id = self.conn_data.get("id")
            raw_sources = db.get_data_sources_by_connection(conn_id) if conn_id else []
            sources_to_mount = _filter_referenced_sources(raw_sources, self.select_sql)
            session_cfg = dict(self.conn_data)

            if self.is_cached:
                self._check_name_conflict(conn_id)
                if conn_id:
                    invalidate_uds_pool(conn_id)
                    session_cfg["storage_mode"] = "persistent"
                uds_conn, _ = DuckDBManager.create_uds_session(session_cfg, data_sources=sources_to_mount)
                self._check_name_conflict(conn_id, uds_conn=uds_conn, raw_sources=raw_sources)
                ddl = DuckDBManager.create_or_replace_unified_view(
                    uds_conn=uds_conn,
                    view_name=self.view_name,
                    schema_name=self.schema_name,
                    select_sql=self.select_sql,
                    is_cached=True,
                )
                if conn_id and self.original_view_name:
                    old_schema = self.original_schema_name or self.schema_name
                    db.delete_unified_view(conn_id, self.original_view_name, old_schema)
            else:
                if not conn_id:
                    raise ValueError("Cannot save virtual Unified View without a connection ID.")
                self._check_name_conflict(conn_id)
                uds_conn = db.create_uds_connection(
                    session_cfg,
                    data_sources=sources_to_mount or raw_sources,
                    query=self.select_sql,
                )
                DuckDBManager.validate_unified_view_sql(uds_conn, self.select_sql)
                db.upsert_unified_view(
                    connection_id=conn_id,
                    view_name=self.view_name,
                    schema_name=self.schema_name,
                    select_sql=self.select_sql,
                )
                DuckDBManager.create_or_replace_unified_view(
                    uds_conn=uds_conn,
                    view_name=self.view_name,
                    schema_name=self.schema_name,
                    select_sql=self.select_sql,
                    is_cached=False,
                )
                old_name = self.original_view_name
                old_schema = self.original_schema_name or self.schema_name
                if old_name and (
                    old_name.lower() != self.view_name.strip().lower()
                    or old_schema.lower() != self.schema_name.strip().lower()
                ):
                    db.delete_unified_view(conn_id, old_name, old_schema)
                    uds_conn.execute(build_drop_unified_object_sql(old_schema, old_name, is_table=False))
                ddl = build_create_unified_view_sql(self.schema_name, self.view_name, self.select_sql)

            self.signals.finished.emit({
                "view_name": self.view_name,
                "schema_name": self.schema_name,
                "ddl": ddl,
                "is_cached": self.is_cached,
            })
        except Exception as exc:
            self.signals.error.emit(str(exc))
        finally:
            if uds_conn is not None:
                try:
                    uds_conn.close()
                except Exception:
                    pass


class UnifiedViewsListWorker(QRunnable):
    """Reads virtual Unified Views from hierarchy.db and cached objects from DuckDB."""

    def __init__(self, conn_data: dict[str, Any]) -> None:
        super().__init__()
        self.conn_data = dict(conn_data or {})
        self.signals = UnifiedViewWorkerSignals()

    def run(self) -> None:
        uds_conn = None
        try:
            conn_id = self.conn_data.get("id")
            if not conn_id:
                self.signals.finished.emit([])
                return
            unified_views: list[dict[str, Any]] = []
            seen: set[tuple[str, str]] = set()
            for v in db.get_unified_views_by_connection(conn_id):
                key = (str(v.get("schema_name", "")).lower(), str(v.get("view_name", "")).lower())
                if key not in seen:
                    seen.add(key)
                    unified_views.append(v)

            uds_db_path = DuckDBManager.get_uds_duckdb_path(conn_id)
            if uds_db_path and os.path.exists(uds_db_path):
                raw_sources = db.get_data_sources_by_connection(conn_id) or []
                attached_aliases = {
                    DuckDBManager.sanitize_alias(
                        d.get("alias") or d.get("short_name") or d.get("source_name") or d.get("name") or "source"
                    )
                    for d in raw_sources
                }
                session_cfg = dict(self.conn_data)
                session_cfg["storage_mode"] = "persistent"
                uds_conn, _ = DuckDBManager.create_uds_session(session_cfg, data_sources=[])
                catalog = DuckDBManager.list_uds_catalog(uds_conn, hide_system=False)
                for cat_name, sch_dict in catalog.items():
                    if cat_name not in attached_aliases:
                        for sch_name in ("main", "uds_views"):
                            for obj in sch_dict.get(sch_name, []):
                                key = (str(sch_name).lower(), str(obj["name"]).lower())
                                if key not in seen:
                                    seen.add(key)
                                    unified_views.append({
                                        "view_name": obj["name"],
                                        "schema_name": sch_name,
                                        "object_type": obj["type"],
                                    })
            self.signals.finished.emit(unified_views)
        except Exception as exc:
            self.signals.error.emit(str(exc))
        finally:
            if uds_conn is not None:
                try:
                    uds_conn.close()
                except Exception:
                    pass
