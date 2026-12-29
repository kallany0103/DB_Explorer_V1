from __future__ import annotations

import os
import json
import sqlite3
from typing import Any
from PySide6.QtCore import QRect, QSize, Qt, QSettings, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QIcon, QPainter

from db.connectors import get_connector_icon_path, get_connector_short_label, normalize_connector_code
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
)

import db
from db.metadata.retrieval import get_groups_by_type
from ui.components import CompactButton, ConfirmDialog, PasswordBox
from ui.feature_flags import import_feature_symbol
from ui.icons import get_icon

build_oracle_dsn = import_feature_symbol("connector_oracle", "db.engines.oracle_utils", "build_oracle_dsn")
find_default_tns_admin_dir = import_feature_symbol("connector_oracle", "db.engines.oracle_utils", "find_default_tns_admin_dir")
get_tns_names = import_feature_symbol("connector_oracle", "db.engines.oracle_utils", "get_tns_names")


def create_static_header(title: str) -> QWidget:
    """Creates a permanent form section header with divider line."""
    container = QWidget()
    container.setObjectName("formSectionHeaderContainer")
    layout = QHBoxLayout(container)
    layout.setContentsMargins(0, 8, 0, 4)
    layout.setSpacing(8)

    lbl = QLabel(title)
    lbl.setObjectName("configStaticSectionHeader")

    line = QFrame()
    line.setFrameShape(QFrame.Shape.HLine)
    line.setFrameShadow(QFrame.Shadow.Plain)
    line.setObjectName("formSectionLine")

    layout.addWidget(lbl)
    layout.addWidget(line, 1)
    return container


def make_field_label(text: str) -> QLabel:
    """Creates a consistent, right-aligned form field label."""
    lbl = QLabel(text)
    lbl.setObjectName("formFieldLabel")
    lbl.setFixedWidth(105)
    lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    return lbl


class BaseEngineForm(QWidget):
    """Base class for engine-specific configuration forms."""

    layout_changed = Signal()

    code: str = ""
    title_text: str = ""
    subtitle_text: str = ""
    icon_path: str = ""

    def __init__(
        self,
        type_id: int | None = None,
        group_id: int | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.type_id = type_id
        self.group_id = group_id

        self.main_layout = QVBoxLayout(self)
        self.main_layout.setContentsMargins(8, 4, 16, 8)
        self.main_layout.setSpacing(6)

        self._build_header()
        self._build_general_section()
        self.setup_fields()
        self.main_layout.addStretch()

        if self.type_id:
            self.populate_groups()

    def _build_header(self) -> None:
        header_widget = QWidget()
        header_widget.setObjectName("formTopHeader")
        header_layout = QHBoxLayout(header_widget)
        header_layout.setContentsMargins(0, 0, 0, 8)
        header_layout.setSpacing(10)
        header_layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)

        if self.icon_path:
            icon_lbl = QLabel()
            icon_lbl.setObjectName("formHeaderIcon")
            icon_lbl.setFixedSize(24, 24)
            icon_lbl.setScaledContents(True)
            res_icon = db.resource_path(self.icon_path)
            if os.path.exists(res_icon):
                icon_lbl.setPixmap(QIcon(res_icon).pixmap(24, 24))
            header_layout.addWidget(icon_lbl)

        title_lbl = QLabel(self.title_text)
        title_lbl.setObjectName("formHeaderTitle")
        header_layout.addWidget(title_lbl)

        if self.subtitle_text:
            sub_lbl = QLabel(self.subtitle_text)
            sub_lbl.setObjectName("formHeaderSubtitle")
            header_layout.addWidget(sub_lbl)

        header_layout.addStretch()
        self.main_layout.addWidget(header_widget)

    def _build_general_section(self) -> None:
        self.main_layout.addWidget(create_static_header("GENERAL"))

        self.general_form = QFormLayout()
        self.general_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.general_form.setContentsMargins(0, 0, 0, 0)
        self.general_form.setHorizontalSpacing(14)
        self.general_form.setVerticalSpacing(8)

        self.name_input = QLineEdit()
        self.name_input.setPlaceholderText(f"e.g. {self.code.lower()}-prod")

        self.short_name_input = QLineEdit()
        self.short_name_input.setPlaceholderText(f"e.g. {self.code.lower()}_db")

        # Group dropdown + New Group
        group_widget = QWidget()
        group_layout = QHBoxLayout(group_widget)
        group_layout.setContentsMargins(0, 0, 0, 0)
        group_layout.setSpacing(8)

        self.group_combo = QComboBox()
        self.group_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.group_combo.setMinimumContentsLength(10)
        self.group_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.new_group_btn = CompactButton("New Group")
        self.new_group_btn.clicked.connect(self._create_new_group)

        group_layout.addWidget(self.group_combo, stretch=1)
        group_layout.addWidget(self.new_group_btn)

        self.general_form.addRow(make_field_label("Name"), self.name_input)
        self.general_form.addRow(make_field_label("Short Name"), self.short_name_input)
        self.general_form.addRow(make_field_label("Group"), group_widget)

        self.main_layout.addLayout(self.general_form)

    def set_type_context(self, type_id: int | None, group_id: int | None = None) -> None:
        self.type_id = type_id
        if group_id is not None:
            self.group_id = group_id
        if not self.type_id and self.code:
            from db.metadata.retrieval import get_connection_types
            for t in get_connection_types():
                t_code = str(t.get("code", "")).upper()
                c_code = str(self.code).upper()
                if t_code == c_code or (c_code.startswith("ORACLE") and t_code.startswith("ORACLE")):
                    self.type_id = t.get("id")
                    break
        self.populate_groups()

    def populate_groups(self) -> None:
        self.group_combo.clear()
        if not self.type_id:
            return
        groups = get_groups_by_type(self.type_id)
        for g in groups:
            self.group_combo.addItem(g["name"], g["id"])
        if self.group_id:
            idx = self.group_combo.findData(self.group_id)
            if idx >= 0:
                self.group_combo.setCurrentIndex(idx)

    def _create_new_group(self) -> None:
        if not self.type_id:
            QMessageBox.warning(self, "Warning", "Connection type not defined.")
            return
        name, ok = QInputDialog.getText(self, "New Group", "Enter group name:")
        if ok and name.strip():
            try:
                db.add_connection_group(name.strip(), self.type_id)
                self.populate_groups()
                idx = self.group_combo.findText(name.strip())
                if idx >= 0:
                    self.group_combo.setCurrentIndex(idx)
            except Exception as e:
                QMessageBox.critical(self, "Error", f"Could not create group:\n{e}")

    def setup_fields(self) -> None:
        pass

    def get_data(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "name": self.name_input.text().strip(),
            "short_name": self.short_name_input.text().strip(),
            "connection_group_id": self.group_combo.currentData(),
            "code": self.code,
        }
        if hasattr(self, "_conn_id") and self._conn_id is not None:
            data["id"] = self._conn_id
        return data

    def load_data(self, data: dict[str, Any]) -> None:
        self._conn_id = data.get("id")
        self.name_input.setText(data.get("name", ""))
        self.short_name_input.setText(data.get("short_name", ""))
        gid = data.get("connection_group_id")
        if gid:
            idx = self.group_combo.findData(gid)
            if idx >= 0:
                self.group_combo.setCurrentIndex(idx)

    def validate_inputs(self) -> tuple[bool, str]:
        if not self.name_input.text().strip():
            return False, "Connection Name is required."
        if self.group_combo.currentIndex() == -1:
            return False, "Please select or create a connection group."
        return True, ""

    def validate_for_test(self) -> tuple[bool, str]:
        return self.validate_inputs()

    def test_connection(self) -> tuple[bool, str]:
        return True, "Success"


