# -*- mode: python ; coding: utf-8 -*-
"""Isolated Linux PyInstaller specification for genesis WorkPal.

Kept strictly independent of upstream ``scripts/jiuwenswarm.spec`` so Linux
multi-architecture targets (x86_64, arm64, loongarch64-abi1, loongarch64-abi2)
never break Windows/macOS packaging contracts or depend on desktop-only
packages such as pywebview/chromadb/gitcode-cli when absent on domestic CPUs.
"""

import glob
import importlib.util
import os
import runpy
import shutil
import sys
import sysconfig
import tempfile
from pathlib import Path

from PyInstaller.utils.hooks import (
    collect_all,
    collect_data_files,
    collect_submodules,
    copy_metadata,
)

block_cipher = None

SPEC_DIR = os.path.abspath(globals().get("SPECPATH", os.getcwd()))
project_root = os.path.abspath(os.path.join(SPEC_DIR, os.pardir, os.pardir, os.pardir))

build_config_module = runpy.run_path(os.path.join(project_root, "scripts", "build_config.py"))
build_config = build_config_module["load_build_config"](Path(project_root))

DATA_FILE_PATTERNS = ["**/*.yaml", "**/*.yml", "**/*.json", "**/*.md"]
EXTENSION_DATA_FILE_PATTERNS = ["**/*.py", *DATA_FILE_PATTERNS]
EXCLUDED_RESOURCE_DIRS = (
    os.path.join("agent", "workspace", "skills", "project-maintainer"),
)
OPENJIUWEN_DATA_EXCLUDES = [
    "**/AGENTS.md",
    "**/CLAUDE.md",
    "**/deepagents/tools/browser_move/.browser/**",
    "**/deepagents/tools/browser_move/.browser-profiles/**",
    "**/deepagents/tools/browser_move/.venv/**",
    "**/deepagents/tools/browser_move/logs/**",
    "**/deepagents/tools/browser_move/.env",
]


def _has_module(module_name: str) -> bool:
    try:
        return importlib.util.find_spec(module_name) is not None
    except (ImportError, ValueError):
        return False


def _collect_optional_all(package_name: str):
    if not _has_module(package_name):
        print(f"[linux-spec] optional package absent, skipping: {package_name}")
        return [], [], []
    return collect_all(package_name)


def collect_resources_data_files(source_dir: str, target_dir: str):
    data_files = []
    source_abs = os.path.normcase(os.path.abspath(source_dir))
    excluded_dirs = {
        os.path.normcase(os.path.abspath(os.path.join(source_dir, rel_path)))
        for rel_path in EXCLUDED_RESOURCE_DIRS
    }

    for root, dirs, files in os.walk(source_dir):
        root_abs = os.path.normcase(os.path.abspath(root))
        dirs[:] = [
            dirname
            for dirname in dirs
            if dirname != "__pycache__"
            and os.path.normcase(os.path.abspath(os.path.join(root, dirname)))
            not in excluded_dirs
        ]
        if any(
            root_abs == excluded or root_abs.startswith(excluded + os.sep)
            for excluded in excluded_dirs
        ):
            continue

        rel_dir = os.path.relpath(root, source_dir)
        if rel_dir == ".":
            rel_dir = ""
        dest_dir = os.path.normpath(os.path.join(target_dir, rel_dir))
        for filename in files:
            if root_abs == source_abs and (filename == ".env" or filename.endswith(".lock")):
                continue
            data_files.append((os.path.join(root, filename), dest_dir))

    return data_files


# Frontend dist directory (can be overridden by WORKPAL_FRONTEND_DIST for prebuilt assets)
web_dist = os.environ.get(
    "WORKPAL_FRONTEND_DIST",
    os.path.join(project_root, "jiuwenswarm", "channels", "web", "frontend", "dist"),
)
if not os.path.isdir(web_dist) or not os.listdir(web_dist):
    raise SystemExit(
        f"ERROR: frontend dist directory missing or empty: {web_dist}. "
        "Build frontend or pass --frontend-dist."
    )

