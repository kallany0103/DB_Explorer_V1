"""DuckDB connection and session management for flat files (CSV) and analytical sources."""

from __future__ import annotations

import json
import os
import re
import time
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any
import duckdb

from db.connection_lock import ThreadSafeConnectionProxy


class _ServiceNowConnectionProxy:
    """Wraps a DuckDB connection so every cursor() inherits the target search_path."""

    def __init__(self, conn: duckdb.DuckDBPyConnection, search_path: str) -> None:
        self._conn = conn
        self._search_path = search_path
        self._conn.execute(f"SET search_path = '{search_path}'")

    def cursor(self) -> duckdb.DuckDBPyConnection:
        cur = self._conn.cursor()
        cur.execute(f"SET search_path = '{self._search_path}'")
        return cur

    def execute(self, *args: Any, **kwargs: Any) -> duckdb.DuckDBPyConnection:
        return self._conn.execute(*args, **kwargs)

    def close(self) -> None:
        self._conn.close()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn, name)


def _sanitize_table_name(filename: str) -> str:
    """Sanitizes a file basename into a valid SQL view/table identifier."""
    base = os.path.splitext(filename)[0]
    sanitized = "".join(c if (c.isalnum() or c == "_") else "_" for c in base).strip("_").lower()
    return sanitized or "table_data"


def _read_xlsx_sheet_names(fpath: Path) -> list[str]:
    """Return worksheet names from an .xlsx/.xlsm archive without openpyxl."""
    with zipfile.ZipFile(fpath, "r") as zf:
        root = ET.fromstring(zf.read("xl/workbook.xml"))
    return [
        name
        for elem in root.iter()
        if elem.tag == "sheet" or elem.tag.endswith("}sheet")
        if (name := elem.attrib.get("name"))
    ]


def _discover_excel_sheets(path_str: str) -> list[tuple[str, str, str]]:
    """Return ``(view_name, resolved_file_path, sheet_name)`` tuples for an Excel file or folder."""
    if not path_str or not os.path.exists(path_str):
        raise FileNotFoundError(f"Excel path not found: {path_str}")

    target = Path(path_str)
    excel_files: list[Path] = []
    if target.is_file() and target.suffix.lower() in (".xlsx", ".xlsm"):
        excel_files.append(target)
    elif target.is_dir():
        for item in sorted(target.iterdir()):
            if (
                item.is_file()
                and not item.name.startswith("~$")
                and item.suffix.lower() in (".xlsx", ".xlsm")
            ):
                excel_files.append(item)

    if not excel_files:
        raise FileNotFoundError(f"No .xlsx files found at: {path_str}")

    discovered: list[tuple[str, str, str]] = []
    seen_views: set[str] = set()
    multi_file = len(excel_files) > 1 or target.is_dir()

    for fpath in excel_files:
        resolved = str(fpath.resolve())
        sheets = _read_xlsx_sheet_names(fpath)

        file_stem = _sanitize_table_name(fpath.name)
        for sheet in sheets:
            sheet_clean = _sanitize_table_name(sheet)
            if multi_file:
                base_name = file_stem if len(sheets) == 1 else f"{file_stem}_{sheet_clean}"
            else:
                base_name = sheet_clean
            view_name = base_name
            suffix = 2
            while view_name in seen_views:
                view_name = f"{base_name}_{suffix}"
                suffix += 1
            seen_views.add(view_name)
            discovered.append((view_name, resolved, sheet))

    return discovered


def _map_oracle_desc_to_duckdb(desc_item: Any) -> str:
    """Map an oracledb cursor.description tuple to a DuckDB SQL column type."""
    type_code = desc_item[1] if len(desc_item) > 1 else None
    type_name = str(getattr(type_code, "name", type_code) or "").upper()
    precision = desc_item[4] if len(desc_item) > 4 else None
    scale = desc_item[5] if len(desc_item) > 5 else None

    if "NUMBER" in type_name or "INT" in type_name:
        if scale == 0 and precision is not None and 0 < precision <= 18:
            return "BIGINT"
        return "DOUBLE"
    if "FLOAT" in type_name or "DOUBLE" in type_name:
        return "DOUBLE"
    if "TIMESTAMP" in type_name or "DATE" in type_name:
        return "TIMESTAMP"
    if "BLOB" in type_name or "RAW" in type_name:
        return "BLOB"
    if "BOOL" in type_name:
        return "BOOLEAN"
    return "VARCHAR"


