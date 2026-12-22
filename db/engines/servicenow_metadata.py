"""ServiceNow REST API metadata and connection testing using httpx."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any, Dict, List, Tuple
import httpx

logger = logging.getLogger(__name__)

# ServiceNow core platform REST contract paths & dictionary tables
SERVICENOW_TABLE_API_PATH = "/api/now/table"
SERVICENOW_OAUTH_TOKEN_PATH = "/oauth_token.do"
SERVICENOW_CATALOG_TABLE = "sys_db_object"
SERVICENOW_DICTIONARY_TABLE = "sys_dictionary"
SERVICENOW_CONNECTIVITY_PROBES: Tuple[str, ...] = ("sys_db_object", "incident")
_MAX_COLUMN_PAGE_SIZE = 1000
_MAX_COLUMN_PAGES = 5

# Common ServiceNow table inheritance shortcuts (unknown tables resolve dynamically via sys_db_object)
_KNOWN_PARENT_TABLES: Dict[str, str] = {
    "incident": "task",
    "problem": "task",
    "change_request": "task",
    "change_task": "task",
    "incident_task": "task",
    "problem_task": "task",
    "sc_task": "task",
    "sc_req_item": "task",
    "sc_request": "task",
    "asset_task": "task",
    "cmdb_ci_server": "cmdb_ci_computer",
    "cmdb_ci_computer": "cmdb_ci_hardware",
    "cmdb_ci_hardware": "cmdb_ci",
    "cmdb_ci_database": "cmdb_ci",
}


def _normalize_instance_url(url: str) -> str:
    """Normalize a user-entered ServiceNow URL or instance name into a base HTTPS URL."""
    raw = (url or "").strip().rstrip("/")
    if not raw:
        return ""
    if not raw.startswith(("http://", "https://")):
        if "." not in raw:
            raw = f"{raw}.service-now.com"
        raw = f"https://{raw}"
    return raw


# Public alias for normalization
normalize_instance_url = _normalize_instance_url


def build_table_api_url(
    instance_url: str,
    table_name: str = "",
    api_path: str = SERVICENOW_TABLE_API_PATH,
) -> str:
    """Build a Table API URL for a given instance, optional custom gateway prefix, and table."""
    base = _normalize_instance_url(instance_url)
    prefix = "/" + (api_path or SERVICENOW_TABLE_API_PATH).strip("/")
    url = f"{base}{prefix}/"
    if table_name:
        return f"{url}{table_name.lstrip('/')}"
    return url


def _table_query_params(
    limit: int,
    fields: str = "",
    query: str = "",
    offset: int | None = None,
) -> Dict[str, str]:
    """Build standard read-optimized ServiceNow Table API query parameters."""
    params: Dict[str, str] = {
        "sysparm_limit": str(limit),
        "sysparm_exclude_reference_link": "true",
        "sysparm_no_count": "true",
    }
    if fields:
        params["sysparm_fields"] = fields
    if query:
        params["sysparm_query"] = query
    if offset is not None and offset > 0:
        params["sysparm_offset"] = str(offset)
    return params


def _extract_str(val: Any, default: str = "") -> str:
    """Safely extract a string from a ServiceNow JSON scalar or display/value dict."""
    if val is None:
        return default
    if isinstance(val, dict):
        return str(val.get("value") or val.get("display_value") or default)
    return str(val)


def _fetch_oauth_token(
    instance_url: str,
    client_id: str,
    client_secret: str,
    user: str = "",
    password: str = "",
    timeout: float = 15.0,
    verify_ssl: bool = True,
) -> str:
    """Fetch an OAuth 2.0 Bearer access token from ServiceNow."""
    norm_url = _normalize_instance_url(instance_url)
    token_url = f"{norm_url}{SERVICENOW_OAUTH_TOKEN_PATH}"

    if user and password:
        data = {
            "grant_type": "password",
            "client_id": client_id,
            "client_secret": client_secret,
            "username": user,
            "password": password,
        }
    else:
        data = {
            "grant_type": "client_credentials",
            "client_id": client_id,
            "client_secret": client_secret,
        }

    with httpx.Client(verify=verify_ssl, timeout=timeout) as client:
        resp = client.post(token_url, data=data)
        if resp.status_code == 200:
            token = resp.json().get("access_token")
            if token:
                return token
            raise ValueError("No access_token found in ServiceNow OAuth response.")

        err_msg = resp.text
        try:
            err_json = resp.json()
            err_msg = err_json.get("error_description") or err_json.get("error") or err_msg
        except Exception:
            pass
        raise ValueError(f"OAuth authentication failed (HTTP {resp.status_code}): {err_msg}")


def _prepare_client_config(
    conn_data: Dict[str, Any], timeout: float = 15.0
) -> Tuple[Tuple[str, str] | None, Dict[str, str], str, str]:
    """Resolve auth, headers, normalized instance URL, and API path for ServiceNow."""
    instance_url = _normalize_instance_url(conn_data.get("instance_url") or "")
    if not instance_url:
        raise ValueError("ServiceNow instance URL is required.")

    auth_type = (conn_data.get("auth_type") or "basic").lower()
    headers = {"Accept": "application/json"}
    auth = None

    verify_ssl = bool(conn_data.get("verify_ssl", True))
    if "oauth" in auth_type:
        token = _fetch_oauth_token(
            instance_url,
            conn_data.get("client_id") or "",
            conn_data.get("client_secret") or "",
            user=conn_data.get("user") or "",
            password=conn_data.get("password") or "",
            timeout=timeout,
            verify_ssl=verify_ssl,
        )
        headers["Authorization"] = f"Bearer {token}"
    else:
        user = conn_data.get("user") or ""
        password = conn_data.get("password") or ""
        if user or password:
            auth = (user, password)

    api_path = conn_data.get("table_api_path") or SERVICENOW_TABLE_API_PATH
    return auth, headers, instance_url, api_path


def _build_client(conn_data: Dict[str, Any], timeout: float = 15.0) -> Tuple[httpx.Client, str, str]:
    """Create an authenticated httpx.Client plus normalized base URL and Table API prefix."""
    auth, headers, instance_url, api_path = _prepare_client_config(conn_data, timeout=timeout)
    verify_ssl = bool(conn_data.get("verify_ssl", True))
    client = httpx.Client(
        auth=auth,
        headers=headers,
        timeout=timeout,
        verify=verify_ssl,
    )
    return client, instance_url, api_path


def _build_async_client(
    conn_data: Dict[str, Any], timeout: float = 15.0
) -> Tuple[httpx.AsyncClient, str, str]:
    """Create an authenticated httpx.AsyncClient plus normalized base URL and Table API prefix."""
    auth, headers, instance_url, api_path = _prepare_client_config(conn_data, timeout=timeout)
    verify_ssl = bool(conn_data.get("verify_ssl", True))
    client = httpx.AsyncClient(
        auth=auth,
        headers=headers,
        timeout=timeout,
        verify=verify_ssl,
    )
    return client, instance_url, api_path


def _format_servicenow_error_message(base_url: str, status_code: int, response_text: str) -> str:
    """Format a clean, user-friendly error message from ServiceNow HTTP error responses."""
    text_lower = (response_text or "").lower()
    if "snow_adc" in text_lower or status_code in (500, 502, 503, 504):
        if "snow_adc" in text_lower or "internal server error" in text_lower:
            return (
                f"ServiceNow instance {base_url} is currently offline or hibernating "
                f"(HTTP {status_code} from snow_adc). If this is a Personal Developer Instance, "
                "please log in to developer.servicenow.com and wake up your instance."
            )
        return (
            f"ServiceNow instance {base_url} is temporarily unavailable (HTTP {status_code}). "
            "The instance may be restarting or undergoing maintenance."
        )
    if status_code == 401:
        return f"Authentication failed (HTTP 401): Invalid ServiceNow credentials for {base_url}."
    if status_code == 403:
        return f"Access forbidden (HTTP 403): User does not have permission to access ServiceNow tables on {base_url}."

    try:
        data = json.loads(response_text)
        if isinstance(data, dict):
            err = data.get("error")
            if isinstance(err, dict) and err.get("message"):
                detail = err.get("detail") or ""
                msg = err["message"]
                return f"ServiceNow error (HTTP {status_code}): {msg}" + (f" - {detail}" if detail else "")
            elif isinstance(data.get("message"), str):
                return f"ServiceNow error (HTTP {status_code}): {data['message']}"
    except Exception:
        pass

    clean_text = re.sub(r"<[^>]+>", " ", response_text).strip()
    clean_text = " ".join(clean_text.split())[:150]
    return f"ServiceNow returned HTTP {status_code}: {clean_text or 'Unknown server error'}"


def test_servicenow_connection(conn_data: Dict[str, Any]) -> Tuple[bool, str]:
    """Validate ServiceNow credentials and connectivity via standard probe tables."""
    try:
        client, instance_url, api_path = _build_client(conn_data, timeout=10.0)
        with client:
            last_resp = None
            for probe_table in SERVICENOW_CONNECTIVITY_PROBES:
                url = build_table_api_url(instance_url, probe_table, api_path=api_path)
                params = _table_query_params(limit=1, fields="name" if probe_table == SERVICENOW_CATALOG_TABLE else "")
                resp = client.get(url, params=params)
                last_resp = resp
                if resp.status_code == 200:
                    return True, "Connected successfully to ServiceNow!"
                if resp.status_code == 401:
                    break
                if resp.status_code != 403:
                    break

            if last_resp is not None and last_resp.status_code in (401, 403):
                auth_type = (conn_data.get("auth_type") or "basic").lower()
                cred_type = "OAuth credentials" if "oauth" in auth_type else "username or password"
                return False, f"Authentication failed ({last_resp.status_code}): Invalid {cred_type}."
            if last_resp is not None:
                return False, _format_servicenow_error_message(instance_url, last_resp.status_code, last_resp.text)
            return False, "ServiceNow connection test received no response."
    except httpx.TimeoutException:
        return False, "Connection timed out: ServiceNow instance did not respond in time (it may be waking up or unreachable)."
    except httpx.ConnectError:
        return False, "Cannot reach ServiceNow instance. Please verify the Instance URL and your network/VPN connection."
    except Exception as exc:
        return False, f"Connection error: {exc}"


def _get_table_hierarchy(table_name: str) -> List[str]:
    """Return the inheritance hierarchy for a table (e.g. ['incident', 'task'])."""
    chain = [table_name]
    current = table_name.lower()
    while current in _KNOWN_PARENT_TABLES:
        parent = _KNOWN_PARENT_TABLES[current]
        if parent not in chain:
            chain.append(parent)
        current = parent
    return chain


def fetch_servicenow_tables(conn_data: Dict[str, Any], limit: int = 5000) -> List[Tuple[str, str]]:
    """Retrieve available table names and labels from ServiceNow sys_db_object."""
    try:
        client, base_url, api_path = _build_client(conn_data, timeout=12.0)
    except Exception as exc:
        raise ConnectionError(f"Cannot initialize ServiceNow client: {exc}") from exc

    table_map: Dict[str, str] = {}
    try:
        with client:
            url = build_table_api_url(base_url, SERVICENOW_CATALOG_TABLE, api_path=api_path)
            params = _table_query_params(
                limit=limit,
                fields="name,label",
                query="nameISNOTEMPTY^ORDERBYname",
            )
            resp = client.get(url, params=params)
            if resp.status_code != 200 and resp.status_code != 401:
                import time
                time.sleep(1.0)
                try:
                    resp = client.get(url, params=params)
                except Exception:
                    pass

            if resp.status_code == 200:
                def _collect_tables(items: List[Dict[str, Any]]) -> None:
                    for item in items:
                        name = _extract_str(item.get("name")).strip()
                        label = _extract_str(item.get("label"), default=name).strip()
                        if name:
                            table_map[name] = label

                first_batch = resp.json().get("result", [])
                _collect_tables(first_batch)

                # Paginate if the first page hit a large/capped size (ServiceNow instances often have 6k-15k tables)
                if len(first_batch) >= 1000:
                    offset = len(first_batch)
                    for _ in range(4):
                        page_params = _table_query_params(
                            limit=limit,
                            fields="name,label",
                            query="nameISNOTEMPTY^ORDERBYname",
                            offset=offset,
                        )
                        page_resp = client.get(url, params=page_params)
                        if page_resp.status_code != 200:
                            break
                        batch = page_resp.json().get("result", [])
                        if not batch:
                            break
                        _collect_tables(batch)
                        offset += len(batch)
                        if len(batch) < len(first_batch):
                            break

                    # Explicitly fetch custom u_ / x_ tables (they sort last alphabetically and can be cut off)
                    custom_params = _table_query_params(
                        limit=limit,
                        fields="name,label",
                        query="nameSTARTSWITHu_^ORnameSTARTSWITHx_^ORDERBYname",
                    )
                    custom_resp = client.get(url, params=custom_params)
                    if custom_resp.status_code == 200:
                        _collect_tables(custom_resp.json().get("result", []))

                if not table_map:
                    raise ConnectionError(
                        f"No tables returned from ServiceNow sys_db_object on {base_url}. "
                        "Verify that your account has read access to sys_db_object."
                    )
            else:
                raise ConnectionError(
                    _format_servicenow_error_message(base_url, resp.status_code, resp.text)
                )
    except ConnectionError:
        raise
    except Exception as exc:
        raise ConnectionError(
            f"Cannot connect to ServiceNow instance ({base_url}): {exc}. "
            "Ensure the instance is online and reachable."
        ) from exc

    return sorted(table_map.items(), key=lambda x: x[0].lower())


def _resolve_dynamic_hierarchy(
    client: httpx.Client,
    base_url: str,
    table_name: str,
    api_path: str = SERVICENOW_TABLE_API_PATH,
) -> List[str]:
    """Walk ServiceNow sys_db_object.super_class chain for tables not in _KNOWN_PARENT_TABLES."""
    chain = _get_table_hierarchy(table_name)
    if len(chain) > 1:
        return chain
    base_tables = {"task", "cmdb_ci", "sys_user", "sys_user_group", SERVICENOW_DICTIONARY_TABLE, SERVICENOW_CATALOG_TABLE}
    current = table_name.lower()
    if current in base_tables:
        return chain

    url = build_table_api_url(base_url, SERVICENOW_CATALOG_TABLE, api_path=api_path)
    for _ in range(5):
        try:
            resp = client.get(
                url,
                params=_table_query_params(limit=1, fields="super_class.name", query=f"name={current}"),
            )
            if resp.status_code != 200:
                break
            rows = resp.json().get("result", [])
            parent = _extract_str(rows[0].get("super_class.name")).strip().lower() if rows else ""
            if not parent or parent in chain:
                break
            chain.extend(p for p in _get_table_hierarchy(parent) if p not in chain)
            current = chain[-1]
        except Exception:
            break
    return chain


async def _resolve_dynamic_hierarchy_async(
    client: httpx.AsyncClient,
    base_url: str,
    table_name: str,
    api_path: str = SERVICENOW_TABLE_API_PATH,
) -> List[str]:
    """Walk ServiceNow sys_db_object.super_class chain asynchronously."""
    chain = _get_table_hierarchy(table_name)
    if len(chain) > 1:
        return chain
    base_tables = {"task", "cmdb_ci", "sys_user", "sys_user_group", SERVICENOW_DICTIONARY_TABLE, SERVICENOW_CATALOG_TABLE}
    current = table_name.lower()
    if current in base_tables:
        return chain

    url = build_table_api_url(base_url, SERVICENOW_CATALOG_TABLE, api_path=api_path)
    for _ in range(5):
        try:
            resp = await client.get(
                url,
                params=_table_query_params(limit=1, fields="super_class.name", query=f"name={current}"),
            )
            if resp.status_code != 200:
                break
            rows = resp.json().get("result", [])
            parent = _extract_str(rows[0].get("super_class.name")).strip().lower() if rows else ""
            if not parent or parent in chain:
                break
            chain.extend(p for p in _get_table_hierarchy(parent) if p not in chain)
            current = chain[-1]
        except Exception:
            break
    return chain


def _append_column_batch(
    batch: List[Dict[str, Any]],
    columns: List[Dict[str, Any]],
    seen_columns: set[str],
) -> None:
    for row in batch:
        col_name = _extract_str(row.get("element")).strip()
        if col_name and col_name not in seen_columns:
            seen_columns.add(col_name)
            columns.append({
                "name": col_name,
                "label": _extract_str(row.get("column_label"), default=col_name).strip(),
                "type": _extract_str(row.get("internal_type"), default="").upper().strip(),
                "reference": _extract_str(row.get("reference")).strip(),
                "pk": col_name == "sys_id",
            })


async def fetch_servicenow_columns_async(
    conn_data: Dict[str, Any], table_name: str
) -> List[Dict[str, Any]]:
    """Fetch column metadata concurrently across dictionary pages using httpx.AsyncClient."""
    columns: List[Dict[str, Any]] = []
    seen_columns: set[str] = set()

    client, base_url, api_path = _build_async_client(conn_data, timeout=20.0)
    async with client:
        chain = await _resolve_dynamic_hierarchy_async(client, base_url, table_name, api_path=api_path)
        chain_query = f"nameIN{','.join(chain)}^elementISNOTEMPTY"
        url = build_table_api_url(base_url, SERVICENOW_DICTIONARY_TABLE, api_path=api_path)

        async def _get_page(page_idx: int) -> List[Dict[str, Any]]:
            params = _table_query_params(
                limit=_MAX_COLUMN_PAGE_SIZE,
                fields="name,element,column_label,internal_type,reference",
                query=chain_query,
                offset=page_idx * _MAX_COLUMN_PAGE_SIZE,
            )
            resp = await client.get(url, params=params)
            if resp.status_code != 200:
                clean_msg = _format_servicenow_error_message(base_url, resp.status_code, resp.text)
                logger.warning("ServiceNow column dictionary for %s: %s", table_name, clean_msg)
                return []
            return resp.json().get("result", [])

        first_batch = await _get_page(0)
        _append_column_batch(first_batch, columns, seen_columns)

        if len(first_batch) >= _MAX_COLUMN_PAGE_SIZE and _MAX_COLUMN_PAGES > 1:
            remaining_batches = await asyncio.gather(
                *(_get_page(page_idx) for page_idx in range(1, _MAX_COLUMN_PAGES))
            )
            for batch in remaining_batches:
                _append_column_batch(batch, columns, seen_columns)

    return columns


def fetch_servicenow_columns(conn_data: Dict[str, Any], table_name: str) -> List[Dict[str, Any]]:
    """Fetch column metadata from sys_dictionary for a table and its inheritance chain."""
    columns: List[Dict[str, Any]] = []
    seen_columns: set[str] = set()

    try:
        client, base_url, api_path = _build_client(conn_data, timeout=20.0)
        with client:
            chain = _resolve_dynamic_hierarchy(client, base_url, table_name, api_path=api_path)
            chain_query = f"nameIN{','.join(chain)}^elementISNOTEMPTY"
            url = build_table_api_url(base_url, SERVICENOW_DICTIONARY_TABLE, api_path=api_path)

            for page_idx in range(_MAX_COLUMN_PAGES):
                offset = page_idx * _MAX_COLUMN_PAGE_SIZE
                params = _table_query_params(
                    limit=_MAX_COLUMN_PAGE_SIZE,
                    fields="name,element,column_label,internal_type,reference",
                    query=chain_query,
                    offset=offset,
                )
                resp = client.get(url, params=params)
                if resp.status_code != 200:
                    clean_msg = _format_servicenow_error_message(base_url, resp.status_code, resp.text)
                    logger.warning("ServiceNow column dictionary for %s: %s", table_name, clean_msg)
                    break

                batch = resp.json().get("result", [])
                _append_column_batch(batch, columns, seen_columns)

                if len(batch) < _MAX_COLUMN_PAGE_SIZE:
                    break
    except Exception as exc:
        logger.warning("Could not fetch columns from %s for %s: %s", SERVICENOW_DICTIONARY_TABLE, table_name, exc)

    return columns
