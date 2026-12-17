# SQL Editor & Worksheets

The **Worksheet** (`widgets/worksheet/`) provides a multi-tab SQL editing environment tied to active database connections.

## Key Capabilities

- **Syntax Highlighting & Autocomplete:** Schema-aware table and column completion (`widgets/worksheet/autocomplete.py`).
- **SQL Formatting & Parsing:** Powered by `sqlglot`.
- **Per-Connection Query History:** Automatically records executed queries so you can recall and re-run them.
- **Background Execution:** Queries run asynchronously via worker threads (`workers/`), keeping the UI responsive and allowing cancellation.
- **Session Restore:** Open worksheet tabs and contents are persisted in `session_state.json` and restored on restart.
