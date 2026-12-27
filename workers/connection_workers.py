import os
import sqlite3 as sqlite
import time
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, ThreadPoolExecutor, wait as futures_wait

from PySide6.QtCore import QObject, QRunnable, QThread, Signal
from db.db_connections import DB_FILE
import db
from db.catalog import oracle_queries, pg_queries, sqlite_queries
from db.inspection.schema_retrieval import _subprocess_fetch_servicenow_schema


class SchemaWorkerSignals(QObject):
    finished = Signal(object)
    error = Signal(object)
    source_loaded = Signal(object)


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
            cursor.execute(sqlite_queries.LIST_TABLES_AND_VIEWS)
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
            cursor.execute(pg_queries.LIST_USER_SCHEMA_NAMES)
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
            schema = db.get_csv_schema(self.conn_data)
            csv_files = (
                sorted(schema.keys())
                if schema
                else sorted(f for f in os.listdir(folder_path) if f.lower().endswith(".csv"))
            )
            try:
                self.signals.finished.emit({
                    "conn_data": self.conn_data,
                    "files": csv_files,
                    "schema": schema,
                })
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
            from db.engines.servicenow_metadata import fetch_servicenow_tables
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
            from db.engines.servicenow_metadata import fetch_servicenow_columns
            cols = fetch_servicenow_columns(self.conn_data, self.table_name)
            columns = [c["name"] for c in cols] if cols else []
            col_details = cols if cols else []
            if not columns:
                conn = db.create_servicenow_connection(self.conn_data)
                if conn:
                    try:
                        cursor = conn.cursor()
                        cursor.execute(sqlite_queries.pragma_table_info(self.table_name))
                        rows = cursor.fetchall()
                        columns = [row[1] for row in rows]
                        col_details = [
                            {
                                "name": row[1],
                                "label": row[1],
                                "type": str(row[2] or "") if len(row) > 2 else "",
                                "pk": bool(row[5]) if len(row) > 5 else False,
                            }
                            for row in rows
                        ]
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
                        "column_details": col_details,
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
            from db.engines.servicenow_dlt import sync_servicenow_table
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


class SalesforceSchemaWorker(QRunnable):
    """Loads the Salesforce SObject list off the GUI thread."""

    def __init__(self, conn_data: dict):
        super().__init__()
        self.conn_data = conn_data
        self.signals = SchemaWorkerSignals()

    def run(self):
        try:
            from db.engines.salesforce_metadata import fetch_salesforce_tables

            raw_tables = fetch_salesforce_tables(
                instance_url=self.conn_data.get("instance_url") or self.conn_data.get("host") or "",
                username=self.conn_data.get("username") or "",
                password=self.conn_data.get("password") or "",
                security_token=self.conn_data.get("security_token") or "",
                domain=self.conn_data.get("domain") or "login",
                client_id=self.conn_data.get("client_id") or "",
                client_secret=self.conn_data.get("client_secret") or "",
            )
            table_entries = [t for t in raw_tables if isinstance(t, dict) and t.get("name")]
            tables = [t["name"] for t in table_entries]
            try:
                self.signals.finished.emit({
                    "conn_data": self.conn_data,
                    "tables": tables,
                    "table_entries": table_entries,
                })
            except RuntimeError:
                pass
        except Exception as exc:
            try:
                self.signals.error.emit(str(exc))
            except RuntimeError:
                pass


