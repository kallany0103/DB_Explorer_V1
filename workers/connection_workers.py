import os
import json
import sqlite3 as sqlite
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor

from PySide6.QtCore import QObject, QRunnable, QThread, Signal
from db.db_connections import DB_FILE
import db
from db.schema_retrieval import _subprocess_fetch_servicenow_schema


class SchemaWorkerSignals(QObject):
    finished = Signal(object)
    error = Signal(object)


class SQLiteSchemaWorker(QRunnable):
    def __init__(self, conn_data):
        super().__init__()
        self.conn_data = conn_data
        self.signals = SchemaWorkerSignals()

    def run(self):
        db_path = self.conn_data.get("db_path")
        if not db_path or not os.path.exists(db_path):
            try:
                self.signals.error.emit(f"SQLite DB path not found: {db_path}")
            except RuntimeError:
                pass
            return

        conn = None
        try:
            conn = sqlite.connect(db_path)
            cursor = conn.cursor()
            cursor.execute(
                "SELECT name, type FROM sqlite_master "
                "WHERE type IN ('table', 'view') "
                "AND name NOT LIKE 'sqlite_%' "
                "ORDER BY type, name;"
            )
            rows = cursor.fetchall()
            try:
                self.signals.finished.emit({"conn_data": self.conn_data, "rows": rows})
            except RuntimeError:
                pass
        except Exception as exc:
            try:
                self.signals.error.emit(str(exc))
            except RuntimeError:
                pass
        finally:
            if conn:
                try:
                    conn.close()
                except Exception:
                    pass


class PostgresSchemaWorker(QRunnable):
    def __init__(self, conn_data):
        super().__init__()
        self.conn_data = conn_data
        self.signals = SchemaWorkerSignals()
        self._canceled = False

    def cancel(self):
        self._canceled = True

    def run(self):
        if self._canceled:
            return
        conn = None
        cursor = None
        try:
            app_name = f"Universal SQL Client (Schema) - {self.conn_data.get('database', 'postgres')}"
            conn = db.get_pooled_postgres_connection(self.conn_data, application_name=app_name, use_pool=True)

            if self._canceled:
                return
            if not conn:
                # The connection failed, the error was already logged by the pool
                try:
                    self.signals.error.emit("Failed to establish database connection.")
                except RuntimeError:
                    pass
                return

            cursor = conn.cursor()
            cursor.execute(
                "SELECT nspname FROM pg_namespace "
                "WHERE nspname NOT LIKE 'pg_%%' "
                "AND nspname != 'information_schema' "
                "ORDER BY nspname;"
            )
            schemas = [row[0] for row in cursor.fetchall()]
            if self._canceled:
                return
            try:
                self.signals.finished.emit({"conn_data": self.conn_data, "schemas": schemas})
            except RuntimeError:
                pass
        except Exception as exc:
            if not self._canceled:
                try:
                    self.signals.error.emit(str(exc))
                except RuntimeError:
                    pass
        finally:
            if cursor is not None:
                try:
                    cursor.close()
                except Exception:
                    pass
            if conn:
                try:
                    db.return_pooled_postgres_connection(self.conn_data, conn=conn)
                except Exception:
                    pass


class CsvSchemaWorker(QRunnable):
    def __init__(self, conn_data):
        super().__init__()
        self.conn_data = conn_data
        self.signals = SchemaWorkerSignals()

    def run(self):
        folder_path = self.conn_data.get("db_path")
        if not folder_path or not os.path.exists(folder_path):
            try:
                self.signals.error.emit(f"CSV folder not found: {folder_path}")
            except RuntimeError:
                pass
            return

        try:
            csv_files = [f for f in os.listdir(folder_path) if f.lower().endswith(".csv")]
            csv_files.sort()
            try:
                self.signals.finished.emit({"conn_data": self.conn_data, "files": csv_files})
            except RuntimeError:
                pass
        except Exception as exc:
            try:
                self.signals.error.emit(str(exc))
            except RuntimeError:
                pass


class ExcelSchemaWorker(QRunnable):
    """Fetches Excel sheet views and column metadata off the GUI thread."""

    def __init__(self, conn_data):
        super().__init__()
        self.conn_data = conn_data
        self.signals = SchemaWorkerSignals()

    def run(self):
        target_path = self.conn_data.get("db_path") or self.conn_data.get("file_path")
        if not target_path or not os.path.exists(target_path):
            try:
                self.signals.error.emit(f"Excel path not found: {target_path}")
            except RuntimeError:
                pass
            return

        try:
            schema = db.get_excel_schema(self.conn_data)
            try:
                self.signals.finished.emit({"conn_data": self.conn_data, "schema": schema})
            except RuntimeError:
                pass
        except Exception as exc:
            try:
                self.signals.error.emit(str(exc))
            except RuntimeError:
                pass


