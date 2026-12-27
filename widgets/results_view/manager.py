import os
import uuid
import datetime
import re
import copy
from numbers import Number

from PySide6.QtWidgets import (
    QWidget, QLabel, QTextEdit, QPushButton,
    QVBoxLayout, QHBoxLayout, QMessageBox, QDialog, QSpinBox, QFormLayout,
    QTableView, QMenu, QComboBox, QStackedWidget, QTreeView
)
from PySide6.QtCore import (
    Qt, QObject, QEvent, QTimer, QSortFilterProxyModel
)
from PySide6.QtGui import (
    QAction
)
from ui.constants import (
    DEFAULT_QUERY_TIMEOUT_MS,
    DEFAULT_RESULT_CHUNK_PROFILES,
    PROCESS_REFRESH_DEBOUNCE_MS,
    RESULT_CHUNK_BACKPRESSURE_MS,
    RESULT_CHUNK_IDLE_INTERVAL_MS,
    RESULT_CHUNK_INACTIVE_TAB_MS,
)
from ui.icons import AppIcons, get_icon

from db.inspection.query_context import resolve_writable_table_context
from widgets.results_view.notifications import add_connection_event
import widgets.results_view.clipboard as clipboard
import widgets.results_view.output_tabs as output_tabs
import widgets.results_view.processes as processes
from ui.components import PrimaryButton, SecondaryButton
import widgets.results_view.query_handler as query_handler
import widgets.results_view.row_crud as row_crud
import widgets.results_view.ui as ui
from widgets.results_view.perf_metrics import perf_snapshot
from dialogs.tools import ExportDialog
from ui.menu_style import apply_menu_style
from widgets.results_view.summary_calculator import (
    calculate_cell_summary,
    format_summary_for_statusbar,
)
from widgets.results_view.value_state import (
    display_cell_text,
    editor_text_from_raw,
    editor_text_to_db_value,
    get_grid_null_text,
)
from workers import RunnableExportRows, ProcessSignals
from workers.signals import emit_process_started, retain_worker_signals
from widgets.worksheet.query.query_preparation import (
    get_query_editor,
    is_oracle_connection,
    sync_editor_limit,
)

