"""Option 1 Guided 3-Step Collapsible Pipeline cards for Unified View creation."""

from __future__ import annotations

import os
import uuid
from typing import Any

from PySide6.QtCore import QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLayout,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QStyle,
    QStyleOptionViewItem,
    QStyledItemDelegate,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
import qtawesome as qta

from db.engines.unified_view_builder import (
    VALID_JOIN_TYPES,
    ComputedColumn,
    JoinEdge,
    SourceTableNode,
)
from ui.icons import get_icon


class _ClickableTitleLabel(QLabel):
    """QLabel that emits clicked without Qt QPushButton mnemonic '&' mangling."""

    clicked = Signal()

    def mousePressEvent(self, event: Any) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


class _CollapsibleCard(QFrame):
    """Base card with clickable chevron header, live summary label, and collapsible body."""

    collapse_toggled = Signal(bool)

    def __init__(self, title_text: str, collapsed: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("uvPaneCard")
        self._is_collapsed = False

        self._root_layout = QVBoxLayout(self)
        self._root_layout.setContentsMargins(12, 10, 12, 10)
        self._root_layout.setSpacing(8)

        header = QHBoxLayout()
        header.setSpacing(6)

        self.fold_btn = QPushButton()
        self.fold_btn.setFlat(True)
        self.fold_btn.setFixedSize(22, 22)
        self.fold_btn.setIconSize(QSize(13, 13))
        self.fold_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.fold_btn.setIcon(self._chevron_icon(expanded=True))
        self.fold_btn.clicked.connect(self.toggle_collapsed)

        self.title_lbl = _ClickableTitleLabel(title_text)
        self.title_lbl.setObjectName("uvPaneTitle")
        self.title_lbl.setCursor(Qt.CursorShape.PointingHandCursor)
        self.title_lbl.clicked.connect(self.toggle_collapsed)

        self.summary_lbl = QLabel("")
        self.summary_lbl.setObjectName("uvFieldLabel")

        self.header_actions = QHBoxLayout()
        self.header_actions.setSpacing(6)

        header.addWidget(self.fold_btn)
        header.addWidget(self.title_lbl)
        header.addWidget(self.summary_lbl)
        header.addStretch()
        header.addLayout(self.header_actions)
        self._root_layout.addLayout(header)

        self.body_widget = QWidget()
        self.body_layout = QVBoxLayout(self.body_widget)
        self.body_layout.setContentsMargins(0, 0, 0, 0)
        self.body_layout.setSpacing(8)
        self._root_layout.addWidget(self.body_widget, 1)

        if collapsed:
            self.set_collapsed(True)

    @property
    def is_collapsed(self) -> bool:
        return self._is_collapsed

    @staticmethod
    def _chevron_icon(expanded: bool) -> QIcon:
        path = "assets/chevron-down.svg" if expanded else "assets/chevron-right.svg"
        if os.path.exists(path):
            return QIcon(path)
        return get_icon("msc.chevron-down" if expanded else "msc.chevron-right", color="#4b5563")

    def toggle_collapsed(self) -> None:
        """Toggle expanded/collapsed state."""
        self.set_collapsed(not self._is_collapsed)

    def set_collapsed(self, collapsed: bool) -> None:
        """Fold or expand the card body without clipping header controls."""
        if self._is_collapsed == collapsed:
            return
        self._is_collapsed = collapsed
        if collapsed:
            self.body_widget.setVisible(False)
            self._root_layout.setContentsMargins(12, 8, 12, 8)
            self.fold_btn.setIcon(self._chevron_icon(expanded=False))
            self.fold_btn.setToolTip("Expand section")
            self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
            self.setMinimumHeight(0)
            self.setMaximumHeight(16777215)
        else:
            self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
            self.setMinimumHeight(0)
            self.setMaximumHeight(16777215)
            self._root_layout.setContentsMargins(12, 10, 12, 10)
            self.body_widget.setVisible(True)
            self.fold_btn.setIcon(self._chevron_icon(expanded=True))
            self.fold_btn.setToolTip("Collapse section")
        self.collapse_toggled.emit(collapsed)


class _FlowLayout(QLayout):
    """Minimal wrapping flow layout so table chips wrap instead of widening the splitter."""

    def __init__(self, parent: QWidget | None = None, spacing: int = 6) -> None:
        super().__init__(parent)
        self._items: list[Any] = []
        self._spacing = spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item: Any) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> Any:
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int) -> Any:
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._do_layout(QRect(0, 0, max(width, 1), 0), test_only=True)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize(0, 0)
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        return size

    def _do_layout(self, rect: QRect, test_only: bool) -> int:
        x = rect.x()
        y = rect.y()
        line_height = 0
        for item in self._items:
            hint = item.sizeHint()
            next_x = x + hint.width() + self._spacing
            if next_x - self._spacing > rect.right() and line_height > 0:
                x = rect.x()
                y = y + line_height + self._spacing
                next_x = x + hint.width() + self._spacing
                line_height = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x = next_x
            line_height = max(line_height, hint.height())
        return y + line_height - rect.y()


