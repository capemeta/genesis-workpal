#!/usr/bin/env bash
# Stage 2 (DEB): Wrap Stage 1 Linux AppPayload into a .deb installer via dpkg-deb.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/../../../.." && pwd)"
COMMON_ASSETS_DIR="${PROJECT_ROOT}/packaging/linux/common/assets"
PUBLIC_GENESIS_DIR="${PROJECT_ROOT}/jiuwenswarm/channels/web/frontend/public/genesis"

TARGET_ID="${TARGET_ID:?TARGET_ID must be set}"
TARGET_DISPLAY_NAME="${TARGET_DISPLAY_NAME:-${TARGET_ID}}"
BUILD_VERSION="${BUILD_VERSION:?BUILD_VERSION must be set}"
PACKAGE_VERSION="${WORKPAL_NATIVE_VERSION:-${BUILD_VERSION}}"
DEB_ARCH="${DEB_ARCH:?DEB_ARCH must be set}"
DEB_DEPENDS="${DEB_DEPENDS:-libc6}"
PACKAGE_ARCH_TAG="${PACKAGE_ARCH_TAG:-${TARGET_ID}}"
PAYLOAD_DIR="${PAYLOAD_DIR:?PAYLOAD_DIR must be set}"

STAGE_DIR="${PROJECT_ROOT}/build/linux/${TARGET_ID}/deb-root"
OUT_DIR="${PROJECT_ROOT}/dist/linux/${TARGET_ID}"
OUT_DEB="${OUT_DIR}/workpal_${PACKAGE_VERSION}_${PACKAGE_ARCH_TAG}.deb"

echo "==> [Stage 2 / DEB] Staging Debian package for target=${TARGET_ID} (Architecture: ${DEB_ARCH})..."

rm -rf "${STAGE_DIR}"
mkdir -p \
    "${STAGE_DIR}/DEBIAN" \
    "${STAGE_DIR}/opt/workpal" \
    "${STAGE_DIR}/usr/bin" \
    "${STAGE_DIR}/usr/share/applications"

# Copy Stage 1 AppPayload into /opt/workpal
cp -a "${PAYLOAD_DIR}/." "${STAGE_DIR}/opt/workpal/"

# Symlink /usr/bin/workpal -> /opt/workpal/workpal-launcher.sh
ln -s /opt/workpal/workpal-launcher.sh "${STAGE_DIR}/usr/bin/workpal"

# Desktop entry
cp "${COMMON_ASSETS_DIR}/workpal.desktop" "${STAGE_DIR}/usr/share/applications/workpal.desktop"
chmod 0644 "${STAGE_DIR}/usr/share/applications/workpal.desktop"

# Hicolor icons (32, 48, 64, 128)
for size in 32 48 64 128; do
    src_icon="${PUBLIC_GENESIS_DIR}/logo@${size}x${size}.png"
    if [[ -f "${src_icon}" ]]; then
        icon_dir="${STAGE_DIR}/usr/share/icons/hicolor/${size}x${size}/apps"
        mkdir -p "${icon_dir}"
        cp "${src_icon}" "${icon_dir}/workpal.png"
        chmod 0644 "${icon_dir}/workpal.png"
    fi
done

# Compute Installed-Size in KiB
INSTALLED_SIZE="$(du -sk "${STAGE_DIR}/opt" "${STAGE_DIR}/usr" | awk '{s+=$1} END {print s}')"

# Render DEBIAN/control
sed \
    -e "s|@VERSION@|${PACKAGE_VERSION}|g" \
    -e "s|@DEB_ARCH@|${DEB_ARCH}|g" \
    -e "s|@INSTALLED_SIZE@|${INSTALLED_SIZE}|g" \
    -e "s|@DEB_DEPENDS@|${DEB_DEPENDS}|g" \
    -e "s|@TARGET_DISPLAY_NAME@|${TARGET_DISPLAY_NAME}|g" \
    "${SCRIPT_DIR}/control.tpl" > "${STAGE_DIR}/DEBIAN/control"
chmod 0644 "${STAGE_DIR}/DEBIAN/control"

cp "${SCRIPT_DIR}/postinst" "${STAGE_DIR}/DEBIAN/postinst"
cp "${SCRIPT_DIR}/prerm" "${STAGE_DIR}/DEBIAN/prerm"
chmod 0755 "${STAGE_DIR}/DEBIAN/postinst" "${STAGE_DIR}/DEBIAN/prerm"

mkdir -p "${OUT_DIR}"
rm -f "${OUT_DEB}"

DPKG_FLAGS=()
if dpkg-deb --help 2>&1 | grep -q -- '--root-owner-group'; then
    DPKG_FLAGS+=(--root-owner-group)
fi

# Use gzip compression for broad compatibility across Kylin V10 / Debian / Ubuntu dpkg versions.
dpkg-deb -Zgzip "${DPKG_FLAGS[@]}" --build "${STAGE_DIR}" "${OUT_DEB}"

echo "==> [Stage 2 / DEB] Built: ${OUT_DEB} ($(du -sh "${OUT_DEB}" | awk '{print $1}'))"
sha256sum "${OUT_DEB}" | tee "${OUT_DEB}.sha256"
