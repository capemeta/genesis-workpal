#!/usr/bin/env bash
# Unified entry point for building WorkPal Linux packages (.deb / .rpm) across architectures.
# Usage:
#   bash packaging/linux/build.sh --target loongarch64-abi1 --format deb
#   bash packaging/linux/build.sh --target x86_64 --format all --frontend-dist /path/to/dist
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"

TARGET=""
FORMAT=""
FRONTEND_DIST=""
ELECTRON_DIR=""
NODE_DIR=""
PYTHON_BIN=""
SKIP_PYINSTALLER=0
SKIP_MCP_INSTALL=0
SKIP_BACKEND_VERIFY=0

usage() {
    cat <<'EOF'
Usage: bash packaging/linux/build.sh --target <target> [options]

Targets:
  loongarch64-abi1   Loongson 3A6000 / Kylin V10 SP1 Old World (ABI 1.0, .deb)
  loongarch64-abi2   LoongArch64 New World (ABI 2.0, .deb)
  arm64              Phytium / Kunpeng ARM64 (.deb, .rpm)
  x86_64             Linux x86_64 / Hygon / Zhaoxin (.deb, .rpm)

Options:
  --target <id>          Target profile under packaging/linux/targets/<id> (required)
  --format <fmt>         deb | rpm | all (defaults to target's DEFAULT_FORMAT)
  --frontend-dist <dir>  Prebuilt frontend dist/ directory
  --electron-dir <dir>   Override Electron runtime directory
  --node-dir <dir>       Override Node.js runtime directory
  --python-bin <path>    Override build venv Python executable
  --skip-pyinstaller     Reuse existing PyInstaller backend output
  --skip-mcp-install     Skip npm install of @playwright/mcp (offline smoke test)
  --skip-backend-verify  Skip frozen backend --doctor/verifier checks
  -h, --help             Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --target) TARGET="${2:?}"; shift 2 ;;
        --format) FORMAT="${2:?}"; shift 2 ;;
        --frontend-dist) FRONTEND_DIST="${2:?}"; shift 2 ;;
        --electron-dir) ELECTRON_DIR="${2:?}"; shift 2 ;;
        --node-dir) NODE_DIR="${2:?}"; shift 2 ;;
        --python-bin) PYTHON_BIN="${2:?}"; shift 2 ;;
        --skip-pyinstaller) SKIP_PYINSTALLER=1; shift ;;
        --skip-mcp-install) SKIP_MCP_INSTALL=1; shift ;;
        --skip-backend-verify) SKIP_BACKEND_VERIFY=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "ERROR: unknown argument: $1" >&2; usage >&2; exit 2 ;;
    esac
done

if [[ -z "${TARGET}" ]]; then
    echo "ERROR: --target is required" >&2
    usage >&2
    exit 2
fi

TARGET_ENV="${SCRIPT_DIR}/targets/${TARGET}/target.env"
if [[ ! -f "${TARGET_ENV}" ]]; then
    echo "ERROR: unknown target '${TARGET}' (missing ${TARGET_ENV})" >&2
    exit 2
fi

# shellcheck disable=SC1090
source "${TARGET_ENV}"

FORMAT="${FORMAT:-${DEFAULT_FORMAT}}"
ELECTRON_DIR="${ELECTRON_DIR:-${DEFAULT_ELECTRON_DIR}}"
NODE_DIR="${NODE_DIR:-${DEFAULT_NODE_DIR}}"
PYTHON_BIN="${PYTHON_BIN:-${DEFAULT_PYTHON_BIN}}"
FRONTEND_DIST="${FRONTEND_DIST:-${PROJECT_ROOT}/jiuwenswarm/channels/web/frontend/dist}"
PAYLOAD_DIR="${PROJECT_ROOT}/build/linux/${TARGET_ID}/payload"

