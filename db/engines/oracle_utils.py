"""Oracle database connection utilities for DSN building, parsing, and TNS discovery."""

from __future__ import annotations

import array
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor, TimeoutError as FuturesTimeoutError
import ctypes
import ctypes.wintypes
from dataclasses import dataclass, field
import json
import logging
import os
import re
import struct
import string
import sys
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)



DEFAULT_ORACLE_PORT: int = 1521

_SKIP_DIR_NAMES: set[str] = {
    "windows", "$recycle.bin", "system volume information", "node_modules",
    ".git", ".gemini", ".vscode", "winsxs", "microsoft", "recovery", "msocache"
}
_ORACLE_DIR_KEYWORDS: tuple[str, ...] = (
    "oracle", "instant", "client", "db", "tool", "app", "software", "programs"
)

_oracle_thick_mode_attempted = False
_active_oracle_client_dir: str | None = None
_last_thick_mode_error: str | None = None


def get_last_thick_mode_error() -> str | None:
    """Return the last error message recorded during init_oracle_thick_mode, if any."""
    return _last_thick_mode_error


def get_oci_dll_version(dir_path: Path | str) -> str | None:
    """Read the exact file version from oci.dll in the given directory.

    Returns a dotted version string like ``'19.32.0.0'`` on Windows,
    or ``None`` if the DLL is absent or the version cannot be read.
    """
    if sys.platform != "win32":
        return None
    p = Path(dir_path)
    oci = p / "oci.dll"
    if not oci.is_file():
        return None
    try:
        path_str = str(oci)
        size = ctypes.windll.version.GetFileVersionInfoSizeW(path_str, None)
        if not size:
            return None
        buf = ctypes.create_string_buffer(size)
        if not ctypes.windll.version.GetFileVersionInfoW(path_str, None, size, buf):
            return None
        u_len = ctypes.c_uint()
        lp_data = ctypes.c_void_p()
        if not ctypes.windll.version.VerQueryValueW(
            buf, r"\\", ctypes.byref(lp_data), ctypes.byref(u_len)
        ):
            return None
        raw = ctypes.string_at(lp_data, u_len.value)
        ms, ls = struct.unpack("<II", raw[8:16])
        ver_str = f"{ms >> 16}.{ms & 0xFFFF}.{ls >> 16}.{ls & 0xFFFF}"
        return None if ver_str == "0.0.0.0" else ver_str
    except Exception:
        return None


def get_pe_architecture(file_path: Path | str) -> str | None:
    """Return '64-bit' or '32-bit' for a Windows PE binary (DLL/EXE), or None if unreadable."""
    try:
        with open(file_path, "rb") as f:
            if f.read(2) != b"MZ":
                return None
            f.seek(0x3C)
            pe_offset_bytes = f.read(4)
            if len(pe_offset_bytes) < 4:
                return None
            pe_offset = struct.unpack("<I", pe_offset_bytes)[0]
            f.seek(pe_offset)
            if f.read(4) != b"PE\x00\x00":
                return None
            machine_bytes = f.read(2)
            if len(machine_bytes) < 2:
                return None
            machine = struct.unpack("<H", machine_bytes)[0]
            if machine in (0x8664, 0xAA64):  # AMD64 or ARM64
                return "64-bit"
            if machine == 0x14C:  # i386
                return "32-bit"
    except Exception:
        return None
    return None


def get_client_sqlnet_path(client_dir: Path | str) -> Path:
    """Return the expected ``sqlnet.ora`` path for the given Oracle Client directory.

    The canonical location is ``<client_dir>/network/admin/sqlnet.ora``.
    """
    return Path(client_dir) / "network" / "admin" / "sqlnet.ora"


def detect_oracle_client_version(dir_path: Path | str) -> str:
    """Infer the Oracle client version from files in the directory."""
    p = Path(dir_path)
    if not p.is_dir():
        return "Unknown"

    try:
        files = {f.name.lower() for f in p.iterdir() if f.is_file()}
    except Exception:
        return "Unknown"

    if any("23" in f for f in files if f.startswith("orasql") or f.startswith("orannz")):
        return "23ai"
    if any("21" in f for f in files if f.startswith("orasql") or f.startswith("orannz")):
        return "21c"
    if any("19" in f for f in files if f.startswith("orasql") or f.startswith("orannz")):
        return "19c"
    if any("18" in f for f in files if f.startswith("orasql") or f.startswith("orannz")):
        return "18c"
    if any("12" in f for f in files if f.startswith("orasql") or f.startswith("orannz")):
        return "12c"
    if any("11" in f for f in files if f.startswith("orasql") or f.startswith("orannz")):
        return "11.2"
    if any("10" in f for f in files if f.startswith("orasql") or f.startswith("orannz")):
        return "10g"

    return "Custom"


def is_valid_oracle_client_dir(dir_path: Path | str) -> tuple[bool, list[str]]:
    """Verify that all required Oracle Instant Client or local Oracle client files exist in the directory.

    Returns (is_valid, missing_files_list).
    """
    p = Path(dir_path)
    if not p.is_dir():
        return False, ["Directory does not exist"]

    # If user selected an ORACLE_HOME root, resolve to its bin/ subfolder where oci.dll lives
    if (p / "bin" / "oci.dll").is_file() and not (p / "oci.dll").is_file():
        p = p / "bin"

    try:
        files = {f.name.lower() for f in p.iterdir() if f.is_file()}
    except Exception as e:
        return False, [f"Cannot read directory: {e}"]

    missing: list[str] = []
    if sys.platform == "win32":
        if "oci.dll" not in files:
            missing.append("oci.dll (Oracle Call Interface)")
        else:
            dll_arch = get_pe_architecture(p / "oci.dll")
            app_arch = "64-bit" if sys.maxsize > 2**32 else "32-bit"
            if dll_arch and dll_arch != app_arch:
                missing.append(
                    f"oci.dll is {dll_arch} (Universal SQL Client requires {app_arch})"
                )
        # Supports Oracle Instant Client (oraociei/oraociicus) and Full DB/Client (orasql/oraclient/oracommon)
        has_engine = any(
            f.startswith("oraociei")
            or f.startswith("oraociicus")
            or f.startswith("orasql")
            or f.startswith("oraclient")
            or f.startswith("oracommon")
            for f in files
        )
        if not has_engine:
            missing.append("oraociei*.dll / oraociicus*.dll / oraclient*.dll (OCI Client Engine)")
        # Supports Instant Client (orannzsbb*.dll) and Full Client/Home (orannz*.dll)
        has_security = any(f.startswith("orannz") for f in files)
        if not has_security:
            missing.append("orannz*.dll (Network Security Library)")
    else:
        has_oci = any(f.startswith("libclntsh") for f in files)
        if not has_oci:
            missing.append("libclntsh (Client Library)")
        has_engine = any(
            f.startswith("libociei")
            or f.startswith("libociicus")
            or f.startswith("libsql")
            or f.startswith("libclntshcore")
            for f in files
        )
        if not has_engine:
            missing.append("libociei / libociicus / libclntshcore (Client Engine)")
        has_nnz = any(f.startswith("libnnz") for f in files)
        if not has_nnz:
            missing.append("libnnz (Security Library)")

    return len(missing) == 0, missing


def normalize_client_path(path: str | Path | None) -> str:
    """Normalize an Oracle client directory path to a canonical, resolved string."""
    if not path:
        return ""
    try:
        p = Path(path).resolve()
        if (p / "bin" / "oci.dll").is_file() and not (p / "oci.dll").is_file():
            p = p / "bin"
        return os.path.normpath(str(p))
    except Exception:
        return os.path.normpath(str(path))


def _find_env_candidates() -> list[Path]:
    """Find candidate directories specified in environment variables."""
    candidates: list[Path] = []
    for env_var in ("ORACLE_CLIENT_LIB_DIR", "ORACLE_HOME", "TNS_ADMIN"):
        val = os.environ.get(env_var)
        if val and Path(val).is_dir():
            p = Path(val)
            candidates.append(p)
            if (p / "bin").is_dir():
                candidates.append(p / "bin")
    return candidates


def _find_path_candidates() -> list[Path]:
    """Find candidate directories on the system PATH."""
    candidates: list[Path] = []
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        entry_s = entry.strip().strip('"')
        if entry_s:
            p = Path(entry_s)
            if p.is_dir() and any(k in entry_s.lower() for k in ("oracle", "instant", "client")):
                candidates.append(p)
    return candidates


def _find_user_dir_candidates() -> list[Path]:
    """Find candidate directories in standard user profile folders."""
    candidates: list[Path] = []
    try:
        user_home = Path.home()
        if not user_home.is_dir():
            return candidates
        for sub_name in ("Downloads", "Documents", "Desktop", "tools", "oracle", "app"):
            user_sub = user_home / sub_name
            if not user_sub.is_dir():
                continue
            candidates.append(user_sub)
            try:
                for child in user_sub.iterdir():
                    if child.is_dir():
                        candidates.append(child)
                        if any(k in child.name.lower() for k in _ORACLE_DIR_KEYWORDS):
                            candidates.extend(_scan_dir_tree(child, max_depth=2))
            except Exception:
                pass
    except Exception:
        pass
    return candidates


def _scan_dir_tree(root: Path, max_depth: int = 2) -> list[Path]:
    """Recursively search for Oracle client candidate directories up to max_depth."""
    candidates: list[Path] = [root]
    queue: list[tuple[Path, int]] = [(root, 0)]

    while queue:
        current, depth = queue.pop(0)
        try:
            for child in current.iterdir():
                if not child.is_dir():
                    continue
                name_lower = child.name.lower()
                if name_lower in _SKIP_DIR_NAMES or name_lower.startswith("$"):
                    continue
                if any(k in name_lower for k in ("oracle", "instant", "client")):
                    candidates.append(child)
                if depth < max_depth and any(k in name_lower for k in _ORACLE_DIR_KEYWORDS):
                    queue.append((child, depth + 1))
        except Exception:
            continue

    return candidates


def _find_drive_candidates() -> list[Path]:
    """Scan root directories of available drives for Oracle client candidates."""
    if sys.platform == "win32":
        drives = [f"{d}:\\" for d in string.ascii_uppercase if os.path.exists(f"{d}:\\")]
    else:
        drives = ["/opt", "/usr/lib", "/usr/local/lib"]

    candidates: list[Path] = []
    for drive_str in drives:
        try:
            drive_path = Path(drive_str)
            for item in drive_path.iterdir():
                if not item.is_dir():
                    continue
                name_lower = item.name.lower()
                if name_lower in _SKIP_DIR_NAMES or name_lower.startswith("$"):
                    continue
                if any(k in name_lower for k in _ORACLE_DIR_KEYWORDS):
                    candidates.append(item)
                    candidates.extend(_scan_dir_tree(item, max_depth=2))
        except Exception:
            continue
    return candidates


def get_registered_oracle_homes() -> list[dict[str, Any]]:
    """Read Oracle Homes registered in the Windows Registry by OUI (Oracle Universal Installer).

    OUI writes each installed Oracle Home under:
        HKLM\\SOFTWARE\\ORACLE\\KEY_<HomeName>   (64-bit clients)
        HKLM\\SOFTWARE\\Wow6432Node\\ORACLE\\KEY_<HomeName>  (32-bit clients)

    Returns a list of dicts with keys: path, home_name, label.
    Returns an empty list on non-Windows platforms or if the registry is unreadable.
    """
    if sys.platform != "win32":
        return []

    import winreg

    HIVE_PATHS: tuple[tuple[int, str], ...] = (
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\ORACLE"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Wow6432Node\ORACLE"),
    )
    homes: list[dict[str, Any]] = []
    seen_paths: set[str] = set()

    for hive, base_path in HIVE_PATHS:
        try:
            with winreg.OpenKey(hive, base_path) as base_key:
                idx = 0
                while True:
                    try:
                        subkey_name = winreg.EnumKey(base_key, idx)
                        idx += 1
                    except OSError:
                        break
                    if not subkey_name.upper().startswith("KEY_"):
                        continue
                    try:
                        with winreg.OpenKey(base_key, subkey_name) as sk:
                            try:
                                oracle_home, _ = winreg.QueryValueEx(sk, "ORACLE_HOME")
                            except OSError:
                                continue
                            try:
                                home_name, _ = winreg.QueryValueEx(sk, "HOME_NAME")
                            except OSError:
                                # Fall back to the key suffix when HOME_NAME is absent
                                home_name = subkey_name[4:]  # strip "KEY_" prefix
                    except OSError:
                        continue

                    resolved = normalize_client_path(oracle_home)
                    if not resolved:
                        continue
                    norm_key = os.path.normcase(resolved)
                    if norm_key in seen_paths:
                        continue
                    seen_paths.add(norm_key)

                    homes.append({
                        "path": resolved,
                        "home_name": str(home_name),
                        "label": str(home_name),
                    })
        except OSError:
            continue

    return homes


