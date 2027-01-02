from ui.icons import get_icon, AppIcons


from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout,
    QToolButton, QMenu, QMessageBox, QDialog,
    QFrame, QLabel, QLineEdit, QProgressBar, QStackedWidget,
    QGraphicsDropShadowEffect
)
from PySide6.QtGui import QAction, QTransform, QColor, QUndoStack, QKeySequence, QShortcut
from PySide6.QtCore import Qt, QSize, QTimer, QPointF

from ui.erd_style import ERD_TOOLBAR_STYLE, ERD_SEARCH_CONTAINER_STYLE, ERD_ZOOM_PILL_STYLE
from ui.menu_style import apply_menu_style

from widgets.erd.items.table_item import ERDTableItem
from widgets.erd.items.connection_item import ERDConnectionItem
from widgets.erd.items.note_item import ERDNoteItem
from widgets.erd.items.entity_item import ERDEntityItem
from widgets.erd.items.weak_entity_item import ERDWeakEntityItem
from widgets.erd.items.attribute_item import ERDAttributeItem
from widgets.erd.items.relationship_diamond_item import ERDRelationshipDiamondItem
from widgets.erd.items.subject_area_item import ERDSubjectAreaItem
from widgets.erd.scene import ERDScene
from widgets.erd.view import ERDView
from widgets.erd.property_panel import PropertyPanel
from widgets.erd.palette import ERDPalette
from widgets.erd.dialogs import TableDesignerDialog, RelationDesignerDialog
from widgets.erd.commands import AddTableCommand, AddConnectionCommand, AddNoteCommand
from widgets.erd.model import DEFAULT_SCHEMA, normalize_entity
from widgets.erd.sql_generator import SQLPreviewDialog, generate_sql_script, DialectPickerDialog
from widgets.erd.layout_engine import auto_layout as _auto_layout
from widgets.erd.serialization import (
    serialize_view_state as _serialize_view_state_fn,
    restore_view_state as _restore_view_state_fn,
    create_free_item_from_state as _create_free_item_from_state_fn,
    serialize_free_item as _serialize_free_item_fn,
    save_erd as _save_erd,
    load_erd_file as _load_erd_file,
    save_as_image as _save_as_image,
)
from workers.connection_workers import AvailableSchemasWorker




