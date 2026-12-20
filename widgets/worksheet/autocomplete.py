import csv as _csv_mod
import os
import threading
import sqlite3 as sqlite
import db
from db.connectors import is_oracle, is_postgres, normalize_connector_code
from db.db_connections import get_pooled_oracle_connection

try:
    import psycopg2
except ImportError:
    psycopg2 = None




SQL_KEYWORDS = [
    "SELECT", "FROM", "WHERE", "GROUP", "ORDER", "HAVING", "LIMIT",
    "OFFSET", "JOIN", "LEFT", "RIGHT", "INNER", "OUTER", "FULL", "CROSS",
    "ON", "AS", "AND", "OR", "NOT", "IN", "IS", "NULL", "LIKE", "ILIKE",
    "BETWEEN", "UNION", "ALL", "DISTINCT", "INSERT", "INTO", "VALUES",
    "UPDATE", "SET", "DELETE", "CREATE", "TABLE", "VIEW", "DROP", "ALTER",
    "ADD", "PRIMARY", "KEY", "FOREIGN", "REFERENCES", "INDEX", "UNIQUE",
    "CASE", "WHEN", "THEN", "ELSE", "END", "WITH", "EXISTS", "SCHEMA",
    "DATABASE", "TRUNCATE", "RETURNING", "DEFAULT", "CONSTRAINT", "IF",
    "BEGIN", "COMMIT", "ROLLBACK", "TRANSACTION", "GRANT", "REVOKE",
    "EXPLAIN", "ANALYZE", "VERBOSE", "MATERIALIZED", "REFRESH", "COLUMN",
    "COUNT", "SUM", "AVG", "MIN", "MAX", "COALESCE", "NULLIF", "CAST",
    "EXTRACT", "NOW", "CURRENT_DATE", "CURRENT_TIMESTAMP", "CURRENT_TIME",
    "BY", "ASC", "DESC", "NULLS", "FIRST", "LAST", "OVER", "PARTITION",
    "ROW_NUMBER", "RANK", "DENSE_RANK", "LAG", "LEAD", "NTILE",
    "INTERVAL", "DATE", "TIME", "TIMESTAMP", "BOOLEAN", "INTEGER", "TEXT",
    "VARCHAR", "CHAR", "NUMERIC", "FLOAT", "DOUBLE", "REAL", "SERIAL",
    "BIGINT", "SMALLINT", "BIGSERIAL", "TRUE", "FALSE", "VOID",
    "RAISE", "NOTICE", "EXCEPTION", "LANGUAGE", "PLPGSQL", "RETURNS",
    "FUNCTION", "PROCEDURE", "TRIGGER", "BEFORE", "AFTER", "EACH", "ROW",
    "STATEMENT", "EXECUTE", "PERFORM", "DECLARE",
    "REPLACE", "IGNORE", "AUTO_INCREMENT", "COMMENT", "COLLATE",
]

_SQL_KEYWORDS_SET = frozenset(SQL_KEYWORDS)

# Module-level cache: {conn_id: (schemas, tables, schema_tables, table_columns)}
_db_word_cache = {}