def scan_oracle_client_dirs() -> list[dict[str, Any]]:
    """Scan the system for installed Oracle Client and Instant Client directories.

    Strategy:
    - OUI-registered homes (read from Windows Registry) are labelled with their
      HOME_NAME, matching TOAD's naming convention (e.g. ``OraClient19_home1``).
    - Instant Client directories found only via filesystem scan are labelled
      ``Instant Client - <version>``.

    Returns a list of dicts with client metadata (path, version, label, supports_10g).
    """
    # Build a registry home lookup keyed by normalised path
    registry_homes: dict[str, str] = {
        os.path.normcase(h["path"]): h["home_name"]
        for h in get_registered_oracle_homes()
    }

    candidates = (
        _find_env_candidates()
        + _find_path_candidates()
        + _find_user_dir_candidates()
        + _find_drive_candidates()
    )
    # Seed candidates with every registered home path so OUI homes are never missed
    for reg_path in registry_homes:
        candidates.append(Path(reg_path))

    seen: set[str] = set()
    results: list[dict[str, Any]] = []

    for cand in candidates:
        try:
            resolved = normalize_client_path(cand)
        except Exception:
            continue
        if not resolved:
            continue
        norm_key = os.path.normcase(resolved)
        if norm_key in seen:
            continue
        seen.add(norm_key)

        is_valid, _ = is_valid_oracle_client_dir(cand)
        if not is_valid:
            continue

        ver = detect_oracle_client_version(cand)
        dll_ver = get_oci_dll_version(cand)
        display_ver = dll_ver if dll_ver else ver

        arch_suffix = " (64-bit)" if sys.maxsize > 2**32 else " (32-bit)"
        home_name = registry_homes.get(norm_key)
        if home_name:
            # OUI-registered home: use HOME_NAME as label (TOAD convention)
            label = f"{home_name}{arch_suffix}"
        else:
            cand_path = Path(cand)
            cand_files = {f.name.lower() for f in cand_path.iterdir() if f.is_file()} if cand_path.is_dir() else set()
            is_instant = any(f.startswith("oraociei") or f.startswith("oraociicus") for f in cand_files)
            prefix = "Instant Client" if is_instant else "Oracle Client"
            label = f"{prefix} - {display_ver}{arch_suffix}"

        results.append({
            "path": resolved,
            "version": ver,
            "dll_version": dll_ver or "",
            "label": label,
            "supports_10g": ver in ("11.2", "10g"),
        })

    results.sort(key=lambda r: (r["version"] == "Unknown", r["path"]))
    return results


def find_oracle_client_dir(custom_dir: str | None = None) -> str | None:
    """Locate an installed Oracle Instant Client directory."""
    if custom_dir and Path(custom_dir).is_dir():
        is_valid, _ = is_valid_oracle_client_dir(custom_dir)
        if is_valid:
            return str(Path(custom_dir).resolve())

    env_client = os.environ.get("ORACLE_CLIENT_LIB_DIR")
    if env_client and Path(env_client).is_dir():
        is_valid, _ = is_valid_oracle_client_dir(env_client)
        if is_valid:
            return str(Path(env_client).resolve())

    oracle_home = os.environ.get("ORACLE_HOME")
    if oracle_home and Path(oracle_home).is_dir():
        bin_dir = Path(oracle_home) / "bin"
        if bin_dir.is_dir() and (bin_dir / "oci.dll").is_file():
            return str(bin_dir)
        if (Path(oracle_home) / "oci.dll").is_file():
            return str(Path(oracle_home).resolve())

    scanned = scan_oracle_client_dirs()
    if scanned:
        return scanned[0]["path"]

    return None


def init_oracle_thick_mode(lib_dir: str | None = None) -> bool:
    """Attempt to initialize Oracle thick mode using bundled, custom, or system client.

    Returns True if Thick mode is active, False otherwise.
    """
    import oracledb as _oracledb  # noqa: PLC0415  lazy — must not move to top-level

    global _oracle_thick_mode_attempted, _active_oracle_client_dir, _last_thick_mode_error
    if not _oracledb.is_thin_mode():
        return True

    target_dir = find_oracle_client_dir(lib_dir)
    try:
        if target_dir:
            _oracledb.init_oracle_client(lib_dir=target_dir)
            _active_oracle_client_dir = target_dir
        else:
            _oracledb.init_oracle_client()
            _active_oracle_client_dir = "system"
        _oracle_thick_mode_attempted = True
        _last_thick_mode_error = None
        return True
    except Exception as exc:
        _oracle_thick_mode_attempted = True
        _last_thick_mode_error = str(exc)
        logger.warning(f"Failed to initialize Oracle thick mode with client dir '{target_dir}': {exc}")
        return False


def diagnose_oracle_error(error: str | Exception) -> str:
    """Analyze an Oracle connection error and return actionable diagnostic advice."""
    msg = str(error)
    diagnostics: list[str] = []

    if "DPY-3010" in msg:
        diagnostics.append(
            "DPY-3010: python-oracledb Thin mode does not support connecting to Oracle Database 11.2 or older. "
            "To connect to Oracle 11g, Thick mode must be enabled with Oracle Instant Client 19c or 11.2."
        )
    elif "DPY-3015" in msg:
        diagnostics.append(
            "DPY-3015: The database uses a legacy 10G password verifier which is not supported in Thin mode. "
            "Thick mode with Oracle Instant Client is required, or update the database user password verifier."
        )

    if "ORA-03134" in msg:
        diagnostics.append(
            "ORA-03134: Connections to this server version are no longer supported by Oracle 19c Client. "
            "You are trying to connect to Oracle 10g or older. Oracle 19c client only supports 11.2.0.4 and newer. "
            "To connect to Oracle 10g/9i, configure Oracle Instant Client 11.2."
        )

    if "ORA-28040" in msg:
        diagnostics.append(
            "ORA-28040: No matching authentication protocol. "
            "The database server rejects the client authentication version. Add "
            "'SQLNET.ALLOWED_LOGON_VERSION_CLIENT=8' or '11' in sqlnet.ora on the server/client."
        )

    if "DPI-1072" in msg or "DPI-1047" in msg:
        if "not the correct architecture" in msg:
            diagnostics.append(
                "The Oracle Client in the selected directory is 32-bit and cannot be loaded by this 64-bit application.\n\n"
                "• Uncheck 'Connect using Oracle Client' — a local client is not required for most connections.\n"
                "• Or configure a 64-bit Oracle Client (e.g. 64-bit Oracle Instant Client)."
            )
        else:
            diagnostics.append(
                "The Oracle Client library could not be loaded.\n\n"
                "• Uncheck 'Connect using Oracle Client' — a local client is not required for most connections.\n"
                "• If a client is required: ensure the Microsoft Visual C++ 2015–2022 Redistributable is installed and the selected directory contains 64-bit Oracle libraries."
            )

    if "ORA-12514" in msg:
        diagnostics.append(
            "ORA-12514: TNS listener does not know of the requested SERVICE_NAME. "
            "If this is an older Oracle version (such as 10g, 11g XE), try switching Database Type to 'SID'. "
            "For local instances, run 'lsnrctl status' to verify registered service names."
        )

    if "ORA-12505" in msg:
        diagnostics.append(
            "ORA-12505: TNS listener does not know of the requested SID. "
            "If this is a pluggable database (12c+), try switching Database Type to 'Service Name'."
        )

    if "ORA-01017" in msg:
        diagnostics.append(
            "ORA-01017: Invalid username or password, or user is not authorized to log on. "
            "Note for local Oracle XE/FREE (18c+): User schemas exist inside the Pluggable Database "
            "(e.g. 'XEPDB1' or 'FREEPDB1'), not the root container ('XE' or 'FREE')."
        )

    if "DPY-2019" in msg:
        diagnostics.append(
            "DPY-2019: python-oracledb Thick mode cannot be enabled because a Thin mode connection has already been created in this application session. "
            "Please restart the application to use Thick mode."
        )

    return "\n\n".join(diagnostics)


def find_default_tns_admin_dir() -> str | None:
    """Locate the default directory containing tnsnames.ora, if one exists."""
    # 1. Environment variable TNS_ADMIN
    tns_admin_env = os.environ.get("TNS_ADMIN")
    if tns_admin_env and Path(tns_admin_env).is_dir():
        return tns_admin_env

    # 2. Environment variable ORACLE_HOME/network/admin
    oracle_home = os.environ.get("ORACLE_HOME")
    if oracle_home:
        candidate = Path(oracle_home) / "network" / "admin"
        if candidate.is_dir():
            return str(candidate)

    # 3. Bundled instant client network/admin
    client_dir = find_oracle_client_dir()
    if client_dir:
        admin_candidate = Path(client_dir) / "network" / "admin"
        if admin_candidate.is_dir():
            return str(admin_candidate)
        if (Path(client_dir) / "tnsnames.ora").is_file():
            return str(client_dir)

    # 4. Well-known "Oracle Client for Microsoft Tools" location (Power BI / Excel driver).
    #    This client does not expose oci.dll so it is never found by find_oracle_client_dir(),
    #    but its network/admin folder is a valid TNS admin directory.
    _MS_TOOLS_CLIENT_ROOTS: tuple[str, ...] = (
        r"C:\Program Files\Oracle Client for Microsoft Tools",
        r"C:\Program Files (x86)\Oracle Client for Microsoft Tools",
    )
    for ms_root in _MS_TOOLS_CLIENT_ROOTS:
        ms_admin = Path(ms_root) / "network" / "admin"
        if ms_admin.is_dir():
            return str(ms_admin)
        if (Path(ms_root) / "tnsnames.ora").is_file():
            return ms_root

    return None


def get_tns_names(admin_dir: str | None = None) -> list[str]:
    """Parse alias names from tnsnames.ora in the specified or default admin directory."""
    target_dir = admin_dir or find_default_tns_admin_dir()
    if not target_dir:
        return []

    tns_file = Path(target_dir) / "tnsnames.ora"
    if not tns_file.is_file():
        return []

    aliases: list[str] = []
    try:
        with open(tns_file, "r", encoding="utf-8", errors="ignore") as f:
            for raw_line in f:
                line = raw_line.strip()
                if not line or line.startswith("#"):
                    continue
                # Match alias definition lines before '='
                if "=" in line:
                    prefix = line.split("=")[0].strip()
                    # Skip sub-tokens like (DESCRIPTION or (ADDRESS
                    if "(" in prefix or ")" in prefix:
                        continue
                    for part in prefix.split(","):
                        clean_alias = part.strip()
                        if clean_alias and re.match(r"^[A-Za-z0-9_.-]+$", clean_alias):
                            if clean_alias not in aliases:
                                aliases.append(clean_alias)
    except Exception as exc:
        logger.warning(f"Failed to read tnsnames.ora from {tns_file}: {exc}")

    aliases.sort()
    return aliases


def build_oracle_dsn(
    host: str,
    port: int | str | None,
    database: str,
    db_type: str = "service_name"
) -> str:
    """Build an Oracle Easy Connect string without touching oracledb's API.

    Using oracledb.makedsn() would silently enable Thin Mode before a connection
    is ever attempted, making Thick Mode impossible for that session.
    The Easy Connect format accepted by oracledb is identical to what makedsn produced.
    """
    clean_host = (host or "").strip()
    if clean_host.lower() == "localhost":
        clean_host = "127.0.0.1"
    clean_port = int(port) if str(port).strip().isdigit() else DEFAULT_ORACLE_PORT
    clean_db = (database or "").strip()

    if not clean_host or not clean_db:
        return ""

    if db_type == "sid":
        # (DESCRIPTION=(ADDRESS=(PROTOCOL=TCP)(HOST=h)(PORT=p))(CONNECT_DATA=(SID=s)))
        return (
            f"(DESCRIPTION=(ADDRESS=(PROTOCOL=TCP)(HOST={clean_host})(PORT={clean_port}))"
            f"(CONNECT_DATA=(SID={clean_db})))"
        )
    # host:port/service_name  — Easy Connect format
    return f"{clean_host}:{clean_port}/{clean_db}"


