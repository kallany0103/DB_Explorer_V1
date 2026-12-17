import html
import re
import time

from PySide6.QtWidgets import (
    QMessageBox, QLabel, QWidget
)
from ui.icons import AppIcons, get_icon


from widgets.worksheet.query.query_feedback import (
    append_error_message,
    set_global_status,
    set_tab_status,
)
from widgets.worksheet.query.query_dispatch import dispatch_query
from widgets.worksheet.query.query_explain import build_explain_sql, validate_explain_connection
from widgets.worksheet.query.query_preparation import (
    apply_select_pagination,
    extract_identifier_under_cursor,
    extract_query_under_cursor,
    get_query_editor,
    get_tab_connection_data,
    resolve_output_tab_index,
    resolve_query_context,
)
from widgets.worksheet.query.query_runtime import (
    clear_query_runtime,
    clear_query_timers,
    clear_running_query,
)
from widgets.worksheet.query.query_termination import finalize_terminated_query
from widgets.worksheet.query.query_view_state import show_error_view
from widgets.results_view.dbms_output import append_dbms_output
from widgets.results_view.perf_metrics import perf_elapsed_ms, perf_mark, perf_now, perf_record
from workers import RunnableQuery, QuerySignals
from workers.signals import retain_worker_signals


def start_query_worker(manager, current_tab, conn_data, query, output_mode="current", output_tab_index=None):
    signals = QuerySignals()
    signals._target_tab = current_tab
    signals._output_mode = output_mode
    signals._output_tab_index = output_tab_index
    signals._perf_dispatch_start = perf_now()

    runnable = RunnableQuery(conn_data, query, signals)
    signals.finished.connect(manager._on_query_finished_signal)
    signals.error.connect(manager._on_query_error_signal)
    if hasattr(signals, "dbms_chunk"):
        def _on_dbms_chunk(chunk, tab=current_tab, sig=signals):
            if _is_stale_query_signal(manager, sig, tab):
                return
            try:
                append_dbms_output(tab, chunk)
            except RuntimeError:
                pass

        signals.dbms_chunk.connect(_on_dbms_chunk)
    retain_worker_signals(current_tab, signals)
    return runnable


def _is_stale_query_signal(manager, signals, target_tab):
    if target_tab is None:
        return True

    signal_runnable = getattr(signals, "_runnable_ref", None)
    if signal_runnable is not None:
        active_runnable = manager.running_queries.get(target_tab)
        if active_runnable is not signal_runnable:
            return True

    signal_operation_id = getattr(signals, "_operation_id", None)
    if signal_operation_id:
        timer_state = manager.tab_timers.get(target_tab)
        if not timer_state:
            return True
        if timer_state.get("operation_id") != signal_operation_id:
            return True

    return False


def on_query_finished_signal(manager, conn_data, query, results, columns, column_specs, row_count, elapsed_time, is_select_query):
    signals = manager.sender()
    target_tab = getattr(signals, "_target_tab", manager.tab_widget.currentWidget())
    if _is_stale_query_signal(manager, signals, target_tab):
        return

    clear_query_runtime(manager, target_tab, stop_timeout=True)

    dispatch_start = getattr(signals, "_perf_dispatch_start", None)
    perf_record(manager, "query_dispatch_to_finish_ms", perf_elapsed_ms(dispatch_start))
    output_mode = getattr(signals, "_output_mode", "current")
    output_tab_index = getattr(signals, "_output_tab_index", None)
    manager.handle_query_result(
        target_tab,
        output_mode,
        output_tab_index,
        conn_data,
        query,
        results,
        columns,
        column_specs,
        row_count,
        elapsed_time,
        is_select_query,
    )


def on_query_error_signal(manager, conn_data, query, row_count, elapsed_time, error_message):
    signals = manager.sender()
    target_tab = getattr(signals, "_target_tab", manager.tab_widget.currentWidget())
    if _is_stale_query_signal(manager, signals, target_tab):
        return

    output_tab_index = getattr(signals, "_output_tab_index", None)
    manager.handle_query_error(target_tab, output_tab_index, conn_data, query, row_count, elapsed_time, error_message)

