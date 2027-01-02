#!/usr/bin/env bash
# Stage 1: Build architecture-specific, package-format-agnostic Linux AppPayload.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/../../.." && pwd)"

TARGET_ID="${TARGET_ID:?TARGET_ID must be set by build.sh}"
BUILD_VERSION="${BUILD_VERSION:?BUILD_VERSION must be set by build.sh}"
BUILD_EXECUTABLE_NAME="${BUILD_EXECUTABLE_NAME:-workswarm}"
ELECTRON_DIR="${ELECTRON_DIR:?ELECTRON_DIR must be set}"
NODE_DIR="${NODE_DIR:?NODE_DIR must be set}"
PYTHON_BIN="${PYTHON_BIN:?PYTHON_BIN must be set}"
FRONTEND_DIST="${FRONTEND_DIST:-${PROJECT_ROOT}/jiuwenswarm/channels/web/frontend/dist}"
PAYLOAD_DIR="${PAYLOAD_DIR:-${PROJECT_ROOT}/build/linux/${TARGET_ID}/payload}"
PYINSTALLER_WORK_DIR="${PROJECT_ROOT}/build/linux/${TARGET_ID}/pyinstaller-work"
PYINSTALLER_DIST_DIR="${PROJECT_ROOT}/build/linux/${TARGET_ID}/pyinstaller-dist"
SKIP_PYINSTALLER="${SKIP_PYINSTALLER:-0}"
SKIP_MCP_INSTALL="${SKIP_MCP_INSTALL:-0}"
SKIP_BACKEND_VERIFY="${SKIP_BACKEND_VERIFY:-0}"

DESKTOP_DIR="${PROJECT_ROOT}/jiuwenswarm/channels/desktop/electron"
PUBLIC_GENESIS_DIR="${PROJECT_ROOT}/jiuwenswarm/channels/web/frontend/public/genesis"

echo "==> [Stage 1] Building Linux AppPayload for target=${TARGET_ID} version=${BUILD_VERSION}"

# 0. Sanity checks
if [[ ! -x "${PYTHON_BIN}" ]]; then
    echo "ERROR: Python binary not executable: ${PYTHON_BIN}" >&2
    exit 1
fi
if [[ ! -d "${ELECTRON_DIR}" || ! -x "${ELECTRON_DIR}/electron" ]]; then
    echo "ERROR: Electron directory missing or lacks ./electron binary: ${ELECTRON_DIR}" >&2
    exit 1
fi
if [[ ! -d "${NODE_DIR}" || ! -x "${NODE_DIR}/bin/node" ]]; then
    echo "ERROR: Node directory missing or lacks bin/node: ${NODE_DIR}" >&2
    exit 1
fi
if [[ ! -d "${FRONTEND_DIST}" || ! -f "${FRONTEND_DIST}/index.html" ]]; then
    echo "ERROR: Frontend dist missing index.html: ${FRONTEND_DIST}" >&2
    exit 1
fi

export PATH="${NODE_DIR}/bin:${PATH}"

# 1. Freeze Python backend with PyInstaller (isolated Linux spec)
BACKEND_DIST="${PYINSTALLER_DIST_DIR}/${BUILD_EXECUTABLE_NAME}"
if [[ "${SKIP_PYINSTALLER}" != "1" ]]; then
    echo "==> [1/5] Freezing Python backend via PyInstaller..."
    rm -rf "${PYINSTALLER_WORK_DIR}" "${PYINSTALLER_DIST_DIR}"
    WORKPAL_FRONTEND_DIST="${FRONTEND_DIST}" \
        "${PYTHON_BIN}" -m PyInstaller \
        --noconfirm \
        --clean \
        --workpath "${PYINSTALLER_WORK_DIR}" \
        --distpath "${PYINSTALLER_DIST_DIR}" \
        "${SCRIPT_DIR}/pyinstaller.spec"
else
    echo "==> [1/5] Reusing existing PyInstaller backend at ${BACKEND_DIST}"
fi

if [[ ! -x "${BACKEND_DIST}/${BUILD_EXECUTABLE_NAME}" ]]; then
    echo "ERROR: Frozen backend executable missing: ${BACKEND_DIST}/${BUILD_EXECUTABLE_NAME}" >&2
    exit 1
fi

