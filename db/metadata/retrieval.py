#db_retrival.py
import os
import json
import sqlite3 as sqlite
from db.connectors import CATEGORY_PLANE, CONNECTOR_REGISTRY, get_connector_sort_key
from db.db_connections import (
    DB_FILE,
    PooledPostgresConnection,
    get_pooled_postgres_connection,
    return_pooled_postgres_connection,
)
from db.inspection.type_utils import normalize_type  # noqa: F401 – re-exported for backward compatibility
from workers.signals import tracker


def _connection_type_sort_key(row: tuple) -> tuple[int, str]:
    """Return sort key ordering built-in connection types by the connector registry."""
    return get_connector_sort_key(row[1], row[2] or "")

def get_all_connections_from_db():
    """Returns a list of dicts with full hierarchical connection info from usf_connections table."""
    with sqlite.connect(DB_FILE) as conn:
        c = conn.cursor()
        c.execute("""
            SELECT 
                i.id, c.name, c.code, sc.name, i.name, i.short_name, i.host, i.port, 
                i."database", i.db_path, i.user, i.password, instance_url, i.dsn, i.role,
                i.config_json, i.auth_type, i.ssl_mode
            FROM usf_connections i
            LEFT JOIN usf_connection_groups sc ON i.connection_group_id = sc.id
            LEFT JOIN usf_connection_types c ON sc.connection_type_id = c.id
            ORDER BY i.usage_count DESC, c.name, sc.name, i.name
        """)
        rows = c.fetchall()

    connections = []
    for row in rows:
        (connection_id, connection_type_name, code, connection_group_name, connection_name, short_name, host,
         port, dbname, db_path, user, password, instance_url, dsn, role, config_json, auth_type, ssl_mode) = row
        full_name = f"{connection_type_name} -> {connection_group_name} -> {connection_name} ({short_name})"
        cfg = {}
        if config_json:
            try:
                cfg = json.loads(config_json) if isinstance(config_json, str) else dict(config_json)
            except Exception:
                cfg = {}
        conn_entry = {
            "id": connection_id,
            "display_name": full_name,
            "code": code,
            "name": connection_name,
            "short_name": short_name,
            "host": host,
            "port": port,
            "database": dbname,
            "db_path": db_path,
            "user": user,
            "password": password,
            "instance_url": instance_url,
            "dsn": dsn,
            "role": role or "Normal",
            "auth_type": auth_type or "PASSWORD",
            "ssl_mode": ssl_mode or "PREFER",
            "config_json": config_json or "{}",
        }
        if cfg:
            conn_entry.update(cfg)
        connections.append(conn_entry)
    return connections

def get_hierarchy_data():
    """Returns all usf_connection_types, usf_connection_groups, and usf_connections for the main tree view."""
    with sqlite.connect(DB_FILE) as conn:
        c = conn.cursor()
        c.execute("SELECT id, code, name, parent_node FROM usf_connection_types")
        usf_connection_types = sorted(c.fetchall(), key=_connection_type_sort_key)

        data = []
        for connection_type_id, code, connection_type_name, parent_node in usf_connection_types:
            connection_type_data = {
                'id': connection_type_id,
                'code': code,
                'name': connection_type_name,
                'parent_node': parent_node or 'dc',
                'usf_connection_groups': [],
            }
            c.execute(
                "SELECT id, name FROM usf_connection_groups WHERE connection_type_id=?", (connection_type_id,))
            connection_groups = c.fetchall()

            for connection_group_id, connection_group_name in connection_groups:
                connection_group_data = {'id': connection_group_id,
                                         'name': connection_group_name, 'usf_connections': []}
                c.execute(
                    "SELECT id, name, short_name, host, \"database\", \"user\", password, port, dsn, db_path, instance_url, role, config_json, auth_type, ssl_mode FROM usf_connections WHERE connection_group_id=?", (connection_group_id,))
                usf_connections = c.fetchall()
                for connections in usf_connections:
                    connection_id, name, short_name, host, db, user, pwd, port, dsn, db_path, instance_url, role, config_json, auth_type, ssl_mode = connections
                    cfg = {}
                    if config_json:
                        try:
                            cfg = json.loads(config_json) if isinstance(config_json, str) else dict(config_json)
                        except Exception:
                            cfg = {}
                    conn_data = {"id": connection_id, "name": name, "short_name": short_name, "host": host, "database": db,
                                 "user": user, "password": pwd, "port": port, "dsn": dsn, "db_path": db_path, "instance_url": instance_url, "role": role or "Normal", "db_type": code.lower(), "auth_type": auth_type or "PASSWORD", "ssl_mode": ssl_mode or "PREFER", "config_json": config_json or "{}", "usf_data_sources": []}
                    if cfg:
                        conn_data.update(cfg)
                    
                    # Fetch Level 4 data sources for this connection
                    c.execute("""
                        SELECT id, source_name, display_name, source_type, host, port,
                               database_name, username, password, schema_name, service_url,
                               file_path, config_json,
                               linked_connection_id, alias, sync_mode, read_only, options_json
                        FROM usf_data_sources
                        WHERE connection_id=?
                        ORDER BY COALESCE(alias, source_name)
                    """, (connection_id,))
                    ds_rows = c.fetchall()
                    for ds_row in ds_rows:
                        (ds_id, ds_src_name, ds_disp_name, ds_type, ds_host, ds_port,
                         ds_db, ds_user, ds_pwd, ds_schema, ds_url, ds_fpath, ds_cfg,
                         ds_linked_id, ds_alias, ds_sync,
                         ds_ro, ds_opts_raw) = ds_row
                        sel_tables = None
                        if ds_cfg:
                            try:
                                cfg_ds = json.loads(ds_cfg) if isinstance(ds_cfg, str) else ds_cfg
                                if isinstance(cfg_ds, dict):
                                    sel_tables = cfg_ds.get("selected_tables")
                            except Exception:
                                pass
                        opts_dict = {}
                        if ds_opts_raw:
                            try:
                                opts_dict = json.loads(ds_opts_raw) if isinstance(ds_opts_raw, str) else dict(ds_opts_raw)
                            except Exception:
                                opts_dict = {}

                        ds_entry = {
                            "id": ds_id,
                            "connection_id": connection_id,
                            "source_name": ds_src_name,
                            "short_name": ds_src_name,
                            "name": ds_disp_name,
                            "display_name": ds_disp_name,
                            "source_type": ds_type,
                            "host": ds_host,
                            "port": ds_port,
                            "database": ds_db,
                            "database_name": ds_db,
                            "user": ds_user,
                            "username": ds_user,
                            "password": ds_pwd,
                            "schema": ds_schema,
                            "schema_name": ds_schema,
                            "service_url": ds_url,
                            "instance_url": ds_url,
                            "file_path": ds_fpath,
                            "db_path": ds_fpath,
                            "config_json": ds_cfg,
                            "selected_tables": sel_tables,
                            "linked_connection_id": ds_linked_id,
                            "alias": ds_alias or ds_src_name,
                            "sync_mode": ds_sync or "live",
                            "read_only": True if ds_ro is None else bool(ds_ro),
                            "options_json": ds_opts_raw or "{}",
                            "options": opts_dict,
                            "db_type": (ds_type or "postgres").lower(),
                        }
                        if ds_linked_id:
                            ds_entry = _resolve_linked_connection_fields(c, ds_entry, ds_linked_id)
                        conn_data["usf_data_sources"].append(ds_entry)
                    
                    connection_group_data['usf_connections'].append(conn_data)
                connection_type_data['usf_connection_groups'].append(connection_group_data)
            data.append(connection_type_data)
    return data


