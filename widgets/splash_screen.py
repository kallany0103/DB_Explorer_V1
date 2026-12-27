import pathlib
from typing import Callable

from PySide6.QtCore import QEasingCurve
from PySide6.QtCore import QPoint
from PySide6.QtCore import QPointF
from PySide6.QtCore import QPropertyAnimation
from PySide6.QtCore import QRectF
from PySide6.QtCore import Qt
from PySide6.QtCore import QTimer
from PySide6.QtGui import QColor
from PySide6.QtGui import QImage
from PySide6.QtGui import QLinearGradient
from PySide6.QtGui import QMouseEvent
from PySide6.QtGui import QPainter
from PySide6.QtGui import QPainterPath
from PySide6.QtGui import QPen
from PySide6.QtGui import QRadialGradient
from PySide6.QtWidgets import QDialog
from PySide6.QtWidgets import QLabel
from PySide6.QtWidgets import QVBoxLayout

from app_info import APP_NAME
from app_info import APP_SUBTITLE
from app_info import APP_VERSION

_CARD_W = 600
_CARD_H = 360
_BAR_H = 3.0


def _paint_dark_ide_backdrop(painter: QPainter, w: float, h: float) -> None:
    """Paint the dark DataGrip-inspired slate backdrop and node-mesh motif."""
    bg = QLinearGradient(0, 0, w, h)
    bg.setColorAt(0.0, QColor("#0B1120"))
    bg.setColorAt(0.55, QColor("#0F172A"))
    bg.setColorAt(1.0, QColor("#111827"))
    painter.fillRect(QRectF(0, 0, w, h), bg)

    glow_left = QRadialGradient(QPointF(88, 92), 180)
    glow_left.setColorAt(0.0, QColor(56, 189, 248, 42))
    glow_left.setColorAt(1.0, QColor(56, 189, 248, 0))
    painter.fillRect(QRectF(0, 0, w, h), glow_left)

    glow_right = QRadialGradient(QPointF(w - 110, 150), 220)
    glow_right.setColorAt(0.0, QColor(129, 140, 248, 52))
    glow_right.setColorAt(0.55, QColor(52, 211, 153, 18))
    glow_right.setColorAt(1.0, QColor(15, 23, 42, 0))
    painter.fillRect(QRectF(0, 0, w, h), glow_right)

    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(148, 163, 184, 24))
    for gx in range(int(w * 0.52), int(w) - 16, 22):
        for gy in range(28, int(h) - 28, 22):
            painter.drawEllipse(QPointF(gx, gy), 1.2, 1.2)

    nodes = (
        (w - 180, 92, 9.0, QColor(56, 189, 248, 200)),
        (w - 78, 118, 11.0, QColor(129, 140, 248, 210)),
        (w - 148, 214, 10.0, QColor(52, 211, 153, 200)),
        (w - 58, 242, 8.0, QColor(251, 113, 133, 195)),
    )
    edges = ((0, 1), (0, 2), (1, 2), (1, 3), (2, 3))
    painter.setPen(QPen(QColor(56, 189, 248, 58), 1.6))
    for a, b in edges:
        painter.drawLine(QPointF(nodes[a][0], nodes[a][1]), QPointF(nodes[b][0], nodes[b][1]))

    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(QColor(148, 163, 184, 24), 1.0))
    painter.drawEllipse(QPointF(w - 122, 166), 88, 88)
    painter.setPen(QPen(QColor(148, 163, 184, 16), 1.0))
    painter.drawEllipse(QPointF(w - 122, 166), 126, 126)

    for nx, ny, nr, color in nodes:
        halo = QRadialGradient(QPointF(nx, ny), nr * 2.8)
        halo.setColorAt(0.0, QColor(color.red(), color.green(), color.blue(), 85))
        halo.setColorAt(1.0, QColor(color.red(), color.green(), color.blue(), 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(halo)
        painter.drawEllipse(QPointF(nx, ny), nr * 2.8, nr * 2.8)
        painter.setBrush(color)
        painter.drawEllipse(QPointF(nx, ny), nr, nr)
        painter.setBrush(QColor(255, 255, 255, 210))
        painter.drawEllipse(QPointF(nx, ny), nr * 0.34, nr * 0.34)

    top_line = QLinearGradient(0, 0, w, 0)
    top_line.setColorAt(0.0, QColor("#38BDF8"))
    top_line.setColorAt(0.5, QColor("#818CF8"))
    top_line.setColorAt(1.0, QColor("#34D399"))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(top_line)
    painter.drawRect(QRectF(0, 0, w, 2.5))


class SplashScreen(QDialog):
    """Dark DataGrip-style startup splash card matching the Sample 2 installer."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("splashCard")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedSize(_CARD_W, _CARD_H)
        self._drag_offset: QPoint | None = None

        self._current_progress: float = 0.0
        self._target_progress: float = 0.0

        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(16)
        self._anim_timer.timeout.connect(self._step_animation)
        self._anim_timer.start()

        self._fade_anim: QPropertyAnimation | None = None

        icon_path = pathlib.Path(__file__).parent.parent / "assets" / "app_icon.png"
        self._icon_img: QImage | None = None
        if icon_path.exists():
            self._icon_img = QImage(str(icon_path)).scaled(
                62,
                62,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(42, 138, 220, 44)
        layout.setSpacing(0)

        title_label = QLabel(APP_NAME)
        title_label.setObjectName("splashTitle")
        title_label.setStyleSheet(
            "QLabel#splashTitle { color: #F8FAFC; font-size: 20pt; font-weight: 400; }"
        )
        layout.addWidget(title_label)
        layout.addSpacing(4)

        subtitle_label = QLabel(APP_SUBTITLE)
        subtitle_label.setObjectName("splashSubtitle")
        subtitle_label.setStyleSheet(
            "QLabel#splashSubtitle { color: #94A3B8; font-size: 10pt; font-weight: 400; }"
        )
        layout.addWidget(subtitle_label)

        layout.addStretch()

        self.status_label = QLabel("Starting up...")
        self.status_label.setObjectName("splashStatus")
        self.status_label.setStyleSheet(
            "QLabel#splashStatus { color: #CBD5E1; font-size: 9pt; font-weight: 400; }"
        )
        layout.addWidget(self.status_label)
        layout.addSpacing(4)

        footer_label = QLabel(f"v{APP_VERSION}  \u00b7  Datafluent BD")
        footer_label.setObjectName("splashFooter")
        footer_label.setStyleSheet(
            "QLabel#splashFooter { color: #64748B; font-size: 8.5pt; font-weight: 400; }"
        )
        layout.addWidget(footer_label)

    # ── Animation Step 

    def _step_animation(self) -> None:
        if self._current_progress < self._target_progress:
            diff = self._target_progress - self._current_progress
            step = max(0.4, diff * 0.15)
            self._current_progress = min(self._target_progress, self._current_progress + step)
            self.update()
        elif self._current_progress > self._target_progress:
            self._current_progress = self._target_progress
            self.update()

    # ── Drawing 

    def paintEvent(self, event) -> None:
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        w, h = float(self.width()), float(self.height())
        path = QPainterPath()
        path.addRoundedRect(QRectF(0.5, 0.5, w - 1, h - 1), 14.0, 14.0)
        painter.setClipPath(path)

        _paint_dark_ide_backdrop(painter, w, h)

        if self._icon_img is not None:
            painter.drawImage(42, 56, self._icon_img)

        # Gradient progress bar along the bottom inside rounded clip
        bar_y = h - _BAR_H
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(30, 41, 59, 220))
        painter.drawRect(QRectF(0, bar_y, w, _BAR_H))

        filled_w = w * (self._current_progress / 100.0)
        if filled_w > 0:
            grad = QLinearGradient(0, bar_y, w, bar_y)
            grad.setColorAt(0.0, QColor("#38BDF8"))
            grad.setColorAt(0.55, QColor("#818CF8"))
            grad.setColorAt(1.0, QColor("#34D399"))
            painter.setBrush(grad)
            painter.drawRect(QRectF(0, bar_y, filled_w, _BAR_H))

        # Crisp subtle border
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor("#334155"), 1.0))
        painter.drawPath(path)

    # ── Public API 

    def set_status(self, message: str) -> None:
        self.status_label.setText(message)

    def set_progress(self, value: int | float) -> None:
        self._target_progress = max(0.0, min(100.0, float(value)))
        if not self._anim_timer.isActive():
            self._anim_timer.start()

    def advance(self, message: str, value: int | float) -> None:
        self.set_status(message)
        self.set_progress(value)

    def fade_close(
        self,
        on_finished: Callable[[], None] | None = None,
        duration: int = 200,
    ) -> None:
        """Smoothly fades out the splash window before closing."""
        self._anim_timer.stop()
        self._fade_anim = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade_anim.setDuration(duration)
        self._fade_anim.setStartValue(1.0)
        self._fade_anim.setEndValue(0.0)
        self._fade_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        def _on_anim_finished() -> None:
            self.close()
            if on_finished is not None:
                on_finished()

        self._fade_anim.finished.connect(_on_anim_finished)
        self._fade_anim.start()

    # ── Drag support 

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_offset)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._drag_offset = None
        super().mouseReleaseEvent(event)