def parse_oracle_dsn(dsn_str: str) -> dict[str, Any]:
    """Parse a DSN string into its constituent components (host, port, db, mode)."""
    raw = (dsn_str or "").strip()
    result: dict[str, Any] = {
        "mode": "basic",
        "host": "",
        "port": DEFAULT_ORACLE_PORT,
        "database": "",
        "db_type": "service_name",
        "dsn": raw,
    }

    if not raw:
        return result

    # Check if raw is a pure TNS alias (e.g. no slashes, colons, or parentheses)
    if not any(ch in raw for ch in "()/\\:") and re.match(r"^[A-Za-z0-9_.-]+$", raw):
        result["mode"] = "tns"
        result["database"] = raw
        return result

    # NOTE: oracledb.ConnectParams() was removed here.
    # Instantiating ConnectParams enables Thin Mode in the current process,
    # making Thick Mode (Instant Client) impossible for the rest of the session.
    # The regex fallbacks below cover all Easy Connect formats we support.

    # Fallback regex for Easy Connect host:port:sid or host:port/service
    m_sid = re.match(r"^(?://)?([^:/]+):(\d+):([^:/]+)$", raw)
    if m_sid:
        host, port_str, sid = m_sid.groups()
        result["host"] = host
        result["port"] = int(port_str)
        result["database"] = sid.strip()
        result["db_type"] = "sid"
        result["mode"] = "basic"
        return result

    m_svc = re.match(r"^(?://)?([^:/]+)(?::(\d+))?/(.+)$", raw)
    if m_svc:
        host, port_str, svc = m_svc.groups()
        result["host"] = host
        result["port"] = int(port_str) if port_str else DEFAULT_ORACLE_PORT
        result["database"] = svc.strip()
        result["db_type"] = "service_name"
        result["mode"] = "basic"
        return result

    result["mode"] = "custom"
    return result


def get_oracle_auth_mode(role_name: str | None) -> int:
    """Return the oracledb authentication mode integer for the given role string.

    We import oracledb lazily inside this function so that merely importing
    oracle_utils does not touch oracledb's C layer and lock Thin Mode.
    """
    import oracledb as _oracledb  # noqa: PLC0415  lazy — must not move to top-level

    if not role_name:
        return _oracledb.AUTH_MODE_DEFAULT

    r = str(role_name).strip().upper()
    if r == "SYSDBA":
        return _oracledb.AUTH_MODE_SYSDBA
    if r == "SYSOPER":
        return _oracledb.AUTH_MODE_SYSOPER
    if r == "SYSASM":
        return _oracledb.AUTH_MODE_SYSASM

    return _oracledb.AUTH_MODE_DEFAULT


def uses_oracle_client(conn_data: dict[str, Any] | None, opts: dict[str, Any] | None = None) -> bool:
    """Return True if *conn_data* is configured to connect via an Oracle Client."""
    merged_opts = opts or {}
    conn = conn_data or {}
    if "use_oracle_client" in merged_opts and merged_opts.get("use_oracle_client") is not None:
        return bool(merged_opts.get("use_oracle_client"))
    if "use_oracle_client" in conn and conn.get("use_oracle_client") is not None:
        return bool(conn.get("use_oracle_client"))
    legacy_mode = str(merged_opts.get("driver_mode") or conn.get("driver_mode") or "").strip().lower()
    client_dir = str(merged_opts.get("oracle_client_dir") or conn.get("oracle_client_dir") or "").strip()
    return "thick" in legacy_mode or bool(client_dir)


def _isolated_oracle_test_worker(conn_data: dict[str, Any]) -> tuple[bool, str]:
    """Worker function executed inside a separate child process for isolated connection testing."""
    client_dir = conn_data.get("oracle_client_dir")

    if uses_oracle_client(conn_data):
        tns_admin = conn_data.get("tns_admin") or conn_data.get("config_dir")
        if tns_admin and not os.environ.get("TNS_ADMIN"):
            os.environ["TNS_ADMIN"] = str(tns_admin)
        if not init_oracle_thick_mode(client_dir):
            err = get_last_thick_mode_error() or "Unknown error initializing Oracle Instant Client"
            target = client_dir or "system default"
            advice = diagnose_oracle_error(err)
            msg = f'Oracle Client failed to initialize (directory: "{target}"):\n\n{err}'
            if advice:
                msg += f"\n\n{advice}"
            return (False, msg)

    import oracledb

    dsn = conn_data.get("dsn")
    if not dsn:
        conn_mode = str(conn_data.get("connection_mode") or conn_data.get("conn_mode") or "").strip().lower()
        if conn_mode == "tns":
            dsn = conn_data.get("tns_alias") or conn_data.get("database") or conn_data.get("service_name") or ""
        else:
            host = conn_data.get("host", "localhost")
            port = conn_data.get("port") or DEFAULT_ORACLE_PORT
            db_name = conn_data.get("database") or conn_data.get("service_name", "")
            db_type = conn_data.get("oracle_db_type") or conn_data.get("database_type", "service_name")
            dsn = build_oracle_dsn(host, port, db_name, db_type=db_type)

    kwargs: dict[str, Any] = {
        "user": conn_data.get("user", ""),
        "password": conn_data.get("password", ""),
        "dsn": dsn,
    }
    mode = get_oracle_auth_mode(conn_data.get("role"))
    if mode != oracledb.AUTH_MODE_DEFAULT:
        kwargs["mode"] = mode
    config_dir = conn_data.get("config_dir") or conn_data.get("tns_admin") or find_default_tns_admin_dir()
    if oracledb.is_thin_mode():
        kwargs["tcp_connect_timeout"] = 5
        if config_dir:
            kwargs["config_dir"] = config_dir

    try:
        conn = oracledb.connect(**kwargs)
        conn.close()
        return True, "Connected successfully"
    except Exception as e:
        advice = diagnose_oracle_error(e)
        msg = f"Oracle connection error:\n{e}"
        if advice:
            msg += f"\n\nSuggested Fix:\n{advice}"
        return False, msg


def test_oracle_connection_isolated(
    conn_data: dict[str, Any],
    timeout: float = 15.0,
) -> tuple[bool, str]:
    """Test Oracle database connectivity inside an isolated subprocess.

    Running the test in a separate subprocess guarantees that testing Thin mode
    or testing Thick mode never mutates or locks the main application process's
    python-oracledb C-driver state (preventing DPY-2019 errors).
    """
    executor: ProcessPoolExecutor | None = None
    timed_out = False
    try:
        executor = ProcessPoolExecutor(max_workers=1)
        future = executor.submit(_isolated_oracle_test_worker, conn_data)
        return future.result(timeout=timeout)
    except FuturesTimeoutError:
        timed_out = True
        return False, f"Connection test timed out after {int(timeout)} seconds."
    except Exception as exc:
        logger.warning(
            f"ProcessPoolExecutor failed for Oracle connection test ({exc}), falling back to direct test"
        )
        return _isolated_oracle_test_worker(conn_data)
    finally:
        if executor is not None:
            if timed_out:
                procs = getattr(executor, "_processes", None) or {}
                for proc in list(procs.values()):
                    try:
                        if proc.is_alive():
                            proc.terminate()
                    except Exception:
                        pass
            executor.shutdown(wait=False, cancel_futures=True)


def enable_dbms_output(cursor: Any, buffer_size: int | None = None) -> None:
    """Enable Oracle DBMS_OUTPUT message buffer on the given cursor.

    buffer_size: None sets unlimited buffer (Oracle 10g+).
    """
    try:
        if buffer_size is not None:
            cursor.callproc("dbms_output.enable", (buffer_size,))
        else:
            cursor.callproc("dbms_output.enable")
    except Exception as e:
        logger.debug(f"Failed to enable DBMS_OUTPUT: {e}")


def disable_dbms_output(cursor: Any) -> None:
    """Disable Oracle DBMS_OUTPUT message buffer on the given cursor and purge messages."""
    try:
        cursor.callproc("dbms_output.disable")
    except Exception as e:
        logger.debug(f"Failed to disable DBMS_OUTPUT: {e}")


def fetch_dbms_output(cursor: Any, chunk_size: int = 100, on_chunk: Any = None) -> str | None:
    """Fetch all pending DBMS_OUTPUT lines from the Oracle session buffer.

    Returns the concatenated string of lines or None if buffer was empty.
    """
    lines: list[str] = []
    try:
        import oracledb

        lines_var = cursor.arrayvar(oracledb.STRING, chunk_size)
        num_lines_var = cursor.var(int)
        while True:
            num_lines_var.setvalue(0, chunk_size)
            cursor.callproc("dbms_output.get_lines", (lines_var, num_lines_var))
            num_lines = num_lines_var.getvalue()
            if not num_lines:
                break
            chunk = lines_var.getvalue()[:num_lines]
            lines.extend(chunk)
            if on_chunk:
                try:
                    on_chunk("\n".join(chunk))
                except Exception:
                    pass
            if num_lines < chunk_size:
                break
    except Exception as e:
        logger.debug(f"Failed to fetch DBMS_OUTPUT: {e}")

    return "\n".join(lines) if lines else None


_ORACLE_PLSQL_BLOCK_KEYWORDS: set[str] = {"BEGIN", "DECLARE"}
_ORACLE_PLSQL_DDL_PATTERN: re.Pattern = re.compile(
    r"^\s*CREATE\s+(?:OR\s+REPLACE\s+)?(?:(?:NON)?EDITIONABLE\s+)?(?:AND\s+COMPILE\s+)?(PROCEDURE|FUNCTION|PACKAGE(?:\s+BODY)?|TRIGGER|TYPE(?:\s+BODY)?|JAVA(?:\s+(?:SOURCE|CLASS|RESOURCE))?)\b",
    re.IGNORECASE,
)


def is_oracle_plsql(query: str) -> bool:
    """Return True if the query string is a PL/SQL block or procedure call."""
    if not query:
        return False
    # Strip single line comments -- ...
    q = re.sub(r"--[^\n]*", "", query)
    # Strip block comments /* ... */
    q = re.sub(r"/\*.*?\*/", "", q, flags=re.DOTALL).strip()
    if not q:
        return False
    first_token = q.split()[0].upper()
    if first_token in _ORACLE_PLSQL_BLOCK_KEYWORDS:
        return True
    if first_token in ("EXEC", "EXECUTE"):
        return True
    if first_token == "CREATE" and _ORACLE_PLSQL_DDL_PATTERN.match(q):
        return True
    return False


_ORACLE_DIRECTIVE_RE = re.compile(
    r"^\s*(SET|PROMPT|DEFINE|UNDEFINE|WHENEVER|REM|REMARK|SPOOL|SHOW\s+ERR(?:ORS)?|DESC(?:RIBE)?)\b",
    re.IGNORECASE,
)


def _split_non_plsql_chunk(chunk: str) -> list[str]:
    """Split a non-PL/SQL chunk into SQL*Plus directives and semicolon-delimited SQL statements."""
    from db.inspection.query_context import split_sql_statements

    parts: list[str] = []
    sql_buf: list[str] = []

    def _flush_sql() -> None:
        raw = "\n".join(sql_buf).strip()
        sql_buf.clear()
        if not raw:
            return
        for stmt in split_sql_statements(raw, dialect="oracle"):
            cleaned = stmt.strip()
            uncommented = re.sub(r"--[^\n]*", "", cleaned)
            uncommented = re.sub(r"/\*.*?\*/", "", uncommented, flags=re.DOTALL).strip()
            if uncommented:
                parts.append(cleaned)

    def _has_active_sql() -> bool:
        for buf_line in sql_buf:
            s = buf_line.strip()
            if s and not s.startswith("--"):
                return True
        return False

    for line in chunk.splitlines():
        if not _has_active_sql() and _ORACLE_DIRECTIVE_RE.match(line):
            sql_buf.clear()
            parts.append(line.strip())
        else:
            sql_buf.append(line)
    _flush_sql()
    return parts


def split_oracle_statements(query: str) -> list[str]:
    """Split an Oracle SQL/PL-SQL script into executable statements without breaking PL/SQL blocks."""
    if not query or not query.strip():
        return []

    statements: list[str] = []
    for slash_chunk in re.split(r"(?m)^\s*/\s*$", query):
        chunk = slash_chunk.strip()
        if not chunk:
            continue
        if is_oracle_plsql(chunk):
            statements.append(chunk)
            continue
        statements.extend(_split_non_plsql_chunk(chunk))
    return statements


