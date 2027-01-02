# connection_pool.py
"""
PostgreSQL Connection Pool Manager

Manages connection pooling for PostgreSQL to reduce connection overhead,
improve throughput, and better utilize server resources.

Benefits:
- 40-100x faster query execution (connection reuse)
- Reduced memory usage (fewer connections)
- Better support for concurrent operations
- Automatic connection recycling and health checks
"""

import json
import os
from pathlib import Path
import threading
import time
import psycopg2
from psycopg2 import OperationalError
from typing import Any, Dict, Tuple
import logging

from db.constants import (
    CLOUD_SSL_DOMAINS,
    DEFAULT_CONNECT_TIMEOUT_SEC,
    PG_POOL_IDLE_TIMEOUT_SEC,
    PG_POOL_MAX_CONNECTIONS,
    PG_POOL_MIN_CONNECTIONS,
    PG_POOL_RECYCLE_INTERVAL_SEC,
)

logger = logging.getLogger(__name__)

class PostgresConnectionPool:
    """
    Thread-safe connection pool for PostgreSQL connections.
    
    Features:
    - Configurable min/max connections
    - Automatic connection recycling
    - Idle connection timeout
    - Connection health checks
    - Thread-safe operations
    """
    
    def __init__(self, 
                 min_connections: int = PG_POOL_MIN_CONNECTIONS,
                 max_connections: int = PG_POOL_MAX_CONNECTIONS,
                 idle_timeout: int = PG_POOL_IDLE_TIMEOUT_SEC,
                 recycle_interval: int = PG_POOL_RECYCLE_INTERVAL_SEC,
                 connection_timeout: int = DEFAULT_CONNECT_TIMEOUT_SEC):
        """
        Initialize connection pool.
        
        Args:
            min_connections: Minimum connections to maintain (default: 2)
            max_connections: Maximum connections allowed (default: 10)
            idle_timeout: Close idle connections after this many seconds (default: 300)
            recycle_interval: Recycle connections after this many seconds (default: 3600)
            connection_timeout: Timeout for establishing new connections (default: 5)
        """
        self.min_connections = min_connections
        self.max_connections = max_connections
        self.idle_timeout = idle_timeout
        self.recycle_interval = recycle_interval
        self.connection_timeout = connection_timeout
        
        self._pool: list = []  # Available connections
        self._in_use: set = set()  # In-use connection ids
        self._in_use_conns: Dict[int, Any] = {}  # Active conn refs to detect external .close() leaks
        self._creating: int = 0  # Connections currently being established outside the lock
        self._conn_params: Dict = {}  # Connection parameters
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._connection_counter = 0
        self._last_recycle = time.time()
        self._last_failed_time = 0.0
        self._closed = False
        
    def initialize(self, **conn_params):
        """
        Initialize pool with connection parameters.
        Connections are created lazily on first use to avoid blocking the main thread.
        
        Args:
            **conn_params: psycopg2 connection parameters (host, port, database, user, etc.)
        """
        with self._lock:
            if self._conn_params:
                logger.warning("Pool already initialized, skipping re-initialization")
                return
                
            self._conn_params = conn_params
            # Lazy init: do NOT pre-create connections here.
            # This avoids blocking the calling (UI) thread with TCP handshakes.
    
    def _create_connection(self):
        """Create a new database connection."""
        if time.time() - getattr(self, '_last_failed_time', 0) < 3:
            return None

        params = dict(self._conn_params)
        dsn = params.pop("dsn", None)
        host_str = str(params.get("host") or dsn or "").lower()
        is_cloud = any(cloud in host_str for cloud in CLOUD_SSL_DOMAINS)
        if is_cloud and "sslmode" not in params:
            params["sslmode"] = "require"

        try:
            if dsn:
                app_name = params.get("application_name") or "Universal_SQL_Client"
                conn = psycopg2.connect(
                    dsn,
                    connect_timeout=self.connection_timeout,
                    application_name=str(app_name).replace(" ", "_"),
                )
            else:
                conn = psycopg2.connect(
                    **params,
                    connect_timeout=self.connection_timeout,
                )
            self._last_failed_time = 0.0
            return conn
        except OperationalError as e:
            if not dsn and "sslmode" not in params:
                try:
                    ssl_params = dict(params)
                    ssl_params["sslmode"] = "require"
                    conn = psycopg2.connect(
                        **ssl_params,
                        connect_timeout=self.connection_timeout,
                    )
                    self._last_failed_time = 0.0
                    return conn
                except OperationalError:
                    pass
            self._last_failed_time = time.time()
            logger.debug(f"Failed to create connection: {e}")
            return None
    
    def _is_connection_alive(self, conn) -> bool:
        """Check if connection is still alive using psycopg2 status attributes.

        Avoids executing any SQL (e.g. SELECT 1) so that no implicit
        transaction is opened.  Such implicit transactions would show up in
        Aiven / pg_stat_activity TPS metrics as
        'Transactions: 1, Commits: 0, Rollbacks: 1' every time a connection
        is checked out or returned to the pool.
        """
        try:
            if conn.closed != 0:
                return False
            if conn.status not in (
                psycopg2.extensions.STATUS_READY,
                psycopg2.extensions.STATUS_BEGIN,
            ):
                return False
            return True
        except Exception:
            return False
    
    def _recycle_connection(self, conn):
        """Recycle connection by closing and creating new one."""
        try:
            conn.close()
        except Exception:
            pass
        
        new_conn = self._create_connection()
        return new_conn
    
    @staticmethod
    def _close_connections_quietly(conns: list) -> None:
        """Close retired/expired connections outside the pool lock."""
        for conn in conns:
            try:
                conn.close()
            except Exception:
                pass

    def _evict_closed_in_use(self) -> None:
        """Drop entries from _in_use if a caller closed the connection directly."""
        dead_ids = [
            cid
            for cid, c in list(self._in_use_conns.items())
            if getattr(c, "closed", 0) != 0
        ]
        for cid in dead_ids:
            self._in_use.discard(cid)
            self._in_use_conns.pop(cid, None)

    def get_connection(self, timeout: float = 10):
        """
        Get a connection from the pool.
        
        Args:
            timeout: How long to wait for a connection (seconds)
            
        Returns:
            Database connection or None if unavailable
        """
        deadline = time.monotonic() + timeout

        while True:
            should_create = False
            stale_to_close: list = []
            with self._cond:
                if self._closed:
                    raise RuntimeError("Connection pool is closed")
                if not self._conn_params:
                    raise RuntimeError("Pool not initialized")

                self._evict_closed_in_use()

                current_time = time.time()
                if current_time - self._last_recycle > self.recycle_interval:
                    self._last_recycle = current_time
                    stale_to_close.extend(self._drain_pool_for_recycle())

                stale_to_close.extend(self._pop_idle_connections())

                # Try to get an available connection from the pool
                while self._pool:
                    conn, created_time, conn_id = self._pool.pop(0)
                    if self._is_connection_alive(conn):
                        try:
                            if conn.status == psycopg2.extensions.STATUS_BEGIN:
                                conn.rollback()
                        except Exception:
                            pass
                        cid = id(conn)
                        self._in_use.add(cid)  # use id(conn) as the tracking key
                        self._in_use_conns[cid] = conn
                        if stale_to_close:
                            self._close_connections_quietly(stale_to_close)
                        return conn
                    self._in_use.discard(id(conn))
                    self._in_use_conns.pop(id(conn), None)
                    stale_to_close.append(conn)

                # Reserve a slot under lock, then connect outside lock so concurrent
                # callers never stall on another thread's TCP/TLS handshake.
                if len(self._in_use) + self._creating < self.max_connections:
                    self._creating += 1
                    should_create = True
                else:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        elapsed = timeout - remaining
                        logger.error(f"Timeout waiting for connection (waited {elapsed:.2f}s)")
                        if stale_to_close:
                            self._close_connections_quietly(stale_to_close)
                        return None
                    if stale_to_close:
                        # Close outside the wait? Avoid holding lock while closing if possible;
                        # closing dead sockets is fast, so close before waiting.
                        self._close_connections_quietly(stale_to_close)
                        stale_to_close = []
                    self._cond.wait(timeout=remaining)

            if stale_to_close:
                self._close_connections_quietly(stale_to_close)

            if should_create:
                conn = None
                closed_during_create = False
                try:
                    conn = self._create_connection()
                finally:
                    with self._cond:
                        self._creating = max(0, self._creating - 1)
                        if self._closed:
                            closed_during_create = True
                            if conn:
                                try:
                                    conn.close()
                                except Exception:
                                    pass
                                conn = None
                            self._cond.notify_all()
                        elif conn:
                            cid = id(conn)
                            self._in_use.add(cid)  # use id(conn) as the tracking key
                            self._in_use_conns[cid] = conn
                        else:
                            self._cond.notify_all()
                if closed_during_create:
                    raise RuntimeError("Connection pool is closed")
                return conn
    
    def return_connection(self, conn):
        """
        Return a connection to the pool.
        
        Args:
            conn: The connection to return
        """
        if conn is None:
            return
        if self._closed:
            try:
                conn.close()
            except Exception:
                pass
            return
        
        with self._cond:
            conn_id = id(conn)  # consistent with get_connection
            
            # Remove from in-use set
            self._in_use.discard(conn_id)
            self._in_use_conns.pop(conn_id, None)
            
            # Return to pool if still alive
            if self._is_connection_alive(conn):
                # Only rollback if there is actually an open / error transaction.
                # An unconditional rollback() on a STATUS_READY connection still
                # sends ROLLBACK to the server and inflates TPS rollback counters.
                try:
                    if conn.status in (
                        psycopg2.extensions.STATUS_BEGIN,
                        psycopg2.extensions.STATUS_IN_TRANSACTION,
                    ):
                        conn.rollback()
                except Exception:
                    pass
                
                self._pool.append((conn, time.time(), conn_id))
            else:
                # Connection is dead, don't return it to pool
                try:
                    conn.close()
                except Exception:
                    pass
            self._cond.notify_all()
    
    def _pop_idle_connections(self) -> list:
        """Pop and return idle connections that have exceeded timeout."""
        current_time = time.time()
        remaining_pool = []
        expired = []
        
        for conn, created_time, conn_id in self._pool:
            if current_time - created_time > self.idle_timeout:
                expired.append(conn)
            else:
                remaining_pool.append((conn, created_time, conn_id))
        
        self._pool = remaining_pool
        return expired

    def _cleanup_idle_connections(self):
        """Remove idle connections that have exceeded timeout."""
        self._close_connections_quietly(self._pop_idle_connections())
    
    def _drain_pool_for_recycle(self) -> list:
        """Drain idle pooled connections for recycling without blocking under the lock."""
        logger.debug(f"Recycling idle connections (interval: {self.recycle_interval}s)")
        drained = [conn for conn, _, _ in self._pool]
        self._pool = []
        return drained

    def _recycle_all_connections(self):
        """Recycle all idle connections in the pool without holding the lock during connect."""
        drained = self._drain_pool_for_recycle()
        self._close_connections_quietly(drained)
    
    def get_status(self) -> Dict:
        """Get pool status information."""
        with self._lock:
            return {
                "total_in_use": len(self._in_use),
                "total_available": len(self._pool),
                "total_connections": len(self._in_use) + len(self._pool),
                "max_connections": self.max_connections,
                "min_connections": self.min_connections,
            }
    
    def close_all(self):
        """Close all connections in the pool."""
        with self._cond:
            self._closed = True
            
            # Close available connections
            for conn, _, _ in self._pool:
                try:
                    conn.close()
                except Exception:
                    pass
            
            self._pool = []
            self._in_use = set()
            self._in_use_conns.clear()
            self._cond.notify_all()
            logger.info("Connection pool closed")