class OracleEngineForm(BaseEngineForm):
    """Configuration form for Oracle (Direct and TNS)."""

    code = "ORACLE_DB"
    title_text = "Oracle"
    subtitle_text = "Direct (Host, Port, Service/SID) or TNS"
    icon_path = "assets/oracle.svg"

    def __init__(
        self,
        type_id: int | None = None,
        group_id: int | None = None,
        parent: QWidget | None = None,
        show_role: bool = True,
    ) -> None:
        self._show_role = show_role
        super().__init__(type_id=type_id, group_id=group_id, parent=parent)

    def setup_fields(self) -> None:
        self.main_layout.addWidget(create_static_header("SERVER & CREDENTIALS"))

        self.server_form = QFormLayout()
        self.server_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.server_form.setContentsMargins(0, 0, 0, 0)
        self.server_form.setHorizontalSpacing(14)
        self.server_form.setVerticalSpacing(8)

        # Connection Mode
        self.conn_type_combo = QComboBox()
        self.conn_type_combo.addItems([
            "Direct",
            "TNS",
        ])
        self.conn_type_combo.currentIndexChanged.connect(self._on_mode_changed)
        self.server_form.addRow(make_field_label("Connect by"), self.conn_type_combo)

        # Mode 0: Basic Mode
        self.host_input = QLineEdit("localhost")
        self.port_input = QLineEdit("1521")
        self.port_input.setFixedWidth(100)

        # Database Type and Name on 1 clean row
        self.db_type_widget = QWidget()
        db_type_layout = QHBoxLayout(self.db_type_widget)
        db_type_layout.setContentsMargins(0, 0, 0, 0)
        db_type_layout.setSpacing(10)

        self.radio_service = QRadioButton("Service Name")
        self.radio_sid = QRadioButton("SID")
        self.radio_service.setChecked(True)
        self.db_type_group = QButtonGroup(self)
        self.db_type_group.addButton(self.radio_service, 0)
        self.db_type_group.addButton(self.radio_sid, 1)

        self.db_input = QLineEdit()
        self.db_input.setPlaceholderText("e.g. XEPDB1, FREEPDB1, ORCL (use PDB for local XE/FREE)")

        db_type_layout.addWidget(self.radio_service)
        db_type_layout.addWidget(self.radio_sid)
        db_type_layout.addWidget(self.db_input, stretch=1)

        self.server_form.addRow(make_field_label("Host"), self.host_input)
        self.server_form.addRow(make_field_label("Port"), self.port_input)
        self.server_form.addRow(make_field_label("Database"), self.db_type_widget)

        # Mode 1: TNS Mode
        self.tns_dir_widget = QWidget()
        tns_dir_layout = QHBoxLayout(self.tns_dir_widget)
        tns_dir_layout.setContentsMargins(0, 0, 0, 0)
        tns_dir_layout.setSpacing(6)
        self.tns_dir_input = QLineEdit(find_default_tns_admin_dir())
        self.tns_browse_btn = CompactButton("Browse")
        self.tns_browse_btn.setFixedWidth(74)
        self.tns_browse_btn.clicked.connect(self._browse_tns_dir)
        tns_dir_layout.addWidget(self.tns_dir_input, stretch=1)
        tns_dir_layout.addWidget(self.tns_browse_btn)

        self.tns_alias_widget = QWidget()
        tns_alias_layout = QHBoxLayout(self.tns_alias_widget)
        tns_alias_layout.setContentsMargins(0, 0, 0, 0)
        tns_alias_layout.setSpacing(6)
        self.tns_alias_combo = QComboBox()
        self.tns_alias_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.tns_alias_combo.setMinimumContentsLength(15)
        self.tns_alias_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.tns_alias_combo.setEditable(True)
        self.tns_editor_btn = CompactButton("TNSNames Editor")
        self.tns_editor_btn.clicked.connect(self._open_tns_editor)
        self.tns_file_status_lbl = QLabel()
        self.tns_file_status_lbl.setFixedSize(20, 20)
        self.tns_file_status_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        tns_alias_layout.addWidget(self.tns_alias_combo, stretch=1)
        tns_alias_layout.addWidget(self.tns_editor_btn)
        tns_alias_layout.addWidget(self.tns_file_status_lbl)

        self.server_form.addRow(make_field_label("TNS Folder"), self.tns_dir_widget)
        self.server_form.addRow(make_field_label("Database"), self.tns_alias_widget)
        self.tns_dir_input.textChanged.connect(self._populate_tns_aliases)
        self._populate_tns_aliases()

        # Mode row grouping for visibility toggling
        self.basic_rows = [self.host_input, self.port_input, self.db_type_widget]
        self.tns_rows = [self.tns_dir_widget, self.tns_alias_widget]

        # Credentials & Role
        self.user_input = QLineEdit()
        self.user_input.setPlaceholderText("Database username (e.g. SYSTEM)")
        self.password_input = PasswordBox()

        self.role_combo = QComboBox()
        self.role_combo.addItems(["Normal", "SYSDBA", "SYSOPER", "SYSASM"])

        self.server_form.addRow(make_field_label("Username"), self.user_input)
        self.server_form.addRow(make_field_label("Password"), self.password_input)
        if self._show_role:
            self.server_form.addRow(make_field_label("Role"), self.role_combo)

        # Target Preview (kept in memory for dsn generation and testing)
        self.preview_lbl = QLabel()
        self.preview_lbl.setStyleSheet("color: #64748B; font-size: 8pt;")
        self.preview_lbl.setWordWrap(True)

        self.main_layout.addLayout(self.server_form)

        self.use_client_chk = QCheckBox("Connect using Oracle Client  (Optional)")
        self.use_client_chk.setObjectName("oracleClientCheckbox")
        self.use_client_chk.toggled.connect(self._on_client_toggled)
        self.main_layout.addWidget(self.use_client_chk)

        # Group box — hidden until checkbox is checked
        self.client_group = QGroupBox("Installed Clients")
        self.client_group.setObjectName("oracleClientGroup")
        cg_layout = QVBoxLayout(self.client_group)
        cg_layout.setContentsMargins(12, 16, 12, 10)
        cg_layout.setSpacing(8)

        # Row 1: client dropdown + "..." browse button
        client_row = QWidget()
        client_row_layout = QHBoxLayout(client_row)
        client_row_layout.setContentsMargins(0, 0, 0, 0)
        client_row_layout.setSpacing(6)

        self.client_combo = QComboBox()
        self.client_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.client_combo.currentIndexChanged.connect(self._update_sqlnet_status)

        self.client_browse_btn = CompactButton("...")
        self.client_browse_btn.setFixedWidth(28)
        self.client_browse_btn.setToolTip("Browse for an Oracle Client directory")
        self.client_browse_btn.clicked.connect(self._on_browse_client)

        client_row_layout.addWidget(self.client_combo, 1)
        client_row_layout.addWidget(self.client_browse_btn)
        cg_layout.addWidget(client_row)

        # Row 2: "Use this client by default"
        self.use_default_chk = QCheckBox("Use this client by default")
        self.use_default_chk.setObjectName("oracleUseDefaultChk")
        self.use_default_chk.toggled.connect(self._on_use_default_toggled)
        cg_layout.addWidget(self.use_default_chk)

        # Row 3: SQLNET Editor button + live status label
        sqlnet_row = QWidget()
        sqlnet_row_layout = QHBoxLayout(sqlnet_row)
        sqlnet_row_layout.setContentsMargins(0, 0, 0, 0)
        sqlnet_row_layout.setSpacing(8)

        self.sqlnet_btn = CompactButton("SQLNET Editor")
        self.sqlnet_btn.clicked.connect(self._open_sqlnet_editor)

        self.sqlnet_status_lbl = QLabel()
        self.sqlnet_status_lbl.setObjectName("sqlnetStatusIcon")
        self.sqlnet_status_lbl.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)

        sqlnet_row_layout.addWidget(self.sqlnet_btn)
        sqlnet_row_layout.addWidget(self.sqlnet_status_lbl)
        sqlnet_row_layout.addStretch()
        cg_layout.addWidget(sqlnet_row)

        self.main_layout.addWidget(self.client_group)
        self.client_group.hide()

        # Populate detected clients lazily (fast env/PATH scan at form open)
        self._scan_worker = None  # holds WorkerThread ref to prevent GC
        self._populate_clients()

        # Connect preview triggers
        self.radio_service.toggled.connect(self._on_db_type_toggled)
        self.host_input.textChanged.connect(self._update_preview)
        self.port_input.textChanged.connect(self._update_preview)
        self.db_input.textChanged.connect(self._update_preview)
        self.tns_alias_combo.editTextChanged.connect(self._update_preview)
        self.tns_alias_combo.currentIndexChanged.connect(self._update_preview)
        self.role_combo.currentIndexChanged.connect(self._update_preview)
        self._on_mode_changed(self.conn_type_combo.currentIndex())
        self._update_preview()
        self._initialized = True

    def _on_mode_changed(self, index: int) -> None:
        is_direct = (index == 0)
        is_tns = (index == 1)

        for w in self.basic_rows:
            self.server_form.setRowVisible(w, is_direct)
        for w in self.tns_rows:
            self.server_form.setRowVisible(w, is_tns)

        self.use_client_chk.setVisible(is_tns)
        self.client_group.setVisible(is_tns and self.use_client_chk.isChecked())

        self._update_preview()
        self.layout_changed.emit()

    def _on_db_type_toggled(self) -> None:
        if hasattr(self, "db_input"):
            self.db_input.setPlaceholderText(
                "e.g. XEPDB1, FREEPDB1, ORCL (use PDB for local XE/FREE)"
                if self.radio_service.isChecked()
                else "e.g. XE, ORCL (older SID-based instances)"
            )
        self._update_preview()

    def _browse_tns_dir(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Select TNS Admin Directory", self.tns_dir_input.text())
        if folder:
            self.tns_dir_input.setText(folder)
            self._populate_tns_aliases()

    def _populate_tns_aliases(self) -> None:
        from pathlib import Path as _Path
        self.tns_alias_combo.clear()
        tns_dir = self.tns_dir_input.text().strip()
        tns_file_exists = bool(tns_dir) and (_Path(tns_dir) / "tnsnames.ora").is_file()
        if tns_file_exists:
            self.tns_file_status_lbl.setPixmap(get_icon("mdi.check-circle", color="#22c55e").pixmap(14, 14))
            self.tns_file_status_lbl.setStyleSheet("")
            self.tns_file_status_lbl.setToolTip(f"tnsnames.ora found in {tns_dir}")
        else:
            self.tns_file_status_lbl.setPixmap(get_icon("mdi.close-circle", color="#ef4444").pixmap(14, 14))
            self.tns_file_status_lbl.setStyleSheet("")
            tip = f"tnsnames.ora not found in {tns_dir}" if tns_dir else "No TNS folder set"
            self.tns_file_status_lbl.setToolTip(tip)
        aliases = get_tns_names(tns_dir)
        if aliases:
            self.tns_alias_combo.addItems(aliases)

    def _open_tns_editor(self) -> None:
        """Open tnsnames.ora in the system default text editor, or reveal the folder."""
        import subprocess
        from pathlib import Path as _Path
        tns_dir = self.tns_dir_input.text().strip()
        if not tns_dir:
            return
        tns_file = _Path(tns_dir) / "tnsnames.ora"
        if tns_file.is_file():
            subprocess.Popen(["notepad.exe", str(tns_file)])
        else:
            # File missing — open the folder so the user can create it
            subprocess.Popen(["explorer.exe", str(_Path(tns_dir))])

    def _update_preview(self) -> None:
        mode = self.conn_type_combo.currentIndex()
        if mode == 0:
            db_type = "service_name" if self.radio_service.isChecked() else "sid"
            target = build_oracle_dsn(self.host_input.text(), self.port_input.text(), self.db_input.text(), db_type)
        else:
            target = self.tns_alias_combo.currentText().strip()
        self.preview_lbl.setText(target or "(None)")

    def get_data(self) -> dict[str, Any]:
        data = super().get_data()
        mode_idx = self.conn_type_combo.currentIndex()
        conn_mode = "direct" if mode_idx == 0 else "tns"

        use_oracle_client = self.use_client_chk.isChecked() if conn_mode == "tns" else False
        oracle_client_dir = self.client_combo.currentData() or "" if use_oracle_client else ""

        config_dict = {
            "use_oracle_client": use_oracle_client,
            "oracle_client_dir": oracle_client_dir,
            "database_type": "service_name" if self.radio_service.isChecked() else "sid",
            "tns_admin": self.tns_dir_input.text().strip(),
            "tns_alias": self.tns_alias_combo.currentText().strip(),
            "connection_mode": conn_mode,
        }

        data.update({
            "connection_mode": conn_mode,
            "host": self.host_input.text().strip(),
            "port": self.port_input.text().strip(),
            "database": self.db_input.text().strip() if mode_idx == 0 else self.tns_alias_combo.currentText().strip(),
            "database_type": "service_name" if self.radio_service.isChecked() else "sid",
            "tns_admin": self.tns_dir_input.text().strip(),
            "tns_alias": self.tns_alias_combo.currentText().strip(),
            "dsn": self.preview_lbl.text().strip(),
            "user": self.user_input.text().strip(),
            "password": self.password_input.text(),
            "role": self.role_combo.currentText() if self._show_role else "Normal",
            "use_oracle_client": use_oracle_client,
            "oracle_client_dir": oracle_client_dir,
            "config_json": json.dumps(config_dict),
        })
        return data

    def load_data(self, data: dict[str, Any]) -> None:
        super().load_data(data)
        if "config_json" in data and isinstance(data["config_json"], str) and data["config_json"].strip():
            try:
                cfg = json.loads(data["config_json"])
                if isinstance(cfg, dict):
                    merged = dict(cfg)
                    merged.update(data)
                    data = merged
            except Exception:
                pass
        self.host_input.setText(data.get("host", "localhost"))
        self.port_input.setText(str(data.get("port") or 1521))
        self.db_input.setText(data.get("database", ""))
        self.user_input.setText(data.get("user", ""))
        self.password_input.setText(data.get("password", ""))

        if data.get("database_type") == "sid" or data.get("oracle_db_type") == "sid":
            self.radio_sid.setChecked(True)
        else:
            self.radio_service.setChecked(True)

        role = data.get("role", "Normal")
        ridx = self.role_combo.findText(role)
        if ridx >= 0:
            self.role_combo.setCurrentIndex(ridx)

        mode = data.get("connection_mode")
        dsn = data.get("dsn", "")
        if not mode and dsn:
            from db.engines.oracle_utils import parse_oracle_dsn
            parsed = parse_oracle_dsn(dsn)
            parsed_mode = parsed.get("mode", "basic")
            if parsed_mode == "basic" and parsed.get("host"):
                mode = "direct"
                self.host_input.setText(parsed["host"])
                self.port_input.setText(str(parsed.get("port") or 1521))
                self.db_input.setText(parsed.get("database") or "")
                if parsed.get("db_type") == "sid":
                    self.radio_sid.setChecked(True)
                else:
                    self.radio_service.setChecked(True)
            elif parsed_mode == "tns":
                mode = "tns"
                self.tns_alias_combo.setEditText(parsed.get("database") or dsn)
            else:
                mode = "direct"

        if not mode:
            mode = "direct"

        if mode == "tns":
            self.conn_type_combo.setCurrentIndex(1)
            tns_dir = data.get("tns_admin") or data.get("config_dir") or ""
            if tns_dir:
                self.tns_dir_input.setText(tns_dir)
            tns_alias = data.get("tns_alias") or (data.get("database") if data.get("connection_mode") == "tns" else "")
            if tns_alias:
                self.tns_alias_combo.setEditText(tns_alias)
        else:
            self.conn_type_combo.setCurrentIndex(0)
        self._update_preview()

        # Restore Oracle Client selection
        use_oracle_client = bool(data.get("use_oracle_client")) or str(data.get("driver_mode", "")).lower() == "thick"
        oracle_client_dir = data.get("oracle_client_dir", "")
        if use_oracle_client or oracle_client_dir:
            self.use_client_chk.setChecked(True)
            if oracle_client_dir:
                self._select_or_add_client(oracle_client_dir)
            # Check if saved dir matches the persisted default
            settings = QSettings("DBExplorer", "OracleClient")
            default_dir = settings.value("default_client_dir", "")
            if oracle_client_dir and oracle_client_dir == default_dir:
                self.use_default_chk.setChecked(True)
        self.layout_changed.emit()

    def get_effective_dsn(self) -> str:
        return self.preview_lbl.text().strip()

    # ------------------------------------------------------------------
    # Oracle Client helpers
    # ------------------------------------------------------------------

    def _on_client_toggled(self, checked: bool) -> None:
        """Show/hide the Installed Clients group box and auto-expand / scroll into view."""
        is_tns = (self.conn_type_combo.currentIndex() == 1)
        self.client_group.setVisible(checked and is_tns)
        self._update_sqlnet_status()
        self.layout_changed.emit()
        if checked and is_tns:
            QTimer.singleShot(50, self._ensure_client_section_visible)

    def _ensure_client_section_visible(self) -> None:
        """Scroll the containing QScrollArea so the Installed Clients section is visible."""
        if not self.use_client_chk.isChecked():
            return

        parent = self.parentWidget()
        scroll_area = None
        while parent:
            if isinstance(parent, QScrollArea):
                scroll_area = parent
                break
            parent = parent.parentWidget()

        if scroll_area:
            scroll_area.ensureWidgetVisible(self.client_group, 0, 20)

    def _populate_clients(self) -> None:
        """Scan for installed Oracle clients and fill the combo.

        Uses QThreadPool so the slow drive-scan does not block the UI.
        Shows a placeholder item while scanning.
        """
        from db.engines.oracle_utils import scan_oracle_client_dirs
        from workers.task_runner import run_task

        self.client_combo.clear()
        self.client_combo.addItem("Scanning…", None)
        self.client_combo.setEnabled(False)
        self.client_browse_btn.setEnabled(False)

        self._scan_worker = run_task(
            scan_oracle_client_dirs,
            on_success=lambda clients: self._on_scan_done(clients, None),
            on_error=lambda error: self._on_scan_done(None, error),
            parent=self,
        )

    def _on_scan_done(self, clients: list | None, error: Exception | None) -> None:
        """Populate the combo once the background scan has finished."""
        from db.engines.oracle_utils import normalize_client_path

        self.client_combo.clear()
        self.client_combo.setEnabled(True)
        self.client_browse_btn.setEnabled(True)

        if error or not clients:
            self.client_combo.addItem("(No Oracle clients detected)", None)
            return

        settings = QSettings("DBExplorer", "OracleClient")
        default_dir = settings.value("default_client_dir", "")
        default_idx = -1

        for i, c in enumerate(clients):
            label = c["label"]
            self.client_combo.addItem(label, c["path"])
            if default_dir and normalize_client_path(c["path"]) == normalize_client_path(default_dir):
                default_idx = i

        if default_idx >= 0:
            self.client_combo.setCurrentIndex(default_idx)
            self.use_default_chk.setChecked(True)

        self._update_sqlnet_status()

    def _select_or_add_client(self, client_dir: str) -> None:
        """Select a client dir in the combo, adding it as a custom entry if not found."""
        from db.engines.oracle_utils import get_oci_dll_version, normalize_client_path

        norm_target = normalize_client_path(client_dir)
        for i in range(self.client_combo.count()):
            data = self.client_combo.itemData(i)
            if data and normalize_client_path(data) == norm_target:
                self.client_combo.setCurrentIndex(i)
                return

        # Not found — add as custom entry
        from db.engines.oracle_utils import get_registered_oracle_homes, get_pe_architecture
        from pathlib import Path as _Path
        norm_target = normalize_client_path(client_dir)
        reg_label = next(
            (h["home_name"] for h in get_registered_oracle_homes()
             if normalize_client_path(h["path"]) == norm_target),
            None,
        )
        if reg_label:
            label = reg_label
        else:
            dll_ver = get_oci_dll_version(client_dir)
            label = f"Oracle Client - {dll_ver}" if dll_ver else "Oracle Client (Custom)"
        p = _Path(client_dir)
        oci_f = (p / "bin" / "oci.dll") if (p / "bin" / "oci.dll").is_file() else (p / "oci.dll")
        if oci_f.is_file() and get_pe_architecture(oci_f) == "32-bit":
            label = f"{label} (32-bit - Not Supported)"
        elif oci_f.is_file() and get_pe_architecture(oci_f) == "64-bit":
            label = f"{label} (64-bit)"
        self.client_combo.insertItem(0, label, client_dir)
        self.client_combo.setCurrentIndex(0)

    def _on_browse_client(self) -> None:
        """Let the user browse for a custom Oracle Client directory."""
        from db.engines.oracle_utils import is_valid_oracle_client_dir

        folder = QFileDialog.getExistingDirectory(
            self,
            "Select Oracle Client Directory",
            self.client_combo.currentData() or "",
        )
        if not folder:
            return

        is_valid, missing = is_valid_oracle_client_dir(folder)
        if not is_valid:
            is_arch_issue = any("architecture" in m.lower() or "bit" in m.lower() for m in missing)
            if is_arch_issue:
                title = "32-bit Oracle Client Not Supported"
                msg = (
                    "The selected Oracle Client is 32-bit and cannot be used with this 64-bit application.\n\n"
                    "• Uncheck 'Connect using Oracle Client' — TNS connections work without any client installed.\n"
                    "• Or configure a 64-bit Oracle Client (e.g. 64-bit Oracle Instant Client)."
                )
            else:
                title = "Invalid Oracle Client Directory"
                msg = (
                    "The selected directory does not appear to be a valid Oracle Client.\n\n"
                    "Missing: " + ", ".join(missing)
                    + "\n\nPlease select a valid 64-bit Oracle Client or ORACLE_HOME bin directory."
                )
            QMessageBox.warning(self, title, msg)
            return

        self._select_or_add_client(folder)
        self._update_sqlnet_status()

    def _on_use_default_toggled(self, checked: bool) -> None:
        """Persist or remove the default Oracle Client path in QSettings."""
        settings = QSettings("DBExplorer", "OracleClient")
        if checked:
            path = self.client_combo.currentData() or ""
            settings.setValue("default_client_dir", path)
        else:
            settings.remove("default_client_dir")

    def _get_current_client_dir(self) -> str:
        """Return the selected client directory, or empty string if thick mode is off."""
        if not self.use_client_chk.isChecked():
            return ""
        return self.client_combo.currentData() or ""

    def _update_sqlnet_status(self) -> None:
        """Update status label based on whether sqlnet.ora exists for the selected client."""
        if not hasattr(self, "sqlnet_status_lbl") or not self.use_client_chk.isChecked():
            return
        from db.engines.oracle_utils import get_client_sqlnet_path

        client_dir = self._get_current_client_dir()
        if not client_dir:
            self.sqlnet_status_lbl.setText("")
            return

        sqlnet_path = get_client_sqlnet_path(client_dir)
        if sqlnet_path.is_file():
            self.sqlnet_status_lbl.setText("Configured")
            self.sqlnet_status_lbl.setStyleSheet(
                "color: #16a34a; font-size: 8pt; font-weight: 500;"
            )
            self.sqlnet_status_lbl.setToolTip(f"sqlnet.ora found:\n{sqlnet_path}")
        else:
            self.sqlnet_status_lbl.setText("Default (optional)")
            self.sqlnet_status_lbl.setStyleSheet(
                "color: #64748B; font-size: 8pt;"
            )
            self.sqlnet_status_lbl.setToolTip(
                f"sqlnet.ora is optional and not present.\nExpected at: {sqlnet_path}\nClick SQLNET Editor to create custom settings if needed."
            )

    def _open_sqlnet_editor(self) -> None:
        """Open the SQLNET Editor dialog for the currently selected client."""
        from dialogs.connections.sqlnet_editor_dialog import SqlnetEditorDialog
        from db.engines.oracle_utils import get_client_sqlnet_path

        client_dir = self._get_current_client_dir()
        if not client_dir:
            QMessageBox.warning(
                self, "No Client Selected", "Please select an Oracle Client directory first."
            )
            return

        sqlnet_path = get_client_sqlnet_path(client_dir)
        dlg = SqlnetEditorDialog(sqlnet_path, parent=self)
        if dlg.exec():
            self._update_sqlnet_status()

    def validate_inputs(self) -> tuple[bool, str]:
        ok, msg = super().validate_inputs()
        if not ok:
            return ok, msg
        if not self.preview_lbl.text().strip():
            return False, "Target connection string or host/service name is required."
        if (
            self.conn_type_combo.currentIndex() == 1
            and self.use_client_chk.isChecked()
        ):
            client_dir = self.client_combo.currentData()
            if not client_dir:
                return (
                    False,
                    "No Oracle Client directory is selected.\n\n"
                    "• Uncheck 'Connect using Oracle Client' — a local client is not required for most connections.\n"
                    "• Or click '...' to select an Oracle Instant Client directory."
                )
            from db.engines.oracle_utils import is_valid_oracle_client_dir
            is_valid, missing = is_valid_oracle_client_dir(client_dir)
            if not is_valid:
                is_arch = any("bit" in m.lower() or "architecture" in m.lower() for m in missing)
                if is_arch:
                    return (
                        False,
                        "The selected Oracle Client is 32-bit and cannot be used with this 64-bit application.\n\n"
                        "• Uncheck 'Connect using Oracle Client' — TNS connections work without any client installed.\n"
                        "• Or select a 64-bit Oracle Client directory."
                    )
                return (
                    False,
                    "The selected Oracle Client directory is invalid:\n"
                    + "\n".join(f"• {m}" for m in missing)
                )
        return True, ""

    def test_connection(self) -> tuple[bool, str]:
        ok, msg = self.validate_inputs()
        if not ok:
            return False, msg
        d = self.get_data()
        from db.engines.oracle_utils import test_oracle_connection_isolated
        return test_oracle_connection_isolated(d)


class PostgresEngineForm(BaseEngineForm):
    """Configuration form for PostgreSQL."""

    code = "POSTGRES"
    title_text = "PostgreSQL"
    subtitle_text = "Host, port, user and password"
    icon_path = "assets/postgresql.svg"

    def setup_fields(self) -> None:
        self.main_layout.addWidget(create_static_header("SERVER & CREDENTIALS"))

        self.server_form = QFormLayout()
        self.server_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.server_form.setContentsMargins(0, 0, 0, 0)
        self.server_form.setHorizontalSpacing(14)
        self.server_form.setVerticalSpacing(8)

        self.host_input = QLineEdit("localhost")
        self.port_input = QLineEdit("5432")
        self.port_input.setFixedWidth(100)

        self.db_input = QLineEdit()
        self.db_input.setPlaceholderText("e.g. postgres, app_db")
        self.user_input = QLineEdit("postgres")
        self.password_input = PasswordBox()

        self.server_form.addRow(make_field_label("Host"), self.host_input)
        self.server_form.addRow(make_field_label("Port"), self.port_input)
        self.server_form.addRow(make_field_label("Database"), self.db_input)
        self.server_form.addRow(make_field_label("User"), self.user_input)
        self.server_form.addRow(make_field_label("Password"), self.password_input)

        self.main_layout.addLayout(self.server_form)

    def get_data(self) -> dict[str, Any]:
        data = super().get_data()
        data.update({
            "host": self.host_input.text().strip(),
            "port": self.port_input.text().strip(),
            "database": self.db_input.text().strip(),
            "user": self.user_input.text().strip(),
            "password": self.password_input.text(),
        })
        return data

    def load_data(self, data: dict[str, Any]) -> None:
        super().load_data(data)
        self.host_input.setText(data.get("host", "localhost"))
        self.port_input.setText(str(data.get("port") or 5432))
        self.db_input.setText(data.get("database", ""))
        self.user_input.setText(data.get("user", "postgres"))
        self.password_input.setText(data.get("password", ""))

    def test_connection(self) -> tuple[bool, str]:
        import psycopg2
        d = self.get_data()
        try:
            conn = psycopg2.connect(
                host=d["host"],
                port=int(d["port"] or 5432),
                database=d["database"] or "postgres",
                user=d["user"],
                password=d["password"],
                connect_timeout=5,
            )
            conn.close()
            return True, "Connected successfully to PostgreSQL!"
        except Exception as e:
            return False, str(e)


class SQLiteEngineForm(BaseEngineForm):
    """Configuration form for SQLite."""

    code = "SQLITE"
    title_text = "SQLite"
    subtitle_text = "Local file database (.db, .sqlite, .sqlite3)"
    icon_path = "assets/sqlite.svg"

    def setup_fields(self) -> None:
        self.main_layout.addWidget(create_static_header("DATABASE FILE"))

        self.server_form = QFormLayout()
        self.server_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.server_form.setContentsMargins(0, 0, 0, 0)
        self.server_form.setHorizontalSpacing(14)
        self.server_form.setVerticalSpacing(8)

        path_widget = QWidget()
        path_layout = QHBoxLayout(path_widget)
        path_layout.setContentsMargins(0, 0, 0, 0)
        path_layout.setSpacing(8)

        self.path_input = QLineEdit()
        self.path_input.setPlaceholderText("Full path to .db, .sqlite, or .sqlite3 file")
        self.browse_btn = CompactButton("Browse")
        self.browse_btn.clicked.connect(self._browse_file)

        path_layout.addWidget(self.path_input, stretch=1)
        path_layout.addWidget(self.browse_btn)

        self.server_form.addRow(make_field_label("Database Path"), path_widget)
        self.main_layout.addLayout(self.server_form)

    def _browse_file(self) -> None:
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "Select SQLite Database",
            "",
            "SQLite Databases (*.db *.sqlite *.sqlite3);;All Files (*)",
        )
        if file_path:
            self.path_input.setText(file_path)

    def get_data(self) -> dict[str, Any]:
        data = super().get_data()
        data.update({"db_path": self.path_input.text().strip()})
        return data

    def load_data(self, data: dict[str, Any]) -> None:
        super().load_data(data)
        self.path_input.setText(data.get("db_path") or data.get("file_path") or "")

    def validate_inputs(self) -> tuple[bool, str]:
        ok, msg = super().validate_inputs()
        if not ok:
            return ok, msg
        if not self.path_input.text().strip():
            return False, "Database file path is required."
        return True, ""

    def test_connection(self) -> tuple[bool, str]:
        path = self.path_input.text().strip()
        if not os.path.exists(path):
            return False, f"File does not exist: {path}"
        try:
            conn = sqlite3.connect(f"file:{path}?mode=rw", uri=True)
            conn.close()
            return True, "Connected successfully to SQLite database!"
        except Exception as e:
            return False, str(e)


