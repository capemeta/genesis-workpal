# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Fix openjiuwen ReadFileTool/WriteFileTool total_lines=0 overwrite deadlock.

When an existing non-empty file contains non-UTF-8 bytes (for example a file
written under a GBK/CP936 codepage on Windows), ``ReadFileTool._read_raw_text_for_edit_state``
calls ``operation.fs().read_file(file_path)`` in default UTF-8 text mode, which
fails and returns ``None``. ``_record_read_state`` then caches ``total_lines=0``
for the non-empty file. Subsequent ``WriteFileTool`` overwrites require
``total_lines > 0 and _ranges_cover(ranges, 1, total_lines)``, permanently
rejecting every overwrite with::

    Error: File has not been fully read yet. You have read N of 0 lines.

This host patch adds a bounded ``mode="bytes"`` fallback to
``ReadFileTool._read_raw_text_for_edit_state`` using the exact same encoding
detection and replacement decoding as ``WriteFileTool._read_existing_text``,
so non-UTF-8 files remain inspectable and cleanly overwritable after reading.
"""

from __future__ import annotations

import asyncio
import logging
import os
import pathlib
import threading
from typing import Any

logger = logging.getLogger(__name__)

# Cap binary fallback reads so huge binary/corrupt files are never loaded into memory.
_MAX_FALLBACK_BYTES = 64 * 1024 * 1024
# Cap single-hop fast local reads; larger files fall back to chunked streaming.
_FAST_READ_MAX_BYTES = 16 * 1024 * 1024
_FAST_READ_DISABLE_ENV = "JIUWENSWARM_DISABLE_FAST_FS_READ"

_installed = False
_install_lock = threading.Lock()
_originals: dict[str, Any] = {}


def _decode_raw_bytes_like_write_tool(raw: bytes | bytearray | str) -> str:
    """Decode bytes using the exact same rule as WriteFileTool._read_existing_text."""
    if isinstance(raw, str):
        return raw
    data = bytes(raw)
    encoding = "utf-16-le" if data[:2] == b"\xff\xfe" else "utf-8"
    return data.decode(encoding, errors="replace")


def _read_lines_sync(file_path: pathlib.Path, encoding: str) -> list[str]:
    """Read all lines in one blocking call with exact Python universal-newline semantics."""
    with open(file_path, mode="r", encoding=encoding) as handle:
        return handle.readlines()


def _read_bytes_sync(file_path: pathlib.Path, chunk_size: int) -> bytes:
    """Read raw bytes in one blocking call, avoiding multi-hop aiofiles overhead."""
    with open(file_path, mode="rb") as handle:
        if chunk_size <= 0:
            return handle.read()
        return handle.read(chunk_size)


def _fast_fs_read_disabled() -> bool:
    return str(os.environ.get(_FAST_READ_DISABLE_ENV, "")).strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _install_fast_local_fs_read_patch() -> bool:
    """Idempotently replace per-line aiofiles hops in local ``FsOperation`` reads.

    ``FsOperation._read_full`` uses ``async for line in f:`` over ``aiofiles``,
    dispatching one thread-pool hop per line (hundreds of hops per small file),
    and ``_read_bytes`` dispatches 3 hops (open/read/close). For files within
    ``_FAST_READ_MAX_BYTES``, reading in a single ``asyncio.to_thread`` call
    preserves exact line/byte semantics while eliminating thread-pool and GIL
    amplification.
    """
    try:
        from openjiuwen.core.sys_operation.local.fs_operation import FsOperation

        orig_read_full = FsOperation._read_full
        orig_read_bytes = FsOperation._read_bytes

        if not getattr(orig_read_full, "jiuwenswarm_fast_fs_read_patched", False):
            async def _patched_read_full(file_path: pathlib.Path, encoding: str):
                if not _fast_fs_read_disabled():
                    try:
                        size = os.path.getsize(file_path)
                    except OSError:
                        size = -1
                    if 0 <= size <= _FAST_READ_MAX_BYTES:
                        lines = await asyncio.to_thread(_read_lines_sync, file_path, encoding)
                        for line in lines:
                            yield line
                        return
                async for line in orig_read_full(file_path, encoding):
                    yield line

            _patched_read_full.jiuwenswarm_fast_fs_read_patched = True  # type: ignore[attr-defined]
            _originals["fs_read_full"] = orig_read_full
            FsOperation._read_full = staticmethod(_patched_read_full)  # type: ignore[assignment]

        if not getattr(orig_read_bytes, "jiuwenswarm_fast_fs_read_patched", False):
            async def _patched_read_bytes(file_path: pathlib.Path, chunk_size: int):
                if not _fast_fs_read_disabled():
                    if 0 < chunk_size <= _FAST_READ_MAX_BYTES:
                        return await asyncio.to_thread(_read_bytes_sync, file_path, chunk_size)
                    if chunk_size <= 0:
                        try:
                            size = os.path.getsize(file_path)
                        except OSError:
                            size = -1
                        if 0 <= size <= _FAST_READ_MAX_BYTES:
                            return await asyncio.to_thread(_read_bytes_sync, file_path, chunk_size)
                return await orig_read_bytes(file_path, chunk_size)

            _patched_read_bytes.jiuwenswarm_fast_fs_read_patched = True  # type: ignore[attr-defined]
            _originals["fs_read_bytes"] = orig_read_bytes
            FsOperation._read_bytes = staticmethod(_patched_read_bytes)  # type: ignore[assignment]

        logger.info("[genesis_fs_patch] installed local FsOperation single-hop read patch")
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("[genesis_fs_patch] fast local FsOperation read patch failed: %s", exc)
        return False


def install_filesystem_read_state_patch() -> bool:
    """Idempotently patch ``ReadFileTool`` edit-state fallback and local ``FsOperation`` reads."""
    global _installed
    with _install_lock:
        if _installed:
            return True
        try:
            from openjiuwen.core.common.exception.codes import StatusCode
            from openjiuwen.harness.tools import filesystem as fs_mod

            read_tool_cls = fs_mod.ReadFileTool
            raw_state_cls = fs_mod._RawTextState
            orig_method = read_tool_cls._read_raw_text_for_edit_state

            if not getattr(orig_method, "jiuwenswarm_fs_read_state_patched", False):
                async def _patched_read_raw_text_for_edit_state(
                    self: Any,
                    file_path: str,
                ) -> Any:
                    state = await orig_method(self, file_path)
                    if state is not None:
                        return state

                    try:
                        # Skip missing local paths, directories, or files exceeding the safe cap.
                        op_mode = getattr(self.operation, "mode", None)
                        is_local = str(getattr(op_mode, "value", op_mode) or "").lower() == "local"
                        if is_local and not os.path.exists(file_path):
                            return None
                        if os.path.isdir(file_path):
                            return None
                        if os.path.isfile(file_path) and os.path.getsize(file_path) > _MAX_FALLBACK_BYTES:
                            return None
                    except OSError:
                        pass

                    try:
                        res = await self.operation.fs().read_file(file_path, mode="bytes")
                        if res.code != StatusCode.SUCCESS.code or res.data is None:
                            return None
                        raw = res.data.content
                        if raw is None:
                            return None
                        if isinstance(raw, (bytes, bytearray)) and len(raw) > _MAX_FALLBACK_BYTES:
                            return None
                        decoded = _decode_raw_bytes_like_write_tool(raw)
                        normalized = decoded.replace("\r\n", "\n")
                        return raw_state_cls(
                            content=normalized,
                            line_count=self._raw_line_count(normalized),
                        )
                    except Exception:  # noqa: BLE001
                        return None

                _patched_read_raw_text_for_edit_state.jiuwenswarm_fs_read_state_patched = True  # type: ignore[attr-defined]
                _originals["read_raw"] = orig_method
                read_tool_cls._read_raw_text_for_edit_state = _patched_read_raw_text_for_edit_state  # type: ignore[method-assign]
                logger.info("[genesis_fs_patch] installed ReadFileTool non-UTF-8 read-state fallback patch")

            _install_fast_local_fs_read_patch()
            _installed = True
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning("[genesis_fs_patch] install failed: %s", exc)
            return False


def reset_filesystem_read_state_patch() -> None:
    """Restore original ``ReadFileTool`` and ``FsOperation`` read methods (tests only)."""
    global _installed
    with _install_lock:
        if not _originals:
            _installed = False
            return
        try:
            if "read_raw" in _originals:
                from openjiuwen.harness.tools import filesystem as fs_mod

                fs_mod.ReadFileTool._read_raw_text_for_edit_state = _originals["read_raw"]  # type: ignore[method-assign]
        except Exception:  # noqa: BLE001
            pass
        try:
            from openjiuwen.core.sys_operation.local.fs_operation import FsOperation

            if "fs_read_full" in _originals:
                FsOperation._read_full = staticmethod(_originals["fs_read_full"])  # type: ignore[assignment]
            if "fs_read_bytes" in _originals:
                FsOperation._read_bytes = staticmethod(_originals["fs_read_bytes"])  # type: ignore[assignment]
        except Exception:  # noqa: BLE001
            pass
        _originals.clear()
        _installed = False


__all__ = [
    "install_filesystem_read_state_patch",
    "reset_filesystem_read_state_patch",
]
