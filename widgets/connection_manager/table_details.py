import re
from ui.icons import get_icon

import db
from PySide6.QtCore import Qt
from PySide6.QtGui import QStandardItem, QColor
from workers.connection_workers import ServiceNowTableDetailsWorker
from workers.workers import WorkerThread




def _create_loading_item(manager):
    item = QStandardItem("Loading...")
    item.setEditable(False)
    manager._spinner.start(item)
    return item


def _create_empty_item(text: str) -> list[QStandardItem]:
    """Create a muted placeholder row when a group node has no children."""
    empty_item = QStandardItem(text)
    empty_item.setEditable(False)
    empty_item.setEnabled(False)
    font = empty_item.font()
    font.setItalic(True)
    empty_item.setFont(font)
    empty_item.setForeground(QColor("#888888"))

    type_item = QStandardItem("")
    type_item.setEditable(False)
    return [empty_item, type_item]



class TableDetailsLoader:
    def __init__(self, manager):
        self.manager = manager

    def load_tables_on_expand(self, index, force=False):
        item = self.manager.schema_model.itemFromIndex(index)
        if not item:
            return

        item_data = item.data(Qt.ItemDataRole.UserRole)
        if not item_data:
            return

        _GROUP_TYPES = {
            'schema_group', 'oracle_schema', 'oracle_schema_group', 'oracle_schemas_root',
        }
        if not force and item.rowCount() > 0 and item.child(0).text() != "Loading...":
            return


        self.manager._save_schema_tree_expansion_state()

        if force:
            item.removeRows(0, item.rowCount())
            item.appendRow(_create_loading_item(self.manager))

        db_type = item_data.get('db_type')

        if db_type == 'postgres':
            schema_name = item_data.get('schema_name')
            table_name = item_data.get('table_name')

            if table_name and schema_name:
                self.load_postgres_table_details(item, item_data)
            elif schema_name and item_data.get('type') == 'schema':
                item.removeRows(0, item.rowCount())
                try:
                    groups = [
                        ("Tables", "Group", "Tables"),
                        ("Views", "Group", "Views"),
                        ("Materialized Views", "Group", "Materialized Views"),
                        ("Foreign Tables", "Group", "Foreign Tables"),
                        ("Functions", "Group", "Functions"),
                        ("Trigger Functions", "Group", "Trigger Functions"),
                        ("Sequences", "Group", "Sequences")
                    ]
                    for g_name, g_type, internal_group_name in groups:
                        group_item = QStandardItem(g_name)
                        group_item.setEditable(False)
                        target_level = f"GROUP_{internal_group_name.replace(' ', '_').upper()}"
                        self.manager._set_tree_item_icon(group_item, level=target_level)

                        group_data = item_data.copy()
                        group_data['type'] = 'schema_group'
                        group_data['group_name'] = internal_group_name
                        group_item.setData(group_data, Qt.ItemDataRole.UserRole)
                        group_item.appendRow(_create_loading_item(self.manager))

                        type_item = QStandardItem(g_type)
                        type_item.setEditable(False)
                        item.appendRow([group_item, type_item])

                except Exception as e:
                    self.manager.status.showMessage(f"Error expanding schema: {e}", 5000)
                    item.appendRow(QStandardItem(f"Error: {e}"))

            elif item_data.get('type') == 'fdw_root':
                item.removeRows(0, item.rowCount())
                try:
                    cursor = self.manager.pg_conn.cursor()
                    cursor.execute("SELECT fdwname FROM pg_foreign_data_wrapper ORDER BY fdwname;")
                    rows = cursor.fetchall()
                    if not rows:
                        item.appendRow(_create_empty_item("No foreign data wrappers found"))
                    else:
                        for (fdw_name,) in rows:
                            fdw_item = QStandardItem(fdw_name)
                            fdw_item.setEditable(False)
                            self.manager._set_tree_item_icon(fdw_item, level="FDW")

                            fdw_data = item_data.copy()
                            fdw_data['type'] = 'fdw'
                            fdw_data['fdw_name'] = fdw_name
                            fdw_item.setData(fdw_data, Qt.ItemDataRole.UserRole)
                            fdw_item.appendRow(_create_loading_item(self.manager))

                            type_item = QStandardItem("Foreign Data Wrapper")
                            type_item.setEditable(False)
                            item.appendRow([fdw_item, type_item])
                except Exception as e:
                    self.manager.status.showMessage(f"Error loading FDWs: {e}", 5000)

            elif item_data.get('type') == 'fdw':
                item.removeRows(0, item.rowCount())
                fdw_name = item_data.get('fdw_name')
                try:
                    cursor = self.manager.pg_conn.cursor()
                    cursor.execute("""
                        SELECT srvname
                        FROM pg_foreign_server
                        WHERE srvfdw = (SELECT oid FROM pg_foreign_data_wrapper WHERE fdwname = %s)
                        ORDER BY srvname;
                    """, (fdw_name,))
                    rows = cursor.fetchall()
                    if not rows:
                        item.appendRow(_create_empty_item("No foreign servers found"))
                    else:
                        for (srv_name,) in rows:
                            srv_item = QStandardItem(srv_name)
                            srv_item.setEditable(False)
                            self.manager._set_tree_item_icon(srv_item, level="SERVER")

                            srv_data = item_data.copy()
                            srv_data['type'] = 'foreign_server'
                            srv_data['server_name'] = srv_name
                            srv_item.setData(srv_data, Qt.ItemDataRole.UserRole)
                            srv_item.appendRow(_create_loading_item(self.manager))

                            type_item = QStandardItem("Foreign Server")
                            type_item.setEditable(False)
                            item.appendRow([srv_item, type_item])
                except Exception as e:
                    self.manager.status.showMessage(f"Error loading Foreign Servers: {e}", 5000)

            elif item_data.get('type') == 'foreign_server':
                item.removeRows(0, item.rowCount())
                srv_name = item_data.get('server_name')
                try:
                    cursor = self.manager.pg_conn.cursor()
                    cursor.execute("""
                        SELECT usename
                        FROM pg_user_mappings
                        WHERE srvname = %s
                        ORDER BY 1;
                    """, (srv_name,))
                    rows = cursor.fetchall()
                    if not rows:
                        item.appendRow(_create_empty_item("No user mappings found"))
                    else:
                        for (user_name,) in rows:
                            um_item = QStandardItem(user_name)
                            um_item.setEditable(False)
                            self.manager._set_tree_item_icon(um_item, level="USER")

                            um_data = item_data.copy()
                            um_data['type'] = 'user_mapping'
                            um_data['user_name'] = user_name
                            um_item.setData(um_data, Qt.ItemDataRole.UserRole)

                            type_item = QStandardItem("User Mapping")
                            type_item.setEditable(False)
                            item.appendRow([um_item, type_item])
                except Exception as e:
                    self.manager.status.showMessage(f"Error loading User Mappings: {e}", 5000)

            elif item_data.get('type') == 'extension_root':
                item.removeRows(0, item.rowCount())
                try:
                    cursor = self.manager.pg_conn.cursor()
                    cursor.execute("SELECT extname FROM pg_extension ORDER BY extname;")
                    rows = cursor.fetchall()
                    if not rows:
                        item.appendRow(_create_empty_item("No extensions found"))
                    else:
                        for (ext_name,) in rows:
                            ext_item = QStandardItem(ext_name)
                            ext_item.setEditable(False)
                            self.manager._set_tree_item_icon(ext_item, level="EXTENSION")

                            ext_data = item_data.copy()
                            ext_data['type'] = 'extension'
                            ext_data['table_type'] = 'EXTENSION'
                            ext_data['ext_name'] = ext_name
                            ext_item.setData(ext_data, Qt.ItemDataRole.UserRole)

                            type_item = QStandardItem("Extension")
                            type_item.setEditable(False)
                            item.appendRow([ext_item, type_item])
                except Exception as e:
                    self.manager.status.showMessage(f"Error loading Extensions: {e}", 5000)

            elif item_data.get('type') == 'language_root':
                item.removeRows(0, item.rowCount())
                try:
                    cursor = self.manager.pg_conn.cursor()
                    cursor.execute("SELECT lanname FROM pg_language ORDER BY lanname;")
                    rows = cursor.fetchall()
                    if not rows:
                        item.appendRow(_create_empty_item("No languages found"))
                    else:
                        for (lan_name,) in rows:
                            lan_item = QStandardItem(lan_name)
                            lan_item.setEditable(False)
                            self.manager._set_tree_item_icon(lan_item, level="LANGUAGE")

                            lan_data = item_data.copy()
                            lan_data['type'] = 'language'
                            lan_data['table_type'] = 'LANGUAGE'
                            lan_data['lan_name'] = lan_name
                            lan_item.setData(lan_data, Qt.ItemDataRole.UserRole)

                            type_item = QStandardItem("Language")
                            type_item.setEditable(False)
                            item.appendRow([lan_item, type_item])
                except Exception as e:
                    self.manager.status.showMessage(f"Error loading Languages: {e}", 5000)

            elif item_data.get('type') == 'schema_group':
                item.removeRows(0, item.rowCount())
                group_name = item_data.get('group_name')
                schema_name = item_data.get('schema_name')
                
                # --- Connection Check ---
                if not hasattr(self.manager, 'pg_conn') or self.manager.pg_conn is None or self.manager.pg_conn.closed:
                    # Try to establish connection from conn_data
                    conn_data = item_data.get('conn_data')
                    if conn_data:
                        try:
                            self.manager.pg_conn = db.get_pooled_postgres_connection(
                                conn_data,
                                application_name=f"Universal SQL Client (Table Details) - {conn_data.get('database', 'postgres')}",
                                use_pool=False,
                            )
                            if not self.manager.pg_conn:
                                raise Exception("Failed to establish database connection")
                        except Exception as e:
                            item.appendRow(QStandardItem(f"Error: Could not connect - {e}"))
                            return
                    else:
                        item.appendRow(QStandardItem("Error: Connection lost"))
                        return

                try:
                    cursor = self.manager.pg_conn.cursor()
                    if group_name in ["Tables", "Views", "Materialized Views", "Foreign Tables"]:
                        relkind = {
                            'Tables': 'r',
                            'Views': 'v',
                            'Materialized Views': 'm',
                            'Foreign Tables': 'f'
                        }.get(group_name)
                        
                        if group_name == "Foreign Tables" and item_data.get("server_name"):
                            server_name = item_data.get("server_name")
                            cursor.execute("""
                                SELECT c.relname
                                FROM pg_foreign_table ft
                                JOIN pg_class c ON c.oid = ft.ftrelid
                                JOIN pg_namespace n ON n.oid = c.relnamespace
                                JOIN pg_foreign_server s ON s.oid = ft.ftserver
                                WHERE s.srvname = %s AND c.relname NOT IN ('emp_ft', 'epm_f', 'epm_foreign')
                                ORDER BY c.relname;
                            """, (server_name,))
                        else:
                            cursor.execute("""
                                SELECT c.relname
                                FROM pg_class c
                                JOIN pg_namespace n ON n.oid = c.relnamespace
                                WHERE n.nspname = %s AND c.relkind = %s
                                ORDER BY 1;
                            """, (schema_name, relkind))
                        
                        tables = cursor.fetchall()
                        for (table_name,) in tables:
                            table_item = QStandardItem(table_name)
                            table_item.setEditable(False)

                            table_data = item_data.copy()
                            table_data['type'] = 'table' 
                            table_data['table_name'] = table_name
                            table_data['table_type'] = group_name # Use group_name directly as type
                            table_item.setData(table_data, Qt.ItemDataRole.UserRole)

                            table_item.appendRow(_create_loading_item(self.manager))

                            try:
                                if group_name == "Tables":
                                    self.manager._set_tree_item_icon(table_item, level="TABLE")
                                    type_text = "Table"
                                elif group_name == "Views":
                                    self.manager._set_tree_item_icon(table_item, level="VIEW")
                                    type_text = "View"
                                elif group_name == "Materialized Views":
                                    self.manager._set_tree_item_icon(table_item, level="MATERIALIZED_VIEW")
                                    type_text = "Materialized View"
                                elif group_name == "Foreign Tables":
                                    self.manager._set_tree_item_icon(table_item, level="FOREIGN_TABLE")
                                    type_text = "Foreign Table"
                                else:
                                    type_text = group_name.rstrip('s')
                            except Exception:
                                type_text = group_name.rstrip('s')

                            type_item = QStandardItem(type_text)
                            type_item.setEditable(False)
                            item.appendRow([table_item, type_item])

                    elif group_name == "Sequences":
                        cursor.execute("SELECT relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = %s AND c.relkind = 'S' ORDER BY relname;", (schema_name,))
                        for (seq_name,) in cursor.fetchall():
                            seq_item = QStandardItem(seq_name)
                            seq_item.setEditable(False)
                            self.manager._set_tree_item_icon(seq_item, level="SEQUENCE")

                            seq_data = item_data.copy()
                            seq_data['table_name'] = seq_name
                            seq_data['table_type'] = 'SEQUENCE'
                            seq_item.setData(seq_data, Qt.ItemDataRole.UserRole)

                            type_item = QStandardItem("Sequence")
                            type_item.setEditable(False)
                            item.appendRow([seq_item, type_item])

                    elif group_name == "Functions":
                        cursor.execute("""
                            SELECT p.proname || '(' || pg_get_function_arguments(p.oid) || ')'
                            FROM pg_proc p
                            JOIN pg_namespace n ON n.oid = p.pronamespace
                            WHERE n.nspname = %s
                            AND p.prorettype != 'trigger'::regtype
                            ORDER BY 1;
                        """, (schema_name,))
                        for (func_name,) in cursor.fetchall():
                            func_item = QStandardItem(func_name)
                            func_item.setEditable(False)
                            self.manager._set_tree_item_icon(func_item, level="FUNCTION")

                            func_data = item_data.copy()
                            func_data['table_name'] = func_name
                            func_data['table_type'] = 'FUNCTION'
                            func_item.setData(func_data, Qt.ItemDataRole.UserRole)

                            type_item = QStandardItem("Function")
                            type_item.setEditable(False)
                            item.appendRow([func_item, type_item])

                    elif group_name == "Trigger Functions":
                        cursor.execute("""
                            SELECT p.proname || '(' || pg_get_function_arguments(p.oid) || ')'
                            FROM pg_proc p
                            JOIN pg_namespace n ON n.oid = p.pronamespace
                            WHERE n.nspname = %s
                            AND p.prorettype = 'trigger'::regtype
                            ORDER BY 1;
                        """, (schema_name,))
                        for (func_name,) in cursor.fetchall():
                            func_item = QStandardItem(func_name)
                            func_item.setEditable(False)
                            self.manager._set_tree_item_icon(func_item, level="TRIGGER_FUNCTION")

                            func_data = item_data.copy()
                            func_data['table_name'] = func_name
                            func_data['table_type'] = 'TRIGGER FUNCTION'
                            func_item.setData(func_data, Qt.ItemDataRole.UserRole)

                            type_item = QStandardItem("Trigger Function")
                            type_item.setEditable(False)
                            item.appendRow([func_item, type_item])

                    if item.rowCount() == 0:
                        item.appendRow(_create_empty_item(f"No {group_name.lower()} found"))
                            
                    cursor.close()

                except Exception as e:
                    if hasattr(self.manager, 'pg_conn') and self.manager.pg_conn:
                        self.manager.pg_conn.rollback()
                    self.manager.status.showMessage(f"Error loading {group_name}: {e}", 5000)
                    item.appendRow(QStandardItem(f"Error: {e}"))

        elif db_type == 'sqlite':
            self.load_sqlite_table_details(item, item_data)
        elif db_type == 'csv':
            self.load_csv_table_details(item, item_data)
        elif db_type == 'servicenow':
            self.load_servicenow_table_details(item, item_data)
        elif db_type == 'uds':
            self.load_uds_table_details(item, item_data)
        elif db_type == 'oracle':
            node_type = item_data.get('type', '')
            if node_type == 'oracle_schema':
                self._expand_oracle_schema(item, item_data)
            elif node_type == 'oracle_schema_group':
                self._expand_oracle_schema_group(item, item_data)
            elif node_type == 'oracle_public_dblinks_root':
                self._expand_oracle_public_dblinks(item, item_data)
            elif node_type == 'oracle_public_synonyms_root':
                self._expand_oracle_public_synonyms(item, item_data)
            else:
                self.load_oracle_table_details(item, item_data)

        self.manager._restore_schema_tree_expansion_state()

    def load_servicenow_table_details(self, table_item, item_data):
        if not item_data or table_item.rowCount() == 0 or table_item.child(0).text() != "Loading...":
            return

        table_name = item_data.get('table_name')
        conn_data = item_data.get('conn_data')

        if not table_name or not conn_data:
            return

        worker = ServiceNowTableDetailsWorker(conn_data, table_name)

        def on_finished(data):
            if table_item.rowCount() == 0 or table_item.child(0).text() != "Loading...":
                return

            table_item.removeRows(0, table_item.rowCount())
            columns = data.get("columns", [])
            col_details = data.get("column_details", [])
            if not col_details and columns:
                col_details = [{"name": c, "label": c, "type": ""} for c in columns]

            columns_folder = QStandardItem(f"Columns ({len(col_details)})")
            columns_folder.setEditable(False)

            if not col_details:
                columns_folder.appendRow(QStandardItem("No columns found"))
            else:
                for col in col_details:
                    col_name = col.get("name", "")
                    col_label = col.get("label", col_name)
                    col_type = col.get("type", "")
                    is_pk = col.get("pk", False)
                    ref = col.get("reference", "")

                    type_suffix = f" ({col_type})" if col_type else ""
                    if is_pk:
                        desc = f"{col_name} [PK]{type_suffix}"
                        icon = get_icon("msc.key", color="#FFC107")
                    elif ref:
                        desc = f"{col_name}{type_suffix} -> {ref}"
                        icon = get_icon("msc.link", color="#2196F3")
                    else:
                        desc = f"{col_name}{type_suffix}"
                        icon = get_icon("msc.symbol-variable", color="#78909C")

                    col_item = QStandardItem(icon, desc)
                    col_item.setEditable(False)
                    tooltip_lines = [f"Column: {col_name}"]
                    if col_type:
                        tooltip_lines.append(f"Type: {col_type}")
                    if col_label and col_label.lower() != col_name.lower():
                        tooltip_lines.append(f"Label: {col_label}")
                    if ref:
                        tooltip_lines.append(f"References: {ref}")
                    col_item.setToolTip("\n".join(tooltip_lines))

                    type_item = QStandardItem(f"FK -> {ref}" if ref else col_type)
                    type_item.setEditable(False)
                    columns_folder.appendRow([col_item, type_item])

            table_item.appendRow(columns_folder)

        def on_error(message):
            if table_item.rowCount() == 0 or table_item.child(0).text() != "Loading...":
                return

            table_item.removeRows(0, table_item.rowCount())
            table_item.appendRow(QStandardItem(f"Error: {message}"))
            self.manager.status.showMessage(f"Error loading ServiceNow details: {message}", 5000)

        worker.signals.finished.connect(on_finished)
        worker.signals.error.connect(on_error)
        self.manager.thread_pool.start(worker)


    # Oracle: expand helpers

    # Groups surfaced inside each Oracle schema node and their ALL_OBJECTS type
    _ORACLE_GROUPS: tuple[tuple[str, str, str], ...] = (
        ("Tables",            "TABLE",            "GROUP_TABLES"),
        ("Views",             "VIEW",             "GROUP_VIEWS"),
        ("Materialized Views","MATERIALIZED VIEW","GROUP_MATERIALIZED_VIEWS"),
        ("Procedures",        "PROCEDURE",        "GROUP_PROCEDURES"),
        ("Functions",         "FUNCTION",         "GROUP_FUNCTIONS"),
        ("Sequences",         "SEQUENCE",         "GROUP_SEQUENCES"),
        ("Packages",          "PACKAGE",          "GROUP_FUNCTIONS"),
        ("Database Links",    "DATABASE LINK",    "FDW_ROOT"),
        ("Synonyms",          "SYNONYM",          "EXTENSION_ROOT"),
        ("Java",              "JAVA_GROUP",       "LANGUAGE_ROOT"),
    )

    def _expand_oracle_schema(self, item, item_data: dict) -> None:
        """Expand an oracle_schema node into object-type group sub-nodes."""
        item.removeRows(0, item.rowCount())
        try:
            for group_name, _, icon_level in self._ORACLE_GROUPS:
                group_item = QStandardItem(group_name)
                group_item.setEditable(False)
                self.manager._set_tree_item_icon(group_item, level=icon_level)

                group_data = item_data.copy()
                group_data['type'] = 'oracle_schema_group'
                group_data['group_name'] = group_name
                group_item.setData(group_data, Qt.ItemDataRole.UserRole)
                group_item.appendRow(_create_loading_item(self.manager))

                type_item = QStandardItem("Group")
                type_item.setEditable(False)
                item.appendRow([group_item, type_item])
        except Exception as e:
            self.manager.status.showMessage(f"Error expanding Oracle schema: {e}", 5000)
            item.appendRow(QStandardItem(f"Error: {e}"))

    def _expand_oracle_schema_group(self, item, item_data: dict) -> None:
        """Expand an oracle_schema_group node by querying ALL_OBJECTS."""
        item.removeRows(0, item.rowCount())
        group_name = item_data.get('group_name', '')
        owner = item_data.get('schema_name', '')
        conn_data = item_data.get('conn_data')

        # Map UI group name → Oracle object_type string
        oracle_type_map = {
            group: ot
            for group, ot, _ in self._ORACLE_GROUPS
        }
        oracle_type = oracle_type_map.get(group_name)
        if not oracle_type or not owner or not conn_data:
            item.appendRow(QStandardItem("No data"))
            return

        # Determine icon level and type label from group name
        icon_level_map = {
            "Tables": ("TABLE", "Table"),
            "Views": ("VIEW", "View"),
            "Materialized Views": ("MATERIALIZED_VIEW", "Materialized View"),
            "Procedures": ("FUNCTION", "Procedure"),
            "Functions": ("FUNCTION", "Function"),
            "Sequences": ("SEQUENCE", "Sequence"),
            "Packages": ("FUNCTION", "Package"),
            "Database Links": ("FDW", "Database Link"),
            "Synonyms": ("EXTENSION", "Synonym"),
            "Java": ("LANGUAGE", "Java Object"),
        }
        icon_level, type_label = icon_level_map.get(group_name, ("TABLE", group_name.rstrip("s")))

        conn = None
        try:
            conn = db.get_pooled_oracle_connection(conn_data=conn_data)
            if not conn:
                item.appendRow(QStandardItem("Error: Could not connect to Oracle"))
                return

            cursor = conn.cursor()
            
            if oracle_type == "JAVA_GROUP":
                cursor.execute(
                    "SELECT object_name, object_type FROM all_objects "
                    "WHERE owner = :owner AND object_type LIKE 'JAVA %' "
                    "ORDER BY object_type, object_name",
                    {"owner": owner},
                )
            else:
                cursor.execute(
                    "SELECT object_name, object_type FROM all_objects "
                    "WHERE owner = :owner AND object_type = :obj_type "
                    "ORDER BY object_name",
                    {"owner": owner, "obj_type": oracle_type},
                )
            objects = cursor.fetchall()

            if not objects:
                item.appendRow(QStandardItem(f"No {group_name.lower()} found"))
                return

            for obj_name, obj_actual_type in objects:
                obj_item = QStandardItem(obj_name)
                obj_item.setEditable(False)
                self.manager._set_tree_item_icon(obj_item, level=icon_level)

                obj_data = item_data.copy()
                normalized_type = (obj_actual_type or "").upper()
                if normalized_type in ('TABLE', 'VIEW', 'MATERIALIZED VIEW'):
                    obj_data['type'] = 'table'
                elif normalized_type in ('PACKAGE', 'PACKAGE BODY'):
                    obj_data['type'] = 'package'
                elif normalized_type == 'PROCEDURE':
                    obj_data['type'] = 'procedure'
                elif normalized_type == 'FUNCTION':
                    obj_data['type'] = 'function'
                elif normalized_type == 'SEQUENCE':
                    obj_data['type'] = 'sequence'
                elif normalized_type == 'TRIGGER':
                    obj_data['type'] = 'trigger'
                elif normalized_type in ('TYPE', 'TYPE BODY'):
                    obj_data['type'] = 'type'
                elif normalized_type == 'SYNONYM':
                    obj_data['type'] = 'synonym'
                elif normalized_type == 'DATABASE LINK':
                    obj_data['type'] = 'oracle_dblink'
                elif normalized_type.startswith('JAVA'):
                    obj_data['type'] = 'java'
                else:
                    obj_data['type'] = normalized_type.lower()
                obj_data['table_name'] = obj_name
                obj_data['table_type'] = obj_actual_type
                # Keep schema_name (owner) so load_oracle_table_details can use ALL_* views
                obj_item.setData(obj_data, Qt.ItemDataRole.UserRole)

                # Only tables/views have sub-details worth lazy-loading
                if obj_actual_type in ('TABLE', 'VIEW', 'MATERIALIZED VIEW'):
                    obj_item.appendRow(_create_loading_item(self.manager))

                type_item = QStandardItem(type_label if oracle_type != "JAVA_GROUP" else obj_actual_type.title())
                type_item.setEditable(False)
                item.appendRow([obj_item, type_item])

        except Exception as e:
            item.appendRow(QStandardItem(f"Error: {e}"))
            self.manager.status.showMessage(f"Error loading Oracle {group_name}: {e}", 5000)
        finally:
            if conn:
                try:
                    conn.close()
                except Exception:
                    pass

    def _expand_oracle_public_dblinks(self, item, item_data: dict) -> None:
        """Expand the Public Database Links root node by querying ALL_DB_LINKS."""
        item.removeRows(0, item.rowCount())
        conn_data = item_data.get('conn_data')
        
        conn = None
        try:
            conn = db.get_pooled_oracle_connection(conn_data=conn_data)
            if not conn:
                item.appendRow(QStandardItem("Error: Could not connect to Oracle"))
                return

            cursor = conn.cursor()
            cursor.execute("SELECT db_link, host FROM all_db_links WHERE owner = 'PUBLIC' ORDER BY db_link")
            links = cursor.fetchall()

            if not links:
                item.appendRow(QStandardItem("No public database links found"))
                return

            for db_link, host in links:
                link_item = QStandardItem(db_link)
                link_item.setEditable(False)
                self.manager._set_tree_item_icon(link_item, level="FDW")
                
                link_data = item_data.copy()
                link_data['type'] = 'oracle_dblink'
                link_data['dblink_name'] = db_link
                link_item.setData(link_data, Qt.ItemDataRole.UserRole)

                type_item = QStandardItem(f"DB Link to {host}" if host else "DB Link")
                type_item.setEditable(False)
                item.appendRow([link_item, type_item])

        except Exception as e:
            item.appendRow(QStandardItem(f"Error: {e}"))
            self.manager.status.showMessage(f"Error loading Public DB Links: {e}", 5000)
        finally:
            if conn:
                try:
                    conn.close()
                except Exception:
                    pass

    def _expand_oracle_public_synonyms(self, item, item_data: dict) -> None:
        """Expand the Public Synonyms root node by querying ALL_SYNONYMS."""
        item.removeRows(0, item.rowCount())
        conn_data = item_data.get('conn_data')
        
        conn = None
        try:
            conn = db.get_pooled_oracle_connection(conn_data=conn_data)
            if not conn:
                item.appendRow(QStandardItem("Error: Could not connect to Oracle"))
                return

            cursor = conn.cursor()
            cursor.execute(
                "SELECT synonym_name, table_owner, table_name FROM all_synonyms "
                "WHERE owner = 'PUBLIC' ORDER BY synonym_name"
            )
            synonyms = cursor.fetchall()

            if not synonyms:
                item.appendRow(QStandardItem("No public synonyms found"))
                return

            for syn_name, target_owner, target_name in synonyms:
                syn_item = QStandardItem(syn_name)
                syn_item.setEditable(False)
                self.manager._set_tree_item_icon(syn_item, level="EXTENSION")
                
                syn_data = item_data.copy()
                syn_data['type'] = 'oracle_synonym'
                syn_data['synonym_name'] = syn_name
                syn_item.setData(syn_data, Qt.ItemDataRole.UserRole)

                type_item = QStandardItem(f"Synonym for {target_owner}.{target_name}")
                type_item.setEditable(False)
                item.appendRow([syn_item, type_item])

        except Exception as e:
            item.appendRow(QStandardItem(f"Error: {e}"))
            self.manager.status.showMessage(f"Error loading Public Synonyms: {e}", 5000)
        finally:
            if conn:
                try:
                    conn.close()
                except Exception:
                    pass

    def load_oracle_table_details(self, table_item, item_data):
        """Fetch columns, constraints, and indexes for an Oracle table/view.

        Uses ``ALL_*`` data dictionary views so that tables from any accessible
        schema (owner) are handled correctly, not just the current user's own.
        """
        if not item_data or table_item.rowCount() == 0 or table_item.child(0).text() != "Loading...":
            return

        table_item.removeRows(0, table_item.rowCount())

        table_name = item_data.get("table_name")
        owner = item_data.get("schema_name", "").upper() or None
        conn_data = item_data.get("conn_data")
        if not table_name or not conn_data:
            return

        conn = None
        try:
            conn = db.get_pooled_oracle_connection(conn_data=conn_data)
            if not conn:
                table_item.appendRow(QStandardItem("Error: Could not connect to Oracle"))
                return

            cursor = conn.cursor()

            # Columns (use ALL_TAB_COLUMNS; fall back to USER_TAB_COLUMNS)
            if owner:
                cursor.execute(
                    "SELECT column_name, data_type, nullable, data_length,"
                    " data_precision, data_scale "
                    "FROM all_tab_columns "
                    "WHERE owner = :owner AND table_name = :tname "
                    "ORDER BY column_id",
                    {"owner": owner, "tname": table_name},
                )
            else:
                cursor.execute(
                    "SELECT column_name, data_type, nullable, data_length,"
                    " data_precision, data_scale "
                    "FROM user_tab_columns "
                    "WHERE table_name = :tname ORDER BY column_id",
                    {"tname": table_name},
                )
            col_rows = cursor.fetchall()

            # Primary key columns
            if owner:
                cursor.execute(
                    "SELECT cols.column_name "
                    "FROM all_constraints cons "
                    "JOIN all_cons_columns cols"
                    "  ON cons.constraint_name = cols.constraint_name"
                    " AND cons.owner = cols.owner "
                    "WHERE cons.constraint_type = 'P'"
                    "  AND cons.owner = :owner AND cons.table_name = :tname",
                    {"owner": owner, "tname": table_name},
                )
            else:
                cursor.execute(
                    "SELECT cols.column_name "
                    "FROM user_constraints cons "
                    "JOIN user_cons_columns cols ON cons.constraint_name = cols.constraint_name "
                    "WHERE cons.constraint_type = 'P' AND cons.table_name = :tname",
                    {"tname": table_name},
                )
            pk_set = {r[0] for r in cursor.fetchall()}

            column_items = []
            for col_name, data_type, nullable, data_length, precision, scale in col_rows:
                if data_type == "NUMBER" and precision is not None:
                    type_str = f"NUMBER({precision},{scale or 0})"
                elif data_type in ("VARCHAR2", "CHAR", "NVARCHAR2", "NCHAR") and data_length:
                    type_str = f"{data_type}({data_length})"
                else:
                    type_str = data_type

                desc = f"{col_name} ({type_str})"
                if col_name in pk_set:
                    desc += " [PK]"
                if nullable == "N":
                    desc += " [NOT NULL]"

                col_item = QStandardItem(desc)
                col_item.setEditable(False)
                self.manager._set_tree_item_icon(col_item, level="COLUMN")

                col_data = item_data.copy()
                col_data["type"] = "column"
                col_data["column_name"] = col_name
                col_item.setData(col_data, Qt.ItemDataRole.UserRole)
                column_items.append(col_item)

            columns_folder = QStandardItem(f"Columns ({len(column_items)})")
            columns_folder.setEditable(False)
            if not column_items:
                columns_folder.appendRow(QStandardItem("No columns found"))
            else:
                for ci in column_items:
                    columns_folder.appendRow(ci)
            table_item.appendRow(columns_folder)

            # Constraints (PK, UK, FK)
            if owner:
                cursor.execute(
                    "SELECT cons.constraint_name, cons.constraint_type, cols.column_name "
                    "FROM all_constraints cons "
                    "JOIN all_cons_columns cols"
                    "  ON cons.constraint_name = cols.constraint_name"
                    " AND cons.owner = cols.owner "
                    "WHERE cons.owner = :owner AND cons.table_name = :tname"
                    "  AND cons.constraint_type IN ('P','U','R') "
                    "ORDER BY cons.constraint_type, cons.constraint_name, cols.position",
                    {"owner": owner, "tname": table_name},
                )
            else:
                cursor.execute(
                    "SELECT cons.constraint_name, cons.constraint_type, cols.column_name "
                    "FROM user_constraints cons "
                    "JOIN user_cons_columns cols ON cons.constraint_name = cols.constraint_name "
                    "WHERE cons.table_name = :tname AND cons.constraint_type IN ('P','U','R') "
                    "ORDER BY cons.constraint_type, cons.constraint_name, cols.position",
                    {"tname": table_name},
                )
            con_map: dict = {}
            for con_name, con_type, col_name in cursor.fetchall():
                if con_name not in con_map:
                    label = {"P": "PRIMARY KEY", "U": "UNIQUE", "R": "FOREIGN KEY"}.get(con_type, con_type)
                    con_map[con_name] = {"label": label, "cols": []}
                con_map[con_name]["cols"].append(col_name)

            constraints_folder = QStandardItem(f"Constraints ({len(con_map)})")
            constraints_folder.setEditable(False)
            if not con_map:
                constraints_folder.appendRow(QStandardItem("No constraints"))
            else:
                for con_name, cdata in con_map.items():
                    cols_str = ", ".join(cdata["cols"])
                    desc = f"{con_name} [{cdata['label']}] ({cols_str})"
                    con_item = QStandardItem(desc)
                    con_item.setEditable(False)
                    constraints_folder.appendRow(con_item)
            table_item.appendRow(constraints_folder)

            # Indexes
            if owner:
                cursor.execute(
                    "SELECT idx.index_name, idx.uniqueness, cols.column_name "
                    "FROM all_indexes idx "
                    "JOIN all_ind_columns cols ON idx.index_name = cols.index_name"
                    " AND idx.owner = cols.index_owner "
                    "WHERE idx.table_owner = :owner AND idx.table_name = :tname "
                    "ORDER BY idx.index_name, cols.column_position",
                    {"owner": owner, "tname": table_name},
                )
            else:
                cursor.execute(
                    "SELECT idx.index_name, idx.uniqueness, cols.column_name "
                    "FROM user_indexes idx "
                    "JOIN user_ind_columns cols ON idx.index_name = cols.index_name "
                    "WHERE idx.table_name = :tname "
                    "ORDER BY idx.index_name, cols.column_position",
                    {"tname": table_name},
                )
            idx_map: dict = {}
            for idx_name, uniqueness, col_name in cursor.fetchall():
                if idx_name not in idx_map:
                    idx_map[idx_name] = {"unique": uniqueness == "UNIQUE", "cols": []}
                idx_map[idx_name]["cols"].append(col_name)

            # Exclude indexes backing a PK/UK constraint (already shown above)
            pk_uk_names = {n for n, d in con_map.items() if d["label"] in ("PRIMARY KEY", "UNIQUE")}
            user_indexes = {n: d for n, d in idx_map.items() if n not in pk_uk_names}

            indexes_folder = QStandardItem(f"Indexes ({len(user_indexes)})")
            indexes_folder.setEditable(False)
            if not user_indexes:
                indexes_folder.appendRow(QStandardItem("No indexes"))
            else:
                for idx_name, idata in user_indexes.items():
                    cols_str = ", ".join(idata["cols"])
                    desc = f"{idx_name} ({cols_str})"
                    if idata["unique"]:
                        desc += " [UNIQUE]"
                    idx_item = QStandardItem(desc)
                    idx_item.setEditable(False)
                    indexes_folder.appendRow(idx_item)
            table_item.appendRow(indexes_folder)

        except Exception as e:
            table_item.appendRow(QStandardItem(f"Error: {e}"))
            self.manager.status.showMessage(f"Error loading Oracle table details: {e}", 5000)
        finally:
            if conn:
                try:
                    conn.close()
                except Exception:
                    pass

    def load_uds_table_details(self, item, item_data):
        """Loads column metadata for a UDS table or view asynchronously."""
        if not item_data or item.rowCount() == 0 or item.child(0).text() != "Loading...":
            return
        qual = item_data.get("qualified_name") or item_data.get("table_name")
        conn_data = item_data.get("conn_data") or {}
        ds_data = item_data.get("ds_data")
        if not qual:
            item.removeRows(0, item.rowCount())
            item.appendRow(_create_empty_item("No columns"))
            return

        if not hasattr(self, "_uds_workers"):
            self._uds_workers: set[WorkerThread] = set()
        if item_data.get("_uds_loading"):
            return
        item_data["_uds_loading"] = True

        def _fetch_cols():
            table_name = item_data.get("table_name") or ""
            schema_name = item_data.get("schema_name") or ""
            if ds_data and table_name:
                stype = (ds_data.get("source_type") or ds_data.get("db_type") or "").upper()
                sync_mode = (ds_data.get("sync_mode") or "live").lower()
                if stype == "POSTGRES" and sync_mode != "cached":
                    pg_conn = None
                    try:
                        pg_conn = db.get_pooled_postgres_connection(ds_data)
                        if pg_conn:
                            cur = pg_conn.cursor()
                            cur.execute(
                                "SELECT a.attname, format_type(a.atttypid, a.atttypmod), "
                                "a.attnotnull, COALESCE(i.indisprimary, false) "
                                "FROM pg_attribute a "
                                "LEFT JOIN pg_index i ON a.attrelid = i.indrelid "
                                "AND a.attnum = ANY(i.indkey) AND i.indisprimary "
                                "WHERE a.attrelid = %s::regclass "
                                "AND a.attnum > 0 AND NOT a.attisdropped "
                                "ORDER BY a.attnum",
                                (f'"{schema_name or "public"}"."{table_name}"',),
                            )
                            pg_rows = cur.fetchall()
                            cur.close()
                            if pg_rows:
                                return [
                                    (r[0], r[1], bool(r[3]), bool(r[2]))
                                    for r in pg_rows
                                ]
                    except Exception:
                        pass
                    finally:
                        if pg_conn is not None:
                            try:
                                pg_conn.close()
                            except Exception:
                                pass
                elif stype in ("ORACLE", "ORACLE_DB") and sync_mode != "cached" and schema_name.lower() != "main":
                    ora_conn = None
                    try:
                        ora_conn = db.get_pooled_oracle_connection(conn_data=ds_data)
                        if ora_conn:
                            cur = ora_conn.cursor()
                            owner = schema_name.upper()
                            tname = table_name.upper()
                            cur.execute(
                                "SELECT column_name, data_type, nullable, data_length, "
                                "data_precision, data_scale "
                                "FROM all_tab_columns "
                                "WHERE owner = :owner AND table_name = :tname "
                                "ORDER BY column_id",
                                {"owner": owner, "tname": tname},
                            )
                            ora_rows = cur.fetchall()
                            cur.execute(
                                "SELECT cols.column_name "
                                "FROM all_constraints cons "
                                "JOIN all_cons_columns cols ON cons.owner = cols.owner "
                                "AND cons.constraint_name = cols.constraint_name "
                                "WHERE cons.constraint_type = 'P' AND cons.owner = :owner "
                                "AND cons.table_name = :tname",
                                {"owner": owner, "tname": tname},
                            )
                            pk_set = {r[0] for r in cur.fetchall()}
                            cur.close()
                            if ora_rows:
                                formatted = []
                                for col_name, dtype, nullable, dlen, prec, scale in ora_rows:
                                    if dtype == "NUMBER" and prec is not None:
                                        tstr = f"NUMBER({prec},{scale or 0})"
                                    elif dtype in ("VARCHAR2", "CHAR", "NVARCHAR2", "NCHAR") and dlen:
                                        tstr = f"{dtype}({dlen})"
                                    else:
                                        tstr = dtype
                                    formatted.append((col_name, tstr, col_name in pk_set, nullable == "N"))
                                return formatted
                    except Exception:
                        pass
                    finally:
                        if ora_conn is not None:
                            try:
                                ora_conn.close()
                            except Exception:
                                pass

                elif stype == "SERVICENOW":
                    try:
                        from db.servicenow_metadata import fetch_servicenow_columns
                        sn_cols = fetch_servicenow_columns(ds_data, table_name)
                        if sn_cols:
                            return [
                                (c["name"], c.get("type", ""), bool(c.get("pk", False)), False)
                                for c in sn_cols
                            ]
                    except Exception:
                        pass

            from db.duckdb_manager import DuckDBManager
            uds_conn = None
            try:
                sources = [ds_data] if ds_data else None
                uds_conn, _ = DuckDBManager.create_uds_session(conn_data, data_sources=sources)
                desc_rows = uds_conn.execute(f"DESCRIBE {qual}").fetchall()
                return [(r[0], r[1], False, False) for r in desc_rows]
            finally:
                if uds_conn is not None:
                    try:
                        uds_conn.close()
                    except Exception:
                        pass

        worker = WorkerThread(_fetch_cols)
        self._uds_workers.add(worker)

        def _on_finished(rows, error):
            self._uds_workers.discard(worker)
            item_data.pop("_uds_loading", None)
            try:
                if item.model() is None or item.rowCount() == 0 or item.child(0).text() != "Loading...":
                    return
            except RuntimeError:
                return

            item.removeRows(0, item.rowCount())
            if error:
                item.appendRow(_create_empty_item(f"Error: {error}"))
                return
            if not rows:
                item.appendRow(_create_empty_item("No columns"))
                return
            columns_folder = QStandardItem(f"Columns ({len(rows)})")
            columns_folder.setEditable(False)
            for col_info in rows:
                col_name = str(col_info[0])
                col_type = str(col_info[1])
                is_pk = bool(col_info[2]) if len(col_info) > 2 else False
                not_null = bool(col_info[3]) if len(col_info) > 3 else False
                desc = f"{col_name} ({col_type})" if col_type else col_name
                if is_pk:
                    desc += " [PK]"
                if not_null:
                    desc += " [NOT NULL]"
                col_item = QStandardItem(desc)
                col_item.setEditable(False)
                self.manager._set_tree_item_icon(col_item, level="COLUMN")
                col_data = dict(item_data)
                col_data["type"] = "column"
                col_data["column_name"] = col_name
                col_data["data_type"] = col_type
                col_item.setData(col_data, Qt.ItemDataRole.UserRole)
                columns_folder.appendRow(col_item)
            item.appendRow(columns_folder)
            if hasattr(self.manager, "schema_tree"):
                self.manager.schema_tree.expand(columns_folder.index())

        worker.finished_signal.connect(_on_finished)
        worker.start()

    def load_sqlite_table_details(self, table_item, item_data):
        if not item_data or table_item.rowCount() == 0 or table_item.child(0).text() != "Loading...":
            return

        table_item.removeRows(0, table_item.rowCount())

        table_name = item_data.get('table_name')
        conn_data = item_data.get('conn_data')
        if not table_name or not conn_data:
            return

        conn = None
        try:
            conn = db.create_sqlite_connection(conn_data["db_path"])
            cursor = conn.cursor()

            column_items = []
            constraint_items = []
            index_items = []
            pk_cols = []

            cursor.execute(f'PRAGMA table_info("{table_name}");')
            columns = cursor.fetchall()

            if columns:
                for col in columns:
                    cid, name, type, notnull, dflt_value, pk = col

                    desc = f"{name} ({type})"
                    if notnull:
                        desc += " [NOT NULL]"
                    col_item = QStandardItem(desc)
                    col_item.setEditable(False)
                    column_items.append(col_item)

                    if pk > 0:
                        pk_cols.append(name)

            if pk_cols:
                pk_desc = f"[PK] ({', '.join(pk_cols)})"
                pk_item = QStandardItem(pk_desc)
                pk_item.setEditable(False)
                constraint_items.append(pk_item)

            cursor.execute(f'PRAGMA index_list("{table_name}");')
            indexes = cursor.fetchall()

            if indexes:
                for idx in indexes:
                    seq, name, unique, origin, partial = idx

                    if name.startswith("sqlite_autoindex_"):
                        continue

                    cursor.execute(f'PRAGMA index_info("{name}");')
                    idx_cols = cursor.fetchall()
                    col_names = ", ".join([c[2] for c in idx_cols])

                    desc = f"{name} ({col_names})"

                    if origin == 'c':
                        desc += " [UNIQUE]"
                        u_item = QStandardItem(desc)
                        u_item.setEditable(False)
                        constraint_items.append(u_item)
                    elif origin == 'i':
                        if unique:
                            desc += " [UNIQUE]"
                        idx_item = QStandardItem(desc)
                        idx_item.setEditable(False)
                        index_items.append(idx_item)

            cursor.execute(f'PRAGMA foreign_key_list("{table_name}");')
            fks = cursor.fetchall()

            if fks:
                fk_groups = {}
                for id, seq, table, from_col, to_col, on_update, on_delete, match in fks:
                    if id not in fk_groups:
                        fk_groups[id] = {
                            'from_cols': [],
                            'to_cols': [],
                            'table': table,
                            'rules': f"ON UPDATE {on_update} ON DELETE {on_delete}"
                        }
                    fk_groups[id]['from_cols'].append(from_col)
                    fk_groups[id]['to_cols'].append(to_col)

                for id, data in fk_groups.items():
                    from_str = ", ".join(data['from_cols'])
                    to_str = ", ".join(data['to_cols'])
                    desc = f"[FK] ({from_str}) -> {data['table']}({to_str})"
                    desc += f" [{data['rules']}]"
                    fk_item = QStandardItem(desc)
                    fk_item.setEditable(False)
                    constraint_items.append(fk_item)

            columns_folder = QStandardItem(f"Columns ({len(column_items)})")
            columns_folder.setEditable(False)
            if not column_items:
                columns_folder.appendRow(QStandardItem("No columns found"))
            else:
                for item in column_items:
                    columns_folder.appendRow(item)

            constraints_folder = QStandardItem(f"Constraints ({len(constraint_items)})")
            constraints_folder.setEditable(False)
            if not constraint_items:
                constraints_folder.appendRow(QStandardItem("No constraints found"))
            else:
                for item in constraint_items:
                    constraints_folder.appendRow(item)

            indexes_folder = QStandardItem(f"Indexes ({len(index_items)})")
            indexes_folder.setEditable(False)
            if not index_items:
                indexes_folder.appendRow(QStandardItem("No indexes"))
            else:
                for item in index_items:
                    indexes_folder.appendRow(item)

            table_item.appendRow(columns_folder)
            table_item.appendRow(constraints_folder)
            table_item.appendRow(indexes_folder)

        except Exception as e:
            table_item.appendRow(QStandardItem(f"Error: {e}"))
            self.manager.status.showMessage(f"Error loading table details: {e}", 5000)
        finally:
            if conn:
                conn.close()

    def load_postgres_table_details(self, table_item, item_data):
        if not item_data or table_item.rowCount() == 0 or table_item.child(0).text() != "Loading...":
            return

        table_item.removeRows(0, table_item.rowCount())

        schema_name = item_data.get('schema_name')
        table_name = item_data.get('table_name')
        if not table_name or not schema_name or not hasattr(self.manager, 'pg_conn') or self.manager.pg_conn.closed:
            if not hasattr(self.manager, 'pg_conn') or self.manager.pg_conn.closed:
                self.manager.status.showMessage("Connection lost. Please reload schema.", 5000)
            table_item.appendRow(QStandardItem("Error: Connection unavailable"))
            return

        try:
            cursor = self.manager.pg_conn.cursor()

            col_query = """
            SELECT
                a.attname AS column_name,
                format_type(a.atttypid, a.atttypmod) AS data_type,
                NULL AS character_maximum_length,
                CASE WHEN a.attnotnull THEN 'NO' ELSE 'YES' END AS is_nullable,
                pg_get_expr(ad.adbin, ad.adrelid) AS column_default,
                CASE WHEN i.indisprimary THEN 'YES' ELSE 'NO' END AS is_pk
            FROM pg_attribute a
            LEFT JOIN pg_attrdef ad ON a.attrelid = ad.adrelid AND a.attnum = ad.adnum
            LEFT JOIN pg_index i ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey) AND i.indisprimary
            WHERE a.attrelid = %s::regclass
              AND a.attnum > 0
              AND NOT a.attisdropped
            ORDER BY a.attnum;
            """
            full_table_path = f'"{schema_name}"."{table_name}"'
            cursor.execute(col_query, (full_table_path,))
            columns = cursor.fetchall()

            columns_folder = QStandardItem(f"Columns ({len(columns)})")
            columns_folder.setEditable(False)
            
            # Set type so we can route context menus
            columns_group_data = item_data.copy()
            columns_group_data['type'] = 'columns_group'
            columns_group_data['group_name'] = 'Columns'
            columns_folder.setData(columns_group_data, Qt.ItemDataRole.UserRole)

            for col in columns:
                name, dtype, char_max, is_nullable, default, is_pk = col
                desc = f"{name} ({dtype})"
                # dtype already includes length from format_type
                if is_pk == 'YES':
                    desc += " [PK]"
                if is_nullable == 'NO':
                    desc += " [NOT NULL]"

                if default:
                    desc += f" [default: {str(default)}]"

                col_item = QStandardItem(desc)
                col_item.setEditable(False)
                self.manager._set_tree_item_icon(col_item, level="COLUMN")
                
                col_data = item_data.copy()
                col_data['type'] = 'column'
                col_data['column_name'] = name
                col_item.setData(col_data, Qt.ItemDataRole.UserRole)
                
                columns_folder.appendRow(col_item)
            table_item.appendRow(columns_folder)

            con_query = """
            SELECT
                tc.constraint_name,
                tc.constraint_type,
                kcu.column_name
            FROM information_schema.table_constraints tc
            JOIN information_schema.key_column_usage kcu
              ON tc.constraint_name = kcu.constraint_name
              AND tc.table_schema = kcu.table_schema
            WHERE tc.table_schema = %s AND tc.table_name = %s
            ORDER BY tc.constraint_type, tc.constraint_name;
            """
            cursor.execute(con_query, (schema_name, table_name))
            constraints = cursor.fetchall()

            con_map = {}
            for name, type, col in constraints:
                if name not in con_map:
                    con_map[name] = {'type': type, 'cols': []}
                con_map[name]['cols'].append(col)

            constraints_folder = QStandardItem(f"Constraints ({len(con_map)})")
            constraints_folder.setEditable(False)
            
            constraints_group_data = item_data.copy()
            constraints_group_data['type'] = 'constraints_group'
            constraints_group_data['group_name'] = 'Constraints'
            constraints_folder.setData(constraints_group_data, Qt.ItemDataRole.UserRole)

            if not con_map:
                constraints_folder.appendRow(QStandardItem("No constraints"))
            else:
                for name, data in con_map.items():
                    cols_str = ", ".join(data['cols'])
                    desc = f"{name} [{data['type']}] ({cols_str})"
                    con_item = QStandardItem(desc)
                    con_item.setEditable(False)
                    
                    con_data = item_data.copy()
                    con_data['type'] = 'constraint'
                    con_data['constraint_name'] = name
                    con_item.setData(con_data, Qt.ItemDataRole.UserRole)
                    
                    constraints_folder.appendRow(con_item)
            table_item.appendRow(constraints_folder)

            idx_query = "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = %s AND tablename = %s;"
            cursor.execute(idx_query, (schema_name, table_name))
            indexes = cursor.fetchall()

            user_indexes = []
            for name, definition in indexes:
                if name in con_map:
                    continue
                user_indexes.append((name, definition))

            indexes_folder = QStandardItem(f"Indexes ({len(user_indexes)})")
            indexes_folder.setEditable(False)
            
            indexes_group_data = item_data.copy()
            indexes_group_data['type'] = 'indexes_group'
            indexes_group_data['group_name'] = 'Indexes'
            indexes_folder.setData(indexes_group_data, Qt.ItemDataRole.UserRole)

            if not user_indexes:
                indexes_folder.appendRow(QStandardItem("No indexes"))
            else:
                for name, definition in user_indexes:
                    match = re.search(r'USING \w+ \((.*)\)', definition)
                    cols_str = match.group(1) if match else "..."

                    desc = f"{name} ({cols_str})"
                    idx_item = QStandardItem(desc)
                    idx_item.setEditable(False)
                    
                    idx_data = item_data.copy()
                    idx_data['type'] = 'index'
                    idx_data['index_name'] = name
                    idx_item.setData(idx_data, Qt.ItemDataRole.UserRole)
                    
                    indexes_folder.appendRow(idx_item)

            table_item.appendRow(indexes_folder)

            # Load triggers
            trig_query = """
            SELECT 
                t.tgname as trigger_name,
                pg_get_triggerdef(t.oid) as trigger_def,
                t.tgenabled as trigger_enabled
            FROM pg_trigger t
            JOIN pg_class c ON t.tgrelid = c.oid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = %s AND c.relname = %s
            AND NOT t.tgisinternal
            ORDER BY t.tgname;
            """
            cursor.execute(trig_query, (schema_name, table_name))
            triggers = cursor.fetchall()

            triggers_folder = QStandardItem(f"Triggers ({len(triggers)})")
            triggers_folder.setEditable(False)
            # Set data so the context menu system can identify this node
            triggers_group_data = item_data.copy()
            triggers_group_data['type'] = 'triggers_group'
            triggers_group_data['group_name'] = 'Triggers'
            triggers_folder.setData(triggers_group_data, Qt.ItemDataRole.UserRole)

            if not triggers:
                triggers_folder.appendRow(QStandardItem("No triggers"))
            else:
                for trig_name, trig_def, trig_enabled in triggers:
                    # Extract timing and event from definition for display
                    display_name = trig_name
                    if trig_enabled == 'D':
                        display_name += " (disabled)"
                    trig_item = QStandardItem(display_name)
                    trig_item.setEditable(False)
                    self.manager._set_tree_item_icon(trig_item, level="TRIGGER", code=trig_enabled)
                    
                    # Store trigger data in UserRole
                    trig_data = item_data.copy()
                    trig_data['type'] = 'trigger'
                    trig_data['trigger_name'] = trig_name
                    trig_data['trigger_def'] = trig_def
                    trig_data['tgenabled'] = trig_enabled
                    trig_item.setData(trig_data, Qt.ItemDataRole.UserRole)
                    
                    triggers_folder.appendRow(trig_item)

            table_item.appendRow(triggers_folder)

            self._load_table_policies(table_item, item_data, cursor, schema_name, table_name)

        except Exception as e:
            if hasattr(self.manager, 'pg_conn') and self.manager.pg_conn:
                self.manager.pg_conn.rollback()
            table_item.appendRow(QStandardItem(f"Error: {e}"))
            self.manager.status.showMessage(f"Error loading table details: {e}", 5000)

    def load_csv_table_details(self, item, item_data):
        if item.rowCount() > 0 and item.child(0).text() != "Loading...":
            return

        if item.rowCount() == 1 and item.child(0).text() == "Loading...":
            item.removeRow(0)

        conn_data = item_data.get('conn_data')
        table_name = item_data.get('table_name')

        if not conn_data or not table_name:
            self.manager.status.showMessage("Connection or table data is missing for CSV.", 5000)
            return

        self.manager.status.showMessage(f"CSV table details not yet supported for: {table_name}", 3000)

    def _load_table_policies(self, table_item, item_data, cursor, schema_name, table_name):
        try:
            # First, check if RLS is enabled on the table
            rls_query = """
            SELECT relrowsecurity, relforcerowsecurity 
            FROM pg_class c 
            JOIN pg_namespace n ON n.oid = c.relnamespace 
            WHERE n.nspname = %s AND c.relname = %s;
            """
            cursor.execute(rls_query, (schema_name, table_name))
            rls_info = cursor.fetchone()
            
            rls_enabled = False
            rls_forced = False
            if rls_info:
                rls_enabled = rls_info[0]
                rls_forced = rls_info[1]

            # Next, fetch policies
            pol_query = """
            SELECT 
                pol.polname as policy_name,
                pol.polcmd as policy_cmd,
                pol.polpermissive as policy_permissive
            FROM pg_policy pol
            JOIN pg_class c ON pol.polrelid = c.oid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = %s AND c.relname = %s
            ORDER BY pol.polname;
            """
            cursor.execute(pol_query, (schema_name, table_name))
            policies = cursor.fetchall()

            status_text = "RLS Enabled" if rls_enabled else "RLS Disabled"
            folder_text = f"Policies ({len(policies)}) [{status_text}]"
            
            policies_folder = QStandardItem(folder_text)
            policies_folder.setEditable(False)
            
            # Use 'POLICIES_GROUP' for special icon handling if desired
            self.manager._set_tree_item_icon(policies_folder, level="POLICIES_GROUP")
            
            policies_group_data = item_data.copy()
            policies_group_data['type'] = 'policies_group'
            policies_group_data['group_name'] = 'Policies'
            policies_group_data['rls_enabled'] = rls_enabled
            policies_group_data['rls_forced'] = rls_forced
            policies_folder.setData(policies_group_data, Qt.ItemDataRole.UserRole)

            if not policies:
                policies_folder.appendRow(QStandardItem("No policies"))
            else:
                for pol_name, pol_cmd, pol_permissive in policies:
                    cmd_str = pol_cmd.replace('*', 'ALL') if pol_cmd else 'ALL'
                    perm_str = "PERMISSIVE" if pol_permissive else "RESTRICTIVE"
                    display_name = f"{pol_name} ({cmd_str}, {perm_str})"
                    
                    pol_item = QStandardItem(display_name)
                    pol_item.setEditable(False)
                    self.manager._set_tree_item_icon(pol_item, level="POLICY")
                    
                    pol_data = item_data.copy()
                    pol_data['type'] = 'policy'
                    pol_data['policy_name'] = pol_name
                    pol_data['policy_cmd'] = cmd_str
                    pol_data['policy_permissive'] = pol_permissive
                    pol_item.setData(pol_data, Qt.ItemDataRole.UserRole)
                    
                    policies_folder.appendRow(pol_item)

            table_item.appendRow(policies_folder)
        except Exception as e:
            # Append error row quietly for policies
            policies_folder = QStandardItem("Policies (Error)")
            policies_folder.appendRow(QStandardItem(f"Error: {e}"))
            table_item.appendRow(policies_folder)
