# dialogs/connections/uds_dialog.py
"""Unified Data Source workspace connection dialog (single split-pane layout)."""

from __future__ import annotations

import json
import os
from typing import Any
from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

import db
from db.connectors import (
    get_connector,
    get_connector_icon_path,
    get_connector_short_label,
    is_oracle,
    normalize_connector_code,
)
from dialogs.connections.uds_source_dialog import UDSSourceDialog, _SavedConnItemDelegate
from ui.components import ConfirmDialog, PrimaryButton, SecondaryButton, accept_with_loading
from ui.icons import get_icon


def _format_source_mode(src: dict[str, Any]) -> str:
    stype = normalize_connector_code(src.get("source_type") or "POSTGRES")
    spec = get_connector(stype)
    if spec and spec.is_file_based:
        return "Local File"
    if (is_oracle(stype) or stype in ("SERVICENOW", "SALESFORCE")) and (src.get("sync_mode") or "live").lower() == "cached":
        return "Cached"
    return "Live"


def _format_source_subtitle(source: dict[str, Any]) -> str:
    source_type_label = (source.get("source_type") or "POSTGRES").title()
    group_name = str(source.get("group_name") or "").strip()
    sync_label = _format_source_mode(source)
    if group_name:
        return f"{source_type_label} · {group_name} · {sync_label}"
    return f"{source_type_label} · {sync_label}"


def _format_connection_detail(connection: dict[str, Any]) -> str:
    db_path = str(connection.get("db_path") or connection.get("file_path") or "").strip()
    if db_path:
        return os.path.basename(db_path)
    instance_url = str(connection.get("instance_url") or "").strip()
    if instance_url:
        return instance_url.replace("https://", "").replace("http://", "").rstrip("/")
    dsn = str(connection.get("dsn") or "").strip()
    if dsn:
        return dsn
    host = str(connection.get("host") or "").strip()
    port = connection.get("port")
    database = str(connection.get("database") or "").strip()
    if host:
        endpoint = f"{host}:{port}" if port else host
        return f"{endpoint}/{database}" if database else endpoint
    return database