def explain_plan_query(manager):
    current_tab = manager.tab_widget.currentWidget()
    if not current_tab:
        return

    query_editor = get_query_editor(current_tab)
    conn_data = get_tab_connection_data(current_tab)

    connection_error = validate_explain_connection(conn_data, analyze=False)
    if connection_error:
        manager.show_info(connection_error)
        return

    selected_query = extract_query_under_cursor(query_editor)
    if not selected_query:
        manager.show_info("Please select a query to explain.")
        return

    explain_sql, explain_error = build_explain_sql(selected_query, analyze=False, conn_data=conn_data)
    if explain_error:
        manager.show_info(explain_error)
        return

    dispatch_query(
        manager,
        current_tab,
        conn_data,
        explain_sql,
        "Executing Explain Plan",
        start_query_worker,
        output_mode="current",
        output_tab_index=None,
    )


def explain_query(manager):
    current_tab = manager.tab_widget.currentWidget()
    if not current_tab:
        return

    query_editor = get_query_editor(current_tab)
    conn_data = get_tab_connection_data(current_tab)

    connection_error = validate_explain_connection(conn_data, analyze=True)
    if connection_error:
        manager.show_info(connection_error)
        return

    selected_query = extract_query_under_cursor(query_editor)
    if not selected_query:
        manager.show_info("Please select a query to explain.")
        return

    explain_sql, explain_error = build_explain_sql(selected_query, analyze=True, conn_data=conn_data)
    if explain_error:
        manager.show_info(explain_error)
        return

    dispatch_query(
        manager,
        current_tab,
        conn_data,
        explain_sql,
        "Executing Explain Analyze",
        start_query_worker,
        output_mode="current",
        output_tab_index=None,
    )


def describe_query(manager):
    """
    Toad for Oracle: 'Describe (Parse) Select Query' (Shift+F4).
    Parses the active SELECT statement or selection without executing/fetching rows.
    """
    current_tab = manager.tab_widget.currentWidget()
    if not current_tab:
        manager.show_info("Please open a worksheet tab with a database connection to describe a query.")
        return

    query_editor = get_query_editor(current_tab)
    conn_data = get_tab_connection_data(current_tab)

    if not conn_data:
        manager.show_info("Please select a database connection for the current worksheet.")
        return

    from db.object_describe import _detect_db_code
    code = _detect_db_code(conn_data) if isinstance(conn_data, dict) else ""
    if not (code in ("ORACLE", "ORACLE_DB", "ORACLE_FA", "POSTGRES", "POSTGRESQL", "SQLITE") or (
        "ORACLE" in code or "POSTGRES" in code or "SQLITE" in code
    )):
        manager.show_info("Describe is only supported for PostgreSQL, Oracle, and SQLite databases.")
        return

    from db.query_describe import resolve_describe_query

    clean_query = ""
    object_name = None
    resolve_error = None

    # 1. If text is explicitly highlighted/selected, prioritize the selection
    cursor = query_editor.textCursor() if query_editor else None
    if cursor and cursor.hasSelection():
        selected_text = cursor.selectedText().replace('\u2029', '\n').strip()
        if selected_text:
            try:
                clean_query, object_name = resolve_describe_query(selected_text)
            except ValueError as val_err:
                manager.show_info(str(val_err))
                return

    # 2. If no selection, check query under cursor
    if not clean_query:
        selected_query = extract_query_under_cursor(query_editor) if query_editor else ""
        if selected_query and selected_query.strip():
            try:
                clean_query, object_name = resolve_describe_query(selected_query)
            except ValueError as val_err:
                resolve_error = str(val_err)

    if not clean_query:
        msg = resolve_error or "Please place the cursor in or select a SELECT query to describe."
        manager.show_info(msg)
        return

    from dialogs.tools.query_describe_dialog import QueryDescribeDialog
    dlg = QueryDescribeDialog(parent=manager.main_window, conn_data=conn_data, query=clean_query, object_name=object_name)
    dlg.exec()