def prepare_oracle_query(query: str) -> tuple[str, bool, bool]:
    """Prepare an Oracle query for execution by oracledb.

    Returns:
        tuple of (prepared_query, is_plsql, should_handle_dbms)
    """
    if not query:
        return "", False, False

    raw = query.strip()
    cleaned = re.sub(r"(?:^|\n)\s*/\s*;?\s*$", "", raw).strip()
    cleaned = re.sub(r"/\s*;?\s*$", "", cleaned).strip()

    uncommented = re.sub(r"--[^\n]*", "", cleaned)
    uncommented = re.sub(r"/\*.*?\*/", "", uncommented, flags=re.DOTALL).strip()

    words = uncommented.split()
    first_token = words[0].upper() if words else ""

    if first_token in ("EXEC", "EXECUTE"):
        body = re.sub(r"^\s*(?:EXEC|EXECUTE)\s+", "", cleaned, flags=re.IGNORECASE).strip().rstrip(";")
        prepared = f"BEGIN {body}; END;"
        return prepared, True, True

    is_plsql = is_oracle_plsql(cleaned)
    is_call = first_token == "CALL"
    should_handle_dbms = is_plsql or is_call

    if is_plsql:
        if re.search(r"\bJAVA\s+(?:SOURCE|CLASS|RESOURCE)\b", cleaned, re.IGNORECASE):
            prepared = cleaned.rstrip(";").rstrip()
        else:
            prepared = cleaned if cleaned.endswith(";") else cleaned + ";"
    else:
        prepared = cleaned[:-1].rstrip() if cleaned.endswith(";") else cleaned

    return prepared, is_plsql, should_handle_dbms


@dataclass
class OracleScriptState:
    """Client-side execution state for SQL*Plus / SQL Developer style Oracle scripts."""

    serveroutput: bool = True
    serveroutput_size: int | None = None
    define_char: str | None = "&"
    feedback: bool = True
    timing: bool = False
    variables: dict[str, str] = field(default_factory=dict)
    on_error_rollback: bool = False
    on_error_continue: bool = False


def _substitute_define_vars(sql: str, state: OracleScriptState) -> str:
    if not state.define_char or not state.variables:
        return sql
    esc_ch = re.escape(state.define_char)
    pattern = re.compile(rf"{esc_ch}{{1,2}}([A-Za-z_][A-Za-z0-9_]*)\.?")

    def _repl(m: re.Match[str]) -> str:
        key = m.group(1).upper()
        return state.variables.get(key, m.group(0))

    return pattern.sub(_repl, sql)


def _format_oracle_feedback(sql: str, is_plsql: bool, rowcount: int | None) -> str | None:
    if is_plsql:
        return "PL/SQL procedure successfully completed."
    uncommented = re.sub(r"--[^\n]*", "", sql)
    uncommented = re.sub(r"/\*.*?\*/", "", uncommented, flags=re.DOTALL).strip()
    tokens = uncommented.upper().split()
    if not tokens:
        return None
    verb = tokens[0]
    second = tokens[1] if len(tokens) > 1 else ""
    if verb == "COMMIT":
        return "Commit complete."
    if verb == "ROLLBACK":
        return "Rollback complete."
    if verb == "SAVEPOINT":
        return "Savepoint created."
    if verb in ("INSERT", "UPDATE", "DELETE", "MERGE"):
        n = max(0, int(rowcount or 0))
        noun = "row" if n == 1 else "rows"
        past = {"INSERT": "inserted", "UPDATE": "updated", "DELETE": "deleted", "MERGE": "merged"}[verb]
        return f"{n} {noun} {past}."
    if verb in ("CREATE", "ALTER", "DROP", "TRUNCATE", "GRANT", "REVOKE", "COMMENT"):
        if verb == "TRUNCATE":
            return "Table truncated."
        if verb in ("GRANT", "REVOKE"):
            return f"{verb.title()} succeeded."
        if verb == "COMMENT":
            return "Comment created."
        obj = second.title() if second else "Object"
        action = {"CREATE": "created", "ALTER": "altered", "DROP": "dropped"}[verb]
        return f"{obj} {action}."
    return None


def _run_show_errors(cursor: Any, arg: str) -> str:
    tokens = arg.strip().rstrip(";").split()
    obj_type: str | None = None
    owner: str | None = None
    name: str | None = None
    if len(tokens) == 1:
        target = tokens[0]
    elif len(tokens) >= 2:
        obj_type = tokens[0].upper()
        target = tokens[1]
    else:
        target = ""

    if target:
        if "." in target:
            owner, name = (p.strip('"').upper() for p in target.split(".", 1))
        else:
            name = target.strip('"').upper()

    clauses: list[str] = []
    params: dict[str, str] = {}
    if owner:
        clauses.append("owner = :owner")
        params["owner"] = owner
    if name:
        clauses.append("name = :name")
        params["name"] = name
    if obj_type:
        clauses.append("type = :otype")
        params["otype"] = obj_type

    view = "all_errors" if owner else "user_errors"
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    cursor.execute(
        f"SELECT line, position, text FROM {view} {where} ORDER BY sequence",
        params,
    )
    rows = cursor.fetchall() or []
    if not rows:
        return "No errors."
    lines = ["LINE/COL  ERROR", "--------- -----------------------------------------------------------------"]
    for line_no, pos, text in rows:
        lines.append(f"{line_no}/{pos:<7} {text}")
    return "\n".join(lines)


def _run_describe_command(cursor: Any, target_expr: str) -> str:
    clean = target_expr.strip().rstrip(";").strip()
    if not clean:
        return "Usage: DESCRIBE [schema.]object_name"
    if "." in clean:
        owner, obj = (p.strip('"').upper() for p in clean.split(".", 1))
    else:
        owner, obj = None, clean.strip('"').upper()

    if owner:
        cursor.execute(
            "SELECT column_name, nullable, data_type, data_length, data_precision, data_scale "
            "FROM all_tab_columns WHERE owner = :owner AND table_name = :tname ORDER BY column_id",
            {"owner": owner, "tname": obj},
        )
    else:
        cursor.execute(
            "SELECT column_name, nullable, data_type, data_length, data_precision, data_scale "
            "FROM user_tab_columns WHERE table_name = :tname ORDER BY column_id",
            {"tname": obj},
        )
    rows = cursor.fetchall() or []
    if not rows and not owner:
        cursor.execute(
            "SELECT column_name, nullable, data_type, data_length, data_precision, data_scale "
            "FROM all_tab_columns WHERE table_name = :tname AND owner = SYS_CONTEXT('USERENV', 'CURRENT_SCHEMA') "
            "ORDER BY column_id",
            {"tname": obj},
        )
        rows = cursor.fetchall() or []
    if not rows:
        return f"Object {clean} does not exist."

    out = [f"{'Name':<30} {'Null?':<10} Type", f"{'-' * 30} {'-' * 10} {'-' * 24}"]
    for cname, nullable, dtype, dlen, prec, scale in rows:
        null_str = "NOT NULL" if nullable == "N" else ""
        if dtype == "NUMBER" and prec is not None:
            tstr = f"NUMBER({prec},{scale})" if scale else f"NUMBER({prec})"
        elif dtype in ("VARCHAR2", "CHAR", "NVARCHAR2", "NCHAR") and dlen:
            tstr = f"{dtype}({dlen})"
        else:
            tstr = str(dtype or "")
        out.append(f"{cname:<30} {null_str:<10} {tstr}")
    return "\n".join(out)


def _handle_oracle_directive(
    stmt: str,
    cursor: Any,
    conn_data: dict[str, Any] | None,
    state: OracleScriptState,
) -> tuple[bool, str | None]:
    """Handle SQL*Plus / SQL Developer client directives. Returns (handled, output_line)."""
    stripped = stmt.strip()
    upper = stripped.upper()

    if upper.startswith("REM ") or upper.startswith("REMARK ") or upper in ("REM", "REMARK"):
        return True, None
    if upper.startswith("PROMPT"):
        msg = stripped[6:].lstrip() if len(stripped) > 6 else ""
        return True, msg
    if upper.startswith("SPOOL"):
        return True, None
    if upper.startswith("DEFINE"):
        body = stripped[6:].strip().rstrip(";")
        if "=" in body:
            k, v = body.split("=", 1)
            state.variables[k.strip().upper()] = v.strip().strip("'\"")
        return True, None
    if upper.startswith("UNDEFINE"):
        for var in stripped[8:].strip().rstrip(";").split():
            state.variables.pop(var.upper(), None)
        return True, None
    if upper.startswith("WHENEVER"):
        if "SQLERROR" in upper:
            if "CONTINUE" in upper:
                state.on_error_continue = True
                state.on_error_rollback = False
            elif "EXIT" in upper:
                state.on_error_continue = False
                state.on_error_rollback = "ROLLBACK" in upper
        return True, None
    if upper.startswith("SHOW"):
        m = re.match(r"^SHOW\s+ERR(?:ORS)?\b(.*)$", stripped, re.IGNORECASE)
        if m:
            return True, _run_show_errors(cursor, m.group(1))
        return False, None
    if upper.startswith("DESC"):
        m = re.match(r"^DESC(?:RIBE)?\b(.*)$", stripped, re.IGNORECASE)
        if m:
            return True, _run_describe_command(cursor, m.group(1))
        return False, None
    if upper.startswith("SET "):
        rest = stripped[4:].strip().rstrip(";")
        parts = rest.split()
        opt = parts[0].upper() if parts else ""
        val = parts[1].upper() if len(parts) > 1 else ""
        buf = conn_data.get("dbms_buffer_size") if isinstance(conn_data, dict) else None
        if opt in ("SERVEROUTPUT", "SERVEROUT"):
            state.serveroutput = val != "OFF"
            if state.serveroutput:
                enable_dbms_output(cursor, buffer_size=buf)
            else:
                disable_dbms_output(cursor)
        elif opt in ("DEFINE", "SCAN"):
            if val == "OFF":
                state.define_char = None
            elif val == "ON":
                state.define_char = "&"
            elif val:
                state.define_char = parts[1][0]
        elif opt == "FEEDBACK":
            state.feedback = val != "OFF"
        elif opt == "TIMING":
            state.timing = val != "OFF"
        return True, None

    return False, None


_SIMPLE_SELECT_STAR_RE = re.compile(
    r"^(?P<prefix>\s*SELECT\s+(?:DISTINCT\s+|ALL\s+)?)"
    r"(?:(?P<star_alias>\"[^\"]+\"|[A-Za-z_][A-Za-z0-9_$#]*)\s*\.\s*)?\*"
    r"(?P<from_part>\s+FROM\s+"
    r"(?:(?P<schema>\"[^\"]+\"|[A-Za-z_][A-Za-z0-9_$#]*)\s*\.\s*)?"
    r"(?P<table>\"[^\"]+\"|[A-Za-z_][A-Za-z0-9_$#]*)"
    r"(?P<suffix>[\s\S]*))$",
    re.IGNORECASE,
)


def _is_unsupported_oracle_ref_error(error: Exception) -> bool:
    """Return True when python-oracledb rejects an Oracle REF column (Thin DPY-3006 / Thick DPI-1021)."""
    message = str(error)
    if "DPY-3006" in message and "111" in message:
        return True
    return "DPI-1021" in message


def _normalize_oracle_identifier(identifier: str | None) -> str:
    """Strip surrounding quotes and normalize case using Oracle identifier rules."""
    if not identifier:
        return ""
    stripped = identifier.strip()
    if stripped.startswith('"') and stripped.endswith('"') and len(stripped) >= 2:
        return stripped[1:-1]
    return stripped.upper()


def _rewrite_select_star_for_ref_columns(cursor: Any, query: str) -> str | None:
    """Rewrite a single-table SELECT * query so REF columns are selected via REFTOHEX()."""
    match = _SIMPLE_SELECT_STAR_RE.match(query or "")
    if not match:
        return None
    if re.search(r"\bJOIN\b", match.group("suffix") or "", re.IGNORECASE):
        return None

    schema_name = _normalize_oracle_identifier(match.group("schema"))
    table_name = _normalize_oracle_identifier(match.group("table"))
    if not table_name:
        return None

    if schema_name:
        owner_clause = "owner = :owner_name"
        bind_params = {"owner_name": schema_name, "table_name": table_name}
    else:
        owner_clause = "owner = SYS_CONTEXT('USERENV', 'CURRENT_SCHEMA')"
        bind_params = {"table_name": table_name}

    column_query = (
        "SELECT column_name, data_type, data_type_mod "
        "FROM all_tab_columns "
        f"WHERE {owner_clause} AND table_name = :table_name "
        "ORDER BY column_id"
    )
    cursor.execute(column_query, bind_params)
    column_rows = cursor.fetchall()
    if not column_rows:
        return None

    star_alias = match.group("star_alias")
    qualifier = f"{star_alias}." if star_alias else ""
    expressions: list[str] = []
    has_ref_column = False
    for column_name, data_type, data_type_mod in column_rows:
        quoted_col = f'"{column_name}"'
        column_ref = f"{qualifier}{quoted_col}"
        is_ref = (
            str(data_type or "").upper() == "REF"
            or str(data_type_mod or "").upper() == "REF"
        )
        if is_ref:
            has_ref_column = True
            expressions.append(f"REFTOHEX({column_ref}) AS {quoted_col}")
        else:
            expressions.append(column_ref)

    if not has_ref_column:
        return None
    return f"{match.group('prefix')}{', '.join(expressions)}{match.group('from_part')}"


