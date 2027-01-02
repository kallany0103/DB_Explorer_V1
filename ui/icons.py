from __future__ import annotations

import os
from typing import Any, Optional, Union
from PySide6.QtCore import QByteArray, Qt
from PySide6.QtGui import QIcon, QPainter, QPalette, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication
import qtawesome as qta

from db import resource_path


# --- Semantic Palette Constants ---
COLOR_PRIMARY_BLUE = "#2563EB"    # Database roots, active connections
COLOR_AMBER = "#D97706"           # Schemas, namespaces, group folders
COLOR_EMERALD_GREEN = "#16A34A"   # Tables, Execute / Run, Commit
COLOR_TEAL = "#0D9488"            # Views, virtual data objects
COLOR_GOLD = "#EAB308"            # Primary Keys, highlights
COLOR_SLATE = "#64748B"           # Foreign Keys, columns, neutral meta
COLOR_INDIGO = "#6366F1"          # Indexes, query optimization
COLOR_PURPLE = "#8B5CF6"          # Routines, Functions, AI assistants
COLOR_CRIMSON = "#DC2626"         # Stop / Cancel, Rollback, Delete / Clear
COLOR_TEXT_NEUTRAL = "#475569"    # Default toolbar icon color (slate-600)
COLOR_TEXT_DARK = "#94A3B8"       # Dark mode toolbar icon color (slate-400)


class AppIcons:
    """Canonical catalog of application icon identifiers and default colors.

    Each entry is a tuple of (icon_identifier, optional_color).
    """

    # File & Worksheet Actions
    QUERY_TOOL = ("msc.file-code", None)
    OPEN_FILE = ("msc.folder-opened", None)
    SAVE = ("msc.save", None)
    EXECUTE = ("msc.play", COLOR_EMERALD_GREEN)
    EXECUTE_NEW_TAB = ("msc.run-all", COLOR_EMERALD_GREEN)
    CANCEL = ("msc.debug-stop", COLOR_CRIMSON)
    DESCRIBE_OBJECT = ("msc.inspect", None)
    QUICK_DESCRIBE = ("msc.eye", None)
    DESCRIBE_QUERY = ("msc.symbol-structure", None)
    EXPLAIN_AI = ("msc.robot", COLOR_PURPLE)
    AI_ASSISTANT = ("msc.robot", COLOR_PURPLE)
    OPTIMIZE_QUERY = ("msc.zap", COLOR_INDIGO)
    OPTIMIZE_BATCH = ("msc.list-tree", COLOR_INDIGO)
    FORMAT_SQL = ("msc.code", None)

    # Edit & Clipboard Actions
    UNDO = ("msc.discard", None)
    REDO = ("msc.redo", None)
    CUT = ("ph.scissors", None)
    COPY = ("msc.copy", None)
    PASTE = ("msc.clippy", None)
    SELECT_ALL = ("msc.selection", None)
    SEARCH = ("msc.search", None)
    FIND = SEARCH
    REPLACE = ("msc.replace", None)
    GOTO_LINE = ("msc.go-to-file", None)
    COMMENT = ("msc.comment", None)
    UNCOMMENT = ("msc.comment-unresolved", None)
    UPPERCASE = ("msc.case-sensitive", None)
    LOWERCASE = ("msc.whole-word", None)
    INITIAL_CAPS = ("msc.text-size", None)
    CLEAR_ALL = ("msc.trash", COLOR_CRIMSON)

    # Transaction Actions
    COMMIT = ("msc.check", COLOR_EMERALD_GREEN)
    ROLLBACK = ("ph.arrow-counter-clockwise", COLOR_CRIMSON)
    AUTOCOMMIT = ("msc.unlock", None)
    EXECUTING = ("ph.hourglass-medium", COLOR_AMBER)
    STATUS_EXECUTING = EXECUTING

    # Database & Schema Tree Objects
    NEW_CONNECTION = ("mdi6.database-plus-outline", None)
    ADD_CONNECTION = NEW_CONNECTION
    DATABASE = ("msc.database", COLOR_PRIMARY_BLUE)
    SCHEMA = ("msc.folder-library", COLOR_AMBER)
    TABLE = ("msc.table", COLOR_EMERALD_GREEN)
    VIEW = ("msc.eye", COLOR_TEAL)
    COLUMN = ("msc.symbol-variable", COLOR_SLATE)
    PRIMARY_KEY = ("msc.key", COLOR_GOLD)
    FOREIGN_KEY = ("msc.link", COLOR_SLATE)
    INDEX = ("msc.zap", COLOR_INDIGO)
    FUNCTION = ("msc.symbol-method", COLOR_PURPLE)
    REFRESH = ("msc.refresh", None)
    FILTER = ("msc.filter", None)
    SETTINGS = ("msc.gear", None)


