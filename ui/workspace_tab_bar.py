"""Compact worksheet tab bar with exact icon, text, and close-button spacing."""

from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPaintEvent
from PySide6.QtWidgets import (
    QStyle,
    QStyleOptionTab,
    QStylePainter,
    QTabBar,
    QWidget,
)

TAB_PADDING_LEFT = 6
TAB_ICON_TEXT_GAP = 4
TAB_TEXT_CLOSE_GAP = 3
TAB_PADDING_RIGHT = 3
TAB_CLOSE_BUTTON_SIZE = 14
TAB_HORIZONTAL_MARGIN = 1
TAB_TEXT_WIDTH_BUFFER = 2
TAB_MAX_WIDTH = 220
TAB_HEIGHT = 35

ACTIVE_TEXT_COLOR = QColor("#0F172A")
HOVER_TEXT_COLOR = QColor("#1E293B")
INACTIVE_TEXT_COLOR = QColor("#475569")


class CompactWorkspaceTabBar(QTabBar):
    """QTabBar that applies exact Option B spacing while keeping QSS pill styling."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(TAB_HEIGHT)
        self.setDrawBase(False)

    def _has_close_button(self, tab_index: int) -> bool:
        if not self.tabsClosable():
            return False
        close_button = self.tabButton(tab_index, QTabBar.ButtonPosition.RightSide)
        return close_button is not None

    def _measure_text_width(self, text: str) -> int:
        metrics = self.fontMetrics()
        return max(
            metrics.horizontalAdvance(text),
            metrics.boundingRect(text).width(),
        ) + TAB_TEXT_WIDTH_BUFFER

    def tabSizeHint(self, index: int) -> QSize:
        if index < 0 or index >= self.count():
            return super().tabSizeHint(index)

        text_width = self._measure_text_width(self.tabText(index))

        tab_icon = self.tabIcon(index)
        has_icon = not tab_icon.isNull()
        icon_width = self.iconSize().width() if has_icon else 0
        icon_gap = TAB_ICON_TEXT_GAP if has_icon else 0

        has_close = self._has_close_button(index)
        close_width = TAB_CLOSE_BUTTON_SIZE if has_close else 0
        close_gap = TAB_TEXT_CLOSE_GAP if has_close else 0

        computed_width = (
            (TAB_HORIZONTAL_MARGIN * 2)
            + TAB_PADDING_LEFT
            + icon_width
            + icon_gap
            + text_width
            + close_gap
            + close_width
            + TAB_PADDING_RIGHT
        )
        return QSize(min(computed_width, TAB_MAX_WIDTH), TAB_HEIGHT)

    def minimumTabSizeHint(self, index: int) -> QSize:
        return self.tabSizeHint(index)

    def _reposition_close_buttons(self) -> None:
        for tab_index in range(self.count()):
            close_button = self.tabButton(
                tab_index, QTabBar.ButtonPosition.RightSide
            )
            if close_button is None:
                continue
            if (
                close_button.width() != TAB_CLOSE_BUTTON_SIZE
                or close_button.height() != TAB_CLOSE_BUTTON_SIZE
            ):
                close_button.setFixedSize(
                    TAB_CLOSE_BUTTON_SIZE, TAB_CLOSE_BUTTON_SIZE
                )

            tab_rect = self.tabRect(tab_index)
            target_x = (
                tab_rect.x()
                + tab_rect.width()
                - TAB_HORIZONTAL_MARGIN
                - TAB_PADDING_RIGHT
                - TAB_CLOSE_BUTTON_SIZE
            )
            target_y = tab_rect.y() + (tab_rect.height() - TAB_CLOSE_BUTTON_SIZE) // 2
            if close_button.x() != target_x or close_button.y() != target_y:
                close_button.move(target_x, target_y)

    def tabLayoutChange(self) -> None:
        super().tabLayoutChange()
        self._reposition_close_buttons()

    def tabInserted(self, index: int) -> None:
        super().tabInserted(index)
        self._reposition_close_buttons()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._reposition_close_buttons()

    def _resolve_text_color(self, option: QStyleOptionTab) -> QColor:
        if option.state & QStyle.StateFlag.State_Selected:
            return ACTIVE_TEXT_COLOR
        if option.state & QStyle.StateFlag.State_MouseOver:
            return HOVER_TEXT_COLOR
        return INACTIVE_TEXT_COLOR

    def paintEvent(self, event: QPaintEvent) -> None:
        self._reposition_close_buttons()

        painter = QStylePainter(self)
        icon_size = self.iconSize()
        for tab_index in range(self.count()):
            option = QStyleOptionTab()
            self.initStyleOption(option, tab_index)

            # Draw only the tab background/border pill via QSS so all theme states stay intact.
            painter.drawControl(QStyle.ControlElement.CE_TabBarTabShape, option)

            tab_rect = option.rect
            cursor_x = tab_rect.x() + TAB_HORIZONTAL_MARGIN + TAB_PADDING_LEFT

            tab_icon = self.tabIcon(tab_index)
            if not tab_icon.isNull():
                icon_y = tab_rect.y() + (tab_rect.height() - icon_size.height()) // 2
                icon_mode = (
                    QIcon.Mode.Active
                    if option.state & QStyle.StateFlag.State_Selected
                    else QIcon.Mode.Normal
                )
                tab_icon.paint(
                    painter,
                    QRect(cursor_x, icon_y, icon_size.width(), icon_size.height()),
                    Qt.AlignmentFlag.AlignCenter,
                    icon_mode,
                    QIcon.State.On,
                )
                cursor_x += icon_size.width() + TAB_ICON_TEXT_GAP

            has_close = self._has_close_button(tab_index)
            reserved_right = TAB_HORIZONTAL_MARGIN + TAB_PADDING_RIGHT
            if has_close:
                reserved_right += TAB_CLOSE_BUTTON_SIZE + TAB_TEXT_CLOSE_GAP

            available_text_width = max(
                0, tab_rect.x() + tab_rect.width() - reserved_right - cursor_x
            )
            text_rect = QRect(
                cursor_x, tab_rect.y(), available_text_width, tab_rect.height()
            )
            full_text = self.tabText(tab_index)
            elide_mode = self.elideMode()
            if tab_rect.width() >= TAB_MAX_WIDTH and elide_mode == Qt.TextElideMode.ElideNone:
                elide_mode = Qt.TextElideMode.ElideRight

            display_text = (
                full_text
                if elide_mode == Qt.TextElideMode.ElideNone
                else self.fontMetrics().elidedText(
                    full_text,
                    elide_mode,
                    available_text_width,
                )
            )
            painter.setPen(self._resolve_text_color(option))
            painter.drawText(
                text_rect,
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                display_text,
            )