class TablesAndJoinsCard(_CollapsibleCard):
    """Step 1 card: selected source table chips and inline join condition rows."""

    changed = Signal()
    table_removed = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        self.nodes: list[SourceTableNode] = []
        self.joins: list[JoinEdge] = []
        self._full_height = False
        super().__init__("1. Tables & Joins", collapsed=False, parent=parent)
        self._build_card_body()

    def _build_card_body(self) -> None:
        self.add_join_btn = QPushButton("Add Join")
        self.add_join_btn.setObjectName("uvLinkBtn")
        self.add_join_btn.setIcon(get_icon("mdi.plus", color="#0078d4"))
        self.add_join_btn.clicked.connect(self._on_add_join_clicked)
        self.header_actions.addWidget(self.add_join_btn)

        self.chips_container = QWidget()
        self.chips_layout = _FlowLayout(self.chips_container, spacing=6)
        self.body_layout.addWidget(self.chips_container)

        self.joins_scroll = QScrollArea()
        self.joins_scroll.setObjectName("uvJoinsScroll")
        self.joins_scroll.setWidgetResizable(True)
        self.joins_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.joins_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.joins_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.joins_scroll.setVisible(False)
        self.joins_container = QWidget()
        self.joins_container.setObjectName("uvJoinsContainer")
        self.joins_layout = QVBoxLayout(self.joins_container)
        self.joins_layout.setContentsMargins(0, 0, 4, 0)
        self.joins_layout.setSpacing(6)
        self.joins_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.joins_scroll.setWidget(self.joins_container)
        self.body_layout.addWidget(self.joins_scroll, 1)

        self._refresh_ui()

    def set_full_height(self, full: bool) -> None:
        """Allow the joins list to expand when Steps 2 & 3 are collapsed."""
        self._full_height = full
        self._sync_joins_height()

    def _sync_joins_height(self) -> None:
        if not self.joins:
            return
        if self._full_height:
            self.joins_scroll.setMinimumHeight(0)
            self.joins_scroll.setMaximumHeight(16777215)
        else:
            total_h = len(self.joins) * 34 + max(0, len(self.joins) - 1) * 6
            self.joins_scroll.setMinimumHeight(min(total_h, 38))
            self.joins_scroll.setMaximumHeight(min(total_h, 120))

    def set_data(self, nodes: list[SourceTableNode], joins: list[JoinEdge]) -> None:
        """Replace state and rebuild chips and join rows."""
        self.nodes = nodes
        self.joins = joins
        self._refresh_ui()

    def _clear_layout(self, layout: Any) -> None:
        while layout.count():
            item = layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

    def _update_summary(self) -> None:
        if not self.nodes:
            self.summary_lbl.setText("No tables")
            return
        t_lbl = "1 table" if len(self.nodes) == 1 else f"{len(self.nodes)} tables"
        if self.joins:
            j_lbl = "1 join" if len(self.joins) == 1 else f"{len(self.joins)} joins"
            self.summary_lbl.setText(f"{t_lbl} · {j_lbl}")
        else:
            self.summary_lbl.setText(t_lbl)

    def _refresh_ui(self) -> None:
        self._clear_layout(self.chips_layout)
        self._clear_layout(self.joins_layout)
        self._update_summary()

        can_join = len(self.nodes) >= 2
        self.add_join_btn.setEnabled(can_join)
        self.add_join_btn.setToolTip(
            "Add another join condition" if can_join else "Add at least 2 tables to create a join"
        )

        if not self.nodes:
            hint = QLabel("Click Add on any table on the left to begin.")
            hint.setObjectName("uvFieldLabel")
            self.chips_layout.addWidget(hint)
            self.joins_scroll.setVisible(False)
            return

        for idx, node in enumerate(self.nodes):
            is_even = idx % 2 == 0
            fg = "#1d4ed8" if is_even else "#c2410c"
            chip = QFrame()
            chip.setObjectName("uvChipEven" if is_even else "uvChipOdd")
            c_lay = QHBoxLayout(chip)
            c_lay.setContentsMargins(8, 3, 6, 3)
            c_lay.setSpacing(6)
            lbl = QLabel(f"{node.source_alias}: {node.table_name} ({node.table_alias})")
            lbl.setObjectName("uvChipLabelEven" if is_even else "uvChipLabelOdd")
            if getattr(node, "_loading_cols", False):
                lbl.setText(f"{node.source_alias}: {node.table_name} ({node.table_alias}) · loading...")
            rm_btn = QPushButton()
            rm_btn.setObjectName("uvChipCloseBtn")
            rm_btn.setIcon(get_icon("mdi.close", color=fg))
            rm_btn.setFixedSize(16, 16)
            rm_btn.setFlat(True)
            rm_btn.setToolTip(f"Remove {node.table_name}")
            rm_btn.clicked.connect(lambda _c=False, nid=node.node_id: self._remove_node(nid))
            c_lay.addWidget(lbl)
            c_lay.addWidget(rm_btn)
            self.chips_layout.addWidget(chip)

        show_joins = can_join and bool(self.joins)
        self.joins_scroll.setVisible(show_joins)
        if show_joins:
            for edge in self.joins:
                self.joins_layout.addWidget(self._build_join_row(edge))
            self._sync_joins_height()

    def _build_join_row(self, edge: JoinEdge) -> QWidget:
        row_w = QWidget()
        row_w.setObjectName("uvJoinRow")
        row_w.setFixedHeight(34)
        lay = QHBoxLayout(row_w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)

        col_choices: list[tuple[str, str, str]] = []
        for n in self.nodes:
            for col in n.columns:
                c_name = col.get("name", "")
                if c_name:
                    col_choices.append((f"{n.table_alias}.{c_name}", n.node_id, c_name))

        left_combo = QComboBox()
        left_combo.setObjectName("uvCombo")
        left_combo.setMinimumWidth(0)
        left_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        right_combo = QComboBox()
        right_combo.setObjectName("uvCombo")
        right_combo.setMinimumWidth(0)
        right_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        for label, nid, cname in col_choices:
            left_combo.addItem(label, (nid, cname))
            right_combo.addItem(label, (nid, cname))

        self._select_combo_col(left_combo, edge.left_node_id, edge.left_column)
        self._select_combo_col(right_combo, edge.right_node_id, edge.right_column)

        type_combo = QComboBox()
        type_combo.setObjectName("uvCombo")
        type_combo.addItems(list(VALID_JOIN_TYPES))
        type_combo.setCurrentText(edge.join_type)
        type_combo.setFixedWidth(120)

        def _sync_edge() -> None:
            l_data = left_combo.currentData()
            r_data = right_combo.currentData()
            if isinstance(l_data, tuple):
                edge.left_node_id, edge.left_column = l_data
            if isinstance(r_data, tuple):
                edge.right_node_id, edge.right_column = r_data
            edge.join_type = type_combo.currentText()
            self.changed.emit()

        left_combo.currentIndexChanged.connect(_sync_edge)
        type_combo.currentIndexChanged.connect(_sync_edge)
        right_combo.currentIndexChanged.connect(_sync_edge)

        rm_btn = QPushButton()
        rm_btn.setIcon(get_icon("mdi.close", color="#6b7280"))
        rm_btn.setFixedSize(24, 24)
        rm_btn.setFlat(True)
        rm_btn.setToolTip("Remove join")
        rm_btn.clicked.connect(lambda _c=False, eid=edge.edge_id: self._remove_join(eid))

        lay.addWidget(left_combo, 1)
        lay.addWidget(type_combo)
        lay.addWidget(right_combo, 1)
        lay.addWidget(rm_btn)
        return row_w

    @staticmethod
    def _select_combo_col(combo: QComboBox, node_id: str, col_name: str) -> None:
        for i in range(combo.count()):
            if combo.itemData(i) == (node_id, col_name):
                combo.setCurrentIndex(i)
                return

    def _on_add_join_clicked(self) -> None:
        if len(self.nodes) < 2:
            return
        if self.is_collapsed:
            self.set_collapsed(False)
        n1, n2 = self.nodes[0], self.nodes[1]
        c1 = n1.columns[0]["name"] if n1.columns else ""
        c2 = n2.columns[0]["name"] if n2.columns else ""
        self.joins.append(JoinEdge(
            edge_id=str(uuid.uuid4())[:8],
            left_node_id=n1.node_id,
            left_column=c1,
            right_node_id=n2.node_id,
            right_column=c2,
            join_type="INNER JOIN",
        ))
        self._refresh_ui()
        self.changed.emit()

    def _remove_join(self, edge_id: str) -> None:
        self.joins[:] = [j for j in self.joins if j.edge_id != edge_id]
        self._refresh_ui()
        self.changed.emit()

    def _remove_node(self, node_id: str) -> None:
        self.table_removed.emit(node_id)