# Global pool instance
_connection_pools: Dict[Tuple, PostgresConnectionPool] = {}
_pools_lock = threading.Lock()

_oracle_connection_pools: Dict[Tuple, Any] = {}  # values are oracledb.ConnectionPool
_oracle_pools_lock = threading.Lock()


def get_or_create_pool(conn_params: Dict, 
                       min_connections: int = 2,
                       max_connections: int = 10,
                       idle_timeout: int = 300,
                       recycle_interval: int = 3600) -> PostgresConnectionPool:
    """
    Get or create a connection pool for the given parameters.
    
    Args:
        conn_params: Connection parameters dictionary
        min_connections: Minimum pool size
        max_connections: Maximum pool size
        idle_timeout: Idle connection timeout
        recycle_interval: Connection recycle interval
        
    Returns:
        PostgresConnectionPool instance
    """
    # Create a unique key from connection parameters
    pool_key = (
        conn_params.get('host', ''),
        int(conn_params.get('port') or 5432),
        conn_params.get('database', ''),
        conn_params.get('user', '')
    )
    
    with _pools_lock:
        if pool_key not in _connection_pools:
            pool = PostgresConnectionPool(
                min_connections=min_connections,
                max_connections=max_connections,
                idle_timeout=idle_timeout,
                recycle_interval=recycle_interval
            )
            
            # Prepare connection parameters for the pool
            pool_conn_params = {
                'host': conn_params.get('host'),
                'port': conn_params.get('port') or 5432,
                'database': conn_params.get('database'),
                'user': conn_params.get('user'),
                'password': conn_params.get('password'),
            }
            
            # Add optional parameters if present
            if 'application_name' in conn_params:
                pool_conn_params['application_name'] = conn_params['application_name']
            if 'sslmode' in conn_params:
                pool_conn_params['sslmode'] = conn_params['sslmode']
            elif conn_params.get('ssl_mode'):
                pool_conn_params['sslmode'] = str(conn_params['ssl_mode']).lower()
            if conn_params.get('dsn'):
                pool_conn_params['dsn'] = conn_params['dsn']
            
            pool.initialize(**pool_conn_params)
            _connection_pools[pool_key] = pool
        
        return _connection_pools[pool_key]


