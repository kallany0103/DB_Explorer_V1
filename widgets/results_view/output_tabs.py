from collections import Counter
from decimal import Decimal
import re
from PySide6.QtCore import QObject, QSize, Qt, QRect
from PySide6.QtGui import (
    QColor,
    QCursor,
    QIcon,
    QPalette,
    QPainter,
    QFont,
    QPen,
    QBrush,
    QFontMetrics,
)
from ui.icons import get_icon
from PySide6.QtWidgets import (
    QAbstractItemDelegate,
    QAbstractItemView,
    QFrame,
    QHeaderView,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionTab,
    QStyleOptionViewItem,
    QStylePainter,
    QTabBar,
    QTabWidget,
    QTableView,
    QVBoxLayout,
    QWidget,
)


_OUTPUT_TAB_ICON_COLOR = "#64748B"
_OUTPUT_TAB_CLOSE_COLOR = "#94A3B8"
_OUTPUT_TAB_CLOSE_HOVER_COLOR = "#1E293B"
_OUTPUT_TAB_ICON_SIZE = QSize(13, 13)
_OUTPUT_TAB_CLOSE_BTN_SIZE = 16
_OUTPUT_TAB_CLOSE_RIGHT_INSET = 7
_OUTPUT_TAB_CLOSE_ICON_SIZE = QSize(10, 10)
_OUTPUT_TAB_LEFT_PADDING = 8
_OUTPUT_TAB_ICON_TEXT_GAP = 5
_OUTPUT_TAB_TEXT_CLOSE_GAP = 4
_OUTPUT_TAB_TEXT_SAFETY_MARGIN = 4
_OUTPUT_TAB_SINGLE_RIGHT_PADDING = 8
_OUTPUT_TAB_MARGIN_RIGHT = 4


class _OutputTabCloseButton(QPushButton):
    """Circular tab close button that darkens its icon on hover."""

    def __init__(self, normal_icon: QIcon, hover_icon: QIcon, parent=None):
        super().__init__(parent)
        self._normal_icon = normal_icon
        self._hover_icon = hover_icon
        self._empty_icon = QIcon()
        self._is_visible_icon = False
        self.setObjectName("output_tab_close_btn")
        self.setFixedSize(_OUTPUT_TAB_CLOSE_BTN_SIZE, _OUTPUT_TAB_CLOSE_BTN_SIZE)
        self.setIconSize(_OUTPUT_TAB_CLOSE_ICON_SIZE)
        self.setToolTip("Close result tab")

    def set_close_visible(self, visible: bool) -> None:
        self._is_visible_icon = visible
        self.setEnabled(visible)
        self.setCursor(
            Qt.CursorShape.PointingHandCursor if visible else Qt.CursorShape.ArrowCursor
        )
        if not visible:
            self.setIcon(self._empty_icon)
        elif self.underMouse():
            self.setIcon(self._hover_icon)
        else:
            self.setIcon(self._normal_icon)

    def enterEvent(self, event) -> None:
        if self._is_visible_icon and self.isEnabled():
            self.setIcon(self._hover_icon)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        if self._is_visible_icon:
            self.setIcon(self._normal_icon)
        super().leaveEvent(event)


