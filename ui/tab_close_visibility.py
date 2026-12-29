"""Event filter to show tab close buttons only on the active or hovered tab."""

from PySide6.QtCore import QEvent, QObject
from PySide6.QtWidgets import QGraphicsOpacityEffect, QTabBar, QTabWidget


class TabCloseVisibilityFilter(QObject):
    """Hides inactive tab close buttons without shifting tab layout."""

    def __init__(self, tab_widget: QTabWidget) -> None:
        super().__init__(tab_widget)
        self._tab_widget = tab_widget
        self._tab_bar = tab_widget.tabBar()
        self._hovered_index = -1

        self._tab_bar.setMouseTracking(True)
        self._tab_bar.installEventFilter(self)
        self._tab_widget.currentChanged.connect(self.refresh)
        self.refresh()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self._tab_bar:
            event_type = event.type()
            if event_type == QEvent.Type.MouseMove:
                hovered_index = self._tab_bar.tabAt(event.position().toPoint())
                if hovered_index != self._hovered_index:
                    self._hovered_index = hovered_index
                    self.refresh()
            elif event_type == QEvent.Type.Leave:
                if self._hovered_index != -1:
                    self._hovered_index = -1
                    self.refresh()
            elif event_type in (
                QEvent.Type.LayoutRequest,
                QEvent.Type.Resize,
                QEvent.Type.Show,
            ):
                self.refresh()
        return super().eventFilter(watched, event)

    def refresh(self) -> None:
        """Apply opacity 1.0 to active/hovered tab close buttons, 0.0 to others."""
        current_index = self._tab_widget.currentIndex()
        for tab_index in range(self._tab_bar.count()):
            close_button = self._tab_bar.tabButton(
                tab_index, QTabBar.ButtonPosition.RightSide
            )
            if close_button is None:
                continue
            opacity_effect = close_button.graphicsEffect()
            if not isinstance(opacity_effect, QGraphicsOpacityEffect):
                opacity_effect = QGraphicsOpacityEffect(close_button)
                close_button.setGraphicsEffect(opacity_effect)
            is_visible = (
                tab_index == current_index or tab_index == self._hovered_index
            )
            opacity_effect.setOpacity(1.0 if is_visible else 0.0)