class ServiceNowEngineForm(BaseEngineForm):
    """Configuration form for ServiceNow."""

    code = "SERVICENOW"
    title_text = "ServiceNow"
    subtitle_text = "Instance tables via REST / OAuth"
    icon_path = "assets/servicenow.svg"

    def setup_fields(self) -> None:
        self.main_layout.addWidget(create_static_header("SERVER & CREDENTIALS"))

        self.server_form = QFormLayout()
        self.server_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        self.server_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.server_form.setContentsMargins(0, 0, 0, 0)
        self.server_form.setHorizontalSpacing(14)
        self.server_form.setVerticalSpacing(8)

        self.instance_url_input = QLineEdit()
        self.instance_url_input.setMinimumWidth(0)
        self.instance_url_input.setPlaceholderText("e.g. dev12345 or https://dev12345.service-now.com")

        self.auth_type_combo = QComboBox()
        self.auth_type_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.auth_type_combo.setMinimumWidth(0)
        self.auth_type_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.auth_type_combo.addItem("Basic Authentication (User / Password)", "basic")
        self.auth_type_combo.addItem("OAuth 2.0 (Client ID / Client Secret)", "oauth")
        self.auth_type_combo.currentIndexChanged.connect(self._on_auth_type_changed)

        self.user_label = make_field_label("User")
        self.user_input = QLineEdit()
        self.user_input.setMinimumWidth(0)
        self.user_input.setPlaceholderText("Instance admin or integration user")

        self.password_label = make_field_label("Password")
        self.password_input = PasswordBox()
        self.password_input.setMinimumWidth(0)

        self.client_id_label = make_field_label("Client ID")
        self.client_id_input = QLineEdit()
        self.client_id_input.setMinimumWidth(0)
        self.client_id_input.setPlaceholderText("OAuth Client ID from ServiceNow instance")

        self.client_secret_label = make_field_label("Client Secret")
        self.client_secret_input = PasswordBox()
        self.client_secret_input.setMinimumWidth(0)

        self.server_form.addRow(make_field_label("Instance URL"), self.instance_url_input)
        self.server_form.addRow(make_field_label("Auth Method"), self.auth_type_combo)
        self.server_form.addRow(self.user_label, self.user_input)
        self.server_form.addRow(self.password_label, self.password_input)
        self.server_form.addRow(self.client_id_label, self.client_id_input)
        self.server_form.addRow(self.client_secret_label, self.client_secret_input)

        self.main_layout.addLayout(self.server_form)

        # Initialize field visibility based on default auth type
        self._on_auth_type_changed()

    def _format_instance_url(self) -> None:
        raw = self.instance_url_input.text().strip()
        if raw:
            from db.engines.servicenow_metadata import _normalize_instance_url
            self.instance_url_input.setText(_normalize_instance_url(raw))

    def _on_auth_type_changed(self) -> None:
        is_oauth = self.auth_type_combo.currentData() == "oauth"
        self.user_label.setVisible(not is_oauth)
        self.user_input.setVisible(not is_oauth)
        self.password_label.setVisible(not is_oauth)
        self.password_input.setVisible(not is_oauth)
        self.client_id_label.setVisible(is_oauth)
        self.client_id_input.setVisible(is_oauth)
        self.client_secret_label.setVisible(is_oauth)
        self.client_secret_input.setVisible(is_oauth)

    def get_data(self) -> dict[str, Any]:
        data = super().get_data()
        from db.engines.servicenow_metadata import _normalize_instance_url
        auth_type = self.auth_type_combo.currentData() or "basic"
        data.update({
            "instance_url": _normalize_instance_url(self.instance_url_input.text().strip()),
            "auth_type": auth_type,
            "user": self.user_input.text().strip(),
            "password": self.password_input.text(),
            "client_id": self.client_id_input.text().strip(),
            "client_secret": self.client_secret_input.text(),
        })
        return data

    def load_data(self, data: dict[str, Any]) -> None:
        super().load_data(data)
        self.instance_url_input.setText(data.get("instance_url", ""))
        auth_type = (data.get("auth_type") or "basic").lower()
        idx = self.auth_type_combo.findData(auth_type)
        if idx >= 0:
            self.auth_type_combo.setCurrentIndex(idx)
        else:
            self.auth_type_combo.setCurrentIndex(0)
        self.user_input.setText(data.get("user", ""))
        self.password_input.setText(data.get("password", ""))
        self.client_id_input.setText(data.get("client_id", ""))
        self.client_secret_input.setText(data.get("client_secret", ""))
        self._on_auth_type_changed()

    def validate_inputs(self) -> tuple[bool, str]:
        ok, msg = super().validate_inputs()
        if not ok:
            return ok, msg
        url = self.instance_url_input.text().strip()
        if not url:
            return False, "Instance URL is required."
        auth_type = self.auth_type_combo.currentData() or "basic"
        if auth_type == "oauth":
            if not self.client_id_input.text().strip():
                return False, "OAuth Client ID is required."
            if not self.client_secret_input.text():
                return False, "OAuth Client Secret is required."
        else:
            if not self.user_input.text().strip():
                return False, "ServiceNow User is required."
        return True, ""

    def test_connection(self) -> tuple[bool, str]:
        try:
            from db.engines.servicenow_metadata import test_servicenow_connection
            return test_servicenow_connection(self.get_data())
        except Exception as e:
            return False, str(e)


