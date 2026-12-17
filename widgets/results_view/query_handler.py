import datetime
import html
import re

import sqlparse
from PySide6.QtCore import Qt, QSortFilterProxyModel
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QAbstractItemView, QFrame, QLabel, QLineEdit, QPushButton, QStackedWidget, QTextEdit, QWidget

from db.query_context import resolve_writable_table_context
from ui.messages_style import format_elapsed_time_hms
from widgets.results_view.dbms_output import append_dbms_output
from widgets.results_view.explain import ExplainVisualizer
from widgets.results_view.perf_metrics import perf_elapsed_ms, perf_record, perf_take, perf_now
from widgets.results_view.table_model import FastResultsProxyModel, ResultsTableModel
from widgets.results_view.value_state import (
    get_grid_null_text,
    get_grid_datetime_format,
    values_equal_for_editor,
)


DEFAULT_CHUNK_PROFILES = [
    {
        "max_rows": 2000,
        "initial_rows": 2000,
        "batch_rows": 2000,
    },
    {
        "max_rows": 20000,
        "initial_rows": 500,
        "batch_rows": 500,
    },
    {
        "max_rows": 100000,
        "initial_rows": 400,
        "batch_rows": 900,
    },
    {
        "max_rows": None,
        "initial_rows": 300,
        "batch_rows": 1200,
    },
]


def _extract_object_type(query_upper, fallback="Object"):
    """
    Helper to extract the object type (TABLE, VIEW, SEQUENCE, etc.) 
    from a SQL command.
    """
    if not query_upper:
        return fallback

    words = query_upper.split()
    if not words:
        return fallback

    keyword = words[0]
    # For common DDL commands, skip modifiers to find the object type
    if keyword in ["CREATE", "DROP", "ALTER", "TRUNCATE"]:
        idx = 1
        while idx < len(words):
            word = words[idx]
            # Handle MATERIALIZED VIEW as a compound object type
            if word == "MATERIALIZED" and idx + 1 < len(words) and words[idx + 1] == "VIEW":
                return "MATERIALIZED VIEW"
            # Skip common qualifiers
            if word in ["OR", "REPLACE", "TEMPORARY", "TEMP", "IF", "NOT", "EXISTS"]:
                idx += 1
                continue
            # Return the first word that isn't a qualifier
            return word
        return keyword # Fallback to the command itself

    return fallback


def _resolve_chunk_profile(total_rows, manager):
    override = getattr(manager, "result_chunk_profiles", None)
    profiles = override if isinstance(override, list) and override else DEFAULT_CHUNK_PROFILES

    for profile in profiles:
        max_rows = profile.get("max_rows")
        if max_rows is None or total_rows <= int(max_rows):
            initial_rows = int(profile.get("initial_rows", 500))
            batch_rows = int(profile.get("batch_rows", 500))
            if initial_rows <= 0:
                initial_rows = 1
            if batch_rows <= 0:
                batch_rows = 1
            return initial_rows, batch_rows

    return 500, 500


def _stop_chunk_loader(output_state):
    timer = output_state.get("chunk_loader")
    if timer:
        try:
            timer.stop()
            timer.deleteLater()
        except Exception:
            pass
    output_state["chunk_loader"] = None


def _header_suffix_for_spec(spec, is_table_editable=True):
    if spec.get("pk"):
        return " [PK]"
    if spec.get("fk"):
        return " [FK]"
    if is_table_editable and spec.get("read_only"):
        return " [RO]"
    if spec.get("nullable") is False:
        return " *"
    return ""


def _build_header_text(manager, column_name, spec, is_table_editable=True):
    suffix = _header_suffix_for_spec(spec, is_table_editable=is_table_editable)
    data_type = spec.get("data_type") or ""
    compact_dtype = compact_data_type_label(manager, data_type)
    if compact_dtype:
        return f"{column_name}{suffix}\n{compact_dtype}"
    return f"{column_name}{suffix}"


