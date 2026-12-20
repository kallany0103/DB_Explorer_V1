import os
import time
import datetime as _dt
from datetime import datetime

from ui.icons import get_icon
import pyqtgraph as pg
from PySide6.QtCore import Qt, QTimer, QObject, Signal, QThread, QSize
from PySide6.QtGui import QFont, QColor, QPainter
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

import db
from db.connectors import is_postgres as _is_postgres_code, normalize_connector_code
from widgets.dashboard.logs_widget import LogsWidget
from widgets.dashboard.state_widget import StateWidget, StateWorker

class DashboardWidget(QWidget):
    feature_key = "workspace_dashboard"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("dashboardWidget")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.refresh_timer = QTimer(self)
        self.refresh_timer.timeout.connect(self.request_stats_update)
        
        self.prev_stats = None
        self.prev_time = None
        self.current_conn_data = None
        self.last_processed_conn = None
        self._dying_workers = []
        self.setup_ui()
        self.request_stats_update() # Initial call to set labels immediately
        self.refresh_timer.start(1000) # 1 second refresh for activity
       
        app = QApplication.instance()
        if app:
            app.aboutToQuit.connect(self.cleanup)

    def setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # Tab Widget
        self.tabs = QTabWidget()
        self.tabs.setObjectName("dashboard_tabs")
        self.tabs.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.tabs.setIconSize(QSize(15, 15))

        # 1. Activity Tab
        self.activity_tab = QWidget()
        self.setup_activity_ui()
        self.tabs.addTab(self.activity_tab, get_icon('msc.pulse', color="#0284C7"), "Activity")

        # 2. State Tab
        self.state_widget = StateWidget()
        self.state_widget.refresh_requested.connect(self.refresh_requested)
        self.tabs.addTab(self.state_widget, get_icon('msc.database', color="#64748B"), "State")

        # 3. Logs Tab
        self.logs_widget = LogsWidget()
        self.tabs.addTab(self.logs_widget, get_icon('msc.file-text', color="#64748B"), "Logs")

        self.tabs.currentChanged.connect(self._on_tab_changed)
        layout.addWidget(self.tabs)
    

    def closeEvent(self, event):
        self.cleanup()
        super().closeEvent(event)

    def _retire_worker(self, worker):
        """Gracefully stop a worker, keeping it alive until its thread exits."""
        if worker is None:
            return
        self._dying_workers.append(worker)
        worker.stop()
        try:
            worker.finished.disconnect()
        except Exception:
            pass
        worker.finished.connect(lambda *_: self._dying_workers.remove(worker)
                                if worker in self._dying_workers else None)
        worker.finished.connect(worker.deleteLater)

    def cleanup(self):
        if hasattr(self, 'refresh_timer'):
            self.refresh_timer.stop()

        if hasattr(self, 'logs_widget') and hasattr(self.logs_widget, 'cleanup'):
            self.logs_widget.cleanup()

        # Stop active worker and wait for it to exit cleanly
        if hasattr(self, 'dashboard_worker') and self.dashboard_worker is not None and self.dashboard_worker.isRunning():
            self.dashboard_worker.stop()
            self.dashboard_worker.wait(5000)  # Wait up to 5 seconds
        
        # Also wait for any retiring workers that haven't finished yet
        for w in list(self._dying_workers):
            if w.isRunning():
                w.wait(3000)

    def hideEvent(self, event):
        if hasattr(self, 'refresh_timer'):
            self.refresh_timer.stop()
        super().hideEvent(event)

    def showEvent(self, event):
        if hasattr(self, 'refresh_timer'):
            self.refresh_timer.start(1000)
    def refresh_requested(self, *args):
        """Triggered by the manual refresh button or state tab refresh."""
        self.request_stats_update(manual=True)

    def log_query(self, conn_data: dict, query: str, status: str,
                  duration: float, rows: int):
        """Append a query log entry to the Logs tab.

        Called from the query result / error handlers so that every executed
        query shows up in the Dashboard Logs tab in real time.
        """
       
        entry = {
            "timestamp": _dt.datetime.now(),
            "conn_name": conn_data.get("name", conn_data.get("short_name", "")),
            "database":  conn_data.get("database") or conn_data.get("db_path", ""),
            "status":    status,
            "duration":  float(duration or 0),
            "rows":      int(rows or 0),
            "query":     str(query or "").strip(),
            "conn_data": conn_data,
        }
        self.logs_widget.append_log_entry(entry)

    def _update_tab_icons(self, active_index: int):
        tab_icons = [
            ("msc.pulse", 0),
            ("msc.database", 1),
            ("msc.file-text", 2),
        ]
        for icon_name, idx in tab_icons:
            if idx < self.tabs.count():
                color = "#0284C7" if idx == active_index else "#64748B"
                self.tabs.setTabIcon(idx, get_icon(icon_name, color=color))

    def _on_tab_changed(self, index):
        self._update_tab_icons(index)
        if self.tabs.widget(index) == self.state_widget:
            self.request_stats_update(manual=True)
        elif self.tabs.widget(index) == self.logs_widget:
            # Sync connection scope when user switches to Logs tab
            self.logs_widget.set_current_connection(self.current_conn_data)

    def setup_activity_ui(self):
        main_layout = QVBoxLayout(self.activity_tab)
        main_layout.setContentsMargins(16, 16, 16, 16)
        main_layout.setSpacing(16)
        
        # Grid for charts - 6 column grid to allow 2-chart and 3-chart rows
        grid_layout = QGridLayout()
        grid_layout.setSpacing(16)
        
        # Sessions chart - show Total/Active/Idle legends
        self.sessions_chart = LiveChartWidget(
            "Database sessions",
            ["Total", "Active", "Idle"],
            ["#3b82f6", "#f59e0b", "#10b981"]
        )
        self.tps_chart = LiveChartWidget(
            "Transactions", 
            ["Transactions", "Commits", "Rollbacks"], 
            ["#1f77b4", "#f59e0b", "#ef4444"] # blue, orange, red
        )


        
        # Delta counts instead of rates for better row-level visibility
        self.tuples_in_chart = LiveChartWidget("Tuples In", ["Inserts", "Updates", "Deletes"], ["#1f77b4", "#f59e0b", "#10b981"])
        self.tuples_out_chart = LiveChartWidget("Tuples Out", ["Fetched", "Returned"], ["#1f77b4", "#f59e0b"])
        self.block_io_chart = LiveChartWidget("Block I/O (Count)", ["Reads", "Hits"], ["#1f77b4", "#f59e0b"])
        
        # Row 0: 2 charts (each spans 3 columns)
        grid_layout.addWidget(self.sessions_chart, 0, 0, 1, 3)
        grid_layout.addWidget(self.tps_chart, 0, 3, 1, 3)
        
        # Row 1: 3 charts (each spans 2 columns)
        grid_layout.addWidget(self.tuples_in_chart, 1, 0, 1, 2)
        grid_layout.addWidget(self.tuples_out_chart, 1, 2, 1, 2)
        grid_layout.addWidget(self.block_io_chart, 1, 4, 1, 2)
        
        # Grid for charts ... (code removed for brevity, will replace carefully)
        
        main_layout.addLayout(grid_layout)
        main_layout.addStretch()

    def request_stats_update(self, manual=False):
        main_window = None
        curr = self
        while curr:
            if curr.__class__.__name__ == "MainWindow":
                main_window = curr
                break
            curr = curr.parent()
        
        if not main_window or not hasattr(main_window, "connection_manager"):
            return

        cm = main_window.connection_manager
        
        # 1. Detect Selection Type and get conn_data
        index = cm.tree.currentIndex()
        if not index.isValid():
            return

        source_idx = cm.proxy_model.mapToSource(index)
        item = cm.model.itemFromIndex(source_idx)
        if not item:
            return
        depth = cm.get_item_depth(item)
        
        conn_data = None
        current_db_only = False

        if depth == 3:
            # Connection level
            conn_data = item.data(Qt.ItemDataRole.UserRole)
            self.current_conn_data = conn_data
            current_db_only = True
        else:
            # depth 1, 2 or unknown -> placeholder state
            conn_data = None

        # Always ensure charts are visible
        self.sessions_chart.setVisible(True)
        self.tps_chart.setVisible(True)
        self.tuples_in_chart.setVisible(True)
        self.tuples_out_chart.setVisible(True)
        self.block_io_chart.setVisible(True)

        if not conn_data:
            self.current_conn_data = None
            self.last_processed_conn = None
            self.prev_stats = None
            self.prev_time = None
            if hasattr(self, 'dashboard_worker'):
                self._retire_worker(self.dashboard_worker)
                self.dashboard_worker = None
            self.sessions_chart.title_lbl.setText("Sessions")
            self.tps_chart.title_lbl.setText("Transactions")
            self.reset_all_charts()
            self.logs_widget.set_current_connection(None)
            return

        # Show/Hide State tab based on connection type
        db_type_val = normalize_connector_code(conn_data.get("db_type"))
        is_postgres = _is_postgres_code(db_type_val)
        is_sqlite = db_type_val == "SQLITE"
        
        self.state_widget.set_db_type(db_type_val)
        
        # Track connection change to clear charts
        if not hasattr(self, 'last_processed_conn') or self.last_processed_conn != conn_data:
            self.last_processed_conn = conn_data
            self.prev_stats = None
            self.prev_time = None
            self.reset_all_charts()
            manual = True # Force a state refresh for the new connection
            # Also update Logs tab immediately on connection change,
            # regardless of whether it is the currently visible tab.
            self.logs_widget.set_current_connection(conn_data)

        has_live_metrics = is_postgres or is_sqlite
        
        if not has_live_metrics:
            return

        # State tab is now supported for both PostgreSQL and SQLite
        self.tabs.setTabVisible(1, True)

        # 2. Activity Stats Update (Use persistent worker)
        if hasattr(self, 'dashboard_worker') and self.dashboard_worker is not None and self.dashboard_worker.isRunning():
            # Simply update the existing worker's targets
            self.dashboard_worker.update_connection(conn_data, current_db_only)
        else:
            if hasattr(self, 'dashboard_worker'):
                self._retire_worker(self.dashboard_worker)
                self.dashboard_worker = None
            # Start a fresh worker (no Qt parent — lifetime managed by self)
            self.dashboard_worker = DashboardWorker(conn_data, current_db_only)
            self.dashboard_worker.finished.connect(self.update_dashboard_stats)
            self.dashboard_worker.start()

        # 3. State Details Update 
        # Only if: (State tab is active AND manual requested)
        now_ts = time.time()
        
        is_state_active = self.tabs.currentWidget() == self.state_widget
        # Disable automatic refresh as per user request (only refresh when manual is True)
        should_refresh_state = manual

        if should_refresh_state and is_state_active:
            self.last_state_refresh = now_ts
            self.state_widget.conn_data = conn_data
            
            local_sessions = None
            if is_sqlite:
                local_sessions = self.get_sqlite_session_details_list(conn_data.get("db_path"))
            
            state_worker = StateWorker(conn_data, self.state_widget.active_checkbox.isChecked(), local_sessions=local_sessions)
            state_worker.signals.finished.connect(self.state_widget.update_state)
            state_worker.signals.error.connect(lambda err: print(f"Dashboard state worker error: {err}"))
            main_window.thread_pool.start(state_worker)
        
        # Update chart titles dynamically
        prefix = "Sessions"
        tps_prefix = "Transactions"
        if depth == 3:
            prefix = f"Sessions for: {item.text()}"
            tps_prefix = f"TPS for: {item.text()}"
        elif depth == 2:
            prefix = f"Server Sessions: {item.text()}"
            tps_prefix = f"Server TPS: {item.text()}"
            
        self.sessions_chart.title_lbl.setText(prefix)
        self.tps_chart.title_lbl.setText(tps_prefix)
        
            
    def get_local_postgres_sessions(self, db_name):
        """Counts open and active worksheets for a specific PostgreSQL database."""
        main_window = self._get_main_window()
        if not main_window or not hasattr(main_window, 'tab_widget'):
            return 0, 0
            
        total = 0
        active = 0
        target_db = str(db_name).lower().strip() if db_name else ""
        for i in range(main_window.tab_widget.count()):
            tab = main_window.tab_widget.widget(i)
            # Search for the combo box specifically in the worksheet tab
            combo = tab.findChild(QComboBox, "db_combo_box")
            if combo:
                data = combo.currentData()
                if isinstance(data, dict):
                    tab_db = str(data.get('database', '')).lower().strip()
                    if tab_db == target_db:
                        total += 1
                        # Check if query is running in this tab
                        if hasattr(main_window, 'worksheet_manager'):
                            if tab in main_window.worksheet_manager.running_queries:
                                active += 1
        return total, active

    def reset_all_charts(self):
        """Wipes all data from charts and tables when switching databases."""
        charts = [
            self.sessions_chart, self.tps_chart, 
            self.tuples_in_chart, self.tuples_out_chart, self.block_io_chart
        ]
        for chart_widget in charts:
            if hasattr(chart_widget, 'chart_view'):
                chart_widget.chart_view.reset_series()
        
        # Also clear the State tab tables
        if hasattr(self, 'state_widget'):
            self.state_widget.clear_state()
        

    def get_local_sqlite_sessions(self, db_path):
        if not db_path:
            return 1, 1, 0
            
        main_window = self._get_main_window()
        if not main_window or not hasattr(main_window, 'tab_widget'):
            return 1, 1, 0
            
        total = 0
        active = 0
        target_path = os.path.normpath(db_path).lower()
     
        for i in range(main_window.tab_widget.count()):
            tab = main_window.tab_widget.widget(i)
            # Find the connection combo in this tab
            combo = tab.findChild(QComboBox, "db_combo_box")
            if combo:
                data = combo.currentData()
                if isinstance(data, dict):
                    path = data.get('db_path')
                    if path and os.path.normpath(path).lower() == target_path:
                        total += 1
                        # Check if this tab is running a query in WorksheetManager
                        if hasattr(main_window, 'worksheet_manager'):
                            if tab in main_window.worksheet_manager.running_queries:
                                active += 1
        
        # Return exact counts based on open worksheets
        return total, active, max(total - active, 0)

    def get_sqlite_session_details_list(self, db_path):
        """Collects detailed session info for SQLite worksheets to show in the State tab."""
        if not db_path:
            return []
            
        main_window = self._get_main_window()
        if not main_window or not hasattr(main_window, 'tab_widget'):
            return []
            
        sessions = []

        target_path = os.path.normpath(db_path).lower()
    
        for i in range(main_window.tab_widget.count()):
            tab = main_window.tab_widget.widget(i)
            # Find the connection combo in this tab
            combo = tab.findChild(QComboBox, "db_combo_box")
            if combo:
                data = combo.currentData()
                if isinstance(data, dict):
                    path = data.get('db_path')
                    if path and os.path.normpath(path).lower() == target_path:
                        pid = os.getpid() # Current app process
                        source = main_window.tab_widget.tabText(i)
                        
                        is_running = False
                        if hasattr(main_window, 'worksheet_manager'):
                            if tab in main_window.worksheet_manager.running_queries:
                                is_running = True
                                
                        state = "Active" if is_running else "Idle"
                        
                        # Try to get query text if available
                        last_query = ""
                        # Searching for the editor in the worksheet
                        editor = tab.findChild(QPlainTextEdit)
                        if editor:
                            last_query = editor.toPlainText()[:200]
                        
                        # Columns: ["PID", "Source", "State", "Database", "SQL"]
                        sessions.append([
                            pid, 
                            source, 
                            state, 
                            os.path.basename(db_path), 
                            last_query
                        ])
        
        return sessions

    def _get_main_window(self):
        curr = self.parent()
        while curr:
            if curr.__class__.__name__ == "MainWindow":
                return curr
            curr = curr.parent()
        return None

    def update_dashboard_stats(self, stats, worker_conn_data=None):
        if worker_conn_data and hasattr(self, "current_conn_data"):
            if self.current_conn_data != worker_conn_data:
                return # Ignore stale stats from previous connection

        is_sqlite = False
        if hasattr(self, "current_conn_data") and self.current_conn_data:
            is_sqlite = normalize_connector_code(self.current_conn_data.get("db_type")) == "SQLITE"

        if stats is None:
            if is_sqlite:
                stats = {
                    "sessions_total": 1, "sessions_active": 0, "sessions_idle": 1,
                    "xact_commit": 0, "xact_rollback": 0,
                    "app_commit": 0, "app_rollback": 0,
                    "app_tup_ins": 0, "app_tup_upd": 0,
                    "app_tup_del": 0, "app_tup_fet": 0, "app_tup_ret": 0, "app_exec_time": 0
                }
            else:
                return

        if is_sqlite and self.current_conn_data:
            db_path = self.current_conn_data.get("db_path")
            if db_path:
                t, a, i = self.get_local_sqlite_sessions(db_path)
                stats["sessions_total"] = t
                stats["sessions_active"] = a
                stats["sessions_idle"] = i

        try:
            now = datetime.now()
            
            # 1. Update Sessions Chart
            if hasattr(self, "sessions_chart"):
                if is_sqlite:
                    t, a, i = self.get_local_sqlite_sessions(self.current_conn_data.get("db_path"))
                    self.sessions_chart.chart_view.update_values([t, a, i])
                else:
                    ws_total, _ = self.get_local_postgres_sessions(self.current_conn_data.get("database"))
                    other_active_sql = stats.get("other_total", 0)
                    total_active_sql = stats.get("total_active", 0)
                    graph_total = ws_total + other_active_sql
                    graph_active = total_active_sql
                    graph_idle = max(0, graph_total - graph_active)
                    self.sessions_chart.chart_view.update_values([graph_total, graph_active, graph_idle])
            
            # 2. Update Other Charts
            if self.prev_stats and self.prev_time:
                dt = (now - self.prev_time).total_seconds()
                if dt > 0:
                    if is_sqlite:
                        has_user_activity = True
                    else:
                        our_active = stats.get("our_active", 0)
                        other_active = stats.get("other_active_running", 0)
                        has_user_activity = (our_active + other_active) > 0

                    # TPS (Local Application Activity only to avoid Cloud DB background noise)
                    if hasattr(self, "tps_chart"):
                        app_c_diff = stats.get("app_commit", 0) - self.prev_stats.get("app_commit", 0)
                        app_r_diff = stats.get("app_rollback", 0) - self.prev_stats.get("app_rollback", 0)

                        if not has_user_activity:
                            app_c_diff = app_r_diff = 0

                        self.tps_chart.chart_view.update_values([
                            max(0, app_c_diff + app_r_diff),
                            max(0, app_c_diff),
                            max(0, app_r_diff)
                        ])
                    
                    # Tuples In (Global Activity)
                    if hasattr(self, "tuples_in_chart"):
                        t_ins = stats.get("tup_ins", 0) - self.prev_stats.get("tup_ins", 0)
                        t_upd = stats.get("tup_upd", 0) - self.prev_stats.get("tup_upd", 0)
                        t_del = stats.get("tup_del", 0) - self.prev_stats.get("tup_del", 0)
                        
                        if not has_user_activity:
                            t_ins = t_upd = t_del = 0

                        self.tuples_in_chart.chart_view.update_values([max(0, t_ins), max(0, t_upd), max(0, t_del)])
                    
                    # Tuples Out (Global Activity)
                    if hasattr(self, "tuples_out_chart"):
                        t_fet = stats.get("tup_fet", 0) - self.prev_stats.get("tup_fet", 0)
                        t_ret = stats.get("tup_ret", 0) - self.prev_stats.get("tup_ret", 0)
                        
                        if not has_user_activity:
                            t_fet = t_ret = 0

                        self.tuples_out_chart.chart_view.update_values([max(0, t_fet), max(0, t_ret)])
                    
                    # Block I/O
                    if hasattr(self, "block_io_chart"):
                        b_read_global = stats.get("blks_read", 0) - self.prev_stats.get("blks_read", 0)
                        b_hit_global = stats.get("blks_hit", 0) - self.prev_stats.get("blks_hit", 0)
                        
                        if not has_user_activity:
                            b_read_global = b_hit_global = 0

                        self.block_io_chart.chart_view.update_values([max(0, b_read_global), max(0, b_hit_global)])
                    
            self.prev_stats = stats
            self.prev_time = now
        except Exception as e:
            print(f"Error updating dashboard UI: {e}")

