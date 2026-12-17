from PySide6.QtCore import QSortFilterProxyModel
from PySide6.QtWidgets import QApplication, QTableView, QTextEdit

from utils.export_utils import extract_model_headers
from widgets.results_view.table_model import ResultsTableModel
from widgets.results_view.value_state import display_cell_text


def copy_current_result_table(manager):
    tab = manager.tab_widget.currentWidget()
    if not tab:
        return

    table_view = manager._get_result_table_for_tab(tab)
    if not table_view:
        return

    copy_result_with_header(manager, table_view)


def copy_result_with_header(manager, table_view: QTableView):
    model = table_view.model()
    sel = table_view.selectionModel()

    if not model or not sel:
        return

    rows = []
    include_headers = bool(
        getattr(getattr(manager, "main_window", None), "grid_copy_headers", True)
    )

    selected_rows = sel.selectedRows()
    selected_indexes = sel.selectedIndexes()

    is_proxy = isinstance(model, QSortFilterProxyModel)
    source = model.sourceModel() if is_proxy else model
    fast_source = (
        source
        if isinstance(source, ResultsTableModel)
        and (not is_proxy or (not model.filterRegularExpression().pattern() and model.sortColumn() < 0))
        else None
    )

    if selected_rows:
        columns = range(model.columnCount())

        if include_headers:
            header = extract_model_headers(model, columns)
            rows.append("\t".join(header))

        for selected_row in selected_rows:
            row = selected_row.row()
            if fast_source is not None:
                actual_r = fast_source._actual_row(row)
                raw_row = fast_source._rows[actual_r]
                row_len = len(raw_row)
                overrides = fast_source._cell_overrides
                row_data = []
                for col in columns:
                    ov = overrides.get((actual_r, col)) if overrides else None
                    if ov and "display_text" in ov:
                        row_data.append(str(ov["display_text"] or ""))
                    else:
                        val = raw_row[col] if col < row_len else None
                        row_data.append(
                            str(display_cell_text(val, null_text=fast_source._null_text, dt_format=fast_source._dt_format) or "")
                        )
            else:
                row_data = [
                    str(model.index(row, col).data() or "")
                    for col in columns
                ]
            rows.append("\t".join(row_data))
    elif selected_indexes:
        selected_indexes = sorted(
            selected_indexes, key=lambda index: (index.row(), index.column())
        )

        columns = sorted({index.column() for index in selected_indexes})

        if include_headers:
            header = extract_model_headers(model, columns)
            rows.append("\t".join(header))

        current_row = selected_indexes[0].row()
        row_data = []

        for index in selected_indexes:
            if index.row() != current_row:
                rows.append("\t".join(row_data))
                row_data = []
                current_row = index.row()

            row_data.append(str(index.data() or ""))

        rows.append("\t".join(row_data))
    else:
        return

    QApplication.clipboard().setText("\n".join(rows))


def paste_to_editor(manager):
    editor = get_current_editor(manager)
    if editor:
        editor.paste()


def get_current_editor(manager):
    current_tab = manager.tab_widget.currentWidget()
    if not current_tab:
        return None
    return current_tab.findChild(QTextEdit, "query_editor")
