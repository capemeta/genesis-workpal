# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Windows Git Bash fast execution, POSIX routing, and UTF-8 output decoding.

On Windows, openjiuwen's ``ShellOperation`` has three friction points:
1. It spawns Git Bash with ``-lc`` (login shell) for every command, executing
   ``/etc/profile`` and ``/etc/profile.d/*.sh`` on every invocation (~1-3s).
2. Its ``ShellType.AUTO`` POSIX detector omits common Bash constructs such as
   ``export``, ``unset``, and heredocs (``<<`` / ``<<-`` / ``<<<``), routing
   them to ``cmd.exe`` where they fail immediately.
3. On non-UTF-8 Windows locales (e.g. ``cp936``/GBK), it injects
   ``LANG=C.GBK`` and decodes all subprocess stdout/stderr as GBK, garbling
   UTF-8 CLI tools (e.g. Rust/Node/Python CLIs) into mojibake.

This module patches ``ShellOperation`` and ``OperationUtils.create_handler``
on Windows (``os.name == "nt"``) only:
- Linux and macOS are left completely untouched (no-op).
- WSL ``bash.exe`` paths are left untouched.
- Setting ``JIUWENSWARM_WINDOWS_BASH_LOGIN=1`` restores ``-lc``.
- Setting ``JIUWENSWARM_WINDOWS_DISABLE_UTF8_PATCH=1`` disables UTF-8 env
  injection and UTF-8-first output decoding.
- For Git Bash / MSYS2 on Windows, commands run with ``-c`` instead of ``-lc``
  with a cached login PATH delta.
- Subprocess output for patched ``ShellOperation`` processes decodes UTF-8
  first (per line on mixed output) and falls back to the system encoding
  (e.g. ``cp936``) when bytes are not valid UTF-8, preserving native ``cmd``
  messages while eliminating UTF-8 mojibake.
"""

from __future__ import annotations

import asyncio
import codecs
import contextvars
import logging
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any
from weakref import WeakSet

logger = logging.getLogger(__name__)

_LOGIN_OPT_OUT_ENV = "JIUWENSWARM_WINDOWS_BASH_LOGIN"
_UTF8_OPT_OUT_ENV = "JIUWENSWARM_WINDOWS_DISABLE_UTF8_PATCH"
_PROCESS_SUSPEND_RESUME = 0x0800
_PROBE_TIMEOUT_SECONDS = 8.0
_PROBE_FAILURE_RETRY_SECONDS = 60.0
_MAX_CACHE_ENTRIES = 64
_PATH_SENTINEL_BEGIN = "__JW_PATH_BEGIN__"
_PATH_SENTINEL_END = "__JW_PATH_END__"
_PROFILE_FILENAMES = (".bash_profile", ".bash_login", ".profile")
_CODEC_PREFIX = "jw_win_utf8_fallback_"
_STREAM_FLUSH_BUFFER_BYTES = 4096
_PS_UTF8_PREFIX = (
    "$OutputEncoding=[System.Text.UTF8Encoding]::new($false); "
    "try{[Console]::OutputEncoding=$OutputEncoding}catch{}; "
    "try{[Console]::InputEncoding=$OutputEncoding}catch{}\n"
)
_PS_PARAM_START_RE = re.compile(r"^\s*(?:#[^\r\n]*\r?\n\s*)*param\s*\(", re.IGNORECASE)

# POSIX/Bash built-ins and utilities that cmd.exe cannot run. Commands shared
# with cmd.exe (such as ``set``, ``echo``, ``cd``, ``dir``, ``type``) are
# intentionally excluded so native cmd invocations are not hijacked.
_EXTRA_POSIX_COMMANDS = frozenset({
    "export",
    "unset",
    "source",
    "alias",
    "printf",
    "test",
    "[",
    "[[",
    "tr",
    "tee",
    "xargs",
    "realpath",
    "dirname",
    "basename",
    "mktemp",
    "env",
    "sleep",
})
_HEREDOC_BARE_WORD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*[ \t]*(?:\r?\n)")
_HEREDOC_QUOTED_DELIM_RE = re.compile(r"(?:'[^'\r\n]+'|\"[^\"\r\n]+\"|\\[^\s\r\n]+)")

# PowerShell-only cmdlets missed by openjiuwen's AUTO detector. Matched only as
# standalone segment base commands so quoted string arguments like
# ``echo "Out-String"`` are never hijacked.
_EXTRA_POWERSHELL_COMMANDS = frozenset({
    "add-content",
    "compress-archive",
    "convertfrom-json",
    "convertto-json",
    "copy-item",
    "expand-archive",
    "export-csv",
    "get-content",
    "get-item",
    "get-nettcpconnection",
    "get-process",
    "group-object",
    "import-csv",
    "measure-object",
    "move-item",
    "new-item",
    "new-object",
    "out-null",
    "out-string",
    "select-string",
    "set-content",
    "sort-object",
    "start-sleep",
    "stop-process",
    "write-host",
    "write-output",
})
_PS_STATIC_TYPE_RE = re.compile(r"\[[A-Za-z_][A-Za-z0-9_.]*\]::")

_force_login_ctx: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "_jiuwenswarm_windows_bash_force_login",
    default=False,
)
_disable_utf8_ctx: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "_jiuwenswarm_windows_disable_utf8",
    default=False,
)

_installed = False
_codec_registered = False
_install_lock = threading.Lock()
_originals: dict[str, Any] = {}
_managed_processes: WeakSet[Any] = WeakSet()

# Cache keyed by (normalized_bash_exe, home_dir, profile_mtime_fingerprint)
# -> (prepended_dirs, appended_dirs).
_path_diff_cache: dict[tuple[str, str, tuple[tuple[str, int, int], ...]], tuple[tuple[str, ...], tuple[str, ...]]] = {}
_path_diff_fail_until: dict[tuple[str, str, tuple[tuple[str, int, int], ...]], float] = {}
_path_diff_cache_lock = threading.Lock()
_async_probe_locks: dict[int, asyncio.Lock] = {}
_async_probe_locks_guard = threading.Lock()


def _is_truthy_env(value: str | None) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def _login_shell_forced(env: dict[str, str] | None = None) -> bool:
    """Return True when the caller or process explicitly requested ``-lc``."""
    raw = None
    if env is not None:
        raw = _get_env_ci(env, _LOGIN_OPT_OUT_ENV)
    if raw is None:
        raw = os.environ.get(_LOGIN_OPT_OUT_ENV)
    return _is_truthy_env(raw)


def _utf8_patch_disabled(env: dict[str, str] | None = None) -> bool:
    """Return True when UTF-8 env/decoding normalization is explicitly disabled."""
    raw = None
    if env is not None:
        raw = _get_env_ci(env, _UTF8_OPT_OUT_ENV)
    if raw is None:
        raw = os.environ.get(_UTF8_OPT_OUT_ENV)
    return _is_truthy_env(raw)


def _is_wsl_bash(executable: str) -> bool:
    """Return True for Windows Subsystem for Linux launcher paths."""
    normalized = str(executable or "").replace("/", "\\").lower()
    return (
        normalized.endswith("\\system32\\bash.exe")
        or normalized.endswith("\\sysnative\\bash.exe")
        or "\\windowsapps\\" in normalized
    )


def _get_env_ci(env: dict[str, str], target_key: str) -> str | None:
    target_lower = target_key.lower()
    for key, value in env.items():
        if key.lower() == target_lower:
            return value
    return None


def _find_env_key_ci(env: dict[str, str], target_key: str) -> str | None:
    target_lower = target_key.lower()
    for key in env:
        if key.lower() == target_lower:
            return key
    return None


def _windows_native_codepage_encoding() -> str | None:
    """Return the Windows console OEM/ANSI codepage (e.g. ``cp936``), unaffected by PYTHONUTF8."""
    if os.name != "nt":
        return None
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        for fn_name in ("GetOEMCP", "GetACP"):
            getter = getattr(kernel32, fn_name, None)
            if callable(getter):
                cp = int(getter())
                if cp > 0 and cp != 65001:
                    candidate = f"cp{cp}"
                    codecs.lookup(candidate)
                    return candidate
    except Exception:  # noqa: BLE001
        return None
    return None


def _is_utf8_encoding_name(encoding: str | None) -> bool:
    if not encoding:
        return True
    try:
        return codecs.lookup(encoding).name == "utf-8"
    except LookupError:
        return encoding.strip().lower() in {"utf-8", "utf8", "utf_8"}


def _decode_utf8_or_fallback(
    data: bytes,
    fallback_encoding: str,
    errors: str = "replace",
) -> str:
    """Decode *data* as strict UTF-8, falling back line-by-line to *fallback_encoding*.

    Fast-paths pure UTF-8 output in one call; on mixed output (e.g. UTF-8 CLI
    stdout interleaved with GBK cmd.exe diagnostics), decodes each line
    independently so neither encoding turns into mojibake.
    """
    if not data:
        return ""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    parts: list[str] = []
    for line in data.splitlines(keepends=True):
        try:
            parts.append(line.decode("utf-8"))
        except UnicodeDecodeError:
            parts.append(line.decode(fallback_encoding, errors=errors))
    return "".join(parts)


def _safe_utf8_split_index(buf: bytearray) -> int:
    """Return a byte index that avoids splitting a trailing incomplete UTF-8 sequence."""
    length = len(buf)
    if length == 0:
        return 0
    # Inspect up to the last 3 bytes (max incomplete prefix of a 4-byte UTF-8 char).
    start = max(0, length - 3)
    for pos in range(length - 1, start - 1, -1):
        byte = buf[pos]
        if (byte & 0x80) == 0:
            # ASCII byte terminates any preceding sequence.
            return pos + 1
        if (byte & 0xC0) != 0x80:
            # Found a UTF-8 leading byte; check if its full sequence is present.
            if (byte & 0xE0) == 0xC0:
                expected = 2
            elif (byte & 0xF0) == 0xE0:
                expected = 3
            elif (byte & 0xF8) == 0xF0:
                expected = 4
            else:
                # Not a valid UTF-8 starter (likely GBK); flush all bytes.
                return length
            if length - pos < expected:
                return pos
            return length
    return length


def _make_utf8_fallback_codec_info(fallback_encoding: str) -> codecs.CodecInfo:
    """Create a CodecInfo whose decoder tries UTF-8 first and falls back to *fallback_encoding*."""
    fallback_info = codecs.lookup(fallback_encoding)
    normalized_fallback = fallback_info.name

    def _encode(text: str, errors: str = "strict") -> tuple[bytes, int]:
        return fallback_info.encode(text, errors)

    def _decode(data: bytes, errors: str = "replace") -> tuple[str, int]:
        raw = bytes(data)
        return _decode_utf8_or_fallback(raw, normalized_fallback, errors=errors), len(raw)

    class _IncrementalDecoder(codecs.IncrementalDecoder):
        def __init__(self, errors: str = "replace") -> None:
            super().__init__(errors)
            self._buffer = bytearray()

        def decode(self, input: bytes, final: bool = False) -> str:  # noqa: A002
            if input:
                self._buffer.extend(input)
            if not self._buffer:
                return ""
            if final:
                raw = bytes(self._buffer)
                self._buffer.clear()
                return _decode_utf8_or_fallback(raw, normalized_fallback, errors=self.errors)
            newline_idx = self._buffer.rfind(b"\n")
            if newline_idx >= 0:
                cut = newline_idx + 1
                head = bytes(self._buffer[:cut])
                del self._buffer[:cut]
                return _decode_utf8_or_fallback(head, normalized_fallback, errors=self.errors)
            if len(self._buffer) >= _STREAM_FLUSH_BUFFER_BYTES:
                cut = _safe_utf8_split_index(self._buffer)
                if cut > 0:
                    head = bytes(self._buffer[:cut])
                    del self._buffer[:cut]
                    return _decode_utf8_or_fallback(head, normalized_fallback, errors=self.errors)
            return ""

        def reset(self) -> None:
            self._buffer.clear()

        def getstate(self) -> tuple[bytes, int]:
            return bytes(self._buffer), 0

        def setstate(self, state: tuple[bytes, int]) -> None:
            buf, _ = state
            self._buffer = bytearray(buf)

    class _StreamReader(codecs.StreamReader):
        def decode(self, data: bytes, errors: str = "replace") -> tuple[str, int]:
            return _decode(data, errors)

    class _StreamWriter(codecs.StreamWriter):
        def encode(self, text: str, errors: str = "strict") -> tuple[bytes, int]:
            return _encode(text, errors)

    return codecs.CodecInfo(
        name=f"{_CODEC_PREFIX}{normalized_fallback}",
        encode=_encode,
        decode=_decode,
        incrementalencoder=fallback_info.incrementalencoder,
        incrementaldecoder=_IncrementalDecoder,
        streamreader=_StreamReader,
        streamwriter=_StreamWriter,
    )


def _search_utf8_fallback_codec(name: str) -> codecs.CodecInfo | None:
    normalized = name.lower().replace("-", "_")
    if not normalized.startswith(_CODEC_PREFIX):
        return None
    fallback = normalized[len(_CODEC_PREFIX):]
    if not fallback:
        return None
    try:
        return _make_utf8_fallback_codec_info(fallback)
    except LookupError:
        return None


def _ensure_utf8_fallback_codec_registered() -> None:
    global _codec_registered
    if _codec_registered:
        return
    codecs.register(_search_utf8_fallback_codec)
    _codec_registered = True


def _utf8_fallback_codec_name(encoding: str | None) -> str:
    """Map a non-UTF-8 Windows encoding name to its UTF-8-first fallback codec."""
    if _is_utf8_encoding_name(encoding):
        return encoding or "utf-8"
    _ensure_utf8_fallback_codec_registered()
    try:
        normalized = codecs.lookup(str(encoding)).name.lower().replace("-", "_")
    except LookupError:
        return str(encoding)
    return f"{_CODEC_PREFIX}{normalized}"


def _has_unquoted_heredoc(command: str) -> bool:
    """Return True when *command* contains a Bash heredoc/here-string outside quotes."""
    if "<<" not in command:
        return False
    quote: str | None = None
    index = 0
    length = len(command)
    while index < length:
        ch = command[index]
        if quote == "'":
            if ch == "'":
                quote = None
            index += 1
            continue
        if quote == '"':
            if ch == "\\" and index + 1 < length:
                index += 2
                continue
            if ch == '"':
                quote = None
            index += 1
            continue
        if ch == "\\" and index + 1 < length:
            index += 2
            continue
        if ch in {"'", '"'}:
            quote = ch
            index += 1
            continue
        if ch == "<" and index + 1 < length and command[index + 1] == "<":
            # Bash here-string `<<<` is never valid in cmd.exe.
            if index + 2 < length and command[index + 2] == "<":
                return True
            pos = index + 2
            if pos < length and command[pos] == "-":
                pos += 1
            while pos < length and command[pos] in {" ", "\t"}:
                pos += 1
            remainder = command[pos:]
            if _HEREDOC_QUOTED_DELIM_RE.match(remainder):
                return True
            if _HEREDOC_BARE_WORD_RE.match(remainder):
                return True
            index += 2
            continue
        index += 1
    return False


def _has_unquoted_ps_static_type(command: str) -> bool:
    """Return True when *command* contains a PowerShell ``[Type]::`` call outside quotes."""
    if "]::" not in command:
        return False
    unquoted: list[str] = []
    quote: str | None = None
    index = 0
    length = len(command)
    while index < length:
        ch = command[index]
        if quote == "'":
            if ch == "'":
                quote = None
            index += 1
            continue
        if quote == '"':
            if ch == "`" and index + 1 < length:
                index += 2
                continue
            if ch == '"':
                quote = None
            index += 1
            continue
        if ch in {"'", '"'}:
            quote = ch
            unquoted.append(" ")
            index += 1
            continue
        unquoted.append(ch)
        index += 1
    return bool(_PS_STATIC_TYPE_RE.search("".join(unquoted)))


def _looks_like_extra_powershell(command: str) -> bool:
    """Detect PowerShell-only syntax missed by openjiuwen's AUTO detector.

    Matches only constructs that are invalid or non-existent in ``cmd.exe``:
    - PowerShell Verb-Noun cmdlets as segment base commands (e.g. ``| Out-String``,
      ``Start-Sleep``, ``ConvertFrom-Json``);
    - PowerShell call operator ``& "..."`` / ``& '...'`` at the start of a segment
      (excluding ``&&``);
    - Unquoted .NET static member syntax ``[System.IO.File]::ReadAllText(...)``.
    """
    if not command or not command.strip():
        return False
    if _has_unquoted_ps_static_type(command):
        return True
    try:
        from openjiuwen.core.sys_operation.local.shell_operation import (
            _segment_base_command,
            _split_shell_segments,
        )
    except ImportError:
        return False

    for segment in _split_shell_segments(command):
        stripped = segment.lstrip()
        if stripped.startswith("&") and not stripped.startswith("&&"):
            rest = stripped[1:]
            if not rest or rest[0].isspace() or rest[0] in {'"', "'"}:
                return True
        if _segment_base_command(segment) in _EXTRA_POWERSHELL_COMMANDS:
            return True
    return False


def _looks_like_extra_posix(command: str) -> bool:
    """Detect POSIX/Bash commands and heredocs missed by openjiuwen's AUTO detector."""
    if not command or not command.strip():
        return False
    try:
        from openjiuwen.core.sys_operation.local.shell_operation import (
            _looks_like_powershell,
            _segment_base_command,
            _split_shell_segments,
        )
    except ImportError:
        return _has_unquoted_heredoc(command)

    if _looks_like_powershell(command) or _looks_like_extra_powershell(command):
        return False
    if _has_unquoted_heredoc(command):
        return True
    return any(
        _segment_base_command(segment) in _EXTRA_POSIX_COMMANDS
        for segment in _split_shell_segments(command)
    )


def _prepare_windows_utf8_env(
    env: dict[str, str],
    *,
    is_git_bash: bool,
    system_encoding: str | None = None,
    disable_utf8_patch: bool | None = None,
) -> dict[str, str]:
    """Normalize UTF-8 environment variables for Windows subprocesses without clobbering user overrides."""
    disabled = _utf8_patch_disabled(env) if disable_utf8_patch is None else disable_utf8_patch
    if disabled:
        return env

    updates: dict[str, str] = {}
    if _get_env_ci(env, "PYTHONUTF8") is None:
        updates["PYTHONUTF8"] = "1"
    if _get_env_ci(env, "PYTHONIOENCODING") is None:
        updates["PYTHONIOENCODING"] = "utf-8"

    if is_git_bash:
        lang_key = _find_env_key_ci(env, "LANG")
        current_lang = env.get(lang_key) if lang_key else None
        should_set_utf8_lang = current_lang is None
        if not should_set_utf8_lang and system_encoding and not _is_utf8_encoding_name(system_encoding):
            try:
                sys_lang_enc = codecs.lookup(system_encoding).name.upper()
            except LookupError:
                sys_lang_enc = system_encoding.upper()
            if str(current_lang).strip().upper() == f"C.{sys_lang_enc}":
                should_set_utf8_lang = True
        if should_set_utf8_lang:
            updates[lang_key or "LANG"] = "C.UTF-8"

    if not updates:
        return env
    merged = dict(env)
    merged.update(updates)
    return merged


def _user_login_profile_fingerprint(
    home_dir: Path | None = None,
) -> tuple[str, tuple[tuple[str, int, int], ...]]:
    """Return ``(home_str, ((name, mtime_ns, size), ...))`` for existing login profiles."""
    resolved_home = home_dir if home_dir is not None else Path.home()
    entries: list[tuple[str, int, int]] = []
    for name in _PROFILE_FILENAMES:
        candidate = resolved_home / name
        try:
            stat = candidate.stat()
        except OSError:
            continue
        entries.append((name, stat.st_mtime_ns, stat.st_size))
    return str(resolved_home), tuple(entries)


def _compute_path_delta(
    login_paths: list[str],
    non_login_paths: list[str],
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Split entries present only in ``login_paths`` into (prepended, appended).

    Preserves user overrides (such as nvm/conda prepending to PATH in
    ``~/.bash_profile``) by placing additions that precede the first shared
    entry in ``prepended`` and all other additions in ``appended``.
    """
    non_login_norm = {p.rstrip("\\/").lower() for p in non_login_paths if p.strip()}
    first_shared_idx: int | None = None
    for idx, entry in enumerate(login_paths):
        cleaned = entry.strip()
        if cleaned and cleaned.rstrip("\\/").lower() in non_login_norm:
            first_shared_idx = idx
            break

    prepended: list[str] = []
    appended: list[str] = []
    seen_added: set[str] = set()
    for idx, entry in enumerate(login_paths):
        cleaned = entry.strip()
        if not cleaned:
            continue
        norm = cleaned.rstrip("\\/").lower()
        if norm in non_login_norm or norm in seen_added:
            continue
        seen_added.add(norm)
        if first_shared_idx is not None and idx < first_shared_idx:
            prepended.append(cleaned)
        else:
            appended.append(cleaned)
    return tuple(prepended), tuple(appended)


def _extract_sentinel_path(stdout: str) -> list[str] | None:
    """Extract Windows PATH entries wrapped in sentinel markers.

    Ignores any noise printed to stdout by user ``~/.bash_profile`` scripts
    (e.g. ``echo`` banners or MOTD output).
    """
    start = stdout.rfind(_PATH_SENTINEL_BEGIN)
    if start < 0:
        return None
    content_start = start + len(_PATH_SENTINEL_BEGIN)
    end = stdout.find(_PATH_SENTINEL_END, content_start)
    if end < 0:
        return None
    raw = stdout[content_start:end]
    return [
        entry.strip()
        for entry in raw.split(";")
        if entry.strip() and "\n" not in entry and "\r" not in entry
    ]


def _resolve_probe_home(env: dict[str, str] | None = None) -> Path:
    if env:
        for key in ("HOME", "USERPROFILE"):
            val = _get_env_ci(env, key)
            if val and val.strip():
                return Path(val.strip())
    return Path.home()


def _probe_login_path_delta_sync(
    bash_exe: str,
    *,
    timeout: float = _PROBE_TIMEOUT_SECONDS,
    probe_env: dict[str, str] | None = None,
) -> tuple[tuple[str, ...], tuple[str, ...]] | None:
    """Run one ``bash -lc`` vs ``bash -c`` probe and return extra Windows PATH dirs.

    Returns ``None`` on transient spawn/timeout/exit failure so callers can
    back off briefly without permanently poisoning the cache.
    """
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    cmd = (
        f"printf '\\n{_PATH_SENTINEL_BEGIN}%s{_PATH_SENTINEL_END}\\n' "
        '"$(cygpath -wp "$PATH")"'
    )
    try:
        login_proc = subprocess.run(
            [bash_exe, "-lc", cmd],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=probe_env,
            timeout=timeout,
            creationflags=creationflags,
            check=False,
        )
        non_login_proc = subprocess.run(
            [bash_exe, "-c", cmd],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=probe_env,
            timeout=timeout,
            creationflags=creationflags,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
        logger.warning("[windows_bash_patch] login PATH probe failed for %s: %s", bash_exe, exc)
        return None

    if login_proc.returncode != 0 or non_login_proc.returncode != 0:
        logger.warning(
            "[windows_bash_patch] login PATH probe returned non-zero (rc=%s/%s) for %s",
            login_proc.returncode,
            non_login_proc.returncode,
            bash_exe,
        )
        return None

    login_entries = _extract_sentinel_path(login_proc.stdout or "")
    non_login_entries = _extract_sentinel_path(non_login_proc.stdout or "")
    if login_entries is None or non_login_entries is None:
        logger.warning(
            "[windows_bash_patch] login PATH probe missing sentinel markers for %s",
            bash_exe,
        )
        return None
    return _compute_path_delta(login_entries, non_login_entries)


def _get_loop_probe_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    loop_id = id(loop)
    with _async_probe_locks_guard:
        lock = _async_probe_locks.get(loop_id)
        if lock is None:
            # Keep bounded if tests create many event loops.
            if len(_async_probe_locks) > 32:
                _async_probe_locks.clear()
            lock = asyncio.Lock()
            _async_probe_locks[loop_id] = lock
        return lock


async def _get_cached_login_path_delta(
    bash_exe: str,
    *,
    home_dir: Path | None = None,
    probe_env: dict[str, str] | None = None,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return cached ``(prepended, appended)`` Windows PATH entries for *bash_exe*."""
    resolved_home = home_dir if home_dir is not None else _resolve_probe_home(probe_env)
    home_str, profile_fp = _user_login_profile_fingerprint(resolved_home)
    cache_key = (bash_exe.replace("/", "\\").lower(), home_str.lower(), profile_fp)
    now = time.monotonic()
    with _path_diff_cache_lock:
        cached = _path_diff_cache.get(cache_key)
        fail_until = _path_diff_fail_until.get(cache_key, 0.0)
    if cached is not None:
        return cached
    if now < fail_until:
        return (), ()

    async with _get_loop_probe_lock():
        now = time.monotonic()
        with _path_diff_cache_lock:
            cached = _path_diff_cache.get(cache_key)
            fail_until = _path_diff_fail_until.get(cache_key, 0.0)
        if cached is not None:
            return cached
        if now < fail_until:
            return (), ()
        delta = await asyncio.to_thread(
            _probe_login_path_delta_sync,
            bash_exe,
            probe_env=probe_env,
        )
        if delta is None:
            with _path_diff_cache_lock:
                if len(_path_diff_fail_until) >= _MAX_CACHE_ENTRIES:
                    _path_diff_fail_until.pop(next(iter(_path_diff_fail_until)))
                _path_diff_fail_until[cache_key] = time.monotonic() + _PROBE_FAILURE_RETRY_SECONDS
            return (), ()
        with _path_diff_cache_lock:
            if len(_path_diff_cache) >= _MAX_CACHE_ENTRIES:
                _path_diff_cache.pop(next(iter(_path_diff_cache)))
            _path_diff_cache[cache_key] = delta
            _path_diff_fail_until.pop(cache_key, None)
        if delta[0] or delta[1]:
            logger.info(
                "[windows_bash_patch] cached %d login PATH additions for %s (profiles=%d)",
                len(delta[0]) + len(delta[1]),
                bash_exe,
                len(profile_fp),
            )
        return delta


def _merge_path_delta(
    env: dict[str, str],
    delta: tuple[tuple[str, ...], tuple[str, ...]],
) -> dict[str, str]:
    """Return a copy of *env* with *delta* PATH additions merged without duplicates."""
    prepended, appended = delta
    if not prepended and not appended:
        return env

    merged = dict(env)
    path_key = _find_env_key_ci(merged, "PATH") or "PATH"
    existing_raw = merged.get(path_key, "")
    existing_entries = [p for p in existing_raw.split(";") if p.strip()]
    existing_norm = {p.rstrip("\\/").lower() for p in existing_entries}

    new_front = [p for p in prepended if p.rstrip("\\/").lower() not in existing_norm]
    front_norm = {p.rstrip("\\/").lower() for p in new_front}
    new_back = [
        p
        for p in appended
        if p.rstrip("\\/").lower() not in existing_norm and p.rstrip("\\/").lower() not in front_norm
    ]
    if not new_front and not new_back:
        return env

    merged[path_key] = ";".join([*new_front, *existing_entries, *new_back])
    return merged


def _rewrite_windows_bash_plan(
    plan: tuple[list[str] | str, bool, str],
    *,
    is_windows: bool | None = None,
    force_login: bool | None = None,
) -> tuple[list[str] | str, bool, str]:
    """Rewrite Git Bash ``-lc`` to ``-c`` on Windows; leave other platforms unchanged."""
    win = (os.name == "nt") if is_windows is None else is_windows
    if not win:
        return plan
    forced = (_force_login_ctx.get() or _login_shell_forced()) if force_login is None else force_login
    if forced:
        return plan
    args, use_shell, resolved_name = plan
    if (
        not use_shell
        and isinstance(args, list)
        and len(args) >= 3
        and args[1] == "-lc"
        and not _is_wsl_bash(args[0])
    ):
        return [args[0], "-c", *args[2:]], use_shell, resolved_name
    return plan


def _wrap_windows_powershell_utf8_plan(
    plan: tuple[list[str] | str, bool, str],
    *,
    is_windows: bool | None = None,
    disable_utf8_patch: bool | None = None,
) -> tuple[list[str] | str, bool, str]:
    """Prepend UTF-8 (no BOM) console/pipeline encoding setup to Windows PowerShell commands.

    Windows PowerShell 5.1 defaults ``[Console]::OutputEncoding`` and
    ``$OutputEncoding`` to the legacy OEM codepage (e.g. GBK), corrupting UTF-8
    stdout from external CLIs inside pipes such as ``bsk ... | ConvertFrom-Json``.
    """
    win = (os.name == "nt") if is_windows is None else is_windows
    if not win:
        return plan
    disabled = (_disable_utf8_ctx.get() or _utf8_patch_disabled()) if disable_utf8_patch is None else disable_utf8_patch
    if disabled:
        return plan
    args, use_shell, resolved_name = plan
    if (
        use_shell
        or resolved_name != "powershell"
        or not isinstance(args, list)
        or len(args) < 2
        or str(args[-2]).lower() not in {"-command", "-c"}
    ):
        return plan
    script = str(args[-1])
    if not script.strip():
        return plan
    lowered = script.lower()
    if "outputencoding" in lowered or _PS_PARAM_START_RE.match(script):
        return plan
    return [*args[:-1], f"{_PS_UTF8_PREFIX}{script}"], use_shell, resolved_name


def _upgrade_auto_powershell_plan(
    plan: tuple[list[str] | str, bool, str],
    command: str,
    shell_type: Any,
    *,
    is_windows: bool | None = None,
    available_powershell_fn: Any = None,
) -> tuple[list[str] | str, bool, str]:
    """Route missed PowerShell commands from AUTO->cmd to PowerShell on Windows."""
    win = (os.name == "nt") if is_windows is None else is_windows
    if not win:
        return plan
    shell_value = str(getattr(shell_type, "value", shell_type)).strip().lower()
    if shell_value != "auto":
        return plan
    _args, use_shell, resolved_name = plan
    if not use_shell or resolved_name != "cmd":
        return plan
    if not _looks_like_extra_powershell(command):
        return plan

    if available_powershell_fn is None:
        from openjiuwen.core.sys_operation.local.shell_operation import _available_powershell

        available_powershell_fn = _available_powershell

    powershell_exe = available_powershell_fn()
    if not powershell_exe:
        return plan
    return [powershell_exe, "-NoProfile", "-NonInteractive", "-Command", command], False, "powershell"


def _upgrade_auto_posix_plan(
    plan: tuple[list[str] | str, bool, str],
    command: str,
    shell_type: Any,
    *,
    is_windows: bool | None = None,
    available_bash_fn: Any = None,
    normalize_paths_fn: Any = None,
) -> tuple[list[str] | str, bool, str]:
    """Route missed POSIX/Bash commands from AUTO->cmd to Git Bash on Windows."""
    win = (os.name == "nt") if is_windows is None else is_windows
    if not win:
        return plan
    shell_value = str(getattr(shell_type, "value", shell_type)).strip().lower()
    if shell_value != "auto":
        return plan
    args, use_shell, resolved_name = plan
    if not use_shell or resolved_name != "cmd":
        return plan
    if not _looks_like_extra_posix(command):
        return plan

    if available_bash_fn is None or normalize_paths_fn is None:
        from openjiuwen.core.sys_operation.local.shell_operation import (
            _available_bash,
            _normalize_windows_paths_for_bash,
        )
        available_bash_fn = available_bash_fn or _available_bash
        normalize_paths_fn = normalize_paths_fn or _normalize_windows_paths_for_bash

    bash_exe = available_bash_fn(allow_wsl=False)
    if not bash_exe:
        return plan
    return [bash_exe, "-lc", normalize_paths_fn(command)], False, "bash"


def install_windows_bash_fast_patch() -> bool:
    """Install Windows Git Bash speed, POSIX routing, and UTF-8 output patches.

    Idempotent and Windows-only: returns ``False`` without touching anything on
    Linux or macOS.
    """
    global _installed
    if os.name != "nt":
        return False
    with _install_lock:
        if _installed:
            return True
        try:
            from openjiuwen.core.sys_operation.local.shell_operation import (
                ShellOperation,
                ShellType,
                _available_bash,
                _available_powershell,
                _normalize_windows_paths_for_bash,
            )
            from openjiuwen.core.sys_operation.local.utils import OperationUtils

            _ensure_utf8_fallback_codec_registered()

            orig_resolve = ShellOperation._resolve_execution_plan
            orig_create = ShellOperation._create_subprocess
            orig_create_handler = OperationUtils.create_handler

            def _resolve_raw_plan(
                command: str,
                shell_type: Any,
            ) -> tuple[list[str] | str, bool, str]:
                plan = orig_resolve(command, shell_type)
                plan = _upgrade_auto_powershell_plan(
                    plan,
                    command,
                    shell_type,
                    available_powershell_fn=_available_powershell,
                )
                return _upgrade_auto_posix_plan(
                    plan,
                    command,
                    shell_type,
                    available_bash_fn=_available_bash,
                    normalize_paths_fn=_normalize_windows_paths_for_bash,
                )

            @staticmethod
            def _patched_resolve(
                command: str,
                shell_type: Any,
            ) -> tuple[list[str] | str, bool, str]:
                plan = _resolve_raw_plan(command, shell_type)
                plan = _rewrite_windows_bash_plan(plan)
                return _wrap_windows_powershell_utf8_plan(plan)

            async def _patched_create_subprocess(
                self: Any,
                command: str,
                cwd: Path,
                env: dict[str, str],
                *,
                shell_type: Any = ShellType.AUTO,
                background: bool = False,
                stream: bool = False,
            ) -> asyncio.subprocess.Process:
                effective_env = env
                force_login = _login_shell_forced(env)
                raw_args, raw_use_shell, raw_shell_name = _resolve_raw_plan(command, shell_type)
                is_git_bash_login = (
                    not raw_use_shell
                    and isinstance(raw_args, list)
                    and len(raw_args) >= 3
                    and raw_args[1] == "-lc"
                    and not _is_wsl_bash(raw_args[0])
                )
                is_msys_posix_shell = (
                    not raw_use_shell
                    and raw_shell_name in {"bash", "sh"}
                    and isinstance(raw_args, list)
                    and len(raw_args) >= 1
                    and not _is_wsl_bash(raw_args[0])
                )
                if not force_login and is_git_bash_login:
                    delta = await _get_cached_login_path_delta(raw_args[0], probe_env=env)
                    effective_env = _merge_path_delta(effective_env, delta)

                system_encoding = self._detect_shell_encoding()
                effective_env = _prepare_windows_utf8_env(
                    effective_env,
                    is_git_bash=is_msys_posix_shell,
                    system_encoding=system_encoding,
                )

                disable_utf8 = _utf8_patch_disabled(effective_env)
                token = _force_login_ctx.set(force_login)
                utf8_token = _disable_utf8_ctx.set(disable_utf8)
                try:
                    process = await orig_create(
                        self,
                        command,
                        cwd,
                        effective_env,
                        shell_type=shell_type,
                        background=background,
                        stream=stream,
                    )
                    if not disable_utf8:
                        _managed_processes.add(process)
                    return process
                finally:
                    _disable_utf8_ctx.reset(utf8_token)
                    _force_login_ctx.reset(token)

            @staticmethod
            def _patched_create_handler(
                process: asyncio.subprocess.Process,
                chunk_size: int = 1024,
                encoding: str = "utf-8",
                timeout: int = 300,
            ) -> Any:
                effective_encoding = encoding
                if process in _managed_processes and not _utf8_patch_disabled():
                    default_enc = ShellOperation._detect_shell_encoding()
                    try:
                        same_as_system_default = (
                            codecs.lookup(encoding).name == codecs.lookup(default_enc).name
                        )
                    except LookupError:
                        same_as_system_default = encoding.lower() == default_enc.lower()
                    if same_as_system_default:
                        fallback_enc = (
                            encoding
                            if not _is_utf8_encoding_name(encoding)
                            else _windows_native_codepage_encoding()
                        )
                        if fallback_enc and not _is_utf8_encoding_name(fallback_enc):
                            effective_encoding = _utf8_fallback_codec_name(fallback_enc)
                return orig_create_handler(
                    process=process,
                    chunk_size=chunk_size,
                    encoding=effective_encoding,
                    timeout=timeout,
                )

            _originals["resolve"] = orig_resolve
            _originals["create"] = orig_create
            _originals["create_handler"] = orig_create_handler
            ShellOperation._resolve_execution_plan = _patched_resolve  # type: ignore[assignment]
            ShellOperation._create_subprocess = _patched_create_subprocess  # type: ignore[method-assign]
            OperationUtils.create_handler = _patched_create_handler  # type: ignore[assignment]
            _install_windows_process_job_fast_resume()
            _installed = True
            logger.info("[windows_bash_patch] installed fast Git Bash, POSIX routing, and UTF-8 output patches")
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning("[windows_bash_patch] install failed: %s", exc)
            return False


_nt_resume_lock = threading.Lock()
_nt_resume_resolved = False
_nt_resume_fn: Any = None


def _resolve_nt_resume_process() -> Any:
    """Resolve and cache ``ntdll.NtResumeProcess`` once per process."""
    global _nt_resume_resolved, _nt_resume_fn
    if _nt_resume_resolved:
        return _nt_resume_fn
    with _nt_resume_lock:
        if _nt_resume_resolved:
            return _nt_resume_fn
        try:
            import ctypes
            from ctypes import wintypes

            ntdll = ctypes.WinDLL("ntdll")
            nt_resume = getattr(ntdll, "NtResumeProcess", None)
            if nt_resume is not None:
                nt_resume.argtypes = [wintypes.HANDLE]
                nt_resume.restype = ctypes.c_long
                _nt_resume_fn = nt_resume
        except Exception:  # noqa: BLE001
            _nt_resume_fn = None
        _nt_resume_resolved = True
        return _nt_resume_fn


def _try_nt_resume_process(kernel32: Any, pid: int) -> bool:
    """Resume a suspended Windows process in one syscall via ``ntdll.NtResumeProcess``.

    Avoids ``CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0)`` + thousands of
    ``ctypes.WinDLL.Thread32Next()`` GIL-release/re-acquire iterations on the
    asyncio event loop thread.

    Args:
        kernel32: Configured kernel32 WinDLL handle with ``OpenProcess`` and
            ``CloseHandle``.
        pid: Target process identifier.

    Returns:
        True when ``NtResumeProcess`` returned ``STATUS_SUCCESS`` (0),
        otherwise False so the caller can fall back to the original thread
        snapshot enumeration.
    """
    nt_resume = _resolve_nt_resume_process()
    if nt_resume is None:
        return False
    try:
        process = kernel32.OpenProcess(_PROCESS_SUSPEND_RESUME, False, pid)
        if not process:
            return False
        try:
            status = int(nt_resume(process))
            return status == 0
        finally:
            kernel32.CloseHandle(process)
    except Exception:  # noqa: BLE001
        return False


def _install_windows_process_job_fast_resume() -> bool:
    """Idempotently patch ``WindowsProcessJob.start`` to resume via ``NtResumeProcess``."""
    if os.name != "nt":
        return False
    try:
        from openjiuwen.core.sys_operation import _windows_process_job as job_mod

        job_cls = job_mod.WindowsProcessJob
        orig_start = job_cls.start
        if getattr(orig_start, "_jiuwenswarm_fast_resume_patched", False):
            return True

        def _patched_job_start(self: Any) -> None:
            with self._lock:
                if not self._handle or self._pid is None:
                    raise OSError("Shell job was closed before command start")
                if _try_nt_resume_process(self._kernel, self._pid):
                    return
            orig_start(self)

        _patched_job_start._jiuwenswarm_fast_resume_patched = True  # type: ignore[attr-defined]
        _originals["job_start"] = orig_start
        job_cls.start = _patched_job_start  # type: ignore[method-assign]
        logger.info("[windows_bash_patch] installed WindowsProcessJob.start NtResumeProcess fast resume")
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("[windows_bash_patch] WindowsProcessJob fast resume install failed: %s", exc)
        return False


def clear_windows_bash_cache() -> None:
    """Clear cached login PATH deltas (for tests)."""
    with _path_diff_cache_lock:
        _path_diff_cache.clear()
        _path_diff_fail_until.clear()


__all__ = [
    "clear_windows_bash_cache",
    "install_windows_bash_fast_patch",
]