def get_postgres_state_details(conn_data, active_only=False, application_name=None):
    """Fetches detailed server state with dynamic application name. Uses connection pooling."""
    conn = None
    try:
        db_name = conn_data.get('database', 'unknown_db')
        app_name = application_name or f"Universal SQL Client - {db_name}"

        # Use pooled connection instead of creating new one
        conn = get_pooled_postgres_connection(conn_data, application_name=app_name, use_pool=True)
        if conn:
            conn.set_session(readonly=True, autocommit=True)
            with conn.cursor() as cur:
                # 1. Sessions (Activity)
                session_query = """
                    SELECT 
                        pid, 
                        datname AS "Database",
                        usename AS "User", 
                        CASE 
                            WHEN application_name IS NULL OR application_name = '' THEN 'External / Unknown'
                            ELSE application_name 
                        END AS "Application", 
                        COALESCE(client_addr::text, 'local') || ':' || client_port AS "Client", 
                        backend_start AS "Backend start", 
                        xact_start AS "Transaction start", 
                        state AS "State", 
                        wait_event_type || ': ' || wait_event AS "Wait event",
                        pg_blocking_pids(pid) AS "Blocking PIDs",
                        backend_type AS "Backend type",
                        query_start AS "Query start",
                        state_change AS "State change",
                        CASE 
                            WHEN state != 'idle' OR state_change > now() - interval '10 second' THEN query 
                            ELSE '' 
                        END AS "SQL"
                    FROM pg_stat_activity
                    WHERE pid != pg_backend_pid() 
                      AND datname = current_database()
                      AND backend_type = 'client backend'
                      AND COALESCE(application_name, '') NOT ILIKE '%Universal%SQL%Client%(Dashboard)%'
                      AND COALESCE(application_name, '') NOT ILIKE '%Universal%SQL%Client%(State)%'
                """
                if active_only:
                    session_query = session_query.replace("WHERE", "WHERE (state IS NOT NULL AND (state != 'idle' OR state_change > now() - interval '10 second')) AND")
                
                session_query += " ORDER BY backend_start DESC"
                
                cur.execute(session_query)
                sessions = cur.fetchall()
                session_cols = [desc[0] for desc in cur.description]

                # 2. Locks
                cur.execute("""
                    SELECT 
                        pid, 
                        locktype AS "Lock type", 
                        COALESCE((SELECT n.nspname || '.' || c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE c.oid = relation), relation::text) AS "Target relation", 
                        page AS "Page", 
                        tuple AS "Tuple", 
                        virtualxid AS "vXID", 
                        transactionid AS "XID (target)", 
                        COALESCE((SELECT n.nspname || '.' || c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE c.oid = classid), classid::text) AS "Class", 
                        objid AS "Object ID", 
                        virtualtransaction AS "vXID (owner)",
                        mode AS "Mode", 
                        granted AS "Granted?"
                    FROM pg_locks
                    ORDER BY pid
                """)
                locks = cur.fetchall()
                lock_cols = [desc[0] for desc in cur.description]
                
                return {
                    "sessions": {"columns": session_cols, "data": sessions},
                    "locks": {"columns": lock_cols, "data": locks}
                }
    except Exception as e:
        err_msg = str(e).lower()
        is_conn_err = any(x in err_msg for x in ["closed", "connection", "timeout", "terminated"])
        if not is_conn_err:
            print(f"Error fetching PG state details: {e}")
    finally:
        if conn:
            try:
                # Return connection to pool instead of closing
                return_pooled_postgres_connection(conn_data, conn=conn)
            except Exception:
                pass
    return {"sessions": {"columns": [], "data": []}, "locks": {"columns": [], "data": []}}

