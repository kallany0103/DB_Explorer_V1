import re

import sqlglot
from sqlglot import exp

from db.connectors import is_flat_file, is_oracle, is_postgres, normalize_connector_code
from db.engines.duckdb_manager import DuckDBManager
from db.inspection.query_context import resolve_writable_table_context
from db.engines.servicenow_metadata import fetch_servicenow_columns
from db.inspection.type_utils import normalize_type


PG_COMMON_OID_MAP = {
    16: "BOOL",
    20: "BIGINT",
    21: "SMALLINT",
    23: "INT",
    25: "TEXT",
    114: "JSON",
    700: "FLOAT4",
    701: "FLOAT8",
    1042: "CHAR",
    1043: "VARCHAR",
    1082: "DATE",
    1083: "TIME",
    1114: "TIMESTAMP",
    1184: "TIMESTAMPTZ",
    1266: "TIMETZ",
    1700: "DECIMAL",
    2950: "UUID",
    3802: "JSONB",
}

PG_OID_TYPE_CACHE = {}


def _description_value(desc, attr_name, index, default=None):
    if hasattr(desc, attr_name):
        value = getattr(desc, attr_name)
        return default if value is None else value
    if len(desc) > index:
        value = desc[index]
        return default if value is None else value
    return default


def _default_column_spec(name, data_type=""):
    return {
        "name": str(name),
        "data_type": str(data_type or ""),
        "pk": False,
        "fk": False,
        "nullable": None,
        "read_only": False,
    }


def _normalize_postgres_type(type_name):
    return normalize_type(type_name) if type_name else ""


def _postgres_cache_key(conn_data):
    return (
        conn_data.get("host"),
        int(conn_data.get("port") or 5432),
        conn_data.get("database"),
    )


def _load_postgres_oid_cache(conn, conn_data):
    cache_key = _postgres_cache_key(conn_data)
    cached = PG_OID_TYPE_CACHE.get(cache_key)
    if cached is not None:
        return cached

    oid_cache = dict(PG_COMMON_OID_MAP)
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT oid, format_type(oid, NULL) FROM pg_type")
        for oid, type_name in cursor.fetchall():
            oid_cache[int(oid)] = _normalize_postgres_type(type_name)
    finally:
        cursor.close()

    PG_OID_TYPE_CACHE[cache_key] = oid_cache
    return oid_cache


def _postgres_fallback_type(desc, oid_cache):
    type_oid = int(_description_value(desc, "type_code", 1, 0) or 0)
    base_type = oid_cache.get(type_oid) or PG_COMMON_OID_MAP.get(type_oid, "")
    base_type = _normalize_postgres_type(base_type)
    precision = _description_value(desc, "precision", 4)
    scale = _description_value(desc, "scale", 5)

    if base_type in {"NUMERIC", "DECIMAL"} and precision is not None:
        if scale is not None:
            return f"{base_type}({precision},{scale})"
        return f"{base_type}({precision})"

    return base_type


def _resolve_postgres_column_specs(conn, conn_data, description):
    oid_cache = _load_postgres_oid_cache(conn, conn_data)
    specs = []
    requested_columns = []

    for result_index, desc in enumerate(description):
        column_name = _description_value(desc, "name", 0, "")
        spec = _default_column_spec(column_name, _postgres_fallback_type(desc, oid_cache))
        null_ok = _description_value(desc, "null_ok", 6)
        if null_ok is not None:
            spec["nullable"] = bool(null_ok)
        specs.append(spec)

        table_oid = int(_description_value(desc, "table_oid", 7, 0) or 0)
        column_index = int(_description_value(desc, "table_column", 8, 0) or 0)
        if table_oid and column_index:
            requested_columns.append((result_index, table_oid, column_index))
        else:
            spec["read_only"] = True

    if not requested_columns:
        return specs

    metadata_cursor = conn.cursor()
    try:
        values_clause = ", ".join(
            metadata_cursor.mogrify("(%s, %s, %s)", values).decode("utf-8")
            for values in requested_columns
        )
        server_version = getattr(conn, "server_version", 0) or 0
        gen_col_clause = (
            "COALESCE(a.attgenerated, '') <> '' AS is_generated"
            if server_version == 0 or server_version >= 120000
            else "FALSE AS is_generated"
        )
        try:
            metadata_cursor.execute(
                f"""
                WITH requested_cols(result_index, table_oid, column_index) AS (
                    VALUES {values_clause}
                )
                SELECT
                    rc.result_index,
                    UPPER(format_type(a.atttypid, a.atttypmod)) AS data_type,
                    a.attnotnull,
                    EXISTS (
                        SELECT 1
                        FROM pg_constraint c
                        WHERE c.conrelid = rc.table_oid::oid
                          AND c.contype = 'p'
                          AND a.attnum = ANY(c.conkey)
                    ) AS is_pk,
                    EXISTS (
                        SELECT 1
                        FROM pg_constraint c
                        WHERE c.conrelid = rc.table_oid::oid
                          AND c.contype = 'f'
                          AND a.attnum = ANY(c.conkey)
                    ) AS is_fk,
                    {gen_col_clause}
                FROM requested_cols rc
                JOIN pg_attribute a
                  ON a.attrelid = rc.table_oid::oid
                 AND a.attnum = rc.column_index::int2
                WHERE NOT a.attisdropped
                """
            )
        except Exception:
            return specs

        for result_index, data_type, attnotnull, is_pk, is_fk, is_generated in metadata_cursor.fetchall():
            if 0 <= result_index < len(specs):
                specs[result_index].update({
                    "data_type": _normalize_postgres_type(data_type),
                    "pk": bool(is_pk),
                    "fk": bool(is_fk),
                    "nullable": not bool(attnotnull),
                    "read_only": bool(is_generated),
                })
    finally:
        metadata_cursor.close()

    return specs


