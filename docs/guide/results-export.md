# Results Grid & Export

The **Results View** (`widgets/results_view/`) displays query output and execution feedback in dedicated tabs.

## Features

- **Paginated Output:** Efficiently browse large result sets without loading everything into memory at once.
- **Row-Level CRUD & Clipboard:** Inspect, copy, and edit supported table data directly from the grid.
- **Explain Plan Viewer:** Inspect query execution plans (`widgets/results_view/explain.py`).
- **Messages, Notifications & Process Tracker:** View row counts, execution timings, errors, and running background tasks.
- **Export:** Export query results to **CSV** or **Excel (`.xlsx`)** via `XlsxWriter` with progress feedback.
