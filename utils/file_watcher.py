"""Debounced watchdog-based file and directory watcher bridged to Qt signals."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from PySide6.QtCore import QObject, Signal
from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer


class _QtWatchHandler(FileSystemEventHandler):
    """Forwards debounced filesystem events to WorkspaceFileWatcher."""

    def __init__(self, owner: "WorkspaceFileWatcher") -> None:
        super().__init__()
        self._owner = owner

    def on_modified(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self._owner._handle_file_event(str(event.src_path))

    def on_created(self, event: FileSystemEvent) -> None:
        self._owner._handle_dir_or_file_event(str(event.src_path), event.is_directory)

    def on_deleted(self, event: FileSystemEvent) -> None:
        self._owner._handle_dir_or_file_event(str(event.src_path), event.is_directory)

    def on_moved(self, event: FileSystemEvent) -> None:
        self._owner._handle_dir_or_file_event(str(event.src_path), event.is_directory)
        dest = getattr(event, "dest_path", None)
        if dest:
            self._owner._handle_dir_or_file_event(str(dest), event.is_directory)


class WorkspaceFileWatcher(QObject):
    """Watches opened SQL/ERD files and CSV directories off the UI thread."""

    file_modified = Signal(str)
    directory_changed = Signal(str)

    def __init__(self, parent: QObject | None = None, debounce_seconds: float = 0.35) -> None:
        super().__init__(parent)
        self._debounce = debounce_seconds
        self._lock = threading.Lock()
        self._watched_files: set[str] = set()
        self._watched_dirs: set[str] = set()
        self._dir_watches: dict[str, object] = {}
        self._last_emitted: dict[str, float] = {}
        self._ignored_until: dict[str, float] = {}
        self._observer = Observer()
        self._handler = _QtWatchHandler(self)
        self._started = False

    def _ensure_started(self) -> None:
        if not self._started:
            self._observer.start()
            self._started = True

    @staticmethod
    def _norm(path: str) -> str:
        return os.path.normcase(os.path.abspath(path))

    def ignore_path(self, path: str, seconds: float = 1.5) -> None:
        """Temporarily suppress events for *path* (e.g. right after saving it)."""
        if not path:
            return
        with self._lock:
            self._ignored_until[self._norm(path)] = time.monotonic() + seconds

    def watch_file(self, file_path: str) -> None:
        """Start watching *file_path* for external modifications."""
        if not file_path:
            return
        norm_file = self._norm(file_path)
        parent_dir = str(Path(file_path).resolve().parent)
        norm_dir = self._norm(parent_dir)
        if not os.path.isdir(parent_dir):
            return
        with self._lock:
            self._watched_files.add(norm_file)
            self._schedule_dir_locked(parent_dir, norm_dir)

    def unwatch_file(self, file_path: str) -> None:
        """Stop watching *file_path*."""
        if not file_path:
            return
        with self._lock:
            self._watched_files.discard(self._norm(file_path))

    def watch_directory(self, dir_path: str) -> None:
        """Start watching *dir_path* for file additions, removals, or renames."""
        if not dir_path or not os.path.isdir(dir_path):
            return
        norm_dir = self._norm(dir_path)
        with self._lock:
            self._watched_dirs.add(norm_dir)
            self._schedule_dir_locked(dir_path, norm_dir)

    def _schedule_dir_locked(self, dir_path: str, norm_dir: str) -> None:
        if norm_dir in self._dir_watches:
            return
        self._ensure_started()
        watch = self._observer.schedule(self._handler, dir_path, recursive=False)
        self._dir_watches[norm_dir] = watch

    def _should_emit(self, key: str) -> bool:
        now = time.monotonic()
        if now < self._ignored_until.get(key, 0.0):
            return False
        if now - self._last_emitted.get(key, 0.0) < self._debounce:
            return False
        self._last_emitted[key] = now
        return True

    def _handle_file_event(self, src_path: str) -> None:
        norm = self._norm(src_path)
        with self._lock:
            if norm not in self._watched_files or not self._should_emit(f"f:{norm}"):
                return
        self.file_modified.emit(os.path.abspath(src_path))

    def _handle_dir_or_file_event(self, src_path: str, is_directory: bool) -> None:
        parent_dir = os.path.dirname(os.path.abspath(src_path))
        norm_dir = self._norm(parent_dir)
        with self._lock:
            emit_dir = norm_dir in self._watched_dirs and self._should_emit(f"d:{norm_dir}")
        if emit_dir:
            self.directory_changed.emit(parent_dir)
        if not is_directory:
            self._handle_file_event(src_path)

    def stop(self) -> None:
        """Stop the background watchdog observer thread cleanly."""
        if self._started:
            self._observer.stop()
            self._observer.join(timeout=2.0)
            self._started = False
