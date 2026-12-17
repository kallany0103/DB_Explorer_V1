# Testing & Linting

## Running Tests

Always run tests with the project virtual environment:

```powershell
.\venv\Scripts\python.exe -m pytest -v
```

Run a specific test file:

```powershell
.\venv\Scripts\python.exe -m pytest tests\test_uds_duckdb.py -v
```

!!! note "Mocking external databases"
    Unit tests mock external database connections so the test suite runs offline without requiring live PostgreSQL, Oracle, or ServiceNow instances.

## Linting

Use **Ruff** to check code style and lint rules:

```powershell
.\venv\Scripts\ruff.exe check .
```
