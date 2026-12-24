"""Option 1 Guided 3-Step Pipeline Builder dialog for creating Unified Views."""

from __future__ import annotations

import os
import uuid
from typing import Any

from PySide6.QtCore import Qt, QThreadPool
from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from db.engines.unified_view_builder import (
    ComputedColumn,
    JoinEdge,
    SourceTableNode,
    UnifiedViewSpec,
    build_select_sql,
    generate_table_alias,
    parse_select_sql_to_spec,
)
from ui.components import PrimaryButton, SecondaryButton
from ui.icons import get_icon
from widgets.unified_view.pipeline_cards import (
    ColumnsAndFiltersCard,
    PreviewAndSqlCard,
    TablesAndJoinsCard,
)
from widgets.unified_view.sources_explorer import SourcesExplorerPanel
from workers.unified_view_workers import (
    UnifiedViewPreviewWorker,
    UnifiedViewSaveWorker,
    UnifiedViewTableColumnsWorker,
    UnifiedViewValidateWorker,
    extract_sources_from_uds_cache,
)

_DEFAULT_UNIFIED_VIEW_SCHEMA = "main"


class CreateUnifiedViewDialog(QDialog):
    """Guided 2-pane, 3-step pipeline builder for creating cross-source Unified Views."""

    def __init__(
        self,
        conn_data: dict[str, Any],
        parent: QWidget | None = None,
        initial_view_name: str = "",
        cached_schema_data: dict[str, Any] | None = None,
        initial_schema_name: str = _DEFAULT_UNIFIED_VIEW_SCHEMA,
        initial_select_sql: str = "",
        is_edit_mode: bool = False,
    ) -> None:
        super().__init__(parent)
        self.conn_data = dict(conn_data or {})
        self.cached_schema_data = cached_schema_data
        self._is_edit_mode = bool(is_edit_mode)
        self._original_view_name = initial_view_name.strip()
        self._original_schema_name = (initial_schema_name or _DEFAULT_UNIFIED_VIEW_SCHEMA).strip()
        self._sql_dirty = False
        self._active_workers: list[Any] = []
        self.created_view_info: dict[str, Any] | None = None

        self.nodes: list[SourceTableNode] = []
        self.joins: list[JoinEdge] = []
        self.computed_columns: list[ComputedColumn] = []
        self.column_aliases: dict[str, str] = {}
        self.column_filters: dict[str, str] = {}

        self.setObjectName("createUnifiedViewDialog")
        self.setWindowTitle("Edit Unified View" if self._is_edit_mode else "Create Unified View")
        self.setMinimumSize(820, 540)
        target_w, target_h = 980, 640
        if parent is not None and parent.width() > 0 and parent.height() > 0:
            target_w = max(820, min(target_w, int(parent.width() * 0.86)))
            target_h = max(540, min(target_h, int(parent.height() * 0.86)))
        self.resize(target_w, target_h)
        self.setWindowFlags(
            Qt.WindowType.Dialog
            | Qt.WindowType.WindowTitleHint
            | Qt.WindowType.WindowCloseButtonHint
            | Qt.WindowType.WindowMaximizeButtonHint
            | Qt.WindowType.CustomizeWindowHint
        )
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)

        self._load_stylesheet()
        self._build_ui(initial_view_name)
        sources = self._populate_cached_sources()
        parsed_ds_map: dict[str, dict[str, Any]] = {}
        if initial_select_sql:
            parsed = parse_select_sql_to_spec(initial_select_sql, sources)
            if parsed is not None:
                spec, parsed_ds_map = parsed
                self.nodes = list(spec.nodes)
                self.joins = list(spec.joins)
                self.computed_columns = list(spec.computed_columns)
                self.column_aliases = dict(spec.column_aliases)
                self.column_filters = dict(spec.column_filters)
                for node in self.nodes:
                    node._loading_cols = bool(parsed_ds_map.get(node.node_id))
            self._sql_dirty = True
            self.step3_card.set_sql(initial_select_sql)
        if self._is_edit_mode:
            self.step1_card.set_collapsed(not bool(self.nodes))
            self.step2_card.set_collapsed(True)
            self.step3_card.set_collapsed(False)
            self.step3_card.sql_mode_btn.setChecked(True)
            self.cached_btn.setEnabled(False)
            self.cached_btn.setToolTip("Storage mode cannot be changed while editing a virtual view.")
        self._sync_all()
        for node in self.nodes:
            ds_data = parsed_ds_map.get(node.node_id)
            if ds_data:
                worker = UnifiedViewTableColumnsWorker(
                    node_id=node.node_id,
                    conn_data=self.conn_data,
                    ds_data=ds_data,
                    source_alias=node.source_alias,
                    schema_name=node.schema_name,
                    table_name=node.table_name,
                )
                self._active_workers.append(worker)
                worker.signals.finished.connect(self._on_table_columns_loaded)
                worker.signals.error.connect(lambda _err, nid=node.node_id: self._apply_node_columns(nid, []))
                QThreadPool.globalInstance().start(worker)

    def _load_stylesheet(self) -> None:
        qss_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "ui", "unified_view_style.qss")
        if os.path.exists(qss_path):
            with open(qss_path, "r", encoding="utf-8") as fh:
                self.setStyleSheet(fh.read())

    def _build_ui(self, initial_view_name: str) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        # Top Bar: View Name + Mode Toggle (fixed height so it never stretches)
        top_bar_w = QWidget()
        top_bar_w.setFixedHeight(34)
        top_bar = QHBoxLayout(top_bar_w)
        top_bar.setContentsMargins(0, 0, 0, 0)
        top_bar.setSpacing(10)
        name_lbl = QLabel("View Name:")
        name_lbl.setObjectName("uvFieldLabel")
        self.name_input = QLineEdit(initial_view_name)
        self.name_input.setObjectName("uvInput")
        self.name_input.setPlaceholderText("e.g. customer_orders_360")
        self.name_input.setMinimumWidth(200)
        self.name_input.setMaximumWidth(340)

        mode_frame = QFrame()
        mode_frame.setObjectName("uvModeToggle")
        m_lay = QHBoxLayout(mode_frame)
        m_lay.setContentsMargins(2, 2, 2, 2)
        m_lay.setSpacing(2)
        self.virtual_btn = QPushButton("Virtual View")
        self.virtual_btn.setObjectName("uvModeBtn")
        self.virtual_btn.setCheckable(True)
        self.virtual_btn.setChecked(True)
        self.cached_btn = QPushButton("Cached")
        self.cached_btn.setObjectName("uvModeBtn")
        self.cached_btn.setCheckable(True)
        self._mode_group = QButtonGroup(self)
        self._mode_group.setExclusive(True)
        self._mode_group.addButton(self.virtual_btn)
        self._mode_group.addButton(self.cached_btn)
        m_lay.addWidget(self.virtual_btn)
        m_lay.addWidget(self.cached_btn)

        top_bar.addWidget(name_lbl)
        top_bar.addWidget(self.name_input, 1)
        top_bar.addStretch()
        top_bar.addWidget(mode_frame)
        root.addWidget(top_bar_w)

        # 2-Pane Body: Sources Explorer (left) + 3-Step Pipeline Cards (right)
        self.main_split = QSplitter(Qt.Orientation.Horizontal)
        self.main_split.setChildrenCollapsible(False)
        self.main_split.setHandleWidth(6)

        self._saved_sources_width = 250
        self.sources_panel = SourcesExplorerPanel()
        self.sources_panel.setMinimumWidth(210)
        self.sources_panel.table_activated.connect(self._on_table_added)
        self.sources_panel.collapse_toggled.connect(self._on_sources_collapsed)

        self.right_pane = QWidget()
        self.right_layout = QVBoxLayout(self.right_pane)
        self.right_layout.setContentsMargins(0, 0, 0, 0)
        self.right_layout.setSpacing(8)

        self.step1_card = TablesAndJoinsCard()
        self.step1_card.changed.connect(self._sync_sql_only)
        self.step1_card.table_removed.connect(self._on_table_removed)
        self.step1_card.collapse_toggled.connect(self._rebalance_right_pane)

        self.step2_card = ColumnsAndFiltersCard()
        self.step2_card.changed.connect(self._sync_sql_only)
        self.step2_card.collapse_toggled.connect(self._rebalance_right_pane)

        self.step3_card = PreviewAndSqlCard()
        self.step3_card.preview_requested.connect(self._on_preview_requested)
        self.step3_card.sql_manually_edited.connect(self._on_sql_manually_edited)
        self.step3_card.reset_sql_requested.connect(self._on_reset_sql)
        self.step3_card.collapse_toggled.connect(self._rebalance_right_pane)

        self._trailing_spacer = QWidget()
        self._trailing_spacer.setObjectName("uvTrailingSpacer")

        self.right_layout.addWidget(self.step1_card, 0)
        self.right_layout.addWidget(self.step2_card, 1)
        self.right_layout.addWidget(self.step3_card, 0)
        self.right_layout.addWidget(self._trailing_spacer, 0)

        self.main_split.addWidget(self.sources_panel)
        self.main_split.addWidget(self.right_pane)
        self.main_split.setStretchFactor(0, 0)
        self.main_split.setStretchFactor(1, 1)
        self.main_split.setSizes([250, 700])
        root.addWidget(self.main_split, 1)
        self._rebalance_right_pane()

        # Bottom Footer Bar (fixed height so it never stretches)
        footer_w = QWidget()
        footer_w.setFixedHeight(36)
        footer = QHBoxLayout(footer_w)
        footer.setContentsMargins(0, 0, 0, 0)
        footer.setSpacing(8)
        self.status_pill = QFrame()
        self.status_pill.setObjectName("uvStatusPill")
        sp_lay = QHBoxLayout(self.status_pill)
        sp_lay.setContentsMargins(8, 4, 10, 4)
        sp_lay.setSpacing(6)
        sp_icon = QLabel()
        sp_icon.setPixmap(get_icon("mdi.information-outline", color="#1e40af").pixmap(14, 14))
        self.status_lbl = QLabel("Add tables to start")
        self.status_lbl.setObjectName("uvStatusPillText")
        sp_lay.addWidget(sp_icon)
        sp_lay.addWidget(self.status_lbl)

        self.validate_btn = SecondaryButton("Validate")
        self.validate_btn.clicked.connect(self._on_validate_clicked)
        self.cancel_btn = SecondaryButton("Cancel")
        self.cancel_btn.clicked.connect(self.reject)
        self.create_btn = PrimaryButton("Save Changes" if self._is_edit_mode else "Create Unified View")
        self.create_btn.clicked.connect(self._on_create_clicked)

        footer.addWidget(self.status_pill)
        footer.addStretch()
        footer.addWidget(self.validate_btn)
        footer.addWidget(self.cancel_btn)
        footer.addWidget(self.create_btn)
        root.addWidget(footer_w)

    def _build_spec(self) -> UnifiedViewSpec:
        return UnifiedViewSpec(
            view_name=self.name_input.text().strip() or "unified_view_1",
            schema_name=self._original_schema_name if self._is_edit_mode else _DEFAULT_UNIFIED_VIEW_SCHEMA,
            is_cached=self.cached_btn.isChecked(),
            nodes=list(self.nodes),
            joins=list(self.joins),
            computed_columns=list(self.computed_columns),
            column_aliases=dict(self.column_aliases),
            column_filters=dict(self.column_filters),
        )

    def _populate_cached_sources(self) -> list[dict[str, Any]]:
        sources = extract_sources_from_uds_cache(self.conn_data, self.cached_schema_data)
        self.sources_panel.set_sources(sources)
        return sources

    def _rebalance_right_pane(self, _collapsed: bool = False) -> None:
        c1 = self.step1_card.is_collapsed
        c2 = self.step2_card.is_collapsed
        c3 = self.step3_card.is_collapsed

        full_step1 = (not c1) and c2 and c3
        s1 = 1 if full_step1 else 0
        s2 = 0 if c2 else 1
        s3 = 0 if c3 else 1
        s_spacer = 1 if (c1 and c2 and c3) else 0
        self.step1_card.set_full_height(full_step1)

        self.right_layout.setStretch(0, s1)
        self.right_layout.setStretch(1, s2)
        self.right_layout.setStretch(2, s3)
        self.right_layout.setStretch(3, s_spacer)
        self._trailing_spacer.setVisible(bool(s_spacer))
        if c1 and c2 and c3:
            self._trailing_spacer.setMinimumHeight(0)

    def _on_sources_collapsed(self, collapsed: bool) -> None:
        sizes = self.main_split.sizes()
        total = sum(sizes) if sum(sizes) > 0 else self.width() - 28
        if collapsed:
            if sizes and sizes[0] > 50:
                self._saved_sources_width = sizes[0]
            self.sources_panel.setMinimumWidth(36)
            self.sources_panel.setMaximumWidth(36)
            self.main_split.setSizes([36, max(300, total - 36)])
        else:
            self.sources_panel.setMaximumWidth(16777215)
            self.sources_panel.setMinimumWidth(210)
            w = max(210, self._saved_sources_width)
            self.main_split.setSizes([w, max(300, total - w)])

    def _on_table_added(self, payload: dict[str, Any]) -> None:
        key = (
            payload.get("source_alias", "source"),
            payload.get("schema_name", "public"),
            payload.get("table_name", ""),
        )
        if any((n.source_alias, n.schema_name, n.table_name) == key for n in self.nodes):
            return

        self._sql_dirty = False
        existing_aliases = {n.table_alias for n in self.nodes}
        alias = generate_table_alias(payload.get("table_name", "t"), existing_aliases)
        cols = list(payload.get("columns") or [])
        node = SourceTableNode(
            node_id=str(uuid.uuid4())[:8],
            source_alias=payload.get("source_alias", "source"),
            source_type=payload.get("source_type", "POSTGRES"),
            sync_mode=payload.get("sync_mode", "Live"),
            schema_name=payload.get("schema_name", "public"),
            table_name=payload.get("table_name", ""),
            table_alias=alias,
            columns=cols,
            selected_columns=[c["name"] for c in cols[:6] if c.get("name")],
        )
        node._loading_cols = not bool(cols)
        self.nodes.append(node)

        if len(self.nodes) >= 2:
            self._auto_create_join_for(node)

        self._sync_all()

        if not cols:
            worker = UnifiedViewTableColumnsWorker(
                node_id=node.node_id,
                conn_data=self.conn_data,
                ds_data=payload.get("ds_data") or {},
                source_alias=node.source_alias,
                schema_name=node.schema_name,
                table_name=node.table_name,
            )
            self._active_workers.append(worker)
            worker.signals.finished.connect(self._on_table_columns_loaded)
            worker.signals.error.connect(lambda _err, nid=node.node_id: self._apply_node_columns(nid, []))
            QThreadPool.globalInstance().start(worker)

    def _auto_create_join_for(self, right_node: SourceTableNode) -> None:
        left_node = self.nodes[-2]
        l_col, r_col = self._guess_join_columns(left_node, right_node)
        self.joins.append(JoinEdge(
            edge_id=str(uuid.uuid4())[:8],
            left_node_id=left_node.node_id,
            left_column=l_col,
            right_node_id=right_node.node_id,
            right_column=r_col,
            join_type="INNER JOIN",
        ))

    @staticmethod
    def _guess_join_columns(left_node: SourceTableNode, right_node: SourceTableNode) -> tuple[str, str]:
        l_names = [c["name"] for c in left_node.columns if c.get("name")]
        r_names = [c["name"] for c in right_node.columns if c.get("name")]
        r_lower = {name.lower(): name for name in r_names}
        for name in l_names:
            if name.lower() in r_lower:
                return name, r_lower[name.lower()]
        return (l_names[0] if l_names else ""), (r_names[0] if r_names else "")

    def _on_table_columns_loaded(self, payload: dict[str, Any]) -> None:
        self._apply_node_columns(payload.get("node_id", ""), payload.get("columns", []))

    def _apply_node_columns(self, node_id: str, columns: list[dict[str, str]]) -> None:
        node = next((n for n in self.nodes if n.node_id == node_id), None)
        if node is None:
            return
        node._loading_cols = False
        if columns:
            node.columns = list(columns)
        if not node.selected_columns:
            node.selected_columns = [c["name"] for c in node.columns[:6] if c.get("name")]

        # Backfill empty join column choices once lazy columns arrive.
        node_map = {n.node_id: n for n in self.nodes}
        for edge in self.joins:
            if (
                edge.join_type != "CROSS JOIN"
                and (edge.left_node_id == node_id or edge.right_node_id == node_id)
                and (not edge.left_column or not edge.right_column)
            ):
                ln = node_map.get(edge.left_node_id)
                rn = node_map.get(edge.right_node_id)
                if ln and rn:
                    edge.left_column, edge.right_column = self._guess_join_columns(ln, rn)

        self._sync_all()

    def _on_table_removed(self, node_id: str) -> None:
        self.nodes = [n for n in self.nodes if n.node_id != node_id]
        self.joins = [j for j in self.joins if j.left_node_id != node_id and j.right_node_id != node_id]
        self._sql_dirty = False
        self._sync_all()

    def _sync_all(self) -> None:
        added_keys = {(n.source_alias, n.schema_name, n.table_name) for n in self.nodes}
        self.sources_panel.set_added_tables(added_keys)
        self.step1_card.set_data(self.nodes, self.joins)
        self.step2_card.set_data(self.nodes, self.column_aliases, self.column_filters, self.computed_columns)
        self._sync_sql_only()

    def _sync_sql_only(self) -> None:
        spec = self._build_spec()
        if not self._sql_dirty:
            self.step3_card.set_sql(build_select_sql(spec))
        self._update_status_pill()

    def _update_status_pill(self) -> None:
        if not self.nodes:
            if self._is_edit_mode:
                self.status_lbl.setText("Editing existing view · Modify SQL or click Run Preview")
            else:
                self.status_lbl.setText("Add tables to start")
            return
        counts: dict[str, int] = {}
        for n in self.nodes:
            counts[n.sync_mode] = counts.get(n.sync_mode, 0) + 1
        summary = ", ".join(f"{cnt} {mode}" for mode, cnt in counts.items())
        self.status_lbl.setText(f"Ready · {summary}")

    def _on_sql_manually_edited(self, _text: str) -> None:
        self._sql_dirty = True

    def _on_reset_sql(self) -> None:
        self._sql_dirty = False
        self._sync_sql_only()

    def _on_validate_clicked(self) -> None:
        sql = self.step3_card.get_sql()
        if not sql:
            QMessageBox.warning(self, "Validation", "Please add tables or write a SQL SELECT statement first.")
            return
        self.validate_btn.start_loading("Validating...")
        worker = UnifiedViewValidateWorker(self.conn_data, sql)
        self._active_workers.append(worker)
        worker.signals.finished.connect(self._on_validate_success)
        worker.signals.error.connect(self._on_validate_error)
        QThreadPool.globalInstance().start(worker)

    def _on_validate_success(self, payload: dict[str, Any]) -> None:
        self.validate_btn.stop_loading()
        cols = payload.get("columns", [])
        self.status_lbl.setText(f"SQL valid · {len(cols)} output columns verified")

    def _on_validate_error(self, err: str) -> None:
        self.validate_btn.stop_loading()
        QMessageBox.warning(self, "SQL Validation Error", err)

    def _on_preview_requested(self) -> None:
        sql = self.step3_card.get_sql()
        if not sql:
            QMessageBox.warning(self, "Preview", "Please add tables or write a SQL SELECT statement first.")
            return
        self.step3_card.set_preview_loading()
        worker = UnifiedViewPreviewWorker(self.conn_data, sql, limit=50)
        self._active_workers.append(worker)
        worker.signals.finished.connect(self._on_preview_success)
        worker.signals.error.connect(self._on_preview_error)
        QThreadPool.globalInstance().start(worker)

    def _on_preview_success(self, payload: dict[str, Any]) -> None:
        self.step3_card.set_preview_result(
            payload.get("columns", []),
            payload.get("rows", []),
            payload.get("elapsed_ms", 0),
        )

    def _on_preview_error(self, err: str) -> None:
        self.step3_card.set_preview_error(err)

    def _on_create_clicked(self) -> None:
        view_name = self.name_input.text().strip()
        if not view_name:
            QMessageBox.warning(self, "Missing View Name", "Please enter a View Name.")
            self.name_input.setFocus()
            return
        sql = self.step3_card.get_sql()
        if not sql:
            QMessageBox.warning(self, "Missing SQL", "Please add tables or write a SQL SELECT statement.")
            return

        target_schema = self._original_schema_name if self._is_edit_mode else _DEFAULT_UNIFIED_VIEW_SCHEMA
        self.create_btn.start_loading("Saving..." if self._is_edit_mode else "Creating...")
        worker = UnifiedViewSaveWorker(
            conn_data=self.conn_data,
            view_name=view_name,
            schema_name=target_schema,
            select_sql=sql,
            is_cached=self.cached_btn.isChecked(),
            original_view_name=self._original_view_name if self._is_edit_mode else None,
            original_schema_name=self._original_schema_name if self._is_edit_mode else None,
        )
        self._active_workers.append(worker)
        worker.signals.finished.connect(self._on_save_success)
        worker.signals.error.connect(self._on_save_error)
        QThreadPool.globalInstance().start(worker)

    def _on_save_success(self, payload: dict[str, Any]) -> None:
        self.create_btn.stop_loading()
        self.created_view_info = payload
        self.accept()

    def _on_save_error(self, err: str) -> None:
        self.create_btn.stop_loading()
        title = "Update Unified View Failed" if self._is_edit_mode else "Create Unified View Failed"
        QMessageBox.critical(self, title, err)
