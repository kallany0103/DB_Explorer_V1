# Unified Data Plane (UDP)

The **Unified Data Plane (UDP)** provides a federated SQL layer backed by **DuckDB** (`db/duckdb_manager.py`).

## Capabilities

- Attach and organize multiple heterogeneous data sources under a unified workspace.
- Run cross-source SQL queries combining data from different databases and local files.
- Browse attached schemas and tables in the Connection Manager alongside traditional database connections.

!!! note "Internal naming"
    In user-facing UI and documentation, this feature is named **Unified Data Plane (UDP)**. Legacy internal identifiers in `hierarchy.db` and existing Python modules may still use `UDS` for backward compatibility.
