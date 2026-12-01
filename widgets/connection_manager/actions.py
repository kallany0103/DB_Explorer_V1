import datetime
import os
import time
import uuid

import db
from ui.icons import get_icon
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QStandardItemModel, QStandardItem
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
    QPushButton,
)
from ui.feature_flags import import_feature_symbol

UDSVirtualViewMaskingDialog = import_feature_symbol(
    "unified_data_source",
    "dialogs.uds_virtual_view_dialog",
    "UDSVirtualViewMaskingDialog",
)
from dialogs.schema_objects import (
    CreateTableDialog, 
    CreateViewDialog, 
    CreateTriggerDialog,
    CreateFunctionDialog,
    CreateTriggerFunctionDialog,
    CreateSequenceDialog,
    CreateForeignTableDialog,
    CreateMaterializedViewDialog,
    CreatePolicyDialog,
)
from dialogs.tools import (
    ExportDialog, 
    SearchObjectsDialog,
)
from dialogs.statistics import (
    DatabaseStatisticsDialog,
    ObjectStatisticsDialog,
)
from dialogs.properties import (
    TablePropertiesDialog,
    SchemaPropertiesDialog,
    FunctionPropertiesDialog,
    SequencePropertiesDialog,
    ExtensionPropertiesDialog,
    LanguagePropertiesDialog,
    FDWPropertiesDialog,
    ForeignServerPropertiesDialog,
    UserMappingPropertiesDialog,
    TriggerPropertiesDialog,
)
from widgets.backup_and_restore.backup.dialog import BackupDialog
from widgets.backup_and_restore.restore.dialog import RestoreDialog
from workers.signals import ProcessSignals, QuerySignals, emit_process_started
from workers.workers import (
    RunnableExportFromModel, 
    RunnableQuery, 
    RunnableSqliteBackup, 
    RunnableSqliteRestore
)
from workers.process_worker import ProcessWorker
from widgets.backup_and_restore.backup.engine import BackupEngine
from widgets.backup_and_restore.restore.engine import RestoreEngine
from widgets.usql_tool.terminal_widget import open_usql_tool
from widgets.psql_tool.terminal_widget import open_psql_tool
from widgets.sqlplus_tool.terminal_widget import open_sqlplus_tool
from workers.connection_workers import DataSourcePingWorker
from ui.components import LoadingOverlay, PrimaryButton, SecondaryButton
from workers.workers import WorkerThread
        

