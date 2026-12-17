"""Lightweight virtual QAbstractTableModel for query result grids."""

from __future__ import annotations

import datetime
from typing import Any

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QSortFilterProxyModel, Qt, Signal

from widgets.results_view.value_state import display_cell_text, editor_text_from_raw
from workers.task_runner import run_task


class ResultsTableModel(QAbstractTableModel):
    """Virtual table model backed by raw row lists with progressive fetchMore()."""

    cell_edited = Signal(int, int)

    def __init__(
        self,
        rows: list[Any],
        columns: list[str],
        headers: list[str] | None = None,
        pk_indices: list[int] | None = None,
        column_specs: list[dict[str, Any]] | None = None,
        is_table_editable: bool = False,
        null_text: str = "NULL",
        dt_format: str | None = None,
        initial_visible_rows: int | None = None,
        fetch_batch_size: int = 1000,
        parent: Any = None,
    ) -> None:
        super().__init__(parent)
        self._rows: list[Any] = list(rows)
        self._columns: list[str] = list(columns)
        self._headers: list[str] = list(headers) if headers is not None else [str(c) for c in columns]
        self._pk_indices: list[int] = list(pk_indices or [])
        self._column_specs: list[dict[str, Any]] = list(column_specs or [])
        self._is_table_editable: bool = bool(is_table_editable)
        self._null_text: str = null_text
        self._dt_format: str | None = dt_format
        self._fetch_batch_size: int = max(1, int(fetch_batch_size))
        self._initial_visible_rows: int | None = initial_visible_rows
        self._pk_idx: int | None = self._pk_indices[0] if self._pk_indices else None
        self._pk_col_name: str | None = (
            self._columns[self._pk_idx]
            if self._pk_idx is not None and self._pk_idx < len(self._columns)
            else None
        )
        self._cell_overrides: dict[tuple[int, int], dict[str, Any]] = {}
        self._inserted_rows: set[int] = set()
        self._visible_map: list[int] | None = None

        total = len(self._rows)
        if initial_visible_rows is None:
            self._loaded_rows = total
        else:
            self._loaded_rows = min(total, max(0, int(initial_visible_rows)))

    @property
    def unfiltered_row_count(self) -> int:
        return len(self._rows)

    @property
    def total_row_count(self) -> int:
        return len(self._visible_map) if self._visible_map is not None else len(self._rows)

    def _actual_row(self, row: int) -> int:
        if self._visible_map is not None:
            return self._visible_map[row]
        return row

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        if parent.isValid():
            return 0
        return self._loaded_rows

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        if parent.isValid():
            return 0
        return len(self._columns)

    def canFetchMore(self, parent: QModelIndex = QModelIndex()) -> bool:
        if parent.isValid():
            return False
        return self._loaded_rows < self.total_row_count

    def fetchMore(self, parent: QModelIndex = QModelIndex()) -> None:
        total = self.total_row_count
        if parent.isValid() or self._loaded_rows >= total:
            return
        remainder = total - self._loaded_rows
        to_add = min(self._fetch_batch_size, remainder)
        start = self._loaded_rows
        end = start + to_add - 1
        self.beginInsertRows(QModelIndex(), start, end)
        self._loaded_rows += to_add
        self.endInsertRows()

    def load_all(self) -> None:
        """Reveal all remaining rows immediately (e.g. before search filtering or export)."""
        total = self.total_row_count
        if self._loaded_rows >= total:
            return
        start = self._loaded_rows
        end = total - 1
        self.beginInsertRows(QModelIndex(), start, end)
        self._loaded_rows = total
        self.endInsertRows()

    def apply_filter_indices(self, matched_indices: list[int]) -> None:
        """Restrict visible rows to *matched_indices* using virtual progressive loading."""
        self.beginResetModel()
        self._visible_map = list(matched_indices)
        total = len(self._visible_map)
        if self._initial_visible_rows is None:
            self._loaded_rows = total
        else:
            self._loaded_rows = min(total, max(0, int(self._initial_visible_rows)))
        self.endResetModel()

    def clear_row_filter(self) -> None:
        """Restore all rows without copying the backing store."""
        if self._visible_map is None:
            return
        self.beginResetModel()
        self._visible_map = None
        total = len(self._rows)
        if self._initial_visible_rows is None:
            self._loaded_rows = total
        else:
            self._loaded_rows = min(total, max(0, int(self._initial_visible_rows)))
        self.endResetModel()

    def release_data(self) -> None:
        """Drop references to backing rows and overrides so large buffers free immediately."""
        self.beginResetModel()
        self._rows = []
        self._visible_map = None
        self._cell_overrides.clear()
        self._inserted_rows.clear()
        self._loaded_rows = 0
        self.endResetModel()

    def iter_display_rows(self, col_indices: list[int] | None = None) -> list[list[str]]:
        """Format all active (filtered) rows directly without QModelIndex allocation."""
        cols = list(range(len(self._columns))) if col_indices is None else list(col_indices)
        overrides = self._cell_overrides
        null_text = self._null_text
        dt_format = self._dt_format
        indices = self._visible_map if self._visible_map is not None else range(len(self._rows))

        out: list[list[str]] = []
        for actual_r in indices:
            raw_row = self._rows[actual_r]
            row_len = len(raw_row)
            formatted_row: list[str] = []
            for c in cols:
                ov = overrides.get((actual_r, c)) if overrides else None
                if ov and "display_text" in ov:
                    formatted_row.append(str(ov["display_text"]))
                else:
                    val = raw_row[c] if 0 <= c < row_len else None
                    formatted_row.append(display_cell_text(val, null_text=null_text, dt_format=dt_format))
            out.append(formatted_row)
        return out

    def snapshot_for_export(self) -> dict[str, Any]:
        """Return a lightweight shallow snapshot for background export formatting."""
        return {
            "headers": list(self._columns),
            "rows": list(self._rows),
            "visible_map": list(self._visible_map) if self._visible_map is not None else None,
            "cell_overrides": {k: dict(v) for k, v in self._cell_overrides.items()} if self._cell_overrides else {},
            "null_text": self._null_text,
            "dt_format": self._dt_format,
            "col_count": len(self._columns),
        }

    def headerData(
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        """Return display headers for DisplayRole and raw column names for UserRole."""
        if orientation == Qt.Orientation.Horizontal:
            if role == Qt.ItemDataRole.DisplayRole:
                return self._headers[section] if 0 <= section < len(self._headers) else None
            if role == Qt.ItemDataRole.UserRole:
                return self._columns[section] if 0 <= section < len(self._columns) else None
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            return section + 1
        return None

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        base = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        col_idx = index.column()
        col_spec = self._column_specs[col_idx] if col_idx < len(self._column_specs) else {}
        is_col_readonly = bool(col_spec.get("read_only", False))
        if self._is_table_editable and not is_col_readonly:
            return base | Qt.ItemFlag.ItemIsEditable
        return base

    def _raw_cell(self, actual_row: int, col: int) -> Any:
        if 0 <= actual_row < len(self._rows) and 0 <= col < len(self._rows[actual_row]):
            return self._rows[actual_row][col]
        return None

    def _default_user_data(self, actual_row: int, col: int) -> dict[str, Any]:
        raw = self._raw_cell(actual_row, col)
        pk_val = self._raw_cell(actual_row, self._pk_idx) if self._pk_idx is not None else None
        col_name = self._columns[col] if col < len(self._columns) else ""
        return {
            "pk_col": self._pk_col_name,
            "pk_val": pk_val,
            "orig_val": raw,
            "raw_val": raw,
            "is_db_null": raw is None,
            "col_name": col_name,
        }

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        row, col = index.row(), index.column()
        if not (0 <= row < self._loaded_rows and 0 <= col < len(self._columns)):
            return None

        actual_row = self._actual_row(row)
        override = self._cell_overrides.get((actual_row, col))
        if role == Qt.ItemDataRole.DisplayRole:
            if override and "display_text" in override:
                return override["display_text"]
            return display_cell_text(
                self._raw_cell(actual_row, col),
                null_text=self._null_text,
                dt_format=self._dt_format,
            )
        if role == Qt.ItemDataRole.EditRole:
            if override and "edit_text" in override:
                return override["edit_text"]
            return editor_text_from_raw(self._raw_cell(actual_row, col))
        if role == Qt.ItemDataRole.UserRole:
            if override and "user_data" in override:
                return override["user_data"]
            if actual_row in self._inserted_rows:
                return None
            return self._default_user_data(actual_row, col)
        if role == Qt.ItemDataRole.BackgroundRole:
            if override and "background" in override:
                return override["background"]
            return None
        return None

    def setData(
        self,
        index: QModelIndex,
        value: Any,
        role: int = Qt.ItemDataRole.EditRole,
    ) -> bool:
        if not index.isValid():
            return False
        row, col = index.row(), index.column()
        if not (0 <= row < self._loaded_rows and 0 <= col < len(self._columns)):
            return False

        actual_row = self._actual_row(row)
        override = self._cell_overrides.setdefault((actual_row, col), {})
        if role == Qt.ItemDataRole.EditRole:
            override["edit_text"] = value
            override["display_text"] = value
            self.dataChanged.emit(index, index, [Qt.ItemDataRole.EditRole, Qt.ItemDataRole.DisplayRole])
            self.cell_edited.emit(row, col)
            return True
        if role == Qt.ItemDataRole.DisplayRole:
            override["display_text"] = value
            self.dataChanged.emit(index, index, [Qt.ItemDataRole.DisplayRole])
            return True
        if role == Qt.ItemDataRole.UserRole:
            override["user_data"] = value
            self.dataChanged.emit(index, index, [Qt.ItemDataRole.UserRole])
            return True
        if role == Qt.ItemDataRole.BackgroundRole:
            override["background"] = value
            self.dataChanged.emit(index, index, [Qt.ItemDataRole.BackgroundRole])
            return True
        return False

    def insertRows(
        self,
        row: int,
        count: int,
        parent: QModelIndex = QModelIndex(),
    ) -> bool:
        if self._visible_map is not None:
            self.clear_row_filter()
        if parent.isValid() or count < 1 or row < 0 or row > self._loaded_rows:
            return False
        if row == self._loaded_rows and self._loaded_rows < len(self._rows):
            self.load_all()
            row = self._loaded_rows

        self.beginInsertRows(QModelIndex(), row, row + count - 1)
        for offset in range(count):
            self._rows.insert(row + offset, [None] * len(self._columns))
        self._loaded_rows += count

        self._inserted_rows = {
            (r + count if r >= row else r) for r in self._inserted_rows
        } | set(range(row, row + count))

        shifted: dict[tuple[int, int], dict[str, Any]] = {}
        for (r, c), ov in self._cell_overrides.items():
            shifted[(r + count if r >= row else r, c)] = ov
        self._cell_overrides = shifted
        self.endInsertRows()
        return True

    def removeRows(
        self,
        row: int,
        count: int,
        parent: QModelIndex = QModelIndex(),
    ) -> bool:
        if self._visible_map is not None:
            self.clear_row_filter()
        if parent.isValid() or count < 1 or row < 0 or row + count > self._loaded_rows:
            return False

        self.beginRemoveRows(QModelIndex(), row, row + count - 1)
        del self._rows[row : row + count]
        self._loaded_rows -= count

        self._inserted_rows = {
            (r - count if r >= row + count else r)
            for r in self._inserted_rows
            if not (row <= r < row + count)
        }

        shifted: dict[tuple[int, int], dict[str, Any]] = {}
        for (r, c), ov in self._cell_overrides.items():
            if row <= r < row + count:
                continue
            shifted[(r - count if r >= row + count else r, c)] = ov
        self._cell_overrides = shifted
        self.endRemoveRows()
        return True


def match_rows_for_text(
    rows: list[Any],
    cell_overrides: dict[tuple[int, int], dict[str, Any]],
    pattern: str,
    null_text: str = "NULL",
    dt_format: str | None = None,
    cancel_check: Any = None,
) -> list[int]:
    """Scan *rows* in pure Python for case-insensitive substring matches without Qt overhead."""
    needle = (pattern or "").lower()
    if not needle:
        return list(range(len(rows)))

    null_lower = (null_text or "NULL").lower()
    null_matches = needle in null_lower

    ov_by_row: dict[int, dict[int, str]] = {}
    if cell_overrides:
        for (r_idx, c_idx), ov in cell_overrides.items():
            if "display_text" in ov:
                ov_by_row.setdefault(r_idx, {})[c_idx] = str(ov["display_text"]).lower()

    matched: list[int] = []
    for r_idx, raw_row in enumerate(rows):
        if cancel_check and (r_idx & 4095 == 0) and cancel_check():
            return matched
        row_ov = ov_by_row.get(r_idx)
        row_hit = False
        for c_idx, val in enumerate(raw_row):
            if row_ov is not None and c_idx in row_ov:
                if needle in row_ov[c_idx]:
                    row_hit = True
                    break
                continue
            if val is None:
                if null_matches:
                    row_hit = True
                    break
            elif isinstance(val, str):
                if needle in val.lower() or (
                    ("\n" in val or "\r" in val)
                    and needle in " ".join(val.split()).lower()
                ):
                    row_hit = True
                    break
            elif isinstance(val, (datetime.datetime, datetime.date)):
                if needle in display_cell_text(val, null_text=null_text, dt_format=dt_format).lower():
                    row_hit = True
                    break
            else:
                if needle in str(val).lower():
                    row_hit = True
                    break
        if row_hit:
            matched.append(r_idx)
    return matched


class FastResultsProxyModel(QSortFilterProxyModel):
    """QSortFilterProxyModel that offloads large-table substring filtering off the GUI thread."""

    ASYNC_THRESHOLD_ROWS: int = 5000

    def __init__(self, parent: Any = None) -> None:
        super().__init__(parent)
        self._filter_gen: int = 0

    def setFilterFixedString(self, pattern: str) -> None:
        src = self.sourceModel()
        if not isinstance(src, ResultsTableModel) or src.unfiltered_row_count <= self.ASYNC_THRESHOLD_ROWS:
            if isinstance(src, ResultsTableModel) and pattern and src.canFetchMore():
                src.load_all()
            super().setFilterFixedString(pattern)
            return

        self._filter_gen += 1
        gen = self._filter_gen
        if not pattern:
            src.clear_row_filter()
            super().setFilterFixedString("")
            return

        # Keep C++ proxy pattern empty so Qt never scans millions of cells on the GUI thread.
        super().setFilterFixedString("")
        rows_ref = src._rows
        ov_ref = dict(src._cell_overrides) if src._cell_overrides else {}
        null_text = src._null_text
        dt_format = src._dt_format

        def _scan() -> list[int]:
            return match_rows_for_text(
                rows_ref,
                ov_ref,
                pattern,
                null_text=null_text,
                dt_format=dt_format,
                cancel_check=lambda: gen != self._filter_gen,
            )

        def _apply(matched: list[int]) -> None:
            if gen != self._filter_gen or self.sourceModel() is not src:
                return
            src.apply_filter_indices(matched)

        run_task(_scan, on_success=_apply, parent=self)
