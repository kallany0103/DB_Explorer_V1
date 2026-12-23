# workers.py
import os
import time
import logging
import re
import shutil
import threading
from typing import Any
import sqlglot
from sqlglot import expressions as sqlglot_exp
import sqlparse
from PySide6.QtCore import QRunnable, QThread, Signal
import db
from ui.feature_flags import import_feature_symbol
from utils.export_utils import write_csv_chunks, write_xlsx_chunks
from db.inspection.query_builders import build_export_select_query, build_postgres_query_wrapper
from db.inspection.result_metadata import resolve_column_specs
from db.inspection.query_context import (
    resolve_object_writability,
    resolve_writable_table_context,
    strip_identifier_quotes,
    strip_sql_comments,
)
from workers.signals import (
    emit_process_error,
    emit_process_finished,
    emit_query_error,
    emit_query_finished,
)

DuckDBManager = (
    import_feature_symbol("unified_data_source", "db.engines.duckdb_manager", "DuckDBManager")
    or import_feature_symbol("connector_servicenow", "db.engines.duckdb_manager", "DuckDBManager")
)
get_synced_tables = import_feature_symbol("connector_servicenow", "db.engines.servicenow_dlt", "get_synced_tables")
sync_servicenow_table = import_feature_symbol("connector_servicenow", "db.engines.servicenow_dlt", "sync_servicenow_table")

logger = logging.getLogger(__name__)


def _fetch_cursor_rows(cursor, cancel_check=None, chunk_size: int = 1000) -> list:
    """Fetch cursor rows in chunks so large result sets remain responsive to cancellation."""
    rows: list = []
    while True:
        if cancel_check and cancel_check():
            break
        batch = cursor.fetchmany(chunk_size)
        if not batch:
            break
        rows.extend(batch)
    return rows


def _extract_servicenow_table_names(query: str) -> list[str]:
    """Return unique lowercase ServiceNow table names referenced in *query*."""
    cleaned = strip_sql_comments(query or "").strip()
    if not cleaned:
        return []
    try:
        parsed = sqlglot.parse(cleaned, read="duckdb")
        cte_names = {
            cte.alias_or_name.lower()
            for tree in parsed
            if tree is not None
            for cte in tree.find_all(sqlglot_exp.CTE)
            if cte.alias_or_name
        }
        tables = []
        for tree in parsed:
            if tree is None:
                continue
            for tbl in tree.find_all(sqlglot_exp.Table):
                schema = (tbl.db or "").strip().lower()
                name = (tbl.name or "").strip().lower()
                if not name or schema == "information_schema" or name in cte_names or name.startswith("information_schema"):
                    continue
                tables.append(name)
        return list(dict.fromkeys(tables))
    except Exception:
        pass

    pattern = re.compile(
        r'\b(?:from|join)\s+(?:(["`\[]?[a-zA-Z0-9_]+["`\]]?)\s*\.\s*)?("[^"]+"|`[^`]+`|\[[^\]]+\]|[a-zA-Z_][a-zA-Z0-9_]*)',
        re.IGNORECASE,
    )
    fallback = []
    for match in pattern.finditer(cleaned):
        schema = strip_identifier_quotes(match.group(1) or "").strip().lower()
        name = strip_identifier_quotes(match.group(2)).strip().lower()
        if name and schema != "information_schema" and not name.startswith("information_schema"):
            fallback.append(name)
    return list(dict.fromkeys(fallback))


def _ensure_servicenow_tables_synced(
    conn_data: dict,
    table_names: list[str],
    limit: int = 5000,
    force_resync: bool = False,
) -> None:
    """Sync any uncached (or forced) ServiceNow tables into local DuckDB."""
    targets = [t.strip().lower() for t in table_names if t and t.strip()]
    if not targets:
        return

    conn_id = conn_data.get("id") or conn_data.get("connection_id") or "default"
    db_path = DuckDBManager.get_servicenow_duckdb_path(conn_id)
    resolve_val = conn_data.get("resolve_display_values")
    target_schema = "main" if (resolve_val is None or bool(resolve_val)) else "_sn_raw_vals"
    synced = set() if force_resync else {t.lower() for t in get_synced_tables(db_path, schema_name=target_schema)}

    for tbl_name in targets:
        if tbl_name not in synced and not tbl_name.startswith("information_schema"):
            try:
                sync_servicenow_table(conn_data, tbl_name, limit=limit)
                synced.add(tbl_name)
            except Exception as sync_err:
                err_str = str(sync_err).strip()
                first_line = err_str.split("\n")[0][:150]
                logger.warning("ServiceNow auto-sync notice for %s: %s", tbl_name, first_line)
                if "500" in err_str or "snow_adc" in err_str:
                    inst = conn_data.get("instance_url", "")
                    raise ConnectionError(
                        f"ServiceNow instance {inst} is currently offline or hibernating. "
                        "Please wake up your instance at developer.servicenow.com."
                    ) from sync_err
                if force_resync:
                    raise
                raise ConnectionError(
                    f"Failed to sync table '{tbl_name}' from ServiceNow: {first_line}"
                ) from sync_err


