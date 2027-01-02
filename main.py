# main.py
import ctypes
import sys
import os
import pathlib
import traceback
import multiprocessing
from utils.installer_hooks import is_first_run
from utils.installer_hooks import run_velopack_app

os.environ["QT_QPA_PLATFORM"] = "windows:darkmode=0"
# Suppress harmless Qt font warnings (legacy bitmap fonts and OpenType script fallbacks for Segoe UI Variable)
_FONT_LOGGING_RULES = "qt.qpa.fonts.warning=false;qt.text.font.db=false;qt.text.font.db.warning=false"
if "QT_LOGGING_RULES" in os.environ:
    os.environ["QT_LOGGING_RULES"] += f";{_FONT_LOGGING_RULES}"
else:
    os.environ["QT_LOGGING_RULES"] = _FONT_LOGGING_RULES

# Fast-path Velopack lifecycle hooks BEFORE importing Qt/UI/DB modules so
# --veloapp-install / --veloapp-uninstall complete instantly and never open a window.
if __name__ == "__main__":
    multiprocessing.freeze_support()  # required for ProcessPoolExecutor in PyInstaller executable
    run_velopack_app()

from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402
from PySide6.QtCore import Qt, QThread, Signal, QEventLoop  # noqa: E402
from PySide6.QtGui import QIcon  # noqa: E402
from widgets.splash_screen import SplashScreen  # noqa: E402
from db.metadata.bootstrap import ensure_hierarchy_db  # noqa: E402
from ui.theme import setup_theme  # noqa: E402
from app_info import APP_MUTEX_NAME, APP_NAME  # noqa: E402
from main_window import MainWindow  # noqa: E402
from utils.logging_setup import setup_logging  # noqa: E402

# The AppMutex name must match the AppMutex directive in Universal_SQL_Client.iss.
# Holding this mutex lets the installer/uninstaller detect a running instance.
# Non-frozen (dev) runs use a separate mutex so they can run alongside an installed build.
_APP_MUTEX_NAME = APP_MUTEX_NAME if getattr(sys, "frozen", False) else f"{APP_MUTEX_NAME}_Dev"
_app_mutex_handle = None


_ERROR_ALREADY_EXISTS = 183


def _focus_existing_instance() -> None:
    """Bring an already-running app window to the foreground on Windows."""
    if sys.platform != "win32":
        return
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.FindWindowW(None, APP_NAME)
        if hwnd:
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            user32.SetForegroundWindow(hwnd)
    except Exception:
        pass


def _acquire_app_mutex() -> bool:
    """Acquire the single-instance mutex. Returns False if another instance is running."""
    global _app_mutex_handle
    if sys.platform != "win32":
        return True
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        ctypes.set_last_error(0)
        _app_mutex_handle = kernel32.CreateMutexW(None, 0, _APP_MUTEX_NAME)
        if ctypes.get_last_error() == _ERROR_ALREADY_EXISTS:
            return False
        return True
    except Exception:
        _app_mutex_handle = None
        return True


class _StartupWorker(QThread):
    """Runs all blocking startup I/O off the main thread."""

    progress: Signal = Signal(str, int)  # (message, percent)
    finished: Signal = Signal()
    failed: Signal = Signal(str)         # traceback string

    def run(self) -> None:
        try:
            self.progress.emit("Bootstrapping database", 25)
            ensure_hierarchy_db()
        except Exception:
            self.failed.emit(traceback.format_exc())
        else:
            self.finished.emit()


def _bring_to_front(window) -> None:
    """Ensure the main window is un-minimized, raised, and brought to the foreground."""
    state = window.windowState()
    if state & Qt.WindowState.WindowMinimized:
        window.setWindowState((state & ~Qt.WindowState.WindowMinimized) | Qt.WindowState.WindowActive)
    else:
        window.setWindowState(state | Qt.WindowState.WindowActive)
    window.show()
    window.raise_()
    window.activateWindow()
    if sys.platform == "win32":
        try:
            hwnd = int(window.winId())
            ctypes.windll.user32.BringWindowToTop(hwnd)
            ctypes.windll.user32.SetForegroundWindow(hwnd)
        except Exception:
            pass


if __name__ == "__main__":

    setup_logging()

    if not _acquire_app_mutex():
        _focus_existing_instance()
        sys.exit(0)

    app = QApplication(sys.argv)

    _icon_path = pathlib.Path(__file__).parent / "assets" / "app_icon.png"
    app.setWindowIcon(QIcon(str(_icon_path)))

    # Apply theme and load bundled fonts before showing the splash screen
    # so splash text never shifts when styles/fonts are applied.
    setup_theme(app)

    skip_splash = is_first_run()
    splash = SplashScreen()
    if not skip_splash:
        splash.show()
        app.processEvents()

    # Run blocking I/O on a worker thread so the main thread stays free
    # to dispatch events — keeping the splash screen fully interactive/draggable.
    loop = QEventLoop()

    worker = _StartupWorker()
    worker.setObjectName("_StartupWorker")
    worker.progress.connect(lambda msg, val: splash.advance(msg, val))
    worker.finished.connect(loop.quit)
    worker.failed.connect(lambda err: (setattr(loop, "_startup_error", err), loop.quit()))
    worker.start()

    loop.exec()  # main thread is free here; splash is fully draggable
    worker.wait(2000)

    if hasattr(loop, "_startup_error"):
        splash.close()
        QMessageBox.critical(
            None,
            "Universal SQL Client — Startup Error",
            f"Startup failed:\n\n{loop._startup_error}",
        )
        sys.exit(1)

    # window construction must stay on the main (GUI) thread
    splash.advance("Initializing main window", 55)
    app.processEvents()

    try:
        window = MainWindow(splash=splash)
        splash.advance("Ready", 100)
        app.processEvents()
        _bring_to_front(window)
        if skip_splash:
            splash.close()
        else:
            splash.fade_close(
                on_finished=lambda: _bring_to_front(window),
                duration=250,
            )
        sys.exit(app.exec())
    except Exception:
        if splash.isVisible():
            splash.close()
        QMessageBox.critical(
            None,
            "Universal SQL Client Error",
            f"An unexpected error occurred during startup:\n\n{traceback.format_exc()}",
        )
        sys.exit(1)
