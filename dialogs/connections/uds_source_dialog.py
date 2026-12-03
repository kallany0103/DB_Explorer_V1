# dialogs/connections/uds_source_dialog.py
"""Unified Data Source 'Add / Edit Data Source' dialog with Link-Existing, New-Connection, and Scope Picker."""

from __future__ import annotations

import json
import os
from typing import Any
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

import db
from db.duckdb_manager import DuckDBManager, _discover_excel_sheets
from dialogs.connections.engine_forms import (
    BaseEngineForm,
    CSVEngineForm,
    ExcelEngineForm,
    OracleEngineForm,
    PostgresEngineForm,
    SQLiteEngineForm,
    ServiceNowEngineForm,
)
from ui.components import LoadingOverlay, PrimaryButton, SearchBox, SecondaryButton
from workers.workers import WorkerThread


def _fetch_source_schema_tree(source_payload: dict[str, Any]) -> dict[str, list[str]]:
    """Fetches {schema_name: [table_names]} in a single fast query per engine off the GUI thread."""
    stype = (source_payload.get("source_type") or source_payload.get("db_type") or "POSTGRES").upper()
    result: dict[str, list[str]] = {}

    if stype == "POSTGRES":
        conn = db.get_pooled_postgres_connection(source_payload, use_pool=False)
        if not conn:
            raise ConnectionError("Could not connect to PostgreSQL source.")
        try:
            hide_sys = bool((source_payload.get("options") or {}).get("hide_system_schemas", True))
            cur = conn.cursor()
            if hide_sys:
                cur.execute("""
                    SELECT table_schema, table_name
                    FROM information_schema.tables
                    WHERE table_schema NOT IN ('pg_catalog', 'information_schema')
                      AND table_type IN ('BASE TABLE', 'VIEW')
                    ORDER BY table_schema, table_name
                """)
            else:
                cur.execute("""
                    SELECT table_schema, table_name
                    FROM information_schema.tables
                    WHERE table_type IN ('BASE TABLE', 'VIEW')
                    ORDER BY table_schema, table_name
                """)
            for sch, tbl in cur.fetchall():
                result.setdefault(sch, []).append(tbl)
        finally:
            try:
                conn.close()
            except Exception:
                pass
    elif stype.startswith("ORACLE"):
        conn = db.get_pooled_oracle_connection(conn_data=source_payload, use_pool=False)
        if not conn:
            raise ConnectionError("Could not connect to Oracle source.")
        try:
            hide_sys = bool((source_payload.get("options") or {}).get("hide_system_schemas", True))
            cur = conn.cursor()
            if not hide_sys:
                cur.execute("""
                    SELECT owner, table_name
                    FROM all_tables
                    ORDER BY owner, table_name
                """)
            else:
                try:
                    cur.execute("""
                        SELECT t.owner, t.table_name
                        FROM all_tables t
                        JOIN all_users u ON u.username = t.owner
                        WHERE t.owner = USER OR u.oracle_maintained = 'N'
                        ORDER BY t.owner, t.table_name
                    """)
                except Exception:
                    cur.execute("""
                        SELECT owner, table_name
                        FROM all_tables
                        WHERE owner = USER
                           OR owner NOT IN (
                               'SYS', 'OUTLN', 'XDB', 'WMSYS', 'CTXSYS', 'MDSYS', 'ORDSYS',
                               'APPQOSSYS', 'AUDSYS', 'DBSFWUSER', 'DBSNMP', 'DVSYS',
                               'GGSHAREDCAP', 'GSMADMIN_INTERNAL', 'LBACSYS', 'OJVMSYS',
                               'OLAPSYS', 'VECSYS'
                           )
                        ORDER BY owner, table_name
                    """)
            for sch, tbl in cur.fetchall():
                result.setdefault(sch, []).append(tbl)
        finally:
            try:
                conn.close()
            except Exception:
                pass
    elif stype == "SQLITE":
        path = source_payload.get("db_path") or source_payload.get("file_path") or ""
        tbls = db.get_sqlite_schema(path) or {}
        if isinstance(tbls, dict) and tbls:
            result["main"] = sorted(tbls.keys())
    elif stype in ("CSV", "FILE", "FLAT_FILE"):
        tbls = db.get_csv_schema(source_payload) or {}
        if isinstance(tbls, dict) and tbls:
            result["main"] = sorted(tbls.keys())
    elif stype in ("EXCEL", "XLSX"):
        path = source_payload.get("db_path") or source_payload.get("file_path") or ""
        sheets = _discover_excel_sheets(path)
        if sheets:
            result["main"] = sorted(v for v, _, _ in sheets)
    elif stype == "SERVICENOW":
        sn_tables: list[str] = []
        if source_payload.get("instance_url"):
            try:
                from db.servicenow_metadata import fetch_servicenow_tables
                raw_tables = fetch_servicenow_tables(source_payload)
                sn_tables = [t[0] for t in raw_tables if t and t[0]]
            except Exception:
                sn_tables = []

        if not sn_tables:
            sn_id = source_payload.get("linked_connection_id") or source_payload.get("id")
            if sn_id:
                sn_path = DuckDBManager.get_servicenow_duckdb_path(sn_id)
                if os.path.exists(sn_path):
                    sn_conn = DuckDBManager.create_servicenow_session(sn_id, use_display_values=True)
                    try:
                        rows = sn_conn.execute(
                            "SELECT table_name FROM information_schema.tables "
                            "WHERE table_schema = 'main' AND table_name NOT LIKE '_dlt_%' "
                            "ORDER BY table_name"
                        ).fetchall()
                        sn_tables = [r[0] for r in rows]
                    finally:
                        try:
                            sn_conn.close()
                        except Exception:
                            pass

        if sn_tables:
            result["main"] = sorted(set(sn_tables), key=str.lower)

    return result


