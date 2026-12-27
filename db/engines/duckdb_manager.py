"""DuckDB connection and session management for flat files (CSV) and analytical sources."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import time
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any
import duckdb

from db.connection_lock import ThreadSafeConnectionProxy

logger = logging.getLogger(__name__)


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


def _format_oracle_column_type(
    data_type: Any,
    data_length: Any,
    precision: Any,
    scale: Any,
) -> str:
    """Format an Oracle data dictionary column type for display."""
    dtype = str(data_type or "")
    if dtype == "NUMBER" and precision is not None:
        return f"NUMBER({precision},{scale or 0})"
    if dtype in ("VARCHAR2", "CHAR", "NVARCHAR2", "NCHAR") and data_length:
        return f"{dtype}({data_length})"
    return dtype


def _map_oracle_desc_to_duckdb(desc_item: Any) -> str:
    """Map an oracledb cursor.description tuple to a DuckDB SQL column type."""
    type_code = desc_item[1] if len(desc_item) > 1 else None
    type_name = str(getattr(type_code, "name", type_code) or "").upper()
    precision = desc_item[4] if len(desc_item) > 4 else None
    scale = desc_item[5] if len(desc_item) > 5 else None

    if "NUMBER" in type_name or "INT" in type_name:
        if precision is not None and 1 <= precision <= 38:
            eff_scale = 0 if scale is None else scale
            if 0 <= eff_scale <= precision:
                return f"DECIMAL({precision},{eff_scale})"
        if "INT" in type_name:
            return "BIGINT"
        return "DOUBLE"
    if "FLOAT" in type_name or "DOUBLE" in type_name:
        return "DOUBLE"
    if "TIMESTAMP" in type_name or "DATE" in type_name:
        if "TZ" in type_name or "TIME ZONE" in type_name:
            return "TIMESTAMPTZ"
        return "TIMESTAMP"
    if "BLOB" in type_name or "RAW" in type_name:
        return "BLOB"
    if "BOOL" in type_name:
        return "BOOLEAN"
    return "VARCHAR"


class DuckDBManager:
    """Manages embedded DuckDB sessions for CSV directories and analytical caches."""

    @staticmethod
    def _create_csv_view(
        conn: duckdb.DuckDBPyConnection,
        qualified_view: str,
        escaped_path: str,
        projection: str = "*",
        all_varchar: bool = False,
    ) -> None:
        """Create a DuckDB view for a CSV file with progressive sniffing fallbacks."""
        esc_sql_path = escaped_path.replace("'", "''")
        if all_varchar:
            attempts = [
                f"read_csv_auto('{esc_sql_path}', all_varchar=true)",
                f"read_csv_auto('{esc_sql_path}', all_varchar=true, strict_mode=false, ignore_errors=true, null_padding=true)",
            ]
        else:
            attempts = [
                f"read_csv_auto('{esc_sql_path}', all_varchar=false, sample_size=2048)",
                f"read_csv_auto('{esc_sql_path}', all_varchar=true)",
                f"read_csv_auto('{esc_sql_path}', all_varchar=true, strict_mode=false, ignore_errors=true, null_padding=true)",
            ]
        last_exc: Exception | None = None
        for reader_expr in attempts:
            try:
                conn.execute(
                    f"CREATE OR REPLACE VIEW {qualified_view} AS "
                    f"SELECT {projection} FROM {reader_expr}"
                )
                return
            except Exception as exc:
                last_exc = exc
        if last_exc is not None:
            raise last_exc

    @staticmethod
    def create_csv_session(
        path_str: str,
        options: dict[str, Any] | None = None,
    ) -> duckdb.DuckDBPyConnection:
        """
        Creates an in-memory DuckDB connection with views mounted for all .csv files.

        Args:
            path_str: Path to a CSV file or a folder containing .csv files.
            options: Optional flat-file options dict (supports ``all_varchar`` and ``table_overrides``).

        Returns:
            duckdb.DuckDBPyConnection: Active connection with registered views.
        """
        if not path_str or not os.path.exists(path_str):
            raise FileNotFoundError(f"CSV path does not exist: {path_str}")

        conn = duckdb.connect(database=":memory:")
        target_path = Path(path_str)
        opts = options if isinstance(options, dict) else {}
        all_varchar = bool(opts.get("all_varchar", False))

        if target_path.is_file() and target_path.suffix.lower() == ".csv":
            orig_name = _sanitize_table_name(target_path.name)
            view_name, projection = DuckDBManager.resolve_flat_file_override(opts, orig_name)
            escaped_path = str(target_path.resolve()).replace("\\", "/")
            DuckDBManager._create_csv_view(
                conn, f'"{view_name}"', escaped_path, projection=projection, all_varchar=all_varchar
            )
            if view_name == orig_name and view_name != target_path.name:
                try:
                    conn.execute(
                        f'CREATE OR REPLACE VIEW "{target_path.name}" AS '
                        f'SELECT * FROM "{view_name}"'
                    )
                except Exception:
                    pass
        elif target_path.is_dir():
            for item in target_path.iterdir():
                if item.is_file() and item.suffix.lower() == ".csv":
                    orig_name = _sanitize_table_name(item.name)
                    view_name, projection = DuckDBManager.resolve_flat_file_override(opts, orig_name)
                    escaped_path = str(item.resolve()).replace("\\", "/")
                    try:
                        DuckDBManager._create_csv_view(
                            conn, f'"{view_name}"', escaped_path, projection=projection, all_varchar=all_varchar
                        )
                    except Exception:
                        continue
                    if view_name == orig_name and view_name != item.name:
                        try:
                            conn.execute(
                                f'CREATE OR REPLACE VIEW "{item.name}" AS '
                                f'SELECT * FROM "{view_name}"'
                            )
                        except Exception:
                            pass
        return ThreadSafeConnectionProxy(conn)

    @staticmethod
    def _execute_attach_stmt(conn: duckdb.DuckDBPyConnection, stmt: str) -> None:
        """Execute attach/extension SQL, trying LOAD before INSTALL to avoid redundant checks."""
        subs = [s.strip() for s in stmt.split(";") if s.strip() and not s.strip().startswith("--")]
        i = 0
        while i < len(subs):
            sub = subs[i]
            m_inst = re.fullmatch(
                r"INSTALL\s+([A-Za-z0-9_]+)(?:\s+FROM\s+[A-Za-z0-9_]+)?",
                sub,
                re.IGNORECASE,
            )
            if m_inst:
                ext = m_inst.group(1)
                has_next_load = (
                    i + 1 < len(subs)
                    and re.fullmatch(rf"LOAD\s+{re.escape(ext)}", subs[i + 1], re.IGNORECASE) is not None
                )
                try:
                    conn.execute(f"LOAD {ext}")
                    i += 2 if has_next_load else 1
                    continue
                except Exception:
                    conn.execute(sub)
                    if has_next_load:
                        conn.execute(subs[i + 1])
                        i += 2
                    else:
                        i += 1
                    continue
            conn.execute(sub)
            i += 1

    @staticmethod
    def create_excel_session(
        path_str: str,
        options: dict[str, Any] | None = None,
    ) -> ThreadSafeConnectionProxy:
        """Creates an in-memory DuckDB connection with views mounted for Excel (.xlsx/.xlsm) sheets."""
        if not path_str or not os.path.exists(path_str):
            raise FileNotFoundError(f"Excel path does not exist: {path_str}")

        conn = duckdb.connect(database=":memory:")
        DuckDBManager._execute_attach_stmt(conn, "INSTALL excel; LOAD excel;")
        opts = options if isinstance(options, dict) else {}
        for orig_view, resolved_path, sheet_name in _discover_excel_sheets(path_str):
            view_name, projection = DuckDBManager.resolve_flat_file_override(opts, orig_view)
            esc_path = resolved_path.replace("\\", "/").replace("'", "''")
            esc_sheet = DuckDBManager._escape_sql_literal(sheet_name)
            conn.execute(
                f'CREATE OR REPLACE VIEW "{view_name}" AS '
                f"SELECT {projection} FROM read_xlsx('{esc_path}', sheet='{esc_sheet}', header=true)"
            )
        return ThreadSafeConnectionProxy(conn)

    @staticmethod
    def _resolve_cache_duckdb_path(filename: str) -> str:
        """Return the local cache DB path under ``databases/cache/``, migrating legacy files when possible."""
        from db.db_connections import user_data_path

        cache_path = Path(user_data_path(f"databases/cache/{filename}"))
        legacy_path = Path(user_data_path(f"databases/{filename}"))
        cache_path.parent.mkdir(parents=True, exist_ok=True)

        if not cache_path.exists() and legacy_path.exists():
            try:
                shutil.move(str(legacy_path), str(cache_path))
                for suffix in (".wal", ".tmp"):
                    sidecar = Path(f"{legacy_path}{suffix}")
                    if sidecar.exists():
                        shutil.move(str(sidecar), f"{cache_path}{suffix}")
            except OSError:
                return str(legacy_path.resolve())

        return str(cache_path.resolve())

    @staticmethod
    def get_servicenow_duckdb_path(conn_id: str | int) -> str:
        """Returns the local DuckDB database path for a ServiceNow connection."""
        return DuckDBManager._resolve_cache_duckdb_path(f"servicenow_{conn_id}.duckdb")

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

    @staticmethod
    def get_salesforce_duckdb_path(conn_id: str | int) -> str:
        """Returns the local DuckDB database path for a Salesforce connection."""
        return DuckDBManager._resolve_cache_duckdb_path(f"salesforce_{conn_id}.duckdb")

    @staticmethod
    def create_salesforce_session(conn_id: str | int) -> duckdb.DuckDBPyConnection:
        """Opens a read-only connection to the local persistent DuckDB database for Salesforce."""
        db_path = DuckDBManager.get_salesforce_duckdb_path(conn_id)
        if not os.path.exists(db_path):
            init_conn = duckdb.connect(database=db_path)
            init_conn.close()
        conn = duckdb.connect(database=db_path, read_only=True)
        return ThreadSafeConnectionProxy(conn)

    # ------------------------------------------------------------------
    # Unified Data Source (UDS) Embedded Workspace Management
    # ------------------------------------------------------------------

    @staticmethod
    def sanitize_alias(name: str) -> str:
        """Sanitizes a source name into an unquoted lowercase SQL catalog alias."""
        from db.metadata.modifications import sanitize_sql_alias
        return sanitize_sql_alias(name)

    @staticmethod
    def get_uds_duckdb_path(conn_id: str | int) -> str:
        """Returns the local persistent workspace path for a UDS connection."""
        return DuckDBManager._resolve_cache_duckdb_path(f"uds_{conn_id}.duckdb")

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
    def resolve_uds_oracle_extension(data_sources: list[dict[str, Any]] | None) -> str | None:
        """Return 'oracle' if any live Oracle source uses Oracle Client, 'oracle_scanner' if pure wire-protocol, else None."""
        from db.engines.oracle_utils import uses_oracle_client

        live_oracle = [
            ds for ds in (data_sources or [])
            if (ds.get("source_type") or ds.get("db_type") or "").upper() in ("ORACLE", "ORACLE_DB")
            and (ds.get("sync_mode") or "live").lower() != "cached"
        ]
        if not live_oracle:
            return None
        return "oracle" if any(uses_oracle_client(ds) for ds in live_oracle) else "oracle_scanner"

    @staticmethod
    def _parse_tns_entry(tns_dir: str, tns_alias: str) -> tuple[str, int | None, str, str]:
        """Return ``(host, port, service_name, db_type)`` parsed from ``tnsnames.ora`` if present."""
        if not tns_dir or not tns_alias:
            return "", None, "", ""
        tns_file = Path(tns_dir) / "tnsnames.ora"
        if not tns_file.is_file():
            return "", None, "", ""
        content = tns_file.read_text(encoding="utf-8", errors="ignore")
        m_block = re.search(
            rf"(?im)^\s*(?:[A-Za-z0-9_.-]+\s*,\s*)*{re.escape(tns_alias)}\s*=\s*(.+?)(?=^\s*[A-Za-z0-9_.-]+\s*=|\Z)",
            content,
            re.DOTALL,
        )
        if not m_block:
            return "", None, "", ""
        block = m_block.group(1)
        mh = re.search(r"HOST\s*=\s*([^)\s]+)", block, re.IGNORECASE)
        mp = re.search(r"PORT\s*=\s*(\d+)", block, re.IGNORECASE)
        ms_svc = re.search(r"SERVICE_NAME\s*=\s*([^)\s]+)", block, re.IGNORECASE)
        ms_sid = re.search(r"SID\s*=\s*([^)\s]+)", block, re.IGNORECASE)
        host = mh.group(1).strip() if mh else ""
        port = int(mp.group(1)) if mp else None
        if ms_svc:
            return host, port, ms_svc.group(1).strip(), "service_name"
        if ms_sid:
            return host, port, ms_sid.group(1).strip(), "sid"
        return host, port, "", ""

    @staticmethod
    def build_attach_sql(
        source_data: dict[str, Any],
        mask_passwords: bool = False,
        oracle_ext: str | None = None,
    ) -> list[str]:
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

        elif source_type == "SALESFORCE":
            linked_id = source_data.get("linked_connection_id") or source_data.get("id") or "default"
            sf_path = esc(DuckDBManager.get_salesforce_duckdb_path(linked_id))
            stmts.append(f"ATTACH '{sf_path}' AS \"{alias}\" (READ_ONLY);")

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
                from db.engines.oracle_utils import find_default_tns_admin_dir, parse_oracle_dsn, uses_oracle_client

                ext = oracle_ext or ("oracle" if uses_oracle_client(source_data) else "oracle_scanner")
                secret_name = f"sec_{alias}"
                raw_host = source_data.get("host") or ""
                raw_port = source_data.get("port")
                raw_service = (
                    source_data.get("service_name")
                    or source_data.get("database")
                    or source_data.get("database_name")
                    or ""
                )
                dsn = str(source_data.get("dsn") or "").strip()
                conn_mode = str(source_data.get("connection_mode") or source_data.get("conn_mode") or "").strip().lower()
                db_type = str(source_data.get("database_type") or source_data.get("oracle_db_type") or "service_name").strip().lower()
                tns_dir = str(source_data.get("tns_admin") or source_data.get("config_dir") or "").strip()
                if not tns_dir and conn_mode == "tns":
                    tns_dir = find_default_tns_admin_dir()
                tns_alias = str(source_data.get("tns_alias") or raw_service or dsn or "").strip()

                user = esc(source_data.get("user") or source_data.get("username") or "")
                pwd = "***" if mask_passwords else esc(source_data.get("password") or "")

                if ext == "oracle_scanner":
                    stmts.append("INSTALL oracle_scanner FROM community; LOAD oracle_scanner;")
                    if conn_mode == "tns" and tns_alias:
                        secret_lines = [
                            "    TYPE oracle,",
                            f"    TNS_ALIAS '{esc(tns_alias)}',",
                        ]
                        if tns_dir:
                            secret_lines.append(f"    CONFIG_DIR '{esc(tns_dir)}',")
                        secret_lines.extend([
                            f"    USER '{user}',",
                            f"    PASSWORD '{pwd}'",
                        ])
                        stmts.append(
                            f"CREATE OR REPLACE SECRET {secret_name} (\n" + "\n".join(secret_lines) + "\n);"
                        )
                    else:
                        if dsn and (not raw_host or not raw_port or not raw_service):
                            parsed = parse_oracle_dsn(dsn)
                            raw_host = raw_host or parsed.get("host") or ""
                            raw_port = raw_port or parsed.get("port")
                            raw_service = raw_service or parsed.get("database") or ""
                            if parsed.get("db_type"):
                                db_type = parsed["db_type"]
                        if str(raw_host).strip().lower() == "localhost":
                            raw_host = "127.0.0.1"
                        host = esc(raw_host or "127.0.0.1")
                        port = int(raw_port or 1521)
                        service = esc(raw_service or "XE")
                        target_key = "SID" if db_type == "sid" else "SERVICE_NAME"
                        stmts.append(
                            f"CREATE OR REPLACE SECRET {secret_name} (\n"
                            f"    TYPE oracle,\n"
                            f"    HOST '{host}',\n"
                            f"    PORT {port},\n"
                            f"    {target_key} '{service}',\n"
                            f"    USER '{user}',\n"
                            f"    PASSWORD '{pwd}'\n"
                            f");"
                        )
                    stmts.append(f"ATTACH '{secret_name}' AS \"{alias}\" (TYPE oracle_scanner);")
                else:
                    stmts.append("INSTALL oracle FROM community; LOAD oracle;")
                    parsed_tns = DuckDBManager._parse_tns_entry(tns_dir, tns_alias) if conn_mode == "tns" else ("", None, "", "")
                    if conn_mode == "tns" and not (parsed_tns[0] and parsed_tns[2]) and tns_alias:
                        stmts.append(
                            f"CREATE OR REPLACE SECRET {secret_name} (\n"
                            f"    TYPE oracle,\n"
                            f"    DATABASE '{esc(tns_alias)}',\n"
                            f"    USER '{user}',\n"
                            f"    PASSWORD '{pwd}'\n"
                            f");"
                        )
                    else:
                        if conn_mode == "tns":
                            raw_host, raw_port, raw_service, _ = parsed_tns
                        elif dsn and (not raw_host or not raw_port or not raw_service):
                            parsed = parse_oracle_dsn(dsn)
                            raw_host = raw_host or parsed.get("host") or ""
                            raw_port = raw_port or parsed.get("port")
                            raw_service = raw_service or parsed.get("database") or ""
                        if str(raw_host).strip().lower() == "localhost":
                            raw_host = "127.0.0.1"
                        host = esc(raw_host or "127.0.0.1")
                        port = int(raw_port or 1521)
                        service = esc(raw_service or "XE")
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
    def _discover_csv_files(source_data: dict[str, Any]) -> list[tuple[str, str]]:
        """Discover (table_name, file_path) pairs for a CSV UDS source."""
        f_path = source_data.get("file_path") or source_data.get("db_path") or ""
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
        return csv_files

    @staticmethod
    def resolve_flat_file_override(opts: dict[str, Any], orig_name: str) -> tuple[str, str]:
        """Return (effective_table_name, select_projection) from table_overrides options."""
        overrides = (opts or {}).get("table_overrides") or {}
        ov = overrides.get(orig_name) or {}
        eff_name = str(ov.get("table_name") or orig_name).strip() or orig_name
        cols = ov.get("columns") or []
        if not cols:
            return eff_name, "*"
        exprs: list[str] = []
        for col in cols:
            if not isinstance(col, dict):
                continue
            orig_c = str(col.get("source") or col.get("orig_name") or col.get("name") or "").strip()
            new_c = str(col.get("name") or orig_c).strip() or orig_c
            ctype = str(col.get("type") or "AUTO").strip().upper()
            if not orig_c:
                continue
            q_orig = '"' + orig_c.replace('"', '""') + '"'
            q_new = '"' + new_c.replace('"', '""') + '"'
            if ctype and ctype != "AUTO":
                exprs.append(f"TRY_CAST({q_orig} AS {ctype}) AS {q_new}")
            elif orig_c != new_c:
                exprs.append(f"{q_orig} AS {q_new}")
            else:
                exprs.append(q_orig)
        return eff_name, (", ".join(exprs) if exprs else "*")

    @staticmethod
    def _mount_csv_into_uds(conn: duckdb.DuckDBPyConnection, alias: str, source_data: dict[str, Any]) -> None:
        """Mounts CSV file(s) as views under a dedicated schema inside the UDS workspace."""
        conn.execute(f'CREATE SCHEMA IF NOT EXISTS "{alias}"')
        opts = DuckDBManager._parse_source_options(source_data)
        all_varchar = bool(opts.get("all_varchar", False))
        csv_files = DuckDBManager._discover_csv_files(source_data)

        for orig_name, path_str in csv_files:
            tbl_name, projection = DuckDBManager.resolve_flat_file_override(opts, orig_name)
            escaped = path_str.replace("\\", "/")
            DuckDBManager._create_csv_view(
                conn,
                f'"{alias}"."{tbl_name}"',
                escaped,
                projection=projection,
                all_varchar=all_varchar,
            )

    @staticmethod
    def _mount_excel_into_uds(conn: duckdb.DuckDBPyConnection, alias: str, source_data: dict[str, Any]) -> None:
        """Mounts Excel (.xlsx) workbook sheet(s) as views under a dedicated schema inside UDS."""
        DuckDBManager._execute_attach_stmt(conn, "INSTALL excel; LOAD excel;")
        conn.execute(f'CREATE SCHEMA IF NOT EXISTS "{alias}"')
        f_path = source_data.get("file_path") or source_data.get("db_path") or ""
        opts = DuckDBManager._parse_source_options(source_data)
        sheets = _discover_excel_sheets(f_path)
        for orig_view, resolved_path, sheet_name in sheets:
            view_name, projection = DuckDBManager.resolve_flat_file_override(opts, orig_view)
            esc_path = resolved_path.replace("\\", "/").replace("'", "''")
            esc_sheet = DuckDBManager._escape_sql_literal(sheet_name)
            conn.execute(
                f'CREATE OR REPLACE VIEW "{alias}"."{view_name}" AS '
                f"SELECT {projection} FROM read_xlsx('{esc_path}', sheet='{esc_sheet}', header=true)"
            )

    @staticmethod
    def mount_uds_source(
        conn: duckdb.DuckDBPyConnection,
        ds: dict[str, Any],
        oracle_ext: str | None = None,
        skip_sn_ping: bool = False,
    ) -> dict[str, Any]:
        """Mount a single data source into an existing UDS DuckDB session and return its status dict."""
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
                    from db.engines.oracle_utils import uses_oracle_client

                    ext = oracle_ext or ("oracle" if uses_oracle_client(ds) else "oracle_scanner")
                    if ext == "oracle":
                        DuckDBManager.apply_oracle_client_env(ds)
                    for stmt in DuckDBManager.build_attach_sql(ds, mask_passwords=False, oracle_ext=ext):
                        DuckDBManager._execute_attach_stmt(conn, stmt)
                    mode_label = "Live"
            elif source_type == "SERVICENOW":
                linked_id = ds.get("linked_connection_id") or ds.get("id") or "default"
                sn_path = DuckDBManager.get_servicenow_duckdb_path(linked_id)
                if sync_mode != "cached" and not (skip_sn_ping and os.path.exists(sn_path)):
                    from db.engines.servicenow_metadata import test_servicenow_connection
                    ok, msg = test_servicenow_connection(ds)
                    if not ok:
                        raise ConnectionError(msg)
                selected_tbls = [
                    (t.get("table") or t.get("name") or t.get("table_name") or "").strip().lower()
                    for t in (ds.get("selected_tables") or [])
                    if isinstance(t, dict)
                ]
                selected_tbls = [t for t in selected_tbls if t]

                if selected_tbls:
                    from db.engines.servicenow_dlt import get_synced_tables, sync_servicenow_table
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
                    os.makedirs(os.path.dirname(sn_path), exist_ok=True)
                    tmp_sn = duckdb.connect(sn_path)
                    tmp_sn.close()

                if not os.path.exists(sn_path):
                    raise FileNotFoundError(f"ServiceNow cache not synced yet: {sn_path}")
                esc_path = DuckDBManager._escape_sql_literal(sn_path)
                conn.execute(f'ATTACH \'{esc_path}\' AS "{alias}" (READ_ONLY)')
                mode_label = "Cached" if sync_mode == "cached" else "Live"
            elif source_type == "SALESFORCE":
                linked_id = ds.get("linked_connection_id") or ds.get("id") or "default"
                sf_path = DuckDBManager.get_salesforce_duckdb_path(linked_id)
                from db.engines.salesforce_metadata import (
                    extract_salesforce_params,
                    test_salesforce_connection,
                )
                sf_params = extract_salesforce_params(ds)
                if sync_mode != "cached" and not (skip_sn_ping and os.path.exists(sf_path)):
                    ok, msg = test_salesforce_connection(**sf_params)
                    if not ok:
                        raise ConnectionError(msg)
                selected_tbls = [
                    (t.get("table") or t.get("name") or t.get("table_name") or "").strip()
                    for t in (ds.get("selected_tables") or [])
                    if isinstance(t, dict)
                ]
                selected_tbls = [t for t in selected_tbls if t]

                if selected_tbls:
                    from db.engines.salesforce_dlt import get_synced_tables, sync_salesforce_table
                    synced = (
                        {str(t.get("name", "")).lower() for t in get_synced_tables(sf_path)}
                        if os.path.exists(sf_path)
                        else set()
                    )
                    missing = [t for t in selected_tbls if t.lower() not in synced]
                    if missing:
                        for tbl_name in missing:
                            sync_salesforce_table(
                                duckdb_path=sf_path,
                                table_name=tbl_name,
                                **sf_params,
                            )
                elif not os.path.exists(sf_path):
                    if sync_mode == "cached":
                        raise FileNotFoundError(f"Salesforce cache not synced yet: {sf_path}")
                    os.makedirs(os.path.dirname(sf_path), exist_ok=True)
                    tmp_sf = duckdb.connect(sf_path)
                    tmp_sf.close()

                if not os.path.exists(sf_path):
                    raise FileNotFoundError(f"Salesforce cache not synced yet: {sf_path}")
                esc_path = DuckDBManager._escape_sql_literal(sf_path)
                conn.execute(f'ATTACH \'{esc_path}\' AS "{alias}" (READ_ONLY)')
                mode_label = "Cached" if sync_mode == "cached" else "Live"
            elif source_type == "SQLITE":
                db_path = ds.get("db_path") or ds.get("file_path") or ""
                if not db_path or not os.path.exists(db_path):
                    raise FileNotFoundError(f"SQLite file not found: {db_path}")
                for stmt in DuckDBManager.build_attach_sql(ds, mask_passwords=False):
                    DuckDBManager._execute_attach_stmt(conn, stmt)
                mode_label = "Local File"
            else:
                for stmt in DuckDBManager.build_attach_sql(ds, mask_passwords=False):
                    DuckDBManager._execute_attach_stmt(conn, stmt)
                mode_label = "Live"

            return {
                "ok": True,
                "error": None,
                "mode": mode_label,
                "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
            }
        except Exception as exc:
            return {
                "ok": False,
                "error": str(exc),
                "mode": "Error",
                "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
            }

    @staticmethod
    def create_uds_session(
        conn_data: dict[str, Any],
        data_sources: list[dict[str, Any]] | None = None,
        query: str | None = None,
    ) -> tuple[duckdb.DuckDBPyConnection, dict[str, dict[str, Any]]]:
        """Opens a UDS workspace session and mounts all configured sources with per-source error isolation."""
        conn_id = conn_data.get("id")
        if data_sources is None:
            if conn_id:
                from db.metadata.retrieval import get_data_sources_by_connection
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

        session_oracle_ext = DuckDBManager.resolve_uds_oracle_extension(data_sources)
        if session_oracle_ext == "oracle":
            for ds in data_sources:
                stype = (ds.get("source_type") or ds.get("db_type") or "").upper()
                if stype in ("ORACLE", "ORACLE_DB") and (ds.get("sync_mode") or "live").lower() != "cached":
                    DuckDBManager.apply_oracle_client_env(ds)

        statuses: dict[str, dict[str, Any]] = {}
        for ds in data_sources:
            alias = DuckDBManager.sanitize_alias(
                ds.get("alias") or ds.get("short_name") or ds.get("source_name") or ds.get("name") or "source"
            )
            statuses[alias] = DuckDBManager.mount_uds_source(conn, ds, oracle_ext=session_oracle_ext)

        if conn_id and query:
            DuckDBManager._replay_virtual_views(conn, conn_id, query=query)

        return ThreadSafeConnectionProxy(conn), statuses

    @staticmethod
    def _query_table_refs(query: str) -> list[tuple[str, str, str]]:
        """Return normalized (catalog, schema, table) references from *query*."""
        import sqlglot
        from sqlglot import expressions as sg_exp
        from db.inspection.query_context import strip_identifier_quotes

        try:
            parsed = sqlglot.parse(query, read="duckdb")
        except Exception:
            return []
        refs: list[tuple[str, str, str]] = []
        for tree in parsed or []:
            if tree is None:
                continue
            cte_names = {
                strip_identifier_quotes(cte.alias_or_name).lower()
                for cte in tree.find_all(sg_exp.CTE)
                if cte.alias_or_name
            }
            for tbl in tree.find_all(sg_exp.Table):
                cat = strip_identifier_quotes(tbl.catalog or "").strip().lower()
                sch = strip_identifier_quotes(tbl.db or "").strip().lower()
                name = strip_identifier_quotes(tbl.name or "").strip().lower()
                if not name or (not cat and not sch and name in cte_names):
                    continue
                refs.append((cat, sch, name))
        return refs

    @staticmethod
    def _match_view_candidates(
        cat: str,
        sch: str,
        name: str,
        views_by_key: dict[tuple[str, str], dict[str, Any]],
    ) -> list[tuple[str, str]]:
        """Return candidate (schema, view_name) keys matching a table reference."""
        if cat:
            return [(sch or "main", name), (cat, name)]
        if sch:
            return [(sch, name)]
        return [key for key in views_by_key if key[1] == name]

    @staticmethod
    def _find_referenced_unified_views(query: str, virtual_views: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Return stored virtual view definitions referenced by *query*."""
        refs = DuckDBManager._query_table_refs(query)
        if not refs:
            return []
        views_by_key = {
            (
                str(uv.get("schema_name") or "main").strip().lower(),
                str(uv.get("view_name") or "").strip().lower(),
            ): uv
            for uv in virtual_views
            if uv.get("view_name") and uv.get("select_sql")
        }
        matched: dict[tuple[str, str], dict[str, Any]] = {}
        for cat, sch, name in refs:
            for key in DuckDBManager._match_view_candidates(cat, sch, name, views_by_key):
                uv = views_by_key.get(key)
                if uv is not None:
                    matched[key] = uv
        # Include view-on-view dependencies.
        changed = True
        while changed:
            changed = False
            for uv in list(matched.values()):
                dep_refs = DuckDBManager._query_table_refs(uv.get("select_sql") or "")
                for cat, sch, name in dep_refs:
                    for key in DuckDBManager._match_view_candidates(cat, sch, name, views_by_key):
                        dep = views_by_key.get(key)
                        if dep is not None and key not in matched:
                            matched[key] = dep
                            changed = True
        return list(matched.values())

    @staticmethod
    def _replay_virtual_views(
        conn: duckdb.DuckDBPyConnection,
        conn_id: int | str,
        query: str | None = None,
        replayed: dict[tuple[str, str], str] | None = None,
    ) -> None:
        """Recreate only stored virtual Unified Views needed by *query*, with error isolation."""
        if not query:
            return
        try:
            from db.metadata.retrieval import get_unified_views_by_connection
            virtual_views = get_unified_views_by_connection(conn_id)
        except Exception:
            return
        needed = DuckDBManager._find_referenced_unified_views(query, virtual_views)
        if not needed:
            return
        pending = needed
        for _ in range(len(needed) + 1):
            if not pending:
                break
            next_pending: list[dict[str, Any]] = []
            progressed = False
            for uv in pending:
                v_name = uv.get("view_name")
                v_sql = uv.get("select_sql")
                v_schema = uv.get("schema_name") or "main"
                if not v_name or not v_sql:
                    continue
                cache_key = (str(v_schema).lower(), str(v_name).lower())
                if replayed is not None and replayed.get(cache_key) == v_sql:
                    continue
                try:
                    DuckDBManager.create_or_replace_unified_view(
                        uds_conn=conn,
                        view_name=v_name,
                        schema_name=v_schema,
                        select_sql=v_sql,
                        is_cached=False,
                    )
                except Exception:
                    next_pending.append(uv)
                    continue
                if replayed is not None:
                    replayed[cache_key] = v_sql
                progressed = True
            if not next_pending:
                break
            if not progressed:
                unresolved = [
                    f"{uv.get('schema_name') or 'main'}.{uv.get('view_name')}"
                    for uv in next_pending
                    if uv.get("view_name")
                ]
                logger.warning(
                    "Unable to replay virtual Unified View(s) for connection %s: %s",
                    conn_id,
                    ", ".join(unresolved),
                )
                break
            pending = next_pending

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
    def test_uds_oracle_connection(source_data: dict[str, Any]) -> tuple[bool, str]:
        """Test an Oracle UDS source using oracledb (supports Direct Service Name, Direct SID, and TNS)."""
        from db.engines.oracle_utils import test_oracle_connection_isolated
        return test_oracle_connection_isolated(source_data)

    @staticmethod
    def get_uds_data_sources(conn_data: dict[str, Any]) -> list[dict[str, Any]]:
        """Return the list of UDS data source dicts for a connection."""
        if not isinstance(conn_data, dict):
            return []
        if conn_data.get("usf_data_sources") is not None:
            return list(conn_data["usf_data_sources"])
        conn_id = conn_data.get("id")
        if conn_id:
            from db.metadata.retrieval import get_data_sources_by_connection
            return list(get_data_sources_by_connection(conn_id) or [])
        return []

    @staticmethod
    def apply_oracle_client_env(
        source_data: dict[str, Any],
        env: dict[str, str] | None = None,
    ) -> dict[str, str]:
        """Inject TNS_ADMIN and (when enabled) Oracle Client PATH into env."""
        from db.engines.oracle_utils import uses_oracle_client

        target = env if env is not None else os.environ
        tns_admin = str(source_data.get("tns_admin") or source_data.get("config_dir") or "").strip()
        if tns_admin and os.path.isdir(tns_admin):
            target["TNS_ADMIN"] = tns_admin
        if uses_oracle_client(source_data):
            client_dir = str(source_data.get("oracle_client_dir") or "").strip()
            if client_dir and os.path.isdir(client_dir):
                cur_path = target.get("PATH", "")
                if client_dir.lower() not in cur_path.lower():
                    target["PATH"] = client_dir + os.pathsep + cur_path
        return target

    @staticmethod
    def preview_sample_cast(
        sample_val: Any,
        target_type: str,
        source_type: str = "",
    ) -> tuple[bool, str]:
        """Cast sample_val to target_type in DuckDB and return (is_valid, formatted_value)."""
        if sample_val is None or str(sample_val).strip() == "":
            return True, ""
        raw_str = str(sample_val)
        ttype = str(target_type or "").strip().upper()
        stype = str(source_type or "").strip().upper()
        if not ttype or ttype == "AUTO" or (stype and ttype == stype):
            return True, raw_str
        conn = duckdb.connect(database=":memory:")
        try:
            if stype:
                row = conn.execute(
                    f"SELECT TRY_CAST(TRY_CAST(? AS {stype}) AS {ttype})",
                    [raw_str],
                ).fetchone()
            else:
                row = conn.execute(
                    f"SELECT TRY_CAST(? AS {ttype})",
                    [raw_str],
                ).fetchone()
            if row is None or row[0] is None:
                return False, "NULL"
            val = row[0]
            if hasattr(val, "isoformat"):
                return True, val.isoformat(sep=" ") if ttype == "TIMESTAMP" else val.isoformat()
            return True, str(val)
        except Exception:
            return False, "NULL"
        finally:
            conn.close()

    @staticmethod
    def check_sample_cast(sample_val: Any, target_type: str, source_type: str = "") -> bool:
        """Return True if sample_val can be cast to target_type in DuckDB without becoming NULL."""
        return DuckDBManager.preview_sample_cast(sample_val, target_type, source_type)[0]

    @staticmethod
    def compatible_target_types(
        source_type: str,
        sample_val: Any,
        candidates: list[tuple[str, str]],
    ) -> list[tuple[str, str]]:
        """Filter candidate target types to those that are semantically and DuckDB-cast compatible."""
        stype = str(source_type or "").strip().upper()
        raw_str = "" if sample_val is None else str(sample_val).strip()
        is_numeric_src = any(tok in stype for tok in ("INT", "DOUBLE", "FLOAT", "DECIMAL", "NUMERIC", "REAL", "HUGEINT"))
        is_bool_src = "BOOL" in stype
        is_date_src = stype == "DATE" or "TIMESTAMP" in stype

        conn = duckdb.connect(database=":memory:")
        result: list[tuple[str, str]] = []
        try:
            for label, val in candidates:
                ttype = str(val or "").strip().upper()
                if not ttype:
                    continue
                if ttype == stype or ttype == "VARCHAR":
                    result.append((label, val))
                    continue
                if is_numeric_src:
                    if ttype == "BOOLEAN" and raw_str not in ("0", "1", "0.0", "1.0"):
                        continue
                    if ttype in ("DATE", "TIMESTAMP"):
                        continue
                elif is_bool_src:
                    if ttype in ("DOUBLE", "DECIMAL(18,2)", "DATE", "TIMESTAMP"):
                        continue
                elif is_date_src:
                    if ttype not in ("DATE", "TIMESTAMP", "VARCHAR"):
                        continue

                if not raw_str:
                    result.append((label, val))
                    continue
                try:
                    if stype:
                        row = conn.execute(
                            f"SELECT TRY_CAST(TRY_CAST(? AS {stype}) AS {ttype})",
                            [raw_str],
                        ).fetchone()
                    else:
                        row = conn.execute(
                            f"SELECT TRY_CAST(? AS {ttype})",
                            [raw_str],
                        ).fetchone()
                    if row is not None and row[0] is not None:
                        result.append((label, val))
                except Exception:
                    continue
        finally:
            conn.close()
        return result

    @staticmethod
    def inspect_flat_file_tables(source_payload: dict[str, Any]) -> list[dict[str, Any]]:
        """Inspect raw columns and sample values for a CSV or Excel UDS source."""
        stype = (source_payload.get("source_type") or source_payload.get("db_type") or "CSV").upper()
        raw_src = dict(source_payload)
        raw_src["options"] = {k: v for k, v in DuckDBManager._parse_source_options(source_payload).items() if k != "table_overrides"}
        raw_src["options_json"] = json.dumps(raw_src["options"])
        alias = DuckDBManager.sanitize_alias(raw_src.get("alias") or raw_src.get("name") or "src")
        conn = duckdb.connect(database=":memory:")
        tables: list[dict[str, Any]] = []
        try:
            if stype in ("EXCEL", "XLSX"):
                DuckDBManager._mount_excel_into_uds(conn, alias, raw_src)
            else:
                DuckDBManager._mount_csv_into_uds(conn, alias, raw_src)
            views = conn.execute(
                "SELECT view_name FROM duckdb_views() WHERE NOT internal AND schema_name = ? ORDER BY view_name",
                [alias],
            ).fetchall()
            for (vname,) in views:
                qual = f'"{alias}"."{vname}"'
                desc_rows = conn.execute(f"DESCRIBE {qual}").fetchall()
                sample_row = conn.execute(f"SELECT * FROM {qual} LIMIT 1").fetchone()
                cols = []
                for idx, r in enumerate(desc_rows):
                    s_val = ""
                    if sample_row and idx < len(sample_row) and sample_row[idx] is not None:
                        s_val = str(sample_row[idx])
                    cols.append({
                        "source": str(r[0]),
                        "type": str(r[1] or "VARCHAR"),
                        "sample": s_val,
                    })
                tables.append({"key": str(vname), "label": str(vname), "columns": cols})
        finally:
            conn.close()
        return tables

    @staticmethod
    def list_uds_oracle_objects(
        source_data: dict[str, Any],
        hide_sys: bool = True,
    ) -> dict[str, list[dict[str, str]]]:
        """List {schema: [{"name": ..., "type": "TABLE"|"VIEW"}]} for an Oracle UDS source via oracledb."""
        from db.db_connections import get_pooled_oracle_connection

        ora_conn = get_pooled_oracle_connection(source_data, use_pool=False)
        if not ora_conn:
            raise ConnectionError("Could not connect to Oracle source.")
        schemas_map: dict[str, list[dict[str, str]]] = {}
        try:
            cur = ora_conn.cursor()
            if hide_sys:
                try:
                    cur.execute(
                        "SELECT owner, object_name, object_type FROM ("
                        "  SELECT t.owner, t.table_name AS object_name, 'TABLE' AS object_type "
                        "  FROM all_tables t JOIN all_users u ON u.username = t.owner "
                        "  WHERE t.owner = USER OR u.oracle_maintained = 'N' "
                        "  UNION ALL "
                        "  SELECT v.owner, v.view_name AS object_name, 'VIEW' AS object_type "
                        "  FROM all_views v JOIN all_users u ON u.username = v.owner "
                        "  WHERE v.owner = USER OR u.oracle_maintained = 'N'"
                        ") ORDER BY owner, object_name"
                    )
                except Exception:
                    cur.execute(
                        "SELECT owner, table_name AS object_name, 'TABLE' AS object_type "
                        "FROM all_tables WHERE owner = USER "
                        "UNION ALL "
                        "SELECT owner, view_name AS object_name, 'VIEW' AS object_type "
                        "FROM all_views WHERE owner = USER "
                        "ORDER BY 1, 2"
                    )
            else:
                cur.execute(
                    "SELECT owner, table_name, 'TABLE' FROM all_tables "
                    "UNION ALL "
                    "SELECT owner, view_name, 'VIEW' FROM all_views "
                    "ORDER BY 1, 2"
                )
            for owner, obj_name, obj_type in cur.fetchall():
                if owner and obj_name:
                    schemas_map.setdefault(str(owner), []).append({
                        "name": str(obj_name),
                        "type": str(obj_type or "TABLE"),
                    })
        finally:
            try:
                ora_conn.close()
            except Exception:
                pass
        return schemas_map

    @staticmethod
    def list_uds_oracle_tables(
        source_data: dict[str, Any],
        hide_sys: bool = True,
    ) -> dict[str, list[str]]:
        """List {schema: [table_name, ...]} for the UDS table picker."""
        objs = DuckDBManager.list_uds_oracle_objects(source_data, hide_sys=hide_sys)
        return {
            sch: [item["name"] for item in tbls]
            for sch, tbls in objs.items()
        }

    @staticmethod
    def describe_uds_oracle_table(
        source_data: dict[str, Any],
        schema_name: str,
        table_name: str,
    ) -> list[tuple[str, str, bool, bool]]:
        """Return [(col_name, oracle_type, is_pk, is_not_null)] from Oracle data dictionary."""
        from db.db_connections import get_pooled_oracle_connection

        ora_conn = get_pooled_oracle_connection(source_data, use_pool=False)
        if not ora_conn:
            return []
        owner = (schema_name or "").strip().upper() or None
        tname = table_name.strip().upper()
        try:
            cur = ora_conn.cursor()
            if owner:
                cur.execute(
                    "SELECT column_name, data_type, nullable, data_length, data_precision, data_scale "
                    "FROM all_tab_columns WHERE owner = :owner AND table_name = :tname ORDER BY column_id",
                    {"owner": owner, "tname": tname},
                )
            else:
                cur.execute(
                    "SELECT column_name, data_type, nullable, data_length, data_precision, data_scale "
                    "FROM user_tab_columns WHERE table_name = :tname ORDER BY column_id",
                    {"tname": tname},
                )
            col_rows = cur.fetchall()
            if not col_rows:
                return []
            pk_sql = (
                "SELECT cols.column_name FROM all_constraints cons "
                "JOIN all_cons_columns cols ON cons.constraint_name = cols.constraint_name "
                "AND cons.owner = cols.owner "
                "WHERE cons.constraint_type = 'P' AND cons.owner = :owner AND cons.table_name = :tname"
                if owner
                else "SELECT cols.column_name FROM user_constraints cons "
                "JOIN user_cons_columns cols ON cons.constraint_name = cols.constraint_name "
                "WHERE cons.constraint_type = 'P' AND cons.table_name = :tname"
            )
            cur.execute(pk_sql, {"owner": owner, "tname": tname} if owner else {"tname": tname})
            pk_set = {str(r[0]) for r in cur.fetchall() if r and r[0]}
            return [
                (
                    str(col_name),
                    _format_oracle_column_type(data_type, data_length, precision, scale),
                    str(col_name) in pk_set,
                    str(nullable or "").upper() == "N",
                )
                for col_name, data_type, nullable, data_length, precision, scale in col_rows
            ]
        finally:
            try:
                ora_conn.close()
            except Exception:
                pass

    @staticmethod
    def describe_uds_table(
        conn: duckdb.DuckDBPyConnection,
        ds_data: dict[str, Any] | None,
        schema_name: str,
        table_name: str,
        qual: str,
    ) -> list[tuple[str, str, bool, bool]]:
        """Return [(col_name, col_type, is_pk, is_not_null)] for a UDS table or view."""
        try:
            rows = conn.execute(f"DESCRIBE {qual}").fetchall()
            if rows:
                return [
                    (
                        str(r[0]),
                        str(r[1] or ""),
                        str(r[3] or "").upper() == "PRI",
                        str(r[2] or "").upper() == "NO",
                    )
                    for r in rows
                    if r and r[0]
                ]
        except Exception:
            pass

        cur = conn.execute(f"SELECT * FROM {qual} LIMIT 0")
        return [
            (str(d[0]), str(d[1] or ""), False, False)
            for d in (cur.description or [])
            if d and d[0]
        ]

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

    @staticmethod
    def list_uds_catalog_columns(
        uds_conn: duckdb.DuckDBPyConnection,
        alias: str,
        schema_name: str,
        table_name: str,
    ) -> list[dict[str, str]]:
        """Return column name and DuckDB type metadata for a mounted UDS table/view."""
        from db.engines.unified_view_builder import quote_ident

        parts = [quote_ident(alias)]
        if schema_name:
            parts.append(quote_ident(schema_name))
        parts.append(quote_ident(table_name))
        target = ".".join(parts)
        rows = uds_conn.execute(f"DESCRIBE {target}").fetchall()
        return [
            {"name": str(row[0]), "type": str(row[1])}
            for row in rows
            if row and row[0] is not None
        ]

    @staticmethod
    def ensure_uds_views_schema(uds_conn: duckdb.DuckDBPyConnection, schema_name: str = "main") -> None:
        """Create the target schema in the UDP DuckDB workspace if it does not exist."""
        from db.engines.unified_view_builder import quote_ident

        target_schema = (schema_name or "main").strip()
        if target_schema.lower() != "main":
            uds_conn.execute(f"CREATE SCHEMA IF NOT EXISTS {quote_ident(target_schema)}")

    @staticmethod
    def validate_unified_view_sql(
        uds_conn: duckdb.DuckDBPyConnection,
        select_sql: str,
    ) -> list[dict[str, str]]:
        """Validate a cross-source SELECT statement and return inferred output columns."""
        cleaned = (select_sql or "").strip().rstrip(";")
        if not cleaned:
            raise ValueError("SQL definition is empty.")
        rows = uds_conn.execute(f"DESCRIBE ({cleaned})").fetchall()
        return [
            {"name": str(row[0]), "type": str(row[1])}
            for row in rows
            if row and row[0] is not None
        ]

    @staticmethod
    def create_or_replace_unified_view(
        uds_conn: duckdb.DuckDBPyConnection,
        view_name: str,
        schema_name: str,
        select_sql: str,
        is_cached: bool = False,
    ) -> str:
        """Persist a Virtual View or Cached Table in the UDP DuckDB workspace."""
        from db.engines.unified_view_builder import quote_ident

        cleaned = (select_sql or "").strip().rstrip(";")
        if not cleaned:
            raise ValueError("SQL definition is empty.")
        target_schema = (schema_name or "main").strip()
        DuckDBManager.ensure_uds_views_schema(uds_conn, target_schema)
        kind = "TABLE" if is_cached else "VIEW"
        ddl = f"CREATE OR REPLACE {kind} {quote_ident(target_schema)}.{quote_ident(view_name)} AS\n{cleaned}"
        uds_conn.execute(ddl)
        return ddl

    @staticmethod
    def build_uds_sources_list_sql(
        data_sources: list[dict[str, Any]],
        display_type_map: dict[str, str],
    ) -> str:
        """Build the DuckDB query mapping each mounted UDP alias to its display source type."""
        when_clauses: list[str] = []
        for ds in data_sources:
            alias = DuckDBManager.sanitize_alias(
                ds.get("alias") or ds.get("short_name") or ds.get("source_name") or ds.get("name") or "source"
            )
            raw_type = (ds.get("source_type") or ds.get("db_type") or "").upper()
            display_type = display_type_map.get(raw_type, raw_type.lower() if raw_type else "")
            if alias and display_type:
                esc_alias = DuckDBManager._escape_sql_literal(alias)
                esc_type = DuckDBManager._escape_sql_literal(display_type)
                when_clauses.append(f"WHEN '{esc_alias}' THEN '{esc_type}'")

        fallback_expr = "CASE WHEN type = 'oracle_scanner' THEN 'oracle' ELSE type END"
        type_expr = (
            f"CASE database_name {' '.join(when_clauses)} ELSE {fallback_expr} END"
            if when_clauses
            else fallback_expr
        )
        return (
            f"SELECT database_name AS source, {type_expr} AS type "
            "FROM duckdb_databases() "
            "WHERE NOT internal AND database_name != 'memory' ORDER BY database_name;"
        )

    @staticmethod
    def build_uds_cli_init_sql(data_sources: list[dict[str, Any]]) -> str:
        """Build startup SQL script for attaching UDP sources in the embedded USQL CLI."""
        oracle_ext = DuckDBManager.resolve_uds_oracle_extension(data_sources)
        lines: list[str] = []
        for ds in data_sources:
            alias = DuckDBManager.sanitize_alias(
                ds.get("alias") or ds.get("short_name") or ds.get("source_name") or ds.get("name") or "source"
            )
            source_type = (ds.get("source_type") or ds.get("db_type") or "POSTGRES").upper()
            sync_mode = (ds.get("sync_mode") or "live").lower()

            if source_type in ("CSV", "FILE", "FLAT_FILE"):
                lines.append(f'ATTACH \':memory:\' AS "{alias}";')
                opts = DuckDBManager._parse_source_options(ds)
                all_varchar = bool(opts.get("all_varchar", False))
                try:
                    csv_files = DuckDBManager._discover_csv_files(ds)
                except FileNotFoundError:
                    csv_files = []
                for orig_name, path_str in csv_files:
                    tbl_name, projection = DuckDBManager.resolve_flat_file_override(opts, orig_name)
                    escaped = path_str.replace("\\", "/").replace("'", "''")
                    reader_opts = "all_varchar=true" if all_varchar else "all_varchar=false, sample_size=2048"
                    lines.append(
                        f'CREATE OR REPLACE VIEW "{alias}"."main"."{tbl_name}" AS '
                        f"SELECT {projection} FROM read_csv_auto('{escaped}', {reader_opts});"
                    )
            elif source_type in ("EXCEL", "XLSX"):
                f_path = ds.get("file_path") or ds.get("db_path") or ""
                if f_path and os.path.exists(f_path):
                    opts = DuckDBManager._parse_source_options(ds)
                    lines.append("INSTALL excel; LOAD excel;")
                    lines.append(f'ATTACH \':memory:\' AS "{alias}";')
                    for orig_view, resolved_path, sheet_name in _discover_excel_sheets(f_path):
                        view_name, projection = DuckDBManager.resolve_flat_file_override(opts, orig_view)
                        esc_path = resolved_path.replace("\\", "/").replace("'", "''")
                        esc_sheet = DuckDBManager._escape_sql_literal(sheet_name)
                        lines.append(
                            f'CREATE OR REPLACE VIEW "{alias}"."main"."{view_name}" AS '
                            f"SELECT {projection} FROM read_xlsx('{esc_path}', sheet='{esc_sheet}', header=true);"
                        )
            elif source_type in ("ORACLE", "ORACLE_DB") and sync_mode == "cached":
                lines.append(f'CREATE SCHEMA IF NOT EXISTS "{alias}";')
            elif source_type in ("SERVICENOW", "SALESFORCE"):
                continue
            elif source_type == "SQLITE":
                db_path = ds.get("db_path") or ds.get("file_path") or ""
                if db_path and os.path.exists(db_path):
                    lines.extend(DuckDBManager.build_attach_sql(ds, mask_passwords=False))
            else:
                lines.extend(DuckDBManager.build_attach_sql(ds, mask_passwords=False, oracle_ext=oracle_ext))

        return "\n".join([".bail off", ".mode trash", *lines, ".mode box", ".timer on"])