class ChartTooltip(QFrame):
    """
    Stable tooltip rendered as a child widget of the chart.
    Rows are pre-built and labels updated in-place to avoid flicker.
    """
    def __init__(self, parent=None):
        super().__init__(parent)
        # No ToolTip window flag — stays as a child widget inside the chart
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        self.setObjectName("ChartTooltip")
        self.setStyleSheet("""
            QFrame#ChartTooltip {
                background-color: rgba(255,255,255,245);
                border: 1px solid #d1d5db;
                border-radius: 6px;
            }
            QLabel {
                color: #111827;
                font-family: "Segoe UI Variable", "Segoe UI", sans-serif;
                background: transparent;
                border: none;
            }
        """)

        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(12, 8, 12, 8)
        main_layout.setSpacing(4)

        self.time_label = QLabel()
        self.time_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.time_label.setStyleSheet("font-size: 11px; color: #6b7280; font-weight: bold;")
        main_layout.addWidget(self.time_label)

        self.items_layout = QVBoxLayout()
        self.items_layout.setSpacing(3)
        main_layout.addLayout(self.items_layout)

        # Cache row widgets so we don't recreate them every frame
        self._row_widgets: list = []
        self.hide()

    def update_content(self, time_text, data_items):
        self.time_label.setText(time_text)

        # Ensure we have the right number of rows (add or remove as needed)
        while len(self._row_widgets) > len(data_items):
            dot, lbl, row = self._row_widgets.pop()
            self.items_layout.removeWidget(row)
            row.deleteLater()

        while len(self._row_widgets) < len(data_items):
            row = QWidget()
            row.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            h = QHBoxLayout(row)
            h.setContentsMargins(0, 0, 0, 0)
            h.setSpacing(8)
            h.setAlignment(Qt.AlignmentFlag.AlignCenter)

            dot = QLabel()
            dot.setFixedSize(10, 10)

            lbl = QLabel()
            lbl.setStyleSheet("font-size: 12px; color: #111827;")

            h.addStretch()
            h.addWidget(dot)
            h.addWidget(lbl)
            h.addStretch()

            self.items_layout.addWidget(row)
            self._row_widgets.append((dot, lbl, row))

        # Update text/color in-place — no widget creation, no flicker
        for i, (name, value, color) in enumerate(data_items):
            dot, lbl, _ = self._row_widgets[i]
            dot.setStyleSheet(f"background-color: {color}; border-radius: 2px; border: none;")
            lbl.setText(f"<b>{name}:</b> <span style='font-size: 13px; font-weight: bold;'>{value}</span>")

        self.adjustSize()