class SalesforceEngineForm(BaseEngineForm):
    """Configuration form for Salesforce PODs."""

    code = "SALESFORCE"
    title_text = "Salesforce"
    subtitle_text = "SObjects via REST / Bulk API"
    icon_path = "assets/salesforce.svg"

    def setup_fields(self) -> None:
        self.main_layout.addWidget(create_static_header("ORG & CREDENTIALS"))

        self.server_form = QFormLayout()
        self.server_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        self.server_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.server_form.setContentsMargins(0, 0, 0, 0)
        self.server_form.setHorizontalSpacing(14)
        self.server_form.setVerticalSpacing(8)

        self.auth_method_combo = QComboBox()
        self.auth_method_combo.addItems([
            "OAuth 2.0 (Client Credentials)",
            "Username & Password",
        ])
        self.auth_method_combo.currentIndexChanged.connect(self._on_auth_method_changed)

        self.instance_url_input = QLineEdit()
        self.instance_url_input.setMinimumWidth(0)
        self.instance_url_input.setPlaceholderText("e.g. mycompany.my.salesforce.com or login")

        self.user_input = QLineEdit()
        self.user_input.setMinimumWidth(0)
        self.user_input.setPlaceholderText("Salesforce username (email)")

        self.password_input = PasswordBox()
        self.password_input.setMinimumWidth(0)

        self.token_input = PasswordBox()
        self.token_input.setMinimumWidth(0)

        self.client_id_input = QLineEdit()
        self.client_id_input.setMinimumWidth(0)
        self.client_id_input.setPlaceholderText("Connected App Consumer Key")

        self.client_secret_input = PasswordBox()
        self.client_secret_input.setMinimumWidth(0)

        self.server_form.addRow(make_field_label("Auth Method"), self.auth_method_combo)
        self.server_form.addRow(make_field_label("Instance / Domain"), self.instance_url_input)
        self.server_form.addRow(make_field_label("Username"), self.user_input)
        self.server_form.addRow(make_field_label("Password"), self.password_input)
        self.server_form.addRow(make_field_label("Security Token"), self.token_input)
        self.server_form.addRow(make_field_label("Consumer Key"), self.client_id_input)
        self.server_form.addRow(make_field_label("Consumer Secret"), self.client_secret_input)
        self.main_layout.addLayout(self.server_form)
        self._on_auth_method_changed(0)

    def _on_auth_method_changed(self, index: int) -> None:
        is_oauth = index == 0
        for widget in (self.user_input, self.password_input, self.token_input):
            widget.setVisible(not is_oauth)
            lbl = self.server_form.labelForField(widget)
            if lbl:
                lbl.setVisible(not is_oauth)
        for widget in (self.client_id_input, self.client_secret_input):
            widget.setVisible(is_oauth)
            lbl = self.server_form.labelForField(widget)
            if lbl:
                lbl.setVisible(is_oauth)

    def get_data(self) -> dict[str, Any]:
        data = super().get_data()
        is_oauth = self.auth_method_combo.currentIndex() == 0
        instance_url = self.instance_url_input.text().strip() or "login"
        user = "" if is_oauth else self.user_input.text().strip()
        password = "" if is_oauth else self.password_input.text()
        security_token = "" if is_oauth else self.token_input.text().strip()
        client_id = self.client_id_input.text().strip() if is_oauth else ""
        client_secret = self.client_secret_input.text() if is_oauth else ""
        auth_type = "oauth_client_credentials" if is_oauth else "password"
        data.update({
            "host": instance_url,
            "instance_url": instance_url,
            "user": user,
            "password": password,
            "security_token": security_token,
            "client_id": client_id,
            "client_secret": client_secret,
            "auth_type": auth_type,
            "config_json": {
                "instance_url": instance_url,
                "user": user,
                "security_token": security_token,
                "client_id": client_id,
                "client_secret": client_secret,
                "auth_type": auth_type,
            },
        })
        return data

    def load_data(self, data: dict[str, Any]) -> None:
        super().load_data(data)
        cfg = data.get("config_json")
        if isinstance(cfg, str) and cfg.strip():
            try:
                import json
                cfg = json.loads(cfg)
            except Exception:
                cfg = {}
        elif not isinstance(cfg, dict):
            cfg = {}
        extra = data.get("additional_params") if isinstance(data.get("additional_params"), dict) else {}

        instance_url = data.get("instance_url") or data.get("host") or cfg.get("instance_url") or extra.get("instance_url") or ""
        username = data.get("user") or data.get("username") or cfg.get("user") or extra.get("user") or ""
        password = data.get("password") or cfg.get("password") or extra.get("password") or ""
        token = data.get("security_token") or cfg.get("security_token") or extra.get("security_token") or ""
        client_id = data.get("client_id") or cfg.get("client_id") or extra.get("client_id") or ""
        client_secret = data.get("client_secret") or cfg.get("client_secret") or extra.get("client_secret") or ""
        auth_type = data.get("auth_type") or cfg.get("auth_type") or extra.get("auth_type") or ""

        is_oauth = auth_type == "oauth_client_credentials" or bool(client_id and client_secret and not username)
        self.auth_method_combo.setCurrentIndex(0 if is_oauth else 1)
        self._on_auth_method_changed(0 if is_oauth else 1)

        self.instance_url_input.setText(str(instance_url))
        self.user_input.setText(str(username))
        self.password_input.setText(str(password))
        self.token_input.setText(str(token))
        self.client_id_input.setText(str(client_id))
        self.client_secret_input.setText(str(client_secret))

    def validate_inputs(self) -> tuple[bool, str]:
        ok, msg = super().validate_inputs()
        if not ok:
            return ok, msg
        if self.auth_method_combo.currentIndex() == 0:
            if not self.client_id_input.text().strip():
                return False, "Consumer Key is required."
            if not self.client_secret_input.text():
                return False, "Consumer Secret is required."
            return True, ""
        if not self.user_input.text().strip():
            return False, "Username is required."
        if not self.password_input.text():
            return False, "Password is required."
        return True, ""

    def test_connection(self) -> tuple[bool, str]:
        try:
            from db.engines.salesforce_metadata import test_salesforce_connection
            is_oauth = self.auth_method_combo.currentIndex() == 0
            return test_salesforce_connection(
                instance_url=self.instance_url_input.text().strip() or "login",
                username="" if is_oauth else self.user_input.text().strip(),
                password="" if is_oauth else self.password_input.text(),
                security_token="" if is_oauth else self.token_input.text().strip(),
                client_id=self.client_id_input.text().strip() if is_oauth else "",
                client_secret=self.client_secret_input.text() if is_oauth else "",
            )
        except Exception as e:
            return False, str(e)


