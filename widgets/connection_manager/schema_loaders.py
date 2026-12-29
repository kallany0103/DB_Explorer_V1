import os
import sqlite3 as sqlite
from PySide6.QtCore import Qt
from PySide6.QtGui import QStandardItem, QColor, QFontMetrics, QPainter
from PySide6.QtWidgets import QHeaderView, QStyledItemDelegate, QStyle, QApplication
from ui.icons import get_icon

import db
from db.catalog import pg_queries, sqlite_queries
from widgets.connection_manager.schema_tree_model import SchemaTreeModel, _SchemaNode


class TypeColumnDelegate(QStyledItemDelegate):
    """Custom delegate for Column 1 of schema tree to render default text color with a right-aligned status dot light."""

    def paint(self, painter, option, index):
        item_text = index.data(Qt.ItemDataRole.DisplayRole) or ""
        is_healthy = index.data(Qt.ItemDataRole.UserRole + 3)
        if is_healthy is not None or item_text.startswith("Data Source"):
            self.initStyleOption(option, index)
            style = option.widget.style() if option.widget else QApplication.style()
            style.drawControl(QStyle.ControlElement.CE_ItemViewItem, option, painter, option.widget)

            if is_healthy is None:
                is_healthy = True
            dot_color = QColor("#10b981") if is_healthy else QColor("#ef4444")

            painter.save()
            painter.setFont(option.font)
            fm = QFontMetrics(option.font)
            text_width = fm.horizontalAdvance(item_text)

            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(dot_color)
            dot_x = option.rect.left() + text_width + 10
            dot_y = option.rect.top() + (option.rect.height() - 6) // 2
            painter.drawEllipse(dot_x, dot_y, 6, 6)
            painter.restore()
        else:
            super().paint(painter, option, index)


def _create_loading_item(manager):
    item = QStandardItem("Loading...")
    item.setEditable(False)
    return item