datas = [
    (web_dist, "jiuwenswarm/channels/web/frontend/dist"),
]
_bundled_binaries = []

# Stamp distinct frozen build identity & metadata
_identity_directory = tempfile.TemporaryDirectory(prefix="workpal-linux-build-identity-")
_identity_file = Path(_identity_directory.name, "_worker_build_identity.json")
_identity_helper = runpy.run_path(
    os.path.join(project_root, "jiuwenswarm", "common", "worker_build_identity.py")
)
_identity_helper["write_build_identity"](_identity_file, Path(project_root))
datas.append((str(_identity_file), "jiuwenswarm"))

_build_metadata_file = Path(_identity_directory.name, "build-metadata.json")
build_config_module["write_build_metadata"](_build_metadata_file, build_config.version)
datas.append((str(_build_metadata_file), "jiuwenswarm/resources"))

# Playwright MCP runtime bundle (required for offline browser automation)
_playwright_mcp_resource_dir = os.path.join(
    project_root, "jiuwenswarm", "resources", "runtime", "playwright-mcp"
)
_playwright_mcp_zip = os.path.join(_playwright_mcp_resource_dir, "playwright-mcp-0.0.78.zip")
_playwright_mcp_manifest = os.path.join(_playwright_mcp_resource_dir, "manifest.json")
for _required_playwright_resource in (_playwright_mcp_zip, _playwright_mcp_manifest):
    if not os.path.isfile(_required_playwright_resource):
        raise SystemExit(
            f"ERROR: bundled Playwright MCP resource is missing: {_required_playwright_resource}"
        )

_resource_datas = collect_resources_data_files(
    os.path.join(project_root, "jiuwenswarm", "resources"),
    "jiuwenswarm/resources",
)
datas.append((_playwright_mcp_zip, "jiuwenswarm/resources/runtime/playwright-mcp"))
datas += [
    item
    for item in _resource_datas
    if os.path.normcase(os.path.abspath(item[0]))
    != os.path.normcase(os.path.abspath(_playwright_mcp_zip))
]

_notice_file = os.path.join(project_root, "OPEN_SOURCE_SOFTWARE_NOTICE.md")
if os.path.isfile(_notice_file):
    datas.append((_notice_file, "."))

datas += collect_data_files("certifi", include_py_files=False, includes=["cacert.pem"])
if _has_module("trafilatura"):
    datas += collect_data_files("trafilatura", include_py_files=False)
if _has_module("justext"):
    datas += collect_data_files("justext", include_py_files=False, includes=["stoplists/*.txt"])

for _relative in (
    "channels/process_cli/protocol/schema.json",
    "agents/harness/common/auto_harness/issue_fix/code_rule.txt",
    "server/runtime/agent_adapter/browser_runtime_network_guard.js",
    "genesis_office/schemas/office_messages_v1.json",
    "genesis_workbench/profiles/default_workbench_agent.yaml",
):
    _abs = Path(project_root, "jiuwenswarm", _relative)
    if _abs.is_file():
        datas.append((str(_abs), str(Path("jiuwenswarm", _relative).parent)))

datas += collect_data_files("jiuwenswarm.server.runtime.designer.skills", include_py_files=False)
datas += collect_data_files(
    "jiuwenswarm.agents.harness.common.tools",
    include_py_files=True,
    includes=["*_tools.py", "specs/*.py"],
)
datas += collect_data_files("jiuwenswarm.common.i18n", includes=["catalog/*.yaml"])
datas += collect_data_files("agent_gateway", include_py_files=False)
if _has_module("jiuwen_memory_entry"):
    datas += collect_data_files("jiuwen_memory_entry.portal", include_py_files=False)
    datas += collect_data_files(
        "jiuwen_memory_entry.core", include_py_files=True, includes=["**/*.py"]
    )

