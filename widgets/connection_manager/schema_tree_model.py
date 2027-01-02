"""Lightweight virtualized QAbstractItemModel for Unified Data Plane (UDP) schema trees.

Stores plain ``__slots__`` tree nodes instead of eagerly allocating thousands of
``QStandardItem`` widgets, resolves icons lazily in ``data()`` only for visible
rows, supports in-place per-source streaming updates, and filters in pure Python.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QAbstractItemModel, QModelIndex, Qt
from PySide6.QtGui import QColor, QFont, QIcon

from db.connectors import get_connector, is_flat_file, is_oracle, is_postgres, normalize_connector_code
from db.engines.unified_view_builder import quote_ident
from ui.icons import get_icon


class _SchemaNode:
    """Compact tree node using __slots__ to minimize memory for large schemas."""

    __slots__ = (
        "text",
        "type_text",
        "tooltip",
        "icon_level",
        "icon_code",
        "icon_name",
        "icon_color",
        "user_data",
        "ds_id",
        "node_kind",
        "is_healthy",
        "is_muted",
        "parent",
        "children",
        "visible_children",
        "_signature",
    )

    def __init__(
        self,
        text: str = "",
        type_text: str = "",
        tooltip: str = "",
        *,
        icon_level: str | None = None,
        icon_code: str | None = None,
        icon_name: str | None = None,
        icon_color: str | None = None,
        user_data: dict[str, Any] | None = None,
        ds_id: Any = None,
        node_kind: str | None = None,
        is_healthy: bool | None = None,
        is_muted: bool = False,
        parent: _SchemaNode | None = None,
    ) -> None:
        self.text = text
        self.type_text = type_text
        self.tooltip = tooltip
        self.icon_level = icon_level
        self.icon_code = icon_code
        self.icon_name = icon_name
        self.icon_color = icon_color
        self.user_data = user_data
        self.ds_id = ds_id
        self.node_kind = node_kind
        self.is_healthy = is_healthy
        self.is_muted = is_muted
        self.parent = parent
        self.children: list[_SchemaNode] = []
        self.visible_children: list[_SchemaNode] | None = None
        self._signature: Any = None

    def active_children(self) -> list[_SchemaNode]:
        return self.visible_children if self.visible_children is not None else self.children

    def row_in_parent(self) -> int:
        if self.parent is None:
            return 0
        siblings = self.parent.active_children()
        try:
            return siblings.index(self)
        except ValueError:
            return -1

    def add_child(self, child: _SchemaNode) -> _SchemaNode:
        child.parent = self
        self.children.append(child)
        return child

    def is_awaiting_load(self) -> bool:
        return bool(self.children) and self.children[0].text == "Loading..."


def _make_loading_node(parent: _SchemaNode | None = None) -> _SchemaNode:
    return _SchemaNode(text="Loading...", parent=parent)


def _make_empty_node(text: str, parent: _SchemaNode | None = None) -> _SchemaNode:
    return _SchemaNode(text=text, is_muted=True, parent=parent)


def _entry_signature(entry: dict[str, Any]) -> tuple:
    """Compute a cheap structural signature to detect whether a data source changed."""
    ds_data = entry.get("ds_data") or {}
    schemas = entry.get("schemas") or {}
    schema_sig = tuple(
        (sch, tuple((t.get("name"), (t.get("type") or "TABLE").upper()) for t in tbls))
        for sch, tbls in schemas.items()
    )
    ft_sig = tuple(
        (ft.get("schema_name", "main"), ft.get("table_name"), (ft.get("table_type") or "TABLE").upper())
        for ft in (entry.get("foreign_tables") or [])
    )
    return (
        ds_data.get("is_healthy", True),
        ds_data.get("health_error"),
        ds_data.get("mode_label"),
        ds_data.get("display_name") or ds_data.get("name"),
        ds_data.get("alias") or ds_data.get("short_name") or ds_data.get("source_name"),
        schema_sig,
        ft_sig,
    )


def _build_object_node(
    t_name: str,
    t_type: str,
    sch_name: str,
    alias: str,
    qual: str,
    conn_data: dict[str, Any],
    ds_data: dict[str, Any],
    is_csv_src: bool = False,
    is_flat_file_src: bool = False,
) -> _SchemaNode:
    node = _SchemaNode(
        text=t_name,
        type_text="Table" if is_csv_src else t_type.capitalize(),
        icon_level="TABLE" if is_flat_file_src else ("VIEW" if t_type == "VIEW" else "TABLE"),
        user_data={
            "db_type": "udp",
            "type": "table",
            "table_name": t_name,
            "schema_name": sch_name,
            "alias": alias,
            "qualified_name": qual,
            "table_type": t_type,
            "conn_data": conn_data,
            "ds_data": ds_data,
        },
    )
    node.add_child(_make_loading_node(node))
    return node


def _append_grouped_objects(
    parent_node: _SchemaNode,
    rows_spec: list[tuple[str, str, str, str]],
    sch_name: str,
    alias: str,
    conn_data: dict[str, Any],
    ds_data: dict[str, Any],
) -> None:
    tables_rows = [spec for spec in rows_spec if spec[1] != "VIEW"]
    views_rows = [spec for spec in rows_spec if spec[1] == "VIEW"]
    for group_name, icon_level, empty_label, items in (
        ("Tables", "GROUP_TABLES", "No tables", tables_rows),
        ("Views", "GROUP_VIEWS", "No views", views_rows),
    ):
        group_node = _SchemaNode(
            text=group_name,
            type_text="Group",
            icon_level=icon_level,
            user_data={
                "db_type": "udp",
                "type": "uds_group",
                "group_name": group_name,
                "schema_name": sch_name,
                "alias": alias,
                "conn_data": conn_data,
                "ds_data": ds_data,
            },
        )
        if items:
            for obj_name, obj_type, obj_sch, qual in items:
                group_node.add_child(
                    _build_object_node(obj_name, obj_type, obj_sch, alias, qual, conn_data, ds_data)
                )
        else:
            group_node.add_child(_make_empty_node(empty_label, group_node))
        parent_node.add_child(group_node)


def _build_ds_node(conn_data: dict[str, Any], entry: dict[str, Any], collapse_main: bool) -> _SchemaNode:
    ds_data = entry.get("ds_data") or {}
    schemas_map = entry.get("schemas") or {}
    foreign_tables = entry.get("foreign_tables") or []

    is_healthy = bool(ds_data.get("is_healthy", True))
    alias = ds_data.get("alias") or ds_data.get("short_name") or ds_data.get("source_name") or "source"
    ds_name = ds_data.get("display_name") or ds_data.get("name") or alias
    source_type = normalize_connector_code(ds_data.get("source_type") or "POSTGRES")
    spec = get_connector(source_type)
    is_pg_or_oracle = is_postgres(source_type) or is_oracle(source_type)
    mode_label = ds_data.get("mode_label") or (
        "Cached" if (ds_data.get("sync_mode") or "live") == "cached" else "Live"
    )

    if ds_data.get("health_error"):
        tooltip = f"Connection error: {ds_data['health_error']}"
    elif spec and spec.is_file_based:
        fpath = ds_data.get("db_path") or ds_data.get("file_path") or ""
        tooltip = f"{ds_name} ({alias}) • Local File" + (f"\n{fpath}" if fpath else "")
    elif source_type in ("SERVICENOW", "SALESFORCE"):
        inst = ds_data.get("instance_url") or ds_data.get("host") or ""
        tooltip = f"{ds_name} ({alias}) • Cached locally" + (f"\n{inst}" if inst else "")
    elif mode_label == "Cached":
        tooltip = f"{ds_name} ({alias}) • Cached local copy"
    else:
        host = ds_data.get("host") or ds_data.get("dsn") or ""
        tooltip = f"{ds_name} ({alias}) • Live (no local cache)" + (f"\nHost: {host}" if host else "")

    ds_item_data = dict(ds_data)
    ds_item_data["type"] = "data_source"
    ds_item_data["conn_data"] = conn_data
    ds_item_data["is_healthy"] = is_healthy
    ds_item_data["alias"] = alias

    ds_node = _SchemaNode(
        text=f"{ds_name}  ({alias})",
        type_text=mode_label,
        tooltip=tooltip,
        icon_level="DATA_SOURCE",
        icon_code=source_type,
        user_data=ds_item_data,
        ds_id=ds_data.get("id"),
        node_kind="DATA_SOURCE",
        is_healthy=is_healthy,
    )
    ds_node._signature = _entry_signature(entry)

    is_single_schema = (
        collapse_main
        and len(schemas_map) == 1
        and "main" in schemas_map
        and ((spec and spec.is_file_based) or is_oracle(source_type) or source_type in ("SERVICENOW", "SALESFORCE"))
    )

    if schemas_map and not is_single_schema:
        for sch_name, tbls in schemas_map.items():
            sch_node = _SchemaNode(
                text=sch_name,
                type_text="Schema",
                icon_level="SCHEMA",
                user_data={
                    "db_type": "udp",
                    "type": "schema",
                    "schema_name": sch_name,
                    "alias": alias,
                    "conn_data": conn_data,
                    "ds_data": ds_data,
                },
            )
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
                _append_grouped_objects(sch_node, rows_spec, sch_name, alias, conn_data, ds_data)
            else:
                for t in tbls:
                    t_name = t.get("name")
                    t_type = (t.get("type") or "TABLE").upper()
                    sch_node.add_child(
                        _build_object_node(
                            t_name, t_type, sch_name, alias, f"{alias}.{sch_name}.{t_name}", conn_data, ds_data
                        )
                    )
            ds_node.add_child(sch_node)
    elif is_pg_or_oracle and (schemas_map or foreign_tables):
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
        _append_grouped_objects(ds_node, rows_spec, "main", alias, conn_data, ds_data)
    elif foreign_tables:
        is_csv_src = source_type == "CSV"
        is_flat_file_src = is_flat_file(source_type)
        for ft in foreign_tables:
            ft_name = ft.get("table_name")
            ft_schema = ft.get("schema_name", "main")
            t_type = (ft.get("table_type") or "TABLE").upper()
            qual = (
                f"{alias}.{ft_name}"
                if is_flat_file_src
                or (ft_schema == "main" and (source_type in ("SQLITE", "SERVICENOW", "SALESFORCE") or is_oracle(source_type)))
                else f"{alias}.{ft_schema}.{ft_name}"
            )
            ds_node.add_child(
                _build_object_node(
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
    elif mode_label == "Loading...":
        ds_node.add_child(_make_loading_node(ds_node))

    if (
        is_oracle(source_type)
        and (ds_data.get("sync_mode") or "live").lower() != "cached"
        and mode_label != "Loading..."
    ):
        pub_synonyms_root = _SchemaNode(
            text="Public Synonyms",
            type_text="Group",
            icon_level="EXTENSION_ROOT",
            user_data={
                "db_type": "oracle",
                "type": "oracle_public_synonyms_root",
                "alias": alias,
                "conn_data": ds_data,
                "ds_data": ds_data,
            },
        )
        pub_synonyms_root.add_child(_make_loading_node(pub_synonyms_root))
        ds_node.add_child(pub_synonyms_root)

    return ds_node


def _build_unified_views_node(conn_data: dict[str, Any], unified_views: list[dict[str, Any]]) -> _SchemaNode:
    uv_label = f"Unified Views ({len(unified_views)})" if unified_views else "Unified Views"
    uv_root = _SchemaNode(
        text=uv_label,
        type_text="Group",
        icon_level="GROUP_VIEWS",
        user_data={
            "db_type": "udp",
            "type": "unified_views_root",
            "group_name": "Unified Views",
            "conn_data": conn_data,
        },
    )
    if not unified_views:
        uv_root.add_child(_make_empty_node("No unified views", uv_root))
        return uv_root

    for uv in unified_views:
        v_name = uv.get("view_name")
        v_schema = uv.get("schema_name") or "main"
        obj_type = (uv.get("object_type") or "VIEW").upper()
        is_virtual = bool(uv.get("is_virtual", False))
        type_label = "View" if (is_virtual or obj_type == "VIEW") else "View (Cached)"
        qualified_name = f"{quote_ident(v_schema)}.{quote_ident(v_name)}"
        view_node = _SchemaNode(
            text=v_name,
            type_text=type_label,
            icon_level="VIEW" if obj_type == "VIEW" else "TABLE",
            user_data={
                "db_type": "udp",
                "type": "unified_view",
                "table_name": v_name,
                "schema_name": v_schema,
                "qualified_name": qualified_name,
                "table_type": obj_type,
                "object_type": obj_type,
                "is_virtual": is_virtual,
                "select_sql": uv.get("select_sql", ""),
                "conn_data": conn_data,
            },
        )
        view_node.add_child(_make_loading_node(view_node))
        uv_root.add_child(view_node)
    return uv_root


class SchemaTreeModel(QAbstractItemModel):
    """Virtualized tree model for UDP workspaces backed by plain Python nodes."""

    def __init__(self, manager, parent=None) -> None:
        super().__init__(parent)
        self.manager = manager
        self._root = _SchemaNode(text="__root__")
        self._filter_text = ""
        self._icon_cache: dict[tuple[str | None, str | None, str | None, str | None], QIcon] = {}
        self._headers = ("Name", "Type")

    def _node_for_index(self, index: QModelIndex) -> _SchemaNode:
        if not index.isValid():
            return self._root
        node = index.internalPointer()
        return node if isinstance(node, _SchemaNode) else self._root

    def _resolve_icon(self, node: _SchemaNode) -> QIcon | None:
        if not node.icon_level and not node.icon_name:
            return None
        key = (node.icon_level, node.icon_code, node.icon_name, node.icon_color)
        cached = self._icon_cache.get(key)
        if cached is not None:
            return cached
        icon: QIcon | None = None
        if node.icon_name:
            icon = get_icon(node.icon_name, color=node.icon_color) if node.icon_color else get_icon(node.icon_name)
        elif node.icon_level:
            icon = self.manager.tree_helpers.get_tree_item_icon(node.icon_level, node.icon_code or "")
        if icon is not None:
            self._icon_cache[key] = icon
        return icon

    # ── QAbstractItemModel interface ──────────────────────────────────────

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 2

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        if parent.isValid() and parent.column() != 0:
            return 0
        return len(self._node_for_index(parent).active_children())

    def index(self, row: int, column: int, parent: QModelIndex = QModelIndex()) -> QModelIndex:
        if not self.hasIndex(row, column, parent):
            return QModelIndex()
        children = self._node_for_index(parent).active_children()
        if 0 <= row < len(children):
            return self.createIndex(row, column, children[row])
        return QModelIndex()

    def parent(self, index: QModelIndex) -> QModelIndex:
        if not index.isValid():
            return QModelIndex()
        node = index.internalPointer()
        if not isinstance(node, _SchemaNode) or node.parent is None or node.parent is self._root:
            return QModelIndex()
        row = node.parent.row_in_parent()
        if row < 0:
            return QModelIndex()
        return self.createIndex(row, 0, node.parent)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            if 0 <= section < len(self._headers):
                return self._headers[section]
        return None

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        node = self._node_for_index(index)
        if node.is_muted:
            return Qt.ItemFlag.ItemIsSelectable
        return Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        node = self._node_for_index(index)
        col = index.column()

        if role == Qt.ItemDataRole.DisplayRole:
            return node.text if col == 0 else node.type_text
        if role == Qt.ItemDataRole.DecorationRole and col == 0:
            return self._resolve_icon(node)
        if role == Qt.ItemDataRole.ToolTipRole and col == 0 and node.tooltip:
            return node.tooltip
        if role == Qt.ItemDataRole.UserRole:
            return node.user_data
        if role == Qt.ItemDataRole.UserRole + 1 and col == 0:
            return node.ds_id
        if role == Qt.ItemDataRole.UserRole + 2 and col == 0:
            return node.node_kind
        if role == Qt.ItemDataRole.UserRole + 3 and col == 1:
            return node.is_healthy
        if role == Qt.ItemDataRole.ForegroundRole and node.is_muted:
            return QColor("#888888")
        if role == Qt.ItemDataRole.FontRole and node.is_muted:
            font = QFont()
            font.setItalic(True)
            return font
        return None

    def setData(self, index: QModelIndex, value: Any, role: int = Qt.ItemDataRole.EditRole) -> bool:
        if not index.isValid():
            return False
        node = self._node_for_index(index)
        col = index.column()
        if role == Qt.ItemDataRole.UserRole:
            node.user_data = value
        elif role == Qt.ItemDataRole.DisplayRole or role == Qt.ItemDataRole.EditRole:
            if col == 0:
                node.text = str(value)
            else:
                node.type_text = str(value)
        elif role == Qt.ItemDataRole.ToolTipRole and col == 0:
            node.tooltip = str(value)
        elif role == Qt.ItemDataRole.UserRole + 1 and col == 0:
            node.ds_id = value
        elif role == Qt.ItemDataRole.UserRole + 2 and col == 0:
            node.node_kind = value
        elif role == Qt.ItemDataRole.UserRole + 3 and col == 1:
            node.is_healthy = value
        else:
            return False
        self.dataChanged.emit(index, index, [role])
        return True

    # ── Population & streaming updates ────────────────────────────────────

    def set_root_nodes(self, nodes: list[_SchemaNode]) -> None:
        """Replace the tree root children with pre-built lightweight nodes."""
        self.beginResetModel()
        new_root = _SchemaNode(text="__root__")
        for node in nodes:
            node.parent = new_root
            new_root.children.append(node)
        self._root = new_root
        if self._filter_text:
            self._apply_filter_recursive(self._root, self._filter_text)
        self.endResetModel()

    def set_schema_data(self, data: dict[str, Any]) -> None:
        """Replace or diff-update the tree with a complete UDP schema payload."""
        conn_data = data.get("conn_data") or {}
        data_sources = data.get("data_sources") or []
        unified_views = data.get("unified_views") or []
        collapse_main = bool(conn_data.get("collapse_main_schema", True))

        # Check if we can diff in-place against existing data sources (no flicker on revalidate).
        existing_ds_nodes: dict[Any, _SchemaNode] = {
            n.ds_id: n for n in self._root.children if n.node_kind == "DATA_SOURCE" and n.ds_id is not None
        }
        new_ds_ids = [
            (entry.get("ds_data") or {}).get("id")
            for entry in data_sources
        ]
        can_diff = (
            bool(existing_ds_nodes)
            and all(ds_id is not None and ds_id in existing_ds_nodes for ds_id in new_ds_ids)
            and len(new_ds_ids) == len(existing_ds_nodes)
        )

        if can_diff and not self._filter_text:
            for entry in data_sources:
                self.upsert_source_entry(conn_data, entry)
            self._update_unified_views_in_place(conn_data, unified_views)
            return

        self.beginResetModel()
        new_root = _SchemaNode(text="__root__")
        for entry in data_sources:
            new_root.add_child(_build_ds_node(conn_data, entry, collapse_main))
        new_root.add_child(_build_unified_views_node(conn_data, unified_views))
        self._root = new_root
        if self._filter_text:
            self._apply_filter_recursive(self._root, self._filter_text)
        self.endResetModel()

    def upsert_source_entry(self, conn_data: dict[str, Any], entry: dict[str, Any]) -> bool:
        """Update a single data source node in-place when it streams in or changes."""
        ds_data = entry.get("ds_data") or {}
        target_ds_id = ds_data.get("id")
        if target_ds_id is None:
            return False
        collapse_main = bool(conn_data.get("collapse_main_schema", True))
        new_sig = _entry_signature(entry)

        for idx, existing in enumerate(self._root.children):
            if existing.node_kind == "DATA_SOURCE" and existing.ds_id == target_ds_id:
                if existing._signature == new_sig:
                    return False  # Unchanged — avoid resetting expanded children
                replacement = _build_ds_node(conn_data, entry, collapse_main)
                replacement.parent = self._root
                if self._filter_text:
                    self._apply_filter_recursive(replacement, self._filter_text)
                    self.beginResetModel()
                    self._root.children[idx] = replacement
                    self._apply_filter_recursive(self._root, self._filter_text)
                    self.endResetModel()
                    return True
                parent_index = QModelIndex()
                old_count = len(existing.children)
                if old_count:
                    self.beginRemoveRows(self.createIndex(idx, 0, existing), 0, old_count - 1)
                    existing.children.clear()
                    existing.visible_children = None
                    self.endRemoveRows()
                existing.text = replacement.text
                existing.type_text = replacement.type_text
                existing.tooltip = replacement.tooltip
                existing.icon_level = replacement.icon_level
                existing.icon_code = replacement.icon_code
                existing.user_data = replacement.user_data
                existing.is_healthy = replacement.is_healthy
                existing._signature = replacement._signature
                new_count = len(replacement.children)
                if new_count:
                    self.beginInsertRows(self.createIndex(idx, 0, existing), 0, new_count - 1)
                    for child in replacement.children:
                        child.parent = existing
                    existing.children = replacement.children
                    self.endInsertRows()
                top_left = self.index(idx, 0, parent_index)
                bottom_right = self.index(idx, 1, parent_index)
                self.dataChanged.emit(top_left, bottom_right)
                return True
        return False

    def _update_unified_views_in_place(self, conn_data: dict[str, Any], unified_views: list[dict[str, Any]]) -> None:
        uv_node = _build_unified_views_node(conn_data, unified_views)
        for idx, existing in enumerate(self._root.children):
            if (existing.user_data or {}).get("type") == "unified_views_root":
                old_names = [(c.text, c.type_text) for c in existing.children]
                new_names = [(c.text, c.type_text) for c in uv_node.children]
                if old_names == new_names:
                    return
                parent_idx = self.createIndex(idx, 0, existing)
                old_count = len(existing.active_children())
                if old_count:
                    self.beginRemoveRows(parent_idx, 0, old_count - 1)
                    existing.children.clear()
                    existing.visible_children = None
                    self.endRemoveRows()
                else:
                    existing.children.clear()
                    existing.visible_children = None
                existing.text = uv_node.text
                if uv_node.children:
                    self.beginInsertRows(parent_idx, 0, len(uv_node.children) - 1)
                    for child in uv_node.children:
                        child.parent = existing
                    existing.children = uv_node.children
                    self.endInsertRows()
                self.dataChanged.emit(self.index(idx, 0), self.index(idx, 1))
                return

    def remove_unified_view(self, view_name: str, schema_name: str = "main") -> bool:
        """Optimistically remove a deleted unified view node from the tree."""
        target_name = str(view_name or "").strip().lower()
        target_schema = str(schema_name or "main").strip().lower()
        if not target_name:
            return False

        for root_row, existing in enumerate(self._root.children):
            if (existing.user_data or {}).get("type") != "unified_views_root":
                continue

            remove_row: int | None = None
            for child_row, child in enumerate(existing.children):
                child_data = child.user_data or {}
                if child_data.get("type") != "unified_view":
                    continue
                child_name = str(child_data.get("table_name") or child.text or "").strip().lower()
                child_schema = str(child_data.get("schema_name") or "main").strip().lower()
                if child_name == target_name and child_schema == target_schema:
                    remove_row = child_row
                    break

            if remove_row is None:
                return False

            if existing.visible_children is not None:
                del existing.children[remove_row]
                remaining_views = [
                    child for child in existing.children
                    if (child.user_data or {}).get("type") == "unified_view"
                ]
                existing.text = (
                    f"Unified Views ({len(remaining_views)})" if remaining_views else "Unified Views"
                )
                if not existing.children:
                    existing.children.append(_make_empty_node("No unified views", existing))
                self.set_filter(self._filter_text)
                return True

            parent_idx = self.createIndex(root_row, 0, existing)
            self.beginRemoveRows(parent_idx, remove_row, remove_row)
            del existing.children[remove_row]
            self.endRemoveRows()

            remaining_views = [
                child for child in existing.children
                if (child.user_data or {}).get("type") == "unified_view"
            ]
            existing.text = (
                f"Unified Views ({len(remaining_views)})" if remaining_views else "Unified Views"
            )
            if not existing.children:
                self.beginInsertRows(parent_idx, 0, 0)
                existing.children.append(_make_empty_node("No unified views", existing))
                self.endInsertRows()
            self.dataChanged.emit(self.index(root_row, 0), self.index(root_row, 1))
            return True

        return False

    def set_node_children(self, index: QModelIndex, children: list[_SchemaNode]) -> None:
        """Replace children of *index* (e.g. after lazy-loading table columns)."""
        if not index.isValid():
            return
        node = self._node_for_index(index)
        parent_idx = self.index(index.row(), 0, index.parent())
        if node.children:
            self.beginRemoveRows(parent_idx, 0, len(node.children) - 1)
            node.children.clear()
            node.visible_children = None
            self.endRemoveRows()
        if children:
            self.beginInsertRows(parent_idx, 0, len(children) - 1)
            for child in children:
                child.parent = node
            node.children = children
            self.endInsertRows()

    def clear_filter(self) -> None:
        self.set_filter("")

    def set_filter(self, text: str) -> int:
        """Filter the tree in pure Python and return the number of matching nodes."""
        text_lower = text.strip().lower()
        self._filter_text = text_lower
        self.beginResetModel()
        if not text_lower:
            self._clear_filter_recursive(self._root)
            self.endResetModel()
            return 0
        _, matches = self._apply_filter_recursive(self._root, text_lower)
        self.endResetModel()
        return matches

    def _clear_filter_recursive(self, node: _SchemaNode) -> None:
        node.visible_children = None
        for child in node.children:
            self._clear_filter_recursive(child)

    def _apply_filter_recursive(self, node: _SchemaNode, text_lower: str) -> tuple[bool, int]:
        if not node.children:
            node.visible_children = None
            matched = text_lower in node.text.lower()
            if not matched and isinstance(node.user_data, dict):
                tbl = str(node.user_data.get("table_name") or "").lower()
                lbl = str(node.user_data.get("label") or "").lower()
                matched = (text_lower in tbl) or (text_lower in lbl)
            return matched, 1 if matched else 0

        visible: list[_SchemaNode] = []
        total_matches = 0
        for child in node.children:
            if child.text == "Loading...":
                continue
            child_matched, child_count = self._apply_filter_recursive(child, text_lower)
            if child_matched:
                visible.append(child)
                total_matches += child_count

        node_self_match = node is not self._root and text_lower in node.text.lower()
        if node_self_match and not visible:
            node.visible_children = None
            return True, total_matches + 1
        node.visible_children = visible
        return bool(visible or node_self_match), total_matches + (1 if node_self_match else 0)
