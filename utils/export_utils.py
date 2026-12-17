"""Streaming CSV and Excel (.xlsx) export utilities."""

from __future__ import annotations

import csv
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Iterable, Sequence

from PySide6.QtCore import Qt
import xlsxwriter


def extract_model_headers(model: Any, columns: Iterable[int] | None = None) -> list[str]:
    """Extract raw column headers from a Qt table model, falling back to DisplayRole."""
    col_indices = range(model.columnCount()) if columns is None else columns
    headers: list[str] = []
    for col in col_indices:
        raw = model.headerData(col, Qt.Orientation.Horizontal, Qt.ItemDataRole.UserRole)
        if raw is None:
            raw = model.headerData(col, Qt.Orientation.Horizontal, Qt.ItemDataRole.DisplayRole)
        headers.append("" if raw is None else str(raw))
    return headers


def _coerce_excel_value(value: Any) -> Any:
    """Convert arbitrary DB/model values into types supported by XlsxWriter."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Decimal):
        return float(value) if value.is_finite() else str(value)
    if isinstance(value, datetime):
        return value.replace(tzinfo=None) if value.tzinfo is not None else value
    if isinstance(value, date):
        return value
    return str(value)


def write_xlsx_chunks(
    file_path: str,
    headers: Sequence[str],
    row_chunks: Iterable[Iterable[Sequence[Any]]],
    include_header: bool = True,
) -> int:
    """Stream row chunks to an .xlsx file in O(1) memory using XlsxWriter.

    Returns the number of data rows written (excluding the header row).
    """
    workbook = xlsxwriter.Workbook(
        file_path,
        {"constant_memory": True, "strings_to_urls": False},
    )
    try:
        worksheet = workbook.add_worksheet()
        row_idx = 0
        if include_header and headers:
            worksheet.write_row(row_idx, 0, ["" if h is None else str(h) for h in headers])
            row_idx += 1

        data_rows = 0
        for chunk in row_chunks:
            for row in chunk:
                worksheet.write_row(row_idx, 0, [_coerce_excel_value(v) for v in row])
                row_idx += 1
                data_rows += 1
        return data_rows
    finally:
        workbook.close()


def write_csv_chunks(
    file_path: str,
    headers: Sequence[str],
    row_chunks: Iterable[Iterable[Sequence[Any]]],
    include_header: bool = True,
    delimiter: str = ",",
    encoding: str = "utf-8",
    quotechar: str = '"',
) -> int:
    """Stream row chunks to a delimited text file using stdlib csv.writer.

    Returns the number of data rows written (excluding the header row).
    """
    sep = delimiter or ","
    enc = encoding or "utf-8"
    quote = quotechar or '"'

    with open(file_path, "w", newline="", encoding=enc, errors="replace") as fh:
        writer = csv.writer(
            fh,
            delimiter=sep,
            quotechar=quote,
            quoting=csv.QUOTE_MINIMAL,
            lineterminator="\n",
        )
        if include_header and headers:
            writer.writerow(["" if h is None else str(h) for h in headers])

        data_rows = 0
        for chunk in row_chunks:
            for row in chunk:
                writer.writerow(["" if v is None else v for v in row])
                data_rows += 1
        return data_rows
