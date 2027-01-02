# workers.py
import os
import time
import logging
import re
import shutil
import threading
from functools import lru_cache
from typing import Any
import sqlglot
from sqlglot import expressions as sqlglot_exp
from psycopg2.extensions import STATUS_READY as _PG_STATUS_READY
from PySide6.QtCore import QRunnable, QThread, Signal
import db
from ui.feature_flags import import_feature_symbol
from utils.export_utils import write_csv_chunks, write_xlsx_chunks
from db.inspection.query_builders import build_export_select_query, build_postgres_query_wrapper
from db.inspection.result_metadata import resolve_column_specs
from db.inspection.query_context import (
    resolve_object_writability,
    resolve_writable_table_context,
    split_sql_statements,
    strip_identifier_quotes,
    strip_sql_comments,
)
from workers.signals import (
    emit_process_error,
    emit_process_finished,
    emit_query_error,
    emit_query_finished,
)

DuckDBManager = (
    import_feature_symbol("unified_data_source", "db.engines.duckdb_manager", "DuckDBManager")
    or import_feature_symbol("connector_servicenow", "db.engines.duckdb_manager", "DuckDBManager")
)
get_synced_tables = import_feature_symbol("connector_servicenow", "db.engines.servicenow_dlt", "get_synced_tables")
sync_servicenow_table = import_feature_symbol("connector_servicenow", "db.engines.servicenow_dlt", "sync_servicenow_table")

logger = logging.getLogger(__name__)

_PG_SESSION_MUTATING_RE = re.compile(
    r"^(?:set|reset|discard|listen|unlisten|prepare|deallocate|begin|start\s+transaction|create\s+(?:temp|temporary)\b)\b",
    re.IGNORECASE,
)
_SN_OFFLINE_ERR_RE = re.compile(
    r"(?:\bhttp\s+500\b|\bstatus[_\s]*(?:code)?\s*[:=]?\s*500\b|\b500\s+(?:server\s+error|internal)\b|\bsnow_adc\b)",
    re.IGNORECASE,
)


def _is_pg_session_mutating_query(query: str) -> bool:
    """Return True when any statement in *query* may alter session-level PostgreSQL state."""
    cleaned = strip_sql_comments(query or "").strip().rstrip(";")
    if not cleaned:
        return False
    if ";" not in cleaned:
        return bool(_PG_SESSION_MUTATING_RE.match(cleaned))
    return any(
        _PG_SESSION_MUTATING_RE.match(part)
        for stmt in split_sql_statements(cleaned, dialect="postgres")
        if (part := stmt.strip())
    )


_UDP_UNSUPPORTED_ORACLE_TYPES: frozenset[str] = frozenset({
    "BFILE",
    "REF",
    "VECTOR",
    "SDO_GEOMETRY",
    "HTTPURITYPE",
    "ANYDATA",
})

_UDP_ORACLE_SELECT_STAR_RE = re.compile(
    r"^(?P<prefix>\s*SELECT\s+(?:DISTINCT\s+|ALL\s+)?)"
    r"(?:(?P<star_alias>\"[^\"]+\"|[A-Za-z_][A-Za-z0-9_$#]*)\s*\.\s*)?\*"
    r"(?P<from_part>\s+FROM\s+"
    r"(?P<catalog>\"[^\"]+\"|[A-Za-z_][A-Za-z0-9_$#]*)\s*\.\s*"
    r"(?P<schema>\"[^\"]+\"|[A-Za-z_][A-Za-z0-9_$#]*)\s*\.\s*"
    r"(?P<table>\"[^\"]+\"|[A-Za-z_][A-Za-z0-9_$#]*)"
    r"(?P<suffix>[\s\S]*))$",
    re.IGNORECASE,
)


def _is_udp_unsupported_oracle_type_error(error: Exception) -> bool:
    """Return True when the UDP Oracle connector cannot read an unsupported Oracle column type."""
    message = str(error).lower()
    if "unsupported oracle type" in message:
        return True
    if "oracle" not in message:
        return False
    return (
        "cannot be read" in message
        or "no mapping in this version" in message
        or "unknown ttc message" in message
    )


def _format_udp_unsupported_oracle_error(error: Exception) -> str:
    """Return a plain-language message for unsupported Oracle column types in UDP."""
    message = str(error)
    column_name = None
    quoted_match = re.search(r'column\s+"([^"]+)"', message, re.IGNORECASE)
    if quoted_match:
        column_name = quoted_match.group(1)
    else:
        for_match = re.search(
            r"\bfor\s+(?:[A-Za-z0-9_$\"]+\.)+([A-Za-z_][A-Za-z0-9_$#]*)",
            message,
            re.IGNORECASE,
        )
        if for_match:
            column_name = for_match.group(1)
    if column_name:
        return (
            f"Column '{column_name}' uses an Oracle data type that is not supported "
            "in Unified Data Plane (UDP). Omit this column from your query, or run the "
            "query on the direct Oracle connection."
        )
    return (
        "This table contains an Oracle data type that is not supported in Unified Data "
        "Plane (UDP). Omit the unsupported column(s) from your query, or run the query "
        "on the direct Oracle connection."
    )


def _normalize_udp_oracle_source(source: dict[str, Any]) -> dict[str, Any]:
    """Copy a UDP Oracle source dict and populate standard connection keys."""
    oracle_conn_data = dict(source)
    if not oracle_conn_data.get("user"):
        oracle_conn_data["user"] = oracle_conn_data.get("username")
    if not oracle_conn_data.get("database"):
        oracle_conn_data["database"] = oracle_conn_data.get("database_name")
    if not oracle_conn_data.get("service_name"):
        oracle_conn_data["service_name"] = oracle_conn_data.get("database")
    return oracle_conn_data


def _rewrite_udp_oracle_select_star(
    query: str,
    target_sources: list[dict[str, Any]] | None,
    conn_data: dict[str, Any] | None = None,
) -> tuple[str | None, list[str]]:
    """Rewrite a single-table UDP Oracle SELECT * query to omit unsupported column types."""
    cleaned_query = strip_sql_comments(query or "")
    match = _UDP_ORACLE_SELECT_STAR_RE.match(cleaned_query)
    if not match or re.search(r"\bJOIN\b", match.group("suffix") or "", re.IGNORECASE):
        return None, []

    catalog_name = strip_identifier_quotes(match.group("catalog")).strip().lower()
    schema_name = strip_identifier_quotes(match.group("schema")).strip()
    table_name = strip_identifier_quotes(match.group("table")).strip()
    if not schema_name or not table_name:
        return None, []

    candidate_sources = target_sources
    if not candidate_sources and isinstance(conn_data, dict):
        conn_id = conn_data.get("id")
        if conn_id:
            candidate_sources = db.get_data_sources_by_connection(conn_id)
        else:
            candidate_sources = conn_data.get("usf_data_sources") or []

    matched_source = None
    for data_source in candidate_sources or []:
        source_type = str(
            data_source.get("source_type") or data_source.get("db_type") or ""
        ).upper()
        if not source_type.startswith("ORACLE"):
            continue
        source_alias = DuckDBManager.sanitize_alias(
            data_source.get("alias")
            or data_source.get("short_name")
            or data_source.get("source_name")
            or data_source.get("name")
            or ""
        ).lower()
        if source_alias == catalog_name:
            matched_source = data_source
            break
    if matched_source is None:
        logger.warning(
            "UDP Oracle SELECT * rewrite found no Oracle source matching catalog '%s'.",
            catalog_name,
        )
        return None, []

    oracle_conn_data = _normalize_udp_oracle_source(matched_source)

    oracle_conn = None
    oracle_cursor = None
    try:
        oracle_conn = db.get_pooled_oracle_connection(conn_data=oracle_conn_data)
        if not oracle_conn:
            return None, []
        oracle_cursor = oracle_conn.cursor()
        oracle_cursor.execute(
            "SELECT column_name, data_type, data_type_mod, data_type_owner "
            "FROM all_tab_columns "
            "WHERE owner = :owner_name AND table_name = :table_name "
            "ORDER BY column_id",
            {"owner_name": schema_name.upper(), "table_name": table_name.upper()},
        )
        column_rows = oracle_cursor.fetchall()
    except Exception as exc:
        logger.warning(
            "UDP Oracle SELECT * rewrite failed reading columns for %s.%s: %s",
            schema_name,
            table_name,
            exc,
        )
        return None, []
    finally:
        if oracle_cursor is not None:
            try:
                oracle_cursor.close()
            except Exception:
                pass
        if oracle_conn is not None:
            try:
                oracle_conn.close()
            except Exception:
                pass

    if not column_rows:
        return None, []

    star_alias = match.group("star_alias")
    qualifier = f"{star_alias}." if star_alias else ""
    supported_exprs: list[str] = []
    skipped_columns: list[str] = []
    for column_name, data_type, data_type_mod, data_type_owner in column_rows:
        upper_type = str(data_type or "").upper()
        upper_mod = str(data_type_mod or "").upper()
        upper_owner = str(data_type_owner or "").upper()
        is_user_object_type = bool(upper_owner) and upper_owner not in ("SYS", "PUBLIC")
        if (
            upper_type in _UDP_UNSUPPORTED_ORACLE_TYPES
            or upper_mod == "REF"
            or is_user_object_type
        ):
            skipped_columns.append(str(column_name))
        else:
            supported_exprs.append(f'{qualifier}"{column_name}"')

    if not skipped_columns or not supported_exprs:
        return None, []
    rewritten_sql = (
        f"{match.group('prefix')}{', '.join(supported_exprs)}{match.group('from_part')}"
    )
    return rewritten_sql, skipped_columns


