# -*- mode: python ; coding: utf-8 -*-
import ast
import pathlib
import sys
from PyInstaller.utils.hooks import collect_all, collect_submodules

_SPEC_DIR = str(pathlib.Path(SPECPATH).resolve())
if _SPEC_DIR not in sys.path:
    sys.path.insert(0, _SPEC_DIR)

from features import ENABLED_FEATURES


FEATURE_DEPENDENCIES = {
    'terminal_psql': 'connector_postgres',
    'terminal_sqlplus': 'connector_oracle',
}


def _is_enabled(feature_key: str) -> bool:
    if not bool(ENABLED_FEATURES.get(feature_key, True)):
        return False
    parent_key = FEATURE_DEPENDENCIES.get(feature_key)
    if parent_key and not _is_enabled(parent_key):
        return False
    return True


def collect_enabled_packages(enabled_features: dict[str, bool]) -> tuple[list, list, list]:
    """Collect datas, binaries, and hiddenimports only for compiled-in features."""
    # Do not call collect_all('PySide6'): it bundles unused Qt3D/Charts/Multimedia/
    # Bluetooth/QML stacks. PyInstaller's standard hooks collect the Qt modules used.
    pkg_names = ['qtawesome', 'velopack']
    if _is_enabled('connector_oracle'):
        # oracledb thin mode requires the full cryptography package (x509,
        # hazmat bindings, _rust extension).
        pkg_names.extend(['oracledb', 'cryptography', 'cffi'])
    if _is_enabled('connector_servicenow') or _is_enabled('unified_data_source'):
        pkg_names.extend(['dlt', 'duckdb', 'httpx', 'httpcore'])
    elif _is_enabled('connector_csv'):
        pkg_names.append('duckdb')
    if _is_enabled('ai_assistant') or _is_enabled('auth_sso'):
        pkg_names.extend(['httpx', 'httpcore'])
    if _is_enabled('terminal_psql') or _is_enabled('terminal_sqlplus'):
        pkg_names.append('winpty')

    collected_datas, collected_binaries, collected_hidden = [], [], []
    for pkg in dict.fromkeys(pkg_names):
        tmp_datas, tmp_bins, tmp_hidden = collect_all(pkg)
        collected_datas += tmp_datas
        collected_binaries += tmp_bins
        collected_hidden += tmp_hidden
    return collected_datas, collected_binaries, collected_hidden


def excluded_modules_for_disabled_features(enabled_features: dict[str, bool]) -> list[str]:
    """Return module/package names to strip from the frozen executable."""
    feature_module_map: dict[str, list[str]] = {
        'connector_postgres': ['psycopg2', 'db.engines.postgres_utils', 'dialogs.connections.postgres_dialog', 'dialogs.connections.postgres_ds_dialog'],
        'connector_sqlite': ['dialogs.connections.sqlite_dialog', 'dialogs.connections.sqlite_ds_dialog'],
        'connector_oracle': ['oracledb', 'db.engines.oracle_utils', 'dialogs.connections.oracle_dialog', 'dialogs.connections.oracle_ds_dialog', 'dialogs.connections.sqlnet_editor_dialog', 'utils.oracle_connection_tester'],
        'connector_servicenow': ['dlt', 'db.engines.servicenow_dlt', 'db.engines.servicenow_metadata', 'dialogs.connections.servicenow_dialog', 'dialogs.connections.servicenow_ds_dialog'],
        'connector_csv': ['dialogs.connections.csv_dialog', 'dialogs.connections.csv_ds_dialog'],
        'unified_data_source': [
            'dialogs.connections.uds_dialog',
            'dialogs.cross_source_query_dialog',
            'dialogs.create_unified_view_dialog',
            'db.engines.unified_view_builder',
            'widgets.unified_view',
            'workers.unified_view_workers',
        ],
        'ai_assistant': ['widgets.ai_assistant'],
        'sql_optimizer': ['db.optimizer', 'workers.optimizer_worker', 'widgets.worksheet.optimize_dialog', 'widgets.worksheet.batch_optimize_dialog', 'widgets.worksheet.plan_diff_view'],
        'erd_designer': ['widgets.erd'],
        'workspace_dashboard': ['widgets.dashboard'],
        'object_inspector': ['widgets.inspector', 'dialogs.properties', 'dialogs.statistics', 'workers.inspector_workers', 'workers.inspector_stats'],
        'schema_compare': ['db.inspection.schema_diff_engine', 'dialogs.schema_diff_dialog', 'workers.schema_diff_worker'],
        'backup_restore': ['widgets.backup_and_restore'],
        'terminal_psql': ['widgets.psql_tool', 'widgets.usql_tool'],
        'terminal_sqlplus': ['widgets.sqlplus_tool'],
        'object_describe': ['db.inspection.object_describe', 'db.inspection.query_describe', 'dialogs.tools.describe_prompt_dialog', 'dialogs.tools.object_describe_dialog', 'dialogs.tools.query_describe_dialog', 'dialogs.tools.quick_describe_dialog'],
        'auth_sso': ['auth', 'ui.account_menu', 'widgets.login_dialog', 'workers.google_login_worker', 'workers.avatar_worker'],
    }
    excludes: list[str] = []
    for key, modules in feature_module_map.items():
        if not _is_enabled(key):
            excludes.extend(modules)
    if not _is_enabled('connector_servicenow') and not _is_enabled('unified_data_source') and not _is_enabled('connector_csv'):
        excludes.extend(['duckdb', 'db.engines.duckdb_manager'])
    if not _is_enabled('terminal_psql') and not _is_enabled('terminal_sqlplus'):
        excludes.extend(['winpty', 'widgets.tools.cli_launcher'])
    return sorted(set(excludes))


