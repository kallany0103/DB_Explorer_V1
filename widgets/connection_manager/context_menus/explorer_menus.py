# widgets/connection_manager/context_menus/explorer_menus.py
"""Modular context menu builder for the Object Explorer (top QTreeView)."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMenu
from db.connectors import normalize_connector_code
from ui.feature_flags import is_feature_enabled
from ui.icons import AppIcons
from ui.shortcuts import Shortcuts
from widgets.connection_manager.context_menus._helpers import action, add_properties_statistics_actions, submenu
from widgets.connection_manager.menu_style import apply_menu_style

class ExplorerMenuBuilder:
    def __init__(self, manager):
        self.manager = manager

    def show(self, pos):
        proxy_index = self.manager.tree.indexAt(pos)
        if not proxy_index.isValid():
            return

        source_index = self.manager.proxy_model.mapToSource(proxy_index)
        item = self.manager.model.itemFromIndex(source_index)
        node_type = self.manager.get_node_type(item)

        menu = QMenu()
        apply_menu_style(menu)

        if node_type == "DATA_CONNECTORS":
            self._data_connectors_menu(menu, source_index)
        elif node_type == "TYPE":
            self._connection_type_menu(menu, item)
        elif node_type == "GROUP":
            self._connection_group_menu(menu, item)
        elif node_type == "CONNECTION":
            self._connection_menu(menu, item, source_index)
        elif node_type == "DATA_SOURCE":
            self._data_source_menu(menu, item, source_index)
        elif node_type == "OBJECT":
            self._object_menu(menu, item, source_index)

        if not menu.isEmpty():
            menu.exec(self.manager.tree.viewport().mapToGlobal(pos))

    def _data_connectors_menu(self, menu, source_index):
        act = action(self.manager, "New Connection", AppIcons.NEW_CONNECTION[0])
        act.triggered.connect(self.manager.connection_dialogs.add_new_connection_flow)
        menu.addAction(act)

        menu.addSeparator()
        refresh_act = action(self.manager, "Refresh", AppIcons.REFRESH[0])
        refresh_act.triggered.connect(lambda: self.manager._full_refresh())
        menu.addAction(refresh_act)

        menu.addSeparator()
        proxy_index = self.manager.proxy_model.mapFromSource(source_index)
        is_expanded = proxy_index.isValid() and self.manager.tree.isExpanded(proxy_index)
        if is_expanded:
            toggle_act = action(self.manager, "Collapse All", "mdi6.arrow-collapse-vertical")
            toggle_act.triggered.connect(lambda: self._set_subtree_expanded(source_index, False))
        else:
            toggle_act = action(self.manager, "Expand All", "mdi6.arrow-expand-vertical")
            toggle_act.triggered.connect(lambda: self._set_subtree_expanded(source_index, True))
        menu.addAction(toggle_act)

    def _set_subtree_expanded(self, source_index, expanded: bool):
        proxy_index = self.manager.proxy_model.mapFromSource(source_index)
        if not proxy_index.isValid():
            return
        tree = self.manager.tree
        proxy = self.manager.proxy_model

        def _toggle(idx):
            tree.setExpanded(idx, expanded)
            for row in range(proxy.rowCount(idx)):
                _toggle(proxy.index(row, 0, idx))

        _toggle(proxy_index)

    def _connection_type_menu(self, menu, item):
        act = action(self.manager, "New Connection Group", "mdi.folder-plus-outline")
        act.triggered.connect(lambda: self.manager.connection_dialogs.add_connection_group(item))
        menu.addAction(act)

    def _connection_group_menu(self, menu, item):
        parent_item = item.parent()
        raw_code = parent_item.data(Qt.ItemDataRole.UserRole) if parent_item else None
        code = normalize_connector_code(raw_code)

        _NEW_CONN_ACTIONS = {
            "POSTGRES": ("New PostgreSQL Connection", "mdi.database-plus", "add_postgres_connection"),
            "SQLITE": ("New SQLite Connection", "mdi.database-plus", "add_sqlite_connection"),
            "ORACLE_DB": ("New Oracle Connection", "mdi.database-plus", "add_oracle_connection"),
            "ORACLE_FA": ("New Oracle Connection", "mdi.database-plus", "add_oracle_connection"),
            "CSV": ("New CSV Connection", "mdi.file-plus-outline", "add_csv_connection"),
            "EXCEL": ("New Excel Connection", "mdi.file-excel-outline", "add_excel_connection"),
            "SERVICENOW": ("New ServiceNow Connection", "mdi.cloud-plus-outline", "add_servicenow_connection"),
            "SALESFORCE": ("New Salesforce Connection", "mdi.cloud-plus-outline", "add_salesforce_connection"),
            "UDP": ("New UDP", "mdi.database-plus", "add_uds_connection"),
        }
        entry = _NEW_CONN_ACTIONS.get(code)
        if entry is not None:
            label, icon_key, method_name = entry
            act = action(self.manager, label, icon_key)
            act.triggered.connect(lambda: getattr(self.manager.connection_dialogs, method_name)(item))
            menu.addAction(act)
        
        menu.addSeparator()
        act = action(self.manager, "Edit Connection Group", "mdi.folder-edit-outline")
        act.triggered.connect(lambda: self.manager.connection_dialogs.edit_connection_group(item))
        menu.addAction(act)
        
        act = action(self.manager, "Delete Connection Group", "mdi.folder-remove-outline")
        act.triggered.connect(lambda: self.manager.connection_dialogs.delete_connection_group(item))
        menu.addAction(act)

    # def _connection_menu(self, menu, item, index):
    #     conn_data = item.data(Qt.ItemDataRole.UserRole)
        
    #     act = action(self.manager, "Query Tool", "mdi.database-search", shortcut=Shortcuts.QUERY_TOOL)
    #     act.triggered.connect(lambda: self.manager.connection_actions.open_query_tool(item))
    #     menu.addAction(act)
        
    #     parent_item = item.parent()
    #     grandparent_item = parent_item.parent() if parent_item else None
    #     code = grandparent_item.data(Qt.ItemDataRole.UserRole) if grandparent_item else None
        
    #     if code == 'POSTGRES':
    #         act = action(self.manager, "PSQL Tool", "mdi.console")
    #         act.triggered.connect(lambda: self.manager.connection_actions.open_psql_tool(conn_data))
    #         menu.addAction(act)
        
    #     menu.addSeparator()
        
    #     # Search Objects Dialog
    #     act = action(self.manager, "Search Objects...", "mdi.magnify", shortcut=Shortcuts.SEARCH_OBJECTS)
    #     act.triggered.connect(lambda: self.manager.connection_actions.open_search_objects_dialog(conn_data))
    #     menu.addAction(act)
        
    #     menu.addSeparator()
        
    #     act = action(self.manager, "ERD for Database", "fa6s.sitemap")
    #     act.triggered.connect(lambda: self.manager.generate_erd(item))
    #     menu.addAction(act)
        
    #     menu.addSeparator()
    #     conn_inspector = dict(conn_data) if conn_data else {}
    #     conn_inspector.setdefault("type", "connection")
    #     conn_inspector.setdefault("name", item.text())
    #     add_properties_statistics_actions(menu, self.manager, conn_inspector, item.text())

    #     parent_item = item.parent()
    #     grandparent_item = parent_item.parent() if parent_item else None
    #     code = grandparent_item.data(Qt.ItemDataRole.UserRole) if grandparent_item else None
    #     if code == 'SQLITE' and conn_data and conn_data.get("db_path"):
    #         act = action(self.manager, "Edit Connection", "mdi.pencil-outline")
    #         act.triggered.connect(lambda: self.manager.connection_dialogs.edit_connection(item))
    #         menu.addAction(act)
    #     elif code == 'POSTGRES' and conn_data and conn_data.get("host"):
    #         act = action(self.manager, "Edit Connection", "mdi.pencil-outline")
    #         act.triggered.connect(lambda: self.manager.connection_dialogs.edit_pg_connection(item))
    #         menu.addAction(act)
    #     elif code in ['ORACLE_FA', 'ORACLE_DB']:
    #         act = action(self.manager, "Edit Connection", "mdi.pencil-outline")
    #         act.triggered.connect(lambda: self.manager.connection_dialogs.edit_oracle_connection(item))
    #         menu.addAction(act)
    #     elif code == 'CSV' and conn_data and conn_data.get("db_path"):
    #         act = action(self.manager, "Edit Connection", "mdi.pencil-outline")
    #         act.triggered.connect(lambda: self.manager.connection_dialogs.edit_csv_connection(item))
    #         menu.addAction(act)
    #     elif code == 'SERVICENOW':
    #         act = action(self.manager, "Edit Connection", "mdi.pencil-outline")
    #         act.triggered.connect(lambda: self.manager.connection_dialogs.edit_servicenow_connection(item))
    #         menu.addAction(act)
            
    #     elif code == 'UDS':
    #         act = action(self.manager,"Edit Unified Data Source","mdi.pencil-outline")
    #         act.triggered.connect(lambda: self.manager.connection_dialogs.edit_uds_connection(item))
    #         menu.addAction(act)
        
    #     menu.addSeparator()
        
    #     # Refresh Logic (Targeted)
    #     act = action(self.manager, "Refresh", "mdi.refresh", shortcut=Shortcuts.REFRESH)
    #     act.triggered.connect(lambda: self.manager.refresh_object_explorer(index, collapse=False))
    #     menu.addAction(act)
        
    #     act = action(self.manager, "Reset Tree", "mdi.arrow-collapse-all")
    #     act.triggered.connect(lambda: self.manager.refresh_object_explorer(index, collapse=True))
    #     menu.addAction(act)
        
    #     menu.addSeparator()
    #     act = action(self.manager, "Delete Connection", "mdi.delete-outline", shortcut=Shortcuts.DROP_DELETE)
    #     act.triggered.connect(lambda: self.manager.delete_connection(item))
    #     menu.addAction(act)
    
    
    def _connection_menu(self, menu, item, index):
        conn_data = item.data(Qt.ItemDataRole.UserRole)

        # Resolve connection type code early — used by Terminal submenu and UDS branch
        connection_item = item
        parent_item = connection_item.parent()
        grandparent_item = parent_item.parent() if parent_item else None
        raw_code = grandparent_item.data(Qt.ItemDataRole.UserRole) if grandparent_item else None
        code = normalize_connector_code(raw_code)

        act = action(self.manager, "Query Tool", "msc.file-code", shortcut=Shortcuts.QUERY_TOOL)
        act.triggered.connect(lambda: self.manager.connection_actions.open_query_tool(item))
        menu.addAction(act)

        # Terminal submenu — show only enabled terminal tools (not for UDP/CSV/EXCEL/SERVICENOW/SQLITE)
        psql_on = is_feature_enabled(self.manager, "terminal_psql")
        sqlplus_on = is_feature_enabled(self.manager, "terminal_sqlplus")
        if code not in ("UDP", "CSV", "EXCEL", "SERVICENOW", "SQLITE") and (psql_on or sqlplus_on):
            term_sub = submenu(menu, "Terminal", "mdi.console")

            if psql_on:
                psql_act = action(self.manager, "PSQL Tool", "mdi.console")
                psql_act.setEnabled(code == "POSTGRES")
                psql_act.triggered.connect(lambda: self.manager.connection_actions.open_psql_tool(conn_data))
                term_sub.addAction(psql_act)

            if sqlplus_on:
                sqlplus_act = action(self.manager, "SQL*Plus Tool", "mdi.database-cog")
                sqlplus_act.setEnabled(code in ("ORACLE_DB", "ORACLE_FA"))
                sqlplus_act.triggered.connect(lambda: self.manager.connection_actions.open_sqlplus_tool(conn_data))
                term_sub.addAction(sqlplus_act)
        
        # parent_item = item.parent()
        # grandparent_item = parent_item.parent() if parent_item else None
        # code = grandparent_item.data(Qt.ItemDataRole.UserRole) if grandparent_item else None
        
        # if code == "UDS":
        #     act = action(self.manager, "Add Data Source", "mdi.database-plus")
        #     act.triggered.connect(lambda: self.manager.connection_dialogs.add_data_source(item))
        #     menu.addAction(act)
     
        # connection_item, parent_item, grandparent_item, code resolved at method top
        
        if code == "UDP":
            act = action(self.manager, "Add Data Source", "mdi.database-plus")
            act.triggered.connect(
                lambda _, it=connection_item: self.manager.connection_dialogs.add_data_source(it)
            )
            menu.addAction(act)    
            
            act = action(self.manager,"Edit UDP","mdi.pencil-outline")
            act.triggered.connect(lambda: self.manager.connection_dialogs.edit_uds_connection(item))
            menu.addAction(act)

            if is_feature_enabled(self.manager, "terminal_psql"):
                act = action(self.manager, "USQL Tool", "mdi.console")
                act.triggered.connect(lambda: self.manager.connection_actions.open_usql_tool(conn_data))
                menu.addAction(act)

            menu.addSeparator()

            act = action(self.manager,"Refresh","mdi.refresh",shortcut=Shortcuts.REFRESH)
            act.triggered.connect(lambda: self.manager.refresh_object_explorer(index, collapse=False))
            menu.addAction(act)

            menu.addSeparator()

            act = action(self.manager,"Delete UDP","mdi.delete-outline",shortcut=Shortcuts.DROP_DELETE)
            act.triggered.connect(lambda: self.manager.delete_connection(item))
            menu.addAction(act)

            return

        if code in ("CSV", "EXCEL"):
            menu.addSeparator()

            act = action(self.manager, "Search Objects", "mdi.magnify", shortcut=Shortcuts.SEARCH_OBJECTS)
            act.triggered.connect(lambda: self.manager.connection_actions.open_search_objects_dialog(conn_data))
            menu.addAction(act)

            menu.addSeparator()

            if conn_data and (conn_data.get("db_path") or conn_data.get("file_path")):
                act = action(self.manager, "Customize Table and Columns", "mdi.table-edit")
                act.triggered.connect(
                    lambda _, it=item, c=code: self.manager.connection_dialogs.edit_flat_file_schema_overrides(it, c)
                )
                menu.addAction(act)

                act = action(self.manager, "Edit Connection", "mdi.pencil-outline")
                edit_fn = (
                    self.manager.connection_dialogs.edit_csv_connection
                    if code == "CSV"
                    else self.manager.connection_dialogs.edit_excel_connection
                )
                act.triggered.connect(lambda _, it=item, fn=edit_fn: fn(it))
                menu.addAction(act)

            menu.addSeparator()

            act = action(self.manager, "Refresh", "mdi.refresh", shortcut=Shortcuts.REFRESH)
            act.triggered.connect(lambda: self.manager.refresh_object_explorer(index, collapse=False))
            menu.addAction(act)

            menu.addSeparator()

            act = action(self.manager, "Delete Connection", "mdi.delete-outline", shortcut=Shortcuts.DROP_DELETE)
            act.triggered.connect(lambda: self.manager.delete_connection(item))
            menu.addAction(act)

            return
        
        if code in ("SERVICENOW", "SALESFORCE"):
            menu.addSeparator()

            act = action(self.manager, "Search Objects", "mdi.magnify", shortcut=Shortcuts.SEARCH_OBJECTS)
            act.triggered.connect(lambda: self.manager.connection_actions.open_search_objects_dialog(conn_data))
            menu.addAction(act)

            menu.addSeparator()

            act = action(self.manager, "Edit Connection", "mdi.pencil-outline")
            if code == "SALESFORCE":
                act.triggered.connect(lambda: self.manager.connection_dialogs.edit_salesforce_connection(item))
            else:
                act.triggered.connect(lambda: self.manager.connection_dialogs.edit_servicenow_connection(item))
            menu.addAction(act)

            menu.addSeparator()

            act = action(self.manager, "Refresh", "mdi.refresh", shortcut=Shortcuts.REFRESH)
            act.triggered.connect(lambda: self.manager.refresh_object_explorer(index, collapse=False))
            menu.addAction(act)

            menu.addSeparator()

            act = action(self.manager, "Delete Connection", "mdi.delete-outline", shortcut=Shortcuts.DROP_DELETE)
            act.triggered.connect(lambda: self.manager.delete_connection(item))
            menu.addAction(act)

            return

        if code != "SQLITE":
            menu.addSeparator()

            # Search Objects Dialog
            act = action(self.manager, "Search Objects", "mdi.magnify", shortcut=Shortcuts.SEARCH_OBJECTS)
            act.triggered.connect(lambda: self.manager.connection_actions.open_search_objects_dialog(conn_data))
            menu.addAction(act)
        
        if is_feature_enabled(self.manager, "erd_designer"):
            menu.addSeparator()
            act = action(self.manager, "ERD for Database", "fa6s.sitemap")
            act.triggered.connect(lambda: self.manager.generate_erd(item))
            menu.addAction(act)
        
        menu.addSeparator()
        conn_inspector = dict(conn_data) if conn_data else {}
        conn_inspector.setdefault("type", "connection")
        conn_inspector.setdefault("name", item.text())
        add_properties_statistics_actions(menu, self.manager, conn_inspector, item.text())

        if is_feature_enabled(self.manager, "backup_restore"):
            menu.addSeparator()
            act = action(self.manager, "Backup", "mdi.backup-restore")
            act.triggered.connect(lambda: self.manager.connection_actions.open_backup_dialog(conn_data))
            menu.addAction(act)

            act = action(self.manager, "Restore", "mdi.database-import")
            act.triggered.connect(lambda: self.manager.connection_actions.open_restore_dialog(conn_data))
            menu.addAction(act)

        parent_item = item.parent()
        grandparent_item = parent_item.parent() if parent_item else None
        raw_code = grandparent_item.data(Qt.ItemDataRole.UserRole) if grandparent_item else None
        code = normalize_connector_code(raw_code)
        if code == 'SQLITE' and conn_data and conn_data.get("db_path"):
            act = action(self.manager, "Edit Connection", "mdi.pencil-outline")
            act.triggered.connect(lambda: self.manager.connection_dialogs.edit_connection(item))
            menu.addAction(act)
        elif code == 'POSTGRES' and conn_data and conn_data.get("host"):
            act = action(self.manager, "Edit Connection", "mdi.pencil-outline")
            act.triggered.connect(lambda: self.manager.connection_dialogs.edit_pg_connection(item))
            menu.addAction(act)
        elif code in ['ORACLE_FA', 'ORACLE_DB']:
            act = action(self.manager, "Edit Connection", "mdi.pencil-outline")
            act.triggered.connect(lambda: self.manager.connection_dialogs.edit_oracle_connection(item))
            menu.addAction(act)
        elif code == 'CSV' and conn_data and conn_data.get("db_path"):
            act = action(self.manager, "Edit Connection", "mdi.pencil-outline")
            act.triggered.connect(lambda: self.manager.connection_dialogs.edit_csv_connection(item))
            menu.addAction(act)
        elif code == 'EXCEL' and conn_data and conn_data.get("db_path"):
            act = action(self.manager, "Edit Connection", "mdi.pencil-outline")
            act.triggered.connect(lambda: self.manager.connection_dialogs.edit_excel_connection(item))
            menu.addAction(act)
        elif code == 'SERVICENOW':
            act = action(self.manager, "Edit Connection", "mdi.pencil-outline")
            act.triggered.connect(lambda: self.manager.connection_dialogs.edit_servicenow_connection(item))
            menu.addAction(act)
            
        # elif code == 'UDS':
        #     act = action(self.manager,"Edit Unified Data Source","mdi.pencil-outline")
        #     act.triggered.connect(lambda: self.manager.connection_dialogs.edit_uds_connection(item))
        #     menu.addAction(act)

        # if code in ('POSTGRES'):
        #     act = action(self.manager, "Update Saved Password...", "mdi.key-outline")
        #     act.triggered.connect(lambda: self.manager.connection_dialogs.change_connection_password(item))
        #     menu.addAction(act)



        
        menu.addSeparator()
        
        # Refresh Logic (Targeted)
        act = action(self.manager, "Refresh", "mdi.refresh", shortcut=Shortcuts.REFRESH)
        act.triggered.connect(lambda: self.manager.refresh_object_explorer(index, collapse=False))
        menu.addAction(act)
        
        menu.addSeparator()
        act = action(self.manager, "Delete Connection", "mdi.delete-outline", shortcut=Shortcuts.DROP_DELETE)
        act.triggered.connect(lambda: self.manager.delete_connection(item))
        menu.addAction(act)
    
    def _object_menu(self, menu, item, index):
        item_data = item.data(Qt.ItemDataRole.UserRole)
        if not item_data:
            return
        
        display_name = item.text()
        table_type = item_data.get('table_type', 'TABLE').upper()
        is_view = "VIEW" in table_type
        
        # View/Edit Data submenu
        view_sub = submenu(menu, "View/Edit Data", "mdi.table-eye")
        
        act = action(self.manager, "All Rows", "mdi.table-row")
        act.triggered.connect(lambda: self.manager.connection_actions.query_table_rows(item_data, display_name, limit=None, execute_now=True))
        view_sub.addAction(act)
        
        act = action(self.manager, "First 100 Rows", "mdi.table-row")
        act.triggered.connect(lambda: self.manager.connection_actions.query_table_rows(item_data, display_name, limit=100, execute_now=True))
        view_sub.addAction(act)
        
        act = action(self.manager, "Count Rows", "mdi.counter")
        act.triggered.connect(lambda: self.manager.connection_actions.count_table_rows(item_data, display_name))
        view_sub.addAction(act)

        menu.addSeparator()
        act = action(self.manager, "Query Tool", "msc.file-code", shortcut=Shortcuts.QUERY_TOOL)
        act.triggered.connect(lambda: self.manager.connection_actions.open_query_tool(item_data))
        menu.addAction(act)

        menu.addSeparator()
        scripts_sub = submenu(menu, "Scripts", "mdi.script-text-outline")
        act = action(self.manager, "CREATE Script", "mdi.script-text-outline")
        act.triggered.connect(lambda: self.manager.script_generator.script_table_as_create(item_data, display_name))
        scripts_sub.addAction(act)
        
        act = action(self.manager, "SELECT Script", "mdi.script-text-outline")
        act.triggered.connect(lambda: self.manager.script_generator.script_table_as_select(item_data, display_name))
        scripts_sub.addAction(act)

        menu.addSeparator()
        if not is_view:
            act = action(self.manager, "Truncate", "mdi.eraser")
            act.triggered.connect(lambda: self.manager.connection_actions.truncate_table(item_data, display_name))
            menu.addAction(act)

        act = action(self.manager, "Drop", "mdi.delete-outline", shortcut=Shortcuts.DROP_DELETE)
        act.triggered.connect(lambda: self.manager.connection_actions.delete_table(item_data, display_name))
        menu.addAction(act)
        
        menu.addSeparator()
        add_properties_statistics_actions(menu, self.manager, item_data, display_name)

        menu.addSeparator()
        act = action(self.manager, "Refresh", "mdi.refresh", shortcut=Shortcuts.REFRESH)
        act.triggered.connect(lambda: self.manager.refresh_object_explorer(index, collapse=False))
        menu.addAction(act)

    def _data_source_menu(self, menu, item, index):
        ds_data = item.data(Qt.ItemDataRole.UserRole) or {}

        act = action(self.manager, "Query Tool", "msc.file-code", shortcut=Shortcuts.QUERY_TOOL)
        act.triggered.connect(lambda: self.manager.connection_actions.open_query_tool(ds_data))
        menu.addAction(act)

        act = action(self.manager, "Edit Data Source", "mdi.pencil-outline")
        act.triggered.connect(lambda: self.manager.connection_dialogs.edit_data_source(item))
        menu.addAction(act)

        menu.addSeparator()

        act = action(self.manager, "Refresh", "mdi.refresh", shortcut=Shortcuts.REFRESH)
        act.triggered.connect(lambda: self.manager.refresh_object_explorer(index, collapse=False))
        menu.addAction(act)

        menu.addSeparator()

        act = action(self.manager, "Delete Data Source", "mdi.delete-outline", shortcut=Shortcuts.DROP_DELETE)
        act.triggered.connect(lambda: self.manager.connection_dialogs.delete_data_source(item))
        menu.addAction(act)

