# Release Notes — Universal SQL Client

## [v1.45.0] — Latest Update

### Last Update
December 20, 2026

### Features & Fixes in Last Update
- **Architecture & Hardcoded-Code Cleanup**:
  - Added single-source-of-truth modules: `app_info.py`, `db/constants.py`, `settings/ai_providers.py`, `ui/constants.py`, and `ui/shortcuts.py` (centralized 120+ keyboard shortcuts and resolved the `Alt+Shift+S` collision on *Search Objects*).
  - Extended `CONNECTOR_REGISTRY` in `db/connectors.py` and migrated `db/`, `workers/`, `widgets/`, and `dialogs/connections/` away from ad-hoc engine string checks.
  - Relocated catalog/introspection/DDL SQL into `db/` (`db/catalog/`, `db/connection_import.py`, `db/backup_catalog.py`, `db/introspection.py`, `db/explain_builder.py`, `db/autocomplete_metadata.py`).
  - Collapsed 6 thin `*_dialog.py` wrappers into `dialogs/connections/factory.py` and removed 5 unused legacy `*_ds_dialog.py` files.
- **Security & Reliability Fixes**:
  - Moved `ai_api_key` storage from plaintext `settings/settings.json` to the OS credential store (`keyring`) with automatic migration.
  - Made ServiceNow TLS verification configurable (`verify_ssl`, defaulting to `True`).
  - Hardened SQLite `PRAGMA` identifier quoting, PostgreSQL DSN password escaping, and log secret redaction for JSON/OAuth tokens.
  - Fixed packaged-build `USQLC_API_URL` fallback, hardcoded `"+06"` log timezone, hardcoded Oracle discovery drive letters, leftover test table exclusions, deprecated `secure_sqlite.py`, and selectorless `setStyleSheet()` rules that caused black tooltips on Windows.

---

## [v1.44.10] — Previous Update

### Last Update
December 9, 2026

### Features & Fixes in Last Update
- **Add New Connection — UDS & Excel Support**:
  - Added **Unified Data Source (UDS)** to the **New Connection** launcher and sidebar (`UDSEngineForm`), with inline data source management and DuckDB session verification.
  - Added **Excel (`EXCEL`)** as a standalone connection type in the database bootstrap, **New Connection** launcher, **Excel DataStore** group context menu (`ExcelConnectionDialog`), schema tree, query execution, export, and SQL autocomplete.
  - Fixed UDS data source list selection styling in `ui/style.qss` and cleaned up the UDS source engine label (`CSV`).

---

## [v1.44.9] — Previous Update

###  Last Update
December 2, 2026

### Features & Fixes in Last Update
- **Unified Data Source (UDS) — Major Expansion**:
  - Redesigned the **UDS Connection Dialog** as a split-pane workspace with a **UDS Data Source Editor & Schema Picker** for managing multiple data sources in one virtual workspace.
  - Added dedicated **Data Source Configuration Dialogs** for **PostgreSQL**, **Oracle**, **SQLite**, **CSV/Excel**, and **ServiceNow**, with confirmation on data source removal.
  - Added **UDS Virtual Views** and an upgraded **Cross-Source Query** workflow for joining tables across heterogeneous databases and files.
  - Integrated the **DuckDB CLI** into the **USQL Interactive Terminal** for direct DuckDB/UDS command-line querying.
- **ServiceNow Discovery, Metadata & Limit Improvements**:
  - Added `sysparm_offset` pagination and explicit `u_` / `x_` custom table queries on `sys_db_object` so custom ServiceNow tables are always discovered on large instances.
  - Removed hardcoded fallback tables and fake column lists/types so inaccessible or empty `sys_db_object` responses surface clear errors.
  - Resolved real `sys_dictionary` column data types for both **Result Grid** headers and **UDS** table details (instead of showing DuckDB `VARCHAR`).
  - Removed the hardcoded `1000` row limit override in ServiceNow worksheet tabs so they honor your configured default row limit (including `No Limit`).
- **Session & Workspace Persistence**:
  - Fixed `SessionState` validation and session restore to persist `saved_selection_info` and `current_conn_id`, restoring both the **Object Explorer** selection and the **Database Schema** tree on restart.
  - Refined **File / Window** menus (`Close` / `Close All` under Window, `Exit` under File), **SQL Optimizer** dialogs, **ERD**, **Dashboard**, and **Results Grid** CRUD handling.

---

## [v1.44.8] — Previous Update

### Last Update
November 25, 2026