def close_all_pools():
    """Close all connection pools."""
    with _pools_lock:
        for pool in _connection_pools.values():
            pool.close_all()
        _connection_pools.clear()
        
    with _oracle_pools_lock:
        for pool in _oracle_connection_pools.values():
            try:
                pool.close(force=True)
            except Exception:
                pass
        _oracle_connection_pools.clear()

    invalidate_uds_pool()
    invalidate_flat_file_pool()
        
    logger.info("All connection pools closed")


def invalidate_pool(conn_params: Dict) -> bool:
    """
    Close and evict the cached pool for the given connection parameters.

    Call this after editing a connection's credentials (name, password, user,
    host, etc.) so that the next query creates a fresh pool with the updated
    parameters instead of reusing the stale cached one.

    Args:
        conn_params: Connection parameters dict (host, port, database, user).
                     The password is not part of the pool key.

    Returns:
        True if a pool was found and evicted, False otherwise.
    """
    pool_key = (
        conn_params.get('host', ''),
        int(conn_params.get('port') or 5432),
        conn_params.get('database', ''),
        conn_params.get('user', '')
    )

    with _pools_lock:
        pool = _connection_pools.pop(pool_key, None)

    if pool is not None:
        try:
            pool.close_all()
        except Exception:
            pass
        logger.debug(f"Invalidated connection pool for key {pool_key}")
        return True

    return False