class CSVEngineForm(BaseEngineForm):
    """Configuration form for CSV DataStore."""

    code = "CSV"
    title_text = "CSV"
    subtitle_text = "Query .csv files in a local directory"
    icon_path = "assets/csv.svg"

    def setup_fields(self) -> None:
        self.main_layout.addWidget(create_static_header("DATASTORE DIRECTORY"))

        self.server_form = QFormLayout()
        self.server_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.server_form.setContentsMargins(0, 0, 0, 0)
        self.server_form.setHorizontalSpacing(14)
        self.server_form.setVerticalSpacing(8)

        path_widget = QWidget()
        path_layout = QHBoxLayout(path_widget)
        path_layout.setContentsMargins(0, 0, 0, 0)
        path_layout.setSpacing(8)

        self.path_input = QLineEdit()
        self.path_input.setPlaceholderText("Directory containing .csv files")
        self.path_input.textChanged.connect(self._update_csv_preview)
        self.browse_btn = CompactButton("Browse")
        self.browse_btn.clicked.connect(self._browse_folder)

        path_layout.addWidget(self.path_input, stretch=1)
        path_layout.addWidget(self.browse_btn)

        self.csv_preview_lbl = QLabel("")
        self.csv_preview_lbl.setWordWrap(True)
        self.csv_preview_lbl.setStyleSheet("color: #64748B; font-size: 8.5pt;")

        self.server_form.addRow(make_field_label("CSV Folder"), path_widget)
        self.server_form.addRow(QLabel(""), self.csv_preview_lbl)
        self.main_layout.addLayout(self.server_form)

    def _update_csv_preview(self, text: str) -> None:
        folder = text.strip()
        if not folder:
            self.csv_preview_lbl.setText("")
            self.csv_preview_lbl.setToolTip("")
            return
        if not os.path.isdir(folder):
            self.csv_preview_lbl.setText("Folder not found.")
            self.csv_preview_lbl.setStyleSheet("color: #DC2626; font-size: 8.5pt;")
            self.csv_preview_lbl.setToolTip("")
            return
        try:
            csvs = sorted(
                f for f in os.listdir(folder)
                if f.lower().endswith(".csv") and os.path.isfile(os.path.join(folder, f))
            )
        except Exception:
            csvs = []
        if not csvs:
            self.csv_preview_lbl.setText("No .csv files found in this folder.")
            self.csv_preview_lbl.setStyleSheet("color: #D97706; font-size: 8.5pt;")
            self.csv_preview_lbl.setToolTip("")
            return
        preview = ", ".join(csvs[:4])
        if len(csvs) > 4:
            preview += f", +{len(csvs) - 4} more"
        self.csv_preview_lbl.setText(f"{len(csvs)} CSV file(s): {preview}")
        self.csv_preview_lbl.setStyleSheet("color: #059669; font-size: 8.5pt;")
        self.csv_preview_lbl.setToolTip("\n".join(csvs))

    def _browse_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self, "Select CSV Folder", self.path_input.text().strip() or ""
        )
        if folder:
            self.path_input.setText(folder)

    def get_data(self) -> dict[str, Any]:
        data = super().get_data()
        data.update({"db_path": self.path_input.text().strip()})
        return data

    def load_data(self, data: dict[str, Any]) -> None:
        super().load_data(data)
        self.path_input.setText(data.get("db_path") or data.get("file_path") or "")

    def validate_inputs(self) -> tuple[bool, str]:
        ok, msg = super().validate_inputs()
        if not ok:
            return ok, msg
        if not self.path_input.text().strip():
            return False, "CSV directory path is required."
        return True, ""

    def test_connection(self) -> tuple[bool, str]:
        try:
            conn = db.create_csv_connection(self.get_data())
            if conn:
                conn.close()
                return True, "CSV connection verified successfully!"
            return False, "Failed to verify CSV connection."
        except Exception as e:
            return False, str(e)


