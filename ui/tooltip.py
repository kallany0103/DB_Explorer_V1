"""Global modern tooltip component — single source of truth for app tooltips."""

from __future__ import annotations

import re

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, Qt
from PySide6.QtGui import QColor, QGuiApplication
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFrame,
    QGraphicsDropShadowEffect,
    QGraphicsView,
    QHBoxLayout,
    QLabel,
    QMenu,
    QTabBar,
    QToolTip,
    QWidget,
)

# ---------------------------------------------------------------------------
# Design tokens — edit here to restyle tooltips across the entire app
# ---------------------------------------------------------------------------
TOOLTIP_BACKGROUND = "#FFFFFF"
TOOLTIP_BORDER_COLOR = "#D1D5DB"
TOOLTIP_BORDER_WIDTH = 1
TOOLTIP_BORDER_RADIUS = 6
TOOLTIP_TEXT_COLOR = "#1F2937"
TOOLTIP_SHORTCUT_COLOR = "#6B7280"
TOOLTIP_FONT_SIZE_PT = 9
TOOLTIP_PADDING_HORIZONTAL = 10
TOOLTIP_PADDING_VERTICAL = 5
TOOLTIP_SHORTCUT_GAP = 8
TOOLTIP_MAX_WIDTH = 380

TOOLTIP_SHADOW_BLUR_RADIUS = 14
TOOLTIP_SHADOW_OFFSET_X = 0
TOOLTIP_SHADOW_OFFSET_Y = 3
TOOLTIP_SHADOW_COLOR = QColor(15, 23, 42, 34)
TOOLTIP_SHADOW_MARGIN = 18

TOOLTIP_CURSOR_OFFSET_X = 12
TOOLTIP_CURSOR_OFFSET_Y = 18
TOOLTIP_SCREEN_EDGE_MARGIN = 8

_HTML_TAG_PATTERN = re.compile(r"<[a-zA-Z][^>]*>")
_TRAILING_SHORTCUT_PATTERN = re.compile(r"^(.*?)\s+\(([^()]+)\)\s*$")
_SHORTCUT_TOKEN_PATTERN = re.compile(
    r"\b(Ctrl|Alt|Shift|Cmd|Meta|Esc|Escape|Enter|Return|Tab|Space|Del|Delete|"
    r"Backspace|Home|End|PgUp|PgDn|NumPad|F(?:[1-9]|1[0-2]))\b",
    re.IGNORECASE,
)

_ACTIVE_TOOLTIP: ModernToolTip | None = None
_ACTIVE_FILTER: GlobalTooltipFilter | None = None


def _is_shortcut_text(candidate: str) -> bool:
    """Return True if *candidate* looks like a keyboard shortcut specification."""
    return bool(_SHORTCUT_TOKEN_PATTERN.search(candidate))


def split_tooltip_shortcut(text: str) -> tuple[str, str]:
    """Split trailing ``(Shortcut)`` suffix into ``(label, shortcut)``.

    Rich-text HTML strings and multi-line tooltips are returned unchanged with
    an empty shortcut string.
    """
    if not text or "\n" in text or _HTML_TAG_PATTERN.search(text):
        return text, ""

    match = _TRAILING_SHORTCUT_PATTERN.match(text)
    if not match:
        return text, ""

    label_text = match.group(1).strip()
    shortcut_text = match.group(2).strip()
    if not label_text or not _is_shortcut_text(shortcut_text):
        return text, ""

    return label_text, shortcut_text


def _build_tooltip_stylesheet(font_family: str) -> str:
    """Build the scoped stylesheet for the global tooltip card."""
    family_css = f'"{font_family}", ' if font_family else ""
    return f"""
        QFrame#appTooltipCard {{
            background-color: {TOOLTIP_BACKGROUND};
            border: {TOOLTIP_BORDER_WIDTH}px solid {TOOLTIP_BORDER_COLOR};
            border-radius: {TOOLTIP_BORDER_RADIUS}px;
        }}
        QLabel#appTooltipLabel {{
            color: {TOOLTIP_TEXT_COLOR};
            background: transparent;
            border: none;
            font-family: {family_css}sans-serif;
            font-size: {TOOLTIP_FONT_SIZE_PT}pt;
            font-weight: 400;
        }}
        QLabel#appTooltipShortcut {{
            color: {TOOLTIP_SHORTCUT_COLOR};
            background: transparent;
            border: none;
            font-family: {family_css}sans-serif;
            font-size: {TOOLTIP_FONT_SIZE_PT}pt;
            font-weight: 400;
        }}
    """


