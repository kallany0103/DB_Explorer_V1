# Universal SQL Client

Universal SQL Client is a Windows desktop multi-database SQL client and explorer built with **Python 3.11** and **PySide6 (Qt6)**. It provides a unified, responsive workspace for exploring and querying **PostgreSQL**, **Oracle**, **SQLite**, **ServiceNow**, **CSV**, **Excel**, and **Unified Data Plane (UDP)** from a single application.

## Features

- **Multi-source connections** — PostgreSQL, Oracle, SQLite, ServiceNow, CSV, Excel, and Unified Data Plane (UDP)
- **SQL editor** — syntax highlighting, schema-aware autocomplete, formatting (`sqlglot`), and per-connection query history
- **Object browser** — explore schemas, tables, views, functions, sequences, triggers, and more
- **Multi-tab worksheet** — multiple simultaneous editor sessions with session restore on relaunch
- **Results view** — paginated output, column metadata, row-level CRUD, explain-plan viewer, messages, notifications, and process tracker
- **ERD designer** — visual entity-relationship diagram builder with SQL generation and serialization
- **Schema diff & cross-source queries** — compare schemas and query across attached sources
- **USQL terminal tool** — integrated terminal (`pywinpty`) for direct PostgreSQL interaction
- **Dashboard & Inspector** — at-a-glance connection state, live server stats, and session logs
- **Backup & Restore / Encryption** — database backup/restore workflows and encrypted SQLite support
- **Connection pooling & OS credentials** — managed pool in `db/connection_pool.py` and credential storage via `keyring`
- **Export** — export query results to CSV or Excel (`.xlsx` via `XlsxWriter`) with progress tracking

## Architecture

```text
main.py
└── main_window.py
    └── widgets/          ← UI panels, trees, editors
        └── dialogs/      ← modal dialogs
            └── workers/  ← QThread / ProcessPoolExecutor tasks
                └── db/   ← all DB I/O (SQLite metadata + live connections)
```

- **Composition root:** `main_window.py`
- **Feature managers:** `widgets/connection_manager/manager.py`, `widgets/worksheet/manager.py`, `widgets/results_view/manager.py`
- **Worker contracts:** `workers/signals.py`
- **Styling & feature flags:** `ui/style.qss`, `ui/theme.py`, `ui/components.py`, `ui/feature_flags.py`

See [`ARCHITECTURE.md`](ARCHITECTURE.md) and [`AGENTS.md`](AGENTS.md) for the full system design and conventions.

## Project Structure

| Directory | Responsibility |
| :--- | :--- |
| `db/` | Connection creation, pooling, schema introspection, retrieval, modification, DuckDB/UDP, ServiceNow `dlt`, and `hierarchy.db` bootstrap |
| `widgets/` | UI feature domains — worksheet, results, connections, ERD, dashboard, inspector, backup/restore, encryption, USQL |
| `dialogs/` | Connection dialogs, object-creation dialogs, schema properties panels, schema diff, and cross-source dialogs |
| `workers/` | Background runnables (`QThread` / `ProcessPoolExecutor`) and typed signal contracts |
| `ui/` | Global `.qss` stylesheet, theme tokens, shared UI components, icons, and feature flags |
| `assets/` | SVG icons and UI resources |
| `databases/` | Local SQLite app metadata (`hierarchy.db`) |
| `docs/` | MkDocs Material documentation source |
| `tests/` | Automated unit and UI tests (`pytest` / `pytest-qt`) |

## Setup

1. Create and activate a virtual environment:

```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
```

2. Install runtime dependencies:

```powershell
.\venv\Scripts\pip.exe install -r requirements.txt
```

3. *(Optional)* Install dev and documentation dependencies (`pytest`, `pytest-qt`, `ruff`, `mkdocs-material`):

```powershell
.\venv\Scripts\pip.exe install -r requirements-dev.txt
```

4. Run the application:

```powershell
.\venv\Scripts\python.exe main.py
```

## Documentation (MkDocs Material)

Documentation lives in `docs/` and is configured in `mkdocs.yml`.

- **Preview locally with live reload:**

```powershell
.\venv\Scripts\mkdocs.exe serve
```

- **Build static site (`site/`):**

```powershell
.\venv\Scripts\mkdocs.exe build --strict
```

## Testing & Linting

```powershell
# Run tests
.\venv\Scripts\python.exe -m pytest -v

# Lint with ruff
.\venv\Scripts\ruff.exe check .
```

## Key Dependencies

| Dependency | Purpose |
| :--- | :--- |
| `PySide6` | Qt6 GUI framework |
| `psycopg2-binary` | PostgreSQL driver |
| `oracledb` | Oracle driver |
| `duckdb` | In-process SQL analytics engine for CSV, Excel, ServiceNow cache, and UDP |
| `dlt` | Data loading tool for ServiceNow REST API ingestion |
| `sqlglot` | SQL parsing and formatting |
| `XlsxWriter` | Excel `.xlsx` export |
| `keyring` | OS credential store integration |
| `orjson` / `pydantic` | Fast JSON serialization and data validation |
| `qtawesome` | Icon support |
| `pywinpty` | Terminal emulation (USQL tool) |