class ServiceNowSchemaWorker(QRunnable):
    """Loads the ServiceNow table list off the GUI thread using REST metadata."""

    def __init__(self, conn_data):
        super().__init__()
        self.conn_data = conn_data
        self.signals = SchemaWorkerSignals()
        self._canceled = False

    def cancel(self):
        self._canceled = True

    def run(self):
        if self._canceled:
            return
        try:
            from db.servicenow_metadata import fetch_servicenow_tables
            raw_tables = fetch_servicenow_tables(self.conn_data)
            if self._canceled:
                return
            if not raw_tables:
                raise ConnectionError("No tables found or access restricted on ServiceNow instance.")
            tables = [t[0] for t in raw_tables]
            table_entries = [{"name": t[0], "label": t[1]} for t in raw_tables]

            if not self._canceled:
                try:
                    self.signals.finished.emit(
                        {
                            "conn_data": self.conn_data,
                            "tables": tables,
                            "table_entries": table_entries,
                        }
                    )
                except RuntimeError:
                    pass
        except Exception as exc:
            if not self._canceled:
                try:
                    self.signals.error.emit(str(exc))
                except RuntimeError:
                    pass


class ERDSchemaFetchWorker(QRunnable):
    """Fetches the complete filtered schema for ERD generation off the GUI thread."""

    def __init__(self, item_data):
        super().__init__()
        self.item_data = item_data
        self.signals = SchemaWorkerSignals()

    def run(self):
        try:
            item_data = self.item_data
            db_type_val = (
                item_data.get("db_type") or item_data.get("type") or
                item_data.get("code") or ""
            ).upper()
            schema_name = item_data.get("schema_name")
            table_name  = item_data.get("table_name")
            conn_info   = item_data.get("conn_data") or item_data

            if "POSTGRES" in db_type_val:
                full_schema = db.get_postgres_schema(conn_info, schema_name=schema_name)
            elif "SQLITE" in db_type_val:
                sqlite_db_path = conn_info.get("db_path") if isinstance(conn_info, dict) else conn_info
                full_schema = db.get_sqlite_schema(sqlite_db_path)
            elif "CSV" in db_type_val:
                full_schema = db.get_csv_schema(conn_info)
            elif "EXCEL" in db_type_val or "XLSX" in db_type_val:
                full_schema = db.get_excel_schema(conn_info)
            elif "SERVICENOW" in db_type_val:
                with ProcessPoolExecutor(max_workers=1) as executor:
                    full_schema = executor.submit(
                        _subprocess_fetch_servicenow_schema, conn_info, table_name
                    ).result(timeout=300)
            elif "ORACLE" in db_type_val:
                full_schema = db.get_oracle_schema(conn_info, schema_name=schema_name)
            else:
                try:
                    self.signals.error.emit(
                        f"ERD generation is not supported for {db_type_val or 'unknown type'}"
                    )
                except RuntimeError:
                    pass
                return

            if not full_schema:
                try:
                    self.signals.error.emit("Could not retrieve schema data for ERD.")
                except RuntimeError:
                    pass
                return

            # Filter to just the requested table + its FK neighbours
            filtered_schema = full_schema
            if table_name:
                target = (
                    f"{schema_name}.{table_name}"
                    if schema_name and "POSTGRES" in db_type_val
                    else table_name
                )
                if target in full_schema:
                    related = {target}
                    for fk in full_schema[target].get("foreign_keys", []):
                        related.add(fk["table"])
                    for t_name, t_info in full_schema.items():
                        for fk in t_info.get("foreign_keys", []):
                            if fk["table"] == target:
                                related.add(t_name)
                    filtered_schema = {n: v for n, v in full_schema.items() if n in related}

            if not filtered_schema:
                try:
                    self.signals.error.emit("No related tables found for ERD.")
                except RuntimeError:
                    pass
                return

            try:
                self.signals.finished.emit(filtered_schema)
            except RuntimeError:
                pass
        except Exception as exc:
            try:
                self.signals.error.emit(str(exc))
            except RuntimeError:
                pass


class AvailableSchemasWorker(QThread):
    """Fetches available Postgres schema names off the GUI thread."""

    schemas_ready = Signal(list)

    def __init__(self, conn_data: dict, schema_data: dict, parent=None):
        super().__init__(parent)
        self.setObjectName("AvailableSchemasWorker")
        self._conn_data = conn_data
        self._schema_data = schema_data

    def run(self):
        _default_schema = "public"
        schemas: list[str] = []
        if self._conn_data:
            db_type = self._conn_data.get('db_type', '')
            if db_type == 'postgres':
                schemas = db.get_postgres_available_schemas(self._conn_data)
        if not schemas:
            fallback = {
                v.get('schema', _default_schema)
                for v in self._schema_data.values()
                if isinstance(v, dict)
            }
            fallback.discard('')
            schemas = sorted(fallback)
        if _default_schema not in schemas:
            schemas.insert(0, _default_schema)
        self.schemas_ready.emit(schemas)