class OutputTabBar(QTabBar):
    """Pill-style tab bar for query results with table icons and hover-only close buttons."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._hovered_index: int = -1
        self._table_icon = get_icon("msc.table", color=_OUTPUT_TAB_ICON_COLOR)
        self._close_icon = get_icon("msc.close", color=_OUTPUT_TAB_CLOSE_COLOR)
        self._close_hover_icon = get_icon("msc.close", color=_OUTPUT_TAB_CLOSE_HOVER_COLOR)
        self.setMouseTracking(True)
        self.setDrawBase(False)
        self.setIconSize(_OUTPUT_TAB_ICON_SIZE)
        self.currentChanged.connect(lambda _index: self.sync_close_buttons())

    def tabInserted(self, index: int) -> None:
        super().tabInserted(index)
        if self.tabIcon(index).isNull():
            self.setTabIcon(index, self._table_icon)
        self.sync_close_buttons()

    def tabRemoved(self, index: int) -> None:
        super().tabRemoved(index)
        if self._hovered_index >= self.count():
            self._hovered_index = -1
        self.sync_close_buttons()

    def tabSizeHint(self, index: int) -> QSize:
        base_size = super().tabSizeHint(index)
        font_metrics = self.fontMetrics()
        tab_text = self.tabText(index)
        text_width = max(
            font_metrics.horizontalAdvance(tab_text),
            font_metrics.boundingRect(tab_text).width(),
        ) + _OUTPUT_TAB_TEXT_SAFETY_MARGIN
        icon_width = (
            _OUTPUT_TAB_ICON_SIZE.width() + _OUTPUT_TAB_ICON_TEXT_GAP
            if not self.tabIcon(index).isNull()
            else 0
        )
        right_slot = self.tabButton(index, QTabBar.ButtonPosition.RightSide)
        if right_slot is not None:
            close_section_width = _OUTPUT_TAB_TEXT_CLOSE_GAP + right_slot.width()
        else:
            close_section_width = _OUTPUT_TAB_SINGLE_RIGHT_PADDING + _OUTPUT_TAB_MARGIN_RIGHT
        compact_width = _OUTPUT_TAB_LEFT_PADDING + icon_width + text_width + close_section_width
        return QSize(compact_width, base_size.height())

    def paintEvent(self, event) -> None:
        painter = QStylePainter(self)
        font_metrics = self.fontMetrics()
        for tab_index in range(self.count()):
            option = QStyleOptionTab()
            self.initStyleOption(option, tab_index)
            label_text = self.tabText(tab_index)
            label_icon = self.tabIcon(tab_index)
            option.text = ""
            option.icon = QIcon()
            painter.drawControl(QStyle.ControlElement.CE_TabBarTabShape, option)

            content_left = option.rect.left() + _OUTPUT_TAB_LEFT_PADDING
            if not label_icon.isNull():
                icon_top = option.rect.center().y() - (_OUTPUT_TAB_ICON_SIZE.height() // 2) + 1
                icon_rect = QRect(
                    content_left,
                    icon_top,
                    _OUTPUT_TAB_ICON_SIZE.width(),
                    _OUTPUT_TAB_ICON_SIZE.height(),
                )
                label_icon.paint(painter, icon_rect)
                content_left += _OUTPUT_TAB_ICON_SIZE.width() + _OUTPUT_TAB_ICON_TEXT_GAP

            right_slot = self.tabButton(tab_index, QTabBar.ButtonPosition.RightSide)
            if right_slot is not None:
                right_reserve = right_slot.width() + _OUTPUT_TAB_TEXT_CLOSE_GAP
            else:
                right_reserve = _OUTPUT_TAB_SINGLE_RIGHT_PADDING + _OUTPUT_TAB_MARGIN_RIGHT

            available_width = max(0, option.rect.right() - right_reserve - content_left)
            text_rect = QRect(content_left, option.rect.top(), available_width, option.rect.height())

            if tab_index == self.currentIndex():
                text_color = QColor("#0F172A")
            elif tab_index == self._hovered_index:
                text_color = QColor("#1E293B")
            else:
                text_color = QColor("#64748B")

            elided_text = font_metrics.elidedText(
                label_text, Qt.TextElideMode.ElideRight, available_width
            )
            painter.setFont(self.font())
            painter.setPen(text_color)
            painter.drawText(
                text_rect,
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                elided_text,
            )

    def mouseMoveEvent(self, event) -> None:
        position = event.position().toPoint() if hasattr(event, "position") else event.pos()
        hovered = self.tabAt(position)
        if hovered != self._hovered_index:
            self._hovered_index = hovered
            self.sync_close_buttons()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:
        local_pos = self.mapFromGlobal(QCursor.pos())
        if not self.rect().contains(local_pos):
            self._hovered_index = -1
            self.sync_close_buttons()
        super().leaveEvent(event)

    def _create_close_slot(self) -> QWidget:
        slot = QWidget(self)
        slot.setObjectName("output_tab_close_slot")
        slot_layout = QHBoxLayout(slot)
        slot_layout.setContentsMargins(0, 0, _OUTPUT_TAB_CLOSE_RIGHT_INSET, 0)
        slot_layout.setSpacing(0)
        close_button = _OutputTabCloseButton(self._close_icon, self._close_hover_icon, slot)
        close_button.clicked.connect(self._emit_close_for_sender)
        slot_layout.addWidget(close_button, 0, Qt.AlignmentFlag.AlignVCenter)
        slot.setFixedSize(
            _OUTPUT_TAB_CLOSE_BTN_SIZE + _OUTPUT_TAB_CLOSE_RIGHT_INSET,
            _OUTPUT_TAB_CLOSE_BTN_SIZE,
        )
        return slot

    def _emit_close_for_sender(self) -> None:
        sender_button = self.sender()
        for tab_index in range(self.count()):
            tab_slot = self.tabButton(tab_index, QTabBar.ButtonPosition.RightSide)
            if tab_slot is None:
                continue
            close_button = tab_slot.findChild(_OutputTabCloseButton, "output_tab_close_btn")
            if close_button is sender_button:
                self.tabCloseRequested.emit(tab_index)
                return

    def sync_close_buttons(self) -> None:
        tab_count = self.count()
        show_buttons = tab_count > 1
        current_index = self.currentIndex()
        for tab_index in range(tab_count):
            existing_slot = self.tabButton(tab_index, QTabBar.ButtonPosition.RightSide)
            if not show_buttons:
                if existing_slot is not None:
                    self.setTabButton(tab_index, QTabBar.ButtonPosition.RightSide, None)
                    existing_slot.deleteLater()
                continue

            if existing_slot is None or existing_slot.objectName() != "output_tab_close_slot":
                existing_slot = self._create_close_slot()
                self.setTabButton(tab_index, QTabBar.ButtonPosition.RightSide, existing_slot)

            close_button = existing_slot.findChild(_OutputTabCloseButton, "output_tab_close_btn")
            if close_button is not None:
                is_visible = tab_index == current_index or tab_index == self._hovered_index
                close_button.set_close_visible(is_visible)


def _update_tabs_closability(output_tabs):
    if not output_tabs:
        return
    tab_bar = output_tabs.tabBar()
    if isinstance(tab_bar, OutputTabBar):
        output_tabs.setTabsClosable(False)
        tab_bar.sync_close_buttons()
    else:
        output_tabs.setTabsClosable(output_tabs.count() > 1)


def _stop_chunk_loader_for_table(table_view):
    if not table_view:
        return
    output_state = table_view.property("output_state") or {}
    timer = output_state.get("chunk_loader")
    if timer:
        try:
            timer.stop()
            timer.deleteLater()
        except Exception:
            pass
    output_state["chunk_loader"] = None
    table_view.setProperty("output_state", output_state)


def _stop_chunk_loader_for_container(output_container):
    if not output_container:
        return
    table_view = output_container.findChild(QTableView, "results_table")
    _stop_chunk_loader_for_table(table_view)


class ResultsHeaderView(QHeaderView):
    """
    Modern horizontal header for results table inspired by DataGrip and DBeaver:
    - Top line: Bold column name with visual PK / FK / RO pill badges and red * for NOT NULL
    - Bottom line: Monospace data type in a distinct subtle slate hue
    """
    def __init__(self, parent=None):
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.setSectionsClickable(True)
        self.setHighlightSections(False)

    def sizeHint(self):
        s = super().sizeHint()
        return QSize(s.width(), 44)

    def paintSection(self, painter, rect, logicalIndex):
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        model = self.model()
        header_text = str(model.headerData(logicalIndex, Qt.Orientation.Horizontal) or "") if model else ""
        lines = header_text.split("\n")
        full_name = lines[0].strip() if lines else ""
        dtype = lines[1].strip() if len(lines) > 1 else ""

        # Header section background
        painter.fillRect(rect, QColor("#F8FAFC"))

        # Right subtle divider & bottom border
        painter.setPen(QPen(QColor("#E2E8F0"), 1))
        painter.drawLine(rect.right(), rect.top(), rect.right(), rect.bottom())
        painter.setPen(QPen(QColor("#CBD5E1"), 1))
        painter.drawLine(rect.left(), rect.bottom(), rect.right(), rect.bottom())

        # Parse column metadata badges: [PK], [FK], [RO], *
        tag = None
        tag_bg = None
        tag_fg = None
        is_required = False

        if "[PK]" in full_name:
            tag = "PK"
            tag_bg = QColor("#E0E7FF")
            tag_fg = QColor("#3730A3")
            full_name = full_name.replace("[PK]", "").strip()
        elif "[FK]" in full_name:
            tag = "FK"
            tag_bg = QColor("#E0F2FE")
            tag_fg = QColor("#0369A1")
            full_name = full_name.replace("[FK]", "").strip()
        elif "[RO]" in full_name:
            tag = "RO"
            tag_bg = QColor("#F1F5F9")
            tag_fg = QColor("#64748B")
            full_name = full_name.replace("[RO]", "").strip()

        if full_name.endswith("*"):
            is_required = True
            full_name = full_name[:-1].strip()

        pad_x = 10
        cur_x = rect.left() + pad_x
        top_y = rect.top() + 6

        # 1. Column Name (Bold slate-900)
        name_font = QFont("Segoe UI", 9)
        name_font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(name_font)
        painter.setPen(QColor("#0F172A"))
        fm_name = QFontMetrics(name_font)
        avail_name_w = rect.width() - (pad_x * 2) - (35 if tag else 0) - (10 if is_required else 0)
        disp_name = fm_name.elidedText(full_name, Qt.TextElideMode.ElideRight, max(avail_name_w, 20))
        disp_name_w = fm_name.horizontalAdvance(disp_name)
        painter.drawText(cur_x, top_y + 14, disp_name)
        cur_x += disp_name_w + 3

        # 2. Required Asterisk
        if is_required and cur_x < rect.right() - 25:
            ast_font = QFont("Segoe UI", 9, QFont.Weight.Bold)
            painter.setFont(ast_font)
            painter.setPen(QColor("#DC2626"))
            painter.drawText(cur_x, top_y + 14, "*")
            cur_x += 8

        # 3. Constraint Badge (PK / FK / RO pill)
        if tag and cur_x < rect.right() - 24:
            cur_x += 4
            badge_w = 20
            badge_h = 13
            badge_rect = QRect(cur_x, top_y + 2, badge_w, badge_h)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(tag_bg))
            painter.drawRoundedRect(badge_rect, 3, 3)
            badge_font = QFont("Segoe UI", 7, QFont.Weight.Bold)
            painter.setFont(badge_font)
            painter.setPen(tag_fg)
            painter.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, tag)

        # 4. Data Type (Subtle secondary monospace label)
        if dtype:
            bot_y = rect.top() + 25
            dt_font = QFont("Consolas", 8)
            painter.setFont(dt_font)
            fm_dt = QFontMetrics(dt_font)
            avail_dt_w = rect.width() - (pad_x * 2)
            disp_dt = fm_dt.elidedText(dtype, Qt.TextElideMode.ElideRight, max(avail_dt_w, 10))
            painter.setPen(QColor("#64748B"))
            painter.drawText(rect.left() + pad_x, bot_y + 11, disp_dt)

        painter.restore()


class FlatSelectionDelegate(QStyledItemDelegate):
    """Paints result-table selection with a soft, eye-friendly light blue."""

    ROW_HEIGHT: int = 28
    _NUMERIC_RE = re.compile(r"^-?\d+(?:[.,]\d+)?$")
    _NULL_COLOR = QColor("#94A3B8")

    def __init__(
        self,
        selection_color="#D4E0EE",
        hover_color="#EBF3FA",
        text_color="#0F172A",
        parent=None,
        row_height: int = ROW_HEIGHT,
    ):
        if isinstance(selection_color, QObject) and parent is None:
            parent = selection_color
            selection_color = "#D4E0EE"
        super().__init__(parent)
        self.selection_color = QColor(selection_color)
        self.hover_color = QColor(hover_color)
        self.text_color = QColor(text_color)
        self.row_height = row_height
        self._mono_font = QFont("JetBrains Mono", 9)
        self._mono_font.setHintingPreference(QFont.HintingPreference.PreferFullHinting)
        self._mono_font.setStyleStrategy(QFont.StyleStrategy.PreferQuality)
        self._null_font = QFont(self._mono_font)
        self._null_font.setItalic(True)

    @classmethod
    def _is_numeric_value(cls, raw_value, text: str) -> bool:
        if isinstance(raw_value, bool):
            return False
        if isinstance(raw_value, (int, float, Decimal)):
            return True
        return bool(text and cls._NUMERIC_RE.match(text))

    def sizeHint(self, option: QStyleOptionViewItem, index) -> QSize:
        """Enforces uniform 28px row height across all cells while preserving column width calculation."""
        hint = super().sizeHint(option, index)
        return QSize(hint.width(), self.row_height)

    def paint(self, painter, option, index):
        is_item_selected = bool(option.state & QStyle.StateFlag.State_Selected)
        is_item_hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        is_editing_cell = False
        is_row_selection = False
        is_col_selection = False
        if option.widget and option.widget.selectionModel():
            sel_model = option.widget.selectionModel()
            is_row_selection = sel_model.isRowSelected(index.row(), index.parent())
            is_col_selection = sel_model.isColumnSelected(index.column(), index.parent())
            if option.widget.state() == QAbstractItemView.State.EditingState:
                current_index = option.widget.currentIndex()
                is_editing_cell = (
                    current_index.isValid()
                    and current_index.row() == index.row()
                    and current_index.column() == index.column()
                )

        painter.save()
        if is_item_selected and not is_editing_cell:
            fill = QColor(self.selection_color)
            if is_row_selection or is_col_selection:
                fill.setAlpha(235)
            painter.fillRect(option.rect, fill)
        elif is_item_hovered and not is_editing_cell:
            painter.fillRect(option.rect, self.hover_color)
        elif is_editing_cell:
            border_color = QColor("#a9a9a9")
            painter.setPen(border_color)
            painter.drawRect(option.rect.adjusted(0, 0, -1, -1))

        paint_option = QStyleOptionViewItem(option)
        paint_option.state &= ~QStyle.StateFlag.State_Selected
        paint_option.state &= ~QStyle.StateFlag.State_MouseOver
        paint_option.state &= ~QStyle.StateFlag.State_HasFocus
        paint_option.font = self._mono_font

        raw_value = index.data(Qt.ItemDataRole.EditRole)
        display_text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        is_null = raw_value is None or display_text.strip().upper() == "NULL"
        if is_null:
            paint_option.font = self._null_font
            paint_option.palette.setColor(QPalette.ColorRole.Text, self._NULL_COLOR)
        elif self._is_numeric_value(raw_value, display_text.strip()):
            paint_option.displayAlignment = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter

        if is_editing_cell:
            paint_option.text = ""
        if (is_item_selected or is_item_hovered) and not is_editing_cell and not is_null:
            paint_option.palette.setColor(QPalette.ColorRole.Text, self.text_color)
        super().paint(painter, paint_option, index)
        painter.restore()

    def createEditor(self, parent, option, index):
        editor = super().createEditor(parent, option, index)
        if isinstance(editor, QLineEdit):
            editor.setFrame(False)
            editor.setObjectName("results_table_delegate_editor")
        return editor

    def updateEditorGeometry(self, editor, option, index):
        editor.setGeometry(option.rect)


def create_readonly_banner(parent=None):
    banner = QFrame(parent)
    banner.setObjectName("readonly_banner")
    layout = QHBoxLayout(banner)
    layout.setContentsMargins(8, 2, 8, 2)
    layout.setSpacing(8)

    icon_label = QLabel()
    icon_label.setObjectName("readonly_banner_icon")
    icon_label.setPixmap(get_icon("msc.lock", color="#B45309").pixmap(12, 12))
    layout.addWidget(icon_label)

    msg_label = QLabel("")
    msg_label.setObjectName("readonly_banner_label")
    layout.addWidget(msg_label, 1)

    close_btn = QPushButton()
    close_btn.setObjectName("readonly_banner_close")
    close_btn.setFixedSize(18, 18)
    close_btn.setIcon(get_icon("msc.close", color="#B45309"))
    close_btn.setIconSize(QSize(10, 10))
    close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
    close_btn.setToolTip("Dismiss notice")
    close_btn.clicked.connect(banner.hide)
    layout.addWidget(close_btn)

    banner.hide()
    return banner


def _configure_output_tabs(output_tabs, manager, tab_content):
    output_tabs.setObjectName("output_tabs")
    tab_bar = OutputTabBar(output_tabs)
    output_tabs.setTabBar(tab_bar)
    output_tabs.setIconSize(_OUTPUT_TAB_ICON_SIZE)
    output_tabs.setTabsClosable(False)
    output_tabs.setMovable(False)
    output_tabs.setTabBarAutoHide(False)
    output_tabs.setDocumentMode(True)
    tab_bar.tabCloseRequested.connect(lambda index: manager._handle_output_tab_close(tab_content, index))
    output_tabs.currentChanged.connect(lambda _index: manager.sync_row_action_state(tab_content))
    return output_tabs


def create_output_tabs_view(manager, tab_content):
    output_tabs = QTabWidget()
    return _configure_output_tabs(output_tabs, manager, tab_content)


def get_output_tabs_widget(manager, tab_content):
    if not tab_content:
        return None
    return tab_content.findChild(QTabWidget, "output_tabs")


def ensure_output_tabs_widget(manager, tab_content):
    output_tabs = get_output_tabs_widget(manager, tab_content)
    if output_tabs:
        return output_tabs

    results_stack = tab_content.findChild(QStackedWidget, "results_stacked_widget")
    if not results_stack:
        return None

    old_page_zero = results_stack.widget(0)

    output_tabs = _configure_output_tabs(QTabWidget(), manager, tab_content)

    results_info_bar = tab_content.findChild(QWidget, "resultsInfoBar")
    if results_info_bar:
        output_tabs.setCornerWidget(results_info_bar, Qt.Corner.TopRightCorner)

    output_container = QWidget()
    output_layout = QVBoxLayout(output_container)
    output_layout.setContentsMargins(0, 0, 0, 0)
    output_layout.setSpacing(0)

    banner = create_readonly_banner(output_container)
    output_layout.addWidget(banner)

    existing_table = old_page_zero.findChild(QTableView, "results_table") if old_page_zero else None
    if existing_table:
        existing_table.setParent(None)
        output_layout.addWidget(existing_table)
    else:
        output_layout.addWidget(create_output_table_view(manager, tab_content))

    output_container.setProperty("tab_base_name", "Result")
    # Block signals until output_tabs is attached to results_stack; otherwise
    # addTab() fires currentChanged -> sync_row_action_state -> ensure_output_tabs_widget
    # while findChild() cannot see the detached widget, causing infinite recursion.
    output_tabs.blockSignals(True)
    try:
        output_tabs.addTab(output_container, "Result")
        output_tabs.setCurrentIndex(0)
        _update_tabs_closability(output_tabs)

        results_stack.insertWidget(0, output_tabs)
        if old_page_zero is not None:
            results_stack.removeWidget(old_page_zero)
            old_page_zero.deleteLater()
    finally:
        output_tabs.blockSignals(False)

    return output_tabs


def get_output_tab_container(manager, tab_content, output_tab_index=None):
    output_tabs = ensure_output_tabs_widget(manager, tab_content)
    if not output_tabs:
        return None
    if output_tab_index is not None and 0 <= output_tab_index < output_tabs.count():
        return output_tabs.widget(output_tab_index)
    return output_tabs.currentWidget()


def get_result_table_for_tab(manager, tab_content, output_tab_index=None):
    output_container = get_output_tab_container(manager, tab_content, output_tab_index)
    if not output_container:
        return None
    return output_container.findChild(QTableView, "results_table")


def ensure_result_table_for_tab(manager, tab_content, output_tab_index=None):
    output_tabs = ensure_output_tabs_widget(manager, tab_content)
    if not output_tabs:
        return None, None

    ensure_at_least_one_output_tab(manager, tab_content)

    if output_tab_index is not None and 0 <= output_tab_index < output_tabs.count():
        output_tabs.setCurrentIndex(output_tab_index)

    output_container = output_tabs.currentWidget()
    if not output_container:
        ensure_at_least_one_output_tab(manager, tab_content)
        output_container = output_tabs.currentWidget()
        if not output_container:
            return None, None

    table_view = output_container.findChild(QTableView, "results_table")
    if table_view is None:
        output_layout = output_container.layout()
        if output_layout is None:
            output_layout = QVBoxLayout(output_container)
            output_layout.setContentsMargins(0, 0, 0, 0)
            output_layout.setSpacing(0)
        if not output_container.findChild(QFrame, "readonly_banner"):
            output_layout.addWidget(create_readonly_banner(output_container))
        table_view = create_output_table_view(manager, tab_content)
        output_layout.addWidget(table_view)

    return table_view, output_tabs.currentIndex()


class ResultsTableView(QTableView):
    """QTableView subclass with keyboard shortcuts for cell inspection and editing."""

    ROW_HEIGHT: int = 28

    def __init__(self, manager=None, tab_content=None, parent=None):
        super().__init__(parent)
        self._results_manager = manager
        self._tab_content = tab_content

    def sizeHintForRow(self, row: int) -> int:
        """Enforces uniform 28px row height hint to prevent view engines from expanding rows."""
        return self.ROW_HEIGHT

    def _is_cell_editable(self, index) -> bool:
        """Determines if a given model index can be edited in place."""
        if not index.isValid():
            return False
        output_state = self.property("output_state") or {}
        if not output_state.get("is_editable", False):
            return False
        col = index.column()
        column_specs = output_state.get("column_specs") or []
        if 0 <= col < len(column_specs) and column_specs[col].get("read_only"):
            return False
        model = self.model()
        if not model:
            return False
        return bool(model.flags(index) & Qt.ItemFlag.ItemIsEditable)

    def _is_content_larger_than_cell(self, index) -> bool:
        """Returns True only if the content is larger, wider, or taller than the cell boundaries."""
        if not index.isValid():
            return False

        col = index.column()
        output_state = self.property("output_state") or {}
        column_specs = output_state.get("column_specs") or []
        if 0 <= col < len(column_specs):
            data_type = str(column_specs[col].get("data_type") or "").lower()
            if any(k in data_type for k in ("json", "xml", "clob", "blob", "bytea")):
                return True

        raw_val = index.data(Qt.ItemDataRole.EditRole)
        if raw_val is None:
            raw_val = index.data(Qt.ItemDataRole.DisplayRole)
        if raw_val is None or raw_val == "NULL":
            return False

        text = str(raw_val)
        if not text:
            return False

        # Multiline text is taller than a single 28px row
        if "\n" in text or "\r" in text:
            return True

        # Check if text pixel width exceeds visible column width
        col_width = self.columnWidth(col)
        if col_width <= 0 and self.horizontalHeader():
            col_width = self.horizontalHeader().defaultSectionSize()
        if col_width <= 0:
            col_width = 100

        text_pixel_width = self.fontMetrics().horizontalAdvance(text)
        if text_pixel_width + 16 > col_width:
            return True

        # Structured JSON or XML blocks
        s = text.strip()
        if (
            (s.startswith("{") and s.endswith("}"))
            or (s.startswith("[") and s.endswith("]"))
            or (s.startswith("<") and s.endswith(">"))
        ):
            return True

        if len(text) > 80:
            return True

        return False

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
            index = self.indexAt(pos)
            if index.isValid():
                if self.state() == QAbstractItemView.State.EditingState:
                    active_editors = [w for w in self.findChildren(QLineEdit) if w.isVisible()]
                    if not active_editors:
                        viewport = self.viewport()
                        if viewport:
                            active_editors = [
                                w for w in viewport.children()
                                if isinstance(w, QWidget) and w.isVisible()
                            ]
                            if not active_editors:
                                active_editors = [
                                    w for w in viewport.findChildren(QWidget)
                                    if w.isVisible() and w is not viewport
                                ]
                    if active_editors:
                        for editor in active_editors:
                            try:
                                self.commitData(editor)
                            finally:
                                try:
                                    self.closeEditor(editor, QAbstractItemDelegate.EndEditHint.SubmitModelCache)
                                finally:
                                    try:
                                        editor.hide()
                                    except Exception:
                                        pass
                    if self.state() == QAbstractItemView.State.EditingState:
                        self.setState(QAbstractItemView.State.NoState)

                self.setCurrentIndex(index)
                is_larger = self._is_content_larger_than_cell(index)
                is_editable = self._is_cell_editable(index)

                if is_larger:
                    # Content is larger/wider than cell -> pop up the editor/viewer dialog
                    if self._results_manager and hasattr(self._results_manager, "open_cell_value_viewer"):
                        self._results_manager.open_cell_value_viewer(self)
                elif is_editable:
                    # Small, single-line editable value (e.g. 1 number, short word) -> edit in-cell
                    self.edit(index)
                else:
                    # Small value in a read-only table that fits in the cell:
                    # Content is already fully visible, do not open an unnecessary dialog.
                    pass
                event.accept()
                return
        super().mouseDoubleClickEvent(event)

    def keyPressEvent(self, event):
        if self.state() != QAbstractItemView.State.EditingState:
            key = event.key()
            modifiers = event.modifiers()
            cmd_alt_meta = (
                Qt.KeyboardModifier.ControlModifier
                | Qt.KeyboardModifier.AltModifier
                | Qt.KeyboardModifier.MetaModifier
            )
            is_space = (
                key == Qt.Key.Key_Space
                and not bool(modifiers & (Qt.KeyboardModifier.ShiftModifier | cmd_alt_meta))
            )
            is_shift_enter = (
                key in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
                and bool(modifiers & Qt.KeyboardModifier.ShiftModifier)
                and not bool(modifiers & cmd_alt_meta)
            )
            is_f7 = key == Qt.Key.Key_F7
            if is_space or is_shift_enter or is_f7:
                if self._results_manager and hasattr(self._results_manager, "open_cell_value_viewer"):
                    self._results_manager.open_cell_value_viewer(self)
                    event.accept()
                    return

            no_mods = not bool(modifiers & (Qt.KeyboardModifier.ShiftModifier | cmd_alt_meta))
            is_plain_enter = key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and no_mods
            is_f2 = key == Qt.Key.Key_F2 and no_mods
            if is_plain_enter or is_f2:
                curr = self.currentIndex()
                if not curr.isValid():
                    selected = self.selectedIndexes()
                    if selected:
                        curr = selected[0]
                        self.setCurrentIndex(curr)
                if curr.isValid():
                    if bool(curr.flags() & Qt.ItemFlag.ItemIsEditable):
                        self.edit(curr)
                    elif (
                        self._results_manager
                        and hasattr(self._results_manager, "status")
                        and self._results_manager.status
                    ):
                        self._results_manager.status.showMessage("Cell is read-only", 3000)
                    event.accept()
                    return

        super().keyPressEvent(event)


def create_output_table_view(manager, tab_content):
    table_view = ResultsTableView(manager, tab_content)
    table_view.setObjectName("results_table")
    table_view.setHorizontalHeader(ResultsHeaderView(table_view))
    table_view.setAlternatingRowColors(True)
    table_view.setMouseTracking(True)
    table_view.viewport().setMouseTracking(True)
    table_view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
    table_view.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
    table_view.horizontalHeader().setSectionsClickable(True)
    table_view.horizontalHeader().setHighlightSections(False)
    table_view.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    table_view.verticalHeader().setSectionsClickable(True)
    table_view.verticalHeader().setDefaultSectionSize(28)
    table_view.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
    show_row_numbers = bool(
        getattr(getattr(manager, "main_window", None), "grid_show_row_numbers", True)
    )
    table_view.verticalHeader().setVisible(show_row_numbers)
    table_view.setItemDelegate(FlatSelectionDelegate(parent=table_view))
    table_view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
    table_view.customContextMenuRequested.connect(manager.show_results_context_menu)
    table_view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)

    output_state = {
        "table_name": None,
        "qualified_table_name": None,
        "real_table_name": None,
        "schema_name": None,
        "is_editable": False,
        "readonly_reason": None,
        "readonly_reason_code": None,
        "column_names": [],
        "modified_coords": set(),
        "new_row_index": None,
        "cached_proxy_model": None,
    }
    table_view.setProperty("output_state", output_state)
    table_view.doubleClicked.connect(
        lambda index: manager.handle_results_double_click(table_view, index, tab_content)
        if hasattr(manager, "handle_results_double_click")
        else None
    )
    return table_view


def _refresh_tab_titles(output_tabs: QTabWidget) -> None:
    """Re-label every tab: show a number suffix only when the base name appears more than once."""
    base_names = [
        output_tabs.widget(i).property("tab_base_name") or "Result"
        for i in range(output_tabs.count())
    ]
    counts = Counter(base_names)
    seen: dict[str, int] = {}
    for i in range(output_tabs.count()):
        base = base_names[i]
        if counts[base] > 1:
            seen[base] = seen.get(base, 0) + 1
            output_tabs.setTabText(i, f"{base} {seen[base]}")
        else:
            output_tabs.setTabText(i, base)


def create_output_tab(manager, tab_content, title=None, activate=True):
    output_tabs = ensure_output_tabs_widget(manager, tab_content)
    if not output_tabs:
        return None

    output_container = QWidget()
    output_layout = QVBoxLayout(output_container)
    output_layout.setContentsMargins(0, 0, 0, 0)
    output_layout.setSpacing(0)

    banner = create_readonly_banner(output_container)
    output_layout.addWidget(banner)

    table_view = create_output_table_view(manager, tab_content)
    output_layout.addWidget(table_view)

    base_name = title or "Result"
    output_container.setProperty("tab_base_name", base_name)
    new_index = output_tabs.addTab(output_container, base_name)
    _refresh_tab_titles(output_tabs)
    if activate:
        output_tabs.setCurrentIndex(new_index)
    _update_tabs_closability(output_tabs)
    return new_index


def add_output_tab_with_table_name(manager, tab_content, query=None, table_name=None, activate=True):
    output_tabs = ensure_output_tabs_widget(manager, tab_content)
    if not output_tabs:
        return None

    resolved_table_name = table_name
    if not resolved_table_name and query:
        resolved_table_name = manager._extract_query_table_name(query)

    base_name = resolved_table_name if resolved_table_name else "Result"
    return create_output_tab(manager, tab_content, title=base_name, activate=activate)


def ensure_at_least_one_output_tab(manager, tab_content):
    output_tabs = ensure_output_tabs_widget(manager, tab_content)
    if output_tabs and output_tabs.count() == 0:
        output_container = QWidget()
        output_layout = QVBoxLayout(output_container)
        output_layout.setContentsMargins(0, 0, 0, 0)
        output_layout.setSpacing(0)
        banner = create_readonly_banner(output_container)
        output_layout.addWidget(banner)
        table_view = create_output_table_view(manager, tab_content)
        output_layout.addWidget(table_view)
        output_container.setProperty("tab_base_name", "Result")
        output_tabs.addTab(output_container, "Result")
        _refresh_tab_titles(output_tabs)
        output_tabs.setCurrentIndex(0)
        _update_tabs_closability(output_tabs)


def set_output_tab_title(manager, tab_content, output_tab_index, query):
    output_tabs = ensure_output_tabs_widget(manager, tab_content)
    if not output_tabs or output_tab_index is None:
        return
    if output_tab_index < 0 or output_tab_index >= output_tabs.count():
        return

    table_name = manager._extract_query_table_name(query)
    base_name = table_name if table_name else "Result"

    container = output_tabs.widget(output_tab_index)
    if container:
        container.setProperty("tab_base_name", base_name)
    _refresh_tab_titles(output_tabs)


def handle_output_tab_close(manager, tab_content, index):
    output_tabs = ensure_output_tabs_widget(manager, tab_content)
    if not output_tabs:
        return
    if output_tabs.count() <= 1:
        return
    output_container = output_tabs.widget(index)
    if output_container:
        table = output_container.findChild(QTableView, "results_table")
        if table:
            output_state = table.property("output_state") or {}
            if output_state.get("modified_coords") or output_state.get("new_row_index") is not None:
                if hasattr(manager, "check_unsaved_changes_before_action"):
                    if not manager.check_unsaved_changes_before_action(tab_content, "closing this result tab"):
                        return
    _stop_chunk_loader_for_container(output_container)
    output_tabs.removeTab(index)
    if output_tabs.count() == 0:
        create_output_tab(manager, tab_content, title="Result", activate=True)
    else:
        _refresh_tab_titles(output_tabs)
        _update_tabs_closability(output_tabs)
    manager.sync_row_action_state(tab_content)


def serialize_output_tabs(manager, tab_content):
    output_tabs = ensure_output_tabs_widget(manager, tab_content)
    if not output_tabs:
        return {"tabs": ["Result 1"], "active_index": 0}

    tab_titles = [output_tabs.tabText(i) or f"Result {i + 1}" for i in range(output_tabs.count())]
    active_index = output_tabs.currentIndex() if output_tabs.currentIndex() >= 0 else 0
    return {
        "tabs": tab_titles if tab_titles else ["Result 1"],
        "active_index": active_index,
    }


def restore_output_tabs(manager, tab_content, output_data):
    output_tabs = ensure_output_tabs_widget(manager, tab_content)
    if not output_tabs:
        return

    for idx in range(output_tabs.count()):
        _stop_chunk_loader_for_container(output_tabs.widget(idx))

    output_tabs.blockSignals(True)
    output_tabs.clear()

    saved_titles = []
    if isinstance(output_data, dict):
        saved_titles = output_data.get("tabs", []) or []

    if not saved_titles:
        saved_titles = ["Result 1"]

    for title in saved_titles:
        create_output_tab(manager, tab_content, title=str(title), activate=False)

    active_index = 0
    if isinstance(output_data, dict):
        active_index = output_data.get("active_index", 0)
    if active_index < 0 or active_index >= output_tabs.count():
        active_index = 0
    output_tabs.setCurrentIndex(active_index)
    output_tabs.blockSignals(False)


def ensure_default_output_tab(manager, tab_content):
    output_tabs = ensure_output_tabs_widget(manager, tab_content)
    if not output_tabs:
        return None
    return output_tabs


def stop_all_chunk_loaders_for_tab(manager, tab_content):
    output_tabs = get_output_tabs_widget(manager, tab_content)
    if not output_tabs:
        return
    for idx in range(output_tabs.count()):
        _stop_chunk_loader_for_container(output_tabs.widget(idx))
