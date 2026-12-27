"""Velopack lifecycle hooks for legacy Inno Setup migration and uninstall cleanup."""

from __future__ import annotations

import logging
import os
import pathlib
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass

from app_info import APP_NAME
from app_info import LEGACY_INNO_UNINSTALL_KEY

logger = logging.getLogger(__name__)

_LEGACY_UNINSTALL_FLAGS = ("/VERYSILENT", "/NORESTART", "/SUPPRESSMSGBOXES")
_CREDENTIAL_TARGETS = (
    "Universal SQL Client",
    "access_token@Universal SQL Client",
    "refresh_token@Universal SQL Client",
    "user@Universal SQL Client",
    "avatar@Universal SQL Client",
    "DB Explorer",
    "DB_Explorer_Credentials",
    "QtDBExplorer",
)
_is_first_run = False


@dataclass(frozen=True)
class LegacyInstall:
    """Represents an existing Inno Setup installation discovered in the registry."""

    scope: str  # "user" or "machine"
    uninstall_string: str


@dataclass(frozen=True)
class UninstallSelection:
    """User choices from the uninstall data-removal confirmation dialog."""

    remove_connections: bool = False
    remove_settings: bool = False
    remove_credentials: bool = False


def find_legacy_inno_install() -> LegacyInstall | None:
    """Return the first legacy Inno Setup entry found in HKCU or HKLM, if any."""
    if sys.platform != "win32":
        return None
    import winreg

    search_order = (
        ("user", winreg.HKEY_CURRENT_USER),
        ("machine", winreg.HKEY_LOCAL_MACHINE),
    )
    for scope, hive in search_order:
        try:
            with winreg.OpenKey(hive, LEGACY_INNO_UNINSTALL_KEY) as key:
                value, _ = winreg.QueryValueEx(key, "UninstallString")
                if value and str(value).strip():
                    return LegacyInstall(scope=scope, uninstall_string=str(value).strip())
        except OSError:
            continue
    return None


def parse_uninstall_command(uninstall_string: str) -> tuple[str, list[str]]:
    """Split an Inno Setup UninstallString into (executable, silent_args)."""
    raw = uninstall_string.strip()
    if raw.startswith('"'):
        parts = shlex.split(raw, posix=False)
        exe = parts[0].strip('"')
        extra_args = [p.strip('"') for p in parts[1:]]
    else:
        exe = raw
        extra_args = []
    # Never pass /REMOVEALL=1 so user connections, settings, and credentials stay intact.
    return exe, [*extra_args, *_LEGACY_UNINSTALL_FLAGS]