def _resolve_sqlite_table_info(cursor, table_name):
    escaped_table_name = str(table_name or "").replace('"', '""')
    try:
        cursor.execute(f'PRAGMA table_xinfo("{escaped_table_name}")')
    except Exception:
        cursor.execute(f'PRAGMA table_info("{escaped_table_name}")')
    return cursor.fetchall()


def _resolve_sqlite_column_specs(conn, query, description):
    specs = [_default_column_spec(desc[0]) for desc in description]
    table_context = resolve_writable_table_context(query)
    if not table_context:
        return specs
    table_name = table_context["real_table_name"]

    cursor = conn.cursor()
    try:
        table_rows = _resolve_sqlite_table_info(cursor, table_name)
        table_columns = {str(row[1]).lower(): row for row in table_rows if len(row) >= 6}
        escaped_table_name = table_name.replace('"', '""')
        cursor.execute(f'PRAGMA foreign_key_list("{escaped_table_name}")')
        fk_columns = {str(row[3]).lower() for row in cursor.fetchall() if len(row) > 3}

        for index, spec in enumerate(specs):
            row = table_columns.get(spec["name"].lower())
            if not row:
                spec["read_only"] = True
                continue

            is_generated = len(row) >= 7 and row[6] in (2, 3)
            specs[index].update({
                "data_type": normalize_type(row[2]),
                "pk": bool(row[5]),
                "fk": spec["name"].lower() in fk_columns,
                "nullable": not bool(row[3]),
                "read_only": bool(is_generated),
            })
    finally:
        cursor.close()

    return specs


