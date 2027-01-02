"""Salesforce ingestion into DuckDB using simple-salesforce (REST/Bulk) and dlt."""

from __future__ import annotations

import logging
import os
from typing import Any, Callable, Dict, List, Optional
import duckdb

from db.engines.salesforce_metadata import _create_client, fetch_salesforce_columns

logger = logging.getLogger(__name__)

_SF_RAW_SCHEMA = "_sf_raw"


def _quote_ident(name: str) -> str:
    """Safely double-quote a DuckDB SQL identifier."""
    return '"' + str(name).replace('"', '""') + '"'


def _map_sf_type_to_duckdb(sf_type: str) -> str:
    """Map a Salesforce field type to a DuckDB SQL type."""
    t = (sf_type or "string").strip().lower()
    if t in ("int", "integer"):
        return "BIGINT"
    if t in ("double", "currency", "percent"):
        return "DOUBLE"
    if t == "boolean":
        return "BOOLEAN"
    if t == "date":
        return "DATE"
    if t == "datetime":
        return "TIMESTAMP"
    return "VARCHAR"


def _query_salesforce_records(
    sf: Any,
    table_name: str,
    fields: List[str],
    where_clause: str = "",
    limit: Optional[int] = None,
    use_bulk: bool = False,
) -> List[Dict[str, Any]]:
    """Query records from a Salesforce SObject via Bulk or REST API."""
    select_cols = ", ".join(fields) if fields else "Id"
    soql = f"SELECT {select_cols} FROM {table_name}"
    if where_clause:
        soql += f" WHERE {where_clause}"
    if limit is not None and limit > 0:
        soql += f" LIMIT {int(limit)}"

    if use_bulk:
        bulk_obj = getattr(sf.bulk, table_name)
        records = bulk_obj.query(soql)
        return [_clean_record(r) for r in (records or [])]

    result = sf.query_all(soql)
    return [_clean_record(r) for r in result.get("records", [])]


def _clean_record(record: Dict[str, Any]) -> Dict[str, Any]:
    """Strip Salesforce metadata attributes from a record dict."""
    return {k: v for k, v in record.items() if k != "attributes"}


def _build_main_view_projection(
    conn: duckdb.DuckDBPyConnection,
    raw_table_name: str,
    field_names: List[str],
    naming: Any,
) -> str:
    """Map dlt's snake_case columns back to original Salesforce field names."""
    q_raw_tbl = _quote_ident(raw_table_name)
    rows = conn.execute(f"DESCRIBE {_SF_RAW_SCHEMA}.{q_raw_tbl};").fetchall()
    raw_columns = [str(row[0]) for row in rows if row and row[0]]
    if not raw_columns:
        return "*"

    normalized_to_original: Dict[str, str] = {}
    for field_name in field_names:
        norm_name = naming.normalize_identifier(field_name)
        if norm_name not in normalized_to_original:
            normalized_to_original[norm_name] = field_name

    projections: List[str] = []
    for raw_col in raw_columns:
        if raw_col.startswith("_dlt_"):
            continue
        original_name = normalized_to_original.get(raw_col)
        if original_name and original_name != raw_col:
            projections.append(f"{_quote_ident(raw_col)} AS {_quote_ident(original_name)}")
        else:
            projections.append(_quote_ident(raw_col))

    return ", ".join(projections) if projections else "*"


