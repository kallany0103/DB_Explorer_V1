"""Lightweight generic QThreadPool task runner to eliminate single-use QRunnable subclasses."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal


class TaskSignals(QObject):
    """Qt signals marshaling background task completion back to the UI thread."""

    finished = Signal(object)
    error = Signal(str)
    done = Signal()


class FunctionRunnable(QRunnable):
    """Generic QRunnable that executes a callable and emits TaskSignals."""

    def __init__(
        self,
        fn: Callable[..., Any],
        *args: Any,
        parent: QObject | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__()
        self._fn = fn
        self._args = args
        self._kwargs = kwargs
        self.signals = TaskSignals(parent)

    def run(self) -> None:
        try:
            result = self._fn(*self._args, **self._kwargs)
        except Exception as exc:
            try:
                self.signals.error.emit(str(exc))
            except RuntimeError:
                pass
        else:
            try:
                self.signals.finished.emit(result)
            except RuntimeError:
                pass
        finally:
            try:
                self.signals.done.emit()
            except RuntimeError:
                pass


def run_task(
    fn: Callable[..., Any],
    *args: Any,
    on_success: Callable[[Any], Any] | None = None,
    on_error: Callable[[str], Any] | None = None,
    on_finished: Callable[[], Any] | None = None,
    thread_pool: QThreadPool | None = None,
    parent: QObject | None = None,
    **kwargs: Any,
) -> FunctionRunnable:
    """Schedule ``fn(*args, **kwargs)`` on a QThreadPool and invoke callbacks on the main thread."""
    runnable = FunctionRunnable(fn, *args, parent=parent, **kwargs)
    if on_success is not None:
        runnable.signals.finished.connect(on_success)
    if on_error is not None:
        runnable.signals.error.connect(on_error)
    if on_finished is not None:
        runnable.signals.done.connect(on_finished)

    # Keep TaskSignals alive until done even if caller discards the returned runnable.
    _ACTIVE_SIGNALS.add(runnable.signals)
    runnable.signals.done.connect(lambda sig=runnable.signals: _ACTIVE_SIGNALS.discard(sig))

    pool = thread_pool or QThreadPool.globalInstance()
    pool.start(runnable)
    return runnable


_ACTIVE_SIGNALS: set[TaskSignals] = set()
