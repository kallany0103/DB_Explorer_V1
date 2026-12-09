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

import threading
import time
import psycopg2
from psycopg2 import OperationalError
from typing import Any, Dict, Tuple
import logging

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
                 min_connections: int = 2,
                 max_connections: int = 10,
                 idle_timeout: int = 300,
                 recycle_interval: int = 3600,
                 connection_timeout: int = 5):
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
        self._creating: int = 0  # Connections currently being established outside the lock
        self._conn_params: Dict = {}  # Connection parameters
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._connection_counter = 0
        self._last_recycle = time.time()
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
        if time.time() - getattr(self, '_last_failed_time', 0) < 15:
            return None
            
        try:
            conn = psycopg2.connect(
                **self._conn_params,
                connect_timeout=self.connection_timeout
            )
            self._last_failed_time = 0 # reset on success
            return conn
        except OperationalError as e:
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
            with self._cond:
                if self._closed:
                    raise RuntimeError("Connection pool is closed")
                if not self._conn_params:
                    raise RuntimeError("Pool not initialized")

                current_time = time.time()
                if current_time - self._last_recycle > self.recycle_interval:
                    self._recycle_all_connections()
                    self._last_recycle = current_time

                self._cleanup_idle_connections()

                # Try to get an available connection from the pool
                while self._pool:
                    conn, created_time, conn_id = self._pool.pop(0)
                    if self._is_connection_alive(conn):
                        try:
                            if conn.status == psycopg2.extensions.STATUS_BEGIN:
                                conn.rollback()
                        except Exception:
                            pass
                        self._in_use.add(id(conn))  # use id(conn) as the tracking key
                        return conn
                    self._in_use.discard(id(conn))
                    try:
                        conn.close()
                    except Exception:
                        pass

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
                        return None
                    self._cond.wait(timeout=remaining)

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
                            self._in_use.add(id(conn))  # use id(conn) as the tracking key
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
    
    def _cleanup_idle_connections(self):
        """Remove idle connections that have exceeded timeout."""
        current_time = time.time()
        remaining_pool = []
        
        for conn, created_time, conn_id in self._pool:
            if current_time - created_time > self.idle_timeout:
                try:
                    conn.close()
                except Exception:
                    pass
            else:
                remaining_pool.append((conn, created_time, conn_id))
        
        self._pool = remaining_pool
    
    def _recycle_all_connections(self):
        """Recycle all connections in the pool."""
        logger.debug(f"Recycling all connections (interval: {self.recycle_interval}s)")
        
        for conn, created_time, conn_id in self._pool:
            try:
                conn.close()
            except Exception:
                pass
        
        self._pool = []
        
        # Recreate minimum connections
        for _ in range(self.min_connections):
            try:
                conn = self._create_connection()
                if conn:
                    self._pool.append((conn, time.time(), self._connection_counter))
                    self._connection_counter += 1
            except Exception as e:
                logger.warning(f"Failed to recycle connection: {e}")
    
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
                pool.close()
            except Exception:
                pass
        _oracle_connection_pools.clear()

    invalidate_uds_pool()
        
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
                    pool.close()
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
                    p.close()
                except Exception:
                    pass
                evicted = True

    if evicted:
        logger.debug(f"Invalidated Oracle connection pool for key {target_key}")
    return evicted


def get_or_create_oracle_pool(conn_params: Dict,
                              min_connections: int = 2,
                              max_connections: int = 5) -> Any:  # returns oracledb.ConnectionPool
    """
    Get or create a native connection pool for Oracle.
    """
    pool_key = _make_oracle_pool_key(conn_params)

    with _oracle_pools_lock:
        if pool_key not in _oracle_connection_pools:
            import oracledb as _oracledb  # noqa: PLC0415  lazy — must not move to top-level

            from db.oracle_utils import get_last_thick_mode_error, init_oracle_thick_mode, uses_oracle_client

            client_dir = conn_params.get("oracle_client_dir")
            if uses_oracle_client(conn_params):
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

            if not dsn:
                host = conn_params.get("host")
                port = conn_params.get("port") or 1521
                service_name = conn_params.get("service_name") or conn_params.get("database")
                db_type = conn_params.get("oracle_db_type") or "service_name"
                from db.oracle_utils import build_oracle_dsn
                dsn = build_oracle_dsn(host, port, service_name, db_type=db_type)

            from db.oracle_utils import get_oracle_auth_mode
            mode = get_oracle_auth_mode(conn_params.get("role"))

            pool_kwargs: Dict[str, Any] = {
                "user": user,
                "password": password,
                "dsn": dsn,
                "min": min_connections,
                "max": max_connections,
                "increment": 1,
                "tcp_connect_timeout": 5,
            }
            if mode != _oracledb.AUTH_MODE_DEFAULT:
                pool_kwargs["mode"] = mode
            if conn_params.get("config_dir"):
                pool_kwargs["config_dir"] = conn_params.get("config_dir")

            pool = _oracledb.create_pool(**pool_kwargs)
            _oracle_connection_pools[pool_key] = pool

        return _oracle_connection_pools[pool_key]


