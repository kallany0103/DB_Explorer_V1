# SQLite, CSV & Excel

## SQLite

- **Driver:** Python `sqlite3`
- **Features:** Browse tables, views, indexes, and triggers; run queries; edit rows; and manage encrypted SQLite workflows (`widgets/encryption/`).

## CSV & Excel

- **Engine:** `duckdb`
- **Supported formats:** `.csv`, `.xlsx`, `.xls`
- **How it works:** Local files are registered and queried directly through DuckDB, allowing full SQL filtering, joins, and aggregations without manually importing data into an external server.