def _fetch_cursor_rows(cursor, cancel_check=None, chunk_size: int = 1000) -> list:
    """Fetch cursor rows in chunks so large result sets remain responsive to cancellation."""
    rows: list = []
    while True:
        if cancel_check and cancel_check():
            break
        batch = cursor.fetchmany(chunk_size)
        if not batch:
            break
        rows.extend(batch)
    return rows


def _extract_servicenow_table_names(query: str) -> list[str]:
    """Return unique lowercase ServiceNow table names referenced in *query*."""
    cleaned = strip_sql_comments(query or "").strip()
    if not cleaned:
        return []
    try:
        parsed = sqlglot.parse(cleaned, read="duckdb")
        cte_names = {
            cte.alias_or_name.lower()
            for tree in parsed
            if tree is not None
            for cte in tree.find_all(sqlglot_exp.CTE)
            if cte.alias_or_name
        }
        tables = []
        for tree in parsed:
            if tree is None:
                continue
            for tbl in tree.find_all(sqlglot_exp.Table):
                schema = (tbl.db or "").strip().lower()
                name = (tbl.name or "").strip().lower()
                if not name or schema == "information_schema" or name in cte_names or name.startswith("information_schema"):
                    continue
                tables.append(name)
        return list(dict.fromkeys(tables))
    except Exception:
        pass

    pattern = re.compile(
        r'\b(?:from|join)\s+(?:(["`\[]?[a-zA-Z0-9_]+["`\]]?)\s*\.\s*)?("[^"]+"|`[^`]+`|\[[^\]]+\]|[a-zA-Z_][a-zA-Z0-9_]*)',
        re.IGNORECASE,
    )
    fallback = []
    for match in pattern.finditer(cleaned):
        schema = strip_identifier_quotes(match.group(1) or "").strip().lower()
        name = strip_identifier_quotes(match.group(2)).strip().lower()
        if name and schema != "information_schema" and not name.startswith("information_schema"):
            fallback.append(name)
    return list(dict.fromkeys(fallback))


def _ensure_servicenow_tables_synced(
    conn_data: dict,
    table_names: list[str],
    limit: int = 5000,
    force_resync: bool = False,
) -> None:
    """Sync any uncached (or forced) ServiceNow tables into local DuckDB."""
    targets = [t.strip().lower() for t in table_names if t and t.strip()]
    if not targets:
        return

    conn_id = conn_data.get("id") or conn_data.get("connection_id") or "default"
    db_path = DuckDBManager.get_servicenow_duckdb_path(conn_id)
    resolve_val = conn_data.get("resolve_display_values")
    target_schema = "main" if (resolve_val is None or bool(resolve_val)) else "_sn_raw_vals"
    synced = set() if force_resync else {t.lower() for t in get_synced_tables(db_path, schema_name=target_schema)}

    for tbl_name in targets:
        if tbl_name not in synced and not tbl_name.startswith("information_schema"):
            try:
                sync_servicenow_table(conn_data, tbl_name, limit=limit)
                synced.add(tbl_name)
            except Exception as sync_err:
                err_str = str(sync_err).strip()
                first_line = err_str.split("\n")[0][:150]
                logger.warning("ServiceNow auto-sync notice for %s: %s", tbl_name, first_line)
                if _SN_OFFLINE_ERR_RE.search(err_str):
                    inst = conn_data.get("instance_url", "")
                    raise ConnectionError(
                        f"ServiceNow instance {inst} is currently offline or hibernating. "
                        "Please wake up your instance at developer.servicenow.com."
                    ) from sync_err
                if force_resync:
                    raise
                raise ConnectionError(
                    f"Failed to sync table '{tbl_name}' from ServiceNow: {first_line}"
                ) from sync_err


def _extract_salesforce_table_names(query: str) -> list[str]:
    """Return unique Salesforce SObject names referenced in *query* (preserving case)."""
    cleaned = strip_sql_comments(query or "").strip()
    if not cleaned:
        return []
    seen: set[str] = set()
    tables: list[str] = []
    try:
        parsed = sqlglot.parse(cleaned, read="duckdb")
        cte_names = {
            cte.alias_or_name.lower()
            for tree in parsed
            if tree is not None
            for cte in tree.find_all(sqlglot_exp.CTE)
            if cte.alias_or_name
        }
        for tree in parsed:
            if tree is None:
                continue
            for tbl in tree.find_all(sqlglot_exp.Table):
                schema = (tbl.db or "").strip().lower()
                name = (tbl.name or "").strip()
                low = name.lower()
                if not name or schema == "information_schema" or low in cte_names or low.startswith("information_schema"):
                    continue
                if low not in seen:
                    seen.add(low)
                    tables.append(name)
        return tables
    except Exception:
        pass

    pattern = re.compile(
        r'\b(?:from|join)\s+(?:(["`\[]?[a-zA-Z0-9_]+["`\]]?)\s*\.\s*)?("[^"]+"|`[^`]+`|\[[^\]]+\]|[a-zA-Z_][a-zA-Z0-9_]*)',
        re.IGNORECASE,
    )
    for match in pattern.finditer(cleaned):
        schema = strip_identifier_quotes(match.group(1) or "").strip().lower()
        name = strip_identifier_quotes(match.group(2)).strip()
        low = name.lower()
        if name and schema != "information_schema" and not low.startswith("information_schema") and low not in seen:
            seen.add(low)
            tables.append(name)
    return tables


def _ensure_salesforce_tables_synced(
    conn_data: dict,
    table_names: list[str],
    limit: int = 5000,
    force_resync: bool = False,
) -> None:
    """Sync any uncached (or forced) Salesforce SObjects into local DuckDB."""
    targets = [t.strip() for t in table_names if t and t.strip()]
    if not targets:
        return

    from db.engines.duckdb_manager import DuckDBManager as _DuckDBManager
    from db.engines.salesforce_dlt import get_synced_tables as _sf_get_synced_tables
    from db.engines.salesforce_dlt import sync_salesforce_table as _sf_sync_table

    conn_id = conn_data.get("id") or conn_data.get("connection_id") or "default"
    db_path = _DuckDBManager.get_salesforce_duckdb_path(conn_id)
    synced = set() if force_resync else {t["name"].lower() for t in _sf_get_synced_tables(db_path)}

    for tbl_name in targets:
        low = tbl_name.lower()
        if low not in synced and not low.startswith("information_schema"):
            try:
                _sf_sync_table(
                    duckdb_path=db_path,
                    instance_url=conn_data.get("instance_url") or conn_data.get("host") or "",
                    username=conn_data.get("username") or "",
                    password=conn_data.get("password") or "",
                    table_name=tbl_name,
                    security_token=conn_data.get("security_token") or "",
                    domain=conn_data.get("domain") or "login",
                    client_id=conn_data.get("client_id") or "",
                    client_secret=conn_data.get("client_secret") or "",
                    limit=limit,
                )
                synced.add(low)
            except Exception as sync_err:
                err_str = str(sync_err).strip()
                first_line = err_str.split("\n")[0][:150]
                logger.warning("Salesforce auto-sync notice for %s: %s", tbl_name, first_line)
                if force_resync:
                    raise
                raise ConnectionError(
                    f"Failed to sync table '{tbl_name}' from Salesforce: {first_line}"
                ) from sync_err


