"""Stylesheet for the redesigned Backup dialog (scoped to avoid QToolTip regressions)."""

from pathlib import Path


def _assets_url(filename: str) -> str:
    assets_dir = Path(__file__).resolve().parent.parent / "assets"
    return (assets_dir / filename).as_posix()


def get_backup_dialog_stylesheet() -> str:
    """Return the scoped QSS stylesheet for ``BackupDialog``."""
    chevron_down = _assets_url("chevron-down.svg")
    tree_chevron_down = _assets_url("tree-chevron-down.svg")
    tree_chevron_right = _assets_url("tree-chevron-right.svg")
    radio_checked = _assets_url("radio-checked.svg")
    radio_unchecked = _assets_url("radio-unchecked.svg")
    radio_hover = _assets_url("radio-unchecked-hover.svg")
    check_white = _assets_url("check-white.svg")

    return f"""
QDialog#backupDialog {{
    background-color: #F6F8FA;
    color: #1F2937;
}}

/* ── Flat Underline Tabs ──────────────────────────────────── */
QTabWidget#backupTabs::pane {{
    border: none;
    background-color: #F6F8FA;
    top: 0px;
}}

QTabWidget#backupTabs QTabBar {{
    background-color: #FFFFFF;
    border-bottom: 1px solid #E5E7EB;
    qproperty-drawBase: 0;
}}

QTabWidget#backupTabs QTabBar::tab {{
    background: transparent;
    color: #64748B;
    border: none;
    border-bottom: 2px solid transparent;
    padding: 10px 14px;
    margin: 0px 2px;
    font-size: 9pt;
    font-weight: 400;
}}

QTabWidget#backupTabs QTabBar::tab:hover {{
    color: #1F2937;
}}

QTabWidget#backupTabs QTabBar::tab:selected {{
    color: #0284C7;
    border-bottom: 2px solid #0284C7;
}}

/* ── Cards & Dividers ─────────────────────────────────────── */
QWidget#backupPage {{
    background-color: #F6F8FA;
}}

QFrame#backupCard {{
    background-color: #FFFFFF;
    border: 1px solid #E2E8F0;
    border-radius: 8px;
}}

QLabel#backupSectionHeader {{
    color: #64748B;
    font-size: 7.5pt;
    font-weight: 400;
    letter-spacing: 0.6px;
    background: transparent;
}}

QLabel#backupFieldLabel {{
    color: #1F2937;
    font-size: 9pt;
    font-weight: 400;
    background: transparent;
}}

QLabel#backupFieldHint {{
    color: #64748B;
    font-size: 8pt;
    font-weight: 400;
    background: transparent;
}}

QFrame#backupDivider {{
    background-color: #F1F5F9;
    border: none;
    min-height: 1px;
    max-height: 1px;
}}

/* ── Inputs, Combos & SpinBox ─────────────────────────────── */
QDialog#backupDialog QLineEdit#backupInput,
QDialog#backupDialog QComboBox#backupCombo,
QDialog#backupDialog QSpinBox#backupSpin {{
    min-height: 32px;
    max-height: 32px;
    border: 1px solid #CBD5E1;
    border-radius: 6px;
    background-color: #FFFFFF;
    color: #1F2937;
    padding: 0px 10px;
    font-size: 9pt;
    font-weight: 400;
}}

QDialog#backupDialog QLineEdit#backupInput:hover,
QDialog#backupDialog QComboBox#backupCombo:hover,
QDialog#backupDialog QSpinBox#backupSpin:hover {{
    border: 1px solid #94A3B8;
}}

QDialog#backupDialog QLineEdit#backupInput:focus,
QDialog#backupDialog QComboBox#backupCombo:focus,
QDialog#backupDialog QSpinBox#backupSpin:focus {{
    border: 1px solid #0284C7;
}}

QDialog#backupDialog QComboBox#backupCombo::drop-down {{
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 24px;
    border: none;
}}

QDialog#backupDialog QComboBox#backupCombo::down-arrow {{
    image: url("{chevron_down}");
    width: 12px;
    height: 12px;
}}

QDialog#backupDialog QComboBox#backupCombo QAbstractItemView {{
    background-color: #FFFFFF;
    border: 1px solid #CBD5E1;
    selection-background-color: #EFF6FF;
    selection-color: #0284C7;
    outline: none;
}}

QDialog#backupDialog QSpinBox#backupSpin {{
    padding-right: 6px;
}}

/* ── Segmented Format Control ─────────────────────────────── */
QFrame#backupSegmentedTrack {{
    background-color: #F1F5F9;
    border: 1px solid #E2E8F0;
    border-radius: 7px;
}}

QPushButton#backupSegmentBtn {{
    background: transparent;
    color: #475569;
    border: 1px solid transparent;
    border-radius: 5px;
    padding: 5px 12px;
    font-size: 9pt;
    font-weight: 400;
}}

QPushButton#backupSegmentBtn:hover {{
    color: #1F2937;
}}

QPushButton#backupSegmentBtn:checked {{
    background-color: #FFFFFF;
    color: #0284C7;
    border: 1px solid #E2E8F0;
}}

/* ── Radio Tile Cards (Data Options) ──────────────────────── */
QFrame#backupRadioTile {{
    background-color: #FFFFFF;
    border: 1px solid #E2E8F0;
    border-radius: 7px;
}}

QFrame#backupRadioTile:hover {{
    border: 1px solid #CBD5E1;
}}

QFrame#backupRadioTile[selected="true"] {{
    background-color: #F0F9FF;
    border: 1px solid #0284C7;
}}

QRadioButton#backupTileRadio {{
    color: #1F2937;
    font-size: 9pt;
    font-weight: 400;
    spacing: 8px;
    background: transparent;
}}

QRadioButton#backupTileRadio::indicator {{
    width: 15px;
    height: 15px;
}}

QRadioButton#backupTileRadio::indicator:unchecked {{
    image: url("{radio_unchecked}");
}}

QRadioButton#backupTileRadio::indicator:unchecked:hover {{
    image: url("{radio_hover}");
}}

QRadioButton#backupTileRadio::indicator:checked {{
    image: url("{radio_checked}");
}}

/* ── Info Callout Banner ──────────────────────────────────── */
QFrame#backupInfoBanner {{
    background-color: #F0F9FF;
    border: 1px solid #BAE6FD;
    border-radius: 7px;
}}

QLabel#backupInfoText {{
    color: #0C4A6E;
    font-size: 8.5pt;
    font-weight: 400;
    background: transparent;
}}

/* ── Compression Slider ───────────────────────────────────── */
QSlider#backupSlider {{
    min-height: 24px;
    background: transparent;
}}

QSlider#backupSlider::groove:horizontal {{
    height: 4px;
    background: #E2E8F0;
    border-radius: 2px;
    margin: 0px 7px;
}}

QSlider#backupSlider::sub-page:horizontal {{
    height: 4px;
    background: #0284C7;
    border-radius: 2px;
}}

QSlider#backupSlider::add-page:horizontal {{
    height: 4px;
    background: #E2E8F0;
    border-radius: 2px;
}}

QSlider#backupSlider::handle:horizontal {{
    background: #0284C7;
    border: none;
    width: 14px;
    height: 14px;
    margin: -5px -7px;
    border-radius: 7px;
}}

QSlider#backupSlider::handle:horizontal:hover {{
    background: #0369A1;
}}

QSlider#backupSlider::handle:horizontal:pressed {{
    background: #075985;
}}

/* ── Objects Card & Tree ──────────────────────────────────── */
QFrame#backupObjectsToolbar {{
    background-color: #F8FAFC;
    border: none;
    border-bottom: 1px solid #E2E8F0;
    border-top-left-radius: 8px;
    border-top-right-radius: 8px;
}}

QPushButton#backupGhostBtn {{
    background: transparent;
    color: #0284C7;
    border: none;
    border-radius: 5px;
    padding: 4px 8px;
    font-size: 8.5pt;
    font-weight: 400;
}}

QPushButton#backupGhostBtn:hover {{
    background-color: #E0F2FE;
}}

QTreeWidget#backupObjectsTree {{
    background-color: #FFFFFF;
    border: none;
    border-bottom-left-radius: 8px;
    border-bottom-right-radius: 8px;
    outline: none;
    font-size: 9pt;
    color: #1F2937;
}}

QTreeWidget#backupObjectsTree::item {{
    height: 29px;
    padding: 0px 8px 0px 1px;
    border-bottom: 1px solid #F1F5F9;
}}

QTreeWidget#backupObjectsTree::item:hover {{
    background-color: #F8FAFC;
}}

QTreeWidget#backupObjectsTree::item:selected {{
    background-color: #F0F9FF;
    color: #0F172A;
}}

QTreeWidget#backupObjectsTree::branch {{
    border-bottom: 1px solid #F1F5F9;
}}

QTreeWidget#backupObjectsTree::branch:has-children:!has-siblings:closed,
QTreeWidget#backupObjectsTree::branch:closed:has-children:has-siblings {{
    image: url("{tree_chevron_right}");
}}

QTreeWidget#backupObjectsTree::branch:open:has-children:!has-siblings,
QTreeWidget#backupObjectsTree::branch:open:has-children:has-siblings {{
    image: url("{tree_chevron_down}");
}}

QTreeWidget#backupObjectsTree::indicator {{
    width: 12px;
    height: 12px;
    border-radius: 3px;
    border: 1px solid #CBD5E1;
    background-color: #FFFFFF;
}}

QTreeWidget#backupObjectsTree::indicator:hover {{
    border: 1px solid #0284C7;
}}

QTreeWidget#backupObjectsTree::indicator:checked {{
    background-color: #0284C7;
    border: 1px solid #0284C7;
    image: url("{check_white}");
}}

QTreeWidget#backupObjectsTree::indicator:indeterminate {{
    background-color: #0284C7;
    border: 1px solid #0284C7;
    image: url("{check_white}");
}}

/* ── Footer Bar ───────────────────────────────────────────── */
QFrame#backupFooter {{
    background-color: #FFFFFF;
    border-top: 1px solid #E5E7EB;
}}

QLabel#backupFooterSummary {{
    color: #64748B;
    font-size: 8.5pt;
    font-weight: 400;
    background: transparent;
}}
"""
