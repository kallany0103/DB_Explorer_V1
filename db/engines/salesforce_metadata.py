"""Salesforce REST/Bulk API metadata and connection testing using simple-salesforce."""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Tuple

logger = logging.getLogger(__name__)


def _normalize_domain(instance_url: str, domain: str = "login") -> str:
    """Resolve Salesforce domain from an instance URL or domain string."""
    raw = (instance_url or "").strip()
    if raw:
        raw = raw.replace("https://", "").replace("http://", "").rstrip("/")
        if raw.endswith(".my.salesforce.com") or raw.endswith(".salesforce.com"):
            return raw.split(".salesforce.com")[0]
        return raw
    return (domain or "login").strip() or "login"


def _create_client(
    instance_url: str = "",
    username: str = "",
    password: str = "",
    security_token: str = "",
    domain: str = "login",
    client_id: str = "",
    client_secret: str = "",
) -> Any:
    """Instantiate a simple_salesforce.Salesforce client."""
    try:
        from simple_salesforce import Salesforce
    except ImportError as exc:
        raise ImportError(
            "simple-salesforce is required for Salesforce PODs. "
            "Install it with: pip install simple-salesforce"
        ) from exc

    resolved_domain = _normalize_domain(instance_url, domain)
    kwargs: Dict[str, Any] = {"domain": resolved_domain}
    if client_id and client_secret:
        kwargs["consumer_key"] = client_id
        kwargs["consumer_secret"] = client_secret
    if username:
        kwargs["username"] = username
    if password:
        kwargs["password"] = password
    if security_token:
        kwargs["security_token"] = security_token
    return Salesforce(**kwargs)


def test_salesforce_connection(
    instance_url: str = "",
    username: str = "",
    password: str = "",
    security_token: str = "",
    domain: str = "login",
    client_id: str = "",
    client_secret: str = "",
) -> Tuple[bool, str]:
    """Test connectivity to a Salesforce org via REST API."""
    try:
        sf = _create_client(
            instance_url=instance_url,
            username=username,
            password=password,
            security_token=security_token,
            domain=domain,
            client_id=client_id,
            client_secret=client_secret,
        )
        desc = sf.describe()
        count = len(desc.get("sobjects", []))
        return True, f"Connected to Salesforce ({count} SObjects available)."
    except Exception as exc:
        logger.warning("Salesforce connection test failed: %s", exc)
        return False, str(exc)


def fetch_salesforce_tables(
    instance_url: str = "",
    username: str = "",
    password: str = "",
    security_token: str = "",
    domain: str = "login",
    client_id: str = "",
    client_secret: str = "",
    queryable_only: bool = True,
) -> List[Dict[str, str]]:
    """Fetch available Salesforce SObjects via global describe."""
    sf = _create_client(
        instance_url=instance_url,
        username=username,
        password=password,
        security_token=security_token,
        domain=domain,
        client_id=client_id,
        client_secret=client_secret,
    )
    desc = sf.describe()
    tables: List[Dict[str, str]] = []
    for obj in desc.get("sobjects", []):
        if queryable_only and not obj.get("queryable", False):
            continue
        name = str(obj.get("name") or "").strip()
        if not name:
            continue
        tables.append({
            "name": name,
            "label": str(obj.get("label") or name),
            "custom": "true" if obj.get("custom") else "false",
        })
    tables.sort(key=lambda t: t["name"].lower())
    return tables


def fetch_salesforce_columns(
    instance_url: str = "",
    username: str = "",
    password: str = "",
    table_name: str = "",
    security_token: str = "",
    domain: str = "login",
    client_id: str = "",
    client_secret: str = "",
) -> List[Dict[str, Any]]:
    """Fetch field metadata for a Salesforce SObject."""
    if not table_name:
        return []
    sf = _create_client(
        instance_url=instance_url,
        username=username,
        password=password,
        security_token=security_token,
        domain=domain,
        client_id=client_id,
        client_secret=client_secret,
    )
    sobject = getattr(sf, table_name)
    desc = sobject.describe()
    columns: List[Dict[str, Any]] = []
    for field in desc.get("fields", []):
        name = str(field.get("name") or "").strip()
        if not name:
            continue
        columns.append({
            "name": name,
            "label": str(field.get("label") or name),
            "type": str(field.get("type") or "string"),
            "length": field.get("length"),
            "nullable": bool(field.get("nillable", True)),
        })
    return columns