def _sync_uds_servicenow_sources(conn_data: dict, query: str) -> None:
    """Sync referenced ServiceNow tables for UDS queries (live fetches fresh API data; cached uses local copy)."""
    if not sync_servicenow_table or not get_synced_tables or not DuckDBManager:
        return
    conn_id = conn_data.get("id") or conn_data.get("connection_id")
    raw_sources = db.get_data_sources_by_connection(conn_id) if conn_id else []
    if not raw_sources:
        raw_sources = conn_data.get("usf_data_sources") or []
    sn_sources = [
        ds for ds in raw_sources
        if (ds.get("source_type") or ds.get("db_type") or "").upper() == "SERVICENOW"
    ]
    if not sn_sources:
        return

    cleaned = strip_sql_comments(query or "").strip()
    if not cleaned:
        return

    by_alias = {
        DuckDBManager.sanitize_alias(
            ds.get("alias") or ds.get("short_name") or ds.get("source_name") or ds.get("name") or "source"
        ).lower(): ds
        for ds in sn_sources
    }

    refs: list[tuple[str, str, str]] = list(DuckDBManager._query_table_refs(cleaned))
    if not refs:
        return

    virtual_views: list[dict[str, Any]] = []
    if conn_id:
        try:
            virtual_views = db.get_unified_views_by_connection(conn_id) or []
        except Exception:
            virtual_views = []

    view_keys = {
        (
            str(uv.get("schema_name") or "main").strip().lower(),
            str(uv.get("view_name") or "").strip().lower(),
        )
        for uv in virtual_views
        if uv.get("view_name")
    }
    referenced_views = (
        DuckDBManager._find_referenced_unified_views(cleaned, virtual_views)
        if virtual_views
        else []
    )
    for uv in referenced_views:
        v_sql = uv.get("select_sql") or ""
        if v_sql:
            refs.extend(DuckDBManager._query_table_refs(v_sql))

    tables_by_ds: dict[int, tuple[dict, list[str]]] = {}
    for cat, sch, name in refs:
        if not name or sch == "information_schema" or name.startswith("information_schema"):
            continue
        if not cat and (sch or "main", name) in view_keys:
            continue
        target_ds = None
        if cat and cat in by_alias:
            target_ds = by_alias[cat]
        elif not cat and sch and sch in by_alias:
            target_ds = by_alias[sch]
        elif not cat and not sch and len(sn_sources) == 1:
            target_ds = sn_sources[0]
        if target_ds is None:
            continue
        key = id(target_ds)
        if key not in tables_by_ds:
            tables_by_ds[key] = (target_ds, [])
        if name not in tables_by_ds[key][1]:
            tables_by_ds[key][1].append(name)

    for ds, tbl_names in tables_by_ds.values():
        opts = DuckDBManager._parse_source_options(ds)
        sn_cfg = dict(ds)
        sn_cfg["id"] = ds.get("linked_connection_id") or ds.get("id") or "default"
        sn_cfg["resolve_display_values"] = not bool(opts.get("use_raw_values", False))
        is_live = (ds.get("sync_mode") or "live").lower() != "cached"
        _ensure_servicenow_tables_synced(sn_cfg, tbl_names, force_resync=is_live)


def _uds_alias(ds: dict) -> str:
    return DuckDBManager.sanitize_alias(
        ds.get("alias") or ds.get("short_name") or ds.get("source_name") or ds.get("name") or "source"
    ).lower()


@lru_cache(maxsize=64)
def _resolve_uds_aliases_cached(cleaned: str, aliases: tuple[str, ...]) -> tuple[str, ...] | None:
    """Resolve UDS source aliases referenced by a cleaned query (cached parse result)."""
    alias_set = set(aliases)
    try:
        parsed = sqlglot.parse(cleaned, read="duckdb")
    except Exception:
        return None
    if not parsed:
        return None

    matched_aliases: set[str] = set()
    for tree in parsed:
        if tree is None:
            continue
        for fn in tree.find_all(sqlglot_exp.Anonymous):
            if (fn.name or "").strip().lower().startswith("duckdb_"):
                return None
        cte_names = {
            strip_identifier_quotes(cte.alias_or_name).lower()
            for cte in tree.find_all(sqlglot_exp.CTE)
            if cte.alias_or_name
        }
        for tbl in tree.find_all(sqlglot_exp.Table):
            cat = strip_identifier_quotes(tbl.catalog or "").strip().lower()
            sch = strip_identifier_quotes(tbl.db or "").strip().lower()
            name = strip_identifier_quotes(tbl.name or "").strip().lower()
            if not name or (not cat and not sch and name in cte_names):
                continue
            if (
                cat == "information_schema"
                or sch == "information_schema"
                or name.startswith(("information_schema", "duckdb_"))
            ):
                return None
            if cat in ("uds_views", "main") or (not cat and sch in ("uds_views", "main")):
                return None
            if cat:
                if cat in alias_set:
                    matched_aliases.add(cat)
                else:
                    return None
            elif sch:
                if sch in alias_set:
                    matched_aliases.add(sch)
                else:
                    return None
            elif len(aliases) == 1:
                matched_aliases.add(aliases[0])
            else:
                return None

    return tuple(alias for alias in aliases if alias in matched_aliases)


def _resolve_uds_sources_for_query(conn_data: dict, query: str) -> list[dict] | None:
    """Return only UDS sources referenced by *query*, or None to mount all sources."""
    if DuckDBManager is None:
        return None
    cleaned = strip_sql_comments(query or "").strip()
    if not cleaned:
        return None
    if re.match(r"^(?:attach|detach|use|show|pragma|describe)\b", cleaned, re.IGNORECASE):
        return None

    conn_id = conn_data.get("id")
    all_sources = db.get_data_sources_by_connection(conn_id) if conn_id else (conn_data.get("usf_data_sources") or [])
    if not all_sources:
        return None

    aliases = tuple(_uds_alias(ds) for ds in all_sources)
    matched_aliases = _resolve_uds_aliases_cached(cleaned, aliases)
    if matched_aliases is None:
        return None
    matched_set = set(matched_aliases)
    return [ds for ds in all_sources if _uds_alias(ds) in matched_set]


@lru_cache(maxsize=64)
def _prepare_single_uds_source_sql(cleaned: str, alias: str, dialect: str) -> str | None:
    """Strip the UDS catalog alias from a single-source SELECT and emit source-dialect SQL."""
    try:
        parsed = sqlglot.parse(cleaned, read="duckdb")
    except Exception:
        return None
    if len(parsed) != 1 or not isinstance(parsed[0], (sqlglot_exp.Select, sqlglot_exp.Union)):
        return None

    tree = parsed[0]
    for fn in tree.find_all(sqlglot_exp.Anonymous):
        fname = (fn.name or "").strip().lower()
        if fname == "postgres_query" or fname.startswith(("duckdb_", "read_")):
            return None

    cte_names = {
        strip_identifier_quotes(cte.alias_or_name).lower()
        for cte in tree.find_all(sqlglot_exp.CTE)
        if cte.alias_or_name
    }
    for tbl in tree.find_all(sqlglot_exp.Table):
        name = strip_identifier_quotes(tbl.name or "").strip().lower()
        if not name:
            return None
        cat = strip_identifier_quotes(tbl.catalog or "").strip().lower()
        sch = strip_identifier_quotes(tbl.db or "").strip().lower()
        if not cat and not sch and name in cte_names:
            continue
        if cat == alias:
            tbl.set("catalog", None)
        elif not cat and sch == alias:
            tbl.set("db", None)
        else:
            return None

    return tree.sql(dialect=dialect)


def _rewrite_single_pg_uds_query(query: str, target_sources: list[dict] | None) -> str | None:
    """Wrap a single-source live Postgres SELECT in postgres_query() for server-side execution."""
    if not target_sources or len(target_sources) != 1:
        return None
    ds = target_sources[0]
    source_type = (ds.get("source_type") or ds.get("db_type") or "").upper()
    sync_mode = (ds.get("sync_mode") or "live").lower()
    if source_type != "POSTGRES" or sync_mode == "cached":
        return None

    cleaned = strip_sql_comments(query or "").strip().rstrip(";")
    if not cleaned:
        return None
    alias = _uds_alias(ds)
    pg_sql = _prepare_single_uds_source_sql(cleaned, alias, "postgres")
    if not pg_sql:
        return None
    return build_postgres_query_wrapper(alias, pg_sql)


def _split_where_conjuncts(expr: sqlglot_exp.Expression) -> list[sqlglot_exp.Expression]:
    """Flatten top-level AND expressions into individual predicate conjuncts."""
    if isinstance(expr, sqlglot_exp.And):
        return _split_where_conjuncts(expr.left) + _split_where_conjuncts(expr.right)
    return [expr]


def _is_safe_pg_pushdown_expr(expr: sqlglot_exp.Expression, table_alias: str) -> bool:
    """Return True when *expr* can safely be pushed down to a single Postgres table."""
    cols = list(expr.find_all(sqlglot_exp.Column))
    if not cols:
        return False
    for col in cols:
        if strip_identifier_quotes(col.table or "").lower() != table_alias:
            return False
    for bad_type in (sqlglot_exp.Subquery, sqlglot_exp.Anonymous, sqlglot_exp.Parameter, sqlglot_exp.Placeholder):
        if next(expr.find_all(bad_type), None) is not None:
            return False
    return True


def _collect_uds_join_entries(
    tree: sqlglot_exp.Select,
) -> tuple[list[tuple[sqlglot_exp.Expression, sqlglot_exp.Table, bool]], dict[str, int]] | None:
    """Extract (owner_clause, table, is_nullable) entries and effective alias counts."""
    from_clause = tree.args.get("from_")
    if from_clause is None or not isinstance(from_clause.this, sqlglot_exp.Table):
        return None

    joins = list(tree.args.get("joins") or [])
    base_nullable = any((j.side or "").upper() in ("RIGHT", "FULL") for j in joins)
    entries: list[tuple[sqlglot_exp.Expression, sqlglot_exp.Table, bool]] = [
        (from_clause, from_clause.this, base_nullable)
    ]
    for join in joins:
        if not isinstance(join.this, sqlglot_exp.Table):
            return None
        entries.append((join, join.this, (join.side or "").upper() in ("LEFT", "FULL")))

    alias_counts: dict[str, int] = {}
    for _, tbl, _ in entries:
        eff = strip_identifier_quotes(tbl.alias_or_name or "").lower()
        if not eff:
            return None
        alias_counts[eff] = alias_counts.get(eff, 0) + 1
    return entries, alias_counts


