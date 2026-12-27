"""Central registry of supported database and data-plane connectors."""

from __future__ import annotations

from dataclasses import dataclass

from db.constants import (
    DEFAULT_LOCAL_HOST,
    DEFAULT_ORACLE_PORT,
    DEFAULT_POSTGRES_PORT,
)


CATEGORY_CONNECTOR = "CONNECTOR"
CATEGORY_PLANE = "PLANE"
PARENT_ROOT = "ROOT"
PARENT_DATA_CONNECTORS = "DATA_CONNECTORS"
_UNKNOWN_SORT_ORDER = 99


@dataclass(frozen=True)
class ConnectorSpec:
    """Single source of truth for connector metadata and capability flags."""

    code: str
    display_name: str
    short_label: str
    category: str
    sort_order: int
    icon_path: str
    parent_node: str = PARENT_DATA_CONNECTORS
    aliases: tuple[str, ...] = ()
    is_file_based: bool = False
    is_read_only_default: bool = False
    supports_explain: bool = False
    supports_describe: bool = False
    supports_ddl: bool = False
    supports_transactions: bool = False
    default_host: str = ""
    default_port: int | None = None
    default_user: str = ""
    default_schema: str = ""
    docs_url: str = ""


CONNECTOR_REGISTRY: tuple[ConnectorSpec, ...] = (
    ConnectorSpec(
        code="POSTGRES",
        display_name="PostgreSQL Databases",
        short_label="PostgreSQL",
        category=CATEGORY_CONNECTOR,
        sort_order=0,
        icon_path="assets/postgresql.svg",
        parent_node=PARENT_ROOT,
        aliases=("POSTGRESQL", "PGSQL"),
        supports_explain=True,
        supports_describe=True,
        supports_ddl=True,
        supports_transactions=True,
        default_host=DEFAULT_LOCAL_HOST,
        default_port=DEFAULT_POSTGRES_PORT,
        default_user="postgres",
        default_schema="public",
        docs_url="https://www.postgresql.org/",
    ),
    ConnectorSpec(
        code="ORACLE_DB",
        display_name="Oracle Databases",
        short_label="Oracle",
        category=CATEGORY_CONNECTOR,
        sort_order=1,
        icon_path="assets/oracle.svg",
        parent_node=PARENT_ROOT,
        aliases=("ORACLE",),
        supports_explain=True,
        supports_describe=True,
        supports_ddl=True,
        supports_transactions=True,
        default_host=DEFAULT_LOCAL_HOST,
        default_port=DEFAULT_ORACLE_PORT,
        default_user="SYSTEM",
        docs_url="https://www.oracle.com/database/",
    ),
    ConnectorSpec(
        code="ORACLE_FA",
        display_name="Oracle Fusion Cloud Applications PODs",
        short_label="Oracle Fusion",
        category=CATEGORY_CONNECTOR,
        sort_order=2,
        icon_path="assets/oracle_fusion.svg",
        is_read_only_default=True,
        supports_explain=True,
        supports_describe=True,
    ),
    ConnectorSpec(
        code="SQLITE",
        display_name="SQLite Databases",
        short_label="SQLite",
        category=CATEGORY_CONNECTOR,
        sort_order=3,
        icon_path="assets/sqlite.svg",
        parent_node=PARENT_ROOT,
        is_file_based=True,
        supports_describe=True,
        supports_ddl=True,
        default_schema="main",
        docs_url="https://www.sqlite.org/",
    ),
    ConnectorSpec(
        code="SERVICENOW",
        display_name="ServiceNow PODs",
        short_label="ServiceNow",
        category=CATEGORY_CONNECTOR,
        sort_order=4,
        icon_path="assets/servicenow.svg",
        is_read_only_default=True,
    ),
    ConnectorSpec(
        code="SALESFORCE",
        display_name="Salesforce PODs",
        short_label="Salesforce",
        category=CATEGORY_CONNECTOR,
        sort_order=5,
        icon_path="assets/salesforce.svg",
        is_read_only_default=True,
    ),
    ConnectorSpec(
        code="EXCEL",
        display_name="Excel DataStores",
        short_label="Excel",
        category=CATEGORY_CONNECTOR,
        sort_order=6,
        icon_path="assets/excel.svg",
        aliases=("XLSX",),
        is_file_based=True,
        is_read_only_default=True,
    ),
    ConnectorSpec(
        code="CSV",
        display_name="CSV DataStores",
        short_label="CSV",
        category=CATEGORY_CONNECTOR,
        sort_order=7,
        icon_path="assets/csv.svg",
        aliases=("FILE", "FLAT_FILE"),
        is_file_based=True,
        is_read_only_default=True,
    ),
    ConnectorSpec(
        code="UDP",
        display_name="Unified Data Plane",
        short_label="UDP",
        category=CATEGORY_PLANE,
        sort_order=8,
        icon_path="assets/unified_data_source.svg",
        parent_node=PARENT_ROOT,
        aliases=("UDS",),
        is_read_only_default=True,
    ),
)

