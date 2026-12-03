"""Lightweight virtual QAbstractTableModel for query result grids."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, Signal

from widgets.results_view.value_state import display_cell_text, editor_text_from_raw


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
        self._rows: list[list[Any]] = [list(r) for r in rows]
        self._columns: list[str] = list(columns)
        self._headers: list[str] = list(headers) if headers is not None else [str(c) for c in columns]
        self._pk_indices: list[int] = list(pk_indices or [])
        self._column_specs: list[dict[str, Any]] = list(column_specs or [])
        self._is_table_editable: bool = bool(is_table_editable)
        self._null_text: str = null_text
        self._dt_format: str | None = dt_format
        self._fetch_batch_size: int = max(1, int(fetch_batch_size))
        self._pk_idx: int | None = self._pk_indices[0] if self._pk_indices else None
        self._pk_col_name: str | None = (
            self._columns[self._pk_idx]
            if self._pk_idx is not None and self._pk_idx < len(self._columns)
            else None
        )
        self._cell_overrides: dict[tuple[int, int], dict[str, Any]] = {}
        self._inserted_rows: set[int] = set()

        total = len(self._rows)
        if initial_visible_rows is None:
            self._loaded_rows = total
        else:
            self._loaded_rows = min(total, max(0, int(initial_visible_rows)))

    @property
    def total_row_count(self) -> int:
        return len(self._rows)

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
        return self._loaded_rows < len(self._rows)

    def fetchMore(self, parent: QModelIndex = QModelIndex()) -> None:
        if parent.isValid() or self._loaded_rows >= len(self._rows):
            return
        remainder = len(self._rows) - self._loaded_rows
        to_add = min(self._fetch_batch_size, remainder)
        start = self._loaded_rows
        end = start + to_add - 1
        self.beginInsertRows(QModelIndex(), start, end)
        self._loaded_rows += to_add
        self.endInsertRows()

    def load_all(self) -> None:
        """Reveal all remaining rows immediately (e.g. before search filtering or export)."""
        if self._loaded_rows >= len(self._rows):
            return
        start = self._loaded_rows
        end = len(self._rows) - 1
        self.beginInsertRows(QModelIndex(), start, end)
        self._loaded_rows = len(self._rows)
        self.endInsertRows()

    def headerData(
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if orientation == Qt.Orientation.Horizontal:
            if 0 <= section < len(self._headers):
                return self._headers[section]
            return None
        return section + 1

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

    def _raw_cell(self, row: int, col: int) -> Any:
        if 0 <= row < len(self._rows) and 0 <= col < len(self._rows[row]):
            return self._rows[row][col]
        return None

    def _default_user_data(self, row: int, col: int) -> dict[str, Any]:
        raw = self._raw_cell(row, col)
        pk_val = self._raw_cell(row, self._pk_idx) if self._pk_idx is not None else None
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

        override = self._cell_overrides.get((row, col))
        if role == Qt.ItemDataRole.DisplayRole:
            if override and "display_text" in override:
                return override["display_text"]
            return display_cell_text(
                self._raw_cell(row, col),
                null_text=self._null_text,
                dt_format=self._dt_format,
            )
        if role == Qt.ItemDataRole.EditRole:
            if override and "edit_text" in override:
                return override["edit_text"]
            return editor_text_from_raw(self._raw_cell(row, col))
        if role == Qt.ItemDataRole.UserRole:
            if override and "user_data" in override:
                return override["user_data"]
            if row in self._inserted_rows:
                return None
            return self._default_user_data(row, col)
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

        override = self._cell_overrides.setdefault((row, col), {})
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
