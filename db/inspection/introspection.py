"""Shared DB introspection and grid-row DML helpers (keeps raw SQL in db/)."""

from __future__ import annotations

import os
import sqlite3
from typing import Any

import db
from db.connectors import is_oracle, is_postgres, normalize_connector_code
from db.engines.duckdb_manager import DuckDBManager, _discover_excel_sheets


def _quote_sqlite_ident(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def get_cross_source_tables(
    host_conn_data: dict[str, Any],
    ds_data: dict[str, Any] | None,
) -> list[dict[str, str]]:
    """Fetch [{table_name, schema_name}] for a UDP/cross-source data source."""
    if not ds_data:
        return []

    source_type = normalize_connector_code(ds_data.get("source_type") or "POSTGRES")
    server_name = ds_data.get("server_name")
    schema_name = ds_data.get("schema_name") or f"{ds_data.get('short_name')}_schema"
    db_path = ds_data.get("db_path") or ds_data.get("file_path")

    if source_type == "SQLITE" and db_path and os.path.exists(db_path):
        try:
            with sqlite3.connect(db_path) as s_conn:
                s_cur = s_conn.cursor()
                s_cur.execute(
                    "SELECT name FROM sqlite_master "
                    "WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%' "
                    "ORDER BY name;"
                )
                return [{"table_name": r[0], "schema_name": "main"} for r in s_cur.fetchall()]
        except Exception:
            pass

    try:
        conn = db.create_postgres_connection(
            host_conn_data,
            application_name="Universal SQL Client (Cross Source Helper)",
            bypass_cooldown=True,
        )
        if conn:
            try:
                cur = conn.cursor()
                if server_name:
                    cur.execute(
                        """
                        SELECT c.relname, n.nspname
                        FROM pg_foreign_table ft
                        JOIN pg_class c ON c.oid = ft.ftrelid
                        JOIN pg_namespace n ON n.oid = c.relnamespace
                        JOIN pg_foreign_server s ON s.oid = ft.ftserver
                        WHERE s.srvname = %s
                        ORDER BY c.relname;
                        """,
                        (server_name,),
                    )
                else:
                    cur.execute(
                        """
                        SELECT c.relname, n.nspname
                        FROM pg_class c
                        JOIN pg_namespace n ON n.oid = c.relnamespace
                        WHERE n.nspname = %s AND c.relkind IN ('r', 'v', 'f')
                        ORDER BY c.relname;
                        """,
                        (schema_name,),
                    )
                rows = cur.fetchall()
                if rows:
                    return [{"table_name": r[0], "schema_name": r[1]} for r in rows]
            finally:
                conn.close()
    except Exception:
        pass

    return []


def get_cross_source_columns(
    host_conn_data: dict[str, Any],
    ds_data: dict[str, Any] | None,
    schema_name: str,
    table_name: str,
) -> list[str]:
    """Fetch ordered column names for a cross-source table."""
    if not table_name:
        return []

    source_type = normalize_connector_code((ds_data or {}).get("source_type") or "POSTGRES")
    db_path = (ds_data or {}).get("db_path") or (ds_data or {}).get("file_path")

    if source_type == "SQLITE" and db_path and os.path.exists(db_path):
        try:
            with sqlite3.connect(db_path) as s_conn:
                s_cur = s_conn.cursor()
                s_cur.execute(f"PRAGMA table_info({_quote_sqlite_ident(table_name)});")
                return [r[1] for r in s_cur.fetchall()]
        except Exception:
            pass

    try:
        conn = db.create_postgres_connection(
            host_conn_data,
            application_name="Universal SQL Client (Column Introspector)",
            bypass_cooldown=True,
        )
        if conn:
            try:
                cur = conn.cursor()
                cur.execute(
                    """
                    SELECT column_name
                    FROM information_schema.columns
                    WHERE table_name = %s AND table_schema = %s
                    ORDER BY ordinal_position;
                    """,
                    (table_name, schema_name),
                )
                cols = [r[0] for r in cur.fetchall()]
                if cols:
                    return cols
            finally:
                conn.close()
    except Exception:
        pass

    return ["id"]


def placeholder_for(db_code: str, index: int = 1) -> str | None:
    """Return the DB-API parameter placeholder for *db_code*."""
    code = normalize_connector_code(db_code)
    if is_postgres(code):
        return "%s"
    if code in ("SQLITE", "SERVICENOW"):
        return "?"
    if is_oracle(code):
        return f":{index}"
    return None


def build_delete_sql(db_code: str, qualified_table_name: str, pk_col: str) -> str | None:
    """Build a parameterized single-row DELETE statement for *db_code*."""
    ph = placeholder_for(db_code, 1)
    if ph is None:
        return None
    pk_expr = pk_col if normalize_connector_code(db_code) == "SERVICENOW" else f'"{pk_col}"'
    return f"DELETE FROM {qualified_table_name} WHERE {pk_expr} = {ph}"


def build_insert_sql(db_code: str, qualified_table_name: str, column_names: list[str]) -> str:
    """Build a parameterized single-row INSERT statement for *db_code*."""
    cols_str = ", ".join(f'"{c}"' for c in column_names)
    placeholders = ", ".join(placeholder_for(db_code, i + 1) or "?" for i in range(len(column_names)))
    return f"INSERT INTO {qualified_table_name} ({cols_str}) VALUES ({placeholders})"


def build_update_sql(db_code: str, qualified_table_name: str, col_name: str, pk_col: str) -> str | None:
    """Build a parameterized single-cell UPDATE statement for *db_code*."""
    ph1 = placeholder_for(db_code, 1)
    ph2 = placeholder_for(db_code, 2)
    if ph1 is None or ph2 is None:
        return None
    is_sn = normalize_connector_code(db_code) == "SERVICENOW"
    col_expr = col_name if is_sn else f'"{col_name}"'
    pk_expr = pk_col if is_sn else f'"{pk_col}"'
    return f"UPDATE {qualified_table_name} SET {col_expr} = {ph1} WHERE {pk_expr} = {ph2}"


def fetch_source_schema_objects(source_payload: dict[str, Any]) -> dict[str, list[dict[str, str]]]:
    """Fetch {schema_name: [{"name": str, "type": "TABLE"|"VIEW"}]} in a single query per engine."""
    stype = normalize_connector_code(source_payload.get("source_type") or source_payload.get("db_type") or "POSTGRES")
    result: dict[str, list[dict[str, str]]] = {}

    if is_postgres(stype):
        conn = db.get_pooled_postgres_connection(source_payload, use_pool=False)
        if not conn:
            raise ConnectionError("Could not connect to PostgreSQL source.")
        try:
            hide_sys = bool((source_payload.get("options") or {}).get("hide_system_schemas", True))
            cur = conn.cursor()
            if hide_sys:
                cur.execute("""
                    SELECT table_schema, table_name, table_type
                    FROM information_schema.tables
                    WHERE table_schema NOT IN ('pg_catalog', 'information_schema')
                      AND table_type IN ('BASE TABLE', 'VIEW')
                    ORDER BY table_schema, table_name
                """)
            else:
                cur.execute("""
                    SELECT table_schema, table_name, table_type
                    FROM information_schema.tables
                    WHERE table_type IN ('BASE TABLE', 'VIEW')
                    ORDER BY table_schema, table_name
                """)
            for sch, tbl, ttype in cur.fetchall():
                obj_type = "VIEW" if str(ttype or "").upper() == "VIEW" else "TABLE"
                result.setdefault(sch, []).append({"name": str(tbl), "type": obj_type})
        finally:
            try:
                conn.close()
            except Exception:
                pass
    elif is_oracle(stype):
        hide_sys = bool((source_payload.get("options") or {}).get("hide_system_schemas", True))
        return DuckDBManager.list_uds_oracle_objects(source_payload, hide_sys=hide_sys)
    elif stype == "SQLITE":
        path = source_payload.get("db_path") or source_payload.get("file_path") or ""
        tbls = db.get_sqlite_schema(path) or {}
        if isinstance(tbls, dict) and tbls:
            result["main"] = [{"name": name, "type": "TABLE"} for name in sorted(tbls.keys())]
    elif stype == "CSV":
        tbls = db.get_csv_schema(source_payload) or {}
        if isinstance(tbls, dict) and tbls:
            result["main"] = [{"name": name, "type": "TABLE"} for name in sorted(tbls.keys())]
    elif stype == "EXCEL":
        path = source_payload.get("db_path") or source_payload.get("file_path") or ""
        sheets = _discover_excel_sheets(path)
        if sheets:
            result["main"] = [{"name": v, "type": "TABLE"} for v in sorted(v for v, _, _ in sheets)]
    elif stype == "SERVICENOW":
        sn_tables: list[str] = []
        if source_payload.get("instance_url"):
            from db.engines.servicenow_metadata import fetch_servicenow_tables
            raw_tables = fetch_servicenow_tables(source_payload)
            sn_tables = [t[0] for t in raw_tables if t and t[0]]
        else:
            sn_id = source_payload.get("linked_connection_id") or source_payload.get("id")
            if sn_id:
                sn_path = DuckDBManager.get_servicenow_duckdb_path(sn_id)
                if os.path.exists(sn_path):
                    sn_conn = DuckDBManager.create_servicenow_session(sn_id, use_display_values=True)
                    try:
                        rows = sn_conn.execute(
                            "SELECT table_name FROM information_schema.tables "
                            "WHERE table_schema = 'main' AND table_name NOT LIKE '_dlt_%' "
                            "ORDER BY table_name"
                        ).fetchall()
                        sn_tables = [r[0] for r in rows]
                    finally:
                        try:
                            sn_conn.close()
                        except Exception:
                            pass

        if sn_tables:
            result["main"] = [
                {"name": name, "type": "TABLE"}
                for name in sorted(set(sn_tables), key=str.lower)
            ]
    elif stype == "SALESFORCE":
        sf_tables: list[str] = []
        from db.engines.salesforce_metadata import extract_salesforce_params, fetch_salesforce_tables

        sf_params = extract_salesforce_params(source_payload)
        if sf_params.get("instance_url") or sf_params.get("username") or sf_params.get("client_id"):
            raw_tables = fetch_salesforce_tables(**sf_params)
            sf_tables = [t["name"] for t in raw_tables if isinstance(t, dict) and t.get("name")]
        else:
            sf_id = source_payload.get("linked_connection_id") or source_payload.get("id")
            if sf_id:
                sf_path = DuckDBManager.get_salesforce_duckdb_path(sf_id)
                if os.path.exists(sf_path):
                    sf_conn = DuckDBManager.create_salesforce_session(sf_id)
                    try:
                        rows = sf_conn.execute(
                            "SELECT table_name FROM information_schema.tables "
                            "WHERE table_schema = 'main' AND table_name NOT LIKE '_dlt_%' "
                            "ORDER BY table_name"
                        ).fetchall()
                        sf_tables = [r[0] for r in rows]
                    finally:
                        try:
                            sf_conn.close()
                        except Exception:
                            pass

        if sf_tables:
            result["main"] = [
                {"name": name, "type": "TABLE"}
                for name in sorted(set(sf_tables), key=str.lower)
            ]

    return result


def fetch_source_schema_tree(source_payload: dict[str, Any]) -> dict[str, list[str]]:
    """Fetch {schema_name: [table_names]} in a single query per engine."""
    objects = fetch_source_schema_objects(source_payload)
    return {sch: [obj["name"] for obj in objs] for sch, objs in objects.items()}


def get_sqlite_table_ddl(db_path: str, table_name: str) -> str | None:
    """Return CREATE TABLE DDL for a SQLite table, or None if not found."""
    with sqlite3.connect(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
            (table_name,),
        )
        row = cursor.fetchone()
        return f"{row[0]};" if row and row[0] else None


def get_postgres_sequence_ddl(conn_data: dict[str, Any], schema_name: str, seq_name: str) -> str | None:
    """Return a CREATE SEQUENCE statement for a PostgreSQL sequence."""
    conn = None
    cursor = None
    try:
        conn = db.get_pooled_postgres_connection(
            conn_data,
            application_name=f"Universal SQL Client (Scripting) - {conn_data.get('database', 'postgres')}",
            use_pool=True,
        )
        if not conn:
            raise ConnectionError("Failed to establish database connection")
        cursor = conn.cursor()
        cursor.execute(
            "SELECT 'CREATE SEQUENCE ' || quote_ident(n.nspname) || '.' || quote_ident(c.relname) || ';' "
            "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE c.relname = %s AND n.nspname = %s;",
            (seq_name, schema_name),
        )
        row = cursor.fetchone()
        return row[0] if row else None
    finally:
        if cursor is not None:
            try:
                cursor.close()
            except Exception:
                pass
        if conn is not None:
            db.return_pooled_postgres_connection(conn_data, conn=conn)


def get_postgres_function_ddl(conn_data: dict[str, Any], schema_name: str | None, func_name: str) -> str | None:
    """Return CREATE OR REPLACE FUNCTION DDL for a PostgreSQL function."""
    conn = None
    cursor = None
    try:
        conn = db.get_pooled_postgres_connection(
            conn_data,
            application_name=f"Universal SQL Client (Scripting) - {conn_data.get('database', 'postgres')}",
            use_pool=True,
        )
        if not conn:
            raise ConnectionError("Failed to establish database connection")
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT pg_get_functiondef(p.oid)
            FROM pg_proc p
            JOIN pg_namespace n ON n.oid = p.pronamespace
            WHERE n.nspname = %s
              AND p.proname || '(' || pg_get_function_arguments(p.oid) || ')' = %s;
            """,
            (schema_name, func_name),
        )
        row = cursor.fetchone()
        if not row or not row[0]:
            return None
        sql = row[0]
        if not sql.strip().upper().startswith("CREATE OR REPLACE"):
            sql = sql.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION")
        return f"{sql};"
    finally:
        if cursor is not None:
            try:
                cursor.close()
            except Exception:
                pass
        if conn is not None:
            db.return_pooled_postgres_connection(conn_data, conn=conn)


def format_uds_qualified_name(item_data: dict[str, Any] | None) -> str | None:
    """Return a dot-separated double-quoted UDP table reference, or None."""
    qualified_name = item_data.get("qualified_name") if item_data else None
    if not qualified_name:
        return None
    parts = [
        part.strip().strip('"').replace('"', '""')
        for part in str(qualified_name).split(".")
        if part.strip()
    ]
    if not parts:
        return None
    return ".".join(f'"{part}"' for part in parts)


def build_count_rows_sql(
    db_type: str,
    item_data: dict[str, Any] | None,
    table_name: str,
) -> str:
    """Build a ``SELECT COUNT(*)`` query for the given connector and table item."""
    norm = normalize_connector_code(db_type)
    uds_qual = format_uds_qualified_name(item_data) if norm == "UDP" else None
    if uds_qual:
        return f"SELECT COUNT(*) FROM {uds_qual};"
    if is_postgres(norm) or norm == "UDP":
        schema = (item_data or {}).get("schema_name", "public")
        schema_quoted = '"' + str(schema).replace('"', '""') + '"'
        table_quoted = '"' + str(table_name).replace('"', '""') + '"'
        return f"SELECT COUNT(*) FROM {schema_quoted}.{table_quoted};"
    raw_name = str(table_name)
    if norm == "CSV" and raw_name.lower().endswith(".csv"):
        raw_name = raw_name[:-4]
    escaped_tbl = raw_name.replace('"', '""')
    return f'SELECT COUNT(*) FROM "{escaped_tbl}";'
