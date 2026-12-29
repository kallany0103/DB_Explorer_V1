# Release Notes — Universal SQL Client

## [v1.45.1] — Latest Update

**Release Date:** December 29, 2026  
**Supported Platforms:** Windows 10/11 (x64)

### Overview
Universal SQL Client 1.45.1 brings together all updates and fixes since December 26, 2026, including Salesforce support in Unified Data Plane (UDP), expanded Oracle data type handling, a modernized installer and startup experience, redesigned workspace tabs and tooltips, and broad UI and reliability refinements.

### New Features
- **Salesforce in Unified Data Plane (UDP):** Added Salesforce as a supported source inside Unified Data Plane (UDP) workflows.
- **Oracle REF, LOB & Object Support:** Added support for Oracle `REF` columns and proper materialization of LOB and object values, plus improved handling of unsupported Oracle data types in UDP and native script execution.
- **UDP View Storage Mode & Conflict Checks:** Allow toggling storage mode when editing virtual unified views, with automatic name-conflict checks and cleanup when renaming views.
- **UDP Source List & Saved Connection Tooltips:** Added enhanced row styling, inline edit action, and tooltips for saved connections and sources inside UDP dialogs.
- **Modern One-Click Installer & Startup:** Added Velopack-based installer packaging, faster lifecycle hook handling, and single-instance focus restoration.
- **Redesigned Splash Screen & App Branding:** Introduced a refreshed dark IDE splash screen, updated application icons, bundled `Inter` and `JetBrains Mono` fonts (defaulting the editor font to `JetBrains Mono`), and removed unused legacy icon assets.
- **Compact Workspace Tabs & Custom Tooltips:** Added a compact workspace tab bar with hover-only close buttons, and a global custom tooltip component with early theme initialization.
- **Smooth Vector Spinners:** Replaced GIF query spinners with smooth vector ring spinners across results and progress indicators.
- **Dialog Loading States:** Added consistent loading indicators (`accept_with_loading`) across connection, preferences, rename, SQL*Net, cross-source query, and schema object creation dialogs.
- **Preferences Search Shortcut:** Added `Ctrl+F` search focus and flat card styling in Preferences.

### Improvements & UI Changes
- **Results Viewer & Value Formatting:** Styled `NULL` values clearly, right-aligned numeric values in monospace font, and improved output tabs, cell viewer, and value state handling.
- **Explorer & Connection Manager Refinements:** Applied unified row hierarchy styling across object and source trees, refined connection dialogs/menus/loaders, improved nested Explorer lookup on refresh, and labeled Excel sheets as `Table` in the schema tree.
- **Excel Folder DataStore Simplification:** Updated the Excel connection form to select a local folder of `.xlsx` files directly.
- **Dedicated Vector Icons:** Updated Dashboard, Properties, and Statistics to use dedicated vector icons, refined preview button padding, and softened the worksheet active-line highlight.
- **Consistent Password Masking:** Standardized password echo masking styling across input fields.
- **Cleaner Local Data Storage:** Moved local cache databases under `databases/cache/`, stored embedded terminal history in the writable app data directory, and stopped tracking local `settings/settings.json`.
- **Streamlined Connection Setup:** Removed automatic foreign data wrapper extension setup on connection creation and added concise connector short labels.
- **Styling & Context Menu Cleanup:** Removed redundant context menu entries, removed the reset tree option from non-expandable nodes, and cleaned up styling across ERD, Dashboard, and Inspector views.
- **Publisher Metadata:** Standardized company and copyright strings to `Datafluent BD`.

### Bug Fixes
- **Release Notes & Docs in Packaged Builds:** Bundled `RELEASE_NOTES.md` and `TECHNICAL_DOCUMENTATION.md` into the release build and resolved their paths properly in both source and installed executables so clicking **Help → Release Notes** always opens the file.
- **UDP Preview & Oracle Stability:** Fixed unsupported Oracle type handling and native script execution in UDP, and removed redundant summary text during preview runs.
- **Connection Dialog Refresh Routing:** Fixed connection dialog refresh routing and lookup across nested Explorer groups.
- **Salesforce Test Isolation:** Isolated temporary pipeline directory usage in Salesforce tests and removed unused variables.

---

## [v1.45.0]

