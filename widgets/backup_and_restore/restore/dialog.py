# widgets/backup_and_restore/restore/dialog.py
import os

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ui.backup_dialog_style import get_backup_dialog_stylesheet
from ui.components import IconButton, PrimaryButton, SecondaryButton, ToggleSwitch
from ui.icons import AppIcons, get_icon

_TAB_ACTIVE_COLOR = "#0284C7"
_TAB_INACTIVE_COLOR = "#64748B"
_FORMAT_OPTIONS = ("Custom", "Tar", "Directory")
_CONTENT_OPTIONS = (
    ("Both", "Schema structure and table rows"),
    ("Only Data", "Restore table rows only"),
    ("Only Schema", "Restore DDL definitions only"),
)


class _RadioTile(QFrame):
    """Selectable card tile wrapping a radio button and helper caption."""

    def __init__(self, title: str, description: str, radio: QRadioButton, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("backupRadioTile")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setProperty("selected", "false")
        self.radio = radio
        self.radio.setObjectName("backupTileRadio")
        self.radio.setText(title)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(3)
        layout.addWidget(self.radio)

        hint = QLabel(description)
        hint.setObjectName("backupFieldHint")
        hint.setWordWrap(True)
        hint.setContentsMargins(23, 0, 0, 0)
        layout.addWidget(hint)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.radio.setChecked(True)
        super().mousePressEvent(event)

    def set_selected(self, selected: bool) -> None:
        self.setProperty("selected", "true" if selected else "false")
        self.style().unpolish(self)
        self.style().polish(self)


class RestoreDialog(QDialog):
    def __init__(self, parent=None, item_data=None):
        super().__init__(parent)
        self.item_data = item_data or {}
        self.db_type = self.item_data.get("db_type", "postgres")
        self.display_name = (
            self.item_data.get("table_name")
            or self.item_data.get("schema_name")
            or self.item_data.get("database")
            or "restore"
        )

        self._tab_icons: list[str] = []
        self._format_buttons: dict[str, QPushButton] = {}
        self._content_tiles: dict[str, _RadioTile] = {}
        self._footer_summary_label: QLabel | None = None
        self.target_db_combo: QComboBox | None = None

        self.setObjectName("backupDialog")
        self.setWindowTitle(f"Restore - {self.display_name}")
        self.setMinimumWidth(640)
        self.resize(700, 520)

        self.setup_ui()

    # ── Reusable UI Builders ─────────────────────────────────────────
    def _create_card(self, section_title: str) -> tuple[QFrame, QVBoxLayout]:
        card = QFrame()
        card.setObjectName("backupCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        header = QLabel(section_title.upper())
        header.setObjectName("backupSectionHeader")
        layout.addWidget(header)
        return card, layout

    def _create_divider(self) -> QFrame:
        divider = QFrame()
        divider.setObjectName("backupDivider")
        divider.setFrameShape(QFrame.Shape.HLine)
        return divider

    def _create_toggle_row(self, title: str, description: str, switch: ToggleSwitch) -> QWidget:
        row = QWidget()
        row.setObjectName("backupToggleRow")
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 4, 0, 4)
        layout.setSpacing(14)

        text_col = QVBoxLayout()
        text_col.setSpacing(2)
        title_label = QLabel(title)
        title_label.setObjectName("backupFieldLabel")
        hint_label = QLabel(description)
        hint_label.setObjectName("backupFieldHint")
        hint_label.setWordWrap(True)
        text_col.addWidget(title_label)
        text_col.addWidget(hint_label)

        layout.addLayout(text_col, 1)
        layout.addWidget(switch, 0, Qt.AlignmentFlag.AlignVCenter)
        return row

    def _create_info_banner(self, message: str) -> QFrame:
        banner = QFrame()
        banner.setObjectName("backupInfoBanner")
        layout = QHBoxLayout(banner)
        layout.setContentsMargins(12, 9, 12, 9)
        layout.setSpacing(8)

        icon_label = QLabel()
        icon_label.setPixmap(get_icon("msc.info", color="#0284C7").pixmap(QSize(15, 15)))
        layout.addWidget(icon_label, 0, Qt.AlignmentFlag.AlignTop)

        text_label = QLabel(message)
        text_label.setObjectName("backupInfoText")
        text_label.setWordWrap(True)
        layout.addWidget(text_label, 1)
        return banner

    def _create_page_container(self) -> tuple[QWidget, QVBoxLayout]:
        page = QWidget()
        page.setObjectName("backupPage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(14)
        return page, layout

    def _add_tab(self, widget: QWidget, icon_name: str, label: str) -> None:
        self._tab_icons.append(icon_name)
        color = _TAB_ACTIVE_COLOR if len(self._tab_icons) == 1 else _TAB_INACTIVE_COLOR
        self.tabs.addTab(widget, get_icon(icon_name, color=color), label)

    # ── Main Layout ──────────────────────────────────────────────────
    def setup_ui(self):
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        self.tabs = QTabWidget()
        self.tabs.setObjectName("backupTabs")
        self.tabs.setIconSize(QSize(15, 15))
        self.tabs.setDocumentMode(True)
        self.tabs.currentChanged.connect(self._update_tab_icons)
        main_layout.addWidget(self.tabs, 1)

        self._build_general_tab()
        self._build_data_tab()
        self._build_query_tab()
        self._build_options_tab()

        main_layout.addWidget(self._build_footer())

        self.setStyleSheet(get_backup_dialog_stylesheet())
        self._refresh_footer_summary()

    def _build_general_tab(self) -> None:
        page, page_layout = self._create_page_container()

        source_card, source_layout = self._create_card("Source Backup")

        process_label = QLabel("Process Name")
        process_label.setObjectName("backupFieldLabel")
        process_hint = QLabel("Optional label to track this job in process logs")
        process_hint.setObjectName("backupFieldHint")
        self.process_name_edit = QLineEdit()
        self.process_name_edit.setObjectName("backupInput")
        self.process_name_edit.setPlaceholderText("Optional label to identify this restore job")

        source_layout.addWidget(process_label)
        source_layout.addWidget(self.process_name_edit)
        source_layout.addWidget(process_hint)
        source_layout.addSpacing(4)

        file_label = QLabel("Backup File")
        file_label.setObjectName("backupFieldLabel")
        source_layout.addWidget(file_label)

        self.filename_edit = QLineEdit()
        self.filename_edit.setObjectName("backupInput")
        self.filename_edit.setPlaceholderText("Select a backup file")

        browse_btn = IconButton(get_icon(AppIcons.OPEN_FILE))
        browse_btn.setToolTip("Choose backup file to restore")
        browse_btn.setFixedSize(36, 32)
        browse_btn.clicked.connect(self.browse_file)

        file_row = QHBoxLayout()
        file_row.setSpacing(8)
        file_row.addWidget(self.filename_edit, 1)
        file_row.addWidget(browse_btn)
        source_layout.addLayout(file_row)
        page_layout.addWidget(source_card)

        connections = self.item_data.get("connections", [])
        if self.db_type == "postgres" or connections:
            settings_card, settings_layout = self._create_card("Restore Settings")

            if self.db_type == "postgres":
                format_label = QLabel("Format")
                format_label.setObjectName("backupFieldLabel")
                settings_layout.addWidget(format_label)

                self.format_combo = QComboBox(settings_card)
                self.format_combo.addItems(list(_FORMAT_OPTIONS))
                self.format_combo.setCurrentText("Custom")
                self.format_combo.hide()
                self.format_combo.currentTextChanged.connect(self._on_format_combo_changed)

                track = QFrame()
                track.setObjectName("backupSegmentedTrack")
                track_layout = QHBoxLayout(track)
                track_layout.setContentsMargins(3, 3, 3, 3)
                track_layout.setSpacing(2)

                self._format_group = QButtonGroup(self)
                self._format_group.setExclusive(True)
                for format_name in _FORMAT_OPTIONS:
                    btn = QPushButton(format_name)
                    btn.setObjectName("backupSegmentBtn")
                    btn.setCheckable(True)
                    btn.setCursor(Qt.CursorShape.PointingHandCursor)
                    btn.setChecked(format_name == "Custom")
                    btn.clicked.connect(
                        lambda _checked, name=format_name: self.format_combo.setCurrentText(name)
                    )
                    self._format_group.addButton(btn)
                    self._format_buttons[format_name] = btn
                    track_layout.addWidget(btn, 1)

                settings_layout.addWidget(track)
                settings_layout.addSpacing(4)

                role_label = QLabel("Role Name")
                role_label.setObjectName("backupFieldLabel")
                self.role_edit = QLineEdit()
                self.role_edit.setObjectName("backupInput")
                self.role_edit.setPlaceholderText("Optional PostgreSQL role")
                settings_layout.addWidget(role_label)
                settings_layout.addWidget(self.role_edit)

            if connections:
                target_label = QLabel("Target Database")
                target_label.setObjectName("backupFieldLabel")
                self.target_db_combo = QComboBox()
                self.target_db_combo.setObjectName("backupCombo")
                for conn in connections:
                    self.target_db_combo.addItem(conn.get("short_name", "Unknown"), conn)
                settings_layout.addWidget(target_label)
                settings_layout.addWidget(self.target_db_combo)

            page_layout.addWidget(settings_card)

        page_layout.addStretch()
        self._add_tab(page, "msc.file-text", "General")

    def _build_data_tab(self) -> None:
        page, page_layout = self._create_page_container()

        if self.db_type == "postgres":
            content_card, content_layout = self._create_card("Restore Content")
            hint = QLabel("Choose whether to restore table definitions, row data, or both.")
            hint.setObjectName("backupFieldHint")
            content_layout.addWidget(hint)

            self.content_combo = QComboBox(content_card)
            self.content_combo.addItems([label for label, _desc in _CONTENT_OPTIONS])
            self.content_combo.setCurrentText("Both")
            self.content_combo.hide()
            self.content_combo.currentTextChanged.connect(self._on_content_combo_changed)

            tiles_row = QHBoxLayout()
            tiles_row.setSpacing(10)
            self._content_group = QButtonGroup(self)
            self._content_group.setExclusive(True)

            for option_label, option_desc in _CONTENT_OPTIONS:
                radio = QRadioButton()
                tile = _RadioTile(option_label, option_desc, radio)
                is_default = option_label == "Both"
                radio.setChecked(is_default)
                tile.set_selected(is_default)
                radio.toggled.connect(
                    lambda checked, name=option_label: self._on_content_radio_toggled(name, checked)
                )
                self._content_group.addButton(radio)
                self._content_tiles[option_label] = tile
                tiles_row.addWidget(tile, 1)

            content_layout.addLayout(tiles_row)
            page_layout.addWidget(content_card)

            excl_card, excl_layout = self._create_card("Do Not Restore (Exclusions)")
            self.no_owner_check = ToggleSwitch()
            self.no_privs_check = ToggleSwitch()
            self.no_tablespaces_check = ToggleSwitch()

            excl_layout.addWidget(
                self._create_toggle_row(
                    "Owner",
                    "Skip commands that assign object ownership to original roles",
                    self.no_owner_check,
                )
            )
            excl_layout.addWidget(self._create_divider())
            excl_layout.addWidget(
                self._create_toggle_row(
                    "Privileges",
                    "Exclude GRANT and REVOKE access control statements",
                    self.no_privs_check,
                )
            )
            excl_layout.addWidget(self._create_divider())
            excl_layout.addWidget(
                self._create_toggle_row(
                    "Tablespaces",
                    "Omit tablespace assignment clauses for portable restores",
                    self.no_tablespaces_check,
                )
            )
            page_layout.addWidget(excl_card)
        else:
            page_layout.addWidget(self._create_info_banner("SQLite restore replaces the current database file."))

        page_layout.addStretch()
        self._add_tab(page, "msc.database", "Data Options")

    def _build_query_tab(self) -> None:
        page, page_layout = self._create_page_container()

        if self.db_type == "postgres":
            behavior_card, behavior_layout = self._create_card("Restore Behavior")
            self.clean_check = ToggleSwitch()
            self.single_transaction_check = ToggleSwitch()
            self.exit_error_check = ToggleSwitch()

            behavior_layout.addWidget(
                self._create_toggle_row(
                    "Clean (Drop objects before restoring)",
                    "Drop existing database objects before recreating them from the backup",
                    self.clean_check,
                )
            )
            behavior_layout.addWidget(self._create_divider())
            behavior_layout.addWidget(
                self._create_toggle_row(
                    "Single Transaction",
                    "Execute the entire restore as one atomic transaction",
                    self.single_transaction_check,
                )
            )
            behavior_layout.addWidget(self._create_divider())
            behavior_layout.addWidget(
                self._create_toggle_row(
                    "Exit on error",
                    "Stop immediately if any SQL error occurs during restore",
                    self.exit_error_check,
                )
            )
            page_layout.addWidget(behavior_card)

            page_layout.addWidget(
                self._create_info_banner(
                    "Enabling Single Transaction together with Exit on error prevents partial "
                    "restores by rolling back all changes if any step fails."
                )
            )
        else:
            page_layout.addWidget(self._create_info_banner("No additional query options apply to SQLite restores."))

        page_layout.addStretch()
        self._add_tab(page, "msc.terminal", "Query Options")

    def _build_options_tab(self) -> None:
        page, page_layout = self._create_page_container()

        if self.db_type == "postgres":
            logging_card, logging_layout = self._create_card("Logging & Comments")
            self.verbose_check = ToggleSwitch()
            self.verbose_check.setChecked(True)
            self.verbose_check.toggled.connect(self._refresh_footer_summary)
            self.no_comments_check = ToggleSwitch()

            logging_layout.addWidget(
                self._create_toggle_row(
                    "Verbose messages",
                    "Show detailed progress logs while the restore runs",
                    self.verbose_check,
                )
            )
            logging_layout.addWidget(self._create_divider())
            logging_layout.addWidget(
                self._create_toggle_row(
                    "Do not save comments",
                    "Skip SQL comments attached to schemas, tables, and columns",
                    self.no_comments_check,
                )
            )
            page_layout.addWidget(logging_card)

            page_layout.addWidget(
                self._create_info_banner(
                    "Restore runs in the background so you can keep working while large backup files finish restoring."
                )
            )
        elif self.db_type == "sqlite":
            page_layout.addWidget(self._create_info_banner("SQLite restore replaces the current file."))

        page_layout.addStretch()
        self._add_tab(page, "msc.settings", "Options")

    def _build_footer(self) -> QFrame:
        footer = QFrame()
        footer.setObjectName("backupFooter")
        layout = QHBoxLayout(footer)
        layout.setContentsMargins(20, 12, 20, 12)
        layout.setSpacing(10)

        self._footer_summary_label = QLabel("")
        self._footer_summary_label.setObjectName("backupFooterSummary")
        layout.addWidget(self._footer_summary_label, 1)

        cancel_btn = SecondaryButton("Cancel")
        cancel_btn.setFixedWidth(88)
        cancel_btn.clicked.connect(self.reject)

        ok_btn = PrimaryButton("Start Restore")
        ok_btn.setFixedWidth(116)
        ok_btn.clicked.connect(self.handle_accept)

        layout.addWidget(cancel_btn)
        layout.addWidget(ok_btn)
        return footer

    # ── State Sync Helpers ───────────────────────────────────────────
    def _update_tab_icons(self, active_index: int) -> None:
        for index, icon_name in enumerate(self._tab_icons):
            color = _TAB_ACTIVE_COLOR if index == active_index else _TAB_INACTIVE_COLOR
            self.tabs.setTabIcon(index, get_icon(icon_name, color=color))

    def _on_format_combo_changed(self, format_text: str) -> None:
        btn = self._format_buttons.get(format_text)
        if btn and not btn.isChecked():
            btn.setChecked(True)
        self._refresh_footer_summary()

    def _on_content_radio_toggled(self, option_label: str, checked: bool) -> None:
        tile = self._content_tiles.get(option_label)
        if tile:
            tile.set_selected(checked)
        if checked and self.content_combo.currentText() != option_label:
            self.content_combo.setCurrentText(option_label)

    def _on_content_combo_changed(self, content_text: str) -> None:
        tile = self._content_tiles.get(content_text)
        if tile and not tile.radio.isChecked():
            tile.radio.setChecked(True)
        self._refresh_footer_summary()

    def _refresh_footer_summary(self) -> None:
        if not self._footer_summary_label:
            return
        if self.db_type != "postgres":
            self._footer_summary_label.setText("SQLite file restore")
            return

        parts = [
            f"Format: {self.format_combo.currentText()}",
            self.content_combo.currentText(),
        ]
        if hasattr(self, "verbose_check"):
            verbose_text = "On" if self.verbose_check.isChecked() else "Off"
            parts.append(f"Verbose: {verbose_text}")
        self._footer_summary_label.setText("  ·  ".join(parts))

    # ── Actions & Data Extraction ────────────────────────────────────
    def browse_file(self):
        file_filter = "Backup Files (*.backup *.sql *.tar);;All Files (*)"
        path, _ = QFileDialog.getOpenFileName(self, "Select Backup File", self.filename_edit.text(), file_filter)
        if path:
            self.filename_edit.setText(path)

    def handle_accept(self):
        path = self.filename_edit.text().strip()
        if not path:
            QMessageBox.warning(self, "No File", "Please select a backup file to restore.")
            return
        if not os.path.exists(path):
            QMessageBox.warning(self, "File Not Found", f"The selected file does not exist:\n{path}")
            return
        self.accept()

    def get_options(self):
        opts = {
            "process_name": self.process_name_edit.text().strip(),
            "filename": self.filename_edit.text(),
            "db_type": self.db_type,
        }

        if self.target_db_combo:
            index = self.target_db_combo.currentIndex()
            if index >= 0:
                opts["target_conn_data"] = self.target_db_combo.itemData(index)

        if self.db_type == "postgres":
            opts.update(
                {
                    "format": self.format_combo.currentText().lower(),
                    "role": self.role_edit.text().strip(),
                    "content": self.content_combo.currentText(),
                    "no_owner": self.no_owner_check.isChecked(),
                    "no_privileges": self.no_privs_check.isChecked(),
                    "no_tablespaces": self.no_tablespaces_check.isChecked(),
                    "clean": self.clean_check.isChecked(),
                    "single_transaction": self.single_transaction_check.isChecked(),
                    "exit_on_error": self.exit_error_check.isChecked(),
                    "verbose": self.verbose_check.isChecked(),
                    "no_comments": self.no_comments_check.isChecked(),
                }
            )

        return opts
