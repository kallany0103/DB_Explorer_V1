import logging

from ui.icons import get_icon

from PySide6.QtWidgets import (
    QWidget, QTextEdit,
    QFrame, QComboBox, QLabel,
    QMenu, QSplitter, QStackedWidget,
    QMessageBox,
)

from PySide6.QtCore import (
    QRect
)
from PySide6.QtGui import (
    QAction,
)

from ui.feature_flags import import_feature_symbol
from db.transaction_session import TransactionSession
from widgets.worksheet.code_editor import CodeEditor
from widgets.worksheet.query.query_preparation import (
    extract_query_under_cursor,
    get_query_editor,
    get_tab_connection_data,
)
from workers import RunnableTransactionQuery, QuerySignals
from workers.task_runner import run_task
from widgets.worksheet.editor_actions import (
    format_sql_text as format_sql_text_action,
    clear_query_text as clear_query_text_action,
    undo_text as undo_text_action,
    redo_text as redo_text_action,
    cut_text as cut_text_action,
    copy_text as copy_text_action,
    paste_text as paste_text_action,
    delete_text as delete_text_action,
    go_to_line as go_to_line_action,
)
from widgets.worksheet.context_menu import show_editor_context_menu as show_editor_context_menu_action
from ui.menu_style import apply_menu_style
from widgets.worksheet.query_executor import (
    start_query_worker,
    on_query_finished_signal,
    on_query_error_signal,
    explain_plan_query as explain_plan_query_action,
    explain_query as explain_query_action,
    describe_query as describe_query_action,
    describe_object as describe_object_action,
    quick_describe as quick_describe_action,
    execute_query as execute_query_action,
    update_timer_label as update_timer_label_action,
    show_error_popup as show_error_popup_action,
    handle_query_error as handle_query_error_action,
    handle_query_timeout as handle_query_timeout_action,
    cancel_current_query as cancel_current_query_action,
)
from widgets.worksheet.connections import (
    refresh_all_comboboxes as refresh_all_comboboxes_action,
    load_joined_connections as load_joined_connections_action,
    get_connection_icon,
)
from widgets.worksheet.tab_builder import add_tab as add_tab_action
from widgets.worksheet.history import (
    save_query_to_history as save_query_to_history_action,
    load_connection_history as load_connection_history_action,
    display_history_details as display_history_details_action,
    get_selected_history_item,
    copy_history_query as copy_history_query_action,
    copy_history_to_editor as copy_history_to_editor_action,
    remove_selected_history as remove_selected_history_action,
    remove_all_history_for_connection as remove_all_history_for_connection_action,
)
from dialogs.rename_dialog import RenameTabDialog
from widgets.worksheet.utils import renumber_tabs as renumber_tabs_action, handle_event_filter, show_info as show_info_action
from widgets.app_shell.file_ops import open_find_dialog as open_find_dialog_action
from widgets.worksheet.toolbar_actions import build_worksheet_toolbar_actions

_detect_db_code = import_feature_symbol("object_describe", "db.object_describe", "_detect_db_code")

logger = logging.getLogger(__name__)