class ModernToolTip(QWidget):
    """Frameless rounded tooltip window with a soft ambient drop shadow."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("appTooltipWindow")
        self.setWindowFlags(
            Qt.WindowType.ToolTip
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        outer_layout = QHBoxLayout(self)
        outer_layout.setContentsMargins(
            TOOLTIP_SHADOW_MARGIN,
            TOOLTIP_SHADOW_MARGIN,
            TOOLTIP_SHADOW_MARGIN,
            TOOLTIP_SHADOW_MARGIN,
        )

        self._card = QFrame(self)
        self._card.setObjectName("appTooltipCard")

        shadow = QGraphicsDropShadowEffect(self._card)
        shadow.setBlurRadius(TOOLTIP_SHADOW_BLUR_RADIUS)
        shadow.setOffset(TOOLTIP_SHADOW_OFFSET_X, TOOLTIP_SHADOW_OFFSET_Y)
        shadow.setColor(TOOLTIP_SHADOW_COLOR)
        self._card.setGraphicsEffect(shadow)

        card_layout = QHBoxLayout(self._card)
        card_layout.setContentsMargins(
            TOOLTIP_PADDING_HORIZONTAL,
            TOOLTIP_PADDING_VERTICAL,
            TOOLTIP_PADDING_HORIZONTAL,
            TOOLTIP_PADDING_VERTICAL,
        )
        card_layout.setSpacing(TOOLTIP_SHORTCUT_GAP)

        self._text_label = QLabel(self._card)
        self._text_label.setObjectName("appTooltipLabel")
        self._text_label.setWordWrap(False)
        self._text_label.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)

        self._shortcut_label = QLabel(self._card)
        self._shortcut_label.setObjectName("appTooltipShortcut")
        self._shortcut_label.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        self._shortcut_label.hide()

        card_layout.addWidget(self._text_label)
        card_layout.addWidget(self._shortcut_label)
        outer_layout.addWidget(self._card)

        self.refresh_style()

    def refresh_style(self) -> None:
        """Apply the single-source tooltip stylesheet using the active app font."""
        app = QApplication.instance()
        font_family = app.font().family() if app is not None else ""
        self.setStyleSheet(_build_tooltip_stylesheet(font_family))

    def show_at(self, global_pos: QPoint, text: str) -> None:
        """Update content, clamp to screen bounds, and display at *global_pos*."""
        if not text:
            self.hide()
            return

        self.refresh_style()
        is_html = bool(_HTML_TAG_PATTERN.search(text))
        if is_html:
            self._text_label.setTextFormat(Qt.TextFormat.RichText)
            self._text_label.setText(text)
            self._shortcut_label.clear()
            self._shortcut_label.hide()
        else:
            label_text, shortcut_text = split_tooltip_shortcut(text)
            self._text_label.setTextFormat(Qt.TextFormat.PlainText)
            self._text_label.setText(label_text)
            if shortcut_text:
                self._shortcut_label.setText(shortcut_text)
                self._shortcut_label.show()
            else:
                self._shortcut_label.clear()
                self._shortcut_label.hide()

        # Fit tightly on one line unless content exceeds TOOLTIP_MAX_WIDTH.
        self._text_label.setWordWrap(False)
        self._text_label.setMaximumWidth(TOOLTIP_MAX_WIDTH)
        self.layout().activate()
        natural_width = self._text_label.sizeHint().width()
        if natural_width >= TOOLTIP_MAX_WIDTH:
            self._text_label.setWordWrap(True)
        else:
            self._text_label.setMaximumWidth(16777215)

        self._card.adjustSize()
        self.adjustSize()

        target_pos = self._compute_clamped_position(global_pos)
        self.move(target_pos)
        if not self.isVisible():
            self.show()
        self.raise_()

    def _compute_clamped_position(self, anchor_pos: QPoint) -> QPoint:
        """Place the tooltip near *anchor_pos* while keeping the card on screen."""
        screen = QGuiApplication.screenAt(anchor_pos) or QGuiApplication.primaryScreen()
        screen_rect: QRect = (
            screen.availableGeometry()
            if screen is not None
            else QRect(0, 0, 1920, 1080)
        )

        # Shift left/up by SHADOW_MARGIN so the visible card edge aligns with offset.
        card_width = self._card.width()
        card_height = self._card.height()

        card_x = anchor_pos.x() + TOOLTIP_CURSOR_OFFSET_X
        card_y = anchor_pos.y() + TOOLTIP_CURSOR_OFFSET_Y

        max_x = screen_rect.right() - card_width - TOOLTIP_SCREEN_EDGE_MARGIN
        if card_x > max_x:
            card_x = max(screen_rect.left() + TOOLTIP_SCREEN_EDGE_MARGIN, max_x)

        if card_y + card_height + TOOLTIP_SCREEN_EDGE_MARGIN > screen_rect.bottom():
            above_y = anchor_pos.y() - card_height - 10
            if above_y >= screen_rect.top() + TOOLTIP_SCREEN_EDGE_MARGIN:
                card_y = above_y
            else:
                card_y = max(
                    screen_rect.top() + TOOLTIP_SCREEN_EDGE_MARGIN,
                    screen_rect.bottom() - card_height - TOOLTIP_SCREEN_EDGE_MARGIN,
                )

        return QPoint(
            card_x - TOOLTIP_SHADOW_MARGIN,
            card_y - TOOLTIP_SHADOW_MARGIN,
        )


def _get_tooltip_widget() -> ModernToolTip:
    """Return the singleton global tooltip window, creating it on first use."""
    global _ACTIVE_TOOLTIP
    if _ACTIVE_TOOLTIP is None:
        _ACTIVE_TOOLTIP = ModernToolTip()
    return _ACTIVE_TOOLTIP


def show_tooltip(global_pos: QPoint, text: str, parent: QWidget | None = None) -> None:
    """Display the global modern tooltip at *global_pos*."""
    del parent
    if not text:
        hide_tooltip()
        return
    QToolTip.hideText()
    _get_tooltip_widget().show_at(global_pos, text)


def hide_tooltip() -> None:
    """Hide the global modern tooltip if it is currently visible."""
    if _ACTIVE_TOOLTIP is not None and _ACTIVE_TOOLTIP.isVisible():
        _ACTIVE_TOOLTIP.hide()


def resolve_tooltip_text(watched: QObject, event: QEvent) -> str:
    """Extract the tooltip text for a widget, item view, tab bar, or menu event."""
    if not isinstance(watched, QWidget):
        return ""

    if isinstance(watched, QTabBar):
        tab_index = watched.tabAt(event.pos())
        if tab_index >= 0:
            return watched.tabToolTip(tab_index) or ""
        return watched.toolTip() or ""

    if isinstance(watched, QMenu):
        action = watched.actionAt(event.pos())
        if action is not None:
            tip = action.toolTip() or ""
            if tip and tip != action.text().replace("&", ""):
                return tip
        return watched.toolTip() or ""

    parent = watched.parent()
    if isinstance(parent, QAbstractItemView) and watched is parent.viewport():
        index = parent.indexAt(event.pos())
        if index.isValid():
            model = parent.model()
            if model is not None:
                role_text = model.data(index, Qt.ItemDataRole.ToolTipRole)
                if role_text:
                    return str(role_text)
        return ""

    if isinstance(parent, QGraphicsView) and watched is parent.viewport():
        item = parent.itemAt(event.pos())
        if item is not None:
            item_tip = item.toolTip()
            if item_tip:
                return item_tip
        return parent.toolTip() or ""

    return watched.toolTip() or ""


class GlobalTooltipFilter(QObject):
    """Application-level event filter that renders all tooltips via ModernToolTip."""

    _DISMISS_EVENTS = frozenset(
        {
            QEvent.Type.Leave,
            QEvent.Type.MouseButtonPress,
            QEvent.Type.MouseButtonDblClick,
            QEvent.Type.Wheel,
            QEvent.Type.KeyPress,
            QEvent.Type.FocusOut,
            QEvent.Type.Hide,
            QEvent.Type.ApplicationDeactivate,
            QEvent.Type.WindowDeactivate,
        }
    )

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        event_type = event.type()

        if event_type in self._DISMISS_EVENTS:
            hide_tooltip()
            return False

        if event_type == QEvent.Type.ToolTip:
            tooltip_text = resolve_tooltip_text(watched, event)
            if tooltip_text:
                show_tooltip(event.globalPos(), tooltip_text)
                event.accept()
                return True
            hide_tooltip()
            return False

        return False


def install_global_tooltip(app: QApplication) -> GlobalTooltipFilter:
    """Install the single global tooltip event filter on *app* (idempotent)."""
    global _ACTIVE_FILTER
    if _ACTIVE_FILTER is None:
        _ACTIVE_FILTER = GlobalTooltipFilter(app)
        app.installEventFilter(_ACTIVE_FILTER)
    elif _ACTIVE_TOOLTIP is not None:
        _ACTIVE_TOOLTIP.refresh_style()
    return _ACTIVE_FILTER
