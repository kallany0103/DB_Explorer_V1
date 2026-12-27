"""Pure-Python data model and DuckDB SQL builder for Unified Views."""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any
import uuid

import sqlglot
from sqlglot import exp

from db.connectors import is_flat_file, normalize_connector_code


_SIMPLE_IDENT_RE = re.compile(r"^[a-z_][a-z0-9_]*$")
VALID_JOIN_TYPES = ("INNER JOIN", "LEFT JOIN", "RIGHT JOIN", "FULL JOIN", "CROSS JOIN")


def quote_ident(name: str) -> str:
    """Return a safe DuckDB identifier, quoting only when necessary."""
    cleaned = str(name or "").strip()
    if _SIMPLE_IDENT_RE.match(cleaned):
        return cleaned
    escaped = cleaned.replace('"', '""')
    return f'"{escaped}"'


def generate_table_alias(table_name: str, existing_aliases: set[str]) -> str:
    """Generate a short, unique table alias (e.g. o, o2, c) from a table name."""
    base = re.sub(r"[^a-zA-Z0-9]", "", table_name or "t").lower()
    prefix = base[0] if base and base[0].isalpha() else "t"
    if prefix not in existing_aliases:
        return prefix
    idx = 2
    while f"{prefix}{idx}" in existing_aliases:
        idx += 1
    return f"{prefix}{idx}"


@dataclass
class SourceTableNode:
    """A mounted source table placed on the Unified View visual canvas."""

    node_id: str
    source_alias: str
    source_type: str
    sync_mode: str
    schema_name: str
    table_name: str
    table_alias: str
    columns: list[dict[str, str]] = field(default_factory=list)
    selected_columns: list[str] = field(default_factory=list)
    pos_x: float = 0.0
    pos_y: float = 0.0

    def qualified_name(self) -> str:
        """Return the DuckDB reference matching UDP mounting rules (2-part for flat files/main, 3-part otherwise)."""
        stype = normalize_connector_code(self.source_type)
        is_flat = is_flat_file(stype)
        is_two_part_main = (self.schema_name or "main") == "main" and stype in (
            "SQLITE",
            "SERVICENOW",
            "SALESFORCE",
            "ORACLE_DB",
        )
        if is_flat or is_two_part_main or not self.schema_name:
            return f"{quote_ident(self.source_alias)}.{quote_ident(self.table_name)}"
        return f"{quote_ident(self.source_alias)}.{quote_ident(self.schema_name)}.{quote_ident(self.table_name)}"

    def column_type(self, col_name: str) -> str:
        """Return the known type for a column, defaulting to ANY."""
        for col in self.columns:
            if col.get("name") == col_name:
                return col.get("type") or "ANY"
        return "ANY"


@dataclass
class JoinEdge:
    """A join relationship between two SourceTableNode instances."""

    edge_id: str
    left_node_id: str
    left_column: str
    right_node_id: str
    right_column: str
    join_type: str = "INNER JOIN"


@dataclass
class ComputedColumn:
    """A user-defined calculated expression projected in the SELECT list."""

    col_id: str
    alias: str
    expression: str


@dataclass
class UnionBranch:
    """An additional SELECT statement combined via UNION or UNION ALL."""

    branch_id: str
    select_sql: str
    union_all: bool = True


@dataclass
class UnifiedViewSpec:
    """Complete specification for generating a DuckDB Unified View."""

    view_name: str = "unified_view_1"
    schema_name: str = "main"
    is_cached: bool = False
    nodes: list[SourceTableNode] = field(default_factory=list)
    joins: list[JoinEdge] = field(default_factory=list)
    computed_columns: list[ComputedColumn] = field(default_factory=list)
    unions: list[UnionBranch] = field(default_factory=list)
    column_aliases: dict[str, str] = field(default_factory=dict)
    column_filters: dict[str, str] = field(default_factory=dict)