class ServiceNowTableDetailsWorker(QRunnable):
    """Loads column metadata for a single ServiceNow table off the GUI thread."""

    def __init__(self, conn_data, table_name):
        super().__init__()
        self.conn_data = conn_data
        self.table_name = table_name
        self.signals = SchemaWorkerSignals()

    def run(self):
        try:
            from db.servicenow_metadata import fetch_servicenow_columns
            cols = fetch_servicenow_columns(self.conn_data, self.table_name)
            columns = [c["name"] for c in cols] if cols else []
            if not columns:
                conn = db.create_servicenow_connection(self.conn_data)
                if conn:
                    try:
                        cursor = conn.cursor()
                        cursor.execute(f"PRAGMA table_info('{self.table_name}')")
                        columns = [col[1] for col in cursor.fetchall()]
                    except Exception:
                        pass
                    finally:
                        conn.close()

            try:
                self.signals.finished.emit(
                    {
                        "conn_data": self.conn_data,
                        "table_name": self.table_name,
                        "columns": columns,
                        "column_details": cols if cols else [{"name": c, "label": c, "type": ""} for c in columns],
                    }
                )
            except RuntimeError:
                pass
        except Exception as exc:
            try:
                self.signals.error.emit(str(exc))
            except RuntimeError:
                pass


class ServiceNowSyncWorker(QRunnable):
    """Syncs or re-syncs a ServiceNow table into local DuckDB cache off the GUI thread."""

    def __init__(self, conn_data: dict, table_name: str, limit: int = 5000):
        super().__init__()
        self.conn_data = conn_data
        self.table_name = table_name
        self.limit = limit
        self.signals = SchemaWorkerSignals()

    def run(self):
        try:
            from db.servicenow_dlt import sync_servicenow_table
            db_path = sync_servicenow_table(self.conn_data, self.table_name, limit=self.limit)
            try:
                self.signals.finished.emit({
                    "table_name": self.table_name,
                    "db_path": db_path,
                    "status": "success",
                })
            except RuntimeError:
                pass
        except Exception as exc:
            try:
                self.signals.error.emit(str(exc))
            except RuntimeError:
                pass

class OracleSchemaWorker(QRunnable):
    """Fetches the list of accessible Oracle schema owners off the GUI thread.

    Emits ``{"conn_data": ..., "schemas": ["OWNER1", "OWNER2", ...]}`` so the
    UI can build a hierarchical Schemas → Owner → object-type groups tree, with
    per-group contents loaded lazily on expand.
    """

    # Object types we want to surface in the schema tree
    _OBJECT_TYPES = (
        "TABLE",
        "VIEW",
        "MATERIALIZED VIEW",
        "PROCEDURE",
        "FUNCTION",
        "SEQUENCE",
        "PACKAGE",
        "SYNONYM",
        "DATABASE LINK",
        "JAVA SOURCE",
        "JAVA CLASS",
    )

    def __init__(self, conn_data):
        super().__init__()
        self.conn_data = conn_data
        self.signals = SchemaWorkerSignals()

    def run(self):
        conn = None
        try:
            conn = db.get_pooled_oracle_connection(conn_data=self.conn_data)
            if not conn:
                try:
                    self.signals.error.emit("Failed to establish Oracle connection.")
                except RuntimeError:
                    pass
                return

            cursor = conn.cursor()
            placeholders = ",".join(f"'{t}'" for t in self._OBJECT_TYPES)
            cursor.execute(
                f"SELECT DISTINCT owner FROM all_objects "
                f"WHERE object_type IN ({placeholders}) "
                f"ORDER BY owner"
            )
            schemas = [row[0] for row in cursor.fetchall()]

            try:
                self.signals.finished.emit({"conn_data": self.conn_data, "schemas": schemas})
            except RuntimeError:
                pass
        except Exception as exc:
            try:
                self.signals.error.emit(str(exc))
            except RuntimeError:
                pass
        finally:
            if conn:
                try:
                    conn.close()
                except Exception:
                    pass