class UDSConnectionDialog(QDialog):
    """Single split-pane dialog for creating or editing a Unified Data Source workspace."""

    def __init__(
        self,
        parent: QWidget | None = None,
        conn_data: dict[str, Any] | None = None,
        is_editing: bool = False,
        type_id: int | None = None,
        group_id: int | None = None,
    ) -> None:
        super().__init__(parent)
        self.conn_data = dict(conn_data) if conn_data else {}
        self.is_editing = is_editing or bool(conn_data)
        self.type_id = type_id
        self.group_id = group_id
        self._short_edited = False
        self._pending_sources: list[dict[str, Any]] = list(self.conn_data.get("usf_data_sources") or [])
        self._editing_row: int | None = None
        self._initial_snapshot: tuple[str, str, str] | None = None
        self._import_items: list[tuple[QListWidgetItem, dict[str, Any], str]] = []

        self.setWindowTitle("Edit UDP" if self.is_editing else "New UDP")
        self.setMinimumSize(880, 540)
        self.resize(960, 580)
        self.setWindowFlags(
            Qt.WindowType.Dialog
            | Qt.WindowType.WindowTitleHint
            | Qt.WindowType.WindowCloseButtonHint
            | Qt.WindowType.CustomizeWindowHint
        )
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)

        self._build_ui()
        self._apply_styles()
        if self.is_editing:
            self._load_existing()
        else:
            self._show_empty_editor()

    def _apply_styles(self) -> None:
        self.setStyleSheet("""
            QDialog { background-color: #f6f8fb; }
            QLabel#dialogTitle { font-size: 16px; font-weight: 400; color: #111827; }
            QLabel#dialogSubtitle { font-size: 9pt; color: #6b7280; }
            QLabel#sectionTitle { font-size: 10pt; font-weight: 400; color: #111827; }
            QLabel#editorBanner { font-size: 9.5pt; font-weight: 400; color: #4b5563; }
            QLabel#fieldLabel { font-size: 9pt; color: #374151; }
            QFrame#sectionCard {
                background-color: #ffffff;
                border: 1px solid #e5e7eb;
                border-radius: 8px;
            }
            QFrame#importDrawer {
                background-color: #f9fafb;
                border: 1px solid #d1d5db;
                border-radius: 6px;
            }
            QLineEdit {
                min-height: 24px;
                border: 1px solid #d1d5db;
                border-radius: 5px;
                padding: 2px 8px;
                background-color: #ffffff;
                color: #111827;
                font-size: 9pt;
            }
            QLineEdit:focus {
                border: 1px solid #0078d4;
            }
            QComboBox QAbstractItemView {
                background-color: #ffffff;
                color: #111827;
                border: 1px solid #d1d5db;
                selection-background-color: #eff6ff;
                selection-color: #1d4ed8;
                outline: none;
            }
            QListWidget#importList {
                background-color: #ffffff;
                border: 1px solid #e5e7eb;
                border-radius: 6px;
                outline: none;
                font-size: 9pt;
                color: #111827;
            }
            QListWidget#udsSourcesList {
                border: 1px solid #e5e7eb;
                border-radius: 6px;
                background-color: #ffffff;
                outline: none;
            }
            QListWidget#udsSourcesList::item {
                padding: 2px 4px;
                border-bottom: 1px solid #f3f4f6;
            }
            QListWidget#udsSourcesList::item:selected {
                background-color: #eff6ff;
                color: #1d4ed8;
            }
            QPushButton#compactActionBtn {
                padding: 0 12px;
                font-size: 9pt;
                font-weight: 400;
                border-radius: 4px;
                border: 1px solid #c4c9d4;
                background-color: #ffffff;
                color: #1f2937;
            }
            QPushButton#compactActionBtn:hover {
                background-color: #f4f7fb;
                border-color: #b8c2cf;
            }
            QPushButton#compactActionBtn:pressed {
                background-color: #e9eef5;
            }
            QPushButton#compactActionBtn:checked {
                background-color: #eff6ff;
                border-color: #0078d4;
                color: #0078d4;
            }
            QPushButton#compactPrimaryBtn {
                padding: 0 12px;
                font-size: 9pt;
                font-weight: 400;
                border-radius: 4px;
                border: 1px solid #006cbe;
                background-color: #0078d4;
                color: #ffffff;
            }
            QPushButton#compactPrimaryBtn:hover {
                background-color: #006cbe;
                border-color: #005a9e;
            }
            QPushButton#compactPrimaryBtn:pressed {
                background-color: #005a9e;
            }
            QSplitter::handle {
                background-color: transparent;
            }
        """)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 10, 14, 10)
        root.setSpacing(8)

        ws_card = QFrame()
        ws_card.setObjectName("sectionCard")
        ws_row = QHBoxLayout(ws_card)
        ws_row.setContentsMargins(12, 6, 12, 6)
        ws_row.setSpacing(10)

        lbl_name = QLabel("Connection Name:")
        lbl_name.setObjectName("fieldLabel")
        self.name_input = QLineEdit()
        self.name_input.setPlaceholderText("e.g. Analytics UDS")
        self.name_input.textChanged.connect(self._on_name_changed)

        lbl_short = QLabel("Short Name:")
        lbl_short.setObjectName("fieldLabel")
        self.short_name_input = QLineEdit()
        self.short_name_input.setPlaceholderText("e.g. analytics_hub")
        self.short_name_input.textEdited.connect(self._on_short_edited)
        self.short_name_input.textChanged.connect(self._update_save_button)

        ws_row.addWidget(lbl_name)
        ws_row.addWidget(self.name_input, 2)
        ws_row.addWidget(lbl_short)
        ws_row.addWidget(self.short_name_input, 1)
        root.addWidget(ws_card)

        # Split-Pane: Left (Sources List + Select Existing) | Right (Inline Source Editor)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setHandleWidth(4)

        # ---------------- Left Pane ----------------
        left_card = QFrame()
        left_card.setObjectName("sectionCard")
        left_card.setMinimumWidth(330)
        left_layout = QVBoxLayout(left_card)
        left_layout.setContentsMargins(10, 10, 10, 10)
        left_layout.setSpacing(8)

        self.sources_count_lbl = QLabel("Data Sources (0)")
        self.sources_count_lbl.setObjectName("sectionTitle")
        left_layout.addWidget(self.sources_count_lbl)

        left_btns = QHBoxLayout()
        left_btns.setSpacing(6)
        self.btn_add_source = QPushButton("Add")
        self.btn_add_source.setObjectName("compactPrimaryBtn")
        self.btn_add_source.setIcon(get_icon("mdi.plus", color="#ffffff"))
        self.btn_add_source.setIconSize(QSize(14, 14))
        self.btn_add_source.setFixedHeight(28)
        self.btn_add_source.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_add_source.clicked.connect(self._start_new_source)

        self.btn_import_toggle = QPushButton("Select Existing")
        self.btn_import_toggle.setObjectName("compactActionBtn")
        self.btn_import_toggle.setIcon(get_icon("mdi.database-import-outline", color="#374151"))
        self.btn_import_toggle.setIconSize(QSize(14, 14))
        self.btn_import_toggle.setFixedHeight(28)
        self.btn_import_toggle.setCheckable(True)
        self.btn_import_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_import_toggle.setToolTip("Select from existing saved connections")
        self.btn_import_toggle.clicked.connect(self._toggle_import_drawer)

        left_btns.addWidget(self.btn_add_source, 1)
        left_btns.addWidget(self.btn_import_toggle, 1)
        left_layout.addLayout(left_btns)

        # Left Stack: Page 0 = Sources List | Page 1 = Select Existing Connections
        self.left_stack = QStackedWidget()

        sources_page = QWidget()
        sources_page.setObjectName("udsSourcesPage")
        sources_page.setStyleSheet("QWidget#udsSourcesPage { background: transparent; }")
        sources_page_layout = QVBoxLayout(sources_page)
        sources_page_layout.setContentsMargins(0, 0, 0, 0)
        sources_page_layout.setSpacing(6)

        self.sources_list = QListWidget()
        self.sources_list.setObjectName("udsSourcesList")
        self.sources_list.setIconSize(QSize(18, 18))
        self.sources_list.currentRowChanged.connect(self._on_source_row_selected)
        sources_page_layout.addWidget(self.sources_list, 1)

        self.empty_hint = QLabel("No sources yet. Use '+ Add' or 'Select Existing' above.")
        self.empty_hint.setWordWrap(True)
        self.empty_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_hint.setStyleSheet("QLabel { color: #6b7280; font-size: 8.5pt; padding: 4px 0; }")
        sources_page_layout.addWidget(self.empty_hint)
        self.left_stack.addWidget(sources_page)

        # Page 1: Select Existing Connections (full left-pane height, Type -> Group -> Connection)
        import_page = QWidget()
        import_page.setObjectName("udsImportPage")
        import_page.setStyleSheet("#udsImportPage { background-color: #ffffff; }")
        drawer_layout = QVBoxLayout(import_page)
        drawer_layout.setContentsMargins(0, 0, 0, 0)
        drawer_layout.setSpacing(6)

        drawer_header = QHBoxLayout()
        drawer_header.setContentsMargins(0, 0, 0, 0)
        drawer_header.setSpacing(6)
        drawer_title = QLabel("Select Existing Connections")
        drawer_title.setStyleSheet("QLabel { font-size: 8.5pt; font-weight: 400; color: #1f2937; }")
        drawer_header.addWidget(drawer_title)
        drawer_header.addStretch(1)

        self.import_selected_lbl = QLabel("0 selected")
        self.import_selected_lbl.setStyleSheet(
            "QLabel { font-size: 8pt; font-weight: 400; color: #0284c7;"
            " background-color: #eff6ff; border: 1px solid #bfdbfe;"
            " border-radius: 4px; padding: 1px 6px; }"
        )
        drawer_header.addWidget(self.import_selected_lbl)
        drawer_layout.addLayout(drawer_header)

        self.import_search = QLineEdit()
        self.import_search.setPlaceholderText("Filter by name, group, or type...")
        self.import_search.setStyleSheet("QLineEdit { min-height: 26px; font-size: 8.5pt; }")
        self.import_search.textChanged.connect(self._filter_import_list)
        drawer_layout.addWidget(self.import_search)

        self.import_list = QListWidget()
        self.import_list.setObjectName("importList")
        self.import_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.import_list.setMouseTracking(True)
        self.import_list.setUniformItemSizes(True)
        self.import_list.setItemDelegate(_SavedConnItemDelegate(self.import_list, checkable=True))
        self.import_list.itemClicked.connect(self._on_import_item_clicked)
        drawer_layout.addWidget(self.import_list, 1)

        drawer_btns = QHBoxLayout()
        drawer_btns.setSpacing(6)
        btn_cancel_import = QPushButton("Cancel")
        btn_cancel_import.setObjectName("compactActionBtn")
        btn_cancel_import.setFixedHeight(28)
        btn_cancel_import.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_cancel_import.clicked.connect(lambda: self._toggle_import_drawer(False))
        self.btn_apply_import = QPushButton("Apply (0)")
        self.btn_apply_import.setObjectName("compactPrimaryBtn")
        self.btn_apply_import.setFixedHeight(28)
        self.btn_apply_import.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_apply_import.clicked.connect(self._apply_quick_import)
        drawer_btns.addWidget(btn_cancel_import, 1)
        drawer_btns.addWidget(self.btn_apply_import, 1)
        drawer_layout.addLayout(drawer_btns)
        self.left_stack.addWidget(import_page)

        left_layout.addWidget(self.left_stack, 1)
        splitter.addWidget(left_card)

        # ---------------- Right Pane (Embedded Source Editor) ----------------
        right_card = QFrame()
        right_card.setObjectName("sectionCard")
        right_layout = QVBoxLayout(right_card)
        right_layout.setContentsMargins(12, 12, 12, 12)
        right_layout.setSpacing(6)

        self.editor_banner = QLabel("Data Source Configuration")
        self.editor_banner.setObjectName("editorBanner")
        right_layout.addWidget(self.editor_banner)

        self.right_stack = QStackedWidget()

        empty_editor = QWidget()
        empty_layout = QVBoxLayout(empty_editor)
        empty_lbl = QLabel("Select a source on the left, or click '+ Add' / 'Select Existing' to add one.")
        empty_lbl.setWordWrap(True)
        empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_lbl.setStyleSheet("QLabel { color: #6b7280; font-size: 9.5pt; }")
        empty_layout.addWidget(empty_lbl)
        self.right_stack.addWidget(empty_editor)

        self.source_editor = UDSSourceDialog(
            self,
            existing_sources=self._pending_sources,
            embedded=True,
        )
        self.source_editor.source_submitted.connect(self._on_source_submitted)
        self.source_editor.live_meta_changed.connect(self._on_live_meta_changed)
        self.right_stack.addWidget(self.source_editor)
        right_layout.addWidget(self.right_stack, 1)

        splitter.addWidget(right_card)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([340, 600])
        root.addWidget(splitter, 1)

        # Main Dialog Footer
        footer = QHBoxLayout()
        footer.setContentsMargins(0, 2, 0, 0)
        footer.setSpacing(8)
        footer_hint = QLabel("Changes are saved when you click Save / Update.")
        footer_hint.setStyleSheet("QLabel { color: #6b7280; font-size: 8.5pt; }")
        footer.addWidget(footer_hint)
        footer.addStretch()

        self.cancel_btn = SecondaryButton("Cancel")
        self.cancel_btn.setFixedHeight(28)
        self.cancel_btn.clicked.connect(self.reject)
        footer.addWidget(self.cancel_btn)

        self.save_btn = PrimaryButton("Update" if self.is_editing else "Save Connection")
        self.save_btn.setFixedHeight(28)
        self.save_btn.clicked.connect(self._on_save)
        footer.addWidget(self.save_btn)
        root.addLayout(footer)

        self._refresh_sources_list()

    def _current_snapshot(self) -> tuple[str, str, str]:
        return (
            self.name_input.text().strip(),
            self.short_name_input.text().strip(),
            json.dumps(self._pending_sources, sort_keys=True, default=str),
        )

    def _update_save_button(self) -> None:
        if self.is_editing and self._initial_snapshot is not None:
            # Allow saving if workspace/sources changed OR an active source is selected in editor
            self.save_btn.setEnabled(
                self._current_snapshot() != self._initial_snapshot or self._editing_row is not None
            )

    def _on_name_changed(self, text: str) -> None:
        if not self._short_edited:
            self.short_name_input.setText(db.sanitize_sql_alias(text) if text.strip() else "")
        self._update_save_button()

    def _on_short_edited(self, _text: str) -> None:
        self._short_edited = True

    def _load_existing(self) -> None:
        self.name_input.setText(self.conn_data.get("name") or "")
        short = self.conn_data.get("short_name") or ""
        if short:
            self._short_edited = True
            self.short_name_input.setText(short)
        self._refresh_sources_list()
        if self._pending_sources:
            self.sources_list.setCurrentRow(0)
            self._on_source_row_selected(0)
        else:
            self._show_empty_editor()
        self._initial_snapshot = self._current_snapshot()
        self._update_save_button()

    def _refresh_sources_list(self, select_row: int | None = None) -> None:
        self.sources_list.blockSignals(True)
        self.sources_list.clear()
        for row_idx, src in enumerate(self._pending_sources):
            dname = src.get("display_name") or src.get("name") or "Untitled Source"
            alias_raw = src.get("alias") or src.get("short_name") or ""
            alias = db.sanitize_sql_alias(alias_raw) if alias_raw else "—"
            stype = (src.get("source_type") or "POSTGRES").upper()
            subtitle = _format_source_subtitle(src)

            item = QListWidgetItem()
            item.setToolTip(f"{dname} ({alias}) — {subtitle}")

            row_widget = QWidget()
            row_widget.setObjectName("udsSourceRow")
            row_widget.setStyleSheet("QWidget#udsSourceRow { background: transparent; }")
            row_layout = QHBoxLayout(row_widget)
            row_layout.setContentsMargins(6, 5, 4, 5)
            row_layout.setSpacing(8)

            icon_lbl = QLabel()
            icon_lbl.setObjectName("udsSourceIcon")
            icon_lbl.setFixedSize(20, 20)
            icon_rel = get_connector_icon_path(stype)
            if icon_rel:
                icon_path = db.resource_path(icon_rel)
                if os.path.exists(icon_path):
                    icon_lbl.setPixmap(QIcon(icon_path).pixmap(18, 18))
            row_layout.addWidget(icon_lbl)

            text_col = QVBoxLayout()
            text_col.setContentsMargins(0, 0, 0, 0)
            text_col.setSpacing(1)
            title_lbl = QLabel(f"{dname} <span style='color:#6b7280;'>({alias})</span>")
            title_lbl.setObjectName("udsSourceTitle")
            title_lbl.setStyleSheet("QLabel { font-size: 9pt; color: #111827; }")
            sub_lbl = QLabel(subtitle)
            sub_lbl.setObjectName("udsSourceSubtitle")
            sub_lbl.setStyleSheet("QLabel { font-size: 8pt; color: #6b7280; }")
            text_col.addWidget(title_lbl)
            text_col.addWidget(sub_lbl)
            row_layout.addLayout(text_col, 1)

            remove_btn = QPushButton()
            remove_btn.setIcon(get_icon("mdi.close", color="#9ca3af"))
            remove_btn.setIconSize(QSize(14, 14))
            remove_btn.setFixedSize(22, 22)
            remove_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            remove_btn.setToolTip(f"Remove '{dname}'")
            remove_btn.setStyleSheet(
                "QPushButton { border: none; background: transparent; border-radius: 4px; }"
                "QPushButton:hover { background: #fee2e2; }"
            )
            remove_btn.clicked.connect(lambda _checked=False, r=row_idx: self._on_remove_source_at(r))
            row_layout.addWidget(remove_btn)

            row_widget.setMinimumHeight(46)
            item.setSizeHint(QSize(row_widget.sizeHint().width(), max(48, row_widget.sizeHint().height() + 4)))
            self.sources_list.addItem(item)
            self.sources_list.setItemWidget(item, row_widget)

        if select_row is not None and 0 <= select_row < len(self._pending_sources):
            self.sources_list.setCurrentRow(select_row)
        self.sources_list.blockSignals(False)

        count = len(self._pending_sources)
        self.sources_count_lbl.setText(f"Data Sources ({count})")
        self.empty_hint.setVisible(count == 0)
        self._update_save_button()

    def _update_action_buttons(self) -> None:
        pass

    def _show_empty_editor(self) -> None:
        self._editing_row = None
        self.editor_banner.setText("Data Source Configuration")
        self.right_stack.setCurrentIndex(0)
        self._update_save_button()

    def _save_current_editor_to_pending(self) -> None:
        """Captures current right-pane inputs into the active _pending_sources item without blocking."""
        if self._editing_row is None or not (0 <= self._editing_row < len(self._pending_sources)):
            return
        payload = self.source_editor.getData()
        existing_id = self._pending_sources[self._editing_row].get("id")
        if existing_id:
            payload["id"] = existing_id
        self._pending_sources[self._editing_row] = payload

    def _start_new_source(self) -> None:
        self.btn_import_toggle.setChecked(False)
        self.left_stack.setCurrentIndex(0)
        self._save_current_editor_to_pending()
        new_src = {
            "display_name": "",
            "name": "",
            "alias": "",
            "short_name": "",
            "source_type": "POSTGRES",
            "sync_mode": "live",
            "options": {"pg_connection_limit": 16, "pg_array_as_varchar": False, "hide_system_schemas": True},
        }
        self._pending_sources.append(new_src)
        new_row = len(self._pending_sources) - 1
        self._editing_row = None
        self._refresh_sources_list(select_row=new_row)
        self._on_source_row_selected(new_row)

    def _on_source_row_selected(self, row: int) -> None:
        if row == self._editing_row:
            return
        self._save_current_editor_to_pending()
        if not (0 <= row < len(self._pending_sources)):
            self._show_empty_editor()
            return
        self._editing_row = row
        src = self._pending_sources[row]
        dname = src.get("display_name") or src.get("name") or "Untitled Source"
        self.editor_banner.setText(f"Configure Source: {dname}")
        self.right_stack.setCurrentIndex(1)
        other_sources = [s for i, s in enumerate(self._pending_sources) if i != row]
        self.source_editor.load_source(src, is_editing=True, existing_sources=other_sources)
        self._update_save_button()

    def _on_live_meta_changed(self, dname: str, alias: str, stype: str) -> None:
        if self._editing_row is None or not (0 <= self._editing_row < len(self._pending_sources)):
            return
        src = self._pending_sources[self._editing_row]
        src["display_name"] = dname
        src["name"] = dname
        src["alias"] = alias
        src["short_name"] = alias
        src["source_type"] = stype
        self.editor_banner.setText(f"Configure Source: {dname}")
        subtitle = _format_source_subtitle(src)
        item = self.sources_list.item(self._editing_row)
        if item:
            item.setToolTip(f"{dname} ({alias}) — {subtitle}")
            row_widget = self.sources_list.itemWidget(item)
            if row_widget:
                icon_lbl = row_widget.findChild(QLabel, "udsSourceIcon")
                if icon_lbl:
                    icon_rel = get_connector_icon_path(stype)
                    icon_path = db.resource_path(icon_rel) if icon_rel else ""
                    if icon_path and os.path.exists(icon_path):
                        icon_lbl.setPixmap(QIcon(icon_path).pixmap(18, 18))
                    else:
                        icon_lbl.clear()
                title_lbl = row_widget.findChild(QLabel, "udsSourceTitle")
                if title_lbl:
                    title_lbl.setText(f"{dname} <span style='color:#6b7280;'>({alias})</span>")
                sub_lbl = row_widget.findChild(QLabel, "udsSourceSubtitle")
                if sub_lbl:
                    sub_lbl.setText(subtitle)

    def _on_source_submitted(self, payload: dict[str, Any]) -> None:
        if self._editing_row is None:
            self._pending_sources.append(payload)
            new_row = len(self._pending_sources) - 1
            self._editing_row = new_row
            self._refresh_sources_list(select_row=new_row)
            dname = payload.get("display_name") or payload.get("name") or "Source"
            self.editor_banner.setText(f"Configure Source: {dname}")
            other_sources = [s for i, s in enumerate(self._pending_sources) if i != new_row]
            self.source_editor.load_source(payload, is_editing=True, existing_sources=other_sources)
        else:
            existing_id = self._pending_sources[self._editing_row].get("id")
            if existing_id:
                payload["id"] = existing_id
            self._pending_sources[self._editing_row] = payload
            self._refresh_sources_list(select_row=self._editing_row)

    def _toggle_import_drawer(self, checked: bool) -> None:
        self.btn_import_toggle.setChecked(checked)
        icon_color = "#0078d4" if checked else "#374151"
        self.btn_import_toggle.setIcon(get_icon("mdi.database-import-outline", color=icon_color))
        if checked:
            self._populate_import_drawer()
            self.left_stack.setCurrentIndex(1)
        else:
            self.left_stack.setCurrentIndex(0)

    def _on_import_item_clicked(self, item: QListWidgetItem) -> None:
        if not (item.flags() & Qt.ItemFlag.ItemIsEnabled):
            return
        new_state = (
            Qt.CheckState.Unchecked
            if item.checkState() == Qt.CheckState.Checked
            else Qt.CheckState.Checked
        )
        item.setCheckState(new_state)
        self._update_import_counts()

    def _update_import_counts(self) -> None:
        total_selected = 0
        for list_item, _connection, _search_text in self._import_items:
            if list_item.checkState() == Qt.CheckState.Checked:
                total_selected += 1
        self.import_selected_lbl.setText(f"{total_selected} selected")
        self.btn_apply_import.setText(f"Apply ({total_selected})")

    def _filter_import_list(self, text: str) -> None:
        query = text.strip().lower()
        for list_item, _connection, search_text in self._import_items:
            list_item.setHidden(bool(query) and query not in search_text)

    def _populate_import_drawer(self) -> None:
        self.import_list.clear()
        self._import_items.clear()
        self.import_search.clear()

        try:
            saved_connections = db.get_saved_connections_for_uds()
        except Exception:
            saved_connections = []

        if not saved_connections:
            empty_item = QListWidgetItem("No saved connections found.")
            empty_item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.import_list.addItem(empty_item)
            self._update_import_counts()
            return

        existing_linked_ids = {
            source.get("linked_connection_id")
            for source in self._pending_sources
            if source.get("linked_connection_id")
        }

        for connection in saved_connections:
            connection_id = connection.get("id")
            connection_name = str(connection.get("name") or "Connection").strip()
            type_code = str(connection.get("type_code") or connection.get("source_type") or "").upper()
            engine_label = get_connector_short_label(type_code)
            group_name = str(connection.get("group_name") or "").strip()
            detail_text = (
                str(connection.get("host") or "").strip()
                or str(connection.get("db_path") or "").strip()
                or str(connection.get("instance_url") or "").strip()
                or str(connection.get("database") or "").strip()
                or _format_connection_detail(connection)
            )
            subtext = f"{engine_label} · {detail_text}" if (engine_label and detail_text) else (engine_label or detail_text)

            list_item = QListWidgetItem(connection_name)
            list_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            list_item.setCheckState(
                Qt.CheckState.Checked if connection_id in existing_linked_ids else Qt.CheckState.Unchecked
            )
            icon_rel = get_connector_icon_path(type_code)
            if icon_rel:
                icon_path = db.resource_path(icon_rel)
                if os.path.exists(icon_path):
                    list_item.setIcon(QIcon(icon_path))

            list_item.setData(Qt.ItemDataRole.UserRole, connection)
            list_item.setData(
                Qt.ItemDataRole.UserRole + 1,
                {"name": connection_name, "group": group_name, "subtext": subtext},
            )
            tooltip_lines = [f"Name: {connection_name}"]
            if group_name:
                tooltip_lines.append(f"Group: {group_name}")
            if engine_label:
                tooltip_lines.append(f"Type: {engine_label}")
            if detail_text:
                tooltip_lines.append(f"Location: {detail_text}")
            list_item.setToolTip("\n".join(tooltip_lines))

            self.import_list.addItem(list_item)
            search_text = f"{connection_name} {group_name} {type_code} {engine_label} {detail_text}".lower()
            self._import_items.append((list_item, connection, search_text))

        self._update_import_counts()

    def _apply_quick_import(self) -> None:
        checked_ids = {
            connection.get("id")
            for list_item, connection, _search_text in self._import_items
            if list_item.checkState() == Qt.CheckState.Checked
        }
        # Remove any previously imported sources that were unchecked
        self._pending_sources = [
            s for s in self._pending_sources
            if not s.get("linked_connection_id") or s.get("linked_connection_id") in checked_ids
        ]

        existing_linked_ids = {
            s.get("linked_connection_id") for s in self._pending_sources if s.get("linked_connection_id")
        }
        existing_aliases: set[str] = set()
        for source_record in self._pending_sources:
            raw_alias = (
                source_record.get("alias")
                or source_record.get("short_name")
                or source_record.get("source_name")
                or source_record.get("display_name")
                or ""
            )
            if str(raw_alias).strip():
                existing_aliases.add(db.sanitize_sql_alias(raw_alias))
        skipped_privileged_oracle: list[str] = []
        for list_item, conn, _search_text in self._import_items:
            cid = conn.get("id")
            if list_item.checkState() != Qt.CheckState.Checked or cid in existing_linked_ids:
                continue
            cname = conn.get("name") or "Source"
            raw_type = (conn.get("type_code") or conn.get("source_type") or "POSTGRES").upper()
            conn_role = str(conn.get("role") or "Normal").strip()
            if raw_type.startswith("ORACLE") and conn_role.upper() != "NORMAL":
                skipped_privileged_oracle.append(f"{cname} ({conn_role})")
                list_item.setCheckState(Qt.CheckState.Unchecked)
                continue
            base_alias = db.sanitize_sql_alias(conn.get("short_name") or cname)
            alias = base_alias
            suffix = 2
            while alias in existing_aliases:
                alias = f"{base_alias}_{suffix}"
                suffix += 1
            existing_aliases.add(alias)

            stype = raw_type
            if stype.startswith("ORACLE"):
                stype = "ORACLE"
            elif stype == "XLSX":
                stype = "EXCEL"

            payload = dict(conn)
            payload.update({
                "id": None,
                "linked_connection_id": cid,
                "display_name": cname,
                "name": cname,
                "alias": alias,
                "short_name": alias,
                "source_type": stype,
                "sync_mode": "live",
                "options": {"pg_connection_limit": 16, "pg_array_as_varchar": False, "hide_system_schemas": True},
            })
            self._pending_sources.append(payload)

        self.btn_import_toggle.setChecked(False)
        self.btn_import_toggle.setIcon(get_icon("mdi.database-import-outline", color="#374151"))
        self.left_stack.setCurrentIndex(0)
        last_row: int | None = None
        if self._pending_sources:
            last_row = len(self._pending_sources) - 1
            self._editing_row = None
            self._refresh_sources_list(select_row=last_row)
        if skipped_privileged_oracle:
            skipped_list = ", ".join(skipped_privileged_oracle)
            QMessageBox.warning(
                self,
                "Unsupported Oracle Role",
                f"Unified Data Plane (UDP) only supports Oracle connections using the 'Normal' role.\n\n"
                f"Skipped: {skipped_list}",
            )
            if last_row is not None:
                self._on_source_row_selected(last_row)
        else:
            self._refresh_sources_list()
            self._show_empty_editor()

    def _on_remove_source_at(self, row: int) -> None:
        if not (0 <= row < len(self._pending_sources)):
            return
        src = self._pending_sources[row]
        dname = src.get("display_name") or src.get("name") or src.get("alias") or "this data source"
        confirmed = ConfirmDialog.confirm(
            parent=self,
            title="Remove Data Source",
            message=f"Do you want to remove '{dname}' from this UDP?",
            confirm_text="Remove",
            cancel_text="Cancel",
            kind="danger",
        )
        if not confirmed:
            return

        self._pending_sources.pop(row)
        self._editing_row = None
        if self._pending_sources:
            next_row = min(row, len(self._pending_sources) - 1)
            self._refresh_sources_list(select_row=next_row)
            self._on_source_row_selected(next_row)
        else:
            self._refresh_sources_list()
            self._show_empty_editor()

    def _on_remove_source(self) -> None:
        self._on_remove_source_at(self.sources_list.currentRow())

    def _commit_active_editor_if_needed(self) -> bool:
        """Validates and applies any pending right-pane edits before saving the workspace."""
        if self._editing_row is not None:
            ok, msg, payload = self.source_editor.validate_and_get_data()
            if not ok or payload is None:
                QMessageBox.warning(self, "Validation", msg)
                return False
            existing_id = self._pending_sources[self._editing_row].get("id")
            if existing_id:
                payload["id"] = existing_id
            self._pending_sources[self._editing_row] = payload
            return True

        # If in 'Add New' mode and the user typed a display name, commit it too
        if self.source_editor.display_name_input.text().strip():
            ok, msg, payload = self.source_editor.validate_and_get_data()
            if not ok or payload is None:
                QMessageBox.warning(self, "Validation", msg)
                return False
            self._pending_sources.append(payload)
        return True

    def _validate_pending_sources(self) -> tuple[bool, str, int | None]:
        """Checks all pending sources for empty entries or duplicate SQL aliases."""
        seen_source_keys: set[str] = set()
        for row_index, source_record in enumerate(self._pending_sources):
            raw_name = str(source_record.get("display_name") or source_record.get("name") or "").strip()
            raw_alias = str(
                source_record.get("short_name")
                or source_record.get("source_name")
                or source_record.get("alias")
                or ""
            ).strip()
            if not raw_name and not raw_alias:
                return (
                    False,
                    "Please configure or remove the empty data source before saving.",
                    row_index,
                )
            source_key = db.sanitize_sql_alias(raw_alias or raw_name)
            if source_key in seen_source_keys:
                return (
                    False,
                    (
                        f"More than one data source uses the SQL Alias '{source_key}'. "
                        "Please give each data source a unique SQL Alias."
                    ),
                    row_index,
                )
            seen_source_keys.add(source_key)
        return True, "", None

    def _on_save(self) -> None:
        if not self.name_input.text().strip():
            QMessageBox.warning(self, "Validation", "Please enter a Connection Name.")
            return
        if not self._commit_active_editor_if_needed():
            return
        is_valid, error_message, invalid_row = self._validate_pending_sources()
        if not is_valid:
            if invalid_row is not None and 0 <= invalid_row < len(self._pending_sources):
                self.sources_list.setCurrentRow(invalid_row)
            QMessageBox.warning(self, "Validation", error_message)
            return
        self.source_editor.stop_workers()
        accept_with_loading(
            self,
            self.save_btn,
            text="Updating" if self.is_editing else "Saving",
            disable_widgets=[self.cancel_btn],
        )

    def reject(self) -> None:
        self.source_editor.stop_workers()
        super().reject()

    def getData(self) -> dict[str, Any]:
        name = self.name_input.text().strip()
        short_name = db.sanitize_sql_alias(self.short_name_input.text().strip() or name)
        cfg = {
            "memory_limit": "Auto",
            "threads": "Auto",
            "collapse_main_schema": True,
        }
        return {
            "id": self.conn_data.get("id"),
            "name": name,
            "short_name": short_name,
            "memory_limit": "Auto",
            "threads": "Auto",
            "collapse_main_schema": True,
            "config_json": json.dumps(cfg),
            "pending_sources": list(self._pending_sources),
        }
