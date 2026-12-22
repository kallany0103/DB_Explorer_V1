"""SQLite PRAGMA query builders for schema and table details inspection."""

from __future__ import annotations


def _quote_ident(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def pragma_table_info(table_name: str) -> str:
    return f"PRAGMA table_info({_quote_ident(table_name)});"


def pragma_index_list(table_name: str) -> str:
    return f"PRAGMA index_list({_quote_ident(table_name)});"


def pragma_index_info(index_name: str) -> str:
    return f"PRAGMA index_info({_quote_ident(index_name)});"


def pragma_foreign_key_list(table_name: str) -> str:
    return f"PRAGMA foreign_key_list({_quote_ident(table_name)});"


GET_OBJECT_DDL = "SELECT type, sql FROM sqlite_master WHERE type IN ('table', 'view') AND name=?"
GET_OBJECT_DDL_ANY = "SELECT type, sql FROM sqlite_master WHERE name = ?"
GET_OBJECT_TYPE = "SELECT type FROM sqlite_master WHERE name = ?"
GET_INDEX_DDLS_FOR_TABLE = (
    "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL"
)
COUNT_TABLES = "SELECT count(*) FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
COUNT_VIEWS = "SELECT count(*) FROM sqlite_master WHERE type='view'"
COUNT_INDEXES = "SELECT count(*) FROM sqlite_master WHERE type='index' AND name NOT LIKE 'sqlite_%'"
GET_SQLITE_VERSION = "SELECT sqlite_version()"
LIST_TABLES_AND_VIEWS = (
    "SELECT name, type FROM sqlite_master "
    "WHERE type IN ('table', 'view') "
    "AND name NOT LIKE 'sqlite_%' "
    "ORDER BY type, name;"
)
PRAGMA_AUTO_VACUUM = "PRAGMA auto_vacuum"
PRAGMA_USER_VERSION = "PRAGMA user_version"


def pragma_value(pragma_name: str) -> str:
    return f"PRAGMA {pragma_name}"


def count_rows(table_name: str) -> str:
    return f"SELECT count(*) FROM {_quote_ident(table_name)}"