def _convert_oracle_db_object(obj: Any, depth: int = 0) -> Any:
    """Recursively convert an oracledb.DbObject into plain Python structures."""
    obj_type = getattr(obj, "type", None)
    if obj_type is None:
        return str(obj)
    type_label = f"{obj_type.schema}.{obj_type.name}" if getattr(obj_type, "schema", None) else str(obj_type.name)
    if depth > 4:
        return f"<{type_label}>"
    if getattr(obj_type, "iscollection", False):
        items: list[Any] = []
        for item in obj.aslist():
            items.append(_convert_oracle_complex_value(item, depth=depth + 1))
        return items

    attributes = getattr(obj_type, "attributes", None) or []
    if not attributes:
        return f"<{type_label}>"

    values: dict[str, Any] = {}
    for attr in attributes:
        attr_value = getattr(obj, attr.name, None)
        if attr_value is None:
            continue
        values[attr.name] = _convert_oracle_complex_value(attr_value, depth=depth + 1)
    if not values:
        return f"<{type_label}>"
    return values


def _convert_oracle_complex_value(value: Any, depth: int = 0) -> Any:
    """Convert Oracle LOB, DbObject, and VECTOR array values into readable Python values."""
    type_name = type(value).__name__
    if type_name == "LOB" and hasattr(value, "read"):
        try:
            return value.read()
        except Exception as exc:
            error_text = str(exc)
            if "ORA-22285" in error_text or "BFILE" in error_text.upper():
                return "<BFILE unavailable>"
            return "<LOB unreadable>"
    if type_name == "DbObject":
        try:
            return _convert_oracle_db_object(value, depth=depth)
        except Exception:
            return str(value)
    if isinstance(value, array.array):
        if value.typecode == "f":
            return [round(item, 6) for item in value]
        return list(value)
    return value


def _is_oracle_complex_value(value: Any) -> bool:
    """Return True for Oracle values that need materialization or formatting."""
    type_name = type(value).__name__
    if type_name == "LOB" and hasattr(value, "read"):
        return True
    if type_name == "DbObject":
        return True
    return isinstance(value, array.array)


def materialize_oracle_lobs(rows: list[Any]) -> list[Any]:
    """Materialize Oracle LOB, DbObject, and VECTOR values while the connection is open."""
    materialized_rows: list[Any] = []
    for row in rows:
        has_complex = False
        for value in row:
            if _is_oracle_complex_value(value):
                has_complex = True
                break
        if not has_complex:
            materialized_rows.append(row)
            continue

        updated_row = list(row)
        for col_index, value in enumerate(updated_row):
            if not _is_oracle_complex_value(value):
                continue
            converted = _convert_oracle_complex_value(value)
            if isinstance(converted, (dict, list)):
                updated_row[col_index] = json.dumps(
                    converted, ensure_ascii=False, default=str
                )
            else:
                updated_row[col_index] = converted
        materialized_rows.append(tuple(updated_row))
    return materialized_rows


def execute_oracle_script(
    cursor: Any,
    conn: Any,
    conn_data: dict[str, Any] | None,
    raw_query: str,
    enable_dbms: bool = True,
    on_chunk: Callable[[str], None] | None = None,
) -> tuple[bool, int | None, str | None, list[Any] | None, list[Any] | None]:
    """Execute a single or multi-statement Oracle script with SQL Developer / SQL*Plus semantics.

    Returns:
        ``(should_handle_dbms, total_dml_rows, script_output, implicit_rows, implicit_desc)``
    """
    stmts = split_oracle_statements(raw_query) or [raw_query]
    state = OracleScriptState(serveroutput=enable_dbms)
    buf = conn_data.get("dbms_buffer_size") if isinstance(conn_data, dict) else None
    dbms_initialized = False
    should_handle_dbms = False
    total_dml_rows = 0
    saw_dml = False
    messages: list[str] = []
    implicit_rows: list[Any] | None = None
    implicit_desc: list[Any] | None = None

    def _emit_msg(msg: str) -> None:
        messages.append(msg)
        if on_chunk is not None:
            on_chunk(msg + "\n")

    for stmt in stmts:
        handled, out_msg = _handle_oracle_directive(stmt, cursor, conn_data, state)
        if handled:
            if out_msg is not None:
                _emit_msg(out_msg)
            continue

        resolved_stmt = _substitute_define_vars(stmt, state)
        oracle_query, is_plsql, query_handles_dbms = prepare_oracle_query(resolved_stmt)
        if not oracle_query:
            continue

        if query_handles_dbms and state.serveroutput:
            should_handle_dbms = True
            if not dbms_initialized:
                enable_dbms_output(cursor, buffer_size=buf)
                dbms_initialized = True
        elif not state.serveroutput and not dbms_initialized:
            disable_dbms_output(cursor)
            dbms_initialized = True

        t0 = time.perf_counter()
        try:
            cursor.execute(oracle_query)
        except Exception as exc:
            recovered = False
            if _is_unsupported_oracle_ref_error(exc):
                rewritten_query = None
                try:
                    rewritten_query = _rewrite_select_star_for_ref_columns(
                        cursor, oracle_query
                    )
                except Exception:
                    rewritten_query = None
                if rewritten_query:
                    oracle_query = rewritten_query
                    cursor.execute(oracle_query)
                    recovered = True
            if not recovered:
                if state.on_error_rollback and conn is not None:
                    try:
                        conn.rollback()
                    except Exception:
                        pass
                if state.on_error_continue:
                    _emit_msg(f"Error: {exc}")
                    continue
                raise

        if not cursor.description:
            if hasattr(cursor, "getimplicitresults"):
                try:
                    imp = cursor.getimplicitresults()
                    if imp:
                        implicit_desc = imp[0].description
                        implicit_rows = imp[0].fetchall()
                except Exception:
                    pass
            rc = getattr(cursor, "rowcount", None)
            if rc is not None and rc >= 0:
                total_dml_rows += rc
                saw_dml = True
            if state.feedback and len(stmts) > 1:
                fb = _format_oracle_feedback(oracle_query, is_plsql, rc)
                if fb:
                    _emit_msg(fb)
        if state.timing:
            _emit_msg(f"Elapsed: {time.perf_counter() - t0:.3f}s")

    script_output = "\n".join(messages) if messages else None
    return (
        should_handle_dbms,
        total_dml_rows if saw_dml and len(stmts) > 1 else None,
        script_output,
        implicit_rows,
        implicit_desc,
    )


def parse_oracle_ddl_target(query: str) -> tuple[str, str] | None:
    """Extract (object_type, object_name) from CREATE OR REPLACE statements."""
    if not query:
        return None
    q = re.sub(r"--[^\n]*", "", query)
    q = re.sub(r"/\*.*?\*/", "", q, flags=re.DOTALL).strip()
    match = re.search(
        r"\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:EDITIONABLE\s+|NONEDITIONABLE\s+)?(PROCEDURE|FUNCTION|PACKAGE(?:\s+BODY)?|TRIGGER|TYPE(?:\s+BODY)?|VIEW)\s+(?:\"?(\w+)\"?\.)?\"?(\w+)\"?",
        q,
        re.IGNORECASE,
    )
    if match:
        obj_type = re.sub(r"\s+", " ", match.group(1).upper().strip())
        obj_name = match.group(3).upper()
        return obj_type, obj_name
    return None


def fetch_oracle_compiler_errors(
    cursor: Any,
    object_name: str | None = None,
    object_type: str | None = None,
) -> list[dict[str, Any]]:
    """Fetch compilation errors from USER_ERRORS.

    Returns a list of dicts: [{'name': ..., 'type': ..., 'line': ..., 'position': ..., 'text': ...}]
    """
    errors: list[dict[str, Any]] = []
    try:
        sql = "SELECT NAME, TYPE, LINE, POSITION, TEXT FROM USER_ERRORS"
        params: list[Any] = []
        clauses: list[str] = []
        if object_name:
            clauses.append("NAME = :name")
            params.append(object_name.upper())
        if object_type:
            clauses.append("TYPE = :type")
            params.append(object_type.upper())
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY SEQUENCE"

        cursor.execute(sql, params)
        rows = cursor.fetchall() or []
        for r in rows:
            errors.append({
                "name": str(r[0]) if len(r) > 0 and r[0] is not None else "",
                "type": str(r[1]) if len(r) > 1 and r[1] is not None else "",
                "line": int(r[2]) if len(r) > 2 and r[2] is not None else 1,
                "position": int(r[3]) if len(r) > 3 and r[3] is not None else 1,
                "text": str(r[4]) if len(r) > 4 and r[4] is not None else "",
            })
    except Exception as e:
        logger.debug(f"Failed to fetch USER_ERRORS: {e}")
    return errors



def _oracle_quote(ident: str) -> str:
    """Format an Oracle identifier, quoting only when lowercase or special characters are present."""
    if not ident:
        return ""
    if re.match(r"^[A-Z][A-Z0-9_$#]*$", ident):
        return ident
    return f'"{ident}"'


def _format_oracle_col_type(dtype: str, dlen: Any, dprec: Any, dscale: Any) -> str:
    """Format Oracle column type with precision/scale or length."""
    if dtype == "NUMBER":
        if dprec is not None and dscale is not None:
            return f"NUMBER({dprec},{dscale})"
        if dprec is not None:
            return f"NUMBER({dprec})"
        return "NUMBER"
    if dtype in ("VARCHAR2", "CHAR", "RAW", "NVARCHAR2", "NCHAR") and dlen:
        return f"{dtype}({dlen})"
    return dtype