def _fetch_db_words(conn_data):
    """
    Query the DB for schema names, table/view names, schema→tables map, and
    table→columns map.  Returns (schemas, tables, schema_tables, table_columns)
    — all empty on any error.  Runs entirely in a background thread.
    """
    if not conn_data:
        return [], [], {}, {}
    code = normalize_connector_code(conn_data.get("code") or conn_data.get("db_type") or "")
    try:
        if code == "SQLITE":
            db_path = conn_data.get("db_path")
            if not db_path:
                return [], [], {}, {}
            conn = sqlite.connect(db_path)
            cur = conn.cursor()
            cur.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' "
                "ORDER BY name"
            )
            tables = [r[0] for r in cur.fetchall()]
            table_columns = {}
            for tbl in tables:
                try:
                    cur.execute(f'PRAGMA table_info("{tbl}")')
                    cols = [r[1] for r in cur.fetchall()]
                    if cols:
                        table_columns[tbl.lower()] = cols
                except Exception:
                    pass
            conn.close()
            return [], tables, {}, table_columns

        elif is_postgres(code):
            if psycopg2 is None:
                return [], [], {}, {}
            pg_conn = db.get_pooled_postgres_connection(
                conn_data,
                application_name="Universal SQL Client (Autocomplete)",
                use_pool=True
            )
            if not pg_conn:
                return [], [], {}, {}
            cur = None
            try:
                cur = pg_conn.cursor()
                cur.execute(
                    "SELECT nspname FROM pg_namespace "
                    "WHERE nspname NOT LIKE 'pg_%' AND nspname NOT IN ('information_schema', 'pg_toast') "
                    "ORDER BY nspname"
                )
                schemas = [r[0] for r in cur.fetchall()]
                cur.execute(
                    "SELECT table_schema, table_name FROM information_schema.tables "
                    "WHERE table_schema NOT IN ('pg_catalog','information_schema', 'pg_toast') "
                    "ORDER BY table_schema, table_name"
                )
                tbl_rows = cur.fetchall()
                cur.execute(
                    "SELECT table_schema, table_name, column_name "
                    "FROM information_schema.columns "
                    "WHERE table_schema NOT IN ('pg_catalog','information_schema', 'pg_toast') "
                    "ORDER BY table_schema, table_name, ordinal_position"
                )
                col_rows = cur.fetchall()
            finally:
                if cur is not None:
                    try:
                        cur.close()
                    except Exception:
                        pass
                db.return_pooled_postgres_connection(conn_data, conn=pg_conn)

            tables = list(set(r[1] for r in tbl_rows))
            schema_tables = {}
            for schema, tbl in tbl_rows:
                schema_tables.setdefault(schema.lower(), []).append(tbl)

            table_columns = {}
            for schema, tbl, col in col_rows:
                table_columns.setdefault(tbl.lower(), []).append(col)
                table_columns.setdefault(f"{schema.lower()}.{tbl.lower()}", []).append(col)

            return schemas, tables, schema_tables, table_columns

        elif code == "UDP":
            schemas = []
            tables = []
            schema_tables = {}
            table_columns = {}
            if conn_data.get("id"):
                try:
                    data_sources = db.get_data_sources_by_connection(conn_data.get("id"))
                    for ds in data_sources:
                        ds_type = (ds.get("source_type") or "").upper()
                        s_name = (ds.get("schema_name") or f"{ds.get('short_name')}_schema").lower()
                        if s_name not in [s.lower() for s in schemas]:
                            schemas.append(s_name)

                        if ds_type == "SQLITE":
                            db_p = ds.get("db_path") or ds.get("file_path")
                            if db_p and os.path.exists(db_p):
                                with sqlite.connect(db_p) as sc:
                                    sc_cur = sc.cursor()
                                    sc_cur.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%';")
                                    sq_tbls = [r[0] for r in sc_cur.fetchall()]
                                    for st in sq_tbls:
                                        if st not in tables:
                                            tables.append(st)
                                        schema_tables.setdefault(s_name, []).append(st)
                                        try:
                                            sc_cur.execute(f'PRAGMA table_info("{st}")')
                                            sc_cols = [r[1] for r in sc_cur.fetchall()]
                                            if sc_cols:
                                                table_columns[st.lower()] = sc_cols
                                                table_columns[f"{s_name}.{st.lower()}"] = sc_cols
                                        except Exception:
                                            pass
                        elif ds_type == "CSV":
                            csv_files = ds.get("csv_files") or []
                            c_path = ds.get("file_path") or ds.get("db_path")
                            if not csv_files and c_path and os.path.exists(c_path):
                                if os.path.isfile(c_path):
                                    csv_files = [{"file_path": c_path, "table_name": os.path.splitext(os.path.basename(c_path))[0]}]
                                elif os.path.isdir(c_path):
                                    for r_root, _, r_files in os.walk(c_path):
                                        for rf in r_files:
                                            if rf.lower().endswith(".csv"):
                                                csv_files.append({"file_path": os.path.join(r_root, rf), "table_name": os.path.splitext(rf)[0]})

                            for cf in csv_files:
                                ct_name = cf.get("table_name")
                                if ct_name:
                                    if ct_name not in tables:
                                        tables.append(ct_name)
                                    schema_tables.setdefault(s_name, []).append(ct_name)
                                    inspected = db.inspect_csv_schema(cf.get("file_path"))
                                    c_cols = [c["name"] for c in inspected.get("columns", [])]
                                    if c_cols:
                                        table_columns[ct_name.lower()] = c_cols
                                        table_columns[f"{s_name}.{ct_name.lower()}"] = c_cols
                except Exception as uds_err:
                    print(f"Notice: UDS autocomplete enrichment notice: {uds_err}")

            return schemas, tables, schema_tables, table_columns

        elif code == "EXCEL":
            schema = db.get_excel_schema(conn_data)
            tables = sorted(schema.keys())
            table_columns = {
                tbl.lower(): [col["name"] for col in info.get("columns", [])]
                for tbl, info in schema.items()
            }
            return [], tables, {}, table_columns

        elif code == "CSV":
            path = conn_data.get("db_path", "")
            if not path or not os.path.isdir(path):
                return [], [], {}, {}
            tables = []
            table_columns = {}
            try:
                for fname in sorted(os.listdir(path)):
                    if fname.lower().endswith(".csv"):
                        tbl = os.path.splitext(fname)[0]
                        tables.append(tbl)
                        try:
                            with open(os.path.join(path, fname), newline="", encoding="utf-8", errors="replace") as f:
                                headers = next(_csv_mod.reader(f), [])
                                cols = [h.strip() for h in headers if h.strip()]
                                if cols:
                                    table_columns[tbl.lower()] = cols
                        except Exception:
                            pass
            except Exception as e:
                print(f"CSV autocomplete fetch error: {e}")
            return [], tables, {}, table_columns

        elif code == "SERVICENOW":
            try:
                from db.servicenow_metadata import fetch_servicenow_tables
                raw = fetch_servicenow_tables(conn_data)
                return [], [t[0] for t in raw], {}, {}
            except Exception as e:
                print(f"ServiceNow autocomplete fetch error: {e}")

        elif is_oracle(code):
            try:
                conn = get_pooled_oracle_connection(conn_data=conn_data)
            except Exception:
                return [], [], {}, {}
            if not conn:
                return [], [], {}, {}
            try:
                cur = conn.cursor()

                # Schemas: all Oracle users — small view, fast
                cur.execute("SELECT username FROM all_users ORDER BY username")
                schemas = [row[0].lower() for row in cur.fetchall()]

                # Tables/views: current user's own objects (user_objects) plus
                # objects in other schemas where the user has SELECT privilege.
                # Avoids scanning the entire all_objects which contains thousands
                # of Oracle-internal system tables the user never queries.
                cur.execute(
                    "SELECT object_type, object_name FROM user_objects "
                    "WHERE object_type IN ('TABLE', 'VIEW') ORDER BY object_name"
                )
                own_rows = cur.fetchall()

                cur.execute(
                    "SELECT DISTINCT tp.table_schema, tp.table_name "
                    "FROM all_tab_privs tp "
                    "WHERE tp.privilege = 'SELECT' AND tp.grantee IN (USER, 'PUBLIC') "
                    "AND tp.table_schema != USER "
                    "ORDER BY tp.table_schema, tp.table_name"
                )
                priv_rows = cur.fetchall()

                # Columns: only the current user's own tables — fast, no filter needed.
                # all_tab_columns without a WHERE is millions of rows on any real Oracle DB.
                cur.execute(
                    "SELECT table_name, column_name "
                    "FROM user_tab_columns ORDER BY table_name, column_id"
                )
                col_rows = cur.fetchall()
            finally:
                conn.close()

            current_user = (conn_data.get("user") or conn_data.get("username") or "").lower()

            # Build table lists
            own_tables = [row[1] for row in own_rows]
            priv_tables = list({row[1] for row in priv_rows})
            tables = list({*own_tables, *priv_tables})

            schema_tables: dict = {}
            if current_user:
                schema_tables[current_user] = own_tables
            for schema, tbl in priv_rows:
                schema_tables.setdefault(schema.lower(), []).append(tbl)

            # Columns keyed by table name and by owner.table
            table_columns: dict = {}
            for tbl, col in col_rows:
                table_columns.setdefault(tbl.lower(), []).append(col)
                if current_user:
                    table_columns.setdefault(f"{current_user}.{tbl.lower()}", []).append(col)

            return schemas, tables, schema_tables, table_columns

    except Exception:
        pass
    return [], [], {}, {}