class ResultsManager(QObject):
    PROCESS_STATUS_META = {
        "RUNNING": {"label": "Running", "color": "#FFF4CC", "priority": 1},
        "SUCCESSFUL": {"label": "Successful", "color": "#E8F5E9", "priority": 2},
        "WARNING": {"label": "Warning", "color": "#FFF3E0", "priority": 3},
        "ERROR": {"label": "Error", "color": "#FDECEC", "priority": 4},
    }

    DEFAULT_PROCESS_STATUS_META = {
        "label": "Unknown",
        "color": "#8f959e",
        "priority": 99,
    }

    def __init__(self, main_window):
        super().__init__()
        self.main_window = main_window
        # Proxies to main window attributes
        self.tab_widget = main_window.tab_widget
        self.status = main_window.status
        self.thread_pool = main_window.thread_pool
        self.export_thread_pool = getattr(main_window, "export_thread_pool", None) or self.thread_pool
        self.status_message_label = main_window.status_message_label
        self.cancel_action = main_window.cancel_action
        
        # Internal state
        self.tab_timers = {}
        self.running_queries = {}
        self.QUERY_TIMEOUT = DEFAULT_QUERY_TIMEOUT_MS
        self.result_chunk_profiles = copy.deepcopy(DEFAULT_RESULT_CHUNK_PROFILES)
        self._default_result_chunk_profiles = copy.deepcopy(self.result_chunk_profiles)
        self.result_chunk_backpressure_ms = RESULT_CHUNK_BACKPRESSURE_MS
        self.result_chunk_idle_interval_ms = RESULT_CHUNK_IDLE_INTERVAL_MS
        self.result_chunk_inactive_tab_ms = RESULT_CHUNK_INACTIVE_TAB_MS
        self.process_refresh_debounce_ms = PROCESS_REFRESH_DEBOUNCE_MS
        self._default_result_chunk_backpressure_ms = self.result_chunk_backpressure_ms
        self._default_result_chunk_idle_interval_ms = self.result_chunk_idle_interval_ms
        self._default_result_chunk_inactive_tab_ms = self.result_chunk_inactive_tab_ms

    def _normalize_positive_int(self, value, fallback, minimum=0):
        try:
            normalized = int(value)
        except (TypeError, ValueError):
            return int(fallback)
        if normalized < minimum:
            return int(fallback)
        return normalized

    @property
    def tab_dbms_output(self) -> dict:
        ws_mgr = getattr(self.main_window, "worksheet_manager", None)
        if ws_mgr is not None and hasattr(ws_mgr, "tab_dbms_output"):
            return ws_mgr.tab_dbms_output
        return {}

    def _normalize_chunk_profiles(self, profiles):
        normalized_profiles = []
        if not isinstance(profiles, list):
            return copy.deepcopy(self._default_result_chunk_profiles)

        for profile in profiles:
            if not isinstance(profile, dict):
                continue

            max_rows_value = profile.get("max_rows")
            if max_rows_value is None:
                max_rows = None
            else:
                try:
                    max_rows = int(max_rows_value)
                    if max_rows <= 0:
                        continue
                except (TypeError, ValueError):
                    continue

            initial_rows = self._normalize_positive_int(profile.get("initial_rows"), 500, minimum=1)
            batch_rows = self._normalize_positive_int(profile.get("batch_rows"), 500, minimum=1)
            normalized_profiles.append({
                "max_rows": max_rows,
                "initial_rows": initial_rows,
                "batch_rows": batch_rows,
            })

        if not normalized_profiles:
            return copy.deepcopy(self._default_result_chunk_profiles)

        def profile_sort_key(item):
            max_rows = item.get("max_rows")
            return (max_rows is None, max_rows if max_rows is not None else float("inf"))

        normalized_profiles.sort(key=profile_sort_key)
        return normalized_profiles

    def _normalize_process_status(self, status_text):
        return str(status_text or "").strip().upper()

    def _extract_query_table_name(self, query):
        table_context = resolve_writable_table_context(query)
        if table_context:
            return table_context.get("real_table_name")

        match = re.search(r"FROM\s+([\"\[\]\w\.]+)", query or "", re.IGNORECASE)
        if not match:
            return None
        extracted_table = match.group(1)
        table_name = extracted_table.replace('"', '').replace('[', '').replace(']', '')
        if "." in table_name:
            parts = table_name.split('.')
            return parts[-1]
        return table_name

    def _get_output_tabs_widget(self, tab_content):
        return output_tabs.get_output_tabs_widget(self, tab_content)

    def _ensure_output_tabs_widget(self, tab_content):
        return output_tabs.ensure_output_tabs_widget(self, tab_content)

    def _get_output_tab_container(self, tab_content, output_tab_index=None):
        return output_tabs.get_output_tab_container(self, tab_content, output_tab_index)

    def _get_result_table_for_tab(self, tab_content, output_tab_index=None):
        return output_tabs.get_result_table_for_tab(self, tab_content, output_tab_index)

    def _ensure_result_table_for_tab(self, tab_content, output_tab_index=None):
        return output_tabs.ensure_result_table_for_tab(self, tab_content, output_tab_index)

    def _create_output_table_view(self, tab_content):
        return output_tabs.create_output_table_view(self, tab_content)

    def create_output_tab(self, tab_content, title=None, activate=True):
        return output_tabs.create_output_tab(self, tab_content, title, activate)

    def add_output_tab_with_table_name(self, tab_content, query=None, table_name=None, activate=True):
        return output_tabs.add_output_tab_with_table_name(self, tab_content, query, table_name, activate)

    def _ensure_at_least_one_output_tab(self, tab_content):
        output_tabs.ensure_at_least_one_output_tab(self, tab_content)

    def _set_output_tab_title(self, tab_content, output_tab_index, query):
        output_tabs.set_output_tab_title(self, tab_content, output_tab_index, query)

    def _handle_output_tab_close(self, tab_content, index):
        output_tabs.handle_output_tab_close(self, tab_content, index)

    def serialize_output_tabs(self, tab_content):
        return output_tabs.serialize_output_tabs(self, tab_content)

    def restore_output_tabs(self, tab_content, output_data):
        output_tabs.restore_output_tabs(self, tab_content, output_data)

    def ensure_default_output_tab(self, tab_content):
        return output_tabs.ensure_default_output_tab(self, tab_content)

    def cleanup_tab_resources(self, tab_content):
        output_tabs.stop_all_chunk_loaders_for_tab(self, tab_content)

    def sync_row_action_state(self, tab_content=None):
        target_tab = tab_content or self.tab_widget.currentWidget()
        if not target_tab:
            return

        table_view = self._get_result_table_for_tab(target_tab)
        output_state = table_view.property("output_state") if table_view else {}
        is_table_editable = bool((output_state or {}).get("is_editable"))
        has_changes = is_table_editable and (
            bool((output_state or {}).get("modified_coords"))
            or (output_state or {}).get("new_row_index") is not None
        )

        for object_name in ("add_row_btn", "delete_row_btn"):
            button = target_tab.findChild(QWidget, object_name)
            if button:
                button.setEnabled(is_table_editable)

        save_btn = target_tab.findChild(QWidget, "save_row_btn")
        if save_btn:
            save_btn.setEnabled(has_changes)
            save_btn.setProperty("has_changes", has_changes)
            if has_changes:
                count = len(output_state.get("modified_coords", set()))
                if output_state.get("new_row_index") is not None:
                    count += 1
                save_btn.setToolTip(f"Save changes ({count} pending)")
                if hasattr(save_btn, "setIcon"):
                    save_btn.setIcon(get_icon(AppIcons.SAVE, color="#2563EB"))
            else:
                save_btn.setToolTip("Save changes (No unsaved changes)")
                if hasattr(save_btn, "setIcon"):
                    save_btn.setIcon(get_icon(AppIcons.SAVE))
            if hasattr(save_btn, "style"):
                save_btn.style().unpolish(save_btn)
                save_btn.style().polish(save_btn)

        discard_btn = target_tab.findChild(QWidget, "discard_row_btn")
        if discard_btn:
            discard_btn.setEnabled(has_changes)

        sn_btn = target_tab.findChild(QWidget, "sn_display_values_btn")
        sn_resync_btn = target_tab.findChild(QWidget, "sn_resync_btn")
        conn_data = (output_state or {}).get("conn_data") or {}
        code = str(conn_data.get("code") or conn_data.get("db_type") or "").upper()
        is_sn = code == "SERVICENOW"

        if sn_btn:
            sn_btn.setVisible(is_sn)
            if is_sn:
                resolved = conn_data.get("resolve_display_values")
                if resolved is None:
                    resolved = getattr(target_tab, "_sn_display_values", True)
                is_checked = bool(resolved)
                sn_btn.blockSignals(True)
                sn_btn.setChecked(is_checked)
                self._apply_sn_display_btn_visuals(sn_btn, is_checked)
                sn_btn.blockSignals(False)

        if sn_resync_btn:
            sn_resync_btn.setVisible(is_sn)

        self.sync_selection_summary(target_tab)

    @staticmethod
    def _apply_sn_display_btn_visuals(sn_btn: QWidget, is_checked: bool) -> None:
        """Update the ServiceNow display-label icon and tooltip for ON/OFF state."""
        if hasattr(sn_btn, "setIcon"):
            if is_checked:
                sn_btn.setIcon(get_icon("msc.tag", color="#0284C7"))
            else:
                sn_btn.setIcon(get_icon("msc.tag", color="#475569"))
        sn_btn.setToolTip(
            "ServiceNow Display Labels: ON (showing readable names — click for raw sys_id/codes)"
            if is_checked
            else "ServiceNow Display Labels: OFF (showing raw sys_id/codes — click for readable names)"
        )

    def _rerun_servicenow_output(
        self, tab_content, *, resolve_display_values: bool | None = None, force_resync: bool = False
    ) -> None:
        """Re-execute the active ServiceNow output query with updated display/sync flags."""
        target_tab = tab_content or self.tab_widget.currentWidget()
        if not target_tab:
            return
        table_view = self._get_result_table_for_tab(target_tab)
        output_state = table_view.property("output_state") if table_view else {}
        conn_data = dict((output_state or {}).get("conn_data") or {})
        query = (output_state or {}).get("query")
        if not conn_data or not query:
            return

        if resolve_display_values is not None:
            conn_data["resolve_display_values"] = bool(resolve_display_values)
        if force_resync:
            conn_data["force_servicenow_resync"] = True

        ws_mgr = getattr(self.main_window, "worksheet_manager", None)
        if ws_mgr and hasattr(ws_mgr, "execute_query"):
            ws_mgr.execute_query(conn_data=conn_data, query=query, preserve_pagination=True)

    def toggle_servicenow_display_values(self, tab_content, checked: bool) -> None:
        """Switch locally between ServiceNow display labels and raw values without re-syncing."""
        target_tab = tab_content or self.tab_widget.currentWidget()
        if not target_tab:
            return
        target_tab._sn_display_values = bool(checked)
        sn_btn = target_tab.findChild(QWidget, "sn_display_values_btn")
        if sn_btn:
            self._apply_sn_display_btn_visuals(sn_btn, bool(checked))
        self._rerun_servicenow_output(target_tab, resolve_display_values=bool(checked), force_resync=False)

    def resync_servicenow_results(self, tab_content) -> None:
        """Force a fresh re-sync from ServiceNow and re-run the active query."""
        target_tab = tab_content or self.tab_widget.currentWidget()
        if not target_tab:
            return
        resolved = getattr(target_tab, "_sn_display_values", None)
        self._rerun_servicenow_output(target_tab, resolve_display_values=resolved, force_resync=True)

    def attach_selection_summary_listener(self, table_view: QTableView, target_tab: QWidget):
        sel_model = table_view.selectionModel()
        if not sel_model:
            return

        timer = QTimer(table_view)
        timer.setSingleShot(True)
        timer.setInterval(60)

        def _update():
            calc_btn = target_tab.findChild(QWidget, "calc_btn")
            if calc_btn and hasattr(calc_btn, "isChecked") and calc_btn.isChecked():
                self.sync_selection_summary(target_tab)

        timer.timeout.connect(_update)
        sel_model.selectionChanged.connect(lambda *_: timer.start())

    def toggle_cell_summary(self, tab_content=None, checked=None):
        target_tab = tab_content or self.tab_widget.currentWidget()
        if not target_tab:
            return

        calc_btn = target_tab.findChild(QWidget, "calc_btn")
        if calc_btn and hasattr(calc_btn, "isChecked"):
            if checked is not None and calc_btn.isChecked() != checked:
                calc_btn.setChecked(checked)
            is_active = calc_btn.isChecked()
        else:
            is_active = bool(checked)

        if not is_active:
            summary_label = target_tab.findChild(QLabel, "cell_summary_label")
            if summary_label:
                summary_label.setText("")
                summary_label.hide()
            return

        self.sync_selection_summary(target_tab)

    def sync_selection_summary(self, tab_content=None):
        target_tab = tab_content or self.tab_widget.currentWidget()
        if not target_tab:
            return

        summary_label = target_tab.findChild(QLabel, "cell_summary_label")
        if not summary_label:
            return

        calc_btn = target_tab.findChild(QWidget, "calc_btn")
        if not (calc_btn and hasattr(calc_btn, "isChecked") and calc_btn.isChecked()):
            summary_label.setText("")
            summary_label.hide()
            return

        table_view = self._get_result_table_for_tab(target_tab)
        if not table_view:
            summary_label.setText("")
            summary_label.hide()
            return

        sel_model = table_view.selectionModel()
        if not sel_model:
            summary_label.setText("")
            summary_label.hide()
            return

        indexes = sel_model.selectedIndexes()
        if len(indexes) <= 1:
            summary_label.setText("Select 2+ cells to summarize")
            summary_label.show()
            return

        summary = calculate_cell_summary(indexes)
        summary_label.setText(format_summary_for_statusbar(summary))
        summary_label.show()

    def show_cell_summary_dialog(self, table_view: QTableView):
        if not table_view:
            return
        sel_model = table_view.selectionModel()
        indexes = sel_model.selectedIndexes() if sel_model else []
        if not indexes:
            QMessageBox.information(
                self.main_window,
                "Summarize Selected Cells",
                "Please select one or more cells in the results table to summarize.",
            )
            return

        summary = calculate_cell_summary(indexes)
        from dialogs.statistics.cell_summary_dialog import CellSummaryDialog
        dialog = CellSummaryDialog(summary, parent=self.main_window)
        dialog.exec()

    def show_cell_summary_for_tab(self, tab_content=None):
        target_tab = tab_content or self.tab_widget.currentWidget()
        if not target_tab:
            return
        table_view = self._get_result_table_for_tab(target_tab)
        if table_view:
            self.show_cell_summary_dialog(table_view)

    def open_cell_value_viewer(self, table_view: QTableView):
        """Open the Cell Value Viewer Dialog for the selected or current cell."""
        if not table_view or not table_view.model():
            return

        index = table_view.currentIndex()
        if not index.isValid():
            selected = table_view.selectedIndexes()
            if selected:
                index = selected[0]
            else:
                return

        display_model = table_view.model()
        if isinstance(display_model, QSortFilterProxyModel):
            source_model = display_model.sourceModel()
            source_index = display_model.mapToSource(index)
        else:
            source_model = display_model
            source_index = index

        col = index.column()
        row = index.row()

        header_text = str(display_model.headerData(col, Qt.Orientation.Horizontal) or f"Column {col + 1}")
        col_name = header_text.split("\n")[0].split(" [")[0].rstrip(" *")

        output_state = table_view.property("output_state") or {}
        is_table_editable = bool(output_state.get("is_editable", False))
        readonly_reason = output_state.get("readonly_reason")
        column_specs = output_state.get("column_specs") or []
        is_col_readonly = False
        if 0 <= col < len(column_specs):
            is_col_readonly = bool(column_specs[col].get("read_only"))

        item_flags = display_model.flags(index)
        is_cell_editable = is_table_editable and not is_col_readonly and bool(item_flags & Qt.ItemFlag.ItemIsEditable)

        raw_val = index.data(Qt.ItemDataRole.EditRole)
        if raw_val is None:
            raw_val = index.data(Qt.ItemDataRole.DisplayRole)
        if raw_val == "NULL":
            raw_val = None

        if not is_table_editable:
            reason = readonly_reason or "Result set is read-only"
        elif is_col_readonly:
            reason = "Column is computed or generated"
        else:
            reason = None

        from widgets.results_view.cell_viewer import CellValueViewerDialog

        dialog = CellValueViewerDialog(
            raw_value=raw_val,
            col_name=col_name,
            row_num=row + 1,
            is_read_only=not is_cell_editable,
            readonly_reason=reason,
            parent=self.main_window,
        )

        if dialog.exec() == QDialog.DialogCode.Accepted and is_cell_editable:
            new_text = dialog.get_value()
            current_text = editor_text_from_raw(raw_val)
            if new_text != current_text:
                db_val = editor_text_to_db_value(new_text)
                null_text = get_grid_null_text(self)
                if hasattr(source_model, "item"):
                    item = source_model.item(source_index.row(), source_index.column())
                    if item:
                        item.setData(new_text, Qt.ItemDataRole.EditRole)
                        if db_val is None:
                            item.setData(null_text, Qt.ItemDataRole.DisplayRole)
                        edit_data = item.data(Qt.ItemDataRole.UserRole) or {}
                        edit_data["raw_val"] = db_val
                        edit_data["is_db_null"] = db_val is None
                        item.setData(edit_data, Qt.ItemDataRole.UserRole)
                else:
                    display_model.setData(index, new_text, Qt.ItemDataRole.EditRole)
                    display_model.setData(index, display_cell_text(db_val, null_text=null_text), Qt.ItemDataRole.DisplayRole)
                    edit_data = dict(source_index.data(Qt.ItemDataRole.UserRole) or {})
                    edit_data["raw_val"] = db_val
                    edit_data["is_db_null"] = db_val is None
                    source_model.setData(source_index, edit_data, Qt.ItemDataRole.UserRole)
                self.sync_row_action_state()

    def _get_process_status_meta(self, status_text):
        return processes.get_process_status_meta(self, status_text)

    def _set_process_filter(self, tab_content, filter_key):
        processes.set_process_filter(self, tab_content, filter_key)

    def _update_process_summary_ui(self, target_tab, status_counts, total_count, visible_count):
        processes.update_process_summary_ui(self, target_tab, status_counts, total_count, visible_count)

    def _handle_process_cell_click(self, tab_content, index):
        processes.handle_process_cell_click(self, tab_content, index)

    def _handle_process_column_header_click(self, tab_content, column):
        processes.handle_process_column_header_click(self, tab_content, column)

    def _handle_process_row_header_click(self, tab_content, row):
        processes.handle_process_row_header_click(self, tab_content, row)

    def _handle_view_log(self, tab_content):
        processes.handle_view_log(self, tab_content)

    def _filter_processes_table(self, tab_content, text):
        processes.filter_processes_table(self, tab_content, text)

    def copy_current_result_table(self):
        clipboard.copy_current_result_table(self)


    def copy_result_with_header(self, table_view: QTableView):
        clipboard.copy_result_with_header(self, table_view)


    def paste_to_editor(self):
        clipboard.paste_to_editor(self)

    def _get_current_editor(self):
        return clipboard.get_current_editor(self)

    def delete_selected_row(self):
        row_crud.delete_selected_row(self)

    def download_result(self, tab_content):
        row_crud.download_result(self, tab_content)



    def add_empty_row(self):
        row_crud.add_empty_row(self)


    
    def save_new_row(self):
        row_crud.save_new_row(self)

    def discard_changes(self, tab_content=None):
        row_crud.discard_changes(self, tab_content)

    def check_unsaved_changes_before_action(self, tab_content=None, action_description="proceeding"):
        return row_crud.check_unsaved_changes_before_action(self, tab_content, action_description)

    def toggle_table_search(self):
        query_handler.toggle_table_search(self)

    def get_performance_snapshot(self):
        return perf_snapshot(self)

    def get_result_chunk_config(self):
        return {
            "profiles": copy.deepcopy(self.result_chunk_profiles),
            "backpressure_ms": int(self.result_chunk_backpressure_ms),
            "idle_interval_ms": int(self.result_chunk_idle_interval_ms),
            "inactive_tab_ms": int(self.result_chunk_inactive_tab_ms),
        }

    def update_result_chunk_config(self, profiles=None, backpressure_ms=None, idle_interval_ms=None, inactive_tab_ms=None):
        if profiles is not None:
            self.result_chunk_profiles = self._normalize_chunk_profiles(profiles)

        if backpressure_ms is not None:
            self.result_chunk_backpressure_ms = self._normalize_positive_int(backpressure_ms, self.result_chunk_backpressure_ms, minimum=1)

        if idle_interval_ms is not None:
            self.result_chunk_idle_interval_ms = self._normalize_positive_int(idle_interval_ms, self.result_chunk_idle_interval_ms, minimum=0)

        if inactive_tab_ms is not None:
            self.result_chunk_inactive_tab_ms = self._normalize_positive_int(inactive_tab_ms, self.result_chunk_inactive_tab_ms, minimum=1)

        return self.get_result_chunk_config()

    def reset_result_chunk_config(self):
        self.result_chunk_profiles = copy.deepcopy(self._default_result_chunk_profiles)
        self.result_chunk_backpressure_ms = int(self._default_result_chunk_backpressure_ms)
        self.result_chunk_idle_interval_ms = int(self._default_result_chunk_idle_interval_ms)
        self.result_chunk_inactive_tab_ms = int(self._default_result_chunk_inactive_tab_ms)
        return self.get_result_chunk_config()

    def _format_performance_snapshot_text(self, snapshot):
        header = [
            "Performance Snapshot (Results View)",
            f"Captured: {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
            "",
        ]

        if not snapshot:
            header.append("No metrics recorded yet.")
            return "\n".join(header)

        ordered_metric_names = sorted(snapshot.keys())
        for metric_name in ordered_metric_names:
            metric_values = snapshot.get(metric_name, {})
            parts = []
            for key in ["count", "last", "avg", "min", "max", "p95"]:
                value = metric_values.get(key)
                if value is None:
                    continue
                if isinstance(value, Number):
                    formatted = f"{float(value):.2f}"
                else:
                    formatted = str(value)
                parts.append(f"{key}={formatted}")
            details = ", ".join(parts) if parts else "no values"
            header.append(f"- {metric_name}: {details}")

        return "\n".join(header)

    def dump_performance_snapshot_to_messages(self, tab_content=None):
        target_tab = tab_content or self.tab_widget.currentWidget()
        if not target_tab:
            return

        message_view = target_tab.findChild(QTextEdit, "message_view")
        if message_view is None:
            return

        snapshot_text = self._format_performance_snapshot_text(self.get_performance_snapshot())
        previous_text = message_view.toPlainText().strip()
        if previous_text:
            message_view.append("\n" + "-" * 50)
        message_view.append(snapshot_text)
        scrollbar = message_view.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())
        
    def clear_messages(self, tab_content=None):
        target_tab = tab_content or self.tab_widget.currentWidget()
        if not target_tab:
            return
            
        message_view = target_tab.findChild(QTextEdit, "message_view")
        if message_view:
            message_view.clear()
            self.status.showMessage("Messages cleared.", 2000)


    def handle_query_result(self, target_tab, conn_data, query, results, columns, column_specs, row_count, elapsed_time, is_select_query, output_mode="current", output_tab_index=None):
        query_handler.handle_query_result(self, target_tab, conn_data, query, results, columns, column_specs, row_count, elapsed_time, is_select_query, output_mode, output_tab_index)

    def handle_results_double_click(self, table_view, index, tab_content=None):
        query_handler.handle_results_double_click(self, table_view, index, tab_content)

    def add_connection_notification(self, conn_name):
        target_tab = self.tab_widget.currentWidget()
        if not target_tab:
            return
            
        notif_view = target_tab.findChild(QTreeView, "notification_list_view")
        if notif_view:
            add_connection_event(notif_view, conn_name)
            # Auto switch removed per user request



    def handle_cell_edit(self, item, tab, table_view=None):
        query_handler.handle_cell_edit(self, item, tab, table_view)

    def _compact_data_type_label(self, data_type):
        return query_handler.compact_data_type_label(self, data_type)


    def stop_spinner(self, target_tab, success=True, target_index=0):
        if not target_tab:
            return
        stacked_widget = target_tab.findChild(QStackedWidget, "results_stacked_widget")
        results_info_bar = target_tab.findChild(QWidget, "resultsInfoBar")
        process_filter_bar = target_tab.findChild(QWidget, "processFilterBar")
        if stacked_widget:
            spinner_widget = stacked_widget.findChild(QWidget, "spinner_label")
            if spinner_widget is not None and hasattr(spinner_widget, "stop"):
                spinner_widget.stop()
            header = target_tab.findChild(QWidget, "resultsHeader")
            if success:
                stacked_widget.setCurrentIndex(target_index)
                if hasattr(header, "button_group") and header.button_group:
                    btn = header.button_group.button(target_index)
                    if btn:
                        btn.setChecked(True)
                elif header and hasattr(header, "buttons") and target_index in header.buttons:
                    header.buttons[target_index].setChecked(True)
                elif header:
                    buttons = header.findChildren(QPushButton)
                    if buttons:
                        buttons[0].setChecked(target_index == 0)
                        buttons[1].setChecked(target_index == 1)
                        buttons[2].setChecked(target_index == 2)
                        buttons[3].setChecked(target_index == 3)
                        if len(buttons) > 4:
                            buttons[4].setChecked(target_index == 5)
                if results_info_bar and process_filter_bar:
                    if target_index == 0:
                        if stacked_widget.widget(0).findChild(QTableView, "results_table"):
                            results_info_bar.show()
                        else:
                            # Hide toolbar if no results table is present or being shown
                            results_info_bar.hide()
                        self.sync_row_action_state(target_tab)
                        process_filter_bar.hide()
                    elif target_index == 3:
                        results_info_bar.hide()
                        process_filter_bar.show()
                    else:
                        results_info_bar.hide()
                        process_filter_bar.hide()
            else:
                stacked_widget.setCurrentIndex(1)
                if hasattr(header, "button_group") and header.button_group:
                    btn = header.button_group.button(1)
                    if btn:
                        btn.setChecked(True)
                elif header:
                    buttons = header.findChildren(QPushButton)
                    if buttons:
                        buttons[0].setChecked(False)
                        buttons[1].setChecked(True)
                        buttons[2].setChecked(False)
                        buttons[3].setChecked(False)
                if results_info_bar:
                    results_info_bar.hide()
                if process_filter_bar:
                    process_filter_bar.hide()


    def update_page_label(self, target_tab, row_count):
        page_label = target_tab.findChild(QLabel, "page_label")
        if not page_label:
           return

        limit_val = getattr(target_tab, 'current_limit', 0)
        offset_val = getattr(target_tab, 'current_offset', 0)
        
        target_tab.has_more_pages = (limit_val > 0) and (row_count >= limit_val)

        if limit_val == 0:
           target_tab.current_page = 1
           page_label.setText("Page 1")
        else:
           current_page = (offset_val // limit_val) + 1
           target_tab.current_page = current_page
           page_label.setText(f"Page {current_page}")
           
        results_info_bar = target_tab.findChild(QWidget, "resultsInfoBar")
        if results_info_bar and hasattr(results_info_bar, 'update_page_ui'):
            results_info_bar.update_page_ui(target_tab)



    def show_results_context_menu(self, position):
        results_table = self.sender()
        if not results_table or not results_table.model():
          return

        menu = QMenu()
        apply_menu_style(menu)
        selected_indexes = results_table.selectedIndexes()
        if selected_indexes:
            inspect_action = QAction("View / Edit Cell", self.main_window)
            inspect_action.setIcon(get_icon("msc.zoom-in", color="#2563EB"))
            inspect_action.setShortcut("Space")
            inspect_action.triggered.connect(lambda: self.open_cell_value_viewer(results_table))
            menu.addAction(inspect_action)

            summarize_action = QAction("Summarize Selected Cells", self.main_window)
            summarize_action.setIcon(get_icon("msc.symbol-numeric", color="#2563EB"))
            summarize_action.triggered.connect(lambda: self.show_cell_summary_dialog(results_table))
            menu.addAction(summarize_action)
            menu.addSeparator()

        export_action = QAction("Export Rows", self.main_window)
        export_action.triggered.connect(lambda: self.export_result_rows(results_table))
        menu.addAction(export_action)

        menu.exec(results_table.viewport().mapToGlobal(position))

      
    def export_result_rows(self, table_view):
        model = table_view.model()
        if not model:
          QMessageBox.warning(self.main_window, "No Data", "No results available to export.")
          return

        dialog = ExportDialog(self.main_window, "query_results.csv")
        if dialog.exec() != QDialog.DialogCode.Accepted:
          return

        options = dialog.get_options()
        
        if not options['filename']:
          QMessageBox.warning(self.main_window, "No Filename", "Export cancelled. No filename specified.")
          return
        current_tab = self.tab_widget.currentWidget()
        db_combo_box = current_tab.findChild(QComboBox, "db_combo_box")
        conn_name = "Unknown"
        conn_id = None 
        
        if db_combo_box:
          index = db_combo_box.currentIndex()
          if index >= 0:
              conn_data = db_combo_box.itemData(index)
              conn_name = conn_data.get("short_name", "Unknown")
              conn_id = conn_data.get("id")

        # Create Process info
        full_process_id = str(uuid.uuid4())
        short_id = full_process_id[:8]
        initial_data = {
           "pid": short_id,
           "type": "Export Data",
           "status": "Running",
           "server": conn_name,
           "object": "Query Results",
           "time_taken": "...",
           "start_time": datetime.datetime.now().strftime("%Y-%m-%d, %I:%M:%S %p"),
           "details": f"Exporting to {os.path.basename(options['filename'])}",  
           "_conn_id": conn_id
        }

        from widgets.results_view.table_model import ResultsTableModel

        is_proxy = isinstance(model, QSortFilterProxyModel)
        source_model = model.sourceModel() if is_proxy else model
        can_stream_snapshot = (
            isinstance(source_model, ResultsTableModel)
            and (not is_proxy or (not model.filterRegularExpression().pattern() and model.sortColumn() < 0))
        )

        export_snapshot = source_model.snapshot_for_export() if can_stream_snapshot else None
        headers, data = ([], []) if export_snapshot is not None else row_crud.extract_model_rows(model)

        signals = ProcessSignals()
        signals.started.connect(self.handle_process_started)
        signals.finished.connect(self.handle_process_finished)
        signals.error.connect(self.handle_process_error)
        retain_worker_signals(self, signals)
        emit_process_started(signals, short_id, initial_data)

        self.export_thread_pool.start(
          RunnableExportRows(short_id, headers, data, options, signals, export_snapshot=export_snapshot)
        )
     
    def _initialize_processes_model(self, tab_content):
        processes.initialize_processes_model(self, tab_content)

            
    def switch_to_processes_view(self):
        processes.switch_to_processes_view(self)
    
    

    
    def handle_process_started(self, process_id, data):
        processes.handle_process_started(self, process_id, data)
    # change
    def handle_process_finished(self, process_id, message, time_taken, row_count):
        processes.handle_process_finished(self, process_id, message, time_taken, row_count)

    def handle_process_error(self, process_id, error_message):
        processes.handle_process_error(self, process_id, error_message)
    
    def handle_process_output(self, process_id, text):
        current_tab = self.tab_widget.currentWidget()
        if current_tab:
            message_view = current_tab.findChild(QTextEdit, "message_view")
            if message_view:
                message_view.append(f"[{process_id}] {text.strip()}")
    
    
    def refresh_processes_view(self):
        processes.refresh_processes_view(self)
        

    def get_current_tab_processes_model(self):
        return processes.get_current_tab_processes_model(self)

    def sync_tab_pagination(self, tab_content, limit: int, offset: int = 0) -> None:
        """Sync current limit and offset to worksheet SQL editor."""
        editor = get_query_editor(tab_content)
        is_oracle = is_oracle_connection(tab_content)
        if editor:
            sync_editor_limit(
                editor,
                limit,
                offset=offset,
                overwrite_existing=True,
                is_oracle=is_oracle,
            )

    def open_limit_offset_dialog(self, tab_content):
        """Opens a dialog to set Limit and Offset like pgAdmin."""
        dialog = QDialog(self.main_window)
        dialog.setWindowTitle("Query Options")
        dialog.setWindowFlags(
            Qt.WindowType.Dialog | 
            Qt.WindowType.WindowTitleHint | 
            Qt.WindowType.WindowCloseButtonHint |
            Qt.WindowType.CustomizeWindowHint
        )
        # dialog.setWindowFlags(dialog.windowFlags() & ~Qt.WindowType.WindowMinMaxButtonsHint)
        dialog.setFixedSize(340, 160)
        # dialog.setWindowIcon(QIcon()) 
        
        # Apply the connection dialog styles
        dialog.setStyleSheet("""
            QDialog {
                background-color: #f6f8fb;
            }
        """)

        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(20, 20, 20, 15)
        layout.setSpacing(15)
        
        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        form.setFormAlignment(Qt.AlignmentFlag.AlignTop)
        form.setHorizontalSpacing(15)
        form.setVerticalSpacing(12)

        # Limit Input
        limit_spin = QSpinBox()
        limit_spin.setRange(0, 999999999) # 0 means no limit (logic handled below)
        limit_spin.setValue(int(getattr(tab_content, 'current_limit', 0) or 0))
        limit_spin.setSpecialValueText("No Limit") # If value is 0
        form.addRow("Rows Limit:", limit_spin)

        # Offset Input
        offset_spin = QSpinBox()
        offset_spin.setRange(0, 999999999)
        offset_spin.setValue(getattr(tab_content, 'current_offset', 0))
        form.addRow("Start Row (Offset):", offset_spin)
        
        layout.addLayout(form)

        # Buttons
        button_layout = QHBoxLayout()
        button_layout.addStretch()

        cancel_btn = SecondaryButton("Cancel")
        cancel_btn.clicked.connect(dialog.reject)
        
        ok_btn = PrimaryButton("OK")
        ok_btn.clicked.connect(dialog.accept)
        
        button_layout.addWidget(cancel_btn)
        button_layout.addWidget(ok_btn)
        layout.addLayout(button_layout)

        if dialog.exec() == QDialog.DialogCode.Accepted:
            # Update values in tab object
            new_limit = limit_spin.value()
            new_offset = offset_spin.value()

            tab_content.current_limit = new_limit if new_limit > 0 else 0
            tab_content.current_offset = new_offset

            # Recalculate current_page from the new limit/offset
            if new_limit > 0:
                tab_content.current_page = (new_offset // new_limit) + 1
            else:
                tab_content.current_page = 1

            # Reset has_more_pages — will be recalculated once the query returns
            tab_content.has_more_pages = False

            # Sync to Editor
            editor = get_query_editor(tab_content)
            is_oracle = is_oracle_connection(tab_content)
            if editor:
                sync_editor_limit(
                    editor,
                    tab_content.current_limit,
                    offset=tab_content.current_offset,
                    overwrite_existing=True,
                    is_oracle=is_oracle,
                )

            # Sync to Worksheet Limit Dropdown
            rows_limit_combo = tab_content.findChild(QComboBox, "rows_limit_combo")
            if rows_limit_combo:
                rows_limit_combo.blockSignals(True)
                limit_str = str(new_limit) if new_limit > 0 else "No Limit"

                if rows_limit_combo.findText(limit_str) == -1:
                    insert_idx = 1
                    for i in range(1, rows_limit_combo.count()):
                        try:
                            if new_limit < int(rows_limit_combo.itemText(i)):
                                break
                        except ValueError:
                            pass
                        insert_idx += 1
                    rows_limit_combo.insertItem(insert_idx, limit_str)

                rows_limit_combo.setCurrentText(limit_str)
                rows_limit_combo.blockSignals(False)

            # Refresh pagination toolbar immediately so label/buttons show correct state
            results_info_bar = tab_content.findChild(QWidget, "resultsInfoBar")
            if results_info_bar and hasattr(results_info_bar, 'update_page_ui'):
                results_info_bar.update_page_ui(tab_content)

            rows_info_label = tab_content.findChild(QLabel, "rows_info_label")
            if rows_info_label:
                limit = tab_content.current_limit
                offset = tab_content.current_offset
                if limit > 0:
                    rows_info_label.setText(f"Limit: {limit} | Offset: {offset}")
                else:
                    rows_info_label.setText("No Limit")

            page_label_widget = tab_content.findChild(QLabel, "page_label")
            if page_label_widget:
                page_label_widget.setText(f"Page {tab_content.current_page}")

            # Re-execute the query with the new limit/offset
            ws_mgr = getattr(self.main_window, "worksheet_manager", None)
            if ws_mgr and hasattr(ws_mgr, "execute_query"):
                ws_mgr.execute_query(preserve_pagination=True)

    def eventFilter(self, watched, event):
        if watched.objectName() == "table_search_box":
            if event.type() == QEvent.Type.FocusOut:
                if not watched.text().strip():
                    watched.hide()
                    parent = watched.parent()
                    if parent:
                        btn = parent.findChild(QPushButton, "table_search_btn")
                        if btn:
                            btn.show()
                return False
            if event.type() == QEvent.Type.KeyPress and hasattr(event, "key") and event.key() == Qt.Key.Key_Escape:
                watched.clear()
                watched.hide()
                parent = watched.parent()
                if parent:
                    btn = parent.findChild(QPushButton, "table_search_btn")
                    if btn:
                        btn.show()
                return True

        return super().eventFilter(watched, event)

    def create_results_ui(self, tab_content):
        return ui.create_results_ui(self, tab_content)