def _collect_pruned_columns_by_alias(
    tree: sqlglot_exp.Select,
    conjuncts: list[sqlglot_exp.Expression],
    pushed_indices: set[int],
) -> tuple[bool, dict[str, list[str]]]:
    """Return (can_prune, columns_by_table_alias) excluding already-pushed predicates."""
    if next(tree.find_all(sqlglot_exp.Star), None) is not None:
        return False, {}
    all_cols = list(tree.find_all(sqlglot_exp.Column))
    if not all_cols or not all(bool(col.table) for col in all_cols):
        return False, {}
    pushed_col_ids = {
        id(col)
        for idx in pushed_indices
        for col in conjuncts[idx].find_all(sqlglot_exp.Column)
    }
    cols_by_alias: dict[str, list[str]] = {}
    for col in all_cols:
        if id(col) in pushed_col_ids:
            continue
        t_alias = strip_identifier_quotes(col.table or "").lower()
        c_name = strip_identifier_quotes(col.name or "")
        if not c_name:
            continue
        bucket = cols_by_alias.setdefault(t_alias, [])
        if c_name not in bucket:
            bucket.append(c_name)
    return True, cols_by_alias


def _build_pg_pushdown_replacement(
    tbl: sqlglot_exp.Table,
    pg_alias: str,
    eff_alias: str,
    inner_tbl: sqlglot_exp.Table,
    table_conjuncts: list[sqlglot_exp.Expression],
    proj_cols: list[str] | None,
) -> sqlglot_exp.Alias:
    """Build a ``postgres_query(alias, sql) AS table_alias`` AST node."""
    inner_select = sqlglot_exp.Select(
        expressions=[sqlglot_exp.column(c, quoted=True) for c in proj_cols]
        if proj_cols
        else [sqlglot_exp.Star()],
    ).from_(inner_tbl)
    combined = table_conjuncts[0]
    for extra in table_conjuncts[1:]:
        combined = sqlglot_exp.and_(combined, extra)
    pg_sql = inner_select.where(combined).sql(dialect="postgres")
    func_call = sqlglot_exp.Anonymous(
        this="postgres_query",
        expressions=[
            sqlglot_exp.Literal.string(pg_alias),
            sqlglot_exp.Literal.string(pg_sql),
        ],
    )
    alias_node = tbl.args.get("alias")
    if alias_node is None:
        alias_node = sqlglot_exp.TableAlias(this=sqlglot_exp.to_identifier(eff_alias, quoted=True))
    else:
        alias_node = alias_node.copy()
    return sqlglot_exp.Alias(this=func_call, alias=alias_node)


def _rewrite_multi_source_pg_uds_query(query: str, target_sources: list[dict] | None) -> str | None:
    """Push safe per-table filters and column projections into postgres_query() for multi-source joins."""
    if not target_sources or len(target_sources) < 2:
        return None
    live_pg_aliases = {
        _uds_alias(ds)
        for ds in target_sources
        if (ds.get("source_type") or ds.get("db_type") or "").upper() == "POSTGRES"
        and (ds.get("sync_mode") or "live").lower() != "cached"
    }
    if not live_pg_aliases:
        return None

    cleaned = strip_sql_comments(query or "").strip().rstrip(";")
    if not cleaned:
        return None
    try:
        parsed = sqlglot.parse(cleaned, read="duckdb")
    except Exception:
        return None
    if len(parsed) != 1 or not isinstance(parsed[0], sqlglot_exp.Select):
        return None
    tree = parsed[0]

    for fn in tree.find_all(sqlglot_exp.Anonymous):
        fname = (fn.name or "").strip().lower()
        if fname == "postgres_query" or fname.startswith(("duckdb_", "read_")):
            return None

    collected = _collect_uds_join_entries(tree)
    if collected is None:
        return None
    entries, alias_counts = collected

    where_clause = tree.args.get("where")
    conjuncts = _split_where_conjuncts(where_clause.this) if where_clause is not None else []
    pushed_indices: set[int] = set()
    pushed_by_alias: dict[str, list[sqlglot_exp.Expression]] = {}
    targets: list[tuple[sqlglot_exp.Expression, sqlglot_exp.Table, str, str, sqlglot_exp.Table]] = []

    for owner, tbl, is_nullable in entries:
        cat = strip_identifier_quotes(tbl.catalog or "").lower()
        sch = strip_identifier_quotes(tbl.db or "").lower()
        if cat in live_pg_aliases:
            pg_alias = cat
            inner_tbl = tbl.copy()
            inner_tbl.set("catalog", None)
        elif not cat and sch in live_pg_aliases:
            pg_alias = sch
            inner_tbl = tbl.copy()
            inner_tbl.set("db", None)
        else:
            continue

        eff_alias = strip_identifier_quotes(tbl.alias_or_name or "").lower()
        if alias_counts.get(eff_alias, 0) != 1:
            continue
        inner_tbl.set("alias", None)

        table_conjuncts: list[sqlglot_exp.Expression] = []
        if not is_nullable and conjuncts:
            for idx, cond in enumerate(conjuncts):
                if idx in pushed_indices:
                    continue
                if _is_safe_pg_pushdown_expr(cond, eff_alias):
                    cloned = cond.copy()
                    for col in cloned.find_all(sqlglot_exp.Column):
                        col.set("table", None)
                    table_conjuncts.append(cloned)
                    pushed_indices.add(idx)
        pushed_by_alias[eff_alias] = table_conjuncts
        targets.append((owner, tbl, pg_alias, eff_alias, inner_tbl))

    if not targets:
        return None

    can_prune_cols, cols_by_alias = _collect_pruned_columns_by_alias(tree, conjuncts, pushed_indices)

    rewritten_any = False
    for owner, tbl, pg_alias, eff_alias, inner_tbl in targets:
        table_conjuncts = pushed_by_alias[eff_alias]
        # Only rewrite when a WHERE filter is actually pushed down; postgres_query()
        # adds ~33% overhead on projection-only queries compared to the scanner path.
        if not table_conjuncts:
            continue
        proj_cols = cols_by_alias.get(eff_alias) if can_prune_cols else None
        owner.set(
            "this",
            _build_pg_pushdown_replacement(tbl, pg_alias, eff_alias, inner_tbl, table_conjuncts, proj_cols),
        )
        rewritten_any = True

    if not rewritten_any:
        return None

    if where_clause is not None and pushed_indices:
        remaining = [cond for idx, cond in enumerate(conjuncts) if idx not in pushed_indices]
        if not remaining:
            tree.set("where", None)
        else:
            new_where = remaining[0]
            for extra in remaining[1:]:
                new_where = sqlglot_exp.and_(new_where, extra)
            where_clause.set("this", new_where)

    return tree.sql(dialect="duckdb")


def _prepare_native_uds_query(query: str, target_sources: list[dict] | None) -> tuple[str, str, dict] | None:
    """Return (native_code, native_sql, source) for a plain single-source live query."""
    if not target_sources or len(target_sources) != 1:
        return None
    ds = target_sources[0]
    source_type = (ds.get("source_type") or ds.get("db_type") or "").upper()
    if (ds.get("sync_mode") or "live").lower() == "cached":
        return None
    if source_type == "POSTGRES":
        native_code, dialect = "POSTGRES", "postgres"
    elif source_type in ("ORACLE", "ORACLE_DB"):
        native_code, dialect = "ORACLE", "oracle"
    elif source_type == "SQLITE":
        native_code, dialect = "SQLITE", "sqlite"
    else:
        return None

    cleaned = strip_sql_comments(query or "").strip().rstrip(";")
    if not cleaned:
        return None
    alias = _uds_alias(ds)
    native_sql = _prepare_single_uds_source_sql(cleaned, alias, dialect)
    if not native_sql:
        return None
    return native_code, native_sql, ds


