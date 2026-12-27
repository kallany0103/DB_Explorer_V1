# Universal SQL Client — AI Agent Conventions

> **Universal instructions for any AI coding agent** (Cursor, Aider, Claude Code, OpenAI Codex, GitHub Copilot, Windsurf, etc.).
> Read this file before making any change to the codebase.
> Last updated: 2026-12

---

## 1. Project Context

| Field | Value |
|---|---|
| **Name** | Universal SQL Client |
| **Purpose** | Desktop multi-database explorer |
| **Runtime** | Python 3.11 · Windows x64 |
| **UI** | PySide6 (Qt6) |
| **Supported DBs** | PostgreSQL, Oracle, SQLite, ServiceNow, CSV, Excel, Unified Data Plane (UDP) |
| **Drivers** | psycopg2-binary, oracledb, duckdb, dlt |
| **Data layer** | duckdb, sqlglot, XlsxWriter, orjson, pydantic |
| **Auth** | keyring (OS credential store) |
| **Linter** | ruff |

### Architecture layers (top → bottom)

```
main.py
└── main_window.py
    └── widgets/          ← UI panels, trees, editors
        └── dialogs/      ← modal dialogs
            └── workers/  ← QThread / ProcessPoolExecutor tasks
                └── db/   ← all DB I/O (SQLite metadata + live connections)
```

### Naming Convention
- **Unified Data Plane (UDP):** Always use **Unified Data Plane (UDP)** in user-facing UI labels, dialogs, menus, and docs. Its legacy internal code identifier in `hierarchy.db` (`usf_connection_types.code = 'UDS'`) and existing Python modules/symbols (`uds_dialog.py`, `UDSSchemaWorker`, etc.) remains `UDS` for backward compatibility.
- **User-Facing Messages (UX Writing):** Write all user-facing messages (alerts, status text, tooltips, placeholders, error messages, and confirmations) following industry-standard UX guidelines—clear, concise, intuitive, and actionable. **Never** mention internal engines or implementation details (such as `DuckDB`, `postgres_scanner`, `psycopg2`, or internal table/class names) in user-facing copy; describe the outcome or next step in plain language instead.

### Dev & Build Commands
```powershell
# Run tests (always use the project venv, not global Python)
.\venv\Scripts\python.exe -m pytest tests/<test_file>.py -v

# Lint modified files
ruff check <paths>

# PyInstaller build spec
Universal_SQL_Client.spec
```

---

## 2. Security — Non-Negotiable

- **Never** log or print plaintext passwords anywhere in application logs or code.
- Passwords may be passed in plaintext inside connection dictionaries across all layers, including widgets.
- **Never** call `enable_transparent_encryption()` — it is deprecated and removed.
- **Never** hardcode credentials, API keys, or secrets in any file.

---

## 3. Architecture Rules