def uninstall_legacy_inno(legacy: LegacyInstall, timeout_seconds: int = 25) -> bool:
    """Run the legacy Inno Setup uninstaller silently. Returns True if launched cleanly."""
    exe, args = parse_uninstall_command(legacy.uninstall_string)
    if not exe or not pathlib.Path(exe).exists():
        logger.warning("Legacy uninstaller executable not found: %s", exe)
        return False

    try:
        if legacy.scope == "machine" and sys.platform == "win32":
            import ctypes

            params = subprocess.list2cmdline(args)
            rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, None, 0)
            if rc <= 32:
                logger.warning("Elevated legacy uninstall declined or failed (code=%s)", rc)
                return False
            return True

        subprocess.run(
            [exe, *args],
            check=False,
            timeout=timeout_seconds,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return True
    except Exception:
        logger.warning("Failed to run legacy Inno Setup uninstaller", exc_info=True)
        return False


def _build_uninstall_dialog():
    """Construct the Google-style PySide6 uninstall options dialog."""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QIcon
    from PySide6.QtGui import QPixmap
    from PySide6.QtWidgets import QCheckBox
    from PySide6.QtWidgets import QDialog
    from PySide6.QtWidgets import QFrame
    from PySide6.QtWidgets import QHBoxLayout
    from PySide6.QtWidgets import QLabel
    from PySide6.QtWidgets import QPushButton
    from PySide6.QtWidgets import QVBoxLayout
    from PySide6.QtWidgets import QWidget

    dialog = QDialog()
    dialog.setObjectName("uninstallDialog")
    dialog.setWindowTitle(f"Uninstall {APP_NAME}")
    dialog.setWindowFlags(
        Qt.WindowType.Dialog
        | Qt.WindowType.WindowTitleHint
        | Qt.WindowType.WindowCloseButtonHint
        | Qt.WindowType.WindowStaysOnTopHint
    )
    dialog.setFixedWidth(480)
    dialog.setStyleSheet(
        """
        QDialog#uninstallDialog {
            background-color: #FFFFFF;
        }
        QFrame#topAccent {
            background-color: #1A73E8;
            border: none;
        }
        QFrame#rowDivider {
            background-color: #E5E7EB;
            border: none;
        }
        QLabel#dialogTitle {
            color: #202124;
            font-size: 13pt;
            font-weight: 400;
        }
        QLabel#dialogSubtitle {
            color: #5F6368;
            font-size: 9pt;
            font-weight: 400;
        }
        QLabel#sectionHeader {
            color: #9AA0A6;
            font-size: 8pt;
            font-weight: 400;
            letter-spacing: 0.5px;
        }
        QLabel#rowTitle {
            color: #202124;
            font-size: 9.5pt;
            font-weight: 400;
        }
        QLabel#rowDesc {
            color: #5F6368;
            font-size: 8.5pt;
            font-weight: 400;
        }
        QPushButton#confirmBtn {
            background-color: #1A73E8;
            color: #FFFFFF;
            border: none;
            border-radius: 6px;
            padding: 7px 18px;
            font-size: 9pt;
            font-weight: 400;
        }
        QPushButton#confirmBtn:hover {
            background-color: #1557B0;
        }
        QPushButton#confirmBtn[destructive="true"] {
            background-color: #DC2626;
        }
        QPushButton#confirmBtn[destructive="true"]:hover {
            background-color: #B91C1C;
        }
        """
    )

    root = QVBoxLayout(dialog)
    root.setContentsMargins(0, 0, 0, 0)
    root.setSpacing(0)

    accent = QFrame()
    accent.setObjectName("topAccent")
    accent.setFixedHeight(3)
    root.addWidget(accent)

    body = QVBoxLayout()
    body.setContentsMargins(24, 20, 24, 20)
    body.setSpacing(0)
    root.addLayout(body)

    # Header with real app icon
    header_row = QHBoxLayout()
    header_row.setSpacing(14)
    icon_path = pathlib.Path(__file__).resolve().parent.parent / "assets" / "sql_icon.png"
    if icon_path.exists():
        dialog.setWindowIcon(QIcon(str(icon_path)))
        icon_lbl = QLabel()
        icon_lbl.setPixmap(
            QPixmap(str(icon_path)).scaled(
                40,
                40,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )
        icon_lbl.setFixedSize(40, 40)
        header_row.addWidget(icon_lbl, alignment=Qt.AlignmentFlag.AlignTop)

    title_col = QVBoxLayout()
    title_col.setSpacing(2)
    title_lbl = QLabel(f"Removing {APP_NAME}")
    title_lbl.setObjectName("dialogTitle")
    sub_lbl = QLabel(
        "App files are being removed. Select any saved data to delete as well — unchecked items are kept."
    )
    sub_lbl.setObjectName("dialogSubtitle")
    sub_lbl.setWordWrap(True)
    title_col.addWidget(title_lbl)
    title_col.addWidget(sub_lbl)
    header_row.addLayout(title_col, 1)
    body.addLayout(header_row)

    body.addSpacing(20)

    # Section label + Select all
    section_row = QHBoxLayout()
    sec_lbl = QLabel("YOUR DATA")
    sec_lbl.setObjectName("sectionHeader")
    chk_all = QCheckBox("Select all")
    chk_all.setStyleSheet("QCheckBox { color: #5F6368; font-size: 8.5pt; }")
    section_row.addWidget(sec_lbl)
    section_row.addStretch()
    section_row.addWidget(chk_all)
    body.addLayout(section_row)

    body.addSpacing(6)

    def _add_divider() -> None:
        div = QFrame()
        div.setObjectName("rowDivider")
        div.setFixedHeight(1)
        body.addWidget(div)

    def _add_option_row(label_text: str, desc_text: str) -> QCheckBox:
        row_widget = QWidget()
        row_widget.setObjectName("optionRow")
        row_layout = QHBoxLayout(row_widget)
        row_layout.setContentsMargins(0, 10, 0, 10)
        row_layout.setSpacing(10)

        chk = QCheckBox()
        row_layout.addWidget(chk, alignment=Qt.AlignmentFlag.AlignVCenter)

        text_col = QVBoxLayout()
        text_col.setSpacing(1)
        lbl = QLabel(label_text)
        lbl.setObjectName("rowTitle")
        desc = QLabel(desc_text)
        desc.setObjectName("rowDesc")
        desc.setWordWrap(True)
        text_col.addWidget(lbl)
        text_col.addWidget(desc)
        row_layout.addLayout(text_col, 1)

        body.addWidget(row_widget)
        return chk

    _add_divider()
    chk_connections = _add_option_row(
        "Saved Connections & Query History",
        "Database connections, workspaces, and query logs",
    )
    _add_divider()
    chk_settings = _add_option_row(
        "Application Settings & Preferences",
        "User preferences, appearance themes, and console history",
    )
    _add_divider()
    chk_credentials = _add_option_row(
        "Stored Passwords & Credentials",
        "Saved database passwords and authentication tokens",
    )
    _add_divider()

    item_checks = (chk_connections, chk_settings, chk_credentials)

    def _toggle_all(state: int) -> None:
        checked = state == Qt.CheckState.Checked.value
        for c in item_checks:
            c.blockSignals(True)
            c.setChecked(checked)
            c.blockSignals(False)

    def _sync_select_all() -> None:
        chk_all.blockSignals(True)
        chk_all.setChecked(all(c.isChecked() for c in item_checks))
        chk_all.blockSignals(False)

    chk_all.stateChanged.connect(_toggle_all)
    for c in item_checks:
        c.stateChanged.connect(_sync_select_all)

    body.addSpacing(20)

    # Footer button (single clear action — Velopack uninstall cannot be cancelled from a hook)
    footer = QHBoxLayout()
    footer.setSpacing(8)
    footer.addStretch()
    confirm_btn = QPushButton("Keep Data && Finish")
    confirm_btn.setObjectName("confirmBtn")
    confirm_btn.setFixedWidth(190)
    confirm_btn.setProperty("destructive", False)
    confirm_btn.setDefault(True)
    confirm_btn.clicked.connect(dialog.accept)
    footer.addWidget(confirm_btn)
    body.addLayout(footer)

    def _update_confirm_button() -> None:
        has_selection = any(c.isChecked() for c in item_checks)
        confirm_btn.setText(
            "Delete Selected && Finish" if has_selection else "Keep Data && Finish"
        )
        confirm_btn.setProperty("destructive", has_selection)
        confirm_btn.style().unpolish(confirm_btn)
        confirm_btn.style().polish(confirm_btn)

    chk_all.stateChanged.connect(_update_confirm_button)
    for c in item_checks:
        c.stateChanged.connect(_update_confirm_button)

    return dialog, chk_connections, chk_settings, chk_credentials


def _prompt_uninstall_selection() -> UninstallSelection:
    """Show a modern PySide6 dialog letting the user choose which app data to delete."""
    from PySide6.QtWidgets import QApplication
    from PySide6.QtWidgets import QDialog

    from ui.theme import setup_theme

    app = QApplication.instance() or QApplication([])
    setup_theme(app)

    dialog, chk_connections, chk_settings, chk_credentials = _build_uninstall_dialog()
    dialog.adjustSize()
    dialog.show()
    dialog.raise_()
    dialog.activateWindow()

    if dialog.exec() != QDialog.DialogCode.Accepted:
        return UninstallSelection()

    return UninstallSelection(
        remove_connections=chk_connections.isChecked(),
        remove_settings=chk_settings.isChecked(),
        remove_credentials=chk_credentials.isChecked(),
    )


def _delete_stored_credentials() -> None:
    """Remove known application entries from Windows Credential Manager."""
    if sys.platform != "win32":
        return
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    for target in _CREDENTIAL_TARGETS:
        try:
            subprocess.run(
                ["cmdkey.exe", f'/delete:"{target}"'],
                check=False,
                timeout=5,
                creationflags=flags,
            )
        except Exception:
            logger.warning("Failed to delete credential target %s", target, exc_info=True)


def _remove_user_data(selection: UninstallSelection) -> None:
    """Delete only the user data categories explicitly checked by the user."""
    appdata = os.environ.get("APPDATA", "")
    if selection.remove_connections and appdata:
        shutil.rmtree(pathlib.Path(appdata) / APP_NAME, ignore_errors=True)
    if selection.remove_settings:
        if appdata:
            shutil.rmtree(pathlib.Path(appdata) / "DBExplorer", ignore_errors=True)
        if sys.platform == "win32":
            import winreg

            try:
                winreg.DeleteKeyEx(winreg.HKEY_CURRENT_USER, r"Software\DBExplorer")
            except OSError:
                pass
    if selection.remove_credentials:
        _delete_stored_credentials()


def on_after_install(version: str = "") -> None:
    """Velopack hook: remove any legacy Inno Setup installation after installing."""
    del version
    legacy = find_legacy_inno_install()
    if legacy is not None:
        logger.info("Found legacy Inno Setup install (%s); running cleanup.", legacy.scope)
        uninstall_legacy_inno(legacy)


def on_before_uninstall(version: str = "") -> None:
    """Velopack hook: ask whether to remove saved user data before uninstalling."""
    del version
    try:
        selection = _prompt_uninstall_selection()
        if any((selection.remove_connections, selection.remove_settings, selection.remove_credentials)):
            _remove_user_data(selection)
    except Exception:
        logger.warning("Uninstall data prompt failed; keeping user data.", exc_info=True)


def on_first_run(version: str = "") -> None:
    """Velopack hook: mark this launch as the immediate post-install first run."""
    del version
    global _is_first_run
    _is_first_run = True


def is_first_run() -> bool:
    """Return True when Velopack launched the app right after installation."""
    return _is_first_run


def is_velopack_hook_invocation(argv: list[str] | None = None) -> bool:
    """Return True when the executable was invoked by Velopack with a lifecycle flag."""
    args = sys.argv[1:] if argv is None else argv
    return any(arg.startswith("--veloapp-") for arg in args)


def run_velopack_app() -> None:
    """Run Velopack lifecycle handling before Qt initialization."""
    try:
        import velopack
    except ImportError:
        logger.warning("velopack package unavailable; skipping lifecycle hooks.")
        if is_velopack_hook_invocation():
            sys.exit(0)
        return

    (
        velopack.App()
        .on_first_run(on_first_run)
        .on_after_install_fast_callback(on_after_install)
        .on_before_uninstall_fast_callback(on_before_uninstall)
        .run()
    )
    # Safety guard: never fall through to launching the GUI when invoked as a hook.
    if is_velopack_hook_invocation():
        sys.exit(0)
