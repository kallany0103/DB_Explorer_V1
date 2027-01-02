# widgets/connection_manager/context_menus/schema_menus.py
"""Right-click menus for the Schema Tree (bottom QTreeView).

Covers: tables, views, sequences, functions, languages, extensions,
schema nodes, group nodes (Tables/Views/Functions/etc.), schemas_root,
FDW nodes, foreign servers, and user mappings.
"""

from functools import partial
from PySide6.QtCore import Qt
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QApplication, QMenu

from db.connectors import is_flat_file, is_oracle, normalize_connector_code
from ui.shortcuts import Shortcuts

import db
from db.engines.duckdb_manager import DuckDBManager
from db.inspection.query_builders import build_drop_unified_object_sql
from ui.components import ConfirmDialog, ToastNotification
from ui.feature_flags import import_feature_symbol, is_feature_enabled
from widgets.connection_manager.menu_style import apply_menu_style
from widgets.connection_manager.context_menus._helpers import (
    action,
    add_properties_statistics_actions,
    calculate_smart_menu_pos,
    standalone_menu,
    stub,
    submenu,
)
from widgets.connection_manager.context_menus.scrollable_menu import (
    create_scrollable_action_widget,
)
from widgets.connection_manager.context_menus.mview_menus import MaterializedViewMenuBuilder
from widgets.connection_manager.context_menus.trigger_menus import TriggerMenuBuilder
open_usql_tool = import_feature_symbol("terminal_psql", "widgets.usql_tool.terminal_widget", "open_usql_tool")
CreateUnifiedViewDialog = import_feature_symbol(
    "unified_data_source",
    "dialogs.create_unified_view_dialog",
    "CreateUnifiedViewDialog",
)

class _IndexItemAdapter:
    """Minimal QStandardItem-compatible shim for virtual SchemaTreeModel indexes."""

    __slots__ = ("_index",)

    def __init__(self, index) -> None:
        self._index = index

    def text(self) -> str:
        return str(self._index.data(Qt.ItemDataRole.DisplayRole) or "")

    def data(self, role=Qt.ItemDataRole.UserRole):
        return self._index.data(role)

    def setData(self, value, role=Qt.ItemDataRole.UserRole):
        model = self._index.model()
        if model:
            model.setData(self._index, value, role)

    def rowCount(self) -> int:
        model = self._index.model()
        return model.rowCount(self._index) if model else 0

    def index(self):
        return self._index