_SVG_ICON_MAP: dict[str, str] = {
    "reset_tree": "assets/reset_tree.svg",
    "dashboard": "assets/dashboard.svg",
    "properties": "assets/properties.svg",
    "statistics": "assets/statistics.svg",
}


def _load_svg_icon(rel_path: str, color: str) -> QIcon:
    """Load an SVG icon from assets/ and tint its stroke to *color*."""
    abs_path = resource_path(rel_path)
    if not os.path.exists(abs_path):
        return QIcon()
    try:
        with open(abs_path, encoding="utf-8") as fh:
            svg_text = fh.read().replace("#4b5563", color)
        renderer = QSvgRenderer(QByteArray(svg_text.encode("utf-8")))
        if not renderer.isValid():
            return QIcon(abs_path)
        icon = QIcon()
        for size in (16, 24, 32):
            pixmap = QPixmap(size, size)
            pixmap.fill(Qt.GlobalColor.transparent)
            painter = QPainter(pixmap)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            renderer.render(painter)
            painter.end()
            icon.addPixmap(pixmap)
        return icon
    except Exception:
        return QIcon(abs_path)


_icon_cache: dict[tuple[str, str], QIcon] = {}

_FALLBACK_GLYPHS: dict[str, str] = {
    "msc.scissors": "ph.scissors",
    "ph.scissors": "mdi6.content-cut",
    "msc.selection": "msc.checklist",
}

