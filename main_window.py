# main_window.py
from PySide6.QtWidgets import (
    QMainWindow,
    QTabWidget,
    QSplitter,
    QStatusBar,
    QMessageBox,
    QLabel,
    QMenu,
    QProgressDialog,
    QWidget,
    QFrame,
    QHBoxLayout,
    QPushButton,
)
from PySide6.QtCore import Qt, QSize, QThreadPool, QTimer, QPoint, QEvent
from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QIcon, QAction, QDesktopServices, QColor, QPainter
from PySide6.QtCore import QUrl

from app_info import APP_NAME, APP_VERSION
from db.constants import DEFAULT_QUERY_TIMEOUT_SEC
from settings.user_settings import UserSettings
from ui.icons import get_icon
from ui.title_bar import TitleBarWidget
from ui.resize_filter import ResizeFilter
from ui.tab_close_visibility import TabCloseVisibilityFilter
from ui.workspace_tab_bar import CompactWorkspaceTabBar
from widgets import ConnectionManager, WorksheetManager, ResultsManager
from dialogs import PreferencesDialog
from ui.theme import setup_theme, get_window_border_color
from ui.menu_style import apply_menu_style
from ui.feature_flags import (
    CONNECTOR_FEATURE_KEYS,
    default_feature_flags,
    get_widget_feature_key,
    import_feature_symbol,
    is_feature_enabled as check_feature_flag,
    normalize_feature_flags,
)
import db
from widgets.app_shell import (
    build_main_window_actions,
    build_main_window_menu,
    save_main_window_session,
    restore_main_window_session,
    save_user_settings,
    open_sql_file,
    save_sql_file,
    save_sql_file_as,
    open_find_dialog,
    on_find_next,
    on_find_prev,
    on_replace,
    on_replace_all,
    close_current_tab as close_current_tab_action,
    close_all_tabs as close_all_tabs_action,
    close_tab as close_tab_action,
    reset_layout as reset_layout_action,
    toggle_maximize as toggle_maximize_action,
    open_help_url as open_help_url_action,
    update_thread_pool_status as update_thread_pool_status_action,
    reset_to_dashboard as reset_to_dashboard_action,
    export_connections,
    import_connections,
)
import os
import subprocess
import sys
from utils.app_paths import get_session_file_path, get_settings_file_path
from utils.file_watcher import WorkspaceFileWatcher

ERDWidget = import_feature_symbol("erd_designer", "widgets.erd.widget", "ERDWidget")
DashboardWidget = import_feature_symbol("workspace_dashboard", "widgets.dashboard", "DashboardWidget")
PropertiesWorkbench = import_feature_symbol("object_inspector", "widgets.inspector.properties_view", "PropertiesWorkbench")
StatisticsWorkbench = import_feature_symbol("object_inspector", "widgets.inspector.statistics_view", "StatisticsWorkbench")
USQLToolWidget = import_feature_symbol("terminal_psql", "widgets.usql_tool.terminal_widget", "USQLToolWidget")
LoginDialog = import_feature_symbol("auth_sso", "widgets.login_dialog", "LoginDialog")
AccountMenu = import_feature_symbol("auth_sso", "ui.account_menu", "AccountMenu")
AuthSession = import_feature_symbol("auth_sso", "auth.session", "AuthSession")
GoogleSignInWorker = import_feature_symbol("auth_sso", "workers.google_login_worker", "GoogleSignInWorker")