def _extract_salesforce_table_names(query: str) -> list[str]:
    """Return unique Salesforce SObject names referenced in *query* (preserving case)."""
    cleaned = strip_sql_comments(query or "").strip()
    if not cleaned:
        return []
    seen: set[str] = set()
    tables: list[str] = []
    try:
        parsed = sqlglot.parse(cleaned, read="duckdb")
        cte_names = {
            cte.alias_or_name.lower()
            for tree in parsed
            if tree is not None
            for cte in tree.find_all(sqlglot_exp.CTE)
            if cte.alias_or_name
        }
        for tree in parsed:
            if tree is None:
                continue
            for tbl in tree.find_all(sqlglot_exp.Table):
                schema = (tbl.db or "").strip().lower()
                name = (tbl.name or "").strip()
                low = name.lower()
                if not name or schema == "information_schema" or low in cte_names or low.startswith("information_schema"):
                    continue
                if low not in seen:
                    seen.add(low)
                    tables.append(name)
        return tables
    except Exception:
        pass

    pattern = re.compile(
        r'\b(?:from|join)\s+(?:(["`\[]?[a-zA-Z0-9_]+["`\]]?)\s*\.\s*)?("[^"]+"|`[^`]+`|\[[^\]]+\]|[a-zA-Z_][a-zA-Z0-9_]*)',
        re.IGNORECASE,
    )
    for match in pattern.finditer(cleaned):
        schema = strip_identifier_quotes(match.group(1) or "").strip().lower()
        name = strip_identifier_quotes(match.group(2)).strip()
        low = name.lower()
        if name and schema != "information_schema" and not low.startswith("information_schema") and low not in seen:
            seen.add(low)
            tables.append(name)
    return tables


def _ensure_salesforce_tables_synced(
    conn_data: dict,
    table_names: list[str],
    limit: int = 5000,
    force_resync: bool = False,
) -> None:
    """Sync any uncached (or forced) Salesforce SObjects into local DuckDB."""
    targets = [t.strip() for t in table_names if t and t.strip()]
    if not targets:
        return

    from db.engines.duckdb_manager import DuckDBManager as _DuckDBManager
    from db.engines.salesforce_dlt import get_synced_tables as _sf_get_synced_tables
    from db.engines.salesforce_dlt import sync_salesforce_table as _sf_sync_table

    conn_id = conn_data.get("id") or conn_data.get("connection_id") or "default"
    db_path = _DuckDBManager.get_salesforce_duckdb_path(conn_id)
    synced = set() if force_resync else {t["name"].lower() for t in _sf_get_synced_tables(db_path)}

    for tbl_name in targets:
        low = tbl_name.lower()
        if low not in synced and not low.startswith("information_schema"):
            try:
                _sf_sync_table(
                    duckdb_path=db_path,
                    instance_url=conn_data.get("instance_url") or conn_data.get("host") or "",
                    username=conn_data.get("username") or "",
                    password=conn_data.get("password") or "",
                    table_name=tbl_name,
                    security_token=conn_data.get("security_token") or "",
                    domain=conn_data.get("domain") or "login",
                    client_id=conn_data.get("client_id") or "",
                    client_secret=conn_data.get("client_secret") or "",
                    limit=limit,
                )
                synced.add(low)
            except Exception as sync_err:
                err_str = str(sync_err).strip()
                first_line = err_str.split("\n")[0][:150]
                logger.warning("Salesforce auto-sync notice for %s: %s", tbl_name, first_line)
                if force_resync:
                    raise
                raise ConnectionError(
                    f"Failed to sync table '{tbl_name}' from Salesforce: {first_line}"
                ) from sync_err


def _sync_uds_servicenow_sources(conn_data: dict, query: str) -> None:
    """Sync referenced ServiceNow tables for UDS queries (live fetches fresh API data; cached uses local copy)."""
    if not sync_servicenow_table or not get_synced_tables or not DuckDBManager:
        return
    conn_id = conn_data.get("id") or conn_data.get("connection_id")
    raw_sources = db.get_data_sources_by_connection(conn_id) if conn_id else []
    if not raw_sources:
        raw_sources = conn_data.get("usf_data_sources") or []
    sn_sources = [
        ds for ds in raw_sources
        if (ds.get("source_type") or ds.get("db_type") or "").upper() == "SERVICENOW"
    ]
    if not sn_sources:
        return

    cleaned = strip_sql_comments(query or "").strip()
    if not cleaned:
        return

    by_alias = {
        DuckDBManager.sanitize_alias(
            ds.get("alias") or ds.get("short_name") or ds.get("source_name") or ds.get("name") or "source"
        ).lower(): ds
        for ds in sn_sources
    }

    refs: list[tuple[str, str, str]] = []
    try:
        parsed = sqlglot.parse(cleaned, read="duckdb")
        cte_names = {
            cte.alias_or_name.lower()
            for tree in parsed
            if tree is not None
            for cte in tree.find_all(sqlglot_exp.CTE)
            if cte.alias_or_name
        }
        for tree in parsed:
            if tree is None:
                continue
            for tbl in tree.find_all(sqlglot_exp.Table):
                cat = (tbl.catalog or "").strip().lower()
                sch = (tbl.db or "").strip().lower()
                name = (tbl.name or "").strip().lower()
                if not name or sch == "information_schema" or name in cte_names or name.startswith("information_schema"):
                    continue
                refs.append((cat, sch, name))
    except Exception:
        pass

    if not refs:
        return

    tables_by_ds: dict[int, tuple[dict, list[str]]] = {}
    for cat, sch, name in refs:
        target_ds = None
        if cat and cat in by_alias:
            target_ds = by_alias[cat]
        elif not cat and sch and sch in by_alias:
            target_ds = by_alias[sch]
        elif not cat and not sch and len(sn_sources) == 1:
            target_ds = sn_sources[0]
        if target_ds is None:
            continue
        key = id(target_ds)
        if key not in tables_by_ds:
            tables_by_ds[key] = (target_ds, [])
        if name not in tables_by_ds[key][1]:
            tables_by_ds[key][1].append(name)

    for ds, tbl_names in tables_by_ds.values():
        opts = DuckDBManager._parse_source_options(ds)
        sn_cfg = dict(ds)
        sn_cfg["id"] = ds.get("linked_connection_id") or ds.get("id") or "default"
        sn_cfg["resolve_display_values"] = not bool(opts.get("use_raw_values", False))
        is_live = (ds.get("sync_mode") or "live").lower() != "cached"
        _ensure_servicenow_tables_synced(sn_cfg, tbl_names, force_resync=is_live)


