# Connections Overview

Universal SQL Client manages all connections through the **Connection Manager** and stores connection metadata in a local SQLite database (`databases/hierarchy.db`) while keeping passwords in the OS credential store (`keyring`).

## Supported Connection Types

- **[PostgreSQL & Oracle](databases.md)** — Live enterprise RDBMS connections with connection pooling (`db/connection_pool.py`).
- **[SQLite, CSV & Excel](local-files.md)** — Local database files and file-based analytics powered by SQLite and DuckDB.
- **[ServiceNow](servicenow.md)** — REST API ingestion via `dlt` into local DuckDB tables.
- **[Unified Data Plane (UDP)](udp.md)** — Federated DuckDB plane for querying across multiple attached sources.

## Security Model

- Plaintext passwords are never written to application logs or `hierarchy.db`.
- Credentials are persisted in Windows Credential Manager via `keyring`.
