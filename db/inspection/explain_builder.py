"""Dialect-aware EXPLAIN SQL validation and builder helpers."""

from __future__ import annotations

from db.connectors import is_oracle as is_oracle_code, normalize_connector_code, supports_explain

_EXPLAINABLE_PREFIXES = ("SELECT", "WITH", "INSERT", "UPDATE", "DELETE")


def validate_explain_connection(conn_data, analyze: bool = False) -> str | None:
    """Return an error message if *conn_data* does not support EXPLAIN, else None."""
    if not conn_data:
        return "No active database connection found."
    code = normalize_connector_code(conn_data.get("code"))
    if not code:
        if "host" in conn_data:
            code = "POSTGRES"
        elif "db_path" in conn_data:
            code = "SQLITE"
    if supports_explain(code):
        return None
    if analyze:
        return f"Explain Analyze is supported for PostgreSQL and Oracle connections (current: {code or 'unknown'})."
    return f"Explain is supported for PostgreSQL and Oracle connections (current: {code or 'unknown'})."


def build_explain_sql(selected_query: str, analyze: bool = False, conn_data=None):
    """Wrap *selected_query* in dialect-appropriate EXPLAIN syntax."""
    code = (conn_data or {}).get("code") if isinstance(conn_data, dict) else ""
    is_oracle = is_oracle_code(code)

    query_clean = (selected_query or "").strip().rstrip(";")
    query_upper = query_clean.upper()

    if is_oracle:
        if query_upper.startswith("EXPLAIN PLAN") or query_upper.startswith("EXPLAIN ANALYZE"):
            return query_clean, None
        if not query_upper.startswith(_EXPLAINABLE_PREFIXES):
            return None, "Please select a valid SQL query to explain."
        if analyze:
            return f"EXPLAIN ANALYZE {query_clean}", None
        return f"EXPLAIN PLAN FOR {query_clean}", None

    # PostgreSQL (default)
    if query_upper.startswith("EXPLAIN"):
        return selected_query, None

    if analyze:
        if query_upper.startswith(("SELECT", "WITH")):
            return f"EXPLAIN (ANALYZE, COSTS, VERBOSE, BUFFERS, FORMAT JSON) {query_clean}", None
        return None, "Please select a SELECT query to explain."

    if query_upper.startswith(_EXPLAINABLE_PREFIXES):
        return f"EXPLAIN (FORMAT JSON, COSTS, VERBOSE) {query_clean}", None
    return None, "Please select a valid query to explain."
