# dialogs/connections/uds_source_dialog.py
"""Unified Data Source 'Add / Edit Data Source' dialog with Link-Existing, New-Connection, and Scope Picker."""

from __future__ import annotations

import json
import os
from typing import Any
from PySide6.QtCore import QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QIcon, QPainter, QPainterPath, QPen

from db.connectors import get_connector_icon_path, get_connector_short_label
from db.inspection.introspection import fetch_source_schema_objects as _fetch_source_schema_objects
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QProxyStyle,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableWidget,
    QTableWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

import db
from db.engines.duckdb_manager import DuckDBManager
from dialogs.connections.engine_forms import (
    BaseEngineForm,
    CSVEngineForm,
    ExcelEngineForm,
    OracleEngineForm,
    PostgresEngineForm,
    SQLiteEngineForm,
    SalesforceEngineForm,
    ServiceNowEngineForm,
)
from ui.components import LoadingOverlay, PrimaryButton, SearchBox, SecondaryButton, accept_with_loading
from workers.task_runner import run_task


def _detach_worker(worker: Any) -> None:
    """Disconnect task callbacks so a closing dialog never handles stale results."""
    if worker is None:
        return
    signals = getattr(worker, "signals", None)
    if signals is not None:
        for sig_name in ("finished", "error"):
            sig = getattr(signals, sig_name, None)
            if sig is not None:
                try:
                    sig.disconnect()
                except Exception:
                    pass
    elif hasattr(worker, "isRunning") and worker.isRunning():
        worker.wait(1000)


