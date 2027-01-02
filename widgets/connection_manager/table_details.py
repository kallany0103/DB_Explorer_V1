import re

import db
from db.catalog import oracle_queries, pg_queries, sqlite_queries
from db.connectors import is_oracle, is_postgres, normalize_connector_code
from db.engines.duckdb_manager import DuckDBManager
from PySide6.QtCore import QObject, Qt
from PySide6.QtGui import QStandardItem, QColor
from widgets.connection_manager.schema_tree_model import SchemaTreeModel, _SchemaNode
from workers.task_runner import run_task
from workers.unified_view_workers import _filter_referenced_sources
from workers.workers import WorkerThread




def _create_loading_item(manager):
    item = QStandardItem("Loading...")
    item.setEditable(False)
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



def _item_is_alive(item: QStandardItem | None) -> bool:
    """Return True if *item* still belongs to an active QStandardItemModel."""
    if item is None:
        return False
    try:
        return item.model() is not None
    except RuntimeError:
        return False


def _is_awaiting_load(item: QStandardItem | None) -> bool:
    """Return True if *item* is alive and currently holds the 'Loading...' placeholder."""
    if not _item_is_alive(item):
        return False
    try:
        return item.rowCount() > 0 and item.child(0) is not None and item.child(0).text() == "Loading..."
    except RuntimeError:
        return False