RESERVED_SQL_KEYWORDS = {
    "SELECT", "FROM", "WHERE", "INSERT", "INTO", "UPDATE", "DELETE",
    "JOIN", "INNER", "LEFT", "RIGHT", "FULL", "OUTER", "CROSS", "ON",
    "GROUP", "BY", "ORDER", "HAVING", "LIMIT", "OFFSET", "UNION", "ALL",
    "SET", "VALUES", "AS", "AND", "OR", "NOT", "IN", "IS", "NULL",
    "CASE", "WHEN", "THEN", "ELSE", "END", "DISTINCT", "EXISTS", "BETWEEN",
    "CREATE", "ALTER", "DROP", "TABLE", "VIEW", "SCHEMA", "DATABASE", "INDEX",
}


def describe_object(manager, target: str = None, conn_data: dict = None):
    """
    Toad for Oracle: 'Describe' (F4).
    Describes database tables, views, and schemas.
    """
    current_tab = manager.tab_widget.currentWidget()

    # 1. Resolve connection data
    if not conn_data:
        if current_tab:
            conn_data = get_tab_connection_data(current_tab)
        if not conn_data:
            conn_mgr = getattr(manager.main_window, "connection_manager", None)
            if conn_mgr and hasattr(conn_mgr, "_get_selected_schema_item_data"):
                item_data = conn_mgr._get_selected_schema_item_data()
                if item_data:
                    conn_data = item_data.get("conn_data") or item_data.get("connection") or item_data

    if not conn_data:
        manager.show_info("Please select a database connection to describe an object.")
        return

    from db.object_describe import _detect_db_code
    code = _detect_db_code(conn_data) if isinstance(conn_data, dict) else ""
    if not (code in ("ORACLE", "ORACLE_DB", "ORACLE_FA", "POSTGRES", "POSTGRESQL", "SQLITE") or (
        "ORACLE" in code or "POSTGRES" in code or "SQLITE" in code
    )):
        manager.show_info("Describe is only supported for PostgreSQL, Oracle, and SQLite databases.")
        return

    query_editor = get_query_editor(current_tab) if current_tab else None
    resolved_target = (target or "").strip()

    # 2. If target not provided, resolve from editor selection or cursor
    if not resolved_target and query_editor:
        cursor = query_editor.textCursor()
        if cursor and cursor.hasSelection():
            sel = cursor.selectedText().replace('\u2029', '\n').strip()
            # If selection is a single token / name without newlines
            if sel and "\n" not in sel and len(sel) < 128:
                resolved_target = sel

        if not resolved_target:
            ident = extract_identifier_under_cursor(query_editor)
            if ident and ident.upper() not in RESERVED_SQL_KEYWORDS:
                resolved_target = ident

    # 3. If still empty, prompt the user with modern DescribePromptDialog
    if not resolved_target:
        from dialogs.tools.describe_prompt_dialog import DescribePromptDialog
        text, ok = DescribePromptDialog.get_target(manager.main_window)
        if ok and text and text.strip():
            resolved_target = text.strip()
        else:
            return

    # Normalize partially selected or malformed quotes (e.g. Emam"."credential)
    from db.object_describe import parse_object_identifier
    from_match = re.search(r'\bFROM\s+(["`]?[\w]+["`]?\.?["`]?[\w]+["`]?)', resolved_target, re.IGNORECASE)
    if from_match:
        resolved_target = from_match.group(1).replace('"', '').replace('`', '')
    s_hint, o_name = parse_object_identifier(resolved_target)
    if s_hint and o_name:
        resolved_target = f'"{s_hint}"."{o_name}"'
    elif o_name:
        resolved_target = o_name

    from dialogs.tools.object_describe_dialog import ObjectDescribeDialog
    dlg = ObjectDescribeDialog(parent=manager.main_window, conn_data=conn_data, target=resolved_target)
    dlg.exec()