for _meta_pkg, _recursive in (
    ("workswarm", False),
    ("agent-gateway", True),
    ("fastmcp", True),
    ("mcp", True),
    ("openjiuwen", True),
):
    try:
        datas += copy_metadata(_meta_pkg, recursive=_recursive)
    except Exception as exc:  # noqa: BLE001
        print(f"[linux-spec] WARNING: copy_metadata({_meta_pkg}) failed: {exc}")

datas += collect_data_files(
    "openjiuwen", include_py_files=False, excludes=OPENJIUWEN_DATA_EXCLUDES
)
_core_posix_helper_datas = collect_data_files(
    "openjiuwen", include_py_files=True, includes=["core/sys_operation/_posix_command.py"]
)
if not _core_posix_helper_datas:
    raise SystemExit(
        "ERROR: PyInstaller could not collect Core POSIX helper openjiuwen/core/sys_operation/_posix_command.py"
    )
datas += _core_posix_helper_datas

if _has_module("a2ui"):
    datas += collect_data_files("a2ui", include_py_files=False, includes=["assets/0.8/*.json"])

datas += collect_data_files(
    "agent_gateway.extensions",
    include_py_files=True,
    includes=EXTENSION_DATA_FILE_PATTERNS,
)
datas += collect_data_files(
    "jiuwenswarm.extensions",
    include_py_files=True,
    includes=EXTENSION_DATA_FILE_PATTERNS,
)
datas += collect_data_files(
    "jiuwenswarm.office",
    include_py_files=True,
    includes=["powerpoint/**/*", "word/**/*", "excel/**/*", "fluent_icons/*"],
)
datas += collect_data_files(
    "jiuwenswarm.agents.harness.code.rails.sdd.design_rail",
    include_py_files=False,
    includes=["**/*.yaml", "**/*.yml", "**/*.json", "**/*.md", "**/*.mjs"],
)

# Hidden imports
openjiuwen_submodules = collect_submodules("openjiuwen")
symphony_submodules = collect_submodules("jiuwenswarm.runtime.symphony")
gateway_adapter_submodules = collect_submodules("jiuwenswarm.server.runtime.gateway_adapter")
gateway_submodules = collect_submodules("agent_gateway")
runtime_worker_submodules = collect_submodules("jiuwenswarm.server.worker")
cli_channel_submodules = collect_submodules("jiuwenswarm.channels.cli")
http2_submodules = [
    *collect_submodules("h2"),
    *collect_submodules("hpack"),
    *collect_submodules("hyperframe"),
]

lazy_runtime_submodules = []
memory_bundle = runpy.run_path(os.path.join(project_root, "scripts", "memory_bundle.py"))
for _mem_mod in memory_bundle["MEMORY_RUNTIME_MODULES"]:
    if _has_module(_mem_mod.split(".")[0]):
        lazy_runtime_submodules.append(_mem_mod)
for _mem_pkg in memory_bundle["MEMORY_RUNTIME_PACKAGES"]:
    if _has_module(_mem_pkg.split(".")[0]):
        lazy_runtime_submodules += collect_submodules(_mem_pkg)

for _lazy_pkg in (
    "agent_gateway",
    "jiuwenswarm.agents.harness.common.auto_harness",
    "jiuwenswarm.agents.harness.common.tools",
    "jiuwenswarm.agents.harness.common.rails",
    "jiuwenswarm.common.auth",
    "jiuwenswarm.server.management",
    "jiuwenswarm.server.client_attachments",
    "jiuwenswarm.agents.swarm",
    "jiuwenswarm.office",
    "jiuwenswarm.genesis_auth",
    "jiuwenswarm.genesis_env",
    "jiuwenswarm.genesis_library",
    "jiuwenswarm.genesis_linux",
    "jiuwenswarm.genesis_models",
    "jiuwenswarm.genesis_office",
    "jiuwenswarm.genesis_skills",
    "jiuwenswarm.genesis_updates",
    "jiuwenswarm.genesis_workbench",
    "tuf",
    "securesystemslib",
):
    if _has_module(_lazy_pkg):
        lazy_runtime_submodules += collect_submodules(_lazy_pkg)