def _uds_alias(ds: dict) -> str:
    return DuckDBManager.sanitize_alias(
        ds.get("alias") or ds.get("short_name") or ds.get("source_name") or ds.get("name") or "source"
    ).lower()


def _resolve_uds_sources_for_query(conn_data: dict, query: str) -> list[dict] | None:
    """Return only UDS sources referenced by *query*, or None to mount all sources."""
    if DuckDBManager is None:
        return None
    cleaned = strip_sql_comments(query or "").strip()
    if not cleaned:
        return None
    if re.match(r"^(?:attach|detach|use|show|pragma|describe)\b", cleaned, re.IGNORECASE):
        return None

    conn_id = conn_data.get("id")
    all_sources = db.get_data_sources_by_connection(conn_id) if conn_id else (conn_data.get("usf_data_sources") or [])
    if not all_sources:
        return None

    by_alias = {_uds_alias(ds): ds for ds in all_sources}
    try:
        parsed = sqlglot.parse(cleaned, read="duckdb")
    except Exception:
        return None
    if not parsed:
        return None

    matched_aliases: set[str] = set()
    for tree in parsed:
        if tree is None:
            continue
        for fn in tree.find_all(sqlglot_exp.Anonymous):
            if (fn.name or "").strip().lower().startswith("duckdb_"):
                return None
        cte_names = {
            strip_identifier_quotes(cte.alias_or_name).lower()
            for cte in tree.find_all(sqlglot_exp.CTE)
            if cte.alias_or_name
        }
        for tbl in tree.find_all(sqlglot_exp.Table):
            cat = strip_identifier_quotes(tbl.catalog or "").strip().lower()
            sch = strip_identifier_quotes(tbl.db or "").strip().lower()
            name = strip_identifier_quotes(tbl.name or "").strip().lower()
            if not name or name in cte_names:
                continue
            if (
                cat == "information_schema"
                or sch == "information_schema"
                or name.startswith(("information_schema", "duckdb_"))
            ):
                return None
            if cat in ("uds_views", "main") or (not cat and sch in ("uds_views", "main")):
                return None
            if cat:
                if cat in by_alias:
                    matched_aliases.add(cat)
                else:
                    return None
            elif sch:
                if sch in by_alias:
                    matched_aliases.add(sch)
                else:
                    return None
            elif len(all_sources) == 1:
                matched_aliases.add(_uds_alias(all_sources[0]))
            else:
                return None

    return [ds for ds in all_sources if _uds_alias(ds) in matched_aliases]


def _rewrite_single_pg_uds_query(query: str, target_sources: list[dict] | None) -> str | None:
    """Wrap a single-source live Postgres SELECT in postgres_query() for server-side execution."""
    if not target_sources or len(target_sources) != 1:
        return None
    ds = target_sources[0]
    source_type = (ds.get("source_type") or ds.get("db_type") or "").upper()
    sync_mode = (ds.get("sync_mode") or "live").lower()
    if source_type != "POSTGRES" or sync_mode == "cached":
        return None

    cleaned = strip_sql_comments(query or "").strip().rstrip(";")
    if not cleaned:
        return None
    try:
        parsed = sqlglot.parse(cleaned, read="duckdb")
    except Exception:
        return None
    if len(parsed) != 1 or not isinstance(parsed[0], (sqlglot_exp.Select, sqlglot_exp.Union)):
        return None

    tree = parsed[0]
    for fn in tree.find_all(sqlglot_exp.Anonymous):
        fname = (fn.name or "").strip().lower()
        if fname == "postgres_query" or fname.startswith(("duckdb_", "read_")):
            return None

    alias = _uds_alias(ds)
    cte_names = {
        strip_identifier_quotes(cte.alias_or_name).lower()
        for cte in tree.find_all(sqlglot_exp.CTE)
        if cte.alias_or_name
    }
    for tbl in tree.find_all(sqlglot_exp.Table):
        name = strip_identifier_quotes(tbl.name or "").strip().lower()
        if not name or name in cte_names:
            continue
        cat = strip_identifier_quotes(tbl.catalog or "").strip().lower()
        sch = strip_identifier_quotes(tbl.db or "").strip().lower()
        if cat == alias:
            tbl.set("catalog", None)
        elif not cat and sch == alias:
            tbl.set("db", None)

    pg_sql = tree.sql(dialect="postgres")
    return build_postgres_query_wrapper(alias, pg_sql)


