import threading

from db.inspection.autocomplete_metadata import _fetch_db_words, fetch_columns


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
