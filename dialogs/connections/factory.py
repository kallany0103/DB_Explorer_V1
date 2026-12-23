"""Registry-driven connection dialog factory and per-engine subclasses."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from db.connectors import normalize_connector_code
from .base_connection_dialog import BaseConnectionDialog
from .engine_forms import (
    BaseEngineForm,
    CSVEngineForm,
    ExcelEngineForm,
    OracleEngineForm,
    PostgresEngineForm,
    SQLiteEngineForm,
    ServiceNowEngineForm,
    SalesforceEngineForm,
)


@dataclass(frozen=True)
class ConnectionDialogSpec:
    """Metadata needed to construct a standalone BaseConnectionDialog."""

    code: str
    title: str
    subtitle: str
    min_size: tuple[int, int]
    form_cls: type[BaseEngineForm]


CONNECTION_DIALOG_SPECS: dict[str, ConnectionDialogSpec] = {
    "POSTGRES": ConnectionDialogSpec(
        code="POSTGRES",
        title="PostgreSQL",
        subtitle="Configure PostgreSQL connection details and test before saving.",
        min_size=(620, 520),
        form_cls=PostgresEngineForm,
    ),
    "ORACLE_DB": ConnectionDialogSpec(
        code="ORACLE_DB",
        title="Oracle",
        subtitle="Configure Oracle connection using Direct (Service/SID) or TNS.",
        min_size=(640, 560),
        form_cls=OracleEngineForm,
    ),
    "SQLITE": ConnectionDialogSpec(
        code="SQLITE",
        title="SQLite",
        subtitle="Configure connection details for your local database file.",
        min_size=(600, 420),
        form_cls=SQLiteEngineForm,
    ),
    "CSV": ConnectionDialogSpec(
        code="CSV",
        title="CSV",
        subtitle="Select a local directory containing CSV files.",
        min_size=(600, 420),
        form_cls=CSVEngineForm,
    ),
    "EXCEL": ConnectionDialogSpec(
        code="EXCEL",
        title="Excel",
        subtitle="Select an Excel workbook (.xlsx) or a directory of Excel files.",
        min_size=(600, 420),
        form_cls=ExcelEngineForm,
    ),
    "SERVICENOW": ConnectionDialogSpec(
        code="SERVICENOW",
        title="ServiceNow",
        subtitle="Import data from ServiceNow instance via REST / OAuth.",
        min_size=(620, 500),
        form_cls=ServiceNowEngineForm,
    ),
    "SALESFORCE": ConnectionDialogSpec(
        code="SALESFORCE",
        title="Salesforce",
        subtitle="Import SObjects from Salesforce org via REST / Bulk API.",
        min_size=(620, 460),
        form_cls=SalesforceEngineForm,
    ),
}


def _make_dialog_cls(spec: ConnectionDialogSpec) -> type[BaseConnectionDialog]:
    class _EngineConnectionDialog(BaseConnectionDialog):
        def __init__(
            self,
            parent=None,
            conn_data: dict[str, Any] | None = None,
            is_editing: bool = False,
            type_id: int | None = None,
            group_id: int | None = None,
            title: str | None = None,
            subtitle: str | None = None,
            form_cls: Any = None,
        ) -> None:
            super().__init__(
                parent=parent,
                conn_data=conn_data,
                is_editing=is_editing,
                type_id=type_id,
                group_id=group_id,
                title=title or spec.title,
                subtitle=subtitle or spec.subtitle,
                min_size=spec.min_size,
                form_cls=form_cls or spec.form_cls,
            )

    return _EngineConnectionDialog


PostgresConnectionDialog = _make_dialog_cls(CONNECTION_DIALOG_SPECS["POSTGRES"])
PostgresConnectionDialog.__name__ = "PostgresConnectionDialog"

SQLiteConnectionDialog = _make_dialog_cls(CONNECTION_DIALOG_SPECS["SQLITE"])
SQLiteConnectionDialog.__name__ = "SQLiteConnectionDialog"

CSVConnectionDialog = _make_dialog_cls(CONNECTION_DIALOG_SPECS["CSV"])
CSVConnectionDialog.__name__ = "CSVConnectionDialog"

ExcelConnectionDialog = _make_dialog_cls(CONNECTION_DIALOG_SPECS["EXCEL"])
ExcelConnectionDialog.__name__ = "ExcelConnectionDialog"

ServiceNowConnectionDialog = _make_dialog_cls(CONNECTION_DIALOG_SPECS["SERVICENOW"])
ServiceNowConnectionDialog.__name__ = "ServiceNowConnectionDialog"

SalesforceConnectionDialog = _make_dialog_cls(CONNECTION_DIALOG_SPECS["SALESFORCE"])
SalesforceConnectionDialog.__name__ = "SalesforceConnectionDialog"


class OracleConnectionDialog(_make_dialog_cls(CONNECTION_DIALOG_SPECS["ORACLE_DB"])):
    """Oracle connection dialog with effective-DSN helper."""

    def get_effective_dsn(self) -> str:
        if hasattr(self, "engine_form") and hasattr(self.engine_form, "get_effective_dsn"):
            return self.engine_form.get_effective_dsn()
        return ""


_DIALOG_CLASSES: dict[str, type[BaseConnectionDialog]] = {
    "POSTGRES": PostgresConnectionDialog,
    "ORACLE_DB": OracleConnectionDialog,
    "SQLITE": SQLiteConnectionDialog,
    "CSV": CSVConnectionDialog,
    "EXCEL": ExcelConnectionDialog,
    "SERVICENOW": ServiceNowConnectionDialog,
    "SALESFORCE": SalesforceConnectionDialog,
}


def create_connection_dialog(
    code: str,
    parent=None,
    conn_data: dict[str, Any] | None = None,
    is_editing: bool = False,
    type_id: int | None = None,
    group_id: int | None = None,
) -> BaseConnectionDialog:
    """Instantiate the appropriate standalone connection dialog for *code*."""
    norm = normalize_connector_code(code)
    dialog_cls = _DIALOG_CLASSES.get(norm)
    if dialog_cls is None:
        raise ValueError(f"Unsupported standalone connection dialog code: {code!r}")
    return dialog_cls(
        parent=parent,
        conn_data=conn_data,
        is_editing=is_editing,
        type_id=type_id,
        group_id=group_id,
    )
