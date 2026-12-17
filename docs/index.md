# Universal SQL Client

**Universal SQL Client** is a Windows desktop multi-database SQL client and explorer built with **Python 3.11** and **PySide6 (Qt6)**. It brings relational databases, local analytical files, and SaaS/federated sources into one unified workspace.

## Supported Data Sources

| Source | Engine / Driver | Capabilities |
| :--- | :--- | :--- |
| **PostgreSQL** | `psycopg2-binary` | Schema explorer, SQL editor, explain plans, DDL properties, USQL terminal |
| **Oracle** | `oracledb` | Schema explorer, SQL editor, connection testing, TNS/Easy Connect |
| **SQLite** | `sqlite3` / encrypted SQLite | Local database browsing, table editing, encrypted connections |
| **CSV & Excel** | `duckdb` | Direct SQL querying over local `.csv`, `.xlsx`, and `.xls` files |
| **ServiceNow** | `dlt` + `duckdb` | REST API ingestion into local DuckDB tables for fast SQL analysis |
| **Unified Data Plane (UDP)** | `duckdb` | Cross-source federation and querying across attached data sources |

## Key Features

- **Multi-tab SQL Worksheets** with syntax highlighting, autocomplete, formatting (`sqlglot`), and per-connection query history
- **Object Browser** for exploring schemas, tables, views, functions, sequences, triggers, and properties
- **Paginated Results View** with column metadata, row-level CRUD, explain-plan viewer, and CSV / XLSX export
- **Visual ERD Designer** for entity-relationship diagrams
- **Dashboard & Inspector** for connection state and live server stats
- **OS Credential Storage** via `keyring` (Windows Credential Manager)
- **Non-blocking Execution** using background `QThread` and `ProcessPoolExecutor` workers

## Next Steps

- New to the app? Start with [Installation](getting-started/installation.md) and [Quick Start](getting-started/quick-start.md).
- Setting up a data source? See [Connections Overview](connections/overview.md).
- Contributing to the codebase? Read [Architecture](dev/architecture.md) and [Testing & Linting](dev/testing.md).