# 1. RunnableExport (For Large Data / Direct Export)
class RunnableExport(QRunnable):
    def __init__(self, process_id, item_data, table_name, export_options, signals):
        super().__init__()
        self.process_id = process_id
        self.item_data = item_data
        self.table_name = table_name
        self.export_options = export_options
        self.signals = signals

    def run(self):
        start_time = time.time()
        conn = None
        try:
            conn_data = self.item_data['conn_data']
            # Ensure 'code' exists
            code = (conn_data.get('code') or self.item_data.get('db_type') or '').upper()
            
            # Connection Logic
            if code == 'SQLITE':
                conn = db.create_sqlite_connection(conn_data["db_path"])
            elif code == 'POSTGRES':
                db_name = conn_data.get('database', 'unknown')
                app_name = f"Universal SQL Client (Export) - {db_name}"
                conn = db.create_postgres_connection(conn_data, application_name=app_name)
            elif code == 'CSV':
                conn = db.create_csv_connection(conn_data)
            elif code in ('EXCEL', 'XLSX'):
                conn = db.create_excel_connection(conn_data)
            elif code == 'SERVICENOW':
                _ensure_servicenow_tables_synced(conn_data, [self.table_name])
                conn = db.create_servicenow_connection(conn_data)
            elif code == 'SALESFORCE':
                _ensure_salesforce_tables_synced(conn_data, [self.table_name])
                conn = db.create_salesforce_connection(conn_data)
            elif code == 'UDP':
                _, query = build_export_select_query(code, self.item_data, self.table_name)
                _sync_uds_servicenow_sources(conn_data, query)
                target_sources = _resolve_uds_sources_for_query(conn_data, query)
                conn = db.create_uds_connection(conn_data, data_sources=target_sources)
            elif code in ('ORACLE', 'ORACLE_DB'):
                conn = db.get_pooled_oracle_connection(conn_data=conn_data)
            else:
                raise ValueError(f"Unsupported database type: {code}")

            if code != 'UDP':
                _, query = build_export_select_query(code, self.item_data, self.table_name)

            if not conn:
                raise ConnectionError("Failed to connect to the database for export.")

            cursor = conn.cursor()
            cursor.execute(query)
            
            # Get headers
            headers = [desc[0] for desc in cursor.description] if cursor.description else []

            file_path = self.export_options['filename']
            file_format = os.path.splitext(file_path)[1].lower()
            delimiter = self.export_options.get('delimiter', ',') or ','
            include_header = bool(self.export_options.get('header', True))

            def _iter_chunks():
                chunk_size = 10000
                while True:
                    rows = cursor.fetchmany(chunk_size)
                    if not rows:
                        break
                    yield rows

            if file_format == '.xlsx':
                row_count = write_xlsx_chunks(
                    file_path,
                    headers,
                    _iter_chunks(),
                    include_header=include_header,
                )
            else:
                row_count = write_csv_chunks(
                    file_path,
                    headers,
                    _iter_chunks(),
                    include_header=include_header,
                    delimiter=delimiter,
                    encoding=self.export_options.get('encoding', 'utf-8'),
                    quotechar=self.export_options.get('quote', '"'),
                )
            
            time_taken = time.time() - start_time
            success_message = f"Successfully exported {row_count} rows to {os.path.basename(file_path)}"
            
            emit_process_finished(self.signals, self.process_id, success_message, time_taken, row_count)
                
        except Exception as e:
            error_msg = f"An error occurred during export: {str(e)}"
            emit_process_error(self.signals, self.process_id, error_msg)

        finally:
            if conn:
                conn.close()


def _export_rows_to_file(
    headers: list[str],
    data: list[list[Any]],
    export_options: dict,
) -> int:
    """Write tabular *headers* and *data* to CSV or XLSX according to *export_options*."""
    file_path = export_options["filename"]
    file_format = os.path.splitext(file_path)[1].lower()
    include_header = bool(export_options.get("header", True))

    if file_format == ".xlsx":
        return write_xlsx_chunks(
            file_path,
            headers,
            [data],
            include_header=include_header,
        )
    delimiter = export_options.get("delimiter", ",") or ","
    return write_csv_chunks(
        file_path,
        headers,
        [data],
        include_header=include_header,
        delimiter=delimiter,
        encoding=export_options.get("encoding", "utf-8"),
        quotechar=export_options.get("quote", '"'),
    )


class RunnableExportRows(QRunnable):
    """Export pre-extracted plain Python headers and rows without touching Qt GUI models."""

    def __init__(self, process_id, headers, rows, export_options, signals, export_snapshot=None):
        super().__init__()
        self.process_id = process_id
        self.headers = list(headers or [])
        self.rows = list(rows or [])
        self.export_options = export_options
        self.signals = signals
        self.export_snapshot = export_snapshot

    def _iter_snapshot_chunks(self, chunk_size: int = 10000):
        from widgets.results_view.value_state import display_cell_text

        snap = self.export_snapshot
        raw_rows = snap["rows"]
        visible_map = snap.get("visible_map")
        overrides = snap.get("cell_overrides") or {}
        null_text = snap.get("null_text", "NULL")
        dt_format = snap.get("dt_format")
        col_count = int(snap.get("col_count") or len(self.headers))
        indices = visible_map if visible_map is not None else range(len(raw_rows))

        batch: list[list[str]] = []
        for actual_r in indices:
            raw_row = raw_rows[actual_r]
            row_len = len(raw_row)
            formatted_row: list[str] = []
            for c in range(col_count):
                ov = overrides.get((actual_r, c)) if overrides else None
                if ov and "display_text" in ov:
                    formatted_row.append(str(ov["display_text"]))
                else:
                    val = raw_row[c] if c < row_len else None
                    formatted_row.append(display_cell_text(val, null_text=null_text, dt_format=dt_format))
            batch.append(formatted_row)
            if len(batch) >= chunk_size:
                yield batch
                batch = []
        if batch:
            yield batch

    def run(self):
        start_time = time.time()
        try:
            if self.export_snapshot is not None:
                file_path = self.export_options["filename"]
                file_format = os.path.splitext(file_path)[1].lower()
                include_header = bool(self.export_options.get("header", True))
                headers = self.export_snapshot.get("headers") or self.headers
                if file_format == ".xlsx":
                    row_count = write_xlsx_chunks(
                        file_path,
                        headers,
                        self._iter_snapshot_chunks(),
                        include_header=include_header,
                    )
                else:
                    delimiter = self.export_options.get("delimiter", ",") or ","
                    row_count = write_csv_chunks(
                        file_path,
                        headers,
                        self._iter_snapshot_chunks(),
                        include_header=include_header,
                        delimiter=delimiter,
                        encoding=self.export_options.get("encoding", "utf-8"),
                        quotechar=self.export_options.get("quote", '"'),
                    )
            else:
                row_count = _export_rows_to_file(self.headers, self.rows, self.export_options)
            time_taken = time.time() - start_time
            file_path = self.export_options["filename"]
            msg = f"Exported {row_count} rows to {os.path.basename(file_path)}"
            emit_process_finished(self.signals, self.process_id, msg, time_taken, row_count)
        except Exception as e:
            emit_process_error(self.signals, self.process_id, str(e))