def fetch_columns(conn_data, table_name):
    """
    Fetch column names for a table from the active connection.
    Returns [] silently on any error.
    """
    if not conn_data or not table_name:
        return []
    code = normalize_connector_code(conn_data.get("code") or conn_data.get("db_type") or "")
    try:
        if code == "SQLITE":
            db_path = conn_data.get("db_path")
            if not db_path:
                return []
            conn = sqlite.connect(db_path)
            cur = conn.cursor()
            cur.execute(f'PRAGMA table_info("{table_name}")')
            rows = cur.fetchall()
            conn.close()
            return [r[1] for r in rows]

        elif is_postgres(code):
            if psycopg2 is None:
                return []
            pg_conn = db.get_pooled_postgres_connection(
                conn_data,
                application_name="Universal SQL Client (Autocomplete)",
                use_pool=True
            )
            if not pg_conn:
                return []
            cur = None
            try:
                cur = pg_conn.cursor()
                clean_tbl = table_name.split(".")[-1]
                if "." in table_name:
                    schema_part = table_name.split(".")[0]
                    cur.execute(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema = %s AND table_name = %s ORDER BY ordinal_position",
                        (schema_part, clean_tbl),
                    )
                else:
                    cur.execute(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_name = %s ORDER BY ordinal_position",
                        (clean_tbl,),
                    )
                rows = cur.fetchall()
                return [r[0] for r in rows]
            finally:
                if cur is not None:
                    try:
                        cur.close()
                    except Exception:
                        pass
                db.return_pooled_postgres_connection(conn_data, conn=pg_conn)

        elif code == "EXCEL":
            schema = db.get_excel_schema(conn_data)
            for tbl, info in schema.items():
                if tbl.lower() == table_name.lower():
                    return [col["name"] for col in info.get("columns", [])]
            return []

        elif code == "CSV":
            path = conn_data.get("db_path", "")
            if not path:
                return []
            csv_file = os.path.join(path, table_name + ".csv")
            if not os.path.isfile(csv_file):
                try:
                    for fname in os.listdir(path):
                        if fname.lower() == table_name.lower() + ".csv":
                            csv_file = os.path.join(path, fname)
                            break
                    else:
                        return []
                except Exception:
                    return []
            try:
                with open(csv_file, newline="", encoding="utf-8", errors="replace") as f:
                    headers = next(_csv_mod.reader(f), [])
                    return [h.strip() for h in headers if h.strip()]
            except Exception:
                pass

        elif code == "SERVICENOW":
            try:
                from db.servicenow_metadata import fetch_servicenow_columns
                cols = fetch_servicenow_columns(conn_data, table_name)
                return [c["name"] for c in cols]
            except Exception:
                pass

        elif is_oracle(code):
            try:
                conn = get_pooled_oracle_connection(conn_data=conn_data)
            except Exception:
                return []
            if not conn:
                return []
            try:
                cur = conn.cursor()
                clean_tbl = table_name.split(".")[-1].upper()
                if "." in table_name:
                    owner = table_name.split(".")[0].upper()
                    cur.execute(
                        "SELECT column_name FROM all_tab_columns "
                        "WHERE owner = :owner AND table_name = :tbl ORDER BY column_id",
                        {"owner": owner, "tbl": clean_tbl},
                    )
                else:
                    cur.execute(
                        "SELECT column_name FROM user_tab_columns "
                        "WHERE table_name = :tbl ORDER BY column_id",
                        {"tbl": clean_tbl},
                    )
                rows = cur.fetchall()
                return [row[0] for row in rows]
            except Exception:
                pass
            finally:
                conn.close()

    except Exception:
        pass
    return []