def _build_oracle_table_ddl(cursor: Any, owner: str, table_name: str) -> str:
    """Build clean, developer-friendly CREATE TABLE DDL using catalog views without DBMS_METADATA bloat."""
    col_rows = []
    try:
        cursor.execute(
            """
            SELECT COLUMN_NAME, DATA_TYPE, DATA_LENGTH, DATA_PRECISION, DATA_SCALE,
                   NULLABLE, DATA_DEFAULT
            FROM ALL_TAB_COLS
            WHERE OWNER = :own AND TABLE_NAME = :tbl AND HIDDEN_COLUMN = 'NO'
            ORDER BY COLUMN_ID
            """,
            {"own": owner, "tbl": table_name},
        )
        col_rows = cursor.fetchall()
    except Exception:
        cursor.execute(
            """
            SELECT COLUMN_NAME, DATA_TYPE, DATA_LENGTH, DATA_PRECISION, DATA_SCALE,
                   NULLABLE, DATA_DEFAULT
            FROM ALL_TAB_COLUMNS
            WHERE OWNER = :own AND TABLE_NAME = :tbl
            ORDER BY COLUMN_ID
            """,
            {"own": owner, "tbl": table_name},
        )
        col_rows = cursor.fetchall()

    if not col_rows:
        raise ValueError(f"Table '{owner}.{table_name}' has no accessible columns.")

    identity_cols: dict[str, str] = {}
    try:
        cursor.execute(
            """
            SELECT COLUMN_NAME, GENERATION_TYPE
            FROM ALL_TAB_IDENTITY_COLS
            WHERE OWNER = :own AND TABLE_NAME = :tbl
            """,
            {"own": owner, "tbl": table_name},
        )
        for cname, gen_type in cursor.fetchall():
            identity_cols[cname] = str(gen_type).strip().upper()
    except Exception:
        pass

    col_lines: list[str] = []
    for cname, dtype, dlen, dprec, dscale, nullable, ddef in col_rows:
        t_str = _format_oracle_col_type(dtype, dlen, dprec, dscale)
        col_def = f"    {_oracle_quote(cname)} {t_str}"

        if cname in identity_cols:
            gen_type = identity_cols[cname]
            if "ALWAYS" in gen_type:
                col_def += " GENERATED ALWAYS AS IDENTITY"
            else:
                col_def += " GENERATED BY DEFAULT AS IDENTITY"
        elif ddef and str(ddef).strip():
            def_str = str(ddef).strip()
            if "ISEQ$$" not in def_str:
                col_def += f" DEFAULT {def_str}"

        if nullable == "N":
            col_def += " NOT NULL"
        col_lines.append(col_def)

    try:
        cursor.execute(
            """
            SELECT c.CONSTRAINT_NAME, cc.COLUMN_NAME
            FROM ALL_CONSTRAINTS c
            JOIN ALL_CONS_COLUMNS cc
              ON c.OWNER = cc.OWNER AND c.CONSTRAINT_NAME = cc.CONSTRAINT_NAME
            WHERE c.OWNER = :own AND c.TABLE_NAME = :tbl AND c.CONSTRAINT_TYPE = 'P'
            ORDER BY cc.POSITION
            """,
            {"own": owner, "tbl": table_name},
        )
        pk_rows = cursor.fetchall()
        if pk_rows:
            pk_name = pk_rows[0][0]
            pk_cols = ", ".join(_oracle_quote(r[1]) for r in pk_rows)
            if pk_name.startswith("SYS_C"):
                col_lines.append(f"    PRIMARY KEY ({pk_cols})")
            else:
                col_lines.append(f"    CONSTRAINT {_oracle_quote(pk_name)} PRIMARY KEY ({pk_cols})")
    except Exception as e:
        logger.debug(f"Failed to fetch PK constraints: {e}")

    full_tbl = f"{_oracle_quote(owner)}.{_oracle_quote(table_name)}" if owner else _oracle_quote(table_name)
    ddl = f"-- Table: {owner}.{table_name}\n\nCREATE TABLE {full_tbl} (\n" + ",\n".join(col_lines) + "\n);"

    try:
        cursor.execute(
            """
            SELECT INDEX_NAME
            FROM ALL_INDEXES
            WHERE OWNER = :own AND TABLE_NAME = :tbl AND UNIQUENESS != 'UNIQUE'
            ORDER BY INDEX_NAME
            """,
            {"own": owner, "tbl": table_name},
        )
        for (idx_name,) in cursor.fetchall():
            cursor.execute(
                """
                SELECT COLUMN_NAME
                FROM ALL_IND_COLUMNS
                WHERE INDEX_OWNER = :own AND INDEX_NAME = :iname
                ORDER BY COLUMN_POSITION
                """,
                {"own": owner, "iname": idx_name},
            )
            icols = [r[0] for r in cursor.fetchall()]
            if icols:
                cols_str = ", ".join(_oracle_quote(c) for c in icols)
                ddl += f"\n\nCREATE INDEX {_oracle_quote(owner)}.{_oracle_quote(idx_name)} ON {full_tbl} ({cols_str});"
    except Exception as e:
        logger.debug(f"Failed to fetch indexes: {e}")

    return ddl


_build_oracle_fallback_table_ddl = _build_oracle_table_ddl


def _clean_oracle_ddl(ddl: str) -> str:
    """Format Oracle raw DDL from DBMS_METADATA into clean, developer-friendly SQL."""
    if not ddl:
        return ""

    # Simplify verbose identity sequence clauses
    ddl = re.sub(
        r'GENERATED\s+(ALWAYS|BY\s+DEFAULT(?:\s+ON\s+NULL)?)\s+AS\s+IDENTITY\s+MINVALUE\s+\d+.*?(?=\s+NOT\s+NULL|\s*,\s*$|\s*\))',
        r'GENERATED \1 AS IDENTITY',
        ddl,
        flags=re.IGNORECASE | re.DOTALL,
    )

    # Clean up redundant constraints/flags
    ddl = re.sub(r'\bNOT\s+NULL\s+ENABLE\b', 'NOT NULL', ddl, flags=re.IGNORECASE)
    ddl = re.sub(r'\s+USING\s+INDEX\s+ENABLE\b', '', ddl, flags=re.IGNORECASE)
    ddl = re.sub(r'\s+ENABLE\b', '', ddl, flags=re.IGNORECASE)
    ddl = re.sub(r'[ \t]{2,}', ' ', ddl)

    # Unquote standard uppercase identifiers
    def unquote_ident(m: re.Match) -> str:
        ident = m.group(1)
        if re.match(r'^[A-Z][A-Z0-9_$#]*$', ident):
            return ident
        return m.group(0)

    ddl = re.sub(r'"([^"]+)"', unquote_ident, ddl)

    # Normalize line indentation
    lines = ddl.splitlines()
    cleaned_lines = []
    for idx, line in enumerate(lines):
        line = line.replace('\t', '    ').rstrip()
        stripped = line.strip()
        if not stripped:
            continue
        if idx == 0:
            cleaned_lines.append(stripped)
        elif stripped.startswith('('):
            cleaned_lines[0] = cleaned_lines[0] + ' ('
            sub = stripped[1:].strip()
            if sub:
                cleaned_lines.append(f'    {sub}')
        elif stripped.startswith(')'):
            cleaned_lines.append(');' if ';' in stripped else ')')
        else:
            cleaned_lines.append(f'    {stripped}')

    result = '\n'.join(cleaned_lines)
    if not result.strip().endswith(';'):
        result += ';'
    return result


def generate_oracle_table_ddl(
    conn_data: dict[str, Any],
    schema_name: str,
    table_name: str,
    obj_type: str = "TABLE",
) -> str:
    """Generate clean, developer-friendly DDL for an Oracle table, view, or materialized view."""
    from db.db_connections import get_pooled_oracle_connection

    owner = (schema_name or conn_data.get("user") or "").upper()
    tbl = table_name.upper()
    upper_type = obj_type.upper()

    conn = get_pooled_oracle_connection(conn_data=conn_data)
    try:
        conn.call_timeout = 8000
    except Exception:
        pass

    cursor = conn.cursor()
    try:
        full_name = f"{_oracle_quote(owner)}.{_oracle_quote(tbl)}" if owner else _oracle_quote(tbl)

        if "MATERIALIZED" in upper_type or "MVIEW" in upper_type:
            cursor.execute("SELECT QUERY FROM ALL_MVIEWS WHERE OWNER = :own AND MVIEW_NAME = :vname", {"own": owner, "vname": tbl})
            mvrow = cursor.fetchone()
            if mvrow and mvrow[0]:
                mvtext = mvrow[0].read() if hasattr(mvrow[0], "read") else str(mvrow[0])
                sql = f"-- Materialized View: {owner}.{tbl}\n\nCREATE MATERIALIZED VIEW {full_name} AS\n{mvtext.strip()}"
                return sql if sql.endswith(";") else sql + ";"

        if "VIEW" in upper_type:
            cursor.execute("SELECT TEXT FROM ALL_VIEWS WHERE OWNER = :own AND VIEW_NAME = :vname", {"own": owner, "vname": tbl})
            vrow = cursor.fetchone()
            if vrow and vrow[0]:
                vtext = vrow[0].read() if hasattr(vrow[0], "read") else str(vrow[0])
                sql = f"-- View: {owner}.{tbl}\n\nCREATE OR REPLACE VIEW {full_name} AS\n{vtext.strip()}"
                return sql if sql.endswith(";") else sql + ";"

        # For tables: fast (<50ms) direct catalog DDL avoids DBMS_METADATA locks and bloat
        try:
            return _build_oracle_table_ddl(cursor, owner, tbl)
        except Exception as e:
            logger.debug(f"Direct catalog DDL failed ({e}); attempting DBMS_METADATA fallback.")

        # Fallback to DBMS_METADATA if direct catalog generation had an issue
        try:
            cursor.execute(
                "SELECT DBMS_METADATA.GET_DDL('TABLE', :obj_name, :owner) FROM DUAL",
                {"obj_name": tbl, "owner": owner or None},
            )
            row = cursor.fetchone()
            if row and row[0]:
                val = row[0]
                ddl_str = val.read() if hasattr(val, "read") else str(val)
                ddl_str = ddl_str.strip()
                if ddl_str:
                    return _clean_oracle_ddl(ddl_str)
        except Exception as e:
            logger.debug(f"DBMS_METADATA fallback failed: {e}")

        raise ValueError(f"Could not generate DDL for '{owner}.{tbl}'. Object not found or access denied.")
    finally:
        cursor.close()
        try:
            conn.close()
        except Exception:
            pass


def generate_oracle_object_source(
    conn_data: dict[str, Any],
    schema_name: str,
    obj_name: str,
    obj_type: str = "PACKAGE",
) -> str:
    """Fetch source code or DDL for an Oracle PL/SQL object, sequence, or synonym."""
    from db.db_connections import get_pooled_oracle_connection

    owner = (schema_name or conn_data.get("user") or "").strip()
    name = obj_name.strip()
    upper_owner = owner.upper()
    upper_name = name.upper()
    upper_type = (obj_type or "PACKAGE").upper()

    conn = get_pooled_oracle_connection(conn_data=conn_data)
    try:
        conn.call_timeout = 10000
    except Exception:
        pass

    cursor = conn.cursor()
    try:
        # 1. Sequences
        if "SEQUENCE" in upper_type:
            try:
                cursor.execute(
                    "SELECT DBMS_METADATA.GET_DDL('SEQUENCE', :name, :owner) FROM DUAL",
                    {"name": upper_name, "owner": upper_owner or None},
                )
                row = cursor.fetchone()
                if row and row[0]:
                    val = row[0]
                    ddl_str = val.read() if hasattr(val, "read") else str(val)
                    ddl_str = ddl_str.strip()
                    if not ddl_str.endswith(";"):
                        ddl_str += ";"
                    return f"-- Sequence: {upper_owner}.{upper_name}\n\n{ddl_str}"
            except Exception as e:
                logger.debug(f"DBMS_METADATA sequence fallback failed: {e}")

            cursor.execute(
                """
                SELECT MIN_VALUE, MAX_VALUE, INCREMENT_BY, CYCLE_FLAG, ORDER_FLAG, CACHE_SIZE, LAST_NUMBER
                FROM ALL_SEQUENCES
                WHERE SEQUENCE_OWNER = :owner AND SEQUENCE_NAME = :name
                """,
                {"owner": upper_owner, "name": upper_name},
            )
            srow = cursor.fetchone()
            if srow:
                min_v, max_v, inc_by, cycle, order, cache, last_num = srow
                full_name = f"{_oracle_quote(upper_owner)}.{_oracle_quote(upper_name)}" if upper_owner else _oracle_quote(upper_name)
                parts = [f"-- Sequence: {upper_owner}.{upper_name}\n", f"CREATE SEQUENCE {full_name}"]
                if inc_by is not None:
                    parts.append(f"  INCREMENT BY {inc_by}")
                if min_v is not None:
                    parts.append(f"  MINVALUE {min_v}")
                if max_v is not None:
                    parts.append(f"  MAXVALUE {max_v}")
                if last_num is not None:
                    parts.append(f"  START WITH {last_num}")
                parts.append(f"  {'CACHE ' + str(cache) if cache and cache > 1 else 'NOCACHE'}")
                parts.append(f"  {'ORDER' if order == 'Y' else 'NOORDER'}")
                parts.append(f"  {'CYCLE' if cycle == 'Y' else 'NOCYCLE'};")
                return "\n".join(parts)

        # 2. Synonyms
        if "SYNONYM" in upper_type:
            cursor.execute(
                """
                SELECT TABLE_OWNER, TABLE_NAME, DB_LINK
                FROM ALL_SYNONYMS
                WHERE OWNER = :owner AND SYNONYM_NAME = :name
                """,
                {"owner": upper_owner, "name": upper_name},
            )
            syn_row = cursor.fetchone()
            if syn_row:
                t_owner, t_name, dblink = syn_row
                target = f"{t_owner}.{t_name}" if t_owner else t_name
                if dblink:
                    target += f"@{dblink}"
                pub = "PUBLIC " if upper_owner == "PUBLIC" else ""
                full_name = _oracle_quote(upper_name) if upper_owner == "PUBLIC" else (f"{_oracle_quote(upper_owner)}.{_oracle_quote(upper_name)}" if upper_owner else _oracle_quote(upper_name))
                return f"-- Synonym: {upper_owner}.{upper_name}\n\nCREATE OR REPLACE {pub}SYNONYM {full_name} FOR {target};"

        # 3. PL/SQL objects (PACKAGE, PACKAGE BODY, PROCEDURE, FUNCTION, TRIGGER, TYPE) via ALL_SOURCE
        types_to_fetch: list[str] = []
        if upper_type == "PACKAGE":
            types_to_fetch = ["PACKAGE", "PACKAGE BODY"]
        elif upper_type in ("PACKAGE BODY", "PACKAGE_BODY"):
            types_to_fetch = ["PACKAGE BODY"]
        elif upper_type in ("TYPE BODY", "TYPE_BODY"):
            types_to_fetch = ["TYPE BODY"]
        elif upper_type == "TYPE":
            types_to_fetch = ["TYPE", "TYPE BODY"]
        else:
            types_to_fetch = [upper_type]

        sections: list[str] = []
        for curr_type in types_to_fetch:
            cursor.execute(
                """
                SELECT TEXT
                FROM ALL_SOURCE
                WHERE OWNER = :owner AND NAME = :name AND TYPE = :curr_type
                ORDER BY LINE
                """,
                {"owner": upper_owner, "name": upper_name, "curr_type": curr_type},
            )
            rows = cursor.fetchall()
            if not rows and (owner != upper_owner or name != upper_name):
                cursor.execute(
                    """
                    SELECT TEXT
                    FROM ALL_SOURCE
                    WHERE OWNER = :owner AND NAME = :name AND TYPE = :curr_type
                    ORDER BY LINE
                    """,
                    {"owner": owner, "name": name, "curr_type": curr_type},
                )
                rows = cursor.fetchall()

            if rows:
                code_lines = [str(r[0]) for r in rows if r and r[0] is not None]
                raw_code = "".join(code_lines).strip()
                if raw_code:
                    if not raw_code.upper().startswith("CREATE"):
                        raw_code = f"CREATE OR REPLACE {raw_code}"
                    if not raw_code.endswith("/"):
                        raw_code = f"{raw_code}\n/\n"
                    else:
                        raw_code = f"{raw_code}\n"
                    sections.append(raw_code)

        if sections:
            header = f"-- DDL for {upper_type}: {upper_owner}.{upper_name}\n\n"
            return header + "\n".join(sections)

        # 4. Fallback to DBMS_METADATA.GET_DDL
        metadata_map = {
            "PACKAGE": "PACKAGE",
            "PACKAGE BODY": "PACKAGE_BODY",
            "PACKAGE_BODY": "PACKAGE_BODY",
            "PROCEDURE": "PROCEDURE",
            "FUNCTION": "FUNCTION",
            "TRIGGER": "TRIGGER",
            "TYPE": "TYPE",
            "TYPE BODY": "TYPE_BODY",
            "TYPE_BODY": "TYPE_BODY",
            "SEQUENCE": "SEQUENCE",
            "SYNONYM": "SYNONYM",
        }
        meta_type = metadata_map.get(upper_type, upper_type)
        try:
            cursor.execute(
                "SELECT DBMS_METADATA.GET_DDL(:meta_type, :name, :owner) FROM DUAL",
                {"meta_type": meta_type, "name": upper_name, "owner": upper_owner or None},
            )
            row = cursor.fetchone()
            if row and row[0]:
                val = row[0]
                ddl_str = val.read() if hasattr(val, "read") else str(val)
                ddl_str = ddl_str.strip()
                if ddl_str:
                    if not ddl_str.endswith("/"):
                        ddl_str += "\n/"
                    return f"-- DDL for {upper_type}: {upper_owner}.{upper_name}\n\n{ddl_str}"
        except Exception as e:
            logger.debug(f"DBMS_METADATA fallback failed: {e}")

        raise ValueError(f"Could not find source code or DDL for {upper_type} '{upper_owner}.{upper_name}'.")
    finally:
        cursor.close()
        try:
            conn.close()
        except Exception:
            pass


