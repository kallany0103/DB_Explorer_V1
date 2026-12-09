# dialogs/__init__.py

from dialogs.preferences import PreferencesDialog
from dialogs.tools import (
    ExportDialog,
    SearchObjectsDialog,
)
from ui.feature_flags import import_feature_symbol



from dialogs.connections import (
    BaseConnectionDialog,
    PostgresConnectionDialog,
    SQLiteConnectionDialog,
    OracleConnectionDialog,
    CSVConnectionDialog,
    ExcelConnectionDialog,
    ServiceNowConnectionDialog,
    UDSConnectionDialog,
    UnifiedConnectionDialog,
    PostgresDataSourceDialog,
    SQLiteDataSourceDialog,
    OracleDataSourceDialog,
    CSVDataSourceDialog,
    ServiceNowDataSourceDialog,
)

from dialogs.schema_objects import (
    CreateTableDialog,
    CreateViewDialog,
    CreateMaterializedViewDialog,
    CreateFunctionDialog,
    CreateTriggerDialog,
    CreateTriggerFunctionDialog,
    CreateSequenceDialog,
    CreateForeignTableDialog,
    CreatePolicyDialog,
)

QueryDescribeDialog = import_feature_symbol("object_describe", "dialogs.tools", "QueryDescribeDialog")
ObjectDescribeDialog = import_feature_symbol("object_describe", "dialogs.tools", "ObjectDescribeDialog")
QuickDescribeDialog = import_feature_symbol("object_describe", "dialogs.tools", "QuickDescribeDialog")

TablePropertiesDialog = import_feature_symbol("object_inspector", "dialogs.properties", "TablePropertiesDialog")
SchemaPropertiesDialog = import_feature_symbol("object_inspector", "dialogs.properties", "SchemaPropertiesDialog")
FunctionPropertiesDialog = import_feature_symbol("object_inspector", "dialogs.properties", "FunctionPropertiesDialog")
SequencePropertiesDialog = import_feature_symbol("object_inspector", "dialogs.properties", "SequencePropertiesDialog")
ExtensionPropertiesDialog = import_feature_symbol("object_inspector", "dialogs.properties", "ExtensionPropertiesDialog")
LanguagePropertiesDialog = import_feature_symbol("object_inspector", "dialogs.properties", "LanguagePropertiesDialog")
FDWPropertiesDialog = import_feature_symbol("object_inspector", "dialogs.properties", "FDWPropertiesDialog")
ForeignServerPropertiesDialog = import_feature_symbol("object_inspector", "dialogs.properties", "ForeignServerPropertiesDialog")
UserMappingPropertiesDialog = import_feature_symbol("object_inspector", "dialogs.properties", "UserMappingPropertiesDialog")
TriggerPropertiesDialog = import_feature_symbol("object_inspector", "dialogs.properties", "TriggerPropertiesDialog")

DatabaseStatisticsDialog = import_feature_symbol("object_inspector", "dialogs.statistics", "DatabaseStatisticsDialog")
ObjectStatisticsDialog = import_feature_symbol("object_inspector", "dialogs.statistics", "ObjectStatisticsDialog")
StatisticsTab = import_feature_symbol("object_inspector", "dialogs.statistics", "StatisticsTab")

__all__ = [
    # Tools
    "ExportDialog",
    "SearchObjectsDialog",
    "PreferencesDialog",
    "QueryDescribeDialog",
    "ObjectDescribeDialog",
    "QuickDescribeDialog",


    # Connections
    "BaseConnectionDialog",
    "PostgresConnectionDialog",
    "SQLiteConnectionDialog",
    "OracleConnectionDialog",
    "CSVConnectionDialog",
    "ExcelConnectionDialog",
    "ServiceNowConnectionDialog",
    "UDSConnectionDialog",
    "UnifiedConnectionDialog",
    "PostgresDataSourceDialog",
    "SQLiteDataSourceDialog",
    "OracleDataSourceDialog",
    "CSVDataSourceDialog",
    "ServiceNowDataSourceDialog",

    # Schema Objects
    "CreateTableDialog",
    "CreateViewDialog",
    "CreateMaterializedViewDialog",
    "CreateFunctionDialog",
    "CreateTriggerDialog",
    "CreateTriggerFunctionDialog",
    "CreateSequenceDialog",
    "CreateForeignTableDialog",
    "CreatePolicyDialog",

    # Properties
    "TablePropertiesDialog",
    "SchemaPropertiesDialog",
    "FunctionPropertiesDialog",
    "SequencePropertiesDialog",
    "ExtensionPropertiesDialog",
    "LanguagePropertiesDialog",
    "FDWPropertiesDialog",
    "ForeignServerPropertiesDialog",
    "UserMappingPropertiesDialog",
    "TriggerPropertiesDialog",

    # Statistics
    "DatabaseStatisticsDialog",
    "ObjectStatisticsDialog",
    "StatisticsTab",
]
