#!/usr/bin/env bash
# WorkPal Linux isolated release entry (first phase: 3A6000 Kylin V10 SP1 2403 abi1 DEB).
# Derives and signs the install description first, builds the DEB with that
# description embedded, then writes the signed outer release manifest into an
# isolated release directory. Local packaging/build.sh stays unchanged for tests.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/../../.." && pwd)"

TARGET="loongarch64-abi1"
EDITION=""
BUILD_NO=""
APP_ID=""
DISPLAY_VERSION=""
SOURCE_REF=""
SIGNING_KEY="${WORKPAL_RELEASE_SIGNING_KEY:-}"
KEY_ID="${WORKPAL_RELEASE_KEY_ID:-workpal-release-v1}"
SIGNER="${WORKPAL_RELEASE_SIGNER:-WorkPal Release}"
TRUST_DOMAIN="${WORKPAL_RELEASE_TRUST_DOMAIN:-workpal-production}"
API_BASE_URL="${WORKPAL_UPDATE_API_BASE_URL:-}"
PORTAL_URL="${WORKPAL_UPDATE_PORTAL_URL:-}"
APT_SOURCE_URI="${WORKPAL_APT_SOURCE_URI:-}"
GENESIS_ENV_CONFIG_PATH="${GENESIS_ENV_CONFIG_PATH:-}"
OUT_DIR=""
BUILD_ARGS=()

usage() {
    cat <<'EOF'
Usage: bash packaging/linux/release/build-release.sh \
  --edition personal|enterprise --build-no <n> --app-id <id> --signing-key <pem> [options] [-- build.sh options]

Only the verified first-phase target loongarch64-abi1 (Kylin V10 SP1 2403,
ABI 1.0, dpkg loongarch64, machine DEB) is allowed. ABI 2 / loong64 is refused.
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --target) TARGET="${2:?}"; shift 2 ;;
        --edition) EDITION="${2:?}"; shift 2 ;;
        --build-no) BUILD_NO="${2:?}"; shift 2 ;;
        --app-id) APP_ID="${2:?}"; shift 2 ;;
        --display-version) DISPLAY_VERSION="${2:?}"; shift 2 ;;
        --source-ref) SOURCE_REF="${2:?}"; shift 2 ;;
        --signing-key) SIGNING_KEY="${2:?}"; shift 2 ;;
        --key-id) KEY_ID="${2:?}"; shift 2 ;;
        --signer) SIGNER="${2:?}"; shift 2 ;;
        --trust-domain) TRUST_DOMAIN="${2:?}"; shift 2 ;;
        --api-base-url) API_BASE_URL="${2:?}"; shift 2 ;;
        --portal-url) PORTAL_URL="${2:?}"; shift 2 ;;
        --apt-source-uri) APT_SOURCE_URI="${2:?}"; shift 2 ;;
        --genesis-env-config) GENESIS_ENV_CONFIG_PATH="${2:?}"; shift 2 ;;
        --out-dir) OUT_DIR="${2:?}"; shift 2 ;;
        --frontend-dist|--electron-dir|--node-dir|--python-bin) BUILD_ARGS+=("$1" "${2:?}"); shift 2 ;;
        --skip-pyinstaller|--skip-mcp-install|--skip-backend-verify) BUILD_ARGS+=("$1"); shift ;;
        --) shift; BUILD_ARGS+=("$@"); break ;;
        -h|--help) usage; exit 0 ;;
        *) echo "ERROR: unknown argument: $1" >&2; usage >&2; exit 2 ;;
    esac
done

if [[ "${TARGET}" != "loongarch64-abi1" ]]; then
    echo "ERROR: target '${TARGET}' is not enabled for the first release phase (only loongarch64-abi1)." >&2
    exit 2
fi
if [[ "${EDITION}" != "personal" && "${EDITION}" != "enterprise" ]]; then
    echo "ERROR: --edition must be personal or enterprise" >&2
    exit 2
fi
if [[ -z "${BUILD_NO}" || -z "${APP_ID}" ]]; then
    echo "ERROR: --build-no and --app-id are required" >&2
    exit 2
fi
if [[ -z "${SIGNING_KEY}" || ! -f "${SIGNING_KEY}" ]]; then
    echo "ERROR: a release metadata signing key is required (--signing-key or WORKPAL_RELEASE_SIGNING_KEY)." >&2
    exit 2
fi