def _resolve_oracle_column_specs(conn, query, description):
    from db.inspection.query_describe import _format_oracle_type
    from db.inspection.query_context import resolve_writable_table_context

    specs = []
    for desc in description:
        col_name = _description_value(desc, "name", 0, "")
        data_type = _format_oracle_type(desc)
        null_ok = _description_value(desc, "null_ok", 6)
        spec = _default_column_spec(col_name, data_type)
        if null_ok is not None:
            spec["nullable"] = bool(null_ok)
        spec["read_only"] = False
        specs.append(spec)

    table_context = resolve_writable_table_context(query)
    if not table_context:
        for spec in specs:
            spec["read_only"] = True
        return specs

    table_name = table_context.get("real_table_name")
    schema_name = table_context.get("schema_name")
    if not table_name:
        return specs

    table_upper = str(table_name).upper()
    owner_upper = str(schema_name).upper() if schema_name else None

    if conn is not None:
        try:
            cursor = conn.cursor()
            try:
                # 1. Primary Keys
                if owner_upper:
                    cursor.execute(
                        """
                        SELECT cols.COLUMN_NAME
                        FROM ALL_CONSTRAINTS cons
                        JOIN ALL_CONS_COLUMNS cols
                          ON cons.OWNER = cols.OWNER
                         AND cons.CONSTRAINT_NAME = cols.CONSTRAINT_NAME
                        WHERE cons.CONSTRAINT_TYPE = 'P'
                          AND cons.OWNER = :owner
                          AND (cons.TABLE_NAME = :tbl OR cons.TABLE_NAME = :tbl_raw)
                        """,
                        {"owner": owner_upper, "tbl": table_upper, "tbl_raw": table_name},
                    )
                else:
                    cursor.execute(
                        """
                        SELECT cols.COLUMN_NAME
                        FROM USER_CONSTRAINTS cons
                        JOIN USER_CONS_COLUMNS cols
                          ON cons.CONSTRAINT_NAME = cols.CONSTRAINT_NAME
                        WHERE cons.CONSTRAINT_TYPE = 'P'
                          AND (cons.TABLE_NAME = :tbl OR cons.TABLE_NAME = :tbl_raw)
                        """,
                        {"tbl": table_upper, "tbl_raw": table_name},
                    )
                pk_cols = {str(row[0]).upper() for row in cursor.fetchall() if row and row[0]}

                # 2. Foreign Keys
                if owner_upper:
                    cursor.execute(
                        """
                        SELECT cols.COLUMN_NAME
                        FROM ALL_CONSTRAINTS cons
                        JOIN ALL_CONS_COLUMNS cols
                          ON cons.OWNER = cols.OWNER
                         AND cons.CONSTRAINT_NAME = cols.CONSTRAINT_NAME
                        WHERE cons.CONSTRAINT_TYPE = 'R'
                          AND cons.OWNER = :owner
                          AND (cons.TABLE_NAME = :tbl OR cons.TABLE_NAME = :tbl_raw)
                        """,
                        {"owner": owner_upper, "tbl": table_upper, "tbl_raw": table_name},
                    )
                else:
                    cursor.execute(
                        """
                        SELECT cols.COLUMN_NAME
                        FROM USER_CONSTRAINTS cons
                        JOIN USER_CONS_COLUMNS cols
                          ON cons.CONSTRAINT_NAME = cols.CONSTRAINT_NAME
                        WHERE cons.CONSTRAINT_TYPE = 'R'
                          AND (cons.TABLE_NAME = :tbl OR cons.TABLE_NAME = :tbl_raw)
                        """,
                        {"tbl": table_upper, "tbl_raw": table_name},
                    )
                fk_cols = {str(row[0]).upper() for row in cursor.fetchall() if row and row[0]}

                # 3. Table Columns (check existence, virtual, hidden)
                table_cols = set()
                virtual_cols = set()
                try:
                    if owner_upper:
                        cursor.execute(
                            """
                            SELECT COLUMN_NAME, VIRTUAL_COLUMN, HIDDEN_COLUMN
                            FROM ALL_TAB_COLS
                            WHERE OWNER = :owner
                              AND (TABLE_NAME = :tbl OR TABLE_NAME = :tbl_raw)
                            """,
                            {"owner": owner_upper, "tbl": table_upper, "tbl_raw": table_name},
                        )
                    else:
                        cursor.execute(
                            """
                            SELECT COLUMN_NAME, VIRTUAL_COLUMN, HIDDEN_COLUMN
                            FROM USER_TAB_COLS
                            WHERE TABLE_NAME = :tbl OR TABLE_NAME = :tbl_raw
                            """,
                            {"tbl": table_upper, "tbl_raw": table_name},
                        )
                    for r in cursor.fetchall():
                        if r and r[0]:
                            col_u = str(r[0]).upper()
                            table_cols.add(col_u)
                            is_virt = len(r) > 1 and str(r[1]).upper() == "YES"
                            is_hid = len(r) > 2 and str(r[2]).upper() == "YES"
                            if is_virt or is_hid:
                                virtual_cols.add(col_u)
                except Exception:
                    pass

                for spec in specs:
                    cname = spec["name"].upper()
                    if table_cols and cname not in table_cols:
                        spec["read_only"] = True
                    elif cname in virtual_cols:
                        spec["read_only"] = True
                    if cname in pk_cols:
                        spec["pk"] = True
                    if cname in fk_cols:
                        spec["fk"] = True
            finally:
                cursor.close()
        except Exception:
            pass

    return specs


_UDS_ORACLE_COL_CACHE: dict[tuple, dict[str, tuple[str, bool, bool]]] = {}