class ExcelEngineForm(BaseEngineForm):
    """Configuration form for Excel (.xlsx) workbooks or directories."""

    code = "EXCEL"
    title_text = "Excel"
    subtitle_text = "Query .xlsx workbooks or a directory of Excel files"
    icon_path = "assets/excel.svg"

    def setup_fields(self) -> None:
        self.main_layout.addWidget(create_static_header("EXCEL SOURCE"))

        self.server_form = QFormLayout()
        self.server_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.server_form.setContentsMargins(0, 0, 0, 0)
        self.server_form.setHorizontalSpacing(14)
        self.server_form.setVerticalSpacing(8)

        path_widget = QWidget()
        path_layout = QHBoxLayout(path_widget)
        path_layout.setContentsMargins(0, 0, 0, 0)
        path_layout.setSpacing(6)

        self.path_input = QLineEdit()
        self.path_input.setPlaceholderText("Path to .xlsx file or directory")
        self.path_input.textChanged.connect(self._update_excel_preview)
        self.browse_file_btn = CompactButton("File")
        self.browse_file_btn.clicked.connect(self._browse_file)
        self.browse_dir_btn = CompactButton("Folder")
        self.browse_dir_btn.clicked.connect(self._browse_folder)

        path_layout.addWidget(self.path_input, stretch=1)
        path_layout.addWidget(self.browse_file_btn)
        path_layout.addWidget(self.browse_dir_btn)

        self.excel_preview_lbl = QLabel("")
        self.excel_preview_lbl.setWordWrap(True)
        self.excel_preview_lbl.setStyleSheet("color: #64748B; font-size: 8.5pt;")

        self.server_form.addRow(make_field_label("Excel Path"), path_widget)
        self.server_form.addRow(QLabel(""), self.excel_preview_lbl)
        self.main_layout.addLayout(self.server_form)

    def _update_excel_preview(self, text: str) -> None:
        target = text.strip()
        if not target:
            self.excel_preview_lbl.setText("")
            self.excel_preview_lbl.setToolTip("")
            return
        if not os.path.exists(target):
            self.excel_preview_lbl.setText("File or folder not found.")
            self.excel_preview_lbl.setStyleSheet("color: #DC2626; font-size: 8.5pt;")
            self.excel_preview_lbl.setToolTip("")
            return
        try:
            from db.engines.duckdb_manager import _discover_excel_sheets
            sheets = _discover_excel_sheets(target)
        except Exception as exc:
            self.excel_preview_lbl.setText(str(exc))
            self.excel_preview_lbl.setStyleSheet("color: #D97706; font-size: 8.5pt;")
            self.excel_preview_lbl.setToolTip("")
            return
        names = [v for v, _, _ in sheets]
        preview = ", ".join(names[:4])
        if len(names) > 4:
            preview += f", +{len(names) - 4} more"
        self.excel_preview_lbl.setText(f"{len(names)} sheet(s): {preview}")
        self.excel_preview_lbl.setStyleSheet("color: #059669; font-size: 8.5pt;")
        self.excel_preview_lbl.setToolTip("\n".join(names))

    def _browse_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Select Excel Workbook", self.path_input.text().strip() or "", "Excel Files (*.xlsx *.xlsm);;All Files (*)"
        )
        if path:
            self.path_input.setText(path)

    def _browse_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self, "Select Excel Folder", self.path_input.text().strip() or ""
        )
        if folder:
            self.path_input.setText(folder)

    def get_data(self) -> dict[str, Any]:
        data = super().get_data()
        path = self.path_input.text().strip()
        data.update({"db_path": path, "file_path": path})
        return data

    def load_data(self, data: dict[str, Any]) -> None:
        super().load_data(data)
        self.path_input.setText(data.get("db_path") or data.get("file_path") or "")

    def validate_inputs(self) -> tuple[bool, str]:
        ok, msg = super().validate_inputs()
        if not ok:
            return ok, msg
        if not self.path_input.text().strip():
            return False, "Excel file or directory path is required."
        return True, ""

    def test_connection(self) -> tuple[bool, str]:
        ok, msg, _ms = db.test_data_source_connection({"source_type": "EXCEL", **self.get_data()})
        return ok, msg