**Release Date:** December 23, 2026  
**Supported Platforms:** Windows 10/11 (x64)

### Overview
Universal SQL Client 1.45.0 introduces Salesforce connection support, significantly faster navigation and previews for Unified Data Plane (UDP) workflows, stronger credential and TLS security, and broad UI and stability refinements across the application.

### New Features
- **Salesforce Connection Support:** Connect to Salesforce PODs directly from the Connection Launcher with dedicated setup forms and metadata browsing.
- **Virtualized UDP Schema Tree:** Browse large Unified Data Plane (UDP) schemas smoothly with on-demand rendering that keeps the Explorer responsive.
- **Lazy-Loaded UDP Source Schema Picker:** Schemas in the UDP source picker now load on demand for much faster dialog startup.
- **Direct ServiceNow Password Editing:** Update saved ServiceNow connection passwords directly inside the connection dialog.
- **Unified View Progress Indicators:** Added loading spinners during preview and validation runs, with fixed button sizing so neighboring controls no longer shift.
- **Schema Tree Reset Icon:** Added a dedicated vector icon for resetting the schema tree and refined reset behavior.
- **Centralized Keyboard Shortcuts:** Consolidated 120+ keyboard shortcuts into a single consistent scheme across menus, toolbars, worksheets, and the cell viewer.
- **AI Provider Registry:** Added centralized AI provider configuration backed by secure OS credential storage.

### Improvements & UI Changes
- **Faster Unified View Previews:** Pooled preview and validation sessions and streamlined schema checks for quicker query validation.
- **More Responsive Dialogs & Explorer:** Moved remaining background lookups and tasks off the UI thread to prevent interface freezes.
- **UDP Streaming & Caching:** Improved connection pooling, metadata caching, streaming support, and process tracking for UDP workloads.
- **Read-Only Result Feedback:** Query results for UDP and flat-file sources now display a clear read-only banner, and unsupported complex UDP operations show a clear read-only message.
- **Cleaner Visual Typography & Icons:** Refined text weights across menus, dialogs, and output panels for crisper readability, and ensured title bar, tree, and connector icons load reliably in packaged builds.
- **Expanded Oracle Client Discovery:** Automatically detects Oracle Instant Client installations across available drives rather than fixed paths.
- **Local Timezone Logging:** Application logs now record timestamps using your system's local timezone offset.
- **Streamlined Connection Management:** Simplified connection dialogs, schema loaders, actions, menus, and table details while removing legacy duplicate dialogs and unused settings.

### Bug Fixes
- Fixed an issue where tooltip backgrounds rendered solid black on Windows inside menus, forms, and dialogs.
- Resolved a keyboard shortcut conflict on Search Objects (`Alt+Shift+S`).
- Fixed SQLite explorer menus showing terminal and search actions that are not applicable to SQLite connections.
- Removed a hardcoded developer debug log path and updated command-line data paths to use the standard application data directory.

### Security Fixes
- **Secure AI API Key Storage:** Migrated `ai_api_key` out of plaintext settings into the Windows credential store and excluded it from JSON settings files.
- **TLS Verification Enabled by Default:** ServiceNow connections now default to strict TLS certificate verification (`verify_ssl = True`), with an option to override when needed.
- **Hardened Identifier & Secret Handling:** Improved SQLite identifier quoting, PostgreSQL connection string password escaping, and log redaction for JSON keys and OAuth tokens.
- **Packaged Build Safety:** Disabled plaintext localhost API fallback in packaged builds and disabled the deprecated transparent SQLite encryption stub.

### Breaking Changes
- **AI API Key Location:** `ai_api_key` is no longer stored in or read from `settings/settings.json`; existing keys are automatically migrated to the OS credential store.
- **ServiceNow TLS Default:** Connections using self-signed certificates must explicitly disable TLS verification now that `verify_ssl` defaults to `True`.

### Known Issues
- Unified views are not yet tested fully (only Virtual views are currently working).
- Some database operations may occasionally fail or behave unexpectedly following internal query refactoring.

### Installation & Upgrade Notes
- **Download:** (Insert installer download link)
- **Requirements:** Windows 10/11 (x64). No manual migration steps are required; existing AI API keys are migrated to the OS credential store automatically on launch.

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