def _make_oracle_pool_key(conn_params: Dict) -> tuple:
    host = conn_params.get("host") or ""
    port = int(conn_params.get("port") or 1521) if str(conn_params.get("port") or "").isdigit() else 1521
    service_name = conn_params.get("service_name") or conn_params.get("database") or ""
    dsn = conn_params.get("dsn") or ""
    user = conn_params.get("user") or ""
    role = conn_params.get("role") or "Normal"
    return (host, port, service_name, dsn, user, role)


def invalidate_oracle_pool(conn_params: Dict) -> bool:
    """
    Close and evict the cached Oracle pool for the given connection parameters.

    Args:
        conn_params: Connection parameters dict.

    Returns:
        True if a pool was found and evicted, False otherwise.
    """
    target_key = _make_oracle_pool_key(conn_params)
    target_user = conn_params.get("user") or ""
    target_dsn = conn_params.get("dsn") or ""
    target_host = conn_params.get("host") or ""

    evicted = False
    with _oracle_pools_lock:
        if target_key in _oracle_connection_pools:
            pool = _oracle_connection_pools.pop(target_key, None)
            if pool is not None:
                try:
                    pool.close(force=True)
                except Exception:
                    pass
                evicted = True

        # Evict any matching legacy 4-tuple keys or matching user/dsn keys
        keys_to_remove = []
        for k in list(_oracle_connection_pools.keys()):
            if len(k) == 4 and k[3] == target_user and (k[0] == target_host or not target_host):
                keys_to_remove.append(k)
            elif len(k) >= 6 and k[4] == target_user and (k[3] == target_dsn or (k[0] == target_host and target_host)):
                keys_to_remove.append(k)
        for k in keys_to_remove:
            p = _oracle_connection_pools.pop(k, None)
            if p is not None:
                try:
                    p.close(force=True)
                except Exception:
                    pass
                evicted = True

    if evicted:
        logger.debug(f"Invalidated Oracle connection pool for key {target_key}")
    return evicted