def _adjust_results_column_widths(table_view, min_width=80, max_width=500):
    """Auto-fit column widths so the full column header is always visible."""
    if not table_view or not table_view.model():
        return
    table_view.resizeColumnsToContents()
    header = table_view.horizontalHeader()
    col_count = table_view.model().columnCount()
    for col in range(col_count):
        header_hint = header.sectionSizeHint(col)
        current_w = table_view.columnWidth(col)
        min_allowed = max(header_hint + 16, min_width)
        desired_w = max(current_w + 12, min_allowed)
        if max_width and desired_w > max_width:
            desired_w = max(min_allowed, max_width)
        table_view.setColumnWidth(col, desired_w)


def _set_row_action_state(target_tab, is_enabled):
    manager = getattr(target_tab, "_results_manager", None)
    if manager:
        manager.sync_row_action_state(target_tab)
        return

    for object_name in ("add_row_btn", "save_row_btn", "delete_row_btn"):
        button = target_tab.findChild(QPushButton, object_name)
        if button:
            button.setEnabled(bool(is_enabled))


def toggle_table_search(manager):
    tab = manager.tab_widget.currentWidget()
    if not tab:
        return

    search_box = tab.findChild(QLineEdit, "table_search_box")
    search_btn = tab.findChild(QPushButton, "table_search_btn")

    if search_box:
        if search_box.isVisible():
            search_box.clear()
            search_box.hide()
            if search_btn:
                search_btn.show()
                search_btn.setFocus()
        else:
            if search_btn:
                search_btn.hide()
            search_box.show()
            search_box.setFocus()


