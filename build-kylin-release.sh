#!/usr/bin/env bash
# WorkPal 龙芯架构（3A6000 / 银河麒麟 V10 SP1 2403 ABI 1.0, loongarch64-abi1）配置驱动发布打包入口
# 用法:
#   1. 按环境创建配置目录 packaging/profiles/<env>/ (如 local / test / prod):
#      cp packaging/release-config.example.json packaging/profiles/test/release-config.json
#      cp packaging/genesis-env.local.example.json packaging/profiles/test/genesis-env.json
#   2. 如尚未生成 Ed25519 发布签名私钥:
#      bash build-kylin-release.sh --init-key packaging/keys/test/workpal-release-ed25519.pem
#   3. 查看可用环境并执行发布打包:
#      bash build-kylin-release.sh --list-profiles
#      bash build-kylin-release.sh --profile test
#      bash build-kylin-release.sh --profile test --display-version 0.2.11 --build-no 2 --skip-pyinstaller
set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${PROJECT_ROOT}"

PYTHON_BIN="${WORKPAL_RELEASE_PYTHON:-${PROJECT_ROOT}/.venv/bin/python}"
if [[ ! -x "${PYTHON_BIN}" ]]; then
    if command -v python3 >/dev/null 2>&1; then
        PYTHON_BIN="$(command -v python3)"
    else
        echo "[ERROR] 未找到可用的 Python（${PROJECT_ROOT}/.venv/bin/python 或 python3）" >&2
        exit 1
    fi
fi

if [[ "${1:-}" == "--init-key" || "${1:-}" == "--list-profiles" ]]; then
    exec "${PYTHON_BIN}" -B "${PROJECT_ROOT}/scripts/run_workpal_release.py" "$@"
fi

exec "${PYTHON_BIN}" -B "${PROJECT_ROOT}/scripts/run_workpal_release.py" --platform kylin "$@"