def infer_projected_schema(spec: UnifiedViewSpec) -> list[dict[str, str]]:
    """Return projected column metadata (name, type, source, expr) for the spec."""
    projected: list[dict[str, str]] = []
    used_names: set[str] = set()

    for node in spec.nodes:
        t_alias = quote_ident(node.table_alias)
        for col_name in node.selected_columns:
            key = f"{node.table_alias}.{col_name}"
            custom_alias = spec.column_aliases.get(key, "").strip()
            out_name = custom_alias or col_name
            if out_name in used_names and not custom_alias:
                out_name = f"{node.table_alias}_{col_name}"
            used_names.add(out_name)

            col_ref = f"{t_alias}.{quote_ident(col_name)}"
            expr = f"{col_ref} AS {quote_ident(out_name)}" if out_name != col_name else col_ref
            projected.append({
                "name": out_name,
                "type": node.column_type(col_name),
                "source": node.source_alias,
                "expr": expr,
            })

    for comp in spec.computed_columns:
        expr_body = comp.expression.strip()
        alias = comp.alias.strip()
        if not expr_body or not alias:
            continue
        used_names.add(alias)
        projected.append({
            "name": alias,
            "type": "COMPUTED",
            "source": "Calculated",
            "expr": f"{expr_body} AS {quote_ident(alias)}",
        })

    return projected


def build_select_sql(spec: UnifiedViewSpec) -> str:
    """Build the formatted DuckDB SELECT query from a UnifiedViewSpec."""
    if not spec.nodes:
        return ""

    projected = infer_projected_schema(spec)
    if projected:
        select_items = ", ".join(item["expr"] for item in projected)
    else:
        select_items = "*"

    node_map = {n.node_id: n for n in spec.nodes}
    root = spec.nodes[0]
    lines = [
        f"SELECT {select_items}",
        f"FROM {root.qualified_name()} AS {quote_ident(root.table_alias)}",
    ]

    joined_ids: set[str] = {root.node_id}
    pending_joins = list(spec.joins)

    # Walk connected joins in order so FROM/JOIN order is always valid SQL.
    progressed = True
    while pending_joins and progressed:
        progressed = False
        remaining: list[JoinEdge] = []
        for edge in pending_joins:
            left = node_map.get(edge.left_node_id)
            right = node_map.get(edge.right_node_id)
            if not left or not right:
                continue
            jtype = edge.join_type if edge.join_type in VALID_JOIN_TYPES else "INNER JOIN"

            if edge.left_node_id in joined_ids and edge.right_node_id not in joined_ids:
                target = right
                joined_ids.add(right.node_id)
            elif edge.right_node_id in joined_ids and edge.left_node_id not in joined_ids:
                target = left
                joined_ids.add(left.node_id)
            elif edge.left_node_id in joined_ids and edge.right_node_id in joined_ids:
                remaining.append(edge)
                continue
            else:
                remaining.append(edge)
                continue

            if jtype == "CROSS JOIN" or not edge.left_column or not edge.right_column:
                lines.append(f"CROSS JOIN {target.qualified_name()} AS {quote_ident(target.table_alias)}")
            else:
                on_clause = (
                    f"{quote_ident(left.table_alias)}.{quote_ident(edge.left_column)} = "
                    f"{quote_ident(right.table_alias)}.{quote_ident(edge.right_column)}"
                )
                lines.append(
                    f"{jtype} {target.qualified_name()} AS {quote_ident(target.table_alias)} ON {on_clause}"
                )
            progressed = True
        pending_joins = remaining

    # Append any disconnected nodes as CROSS JOIN so they are still valid in SQL.
    for node in spec.nodes:
        if node.node_id not in joined_ids:
            lines.append(f"CROSS JOIN {node.qualified_name()} AS {quote_ident(node.table_alias)}")
            joined_ids.add(node.node_id)

    where_clauses: list[str] = []
    for node in spec.nodes:
        t_alias = quote_ident(node.table_alias)
        for col in node.columns:
            col_name = col.get("name", "")
            if not col_name:
                continue
            key = f"{node.table_alias}.{col_name}"
            cond = (spec.column_filters.get(key) or "").strip()
            if not cond:
                continue
            col_ref = f"{t_alias}.{quote_ident(col_name)}"
            upper = cond.upper()
            has_op = (
                cond.startswith(("=", "!=", "<>", "<", ">"))
                or upper.startswith(("IS ", "IN ", "NOT ", "LIKE ", "ILIKE ", "BETWEEN "))
            )
            where_clauses.append(f"{col_ref} {cond}" if has_op else f"{col_ref} = {cond}")

    if where_clauses:
        lines.append("WHERE " + "\n  AND ".join(where_clauses))

    for branch in spec.unions:
        branch_sql = branch.select_sql.strip().rstrip(";")
        if branch_sql:
            kw = "UNION ALL" if branch.union_all else "UNION"
            lines.append(kw)
            lines.append(branch_sql)

    return "\n".join(lines)