def _build_uds_ds_entry(ds: dict, catalog: dict, status_info: dict) -> dict:
    """Build a normalized schema-tree entry dict for a single UDS data source."""
    from db.duckdb_manager import DuckDBManager

    sys_schemas = {"information_schema", "pg_catalog", "system", "temp"}
    alias = DuckDBManager.sanitize_alias(
        ds.get("alias") or ds.get("short_name") or ds.get("source_name") or ds.get("name") or "source"
    )
    source_type = (ds.get("source_type") or ds.get("db_type") or "POSTGRES").upper()
    ds_opts = DuckDBManager._parse_source_options(ds)
    hide_sys = bool(ds_opts.get("hide_system_schemas", True))
    ds["is_healthy"] = bool(status_info.get("ok"))
    ds["health_error"] = status_info.get("error")
    ds["mode_label"] = status_info.get("mode") or "Live"
    ds["alias"] = alias

    sync_mode = (ds.get("sync_mode") or "live").lower()
    schemas_map: dict[str, list[dict[str, str]]] = {}
    is_flattened_main = False
    if source_type in ("CSV", "FILE", "FLAT_FILE", "EXCEL", "XLSX") or (
        source_type in ("ORACLE", "ORACLE_DB") and sync_mode == "cached" and alias not in catalog
    ):
        is_flattened_main = True
        for _cat_name, sch_dict in catalog.items():
            if alias in sch_dict:
                items = sch_dict[alias]
                if source_type in ("CSV", "FILE", "FLAT_FILE", "EXCEL", "XLSX"):
                    items = [{"name": t["name"], "type": "TABLE"} for t in items]
                schemas_map["main"] = items
                break
    elif source_type == "SERVICENOW":
        if alias in catalog:
            use_raw = bool(ds_opts.get("use_raw_values", False))
            target_sch = "_sn_raw_vals" if (use_raw and "_sn_raw_vals" in catalog[alias]) else "main"
            sn_tbls = [
                {"name": t["name"], "type": "TABLE"}
                for t in catalog[alias].get(target_sch, [])
                if not t["name"].startswith("_dlt_")
            ]
            schemas_map = {"main": sn_tbls}
    else:
        if alias in catalog:
            schemas_map = {
                sch: list(tbls)
                for sch, tbls in catalog[alias].items()
                if not (hide_sys and sch in sys_schemas)
            }
            schemas_map = {sch: tbls for sch, tbls in schemas_map.items() if tbls}
            if source_type.startswith("ORACLE") and "main" in schemas_map:
                main_items = schemas_map.pop("main", None)
                if main_items and not schemas_map:
                    real_owner = str(ds.get("schema_name") or ds.get("user") or "SYSTEM").strip().upper()
                    schemas_map[real_owner] = main_items

    selected = ds.get("selected_tables") or []
    if selected:
        allowed = {
            (
                (item.get("schema") or item.get("schema_name") or "").lower(),
                (item.get("table") or item.get("name") or item.get("table_name") or "").lower(),
            )
            for item in selected
            if isinstance(item, dict)
        }
        if allowed:
            allowed_tables = {tbl for _sch, tbl in allowed}
            filtered_map: dict[str, list[dict[str, str]]] = {}
            for sch_name, tbls in schemas_map.items():
                kept = [
                    t for t in tbls
                    if (sch_name.lower(), t["name"].lower()) in allowed
                    or ("", t["name"].lower()) in allowed
                    or (is_flattened_main and t["name"].lower() in allowed_tables)
                ]
                if kept:
                    filtered_map[sch_name] = kept
            schemas_map = filtered_map

    foreign_tables = [
        {"table_name": t["name"], "schema_name": sch_name, "table_type": t["type"]}
        for sch_name, tbls in schemas_map.items()
        for t in tbls
    ]
    return {"ds_data": ds, "schemas": schemas_map, "foreign_tables": foreign_tables}


def _fetch_live_pg_objects(ds: dict) -> list[tuple[str, str, str]]:
    """Fetch (schema, name, 'TABLE'|'VIEW') directly from a PostgreSQL UDS source."""
    pg_conn = db.get_pooled_postgres_connection(ds, use_pool=False)
    if not pg_conn:
        return []
    try:
        cur = pg_conn.cursor()
        cur.execute(
            "SELECT table_schema::text, table_name::text, table_type::text "
            "FROM information_schema.tables "
            "WHERE table_type IN ('BASE TABLE', 'VIEW') "
            "ORDER BY table_schema, table_name"
        )
        return [
            (str(s), str(t), "VIEW" if str(tt).upper() == "VIEW" else "TABLE")
            for s, t, tt in cur.fetchall()
            if s and t
        ]
    finally:
        try:
            pg_conn.close()
        except Exception:
            pass


def _resolve_selected_view_keys(ds: dict, source_type: str) -> set[tuple[str, str]]:
    """Return {(schema_lower, name_lower)} for views in a live Postgres/Oracle UDS source."""
    try:
        if source_type == "POSTGRES":
            return {
                (sch.lower(), name.lower())
                for sch, name, obj_type in _fetch_live_pg_objects(ds)
                if obj_type == "VIEW"
            }
        if source_type in ("ORACLE", "ORACLE_DB"):
            from db.duckdb_manager import DuckDBManager

            ora_objs = DuckDBManager.list_uds_oracle_objects(ds, hide_sys=False)
            return {
                (sch.lower(), obj["name"].lower())
                for sch, tbls in ora_objs.items()
                for obj in tbls
                if (obj.get("type") or "").upper() == "VIEW"
            }
    except Exception:
        pass
    return set()