# ==============================================================================
# UDS (DuckDB) Session Pool
# ==============================================================================

_uds_session_pools: Dict[Any, Dict[str, Any]] = {}
_uds_pools_lock = threading.RLock()


def _uds_source_signature(ds: Dict[str, Any]) -> Tuple[Any, ...]:
    """Return a hashable signature of a UDS data source's connection config."""
    opts = ds.get("options") if isinstance(ds.get("options"), dict) else ds.get("options_json") or ""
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

    def cursor(self, *args: Any, **kwargs: Any) -> Any:
        return self._proxy.cursor(*args, **kwargs)

    def execute(self, *args: Any, **kwargs: Any) -> Any:
        return self._proxy.execute(*args, **kwargs)

    def executemany(self, *args: Any, **kwargs: Any) -> Any:
        return self._proxy.executemany(*args, **kwargs)

    def commit(self) -> None:
        self._proxy.commit()

    def rollback(self) -> None:
        self._proxy.rollback()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        # Detach ServiceNow DuckDB files on return so dlt syncs never hit Windows file locks.
        for alias in self._sn_aliases:
            try:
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
) -> Tuple[Any, Dict[str, Dict[str, Any]]]:
    """Borrow a pooled UDS DuckDB session for *conn_data*, mounting any missing sources."""
    from db.duckdb_manager import DuckDBManager

    conn_id = conn_data.get("id") if isinstance(conn_data, dict) else None
    if data_sources is None:
        if conn_id:
            from db.db_retrieval import get_data_sources_by_connection
            data_sources = get_data_sources_by_connection(conn_id)
        else:
            data_sources = (conn_data or {}).get("usf_data_sources") or []

    if not conn_id:
        return DuckDBManager.create_uds_session(conn_data, data_sources=data_sources)

    with _uds_pools_lock:
        entry = _uds_session_pools.get(conn_id)
        if entry is not None:
            healthy = True
            try:
                entry["proxy"].execute("SELECT 1").fetchone()
            except Exception:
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
            for ds in data_sources:
                alias = DuckDBManager.sanitize_alias(
                    ds.get("alias") or ds.get("short_name") or ds.get("source_name") or ds.get("name") or "source"
                )
                st_type = (ds.get("source_type") or ds.get("db_type") or "POSTGRES").upper()
                if st_type == "SERVICENOW":
                    if statuses.get(alias, {}).get("ok"):
                        sn_aliases.append(alias)
                elif statuses.get(alias, {}).get("ok"):
                    mounted[alias] = _uds_source_signature(ds)
            entry = {"proxy": proxy, "mounted": mounted}
            _uds_session_pools[conn_id] = entry
        else:
            proxy = entry["proxy"]
            for ds in data_sources:
                alias = DuckDBManager.sanitize_alias(
                    ds.get("alias") or ds.get("short_name") or ds.get("source_name") or ds.get("name") or "source"
                )
                st_type = (ds.get("source_type") or ds.get("db_type") or "POSTGRES").upper()
                if st_type == "SERVICENOW":
                    st = DuckDBManager.mount_uds_source(proxy, ds)
                    statuses[alias] = st
                    if st.get("ok"):
                        sn_aliases.append(alias)
                elif alias not in entry["mounted"]:
                    st = DuckDBManager.mount_uds_source(proxy, ds)
                    statuses[alias] = st
                    if st.get("ok"):
                        entry["mounted"][alias] = _uds_source_signature(ds)
                else:
                    statuses[alias] = {"ok": True, "error": None, "mode": "Pooled", "latency_ms": 0.0}

        return PooledUDSConnection(proxy, conn_id, tuple(sn_aliases)), statuses
