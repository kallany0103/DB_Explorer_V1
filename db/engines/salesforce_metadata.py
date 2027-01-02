"""Salesforce REST/Bulk API metadata and connection testing using simple-salesforce."""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Tuple

logger = logging.getLogger(__name__)


def extract_salesforce_params(data: Dict[str, Any]) -> Dict[str, str]:
    """Extract normalized Salesforce connection kwargs from a connection or UDP source dict."""
    merged: Dict[str, Any] = {}
    for key in ("options", "options_json", "config_json", "additional_params"):
        raw = data.get(key)
        if isinstance(raw, str) and raw.strip():
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    merged.update(parsed)
            except Exception:
                pass
        elif isinstance(raw, dict):
            merged.update(raw)
    merged.update({k: v for k, v in data.items() if v is not None and v != ""})
    return {
        "instance_url": str(merged.get("instance_url") or merged.get("host") or ""),
        "username": str(merged.get("username") or merged.get("user") or ""),
        "password": str(merged.get("password") or ""),
        "security_token": str(merged.get("security_token") or ""),
        "domain": str(merged.get("domain") or "login"),
        "client_id": str(merged.get("client_id") or ""),
        "client_secret": str(merged.get("client_secret") or ""),
    }


def _normalize_host(instance_url: str, domain: str = "login") -> str:
    """Extract a clean Salesforce My Domain host from a full URL or domain string."""
    raw = (instance_url or "").strip()
    if raw:
        raw = raw.replace("https://", "").replace("http://", "").split("/")[0].strip()
        if raw.endswith(".lightning.force.com"):
            raw = raw[: -len(".lightning.force.com")] + ".my.salesforce.com"
        return raw
    resolved_domain = (domain or "login").strip() or "login"
    return f"{resolved_domain}.salesforce.com"


def _normalize_domain(instance_url: str, domain: str = "login") -> str:
    """Resolve Salesforce domain from an instance URL or domain string."""
    raw = _normalize_host(instance_url, domain)
    if raw.endswith(".my.salesforce.com") or raw.endswith(".salesforce.com"):
        return raw.split(".salesforce.com")[0]
    return raw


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
    if client_id and client_secret and not (username and password):
        host = _normalize_host(instance_url, domain)
        token_url = f"https://{host}/services/oauth2/token"
        payload = urllib.parse.urlencode({
            "grant_type": "client_credentials",
            "client_id": client_id.strip(),
            "client_secret": client_secret.strip(),
        }).encode()
        req = urllib.request.Request(
            token_url,
            data=payload,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                res_data = json.loads(resp.read().decode())
        except urllib.error.HTTPError as http_err:
            detail = ""
            try:
                err_body = http_err.read().decode("utf-8", errors="replace")
                parsed_err = json.loads(err_body)
                err_code = parsed_err.get("error") or ""
                err_desc = parsed_err.get("error_description") or ""
                detail = f"{err_code}: {err_desc}".strip(": ")
            except Exception:
                pass
            if detail:
                raise ValueError(f"Salesforce OAuth failed ({http_err.code}): {detail}") from http_err
            raise ValueError(f"Salesforce OAuth failed ({http_err.code}): {http_err.reason}") from http_err
        access_token = res_data.get("access_token")
        inst_url = res_data.get("instance_url", host).replace("https://", "").replace("http://", "").split("/")[0]
        if not access_token:
            raise ValueError("OAuth client_credentials did not return an access_token.")
        return Salesforce(instance=inst_url, session_id=access_token)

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