### Features & Fixes in Last Update
- **Unified Monoline Icon System**: Migrated menus, toolbars, dialogs, ERD, dashboard, connection manager, and inspector workbenches to a consistent monoline icon system (`ui/icons.py`).
- **Object Inspector & Properties Enhancements**: Added Oracle properties and statistics catalog queries, database-aware uppercase data types in the Columns tab, silent refresh on save, and unsupported-source feedback for non-RDBMS connections.
- **UI & Dialog Modernization**: Redesigned Export Data, Quick Describe, Describe Prompt, Explain Plan, Dashboard, and Settings dialogs; cached CLI binary discovery to eliminate Settings dialog lag.
- **ServiceNow & Build Packaging**: Updated ServiceNow local database storage to use `user_data_path` and added build-time feature flags (`features.py`) for modular packaging.

---

## [v1.44.7] — Previous Update

###  Last Update
November 19, 2026

### Features & Fixes in Last Update
- **ServiceNow Table Data Retrieval (View All Data)**: Resolved an issue where selecting "View Data → All Rows" enforced a 1000 row limit; viewing all rows now queries unconstrained while standard queries and templates maintain the default 1000 row limit.
- **Oracle Sequence & Function Drop Support**: Added pooled connection handling and dialect-specific DROP syntax for Oracle sequences, functions, procedures, and packages.
- **Worksheet Limit Auto-Execution Fix**: Resolved an issue where changing or selecting row limits from the worksheet toolbar button failed to execute the query due to stale query runtime state.
- **External CLI Binary Detection & Selector**: Upgraded Preferences with smart discovery dropdowns for PostgreSQL (`psql.exe`, `pg_dump.exe`, `pg_restore.exe`) and Oracle (`sqlplus.exe`) with auto-detect, detected client suggestions, and live status badges.
- **Terminal Session & History Persistence**: Native PSQL and SQL*Plus terminal sessions and multi-session command histories now persist and restore across application restarts.
- **Terminal Enter Key Optimization**: Resolved Windows PTY linefeed stalls to ensure instantaneous prompt returns on terminal commands.
- **Responsive Settings Dialog Sizing**: Proportionally constrained Preferences dialog dimensions to screen and parent window boundaries with automatic centering.

---

## [v1.44.4] — Previous Update

### Last Update
October 31, 2026

### Features & Fixes in Last Update
- **Toad-Grade SQL Optimizer**: Multi-variant execution plan benchmarking, deterministic rewrites (EXISTS, ANSI JOIN, Sargable ranges, UNION ALL), and procedural code awareness.
- **Visual Plan Diff & Benchmarking**: Side-by-side execution plan comparison trees and safe empirical execution benchmarks.
- **Risk-Free Virtual Index Simulator**: Test candidate index adoption virtually without physical disk space allocation.
- **Batch Workload Optimizer**: Bulk multi-statement script optimizer with AST analysis, progress tracking, and optimization metrics.
- **Card-Based Messages View**: Redesigned query feedback stream with accent brackets, execution metrics, and one-click copy.
- **Oracle & PostgreSQL Script Generation**: Non-blocking asynchronous CREATE, INSERT, and UPDATE script generators with live progress feedback and sequence/identity detection.
- **Oracle Client Architecture Guard**: Added PE binary bitness verification to prevent 32-bit/64-bit client mismatches with clear diagnostic guidance.
- **Connection UX Enhancements**: Streamlined Oracle Client toggle, improved SQLNET status indicators, and normalized host connectivity.

---

## [v1.44.0] — Latest Update

### Last Update
October 15, 2026

### Features Added in Last Update
- **Cross-Source Query & Join Helper**: Visual cross-source querying and multi-database joining for PostgreSQL, Oracle, SQLite, CSV, and ServiceNow.
- **Schema Diff & Synchronization Tool**: Compare structure between databases and generate migration scripts.
- **Automated Metadata & State Widget**: Real-time server and session health metrics visualization.
- **Enhanced Terminal Tool (USQL)**: Improved embedded terminal interaction and session stability.

---

### Key Features
- **Multi-Source Connections**: Full support for PostgreSQL, Oracle, SQLite, CSV, and ServiceNow.
- **Advanced SQL Worksheet**: Multi-tab query editor with syntax highlighting, auto-completion, formatting, and query history.
- **Object Browser**: Tree explorer for schemas, tables, views, procedures, sequences, and triggers.
- **Results View**: Paginated data grid with inline CRUD editing, column metadata, explain plan analysis, and query message logs.
- **Visual ERD Designer**: Entity-relationship diagram builder with SQL export and diagram serialization.
- **Database Inspector & Dashboard**: Live session tracking, server metrics, and detailed object properties.
- **Backup & Encryption Tools**: Native database backup workflows and encrypted SQLite connection support.
- **Export Capabilities**: Streaming export to CSV and XLSX formats.