class SchemaLoader:
    def __init__(self, manager):
        self.manager = manager

    def _prepare_schema_tree(self):
        if self.manager.schema_tree.model() is not self.manager.schema_model:
            self.manager.schema_tree.setModel(self.manager.schema_model)
        self.manager.schema_model.clear()
        self.manager.schema_model.setHorizontalHeaderLabels(["Name", "Type"])
        self.manager.schema_tree.setItemDelegateForColumn(1, TypeColumnDelegate(self.manager.schema_tree))
        if hasattr(self.manager, "schema_status_label"):
            self.manager.schema_status_label.setText("")
        self.manager._default_schema_status = ""

        header = self.manager.schema_tree.header()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.manager._apply_schema_header_style()
        self.manager.tree_helpers.update_schema_column_widths()

    def _connect_expand_handler(self):
        existing_connection = getattr(self.manager, "_expanded_connection", None)
        if existing_connection is not None:
            try:
                self.manager.schema_tree.expanded.disconnect(existing_connection)
            except TypeError:
                pass
        self.manager._expanded_connection = self.manager.schema_tree.expanded.connect(
            self.manager.table_details_loader.load_tables_on_expand)

    def populate_sqlite_schema(self, data, skip_restore=False):
        conn_data = data.get("conn_data", {})
        rows = data.get("rows", [])
        status_text = f"{len(rows):,} tables/views"
        if hasattr(self.manager, "schema_status_label"):
            self.manager.schema_status_label.setText(status_text)
        self.manager._default_schema_status = status_text

        virtual_model = getattr(self.manager, "_schema_tree_model", None)
        if virtual_model is not None and isinstance(virtual_model, SchemaTreeModel):
            nodes = []
            for name, type_str in rows:
                node = _SchemaNode(
                    text=name,
                    type_text=type_str.capitalize(),
                    icon_level="TABLE" if type_str == "table" else "VIEW",
                    user_data={"db_type": "sqlite", "conn_data": conn_data, "table_name": name},
                )
                if type_str in ("table", "view"):
                    node.add_child(_SchemaNode(text="Loading...", parent=node))
                nodes.append(node)
            if self.manager.schema_tree.model() is not virtual_model:
                self.manager.schema_tree.setModel(virtual_model)
            header = self.manager.schema_tree.header()
            header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
            header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
            self.manager._apply_schema_header_style()
            virtual_model.set_root_nodes(nodes)
            self.manager.tree_helpers.update_schema_column_widths()
            self._connect_expand_handler()
            if not skip_restore:
                self.manager._restore_schema_tree_expansion_state(conn_data.get("id"))
            return

        self._prepare_schema_tree()
        for name, type_str in rows:
            name_item = QStandardItem(name)
            name_item.setEditable(False)
            self.manager._set_tree_item_icon(name_item, level="TABLE" if type_str == "table" else "VIEW")
            name_item.setData({'db_type': 'sqlite', 'conn_data': conn_data, 'table_name': name}, Qt.ItemDataRole.UserRole)
            type_item = QStandardItem(type_str.capitalize())
            type_item.setEditable(False)
            if type_str in ['table', 'view']:
                name_item.appendRow(_create_loading_item(self.manager))
            self.manager.schema_model.appendRow([name_item, type_item])
        self._connect_expand_handler()
        if not skip_restore:
            self.manager._restore_schema_tree_expansion_state(conn_data.get("id"))

    def load_sqlite_schema(self, conn_data):
        db_path = conn_data.get("db_path")
        if not db_path or not os.path.exists(db_path):
            self.manager.status.showMessage(
                f"Error: SQLite DB path not found: {db_path}", 5000)
            return
        try:
            conn = sqlite.connect(db_path)
            cursor = conn.cursor()
            cursor.execute(sqlite_queries.LIST_TABLES_AND_VIEWS)
            rows = cursor.fetchall()
            conn.close()
            self.populate_sqlite_schema({
                "conn_data": conn_data,
                "rows": rows,
            })

        except Exception as e:
            self.manager.status.showMessage(f"Error loading SQLite schema: {e}", 5000)

    def populate_postgres_schema(self, data, skip_restore=False):
        conn_data = data.get("conn_data", {})
        schemas = data.get("schemas", [])
        status_text = f"{len(schemas):,} schemas"
        if hasattr(self.manager, "schema_status_label"):
            self.manager.schema_status_label.setText(status_text)
        self.manager._default_schema_status = status_text

        if hasattr(self.manager, "pg_conn") and self.manager.pg_conn and not self.manager.pg_conn.closed:
            try:
                self.manager.pg_conn.close()
            except Exception:
                pass
        self.manager.pg_conn = None

        virtual_model = getattr(self.manager, "_schema_tree_model", None)
        if virtual_model is not None and isinstance(virtual_model, SchemaTreeModel):
            schemas_root = _SchemaNode(
                text="Schemas",
                type_text="Group",
                icon_level="GROUP_SCHEMAS",
                user_data={'db_type': 'postgres', 'type': 'schemas_root', 'conn_data': conn_data},
            )
            for schema_name in schemas:
                snode = _SchemaNode(
                    text=schema_name,
                    type_text="Schema",
                    icon_level="SCHEMA",
                    user_data={'db_type': 'postgres', 'schema_name': schema_name, 'type': 'schema', 'conn_data': conn_data},
                )
                snode.add_child(_SchemaNode(text="Loading...", parent=snode))
                schemas_root.add_child(snode)

            fdw_root = _SchemaNode(
                text="Foreign Data Wrappers",
                type_text="Group",
                icon_level="FDW_ROOT",
                user_data={'db_type': 'postgres', 'type': 'fdw_root', 'conn_data': conn_data},
            )
            fdw_root.add_child(_SchemaNode(text="Loading...", parent=fdw_root))

            ext_root = _SchemaNode(
                text="Extensions",
                type_text="Group",
                icon_level="EXTENSION_ROOT",
                user_data={'db_type': 'postgres', 'type': 'extension_root', 'conn_data': conn_data},
            )
            ext_root.add_child(_SchemaNode(text="Loading...", parent=ext_root))

            lang_root = _SchemaNode(
                text="Languages",
                type_text="Group",
                icon_level="LANGUAGE_ROOT",
                user_data={'db_type': 'postgres', 'type': 'language_root', 'conn_data': conn_data},
            )
            lang_root.add_child(_SchemaNode(text="Loading...", parent=lang_root))

            if self.manager.schema_tree.model() is not virtual_model:
                self.manager.schema_tree.setModel(virtual_model)
            header = self.manager.schema_tree.header()
            header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
            header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
            self.manager._apply_schema_header_style()
            virtual_model.set_root_nodes([schemas_root, fdw_root, ext_root, lang_root])
            self.manager.tree_helpers.update_schema_column_widths()
            self._connect_expand_handler()
            if not skip_restore:
                self.manager._restore_schema_tree_expansion_state(conn_data.get("id"))
            return

        self._prepare_schema_tree()

        schemas_root = QStandardItem("Schemas")
        schemas_root.setEditable(False)
        self.manager._set_tree_item_icon(schemas_root, level="GROUP_SCHEMAS")
        schemas_root.setData({'db_type': 'postgres', 'type': 'schemas_root', 'conn_data': conn_data}, Qt.ItemDataRole.UserRole)

        for schema_name in schemas:
            schema_item = QStandardItem(schema_name)
            schema_item.setEditable(False)
            self.manager._set_tree_item_icon(schema_item, level="SCHEMA")
            schema_item.setData({'db_type': 'postgres', 'schema_name': schema_name,
                                 'type': 'schema', 'conn_data': conn_data}, Qt.ItemDataRole.UserRole)
            schema_item.appendRow(_create_loading_item(self.manager))
            type_item = QStandardItem("Schema")
            type_item.setEditable(False)
            schemas_root.appendRow([schema_item, type_item])

        schemas_type_item = QStandardItem("Group")
        schemas_type_item.setEditable(False)
        self.manager.schema_model.appendRow([schemas_root, schemas_type_item])

        fdw_root = QStandardItem("Foreign Data Wrappers")
        fdw_root.setEditable(False)
        self.manager._set_tree_item_icon(fdw_root, level="FDW_ROOT")
        fdw_root.setData({'db_type': 'postgres', 'type': 'fdw_root', 'conn_data': conn_data}, Qt.ItemDataRole.UserRole)
        fdw_root.appendRow(_create_loading_item(self.manager))

        fdw_type_item = QStandardItem("Group")
        fdw_type_item.setEditable(False)
        self.manager.schema_model.appendRow([fdw_root, fdw_type_item])

        ext_root = QStandardItem("Extensions")
        ext_root.setEditable(False)
        self.manager._set_tree_item_icon(ext_root, level="EXTENSION_ROOT")
        ext_root.setData({'db_type': 'postgres', 'type': 'extension_root', 'conn_data': conn_data}, Qt.ItemDataRole.UserRole)
        ext_root.appendRow(_create_loading_item(self.manager))

        ext_type_item = QStandardItem("Group")
        ext_type_item.setEditable(False)
        self.manager.schema_model.appendRow([ext_root, ext_type_item])

        lang_root = QStandardItem("Languages")
        lang_root.setEditable(False)
        self.manager._set_tree_item_icon(lang_root, level="LANGUAGE_ROOT")
        lang_root.setData({'db_type': 'postgres', 'type': 'language_root', 'conn_data': conn_data}, Qt.ItemDataRole.UserRole)
        lang_root.appendRow(_create_loading_item(self.manager))

        lang_type_item = QStandardItem("Group")
        lang_type_item.setEditable(False)
        self.manager.schema_model.appendRow([lang_root, lang_type_item])

        self._connect_expand_handler()
        if not skip_restore:
            self.manager._restore_schema_tree_expansion_state(conn_data.get("id"))

    def populate_single_uds_data_source(self, conn_data, entry, collapse=False):
        """Update only the targeted UDP data source node in the virtual tree model."""
        uds_model = getattr(self.manager, "_schema_tree_model", None)
        if uds_model is not None and self.manager.schema_tree.model() is uds_model:
            uds_model.upsert_source_entry(conn_data, entry)

    def populate_uds_schema(self, data, skip_restore=False):
        self.manager.last_uds_schema_data = data
        conn_data = data.get("conn_data", {})
        conn_id = conn_data.get("id")
        if conn_id is not None and hasattr(self.manager, "_uds_schema_cache"):
            self.manager._uds_schema_cache[conn_id] = data
        data_sources = data.get("data_sources", [])

        uds_model = getattr(self.manager, "_schema_tree_model", None)
        if uds_model is not None and isinstance(uds_model, SchemaTreeModel):
            if self.manager.schema_tree.model() is not uds_model:
                self.manager.schema_tree.setModel(uds_model)
            self.manager.schema_tree.setItemDelegateForColumn(1, TypeColumnDelegate(self.manager.schema_tree))
            header = self.manager.schema_tree.header()
            header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
            header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
            self.manager._apply_schema_header_style()
            uds_model.set_schema_data(data)
            status_text = f"{len(data_sources):,} data sources"
            if hasattr(self.manager, "schema_status_label"):
                self.manager.schema_status_label.setText(status_text)
            self.manager._default_schema_status = status_text
            self.manager.tree_helpers.update_schema_column_widths()
            self._connect_expand_handler()
            if not skip_restore:
                self.manager._restore_schema_tree_expansion_state(conn_data.get("id"))

    # Alias for backwards compatibility
    populate_uds_datasource_schema = populate_uds_schema

    def load_postgres_schema(self, conn_data):
        pg_conn = None
        try:
            pg_conn = db.get_pooled_postgres_connection(
                conn_data,
                application_name=f"Universal SQL Client (Schema Loader) - {conn_data.get('database', 'postgres')}",
                use_pool=True
            )
            if not pg_conn:
                raise Exception("Failed to establish connection")
            cursor = pg_conn.cursor()
            cursor.execute(pg_queries.LIST_USER_SCHEMA_NAMES)
            schemas = [row[0] for row in cursor.fetchall()]
            cursor.close()
            self.populate_postgres_schema({
                "conn_data": conn_data,
                "schemas": schemas,
            })
        except Exception as e:
            self.manager.status.showMessage(f"Error loading schemas: {e}", 5000)
            if hasattr(self.manager, 'pg_conn') and self.manager.pg_conn:
                self.manager.pg_conn.close()
        finally:
            if pg_conn:
                try:
                    db.return_pooled_postgres_connection(conn_data, conn=pg_conn)
                except Exception:
                    pass

    def update_schema_context(self, schema_name, schema_type, table_count):
        if not hasattr(self.manager.main_window, 'schema_model') or not hasattr(self.manager.main_window, 'schema_tree'):
            return

        self.manager.main_window.schema_model.clear()
        self.manager.main_window.schema_model.setHorizontalHeaderLabels(["Database Schema"])

        root = self.manager.main_window.schema_model.invisibleRootItem()

        name_item = QStandardItem(f"Name : {schema_name}")
        type_item = QStandardItem(f"Type : {schema_type}")
        table_item = QStandardItem(f"Tables : {table_count}")

        name_item.setEditable(False)
        type_item.setEditable(False)
        table_item.setEditable(False)

        root.appendRow(name_item)
        root.appendRow(type_item)
        root.appendRow(table_item)

        self.manager.main_window.schema_tree.expandAll()

    def load_csv_schema(self, conn_data):
        folder_path = conn_data.get("db_path")
        if not folder_path or not os.path.exists(folder_path):
            self.manager.status.showMessage(f"CSV folder not found: {folder_path}", 5000)
            return

        try:
            csv_files = [f for f in os.listdir(folder_path) if f.lower().endswith('.csv')]
            self.populate_csv_schema({
                "conn_data": conn_data,
                "files": csv_files,
            })

        except Exception as e:
            self.manager.status.showMessage(f"Error loading CSV folder: {e}", 5000)

    def populate_csv_schema(self, data, skip_restore=False):
        conn_data = data.get("conn_data", {})
        schema = data.get("schema") or {}
        csv_files = data.get("files", [])
        table_keys = sorted(schema.keys()) if schema else csv_files
        status_text = f"{len(table_keys):,} CSV file(s)"
        if hasattr(self.manager, "schema_status_label"):
            self.manager.schema_status_label.setText(status_text)
        self.manager._default_schema_status = status_text

        virtual_model = getattr(self.manager, "_schema_tree_model", None)
        if virtual_model is not None and isinstance(virtual_model, SchemaTreeModel):
            nodes = []
            for name in table_keys:
                display_name = name if schema else os.path.splitext(name)[0]
                node = _SchemaNode(
                    text=display_name,
                    type_text="Table",
                    icon_name="msc.table",
                    icon_color="#4CAF50",
                    user_data={'db_type': 'csv', 'type': 'table', 'table_name': name, 'conn_data': conn_data},
                )
                if schema:
                    for col in schema[name].get("columns", []):
                        col_type = str(col.get("type", ""))
                        col_text = f"{col['name']} ({col_type})" if col_type else col["name"]
                        node.add_child(_SchemaNode(
                            text=col_text,
                            icon_name="msc.symbol-field",
                            icon_color="#64748B",
                            parent=node,
                        ))
                else:
                    node.add_child(_SchemaNode(text="Loading...", parent=node))
                nodes.append(node)
            if self.manager.schema_tree.model() is not virtual_model:
                self.manager.schema_tree.setModel(virtual_model)
            header = self.manager.schema_tree.header()
            header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
            header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
            self.manager._apply_schema_header_style()
            virtual_model.set_root_nodes(nodes)
            self.manager.tree_helpers.update_schema_column_widths()
            self._connect_expand_handler()
            if not skip_restore:
                self.manager._restore_schema_tree_expansion_state(conn_data.get("id"))
            return

        self._prepare_schema_tree()
        for name in table_keys:
            display_name = name if schema else os.path.splitext(name)[0]
            table_item = QStandardItem(get_icon("msc.table", color="#4CAF50"), display_name)
            table_item.setEditable(False)
            table_item.setData({'db_type': 'csv', 'type': 'table', 'table_name': name, 'conn_data': conn_data}, Qt.ItemDataRole.UserRole)
            if schema:
                for col in schema[name].get("columns", []):
                    col_type_str = str(col.get("type", ""))
                    col_text = f"{col['name']} ({col_type_str})" if col_type_str else col["name"]
                    col_item = QStandardItem(get_icon("msc.symbol-field", color="#64748B"), col_text)
                    col_item.setEditable(False)
                    col_type = QStandardItem("")
                    col_type.setEditable(False)
                    table_item.appendRow([col_item, col_type])
            else:
                table_item.appendRow(_create_loading_item(self.manager))
            type_item = QStandardItem("Table")
            type_item.setEditable(False)
            self.manager.schema_model.appendRow([table_item, type_item])
        if not skip_restore:
            self.manager._restore_schema_tree_expansion_state(conn_data.get("id"))

    def populate_excel_schema(self, data, skip_restore=False):
        """Render Excel sheet views and their columns in the schema tree."""
        conn_data = data.get("conn_data", {})
        schema = data.get("schema", {})
        virtual_model = getattr(self.manager, "_schema_tree_model", None)
        if virtual_model is not None and isinstance(virtual_model, SchemaTreeModel):
            nodes = []
            for table_name in sorted(schema.keys()):
                sheet_node = _SchemaNode(
                    text=table_name,
                    type_text="Table",
                    icon_name="msc.table",
                    icon_color="#16A34A",
                    user_data={
                        "db_type": "excel",
                        "type": "table",
                        "table_name": table_name,
                        "conn_data": conn_data,
                    },
                )
                for col in schema[table_name].get("columns", []):
                    col_type = str(col.get("type", ""))
                    col_text = f"{col['name']} ({col_type})" if col_type else col["name"]
                    sheet_node.add_child(_SchemaNode(
                        text=col_text,
                        icon_name="msc.symbol-field",
                        icon_color="#64748B",
                        parent=sheet_node,
                    ))
                nodes.append(sheet_node)
            if self.manager.schema_tree.model() is not virtual_model:
                self.manager.schema_tree.setModel(virtual_model)
            header = self.manager.schema_tree.header()
            header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
            header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
            self.manager._apply_schema_header_style()
            virtual_model.set_root_nodes(nodes)
            status_text = f"{len(schema):,} Excel sheet(s)"
            if hasattr(self.manager, "schema_status_label"):
                self.manager.schema_status_label.setText(status_text)
            self.manager._default_schema_status = status_text
            self.manager.tree_helpers.update_schema_column_widths()
            if not skip_restore:
                self.manager._restore_schema_tree_expansion_state(conn_data.get("id"))

    def populate_salesforce_schema(self, data, skip_restore=False):
        """UI-only: render the Salesforce SObject list emitted by SalesforceSchemaWorker."""
        try:
            self.manager._last_salesforce_schema_data = data
            conn_data = data.get("conn_data", {})
            tables = data.get("tables", [])
            table_entries = data.get("table_entries", [])
            label_map = {
                entry.get("name"): entry.get("label")
                for entry in table_entries
                if isinstance(entry, dict) and entry.get("name")
            }

            if not tables:
                self.manager.status.showMessage("No SObjects found or access restricted.", 5000)
                return

            conn_id = conn_data.get("id") or conn_data.get("connection_id") or "default"
            from widgets.connection_manager.favorites import get_favorite_tables
            favs = get_favorite_tables(conn_id)

            cached_tables: set[str] = set()
            try:
                from db.engines.duckdb_manager import DuckDBManager
                from db.engines.salesforce_dlt import get_synced_tables
                db_path = DuckDBManager.get_salesforce_duckdb_path(conn_id)
                cached_tables = {t["name"].lower() for t in get_synced_tables(db_path)}
            except Exception:
                cached_tables = set()

            core_crm = {
                "account", "contact", "lead", "opportunity", "case",
                "task", "event", "campaign", "contract", "order",
                "product2", "pricebook2", "quote", "asset", "solution",
            }
            user_sec = {
                "user", "profile", "userrole", "group", "groupmember",
                "permissionset", "permissionsetassignment",
            }

            fav_tables = [t for t in tables if t.lower() in favs]
            crm_tables = [t for t in tables if t.lower() in core_crm]
            user_tables = [t for t in tables if t.lower() in user_sec]
            custom_tables = [t for t in tables if t.lower().endswith("__c")]
            all_sorted = sorted(tables, key=lambda x: x.lower())

            self._prepare_schema_tree()
            status_text = f"{len(tables):,} objects"
            if hasattr(self.manager, "schema_status_label"):
                self.manager.schema_status_label.setText(status_text)
            self.manager._default_schema_status = status_text

            def _create_table_node(t_name):
                t_lower = t_name.lower()
                is_fav = t_lower in favs
                is_cached = t_lower in cached_tables
                is_core = t_lower in core_crm

                lbl = label_map.get(t_name, "")
                tag = " • Cached" if is_cached else ""
                t_type_text = f"Table{tag}"

                tip_lines = [f"Salesforce SObject: {t_name}"]
                if lbl and lbl.lower() != t_name.lower():
                    tip_lines.append(f"Label: {lbl}")
                if is_fav:
                    tip_lines.append("In Favorites")
                if is_cached:
                    tip_lines.append("Cached locally in DuckDB (Fast offline queries)")

                node = _SchemaNode(
                    text=t_name,
                    type_text=t_type_text,
                    tooltip="\n".join(tip_lines),
                    icon_name="msc.table",
                    icon_color="#1E88E5" if is_core else "#4CAF50",
                    user_data={
                        "type": "salesforce_table",
                        "db_type": "SALESFORCE",
                        "table": t_name,
                        "table_name": t_name,
                        "conn_data": conn_data,
                        "label": lbl,
                        "is_fav": is_fav,
                        "is_cached": is_cached,
                    },
                )
                node.add_child(_SchemaNode(text="Loading...", parent=node))
                return node

            virtual_model = getattr(self.manager, "_schema_tree_model", None)
            if virtual_model is not None and isinstance(virtual_model, SchemaTreeModel):
                cat_nodes = []
                default_expand_rows = []
                categories = (
                    ("Favorites", "msc.star-full", "#FFC107", sorted(fav_tables, key=str.lower), True, False),
                    ("Core CRM", "msc.checklist", "#1E88E5", sorted(crm_tables, key=str.lower), True, False),
                    ("User & Security", "msc.organization", "#8E24AA", sorted(user_tables, key=str.lower), False, False),
                    ("Custom Objects", "msc.extensions", "#E65100", sorted(custom_tables, key=str.lower), False, True),
                    ("All Objects", "msc.database", "#78909C", all_sorted, False, False),
                )
                for cat_name, cat_icon, cat_color, table_list, default_expanded, allow_empty in categories:
                    if not table_list and not allow_empty:
                        continue
                    folder = _SchemaNode(
                        text=f"{cat_name} ({len(table_list)})",
                        type_text="Category",
                        icon_name=cat_icon,
                        icon_color=cat_color,
                        user_data={"type": "category", "name": cat_name},
                    )
                    if table_list:
                        for t_name in table_list:
                            folder.add_child(_create_table_node(t_name))
                    elif allow_empty:
                        folder.add_child(_SchemaNode(
                            text="No custom objects found (*__c)",
                            type_text="Info",
                            is_muted=True,
                            user_data={"type": "info"},
                            parent=folder,
                        ))
                    if default_expanded:
                        default_expand_rows.append(len(cat_nodes))
                    cat_nodes.append(folder)

                if self.manager.schema_tree.model() is not virtual_model:
                    self.manager.schema_tree.setModel(virtual_model)
                header = self.manager.schema_tree.header()
                header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
                header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
                self.manager._apply_schema_header_style()
                virtual_model.set_root_nodes(cat_nodes)
                for row_idx in default_expand_rows:
                    idx = virtual_model.index(row_idx, 0)
                    self.manager.schema_tree.expand(idx)
            else:
                self.manager.schema_model.clear()
                self.manager.schema_model.setHorizontalHeaderLabels(["Name", "Type"])
                all_node = QStandardItem(get_icon("mdi.folder-outline", "#6b7280"), f"All Objects ({len(all_sorted)})")
                all_node.setEditable(False)
                all_node.setData({"type": "category", "conn_data": conn_data}, Qt.ItemDataRole.UserRole)
                all_type = QStandardItem("Category")
                all_type.setEditable(False)
                for tbl in all_sorted:
                    is_cached = tbl.lower() in cached_tables
                    item = QStandardItem(get_icon("msc.table", "#1E88E5" if tbl.lower() in core_crm else "#4CAF50"), tbl)
                    item.setEditable(False)
                    item.setData({
                        "type": "salesforce_table",
                        "db_type": "SALESFORCE",
                        "table": tbl,
                        "table_name": tbl,
                        "conn_data": conn_data,
                        "is_cached": is_cached,
                    }, Qt.ItemDataRole.UserRole)
                    type_item = QStandardItem("Table • Cached" if is_cached else "Table")
                    type_item.setEditable(False)
                    all_node.appendRow([item, type_item])
                self.manager.schema_model.appendRow([all_node, all_type])
                self.manager.schema_tree.expand(self.manager.schema_model.indexFromItem(all_node))

            self.manager.tree_helpers.update_schema_column_widths()
            if not skip_restore:
                self.manager._restore_schema_tree_expansion_state(conn_data.get("id"))
        except Exception as exc:
            self.manager.status.showMessage(f"Error loading Salesforce schema: {exc}", 5000)

    def populate_servicenow_schema(self, data, skip_restore=False):
        """UI-only: render the ServiceNow table list emitted by ServiceNowSchemaWorker."""
        try:
            self.manager._last_servicenow_schema_data = data
            conn_data = data.get("conn_data", {})
            tables = data.get("tables", [])
            table_entries = data.get("table_entries", [])
            label_map = {
                entry.get("name"): entry.get("label")
                for entry in table_entries
                if isinstance(entry, dict) and entry.get("name")
            }

            if not tables:
                self.manager.status.showMessage("No tables found or access restricted.", 5000)
                return

            conn_id = conn_data.get("id") or conn_data.get("connection_id") or "default"
            from widgets.connection_manager.favorites import get_favorite_tables
            favs = get_favorite_tables(conn_id)

            from db.engines.duckdb_manager import DuckDBManager
            from db.engines.servicenow_dlt import get_synced_tables
            db_path = DuckDBManager.get_servicenow_duckdb_path(conn_id)
            cached_tables = set(t.lower() for t in get_synced_tables(db_path))

            core_names = {
                "incident", "incident_task", "problem", "problem_task",
                "change_request", "change_task", "task", "sys_user",
                "sys_user_group", "cmdb_ci", "cmdb_ci_server", "sc_request",
                "sc_req_item", "sc_task", "kb_knowledge",
            }

            # Categories
            fav_tables = [t for t in tables if t.lower() in favs]
            itsm_tables = [t for t in tables if t.lower() in core_names]
            cmdb_tables = [t for t in tables if any(t.lower().startswith(p) for p in ("cmdb_", "alm_", "ast_"))]
            user_tables = [t for t in tables if any(t.lower().startswith(p) for p in ("sys_user", "sys_group"))]
            custom_tables = [t for t in tables if t.lower().startswith("u_") or t.lower().startswith("x_")]
            all_sorted = sorted(tables, key=lambda x: x.lower())

            self._prepare_schema_tree()
            status_text = f"{len(tables):,} tables"
            if hasattr(self.manager, "schema_status_label"):
                self.manager.schema_status_label.setText(status_text)
            self.manager._default_schema_status = status_text

            def _create_table_node(t_name):
                t_lower = t_name.lower()
                is_fav = t_lower in favs
                is_cached = t_lower in cached_tables
                is_core = t_lower in core_names

                lbl = label_map.get(t_name, "")
                tag = " • Cached" if is_cached else ""
                t_type_text = f"Table{tag}"

                tip_lines = [f"ServiceNow Table: {t_name}"]
                if lbl and lbl.lower() != t_name.lower():
                    tip_lines.append(f"Label: {lbl}")
                if is_fav:
                    tip_lines.append("In Favorites")
                if is_cached:
                    tip_lines.append("Cached locally for fast offline queries")

                node = _SchemaNode(
                    text=t_name,
                    type_text=t_type_text,
                    tooltip="\n".join(tip_lines),
                    icon_name="msc.table",
                    icon_color="#1E88E5" if is_core else "#4CAF50",
                    user_data={
                        'db_type': 'servicenow',
                        'table_name': t_name,
                        'conn_data': conn_data,
                        'label': lbl,
                        'is_fav': is_fav,
                        'is_cached': is_cached,
                    },
                )
                node.add_child(_SchemaNode(text="Loading...", parent=node))
                return node

            virtual_model = getattr(self.manager, "_schema_tree_model", None)
            if virtual_model is not None and isinstance(virtual_model, SchemaTreeModel):
                cat_nodes = []
                default_expand_rows = []
                categories = (
                    ("Favorites", "msc.star-full", "#FFC107", sorted(fav_tables, key=str.lower), True, False),
                    ("IT Service Management", "msc.checklist", "#1E88E5", sorted(itsm_tables, key=str.lower), True, False),
                    ("CMDB & Infrastructure", "msc.server", "#43A047", sorted(cmdb_tables, key=str.lower), False, False),
                    ("User Administration", "msc.organization", "#8E24AA", sorted(user_tables, key=str.lower), False, False),
                    ("Custom Tables", "msc.extensions", "#E65100", sorted(custom_tables, key=str.lower), False, True),
                    ("All Tables", "msc.database", "#78909C", all_sorted, False, False),
                )
                for cat_name, cat_icon, cat_color, table_list, default_expanded, allow_empty in categories:
                    if not table_list and not allow_empty:
                        continue
                    folder = _SchemaNode(
                        text=f"{cat_name} ({len(table_list)})",
                        type_text="Category",
                        icon_name=cat_icon,
                        icon_color=cat_color,
                        user_data={"type": "category", "name": cat_name},
                    )
                    if table_list:
                        for t_name in table_list:
                            folder.add_child(_create_table_node(t_name))
                    elif allow_empty:
                        folder.add_child(_SchemaNode(
                            text="No custom tables found (u_*, x_*)",
                            type_text="Info",
                            is_muted=True,
                            user_data={"type": "info"},
                            parent=folder,
                        ))
                    if default_expanded:
                        default_expand_rows.append(len(cat_nodes))
                    cat_nodes.append(folder)

                if self.manager.schema_tree.model() is not virtual_model:
                    self.manager.schema_tree.setModel(virtual_model)
                header = self.manager.schema_tree.header()
                header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
                header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
                self.manager._apply_schema_header_style()
                virtual_model.set_root_nodes(cat_nodes)
                status_text = f"{len(tables):,} tables"
                if hasattr(self.manager, "schema_status_label"):
                    self.manager.schema_status_label.setText(status_text)
                self.manager._default_schema_status = status_text
                for row_idx in default_expand_rows:
                    idx = virtual_model.index(row_idx, 0)
                    if idx.isValid():
                        self.manager.schema_tree.expand(idx)
                self.manager.tree_helpers.update_schema_column_widths()
                self._connect_expand_handler()
                if not skip_restore:
                    self.manager._restore_schema_tree_expansion_state(conn_data.get("id"))

        except Exception as e:
            self.manager.status.showMessage(f"Error loading ServiceNow schema: {e}", 5000)

    def populate_oracle_schema(self, data, skip_restore=False):
        """UI-only: render the Oracle schema list emitted by OracleSchemaWorker."""
        try:
            conn_data = data.get("conn_data", {})
            schemas = data.get("schemas", [])
            status_text = f"{len(schemas):,} schemas"
            if hasattr(self.manager, "schema_status_label"):
                self.manager.schema_status_label.setText(status_text)
            self.manager._default_schema_status = status_text

            virtual_model = getattr(self.manager, "_schema_tree_model", None)
            if virtual_model is not None and isinstance(virtual_model, SchemaTreeModel):
                schemas_root = _SchemaNode(
                    text="Schemas",
                    type_text="Group",
                    icon_level="GROUP_SCHEMAS",
                    user_data={
                        "db_type": "oracle",
                        "type": "oracle_schemas_root",
                        "conn_data": conn_data,
                    },
                )
                for owner in schemas:
                    schema_node = _SchemaNode(
                        text=owner,
                        type_text="Schema",
                        icon_level="SCHEMA",
                        user_data={
                            "db_type": "oracle",
                            "type": "oracle_schema",
                            "schema_name": owner,
                            "conn_data": conn_data,
                        },
                    )
                    schema_node.add_child(_SchemaNode(text="Loading...", parent=schema_node))
                    schemas_root.add_child(schema_node)

                pub_dblinks_root = _SchemaNode(
                    text="Public Database Links",
                    type_text="Group",
                    icon_level="FDW_ROOT",
                    user_data={"db_type": "oracle", "type": "oracle_public_dblinks_root", "conn_data": conn_data},
                )
                pub_dblinks_root.add_child(_SchemaNode(text="Loading...", parent=pub_dblinks_root))

                pub_synonyms_root = _SchemaNode(
                    text="Public Synonyms",
                    type_text="Group",
                    icon_level="EXTENSION_ROOT",
                    user_data={"db_type": "oracle", "type": "oracle_public_synonyms_root", "conn_data": conn_data},
                )
                pub_synonyms_root.add_child(_SchemaNode(text="Loading...", parent=pub_synonyms_root))

                if self.manager.schema_tree.model() is not virtual_model:
                    self.manager.schema_tree.setModel(virtual_model)
                header = self.manager.schema_tree.header()
                header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
                header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
                self.manager._apply_schema_header_style()
                virtual_model.set_root_nodes([schemas_root, pub_dblinks_root, pub_synonyms_root])
                self.manager.tree_helpers.update_schema_column_widths()
                self._connect_expand_handler()
                if not skip_restore:
                    self.manager._restore_schema_tree_expansion_state(conn_data.get("id"))
                return
        except Exception as e:
            self.manager.status.showMessage(f"Error loading Oracle schema: {e}", 5000)
