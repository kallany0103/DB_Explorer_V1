import json
from pathlib import Path
from PySide6.QtCore import Qt, QTimer
from workers.connection_workers import SyncForeignSchemaWorker
from workers.task_runner import run_task
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QVBoxLayout,
    QFormLayout,
    QGridLayout,
    QToolButton,
    QScrollArea,
    QWidget,
)
from PySide6.QtCore import QSize

from ui.components import PrimaryButton, SecondaryButton, ToastNotification, ConfirmDialog, PasswordBox, accept_with_loading
from ui.feature_flags import is_connection_type_enabled
from ui.icons import get_database_icon
import db
from dialogs.connections import (
    CSVConnectionDialog,
    ExcelConnectionDialog,
    OracleConnectionDialog,
    PostgresConnectionDialog,
    SQLiteConnectionDialog,
    ServiceNowConnectionDialog,
    UDSConnectionDialog,
    UDSSourceDialog,
    SchemaOverrideDialog,
    UnifiedConnectionDialog,
)
from db.metadata.retrieval import get_connection_types

class ConnectionTypeSelectorDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Select Connection Type")
        self.resize(600, 450)
        self.setWindowFlags(
            Qt.WindowType.Dialog | 
            Qt.WindowType.WindowTitleHint | 
            Qt.WindowType.WindowCloseButtonHint |
            Qt.WindowType.CustomizeWindowHint
        )

        self.setStyleSheet(self._get_style())
        
        self.selected_type = None
        self.init_ui()

    def _get_style(self):
        return """
            QDialog {
                background-color: #f6f8fb;
            }
            QLabel#dialogTitle {
                font-size: 18px;
                font-weight: 600;
                color: #1f2937;
            }
            QLabel#dialogSubtitle {
                color: #6b7280;
                margin-bottom: 12px;
            }
            QScrollArea {
                border: 1px solid #e5e7eb;
                border-radius: 8px;
                background-color: white;
            }
            #typeButton {
                border: 1px solid transparent;
                border-radius: 8px;
                background-color: transparent;
                padding: 10px;
                font-weight: 500;
                color: #374151;
            }
            #typeButton:hover {
                background-color: #f3f4f6;
                border: 1px solid #d1d5db;
            }
            #typeButton[selected="true"] {
                background-color: #eff6ff;
                border: 2px solid #3b82f6;
                color: #1d4ed8;
            }
        """

    def init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(16)

        title_label = QLabel("Select a connection type")
        title_label.setObjectName("dialogTitle")
        
        subtitle_label = QLabel("Choose the database system you want to connect to.")
        subtitle_label.setObjectName("dialogSubtitle")

        layout.addWidget(title_label)
        layout.addWidget(subtitle_label)

        # Grid of types
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        container = QWidget()
        self.grid_layout = QGridLayout(container)
        self.grid_layout.setSpacing(12)
        self.grid_layout.setContentsMargins(12, 12, 12, 12)

        self.type_buttons = []
        types = [
            t for t in get_connection_types()
            if is_connection_type_enabled(self.parent(), t.get("code"))
        ]
        
        row, col = 0, 0
        for t in types:
            btn = QToolButton()
            btn.setObjectName("typeButton")
            btn.setText(t["name"])
            btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            btn.setIconSize(QSize(56, 56))
            
            # Allow multi-line text for long connection type names
            display_name = t["name"]
            if "Oracle Fusion" in display_name:
                display_name = display_name.replace("Oracle Fusion ", "Oracle Fusion\n")
            elif len(display_name) > 15:
                # Fallback for any other long names: try to break at last space
                last_space = display_name.rfind(" ")
                if last_space != -1:
                    display_name = display_name[:last_space] + "\n" + display_name[last_space+1:]
            
            btn.setText(display_name)
            
            raw_code = t.get("code", "")
            raw_name = t.get("name", "")
            btn.setIcon(get_database_icon(raw_code or raw_name))

            btn.setFixedSize(150, 120)
            btn.clicked.connect(lambda checked, type_info=t: self._on_type_selected(type_info))
            
            self.grid_layout.addWidget(btn, row, col)
            self.type_buttons.append((btn, t))
            
            col += 1
            if col > 2:
                col = 0
                row += 1
        
        container.setLayout(self.grid_layout)
        scroll.setWidget(container)
        layout.addWidget(scroll)

        # Buttons
        btn_layout = QHBoxLayout()
        self.next_btn = PrimaryButton("Next")
        self.next_btn.setEnabled(False)
        self.next_btn.clicked.connect(self.accept)
        
        cancel_btn = SecondaryButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        
        btn_layout.addStretch()
        btn_layout.addWidget(cancel_btn)
        btn_layout.addWidget(self.next_btn)
        layout.addLayout(btn_layout)

    def _on_type_selected(self, type_info):
        self.selected_type = type_info
        for btn, t in self.type_buttons:
            if t["id"] == type_info["id"]:
                btn.setProperty("selected", "true")
            else:
                btn.setProperty("selected", "false")
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        
        self.next_btn.setEnabled(True)



class ChangePasswordDialog(QDialog):
    def __init__(self, parent=None, conn_name=""):
        super().__init__(parent)
        self.setWindowTitle(f"Change Password - {conn_name}")
        self.setFixedSize(400, 150)
        self.setWindowFlags(
            Qt.WindowType.Dialog | 
            Qt.WindowType.WindowTitleHint | 
            Qt.WindowType.WindowCloseButtonHint
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)

        form = QFormLayout()
        
        self.password_input = QLineEdit()
        self.password_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.password_input.setPlaceholderText("Enter new password")
        form.addRow("New Password:", self.password_input)
        
        layout.addLayout(form)

        btn_layout = QHBoxLayout()
        btn_layout.addStretch()
        
        self.cancel_btn = SecondaryButton("Cancel")
        self.cancel_btn.clicked.connect(self.reject)
        btn_layout.addWidget(self.cancel_btn)
        
        self.save_btn = PrimaryButton("Save")
        self.save_btn.clicked.connect(
            lambda: accept_with_loading(
                self,
                self.save_btn,
                text="Saving",
                disable_widgets=[self.cancel_btn],
            )
        )
        btn_layout.addWidget(self.save_btn)
        
        layout.addLayout(btn_layout)

    def get_password(self):
        return self.password_input.text()