class CompletionEngine:
    """
    Schema-aware SQL completion engine for CodeEditor.
    No Qt dependency — pure Python + background thread for DB queries.
    """

    def __init__(self):
        self._lock = threading.RLock()
        self._refresh_gen = 0
        self._base_list = list(SQL_KEYWORDS)
        self._active_list = self._base_list
        self._schema_names = []        # kept separate for dot-context detection
        self._schema_tables = {}       # {schema_lower: [table_names]} — pre-fetched
        self._table_columns = {}       # {table_lower: [col_names]}    — pre-fetched
        self._conn_data = None

    def refresh(self, conn_data):
        """
        Rebuild word list (keywords + schema names + table names) for conn_data.
        The DB query runs in a background thread to avoid blocking the UI.
        """
        with self._lock:
            self._refresh_gen += 1
            gen = self._refresh_gen
            self._conn_data = conn_data
            if not conn_data:
                self._base_list = list(SQL_KEYWORDS)
                self._active_list = self._base_list
                self._schema_names = []
                self._schema_tables = {}
                self._table_columns = {}
                return

            conn_id = conn_data.get("id")
            if conn_id and conn_id in _db_word_cache:
                schemas, tables, schema_tables, table_columns = _db_word_cache[conn_id]
                self._schema_names = schemas
                self._schema_tables = schema_tables
                self._table_columns = table_columns
                self._base_list = SQL_KEYWORDS + schemas + tables
                self._active_list = self._base_list
                return

        def _bg():
            schemas, tables, schema_tables, table_columns = _fetch_db_words(conn_data)
            with self._lock:
                if conn_id:
                    _db_word_cache[conn_id] = (schemas, tables, schema_tables, table_columns)
                if gen != self._refresh_gen:
                    return
                self._schema_names = schemas
                self._schema_tables = schema_tables
                self._table_columns = table_columns
                self._base_list = SQL_KEYWORDS + schemas + tables
                self._active_list = self._base_list

        threading.Thread(target=_bg, daemon=True).start()

    def best_match(self, prefix):
        """
        Return the first word in the active list that starts with prefix
        (case-insensitive) and is longer than the prefix. Returns '' if none.
        """
        if not prefix:
            return ""
        p = prefix.lower()
        with self._lock:
            active = list(self._active_list)
        for word in active:
            if word.lower().startswith(p) and len(word) > len(prefix):
                return word
        return ""

    def is_keyword(self, word):
        """Return True if word (any case) is a SQL keyword."""
        return bool(word) and word.upper() in _SQL_KEYWORDS_SET

    def is_schema(self, word):
        """Return True if word matches a known schema name (case-insensitive)."""
        if not word:
            return False
        wl = word.lower()
        with self._lock:
            names = list(self._schema_names)
        return any(s.lower() == wl for s in names)

    def fetch_for_schema_dot(self, conn_data, schema_name):
        """
        Return pre-fetched tables for schema_name and activate them as the
        current completion list. Pure dict lookup — no DB call, no freeze.
        """
        with self._lock:
            tables = list(self._schema_tables.get(schema_name.lower(), []))
            if tables:
                self._active_list = list(tables)
        return tables

    def get_columns_for_table(self, conn_data, table_name):
        """
        Return pre-fetched columns for table_name, or fetch dynamically if missing.
        """
        with self._lock:
            columns = list(self._table_columns.get(table_name.lower(), []))
        if not columns:
            columns = fetch_columns(conn_data, table_name)
            if columns:
                with self._lock:
                    self._table_columns[table_name.lower()] = columns

        if columns:
            with self._lock:
                self._active_list = list(columns)
        return columns

    def activate_dot_mode(self, columns):
        """Activate an arbitrary column list (fallback for non-cached tables)."""
        if columns:
            with self._lock:
                self._active_list = list(columns)

    def reset_active_list(self):
        """Return to keyword + schema + table completion."""
        with self._lock:
            self._active_list = self._base_list