def get_sqlite_state_details(conn_data, local_sessions=None):
    """
    Retrieves state for SQLite.
    'sessions' are simulated using open worksheets in the app (passed as local_sessions).
    'locks' are fetched using PRAGMA lock_status.
    """
    db_path = conn_data.get("db_path")
    if not db_path:
        return {"sessions": {"columns": [], "data": []}, "locks": {"columns": [], "data": []}}
        
    session_cols = ["PID", "Source", "State", "Database", "SQL"]
    session_data = []
    
    if local_sessions:
        for s in local_sessions:
            # Expected format: [pid, source, state, db_path, start_time, last_query]
            session_data.append(s)
            
    lock_cols = ["Database", "Lock Status"]
    lock_data = []
    
    try:
        conn = sqlite.connect(db_path, timeout=1.0)
        try:
            cur = conn.cursor()
            # PRAGMA lock_status is a non-standard but often available pragma in some sqlite builds.
            # If it fails, we fall back to a generic 'Connected' status.
            try:
                cur.execute("PRAGMA lock_status")
                lock_data = cur.fetchall()
                if not lock_data:
                    lock_data = [("main", "unlocked")]
            except Exception:
                # Fallback: check if we can get at least the journal mode or sync status
                cur.execute("PRAGMA journal_mode")
                j_mode = cur.fetchone()[0]
                lock_data = [("main", f"Mode: {j_mode.upper()}")]
                
        finally:
            conn.close()
    except Exception:
        pass
        
    return {
        "sessions": {"columns": session_cols, "data": session_data},
        "locks": {"columns": lock_cols, "data": lock_data}
    }