# 1. RunnableExport (For Large Data / Direct Export)
class RunnableExport(QRunnable):
    def __init__(self, process_id, item_data, table_name, export_options, signals):
        super().__init__()
        self.process_id = process_id
        self.item_data = item_data
        self.table_name = table_name
        self.export_options = export_options
        self.signals = signals

    def run(self):
        start_time = time.time()
        conn = None
        pooled_pg_data = None
        try:
            conn_data = self.item_data['conn_data']
            # Ensure 'code' exists
            code = (conn_data.get('code') or self.item_data.get('db_type') or '').upper()
            
            # Connection Logic
            if code == 'SQLITE':
                conn = db.create_sqlite_connection(conn_data["db_path"])
            elif code == 'POSTGRES':
                db_name = conn_data.get('database', 'unknown')
                app_name = f"Universal SQL Client (Export) - {db_name}"
                conn = db.get_pooled_postgres_connection(conn_data, application_name=app_name)
                if conn is not None:
                    pooled_pg_data = conn_data
            elif code == 'CSV':
                conn = db.create_csv_connection(conn_data)
            elif code in ('EXCEL', 'XLSX'):
                conn = db.create_excel_connection(conn_data)
            elif code == 'SERVICENOW':
                _ensure_servicenow_tables_synced(conn_data, [self.table_name])
                conn = db.create_servicenow_connection(conn_data)
            elif code == 'SALESFORCE':
                _ensure_salesforce_tables_synced(conn_data, [self.table_name])
                conn = db.create_salesforce_connection(conn_data)
            elif code == 'UDP':
                _, query = build_export_select_query(code, self.item_data, self.table_name)
                _sync_uds_servicenow_sources(conn_data, query)
                target_sources = _resolve_uds_sources_for_query(conn_data, query)
                conn = db.create_uds_connection(conn_data, data_sources=target_sources, query=query)
            elif code in ('ORACLE', 'ORACLE_DB'):
                conn = db.get_pooled_oracle_connection(conn_data=conn_data)
            else:
                raise ValueError(f"Unsupported database type: {code}")

            if code != 'UDP':
                _, query = build_export_select_query(code, self.item_data, self.table_name)

            if not conn:
                raise ConnectionError("Failed to connect to the database for export.")

            cursor = conn.cursor()
            cursor.execute(query)
            
            # Get headers
            headers = [desc[0] for desc in cursor.description] if cursor.description else []

            file_path = self.export_options['filename']
            file_format = os.path.splitext(file_path)[1].lower()
            delimiter = self.export_options.get('delimiter', ',') or ','
            include_header = bool(self.export_options.get('header', True))

            def _iter_chunks():
                chunk_size = 10000
                while True:
                    rows = cursor.fetchmany(chunk_size)
                    if not rows:
                        break
                    yield rows

            if file_format == '.xlsx':
                row_count = write_xlsx_chunks(
                    file_path,
                    headers,
                    _iter_chunks(),
                    include_header=include_header,
                )
            else:
                row_count = write_csv_chunks(
                    file_path,
                    headers,
                    _iter_chunks(),
                    include_header=include_header,
                    delimiter=delimiter,
                    encoding=self.export_options.get('encoding', 'utf-8'),
                    quotechar=self.export_options.get('quote', '"'),
                )
            
            time_taken = time.time() - start_time
            success_message = f"Successfully exported {row_count} rows to {os.path.basename(file_path)}"
            
            emit_process_finished(self.signals, self.process_id, success_message, time_taken, row_count)
                
        except Exception as e:
            error_msg = f"An error occurred during export: {str(e)}"
            emit_process_error(self.signals, self.process_id, error_msg)

        finally:
            if conn:
                if pooled_pg_data is not None:
                    db.return_pooled_postgres_connection(pooled_pg_data, conn=conn)
                else:
                    conn.close()


def _export_rows_to_file(
    headers: list[str],
    data: list[list[Any]],
    export_options: dict,
) -> int:
    """Write tabular *headers* and *data* to CSV or XLSX according to *export_options*."""
    file_path = export_options["filename"]
    file_format = os.path.splitext(file_path)[1].lower()
    include_header = bool(export_options.get("header", True))

    if file_format == ".xlsx":
        return write_xlsx_chunks(
            file_path,
            headers,
            [data],
            include_header=include_header,
        )
    delimiter = export_options.get("delimiter", ",") or ","
    return write_csv_chunks(
        file_path,
        headers,
        [data],
        include_header=include_header,
        delimiter=delimiter,
        encoding=export_options.get("encoding", "utf-8"),
        quotechar=export_options.get("quote", '"'),
    )


class RunnableExportRows(QRunnable):
    """Export pre-extracted plain Python headers and rows without touching Qt GUI models."""

    def __init__(self, process_id, headers, rows, export_options, signals, export_snapshot=None):
        super().__init__()
        self.process_id = process_id
        self.headers = list(headers or [])
        self.rows = list(rows or [])
        self.export_options = export_options
        self.signals = signals
        self.export_snapshot = export_snapshot

    def _iter_snapshot_chunks(self, chunk_size: int = 10000):
        from widgets.results_view.value_state import display_cell_text

        snap = self.export_snapshot
        raw_rows = snap["rows"]
        visible_map = snap.get("visible_map")
        overrides = snap.get("cell_overrides") or {}
        null_text = snap.get("null_text", "NULL")
        dt_format = snap.get("dt_format")
        col_count = int(snap.get("col_count") or len(self.headers))
        indices = visible_map if visible_map is not None else range(len(raw_rows))

        batch: list[list[str]] = []
        for actual_r in indices:
            raw_row = raw_rows[actual_r]
            row_len = len(raw_row)
            formatted_row: list[str] = []
            for c in range(col_count):
                ov = overrides.get((actual_r, c)) if overrides else None
                if ov and "display_text" in ov:
                    formatted_row.append(str(ov["display_text"]))
                else:
                    val = raw_row[c] if c < row_len else None
                    formatted_row.append(display_cell_text(val, null_text=null_text, dt_format=dt_format))
            batch.append(formatted_row)
            if len(batch) >= chunk_size:
                yield batch
                batch = []
        if batch:
            yield batch

    def run(self):
        start_time = time.time()
        try:
            if self.export_snapshot is not None:
                file_path = self.export_options["filename"]
                file_format = os.path.splitext(file_path)[1].lower()
                include_header = bool(self.export_options.get("header", True))
                headers = self.export_snapshot.get("headers") or self.headers
                if file_format == ".xlsx":
                    row_count = write_xlsx_chunks(
                        file_path,
                        headers,
                        self._iter_snapshot_chunks(),
                        include_header=include_header,
                    )
                else:
                    delimiter = self.export_options.get("delimiter", ",") or ","
                    row_count = write_csv_chunks(
                        file_path,
                        headers,
                        self._iter_snapshot_chunks(),
                        include_header=include_header,
                        delimiter=delimiter,
                        encoding=self.export_options.get("encoding", "utf-8"),
                        quotechar=self.export_options.get("quote", '"'),
                    )
            else:
                row_count = _export_rows_to_file(self.headers, self.rows, self.export_options)
            time_taken = time.time() - start_time
            file_path = self.export_options["filename"]
            msg = f"Exported {row_count} rows to {os.path.basename(file_path)}"
            emit_process_finished(self.signals, self.process_id, msg, time_taken, row_count)
        except Exception as e:
            emit_process_error(self.signals, self.process_id, str(e))


# 2. RunnableExportFromModel 

class RunnableExportFromModel(QRunnable):
    """Export model contents by snapshotting rows on the caller (GUI) thread."""

    def __init__(self, process_id, model, export_options, signals):
        super().__init__()
        self.process_id = process_id
        self.model = model
        self.export_options = export_options
        self.signals = signals
        self._snapshot_error: Exception | None = None
        self._headers: list[str] = []
        self._data: list[list[Any]] = []
        if self.model is not None:
            try:
                from widgets.results_view.row_crud import extract_model_rows

                self._headers, self._data = extract_model_rows(self.model)
            except Exception as exc:
                self._snapshot_error = exc

    def run(self):
        start_time = time.time()
        try:
            if self.model is None:
                raise ValueError("Model is None. Cannot export.")
            if self._snapshot_error is not None:
                raise self._snapshot_error

            file_path = self.export_options['filename']
            row_count = _export_rows_to_file(self._headers, self._data, self.export_options)

            time_taken = time.time() - start_time
            msg = f"Exported {row_count} rows to {os.path.basename(file_path)}"

            emit_process_finished(self.signals, self.process_id, msg, time_taken, row_count)

        except Exception as e:
            emit_process_error(self.signals, self.process_id, str(e))

class RunnableSqliteBackup(QRunnable):
    def __init__(self, process_id, db_path, target_path, signals):
        super().__init__()
        self.process_id = process_id
        self.db_path = db_path
        self.target_path = target_path
        self.signals = signals

    def run(self):
        start_time = time.time()
        try:
            if not os.path.exists(self.db_path):
                raise FileNotFoundError(f"Source database not found: {self.db_path}")
            
            shutil.copy2(self.db_path, self.target_path)
            
            time_taken = time.time() - start_time
            msg = f"Database backed up successfully to {os.path.basename(self.target_path)}"
            emit_process_finished(self.signals, self.process_id, msg, time_taken, 0)
        except Exception as e:
            emit_process_error(self.signals, self.process_id, str(e))

class RunnableSqliteRestore(QRunnable):
    def __init__(self, process_id, backup_path, target_path, signals):
        super().__init__()
        self.process_id = process_id
        self.backup_path = backup_path
        self.target_path = target_path
        self.signals = signals

    def run(self):
        start_time = time.time()
        try:
            if not os.path.exists(self.backup_path):
                raise FileNotFoundError(f"Backup file not found: {self.backup_path}")
            
            shutil.copy2(self.backup_path, self.target_path)
            
            time_taken = time.time() - start_time
            msg = f"Database restored successfully from {os.path.basename(self.backup_path)}"
            emit_process_finished(self.signals, self.process_id, msg, time_taken, 0)
        except Exception as e:
            emit_process_error(self.signals, self.process_id, str(e))



