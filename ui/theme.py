from PySide6.QtGui import QPalette, QColor, QFont, QFontDatabase
from PySide6.QtWidgets import QApplication, QToolTip
import os
import json

from utils.app_paths import get_session_file_path, get_settings_file_path
from ui.tooltip import install_global_tooltip


_WINDOW_BORDER_COLORS: dict[str, tuple[str, str]] = {
    "Light Blue": ("#7A9DB8", "#BCCBD6"),
    "Light Green": ("#7FA17F", "#C0CFC0"),
    "Grey (Default)": ("#9AA3AF", "#CBD2DA"),
}
_FONTS_LOADED = False


def _load_bundled_fonts() -> None:
    """Register bundled SIL OFL fonts (Inter, JetBrains Mono) from assets/fonts once."""
    global _FONTS_LOADED
    if _FONTS_LOADED:
        return
    fonts_dir = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets", "fonts"
    )
    if os.path.isdir(fonts_dir):
        for name in sorted(os.listdir(fonts_dir)):
            if name.lower().endswith((".ttf", ".otf")):
                QFontDatabase.addApplicationFont(os.path.join(fonts_dir, name))
    _FONTS_LOADED = True


def get_window_border_color(theme_name: str | None, is_active: bool) -> str:
    """Return the 1px outer window border color for the given theme and focus state."""
    active_color, inactive_color = _WINDOW_BORDER_COLORS.get(
        theme_name or "Grey (Default)",
        _WINDOW_BORDER_COLORS["Grey (Default)"],
    )
    return active_color if is_active else inactive_color


def get_saved_theme():
    """Reads the saved theme from settings/settings.json (falling back to session_state.json)."""
    for candidate in (get_settings_file_path(), get_session_file_path()):
        try:
            if os.path.exists(candidate):
                with open(candidate, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if "theme" in data:
                        return data.get("theme", "Grey (Default)")
        except Exception:
            pass
    return "Grey (Default)"

def _resolve_font_family(candidates: tuple[str, ...]) -> str:
    """Return the first installed font family from *candidates*, falling back to 'Segoe UI'."""
    installed = set(QFontDatabase.families())
    for family in candidates:
        if family in installed:
            return family
    return "Segoe UI"


def setup_theme(app: QApplication, theme_name=None):
    """
    Applies the global theme, palette, and enforces the 'Fusion' style
    to ensure consistent rendering across Windows 10, Windows 11, and other OSes.
    """
    app.setStyle("Fusion")
    _load_bundled_fonts()
    ui_font = _resolve_font_family(("Inter", "Segoe UI Variable", "Segoe UI"))
    sidebar_font = _resolve_font_family(("Inter", "Segoe UI Variable", "Segoe UI"))
    mono_font = _resolve_font_family(("JetBrains Mono", "Cascadia Code", "Consolas"))
    base_font = QFont(ui_font, 9)
    base_font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    base_font.setStyleStrategy(QFont.StyleStrategy.PreferQuality)
    app.setFont(base_font)
    
    if theme_name is None:
        theme_name = get_saved_theme()

    palette = QPalette()
    
    if theme_name == "Light Blue":
        window_bg = "#E1EAEE"  # Subtle Light Blue
        alt_bg = "#F2F7FA"
        highlight = "#007acc"
    elif theme_name == "Light Green":
        window_bg = "#E6ECE6"  # Subtle Light Green
        alt_bg = "#F4F8F4"
        highlight = "#28a745"
    else:
        # Default / Grey
        window_bg = "#ECEFF3"
        alt_bg = "#F7F8FA"
        highlight = "#8E959E"

    palette.setColor(QPalette.ColorRole.Window, QColor(window_bg))
    palette.setColor(QPalette.ColorRole.WindowText, QColor("#1f2937"))
    palette.setColor(QPalette.ColorRole.Base, QColor("#ffffff"))
    palette.setColor(QPalette.ColorRole.AlternateBase, QColor(alt_bg))
    palette.setColor(QPalette.ColorRole.Text, QColor("#1f2937"))
    palette.setColor(QPalette.ColorRole.Button, QColor(window_bg))
    palette.setColor(QPalette.ColorRole.ButtonText, QColor("#1f2937"))
    palette.setColor(QPalette.ColorRole.Highlight, QColor(highlight))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor("#ffffff"))
    palette.setColor(QPalette.ColorRole.ToolTipBase, QColor("#ffffff"))
    palette.setColor(QPalette.ColorRole.ToolTipText, QColor("#1f2937"))
    palette.setColor(QPalette.ColorRole.PlaceholderText, QColor("#9CA3AF"))
        
    app.setPalette(palette)
    QToolTip.setPalette(palette)
    
    # Load global application stylesheet
    style_path = os.path.join(os.path.dirname(__file__), "style.qss")
    if os.path.exists(style_path):
        with open(style_path, "r", encoding="utf-8") as f:
            qss = f.read()

        # Resolve font-family lists to a single installed family so Qt on Windows 10
        # does not mis-resolve missing fonts (Inter / Segoe UI Variable) to a symbol font.
        qss = qss.replace(
            'font-family: "Inter", "Segoe UI Variable", "Segoe UI", sans-serif;',
            f'font-family: "{sidebar_font}", sans-serif;',
        )
        qss = qss.replace(
            'font-family: "Segoe UI Variable", "Segoe UI", sans-serif;',
            f'font-family: "{ui_font}", sans-serif;',
        )
        qss = qss.replace(
            'font-family: "Segoe UI Variable", "Segoe UI", -apple-system, BlinkMacSystemFont, sans-serif;',
            f'font-family: "{ui_font}", sans-serif;',
        )
        qss = qss.replace(
            "font-family: Consolas, monospace;",
            f'font-family: "{mono_font}", Consolas, monospace;',
        )
        qss = qss.replace(
            "font-family: 'Consolas', monospace;",
            f'font-family: "{mono_font}", Consolas, monospace;',
        )
            
        if theme_name == "Light Blue":
            qss = qss.replace("#9FA6AF", "#859FB3")
            qss = qss.replace("#8B929B", "#748C9E")
            qss = qss.replace("#8E959E", "#6E93B0")
        elif theme_name == "Light Green":
            qss = qss.replace("#9FA6AF", "#95B395")
            qss = qss.replace("#8B929B", "#839E83")
            qss = qss.replace("#8E959E", "#7EB07E")
            
        # Resolve relative url(assets/...) paths to absolute forward-slash paths so QSS
        # icons (chevrons, scrollbars, close, checkboxes) work regardless of working dir.
        assets_dir = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets"
        ).replace("\\", "/")
        qss = qss.replace("url(assets/", f"url({assets_dir}/")

        app.setStyleSheet(qss)

    install_global_tooltip(app)