class SalesforceSyncWorker(QRunnable):
    """Syncs or re-syncs a Salesforce SObject into local DuckDB cache off the GUI thread."""

    def __init__(self, conn_data: dict, table_name: str, limit: int = 5000):
        super().__init__()
        self.conn_data = conn_data
        self.table_name = table_name
        self.limit = limit
        self.signals = SchemaWorkerSignals()

    def run(self):
        try:
            from db.engines.duckdb_manager import DuckDBManager
            from db.engines.salesforce_dlt import sync_salesforce_table

            conn_id = self.conn_data.get("id") or "default"
            duckdb_path = DuckDBManager.get_salesforce_duckdb_path(conn_id)
            result = sync_salesforce_table(
                duckdb_path=duckdb_path,
                instance_url=self.conn_data.get("instance_url") or self.conn_data.get("host") or "",
                username=self.conn_data.get("username") or "",
                password=self.conn_data.get("password") or "",
                table_name=self.table_name,
                security_token=self.conn_data.get("security_token") or "",
                domain=self.conn_data.get("domain") or "login",
                client_id=self.conn_data.get("client_id") or "",
                client_secret=self.conn_data.get("client_secret") or "",
                limit=self.limit,
            )
            try:
                self.signals.finished.emit({
                    "table_name": self.table_name,
                    "db_path": duckdb_path,
                    "result": result,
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
            cursor.execute(oracle_queries.list_owners_for_object_types(self._OBJECT_TYPES))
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
    from db.engines.duckdb_manager import DuckDBManager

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
    elif source_type == "SALESFORCE":
        if alias in catalog:
            sf_tbls = [
                {"name": t["name"], "type": "TABLE"}
                for t in catalog[alias].get("main", [])
                if not t["name"].startswith("_dlt_")
            ]
            schemas_map = {"main": sf_tbls}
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
        cur.execute(pg_queries.LIST_TABLES_AND_VIEWS_SIMPLE)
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


def _resolve_selected_view_keys(ds: dict, source_type: str) -> tuple[set[tuple[str, str]], bool | None, str | None]:
    """Return ({(schema_lower, name_lower)}, connected_ok, error_msg) for views in a live Postgres/Oracle source."""
    try:
        if source_type == "POSTGRES":
            objs = _fetch_live_pg_objects(ds)
            view_keys = {
                (sch.lower(), name.lower())
                for sch, name, obj_type in objs
                if obj_type == "VIEW"
            }
            return view_keys, True, None
        if source_type in ("ORACLE", "ORACLE_DB"):
            from db.engines.duckdb_manager import DuckDBManager

            ds_opts = DuckDBManager._parse_source_options(ds)
            hide_sys = bool(ds_opts.get("hide_system_schemas", True))
            ora_objs = DuckDBManager.list_uds_oracle_objects(ds, hide_sys=hide_sys)
            view_keys = {
                (sch.lower(), obj["name"].lower())
                for sch, tbls in ora_objs.items()
                for obj in tbls
                if (obj.get("type") or "").upper() == "VIEW"
            }
            return view_keys, True, None
    except Exception as exc:
        return set(), False, str(exc)
    return set(), None, None


def _load_single_uds_source_entry(conn_data: dict, ds: dict) -> dict:
    """Connect and introspect a single UDS data source (live or cached)."""
    from db.engines.duckdb_manager import DuckDBManager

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
        lookup_ok: bool | None = None
        lookup_err: str | None = None
        if needs_type_lookup and source_type in ("POSTGRES", "ORACLE", "ORACLE_DB"):
            view_keys, lookup_ok, lookup_err = _resolve_selected_view_keys(ds, source_type)
        else:
            view_keys = set()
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
        if lookup_ok is not None:
            ok, msg = lookup_ok, lookup_err
        else:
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


_UDS_SOURCE_TIMEOUT_SEC = 30.0
_UDS_POLL_INTERVAL_SEC = 0.2


def _make_failed_uds_entry(ds: dict, error_msg: str) -> dict:
    """Build an unhealthy placeholder entry when a live UDS source fails or times out."""
    ds_copy = dict(ds)
    ds_copy["is_healthy"] = False
    ds_copy["health_error"] = error_msg
    ds_copy["mode_label"] = "Error"
    return {"ds_data": ds_copy, "schemas": {}, "foreign_tables": []}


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
            from db.engines.duckdb_manager import DuckDBManager

            conn_id = self.conn_data.get("id")
            raw_data_sources = db.get_data_sources_by_connection(conn_id) if conn_id else []
            if not raw_data_sources:
                raw_data_sources = self.conn_data.get("usf_data_sources", [])

            live_sources = [ds for ds in raw_data_sources if (ds.get("sync_mode") or "live").lower() != "cached"]
            cached_sources = [ds for ds in raw_data_sources if (ds.get("sync_mode") or "live").lower() == "cached"]
            entries_by_id: dict[int, dict] = {}

            if live_sources:
                pool = ThreadPoolExecutor(max_workers=min(4, len(live_sources)))
                try:
                    futures = {pool.submit(_load_single_uds_source_entry, self.conn_data, ds): ds for ds in live_sources}
                    pending = set(futures.keys())
                    deadline = time.monotonic() + _UDS_SOURCE_TIMEOUT_SEC
                    while pending:
                        if self._canceled:
                            return
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            for fut in pending:
                                ds = futures[fut]
                                fut.cancel()
                                entry = _make_failed_uds_entry(
                                    ds,
                                    f"Timed out after {int(_UDS_SOURCE_TIMEOUT_SEC)}s while connecting.",
                                )
                                entries_by_id[id(ds)] = entry
                                try:
                                    self.signals.source_loaded.emit({
                                        "conn_data": self.conn_data,
                                        "entry": entry,
                                    })
                                except RuntimeError:
                                    pass
                            break
                        done, pending = futures_wait(
                            pending,
                            timeout=min(_UDS_POLL_INTERVAL_SEC, remaining),
                            return_when=FIRST_COMPLETED,
                        )
                        for fut in done:
                            if self._canceled:
                                return
                            ds = futures[fut]
                            try:
                                entry = fut.result()
                            except Exception as ds_exc:
                                entry = _make_failed_uds_entry(ds, f"Timed out or failed: {ds_exc}")
                            entries_by_id[id(ds)] = entry
                            try:
                                self.signals.source_loaded.emit({
                                    "conn_data": self.conn_data,
                                    "entry": entry,
                                })
                            except RuntimeError:
                                pass
                finally:
                    pool.shutdown(wait=False, cancel_futures=True)

            unified_views = []
            seen_uv: set[tuple[str, str]] = set()
            if conn_id:
                for uv in db.get_unified_views_by_connection(conn_id):
                    key = (str(uv.get("schema_name", "")).lower(), str(uv.get("view_name", "")).lower())
                    if key not in seen_uv:
                        seen_uv.add(key)
                        unified_views.append(uv)
            uds_db_path = DuckDBManager.get_uds_duckdb_path(conn_id) if conn_id else ""
            if cached_sources or (uds_db_path and os.path.exists(uds_db_path)):
                uds_conn, statuses = DuckDBManager.create_uds_session(self.conn_data, data_sources=cached_sources)
                catalog = DuckDBManager.list_uds_catalog(uds_conn, hide_system=False)
                for ds in cached_sources:
                    if self._canceled:
                        return
                    alias = DuckDBManager.sanitize_alias(
                        ds.get("alias") or ds.get("short_name") or ds.get("source_name") or ds.get("name") or "source"
                    )
                    st = statuses.get(alias, {"ok": False, "error": "Not mounted", "mode": "Error"})
                    entry = _build_uds_ds_entry(ds, catalog, st)
                    entries_by_id[id(ds)] = entry
                    try:
                        self.signals.source_loaded.emit({
                            "conn_data": self.conn_data,
                            "entry": entry,
                        })
                    except RuntimeError:
                        pass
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
                                key = (str(sch_name).lower(), str(obj["name"]).lower())
                                if key not in seen_uv:
                                    seen_uv.add(key)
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

    def run(self):
        try:
            from db.metadata.connection_import import import_connections_hierarchy

            hierarchy_data = import_connections_hierarchy(self.data, db_file=DB_FILE)
            self.signals.finished.emit(hierarchy_data)
        except Exception as e:
            self.signals.error.emit(str(e))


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