_BY_CODE: dict[str, ConnectorSpec] = {}
for _spec in CONNECTOR_REGISTRY:
    _BY_CODE[_spec.code.upper()] = _spec
    for _alias in _spec.aliases:
        _BY_CODE[_alias.upper()] = _spec


def get_connector(code: str | None) -> ConnectorSpec | None:
    """Look up a ConnectorSpec by canonical code or alias (case-insensitive)."""
    if not code:
        return None
    return _BY_CODE.get(str(code).strip().upper())


def normalize_connector_code(code: str | None) -> str:
    """Return the canonical uppercase connector code, or uppercased input if unknown."""
    raw = str(code or "").strip().upper()
    spec = _BY_CODE.get(raw)
    return spec.code if spec is not None else raw


def get_connector_icon_path(code: str | None) -> str | None:
    """Return the relative SVG asset path for a connector code or alias."""
    spec = get_connector(code)
    return spec.icon_path if spec is not None else None


def get_connector_short_label(code: str | None) -> str:
    """Return a concise UI label for a connector code or alias."""
    spec = get_connector(code)
    if spec is not None:
        return spec.short_label
    raw = str(code or "").strip()
    return raw.replace("_", " ").title() if raw else ""


def get_connector_sort_key(code: str | None, name: str = "") -> tuple[int, str]:
    """Return deterministic (sort_order, lowercase_name) ordering key."""
    spec = get_connector(code)
    order = spec.sort_order if spec is not None else _UNKNOWN_SORT_ORDER
    return (order, (name or "").lower())


def is_connector_category(code: str | None, category: str) -> bool:
    """Return True if the connector belongs to the given category."""
    spec = get_connector(code)
    return spec is not None and spec.category == category


def is_root_connector(code: str | None) -> bool:
    """Return True if the connector should be displayed at the Object Explorer root."""
    spec = get_connector(code)
    return spec is not None and spec.parent_node == PARENT_ROOT


def db_parent_node_for(code: str | None) -> str:
    """Return the ``usf_connection_types.parent_node`` DB value ('root' or 'dc')."""
    return "root" if is_root_connector(code) else "dc"


def default_connection_types() -> tuple[tuple[str, str], ...]:
    """Return (code, display_name) pairs for seeding usf_connection_types."""
    return tuple((spec.code, spec.display_name) for spec in CONNECTOR_REGISTRY)


def is_postgres(code: str | None) -> bool:
    """Return True if *code* resolves to the PostgreSQL connector."""
    return normalize_connector_code(code) == "POSTGRES"


def is_oracle(code: str | None) -> bool:
    """Return True if *code* resolves to an Oracle connector (DB or Fusion)."""
    return normalize_connector_code(code) in ("ORACLE_DB", "ORACLE_FA")


def is_flat_file(code: str | None) -> bool:
    """Return True if *code* resolves to a flat-file connector (CSV or Excel)."""
    return normalize_connector_code(code) in ("CSV", "EXCEL")


def supports_explain(code: str | None) -> bool:
    """Return True if *code* supports EXPLAIN plan generation."""
    spec = get_connector(code)
    return bool(spec and spec.supports_explain)


def supports_describe(code: str | None) -> bool:
    """Return True if *code* supports object/query describe."""
    spec = get_connector(code)
    return bool(spec and spec.supports_describe)


def supports_ddl(code: str | None) -> bool:
    """Return True if *code* supports DDL operations."""
    spec = get_connector(code)
    return bool(spec and spec.supports_ddl)