def _normalize_compare_key(text: str) -> str:
    return "".join(ch for ch in text.lower() if ch.isalnum())


class _UDPSourceItemDelegate(QStyledItemDelegate):
    """Renders UDP source rows with clear primary/secondary visual hierarchy and right-elision."""

    ROW_HEIGHT = 34
    ICON_SIZE = 18
    H_PAD = 8
    GAP = 8

    def sizeHint(self, option: QStyleOptionViewItem, index) -> QSize:
        base = super().sizeHint(option, index)
        return QSize(base.width(), self.ROW_HEIGHT)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:
        meta = index.data(Qt.ItemDataRole.UserRole) or {}
        name = str(meta.get("name") or index.data(Qt.ItemDataRole.DisplayRole) or "")
        alias = str(meta.get("alias") or "")
        type_label = str(meta.get("type_label") or "")
        icon: QIcon | None = index.data(Qt.ItemDataRole.DecorationRole)

        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        rect = option.rect.adjusted(2, 1, -2, -1)
        if selected:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#EFF6FF"))
            painter.drawRoundedRect(rect, 4, 4)
        elif hovered:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#F8FAFC"))
            painter.drawRoundedRect(rect, 4, 4)

        # Subtle row divider when unselected
        if not selected:
            painter.setPen(QColor("#F1F5F9"))
            painter.drawLine(option.rect.left() + self.H_PAD, option.rect.bottom(), option.rect.right() - self.H_PAD, option.rect.bottom())

        x = rect.left() + self.H_PAD
        if isinstance(icon, QIcon) and not icon.isNull():
            iy = rect.top() + (rect.height() - self.ICON_SIZE) // 2
            icon.paint(painter, QRect(x, iy, self.ICON_SIZE, self.ICON_SIZE))
            x += self.ICON_SIZE + self.GAP

        # Right-aligned muted type label
        base_font = QFont(option.font)
        base_font.setWeight(QFont.Weight.Normal)
        meta_font = QFont(base_font)
        if base_font.pointSizeF() > 0:
            meta_font.setPointSizeF(max(7.5, base_font.pointSizeF() - 0.5))

        meta_fm = QFontMetrics(meta_font)
        name_fm = QFontMetrics(base_font)

        right_edge = rect.right() - self.H_PAD
        type_w = meta_fm.horizontalAdvance(type_label) if type_label else 0
        if type_label:
            type_rect = QRect(right_edge - type_w, rect.top(), type_w, rect.height())
            painter.setFont(meta_font)
            painter.setPen(QColor("#3B82F6") if selected else QColor("#64748B"))
            painter.drawText(type_rect, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, type_label)
            right_edge -= type_w + self.GAP * 2

        avail_w = max(0, right_edge - x)
        name_color = QColor("#1D4ED8") if selected else QColor("#111827")
        alias_color = QColor("#60A5FA") if selected else QColor("#6B7280")

        if alias and avail_w > 0:
            sep = " · "
            sep_w = meta_fm.horizontalAdvance(sep)
            alias_w = meta_fm.horizontalAdvance(alias)
            name_w = name_fm.horizontalAdvance(name)
            if name_w + sep_w + alias_w <= avail_w:
                painter.setFont(base_font)
                painter.setPen(name_color)
                painter.drawText(QRect(x, rect.top(), name_w + 1, rect.height()), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, name)
                x += name_w
                painter.setFont(meta_font)
                painter.setPen(alias_color)
                painter.drawText(QRect(x, rect.top(), sep_w + alias_w + 1, rect.height()), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, f"{sep}{alias}")
            else:
                # Prioritize the primary name; elide cleanly with no horizontal scroll.
                elided_name = name_fm.elidedText(name, Qt.TextElideMode.ElideRight, avail_w)
                painter.setFont(base_font)
                painter.setPen(name_color)
                painter.drawText(QRect(x, rect.top(), avail_w, rect.height()), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, elided_name)
        elif avail_w > 0:
            elided_name = name_fm.elidedText(name, Qt.TextElideMode.ElideRight, avail_w)
            painter.setFont(base_font)
            painter.setPen(name_color)
            painter.drawText(QRect(x, rect.top(), avail_w, rect.height()), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, elided_name)

        painter.restore()