def quick_describe(manager, target: str = None, conn_data: dict = None):
    """
    Toad for Oracle: 'Quick Describe' (Ctrl+D).
    Lightweight, fast describe window for database objects with instant editor insertion.
    """
    current_tab = manager.tab_widget.currentWidget()

    # 1. Resolve connection data
    if not conn_data:
        if current_tab:
            conn_data = get_tab_connection_data(current_tab)
        if not conn_data:
            conn_mgr = getattr(manager.main_window, "connection_manager", None)
            if conn_mgr and hasattr(conn_mgr, "_get_selected_schema_item_data"):
                item_data = conn_mgr._get_selected_schema_item_data()
                if item_data:
                    conn_data = item_data.get("conn_data") or item_data.get("connection") or item_data

    if not conn_data:
        manager.show_info("Please select a database connection to describe an object.")
        return

    from db.object_describe import _detect_db_code
    code = _detect_db_code(conn_data) if isinstance(conn_data, dict) else ""
    if not (code in ("ORACLE", "ORACLE_DB", "ORACLE_FA", "POSTGRES", "POSTGRESQL", "SQLITE") or (
        "ORACLE" in code or "POSTGRES" in code or "SQLITE" in code
    )):
        manager.show_info("Quick Describe is only supported for PostgreSQL, Oracle, and SQLite databases.")
        return

    # 2. If target not provided, resolve from editor selection or cursor
    resolved_target = (target or "").strip()
    query_editor = get_query_editor(current_tab) if current_tab else None
    if not resolved_target and query_editor:
        cursor = query_editor.textCursor()
        if cursor and cursor.hasSelection():
            sel = cursor.selectedText().replace('\u2029', '\n').strip()
            if sel and "\n" not in sel and len(sel) < 128:
                resolved_target = sel

        if not resolved_target:
            ident = extract_identifier_under_cursor(query_editor)
            if ident and ident.upper() not in RESERVED_SQL_KEYWORDS:
                resolved_target = ident

    # Normalize partially selected or malformed quotes
    if resolved_target:
        from db.object_describe import parse_object_identifier
        s_hint, o_name = parse_object_identifier(resolved_target)
        if s_hint and o_name:
            resolved_target = f'"{s_hint}"."{o_name}"'
        elif o_name:
            resolved_target = o_name

    from dialogs.tools.quick_describe_dialog import QuickDescribeDialog
    dlg = QuickDescribeDialog(
        parent=manager.main_window,
        conn_data=conn_data,
        target=resolved_target,
        worksheet_manager=manager,
    )
    dlg.exec()


def execute_query(manager, conn_data=None, query=None, output_mode="current", preserve_pagination=False):
    current_tab = manager.tab_widget.currentWidget()
    if not current_tab:
        return

    results_mgr = getattr(manager.main_window, "results_manager", None)
    if results_mgr and hasattr(results_mgr, "check_unsaved_changes_before_action"):
        if not results_mgr.check_unsaved_changes_before_action(current_tab, "running the query"):
            return

    conn_data, query = resolve_query_context(current_tab, conn_data, query)
    if isinstance(conn_data, dict):
        conn_data = dict(conn_data)
        is_dbms_enabled = getattr(current_tab, "_dbms_enabled", None)
        if is_dbms_enabled is None:
            is_dbms_enabled = manager.tab_dbms_output.get(current_tab, True)
        conn_data["enable_dbms_output"] = is_dbms_enabled
        conn_data["dbms_buffer_size"] = getattr(current_tab, "_dbms_buffer_size", None)
        code = str(conn_data.get("code") or conn_data.get("db_type") or "").upper()
        if code == "SERVICENOW":
            sn_display = getattr(current_tab, "_sn_display_values", None)
            if sn_display is not None:
                conn_data["resolve_display_values"] = bool(sn_display)

    if not query or not query.strip():
        manager.show_info("Please enter a valid query.")
        return

    query = apply_select_pagination(query, current_tab, preserve_pagination=preserve_pagination)
    perf_mark(manager, "query_execute_start")

    output_tab_index = resolve_output_tab_index(manager, current_tab, output_mode=output_mode)

    # Update status icon to 'Executing' (Hourglass)
    status_icon = current_tab.findChild(QLabel, "conn_status_icon")
    if status_icon:
        status_icon.setPixmap(get_icon(AppIcons.EXECUTING).pixmap(16, 16))


    dispatch_query(
        manager,
        current_tab,
        conn_data,
        query,
        "Executing query",
        start_query_worker,
        output_mode=output_mode,
        output_tab_index=output_tab_index,
    )

def update_timer_label(manager, label, tab):
    if not label or tab not in manager.tab_timers:
        return
    elapsed = time.time() - manager.tab_timers[tab]["start_time"]
    label.setText(f"Running {elapsed:.1f} sec")