def get_postgres_session_stats(conn_data, current_db_only=False, conn=None):
    """Retrieves session counts, transactions, tuples, and block I/O metrics."""
    res = {}
    should_close = False
    try:
        db_name = conn_data.get("database", "postgres")
        app_name = f"Universal SQL Client - {db_name}"
        
        # Get application-tracked transactions and tuples to filter out system noise
        app_stats = tracker.get_stats()
        
        if conn is None:
            # Use pooled connection instead of creating new one
            conn = get_pooled_postgres_connection(conn_data, application_name=app_name, use_pool=True)
            should_close = True
            if conn:
                conn.set_session(readonly=True, autocommit=True)
            
        if conn:
            with conn.cursor() as cur:
                # 1. Session stats (Isolated try-block)
                try:
                    query_sessions = f"""
                        SELECT 
                            count(*) FILTER (WHERE state IS NOT NULL AND (state != 'idle' OR state_change > now() - interval '10 second'))::int as total_active,
                            count(*) FILTER (WHERE COALESCE(application_name, '') NOT ILIKE '%Universal%SQL%Client%' AND (state IS NOT NULL AND (state != 'idle' OR state_change > now() - interval '10 second')))::int as other_total,
                            count(*) FILTER (WHERE application_name ILIKE '%Universal%SQL%Client%(Worksheet)%' AND (state IS NOT NULL AND (state != 'idle' OR state_change > now() - interval '10 second')))::int as our_active,
                            count(*) FILTER (WHERE COALESCE(application_name, '') NOT ILIKE '%Universal%SQL%Client%' AND (state IS NOT NULL AND (state != 'idle' OR state_change > now() - interval '10 second')))::int as other_active_running
                        FROM pg_stat_activity
                        WHERE backend_type = 'client backend'
                          AND COALESCE(application_name, '') NOT ILIKE '%Universal%SQL%Client%(Dashboard)%'
                          AND COALESCE(application_name, '') NOT ILIKE '%Universal%SQL%Client%(State)%'
                        {"AND datname = current_database()" if current_db_only else ""}
                    """
                    cur.execute(query_sessions)
                    row_sessions = cur.fetchone()
                    res.update({
                        "total_active": row_sessions[0] or 0,
                        "other_total": row_sessions[1] or 0,
                        "our_active": row_sessions[2] or 0,
                        "other_active_running": row_sessions[3] or 0
                    })
                except Exception:
                    res.update({"total_active": 0, "other_total": 0, "our_active": 0, "other_active_running": 0})

                # 2. TPS stats from pg_stat_database (xact_commit/rollback only).
                # NOTE: We only use this view for transaction counts since it's
                # the only source for commit/rollback data. Tuple and block I/O
                # stats from this view are NOT used because they include noise
                # from the dashboard's own system-catalog reads.
                try:
                    query_xact = f"""
                        SELECT 
                            sum(xact_commit)::bigint, sum(xact_rollback)::bigint
                        FROM pg_stat_database
                        {"WHERE datname = current_database()" if current_db_only else ""}
                    """
                    cur.execute(query_xact)
                    row_xact = cur.fetchone()
                    res.update({
                        "xact_commit":   row_xact[0] or 0,
                        "xact_rollback": row_xact[1] or 0,
                        "app_commit":    app_stats["commits"],
                        "app_rollback":  app_stats["rollbacks"],
                        "app_tup_ins":   app_stats["tup_ins"],
                        "app_tup_upd":   app_stats["tup_upd"],
                        "app_tup_del":   app_stats["tup_del"],
                        "app_tup_fet":   app_stats["tup_fet"],
                        "app_tup_ret":   app_stats["tup_ret"],
                        "app_exec_time": app_stats["exec_time"],
                    })
                except Exception:
                    res.update({k: 0 for k in ["xact_commit", "xact_rollback"]})
                    res.update({k: app_stats.get(k.replace("app_",""), 0)
                                for k in ["app_commit","app_rollback","app_tup_ins",
                                          "app_tup_upd","app_tup_del","app_tup_fet",
                                          "app_tup_ret","app_exec_time"]})

                # 3. Tuples In/Out from pg_stat_user_tables.
                # This view only counts actual DML on user tables — no system
                # catalog reads, no autovacuum internal pages, no dashboard noise.
                try:
                    cur.execute("""
                        SELECT
                            sum(n_tup_ins)::bigint,
                            sum(n_tup_upd)::bigint,
                            sum(n_tup_del)::bigint,
                            sum(seq_tup_read)::bigint,
                            sum(idx_tup_fetch)::bigint
                        FROM pg_stat_user_tables
                    """)
                    row_ut = cur.fetchone()
                    if row_ut:
                        res["tup_ins"] = row_ut[0] or 0
                        res["tup_upd"] = row_ut[1] or 0
                        res["tup_del"] = row_ut[2] or 0
                        # tup_ret = rows scanned (seq reads); tup_fet = rows fetched via index
                        res["tup_ret"] = row_ut[3] or 0
                        res["tup_fet"] = row_ut[4] or 0
                    else:
                        res.update({k: 0 for k in ["tup_ins","tup_upd","tup_del","tup_ret","tup_fet"]})
                except Exception:
                    res.update({k: 0 for k in ["tup_ins","tup_upd","tup_del","tup_ret","tup_fet"]})

                # 4. Block I/O from pg_statio_user_tables.
                # Only tracks buffer reads/hits for actual user table heap and
                # index pages — completely ignores system catalog page accesses
                # caused by the dashboard's own monitoring queries.
                try:
                    cur.execute("""
                        SELECT
                            sum(COALESCE(heap_blks_read,0) + COALESCE(idx_blks_read,0)
                                + COALESCE(toast_blks_read,0) + COALESCE(tidx_blks_read,0))::bigint,
                            sum(COALESCE(heap_blks_hit,0)  + COALESCE(idx_blks_hit,0)
                                + COALESCE(toast_blks_hit,0) + COALESCE(tidx_blks_hit,0))::bigint
                        FROM pg_statio_user_tables
                    """)
                    row_io = cur.fetchone()
                    if row_io:
                        res["blks_read"] = row_io[0] or 0
                        res["blks_hit"]  = row_io[1] or 0
                    else:
                        res["blks_read"] = 0
                        res["blks_hit"]  = 0
                except Exception:
                    res["blks_read"] = 0
                    res["blks_hit"]  = 0
                
                return res


                
    except Exception as e:
        err_msg = str(e).lower()
        is_conn_err = any(x in err_msg for x in ["closed", "connection", "timeout", "terminated"])
        if not is_conn_err:
            print(f"Error fetching PG stats: {e}")
        if not should_close and is_conn_err:
            raise e
    finally:
        if should_close and conn:
            try:
                # Return to pool instead of closing
                return_pooled_postgres_connection(conn_data, conn=conn)
            except Exception:
                pass
    return None

def get_sqlite_session_stats(conn_data):
    """Fetches basic SQLite stats. Since SQLite is file-based, stats are limited compared to PG."""
    try:
        db_path = conn_data.get('db_path')
        if not db_path:
            return None
        
        # Get application-tracked transactions and tuples to filter out system noise
        app_stats = tracker.get_stats()
        
        # Use a fresh connection with a short timeout
        conn = sqlite.connect(db_path, timeout=1.0)
        try:
            cur = conn.cursor()
            cur.execute("PRAGMA page_count")
            pages = cur.fetchone()[0]
            
            cur.execute("PRAGMA freelist_count")
            freelist = cur.fetchone()[0]

            # Exact row count summation for accurate "Tuples In"
            # Exclude internal application tables starting with 'usf_'
            cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE 'usf_%'")
            tables = [r[0] for r in cur.fetchall()]
            total_rows = 0
            for table_name in tables:
                try:
                    cur.execute(f'SELECT count(*) FROM "{table_name}"')
                    total_rows += cur.fetchone()[0]
                except Exception:
                    continue
            
            used_pages = pages - freelist
            
            return {
                "sessions_total": 1, 
                "sessions_active": 1,
                "sessions_idle": 0,
                "xact_commit": 0,  # SQLite has no server-side transaction counter
                "xact_rollback": 0,
                "app_commit": app_stats["commits"],
                "app_rollback": app_stats["rollbacks"],
                "app_tup_ins": app_stats["tup_ins"],
                "app_tup_upd": app_stats["tup_upd"],
                "app_tup_del": app_stats["tup_del"],
                "app_tup_fet": app_stats["tup_fet"],
                "app_tup_ret": app_stats["tup_ret"],
                "app_exec_time": app_stats["exec_time"],
                "tup_ins": app_stats["tup_ins"],
                "tup_upd": app_stats["tup_upd"],
                "tup_del": app_stats["tup_del"],
                "tup_fet": app_stats["tup_fet"],
                "tup_ret": app_stats["tup_ret"],
                "blks_read": pages,
                "blks_hit": used_pages
            }
        finally:
            conn.close()
    except Exception:
        return None