# 3. RunnableQuery (Existing Query Worker)
class RunnableQuery(QRunnable):
    def __init__(self, conn_data, query, signals):
        super().__init__()
        self.conn_data = conn_data
        self.query = query
        self.signals = signals
        self._is_cancelled = False
        self._conn = None
        self._child_process = None
        self._conn_lock = threading.Lock()
        self._pooled_pg_conn_data = None
        self._restore_pg_autocommit = None
        self._pg_session_dirty = False

    def cancel(self):
        self._is_cancelled = True
        with self._conn_lock:
            proc = self._child_process
            conn = self._conn
        if proc and proc.is_alive():
            try:
                proc.terminate()
            except Exception:
                pass
        if conn:
            try:
                # Try to interrupt the database operation if possible
                if hasattr(conn, "interrupt"): # SQLite / DuckDB
                    conn.interrupt()
                elif hasattr(conn, "cancel"): # psycopg2 / oracledb
                    conn.cancel()
            except Exception:
                pass

    def _release_conn(self, conn):
        pooled_pg_data = self._pooled_pg_conn_data
        restore_autocommit = self._restore_pg_autocommit
        session_dirty = self._pg_session_dirty
        self._pooled_pg_conn_data = None
        self._restore_pg_autocommit = None
        self._pg_session_dirty = False
        if conn is None:
            return
        if pooled_pg_data is not None:
            if session_dirty:
                # Close dirty connections so session-level state (SET, temp tables, etc.)
                # cannot leak to other pooled callers, then return to free the pool slot.
                try:
                    conn.close()
                except Exception:
                    pass
            elif restore_autocommit is not None:
                try:
                    conn.autocommit = restore_autocommit
                except Exception:
                    pass
            try:
                db.return_pooled_postgres_connection(pooled_pg_data, conn=conn)
            except Exception:
                try:
                    conn.close()
                except Exception:
                    pass
            return
        try:
            conn.close()
        except Exception:
            pass

    def _set_conn(self, conn, missing_msg: str):
        if self._is_cancelled:
            if conn is not None:
                self._release_conn(conn)
            return None
        if not conn:
            raise ConnectionError(missing_msg)
        with self._conn_lock:
            self._conn = conn
        return conn

    def _try_native_uds_execution(self, target_sources):
        """Execute a plain single-source live UDP query via its native pooled driver."""
        prepared = _prepare_native_uds_query(self.query, target_sources)
        if prepared is None:
            return None
        native_code, native_sql, source = prepared
        conn = None
        cursor = None
        try:
            if native_code == "POSTGRES":
                conn = db.get_pooled_postgres_connection(
                    source, application_name="Universal SQL Client (UDP)"
                )
                if conn is not None:
                    self._pooled_pg_conn_data = source
            elif native_code == "SQLITE":
                db_path = source.get("db_path") or source.get("file_path")
                if not db_path:
                    return None
                conn = db.create_sqlite_connection(db_path)
            else:
                conn = db.get_pooled_oracle_connection(
                    conn_data=_normalize_udp_oracle_source(source)
                )
            if not conn:
                self._pooled_pg_conn_data = None
                return None
            if not self._set_conn(conn, "Failed to connect to UDP workspace"):
                return None
            if native_code == "POSTGRES":
                try:
                    if getattr(conn, "autocommit", None) is False and getattr(conn, "status", None) == _PG_STATUS_READY:
                        self._restore_pg_autocommit = False
                        conn.autocommit = True
                except Exception:
                    self._restore_pg_autocommit = None
            cursor = conn.cursor()
            if native_code in ("ORACLE", "ORACLE_DB"):
                db.execute_oracle_script(
                    cursor, conn, source, native_sql, enable_dbms=False
                )
            else:
                cursor.execute(native_sql)
            return conn, cursor, native_code, source, native_sql
        except Exception as exc:
            if native_code in ("ORACLE", "ORACLE_DB"):
                logger.warning("Native UDP Oracle execution failed; falling back: %s", exc)
            else:
                logger.debug("Native UDP execution failed; falling back to DuckDB: %s", exc)
            if cursor is not None:
                try:
                    cursor.close()
                except Exception:
                    pass
            with self._conn_lock:
                if self._conn is conn:
                    self._conn = None
            if conn is not None:
                try:
                    conn.rollback()
                except Exception:
                    pass
                self._release_conn(conn)
            if self._is_cancelled:
                raise
            return None

    def run(self):
        with self._conn_lock:
            self._conn = None
            self._pooled_pg_conn_data = None
            self._restore_pg_autocommit = None
            self._pg_session_dirty = False
        cursor = None
        start_time = time.time()

        try:
            if self._is_cancelled:
                return
            if not isinstance(self.conn_data, dict) or not self.conn_data:
                raise ConnectionError("Incomplete connection information.")

            code = (self.conn_data.get("code") or "").upper()
            if not code:
                if "host" in self.conn_data:
                    code = "POSTGRES"
                elif "db_path" in self.conn_data:
                    code = "SQLITE"
            elif code in ("POSTGRESQL", "PGSQL"):
                code = "POSTGRES"

            is_oracle = code in ("ORACLE", "ORACLE_DB")
            metadata_code = code
            metadata_conn_data = self.conn_data
            metadata_query = self.query
            enable_dbms = bool(self.conn_data.get("enable_dbms_output", True)) if isinstance(self.conn_data, dict) else True
            should_handle_dbms = False
            is_oracle_explain = False
            oracle_explain_json = None
            oracle_dml_rows = None
            oracle_script_output = None
            oracle_implicit_rows = None
            oracle_implicit_desc = None
            udp_used_fallback = False
            target_sources = []
            on_dbms_chunk = (
                (lambda chunk: self.signals.dbms_chunk.emit(chunk))
                if hasattr(self.signals, "dbms_chunk")
                else None
            )
            # DB Execution
            if code == "CSV":
                if not self._set_conn(db.create_csv_connection(self.conn_data), "Failed to connect to CSV data source"):
                    return
                cursor = self._conn.cursor()
                cursor.execute(self.query)
            elif code in ("EXCEL", "XLSX"):
                if not self._set_conn(db.create_excel_connection(self.conn_data), "Failed to connect to Excel data source"):
                    return
                cursor = self._conn.cursor()
                cursor.execute(self.query)
            elif code == "UDP":
                _sync_uds_servicenow_sources(self.conn_data, self.query)
                if self._is_cancelled:
                    return
                target_sources = _resolve_uds_sources_for_query(self.conn_data, self.query)
                native = None
                if not self._is_cancelled:
                    native = self._try_native_uds_execution(target_sources)
                if self._is_cancelled:
                    return
                if native is not None:
                    conn, cursor, metadata_code, metadata_conn_data, metadata_query = native
                else:
                    if not self._set_conn(
                        db.create_uds_connection(
                            self.conn_data,
                            data_sources=target_sources,
                            query=self.query,
                        ),
                        "Failed to connect to UDP workspace",
                    ):
                        return
                    cursor = self._conn.cursor()
                    exec_query = (
                        _rewrite_single_pg_uds_query(self.query, target_sources)
                        or _rewrite_multi_source_pg_uds_query(self.query, target_sources)
                    )
                    query_to_run = exec_query or self.query
                    try:
                        cursor.execute(query_to_run)
                    except Exception as udp_exc:
                        if self._is_cancelled:
                            raise
                        if _is_udp_unsupported_oracle_type_error(udp_exc):
                            rewritten_sql, skipped_cols = _rewrite_udp_oracle_select_star(
                                self.query, target_sources, self.conn_data
                            )
                            if rewritten_sql:
                                cursor.execute(rewritten_sql)
                                udp_used_fallback = True
                                skipped_text = ", ".join(skipped_cols)
                                oracle_script_output = (
                                    f"Skipped unsupported Oracle column(s) in Unified Data Plane (UDP): "
                                    f"{skipped_text}. Run this query on the direct Oracle connection to view them."
                                )
                            else:
                                raise ValueError(
                                    _format_udp_unsupported_oracle_error(udp_exc)
                                ) from udp_exc
                        elif exec_query:
                            cursor.execute(self.query)
                        else:
                            raise
            elif code == "SERVICENOW":
                _ensure_servicenow_tables_synced(
                    self.conn_data,
                    _extract_servicenow_table_names(self.query),
                    force_resync=bool(self.conn_data.get("force_servicenow_resync")),
                )
                if self._is_cancelled:
                    return
                if not self._set_conn(db.create_servicenow_connection(self.conn_data), "Failed to connect to ServiceNow data store"):
                    return
                cursor = self._conn.cursor()
                cursor.execute(self.query)
            elif code == "SQLITE":
                db_path = self.conn_data.get("db_path")
                if not db_path:
                    raise ValueError("SQLite database path missing.")
                if not self._set_conn(db.create_sqlite_connection(db_path), "Failed to connect to SQLite database"):
                    return
                
                cursor = self._conn.cursor()
                
                # Use sqlglot tokenizer for query splitting with fallback for large/unusual queries
                try:
                    statements = split_sql_statements(self.query, dialect="sqlite")
                except Exception:
                    statements = [self.query]
                
                if not statements:
                    statements = [self.query]

                for stmt in statements:
                    if self._is_cancelled:
                        return
                    if stmt.strip():
                        cursor.execute(stmt)
            elif code == "POSTGRES":
                # Label this connection as a worksheet session
                db_name = self.conn_data.get("database", "postgres")
                app_name = f"Universal SQL Client (Worksheet) - {db_name}"
                pg_conn = db.get_pooled_postgres_connection(self.conn_data, application_name=app_name)
                if pg_conn is not None:
                    self._pooled_pg_conn_data = self.conn_data
                    self._pg_session_dirty = _is_pg_session_mutating_query(self.query)
                if not self._set_conn(
                    pg_conn,
                    "Failed to connect to PostgreSQL database",
                ):
                    return
                cursor = self._conn.cursor()
                cursor.execute(self.query)
            elif is_oracle:
                if not self._set_conn(
                    db.get_pooled_oracle_connection(conn_data=self.conn_data),
                    "Failed to connect to Oracle database",
                ):
                    return
                cursor = self._conn.cursor()

                from db.engines.oracle_utils import is_oracle_explain_query, execute_oracle_explain
                is_expl, is_anlz, clean_expl_sql = is_oracle_explain_query(self.query)
                if is_expl:
                    results, columns, column_specs, oracle_explain_json, expl_elapsed = execute_oracle_explain(
                        cursor, self._conn, clean_expl_sql, is_analyze=is_anlz
                    )
                    row_count = len(results)
                    is_returning_results = True
                    elapsed_time = expl_elapsed
                    is_oracle_explain = True
                else:
                    (
                        should_handle_dbms,
                        oracle_dml_rows,
                        oracle_script_output,
                        oracle_implicit_rows,
                        oracle_implicit_desc,
                    ) = db.execute_oracle_script(
                        cursor,
                        self._conn,
                        self.conn_data,
                        self.query,
                        enable_dbms=enable_dbms,
                        on_chunk=on_dbms_chunk,
                    )
            elif code == 'SALESFORCE':
                _ensure_salesforce_tables_synced(
                    self.conn_data,
                    _extract_salesforce_table_names(self.query),
                    force_resync=bool(self.conn_data.get("force_salesforce_resync")),
                )
                if not self._set_conn(db.create_salesforce_connection(self.conn_data), "Failed to connect to Salesforce DuckDB"):
                    return
                cursor = self._conn.cursor()
                cursor.execute(self.query)
            else:
                if self.conn_data.get("db_path"):
                    if not self._set_conn(db.create_sqlite_connection(self.conn_data["db_path"]), "Failed to connect to SQLite database"):
                        return
                    cursor = self._conn.cursor()
                    cursor.execute(self.query)
                else:
                    raise ValueError(f"Unsupported database type: {code}")

            if self._is_cancelled:
                return

            # Handle Results FIRST so the active cursor result set is read before any other call
            if not is_oracle_explain:
                active_desc = cursor.description or oracle_implicit_desc
                if cursor.description:
                    try:
                        results = _fetch_cursor_rows(cursor, cancel_check=lambda: self._is_cancelled)
                    except Exception as fetch_exc:
                        if (
                            not self._is_cancelled
                            and code == "UDP"
                            and metadata_code == "UDP"
                            and not udp_used_fallback
                            and _is_udp_unsupported_oracle_type_error(fetch_exc)
                        ):
                            rewritten_sql, skipped_cols = _rewrite_udp_oracle_select_star(
                                self.query, target_sources, self.conn_data
                            )
                            if rewritten_sql:
                                cursor.execute(rewritten_sql)
                                active_desc = cursor.description
                                results = _fetch_cursor_rows(cursor, cancel_check=lambda: self._is_cancelled)
                                skipped_text = ", ".join(skipped_cols)
                                oracle_script_output = (
                                    f"Skipped unsupported Oracle column(s) in Unified Data Plane (UDP): "
                                    f"{skipped_text}. Run this query on the direct Oracle connection to view them."
                                )
                            else:
                                raise ValueError(
                                    _format_udp_unsupported_oracle_error(fetch_exc)
                                ) from fetch_exc
                        else:
                            raise
                else:
                    results = oracle_implicit_rows or []
                if self._is_cancelled:
                    return
                if metadata_code in ("ORACLE", "ORACLE_DB") and results:
                    from db.engines.oracle_utils import materialize_oracle_lobs
                    results = materialize_oracle_lobs(results)
                columns = []
                column_specs = []
                if active_desc:
                    columns, column_specs = resolve_column_specs(
                        metadata_code,
                        self._conn,
                        metadata_conn_data,
                        metadata_query,
                        active_desc,
                    )
                if active_desc:
                    row_count = len(results)
                elif oracle_dml_rows is not None:
                    row_count = oracle_dml_rows
                else:
                    row_count = cursor.rowcount if hasattr(cursor, 'rowcount') else 0
                is_returning_results = bool(columns)

            dbms_output = None
            if should_handle_dbms and cursor:
                dbms_output = db.fetch_dbms_output(cursor, on_chunk=on_dbms_chunk)
            if oracle_script_output:
                dbms_output = f"{oracle_script_output}\n{dbms_output}" if dbms_output else oracle_script_output

            elapsed_time = time.time() - start_time
            
            if self._conn and metadata_code in ("POSTGRES", "ORACLE", "ORACLE_DB"):
                self._conn.commit()

            conn_payload = dict(self.conn_data) if isinstance(self.conn_data, dict) else {}
            conn_payload.pop("force_servicenow_resync", None)
            if is_oracle_explain:
                conn_payload["is_explain"] = True
                if oracle_explain_json:
                    conn_payload["explain_json"] = oracle_explain_json
                conn_payload["table_writability"] = {
                    "is_writable": False,
                    "reason": "Execution plans cannot be edited directly",
                    "reason_code": "explain",
                }
            elif code in ("SERVICENOW", "SALESFORCE", "CSV", "EXCEL", "XLSX", "UDP"):
                if code == "SERVICENOW":
                    reason = "ServiceNow results cannot be modified through the result grid"
                    reason_code = "servicenow"
                elif code == "SALESFORCE":
                    reason = "Salesforce results cannot be modified through the result grid"
                    reason_code = "salesforce"
                elif code == "UDP":
                    reason = "Unified Data Plane (UDP) connections do not support inline editing"
                    reason_code = "udp"
                elif code in ("EXCEL", "XLSX"):
                    reason = "Excel data source is a static file snapshot"
                    reason_code = "excel"
                else:
                    reason = "CSV data source is a static file snapshot"
                    reason_code = "csv"
                conn_payload["table_writability"] = {
                    "is_writable": False,
                    "reason": reason,
                    "reason_code": reason_code,
                }
            elif is_returning_results:
                table_ctx = resolve_writable_table_context(self.query)
                if table_ctx:
                    conn_payload["table_writability"] = resolve_object_writability(
                        table_ctx.get("schema_name"),
                        table_ctx.get("real_table_name"),
                        code,
                        self._conn,
                    )
                else:
                    conn_payload["table_writability"] = {
                        "is_writable": False,
                        "reason": "Complex queries (with JOINs, CTEs, or functions) cannot be edited directly",
                        "reason_code": "complex_query",
                    }
            if metadata_code == "POSTGRES" and self._conn and getattr(self._conn, "notices", None):
                conn_payload["pg_notices"] = list(self._conn.notices)
            if dbms_output:
                conn_payload["dbms_output"] = dbms_output
            if is_oracle and cursor:
                ddl_target = db.parse_oracle_ddl_target(self.query)
                if ddl_target:
                    obj_type, obj_name = ddl_target
                    compiler_errors = db.fetch_oracle_compiler_errors(cursor, obj_name, obj_type)
                    if compiler_errors:
                        conn_payload["compiler_errors"] = compiler_errors
            emit_query_finished(
                self.signals,
                conn_payload,
                self.query,
                results,
                columns,
                column_specs,
                row_count,
                elapsed_time,
                is_returning_results,
            )


        except Exception as e:
            if not self._is_cancelled:
                dbms_output = None
                if 'should_handle_dbms' in locals() and should_handle_dbms and cursor:
                    dbms_output = db.fetch_dbms_output(cursor)
                if self._conn:
                    try:
                        self._conn.rollback()
                    except Exception:
                        pass
                elapsed_time = time.time() - start_time if 'start_time' in locals() else 0
                conn_payload = dict(self.conn_data) if isinstance(self.conn_data, dict) else {}
                conn_payload.pop("force_servicenow_resync", None)
                if dbms_output:
                    conn_payload["dbms_output"] = dbms_output
                if 'is_oracle' in locals() and is_oracle and cursor:
                    ddl_target = db.parse_oracle_ddl_target(self.query)
                    obj_name = ddl_target[1] if ddl_target else None
                    obj_type = ddl_target[0] if ddl_target else None
                    compiler_errors = db.fetch_oracle_compiler_errors(cursor, obj_name, obj_type)
                    if compiler_errors:
                        conn_payload["compiler_errors"] = compiler_errors
                emit_query_error(self.signals, conn_payload, self.query, 0, elapsed_time, str(e))

        finally:
            with self._conn_lock:
                proc = self._child_process
                self._child_process = None
                conn = self._conn
                self._conn = None
            if proc:
                try:
                    if proc.is_alive():
                        proc.terminate()
                except Exception:
                    pass
            if cursor:
                try:
                    cursor.close()
                except Exception:
                    pass
            if conn:
                self._release_conn(conn)