def show_error_popup(error_text, parent=None):
    msg_box = QMessageBox(parent)
    msg_box.setWindowTitle("Query Error")
    msg_box.setIcon(QMessageBox.Icon.Critical)
    msg_box.setText("Query execution failed")
    msg_box.setInformativeText(error_text)
    msg_box.setStandardButtons(QMessageBox.StandardButton.Ok)
    msg_box.exec()


def handle_query_error(manager, current_tab, output_tab_index, conn_data, query, row_count, elapsed_time, error_message):
    clear_query_timers(manager, current_tab, stop_timeout=True)

    manager.save_query_to_history(conn_data, query, "Failure", row_count, elapsed_time)

    # Push to Dashboard Logs tab (non-blocking, best-effort)
    try:
        dw = getattr(manager.main_window, "dashboard_widget", None)
        if dw is not None and conn_data:
            dw.log_query(conn_data, query, "Failure", elapsed_time, row_count)
    except Exception:
        pass

    set_tab_status(current_tab, "")
    enable_dbms = conn_data.get("enable_dbms_output", True) if isinstance(conn_data, dict) else True
    if hasattr(current_tab, "_dbms_enabled") and not current_tab._dbms_enabled:
        enable_dbms = False
    dbms_output = conn_data.get("dbms_output") if isinstance(conn_data, dict) else None
    if enable_dbms and dbms_output:
        append_dbms_output(current_tab, dbms_output)
    append_error_message(current_tab, error_message)

    compiler_errors = conn_data.get("compiler_errors") if isinstance(conn_data, dict) else None
    if compiler_errors:
        err_lines = [
            "<div style='font-family: Consolas, Courier New, monospace; font-size: 10pt; line-height: 1.6;'>",
            f"<span style='color: #dc2626; font-weight: bold;'>Oracle Compilation Errors ({len(compiler_errors)}):</span><br><br>",
        ]
        for err in compiler_errors:
            err_line = err.get("line", 1)
            err_pos = err.get("position", 1)
            err_text = html.escape(err.get("text", ""))
            name = html.escape(err.get("name", ""))
            type_ = html.escape(err.get("type", ""))
            prefix = f"{type_} {name} — " if name else ""
            err_lines.append(
                f"&nbsp;&nbsp;• <a href='jump:{err_line}:{err_pos}' style='color: #2563eb; text-decoration: underline; font-weight: 600;'>"
                f"Line {err_line}, Column {err_pos}</a>: {prefix}<span style='color: #b91c1c;'>{err_text}</span><br>"
            )
        err_lines.append(
            "<br><span style='color: #64748b; font-size: 8.5pt;'>Tip: Click any line number above to jump directly to the code in your editor.</span></div>"
        )
        msg_view = current_tab.findChild(QWidget, "message_view")
        if msg_view and hasattr(msg_view, "setHtml"):
            msg_view.setHtml("".join(err_lines))

    show_error_view(current_tab)

    set_global_status(manager, "Error occurred")
    manager.results_manager.stop_spinner(current_tab, success=False)

    clear_running_query(manager, current_tab)
    show_error_popup(error_message, parent=current_tab)
    manager._refresh_editor_layout_for_tab(current_tab)


def handle_query_timeout(manager, tab, runnable):
    if manager.running_queries.get(tab) is runnable:
        runnable.cancel()
        error_message = f"Error: Query Timed Out after {manager.QUERY_TIMEOUT / 1000} seconds."
        finalize_terminated_query(
            manager,
            tab,
            message_text=error_message,
            global_status_text="Error occurred",
            stop_timeout=True,
            warning_title="Query Timeout",
            warning_text=f"The query was stopped as it exceeded {manager.QUERY_TIMEOUT / 1000}s.",
        )


def cancel_current_query(manager):
    current_tab = manager.tab_widget.currentWidget()
    runnable = manager.running_queries.get(current_tab)
    if runnable:
        runnable.cancel()
        cancel_message = "Query cancelled by user."
        finalize_terminated_query(
            manager,
            current_tab,
            message_text=cancel_message,
            global_status_text="Query Cancelled",
            stop_timeout=True,
        )
