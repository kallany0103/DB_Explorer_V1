# dialogs/connections/uds_dialog.py
"""Unified Data Source workspace connection dialog (single split-pane layout)."""

from __future__ import annotations

import json
import os
from typing import Any
from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

import db
from dialogs.connections.uds_source_dialog import UDSSourceDialog
from ui.components import ConfirmDialog, PrimaryButton, SecondaryButton
from ui.icons import get_icon


def _format_source_mode(src: dict[str, Any]) -> str:
    stype = (src.get("source_type") or "POSTGRES").upper()
    if stype in ("CSV", "FILE", "FLAT_FILE", "EXCEL", "XLSX", "SQLITE"):
        return "Local File"
    if stype in ("ORACLE", "ORACLE_DB", "SERVICENOW") and (src.get("sync_mode") or "live").lower() == "cached":
        return "Cached"
    return "Live"


class UDSConnectionDialog(QDialog):
    """Single split-pane dialog for creating or editing a Unified Data Source workspace."""

    _ICON_MAP = {
        "POSTGRES": "assets/postgresql.svg",
        "ORACLE": "assets/oracle.svg",
        "ORACLE_DB": "assets/oracle.svg",
        "ORACLE_FA": "assets/oracle.svg",
        "SQLITE": "assets/sqlite.svg",
        "CSV": "assets/csv.svg",
        "EXCEL": "assets/excel.svg",
        "XLSX": "assets/excel.svg",
        "SERVICENOW": "assets/servicenow.svg",
    }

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
        self._import_checkboxes: list[tuple[QCheckBox, dict[str, Any]]] = []

        self.setWindowTitle("Edit UDP" if self.is_editing else "New UDP")
        self.setMinimumSize(820, 520)
        self.resize(880, 540)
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
            QToolTip {
                background-color: #ffffff;
                color: #1f2937;
                border: 1px solid #cbd5e1;
                border-radius: 4px;
                padding: 4px 8px;
                font-size: 11px;
            }
            QComboBox QAbstractItemView {
                background-color: #ffffff;
                color: #111827;
                border: 1px solid #d1d5db;
                selection-background-color: #eff6ff;
                selection-color: #1d4ed8;
                outline: none;
            }
            QScrollArea#importScroll,
            QScrollArea#importScroll > QWidget > QWidget {
                background-color: #ffffff;
                border: none;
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
                padding: 4px 10px;
                font-size: 8.5pt;
                border-radius: 5px;
                border: 1px solid #d1d5db;
                background-color: #ffffff;
                color: #374151;
            }
            QPushButton#compactActionBtn:hover {
                background-color: #f3f4f6;
            }
            QPushButton#compactPrimaryBtn {
                padding: 4px 10px;
                font-size: 8.5pt;
                border-radius: 5px;
                border: 1px solid #0078d4;
                background-color: #0078d4;
                color: #ffffff;
            }
            QPushButton#compactPrimaryBtn:hover {
                background-color: #106ebe;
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
        left_card.setMinimumWidth(260)
        left_layout = QVBoxLayout(left_card)
        left_layout.setContentsMargins(10, 10, 10, 10)
        left_layout.setSpacing(8)

        self.sources_count_lbl = QLabel("Data Sources (0)")
        self.sources_count_lbl.setObjectName("sectionTitle")
        left_layout.addWidget(self.sources_count_lbl)

        left_btns = QHBoxLayout()
        left_btns.setSpacing(6)
        self.btn_add_source = QPushButton("+ Add")
        self.btn_add_source.setObjectName("compactPrimaryBtn")
        self.btn_add_source.clicked.connect(self._start_new_source)

        self.btn_import_toggle = QPushButton("Select Existing")
        self.btn_import_toggle.setObjectName("compactActionBtn")
        self.btn_import_toggle.setCheckable(True)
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
        self.empty_hint.setStyleSheet("color: #6b7280; font-size: 8.5pt; padding: 4px 0;")
        sources_page_layout.addWidget(self.empty_hint)
        self.left_stack.addWidget(sources_page)

        # Page 1: Select Existing Connections (full left-pane height, pure white)
        import_page = QWidget()
        import_page.setObjectName("udsImportPage")
        import_page.setStyleSheet("#udsImportPage { background-color: #ffffff; }")
        drawer_layout = QVBoxLayout(import_page)
        drawer_layout.setContentsMargins(0, 0, 0, 0)
        drawer_layout.setSpacing(6)

        drawer_title = QLabel("Select Existing Connections")
        drawer_title.setStyleSheet("font-size: 8.5pt; font-weight: 600; color: #1f2937;")
        drawer_layout.addWidget(drawer_title)

        self.import_search = QLineEdit()
        self.import_search.setPlaceholderText("Filter connections...")
        self.import_search.setStyleSheet("min-height: 26px; font-size: 8.5pt;")
        self.import_search.textChanged.connect(self._filter_import_list)
        drawer_layout.addWidget(self.import_search)

        scroll = QScrollArea()
        scroll.setObjectName("importScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.StyledPanel)
        scroll.setStyleSheet(
            "QScrollArea#importScroll { background-color: #ffffff; border: 1px solid #e5e7eb; border-radius: 6px; }"
            "QScrollArea#importScroll > QWidget > QWidget { background-color: #ffffff; }"
        )
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._import_list_container = QWidget()
        self._import_list_container.setObjectName("udsImportContainer")
        self._import_list_container.setStyleSheet("#udsImportContainer { background-color: #ffffff; }")
        self._import_list_layout = QVBoxLayout(self._import_list_container)
        self._import_list_layout.setContentsMargins(8, 8, 8, 8)
        self._import_list_layout.setSpacing(6)
        self._import_list_layout.addStretch(1)
        scroll.setWidget(self._import_list_container)
        drawer_layout.addWidget(scroll, 1)

        drawer_btns = QHBoxLayout()
        drawer_btns.setSpacing(6)
        btn_cancel_import = QPushButton("Cancel")
        btn_cancel_import.setObjectName("compactActionBtn")
        btn_cancel_import.clicked.connect(lambda: self._toggle_import_drawer(False))
        btn_apply_import = QPushButton("Apply Selection")
        btn_apply_import.setObjectName("compactPrimaryBtn")
        btn_apply_import.clicked.connect(self._apply_quick_import)
        drawer_btns.addWidget(btn_cancel_import, 1)
        drawer_btns.addWidget(btn_apply_import, 1)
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
        empty_lbl.setStyleSheet("color: #6b7280; font-size: 9.5pt;")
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
        splitter.setSizes([260, 620])
        root.addWidget(splitter, 1)

        # Main Dialog Footer
        footer = QHBoxLayout()
        footer.setContentsMargins(0, 2, 0, 0)
        footer.setSpacing(8)
        footer_hint = QLabel("Changes are saved when you click Save / Update.")
        footer_hint.setStyleSheet("color: #6b7280; font-size: 8.5pt;")
        footer.addWidget(footer_hint)
        footer.addStretch()

        cancel_btn = SecondaryButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        footer.addWidget(cancel_btn)

        self.save_btn = PrimaryButton("Update" if self.is_editing else "Save Connection")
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
            sync = _format_source_mode(src)

            item = QListWidgetItem()
            item.setToolTip(f"{dname} ({alias}) — {stype.title()} · {sync}")

            row_widget = QWidget()
            row_widget.setObjectName("udsSourceRow")
            row_widget.setStyleSheet("QWidget#udsSourceRow { background: transparent; }")
            row_layout = QHBoxLayout(row_widget)
            row_layout.setContentsMargins(6, 5, 4, 5)
            row_layout.setSpacing(8)

            icon_lbl = QLabel()
            icon_lbl.setObjectName("udsSourceIcon")
            icon_lbl.setFixedSize(20, 20)
            icon_rel = self._ICON_MAP.get(stype)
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
            sub_lbl = QLabel(f"{stype.title()} · {sync}")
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
        sync = _format_source_mode(src)
        item = self.sources_list.item(self._editing_row)
        if item:
            item.setToolTip(f"{dname} ({alias}) — {stype.title()} · {sync}")
            row_widget = self.sources_list.itemWidget(item)
            if row_widget:
                icon_lbl = row_widget.findChild(QLabel, "udsSourceIcon")
                if icon_lbl:
                    icon_rel = self._ICON_MAP.get(stype.upper())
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
                    sub_lbl.setText(f"{stype.title()} · {sync}")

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
        if checked:
            self._populate_import_drawer()
            self.left_stack.setCurrentIndex(1)
        else:
            self.left_stack.setCurrentIndex(0)

    def _filter_import_list(self, text: str) -> None:
        q = text.strip().lower()
        for chk, _conn in self._import_checkboxes:
            chk.setVisible(not q or q in chk.text().lower())

    def _populate_import_drawer(self) -> None:
        while self._import_list_layout.count():
            child = self._import_list_layout.takeAt(0)
            if child.widget():
                child.widget().deleteLater()
        self._import_checkboxes.clear()
        self.import_search.clear()

        try:
            saved = db.get_saved_connections_for_uds()
        except Exception:
            saved = []

        existing_linked_ids = {s.get("linked_connection_id") for s in self._pending_sources if s.get("linked_connection_id")}
        for conn in saved:
            cid = conn.get("id")
            cname = conn.get("name") or "Connection"
            stype = (conn.get("type_code") or conn.get("source_type") or "DB").upper()
            chk = QCheckBox(f"{cname} ({stype.title()})")
            chk.setStyleSheet("font-size: 8.5pt; color: #374151; background-color: #ffffff;")
            if cid in existing_linked_ids:
                chk.setChecked(True)
            self._import_list_layout.addWidget(chk)
            self._import_checkboxes.append((chk, conn))

        if not saved:
            lbl = QLabel("No saved connections found.")
            lbl.setStyleSheet("font-size: 8.5pt; color: #6b7280; background-color: #ffffff;")
            self._import_list_layout.addWidget(lbl)
        self._import_list_layout.addStretch(1)

    def _apply_quick_import(self) -> None:
        checked_ids = {conn.get("id") for chk, conn in self._import_checkboxes if chk.isChecked()}
        # Remove any previously imported sources that were unchecked
        self._pending_sources = [
            s for s in self._pending_sources
            if not s.get("linked_connection_id") or s.get("linked_connection_id") in checked_ids
        ]

        existing_linked_ids = {
            s.get("linked_connection_id") for s in self._pending_sources if s.get("linked_connection_id")
        }
        existing_aliases = {
            db.sanitize_sql_alias(s.get("alias") or s.get("short_name") or s.get("display_name") or "")
            for s in self._pending_sources
        }
        for chk, conn in self._import_checkboxes:
            cid = conn.get("id")
            if not chk.isChecked() or cid in existing_linked_ids:
                continue
            cname = conn.get("name") or "Source"
            base_alias = db.sanitize_sql_alias(conn.get("short_name") or cname)
            alias = base_alias
            suffix = 2
            while alias in existing_aliases:
                alias = f"{base_alias}_{suffix}"
                suffix += 1
            existing_aliases.add(alias)

            stype = (conn.get("type_code") or conn.get("source_type") or "POSTGRES").upper()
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
        self.left_stack.setCurrentIndex(0)
        if self._pending_sources:
            last_row = len(self._pending_sources) - 1
            self._editing_row = None
            self._refresh_sources_list(select_row=last_row)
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

    def _on_save(self) -> None:
        if not self.name_input.text().strip():
            QMessageBox.warning(self, "Validation", "Please enter a Connection Name.")
            return
        if not self._commit_active_editor_if_needed():
            return
        self.source_editor.stop_workers()
        self.accept()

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
