"""Central registry of keyboard shortcuts for Universal SQL Client."""

from __future__ import annotations


class Shortcuts:
    """Single source of truth for application keyboard shortcuts."""

    # File & Tabs
    OPEN_FILE = "Ctrl+O"
    SAVE = "Ctrl+S"
    SAVE_AS = "Ctrl+Shift+S"
    EXIT = "Ctrl+Q"
    NEW_QUERY_TAB = "Ctrl+T"
    CLOSE_TAB = "Ctrl+W"
    CLOSE_ALL_TABS = "Ctrl+Shift+W"
    PREFERENCES = "Ctrl+,"

    # Window
    MINIMIZE = "Ctrl+M"
    MAXIMIZE = "F11"

    # Editing
    UNDO = "Ctrl+Z"
    REDO = "Ctrl+Y"
    CUT = "Ctrl+X"
    COPY = "Ctrl+C"
    PASTE = "Ctrl+V"
    SELECT_ALL = "Ctrl+A"
    FIND = "Ctrl+F"
    REPLACE = "Ctrl+H"
    GOTO_LINE = "Ctrl+G"
    COMMENT_BLOCK = "Ctrl+/"
    UNCOMMENT_BLOCK = "Ctrl+Shift+/"
    UPPER_CASE = "Ctrl+Shift+U"
    LOWER_CASE = "Ctrl+Shift+L"
    INITIAL_CAPS = "Ctrl+I"
    CLEAR_ALL = "F7"
    FORMAT_SQL = "Ctrl+Shift+F"

    # Query Execution & Analysis
    EXPLAIN = "Ctrl+E"
    CANCEL_QUERY = "Alt+End"
    EXPLAIN_AI = "Ctrl+Alt+E"
    OPTIMIZE_SQL = "Ctrl+Alt+O"
    OPTIMIZE_BATCH = "Ctrl+Shift+O"
    DESCRIBE_OBJECT = "F4"
    QUICK_DESCRIBE = "Ctrl+D"
    DESCRIBE_QUERY = "Shift+F4"

    # Object Explorer & Context Menus
    QUERY_TOOL = "Alt+Shift+Q"
    REFRESH = "F5"
    DROP_DELETE = "Alt+Shift+D"
    SEARCH_OBJECTS = "Alt+Shift+F"
    PROPERTIES = "Alt+Shift+E"
    STATISTICS = "Alt+Shift+S"
    SHOW_MORE_MENU = "Shift+F10"

    # Cell Viewer
    FIND_NEXT = "F3"
    FIND_PREV = "Shift+F3"
    EXPORT = "Ctrl+E"
    APPLY_RETURN = "Ctrl+Return"
    APPLY_ENTER = "Ctrl+Enter"
