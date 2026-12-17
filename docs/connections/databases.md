# PostgreSQL & Oracle

## PostgreSQL

- **Driver:** `psycopg2-binary`
- **Features:** Full schema browsing (schemas, tables, views, functions, sequences, triggers, extensions, foreign data wrappers), SQL execution, explain plans, and integrated USQL terminal (`pywinpty`).
- **Pooling:** Connections are managed by `db/connection_pool.py`.

## Oracle

- **Driver:** `oracledb`
- **Features:** Schema and object browsing, SQL execution, and built-in connection testing (`utils/oracle_connection_tester.py`).
- **Connection Modes:** Supports host/port/service name and Easy Connect / TNS configurations via the Oracle connection dialog.