def get_postgres_server_logs(conn_data):
    """Fetches up to 100KB of the current Postgres log file."""
    conn = None
    try:
        conn = get_pooled_postgres_connection(conn_data, application_name="Logs viewer", use_pool=True)
        if conn:
            conn.set_session(readonly=True, autocommit=True)
            with conn.cursor() as cur:
                # Check if logging is enabled
                cur.execute("SELECT setting FROM pg_settings WHERE name = 'logging_collector';")
                row = cur.fetchone()
                if not row or row[0] != 'on':
                    return {"status": "error", "message": "logging_collector is off"}
                
                # Fetch logs
                cur.execute("SELECT pg_read_file(pg_current_logfile(), 0, 100000);")
                log_row = cur.fetchone()
                return {"status": "success", "data": log_row[0] if log_row else ""}
    except Exception as e:
        err_msg = str(e).lower()
        if "permission denied" in err_msg or "must be superuser" in err_msg:
            return {"status": "error", "message": "Permission denied: You do not have privileges to read server logs."}
        return {"status": "error", "message": str(e)}
    finally:
        if conn:
            try:
                return_pooled_postgres_connection(conn_data, conn=conn)
            except Exception:
                pass
    return {"status": "error", "message": "Failed to connect"}


def get_connection_types():
    """Returns all available connection types."""
    with sqlite.connect(DB_FILE) as conn:
        c = conn.cursor()
        c.execute("SELECT id, code, name, parent_node FROM usf_connection_types")
        rows = sorted(c.fetchall(), key=_connection_type_sort_key)
        return [{"id": r[0], "code": r[1], "name": r[2], "parent_node": r[3] or "dc"} for r in rows]

def get_groups_by_type(type_id):
    """Returns all connection groups for a specific connection type."""
    with sqlite.connect(DB_FILE) as conn:
        c = conn.cursor()
        c.execute("SELECT id, name FROM usf_connection_groups WHERE connection_type_id = ? ORDER BY name", (type_id,))
        rows = c.fetchall()
        return [{"id": r[0], "name": r[1]} for r in rows]

def _resolve_linked_connection_fields(cursor, ds_entry: dict, linked_conn_id: int) -> dict:
    """Hydrates connection credentials/paths from an existing saved connection."""
    try:
        cursor.execute("""
            SELECT c.id, c.name, c.host, c."database", c."user", c.password, c.port,
                   c.dsn, c.db_path, c.instance_url, c.role, c.config_json,
                   c.auth_type, c.ssl_mode, t.code
            FROM usf_connections c
            JOIN usf_connection_groups g ON g.id = c.connection_group_id
            JOIN usf_connection_types t ON t.id = g.connection_type_id
            WHERE c.id = ?
        """, (linked_conn_id,))
        row = cursor.fetchone()
        if not row:
            return ds_entry
        (_, c_name, c_host, c_db, c_user, c_pwd, c_port, c_dsn, c_db_path,
         c_url, c_role, c_cfg_raw, c_auth, c_ssl, c_type_code) = row
        ds_entry["linked_connection_name"] = c_name
        ds_entry["host"] = c_host or ds_entry.get("host")
        ds_entry["database"] = c_db or ds_entry.get("database")
        ds_entry["database_name"] = ds_entry["database"]
        ds_entry["user"] = c_user or ds_entry.get("user")
        ds_entry["username"] = ds_entry["user"]
        ds_entry["password"] = c_pwd if c_pwd is not None else ds_entry.get("password")
        ds_entry["port"] = c_port or ds_entry.get("port")
        ds_entry["dsn"] = c_dsn or ds_entry.get("dsn")
        ds_entry["db_path"] = c_db_path or ds_entry.get("db_path")
        ds_entry["file_path"] = ds_entry["db_path"]
        ds_entry["instance_url"] = c_url or ds_entry.get("instance_url")
        ds_entry["service_url"] = ds_entry["instance_url"]
        ds_entry["role"] = c_role or "Normal"
        ds_entry["auth_type"] = c_auth or "PASSWORD"
        ds_entry["ssl_mode"] = c_ssl or "PREFER"
        if c_type_code:
            ds_entry["source_type"] = c_type_code.upper()
            ds_entry["db_type"] = c_type_code.lower()
        if c_cfg_raw:
            try:
                c_cfg = json.loads(c_cfg_raw) if isinstance(c_cfg_raw, str) else dict(c_cfg_raw)
                for key in (
                    "service_name",
                    "oracle_db_type",
                    "config_dir",
                    "folder_path",
                    "use_oracle_client",
                    "driver_mode",
                    "oracle_client_dir",
                    "tns_alias",
                    "tns_admin",
                    "conn_mode",
                    "connection_mode",
                ):
                    if key in c_cfg and key not in ds_entry:
                        ds_entry[key] = c_cfg[key]
            except Exception:
                pass
    except Exception:
        pass
    return ds_entry