class ChangeServerPasswordDialog(QDialog):
    def __init__(self, parent=None, conn_name=""):
        super().__init__(parent)
        self.setWindowTitle(f"Change Server Password - {conn_name}")
        self.setFixedSize(450, 200)
        self.setWindowFlags(
            Qt.WindowType.Dialog | 
            Qt.WindowType.WindowTitleHint | 
            Qt.WindowType.WindowCloseButtonHint
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        
        info = QLabel("This will change the actual password on the database server.")
        info.setStyleSheet("color: #6b7280; font-style: italic; margin-bottom: 10px;")
        layout.addWidget(info)

        form = QFormLayout()
        
        self.old_password_input = PasswordBox()
        self.old_password_input.setPlaceholderText("Current valid password")
        form.addRow("Current Password:", self.old_password_input)
        
        self.new_password_input = PasswordBox()
        self.new_password_input.setPlaceholderText("New password")
        form.addRow("New Password:", self.new_password_input)
        
        layout.addLayout(form)

        btn_layout = QHBoxLayout()
        btn_layout.addStretch()
        
        self.cancel_btn = SecondaryButton("Cancel")
        self.cancel_btn.clicked.connect(self.reject)
        btn_layout.addWidget(self.cancel_btn)
        
        self.reset_btn = PrimaryButton("Change Password")
        self.reset_btn.clicked.connect(
            lambda: accept_with_loading(
                self,
                self.reset_btn,
                text="Updating",
                disable_widgets=[self.cancel_btn],
            )
        )
        btn_layout.addWidget(self.reset_btn)
        
        layout.addLayout(btn_layout)

    def get_passwords(self):
        return self.old_password_input.text(), self.new_password_input.text()


class ConnectionDialogs:

    def __init__(self, manager):
        self.manager = manager

    def _find_connection_index(self, conn_id):
        """Return the source QModelIndex for a connection node matching conn_id."""
        if conn_id is None or not hasattr(self.manager, "model"):
            return None

        def _search(parent_item):
            for row in range(parent_item.rowCount()):
                child_item = parent_item.child(row)
                if not child_item:
                    continue
                node_type = child_item.data(Qt.ItemDataRole.UserRole + 2)
                item_data = child_item.data(Qt.ItemDataRole.UserRole)
                if (
                    node_type in ("CONNECTION", None)
                    and isinstance(item_data, dict)
                    and item_data.get("id") == conn_id
                ):
                    return child_item.index()
                if child_item.hasChildren():
                    found_index = _search(child_item)
                    if found_index is not None:
                        return found_index
            return None

        return _search(self.manager.model.invisibleRootItem())

    def _refresh_after_connection_change(self, conn_data: dict, code: str = "", refresh_subtree: bool = True) -> None:
        """Invalidate stale pools/caches, reload Explorer tree & comboboxes, and refresh subtree."""
        normalized_code = str(code or conn_data.get("code") or conn_data.get("db_type") or "").upper()
        conn_id = conn_data.get("id")

        if "ORACLE" in normalized_code:
            db.invalidate_oracle_pool(conn_data)
        elif "POSTGRES" in normalized_code:
            db.invalidate_pool(conn_data)
        elif "UDP" in normalized_code or "UDS" in normalized_code:
            if hasattr(self.manager, "invalidate_udp_cache"):
                self.manager.invalidate_udp_cache(conn_id)
        elif "CSV" in normalized_code or "EXCEL" in normalized_code or "XLSX" in normalized_code:
            file_path = conn_data.get("db_path") or conn_data.get("file_path")
            if file_path:
                try:
                    from db.connection_pool import invalidate_flat_file_pool
                    invalidate_flat_file_pool(file_path)
                except Exception:
                    pass

        if (
            hasattr(self.manager, "active_postgres_conn")
            and self.manager.active_postgres_conn
            and conn_id is not None
            and self.manager.active_postgres_conn.get("id") == conn_id
        ):
            self.manager.active_postgres_conn = conn_data

        if hasattr(self.manager, "_save_tree_expansion_state"):
            self.manager._save_tree_expansion_state()
        if hasattr(self.manager, "load_data"):
            self.manager.load_data()
        if hasattr(self.manager, "_restore_tree_expansion_state"):
            self.manager._restore_tree_expansion_state()
        if hasattr(self.manager, "refresh_all_comboboxes"):
            self.manager.refresh_all_comboboxes()

        if refresh_subtree and hasattr(self.manager, "refresh_object_explorer") and conn_id is not None:
            target_index = self._find_connection_index(conn_id)
            if target_index is not None and target_index.isValid():
                self.manager.refresh_object_explorer(target_index, collapse=False)

    def _build_item_path(self, item) -> tuple[str, ...]:
        """Return the top-down display-label path tuple matching TreeHelpers."""
        parts: list[str] = []
        current_item = item
        while current_item is not None:
            parts.append(current_item.text())
            current_item = current_item.parent()
        parts.reverse()
        return tuple(parts)

    def _add_expansion_prefixes(self, path: tuple[str, ...]) -> None:
        """Ensure every prefix of *path* is queued for TreeHelpers expansion restore."""
        if not path:
            return
        saved_paths = getattr(self.manager, "_saved_tree_paths", None)
        if not isinstance(saved_paths, set):
            saved_paths = set(saved_paths) if saved_paths else set()
            self.manager._saved_tree_paths = saved_paths
        for prefix_length in range(1, len(path) + 1):
            saved_paths.add(path[:prefix_length])

    def _find_item_by_node_id(self, target_node_type: str, target_id):
        """Recursively find a tree item matching *target_node_type* and *target_id*."""
        if target_id is None or not hasattr(self.manager, "model"):
            return None

        def _search(parent_item):
            for row in range(parent_item.rowCount()):
                child_item = parent_item.child(row, 0)
                if child_item is None:
                    continue
                node_type = child_item.data(Qt.ItemDataRole.UserRole + 2)
                if node_type == target_node_type and child_item.data(Qt.ItemDataRole.UserRole + 1) == target_id:
                    return child_item
                matched_item = _search(child_item)
                if matched_item is not None:
                    return matched_item
            return None

        return _search(self.manager.model.invisibleRootItem())

    def _find_group_item(self, group_id):
        """Return the QStandardItem for a connection group matching *group_id*."""
        return self._find_item_by_node_id("GROUP", group_id)

    def _find_group_child_by_name(self, parent_path: tuple[str, ...], group_name: str):
        """Return the QStandardItem for *group_name* directly under *parent_path*."""
        if not parent_path or not group_name or not hasattr(self.manager, "model"):
            return None
        current_item = self.manager.model.invisibleRootItem()
        for segment in parent_path:
            next_item = None
            for row in range(current_item.rowCount()):
                candidate = current_item.child(row, 0)
                if candidate is not None and candidate.text() == segment:
                    next_item = candidate
                    break
            if next_item is None:
                return None
            current_item = next_item
        for row in range(current_item.rowCount()):
            candidate = current_item.child(row, 0)
            if (
                candidate is not None
                and candidate.data(Qt.ItemDataRole.UserRole + 2) == "GROUP"
                and candidate.text() == group_name
            ):
                return candidate
        return None

    def _scroll_to_tree_item(self, source_item) -> None:
        """Scroll the Object Explorer viewport so *source_item* is visible."""
        if source_item is None or not hasattr(self.manager, "tree"):
            return
        source_index = source_item.index()
        if not source_index.isValid():
            return
        proxy_model = getattr(self.manager, "proxy_model", None)
        target_index = (
            proxy_model.mapFromSource(source_index)
            if proxy_model is not None
            else source_index
        )
        if not target_index.isValid():
            return
        self.manager.tree.scrollTo(
            target_index,
            QAbstractItemView.ScrollHint.PositionAtCenter,
        )

    def _reload_and_expand_group(self, parent_item, connection_id=None):
        group_path = self._build_item_path(parent_item)
        group_id = parent_item.data(Qt.ItemDataRole.UserRole + 1)
        self.manager._save_tree_expansion_state()
        self._add_expansion_prefixes(group_path)
        self.manager.load_data()
        self.manager._restore_tree_expansion_state()
        self.manager.refresh_all_comboboxes()

        target_item = (
            self._find_item_by_node_id("CONNECTION", connection_id)
            if connection_id is not None
            else None
        )
        if target_item is None:
            target_item = self._find_group_item(group_id)
        self._scroll_to_tree_item(target_item)

    def add_data_source(self, parent_item=None):
        if not parent_item:
            if hasattr(self.manager, "active_postgres_conn") and self.manager.active_postgres_conn:
                host_conn_data = self.manager.active_postgres_conn
                connection_id = host_conn_data.get("id")
            else:
                QMessageBox.warning(
                    self.manager,
                    "Missing Context",
                    "Please select a Connection first."
                )
                return
        else:
            item_data = parent_item.data(Qt.ItemDataRole.UserRole)
            if isinstance(item_data, dict) and item_data.get("conn_data"):
                host_conn_data = item_data.get("conn_data")
                connection_id = host_conn_data.get("id") or item_data.get("connection_id")
            else:
                connection_id = parent_item.data(Qt.ItemDataRole.UserRole + 1)
                host_conn_data = item_data if isinstance(item_data, dict) else self.manager.active_postgres_conn

        if not connection_id or not host_conn_data:
            QMessageBox.warning(
                self.manager,
                "Invalid Selection",
                "Invalid connection node."
            )
            return

        existing_sources = db.get_data_sources_by_connection(connection_id)
        dialog = UDSSourceDialog(self.manager, existing_sources=existing_sources)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        data = dialog.getData()
        code = (data.get("source_type") or "POSTGRES").upper()

        try:
            if data.get("save_standalone") and not data.get("linked_connection_id"):
                try:
                    types = {t["code"].upper(): t["id"] for t in get_connection_types()}
                    target_code = "ORACLE_DB" if code == "ORACLE" else code
                    tid = types.get(target_code)
                    if tid:
                        groups = db.metadata.retrieval.get_groups_by_type(tid)
                        if groups:
                            db.add_connection(data, groups[0]["id"])
                except Exception as save_err:
                    print(f"Notice: could not save standalone connection: {save_err}")

            db.add_data_source(
                connection_id=connection_id,
                source_type=code,
                data=data,
            )

            self.manager.invalidate_udp_cache(connection_id)
            self.manager._save_tree_expansion_state()
            self.manager.load_data()
            self.manager._restore_tree_expansion_state()
            self.manager.refresh_all_comboboxes()

            current_index = self.manager.tree.currentIndex()
            if current_index.isValid():
                self.manager.item_clicked(current_index, skip_restore=False)

            self.manager.status.showMessage(f"Data Source '{data.get('name')}' added to workspace.", 4000)

        except Exception as e:
            QMessageBox.critical(
                self.manager,
                "Error",
                f"Failed to add data source:\n{e}"
            )

    def edit_data_source(self, item):
        ds_data = item.data(Qt.ItemDataRole.UserRole)
        if not ds_data or UDSSourceDialog is None:
            return

        conn_id = ds_data.get("connection_id")
        existing_sources = db.get_data_sources_by_connection(conn_id) if conn_id else []
        dialog = UDSSourceDialog(self.manager, conn_data=ds_data, is_editing=True, existing_sources=existing_sources)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        new_data = dialog.getData()
        try:
            ds_id = ds_data.get("id")
            db.update_data_source(
                ds_id,
                new_data,
            )
            self.manager.invalidate_udp_cache(conn_id)
            self.manager.refresh_all_comboboxes()
            self.manager.refresh_single_uds_data_source(conn_id, ds_id)
            self.manager.status.showMessage(f"Data Source '{new_data.get('name')}' updated.", 4000)
        except Exception as e:
            QMessageBox.critical(self.manager, "Error", f"Failed to update data source:\n{e}")

    def customize_data_source_schema(self, item):
        """Open the table/column/type override editor for a UDS CSV or Excel table."""
        item_data = item.data(Qt.ItemDataRole.UserRole) if item else None
        if not isinstance(item_data, dict):
            return

        ds_data = dict(item_data.get("ds_data") or {})
        if not ds_data and item_data.get("type") == "data_source":
            ds_data = dict(item_data)
        target_table = str(item_data.get("table_name") or item.text() or "").strip() or None

        conn_id = ds_data.get("connection_id") or (item_data.get("conn_data") or {}).get("id")
        ds_id = ds_data.get("id")
        if not ds_id:
            return

        # Re-fetch fresh ds_data from DB so repeated edits see latest saved options
        if conn_id:
            sources = db.get_data_sources_by_connection(conn_id) or []
            fresh = next((s for s in sources if s.get("id") == ds_id), None)
            if fresh:
                ds_data = dict(fresh)

        opts = ds_data.get("options") or {}
        if not opts and isinstance(ds_data.get("options_json"), str):
            try:
                opts = json.loads(ds_data["options_json"])
            except Exception:
                opts = {}

        dlg = SchemaOverrideDialog(
            self.manager,
            ds_data,
            existing_overrides=opts.get("table_overrides") or {},
            target_table=target_table,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return

        new_overrides = dlg.get_overrides()
        updated_opts = dict(opts)
        if new_overrides:
            updated_opts["table_overrides"] = new_overrides
        else:
            updated_opts.pop("table_overrides", None)

        payload = dict(ds_data)
        payload["options"] = updated_opts
        payload["options_json"] = json.dumps(updated_opts)

        try:
            db.update_data_source(ds_id, payload)
            if conn_id:
                self.manager.invalidate_udp_cache(conn_id)
                self.manager.refresh_all_comboboxes()
                self.manager.refresh_single_uds_data_source(conn_id, ds_id)
            self.manager.status.showMessage("Table and column overrides updated.", 4000)
        except Exception as e:
            QMessageBox.critical(self.manager, "Error", f"Failed to update schema overrides:\n{e}")

    def edit_flat_file_schema_overrides(self, item, code: str, target_table: str | None = None):
        """Open SchemaOverrideDialog for a standalone CSV or Excel connection or table item."""
        raw_data = dict(item.data(Qt.ItemDataRole.UserRole) or {})
        is_table_item = isinstance(raw_data.get("conn_data"), dict)
        conn_data = dict(raw_data["conn_data"]) if is_table_item else raw_data
        if is_table_item and not target_table:
            target_table = str(raw_data.get("table_name") or item.text() or "").strip() or None
        conn_id = conn_data.get("id")
        path = conn_data.get("db_path") or conn_data.get("file_path") or ""
        if not conn_id or not path:
            return

        raw_cfg = conn_data.get("config_json")
        if isinstance(raw_cfg, str) and raw_cfg.strip():
            try:
                cfg = json.loads(raw_cfg)
            except Exception:
                cfg = {}
        elif isinstance(raw_cfg, dict):
            cfg = dict(raw_cfg)
        else:
            cfg = {}
        if not isinstance(cfg, dict):
            cfg = {}

        existing_overrides = cfg.get("table_overrides") or conn_data.get("table_overrides") or {}
        source_payload = {
            "source_type": code.upper(),
            "db_path": path,
            "file_path": path,
            "alias": conn_data.get("short_name") or conn_data.get("name") or "data",
            "display_name": conn_data.get("name") or Path(path).name,
            "options": cfg,
            "options_json": json.dumps(cfg),
        }

        dlg = SchemaOverrideDialog(
            self.manager,
            source_payload,
            existing_overrides=existing_overrides,
            target_table=target_table,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return

        new_overrides = dlg.get_overrides()
        updated_cfg = dict(cfg)
        if new_overrides:
            updated_cfg["table_overrides"] = new_overrides
        else:
            updated_cfg.pop("table_overrides", None)

        conn_data["config_json"] = json.dumps(updated_cfg)
        if new_overrides:
            conn_data["table_overrides"] = new_overrides
        else:
            conn_data.pop("table_overrides", None)

        try:
            db.update_connection(conn_data)
            from db.connection_pool import invalidate_flat_file_pool
            invalidate_flat_file_pool(path)
            if is_table_item:
                raw_data["conn_data"] = conn_data
                item.setData(raw_data, Qt.ItemDataRole.UserRole)
                cur_idx = self.manager.tree.currentIndex()
                if cur_idx.isValid():
                    src_idx = self.manager.proxy_model.mapToSource(cur_idx)
                    conn_item = self.manager.model.itemFromIndex(src_idx)
                    if conn_item is not None:
                        conn_item.setData(conn_data, Qt.ItemDataRole.UserRole)
                    self.manager.refresh_object_explorer(src_idx, collapse=False)
            else:
                item.setData(conn_data, Qt.ItemDataRole.UserRole)
                self.manager.refresh_object_explorer(item.index(), collapse=False)
            self.manager.refresh_all_comboboxes()
            self.manager.status.showMessage("Columns and data types updated.", 4000)
        except Exception as e:
            QMessageBox.critical(self.manager, "Error", f"Failed to update columns and data types:\n{e}")

    def delete_data_source(self, item):
        ds_data = item.data(Qt.ItemDataRole.UserRole)
        if not ds_data:
            return

        ds_id = ds_data.get("id")
        ds_name = ds_data.get("name") or item.text()

        confirmed = ConfirmDialog.confirm(
            parent=self.manager,
            title="Delete Data Source",
            message=f"Are you sure you want to delete Data Source '{ds_name}'?\nThis action cannot be undone.",
            confirm_text="Delete",
            cancel_text="Cancel",
            kind="danger",
        )
        if not confirmed:
            return

        try:
            host_conn_data = ds_data.get("conn_data") or getattr(self.manager, "active_postgres_conn", None)
            server_name = ds_data.get("server_name")
            schema_name = ds_data.get("schema_name")

            if host_conn_data and server_name:
                db.drop_postgres_fdw_source(host_conn_data, server_name, schema_name)

            db.delete_data_source(ds_id)
            self.manager.invalidate_udp_cache(ds_data.get("connection_id"))

            self.manager._save_tree_expansion_state()
            self.manager.load_data()
            self.manager._restore_tree_expansion_state()
            self.manager.refresh_all_comboboxes()

            # Refresh Schema Tree for current connection
            current_index = self.manager.tree.currentIndex()
            if current_index.isValid():
                self.manager.item_clicked(current_index, skip_restore=False)

            self.manager.status.showMessage(f"Data Source '{ds_name}' deleted.", 3000)

        except Exception as e:
            QMessageBox.critical(self.manager, "Error", f"Failed to delete data source:\n{e}")

    def sync_foreign_schema(self, item):
        """Re-runs IMPORT FOREIGN SCHEMA to sync remote tables for the selected data source/foreign server.

        Runs asynchronously on a background thread so the UI stays responsive
        and displays a spinner on the tree item while the operation is in progress.
        """
        if not item:
            return
        item_data = item.data(Qt.ItemDataRole.UserRole)
        if not item_data or not isinstance(item_data, dict):
            return

        ds_data = item_data.get("ds_data") or item_data
        host_conn_data = item_data.get("conn_data") or ds_data.get("conn_data") or getattr(self.manager, "active_postgres_conn", None)

        if not host_conn_data:
            QMessageBox.warning(self.manager, "Sync Schema", "Could not identify host database connection.")
            return

        ds_name = ds_data.get("name") or ds_data.get("display_name") or ds_data.get("short_name") or item.text()
        source_type = (ds_data.get("source_type") or "POSTGRES").upper()

        self.manager.status.showMessage(f"Syncing foreign schema for '{ds_name}'...", 4000)

        # ── Start spinner on the tree item ─────────────────────────────────────
        self.manager._schema_spinner.attach(item)

        worker = SyncForeignSchemaWorker(host_conn_data, ds_data, source_type)

        watchdog = QTimer()
        watchdog.setSingleShot(True)

        def _stop_spinner():
            watchdog.stop()
            self.manager._schema_spinner.stop(item)

        def _on_sync_error(err_msg, _worker=None):
            _stop_spinner()
            self.manager.status.showMessage(f"Foreign schema sync error: {err_msg}", 5000)
            QMessageBox.critical(
                self.manager,
                "Sync Schema Error",
                f"Failed to synchronize foreign schema '{ds_name}':\n\n{err_msg}"
            )

        watchdog.timeout.connect(lambda: _on_sync_error("Operation timed out. Please check your connection and try again."))
        watchdog.start(15000)

        def _on_sync_finished(result):
            _keep_alive = worker  # Prevent premature GC of worker/signals
            _stop_spinner()
            server_name  = result.get("server_name", "")
            local_schema = result.get("local_schema", "")
            count        = result.get("count", 0)

            # Refresh Schema Tree for current connection
            current_index = self.manager.tree.currentIndex()
            if current_index.isValid():
                self.manager.item_clicked(current_index, skip_restore=False)

            self.manager.status.showMessage(
                f"Foreign schema for '{ds_name}' synced successfully ({count} foreign tables).", 5000
            )
            QMessageBox.information(
                self.manager,
                "Sync Complete",
                f"Foreign schema synchronization completed for '{ds_name}'.\n\n"
                f"• Server: {server_name}\n"
                f"• Schema: {local_schema}\n"
                f"• Imported Foreign Tables: {count}"
            )

        worker.signals.finished.connect(_on_sync_finished)
        worker.signals.error.connect(lambda err: _on_sync_error(err, worker))
        self.manager.thread_pool.start(worker)
                
    def show_connection_details(self, item):
        conn_data = item.data(Qt.ItemDataRole.UserRole)
        if not conn_data:
            QMessageBox.warning(self.manager, "Error", "Could not retrieve connection data.")
            return

        parent = item.parent()
        grandparent = parent.parent() if parent else None
        code = grandparent.data(Qt.ItemDataRole.UserRole) if grandparent else None

        details_title = f"Connection Details: {conn_data.get('name')}"

        if conn_data.get("host"):
            details_text = (
                f"<b>Name:</b> {conn_data.get('name', 'N/A')}<br>"
                f"<b>Short Name:</b> {conn_data.get('short_name', 'N/A')}<br>"
                f"<b>Type:</b> PostgreSQL<br>"
                f"<b>Host:</b> {conn_data.get('host', 'N/A')}<br>"
                f"<b>Port:</b> {conn_data.get('port', 'N/A')}<br>"
                f"<b>Database:</b> {conn_data.get('database', 'N/A')}<br>"
                f"<b>User:</b> {conn_data.get('user', 'N/A')}"
            )
        elif conn_data.get("db_path"):
            if code == 'CSV':
                db_type_str = "CSV"
                path_label = "Folder Path"
            else:
                db_type_str = "SQLite"
                path_label = "Database Path"

            details_text = (
                f"<b>Name:</b> {conn_data.get('name', 'N/A')}<br>"
                f"<b>Short Name:</b> {conn_data.get('short_name', 'N/A')}<br>"
                f"<b>Type:</b> {db_type_str}<br>"
                f"<b>{path_label}:</b> {conn_data.get('db_path', 'N/A')}"
            )
        elif conn_data.get("instance_url"):
            details_text = (
                f"<b>Name:</b> {conn_data.get('name', 'N/A')}<br>"
                f"<b>Short Name:</b> {conn_data.get('short_name', 'N/A')}<br>"
                f"<b>Type:</b> ServiceNow<br>"
                f"<b>Instance URL:</b> {conn_data.get('instance_url', 'N/A')}<br>"
                f"<b>User:</b> {conn_data.get('user', 'N/A')}"
            )
        else:
            details_text = "Could not determine connection type or details."

        msg = QMessageBox(self.manager)
        msg.setWindowTitle(details_title)
        msg.setIcon(QMessageBox.Icon.Information)
        msg.setStandardButtons(QMessageBox.StandardButton.Ok)
        msg.setWindowFlags(Qt.WindowType.Tool | Qt.WindowType.WindowTitleHint | Qt.WindowType.WindowCloseButtonHint | Qt.WindowType.CustomizeWindowHint)

        msg.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)

        label = QLabel(details_text)
        label.setTextFormat(Qt.TextFormat.RichText)
        label.setWordWrap(True)
        label.setMinimumSize(400, 200)
        msg.layout().addWidget(label, 0, 1)

        msg.exec()

    def add_connection_group(self, parent_item):
        dialog = QDialog(self.manager)
        dialog.setWindowTitle("New Connection Group")
        dialog.setFixedSize(460, 220)
        dialog.setWindowFlags(
            Qt.WindowType.Dialog | 
            Qt.WindowType.WindowTitleHint | 
            Qt.WindowType.WindowCloseButtonHint |
            Qt.WindowType.CustomizeWindowHint
        )

        dialog.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        dialog.setStyleSheet(self.manager._get_dialog_style())

        title_label = QLabel("New Connection Group")
        title_label.setObjectName("dialogTitle")
        subtitle_label = QLabel("Enter a group name for organizing connections.")
        subtitle_label.setObjectName("dialogSubtitle")

        name_input = QLineEdit()
        name_input.setPlaceholderText("Group name")

        save_btn = PrimaryButton("Create")
        cancel_btn = SecondaryButton("Cancel")

        button_layout = QHBoxLayout()
        button_layout.addStretch()
        button_layout.addWidget(cancel_btn)
        button_layout.addWidget(save_btn)

        dialog_layout = QVBoxLayout(dialog)
        dialog_layout.setContentsMargins(22, 20, 22, 18)
        dialog_layout.setSpacing(14)
        dialog_layout.addWidget(title_label)
        dialog_layout.addWidget(subtitle_label)
        dialog_layout.addWidget(name_input)
        dialog_layout.addLayout(button_layout)

        cancel_btn.clicked.connect(dialog.reject)

        def _validate_and_accept():
            if not name_input.text().strip():
                QMessageBox.warning(dialog, "Missing Info", "Group name is required.")
                return
            accept_with_loading(
                dialog,
                save_btn,
                text="Creating",
                disable_widgets=[cancel_btn],
            )

        save_btn.clicked.connect(_validate_and_accept)

        if dialog.exec() == QDialog.DialogCode.Accepted:
            name = name_input.text().strip()
            parent_id = parent_item.data(Qt.ItemDataRole.UserRole + 1)
            try:
                db.add_connection_group(name, parent_id)
                parent_path = self._build_item_path(parent_item)
                self.manager._save_tree_expansion_state()
                self._add_expansion_prefixes(parent_path)
                self.manager.load_data()
                self.manager._restore_tree_expansion_state()
                new_group_item = self._find_group_child_by_name(parent_path, name)
                self._scroll_to_tree_item(new_group_item)
                ToastNotification.show_toast(self.manager, f"Group '{name}' created successfully!", kind="success")
            except Exception as e:
                QMessageBox.critical(self.manager, "Error", f"Failed to add group:\n{e}")

    def edit_connection_group(self, item):
        group_id = item.data(Qt.ItemDataRole.UserRole + 1)
        current_name = item.text()

        dialog = QDialog(self.manager)
        dialog.setWindowTitle("Edit Connection Group")
        dialog.setWindowFlags(
            Qt.WindowType.Dialog | 
            Qt.WindowType.WindowTitleHint | 
            Qt.WindowType.WindowCloseButtonHint |
            Qt.WindowType.CustomizeWindowHint
        )

        dialog.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        dialog.setFixedSize(460, 220)
        dialog.setStyleSheet(self.manager._get_dialog_style())

        title_label = QLabel("Edit Connection Group")
        title_label.setObjectName("dialogTitle")
        subtitle_label = QLabel("Update the name for this group.")
        subtitle_label.setObjectName("dialogSubtitle")

        name_input = QLineEdit()
        name_input.setText(current_name)
        name_input.setPlaceholderText("Group name")

        save_btn = PrimaryButton("Update")
        cancel_btn = SecondaryButton("Cancel")

        button_layout = QHBoxLayout()
        button_layout.addStretch()
        button_layout.addWidget(cancel_btn)
        button_layout.addWidget(save_btn)

        dialog_layout = QVBoxLayout(dialog)
        dialog_layout.setContentsMargins(22, 20, 22, 18)
        dialog_layout.setSpacing(14)
        dialog_layout.addWidget(title_label)
        dialog_layout.addWidget(subtitle_label)
        dialog_layout.addWidget(name_input)
        dialog_layout.addLayout(button_layout)

        cancel_btn.clicked.connect(dialog.reject)

        def _on_save():
            name = name_input.text().strip()
            if not name:
                QMessageBox.warning(dialog, "Missing Info", "Group name is required.")
                return
            try:
                db.update_connection_group(group_id, name)
                def _finish_group_edit() -> None:
                    dialog.accept()
                    self.manager._save_tree_expansion_state()
                    self.manager.load_data()
                    self.manager._restore_tree_expansion_state()

                accept_with_loading(
                    dialog,
                    save_btn,
                    text="Updating",
                    on_complete=_finish_group_edit,
                    disable_widgets=[cancel_btn],
                )
            except Exception as e:
                QMessageBox.critical(self.manager, "Error", f"Failed to update group:\n{e}")

        save_btn.clicked.connect(_on_save)
        dialog.exec()

    def delete_connection_group(self, item):
        group_id = item.data(Qt.ItemDataRole.UserRole + 1)
        group_name = item.text()
        
        confirmed = ConfirmDialog.confirm(
            parent=self.manager,
            title="Delete Connection Group",
            message=f"Are you sure you want to delete the group '{group_name}'?\nThis will also delete ALL connections within this group.",
            confirm_text="Delete",
            cancel_text="Cancel",
            kind="danger",
        )
        if not confirmed:
            return

        try:
            db.delete_connection_group(group_id)
            self.manager._save_tree_expansion_state()
            self.manager.load_data()
            self.manager._restore_tree_expansion_state()
            ToastNotification.show_toast(self.manager, f"Group '{group_name}' deleted successfully!", kind="success")
        except Exception as e:
            QMessageBox.critical(self.manager, "Error", f"Failed to delete group:\n{e}")

    def _save_uds_pending_sources(self, new_conn_id, pending_sources):
        if not new_conn_id or not pending_sources:
            return
        types = None
        for src in pending_sources:
            code = (src.get("source_type") or "POSTGRES").upper()
            src_data = dict(src)
            if src_data.get("save_standalone") and not src_data.get("linked_connection_id"):
                try:
                    if types is None:
                        types = {t["code"].upper(): t["id"] for t in get_connection_types()}
                    target_code = "ORACLE_DB" if code == "ORACLE" else code
                    tid = types.get(target_code)
                    if tid:
                        groups = db.metadata.retrieval.get_groups_by_type(tid)
                        if groups:
                            standalone_id = db.add_connection(src_data, groups[0]["id"])
                            if standalone_id:
                                src_data["linked_connection_id"] = standalone_id
                except Exception as save_err:
                    print(f"Notice: could not save standalone connection: {save_err}")
            db.add_data_source(
                connection_id=new_conn_id,
                source_type=code,
                data=src_data,
            )

    def add_new_connection_flow(self):
        dialog = UnifiedConnectionDialog(self.manager)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            data = dialog.getData()
            group_id = data.get("connection_group_id")
            try:
                conn_name = data.get("name", "Connection")
                new_conn_id = db.add_connection(data, group_id)
                self._save_uds_pending_sources(new_conn_id, data.get("pending_sources"))
                self.manager._save_tree_expansion_state()
                self.manager.load_data()
                target_group_item = self._find_group_item(group_id)
                if target_group_item is not None:
                    self._add_expansion_prefixes(self._build_item_path(target_group_item))
                self.manager._restore_tree_expansion_state()
                self.manager.refresh_all_comboboxes()
                new_conn_item = self._find_item_by_node_id("CONNECTION", new_conn_id)
                self._scroll_to_tree_item(new_conn_item or target_group_item)
                ToastNotification.show_toast(
                    self.manager,
                    f"'{conn_name}' created successfully!",
                    kind="success",
                )
            except Exception as e:
                QMessageBox.critical(self.manager, "Error", f"Failed to save connection:\n{e}")


    def edit_connection_type(self, item):
        type_id = item.data(Qt.ItemDataRole.UserRole + 1)
        current_name = item.text()
        current_code = item.data(Qt.ItemDataRole.UserRole)

        dialog = QDialog(self.manager)
        dialog.setWindowTitle("Edit Connection Type")
        dialog.setWindowFlags(
            Qt.WindowType.Dialog | 
            Qt.WindowType.WindowTitleHint | 
            Qt.WindowType.WindowCloseButtonHint |
            Qt.WindowType.CustomizeWindowHint
        )

        dialog.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        dialog.setFixedSize(460, 260)
        dialog.setStyleSheet(self.manager._get_dialog_style())

        title_label = QLabel("Edit Connection Type")
        title_label.setObjectName("dialogTitle")
        subtitle_label = QLabel("Update the display name for this category.")
        subtitle_label.setObjectName("dialogSubtitle")
        
        name_input = QLineEdit()
        name_input.setText(current_name)
        name_input.setPlaceholderText("Display Name")
        
        code_input = QLineEdit()
        code_input.setText(current_code)
        code_input.setPlaceholderText("Type (e.g. SQLITE)")
        code_input.setReadOnly(True)
        code_input.setStyleSheet("background-color: #f0f0f0; color: #6b7280; border: 1px solid #d1d5db; border-radius: 6px; padding: 3px 8px;")

        save_btn = PrimaryButton("Update")
        cancel_btn = SecondaryButton("Cancel")

        button_layout = QHBoxLayout()
        button_layout.addStretch()
        button_layout.addWidget(cancel_btn)
        button_layout.addWidget(save_btn)

        form = QFormLayout()
        form.addRow("Name:", name_input)
        form.addRow("Type:", code_input)

        dialog_layout = QVBoxLayout(dialog)
        dialog_layout.setContentsMargins(22, 20, 22, 18)
        dialog_layout.setSpacing(14)
        dialog_layout.addWidget(title_label)
        dialog_layout.addWidget(subtitle_label)
        dialog_layout.addLayout(form)
        dialog_layout.addLayout(button_layout)

        cancel_btn.clicked.connect(dialog.reject)

        def _on_save():
            name = name_input.text().strip()
            code = code_input.text().strip().upper()
            if not name or not code:
                QMessageBox.warning(dialog, "Missing Info", "Both Name and Type are required.")
                return
            try:
                db.update_connection_type(type_id, name, code)
                def _finish_type_edit() -> None:
                    dialog.accept()
                    self.manager._save_tree_expansion_state()
                    self.manager.load_data()
                    self.manager._restore_tree_expansion_state()
                    ToastNotification.show_toast(self.manager, f"Type '{name}' updated successfully!", kind="success")

                accept_with_loading(
                    dialog,
                    save_btn,
                    text="Updating",
                    on_complete=_finish_type_edit,
                    disable_widgets=[cancel_btn],
                )
            except Exception as e:
                QMessageBox.critical(self.manager, "Error", f"Failed to update type:\n{e}")

        save_btn.clicked.connect(_on_save)
        dialog.exec()

    def delete_connection_type(self, item):
        type_id = item.data(Qt.ItemDataRole.UserRole + 1)
        type_name = item.text()
        
        confirmed = ConfirmDialog.confirm(
            parent=self.manager,
            title="Delete Connection Type",
            message=f"Are you sure you want to delete the type '{type_name}'?\nThis will also delete ALL groups and connections within this type.",
            confirm_text="Delete",
            cancel_text="Cancel",
            kind="danger",
        )
        if not confirmed:
            return

        try:
            db.delete_connection_type(type_id)
            self.manager._save_tree_expansion_state()
            self.manager.load_data()
            self.manager._restore_tree_expansion_state()
            ToastNotification.show_toast(self.manager, f"Type '{type_name}' deleted successfully!", kind="success")
        except Exception as e:
            QMessageBox.critical(self.manager, "Error", f"Failed to delete type:\n{e}")

    def add_postgres_connection(self, parent_item):
        connection_group_id = parent_item.data(Qt.ItemDataRole.UserRole + 1)
        type_item = parent_item.parent()
        type_id = type_item.data(Qt.ItemDataRole.UserRole + 1) if type_item else None
        
        dialog = PostgresConnectionDialog(self.manager, type_id=type_id, group_id=connection_group_id)
            
        if dialog.exec() == QDialog.DialogCode.Accepted:
            data = dialog.getData()
            try:
                conn_name = data.get("name", "Connection")
                new_conn_id = db.add_connection(data, connection_group_id)
                self._save_uds_pending_sources(new_conn_id, data.get("pending_sources"))
                self._reload_and_expand_group(parent_item, connection_id=new_conn_id)
                ToastNotification.show_toast(self.manager, f"'{conn_name}' created successfully!", kind="success")
            except Exception as e:
                QMessageBox.critical(self.manager, "Error", f"Failed to save PostgreSQL connection:\n{e}")

    def add_sqlite_connection(self, parent_item):
        connection_group_id = parent_item.data(Qt.ItemDataRole.UserRole + 1)
        type_item = parent_item.parent()
        type_id = type_item.data(Qt.ItemDataRole.UserRole + 1) if type_item else None
        
        dialog = SQLiteConnectionDialog(self.manager, type_id=type_id, group_id=connection_group_id)
            
        if dialog.exec() == QDialog.DialogCode.Accepted:
            data = dialog.getData()
            try:
                conn_name = data.get("name", "Connection")
                new_conn_id = db.add_connection(data, connection_group_id)
                self._save_uds_pending_sources(new_conn_id, data.get("pending_sources"))
                self._reload_and_expand_group(parent_item, connection_id=new_conn_id)
                ToastNotification.show_toast(self.manager, f"'{conn_name}' created successfully!", kind="success")
            except Exception as e:
                QMessageBox.critical(self.manager, "Error", f"Failed to save SQLite connection:\n{e}")

    def add_oracle_connection(self, parent_item):
        connection_group_id = parent_item.data(Qt.ItemDataRole.UserRole + 1)
        type_item = parent_item.parent()
        type_id = type_item.data(Qt.ItemDataRole.UserRole + 1) if type_item else None
        
        dialog = OracleConnectionDialog(self.manager, type_id=type_id, group_id=connection_group_id)
            
        if dialog.exec() == QDialog.DialogCode.Accepted:
            data = dialog.getData()
            try:
                conn_name = data.get("name", "Connection")
                new_conn_id = db.add_connection(data, connection_group_id)
                self._save_uds_pending_sources(new_conn_id, data.get("pending_sources"))
                self._reload_and_expand_group(parent_item, connection_id=new_conn_id)
                ToastNotification.show_toast(self.manager, f"'{conn_name}' created successfully!", kind="success")
            except Exception as e:
                QMessageBox.critical(self.manager, "Error", f"Failed to save Oracle connection:\n{e}")


    def add_uds_connection(self, parent_item):
        connection_group_id = parent_item.data(Qt.ItemDataRole.UserRole + 1)

        type_item = parent_item.parent()
        type_id = type_item.data(Qt.ItemDataRole.UserRole + 1) if type_item else None

        dialog = UDSConnectionDialog(
            self.manager,
            type_id=type_id,
            group_id=connection_group_id
        )

        if dialog.exec() == QDialog.DialogCode.Accepted:
            data = dialog.getData()

            new_conn_id = None
            try:
                conn_name = data.get("name", "Connection")
                new_conn_id = db.add_connection(data, connection_group_id)
                self._save_uds_pending_sources(new_conn_id, data.get("pending_sources"))
                self._reload_and_expand_group(parent_item, connection_id=new_conn_id)
                ToastNotification.show_toast(self.manager, f"'{conn_name}' created successfully!", kind="success")

            except Exception as error:
                if new_conn_id is not None:
                    try:
                        db.delete_connection(new_conn_id)
                    except Exception:
                        pass
                QMessageBox.critical(
                    self.manager,
                    "Error",
                    f"Failed to save UDP:\n{error}"
                )

    def edit_connection(self, item):
        conn_data = item.data(Qt.ItemDataRole.UserRole)
        group_item = item.parent()
        group_id = group_item.data(Qt.ItemDataRole.UserRole + 1) if group_item else None
        type_item = group_item.parent() if group_item else None
        type_id = type_item.data(Qt.ItemDataRole.UserRole + 1) if type_item else None

        if conn_data and conn_data.get("db_path"):
            dialog = SQLiteConnectionDialog(self.manager, conn_data=conn_data, type_id=type_id, group_id=group_id)
            if dialog.exec() == QDialog.DialogCode.Accepted and not getattr(dialog, "_was_updated", False):
                new_data = dialog.getData()
                try:
                    conn_name = new_data.get("name", "Connection")
                    db.update_connection(new_data)
                    self._refresh_after_connection_change(new_data, code="SQLITE", refresh_subtree=True)
                    ToastNotification.show_toast(self.manager, f"'{conn_name}' updated successfully!", kind="success")
                except Exception as e:
                    QMessageBox.critical(self.manager, "Error", f"Failed to update SQLite connection:\n{e}")

    def change_connection_password(self, item):
        conn_data = item.data(Qt.ItemDataRole.UserRole)
        if not conn_data:
            return

        conn_name = conn_data.get("name", "Connection")
        dialog = ChangePasswordDialog(self.manager, conn_name=conn_name)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            new_password = dialog.get_password()
            
            new_data = dict(conn_data)
            new_data["password"] = new_password
            
            try:
                db.update_connection(new_data)
                
                parent_item = item.parent()
                grandparent_item = parent_item.parent() if parent_item else None
                code = grandparent_item.data(Qt.ItemDataRole.UserRole) if grandparent_item else None
                
                if code in ('POSTGRES', 'UDP'):
                    db.invalidate_pool(new_data)
                elif code in ('ORACLE_FA', 'ORACLE_DB'):
                    db.invalidate_oracle_pool(new_data)
                    
                if (
                    hasattr(self.manager, "active_postgres_conn")
                    and self.manager.active_postgres_conn
                    and self.manager.active_postgres_conn.get("id") == new_data.get("id")
                ):
                    self.manager.active_postgres_conn = new_data
                
                item.setData(new_data, Qt.ItemDataRole.UserRole)
                ToastNotification.show_toast(self.manager, f"Password for '{conn_name}' updated!", kind="success")
                
            except Exception as e:
                QMessageBox.critical(self.manager, "Error", f"Failed to change password:\n{e}")

    def change_server_password(self, item):
        conn_data = item.data(Qt.ItemDataRole.UserRole)
        if not conn_data:
            return

        parent_item = item.parent()
        grandparent_item = parent_item.parent() if parent_item else None
        code = grandparent_item.data(Qt.ItemDataRole.UserRole) if grandparent_item else None
        
        if code not in ('POSTGRES'):
            QMessageBox.warning(self.manager, "Unsupported", "Changing the server password via this menu is only supported for PostgreSQL at this time.")
            return

        conn_name = conn_data.get("name", "Connection")
        dialog = ChangeServerPasswordDialog(self.manager, conn_name=conn_name)
        
        # Pre-fill current password if it exists in conn_data
        existing_pwd = conn_data.get("password", "")
        if existing_pwd is not None and existing_pwd != "":
            dialog.old_password_input.setText(str(existing_pwd))
            
        if dialog.exec() == QDialog.DialogCode.Accepted:
            old_pwd, new_pwd = dialog.get_passwords()
            if not new_pwd:
                QMessageBox.warning(self.manager, "Error", "New password cannot be empty.")
                return
                
            username = conn_data.get("user")
            if not username:
                QMessageBox.warning(self.manager, "Error", "No user configured for this connection.")
                return
                
            temp_conn_data = dict(conn_data)
            temp_conn_data["password"] = old_pwd

            self.manager.status.showMessage("Changing server password", 3000)

            try:
                import psycopg2
                from psycopg2 import sql as pgsql

                host = temp_conn_data.get("host") 
                port = temp_conn_data.get("port")
                database = temp_conn_data.get("database") 
                
                if not host:
                    QMessageBox.warning(self.manager, "Error", "No host configured for this connection.")
                    return
                if not port:
                    QMessageBox.warning(self.manager, "Error", "No port configured for this connection.")
                    return
                if not database:
                    QMessageBox.warning(self.manager, "Error", "No database configured for this connection.")
                    return

                try:
                    port = int(port)
                except (ValueError, TypeError):
                    QMessageBox.warning(self.manager, "Error", f"Invalid port number: {port}")
                    return

                def _change_pg_password():
                    conn = psycopg2.connect(
                        host=host,
                        port=port,
                        database=database,
                        user=username,
                        password=old_pwd,
                        connect_timeout=10,
                    )
                    try:
                        conn.autocommit = True
                        with conn.cursor() as cur:
                            query = pgsql.SQL("ALTER USER {} WITH PASSWORD %s").format(pgsql.Identifier(username))
                            cur.execute(query, (new_pwd,))
                    finally:
                        conn.close()
                    updated = dict(temp_conn_data)
                    updated["password"] = new_pwd
                    db.update_connection(updated)
                    db.invalidate_pool(updated)
                    return updated

                def _on_pw_changed(updated):
                    if (
                        hasattr(self.manager, "active_postgres_conn")
                        and self.manager.active_postgres_conn
                        and self.manager.active_postgres_conn.get("id") == updated.get("id")
                    ):
                        self.manager.active_postgres_conn = updated
                    item.setData(updated, Qt.ItemDataRole.UserRole)
                    ToastNotification.show_toast(
                        self.manager,
                        f"Server password for '{username}' successfully changed!",
                        kind="success",
                    )

                def _on_pw_error(err_str):
                    if "authentication failed" in err_str.lower():
                        QMessageBox.critical(
                            self.manager,
                            "Wrong Current Password",
                            f"The 'Current Password' you entered is incorrect.\n\n"
                            f"Please enter the password that is currently active on the "
                            f"PostgreSQL server for user '{username}'.",
                        )
                    else:
                        QMessageBox.critical(self.manager, "Error", f"Failed to change server password:\n{err_str}")

                ToastNotification.show_toast(self.manager, f"Updating password for '{username}'...", kind="info")
                run_task(
                    _change_pg_password,
                    on_success=_on_pw_changed,
                    on_error=_on_pw_error,
                    thread_pool=getattr(self.manager, "thread_pool", None),
                    parent=self.manager,
                )

            except Exception as e:
                QMessageBox.critical(self.manager, "Error", f"Failed to change server password:\n{e}")

    def edit_pg_connection(self, item):
        conn_data = item.data(Qt.ItemDataRole.UserRole)
        if not conn_data:
            return
            
        group_item = item.parent()
        group_id = group_item.data(Qt.ItemDataRole.UserRole + 1) if group_item else None
        type_item = group_item.parent() if group_item else None
        type_id = type_item.data(Qt.ItemDataRole.UserRole + 1) if type_item else None
            
        dialog = PostgresConnectionDialog(self.manager, conn_data=conn_data, is_editing=True, type_id=type_id, group_id=group_id)
        dialog.name_input.setText(conn_data.get("name", ""))
        dialog.short_name_input.setText(conn_data.get("short_name", ""))
        dialog.host_input.setText(conn_data.get("host", ""))
        dialog.port_input.setText(str(conn_data.get("port", "")))
        dialog.db_input.setText(conn_data.get("database", ""))
        dialog.user_input.setText(conn_data.get("user", ""))
        orig_pwd = str(conn_data.get("password", "") or "")
        dialog.password_input.setText(orig_pwd)
        dialog.set_original_password(orig_pwd)
        if dialog.exec() == QDialog.DialogCode.Accepted and not getattr(dialog, "_was_updated", False):
            new_data = dialog.getData()
            new_data["id"] = conn_data.get("id")
            if str(new_data.get("password", "") or "") != orig_pwd:
                QMessageBox.warning(
                    self.manager,
                    "Reset Password",
                    "Password cannot be changed directly from Edit Connection.\n"
                    "Please use 'Change Password' to reset or change your password."
                )
                return
            new_data["password"] = orig_pwd
            try:
                conn_name = new_data.get("name", "Connection")
                db.update_connection(new_data)
                self._refresh_after_connection_change(new_data, code="POSTGRES", refresh_subtree=True)
                ToastNotification.show_toast(self.manager, f"'{conn_name}' updated successfully!", kind="success")
            except Exception as e:
                QMessageBox.critical(self.manager, "Error", f"Failed to update PostgreSQL connection:\n{e}")

    def edit_oracle_connection(self, item):
        conn_data = item.data(Qt.ItemDataRole.UserRole)
        if not conn_data:
            return

        group_item = item.parent()
        group_id = group_item.data(Qt.ItemDataRole.UserRole + 1) if group_item else None
        type_item = group_item.parent() if group_item else None
        type_id = type_item.data(Qt.ItemDataRole.UserRole + 1) if type_item else None

        orig_pwd = str(conn_data.get("password", "") or "")
        dialog = OracleConnectionDialog(self.manager, is_editing=True, type_id=type_id, group_id=group_id)
        dialog.populate_from_conn_data(conn_data)
        dialog.set_original_password(orig_pwd)
        if dialog.exec() == QDialog.DialogCode.Accepted and not getattr(dialog, "_was_updated", False):
            new_data = dialog.getData()
            new_data["id"] = conn_data.get("id")
            if str(new_data.get("password", "") or "") != orig_pwd:
                QMessageBox.warning(
                    self.manager,
                    "Reset Password",
                    "Password cannot be changed directly from Edit Connection.\n"
                    "Please use 'Change Password' to reset or change your password."
                )
                return
            new_data["password"] = orig_pwd
            try:
                conn_name = new_data.get("name", "Connection")
                db.update_connection(new_data)
                self._refresh_after_connection_change(new_data, code="ORACLE", refresh_subtree=True)
                ToastNotification.show_toast(self.manager, f"'{conn_name}' updated successfully!", kind="success")
            except Exception as e:
                QMessageBox.critical(self.manager, "Error", f"Failed to update Oracle connection:\n{e}")



    def add_servicenow_connection(self, parent_item):
        connection_group_id = parent_item.data(Qt.ItemDataRole.UserRole + 1)
        type_item = parent_item.parent()
        type_id = type_item.data(Qt.ItemDataRole.UserRole + 1) if type_item else None
        
        dialog = ServiceNowConnectionDialog(self.manager, type_id=type_id, group_id=connection_group_id)

        if dialog.exec() == QDialog.DialogCode.Accepted:
            data = dialog.getData()
            try:
                conn_name = data.get("name", "Connection")
                new_conn_id = db.add_connection(data, connection_group_id)
                self._save_uds_pending_sources(new_conn_id, data.get("pending_sources"))
                self._reload_and_expand_group(parent_item, connection_id=new_conn_id)
                ToastNotification.show_toast(self.manager, f"'{conn_name}' created successfully!", kind="success")
            except Exception as e:
                QMessageBox.critical(self.manager, "Error", f"Failed to save ServiceNow connection:\n{e}")

    def add_salesforce_connection(self, parent_item):
        connection_group_id = parent_item.data(Qt.ItemDataRole.UserRole + 1)
        type_item = parent_item.parent()
        type_id = type_item.data(Qt.ItemDataRole.UserRole + 1) if type_item else None

        from dialogs.connections.factory import SalesforceConnectionDialog
        dialog = SalesforceConnectionDialog(self.manager, type_id=type_id, group_id=connection_group_id)

        if dialog.exec() == QDialog.DialogCode.Accepted:
            data = dialog.getData()
            try:
                conn_name = data.get("name", "Connection")
                new_conn_id = db.add_connection(data, connection_group_id)
                self._save_uds_pending_sources(new_conn_id, data.get("pending_sources"))
                self._reload_and_expand_group(parent_item, connection_id=new_conn_id)
                ToastNotification.show_toast(self.manager, f"'{conn_name}' created successfully!", kind="success")
            except Exception as e:
                QMessageBox.critical(self.manager, "Error", f"Failed to save Salesforce connection:\n{e}")

   
    def edit_uds_connection(self, item):
        conn_data = item.data(Qt.ItemDataRole.UserRole)

        if not conn_data:
            return

        group_item = item.parent()
        group_id = (
            group_item.data(Qt.ItemDataRole.UserRole + 1)
            if group_item else None
        )

        type_item = group_item.parent() if group_item else None
        type_id = (
            type_item.data(Qt.ItemDataRole.UserRole + 1)
            if type_item else None
        )

        conn_id = conn_data.get("id")
        if conn_id:
            conn_data = dict(conn_data)
            conn_data["usf_data_sources"] = db.get_data_sources_by_connection(conn_id)

        dialog = UDSConnectionDialog(
            self.manager,
            conn_data=conn_data,
            is_editing=True,
            type_id=type_id,
            group_id=group_id
        )

        if dialog.exec() == QDialog.DialogCode.Accepted:
            new_data = dialog.getData()
            new_data["id"] = conn_id
            try:
                conn_name = new_data.get("name", "Connection")
                db.update_connection(new_data)

                existing_sources = db.get_data_sources_by_connection(conn_id) if conn_id else []
                existing_by_id = {s["id"]: s for s in existing_sources if s.get("id")}
                pending_sources = new_data.get("pending_sources") or []
                kept_ids = {src.get("id") for src in pending_sources if src.get("id") in existing_by_id}
                for old_id in existing_by_id:
                    if old_id not in kept_ids:
                        db.delete_data_source(old_id)
                for src in pending_sources:
                    src_id = src.get("id")
                    if src_id and src_id in existing_by_id:
                        db.update_data_source(src_id, src)
                    elif conn_id:
                        db.add_data_source(
                            connection_id=conn_id,
                            source_type=(src.get("source_type") or "POSTGRES").upper(),
                            data=src,
                        )

                self._refresh_after_connection_change(new_data, code="UDP", refresh_subtree=True)
                ToastNotification.show_toast(self.manager, f"'{conn_name}' updated successfully!", kind="success")

            except Exception as e:
                QMessageBox.critical(
                    self.manager,
                    "Error",
                    f"Failed to update UDP:\n{e}"
                )

    def edit_servicenow_connection(self, item):
        conn_data = item.data(Qt.ItemDataRole.UserRole)
        if not conn_data:
            return

        group_item = item.parent()
        group_id = group_item.data(Qt.ItemDataRole.UserRole + 1) if group_item else None
        type_item = group_item.parent() if group_item else None
        type_id = type_item.data(Qt.ItemDataRole.UserRole + 1) if type_item else None

        dialog = ServiceNowConnectionDialog(self.manager, conn_data=conn_data, type_id=type_id, group_id=group_id)
        orig_pwd = str(conn_data.get("password", "") or "")
        dialog.set_original_password(orig_pwd)
        if dialog.exec() == QDialog.DialogCode.Accepted and not getattr(dialog, "_was_updated", False):
            new_data = dialog.getData()
            try:
                conn_name = new_data.get("name", "Connection")
                db.update_connection(new_data)
                self._refresh_after_connection_change(new_data, code="SERVICENOW", refresh_subtree=True)
                ToastNotification.show_toast(self.manager, f"'{conn_name}' updated successfully!", kind="success")
            except Exception as e:
                QMessageBox.critical(self.manager, "Error", f"Failed to update ServiceNow connection:\n{e}")

    def edit_salesforce_connection(self, item):
        conn_data = item.data(Qt.ItemDataRole.UserRole)
        if not conn_data:
            return

        group_item = item.parent()
        group_id = group_item.data(Qt.ItemDataRole.UserRole + 1) if group_item else None
        type_item = group_item.parent() if group_item else None
        type_id = type_item.data(Qt.ItemDataRole.UserRole + 1) if type_item else None

        from dialogs.connections.factory import SalesforceConnectionDialog
        dialog = SalesforceConnectionDialog(self.manager, conn_data=conn_data, type_id=type_id, group_id=group_id)
        orig_pwd = str(conn_data.get("password", "") or "")
        dialog.set_original_password(orig_pwd)
        if dialog.exec() == QDialog.DialogCode.Accepted and not getattr(dialog, "_was_updated", False):
            new_data = dialog.getData()
            try:
                conn_name = new_data.get("name", "Connection")
                db.update_connection(new_data)
                self._refresh_after_connection_change(new_data, code="SALESFORCE", refresh_subtree=True)
                ToastNotification.show_toast(self.manager, f"'{conn_name}' updated successfully!", kind="success")
            except Exception as e:
                QMessageBox.critical(self.manager, "Error", f"Failed to update Salesforce connection:\n{e}")

    def add_csv_connection(self, parent_item):
        connection_group_id = parent_item.data(Qt.ItemDataRole.UserRole + 1)
        type_item = parent_item.parent()
        type_id = type_item.data(Qt.ItemDataRole.UserRole + 1) if type_item else None
        
        dialog = CSVConnectionDialog(self.manager, type_id=type_id, group_id=connection_group_id)

        if dialog.exec() == QDialog.DialogCode.Accepted:
            data = dialog.getData()
            try:
                conn_name = data.get("name", "Connection")
                new_conn_id = db.add_connection(data, connection_group_id)
                self._save_uds_pending_sources(new_conn_id, data.get("pending_sources"))
                self._reload_and_expand_group(parent_item, connection_id=new_conn_id)
                ToastNotification.show_toast(self.manager, f"'{conn_name}' created successfully!", kind="success")
            except Exception as e:
                QMessageBox.critical(self.manager, "Error", f"Failed to save CSV connection:\n{e}")

    def edit_csv_connection(self, item):
        conn_data = item.data(Qt.ItemDataRole.UserRole)

        if not conn_data or not conn_data.get("db_path"):
            QMessageBox.warning(self.manager, "Invalid", "This is not a CSV connection.")
            return

        group_item = item.parent()
        group_id = group_item.data(Qt.ItemDataRole.UserRole + 1) if group_item else None
        type_item = group_item.parent() if group_item else None
        type_id = type_item.data(Qt.ItemDataRole.UserRole + 1) if type_item else None

        dialog = CSVConnectionDialog(self.manager, conn_data=conn_data, type_id=type_id, group_id=group_id)

        if dialog.exec() == QDialog.DialogCode.Accepted and not getattr(dialog, "_was_updated", False):
            new_data = dialog.getData()
            try:
                conn_name = new_data.get("name", "Connection")
                db.update_connection(new_data)
                self._refresh_after_connection_change(new_data, code="CSV", refresh_subtree=True)
                ToastNotification.show_toast(self.manager, f"'{conn_name}' updated successfully!", kind="success")
            except Exception as e:
                QMessageBox.critical(self.manager, "Error", f"Failed to update CSV connection:\n{e}")

    def add_excel_connection(self, parent_item):
        connection_group_id = parent_item.data(Qt.ItemDataRole.UserRole + 1)
        type_item = parent_item.parent()
        type_id = type_item.data(Qt.ItemDataRole.UserRole + 1) if type_item else None

        dialog = ExcelConnectionDialog(self.manager, type_id=type_id, group_id=connection_group_id)

        if dialog.exec() == QDialog.DialogCode.Accepted:
            data = dialog.getData()
            try:
                conn_name = data.get("name", "Connection")
                new_conn_id = db.add_connection(data, connection_group_id)
                self._reload_and_expand_group(parent_item, connection_id=new_conn_id)
                ToastNotification.show_toast(self.manager, f"'{conn_name}' created successfully!", kind="success")
            except Exception as e:
                QMessageBox.critical(self.manager, "Error", f"Failed to save Excel connection:\n{e}")

    def edit_excel_connection(self, item):
        conn_data = item.data(Qt.ItemDataRole.UserRole)

        if not conn_data or not (conn_data.get("db_path") or conn_data.get("file_path")):
            QMessageBox.warning(self.manager, "Invalid", "This is not an Excel connection.")
            return

        group_item = item.parent()
        group_id = group_item.data(Qt.ItemDataRole.UserRole + 1) if group_item else None
        type_item = group_item.parent() if group_item else None
        type_id = type_item.data(Qt.ItemDataRole.UserRole + 1) if type_item else None

        dialog = ExcelConnectionDialog(self.manager, conn_data=conn_data, is_editing=True, type_id=type_id, group_id=group_id)

        if dialog.exec() == QDialog.DialogCode.Accepted and not getattr(dialog, "_was_updated", False):
            new_data = dialog.getData()
            try:
                conn_name = new_data.get("name", "Connection")
                db.update_connection(new_data)
                self._refresh_after_connection_change(new_data, code="EXCEL", refresh_subtree=True)
                ToastNotification.show_toast(self.manager, f"'{conn_name}' updated successfully!", kind="success")
            except Exception as e:
                QMessageBox.critical(self.manager, "Error", f"Failed to update Excel connection:\n{e}")
    
    
    
                
    