def _resolve_uds_oracle_col_map(conn, conn_data, query):
    """Return ``{COL_UPPER: (oracle_type, is_pk, not_null)}`` for UDS Oracle tables in *query*."""
    if conn is None or not isinstance(conn_data, dict) or not query:
        return {}

    conn_id = conn_data.get("id")
    sources = DuckDBManager.get_uds_data_sources(conn_data)
    ora_by_alias: dict[str, dict] = {}
    for ds in sources or []:
        stype = (ds.get("source_type") or ds.get("db_type") or "").upper()
        sync_mode = (ds.get("sync_mode") or "live").lower()
        if stype in ("ORACLE", "ORACLE_DB") and sync_mode != "cached":
            alias = DuckDBManager.sanitize_alias(
                ds.get("alias") or ds.get("short_name") or ds.get("source_name") or ds.get("name") or ""
            )
            if alias:
                ora_by_alias[alias.lower()] = ds
    if not ora_by_alias:
        return {}

    try:
        parsed = sqlglot.parse(query, read="duckdb")
    except Exception:
        return {}

    col_map: dict[str, tuple[str, bool, bool]] = {}
    for stmt in parsed or []:
        if stmt is None:
            continue
        for tbl in stmt.find_all(exp.Table):
            t_name = (tbl.name or "").strip()
            s_name = (tbl.db or "").strip()
            c_name = (tbl.catalog or "").strip()
            if not t_name:
                continue
            ds = ora_by_alias.get(c_name.lower()) if c_name else None
            if ds is None and not c_name and s_name:
                ds = ora_by_alias.get(s_name.lower())
                if ds is not None:
                    s_name = str(ds.get("schema_name") or ds.get("user") or "").strip()
            if ds is None:
                continue
            if not s_name:
                s_name = str(ds.get("schema_name") or ds.get("user") or "").strip()
            if not s_name:
                continue

            alias = DuckDBManager.sanitize_alias(
                ds.get("alias") or ds.get("short_name") or ds.get("source_name") or ds.get("name") or ""
            )
            cache_key = (conn_id, alias.lower(), s_name.upper(), t_name.upper())
            cached = _UDS_ORACLE_COL_CACHE.get(cache_key)
            if cached is None:
                qual = f'"{alias}"."{s_name}"."{t_name}"'
                try:
                    rows = DuckDBManager.describe_uds_oracle_table(ds, s_name, t_name)
                    if not rows:
                        rows = DuckDBManager.describe_uds_table(conn, ds, s_name, t_name, qual)
                    cached = {
                        str(r[0]).upper(): (str(r[1] or ""), bool(r[2]), bool(r[3]))
                        for r in (rows or [])
                        if r and r[0]
                    }
                    if cached:
                        _UDS_ORACLE_COL_CACHE[cache_key] = cached
                except Exception:
                    cached = {}
            for k, v in (cached or {}).items():
                col_map.setdefault(k, v)
    return col_map


def _resolve_duckdb_column_specs(description, conn=None, conn_data=None, query=None):
    ora_cols = _resolve_uds_oracle_col_map(conn, conn_data, query)
    specs = []
    for desc in description:
        name = _description_value(desc, "name", 0, "")
        raw_type = _description_value(desc, "type_code", 1, "")
        dtype = normalize_type(str(raw_type)) if raw_type else ""
        spec = _default_column_spec(name, dtype)
        ora_meta = ora_cols.get(str(name).upper())
        if ora_meta and ora_meta[0]:
            spec["data_type"] = normalize_type(ora_meta[0])
            spec["pk"] = ora_meta[1]
            spec["nullable"] = not ora_meta[2]
        spec["read_only"] = True
        specs.append(spec)
    return specs


_SERVICENOW_COL_CACHE = {}


def _resolve_servicenow_column_specs(conn_data, query, description):
    """Resolve real column types from ServiceNow sys_dictionary; leave blank if unknown."""
    col_meta_map = {}
    if isinstance(conn_data, dict) and conn_data.get("instance_url") and query:
        table_name = ""
        try:
            ctx = resolve_writable_table_context(query)
            if ctx and ctx.get("table_name"):
                table_name = ctx["table_name"]
        except Exception:
            pass

        if not table_name:
            m = re.search(r"\bFROM\s+(?:[A-Za-z0-9_]+\.)?([A-Za-z0-9_]+)\b", query, re.IGNORECASE)
            if m:
                table_name = m.group(1)

        if table_name:
            cache_key = (conn_data.get("instance_url", "").rstrip("/").lower(), table_name.lower())
            cached = _SERVICENOW_COL_CACHE.get(cache_key)
            if cached is None:
                try:
                    sn_cols = fetch_servicenow_columns(conn_data, table_name)
                    if sn_cols:
                        cached = {c["name"].lower(): c for c in sn_cols if c.get("name")}
                        _SERVICENOW_COL_CACHE[cache_key] = cached
                except Exception:
                    cached = None
            if cached:
                col_meta_map = cached

    specs = []
    for desc in description:
        name = _description_value(desc, "name", 0, "")
        meta = col_meta_map.get(name.lower())
        if meta:
            sn_type = meta.get("type") or ""
            dtype = normalize_type(sn_type) if sn_type else ""
            spec = _default_column_spec(name, dtype)
            spec["pk"] = bool(meta.get("pk", False))
            spec["fk"] = bool(meta.get("reference"))
        else:
            spec = _default_column_spec(name, "")
        spec["read_only"] = True
        specs.append(spec)
    return specs