class DashboardWorkerSignals(QObject):
    finished = Signal(object, object) # stats, conn_data
    error = Signal(object)

class DashboardWorker(QThread):
    finished = Signal(object, object)
    error = Signal(str)

    def __init__(self, conn_data, current_db_only, parent=None):
        super().__init__(parent)
        self.setObjectName("DashboardWorker")
        self.conn_data = conn_data
        self.current_db_only = current_db_only
        self._is_running = True
        self._needs_reconnect = False

    def update_connection(self, conn_data, current_db_only):
        """Safely update the connection parameters without restarting the thread."""
        if self.conn_data != conn_data or self.current_db_only != current_db_only:
            self.conn_data = conn_data
            self.current_db_only = current_db_only
            self._needs_reconnect = True

    def stop(self):
        self._is_running = False

    @staticmethod
    def _close_connection(conn):
        if conn is None:
            return
        try:
            conn.close()
        except Exception:
            pass

    def run(self):
        conn = None
        while self._is_running:
            try:
                # If parameters changed, force a reconnection
                if self._needs_reconnect:
                    self._close_connection(conn)
                    conn = None
                    self._needs_reconnect = False

                if normalize_connector_code(self.conn_data.get("db_type")) == "SQLITE":
                    stats = db.get_sqlite_session_stats(self.conn_data)
                else:
                    if conn is None:
                        db_name = self.conn_data.get("database", "postgres")
                        app_name = f"Universal SQL Client (Dashboard) - {db_name}"
                        conn = db.get_pooled_postgres_connection(
                            self.conn_data,
                            application_name=app_name,
                            use_pool=False,
                        )
                        if conn:
                            try:
                                conn.rollback()
                            except Exception:
                                pass
                            # readonly=True, autocommit=False — all queries in one
                            # rolled-back read-only transaction per poll.
                            conn.set_session(readonly=True, autocommit=False)

                    stats = db.get_postgres_session_stats(self.conn_data, self.current_db_only, conn=conn)

                    if conn:
                        try:
                            conn.rollback()
                        except Exception:
                            pass

                if self._is_running and not self._needs_reconnect:
                    self.finished.emit(stats, self.conn_data)
            except Exception as e:
                err_msg = str(e).lower()
                # If connection dropped, clear conn so it reconnects on next loop.
                if "closed" in err_msg or "connection" in err_msg or "timeout" in err_msg or "terminated" in err_msg:
                    self._close_connection(conn)
                    conn = None

                if self._is_running and not self._needs_reconnect:
                    if "timeout" not in err_msg and "connection" not in err_msg and "unreachable" not in err_msg:
                        self.error.emit(str(e))

            # Sleep for 1 second, but check for stop/reconnect signals frequently
            for _ in range(10):
                if not self._is_running or self._needs_reconnect:
                    break
                self.msleep(100)

        # Cleanup dedicated connection on thread exit
        self._close_connection(conn)