class UDSEngineForm(BaseEngineForm):
    """Configuration form for Unified Data Plane (UDP) workspaces."""

    code = "UDP"
    title_text = "Unified Data Plane"
    subtitle_text = "Federate multiple databases and files in one workspace"
    icon_path = "assets/unified_data_source.svg"

    def setup_fields(self) -> None:
        self._pending_sources: list[dict[str, Any]] = []
        self._short_edited = False

        self.name_input.setPlaceholderText("e.g. Analytics UDP")
        self.short_name_input.setPlaceholderText("e.g. analytics_udp")
        self.name_input.textChanged.connect(self._on_name_changed)
        self.short_name_input.textEdited.connect(self._on_short_edited)

        self.main_layout.addWidget(create_static_header("DATA SOURCES"))

        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(0, 0, 0, 4)
        btn_row.setSpacing(6)

        self.add_source_btn = CompactButton("Add Data Source")
        self.add_source_btn.setIcon(get_icon("msc.add", color="#2563EB"))
        self.add_source_btn.setIconSize(QSize(14, 14))
        self.add_source_btn.clicked.connect(self._on_add_source)

        self.edit_source_btn = CompactButton("Edit")
        self.edit_source_btn.setIcon(get_icon("msc.edit", color="#475569"))
        self.edit_source_btn.setIconSize(QSize(14, 14))
        self.edit_source_btn.setEnabled(False)
        self.edit_source_btn.clicked.connect(self._on_edit_source)

        self.remove_source_btn = CompactButton("Remove")
        self.remove_source_btn.setIcon(get_icon("msc.trash", color="#DC2626"))
        self.remove_source_btn.setIconSize(QSize(14, 14))
        self.remove_source_btn.setEnabled(False)
        self.remove_source_btn.clicked.connect(self._on_remove_source)

        btn_row.addWidget(self.add_source_btn)
        btn_row.addWidget(self.edit_source_btn)
        btn_row.addWidget(self.remove_source_btn)
        btn_row.addStretch(1)
        self.main_layout.addLayout(btn_row)

        self.sources_list = QListWidget()
        self.sources_list.setObjectName("udsFormSourcesList")
        self.sources_list.setIconSize(QSize(18, 18))
        self.sources_list.setUniformItemSizes(True)
        self.sources_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.sources_list.setMouseTracking(True)
        self.sources_list.setItemDelegate(_UDPSourceItemDelegate(self.sources_list))
        self.sources_list.setMinimumHeight(110)
        self.sources_list.setMaximumHeight(160)
        self.sources_list.currentRowChanged.connect(lambda _row: self._update_source_actions())
        self.sources_list.itemDoubleClicked.connect(lambda _item: self._on_edit_source())
        self.main_layout.addWidget(self.sources_list)

        self.sources_hint_lbl = QLabel()
        self.sources_hint_lbl.setObjectName("udsSourcesHint")
        self.sources_hint_lbl.setStyleSheet("QLabel#udsSourcesHint { color: #6b7280; font-size: 8.5pt; }")
        self.main_layout.addWidget(self.sources_hint_lbl)
        self._update_sources_hint()

    def _on_name_changed(self, text: str) -> None:
        if not self._short_edited:
            self.short_name_input.setText(db.sanitize_sql_alias(text) if text.strip() else "")

    def _on_short_edited(self, _text: str) -> None:
        self._short_edited = bool(self.short_name_input.text().strip())

    def _update_source_actions(self) -> None:
        has_selection = 0 <= self.sources_list.currentRow() < len(self._pending_sources)
        self.edit_source_btn.setEnabled(has_selection)
        self.remove_source_btn.setEnabled(has_selection)

    def _update_sources_hint(self) -> None:
        count = len(self._pending_sources)
        if count == 0:
            self.sources_hint_lbl.setText("Optional: add sources now or later from the explorer.")
        elif count == 1:
            self.sources_hint_lbl.setText("1 data source added. Double-click to edit.")
        else:
            self.sources_hint_lbl.setText(f"{count} data sources added. Double-click to edit.")

    def _extract_source_meta(self, src: dict[str, Any]) -> tuple[str, str, str, str]:
        stype = normalize_connector_code(src.get("source_type") or "POSTGRES")
        type_label = get_connector_short_label(stype)
        dname = src.get("display_name") or src.get("name") or src.get("alias") or type_label
        raw_alias = (src.get("alias") or src.get("source_name") or "").strip()
        show_alias = (
            raw_alias
            if raw_alias and _normalize_compare_key(raw_alias) != _normalize_compare_key(dname)
            else ""
        )
        return stype, dname, show_alias, type_label

    def _format_source_label(self, src: dict[str, Any]) -> str:
        _stype, dname, show_alias, type_label = self._extract_source_meta(src)
        if show_alias:
            return f"{dname} ({type_label} · {show_alias})"
        return f"{dname} ({type_label})"

    def _refresh_sources_list(self) -> None:
        self.sources_list.clear()
        for src in self._pending_sources:
            stype, dname, show_alias, type_label = self._extract_source_meta(src)
            item = QListWidgetItem(dname)
            item.setData(
                Qt.ItemDataRole.UserRole,
                {
                    "name": dname,
                    "alias": show_alias,
                    "type_label": type_label,
                },
            )
            full_alias = (src.get("alias") or src.get("source_name") or "").strip()
            tooltip_lines = [f"Name: {dname}", f"Type: {type_label}"]
            if full_alias:
                tooltip_lines.append(f"SQL Alias: {full_alias}")
            item.setToolTip("\n".join(tooltip_lines))
            icon_rel = get_connector_icon_path(stype) or "assets/unified_data_source.svg"
            icon_path = db.resource_path(icon_rel)
            if os.path.exists(icon_path):
                item.setIcon(QIcon(icon_path))
            self.sources_list.addItem(item)
        self._update_source_actions()
        self._update_sources_hint()

    def _on_add_source(self) -> None:
        uds_source_dlg_cls = import_feature_symbol(
            "unified_data_source",
            "dialogs.connections.uds_source_dialog",
            "UDSSourceDialog",
        )
        if uds_source_dlg_cls is None:
            QMessageBox.warning(self, "Unavailable", "UDP support is disabled.")
            return
        dialog = uds_source_dlg_cls(self, existing_sources=self._pending_sources)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._pending_sources.append(dialog.getData())
            self._refresh_sources_list()
            self.sources_list.setCurrentRow(len(self._pending_sources) - 1)

    def _on_edit_source(self) -> None:
        row = self.sources_list.currentRow()
        if not (0 <= row < len(self._pending_sources)):
            return
        uds_source_dlg_cls = import_feature_symbol(
            "unified_data_source",
            "dialogs.connections.uds_source_dialog",
            "UDSSourceDialog",
        )
        if uds_source_dlg_cls is None:
            QMessageBox.warning(self, "Unavailable", "UDP support is disabled.")
            return
        others = [s for idx, s in enumerate(self._pending_sources) if idx != row]
        dialog = uds_source_dlg_cls(
            self,
            conn_data=self._pending_sources[row],
            is_editing=True,
            existing_sources=others,
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._pending_sources[row] = dialog.getData()
            self._refresh_sources_list()
            self.sources_list.setCurrentRow(row)

    def _on_remove_source(self) -> None:
        row = self.sources_list.currentRow()
        if not (0 <= row < len(self._pending_sources)):
            return
        src = self._pending_sources[row]
        dname = src.get("display_name") or src.get("name") or src.get("alias") or "this data source"
        confirm = ConfirmDialog(
            title="Remove Data Source",
            message=(
                f"Remove '{dname}' from this Unified Data Plane (UDP) workspace?\n\n"
                "Your original connection will not be deleted."
            ),
            confirm_text="Remove",
            cancel_text="Cancel",
            kind="danger",
            parent=self,
        )
        if confirm.exec() != QDialog.DialogCode.Accepted:
            return
        self._pending_sources.pop(row)
        self._refresh_sources_list()
        if self._pending_sources:
            self.sources_list.setCurrentRow(min(row, len(self._pending_sources) - 1))

    def validate_for_test(self) -> tuple[bool, str]:
        if not self._pending_sources:
            return False, "Add at least one data source to test the connection."
        return True, ""

    def get_data(self) -> dict[str, Any]:
        data = super().get_data()
        name = data.get("name", "")
        short_name = db.sanitize_sql_alias(data.get("short_name") or name)
        cfg = {
            "memory_limit": "Auto",
            "threads": "Auto",
            "collapse_main_schema": True,
        }
        data.update(
            {
                "short_name": short_name,
                "memory_limit": "Auto",
                "threads": "Auto",
                "collapse_main_schema": True,
                "config_json": json.dumps(cfg),
                "pending_sources": list(self._pending_sources),
            }
        )
        return data

    def load_data(self, data: dict[str, Any]) -> None:
        super().load_data(data)
        self._short_edited = bool(data.get("short_name"))
        self._pending_sources = list(data.get("usf_data_sources") or data.get("pending_sources") or [])
        self._refresh_sources_list()

    def test_connection(self) -> tuple[bool, str]:
        sources = list(self._pending_sources)
        if not sources:
            return False, "Add at least one data source to test the connection."

        results: list[str] = []
        passed = 0
        for src in sources:
            label = self._format_source_label(src)
            try:
                ok, msg, elapsed_ms = db.test_data_source_connection(src)
            except Exception as exc:
                ok, msg, elapsed_ms = False, str(exc), 0.0

            if ok:
                passed += 1
                latency = f" ({elapsed_ms:.0f} ms)" if elapsed_ms else ""
                results.append(f"OK — {label}{latency}")
            else:
                detail = (msg or "Connection failed.").strip()
                results.append(f"Failed — {label}: {detail}")

        total = len(sources)
        if passed == total:
            header = f"All {total} data source(s) connected successfully."
            return True, f"{header}\n\n" + "\n".join(results)
        header = f"{passed} of {total} data source(s) connected."
        return False, f"{header}\n\n" + "\n".join(results)
