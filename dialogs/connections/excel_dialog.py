# dialogs/connections/excel_dialog.py
"""Excel connection dialog hosting ExcelEngineForm."""

from __future__ import annotations

from typing import Any
from .base_connection_dialog import BaseConnectionDialog
from .engine_forms import ExcelEngineForm


class ExcelConnectionDialog(BaseConnectionDialog):
    """Modern standalone Excel connection dialog hosting ExcelEngineForm."""

    def __init__(
        self,
        parent=None,
        conn_data: dict[str, Any] | None = None,
        is_editing: bool = False,
        type_id: int | None = None,
        group_id: int | None = None,
    ) -> None:
        super().__init__(
            parent=parent,
            conn_data=conn_data,
            is_editing=is_editing,
            type_id=type_id,
            group_id=group_id,
            title="Excel",
            subtitle="Select an Excel workbook (.xlsx) or a directory of Excel files.",
            min_size=(600, 420),
            form_cls=ExcelEngineForm,
        )