class _CellPlaceholderDelegate(QStyledItemDelegate):
    """Paints muted placeholders and cleanly bounds in-cell editors."""

    def __init__(self, placeholders: dict[int, str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._placeholders = placeholders

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: Any) -> None:
        is_editing = bool(
            option.widget is not None
            and option.widget.state() == QAbstractItemView.State.EditingState
            and option.widget.currentIndex() == index
        )
        if is_editing:
            return

        paint_opt = QStyleOptionViewItem(option)
        paint_opt.state &= ~QStyle.StateFlag.State_Selected
        paint_opt.state &= ~QStyle.StateFlag.State_HasFocus
        super().paint(painter, paint_opt, index)

        text = index.data(Qt.ItemDataRole.DisplayRole)
        placeholder = self._placeholders.get(index.column())
        if placeholder and not (text or "").strip():
            painter.save()
            painter.setPen(QColor("#9ca3af"))
            rect = option.rect.adjusted(6, 0, -6, 0)
            painter.drawText(rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, placeholder)
            painter.restore()

    def createEditor(self, parent: QWidget, option: QStyleOptionViewItem, index: Any) -> QWidget:
        editor = super().createEditor(parent, option, index)
        if isinstance(editor, QLineEdit):
            editor.setFrame(False)
            editor.setAutoFillBackground(True)
            editor.setStyleSheet(
                "QLineEdit { background-color: #ffffff; color: #0f172a; border: 1.5px solid #0284c7;"
                " border-radius: 3px; padding: 0px 6px; margin: 0px; min-height: 0px; font-size: 9pt; }"
            )
            placeholder = self._placeholders.get(index.column(), "")
            if placeholder:
                editor.setPlaceholderText(placeholder)
        return editor

    def updateEditorGeometry(self, editor: QWidget, option: QStyleOptionViewItem, _index: Any) -> None:
        editor.setGeometry(option.rect.adjusted(1, 1, -1, -1))


class ColumnsAndFiltersCard(_CollapsibleCard):
    """Step 2 card: unified output column checklist, rename, filter, and computed columns."""

    changed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        self.nodes: list[SourceTableNode] = []
        self.column_aliases: dict[str, str] = {}
        self.column_filters: dict[str, str] = {}
        self.computed_columns: list[ComputedColumn] = []
        self._populating = False
        super().__init__("2. Output Columns & Filters", collapsed=False, parent=parent)
        self._build_card_body()

    def _build_card_body(self) -> None:
        self.table = QTableWidget(0, 6)
        self.table.setObjectName("uvTable")
        self.table.setHorizontalHeaderLabels(["", "Column", "Source", "Type", "Rename As", "Filter"])
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(30)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(
            QAbstractItemView.EditTrigger.CurrentChanged
            | QAbstractItemView.EditTrigger.SelectedClicked
            | QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
        )
        self.table.setItemDelegate(_CellPlaceholderDelegate({4: "optional alias", 5: "e.g. > 100"}, self.table))
        self.table.setMinimumHeight(90)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(0, 32)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self.table.itemChanged.connect(self._on_item_changed)
        self.body_layout.addWidget(self.table, 1)

        self.comp_scroll = QScrollArea()
        self.comp_scroll.setObjectName("uvCompScroll")
        self.comp_scroll.setWidgetResizable(True)
        self.comp_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.comp_scroll.setMaximumHeight(92)
        self.comp_scroll.setVisible(False)
        self.comp_container = QWidget()
        self.comp_container.setObjectName("uvCompContainer")
        self.comp_layout = QVBoxLayout(self.comp_container)
        self.comp_layout.setContentsMargins(0, 0, 4, 0)
        self.comp_layout.setSpacing(4)
        self.comp_scroll.setWidget(self.comp_container)
        self.body_layout.addWidget(self.comp_scroll)

        footer = QHBoxLayout()
        self.add_comp_btn = QPushButton("Add Computed Column")
        self.add_comp_btn.setObjectName("uvLinkBtn")
        self.add_comp_btn.setIcon(get_icon("mdi.plus", color="#0078d4"))
        self.add_comp_btn.clicked.connect(self._on_add_computed)
        footer.addWidget(self.add_comp_btn)
        footer.addStretch()
        self.body_layout.addLayout(footer)
        self._update_summary()

    def set_data(
        self,
        nodes: list[SourceTableNode],
        column_aliases: dict[str, str],
        column_filters: dict[str, str],
        computed_columns: list[ComputedColumn],
    ) -> None:
        """Rebuild the column grid from current nodes and mappings."""
        self.nodes = nodes
        self.column_aliases = column_aliases
        self.column_filters = column_filters
        self.computed_columns = computed_columns
        self._rebuild_rows()

    def _update_summary(self) -> None:
        selected_count = sum(len(n.selected_columns) for n in self.nodes)
        parts = [f"{selected_count} selected"]
        if self.column_filters:
            f_cnt = len(self.column_filters)
            parts.append(f"{f_cnt} filter" if f_cnt == 1 else f"{f_cnt} filters")
        if self.computed_columns:
            parts.append(f"{len(self.computed_columns)} computed")
        self.summary_lbl.setText(" · ".join(parts))

    def _rebuild_rows(self) -> None:
        rows_spec: list[tuple[SourceTableNode, dict[str, str]]] = []
        for node in self.nodes:
            for col in node.columns:
                if col.get("name"):
                    rows_spec.append((node, col))

        self._populating = True
        try:
            self.table.setRowCount(len(rows_spec))
            self._update_summary()
            self.add_comp_btn.setEnabled(bool(self.nodes))
            self.add_comp_btn.setToolTip(
                "Add a calculated SQL expression column"
                if self.nodes
                else "Add a table first to create a computed column"
            )

            ro_flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
            ed_flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEditable

            for r_idx, (node, col) in enumerate(rows_spec):
                c_name = col["name"]
                c_type = col.get("type", "ANY")
                key = f"{node.table_alias}.{c_name}"

                chk_item = QTableWidgetItem()
                chk_item.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
                chk_item.setCheckState(
                    Qt.CheckState.Checked if c_name in node.selected_columns else Qt.CheckState.Unchecked
                )
                chk_item.setData(Qt.ItemDataRole.UserRole, (node, c_name))
                self.table.setItem(r_idx, 0, chk_item)

                name_item = QTableWidgetItem(c_name)
                name_item.setFlags(ro_flags)
                src_item = QTableWidgetItem(f"{node.source_alias} ({node.table_alias})")
                src_item.setFlags(ro_flags)
                type_item = QTableWidgetItem(c_type)
                type_item.setFlags(ro_flags)
                self.table.setItem(r_idx, 1, name_item)
                self.table.setItem(r_idx, 2, src_item)
                self.table.setItem(r_idx, 3, type_item)

                alias_item = QTableWidgetItem(self.column_aliases.get(key, ""))
                alias_item.setFlags(ed_flags)
                alias_item.setData(Qt.ItemDataRole.UserRole, key)
                self.table.setItem(r_idx, 4, alias_item)

                filter_item = QTableWidgetItem(self.column_filters.get(key, ""))
                filter_item.setFlags(ed_flags)
                filter_item.setData(Qt.ItemDataRole.UserRole, key)
                self.table.setItem(r_idx, 5, filter_item)
                self.table.setRowHeight(r_idx, 30)
        finally:
            self._populating = False

        self._rebuild_computed_rows()

    def _rebuild_computed_rows(self) -> None:
        while self.comp_layout.count():
            item = self.comp_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        self.comp_scroll.setVisible(bool(self.computed_columns))
        for comp in self.computed_columns:
            row_w = QWidget()
            row_w.setObjectName("uvCompRow")
            lay = QHBoxLayout(row_w)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(6)

            alias_in = QLineEdit(comp.alias)
            alias_in.setObjectName("uvInput")
            alias_in.setPlaceholderText("alias (e.g. net_total)")
            alias_in.setMaximumWidth(170)
            eq_lbl = QLabel("=")
            eq_lbl.setObjectName("uvFieldLabel")
            expr_in = QLineEdit(comp.expression)
            expr_in.setObjectName("uvInput")
            expr_in.setPlaceholderText("SQL expression (e.g. o.total_amount * 1.1)")

            def _sync_comp(_t: str = "", c: ComputedColumn = comp, a: QLineEdit = alias_in, e: QLineEdit = expr_in) -> None:
                c.alias = a.text().strip()
                c.expression = e.text().strip()
                self.changed.emit()

            alias_in.textChanged.connect(_sync_comp)
            expr_in.textChanged.connect(_sync_comp)

            rm_btn = QPushButton()
            rm_btn.setIcon(get_icon("mdi.close", color="#6b7280"))
            rm_btn.setFixedSize(24, 24)
            rm_btn.setFlat(True)
            rm_btn.clicked.connect(lambda _c=False, cid=comp.col_id: self._remove_computed(cid))

            lay.addWidget(alias_in)
            lay.addWidget(eq_lbl)
            lay.addWidget(expr_in, 1)
            lay.addWidget(rm_btn)
            self.comp_layout.addWidget(row_w)
        self._update_summary()

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if self._populating:
            return
        col = item.column()
        if col == 0:
            payload = item.data(Qt.ItemDataRole.UserRole)
            if isinstance(payload, tuple) and len(payload) == 2:
                node, col_name = payload
                checked = item.checkState() == Qt.CheckState.Checked
                self._on_check_toggled(node, col_name, checked)
        elif col == 4:
            key = item.data(Qt.ItemDataRole.UserRole)
            if isinstance(key, str):
                self._on_alias_changed(key, item.text())
        elif col == 5:
            key = item.data(Qt.ItemDataRole.UserRole)
            if isinstance(key, str):
                self._on_filter_changed(key, item.text())

    def _on_check_toggled(self, node: SourceTableNode, col_name: str, checked: bool) -> None:
        if checked and col_name not in node.selected_columns:
            node.selected_columns.append(col_name)
        elif not checked and col_name in node.selected_columns:
            node.selected_columns.remove(col_name)
        self._update_summary()
        self.changed.emit()

    def _on_alias_changed(self, key: str, text: str) -> None:
        if text.strip():
            self.column_aliases[key] = text.strip()
        else:
            self.column_aliases.pop(key, None)
        self.changed.emit()

    def _on_filter_changed(self, key: str, text: str) -> None:
        if text.strip():
            self.column_filters[key] = text.strip()
        else:
            self.column_filters.pop(key, None)
        self._update_summary()
        self.changed.emit()

    def _on_add_computed(self) -> None:
        self.computed_columns.append(ComputedColumn(
            col_id=str(uuid.uuid4())[:8],
            alias="",
            expression="",
        ))
        self._rebuild_computed_rows()

    def _remove_computed(self, col_id: str) -> None:
        self.computed_columns[:] = [c for c in self.computed_columns if c.col_id != col_id]
        self._rebuild_computed_rows()
        self.changed.emit()


class PreviewAndSqlCard(_CollapsibleCard):
    """Step 3 card: collapsible full-width Data Preview / SQL switcher with Run Preview."""

    preview_requested = Signal()
    sql_manually_edited = Signal(str)
    reset_sql_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        self._programmatic = False
        super().__init__("3. Live Preview & SQL", collapsed=False, parent=parent)
        self._build_card_body()
        self.set_collapsed(True)

    def _build_card_body(self) -> None:
        self.summary_lbl.setText("")

        toggle_frame = QFrame()
        toggle_frame.setObjectName("uvModeToggle")
        t_lay = QHBoxLayout(toggle_frame)
        t_lay.setContentsMargins(2, 2, 2, 2)
        t_lay.setSpacing(2)
        self.preview_mode_btn = QPushButton("Data Preview")
        self.preview_mode_btn.setObjectName("uvModeBtn")
        self.preview_mode_btn.setCheckable(True)
        self.preview_mode_btn.setChecked(True)
        self.sql_mode_btn = QPushButton("SQL")
        self.sql_mode_btn.setObjectName("uvModeBtn")
        self.sql_mode_btn.setCheckable(True)
        self._grp = QButtonGroup(self)
        self._grp.setExclusive(True)
        self._grp.addButton(self.preview_mode_btn)
        self._grp.addButton(self.sql_mode_btn)
        t_lay.addWidget(self.preview_mode_btn)
        t_lay.addWidget(self.sql_mode_btn)
        self.header_actions.addWidget(toggle_frame)

        self.run_preview_btn = QPushButton("Run Preview")
        self.run_preview_btn.setObjectName("uvPreviewBtn")
        self.run_preview_btn.setIconSize(QSize(14, 14))
        self.run_preview_btn.setIcon(get_icon("mdi.play", color="#ffffff"))
        self.run_preview_btn.ensurePolished()
        fm = self.run_preview_btn.fontMetrics()
        text_w = max(fm.horizontalAdvance("Run Preview"), fm.horizontalAdvance("Running..."))
        # Account for icon (14px) + gap + QSS horizontal padding (14px * 2) + border
        self.run_preview_btn.setFixedWidth(text_w + 56)
        self.run_preview_btn.clicked.connect(self._on_run_preview_clicked)
        self.header_actions.addWidget(self.run_preview_btn)

        self.stack = QStackedWidget()
        self.preview_mode_btn.clicked.connect(self._on_mode_btn_clicked)
        self.sql_mode_btn.clicked.connect(self._on_mode_btn_clicked)
        self.preview_mode_btn.toggled.connect(lambda checked: self.stack.setCurrentIndex(0 if checked else 1))

        # Page 0: Data Preview
        p_page = QWidget()
        p_lay = QVBoxLayout(p_page)
        p_lay.setContentsMargins(0, 0, 0, 0)
        p_lay.setSpacing(4)
        self.preview_status = QLabel("Add tables above and click Run Preview to inspect up to 50 rows.")
        self.preview_status.setObjectName("uvFieldLabel")
        self.preview_table = QTableWidget()
        self.preview_table.setObjectName("uvTable")
        self.preview_table.setAlternatingRowColors(True)
        self.preview_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.preview_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.preview_table.horizontalHeader().setStretchLastSection(True)
        p_lay.addWidget(self.preview_status)
        p_lay.addWidget(self.preview_table, 1)
        self.stack.addWidget(p_page)

        # Page 1: SQL
        s_page = QWidget()
        s_lay = QVBoxLayout(s_page)
        s_lay.setContentsMargins(0, 0, 0, 0)
        s_lay.setSpacing(4)
        self.sql_editor = QPlainTextEdit()
        self.sql_editor.setObjectName("uvSqlEditor")
        self.sql_editor.setPlaceholderText("Add tables on the left or write a custom SQL SELECT query...")
        self.sql_editor.textChanged.connect(self._on_sql_changed)
        s_lay.addWidget(self.sql_editor, 1)

        reset_row = QHBoxLayout()
        self.reset_sql_btn = QPushButton("Sync SQL from Step 1 & 2")
        self.reset_sql_btn.setObjectName("uvLinkBtn")
        self.reset_sql_btn.setVisible(False)
        self.reset_sql_btn.clicked.connect(self.reset_sql_requested.emit)
        reset_row.addWidget(self.reset_sql_btn)
        reset_row.addStretch()

        self.copy_sql_btn = QPushButton("Copy SQL")
        self.copy_sql_btn.setObjectName("uvToolbarBtn")
        self.copy_sql_btn.setIconSize(QSize(14, 14))
        self.copy_sql_btn.setIcon(get_icon("mdi.content-copy", color="#374151"))
        self.copy_sql_btn.setToolTip("Copy SQL to clipboard")
        self.copy_sql_btn.ensurePolished()
        copy_fm = self.copy_sql_btn.fontMetrics()
        copy_text_w = max(copy_fm.horizontalAdvance("Copy SQL"), copy_fm.horizontalAdvance("Copied"))
        self.copy_sql_btn.setFixedWidth(copy_text_w + 48)
        self.copy_sql_btn.clicked.connect(self._on_copy_sql_clicked)
        reset_row.addWidget(self.copy_sql_btn)
        s_lay.addLayout(reset_row)
        self.stack.addWidget(s_page)

        self.body_layout.addWidget(self.stack, 1)

    def _on_copy_sql_clicked(self) -> None:
        sql_text = self.get_sql()
        if not sql_text:
            return
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(sql_text)
        self.copy_sql_btn.setText("Copied")
        self.copy_sql_btn.setIcon(get_icon("mdi.check", color="#16a34a"))
        QTimer.singleShot(1500, self._reset_copy_sql_button)

    def _reset_copy_sql_button(self) -> None:
        self.copy_sql_btn.setText("Copy SQL")
        self.copy_sql_btn.setIcon(get_icon("mdi.content-copy", color="#374151"))

    def _on_mode_btn_clicked(self) -> None:
        if self.is_collapsed:
            self.set_collapsed(False)

    def _on_run_preview_clicked(self) -> None:
        if self.is_collapsed:
            self.set_collapsed(False)
        self.preview_requested.emit()

    def set_sql(self, sql_text: str) -> None:
        """Update SQL editor without marking it manually dirty."""
        self._programmatic = True
        try:
            self.sql_editor.setPlainText(sql_text)
            self.reset_sql_btn.setVisible(False)
        finally:
            self._programmatic = False

    def get_sql(self) -> str:
        """Return current SQL query string."""
        return self.sql_editor.toPlainText().strip()

    def set_preview_loading(self) -> None:
        """Show running state with an animated spinner while preview worker executes."""
        if self.is_collapsed:
            self.set_collapsed(False)
        self.run_preview_btn.setProperty("loading", True)
        self.run_preview_btn.setText("Running...")
        self.run_preview_btn.setIcon(qta.icon("msc.loading", color="#ffffff", animation=qta.Spin(self.run_preview_btn)))
        self.run_preview_btn.setEnabled(False)
        self.run_preview_btn.style().unpolish(self.run_preview_btn)
        self.run_preview_btn.style().polish(self.run_preview_btn)
        self.preview_mode_btn.setChecked(True)
        self.preview_status.setText("Running cross-source preview...")
        self.summary_lbl.setText("Running...")

    def _reset_preview_button(self) -> None:
        """Restore Run Preview button text and icon after execution without changing its size."""
        self.run_preview_btn.setProperty("loading", False)
        self.run_preview_btn.setText("Run Preview")
        self.run_preview_btn.setIcon(get_icon("mdi.play", color="#ffffff"))
        self.run_preview_btn.setEnabled(True)
        self.run_preview_btn.style().unpolish(self.run_preview_btn)
        self.run_preview_btn.style().polish(self.run_preview_btn)

    def set_preview_result(self, columns: list[str], rows: list[tuple[Any, ...]], elapsed_ms: int) -> None:
        """Populate preview table with query results."""
        self._reset_preview_button()
        self.preview_mode_btn.setChecked(True)
        self.preview_table.clear()
        self.preview_table.setColumnCount(len(columns))
        self.preview_table.setHorizontalHeaderLabels([str(c) for c in columns])
        self.preview_table.setRowCount(len(rows))
        for r_idx, row in enumerate(rows):
            for c_idx, val in enumerate(row):
                self.preview_table.setItem(r_idx, c_idx, QTableWidgetItem("" if val is None else str(val)))
        self.preview_table.resizeColumnsToContents()
        for c_idx in range(len(columns)):
            cur_w = self.preview_table.columnWidth(c_idx)
            self.preview_table.setColumnWidth(c_idx, min(max(cur_w + 16, 80), 260))
        summary = f"{len(rows)} rows · {elapsed_ms} ms"
        self.preview_status.setText(f"Showing {summary}")
        self.summary_lbl.setText(summary)

    def set_preview_error(self, err: str) -> None:
        """Display preview execution error."""
        self._reset_preview_button()
        self.preview_mode_btn.setChecked(True)
        self.preview_status.setText(f"Preview error: {err}")
        self.summary_lbl.setText("Error")

    def _on_sql_changed(self) -> None:
        if not self._programmatic:
            self.reset_sql_btn.setVisible(True)
            self.sql_manually_edited.emit(self.sql_editor.toPlainText())
