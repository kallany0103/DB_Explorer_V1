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
            "SELECT nspname FROM pg_namespace "
            "WHERE nspname NOT LIKE 'pg_%' AND nspname != 'information_schema' "
            "ORDER BY nspname"
        )
        schemas = [row[0] for row in cursor.fetchall()]

        result: dict[str, list[str]] = {}
        for schema in schemas:
            cursor.execute(
                """
                SELECT tablename FROM pg_tables WHERE schemaname = %s
                UNION
                SELECT viewname FROM pg_views WHERE schemaname = %s
                ORDER BY 1
                """,
                (schema, schema),
            )
            result[schema] = [row[0] for row in cursor.fetchall()]
        cursor.close()
        return result
    finally:
        if conn is not None:
            try:
                db.return_pooled_postgres_connection(conn_data, conn=conn)
            except Exception:
                pass