def _discover_import_feature_symbols() -> list[tuple[str, str]]:
    """AST-scan project .py files for import_feature_symbol(feature_key, module_path, ...)."""
    skip_dirs = {'venv', '.venv', 'build', 'dist', 'tests', '__pycache__', '.git'}
    discovered: list[tuple[str, str]] = []
    for py_file in pathlib.Path('.').rglob('*.py'):
        if any(part in skip_dirs for part in py_file.parts):
            continue
        try:
            tree = ast.parse(py_file.read_text(encoding='utf-8'))
        except Exception:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            fn = node.func
            fn_name = fn.id if isinstance(fn, ast.Name) else (fn.attr if isinstance(fn, ast.Attribute) else None)
            if fn_name == 'import_feature_symbol' and len(node.args) >= 2:
                arg0, arg1 = node.args[0], node.args[1]
                if isinstance(arg0, ast.Constant) and isinstance(arg1, ast.Constant):
                    discovered.append((str(arg0.value), str(arg1.value)))
    return discovered


def hiddenimports_for_enabled_features(enabled_features: dict[str, bool]) -> list[str]:
    """Return dynamically imported modules (via import_feature_symbol) for enabled features."""
    # Third-party / sub-driver hidden imports not referenced via import_feature_symbol
    feature_hidden_map: dict[str, list[str]] = {
        'connector_postgres': ['psycopg2'],
        'connector_servicenow': [
            'dlt.destinations.impl.duckdb',
            'dlt.destinations.impl.duckdb.factory',
            'dlt.sources.rest_api',
        ],
    }
    extra: list[str] = []
    for key, modules in feature_hidden_map.items():
        if _is_enabled(key):
            extra.extend(modules)
    for feature_key, module_path in _discover_import_feature_symbols():
        if _is_enabled(feature_key):
            extra.append(module_path)
    return list(dict.fromkeys(extra))


datas = [
    ('assets', 'assets'),
    ('databases/hierarchy.db', 'databases'),
    ('tools/duckdb', 'tools/duckdb'),
    ('ui', 'ui'),
    ('RELEASE_NOTES.md', '.'),
    ('TECHNICAL_DOCUMENTATION.md', '.'),
]
binaries = []
hiddenimports = [
    'xlsxwriter',
    'sqlglot',
    'simple_salesforce',
    'keyring.backends.Windows',
    'PySide6.QtSvg',
]
hiddenimports.extend(hiddenimports_for_enabled_features(ENABLED_FEATURES))
hiddenimports.extend(collect_submodules('sqlglot.dialects'))
hiddenimports.extend(collect_submodules('sqlglot.optimizer'))

_pkg_datas, _pkg_binaries, _pkg_hidden = collect_enabled_packages(ENABLED_FEATURES)
datas += _pkg_datas
binaries += _pkg_binaries
hiddenimports += _pkg_hidden

# PyInstaller's collect_all('velopack') omits the native velopack.pyd extension.
# Explicitly bundle it so --veloapp-install / --veloapp-uninstall hooks always run.
try:
    import velopack as _velopack_pkg
    _velopack_pyd = pathlib.Path(_velopack_pkg.__file__).parent / 'velopack.pyd'
    if _velopack_pyd.exists():
        binaries.append((str(_velopack_pyd), 'velopack'))
except ImportError:
    pass
excludes = excluded_modules_for_disabled_features(ENABLED_FEATURES)
excludes.extend(['pandas', 'openpyxl'])

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=1,
)
# PySide6's unused qsqloci.dll pulls in an orphaned OCI.dll without its
# companion Instant Client DLLs, shadowing the real oci.dll on PATH at
# runtime and breaking DuckDB's oracle extension.
a.binaries = [
    b for b in a.binaries
    if pathlib.Path(b[0]).name.lower() not in ('oci.dll', 'qsqloci.dll')
]
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='Universal SQL Client',
    icon='assets/app_icon.ico',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    version='file_version_info.txt',
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=['Qt6*.dll', 'PySide6*.dll', 'python*.dll'],
    name='Universal SQL Client',
)