class ERDWidget(QWidget):
    feature_key = "erd_designer"

    def __init__(self, schema_data, parent=None, loading=False, conn_data=None):
        super().__init__(parent)
        self.schema_data = schema_data
        self._loading = loading
        self.conn_data = conn_data
        self.notes_data = []
        self.view_state_data = None
        self.undo_stack = QUndoStack(self)
        self._available_schemas_cache = None
        self._schema_worker = None
        self._drop_item_data_resolver = None
        self.initUI()
        self._start_schema_prefetch()
        
    def initUI(self) -> None:
        """Assemble the main layout: toolbar, content area, and initial data load."""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.toolbar = QFrame(self)
        self.toolbar.setObjectName("erdToolbar")
        self.toolbar.setFixedHeight(40)
        self.toolbar.setStyleSheet(ERD_TOOLBAR_STYLE)

        self._toolbar_layout = QHBoxLayout(self.toolbar)
        self._toolbar_layout.setContentsMargins(10, 0, 10, 0)
        self._toolbar_layout.setSpacing(2)

        self._build_toolbar_file_export_group()
        layout.addWidget(self.toolbar)
        self._build_content_area(layout)
        self.load_schema()
        self.auto_layout()
        self._build_toolbar_edit_and_right_groups()

    def _add_toolbar_divider(self) -> None:
        """Add a crisp 1px vertically centered divider between toolbar groups."""
        divider = QFrame(self.toolbar)
        divider.setObjectName("erdToolbarDivider")
        divider.setFixedSize(1, 18)
        self._toolbar_layout.addSpacing(6)
        self._toolbar_layout.addWidget(divider, 0, Qt.AlignmentFlag.AlignVCenter)
        self._toolbar_layout.addSpacing(6)

    def _add_icon_button(self, action: QAction, object_name: str | None = None) -> QToolButton:
        """Wrap a QAction in a crisp fixed 28x28 ghost QToolButton."""
        button = QToolButton(self.toolbar)
        if object_name:
            button.setObjectName(object_name)
        button.setDefaultAction(action)
        button.setIconSize(QSize(16, 16))
        button.setFixedSize(28, 28)
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._toolbar_layout.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)
        return button

    def _build_toolbar_file_export_group(self) -> None:
        """Add left-anchored file open/save and consolidated Export dropdown."""
        open_action = QAction(get_icon(AppIcons.OPEN_FILE, color='#475569'), "Open ERD (.erd)", self)
        open_action.setShortcut("Ctrl+O")
        open_action.triggered.connect(self.load_erd_file)
        self._add_icon_button(open_action)

        save_action = QAction(get_icon(AppIcons.SAVE, color='#475569'), "Save ERD (.erd)", self)
        save_action.setShortcut("Ctrl+S")
        save_action.triggered.connect(self.save_erd)
        self._add_icon_button(save_action)

        self._add_toolbar_divider()

        export_menu = QMenu(self)
        apply_menu_style(export_menu, compact=True)
        export_png = QAction(get_icon("msc.file-media", color='#475569'), "Export as PNG", self)
        export_png.triggered.connect(lambda: self.save_as_image("png"))
        export_menu.addAction(export_png)
        export_svg = QAction(get_icon("msc.symbol-misc", color='#475569'), "Export as SVG", self)
        export_svg.triggered.connect(lambda: self.save_as_image("svg"))
        export_menu.addAction(export_svg)
        export_pdf = QAction(get_icon("msc.file-pdf", color='#475569'), "Export as PDF", self)
        export_pdf.triggered.connect(lambda: self.save_as_image("pdf"))
        export_menu.addAction(export_pdf)

        self.export_button = QToolButton(self.toolbar)
        self.export_button.setObjectName("erdExportButton")
        self.export_button.setIcon(get_icon("msc.cloud-upload", color='#475569'))
        self.export_button.setIconSize(QSize(16, 16))
        self.export_button.setText("Export")
        self.export_button.setFixedHeight(28)
        self.export_button.setToolTip("Export diagram")
        self.export_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.export_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.export_button.setMenu(export_menu)
        self.export_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._toolbar_layout.addWidget(self.export_button, 0, Qt.AlignmentFlag.AlignVCenter)

    def _build_content_area(self, layout: QVBoxLayout) -> None:
        """Build scene, view, palette, canvas stack, and property panel."""
        self.scene = ERDScene(self)
        self.scene.undo_stack = self.undo_stack
        self.view = ERDView(self.scene, self)
        content_layout = QHBoxLayout()
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(0)
        self.palette = ERDPalette(self)
        content_layout.addWidget(self.palette)
        self.view_container = QWidget()
        self.view_layout = QVBoxLayout(self.view_container)
        self.view_layout.setContentsMargins(0, 0, 0, 0)
        self.view_layout.addWidget(self.view)
        self._canvas_stack = QStackedWidget()
        self._canvas_stack.addWidget(self._build_loading_overlay())
        self._canvas_stack.addWidget(self.view_container)
        self._canvas_stack.setCurrentIndex(0 if self._loading else 1)
        content_layout.addWidget(self._canvas_stack, 1)
        layout.addLayout(content_layout)
        self.property_panel = PropertyPanel(self.view, self.view_container)
        self.property_panel.hide()
        self.view_container.installEventFilter(self)
        self._build_zoom_pill()
        self.view.viewport_changed.connect(self._update_zoom_display)
        self.view.tree_item_dropped.connect(self._on_tree_item_dropped)

    def _build_toolbar_edit_and_right_groups(self) -> None:
        """Add undo/redo, auto-layout on the left and search/view tools on the right."""
        self._add_toolbar_divider()

        self.undo_action = self.undo_stack.createUndoAction(self, "Undo")
        self.undo_action.setIcon(get_icon(AppIcons.UNDO, color='#475569'))
        self.undo_action.setShortcut("Ctrl+Z")
        self._add_icon_button(self.undo_action)

        self.redo_action = self.undo_stack.createRedoAction(self, "Redo")
        self.redo_action.setIcon(get_icon(AppIcons.REDO, color='#475569'))
        self.redo_action.setShortcut("Ctrl+Y")
        self._add_icon_button(self.redo_action)

        self._add_toolbar_divider()

        auto_layout_action = QAction(get_icon("msc.sparkle", color='#475569'), "Auto Layout", self)
        auto_layout_action.setToolTip("Auto Layout (Ctrl+Alt+L)")
        auto_layout_action.setShortcut("Alt+Ctrl+L")
        auto_layout_action.triggered.connect(self.auto_layout)
        self.auto_layout_button = QToolButton(self.toolbar)
        self.auto_layout_button.setObjectName("erdAutoLayoutButton")
        self.auto_layout_button.setDefaultAction(auto_layout_action)
        self.auto_layout_button.setIconSize(QSize(16, 16))
        self.auto_layout_button.setFixedHeight(28)
        self.auto_layout_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.auto_layout_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._toolbar_layout.addWidget(self.auto_layout_button, 0, Qt.AlignmentFlag.AlignVCenter)

        self._toolbar_layout.addStretch(1)

        self._build_inline_search()
        self._add_toolbar_divider()
        self._build_toolbar_visibility_group()
        self._build_toolbar_advanced_group()

    def _build_inline_search(self) -> None:
        """Add a vertically centered inline table search input to the toolbar."""
        self.search_container = QFrame(self.toolbar)
        self.search_container.setObjectName("erdSearchContainer")
        self.search_container.setFixedHeight(28)
        self.search_container.setFixedWidth(196)
        self.search_container.setProperty("focused", False)
        self.search_container.setStyleSheet(ERD_SEARCH_CONTAINER_STYLE)

        search_layout = QHBoxLayout(self.search_container)
        search_layout.setContentsMargins(8, 0, 6, 0)
        search_layout.setSpacing(6)

        search_icon_label = QLabel(self.search_container)
        search_icon_label.setObjectName("erdSearchIcon")
        search_icon_label.setPixmap(get_icon(AppIcons.SEARCH, color='#64748B').pixmap(QSize(14, 14)))
        search_icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        search_icon_label.setFixedSize(16, 16)
        search_layout.addWidget(search_icon_label, 0, Qt.AlignmentFlag.AlignVCenter)

        self.search_input = QLineEdit(self.search_container)
        self.search_input.setObjectName("erdSearchBox")
        self.search_input.setPlaceholderText("Search tables...")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setFrame(False)
        self.search_input.textChanged.connect(self.on_search_text_changed)
        self.search_input.returnPressed.connect(self.on_search_return_pressed)
        self.search_input.installEventFilter(self)
        search_layout.addWidget(self.search_input, 1, Qt.AlignmentFlag.AlignVCenter)

        self._toolbar_layout.addWidget(self.search_container, 0, Qt.AlignmentFlag.AlignVCenter)

        self.search_action = QAction(get_icon(AppIcons.FIND, color='#475569'), "Search tables", self)
        self.search_action.setShortcut("Ctrl+F")
        self.search_action.triggered.connect(self.toggle_search)
        self.addAction(self.search_action)

        self._escape_search_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Escape), self.search_input)
        self._escape_search_shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
        self._escape_search_shortcut.activated.connect(self._clear_search_and_focus_canvas)

    def _build_toolbar_visibility_group(self) -> None:
        """Add show-details and show-types monochrome ghost toggle actions."""
        self.show_details_action = QAction(get_icon("msc.eye", color='#475569'), "Show Details", self)
        self.show_details_action.setShortcut("Alt+Ctrl+T")
        self.show_details_action.setCheckable(True)
        self.show_details_action.setChecked(True)
        self.show_details_action.triggered.connect(self.toggle_details)
        self._add_icon_button(self.show_details_action)

        self.show_types_action = QAction(get_icon("msc.tag", color='#475569'), "Show Data Types", self)
        self.show_types_action.setShortcut("Alt+Ctrl+D")
        self.show_types_action.setCheckable(True)
        self.show_types_action.setChecked(True)
        self.show_types_action.triggered.connect(self.toggle_types)
        self._add_icon_button(self.show_types_action)

    def _build_toolbar_advanced_group(self) -> None:
        """Add SQL generator and inspector panel toggle buttons."""
        self.sql_action = QAction(get_icon("msc.file-code", color='#475569'), "Generate SQL Script", self)
        self.sql_action.setShortcut("Alt+Ctrl+S")
        self.sql_action.triggered.connect(self.generate_forward_sql)
        self.sql_btn = self._add_icon_button(self.sql_action)

        self.show_panel_action = QAction(get_icon("msc.layout-panel-right", color='#475569'), "Toggle Panel", self)
        self.show_panel_action.setCheckable(True)
        self.show_panel_action.setChecked(False)
        self.show_panel_action.triggered.connect(self.toggle_panel)
        self._add_icon_button(self.show_panel_action, object_name="erdPanelToggle")

    def _build_zoom_pill(self) -> None:
        """Create the floating bottom-right zoom control pill over the canvas."""
        self.zoom_pill = QFrame(self.view_container)
        self.zoom_pill.setObjectName("erdZoomPill")
        self.zoom_pill.setStyleSheet(ERD_ZOOM_PILL_STYLE)

        shadow = QGraphicsDropShadowEffect(self.zoom_pill)
        shadow.setBlurRadius(14)
        shadow.setOffset(0, 2)
        shadow.setColor(QColor(15, 23, 42, 22))
        self.zoom_pill.setGraphicsEffect(shadow)

        pill_layout = QHBoxLayout(self.zoom_pill)
        pill_layout.setContentsMargins(4, 3, 4, 3)
        pill_layout.setSpacing(2)

        zoom_out_action = QAction(get_icon("msc.remove", color='#475569'), "Zoom Out (Ctrl+-)", self)
        zoom_out_action.setShortcut("Ctrl+-")
        zoom_out_action.triggered.connect(lambda: self._apply_zoom_factor(0.8))
        zoom_out_button = QToolButton(self.zoom_pill)
        zoom_out_button.setDefaultAction(zoom_out_action)
        zoom_out_button.setIconSize(QSize(14, 14))
        zoom_out_button.setCursor(Qt.CursorShape.PointingHandCursor)
        pill_layout.addWidget(zoom_out_button)

        self.zoom_reset_button = QToolButton(self.zoom_pill)
        self.zoom_reset_button.setObjectName("erdZoomResetButton")
        self.zoom_reset_button.setText("100%")
        self.zoom_reset_button.setToolTip("Reset zoom to 100%")
        self.zoom_reset_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.zoom_reset_button.clicked.connect(self._reset_zoom_100)
        pill_layout.addWidget(self.zoom_reset_button)

        zoom_in_action = QAction(get_icon("msc.add", color='#475569'), "Zoom In (Ctrl++)", self)
        zoom_in_action.setShortcut("Ctrl++")
        zoom_in_action.triggered.connect(lambda: self._apply_zoom_factor(1.25))
        zoom_in_button = QToolButton(self.zoom_pill)
        zoom_in_button.setDefaultAction(zoom_in_action)
        zoom_in_button.setIconSize(QSize(14, 14))
        zoom_in_button.setCursor(Qt.CursorShape.PointingHandCursor)
        pill_layout.addWidget(zoom_in_button)

        divider = QFrame(self.zoom_pill)
        divider.setObjectName("erdZoomDivider")
        divider.setFixedSize(1, 16)
        pill_layout.addSpacing(2)
        pill_layout.addWidget(divider)
        pill_layout.addSpacing(2)

        zoom_fit_action = QAction(get_icon("msc.screen-full", color='#475569'), "Zoom to Fit (Ctrl+0)", self)
        zoom_fit_action.setShortcut("Ctrl+0")
        zoom_fit_action.triggered.connect(self._zoom_to_fit)
        zoom_fit_button = QToolButton(self.zoom_pill)
        zoom_fit_button.setDefaultAction(zoom_fit_action)
        zoom_fit_button.setIconSize(QSize(14, 14))
        zoom_fit_button.setCursor(Qt.CursorShape.PointingHandCursor)
        pill_layout.addWidget(zoom_fit_button)

        self.zoom_pill.adjustSize()
        self._position_zoom_pill()
        self.zoom_pill.raise_()

    def _apply_zoom_factor(self, factor: float) -> None:
        self.view.scale(factor, factor)
        self.view.viewport_changed.emit()

    def _reset_zoom_100(self) -> None:
        current_scale = self.view.transform().m11()
        if current_scale > 0:
            self.view.scale(1.0 / current_scale, 1.0 / current_scale)
            self.view.viewport_changed.emit()

    def _update_zoom_display(self) -> None:
        if not hasattr(self, "zoom_reset_button"):
            return
        percentage = round(self.view.transform().m11() * 100)
        self.zoom_reset_button.setText(f"{percentage}%")

    def _position_zoom_pill(self) -> None:
        if not hasattr(self, "zoom_pill") or not hasattr(self, "view_container"):
            return
        self.zoom_pill.adjustSize()
        margin = 16
        scrollbar_offset = 0
        if hasattr(self, "view") and self.view.verticalScrollBar().isVisible():
            scrollbar_offset = self.view.verticalScrollBar().width()
        bottom_offset = 0
        if hasattr(self, "view") and self.view.horizontalScrollBar().isVisible():
            bottom_offset = self.view.horizontalScrollBar().height()
        target_x = self.view_container.width() - self.zoom_pill.width() - margin - scrollbar_offset
        target_y = self.view_container.height() - self.zoom_pill.height() - margin - bottom_offset
        self.zoom_pill.move(max(margin, target_x), max(margin, target_y))
        self.zoom_pill.raise_()



    def resizeEvent(self, event):
        super().resizeEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        self._position_zoom_pill()

    def _zoom_to_fit(self):
        """Fit the entire diagram into the current viewport, keeping aspect ratio."""
        rect = self.scene.itemsBoundingRect()
        if not rect.isNull():
            padded = rect.adjusted(-50, -50, 50, 50)
            self.view.fitInView(padded, Qt.AspectRatioMode.KeepAspectRatio)
            self.view.viewport_changed.emit()

    def _center_view_deferred(self):
        if self.scene.items():
            rect = self.scene.itemsBoundingRect()
            # Reset zoom to 100% (scale 1.0)
            self.view.setTransform(QTransform())
            # Center on the top row of items
            top_center = QPointF(rect.center().x(), rect.top() + rect.height() * 0.25)
            self.view.centerOn(top_center)
            self._update_zoom_display()

    def toggle_search(self):
        self.search_input.setFocus()
        self.search_input.selectAll()

    def _clear_search_and_focus_canvas(self) -> None:
        self.search_input.clear()
        self.view.setFocus()

    def eventFilter(self, obj, event):
        if obj == getattr(self, 'search_input', None) and hasattr(self, 'search_container'):
            if event.type() == event.Type.FocusIn:
                self.search_container.setProperty("focused", True)
                self.search_container.style().unpolish(self.search_container)
                self.search_container.style().polish(self.search_container)
            elif event.type() == event.Type.FocusOut:
                self.search_container.setProperty("focused", False)
                self.search_container.style().unpolish(self.search_container)
                self.search_container.style().polish(self.search_container)
        if hasattr(self, 'view_container') and obj == self.view_container and event.type() == event.Type.Resize:
            self._update_panel_geometry()
            self._position_zoom_pill()
        return super().eventFilter(obj, event)

    def _update_panel_geometry(self):
        if hasattr(self, 'property_panel') and self.property_panel.isVisible():
            # Stick to Top Right with 20px padding
            container_rect = self.view_container.rect()
            panel_width = self.property_panel.width()
            panel_height = self.property_panel.sizeHint().height()
            
            # Clamp height to not exceed container (with padding)
            max_h = container_rect.height() - 40
            panel_height = min(panel_height, max_h)
            
            x = container_rect.width() - panel_width - 20
            y = 20
            self.property_panel.setGeometry(int(x), int(y), int(panel_width), int(panel_height))

    def generate_forward_sql(self):
        """
        Generates the SQL script and displays it in a preview dialog.
        """
        picker = DialectPickerDialog(self)
        if picker.exec() != QDialog.DialogCode.Accepted:
            return
        dialect = picker.selected_dialect()
        include_drop = picker.include_drop()
        include_fks = picker.include_fks()
        sql_script = generate_sql_script(
            self.schema_data,
            dialect=dialect,
            include_drop=include_drop,
            include_fks=include_fks,
        )
        dialog = SQLPreviewDialog(sql_script, self)
        dialog.exec()

    def _create_default_entity(self, pos, name=None):
        table_name = name or self._suggest_entity_name("new_entity")
        columns = [{"name": "id", "type": "INTEGER", "pk": True, "nullable": False}]
        self.undo_stack.push(AddTableCommand(
            self,
            table_name,
            columns,
            pos,
            schema_name=DEFAULT_SCHEMA,
        ))

    def _create_entity_with_fk(self, pos):
        table_name = self._suggest_entity_name("new_entity_fk")
        columns = [
            {"name": "id", "type": "INTEGER", "pk": True, "nullable": False},
            {"name": "parent_id", "type": "INTEGER", "nullable": True, "fk": True},
        ]

        self.undo_stack.beginMacro("Add Entity With FK")
        self.undo_stack.push(AddTableCommand(
            self,
            table_name,
            columns,
            pos,
            schema_name=DEFAULT_SCHEMA,
            foreign_keys=[],
        ))
        self.undo_stack.endMacro()

    def _on_tree_item_dropped(self, view_pos) -> None:
        """Slot: handle a tree-item drag-drop onto the ERD canvas."""
        if self._drop_item_data_resolver is None:
            return
        item_data = self._drop_item_data_resolver()
        if not item_data or not item_data.get("table_name"):
            return
        table_name = item_data.get("table_name")
        schema_name = item_data.get("schema_name")
        full_name = f"{schema_name}.{table_name}" if schema_name else table_name
        if full_name in self.scene.tables:
            return
        scene_pos = self.view.mapToScene(view_pos.toPoint())
        self.undo_stack.push(AddTableCommand(
            self,
            table_name,
            item_data.get("columns", []),
            scene_pos,
            schema_name=schema_name,
            foreign_keys=item_data.get("foreign_keys", []),
            notes=item_data.get("notes", []),
        ))

    def _create_note_at(self, text, pos):
        self.undo_stack.push(AddNoteCommand(self, text, pos))

    def _suggest_entity_name(self, base="new_entity"):
        name = base
        counter = 1
        while f"public.{name}" in self.scene.tables:
            name = f"{base}_{counter}"
            counter += 1
        return name

    def _start_schema_prefetch(self):
        """Kick off a background thread to pre-fetch available schemas."""
        if self._schema_worker and self._schema_worker.isRunning():
            return
        self._schema_worker = AvailableSchemasWorker(self.conn_data, self.schema_data, self)
        self._schema_worker.schemas_ready.connect(self._on_schemas_ready)
        self._schema_worker.start()

    def _on_schemas_ready(self, schemas):
        """Slot: cache the schema list returned by the background worker."""
        self._available_schemas_cache = schemas

    def cleanup(self):
        """Wait for background schema prefetch thread before closing the ERD tab."""
        if self._schema_worker and self._schema_worker.isRunning():
            self._schema_worker.wait(2000)

    def _get_available_schemas(self) -> list[str]:
        """Return sorted list of schema names. Uses pre-fetched cache when available."""
        if self._available_schemas_cache is not None:
            return self._available_schemas_cache
        schemas = {v.get('schema', DEFAULT_SCHEMA) for v in self.schema_data.values() if isinstance(v, dict)}
        schemas.discard('')
        result = sorted(schemas)
        if DEFAULT_SCHEMA not in result:
            result.insert(0, DEFAULT_SCHEMA)
        self._available_schemas_cache = result
        return result

    def _open_entity_dialog(self, pos, preset=None):
        preset = preset or {}
        preset.setdefault("table", self._suggest_entity_name())
        dialog = TableDesignerDialog(
            self,
            table_name=preset.get("table", ""),
            columns=preset.get("columns", []),
            schema_name=preset.get("schema", DEFAULT_SCHEMA),
            notes=preset.get("notes", []),
            available_schemas=self._get_available_schemas(),
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            name, cols, schema = dialog.get_result()
            cmd = AddTableCommand(self, name, cols, pos, schema_name=schema)
            self.undo_stack.push(cmd)

    def _free_item_types(self) -> tuple:
        return (
            ERDNoteItem,
            ERDEntityItem,
            ERDWeakEntityItem,
            ERDAttributeItem,
            ERDRelationshipDiamondItem,
            ERDSubjectAreaItem,
        )

    def _serialize_free_item(self, item) -> dict | None:
        return _serialize_free_item_fn(item)

    def _serialize_view_state(self) -> dict:
        return _serialize_view_state_fn(self.scene, self._free_item_types())

    def _create_free_item_from_state(self, data: dict):
        return _create_free_item_from_state_fn(data, self.scene)

    def _restore_view_state(self, state: dict) -> None:
        _restore_view_state_fn(state, self.scene, self._free_item_types())


    # Async loading overlay

    def _build_loading_overlay(self):
        frame = QFrame()
        frame.setStyleSheet("QFrame { background: #f8f9fb; }")
        overlay_layout = QVBoxLayout(frame)
        overlay_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        overlay_layout.setSpacing(14)

        spinner = QProgressBar()
        spinner.setRange(0, 0)
        spinner.setFixedWidth(240)
        spinner.setFixedHeight(5)
        spinner.setTextVisible(False)
        spinner.setStyleSheet("""
            QProgressBar {
                border: none;
                background: #e5e7eb;
                border-radius: 3px;
            }
            QProgressBar::chunk {
                background: #1A73E8;
                border-radius: 3px;
            }
        """)

        title = QLabel("Building diagram\u2026")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setStyleSheet(
            "color: #1f2937; font-size: 14px; font-weight: 600; background: transparent;"
        )

        subtitle = QLabel("Reading database structure\u2026")
        subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        subtitle.setStyleSheet(
            "color: #6b7280; font-size: 10px; background: transparent;"
        )

        self._load_error_label = QLabel("")
        self._load_error_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._load_error_label.setWordWrap(True)
        self._load_error_label.setStyleSheet(
            "color: #DC2626; font-size: 10px; background: transparent;"
        )
        self._load_error_label.hide()

        overlay_layout.addWidget(spinner)
        overlay_layout.addWidget(title)
        overlay_layout.addWidget(subtitle)
        overlay_layout.addWidget(self._load_error_label)
        return frame

    def populate(self, schema_data):
        """Called by the async worker when the schema fetch completes."""
        self.schema_data = schema_data
        self.load_schema()
        self.auto_layout()
        self._canvas_stack.setCurrentIndex(1)

    def show_load_error(self, message):
        """Display an inline error on the loading overlay (worker failed)."""
        self._load_error_label.setText(f"\u26a0\ufe0f  {message}")
        self._load_error_label.show()



    _GROUP_COLORS = [
        QColor("#E8F0FE"), QColor("#FCE8E6"), QColor("#E6F4EA"), QColor("#FEF7E0"),
        QColor("#F3E5F5"), QColor("#E0F7FA"), QColor("#FFF0E0"), QColor("#F0F0F0"),
    ]

    def _build_table_items(self) -> None:
        """Create ERDTableItem for each entry in schema_data and assign group colours."""
        for full_name, table_info in self.schema_data.items():
            info = normalize_entity(table_info)
            table_name = info.get('table', full_name)
            schema_name = info.get('schema', DEFAULT_SCHEMA)
            columns = info['columns']
            fk_cols = {fk['from'] for fk in info.get('foreign_keys', [])}
            for col in columns:
                if col['name'] in fk_cols:
                    col['fk'] = True
            table_item = ERDTableItem(table_name, columns, schema_name=schema_name)
            self.scene.addItem(table_item)
            self.scene.tables[full_name] = table_item
        self._assign_group_colors()

    def _assign_group_colors(self) -> None:
        """Colour-code connected table groups via DFS on FK adjacency."""
        adj: dict = {name: [] for name in self.schema_data.keys()}
        for full_name, table_info in self.schema_data.items():
            info = normalize_entity(table_info)
            for fk in info.get('foreign_keys', []):
                target = fk['table']
                if target in adj:
                    adj[full_name].append(target)
                    adj[target].append(full_name)
        visited: set = set()
        group_idx = 0
        for name in self.schema_data.keys():
            if name not in visited:
                component: list = []
                stack = [name]
                while stack:
                    curr = stack.pop()
                    if curr not in visited:
                        visited.add(curr)
                        component.append(curr)
                        stack.extend(adj[curr])
                color = self._GROUP_COLORS[group_idx % len(self._GROUP_COLORS)]
                for comp_name in component:
                    if comp_name in self.scene.tables:
                        self.scene.tables[comp_name].group_color = color
                group_idx += 1

    def _build_connections(self) -> None:
        """Create ERDConnectionItem for each FK relationship in schema_data."""
        for full_name, table_info in self.schema_data.items():
            info = normalize_entity(table_info)
            source_item = self.scene.tables.get(full_name)
            if not source_item:
                continue
            pk_cols = {col['name'] for col in info['columns'] if col.get('pk')}
            for fk in info.get('foreign_keys', []):
                target_item = self.scene.tables.get(fk['table'])
                if not target_item:
                    continue
                is_identifying = fk['from'] in pk_cols
                is_unique = (
                    fk.get("type") == "one-to-one"
                    or is_identifying
                    or any(
                        col['name'] == fk['from'] and col.get('unique')
                        for col in info['columns']
                    )
                )
                conn_item = ERDConnectionItem(
                    source_item, target_item,
                    fk['from'], fk['to'],
                    is_identifying=is_identifying,
                    is_unique=is_unique,
                    fk_meta=fk,
                )
                self.scene.addItem(conn_item)

    def load_schema(self) -> None:
        """Populate scene from schema_data: tables, group colours, and connections."""
        self._build_table_items()
        self._build_connections()
        self.scene.update_scene_rect()

    def auto_layout(self):
        """Delegate hierarchical layout to layout_engine and refresh view."""
        if not self.scene.tables:
            return
        _auto_layout(self.schema_data, self.scene.tables)
        self.scene.update_scene_rect()
        if self.scene.items():
            QTimer.singleShot(0, self._center_view_deferred)

    def toggle_panel(self, checked):
        icon_color = '#0369A1' if checked else '#475569'
        self.show_panel_action.setIcon(get_icon("msc.layout-panel-right", color=icon_color))
        if checked:
            self.property_panel.show()
            self.property_panel.raise_()
            self._update_panel_geometry()
        else:
            self.property_panel.hide()
        
    def toggle_details(self, checked):
        icon_name = 'msc.eye' if checked else 'msc.eye-closed'
        icon_color = '#475569' if checked else '#94A3B8'
        self.show_details_action.setIcon(get_icon(icon_name, color=icon_color))
        self.update_scene_items(ERDTableItem, 'show_columns', checked)

    def toggle_types(self, checked):
        icon_color = '#475569' if checked else '#94A3B8'
        self.show_types_action.setIcon(get_icon('msc.tag', color=icon_color))
        self.update_scene_items(ERDTableItem, 'show_types', checked)
        
    def save_erd(self) -> None:
        """Delegate to serialization module."""
        _save_erd(self)

    def load_erd_file(self, file_path: str | None = None) -> None:
        """Delegate to serialization module."""
        _load_erd_file(self, file_path)

    def add_new_table(self):
        view_center = self.view.mapToScene(self.view.viewport().rect().center())
        self._open_entity_dialog(view_center, preset={"schema": DEFAULT_SCHEMA, "columns": [{"name": "id", "type": "INTEGER", "pk": True, "nullable": False}]})


    def add_new_relationship(self):
        if not self.scene.tables:
            QMessageBox.warning(self, "No Tables", "Add at least two tables to create a relationship.")
            return

        dialog = RelationDesignerDialog(self, tables=self.scene.tables)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            res = dialog.get_result()
            cmd = AddConnectionCommand(
                self, 
                res['source_table'], res['source_col'],
                res['target_table'], res['target_col'],
                res['relation_type']
            )
            self.undo_stack.push(cmd)

    def add_new_note(self):
        view_center = self.view.mapToScene(self.view.viewport().rect().center())
        self._create_note_at("Note", view_center)

    def status_message(self, msg):
        # Notify parent main window if possible
        parent = self.parent()
        while parent:
            if hasattr(parent, 'status'):
                parent.status.showMessage(msg, 3000)
                break
            parent = parent.parent()

    def update_scene_items(self, item_type, attr, value):
        for item in self.scene.items():
            if isinstance(item, item_type):
                setattr(item, attr, value)
                if hasattr(item, 'update_geometry'):
                    item.update_geometry()
                item.update()

    def save_as_image(self, ext: str = "png") -> None:
        """Delegate to serialization module."""
        _save_as_image(self, ext)

    def on_search_text_changed(self, text):
        if hasattr(self, 'scene') and self.scene:
            self.scene.apply_search_filter(text)
            if text.strip():
                item = self.scene.find_table_item(text)
                if item:
                    self.view.centerOn(item)

    def on_search_return_pressed(self):
        text = self.search_input.text()
        if hasattr(self, 'scene') and self.scene:
            item = self.scene.find_table_item(text)
            if item:
                self.view.centerOn(item)
                # Optional: Select it too
                self.scene.clearSelection()
                item.setSelected(True)