def _load_single_uds_source_entry(conn_data: dict, ds: dict) -> dict:
    """Connect and introspect a single UDS data source (live or cached)."""
    from db.duckdb_manager import DuckDBManager

    sync_mode = (ds.get("sync_mode") or "live").lower()
    selected = ds.get("selected_tables") or []
    source_type = (ds.get("source_type") or ds.get("db_type") or "POSTGRES").upper()
    alias = DuckDBManager.sanitize_alias(
        ds.get("alias") or ds.get("short_name") or ds.get("source_name") or ds.get("name") or "source"
    )

    if sync_mode != "cached" and selected and source_type in ("POSTGRES", "ORACLE", "ORACLE_DB", "SQLITE"):
        schemas_map: dict[str, list[dict[str, str]]] = {}
        foreign_tables: list[dict[str, str]] = []
        needs_type_lookup = any(
            isinstance(item, dict) and not (item.get("type") or item.get("table_type"))
            for item in selected
        )
        view_keys = (
            _resolve_selected_view_keys(ds, source_type)
            if needs_type_lookup and source_type in ("POSTGRES", "ORACLE", "ORACLE_DB")
            else set()
        )
        for item in selected:
            if not isinstance(item, dict):
                continue
            default_sch = (
                str(ds.get("schema_name") or ds.get("user") or "").strip().upper()
                if source_type.startswith("ORACLE")
                else "main"
            ) or "main"
            sch_name = item.get("schema") or item.get("schema_name") or default_sch
            tbl_name = item.get("table") or item.get("name") or item.get("table_name") or ""
            if not tbl_name:
                continue
            explicit_type = item.get("type") or item.get("table_type")
            if explicit_type:
                t_type = str(explicit_type).upper()
            elif (sch_name.lower(), tbl_name.lower()) in view_keys:
                t_type = "VIEW"
            else:
                t_type = "TABLE"
            schemas_map.setdefault(sch_name, []).append({"name": tbl_name, "type": t_type})
            foreign_tables.append({"table_name": tbl_name, "schema_name": sch_name, "table_type": t_type})
        ok, msg, _ms = db.test_data_source_connection(ds)
        ds["is_healthy"] = bool(ok)
        ds["health_error"] = None if ok else msg
        ds["mode_label"] = "Local File" if source_type == "SQLITE" else "Live"
        ds["alias"] = alias
        return {"ds_data": ds, "schemas": schemas_map, "foreign_tables": foreign_tables}

    if sync_mode != "cached" and source_type in ("ORACLE", "ORACLE_DB"):
        ds_opts = DuckDBManager._parse_source_options(ds)
        hide_sys = bool(ds_opts.get("hide_system_schemas", True))
        try:
            schemas_map = DuckDBManager.list_uds_oracle_objects(ds, hide_sys=hide_sys)
            ds["is_healthy"] = True
            ds["health_error"] = None
            ds["mode_label"] = "Live"
            ds["alias"] = alias
            foreign_tables = [
                {"table_name": t["name"], "schema_name": sch_name, "table_type": t["type"]}
                for sch_name, tbls in schemas_map.items()
                for t in tbls
            ]
            return {"ds_data": ds, "schemas": schemas_map, "foreign_tables": foreign_tables}
        except Exception as exc:
            ds["is_healthy"] = False
            ds["health_error"] = str(exc)
            ds["mode_label"] = "Error"
            ds["alias"] = alias
            return {"ds_data": ds, "schemas": {}, "foreign_tables": []}

    session_conn = None
    try:
        cfg = dict(conn_data)
        if sync_mode != "cached":
            cfg["storage_mode"] = "memory"
        session_conn, statuses = DuckDBManager.create_uds_session(cfg, data_sources=[ds])
        catalog = DuckDBManager.list_uds_catalog(session_conn, hide_system=False)
        if source_type == "POSTGRES" and alias in catalog:
            try:
                pg_objs = _fetch_live_pg_objects(ds)
                if pg_objs:
                    pg_types = {(s, t): tt for s, t, tt in pg_objs}
                    updated_catalog: dict[str, list[dict[str, str]]] = {}
                    for sch, tbls in catalog[alias].items():
                        kept = []
                        for t in tbls:
                            key = (sch, t["name"])
                            if key in pg_types:
                                kept.append({"name": t["name"], "type": pg_types[key]})
                        if kept:
                            updated_catalog[sch] = kept
                    existing_keys = {
                        (sch, t["name"])
                        for sch, tbls in updated_catalog.items()
                        for t in tbls
                    }
                    for (sch, tbl_name), obj_type in pg_types.items():
                        if (sch, tbl_name) not in existing_keys:
                            updated_catalog.setdefault(sch, []).append({
                                "name": tbl_name,
                                "type": obj_type,
                            })
                    catalog[alias] = updated_catalog
            except Exception:
                pass
        st = statuses.get(alias, {"ok": False, "error": "Not mounted", "mode": "Error"})
        return _build_uds_ds_entry(ds, catalog, st)
    finally:
        if session_conn is not None:
            try:
                session_conn.close()
            except Exception:
                pass


class UDSSingleDataSourceWorker(QRunnable):
    """Refreshes and reconnects a single UDS data source off the GUI thread."""

    def __init__(self, conn_data: dict, ds_data: dict):
        super().__init__()
        self.conn_data = conn_data
        self.ds_data = ds_data
        self.signals = SchemaWorkerSignals()

    def run(self):
        try:
            entry = _load_single_uds_source_entry(self.conn_data, dict(self.ds_data))
            try:
                self.signals.finished.emit({
                    "conn_data": self.conn_data,
                    "entry": entry,
                })
            except RuntimeError:
                pass
        except Exception as exc:
            try:
                self.signals.error.emit(str(exc))
            except RuntimeError:
                pass