# 2. RunnableExportFromModel 

class RunnableExportFromModel(QRunnable):
    """Export model contents by snapshotting rows on the caller (GUI) thread."""

    def __init__(self, process_id, model, export_options, signals):
        super().__init__()
        self.process_id = process_id
        self.model = model
        self.export_options = export_options
        self.signals = signals
        self._snapshot_error: Exception | None = None
        self._headers: list[str] = []
        self._data: list[list[Any]] = []
        if self.model is not None:
            try:
                from widgets.results_view.row_crud import extract_model_rows

                self._headers, self._data = extract_model_rows(self.model)
            except Exception as exc:
                self._snapshot_error = exc

    def run(self):
        start_time = time.time()
        try:
            if self.model is None:
                raise ValueError("Model is None. Cannot export.")
            if self._snapshot_error is not None:
                raise self._snapshot_error

            file_path = self.export_options['filename']
            row_count = _export_rows_to_file(self._headers, self._data, self.export_options)

            time_taken = time.time() - start_time
            msg = f"Exported {row_count} rows to {os.path.basename(file_path)}"

            emit_process_finished(self.signals, self.process_id, msg, time_taken, row_count)

        except Exception as e:
            emit_process_error(self.signals, self.process_id, str(e))

class RunnableSqliteBackup(QRunnable):
    def __init__(self, process_id, db_path, target_path, signals):
        super().__init__()
        self.process_id = process_id
        self.db_path = db_path
        self.target_path = target_path
        self.signals = signals

    def run(self):
        start_time = time.time()
        try:
            if not os.path.exists(self.db_path):
                raise FileNotFoundError(f"Source database not found: {self.db_path}")
            
            shutil.copy2(self.db_path, self.target_path)
            
            time_taken = time.time() - start_time
            msg = f"Database backed up successfully to {os.path.basename(self.target_path)}"
            emit_process_finished(self.signals, self.process_id, msg, time_taken, 0)
        except Exception as e:
            emit_process_error(self.signals, self.process_id, str(e))

class RunnableSqliteRestore(QRunnable):
    def __init__(self, process_id, backup_path, target_path, signals):
        super().__init__()
        self.process_id = process_id
        self.backup_path = backup_path
        self.target_path = target_path
        self.signals = signals

    def run(self):
        start_time = time.time()
        try:
            if not os.path.exists(self.backup_path):
                raise FileNotFoundError(f"Backup file not found: {self.backup_path}")
            
            shutil.copy2(self.backup_path, self.target_path)
            
            time_taken = time.time() - start_time
            msg = f"Database restored successfully from {os.path.basename(self.backup_path)}"
            emit_process_finished(self.signals, self.process_id, msg, time_taken, 0)
        except Exception as e:
            emit_process_error(self.signals, self.process_id, str(e))



