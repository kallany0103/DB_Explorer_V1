"""Pure-Python data model and DuckDB SQL builder for Unified Views."""

from __future__ import annotations

from dataclasses import dataclass, field
import re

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
    schema_name: str = "uds_views"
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
    schema = quote_ident(spec.schema_name or "uds_views")
    view = quote_ident(spec.view_name or "unified_view_1")
    kind = "TABLE" if spec.is_cached else "VIEW"
    return f"CREATE OR REPLACE {kind} {schema}.{view} AS\n{select_sql};"