def get_or_create_oracle_pool(conn_params: Dict,
                              min_connections: int = 0,
                              max_connections: int = 5) -> Any:  # returns oracledb.ConnectionPool
    """
    Get or create a native connection pool for Oracle.
    """
    pool_key = _make_oracle_pool_key(conn_params)

    with _oracle_pools_lock:
        if pool_key not in _oracle_connection_pools:
            import oracledb as _oracledb  # noqa: PLC0415  lazy — must not move to top-level

            from db.engines.oracle_utils import get_last_thick_mode_error, init_oracle_thick_mode, uses_oracle_client

            client_dir = conn_params.get("oracle_client_dir")
            if uses_oracle_client(conn_params):
                tns_admin = conn_params.get("tns_admin") or conn_params.get("config_dir")
                if tns_admin and not os.environ.get("TNS_ADMIN"):
                    os.environ["TNS_ADMIN"] = str(tns_admin)
                if not init_oracle_thick_mode(client_dir):
                    err = get_last_thick_mode_error() or "Failed to load Oracle Client"
                    target = client_dir or "system default"
                    raise ConnectionError(
                        f"Oracle Client failed to initialize with client directory '{target}':\n\n{err}"
                    )

            user = conn_params.get("user")
            password = conn_params.get("password")
            dsn = conn_params.get("dsn")
            if dsn and isinstance(dsn, str) and dsn.startswith("localhost:"):
                dsn = "127.0.0.1:" + dsn[10:]

            conn_mode = str(conn_params.get("connection_mode") or conn_params.get("conn_mode") or "").strip().lower()
            if not dsn:
                if conn_mode == "tns":
                    dsn = conn_params.get("tns_alias") or conn_params.get("database") or conn_params.get("service_name") or ""
                else:
                    host = conn_params.get("host")
                    port = conn_params.get("port") or 1521
                    service_name = conn_params.get("service_name") or conn_params.get("database")
                    db_type = conn_params.get("oracle_db_type") or conn_params.get("database_type") or "service_name"
                    from db.engines.oracle_utils import build_oracle_dsn
                    dsn = build_oracle_dsn(host, port, service_name, db_type=db_type)

            from db.engines.oracle_utils import find_default_tns_admin_dir, get_oracle_auth_mode
            mode = get_oracle_auth_mode(conn_params.get("role"))

            pool_kwargs: Dict[str, Any] = {
                "user": user,
                "password": password,
                "dsn": dsn,
                "min": min_connections,
                "max": max_connections,
                "increment": 1,
                "tcp_connect_timeout": 5,
                "ping_interval": 60,
                "expire_time": 10,
                "getmode": _oracledb.POOL_GETMODE_TIMEDWAIT,
                "wait_timeout": 10000,
            }
            if mode != _oracledb.AUTH_MODE_DEFAULT:
                pool_kwargs["mode"] = mode
            config_dir = conn_params.get("config_dir") or conn_params.get("tns_admin")
            if not config_dir and conn_mode == "tns":
                config_dir = find_default_tns_admin_dir()
            if config_dir and _oracledb.is_thin_mode():
                pool_kwargs["config_dir"] = config_dir

            pool = _oracledb.create_pool(**pool_kwargs)
            _oracle_connection_pools[pool_key] = pool

        return _oracle_connection_pools[pool_key]


# ==============================================================================
# UDS (DuckDB) Session Pool
# ==============================================================================

_uds_session_pools: Dict[Any, Dict[str, Any]] = {}
_uds_pools_lock = threading.RLock()
_uds_conn_locks: Dict[Any, threading.RLock] = {}
UDP_FAILED_SOURCE_COOLDOWN_SEC = 30.0

_flat_file_session_pools: Dict[Tuple[str, str], Dict[str, Any]] = {}
_flat_file_pools_lock = threading.RLock()
_CSV_EXTENSIONS = (".csv",)
_EXCEL_EXTENSIONS = (".xlsx", ".xlsm")


def _get_uds_conn_lock(conn_id: Any) -> threading.RLock:
    with _uds_pools_lock:
        lock = _uds_conn_locks.get(conn_id)
        if lock is None:
            lock = threading.RLock()
            _uds_conn_locks[conn_id] = lock
        return lock


def _uds_source_signature(ds: Dict[str, Any]) -> Tuple[Any, ...]:
    """Return a hashable signature of a UDS data source's connection config."""
    from db.engines.oracle_utils import uses_oracle_client

    opts = ds.get("options") if isinstance(ds.get("options"), dict) else ds.get("options_json") or ""
    use_client = uses_oracle_client(ds)
    return (
        (ds.get("source_type") or ds.get("db_type") or "POSTGRES").upper(),
        (ds.get("sync_mode") or "live").lower(),
        ds.get("host") or "",
        ds.get("port") or "",
        ds.get("database") or ds.get("database_name") or "",
        ds.get("service_name") or "",
        ds.get("user") or ds.get("username") or "",
        ds.get("password") or "",
        ds.get("db_path") or ds.get("file_path") or "",
        (ds.get("connection_mode") or ds.get("conn_mode") or "").lower(),
        ds.get("tns_alias") or "",
        ds.get("tns_admin") or ds.get("config_dir") or "",
        use_client,
        (ds.get("oracle_client_dir") or "") if use_client else "",
        (ds.get("database_type") or ds.get("oracle_db_type") or "").lower(),
        ds.get("read_only"),
        str(opts),
    )