class _CrispCheckBoxStyle(QProxyStyle):
    """Draws vector-crisp checkboxes in QTreeWidget at any DPI scale."""

    def drawPrimitive(self, element, option, painter, widget=None):
        if element == QStyle.PrimitiveElement.PE_IndicatorItemViewItemCheck:
            state = option.state
            checked = bool(state & QStyle.StateFlag.State_On)
            partial = bool(state & QStyle.StateFlag.State_NoChange)
            hovered = bool(state & QStyle.StateFlag.State_MouseOver)

            painter.save()
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

            size = 14.0
            cx = option.rect.x() + option.rect.width() / 2.0
            cy = option.rect.y() + option.rect.height() / 2.0
            box = QRectF(round(cx - size / 2.0) + 0.5, round(cy - size / 2.0) + 0.5, size - 1.0, size - 1.0)

            if checked or partial:
                fill = QColor("#0369a1") if hovered else QColor("#0284c7")
                painter.setPen(QPen(fill, 1.0))
                painter.setBrush(fill)
                painter.drawRoundedRect(box, 3.0, 3.0)

                pen = QPen(QColor("#ffffff"), 1.7)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                painter.setPen(pen)
                painter.setBrush(Qt.BrushStyle.NoBrush)

                x0, y0 = box.left(), box.top()
                w, h = box.width(), box.height()
                path = QPainterPath()
                path.moveTo(x0 + w * 0.22, y0 + h * 0.53)
                path.lineTo(x0 + w * 0.42, y0 + h * 0.73)
                path.lineTo(x0 + w * 0.79, y0 + h * 0.30)
                painter.drawPath(path)
            else:
                border = QColor("#0284c7") if hovered else QColor("#9ca3af")
                painter.setPen(QPen(border, 1.0))
                painter.setBrush(QColor("#ffffff"))
                painter.drawRoundedRect(box, 3.0, 3.0)

            painter.restore()
            return
        super().drawPrimitive(element, option, painter, widget)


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
        self._worker: Any = None
        self._schema_map: dict[str, list[str]] = {}
        self._selected_by_schema: dict[str, set[str]] = {}
        self._loaded_schemas: set[str] = set()
        self._total_tables: int = 0
        self._filter_timer = QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(180)
        self._filter_timer.timeout.connect(self._apply_filter_tree)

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
        self.search_box.textChanged.connect(lambda _text: self._filter_timer.start())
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
        self._checkbox_style = _CrispCheckBoxStyle(self.tree.style().objectName())
        self._checkbox_style.setParent(self.tree)
        self.tree.setStyle(self._checkbox_style)
        stype = (self.source_payload.get("source_type") or self.source_payload.get("db_type") or "").upper()
        self._flat_tables_mode = stype in ("CSV", "FILE", "FLAT_FILE", "EXCEL", "XLSX", "SQLITE", "SERVICENOW", "SALESFORCE")
        self.tree.setHeaderHidden(True)
        self.tree.setUniformRowHeights(True)
        self.tree.itemChanged.connect(self._on_item_changed)
        self.tree.itemExpanded.connect(self._on_schema_expanded)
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
        self._worker = run_task(
            lambda: _fetch_source_schema_objects(self.source_payload),
            on_success=lambda result: self._on_loaded(result, None),
            on_error=lambda error: self._on_loaded(None, error),
            parent=self,
        )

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

        self._schema_map = {}
        self._type_by_key: dict[tuple[str, str], str] = {}
        self._selected_by_schema = {}
        self._loaded_schemas = set()
        self._total_tables = 0

        normalized_map: dict[str, list[str]] = {}
        for sch_name, entries in schema_map.items():
            names: list[str] = []
            for entry in entries:
                if isinstance(entry, dict):
                    t_name = str(entry.get("name") or "")
                    t_type = str(entry.get("type") or "TABLE").upper()
                else:
                    t_name = str(entry)
                    t_type = "TABLE"
                if not t_name:
                    continue
                names.append(t_name)
                self._type_by_key[(sch_name.lower(), t_name.lower())] = t_type
            normalized_map[sch_name] = names
        schema_map = normalized_map

        self.tree.setUpdatesEnabled(False)
        self.tree.blockSignals(True)
        try:
            self.tree.clear()
            if self._flat_tables_mode:
                all_tbls = sorted({tbl for tbls in schema_map.values() for tbl in tbls})
                self._total_tables = len(all_tbls)
                items: list[QTreeWidgetItem] = []
                for tbl in all_tbls:
                    t_item = QTreeWidgetItem([tbl])
                    t_item.setFlags(t_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    is_checked = (not pre_set) or any(t == tbl.lower() for _s, t in pre_set)
                    t_item.setCheckState(0, Qt.CheckState.Checked if is_checked else Qt.CheckState.Unchecked)
                    items.append(t_item)
                self.tree.addTopLevelItems(items)
            else:
                top_items: list[QTreeWidgetItem] = []
                expand_all = len(schema_map) <= 3
                for sch_name, tables in sorted(schema_map.items()):
                    self._schema_map[sch_name] = list(tables)
                    self._total_tables += len(tables)
                    selected_set = {
                        tbl
                        for tbl in tables
                        if (not pre_set)
                        or (sch_name.lower(), tbl.lower()) in pre_set
                        or ("", tbl.lower()) in pre_set
                    }
                    self._selected_by_schema[sch_name] = selected_set

                    sch_item = QTreeWidgetItem([sch_name])
                    sch_item.setFlags(sch_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    sch_item.setCheckState(0, self._schema_check_state(sch_name))
                    if tables:
                        sch_item.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator)
                    top_items.append(sch_item)
                self.tree.addTopLevelItems(top_items)
                if expand_all:
                    for top in top_items:
                        self._ensure_schema_children(top)
                        top.setExpanded(True)
        finally:
            self.tree.blockSignals(False)
            self.tree.setUpdatesEnabled(True)
        self._update_selected_count_status()

    def _schema_check_state(self, sch_name: str) -> Qt.CheckState:
        tables = self._schema_map.get(sch_name) or []
        checked_count = len(self._selected_by_schema.get(sch_name) or set())
        if checked_count == len(tables) and tables:
            return Qt.CheckState.Checked
        if checked_count > 0:
            return Qt.CheckState.PartiallyChecked
        return Qt.CheckState.Unchecked

    def _ensure_schema_children(self, sch_item: QTreeWidgetItem) -> None:
        sch_name = sch_item.text(0)
        if self._flat_tables_mode or sch_name in self._loaded_schemas:
            return
        tables = self._schema_map.get(sch_name) or []
        selected_set = self._selected_by_schema.get(sch_name) or set()
        self._loaded_schemas.add(sch_name)
        children: list[QTreeWidgetItem] = []
        for tbl in tables:
            t_item = QTreeWidgetItem([tbl])
            t_item.setFlags(t_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            t_item.setCheckState(0, Qt.CheckState.Checked if tbl in selected_set else Qt.CheckState.Unchecked)
            children.append(t_item)
        if children:
            sch_item.addChildren(children)

    def _on_schema_expanded(self, item: QTreeWidgetItem) -> None:
        if item.parent() is None and not self._flat_tables_mode:
            self.tree.setUpdatesEnabled(False)
            self.tree.blockSignals(True)
            try:
                self._ensure_schema_children(item)
            finally:
                self.tree.blockSignals(False)
                self.tree.setUpdatesEnabled(True)

    def _on_item_changed(self, item: QTreeWidgetItem, _col: int) -> None:
        if self._flat_tables_mode:
            self._update_selected_count_status()
            return

        parent = item.parent()
        self.tree.blockSignals(True)
        try:
            if parent is None:
                sch_name = item.text(0)
                state = item.checkState(0)
                if state != Qt.CheckState.PartiallyChecked:
                    if state == Qt.CheckState.Checked:
                        self._selected_by_schema[sch_name] = set(self._schema_map.get(sch_name) or [])
                    else:
                        self._selected_by_schema[sch_name] = set()
                    if sch_name in self._loaded_schemas:
                        self.tree.setUpdatesEnabled(False)
                        try:
                            for i in range(item.childCount()):
                                item.child(i).setCheckState(0, state)
                        finally:
                            self.tree.setUpdatesEnabled(True)
            else:
                sch_name = parent.text(0)
                tbl_name = item.text(0)
                selected_set = self._selected_by_schema.setdefault(sch_name, set())
                if item.checkState(0) == Qt.CheckState.Checked:
                    selected_set.add(tbl_name)
                else:
                    selected_set.discard(tbl_name)
                parent.setCheckState(0, self._schema_check_state(sch_name))
        finally:
            self.tree.blockSignals(False)
        self._update_selected_count_status()

    def _update_selected_count_status(self) -> None:
        if self._flat_tables_mode:
            total = self.tree.topLevelItemCount()
            checked = sum(
                1
                for i in range(total)
                if self.tree.topLevelItem(i).checkState(0) == Qt.CheckState.Checked
            )
        else:
            total = self._total_tables
            checked = sum(len(s) for s in self._selected_by_schema.values())
        if total > 0:
            self.status_lbl.setText(f"{checked} of {total} table(s) selected.")

    def _set_all_checked(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        self.tree.setUpdatesEnabled(False)
        self.tree.blockSignals(True)
        try:
            if self._flat_tables_mode:
                for i in range(self.tree.topLevelItemCount()):
                    self.tree.topLevelItem(i).setCheckState(0, state)
            else:
                for sch_name, tables in self._schema_map.items():
                    self._selected_by_schema[sch_name] = set(tables) if checked else set()
                for i in range(self.tree.topLevelItemCount()):
                    top = self.tree.topLevelItem(i)
                    top.setCheckState(0, state)
                    if top.text(0) in self._loaded_schemas:
                        for j in range(top.childCount()):
                            top.child(j).setCheckState(0, state)
        finally:
            self.tree.blockSignals(False)
            self.tree.setUpdatesEnabled(True)
        self._update_selected_count_status()

    def _apply_filter_tree(self) -> None:
        self._filter_tree(self.search_box.text())

    def _filter_tree(self, text: str) -> None:
        needle = text.strip().lower()
        self.tree.setUpdatesEnabled(False)
        self.tree.blockSignals(True)
        try:
            for i in range(self.tree.topLevelItemCount()):
                top = self.tree.topLevelItem(i)
                if self._flat_tables_mode:
                    match = (not needle) or (needle in top.text(0).lower())
                    top.setHidden(not match)
                    continue
                sch_name = top.text(0)
                sch_match = needle in sch_name.lower()
                if not needle:
                    top.setHidden(False)
                    if sch_name in self._loaded_schemas:
                        for j in range(top.childCount()):
                            top.child(j).setHidden(False)
                    continue
                tables = self._schema_map.get(sch_name) or []
                matching_tbls = [t for t in tables if needle in t.lower()]
                any_child = bool(matching_tbls)
                if sch_match or any_child:
                    top.setHidden(False)
                    if any_child and sch_name not in self._loaded_schemas:
                        self._ensure_schema_children(top)
                    if sch_name in self._loaded_schemas:
                        for j in range(top.childCount()):
                            ch = top.child(j)
                            ch.setHidden(not (sch_match or (needle in ch.text(0).lower())))
                    if any_child:
                        top.setExpanded(True)
                else:
                    top.setHidden(True)
        finally:
            self.tree.blockSignals(False)
            self.tree.setUpdatesEnabled(True)

    def get_selected_tables(self) -> list[dict[str, str]]:
        """Returns [] if all tables are checked (meaning 'All'), otherwise the selected list."""
        stype = (self.source_payload.get("source_type") or self.source_payload.get("db_type") or "").upper()
        is_sn = stype in ("SERVICENOW", "SALESFORCE")
        selected: list[dict[str, str]] = []
        seen_names: set[str] = set()
        if self._flat_tables_mode:
            total = self.tree.topLevelItemCount()
            for i in range(total):
                top = self.tree.topLevelItem(i)
                if top.checkState(0) == Qt.CheckState.Checked:
                    tname = top.text(0)
                    obj_type = self._type_by_key.get(("main", tname.lower()), "TABLE")
                    selected.append({"schema": "main", "name": tname, "type": obj_type})
        else:
            total = self._total_tables
            for sch_name in sorted(self._schema_map.keys()):
                selected_set = self._selected_by_schema.get(sch_name) or set()
                for tname in self._schema_map[sch_name]:
                    if tname in selected_set:
                        obj_type = self._type_by_key.get((sch_name.lower(), tname.lower()), "TABLE")
                        if is_sn:
                            if tname not in seen_names:
                                seen_names.add(tname)
                                selected.append({"schema": "main", "name": tname, "type": obj_type})
                        else:
                            selected.append({"schema": sch_name, "name": tname, "type": obj_type})
        if total > 0 and (len(selected) == 0 or len(selected) == total):
            return []
        return selected

    def reject(self) -> None:
        _detach_worker(self._worker)
        self._worker = None
        super().reject()


_COMPATIBLE_FLAT_TYPES: list[tuple[str, str]] = [
    ("VARCHAR", "VARCHAR"),
    ("BIGINT", "BIGINT"),
    ("INTEGER", "INTEGER"),
    ("DOUBLE", "DOUBLE"),
    ("DECIMAL(18,2)", "DECIMAL(18,2)"),
    ("BOOLEAN", "BOOLEAN"),
    ("DATE", "DATE"),
    ("TIMESTAMP", "TIMESTAMP"),
]


class SchemaOverrideDialog(QDialog):
    """Focused single-table modal to rename a virtual CSV/Excel table, its columns, and compatible types."""

    def __init__(
        self,
        parent: QWidget,
        source_payload: dict[str, Any],
        existing_overrides: dict[str, Any] | None = None,
        target_table: str | None = None,
    ) -> None:
        super().__init__(parent)
        self.source_payload = source_payload
        self._overrides: dict[str, dict[str, Any]] = {
            k: dict(v) for k, v in (existing_overrides or {}).items() if isinstance(v, dict)
        }
        self._target_table = target_table
        self._active_key: str | None = None
        self._active_cols: list[dict[str, str]] = []
        self._initial_snapshot: tuple[str, tuple[tuple[str, str, str], ...]] | None = None
        self._populating: bool = False
        self._worker: Any = None

        self.setWindowTitle("Customize Table and Columns")
        self.resize(720, 360)
        self.setModal(True)
        self.setObjectName("schemaOverrideDialog")
        self.setStyleSheet(
            "QDialog#schemaOverrideDialog { background-color: #ffffff; }"
            "QLineEdit#schemaTableNameInput { background-color: #ffffff; color: #111827; "
            "border: 1px solid #d1d5db; border-radius: 5px; padding: 3px 8px; font-size: 9pt; }"
            "QLineEdit#schemaTableNameInput:focus { border: 1px solid #2563eb; }"
            "QTableWidget#schemaOverrideGrid { background-color: #ffffff; alternate-background-color: #f8fafc; "
            "gridline-color: #e2e8f0; border: 1px solid #d1d5db; border-radius: 0px; font-size: 9pt; }"
            "QTableWidget#schemaOverrideGrid QHeaderView::section { background-color: #f8fafc; color: #374151; "
            "font-weight: 400; font-size: 8.5pt; padding: 6px 10px; border: none; "
            "border-bottom: 1px solid #e2e8f0; border-right: 1px solid #e2e8f0; }"
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(8)

        f_path = str(source_payload.get("file_path") or source_payload.get("db_path") or "")
        src_base = os.path.basename(f_path) if f_path else (source_payload.get("display_name") or "Source")
        self.breadcrumb_lbl = QLabel(f"Source: {src_base}")
        self.breadcrumb_lbl.setStyleSheet("QLabel { color: #6b7280; font-size: 8.5pt; font-weight: 400; }")
        root.addWidget(self.breadcrumb_lbl)

        name_form = QHBoxLayout()
        name_form.setContentsMargins(0, 0, 0, 0)
        name_form.setSpacing(10)
        name_lbl = QLabel("Table Name")
        name_lbl.setStyleSheet("QLabel { color: #374151; font-size: 9pt; font-weight: 400; }")
        self.table_name_input = QLineEdit()
        self.table_name_input.setObjectName("schemaTableNameInput")
        self.table_name_input.setFixedHeight(28)
        self.table_name_input.setMinimumWidth(280)
        self.table_name_input.setMaximumWidth(380)
        self.table_name_input.setPlaceholderText("Virtual table name")
        self.table_name_input.textChanged.connect(self._update_apply_state)
        name_form.addWidget(name_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        name_form.addWidget(self.table_name_input, 1, Qt.AlignmentFlag.AlignVCenter)
        name_form.addStretch(1)
        root.addLayout(name_form)

        self.cols_table = QTableWidget(0, 5)
        self.cols_table.setObjectName("schemaOverrideGrid")
        self.cols_table.setHorizontalHeaderLabels(
            ["Source Column", "Column Name", "Detected", "Type", "Sample"]
        )
        self.cols_table.verticalHeader().setVisible(False)
        self.cols_table.verticalHeader().setDefaultSectionSize(34)
        self.cols_table.setAlternatingRowColors(True)
        self.cols_table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        hh = self.cols_table.horizontalHeader()
        hh.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        self.cols_table.setColumnWidth(3, 140)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.cols_table.itemChanged.connect(self._update_apply_state)
        root.addWidget(self.cols_table, 1)

        footer = QHBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        footer.setSpacing(6)
        self.reset_btn = SecondaryButton("Reset to Defaults")
        self.reset_btn.setFixedHeight(28)
        self.reset_btn.setStyleSheet(
            "QPushButton { background-color: #ffffff; color: #374151; border: 1px solid #d1d5db; "
            "border-radius: 5px; padding: 3px 12px; font-size: 8.5pt; }"
            "QPushButton:hover { background-color: #f3f4f6; border-color: #9ca3af; }"
        )
        self.reset_btn.clicked.connect(self._on_reset)
        footer.addWidget(self.reset_btn)
        footer.addStretch()

        self.cancel_btn = SecondaryButton("Cancel")
        self.cancel_btn.setFixedHeight(28)
        self.cancel_btn.setStyleSheet(
            "QPushButton { background-color: #ffffff; color: #374151; border: 1px solid #d1d5db; "
            "border-radius: 5px; padding: 3px 12px; font-size: 8.5pt; }"
            "QPushButton:hover { background-color: #f3f4f6; border-color: #9ca3af; }"
        )
        self.cancel_btn.clicked.connect(self.reject)
        self.ok_btn = PrimaryButton("Apply")
        self.ok_btn.setFixedHeight(28)
        self.ok_btn.setEnabled(False)
        self.ok_btn.clicked.connect(self._on_accept)
        footer.addWidget(self.cancel_btn)
        footer.addWidget(self.ok_btn)
        root.addLayout(footer)

        self._worker = run_task(
            lambda: DuckDBManager.inspect_flat_file_tables(self.source_payload),
            on_success=lambda result: self._on_loaded(result, None),
            on_error=lambda error: self._on_loaded(None, error),
            parent=self,
        )

    def _resolve_target_table(self, tables: list[dict[str, Any]]) -> dict[str, Any] | None:
        if not tables:
            return None
        if not self._target_table:
            return tables[0]
        needle = self._target_table.strip().lower()
        for tbl in tables:
            if tbl["key"].lower() == needle or tbl["label"].lower() == needle:
                return tbl
            ov = self._overrides.get(tbl["key"]) or {}
            if str(ov.get("table_name") or "").strip().lower() == needle:
                return tbl
        return tables[0]

    def _on_loaded(self, tables: Any, error: Any) -> None:
        if error or not isinstance(tables, list):
            self.breadcrumb_lbl.setStyleSheet("QLabel { color: #b91c1c; font-size: 8.5pt; font-weight: 400; }")
            self.breadcrumb_lbl.setText(f"Could not inspect table: {error or 'Unknown error'}")
            return

        tbl = self._resolve_target_table(tables)
        if not tbl:
            self.breadcrumb_lbl.setText("No table found in source.")
            return

        key = tbl["key"]
        self._active_key = key
        self._active_cols = list(tbl.get("columns") or [])
        f_path = str(self.source_payload.get("file_path") or self.source_payload.get("db_path") or "")
        src_base = os.path.basename(f_path) if f_path else (self.source_payload.get("display_name") or "Source")
        self.breadcrumb_lbl.setText(f"Source: {src_base}  ·  {tbl['label']}  (Original: {key})")

        ov = self._overrides.get(key) or {}
        self._populating = True
        try:
            self.table_name_input.setText(str(ov.get("table_name") or key))
            self.table_name_input.setCursorPosition(0)
            self._populate_grid(ov.get("columns") or [])
        finally:
            self._populating = False
        self._initial_snapshot = self._current_snapshot()
        self._update_apply_state()
        header_h = self.cols_table.horizontalHeader().height() or 30
        grid_h = min(360, header_h + len(self._active_cols) * 34 + 2)
        self.cols_table.setFixedHeight(grid_h)
        self.resize(720, min(580, grid_h + 135))

    def _style_type_combo(
        self,
        combo: QComboBox,
        sample_val: str,
        target_type: str,
        source_type: str = "",
        sample_item: QTableWidgetItem | None = None,
    ) -> None:
        popup_css = (
            "QAbstractItemView { background-color: #ffffff; color: #111827; border: 1px solid #d1d5db; outline: none; }"
            "QAbstractItemView::item { padding: 4px 8px; color: #111827; background-color: #ffffff; }"
            "QAbstractItemView::item:hover { background-color: #eff6ff; color: #1d4ed8; }"
            "QAbstractItemView::item:selected { background-color: #eff6ff; color: #1d4ed8; }"
        )
        is_ok, preview_val = DuckDBManager.preview_sample_cast(sample_val, target_type, source_type)
        if sample_item is not None:
            sample_item.setText(preview_val)
            sample_item.setForeground(QColor("#374151") if (is_ok and preview_val != sample_val) else (QColor("#b45309") if not is_ok else QColor("#6b7280")))
            if is_ok and preview_val != sample_val and sample_val:
                sample_item.setToolTip(f"Original: {sample_val}  →  {target_type}: {preview_val}")
            elif not is_ok:
                sample_item.setToolTip(f"Sample value '{sample_val}' cannot cast to {target_type} (will become NULL)")
            else:
                sample_item.setToolTip("")
        if is_ok:
            combo.setStyleSheet(
                "QComboBox { background-color: transparent; color: #111827; border: none; "
                "border-radius: 0px; padding: 0px 24px 0px 8px; font-size: 9pt; }"
                "QComboBox:hover, QComboBox:focus { background-color: #f1f5f9; }"
                + popup_css
            )
            combo.setToolTip("")
        else:
            combo.setStyleSheet(
                "QComboBox { background-color: #fef3c7; color: #b45309; border: none; "
                "border-radius: 0px; padding: 0px 24px 0px 8px; font-size: 9pt; }"
                + popup_css
            )
            combo.setToolTip(f"Sample value '{sample_val}' cannot cast to {target_type} (will become NULL)")

    def _populate_grid(self, col_overrides: list[dict[str, Any]]) -> None:
        col_ov_map = {
            c.get("source"): c
            for c in col_overrides
            if isinstance(c, dict) and c.get("source")
        }
        muted_color = QColor("#6b7280")
        was_populating = self._populating
        self._populating = True
        try:
            self.cols_table.setRowCount(len(self._active_cols))

            for r_idx, col in enumerate(self._active_cols):
                src_name = col["source"]
                det_type = col["type"]
                sample_val = col.get("sample") or ""
                c_ov = col_ov_map.get(src_name) or {}

                src_item = QTableWidgetItem(src_name)
                src_item.setFlags(src_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                src_item.setForeground(muted_color)
                self.cols_table.setItem(r_idx, 0, src_item)

                name_item = QTableWidgetItem(str(c_ov.get("name") or src_name))
                self.cols_table.setItem(r_idx, 1, name_item)

                det_item = QTableWidgetItem(det_type)
                det_item.setFlags(det_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                det_item.setForeground(muted_color)
                self.cols_table.setItem(r_idx, 2, det_item)

                samp_item = QTableWidgetItem(sample_val)
                samp_item.setFlags(samp_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                samp_item.setForeground(muted_color)
                self.cols_table.setItem(r_idx, 4, samp_item)

                det_upper = det_type.upper()
                compatible = DuckDBManager.compatible_target_types(det_upper, sample_val, _COMPATIBLE_FLAT_TYPES)
                combo = QComboBox()
                for label, val in compatible:
                    combo.addItem(label, val)
                if combo.findData(det_upper) < 0:
                    combo.insertItem(0, det_type, det_upper)

                saved_type = str(c_ov.get("type") or "AUTO").upper()
                display_type = det_upper if saved_type == "AUTO" else saved_type
                idx = combo.findData(display_type)
                if idx >= 0:
                    combo.setCurrentIndex(idx)
                else:
                    combo.addItem(display_type, display_type)
                    combo.setCurrentIndex(combo.count() - 1)
                if combo.count() <= 1:
                    combo.setEnabled(False)
                self._style_type_combo(combo, sample_val, saved_type, det_upper, samp_item)
                combo.currentIndexChanged.connect(
                    lambda _i, cb=combo, sv=sample_val, du=det_upper, si=samp_item: (
                        self._style_type_combo(
                            cb, sv, "AUTO" if (cb.currentData() or du) == du else (cb.currentData() or "AUTO"), du, si
                        ),
                        self._update_apply_state(),
                    )
                )
                self.cols_table.setCellWidget(r_idx, 3, combo)
        finally:
            self._populating = was_populating

    def _current_snapshot(self) -> tuple[str, tuple[tuple[str, str, str], ...]]:
        table_name = self.table_name_input.text().strip()
        column_entries: list[tuple[str, str, str]] = []
        for row in range(self.cols_table.rowCount()):
            src_item = self.cols_table.item(row, 0)
            name_item = self.cols_table.item(row, 1)
            det_item = self.cols_table.item(row, 2)
            cell_widget = self.cols_table.cellWidget(row, 3)
            combo = (
                cell_widget
                if isinstance(cell_widget, QComboBox)
                else (cell_widget.findChild(QComboBox) if cell_widget else None)
            )
            source_col = src_item.text() if src_item else ""
            target_col = (name_item.text().strip() if name_item else "") or source_col
            detected_type = (det_item.text().strip() if det_item else "").upper()
            picked_type = (combo.currentData() if isinstance(combo, QComboBox) else "") or detected_type
            target_type = "AUTO" if str(picked_type).upper() == detected_type else str(picked_type)
            column_entries.append((source_col, target_col, target_type or "AUTO"))
        return table_name, tuple(column_entries)

    def _update_apply_state(self, *_args: Any) -> None:
        if self._populating or not self._active_key or self._initial_snapshot is None:
            self.ok_btn.setEnabled(False)
            return
        has_changes = self._current_snapshot() != self._initial_snapshot
        self.ok_btn.setEnabled(has_changes)

    def _on_reset(self) -> None:
        if not self._active_key:
            return
        self._populating = True
        try:
            self.table_name_input.setText(self._active_key)
            self._populate_grid([])
        finally:
            self._populating = False
        self._update_apply_state()

    def _save_current_table_edits(self) -> None:
        if not self._active_key:
            return
        custom_tbl = self.table_name_input.text().strip()
        cols: list[dict[str, str]] = []
        has_change = bool(custom_tbl and custom_tbl != self._active_key)
        for row in range(self.cols_table.rowCount()):
            src_item = self.cols_table.item(row, 0)
            name_item = self.cols_table.item(row, 1)
            det_item = self.cols_table.item(row, 2)
            cell_w = self.cols_table.cellWidget(row, 3)
            combo = cell_w if isinstance(cell_w, QComboBox) else (cell_w.findChild(QComboBox) if cell_w else None)
            src_col = src_item.text() if src_item else ""
            dst_col = (name_item.text().strip() if name_item else "") or src_col
            det_col = (det_item.text().strip() if det_item else "").upper()
            picked_type = (combo.currentData() if isinstance(combo, QComboBox) else "") or det_col
            dst_type = "AUTO" if str(picked_type).upper() == det_col else str(picked_type)
            if dst_col != src_col or (dst_type and dst_type != "AUTO"):
                has_change = True
            cols.append({"source": src_col, "name": dst_col, "type": dst_type or "AUTO"})

        if has_change:
            self._overrides[self._active_key] = {
                "table_name": custom_tbl or self._active_key,
                "columns": cols,
            }
        else:
            self._overrides.pop(self._active_key, None)

    def _on_accept(self) -> None:
        self._save_current_table_edits()
        accept_with_loading(
            self,
            self.ok_btn,
            text="Applying",
            disable_widgets=[self.cancel_btn, self.reset_btn],
        )

    def get_overrides(self) -> dict[str, Any]:
        return dict(self._overrides)

    def reject(self) -> None:
        _detach_worker(self._worker)
        self._worker = None
        super().reject()


class _SavedConnItemDelegate(QStyledItemDelegate):
    """Two-line row delegate showing connection name, group badge, and muted type/detail."""

    ROW_HEIGHT = 48
    ICON_SIZE = 20
    CHECK_SIZE = 14
    H_PAD = 10
    GAP = 10

    def __init__(self, parent=None, *, checkable: bool = False) -> None:
        super().__init__(parent)
        self._checkable = checkable

    def sizeHint(self, option: QStyleOptionViewItem, index) -> QSize:
        base = super().sizeHint(option, index)
        return QSize(base.width(), self.ROW_HEIGHT)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:
        meta = index.data(Qt.ItemDataRole.UserRole + 1) or {}
        name = str(meta.get("name") or index.data(Qt.ItemDataRole.DisplayRole) or "")
        group = str(meta.get("group") or "")
        subtext = str(meta.get("subtext") or "")
        icon: QIcon | None = index.data(Qt.ItemDataRole.DecorationRole)

        check_state = index.data(Qt.ItemDataRole.CheckStateRole)
        checked = self._checkable and check_state in (Qt.CheckState.Checked, Qt.CheckState.Checked.value)
        selected = checked if self._checkable else bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        rect = option.rect.adjusted(2, 1, -2, -1)
        if selected:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#EFF6FF"))
            painter.drawRoundedRect(rect, 4, 4)
        elif hovered:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#F8FAFC"))
            painter.drawRoundedRect(rect, 4, 4)

        if not selected:
            painter.setPen(QColor("#F1F5F9"))
            painter.drawLine(
                option.rect.left() + self.H_PAD,
                option.rect.bottom(),
                option.rect.right() - self.H_PAD,
                option.rect.bottom(),
            )

        x = rect.left() + self.H_PAD
        if self._checkable:
            cy = rect.top() + rect.height() / 2.0
            size = float(self.CHECK_SIZE)
            box = QRectF(round(x) + 0.5, round(cy - size / 2.0) + 0.5, size - 1.0, size - 1.0)
            if checked:
                fill = QColor("#0369A1") if hovered else QColor("#0284C7")
                painter.setPen(QPen(fill, 1.0))
                painter.setBrush(fill)
                painter.drawRoundedRect(box, 3.0, 3.0)
                pen = QPen(QColor("#FFFFFF"), 1.7)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                painter.setPen(pen)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                bx0, by0, bw, bh = box.left(), box.top(), box.width(), box.height()
                check_path = QPainterPath()
                check_path.moveTo(bx0 + bw * 0.22, by0 + bh * 0.53)
                check_path.lineTo(bx0 + bw * 0.42, by0 + bh * 0.73)
                check_path.lineTo(bx0 + bw * 0.79, by0 + bh * 0.30)
                painter.drawPath(check_path)
            else:
                border = QColor("#0284C7") if hovered else QColor("#9CA3AF")
                painter.setPen(QPen(border, 1.0))
                painter.setBrush(QColor("#FFFFFF"))
                painter.drawRoundedRect(box, 3.0, 3.0)
            x += self.CHECK_SIZE + self.GAP

        if isinstance(icon, QIcon) and not icon.isNull():
            iy = rect.top() + (rect.height() - self.ICON_SIZE) // 2
            icon.paint(painter, QRect(x, iy, self.ICON_SIZE, self.ICON_SIZE))
            x += self.ICON_SIZE + self.GAP

        name_font = QFont(option.font)
        name_font.setWeight(QFont.Weight.Normal)
        meta_font = QFont(name_font)
        if name_font.pointSizeF() > 0:
            meta_font.setPointSizeF(max(7.5, name_font.pointSizeF() - 0.5))

        name_fm = QFontMetrics(name_font)
        meta_fm = QFontMetrics(meta_font)

        top_h = name_fm.height()
        bot_h = meta_fm.height() if subtext else 0
        block_h = top_h + (2 + bot_h if subtext else 0)
        y_top = rect.top() + (rect.height() - block_h) // 2
        right_edge = rect.right() - self.H_PAD

        # Right-aligned muted group tag on line 1
        line1_right = right_edge
        if group:
            max_grp_w = max(60, (right_edge - x) // 2)
            grp_text = meta_fm.elidedText(group, Qt.TextElideMode.ElideRight, max_grp_w)
            grp_w = meta_fm.horizontalAdvance(grp_text)
            grp_rect = QRect(right_edge - grp_w, y_top, grp_w, top_h)
            painter.setFont(meta_font)
            painter.setPen(QColor("#2563EB") if selected else QColor("#64748B"))
            painter.drawText(grp_rect, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, grp_text)
            line1_right = right_edge - grp_w - self.GAP

        # Line 1: primary connection name
        name_avail = max(0, line1_right - x)
        if name_avail > 0:
            elided_name = name_fm.elidedText(name, Qt.TextElideMode.ElideRight, name_avail)
            painter.setFont(name_font)
            painter.setPen(QColor("#1D4ED8") if selected else QColor("#111827"))
            painter.drawText(
                QRect(x, y_top, name_avail, top_h),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                elided_name,
            )

        # Line 2: muted engine + host/path
        if subtext:
            sub_avail = max(0, right_edge - x)
            if sub_avail > 0:
                elided_sub = meta_fm.elidedText(subtext, Qt.TextElideMode.ElideRight, sub_avail)
                painter.setFont(meta_font)
                painter.setPen(QColor("#60A5FA") if selected else QColor("#6B7280"))
                painter.drawText(
                    QRect(x, y_top + top_h + 2, sub_avail, bot_h),
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    elided_sub,
                )

        painter.restore()


class UDSSourceDialog(QDialog):
    """Modal or embedded panel for attaching an existing saved connection or configuring a new data source for UDS."""

    source_submitted = Signal(dict)
    live_meta_changed = Signal(str, str, str)

    ENGINE_CHOICES = [
        ("POSTGRES", "PostgreSQL"),
        ("ORACLE", "Oracle"),
        ("SQLITE", "SQLite"),
        ("CSV", "CSV"),
        ("EXCEL", "Excel (.xlsx)"),
        ("SERVICENOW", "ServiceNow"),
        ("SALESFORCE", "Salesforce"),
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
                background-color: #f1f5f9;
                color: #64748b;
                border: 1px solid transparent;
                border-radius: 6px;
                padding: 4px 12px;
                font-size: 9pt;
            }
            QPushButton#modeTabBtn:hover {
                color: #334155;
                background-color: #e2e8f0;
            }
            QPushButton#modeTabBtn:checked {
                background-color: #ffffff;
                color: #0f172a;
                border: 1px solid #cbd5e1;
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
        self.btn_mode_link.setFixedHeight(30)
        self.btn_mode_link.setCheckable(True)
        self.btn_mode_link.setChecked(True)
        self.btn_mode_link.clicked.connect(lambda: self._switch_source_mode(0))

        self.btn_mode_new = QPushButton("New Connection")
        self.btn_mode_new.setObjectName("modeTabBtn")
        self.btn_mode_new.setFixedHeight(30)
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
        self.saved_search.setPlaceholderText("Search saved connections (name, group, host, engine)...")
        self.saved_search.textChanged.connect(self._filter_saved_list)
        link_layout.addWidget(self.saved_search)

        self.saved_list = QListWidget()
        self.saved_list.setUniformItemSizes(True)
        self.saved_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.saved_list.setMouseTracking(True)
        self.saved_list.setItemDelegate(_SavedConnItemDelegate(self.saved_list))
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
            "ORACLE": OracleEngineForm(show_role=False),
            "SQLITE": SQLiteEngineForm(),
            "CSV": CSVEngineForm(),
            "EXCEL": ExcelEngineForm(),
            "SERVICENOW": ServiceNowEngineForm(),
            "SALESFORCE": SalesforceEngineForm(),
        }
        self.engine_stack = QStackedWidget()
        self.engine_stack.setObjectName("configFormsStack")
        type_map: dict[str, int] = {}
        try:
            for t in db.metadata.retrieval.get_connection_types():
                type_map[str(t.get("code", "")).upper()] = t["id"]
        except Exception:
            pass
        for code, _label in self.ENGINE_CHOICES:
            form = self.engine_forms[code]
            tid = type_map.get("ORACLE_DB" if code == "ORACLE" else code)
            if tid:
                form.set_type_context(tid, None)
            self._compact_embedded_form(form)
            form.layout_changed.connect(self._sync_embedded_stack_height)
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
            self.engine_stack.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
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
        self.sync_mode_combo.addItem("Live", "live")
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
        self.sn_raw_values_chk = QCheckBox("Use raw values")
        self.sn_raw_values_chk.setToolTip("Return ServiceNow raw values instead of display values.")

        self.local_mode_lbl = QLabel("Local File")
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

        alias_note = QLabel("All UDP sources are read-only. Query using: alias.schema.table")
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
                if not form.objectName():
                    form.setObjectName("udsEngineForm")
                form.setStyleSheet(f"QWidget#{form.objectName()} {{ background-color: #ffffff; }}")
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
        self.cancel_btn.setFixedHeight(30)
        self.cancel_btn.clicked.connect(self.reject)
        save_label = (
            ("Apply Source" if self.is_editing else "Add Source")
            if self._embedded
            else ("Save Changes" if self.is_editing else "Add to Workspace")
        )
        self.save_btn = PrimaryButton(save_label)
        self.save_btn.setFixedHeight(30)
        self.save_btn.clicked.connect(self._on_save_clicked)

        footer = QHBoxLayout()
        footer.setContentsMargins(0, 2 if self._embedded else 0, 0, 0)
        self.test_btn = SecondaryButton("Test Connection")
        self.test_btn.setFixedHeight(26 if self._embedded else 30)
        if self._embedded:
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
        elif stype == "SALESFORCE":
            if mode == "cached":
                self.sync_hint_lbl.setText("Caches selected objects locally for fast queries (use Refresh to pull updates).")
            else:
                self.sync_hint_lbl.setText("Fetches fresh records from Salesforce on each query.")
        elif mode == "cached":
            self.sync_hint_lbl.setText("Downloads and caches a local copy for fast queries (use Refresh to pull updates).")
        else:
            self.sync_hint_lbl.setText("Queries run live against the source in real time. No data is cached locally.")

    def _refresh_scope_label(self) -> None:
        stype = self._current_source_type()
        is_flat = stype in ("CSV", "FILE", "FLAT_FILE", "SQLITE", "SERVICENOW", "SALESFORCE")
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
        if stype in ("SERVICENOW", "SALESFORCE"):
            return (stype, str(src.get("instance_url") or src.get("service_url") or src.get("host") or "").strip().lower().rstrip("/"))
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

    @staticmethod
    def _friendly_engine_label(tcode: str) -> str:
        return get_connector_short_label(tcode)

    def _populate_saved_list(self, filter_text: str = "") -> None:
        self.saved_list.clear()
        needle = filter_text.strip().lower()
        for c in self._saved_connections:
            if self._is_already_added(c):
                continue
            name = c.get("name") or "Unnamed"
            tcode = c.get("type_code") or ""
            engine_label = self._friendly_engine_label(tcode)
            group_name = (c.get("group_name") or "").strip()
            detail = c.get("host") or c.get("db_path") or c.get("instance_url") or c.get("database") or ""
            hay = f"{name} {group_name} {tcode} {engine_label} {detail}".lower()
            if needle and needle not in hay:
                continue
            subtext = f"{engine_label} · {detail}" if (engine_label and detail) else (engine_label or detail)
            item = QListWidgetItem(name)
            icon_rel = get_connector_icon_path(tcode)
            if icon_rel:
                icon_path = db.resource_path(icon_rel)
                if os.path.exists(icon_path):
                    item.setIcon(QIcon(icon_path))
            item.setData(Qt.ItemDataRole.UserRole, c)
            item.setData(
                Qt.ItemDataRole.UserRole + 1,
                {"name": name, "group": group_name, "subtext": subtext},
            )
            tip_lines = [f"Name: {name}"]
            if group_name:
                tip_lines.append(f"Group: {group_name}")
            if engine_label:
                tip_lines.append(f"Type: {engine_label}")
            if detail:
                tip_lines.append(f"Location: {detail}")
            item.setToolTip("\n".join(tip_lines))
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
            self.local_mode_lbl.setText("Local File")
        elif is_pg:
            self.local_mode_lbl.setText("Live")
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
        self._table_overrides = dict(opts.get("table_overrides") or {})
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
            selected_type = str(
                self._selected_saved_conn.get("type_code")
                or self._selected_saved_conn.get("source_type")
                or ""
            ).upper()
            selected_role = str(self._selected_saved_conn.get("role") or "Normal").strip()
            if selected_type.startswith("ORACLE") and selected_role.upper() != "NORMAL":
                return (
                    False,
                    f"Unified Data Plane (UDP) does not support Oracle connections using the '{selected_role}' role. "
                    "Please choose an Oracle connection with the 'Normal' role.",
                )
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
        self._test_worker = run_task(
            lambda: db.test_data_source_connection(payload),
            on_success=lambda result: self._on_test_finished(result, None),
            on_error=lambda error: self._on_test_finished(None, error),
            parent=self,
        )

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
            accept_with_loading(
                self,
                self.save_btn,
                text="Saving" if self.is_editing else "Adding",
                disable_widgets=[self.test_btn, self.cancel_btn],
            )

    def validate_and_get_data(self) -> tuple[bool, str, dict[str, Any] | None]:
        """Validates current form inputs and returns ``(ok, error_message, payload)``."""
        ok, msg = self._validate()
        if not ok:
            return False, msg, None
        payload = self.getData()
        new_alias = db.sanitize_sql_alias(payload.get("alias") or payload.get("source_name") or "")
        editing_id = self.conn_data.get("id") if self.is_editing else None
        for existing in self._existing_sources:
            if editing_id and existing.get("id") == editing_id:
                continue
            existing_alias = db.sanitize_sql_alias(
                existing.get("alias") or existing.get("short_name") or existing.get("source_name") or ""
            )
            if new_alias and existing_alias == new_alias:
                return (
                    False,
                    f"A data source with SQL Alias '{new_alias}' already exists in this workspace. Please choose a unique SQL Alias.",
                    None,
                )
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
        self._table_overrides = dict((self.conn_data.get("options") or {}).get("table_overrides") or {})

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
            if cur.layout() is not None:
                cur.layout().activate()
            cur.updateGeometry()
            cur.adjustSize()
            h = max(110, cur.sizeHint().height(), cur.minimumSizeHint().height())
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
        _detach_worker(worker)
        self._test_worker = None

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
        if getattr(self, "_table_overrides", None):
            options["table_overrides"] = dict(self._table_overrides)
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
                "auth_type": linked.get("auth_type"),
                "client_id": linked.get("client_id"),
                "client_secret": linked.get("client_secret"),
                "table_api_path": linked.get("table_api_path"),
                "verify_ssl": linked.get("verify_ssl", True),
                "dsn": linked.get("dsn"),
                "service_name": linked.get("service_name"),
                "oracle_db_type": linked.get("oracle_db_type") or linked.get("database_type"),
                "database_type": linked.get("database_type") or linked.get("oracle_db_type"),
                "connection_mode": linked.get("connection_mode") or linked.get("conn_mode"),
                "conn_mode": linked.get("conn_mode") or linked.get("connection_mode"),
                "use_oracle_client": bool(linked.get("use_oracle_client")) or str(linked.get("driver_mode") or "").lower() == "thick",
                "driver_mode": linked.get("driver_mode"),
                "oracle_client_dir": linked.get("oracle_client_dir"),
                "tns_alias": linked.get("tns_alias"),
                "tns_admin": linked.get("tns_admin") or linked.get("config_dir"),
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
            if unchanged and stype == "ORACLE":
                raw_mode = str(raw.get("connection_mode") or "direct").lower()
                lnk_mode = str(linked.get("connection_mode") or linked.get("conn_mode") or "direct").lower()
                raw_tns_dir = str(raw.get("tns_admin") or "")
                lnk_tns_dir = str(linked.get("tns_admin") or linked.get("config_dir") or "")
                raw_client = bool(raw.get("use_oracle_client"))
                lnk_client = bool(linked.get("use_oracle_client")) or str(linked.get("driver_mode") or "").lower() == "thick"
                raw_db_type = str(raw.get("database_type") or "service_name").lower()
                lnk_db_type = str(linked.get("database_type") or linked.get("oracle_db_type") or "service_name").lower()
                unchanged = (
                    raw_mode == lnk_mode
                    and str(raw.get("tns_alias") or "") == str(linked.get("tns_alias") or "")
                    and raw_tns_dir == lnk_tns_dir
                    and raw_client == lnk_client
                    and str(raw.get("oracle_client_dir") or "") == str(linked.get("oracle_client_dir") or "")
                    and raw_db_type == lnk_db_type
                    and str(raw.get("role") or "Normal") == str(linked.get("role") or "Normal")
                )
            if unchanged and stype == "SERVICENOW":
                unchanged = all(
                    str(raw.get(k) or "") == str(linked.get(k) or "")
                    for k in ("auth_type", "client_id", "client_secret", "table_api_path")
                )
            if unchanged and stype == "SALESFORCE":
                unchanged = all(
                    str(raw.get(k) or "") == str(linked.get(k) or "")
                    for k in ("auth_type", "client_id", "client_secret", "security_token", "domain")
                )
            if unchanged:
                linked_id = linked.get("id")
        merged_cfg: dict[str, Any] = {}
        raw_cfg = raw.get("config_json")
        if isinstance(raw_cfg, str) and raw_cfg.strip():
            try:
                parsed_raw_cfg = json.loads(raw_cfg)
                if isinstance(parsed_raw_cfg, dict):
                    merged_cfg.update(parsed_raw_cfg)
            except Exception:
                pass
        elif isinstance(raw_cfg, dict):
            merged_cfg.update(raw_cfg)
        if self._selected_tables:
            merged_cfg["selected_tables"] = list(self._selected_tables)
        merged_cfg_json = json.dumps(merged_cfg) if merged_cfg else None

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
            "config_json": merged_cfg_json,
            "sync_mode": sync_mode,
            "read_only": True,
            "save_standalone": self.save_standalone_chk.isChecked(),
            "options": options,
            "options_json": json.dumps(options),
        }
