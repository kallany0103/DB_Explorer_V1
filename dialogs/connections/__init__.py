# dialogs/connections/__init__.py

from ui.feature_flags import import_feature_symbol

from .base_connection_dialog import BaseConnectionDialog
from .factory import (
    CONNECTION_DIALOG_SPECS,
    CSVConnectionDialog,
    ExcelConnectionDialog,
    OracleConnectionDialog,
    PostgresConnectionDialog,
    SQLiteConnectionDialog,
    ServiceNowConnectionDialog,
    create_connection_dialog,
)
from .unified_connection_dialog import UnifiedConnectionDialog
from .sqlnet_editor_dialog import SqlnetEditorDialog

UDSConnectionDialog = import_feature_symbol(
    "unified_data_source",
    "dialogs.connections.uds_dialog",
    "UDSConnectionDialog",
)
UDSSourceDialog = import_feature_symbol(
    "unified_data_source",
    "dialogs.connections.uds_source_dialog",
    "UDSSourceDialog",
)
SchemaOverrideDialog = import_feature_symbol(
    "unified_data_source",
    "dialogs.connections.uds_source_dialog",
    "SchemaOverrideDialog",
)

__all__ = [
    "BaseConnectionDialog",
    "CONNECTION_DIALOG_SPECS",
    "create_connection_dialog",
    "PostgresConnectionDialog",
    "SQLiteConnectionDialog",
    "OracleConnectionDialog",
    "CSVConnectionDialog",
    "ExcelConnectionDialog",
    "ServiceNowConnectionDialog",
    "UDSConnectionDialog",
    "UDSSourceDialog",
    "SchemaOverrideDialog",
    "UnifiedConnectionDialog",
    "SqlnetEditorDialog",
]