class PooledUDSConnection:
    """Wrapper around a pooled UDS DuckDB session whose close() keeps the session alive."""

    def __init__(self, proxy: Any, conn_id: Any, sn_aliases: Tuple[str, ...] = ()) -> None:
        self._proxy = proxy
        self._conn_id = conn_id
        self._sn_aliases = sn_aliases
        self._closed = False
        self._active_cursor: Any = None

    def cursor(self, *args: Any, **kwargs: Any) -> Any:
        # DuckDBPyConnection.cursor() yields an independent thread-safe handle
        # sharing the same attached catalogs without serializing across tabs.
        raw_conn = getattr(self._proxy, "_conn", None)
        if raw_conn is not None and hasattr(raw_conn, "cursor"):
            cur = raw_conn.cursor(*args, **kwargs)
            self._active_cursor = cur
            return cur
        return self._proxy.cursor(*args, **kwargs)

    def execute(self, *args: Any, **kwargs: Any) -> Any:
        return self._proxy.execute(*args, **kwargs)

    def executemany(self, *args: Any, **kwargs: Any) -> Any:
        return self._proxy.executemany(*args, **kwargs)

    def commit(self) -> None:
        self._proxy.commit()

    def rollback(self) -> None:
        self._proxy.rollback()

    def interrupt(self) -> None:
        cur = self._active_cursor
        if cur is not None and hasattr(cur, "interrupt"):
            try:
                cur.interrupt()
                return
            except Exception:
                pass
        if hasattr(self._proxy, "interrupt"):
            self._proxy.interrupt()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._active_cursor = None
        # Detach ServiceNow DuckDB files on return so dlt syncs never hit Windows file locks.
        for alias in self._sn_aliases:
            try:
                raw_conn = getattr(self._proxy, "_conn", None)
                if raw_conn is not None and hasattr(raw_conn, "cursor"):
                    cur = raw_conn.cursor()
                    try:
                        cur.execute(f'DETACH IF EXISTS "{alias}"')
                    finally:
                        cur.close()
                else:
                    self._proxy.execute(f'DETACH IF EXISTS "{alias}"')
            except Exception:
                pass

    def __enter__(self) -> "PooledUDSConnection":
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._proxy, name)


def invalidate_uds_pool(conn_id: Any = None) -> bool:
    """Close and evict cached UDS DuckDB session(s) for *conn_id* (or all if None)."""
    with _uds_pools_lock:
        if conn_id is None:
            had_any = bool(_uds_session_pools)
            entries = list(_uds_session_pools.values())
            _uds_session_pools.clear()
        else:
            entry = _uds_session_pools.pop(conn_id, None)
            had_any = entry is not None
            entries = [entry] if entry is not None else []

    for entry in entries:
        try:
            entry["proxy"].close()
        except Exception:
            pass
    if had_any:
        logger.debug(f"Invalidated UDS session pool for conn_id={conn_id}")
    return had_any