# 3. RunnableQuery (Existing Query Worker)
class RunnableQuery(QRunnable):
    def __init__(self, conn_data, query, signals):
        super().__init__()
        self.conn_data = conn_data
        self.query = query
        self.signals = signals
        self._is_cancelled = False
        self._conn = None
        self._child_process = None
        self._conn_lock = threading.Lock()

    def cancel(self):
        self._is_cancelled = True
        with self._conn_lock:
            proc = self._child_process
            conn = self._conn
        if proc and proc.is_alive():
            try:
                proc.terminate()
            except Exception:
                pass
        if conn:
            try:
                # Try to interrupt the database operation if possible
                if hasattr(conn, "interrupt"): # SQLite / DuckDB
                    conn.interrupt()
                elif hasattr(conn, "cancel"): # psycopg2 / oracledb
                    conn.cancel()
            except Exception:
                pass

    def _set_conn(self, conn, missing_msg: str):
        if self._is_cancelled:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
            return None
        if not conn:
            raise ConnectionError(missing_msg)
        with self._conn_lock:
            self._conn = conn
        return conn

    def run(self):
        with self._conn_lock:
            self._conn = None
        cursor = None
        start_time = time.time()

        try:
            if self._is_cancelled:
                return
            if not isinstance(self.conn_data, dict) or not self.conn_data:
                raise ConnectionError("Incomplete connection information.")

            code = (self.conn_data.get("code") or "").upper()
            if not code:
                if "host" in self.conn_data:
                    code = "POSTGRES"
                elif "db_path" in self.conn_data:
                    code = "SQLITE"
            elif code in ("POSTGRESQL", "PGSQL"):
                code = "POSTGRES"

            is_oracle = code in ("ORACLE", "ORACLE_DB")
            enable_dbms = bool(self.conn_data.get("enable_dbms_output", True)) if isinstance(self.conn_data, dict) else True
            should_handle_dbms = False
            is_oracle_explain = False
            oracle_explain_json = None
            oracle_dml_rows = None
            oracle_script_output = None
            oracle_implicit_rows = None
            oracle_implicit_desc = None
            on_dbms_chunk = (
                (lambda chunk: self.signals.dbms_chunk.emit(chunk))
                if hasattr(self.signals, "dbms_chunk")
                else None
            )
            # DB Execution
            if code == "CSV":
                if not self._set_conn(db.create_csv_connection(self.conn_data), "Failed to connect to CSV data source"):
                    return
                cursor = self._conn.cursor()
                cursor.execute(self.query)
            elif code in ("EXCEL", "XLSX"):
                if not self._set_conn(db.create_excel_connection(self.conn_data), "Failed to connect to Excel data source"):
                    return
                cursor = self._conn.cursor()
                cursor.execute(self.query)
            elif code == "UDP":
                _sync_uds_servicenow_sources(self.conn_data, self.query)
                if self._is_cancelled:
                    return
                target_sources = _resolve_uds_sources_for_query(self.conn_data, self.query)
                if not self._set_conn(
                    db.create_uds_connection(self.conn_data, data_sources=target_sources),
                    "Failed to connect to UDP workspace",
                ):
                    return
                cursor = self._conn.cursor()
                exec_query = _rewrite_single_pg_uds_query(self.query, target_sources)
                if exec_query:
                    try:
                        cursor.execute(exec_query)
                    except Exception:
                        if self._is_cancelled:
                            raise
                        cursor.execute(self.query)
                else:
                    cursor.execute(self.query)
            elif code == "SERVICENOW":
                _ensure_servicenow_tables_synced(
                    self.conn_data,
                    _extract_servicenow_table_names(self.query),
                    force_resync=bool(self.conn_data.get("force_servicenow_resync")),
                )
                if self._is_cancelled:
                    return
                if not self._set_conn(db.create_servicenow_connection(self.conn_data), "Failed to connect to ServiceNow data store"):
                    return
                cursor = self._conn.cursor()
                cursor.execute(self.query)
            elif code == "SQLITE":
                db_path = self.conn_data.get("db_path")
                if not db_path:
                    raise ValueError("SQLite database path missing.")
                if not self._set_conn(db.create_sqlite_connection(db_path), "Failed to connect to SQLite database"):
                    return
                
                cursor = self._conn.cursor()
                
                # Use sqlparse for query splitting with fallback for large queries
                try:
                    statements = sqlparse.split(self.query)
                except Exception:
                    statements = [self.query]
                
                if not statements:
                    statements = [self.query]

                for stmt in statements:
                    if self._is_cancelled:
                        return
                    if stmt.strip():
                        cursor.execute(stmt)
            elif code == "POSTGRES":
                # Label this connection as a worksheet session
                db_name = self.conn_data.get("database", "postgres")
                app_name = f"Universal SQL Client (Worksheet) - {db_name}"
                if not self._set_conn(
                    db.create_postgres_connection(self.conn_data, application_name=app_name, bypass_cooldown=True),
                    "Failed to connect to PostgreSQL database",
                ):
                    return
                cursor = self._conn.cursor()
                cursor.execute(self.query)
            elif is_oracle:
                if not self._set_conn(
                    db.get_pooled_oracle_connection(conn_data=self.conn_data),
                    "Failed to connect to Oracle database",
                ):
                    return
                cursor = self._conn.cursor()

                from db.engines.oracle_utils import is_oracle_explain_query, execute_oracle_explain
                is_expl, is_anlz, clean_expl_sql = is_oracle_explain_query(self.query)
                if is_expl:
                    results, columns, column_specs, oracle_explain_json, expl_elapsed = execute_oracle_explain(
                        cursor, self._conn, clean_expl_sql, is_analyze=is_anlz
                    )
                    row_count = len(results)
                    is_returning_results = True
                    elapsed_time = expl_elapsed
                    is_oracle_explain = True
                else:
                    (
                        should_handle_dbms,
                        oracle_dml_rows,
                        oracle_script_output,
                        oracle_implicit_rows,
                        oracle_implicit_desc,
                    ) = db.execute_oracle_script(
                        cursor,
                        self._conn,
                        self.conn_data,
                        self.query,
                        enable_dbms=enable_dbms,
                        on_chunk=on_dbms_chunk,
                    )
            elif code == 'SALESFORCE':
                _ensure_salesforce_tables_synced(
                    self.conn_data,
                    _extract_salesforce_table_names(self.query),
                    force_resync=bool(self.conn_data.get("force_salesforce_resync")),
                )
                if not self._set_conn(db.create_salesforce_connection(self.conn_data), "Failed to connect to Salesforce DuckDB"):
                    return
                cursor = self._conn.cursor()
                cursor.execute(self.query)
            else:
                if self.conn_data.get("db_path"):
                    if not self._set_conn(db.create_sqlite_connection(self.conn_data["db_path"]), "Failed to connect to SQLite database"):
                        return
                    cursor = self._conn.cursor()
                    cursor.execute(self.query)
                else:
                    raise ValueError(f"Unsupported database type: {code}")

            if self._is_cancelled:
                return

            # Handle Results FIRST so the active cursor result set is read before any other call
            if not is_oracle_explain:
                active_desc = cursor.description or oracle_implicit_desc
                results = (
                    _fetch_cursor_rows(cursor, cancel_check=lambda: self._is_cancelled)
                    if cursor.description
                    else (oracle_implicit_rows or [])
                )
                if self._is_cancelled:
                    return
                columns = []
                column_specs = []
                if active_desc:
                    columns, column_specs = resolve_column_specs(
                        code,
                        self._conn,
                        self.conn_data,
                        self.query,
                        active_desc,
                    )
                if active_desc:
                    row_count = len(results)
                elif oracle_dml_rows is not None:
                    row_count = oracle_dml_rows
                else:
                    row_count = cursor.rowcount if hasattr(cursor, 'rowcount') else 0
                is_returning_results = bool(columns)

            dbms_output = None
            if should_handle_dbms and cursor:
                dbms_output = db.fetch_dbms_output(cursor, on_chunk=on_dbms_chunk)
            if oracle_script_output:
                dbms_output = f"{oracle_script_output}\n{dbms_output}" if dbms_output else oracle_script_output

            elapsed_time = time.time() - start_time
            
            if self._conn and code in ("POSTGRES", "ORACLE", "ORACLE_DB"):
                self._conn.commit()

            conn_payload = dict(self.conn_data) if isinstance(self.conn_data, dict) else {}
            conn_payload.pop("force_servicenow_resync", None)
            if is_oracle_explain:
                conn_payload["is_explain"] = True
                if oracle_explain_json:
                    conn_payload["explain_json"] = oracle_explain_json
                conn_payload["table_writability"] = {
                    "is_writable": False,
                    "reason": "Execution plans cannot be edited directly",
                    "reason_code": "explain",
                }
            elif code in ("SERVICENOW", "SALESFORCE", "CSV", "EXCEL", "XLSX", "UDP"):
                if code == "SERVICENOW":
                    reason = "ServiceNow results cannot be modified through the result grid"
                    reason_code = "servicenow"
                elif code == "SALESFORCE":
                    reason = "Salesforce results cannot be modified through the result grid"
                    reason_code = "salesforce"
                elif code == "UDP":
                    reason = "Unified Data Plane (UDP) connections do not support inline editing"
                    reason_code = "udp"
                elif code in ("EXCEL", "XLSX"):
                    reason = "Excel data source is a static file snapshot"
                    reason_code = "excel"
                else:
                    reason = "CSV data source is a static file snapshot"
                    reason_code = "csv"
                conn_payload["table_writability"] = {
                    "is_writable": False,
                    "reason": reason,
                    "reason_code": reason_code,
                }
            elif is_returning_results:
                table_ctx = resolve_writable_table_context(self.query)
                if table_ctx:
                    conn_payload["table_writability"] = resolve_object_writability(
                        table_ctx.get("schema_name"),
                        table_ctx.get("real_table_name"),
                        code,
                        self._conn,
                    )
                else:
                    conn_payload["table_writability"] = {
                        "is_writable": False,
                        "reason": "Complex queries (with JOINs, CTEs, or functions) cannot be edited directly",
                        "reason_code": "complex_query",
                    }
            if code == "POSTGRES" and self._conn and getattr(self._conn, "notices", None):
                conn_payload["pg_notices"] = list(self._conn.notices)
            if dbms_output:
                conn_payload["dbms_output"] = dbms_output
            if is_oracle and cursor:
                ddl_target = db.parse_oracle_ddl_target(self.query)
                if ddl_target:
                    obj_type, obj_name = ddl_target
                    compiler_errors = db.fetch_oracle_compiler_errors(cursor, obj_name, obj_type)
                    if compiler_errors:
                        conn_payload["compiler_errors"] = compiler_errors
            emit_query_finished(
                self.signals,
                conn_payload,
                self.query,
                results,
                columns,
                column_specs,
                row_count,
                elapsed_time,
                is_returning_results,
            )


        except Exception as e:
            if not self._is_cancelled:
                dbms_output = None
                if 'should_handle_dbms' in locals() and should_handle_dbms and cursor:
                    dbms_output = db.fetch_dbms_output(cursor)
                if self._conn:
                    try:
                        self._conn.rollback()
                    except Exception:
                        pass
                elapsed_time = time.time() - start_time if 'start_time' in locals() else 0
                conn_payload = dict(self.conn_data) if isinstance(self.conn_data, dict) else {}
                conn_payload.pop("force_servicenow_resync", None)
                if dbms_output:
                    conn_payload["dbms_output"] = dbms_output
                if 'is_oracle' in locals() and is_oracle and cursor:
                    ddl_target = db.parse_oracle_ddl_target(self.query)
                    obj_name = ddl_target[1] if ddl_target else None
                    obj_type = ddl_target[0] if ddl_target else None
                    compiler_errors = db.fetch_oracle_compiler_errors(cursor, obj_name, obj_type)
                    if compiler_errors:
                        conn_payload["compiler_errors"] = compiler_errors
                emit_query_error(self.signals, conn_payload, self.query, 0, elapsed_time, str(e))

        finally:
            with self._conn_lock:
                proc = self._child_process
                self._child_process = None
                conn = self._conn
                self._conn = None
            if proc:
                try:
                    if proc.is_alive():
                        proc.terminate()
                except Exception:
                    pass
            if cursor:
                try:
                    cursor.close()
                except Exception:
                    pass
            if conn:
                try:
                    conn.close()
                except Exception:
                    pass


