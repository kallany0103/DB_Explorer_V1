"""Shared DB introspection and grid-row DML helpers (keeps raw SQL in db/)."""

from __future__ import annotations

import os
import sqlite3
from typing import Any

import db
from db.connectors import is_oracle, is_postgres, normalize_connector_code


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