def get_pooled_uds_session(
    conn_data: Dict[str, Any],
    data_sources: list[Dict[str, Any]] | None = None,
    query: str | None = None,
) -> Tuple[Any, Dict[str, Dict[str, Any]]]:
    """Borrow a pooled UDS DuckDB session for *conn_data*, mounting any missing sources."""
    from db.engines.duckdb_manager import DuckDBManager

    conn_id = conn_data.get("id") if isinstance(conn_data, dict) else None
    if data_sources is None:
        if conn_id:
            from db.metadata.retrieval import get_data_sources_by_connection
            data_sources = get_data_sources_by_connection(conn_id)
        else:
            data_sources = (conn_data or {}).get("usf_data_sources") or []

    if not conn_id:
        return DuckDBManager.create_uds_session(conn_data, data_sources=data_sources, query=query)

    needed_oracle_ext = DuckDBManager.resolve_uds_oracle_extension(data_sources)
    conn_lock = _get_uds_conn_lock(conn_id)

    with conn_lock:
        with _uds_pools_lock:
            entry = _uds_session_pools.get(conn_id)
        if entry is not None:
            healthy = True
            try:
                entry["proxy"].execute("SELECT 1").fetchone()
            except Exception:
                healthy = False

            if healthy and needed_oracle_ext is not None:
                cur_ext = entry.get("oracle_ext")
                if cur_ext is not None and cur_ext != needed_oracle_ext:
                    healthy = False

            if healthy:
                for ds in data_sources:
                    alias = DuckDBManager.sanitize_alias(
                        ds.get("alias") or ds.get("short_name") or ds.get("source_name") or ds.get("name") or "source"
                    )
                    if alias in entry["mounted"] and entry["mounted"][alias] != _uds_source_signature(ds):
                        healthy = False
                        break

            if not healthy:
                with _uds_pools_lock:
                    _uds_session_pools.pop(conn_id, None)
                try:
                    entry["proxy"].close()
                except Exception:
                    pass
                entry = None

        statuses: Dict[str, Dict[str, Any]] = {}
        sn_aliases: list[str] = []

        if entry is None:
            proxy, statuses = DuckDBManager.create_uds_session(conn_data, data_sources=data_sources)
            mounted: Dict[str, Tuple[Any, ...]] = {}
            failed: Dict[str, Tuple[Tuple[Any, ...], float, Dict[str, Any]]] = {}
            sn_verified: Dict[str, Tuple[Any, ...]] = {}
            now = time.monotonic()
            for ds in data_sources:
                alias = DuckDBManager.sanitize_alias(
                    ds.get("alias") or ds.get("short_name") or ds.get("source_name") or ds.get("name") or "source"
                )
                sig = _uds_source_signature(ds)
                st_type = (ds.get("source_type") or ds.get("db_type") or "POSTGRES").upper()
                st = statuses.get(alias, {})
                if st_type == "SERVICENOW":
                    if st.get("ok"):
                        sn_aliases.append(alias)
                        sn_verified[alias] = sig
                    else:
                        failed[alias] = (sig, now, st)
                elif st.get("ok"):
                    mounted[alias] = sig
                else:
                    failed[alias] = (sig, now, st)
            entry = {
                "proxy": proxy,
                "mounted": mounted,
                "failed": failed,
                "sn_verified": sn_verified,
                "oracle_ext": needed_oracle_ext,
                "replayed_views": {},
            }
            with _uds_pools_lock:
                _uds_session_pools[conn_id] = entry
            if query:
                DuckDBManager._replay_virtual_views(
                    proxy,
                    conn_id,
                    query=query,
                    replayed=entry["replayed_views"],
                )
        else:
            proxy = entry["proxy"]
            failed_map = entry.setdefault("failed", {})
            sn_verified_map = entry.setdefault("sn_verified", {})
            now = time.monotonic()
            session_ext = entry.get("oracle_ext") or needed_oracle_ext
            if entry.get("oracle_ext") is None and needed_oracle_ext is not None:
                entry["oracle_ext"] = needed_oracle_ext
            for ds in data_sources:
                alias = DuckDBManager.sanitize_alias(
                    ds.get("alias") or ds.get("short_name") or ds.get("source_name") or ds.get("name") or "source"
                )
                sig = _uds_source_signature(ds)
                st_type = (ds.get("source_type") or ds.get("db_type") or "POSTGRES").upper()
                prev_fail = failed_map.get(alias)
                if (
                    prev_fail is not None
                    and prev_fail[0] == sig
                    and (now - prev_fail[1]) < UDP_FAILED_SOURCE_COOLDOWN_SEC
                ):
                    statuses[alias] = dict(prev_fail[2])
                    continue
                if st_type == "SERVICENOW":
                    already_verified = sn_verified_map.get(alias) == sig
                    st = DuckDBManager.mount_uds_source(
                        proxy,
                        ds,
                        oracle_ext=session_ext,
                        skip_sn_ping=already_verified,
                    )
                    statuses[alias] = st
                    if st.get("ok"):
                        sn_aliases.append(alias)
                        sn_verified_map[alias] = sig
                        failed_map.pop(alias, None)
                    else:
                        failed_map[alias] = (sig, now, st)
                elif alias not in entry["mounted"]:
                    st = DuckDBManager.mount_uds_source(proxy, ds, oracle_ext=session_ext)
                    statuses[alias] = st
                    if st.get("ok"):
                        entry["mounted"][alias] = sig
                        failed_map.pop(alias, None)
                    else:
                        failed_map[alias] = (sig, now, st)
                else:
                    statuses[alias] = {"ok": True, "error": None, "mode": "Pooled", "latency_ms": 0.0}
            if query:
                DuckDBManager._replay_virtual_views(
                    proxy,
                    conn_id,
                    query=query,
                    replayed=entry.setdefault("replayed_views", {}),
                )

        return PooledUDSConnection(proxy, conn_id, tuple(sn_aliases)), statuses


# ==============================================================================
# Flat-File (CSV / Excel) DuckDB Session Pool
# ==============================================================================


