"""Bulk import and hierarchy fetch operations for hierarchy.db."""

from __future__ import annotations

import json
import sqlite3 as sqlite
from typing import Any

from db.db_connections import DB_FILE


def _normalize_config_json(conn_data: dict[str, Any]) -> str:
    cfg_json = conn_data.get("config_json")
    if isinstance(cfg_json, dict):
        return json.dumps(cfg_json)
    return cfg_json if cfg_json else "{}"


def _insert_connection(c: sqlite.Cursor, conn_data: dict[str, Any], group_id: int) -> None:
    cfg_json = _normalize_config_json(conn_data)
    auth_type = conn_data.get("auth_type")
    ssl_mode = conn_data.get("ssl_mode")

    if conn_data.get("db_path"):
        c.execute(
            "INSERT INTO usf_connections (name, short_name, connection_group_id, db_path, config_json, auth_type, ssl_mode) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (conn_data.get("name"), conn_data.get("short_name"), group_id, conn_data.get("db_path"), cfg_json, auth_type, ssl_mode),
        )
    elif conn_data.get("instance_url"):
        c.execute(
            'INSERT INTO usf_connections (name, short_name, connection_group_id, instance_url, "user", password, config_json, auth_type, ssl_mode) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
            (
                conn_data.get("name"),
                conn_data.get("short_name"),
                group_id,
                conn_data.get("instance_url"),
                conn_data.get("user"),
                conn_data.get("password"),
                cfg_json,
                auth_type,
                ssl_mode,
            ),
        )
    else:
        c.execute(
            'INSERT INTO usf_connections (name, short_name, connection_group_id, host, "database", "user", password, port, dsn, role, config_json, auth_type, ssl_mode) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
            (
                conn_data.get("name"),
                conn_data.get("short_name"),
                group_id,
                conn_data.get("host"),
                conn_data.get("database"),
                conn_data.get("user"),
                conn_data.get("password"),
                conn_data.get("port"),
                conn_data.get("dsn"),
                conn_data.get("role", "Normal"),
                cfg_json,
                auth_type,
                ssl_mode,
            ),
        )


def _update_connection(c: sqlite.Cursor, conn_id: int, conn_data: dict[str, Any]) -> None:
    cfg_json = _normalize_config_json(conn_data)
    auth_type = conn_data.get("auth_type")
    ssl_mode = conn_data.get("ssl_mode")

    if conn_data.get("db_path"):
        c.execute(
            "UPDATE usf_connections SET short_name=?, db_path=?, config_json=?, auth_type=?, ssl_mode=? WHERE id=?",
            (conn_data.get("short_name"), conn_data.get("db_path"), cfg_json, auth_type, ssl_mode, conn_id),
        )
    elif conn_data.get("instance_url"):
        c.execute(
            'UPDATE usf_connections SET short_name=?, instance_url=?, "user"=?, password=?, config_json=?, auth_type=?, ssl_mode=? WHERE id=?',
            (
                conn_data.get("short_name"),
                conn_data.get("instance_url"),
                conn_data.get("user"),
                conn_data.get("password"),
                cfg_json,
                auth_type,
                ssl_mode,
                conn_id,
            ),
        )
    else:
        c.execute(
            'UPDATE usf_connections SET short_name=?, host=?, "database"=?, "user"=?, password=?, port=?, dsn=?, role=?, config_json=?, auth_type=?, ssl_mode=? WHERE id=?',
            (
                conn_data.get("short_name"),
                conn_data.get("host"),
                conn_data.get("database"),
                conn_data.get("user"),
                conn_data.get("password"),
                conn_data.get("port"),
                conn_data.get("dsn"),
                conn_data.get("role", "Normal"),
                cfg_json,
                auth_type,
                ssl_mode,
                conn_id,
            ),
        )


def _find_existing_connection_id(c: sqlite.Cursor, group_id: int, conn_data: dict[str, Any]) -> int | None:
    if conn_data.get("db_path"):
        c.execute(
            "SELECT id FROM usf_connections WHERE connection_group_id = ? AND name = ? AND short_name = ? AND db_path IS ?",
            (group_id, conn_data.get("name"), conn_data.get("short_name"), conn_data.get("db_path")),
        )
    elif conn_data.get("instance_url"):
        c.execute(
            'SELECT id FROM usf_connections WHERE connection_group_id = ? AND name = ? AND short_name = ? AND instance_url IS ? AND "user" IS ?',
            (group_id, conn_data.get("name"), conn_data.get("short_name"), conn_data.get("instance_url"), conn_data.get("user")),
        )
    else:
        c.execute(
            'SELECT id FROM usf_connections WHERE connection_group_id = ? AND name = ? AND short_name = ? AND host IS ? AND "database" IS ? AND "user" IS ? AND port IS ?',
            (
                group_id,
                conn_data.get("name"),
                conn_data.get("short_name"),
                conn_data.get("host"),
                conn_data.get("database"),
                conn_data.get("user"),
                conn_data.get("port"),
            ),
        )
    row = c.fetchone()
    return row[0] if row else None