# 4. RunnableTransactionQuery (Manual transaction mode)

class RunnableTransactionQuery(QRunnable):
    """
    Executes a query on an *already-open* transaction connection.

    Unlike RunnableQuery this worker:
    - Does NOT open or close the connection.
    - Does NOT commit.
    - Leaves the transaction open so the user can accumulate statements
      and commit/rollback when ready (industry-standard behaviour used
      by DBeaver, DataGrip, pgAdmin, SQL Developer).

    The connection is owned by a TransactionSession stored on the tab;
    the WorksheetManager is responsible for calling commit/rollback.
    """

    def __init__(self, session, conn_data: dict, query: str, signals) -> None:
        super().__init__()
        self._session = session
        self._conn = session.connection
        self._conn_data = conn_data
        self._query = query
        self.signals = signals
        self._is_cancelled = False
        self._conn_lock = threading.Lock()

    def cancel(self) -> None:
        self._is_cancelled = True
        with self._conn_lock:
            conn = self._conn
        if conn is None:
            return
        try:
            if hasattr(conn, "cancel"):
                conn.cancel()
            elif hasattr(conn, "interrupt"):
                conn.interrupt()
        except Exception:
            pass

    def run(self) -> None:
        cursor = None
        start_time = time.time()

        try:
            code = (self._conn_data.get("code") or "").upper()

            cursor = self._conn.cursor()

            is_oracle = code in ("ORACLE", "ORACLE_DB")
            enable_dbms = bool(self._conn_data.get("enable_dbms_output", True)) if isinstance(self._conn_data, dict) else True
            should_handle_dbms = False

            is_oracle_explain = False
            oracle_explain_json = None
            oracle_dml_rows = None
            oracle_script_output = None
            oracle_implicit_rows = None
            oracle_implicit_desc = None
            on_dbms_chunk = (
                (lambda chunk: self.signals.dbms_chunk.emit(chunk))
                if hasattr(self.signals, "dbms_chunk")
                else None
            )
            if is_oracle:
                from db.engines.oracle_utils import is_oracle_explain_query, execute_oracle_explain
                is_expl, is_anlz, clean_expl_sql = is_oracle_explain_query(self._query)
                if is_expl:
                    results, columns, column_specs, oracle_explain_json, expl_elapsed = execute_oracle_explain(
                        cursor, self._conn, clean_expl_sql, is_analyze=is_anlz
                    )
                    row_count = len(results)
                    is_returning_results = True
                    elapsed_time = expl_elapsed
                    is_oracle_explain = True
                else:
                    (
                        should_handle_dbms,
                        oracle_dml_rows,
                        oracle_script_output,
                        oracle_implicit_rows,
                        oracle_implicit_desc,
                    ) = db.execute_oracle_script(
                        cursor,
                        self._conn,
                        self._conn_data,
                        self._query,
                        enable_dbms=enable_dbms,
                        on_chunk=on_dbms_chunk,
                    )
            else:
                cursor.execute(self._query)

            if self._is_cancelled:
                return

            if not is_oracle_explain:
                active_desc = cursor.description or oracle_implicit_desc
                results = (
                    _fetch_cursor_rows(cursor, cancel_check=lambda: self._is_cancelled)
                    if cursor.description
                    else (oracle_implicit_rows or [])
                )
                if self._is_cancelled:
                    return
            columns: list = []
            column_specs: list = []
            active_desc = cursor.description or oracle_implicit_desc
            if active_desc:
                columns, column_specs = resolve_column_specs(
                    code,
                    self._conn,
                    self._conn_data,
                    self._query,
                    active_desc,
                )
            if active_desc:
                row_count = len(results)
            elif oracle_dml_rows is not None:
                row_count = oracle_dml_rows
            else:
                row_count = cursor.rowcount if hasattr(cursor, "rowcount") else 0
            is_returning_results = bool(columns)
            elapsed_time = time.time() - start_time

            dbms_output = None
            if should_handle_dbms and cursor:
                dbms_output = db.fetch_dbms_output(cursor, on_chunk=on_dbms_chunk)
            if oracle_script_output:
                dbms_output = f"{oracle_script_output}\n{dbms_output}" if dbms_output else oracle_script_output
            
            if not is_returning_results:
                if hasattr(self._session, "has_pending_changes"):
                    self._session.has_pending_changes = True

            conn_payload = dict(self._conn_data) if isinstance(self._conn_data, dict) else {}
            if is_oracle_explain:
                conn_payload["is_explain"] = True
                if oracle_explain_json:
                    conn_payload["explain_json"] = oracle_explain_json
                conn_payload["table_writability"] = {
                    "is_writable": False,
                    "reason": "Execution plans cannot be edited directly",
                    "reason_code": "explain",
                }
            elif code == "UDP":
                conn_payload["table_writability"] = {
                    "is_writable": False,
                    "reason": "Unified Data Plane (UDP) connections do not support inline editing",
                    "reason_code": "udp",
                }
            elif is_returning_results:
                table_ctx = resolve_writable_table_context(self._query)
                if table_ctx:
                    conn_payload["table_writability"] = resolve_object_writability(
                        table_ctx.get("schema_name"),
                        table_ctx.get("real_table_name"),
                        code,
                        self._conn,
                    )
                else:
                    conn_payload["table_writability"] = {
                        "is_writable": False,
                        "reason": "Complex queries (with JOINs, CTEs, or functions) cannot be edited directly",
                        "reason_code": "complex_query",
                    }
            if code == "POSTGRES" and self._conn and getattr(self._conn, "notices", None):
                conn_payload["pg_notices"] = list(self._conn.notices)
            if dbms_output:
                conn_payload["dbms_output"] = dbms_output
            if is_oracle and cursor:
                ddl_target = db.parse_oracle_ddl_target(self._query)
                if ddl_target:
                    obj_type, obj_name = ddl_target
                    compiler_errors = db.fetch_oracle_compiler_errors(cursor, obj_name, obj_type)
                    if compiler_errors:
                        conn_payload["compiler_errors"] = compiler_errors
            emit_query_finished(
                self.signals,
                conn_payload,
                self._query,
                results,
                columns,
                column_specs,
                row_count,
                elapsed_time,
                is_returning_results,
            )

        except Exception as exc:
            if hasattr(self._session, "has_pending_changes"):
                self._session.has_pending_changes = True
            if not self._is_cancelled:
                dbms_output = None
                if 'should_handle_dbms' in locals() and should_handle_dbms and cursor:
                    dbms_output = db.fetch_dbms_output(cursor)
                elapsed_time = time.time() - start_time
                conn_payload = dict(self._conn_data) if isinstance(self._conn_data, dict) else {}
                if dbms_output:
                    conn_payload["dbms_output"] = dbms_output
                if 'is_oracle' in locals() and is_oracle and cursor:
                    ddl_target = db.parse_oracle_ddl_target(self._query)
                    obj_name = ddl_target[1] if ddl_target else None
                    obj_type = ddl_target[0] if ddl_target else None
                    compiler_errors = db.fetch_oracle_compiler_errors(cursor, obj_name, obj_type)
                    if compiler_errors:
                        conn_payload["compiler_errors"] = compiler_errors
                emit_query_error(
                    self.signals,
                    conn_payload,
                    self._query,
                    0,
                    elapsed_time,
                    str(exc),
                )
        finally:
            if cursor:
                try:
                    cursor.close()
                except Exception:
                    pass

class WorkerThread(QThread):
    """
    A generic worker thread for executing functions in the background
    and emitting the result or error when finished.
    """
    finished_signal = Signal(object, object)  # result, error

    def __init__(self, func, *args, **kwargs):
        super().__init__()
        self.func = func
        self.args = args
        self.kwargs = kwargs

    def run(self):
        try:
            result = self.func(*self.args, **self.kwargs)
            self.finished_signal.emit(result, None)
        except Exception as e:
            self.finished_signal.emit(None, e)