- All DB I/O (metadata or live queries) belongs in `db/`. Widgets must not query DBs directly.
- All long-running operations (queries, schema fetch, export) must run in `workers/` via `QThread` or `ProcessPoolExecutor`. **Never block the Qt main thread.**
- New dialog types should subclass `dialogs/properties/base_properties.py` where applicable.
- Follow the existing factory/registry pattern for connection managers and context menus.
- New connection types → register in the `connection_manager` registry; do not hard-code `isinstance` type checks.
- Worker results must be emitted via Qt signals; never call widget methods directly from a worker thread.
- Connection pooling is managed by `db/connection_pool.py` — do not open ad-hoc connections.
- **Feature Gating:** Gate optional modules/UI via `is_feature_enabled()` and `import_feature_symbol()` in `ui/feature_flags.py` so disabled features degrade cleanly and stay compatible with `Universal_SQL_Client.spec`.
- **Metadata Migrations:** `db/metadata/bootstrap.py` (`ensure_hierarchy_db()`) only initializes the clean baseline schema for `databases/hierarchy.db`. For one-off DB data/schema changes or migrations, run a standalone script instead of adding `UPDATE` / migration SQL into `bootstrap.py`.
- **UI Styling:** All `.qss` stylesheets and style-related code must be placed inside the `ui/` folder. Do not hardcode large stylesheet strings directly in widgets.
- **No Unscoped `setStyleSheet` (Black `QToolTip` Bug):** Never call `widget.setStyleSheet("background: transparent;")` (or any bare CSS property without a selector like `ClassName { ... }` or `#objectName { ... }`) on a container/widget. In Qt, selectorless rules cascade to all descendants—including top-level `QToolTip` (`QTipLabel`) popups parented to that widget—turning tooltip backgrounds solid black (`#000000`) on Windows. Always scope per-widget styles with an explicit selector (e.g. `QWidget#myRow { background: transparent; }`) or rely on default transparent `QWidget` behavior, and keep `QToolTip.setPalette(palette)` synced in `ui/theme.py`.
- **No Layout Shift on State Change:** Never change `font-weight` (e.g. 500 → 600 or normal → bold) or padding on `:hover`, `:selected`, or `:checked` states for tabs or buttons. When a button's text or icon changes dynamically (e.g. `"Run Preview"` → `"Running..."`, `"Create"` → `"Creating..."`), keep a constant `setFixedWidth(max(idle_w, loading_w))` and consistent `setIconSize(...)` so the button never resizes or shifts neighboring controls. Differentiate active and hover states using text color, backgrounds, and indicator borders instead.
- **No Bold Text (`Segoe UI Variable` Crispness):** The app uses `Segoe UI Variable` at `9pt` (`ui/theme.py`), which renders chunky/uneven in Qt when bolded (`<b>`, `font-weight: 600`, or `bold`). Keep `font-weight: 400` (normal) on labels, list items, and section titles; express visual hierarchy using text color (`#111827` / `#374151` vs `#6b7280`) and subtle size differences (`10pt` vs `9pt` / `8pt`) instead of bolding.
- **No Emoji or Unicode Icons:** Never use emojis or Unicode symbols (e.g., `✕`, `✓`, `⚠`, `📁`, `🔍`) as UI icons on buttons, labels, tabs, or menus. Always use SVG assets from `assets/` or vector icons via `get_icon(...)` in `ui/icons.py`.

---

## 4. Clean Code Principles

| Principle | Rule |
|---|---|
| **Single Responsibility** | One class / one function = one job |
| **DRY** | Extract repeated logic before duplicating |
| **KISS** | Simplest working solution; avoid premature abstraction |
| **Fail fast** | Raise descriptive exceptions early; never swallow errors silently |
| **Meaningful names** | Variables, functions, and classes must be self-documenting |
| **No magic numbers** | Use named constants or `Enum` members |
| **Size limits** | Functions ≤ 30 lines · Classes ≤ 300 lines · Files ≤ 500 lines (for new files; do not split existing large files unless requested) |

### Naming & Readability

- **No single-letter or cryptic variable names** in loops or comprehensions — use full, descriptive names (`view_record` not `v`, `data_source` not `d`, `schema_tables` not `sch_dict`).
- **Avoid unnecessary abbreviations** (`original_schema` not `orig_schema`, `catalog_name` not `cat_name`, `target_schema` not `sch_name`). Standard domain acronyms like `sql`, `id`, `db`, `url` are fine.
- **Action-oriented function names** — start functions with a clear verb that describes what they return or do (e.g., `find_conflicting_view`, `get_saved_view_keys`, `raise_if_view_name_exists`).
- **Prefer plain `for` loops over dense comprehensions** — if a comprehension spans multiple lines, builds tuples, or combines filtering with normalization, write a plain `for` loop or extract a small helper function instead.
- **Never trade clarity for clever one-liners** — code should read naturally top-to-bottom for a human developer.