def _detect_oracle_sequences(
    cursor: Any,
    owner: str,
    table_name: str,
    columns: list[dict[str, Any]],
    pk_columns: list[str],
) -> dict[str, dict[str, str]]:
    """Detect sequences associated with table columns via Identity, DEFAULT, triggers, or naming conventions."""
    col_seq_map: dict[str, dict[str, str]] = {}

    # 1. Identity Columns (Oracle 12c+)
    try:
        cursor.execute(
            """
            SELECT COLUMN_NAME, GENERATION_TYPE, SEQUENCE_NAME
            FROM ALL_TAB_IDENTITY_COLS
            WHERE OWNER = :own AND TABLE_NAME = :tbl
            """,
            {"own": owner, "tbl": table_name},
        )
        for cname, gen_type, seq_name in cursor.fetchall():
            gen = (gen_type or "").upper()
            col_seq_map[cname] = {
                "sequence": seq_name or "IDENTITY",
                "type": f"Identity ({gen})",
                "value": "DEFAULT",
                "is_identity": True,
            }
    except Exception as e:
        logger.debug(f"Identity column check failed: {e}")

    # 2. Columns with DEFAULT containing .NEXTVAL
    for col in columns:
        cname = col["name"]
        ddef = col.get("default", "")
        if cname not in col_seq_map and ddef and "NEXTVAL" in ddef.upper():
            m = re.search(r'([A-Za-z0-9_".]+)\.NEXTVAL', ddef, re.IGNORECASE)
            seq_expr = m.group(0) if m else ddef
            seq_name = m.group(1).replace('"', '') if m else "SEQUENCE"
            if "ISEQ$$_" in seq_name.upper():
                col_seq_map[cname] = {
                    "sequence": seq_name,
                    "type": "Identity (DEFAULT)",
                    "value": "DEFAULT",
                    "is_identity": True,
                }
            else:
                col_seq_map[cname] = {
                    "sequence": seq_name,
                    "type": "Column DEFAULT",
                    "value": seq_expr,
                    "is_identity": False,
                }

    # 3. BEFORE INSERT triggers referencing a sequence
    try:
        cursor.execute(
            """
            SELECT d.REFERENCED_NAME, t.TRIGGER_NAME
            FROM ALL_DEPENDENCIES d
            JOIN ALL_TRIGGERS t ON d.NAME = t.TRIGGER_NAME AND d.OWNER = t.OWNER
            WHERE (t.TABLE_OWNER = :own OR t.OWNER = :own)
              AND t.TABLE_NAME = :tbl
              AND (t.TRIGGERING_EVENT LIKE '%INSERT%' OR t.TRIGGERING_EVENT = 'ALL')
              AND d.REFERENCED_TYPE = 'SEQUENCE'
            """,
            {"own": owner, "tbl": table_name},
        )
        for seq_name, trig_name in cursor.fetchall():
            target_col = None
            try:
                cursor.execute(
                    "SELECT TRIGGER_BODY FROM ALL_TRIGGERS WHERE OWNER = :own AND TRIGGER_NAME = :tname",
                    {"own": owner, "tname": trig_name},
                )
                tb_row = cursor.fetchone()
                if tb_row and tb_row[0]:
                    tbody = tb_row[0].read() if hasattr(tb_row[0], "read") else str(tb_row[0])
                    m1 = re.search(r":NEW\.([A-Za-z0-9_]+)\s*:=", tbody, re.I)
                    m2 = re.search(r"INTO\s+:NEW\.([A-Za-z0-9_]+)", tbody, re.I)
                    if m1:
                        target_col = m1.group(1).upper()
                    elif m2:
                        target_col = m2.group(1).upper()
            except Exception:
                target_col = None

            if not target_col and len(pk_columns) == 1:
                target_col = pk_columns[0]
            elif not target_col and pk_columns:
                for col in columns:
                    if col["name"] in pk_columns and "NUMBER" in col["data_type"]:
                        target_col = col["name"]
                        break

            if target_col and target_col not in col_seq_map:
                col_seq_map[target_col] = {
                    "sequence": seq_name,
                    "type": f"Trigger ({trig_name})",
                    "value": f"{_oracle_quote(owner)}.{_oracle_quote(seq_name)}.NEXTVAL" if owner else f"{_oracle_quote(seq_name)}.NEXTVAL",
                }
    except Exception as e:
        logger.debug(f"Trigger sequence check failed: {e}")

    # 4. Standard naming conventions in ALL_SEQUENCES
    if not col_seq_map and pk_columns:
        candidates = [
            f"{table_name}_SEQ",
            f"SEQ_{table_name}",
            f"{table_name}_ID_SEQ",
            f"SEQ_{table_name}_ID",
        ]
        try:
            placeholders = ", ".join(f":c{i}" for i in range(len(candidates)))
            params = {"own": owner}
            params.update({f"c{i}": c for i, c in enumerate(candidates)})
            cursor.execute(
                f"SELECT SEQUENCE_NAME FROM ALL_SEQUENCES WHERE SEQUENCE_OWNER = :own AND SEQUENCE_NAME IN ({placeholders})",
                params,
            )
            srow = cursor.fetchone()
            if srow and srow[0]:
                matched_seq = srow[0]
                target_col = pk_columns[0]
                col_seq_map[target_col] = {
                    "sequence": matched_seq,
                    "type": "Naming Convention",
                    "value": f"{_oracle_quote(owner)}.{_oracle_quote(matched_seq)}.NEXTVAL" if owner else f"{_oracle_quote(matched_seq)}.NEXTVAL",
                }
        except Exception as e:
            logger.debug(f"Naming convention sequence check failed: {e}")

    return col_seq_map


def _format_oracle_insert_value(col: dict[str, Any], col_seq_map: dict[str, dict[str, str]]) -> str:
    """Return appropriate placeholder or sequence expression for an Oracle column value."""
    cname = col["name"]
    raw_type = col.get("raw_type", "").upper()

    if cname in col_seq_map:
        return col_seq_map[cname]["value"]
    if "DATE" in raw_type:
        return "SYSDATE"
    if "TIMESTAMP" in raw_type:
        return "SYSTIMESTAMP"
    if any(t in raw_type for t in ("NUMBER", "FLOAT", "INTEGER", "INT", "SMALLINT", "DECIMAL")):
        return "1"
    if any(t in raw_type for t in ("VARCHAR", "CHAR", "CLOB", "NCHAR", "NVARCHAR")):
        return f"'{cname.title()}'"
    if "RAW" in raw_type:
        return "HEXTORAW('00')"
    if "BLOB" in raw_type:
        return "EMPTY_BLOB()"
    return "NULL"


def generate_oracle_insert_script(
    conn_data: dict[str, Any],
    schema_name: str,
    table_name: str,
) -> str:
    """Generate an INSERT script for an Oracle table with actual column names and sequence detection."""
    from db.db_connections import get_pooled_oracle_connection

    owner = (schema_name or conn_data.get("user") or "").upper()
    tbl = table_name.upper()

    conn = get_pooled_oracle_connection(conn_data=conn_data)
    try:
        conn.call_timeout = 8000
    except Exception:
        pass
    cursor = conn.cursor()
    try:
        col_rows = []
        try:
            cursor.execute(
                """
                SELECT COLUMN_NAME, DATA_TYPE, DATA_LENGTH, DATA_PRECISION, DATA_SCALE,
                       NULLABLE, DATA_DEFAULT
                FROM ALL_TAB_COLS
                WHERE OWNER = :own AND TABLE_NAME = :tbl AND HIDDEN_COLUMN = 'NO'
                ORDER BY COLUMN_ID
                """,
                {"own": owner, "tbl": tbl},
            )
            col_rows = cursor.fetchall()
        except Exception:
            cursor.execute(
                """
                SELECT COLUMN_NAME, DATA_TYPE, DATA_LENGTH, DATA_PRECISION, DATA_SCALE,
                       NULLABLE, DATA_DEFAULT
                FROM ALL_TAB_COLUMNS
                WHERE OWNER = :own AND TABLE_NAME = :tbl
                ORDER BY COLUMN_ID
                """,
                {"own": owner, "tbl": tbl},
            )
            col_rows = cursor.fetchall()

        if not col_rows:
            raise ValueError(f"Table '{owner}.{tbl}' not found or has no visible columns.")

        columns: list[dict[str, Any]] = []
        for cname, dtype, dlen, dprec, dscale, nullable, ddef in col_rows:
            dtype_str = _format_oracle_col_type(dtype, dlen, dprec, dscale)
            columns.append({
                "name": cname,
                "data_type": dtype_str,
                "raw_type": dtype,
                "nullable": (nullable == "Y"),
                "default": str(ddef).strip() if ddef else "",
            })

        pk_columns: list[str] = []
        try:
            cursor.execute(
                """
                SELECT cc.COLUMN_NAME
                FROM ALL_CONSTRAINTS c
                JOIN ALL_CONS_COLUMNS cc
                  ON c.OWNER = cc.OWNER AND c.CONSTRAINT_NAME = cc.CONSTRAINT_NAME
                WHERE c.OWNER = :own AND c.TABLE_NAME = :tbl AND c.CONSTRAINT_TYPE = 'P'
                ORDER BY cc.POSITION
                """,
                {"own": owner, "tbl": tbl},
            )
            pk_columns = [r[0] for r in cursor.fetchall()]
        except Exception as e:
            logger.debug(f"Failed to fetch PK columns: {e}")

        col_seq_map = _detect_oracle_sequences(cursor, owner, tbl, columns, pk_columns)

        col_names = [f"    {_oracle_quote(col['name'])}" for col in columns]
        val_exprs = [f"    {_format_oracle_insert_value(col, col_seq_map)}" for col in columns]

        full_tbl = f"{_oracle_quote(owner)}.{_oracle_quote(tbl)}" if owner else _oracle_quote(tbl)

        header_lines = [f"-- Insert Script for {full_tbl}"]
        if col_seq_map:
            for cname, sinfo in col_seq_map.items():
                if sinfo.get("is_identity"):
                    header_lines.append(
                        f"-- Identity column detected on {cname}: auto-generated (uses DEFAULT)"
                    )
                else:
                    header_lines.append(
                        f"-- Sequence detected on column {cname}: {sinfo['sequence']} via {sinfo['type']}"
                    )
        else:
            header_lines.append("-- No sequence detected for this table")

        header = "\n".join(header_lines)
        cols_block = ",\n".join(col_names)
        vals_block = ",\n".join(val_exprs)

        return f"{header}\n\nINSERT INTO {full_tbl} (\n{cols_block}\n)\nVALUES (\n{vals_block}\n);"
    finally:
        cursor.close()
        try:
            conn.close()
        except Exception:
            pass