class UDSSchemaWorker(QRunnable):
    """Fetches all data sources, schemas, tables, and unified views for a UDS workspace off the GUI thread."""

    def __init__(self, conn_data):
        super().__init__()
        self.conn_data = conn_data
        self.signals = SchemaWorkerSignals()
        self._canceled = False

    def cancel(self):
        self._canceled = True

    def run(self):
        if self._canceled:
            return
        uds_conn = None
        try:
            from db.duckdb_manager import DuckDBManager

            conn_id = self.conn_data.get("id")
            raw_data_sources = db.get_data_sources_by_connection(conn_id) if conn_id else []
            if not raw_data_sources:
                raw_data_sources = self.conn_data.get("usf_data_sources", [])

            live_sources = [ds for ds in raw_data_sources if (ds.get("sync_mode") or "live").lower() != "cached"]
            cached_sources = [ds for ds in raw_data_sources if (ds.get("sync_mode") or "live").lower() == "cached"]
            entries_by_id: dict[int, dict] = {}

            if live_sources:
                with ThreadPoolExecutor(max_workers=min(4, len(live_sources))) as pool:
                    futures = {pool.submit(_load_single_uds_source_entry, self.conn_data, ds): ds for ds in live_sources}
                    for fut, ds in futures.items():
                        if self._canceled:
                            return
                        try:
                            entries_by_id[id(ds)] = fut.result(timeout=30)
                        except Exception as ds_exc:
                            ds_copy = dict(ds)
                            ds_copy["is_healthy"] = False
                            ds_copy["health_error"] = f"Timed out or failed: {ds_exc}"
                            ds_copy["mode_label"] = "Error"
                            entries_by_id[id(ds)] = {
                                "ds_data": ds_copy,
                                "schemas": {},
                                "foreign_tables": [],
                            }

            unified_views = []
            uds_db_path = DuckDBManager.get_uds_duckdb_path(conn_id) if conn_id else ""
            if cached_sources or (uds_db_path and os.path.exists(uds_db_path)):
                uds_conn, statuses = DuckDBManager.create_uds_session(self.conn_data, data_sources=cached_sources)
                catalog = DuckDBManager.list_uds_catalog(uds_conn, hide_system=False)
                for ds in cached_sources:
                    alias = DuckDBManager.sanitize_alias(
                        ds.get("alias") or ds.get("short_name") or ds.get("source_name") or ds.get("name") or "source"
                    )
                    st = statuses.get(alias, {"ok": False, "error": "Not mounted", "mode": "Error"})
                    entries_by_id[id(ds)] = _build_uds_ds_entry(ds, catalog, st)
                attached_aliases = {
                    DuckDBManager.sanitize_alias(
                        d.get("alias") or d.get("short_name") or d.get("source_name") or d.get("name") or "source"
                    )
                    for d in raw_data_sources
                }
                for cat_name, sch_dict in catalog.items():
                    if cat_name not in attached_aliases:
                        for sch_name in ("main", "uds_views"):
                            for obj in sch_dict.get(sch_name, []):
                                unified_views.append({
                                    "view_name": obj["name"],
                                    "schema_name": sch_name,
                                    "object_type": obj["type"],
                                })

            data_sources_result = [entries_by_id[id(ds)] for ds in raw_data_sources if id(ds) in entries_by_id]

            try:
                self.signals.finished.emit({
                    "conn_data": self.conn_data,
                    "data_sources": data_sources_result,
                    "unified_views": unified_views,
                })
            except RuntimeError:
                pass
        except Exception as exc:
            try:
                self.signals.error.emit(str(exc))
            except RuntimeError:
                pass
        finally:
            if uds_conn is not None:
                try:
                    uds_conn.close()
                except Exception:
                    pass



# Backward compatibility alias
UDSDataSourceSchemaWorker = UDSSchemaWorker


class DataSourcePingSignals(QObject):
    finished = Signal(dict)
    error = Signal(str)


class DataSourcePingWorker(QRunnable):
    """Asynchronous background worker to test data source connection health."""

    def __init__(self, ds_data: dict, host_conn_data: dict = None):
        super().__init__()
        self.ds_data = ds_data
        self.host_conn_data = host_conn_data
        self.signals = DataSourcePingSignals()

    def run(self):
        try:
            is_connected, message, latency_ms = db.test_data_source_connection(
                self.ds_data, self.host_conn_data
            )
            self.signals.finished.emit({
                "ds_data": self.ds_data,
                "is_connected": is_connected,
                "message": message,
                "latency_ms": latency_ms
            })
        except Exception as exc:
            self.signals.error.emit(str(exc))

class ImportWorkerSignals(QObject):
    finished = Signal(list)   # emits hierarchy_data fetched on background thread
    error = Signal(str)

