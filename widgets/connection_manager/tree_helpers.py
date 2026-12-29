import db
from PySide6.QtCore import Qt, QEvent, QModelIndex, QItemSelectionModel
from PySide6.QtGui import QIcon
from db.connectors import get_connector_icon_path
from ui.icons import (
    COLOR_PRIMARY_BLUE, COLOR_AMBER, COLOR_EMERALD_GREEN,
    COLOR_TEAL, COLOR_SLATE, COLOR_PURPLE, COLOR_CRIMSON, get_icon
)


class TreeHelpers:
    # Class-level icon cache — shared across all instances so qta.icon() is
    # called once per unique key for the lifetime of the process.
    _icon_cache: dict = {}

    def __init__(self, manager):
        self.manager = manager

    def handle_event_filter(self, obj, event):
        tree = getattr(self.manager, "schema_tree", None)
        header = tree.header() if tree else None
        if header and obj == header and event.type() in (QEvent.Type.Resize, QEvent.Type.Show):
            self.update_schema_column_widths()
            btn = getattr(self.manager, "schema_search_btn", None)
            if btn:
                x = max(4, header.width() - btn.width() - 10)
                y = max(0, (header.height() - btn.height()) // 2)
                btn.move(x, y)
                btn.raise_()
            return False
        if obj == self.manager.explorer_search_box:
            if event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
                self.hide_explorer_search()
                return True
            if event.type() == QEvent.Type.FocusOut and not self.manager.explorer_search_box.text().strip():
                self.hide_explorer_search()
                return True
        if obj == getattr(self.manager, "schema_search_box", None) and event.type() == QEvent.Type.KeyPress:
            if event.key() == Qt.Key.Key_Escape:
                self.hide_schema_search()
                return True
            if event.key() in (Qt.Key.Key_Down, Qt.Key.Key_Return, Qt.Key.Key_Enter):
                tree = getattr(self.manager, "schema_tree", None)
                if tree:
                    tree.setFocus()
                return True
        return False

    def update_schema_column_widths(self):
        """Size Name to fit visible content (capped) so Type gets remaining space."""
        tree = getattr(self.manager, "schema_tree", None)
        model = tree.model() if tree else getattr(self.manager, "schema_model", None)
        if not tree or not model or model.columnCount() < 2:
            return
        header = tree.header()
        avail = header.width()
        if avail <= 0:
            return
        min_name_width = 100
        min_type_width = 85
        content_name = tree.sizeHintForColumn(0)
        content_type = tree.sizeHintForColumn(1)
        needed_name = (content_name + 12) if content_name > 0 else int(avail * 0.65)
        needed_type = (content_type + 16) if content_type > 0 else 110
        max_name = max(min_name_width, avail - min_type_width)
        if avail >= needed_name + needed_type:
            extra = avail - (needed_name + needed_type)
            target_name = min(max_name, needed_name + int(extra * 0.6))
        elif avail >= needed_name + min_type_width:
            target_name = max(min_name_width, min(needed_name, max_name))
        else:
            target_name = max(min_name_width, min(needed_name, int(avail * 0.65), max_name))
        if header.sectionSize(0) != target_name:
            header.resizeSection(0, target_name)

    def toggle_schema_search(self):
        container = getattr(self.manager, "schema_search_container", None)
        if not container:
            return
        if container.isVisible():
            self.hide_schema_search()
        else:
            self.show_schema_search()

    def show_schema_search(self):
        tree = getattr(self.manager, "schema_tree", None)
        corner = getattr(self.manager, "schema_header_corner", None)
        container = getattr(self.manager, "schema_search_container", None)
        box = getattr(self.manager, "schema_search_box", None)
        bar = getattr(self.manager, "schema_bottom_bar", None)
        if tree:
            tree.setHeaderHidden(True)
        if corner:
            corner.hide()
        if bar:
            bar.hide()
        if container:
            container.show()
        if box:
            box.setFocus()
            box.selectAll()
            if box.text():
                self.filter_schema_tree(box.text())

    def hide_schema_search(self):
        tree = getattr(self.manager, "schema_tree", None)
        corner = getattr(self.manager, "schema_header_corner", None)
        container = getattr(self.manager, "schema_search_container", None)
        box = getattr(self.manager, "schema_search_box", None)
        bar = getattr(self.manager, "schema_bottom_bar", None)
        if box:
            box.clear()
        if container:
            container.hide()
        if bar:
            bar.show()
        if tree:
            tree.setHeaderHidden(False)
        if corner:
            corner.show()
        if tree:
            tree.setFocus()

    def toggle_explorer_search(self):
        if self.manager.explorer_search_box.isVisible():
            self.hide_explorer_search()
        else:
            self.show_explorer_search()

    def show_explorer_search(self):
        label = getattr(self.manager, "explorer_label", None)
        add_btn = getattr(self.manager, "explorer_add_btn", None)
        close_btn = getattr(self.manager, "explorer_search_close_btn", None)
        spacer = getattr(self.manager, "explorer_search_spacer", None)
        if label:
            label.hide()
        if add_btn:
            add_btn.hide()
        if spacer:
            spacer.hide()
        self.manager.explorer_search_btn.hide()
        self.manager.explorer_search_box.show()
        if close_btn:
            close_btn.show()
        self.manager.explorer_search_box.setFocus()
        self.manager.explorer_search_box.selectAll()

    def hide_explorer_search(self):
        label = getattr(self.manager, "explorer_label", None)
        add_btn = getattr(self.manager, "explorer_add_btn", None)
        close_btn = getattr(self.manager, "explorer_search_close_btn", None)
        spacer = getattr(self.manager, "explorer_search_spacer", None)
        self.manager.explorer_search_box.clear()
        self.manager.explorer_search_box.hide()
        if close_btn:
            close_btn.hide()
        if spacer:
            spacer.show()
        if label:
            label.show()
        if add_btn:
            add_btn.show()
        self.manager.explorer_search_btn.show()
        tree = getattr(self.manager, "tree", None)
        if tree:
            tree.setFocus()

    def filter_object_explorer(self, text):
        self.manager.proxy_model.setFilterFixedString(text)
        if text:
            self.manager.tree.expandAll()
        else:
            self.manager.tree.collapseAll()

    def filter_schema_tree(self, text: str):
        text_lower = text.strip().lower()
        tree = self.manager.schema_tree
        uds_model = getattr(self.manager, "_schema_tree_model", None)
        if uds_model is not None and tree.model() is uds_model:
            matches = uds_model.set_filter(text)
            if text_lower:
                tree.expandAll()
                if hasattr(self.manager, "schema_status_label"):
                    self.manager.schema_status_label.setText(f"{matches:,} match{'es' if matches != 1 else ''}")
            else:
                if hasattr(self.manager, "schema_status_label"):
                    default_status = getattr(self.manager, "_default_schema_status", "")
                    self.manager.schema_status_label.setText(default_status)
            return

        model = self.manager.schema_model

        tree.setUpdatesEnabled(False)
        match_count = 0
        try:
            if not text_lower:
                def unhide_all(item):
                    p_idx = item.parent().index() if item.parent() else QModelIndex()
                    tree.setRowHidden(item.row(), p_idx, False)
                    for c in range(item.rowCount()):
                        child = item.child(c, 0)
                        if child:
                            unhide_all(child)

                for r in range(model.rowCount()):
                    root = model.item(r, 0)
                    if root:
                        unhide_all(root)

                if hasattr(self.manager, "schema_status_label"):
                    default_status = getattr(self.manager, "_default_schema_status", "")
                    self.manager.schema_status_label.setText(default_status)
                return

            def filter_node(item):
                nonlocal match_count
                if not item:
                    return False

                item_text = item.text().lower()
                item_data = item.data(Qt.ItemDataRole.UserRole)
                if not isinstance(item_data, dict):
                    item_data = {}

                label = (item_data.get("label") or "").lower()
                tbl_name = (item_data.get("table_name") or "").lower()
                sch_name = (item_data.get("schema_name") or "").lower()

                is_placeholder = item_text in ("loading...", "loading schema...", "no tables found")

                self_matches = not is_placeholder and (
                    (text_lower in item_text)
                    or (text_lower in label)
                    or (text_lower in tbl_name)
                    or (text_lower in sch_name)
                )

                has_matching_child = False
                for c in range(item.rowCount()):
                    child_item = item.child(c, 0)
                    if child_item:
                        if filter_node(child_item):
                            has_matching_child = True

                visible = self_matches or has_matching_child
                p_idx = item.parent().index() if item.parent() else QModelIndex()
                tree.setRowHidden(item.row(), p_idx, not visible)

                if visible:
                    if has_matching_child:
                        tree.expand(item.index())
                    if self_matches:
                        match_count += 1

                return visible

            for r in range(model.rowCount()):
                root_item = model.item(r, 0)
                if root_item:
                    filter_node(root_item)

            if hasattr(self.manager, "schema_status_label"):
                if match_count == 0:
                    self.manager.schema_status_label.setText("No matches")
                elif match_count == 1:
                    self.manager.schema_status_label.setText("1 match")
                else:
                    self.manager.schema_status_label.setText(f"{match_count:,} matches")

        finally:
            tree.setUpdatesEnabled(True)

    def get_tree_item_icon(self, level, code=""):
        cache_key = (level, code)
        cached = TreeHelpers._icon_cache.get(cache_key)
        if cached is not None:
            return cached
        icon = self._build_icon(level, code)
        TreeHelpers._icon_cache[cache_key] = icon
        return icon

    def set_tree_item_icon(self, item, level, code=""):
        item.setIcon(self.get_tree_item_icon(level, code))

    def _build_icon(self, level, code=""):
        """Create the QIcon for the given level/code. Called once per unique key."""
        if level == "DATA_CONNECTORS":
            return QIcon(db.resource_path("assets/data_connectors.svg"))
        if level == "DATA_SOURCE":
            svg_icon = self._load_engine_svg_icon(code)
            return svg_icon if svg_icon is not None else get_icon("msc.server", color=COLOR_PRIMARY_BLUE)
        if level == "GROUP":
            return get_icon("msc.folder", color=COLOR_AMBER)
        if level == "GROUP_SCHEMAS":
            return get_icon("msc.layers", color=COLOR_AMBER)
        if level == "GROUP_TABLES":
            return get_icon("msc.table", color=COLOR_AMBER)
        if level == "GROUP_VIEWS":
            return get_icon("msc.eye", color=COLOR_AMBER)
        if level == "GROUP_FOREIGN_TABLES":
            return get_icon("msc.globe", color=COLOR_AMBER)
        if level == "GROUP_MATERIALIZED_VIEWS":
            return get_icon("msc.layers", color=COLOR_AMBER)
        if level == "GROUP_FUNCTIONS":
            return get_icon("msc.symbol-method", color=COLOR_PURPLE)
        if level == "GROUP_TRIGGER_FUNCTIONS":
            return get_icon("msc.zap", color=COLOR_AMBER)
        if level == "GROUP_SEQUENCES":
            return get_icon("msc.symbol-numeric", color=COLOR_AMBER)
        if level == "POLICIES_GROUP":
            return get_icon("msc.shield", color=COLOR_SLATE)
        if level == "SCHEMA":
            return get_icon("msc.folder-library", color=COLOR_AMBER)
        if level == "TABLE":
            return get_icon("msc.table", color=COLOR_EMERALD_GREEN)
        if level == "VIEW":
            return get_icon("msc.eye", color=COLOR_TEAL)
        if level == "MATERIALIZED_VIEW":
            return get_icon("msc.eye", color=COLOR_TEAL)
        if level == "COLUMN":
            return get_icon("msc.symbol-variable", color=COLOR_SLATE)
        if level == "TRIGGER":
            if code == "D":
                return get_icon("msc.zap", color=COLOR_SLATE)
            return get_icon("msc.zap", color=COLOR_CRIMSON)
        if level == "POLICY":
            return get_icon("msc.shield", color=COLOR_CRIMSON)
        if level in ("FDW_ROOT", "FDW"):
            return get_icon("msc.plug", color=COLOR_SLATE)
        if level == "SERVER":
            return get_icon("msc.database", color=COLOR_PRIMARY_BLUE)
        if level == "FOREIGN_TABLE":
            return get_icon("msc.globe", color=COLOR_EMERALD_GREEN)
        if level in ("EXTENSION_ROOT", "EXTENSION"):
            return get_icon("msc.extensions", color=COLOR_PURPLE)
        if level in ("LANGUAGE_ROOT", "LANGUAGE"):
            return get_icon("msc.code", color=COLOR_SLATE)
        if level == "SEQUENCE":
            return get_icon("msc.symbol-numeric", color=COLOR_AMBER)
        if level == "FUNCTION":
            return get_icon("msc.symbol-method", color=COLOR_PURPLE)
        if level == "TRIGGER_FUNCTION":
            return get_icon("msc.zap", color=COLOR_PURPLE)
        if level == "USER":
            return get_icon("msc.account", color=COLOR_SLATE)

        # TYPE-level — SVG file icon
        svg_icon = self._load_engine_svg_icon(code)
        if svg_icon is not None:
            return svg_icon
        return QIcon(db.resource_path("assets/database.svg"))

    @staticmethod
    def _load_engine_svg_icon(code: str) -> QIcon | None:
        icon_path = get_connector_icon_path(code)
        if not icon_path:
            return None
        return QIcon(db.resource_path(icon_path))



    def save_tree_expansion_state(self):
        saved_paths = set()          # set → O(1) membership checks in restore
        proxy = self.manager.proxy_model
        tree = self.manager.tree

        def _collect_expanded(parent_index, path_prefix):
            for row in range(proxy.rowCount(parent_index)):
                idx = proxy.index(row, 0, parent_index)
                if tree.isExpanded(idx):
                    label = idx.data(Qt.ItemDataRole.DisplayRole)
                    current_path = path_prefix + (label,)
                    saved_paths.add(current_path)
                    _collect_expanded(idx, current_path)

        _collect_expanded(QModelIndex(), ())
        self.manager._saved_tree_paths = saved_paths
        scrollbar = tree.verticalScrollBar()
        self.manager._saved_tree_scroll_value = scrollbar.value() if scrollbar is not None else None

        # Save selected connection or data source
        selection = tree.selectionModel().selectedIndexes()
        if selection:
            source_index = proxy.mapToSource(selection[0])
            item = self.manager.model.itemFromIndex(source_index)
            if item:
                node_type = self.get_node_type(item)
                if node_type == "CONNECTION":
                    conn_id = item.data(Qt.ItemDataRole.UserRole + 1)
                    self.manager._saved_selection_info = ("CONNECTION", conn_id, item.text())
                elif node_type == "DATA_SOURCE":
                    parent_item = item.parent()
                    parent_id = parent_item.data(Qt.ItemDataRole.UserRole + 1) if parent_item else None
                    parent_text = parent_item.text() if parent_item else ""
                    self.manager._saved_selection_info = ("DATA_SOURCE", parent_id, parent_text, item.text())
                else:
                    self.manager._saved_selection_info = None
            else:
                self.manager._saved_selection_info = None
        else:
            self.manager._saved_selection_info = None

    def restore_tree_expansion_state(self):
        saved = getattr(self.manager, '_saved_tree_paths', None) or set()
        sel_info = getattr(self.manager, '_saved_selection_info', None)
        saved_scroll = getattr(self.manager, '_saved_tree_scroll_value', None)
        if not saved and not sel_info and saved_scroll is None:
            return

        proxy = self.manager.proxy_model
        tree = self.manager.tree

        # Keep updates disabled for the entire operation — expansion + selection
        # — so Qt only repaints once at the very end.
        tree.setUpdatesEnabled(False)
        try:
            def _restore_expanded(parent_index, path_prefix):
                for row in range(proxy.rowCount(parent_index)):
                    idx = proxy.index(row, 0, parent_index)
                    label = idx.data(Qt.ItemDataRole.DisplayRole)
                    current_path = path_prefix + (label,)
                    if current_path in saved:
                        tree.expand(idx)
                        _restore_expanded(idx, current_path)

            _restore_expanded(QModelIndex(), ())

            # Restore selection — still inside setUpdatesEnabled(False)
            if sel_info:
                sm = tree.selectionModel()
                select_flag = sm.SelectionFlag.ClearAndSelect

                def _find_node(parent_index, predicate):
                    for row in range(proxy.rowCount(parent_index)):
                        idx = proxy.index(row, 0, parent_index)
                        if predicate(idx):
                            return idx
                        found = _find_node(idx, predicate)
                        if found.isValid():
                            return found
                    return QModelIndex()

                if sel_info[0] == "CONNECTION":
                    target_id = sel_info[1] if len(sel_info) > 2 else None
                    target_name = sel_info[2] if len(sel_info) > 2 else sel_info[1]

                    def _is_conn_match(idx):
                        if idx.data(Qt.ItemDataRole.UserRole + 2) != "CONNECTION":
                            return False
                        cid = idx.data(Qt.ItemDataRole.UserRole + 1)
                        return (cid == target_id) if target_id is not None else (idx.data(Qt.ItemDataRole.DisplayRole) == target_name)

                    match_idx = _find_node(QModelIndex(), _is_conn_match)
                    if match_idx.isValid():
                        sm.select(match_idx, select_flag)
                        tree.setCurrentIndex(match_idx)
                elif sel_info[0] == "DATA_SOURCE":
                    parent_id = sel_info[1] if len(sel_info) > 3 else None
                    parent_target = sel_info[2] if len(sel_info) > 3 else sel_info[1]
                    ds_target = sel_info[3] if len(sel_info) > 3 else sel_info[2]

                    def _is_ds_match(idx):
                        if idx.data(Qt.ItemDataRole.DisplayRole) != ds_target:
                            return False
                        p_idx = idx.parent()
                        if not p_idx.isValid():
                            return False
                        pid = p_idx.data(Qt.ItemDataRole.UserRole + 1)
                        return (pid == parent_id) if parent_id is not None else (p_idx.data(Qt.ItemDataRole.DisplayRole) == parent_target)

                    match_idx = _find_node(QModelIndex(), _is_ds_match)
                    if match_idx.isValid():
                        sm.select(match_idx, select_flag)
                        tree.setCurrentIndex(match_idx)
        finally:
            tree.setUpdatesEnabled(True)
            if saved_scroll is not None:
                scrollbar = tree.verticalScrollBar()
                if scrollbar is not None:
                    tree.doItemsLayout()
                    tree.updateGeometries()
                    scrollbar.setValue(min(saved_scroll, scrollbar.maximum()))
            self.manager._saved_tree_paths = set()   # clear to empty set
            self.manager._saved_selection_info = None
            self.manager._saved_selection_name = None
            self.manager._saved_tree_scroll_value = None

    def save_schema_tree_expansion_state(self, conn_id):
        saved_paths = []
        if not hasattr(self.manager, 'schema_tree') or not hasattr(self.manager, 'schema_model'):
            return
            
        tree = self.manager.schema_tree
        model = self.manager.schema_model

        def traverse(parent_index, current_path):
            for row in range(model.rowCount(parent_index)):
                index = model.index(row, 0, parent_index)
                if tree.isExpanded(index):
                    item_text = index.data(Qt.ItemDataRole.DisplayRole)
                    new_path = current_path + [item_text]
                    saved_paths.append(tuple(new_path))
                    traverse(index, new_path)

        traverse(QModelIndex(), [])
        
        if not hasattr(self.manager, '_schema_states'):
            self.manager._schema_states = {}
            
        # Save both paths and selection
        state = {
            'paths': saved_paths,
            'selection': None
        }
        
        # Save selected schema item path if any
        selection = tree.selectionModel().selectedIndexes()
        if selection:
            sel_index = selection[0]
            if sel_index.column() != 0:
                sel_index = sel_index.siblingAtColumn(0)
            
            sel_path = []
            curr = sel_index
            while curr.isValid():
                sel_path.insert(0, curr.data(Qt.ItemDataRole.DisplayRole))
                curr = curr.parent()
            state['selection'] = tuple(sel_path)
            
        if conn_id:
            # Normalise to int so the key always matches what restore_main_window_session
            # produces after the JSON round-trip (where all keys are parsed as int).
            try:
                conn_id = int(conn_id)
            except (TypeError, ValueError):
                pass
            self.manager._schema_states[conn_id] = state

    def restore_schema_tree_expansion_state(self, conn_id):
        if not conn_id or not hasattr(self.manager, '_schema_states'):
            return

        # Robust key lookup: JSON round-trip converts all dict keys to str,
        # then the restore converts them back to int. But conn_data["id"] from
        # a worker may still be str. Try the exact value first, then both casts.
        states = self.manager._schema_states
        state = states.get(conn_id)
        if state is None:
            try:
                state = states.get(int(conn_id))
            except (TypeError, ValueError):
                pass
        if state is None:
            state = states.get(str(conn_id))
        if not state:
            return

        tree = self.manager.schema_tree
        model = self.manager.schema_model

        tree.setUpdatesEnabled(False)
        try:
            def expand_path(path_tuple):
                parent_index = QModelIndex()
                for part in path_tuple:
                    found = False
                    for row in range(model.rowCount(parent_index)):
                        index = model.index(row, 0, parent_index)
                        if index.data(Qt.ItemDataRole.DisplayRole) == part:
                            tree.expand(index)
                            parent_index = index
                            found = True
                            break
                    if not found:
                        break

            # Sort paths by length so we expand parents before children
            paths = sorted(state.get('paths', []), key=len)
            for path in paths:
                expand_path(path)
                
            # Restore selection
            sel_path = state.get('selection')
            if sel_path:
                parent_index = QModelIndex()
                final_index = None
                for part in sel_path:
                    found = False
                    for row in range(model.rowCount(parent_index)):
                        index = model.index(row, 0, parent_index)
                        if index.data(Qt.ItemDataRole.DisplayRole) == part:
                            parent_index = index
                            final_index = index
                            found = True
                            break
                    if not found:
                        final_index = None
                        break
                        
                if final_index and final_index.isValid():
                    tree.selectionModel().select(final_index, QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows)
                    tree.setCurrentIndex(final_index)
                    
        finally:
            tree.setUpdatesEnabled(True)

    def get_item_depth(self, item):
        depth = 0
        parent = item.parent()
        while parent is not None:
            depth += 1
            parent = parent.parent()
        return depth + 1

    def get_node_type(self, item) -> str:
        if item is None:
            return ""
        explicit = item.data(Qt.ItemDataRole.UserRole + 2)
        if explicit:
            return str(explicit)
        item_data = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(item_data, dict) and item_data.get("type") == "data_source":
            return "DATA_SOURCE"
        depth = self.get_item_depth(item)
        return {1: "TYPE", 2: "GROUP", 3: "CONNECTION"}.get(depth, "OBJECT")
