"""SQL query builder helpers for table browsing, exports, and worksheet templates."""

from __future__ import annotations

from typing import Any

from db.connectors import is_oracle, is_postgres, normalize_connector_code
from db.inspection.introspection import format_uds_qualified_name

_SERVICENOW_COMMON_COLS: dict[str, list[str]] = {
    "incident": ["number", "short_description", "state", "priority", "caller_id", "assigned_to", "sys_created_on"],
    "problem": ["number", "short_description", "state", "priority", "assigned_to", "sys_created_on"],
    "change_request": ["number", "short_description", "type", "state", "priority", "assigned_to", "sys_created_on"],
    "task": ["number", "short_description", "state", "priority", "assigned_to", "sys_created_on"],
    "sys_user": ["user_name", "first_name", "last_name", "email", "active", "sys_created_on"],
    "sys_user_group": ["name", "description", "active"],
    "cmdb_ci": ["name", "ip_address", "operational_status", "sys_class_name", "sys_created_on"],
}

_SUPPORTED_ROW_CODES = frozenset({
    "UDP", "POSTGRES", "SQLITE", "CSV", "EXCEL", "SERVICENOW", "SALESFORCE", "ORACLE_DB", "ORACLE_FA",
})


def _quote_ident(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def _strip_csv_ext(name: str) -> str:
    raw = str(name)
    return raw[:-4] if raw.lower().endswith(".csv") else raw


def build_open_table_query(
    db_type: str,
    item_data: dict[str, Any],
    table_name: str,
) -> tuple[str, str]:
    """Return ``(table_label, select_sql)`` for opening a table in a new worksheet."""
    code = normalize_connector_code(db_type)
    if code == "UDP":
        qual = format_uds_qualified_name(item_data)
        if qual:
            return qual, f"SELECT * FROM {qual};"

    schema = item_data.get("schema_name")
    if (is_postgres(code) or code == "UDP") and not schema:
        schema = "public"

    clean_tbl = _strip_csv_ext(table_name) if code == "CSV" else str(table_name)
    if schema:
        schema_quoted = _quote_ident(schema)
        return f"{schema_quoted}.{clean_tbl}", f"SELECT * FROM {schema_quoted}.{_quote_ident(clean_tbl)};"
    return clean_tbl, f"SELECT * FROM {_quote_ident(clean_tbl)};"


def _format_oracle_target(item_data: dict[str, Any], table_name: str) -> str:
    """Return a schema-qualified Oracle table target when schema_name is available."""
    clean_table = str(table_name or "").strip()
    if not clean_table or "." in clean_table:
        return clean_table
    schema = str(item_data.get("schema_name") or "").strip()
    if schema:
        return f"{_quote_ident(schema)}.{_quote_ident(clean_table)}"
    return clean_table


def build_curated_select_template(item_data: dict[str, Any], table_name: str) -> str:
    """Return a curated SELECT template for the given table."""
    code = normalize_connector_code(item_data.get("db_type"))
    if code == "SERVICENOW":
        lower = table_name.lower()
        cols = _SERVICENOW_COMMON_COLS.get(lower)
        if not cols:
            cols = (
                ["sys_id", "number", "short_description", "sys_created_on"]
                if any(k in lower for k in ("task", "incident", "request"))
                else ["*"]
            )
        col_str = ",\n    ".join(cols) if cols != ["*"] else "*"
        return f"SELECT\n    {col_str}\nFROM {table_name}\nLIMIT 1000;\n"
    if code == "UDP":
        target = format_uds_qualified_name(item_data) or table_name
    elif is_oracle(code):
        target = _format_oracle_target(item_data, table_name)
    else:
        target = table_name
    return f"SELECT *\nFROM {target}\nLIMIT 100;\n"


def build_select_all_template(code: str, item_data: dict[str, Any], table_name: str) -> str:
    """Return a SELECT * worksheet template with a connector-appropriate LIMIT."""
    norm = normalize_connector_code(code)
    limit_val = 1000 if norm == "SERVICENOW" else 100
    if norm == "UDP":
        target = format_uds_qualified_name(item_data) or table_name
    elif is_oracle(norm):
        target = _format_oracle_target(item_data, table_name)
    else:
        target = table_name
    return f"SELECT *\nFROM {target}\nLIMIT {limit_val};\n"


def build_table_rows_query(
    code: str,
    item_data: dict[str, Any],
    table_name: str,
    limit: int | None = None,
    order: str | None = None,
) -> tuple[str, str]:
    """Return ``(table_label, select_sql)`` for viewing/editing table rows."""
    norm = normalize_connector_code(code)
    if norm not in _SUPPORTED_ROW_CODES:
        raise ValueError(f"Unsupported db_type: {norm}")

    if norm == "UDP":
        qual = format_uds_qualified_name(item_data)
        if qual:
            table_label, query = qual, f"SELECT * FROM {qual}"
        else:
            schema = item_data.get("schema_name", "public")
            schema_quoted = _quote_ident(schema)
            table_label = f"{schema_quoted}.{table_name}"
            query = f"SELECT * FROM {schema_quoted}.{_quote_ident(table_name)}"
    elif is_postgres(norm):
        schema = item_data.get("schema_name", "public")
        schema_quoted = _quote_ident(schema)
        table_label = f"{schema_quoted}.{table_name}"
        query = f"SELECT * FROM {schema_quoted}.{_quote_ident(table_name)}"
    elif norm == "CSV":
        clean_tbl = _strip_csv_ext(table_name)
        table_label = clean_tbl
        query = f"SELECT * FROM {_quote_ident(clean_tbl)}"
    elif norm == "EXCEL":
        table_label = table_name
        query = f"SELECT * FROM {_quote_ident(table_name)}"
    elif is_oracle(norm):
        target = _format_oracle_target(item_data, table_name)
        table_label = target
        query = f"SELECT * FROM {target}"
    elif norm in ("SQLITE", "SERVICENOW", "SALESFORCE"):
        table_label = table_name
        query = f"SELECT * FROM {table_name}"
    else:
        raise ValueError(f"Unsupported db_type: {norm}")

    if order:
        query += f" ORDER BY 1 {order.upper()}"
    if limit:
        if is_oracle(norm):
            query += f" FETCH FIRST {limit} ROWS ONLY"
        else:
            query += f" LIMIT {limit}"
    return table_label, query


def build_export_select_query(
    code: str,
    item_data: dict[str, Any],
    table_name: str,
) -> tuple[str, str]:
    """Return ``(object_name, select_sql)`` for exporting a full table or view."""
    norm = normalize_connector_code(code)
    if norm == "UDP":
        qual = format_uds_qualified_name(item_data)
        if qual:
            return str(item_data["qualified_name"]), f"SELECT * FROM {qual}"
    if is_postgres(norm):
        schema_name = item_data.get("schema_name", "public")
        schema_quoted = _quote_ident(schema_name)
        return f"{schema_name}.{table_name}", f"SELECT * FROM {schema_quoted}.{_quote_ident(table_name)}"
    if is_oracle(norm):
        target = _format_oracle_target(item_data, table_name)
        return target, f"SELECT * FROM {target}"
    clean_tbl = _strip_csv_ext(table_name) if norm == "CSV" else str(table_name)
    return clean_tbl, f"SELECT * FROM {_quote_ident(clean_tbl)}"


def build_postgres_query_wrapper(alias: str, pg_sql: str) -> str:
    """Wrap a PostgreSQL SELECT in DuckDB's ``postgres_query()`` table function."""
    esc_alias = alias.replace("'", "''")
    esc_pg_sql = pg_sql.replace("'", "''")
    return f"SELECT * FROM postgres_query('{esc_alias}', '{esc_pg_sql}')"


def build_unified_view_preview_sql(select_sql: str, limit: int) -> str:
    """Wrap a unified view SELECT for bounded preview execution."""
    return f"SELECT * FROM ({select_sql}) AS _uv_preview LIMIT {int(limit)}"


def build_create_unified_view_sql(schema_name: str, view_name: str, select_sql: str) -> str:
    """Return a ``CREATE OR REPLACE VIEW`` DDL string for a virtual unified view."""
    return f"CREATE OR REPLACE VIEW {schema_name}.{view_name} AS\n{select_sql.strip().rstrip(';')}"


def build_create_schema_sql(schema_name: str) -> str:
    """Return a ``CREATE SCHEMA IF NOT EXISTS`` DDL statement."""
    return f"CREATE SCHEMA IF NOT EXISTS {_quote_ident(schema_name)};"


def build_drop_unified_object_sql(schema_name: str, obj_name: str, is_table: bool = False) -> str:
    """Return a ``DROP TABLE/VIEW IF EXISTS`` DDL statement for a unified object."""
    kind = "TABLE" if is_table else "VIEW"
    return f"DROP {kind} IF EXISTS {_quote_ident(schema_name)}.{_quote_ident(obj_name)}"


def _format_ddl(stmt: str, is_oracle_db: bool) -> str:
    return stmt if is_oracle_db else f"{stmt};"


def build_column_alter_statements(
    db_type: str,
    schema_name: str,
    table_name: str,
    orig_columns: list[dict[str, Any]],
    edited_rows: list[dict[str, Any]],
) -> tuple[list[str], list[str], list[str], set[str]]:
    """Build ALTER TABLE / COMMENT statements for column grid edits.

    Returns ``(alter_statements, new_pk_columns, old_pk_columns, dropped_cols)``.
    """
    is_ora = is_oracle(db_type)
    target = f"{_quote_ident(schema_name)}.{_quote_ident(table_name)}"
    orig_by_name = {c["name"]: c for c in orig_columns}
    orig_names_set = set(orig_by_name.keys())
    old_pk_columns = [c["name"] for c in orig_columns if c.get("is_pk")]
    new_pk_columns: list[str] = []
    grid_orig_names: set[str] = set()
    stmts: list[str] = []

    for row in edited_rows:
        name = str(row.get("name") or "").strip()
        data_type = str(row.get("data_type") or "").strip()
        is_pk = bool(row.get("is_pk"))
        not_null = bool(row.get("not_null"))
        default_val = str(row.get("default_val") or "").strip()
        comment = str(row.get("comment") or "").strip()
        orig_name = str(row.get("orig_name") or "")

        if is_pk:
            new_pk_columns.append(name)

        if orig_name and orig_name in orig_names_set:
            grid_orig_names.add(orig_name)
            orig = orig_by_name[orig_name]

            if name != orig_name:
                stmts.append(_format_ddl(
                    f'ALTER TABLE {target} RENAME COLUMN "{orig_name}" TO "{name}"', is_ora
                ))

            if data_type.upper() != str(orig.get("data_type", "")).strip().upper():
                if is_ora:
                    s = f'ALTER TABLE {target} MODIFY ("{name}" {data_type})'
                else:
                    s = f'ALTER TABLE {target} ALTER COLUMN "{name}" TYPE {data_type} USING "{name}"::{data_type}'
                stmts.append(_format_ddl(s, is_ora))

            if not_null != (not orig.get("nullable", True)):
                if is_ora:
                    clause = "NOT NULL" if not_null else "NULL"
                    s = f'ALTER TABLE {target} MODIFY ("{name}" {clause})'
                else:
                    action = "SET NOT NULL" if not_null else "DROP NOT NULL"
                    s = f'ALTER TABLE {target} ALTER COLUMN "{name}" {action}'
                stmts.append(_format_ddl(s, is_ora))

            orig_default = str(orig.get("default_value", "")) if orig.get("default_value") else ""
            if default_val != orig_default:
                if is_ora:
                    dval = default_val if default_val else "NULL"
                    s = f'ALTER TABLE {target} MODIFY ("{name}" DEFAULT {dval})'
                elif default_val:
                    s = f'ALTER TABLE {target} ALTER COLUMN "{name}" SET DEFAULT {default_val}'
                else:
                    s = f'ALTER TABLE {target} ALTER COLUMN "{name}" DROP DEFAULT'
                stmts.append(_format_ddl(s, is_ora))

            orig_comment = str(orig.get("comment", "")) if orig.get("comment") else ""
            if comment != orig_comment:
                safe_comment = comment.replace("'", "''")
                stmts.append(_format_ddl(
                    f"COMMENT ON COLUMN {target}.\"{name}\" IS '{safe_comment}'", is_ora
                ))
        else:
            if not name:
                continue
            if is_ora:
                parts = [f'"{name}" {data_type}']
                if default_val:
                    parts.append(f"DEFAULT {default_val}")
                if not_null:
                    parts.append("NOT NULL")
                s = f"ALTER TABLE {target} ADD ({' '.join(parts)})"
            else:
                s = f'ALTER TABLE {target} ADD COLUMN "{name}" {data_type}'
                if not_null:
                    s += " NOT NULL"
                if default_val:
                    s += f" DEFAULT {default_val}"
            stmts.append(_format_ddl(s, is_ora))
            if comment:
                safe_comment = comment.replace("'", "''")
                stmts.append(_format_ddl(
                    f"COMMENT ON COLUMN {target}.\"{name}\" IS '{safe_comment}'", is_ora
                ))

    dropped_cols = orig_names_set - grid_orig_names
    return stmts, new_pk_columns, old_pk_columns, dropped_cols


def build_drop_column_sql(
    db_type: str,
    schema_name: str,
    table_name: str,
    col_name: str,
    cascade: bool = False,
) -> str:
    """Return an ``ALTER TABLE ... DROP COLUMN`` statement."""
    is_ora = is_oracle(db_type)
    target = f"{_quote_ident(schema_name)}.{_quote_ident(table_name)}"
    cascade_kw = (" CASCADE CONSTRAINTS" if is_ora else " CASCADE") if cascade else ""
    return _format_ddl(f'ALTER TABLE {target} DROP COLUMN "{col_name}"{cascade_kw}', is_ora)


def build_pk_constraint_sql(
    db_type: str,
    schema_name: str,
    table_name: str,
    existing_pk_name: str | None,
    new_pk_columns: list[str],
) -> list[str]:
    """Return DDL statements to drop and/or recreate a table's PRIMARY KEY constraint."""
    is_ora = is_oracle(db_type)
    target = f"{_quote_ident(schema_name)}.{_quote_ident(table_name)}"
    stmts: list[str] = []
    if existing_pk_name:
        stmts.append(_format_ddl(f'ALTER TABLE {target} DROP CONSTRAINT "{existing_pk_name}"', is_ora))
    if new_pk_columns:
        pk_cols_str = ", ".join(f'"{c}"' for c in new_pk_columns)
        stmts.append(_format_ddl(f"ALTER TABLE {target} ADD PRIMARY KEY ({pk_cols_str})", is_ora))
    return stmts
