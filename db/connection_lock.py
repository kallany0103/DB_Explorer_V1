"""Thread-safe connection and cursor proxies for non-thread-safe DB drivers."""

from __future__ import annotations

import threading
from typing import Any


class ThreadSafeCursorProxy:
    """Serializes cursor operations using the owning connection's RLock."""

    def __init__(self, cursor: Any, lock: threading.RLock) -> None:
        self._cursor = cursor
        self._lock = lock

    def execute(self, *args: Any, **kwargs: Any) -> ThreadSafeCursorProxy:
        with self._lock:
            self._cursor.execute(*args, **kwargs)
        return self

    def executemany(self, *args: Any, **kwargs: Any) -> ThreadSafeCursorProxy:
        with self._lock:
            self._cursor.executemany(*args, **kwargs)
        return self

    def fetchone(self) -> Any:
        with self._lock:
            return self._cursor.fetchone()

    def fetchmany(self, size: int | None = None) -> list[Any]:
        with self._lock:
            if size is None:
                return self._cursor.fetchmany()
            return self._cursor.fetchmany(size)

    def fetchall(self) -> list[Any]:
        with self._lock:
            return self._cursor.fetchall()

    def close(self) -> None:
        with self._lock:
            self._cursor.close()

    def __iter__(self) -> ThreadSafeCursorProxy:
        return self

    def __next__(self) -> Any:
        with self._lock:
            return next(self._cursor)

    def __enter__(self) -> ThreadSafeCursorProxy:
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._cursor, name)


class ThreadSafeConnectionProxy:
    """Serializes access to a single connection across worker threads."""

    def __init__(self, conn: Any, lock: threading.RLock | None = None) -> None:
        object.__setattr__(self, "_conn", conn)
        object.__setattr__(self, "_lock", lock or threading.RLock())

    def cursor(self, *args: Any, **kwargs: Any) -> ThreadSafeCursorProxy:
        with self._lock:
            cur = self._conn.cursor(*args, **kwargs)
            return ThreadSafeCursorProxy(cur, self._lock)

    def execute(self, *args: Any, **kwargs: Any) -> ThreadSafeCursorProxy:
        with self._lock:
            sql = args[0].lstrip().upper() if args and isinstance(args[0], str) else ""
            if sql.startswith(("SET ", "USE ", "ATTACH ", "DETACH ", "INSTALL ", "LOAD ")):
                cur = self._conn.execute(*args, **kwargs)
            else:
                cur = self._conn.cursor()
                cur.execute(*args, **kwargs)
            return ThreadSafeCursorProxy(cur, self._lock)

    def executemany(self, *args: Any, **kwargs: Any) -> ThreadSafeCursorProxy:
        with self._lock:
            cur = self._conn.cursor()
            cur.executemany(*args, **kwargs)
            return ThreadSafeCursorProxy(cur, self._lock)

    def commit(self) -> None:
        with self._lock:
            self._conn.commit()

    def rollback(self) -> None:
        with self._lock:
            self._conn.rollback()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def interrupt(self) -> None:
        """Allow out-of-band query cancellation without acquiring the execution lock."""
        if hasattr(self._conn, "interrupt"):
            self._conn.interrupt()

    def cancel(self) -> None:
        """Allow out-of-band query cancellation without acquiring the execution lock."""
        if hasattr(self._conn, "cancel"):
            self._conn.cancel()

    def __enter__(self) -> ThreadSafeConnectionProxy:
        self._conn.__enter__()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> Any:
        with self._lock:
            return self._conn.__exit__(exc_type, exc_val, exc_tb)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn, name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name in ("_conn", "_lock"):
            object.__setattr__(self, name, value)
        else:
            setattr(self._conn, name, value)