class WorksheetManager(QWidget):
    def __init__(self, main_window):
        super().__init__()
        self.main_window = main_window
        self.tab_widget = main_window.tab_widget
        self.status = main_window.status
        self.thread_pool = main_window.thread_pool
        self.status_message_label = main_window.status_message_label
        self.cancel_action = main_window.cancel_action
        self.open_file_action = main_window.open_file_action
        self.save_as_action = main_window.save_as_action
        self.execute_action = main_window.execute_action
        self.execute_new_tab_action = main_window.execute_new_tab_action
        
        # Initialize helpers
        self.results_manager = main_window.results_manager
        self.tab_widget.currentChanged.connect(self._refresh_active_editor_layout)
        
        # State
        self.tab_timers = {}
        self.running_queries = {}
        self.QUERY_TIMEOUT = 300000
        self.worksheet_icon_key = "msc.file-code"
        self.worksheet_icon_fallback_key = "msc.code"
        # Maps tab widget → TransactionSession (only present when a transaction is open)
        self.tab_transactions: dict[QWidget, TransactionSession] = {}
        # Maps tab widget → bool (True = auto-commit ON, default)
        self.tab_autocommit: dict[QWidget, bool] = {}
        # Maps tab widget → bool (True = DBMS_OUTPUT ON, default)
        self.tab_dbms_output: dict[QWidget, bool] = {}

        build_worksheet_toolbar_actions(self)
        self._update_describe_action_states()

        # Update Commit/Rollback enabled state whenever the active tab changes
        self.tab_widget.currentChanged.connect(
            lambda _: self._update_transaction_button_states()
        )
        

    def _get_worksheet_tab_icon(self):
        return get_icon("msc.file-code")

    def _next_worksheet_tab_number(self):
        worksheet_count = sum(
            1 for i in range(self.tab_widget.count())
            if getattr(self.tab_widget.widget(i), 'is_worksheet', False)
        )
        return worksheet_count + 1

    def _start_query_worker(self, current_tab, conn_data, query, output_mode="current", output_tab_index=None):
        return start_query_worker(self, current_tab, conn_data, query, output_mode, output_tab_index)

    def _on_query_finished_signal(self, conn_data, query, results, columns, column_specs, row_count, elapsed_time, is_select_query):
        on_query_finished_signal(self, conn_data, query, results, columns, column_specs, row_count, elapsed_time, is_select_query)

    def _on_query_error_signal(self, conn_data, query, row_count, elapsed_time, error_message):
        on_query_error_signal(self, conn_data, query, row_count, elapsed_time, error_message)

    def _get_current_editor(self):
        current_tab = self.tab_widget.currentWidget()
        if not current_tab:
            return None
        return current_tab.findChild(CodeEditor, "query_editor")


    def _refresh_editor_layout_for_tab(self, tab):
        if not tab:
            return
        editor = tab.findChild(CodeEditor, "query_editor")
        if not editor:
            return
        editor.updateLineNumberAreaWidth(0)
        cr = editor.contentsRect()
        editor.lineNumberArea.setGeometry(QRect(cr.left(), cr.top(), editor.lineNumberAreaWidth(), cr.height()))
        editor.lineNumberArea.update()
        editor.viewport().update()


    def _refresh_active_editor_layout(self, _index):
        self._refresh_editor_layout_for_tab(self.tab_widget.currentWidget())


    def create_vertical_separator(self):
        line = QFrame()
        line.setFrameShape(QFrame.Shape.VLine)
        line.setFrameShadow(QFrame.Shadow.Sunken)
        line.setStyleSheet("color: #D3D3D3;")
        return line

    def format_sql_text(self):
        format_sql_text_action(self)


    def clear_query_text(self):
        clear_query_text_action(self)


    def undo_text(self):
        undo_text_action(self)

    def redo_text(self):
        redo_text_action(self)

    def cut_text(self):
        cut_text_action(self)

    def copy_text(self):
        copy_text_action(self)

    def paste_text(self):
        paste_text_action(self)

    def delete_text(self):
        delete_text_action(self)

    def go_to_line(self):
        go_to_line_action(self)



    def close_tab(self, index, prompt=True):
        mw = getattr(self, "main_window", None)
        if mw and hasattr(mw, "tab_widget") and mw.tab_widget is self.tab_widget:
            return mw.close_tab(index, prompt=prompt)

        # Standalone or unit-test fallback
        if index < 0:
            index = self.tab_widget.currentIndex()
        if index >= 0 and self.tab_widget.count() > 0:
            widget = self.tab_widget.widget(index)
            if getattr(widget, 'is_worksheet', False):
                worksheet_count = sum(
                    1 for i in range(self.tab_widget.count())
                    if getattr(self.tab_widget.widget(i), 'is_worksheet', False)
                )
                if worksheet_count <= 1:
                    return False

            if widget:
                results_mgr = getattr(widget, "_results_manager", None) or getattr(self, "results_manager", None)
                if results_mgr and hasattr(results_mgr, "check_unsaved_changes_before_action"):
                    if not results_mgr.check_unsaved_changes_before_action(widget, "closing this worksheet"):
                        return False

                if getattr(self, "results_manager", None):
                    self.results_manager.cleanup_tab_resources(widget)
                self.tab_widget.removeTab(index)
                widget.deleteLater()

            if self.tab_widget.count() == 0:
                self.add_tab()

            self.renumber_tabs()
            if hasattr(self, "_update_transaction_button_states"):
                self._update_transaction_button_states()
            return True
        return False


    def add_tab(self):
        return add_tab_action(self)

    def open_find_dialog(self, replace=False):
        open_find_dialog_action(self, replace)


    def show_editor_context_menu(self, pos, editor):
        show_editor_context_menu_action(self, pos, editor)




    def explain_plan_query(self):
        explain_plan_query_action(self)