_LEGACY_MAP: dict[str, str] = {
    # MDI to Codicon / Phosphor
    "mdi.pencil-outline": "msc.edit",
    "mdi.square-edit-outline": "msc.edit",
    "mdi.delete-outline": "msc.trash",
    "mdi.delete-sweep-outline": "msc.trash",
    "mdi.folder-plus-outline": "msc.new-folder",
    "mdi.folder-edit-outline": "msc.edit",
    "mdi.folder-remove-outline": "msc.trash",
    "mdi.file-plus-outline": "msc.new-file",
    "mdi.database-plus": "mdi6.database-plus-outline",
    "mdi.cloud-plus-outline": "msc.cloud",
    "mdi.database-search": "msc.file-code",
    "mdi.console": "msc.terminal",
    "mdi.magnify": "msc.search",
    "mdi.refresh": "msc.sync",
    "mdi.sync": "msc.sync",
    "mdi.arrow-collapse-all": "reset_tree",
    "mdi.database-cog": "msc.settings",
    "mdi.eye-plus": "msc.eye",
    "mdi.script-text-outline": "msc.file-code",
    "mdi.lightning-bolt": "msc.zap",
    "mdi.lightning-bolt-outline": "msc.zap",
    "mdi.connection": "msc.link",
    "mdi.plus-circle-outline": "msc.plus",
    "mdi.table": "msc.table",
    "mdi.table-column": "msc.symbol-variable",
    "mdi.key": "msc.key",
    "mdi.link-variant": "msc.link",
    "mdi.link-off": "msc.debug-disconnect",
    "mdi.star": "msc.star-full",
    "mdi.download": "msc.cloud-download",
    "mdi.chart-line": "msc.pulse",
    "mdi.text-box-outline": "msc.file-text",
    "mdi.clipboard-text-outline": "msc.checklist",
    "mdi.server-network": "msc.server",
    "mdi.account-group": "msc.organization",
    "mdi.domain": "msc.extensions",
    "mdi.database": "msc.database",
    "mdi.label-outline": "msc.tag",
    "mdi.card-text-outline": "msc.layout-sidebar-right",
    "mdi.format-line-style": "msc.dash",
    "mdi.transit-connection-variant": "msc.git-commit",
    "mdi.block-helper": "msc.circle-slash",
    "mdi.arrow-right": "msc.arrow-right",
    "mdi.arrow-left": "msc.arrow-left",
    "mdi.arrow-left-right": "msc.arrow-both",
    "mdi.minus": "msc.dash",
    "mdi.dots-horizontal": "ph.dots-three-outline",
    "mdi.dots-horizontal-circle-outline": "ph.dots-three",
    "mdi6.relation-one-to-one": "msc.arrow-both",
    "mdi6.relation-one-to-many": "msc.arrow-right",
    "mdi6.relation-many-to-one": "msc.arrow-left",
    "mdi6.relation-many-to-many": "msc.git-compare",
    "mdi6.minus": "msc.dash",
    # FA5 to Codicon / Phosphor
    "fa5s.search": "msc.search",
    "fa5s.search-plus": "msc.zoom-in",
    "fa5s.search-minus": "msc.zoom-out",
    "fa5s.expand-arrows-alt": "msc.screen-full",
    "fa5s.eye": "msc.eye",
    "fa5s.eye-slash": "msc.eye-closed",
    "fa5s.check-circle": "msc.check",
    "fa5s.check-square": "msc.check",
    "fa5.square": "ph.square",
    "fa5s.circle": "ph.circle",
    "fa5s.dot-circle": "ph.circles-three",
    "fa5s.circle-notch": "ph.circle-notch",
    "fa5s.times-circle": "msc.error",
    "fa5s.info-circle": "msc.info",
    "fa5s.exclamation-circle": "msc.warning",
    "fa5s.exclamation-triangle": "msc.warning",
    "fa5s.trash-alt": "msc.trash",
    "fa5s.question-circle": "msc.question",
    "fa5s.file-alt": "msc.file-text",
    "fa5s.file-pdf": "msc.file-pdf",
    "fa5s.file-export": "msc.cloud-download",
    "fa5s.file-code": "msc.file-code",
    "fa5s.folder-open": "msc.folder-opened",
    "fa5s.database": "msc.database",
    "fa5s.server": "msc.server",
    "fa5s.terminal": "msc.terminal",
    "fa5s.sliders-h": "msc.settings",
    "fa5s.sitemap": "msc.type-hierarchy",
    "fa5s.magic": "msc.sparkle",
    "fa5s.plus": "msc.plus",
    "fa5s.history": "msc.history",
    "fa5s.copy": "msc.copy",
    "fa5s.times": "msc.close",
    "fa5s.arrow-up": "msc.arrow-up",
    "fa5s.comment-dots": "msc.comment-discussion",
    "fa5s.undo": "msc.discard",
    "fa5s.redo": "msc.redo",
    "fa5s.save": "msc.save",
    "fa5s.code": "msc.code",
    "fa5s.key": "msc.key",
    "fa5s.columns": "msc.symbol-variable",
    "fa5s.table": "msc.table",
    "fa5s.layer-group": "msc.folder-library",
    "fa5s.tag": "msc.tag",
    "fa5s.edit": "msc.edit",
    "fa5s.stop": "msc.debug-stop",
    "fa5s.pause": "msc.debug-pause",
    "fa5s.play": "msc.play",
    "fa5s.chevron-right": "msc.chevron-right",
    "fa5s.chevron-down": "msc.chevron-down",
    "fa5s.chevron-left": "msc.chevron-left",
    "fa5s.thumbtack": "msc.pin",
    "fa5s.image": "msc.file-media",
    "fa5s.vector-square": "msc.symbol-misc",
}


def is_dark_theme() -> bool:
    """Determines if the active UI theme has a dark background."""
    app = QApplication.instance()
    if not app:
        return False
    return app.palette().color(QPalette.ColorRole.Window).lightness() < 128


