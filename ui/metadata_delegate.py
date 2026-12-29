"""Reusable tree delegate for muted inline metadata and borderless folder counts.

Splits trailing parenthetical suffixes cleanly without changing data models,
row heights, or panel borders:
  - Numeric counts:  "Unified Views (1)"    -> "Unified Views"  + muted "1"
  - Aliases / types: "emp_id (NUMBER(10,0))" -> "emp_id"         + muted "(NUMBER(10,0))"
"""

from __future__ import annotations

from PySide6.QtCore import QRect
from PySide6.QtCore import QSize
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtGui import QFont
from PySide6.QtGui import QFontMetrics
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QApplication
from PySide6.QtWidgets import QStyle
from PySide6.QtWidgets import QStyledItemDelegate
from PySide6.QtWidgets import QStyleOptionViewItem

_PRIMARY_COLOR = QColor("#1E293B")
_ROOT_COLOR = QColor("#0F172A")
_LEAF_COLOR = QColor("#334155")
_MUTED_COLOR = QColor("#6B7280")
_COUNT_GAP_PX = 7
_META_GAP_PX = 6


def split_display_metadata(text: str) -> tuple[str, str, bool]:
    """Split a trailing balanced parenthetical suffix (plus optional badges) from *text*.

    Returns ``(primary, secondary, is_count)`` where ``is_count`` is True when
    the trailing parentheses contain only ASCII digits (e.g. ``"(21)"``).
    Trailing bracketed flags such as ``"[PK] [NOT NULL]"`` stay with the
    parenthetical metadata so column labels render consistently.
    """
    stripped = text.rstrip()
    paren_end = len(stripped)
    while paren_end > 0 and stripped[paren_end - 1] == "]":
        bracket_open = stripped.rfind("[", 0, paren_end)
        if bracket_open <= 0:
            break
        paren_end = len(stripped[:bracket_open].rstrip())

    if paren_end == 0 or stripped[paren_end - 1] != ")":
        return text, "", False

    trailing_flags = stripped[paren_end:]
    depth = 0
    open_idx = -1
    for idx in range(paren_end - 1, -1, -1):
        ch = stripped[idx]
        if ch == ")":
            depth += 1
        elif ch == "(":
            depth -= 1
            if depth == 0:
                open_idx = idx
                break

    if open_idx <= 0:
        return text, "", False

    primary = stripped[:open_idx].rstrip()
    if not primary:
        return text, "", False

    inner = stripped[open_idx + 1 : paren_end - 1].strip()
    if not inner:
        return text, "", False

    if not trailing_flags and inner.isascii() and inner.isdigit():
        return primary, inner, True

    return primary, f"({inner}){trailing_flags}", False


class MetadataItemDelegate(QStyledItemDelegate):
    """Paints primary tree labels crisp dark slate with muted secondary metadata."""

    def __init__(self, parent=None, enable_hierarchy: bool = False) -> None:
        super().__init__(parent)
        self._enable_hierarchy = enable_hierarchy

    def _hierarchy_style(self, index, base_font: QFont) -> tuple[QFont, QColor]:
        font = QFont(base_font)
        if not self._enable_hierarchy:
            return font, _PRIMARY_COLOR

        parent = index.parent()
        if not parent.isValid():
            font.setWeight(QFont.Weight.Medium)
            return font, _ROOT_COLOR

        font.setWeight(QFont.Weight.Normal)
        color = _PRIMARY_COLOR if not parent.parent().isValid() else _LEAF_COLOR
        return font, color

    @staticmethod
    def _muted_font(base_font: QFont) -> QFont:
        meta = QFont(base_font)
        pt = base_font.pointSizeF()
        meta.setPointSizeF(max(7.5, pt - 0.8) if pt > 0 else 8.0)
        meta.setWeight(QFont.Weight.Normal)
        return meta

    def sizeHint(self, option: QStyleOptionViewItem, index) -> QSize:
        base = super().sizeHint(option, index)
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        primary, secondary, is_count = split_display_metadata(text)
        if not secondary:
            return base

        fm_main = QFontMetrics(option.font)
        fm_meta = QFontMetrics(self._muted_font(option.font))
        gap = _COUNT_GAP_PX if is_count else _META_GAP_PX
        needed_text_w = fm_main.horizontalAdvance(primary) + gap + fm_meta.horizontalAdvance(secondary)
        full_w = fm_main.horizontalAdvance(text)
        extra = max(0, needed_text_w - full_w) + 6
        return QSize(base.width() + extra, base.height())

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        primary, secondary, is_count = split_display_metadata(text)
        if not secondary and not self._enable_hierarchy:
            super().paint(painter, option, index)
            return

        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        style = opt.widget.style() if opt.widget else QApplication.style()

        # Calculate the exact text rectangle before clearing text for Qt chrome painting.
        text_rect: QRect = style.subElementRect(QStyle.SubElement.SE_ItemViewItemText, opt, opt.widget)
        opt.text = ""
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)

        painter.save()
        painter.setClipRect(text_rect)

        main_font, default_color = self._hierarchy_style(index, opt.font)
        fg_role = index.data(Qt.ItemDataRole.ForegroundRole)
        primary_color = fg_role.color() if hasattr(fg_role, "color") else default_color
        if not isinstance(primary_color, QColor) or not primary_color.isValid():
            primary_color = default_color

        fm_main = QFontMetrics(main_font)
        meta_font = self._muted_font(main_font)
        gap = _COUNT_GAP_PX if is_count else _META_GAP_PX

        # Slight left margin matches QStyle default item text padding.
        x = text_rect.left() + 2
        flags = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter

        primary_w = fm_main.horizontalAdvance(primary)
        painter.setFont(main_font)
        painter.setPen(primary_color)
        painter.drawText(
            QRect(x, text_rect.top(), max(0, text_rect.right() - x), text_rect.height()),
            flags,
            primary,
        )

        if secondary:
            meta_x = x + primary_w + gap
            if meta_x < text_rect.right():
                painter.setFont(meta_font)
                painter.setPen(_MUTED_COLOR)
                painter.drawText(
                    QRect(meta_x, text_rect.top(), max(0, text_rect.right() - meta_x), text_rect.height()),
                    flags,
                    secondary,
                )

        painter.restore()
