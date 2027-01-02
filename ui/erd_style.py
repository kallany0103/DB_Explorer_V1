"""Shared stylesheets for the ERD designer toolbar and floating canvas controls."""

ERD_TOOLBAR_STYLE = """
QFrame#erdToolbar {
    background-color: #FFFFFF;
    border: none;
    border-bottom: 1px solid #E2E8F0;
}
QFrame#erdToolbarDivider {
    background-color: #E2E8F0;
    border: none;
}
QFrame#erdToolbar QToolButton {
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 6px;
    color: #334155;
    font-size: 9pt;
    font-weight: 400;
    padding: 0px;
    margin: 0px;
}
QFrame#erdToolbar QToolButton:hover {
    background-color: #F1F5F9;
    border-color: transparent;
}
QFrame#erdToolbar QToolButton:pressed {
    background-color: #E2E8F0;
}
QFrame#erdToolbar QToolButton#erdPanelToggle:checked {
    background-color: #E0F2FE;
    border-color: #BAE6FD;
    color: #0369A1;
}
QFrame#erdToolbar QToolButton#erdPanelToggle:checked:hover {
    background-color: #D0ECFC;
    border-color: #93D5FA;
}
QFrame#erdToolbar QToolButton:disabled {
    color: #94A3B8;
}
QFrame#erdToolbar QToolButton#erdExportButton {
    padding: 0px 20px 0px 8px;
}
QFrame#erdToolbar QToolButton#erdExportButton::menu-indicator {
    image: url(assets/chevron-down.svg);
    subcontrol-position: right center;
    subcontrol-origin: padding;
    right: 6px;
    width: 10px;
    height: 10px;
}
QFrame#erdToolbar QToolButton#erdAutoLayoutButton {
    padding: 0px 8px;
}
"""

ERD_SEARCH_CONTAINER_STYLE = """
QFrame#erdSearchContainer {
    background-color: #F8FAFC;
    border: 1px solid #E2E8F0;
    border-radius: 6px;
}
QFrame#erdSearchContainer:hover {
    border-color: #CBD5E1;
    background-color: #FFFFFF;
}
QFrame#erdSearchContainer[focused="true"] {
    border-color: #38BDF8;
    background-color: #FFFFFF;
}
QLabel#erdSearchIcon {
    background: transparent;
    border: none;
    padding: 0px;
}
QLineEdit#erdSearchBox {
    background: transparent;
    border: none;
    color: #334155;
    font-size: 9pt;
    font-weight: 400;
    padding: 0px;
    margin: 0px;
}
"""

ERD_ZOOM_PILL_STYLE = """
QFrame#erdZoomPill {
    background-color: #FFFFFF;
    border: 1px solid #E2E8F0;
    border-radius: 8px;
}
QFrame#erdZoomDivider {
    background-color: #E2E8F0;
    border: none;
}
QFrame#erdZoomPill QToolButton {
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 6px;
    color: #334155;
    font-size: 8.5pt;
    font-weight: 400;
    padding: 0px;
    min-width: 26px;
    max-width: 26px;
    min-height: 26px;
    max-height: 26px;
}
QFrame#erdZoomPill QToolButton:hover {
    background-color: #F1F5F9;
}
QFrame#erdZoomPill QToolButton:pressed {
    background-color: #E2E8F0;
}
QFrame#erdZoomPill QToolButton#erdZoomResetButton {
    min-width: 44px;
    max-width: 44px;
    padding: 0px 2px;
}
"""