class SchemaMenuBuilder:
    """Builds context menus for the Schema Tree."""

    def __init__(self, manager):
        self.manager = manager
        self.mview_builder = MaterializedViewMenuBuilder(manager)
        self.trigger_builder = TriggerMenuBuilder(manager)

    def _add_backup_restore_actions(self, menu, item_data):
        if not is_feature_enabled(self.manager, "backup_restore"):
            return
        act = action(self.manager, "Backup", "mdi.backup-restore")
        act.triggered.connect(
            lambda: self.manager.connection_actions.open_backup_dialog(item_data)
        )
        menu.addAction(act)

        act = action(self.manager, "Restore", "mdi.database-import")
        act.triggered.connect(
            lambda: self.manager.connection_actions.open_restore_dialog(item_data)
        )
        menu.addAction(act)

    # Entry point

    def show(self, position, full_menu: bool = False, anchor_global=None, anchor_size=None):
        index = self.manager.schema_tree.indexAt(position)
        if not index.isValid():
            return

        active_model = self.manager.schema_tree.model()
        if active_model is getattr(self.manager, "_schema_tree_model", object()):
            item = _IndexItemAdapter(index)
            item_data = index.data(Qt.ItemDataRole.UserRole)
        else:
            item = self.manager.schema_model.itemFromIndex(index)
            item_data = item.data(Qt.ItemDataRole.UserRole) if item else None
        if not item_data:
            return

        menu = QMenu()
        apply_menu_style(menu)

        db_type        = item_data.get("db_type")
        table_name     = item_data.get("table_name")
        schema_name    = item_data.get("schema_name")
        table_type     = item_data.get("table_type", "").upper()
        node_type      = item_data.get("type", "")

        is_trigger          = node_type == "trigger"
        is_triggers_group   = node_type == "triggers_group"
        is_sequence         = table_type == "SEQUENCE" or node_type == "sequence"
        is_function         = table_type in ("FUNCTION", "PROCEDURE", "PACKAGE", "PACKAGE BODY", "TYPE", "TYPE BODY") or node_type in ("function", "procedure", "package", "package_body", "type")
        is_trigger_function = table_type == "TRIGGER FUNCTION"
        is_language         = table_type == "LANGUAGE" or node_type == "language"
        is_extension        = table_type == "EXTENSION" or node_type == "extension"
        is_detail_node      = node_type in (
            "column", "columns_group",
            "index", "indexes_group",
            "constraint", "constraints_group",
            "policy", "policies_group",
        )
        is_programmable     = is_trigger or is_triggers_group or is_sequence or is_function or is_trigger_function or is_language or is_extension
        is_table_or_view    = table_name is not None and not is_programmable and not is_detail_node
        is_schema           = schema_name is not None and not is_table_or_view and not is_programmable and not is_detail_node

        if node_type == "data_source":
            self._data_source_menu(menu, item, item_data, index)
        elif node_type == "unified_views_root":
            self._unified_views_root_menu(menu, item, item_data, index)
        elif node_type == "unified_view":
            self._unified_view_menu(menu, item, item_data, index)
        elif node_type == "uds_group":
            return
        elif node_type in ("schema_group", "oracle_schema_group") or (item_data.get("group_name") and not table_name):
            self._schema_group_menu(menu, item, item_data, index)
        elif is_triggers_group:
            self.trigger_builder.build_group_menu(menu, item, item_data, index)
        elif table_type == "MATERIALIZED VIEW":
            self.mview_builder.build_menu(menu, item, item_data)
        elif is_sequence:
            self._sequence_menu(menu, item, item_data, index)
        elif is_function or is_trigger_function:
            self._function_menu(menu, item, item_data, table_type or node_type, index)
        elif is_table_or_view:
            self._table_menu(
                menu,
                item,
                item_data,
                db_type,
                index,
                full_menu=full_menu,
                position=position,
                anchor_global=anchor_global,
                anchor_size=anchor_size,
            )
        elif is_language:
            self._language_menu(menu, item, item_data, index)
        elif is_extension:
            self._extension_menu(menu, item, item_data, index)
        elif is_schema:
            self._schema_node_menu(menu, item, item_data, db_type, schema_name, index)
        elif node_type == "language_root":
            self._language_root_menu(menu, item_data, index)
        elif node_type == "extension_root":
            self._extension_root_menu(menu, item_data, index)
        elif node_type == "schemas_root":
            self._schemas_root_menu(menu, item_data, index)
        elif node_type == "fdw_root":
            self._fdw_root_menu(menu, item_data, db_type, index)
        elif node_type == "fdw":
            self._fdw_menu(menu, item_data, index)
        elif node_type == "foreign_server":
            self._foreign_server_menu(menu, item, item_data, index)
        elif node_type == "user_mapping":
            self._user_mapping_menu(menu, item_data, index)
        elif node_type == "indexes_group":
            self._indexes_group_menu(menu, item, item_data, index)
        elif node_type == "index":
            self._index_menu(menu, item, item_data, index)
        elif node_type == "constraints_group":
            self._constraints_group_menu(menu, item, item_data, index)
        elif node_type == "constraint":
            self._constraint_menu(menu, item, item_data, index)
        elif node_type == "columns_group":
            self._columns_group_menu(menu, item, item_data, index)
        elif node_type == "column":
            self._column_menu(menu, item, item_data, index)
        elif is_trigger:
            self.trigger_builder.build_menu(menu, item, item_data)
        elif node_type == "policies_group":
            self._policies_group_menu(menu, item, item_data, index)
        elif node_type == "policy":
            self._policy_menu(menu, item, item_data, index)

        if not menu.isEmpty():
            if anchor_global is not None:
                target_global = anchor_global
            else:
                cursor_p = QCursor.pos()
                viewport_global = self.manager.schema_tree.viewport().mapToGlobal(position)
                if (cursor_p - viewport_global).manhattanLength() < 500:
                    target_global = cursor_p
                else:
                    target_global = viewport_global

            smart_pos = calculate_smart_menu_pos(target_global, menu.sizeHint())
            menu.exec(smart_pos)


    # Shared helpers


    def _add_query_tool_action(self, menu, item_data):
        """Append a Query Tool action that opens a blank SQL tab for *item_data*."""
        act = action(self.manager, "Query Tool", "msc.file-code", shortcut=Shortcuts.QUERY_TOOL)
        act.triggered.connect(
            lambda: self.manager.connection_actions.open_query_tool(item_data)
        )
        menu.addAction(act)

    def _is_expandable_index(self, index) -> bool:
        """Return True if *index* can be expanded/collapsed in the schema tree."""
        if index is None or not index.isValid():
            return False
        model = index.model()
        if model is None:
            return False
        return bool(model.hasChildren(index) or model.rowCount(index) > 0)

    def _add_refresh_actions(self, menu, index):
        """Append a separator then Refresh / Reset Tree to *menu* when *index* is expandable."""
        if not self._is_expandable_index(index):
            return
        menu.addSeparator()
        act = action(self.manager, "Refresh", "mdi.refresh", shortcut=Shortcuts.REFRESH)
        act.triggered.connect(partial(self.manager.refresh_schema_tree_item, index, False))
        menu.addAction(act)
        act = action(self.manager, "Reset Tree", "mdi.arrow-collapse-all")
        act.triggered.connect(partial(self.manager.refresh_schema_tree_item, index, True))
        menu.addAction(act)


    # Table details (Columns, Constraints, Indexes)


    def _columns_group_menu(self, menu, item, item_data, index):
        create_sub = submenu(menu, "Create", "mdi.plus-circle-outline")
        act = action(self.manager, "Column", "mdi.table-column-plus-after")
        act.triggered.connect(stub("create_column"))
        create_sub.addAction(act)
        
        self._add_refresh_actions(menu, index)

    def _column_menu(self, menu, item, item_data, index):
        act = action(self.manager, "Drop Column", "mdi.delete-outline", shortcut=Shortcuts.DROP_DELETE)
        act.triggered.connect(stub("drop_column"))
        menu.addAction(act)

        act = action(self.manager, "Drop Column (Cascade)", "mdi.delete-sweep-outline")
        act.triggered.connect(stub("drop_column_cascade"))
        menu.addAction(act)

        menu.addSeparator()
        add_properties_statistics_actions(menu, self.manager, item_data, item.text())

    def _constraints_group_menu(self, menu, item, item_data, index):
        create_sub = submenu(menu, "Create", "mdi.plus-circle-outline")
        
        act = action(self.manager, "Primary Key", "mdi.key-outline")
        act.triggered.connect(stub("create_pk"))
        create_sub.addAction(act)
        
        act = action(self.manager, "Foreign Key", "mdi.key-link")
        act.triggered.connect(stub("create_fk"))
        create_sub.addAction(act)
        
        act = action(self.manager, "Check", "mdi.check-network-outline")
        act.triggered.connect(stub("create_check"))
        create_sub.addAction(act)
        
        act = action(self.manager, "Unique", "mdi.fingerprint")
        act.triggered.connect(stub("create_unique"))
        create_sub.addAction(act)
        
        act = action(self.manager, "Exclude", "mdi.minus-circle-outline")
        act.triggered.connect(stub("create_exclude"))
        create_sub.addAction(act)

        self._add_refresh_actions(menu, index)

    def _constraint_menu(self, menu, item, item_data, index):
        act = action(self.manager, "Drop Constraint", "mdi.delete-outline", shortcut=Shortcuts.DROP_DELETE)
        act.triggered.connect(stub("drop_constraint"))
        menu.addAction(act)

        act = action(self.manager, "Drop Constraint (Cascade)", "mdi.delete-sweep-outline")
        act.triggered.connect(stub("drop_constraint_cascade"))
        menu.addAction(act)

        menu.addSeparator()
        add_properties_statistics_actions(menu, self.manager, item_data, item.text())

    def _indexes_group_menu(self, menu, item, item_data, index):
        create_sub = submenu(menu, "Create", "mdi.plus-circle-outline")
        act = action(self.manager, "Index", "mdi.sort-alphabetical-ascending")
        act.triggered.connect(stub("create_index"))
        create_sub.addAction(act)

        self._add_refresh_actions(menu, index)

    def _index_menu(self, menu, item, item_data, index):
        act = action(self.manager, "Drop Index", "mdi.delete-outline", shortcut=Shortcuts.DROP_DELETE)
        act.triggered.connect(stub("drop_index"))
        menu.addAction(act)

        act = action(self.manager, "Drop Index (Cascade)", "mdi.delete-sweep-outline")
        act.triggered.connect(stub("drop_index_cascade"))
        menu.addAction(act)

        menu.addSeparator()
        add_properties_statistics_actions(menu, self.manager, item_data, item.text())


    # Table / View

    def _create_security_submenu(self, parent_menu, item_data):
        security_sub = standalone_menu(parent_menu, "Security", "mdi.shield-lock-outline")
        act = action(self.manager, "Enable Row Level Security", "mdi.shield-check-outline")
        act.triggered.connect(lambda: self.manager.connection_actions.enable_rls(item_data, True))
        security_sub.addAction(act)

        act = action(self.manager, "Disable Row Level Security", "mdi.shield-remove-outline")
        act.triggered.connect(lambda: self.manager.connection_actions.enable_rls(item_data, False))
        security_sub.addAction(act)

        security_sub.addSeparator()

        act = action(self.manager, "Force Row Level Security", "mdi.shield-alert-outline")
        act.triggered.connect(lambda: self.manager.connection_actions.force_rls(item_data, True))
        security_sub.addAction(act)

        act = action(self.manager, "No Force Row Level Security", "mdi.shield-outline")
        act.triggered.connect(lambda: self.manager.connection_actions.force_rls(item_data, False))
        security_sub.addAction(act)
        return security_sub

    def _create_view_data_submenu(self, parent_menu, item_data, display_name: str, read_only: bool):
        view_label = "View Data" if read_only else "View/Edit Data"
        view_sub = standalone_menu(parent_menu, view_label, "mdi.table-eye")
        act_all = action(self.manager, "All Rows", "mdi.table-row")
        act_all.triggered.connect(
            lambda: self.manager.connection_actions.query_table_rows(
                item_data, display_name, limit=None, execute_now=True
            )
        )
        view_sub.addAction(act_all)

        act_100 = action(self.manager, "First 100 Rows", "mdi.table-row")
        act_100.triggered.connect(
            lambda: self.manager.connection_actions.query_table_rows(
                item_data, display_name, limit=100, execute_now=True
            )
        )
        view_sub.addAction(act_100)

        act_last = action(self.manager, "Last 100 Rows", "mdi.table-row")
        act_last.triggered.connect(
            lambda: self.manager.connection_actions.query_table_rows(
                item_data, display_name, limit=100, order="desc", execute_now=True
            )
        )
        view_sub.addAction(act_last)

        act_count = action(self.manager, "Count Rows", "mdi.counter")
        act_count.triggered.connect(
            lambda: self.manager.connection_actions.count_table_rows(item_data, display_name)
        )
        view_sub.addAction(act_count)
        return view_sub

    def _create_sql_submenu(self, parent_menu, item_data, display_name: str):
        sql_sub = standalone_menu(parent_menu, "Generate SQL", "mdi.code-tags")
        target_name = item_data.get("table_name", display_name)
        act_sel = action(self.manager, "SELECT (Top Columns)", "mdi.table-search")
        act_sel.triggered.connect(
            lambda: self.manager.connection_actions.generate_select_template(item_data, target_name)
        )
        sql_sub.addAction(act_sel)

        act_sel_all = action(self.manager, "SELECT *", "mdi.asterisk")
        act_sel_all.triggered.connect(
            lambda: self.manager.connection_actions.generate_select_all_template(item_data, target_name)
        )
        sql_sub.addAction(act_sel_all)
        return sql_sub

    def _create_scripts_submenu(self, parent_menu, item_data, display_name: str):
        scripts_sub = standalone_menu(parent_menu, "Scripts", "mdi.script-text-outline")
        for lbl, fn in [
            ("CREATE Script", lambda: self.manager.script_generator.script_table_as_create(item_data, display_name)),
            ("INSERT Script", lambda: self.manager.script_generator.script_table_as_insert(item_data, display_name)),
            ("UPDATE Script", lambda: self.manager.script_generator.script_table_as_update(item_data, display_name)),
            ("DELETE Script", lambda: self.manager.script_generator.script_table_as_delete(item_data, display_name)),
            ("SELECT Script", lambda: self.manager.script_generator.script_table_as_select(item_data, display_name)),
        ]:
            a = action(self.manager, lbl, "mdi.script-text-outline")
            a.triggered.connect(fn)
            scripts_sub.addAction(a)
        return scripts_sub

    def _table_menu(
        self,
        menu,
        item,
        item_data,
        db_type,
        index,
        full_menu: bool = False,
        position=None,
        anchor_global=None,
        anchor_size=None,
    ):
        display_name = item.text()
        table_type   = item_data.get("table_type", "TABLE").upper()
        is_view      = "VIEW" in table_type
        label        = "View" if is_view else "Table"
        norm_type = normalize_connector_code(db_type)
        is_servicenow = norm_type == "SERVICENOW"
        is_uds = norm_type == "UDP"
        hide_pg_style_actions = is_flat_file(norm_type) or is_servicenow or is_uds

        view_sub = self._create_view_data_submenu(menu, item_data, display_name, is_servicenow or is_uds)
        query_act = action(self.manager, "Query Tool", "msc.file-code", shortcut=Shortcuts.QUERY_TOOL)
        query_act.triggered.connect(lambda: self.manager.connection_actions.open_query_tool(item_data))

        export_act = action(self.manager, "Export Rows", "mdi.export")
        export_act.triggered.connect(
            lambda: self.manager.connection_actions.export_schema_table_rows(item_data, display_name)
        )

        sql_sub = self._create_sql_submenu(menu, item_data, display_name)

        if not hide_pg_style_actions:
            desc_act = action(self.manager, "Describe", "mdi.information-outline", shortcut=Shortcuts.DESCRIBE_OBJECT)
            desc_act.triggered.connect(
                lambda _checked=False, data=item_data, name=display_name: self.manager.describe_object(data, name)
            )
            quick_desc_act = action(self.manager, "Quick Describe", "fa5s.search-plus", shortcut=Shortcuts.QUICK_DESCRIBE)
            quick_desc_act.triggered.connect(
                lambda _checked=False, data=item_data, name=display_name: self.manager.quick_describe_object(data, name)
            )
            if is_feature_enabled(self.manager, "object_inspector"):
                prop_act = action(self.manager, "Properties", "properties", shortcut=Shortcuts.PROPERTIES)
                prop_act.triggered.connect(
                    lambda _checked=False, data=item_data, name=display_name: self.manager.open_properties_workbench(data, name)
                )
                stat_act = action(self.manager, "Statistics", "statistics", shortcut=Shortcuts.STATISTICS)
                stat_act.triggered.connect(
                    lambda _checked=False, data=item_data, name=display_name: self.manager.open_statistics_workbench(data, name)
                )
            else:
                prop_act = None
                stat_act = None

            scripts_sub = self._create_scripts_submenu(menu, item_data, display_name)

            if is_feature_enabled(self.manager, "erd_designer"):
                erd_act = action(self.manager, f"ERD for {label}", "fa6s.sitemap")
                erd_act.triggered.connect(
                    lambda: self.manager.generate_erd_for_item(item_data, display_name)
                )
            else:
                erd_act = None

            norm_is_postgres = norm_type in ("POSTGRES", "POSTGRESQL")
            norm_is_sqlite = norm_type == "SQLITE"

            if is_feature_enabled(self.manager, "backup_restore") and not is_view and (norm_is_postgres or norm_is_sqlite):
                backup_act = action(self.manager, "Backup", "mdi.backup-restore")
                backup_act.triggered.connect(
                    lambda: self.manager.connection_actions.open_backup_dialog(item_data)
                )
                restore_act = action(self.manager, "Restore", "mdi.database-import")
                restore_act.triggered.connect(
                    lambda: self.manager.connection_actions.open_restore_dialog(item_data)
                )
            else:
                backup_act = None
                restore_act = None

            security_sub = (
                self._create_security_submenu(menu, item_data)
                if (norm_is_postgres and not is_view)
                else None
            )

            if not is_view and (norm_is_postgres or norm_is_sqlite):
                truncate_act = action(self.manager, "Truncate", "mdi.eraser")
                truncate_act.triggered.connect(
                    lambda: self.manager.connection_actions.truncate_table(item_data, display_name)
                )
                truncate_cascade_act = (
                    action(self.manager, "Truncate (Cascade)", "mdi.eraser-variant")
                    if norm_is_postgres
                    else None
                )
                if truncate_cascade_act is not None:
                    truncate_cascade_act.triggered.connect(
                        lambda: self.manager.connection_actions.truncate_table(item_data, display_name, cascade=True)
                    )
            else:
                truncate_act = None
                truncate_cascade_act = None

            if norm_is_postgres or norm_is_sqlite:
                drop_act = action(self.manager, f"Drop {label}", "mdi.delete-outline", shortcut=Shortcuts.DROP_DELETE)
                drop_act.triggered.connect(
                    lambda: self.manager.connection_actions.delete_table(item_data, display_name)
                )
                drop_cascade_act = (
                    action(self.manager, f"Drop {label} (Cascade)", "mdi.delete-sweep-outline")
                    if norm_is_postgres
                    else None
                )
                if drop_cascade_act is not None:
                    drop_cascade_act.triggered.connect(
                        lambda: self.manager.connection_actions.delete_table(item_data, display_name, cascade=True)
                    )
            else:
                drop_act = None
                drop_cascade_act = None
        else:
            desc_act = quick_desc_act = prop_act = stat_act = scripts_sub = erd_act = None
            backup_act = restore_act = security_sub = None
            truncate_act = truncate_cascade_act = drop_act = drop_cascade_act = None

        can_expand = self._is_expandable_index(index)
        refresh_act = None
        reset_act = None
        if can_expand:
            refresh_act = action(self.manager, "Refresh", "mdi.refresh", shortcut=Shortcuts.REFRESH)
            refresh_act.triggered.connect(partial(self.manager.refresh_schema_tree_item, index, False))
            reset_act = action(self.manager, "Reset Tree", "mdi.arrow-collapse-all")
            reset_act.triggered.connect(partial(self.manager.refresh_schema_tree_item, index, True))

        # ServiceNow / Salesforce specific actions
        is_salesforce = norm_type == "SALESFORCE" or item_data.get("type") == "salesforce_table"
        if is_servicenow or is_salesforce:
            menu.addAction(view_sub.menuAction())
            menu.addSeparator()
            menu.addAction(query_act)
            menu.addSeparator()
            menu.addAction(export_act)
            menu.addAction(sql_sub.menuAction())
            menu.addSeparator()

            conn_id = (item_data.get("conn_data") or {}).get("id") or "default"
            target_name = item_data.get("table_name") or item_data.get("table") or display_name
            from widgets.connection_manager.favorites import is_table_favorite
            is_fav = is_table_favorite(conn_id, target_name)
            fav_label = "Remove from Favorites" if is_fav else "Add to Favorites"
            fav_icon = "mdi.star-off" if is_fav else "mdi.star"
            act_fav = action(self.manager, fav_label, fav_icon)
            act_fav.triggered.connect(
                lambda: self.manager.connection_actions.toggle_table_pin(item_data, target_name)
            )
            menu.addAction(act_fav)

            if is_salesforce:
                act_sync = action(self.manager, "Re-sync Table from Salesforce", "mdi.cloud-sync")
                act_sync.triggered.connect(
                    lambda: self.manager.connection_actions.resync_salesforce_table(
                        item_data, target_name
                    )
                )
            else:
                act_sync = action(self.manager, "Re-sync Table from ServiceNow", "mdi.cloud-sync")
                act_sync.triggered.connect(
                    lambda: self.manager.connection_actions.resync_servicenow_table(
                        item_data, target_name
                    )
                )
            menu.addAction(act_sync)
            self._add_refresh_actions(menu, index)
            return

        # UDS sources (read-only federated tables/views)
        if is_uds:
            menu.addAction(view_sub.menuAction())
            ds_data = item_data.get("ds_data") or {}
            stype = normalize_connector_code(ds_data.get("source_type") or ds_data.get("db_type") or "")
            if ds_data and is_flat_file(stype):
                act_schema = action(self.manager, "Customize Table and Columns", "mdi.table-edit")
                act_schema.triggered.connect(
                    lambda: self.manager.connection_dialogs.customize_data_source_schema(item)
                )
                menu.addAction(act_schema)
            menu.addSeparator()
            menu.addAction(query_act)
            menu.addSeparator()
            menu.addAction(export_act)
            menu.addAction(sql_sub.menuAction())
            self._add_refresh_actions(menu, index)
            return

        # Simple sources (e.g. CSV / Excel)
        if hide_pg_style_actions:
            menu.addAction(view_sub.menuAction())
            if is_flat_file(norm_type):
                act_schema = action(self.manager, "Customize Table and Columns", "mdi.table-edit")
                act_schema.triggered.connect(
                    lambda _checked=False, it=item, c=norm_type, t=item_data.get("table_name") or display_name: (
                        self.manager.connection_dialogs.edit_flat_file_schema_overrides(it, c, target_table=t)
                    )
                )
                menu.addAction(act_schema)
            menu.addSeparator()
            menu.addAction(query_act)
            menu.addSeparator()
            menu.addAction(export_act)
            menu.addAction(sql_sub.menuAction())
            self._add_refresh_actions(menu, index)
            return

        # Full menu mode -> Compact Scrollable Action Container
        if full_menu:
            full_actions = [
                view_sub.menuAction(),
                None,
                query_act,
                desc_act,
                quick_desc_act,
                None,
                export_act,
                sql_sub.menuAction(),
            ]
            if scripts_sub:
                full_actions.append(scripts_sub.menuAction())
            if erd_act:
                full_actions.append(erd_act)
            if refresh_act or reset_act or backup_act or restore_act or security_sub:
                full_actions.append(None)
                if refresh_act:
                    full_actions.append(refresh_act)
                if reset_act:
                    full_actions.append(reset_act)
                if backup_act:
                    full_actions.append(backup_act)
                if restore_act:
                    full_actions.append(restore_act)
                if security_sub:
                    full_actions.append(security_sub.menuAction())
            if truncate_act or truncate_cascade_act or drop_act or drop_cascade_act:
                full_actions.append(None)
                if truncate_act:
                    full_actions.append(truncate_act)
                if truncate_cascade_act:
                    full_actions.append(truncate_cascade_act)
                if drop_act:
                    full_actions.append(drop_act)
                if drop_cascade_act:
                    full_actions.append(drop_cascade_act)
            if prop_act or stat_act:
                full_actions.append(None)
                if prop_act:
                    full_actions.append(prop_act)
                if stat_act:
                    full_actions.append(stat_act)

            footer_sep = None
            if position is not None:
                footer_sep = menu.addSeparator()
                show_less_act = action(
                    self.manager,
                    "Show fewer options",
                    "mdi.unfold-less-horizontal",
                    shortcut=Shortcuts.SHOW_MORE_MENU,
                )
                show_less_act.triggered.connect(
                    lambda _=False, m=menu: self.show(position, full_menu=False, anchor_global=m.pos())
                )
                menu.addAction(show_less_act)

            # Adaptive max height based on screen (compact, never overflows),
            # or match the original compact menu height when expanding from it.
            screen = QApplication.primaryScreen()
            avail_h = screen.availableGeometry().height() if screen else 800
            max_scroll_h = max(200, min(250, int(avail_h * 0.35)))
            if anchor_size is not None:
                overhead_h = menu.sizeHint().height()
                max_scroll_h = max(150, anchor_size.height() - overhead_h)

            scroll_widget = create_scrollable_action_widget(
                menu, full_actions, max_height=max_scroll_h, min_width=260
            )
            if footer_sep is not None:
                menu.insertAction(footer_sep, scroll_widget)
            else:
                menu.addAction(scroll_widget)
            if anchor_size is not None:
                diff_h = anchor_size.height() - menu.sizeHint().height()
                if diff_h != 0:
                    scroll = scroll_widget.defaultWidget()
                    scroll.setFixedHeight(max(150, scroll.minimumHeight() + diff_h))
                    menu.removeAction(scroll_widget)
                    if footer_sep is not None:
                        menu.insertAction(footer_sep, scroll_widget)
                    else:
                        menu.addAction(scroll_widget)
            menu.inner_actions = full_actions  # type: ignore[attr-defined]

        else:
            # Compact Progressive Disclosure: top-level primary actions
            menu.addAction(view_sub.menuAction())
            menu.addSeparator()
            menu.addAction(query_act)
            if desc_act:
                menu.addAction(desc_act)
            if quick_desc_act:
                menu.addAction(quick_desc_act)
            menu.addSeparator()
            menu.addAction(export_act)
            menu.addAction(sql_sub.menuAction())
            if scripts_sub:
                menu.addAction(scripts_sub.menuAction())
            if erd_act:
                menu.addAction(erd_act)
            if refresh_act:
                menu.addSeparator()
                menu.addAction(refresh_act)
            if prop_act:
                menu.addSeparator()
                menu.addAction(prop_act)

            if position is not None:
                menu.addSeparator()
                see_all_act = action(
                    self.manager,
                    "Show more options",
                    "mdi.unfold-more-horizontal",
                    shortcut=Shortcuts.SHOW_MORE_MENU,
                )
                see_all_act.triggered.connect(
                    lambda _=False, m=menu: self.show(
                        position, full_menu=True, anchor_global=m.pos(), anchor_size=m.size()
                    )
                )
                menu.addAction(see_all_act)


    # Schema node  (e.g. "public")


    def _schema_node_menu(self, menu, item, item_data, db_type, schema_name, index):
        if db_type == "udp":
            self._add_query_tool_action(menu, item_data)
            menu.addSeparator()
            act = action(self.manager, "Refresh", "mdi.refresh", shortcut=Shortcuts.REFRESH)
            act.triggered.connect(partial(self.manager.refresh_schema_tree_item, index, collapse=False))
            menu.addAction(act)
            return

        norm_type = normalize_connector_code(db_type)
        is_postgres = norm_type in ("POSTGRES", "POSTGRESQL")
        is_sqlite = norm_type == "SQLITE"

        # 1. Tools (most used)
        self._add_query_tool_action(menu, item_data)

        if is_postgres:
            act = action(self.manager, "Search Objects", "mdi.magnify", shortcut=Shortcuts.SEARCH_OBJECTS)
            act.triggered.connect(
                lambda: self.manager.connection_actions.open_search_objects_dialog(item_data)
            )
            menu.addAction(act)

        if is_feature_enabled(self.manager, "erd_designer"):
            act = action(self.manager, "ERD for Schema", "fa6s.sitemap")
            act.triggered.connect(
                lambda: self.manager.generate_erd_for_item(item_data, f"Schema: {schema_name}")
            )
            menu.addAction(act)

        # 2. Create & DDL
        if is_postgres or is_sqlite:
            menu.addSeparator()
            create_sub = submenu(menu, "Create", "mdi.plus-circle-outline")

            act = action(self.manager, "Table", "mdi.table-plus")
            act.triggered.connect(
                lambda: self.manager.connection_actions.open_create_table_template(item_data)
            )
            create_sub.addAction(act)

            act = action(self.manager, "View", "mdi.eye-plus-outline")
            act.triggered.connect(
                lambda: self.manager.connection_actions.open_create_view_template(item_data)
            )
            create_sub.addAction(act)

            if is_postgres:
                act = action(self.manager, "CREATE Script", "mdi.script-text-outline")
                act.triggered.connect(
                    lambda: self.manager.script_generator.script_schema_as_create(item_data, schema_name)
                )
                menu.addAction(act)

        # 3. Maintenance
        menu.addSeparator()
        act = action(self.manager, "Refresh", "mdi.refresh", shortcut=Shortcuts.REFRESH)
        act.triggered.connect(partial(self.manager.refresh_schema_tree_item, index, collapse=False))
        menu.addAction(act)

        if is_postgres or is_sqlite:
            self._add_backup_restore_actions(menu, item_data)

        # 4. Destructive
        if is_postgres:
            menu.addSeparator()
            act = action(self.manager, "Drop", "mdi.delete-outline", shortcut=Shortcuts.DROP_DELETE)
            act.triggered.connect(
                lambda: self.manager.connection_actions.delete_schema(item_data, schema_name)
            )
            menu.addAction(act)

            act = action(self.manager, "Drop (Cascade)", "mdi.delete-sweep-outline")
            act.triggered.connect(
                lambda: self.manager.connection_actions.delete_schema(item_data, schema_name, cascade=True)
            )
            menu.addAction(act)

        # 5. Inspect
        menu.addSeparator()
        add_properties_statistics_actions(menu, self.manager, item_data, schema_name)


    # Schemas root  ("Schemas" group node)


    def _schemas_root_menu(self, menu, item_data, index):
        # 1. Tools
        self._add_query_tool_action(menu, item_data)

        act = action(self.manager, "Search Objects", "mdi.magnify", shortcut=Shortcuts.SEARCH_OBJECTS)
        act.triggered.connect(
            lambda: self.manager.connection_actions.open_search_objects_dialog(item_data)
        )
        menu.addAction(act)

        # 2. Create
        menu.addSeparator()
        act = action(self.manager, "Create Schema", "mdi.folder-plus-outline")
        act.triggered.connect(
            lambda: self.manager.connection_actions.open_create_schema_dialog(item_data)
        )
        menu.addAction(act)

        # 3. Maintenance
        menu.addSeparator()
        act = action(self.manager, "Refresh", "mdi.refresh", shortcut=Shortcuts.REFRESH)
        act.triggered.connect(partial(self.manager.refresh_schema_tree_item, index, collapse=False))
        menu.addAction(act)

        db_type = normalize_connector_code(item_data.get("db_type", ""))
        if not (is_flat_file(db_type) or db_type == "SERVICENOW"):
            self._add_backup_restore_actions(menu, item_data)

        # 4. Inspect
        menu.addSeparator()
        conn = item_data.get("conn_data") or {}
        add_properties_statistics_actions(
            menu, self.manager, item_data, conn.get("database") or "Schemas"
        )


    # Schema group node  (Tables, Views, Functions, Sequences, etc.)


    def _schema_group_menu(self, menu, item, item_data, index):
        group = item_data.get("group_name", "")

        # 1. Type-specific Create action
        _wired = {
            "Tables": (
                "Create Table", "mdi.table-plus",
                lambda: self.manager.connection_actions.open_create_table_template(item_data)
            ),
            "Views": (
                "Create View", "mdi.eye-plus-outline",
                lambda: self.manager.connection_actions.open_create_view_template(item_data)
            ),
            "Functions": (
                "Create Function", "mdi.function-variant",
                lambda: self.manager.connection_actions.open_create_function_dialog(item_data)
            ),
            "Trigger Functions": (
                "Create Trigger Function", "mdi.lightning-bolt-outline",
                lambda: self.manager.connection_actions.open_create_trigger_function_dialog(item_data)
            ),
            "Sequences": (
                "Create Sequence", "mdi.numeric-1-box-multiple-outline",
                lambda: self.manager.connection_actions.open_create_sequence_dialog(item_data)
            ),
            "Foreign Tables": (
                "Create Foreign Table", "mdi.table-network",
                lambda: self.manager.connection_actions.open_create_foreign_table_dialog(item_data)
            ),
            "Materialized Views": (
                "Create Materialized View", "mdi.eye-settings-outline",
                lambda: self.manager.connection_actions.open_create_materialized_view_dialog(item_data)
            ),
        }

        norm_type = normalize_connector_code(item_data.get("db_type", ""))
        is_postgres = norm_type in ("POSTGRES", "POSTGRESQL")
        is_sqlite = norm_type == "SQLITE"

        has_primary_action = False
        can_create = (
            (group in ("Tables", "Views") and (is_postgres or is_sqlite))
            or (group in _wired and is_postgres)
        )
        if can_create:
            lbl, icon, fn = _wired[group]
            act = action(self.manager, lbl, icon)
            act.triggered.connect(fn)
            menu.addAction(act)
            has_primary_action = True

        if group == "Foreign Tables" and item_data.get("ds_data"):
            act = action(self.manager, "Sync Foreign Schema", "mdi.sync")
            act.triggered.connect(
                lambda: self.manager.connection_dialogs.sync_foreign_schema(item)
            )
            menu.addAction(act)
            has_primary_action = True

        # 2. Tools
        if has_primary_action:
            menu.addSeparator()
        self._add_query_tool_action(menu, item_data)

        # 3. Maintenance
        self._add_refresh_actions(menu, index)

        # 4. Inspect
        menu.addSeparator()
        add_properties_statistics_actions(
            menu, self.manager, item_data, item_data.get("group_name") or item.text()
        )


    # Sequence


    def _sequence_menu(self, menu, item, item_data, index):
        display_name = item.text()

        self._add_query_tool_action(menu, item_data)

        menu.addSeparator()
        scripts_sub = submenu(menu, "Scripts", "mdi.script-text-outline")
        act = action(self.manager, "CREATE Script", "mdi.script-text-outline")
        act.triggered.connect(
            lambda: self.manager.script_generator.script_sequence_as_create(item_data, display_name)
        )
        scripts_sub.addAction(act)
        
        menu.addSeparator()
        act = action(self.manager, "Drop Sequence", "mdi.delete-outline", shortcut=Shortcuts.DROP_DELETE)
        act.triggered.connect(
            lambda: self.manager.connection_actions.delete_sequence(item_data, display_name)
        )
        menu.addAction(act)

        if not is_oracle(item_data.get("db_type")):
            act = action(self.manager, "Drop Sequence (Cascade)", "mdi.delete-sweep-outline")
            act.triggered.connect(
                lambda: self.manager.connection_actions.delete_sequence(item_data, display_name, cascade=True)
            )
            menu.addAction(act)

        self._add_refresh_actions(menu, index)

        menu.addSeparator()
        add_properties_statistics_actions(menu, self.manager, item_data, display_name)


    # Function / Trigger Function / Procedure / Package / Type


    def _function_menu(self, menu, item, item_data, table_type, index):
        display_name = item.text()
        label = (table_type or "Function").replace("_", " ").lower().title()

        self._add_query_tool_action(menu, item_data)

        menu.addSeparator()
        scripts_sub = submenu(menu, "Scripts", "mdi.script-text-outline")
        act = action(self.manager, "CREATE Script", "mdi.script-text-outline")
        act.triggered.connect(
            lambda: self.manager.script_generator.script_function_as_create(item_data, display_name)
        )
        scripts_sub.addAction(act)
        
        menu.addSeparator()
        act = action(self.manager, f"Drop {label}", "mdi.delete-outline", shortcut=Shortcuts.DROP_DELETE)
        act.triggered.connect(
            lambda: self.manager.connection_actions.delete_function(item_data, display_name)
        )
        menu.addAction(act)

        if not is_oracle(item_data.get("db_type")):
            act = action(self.manager, f"Drop {label} (Cascade)", "mdi.delete-sweep-outline")
            act.triggered.connect(
                lambda: self.manager.connection_actions.delete_function(item_data, display_name, cascade=True)
            )
            menu.addAction(act)

        self._add_refresh_actions(menu, index)

        menu.addSeparator()
        add_properties_statistics_actions(menu, self.manager, item_data, display_name)



    # Language


    def _language_menu(self, menu, item, item_data, index):
        display_name = item.text()

        self._add_query_tool_action(menu, item_data)

        menu.addSeparator()
        act = action(self.manager, "CREATE Script", "mdi.script-text-outline")
        act.triggered.connect(
            lambda: self.manager.script_generator.script_language_as_create(item_data, display_name)
        )
        menu.addAction(act)

        menu.addSeparator()
        act = action(self.manager, "Drop Language", "mdi.delete-outline", shortcut=Shortcuts.DROP_DELETE)
        act.triggered.connect(
            lambda: self.manager.connection_actions.delete_language(item_data, display_name)
        )
        menu.addAction(act)

        act = action(self.manager, "Drop Language (Cascade)", "mdi.delete-sweep-outline")
        act.triggered.connect(
            lambda: self.manager.connection_actions.delete_language(item_data, display_name, cascade=True)
        )
        menu.addAction(act)

        self._add_refresh_actions(menu, index)

        menu.addSeparator()
        add_properties_statistics_actions(menu, self.manager, item_data, display_name)


    # Extension (individual item)


    def _extension_menu(self, menu, item, item_data, index):
        display_name = item.text()

        self._add_query_tool_action(menu, item_data)

        menu.addSeparator()
        act = action(self.manager, "CREATE Script", "mdi.script-text-outline")
        act.triggered.connect(
            lambda: self.manager.script_generator.script_extension_as_create(item_data, display_name)
        )
        menu.addAction(act)

        menu.addSeparator()
        act = action(self.manager, "Drop Extension", "mdi.delete-outline", shortcut=Shortcuts.DROP_DELETE)
        act.triggered.connect(
            lambda: self.manager.connection_actions.drop_extension(item_data, display_name)
        )
        menu.addAction(act)

        act = action(self.manager, "Drop Extension (Cascade)", "mdi.delete-sweep-outline")
        act.triggered.connect(
            lambda: self.manager.connection_actions.drop_extension(item_data, display_name, cascade=True)
        )
        menu.addAction(act)

        self._add_refresh_actions(menu, index)

        menu.addSeparator()
        add_properties_statistics_actions(menu, self.manager, item_data, display_name)


    # language_root


    def _language_root_menu(self, menu, item_data, index):
        self._add_query_tool_action(menu, item_data)

        self._add_refresh_actions(menu, index)

        menu.addSeparator()
        add_properties_statistics_actions(menu, self.manager, item_data, "Languages")

    # extension_root

    def _extension_root_menu(self, menu, item_data, index):
        self._add_query_tool_action(menu, item_data)

        self._add_refresh_actions(menu, index)

        menu.addSeparator()
        add_properties_statistics_actions(menu, self.manager, item_data, "Extensions")


    # FDW root

    def _fdw_root_menu(self, menu, item_data, db_type, index):

        menu.addSeparator()
        act = action(self.manager, "Refresh", "mdi.refresh", shortcut=Shortcuts.REFRESH)
        act.triggered.connect(partial(self.manager.refresh_schema_tree_item, index, collapse=False))
        menu.addAction(act)
        
        act = action(self.manager, "Reset Tree", "mdi.arrow-collapse-all")
        act.triggered.connect(partial(self.manager.refresh_schema_tree_item, index, collapse=True))
        menu.addAction(act)

        menu.addSeparator()
        self._add_query_tool_action(menu, item_data)

        menu.addSeparator()
        add_properties_statistics_actions(menu, self.manager, item_data, "Foreign Data Wrappers")


    # FDW node

    def _fdw_menu(self, menu, item_data, index):
        fdw_name = item_data.get("fdw_name", "")

        menu.addSeparator()
        act = action(self.manager, "Drop Foreign Data Wrapper", "mdi.delete-outline", shortcut=Shortcuts.DROP_DELETE)
        act.triggered.connect(
            lambda: self.manager.connection_actions.drop_fdw(item_data)
        )
        menu.addAction(act)

        act = action(self.manager, "Drop Foreign Data Wrapper (Cascade)", "mdi.delete-sweep-outline")
        act.triggered.connect(
            lambda: self.manager.connection_actions.drop_fdw(item_data, cascade=True)
        )
        menu.addAction(act)

        menu.addSeparator()
        act = action(self.manager, "CREATE Script", "mdi.script-text-outline")
        act.triggered.connect(
            lambda: self.manager.script_generator.script_fdw_as_create(item_data, fdw_name)
        )
        menu.addAction(act)

        self._add_refresh_actions(menu, index)

        menu.addSeparator()
        self._add_query_tool_action(menu, item_data)

        menu.addSeparator()
        add_properties_statistics_actions(
            menu, self.manager, item_data, item_data.get("fdw_name", "Foreign Data Wrapper")
        )

    # Foreign Server

    def _foreign_server_menu(self, menu, item, item_data, index):
        if item_data.get("ds_data"):
            act = action(self.manager, "Sync Foreign Schema", "mdi.sync")
            act.triggered.connect(
                lambda: self.manager.connection_dialogs.sync_foreign_schema(item)
            )
            menu.addAction(act)
            menu.addSeparator()

        act = action(self.manager, "Drop Foreign Server", "mdi.delete-outline", shortcut=Shortcuts.DROP_DELETE)
        act.triggered.connect(
            lambda: self.manager.connection_actions.drop_foreign_server(item_data)
        )
        menu.addAction(act)

        act = action(self.manager, "Drop Foreign Server (Cascade)", "mdi.delete-sweep-outline")
        act.triggered.connect(
            lambda: self.manager.connection_actions.drop_foreign_server(item_data, cascade=True)
        )
        menu.addAction(act)

        menu.addSeparator()
        act = action(self.manager, "CREATE Script", "mdi.script-text-outline")
        act.triggered.connect(
            lambda: self.manager.script_generator.script_server_as_create(item_data, item_data.get("server_name", ""))
        )
        menu.addAction(act)

        menu.addSeparator()
        self._add_query_tool_action(menu, item_data)

        self._add_refresh_actions(menu, index)

        menu.addSeparator()
        add_properties_statistics_actions(
            menu, self.manager, item_data, item_data.get("server_name", "Foreign Server")
        )


    # User Mapping

    def _user_mapping_menu(self, menu, item_data, index):
        act = action(self.manager, "Drop User Mapping", "mdi.delete-outline", shortcut=Shortcuts.DROP_DELETE)
        act.triggered.connect(
            lambda: self.manager.connection_actions.drop_user_mapping(item_data)
        )
        menu.addAction(act)

        act = action(self.manager, "Drop User Mapping (Cascade)", "mdi.delete-sweep-outline")
        act.triggered.connect(
            lambda: self.manager.connection_actions.drop_user_mapping(item_data, cascade=True)
        )
        menu.addAction(act)

        menu.addSeparator()
        act = action(self.manager, "CREATE Script", "mdi.script-text-outline")
        act.triggered.connect(
            lambda: self.manager.script_generator.script_user_mapping_as_create(item_data, item_data.get("user_name", ""))
        )
        menu.addAction(act)

        menu.addSeparator()
        self._add_query_tool_action(menu, item_data)

        self._add_refresh_actions(menu, index)

        menu.addSeparator()
        add_properties_statistics_actions(
            menu, self.manager, item_data, item_data.get("user_name", "User Mapping")
        )

    # Data Source (UDS)

    def _data_source_menu(self, menu, item, item_data, index):
        self._add_query_tool_action(menu, item_data)

        act = action(self.manager, "Edit Data Source", "mdi.square-edit-outline")
        act.triggered.connect(
            lambda: self.manager.connection_dialogs.edit_data_source(item)
        )
        menu.addAction(act)

        act = action(self.manager, "Delete Data Source", "mdi.delete-outline")
        act.triggered.connect(
            lambda: self.manager.connection_dialogs.delete_data_source(item)
        )
        menu.addAction(act)

        self._add_refresh_actions(menu, index)

    # Unified Views Root (UDS)

    def _unified_views_root_menu(self, menu, item, item_data, index):
        if is_feature_enabled(self.manager, "unified_data_source") and CreateUnifiedViewDialog is not None:
            act = action(self.manager, "Create Unified View", "mdi.view-grid-plus-outline")
            act.triggered.connect(partial(self._open_create_unified_view, item_data, index))
            menu.addAction(act)
        self._add_refresh_actions(menu, index)

    def _unified_view_menu(self, menu, item, item_data, index):
        display_name = item.text()
        view_sub = self._create_view_data_submenu(menu, item_data, display_name, read_only=True)
        menu.addMenu(view_sub)

        act = action(self.manager, "Query Tool", "msc.file-code", shortcut=Shortcuts.QUERY_TOOL)
        act.triggered.connect(lambda: self.manager.connection_actions.open_query_tool(item_data))
        menu.addAction(act)

        if (
            is_feature_enabled(self.manager, "unified_data_source")
            and CreateUnifiedViewDialog is not None
            and bool(item_data.get("is_virtual", False))
        ):
            edit_act = action(self.manager, "Edit Unified View", "mdi.square-edit-outline")
            edit_act.triggered.connect(partial(self._open_edit_unified_view, item_data, index))
            menu.addAction(edit_act)

        menu.addSeparator()
        self._add_refresh_actions(menu, index)

        menu.addSeparator()
        del_act = action(self.manager, "Delete Unified View", "mdi.delete-outline")
        del_act.triggered.connect(partial(self._delete_unified_view, item_data, index, display_name))
        menu.addAction(del_act)

    def _delete_unified_view(self, item_data, index, display_name: str):
        conn_data = (item_data or {}).get("conn_data") or {}
        conn_id = conn_data.get("id")
        v_name = item_data.get("table_name") or display_name
        v_schema = item_data.get("schema_name") or "main"
        is_virtual = bool(item_data.get("is_virtual", False))
        obj_type = (item_data.get("object_type") or "VIEW").upper()

        confirmed = ConfirmDialog.confirm(
            parent=self.manager,
            title="Delete Unified View",
            message=f"Are you sure you want to delete '{display_name}'?",
            confirm_text="Delete",
            cancel_text="Cancel",
            kind="danger",
        )
        if not confirmed:
            return

        uds_conn = None
        deleted = False
        try:
            if is_virtual:
                db.delete_unified_view(conn_id, v_name, v_schema)
            else:
                session_cfg = dict(conn_data)
                session_cfg["storage_mode"] = "persistent"
                uds_conn, _ = DuckDBManager.create_uds_session(session_cfg, data_sources=[])
                uds_conn.execute(
                    build_drop_unified_object_sql(v_schema, v_name, is_table=(obj_type == "TABLE"))
                )
            deleted = True
        except Exception as exc:
            ToastNotification.show_toast(self.manager, f"Failed to delete Unified View: {exc}", kind="error")
        finally:
            if uds_conn is not None:
                try:
                    uds_conn.close()
                except Exception:
                    pass

        if not deleted:
            return

        ToastNotification.show_toast(self.manager, f"Unified View '{display_name}' deleted.", kind="success")

        uds_model = getattr(self.manager, "_schema_tree_model", None)
        if uds_model is not None and self.manager.schema_tree.model() is uds_model:
            uds_model.remove_unified_view(v_name, v_schema)

        schema_cache = getattr(self.manager, "_uds_schema_cache", None)
        if isinstance(schema_cache, dict) and conn_id in schema_cache:
            cached_views = schema_cache[conn_id].get("unified_views")
            if isinstance(cached_views, list):
                target_name = str(v_name or "").strip().lower()
                target_schema = str(v_schema or "main").strip().lower()
                filtered_views = []
                for cached_view in cached_views:
                    cached_name = str(cached_view.get("view_name") or "").strip().lower()
                    cached_schema = str(cached_view.get("schema_name") or "main").strip().lower()
                    if cached_name == target_name and cached_schema == target_schema:
                        continue
                    filtered_views.append(cached_view)
                schema_cache[conn_id]["unified_views"] = filtered_views

        parent_idx = index.parent()
        if parent_idx.isValid():
            self.manager.refresh_schema_tree_item(parent_idx, False)

    def _open_create_unified_view(self, item_data, index):
        if CreateUnifiedViewDialog is None:
            return
        conn_data = (item_data or {}).get("conn_data") or {}
        conn_id = conn_data.get("id")
        schema_cache = getattr(self.manager, "_uds_schema_cache", {})
        cached_data = schema_cache.get(conn_id) if conn_id is not None else None
        if not cached_data:
            cached_data = getattr(self.manager, "last_uds_schema_data", None)
        dlg = CreateUnifiedViewDialog(
            conn_data=conn_data,
            parent=self.manager,
            cached_schema_data=cached_data,
        )
        if dlg.exec():
            self.manager.refresh_schema_tree_item(index, False)

    def _open_edit_unified_view(self, item_data, index):
        if CreateUnifiedViewDialog is None:
            return
        conn_data = (item_data or {}).get("conn_data") or {}
        conn_id = conn_data.get("id")
        schema_cache = getattr(self.manager, "_uds_schema_cache", {})
        cached_data = schema_cache.get(conn_id) if conn_id is not None else None
        if not cached_data:
            cached_data = getattr(self.manager, "last_uds_schema_data", None)

        view_name = item_data.get("table_name") or ""
        schema_name = item_data.get("schema_name") or "main"
        select_sql = item_data.get("select_sql") or ""
        if not select_sql and conn_id:
            for uv in db.get_unified_views_by_connection(conn_id):
                if (
                    str(uv.get("view_name", "")).lower() == view_name.lower()
                    and str(uv.get("schema_name", "main")).lower() == schema_name.lower()
                ):
                    select_sql = uv.get("select_sql") or ""
                    break

        dlg = CreateUnifiedViewDialog(
            conn_data=conn_data,
            parent=self.manager,
            initial_view_name=view_name,
            cached_schema_data=cached_data,
            initial_schema_name=schema_name,
            initial_select_sql=select_sql,
            is_edit_mode=True,
        )
        if dlg.exec():
            parent_idx = index.parent()
            if parent_idx.isValid():
                self.manager.refresh_schema_tree_item(parent_idx, False)
            else:
                self.manager.refresh_schema_tree_item(index, False)
