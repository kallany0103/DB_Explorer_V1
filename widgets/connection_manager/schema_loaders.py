import os
import sqlite3 as sqlite
from PySide6.QtCore import Qt
from PySide6.QtGui import QStandardItem, QColor, QFontMetrics, QPainter
from PySide6.QtWidgets import QHeaderView, QStyledItemDelegate, QStyle, QApplication
from ui.icons import get_icon

import db
from db.connectors import (
    get_connector,
    is_flat_file,
    is_oracle,
    is_postgres,
    normalize_connector_code,
)
from db.unified_view_builder import quote_ident
from widgets.connection_manager.table_details import _create_empty_item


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
    manager._spinner.start(item)
    return item


class SchemaLoader:
    def __init__(self, manager):
        self.manager = manager

    def _prepare_schema_tree(self):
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
        if hasattr(self.manager, '_expanded_connection'):
            try:
                self.manager.schema_tree.expanded.disconnect(
                    self.manager._expanded_connection)
            except TypeError:
                pass
        self.manager._expanded_connection = self.manager.schema_tree.expanded.connect(
            self.manager.table_details_loader.load_tables_on_expand)

    def populate_sqlite_schema(self, data, skip_restore=False):
        conn_data = data.get("conn_data", {})
        rows = data.get("rows", [])

        self._prepare_schema_tree()
        status_text = f"{len(rows):,} tables/views"
        if hasattr(self.manager, "schema_status_label"):
            self.manager.schema_status_label.setText(status_text)
        self.manager._default_schema_status = status_text

        for name, type_str in rows:
            name_item = QStandardItem(name)
            name_item.setEditable(False)
            if type_str == 'table':
                self.manager._set_tree_item_icon(name_item, level="TABLE")
            else:
                self.manager._set_tree_item_icon(name_item, level="VIEW")

            item_data = {
                'db_type': 'sqlite',
                'conn_data': conn_data,
                'table_name': name
            }
            name_item.setData(item_data, Qt.ItemDataRole.UserRole)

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
            cursor.execute(
                "SELECT name, type FROM sqlite_master WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%' ORDER BY type, name;")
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

        self._prepare_schema_tree()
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

    def _create_uds_object_row(
        self,
        t_name: str,
        t_type: str,
        sch_name: str,
        alias: str,
        qual: str,
        conn_data: dict,
        ds_data: dict,
        is_csv_src: bool = False,
        is_flat_file_src: bool = False,
    ) -> list[QStandardItem]:
        """Build a [name_item, type_item] row for a UDS table or view."""
        table_item = QStandardItem(t_name)
        table_item.setEditable(False)
        self.manager._set_tree_item_icon(
            table_item,
            level="TABLE" if is_flat_file_src else ("VIEW" if t_type == "VIEW" else "TABLE"),
        )
        table_item.setData({
            "db_type": "udp",
            "type": "table",
            "table_name": t_name,
            "schema_name": sch_name,
            "alias": alias,
            "qualified_name": qual,
            "table_type": t_type,
            "conn_data": conn_data,
            "ds_data": ds_data,
        }, Qt.ItemDataRole.UserRole)
        table_item.appendRow(_create_loading_item(self.manager))
        type_item = QStandardItem("Table" if is_csv_src else t_type.capitalize())
        type_item.setEditable(False)
        return [table_item, type_item]

    def _append_uds_grouped_objects(
        self,
        parent_item: QStandardItem,
        rows_spec: list[tuple[str, str, str, str]],
        sch_name: str,
        alias: str,
        conn_data: dict,
        ds_data: dict,
    ) -> None:
        """Append Tables and Views group folders under parent_item for Postgres/Oracle UDS."""
        tables_rows = [spec for spec in rows_spec if spec[1] != "VIEW"]
        views_rows = [spec for spec in rows_spec if spec[1] == "VIEW"]
        groups = (
            ("Tables", "GROUP_TABLES", "No tables", tables_rows),
            ("Views", "GROUP_VIEWS", "No views", views_rows),
        )
        for group_name, icon_level, empty_label, items in groups:
            group_item = QStandardItem(group_name)
            group_item.setEditable(False)
            self.manager._set_tree_item_icon(group_item, level=icon_level)
            group_item.setData({
                "db_type": "udp",
                "type": "uds_group",
                "group_name": group_name,
                "schema_name": sch_name,
                "alias": alias,
                "conn_data": conn_data,
                "ds_data": ds_data,
            }, Qt.ItemDataRole.UserRole)
            if items:
                for obj_name, obj_type, obj_sch, qual in items:
                    group_item.appendRow(
                        self._create_uds_object_row(
                            obj_name, obj_type, obj_sch, alias, qual, conn_data, ds_data
                        )
                    )
            else:
                group_item.appendRow(_create_empty_item(empty_label))
            group_type_item = QStandardItem("Group")
            group_type_item.setEditable(False)
            parent_item.appendRow([group_item, group_type_item])

    def _populate_uds_ds_item(self, ds_item, ds_type_item, conn_data, entry, collapse_main):
        """Populate a single UDS data source row and its schema/table children."""
        ds_data = entry.get("ds_data", {})
        schemas_map = entry.get("schemas") or {}
        foreign_tables = entry.get("foreign_tables", [])

        is_healthy = bool(ds_data.get("is_healthy", True))
        alias = ds_data.get("alias") or ds_data.get("short_name") or ds_data.get("source_name") or "source"
        ds_name = ds_data.get("display_name") or ds_data.get("name") or alias
        source_type = normalize_connector_code(ds_data.get("source_type") or "POSTGRES")
        spec = get_connector(source_type)
        is_pg_or_oracle = is_postgres(source_type) or is_oracle(source_type)
        mode_label = ds_data.get("mode_label") or ("Cached" if (ds_data.get("sync_mode") or "live") == "cached" else "Live")

        ds_item.setText(f"{ds_name}  ({alias})")
        if ds_data.get("health_error"):
            ds_item.setToolTip(f"Connection error: {ds_data['health_error']}")
        elif spec and spec.is_file_based:
            fpath = ds_data.get("db_path") or ds_data.get("file_path") or ""
            ds_item.setToolTip(f"{ds_name} ({alias}) • Local File" + (f"\n{fpath}" if fpath else ""))
        elif source_type == "SERVICENOW":
            inst = ds_data.get("instance_url") or ""
            ds_item.setToolTip(f"{ds_name} ({alias}) • Cached locally" + (f"\n{inst}" if inst else ""))
        elif mode_label == "Cached":
            ds_item.setToolTip(f"{ds_name} ({alias}) • Cached local copy")
        else:
            host = ds_data.get("host") or ds_data.get("dsn") or ""
            ds_item.setToolTip(f"{ds_name} ({alias}) • Live (no local cache)" + (f"\nHost: {host}" if host else ""))
        self.manager._set_tree_item_icon(ds_item, level="DATA_SOURCE", code=source_type)

        ds_item_data = dict(ds_data)
        ds_item_data["type"] = "data_source"
        ds_item_data["conn_data"] = conn_data
        ds_item_data["is_healthy"] = is_healthy
        ds_item_data["alias"] = alias
        ds_item.setData(ds_item_data, Qt.ItemDataRole.UserRole)
        ds_item.setData(ds_data.get("id"), Qt.ItemDataRole.UserRole + 1)
        ds_item.setData("DATA_SOURCE", Qt.ItemDataRole.UserRole + 2)

        is_single_schema = (
            collapse_main
            and len(schemas_map) == 1
            and "main" in schemas_map
            and ((spec and spec.is_file_based) or is_oracle(source_type) or source_type == "SERVICENOW")
        )

        if schemas_map and not is_single_schema:
            for sch_name, tbls in schemas_map.items():
                sch_item = QStandardItem(sch_name)
                sch_item.setEditable(False)
                self.manager._set_tree_item_icon(sch_item, level="SCHEMA")
                sch_item.setData({
                    "db_type": "udp",
                    "type": "schema",
                    "schema_name": sch_name,
                    "alias": alias,
                    "conn_data": conn_data,
                    "ds_data": ds_data,
                }, Qt.ItemDataRole.UserRole)

                if is_pg_or_oracle:
                    rows_spec = [
                        (
                            t.get("name"),
                            (t.get("type") or "TABLE").upper(),
                            sch_name,
                            f"{alias}.{sch_name}.{t.get('name')}",
                        )
                        for t in tbls
                    ]
                    self._append_uds_grouped_objects(
                        sch_item, rows_spec, sch_name, alias, conn_data, ds_data
                    )
                else:
                    for t in tbls:
                        t_name = t.get("name")
                        t_type = (t.get("type") or "TABLE").upper()
                        sch_item.appendRow(
                            self._create_uds_object_row(
                                t_name,
                                t_type,
                                sch_name,
                                alias,
                                f"{alias}.{sch_name}.{t_name}",
                                conn_data,
                                ds_data,
                            )
                        )

                sch_type_item = QStandardItem("Schema")
                sch_type_item.setEditable(False)
                ds_item.appendRow([sch_item, sch_type_item])
        elif is_pg_or_oracle:
            rows_spec = [
                (
                    ft.get("table_name"),
                    (ft.get("table_type") or "TABLE").upper(),
                    ft.get("schema_name", "main"),
                    f"{alias}.{ft.get('table_name')}"
                    if ft.get("schema_name", "main") == "main" and is_oracle(source_type)
                    else f"{alias}.{ft.get('schema_name', 'main')}.{ft.get('table_name')}",
                )
                for ft in foreign_tables
            ]
            self._append_uds_grouped_objects(
                ds_item, rows_spec, "main", alias, conn_data, ds_data
            )
        else:
            for ft in foreign_tables:
                ft_name = ft.get("table_name")
                ft_schema = ft.get("schema_name", "main")
                t_type = (ft.get("table_type") or "TABLE").upper()
                is_csv_src = source_type == "CSV"
                is_flat_file_src = is_flat_file(source_type)
                qual = (
                    f"{alias}.{ft_name}"
                    if is_flat_file_src
                    or (ft_schema == "main" and (source_type in ("SQLITE", "SERVICENOW") or is_oracle(source_type)))
                    else f"{alias}.{ft_schema}.{ft_name}"
                )
                ds_item.appendRow(
                    self._create_uds_object_row(
                        ft_name,
                        t_type,
                        ft_schema,
                        alias,
                        qual,
                        conn_data,
                        ds_data,
                        is_csv_src=is_csv_src,
                        is_flat_file_src=is_flat_file_src,
                    )
                )

        ds_type_item.setText(mode_label)
        ds_type_item.setData(is_healthy, Qt.ItemDataRole.UserRole + 3)

    def populate_single_uds_data_source(self, conn_data, entry, collapse=False):
        """Update only the targeted UDS data source node in the active schema tree."""
        ds_data = entry.get("ds_data", {})
        target_ds_id = ds_data.get("id")
        if target_ds_id is None or not hasattr(self.manager, "schema_model"):
            return

        collapse_main = bool(conn_data.get("collapse_main_schema", True))
        model = self.manager.schema_model
        for r in range(model.rowCount()):
            ds_item = model.item(r, 0)
            if not ds_item:
                continue
            if ds_item.data(Qt.ItemDataRole.UserRole + 1) == target_ds_id:
                ds_type_item = model.item(r, 1)
                idx = model.indexFromItem(ds_item)
                was_expanded = self.manager.schema_tree.isExpanded(idx)
                ds_item.removeRows(0, ds_item.rowCount())
                self._populate_uds_ds_item(ds_item, ds_type_item, conn_data, entry, collapse_main)
                if collapse:
                    self.manager.schema_tree.collapse(idx)
                elif was_expanded:
                    self.manager.schema_tree.expand(idx)
                break

    def populate_uds_schema(self, data, skip_restore=False):
        self.manager.last_uds_schema_data = data
        conn_data = data.get("conn_data", {})
        conn_id = conn_data.get("id")
        if conn_id is not None and hasattr(self.manager, "_uds_schema_cache"):
            self.manager._uds_schema_cache[conn_id] = data
        data_sources = data.get("data_sources", [])
        collapse_main = bool(conn_data.get("collapse_main_schema", True))

        self._prepare_schema_tree()
        status_text = f"{len(data_sources):,} data sources"
        if hasattr(self.manager, "schema_status_label"):
            self.manager.schema_status_label.setText(status_text)
        self.manager._default_schema_status = status_text

        for entry in data_sources:
            ds_item = QStandardItem()
            ds_item.setEditable(False)
            ds_type_item = QStandardItem()
            ds_type_item.setEditable(False)
            self._populate_uds_ds_item(ds_item, ds_type_item, conn_data, entry, collapse_main)
            self.manager.schema_model.appendRow([ds_item, ds_type_item])



        # 3. Add Unified Views root node
        unified_views = data.get("unified_views", [])
        uv_root = QStandardItem()
        uv_root.setEditable(False)
        self.manager._set_tree_item_icon(uv_root, level="GROUP_VIEWS")
        uv_root_data = {
            'db_type': 'udp',
            'type': 'unified_views_root',
            'group_name': 'Unified Views',
            'conn_data': conn_data
        }
        uv_root.setData(uv_root_data, Qt.ItemDataRole.UserRole)
        self.populate_unified_views_node(uv_root, conn_data, unified_views)

        uv_type_item = QStandardItem("Group")
        uv_type_item.setEditable(False)
        self.manager.schema_model.appendRow([uv_root, uv_type_item])

        self._connect_expand_handler()
        if not skip_restore:
            self.manager._restore_schema_tree_expansion_state(conn_data.get("id"))

    def populate_unified_views_node(self, uv_root, conn_data, unified_views):
        """Populate or refresh the children and label of the Unified Views root node."""
        uv_label = f"Unified Views ({len(unified_views)})" if unified_views else "Unified Views"
        uv_root.setText(uv_label)
        uv_root.removeRows(0, uv_root.rowCount())

        if not unified_views:
            uv_root.appendRow(_create_empty_item("No unified views"))
            return

        for uv in unified_views:
            v_name = uv.get("view_name")
            v_schema = uv.get("schema_name", "uds_views")
            obj_type = (uv.get("object_type") or "VIEW").upper()
            is_virtual = bool(uv.get("is_virtual", False))

            view_item = QStandardItem(v_name)
            view_item.setEditable(False)
            self.manager._set_tree_item_icon(view_item, level="VIEW" if obj_type == "VIEW" else "TABLE")

            view_data = {
                'db_type': 'udp',
                'type': 'unified_view',
                'table_name': v_name,
                'schema_name': v_schema,
                'qualified_name': f"{quote_ident(v_schema)}.{quote_ident(v_name)}",
                'table_type': obj_type,
                'object_type': obj_type,
                'is_virtual': is_virtual,
                'select_sql': uv.get("select_sql", ""),
                'conn_data': conn_data
            }
            view_item.setData(view_data, Qt.ItemDataRole.UserRole)
            view_item.appendRow(_create_loading_item(self.manager))

            type_label = "View" if (is_virtual or obj_type == "VIEW") else "View (Cached)"
            v_type_item = QStandardItem(type_label)
            v_type_item.setEditable(False)
            uv_root.appendRow([view_item, v_type_item])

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
            cursor.execute(
                "SELECT nspname FROM pg_namespace WHERE nspname NOT LIKE 'pg_%%' AND nspname != 'information_schema' ORDER BY nspname;")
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
        csv_files = data.get("files", [])

        self._prepare_schema_tree()
        status_text = f"{len(csv_files):,} CSV files"
        if hasattr(self.manager, "schema_status_label"):
            self.manager.schema_status_label.setText(status_text)
        self.manager._default_schema_status = status_text

        for file_name in csv_files:
            display_name, _ = os.path.splitext(file_name)
            table_item = QStandardItem(get_icon("msc.table", color="#4CAF50"), display_name)
            table_item.setEditable(False)
            table_item.setData({
                'db_type': 'csv',
                'type': 'table',
                'table_name': file_name,
                'conn_data': conn_data
            }, Qt.ItemDataRole.UserRole)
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

        self._prepare_schema_tree()
        status_text = f"{len(schema):,} Excel sheet(s)"
        if hasattr(self.manager, "schema_status_label"):
            self.manager.schema_status_label.setText(status_text)
        self.manager._default_schema_status = status_text

        for table_name in sorted(schema.keys()):
            table_item = QStandardItem(get_icon("msc.table", color="#16A34A"), table_name)
            table_item.setEditable(False)
            table_item.setData({
                "db_type": "excel",
                "type": "table",
                "table_name": table_name,
                "conn_data": conn_data,
            }, Qt.ItemDataRole.UserRole)

            for col in schema[table_name].get("columns", []):
                col_item = QStandardItem(get_icon("msc.symbol-field", color="#64748B"), col["name"])
                col_item.setEditable(False)
                col_type = QStandardItem(str(col.get("type", "")))
                col_type.setEditable(False)
                table_item.appendRow([col_item, col_type])

            type_item = QStandardItem("Sheet")
            type_item.setEditable(False)
            self.manager.schema_model.appendRow([table_item, type_item])

        if not skip_restore:
            self.manager._restore_schema_tree_expansion_state(conn_data.get("id"))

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

            from db.duckdb_manager import DuckDBManager
            from db.servicenow_dlt import get_synced_tables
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

            def _create_table_pair(t_name):
                t_lower = t_name.lower()
                is_fav = t_lower in favs
                is_cached = t_lower in cached_tables
                is_core = t_lower in core_names

                if is_core:
                    icon = get_icon("msc.table", color="#1E88E5")
                else:
                    icon = get_icon("msc.table", color="#4CAF50")

                t_item = QStandardItem(icon, t_name)
                t_item.setEditable(False)

                lbl = label_map.get(t_name, "")
                tag = " • Cached" if is_cached else ""
                if lbl and lbl.lower() != t_name.lower():
                    t_type_text = f"Table ({lbl}){tag}"
                else:
                    t_type_text = f"Table{tag}"

                tip_lines = [f"ServiceNow Table: {t_name}"]
                if lbl and lbl.lower() != t_name.lower():
                    tip_lines.append(f"Label: {lbl}")
                if is_fav:
                    tip_lines.append("In Favorites")
                if is_cached:
                    tip_lines.append("Cached locally in DuckDB (Fast offline queries)")
                t_item.setToolTip("\n".join(tip_lines))

                t_item.setData({
                    'db_type': 'servicenow',
                    'table_name': t_name,
                    'conn_data': conn_data,
                    'label': lbl,
                    'is_fav': is_fav,
                    'is_cached': is_cached,
                }, Qt.ItemDataRole.UserRole)

                tp_item = QStandardItem(t_type_text)
                tp_item.setEditable(False)
                return t_item, tp_item

            def _append_category(cat_name, cat_icon, cat_color, table_list, default_expanded=False, allow_empty=False):
                if not table_list and not allow_empty:
                    return None
                folder_item = QStandardItem(get_icon(cat_icon, color=cat_color), f"{cat_name} ({len(table_list)})")
                folder_item.setEditable(False)
                folder_item.setData({"type": "category", "name": cat_name}, Qt.ItemDataRole.UserRole)
                folder_type = QStandardItem("Category")
                folder_type.setEditable(False)

                if table_list:
                    for t_name in table_list:
                        t_item, tp_item = _create_table_pair(t_name)
                        folder_item.appendRow([t_item, tp_item])
                elif allow_empty:
                    empty_item = QStandardItem("No custom tables found (u_*, x_*)")
                    empty_item.setEditable(False)
                    empty_item.setData({"type": "info"}, Qt.ItemDataRole.UserRole)
                    empty_type = QStandardItem("Info")
                    empty_type.setEditable(False)
                    folder_item.appendRow([empty_item, empty_type])

                self.manager.schema_model.appendRow([folder_item, folder_type])
                if default_expanded:
                    folder_idx = self.manager.schema_model.indexFromItem(folder_item)
                    self.manager.schema_tree.expand(folder_idx)
                return folder_item

            # 1. Favorites (if any)
            if fav_tables:
                _append_category("Favorites", "msc.star-full", "#FFC107", sorted(fav_tables, key=lambda x: x.lower()), default_expanded=True)

            # 2. IT Service Management
            _append_category("IT Service Management", "msc.checklist", "#1E88E5", sorted(itsm_tables, key=lambda x: x.lower()), default_expanded=True)

            # 3. CMDB & Infrastructure
            _append_category("CMDB & Infrastructure", "msc.server", "#43A047", sorted(cmdb_tables, key=lambda x: x.lower()), default_expanded=False)

            # 4. User Administration
            _append_category("User Administration", "msc.organization", "#8E24AA", sorted(user_tables, key=lambda x: x.lower()), default_expanded=False)

            # 5. Custom Tables (u_*, x_*)
            _append_category("Custom Tables", "msc.extensions", "#E65100", sorted(custom_tables, key=lambda x: x.lower()), default_expanded=False, allow_empty=True)

            # 6. All Tables (A-Z)
            _append_category("All Tables", "msc.database", "#78909C", all_sorted, default_expanded=False)

            self._connect_expand_handler()
            if not skip_restore:
                self.manager._restore_schema_tree_expansion_state(conn_data.get("id"))

        except Exception as e:
            self.manager.status.showMessage(f"Error loading ServiceNow schema: {e}", 5000)

    def populate_oracle_schema(self, data, skip_restore=False):
        """UI-only: render the Oracle schema list emitted by OracleSchemaWorker.

        Builds a hierarchical tree::

            Schemas
              ├── SCOTT       (oracle_schema node, lazy-loaded on expand)
              │   ├── Tables
              │   ├── Views
              │   ├── Materialized Views
              │   ├── Procedures
              │   ├── Functions
              │   └── Sequences
              └── HR
                  └── ...
        """
        try:
            conn_data = data.get("conn_data", {})
            schemas = data.get("schemas", [])
            self._prepare_schema_tree()
            status_text = f"{len(schemas):,} schemas"
            if hasattr(self.manager, "schema_status_label"):
                self.manager.schema_status_label.setText(status_text)
            self.manager._default_schema_status = status_text

            schemas_root = QStandardItem("Schemas")
            schemas_root.setEditable(False)
            self.manager._set_tree_item_icon(schemas_root, level="GROUP_SCHEMAS")
            schemas_root.setData(
                {
                    'db_type': 'oracle',
                    'type': 'oracle_schemas_root',
                    'conn_data': conn_data,
                },
                Qt.ItemDataRole.UserRole,
            )

            for owner in schemas:
                schema_item = QStandardItem(owner)
                schema_item.setEditable(False)
                self.manager._set_tree_item_icon(schema_item, level="SCHEMA")
                schema_item.setData(
                    {
                        'db_type': 'oracle',
                        'type': 'oracle_schema',
                        'schema_name': owner,
                        'conn_data': conn_data,
                    },
                    Qt.ItemDataRole.UserRole,
                )
                schema_item.appendRow(_create_loading_item(self.manager))

                type_item = QStandardItem("Schema")
                type_item.setEditable(False)
                schemas_root.appendRow([schema_item, type_item])

            schemas_type_item = QStandardItem("Group")
            schemas_type_item.setEditable(False)
            self.manager.schema_model.appendRow([schemas_root, schemas_type_item])

            # Public Database Links root
            pub_dblinks_root = QStandardItem("Public Database Links")
            pub_dblinks_root.setEditable(False)
            self.manager._set_tree_item_icon(pub_dblinks_root, level="FDW_ROOT")
            pub_dblinks_root.setData(
                {'db_type': 'oracle', 'type': 'oracle_public_dblinks_root', 'conn_data': conn_data},
                Qt.ItemDataRole.UserRole
            )
            pub_dblinks_root.appendRow(_create_loading_item(self.manager))
            pub_dblinks_type = QStandardItem("Group")
            pub_dblinks_type.setEditable(False)
            self.manager.schema_model.appendRow([pub_dblinks_root, pub_dblinks_type])

            # Public Synonyms root
            pub_synonyms_root = QStandardItem("Public Synonyms")
            pub_synonyms_root.setEditable(False)
            self.manager._set_tree_item_icon(pub_synonyms_root, level="EXTENSION_ROOT")
            pub_synonyms_root.setData(
                {'db_type': 'oracle', 'type': 'oracle_public_synonyms_root', 'conn_data': conn_data},
                Qt.ItemDataRole.UserRole
            )
            pub_synonyms_root.appendRow(_create_loading_item(self.manager))
            pub_synonyms_type = QStandardItem("Group")
            pub_synonyms_type.setEditable(False)
            self.manager.schema_model.appendRow([pub_synonyms_root, pub_synonyms_type])

            self._connect_expand_handler()
            if not skip_restore:
                self.manager._restore_schema_tree_expansion_state(conn_data.get("id"))

        except Exception as e:
            self.manager.status.showMessage(f"Error loading Oracle schema: {e}", 5000)