def handle_query_result(
    manager,
    target_tab,
    conn_data,
    query,
    results,
    columns,
    column_specs,
    row_count,
    elapsed_time,
    is_select_query,
    output_mode="current",
    output_tab_index=None,
):
    render_start = perf_now()
    if target_tab in manager.tab_timers:
        manager.tab_timers[target_tab]["timer"].stop()
        manager.tab_timers[target_tab]["timeout_timer"].stop()
        del manager.tab_timers[target_tab]

    manager.main_window.worksheet_manager.save_query_to_history(conn_data, query, "Success", row_count, elapsed_time)

    # Push to Dashboard Logs tab (non-blocking, best-effort)
    try:
        dw = getattr(manager.main_window, "dashboard_widget", None)
        if dw is not None and conn_data:
            dw.log_query(conn_data, query, "Success", elapsed_time, row_count)
    except Exception:
        pass

    match_query = re.sub(r"--.*?\n|/\*.*?\*/", "", query, flags=re.DOTALL).strip().upper()
    first_word = match_query.split()[0] if match_query.split() else ""

    q_type_parsed = ""
    # Avoid passing massive queries (> 2000 chars) to sqlparse to prevent MAX_GROUPING_TOKENS errors and latency
    if len(query) <= 2000:
        try:
            parsed = sqlparse.parse(query)
            if parsed:
                for statement in parsed:
                    statement_type = statement.get_type().upper()
                    if statement_type != "UNKNOWN":
                        q_type_parsed = statement_type
                        break
        except Exception:
            q_type_parsed = ""

    if not q_type_parsed or q_type_parsed == "UNKNOWN":
        if match_query.startswith("WITH"):
            q_type_parsed = "SELECT"
        elif match_query.startswith("DO"):
            q_type_parsed = "DO"
        else:
            q_type_parsed = first_word

    q_type = q_type_parsed if q_type_parsed and q_type_parsed != "UNKNOWN" else first_word

    is_structural = q_type in ["CREATE", "DROP", "ALTER", "TRUNCATE", "GRANT", "REVOKE", "COMMENT", "RENAME"]
    is_select = q_type == "SELECT" or first_word in ("SELECT", "WITH")
    has_tabular_results = not is_structural and (is_select or (columns and len(columns) > 0))

    message_view = target_tab.findChild(QTextEdit, "message_view")
    tab_status_label = target_tab.findChild(QLabel, "tab_status_label")
    rows_info_label = target_tab.findChild(QLabel, "rows_info_label")

    results_stack = target_tab.findChild(QStackedWidget, "results_stacked_widget")
    results_info_bar = target_tab.findChild(QWidget, "resultsInfoBar")

    # Initialize defaults to prevent reference errors
    msg = ""
    tab_status = "Ready"

    query_upper = query.upper().strip()
    explain_json = conn_data.get("explain_json") if isinstance(conn_data, dict) else None
    is_explain_dispatch = (
        explain_json is not None
        or (isinstance(conn_data, dict) and conn_data.get("is_explain"))
        or query_upper.startswith("EXPLAIN (ANALYZE,")
        or (query_upper.startswith("EXPLAIN (") and "FORMAT JSON" in query_upper)
    )

    if is_explain_dispatch:
        try:
            json_data = explain_json if explain_json is not None else (results[0][0] if results and len(results) > 0 and len(results[0]) > 0 else None)
            if json_data:
                explain_visualizer = results_stack.findChild(ExplainVisualizer) if results_stack else None
                if explain_visualizer:
                    explain_visualizer.load_plan(json_data)

                manager.stop_spinner(target_tab, success=True, target_index=5)

                action_title = "Explain Analyze" if "ANALYZE" in query_upper else "Explain Plan"
                tab_status = f"{action_title} executed | Time: {elapsed_time:.2f} sec"
                timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                msg = f"[{timestamp}]  {action_title} executed successfully.\n\nTime: {elapsed_time:.2f} sec"

                if message_view:
                    message_view.setPlainText(msg)
                if tab_status_label:
                    tab_status_label.setText(tab_status)
                manager.status_message_label.setText("Ready")

                if results and columns:
                    manager._ensure_at_least_one_output_tab(target_tab)
                    table_view, _ = manager._ensure_result_table_for_tab(target_tab, output_tab_index)
                    if table_view:
                        out_state = table_view.property("output_state") or {}
                        out_state["column_names"] = list(columns)
                        out_state["column_specs"] = list(column_specs)
                        out_state["is_editable"] = False
                        out_state["readonly_reason"] = "Execution plans cannot be edited directly"
                        out_state["readonly_reason_code"] = "readonly"
                        null_text = get_grid_null_text(manager)
                        table_model = ResultsTableModel(
                            results,
                            list(columns),
                            is_table_editable=False,
                            null_text=null_text,
                            parent=table_view,
                        )
                        table_view.setModel(table_model)
                        table_view.setProperty("output_state", out_state)
                        _adjust_results_column_widths(table_view)

                if target_tab in manager.running_queries:
                    del manager.running_queries[target_tab]
                ws_mgr = getattr(getattr(manager, "main_window", None), "worksheet_manager", None)
                if ws_mgr and hasattr(ws_mgr, "running_queries") and target_tab in ws_mgr.running_queries:
                    del ws_mgr.running_queries[target_tab]
                if not manager.running_queries and hasattr(manager, "cancel_action") and manager.cancel_action:
                    manager.cancel_action.setEnabled(False)
                perf_record(manager, "result_render_ms", perf_elapsed_ms(render_start))
                execute_start = perf_take(manager, "query_execute_start")
                perf_record(manager, "query_execute_to_render_ms", perf_elapsed_ms(execute_start))
                return
        except Exception as e:
            print(f"Error parsing explain result: {e}")

    if has_tabular_results:
        final_tab_index = 0
        manager._ensure_at_least_one_output_tab(target_tab)
        if output_mode == "new" and output_tab_index is None:
            output_tab_index = manager.add_output_tab_with_table_name(target_tab, query=query, activate=True)

        if output_tab_index is not None:
            output_tabs = manager._get_output_tabs_widget(target_tab)
            if output_tabs and 0 <= output_tab_index < output_tabs.count():
                output_tabs.setCurrentIndex(output_tab_index)

        table_view, resolved_output_index = manager._ensure_result_table_for_tab(target_tab, output_tab_index)
        if not table_view:
            if message_view:
                message_view.append("Error rendering query result:\n\nOutput table container is unavailable.")
            if tab_status_label:
                tab_status_label.setText("Error rendering query result")
            manager.stop_spinner(target_tab, success=False)
            return

        output_state = table_view.property("output_state") or {}
        _stop_chunk_loader(output_state)
        output_state["conn_data"] = dict(conn_data) if isinstance(conn_data, dict) else {}
        output_state["query"] = query
        output_state["column_names"] = list(columns)
        output_state["column_specs"] = list(column_specs)
        output_state["modified_coords"] = set()
        output_state["new_row_index"] = None

        table_context = resolve_writable_table_context(query)
        output_state["table_name"] = None
        output_state["qualified_table_name"] = None
        output_state["real_table_name"] = None
        output_state["schema_name"] = None
        output_state["is_editable"] = False
        output_state["readonly_reason"] = None
        output_state["readonly_reason_code"] = None

        table_writability = (conn_data or {}).get("table_writability") if isinstance(conn_data, dict) else None

        if table_context and (table_writability is None or table_writability.get("is_writable", True)):
            output_state["table_name"] = table_context["table_name"]
            output_state["qualified_table_name"] = table_context["qualified_table_name"]
            output_state["real_table_name"] = table_context["real_table_name"]
            output_state["schema_name"] = table_context["schema_name"]
            output_state["is_editable"] = True
        else:
            output_state["is_editable"] = False
            if table_writability:
                output_state["readonly_reason"] = table_writability.get("reason")
                output_state["readonly_reason_code"] = table_writability.get("reason_code")
            elif not table_context:
                output_state["readonly_reason"] = "Complex queries with JOINs, CTEs, or functions cannot be edited directly"
                output_state["readonly_reason_code"] = "complex_query"
            else:
                output_state["readonly_reason"] = "This table or object cannot be edited directly"
                output_state["readonly_reason_code"] = "readonly"
            if table_context:
                output_state["table_name"] = table_context["table_name"]
                output_state["qualified_table_name"] = table_context["qualified_table_name"]
                output_state["real_table_name"] = table_context["real_table_name"]
                output_state["schema_name"] = table_context["schema_name"]

        current_offset = getattr(target_tab, "current_offset", 0)
        if rows_info_label:
            if row_count > 0:
                start_row = current_offset + 1
                end_row = current_offset + row_count
                rows_info_label.setText(f"Showing rows {start_row} - {end_row}")
            else:
                rows_info_label.setText("No rows returned")

        page_label = target_tab.findChild(QLabel, "page_label")
        if page_label:
            manager.update_page_label(target_tab, row_count)

        pk_indices = [idx for idx, spec in enumerate(column_specs) if spec.get("pk")]
        if not pk_indices and columns and any(x in columns[0].lower() for x in ["id", "uuid", "pk"]):
            pk_indices.append(0)

        is_table_editable = bool(output_state.get("is_editable"))
        headers = [
            _build_header_text(
                manager,
                str(col_name),
                column_specs[col_idx] if col_idx < len(column_specs) else {},
                is_table_editable=is_table_editable,
            )
            for col_idx, col_name in enumerate(columns)
        ]

        total_rows = len(results)
        null_text = get_grid_null_text(manager)
        dt_format = get_grid_datetime_format(manager)
        profile_initial_rows, profile_batch_rows = _resolve_chunk_profile(total_rows, manager)
        model = ResultsTableModel(
            results,
            list(columns),
            headers=headers,
            pk_indices=pk_indices,
            column_specs=column_specs,
            is_table_editable=is_table_editable,
            null_text=null_text,
            dt_format=dt_format,
            initial_visible_rows=profile_initial_rows,
            fetch_batch_size=profile_batch_rows,
            parent=table_view,
        )

        proxy_model = output_state.get("cached_proxy_model")
        if not isinstance(proxy_model, FastResultsProxyModel):
            proxy_model = FastResultsProxyModel(table_view)
            proxy_model.setFilterCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
            proxy_model.setFilterKeyColumn(-1)
            output_state["cached_proxy_model"] = proxy_model

        old_source = proxy_model.sourceModel()
        proxy_model.setSourceModel(model)
        if old_source is not None and old_source is not model:
            if hasattr(old_source, "release_data"):
                try:
                    old_source.release_data()
                except Exception:
                    pass
            try:
                old_source.setParent(None)
                old_source.deleteLater()
            except Exception:
                pass
        table_view.setModel(proxy_model)
        _adjust_results_column_widths(table_view)
        manager.attach_selection_summary_listener(table_view, target_tab)
        # Double-click opens Cell Value Inspector; in-cell editing is triggered via F2/Enter.
        table_view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        search_box = target_tab.findChild(QLineEdit, "table_search_box")
        if search_box and search_box.text():
            proxy_model.setFilterFixedString(search_box.text())

        table_view.setProperty("output_state", output_state)
        manager.sync_row_action_state(target_tab)

        output_container = table_view.parentWidget()
        banner = output_container.findChild(QFrame, "readonly_banner") if output_container else None
        if banner:
            if not output_state["is_editable"] and output_state.get("readonly_reason"):
                label = banner.findChild(QLabel, "readonly_banner_label")
                if label:
                    label.setText(f"Read-Only: {output_state['readonly_reason']}. Editing is disabled.")
                banner.show()
            else:
                banner.hide()
        current_output_index = output_tab_index
        if current_output_index is None:
            current_output_index = resolved_output_index
        manager._set_output_tab_title(target_tab, current_output_index, query)

        timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        msg = f"[{timestamp}]  Query executed successfully.\n\nTotal rows: {row_count}\nTime: {elapsed_time:.2f} sec"
        tab_status = f"Query executed successfully | Total rows: {row_count} | Time: {elapsed_time:.2f} sec"

        model.cell_edited.connect(lambda r, c: manager.handle_cell_edit((r, c), target_tab, table_view))
        perf_record(manager, "result_full_render_ms", perf_elapsed_ms(render_start))

        if results_info_bar:
            results_info_bar.show()
    else:
        final_tab_index = 1
        should_refresh_tree = False

        def format_time_pgadmin(s):
            ms = s * 1000
            return f"{int(ms)} msec" if ms < 1000 else f"{s:.2f} sec"

        time_str = format_time_pgadmin(elapsed_time)

        if q_type.startswith("INSERT"):
            status_text = f"INSERTED 0 {row_count}"
            msg = f"{status_text}\n\nQuery returned successfully in {time_str}."
            tab_status = f"{status_text} | Time: {time_str}"
        elif q_type.startswith("UPDATE"):
            status_text = f"UPDATED {row_count}"
            msg = f"{status_text}\n\nQuery returned successfully in {time_str}."
            tab_status = f"{status_text} | Time: {time_str}"
        elif q_type.startswith("DELETE"):
            status_text = f"DELETED {row_count}"
            msg = f"{status_text}\n\nQuery returned successfully in {time_str}."
            tab_status = f"{status_text} | Time: {time_str}"
        elif q_type.startswith("CREATE"):
            obj_type = _extract_object_type(match_query, "Object")
            status_text = f"CREATED {obj_type.upper()}"
            msg = f"{status_text}\n\nQuery returned successfully in {time_str}."
            tab_status = f"{status_text} | Time: {time_str}"
            should_refresh_tree = True
        elif q_type.startswith("DROP"):
            obj_type = _extract_object_type(match_query, "Object")
            status_text = f"DROPED {obj_type.upper()}"
            msg = f"{status_text}\n\nQuery returned successfully in {time_str}."
            tab_status = f"{status_text} | Time: {time_str}"
            should_refresh_tree = True
        elif q_type.startswith("ALTER"):
            obj_type = _extract_object_type(match_query, "Object")
            status_text = f"ALTERED {obj_type.upper()}"
            msg = f"{status_text}\n\nQuery returned successfully in {time_str}."
            tab_status = f"{status_text} | Time: {time_str}"
            should_refresh_tree = True
        elif q_type.startswith("TRUNCATE"):
            obj_type = _extract_object_type(match_query, "TABLE")
            status_text = f"TRUNCATED {obj_type.upper()}"
            msg = f"{status_text}\n\nQuery returned successfully in {time_str}."
            tab_status = f"{status_text} | Time: {time_str}"
        elif first_word in ("BEGIN", "DECLARE", "CALL", "EXEC", "EXECUTE", "DO") or q_type in ("BEGIN", "DECLARE", "CALL", "EXEC", "EXECUTE", "DO"):
            is_pg_do = first_word == "DO" or q_type == "DO"
            status_text = "PL/PGSQL BLOCK COMPLETED" if is_pg_do else "PL/SQL BLOCK COMPLETED"
            msg = f"{status_text.title()} successfully in {time_str}."
            tab_status = f"{status_text} | Time: {time_str}"
            final_tab_index = 1
        else:
            msg = f"{q_type}\n\nQuery returned successfully in {time_str}."
            tab_status = f"Rows affected: {row_count} | Time: {time_str}"

        enable_dbms = bool(conn_data.get("enable_dbms_output", True)) if isinstance(conn_data, dict) else True
        if hasattr(target_tab, "_dbms_enabled") and not target_tab._dbms_enabled:
            enable_dbms = False

        dbms_output = conn_data.get("dbms_output") if isinstance(conn_data, dict) else None
        if enable_dbms and dbms_output:
            append_dbms_output(target_tab, dbms_output)
            tab_status = f"PL/SQL executed | Time: {time_str}"
            final_tab_index = 7

        if should_refresh_tree:
            manager.main_window.refresh_object_explorer()

        if results_info_bar:
            results_info_bar.hide()

    enable_dbms = bool(conn_data.get("enable_dbms_output", True)) if isinstance(conn_data, dict) else True
    if hasattr(target_tab, "_dbms_enabled") and not target_tab._dbms_enabled:
        enable_dbms = False

    dbms_output = conn_data.get("dbms_output") if isinstance(conn_data, dict) else None
    if is_select_query and enable_dbms and dbms_output:
        append_dbms_output(target_tab, dbms_output)

    compiler_errors = conn_data.get("compiler_errors") if isinstance(conn_data, dict) else None
    if message_view:
        if compiler_errors:
            err_lines = [
                "<div style='font-family: Consolas, Courier New, monospace; font-size: 10pt; line-height: 1.6;'>",
                f"<span style='color: #dc2626; font-weight: bold;'>Oracle Compilation Warnings / Errors ({len(compiler_errors)}):</span><br><br>",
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
            message_view.setHtml("".join(err_lines))
            final_tab_index = 1
            tab_status = f"Compilation errors: {len(compiler_errors)}"
        elif is_select_query:
            row_str = "1 row" if row_count == 1 else f"{row_count} rows"
            time_hms = format_elapsed_time_hms(elapsed_time)
            message_view.setPlainText(f"Query executed successfully. {row_str} returned in {time_hms}.")
        else:
            message_view.setPlainText(msg)

        pg_notices = conn_data.get("pg_notices") if isinstance(conn_data, dict) else None
        if pg_notices:
            notices_text = "".join(pg_notices).rstrip()
            if notices_text:
                message_view.setPlainText(notices_text)
        sb = message_view.verticalScrollBar()
        sb.setValue(sb.minimum())

    if tab_status_label:
        tab_status_label.setText(tab_status)

    manager.status_message_label.setText("Ready")
    manager.stop_spinner(target_tab, success=True, target_index=final_tab_index)
    perf_record(manager, "result_render_ms", perf_elapsed_ms(render_start))
    execute_start = perf_take(manager, "query_execute_start")
    perf_record(manager, "query_execute_to_render_ms", perf_elapsed_ms(execute_start))

    if target_tab in manager.running_queries:
        del manager.running_queries[target_tab]
    ws_mgr = getattr(getattr(manager, "main_window", None), "worksheet_manager", None)
    if ws_mgr and hasattr(ws_mgr, "running_queries") and target_tab in ws_mgr.running_queries:
        del ws_mgr.running_queries[target_tab]
    if not manager.running_queries and hasattr(manager, "cancel_action") and manager.cancel_action:
        manager.cancel_action.setEnabled(False)


def handle_cell_edit(manager, item_or_coord, tab, table_view=None):
    if table_view is None:
        table_view = manager._get_result_table_for_tab(tab)
    if not table_view:
        return

    if isinstance(item_or_coord, tuple) and len(item_or_coord) == 2:
        row, col = item_or_coord
        proxy_or_model = table_view.model()
        source_model = (
            proxy_or_model.sourceModel()
            if isinstance(proxy_or_model, QSortFilterProxyModel)
            else proxy_or_model
        )
        if not source_model:
            return
        idx = source_model.index(row, col)
        edit_data = idx.data(Qt.ItemDataRole.UserRole)
        new_val = idx.data(Qt.ItemDataRole.EditRole)
    else:
        item = item_or_coord
        edit_data = item.data(Qt.ItemDataRole.UserRole)
        new_val = item.data(Qt.ItemDataRole.EditRole)
        row, col = item.row(), item.column()
        source_model = None
        idx = None

    if not edit_data:
        return

    orig_val = edit_data.get("orig_val")
    new_val = "" if new_val is None else str(new_val)

    output_state = table_view.property("output_state") or {}
    modified_coords = output_state.get("modified_coords")
    if modified_coords is None:
        modified_coords = set()
        output_state["modified_coords"] = modified_coords

    val_changed = not values_equal_for_editor(orig_val, new_val)

    if val_changed:
        if idx is not None and source_model is not None:
            source_model.setData(idx, QColor("#FFFDD0"), Qt.ItemDataRole.BackgroundRole)
        else:
            item_or_coord.setBackground(QColor("#FFFDD0"))
        modified_coords.add((row, col))
        manager.status.showMessage("Cell modified")
    else:
        if idx is not None and source_model is not None:
            source_model.setData(idx, QColor(Qt.GlobalColor.white), Qt.ItemDataRole.BackgroundRole)
        else:
            item_or_coord.setBackground(QColor(Qt.GlobalColor.white))
        if (row, col) in modified_coords:
            modified_coords.remove((row, col))

    table_view.setProperty("output_state", output_state)
    manager.sync_row_action_state(tab)


def compact_data_type_label(manager, data_type):
    text = str(data_type or "").strip()
    if not text:
        return ""

    compact = re.sub(r"\s+", " ", text.lower())
    replacements = [
        ("character varying", "varchar"),
        ("varying character", "varchar"),
        ("timestamp without time zone", "timestamp"),
        ("timestamp with time zone", "timestamptz"),
        ("time without time zone", "time"),
        ("time with time zone", "timetz"),
        ("double precision", "float8"),
        ("smallint", "int2"),
        ("int4", "integer"),
        ("bigint", "int8"),
        ("boolean", "bool"),
        ("character", "char"),
    ]

    for source, target in replacements:
        compact = compact.replace(source, target)

    if len(compact) > 20:
        compact = f"{compact[:19]}…"

    return compact


def handle_results_double_click(manager, table_view, index, tab_content=None):
    """Handle double click on result table by opening the Cell Value Inspector."""
    if not index or not index.isValid():
        return
    if table_view and hasattr(table_view, "setCurrentIndex"):
        table_view.setCurrentIndex(index)
    if manager and hasattr(manager, "open_cell_value_viewer"):
        manager.open_cell_value_viewer(table_view)
