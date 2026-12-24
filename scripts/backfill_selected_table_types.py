"""One-time script to backfill 'type' ('TABLE'|'VIEW') into usf_data_sources.config_json.

Reads cached object types from usf_udp_schema_cache and populates missing 'type'
keys on each entry in selected_tables without connecting to any live database.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

DB_FILE = Path(__file__).resolve().parent.parent / "databases" / "hierarchy.db"


def _build_type_lookup(conn: sqlite3.Connection) -> dict[str, dict[tuple[str, str], str]]:
    """Return {ds_id_or_alias_key: {(schema_lower, name_lower): 'TABLE'|'VIEW'}}."""
    lookup: dict[str, dict[tuple[str, str], str]] = {}
    rows = conn.execute("SELECT connection_id, payload_json FROM usf_udp_schema_cache").fetchall()
    for _conn_id, payload_json in rows:
        if not payload_json:
            continue
        try:
            payload = json.loads(payload_json)
        except (ValueError, TypeError):
            continue
        sources = payload.get("sources") or {}
        for src_key, meta in sources.items():
            if not isinstance(meta, dict):
                continue
            type_map = lookup.setdefault(str(src_key), {})
            schemas = meta.get("schemas") or {}
            for sch_name, objects in schemas.items():
                for obj in objects or []:
                    if not isinstance(obj, dict):
                        continue
                    name = str(obj.get("name") or "")
                    obj_type = str(obj.get("type") or "").upper()
                    if name and obj_type in ("TABLE", "VIEW"):
                        type_map[(str(sch_name).lower(), name.lower())] = obj_type
            for ft in meta.get("foreign_tables") or []:
                if not isinstance(ft, dict):
                    continue
                name = str(ft.get("table_name") or "")
                sch_name = str(ft.get("schema_name") or "")
                obj_type = str(ft.get("table_type") or "").upper()
                if name and obj_type in ("TABLE", "VIEW"):
                    type_map.setdefault((sch_name.lower(), name.lower()), obj_type)
    return lookup


def backfill(db_file: Path = DB_FILE, dry_run: bool = False) -> None:
    """Populate missing 'type' fields in usf_data_sources.config_json selected_tables."""
    if not db_file.exists():
        raise FileNotFoundError(f"Database file not found: {db_file}")

    with sqlite3.connect(db_file) as conn:
        type_lookup = _build_type_lookup(conn)
        rows = conn.execute(
            "SELECT id, source_name, alias, source_type, config_json FROM usf_data_sources"
        ).fetchall()

        updated_sources = 0
        total_filled = 0
        total_missing = 0

        for ds_id, source_name, alias, source_type, config_json in rows:
            if not config_json:
                continue
            try:
                cfg = json.loads(config_json)
            except (ValueError, TypeError):
                continue
            selected = cfg.get("selected_tables")
            if not isinstance(selected, list) or not selected:
                continue

            type_map = type_lookup.get(str(ds_id)) or type_lookup.get(f"alias:{alias or source_name}") or {}
            changed = False
            filled = 0
            missing = 0
            for item in selected:
                if not isinstance(item, dict):
                    continue
                if item.get("type") or item.get("table_type"):
                    continue
                sch_name = str(item.get("schema") or item.get("schema_name") or "").lower()
                tbl_name = str(item.get("table") or item.get("name") or item.get("table_name") or "").lower()
                obj_type = type_map.get((sch_name, tbl_name))
                if obj_type:
                    item["type"] = obj_type
                    changed = True
                    filled += 1
                else:
                    missing += 1

            if changed:
                updated_sources += 1
                total_filled += filled
                total_missing += missing
                print(
                    f"ds_id={ds_id} ({source_name}, {source_type}): "
                    f"filled {filled}/{len(selected)} types ({missing} not in cache)"
                )
                if not dry_run:
                    conn.execute(
                        "UPDATE usf_data_sources SET config_json = ? WHERE id = ?",
                        (json.dumps(cfg), ds_id),
                    )
            elif missing:
                total_missing += missing
                print(
                    f"ds_id={ds_id} ({source_name}, {source_type}): "
                    f"skipped ({missing} missing types not found in cache)"
                )

        if not dry_run:
            conn.commit()
        mode = "DRY RUN" if dry_run else "DONE"
        print(f"[{mode}] updated {updated_sources} data source(s), filled {total_filled}, missing {total_missing}.")


if __name__ == "__main__":
    backfill()
