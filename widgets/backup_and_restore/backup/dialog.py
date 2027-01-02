# widgets/backup_and_restore/backup/dialog.py
from datetime import datetime
import os
import traceback

from PySide6.QtCore import QSettings, QSize, Qt, QThread, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QSlider,
    QSpinBox,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from db.metadata.backup_catalog import fetch_pg_backup_objects
from ui.backup_dialog_style import get_backup_dialog_stylesheet
from ui.components import IconButton, PrimaryButton, SearchBox, SecondaryButton, ToggleSwitch
from ui.icons import AppIcons, get_icon

_TAB_ACTIVE_COLOR = "#0284C7"
_TAB_INACTIVE_COLOR = "#64748B"
_FORMAT_OPTIONS = ("Custom", "Plain", "Tar", "Directory")
_FORMAT_EXT_MAP = {
    "Custom": ".backup",
    "Plain": ".sql",
    "Tar": ".tar",
    "Directory": "",
}
_CONTENT_OPTIONS = (
    ("Both", "Schema structure and table rows"),
    ("Only Data", "Export table rows only"),
    ("Only Schema", "Export DDL definitions only"),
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


class _BackupObjectsWorker(QThread):
    """Fetches PostgreSQL schemas and tables without blocking the UI thread."""

    loaded = Signal(dict)
    failed = Signal(str, str)

    def __init__(self, conn_data: dict, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._conn_data = conn_data

    def run(self) -> None:
        try:
            schema_map = fetch_pg_backup_objects(self._conn_data)
            self.loaded.emit(schema_map)
        except ConnectionError as conn_err:
            self.failed.emit("Connection Error", str(conn_err))
        except Exception as err:
            self.failed.emit(
                "Error Populating Tree",
                f"An error occurred:\n{str(err)}\n\nTraceback:\n{traceback.format_exc()}",
            )


class BackupDialog(QDialog):
    def __init__(self, parent=None, item_data=None):
        super().__init__(parent)
        self.item_data = item_data or {}
        self.db_type = self.item_data.get("db_type", "postgres")
        self.object_type = self.item_data.get("type", "database")
        self.display_name = (
            self.item_data.get("table_name")
            or self.item_data.get("schema_name")
            or self.item_data.get("database")
            or "backup"
        )

        self._tab_icons: list[str] = []
        self._format_buttons: dict[str, QPushButton] = {}
        self._content_tiles: dict[str, _RadioTile] = {}
        self._footer_summary_label: QLabel | None = None
        self.objects_search: SearchBox | None = None
        self.compression_slider: QSlider | None = None
        self._objects_worker: _BackupObjectsWorker | None = None
        self._objects_status_label: QLabel | None = None

        self.setObjectName("backupDialog")
        self.setWindowTitle(f"Backup - {self.display_name}")
        self.setMinimumWidth(680)
        self.resize(740, 560)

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
        if self.db_type == "postgres":
            self._build_objects_tab()

        main_layout.addWidget(self._build_footer())

        self.setStyleSheet(get_backup_dialog_stylesheet())
        self._refresh_footer_summary()

    def _build_general_tab(self) -> None:
        page, page_layout = self._create_page_container()

        # Target & Output card
        target_card, target_layout = self._create_card("Target & Output")

        process_label = QLabel("Process Name")
        process_label.setObjectName("backupFieldLabel")
        process_hint = QLabel("Optional label to identify this backup job")
        process_hint.setObjectName("backupFieldHint")
        self.process_name_edit = QLineEdit()
        self.process_name_edit.setObjectName("backupInput")
        self.process_name_edit.setPlaceholderText("e.g. nightly_prod_backup")

        target_layout.addWidget(process_label)
        target_layout.addWidget(self.process_name_edit)
        target_layout.addWidget(process_hint)
        target_layout.addSpacing(4)

        file_label = QLabel("Output File")
        file_label.setObjectName("backupFieldLabel")
        target_layout.addWidget(file_label)

        self.filename_edit = QLineEdit()
        self.filename_edit.setObjectName("backupInput")
        self.filename_edit.setText(self._default_backup_path())

        browse_btn = IconButton(get_icon(AppIcons.OPEN_FILE))
        browse_btn.setToolTip("Choose output file location")
        browse_btn.setFixedSize(36, 32)
        browse_btn.clicked.connect(self.browse_file)

        file_row = QHBoxLayout()
        file_row.setSpacing(8)
        file_row.addWidget(self.filename_edit, 1)
        file_row.addWidget(browse_btn)
        target_layout.addLayout(file_row)
        page_layout.addWidget(target_card)

        if self.db_type == "postgres":
            archive_card, archive_layout = self._create_card("Archive Settings")

            format_label = QLabel("Format")
            format_label.setObjectName("backupFieldLabel")
            archive_layout.addWidget(format_label)

            # Keep format_combo synced for backward compatibility
            self.format_combo = QComboBox(archive_card)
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
                btn.clicked.connect(lambda _checked, name=format_name: self.format_combo.setCurrentText(name))
                self._format_group.addButton(btn)
                self._format_buttons[format_name] = btn
                track_layout.addWidget(btn, 1)

            archive_layout.addWidget(track)
            archive_layout.addSpacing(4)

            two_col = QHBoxLayout()
            two_col.setSpacing(14)

            encoding_col = QVBoxLayout()
            encoding_col.setSpacing(5)
            encoding_label = QLabel("Encoding")
            encoding_label.setObjectName("backupFieldLabel")
            self.encoding_combo = QComboBox()
            self.encoding_combo.setObjectName("backupCombo")
            self.encoding_combo.addItems(["UTF8", "SQL_ASCII", "LATIN1"])
            self.encoding_combo.setEditable(True)
            encoding_col.addWidget(encoding_label)
            encoding_col.addWidget(self.encoding_combo)

            role_col = QVBoxLayout()
            role_col.setSpacing(5)
            role_label = QLabel("Role Name")
            role_label.setObjectName("backupFieldLabel")
            self.role_edit = QLineEdit()
            self.role_edit.setObjectName("backupInput")
            self.role_edit.setPlaceholderText("Optional PostgreSQL role")
            role_col.addWidget(role_label)
            role_col.addWidget(self.role_edit)

            two_col.addLayout(encoding_col, 1)
            two_col.addLayout(role_col, 1)
            archive_layout.addLayout(two_col)
            page_layout.addWidget(archive_card)

        page_layout.addStretch()
        self._add_tab(page, "msc.file-text", "General")

    def _build_data_tab(self) -> None:
        page, page_layout = self._create_page_container()

        if self.db_type == "postgres":
            content_card, content_layout = self._create_card("Backup Content")
            hint = QLabel("Choose whether to include table definitions, row data, or both.")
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

            excl_card, excl_layout = self._create_card("Do Not Save (Exclusions)")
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
            page_layout.addWidget(self._create_info_banner("SQLite backups copy the database file directly."))

        page_layout.addStretch()
        self._add_tab(page, "msc.database", "Data Options")

    def _build_query_tab(self) -> None:
        page, page_layout = self._create_page_container()

        if self.db_type == "postgres":
            sql_card, sql_layout = self._create_card("SQL Generation")
            self.clean_check = ToggleSwitch()
            self.inserts_check = ToggleSwitch()
            self.column_inserts_check = ToggleSwitch()
            self.inserts_check.toggled.connect(self._refresh_footer_summary)
            self.column_inserts_check.toggled.connect(self._refresh_footer_summary)

            sql_layout.addWidget(
                self._create_toggle_row(
                    "Include DROP statements (Clean)",
                    "Drop existing database objects before recreating them during restore",
                    self.clean_check,
                )
            )
            sql_layout.addWidget(self._create_divider())
            sql_layout.addWidget(
                self._create_toggle_row(
                    "Use INSERT commands",
                    "Export data as INSERT statements instead of faster COPY commands",
                    self.inserts_check,
                )
            )
            sql_layout.addWidget(self._create_divider())
            sql_layout.addWidget(
                self._create_toggle_row(
                    "Use Column Inserts",
                    "Include explicit column names in each INSERT statement for compatibility",
                    self.column_inserts_check,
                )
            )
            page_layout.addWidget(sql_card)

            page_layout.addWidget(
                self._create_info_banner(
                    "Using INSERT commands with column names improves portability across database "
                    "versions, though restore times may be slower for large tables."
                )
            )
        else:
            page_layout.addWidget(self._create_info_banner("No additional query options apply to SQLite backups."))

        page_layout.addStretch()
        self._add_tab(page, "msc.terminal", "Query Options")

    def _build_options_tab(self) -> None:
        page, page_layout = self._create_page_container()

        if self.db_type == "postgres":
            behavior_card, behavior_layout = self._create_card("Behavior & Security")
            self.verbose_check = ToggleSwitch()
            self.verbose_check.setChecked(True)
            self.verbose_check.toggled.connect(self._refresh_footer_summary)

            self.no_comments_check = ToggleSwitch()
            self.enable_rls_check = ToggleSwitch()
            self.enable_rls_check.setToolTip(
                "Dump only data the user has access to, based on Row Level Security policies."
            )

            behavior_layout.addWidget(
                self._create_toggle_row(
                    "Verbose messages",
                    "Show detailed progress logs while the backup runs",
                    self.verbose_check,
                )
            )
            behavior_layout.addWidget(self._create_divider())
            behavior_layout.addWidget(
                self._create_toggle_row(
                    "Do not save comments",
                    "Exclude SQL comments attached to schemas, tables, and columns",
                    self.no_comments_check,
                )
            )
            behavior_layout.addWidget(self._create_divider())
            behavior_layout.addWidget(
                self._create_toggle_row(
                    "Enable Row Level Security (RLS)",
                    "Export only rows the current user can access under active RLS policies",
                    self.enable_rls_check,
                )
            )
            page_layout.addWidget(behavior_card)

            perf_card, perf_layout = self._create_card("Performance & Filtering")

            comp_row = QHBoxLayout()
            comp_row.setSpacing(14)
            comp_text = QVBoxLayout()
            comp_text.setSpacing(2)
            comp_label = QLabel("Compression")
            comp_label.setObjectName("backupFieldLabel")
            comp_hint = QLabel("0 = no compression (fastest), 9 = maximum compression")
            comp_hint.setObjectName("backupFieldHint")
            comp_text.addWidget(comp_label)
            comp_text.addWidget(comp_hint)

            self.compression_slider = QSlider(Qt.Orientation.Horizontal)
            self.compression_slider.setObjectName("backupSlider")
            self.compression_slider.setRange(0, 9)
            self.compression_slider.setValue(0)
            self.compression_slider.setFixedWidth(150)

            self.compression_spin = QSpinBox()
            self.compression_spin.setObjectName("backupSpin")
            self.compression_spin.setRange(0, 9)
            self.compression_spin.setValue(0)
            self.compression_spin.setFixedWidth(56)

            self.compression_slider.valueChanged.connect(self.compression_spin.setValue)
            self.compression_spin.valueChanged.connect(self.compression_slider.setValue)
            self.compression_spin.valueChanged.connect(self._refresh_footer_summary)

            comp_row.addLayout(comp_text, 1)
            comp_row.addWidget(self.compression_slider)
            comp_row.addWidget(self.compression_spin)
            perf_layout.addLayout(comp_row)

            perf_layout.addWidget(self._create_divider())

            exclude_label = QLabel("Exclude Schemas")
            exclude_label.setObjectName("backupFieldLabel")
            exclude_hint = QLabel("Comma-separated list of schemas to skip (e.g. to avoid permission errors)")
            exclude_hint.setObjectName("backupFieldHint")
            self.exclude_schemas_edit = QLineEdit()
            self.exclude_schemas_edit.setObjectName("backupInput")
            self.exclude_schemas_edit.setPlaceholderText("e.g. schema1, schema2")
            self.exclude_schemas_edit.setToolTip(
                "Comma separated list of schemas to exclude (e.g. to avoid permission denied errors)."
            )

            perf_layout.addWidget(exclude_label)
            perf_layout.addWidget(self.exclude_schemas_edit)
            perf_layout.addWidget(exclude_hint)
            page_layout.addWidget(perf_card)
        elif self.db_type == "sqlite":
            page_layout.addWidget(self._create_info_banner("SQLite backups are direct file copies."))

        page_layout.addStretch()
        self._add_tab(page, "msc.settings", "Options")

    def _build_objects_tab(self) -> None:
        self.objects_tab = QWidget()
        self.objects_tab.setObjectName("backupPage")
        page_layout = QVBoxLayout(self.objects_tab)
        page_layout.setContentsMargins(20, 16, 20, 16)
        page_layout.setSpacing(12)

        page_layout.addWidget(
            self._create_info_banner(
                "Select specific schemas or tables to back up. Leave all unchecked to back up the entire database."
            )
        )

        card = QFrame()
        card.setObjectName("backupCard")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(0, 0, 0, 0)
        card_layout.setSpacing(0)

        toolbar = QFrame()
        toolbar.setObjectName("backupObjectsToolbar")
        toolbar_layout = QHBoxLayout(toolbar)
        toolbar_layout.setContentsMargins(10, 8, 10, 8)
        toolbar_layout.setSpacing(8)

        self.objects_search = SearchBox("Filter schemas or tables...")
        self.objects_search.setMinimumHeight(28)
        self.objects_search.textChanged.connect(self._filter_objects_tree)
        toolbar_layout.addWidget(self.objects_search, 1)

        select_all_btn = QPushButton("Select All")
        select_all_btn.setObjectName("backupGhostBtn")
        select_all_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        select_all_btn.clicked.connect(lambda: self._set_all_objects_checked(True))

        clear_btn = QPushButton("Clear")
        clear_btn.setObjectName("backupGhostBtn")
        clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        clear_btn.clicked.connect(lambda: self._set_all_objects_checked(False))

        toolbar_layout.addWidget(select_all_btn)
        toolbar_layout.addWidget(clear_btn)
        card_layout.addWidget(toolbar)

        self.objects_tree = QTreeWidget()
        self.objects_tree.setObjectName("backupObjectsTree")
        self.objects_tree.setColumnCount(2)
        self.objects_tree.setHeaderHidden(True)
        self.objects_tree.header().setStretchLastSection(False)
        self.objects_tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.objects_tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.objects_tree.setIndentation(16)
        self.objects_tree.setIconSize(QSize(15, 15))
        self.objects_tree.itemChanged.connect(self.handle_item_changed)
        card_layout.addWidget(self.objects_tree, 1)

        self._objects_status_label = QLabel("")
        self._objects_status_label.setObjectName("backupFieldHint")
        self._objects_status_label.setContentsMargins(12, 6, 12, 8)
        self._objects_status_label.hide()
        card_layout.addWidget(self._objects_status_label)

        page_layout.addWidget(card, 1)
        self._add_tab(self.objects_tab, "msc.type-hierarchy", "Objects")
        self.populate_objects_tree()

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

        ok_btn = PrimaryButton("Start Backup")
        ok_btn.setFixedWidth(116)
        ok_btn.clicked.connect(self.handle_accept)

        layout.addWidget(cancel_btn)
        layout.addWidget(ok_btn)
        return footer

    # ── State Sync Helpers ───────────────────────────────────────────
    def _default_backup_path(self) -> str:
        timestamp = datetime.now().strftime("%Y%m%d_%H%M")
        default_ext = ".backup" if self.db_type == "postgres" else ".db"
        settings = QSettings("DBExplorer", "BackupRestore")
        home_dir = os.path.expanduser("~")
        desktop_dir = os.path.join(home_dir, "Desktop")
        if not os.path.exists(desktop_dir):
            desktop_dir = home_dir
        last_dir = settings.value("last_backup_dir", desktop_dir)
        if not os.path.exists(last_dir):
            last_dir = desktop_dir
        return os.path.join(last_dir, f"{self.display_name}_{timestamp}{default_ext}")

    def _update_tab_icons(self, active_index: int) -> None:
        for index, icon_name in enumerate(self._tab_icons):
            color = _TAB_ACTIVE_COLOR if index == active_index else _TAB_INACTIVE_COLOR
            self.tabs.setTabIcon(index, get_icon(icon_name, color=color))

    def _on_format_combo_changed(self, format_text: str) -> None:
        self.update_extension(format_text)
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
            self._footer_summary_label.setText("SQLite direct file copy")
            return

        parts: list[str] = []
        format_text = self.format_combo.currentText()
        ext = _FORMAT_EXT_MAP.get(format_text, "")
        format_detail = f"{format_text} ({ext})" if ext else format_text
        parts.append(f"Format: {format_detail}")
        parts.append(self.content_combo.currentText())
        if hasattr(self, "compression_spin"):
            parts.append(f"Compression: {self.compression_spin.value()}")
        self._footer_summary_label.setText("  ·  ".join(parts))

    def _filter_objects_tree(self, query: str) -> None:
        if not hasattr(self, "objects_tree"):
            return
        needle = query.strip().lower()
        root = self.objects_tree.invisibleRootItem()
        for schema_index in range(root.childCount()):
            schema_item = root.child(schema_index)
            schema_matches = needle in schema_item.text(0).lower()
            any_child_visible = False
            for table_index in range(schema_item.childCount()):
                table_item = schema_item.child(table_index)
                table_matches = not needle or schema_matches or needle in table_item.text(0).lower()
                table_item.setHidden(not table_matches)
                if table_matches:
                    any_child_visible = True
            schema_item.setHidden(bool(needle) and not schema_matches and not any_child_visible)
            if needle and any_child_visible:
                schema_item.setExpanded(True)

    def _set_all_objects_checked(self, checked: bool) -> None:
        if not hasattr(self, "objects_tree"):
            return
        target_state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        self.objects_tree.blockSignals(True)
        root = self.objects_tree.invisibleRootItem()
        for schema_index in range(root.childCount()):
            schema_item = root.child(schema_index)
            if schema_item.isHidden():
                continue
            schema_item.setCheckState(0, target_state)
            for table_index in range(schema_item.childCount()):
                table_item = schema_item.child(table_index)
                if not table_item.isHidden():
                    table_item.setCheckState(0, target_state)
        self.objects_tree.blockSignals(False)

    # ── Actions & Data Extraction ────────────────────────────────────
    def handle_accept(self):
        path = self.filename_edit.text().strip()
        if not path:
            return

        if self.db_type == "postgres":
            _, ext = os.path.splitext(path)
            if not ext:
                new_ext = _FORMAT_EXT_MAP.get(self.format_combo.currentText(), "")
                if new_ext:
                    self.filename_edit.setText(path + new_ext)

        self.accept()

    def browse_file(self):
        file_filter = "Backup Files (*.backup *.sql *.tar);;All Files (*)"
        path, _ = QFileDialog.getSaveFileName(self, "Select Output File", self.filename_edit.text(), file_filter)
        if path:
            self.filename_edit.setText(path)
            settings = QSettings("DBExplorer", "BackupRestore")
            settings.setValue("last_backup_dir", os.path.dirname(path))

    def update_extension(self, format_text):
        path = self.filename_edit.text()
        base, _ = os.path.splitext(path)
        if format_text == "Plain":
            self.filename_edit.setText(base + ".sql")
        elif format_text == "Custom":
            self.filename_edit.setText(base + ".backup")
        elif format_text == "Tar":
            self.filename_edit.setText(base + ".tar")

    def populate_objects_tree(self):
        conn_data = self.item_data.get("conn_data") or self.item_data
        if not conn_data or not (conn_data.get("host") or conn_data.get("dsn")) or self.db_type != "postgres":
            return

        if self._objects_status_label is not None:
            self._objects_status_label.setText("Loading schemas and tables...")
            self._objects_status_label.show()

        self._objects_worker = _BackupObjectsWorker(conn_data, parent=self)
        self._objects_worker.loaded.connect(self._on_objects_loaded)
        self._objects_worker.failed.connect(self._on_objects_failed)
        self._objects_worker.start()

    def _on_objects_loaded(self, schema_map: dict[str, list[str]]) -> None:
        if self._objects_status_label is not None:
            self._objects_status_label.hide()

        self.objects_tree.blockSignals(True)
        self.objects_tree.clear()
        schema_icon = get_icon(AppIcons.SCHEMA)
        table_icon = get_icon(AppIcons.TABLE)

        for schema, tables in schema_map.items():
            schema_item = QTreeWidgetItem(self.objects_tree)
            schema_item.setText(0, schema)
            count_label = "1 table" if len(tables) == 1 else f"{len(tables)} tables"
            schema_item.setText(1, count_label)
            schema_item.setForeground(1, QColor("#64748B"))
            schema_item.setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            schema_item.setIcon(0, schema_icon)
            schema_item.setData(0, Qt.ItemDataRole.UserRole, {"type": "schema", "name": schema})
            schema_item.setFlags(
                schema_item.flags() | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsAutoTristate
            )
            schema_item.setCheckState(0, Qt.CheckState.Unchecked)

            for table in tables:
                table_item = QTreeWidgetItem(schema_item)
                table_item.setText(0, table)
                table_item.setIcon(0, table_icon)
                table_item.setData(
                    0, Qt.ItemDataRole.UserRole, {"type": "table", "schema": schema, "name": table}
                )
                table_item.setFlags(table_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                table_item.setCheckState(0, Qt.CheckState.Unchecked)

        self.objects_tree.blockSignals(False)
        if self.objects_search and self.objects_search.text().strip():
            self._filter_objects_tree(self.objects_search.text())

    def _on_objects_failed(self, title: str, message: str) -> None:
        if self._objects_status_label is not None:
            self._objects_status_label.setText(f"Could not load objects: {title}")
            self._objects_status_label.show()
        if title == "Connection Error":
            QMessageBox.warning(self, title, message)
        else:
            QMessageBox.critical(self, title, message)

    def _stop_objects_worker(self) -> None:
        if self._objects_worker is not None and self._objects_worker.isRunning():
            self._objects_worker.wait(2000)

    def reject(self) -> None:
        self._stop_objects_worker()
        super().reject()

    def accept(self) -> None:
        self._stop_objects_worker()
        super().accept()

    def closeEvent(self, event) -> None:
        self._stop_objects_worker()
        super().closeEvent(event)

    def handle_item_changed(self, item, column):
        if column != 0 or self.objects_tree.signalsBlocked():
            return
        state = item.checkState(column)
        # Only cascade explicit Checked/Unchecked from a schema down to its tables.
        # ItemIsAutoTristate handles child -> parent PartiallyChecked updates natively.
        if item.childCount() > 0 and state != Qt.CheckState.PartiallyChecked:
            self.objects_tree.blockSignals(True)
            for index in range(item.childCount()):
                item.child(index).setCheckState(column, state)
            self.objects_tree.blockSignals(False)

    def get_options(self):
        opts = {
            "filename": self.filename_edit.text(),
            "db_type": self.db_type,
            "object_type": self.object_type,
            "process_name": self.process_name_edit.text().strip(),
        }

        if self.db_type == "postgres":
            selected = []
            root = self.objects_tree.invisibleRootItem()
            for schema_index in range(root.childCount()):
                schema_item = root.child(schema_index)
                if schema_item.checkState(0) == Qt.CheckState.Checked:
                    selected.append(schema_item.data(0, Qt.ItemDataRole.UserRole))
                elif schema_item.checkState(0) == Qt.CheckState.PartiallyChecked:
                    for table_index in range(schema_item.childCount()):
                        table_item = schema_item.child(table_index)
                        if table_item.checkState(0) == Qt.CheckState.Checked:
                            selected.append(table_item.data(0, Qt.ItemDataRole.UserRole))

            opts.update(
                {
                    "format": self.format_combo.currentText().lower(),
                    "encoding": self.encoding_combo.currentText(),
                    "role": self.role_edit.text().strip(),
                    "content": self.content_combo.currentText(),
                    "no_owner": self.no_owner_check.isChecked(),
                    "no_privileges": self.no_privs_check.isChecked(),
                    "no_tablespaces": self.no_tablespaces_check.isChecked(),
                    "clean": self.clean_check.isChecked(),
                    "inserts": self.inserts_check.isChecked(),
                    "column_inserts": self.column_inserts_check.isChecked(),
                    "verbose": self.verbose_check.isChecked(),
                    "no_comments": self.no_comments_check.isChecked(),
                    "enable_row_security": self.enable_rls_check.isChecked(),
                    "compress": self.compression_spin.value(),
                    "exclude_schemas": self.exclude_schemas_edit.text().strip(),
                    "selected_objects": selected,
                }
            )

        return opts