hiddenimports = (
    runtime_worker_submodules
    + lazy_runtime_submodules
    + ["jiuwenswarm.server.supervisor.shutdown"]
    + http2_submodules
    + [
        "jiuwenswarm.extensions_v2.management.adapter",
        "jiuwenswarm.extensions_v2.webui.adapter",
        "jiuwenswarm.server.jiuwenmate.web_adapter",
        "jiuwenswarm.server.runtime.video_task.server_adapter",
        "jiuwenswarm.channels.cli.extension",
        "jiuwenswarm.common.extension_cli",
        "agent_gateway.extensions_v2.webui.ops",
        "jiuwenswarm.server.jiuwenmate.agent_mail_local_provider",
        "jiuwenswarm.server.jiuwenmate.dingtalk_cli_local_provider",
        "jiuwenswarm.common.asr_client",
        "matplotlib",
        "pandas",
        "tiktoken._tiktoken",
        "grpc._cython.cygrpc",
        "cryptography.hazmat.bindings._rust",
        "numpy",
        "pandas._libs.lib",
        "lxml.etree",
        "PIL._imaging",
        "bcrypt._bcrypt",
        "tiktoken_ext",
        "tiktoken_ext.openai_public",
        "ruamel.yaml",
        "ruamel.yaml.reader",
        "ruamel.yaml.representer",
        "ruamel.yaml.nodes",
        "openjiuwen",
        "psutil",
        "aiosqlite",
        "croniter",
        "websockets",
        *collect_submodules("jiuwenswarm.extensions.app_market"),
        "jiuwenswarm.gateway.channel_manager.web.rea_setup_handlers",
        "jiuwenswarm.gateway.channel_manager.web.speech_handlers",
        "jiuwenswarm.common.service_errors",
        "jiuwenswarm.common.speech",
        "jiuwenswarm.runtime.tool_calls",
        "jiuwenswarm.server.runtime.video_task.files",
        "loguru",
        "dotenv",
        "jiuwenswarm.channels.web.app_web",
        "jiuwenswarm.channels.desktop.desktop_app",
        "jiuwenswarm.common.system_plugin_recovery_sidecar",
    ]
    + openjiuwen_submodules
    + symphony_submodules
    + gateway_adapter_submodules
    + cli_channel_submodules
    + gateway_submodules
)

# Full package collections (core required + optional)
_gw_d, _gw_b, _gw_h = collect_all("agent_gateway", include_py_files=True)
datas += _gw_d
_bundled_binaries += _gw_b
hiddenimports += _gw_h

for _pkg in (
    "jiuwenswarm.agents.harness.common.rsi",
    "jiuwenswarm.server.rsi",
    "matplotlib",
    "sqlite_vec",
    "agent_ssas",
):
    _d, _b, _h = _collect_optional_all(_pkg)
    datas += _d
    _bundled_binaries += _b
    hiddenimports += _h

# Optional Linux packages: collect when present in the build venv, skip cleanly otherwise
for _opt_pkg in ("chromadb", "chromadb_rust_bindings", "pytest", "pytest_asyncio", "py", "mypy"):
    _d, _b, _h = _collect_optional_all(_opt_pkg)
    datas += _d
    _bundled_binaries += _b
    hiddenimports += _h

# Bundle custom SQLite 3.46+ shared library when Python was built against an isolated SQLite
# (critical on Kylin V10 SP1 where system libsqlite3 is 3.31.1 without full sqlite-vec/FTS5 support).
_sqlite_lib_candidates = []
_custom_sqlite_dir = os.environ.get("WORKPAL_SQLITE_LIB_DIR", "").strip()
if _custom_sqlite_dir:
    _sqlite_lib_candidates.append(_custom_sqlite_dir)