PYTHON_BIN="${WORKPAL_RELEASE_PYTHON:-${PROJECT_ROOT}/.venv/bin/python}"
if [[ ! -x "${PYTHON_BIN}" ]]; then
    echo "ERROR: release python not found or not executable: ${PYTHON_BIN}" >&2
    exit 2
fi

if [[ -z "${DISPLAY_VERSION}" ]]; then
    DISPLAY_VERSION="$("${PYTHON_BIN}" -c "import runpy, pathlib; print(runpy.run_path('${PROJECT_ROOT}/scripts/build_config.py')['load_build_config'](pathlib.Path('${PROJECT_ROOT}')).version)")"
fi

RELEASE_DIR="${OUT_DIR:-${PROJECT_ROOT}/dist/workpal-release/${EDITION}/${TARGET}/build-${BUILD_NO}}"
mkdir -p "${RELEASE_DIR}"

TARGET_KEY="wp-${EDITION}-kylin10-la1-deb"
PREPARE_ARGS=(
    prepare
    --edition "${EDITION}"
    --target-key "${TARGET_KEY}"
    --build-no "${BUILD_NO}"
    --display-version "${DISPLAY_VERSION}"
    --app-id "${APP_ID}"
    --out-dir "${RELEASE_DIR}"
    --signing-key "${SIGNING_KEY}"
    --key-id "${KEY_ID}"
    --signer "${SIGNER}"
    --trust-domain "${TRUST_DOMAIN}"
)
if [[ -n "${SOURCE_REF}" ]]; then
    PREPARE_ARGS+=(--source-ref "${SOURCE_REF}")
fi
if [[ -n "${API_BASE_URL}" ]]; then
    PREPARE_ARGS+=(--api-base-url "${API_BASE_URL}")
fi
if [[ -n "${PORTAL_URL}" ]]; then
    PREPARE_ARGS+=(--portal-url "${PORTAL_URL}")
fi
if [[ -n "${APT_SOURCE_URI}" ]]; then
    PREPARE_ARGS+=(--apt-source-uri "${APT_SOURCE_URI}")
fi
"${PYTHON_BIN}" -B "${PROJECT_ROOT}/scripts/workpal_release.py" "${PREPARE_ARGS[@]}" >/dev/null

readarray -t DERIVED < <("${PYTHON_BIN}" -c \
    'import json, sys; d = json.load(open(sys.argv[1], encoding="utf-8")); print(d["display_version"]); print(d["native_version"])' \
    "${RELEASE_DIR}/install-description.json")
export WORKPAL_DISPLAY_VERSION="${DERIVED[0]}"
export WORKPAL_NATIVE_VERSION="${DERIVED[1]}"
export WORKPAL_INSTALL_DESCRIPTION_DIR="${RELEASE_DIR}"
if [[ -n "${GENESIS_ENV_CONFIG_PATH}" ]]; then
    export GENESIS_ENV_CONFIG_PATH
fi

echo "==> Release build: edition=${EDITION} target=${TARGET} display=${WORKPAL_DISPLAY_VERSION} native=${WORKPAL_NATIVE_VERSION}"
bash "${PROJECT_ROOT}/packaging/linux/build.sh" --target "${TARGET}" --format deb "${BUILD_ARGS[@]}"

DEB_PATH="${PROJECT_ROOT}/dist/linux/${TARGET}/workpal_${WORKPAL_NATIVE_VERSION}_loongarch64-abi1.deb"
if [[ ! -f "${DEB_PATH}" ]]; then
    echo "ERROR: expected DEB artifact was not produced: ${DEB_PATH}" >&2
    exit 1
fi

"${PYTHON_BIN}" -B "${PROJECT_ROOT}/scripts/workpal_release.py" finalize \
    --out-dir "${RELEASE_DIR}" \
    --artifact "${DEB_PATH}" \
    --signing-key "${SIGNING_KEY}" \
    --key-id "${KEY_ID}" \
    --signer "${SIGNER}" \
    --publisher-kind package-manager \
    >/dev/null

"${PYTHON_BIN}" -B "${PROJECT_ROOT}/scripts/workpal_release.py" verify \
    --bundle "${RELEASE_DIR}" \
    --expected-target-key "${TARGET_KEY}" \
    --expected-edition "${EDITION}" >/dev/null

echo "==> Release bundle ready: ${RELEASE_DIR}"
ls -1 "${RELEASE_DIR}"