def get_saved_connections_for_uds() -> list[dict]:
    """Returns all saved non-UDS connections for the UDS 'Link Existing Connection' picker."""
    plane_codes = tuple(s.code.upper() for s in CONNECTOR_REGISTRY if s.category == CATEGORY_PLANE)
    placeholders = ", ".join("?" for _ in plane_codes)
    with sqlite.connect(DB_FILE) as conn:
        c = conn.cursor()
        c.execute(f"""
            SELECT c.id, c.name, c.short_name, c.host, c."database", c."user", c.password,
                   c.port, c.dsn, c.db_path, c.instance_url, c.role, c.config_json,
                   c.auth_type, c.ssl_mode, t.code, t.name, g.name
            FROM usf_connections c
            JOIN usf_connection_groups g ON g.id = c.connection_group_id
            JOIN usf_connection_types t ON t.id = g.connection_type_id
            WHERE UPPER(t.code) NOT IN ({placeholders})
            ORDER BY t.name, c.name
        """, plane_codes)
        results = []
        for row in c.fetchall():
            (cid, name, short_name, host, db_name, user, pwd, port, dsn, db_path,
             url, role, cfg_raw, auth_type, ssl_mode, type_code, type_name, grp_name) = row
            cfg = {}
            if cfg_raw:
                try:
                    cfg = json.loads(cfg_raw) if isinstance(cfg_raw, str) else dict(cfg_raw)
                except Exception:
                    cfg = {}
            item = {
                "id": cid,
                "name": name,
                "short_name": short_name,
                "host": host,
                "database": db_name,
                "user": user,
                "password": pwd,
                "port": port,
                "dsn": dsn,
                "db_path": db_path,
                "instance_url": url,
                "role": role or "Normal",
                "auth_type": auth_type or "PASSWORD",
                "ssl_mode": ssl_mode or "PREFER",
                "type_code": (type_code or "").upper(),
                "db_type": (type_code or "").lower(),
                "type_name": type_name,
                "group_name": grp_name,
                "config_json": cfg_raw or "{}",
            }
            if cfg:
                item.update(cfg)
            results.append(item)
        return results


def get_data_sources_by_connection(connection_id):
    """Returns list of data sources for a connection as dicts."""
    with sqlite.connect(DB_FILE) as conn:
        c = conn.cursor()
        c.execute("""
            SELECT id, connection_id, source_name, display_name, source_type,
                   host, port, database_name, username, password, schema_name,
                   service_url, file_path, config_json,
                   linked_connection_id, alias, sync_mode, read_only, options_json
            FROM usf_data_sources
            WHERE connection_id=?
            ORDER BY COALESCE(alias, source_name)
        """, (connection_id,))
        rows = c.fetchall()
        result = []
        for r in rows:
            sel_tables = None
            cfg: dict = {}
            if r[13]: # config_json
                try:
                    parsed_cfg = json.loads(r[13]) if isinstance(r[13], str) else r[13]
                    if isinstance(parsed_cfg, dict):
                        cfg = parsed_cfg
                        sel_tables = cfg.get("selected_tables")
                except Exception:
                    pass
            opts_dict = {}
            if r[18]:
                try:
                    opts_dict = json.loads(r[18]) if isinstance(r[18], str) else dict(r[18])
                except Exception:
                    opts_dict = {}

            entry = {
                "id": r[0],
                "connection_id": r[1],
                "source_name": r[2],
                "short_name": r[2],
                "display_name": r[3],
                "name": r[3],
                "source_type": r[4],
                "host": r[5],
                "port": r[6],
                "database_name": r[7],
                "database": r[7],
                "username": r[8],
                "user": r[8],
                "password": r[9],
                "schema_name": r[10],
                "schema": r[10],
                "service_url": r[11],
                "instance_url": r[11],
                "file_path": r[12],
                "db_path": r[12],
                "config_json": r[13],
                "selected_tables": sel_tables,
                "linked_connection_id": r[14],
                "alias": r[15] or r[2],
                "sync_mode": r[16] or "live",
                "read_only": True if r[17] is None else bool(r[17]),
                "options_json": r[18] or "{}",
                "options": opts_dict,
                "db_type": (r[4] or "postgres").lower(),
            }
            for key in (
                "service_name",
                "oracle_db_type",
                "database_type",
                "use_oracle_client",
                "driver_mode",
                "oracle_client_dir",
                "tns_alias",
                "tns_admin",
                "conn_mode",
                "connection_mode",
                "ssl_mode",
                "dsn",
            ):
                if key in cfg and key not in entry:
                    entry[key] = cfg[key]
            if r[14]:
                entry = _resolve_linked_connection_fields(c, entry, r[14])
            result.append(entry)
        return result


