#!/usr/bin/env bash
# Stage 2 (RPM): Wrap Stage 1 Linux AppPayload into an .rpm installer via rpmbuild.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/../../../.." && pwd)"
COMMON_ASSETS_DIR="${PROJECT_ROOT}/packaging/linux/common/assets"
PUBLIC_GENESIS_DIR="${PROJECT_ROOT}/jiuwenswarm/channels/web/frontend/public/genesis"

TARGET_ID="${TARGET_ID:?TARGET_ID must be set}"
TARGET_DISPLAY_NAME="${TARGET_DISPLAY_NAME:-${TARGET_ID}}"
BUILD_VERSION="${BUILD_VERSION:?BUILD_VERSION must be set}"
RPM_ARCH="${RPM_ARCH:?RPM_ARCH must be set}"
RPM_REQUIRES="${RPM_REQUIRES:-gtk3, nss, alsa-lib}"
PAYLOAD_DIR="${PAYLOAD_DIR:?PAYLOAD_DIR must be set}"

RPM_TOPDIR="${PROJECT_ROOT}/build/linux/${TARGET_ID}/rpmbuild"
OUT_DIR="${PROJECT_ROOT}/dist/linux/${TARGET_ID}"

if ! command -v rpmbuild >/dev/null 2>&1; then
    echo "ERROR: rpmbuild not found. Install rpm-build (RPM distros) or rpm (Debian/Kylin)." >&2
    exit 1
fi

echo "==> [Stage 2 / RPM] Staging RPM package for target=${TARGET_ID} (Arch: ${RPM_ARCH})..."

rm -rf "${RPM_TOPDIR}"
mkdir -p "${RPM_TOPDIR}"/{BUILD,RPMS,SOURCES,SPECS,SRPMS}

SPEC_FILE="${RPM_TOPDIR}/SPECS/workpal.spec"
sed \
    -e "s|@VERSION@|${BUILD_VERSION}|g" \
    -e "s|@RPM_ARCH@|${RPM_ARCH}|g" \
    -e "s|@RPM_REQUIRES@|${RPM_REQUIRES}|g" \
    -e "s|@TARGET_DISPLAY_NAME@|${TARGET_DISPLAY_NAME}|g" \
    -e "s|@PAYLOAD_DIR@|${PAYLOAD_DIR}|g" \
    -e "s|@DESKTOP_FILE@|${COMMON_ASSETS_DIR}/workpal.desktop|g" \
    -e "s|@ICON_DIR@|${PUBLIC_GENESIS_DIR}|g" \
    "${SCRIPT_DIR}/workpal.spec.tpl" > "${SPEC_FILE}"

rpmbuild \
    --define "_topdir ${RPM_TOPDIR}" \
    --target "${RPM_ARCH}" \
    -bb "${SPEC_FILE}"

mkdir -p "${OUT_DIR}"
BUILT_RPM="$(find "${RPM_TOPDIR}/RPMS" -name '*.rpm' | head -n 1)"
if [[ -z "${BUILT_RPM}" || ! -f "${BUILT_RPM}" ]]; then
    echo "ERROR: rpmbuild did not produce an .rpm artifact under ${RPM_TOPDIR}/RPMS" >&2
    exit 1
fi

OUT_RPM="${OUT_DIR}/workpal-${BUILD_VERSION}-1.${RPM_ARCH}.rpm"
cp "${BUILT_RPM}" "${OUT_RPM}"

echo "==> [Stage 2 / RPM] Built: ${OUT_RPM} ($(du -sh "${OUT_RPM}" | awk '{print $1}'))"
sha256sum "${OUT_RPM}" | tee "${OUT_RPM}.sha256"