class LiveChartView(pg.PlotWidget):
    """High-performance real-time scrolling line chart backed by PyQtGraph."""

    def __init__(self, series_names, colors, parent=None):
        super().__init__(parent)
        self.setBackground("#ffffff")
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setMouseTracking(True)

        plot_item = self.getPlotItem()
        plot_item.hideButtons()
        plot_item.setMenuEnabled(True)
        plot_item.setMouseEnabled(x=False, y=False)
        plot_item.setContentsMargins(0, 6, 8, 4)
        plot_item.showAxis("bottom", False)
        plot_item.showAxis("right", False)
        plot_item.showGrid(x=False, y=True, alpha=0.55)

        left_axis = plot_item.getAxis("left")
        left_axis.setPen(pg.mkPen(None))
        left_axis.setTextPen(pg.mkPen("#4b5563"))
        font = QFont()
        font.setPointSize(9)
        left_axis.setTickFont(font)

        self.max_points = 60
        self.x_counter = self.max_points - 1
        self._x_data = list(range(self.max_points))
        self._y_data = [[0.0] * self.max_points for _ in series_names]
        self._y_max = 5.0
        self.series_list = []
        self._series_meta = []

        for idx, (name, color) in enumerate(zip(series_names, colors)):
            color_hex = QColor(color).name()
            curve = plot_item.plot(
                self._x_data,
                self._y_data[idx],
                name=name,
                pen=pg.mkPen(color_hex, width=2),
            )
            self.series_list.append(curve)
            self._series_meta.append((name, color_hex))

        plot_item.setXRange(0, self.max_points - 1, padding=0)
        plot_item.setYRange(0, self._y_max, padding=0)

        self.v_line = pg.InfiniteLine(
            angle=90,
            movable=False,
            pen=pg.mkPen("#6b7280", width=1, style=Qt.PenStyle.DashLine),
        )
        plot_item.addItem(self.v_line, ignoreBounds=True)
        self.v_line.hide()

        self._marker_scatter = pg.ScatterPlotItem(
            size=8,
            pen=pg.mkPen("#ffffff", width=1),
        )
        plot_item.addItem(self._marker_scatter, ignoreBounds=True)
        self._marker_scatter.hide()

        self.floating_tooltip = ChartTooltip(self)

    def reset_series(self, _=None):
        """Clears all data points from the series and resets the counters."""
        self.x_counter = self.max_points - 1
        self._x_data = list(range(self.max_points))
        self._y_data = [[0.0] * self.max_points for _ in self.series_list]
        for idx, curve in enumerate(self.series_list):
            curve.setData(self._x_data, self._y_data[idx])

        self._y_max = 5.0
        plot_item = self.getPlotItem()
        plot_item.setXRange(0, self.max_points - 1, padding=0)
        plot_item.setYRange(0, self._y_max, padding=0)

    def update_values(self, values):
        """Append new sample values for each series and scroll the 60-second window."""
        self.x_counter += 1
        self._x_data.append(self.x_counter)
        if len(self._x_data) > self.max_points:
            self._x_data.pop(0)

        window_max = 0.0
        for idx, (curve, val) in enumerate(zip(self.series_list, values)):
            y_val = float(val)
            series_vals = self._y_data[idx]
            series_vals.append(y_val)
            if len(series_vals) > self.max_points:
                series_vals.pop(0)
            curve.setData(self._x_data, series_vals)
            if series_vals:
                window_max = max(window_max, max(series_vals))

        plot_item = self.getPlotItem()
        plot_item.setXRange(self.x_counter - self.max_points + 1, self.x_counter, padding=0)

        max_val = max(window_max, 5.0)
        if max_val > self._y_max * 0.9:
            self._y_max = max(max_val * 1.2, 10.0)
            plot_item.setYRange(0, self._y_max, padding=0)
        elif max_val < self._y_max * 0.15 and self._y_max > 10.0:
            self._y_max = max(max_val * 2.0, 5.0)
            plot_item.setYRange(0, self._y_max, padding=0)

    def mouseMoveEvent(self, event):
        if not self.series_list or not self._x_data:
            super().mouseMoveEvent(event)
            return

        plot_item = self.getPlotItem()
        scene_pos = event.position()
        if not plot_item.sceneBoundingRect().contains(scene_pos):
            self.toggle_custom_tooltip(False)
            super().mouseMoveEvent(event)
            return

        data_pos = plot_item.getViewBox().mapSceneToView(scene_pos)
        x_val = int(round(data_pos.x()))
        idx = x_val - self._x_data[0]
        if idx < 0 or idx >= len(self._x_data):
            self.toggle_custom_tooltip(False)
            super().mouseMoveEvent(event)
            return

        data_items = []
        spots = []
        for s_idx, (name, color_hex) in enumerate(self._series_meta):
            val_y = self._y_data[s_idx][idx]
            formatted_val = (
                f"{int(round(val_y))}"
                if abs(val_y - round(val_y)) < 0.01
                else f"{val_y:.1f}"
            )
            data_items.append((name, formatted_val, color_hex))
            spots.append({"pos": (x_val, val_y), "brush": pg.mkBrush(color_hex)})

        if data_items:
            diff = int(self.x_counter - x_val)
            time_text = f"{diff} seconds ago" if diff > 0 else "Just now"
            self.floating_tooltip.update_content(time_text, data_items)

            local_pos = event.position().toPoint()
            tip_w = self.floating_tooltip.sizeHint().width()
            tip_h = self.floating_tooltip.sizeHint().height()
            gap = 14

            x = local_pos.x() - tip_w - gap
            y = local_pos.y() - (tip_h // 2)
            if x < 4:
                x = local_pos.x() + gap
            x = max(4, min(x, self.width() - tip_w - 4))
            y = max(4, min(y, self.height() - tip_h - 4))

            self.floating_tooltip.move(x, y)
            self.floating_tooltip.raise_()
            self.floating_tooltip.show()

            self.v_line.setPos(x_val)
            self.v_line.show()
            self._marker_scatter.setData(spots)
            self._marker_scatter.show()
        else:
            self.toggle_custom_tooltip(False)

        super().mouseMoveEvent(event)

    def toggle_custom_tooltip(self, visible):
        if not visible:
            self.floating_tooltip.hide()
            self.v_line.hide()
            self._marker_scatter.hide()

    def leaveEvent(self, event):
        self.toggle_custom_tooltip(False)
        super().leaveEvent(event)

class LiveChartWidget(QFrame):
    def __init__(self, title, series_names, colors, parent=None, hide_legends=False):
        super().__init__(parent)
        self.setStyleSheet("""
            QFrame {
                background-color: #ffffff;
                border: 1px solid #e5e7eb;
                border-radius: 4px;
            }
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        
        header = QWidget()
        header.setFixedHeight(40)
        header.setStyleSheet("background-color: #f8f9fb; border: none; border-bottom: 1px solid #e0e0e0; border-top-left-radius: 4px; border-top-right-radius: 4px;")
        h_layout = QHBoxLayout(header)
        h_layout.setContentsMargins(12, 0, 12, 0)
        
        self.title_lbl = QLabel(title)
        self.title_lbl.setStyleSheet("font-size: 13px; font-weight: bold; color: #111111; border: none; background: transparent;")
        h_layout.addWidget(self.title_lbl)
        h_layout.addStretch()
        
        for name, color in zip(series_names, colors):
            item = QWidget()
            item.setStyleSheet("border: none;")
            legend_layout = QHBoxLayout(item)
            legend_layout.setContentsMargins(4, 0, 4, 0)
            sq = QLabel()
            sq.setFixedSize(10, 10)
            sq.setStyleSheet(f"background-color: {color}; border-radius: 2px; border: none;")
            lbl = QLabel(name)
            lbl.setStyleSheet("font-size: 13px !important; color: #111111 !important; font-weight: bold !important; border: none !important; background: transparent !important;")
            legend_layout.addWidget(sq)
            legend_layout.addWidget(lbl)
            if not hide_legends:
                h_layout.addWidget(item)
            else:
                item.hide()

            
        self.chart_view = LiveChartView(series_names, colors)
        self.chart_view.setStyleSheet("border: none; border-radius: 0px;")
        
        layout.addWidget(header)
        layout.addWidget(self.chart_view)