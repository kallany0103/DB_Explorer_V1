# Quick Start

1. **Launch Universal SQL Client** (`python main.py` or the packaged executable).
2. **Add a Connection** from the Connection Manager panel:
   - Choose a source type: **PostgreSQL**, **Oracle**, **SQLite**, **ServiceNow**, **CSV**, **Excel**, or **Unified Data Plane (UDP)**.
   - Enter your connection details and test the connection. Credentials are stored securely using your OS credential store (`keyring`).
3. **Explore Objects** in the Connection Manager tree to inspect schemas, tables, views, and column details.
4. **Run Queries** in a Worksheet tab:
   - Write SQL with autocomplete and syntax highlighting.
   - Execute queries in the background without freezing the UI.
   - Inspect paginated results, execution metrics, or export output to CSV or Excel (`.xlsx`).
5. **Restore Session**: Open worksheets and workspace state are saved automatically and restored on your next launch.