class MainWindow(QMainWindow):
    QUERY_TIMEOUT = DEFAULT_QUERY_TIMEOUT_SEC * 1000
    def __init__(self, splash=None):
        super().__init__()
        self._splash = splash
        self.SESSION_FILE = get_session_file_path()
        self.SETTINGS_FILE = get_settings_file_path()
        self.file_watcher = WorkspaceFileWatcher(self)
        self.file_watcher.file_modified.connect(self._on_external_file_modified)
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.file_watcher.stop)

        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(QIcon(db.resource_path("assets/app_icon.png")))
        # VS Code standard: minimum 400×270; default first-launch 1200×800 centered.
        self.setMinimumSize(400, 270)
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.FramelessWindowHint)

        self.thread_pool = QThreadPool.globalInstance()
        cpu_count = max(4, self.thread_pool.maxThreadCount())
        self.schema_thread_pool = QThreadPool(self)
        self.schema_thread_pool.setMaxThreadCount(min(8, cpu_count))
        self.export_thread_pool = QThreadPool(self)
        self.export_thread_pool.setMaxThreadCount(min(4, max(2, cpu_count // 2)))
        self._saved_tree_paths = []
        self._pre_max_geometry = None
        self._is_maximized: bool = False
        self.feature_flags: dict[str, bool] = default_feature_flags()
        UserSettings().apply_to(self)

        if AuthSession is not None and self.is_feature_enabled("auth_sso"):
            self.auth_session = AuthSession(self)
            self.auth_session.state_changed.connect(self._on_auth_state_changed)
            self.auth_session.refresh_avatar()
        else:
            self.auth_session = None
        self._google_worker = None
        self._google_progress = None

        # 1. Initialize Status Bar (needed by managers)
        self.status = QStatusBar()
        self.setStatusBar(self.status)
        self.status_message_label = QLabel("Ready")
        self.thread_pool_status_label = QLabel(
            f"ThreadPool: 0 active of {self.thread_pool.maxThreadCount()}"
        )
        self.status.addPermanentWidget(self.thread_pool_status_label)

        # 2. Initialize Tab Widget (needed by managers)
        self.tab_widget = QTabWidget()
        self.tab_widget.setObjectName("workspace_tabs")
        self.tab_widget.setTabBar(CompactWorkspaceTabBar(self.tab_widget))
        self.tab_widget.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.tab_widget.setMinimumWidth(200)
        self.tab_widget.setIconSize(QSize(14, 14))
        self.tab_widget.setTabsClosable(True)
        self.tab_widget.setMovable(True)
        self.tab_widget.setElideMode(Qt.TextElideMode.ElideNone)
        self.tab_widget.tabBar().setUsesScrollButtons(True)
        self._tab_close_filter = TabCloseVisibilityFilter(self.tab_widget)
        self.tab_widget.tabCloseRequested.connect(self.close_tab)
        self.tab_widget.currentChanged.connect(self._update_cli_action_states)

        self.tab_widget.tabBar().setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)

        # 3. Create Actions & Menus (needed by managers)
        self._create_actions()
        self._create_menu()

        # 3a. Custom title bar — embeds the menu bar (replaces OS title bar)
        self._title_bar = TitleBarWidget(self)
        self._title_bar.embed_menu_bar(self.menuBar())
        self.setMenuWidget(self._title_bar)
        if self.auth_session is not None:
            self._title_bar.set_user_state(self.auth_session)

        # 4 Initialize Managers
        if self._splash:
            self._splash.advance("Loading workspace managers...", 65)
            QApplication.processEvents()

        self.connection_manager = ConnectionManager(self)
        self.results_manager = ResultsManager(self)
        self.worksheet_manager = WorksheetManager(self)
        self.dashboard_widget = None

        # Wire tab bar right-click context menu (WorksheetManager must exist first)
        self.tab_widget.tabBar().customContextMenuRequested.connect(
            self.worksheet_manager.show_tab_context_menu
        )

        # Keep the splash screen responsive while the main window is being built
        QApplication.processEvents()

        # Compatibility Aliases
        self.tree = self.connection_manager.tree
        self.model = self.connection_manager.model
        self.proxy_model = self.connection_manager.proxy_model
        self.schema_tree = self.connection_manager.schema_tree
        self.schema_model = self.connection_manager.schema_model

        # Layout Setup
        self.main_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.main_splitter.setHandleWidth(2)
        self.main_splitter.setChildrenCollapsible(False)
        self.main_splitter.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setCentralWidget(self.main_splitter)

        # Add widgets to splitter
        # The ConnectionManager IS the left panel widget
        self.main_splitter.addWidget(self.connection_manager)
        self.main_splitter.addWidget(self.tab_widget)
        self.tab_widget.setMinimumWidth(400)

        # Keep the splash screen responsive while the main window is being built
        QApplication.processEvents()

        # 6. Additional UI for Tab Widget
        add_tab_btn = QPushButton("New")
        add_tab_btn.setObjectName("add_tab_btn")
        add_tab_btn.setIconSize(QSize(11, 11))
        add_tab_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        add_tab_btn.setIcon(get_icon("msc.chevron-down", color="#0369A1"))
        add_tab_btn.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        add_tab_btn.setToolTip("New Tab Options")

        # Create Dropdown Menu
        new_tab_menu = QMenu(self)
        apply_menu_style(new_tab_menu)
        new_tab_menu.setObjectName("new_tab_menu")
        new_tab_menu.setCursor(Qt.CursorShape.PointingHandCursor)

        action_new_worksheet = QAction(get_icon("msc.file-code"), "New Worksheet", self)
        action_new_worksheet.setShortcut("Ctrl+N")
        action_new_worksheet.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        action_new_worksheet.triggered.connect(self.add_tab)

        self.action_new_erd = QAction(get_icon("msc.type-hierarchy"), "New ERD", self)
        self.action_new_erd.setShortcut("Ctrl+Shift+E")
        self.action_new_erd.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        self.action_new_erd.triggered.connect(self.add_erd_tab)

        new_tab_menu.addAction(action_new_worksheet)
        new_tab_menu.addAction(self.action_new_erd)

        # Explicitly add actions to the window so their shortcuts trigger regardless of whether the dropdown is open
        self.addAction(action_new_worksheet)
        self.addAction(self.action_new_erd)



        def show_new_tab_menu():
            menu_width = new_tab_menu.sizeHint().width()
            x_pos = add_tab_btn.width() - menu_width
            new_tab_menu.exec(add_tab_btn.mapToGlobal(QPoint(x_pos, add_tab_btn.height() + 2)))

        add_tab_btn.clicked.connect(show_new_tab_menu)

        tab_list_btn = QPushButton("")
        tab_list_btn.setObjectName("tab_list_btn")
        tab_list_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        tab_list_btn.setIcon(get_icon("msc.list-flat", color="#475569"))
        tab_list_btn.setIconSize(QSize(13, 13))
        tab_list_btn.setToolTip("Open Worksheets & Tabs")

        def show_tab_list_menu():
            tab_list_menu = QMenu(self)
            apply_menu_style(tab_list_menu)
            tab_list_menu.setObjectName("tab_list_menu")
            tab_list_menu.setCursor(Qt.CursorShape.PointingHandCursor)

            current_idx = self.tab_widget.currentIndex()
            for idx in range(self.tab_widget.count()):
                title = self.tab_widget.tabText(idx) or f"Tab {idx + 1}"
                act = QAction(title, tab_list_menu)
                act.setCheckable(True)
                act.setChecked(idx == current_idx)
                act.triggered.connect(
                    lambda _checked=False, target_idx=idx: self.tab_widget.setCurrentIndex(target_idx)
                )
                tab_list_menu.addAction(act)

            menu_width = tab_list_menu.sizeHint().width()
            x_pos = tab_list_btn.width() - menu_width
            tab_list_menu.exec(tab_list_btn.mapToGlobal(QPoint(x_pos, tab_list_btn.height() + 2)))

        tab_list_btn.clicked.connect(show_tab_list_menu)
        self.tab_list_btn = tab_list_btn

        tab_corner_widget = QWidget(self.tab_widget)
        tab_corner_widget.setObjectName("tabCornerWidget")
        tab_corner_widget.setFixedHeight(35)
        tab_corner_layout = QHBoxLayout(tab_corner_widget)
        tab_corner_layout.setContentsMargins(6, 4, 8, 4)
        tab_corner_layout.setSpacing(6)

        tab_corner_divider = QFrame(tab_corner_widget)
        tab_corner_divider.setObjectName("tabCornerDivider")
        tab_corner_divider.setFrameShape(QFrame.Shape.VLine)
        tab_corner_divider.setFixedSize(1, 18)

        tab_corner_layout.addWidget(tab_corner_divider)
        tab_corner_layout.addWidget(tab_list_btn)
        tab_corner_layout.addWidget(add_tab_btn)

        self.tab_widget.setCornerWidget(tab_corner_widget, Qt.Corner.TopRightCorner)

        self.thread_monitor_timer = QTimer()
        self.thread_monitor_timer.timeout.connect(self.update_thread_pool_status)
        self.thread_monitor_timer.start(1000)

        if self._splash:
            self._splash.advance("Restoring workspace session", 80)
            QApplication.processEvents()

        self.restore_session_state()

        screen = QApplication.primaryScreen().availableGeometry()
        if not getattr(self, "_is_maximized", False) and not self.isMaximized() and not self.isFullScreen():
            if self.width() >= screen.width() - 40 and self.height() >= screen.height() - 40:
                # Dynamic default: 75% of available screen area.
                # _MIN_* are soft targets only — always clamped to the actual
                # screen size so the title bar never goes off-screen at high
                # DPI scaling (e.g. 200% on a 1080p display → 960×540 logical).
                _RATIO = 0.75
                _MIN_W, _MIN_H = 900, 600
                _MAX_W, _MAX_H = 1600, 1050
                default_w = max(_MIN_W, min(int(screen.width() * _RATIO), _MAX_W))
                default_h = max(_MIN_H, min(int(screen.height() * _RATIO), _MAX_H))
                # Never exceed the actual available screen area
                default_w = min(default_w, screen.width())
                default_h = min(default_h, screen.height())
                # Center on screen, but clamp so the window is never off-screen
                x = max(screen.x(), screen.x() + (screen.width() - default_w) // 2)
                y = max(screen.y(), screen.y() + (screen.height() - default_h) // 2)
                self.setGeometry(x, y, default_w, default_h)
            elif self.width() > screen.width() or self.height() > screen.height():
                self.resize(
                    min(self.width(), screen.width()),
                    min(self.height(), screen.height()),
                )

        if hasattr(self, "_title_bar"):
            self._title_bar.update_maximize_button()
        self._update_window_border_margins()

        self._resize_filter = ResizeFilter(self)
        QApplication.instance().installEventFilter(self._resize_filter)

        if self._splash:
            self._splash.advance("Finalizing interface layout", 95)
            QApplication.processEvents()

        QApplication.processEvents()

        self.main_splitter.setSizes([280, 920])
        
        # Connect tree selections for Inspector workbenches
        self.schema_tree.selectionModel().currentChanged.connect(self._on_schema_selection_changed)
        self.schema_tree.clicked.connect(lambda idx: self._on_schema_selection_changed(idx, None))
        
        self.tree.selectionModel().currentChanged.connect(self._on_connection_selection_changed)
        self.tree.clicked.connect(lambda idx: self._on_connection_selection_changed(idx, None))
        
        self.raise_()
        self.activateWindow()

        # Asynchronously pre-warm CLI binary discovery so opening Settings is instant
        QTimer.singleShot(250, self._warm_preferences_cache)


    # CORE WORKSHEET TAB ACTIONS

    def add_tab(self):
        return self.worksheet_manager.add_tab()

    def add_erd_tab(self):
        if not self.is_feature_enabled("erd_designer"):
            return
        erd_number = sum(
            1 for i in range(self.tab_widget.count())
            if getattr(self.tab_widget.widget(i), "is_empty_erd", False)
        ) + 1
        erd_widget = ERDWidget({})
        erd_widget.is_empty_erd = True
        index = self.tab_widget.addTab(erd_widget, f"ERD {erd_number}")
        self.tab_widget.setTabIcon(index, get_icon("msc.type-hierarchy"))
        self.tab_widget.setCurrentIndex(index)
        self.renumber_tabs()

    def add_dashboard_tab(self):
        if not self.is_feature_enabled("workspace_dashboard"):
            return
        # Prevent multiple dashboard tabs
        for i in range(self.tab_widget.count()):
            if self.tab_widget.tabText(i) == "Dashboard":
                widget = self.tab_widget.widget(i)
                self.dashboard_widget = widget
                self.tab_widget.setCurrentIndex(i)
                return

        dashboard_widget = DashboardWidget(self)
        self.dashboard_widget = dashboard_widget
        tab_title = "Dashboard"
        index = self.tab_widget.addTab(dashboard_widget, tab_title)
        self.tab_widget.setTabIcon(index, get_icon("dashboard", color="#2563EB", offset=(0.0, 0.12)))
        self.tab_widget.setCurrentIndex(index)
        self.renumber_tabs()

    def renumber_tabs(self):
        self.worksheet_manager.renumber_tabs()

    def _find_inspector_tab(self, workbench_cls):
        if workbench_cls is None:
            return None, None
        for i in range(self.tab_widget.count()):
            widget = self.tab_widget.widget(i)
            if isinstance(widget, workbench_cls):
                return i, widget
        return None, None

    def _populate_inspector_from_tree_selection(self, widget):
        schema_item, schema_data, schema_name = self.connection_manager._get_current_schema_item_data()
        if schema_data:
            prepared = self.connection_manager.prepare_inspector_item_data(schema_data, schema_name)
            widget.update_view(prepared, schema_name)
            return

        current_conn_idx = self.tree.selectionModel().currentIndex()
        if not current_conn_idx.isValid():
            return
        source_idx = self.proxy_model.mapToSource(current_conn_idx)
        item = self.model.itemFromIndex(source_idx)
        if item and self.connection_manager.get_item_depth(item) == 3:
            item_data = item.data(Qt.ItemDataRole.UserRole)
            if item_data:
                prepared = self.connection_manager.prepare_inspector_item_data(
                    item_data, item.text()
                )
                widget.update_view(prepared, item.text())

    def _ensure_properties_workbench(self):
        _, widget = self._find_inspector_tab(PropertiesWorkbench)
        if widget is not None:
            return widget
        widget = PropertiesWorkbench(self)
        index = self.tab_widget.addTab(widget, "Properties")
        self.tab_widget.setTabIcon(index, get_icon("properties", color="#0D9488"))
        return widget

    def _ensure_statistics_workbench(self):
        _, widget = self._find_inspector_tab(StatisticsWorkbench)
        if widget is not None:
            return widget
        widget = StatisticsWorkbench(self)
        index = self.tab_widget.addTab(widget, "Statistics")
        self.tab_widget.setTabIcon(index, get_icon("statistics", color="#6366F1"))
        return widget

    def show_properties_workbench(self, item_data, obj_name):
        if not self.is_feature_enabled("object_inspector"):
            return
        if item_data is None:
            QMessageBox.warning(self, "Properties", "No object selected.")
            return
        prepared = self.connection_manager.prepare_inspector_item_data(item_data, obj_name)
        widget = self._ensure_properties_workbench()
        self.tab_widget.setCurrentIndex(self.tab_widget.indexOf(widget))
        widget.update_view(prepared, obj_name)

    def show_statistics_workbench(self, item_data, obj_name):
        if not self.is_feature_enabled("object_inspector"):
            return
        if item_data is None:
            QMessageBox.warning(self, "Statistics", "No object selected.")
            return
        prepared = self.connection_manager.prepare_inspector_item_data(item_data, obj_name)
        widget = self._ensure_statistics_workbench()
        self.tab_widget.setCurrentIndex(self.tab_widget.indexOf(widget))
        widget.update_view(prepared, obj_name)

    def add_properties_tab(self):
        if not self.is_feature_enabled("object_inspector"):
            return
        widget = self._ensure_properties_workbench()
        self.tab_widget.setCurrentIndex(self.tab_widget.indexOf(widget))
        self._populate_inspector_from_tree_selection(widget)

    def add_statistics_tab(self):
        if not self.is_feature_enabled("object_inspector"):
            return
        widget = self._ensure_statistics_workbench()
        self.tab_widget.setCurrentIndex(self.tab_widget.indexOf(widget))
        self._populate_inspector_from_tree_selection(widget)

    def _on_schema_selection_changed(self, current, previous):
        if not current.isValid():
            return
            
        item, item_data, name = self.connection_manager._get_current_schema_item_data()
        if not item_data:
            return
            
        # Update all open inspector tabs
        prepared = self.connection_manager.prepare_inspector_item_data(item_data, name)
        for i in range(self.tab_widget.count()):
            widget = self.tab_widget.widget(i)
            if get_widget_feature_key(widget) == "object_inspector":
                widget.update_view(prepared, name)

    def _on_connection_selection_changed(self, current, previous):
        if not current.isValid():
            return
            
        source_index = self.proxy_model.mapToSource(current)
        item = self.model.itemFromIndex(source_index)
        if not item:
            return

        depth = self.connection_manager.get_item_depth(item)
        item_data = item.data(Qt.ItemDataRole.UserRole)
        name = item.text()

        # Update the dashboard immediately when a database type, group, or connection is selected.
        if self.dashboard_widget is not None:
            self.dashboard_widget.request_stats_update(manual=True)

        # For connection type (depth 1) or group (depth 2) nodes, show empty state
        # in any open inspector tabs — they have no meaningful properties/statistics yet.
        if depth in (0, 1, 2):
            for i in range(self.tab_widget.count()):
                widget = self.tab_widget.widget(i)
                if get_widget_feature_key(widget) == "object_inspector":
                    widget.show_empty_state("Select a database or object to view details")
            return

        if depth != 3 or not item_data:
            return
            
        prepared = self.connection_manager.prepare_inspector_item_data(item_data, name)

        # Update all open inspector tabs
        for i in range(self.tab_widget.count()):
            widget = self.tab_widget.widget(i)
            if get_widget_feature_key(widget) == "object_inspector":
                widget.update_view(prepared, name)



    def load_data(self):
        self.connection_manager.load_data()

    def _create_table_from_menu(self):
        self.connection_manager._create_table_from_menu()

    def _create_view_from_menu(self):
        self.connection_manager._create_view_from_menu()

    def _query_tool_from_menu(self):
        self.connection_manager._query_tool_from_menu()

    def _delete_object_from_menu(self):
        self.connection_manager._delete_object_from_menu()


    def refresh_object_explorer(self, *args, **kwargs):
        self.connection_manager.refresh_object_explorer(*args, **kwargs)

    def execute_query(self, *args, **kwargs):
        return self.worksheet_manager.execute_query(*args, **kwargs)

    def execute_query_in_new_output_tab(self):
        return self.worksheet_manager.execute_query(output_mode="new")

    def execute_via_native_cli(self, cli_type: str) -> None:
        from widgets.tools.cli_launcher import execute_via_native_cli
        execute_via_native_cli(self, cli_type)



    def _update_cli_action_states(self, index: object = None) -> None:
        from widgets.tools.cli_launcher import update_cli_action_states
        update_cli_action_states(self, index)
        if hasattr(self, "worksheet_manager") and hasattr(self.worksheet_manager, "_update_describe_action_states"):
            self.worksheet_manager._update_describe_action_states()

    def commit_transaction(self):
        return self.worksheet_manager.commit_transaction()

    def rollback_transaction(self):
        return self.worksheet_manager.rollback_transaction()

    def toggle_autocommit(self, checked: bool):
        return self.worksheet_manager.toggle_autocommit(checked)

    def toggle_dbms_output(self, checked: bool):
        return self.worksheet_manager.toggle_dbms_output(checked)

    def refresh_all_comboboxes(self):
        self.worksheet_manager.refresh_all_comboboxes()


    def load_joined_connections(self, combo_box):
        return self.worksheet_manager.load_joined_connections(combo_box)

    # APP SHELL BUILDERS (ACTIONS / MENUS / FILE)

    def _create_actions(self):
        build_main_window_actions(self)


    def _create_menu(self):
        build_main_window_menu(self)

    def open_sql_file(self):
        open_sql_file(self)

    def save_sql_file(self):
        save_sql_file(self)

    def save_sql_file_as(self):
        save_sql_file_as(self)
        
    def export_connections(self):
        export_connections(self)
        
    def import_connections(self):
        import_connections(self)

    #FIND / REPLACE MENU ACTIONS

    def open_find_dialog(self, replace=False):
        open_find_dialog(self, replace)

    def _on_find_next(self, text, case, whole):
        on_find_next(self, text, case, whole)

    def _on_find_prev(self, text, case, whole):
        on_find_prev(self, text, case, whole)

    def _on_replace(self, target, replacement, case, whole):
        on_replace(self, target, replacement, case, whole)

    def _on_replace_all(self, target, replacement, case, whole):
        on_replace_all(self, target, replacement, case, whole)

    # EDITOR / QUERY COMMANDS

    def format_sql_text(self):
        self.worksheet_manager.format_sql_text()

    def clear_query_text(self, *args, **kwargs):
        self.worksheet_manager.clear_query_text()

    def show_about_dialog(self):
        QMessageBox.about(
            self,
            f"About {APP_NAME}",
            f"<b>{APP_NAME}</b><p>Version {APP_VERSION}</p>"
            "<p>A versatile multi-database SQL client supporting PostgreSQL, Oracle, "
            "SQLite, ServiceNow, CSV, Excel, and Unified Data Plane (UDP).</p>"
            "<p><b>Features:</b></p><ul>"
            "<li>Object Explorer for database schemas</li>"
            "<li>Multi-tab query editor with syntax highlighting</li>"
            "<li>Query history per connection</li>"
            "<li>Asynchronous query execution to keep the UI responsive</li></ul>",
        )

    def _resolve_doc_path(self, filename: str) -> str:
        """Locate a bundled documentation file in source or frozen builds."""
        candidate_dirs: list[str] = []
        if getattr(sys, "frozen", False):
            meipass_dir = getattr(sys, "_MEIPASS", None)
            if meipass_dir:
                candidate_dirs.append(meipass_dir)
            candidate_dirs.append(os.path.dirname(sys.executable))
        candidate_dirs.append(os.path.dirname(os.path.abspath(__file__)))
        for base_dir in candidate_dirs:
            candidate_path = os.path.join(base_dir, filename)
            if os.path.isfile(candidate_path):
                return candidate_path
        return os.path.join(candidate_dirs[0], filename)

    def show_release_notes_dialog(self):
        """Open RELEASE_NOTES.md in Notepad or standard text/document reader."""
        path = self._resolve_doc_path("RELEASE_NOTES.md")
        if not os.path.isfile(path):
            QMessageBox.warning(self, "Release Notes", f"RELEASE_NOTES.md not found:\n{path}")
            return
        
        # Explicitly launch in Notepad (guaranteed text/doc viewer without launching VS Code)
        try:
            subprocess.Popen(["notepad.exe", path])
        except Exception:
            # Fallback for non-Windows or if notepad is unavailable
            try:
                os.startfile(path)
            except Exception:
                QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def show_technical_docs(self):
        """Open TECHNICAL_DOCUMENTATION.md in Notepad or standard document reader."""
        path = self._resolve_doc_path("TECHNICAL_DOCUMENTATION.md")
        if not os.path.isfile(path):
            QMessageBox.warning(self, "Technical Documentation", f"TECHNICAL_DOCUMENTATION.md not found:\n{path}")
            return

        try:
            subprocess.Popen(["notepad.exe", path])
        except Exception:
            try:
                os.startfile(path)
            except Exception:
                QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def _get_current_editor(self):
        return self.worksheet_manager._get_current_editor()

    def update_edit_menu_states(self) -> None:
        """Gray out Edit menu actions based on the current editor state.

        Called each time the user opens the Edit menu via aboutToShow.
        """
        editor = self._get_current_editor()

        if not editor:
            # No active editor — gray out all text-dependent actions.
            for act in (
                self.undo_action,
                self.redo_action,
                self.cut_action,
                self.copy_action,
                self.paste_action,
                self.select_all_action,
                self.clear_all_action,
                self.find_action,
                self.replace_action,
                self.format_sql_action,
                self.goto_line_action,
                self.comment_block_action,
                self.uncomment_block_action,
                self.upper_case_action,
                self.lower_case_action,
                self.initial_caps_action,
            ):
                act.setEnabled(False)
            return

        # Re-enable everything first, then selectively disable.
        for act in (
            self.undo_action,
            self.redo_action,
            self.cut_action,
            self.copy_action,
            self.paste_action,
            self.select_all_action,
            self.clear_all_action,
            self.find_action,
            self.replace_action,
            self.format_sql_action,
            self.goto_line_action,
            self.comment_block_action,
            self.uncomment_block_action,
            self.upper_case_action,
            self.lower_case_action,
            self.initial_caps_action,
        ):
            act.setEnabled(True)

        has_selection = editor.textCursor().hasSelection()
        has_text = bool(editor.toPlainText())
        clipboard = QApplication.clipboard()
        has_clipboard = clipboard.mimeData().hasText()

        # Undo / Redo
        self.undo_action.setEnabled(editor.document().isUndoAvailable())
        self.redo_action.setEnabled(editor.document().isRedoAvailable())

        # Cut / Copy only when text is selected
        self.cut_action.setEnabled(has_selection)
        self.copy_action.setEnabled(has_selection)

        # Paste only when clipboard has text
        self.paste_action.setEnabled(has_clipboard)

        # Clear / Format require text in the editor
        self.clear_all_action.setEnabled(has_text)
        self.format_sql_action.setEnabled(has_text)

        # Case transforms require a selection
        self.upper_case_action.setEnabled(has_selection)
        self.lower_case_action.setEnabled(has_selection)
        self.initial_caps_action.setEnabled(has_selection)

    def undo_text(self):
        self.worksheet_manager.undo_text()

    def redo_text(self):
        self.worksheet_manager.redo_text()

    def cut_text(self):
        self.worksheet_manager.cut_text()

    def copy_text(self):
        self.worksheet_manager.copy_text()

    def paste_text(self):
        self.worksheet_manager.paste_text()

    def delete_text(self):
        self.worksheet_manager.delete_text()

    def select_all_text(self):
        editor = self._get_current_editor()
        if editor:
            editor.selectAll()

    def goto_line(self):
        self.worksheet_manager.go_to_line()

    def comment_block(self):
        editor = self._get_current_editor()
        if editor:
            editor.toggle_comment()

    def uncomment_block(self):
        editor = self._get_current_editor()
        if editor:
            editor.toggle_comment()

    def upper_case_text(self):
        editor = self._get_current_editor()
        if editor:
            cursor = editor.textCursor()
            if cursor.hasSelection():
                text = cursor.selectedText()
                cursor.insertText(text.upper())

    def lower_case_text(self):
        editor = self._get_current_editor()
        if editor:
            cursor = editor.textCursor()
            if cursor.hasSelection():
                text = cursor.selectedText()
                cursor.insertText(text.lower())

    def initial_caps_text(self):
        editor = self._get_current_editor()
        if editor:
            cursor = editor.textCursor()
            if cursor.hasSelection():
                text = cursor.selectedText()
                cursor.insertText(text.title())

    def explain_query(self):
        if not self.is_feature_enabled("execution_plan"):
            return
        self.worksheet_manager.explain_query()

    def explain_plan_query(self):
        if not self.is_feature_enabled("execution_plan"):
            return
        self.worksheet_manager.explain_plan_query()

    def describe_query(self):
        if not self.is_feature_enabled("object_describe"):
            return
        self.worksheet_manager.describe_query()

    def optimize_query(self):
        if not self.is_feature_enabled("sql_optimizer"):
            return
        self.worksheet_manager.optimize_query()

    def describe_object(self, target: str = None, conn_data: dict = None):
        if not self.is_feature_enabled("object_describe"):
            return
        self.worksheet_manager.describe_object(target=target, conn_data=conn_data)

    def quick_describe(self, target: str = None, conn_data: dict = None):
        if not self.is_feature_enabled("object_describe"):
            return
        self.worksheet_manager.quick_describe(target=target, conn_data=conn_data)

    def change_password(self):
        index = self.connection_manager.tree.currentIndex()
        if not index.isValid():
            QMessageBox.warning(self, "No selection", "Please select a connection in the Object Explorer first.")
            return
        source_index = self.connection_manager.proxy_model.mapToSource(index)
        item = self.connection_manager.model.itemFromIndex(source_index)
        if item:
            self.connection_manager.connection_dialogs.change_server_password(item)


    def cancel_current_query(self):
        self.worksheet_manager.cancel_current_query()

    def close_current_tab(self):
        close_current_tab_action(self)

    def close_all_tabs(self):
        close_all_tabs_action(self)

    def close_tab(self, index, prompt: bool = True):
        widget = self.tab_widget.widget(index)
        if not widget:
            return False

        # Keep dashboard reference accurate when the dashboard tab is closed.
        if widget is not None and widget is self.dashboard_widget:
            self.dashboard_widget = None

        if get_widget_feature_key(widget) == "terminal_psql" and hasattr(widget, "close_process"):
            widget.close_process()
        return close_tab_action(self, index, prompt=prompt)


    # WINDOW / HELP / STYLE / SESSION

    def reset_layout(self, *args, **kwargs):
        reset_layout_action(self)

    def reset_to_dashboard(self, *args, **kwargs):
        reset_to_dashboard_action(self)

    def toggle_left_panel(self):

        cm = self.connection_manager
        is_collapsed = getattr(self, '_sidebar_collapsed', False)

        if not is_collapsed:
            # ── COLLAPSE ──────────────────────────────────────────────────
            self._last_left_panel_width = self.main_splitter.sizes()[0]

            if hasattr(cm, 'hide_explorer_search'):
                cm.hide_explorer_search()

            # Hide tree content
            cm.vertical_splitter.hide()
            if hasattr(cm, 'empty_space'):
                cm.empty_space.show()
            if hasattr(cm, 'collapsed_tools_widget'):
                cm.collapsed_tools_widget.show()

            # Hide header items (label, search, add-btn)
            if hasattr(cm, 'explorer_label'):
                cm.explorer_label.hide()
            if hasattr(cm, 'explorer_search_container'):
                cm.explorer_search_container.hide()
            if hasattr(cm, 'explorer_add_btn'):
                cm.explorer_add_btn.hide()

            # Clean up any lingering spacer items so the button sits at the top-left
            if hasattr(cm, 'explorer_header_layout'):
                layout = cm.explorer_header_layout
                for i in reversed(range(layout.count())):
                    item = layout.itemAt(i)
                    if item and item.spacerItem():
                        layout.takeAt(i)
                # Tight margins: just enough room for the button
                layout.setContentsMargins(2, 6, 2, 0)
                layout.setSpacing(0)

            # Force the widget to shrink to exactly the button's width
            cm.setMinimumWidth(28)
            cm.setMaximumWidth(28)
            total = sum(self.main_splitter.sizes())
            self.main_splitter.setSizes([28, total - 28])

            # Flip button icon → expand arrow
            if hasattr(cm, 'collapse_panel_btn'):
                cm.collapse_panel_btn.setFixedSize(24, 24)
                cm.collapse_panel_btn.setIcon(
                    get_icon("msc.chevron-right", color='#6b7280')
                )
                cm.collapse_panel_btn.setToolTip("Expand Sidebar")

            self._sidebar_collapsed = True

        else:
            # ── EXPAND ────────────────────────────────────────────────────
            if hasattr(cm, 'explorer_header_layout'):
                layout = cm.explorer_header_layout
                layout.setContentsMargins(14, 0, 10, 1)
                layout.setSpacing(4)
                # Ensure no lingering QSpacerItem pushes the search box
                for i in reversed(range(layout.count())):
                    item = layout.itemAt(i)
                    if item and item.spacerItem():
                        layout.takeAt(i)

            # Show tree content
            if hasattr(cm, 'empty_space'):
                cm.empty_space.hide()
            if hasattr(cm, 'collapsed_tools_widget'):
                cm.collapsed_tools_widget.hide()
            cm.vertical_splitter.show()

            # Show header items
            if hasattr(cm, 'explorer_label'):
                cm.explorer_label.show()
            if hasattr(cm, 'explorer_search_container'):
                cm.explorer_search_container.show()
            if hasattr(cm, 'explorer_add_btn'):
                cm.explorer_add_btn.show()

            # Restore previous width constraint
            cm.setMinimumWidth(0)
            cm.setMaximumWidth(16777215)
            
            # Restore previous width
            restore_w = getattr(self, '_last_left_panel_width', 280)
            total = sum(self.main_splitter.sizes())
            self.main_splitter.setSizes([restore_w, total - restore_w])

            # Flip button icon → collapse arrow
            if hasattr(cm, 'collapse_panel_btn'):
                cm.collapse_panel_btn.setFixedSize(24, 24)
                cm.collapse_panel_btn.setIcon(
                    get_icon("msc.chevron-left", color='#6b7280')
                )
                cm.collapse_panel_btn.setToolTip("Collapse Sidebar")

            self._sidebar_collapsed = False

    def toggle_maximize(self):
        toggle_maximize_action(self)
        if hasattr(self, "_title_bar"):
            self._title_bar.update_maximize_button()
        self._update_window_border_margins()
        self.update()

    def _is_window_border_visible(self) -> bool:
        """Show the 1px outer frame border only when the window is not maximized/fullscreen."""
        return not (
            getattr(self, "_is_maximized", False)
            or self.isMaximized()
            or self.isFullScreen()
        )

    def _update_window_border_margins(self) -> None:
        """Reserve 1px around the window for the outer border when not maximized."""
        margin = 1 if self._is_window_border_visible() else 0
        self.setContentsMargins(margin, margin, margin, margin)

    def changeEvent(self, event: QEvent) -> None:
        """Keep the maximize button and active/inactive window border in sync."""
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            if hasattr(self, "_title_bar"):
                self._title_bar.update_maximize_button()
            self._update_window_border_margins()
            self.update()
        elif event.type() == QEvent.Type.ActivationChange:
            self.update()

    def paintEvent(self, event) -> None:
        """Draw a crisp 1px outer window border when in normal (restored) state."""
        super().paintEvent(event)
        if not self._is_window_border_visible():
            return
        w, h = self.width(), self.height()
        if w < 2 or h < 2:
            return
        color = QColor(get_window_border_color(getattr(self, "theme", None), self.isActiveWindow()))
        painter = QPainter(self)
        painter.fillRect(0, 0, w, 1, color)
        painter.fillRect(0, h - 1, w, 1, color)
        painter.fillRect(0, 0, 1, h, color)
        painter.fillRect(w - 1, 0, 1, h, color)


    def open_help_url(self, url_string):
        open_help_url_action(self, url_string)

    def update_thread_pool_status(self):
        update_thread_pool_status_action(self)
   
    def show_preferences(self):
        existing = getattr(self, "_preferences_dialog", None)
        if existing is not None:
            if existing.isMinimized():
                existing.showNormal()
            existing.show()
            existing.raise_()
            existing.activateWindow()
            return

        dialog = PreferencesDialog(self)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._preferences_dialog = dialog
        dialog.settings_applied.connect(self._apply_preferences_dict)
        dialog.accepted.connect(
            lambda: self._apply_preferences_dict(dialog.get_settings())
            if dialog.has_pending_changes()
            else None
        )
        dialog.finished.connect(lambda _res: setattr(self, "_preferences_dialog", None))
        dialog.show()

    def _warm_preferences_cache(self) -> None:
        """Asynchronously discover CLI binary candidates in the background so opening Settings is instant."""
        import threading
        from widgets.psql_tool.discovery import get_all_postgres_candidates
        from widgets.sqlplus_tool.discovery import get_sqlplus_candidates

        def _worker() -> None:
            try:
                get_all_postgres_candidates()
            except Exception:
                pass
            try:
                get_sqlplus_candidates()
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True, name="CLIPrewarmThread").start()

    def _apply_preferences_dict(self, settings: dict) -> None:
        self.pg_bin_path = settings.get("pg_bin_path", "")
        self.oracle_bin_path = settings.get("oracle_bin_path", "")
        self.use_wsl = settings.get("use_wsl", False)
        self.wsl_distro = settings.get("wsl_distro", None)
        self.default_connection_id = settings.get("default_connection_id", None)
        self.confirm_tab_close = settings.get("confirm_tab_close", True)
        self.restore_session_on_startup = settings.get("restore_session_on_startup", True)

        # Editor settings
        self.editor_font_family = settings.get("editor_font_family", "Consolas")
        self.editor_font_size = settings.get("editor_font_size", 10)
        self.editor_tab_size = settings.get("editor_tab_size", 4)
        self.editor_word_wrap = settings.get("editor_word_wrap", False)
        self.editor_line_numbers = settings.get("editor_line_numbers", True)
        self.editor_auto_uppercase = settings.get("editor_auto_uppercase", True)
        self.editor_autocomplete = settings.get("editor_autocomplete", True)
        self.editor_highlight_line = settings.get("editor_highlight_line", True)
        self.editor_keyword_casing = settings.get("editor_keyword_casing", "UPPERCASE")
        self.editor_identifier_casing = settings.get("editor_identifier_casing", "Preserve (As-is)")
        self.editor_auto_close_chars = settings.get("editor_auto_close_chars", True)
        self.editor_auto_indent = settings.get("editor_auto_indent", True)

        # Execution settings
        self.query_timeout_sec = settings.get("query_timeout_sec", 300)
        if hasattr(self, "worksheet_manager") and hasattr(self.worksheet_manager, "QUERY_TIMEOUT"):
            self.worksheet_manager.QUERY_TIMEOUT = self.query_timeout_sec * 1000
        self.default_row_limit = settings.get("default_row_limit", "No Limit")

        # Results & Grid settings
        self.grid_null_text = settings.get("grid_null_text", "NULL")
        self.grid_datetime_format = settings.get("grid_datetime_format", "YYYY-MM-DD HH:mm:ss")
        self.grid_page_size = settings.get("grid_page_size", "100")
        self.grid_show_row_numbers = settings.get("grid_show_row_numbers", True)
        self.grid_copy_headers = settings.get("grid_copy_headers", True)

        self._apply_grid_preferences_to_all_tabs()

        # AI settings
        self.ai_provider = settings.get("ai_provider", "OpenAI")
        self.ai_model = settings.get("ai_model", "")
        self.ai_api_key = settings.get("ai_api_key", "")
        self.ai_base_url = settings.get("ai_base_url", "")

        self._apply_editor_preferences_to_all_tabs()

        new_theme = settings.get("theme", "Light")
        if getattr(self, "theme", "Light") != new_theme:
            self.theme = new_theme
            setup_theme(QApplication.instance(), new_theme)
            self.update()

        old_flags = normalize_feature_flags(getattr(self, "feature_flags", None))
        new_flags = normalize_feature_flags(settings.get("feature_flags"))
        connectors_changed = any(
            old_flags.get(k) != new_flags.get(k) for k in CONNECTOR_FEATURE_KEYS
        )
        self.feature_flags = new_flags
        self.apply_feature_flags(refresh_connections=connectors_changed)

        # Save user preferences immediately to settings/settings.json
        save_user_settings(self, self.SETTINGS_FILE)

    def is_feature_enabled(self, key: str) -> bool:
        """Return True if the specified feature flag key is enabled."""
        return check_feature_flag(self.feature_flags, key)

    @staticmethod
    def _set_action_feature_state(action: QAction | None, enabled: bool) -> None:
        if action is None:
            return
        action.setVisible(enabled)
        action.setEnabled(enabled)

    def _apply_feature_flags_to_worksheets(self) -> None:
        ai_on = self.is_feature_enabled("ai_assistant")
        optimizer_on = self.is_feature_enabled("sql_optimizer")
        wm = getattr(self, "worksheet_manager", None)
        if wm:
            self._set_action_feature_state(getattr(wm, "ws_explain_ai_action", None), ai_on)
            self._set_action_feature_state(getattr(wm, "ws_optimize_action", None), optimizer_on)
            self._set_action_feature_state(getattr(wm, "ws_optimize_batch_action", None), optimizer_on)

        for i in range(self.tab_widget.count()):
            tab = self.tab_widget.widget(i)
            toolbar = getattr(tab, "toolbar_widget", None)
            if toolbar and hasattr(toolbar, "apply_feature_flags"):
                toolbar.apply_feature_flags(self.feature_flags)
            ai_panel = getattr(tab, "ai_chat_panel", None)
            if ai_panel and not ai_on:
                ai_panel.hide()

    def _close_disabled_feature_tabs(self) -> None:
        disabled_indices = []
        for i in range(self.tab_widget.count()):
            widget = self.tab_widget.widget(i)
            feature_key = get_widget_feature_key(widget)
            if feature_key and not self.is_feature_enabled(feature_key):
                disabled_indices.append(i)

        if not disabled_indices:
            return

        if len(disabled_indices) >= self.tab_widget.count():
            self.add_tab()

        for i in reversed(disabled_indices):
            widget = self.tab_widget.widget(i)
            if widget is not None and hasattr(widget, "cleanup"):
                widget.cleanup()
            if widget is self.dashboard_widget:
                self.dashboard_widget = None
            self.tab_widget.removeTab(i)
            if widget is not None:
                widget.deleteLater()
        self.renumber_tabs()

    def apply_feature_flags(self, refresh_connections: bool = False) -> None:
        """Apply current feature toggles across menus, toolbars, workbenches, and explorers."""
        action_feature_map = (
            ("execution_plan", ("explain_action", "explain_analyze_action", "explain_plan_action")),
            ("sql_optimizer", ("optimize_action",)),
            ("erd_designer", ("action_new_erd",)),
            ("workspace_dashboard", ("dashboard_action",)),
            ("object_inspector", ("properties_tool_action", "statistics_tool_action")),
            ("schema_compare", ("schema_diff_tool_action",)),
            ("object_describe", ("describe_object_action", "quick_describe_action", "describe_query_action")),
            ("connector_oracle", ("oracle_help_action",)),
        )
        for key, attrs in action_feature_map:
            enabled = self.is_feature_enabled(key)
            for attr in attrs:
                self._set_action_feature_state(getattr(self, attr, None), enabled)

        psql_on = self.is_feature_enabled("terminal_psql")
        sqlplus_on = self.is_feature_enabled("terminal_sqlplus")
        for attr, enabled in (
            ("execute_usql_action", psql_on),
            ("execute_sqlplus_action", sqlplus_on),
        ):
            act = getattr(self, attr, None)
            if act is not None:
                act.setVisible(enabled)
                if not enabled:
                    act.setEnabled(False)
        if psql_on or sqlplus_on:
            self._update_cli_action_states()

        cm = getattr(self, "connection_manager", None)
        if cm and hasattr(cm, "collapsed_new_erd_btn"):
            cm.collapsed_new_erd_btn.setVisible(self.is_feature_enabled("erd_designer"))

        self._close_disabled_feature_tabs()
        self._apply_feature_flags_to_worksheets()

        if refresh_connections and cm:
            cm._save_tree_expansion_state()
            cm.load_data()
            cm._restore_tree_expansion_state()
            if hasattr(self, "worksheet_manager"):
                self.worksheet_manager.refresh_all_comboboxes()

    def _apply_editor_preferences_to_all_tabs(self):
        """Broadcasts current editor preferences to all open worksheet CodeEditors."""
        from widgets.worksheet.code_editor import CodeEditor
        prefs = {
            "editor_font_family": self.editor_font_family,
            "editor_font_size": self.editor_font_size,
            "editor_tab_size": self.editor_tab_size,
            "editor_word_wrap": self.editor_word_wrap,
            "editor_line_numbers": self.editor_line_numbers,
            "editor_auto_uppercase": self.editor_auto_uppercase,
            "editor_autocomplete": self.editor_autocomplete,
            "editor_highlight_line": self.editor_highlight_line,
            "editor_keyword_casing": getattr(self, "editor_keyword_casing", "UPPERCASE"),
            "editor_identifier_casing": getattr(self, "editor_identifier_casing", "Preserve (As-is)"),
            "editor_auto_close_chars": getattr(self, "editor_auto_close_chars", True),
            "editor_auto_indent": getattr(self, "editor_auto_indent", True),
        }
        for i in range(self.tab_widget.count()):
            tab = self.tab_widget.widget(i)
            editor = tab.findChild(CodeEditor, "query_editor")
            if editor:
                editor.apply_preferences(prefs)

    def _apply_grid_preferences_to_all_tabs(self):
        """Updates row numbers visibility and table settings across open results tables."""
        import datetime
        from PySide6.QtCore import QSortFilterProxyModel
        from PySide6.QtWidgets import QTableView
        from widgets.results_view.value_state import format_datetime_value

        show_row_numbers = bool(getattr(self, "grid_show_row_numbers", True))
        null_text = getattr(self, "grid_null_text", "NULL")
        if null_text is None:
            null_text = "NULL"
        dt_format = getattr(self, "grid_datetime_format", "YYYY-MM-DD HH:mm:ss")

        for i in range(self.tab_widget.count()):
            tab = self.tab_widget.widget(i)
            tables = tab.findChildren(QTableView, "results_table")
            for table in tables:
                table.verticalHeader().setVisible(show_row_numbers)
                model = table.model()
                source_model = (
                    model.sourceModel() if isinstance(model, QSortFilterProxyModel) else model
                )
                if hasattr(source_model, "item") and source_model.rowCount() <= 5000:
                    for row in range(source_model.rowCount()):
                        for col in range(source_model.columnCount()):
                            item = source_model.item(row, col)
                            if item is None:
                                continue
                            edit_data = item.data(Qt.ItemDataRole.UserRole)
                            if isinstance(edit_data, dict):
                                if edit_data.get("is_db_null"):
                                    item.setData(str(null_text), Qt.ItemDataRole.DisplayRole)
                                elif isinstance(edit_data.get("raw_val"), (datetime.datetime, datetime.date)):
                                    formatted_dt = format_datetime_value(edit_data["raw_val"], dt_format)
                                    item.setData(formatted_dt, Qt.ItemDataRole.DisplayRole)
                table.viewport().update()

    def show_login(self):
        if LoginDialog is None or not self.is_feature_enabled("auth_sso"):
            return
        dialog = LoginDialog(self)
        dialog.exec()

    def show_login_menu(self, anchor):
        if (
            self.isMinimized()
            or AccountMenu is None
            or self.auth_session is None
            or not self.is_feature_enabled("auth_sso")
        ):
            return
        menu = AccountMenu(
            parent=self,
            signed_in=self.auth_session.is_signed_in,
            display_name=self.auth_session.display_name,
            email=(self.auth_session.user or {}).get("email", ""),
            on_google=self._sign_in_google,
            on_email=self.show_login,
            on_sign_out=self._sign_out,
        )
        menu.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
        menu.setWindowFlag(Qt.WindowType.NoDropShadowWindowHint, True)
        menu.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        menu.exec(self._menu_position_within_window(menu, anchor))

    def _menu_position_within_window(self, menu, anchor):
        """Place the account panel left of its anchor and inside the app window."""
        window_rect = self.geometry()
        menu_size = menu.sizeHint()
        anchor_bottom_right = anchor.mapToGlobal(
            QPoint(anchor.width(), anchor.height())
        )
        pos = QPoint(
            anchor_bottom_right.x() - menu_size.width(),
            anchor_bottom_right.y(),
        )
        pos.setX(
            max(window_rect.left(), min(pos.x(), window_rect.right() - menu_size.width() + 1))
        )
        pos.setY(
            max(window_rect.top(), min(pos.y(), window_rect.bottom() - menu_size.height() + 1))
        )
        return pos

    def _sign_in_google(self) -> None:
        if GoogleSignInWorker is None or self.auth_session is None or not self.is_feature_enabled("auth_sso"):
            return
        if self._google_worker is not None and self._google_worker.isRunning():
            return
        self._google_worker = GoogleSignInWorker(self.auth_session, parent=self)
        self._google_worker.completed.connect(self._on_google_completed)
        self._google_worker.start()
        self._google_progress = QProgressDialog(
            "Waiting for browser...\nComplete Google sign-in to continue.",
            "Cancel",
            0,
            0,
            self,
        )
        self._google_progress.setWindowTitle("Google sign-in")
        self._google_progress.setWindowModality(Qt.WindowModality.WindowModal)
        self._google_progress.setMinimumDuration(0)
        self._google_progress.canceled.connect(self._google_worker.cancel)
        self._google_progress.show()

    def _on_google_completed(self, success: bool, message: str) -> None:
        if self._google_progress is not None:
            self._google_progress.close()
            self._google_progress = None
        if not success and message:
            QMessageBox.warning(self, "Google sign-in", message)

    def _sign_out(self) -> None:
        self.auth_session.sign_out()

    def _on_auth_state_changed(self, signed_in: bool) -> None:
        self._title_bar.set_user_state(self.auth_session)
   

    def _on_external_file_modified(self, file_path: str) -> None:
        """Reload an open SQL editor when its backing file changes on disk."""
        norm_target = os.path.normcase(os.path.abspath(file_path))
        for i in range(self.tab_widget.count()):
            tab = self.tab_widget.widget(i)
            editor = self._get_editor_for_tab(tab) if hasattr(self, "_get_editor_for_tab") else None
            if not editor:
                continue
            cur_path = getattr(editor, "current_file_path", None)
            if not cur_path or os.path.normcase(os.path.abspath(cur_path)) != norm_target:
                continue
            if editor.document().isModified():
                reply = QMessageBox.question(
                    self,
                    "File Modified Externally",
                    f"'{os.path.basename(file_path)}' was modified outside the editor.\n\nReload from disk and discard unsaved changes?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    return
            try:
                with open(file_path, "r", encoding="utf-8") as fh:
                    editor.setPlainText(fh.read())
                editor.document().setModified(False)
                self.status.showMessage(f"Reloaded externally modified file: {os.path.basename(file_path)}", 4000)
            except Exception as exc:
                self.status.showMessage(f"Failed to reload {os.path.basename(file_path)}: {exc}", 4000)

    def closeEvent(self, event):
        """Confirm exit and save session state."""
        # Prompt for unsaved changes across all open worksheets before exiting
        if hasattr(self, "results_manager") and hasattr(self.results_manager, "check_unsaved_changes_before_action"):
            for i in range(self.tab_widget.count()):
                tab = self.tab_widget.widget(i)
                if tab and not self.results_manager.check_unsaved_changes_before_action(tab, "exiting the application"):
                    event.ignore()
                    return

        active_queries = len(self.worksheet_manager.running_queries)

        if active_queries > 0:
            msg = f"There are {active_queries} active queries running.\n\nAre you sure you want to quit and cancel them?"
        else:
            msg = "Are you sure you want to exit the application?"

        msg_box = QMessageBox(self)
        msg_box.setWindowTitle("Confirm Exit")
        msg_box.setText(msg)
        msg_box.setIcon(QMessageBox.Icon.Question)
        
        yes_btn = msg_box.addButton("Yes", QMessageBox.ButtonRole.YesRole)
        no_btn = msg_box.addButton("No", QMessageBox.ButtonRole.NoRole)
        msg_box.setDefaultButton(no_btn)

        if self.isMinimized():
            self.showNormal()
        self.raise_()
        self.activateWindow()

        msg_box.exec()

        if msg_box.clickedButton() == yes_btn:
            save_main_window_session(self, self.SESSION_FILE)

            # Cancel all running queries before exit
            for tab, runner in list(self.worksheet_manager.running_queries.items()):
                try:
                    runner.cancel()
                except Exception:
                    pass
            for tab, session in list(getattr(self.worksheet_manager, "tab_transactions", {}).items()):
                try:
                    session.rollback()
                except Exception:
                    pass
            if hasattr(self.worksheet_manager, "tab_transactions"):
                self.worksheet_manager.tab_transactions.clear()

            if hasattr(self, "connection_manager") and hasattr(self.connection_manager, "cleanup"):
                try:
                    self.connection_manager.cleanup()
                except Exception:
                    pass

            # Cleanly stop tab background QThreads (Dashboard, ERD, AI) and auth worker
            for i in range(self.tab_widget.count()):
                tab = self.tab_widget.widget(i)
                if tab and hasattr(tab, "cleanup"):
                    tab.cleanup()
                ai_panel = getattr(tab, "ai_chat_panel", None) if tab else None
                if ai_panel and hasattr(ai_panel, "cleanup"):
                    ai_panel.cleanup()
            if hasattr(self, "auth_session") and hasattr(self.auth_session, "cleanup"):
                self.auth_session.cleanup()

            # Close all PostgreSQL connection pools
            try:
                db.close_all_postgres_pools()
            except Exception as e:
                print(f"Error closing connection pools: {e}")

            # Close any external CLI terminals (psql / SQL*Plus) with the app
            try:
                from widgets.tools.cli_launcher import close_cli_terminals
                close_cli_terminals(self)
            except Exception as e:
                print(f"Error closing CLI terminals: {e}")

            # Wait briefly for any global and dedicated QThreadPool workers to finish before exit
            for pool in (
                self.thread_pool,
                getattr(self, "schema_thread_pool", None),
                getattr(self, "export_thread_pool", None),
            ):
                if pool is not None:
                    try:
                        pool.waitForDone(1500)
                    except Exception:
                        pass

            event.accept()
        else:
            event.ignore()

    def restore_session_state(self):
        """Restore tabs and connections from saved session."""
        restore_main_window_session(self, self.SESSION_FILE)

    #SCHEMA / CONNECTION MANAGER DELEGATIONS

    def load_postgres_schema(self, conn_data):
        self.connection_manager.load_postgres_schema(conn_data)

    def load_sqlite_schema(self, conn_data):
        self.connection_manager.load_sqlite_schema(conn_data)

    def load_csv_schema(self, conn_data):
        self.connection_manager.load_csv_schema(conn_data)

    def load_servicenow_schema(self, conn_data):
        self.connection_manager.load_servicenow_schema(conn_data)

    def load_tables_on_expand(self, index):
        self.connection_manager.table_details_loader.load_tables_on_expand(index)

    def show_schema_context_menu(self, position):
        self.connection_manager.show_schema_context_menu(position)

    def show_table_properties(self, item_data, table_name):
        self.connection_manager.connection_actions.show_table_properties(item_data, table_name)

    def query_table_rows(self, item_data, table_name, limit=None, execute_now=True, order=None):
        self.connection_manager.connection_actions.query_table_rows(item_data, table_name, limit=limit, execute_now=execute_now, order=order)

    def count_table_rows(self, item_data, table_name):
        self.connection_manager.connection_actions.count_table_rows(item_data, table_name)

    def open_query_tool_for_table(self, item_data, display_name):
        self.connection_manager.connection_actions.open_query_tool_for_table(item_data, display_name)

    def script_table_as_create(self, item_data, table_name):
        self.connection_manager.script_generator.script_table_as_create(item_data, table_name)

    def script_table_as_insert(self, item_data, table_name):
        self.connection_manager.script_generator.script_table_as_insert(item_data, table_name)

    def script_table_as_update(self, item_data, table_name):
        self.connection_manager.script_generator.script_table_as_update(item_data, table_name)

    def script_table_as_delete(self, item_data, table_name):
        self.connection_manager.script_generator.script_table_as_delete(item_data, table_name)

    def script_table_as_select(self, item_data, table_name):
        self.connection_manager.script_generator.script_table_as_select(item_data, table_name)

    def delete_table(self, item_data, table_name):
        self.connection_manager.connection_actions.delete_table(item_data, table_name)

    def delete_sequence(self, item_data, seq_name):
        self.connection_manager.connection_actions.delete_sequence(item_data, seq_name)

    def script_sequence_as_create(self, item_data, seq_name):
        self.connection_manager.script_generator.script_sequence_as_create(item_data, seq_name)

    def script_function_as_create(self, item_data, func_name):
        self.connection_manager.script_generator.script_function_as_create(item_data, func_name)

    def delete_function(self, item_data, func_name):
        self.connection_manager.connection_actions.delete_function(item_data, func_name)

    def open_create_function_template(self, item_data):
        self.connection_manager.script_generator.open_create_function_template(item_data)

    def open_create_trigger_function_template(self, item_data):
        self.connection_manager.script_generator.open_create_trigger_function_template(item_data)

    def script_language_as_create(self, item_data, lan_name):
        self.connection_manager.script_generator.script_language_as_create(item_data, lan_name)

    def delete_language(self, item_data, lan_name):
        self.connection_manager.connection_actions.delete_language(item_data, lan_name)

    def drop_extension(self, item_data, ext_name, cascade=False):
        self.connection_manager.connection_actions.drop_extension(item_data, ext_name, cascade=cascade)

    def create_extension_dialog(self, item_data):
        self.connection_manager.connection_actions.create_extension_dialog(item_data)

    def create_fdw_template(self, item_data):
        self.connection_manager.connection_actions.create_fdw_template(item_data)

    def create_foreign_server_template(self, item_data):
        self.connection_manager.connection_actions.create_foreign_server_template(item_data)

    def create_user_mapping_template(self, item_data):
        self.connection_manager.connection_actions.create_user_mapping_template(item_data)

    def import_foreign_schema_dialog(self, item_data):
        self.connection_manager.connection_actions.import_foreign_schema_dialog(item_data)

    def drop_fdw(self, item_data):
        self.connection_manager.connection_actions.drop_fdw(item_data)

    def drop_foreign_server(self, item_data):
        self.connection_manager.connection_actions.drop_foreign_server(item_data)

    def drop_user_mapping(self, item_data):
        self.connection_manager.connection_actions.drop_user_mapping(item_data)

    def export_schema_table_rows(self, item_data, table_name):
        self.connection_manager.connection_actions.export_schema_table_rows(item_data, table_name)

    def open_create_table_template(self, item_data, table_name=None):
        self.connection_manager.connection_actions.open_create_table_template(item_data, table_name=table_name)

    def open_create_view_template(self, item_data):
        self.connection_manager.connection_actions.open_create_view_template(item_data)

    def show_error_popup(self, msg):
        self.connection_manager.show_error_popup(msg)

    def _execute_simple_sql(self, item_data, sql):
        self.connection_manager.connection_actions.execute_simple_sql(item_data, sql)

    def _open_script_in_editor(self, item_data, sql):
        self.connection_manager.script_generator.open_script_in_editor(item_data, sql)

    # RESULTS MANAGER DELEGATIONS

    def handle_query_result(self, target_tab, output_mode, output_tab_index, conn_data, query, results, columns, row_count, elapsed_time, is_select_query):
        self.worksheet_manager.handle_query_result(target_tab, output_mode, output_tab_index, conn_data, query, results, columns, row_count, elapsed_time, is_select_query)

    def show_results_context_menu(self, position):
        self.results_manager.show_results_context_menu(position)

    def export_result_rows(self, table_view):
        self.results_manager.export_result_rows(table_view)

    def _initialize_processes_model(self, tab_content):
        self.results_manager._initialize_processes_model(tab_content)

    def switch_to_processes_view(self):
        self.results_manager.switch_to_processes_view()

    def get_current_tab_processes_model(self):
        return self.results_manager.get_current_tab_processes_model()

    def handle_process_started(self, process_id, data):
        self.results_manager.handle_process_started(process_id, data)

    def handle_process_finished(self, process_id, message, time_taken, row_count):
        if hasattr(self, "_active_processes") and process_id in self._active_processes:
            del self._active_processes[process_id]
        self.results_manager.handle_process_finished(process_id, message, time_taken, row_count)

    def handle_process_error(self, process_id, error_message):
        if hasattr(self, "_active_processes") and process_id in self._active_processes:
            del self._active_processes[process_id]
        self.results_manager.handle_process_error(process_id, error_message)

    def handle_process_output(self, process_id, text):
        self.results_manager.handle_process_output(process_id, text)

    def refresh_processes_view(self):
        self.results_manager.refresh_processes_view()

    def update_page_label(self, target_tab, row_count):
        self.results_manager.update_page_label(target_tab, row_count)

    def stop_spinner(self, target_tab, success=True, target_index=0):
        self.results_manager.stop_spinner(target_tab, success=success, target_index=target_index)

    # WORKSHEET MANAGER DELEGATIONS

    def update_timer_label(self, label, tab):
        self.worksheet_manager.update_timer_label(label, tab)

    def handle_query_error(self, current_tab, output_tab_index, conn_data, query, row_count, elapsed_time, error_message):
        self.worksheet_manager.handle_query_error(current_tab, output_tab_index, conn_data, query, row_count, elapsed_time, error_message)

    def handle_query_timeout(self, tab, runnable):
        self.worksheet_manager.handle_query_timeout(tab, runnable)

    def show_info(self, text, parent=None):
        self.worksheet_manager.show_info(text, parent=parent)

    def save_query_to_history(self, conn_data, query, status, rows, duration):
        self.worksheet_manager.save_query_to_history(conn_data, query, status, rows, duration)

    def explain_code_using_ai(self):
        if not self.is_feature_enabled("ai_assistant"):
            return
        self.worksheet_manager.explain_code_using_ai()

