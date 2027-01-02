"""Database catalog helpers for backup/restore object selection."""

from __future__ import annotations

from typing import Any

import db


def fetch_pg_backup_objects(conn_data: dict[str, Any]) -> dict[str, list[str]]:
    """Return {schema_name: [table_or_view_names]} for a PostgreSQL database."""
    conn = None
    try:
        conn = db.get_pooled_postgres_connection(conn_data)
        if not conn:
            raise ConnectionError("Failed to connect to the database to fetch objects.")

        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT n.nspname, obj.obj_name
            FROM pg_namespace n
            LEFT JOIN (
                SELECT schemaname, tablename AS obj_name FROM pg_tables
                UNION
                SELECT schemaname, viewname AS obj_name FROM pg_views
            ) obj ON obj.schemaname = n.nspname
            WHERE n.nspname NOT LIKE 'pg_%'
              AND n.nspname != 'information_schema'
            ORDER BY n.nspname, obj.obj_name
            """
        )

        result: dict[str, list[str]] = {}
        for schema_name, object_name in cursor.fetchall():
            tables = result.setdefault(schema_name, [])
            if object_name is not None:
                tables.append(object_name)
        cursor.close()
        return result
    finally:
        if conn is not None:
            try:
                db.return_pooled_postgres_connection(conn_data, conn=conn)
            except Exception:
                pass