# Sanity check host CPU architecture matches target (native build on target hardware/container)
HOST_ARCH="$(uname -m)"
if [[ "${HOST_ARCH}" != "${UNAME_ARCH}" && "${WORKPAL_ALLOW_ARCH_MISMATCH:-0}" != "1" ]]; then
    echo "ERROR: host architecture '${HOST_ARCH}' != target UNAME_ARCH '${UNAME_ARCH}'." >&2
    echo "       Run native builds on matching hardware/container, or set WORKPAL_ALLOW_ARCH_MISMATCH=1." >&2
    exit 1
fi

# Resolve authoritative version & executable name from pyproject.toml via scripts/build_config.py
BUILD_VERSION="$("${PYTHON_BIN}" -c "import runpy, pathlib; cfg = runpy.run_path('${PROJECT_ROOT}/scripts/build_config.py')['load_build_config'](pathlib.Path('${PROJECT_ROOT}')); print(cfg.version)")"
BUILD_EXECUTABLE_NAME="$("${PYTHON_BIN}" -c "import runpy, pathlib; cfg = runpy.run_path('${PROJECT_ROOT}/scripts/build_config.py')['load_build_config'](pathlib.Path('${PROJECT_ROOT}')); print(cfg.executable_name)")"
BUILD_VERSION="${WORKPAL_DISPLAY_VERSION:-${BUILD_VERSION}}"
WORKPAL_NATIVE_VERSION="${WORKPAL_NATIVE_VERSION:-${BUILD_VERSION}}"
WORKPAL_INSTALL_DESCRIPTION_DIR="${WORKPAL_INSTALL_DESCRIPTION_DIR:-}"

export TARGET_ID TARGET_DISPLAY_NAME UNAME_ARCH ABI_WORLD
export DEB_ARCH RPM_ARCH PACKAGE_ARCH_TAG DEB_DEPENDS RPM_REQUIRES
export WORKPAL_ELECTRON_EXTRA_FLAGS WORKPAL_DEFAULT_TASKS_DIR_EXPR
export BUILD_VERSION BUILD_EXECUTABLE_NAME WORKPAL_NATIVE_VERSION WORKPAL_INSTALL_DESCRIPTION_DIR
export ELECTRON_DIR NODE_DIR PYTHON_BIN FRONTEND_DIST PAYLOAD_DIR
export SKIP_PYINSTALLER SKIP_MCP_INSTALL SKIP_BACKEND_VERIFY

echo "========================================================================"
echo " WorkPal Linux Packager"
echo "   Target:   ${TARGET_ID} (${TARGET_DISPLAY_NAME})"
echo "   Version:  ${BUILD_VERSION}"
echo "   Format:   ${FORMAT}"
echo "   Electron: ${ELECTRON_DIR}"
echo "   Node.js:  ${NODE_DIR}"
echo "   Python:   ${PYTHON_BIN}"
echo "   Frontend: ${FRONTEND_DIST}"
echo "========================================================================"

# Stage 1: Common AppPayload
bash "${SCRIPT_DIR}/common/build-payload.sh"

# Stage 2: Format-specific packager(s)
FORMATS_TO_BUILD=()
if [[ "${FORMAT}" == "all" ]]; then
    # shellcheck disable=SC2206
    FORMATS_TO_BUILD=(${SUPPORTED_FORMATS})
else
    FORMATS_TO_BUILD=("${FORMAT}")
fi

for fmt in "${FORMATS_TO_BUILD[@]}"; do
    case "${fmt}" in
        deb)
            bash "${SCRIPT_DIR}/packagers/deb/build-deb.sh"
            ;;
        rpm)
            bash "${SCRIPT_DIR}/packagers/rpm/build-rpm.sh"
            ;;
        *)
            echo "ERROR: unsupported format '${fmt}' (expected deb, rpm, or all)" >&2
            exit 2
            ;;
    esac
done

echo "========================================================================"
echo " Done! Artifacts in: ${PROJECT_ROOT}/dist/linux/${TARGET_ID}/"
ls -lh "${PROJECT_ROOT}/dist/linux/${TARGET_ID}/"
echo "========================================================================"
