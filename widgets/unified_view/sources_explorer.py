"""Left-pane Sources Explorer with explicit Add buttons for Option 1."""

from __future__ import annotations

import os
from typing import Any

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ui.icons import get_icon


_SOURCE_ICON_MAP = {
    "POSTGRES": "assets/postgresql.svg",
    "ORACLE": "assets/oracle.svg",
    "ORACLE_DB": "assets/oracle.svg",
    "ORACLE_FA": "assets/oracle.svg",
    "SQLITE": "assets/sqlite.svg",
    "CSV": "assets/csv.svg",
    "FILE": "assets/csv.svg",
    "FLAT_FILE": "assets/csv.svg",
    "EXCEL": "assets/excel.svg",
    "XLSX": "assets/excel.svg",
    "SERVICENOW": "assets/servicenow.svg",
}


class SourcesExplorerPanel(QFrame):
    """Tree explorer of UDP data sources with explicit + Add buttons and fold toggle."""

    table_activated = Signal(dict)
    collapse_toggled = Signal(bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("uvPaneCard")
        self._sources: list[dict[str, Any]] = []
        self._added_keys: set[tuple[str, str, str]] = set()
        self._row_buttons: dict[tuple[str, str, str], QPushButton] = {}
        self._is_collapsed = False
        self._all_expanded = True
        self._build_ui()

    def _build_ui(self) -> None:
        self._main_layout = QVBoxLayout(self)
        self._main_layout.setContentsMargins(10, 10, 10, 10)
        self._main_layout.setSpacing(8)

        header = QHBoxLayout()
        header.setSpacing(4)
        self.icon_lbl = QLabel()
        self.icon_lbl.setPixmap(get_icon("mdi.database-outline", color="#374151").pixmap(15, 15))
        self.title_lbl = QLabel("Sources")
        self.title_lbl.setObjectName("uvPaneTitle")

        self.expand_all_btn = QPushButton()
        self.expand_all_btn.setFlat(True)
        self.expand_all_btn.setFixedSize(24, 24)
        self.expand_all_btn.setIconSize(QSize(14, 14))
        self.expand_all_btn.setIcon(get_icon("msc.collapse-all", color="#4b5563"))
        self.expand_all_btn.setToolTip("Collapse all sources")
        self.expand_all_btn.clicked.connect(self._toggle_expand_all)

        self.fold_btn = QPushButton()
        self.fold_btn.setFlat(True)
        self.fold_btn.setFixedSize(24, 24)
        self.fold_btn.setIconSize(QSize(14, 14))
        self.fold_btn.setIcon(get_icon("msc.chevron-left", color="#4b5563"))
        self.fold_btn.setToolTip("Collapse Sources panel")
        self.fold_btn.clicked.connect(self.toggle_collapsed)

        header.addWidget(self.icon_lbl)
        header.addWidget(self.title_lbl)
        header.addStretch()
        header.addWidget(self.expand_all_btn)
        header.addWidget(self.fold_btn)
        self._main_layout.addLayout(header)

        self.search_input = QLineEdit()
        self.search_input.setObjectName("uvInput")
        self.search_input.setPlaceholderText("Filter tables...")
        self.search_input.textChanged.connect(self._apply_filter)
        self._main_layout.addWidget(self.search_input)

        self.tree = QTreeWidget()
        self.tree.setObjectName("uvSourcesTree")
        self.tree.setColumnCount(2)
        self.tree.setHeaderHidden(True)
        self.tree.setIndentation(10)
        self.tree.setSelectionMode(QTreeWidget.SelectionMode.SingleSelection)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self.tree.setColumnWidth(1, 76)
        self.tree.itemDoubleClicked.connect(self._on_item_double_clicked)
        self._main_layout.addWidget(self.tree, 1)

    def toggle_collapsed(self) -> None:
        """Fold or unfold the entire Sources sidebar."""
        self.set_collapsed(not self._is_collapsed)

    def set_collapsed(self, collapsed: bool) -> None:
        """Show/hide tree and search controls when collapsed into a slim strip."""
        self._is_collapsed = collapsed
        self.icon_lbl.setVisible(not collapsed)
        self.title_lbl.setVisible(not collapsed)
        self.expand_all_btn.setVisible(not collapsed)
        self.search_input.setVisible(not collapsed)
        self.tree.setVisible(not collapsed)
        if collapsed:
            self._main_layout.setContentsMargins(6, 8, 6, 8)
            self.fold_btn.setIcon(get_icon("msc.chevron-right", color="#4b5563"))
            self.fold_btn.setToolTip("Expand Sources panel")
            self._main_layout.addStretch()
        else:
            # Remove trailing stretch if present
            last_idx = self._main_layout.count() - 1
            if last_idx >= 0 and self._main_layout.itemAt(last_idx).spacerItem() is not None:
                self._main_layout.takeAt(last_idx)
            self._main_layout.setContentsMargins(10, 10, 10, 10)
            self.fold_btn.setIcon(get_icon("msc.chevron-left", color="#4b5563"))
            self.fold_btn.setToolTip("Collapse Sources panel")
        self.collapse_toggled.emit(collapsed)

    def _toggle_expand_all(self) -> None:
        self._all_expanded = not self._all_expanded
        if self._all_expanded:
            self.tree.expandAll()
            self.expand_all_btn.setIcon(get_icon("msc.collapse-all", color="#4b5563"))
            self.expand_all_btn.setToolTip("Collapse all sources")
        else:
            self.tree.collapseAll()
            self.expand_all_btn.setIcon(get_icon("msc.expand-all", color="#4b5563"))
            self.expand_all_btn.setToolTip("Expand all sources")

    def set_sources(self, sources: list[dict[str, Any]]) -> None:
        """Populate the tree immediately from loaded UDP source metadata."""
        self._sources = list(sources or [])
        self._rebuild_tree(self.search_input.text().strip().lower())

    def set_added_tables(self, added_keys: set[tuple[str, str, str]]) -> None:
        """Update button states to reflect which tables are currently added."""
        self._added_keys = set(added_keys)
        for key, btn in list(self._row_buttons.items()):
            self._style_row_button(btn, key in self._added_keys)

    def _style_row_button(self, btn: QPushButton, is_added: bool) -> None:
        btn.setObjectName("uvSourceRowBtn")
        if is_added:
            btn.setText("Added")
            btn.setEnabled(False)
            btn.setIcon(get_icon("mdi.check", color="#15803d"))
            btn.setStyleSheet(
                "QPushButton#uvSourceRowBtn { background: #f0fdf4; color: #15803d; border: 1px solid #bbf7d0;"
                " border-radius: 4px; padding: 1px 6px; margin: 1px 2px; font-size: 8pt; font-weight: 400; }"
            )
            btn.setToolTip("Already added")
        else:
            btn.setText("Add")
            btn.setEnabled(True)
            btn.setIcon(get_icon("mdi.plus", color="#0078d4"))
            btn.setStyleSheet(
                "QPushButton#uvSourceRowBtn { background: #ffffff; color: #0078d4; border: 1px solid #cbd5e1;"
                " border-radius: 4px; padding: 1px 6px; margin: 1px 2px; font-size: 8pt; font-weight: 400; }"
                "QPushButton#uvSourceRowBtn:hover { background: #eff6ff; border-color: #93c5fd; }"
            )
            btn.setToolTip("Add table to unified view")

    def _source_icon(self, source_type: str) -> QIcon:
        rel_path = _SOURCE_ICON_MAP.get((source_type or "").upper())
        if rel_path and os.path.exists(rel_path):
            return QIcon(rel_path)
        return get_icon("mdi.database", color="#4b5563")

    def _rebuild_tree(self, filter_text: str) -> None:
        self.tree.clear()
        self._row_buttons.clear()
        if not self._sources:
            empty = QTreeWidgetItem(["No UDP tables found", ""])
            empty.setForeground(0, QColor("#6b7280"))
            self.tree.addTopLevelItem(empty)
            return

        for src in self._sources:
            alias = src.get("alias", "source")
            display_name = src.get("display_name") or alias
            stype = src.get("source_type", "POSTGRES")
            mode = src.get("sync_mode", "Live")
            src_item = QTreeWidgetItem([f"{display_name} ({mode})", ""])
            src_item.setToolTip(0, f"{display_name} · alias: {alias} · {mode}")
            src_item.setIcon(0, self._source_icon(stype))
            if not src.get("ok", True):
                src_item.setForeground(0, QColor("#dc2626"))

            matched_source = not filter_text or filter_text in display_name.lower() or filter_text in alias.lower()
            schemas = src.get("schemas", {})
            multi_schema = len(schemas) > 1
            child_payloads: list[tuple[QTreeWidgetItem, dict[str, Any], tuple[str, str, str]]] = []

            for sch_name, objects in schemas.items():
                for obj in objects:
                    t_name = obj.get("name", "")
                    if not t_name:
                        continue
                    display = (
                        f"{sch_name}.{t_name}"
                        if (multi_schema or (sch_name and sch_name not in ("main", "public")))
                        else t_name
                    )
                    if filter_text and not matched_source and filter_text not in display.lower():
                        continue

                    payload = {
                        "source_alias": alias,
                        "source_type": stype,
                        "sync_mode": mode,
                        "schema_name": sch_name,
                        "table_name": t_name,
                        "columns": obj.get("columns", []),
                        "ds_data": src.get("ds_data") or {},
                    }
                    tbl_item = QTreeWidgetItem([display, ""])
                    tbl_item.setToolTip(0, f"{alias}.{sch_name}.{t_name}")
                    icon_name = "mdi.table-eye" if obj.get("type") == "VIEW" else "mdi.table"
                    tbl_item.setIcon(0, get_icon(icon_name, color="#4b5563"))
                    tbl_item.setData(0, Qt.ItemDataRole.UserRole, payload)
                    src_item.addChild(tbl_item)
                    child_payloads.append((tbl_item, payload, (alias, sch_name, t_name)))

            if src_item.childCount() > 0 or matched_source:
                self.tree.addTopLevelItem(src_item)
                src_item.setExpanded(True)
                for tbl_item, payload, key in child_payloads:
                    btn = QPushButton()
                    btn.setFixedSize(62, 21)
                    btn.setCursor(Qt.CursorShape.PointingHandCursor)
                    self._style_row_button(btn, key in self._added_keys)
                    btn.clicked.connect(lambda _c=False, p=payload: self.table_activated.emit(p))
                    self.tree.setItemWidget(tbl_item, 1, btn)
                    self._row_buttons[key] = btn

    def _apply_filter(self, text: str) -> None:
        self._rebuild_tree(text.strip().lower())

    def _on_item_double_clicked(self, item: QTreeWidgetItem, _column: int) -> None:
        payload = item.data(0, Qt.ItemDataRole.UserRole)
        if isinstance(payload, dict) and payload.get("table_name"):
            self.table_activated.emit(payload)