def fetch_connection_hierarchy(c: sqlite.Cursor) -> list[dict[str, Any]]:
    """Fetch full connection hierarchy using 3 flat queries instead of N+1 loops."""
    c.execute("SELECT id, code, name FROM usf_connection_types")
    type_rows = c.fetchall()

    types_by_id = {
        r[0]: {"id": r[0], "code": r[1], "name": r[2], "usf_connection_groups": {}}
        for r in type_rows
    }
    type_code_by_group_id: dict[int, str] = {}

    c.execute("SELECT id, name, connection_type_id FROM usf_connection_groups")
    group_rows = c.fetchall()
    groups_by_id: dict[int, dict[str, Any]] = {}
    for g_id, g_name, t_id in group_rows:
        t_code = types_by_id[t_id]["code"] if t_id in types_by_id else ""
        group_entry: dict[str, Any] = {"id": g_id, "name": g_name, "usf_connections": {}}
        groups_by_id[g_id] = group_entry
        type_code_by_group_id[g_id] = t_code
        if t_id in types_by_id:
            types_by_id[t_id]["usf_connection_groups"][g_id] = group_entry

    c.execute(
        'SELECT id, name, short_name, host, "database", "user", password, port, dsn, '
        '       db_path, instance_url, connection_group_id, role, config_json, auth_type, ssl_mode '
        "FROM usf_connections"
    )
    conns_by_id: dict[int, dict[str, Any]] = {}
    for row in c.fetchall():
        (
            conn_id, name, short_name, host, db_name, user, pwd, port, dsn,
            db_path, instance_url, g_id, role, cfg_json, a_type, s_mode,
        ) = row
        code = type_code_by_group_id.get(g_id, "")
        conn_entry = {
            "id": conn_id,
            "name": name,
            "short_name": short_name,
            "host": host,
            "database": db_name,
            "user": user,
            "password": pwd,
            "port": port,
            "dsn": dsn,
            "db_path": db_path,
            "instance_url": instance_url,
            "db_type": code.lower(),
            "role": role or "Normal",
            "config_json": cfg_json or "{}",
            "auth_type": a_type or "PASSWORD",
            "ssl_mode": s_mode or "PREFER",
            "usf_data_sources": [],
        }
        conns_by_id[conn_id] = conn_entry
        if g_id in groups_by_id:
            groups_by_id[g_id]["usf_connections"][conn_id] = conn_entry

    c.execute(
        """SELECT id, source_name, display_name, source_type, host, port,
                  database_name, username, password, schema_name, service_url,
                  file_path, config_json, linked_connection_id, alias, sync_mode,
                  read_only, options_json, connection_id
           FROM usf_data_sources
           ORDER BY connection_id, COALESCE(alias, source_name)"""
    )
    for ds in c.fetchall():
        (
            ds_id, ds_src, ds_disp, ds_type, ds_host, ds_port, ds_db,
            ds_user, ds_pwd, ds_schema, ds_url, ds_fpath, ds_cfg,
            ds_linked_id, ds_alias, ds_sync, ds_ro, ds_opts, conn_id,
        ) = ds
        if conn_id in conns_by_id:
            conns_by_id[conn_id]["usf_data_sources"].append({
                "id": ds_id,
                "connection_id": conn_id,
                "source_name": ds_src,
                "short_name": ds_src,
                "name": ds_disp,
                "display_name": ds_disp,
                "source_type": ds_type,
                "host": ds_host,
                "port": ds_port,
                "database": ds_db,
                "database_name": ds_db,
                "user": ds_user,
                "username": ds_user,
                "password": ds_pwd,
                "schema": ds_schema,
                "schema_name": ds_schema,
                "service_url": ds_url,
                "file_path": ds_fpath,
                "config_json": ds_cfg,
                "linked_connection_id": ds_linked_id,
                "alias": ds_alias or ds_src,
                "sync_mode": ds_sync or "live",
                "read_only": True if ds_ro is None else bool(ds_ro),
                "options_json": ds_opts or "{}",
                "db_type": (ds_type or "postgres").lower(),
            })

    result = []
    for t_id, t_code, t_name in type_rows:
        type_out = {"id": t_id, "code": t_code, "name": t_name, "usf_connection_groups": []}
        for g_id, g_name, g_type_id in group_rows:
            if g_type_id != t_id:
                continue
            g_node = groups_by_id[g_id]
            type_out["usf_connection_groups"].append({
                "id": g_id,
                "name": g_name,
                "usf_connections": list(g_node["usf_connections"].values()),
            })
        result.append(type_out)
    return result


def import_connections_hierarchy(data: list[dict[str, Any]], db_file: str = DB_FILE) -> list[dict[str, Any]]:
    """Upsert connection types/groups/connections into hierarchy.db and return the updated hierarchy."""
    with sqlite.connect(db_file) as conn:
        conn.isolation_level = "DEFERRED"
        c = conn.cursor()
        c.execute("BEGIN")

        for type_data in data:
            type_code = type_data.get("code")
            c.execute("SELECT id FROM usf_connection_types WHERE code = ?", (type_code,))
            type_row = c.fetchone()
            if not type_row:
                continue
            type_id = type_row[0]

            for group_data in type_data.get("usf_connection_groups", []):
                group_name = group_data.get("name")
                c.execute(
                    "SELECT id FROM usf_connection_groups WHERE name = ? AND connection_type_id = ?",
                    (group_name, type_id),
                )
                group_row = c.fetchone()
                if group_row:
                    group_id = group_row[0]
                else:
                    c.execute(
                        "INSERT INTO usf_connection_groups (name, connection_type_id) VALUES (?, ?)",
                        (group_name, type_id),
                    )
                    group_id = c.lastrowid

                for conn_data in group_data.get("usf_connections", []):
                    existing_id = _find_existing_connection_id(c, group_id, conn_data)
                    if existing_id is not None:
                        _update_connection(c, existing_id, conn_data)
                    else:
                        _insert_connection(c, conn_data, group_id)

        conn.commit()
        return fetch_connection_hierarchy(c)