_SALESFORCE_COL_CACHE: dict[tuple[str, str], dict[str, dict]] = {}


def _to_snake_lower(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def _resolve_salesforce_column_specs(conn_data, query, description):
    """Resolve real column types from Salesforce SObject describe metadata."""
    col_meta_map = {}
    if isinstance(conn_data, dict) and query:
        table_name = ""
        try:
            ctx = resolve_writable_table_context(query)
            if ctx and ctx.get("table_name"):
                table_name = ctx["table_name"]
        except Exception:
            pass

        if not table_name:
            m = re.search(
                r'\bFROM\s+(?:["`\[]?[A-Za-z0-9_]+["`\]]?\.)?("[^"]+"|[A-Za-z0-9_]+)',
                query,
                re.IGNORECASE,
            )
            if m:
                table_name = m.group(1).strip('"')

        if table_name:
            inst = (conn_data.get("instance_url") or conn_data.get("host") or "").rstrip("/").lower()
            cache_key = (inst, table_name.lower())
            cached = _SALESFORCE_COL_CACHE.get(cache_key)
            if cached is None:
                try:
                    from db.engines.salesforce_metadata import fetch_salesforce_columns

                    sf_cols = fetch_salesforce_columns(
                        instance_url=conn_data.get("instance_url") or conn_data.get("host") or "",
                        username=conn_data.get("username") or "",
                        password=conn_data.get("password") or "",
                        table_name=table_name,
                        security_token=conn_data.get("security_token") or "",
                        domain=conn_data.get("domain") or "login",
                        client_id=conn_data.get("client_id") or "",
                        client_secret=conn_data.get("client_secret") or "",
                    )
                    if sf_cols:
                        cached = {}
                        for c in sf_cols:
                            cname = c.get("name")
                            if not cname:
                                continue
                            cached[cname.lower()] = c
                            cached[_to_snake_lower(cname)] = c
                        _SALESFORCE_COL_CACHE[cache_key] = cached
                except Exception:
                    cached = None
            if cached:
                col_meta_map = cached

    specs = []
    for desc in description:
        name = _description_value(desc, "name", 0, "")
        meta = col_meta_map.get(name.lower())
        if meta:
            sf_type = meta.get("type") or ""
            dtype = normalize_type(sf_type) if sf_type else ""
            spec = _default_column_spec(name, dtype)
            spec["pk"] = bool(meta.get("pk", False) or name.lower() == "id")
            spec["fk"] = bool(meta.get("reference") or sf_type.lower() == "reference")
        else:
            spec = _default_column_spec(name, "")
        spec["read_only"] = True
        specs.append(spec)
    return specs


def resolve_column_specs(code, conn, conn_data, query, description):
    columns = [_description_value(desc, "name", 0, "") for desc in description]
    code_upper = normalize_connector_code(code)

    if is_postgres(code_upper):
        specs = _resolve_postgres_column_specs(conn, conn_data, description)
    elif code_upper == "SQLITE":
        specs = _resolve_sqlite_column_specs(conn, query, description)
    elif is_oracle(code_upper):
        specs = _resolve_oracle_column_specs(conn, query, description)
    elif code_upper == "SERVICENOW":
        specs = _resolve_servicenow_column_specs(conn_data, query, description)
    elif code_upper == "SALESFORCE":
        specs = _resolve_salesforce_column_specs(conn_data, query, description)
    elif code_upper == "UDP":
        specs = _resolve_duckdb_column_specs(description, conn=conn, conn_data=conn_data, query=query)
    elif is_flat_file(code_upper):
        specs = _resolve_duckdb_column_specs(description)
    else:
        specs = [_default_column_spec(name) for name in columns]
        for spec in specs:
            spec["read_only"] = True

    return columns, specs