def sync_salesforce_table(
    duckdb_path: str,
    instance_url: str = "",
    username: str = "",
    password: str = "",
    table_name: str = "",
    security_token: str = "",
    domain: str = "login",
    client_id: str = "",
    client_secret: str = "",
    where_clause: str = "",
    limit: Optional[int] = None,
    use_bulk: bool = False,
    progress_callback: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """Sync a Salesforce SObject into local DuckDB via dlt and create a clean main view."""
    if not table_name:
        raise ValueError("table_name is required for Salesforce sync")

    def _emit(msg: str) -> None:
        if progress_callback:
            progress_callback(msg)

    _emit(f"Connecting to Salesforce for {table_name}...")
    sf = _create_client(
        instance_url=instance_url,
        username=username,
        password=password,
        security_token=security_token,
        domain=domain,
        client_id=client_id,
        client_secret=client_secret,
    )

    _emit(f"Fetching field metadata for {table_name}...")
    cols = fetch_salesforce_columns(
        instance_url=instance_url,
        username=username,
        password=password,
        table_name=table_name,
        security_token=security_token,
        domain=domain,
        client_id=client_id,
        client_secret=client_secret,
    )
    field_names = [c["name"] for c in cols if c.get("name")]

    _emit(f"Querying {table_name} records ({'Bulk' if use_bulk else 'REST'} API)...")
    records = _query_salesforce_records(
        sf=sf,
        table_name=table_name,
        fields=field_names,
        where_clause=where_clause,
        limit=limit,
        use_bulk=use_bulk,
    )

    q_tbl = _quote_ident(table_name)
    if not records:
        _emit(f"0 rows returned for {table_name}; creating empty table in DuckDB...")
        os.makedirs(os.path.dirname(os.path.abspath(duckdb_path)), exist_ok=True)
        col_defs = ", ".join(f"{_quote_ident(f)} VARCHAR" for f in (field_names or ["Id"]))
        with duckdb.connect(duckdb_path) as conn:
            conn.execute(f"DROP VIEW IF EXISTS main.{q_tbl};")
            conn.execute(f"CREATE OR REPLACE TABLE main.{q_tbl} ({col_defs});")
        _emit(f"Synced 0 rows for {table_name}.")
        return {
            "table": table_name,
            "rows_synced": 0,
            "duckdb_path": duckdb_path,
        }

    import dlt

    os.makedirs(os.path.dirname(os.path.abspath(duckdb_path)), exist_ok=True)
    pipeline = dlt.pipeline(
        pipeline_name=f"salesforce_{table_name.lower()}",
        destination=dlt.destinations.duckdb(duckdb_path),
        dataset_name=_SF_RAW_SCHEMA,
    )

    _SF_TO_DLT_TYPE = {
        "boolean": "bool",
        "int": "bigint",
        "double": "double",
        "currency": "double",
        "percent": "double",
        "date": "date",
        "datetime": "timestamp",
        "time": "time",
    }
    dlt_columns = {
        c["name"]: {"data_type": _SF_TO_DLT_TYPE.get((c.get("type") or "").lower(), "text")}
        for c in cols
        if c.get("name")
    }

    @dlt.resource(name=table_name, write_disposition="replace", columns=dlt_columns)
    def _sf_resource():
        yield records

    _emit(f"Loading {len(records)} rows into DuckDB...")
    pipeline.run(_sf_resource())

    # dlt normalizes CamelCase SObject and column names (e.g. DeveloperName -> developer_name)
    naming = pipeline.default_schema.naming
    raw_table_name = naming.normalize_table_identifier(table_name)
    q_raw_tbl = _quote_ident(raw_table_name)
    with duckdb.connect(duckdb_path) as conn:
        select_expr = _build_main_view_projection(conn, raw_table_name, field_names, naming)
        conn.execute(f"DROP TABLE IF EXISTS main.{q_tbl};")
        conn.execute(
            f"CREATE OR REPLACE VIEW main.{q_tbl} AS SELECT {select_expr} FROM {_SF_RAW_SCHEMA}.{q_raw_tbl};"
        )

    _emit(f"Synced {len(records)} rows for {table_name}.")
    return {
        "table": table_name,
        "rows_synced": len(records),
        "duckdb_path": duckdb_path,
    }


def get_synced_tables(duckdb_path: str) -> List[Dict[str, Any]]:
    """Return metadata for Salesforce tables synced into the local DuckDB file."""
    if not duckdb_path or not os.path.exists(duckdb_path):
        return []
    tables: List[Dict[str, Any]] = []
    with duckdb.connect(duckdb_path, read_only=True) as conn:
        rows = conn.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'main' ORDER BY table_name;"
        ).fetchall()
        for (tbl_name,) in rows:
            q_tbl = _quote_ident(tbl_name)
            try:
                cnt = conn.execute(f"SELECT COUNT(*) FROM main.{q_tbl};").fetchone()[0]
            except Exception:
                cnt = 0
            tables.append({"name": tbl_name, "row_count": cnt})
    return tables
