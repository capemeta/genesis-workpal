#!/usr/bin/env bash
# Production desktop launcher for WorkPal on Linux (Kylin V10 / UOS / Ubuntu / Debian / openEuler).
set -euo pipefail

APP_HOME="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
RUNTIME_ENV_FILE="${APP_HOME}/resources/linux-runtime.env"

if [[ -f "${RUNTIME_ENV_FILE}" ]]; then
    # shellcheck disable=SC1090
    source "${RUNTIME_ENV_FILE}"
fi

# 1. Prepend bundled Node.js runtime so Playwright MCP & agent skills work without system Node.
if [[ -d "${APP_HOME}/resources/node-runtime/bin" ]]; then
    case ":${PATH:-}:" in
        *":${APP_HOME}/resources/node-runtime/bin:"*) ;;
        *) export PATH="${APP_HOME}/resources/node-runtime/bin:${PATH:-}" ;;
    esac
fi

# 2. Avoid Kylin KySec `file protect : on` write denial under ~/文档 by defaulting
#    projectless tasks to ~/WorkPal (users can still override via JIUWENSWARM_TASKS_DIR).
export JIUWENSWARM_TASKS_DIR="${JIUWENSWARM_TASKS_DIR:-${HOME}/WorkPal}"
export WORKBENCH_LOCAL_RUNTIME="${WORKBENCH_LOCAL_RUNTIME:-1}"

# 3. Ensure UTF-8 locale so Chinese paths/filenames and input methods behave cleanly.
if [[ -z "${LANG:-}" || "${LANG}" == "C" || "${LANG}" == "POSIX" ]]; then
    export LANG="zh_CN.UTF-8"
fi
if [[ -z "${LC_CTYPE:-}" || "${LC_CTYPE}" == "C" || "${LC_CTYPE}" == "POSIX" ]]; then
    export LC_CTYPE="${LANG}"
fi

# 4. Auto-detect running Linux IME daemon (Fcitx5 -> Fcitx -> IBus) when env vars are missing.
if [[ -z "${GTK_IM_MODULE:-}" || -z "${QT_IM_MODULE:-}" || -z "${XMODIFIERS:-}" ]]; then
    if pgrep -x fcitx5 >/dev/null 2>&1 || pgrep -x fcitx >/dev/null 2>&1; then
        export GTK_IM_MODULE="${GTK_IM_MODULE:-fcitx}"
        export QT_IM_MODULE="${QT_IM_MODULE:-fcitx}"
        export XMODIFIERS="${XMODIFIERS:-@im=fcitx}"
    elif pgrep -x ibus-daemon >/dev/null 2>&1; then
        export GTK_IM_MODULE="${GTK_IM_MODULE:-ibus}"
        export QT_IM_MODULE="${QT_IM_MODULE:-ibus}"
        export XMODIFIERS="${XMODIFIERS:-@im=ibus}"
    fi
fi

# 5. Assemble Electron flags (defaults come from target profile; allow user overrides).
EXTRA_FLAGS=()
if [[ -n "${WORKPAL_ELECTRON_EXTRA_FLAGS:-}" ]]; then
    # shellcheck disable=SC2206
    EXTRA_FLAGS=(${WORKPAL_ELECTRON_EXTRA_FLAGS})
fi

# Allow opting back into hardware GPU acceleration via WORKPAL_DISABLE_GPU=0
if [[ "${WORKPAL_DISABLE_GPU:-}" == "0" ]]; then
    FILTERED_FLAGS=()
    for flag in "${EXTRA_FLAGS[@]}"; do
        if [[ "${flag}" != "--disable-gpu" ]]; then
            FILTERED_FLAGS+=("${flag}")
        fi
    done
    EXTRA_FLAGS=("${FILTERED_FLAGS[@]}")
fi

if [[ -n "${WORKPAL_EXTRA_ARGS:-}" ]]; then
    # shellcheck disable=SC2206
    EXTRA_FLAGS+=(${WORKPAL_EXTRA_ARGS})
fi

exec "${APP_HOME}/workpal" "${EXTRA_FLAGS[@]}" "$@"