# 2. Verify frozen backend & audit dynamic library dependencies
if [[ "${SKIP_BACKEND_VERIFY}" != "1" ]]; then
    echo "==> [2/5] Running frozen backend diagnostics & ELF ldd audit..."
    TMP_DOCTOR_JSON="${PYINSTALLER_WORK_DIR}/doctor-check.json"
    mkdir -p "${PYINSTALLER_WORK_DIR}"
    "${BACKEND_DIST}/${BUILD_EXECUTABLE_NAME}" --doctor --doctor-output "${TMP_DOCTOR_JSON}" || {
        echo "ERROR: frozen backend --doctor failed! Output:" >&2
        cat "${TMP_DOCTOR_JSON}" 2>/dev/null || true
        exit 1
    }

    echo "  Checking ldd on frozen backend executables..."
    for bin_file in "${BACKEND_DIST}/${BUILD_EXECUTABLE_NAME}" "${BACKEND_DIST}/openjiuwen-team-mcp"; do
        if [[ -x "${bin_file}" ]]; then
            if ldd "${bin_file}" | grep -i "not found"; then
                echo "ERROR: missing shared library detected in ${bin_file}" >&2
                exit 1
            fi
        fi
    done

    for verify_script in \
        verify_rsi_bundle.py \
        verify_gateway_extensions_bundle.py; do
        if [[ -f "${PROJECT_ROOT}/scripts/${verify_script}" ]]; then
            echo "  Running ${verify_script}..."
            "${BACKEND_DIST}/${BUILD_EXECUTABLE_NAME}" "${PROJECT_ROOT}/scripts/${verify_script}"
        fi
    done
else
    echo "==> [2/5] Skipping frozen backend verification (SKIP_BACKEND_VERIFY=1)"
fi

# 3. Assemble Electron shell payload
echo "==> [3/5] Assembling Electron runtime & app shell into ${PAYLOAD_DIR}..."
rm -rf "${PAYLOAD_DIR}"
mkdir -p "${PAYLOAD_DIR}"
cp -a "${ELECTRON_DIR}/." "${PAYLOAD_DIR}/"

# Rename binary electron -> workpal and drop default_app.asar so resources/app/main.cjs boots directly
mv "${PAYLOAD_DIR}/electron" "${PAYLOAD_DIR}/workpal"
chmod 0755 "${PAYLOAD_DIR}/workpal"
rm -f "${PAYLOAD_DIR}/resources/default_app.asar"

APP_DIR="${PAYLOAD_DIR}/resources/app"
mkdir -p "${APP_DIR}"

ELECTRON_SHELL_FILES=(
    main.cjs
    genesis_env.cjs
    auto_launch.cjs
    update_shutdown.cjs
    cdp_port.cjs
    browser_panels.cjs
    workbench_views.cjs
    workbench_targets.cjs
    workbench_observation.cjs
    workbench_handoff.cjs
    workbench_source.cjs
    workbench_observed_post.cjs
    workbench_recording.cjs
    workbench_automation_dom.cjs
    workbench_element_evidence.cjs
    workbench_session_preload.cjs
    app_market_windows.cjs
    app_market_resources.cjs
    browser_downloads.cjs
    browser_download_bubble.cjs
    share_image_export.cjs
    display_media_picker.cjs
    media_device_permissions.cjs
    preload.cjs
    application_presentation.cjs
    local_apps.cjs
    application_presentation_children.cjs
    application_transition.cjs
    presentation_preload.cjs
    target_mcp_wrapper.cjs
)
for f in "${ELECTRON_SHELL_FILES[@]}"; do
    cp "${DESKTOP_DIR}/${f}" "${APP_DIR}/${f}"
done

# WorkPal isolated desktop update module (identity / recovery state; P0 phase).
if [[ ! -d "${DESKTOP_DIR}/workpal_updates" ]]; then
    echo "ERROR: WorkPal desktop update module is missing: ${DESKTOP_DIR}/workpal_updates" >&2
    exit 1
fi
cp -a "${DESKTOP_DIR}/workpal_updates" "${APP_DIR}/workpal_updates"

# Workbench menu-navigation primitives are a directory module required by target_mcp_wrapper.cjs.
if [[ ! -d "${DESKTOP_DIR}/workbench_nav" ]]; then
    echo "ERROR: Workbench navigation module is missing: ${DESKTOP_DIR}/workbench_nav" >&2
    exit 1
