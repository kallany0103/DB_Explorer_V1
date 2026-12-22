"""DDL SQL builder helpers for object management actions (PostgreSQL, Oracle, SQLite)."""

from __future__ import annotations


def _quote(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def _qualified(schema_name: str | None, obj_name: str) -> str:
    return f"{_quote(schema_name)}.{_quote(obj_name)}" if schema_name else _quote(obj_name)


def build_truncate_table_sql(
    db_type: str,
    schema_name: str | None,
    table_name: str,
    cascade: bool = False,
) -> str:
    if db_type == "sqlite":
        return f"DELETE FROM {_quote(table_name)};"
    cascade_cmd = " CASCADE" if cascade else ""
    return f"TRUNCATE TABLE {_qualified(schema_name, table_name)}{cascade_cmd};"


def build_drop_schema_sql(schema_name: str, cascade: bool = False) -> str:
    return f'DROP SCHEMA {_quote(schema_name)}{" CASCADE" if cascade else ""};'


def build_drop_sequence_sql(
    db_type: str,
    schema_name: str | None,
    sequence_name: str,
    cascade: bool = False,
) -> str:
    target = _qualified(schema_name, sequence_name)
    if db_type == "oracle":
        return f"DROP SEQUENCE {target}"
    return f'DROP SEQUENCE {target}{" CASCADE" if cascade else ""};'


def build_drop_routine_sql(
    db_type: str,
    schema_name: str | None,
    routine_name: str,
    table_type: str = "FUNCTION",
    cascade: bool = False,
) -> str:
    target = _qualified(schema_name, routine_name)
    if db_type == "oracle":
        upper = table_type.upper()
        verb = "PACKAGE" if "PACKAGE" in upper else ("PROCEDURE" if "PROCEDURE" in upper else "FUNCTION")
        return f"DROP {verb} {target}"
    return f'DROP FUNCTION {target}{" CASCADE" if cascade else ""};'


def build_drop_language_sql(language_name: str, cascade: bool = False) -> str:
    return f'DROP LANGUAGE {_quote(language_name)}{" CASCADE" if cascade else ""};'


def build_drop_extension_sql(extension_name: str, cascade: bool = False) -> str:
    return f'DROP EXTENSION {_quote(extension_name)}{" CASCADE" if cascade else ""};'


def build_drop_fdw_sql(fdw_name: str, cascade: bool = False) -> str:
    return f'DROP FOREIGN DATA WRAPPER {_quote(fdw_name)}{" CASCADE" if cascade else ""};'


def build_drop_server_sql(server_name: str, cascade: bool = False) -> str:
    return f'DROP SERVER {_quote(server_name)}{" CASCADE" if cascade else ""};'


def build_drop_user_mapping_sql(user_name: str, server_name: str) -> str:
    return f"DROP USER MAPPING FOR {_quote(user_name)} SERVER {_quote(server_name)};"