class DuckDBManager:
    """Manages embedded DuckDB sessions for CSV directories and analytical caches."""

    @staticmethod
    def create_csv_session(path_str: str) -> duckdb.DuckDBPyConnection:
        """
        Creates an in-memory DuckDB connection with views mounted for all .csv files.

        Args:
            path_str: Path to a CSV file or a folder containing .csv files.

        Returns:
            duckdb.DuckDBPyConnection: Active connection with registered views.
        """
        if not path_str or not os.path.exists(path_str):
            raise FileNotFoundError(f"CSV path does not exist: {path_str}")

        conn = duckdb.connect(database=":memory:")
        target_path = Path(path_str)

        if target_path.is_file() and target_path.suffix.lower() == ".csv":
            view_name = _sanitize_table_name(target_path.name)
            escaped_path = str(target_path.resolve()).replace("\\", "/")
            conn.execute(
                f'CREATE OR REPLACE VIEW "{view_name}" AS '
                f"SELECT * FROM read_csv_auto('{escaped_path}', all_varchar=false, sample_size=2048)"
            )
            if view_name != target_path.name:
                conn.execute(
                    f'CREATE OR REPLACE VIEW "{target_path.name}" AS '
                    f"SELECT * FROM read_csv_auto('{escaped_path}', all_varchar=false, sample_size=2048)"
                )
        elif target_path.is_dir():
            for item in target_path.iterdir():
                if item.is_file() and item.suffix.lower() == ".csv":
                    view_name = _sanitize_table_name(item.name)
                    escaped_path = str(item.resolve()).replace("\\", "/")
                    try:
                        conn.execute(
                            f'CREATE OR REPLACE VIEW "{view_name}" AS '
                            f"SELECT * FROM read_csv_auto('{escaped_path}', all_varchar=false, sample_size=2048)"
                        )
                    except Exception:
                        # Fallback for irregular CSVs: all_varchar=true
                        conn.execute(
                            f'CREATE OR REPLACE VIEW "{view_name}" AS '
                            f"SELECT * FROM read_csv_auto('{escaped_path}', all_varchar=true)"
                        )
                    if view_name != item.name:
                        try:
                            conn.execute(
                                f'CREATE OR REPLACE VIEW "{item.name}" AS '
                                f'SELECT * FROM "{view_name}"'
                            )
                        except Exception:
                            pass
        return ThreadSafeConnectionProxy(conn)

    @staticmethod
    def get_servicenow_duckdb_path(conn_id: str | int) -> str:
        """Returns the local DuckDB database path for a ServiceNow connection."""
        from db.db_connections import user_data_path
        db_file = user_data_path(f"databases/servicenow_{conn_id}.duckdb")
        Path(db_file).parent.mkdir(parents=True, exist_ok=True)
        return str(Path(db_file).resolve())

    @staticmethod
    def create_servicenow_session(
        conn_id: str | int,
        use_display_values: bool = True,
    ) -> duckdb.DuckDBPyConnection:
        """
        Opens a connection to the local persistent DuckDB database for ServiceNow.

        Args:
            conn_id: Unique identifier for the ServiceNow connection.
            use_display_values: When False, routes queries to raw value views.

        Returns:
            duckdb.DuckDBPyConnection
        """
        db_path = DuckDBManager.get_servicenow_duckdb_path(conn_id)
        if not os.path.exists(db_path):
            init_conn = duckdb.connect(database=db_path)
            init_conn.close()
        conn = duckdb.connect(database=db_path, read_only=True)
        if not use_display_values:
            has_raw_schema = conn.execute(
                "SELECT 1 FROM information_schema.schemata WHERE schema_name = '_sn_raw_vals'"
            ).fetchone()
            if has_raw_schema:
                return ThreadSafeConnectionProxy(_ServiceNowConnectionProxy(conn, "_sn_raw_vals"))
        return ThreadSafeConnectionProxy(conn)

    # ------------------------------------------------------------------
    # Unified Data Source (UDS) Embedded Workspace Management
    # ------------------------------------------------------------------

    @staticmethod
    def sanitize_alias(name: str) -> str:
        """Sanitizes a source name into an unquoted lowercase SQL catalog alias."""
        from db.db_modifications import sanitize_sql_alias
        return sanitize_sql_alias(name)

    @staticmethod
    def get_uds_duckdb_path(conn_id: str | int) -> str:
        """Returns the local persistent workspace path for a UDS connection."""
        from db.db_connections import user_data_path
        db_file = user_data_path(f"databases/uds_{conn_id}.duckdb")
        Path(db_file).parent.mkdir(parents=True, exist_ok=True)
        return str(Path(db_file).resolve())

    @staticmethod
    def _escape_sql_literal(value: Any) -> str:
        return str(value or "").replace("'", "''")

    @staticmethod
    def _parse_source_options(source_data: dict[str, Any]) -> dict[str, Any]:
        opts = source_data.get("options")
        if isinstance(opts, dict):
            return opts
        raw = source_data.get("options_json")
        if isinstance(raw, str) and raw.strip():
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    return parsed
            except Exception:
                pass
        return {}

    @staticmethod
    def build_attach_sql(source_data: dict[str, Any], mask_passwords: bool = False) -> list[str]:
        """Builds the DuckDB SQL statements needed to mount a UDS data source."""
        source_type = (source_data.get("source_type") or source_data.get("db_type") or "POSTGRES").upper()
        alias = DuckDBManager.sanitize_alias(
            source_data.get("alias") or source_data.get("short_name") or source_data.get("source_name") or source_data.get("name") or "source"
        )
        read_only = True if source_data.get("read_only") is None else bool(source_data.get("read_only"))
        opts = DuckDBManager._parse_source_options(source_data)
        esc = DuckDBManager._escape_sql_literal
        stmts: list[str] = []

        if source_type == "POSTGRES":
            secret_name = f"sec_{alias}"
            host = esc(source_data.get("host") or "localhost")
            port = int(source_data.get("port") or 5432)
            database = esc(source_data.get("database") or source_data.get("database_name") or "postgres")
            user = esc(source_data.get("user") or source_data.get("username") or "postgres")
            pwd = "***" if mask_passwords else esc(source_data.get("password") or "")
            stmts.append("INSTALL postgres; LOAD postgres;")
            stmts.append(
                f"CREATE OR REPLACE SECRET {secret_name} (\n"
                f"    TYPE postgres,\n"
                f"    HOST '{host}',\n"
                f"    PORT {port},\n"
                f"    DATABASE '{database}',\n"
                f"    USER '{user}',\n"
                f"    PASSWORD '{pwd}'\n"
                f");"
            )
            attach_opts = ["TYPE postgres", f"SECRET {secret_name}"]
            if read_only:
                attach_opts.append("READ_ONLY")
            target_schema = opts.get("target_schema") or source_data.get("schema_name")
            if target_schema and str(target_schema).strip():
                attach_opts.append(f"SCHEMA '{esc(target_schema)}'")
            stmts.append(f"ATTACH '' AS \"{alias}\" ({', '.join(attach_opts)});")
            pg_conn_limit = opts.get("pg_connection_limit")
            if pg_conn_limit:
                stmts.append(f"SET pg_connection_limit = {int(pg_conn_limit)};")
            if opts.get("pg_array_as_varchar"):
                stmts.append("SET pg_array_as_varchar = true;")

        elif source_type == "SQLITE":
            db_path = esc(source_data.get("db_path") or source_data.get("file_path") or "")
            stmts.append("INSTALL sqlite; LOAD sqlite;")
            attach_opts = ["TYPE sqlite"]
            if read_only:
                attach_opts.append("READ_ONLY")
            stmts.append(f"ATTACH '{db_path}' AS \"{alias}\" ({', '.join(attach_opts)});")

        elif source_type == "SERVICENOW":
            linked_id = source_data.get("linked_connection_id") or source_data.get("id") or "default"
            sn_path = esc(DuckDBManager.get_servicenow_duckdb_path(linked_id))
            stmts.append(f"ATTACH '{sn_path}' AS \"{alias}\" (READ_ONLY);")

        elif source_type in ("CSV", "FILE", "FLAT_FILE"):
            file_path = source_data.get("file_path") or source_data.get("db_path") or ""
            stmts.append(f"-- Mount CSV source '{esc(file_path)}' into schema \"{alias}\"")

        elif source_type in ("EXCEL", "XLSX"):
            file_path = source_data.get("file_path") or source_data.get("db_path") or ""
            stmts.append(f"-- Mount Excel source '{esc(file_path)}' into schema \"{alias}\"")

        elif source_type in ("ORACLE", "ORACLE_DB"):
            sync_mode = (source_data.get("sync_mode") or "live").lower()
            if sync_mode == "cached":
                stmts.append(f"-- Cached Oracle snapshot schema \"{alias}\" (synced via oracledb)")
            else:
                secret_name = f"sec_{alias}"
                host = esc(source_data.get("host") or "localhost")
                port = int(source_data.get("port") or 1521)
                service = esc(
                    source_data.get("service_name")
                    or source_data.get("database")
                    or source_data.get("database_name")
                    or "XE"
                )
                user = esc(source_data.get("user") or source_data.get("username") or "")
                pwd = "***" if mask_passwords else esc(source_data.get("password") or "")
                stmts.append("INSTALL oracle FROM community; LOAD oracle;")
                stmts.append(
                    f"CREATE OR REPLACE SECRET {secret_name} (\n"
                    f"    TYPE oracle,\n"
                    f"    HOST '{host}',\n"
                    f"    PORT {port},\n"
                    f"    SERVICE '{service}',\n"
                    f"    USER '{user}',\n"
                    f"    PASSWORD '{pwd}'\n"
                    f");"
                )
                attach_opts = ["TYPE oracle", f"SECRET {secret_name}"]
                if read_only:
                    attach_opts.append("READ_ONLY")
                stmts.append(f"ATTACH '' AS \"{alias}\" ({', '.join(attach_opts)});")

        return stmts

    @staticmethod
    def _mount_csv_into_uds(conn: duckdb.DuckDBPyConnection, alias: str, source_data: dict[str, Any]) -> None:
        """Mounts CSV file(s) as views under a dedicated schema inside the UDS workspace."""
        conn.execute(f'CREATE SCHEMA IF NOT EXISTS "{alias}"')
        f_path = source_data.get("file_path") or source_data.get("db_path") or ""
        opts = DuckDBManager._parse_source_options(source_data)
        all_varchar = bool(opts.get("all_varchar", False))

        csv_files: list[tuple[str, str]] = []
        if source_data.get("csv_files"):
            for cf in source_data["csv_files"]:
                p = cf.get("file_path") or ""
                if p and os.path.exists(p):
                    t_name = _sanitize_table_name(cf.get("table_name") or os.path.basename(p))
                    csv_files.append((t_name, p))
        elif f_path and os.path.exists(f_path):
            target = Path(f_path)
            if target.is_file() and target.suffix.lower() == ".csv":
                csv_files.append((_sanitize_table_name(target.name), str(target.resolve())))
            elif target.is_dir():
                for item in sorted(target.iterdir()):
                    if item.is_file() and item.suffix.lower() == ".csv":
                        csv_files.append((_sanitize_table_name(item.name), str(item.resolve())))
        else:
            raise FileNotFoundError(f"CSV path not found: {f_path}")

        for tbl_name, path_str in csv_files:
            escaped = path_str.replace("\\", "/")
            if all_varchar:
                conn.execute(
                    f'CREATE OR REPLACE VIEW "{alias}"."{tbl_name}" AS '
                    f"SELECT * FROM read_csv_auto('{escaped}', all_varchar=true)"
                )
            else:
                try:
                    conn.execute(
                        f'CREATE OR REPLACE VIEW "{alias}"."{tbl_name}" AS '
                        f"SELECT * FROM read_csv_auto('{escaped}', all_varchar=false, sample_size=2048)"
                    )
                except Exception:
                    conn.execute(
                        f'CREATE OR REPLACE VIEW "{alias}"."{tbl_name}" AS '
                        f"SELECT * FROM read_csv_auto('{escaped}', all_varchar=true)"
                    )

    @staticmethod
    def _mount_excel_into_uds(conn: duckdb.DuckDBPyConnection, alias: str, source_data: dict[str, Any]) -> None:
        """Mounts Excel (.xlsx) workbook sheet(s) as views under a dedicated schema inside UDS."""
        conn.execute("INSTALL excel; LOAD excel;")
        conn.execute(f'CREATE SCHEMA IF NOT EXISTS "{alias}"')
        f_path = source_data.get("file_path") or source_data.get("db_path") or ""
        sheets = _discover_excel_sheets(f_path)
        for view_name, resolved_path, sheet_name in sheets:
            esc_path = resolved_path.replace("\\", "/").replace("'", "''")
            esc_sheet = DuckDBManager._escape_sql_literal(sheet_name)
            conn.execute(
                f'CREATE OR REPLACE VIEW "{alias}"."{view_name}" AS '
                f"SELECT * FROM read_xlsx('{esc_path}', sheet='{esc_sheet}', header=true)"
            )

    @staticmethod
    def create_uds_session(
        conn_data: dict[str, Any],
        data_sources: list[dict[str, Any]] | None = None,
    ) -> tuple[duckdb.DuckDBPyConnection, dict[str, dict[str, Any]]]:
        """Opens a UDS workspace session and mounts all configured sources with per-source error isolation."""
        conn_id = conn_data.get("id")
        if data_sources is None:
            if conn_id:
                from db.db_retrieval import get_data_sources_by_connection
                data_sources = get_data_sources_by_connection(conn_id)
            else:
                data_sources = conn_data.get("usf_data_sources") or []

        needs_local_store = any(
            (ds.get("sync_mode") or "live").lower() == "cached"
            for ds in data_sources
        )
        explicit_mode = (conn_data.get("storage_mode") or "").lower()
        if explicit_mode == "memory":
            use_persistent = False
        elif explicit_mode == "persistent":
            use_persistent = bool(conn_id)
        else:
            db_candidate = DuckDBManager.get_uds_duckdb_path(conn_id) if conn_id else ""
            use_persistent = bool(conn_id and (needs_local_store or (db_candidate and os.path.exists(db_candidate))))

        if use_persistent and conn_id:
            db_path = conn_data.get("db_path") or DuckDBManager.get_uds_duckdb_path(conn_id)
            conn = duckdb.connect(database=db_path)
        else:
            conn = duckdb.connect(database=":memory:")

        memory_limit = conn_data.get("memory_limit")
        if memory_limit and str(memory_limit).lower() != "auto":
            conn.execute(f"SET memory_limit = '{DuckDBManager._escape_sql_literal(memory_limit)}'")
        threads = conn_data.get("threads")
        if threads and str(threads).lower() != "auto":
            conn.execute(f"SET threads = {int(threads)}")

        statuses: dict[str, dict[str, Any]] = {}
        for ds in data_sources:
            alias = DuckDBManager.sanitize_alias(
                ds.get("alias") or ds.get("short_name") or ds.get("source_name") or ds.get("name") or "source"
            )
            source_type = (ds.get("source_type") or ds.get("db_type") or "POSTGRES").upper()
            sync_mode = (ds.get("sync_mode") or "live").lower()
            t0 = time.perf_counter()
            try:
                if source_type in ("CSV", "FILE", "FLAT_FILE"):
                    DuckDBManager._mount_csv_into_uds(conn, alias, ds)
                    mode_label = "Local File"
                elif source_type in ("EXCEL", "XLSX"):
                    DuckDBManager._mount_excel_into_uds(conn, alias, ds)
                    mode_label = "Local File"
                elif source_type in ("ORACLE", "ORACLE_DB"):
                    if sync_mode == "cached":
                        conn.execute(f'CREATE SCHEMA IF NOT EXISTS "{alias}"')
                        existing_cnt = conn.execute(
                            "SELECT COUNT(*) FROM duckdb_tables() WHERE NOT internal AND schema_name = ?",
                            [alias],
                        ).fetchone()[0]
                        if existing_cnt == 0 and ds.get("selected_tables"):
                            DuckDBManager.refresh_uds_oracle_cache(conn, ds)
                        mode_label = "Cached"
                    else:
                        for stmt in DuckDBManager.build_attach_sql(ds, mask_passwords=False):
                            for sub in [s.strip() for s in stmt.split(";") if s.strip() and not s.strip().startswith("--")]:
                                conn.execute(sub)
                        mode_label = "Live"
                elif source_type == "SERVICENOW":
                    linked_id = ds.get("linked_connection_id") or ds.get("id") or "default"
                    sn_path = DuckDBManager.get_servicenow_duckdb_path(linked_id)
                    selected_tbls = [
                        (t.get("table") or t.get("name") or t.get("table_name") or "").strip().lower()
                        for t in (ds.get("selected_tables") or [])
                        if isinstance(t, dict)
                    ]
                    selected_tbls = [t for t in selected_tbls if t]

                    if selected_tbls:
                        from db.servicenow_dlt import get_synced_tables, sync_servicenow_table
                        synced = {t.lower() for t in get_synced_tables(sn_path)} if os.path.exists(sn_path) else set()
                        missing = [t for t in selected_tbls if t not in synced]
                        if missing:
                            sn_cfg = dict(ds)
                            sn_cfg["id"] = linked_id
                            for tbl_name in missing:
                                sync_servicenow_table(sn_cfg, tbl_name)
                    elif not os.path.exists(sn_path):
                        if sync_mode == "cached":
                            raise FileNotFoundError(f"ServiceNow cache not synced yet: {sn_path}")
                        from db.servicenow_metadata import test_servicenow_connection
                        ok, msg = test_servicenow_connection(ds)
                        if not ok:
                            raise ConnectionError(msg)
                        os.makedirs(os.path.dirname(sn_path), exist_ok=True)
                        tmp_sn = duckdb.connect(sn_path)
                        tmp_sn.close()

                    if not os.path.exists(sn_path):
                        raise FileNotFoundError(f"ServiceNow cache not synced yet: {sn_path}")
                    esc_path = DuckDBManager._escape_sql_literal(sn_path)
                    conn.execute(f'ATTACH \'{esc_path}\' AS "{alias}" (READ_ONLY)')
                    mode_label = "Cached" if sync_mode == "cached" else "Live"
                elif source_type == "SQLITE":
                    db_path = ds.get("db_path") or ds.get("file_path") or ""
                    if not db_path or not os.path.exists(db_path):
                        raise FileNotFoundError(f"SQLite file not found: {db_path}")
                    for stmt in DuckDBManager.build_attach_sql(ds, mask_passwords=False):
                        for sub in [s.strip() for s in stmt.split(";") if s.strip() and not s.strip().startswith("--")]:
                            conn.execute(sub)
                    mode_label = "Local File"
                else:
                    for stmt in DuckDBManager.build_attach_sql(ds, mask_passwords=False):
                        for sub in [s.strip() for s in stmt.split(";") if s.strip() and not s.strip().startswith("--")]:
                            conn.execute(sub)
                    mode_label = "Live"

                statuses[alias] = {
                    "ok": True,
                    "error": None,
                    "mode": mode_label,
                    "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
                }
            except Exception as exc:
                statuses[alias] = {
                    "ok": False,
                    "error": str(exc),
                    "mode": "Error",
                    "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
                }

        return ThreadSafeConnectionProxy(conn), statuses

    @staticmethod
    def refresh_uds_oracle_cache(
        uds_conn: duckdb.DuckDBPyConnection,
        source_data: dict[str, Any],
    ) -> list[str]:
        """Materializes selected Oracle tables into the UDS workspace schema using oracledb."""
        from db.db_connections import get_pooled_oracle_connection

        alias = DuckDBManager.sanitize_alias(
            source_data.get("alias") or source_data.get("short_name") or source_data.get("name") or "oracle_src"
        )
        uds_conn.execute(f'CREATE SCHEMA IF NOT EXISTS "{alias}"')
        selected = source_data.get("selected_tables") or []
        if not selected:
            return []

        ora_conn = get_pooled_oracle_connection(source_data, use_pool=False)
        if not ora_conn:
            raise ConnectionError("Could not connect to Oracle source for cache refresh.")

        cached_tables: list[str] = []
        try:
            cur = ora_conn.cursor()
            for item in selected:
                if isinstance(item, dict):
                    schema = item.get("schema") or source_data.get("user") or ""
                    tbl = item.get("table") or item.get("table_name") or ""
                elif "." in str(item):
                    schema, tbl = str(item).split(".", 1)
                else:
                    schema = source_data.get("schema_name") or source_data.get("user") or ""
                    tbl = str(item)
                if not tbl:
                    continue
                fq_ora = f'"{schema.upper()}"."{tbl}"' if schema else f'"{tbl}"'
                cur.execute(f"SELECT * FROM {fq_ora}")
                desc = cur.description or []
                if not desc:
                    continue
                cols = [d[0] for d in desc]
                local_name = _sanitize_table_name(tbl)
                col_defs = ", ".join(
                    f'"{str(c).replace(chr(34), chr(34) * 2)}" {_map_oracle_desc_to_duckdb(d)}'
                    for c, d in zip(cols, desc)
                )
                uds_conn.execute(f'DROP TABLE IF EXISTS "{alias}"."{local_name}"')
                uds_conn.execute(f'CREATE TABLE "{alias}"."{local_name}" ({col_defs})')

                placeholders = ", ".join(["?"] * len(cols))
                insert_sql = f'INSERT INTO "{alias}"."{local_name}" VALUES ({placeholders})'
                uds_conn.execute("BEGIN TRANSACTION")
                try:
                    while True:
                        chunk = cur.fetchmany(10000)
                        if not chunk:
                            break
                        uds_conn.executemany(insert_sql, chunk)
                    uds_conn.execute("COMMIT")
                except Exception:
                    uds_conn.execute("ROLLBACK")
                    raise
                cached_tables.append(local_name)
        finally:
            try:
                ora_conn.close()
            except Exception:
                pass
        return cached_tables

    @staticmethod
    def list_uds_catalog(
        uds_conn: duckdb.DuckDBPyConnection,
        hide_system: bool = True,
    ) -> dict[str, Any]:
        """Introspects attached databases, schemas, tables, views, and columns from a UDS session."""
        sys_schemas = {"information_schema", "pg_catalog"}
        databases = [r[0] for r in uds_conn.execute("SELECT database_name FROM duckdb_databases() ORDER BY database_name").fetchall()]
        tables_rows = uds_conn.execute(
            "SELECT database_name, schema_name, table_name, 'TABLE' AS obj_type FROM duckdb_tables() WHERE NOT internal "
            "UNION ALL "
            "SELECT database_name, schema_name, view_name, 'VIEW' AS obj_type FROM duckdb_views() WHERE NOT internal "
            "ORDER BY 1, 2, 3"
        ).fetchall()

        catalog: dict[str, dict[str, list[dict[str, str]]]] = {}
        for db_name in databases:
            if hide_system and db_name in ("system", "temp"):
                continue
            catalog[db_name] = {}

        for db_name, schema_name, obj_name, obj_type in tables_rows:
            if hide_system and (db_name in ("system", "temp") or schema_name in sys_schemas):
                continue
            catalog.setdefault(db_name, {}).setdefault(schema_name, []).append({
                "name": obj_name,
                "type": obj_type,
            })
        return catalog
