"""Shared database defaults, pool tuning, and catalog constants."""

from __future__ import annotations

# Network defaults
DEFAULT_LOCAL_HOST = "localhost"
DEFAULT_POSTGRES_PORT = 5432
DEFAULT_ORACLE_PORT = 1521
DEFAULT_ORACLE_SERVICE = "ORCL"

# Metadata & workspace paths / schema names
HIERARCHY_DB_RELPATH = "databases/hierarchy.db"
DEFAULT_UDS_VIEWS_SCHEMA = "uds_views"

# Cloud PostgreSQL host suffixes that auto-enable SSL mode 'require'
CLOUD_SSL_DOMAINS: tuple[str, ...] = (
    "aivencloud.com",
    "elephantsql.com",
    "amazonaws.com",
    "heroku.com",
    "cloud.google.com",
    "supabase.com",
    "supabase.io",
)

# Connection pool & timeout defaults
PG_POOL_MIN_CONNECTIONS = 2
PG_POOL_MAX_CONNECTIONS = 10
PG_POOL_IDLE_TIMEOUT_SEC = 300
PG_POOL_RECYCLE_INTERVAL_SEC = 3600

ORACLE_POOL_MIN_CONNECTIONS = 2
ORACLE_POOL_MAX_CONNECTIONS = 5

DEFAULT_CONNECT_TIMEOUT_SEC = 5
FAILED_HOST_COOLDOWN_SEC = 15
DEFAULT_QUERY_TIMEOUT_SEC = 300

# System schemas / owners (always treated as read-only)
PG_SYSTEM_SCHEMAS: frozenset[str] = frozenset({
    "pg_catalog",
    "information_schema",
    "pg_toast",
})

ORACLE_SYSTEM_OWNERS: frozenset[str] = frozenset({
    "SYS", "SYSTEM", "DBSNMP", "OUTLN", "MDSYS", "ORDSYS", "EXFSYS",
    "WMSYS", "CTXSYS", "XDB", "ANONYMOUS", "WKSYS", "SYSMAN", "MDDATA",
    "DMSYS", "TSMSYS", "OJVMSYS", "GSMADMIN_INTERNAL", "APPQOSSYS",
    "DBSFWUSER", "GGSYS", "DVF", "DVSYS", "LBACSYS", "REMOTE_SCHEDULER_AGENT",
})

ORACLE_SYSTEM_NAME_PREFIXES: tuple[str, ...] = (
    "V$", "GV$", "ALL_", "DBA_", "USER_", "CDB_", "NLS_",
)