def build_create_view_sql(spec: UnifiedViewSpec) -> str:
    """Build the full CREATE OR REPLACE VIEW / TABLE DDL statement."""
    select_sql = build_select_sql(spec)
    if not select_sql:
        return ""
    schema = quote_ident(spec.schema_name or "main")
    view = quote_ident(spec.view_name or "unified_view_1")
    kind = "TABLE" if spec.is_cached else "VIEW"
    return f"CREATE OR REPLACE {kind} {schema}.{view} AS\n{select_sql};"


def _resolve_table_source(
    tbl: exp.Table,
    sources: list[dict[str, Any]],
) -> tuple[str, str, str, str, str, dict[str, Any]]:
    """Map a parsed sqlglot Table to (source_alias, source_type, sync_mode, schema_name, table_name, ds_data)."""
    table_name = tbl.name or ""
    if tbl.catalog:
        raw_src = tbl.catalog
        raw_schema = tbl.db or ""
    elif tbl.db:
        raw_src = tbl.db
        raw_schema = ""
    else:
        raw_src = ""
        raw_schema = ""

    matched_src = next(
        (s for s in sources if str(s.get("alias") or "").lower() == raw_src.lower()),
        None,
    )
    if matched_src is None:
        return (raw_src or "source", "POSTGRES", "Live", raw_schema or "main", table_name, {})

    src_alias = str(matched_src.get("alias") or raw_src)
    src_type = str(matched_src.get("source_type") or "POSTGRES")
    sync_mode = str(matched_src.get("sync_mode") or "Live")
    ds_data = matched_src.get("ds_data") or {}
    schemas = matched_src.get("schemas") or {}

    resolved_schema = raw_schema
    if not resolved_schema:
        for sch_name, tbls in schemas.items():
            if any(str(t.get("name") or "").lower() == table_name.lower() for t in (tbls or [])):
                resolved_schema = str(sch_name)
                break
        if not resolved_schema:
            resolved_schema = "main"
    else:
        for sch_name in schemas:
            if str(sch_name).lower() == raw_schema.lower():
                resolved_schema = str(sch_name)
                break

    return (src_alias, src_type, sync_mode, resolved_schema, table_name, ds_data)


def _split_and_predicates(node: exp.Expression) -> list[exp.Expression]:
    """Flatten top-level AND expressions into individual filter predicates."""
    if isinstance(node, exp.And):
        return _split_and_predicates(node.this) + _split_and_predicates(node.expression)
    return [node]


def _extract_join_type(join_exp: exp.Join) -> str:
    """Map a sqlglot Join node to a VALID_JOIN_TYPES label."""
    kind = str(join_exp.kind or "").upper()
    side = str(join_exp.side or "").upper()
    if kind == "CROSS":
        return "CROSS JOIN"
    if side in ("LEFT", "RIGHT", "FULL"):
        return f"{side} JOIN"
    return "INNER JOIN"