```python
# Avoid: cryptic loop variables and dense multi-line comprehension
existing_keys = {
    (
        str(v.get("schema_name") or "main").strip().lower(),
        str(v.get("view_name") or "").strip().lower(),
    )
    for v in db.get_unified_views_by_connection(conn_id)
    if v.get("view_name")
}

# Prefer: descriptive names and a readable loop
existing_view_keys: set[tuple[str, str]] = set()
for view_record in db.get_unified_views_by_connection(connection_id):
    view_name = view_record.get("view_name")
    if not view_name:
        continue
    schema_name = str(view_record.get("schema_name") or "main").strip().lower()
    normalized_name = str(view_name).strip().lower()
    existing_view_keys.add((schema_name, normalized_name))
```

---

## 5. Python Best Practices

- Follow **PEP 8** strictly (ruff enforces this automatically).
- Add **type hints** to all public functions, methods, and class attributes.
- Use **f-strings** — never `.format()` or `%` interpolation for new code.
- Use **context managers** (`with`) for all file handles and DB connections.
- **Never** use mutable default arguments (`def f(x=[])` is forbidden).
- Prefer **`pathlib.Path`** over `os.path` string manipulation.
- Use **`dataclasses`** or `typing.NamedTuple` for plain data containers.
- Guard all module-level executable code with `if __name__ == "__main__":`.
- **Import order:** stdlib → third-party → local. One import per line for local imports.

---

## 6. AI Agent Behavior Rules

### Read Before Editing
Always read the full content of every relevant file before making any change. Do not guess at variable names, function signatures, or existing logic.

### Minimal Diff
Change only what is required for the task. Do not refactor, rename, or clean up unrelated code — even if it looks messy.

### No Speculative Edits
Do not add features, TODOs, comments, or "improvements" beyond the explicit request.

### Preserve Existing Comments and Docstrings
Never delete or rewrite existing comments or docstrings unless fixing a factual error directly related to the task.

### Imports Stay at the Top
All import statements must remain at the top of the file. Never insert imports mid-file inside a code block.

### No Debug Artifacts
Remove any temporary `print()` or `logging.debug()` statements added during debugging before marking a task complete.

### Large Change Threshold
If a fix requires touching **> 3 files** or **> 50 lines** total, summarize the plan and confirm with the user before proceeding.

### State Test Impact
After any change, explicitly state which tests or manual smoke-checks should be run to verify correctness.

### No Silent Assumptions
If a requirement is ambiguous, ask one focused clarifying question before writing code.

### Backward Compatibility
Do not rename public functions, classes, or Qt signals without migrating all call sites in the same change.

### Handle Obvious Edge Cases Upfront
When fixing an issue, implement the cleanest complete solution directly instead of shipping a partial shortcut and suggesting the better version afterward.

### Remove Superseded Code After Refactors
When refactoring or replacing a component with a new implementation, delete the old superseded code instead of leaving dead fallbacks behind. Before removing any old code, verify multiple times (search across both source and test files, migrate any remaining callers/tests, and run the relevant test suite) that nothing still depends on it.

---

## 7. Commit Standards

```
<type>(<scope>): <short imperative description>
```

| Type | When to use |
|---|---|
| `feat` | New feature |
| `fix` | Bug fix |
| `refactor` | Code change with no behavior change |
| `perf` | Performance improvement |
| `test` | Adding or updating tests |
| `docs` | Documentation only |
| `chore` | Build, tooling, dependencies |
| `style` | Formatting, no logic change |

**Rules:**
- Atomic commits — one logical change per commit.
- Subject line ≤ 72 characters.
- No "WIP" commits pushed to `main`/`master`.

**Example:** `fix(db): prevent plaintext password storage in hierarchy.db`

---

## 8. Testing

- Write or update tests **before** implementing a significant change (TDD preferred).
- Never delete or weaken existing tests without explicit instruction.
- Unit tests live alongside the module they test or in a `tests/` directory.
- Mock all external DB connections in tests; never require a live DB to run the test suite.
