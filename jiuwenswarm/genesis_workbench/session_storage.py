"""Workbench session storage inventory and cleanup of unpublished, inactive stages."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from hashlib import sha256
import os
from pathlib import Path
import re
import stat
import time
from uuid import uuid4

from . import batch_store
from .errors import WorkbenchError

_STAGE = re.compile(r"\.(?:p|index)-[a-f0-9]{32}")
_INDEX_FILE = re.compile(r"(?:keys|ids|join)\.db(?:-journal|-wal|-shm)?")
_STAGE_FILE = re.compile(r"(?:[0-9]+\.json|progress|manifest\.json|metadata\.json|seal|\.[a-f0-9]{12})")
_RETENTION_SECONDS = 24 * 3600


def _link(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _validate(directory: Path) -> Path:
    root = directory.absolute()
    if _link(root.lstat()) or not root.is_dir():
        raise WorkbenchError(403, "INVALID_SESSION_PATH", "会话路径无效")
    return root.resolve(strict=True)


@contextmanager
def temporary_index(session: Path) -> Iterator[Path]:
    """Keep disposable SQLite files within the owning session, even after a crash."""
    from .datasets import _dataset_root

    directory = _dataset_root(session) / (".index-" + uuid4().hex)
    directory.mkdir(mode=0o700, parents=True)
    try:
        yield directory
    finally:
        if stage_size(directory) is not None:
            _remove_stage(directory)


def _allowed(stage: Path, name: str) -> bool:
    pattern = _INDEX_FILE if stage.name.startswith(".index-") else _STAGE_FILE
    return bool(pattern.fullmatch(name))


def _remove_stage(stage: Path) -> None:
    for file in stage.iterdir():
        if file.resolve(strict=True) != file or _link(file.lstat()) or not _allowed(stage, file.name):
            raise WorkbenchError(403, "INVALID_SESSION_PATH", "Stage changed")
        file.unlink()
    stage.rmdir()


def _candidate_digest(session: Path, stages: list[Path]) -> str:
    digest = sha256(str(session).encode())
    for stage in sorted(stages):
        for path in (stage, *sorted(stage.iterdir())):
            info = path.lstat()
            digest.update(repr((path.name, info.st_ino, info.st_size, info.st_mtime_ns)).encode())
    return digest.hexdigest()


def stage_size(stage: Path, cutoff: float = float("inf")) -> int | None:
    """Only allow known, flat, unpublished stages with no new or linked entries."""
    info = stage.lstat()
    if (not _STAGE.fullmatch(stage.name) or _link(info) or stage.resolve(strict=True) != stage
            or not stat.S_ISDIR(info.st_mode) or info.st_mtime > cutoff):
        return None
    size = 0
    with os.scandir(stage) as entries:
        for entry in entries:
            item = entry.stat(follow_symlinks=False)
            if (not _allowed(stage, entry.name) or _link(item) or not stat.S_ISREG(item.st_mode)
                    or item.st_mtime > cutoff):
                return None
            size += item.st_size
    return size


def _inventory(session: Path, candidates: list[Path] | None = None) -> dict[str, int]:
    counts = dict(
        total_bytes=0, limit_bytes=batch_store.budget().session, datasets_bytes=0, checkpoints_bytes=0,
        artifacts_bytes=0, uploads_bytes=0, history_bytes=0, reclaimable_bytes=0, reclaimable_count=0,
        removed_bytes=0, removed_count=0,
    )
    stack = [(session, "history_bytes")]
    data = session / "work" / "datasets"
    cutoff = time.time() - _RETENTION_SECONDS
    while stack:
        directory, category = stack.pop()
        with os.scandir(directory) as entries:
            for entry in entries:
                info = entry.stat(follow_symlinks=False)
                if _link(info):
                    continue
                if stat.S_ISREG(info.st_mode):
                    counts["total_bytes"] += info.st_size
                    counts[category] += info.st_size
                elif stat.S_ISDIR(info.st_mode):
                    child = directory / entry.name
                    group = category
                    if directory == session and entry.name in ("artifacts", "outputs"):
                        group = "artifacts_bytes"
                    elif directory == session and entry.name == "uploads":
                        group = "uploads_bytes"
                    elif child == data:
                        group = "datasets_bytes"
                    elif directory == data and _STAGE.fullmatch(entry.name):
                        group = "checkpoints_bytes"
                        expired_size = stage_size(child, cutoff)
                        if expired_size is not None:
                            counts["reclaimable_bytes"] += expired_size
                            counts["reclaimable_count"] += 1
                            if candidates is not None:
                                candidates.append(child)
                            counts[group] += expired_size
                            counts["total_bytes"] += expired_size
                            continue
                    stack.append((child, group))
    return counts


def preview_storage(session: Path) -> dict[str, int | str]:
    """Bind cleanup to a specific session and the exact observed stage set."""
    root = _validate(session)
    stages = []
    counts = _inventory(root, stages)
    return {**counts, "preview": _candidate_digest(root, stages)}


def session_storage_summary(session_dir: Path) -> dict[str, int]:
    """Report logical bytes without following links or returning paths or content."""
    try:
        return _inventory(_validate(session_dir))
    except (OSError, RuntimeError) as exc:
        raise WorkbenchError(409, "DATASET_UNAVAILABLE", "无法核实当前会话占用，请稍后重试") from exc


def check_storage_growth(session_dir: Path, growth_bytes: int) -> None:
    """Reject new data when existing files plus the proposed write exceed the profile."""
    from .storage_manager import check_growth

    check_growth(session_dir, growth_bytes)
    batch_store.check_session(session_storage_summary(session_dir)["total_bytes"] + max(0, growth_bytes))
    batch_store.check_disk(session_dir, max(0, growth_bytes))


def cleanup_session_storage(
    session_dir: Path, *, expected: str | None = None, owner: str | None = None,
) -> dict[str, int | str]:
    """Clean expired stages of an authorized session under the turn and asset leases."""
    from .history_store import _claim_session_assets, _require_owned_session_dir, assert_active_owner, claim_session_activity

    try:
        root = _validate(session_dir)
        removed_bytes = removed_count = 0
        with (batch_store.job(), claim_session_activity(root.name, base_dir=root.parent),
              _claim_session_assets(root.name, root.parent)):
            if owner is not None:
                assert_active_owner(owner)
                _require_owned_session_dir(root.name, owner_key=owner, base_dir=root.parent)
            candidates = []
            _inventory(root, candidates)
            if expected is not None and _candidate_digest(root, candidates) != expected:
                raise WorkbenchError(409, "STORAGE_CHANGED", "Refresh the inventory")
            cutoff = time.time() - _RETENTION_SECONDS
            for stage in candidates:
                size = stage_size(stage, cutoff)
                if size is None:
                    continue
                if owner is not None:
                    assert_active_owner(owner)
                _remove_stage(stage)
                removed_bytes += size
                removed_count += 1
            return {**preview_storage(root), "removed_bytes": removed_bytes, "removed_count": removed_count}
    except (OSError, RuntimeError) as exc:
        raise WorkbenchError(409, "DATASET_UNAVAILABLE", "无法完成清理，请刷新会话占用后重试") from exc