fi
cp -a "${DESKTOP_DIR}/workbench_nav" "${APP_DIR}/workbench_nav"

if [[ -n "${WORKPAL_INSTALL_DESCRIPTION_DIR:-}" ]]; then
    mkdir -p "${APP_DIR}/workpal-update"
    for update_file in install-description.json install-description.sig.json trust.json; do
        if [[ ! -f "${WORKPAL_INSTALL_DESCRIPTION_DIR}/${update_file}" ]]; then
            echo "ERROR: WorkPal install description input missing: ${WORKPAL_INSTALL_DESCRIPTION_DIR}/${update_file}" >&2
            exit 1
        fi
        cp "${WORKPAL_INSTALL_DESCRIPTION_DIR}/${update_file}" "${APP_DIR}/workpal-update/${update_file}"
    done
fi

if [[ -n "${GENESIS_ENV_CONFIG_PATH:-}" ]]; then
    if [[ ! -f "${GENESIS_ENV_CONFIG_PATH}" ]]; then
        echo "ERROR: Genesis packaged environment config file not found: ${GENESIS_ENV_CONFIG_PATH}" >&2
        exit 1
    fi
    "${PYTHON_BIN:-python3}" "$PROJECT_ROOT/scripts/bundle_genesis_env.py" "$GENESIS_ENV_CONFIG_PATH" "$APP_DIR"
    echo "  Bundled genesis-env.json from ${GENESIS_ENV_CONFIG_PATH}"
fi

WORKPAL_DEFAULTS_SRC="${WORKPAL_DEFAULTS_PATH:-${PROJECT_ROOT}/jiuwenswarm/resources/workpal-defaults.json}"
if [[ -f "${WORKPAL_DEFAULTS_SRC}" ]]; then
    cp "${WORKPAL_DEFAULTS_SRC}" "${APP_DIR}/workpal-defaults.json"
    echo "  Bundled workpal-defaults.json from ${WORKPAL_DEFAULTS_SRC}"
fi

# Copy icons & loading logo
cp "${PUBLIC_GENESIS_DIR}/logo@128x128.png" "${APP_DIR}/logo.png"
if [[ -f "${PUBLIC_GENESIS_DIR}/favicon.svg" ]]; then
    cp "${PUBLIC_GENESIS_DIR}/favicon.svg" "${APP_DIR}/logo.svg"
fi

# Copy frontend dist into Electron resources/app/dist
cp -a "${FRONTEND_DIST}" "${APP_DIR}/dist"

# 4. Copy frozen backend & bundled Node.js runtime
echo "==> [4/5] Copying frozen backend & bundled Node.js runtime..."
mkdir -p "${PAYLOAD_DIR}/resources/backend"
cp -a "${BACKEND_DIST}/." "${PAYLOAD_DIR}/resources/backend/"

mkdir -p "${PAYLOAD_DIR}/resources/node-runtime"
cp -a "${NODE_DIR}/bin" "${PAYLOAD_DIR}/resources/node-runtime/"
if [[ -d "${NODE_DIR}/lib" ]]; then
    cp -a "${NODE_DIR}/lib" "${PAYLOAD_DIR}/resources/node-runtime/"
fi
chmod +x "${PAYLOAD_DIR}/resources/node-runtime/bin/"*

# Install pinned @playwright/mcp inside resources/app so packaged browser agents stay offline-ready
MCP_PACKAGE_SPEC="$(sed -n "s/^const PLAYWRIGHT_MCP_PACKAGE = '\([^']*\)';/\1/p" "${DESKTOP_DIR}/main.cjs")"
MCP_PACKAGE_NAME="${MCP_PACKAGE_SPEC%@*}"
MCP_PACKAGE_VERSION="${MCP_PACKAGE_SPEC##*@}"
if [[ -z "${MCP_PACKAGE_SPEC}" || "${MCP_PACKAGE_NAME}" == "${MCP_PACKAGE_SPEC}" || -z "${MCP_PACKAGE_VERSION}" ]]; then
    echo "ERROR: failed to parse PLAYWRIGHT_MCP_PACKAGE from main.cjs" >&2
    exit 1
fi

cat > "${APP_DIR}/package.json" <<PKGJSON
{
  "name": "jiuwenswarm-electron",
  "version": "${BUILD_VERSION}",
  "private": true,
  "main": "main.cjs",
  "dependencies": {
    "${MCP_PACKAGE_NAME}": "${MCP_PACKAGE_VERSION}"
  }
}
PKGJSON