def get_uds_tables(host_conn_data, cached_schema_data=None):
    """
    Retrieves all available tables and columns for a UDS host connection.
    Supports:
    1. Cached UDS schema data (from schema tree) if provided.
    2. pg_foreign_table on the host PostgreSQL database.
    3. Data sources from SQLite hierarchy.db (usf_data_sources table):
       - SQLite database files directly via sqlite3 (PRAGMA table_info).
       - Tables defined in config_json (selected_tables).
       - CSV data source files.
       - Direct connection to remote PostgreSQL sources with timeout.
    Returns list of dicts:
    [{'server': srv, 'ds_label': label, 'schema': s, 'table': t, 'full_name': f'"{s}"."{t}"', 'columns': [...]}]
    """
    tables = []
    seen_tables = set()  # (ds_label.lower(), table_name.lower())
    host_conn_data = host_conn_data or {}
    conn_id = host_conn_data.get('id')

    # Build server_name -> display_name lookup
    srv_display = {}
    for ds in host_conn_data.get('usf_data_sources', []):
        srv = ds.get('server_name') or ''
        label = ds.get('display_name') or ds.get('name') or ds.get('source_name') or srv
        if srv:
            srv_display[srv] = label

    # 1. First, check cached_schema_data if available (instant UI sync)
    if cached_schema_data and isinstance(cached_schema_data, dict):
        for entry in cached_schema_data.get('data_sources', []):
            ds_data = entry.get('ds_data', {})
            ds_name = ds_data.get('display_name') or ds_data.get('source_name') or ds_data.get('name') or "Data Source"
            srv_name = ds_data.get('server_name') or ds_name
            stype = (ds_data.get('source_type') or 'POSTGRES').upper()
            db_path = ds_data.get('db_path') or ds_data.get('file_path')

            sqlite_cols = {}
            if stype == 'SQLITE' and db_path and os.path.exists(db_path):
                try:
                    with sqlite.connect(db_path) as s_conn:
                        s_cur = s_conn.cursor()
                        for (t_name,) in s_cur.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%'").fetchall():
                            s_cur.execute(f'PRAGMA table_info("{t_name}");')
                            sqlite_cols[t_name.lower()] = [c[1] for c in s_cur.fetchall()]
                except Exception:
                    pass

            for ft in entry.get('foreign_tables', []):
                t_name = ft.get('table_name')
                s_name = ft.get('schema_name', 'public')
                if not t_name:
                    continue
                key = (ds_name.lower(), t_name.lower())
                if key not in seen_tables:
                    seen_tables.add(key)
                    cols = sqlite_cols.get(t_name.lower(), ['id'])
                    tables.append({
                        'server': srv_name,
                        'ds_label': ds_name,
                        'schema': s_name,
                        'table': t_name,
                        'full_name': f'"{s_name}"."{t_name}"',
                        'columns': cols,
                    })

    # 2. Query host PostgreSQL pg_foreign_table (if any FDW tables exist)
    if host_conn_data.get('host') or host_conn_data.get('dsn'):
        try:
            with PooledPostgresConnection(
                host_conn_data,
                application_name="Universal SQL Client (Fetch UDS Tables)",
            ) as conn:
                if conn:
                    cur = conn.cursor()
                    cur.execute("""
                        SELECT fs.srvname, n.nspname, c.relname
                        FROM pg_foreign_table ft
                        JOIN pg_class c ON c.oid = ft.ftrelid
                        JOIN pg_namespace n ON n.oid = c.relnamespace
                        LEFT JOIN pg_foreign_server fs ON fs.oid = ft.ftserver
                        ORDER BY fs.srvname, c.relname;
                    """)
                    rows = cur.fetchall()
                    for server_name, schema_name, table_name in rows:
                        server_name = server_name or "Unknown Server"
                        ds_label = srv_display.get(server_name) or server_name

                        key = (ds_label.lower(), table_name.lower())
                        if key not in seen_tables:
                            try:
                                cur.execute("""
                                    SELECT column_name
                                    FROM information_schema.columns
                                    WHERE table_schema = %s AND table_name = %s
                                    ORDER BY ordinal_position;
                                """, (schema_name, table_name))
                                cols = [r[0] for r in cur.fetchall()]
                            except Exception:
                                cols = ['id']

                            seen_tables.add(key)
                            tables.append({
                                'server': server_name,
                                'ds_label': ds_label,
                                'schema': schema_name,
                                'table': table_name,
                                'full_name': f'"{schema_name}"."{table_name}"',
                                'columns': cols or ['id'],
                            })
                    cur.close()
        except Exception:
            pass

    # 3. Query registered data sources from DB_FILE (usf_data_sources)
    raw_data_sources = get_data_sources_by_connection(conn_id) if conn_id else []
    if not raw_data_sources and host_conn_data.get('usf_data_sources'):
        raw_data_sources = host_conn_data.get('usf_data_sources', [])

    for ds in raw_data_sources:
        ds_name = ds.get('display_name') or ds.get('source_name') or ds.get('name') or "Data Source"
        srv_name = ds.get('server_name') or f"srv_{ds_name.lower().replace(' ', '_')}"
        stype = (ds.get('source_type') or 'POSTGRES').upper()
        db_path = ds.get('db_path') or ds.get('file_path')

        # 3a. SQLite Data Source
        if stype == 'SQLITE' and db_path and os.path.exists(db_path):
            try:
                with sqlite.connect(db_path) as s_conn:
                    s_cur = s_conn.cursor()
                    s_cur.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%' ORDER BY name;")
                    for (t_name,) in s_cur.fetchall():
                        key = (ds_name.lower(), t_name.lower())
                        if key not in seen_tables:
                            seen_tables.add(key)
                            s_cur.execute(f'PRAGMA table_info("{t_name}");')
                            cols = [c[1] for c in s_cur.fetchall()]
                            tables.append({
                                'server': srv_name,
                                'ds_label': ds_name,
                                'schema': 'main',
                                'table': t_name,
                                'full_name': f'"main"."{t_name}"',
                                'columns': cols or ['id'],
                            })
            except Exception:
                pass

        # 3b. Remote PostgreSQL Data Source
        elif stype == 'POSTGRES':
            # Check config_json / selected_tables
            sel_tables = ds.get('selected_tables')
            if not sel_tables and ds.get('config_json'):
                try:
                    cfg = json.loads(ds['config_json']) if isinstance(ds['config_json'], str) else ds['config_json']
                    sel_tables = cfg.get('selected_tables', [])
                except Exception:
                    pass

            if sel_tables:
                for item in sel_tables:
                    if isinstance(item, dict):
                        t_name = item.get('name') or item.get('table_name')
                        s_name = item.get('schema') or item.get('schema_name') or 'public'
                    else:
                        t_name = str(item)
                        s_name = 'public'
                    if t_name:
                        key = (ds_name.lower(), t_name.lower())
                        if key not in seen_tables:
                            seen_tables.add(key)
                            tables.append({
                                'server': srv_name,
                                'ds_label': ds_name,
                                'schema': s_name,
                                'table': t_name,
                                'full_name': f'"{s_name}"."{t_name}"',
                                'columns': ['id'],
                            })
            else:
                remote_tbls = {}
                r_user = ds.get('username') or ds.get('user')
                r_pwd = ds.get('password')
                r_host = ds.get('host')
                r_port = ds.get('port') or 5432
                r_db = ds.get('database_name') or ds.get('database')
                if r_host and r_user and r_db:
                    try:
                        import psycopg2
                        p_conn = psycopg2.connect(
                            host=r_host, port=r_port, user=r_user, password=r_pwd, dbname=r_db,
                            connect_timeout=1
                        )
                        p_cur = p_conn.cursor()
                        p_cur.execute("""
                            SELECT table_name, column_name, table_schema
                            FROM information_schema.columns
                            WHERE table_schema NOT IN ('pg_catalog', 'information_schema')
                            ORDER BY table_name, ordinal_position;
                        """)
                        from collections import defaultdict
                        tbl_dict = defaultdict(lambda: {'schema': 'public', 'cols': []})
                        for r_tbl, r_col, r_sch in p_cur.fetchall():
                            tbl_dict[r_tbl]['schema'] = r_sch
                            tbl_dict[r_tbl]['cols'].append(r_col)
                        remote_tbls = tbl_dict
                        p_conn.close()
                    except Exception:
                        pass

                if remote_tbls:
                    for r_tbl, info in remote_tbls.items():
                        key = (ds_name.lower(), r_tbl.lower())
                        if key not in seen_tables:
                            seen_tables.add(key)
                            tables.append({
                                'server': srv_name,
                                'ds_label': ds_name,
                                'schema': info['schema'],
                                'table': r_tbl,
                                'full_name': f'"{info["schema"]}"."{r_tbl}"',
                                'columns': info['cols'] or ['id'],
                            })

        # 3c. CSV / File Data Source
        elif stype in ('CSV', 'FILE', 'FLAT_FILE'):
            if db_path and os.path.exists(db_path):
                csv_files = []
                if os.path.isfile(db_path):
                    csv_files.append(db_path)
                elif os.path.isdir(db_path):
                    for root, _, files in os.walk(db_path):
                        for f in files:
                            if f.lower().endswith('.csv'):
                                csv_files.append(os.path.join(root, f))
                for cf in csv_files:
                    t_name = os.path.splitext(os.path.basename(cf))[0]
                    key = (ds_name.lower(), t_name.lower())
                    if key not in seen_tables:
                        seen_tables.add(key)
                        cols = ['id']
                        try:
                            import csv
                            with open(cf, 'r', encoding='utf-8', errors='ignore') as f:
                                reader = csv.reader(f)
                                cols = next(reader)
                        except Exception:
                            pass
                        tables.append({
                            'server': srv_name,
                            'ds_label': ds_name,
                            'schema': 'csv_main',
                            'table': t_name,
                            'full_name': f'"csv_main"."{t_name}"',
                            'columns': cols or ['id'],
                        })

    return tables


def get_unified_views_by_connection(connection_id: int) -> list[dict]:
    """Returns stored virtual Unified View definitions for a UDP connection."""
    with sqlite.connect(DB_FILE) as conn:
        c = conn.cursor()
        c.execute(
            """
            SELECT id, connection_id, view_name, schema_name, select_sql
            FROM usf_unified_views
            WHERE connection_id = ?
            ORDER BY schema_name, view_name
            """,
            (connection_id,),
        )
        rows = c.fetchall()
    return [
        {
            "id": r[0],
            "connection_id": r[1],
            "view_name": r[2],
            "schema_name": r[3],
            "select_sql": r[4],
            "object_type": "VIEW",
            "is_virtual": True,
        }
        for r in rows
    ]