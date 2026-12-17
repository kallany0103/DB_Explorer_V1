# ServiceNow

Universal SQL Client connects to **ServiceNow** instances by ingesting REST API tables into a local **DuckDB** cache using `dlt`.

## How It Works

1. Configure your ServiceNow instance URL and credentials in the ServiceNow connection dialog.
2. Select tables to sync; `db/servicenow_dlt.py` handles ingestion via `dlt` into DuckDB.
3. Once synced, query ServiceNow tables with standard SQL in any Worksheet tab alongside fast local execution.