# {siam}


    def explain_query(self):
        explain_query_action(self)

    def explain_code_using_ai(self):
        current_tab = self.tab_widget.currentWidget()
        if not current_tab:
            return

        query_editor = get_query_editor(current_tab)
        if not query_editor:
            return

        query = extract_query_under_cursor(query_editor)
        if not query:
            # Fall back to full text if nothing under cursor
            query = query_editor.toPlainText().strip()

        if not query:
            self.show_info("Please select or enter a SQL query to explain.")
            return

        conn_data = get_tab_connection_data(current_tab)
        db_type = (conn_data.get("db_type") or conn_data.get("code") or "GENERIC").upper() if conn_data else "GENERIC"

        ai_panel = getattr(current_tab, "ai_chat_panel", None)
        if not ai_panel:
            ai_panel = current_tab.findChild(QWidget, "ai_chat_panel")

        if ai_panel:
            ai_panel.show()
            # Ensure splitter gives space to AI chat panel
            editor_splitter = current_tab.findChild(QSplitter, "editor_horizontal_splitter")
            if editor_splitter:
                total_w = editor_splitter.width() or 800
                editor_splitter.setSizes([int(total_w * 0.6), int(total_w * 0.4)])
            ai_panel.explain_sql(query, db_type=db_type)

    def describe_query(self):
        describe_query_action(self)

    def optimize_query(self):
        current_tab = self.tab_widget.currentWidget()
        if not current_tab:
            return

        query_editor = get_query_editor(current_tab)
        if not query_editor:
            return

        cursor = query_editor.textCursor()
        if cursor.hasSelection():
            query = cursor.selectedText().replace("\u2029", "\n").strip()
        else:
            query = extract_query_under_cursor(query_editor)
            if not query:
                query = query_editor.toPlainText().strip()

        if not query:
            self.show_info("Please select or enter a SQL query to optimize.")
            return

        conn_data = get_tab_connection_data(current_tab)
        db_type = (conn_data.get("db_type") or conn_data.get("code") or "postgres").lower() if conn_data else "postgres"

        def apply_callback(optimized_sql: str):
            if cursor.hasSelection():
                cursor.insertText(optimized_sql)
            else:
                query_editor.selectAll()
                query_editor.insertPlainText(optimized_sql)

        from widgets.worksheet.optimize_dialog import OptimizeSqlDialog

        dialog = OptimizeSqlDialog(
            parent=self.main_window,
            sql=query,
            dialect=db_type,
            conn_data=conn_data,
            on_apply=apply_callback,
        )
        dialog.exec()

    def optimize_workload_script(self):
        """Analyzes all statements in the current worksheet and opens the Batch Optimizer dialog."""
        current_tab = self.tab_widget.currentWidget()
        if not current_tab:
            return

        query_editor = current_tab.findChild(QTextEdit, "query_editor")
        if not query_editor:
            return

        script_text = query_editor.toPlainText().strip()
        if not script_text:
            self.show_info("Please enter a SQL script to optimize.")
            return

        conn_data = get_tab_connection_data(current_tab)
        db_type = (conn_data.get("db_type") or conn_data.get("code") or "postgres").lower() if conn_data else "postgres"

        def apply_batch_callback(optimized_script: str):
            query_editor.selectAll()
            query_editor.insertPlainText(optimized_script)

        from widgets.worksheet.batch_optimize_dialog import BatchOptimizerDialog

        dialog = BatchOptimizerDialog(
            parent=self.main_window,
            script_text=script_text,
            dialect=db_type,
            conn_data=conn_data,
            on_apply_script=apply_batch_callback,
        )
        dialog.exec()

    def describe_object(self, target: str = None, conn_data: dict = None):
        describe_object_action(self, target=target, conn_data=conn_data)

    def quick_describe(self, target: str = None, conn_data: dict = None):
        quick_describe_action(self, target=target, conn_data=conn_data)

    def execute_query(self, conn_data=None, query=None, output_mode="current", preserve_pagination=False):
        """Execute a query. In auto-commit mode runs normally; otherwise uses an implicit transaction."""
        current_tab = self.tab_widget.currentWidget()
        if not current_tab:
            return

        is_autocommit = self.tab_autocommit.get(current_tab, True)
        if is_autocommit:
            execute_query_action(self, conn_data, query, output_mode, preserve_pagination)
            return

        # Manual transaction mode: start a session off the GUI thread if one isn't already open
        session = self.tab_transactions.get(current_tab)
        if session is None or not session.is_open:
            conn_data_resolved = conn_data or self._get_current_tab_conn_data(current_tab)
            if not conn_data_resolved:
                self.show_info("Please select a connection.")
                return
            if self.running_queries.get(current_tab):
                return
            new_session = TransactionSession(conn_data_resolved)
            self.status_message_label.setText("Opening transaction...")

            def _on_txn_opened(_res, tab=current_tab, sess=new_session, cdata=conn_data, q=query):
                try:
                    if tab.parent() is None and self.tab_widget.indexOf(tab) == -1:
                        sess.close()
                        return
                except RuntimeError:
                    sess.close()
                    return
                self.tab_transactions[tab] = sess
                self._update_transaction_button_states()
                self._execute_in_transaction(tab, cdata, q)

            def _on_txn_error(err_msg):
                self.status_message_label.setText("Ready")
                self.show_info(f"Could not start transaction:\n{err_msg}")

            run_task(
                new_session.open,
                on_success=_on_txn_opened,
                on_error=_on_txn_error,
                thread_pool=self.thread_pool,
                parent=self,
            )
            return
        self._execute_in_transaction(current_tab, conn_data, query)

    # Transaction management

    def _get_current_tab_conn_data(self, tab: QWidget) -> dict | None:
        """Return the connection data dict for the combo box on *tab*."""
        combo = tab.findChild(QComboBox, "db_combo_box") if tab else None
        return combo.currentData() if combo else None

    def _execute_in_transaction(self, tab: QWidget, conn_data=None, query=None) -> None:
        """Run *query* inside the tab's open TransactionSession."""

        resolved_conn_data = conn_data or get_tab_connection_data(tab)
        if not resolved_conn_data:
            self.show_info("No connection selected.")
            return

        if isinstance(resolved_conn_data, dict):
            resolved_conn_data = dict(resolved_conn_data)
            is_dbms_enabled = getattr(tab, "_dbms_enabled", None)
            if is_dbms_enabled is None:
                is_dbms_enabled = self.tab_dbms_output.get(tab, True)
            resolved_conn_data["enable_dbms_output"] = is_dbms_enabled
            resolved_conn_data["dbms_buffer_size"] = getattr(tab, "_dbms_buffer_size", None)

        if query is None:
            editor = get_query_editor(tab)
            query = extract_query_under_cursor(editor) if editor else ""

        if not query or not query.strip():
            self.show_info("Please enter a valid query.")
            return

        session = self.tab_transactions.get(tab)
        if session is None or not session.is_open:
            self.show_info("No open transaction found on this tab.")
            return

        signals = QuerySignals()
        signals._target_tab = tab
        signals._output_mode = "current"
        signals._output_tab_index = None

        runnable = RunnableTransactionQuery(
            session, resolved_conn_data, query, signals
        )
        signals.finished.connect(self._on_query_finished_signal)
        signals.error.connect(self._on_query_error_signal)
        if hasattr(signals, "dbms_chunk"):
            from widgets.results_view.dbms_output import append_dbms_output
            signals.dbms_chunk.connect(lambda chunk: append_dbms_output(tab, chunk))

        self.running_queries[tab] = runnable
        self.thread_pool.start(runnable)

    def toggle_autocommit(self, checked: bool) -> None:
        """Switch auto-commit on or off for the current tab.

        When turning auto-commit ON, any open transaction is committed first
        (same behaviour as DBeaver and DataGrip).
        """
        tab = self.tab_widget.currentWidget()
        if not tab:
            return

        self.tab_autocommit[tab] = checked
        if checked and tab in self.tab_transactions:
            # Auto-commit re-enabled — flush the pending transaction
            self.commit_transaction()
        self._update_transaction_button_states()

    def toggle_dbms_output(self, checked: bool) -> None:
        """Switch DBMS_OUTPUT on or off for the current tab."""
        tab = self.tab_widget.currentWidget()
        if not tab:
            return

        self.tab_dbms_output[tab] = checked
        if hasattr(tab, "set_dbms_output_enabled"):
            tab.set_dbms_output_enabled(checked)
        self._update_transaction_button_states()

    def commit_transaction(self) -> None:
        """Commit the open transaction on the current tab without blocking the GUI thread."""
        tab = self.tab_widget.currentWidget()
        session = self.tab_transactions.pop(tab, None) if tab else None
        if session is None:
            self.show_info("No open transaction to commit.")
            return
        self._update_transaction_button_states()
        self.status_message_label.setText("Committing transaction...")

        def _on_done(_res):
            logger.debug("WorksheetManager: transaction committed on tab %s", tab)
            self.status_message_label.setText("Ready")

        def _on_err(err_msg):
            self.status_message_label.setText("Ready")
            self.show_info(f"Commit failed:\n{err_msg}")

        run_task(
            session.commit,
            on_success=_on_done,
            on_error=_on_err,
            thread_pool=self.thread_pool,
            parent=self,
        )

    def rollback_transaction(self) -> None:
        """Roll back the open transaction on the current tab without blocking the GUI thread."""
        tab = self.tab_widget.currentWidget()
        session = self.tab_transactions.pop(tab, None) if tab else None
        if session is None:
            self.show_info("No open transaction to roll back.")
            return
        self._update_transaction_button_states()
        self.status_message_label.setText("Rolling back transaction...")

        def _on_done(_res):
            logger.debug("WorksheetManager: transaction rolled back on tab %s", tab)
            self.status_message_label.setText("Ready")

        def _on_err(err_msg):
            self.status_message_label.setText("Ready")
            self.show_info(f"Rollback failed:\n{err_msg}")

        run_task(
            session.rollback,
            on_success=_on_done,
            on_error=_on_err,
            thread_pool=self.thread_pool,
            parent=self,
        )

    def _update_transaction_button_states(self) -> None:
        """Update toolbar button states to reflect the current tab's transaction state."""
        tab = self.tab_widget.currentWidget()
        session = self.tab_transactions.get(tab) if tab else None
        has_open_txn = session is not None and session.is_open and getattr(session, "has_pending_changes", False)

        if hasattr(self, "ws_commit_action"):
            self.ws_commit_action.setEnabled(has_open_txn)
        if hasattr(self, "ws_rollback_action"):
            self.ws_rollback_action.setEnabled(has_open_txn)
        if hasattr(self, "ws_autocommit_action"):
            self.ws_autocommit_action.blockSignals(True)
            is_auto = self.tab_autocommit.get(tab, True)
            self.ws_autocommit_action.setChecked(is_auto)
            if is_auto:
                self.ws_autocommit_action.setIcon(get_icon("msc.unlock", color="#555555"))
            else:
                self.ws_autocommit_action.setIcon(get_icon("msc.lock", color="#dc3545"))
            self.ws_autocommit_action.blockSignals(False)

        if tab and hasattr(tab, "set_dbms_output_enabled"):
            is_dbms = self.tab_dbms_output.get(tab, True)
            if getattr(tab, "_dbms_enabled", None) != is_dbms:
                tab.set_dbms_output_enabled(is_dbms)

        conn_data = get_tab_connection_data(tab) if tab else None
        conn_code = (
            (conn_data.get("code") or conn_data.get("db_type") or conn_data.get("type") or "")
            if isinstance(conn_data, dict)
            else ""
        ).upper()
        is_oracle = "ORACLE" in conn_code

        if tab:
            results_header = tab.findChild(QWidget, "resultsHeader")
            if results_header and hasattr(results_header, "get_button"):
                dbms_btn = results_header.get_button(7)
                if dbms_btn:
                    dbms_btn.setVisible(is_oracle)
                    results_stack = tab.findChild(QStackedWidget, "results_stacked_widget")
                    if not is_oracle and results_stack and results_stack.currentIndex() == 7:
                        results_stack.setCurrentIndex(0)
                        if hasattr(results_header, "button_group") and results_header.button_group:
                            out_btn = results_header.button_group.button(0)
                            if out_btn:
                                out_btn.setChecked(True)

        self._update_describe_action_states()

    def _update_describe_action_states(self) -> None:
        """Enable or disable Describe, Explain, and Optimize actions based on active connection engine support."""
        tab = self.tab_widget.currentWidget()
        conn_data = get_tab_connection_data(tab) if tab else None

        is_describe_supported = False
        is_explain_supported = False
        is_optimize_supported = False
        code = ""
        if isinstance(conn_data, dict) and conn_data:
            code = _detect_db_code(conn_data)
            is_describe_supported = bool(code in ("ORACLE", "ORACLE_DB", "ORACLE_FA", "POSTGRES", "POSTGRESQL", "SQLITE") or (
                "ORACLE" in code or "POSTGRES" in code or "SQLITE" in code
            ))
            # Explain and live Optimization are only supported on PostgreSQL and Oracle
            is_explain_supported = bool(code in ("ORACLE", "ORACLE_DB", "ORACLE_FA", "POSTGRES", "POSTGRESQL") or (
                "ORACLE" in code or "POSTGRES" in code
            ))
            is_optimize_supported = is_explain_supported

        # 1. Update worksheet toolbar actions
        if hasattr(self, "ws_describe_object_action"):
            self.ws_describe_object_action.setEnabled(is_describe_supported)
        if hasattr(self, "ws_quick_describe_action"):
            self.ws_quick_describe_action.setEnabled(is_describe_supported)
        if hasattr(self, "ws_describe_action"):
            self.ws_describe_action.setEnabled(is_describe_supported)
        if hasattr(self, "ws_optimize_action"):
            self.ws_optimize_action.setEnabled(is_optimize_supported)
        if hasattr(self, "ws_optimize_batch_action"):
            self.ws_optimize_batch_action.setEnabled(is_optimize_supported)

        # 2. Update active tab toolbar widgets if present
        toolbar = getattr(tab, "toolbar_widget", None) if tab else getattr(self, "toolbar", None)
        if toolbar:
            if hasattr(toolbar, "describe_obj_btn"):
                toolbar.describe_obj_btn.setEnabled(is_describe_supported)
            if hasattr(toolbar, "explain_combo"):
                toolbar.explain_combo.setEnabled(is_explain_supported)
                if is_explain_supported:
                    toolbar.explain_combo.setToolTip("Explain Query")
                else:
                    toolbar.explain_combo.setToolTip(f"Explain Query (Supported for PostgreSQL and Oracle; current: {code or 'None'})")
            if hasattr(toolbar, "optimize_btn"):
                toolbar.optimize_btn.setEnabled(is_optimize_supported)
                if is_optimize_supported:
                    toolbar.optimize_btn.setToolTip("Optimize SQL (Ctrl+Alt+O)")
                else:
                    toolbar.optimize_btn.setToolTip(f"Optimize SQL (Supported for PostgreSQL and Oracle; current: {code or 'None'})")

        # 3. Update main window menu actions
        mw = getattr(self, "main_window", None)
        if mw:
            if hasattr(mw, "describe_object_action"):
                mw.describe_object_action.setEnabled(is_describe_supported)
            if hasattr(mw, "quick_describe_action"):
                mw.quick_describe_action.setEnabled(is_describe_supported)
            if hasattr(mw, "describe_query_action"):
                mw.describe_query_action.setEnabled(is_describe_supported)
            if hasattr(mw, "explain_action"):
                mw.explain_action.setEnabled(is_explain_supported)
            if hasattr(mw, "explain_analyze_action"):
                mw.explain_analyze_action.setEnabled(is_explain_supported)
            if hasattr(mw, "explain_plan_action"):
                mw.explain_plan_action.setEnabled(is_explain_supported)
            if hasattr(mw, "optimize_action"):
                mw.optimize_action.setEnabled(is_optimize_supported)

    def update_timer_label(self, label, tab):
        update_timer_label_action(self, label, tab)




    def show_error_popup(self, error_text, parent=None):
        show_error_popup_action(error_text, parent)

    def handle_query_error(self, current_tab, output_tab_index, conn_data, query, row_count, elapsed_time, error_message):
        handle_query_error_action(self, current_tab, output_tab_index, conn_data, query, row_count, elapsed_time, error_message)
        self._refresh_conn_status_icon(current_tab)
        self._update_transaction_button_states()




    def handle_query_timeout(self, tab, runnable):
        handle_query_timeout_action(self, tab, runnable)

    def cancel_current_query(self):
        cancel_current_query_action(self)


    def save_query_to_history(self, conn_data, query, status, rows, duration):
        save_query_to_history_action(self, conn_data, query, status, rows, duration)

    def load_connection_history(self, target_tab):
        load_connection_history_action(self, target_tab)

    def display_history_details(self, index, target_tab):
        display_history_details_action(self, index, target_tab)

    def _get_selected_history_item(self, target_tab):
        return get_selected_history_item(self, target_tab)

    def copy_history_query(self, target_tab):
        copy_history_query_action(self, target_tab)

    def copy_history_to_editor(self, target_tab):
        copy_history_to_editor_action(self, target_tab)

    def remove_selected_history(self, target_tab):
        remove_selected_history_action(self, target_tab)

    def remove_all_history_for_connection(self, target_tab):
        remove_all_history_for_connection_action(self, target_tab)

    # --- Delegated Result Methods ---

    def handle_query_result(self, target_tab, output_mode, output_tab_index, conn_data, query, results, columns, column_specs, row_count, elapsed_time, is_select_query):
        if target_tab in self.tab_timers:
            self.tab_timers[target_tab]["timer"].stop()
            self.tab_timers[target_tab]["timeout_timer"].stop()
            del self.tab_timers[target_tab]

        try:
            self.results_manager.handle_query_result(
                target_tab,
                conn_data,
                query,
                results,
                columns,
                column_specs,
                row_count,
                elapsed_time,
                is_select_query,
                output_mode=output_mode,
                output_tab_index=output_tab_index,
            )
        except Exception as e:
            message_view = target_tab.findChild(QTextEdit, "message_view")
            if message_view:
                message_view.append(f"Error rendering query result:\n\n{str(e)}")
            self.results_manager.stop_spinner(target_tab, success=False)
            self.status_message_label.setText("Error occurred")
        self._refresh_conn_status_icon(target_tab)
        self._refresh_editor_layout_for_tab(target_tab)
        self._update_transaction_button_states()

    def _refresh_conn_status_icon(self, tab):
        if not tab:
            return
        combo = tab.findChild(QComboBox, "db_combo_box")
        status_icon = tab.findChild(QLabel, "conn_status_icon")
        if combo and status_icon:
            data = combo.currentData()
            if data:
                db_type = data.get("type", "")
                icon = get_connection_icon(db_type)
                status_icon.setPixmap(icon.pixmap(16, 16))
            else:
                # Default fallback
                status_icon.setPixmap(get_icon("msc.plug", color="#72777a").pixmap(16, 16))


    def execute_query_in_new_output_tab(self):
        self.execute_query(output_mode="new")

    def renumber_tabs(self):
        renumber_tabs_action(self)

    def show_tab_context_menu(self, pos) -> None:
        """Show right-click context menu on the worksheet tab bar."""
        tab_bar = self.tab_widget.tabBar()
        clicked_index = tab_bar.tabAt(pos)
        if clicked_index < 0:
            return

        menu = QMenu(self.tab_widget)
        apply_menu_style(menu)

        rename_action = QAction("Rename", self)
        rename_action.triggered.connect(lambda: self.rename_tab(clicked_index))
        menu.addAction(rename_action)

        close_action = QAction("Close", self)
        close_action.triggered.connect(lambda: self.close_tab(clicked_index, prompt=True))
        menu.addAction(close_action)

        close_others_action = QAction("Close Others", self)
        close_others_action.triggered.connect(
            lambda: self._close_other_tabs(clicked_index)
        )
        # Disable when there is only one tab
        close_others_action.setEnabled(self.tab_widget.count() > 1)
        menu.addAction(close_others_action)

        close_all_action = QAction("Close All", self)
        close_all_action.triggered.connect(self._close_all_tabs)
        menu.addAction(close_all_action)

        menu.exec(tab_bar.mapToGlobal(pos))

    def rename_tab(self, index: int) -> None:
        """Prompt the user for a new name and rename the tab at *index*."""
        if index < 0 or index >= self.tab_widget.count():
            return
        current_name = self.tab_widget.tabText(index)
        dlg = RenameTabDialog(current_name, parent=self.tab_widget)
        if dlg.exec() == RenameTabDialog.DialogCode.Accepted and dlg.new_name():
            self.tab_widget.setTabText(index, dlg.new_name())

    def _close_other_tabs(self, keep_index: int) -> None:
        """Close all tabs except the one at *keep_index*."""
        if self.tab_widget.count() <= 1:
            return

        # Check confirm_tab_close preference
        if getattr(self.main_window, "confirm_tab_close", False) is True:
            keep_title = self.tab_widget.tabText(keep_index) or "this tab"
            parent_widget = self.main_window if isinstance(self.main_window, QWidget) else None
            confirm = QMessageBox.question(
                parent_widget,
                "Close Other Tabs",
                f"Are you sure you want to close all tabs except '{keep_title}'?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if confirm != QMessageBox.StandardButton.Yes:
                return

        results_mgr = getattr(self.main_window, "results_manager", None)
        if results_mgr and hasattr(results_mgr, "check_unsaved_changes_before_action"):
            for i in range(self.tab_widget.count()):
                if i != keep_index:
                    tab = self.tab_widget.widget(i)
                    if tab and not results_mgr.check_unsaved_changes_before_action(tab, "closing this worksheet"):
                        return

        # Collect indices to close in reverse order to avoid index shifting.
        indices_to_close = [
            i for i in range(self.tab_widget.count()) if i != keep_index
        ]
        for i in reversed(indices_to_close):
            if not self.close_tab(i, prompt=False):
                break

    def _close_all_tabs(self) -> None:
        """Close all tabs (delegates to main_window.close_all_tabs)."""
        if hasattr(self, "main_window") and hasattr(self.main_window, "close_all_tabs"):
            self.main_window.close_all_tabs()
        else:
            for i in reversed(range(self.tab_widget.count())):
                if not self.close_tab(i, prompt=False):
                    break

    def eventFilter(self, obj, event):
        if handle_event_filter(obj, event):
            return True
        return super().eventFilter(obj, event)

    def refresh_all_comboboxes(self):
        refresh_all_comboboxes_action(self)

    def show_info(self, text, parent=None):
        show_info_action(self, text, parent)

    def load_joined_connections(self, combo_box):
        load_joined_connections_action(self, combo_box)

    def refresh_all_completers(self):
        """Rebuild autocomplete word lists for all open worksheet tabs."""
        for i in range(self.tab_widget.count()):
            tab = self.tab_widget.widget(i)
            if not tab or not hasattr(tab, '_sql_engine'):
                continue
            combo = tab.findChild(QComboBox, "db_combo_box")
            conn_data = combo.currentData() if combo else None
            tab._sql_engine.refresh(conn_data)
            editor = tab.findChild(CodeEditor, "query_editor")
            if editor:
                editor._conn_data = conn_data