class ImportConnectionsWorker(QRunnable):
    def __init__(self, data):
        super().__init__()
        self.data = data
        self.signals = ImportWorkerSignals()

    def _insert_connection(self, c, conn_data, group_id):
        cfg_json = conn_data.get("config_json")
        if isinstance(cfg_json, dict):
            cfg_json = json.dumps(cfg_json)
        elif not cfg_json:
            cfg_json = "{}"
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
                (conn_data.get("name"), conn_data.get("short_name"), group_id,
                 conn_data.get("instance_url"), conn_data.get("user"), conn_data.get("password"),
                 cfg_json, auth_type, ssl_mode),
            )
        else:
            c.execute(
                'INSERT INTO usf_connections (name, short_name, connection_group_id, host, "database", "user", password, port, dsn, role, config_json, auth_type, ssl_mode) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                (conn_data.get("name"), conn_data.get("short_name"), group_id,
                 conn_data.get("host"), conn_data.get("database"), conn_data.get("user"),
                 conn_data.get("password"), conn_data.get("port"), conn_data.get("dsn"),
                 conn_data.get("role", "Normal"), cfg_json, auth_type, ssl_mode),
            )

    def _update_connection(self, c, conn_id, conn_data):
        cfg_json = conn_data.get("config_json")
        if isinstance(cfg_json, dict):
            cfg_json = json.dumps(cfg_json)
        elif not cfg_json:
            cfg_json = "{}"
        auth_type = conn_data.get("auth_type")
        ssl_mode = conn_data.get("ssl_mode")

        if conn_data.get("db_path"):
            c.execute("UPDATE usf_connections SET short_name=?, db_path=?, config_json=?, auth_type=?, ssl_mode=? WHERE id=?",
                      (conn_data.get("short_name"), conn_data.get("db_path"), cfg_json, auth_type, ssl_mode, conn_id))
        elif conn_data.get("instance_url"):
            c.execute('UPDATE usf_connections SET short_name=?, instance_url=?, "user"=?, password=?, config_json=?, auth_type=?, ssl_mode=? WHERE id=?',
                      (conn_data.get("short_name"), conn_data.get("instance_url"), conn_data.get("user"), conn_data.get("password"),
                       cfg_json, auth_type, ssl_mode, conn_id))
        else:
            c.execute('UPDATE usf_connections SET short_name=?, host=?, "database"=?, "user"=?, password=?, port=?, dsn=?, role=?, config_json=?, auth_type=?, ssl_mode=? WHERE id=?',
                      (conn_data.get("short_name"), conn_data.get("host"), conn_data.get("database"), conn_data.get("user"),
                       conn_data.get("password"), conn_data.get("port"), conn_data.get("dsn"),
                       conn_data.get("role", "Normal"), cfg_json, auth_type, ssl_mode, conn_id))

    def run(self):
       
        try:
            with sqlite.connect(DB_FILE) as conn:
                conn.isolation_level = "DEFERRED"  
                c = conn.cursor()
                c.execute("BEGIN")

                for type_data in self.data:
                    type_code = type_data.get('code')
                    c.execute("SELECT id FROM usf_connection_types WHERE code = ?", (type_code,))
                    type_row = c.fetchone()
                    if not type_row:
                        continue
                    type_id = type_row[0]

                    for group_data in type_data.get('usf_connection_groups', []):
                        group_name = group_data.get('name')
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

                        for conn_data in group_data.get('usf_connections', []):
                            if conn_data.get("db_path"):
                                c.execute(
                                    "SELECT id FROM usf_connections WHERE connection_group_id = ? AND name = ? AND short_name = ? AND db_path IS ?",
                                    (group_id, conn_data.get('name'), conn_data.get('short_name'), conn_data.get('db_path'))
                                )
                            elif conn_data.get("instance_url"):
                                c.execute(
                                    'SELECT id FROM usf_connections WHERE connection_group_id = ? AND name = ? AND short_name = ? AND instance_url IS ? AND "user" IS ?',
                                    (group_id, conn_data.get('name'), conn_data.get('short_name'), conn_data.get('instance_url'), conn_data.get('user'))
                                )
                            else:
                                c.execute(
                                    'SELECT id FROM usf_connections WHERE connection_group_id = ? AND name = ? AND short_name = ? AND host IS ? AND "database" IS ? AND "user" IS ? AND port IS ?',
                                    (group_id, conn_data.get('name'), conn_data.get('short_name'), conn_data.get('host'), conn_data.get('database'), conn_data.get('user'), conn_data.get('port'))
                                )
                                
                            row = c.fetchone()
                            if row:
                                self._update_connection(c, row[0], conn_data)
                            else:
                                self._insert_connection(c, conn_data, group_id)

                conn.commit()

                hierarchy_data = self._fetch_hierarchy(c)

            self.signals.finished.emit(hierarchy_data)
        except Exception as e:
            self.signals.error.emit(str(e))

    @staticmethod
    def _fetch_hierarchy(c):
        """Fetch full hierarchy using 3 flat queries instead of N+1 nested loops."""

        c.execute("SELECT id, code, name FROM usf_connection_types")
        type_rows = c.fetchall()

        types_by_id   = {r[0]: {'id': r[0], 'code': r[1], 'name': r[2], 'usf_connection_groups': {}} for r in type_rows}
        type_code_by_group_id = {}  

        c.execute("SELECT id, name, connection_type_id FROM usf_connection_groups")
        group_rows = c.fetchall()
        groups_by_id = {}
        for g_id, g_name, t_id in group_rows:
            t_code = types_by_id[t_id]['code'] if t_id in types_by_id else ''
            group_entry = {'id': g_id, 'name': g_name, 'usf_connections': {}}
            groups_by_id[g_id] = group_entry
            type_code_by_group_id[g_id] = t_code
            if t_id in types_by_id:
                types_by_id[t_id]['usf_connection_groups'][g_id] = group_entry

        c.execute(
            'SELECT id, name, short_name, host, "database", "user", password, port, dsn, '
            '       db_path, instance_url, connection_group_id, role, config_json, auth_type, ssl_mode '
            'FROM usf_connections'
        )
        conn_rows = c.fetchall()
        conns_by_id = {}
        for row in conn_rows:
            conn_id, name, short_name, host, db, user, pwd, port, dsn, db_path, instance_url, g_id, role, cfg_json, a_type, s_mode = row
            code = type_code_by_group_id.get(g_id, '')
            conn_entry = {
                "id": conn_id, "name": name, "short_name": short_name,
                "host": host, "database": db, "user": user, "password": pwd,
                "port": port, "dsn": dsn, "db_path": db_path,
                "instance_url": instance_url, "db_type": code.lower(),
                "role": role or "Normal",
                "config_json": cfg_json or "{}",
                "auth_type": a_type or "PASSWORD",
                "ssl_mode": s_mode or "PREFER",
                "usf_data_sources": [],
            }
            conns_by_id[conn_id] = conn_entry
            if g_id in groups_by_id:
                groups_by_id[g_id]['usf_connections'][conn_id] = conn_entry

        c.execute(
            """SELECT id, source_name, display_name, source_type, host, port,
                      database_name, username, password, schema_name, service_url,
                      file_path, config_json, linked_connection_id, alias, sync_mode,
                      read_only, options_json, connection_id
               FROM usf_data_sources
               ORDER BY connection_id, COALESCE(alias, source_name)"""
        )
        for ds in c.fetchall():
            (ds_id, ds_src, ds_disp, ds_type, ds_host, ds_port, ds_db,
             ds_user, ds_pwd, ds_schema, ds_url, ds_fpath, ds_cfg,
             ds_linked_id, ds_alias, ds_sync, ds_ro, ds_opts, conn_id) = ds
            if conn_id in conns_by_id:
                conns_by_id[conn_id]["usf_data_sources"].append({
                    "id": ds_id, "connection_id": conn_id,
                    "source_name": ds_src, "short_name": ds_src,
                    "name": ds_disp, "display_name": ds_disp,
                    "source_type": ds_type, "host": ds_host, "port": ds_port,
                    "database": ds_db, "database_name": ds_db,
                    "user": ds_user, "username": ds_user, "password": ds_pwd,
                    "schema": ds_schema, "schema_name": ds_schema,
                    "service_url": ds_url, "file_path": ds_fpath,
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
            type_out = {'id': t_id, 'code': t_code, 'name': t_name, 'usf_connection_groups': []}
            for g_id, g_name, g_type_id in group_rows:
                if g_type_id != t_id:
                    continue
                g_node = groups_by_id[g_id]
                type_out['usf_connection_groups'].append({
                    'id': g_id, 'name': g_name,
                    'usf_connections': list(g_node['usf_connections'].values()),
                })
            result.append(type_out)
        return result


# ── Sync Foreign Schema Worker ────────────────────────────────────────────────

class SyncForeignSchemaSignals(QObject):
    finished = Signal(dict)   # {"server_name": str, "local_schema": str, "count": int}
    error    = Signal(str)


class SyncForeignSchemaWorker(QRunnable):
    """Background worker to run IMPORT FOREIGN SCHEMA without blocking the UI."""

    def __init__(self, host_conn_data: dict, ds_data: dict, source_type: str):
        super().__init__()
        self.host_conn_data = host_conn_data
        self.ds_data        = ds_data
        self.source_type    = source_type.upper()
        self.signals        = SyncForeignSchemaSignals()

    def run(self):
        try:
            if self.source_type == "SQLITE":
                server_name, local_schema, count = db.sync_sqlite_fdw_schema(
                    self.host_conn_data, self.ds_data
                )
            else:
                server_name, local_schema, count = db.sync_postgres_fdw_schema(
                    self.host_conn_data, self.ds_data
                )
            self.signals.finished.emit({
                "server_name":  server_name,
                "local_schema": local_schema,
                "count":        count,
            })
        except Exception as exc:
            self.signals.error.emit(str(exc))

# ── Table Script Worker ───────────────────────────────────────────────────────

class TableScriptWorkerSignals(QObject):
    finished = Signal(str)
    error = Signal(str)


class TableScriptWorker(QRunnable):
    """Background worker to generate table scripts without blocking UI."""

    def __init__(self, task_fn, *args, **kwargs):
        super().__init__()
        self.setAutoDelete(False)
        self.task_fn = task_fn
        self.args = args
        self.kwargs = kwargs
        self.signals = TableScriptWorkerSignals()

    def run(self):
        try:
            sql = self.task_fn(*self.args, **self.kwargs)
            try:
                self.signals.finished.emit(sql or "")
            except RuntimeError:
                pass
        except Exception as exc:
            try:
                self.signals.error.emit(str(exc))
            except RuntimeError:
                pass