def get_icon(
    spec: Union[tuple[str, Optional[str]], str],
    color: Optional[str] = None,
    is_dark: Optional[bool] = None,
    **kwargs: Any,
) -> QIcon:
    """Returns a theme-adaptive vector QIcon.

    Args:
        spec: A tuple of (icon_name, default_color) from AppIcons, or a glyph string.
        color: Optional override color. If None, uses spec's default color or theme neutral.
        is_dark: Optional theme override. If None, auto-detected from the application palette.
        **kwargs: Additional parameters passed to `qtawesome.icon`.
    """
    if isinstance(spec, tuple):
        glyph_name, default_color = spec
    else:
        glyph_name, default_color = spec, None

    if glyph_name in _LEGACY_MAP:
        glyph_name = _LEGACY_MAP[glyph_name]

    resolved_color = color or default_color
    if resolved_color is None:
        dark_active = is_dark if is_dark is not None else is_dark_theme()
        resolved_color = COLOR_TEXT_DARK if dark_active else COLOR_TEXT_NEUTRAL

    cache_key = (glyph_name, resolved_color)
    if not kwargs and cache_key in _icon_cache:
        return _icon_cache[cache_key]

    svg_rel_path = _SVG_ICON_MAP.get(glyph_name)
    if svg_rel_path:
        icon = _load_svg_icon(svg_rel_path, resolved_color)
        if not kwargs:
            _icon_cache[cache_key] = icon
        return icon

    try:
        icon = qta.icon(glyph_name, color=resolved_color, **kwargs)
    except Exception:
        fallback = _FALLBACK_GLYPHS.get(glyph_name)
        if fallback:
            try:
                icon = qta.icon(fallback, color=resolved_color, **kwargs)
            except Exception:
                icon = QIcon()
        else:
            icon = QIcon()

    if not kwargs:
        _icon_cache[cache_key] = icon
    return icon


_DB_ICON_MAP: dict[str, str] = {
    "POSTGRES": "assets/postgresql.svg",
    "POSTGRESQL": "assets/postgresql.svg",
    "SQLITE": "assets/sqlite.svg",
    "ORACLE": "assets/oracle.svg",
    "ORACLE_DB": "assets/oracle.svg",
    "ORACLE_FA": "assets/oracle_fusion.svg",
    "SERVICENOW": "assets/servicenow.svg",
    "SALESFORCE": "assets/salesforce.svg",
    "UDP": "assets/unified_data_source.svg",
    "CSV": "assets/csv.svg",
    "EXCEL": "assets/excel.svg",
    "XLSX": "assets/excel.svg",
}


def get_database_icon(item_data: Any) -> QIcon:
    """Returns the brand QIcon for a database connection (e.g. Oracle, PostgreSQL, SQLite)."""
    if not item_data:
        return get_icon("msc.database", color=COLOR_PRIMARY_BLUE)

    code = ""
    if isinstance(item_data, str):
        code = item_data.upper()
    elif isinstance(item_data, dict):
        conn_data = item_data.get("conn_data") or {}
        code = str(conn_data.get("code") or item_data.get("code") or "").upper()
        if not code:
            db_type = str(item_data.get("db_type") or conn_data.get("db_type") or "").upper()
            if "ORACLE" in db_type:
                code = "ORACLE_FA" if ("FA" in db_type or "FUSION" in db_type) else "ORACLE"
            elif "POSTGRES" in db_type:
                code = "POSTGRES"
            elif "SQLITE" in db_type:
                code = "SQLITE"
            elif "SERVICENOW" in db_type:
                code = "SERVICENOW"
            elif "SALESFORCE" in db_type:
                code = "SALESFORCE"
            elif "CSV" in db_type:
                code = "CSV"
            elif "EXCEL" in db_type or "XLSX" in db_type:
                code = "EXCEL"
            elif "UDP" in db_type:
                code = "UDP"

        if not code:
            node_type = str(item_data.get("type") or "").lower()
            if "oracle" in node_type or conn_data.get("service_name") or conn_data.get("oracle_db_type"):
                code = "ORACLE"
            elif "udp" in node_type or "unified" in node_type:
                code = "UDP"
            elif "postgres" in node_type or conn_data.get("database") or item_data.get("database"):
                code = "POSTGRES"
            elif "salesforce" in node_type:
                code = "SALESFORCE"
            elif "servicenow" in node_type or item_data.get("instance_url") or conn_data.get("instance_url"):
                code = "SERVICENOW"
            elif "csv" in node_type or str(item_data.get("db_path") or conn_data.get("db_path") or "").lower().endswith(".csv"):
                code = "CSV"

    rel_path = _DB_ICON_MAP.get(code)
    if rel_path:
        abs_path = resource_path(rel_path)
        if os.path.exists(abs_path):
            return QIcon(abs_path)

    return get_icon("msc.database", color=COLOR_PRIMARY_BLUE)