if [[ "${SKIP_MCP_INSTALL}" != "1" ]]; then
    echo "  Installing bundled MCP runtime (${MCP_PACKAGE_SPEC})..."
    (
        cd "${APP_DIR}"
        npm install --omit=dev --no-audit --no-fund
    )
    if [[ ! -f "${APP_DIR}/node_modules/@playwright/mcp/cli.js" ]]; then
        echo "ERROR: bundled @playwright/mcp/cli.js missing after npm install" >&2
        exit 1
    fi
else
    echo "  Skipping npm install of @playwright/mcp (SKIP_MCP_INSTALL=1)"
fi

# 5. Write launcher script & target runtime environment file
echo "==> [5/5] Writing Linux launcher & validating payload completeness..."
cp "${SCRIPT_DIR}/assets/workpal-launcher.sh" "${PAYLOAD_DIR}/workpal-launcher.sh"
chmod 0755 "${PAYLOAD_DIR}/workpal-launcher.sh"

cat > "${PAYLOAD_DIR}/resources/linux-runtime.env" <<RTENV
# Auto-generated by packaging/linux/common/build-payload.sh for target ${TARGET_ID}
WORKPAL_TARGET_ID="${TARGET_ID}"
WORKPAL_ELECTRON_EXTRA_FLAGS="${WORKPAL_ELECTRON_EXTRA_FLAGS:-}"
RTENV

REQUIRED_PAYLOAD_PATHS=(
    "workpal"
    "workpal-launcher.sh"
    "resources/linux-runtime.env"
    "resources/app/main.cjs"
    "resources/app/genesis_env.cjs"
    "resources/app/auto_launch.cjs"
    "resources/app/browser_panels.cjs"
    "resources/app/workbench_views.cjs"
    "resources/app/workbench_targets.cjs"
    "resources/app/target_mcp_wrapper.cjs"
    "resources/app/workbench_observation.cjs"
    "resources/app/workbench_handoff.cjs"
    "resources/app/workbench_source.cjs"
    "resources/app/workbench_observed_post.cjs"
    "resources/app/workbench_recording.cjs"
    "resources/app/workbench_automation_dom.cjs"
    "resources/app/workbench_element_evidence.cjs"
    "resources/app/local_apps.cjs"
    "resources/app/preload.cjs"
    "resources/app/package.json"
    "resources/app/workpal_updates/index.cjs"
    "resources/app/workpal_updates/identity.cjs"
    "resources/app/workpal_updates/service.cjs"
    "resources/app/workpal_updates/platform.cjs"
    "resources/app/workpal_updates/verification.cjs"
    "resources/app/workpal_updates/ipc.cjs"
    "resources/app/workpal_updates/package.json"
    "resources/app/workbench_nav/index.cjs"
    "resources/app/workbench_nav/scan.cjs"
    "resources/app/workbench_nav/scan_dom.cjs"
    "resources/app/workbench_nav/act.cjs"
    "resources/app/workbench_nav/verify.cjs"
    "resources/app/workbench_nav/shot.cjs"
    "resources/app/workbench_nav/safety.cjs"
    "resources/app/logo.png"
    "resources/app/dist/index.html"
    "resources/backend/${BUILD_EXECUTABLE_NAME}"
    "resources/node-runtime/bin/node"
)
for rel in "${REQUIRED_PAYLOAD_PATHS[@]}"; do
    if [[ ! -e "${PAYLOAD_DIR}/${rel}" ]]; then
        echo "ERROR: required payload path missing: ${PAYLOAD_DIR}/${rel}" >&2
        exit 1
    fi
done
if [[ -n "${WORKPAL_INSTALL_DESCRIPTION_DIR:-}" ]]; then
    for rel in         "resources/app/workpal-update/install-description.json"         "resources/app/workpal-update/install-description.sig.json"         "resources/app/workpal-update/trust.json"; do
        if [[ ! -e "${PAYLOAD_DIR}/${rel}" ]]; then
            echo "ERROR: required release payload path missing: ${PAYLOAD_DIR}/${rel}" >&2
            exit 1
        fi
    done
fi

echo "==> [Stage 1] Payload ready: ${PAYLOAD_DIR} ($(du -sh "${PAYLOAD_DIR}" | awk '{print $1}'))"