class _SchemaTablePickerDialog(QDialog):
    """Modal checkable tree for selecting specific schemas and tables for a UDS source."""

    def __init__(
        self,
        parent: QWidget | None,
        source_payload: dict[str, Any],
        preselected: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(parent)
        self.source_payload = source_payload
        self.preselected = preselected or []
        self._worker: WorkerThread | None = None

        self.setWindowTitle("Select Schemas & Tables")
        self.setMinimumSize(380, 400)
        self.resize(410, 440)
        self.setWindowFlags(
            Qt.WindowType.Dialog
            | Qt.WindowType.WindowTitleHint
            | Qt.WindowType.WindowCloseButtonHint
            | Qt.WindowType.CustomizeWindowHint
        )
        self.setStyleSheet(
            "QDialog { background-color: #f6f8fb; }"
            "QTreeWidget { border: 1px solid #e5e7eb; border-radius: 6px; background-color: #ffffff; outline: none; "
            "selection-background-color: #eff6ff; selection-color: #1d4ed8; }"
            "QTreeWidget::item { padding: 3px 4px; }"
            "QToolTip { background-color: #ffffff; color: #1f2937; border: 1px solid #cbd5e1; border-radius: 4px; padding: 4px 8px; }"
        )
        self._build_ui()
        self._load_schema()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(8)

        lbl = QLabel("Choose which schemas and tables to expose in this workspace:")
        lbl.setWordWrap(True)
        lbl.setStyleSheet("color: #374151; font-size: 8.5pt;")
        root.addWidget(lbl)

        compact_sec_css = (
            "QPushButton { background-color: #ffffff; color: #374151; border: 1px solid #d1d5db; "
            "border-radius: 5px; padding: 3px 10px; font-size: 8.5pt; min-height: 20px; }"
            "QPushButton:hover { background-color: #f3f4f6; border-color: #9ca3af; }"
        )
        compact_pri_css = (
            "QPushButton { background-color: #0078d4; color: #ffffff; border: 1px solid #0078d4; "
            "border-radius: 5px; padding: 3px 12px; font-size: 8.5pt; font-weight: 500; min-height: 20px; }"
            "QPushButton:hover { background-color: #106ebe; }"
        )

        top_bar = QHBoxLayout()
        top_bar.setSpacing(6)
        self.search_box = SearchBox()
        self.search_box.setPlaceholderText("Filter schemas or tables")
        self.search_box.setFixedHeight(28)
        self.search_box.textChanged.connect(self._filter_tree)
        btn_all = SecondaryButton("Select All")
        btn_all.setFixedHeight(28)
        btn_all.setStyleSheet(compact_sec_css)
        btn_all.clicked.connect(lambda: self._set_all_checked(True))
        btn_none = SecondaryButton("Clear")
        btn_none.setFixedHeight(28)
        btn_none.setStyleSheet(compact_sec_css)
        btn_none.clicked.connect(lambda: self._set_all_checked(False))
        top_bar.addWidget(self.search_box, 1)
        top_bar.addWidget(btn_all)
        top_bar.addWidget(btn_none)
        root.addLayout(top_bar)

        self.tree = QTreeWidget()
        stype = (self.source_payload.get("source_type") or self.source_payload.get("db_type") or "").upper()
        self._flat_tables_mode = stype in ("CSV", "FILE", "FLAT_FILE", "EXCEL", "XLSX", "SQLITE", "SERVICENOW")
        self.tree.setHeaderHidden(True)
        self.tree.itemChanged.connect(self._on_item_changed)
        root.addWidget(self.tree, 1)

        self._loading_overlay = LoadingOverlay(self.tree, label="Fetching schemas and tables")
        self._loading_overlay.show()

        self.status_lbl = QLabel("Loading schemas and tables...")
        self.status_lbl.setWordWrap(True)
        self.status_lbl.setStyleSheet("color: #6b7280; font-size: 8.5pt;")
        root.addWidget(self.status_lbl)

        footer = QHBoxLayout()
        footer.setSpacing(6)
        self.btn_retry = SecondaryButton("Retry")
        self.btn_retry.setFixedHeight(28)
        self.btn_retry.setStyleSheet(compact_sec_css)
        self.btn_retry.setVisible(False)
        self.btn_retry.clicked.connect(self._retry_load)
        footer.addWidget(self.btn_retry)
        footer.addStretch()
        cancel_btn = SecondaryButton("Cancel")
        cancel_btn.setFixedHeight(28)
        cancel_btn.setStyleSheet(compact_sec_css)
        cancel_btn.clicked.connect(self.reject)
        ok_btn = PrimaryButton("Apply Scope")
        ok_btn.setFixedHeight(28)
        ok_btn.setStyleSheet(compact_pri_css)
        ok_btn.clicked.connect(self.accept)
        footer.addWidget(cancel_btn)
        footer.addWidget(ok_btn)
        root.addLayout(footer)

    def _retry_load(self) -> None:
        self.btn_retry.setVisible(False)
        self.status_lbl.setStyleSheet("color: #6b7280; font-size: 8.5pt;")
        self.status_lbl.setText("Loading schemas and tables...")
        self._loading_overlay.show()
        self._load_schema()

    def _load_schema(self) -> None:
        self._worker = WorkerThread(lambda: _fetch_source_schema_tree(self.source_payload))
        self._worker.finished_signal.connect(self._on_loaded)
        self._worker.start()

    def _on_loaded(self, schema_map: Any, error: Any) -> None:
        self._loading_overlay.hide()
        if error or not isinstance(schema_map, dict):
            self.status_lbl.setStyleSheet(
                "color: #b91c1c; background-color: #fef2f2; border: 1px solid #fecaca; "
                "border-radius: 5px; padding: 6px 8px; font-size: 8.5pt;"
            )
            self.status_lbl.setText(f"Could not fetch schemas: {error or 'Unknown error'}")
            self.btn_retry.setVisible(True)
            return

        pre_set = {
            (
                (x.get("schema") or x.get("schema_name") or "").lower(),
                (x.get("table") or x.get("name") or x.get("table_name") or "").lower(),
            )
            for x in self.preselected
            if isinstance(x, dict)
        }

        self.tree.blockSignals(True)
        self.tree.clear()
        total_tables = 0
        if self._flat_tables_mode:
            all_tbls = sorted({tbl for tbls in schema_map.values() for tbl in tbls})
            for tbl in all_tbls:
                total_tables += 1
                t_item = QTreeWidgetItem([tbl])
                t_item.setFlags(t_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                is_checked = (not pre_set) or any(t == tbl.lower() for _s, t in pre_set)
                t_item.setCheckState(0, Qt.CheckState.Checked if is_checked else Qt.CheckState.Unchecked)
                self.tree.addTopLevelItem(t_item)
            self.tree.blockSignals(False)
            self._update_selected_count_status()
            return

        for sch_name, tables in sorted(schema_map.items()):
            sch_item = QTreeWidgetItem([sch_name])
            sch_item.setFlags(sch_item.flags() | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsAutoTristate)
            checked_in_sch = 0
            for tbl in tables:
                total_tables += 1
                t_item = QTreeWidgetItem([tbl])
                t_item.setFlags(t_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                is_checked = (not pre_set) or (
                    (sch_name.lower(), tbl.lower()) in pre_set or ("", tbl.lower()) in pre_set
                )
                t_item.setCheckState(0, Qt.CheckState.Checked if is_checked else Qt.CheckState.Unchecked)
                if is_checked:
                    checked_in_sch += 1
                sch_item.addChild(t_item)
            if checked_in_sch == len(tables) and tables:
                sch_item.setCheckState(0, Qt.CheckState.Checked)
            elif checked_in_sch > 0:
                sch_item.setCheckState(0, Qt.CheckState.PartiallyChecked)
            else:
                sch_item.setCheckState(0, Qt.CheckState.Unchecked)
            self.tree.addTopLevelItem(sch_item)
            sch_item.setExpanded(len(schema_map) <= 3)
        self.tree.blockSignals(False)
        self._update_selected_count_status()

    def _on_item_changed(self, item: QTreeWidgetItem, _col: int) -> None:
        if item.childCount() > 0:
            state = item.checkState(0)
            if state != Qt.CheckState.PartiallyChecked:
                self.tree.blockSignals(True)
                for i in range(item.childCount()):
                    item.child(i).setCheckState(0, state)
                self.tree.blockSignals(False)
        self._update_selected_count_status()

    def _update_selected_count_status(self) -> None:
        total = 0
        checked = 0
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            if self._flat_tables_mode or top.childCount() == 0:
                total += 1
                if top.checkState(0) == Qt.CheckState.Checked:
                    checked += 1
            else:
                for j in range(top.childCount()):
                    total += 1
                    if top.child(j).checkState(0) == Qt.CheckState.Checked:
                        checked += 1
        if total > 0:
            self.status_lbl.setText(f"{checked} of {total} table(s) selected.")

    def _set_all_checked(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        self.tree.blockSignals(True)
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            top.setCheckState(0, state)
            for j in range(top.childCount()):
                top.child(j).setCheckState(0, state)
        self.tree.blockSignals(False)
        self._update_selected_count_status()

    def _filter_tree(self, text: str) -> None:
        needle = text.strip().lower()
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            if self._flat_tables_mode or top.childCount() == 0:
                match = (not needle) or (needle in top.text(0).lower())
                top.setHidden(not match)
                continue
            sch_match = needle in top.text(0).lower()
            any_child = False
            for j in range(top.childCount()):
                ch = top.child(j)
                match = (not needle) or sch_match or (needle in ch.text(0).lower())
                ch.setHidden(not match)
                if match:
                    any_child = True
            top.setHidden(not (sch_match or any_child))
            if needle and any_child:
                top.setExpanded(True)

    def get_selected_tables(self) -> list[dict[str, str]]:
        """Returns [] if all tables are checked (meaning 'All'), otherwise the selected list."""
        stype = (self.source_payload.get("source_type") or self.source_payload.get("db_type") or "").upper()
        is_sn = stype == "SERVICENOW"
        selected: list[dict[str, str]] = []
        seen_names: set[str] = set()
        all_names: set[str] = set()
        total = 0
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            if self._flat_tables_mode or top.childCount() == 0:
                total += 1
                if top.checkState(0) == Qt.CheckState.Checked:
                    selected.append({"schema": "main", "name": top.text(0)})
            else:
                for j in range(top.childCount()):
                    total += 1
                    ch = top.child(j)
                    tname = ch.text(0)
                    all_names.add(tname)
                    if ch.checkState(0) == Qt.CheckState.Checked:
                        if is_sn:
                            if tname not in seen_names:
                                seen_names.add(tname)
                                selected.append({"schema": "main", "name": tname})
                        else:
                            selected.append({"schema": top.text(0), "name": tname})
        if total > 0 and (len(selected) == 0 or len(selected) == total):
            return []
        return selected

    def reject(self) -> None:
        if self._worker and self._worker.isRunning():
            self._worker.wait(1000)
        super().reject()


class UDSSourceDialog(QDialog):
    """Modal or embedded panel for attaching an existing saved connection or configuring a new data source for UDS."""

    source_submitted = Signal(dict)
    live_meta_changed = Signal(str, str, str)

    ENGINE_CHOICES = [
        ("POSTGRES", "PostgreSQL"),
        ("ORACLE", "Oracle"),
        ("SQLITE", "SQLite"),
        ("CSV", "CSV / Flat File"),
        ("EXCEL", "Excel (.xlsx)"),
        ("SERVICENOW", "ServiceNow"),
    ]

    def __init__(
        self,
        parent: QWidget | None = None,
        conn_data: dict[str, Any] | None = None,
        is_editing: bool = False,
        existing_sources: list[dict[str, Any]] | None = None,
        embedded: bool = False,
    ) -> None:
        super().__init__(parent)
        self.conn_data = dict(conn_data) if conn_data else {}
        self.is_editing = is_editing or bool(conn_data)
        self._existing_sources = list(existing_sources or [])
        self._embedded = embedded
        self._alias_manually_edited = False
        self._saved_connections: list[dict[str, Any]] = []
        self._selected_saved_conn: dict[str, Any] | None = None
        self._selected_tables: list[dict[str, Any]] = list(self.conn_data.get("selected_tables") or [])

        if self._embedded:
            self.setWindowFlags(Qt.WindowType.Widget)
        else:
            self.setWindowTitle("Edit Data Source" if self.is_editing else "Add Data Source to Workspace")
            if self.is_editing:
                self.setMinimumSize(760, 400)
                self.resize(820, 430)
            else:
                self.setMinimumSize(800, 460)
                self.resize(860, 500)
            self.setWindowFlags(
                Qt.WindowType.Dialog
                | Qt.WindowType.WindowTitleHint
                | Qt.WindowType.WindowCloseButtonHint
                | Qt.WindowType.CustomizeWindowHint
            )
            self.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)

        self._load_saved_connections()
        self._build_ui()
        self._apply_styles()
        self._style_combo_popups()

        if self.is_editing:
            self._populate_for_edit()

    def _load_saved_connections(self) -> None:
        try:
            self._saved_connections = db.get_saved_connections_for_uds()
        except Exception:
            self._saved_connections = []

    def _apply_styles(self) -> None:
        dlg_bg = "#ffffff" if self._embedded else "#f6f8fb"
        self.setStyleSheet(
            f"QDialog {{ background-color: {dlg_bg}; }}\n"
            """
            QLabel#dialogTitle { font-size: 16px; font-weight: 400; color: #111827; }
            QLabel#dialogSubtitle { font-size: 9pt; color: #6b7280; }
            QFrame#panelCard {
                background-color: #ffffff;
                border: 1px solid #d1d5db;
                border-radius: 8px;
            }
            QPushButton#modeTabBtn {
                background-color: #e5e7eb;
                color: #374151;
                border: 1px solid #d1d5db;
                border-radius: 6px;
                padding: 6px 14px;
                font-size: 9pt;
            }
            QPushButton#modeTabBtn:checked {
                background-color: #0078d4;
                color: #ffffff;
                border-color: #0078d4;
            }
            QLineEdit, QComboBox {
                min-height: 24px;
                border: 1px solid #d1d5db;
                border-radius: 5px;
                padding: 2px 8px;
                background-color: #ffffff;
                color: #1f2937;
            }
            QComboBox QAbstractItemView {
                background-color: #ffffff;
                color: #111827;
                border: 1px solid #d1d5db;
                selection-background-color: #eff6ff;
                selection-color: #1d4ed8;
                outline: none;
            }
            QLineEdit#aliasInput {
                font-family: 'Consolas', 'Courier New', monospace;
                background-color: #f9fafb;
            }
            QListWidget {
                border: 1px solid #e5e7eb;
                border-radius: 6px;
                background-color: #ffffff;
                outline: none;
            }
            QListWidget::item {
                padding: 8px 10px;
                border-bottom: 1px solid #f3f4f6;
            }
            QListWidget::item:selected {
                background-color: #eff6ff;
                color: #1d4ed8;
            }
            QScrollArea#configFormScroll,
            QScrollArea#configFormScroll > QWidget > QWidget,
            QStackedWidget#configFormsStack {
                background-color: #ffffff;
                border: none;
            }
            QSplitter::handle {
                background: transparent;
            }
        """)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        if self._embedded:
            root.setContentsMargins(0, 0, 0, 0)
            root.setSpacing(4)
        else:
            root.setContentsMargins(16, 12, 16, 14)
            root.setSpacing(10)

        mode_bar = QHBoxLayout()
        mode_bar.setSpacing(8)
        self.btn_mode_link = QPushButton("Link Existing Connection")
        self.btn_mode_link.setObjectName("modeTabBtn")
        self.btn_mode_link.setCheckable(True)
        self.btn_mode_link.setChecked(True)
        self.btn_mode_link.clicked.connect(lambda: self._switch_source_mode(0))

        self.btn_mode_new = QPushButton("New Connection")
        self.btn_mode_new.setObjectName("modeTabBtn")
        self.btn_mode_new.setCheckable(True)
        self.btn_mode_new.clicked.connect(lambda: self._switch_source_mode(1))

        mode_bar.addWidget(self.btn_mode_link)
        mode_bar.addWidget(self.btn_mode_new)
        mode_bar.addStretch()
        root.addLayout(mode_bar)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setHandleWidth(6)

        # ---------------- Left Card ----------------
        left_card = QFrame()
        left_card.setObjectName("panelCard")
        left_layout = QVBoxLayout(left_card)
        left_layout.setContentsMargins(12, 12, 12, 12)
        left_layout.setSpacing(8)

        self.left_stack = QStackedWidget()

        # Page 0: Saved Connection Picker
        link_page = QWidget()
        link_layout = QVBoxLayout(link_page)
        link_layout.setContentsMargins(0, 0, 0, 0)
        link_layout.setSpacing(8)

        self.saved_search = SearchBox()
        self.saved_search.setPlaceholderText("Search saved connections (name, host, engine)...")
        self.saved_search.textChanged.connect(self._filter_saved_list)
        link_layout.addWidget(self.saved_search)

        self.saved_list = QListWidget()
        self.saved_list.currentItemChanged.connect(self._on_saved_item_selected)
        link_layout.addWidget(self.saved_list, 1)

        self.link_hint = QLabel("Credentials stay synced with the original saved connection.")
        self.link_hint.setStyleSheet("color: #6b7280; font-size: 8.5pt;")
        link_layout.addWidget(self.link_hint)
        self.left_stack.addWidget(link_page)

        # Page 1: New Connection Form (reusing existing EngineForms)
        new_page = QWidget()
        new_layout = QVBoxLayout(new_page)
        new_layout.setContentsMargins(0, 0, 0, 0)
        new_layout.setSpacing(8)

        self.new_type_combo = QComboBox()
        for code, label in self.ENGINE_CHOICES:
            self.new_type_combo.addItem(label, code)
        self.new_type_combo.currentIndexChanged.connect(self._on_new_type_changed)

        self.engine_forms: dict[str, BaseEngineForm] = {
            "POSTGRES": PostgresEngineForm(),
            "ORACLE": OracleEngineForm(),
            "SQLITE": SQLiteEngineForm(),
            "CSV": CSVEngineForm(),
            "EXCEL": ExcelEngineForm(),
            "SERVICENOW": ServiceNowEngineForm(),
        }
        self.engine_stack = QStackedWidget()
        self.engine_stack.setObjectName("configFormsStack")
        type_map: dict[str, int] = {}
        try:
            for t in db.db_retrieval.get_connection_types():
                type_map[str(t.get("code", "")).upper()] = t["id"]
        except Exception:
            pass
        for code, _label in self.ENGINE_CHOICES:
            form = self.engine_forms[code]
            tid = type_map.get("ORACLE_DB" if code == "ORACLE" else code)
            if tid:
                form.set_type_context(tid, None)
            self._compact_embedded_form(form)
            self.engine_stack.addWidget(form)

        self.save_standalone_chk = QCheckBox("Also save as a standalone connection in Explorer")

        if not self._embedded:
            self._edit_engine_hdr = QLabel("")
            self._edit_engine_hdr.setStyleSheet("QLabel { font-weight: 400; font-size: 10pt; color: #111827; }")
            self._edit_engine_hdr.setVisible(False)
            new_layout.addWidget(self._edit_engine_hdr)

            self._engine_select_widget = QWidget()
            type_row = QHBoxLayout(self._engine_select_widget)
            type_row.setContentsMargins(0, 0, 0, 0)
            type_row.setSpacing(12)
            engine_lbl = QLabel("Source Engine:")
            engine_lbl.setFixedWidth(90)
            type_row.addWidget(engine_lbl)
            self.new_type_combo.setMinimumWidth(0)
            self.new_type_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            type_row.addWidget(self.new_type_combo, 1)
            new_layout.addWidget(self._engine_select_widget)

            self.engine_stack.setMinimumWidth(0)
            self.engine_stack.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            engine_scroll = QScrollArea()
            engine_scroll.setObjectName("configFormScroll")
            engine_scroll.setWidgetResizable(True)
            engine_scroll.setFrameShape(QFrame.Shape.NoFrame)
            engine_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            engine_scroll.setWidget(self.engine_stack)
            new_layout.addWidget(engine_scroll, 1)

            new_layout.addWidget(self.save_standalone_chk)
        self.left_stack.addWidget(new_page)

        left_layout.addWidget(self.left_stack)
        splitter.addWidget(left_card)

        # ---------------- Right Card (Source Settings) ----------------
        right_card = QFrame()
        right_card.setObjectName("panelCard")
        right_layout = QVBoxLayout(right_card)
        right_layout.setContentsMargins(14, 12, 14, 12)
        right_layout.setSpacing(10)

        mount_hdr = QLabel("Source Settings")
        mount_hdr.setStyleSheet("QLabel { font-weight: 400; font-size: 10pt; color: #111827; }")
        right_layout.addWidget(mount_hdr)

        mount_form = QFormLayout()
        mount_form.setHorizontalSpacing(12)
        mount_form.setVerticalSpacing(10)
        mount_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        mount_form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self._mount_form = mount_form

        self.display_name_input = QLineEdit()
        self.display_name_input.setMinimumWidth(0)
        self.display_name_input.setPlaceholderText("e.g. Prod Postgres")
        self.display_name_input.textChanged.connect(self._on_display_name_changed)

        self.alias_input = QLineEdit()
        self.alias_input.setMinimumWidth(0)
        self.alias_input.setObjectName("aliasInput")
        self.alias_input.setPlaceholderText("e.g. pg_prod")
        self.alias_input.textEdited.connect(self._on_alias_edited)

        self.sync_mode_combo = QComboBox()
        self.sync_mode_combo.setMinimumWidth(0)
        self.sync_mode_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.sync_mode_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.sync_mode_combo.setMinimumContentsLength(18)
        self.sync_mode_combo.addItem("Live (No local cache)", "live")
        self.sync_mode_combo.addItem("Cached (Local copy)", "cached")
        self.sync_mode_combo.currentIndexChanged.connect(self._update_sync_hint)

        self.sync_hint_lbl = QLabel("")
        self.sync_hint_lbl.setWordWrap(True)
        self.sync_hint_lbl.setMinimumWidth(0)
        self.sync_hint_lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.sync_hint_lbl.setStyleSheet("color: #6b7280; font-size: 8.5pt;")

        scope_widget = QWidget()
        scope_widget.setMinimumWidth(0)
        scope_widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        scope_col = QVBoxLayout(scope_widget)
        scope_col.setContentsMargins(0, 2, 0, 2)
        scope_col.setSpacing(6)
        self.scope_lbl = QLabel("All schemas & tables")
        self.scope_lbl.setWordWrap(False)
        self.scope_lbl.setMinimumWidth(0)
        self.scope_lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.scope_lbl.setStyleSheet("color: #374151; font-size: 8.5pt;")
        self.btn_select_scope = SecondaryButton("Select Schemas / Tables")
        self.btn_select_scope.setFixedHeight(28)
        self.btn_select_scope.setStyleSheet(
            "QPushButton { background-color: #ffffff; color: #374151; border: 1px solid #d1d5db; "
            "border-radius: 5px; padding: 3px 12px; font-size: 8.5pt; }"
            "QPushButton:hover { background-color: #f3f4f6; border-color: #9ca3af; }"
        )
        self.btn_select_scope.clicked.connect(self._on_select_scope)
        scope_col.addWidget(self.scope_lbl)
        scope_col.addWidget(self.btn_select_scope, 0, Qt.AlignmentFlag.AlignLeft)

        self.hide_system_chk = QCheckBox("Hide system schemas")
        self.hide_system_chk.setChecked(True)
        self.csv_all_varchar_chk = QCheckBox("Read all CSV columns as text (fallback)")
        self.sn_raw_values_chk = QCheckBox("Use ServiceNow raw values instead of display values")

        self.local_mode_lbl = QLabel("Local File (reads directly from disk)")
        self.local_mode_lbl.setStyleSheet("color: #374151; font-size: 9pt;")
        self.local_mode_lbl.setVisible(False)

        mount_form.addRow("Display Name:", self.display_name_input)
        mount_form.addRow("SQL Alias:", self.alias_input)
        mount_form.addRow("Data Mode:", self.sync_mode_combo)
        mount_form.addRow("Data Mode:", self.local_mode_lbl)
        mount_form.addRow("", self.sync_hint_lbl)
        mount_form.addRow("Scope:", scope_widget)
        mount_form.addRow("", self.hide_system_chk)
        mount_form.addRow("", self.csv_all_varchar_chk)
        mount_form.addRow("", self.sn_raw_values_chk)

        right_layout.addLayout(mount_form)

        alias_note = QLabel("All UDS sources are Read-Only. Query using:  alias.schema.table")
        alias_note.setWordWrap(True)
        alias_note.setMinimumWidth(0)
        alias_note.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        alias_note.setStyleSheet("color: #6b7280; font-size: 8.5pt; padding-top: 6px;")

        if self._embedded:
            # Single-pane embedded layout: no nested splitter or Link-Existing list
            self.btn_mode_link.setVisible(False)
            self.btn_mode_new.setVisible(False)
            left_card.setParent(self)
            left_card.hide()
            right_card.setParent(self)
            right_card.hide()
            splitter.setParent(self)
            splitter.hide()

            scroll_body = QWidget()
            scroll_body.setObjectName("udsEmbeddedBody")
            scroll_body.setMinimumWidth(0)
            scroll_body.setStyleSheet("QWidget#udsEmbeddedBody { background-color: #ffffff; }")
            body_layout = QVBoxLayout(scroll_body)
            body_layout.setContentsMargins(0, 0, 4, 0)
            body_layout.setSpacing(8)

            def _labeled_col(label_text: str, widget: QWidget) -> QWidget:
                box = QWidget()
                box.setObjectName("udsLabeledCol")
                box.setMinimumWidth(0)
                box.setStyleSheet("QWidget#udsLabeledCol { background: transparent; }")
                col = QVBoxLayout(box)
                col.setContentsMargins(0, 0, 0, 0)
                col.setSpacing(4)
                lbl = QLabel(label_text)
                lbl.setStyleSheet("QLabel { color: #4b5563; font-size: 8.5pt; font-weight: 500; background: transparent; }")
                widget.setMinimumWidth(0)
                col.addWidget(lbl)
                col.addWidget(widget)
                col.addStretch(0)
                return box

            for combo in (self.new_type_combo, self.sync_mode_combo):
                combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
                combo.setMinimumContentsLength(6)

            top_row_widget = QWidget()
            top_row_widget.setObjectName("udsTopRow")
            top_row_widget.setMinimumWidth(0)
            top_row_widget.setStyleSheet("QWidget#udsTopRow { background: transparent; }")
            top_row_widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            top_grid = QHBoxLayout(top_row_widget)
            top_grid.setContentsMargins(0, 0, 0, 0)
            top_grid.setSpacing(8)
            top_grid.addWidget(_labeled_col("Source Type", self.new_type_combo), 1)
            top_grid.addWidget(_labeled_col("Display Name", self.display_name_input), 1)
            top_grid.addWidget(_labeled_col("SQL Alias", self.alias_input), 1)
            body_layout.addWidget(top_row_widget)

            self.engine_stack.setMinimumWidth(0)
            self.engine_stack.setStyleSheet("QStackedWidget#configFormsStack { background-color: #ffffff; }")
            for form in self.engine_forms.values():
                form.setMinimumWidth(0)
                form.setStyleSheet("background-color: #ffffff;")
                form.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
                for child_input in form.findChildren(QLineEdit):
                    child_input.setMinimumWidth(0)
                for child_combo in form.findChildren(QComboBox):
                    child_combo.setMinimumWidth(0)
                    child_combo.setSizeAdjustPolicy(
                        QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
                    )
                    child_combo.setMinimumContentsLength(6)
            self.engine_stack.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            body_layout.addWidget(self.engine_stack)

            opts_box = QFrame()
            opts_box.setObjectName("udsOptsBox")
            opts_box.setMinimumWidth(0)
            opts_box.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            opts_box.setStyleSheet(
                "QFrame#udsOptsBox { background-color: #f9fafb; border: 1px solid #e5e7eb; border-radius: 6px; }"
            )
            opts_layout = QVBoxLayout(opts_box)
            opts_layout.setContentsMargins(10, 8, 10, 8)
            opts_layout.setSpacing(6)

            self.sync_mode_combo.setMaximumWidth(230)
            mode_scope_row = QHBoxLayout()
            mode_scope_row.setSpacing(12)

            mode_col = _labeled_col("Data Mode", self.sync_mode_combo)

            # Put Select button on top row (matching Data Mode height) and scope summary below so it never truncates
            scope_widget.setParent(self)
            scope_widget.hide()
            scope_btn_col = _labeled_col("Scope", self.btn_select_scope)
            self.scope_lbl.setStyleSheet("color: #6b7280; font-size: 8.5pt;")
            self.scope_lbl.setWordWrap(True)

            mode_scope_row.addWidget(mode_col, 1, Qt.AlignmentFlag.AlignTop)
            mode_scope_row.addWidget(scope_btn_col, 1, Qt.AlignmentFlag.AlignTop)
            opts_layout.addLayout(mode_scope_row)

            hints_row = QHBoxLayout()
            hints_row.setSpacing(12)
            hints_row.addWidget(self.sync_hint_lbl, 1, Qt.AlignmentFlag.AlignTop)
            hints_row.addWidget(self.scope_lbl, 1, Qt.AlignmentFlag.AlignTop)
            opts_layout.addLayout(hints_row)
            opts_layout.addWidget(self.hide_system_chk)
            opts_layout.addWidget(self.csv_all_varchar_chk)
            opts_layout.addWidget(self.sn_raw_values_chk)
            opts_layout.addWidget(self.save_standalone_chk)
            opts_layout.addWidget(alias_note)
            body_layout.addWidget(opts_box)
            body_layout.addStretch(1)

            embedded_scroll = QScrollArea()
            embedded_scroll.setWidgetResizable(True)
            embedded_scroll.setFrameShape(QFrame.Shape.NoFrame)
            embedded_scroll.setStyleSheet("QScrollArea { background-color: #ffffff; border: none; }")
            embedded_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            embedded_scroll.setWidget(scroll_body)
            root.addWidget(embedded_scroll, 1)
            self._switch_source_mode(1)

            self.display_name_input.textChanged.connect(self._emit_live_meta)
            self.alias_input.textChanged.connect(self._emit_live_meta)
            self.new_type_combo.currentIndexChanged.connect(self._emit_live_meta)
        else:
            right_layout.addWidget(alias_note)
            right_layout.addStretch()

            splitter.addWidget(right_card)
            splitter.setSizes([530, 390])
            root.addWidget(splitter, 1)

        self.cancel_btn = SecondaryButton("Cancel")
        self.cancel_btn.clicked.connect(self.reject)
        save_label = (
            ("Apply Source" if self.is_editing else "Add Source")
            if self._embedded
            else ("Save Changes" if self.is_editing else "Add to Workspace")
        )
        self.save_btn = PrimaryButton(save_label)
        self.save_btn.clicked.connect(self._on_save_clicked)

        footer = QHBoxLayout()
        footer.setContentsMargins(0, 2 if self._embedded else 0, 0, 0)
        self.test_btn = SecondaryButton("Test Connection")
        if self._embedded:
            self.test_btn.setFixedHeight(26)
            self.test_btn.setStyleSheet(
                "QPushButton { background-color: #ffffff; color: #374151; border: 1px solid #d1d5db; "
                "border-radius: 5px; padding: 2px 10px; font-size: 8.5pt; }"
                "QPushButton:hover { background-color: #f3f4f6; border-color: #9ca3af; }"
            )
        self.test_btn.clicked.connect(self._on_test_clicked)
        footer.addWidget(self.test_btn)
        footer.addStretch()

        if self._embedded:
            self.cancel_btn.setParent(self)
            self.cancel_btn.hide()
            self.save_btn.setParent(self)
            self.save_btn.hide()
        else:
            footer.addWidget(self.cancel_btn)
            footer.addWidget(self.save_btn)
        root.addLayout(footer)

        self._populate_saved_list()
        self._on_new_type_changed()
        self._update_sync_hint()
        self._refresh_scope_label()

    def _update_sync_hint(self) -> None:
        stype = self._current_source_type()
        mode = self.sync_mode_combo.currentData() or "live"
        if stype == "SERVICENOW":
            if mode == "cached":
                self.sync_hint_lbl.setText("Caches selected tables locally for fast queries (use Refresh to pull updates).")
            else:
                self.sync_hint_lbl.setText("Fetches fresh records from the ServiceNow API on each query.")
        elif mode == "cached":
            self.sync_hint_lbl.setText("Downloads and caches a local copy for fast queries (use Refresh to pull updates).")
        else:
            self.sync_hint_lbl.setText("Queries run live against the source in real time. No data is cached locally.")

    def _refresh_scope_label(self) -> None:
        stype = self._current_source_type()
        is_flat = stype in ("CSV", "FILE", "FLAT_FILE", "SQLITE", "SERVICENOW")
        self.btn_select_scope.setText("Select Tables" if is_flat else "Select Schemas / Tables")
        if not self._selected_tables:
            self.scope_lbl.setText("All tables" if is_flat else "All schemas & tables")
        else:
            if is_flat:
                self.scope_lbl.setText(f"{len(self._selected_tables)} table(s) selected")
            else:
                schemas = {x.get("schema", "") for x in self._selected_tables if x.get("schema")}
                if schemas:
                    self.scope_lbl.setText(f"{len(self._selected_tables)} table(s) in {len(schemas)} schema(s)")
                else:
                    self.scope_lbl.setText(f"{len(self._selected_tables)} table(s) selected")

    def _on_select_scope(self) -> None:
        ok, msg = self._validate(require_mount_names=False)
        if not ok:
            QMessageBox.warning(self, "Connection Required", msg)
            return
        payload = self.getData()
        picker = _SchemaTablePickerDialog(self, payload, preselected=self._selected_tables)
        if picker.exec() == QDialog.DialogCode.Accepted:
            self._selected_tables = picker.get_selected_tables()
            self._refresh_scope_label()

    def _switch_source_mode(self, idx: int) -> None:
        self.btn_mode_link.setChecked(idx == 0)
        self.btn_mode_new.setChecked(idx == 1)
        self.left_stack.setCurrentIndex(idx)
        self._update_engine_option_visibility(self._current_source_type())

    @staticmethod
    def _source_signature(src: dict[str, Any]) -> tuple[Any, ...]:
        stype = (src.get("source_type") or src.get("type_code") or src.get("db_type") or "").upper()
        if stype.startswith("ORACLE"):
            stype = "ORACLE"
        elif stype == "XLSX":
            stype = "EXCEL"
        if stype in ("SQLITE", "CSV", "FILE", "FLAT_FILE", "EXCEL"):
            path = str(src.get("db_path") or src.get("file_path") or "").strip().lower()
            return (stype, os.path.normpath(path) if path else "")
        if stype == "SERVICENOW":
            return (stype, str(src.get("instance_url") or src.get("service_url") or "").strip().lower().rstrip("/"))
        return (
            stype,
            str(src.get("host") or "").strip().lower(),
            str(src.get("port") or ""),
            str(src.get("database") or src.get("database_name") or "").strip().lower(),
            str(src.get("user") or src.get("username") or "").strip().lower(),
        )

    def _is_already_added(self, candidate: dict[str, Any]) -> bool:
        editing_id = self.conn_data.get("id")
        cand_linked_id = candidate.get("id") if "type_code" in candidate else candidate.get("linked_connection_id")
        cand_sig = self._source_signature(candidate)
        for ex in self._existing_sources:
            if self.is_editing and editing_id and ex.get("id") == editing_id:
                continue
            if self.is_editing and ex is self.conn_data:
                continue
            if cand_linked_id and ex.get("linked_connection_id") == cand_linked_id:
                return True
            if cand_sig == self._source_signature(ex):
                return True
        return False

    def _populate_saved_list(self, filter_text: str = "") -> None:
        self.saved_list.clear()
        needle = filter_text.strip().lower()
        icon_map = {
            "POSTGRES": "assets/postgresql.svg",
            "ORACLE_DB": "assets/oracle.svg",
            "ORACLE_FA": "assets/oracle.svg",
            "ORACLE": "assets/oracle.svg",
            "SQLITE": "assets/sqlite.svg",
            "CSV": "assets/csv.svg",
            "EXCEL": "assets/excel.svg",
            "XLSX": "assets/excel.svg",
            "SERVICENOW": "assets/servicenow.svg",
        }
        for c in self._saved_connections:
            if self._is_already_added(c):
                continue
            name = c.get("name") or "Unnamed"
            tcode = c.get("type_code") or ""
            detail = c.get("host") or c.get("db_path") or c.get("instance_url") or c.get("database") or ""
            hay = f"{name} {tcode} {detail}".lower()
            if needle and needle not in hay:
                continue
            item = QListWidgetItem(f"{name}  ({tcode})\n{detail}")
            icon_rel = icon_map.get(tcode)
            if icon_rel:
                icon_path = db.resource_path(icon_rel)
                if os.path.exists(icon_path):
                    item.setIcon(QIcon(icon_path))
            item.setData(Qt.ItemDataRole.UserRole, c)
            self.saved_list.addItem(item)

    def _filter_saved_list(self, text: str) -> None:
        self._populate_saved_list(text)

    def _on_saved_item_selected(self, current: QListWidgetItem | None, _prev: QListWidgetItem | None) -> None:
        if not current:
            return
        conn = current.data(Qt.ItemDataRole.UserRole)
        if not isinstance(conn, dict):
            return
        self._selected_saved_conn = conn
        if not self.is_editing:
            self.display_name_input.setText(conn.get("name") or "")
            self._selected_tables = []
            self._refresh_scope_label()
        tcode = (conn.get("type_code") or "POSTGRES").upper()
        self.sync_mode_combo.setCurrentIndex(0)
        self._update_engine_option_visibility(tcode)

    def _on_new_type_changed(self) -> None:
        code = self.new_type_combo.currentData() or "POSTGRES"
        if code in self.engine_forms:
            self.engine_stack.setCurrentWidget(self.engine_forms[code])
        self._sync_embedded_stack_height()
        self.sync_mode_combo.setCurrentIndex(0)
        self._update_engine_option_visibility(code)

    @staticmethod
    def _set_form_row_visible(form_layout: QFormLayout, field: QWidget, visible: bool) -> None:
        label = form_layout.labelForField(field)
        if label:
            label.setVisible(visible)
        field.setVisible(visible)

    def _update_engine_option_visibility(self, source_type: str) -> None:
        t = (source_type or "").upper()
        is_pg = t == "POSTGRES"
        is_pg_or_ora = is_pg or t.startswith("ORACLE")
        is_csv = t in ("CSV", "FILE", "FLAT_FILE")
        is_excel = t in ("EXCEL", "XLSX")
        is_sn = t == "SERVICENOW"
        is_local_file = is_csv or is_excel or t == "SQLITE"
        has_mode_choice = not is_local_file and not is_pg

        if is_local_file:
            self.local_mode_lbl.setText("Local File (reads directly from disk)")
        elif is_pg:
            self.local_mode_lbl.setText("Live (No local cache)")
            idx_live = self.sync_mode_combo.findData("live")
            if idx_live >= 0:
                self.sync_mode_combo.setCurrentIndex(idx_live)

        self._set_form_row_visible(self._mount_form, self.sync_mode_combo, has_mode_choice)
        self._set_form_row_visible(self._mount_form, self.local_mode_lbl, not has_mode_choice)
        self._set_form_row_visible(self._mount_form, self.sync_hint_lbl, not is_local_file)
        self.hide_system_chk.setVisible(is_pg_or_ora)
        self.csv_all_varchar_chk.setVisible(is_csv)
        self.sn_raw_values_chk.setVisible(is_sn)
        self._update_sync_hint()
        self._refresh_scope_label()

    def _browse_path(self) -> None:
        code = self.new_type_combo.currentData()
        if code == "SQLITE":
            path, _ = QFileDialog.getOpenFileName(
                self, "Select SQLite Database", "", "SQLite Files (*.db *.sqlite *.sqlite3);;All Files (*)"
            )
        else:
            path, _ = QFileDialog.getOpenFileName(
                self, "Select CSV File", "", "CSV Files (*.csv);;All Files (*)"
            )
        if path:
            self.path_input.setText(path)

    def _on_display_name_changed(self, text: str) -> None:
        if not self._alias_manually_edited:
            self.alias_input.setText(db.sanitize_sql_alias(text))

    def _on_alias_edited(self, _text: str) -> None:
        self._alias_manually_edited = True

    def _current_source_type(self) -> str:
        if self._selected_saved_conn and (self.is_editing or self.left_stack.currentIndex() == 0):
            return (self._selected_saved_conn.get("type_code") or "POSTGRES").upper()
        return (self.new_type_combo.currentData() or "POSTGRES").upper()

    def _populate_for_edit(self) -> None:
        self.btn_mode_link.setVisible(False)
        self.btn_mode_new.setVisible(False)
        self.save_standalone_chk.setVisible(False)
        self.new_type_combo.setEnabled(
            not self.is_editing or (self._embedded and not self.conn_data.get("id"))
        )

        linked_id = self.conn_data.get("linked_connection_id")
        linked_conn: dict[str, Any] | None = None
        if linked_id:
            for c in self._saved_connections:
                if c.get("id") == linked_id:
                    linked_conn = c
                    break
            self._selected_saved_conn = linked_conn or self.conn_data

        source_payload = linked_conn or self.conn_data
        stype = (
            source_payload.get("type_code")
            or source_payload.get("source_type")
            or "POSTGRES"
        ).upper()
        if stype.startswith("ORACLE"):
            stype = "ORACLE"
        elif stype == "XLSX":
            stype = "EXCEL"

        self._switch_source_mode(1)
        idx_t = self.new_type_combo.findData(stype)
        if idx_t >= 0:
            self.new_type_combo.blockSignals(True)
            self.new_type_combo.setCurrentIndex(idx_t)
            self.new_type_combo.blockSignals(False)
        if stype in self.engine_forms:
            self.engine_stack.setCurrentWidget(self.engine_forms[stype])
        if not self._embedded and hasattr(self, "_engine_select_widget"):
            self._engine_select_widget.setVisible(not self.is_editing)
            if hasattr(self, "_edit_engine_hdr"):
                engine_label = dict(self.ENGINE_CHOICES).get(stype, stype.title())
                self._edit_engine_hdr.setText(f"{engine_label} Connection")
                self._edit_engine_hdr.setVisible(self.is_editing)
        self._sync_embedded_stack_height()
        self._update_engine_option_visibility(stype)

        form = self.engine_forms.get(stype)
        if form:
            form.load_data(source_payload)
        self.engine_stack.setEnabled(True)

        self.display_name_input.setText(self.conn_data.get("display_name") or self.conn_data.get("name") or "")
        alias = self.conn_data.get("alias") or self.conn_data.get("short_name") or ""
        if alias:
            self._alias_manually_edited = True
            self.alias_input.setText(alias)
        else:
            self._alias_manually_edited = False
            self.alias_input.clear()
        sync_mode = (self.conn_data.get("sync_mode") or "live").lower()
        idx_sync = self.sync_mode_combo.findData(sync_mode)
        if idx_sync >= 0:
            self.sync_mode_combo.setCurrentIndex(idx_sync)

        opts = self.conn_data.get("options") or {}
        if not opts and isinstance(self.conn_data.get("options_json"), str):
            try:
                opts = json.loads(self.conn_data["options_json"])
            except Exception:
                opts = {}
        self.hide_system_chk.setChecked(bool(opts.get("hide_system_schemas", True)))
        self.csv_all_varchar_chk.setChecked(bool(opts.get("all_varchar")))
        self.sn_raw_values_chk.setChecked(bool(opts.get("use_raw_values")))
        self._refresh_scope_label()

    @staticmethod
    def _compact_embedded_form(form: BaseEngineForm) -> None:
        """Hides redundant headers/GENERAL fields and tightens spacing for compact embedded UDS layout."""
        top_hdr = form.findChild(QWidget, "formTopHeader")
        if top_hdr:
            top_hdr.setVisible(False)
        for sec in form.findChildren(QWidget, "formSectionHeaderContainer"):
            lbl = sec.findChild(QLabel)
            if lbl and lbl.text().strip().upper() in ("GENERAL", "SERVER & CREDENTIALS"):
                sec.setVisible(False)
        if hasattr(form, "general_form"):
            for i in range(form.general_form.rowCount()):
                for role in (QFormLayout.ItemRole.LabelRole, QFormLayout.ItemRole.FieldRole):
                    item = form.general_form.itemAt(i, role)
                    if item and item.widget():
                        item.widget().setVisible(False)
        if form.layout():
            form.layout().setContentsMargins(0, 0, 0, 0)
            form.layout().setSpacing(4)
        form.setMinimumWidth(0)
        form.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        for sub_layout in form.findChildren(QFormLayout):
            sub_layout.setContentsMargins(0, 0, 0, 0)
            sub_layout.setVerticalSpacing(6)
            sub_layout.setHorizontalSpacing(12)
            sub_layout.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
            sub_layout.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            sub_layout.setFormAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            for r in range(sub_layout.rowCount()):
                lbl_item = sub_layout.itemAt(r, QFormLayout.ItemRole.LabelRole)
                if lbl_item and isinstance(lbl_item.widget(), QLabel):
                    lbl_w = lbl_item.widget()
                    lbl_w.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                    lbl_w.setFixedWidth(90)
                fld_item = sub_layout.itemAt(r, QFormLayout.ItemRole.FieldRole)
                if fld_item and fld_item.widget():
                    fld_w = fld_item.widget()
                    fld_w.setMinimumWidth(0)
                    fld_w.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
                    if isinstance(fld_w, QComboBox):
                        fld_w.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
                        fld_w.setMinimumContentsLength(8)

    def _sync_embedded_general_fields(self, form: BaseEngineForm) -> None:
        """Copies Display Name and SQL Alias into the hidden EngineForm Name/Short Name inputs."""
        dname = self.display_name_input.text().strip() or "test_source"
        alias = db.sanitize_sql_alias(self.alias_input.text().strip() or dname)
        if hasattr(form, "name_input"):
            form.name_input.setText(dname)
        if hasattr(form, "short_name_input"):
            form.short_name_input.setText(alias)

    def _validate(self, require_mount_names: bool = True) -> tuple[bool, str]:
        if require_mount_names:
            if not self.display_name_input.text().strip():
                return False, "Please enter a Display Name."
            if not self.alias_input.text().strip():
                return False, "Please enter a SQL Alias."
        if self.left_stack.currentIndex() == 0:
            if not self._selected_saved_conn:
                return False, "Please select a saved connection from the list."
        else:
            stype = self.new_type_combo.currentData() or "POSTGRES"
            form = self.engine_forms.get(stype)
            if form:
                self._sync_embedded_general_fields(form)
                ok, msg = form.validate_inputs()
                if not ok and "connection group" in (msg or "").lower() and not self.save_standalone_chk.isChecked():
                    return True, ""
                return ok, msg
        return True, ""

    def _on_test_clicked(self) -> None:
        ok, msg = self._validate(require_mount_names=False)
        if not ok:
            QMessageBox.warning(self, "Validation", msg)
            return
        payload = self.getData()
        self.test_btn.start_loading("Testing")
        self._test_worker = WorkerThread(lambda: db.test_data_source_connection(payload))
        self._test_worker.finished_signal.connect(self._on_test_finished)
        self._test_worker.start()

    def _on_test_finished(self, result: Any, error: Exception | str | None) -> None:
        self.test_btn.stop_loading()
        if error:
            QMessageBox.critical(self, "Connection Test Failed", str(error))
            return
        if isinstance(result, tuple):
            ok, msg, *_rest = result
        else:
            ok, msg = False, str(result)
        if ok:
            QMessageBox.information(self, "Connection Test", msg or "Connection successful!")
        else:
            QMessageBox.critical(self, "Connection Test Failed", msg or "Could not connect.")

    def _on_save_clicked(self) -> None:
        ok, msg, payload = self.validate_and_get_data()
        if not ok or payload is None:
            QMessageBox.warning(self, "Validation" if "already added" not in msg else "Duplicate Connection", msg)
            return
        self._stop_test_worker()
        if self._embedded:
            self.source_submitted.emit(payload)
        else:
            self.accept()

    def validate_and_get_data(self) -> tuple[bool, str, dict[str, Any] | None]:
        """Validates current form inputs and returns ``(ok, error_message, payload)``."""
        ok, msg = self._validate()
        if not ok:
            return False, msg, None
        payload = self.getData()
        if self._is_already_added(payload):
            return False, "This connection is already added to the workspace.", None
        return True, "", payload

    def load_source(
        self,
        conn_data: dict[str, Any] | None = None,
        is_editing: bool = False,
        existing_sources: list[dict[str, Any]] | None = None,
    ) -> None:
        """Resets or populates the embedded editor for a given source."""
        self._stop_test_worker()
        self.conn_data = dict(conn_data) if conn_data else {}
        self.is_editing = is_editing or bool(conn_data)
        self._existing_sources = list(existing_sources or [])
        self._alias_manually_edited = False
        self._selected_saved_conn = None
        self._selected_tables = list(self.conn_data.get("selected_tables") or [])

        if self.is_editing:
            self._populate_for_edit()
        else:
            self.btn_mode_link.setVisible(not self._embedded)
            self.btn_mode_new.setVisible(not self._embedded)
            self.save_standalone_chk.setVisible(True)
            self.new_type_combo.setEnabled(True)
            self.display_name_input.clear()
            self.alias_input.clear()
            idx_live = self.sync_mode_combo.findData("live")
            if idx_live >= 0:
                self.sync_mode_combo.setCurrentIndex(idx_live)
            self.hide_system_chk.setChecked(True)
            self.csv_all_varchar_chk.setChecked(False)
            self.sn_raw_values_chk.setChecked(False)
            if not self._embedded:
                self.saved_list.clearSelection()
                self.saved_list.setCurrentRow(-1)
            for form in self.engine_forms.values():
                if hasattr(form, "clear_data"):
                    form.clear_data()
            self._switch_source_mode(1 if self._embedded else 0)
            self._refresh_scope_label()

        if self._embedded:
            self.save_btn.setText("Apply Source" if self.is_editing else "Add Source")

    def stop_workers(self) -> None:
        """Stops any active connection-test background worker."""
        self._stop_test_worker()

    def _style_combo_popups(self) -> None:
        """Applies explicit light popup styling directly to every QComboBox view (fixes Windows 11 black popup)."""
        popup_css = (
            "QAbstractItemView { background-color: #ffffff; color: #111827; border: 1px solid #d1d5db; outline: none; }"
            "QAbstractItemView::item { padding: 4px 8px; color: #111827; background-color: #ffffff; }"
            "QAbstractItemView::item:hover { background-color: #eff6ff; color: #1d4ed8; }"
            "QAbstractItemView::item:selected { background-color: #eff6ff; color: #1d4ed8; }"
        )
        for combo in self.findChildren(QComboBox):
            view = combo.view()
            if view is not None:
                view.setStyleSheet(popup_css)

    def _sync_embedded_stack_height(self) -> None:
        if not self._embedded:
            return
        cur = self.engine_stack.currentWidget()
        if cur is not None:
            cur.adjustSize()
            h = max(110, cur.sizeHint().height())
            self.engine_stack.setFixedHeight(h)

    def _emit_live_meta(self, *_args: Any) -> None:
        dname = self.display_name_input.text().strip() or "New Source"
        alias = db.sanitize_sql_alias(self.alias_input.text().strip() or dname)
        stype = self.new_type_combo.currentData() or "POSTGRES"
        self.live_meta_changed.emit(dname, alias, stype)

    def reject(self) -> None:
        self._stop_test_worker()
        super().reject()

    def _stop_test_worker(self) -> None:
        worker = getattr(self, "_test_worker", None)
        if worker is not None and worker.isRunning():
            try:
                worker.finished_signal.disconnect(self._on_test_finished)
            except Exception:
                pass
            worker.wait(1500)

    def getData(self) -> dict[str, Any]:
        """Returns the normalized UDS data source payload."""
        display_name = self.display_name_input.text().strip()
        alias = db.sanitize_sql_alias(self.alias_input.text().strip() or display_name)
        stype_cur = self._current_source_type()
        if stype_cur == "POSTGRES":
            sync_mode = "live"
        else:
            sync_mode = self.sync_mode_combo.currentData() or "live"
        options: dict[str, Any] = {
            "pg_connection_limit": 16,
            "pg_array_as_varchar": False,
            "hide_system_schemas": self.hide_system_chk.isChecked(),
            "all_varchar": self.csv_all_varchar_chk.isChecked(),
            "use_raw_values": self.sn_raw_values_chk.isChecked(),
        }
        cfg_json = json.dumps({"selected_tables": self._selected_tables}) if self._selected_tables else None

        if self.left_stack.currentIndex() == 0 and self._selected_saved_conn:
            linked = self._selected_saved_conn
            stype = (linked.get("type_code") or "POSTGRES").upper()
            return {
                "name": display_name,
                "display_name": display_name,
                "short_name": alias,
                "source_name": alias,
                "alias": alias,
                "source_type": stype,
                "linked_connection_id": linked["id"],
                "host": linked.get("host"),
                "port": linked.get("port"),
                "database": linked.get("database"),
                "database_name": linked.get("database"),
                "user": linked.get("user"),
                "username": linked.get("user"),
                "password": linked.get("password"),
                "db_path": linked.get("db_path"),
                "file_path": linked.get("db_path"),
                "instance_url": linked.get("instance_url"),
                "selected_tables": list(self._selected_tables) if self._selected_tables else None,
                "config_json": cfg_json,
                "sync_mode": sync_mode,
                "read_only": True,
                "options": options,
                "options_json": json.dumps(options),
            }

        stype = self.new_type_combo.currentData() or "POSTGRES"
        form = self.engine_forms.get(stype)
        if form:
            self._sync_embedded_general_fields(form)
        raw = form.get_data() if form else {}
        linked_id = None
        if self.is_editing and self._selected_saved_conn:
            linked = self._selected_saved_conn
            conn_keys = ("host", "port", "database", "user", "password", "db_path", "instance_url")
            unchanged = all(str(raw.get(k) or "") == str(linked.get(k) or "") for k in conn_keys)
            if unchanged:
                linked_id = linked.get("id")
        return {
            **raw,
            "name": display_name,
            "display_name": display_name,
            "short_name": alias,
            "source_name": alias,
            "alias": alias,
            "source_type": stype,
            "linked_connection_id": linked_id,
            "selected_tables": list(self._selected_tables) if self._selected_tables else None,
            "config_json": cfg_json,
            "sync_mode": sync_mode,
            "read_only": True,
            "save_standalone": self.save_standalone_chk.isChecked(),
            "options": options,
            "options_json": json.dumps(options),
        }
