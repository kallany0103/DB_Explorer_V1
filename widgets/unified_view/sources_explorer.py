"""Left-pane Sources Explorer with explicit Add buttons for Option 1."""

from __future__ import annotations

import os
from typing import Any

from PySide6.QtCore import QEvent, QModelIndex, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPen
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from db.connectors import get_connector_icon_path
from ui.icons import get_icon
from ui.metadata_delegate import MetadataItemDelegate
from ui.tooltip import hide_tooltip, show_tooltip

_BUTTON_WIDTH = 74
_BUTTON_HEIGHT = 22
_ICON_SIZE = 13


def _table_key(payload: dict[str, Any]) -> tuple[str, str, str]:
    return (
        payload.get("source_alias", ""),
        payload.get("schema_name", ""),
        payload.get("table_name", ""),
    )


class _AddButtonDelegate(QStyledItemDelegate):
    """Paints an Add / Added button in column 1 without creating per-row widgets."""

    button_clicked = Signal(dict)

    def __init__(self, added_keys_getter, payload_getter, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._added_keys_getter = added_keys_getter
        self._payload_getter = payload_getter
        self._plus_icon = get_icon("mdi.plus", color="#0078d4")
        self._check_icon = get_icon("mdi.check", color="#15803d")

    @staticmethod
    def _button_rect(cell_rect: QRect) -> QRect:
        x = cell_rect.x() + max(2, (cell_rect.width() - _BUTTON_WIDTH) // 2)
        y = cell_rect.y() + max(1, (cell_rect.height() - _BUTTON_HEIGHT) // 2)
        return QRect(x, y, _BUTTON_WIDTH, _BUTTON_HEIGHT)

    def _row_payload(self, index: QModelIndex) -> dict[str, Any] | None:
        payload_id = index.siblingAtColumn(0).data(Qt.ItemDataRole.UserRole)
        if isinstance(payload_id, int):
            return self._payload_getter(payload_id)
        if isinstance(payload_id, dict) and payload_id.get("table_name"):
            return payload_id
        return None

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        hint = super().sizeHint(option, index)
        return QSize(max(hint.width(), _BUTTON_WIDTH + 10), max(hint.height(), _BUTTON_HEIGHT + 4))

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        super().paint(painter, option, index)
        payload = self._row_payload(index)
        if payload is None:
            return

        is_added = _table_key(payload) in self._added_keys_getter()
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver) and not is_added
        btn_rect = self._button_rect(option.rect)

        if is_added:
            bg = QColor("#f0fdf4")
            border = QColor("#bbf7d0")
            fg = QColor("#15803d")
            label = "Added"
            icon = self._check_icon
        elif hovered:
            bg = QColor("#eff6ff")
            border = QColor("#93c5fd")
            fg = QColor("#0078d4")
            label = "Add"
            icon = self._plus_icon
        else:
            bg = QColor("#ffffff")
            border = QColor("#cbd5e1")
            fg = QColor("#0078d4")
            label = "Add"
            icon = self._plus_icon

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setBrush(bg)
        painter.setPen(QPen(border, 1))
        painter.drawRoundedRect(btn_rect.adjusted(0, 0, -1, -1), 4, 4)

        font = option.font
        font.setWeight(font.Weight.Normal)
        font.setPointSizeF(8.0)
        painter.setFont(font)

        fm = painter.fontMetrics()
        gap = 3
        text_w = fm.horizontalAdvance(label)
        content_w = _ICON_SIZE + gap + text_w
        start_x = btn_rect.x() + max(4, (btn_rect.width() - content_w) // 2)
        icon_y = btn_rect.y() + (btn_rect.height() - _ICON_SIZE) // 2
        icon.paint(painter, start_x, icon_y, _ICON_SIZE, _ICON_SIZE)

        painter.setPen(fg)
        text_rect = QRect(start_x + _ICON_SIZE + gap, btn_rect.y(), text_w + 2, btn_rect.height())
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, label)
        painter.restore()

    def editorEvent(self, event, model, option: QStyleOptionViewItem, index: QModelIndex) -> bool:
        if event.type() == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
            payload = self._row_payload(index)
            if payload is not None and _table_key(payload) not in self._added_keys_getter():
                btn_rect = self._button_rect(option.rect)
                pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
                if btn_rect.contains(pos):
                    self.button_clicked.emit(payload)
                    return True
        return super().editorEvent(event, model, option, index)

    def helpEvent(self, event, view, option: QStyleOptionViewItem, index: QModelIndex) -> bool:
        if event.type() == QEvent.Type.ToolTip:
            payload = self._row_payload(index)
            if payload is not None and self._button_rect(option.rect).contains(event.pos()):
                tip = "Already added" if _table_key(payload) in self._added_keys_getter() else "Add table to unified view"
                show_tooltip(event.globalPos(), tip, view)
                return True
            hide_tooltip()
        return super().helpEvent(event, view, option, index)


class SourcesExplorerPanel(QFrame):
    """Tree explorer of UDP data sources with lightweight painted Add buttons and fold toggle."""

    table_activated = Signal(dict)
    collapse_toggled = Signal(bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("uvPaneCard")
        self._sources: list[dict[str, Any]] = []
        self._added_keys: set[tuple[str, str, str]] = set()
        self._payloads: list[dict[str, Any]] = []
        self._is_collapsed = False
        self._all_expanded = True
        self._table_icon = get_icon("mdi.table", color="#4b5563")
        self._view_icon = get_icon("mdi.table-eye", color="#4b5563")
        self._source_icon_cache: dict[str, QIcon] = {}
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
        self._filter_timer = QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(150)
        self._filter_timer.timeout.connect(self._run_debounced_filter)
        self.search_input.textChanged.connect(self._apply_filter)
        self._main_layout.addWidget(self.search_input)

        self.tree = QTreeWidget()
        self.tree.setObjectName("uvSourcesTree")
        self.tree.setColumnCount(2)
        self.tree.setHeaderHidden(True)
        self.tree.setIndentation(16)
        self.tree.setSelectionMode(QTreeWidget.SelectionMode.SingleSelection)
        self.tree.setUniformRowHeights(True)
        self.tree.setMouseTracking(True)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self.tree.setColumnWidth(1, 84)
        self._add_btn_delegate = _AddButtonDelegate(
            lambda: self._added_keys,
            self._get_payload,
            self.tree,
        )
        self._add_btn_delegate.button_clicked.connect(self.table_activated.emit)
        self.tree.setItemDelegateForColumn(0, MetadataItemDelegate(self.tree))
        self.tree.setItemDelegateForColumn(1, self._add_btn_delegate)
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
        """Update painted Add/Added button states to reflect which tables are currently added."""
        self._added_keys = set(added_keys)
        self.tree.viewport().update()

    def _source_icon(self, source_type: str) -> QIcon:
        cached = self._source_icon_cache.get(source_type)
        if cached is not None:
            return cached
        rel_path = get_connector_icon_path(source_type)
        if rel_path and os.path.exists(rel_path):
            icon = QIcon(rel_path)
        else:
            icon = get_icon("mdi.database", color="#4b5563")
        self._source_icon_cache[source_type] = icon
        return icon

    def _get_payload(self, payload_id: int) -> dict[str, Any] | None:
        if 0 <= payload_id < len(self._payloads):
            return self._payloads[payload_id]
        return None

    def _rebuild_tree(self, filter_text: str) -> None:
        self.tree.setUpdatesEnabled(False)
        try:
            self.tree.clear()
            self._payloads.clear()
            if not self._sources:
                empty = QTreeWidgetItem(["No UDP tables found", ""])
                empty.setForeground(0, QColor("#6b7280"))
                self.tree.addTopLevelItem(empty)
                return

            top_items: list[QTreeWidgetItem] = []
            for src in self._sources:
                alias = src.get("alias", "source")
                display_name = src.get("display_name") or alias
                stype = src.get("source_type", "POSTGRES")
                mode = src.get("sync_mode", "Live")
                ds_data = src.get("ds_data") or {}
                src_item = QTreeWidgetItem([f"{display_name} ({mode})", ""])
                src_item.setToolTip(0, f"{display_name} · alias: {alias} · {mode}")
                src_item.setIcon(0, self._source_icon(stype))
                if not src.get("ok", True):
                    src_item.setForeground(0, QColor("#dc2626"))

                matched_source = (
                    not filter_text or filter_text in display_name.lower() or filter_text in alias.lower()
                )
                schemas = src.get("schemas", {})
                multi_schema = len(schemas) > 1
                children: list[QTreeWidgetItem] = []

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

                        payload_id = len(self._payloads)
                        self._payloads.append({
                            "source_alias": alias,
                            "source_type": stype,
                            "sync_mode": mode,
                            "schema_name": sch_name,
                            "table_name": t_name,
                            "columns": obj.get("columns", []),
                            "ds_data": ds_data,
                        })
                        tbl_item = QTreeWidgetItem([display, ""])
                        tbl_item.setToolTip(0, f"{alias}.{sch_name}.{t_name}")
                        tbl_item.setIcon(0, self._view_icon if obj.get("type") == "VIEW" else self._table_icon)
                        tbl_item.setData(0, Qt.ItemDataRole.UserRole, payload_id)
                        children.append(tbl_item)

                if children or matched_source:
                    src_item.addChildren(children)
                    top_items.append(src_item)

            if top_items:
                self.tree.addTopLevelItems(top_items)
                for src_item in top_items:
                    src_item.setExpanded(True)
        finally:
            self.tree.setUpdatesEnabled(True)

    def _apply_filter(self, _text: str) -> None:
        self._filter_timer.start()

    def _run_debounced_filter(self) -> None:
        self._rebuild_tree(self.search_input.text().strip().lower())

    def _on_item_double_clicked(self, item: QTreeWidgetItem, _column: int) -> None:
        payload_id = item.data(0, Qt.ItemDataRole.UserRole)
        payload = self._get_payload(payload_id) if isinstance(payload_id, int) else payload_id
        if isinstance(payload, dict) and payload.get("table_name"):
            self.table_activated.emit(payload)