def parse_select_sql_to_spec(
    select_sql: str,
    sources: list[dict[str, Any]],
) -> tuple[UnifiedViewSpec, dict[str, dict[str, Any]]] | None:
    """Parse a simple DuckDB SELECT query into a UnifiedViewSpec and node_id->ds_data map.

    Returns ``None`` if the SQL cannot be represented as a visual node/join pipeline.
    """
    cleaned = (select_sql or "").strip().rstrip(";")
    if not cleaned:
        return None
    try:
        ast = sqlglot.parse_one(cleaned, read="duckdb")
    except Exception:
        return None
    if not isinstance(ast, exp.Select):
        return None

    from_clause = ast.args.get("from_")
    if from_clause is None or not isinstance(from_clause.this, exp.Table):
        return None

    nodes: list[SourceTableNode] = []
    node_ds_map: dict[str, dict[str, Any]] = {}
    alias_to_node: dict[str, SourceTableNode] = {}
    used_aliases: set[str] = set()

    def _add_table(tbl: exp.Table) -> SourceTableNode:
        src_alias, src_type, sync_mode, sch_name, tbl_name, ds_data = _resolve_table_source(tbl, sources)
        t_alias = (tbl.alias or "").strip() or generate_table_alias(tbl_name, used_aliases)
        used_aliases.add(t_alias)
        node = SourceTableNode(
            node_id=str(uuid.uuid4())[:8],
            source_alias=src_alias,
            source_type=src_type,
            sync_mode=sync_mode,
            schema_name=sch_name,
            table_name=tbl_name,
            table_alias=t_alias,
        )
        nodes.append(node)
        node_ds_map[node.node_id] = ds_data
        alias_to_node[t_alias.lower()] = node
        alias_to_node.setdefault(tbl_name.lower(), node)
        return node

    def _ensure_col(node: SourceTableNode, col_name: str) -> None:
        if col_name and not any(c.get("name") == col_name for c in node.columns):
            node.columns.append({"name": col_name, "type": "ANY"})

    root_node = _add_table(from_clause.this)
    prev_node = root_node
    joins: list[JoinEdge] = []

    for join_exp in ast.args.get("joins") or []:
        if not isinstance(join_exp.this, exp.Table):
            continue
        target_node = _add_table(join_exp.this)
        jtype = _extract_join_type(join_exp)
        on_exp = join_exp.args.get("on")
        if jtype == "CROSS JOIN" or not isinstance(on_exp, exp.EQ):
            joins.append(JoinEdge(
                edge_id=str(uuid.uuid4())[:8],
                left_node_id=prev_node.node_id,
                left_column="",
                right_node_id=target_node.node_id,
                right_column="",
                join_type="CROSS JOIN" if jtype == "CROSS JOIN" else jtype,
            ))
        else:
            left_col_exp = on_exp.this
            right_col_exp = on_exp.expression
            if isinstance(left_col_exp, exp.Column) and isinstance(right_col_exp, exp.Column):
                ln = alias_to_node.get((left_col_exp.table or "").lower(), prev_node)
                rn = alias_to_node.get((right_col_exp.table or "").lower(), target_node)
                _ensure_col(ln, left_col_exp.name)
                _ensure_col(rn, right_col_exp.name)
                joins.append(JoinEdge(
                    edge_id=str(uuid.uuid4())[:8],
                    left_node_id=ln.node_id,
                    left_column=left_col_exp.name,
                    right_node_id=rn.node_id,
                    right_column=right_col_exp.name,
                    join_type=jtype,
                ))
        prev_node = target_node

    column_aliases: dict[str, str] = {}
    computed_columns: list[ComputedColumn] = []

    for sel_exp in ast.expressions or []:
        if isinstance(sel_exp, exp.Star):
            continue
        out_alias = ""
        inner = sel_exp
        if isinstance(sel_exp, exp.Alias):
            out_alias = sel_exp.alias or ""
            inner = sel_exp.this
        if isinstance(inner, exp.Column) and inner.name:
            owner = alias_to_node.get((inner.table or "").lower())
            if owner is None and len(nodes) == 1:
                owner = nodes[0]
            if owner is not None:
                _ensure_col(owner, inner.name)
                if inner.name not in owner.selected_columns:
                    owner.selected_columns.append(inner.name)
                if out_alias and out_alias != inner.name:
                    column_aliases[f"{owner.table_alias}.{inner.name}"] = out_alias
                continue
        if out_alias:
            computed_columns.append(ComputedColumn(
                col_id=str(uuid.uuid4())[:8],
                alias=out_alias,
                expression=inner.sql(dialect="duckdb"),
            ))

    column_filters: dict[str, str] = {}
    where_clause = ast.args.get("where")
    if where_clause is not None and where_clause.this is not None:
        for pred in _split_and_predicates(where_clause.this):
            target = pred.this if isinstance(pred, exp.Not) and pred.this is not None else pred
            col_exp = getattr(target, "this", None)
            if isinstance(col_exp, exp.Column) and col_exp.name:
                owner = alias_to_node.get((col_exp.table or "").lower())
                if owner is None and len(nodes) == 1:
                    owner = nodes[0]
                if owner is not None:
                    _ensure_col(owner, col_exp.name)
                    pred_sql = pred.sql(dialect="duckdb")
                    col_sql = col_exp.sql(dialect="duckdb")
                    if pred_sql.startswith(col_sql):
                        cond = pred_sql[len(col_sql):].strip()
                        if cond:
                            column_filters[f"{owner.table_alias}.{col_exp.name}"] = cond
                    elif pred_sql.upper().startswith("NOT ") and pred_sql[4:].strip().startswith(col_sql):
                        cond = pred_sql[4:].strip()[len(col_sql):].strip()
                        if cond.upper().startswith("IS "):
                            column_filters[f"{owner.table_alias}.{col_exp.name}"] = f"IS NOT {cond[3:].strip()}"

    spec = UnifiedViewSpec(
        nodes=nodes,
        joins=joins,
        computed_columns=computed_columns,
        column_aliases=column_aliases,
        column_filters=column_filters,
    )
    return spec, node_ds_map