def generate_oracle_update_script(
    conn_data: dict[str, Any],
    schema_name: str,
    table_name: str,
) -> str:
    """Generate an UPDATE script for an Oracle table with non-PK columns in SET and PK in WHERE."""
    from db.db_connections import get_pooled_oracle_connection

    owner = (schema_name or conn_data.get("user") or "").upper()
    tbl = table_name.upper()

    conn = get_pooled_oracle_connection(conn_data=conn_data)
    try:
        conn.call_timeout = 8000
    except Exception:
        pass
    cursor = conn.cursor()
    try:
        col_rows = []
        try:
            cursor.execute(
                """
                SELECT COLUMN_NAME, DATA_TYPE, DATA_LENGTH, DATA_PRECISION, DATA_SCALE,
                       NULLABLE, DATA_DEFAULT
                FROM ALL_TAB_COLS
                WHERE OWNER = :own AND TABLE_NAME = :tbl AND HIDDEN_COLUMN = 'NO'
                ORDER BY COLUMN_ID
                """,
                {"own": owner, "tbl": tbl},
            )
            col_rows = cursor.fetchall()
        except Exception:
            cursor.execute(
                """
                SELECT COLUMN_NAME, DATA_TYPE, DATA_LENGTH, DATA_PRECISION, DATA_SCALE,
                       NULLABLE, DATA_DEFAULT
                FROM ALL_TAB_COLUMNS
                WHERE OWNER = :own AND TABLE_NAME = :tbl
                ORDER BY COLUMN_ID
                """,
                {"own": owner, "tbl": tbl},
            )
            col_rows = cursor.fetchall()

        if not col_rows:
            raise ValueError(f"Table '{owner}.{tbl}' not found or has no visible columns.")

        columns: list[dict[str, Any]] = []
        for cname, dtype, dlen, dprec, dscale, nullable, ddef in col_rows:
            dtype_str = _format_oracle_col_type(dtype, dlen, dprec, dscale)
            columns.append({
                "name": cname,
                "data_type": dtype_str,
                "raw_type": dtype,
                "nullable": (nullable == "Y"),
                "default": str(ddef).strip() if ddef else "",
            })

        pk_columns: list[str] = []
        try:
            cursor.execute(
                """
                SELECT cc.COLUMN_NAME
                FROM ALL_CONSTRAINTS c
                JOIN ALL_CONS_COLUMNS cc
                  ON c.OWNER = cc.OWNER AND c.CONSTRAINT_NAME = cc.CONSTRAINT_NAME
                WHERE c.OWNER = :own AND c.TABLE_NAME = :tbl AND c.CONSTRAINT_TYPE = 'P'
                ORDER BY cc.POSITION
                """,
                {"own": owner, "tbl": tbl},
            )
            pk_columns = [r[0] for r in cursor.fetchall()]
        except Exception as e:
            logger.debug(f"Failed to fetch PK columns: {e}")

        col_seq_map = _detect_oracle_sequences(cursor, owner, tbl, columns, pk_columns)

        set_lines = []
        for col in columns:
            cname = col["name"]
            if cname in pk_columns:
                continue
            sinfo = col_seq_map.get(cname, {})
            if "ALWAYS" in sinfo.get("type", ""):
                continue
            val = _format_oracle_insert_value(col, col_seq_map)
            if val == "DEFAULT" or ".NEXTVAL" in val:
                raw_t = col.get("raw_type", "").upper()
                val = "1" if any(t in raw_t for t in ("NUMBER", "FLOAT", "INT")) else f"'{cname.title()}'"
            set_lines.append(f"    {_oracle_quote(cname)} = {val}")

        full_tbl = f"{_oracle_quote(owner)}.{_oracle_quote(tbl)}" if owner else _oracle_quote(tbl)

        if pk_columns:
            where_cond = " AND ".join(f"{_oracle_quote(pk)} = 1" for pk in pk_columns)
            where_line = f"WHERE {where_cond};"
            header = f"-- Update Script for {full_tbl}\n-- Primary Key: {', '.join(pk_columns)}"
        else:
            where_line = "WHERE <condition>;"
            header = f"-- Update Script for {full_tbl}\n-- Note: No primary key detected; specify WHERE condition"

        if not set_lines:
            set_lines = ["    -- No editable non-PK columns found"]

        set_block = ",\n".join(set_lines)
        return f"{header}\n\nUPDATE {full_tbl}\nSET\n{set_block}\n{where_line}"
    finally:
        cursor.close()
        try:
            conn.close()
        except Exception:
            pass


def is_oracle_explain_query(query: str) -> tuple[bool, bool, str]:
    """Check if query is an Oracle explain plan or explain analyze command.

    Returns:
        (is_explain, is_analyze, clean_underlying_sql)
    """
    if not query:
        return False, False, ""
    cleaned = re.sub(r"--[^\n]*", "", query)
    cleaned = re.sub(r"/\*.*?\*/", "", cleaned, flags=re.DOTALL).strip().rstrip(";")
    upper = cleaned.upper()

    # Pattern 1: EXPLAIN ANALYZE <sql>
    if upper.startswith("EXPLAIN ANALYZE"):
        underlying = re.sub(r"^\s*EXPLAIN\s+ANALYZE\s+", "", cleaned, flags=re.IGNORECASE).strip()
        if underlying.upper().startswith("FOR "):
            underlying = underlying[4:].strip()
        return True, True, underlying

    # Pattern 2: EXPLAIN PLAN FOR <sql>
    if upper.startswith("EXPLAIN PLAN"):
        underlying = re.sub(
            r"^\s*EXPLAIN\s+PLAN\s+(?:SET\s+STATEMENT_ID\s*=\s*'[^']*'\s+)?(?:INTO\s+\w+\s+)?FOR\s+",
            "",
            cleaned,
            flags=re.IGNORECASE,
        ).strip()
        return True, False, underlying

    # Pattern 3: EXPLAIN <sql> or EXPLAIN (...) <sql> (Postgres-style executed on Oracle)
    if upper.startswith("EXPLAIN ") and not upper.startswith("EXPLAIN PLAN"):
        underlying = re.sub(r"^\s*EXPLAIN\s+(?:\([^)]*\)\s+)?", "", cleaned, flags=re.IGNORECASE).strip()
        if underlying.upper().startswith("FOR "):
            underlying = underlying[4:].strip()
        is_analyze = "ANALYZE" in upper[:35]
        return True, is_analyze, underlying

    return False, False, ""


def execute_oracle_explain(cursor, conn, underlying_sql: str, is_analyze: bool = False):
    """Execute Oracle explain plan/analyze.

    Returns:
        (text_rows, columns, column_specs, explain_json, elapsed_time)
    """
    import time
    import uuid

    clean_sql = underlying_sql.strip().rstrip(";")
    stmt_id = f"usql_{uuid.uuid4().hex[:10]}"
    t_start = time.time()
    exec_time_ms = None
    actual_rows = 0

    if is_analyze:
        upper = clean_sql.upper()
        if upper.startswith("SELECT") or upper.startswith("WITH"):
            t0 = time.time()
            cursor.execute(clean_sql)
            fetched = cursor.fetchall() if cursor.description else []
            actual_rows = len(fetched)
            exec_time_ms = round((time.time() - t0) * 1000, 2)

    # Execute EXPLAIN PLAN
    cursor.execute(f"EXPLAIN PLAN SET STATEMENT_ID = '{stmt_id}' FOR {clean_sql}")

    # 1. Fetch text plan from DBMS_XPLAN
    text_rows = []
    try:
        cursor.execute(
            "SELECT PLAN_TABLE_OUTPUT FROM TABLE(DBMS_XPLAN.DISPLAY('PLAN_TABLE', :1, 'TYPICAL'))",
            [stmt_id],
        )
        text_rows = cursor.fetchall()
    except Exception:
        try:
            cursor.execute("SELECT PLAN_TABLE_OUTPUT FROM TABLE(DBMS_XPLAN.DISPLAY())")
            text_rows = cursor.fetchall()
        except Exception:
            text_rows = [("Plan executed successfully.",)]

    # 2. Fetch structured plan from PLAN_TABLE for ExplainVisualizer
    plan_rows = []
    try:
        cursor.execute(
            """
            SELECT id, parent_id, operation, options, object_name, cost, cardinality,
                   access_predicates, filter_predicates
            FROM plan_table
            WHERE statement_id = :1
            ORDER BY id
            """,
            [stmt_id],
        )
        plan_rows = cursor.fetchall()
    except Exception:
        pass
    finally:
        try:
            cursor.execute("DELETE FROM plan_table WHERE statement_id = :1", [stmt_id])
            if conn:
                conn.commit()
        except Exception:
            pass

    # 3. Build graphical plan JSON
    explain_json = None
    if plan_rows:
        nodes_by_id = {}
        parent_map = {}
        root_id = None
        for r in plan_rows:
            node_id = int(r[0])
            parent_id = int(r[1]) if r[1] is not None and r[1] != "" else None
            op = f"{r[2] or ''} {r[3] or ''}".strip()
            obj = str(r[4] or "")
            cost = float(r[5]) if len(r) > 5 and r[5] is not None else 0.0
            card = int(r[6]) if len(r) > 6 and r[6] is not None else 0

            node_dict = {
                "Node Type": op or "Operation",
                "Relation Name": obj,
                "Total Cost": cost,
                "Plan Rows": card,
                "Startup Cost": 0.0,
                "Plans": [],
            }
            if is_analyze and exec_time_ms is not None:
                node_dict["Actual Total Time"] = exec_time_ms
                node_dict["Actual Rows"] = actual_rows

            nodes_by_id[node_id] = node_dict
            parent_map[node_id] = parent_id
            if parent_id is None and root_id is None:
                root_id = node_id

        for nid, pid in parent_map.items():
            if pid is not None and pid in nodes_by_id and nid in nodes_by_id:
                nodes_by_id[pid]["Plans"].append(nodes_by_id[nid])

        root_dict = nodes_by_id.get(root_id if root_id is not None else 0)
        if root_dict:
            explain_json = [
                {
                    "Plan": root_dict,
                    "Total Runtime": exec_time_ms if is_analyze else None,
                    "Execution Time": exec_time_ms if is_analyze else None,
                }
            ]

    elapsed_time = time.time() - t_start
    columns = ["PLAN_TABLE_OUTPUT"]
    column_specs = [
        {
            "name": "PLAN_TABLE_OUTPUT",
            "data_type": "VARCHAR2",
            "pk": False,
            "fk": False,
            "nullable": True,
            "read_only": True,
        }
    ]
    return text_rows, columns, column_specs, explain_json, elapsed_time