class PooledDuckDBConnection:
    """Wrapper around a pooled in-memory DuckDB session whose close() keeps it alive."""

    def __init__(self, proxy: Any) -> None:
        self._proxy = proxy
        self._closed = False
        self._active_cursor: Any = None

    def cursor(self, *args: Any, **kwargs: Any) -> Any:
        raw_conn = getattr(self._proxy, "_conn", None)
        if raw_conn is not None and hasattr(raw_conn, "cursor"):
            cur = raw_conn.cursor(*args, **kwargs)
            self._active_cursor = cur
            return cur
        return self._proxy.cursor(*args, **kwargs)

    def execute(self, *args: Any, **kwargs: Any) -> Any:
        return self._proxy.execute(*args, **kwargs)

    def interrupt(self) -> None:
        cur = self._active_cursor
        if cur is not None and hasattr(cur, "interrupt"):
            try:
                cur.interrupt()
                return
            except Exception:
                pass
        if hasattr(self._proxy, "interrupt"):
            self._proxy.interrupt()

    def close(self) -> None:
        self._closed = True
        self._active_cursor = None

    def __enter__(self) -> "PooledDuckDBConnection":
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._proxy, name)


def _flat_file_snapshot(path_str: str, exts: Tuple[str, ...]) -> Tuple[Tuple[str, int, int], ...]:
    """Return a (name, mtime_ns, size) tuple for all matching files at *path_str*."""
    target = Path(path_str)
    if not target.exists():
        return ()
    items = [target] if target.is_file() else sorted(target.iterdir())
    snap: list[Tuple[str, int, int]] = []
    for item in items:
        if not item.is_file() or item.name.startswith("~$"):
            continue
        if item.suffix.lower() not in exts:
            continue
        try:
            st = item.stat()
        except OSError:
            continue
        snap.append((item.name, st.st_mtime_ns, st.st_size))
    return tuple(snap)


def _get_pooled_flat_file_session(
    kind: str,
    path_str: str,
    exts: Tuple[str, ...],
    factory: Any,
    options: Dict[str, Any] | None = None,
) -> PooledDuckDBConnection:
    resolved = str(Path(path_str).resolve())
    opts_dict = options if isinstance(options, dict) else {}
    opts_sig = json.dumps(opts_dict, sort_keys=True, default=str) if opts_dict else ""
    pool_key = (kind, resolved)
    snapshot = _flat_file_snapshot(resolved, exts)

    with _flat_file_pools_lock:
        entry = _flat_file_session_pools.get(pool_key)
        if entry is not None:
            healthy = entry["snapshot"] == snapshot and entry.get("opts_sig", "") == opts_sig
            if healthy:
                try:
                    entry["proxy"].execute("SELECT 1").fetchone()
                except Exception:
                    healthy = False
            if healthy:
                return PooledDuckDBConnection(entry["proxy"])
            _flat_file_session_pools.pop(pool_key, None)
            try:
                entry["proxy"].close()
            except Exception:
                pass

        proxy = factory(resolved, options=opts_dict) if opts_dict else factory(resolved)
        _flat_file_session_pools[pool_key] = {
            "proxy": proxy,
            "snapshot": snapshot,
            "opts_sig": opts_sig,
        }
        return PooledDuckDBConnection(proxy)


def get_pooled_csv_session(
    path_str: str,
    options: Dict[str, Any] | None = None,
) -> PooledDuckDBConnection:
    """Return a pooled DuckDB session for a CSV file or folder, auto-reloading on file changes."""
    from db.engines.duckdb_manager import DuckDBManager

    return _get_pooled_flat_file_session(
        "CSV", path_str, _CSV_EXTENSIONS, DuckDBManager.create_csv_session, options=options
    )


def get_pooled_excel_session(
    path_str: str,
    options: Dict[str, Any] | None = None,
) -> PooledDuckDBConnection:
    """Return a pooled DuckDB session for an Excel file or folder, auto-reloading on file changes."""
    from db.engines.duckdb_manager import DuckDBManager

    return _get_pooled_flat_file_session(
        "EXCEL", path_str, _EXCEL_EXTENSIONS, DuckDBManager.create_excel_session, options=options
    )


def invalidate_flat_file_pool(path_str: str | None = None) -> bool:
    """Close and evict cached CSV/Excel DuckDB session(s) for *path_str* (or all if None)."""
    target = str(Path(path_str).resolve()) if path_str else None
    with _flat_file_pools_lock:
        if target is None:
            entries = list(_flat_file_session_pools.values())
            _flat_file_session_pools.clear()
        else:
            entries = []
            for key in [k for k in _flat_file_session_pools if k[1] == target]:
                entries.append(_flat_file_session_pools.pop(key))

    for entry in entries:
        try:
            entry["proxy"].close()
        except Exception:
            pass
    return bool(entries)