# 4. RunnableTransactionQuery (Manual transaction mode)

class RunnableTransactionQuery(QRunnable):
    """
    Executes a query on an *already-open* transaction connection.

    Unlike RunnableQuery this worker:
    - Does NOT open or close the connection.
    - Does NOT commit.
    - Leaves the transaction open so the user can accumulate statements
      and commit/rollback when ready (industry-standard behaviour used
      by DBeaver, DataGrip, pgAdmin, SQL Developer).

    The connection is owned by a TransactionSession stored on the tab;
    the WorksheetManager is responsible for calling commit/rollback.
    """

    def __init__(self, session, conn_data: dict, query: str, signals) -> None:
        super().__init__()
        self._session = session
        self._conn = session.connection
        self._conn_data = conn_data
        self._query = query
        self.signals = signals
        self._is_cancelled = False
        self._conn_lock = threading.Lock()

    def cancel(self) -> None:
        self._is_cancelled = True
        with self._conn_lock:
            conn = self._conn
        if conn is None:
            return
        try:
            if hasattr(conn, "cancel"):
                conn.cancel()
            elif hasattr(conn, "interrupt"):
                conn.interrupt()
        except Exception:
            pass

    def run(self) -> None:
        cursor = None
        start_time = time.time()

        try:
            code = (self._conn_data.get("code") or "").upper()

            cursor = self._conn.cursor()

            is_oracle = code in ("ORACLE", "ORACLE_DB")
            enable_dbms = bool(self._conn_data.get("enable_dbms_output", True)) if isinstance(self._conn_data, dict) else True
            should_handle_dbms = False

            is_oracle_explain = False
            oracle_explain_json = None
            oracle_dml_rows = None
            oracle_script_output = None
            oracle_implicit_rows = None
            oracle_implicit_desc = None
            on_dbms_chunk = (
                (lambda chunk: self.signals.dbms_chunk.emit(chunk))
                if hasattr(self.signals, "dbms_chunk")
                else None
            )
            if is_oracle:
                from db.engines.oracle_utils import is_oracle_explain_query, execute_oracle_explain
                is_expl, is_anlz, clean_expl_sql = is_oracle_explain_query(self._query)
                if is_expl:
                    results, columns, column_specs, oracle_explain_json, expl_elapsed = execute_oracle_explain(
                        cursor, self._conn, clean_expl_sql, is_analyze=is_anlz
                    )
                    row_count = len(results)
                    is_returning_results = True
                    elapsed_time = expl_elapsed
                    is_oracle_explain = True
                else:
                    (
                        should_handle_dbms,
                        oracle_dml_rows,
                        oracle_script_output,
                        oracle_implicit_rows,
                        oracle_implicit_desc,
                    ) = db.execute_oracle_script(
                        cursor,
                        self._conn,
                        self._conn_data,
                        self._query,
                        enable_dbms=enable_dbms,
                        on_chunk=on_dbms_chunk,
                    )
            else:
                cursor.execute(self._query)

            if self._is_cancelled:
                return

            if not is_oracle_explain:
                active_desc = cursor.description or oracle_implicit_desc
                results = (
                    _fetch_cursor_rows(cursor, cancel_check=lambda: self._is_cancelled)
                    if cursor.description
                    else (oracle_implicit_rows or [])
                )
                if self._is_cancelled:
                    return
                if is_oracle and results:
                    from db.engines.oracle_utils import materialize_oracle_lobs
                    results = materialize_oracle_lobs(results)
            columns: list = []
            column_specs: list = []
            active_desc = cursor.description or oracle_implicit_desc
            if active_desc:
                columns, column_specs = resolve_column_specs(
                    code,
                    self._conn,
                    self._conn_data,
                    self._query,
                    active_desc,
                )
            if active_desc:
                row_count = len(results)
            elif oracle_dml_rows is not None:
                row_count = oracle_dml_rows
            else:
                row_count = cursor.rowcount if hasattr(cursor, "rowcount") else 0
            is_returning_results = bool(columns)
            elapsed_time = time.time() - start_time

            dbms_output = None
            if should_handle_dbms and cursor:
                dbms_output = db.fetch_dbms_output(cursor, on_chunk=on_dbms_chunk)
            if oracle_script_output:
                dbms_output = f"{oracle_script_output}\n{dbms_output}" if dbms_output else oracle_script_output
            
            if not is_returning_results:
                if hasattr(self._session, "has_pending_changes"):
                    self._session.has_pending_changes = True

            conn_payload = dict(self._conn_data) if isinstance(self._conn_data, dict) else {}
            if is_oracle_explain:
                conn_payload["is_explain"] = True
                if oracle_explain_json:
                    conn_payload["explain_json"] = oracle_explain_json
                conn_payload["table_writability"] = {
                    "is_writable": False,
                    "reason": "Execution plans cannot be edited directly",
                    "reason_code": "explain",
                }
            elif code == "UDP":
                conn_payload["table_writability"] = {
                    "is_writable": False,
                    "reason": "Unified Data Plane (UDP) connections do not support inline editing",
                    "reason_code": "udp",
                }
            elif is_returning_results:
                table_ctx = resolve_writable_table_context(self._query)
                if table_ctx:
                    conn_payload["table_writability"] = resolve_object_writability(
                        table_ctx.get("schema_name"),
                        table_ctx.get("real_table_name"),
                        code,
                        self._conn,
                    )
                else:
                    conn_payload["table_writability"] = {
                        "is_writable": False,
                        "reason": "Complex queries (with JOINs, CTEs, or functions) cannot be edited directly",
                        "reason_code": "complex_query",
                    }
            if code == "POSTGRES" and self._conn and getattr(self._conn, "notices", None):
                conn_payload["pg_notices"] = list(self._conn.notices)
            if dbms_output:
                conn_payload["dbms_output"] = dbms_output
            if is_oracle and cursor:
                ddl_target = db.parse_oracle_ddl_target(self._query)
                if ddl_target:
                    obj_type, obj_name = ddl_target
                    compiler_errors = db.fetch_oracle_compiler_errors(cursor, obj_name, obj_type)
                    if compiler_errors:
                        conn_payload["compiler_errors"] = compiler_errors
            emit_query_finished(
                self.signals,
                conn_payload,
                self._query,
                results,
                columns,
                column_specs,
                row_count,
                elapsed_time,
                is_returning_results,
            )

        except Exception as exc:
            if hasattr(self._session, "has_pending_changes"):
                self._session.has_pending_changes = True
            if not self._is_cancelled:
                dbms_output = None
                if 'should_handle_dbms' in locals() and should_handle_dbms and cursor:
                    dbms_output = db.fetch_dbms_output(cursor)
                elapsed_time = time.time() - start_time
                conn_payload = dict(self._conn_data) if isinstance(self._conn_data, dict) else {}
                if dbms_output:
                    conn_payload["dbms_output"] = dbms_output
                if 'is_oracle' in locals() and is_oracle and cursor:
                    ddl_target = db.parse_oracle_ddl_target(self._query)
                    obj_name = ddl_target[1] if ddl_target else None
                    obj_type = ddl_target[0] if ddl_target else None
                    compiler_errors = db.fetch_oracle_compiler_errors(cursor, obj_name, obj_type)
                    if compiler_errors:
                        conn_payload["compiler_errors"] = compiler_errors
                emit_query_error(
                    self.signals,
                    conn_payload,
                    self._query,
                    0,
                    elapsed_time,
                    str(exc),
                )
        finally:
            if cursor:
                try:
                    cursor.close()
                except Exception:
                    pass

class WorkerThread(QThread):
    """
    A generic worker thread for executing functions in the background
    and emitting the result or error when finished.
    """
    finished_signal = Signal(object, object)  # result, error

    def __init__(self, func, *args, **kwargs):
        super().__init__()
        self.func = func
        self.args = args
        self.kwargs = kwargs

    def run(self):
        try:
            result = self.func(*self.args, **self.kwargs)
            self.finished_signal.emit(result, None)
        except Exception as e:
            self.finished_signal.emit(None, e)