_sqlite_lib_candidates.extend(
    [
        os.path.expanduser("~/workpal-dev/toolchains/sqlite3/lib"),
        os.path.join(sys.base_prefix, "lib"),
    ]
)
for _cand_dir in _sqlite_lib_candidates:
    if not os.path.isdir(_cand_dir):
        continue
    for _so in sorted(glob.glob(os.path.join(_cand_dir, "libsqlite3.so*"))):
        if os.path.isfile(_so) and not os.path.islink(_so):
            _bundled_binaries.append((_so, "."))
            # Also ensure libsqlite3.so.0 SONAME is present beside the frozen executable
            _soname = os.path.join(_cand_dir, "libsqlite3.so.0")
            if os.path.exists(_soname):
                _bundled_binaries.append((_soname, "."))
            print(f"[linux-spec] bundled custom SQLite library: {_so}")
            break
    else:
        continue
    break

# Optional ruff binary
_ruff_scripts_dir = sysconfig.get_path("scripts")
_ruff_candidates = [os.path.join(_ruff_scripts_dir, "ruff")] if _ruff_scripts_dir else []
if sys.executable:
    _ruff_candidates.append(os.path.join(os.path.dirname(sys.executable), "ruff"))
for _c in _ruff_candidates:
    if _c and os.path.isfile(_c):
        _bundled_binaries.append((_c, "."))
        break

# Optional gitcode CLI binary
try:
    from gc_cli.wrapper import get_binary_path as _gc_binary_path

    _gc_source = str(_gc_binary_path())
    _gc_stage_dir = os.path.join(project_root, "build", "linux", "_gitcode_runtime")
    os.makedirs(_gc_stage_dir, exist_ok=True)
    _gc_stage = os.path.join(_gc_stage_dir, "gitcode")
    shutil.copyfile(_gc_source, _gc_stage)
    os.chmod(_gc_stage, 0o755)
    _bundled_binaries.append((_gc_stage, "."))
except Exception as _gc_exc:  # noqa: BLE001
    print(f"[linux-spec] optional gitcode-cli skipped: {_gc_exc}")

excludes = [
    "tkinter",
    "scipy",
    "numpy.tests",
    "setuptools",
    "_distutils_hack",
    "pkg_resources",
    "claude_agent_sdk",
    "openai_codex",
    "codex_cli_bin",
    "tox",
    "hypothesis",
    "mock",
    "coverage",
]

entry_script = os.path.join(project_root, "scripts", "jiuwenswarm_exe_entry.py")
mcp_entry_script = os.path.join(project_root, "scripts", "openjiuwen_team_mcp_exe_entry.py")
linux_rthook = os.path.join(SPEC_DIR, "rthook_linux_env.py")

a = Analysis(
    [entry_script],
    pathex=[project_root],
    binaries=_bundled_binaries,
    datas=datas,
    hiddenimports=sorted(set(hiddenimports)),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[linux_rthook],
    excludes=excludes,
    cipher=block_cipher,
    noarchive=False,
)

mcp_a = Analysis(
    [mcp_entry_script],
    pathex=[project_root],
    binaries=[],
    datas=[],
    hiddenimports=sorted(set(hiddenimports)),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[linux_rthook],
    excludes=excludes,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)
mcp_pyz = PYZ(mcp_a.pure, mcp_a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    name=build_config.executable_name,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    runtime_tmpdir=None,
    exclude_binaries=True,
    console=True,
    disable_windowed_traceback=False,
)

mcp_exe = EXE(
    mcp_pyz,
    mcp_a.scripts,
    [],
    name="openjiuwen-team-mcp",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    runtime_tmpdir=None,
    exclude_binaries=True,
    console=True,
    disable_windowed_traceback=False,
)

coll = COLLECT(
    exe,
    mcp_exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    name=build_config.dist_dir_name,
)
