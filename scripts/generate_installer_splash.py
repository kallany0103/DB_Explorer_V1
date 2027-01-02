"""Generate the dark DataGrip-style Velopack installer splash PNG and multi-res ICO.

Reads APP_NAME, APP_SUBTITLE, and APP_VERSION from app_info.py so the splash
stays in sync with every release.
"""

from __future__ import annotations

import argparse
import pathlib
import sys

from PIL import Image
from PySide6.QtCore import QPointF
from PySide6.QtCore import QRectF
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtGui import QFont
from PySide6.QtGui import QImage
from PySide6.QtGui import QLinearGradient
from PySide6.QtGui import QPainter
from PySide6.QtGui import QPen
from PySide6.QtGui import QRadialGradient
from PySide6.QtWidgets import QApplication

_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from app_info import APP_NAME  # noqa: E402
from app_info import APP_SUBTITLE  # noqa: E402
from app_info import APP_VERSION  # noqa: E402

_WIDTH = 600
_HEIGHT = 360
_STATUS_TEXT = "Installing and preparing your workspace..."
_ICON_PNG = _ROOT / "assets" / "app_icon.png"
_ICO_SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)


def generate_multi_res_ico(output_path: pathlib.Path) -> pathlib.Path:
    """Generate a crisp multi-resolution Windows .ico directly from app_icon.png."""
    base = Image.open(_ICON_PNG).convert("RGBA")
    largest_size = max(_ICO_SIZES)
    largest = base.resize((largest_size, largest_size), Image.Resampling.LANCZOS)
    append_images = [
        base.resize((s, s), Image.Resampling.LANCZOS)
        for s in _ICO_SIZES
        if s != largest_size
    ]
    output_path.parent.mkdir(parents=True, exist_ok=True)
    largest.save(
        output_path,
        format="ICO",
        sizes=[(s, s) for s in _ICO_SIZES],
        append_images=append_images,
    )
    return output_path


def paint_dark_ide_backdrop(painter: QPainter, w: float, h: float) -> None:
    """Paint the shared dark DataGrip-inspired slate backdrop and node-mesh art."""
    # Deep obsidian-slate gradient base
    bg = QLinearGradient(0, 0, w, h)
    bg.setColorAt(0.0, QColor("#0B1120"))
    bg.setColorAt(0.55, QColor("#0F172A"))
    bg.setColorAt(1.0, QColor("#111827"))
    painter.fillRect(QRectF(0, 0, w, h), bg)

    # Ambient cyan glow behind left brand mark
    glow_left = QRadialGradient(QPointF(88, 92), 180)
    glow_left.setColorAt(0.0, QColor(56, 189, 248, 42))
    glow_left.setColorAt(1.0, QColor(56, 189, 248, 0))
    painter.fillRect(QRectF(0, 0, w, h), glow_left)

    # Ambient indigo glow on right data-plane art
    glow_right = QRadialGradient(QPointF(w - 110, 150), 220)
    glow_right.setColorAt(0.0, QColor(129, 140, 248, 52))
    glow_right.setColorAt(0.55, QColor(52, 211, 153, 18))
    glow_right.setColorAt(1.0, QColor(15, 23, 42, 0))
    painter.fillRect(QRectF(0, 0, w, h), glow_right)

    # Subtle architectural dot grid on right side
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(148, 163, 184, 24))
    for gx in range(int(w * 0.52), int(w) - 16, 22):
        for gy in range(28, int(h) - 28, 22):
            painter.drawEllipse(QPointF(gx, gy), 1.2, 1.2)

    # Geometric connected-node artwork echoing the Sample 2 app mark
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

    # Subtle concentric rings on right artwork for DataGrip-like depth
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

    # Subtle top luminous hairline
    top_line = QLinearGradient(0, 0, w, 0)
    top_line.setColorAt(0.0, QColor("#38BDF8"))
    top_line.setColorAt(0.5, QColor("#818CF8"))
    top_line.setColorAt(1.0, QColor("#34D399"))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(top_line)
    painter.drawRect(QRectF(0, 0, w, 2.5))


def generate_splash_png(output_path: pathlib.Path) -> pathlib.Path:
    """Generate the dark DataGrip-style 32-bit PNG splash for Velopack."""
    img = QImage(_WIDTH, _HEIGHT, QImage.Format.Format_ARGB32)
    img.fill(QColor("#0B1120"))

    painter = QPainter(img)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

    paint_dark_ide_backdrop(painter, _WIDTH, _HEIGHT)

    # Left-aligned brand icon
    if _ICON_PNG.exists():
        icon_img = QImage(str(_ICON_PNG)).scaled(
            62,
            62,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        painter.drawImage(42, 56, icon_img)

    # Brand title
    painter.setPen(QColor("#F8FAFC"))
    title_font = QFont("Segoe UI Variable", 20)
    title_font.setWeight(QFont.Weight.Normal)
    title_font.setHintingPreference(QFont.HintingPreference.PreferFullHinting)
    painter.setFont(title_font)
    painter.drawText(QRectF(42, 138, 340, 38), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, APP_NAME)

    # Product descriptor
    painter.setPen(QColor("#94A3B8"))
    desc_font = QFont("Segoe UI Variable", 10)
    desc_font.setHintingPreference(QFont.HintingPreference.PreferFullHinting)
    painter.setFont(desc_font)
    painter.drawText(QRectF(42, 178, 320, 22), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, APP_SUBTITLE)

    # Status line
    painter.setPen(QColor("#CBD5E1"))
    status_font = QFont("Segoe UI Variable", 9)
    status_font.setHintingPreference(QFont.HintingPreference.PreferFullHinting)
    painter.setFont(status_font)
    painter.drawText(
        QRectF(42, 266, 360, 22),
        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
        _STATUS_TEXT,
    )

    # Crisp version and publisher footer
    painter.setPen(QColor("#64748B"))
    foot_font = QFont("Segoe UI Variable", 8.5)
    foot_font.setHintingPreference(QFont.HintingPreference.PreferFullHinting)
    painter.setFont(foot_font)
    painter.drawText(
        QRectF(42, 294, 360, 20),
        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
        f"v{APP_VERSION}  \u00b7  Datafluent BD",
    )

    # Subtle 1px slate outer border
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(QColor("#1E293B"), 1))
    painter.drawRect(QRectF(0.5, 0.5, _WIDTH - 1, _HEIGHT - 1))

    painter.end()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(str(output_path), "PNG")
    return output_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate installer splash PNG and optional multi-res ICO.")
    parser.add_argument(
        "--output-dir",
        type=pathlib.Path,
        default=_ROOT / "assets",
        help="Directory to write generated assets (defaults to assets/).",
    )
    parser.add_argument(
        "--splash-only",
        action="store_true",
        help="Generate only installer_splash.png without overwriting app_icon.ico.",
    )
    args = parser.parse_args()

    app = QApplication.instance() or QApplication([])
    del app

    output_dir = args.output_dir.resolve()
    if not args.splash_only:
        ico_out = generate_multi_res_ico(output_dir / "app_icon.ico")
        print(f"Generated {ico_out} ({ico_out.stat().st_size} bytes, sizes={_ICO_SIZES})")
    splash_out = generate_splash_png(output_dir / "installer_splash.png")
    print(f"Generated {splash_out} (v{APP_VERSION}, {splash_out.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
