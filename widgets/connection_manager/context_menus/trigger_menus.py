# widgets/connection_manager/context_menus/trigger_menus.py
"""Modular context menu builder for Triggers."""

from functools import partial
from ui.feature_flags import is_feature_enabled
from ui.shortcuts import Shortcuts
from widgets.connection_manager.context_menus._helpers import action, add_properties_statistics_actions, submenu



class TriggerMenuBuilder:
    def __init__(self, manager):
        self.manager = manager

    def build_group_menu(self, menu, item, item_data, index):
        """Context menu for the 'Triggers (N)' group folder under a table."""

        # Create submenu
        create_sub = submenu(menu, "Create", "mdi.plus-circle-outline")
        act = action(self.manager, "Trigger", "mdi.lightning-bolt-outline")
        act.triggered.connect(
            lambda: self.manager.connection_actions.open_create_trigger_dialog(item_data)
        )
        create_sub.addAction(act)

        menu.addSeparator()
        act = action(self.manager, "Refresh", "mdi.refresh", shortcut=Shortcuts.REFRESH)
        act.triggered.connect(partial(self.manager.refresh_schema_tree_item, index, collapse=False))
        menu.addAction(act)
        
        act = action(self.manager, "Reset Tree", "mdi.arrow-collapse-all")
        act.triggered.connect(partial(self.manager.refresh_schema_tree_item, index, collapse=True))
        menu.addAction(act)

        act = action(self.manager, "Search Objects", "mdi.magnify", shortcut=Shortcuts.SEARCH_OBJECTS)
        act.triggered.connect(
            lambda: self.manager.connection_actions.open_search_objects_dialog(item_data)
        )
        menu.addAction(act)

        menu.addSeparator()
        if is_feature_enabled(self.manager, "terminal_psql"):
            act = action(self.manager, "PSQL Tool", "mdi.console")
            act.triggered.connect(
                lambda: self.manager.connection_actions.open_usql_tool(item_data)
            )
            menu.addAction(act)

        act = action(self.manager, "Query Tool", "msc.file-code", shortcut=Shortcuts.QUERY_TOOL)
        act.triggered.connect(
            lambda: self.manager.connection_actions.open_query_tool(item_data)
        )
        menu.addAction(act)

        menu.addSeparator()
        add_properties_statistics_actions(menu, self.manager, item_data, item.text())

    def build_menu(self, menu, item, item_data):
        display_name = item_data.get('trigger_name')
        enabled_status = item_data.get('tgenabled')

        # Enable/Disable toggle action
        if enabled_status == 'D':
            act = action(self.manager, "Enable Trigger", "mdi.lightning-bolt")
            act.triggered.connect(
                lambda: self.manager.connection_actions.enable_trigger(item_data, display_name, enable=True)
            )
        else:
            act = action(self.manager, "Disable Trigger", "mdi.lightning-bolt-outline")
            act.triggered.connect(
                lambda: self.manager.connection_actions.enable_trigger(item_data, display_name, enable=False)
            )
        menu.addAction(act)

        menu.addSeparator()

        act = action(self.manager, "Query Tool", "msc.file-code", shortcut=Shortcuts.QUERY_TOOL)
        act.triggered.connect(
            lambda: self.manager.connection_actions.open_query_tool(item_data)
        )
        menu.addAction(act)

        menu.addSeparator()

        scripts_sub = submenu(menu, "Scripts", "mdi.script-text-outline")
        
        act = action(self.manager, "CREATE Script", "mdi.script-text-outline")
        act.triggered.connect(
            lambda: self.manager.script_generator.script_trigger_as_create(item_data, display_name)
        )
        scripts_sub.addAction(act)

        act = action(self.manager, "DROP Script", "mdi.script-text-outline")
        act.triggered.connect(
            lambda: self.manager.script_generator.script_trigger_as_drop(item_data, display_name)
        )
        scripts_sub.addAction(act)

        menu.addSeparator()

        # Properties & Statistics (using the helper)
        add_properties_statistics_actions(menu, self.manager, item_data, display_name)

        menu.addSeparator()

        act = action(self.manager, "Drop Trigger", "mdi.delete-outline", shortcut=Shortcuts.DROP_DELETE)
        act.triggered.connect(
            lambda: self.manager.connection_actions.delete_trigger(item_data, display_name)
        )
        menu.addAction(act)
