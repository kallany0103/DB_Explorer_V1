# widgets/usql_tool/terminal_widget.py
"""Embedded USQL tool widget, providing an interactive Unified Data Source shell."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import qtawesome as qta
from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from db import resource_path
from db.duckdb_manager import DuckDBManager, _discover_excel_sheets
from db.oracle_utils import uses_oracle_client
from ui.components import CompactButton, ToastNotification
from ui.icons import get_icon
from widgets.psql_tool.constants import _APP_DATA_DIR, _HISTORY_FILE, _STYLE
from widgets.psql_tool.editor import _TerminalEdit
from widgets.worksheet.autocomplete import CompletionEngine

_PROMPT_SENTINEL = "__USQL_PROMPT__"
_PROMPT_TEXT = "SQL> "
_PROMPT_DISPLAY = "\x1b[34mSQL>\x1b[0m "

_UDS_BANNER = 'USQL Interactive Shell — enter ".help" for commands.\n'

_UDS_HELP = (
    "\nUSQL Shell Commands:\n"
    "  .databases              List all mounted data sources\n"
    "  .tables [PATTERN]       List tables matching optional pattern\n"
    "  .schema [PATTERN]       Show CREATE statements for tables/views\n"
    "  .mode MODE              Set output format (box, table, csv, json, line, markdown)\n"
    "  .headers on|off         Toggle column headers\n"
    "  .timer on|off           Toggle query execution timing\n"
    "  .maxrows COUNT          Set max rows displayed (default 40, -1 for all)\n"
    "  .nullvalue STRING       Display STRING for NULL values\n"
    "  .read FILE              Execute SQL statements from a file\n"
    "  .once FILE              Write next query result to a file\n"
    "  .output [FILE]          Redirect all output to FILE (omit to reset)\n"
    "  .version                Show USQL engine version\n"
    "  .quit / .exit           Close the USQL shell\n\n"
    "Keyboard Shortcuts:\n"
    "  Up / Down               Navigate command history\n"
    "  Ctrl+L                  Clear terminal\n"
    "  Ctrl+C                  Cancel current input\n"
    "  Ctrl+Shift+C / V        Copy / Paste\n\n"
)

_BRAND_DUCKDB_RE = re.compile(r"\bduckdb\b", re.IGNORECASE)
_BRAND_DUCKBOX_RE = re.compile(r"\bduckbox\b", re.IGNORECASE)


def find_duckdb() -> str | None:
    """Locate the underlying query engine CLI binary in tools/duckdb/ or on PATH."""
    bundled = Path(resource_path("tools/duckdb/duckdb.exe"))
    if bundled.is_file():
        return str(bundled)

    found = shutil.which("duckdb")
    return found or None


def _get_uds_data_sources(conn_data: dict[str, Any]) -> list[dict[str, Any]]:
    """Return configured UDS data sources for *conn_data*."""
    conn_id = conn_data.get("id")
    if conn_id:
        from db.db_retrieval import get_data_sources_by_connection

        return get_data_sources_by_connection(conn_id)
    return conn_data.get("usf_data_sources") or []


def _get_uds_servicenow_sources(conn_data: dict[str, Any]) -> list[tuple[str, str]]:
    """Return (alias, duckdb_path) pairs for ServiceNow sources in *conn_data*."""
    sources: list[tuple[str, str]] = []
    for ds in _get_uds_data_sources(conn_data):
        source_type = (ds.get("source_type") or ds.get("db_type") or "").upper()
        if source_type != "SERVICENOW":
            continue
        alias = DuckDBManager.sanitize_alias(
            ds.get("alias") or ds.get("short_name") or ds.get("source_name") or ds.get("name") or "source"
        )
        linked_id = ds.get("linked_connection_id") or ds.get("id") or "default"
        sn_path = DuckDBManager.get_servicenow_duckdb_path(linked_id)
        sources.append((alias, sn_path))
    return sources


_DISPLAY_TYPE_MAP: dict[str, str] = {
    "CSV": "csv",
    "FILE": "csv",
    "FLAT_FILE": "csv",
    "EXCEL": "excel",
    "XLSX": "excel",
    "SERVICENOW": "servicenow",
    "ORACLE": "oracle",
    "ORACLE_DB": "oracle",
    "ORACLE_FA": "oracle",
    "POSTGRES": "postgres",
    "POSTGRESQL": "postgres",
    "SQLITE": "sqlite",
}


def _build_databases_query(conn_data: dict[str, Any]) -> str:
    """Build the .databases SQL query mapping each mounted alias to its true source type."""
    when_clauses: list[str] = []
    for ds in _get_uds_data_sources(conn_data):
        alias = DuckDBManager.sanitize_alias(
            ds.get("alias") or ds.get("short_name") or ds.get("source_name") or ds.get("name") or "source"
        )
        raw_type = (ds.get("source_type") or ds.get("db_type") or "").upper()
        display_type = _DISPLAY_TYPE_MAP.get(raw_type, raw_type.lower() if raw_type else "")
        if alias and display_type:
            esc_alias = DuckDBManager._escape_sql_literal(alias)
            esc_type = DuckDBManager._escape_sql_literal(display_type)
            when_clauses.append(f"WHEN '{esc_alias}' THEN '{esc_type}'")

    fallback_expr = "CASE WHEN type = 'oracle_scanner' THEN 'oracle' ELSE type END"
    type_expr = (
        f"CASE database_name {' '.join(when_clauses)} ELSE {fallback_expr} END"
        if when_clauses
        else fallback_expr
    )
    return (
        f"SELECT database_name AS source, {type_expr} AS type "
        "FROM duckdb_databases() "
        "WHERE NOT internal AND database_name != 'memory' ORDER BY database_name;"
    )


def _build_uds_init_sql(conn_data: dict[str, Any]) -> str:
    """Build startup SQL to attach all configured UDS sources."""
    data_sources = _get_uds_data_sources(conn_data)
    oracle_ext = DuckDBManager.resolve_uds_oracle_extension(data_sources)

    lines: list[str] = []
    for ds in data_sources:
        alias = DuckDBManager.sanitize_alias(
            ds.get("alias") or ds.get("short_name") or ds.get("source_name") or ds.get("name") or "source"
        )
        source_type = (ds.get("source_type") or ds.get("db_type") or "POSTGRES").upper()
        sync_mode = (ds.get("sync_mode") or "live").lower()

        if source_type in ("CSV", "FILE", "FLAT_FILE"):
            lines.append(f"ATTACH ':memory:' AS \"{alias}\";")
            opts = DuckDBManager._parse_source_options(ds)
            all_varchar = bool(opts.get("all_varchar", False))
            try:
                csv_files = DuckDBManager._discover_csv_files(ds)
            except FileNotFoundError:
                csv_files = []
            for orig_name, path_str in csv_files:
                tbl_name, projection = DuckDBManager.resolve_flat_file_override(opts, orig_name)
                escaped = path_str.replace("\\", "/").replace("'", "''")
                if all_varchar:
                    lines.append(
                        f'CREATE OR REPLACE VIEW "{alias}"."main"."{tbl_name}" AS '
                        f"SELECT {projection} FROM read_csv_auto('{escaped}', all_varchar=true);"
                    )
                else:
                    lines.append(
                        f'CREATE OR REPLACE VIEW "{alias}"."main"."{tbl_name}" AS '
                        f"SELECT {projection} FROM read_csv_auto('{escaped}', all_varchar=false, sample_size=2048);"
                    )
        elif source_type in ("EXCEL", "XLSX"):
            f_path = ds.get("file_path") or ds.get("db_path") or ""
            if f_path and os.path.exists(f_path):
                opts = DuckDBManager._parse_source_options(ds)
                lines.append("INSTALL excel; LOAD excel;")
                lines.append(f"ATTACH ':memory:' AS \"{alias}\";")
                for orig_view, resolved_path, sheet_name in _discover_excel_sheets(f_path):
                    view_name, projection = DuckDBManager.resolve_flat_file_override(opts, orig_view)
                    esc_path = resolved_path.replace("\\", "/").replace("'", "''")
                    esc_sheet = DuckDBManager._escape_sql_literal(sheet_name)
                    lines.append(
                        f'CREATE OR REPLACE VIEW "{alias}"."main"."{view_name}" AS '
                        f"SELECT {projection} FROM read_xlsx('{esc_path}', sheet='{esc_sheet}', header=true);"
                    )
        elif source_type in ("ORACLE", "ORACLE_DB") and sync_mode == "cached":
            lines.append(f'CREATE SCHEMA IF NOT EXISTS "{alias}";')
        elif source_type == "SERVICENOW":
            # Attached on-demand per query so dlt syncs never hit Windows file locks while idle.
            continue
        elif source_type == "SQLITE":
            db_path = ds.get("db_path") or ds.get("file_path") or ""
            if db_path and os.path.exists(db_path):
                lines.extend(DuckDBManager.build_attach_sql(ds, mask_passwords=False))
        else:
            lines.extend(DuckDBManager.build_attach_sql(ds, mask_passwords=False, oracle_ext=oracle_ext))

    return "\n".join([".bail off", ".mode trash", *lines, ".mode box", ".timer on"])


class USQLToolWidget(QWidget):
    """Embedded white-labeled USQL terminal tab widget."""

    feature_key = "terminal_psql"

    _output_received = Signal(str)
    terminal_closed = Signal()

    def __init__(self, conn: dict, engine_bin_path: str = "") -> None:
        super().__init__()
        self._conn: dict = conn or {}
        self._engine_bin_path = engine_bin_path
        self._init_sql_path: str | None = None

        self._history: list[str] = []
        self._history_index: int = 0
        self._pending_sql: str = ""
        self._session_history_key: str = ""
        self._current_db: str = (
            self._conn.get("name") or self._conn.get("short_name") or "Workspace"
        )
        self._completion_engine: CompletionEngine | None = None

        self._proc: subprocess.Popen[str] | None = None
        self._reader_thread: threading.Thread | None = None
        self._running = False
        self._spawn_time: float = 0.0
        self._first_prompt_pos: int = 0
        self._sn_sources: list[tuple[str, str]] = []
        self._sn_attached: bool = False
        self._output_received.connect(self._on_output_received)

        self._build_ui()
        self.setStyleSheet(_STYLE)
        self._load_history()
        self._start_session()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        root.addWidget(self._make_header())
        root.addWidget(self._make_error_banner())

        self._term = _TerminalEdit()
        self._term.command_entered.connect(self._on_command_entered)
        self._term.history_up.connect(self._on_history_up)
        self._term.history_down.connect(self._on_history_down)
        self._term.interrupt.connect(self._on_interrupt)
        root.addWidget(self._term, 1)

        self._spinner_overlay = self._make_spinner_badge()
        self._spinner_overlay.hide()

    def _make_spinner_badge(self) -> QFrame:
        badge = QFrame(self._term.viewport())
        badge.setObjectName("spinner_badge")
        badge.setStyleSheet(
            "QFrame#spinner_badge { background: transparent; border: none; }"
        )
        lay = QHBoxLayout(badge)
        lay.setContentsMargins(12, 6, 14, 6)
        lay.setSpacing(8)
        icon_btn = QToolButton(badge)
        icon_btn.setStyleSheet("border: none; background: transparent; padding: 0;")
        icon_btn.setIcon(qta.icon("msc.loading", color="#0284c7", animation=qta.Spin(icon_btn)))
        icon_btn.setIconSize(QSize(24, 24))
        self._spinner_lbl = QLabel("Connecting…", badge)
        self._spinner_lbl.setStyleSheet("border: none; background: transparent; color: #1e293b; font-size: 10.5pt;")
        lay.addWidget(icon_btn)
        lay.addWidget(self._spinner_lbl)
        return badge

    def _center_spinner(self) -> None:
        vp = self._term.viewport()
        self._spinner_overlay.adjustSize()
        self._spinner_overlay.move(
            max(0, (vp.width() - self._spinner_overlay.width()) // 2),
            max(0, (vp.height() - self._spinner_overlay.height()) // 2),
        )

    def _show_spinner(self, text: str = "Connecting…") -> None:
        self._spinner_lbl.setText(text)
        self._center_spinner()
        self._spinner_overlay.show()
        self._spinner_overlay.raise_()

    def _hide_spinner(self) -> None:
        self._spinner_overlay.hide()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._spinner_overlay.isVisible():
            self._center_spinner()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._spinner_overlay.isVisible():
            self._center_spinner()

    def _make_header(self) -> QWidget:
        header = QWidget()
        header.setObjectName("term_header")
        header.setFixedHeight(36)
        layout = QHBoxLayout(header)
        layout.setContentsMargins(10, 4, 8, 4)
        layout.setSpacing(6)

        self._conn_lbl = QLabel(self._conn_label_text())
        self._conn_lbl.setObjectName("term_conn_lbl")
        layout.addWidget(self._conn_lbl)
        layout.addStretch()

        for icon_key, label, slot in (
            ("mdi.database-outline", "Sources", lambda: self._run_quick_command(".databases")),
            ("msc.copy", "Copy Output", self._copy_output),
            ("msc.trash", "Clear", self._clear),
            ("msc.sync", "Reconnect", self._reconnect),
        ):
            btn = CompactButton(get_icon(icon_key, color="#4b5563"), label)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.clicked.connect(slot)
            layout.addWidget(btn)

        return header

    def _make_error_banner(self) -> QFrame:
        self._err_frame = QFrame()
        self._err_frame.setObjectName("term_err_frame")
        self._err_frame.setVisible(False)
        layout = QHBoxLayout(self._err_frame)
        layout.setContentsMargins(0, 0, 0, 0)
        self._err_lbl = QLabel()
        self._err_lbl.setObjectName("term_err_lbl")
        self._err_lbl.setWordWrap(True)
        layout.addWidget(self._err_lbl)
        return self._err_frame

    def _conn_label_text(self) -> str:
        return f"USQL Shell  ·  {self._current_db}"

    def _cleanup_init_sql(self) -> None:
        if self._init_sql_path and os.path.exists(self._init_sql_path):
            try:
                os.remove(self._init_sql_path)
            except OSError:
                pass
        self._init_sql_path = None

    def _start_session(self, reset_ui: bool = True, spinner_text: str = "Connecting…") -> None:
        self._first_prompt_pos = 0
        self._pending_sql = ""
        if reset_ui:
            self._term.setPlainText(_UDS_BANNER)
            self._term.reset_input_start()

        self._hide_error()
        self._show_spinner(spinner_text)

        engine_path = self._engine_bin_path or find_duckdb()
        if not engine_path:
            self._hide_spinner()
            self._show_error("Could not locate USQL shell engine executable.")
            self._term.append_output("\nERROR: Could not locate USQL shell engine executable.\n")
            return

        cmd = [engine_path, "-interactive"]

        self._cleanup_init_sql()
        self._sn_sources = _get_uds_servicenow_sources(self._conn)
        self._sn_attached = False
        init_sql = _build_uds_init_sql(self._conn)
        if init_sql.strip():
            with tempfile.NamedTemporaryFile(
                mode="w", suffix=".sql", encoding="utf-8", delete=False
            ) as tmp:
                tmp.write(init_sql)
                self._init_sql_path = tmp.name
            cmd.extend(["-init", self._init_sql_path])

        proc_env = os.environ.copy()
        for ds in _get_uds_data_sources(self._conn):
            stype = (ds.get("source_type") or ds.get("db_type") or "").upper()
            if (
                stype in ("ORACLE", "ORACLE_DB")
                and (ds.get("sync_mode") or "live").lower() != "cached"
                and uses_oracle_client(ds)
            ):
                DuckDBManager.apply_oracle_client_env(ds, env=proc_env)

        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        try:
            self._proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                env=proc_env,
                creationflags=creationflags,
            )
            self._running = True
            self._spawn_time = time.time()

            self._reader_thread = threading.Thread(
                target=self._proc_reader, args=(self._proc,), daemon=True
            )
            self._reader_thread.start()

            if self._proc.stdin:
                self._proc.stdin.write(f".print {_PROMPT_SENTINEL}\n")
                self._proc.stdin.flush()

            self._completion_engine = CompletionEngine()
            _conn_uds = {**self._conn, "code": "UDP"}
            self._completion_engine.refresh(_conn_uds)
            self._term.set_engine(self._completion_engine, _conn_uds)
        except Exception as e:
            self._hide_spinner()
            self._cleanup_init_sql()
            self._show_error(f"Failed to start USQL shell: {e}")
            self._term.append_output(f"\nERROR: Failed to start USQL shell: {e}\n")

    @staticmethod
    def _sanitize_output_line(line: str) -> str | None:
        """Filter engine branding/hints and format errors cleanly."""
        stripped = line.strip()
        lower = stripped.lower()
        if (
            lower.startswith("duckdb v")
            or lower.startswith('enter ".help" for usage hints')
            or lower.startswith("hint: -agent ")
            or lower.startswith("-- loading resources from ")
        ):
            return None

        cleaned = _BRAND_DUCKDB_RE.sub(
            lambda m: "USQL".ljust(len(m.group(0))) if "│" in line else "USQL",
            line,
        )
        cleaned = _BRAND_DUCKBOX_RE.sub("box", cleaned)
        if "Error:" in cleaned or cleaned.startswith("LINE "):
            return f"\x1b[31m{cleaned.rstrip()}\x1b[0m\n"
        if lower.startswith("run time (s):"):
            return f"\x1b[90m{cleaned.rstrip()}\x1b[0m\n"
        return cleaned

    def _proc_reader(self, proc: subprocess.Popen[str]) -> None:
        if proc.stdout is None:
            return
        try:
            for line in proc.stdout:
                if not self._running or self._proc is not proc:
                    break
                if line.strip() == _PROMPT_SENTINEL:
                    self._output_received.emit(_PROMPT_DISPLAY)
                else:
                    cleaned = self._sanitize_output_line(line)
                    if cleaned is not None:
                        self._output_received.emit(cleaned)
        except Exception as exc:
            if self._running and self._proc is proc:
                self._output_received.emit(f"\n[Session read error: {exc}]\n")
        finally:
            if self._running and self._proc is proc:
                self._running = False
                self._output_received.emit("\n[USQL session closed]\n")

    def _on_output_received(self, text: str) -> None:
        if not text:
            return

        self._term.append_output(text)

        if self._first_prompt_pos == 0 and text == _PROMPT_DISPLAY:
            # Mark end of initial prompt/banner so Copy Output excludes the greeting
            self._first_prompt_pos = max(0, self._term._input_start - len(_PROMPT_TEXT))
            self._hide_spinner()
            self._cleanup_init_sql()
        elif "[usql session closed]" in text.lower():
            self._hide_spinner()

    def close_process(self) -> None:
        """Terminate cleanly. Must be called before closing the tab."""
        self._save_history()
        self._running = False
        proc = self._proc
        self._proc = None
        if proc is not None:
            try:
                if proc.stdin:
                    proc.stdin.write(".quit\n")
                    proc.stdin.flush()
                    proc.stdin.close()
            except Exception:
                pass
            try:
                proc.wait(timeout=0.5)
            except Exception:
                try:
                    proc.terminate()
                except Exception:
                    pass
        if self._reader_thread and self._reader_thread.is_alive():
            if threading.current_thread() != self._reader_thread:
                self._reader_thread.join(timeout=0.3)
            self._reader_thread = None
        self._cleanup_init_sql()

    def _run_quick_command(self, cmd: str) -> None:
        if not self._running:
            return
        self._on_command_entered(cmd)
        self._term.setFocus()

    def _on_command_entered(self, cmd: str) -> None:
        cmd = cmd.replace("\r", "")
        stripped = cmd.strip()

        if not self._running or self._proc is None or self._proc.stdin is None:
            base_cmd = stripped.split()[0].lower() if stripped else ""
            self._term.append_output(f"{cmd.rstrip(chr(10))}\n")
            if base_cmd in ("usql", "udp"):
                self._reconnect()
            else:
                self._term.append_output(
                    f"'{stripped}' is not recognized. Type 'usql' to reconnect.\n{_PROMPT_DISPLAY}"
                )
            return

        if not stripped:
            self._term.append_output(f"\n{_PROMPT_DISPLAY}")
            return

        self._term.append_output(cmd.rstrip("\n") + "\n")

        lower = stripped.lower()
        if lower == ".help" or lower.startswith(".help "):
            self._term.append_output(_UDS_HELP + _PROMPT_DISPLAY)
            return
        if lower == ".version":
            self._term.append_output("USQL Unified Query Engine v1.0\n" + _PROMPT_DISPLAY)
            return

        if self._pending_sql:
            self._pending_sql = self._pending_sql + "\n" + stripped
        else:
            self._pending_sql = stripped

        is_complete = stripped.endswith(";") or stripped.startswith(".")
        if is_complete:
            full_cmd = self._pending_sql
            if not self._history or self._history[-1] != full_cmd:
                self._history.append(full_cmd)
            self._pending_sql = ""
            self._history_index = len(self._history)

        try:
            if not self._sn_attached and lower not in (".quit", ".exit") and self._sn_sources:
                attach_stmts = [
                    f"ATTACH IF NOT EXISTS '{DuckDBManager._escape_sql_literal(sn_path)}' AS \"{alias}\" (READ_ONLY);"
                    for alias, sn_path in self._sn_sources
                    if os.path.exists(sn_path)
                ]
                if attach_stmts:
                    self._proc.stdin.write(".timer off\n" + "\n".join(attach_stmts) + "\n.timer on\n")
                    self._sn_attached = True

            sql_to_send = (
                _build_databases_query(self._conn)
                if lower == ".databases"
                else cmd.rstrip("\n")
            )
            self._proc.stdin.write(sql_to_send + "\n")
            if is_complete and lower not in (".quit", ".exit"):
                if self._sn_attached:
                    detach_stmts = "\n".join(
                        f'DETACH IF EXISTS "{alias}";' for alias, _ in self._sn_sources
                    )
                    self._proc.stdin.write(f".timer off\nUSE memory;\n{detach_stmts}\n.timer on\n")
                    self._sn_attached = False
                self._proc.stdin.write(f".print {_PROMPT_SENTINEL}\n")
            self._proc.stdin.flush()
            if not is_complete:
                self._term.append_output("... ")
        except Exception as exc:
            self._term.append_output(f"\n[Error writing to session: {exc}]\n")

    def _on_interrupt(self) -> None:
        if self._running and self._proc is not None:
            self._pending_sql = ""
            if self._sn_attached and self._proc.stdin is not None:
                try:
                    detach_stmts = "\n".join(
                        f'DETACH IF EXISTS "{alias}";' for alias, _ in self._sn_sources
                    )
                    self._proc.stdin.write(f".timer off\nUSE memory;\n{detach_stmts}\n.timer on\n")
                    self._proc.stdin.flush()
                except Exception:
                    pass
                self._sn_attached = False
            self._term.append_output(f"\n[Interrupted]\n{_PROMPT_DISPLAY}")

    def _history_key(self) -> str:
        if self._session_history_key:
            return self._session_history_key
        conn_id = self._conn.get("id") or "default"
        return f"uds:{conn_id}:{self._current_db}"

    def _load_history(self) -> None:
        self._session_history_key = self._history_key()
        try:
            if _HISTORY_FILE.exists():
                data: dict = json.loads(_HISTORY_FILE.read_text(encoding="utf-8"))
                self._history = data.get(self._session_history_key, [])
        except Exception:
            self._history = []
        self._history_index = len(self._history)

    def _save_history(self) -> None:
        try:
            _APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
            existing: dict = {}
            if _HISTORY_FILE.exists():
                existing = json.loads(_HISTORY_FILE.read_text(encoding="utf-8"))
            existing[self._history_key()] = self._history[-500:]
            _HISTORY_FILE.write_text(json.dumps(existing, indent=2), encoding="utf-8")
        except Exception:
            pass

    def _on_history_up(self) -> None:
        if not self._history:
            return
        self._history_index = max(0, self._history_index - 1)
        self._term.set_input_text(self._history[self._history_index])

    def _on_history_down(self) -> None:
        if not self._history:
            return
        self._history_index = min(len(self._history), self._history_index + 1)
        if self._history_index < len(self._history):
            self._term.set_input_text(self._history[self._history_index])
        else:
            self._term.set_input_text("")

    def _copy_output(self) -> None:
        cursor = self._term.textCursor()
        if cursor.hasSelection():
            text = cursor.selectedText().replace("\u2029", "\n")
        else:
            full = self._term.toPlainText()
            start = self._first_prompt_pos if 0 < self._first_prompt_pos <= len(full) else 0
            text = full[start:].rstrip()
        if text:
            QApplication.clipboard().setText(text)
            ToastNotification.show_toast(self, "Output copied to clipboard", kind="success")
        else:
            ToastNotification.show_toast(self, "No output to copy", kind="info")
        self._term.setFocus()

    def _clear(self) -> None:
        pending = self._term.current_input()
        self._term.clear()
        self._term.reset_input_start()
        self._first_prompt_pos = 0
        if pending:
            self._term.set_input_text(pending)
        if self._running and self._proc is not None and self._proc.stdin is not None:
            try:
                self._proc.stdin.write(f".print {_PROMPT_SENTINEL}\n")
                self._proc.stdin.flush()
            except Exception:
                pass
        self._term.setFocus()

    def _reconnect(self) -> None:
        self.close_process()
        self._hide_error()
        self._load_history()
        self._term.clear()
        self._term.reset_input_start()
        self._first_prompt_pos = 0
        self._start_session(reset_ui=True, spinner_text="Reconnecting…")
        self._term.setFocus()

    def _show_error(self, message: str) -> None:
        self._err_lbl.setText(f"{message}")
        self._err_frame.setVisible(True)

    def _hide_error(self) -> None:
        self._err_frame.setVisible(False)

    def closeEvent(self, event) -> None:
        self.close_process()
        super().closeEvent(event)


def open_usql_tool(conn: dict, manager=None) -> USQLToolWidget:
    """Create a USQLToolWidget and open it in the main tab widget."""
    tab_widget = None

    if manager is not None:
        main_win = getattr(manager, "main_window", None) or (
            manager if hasattr(manager, "tab_widget") else None
        )
        if main_win:
            tab_widget = getattr(main_win, "tab_widget", None)

    widget = USQLToolWidget(conn)

    if tab_widget is not None:
        icon = get_icon("msc.terminal", color="#a6e3a1")
        ws_name = (conn or {}).get("name") or (conn or {}).get("short_name") or "Workspace"
        index = tab_widget.addTab(widget, icon, f"USQL Tool – {ws_name}")
        tab_widget.setCurrentIndex(index)
    else:
        widget.resize(960, 640)
        widget.show()

    return widget