class ConnectionActions:
    def __init__(self, manager):
        self.manager = manager
        self.backup_engine = BackupEngine(self.manager.main_window)
        self.restore_engine = RestoreEngine(self.manager.main_window)

    def open_schema_diff_dialog(self):
        """Opens the visual Cross-Source Schema Compare & Diff Tool dialog."""
        from dialogs.schema_diff_dialog import SchemaDiffDialog
        dlg = SchemaDiffDialog(self.manager)
        dlg.exec()

    def get_connection(self, item_data):
        """Returns a database connection based on db_type."""
        db_type = item_data.get('db_type')
        conn_data = item_data.get('conn_data')
        if db_type == 'postgres':
            pg_conn_data = {key: conn_data.get(key) for key in ['host', 'port', 'database', 'user', 'password']}
            return db.create_postgres_connection(**pg_conn_data)
        elif db_type == 'sqlite':
            return db.create_sqlite_connection(conn_data.get('db_path'))
        return None

    def count_table_rows(self, item_data, table_name):
        if not item_data:
            return

        conn_data = dict(item_data.get('conn_data', {}))
        db_type = item_data.get('db_type')
        conn_data['code'] = (conn_data.get('code') or db_type or '').upper()

        if db_type in ('postgres', 'uds') or conn_data.get('code') in ('POSTGRES', 'UDS'):
            schema = item_data.get("schema_name", "public")
            schema_quoted = f'"{schema}"'
            # Handle Materialized Views separately if needed, but COUNT(*) is the same
            query = f'SELECT COUNT(*) FROM {schema_quoted}."{table_name}";'
        elif db_type == 'csv':
            query = f'SELECT COUNT(*) FROM [{table_name}]'
        else:
            query = f'SELECT COUNT(*) FROM "{table_name}";'

        self.manager.status_message_label.setText(f"Counting rows for {table_name}...")

        current_tab = self.manager.tab_widget.currentWidget()
        if not current_tab:
            self.manager.add_tab()
            current_tab = self.manager.tab_widget.currentWidget()

        signals = QuerySignals()
        runnable = RunnableQuery(conn_data, query, signals)

        results_manager = self.manager.main_window.results_manager
        signals.finished.connect(
            lambda cd, q, res, cols, specs, rc, et, isq: results_manager.handle_query_result(
                current_tab, cd, q, res, cols, specs, rc, et, isq
            )
        )
        signals.error.connect(self.handle_count_error)
        self.manager.thread_pool.start(runnable)

    def handle_count_error(self, error_message):
        self.manager.status.showMessage(f"Error: {error_message}", 5000)
        self.manager.show_error_popup(f"Failed to count rows:\n{error_message}")
        self.manager.status_message_label.setText("Failed to count rows.")

    def open_query_tool(self, item):
        raw_data = item.data(Qt.ItemDataRole.UserRole) if hasattr(item, 'data') else item
        if not raw_data:
            return
        conn_data = (
            raw_data.get("conn_data")
            if isinstance(raw_data, dict) and isinstance(raw_data.get("conn_data"), dict)
            else raw_data
        )
        if not isinstance(conn_data, dict):
            return

        new_tab = self.manager.add_tab()

        query_editor = new_tab.findChild(QPlainTextEdit, "query_editor")
        db_combo_box = new_tab.findChild(QComboBox, "db_combo_box")

        for i in range(db_combo_box.count()):
            data = db_combo_box.itemData(i)
            if data and data.get('id') == conn_data.get('id'):
                db_combo_box.setCurrentIndex(i)
                break

        query_editor.setPlainText("")
        self.manager.tab_widget.setCurrentWidget(new_tab)

    def open_query_tool_for_table(self, item_data, table_name):
        if not item_data:
            return

        new_tab = self.manager.add_tab()
        new_tab.table_name = table_name

        query_editor = new_tab.findChild(QPlainTextEdit, "query_editor")
        db_combo_box = new_tab.findChild(QComboBox, "db_combo_box")

        conn_data = item_data.get('conn_data', {})
        for i in range(db_combo_box.count()):
            data = db_combo_box.itemData(i)
            if data and data.get('id') == conn_data.get('id'):
                db_combo_box.setCurrentIndex(i)
                break

        db_type = str(item_data.get("db_type") or conn_data.get("code") or "").lower()
        if db_type == "uds" and item_data.get("qualified_name"):
            qual = ".".join(f'"{part}"' for part in str(item_data["qualified_name"]).split("."))
            new_tab.table_name = qual
            query = f'SELECT * FROM {qual};'
        else:
            schema = item_data.get("schema_name")
            if db_type in ("postgres", "postgresql", "uds") and not schema:
                schema = "public"

            if schema:
                schema_quoted = f'"{schema}"'
                new_tab.table_name = f'{schema_quoted}.{table_name}'
                query = f'SELECT * FROM {schema_quoted}."{table_name}";'
            else:
                new_tab.table_name = table_name
                query = f'SELECT * FROM "{table_name}";'
        query_editor.setPlainText(query)

        self.manager.tab_widget.setCurrentWidget(new_tab)

    def open_sql_worksheet(self, conn_data=None, initial_sql=None):
        """Opens a new SQL Worksheet tab with target connection selected and initial SQL set."""
        new_tab = self.manager.add_tab()
        query_editor = new_tab.findChild(QPlainTextEdit, "query_editor")
        db_combo_box = new_tab.findChild(QComboBox, "db_combo_box")

        if conn_data and db_combo_box:
            c_id = conn_data.get('id') if isinstance(conn_data, dict) else None
            for i in range(db_combo_box.count()):
                data = db_combo_box.itemData(i)
                if data and c_id and data.get('id') == c_id:
                    db_combo_box.setCurrentIndex(i)
                    break

        if initial_sql and query_editor:
            query_editor.setPlainText(initial_sql)

        self.manager.tab_widget.setCurrentWidget(new_tab)
        return new_tab

    def open_cross_source_query_dialog(self, item_data, table_name=None):
        """Opens the combined Cross-Source View & Data Masking Creator dialog."""
        return self.open_uds_virtual_view_dialog(item_data)

    def test_data_source_connection(self, item_data, item=None):
        """Runs a background ping test for a data source and displays a status popup."""
        if not item_data:
            return

        
        ds_name = item_data.get("short_name") or item_data.get("source_name") or item_data.get("display_name") or item_data.get("name") or "Data Source"
        self.manager.status_message_label.setText(f"Testing connection to '{ds_name}'...")

        # ── Start spinner on the tree item ────────────────────────────────────
        if item is not None:
            self.manager._schema_spinner.attach(item)

        host_conn_data = item_data.get("conn_data")
        worker = DataSourcePingWorker(item_data, host_conn_data)

        watchdog = QTimer()
        watchdog.setSingleShot(True)

        def _stop_spinner():
            watchdog.stop()
            if item is not None:
                self.manager._schema_spinner.stop(item)

        def _on_ping_error(err_msg, _worker=None):
            _stop_spinner()
            self.manager.status.showMessage(f"Connection test error: {err_msg}", 5000)
            self.manager.status_message_label.setText(f"Error testing '{ds_name}'")
            QMessageBox.critical(
                self.manager,
                "Connection Test Error",
                f"🔴 Error testing '{ds_name}':\n\n{err_msg}"
            )

        watchdog.timeout.connect(lambda: _on_ping_error("Connection test timed out after 15 seconds."))
        watchdog.start(15000)

        def _on_ping_finished(res):
            _keep_alive = worker  # Prevent premature GC of worker/signals
            _stop_spinner()
            is_connected = res.get("is_connected")
            msg = res.get("message", "")
            latency = res.get("latency_ms", 0.0)

            if item and item.model():
                model = item.model()
                type_index = item.index().siblingAtColumn(1)
                if type_index.isValid():
                    type_item = model.itemFromIndex(type_index)
                    if type_item:
                        type_item.setText("Data Source")
                        type_item.setData(is_connected, Qt.ItemDataRole.UserRole + 3)
                        model.dataChanged.emit(type_index, type_index)

                item_data = item.data(Qt.ItemDataRole.UserRole)
                if isinstance(item_data, dict):
                    item_data["is_healthy"] = is_connected
                    item.setData(item_data, Qt.ItemDataRole.UserRole)
                    ds_id = item_data.get("id")
                    if ds_id:
                        try:
                            db.update_data_source(ds_id, item_data)
                        except Exception:
                            pass

            if is_connected:
                self.manager.status.showMessage(f"Connection to '{ds_name}' succeeded ({latency} ms)", 5000)
                self.manager.status_message_label.setText(f"Connected to '{ds_name}' ({latency} ms)")
                QMessageBox.information(
                    self.manager,
                    "Connection Test Succeeded",
                    f"🟢 Connection to Data Source '{ds_name}' succeeded!\n\nDetails: {msg}\nLatency: {latency} ms"
                )
            else:
                self.manager.status.showMessage(f"Connection to '{ds_name}' failed", 5000)
                self.manager.status_message_label.setText(f"Failed to connect to '{ds_name}'")
                QMessageBox.critical(
                    self.manager,
                    "Connection Test Failed",
                    f"🔴 Connection to Data Source '{ds_name}' failed!\n\nDetails: {msg}"
                )

        worker.signals.finished.connect(_on_ping_finished)
        worker.signals.error.connect(lambda err: _on_ping_error(err, worker))
        self.manager.thread_pool.start(worker)

    def resync_servicenow_table(self, item_data, table_name):
        """Asynchronously syncs/re-syncs a ServiceNow table into local DuckDB cache."""
        if not item_data or not table_name:
            return
        conn_data = item_data.get("conn_data")
        if not conn_data:
            return

        self.manager.status.showMessage(f"Re-syncing '{table_name}' from ServiceNow", 15000)
        from workers.connection_workers import ServiceNowSyncWorker
        worker = ServiceNowSyncWorker(conn_data, table_name)

        def _on_sync_finished(res):
            self.manager.status.showMessage(f"Successfully re-synced '{table_name}' into DuckDB!", 5000)
            last_data = getattr(self.manager, "_last_servicenow_schema_data", None)
            if last_data and hasattr(self.manager, "schema_loader"):
                self.manager.schema_loader.populate_servicenow_schema(last_data)

        def _on_sync_error(err):
            self.manager.status.showMessage(f"Failed to re-sync '{table_name}': {err}", 8000)

        worker.signals.finished.connect(_on_sync_finished)
        worker.signals.error.connect(_on_sync_error)
        self.manager.thread_pool.start(worker)

    def toggle_table_pin(self, item_data, table_name):
        """Toggles favorite pin for a table with instant in-place DOM update and visual loading feedback."""
        if not item_data or not table_name:
            return
        conn_id = item_data.get("conn_data", {}).get("id") or "default"
        from widgets.connection_manager.favorites import toggle_favorite_table

        if QApplication.instance():
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        self.manager.status.showMessage(f"Updating Favorites for '{table_name}'...", 1000)
        if QApplication.instance():
            QApplication.processEvents()

        try:
            is_fav = toggle_favorite_table(conn_id, table_name)
            item_data["is_fav"] = is_fav
            msg = f"Added '{table_name}' to Favorites!" if is_fav else f"Removed '{table_name}' from Favorites."

            # Fast in-place tree update: add/remove directly in Favorites folder
            model = getattr(self.manager, "schema_model", None)
            tree = getattr(self.manager, "schema_tree", None)

            if model and tree:
                fav_folder = None
                for r in range(model.rowCount()):
                    it = model.item(r, 0)
                    if it and (it.data(Qt.ItemDataRole.UserRole) or {}).get("name") == "Favorites":
                        fav_folder = it
                        break

                if is_fav:
                    # If Favorites folder does not exist, create it at row 0
                    if not fav_folder:
                        fav_folder = QStandardItem(get_icon("msc.star-full", color="#FFC107"), "Favorites (0)")
                        fav_folder.setEditable(False)
                        fav_folder.setData({"type": "category", "name": "Favorites"}, Qt.ItemDataRole.UserRole)
                        fav_type = QStandardItem("Category")
                        fav_type.setEditable(False)
                        model.insertRow(0, [fav_folder, fav_type])

                    # Check if table is already in Favorites folder
                    already_in = False
                    for c in range(fav_folder.rowCount()):
                        ch = fav_folder.child(c, 0)
                        if ch and ch.text() == table_name:
                            already_in = True
                            break

                    if not already_in:
                        # Create table pair
                        lbl = item_data.get("label", "")
                        is_cached = item_data.get("is_cached", False)
                        core_names = {
                            "task", "incident", "problem", "change_request", "change_task",
                            "sys_user", "sys_user_group", "cmdb_ci", "cmdb_ci_server",
                            "sc_request", "sc_req_item", "sc_task", "kb_knowledge",
                        }
                        is_core = table_name.lower() in core_names
                        icon = get_icon("msc.table", color="#1E88E5" if is_core else "#4CAF50")
                        t_item = QStandardItem(icon, table_name)
                        t_item.setEditable(False)

                        tag = " • Cached" if is_cached else ""
                        if lbl and lbl.lower() != table_name.lower():
                            t_type_text = f"Table ({lbl}){tag}"
                        else:
                            t_type_text = f"Table{tag}"

                        tip_lines = [f"ServiceNow Table: {table_name}"]
                        if lbl and lbl.lower() != table_name.lower():
                            tip_lines.append(f"Label: {lbl}")
                        tip_lines.append("In Favorites")
                        if is_cached:
                            tip_lines.append("Cached locally in DuckDB (Fast offline queries)")
                        t_item.setToolTip("\n".join(tip_lines))
                        t_item.setData({
                            'db_type': 'servicenow',
                            'table_name': table_name,
                            'conn_data': item_data.get("conn_data", {}),
                            'label': lbl,
                            'is_fav': True,
                            'is_cached': is_cached,
                        }, Qt.ItemDataRole.UserRole)

                        tp_item = QStandardItem(t_type_text)
                        tp_item.setEditable(False)
                        fav_folder.appendRow([t_item, tp_item])

                    fav_folder.setText(f"Favorites ({fav_folder.rowCount()})")
                    tree.expand(fav_folder.index())
                else:
                    # Remove from Favorites folder
                    if fav_folder:
                        for c in range(fav_folder.rowCount()):
                            ch = fav_folder.child(c, 0)
                            if ch and ch.text() == table_name:
                                fav_folder.removeRow(c)
                                break

                        if fav_folder.rowCount() == 0:
                            model.removeRow(fav_folder.row())
                        else:
                            fav_folder.setText(f"Favorites ({fav_folder.rowCount()})")

            self.manager.status.showMessage(msg, 3000)

        except Exception as e:
            # Fallback to full reload if anything fails
            last_data = getattr(self.manager, "_last_servicenow_schema_data", None)
            if last_data and hasattr(self.manager, "schema_loader"):
                self.manager.schema_loader.populate_servicenow_schema(last_data)
            self.manager.status.showMessage(f"Favorites updated ({e})", 3000)
        finally:
            if QApplication.instance():
                QApplication.restoreOverrideCursor()

    def generate_select_template(self, item_data, table_name):
        """Opens a new worksheet and populates a curated SELECT query for the table."""
        if not item_data or not table_name:
            return

        db_type = (item_data.get("db_type") or "").lower()
        if db_type == "servicenow":
            common_cols = {
                "incident": ["number", "short_description", "state", "priority", "caller_id", "assigned_to", "sys_created_on"],
                "problem": ["number", "short_description", "state", "priority", "assigned_to", "sys_created_on"],
                "change_request": ["number", "short_description", "type", "state", "priority", "assigned_to", "sys_created_on"],
                "task": ["number", "short_description", "state", "priority", "assigned_to", "sys_created_on"],
                "sys_user": ["user_name", "first_name", "last_name", "email", "active", "sys_created_on"],
                "sys_user_group": ["name", "description", "active"],
                "cmdb_ci": ["name", "ip_address", "operational_status", "sys_class_name", "sys_created_on"],
            }
            cols = common_cols.get(table_name.lower())
            if not cols:
                cols = ["sys_id", "number", "short_description", "sys_created_on"] if any(k in table_name.lower() for k in ("task", "incident", "request")) else ["*"]
            col_str = ",\n    ".join(cols) if cols != ["*"] else "*"
            query = f"SELECT\n    {col_str}\nFROM {table_name}\nLIMIT 1000;\n"
        else:
            query = f"SELECT *\nFROM {table_name}\nLIMIT 100;\n"

        new_tab = self.manager.add_tab()
        conn_data = item_data.get("conn_data")
        if conn_data:
            db_combo = new_tab.findChild(QComboBox, "db_combo_box")
            if db_combo:
                for i in range(db_combo.count()):
                    d = db_combo.itemData(i)
                    if d and d.get("id") == conn_data.get("id"):
                        db_combo.setCurrentIndex(i)
                        break
        query_editor = new_tab.findChild(QPlainTextEdit, "query_editor")
        if query_editor:
            query_editor.setPlainText(query)

    def generate_select_all_template(self, item_data, table_name):
        """Opens a new worksheet and populates a SELECT * query."""
        if not item_data or not table_name:
            return
        code = ((item_data.get("conn_data") or {}).get("code") or item_data.get("db_type") or "").upper()
        limit_val = 1000 if code == "SERVICENOW" else 100
        query = f"SELECT *\nFROM {table_name}\nLIMIT {limit_val};\n"
        new_tab = self.manager.add_tab()
        conn_data = item_data.get("conn_data")
        if conn_data:
            db_combo = new_tab.findChild(QComboBox, "db_combo_box")
            if db_combo:
                for i in range(db_combo.count()):
                    d = db_combo.itemData(i)
                    if d and d.get("id") == conn_data.get("id"):
                        db_combo.setCurrentIndex(i)
                        break
        query_editor = new_tab.findChild(QPlainTextEdit, "query_editor")
        if query_editor:
            query_editor.setPlainText(query)

    def query_table_rows(self, item_data, table_name, limit=None, execute_now=True, order=None):
        if not item_data:
            return

        new_tab = self.manager.add_tab()
        new_tab.table_name = table_name

        query_editor = new_tab.findChild(QPlainTextEdit, "query_editor")
        db_combo_box = new_tab.findChild(QComboBox, "db_combo_box")

        conn_data = item_data.get('conn_data', {})
        for i in range(db_combo_box.count()):
            data = db_combo_box.itemData(i)
            if data and data.get('id') == conn_data.get('id'):
                db_combo_box.setCurrentIndex(i)
                break

        toolbar_widget = getattr(new_tab, "toolbar_widget", None)
        limit_btn = getattr(toolbar_widget, "rows_limit_combo", None) if toolbar_widget else None
        limit_str = "No Limit" if limit is None else str(limit)
        if toolbar_widget and hasattr(toolbar_widget, "limit_changed"):
            if limit_btn:
                limit_btn.setCurrentText(limit_str)
            toolbar_widget.limit_changed.emit(limit_str)
        else:
            new_tab.current_limit = 0 if limit is None else limit
            new_tab._limit_manually_set = True
            if limit_btn:
                limit_btn.setCurrentText(limit_str)

        conn_data = dict(conn_data)
        if item_data.get('db_type') == 'csv':
            conn_data['table_name'] = item_data.get('table_name')

        conn_data['code'] = (conn_data.get('code') or item_data.get('db_type') or '').upper()

        code = conn_data.get('code')
        if code == 'UDS' and item_data.get("qualified_name"):
            qual = ".".join(f'"{part}"' for part in str(item_data["qualified_name"]).split("."))
            new_tab.table_name = qual
            query = f'SELECT * FROM {qual}'
        elif code in ('POSTGRES', 'UDS'):
            schema = item_data.get("schema_name", "public")
            schema_quoted = f'"{schema}"'
            new_tab.table_name = f'{schema_quoted}.{table_name}'
            query = f'SELECT * FROM {schema_quoted}."{table_name}"'
        elif code == 'SQLITE':
            new_tab.table_name = f'{table_name}'
            query = f'SELECT * FROM {table_name}'
        elif code == 'CSV':
            new_tab.table_name = f'[{table_name}]'
            query = f'SELECT * FROM {table_name}'
        elif code == 'SERVICENOW':
            new_tab.table_name = table_name
            query = f'SELECT * FROM {table_name}'
        elif code in ('ORACLE', 'ORACLE_DB'):
            new_tab.table_name = table_name
            query = f'SELECT * FROM {table_name}'
        else:
            self.manager.show_error_popup(f"Unsupported db_type: {code}")
            return

        if order:
            query += f" ORDER BY 1 {order.upper()}"
        if limit:
            if code in ('ORACLE', 'ORACLE_DB'):
                query += f" FETCH FIRST {limit} ROWS ONLY"
            else:
                query += f" LIMIT {limit}"

        if code not in ('ORACLE', 'ORACLE_DB'):
            query += ";"

        query_editor.setPlainText(query)

        if execute_now:
            self.manager.tab_widget.setCurrentWidget(new_tab)
            self.manager.execute_query(conn_data, query)

    def _notify_deletion_success(self, object_name, object_type, sql, conn_data):
        """Standard notification after successful deletion of an object."""
        self.manager.status.showMessage(f"{object_type} '{object_name}' deleted.", 4000)
        self.manager.status_message_label.setText(f"{object_type} '{object_name}' deleted.")

        current_tab = self.manager.tab_widget.currentWidget()
        if not current_tab:
            self.manager.add_tab()
            current_tab = self.manager.tab_widget.currentWidget()

        if current_tab:
            message_view = current_tab.findChild(QPlainTextEdit, "message_view")
            if not message_view:
                message_view = current_tab.findChild(QTextEdit, "message_view")
            results_stack = current_tab.findChild(QStackedWidget, "results_stacked_widget")

            if message_view and results_stack:
                results_stack.setCurrentIndex(1)
                msg = f"{sql}\n\nQuery returned successfully."
                message_view.setPlainText(msg)

                # Focus the message view
                header = current_tab.findChild(QWidget, "resultsHeader")
                if header:
                    buttons = header.findChildren(QPushButton)
                    if len(buttons) >= 2:
                        buttons[0].setChecked(False)
                        buttons[1].setChecked(True)

        # Refresh object explorer tree
        self.manager._save_tree_expansion_state()
        self.manager.load_data()
        self.manager._restore_tree_expansion_state()
        # Reload schema while preserving expansion state
        self.manager._save_schema_tree_expansion_state()
        _db_type = conn_data.get('db_type') if conn_data else None
        if _db_type == 'postgres':
            self.manager.schema_loader.load_postgres_schema(conn_data)
        elif _db_type == 'sqlite':
            self.manager.schema_loader.load_sqlite_schema(conn_data)
        elif _db_type == 'csv':
            self.manager.schema_loader.load_csv_schema(conn_data)
        elif _db_type == 'servicenow':
            self.manager.load_servicenow_schema(conn_data)

    def show_table_properties(self, item_data, table_name):
        if not item_data:
            return

        dialog = TablePropertiesDialog(item_data, table_name, self.manager)
        dialog.show()

    def show_schema_properties(self, item_data, schema_name):
        if not item_data:
            return

        dialog = SchemaPropertiesDialog(item_data, schema_name, self.manager)
        dialog.show()

    def show_function_properties(self, item_data, function_name):
        if not item_data:
            return

        dialog = FunctionPropertiesDialog(item_data, function_name, self.manager)
        dialog.show()

    def show_sequence_properties(self, item_data, sequence_name):
        if not item_data:
            return

        dialog = SequencePropertiesDialog(item_data, sequence_name, self.manager)
        dialog.show()

    def show_extension_properties(self, item_data, ext_name):
        if not item_data:
            return

        dialog = ExtensionPropertiesDialog(item_data, ext_name, self.manager)
        dialog.show()

    def show_language_properties(self, item_data, lan_name):
        if not item_data:
            return

        dialog = LanguagePropertiesDialog(item_data, lan_name, self.manager)
        dialog.show()

    def show_fdw_properties(self, item_data, fdw_name):
        if not item_data:
            return

        dialog = FDWPropertiesDialog(item_data, fdw_name, self.manager)
        dialog.show()

    def show_foreign_server_properties(self, item_data, srv_name):
        if not item_data:
            return

        dialog = ForeignServerPropertiesDialog(item_data, srv_name, self.manager)
        dialog.show()

    def show_user_mapping_properties(self, item_data, user_name):
        if not item_data:
            return

        dialog = UserMappingPropertiesDialog(item_data, user_name, self.manager)
        dialog.show()

    def show_statistics(self, item_data, obj_name):
        if not item_data:
            return
            
        dialog = ObjectStatisticsDialog(item_data, obj_name, self.manager)
        dialog.show()

    def delete_table(self, item_data, table_name, cascade=False):
        if not item_data:
            return

        db_type = item_data.get('db_type')
        conn_data = item_data.get('conn_data')
        schema_name = item_data.get('schema_name')
        table_type = item_data.get('table_type', 'TABLE').upper()
        real_table_name = item_data.get('table_name', table_name)

        is_view = "VIEW" in table_type
        is_mview = "MATERIALIZED VIEW" in table_type
        
        if is_mview:
            object_type = "Materialized View"
        elif is_view:
            object_type = "View"
        else:
            object_type = "Table"
        
        confirm_msg = f"Are you sure you want to delete {object_type.lower()} '{table_name}'?"
        if cascade:
            confirm_msg += "\n\nThis will also delete ALL dependent objects (CASCADE)."
        confirm_msg += "\n\nThis action cannot be undone."

        reply = QMessageBox.question(
            self.manager,
            f'Confirm Delete {object_type}',
            confirm_msg,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )

        if reply == QMessageBox.StandardButton.No:
            return

        try:
            conn = None
            sql = ""
            if db_type == 'postgres':
                conn = db.create_postgres_connection(conn_data)
                schema_quoted = f'"{schema_name}"' if schema_name else ""
                full_name = f'{schema_quoted}."{real_table_name}"' if schema_quoted else f'"{real_table_name}"'
                if is_mview:
                    drop_cmd = "DROP MATERIALIZED VIEW"
                elif is_view:
                    drop_cmd = "DROP VIEW"
                else:
                    drop_cmd = "DROP TABLE"
                    
                cascade_cmd = " CASCADE" if cascade else ""
                sql = f"{drop_cmd} {full_name}{cascade_cmd};"
            elif db_type == 'sqlite':
                conn = db.create_sqlite_connection(conn_data.get('db_path'))
                drop_cmd = "DROP VIEW" if is_view else "DROP TABLE"
                sql = f'{drop_cmd} "{real_table_name}";'
            elif db_type == 'csv':
                folder_path = conn_data.get("db_path")
                file_path = os.path.join(folder_path, real_table_name)
                if os.path.exists(file_path):
                    os.remove(file_path)
                    self._notify_deletion_success(table_name, object_type, f"OS.REMOVE(\"{file_path}\")", conn_data)
                    return
                raise Exception(f"File not found: {file_path}")

            if conn and sql:
                cursor = conn.cursor()
                cursor.execute(sql)
                conn.commit()
                conn.close()

                self._notify_deletion_success(table_name, object_type, sql, conn_data)

        except Exception as e:
            QMessageBox.critical(self.manager, "Error", f"Failed to delete {object_type.lower()}:\n{e}")

    def truncate_table(self, item_data, table_name, cascade=False):
        """Truncate all rows from a table."""
        if not item_data:
            return

        db_type = item_data.get('db_type')
        conn_data = item_data.get('conn_data')
        schema_name = item_data.get('schema_name')
        real_table_name = item_data.get('table_name', table_name)
        
        confirm_msg = f"Are you sure you want to truncate table '{table_name}'?"
        if cascade:
            confirm_msg += "\n\nThis will also truncate ALL dependent tables (CASCADE)."
        confirm_msg += "\n\nThis will remove all data from the table."

        reply = QMessageBox.question(
            self.manager,
            'Confirm Truncate Table',
            confirm_msg,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )

        if reply == QMessageBox.StandardButton.No:
            return

        try:
            conn = None
            sql = ""
            if db_type == 'postgres':
                conn = db.create_postgres_connection(conn_data)
                schema_quoted = f'"{schema_name}"' if schema_name else ""
                full_name = f'{schema_quoted}."{real_table_name}"' if schema_quoted else f'"{real_table_name}"'
                cascade_cmd = " CASCADE" if cascade else ""
                sql = f"TRUNCATE TABLE {full_name}{cascade_cmd};"
            elif db_type == 'sqlite':
                conn = db.create_sqlite_connection(conn_data.get('db_path'))
                sql = f'DELETE FROM "{real_table_name}";'
            
            if conn and sql:
                cursor = conn.cursor()
                cursor.execute(sql)
                conn.commit()
                conn.close()

                self.manager.status.showMessage(f"Table '{table_name}' truncated.", 4000)
                # We use _notify_deletion_success to show the SQL in the message view
                self._notify_deletion_success(table_name, "Table Data", sql, conn_data)

        except Exception as e:
            QMessageBox.critical(self.manager, "Error", f"Failed to truncate table:\n{e}")

    def delete_schema(self, item_data, schema_name, cascade=False):
        """Perform DROP SCHEMA or DROP SCHEMA CASCADE on a PostgreSQL connection."""
        if not item_data:
            return

        db_type = item_data.get('db_type')
        conn_data = item_data.get('conn_data')

        if db_type != 'postgres':
            QMessageBox.warning(self.manager, "Not Supported", "Drop Schema is only supported for PostgreSQL.")
            return

        confirm_msg = f"Are you sure you want to delete schema '{schema_name}'?"
        if cascade:
            confirm_msg += "\n\nThis will also delete ALL objects within the schema (CASCADE)."
        confirm_msg += "\n\nThis action cannot be undone."

        reply = QMessageBox.question(
            self.manager,
            'Confirm Delete Schema',
            confirm_msg,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )

        if reply == QMessageBox.StandardButton.No:
            return

        try:
            sql = f'DROP SCHEMA "{schema_name}"{" CASCADE" if cascade else ""};'
            
            conn = db.create_postgres_connection(conn_data)
            cursor = conn.cursor()
            cursor.execute(sql)
            conn.commit()
            conn.close()

            self._notify_deletion_success(schema_name, "Schema", sql, conn_data)

        except Exception as e:
            QMessageBox.critical(self.manager, "Error", f"Failed to delete schema:\n{e}")


    def delete_sequence(self, item_data, sequence_name, cascade=False):
        """Perform DROP SEQUENCE or DROP SEQUENCE CASCADE on a PostgreSQL connection."""
        if not item_data:
            return

        conn_data = item_data.get('conn_data')
        schema_name = item_data.get('schema_name')

        confirm_msg = f"Are you sure you want to delete sequence '{sequence_name}'?"
        if cascade:
            confirm_msg += "\n\nThis will also delete ALL dependent objects (CASCADE)."
        confirm_msg += "\n\nThis action cannot be undone."

        reply = QMessageBox.question(
            self.manager,
            'Confirm Delete Sequence',
            confirm_msg,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )

        if reply == QMessageBox.StandardButton.No:
            return

        try:
            db_type = item_data.get('db_type')
            if db_type == 'oracle':
                owner = schema_name or conn_data.get('user', '')
                full_name = f'"{owner}"."{sequence_name}"' if owner else f'"{sequence_name}"'
                sql = f'DROP SEQUENCE {full_name}'
                conn = db.get_pooled_oracle_connection(conn_data=conn_data)
                cursor = conn.cursor()
                cursor.execute(sql)
                conn.commit()
                cursor.close()
                conn.close()
            else:
                schema_quoted = f'"{schema_name}"' if schema_name else ""
                full_name = f'{schema_quoted}."{sequence_name}"' if schema_quoted else f'"{sequence_name}"'
                sql = f'DROP SEQUENCE {full_name}{" CASCADE" if cascade else ""};'
                conn = db.create_postgres_connection(conn_data)
                cursor = conn.cursor()
                cursor.execute(sql)
                conn.commit()
                conn.close()

            self._notify_deletion_success(sequence_name, "Sequence", sql, conn_data)

        except Exception as e:
            QMessageBox.critical(self.manager, "Error", f"Failed to delete sequence:\n{e}")

    def delete_function(self, item_data, function_name, cascade=False):
        """Perform DROP FUNCTION or DROP FUNCTION CASCADE on a PostgreSQL connection."""
        if not item_data:
            return

        db_type = item_data.get('db_type')
        conn_data = item_data.get('conn_data')
        schema_name = item_data.get('schema_name')
        table_type = item_data.get('table_type', 'FUNCTION').upper()
        label = table_type.lower().capitalize()

        confirm_msg = f"Are you sure you want to delete {label.lower()} '{function_name}'?"
        if cascade and db_type != 'oracle':
            confirm_msg += "\n\nThis will also delete ALL dependent objects (CASCADE)."
        confirm_msg += "\n\nThis action cannot be undone."

        reply = QMessageBox.question(
            self.manager,
            f'Confirm Delete {label}',
            confirm_msg,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )

        if reply == QMessageBox.StandardButton.No:
            return

        try:
            if db_type == 'oracle':
                owner = schema_name or conn_data.get('user', '')
                full_name = f'"{owner}"."{function_name}"' if owner else f'"{function_name}"'
                drop_verb = "PACKAGE" if "PACKAGE" in table_type else ("PROCEDURE" if "PROCEDURE" in table_type else "FUNCTION")
                sql = f'DROP {drop_verb} {full_name}'
                conn = db.get_pooled_oracle_connection(conn_data=conn_data)
                cursor = conn.cursor()
                cursor.execute(sql)
                conn.commit()
                cursor.close()
                conn.close()
            else:
                schema_quoted = f'"{schema_name}"' if schema_name else ""
                full_name = f'{schema_quoted}."{function_name}"' if schema_quoted else f'"{function_name}"'
                sql = f'DROP FUNCTION {full_name}{" CASCADE" if cascade else ""};'
                conn = db.create_postgres_connection(conn_data)
                cursor = conn.cursor()
                cursor.execute(sql)
                conn.commit()
                conn.close()

            self._notify_deletion_success(function_name, label, sql, conn_data)

        except Exception as e:
            QMessageBox.critical(self.manager, "Error", f"Failed to delete {label.lower()}:\n{e}")

    def delete_language(self, item_data, language_name, cascade=False):
        """Perform DROP LANGUAGE or DROP LANGUAGE CASCADE on a PostgreSQL connection."""
        if not item_data:
            return

        conn_data = item_data.get('conn_data')

        confirm_msg = f"Are you sure you want to delete language '{language_name}'?"
        if cascade:
            confirm_msg += "\n\nThis will also delete ALL dependent objects (CASCADE)."
        confirm_msg += "\n\nThis action cannot be undone."

        reply = QMessageBox.question(
            self.manager,
            'Confirm Delete Language',
            confirm_msg,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )

        if reply == QMessageBox.StandardButton.No:
            return

        try:
            sql = f'DROP LANGUAGE "{language_name}"{" CASCADE" if cascade else ""};'
            
            conn = db.create_postgres_connection(conn_data)
            cursor = conn.cursor()
            cursor.execute(sql)
            conn.commit()
            conn.close()

            self._notify_deletion_success(language_name, "Language", sql, conn_data)

        except Exception as e:
            QMessageBox.critical(self.manager, "Error", f"Failed to delete language:\n{e}")

    def delete_trigger(self, item_data, trigger_name):
        """Perform DROP TRIGGER on a PostgreSQL connection."""
        if not item_data:
            return

        conn_data = item_data.get('conn_data')
        schema_name = item_data.get('schema_name')
        table_name = item_data.get('table_name')

        confirm_msg = f"Are you sure you want to delete trigger '{trigger_name}' on table '{schema_name}.{table_name}'?"
        confirm_msg += "\n\nThis action cannot be undone."

        reply = QMessageBox.question(
            self.manager,
            'Confirm Delete Trigger',
            confirm_msg,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )

        if reply == QMessageBox.StandardButton.No:
            return

        try:
            schema_quoted = f'"{schema_name}"' if schema_name else ""
            table_quoted = f'"{table_name}"' if table_name else ""
            full_name = f'{schema_quoted}.{table_quoted}' if schema_quoted else table_quoted
            sql = f'DROP TRIGGER "{trigger_name}" ON {full_name};'

            conn = db.create_postgres_connection(conn_data)
            cursor = conn.cursor()
            cursor.execute(sql)
            conn.commit()
            conn.close()

            self._notify_deletion_success(trigger_name, "Trigger", sql, conn_data)

        except Exception as e:
            QMessageBox.critical(self.manager, "Error", f"Failed to delete trigger:\n{e}")

    def enable_trigger(self, item_data, trigger_name, enable=True):
        """Enable or disable a trigger on a PostgreSQL table."""
        if not item_data:
            return

        conn_data = item_data.get('conn_data')
        schema_name = item_data.get('schema_name')
        table_name = item_data.get('table_name')

        action_word = "enable" if enable else "disable"
        action_sql = "ENABLE" if enable else "DISABLE"

        try:
            schema_quoted = f'"{schema_name}"' if schema_name else ""
            table_quoted = f'"{table_name}"' if table_name else ""
            full_name = f'{schema_quoted}.{table_quoted}' if schema_quoted else table_quoted
            sql = f'ALTER TABLE {full_name} {action_sql} TRIGGER "{trigger_name}";'

            conn = db.create_postgres_connection(conn_data)
            cursor = conn.cursor()
            cursor.execute(sql)
            conn.commit()
            conn.close()

            self.manager.status.showMessage(f"Trigger '{trigger_name}' {action_word}d.", 4000)
            self.manager.status_message_label.setText(f"Trigger '{trigger_name}' {action_word}d.")

            # Switch to message view and display the SQL run
            current_tab = self.manager.tab_widget.currentWidget()
            if current_tab:
                message_view = current_tab.findChild(QPlainTextEdit, "message_view")
                if not message_view:
                    message_view = current_tab.findChild(QTextEdit, "message_view")
                results_stack = current_tab.findChild(QStackedWidget, "results_stacked_widget")

                if message_view and results_stack:
                    results_stack.setCurrentIndex(1)
                    msg = f"{sql}\n\nQuery returned successfully."
                    message_view.setPlainText(msg)

            # Refresh object explorer tree, preserving states
            self.manager._save_tree_expansion_state()
            self.manager.load_data()
            self.manager._restore_tree_expansion_state()
            
            self.manager._save_schema_tree_expansion_state()
            self.manager.schema_loader.load_postgres_schema(conn_data)

        except Exception as e:
            QMessageBox.critical(self.manager, "Error", f"Failed to {action_word} trigger:\n{e}")

    def show_trigger_properties(self, item_data, trigger_name):
        if not item_data:
            return

        dialog = TriggerPropertiesDialog(item_data, trigger_name, self.manager)
        dialog.show()

    def drop_extension(self, item_data, extension_name, cascade=False):
        """Perform DROP EXTENSION or DROP EXTENSION CASCADE on a PostgreSQL connection."""
        if not item_data:
            return

        conn_data = item_data.get('conn_data')

        confirm_msg = f"Are you sure you want to delete extension '{extension_name}'?"
        if cascade:
            confirm_msg += "\n\nThis will also delete ALL dependent objects (CASCADE)."
        confirm_msg += "\n\nThis action cannot be undone."

        reply = QMessageBox.question(
            self.manager,
            'Confirm Delete Extension',
            confirm_msg,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )

        if reply == QMessageBox.StandardButton.No:
            return

        try:
            sql = f'DROP EXTENSION "{extension_name}"{" CASCADE" if cascade else ""};'
            
            conn = db.create_postgres_connection(conn_data)
            cursor = conn.cursor()
            cursor.execute(sql)
            conn.commit()
            conn.close()

            self._notify_deletion_success(extension_name, "Extension", sql, conn_data)

        except Exception as e:
            QMessageBox.critical(self.manager, "Error", f"Failed to delete extension:\n{e}")

    def drop_fdw(self, item_data, cascade=False):
        """Perform DROP FOREIGN DATA WRAPPER on a PostgreSQL connection."""
        if not item_data:
            return

        conn_data = item_data.get('conn_data')
        fdw_name = item_data.get('fdw_name')

        confirm_msg = f"Are you sure you want to delete Foreign Data Wrapper '{fdw_name}'?"
        if cascade:
            confirm_msg += "\n\nThis will also delete ALL dependent objects (CASCADE)."
        confirm_msg += "\n\nThis action cannot be undone."

        reply = QMessageBox.question(
            self.manager,
            'Confirm Delete FDW',
            confirm_msg,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )

        if reply == QMessageBox.StandardButton.No:
            return

        try:
            sql = f'DROP FOREIGN DATA WRAPPER "{fdw_name}"{" CASCADE" if cascade else ""};'
            
            conn = db.create_postgres_connection(conn_data)
            cursor = conn.cursor()
            cursor.execute(sql)
            conn.commit()
            conn.close()

            self._notify_deletion_success(fdw_name, "Foreign Data Wrapper", sql, conn_data)

        except Exception as e:
            QMessageBox.critical(self.manager, "Error", f"Failed to delete FDW:\n{e}")

    def drop_foreign_server(self, item_data, cascade=False):
        """Perform DROP SERVER on a PostgreSQL connection."""
        if not item_data:
            return

        conn_data = item_data.get('conn_data')
        server_name = item_data.get('server_name')

        confirm_msg = f"Are you sure you want to delete Foreign Server '{server_name}'?"
        if cascade:
            confirm_msg += "\n\nThis will also delete ALL dependent objects (CASCADE)."
        confirm_msg += "\n\nThis action cannot be undone."

        reply = QMessageBox.question(
            self.manager,
            'Confirm Delete Foreign Server',
            confirm_msg,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )

        if reply == QMessageBox.StandardButton.No:
            return

        try:
            sql = f'DROP SERVER "{server_name}"{" CASCADE" if cascade else ""};'
            
            conn = db.create_postgres_connection(conn_data)
            cursor = conn.cursor()
            cursor.execute(sql)
            conn.commit()
            conn.close()

            self._notify_deletion_success(server_name, "Foreign Server", sql, conn_data)

        except Exception as e:
            QMessageBox.critical(self.manager, "Error", f"Failed to delete foreign server:\n{e}")

    def drop_user_mapping(self, item_data, cascade=False):
        """Perform DROP USER MAPPING on a PostgreSQL connection."""
        if not item_data:
            return

        conn_data = item_data.get('conn_data')
        user_name = item_data.get('user_name')
        server_name = item_data.get('server_name')

        confirm_msg = f"Are you sure you want to delete user mapping for '{user_name}' on server '{server_name}'?"
        confirm_msg += "\n\nThis action cannot be undone."

        reply = QMessageBox.question(
            self.manager,
            'Confirm Delete User Mapping',
            confirm_msg,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )

        if reply == QMessageBox.StandardButton.No:
            return

        try:
            sql = f'DROP USER MAPPING FOR "{user_name}" SERVER "{server_name}";'
            
            conn = db.create_postgres_connection(conn_data)
            cursor = conn.cursor()
            cursor.execute(sql)
            conn.commit()
            conn.close()

            self._notify_deletion_success(f"{user_name} on {server_name}", "User Mapping", sql, conn_data)

        except Exception as e:
            QMessageBox.critical(self.manager, "Error", f"Failed to delete user mapping:\n{e}")



    def _notify_creation_success(self, object_name, object_type, conn_data):
        """Standard notification after successful creation of an object."""
        self.manager.status.showMessage(f"{object_type} '{object_name}' created.", 4000)
        self.manager.status_message_label.setText(f"{object_type} '{object_name}' created.")

        current_tab = self.manager.tab_widget.currentWidget()
        if not current_tab:
            self.manager.add_tab()
            current_tab = self.manager.tab_widget.currentWidget()

        if current_tab:
            message_view = current_tab.findChild(QPlainTextEdit, "message_view")
            if not message_view:
                message_view = current_tab.findChild(QTextEdit, "message_view")
            results_stack = current_tab.findChild(QStackedWidget, "results_stacked_widget")

            if message_view and results_stack:
                results_stack.setCurrentIndex(1)
                msg = f"CREATE {object_type.upper()}\n\nQuery returned successfully."
                message_view.setPlainText(msg)

                # Focus the message view
                header = current_tab.findChild(QWidget, "resultsHeader")
                if header:
                    buttons = header.findChildren(QPushButton)
                    if len(buttons) >= 2:
                        buttons[0].setChecked(False)
                        buttons[1].setChecked(True)

        # Refresh object explorer tree
        self.manager._save_tree_expansion_state()
        self.manager.load_data()
        self.manager._restore_tree_expansion_state()
        # Reload schema while preserving expansion state
        self.manager._save_schema_tree_expansion_state()
        _db_type = conn_data.get('db_type') if conn_data else None
        if _db_type == 'postgres':
            self.manager.schema_loader.load_postgres_schema(conn_data)
        elif _db_type == 'sqlite':
            self.manager.schema_loader.load_sqlite_schema(conn_data)
        elif _db_type == 'csv':
            self.manager.schema_loader.load_csv_schema(conn_data)
        elif _db_type == 'servicenow':
            self.manager.load_servicenow_schema(conn_data)

    def open_create_table_template(self, item_data, table_name=None):
        if not item_data:
            return

        db_type = item_data.get('db_type')
        conn_data = item_data.get('conn_data')

        if not conn_data:
            QMessageBox.critical(self.manager, "Error", "Connection data is missing!")
            return

        if db_type == 'postgres':
            try:
                conn = db.create_postgres_connection(conn_data)
                cursor = conn.cursor()
                cursor.execute("SELECT nspname FROM pg_namespace WHERE nspname NOT LIKE 'pg_%' AND nspname != 'information_schema' ORDER BY nspname")
                schemas = [row[0] for row in cursor.fetchall()]
                cursor.execute("SELECT current_user")
                current_user = cursor.fetchone()[0]
                conn.close()

                dialog = CreateTableDialog(self.manager, schemas, current_user, db_type="postgres")
                if dialog.exec() == QDialog.DialogCode.Accepted:
                    data = dialog.get_sql_data()

                    cols_sql = []
                    pk_cols = []
                    for col in data['columns']:
                        col_def = f'"{col["name"]}" {col["type"]}'
                        cols_sql.append(col_def)
                        if col['pk']:
                            pk_cols.append(f'"{col["name"]}"')

                    if pk_cols:
                        cols_sql.append(f'PRIMARY KEY ({", ".join(pk_cols)})')

                    sql = f'CREATE TABLE "{data["schema"]}"."{data["name"]}" (\n    {", ".join(cols_sql)}\n);'

                    conn = db.create_postgres_connection(conn_data)
                    cursor = conn.cursor()
                    cursor.execute(sql)
                    conn.commit()
                    conn.close()

                    self._notify_creation_success(data["name"], "Table", conn_data)

            except Exception as e:
                QMessageBox.critical(self.manager, "Error", f"Failed to create table:\n{e}")


        elif db_type == 'sqlite':
            try:
                dialog = CreateTableDialog(self.manager, schemas=None, current_user="", db_type="sqlite")

                if dialog.exec() == QDialog.DialogCode.Accepted:
                    data = dialog.get_sql_data()

                    cols_sql = []
                    for col in data['columns']:
                        pk = "PRIMARY KEY" if col['pk'] else ""
                        cols_sql.append(f'"{col["name"]}" {col["type"]} {pk}')

                    sql = f'CREATE TABLE "{data["name"]}" (\n    {", ".join(cols_sql)}\n);'

                    conn = db.create_sqlite_connection(conn_data.get('db_path'))
                    if not conn:
                        raise Exception("Could not open SQLite database file.")

                    cursor = conn.cursor()
                    cursor.execute(sql)
                    conn.commit()
                    conn.close()

                    self._notify_creation_success(data["name"], "Table", conn_data)

            except Exception as e:
                QMessageBox.critical(self.manager, "Error", f"Failed to create SQLite table:\n{e}")

        else:
            QMessageBox.warning(self.manager, "Not Supported", f"Interactive table creation is not supported for {db_type} yet.")

    def open_create_view_template(self, item_data):
        if not item_data:
            return

        db_type = item_data.get('db_type')
        conn_data = item_data.get('conn_data')

        if not conn_data:
            QMessageBox.critical(self.manager, "Error", "Connection data is missing!")
            return

        if db_type == 'postgres':
            try:
                conn = db.create_postgres_connection(conn_data)
                cursor = conn.cursor()
                cursor.execute("SELECT nspname FROM pg_namespace WHERE nspname NOT LIKE 'pg_%' AND nspname != 'information_schema' ORDER BY nspname")
                schemas = [row[0] for row in cursor.fetchall()]
                conn.close()

                dialog = CreateViewDialog(self.manager, schemas, db_type="postgres")
                if dialog.exec() == QDialog.DialogCode.Accepted:
                    data = dialog.get_data()
                    cols = f" ({data['columns']})" if data.get('columns') else ""
                    sql = f'CREATE OR REPLACE VIEW "{data["schema"]}"."{data["name"]}"{cols} AS\n{data["definition"]};'

                    conn = db.create_postgres_connection(conn_data)
                    cursor = conn.cursor()
                    cursor.execute(sql)
                    conn.commit()
                    conn.close()

                    self._notify_creation_success(data["name"], "View", conn_data)

            except Exception as e:
                QMessageBox.critical(self.manager, "Error", f"Failed to create Postgres view:\n{e}")

        elif db_type == 'sqlite':
            try:
                dialog = CreateViewDialog(self.manager, schemas=None, db_type="sqlite")
                if dialog.exec() == QDialog.DialogCode.Accepted:
                    data = dialog.get_data()
                    cols = f" ({data['columns']})" if data.get('columns') else ""
                    sql = f'CREATE VIEW "{data["name"]}"{cols} AS\n{data["definition"]};'

                    conn = db.create_sqlite_connection(conn_data.get('db_path'))
                    cursor = conn.cursor()
                    cursor.execute(sql)
                    conn.commit()
                    conn.close()

                    self._notify_creation_success(data["name"], "View", conn_data)

            except Exception as e:
                QMessageBox.critical(self.manager, "Error", f"Failed to create SQLite view:\n{e}")

        else:
            QMessageBox.warning(self.manager, "Not Supported", f"Interactive view creation is not supported for {db_type} yet.")


    def open_create_materialized_view_dialog(self, item_data):
        if not item_data:
            return

        db_type = item_data.get('db_type')
        conn_data = item_data.get('conn_data')

        if db_type != 'postgres' or not conn_data:
            QMessageBox.warning(self.manager, "Not Supported", "Materialized Views are only supported for PostgreSQL.")
            return

        try:
            conn = db.create_postgres_connection(conn_data)
            cursor = conn.cursor()
            cursor.execute("SELECT nspname FROM pg_namespace WHERE nspname NOT LIKE 'pg_%' AND nspname != 'information_schema' ORDER BY nspname")
            schemas = [row[0] for row in cursor.fetchall()]
            conn.close()

            dialog = CreateMaterializedViewDialog(self.manager, schemas, db_type="postgres")
            if dialog.exec() == QDialog.DialogCode.Accepted:
                data = dialog.get_data()
                no_data = " WITH NO DATA" if data.get("with_no_data") else ""
                sql = f'CREATE MATERIALIZED VIEW "{data["schema"]}"."{data["name"]}" AS\n{data["definition"]}{no_data};'

                conn = db.create_postgres_connection(conn_data)
                cursor = conn.cursor()
                cursor.execute(sql)
                conn.commit()
                conn.close()

                self._notify_creation_success(data["name"], "Materialized View", conn_data)

        except Exception as e:
            QMessageBox.critical(self.manager, "Error", f"Failed to create Materialized View:\n{e}")

    def open_create_trigger_dialog(self, item_data):
        """Open a dialog to CREATE TRIGGER on a PostgreSQL table."""
        if not item_data:
            return

        db_type = item_data.get('db_type')
        conn_data = item_data.get('conn_data')

        if db_type != 'postgres' or not conn_data:
            QMessageBox.warning(self.manager, "Not Supported", "Triggers are only supported for PostgreSQL.")
            return

        try:
            conn = db.create_postgres_connection(conn_data)
            cursor = conn.cursor()
            
            # Get schemas
            cursor.execute("SELECT nspname FROM pg_namespace WHERE nspname NOT LIKE 'pg_%' AND nspname != 'information_schema' ORDER BY nspname")
            schemas = [row[0] for row in cursor.fetchall()]
            
            # Get tables for the current schema
            schema_name = item_data.get('schema_name', 'public')
            cursor.execute("""
                SELECT relname FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = %s AND c.relkind = 'r'
                ORDER BY relname
            """, (schema_name,))
            tables = [row[0] for row in cursor.fetchall()]
            
            conn.close()

            dialog = CreateTriggerDialog(self.manager, schemas, tables, db_type="postgres")
            
            # Pre-fill schema and table if available from item_data
            if schema_name:
                index = dialog.schema_combo.findText(schema_name)
                if index >= 0:
                    dialog.schema_combo.setCurrentIndex(index)
            
            table_name = item_data.get('table_name')
            if table_name:
                index = dialog.table_combo.findText(table_name)
                if index >= 0:
                    dialog.table_combo.setCurrentIndex(index)
            
            if dialog.exec() == QDialog.DialogCode.Accepted:
                data = dialog.get_data()
                
                # Generate SQL
                if data.get("custom_sql"):
                    sql = data["custom_sql"]
                else:
                    when_clause = f" WHEN ({data['when_condition']})" if data['when_condition'] else ""
                    sql = f'CREATE TRIGGER "{data["name"]}" {data["timing"]} {data["event"]}{when_clause} ON "{data["schema"]}"."{data["table"]}" FOR EACH ROW EXECUTE FUNCTION {data["function"]};'

                conn = db.create_postgres_connection(conn_data)
                cursor = conn.cursor()
                cursor.execute(sql)
                conn.commit()
                conn.close()

                self._notify_creation_success(data["name"], "Trigger", conn_data)

        except Exception as e:
            QMessageBox.critical(self.manager, "Error", f"Failed to create Trigger:\n{e}")

    def open_create_function_dialog(self, item_data):
        """Open a dialog to CREATE FUNCTION on a PostgreSQL connection."""
        if not item_data:
            return

        db_type = item_data.get('db_type')
        conn_data = item_data.get('conn_data')

        if db_type != 'postgres' or not conn_data:
            QMessageBox.warning(self.manager, "Not Supported", "Functions are only supported for PostgreSQL.")
            return

        try:
            conn = db.create_postgres_connection(conn_data)
            cursor = conn.cursor()
            
            # Get schemas
            cursor.execute("SELECT nspname FROM pg_namespace WHERE nspname NOT LIKE 'pg_%' AND nspname != 'information_schema' ORDER BY nspname")
            schemas = [row[0] for row in cursor.fetchall()]
            
            conn.close()

            dialog = CreateFunctionDialog(self.manager, schemas, current_user=conn_data.get('user', 'postgres'), db_type="postgres")
            
            # Pre-fill schema if available from item_data
            schema_name = item_data.get('schema_name', 'public')
            if schema_name:
                index = dialog.schema_combo.findText(schema_name)
                if index >= 0:
                    dialog.schema_combo.setCurrentIndex(index)
            
            if dialog.exec() == QDialog.DialogCode.Accepted:
                data = dialog.get_data()
                
                # Generate SQL
                params = []
                for param in data.get('parameters', []):
                    mode = param.get('mode', '')
                    if mode:
                        params.append(f"{mode} {param['name']} {param['type']}")
                    else:
                        params.append(f"{param['name']} {param['type']}")
                
                params_str = ', '.join(params) if params else ''
                
                volatility = data.get('volatility', 'VOLATILE')
                leakproof = 'LEAKPROOF' if data.get('leakproof') else ''
                security = 'SECURITY DEFINER' if data.get('security_definer') else 'SECURITY INVOKER'
                
                sql = f'''CREATE OR REPLACE FUNCTION "{data["schema"]}"."{data["name"]}"({params_str})
RETURNS {data["return_type"]}
LANGUAGE {data["language"]}
{volatility}
{leakproof}
{security}
AS $$
{data["body"]}
$$;'''

                conn = db.create_postgres_connection(conn_data)
                cursor = conn.cursor()
                cursor.execute(sql)
                conn.commit()
                conn.close()

                self._notify_creation_success(data["name"], "Function", conn_data)

        except Exception as e:
            QMessageBox.critical(self.manager, "Error", f"Failed to create Function:\n{e}")

    def open_create_trigger_function_dialog(self, item_data):
        """Open a dialog to CREATE TRIGGER FUNCTION on a PostgreSQL connection."""
        if not item_data:
            return

        db_type = item_data.get('db_type')
        conn_data = item_data.get('conn_data')

        if db_type != 'postgres' or not conn_data:
            QMessageBox.warning(self.manager, "Not Supported", "Trigger Functions are only supported for PostgreSQL.")
            return

        try:
            conn = db.create_postgres_connection(conn_data)
            cursor = conn.cursor()
            
            # Get schemas
            cursor.execute("SELECT nspname FROM pg_namespace WHERE nspname NOT LIKE 'pg_%' AND nspname != 'information_schema' ORDER BY nspname")
            schemas = [row[0] for row in cursor.fetchall()]
            
            conn.close()

            dialog = CreateTriggerFunctionDialog(self.manager, schemas, current_user=conn_data.get('user', 'postgres'), db_type="postgres")
            
            # Pre-fill schema if available from item_data
            schema_name = item_data.get('schema_name', 'public')
            if schema_name:
                index = dialog.schema_combo.findText(schema_name)
                if index >= 0:
                    dialog.schema_combo.setCurrentIndex(index)
            
            if dialog.exec() == QDialog.DialogCode.Accepted:
                data = dialog.get_data()
                
                # Generate SQL
                volatility = data.get('volatility', 'VOLATILE')
                leakproof = 'LEAKPROOF' if data.get('leakproof') else ''
                security = 'SECURITY DEFINER' if data.get('security_definer') else 'SECURITY INVOKER'
                
                sql = f'''CREATE OR REPLACE FUNCTION "{data["schema"]}"."{data["name"]}"()
RETURNS TRIGGER
LANGUAGE {data["language"]}
{volatility}
{leakproof}
{security}
AS $$
{data["body"]}
$$;'''

                conn = db.create_postgres_connection(conn_data)
                cursor = conn.cursor()
                cursor.execute(sql)
                conn.commit()
                conn.close()

                self._notify_creation_success(data["name"], "Trigger Function", conn_data)

        except Exception as e:
            QMessageBox.critical(self.manager, "Error", f"Failed to create Trigger Function:\n{e}")

    def open_create_sequence_dialog(self, item_data):
        """Open a dialog to CREATE SEQUENCE on a PostgreSQL connection."""
        if not item_data:
            return

        db_type = item_data.get('db_type')
        conn_data = item_data.get('conn_data')

        if db_type != 'postgres' or not conn_data:
            QMessageBox.warning(self.manager, "Not Supported", "Sequences are only supported for PostgreSQL.")
            return

        try:
            conn = db.create_postgres_connection(conn_data)
            cursor = conn.cursor()
            
            # Get schemas
            cursor.execute("SELECT nspname FROM pg_namespace WHERE nspname NOT LIKE 'pg_%' AND nspname != 'information_schema' ORDER BY nspname")
            schemas = [row[0] for row in cursor.fetchall()]
            
            conn.close()

            dialog = CreateSequenceDialog(self.manager, schemas, current_user=conn_data.get('user', 'postgres'), db_type="postgres")
            
            # Pre-fill schema if available from item_data
            schema_name = item_data.get('schema_name', 'public')
            if schema_name:
                index = dialog.schema_combo.findText(schema_name)
                if index >= 0:
                    dialog.schema_combo.setCurrentIndex(index)
            
            if dialog.exec() == QDialog.DialogCode.Accepted:
                data = dialog.get_data()
                
                # Generate SQL
                options = []
                options.append(f"START WITH {data['start_value']}")
                options.append(f"INCREMENT BY {data['increment']}")
                
                if data.get('min_value'):
                    options.append(f"MINVALUE {data['min_value']}")
                else:
                    options.append("NO MINVALUE")
                
                if data.get('max_value'):
                    options.append(f"MAXVALUE {data['max_value']}")
                else:
                    options.append("NO MAXVALUE")
                
                options.append(f"CACHE {data['cache']}")
                
                if data.get('cycle'):
                    options.append("CYCLE")
                else:
                    options.append("NO CYCLE")
                
                if data.get('owned_by'):
                    options.append(f"OWNED BY {data['owned_by']}")
                
                options_str = ' '.join(options)
                
                sql = f'CREATE SEQUENCE "{data["schema"]}"."{data["name"]}" {options_str};'

                conn = db.create_postgres_connection(conn_data)
                cursor = conn.cursor()
                cursor.execute(sql)
                conn.commit()
                conn.close()

                self._notify_creation_success(data["name"], "Sequence", conn_data)

        except Exception as e:
            QMessageBox.critical(self.manager, "Error", f"Failed to create Sequence:\n{e}")

    def open_create_foreign_table_dialog(self, item_data):
        """Open a dialog to CREATE FOREIGN TABLE on a PostgreSQL connection."""
        if not item_data:
            return

        db_type = item_data.get('db_type')
        conn_data = item_data.get('conn_data')

        if db_type != 'postgres' or not conn_data:
            QMessageBox.warning(self.manager, "Not Supported", "Foreign Tables are only supported for PostgreSQL.")
            return
            
        parent_widget = self.manager.main_window
        overlay = LoadingOverlay(parent_widget, label="Loading...")
        overlay.show_overlay()

        _conn_data = dict(conn_data)

        def _fetch_data():
            try:
                conn = db.create_postgres_connection(_conn_data)
                cursor = conn.cursor()
                
                # Get schemas
                cursor.execute("SELECT nspname FROM pg_namespace WHERE nspname NOT LIKE 'pg_%' AND nspname != 'information_schema' ORDER BY nspname")
                schemas = [row[0] for row in cursor.fetchall()]
                
                # Get foreign servers
                cursor.execute("SELECT srvname FROM pg_foreign_server ORDER BY srvname")
                servers = [row[0] for row in cursor.fetchall()]
                
                conn.close()
                return {"schemas": schemas, "servers": servers}
            except Exception as e:
                return e

        worker = WorkerThread(_fetch_data)

        def _on_loaded(result, error):
            overlay.hide_overlay()
            overlay.deleteLater()
            
            if isinstance(result, Exception):
                QMessageBox.critical(self.manager, "Error", f"Failed to fetch data for Foreign Table dialog:\n{result}")
                return
            
            if error:
                QMessageBox.critical(self.manager, "Error", f"Failed to fetch data for Foreign Table dialog:\n{error}")
                return
                
            schemas = result.get("schemas", [])
            servers = result.get("servers", [])
            
            try:
                dialog = CreateForeignTableDialog(self.manager, schemas, servers, db_type="postgres")
                
                # Pre-fill schema if available from item_data
                schema_name = item_data.get('schema_name', 'public')
                if schema_name:
                    index = dialog.schema_combo.findText(schema_name)
                    if index >= 0:
                        dialog.schema_combo.setCurrentIndex(index)
                
                if dialog.exec() == QDialog.DialogCode.Accepted:
                    data = dialog.get_data()
                    
                    # Generate SQL
                    columns = []
                    for col in data.get('columns', []):
                        columns.append(f"{col['name']} {col['type']}")
                    
                    columns_str = ', '.join(columns)
                
                    server_options = []
                    for key, value in data.get('server_options', {}).items():
                        server_options.append(f"{key} '{value}'")
                    
                    server_options_str = ', '.join(server_options) if server_options else ''
                    
                    foreign_table = data.get('foreign_table', '')
                    if foreign_table:
                        foreign_table_str = f"OPTIONS (table_name '{foreign_table}')"
                    else:
                        foreign_table_str = ''
                    
                    sql = f'''CREATE FOREIGN TABLE "{data["schema"]}"."{data["name"]}" ({columns_str})
SERVER "{data["server"]}"
{foreign_table_str}
{server_options_str};'''

                    conn = db.create_postgres_connection(conn_data)
                    cursor = conn.cursor()
                    cursor.execute(sql)
                    conn.commit()
                    conn.close()

                    self._notify_creation_success(data["name"], "Foreign Table", conn_data)

            except Exception as e:
                QMessageBox.critical(self.manager, "Error", f"Failed to create Foreign Table:\n{e}")

        worker.finished_signal.connect(_on_loaded)
        self._ft_worker = worker
        worker.start()

    def open_usql_tool(self, item_data):
        """Open the UDS USQL tool terminal."""
        if not item_data:
            return
        conn_data = item_data.get("conn_data") or item_data
        open_usql_tool(conn_data, self.manager)

    def open_psql_tool(self, item_data):
        """Open the native psql terminal for a PostgreSQL connection."""
        if not item_data:
            return
        conn_data = item_data.get("conn_data") or item_data
        open_psql_tool(conn_data, self.manager)

    def open_sqlplus_tool(self, item_data):
        """Open the native SQL*Plus terminal for an Oracle connection."""
        if not item_data:
            return
        conn_data = item_data.get("conn_data") or item_data
        open_sqlplus_tool(conn_data, self.manager)

    def refresh_materialized_view(self, item_data, name, concurrently=False):
        if not item_data:
            return

        conn_data = item_data.get('conn_data')
        schema = item_data.get('schema_name', 'public')
        
        try:
            concurrent_str = " CONCURRENTLY" if concurrently else ""
            sql = f'REFRESH MATERIALIZED VIEW{concurrent_str} "{schema}"."{name}";'
            
            self.manager.status.showMessage(f"Refreshing materialized view '{name}'...", 4000)
            
            conn = db.create_postgres_connection(conn_data)
            cursor = conn.cursor()
            cursor.execute(sql)
            conn.commit()
            conn.close()
            
            self.manager.status.showMessage(f"Materialized view '{name}' refreshed successfully.", 4000)
            
            # Show in messages tab
            self._notify_generic_success(name, "Materialized View Refreshed", sql)
            
        except Exception as e:
            QMessageBox.critical(self.manager, "Error", f"Failed to refresh materialized view:\n{e}")

    def _notify_generic_success(self, object_name, operation, sql):
        """Generic notification for successful operations in the Messages tab."""
        current_tab = self.manager.tab_widget.currentWidget()
        if not current_tab:
            new_tab = self.manager.add_tab()
            current_tab = new_tab

        if current_tab:
            message_view = current_tab.findChild(QPlainTextEdit, "message_view")
            if not message_view:
                message_view = current_tab.findChild(QTextEdit, "message_view")
            results_stack = current_tab.findChild(QStackedWidget, "results_stacked_widget")

            if message_view and results_stack:
                results_stack.setCurrentIndex(1)
                msg = f"{sql}\n\n{operation} successfully."
                message_view.setPlainText(msg)
                
                # Switch tab buttons style (internal convenience)
                header = current_tab.findChild(QWidget, "resultsHeader")
                if header:
                    buttons = header.findChildren(QPushButton)
                    if len(buttons) >= 2:
                        buttons[0].setChecked(False)
                        buttons[1].setChecked(True)

    def export_schema_table_rows(self, item_data, table_name):
        if not item_data:
            return

        dialog = ExportDialog(self.manager, f"{table_name}_export.csv")
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        export_options = dialog.get_options()
        if not export_options['filename']:
            QMessageBox.warning(self.manager, "No Filename", "Export cancelled. No filename specified.")
            return

        conn_data = item_data['conn_data']
        conn_data['code'] = (conn_data.get('code') or item_data.get('db_type') or '').upper()

        code = conn_data.get('code')

        if code == 'UDS' and item_data.get('qualified_name'):
            qual = ".".join(f'"{part}"' for part in str(item_data['qualified_name']).split("."))
            query = f'SELECT * FROM {qual}'
            object_name = str(item_data['qualified_name'])
        elif code == 'POSTGRES':
            schema_name = item_data.get('schema_name', 'public')
            schema_quoted = f'"{schema_name}"'
            query = f'SELECT * FROM {schema_quoted}.{table_name}'
            object_name = f"{schema_name}.{table_name}"
        else:
            query = f'SELECT * FROM "{table_name}"'
            object_name = table_name

        full_process_id = str(uuid.uuid4())
        short_id = full_process_id[:8]

        def on_data_fetched_for_export(_conn_data, _query, results, columns, _column_specs, row_count, _elapsed_time, _is_select_query):
            self.manager.status_message_label.setText("Data fetched. Starting export process")
            model = QStandardItemModel()
            model.setColumnCount(len(columns))
            model.setRowCount(len(results))
            model.setHorizontalHeaderLabels(columns)

            for row_idx, row in enumerate(results):
                for col_idx, cell in enumerate(row):
                    model.setItem(row_idx, col_idx, QStandardItem(str(cell)))

            if export_options["delimiter"] == ',':
                export_options["delimiter"] = None

            conn_name = conn_data.get("short_name", conn_data.get("name", "Unknown"))
            conn_id = conn_data.get("id")

            initial_data = {
                "pid": short_id,
                "type": "Export Data",
                "status": "Running",
                "server": conn_name,
                "object": object_name,
                "time_taken": "...",
                "start_time": datetime.datetime.now().strftime("%Y-%m-%d, %I:%M:%S %p"),
                "details": f"Exporting {row_count} rows to {os.path.basename(export_options['filename'])}",
                "_conn_id": conn_id,
            }

            signals = ProcessSignals()
            signals.started.connect(self.manager.handle_process_started)
            signals.finished.connect(self.manager.handle_process_finished)
            signals.error.connect(self.manager.handle_process_error)

            self.manager.thread_pool.start(
                RunnableExportFromModel(short_id, model, export_options, signals)
            )

            emit_process_started(signals, short_id, initial_data)

        self.manager.status_message_label.setText(f"Fetching data from {table_name} for export")

        query_signals = QuerySignals()
        query_runnable = RunnableQuery(conn_data, query, query_signals)

        query_signals.finished.connect(on_data_fetched_for_export)
        query_signals.error.connect(
            lambda conn, q, rc, et, err: self.manager.show_error_popup(
                f"Failed to fetch data for export:\n{err}"
            )
        )

        self.manager.thread_pool.start(query_runnable)

    # Create Schema (PostgreSQL)

    def open_create_schema_dialog(self, item_data):
        """Open a pgAdmin-style dialog to CREATE SCHEMA on a PostgreSQL connection."""
        if not item_data:
            return

        conn_data = item_data.get("conn_data")
        db_type   = item_data.get("db_type", "")

        if db_type != "postgres" or not conn_data:
            QMessageBox.warning(
                self.manager,
                "Not Supported",
                "Create Schema is only supported for PostgreSQL connections.",
            )
            return

        # Fetch existing users/roles for the Owner dropdown
        existing_roles = []
        cur_user       = ""
        try:
            conn   = db.create_postgres_connection(conn_data)
            cursor = conn.cursor()
            
            # Get current user for defaulting the owner
            cursor.execute("SELECT current_user;")
            cur_user = cursor.fetchone()[0]
            
            # Get all login roles
            cursor.execute(
                "SELECT rolname FROM pg_roles WHERE rolcanlogin ORDER BY rolname;"
            )
            existing_roles = [row[0] for row in cursor.fetchall()]
            conn.close()
        except Exception:
            pass  # Owner field will just be an empty text input or standard dropdown

        # Build dialog
 
        dialog = QDialog(self.manager)
        dialog.setWindowTitle("Create Schema")
        dialog.setFixedSize(460, 260)
        dialog.setWindowFlags(
            Qt.WindowType.Dialog
            | Qt.WindowType.WindowTitleHint
            | Qt.WindowType.WindowCloseButtonHint
            | Qt.WindowType.CustomizeWindowHint
        )
        dialog.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        dialog.setStyleSheet(self.manager._get_dialog_style())

        # Widgets 
        title_lbl = QLabel("Create Schema")
        title_lbl.setObjectName("dialogTitle")

        subtitle_lbl = QLabel(
            f"Create a new schema in <b>{conn_data.get('name', 'database')}</b>."
        )
        subtitle_lbl.setObjectName("dialogSubtitle")
        subtitle_lbl.setTextFormat(Qt.TextFormat.RichText)

        name_input = QLineEdit()
        name_input.setPlaceholderText("my_schema")

        owner_input = QComboBox() if existing_roles else QLineEdit()
        if existing_roles:
            owner_input.addItem("")          # empty = no AUTHORIZATION clause
            owner_input.addItems(existing_roles)
            owner_input.setEditable(True)
            
            # Default to current user if available
            if cur_user and cur_user in existing_roles:
                owner_input.setCurrentText(cur_user)
        else:
            owner_input.setPlaceholderText("(optional) owner role")
            if cur_user:
                owner_input.setText(cur_user)

        if_not_exists_chk = QCheckBox("IF NOT EXISTS  (skip if schema already exists)")

        save_btn   = PrimaryButton("Create")
        cancel_btn = SecondaryButton("Cancel")

        #Layout
        form = QFormLayout()
        form.setSpacing(10)
        form.addRow("Name:",  name_input)
        form.addRow("Owner:", owner_input)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(save_btn)

        main_layout = QVBoxLayout(dialog)
        main_layout.setContentsMargins(22, 20, 22, 18)
        main_layout.setSpacing(14)
        main_layout.addWidget(title_lbl)
        main_layout.addWidget(subtitle_lbl)
        main_layout.addLayout(form)
        main_layout.addWidget(if_not_exists_chk)
        main_layout.addStretch()
        main_layout.addLayout(btn_row)

        cancel_btn.clicked.connect(dialog.reject)

        def _on_create():
            schema_name = name_input.text().strip()
            if not schema_name:
                QMessageBox.warning(dialog, "Missing Info", "Schema name is required.")
                return

            if isinstance(owner_input, QComboBox):
                owner = owner_input.currentText().strip()
            else:
                owner = owner_input.text().strip()

            if_ne = if_not_exists_chk.isChecked()

            # Build SQL
            clause  = "IF NOT EXISTS " if if_ne else ""
            auth    = f" AUTHORIZATION \"{owner}\"" if owner else ""
            sql     = f'CREATE SCHEMA {clause}"{schema_name}"{auth};'

            try:
                conn   = db.create_postgres_connection(conn_data)
                cursor = conn.cursor()
                cursor.execute(sql)
                conn.commit()
                conn.close()

                dialog.accept()

                self.manager.status.showMessage(
                    f"Schema '{schema_name}' created successfully.", 4000
                )
                self.manager.status_message_label.setText(
                    f"Schema '{schema_name}' created."
                )

                # Reload the schema tree
                self.manager.schema_loader.load_postgres_schema(conn_data)

            except Exception as exc:
                QMessageBox.critical(
                    dialog, "Error", f"Failed to create schema:\n{exc}"
                )

        save_btn.clicked.connect(_on_create)
        name_input.returnPressed.connect(_on_create)
        dialog.exec()


    # SEARCH & STATISTICS

    def open_search_objects_dialog(self, item_data):
        if not item_data:
            return
        conn_data = item_data.get('conn_data', item_data)
        dialog = SearchObjectsDialog(self.manager, conn_data, parent=self.manager)
        dialog.show()

    def fetch_search_results(self, conn_data, query_text):
        """Executes a consolidated PostgreSQL search query across system catalogs."""
        conn = db.create_postgres_connection(conn_data)
        if not conn:
            raise Exception("Failed to establish PostgreSQL connection.")
            
        cursor = conn.cursor()
        
        # We use a UNION ALL query to fetch everything in one pass and sort server-side.
        sql = """
        SELECT schema, name, type FROM (
            -- Tables, Views, Sequences, Indexes, Foreign Tables, Materialized Views
            SELECT 
                n.nspname AS schema,
                c.relname AS name,
                CASE c.relkind
                    WHEN 'r' THEN 'Table'
                    WHEN 'v' THEN 'View'
                    WHEN 'f' THEN 'Foreign Table'
                    WHEN 'i' THEN 'Index'
                    WHEN 'S' THEN 'Sequence'
                    WHEN 'm' THEN 'Materialized View'
                    ELSE 'Other'
                END AS type
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname NOT LIKE 'pg_%%' 
            AND n.nspname != 'information_schema'
            
            UNION ALL
            
            -- Functions
            SELECT 
                n.nspname AS schema,
                p.proname || '(' || COALESCE(pg_get_function_arguments(p.oid), '') || ')' AS name,
                'Function' AS type
            FROM pg_proc p
            JOIN pg_namespace n ON n.oid = p.pronamespace
            WHERE n.nspname NOT LIKE 'pg_%%' 
            AND n.nspname != 'information_schema'

            UNION ALL

            -- Schemas
            SELECT 
                '' AS schema,
                nspname AS name,
                'Schema' AS type
            FROM pg_namespace
            WHERE nspname NOT LIKE 'pg_%%' 
            AND nspname != 'information_schema'

            UNION ALL

            -- Extensions
            SELECT 
                '' AS schema,
                extname AS name,
                'Extension' AS type
            FROM pg_extension

            UNION ALL

            -- Languages
            SELECT 
                '' AS schema,
                lanname AS name,
                'Language' AS type
            FROM pg_language

            UNION ALL

            -- Triggers
            SELECT 
                n.nspname AS schema,
                t.tgname || ' ON ' || c.relname AS name,
                'Trigger' AS type
            FROM pg_trigger t
            JOIN pg_class c ON t.tgrelid = c.oid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname NOT LIKE 'pg_%%' 
            AND n.nspname != 'information_schema'
            AND NOT t.tgisinternal
        ) sub
        WHERE name ILIKE %s
        ORDER BY type, schema, name
        """
        
        try:
            search_pattern = f"%{query_text}%"
            cursor.execute(sql, (search_pattern,))
            results = list(cursor.fetchall())
            return results
        except Exception as e:
            print(f"Database search query error: {e}")
            raise
        finally:
            conn.close()

    def open_database_statistics_dialog(self, conn_data):
        """Opens the database statistics dialog."""
        dialog = DatabaseStatisticsDialog(self.manager, conn_data, parent=self.manager)
        dialog.exec()

    def fetch_database_statistics(self, conn_data):
        """Fetches counts and size summary for the database."""
        conn = db.create_postgres_connection(conn_data)
        if not conn:
            return {}
            
        cursor = conn.cursor()
        
        stats = {}
        
        # DB Size
        cursor.execute("SELECT pg_size_pretty(pg_database_size(current_database()));")
        size_row = cursor.fetchone()
        stats['db_size'] = size_row[0] if size_row else "Unknown"
        
        # Counts
        cursor.execute("""
        SELECT 
            (SELECT count(*) FROM pg_namespace WHERE nspname NOT LIKE 'pg_%%' AND nspname != 'information_schema') as schema_count,
            (SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname NOT LIKE 'pg_%%' AND n.nspname != 'information_schema' AND c.relkind = 'r') as table_count,
            (SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname NOT LIKE 'pg_%%' AND n.nspname != 'information_schema' AND c.relkind = 'v') as view_count,
            (SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname NOT LIKE 'pg_%%' AND n.nspname != 'information_schema' AND c.relkind = 'i') as index_count,
            (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname NOT LIKE 'pg_%%' AND n.nspname != 'information_schema') as function_count,
            (SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname NOT LIKE 'pg_%%' AND n.nspname != 'information_schema' AND c.relkind = 'S') as sequence_count,
            (SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()) as active_sessions;
        """)
        row = cursor.fetchone()
        if row:
            stats.update({
                'schema_count': row[0],
                'table_count': row[1],
                'view_count': row[2],
                'index_count': row[3],
                'function_count': row[4],
                'sequence_count': row[5],
                'active_sessions': row[6]
            })
        else:
            stats.update({k: 0 for k in ['schema_count', 'table_count', 'view_count', 'index_count', 'function_count', 'sequence_count', 'active_sessions']})
        
        conn.close()
        return stats

    def navigate_to_object(self, schema, name, obj_type):
        """
        Navigates to the specified object in the Schema Tree.
        This handles expanding nodes to reveal the target.
        """
        tree = self.manager.schema_tree
        model = self.manager.schema_model
        
        if not tree or not model:
            return

        # 1. Find the "Schemas" root node
        schemas_root = None
        for i in range(model.rowCount()):
            item = model.item(i)
            if item and item.text() == "Schemas":
                schemas_root = item
                break
        
        if not schemas_root:
            return
        
        # Expand "Schemas"
        tree.expand(schemas_root.index())
        
        if obj_type == "Trigger":
            parts = name.split(" ON ")
            trigger_name = parts[0] if len(parts) > 0 else name
            table_name = parts[1] if len(parts) > 1 else None
            
            if not table_name:
                return
                
            # Navigate to Schema
            schema_item = None
            for i in range(schemas_root.rowCount()):
                item = schemas_root.child(i)
                if item and item.text() == schema:
                    schema_item = item
                    break
            if not schema_item:
                return
            tree.expand(schema_item.index())
            
            # Load schema if not loaded
            if schema_item.rowCount() == 1 and schema_item.child(0).text() == "Loading...":
                self.manager.table_details_loader.load_tables_on_expand(schema_item.index())
                
            # Navigate to "Tables" group
            tables_group = None
            for i in range(schema_item.rowCount()):
                item = schema_item.child(i)
                if item and item.text() == "Tables":
                    tables_group = item
                    break
            if not tables_group:
                return
            tree.expand(tables_group.index())
            
            if tables_group.rowCount() == 1 and tables_group.child(0).text() == "Loading...":
                self.manager.table_details_loader.load_tables_on_expand(tables_group.index())
                
            # Navigate to the Table item
            table_item = None
            for i in range(tables_group.rowCount()):
                item = tables_group.child(i)
                if item and item.text() == table_name:
                    table_item = item
                    break
            if not table_item:
                return
            tree.expand(table_item.index())
            
            # Expand table node if not loaded
            if table_item.rowCount() == 1 and table_item.child(0).text() == "Loading...":
                self.manager.table_details_loader.load_tables_on_expand(table_item.index())
                
            # Navigate to "Triggers" group folder
            triggers_group = None
            for i in range(table_item.rowCount()):
                item = table_item.child(i)
                # The text is "Triggers (count)", so we check if it starts with "Triggers"
                if item and item.text().startswith("Triggers"):
                    triggers_group = item
                    break
            if not triggers_group:
                return
            tree.expand(triggers_group.index())
            
            # Navigate to the Trigger item
            target_item = None
            for i in range(triggers_group.rowCount()):
                item = triggers_group.child(i)
                # The item text can be trigger_name or trigger_name + " (disabled)"
                if item and (item.text() == trigger_name or item.text().startswith(trigger_name + " ")):
                    target_item = item
                    break
                    
            if target_item:
                tree.setCurrentIndex(target_item.index())
                tree.scrollTo(target_item.index())
                self.manager.main_window.activateWindow()
            return

        # 2. Find the specific Schema
        schema_item = None
        for i in range(schemas_root.rowCount()):
            item = schemas_root.child(i)
            if item and item.text() == schema:
                schema_item = item
                break
        
        if not schema_item:
            return
        
        # Expand Schema
        tree.expand(schema_item.index())
        
        # 3. Handle object groups (if it's not a root-level object)
        # We need to map object type to the group name (Tables, Views, etc.)
        group_map = {
            "Table": "Tables",
            "View": "Views",
            "Materialized View": "Views",
            "Foreign Table": "Foreign Tables",
            "Function": "Functions",
            "Sequence": "Sequences",
            "Trigger Function": "Trigger Functions",
        }
        
        target_group = group_map.get(obj_type)
        if not target_group:
            return

        # Check if we need to load children (if they are still "Loading...")
        if schema_item.rowCount() == 1 and schema_item.child(0).text() == "Loading...":
            self.manager.table_details_loader.load_tables_on_expand(schema_item.index())

        # Find the group node
        group_node = None
        for i in range(schema_item.rowCount()):
            item = schema_item.child(i)
            if item and item.text() == target_group:
                group_node = item
                break
        
        if not group_node:
            return
            
        # Expand group
        tree.expand(group_node.index())
        
        # Check if group needs loading
        if group_node.rowCount() == 1 and group_node.child(0).text() == "Loading...":
            self.manager.table_details_loader.load_tables_on_expand(group_node.index())

        # 4. Find the object itself
        target_name = name
        
        target_item = None
        for i in range(group_node.rowCount()):
            item = group_node.child(i)
            if item and item.text() == target_name:
                target_item = item
                break
        
        if target_item:
            tree.setCurrentIndex(target_item.index())
            tree.scrollTo(target_item.index())
            self.manager.main_window.activateWindow()
    def open_backup_dialog(self, item_data):
        if not item_data:
            return
            
        db_type = item_data.get("db_type")
        if db_type not in ("postgres", "sqlite"):
            QMessageBox.information(self.manager.main_window, "Not Supported", f"Backup is currently only supported for PostgreSQL and SQLite. (Database type: {db_type})")
            return
            
        dialog = BackupDialog(self.manager.main_window, item_data)
        if dialog.exec():
            options = dialog.get_options()
            conn_data = item_data.get("conn_data") or item_data

            if db_type == "postgres":
                # Build command
                binary = self.backup_engine.get_pg_binary("pg_dump")
                
                # Handle granularity (database, schema, table)
                granularity = options.get("object_type", "database")
                object_name = options.get("display_name") or item_data.get("table_name") or item_data.get("schema_name")
                schema_name = item_data.get("schema_name")
                
                args = self.backup_engine.build_pg_dump_args(
                    conn_data, 
                    options["filename"],
                    format=options.get("format", "custom"),
                    granularity=granularity,
                    object_name=object_name,
                    schema_name=schema_name,
                    options=options
                )
                
                selected_objs = options.get("selected_objects", [])
                if selected_objs:
                    if len(selected_objs) == 1:
                        obj_name = selected_objs[0].get("name", "Unknown")
                    else:
                        obj_name = "Multiple Objects"
                else:
                    obj_name = object_name if granularity != "database" else "Full Database"
                
                # Start Worker
                metadata = {
                    "pid": "BACKUP",
                    "process_name": options.get("process_name", ""),
                    "type": f"Backup {granularity.capitalize()}",
                    "status": "Running",
                    "server": conn_data.get("database", "Unknown"),
                    "object": obj_name,
                    "details": f"Backing up to {os.path.basename(options['filename'])}",
                    "_conn_id": conn_data.get("id")
                }
                
                # Environment for password handling
                env = self.backup_engine.get_pg_environment(conn_data)
                
                worker = ProcessWorker(binary, args, metadata=metadata, env=env)
                
                # Connect signals
                worker.signals.started.connect(self.manager.main_window.handle_process_started)
                worker.signals.output.connect(self.manager.main_window.handle_process_output)
                worker.signals.finished.connect(self.manager.main_window.handle_process_finished)
                worker.signals.error.connect(self.manager.main_window.handle_process_error)
                
                # Add to main window so it doesn't get GC'd
                if not hasattr(self.manager.main_window, "_active_processes"):
                    self.manager.main_window._active_processes = {}
                self.manager.main_window._active_processes[worker.process_id] = worker
                
                worker.run()
            
            elif db_type == "sqlite":
                db_path = conn_data.get("db_path")
                if not db_path:
                    QMessageBox.critical(self.manager.main_window, "Error", "SQLite database path not found.")
                    return
                
                process_id = f"BACKUP_SQLITE_{int(time.time())}"
                metadata = {
                    "pid": process_id,
                    "process_name": options.get("process_name", ""),
                    "type": "Backup SQLite",
                    "status": "Running",
                    "server": os.path.basename(db_path),
                    "object": "Full Database",
                    "details": f"Backing up to {os.path.basename(options['filename'])}",
                    "_conn_id": conn_data.get("id")
                }
                
                signals = ProcessSignals()
                signals.started.connect(self.manager.main_window.handle_process_started)
                signals.finished.connect(self.manager.main_window.handle_process_finished)
                signals.error.connect(self.manager.main_window.handle_process_error)
                
                worker = RunnableSqliteBackup(process_id, db_path, options["filename"], signals)
                
                # Fake a "started" signal for the UI
                emit_process_started(signals, process_id, metadata)
                
                self.manager.main_window.thread_pool.start(worker)

    def open_restore_dialog(self, item_data):
        if not item_data:
            return
            
        db_type = item_data.get("db_type")
        if db_type not in ("postgres", "sqlite"):
            QMessageBox.information(self.manager.main_window, "Not Supported", f"Restore is currently only supported for PostgreSQL and SQLite. (Database type: {db_type})")
            return
            
        dialog = RestoreDialog(self.manager.main_window, item_data)
        if dialog.exec():
            options = dialog.get_options()
            conn_data = options.get("target_conn_data") or item_data.get("conn_data") or item_data
            
            if not conn_data:
                 QMessageBox.critical(self.manager.main_window, "Error", "No target connection found for restore.")
                 return

            if db_type == "postgres":
                # Build command
                binary = self.restore_engine.get_pg_binary("pg_restore")
                
                granularity = options.get("object_type", "database")
                object_name = options.get("display_name") or item_data.get("table_name") or item_data.get("schema_name")
                
                args = self.restore_engine.build_pg_restore_args(
                    conn_data, 
                    options["filename"],
                    format=options.get("format", "custom"),
                    granularity=granularity,
                    object_name=object_name,
                    options=options
                )
                
                selected_objs = options.get("selected_objects", [])
                if selected_objs:
                    if len(selected_objs) == 1:
                        obj_name = selected_objs[0].get("name", "Unknown")
                    else:
                        obj_name = "Multiple Objects"
                else:
                    obj_name = object_name if granularity != "database" else "Full Database"
                
                # Start Worker
                process_name = options.get("process_name")
                metadata = {
                    "pid": process_name if process_name else "RESTORE",
                    "type": f"Restore {granularity.capitalize()}",
                    "status": "Running",
                    "server": conn_data.get("database", "Unknown"),
                    "object": obj_name,
                    "details": f"Restoring from {os.path.basename(options['filename'])}",
                    "_conn_id": conn_data.get("id")
                }
                
                # Environment for password handling
                env = self.restore_engine.get_pg_environment(conn_data)
                
                worker = ProcessWorker(binary, args, metadata=metadata, env=env, success_exit_codes=(0, 1))
                
                # Connect signals
                worker.signals.started.connect(self.manager.main_window.handle_process_started)
                worker.signals.output.connect(self.manager.main_window.handle_process_output)
                worker.signals.finished.connect(self.manager.main_window.handle_process_finished)
                worker.signals.error.connect(self.manager.main_window.handle_process_error)
                
                # Add to main window so it doesn't get GC'd
                if not hasattr(self.manager.main_window, "_active_processes"):
                    self.manager.main_window._active_processes = {}
                self.manager.main_window._active_processes[worker.process_id] = worker
                
                worker.run()

            elif db_type == "sqlite":
                db_path = conn_data.get("db_path")
                if not db_path:
                    QMessageBox.critical(self.manager.main_window, "Error", "SQLite database path not found.")
                    return
                
                process_name = options.get("process_name")
                process_id = process_name if process_name else f"RESTORE_SQLITE_{int(time.time())}"
                metadata = {
                    "pid": process_id,
                    "type": "Restore SQLite",
                    "status": "Running",
                    "server": os.path.basename(db_path),
                    "object": "Full Database",
                    "details": f"Restoring from {os.path.basename(options['filename'])}",
                }
                
                signals = ProcessSignals()
                signals.started.connect(self.manager.main_window.handle_process_started)
                signals.finished.connect(self.manager.main_window.handle_process_finished)
                signals.error.connect(self.manager.main_window.handle_process_error)
                
                worker = RunnableSqliteRestore(process_id, options["filename"], db_path, signals)
                
                # Fake a "started" signal for the UI
                emit_process_started(signals, process_id, metadata)
                
                self.manager.main_window.thread_pool.start(worker)

    def enable_rls(self, item_data, enable=True):
        if not item_data:
            return
        conn_data = item_data.get('conn_data')
        schema_name = item_data.get('schema_name')
        table_name = item_data.get('table_name')
        if not all([conn_data, schema_name, table_name]):
            return
        
        action_sql = "ENABLE" if enable else "DISABLE"
        action_word = "enabled" if enable else "disabled"
        try:
            sql = f'ALTER TABLE "{schema_name}"."{table_name}" {action_sql} ROW LEVEL SECURITY;'
            conn = db.create_postgres_connection(conn_data)
            cursor = conn.cursor()
            cursor.execute(sql)
            conn.commit()
            conn.close()
            
            self._notify_deletion_success(table_name, "RLS", sql, conn_data)
            self.manager.status.showMessage(f"RLS {action_word} on table '{table_name}'.", 4000)
        except Exception as e:
            QMessageBox.critical(self.manager, "Error", f"Failed to {action_word[:-1]} RLS:\n{e}")

    def force_rls(self, item_data, force=True):
        if not item_data:
            return
        conn_data = item_data.get('conn_data')
        schema_name = item_data.get('schema_name')
        table_name = item_data.get('table_name')
        if not all([conn_data, schema_name, table_name]):
            return
        
        action_sql = "FORCE" if force else "NO FORCE"
        action_word = "forced" if force else "unforced"
        try:
            sql = f'ALTER TABLE "{schema_name}"."{table_name}" {action_sql} ROW LEVEL SECURITY;'
            conn = db.create_postgres_connection(conn_data)
            cursor = conn.cursor()
            cursor.execute(sql)
            conn.commit()
            conn.close()
            
            self._notify_deletion_success(table_name, "RLS Force", sql, conn_data)
            self.manager.status.showMessage(f"RLS {action_word} on table '{table_name}'.", 4000)
        except Exception as e:
            QMessageBox.critical(self.manager, "Error", f"Failed to modify RLS force setting:\n{e}")

    def drop_policy(self, item_data, policy_name, cascade=False):
        if not item_data:
            return
        conn_data = item_data.get('conn_data')
        schema_name = item_data.get('schema_name')
        table_name = item_data.get('table_name')
        if not all([conn_data, schema_name, table_name]):
            return

        confirm_msg = f"Are you sure you want to drop policy '{policy_name}' on table '{table_name}'?"
        reply = QMessageBox.question(
            self.manager,
            'Confirm Drop Policy',
            confirm_msg,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.No:
            return

        try:
            cascade_sql = " CASCADE" if cascade else ""
            sql = f'DROP POLICY "{policy_name}" ON "{schema_name}"."{table_name}"{cascade_sql};'
            conn = db.create_postgres_connection(conn_data)
            cursor = conn.cursor()
            cursor.execute(sql)
            conn.commit()
            conn.close()
            
            self._notify_deletion_success(policy_name, "Policy", sql, conn_data)
        except Exception as e:
            QMessageBox.critical(self.manager, "Error", f"Failed to drop policy:\n{e}")

    def open_create_policy_dialog(self, item_data):
        if not item_data:
            return
        conn_data = item_data.get('conn_data')
        schema_name = item_data.get('schema_name')
        table_name = item_data.get('table_name')
        if not all([conn_data, schema_name, table_name]):
            return
        
        roles = []
        try:
            conn = db.create_postgres_connection(conn_data)
            cursor = conn.cursor()
            cursor.execute("SELECT rolname FROM pg_roles ORDER BY rolname;")
            roles = [row[0] for row in cursor.fetchall()]
            conn.close()
        except Exception as e:
            self.manager.status.showMessage(f"Could not fetch roles: {e}", 4000)
            
        
        dialog = CreatePolicyDialog(
            parent=self.manager, 
            schema_name=schema_name, 
            table_name=table_name, 
            roles=roles
        )
        if dialog.exec():
            data = dialog.get_data()
            self._create_policy(conn_data, schema_name, table_name, data)

    def _create_policy(self, conn_data, schema_name, table_name, data):
        name = data.get("name")
        command = data.get("command", "ALL")
        role = data.get("role", "public")
        using_expr = data.get("using", "")
        with_check = data.get("with_check", "")
        
        sql = f'CREATE POLICY "{name}" ON "{schema_name}"."{table_name}"\n'
        
        if command != "ALL":
            sql += f'FOR {command}\n'
            
        if role and role != "public":
            sql += f'TO {role}\n'
            
        if using_expr:
            sql += f'USING ({using_expr})\n'
            
        if with_check:
            sql += f'WITH CHECK ({with_check})\n'
            
        sql += ";"
        
        try:
            conn = db.create_postgres_connection(conn_data)
            cursor = conn.cursor()
            cursor.execute(sql)
            conn.commit()
            conn.close()
            
            self._notify_creation_success(name, "Policy", sql, conn_data)
        except Exception as e:
            QMessageBox.critical(self.manager, "Error", f"Failed to create policy:\n{e}")

    def open_uds_virtual_view_dialog(self, item_data=None):
        """Opens the UDS Virtual View & Data Masking Creator dialog.

        Shows a loading spinner while fetching foreign-table metadata in the
        background so the UI never freezes.
        """
        host_conn_data = None
        if isinstance(item_data, dict):
            if 'conn_data' in item_data and isinstance(item_data['conn_data'], dict):
                host_conn_data = item_data['conn_data']
            elif 'host' in item_data or 'database' in item_data or 'id' in item_data:
                host_conn_data = item_data
        if not host_conn_data:
            host_conn_data = getattr(self.manager, "active_postgres_conn", None) or {}

        initial_table = None
        if item_data:
            initial_table = (
                item_data.get('table_name')
                or item_data.get('name')
                or item_data.get('source_name')
            )

        # ── Show spinner overlay on the main window ─────────────────────
        parent_widget = self.manager.main_window
        overlay = LoadingOverlay(parent_widget, label="Loading UDS schema…")
        overlay.show_overlay()

        # ── Background fetch ────────────────────────────────────────────
        _host_conn_data = dict(host_conn_data)  # capture for thread
        _cached_schema = getattr(self.manager, "last_uds_schema_data", None)

        def _fetch_foreign_tables():
            try:
                return db.get_uds_tables(_host_conn_data, cached_schema_data=_cached_schema)
            except Exception as e:
                print(f"Notice: Could not load foreign tables for UDS dialog: {e}")
                return []

        worker = WorkerThread(_fetch_foreign_tables)

        def _on_loaded(foreign_tables, error):
            overlay.hide_overlay()
            overlay.deleteLater()

            dlg = UDSVirtualViewMaskingDialog(
                parent=parent_widget,
                host_conn_data=_host_conn_data,
                initial_table=initial_table,
                preloaded_foreign_tables=foreign_tables or [],
            )
            if dlg.exec():
                if hasattr(self.manager, "refresh_object_explorer"):
                    if self.manager.proxy_model and self.manager.tree:
                        curr_idx = self.manager.tree.currentIndex()
                        if curr_idx and curr_idx.isValid():
                            self.manager.refresh_object_explorer(curr_idx, collapse=False)

        worker.finished_signal.connect(_on_loaded)
        # Keep a reference so the thread isn't garbage-collected
        self._uds_load_worker = worker
        worker.start()