class TableDetailsLoader:
    def __init__(self, manager):
        self.manager = manager

    def _run_tree_task(self, item, item_data, fetch_fn, apply_fn, *, sync: bool = False, status_prefix: str = "Error"):
        """Execute *fetch_fn* off the GUI thread (unless *sync* is True) and apply results to *item*."""
        if not _is_awaiting_load(item):
            return
        if not sync and isinstance(item_data, dict):
            if item_data.get("_tree_loading"):
                return
            item_data["_tree_loading"] = True

        def _handle_success(payload):
            if isinstance(item_data, dict):
                item_data.pop("_tree_loading", None)
            if not _is_awaiting_load(item):
                return
            item.removeRows(0, item.rowCount())
            try:
                apply_fn(payload)
            except Exception as exc:
                item.appendRow(QStandardItem(f"Error: {exc}"))
                self.manager.status.showMessage(f"{status_prefix}: {exc}", 5000)
            self.manager._restore_schema_tree_expansion_state()

        def _handle_error(err_msg):
            if isinstance(item_data, dict):
                item_data.pop("_tree_loading", None)
            if not _is_awaiting_load(item):
                return
            item.removeRows(0, item.rowCount())
            item.appendRow(QStandardItem(f"Error: {err_msg}"))
            self.manager.status.showMessage(f"{status_prefix}: {err_msg}", 5000)

        begin = getattr(self.manager, "_begin_schema_reload", None)
        finish = getattr(self.manager, "_finish_schema_reload", None)
        if callable(begin):
            begin()

        def _finish_reload():
            if callable(finish):
                finish()

        if sync:
            try:
                try:
                    payload = fetch_fn()
                except Exception as exc:
                    _handle_error(str(exc))
                    return
                _handle_success(payload)
            finally:
                _finish_reload()
            return

        def _on_success(payload):
            try:
                _handle_success(payload)
            finally:
                _finish_reload()

        def _on_error(err_msg):
            try:
                _handle_error(err_msg)
            finally:
                _finish_reload()

        pool = getattr(self.manager, "thread_pool", None)
        parent = self.manager if isinstance(self.manager, QObject) else None
        run_task(
            fetch_fn,
            on_success=_on_success,
            on_error=_on_error,
            thread_pool=pool,
            parent=parent,
        )

    @staticmethod
    def _with_pooled_pg(conn_data: dict, app_suffix: str, fn):
        """Acquire a pooled PostgreSQL connection, run *fn(cursor)*, and return it safely."""
        conn = db.get_pooled_postgres_connection(
            conn_data,
            application_name=f"Universal SQL Client ({app_suffix}) - {conn_data.get('database', 'postgres')}",
            use_pool=True,
        )
        if not conn:
            raise ConnectionError("Failed to establish PostgreSQL connection")
        cur = None
        try:
            cur = conn.cursor()
            return fn(cur)
        finally:
            if cur is not None:
                try:
                    cur.close()
                except Exception:
                    pass
            db.return_pooled_postgres_connection(conn_data, conn=conn)

    def _run_virtual_task(self, index, model: SchemaTreeModel, fetch_fn, build_nodes_fn, status_prefix: str = "Error") -> None:
        """Run *fetch_fn* off the GUI thread and populate *index* inside *model*."""
        if not index.isValid():
            return
        node = model._node_for_index(index)
        item_data = node.user_data
        if not item_data or not node.is_awaiting_load():
            return
        if item_data.get("_tree_loading"):
            return
        item_data["_tree_loading"] = True

        def _on_success(payload):
            item_data.pop("_tree_loading", None)
            if self.manager.schema_tree.model() is not model or not node.is_awaiting_load():
                return
            try:
                children = build_nodes_fn(payload)
            except Exception as exc:
                model.set_node_children(index, [_SchemaNode(text=f"Error: {exc}", is_muted=True)])
                self.manager.status.showMessage(f"{status_prefix}: {exc}", 5000)
                return
            model.set_node_children(index, children)

        def _on_error(err_msg):
            item_data.pop("_tree_loading", None)
            if self.manager.schema_tree.model() is not model or not node.is_awaiting_load():
                return
            model.set_node_children(index, [_SchemaNode(text=f"Error: {err_msg}", is_muted=True)])
            self.manager.status.showMessage(f"{status_prefix}: {err_msg}", 5000)

        run_task(
            fetch_fn,
            on_success=_on_success,
            on_error=_on_error,
            thread_pool=getattr(self.manager, "thread_pool", None),
            parent=self.manager if isinstance(self.manager, QObject) else None,
        )

    def _expand_oracle_virtual(self, index, model: SchemaTreeModel, item_data: dict) -> None:
        """Dispatch all Oracle lazy-expand operations directly onto the virtual tree model."""
        node = model._node_for_index(index)
        if not node.is_awaiting_load():
            return
        node_type = item_data.get("type", "")
        conn_data = item_data.get("conn_data")

        if node_type == "oracle_schema":
            groups = []
            for group_name, _, icon_level in self._ORACLE_GROUPS:
                gdata = dict(item_data)
                gdata["type"] = "oracle_schema_group"
                gdata["group_name"] = group_name
                gnode = _SchemaNode(text=group_name, type_text="Group", icon_level=icon_level, user_data=gdata)
                gnode.add_child(_SchemaNode(text="Loading...", parent=gnode))
                groups.append(gnode)
            model.set_node_children(index, groups)
            return

        if node_type == "oracle_schema_group":
            group_name = item_data.get("group_name", "")
            owner = item_data.get("schema_name", "")
            oracle_type = {group: ot for group, ot, _ in self._ORACLE_GROUPS}.get(group_name)
            if not oracle_type or not owner or not conn_data:
                model.set_node_children(index, [_SchemaNode(text="No data", is_muted=True)])
                return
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

            def _fetch_group():
                conn = db.get_pooled_oracle_connection(conn_data=conn_data)
                if not conn:
                    raise ConnectionError("Could not connect to Oracle")
                cur = conn.cursor()
                try:
                    if oracle_type == "JAVA_GROUP":
                        cur.execute(oracle_queries.LIST_JAVA_OBJECTS, {"owner": owner})
                    else:
                        cur.execute(oracle_queries.LIST_OBJECTS_BY_TYPE, {"owner": owner, "obj_type": oracle_type})
                    return cur.fetchall()
                finally:
                    cur.close()
                    conn.close()

            def _build_group(objects):
                if not objects:
                    return [_SchemaNode(text=f"No {group_name.lower()} found", is_muted=True)]
                nodes = []
                for obj_name, obj_actual_type in objects:
                    obj_data = dict(item_data)
                    nt = (obj_actual_type or "").upper()
                    if nt in ("TABLE", "VIEW", "MATERIALIZED VIEW"):
                        obj_data["type"] = "table"
                    elif nt in ("PACKAGE", "PACKAGE BODY"):
                        obj_data["type"] = "package"
                    elif nt == "PROCEDURE":
                        obj_data["type"] = "procedure"
                    elif nt == "FUNCTION":
                        obj_data["type"] = "function"
                    elif nt == "SEQUENCE":
                        obj_data["type"] = "sequence"
                    elif nt == "TRIGGER":
                        obj_data["type"] = "trigger"
                    elif nt in ("TYPE", "TYPE BODY"):
                        obj_data["type"] = "type"
                    elif nt == "SYNONYM":
                        obj_data["type"] = "synonym"
                    elif nt == "DATABASE LINK":
                        obj_data["type"] = "oracle_dblink"
                    elif nt.startswith("JAVA"):
                        obj_data["type"] = "java"
                    else:
                        obj_data["type"] = nt.lower()
                    obj_data["table_name"] = obj_name
                    obj_data["table_type"] = obj_actual_type
                    obj_node = _SchemaNode(
                        text=obj_name,
                        type_text=type_label if oracle_type != "JAVA_GROUP" else obj_actual_type.title(),
                        icon_level=icon_level,
                        user_data=obj_data,
                    )
                    if obj_actual_type in ("TABLE", "VIEW", "MATERIALIZED VIEW"):
                        obj_node.add_child(_SchemaNode(text="Loading...", parent=obj_node))
                    nodes.append(obj_node)
                return nodes

            self._run_virtual_task(index, model, _fetch_group, _build_group, f"Error loading Oracle {group_name}")
            return

        if node_type == "oracle_public_dblinks_root":
            def _fetch_links():
                conn = db.get_pooled_oracle_connection(conn_data=conn_data)
                if not conn:
                    raise ConnectionError("Could not connect to Oracle")
                cur = conn.cursor()
                try:
                    cur.execute(oracle_queries.LIST_PUBLIC_DB_LINKS)
                    return cur.fetchall()
                finally:
                    cur.close()
                    conn.close()

            def _build_links(links):
                if not links:
                    return [_SchemaNode(text="No public database links found", is_muted=True)]
                return [
                    _SchemaNode(
                        text=db_link,
                        type_text=f"DB Link to {host}" if host else "DB Link",
                        icon_level="FDW",
                        user_data={**item_data, "type": "oracle_dblink", "dblink_name": db_link},
                    )
                    for db_link, host in links
                ]

            self._run_virtual_task(index, model, _fetch_links, _build_links, "Error loading Public DB Links")
            return

        if node_type == "oracle_public_synonyms_root":
            def _fetch_syns():
                conn = db.get_pooled_oracle_connection(conn_data=conn_data)
                if not conn:
                    raise ConnectionError("Could not connect to Oracle")
                cur = conn.cursor()
                try:
                    cur.execute(oracle_queries.LIST_PUBLIC_SYNONYMS)
                    return cur.fetchall()
                finally:
                    cur.close()
                    conn.close()

            def _build_syns(synonyms):
                if not synonyms:
                    return [_SchemaNode(text="No public synonyms found", is_muted=True)]
                return [
                    _SchemaNode(
                        text=syn_name,
                        type_text=f"Synonym for {target_owner}.{target_name}",
                        icon_level="EXTENSION",
                        user_data={**item_data, "type": "oracle_synonym", "synonym_name": syn_name},
                    )
                    for syn_name, target_owner, target_name in synonyms
                ]

            self._run_virtual_task(index, model, _fetch_syns, _build_syns, "Error loading Public Synonyms")
            return

        # Table / view / materialized view column & constraint details
        table_name = item_data.get("table_name")
        owner = (item_data.get("schema_name") or "").upper() or None
        if not table_name or not conn_data:
            return

        def _fetch_details():
            conn = db.get_pooled_oracle_connection(conn_data=conn_data)
            if not conn:
                raise ConnectionError("Could not connect to Oracle")
            cur = conn.cursor()
            try:
                if owner:
                    cur.execute(oracle_queries.GET_ALL_TAB_COLUMNS, {"owner": owner, "tname": table_name})
                    col_rows = cur.fetchall()
                    cur.execute(oracle_queries.GET_ALL_PK_COLUMNS, {"owner": owner, "tname": table_name})
                    pk_set = {r[0] for r in cur.fetchall()}
                else:
                    cur.execute(oracle_queries.GET_USER_TAB_COLUMNS, {"tname": table_name})
                    col_rows = cur.fetchall()
                    cur.execute(oracle_queries.GET_USER_PK_COLUMNS, {"tname": table_name})
                    pk_set = {r[0] for r in cur.fetchall()}
                return col_rows, pk_set
            finally:
                cur.close()
                conn.close()

        def _build_details(payload):
            col_rows, pk_set = payload
            folder = _SchemaNode(text=f"Columns ({len(col_rows)})")
            for col_name, data_type, nullable, data_length, precision, scale in col_rows:
                if data_type == "NUMBER" and precision is not None:
                    type_str = f"NUMBER({precision},{scale or 0})"
                elif data_type in ("VARCHAR2", "CHAR", "NVARCHAR2", "NCHAR") and data_length:
                    type_str = f"{data_type}({data_length})"
                else:
                    type_str = str(data_type or "")
                suffix = " [PK]" if col_name in pk_set else ""
                if nullable == "N":
                    suffix += " [NOT NULL]"
                folder.add_child(_SchemaNode(
                    text=f"{col_name} ({type_str}){suffix}",
                    icon_level="COLUMN",
                    user_data={**item_data, "type": "column", "column_name": col_name, "data_type": type_str},
                    parent=folder,
                ))
            return [folder]

        self._run_virtual_task(index, model, _fetch_details, _build_details, "Error loading Oracle table details")

    def _load_sqlite_columns_virtual(self, index, model: SchemaTreeModel, item_data: dict) -> None:
        table_name = item_data.get("table_name")
        conn_data = item_data.get("conn_data")
        if not table_name or not conn_data:
            return

        def _fetch():
            conn = db.create_sqlite_connection(conn_data["db_path"])
            if not conn:
                raise ConnectionError("Failed to open SQLite database")
            cur = conn.cursor()
            try:
                cur.execute(sqlite_queries.pragma_table_info(table_name))
                return cur.fetchall()
            finally:
                cur.close()
                conn.close()

        def _build(columns):
            folder = _SchemaNode(text=f"Columns ({len(columns)})")
            for _cid, name, col_type, notnull, _dflt, pk in columns:
                desc = f"{name} ({col_type})"
                if pk:
                    desc += " [PK]"
                if notnull:
                    desc += " [NOT NULL]"
                folder.add_child(_SchemaNode(
                    text=desc,
                    icon_level="COLUMN",
                    user_data={**item_data, "type": "column", "column_name": name, "data_type": str(col_type or "")},
                    parent=folder,
                ))
            return [folder]

        self._run_virtual_task(index, model, _fetch, _build, "Error loading SQLite table details")

    def _load_csv_columns_virtual(self, index, model: SchemaTreeModel, item_data: dict) -> None:
        table_name = item_data.get("table_name")
        conn_data = item_data.get("conn_data")
        if not table_name or not conn_data:
            return

        def _fetch():
            schema = db.get_csv_schema(conn_data) or {}
            return schema.get(table_name, {}).get("columns", [])

        def _build(cols):
            if not cols:
                return [_SchemaNode(text="No columns", is_muted=True)]
            column_nodes = []
            for column in cols:
                col_type = str(column.get("type", ""))
                col_text = f"{column['name']} ({col_type})" if col_type else column["name"]
                column_nodes.append(_SchemaNode(
                    text=col_text,
                    icon_name="msc.symbol-field",
                    icon_color="#64748B",
                    user_data={**item_data, "type": "column", "column_name": column["name"]},
                ))
            return column_nodes

        self._run_virtual_task(index, model, _fetch, _build, "Error loading CSV columns")

    def _load_excel_columns_virtual(self, index, model: SchemaTreeModel, item_data: dict) -> None:
        table_name = item_data.get("table_name")
        conn_data = item_data.get("conn_data")
        if not table_name or not conn_data:
            return

        def _fetch():
            schema = db.get_excel_schema(conn_data) or {}
            return schema.get(table_name, {}).get("columns", [])

        def _build(columns):
            if not columns:
                return [_SchemaNode(text="No columns", is_muted=True)]
            column_nodes = []
            for column in columns:
                column_type = str(column.get("type", ""))
                column_text = f"{column['name']} ({column_type})" if column_type else column["name"]
                column_nodes.append(_SchemaNode(
                    text=column_text,
                    icon_name="msc.symbol-field",
                    icon_color="#64748B",
                    user_data={**item_data, "type": "column", "column_name": column["name"]},
                ))
            return column_nodes

        self._run_virtual_task(index, model, _fetch, _build, "Error loading Excel columns")

    def _expand_postgres_virtual(self, index, model: SchemaTreeModel, item_data: dict) -> None:
        """Dispatch PostgreSQL lazy-expand operations directly onto the virtual tree model."""
        node = model._node_for_index(index)
        if not node.is_awaiting_load():
            return
        conn_data = item_data.get("conn_data")
        schema_name = item_data.get("schema_name")
        table_name = item_data.get("table_name")
        node_type = item_data.get("type", "")

        if table_name and schema_name:
            def _fetch_cols():
                return self._with_pooled_pg(
                    conn_data,
                    "Table Details",
                    lambda cur: (
                        cur.execute(
                            pg_queries.GET_TABLE_COLUMN_TYPES_SIMPLE,
                            (f'"{schema_name}"."{table_name}"',),
                        ),
                        cur.fetchall(),
                    )[1],
                )

            def _build_cols(rows):
                folder = _SchemaNode(text=f"Columns ({len(rows)})")
                for col_name, col_type, not_null, is_pk in rows:
                    desc = f"{col_name} ({col_type})"
                    if is_pk:
                        desc += " [PK]"
                    if not_null:
                        desc += " [NOT NULL]"
                    folder.add_child(_SchemaNode(
                        text=desc,
                        icon_level="COLUMN",
                        user_data={**item_data, "type": "column", "column_name": col_name, "data_type": str(col_type or "")},
                        parent=folder,
                    ))
                return [folder]

            self._run_virtual_task(index, model, _fetch_cols, _build_cols, "Error loading table details")
            return

        if schema_name and node_type == "schema":
            groups = []
            for g_name in ("Tables", "Views", "Materialized Views", "Foreign Tables", "Functions", "Trigger Functions", "Sequences"):
                gdata = dict(item_data)
                gdata["type"] = "schema_group"
                gdata["group_name"] = g_name
                gnode = _SchemaNode(
                    text=g_name,
                    type_text="Group",
                    icon_level=f"GROUP_{g_name.replace(' ', '_').upper()}",
                    user_data=gdata,
                )
                gnode.add_child(_SchemaNode(text="Loading...", parent=gnode))
                groups.append(gnode)
            model.set_node_children(index, groups)
            return

        if node_type == "fdw_root":
            def _build_fdws(rows):
                if not rows:
                    return [_SchemaNode(text="No foreign data wrappers found", is_muted=True)]
                nodes = []
                for (n,) in rows:
                    fnode = _SchemaNode(
                        text=n,
                        type_text="Foreign Data Wrapper",
                        icon_level="FDW",
                        user_data={**item_data, "type": "fdw", "fdw_name": n},
                    )
                    fnode.add_child(_SchemaNode(text="Loading...", parent=fnode))
                    nodes.append(fnode)
                return nodes

            self._run_virtual_task(
                index,
                model,
                lambda: self._with_pooled_pg(conn_data, "FDW", lambda cur: (cur.execute(pg_queries.LIST_FDW_NAMES), cur.fetchall())[1]),
                _build_fdws,
                "Error loading FDWs",
            )
            return

        if node_type == "fdw":
            fdw_name = item_data.get("fdw_name")

            def _build_servers(rows):
                if not rows:
                    return [_SchemaNode(text="No foreign servers found", is_muted=True)]
                nodes = []
                for (srv_name,) in rows:
                    snode = _SchemaNode(
                        text=srv_name,
                        type_text="Foreign Server",
                        icon_level="SERVER",
                        user_data={**item_data, "type": "foreign_server", "server_name": srv_name},
                    )
                    snode.add_child(_SchemaNode(text="Loading...", parent=snode))
                    nodes.append(snode)
                return nodes

            self._run_virtual_task(
                index,
                model,
                lambda: self._with_pooled_pg(
                    conn_data,
                    "FDW",
                    lambda cur: (cur.execute(pg_queries.LIST_FOREIGN_SERVERS_FOR_FDW, (fdw_name,)), cur.fetchall())[1],
                ),
                _build_servers,
                "Error loading Foreign Servers",
            )
            return

        if node_type == "foreign_server":
            srv_name = item_data.get("server_name")
            self._run_virtual_task(
                index,
                model,
                lambda: self._with_pooled_pg(
                    conn_data,
                    "FDW",
                    lambda cur: (cur.execute(pg_queries.LIST_USER_MAPPINGS_FOR_SERVER, (srv_name,)), cur.fetchall())[1],
                ),
                lambda rows: [
                    _SchemaNode(
                        text=user_name,
                        type_text="User Mapping",
                        icon_level="USER",
                        user_data={**item_data, "type": "user_mapping", "user_name": user_name},
                    )
                    for (user_name,) in rows
                ] or [_SchemaNode(text="No user mappings found", is_muted=True)],
                "Error loading User Mappings",
            )
            return

        if node_type == "extension_root":
            self._run_virtual_task(
                index,
                model,
                lambda: self._with_pooled_pg(conn_data, "Extensions", lambda cur: (cur.execute(pg_queries.LIST_EXTENSION_NAMES), cur.fetchall())[1]),
                lambda rows: [
                    _SchemaNode(text=n, type_text="Extension", icon_level="EXTENSION", user_data={**item_data, "type": "extension", "table_type": "EXTENSION", "ext_name": n})
                    for (n,) in rows
                ] or [_SchemaNode(text="No extensions found", is_muted=True)],
                "Error loading Extensions",
            )
            return

        if node_type == "language_root":
            self._run_virtual_task(
                index,
                model,
                lambda: self._with_pooled_pg(conn_data, "Languages", lambda cur: (cur.execute(pg_queries.LIST_LANGUAGE_NAMES), cur.fetchall())[1]),
                lambda rows: [
                    _SchemaNode(text=n, type_text="Language", icon_level="LANGUAGE", user_data={**item_data, "type": "language", "table_type": "LANGUAGE", "lan_name": n})
                    for (n,) in rows
                ] or [_SchemaNode(text="No languages found", is_muted=True)],
                "Error loading Languages",
            )
            return

        if node_type == "schema_group":
            group_name = item_data.get("group_name")
            server_name = item_data.get("server_name")

            def _fetch_group():
                def _run(cur):
                    if group_name in ("Tables", "Views", "Materialized Views", "Foreign Tables"):
                        relkind = {"Tables": "r", "Views": "v", "Materialized Views": "m", "Foreign Tables": "f"}[group_name]
                        if group_name == "Foreign Tables" and server_name:
                            cur.execute(pg_queries.LIST_FOREIGN_TABLE_NAMES_FOR_SERVER, (server_name,))
                        else:
                            cur.execute(pg_queries.LIST_RELNAMES_BY_KIND, (schema_name, relkind))
                        return cur.fetchall()
                    if group_name == "Sequences":
                        cur.execute(pg_queries.LIST_SEQUENCE_NAMES, (schema_name,))
                        return cur.fetchall()
                    if group_name == "Functions":
                        cur.execute(pg_queries.LIST_FUNCTION_SIGNATURES, (schema_name,))
                        return cur.fetchall()
                    if group_name == "Trigger Functions":
                        cur.execute(pg_queries.LIST_TRIGGER_FUNCTION_SIGNATURES, (schema_name,))
                        return cur.fetchall()
                    return []
                return self._with_pooled_pg(conn_data, "Table Details", _run)

            def _build_group(rows):
                if not rows:
                    return [_SchemaNode(text=f"No {group_name.lower()} found", is_muted=True)]
                if group_name in ("Tables", "Views", "Materialized Views", "Foreign Tables"):
                    level_map = {
                        "Tables": ("TABLE", "Table"),
                        "Views": ("VIEW", "View"),
                        "Materialized Views": ("MATERIALIZED_VIEW", "Materialized View"),
                        "Foreign Tables": ("FOREIGN_TABLE", "Foreign Table"),
                    }
                    icon_lvl, type_lbl = level_map[group_name]
                    nodes = []
                    for (t_name,) in rows:
                        n = _SchemaNode(
                            text=t_name,
                            type_text=type_lbl,
                            icon_level=icon_lvl,
                            user_data={**item_data, "type": "table", "table_name": t_name, "table_type": group_name},
                        )
                        n.add_child(_SchemaNode(text="Loading...", parent=n))
                        nodes.append(n)
                    return nodes
                if group_name == "Sequences":
                    return [
                        _SchemaNode(text=s, type_text="Sequence", icon_level="SEQUENCE", user_data={**item_data, "table_name": s, "table_type": "SEQUENCE"})
                        for (s,) in rows
                    ]
                is_trig = group_name == "Trigger Functions"
                return [
                    _SchemaNode(
                        text=f,
                        type_text="Trigger Function" if is_trig else "Function",
                        icon_level="TRIGGER_FUNCTION" if is_trig else "FUNCTION",
                        user_data={**item_data, "table_name": f, "table_type": "TRIGGER FUNCTION" if is_trig else "FUNCTION"},
                    )
                    for (f,) in rows
                ]

            self._run_virtual_task(index, model, _fetch_group, _build_group, f"Error loading {group_name}")

    def load_tables_on_expand(self, index, force=False, sync=False):
        uds_model = getattr(self.manager, "_schema_tree_model", None)
        if uds_model is not None and self.manager.schema_tree.model() is uds_model:
            item_data = index.data(Qt.ItemDataRole.UserRole) or {}
            if force and isinstance(item_data, dict):
                item_data.pop("_tree_loading", None)
                item_data.pop("_sn_loading", None)
                item_data.pop("_uds_loading", None)
                uds_model.set_node_children(index, [_SchemaNode(text="Loading...")])
            db_t = item_data.get("db_type")
            if db_t == "servicenow":
                self._load_servicenow_columns_virtual(index, uds_model)
            elif db_t == "oracle":
                self._expand_oracle_virtual(index, uds_model, item_data)
            elif db_t == "postgres":
                self._expand_postgres_virtual(index, uds_model, item_data)
            elif db_t == "sqlite":
                self._load_sqlite_columns_virtual(index, uds_model, item_data)
            elif db_t == "csv":
                self._load_csv_columns_virtual(index, uds_model, item_data)
            elif db_t == "excel":
                self._load_excel_columns_virtual(index, uds_model, item_data)
            else:
                self._load_udp_columns_virtual(index, uds_model)
            return

        item = self.manager.schema_model.itemFromIndex(index)
        if not item:
            return

        item_data = item.data(Qt.ItemDataRole.UserRole)
        if not item_data:
            return

        if not force and item.rowCount() > 0 and item.child(0).text() != "Loading...":
            return

        self.manager._save_schema_tree_expansion_state()

        if force:
            if isinstance(item_data, dict):
                item_data.pop("_tree_loading", None)
            item.removeRows(0, item.rowCount())
            item.appendRow(_create_loading_item(self.manager))

        db_type = item_data.get('db_type')

        if db_type == 'postgres':
            schema_name = item_data.get('schema_name')
            table_name = item_data.get('table_name')
            conn_data = item_data.get('conn_data') or {}

            if table_name and schema_name:
                self.load_postgres_table_details(item, item_data, sync=sync)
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
                def _fetch_fdws():
                    return self._with_pooled_pg(
                        conn_data,
                        "FDW",
                        lambda cur: (cur.execute(pg_queries.LIST_FDW_NAMES), cur.fetchall())[1],
                    )

                def _apply_fdws(rows):
                    if not rows:
                        item.appendRow(_create_empty_item("No foreign data wrappers found"))
                        return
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

                self._run_tree_task(item, item_data, _fetch_fdws, _apply_fdws, sync=sync, status_prefix="Error loading FDWs")

            elif item_data.get('type') == 'fdw':
                fdw_name = item_data.get('fdw_name')

                def _fetch_servers():
                    return self._with_pooled_pg(
                        conn_data,
                        "FDW",
                        lambda cur: (
                            cur.execute(pg_queries.LIST_FOREIGN_SERVERS_FOR_FDW, (fdw_name,)),
                            cur.fetchall(),
                        )[1],
                    )

                def _apply_servers(rows):
                    if not rows:
                        item.appendRow(_create_empty_item("No foreign servers found"))
                        return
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

                self._run_tree_task(item, item_data, _fetch_servers, _apply_servers, sync=sync, status_prefix="Error loading Foreign Servers")

            elif item_data.get('type') == 'foreign_server':
                srv_name = item_data.get('server_name')

                def _fetch_mappings():
                    return self._with_pooled_pg(
                        conn_data,
                        "FDW",
                        lambda cur: (
                            cur.execute(pg_queries.LIST_USER_MAPPINGS_FOR_SERVER, (srv_name,)),
                            cur.fetchall(),
                        )[1],
                    )

                def _apply_mappings(rows):
                    if not rows:
                        item.appendRow(_create_empty_item("No user mappings found"))
                        return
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

                self._run_tree_task(item, item_data, _fetch_mappings, _apply_mappings, sync=sync, status_prefix="Error loading User Mappings")

            elif item_data.get('type') == 'extension_root':
                def _fetch_exts():
                    return self._with_pooled_pg(
                        conn_data,
                        "Extensions",
                        lambda cur: (cur.execute(pg_queries.LIST_EXTENSION_NAMES), cur.fetchall())[1],
                    )

                def _apply_exts(rows):
                    if not rows:
                        item.appendRow(_create_empty_item("No extensions found"))
                        return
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

                self._run_tree_task(item, item_data, _fetch_exts, _apply_exts, sync=sync, status_prefix="Error loading Extensions")

            elif item_data.get('type') == 'language_root':
                def _fetch_langs():
                    return self._with_pooled_pg(
                        conn_data,
                        "Languages",
                        lambda cur: (cur.execute(pg_queries.LIST_LANGUAGE_NAMES), cur.fetchall())[1],
                    )

                def _apply_langs(rows):
                    if not rows:
                        item.appendRow(_create_empty_item("No languages found"))
                        return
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

                self._run_tree_task(item, item_data, _fetch_langs, _apply_langs, sync=sync, status_prefix="Error loading Languages")

            elif item_data.get('type') == 'schema_group':
                group_name = item_data.get('group_name')
                server_name = item_data.get("server_name")

                def _fetch_group_items():
                    def _run(cursor):
                        if group_name in ["Tables", "Views", "Materialized Views", "Foreign Tables"]:
                            relkind = {
                                'Tables': 'r',
                                'Views': 'v',
                                'Materialized Views': 'm',
                                'Foreign Tables': 'f',
                            }.get(group_name)
                            if group_name == "Foreign Tables" and server_name:
                                cursor.execute(
                                    pg_queries.LIST_FOREIGN_TABLE_NAMES_FOR_SERVER,
                                    (server_name,),
                                )
                            else:
                                cursor.execute(
                                    pg_queries.LIST_RELNAMES_BY_KIND,
                                    (schema_name, relkind),
                                )
                            return cursor.fetchall()
                        if group_name == "Sequences":
                            cursor.execute(
                                pg_queries.LIST_SEQUENCE_NAMES,
                                (schema_name,),
                            )
                            return cursor.fetchall()
                        if group_name == "Functions":
                            cursor.execute(
                                pg_queries.LIST_FUNCTION_SIGNATURES,
                                (schema_name,),
                            )
                            return cursor.fetchall()
                        if group_name == "Trigger Functions":
                            cursor.execute(
                                pg_queries.LIST_TRIGGER_FUNCTION_SIGNATURES,
                                (schema_name,),
                            )
                            return cursor.fetchall()
                        return []

                    return self._with_pooled_pg(conn_data, "Table Details", _run)

                def _apply_group_items(rows):
                    if group_name in ["Tables", "Views", "Materialized Views", "Foreign Tables"]:
                        level_map = {
                            "Tables": ("TABLE", "Table"),
                            "Views": ("VIEW", "View"),
                            "Materialized Views": ("MATERIALIZED_VIEW", "Materialized View"),
                            "Foreign Tables": ("FOREIGN_TABLE", "Foreign Table"),
                        }
                        icon_lvl, type_text = level_map.get(group_name, ("TABLE", group_name.rstrip("s")))
                        for (t_name,) in rows:
                            table_item = QStandardItem(t_name)
                            table_item.setEditable(False)
                            table_data = item_data.copy()
                            table_data['type'] = 'table'
                            table_data['table_name'] = t_name
                            table_data['table_type'] = group_name
                            table_item.setData(table_data, Qt.ItemDataRole.UserRole)
                            table_item.appendRow(_create_loading_item(self.manager))
                            try:
                                self.manager._set_tree_item_icon(table_item, level=icon_lvl)
                            except Exception:
                                pass
                            type_item = QStandardItem(type_text)
                            type_item.setEditable(False)
                            item.appendRow([table_item, type_item])
                    elif group_name == "Sequences":
                        for (seq_name,) in rows:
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
                    elif group_name in ("Functions", "Trigger Functions"):
                        is_trig = group_name == "Trigger Functions"
                        icon_lvl = "TRIGGER_FUNCTION" if is_trig else "FUNCTION"
                        type_lbl = "Trigger Function" if is_trig else "Function"
                        for (func_name,) in rows:
                            func_item = QStandardItem(func_name)
                            func_item.setEditable(False)
                            self.manager._set_tree_item_icon(func_item, level=icon_lvl)
                            func_data = item_data.copy()
                            func_data['table_name'] = func_name
                            func_data['table_type'] = 'TRIGGER FUNCTION' if is_trig else 'FUNCTION'
                            func_item.setData(func_data, Qt.ItemDataRole.UserRole)
                            type_item = QStandardItem(type_lbl)
                            type_item.setEditable(False)
                            item.appendRow([func_item, type_item])

                    if item.rowCount() == 0:
                        item.appendRow(_create_empty_item(f"No {group_name.lower()} found"))

                self._run_tree_task(
                    item,
                    item_data,
                    _fetch_group_items,
                    _apply_group_items,
                    sync=sync,
                    status_prefix=f"Error loading {group_name}",
                )

        elif db_type == 'sqlite':
            self.load_sqlite_table_details(item, item_data, sync=sync)
        elif db_type == 'csv':
            self.load_csv_table_details(item, item_data)
        elif db_type == 'excel':
            # Columns are already populated eagerly by populate_excel_schema.
            return
        elif db_type == 'oracle':
            node_type = item_data.get('type', '')
            if node_type == 'oracle_schema':
                self._expand_oracle_schema(item, item_data)
            elif node_type == 'oracle_schema_group':
                self._expand_oracle_schema_group(item, item_data, sync=sync)
            elif node_type == 'oracle_public_dblinks_root':
                self._expand_oracle_public_dblinks(item, item_data, sync=sync)
            elif node_type == 'oracle_public_synonyms_root':
                self._expand_oracle_public_synonyms(item, item_data, sync=sync)
            else:
                self.load_oracle_table_details(item, item_data, sync=sync)

        self.manager._restore_schema_tree_expansion_state()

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

    def _expand_oracle_schema_group(self, item, item_data: dict, sync: bool = False) -> None:
        """Expand an oracle_schema_group node by querying ALL_OBJECTS."""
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
            item.removeRows(0, item.rowCount())
            item.appendRow(QStandardItem("No data"))
            return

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

        def _fetch():
            conn = None
            cursor = None
            try:
                conn = db.get_pooled_oracle_connection(conn_data=conn_data)
                if not conn:
                    raise ConnectionError("Could not connect to Oracle")
                cursor = conn.cursor()
                if oracle_type == "JAVA_GROUP":
                    cursor.execute(oracle_queries.LIST_JAVA_OBJECTS, {"owner": owner})
                else:
                    cursor.execute(
                        oracle_queries.LIST_OBJECTS_BY_TYPE,
                        {"owner": owner, "obj_type": oracle_type},
                    )
                return cursor.fetchall()
            finally:
                if cursor is not None:
                    try:
                        cursor.close()
                    except Exception:
                        pass
                if conn:
                    try:
                        conn.close()
                    except Exception:
                        pass

        def _apply(objects):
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
                obj_item.setData(obj_data, Qt.ItemDataRole.UserRole)

                if obj_actual_type in ('TABLE', 'VIEW', 'MATERIALIZED VIEW'):
                    obj_item.appendRow(_create_loading_item(self.manager))

                type_item = QStandardItem(type_label if oracle_type != "JAVA_GROUP" else obj_actual_type.title())
                type_item.setEditable(False)
                item.appendRow([obj_item, type_item])

        self._run_tree_task(
            item,
            item_data,
            _fetch,
            _apply,
            sync=sync,
            status_prefix=f"Error loading Oracle {group_name}",
        )

    def _expand_oracle_public_dblinks(self, item, item_data: dict, sync: bool = False) -> None:
        """Expand the Public Database Links root node by querying ALL_DB_LINKS."""
        conn_data = item_data.get('conn_data')

        def _fetch():
            conn = None
            cursor = None
            try:
                conn = db.get_pooled_oracle_connection(conn_data=conn_data)
                if not conn:
                    raise ConnectionError("Could not connect to Oracle")
                cursor = conn.cursor()
                cursor.execute(oracle_queries.LIST_PUBLIC_DB_LINKS)
                return cursor.fetchall()
            finally:
                if cursor is not None:
                    try:
                        cursor.close()
                    except Exception:
                        pass
                if conn:
                    try:
                        conn.close()
                    except Exception:
                        pass

        def _apply(links):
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

        self._run_tree_task(
            item,
            item_data,
            _fetch,
            _apply,
            sync=sync,
            status_prefix="Error loading Public DB Links",
        )

    def _expand_oracle_public_synonyms(self, item, item_data: dict, sync: bool = False) -> None:
        """Expand the Public Synonyms root node by querying ALL_SYNONYMS."""
        conn_data = item_data.get('conn_data')

        def _fetch():
            conn = None
            cursor = None
            try:
                conn = db.get_pooled_oracle_connection(conn_data=conn_data)
                if not conn:
                    raise ConnectionError("Could not connect to Oracle")
                cursor = conn.cursor()
                cursor.execute(oracle_queries.LIST_PUBLIC_SYNONYMS)
                return cursor.fetchall()
            finally:
                if cursor is not None:
                    try:
                        cursor.close()
                    except Exception:
                        pass
                if conn:
                    try:
                        conn.close()
                    except Exception:
                        pass

        def _apply(synonyms):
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

        self._run_tree_task(
            item,
            item_data,
            _fetch,
            _apply,
            sync=sync,
            status_prefix="Error loading Public Synonyms",
        )

    def load_oracle_table_details(self, table_item, item_data, sync: bool = False):
        """Fetch columns, constraints, and indexes for an Oracle table/view.

        Uses ``ALL_*`` data dictionary views so that tables from any accessible
        schema (owner) are handled correctly, not just the current user's own.
        """
        if not item_data or not _is_awaiting_load(table_item):
            return

        table_name = item_data.get("table_name")
        owner = item_data.get("schema_name", "").upper() or None
        conn_data = item_data.get("conn_data")
        if not table_name or not conn_data:
            return

        def _fetch():
            conn = None
            cursor = None
            try:
                conn = db.get_pooled_oracle_connection(conn_data=conn_data)
                if not conn:
                    raise ConnectionError("Could not connect to Oracle")
                cursor = conn.cursor()

                if owner:
                    cursor.execute(oracle_queries.GET_ALL_TAB_COLUMNS, {"owner": owner, "tname": table_name})
                else:
                    cursor.execute(oracle_queries.GET_USER_TAB_COLUMNS, {"tname": table_name})
                col_rows = cursor.fetchall()

                if owner:
                    cursor.execute(oracle_queries.GET_ALL_PK_COLUMNS, {"owner": owner, "tname": table_name})
                else:
                    cursor.execute(oracle_queries.GET_USER_PK_COLUMNS, {"tname": table_name})
                pk_set = {r[0] for r in cursor.fetchall()}

                if owner:
                    cursor.execute(oracle_queries.GET_ALL_CONSTRAINTS, {"owner": owner, "tname": table_name})
                else:
                    cursor.execute(oracle_queries.GET_USER_CONSTRAINTS, {"tname": table_name})
                con_rows = cursor.fetchall()

                if owner:
                    cursor.execute(oracle_queries.GET_ALL_INDEX_COLUMNS, {"owner": owner, "tname": table_name})
                else:
                    cursor.execute(oracle_queries.GET_USER_INDEX_COLUMNS, {"tname": table_name})
                idx_rows = cursor.fetchall()

                return {
                    "col_rows": col_rows,
                    "pk_set": pk_set,
                    "con_rows": con_rows,
                    "idx_rows": idx_rows,
                }
            finally:
                if cursor is not None:
                    try:
                        cursor.close()
                    except Exception:
                        pass
                if conn:
                    try:
                        conn.close()
                    except Exception:
                        pass

        def _apply(payload):
            col_rows = payload["col_rows"]
            pk_set = payload["pk_set"]
            con_rows = payload["con_rows"]
            idx_rows = payload["idx_rows"]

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

            con_map: dict = {}
            for con_name, con_type, col_name in con_rows:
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

            idx_map: dict = {}
            for idx_name, uniqueness, col_name in idx_rows:
                if idx_name not in idx_map:
                    idx_map[idx_name] = {"unique": uniqueness == "UNIQUE", "cols": []}
                idx_map[idx_name]["cols"].append(col_name)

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

        self._run_tree_task(
            table_item,
            item_data,
            _fetch,
            _apply,
            sync=sync,
            status_prefix="Error loading Oracle table details",
        )

    def _load_udp_columns_virtual(self, index, uds_model: SchemaTreeModel):
        """Lazy-load column metadata directly into SchemaTreeModel without QStandardItem."""
        if not index.isValid():
            return
        node = uds_model._node_for_index(index)
        item_data = node.user_data
        if not item_data or not node.is_awaiting_load():
            return
        qual = item_data.get("qualified_name") or item_data.get("table_name")
        conn_data = item_data.get("conn_data") or {}
        ds_data = item_data.get("ds_data")
        if not qual:
            uds_model.set_node_children(index, [_SchemaNode(text="No columns", is_muted=True)])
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
                stype = normalize_connector_code(ds_data.get("source_type") or ds_data.get("db_type") or "")
                sync_mode = (ds_data.get("sync_mode") or "live").lower()
                if is_postgres(stype) and sync_mode != "cached":
                    pg_conn = None
                    try:
                        pg_conn = db.get_pooled_postgres_connection(ds_data)
                        if pg_conn:
                            cur = pg_conn.cursor()
                            cur.execute(
                                pg_queries.GET_TABLE_COLUMN_TYPES_SIMPLE,
                                (f'"{schema_name or "public"}"."{table_name}"',),
                            )
                            pg_rows = cur.fetchall()
                            cur.close()
                            if pg_rows:
                                return [(r[0], r[1], bool(r[3]), bool(r[2])) for r in pg_rows]
                    except Exception:
                        pass
                    finally:
                        if pg_conn is not None:
                            try:
                                db.return_pooled_postgres_connection(ds_data, conn=pg_conn)
                            except Exception:
                                pass
                elif stype == "SERVICENOW":
                    try:
                        from db.engines.servicenow_metadata import fetch_servicenow_columns
                        sn_cols = fetch_servicenow_columns(ds_data, table_name)
                        if sn_cols:
                            return [(c["name"], c.get("type", ""), bool(c.get("pk", False)), False) for c in sn_cols]
                    except Exception:
                        pass
                elif stype == "SALESFORCE":
                    try:
                        from db.engines.salesforce_metadata import (
                            extract_salesforce_params,
                            fetch_salesforce_columns,
                        )
                        sf_cols = fetch_salesforce_columns(
                            table_name=table_name,
                            **extract_salesforce_params(ds_data),
                        )
                        if sf_cols:
                            return [
                                (c["name"], c.get("type", ""), str(c["name"]).lower() == "id", False)
                                for c in sf_cols
                            ]
                    except Exception:
                        pass
                elif is_oracle(stype) and sync_mode != "cached":
                    try:
                        ora_rows = DuckDBManager.describe_uds_oracle_table(ds_data, schema_name, table_name)
                        if ora_rows:
                            return ora_rows
                    except Exception:
                        pass

            uds_conn = None
            try:
                if ds_data:
                    sources = [ds_data]
                elif item_data.get("type") == "unified_view" and item_data.get("select_sql"):
                    conn_id = conn_data.get("id")
                    raw_sources = db.get_data_sources_by_connection(conn_id) if conn_id else []
                    sources = _filter_referenced_sources(raw_sources, item_data["select_sql"]) or None
                else:
                    sources = None
                view_query = (
                    f"SELECT * FROM {qual}"
                    if qual and item_data.get("type") == "unified_view"
                    else None
                )
                uds_conn = db.create_uds_connection(conn_data, data_sources=sources, query=view_query)
                if not uds_conn:
                    raise ConnectionError("Failed to open UDP workspace session")
                return DuckDBManager.describe_uds_table(uds_conn, ds_data, schema_name, table_name, qual)
            finally:
                if uds_conn is not None:
                    try:
                        uds_conn.close()
                    except Exception:
                        pass

        def _on_finished(rows, error):
            item_data.pop("_uds_loading", None)
            if self.manager.schema_tree.model() is not uds_model:
                return
            if not node.is_awaiting_load():
                return
            if error:
                uds_model.set_node_children(index, [_SchemaNode(text=f"Error: {error}", is_muted=True)])
                return
            if not rows:
                uds_model.set_node_children(index, [_SchemaNode(text="No columns", is_muted=True)])
                return
            folder = _SchemaNode(text=f"Columns ({len(rows)})")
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
                col_data = dict(item_data)
                col_data["type"] = "column"
                col_data["column_name"] = col_name
                col_data["data_type"] = col_type
                folder.add_child(_SchemaNode(text=desc, icon_level="COLUMN", user_data=col_data))
            uds_model.set_node_children(index, [folder])
            folder_idx = uds_model.index(0, 0, index)
            if folder_idx.isValid() and hasattr(self.manager, "schema_tree"):
                self.manager.schema_tree.expand(folder_idx)

        run_task(
            _fetch_cols,
            on_success=lambda rows: _on_finished(rows, None),
            on_error=lambda error: _on_finished(None, error),
            thread_pool=getattr(self.manager, "thread_pool", None),
            parent=self.manager,
        )

    def _load_servicenow_columns_virtual(self, index, model: SchemaTreeModel):
        """Lazy-load ServiceNow table columns directly into the virtual tree model."""
        if not index.isValid():
            return
        node = model._node_for_index(index)
        item_data = node.user_data
        if not item_data or not node.is_awaiting_load():
            return
        table_name = item_data.get("table_name")
        conn_data = item_data.get("conn_data")
        if not table_name or not conn_data:
            return

        def _fetch():
            from db.engines.servicenow_metadata import fetch_servicenow_columns

            cols = fetch_servicenow_columns(conn_data, table_name)
            if cols:
                return cols
            conn = db.create_servicenow_connection(conn_data)
            if conn:
                try:
                    cursor = conn.cursor()
                    cursor.execute(sqlite_queries.pragma_table_info(table_name))
                    rows = cursor.fetchall()
                    return [
                        {
                            "name": row[1],
                            "label": row[1],
                            "type": str(row[2] or "") if len(row) > 2 else "",
                            "pk": bool(row[5]) if len(row) > 5 else False,
                        }
                        for row in rows
                    ]
                finally:
                    conn.close()
            return []

        def _build(col_details):
            folder = _SchemaNode(text=f"Columns ({len(col_details)})")
            if not col_details:
                folder.add_child(_SchemaNode(text="No columns found", is_muted=True, parent=folder))
                return [folder]
            for col in col_details:
                col_name = col.get("name", "")
                col_label = col.get("label", col_name)
                col_type = col.get("type", "")
                is_pk = col.get("pk", False)
                ref = col.get("reference", "")
                type_suffix = f" ({col_type})" if col_type else ""
                if is_pk:
                    desc = f"{col_name} [PK]{type_suffix}"
                    icon_name, icon_color = "msc.key", "#FFC107"
                elif ref:
                    desc = f"{col_name}{type_suffix} -> {ref}"
                    icon_name, icon_color = "msc.link", "#2196F3"
                else:
                    desc = f"{col_name}{type_suffix}"
                    icon_name, icon_color = "msc.symbol-variable", "#78909C"
                tip_lines = [f"Column: {col_name}"]
                if col_type:
                    tip_lines.append(f"Type: {col_type}")
                if col_label and col_label.lower() != col_name.lower():
                    tip_lines.append(f"Label: {col_label}")
                if ref:
                    tip_lines.append(f"References: {ref}")
                folder.add_child(_SchemaNode(
                    text=desc,
                    type_text=f"FK -> {ref}" if ref else "",
                    tooltip="\n".join(tip_lines),
                    icon_name=icon_name,
                    icon_color=icon_color,
                    parent=folder,
                ))
            return [folder]

        self._run_virtual_task(index, model, _fetch, _build, "Error loading ServiceNow details")

    def load_sqlite_table_details(self, table_item, item_data, sync: bool = False):
        if not item_data or not _is_awaiting_load(table_item):
            return

        table_name = item_data.get('table_name')
        conn_data = item_data.get('conn_data')
        if not table_name or not conn_data:
            return

        def _fetch():
            conn = None
            cursor = None
            try:
                conn = db.create_sqlite_connection(conn_data["db_path"])
                if not conn:
                    raise ConnectionError("Failed to open SQLite database")
                cursor = conn.cursor()
                cursor.execute(sqlite_queries.pragma_table_info(table_name))
                columns = cursor.fetchall()
                cursor.execute(sqlite_queries.pragma_index_list(table_name))
                indexes = cursor.fetchall()
                idx_details = []
                for idx in indexes or []:
                    seq, idx_name, unique, origin, partial = idx
                    if idx_name.startswith("sqlite_autoindex_"):
                        continue
                    cursor.execute(sqlite_queries.pragma_index_info(idx_name))
                    idx_cols = cursor.fetchall()
                    idx_details.append((idx_name, unique, origin, [c[2] for c in idx_cols]))
                cursor.execute(sqlite_queries.pragma_foreign_key_list(table_name))
                fks = cursor.fetchall()
                return {
                    "columns": columns,
                    "idx_details": idx_details,
                    "fks": fks,
                }
            finally:
                if cursor is not None:
                    try:
                        cursor.close()
                    except Exception:
                        pass
                if conn:
                    try:
                        conn.close()
                    except Exception:
                        pass

        def _apply(payload):
            columns = payload["columns"]
            idx_details = payload["idx_details"]
            fks = payload["fks"]

            column_items = []
            constraint_items = []
            index_items = []
            pk_cols = []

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
                pk_item = QStandardItem(f"[PK] ({', '.join(pk_cols)})")
                pk_item.setEditable(False)
                constraint_items.append(pk_item)

            for name, unique, origin, col_names_list in idx_details:
                desc = f"{name} ({', '.join(col_names_list)})"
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

            if fks:
                fk_groups = {}
                for id, seq, table, from_col, to_col, on_update, on_delete, match in fks:
                    if id not in fk_groups:
                        fk_groups[id] = {
                            'from_cols': [],
                            'to_cols': [],
                            'table': table,
                            'rules': f"ON UPDATE {on_update} ON DELETE {on_delete}",
                        }
                    fk_groups[id]['from_cols'].append(from_col)
                    fk_groups[id]['to_cols'].append(to_col)

                for id, data in fk_groups.items():
                    from_str = ", ".join(data['from_cols'])
                    to_str = ", ".join(data['to_cols'])
                    desc = f"[FK] ({from_str}) -> {data['table']}({to_str}) [{data['rules']}]"
                    fk_item = QStandardItem(desc)
                    fk_item.setEditable(False)
                    constraint_items.append(fk_item)

            columns_folder = QStandardItem(f"Columns ({len(column_items)})")
            columns_folder.setEditable(False)
            if not column_items:
                columns_folder.appendRow(QStandardItem("No columns found"))
            else:
                for ci in column_items:
                    columns_folder.appendRow(ci)

            constraints_folder = QStandardItem(f"Constraints ({len(constraint_items)})")
            constraints_folder.setEditable(False)
            if not constraint_items:
                constraints_folder.appendRow(QStandardItem("No constraints found"))
            else:
                for ci in constraint_items:
                    constraints_folder.appendRow(ci)

            indexes_folder = QStandardItem(f"Indexes ({len(index_items)})")
            indexes_folder.setEditable(False)
            if not index_items:
                indexes_folder.appendRow(QStandardItem("No indexes"))
            else:
                for ii in index_items:
                    indexes_folder.appendRow(ii)

            table_item.appendRow(columns_folder)
            table_item.appendRow(constraints_folder)
            table_item.appendRow(indexes_folder)

        self._run_tree_task(
            table_item,
            item_data,
            _fetch,
            _apply,
            sync=sync,
            status_prefix="Error loading table details",
        )

    def load_postgres_table_details(self, table_item, item_data, sync: bool = False):
        if not item_data or not _is_awaiting_load(table_item):
            return

        schema_name = item_data.get('schema_name')
        table_name = item_data.get('table_name')
        conn_data = item_data.get('conn_data') or {}
        if not table_name or not schema_name:
            table_item.removeRows(0, table_item.rowCount())
            table_item.appendRow(QStandardItem("Error: Connection unavailable"))
            return

        def _fetch():
            def _run(cursor):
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

                cursor.execute(pg_queries.GET_TABLE_CONSTRAINTS_SIMPLE, (schema_name, table_name))
                constraints = cursor.fetchall()

                cursor.execute(pg_queries.GET_TABLE_INDEXES_SIMPLE, (schema_name, table_name))
                indexes = cursor.fetchall()

                cursor.execute(pg_queries.GET_TABLE_TRIGGERS_SIMPLE, (schema_name, table_name))
                triggers = cursor.fetchall()

                rls_enabled = False
                rls_forced = False
                policies = []
                policies_error = None
                try:
                    cursor.execute(
                        pg_queries.GET_TABLE_RLS_FLAGS,
                        (schema_name, table_name),
                    )
                    rls_info = cursor.fetchone()
                    if rls_info:
                        rls_enabled = rls_info[0]
                        rls_forced = rls_info[1]
                    cursor.execute(
                        pg_queries.GET_TABLE_POLICIES_SIMPLE,
                        (schema_name, table_name),
                    )
                    policies = cursor.fetchall()
                except Exception as pol_exc:
                    policies_error = str(pol_exc)

                return {
                    "columns": columns,
                    "constraints": constraints,
                    "indexes": indexes,
                    "triggers": triggers,
                    "rls_enabled": rls_enabled,
                    "rls_forced": rls_forced,
                    "policies": policies,
                    "policies_error": policies_error,
                }

            return self._with_pooled_pg(conn_data, "Table Details", _run)

        def _apply(payload):
            columns = payload["columns"]
            constraints = payload["constraints"]
            indexes = payload["indexes"]
            triggers = payload["triggers"]

            columns_folder = QStandardItem(f"Columns ({len(columns)})")
            columns_folder.setEditable(False)
            columns_group_data = item_data.copy()
            columns_group_data['type'] = 'columns_group'
            columns_group_data['group_name'] = 'Columns'
            columns_folder.setData(columns_group_data, Qt.ItemDataRole.UserRole)

            for col in columns:
                name, dtype, char_max, is_nullable, default, is_pk = col
                desc = f"{name} ({dtype})"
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
                    con_item = QStandardItem(f"{name} [{data['type']}] ({cols_str})")
                    con_item.setEditable(False)
                    con_data = item_data.copy()
                    con_data['type'] = 'constraint'
                    con_data['constraint_name'] = name
                    con_item.setData(con_data, Qt.ItemDataRole.UserRole)
                    constraints_folder.appendRow(con_item)
            table_item.appendRow(constraints_folder)

            user_indexes = [(name, definition) for name, definition in indexes if name not in con_map]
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
                    idx_item = QStandardItem(f"{name} ({cols_str})")
                    idx_item.setEditable(False)
                    idx_data = item_data.copy()
                    idx_data['type'] = 'index'
                    idx_data['index_name'] = name
                    idx_item.setData(idx_data, Qt.ItemDataRole.UserRole)
                    indexes_folder.appendRow(idx_item)
            table_item.appendRow(indexes_folder)

            triggers_folder = QStandardItem(f"Triggers ({len(triggers)})")
            triggers_folder.setEditable(False)
            triggers_group_data = item_data.copy()
            triggers_group_data['type'] = 'triggers_group'
            triggers_group_data['group_name'] = 'Triggers'
            triggers_folder.setData(triggers_group_data, Qt.ItemDataRole.UserRole)
            if not triggers:
                triggers_folder.appendRow(QStandardItem("No triggers"))
            else:
                for trig_name, trig_def, trig_enabled in triggers:
                    display_name = trig_name + (" (disabled)" if trig_enabled == 'D' else "")
                    trig_item = QStandardItem(display_name)
                    trig_item.setEditable(False)
                    self.manager._set_tree_item_icon(trig_item, level="TRIGGER", code=trig_enabled)
                    trig_data = item_data.copy()
                    trig_data['type'] = 'trigger'
                    trig_data['trigger_name'] = trig_name
                    trig_data['trigger_def'] = trig_def
                    trig_data['tgenabled'] = trig_enabled
                    trig_item.setData(trig_data, Qt.ItemDataRole.UserRole)
                    triggers_folder.appendRow(trig_item)
            table_item.appendRow(triggers_folder)

            if payload["policies_error"]:
                policies_folder = QStandardItem("Policies (Error)")
                policies_folder.appendRow(QStandardItem(f"Error: {payload['policies_error']}"))
                table_item.appendRow(policies_folder)
            else:
                rls_enabled = payload["rls_enabled"]
                rls_forced = payload["rls_forced"]
                policies = payload["policies"]
                status_text = "RLS Enabled" if rls_enabled else "RLS Disabled"
                policies_folder = QStandardItem(f"Policies ({len(policies)}) [{status_text}]")
                policies_folder.setEditable(False)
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
                        pol_item = QStandardItem(f"{pol_name} ({cmd_str}, {perm_str})")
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

        self._run_tree_task(
            table_item,
            item_data,
            _fetch,
            _apply,
            sync=sync,
            status_prefix="Error loading table details",
        )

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
            cursor.execute(pg_queries.GET_TABLE_RLS_FLAGS, (schema_name, table_name))
            rls_info = cursor.fetchone()
            
            rls_enabled = False
            rls_forced = False
            if rls_info:
                rls_enabled = rls_info[0]
                rls_forced = rls_info[1]

            # Next, fetch policies
            cursor.execute(pg_queries.GET_TABLE_POLICIES_SIMPLE, (schema_name, table_name))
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
