"""Unit tests for Salesforce PODs (registry, metadata, DuckDB/dlt sync, connection)."""

from __future__ import annotations

import sys
import types
from unittest.mock import MagicMock

import dlt
import duckdb

from db.connectors import get_connector
from db.db_connections import create_salesforce_connection
from db.engines.salesforce_dlt import get_synced_tables, sync_salesforce_table
from db.engines.salesforce_metadata import (
    fetch_salesforce_columns,
    fetch_salesforce_tables,
    test_salesforce_connection as check_salesforce_connection,
)


def _install_mock_simple_salesforce(monkeypatch, mock_sf: MagicMock) -> None:
    """Install a fake simple_salesforce module in sys.modules."""
    fake_mod = types.ModuleType("simple_salesforce")
    fake_mod.Salesforce = MagicMock(return_value=mock_sf)
    monkeypatch.setitem(sys.modules, "simple_salesforce", fake_mod)


def test_salesforce_connector_registered():
    spec = get_connector("SALESFORCE")
    assert spec is not None
    assert spec.code == "SALESFORCE"
    assert spec.display_name == "Salesforce PODs"
    assert spec.icon_path == "assets/salesforce.svg"
    assert spec.is_read_only_default is True


def test_salesforce_metadata_operations(monkeypatch):
    mock_sf = MagicMock()
    mock_sf.describe.return_value = {
        "sobjects": [
            {"name": "Account", "label": "Account", "queryable": True, "custom": False},
            {"name": "HiddenObj", "label": "Hidden", "queryable": False, "custom": False},
        ]
    }
    mock_sf.Account.describe.return_value = {
        "fields": [
            {"name": "Id", "label": "Account ID", "type": "id", "length": 18, "nillable": False},
            {"name": "Name", "label": "Account Name", "type": "string", "length": 255, "nillable": False},
        ]
    }
    _install_mock_simple_salesforce(monkeypatch, mock_sf)

    ok, msg = check_salesforce_connection(instance_url="login", username="u", password="p")
    assert ok is True
    assert "2 SObjects" in msg

    tables = fetch_salesforce_tables(instance_url="login", username="u", password="p")
    assert [t["name"] for t in tables] == ["Account"]

    cols = fetch_salesforce_columns(instance_url="login", username="u", password="p", table_name="Account")
    assert [c["name"] for c in cols] == ["Id", "Name"]


def test_salesforce_sync_and_duckdb_session(monkeypatch, tmp_path):
    mock_sf = MagicMock()
    mock_sf.Account.describe.return_value = {
        "fields": [
            {"name": "Id", "label": "Account ID", "type": "id", "length": 18, "nillable": False},
            {"name": "Name", "label": "Account Name", "type": "string", "length": 255, "nillable": False},
        ]
    }
    mock_sf.query_all.return_value = {
        "records": [
            {"attributes": {"type": "Account"}, "Id": "001xx000003DGbYAAW", "Name": "Acme"},
            {"attributes": {"type": "Account"}, "Id": "001xx000003DGbZAAW", "Name": "Globex"},
        ]
    }
    _install_mock_simple_salesforce(monkeypatch, mock_sf)

    orig_pipeline = dlt.pipeline
    pipelines_dir = str(tmp_path / "dlt_pipelines")
    monkeypatch.setattr(
        dlt,
        "pipeline",
        lambda *args, **kwargs: orig_pipeline(*args, pipelines_dir=pipelines_dir, **kwargs),
    )

    db_path = str(tmp_path / "salesforce_test.duckdb")
    res = sync_salesforce_table(
        duckdb_path=db_path,
        instance_url="login",
        username="u",
        password="p",
        table_name="Account",
    )
    assert res["rows_synced"] == 2

    synced = get_synced_tables(db_path)
    assert synced == [{"name": "Account", "row_count": 2}]

    with duckdb.connect(db_path, read_only=True) as conn:
        rows = conn.execute("SELECT Id, Name FROM main.Account ORDER BY Name").fetchall()
        assert rows == [
            ("001xx000003DGbYAAW", "Acme"),
            ("001xx000003DGbZAAW", "Globex"),
        ]


def test_create_salesforce_connection(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "db.engines.duckdb_manager.DuckDBManager.get_salesforce_duckdb_path",
        lambda conn_id: str(tmp_path / f"salesforce_{conn_id}.duckdb"),
    )
    conn = create_salesforce_connection({"id": "sf1"})
    assert conn is not None
    conn.close()


def test_salesforce_udp_integration(tmp_path, monkeypatch):
    from db.engines.duckdb_manager import DuckDBManager
    from db.engines.salesforce_metadata import extract_salesforce_params
    from db.engines.unified_view_builder import SourceTableNode
    from db.inspection.introspection import fetch_source_schema_objects

    sf_db_path = str(tmp_path / "salesforce_42.duckdb")
    monkeypatch.setattr(
        "db.engines.duckdb_manager.DuckDBManager.get_salesforce_duckdb_path",
        lambda conn_id: sf_db_path,
    )

    stmts = DuckDBManager.build_attach_sql({
        "source_type": "SALESFORCE",
        "alias": "sf_crm",
        "linked_connection_id": 42,
    })
    assert len(stmts) == 1
    assert 'AS "sf_crm" (READ_ONLY)' in stmts[0]

    node = SourceTableNode(
        node_id="n1",
        source_alias="sf_crm",
        source_type="SALESFORCE",
        sync_mode="Live",
        schema_name="main",
        table_name="Account",
        table_alias="a",
    )
    assert node.qualified_name() == 'sf_crm."Account"'

    params = extract_salesforce_params({
        "host": "myorg.my.salesforce.com",
        "user": "admin@example.com",
        "options": {"security_token": "tok123", "domain": "test"},
    })
    assert params["instance_url"] == "myorg.my.salesforce.com"
    assert params["username"] == "admin@example.com"
    assert params["security_token"] == "tok123"
    assert params["domain"] == "test"

    mock_sf = MagicMock()
    mock_sf.describe.return_value = {
        "sobjects": [
            {"name": "Account", "label": "Account", "queryable": True, "custom": False},
            {"name": "Contact", "label": "Contact", "queryable": True, "custom": False},
        ]
    }
    _install_mock_simple_salesforce(monkeypatch, mock_sf)

    objs = fetch_source_schema_objects({
        "source_type": "SALESFORCE",
        "instance_url": "myorg.my.salesforce.com",
        "username": "u",
        "password": "p",
    })
    assert objs == {
        "main": [
            {"name": "Account", "type": "TABLE"},
            {"name": "Contact", "type": "TABLE"},
        ]
    }
