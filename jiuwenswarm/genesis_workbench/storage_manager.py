"""Owner-scoped policy and inventory for desktop assistant sessions."""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import re
import time
from uuid import uuid4

from . import batch_store, history_store as history
from .errors import WorkbenchError
from .session_storage import _inventory, _link, cleanup_session_storage, preview_storage

_GIB = 1024 ** 3
_WORKSPACE_LIMIT = 10 * _GIB
_DEFAULT = {"auto_cleanup": False, "retention_days": None, "limit_gib": 5}


def _digest(value: object) -> str:
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _policy_path(root: Path, owner: str) -> Path:
    return root / (".storage-" + _digest(owner) + ".json")


def _validated(value: dict) -> dict:
    if (not isinstance(value, dict) or set(value) != set(_DEFAULT)
            or type(value["auto_cleanup"]) is not bool
            or type(value["limit_gib"]) is not int or value["limit_gib"] not in (1, 2, 5, 10)
            or value["retention_days"] is not None and (
                type(value["retention_days"]) is not int or value["retention_days"] not in (7, 30, 90)
            )):
        raise WorkbenchError(400, "INVALID_STORAGE_POLICY", "Invalid storage policy")
    return value


def _policy(root: Path, owner: str) -> dict:
    file = _policy_path(root, owner)
    if not file.exists():
        return _DEFAULT.copy()
    if _link(file.lstat()) or file.stat().st_size > 1024:
        raise WorkbenchError(409, "INVALID_STORAGE_POLICY", "Invalid policy file")
    return _validated(json.loads(file.read_bytes()))


def _directories(root: Path):
    for child in root.iterdir():
        if child.name.startswith(".") or _link(child.lstat()) or not child.is_dir():
            continue
        if not history._VALID_SESSION_ID_RE.fullmatch(child.name) or child.resolve() != child:
            continue
        yield child, history._read_binding(child) or {}


def check_growth(session: Path, growth: int = 0) -> int:
    """Check actual bytes at admission and publication, never trust client counters."""
    root = session.parent
    if root.name != "workbench_sessions":
        return _WORKSPACE_LIMIT
    owner = (history._read_binding(session) or {}).get("owner")
    total = owned = max(0, growth)
    for child, binding in _directories(root):
        size = _inventory(child)["total_bytes"]
        total += size
        if owner and owner == binding.get("owner"):
            owned += size
    remaining = _WORKSPACE_LIMIT - total
    if owner:
        remaining = min(remaining, _policy(root, owner)["limit_gib"] * _GIB - owned)
    if remaining < 0:
        raise WorkbenchError(413, "DATASET_WORKSPACE_LIMIT", "Assistant storage is full",
                             detail={"detail_key": "workbenchStorage.full"})
    return remaining


def _view(root: Path, owner: str) -> dict:
    policy = _policy(root, owner)
    sessions = []
    for child, binding in _directories(root):
        if binding.get("owner") != owner:
            continue
        meta = history._read_session_meta(child) or {}
        sessions.append({
            "id": child.name, "app": meta.get("app_name") or binding.get("app_id"),
            "updated": meta.get("updated_at", 0), **preview_storage(child),
        })
    sessions.sort(key=lambda item: (-item["updated"], item["id"]))
    return {
        "revision": _digest([owner, policy, sessions]), "policy": policy, "sessions": sessions,
        "total_bytes": sum(row["total_bytes"] for row in sessions),
        "reclaimable_bytes": sum(row["reclaimable_bytes"] for row in sessions),
    }


def _expire_idle_data(child: Path, owner: str, days: int) -> None:
    """Expire only recognized, inactive raw datasets; never follow a link or remove reports."""
    from .datasets import _read_metadata, load_dataset

    cutoff = time.time() - days * 86400
    with (batch_store.job(), history.claim_session_activity(child.name, base_dir=child.parent),
          history._claim_session_assets(child.name, child.parent)):
        if (history._read_binding(child) or {}).get("owner") != owner:
            return
        meta = history._read_session_meta(child) or {}
        if meta.get("pinned") is True:
            return
        data = child / "work" / "datasets"
        if not data.is_dir() or data.resolve() != data:
            return
        # Any recent session activity, unfinished stage, unknown file or linked path protects the data.
        stack = [child]
        while stack:
            entry = stack.pop()
            info = entry.lstat()
            if _link(info) or info.st_mtime > cutoff:
                return
            if entry.is_dir():
                stack.extend(entry.iterdir())
        candidates = []
        for directory in data.iterdir():
            if not re.fullmatch(r"ds_[a-f0-9]{32}", directory.name) or not directory.is_dir():
                return
            meta = _read_metadata(directory, expected_id=directory.name)
            if meta.get("source_kind") not in {"api_capture", "visible_table", "mcp_snapshot", "exported_file",
                                               "provided_records", "vision_extract"}:
                continue
            files = list(directory.iterdir())
            expected = {"metadata.json"}
            if meta.get("storage_version") == 2:
                blocks = json.loads(batch_store.read_block(directory / "manifest.json", meta["manifest_sha256"]))
                expected.update(("manifest.json", "seal"))
                expected.update(f"{index}.json" for index in range(len(blocks)))
            elif "batches" in meta:
                expected.update(f"batch-{index:04}.json" for index in range(len(meta["batches"])))
            else:
                expected.add("records.json")
            if "field_coverage" in meta and meta.get("storage_version") != 2:
                expected.add("fields.seal")
            if (not meta.get("records_sha256") or {f.name for f in files} != expected
                    or not all(f.is_file() for f in files)):
                return
            load_dataset(child, directory.name)
            candidates.append((directory, files))
        for directory, files in candidates:
            history.assert_active_owner(owner)
            for file in files:
                if file.resolve() != file or _link(file.lstat()) or file.stat().st_mtime > cutoff:
                    return
            for file in files:
                file.unlink()
            directory.rmdir()


def maintain(root: Path, owner: str) -> None:
    """Best-effort housekeeping between tasks, with no background deletion of active sessions."""
    policy = _policy(root, owner)
    if not (policy["auto_cleanup"] or policy["retention_days"]):
        return
    for child, binding in _directories(root):
        if binding.get("owner") != owner:
            continue
        try:
            history.assert_active_owner(owner)
            if policy["auto_cleanup"] and _inventory(child)["reclaimable_count"]:
                cleanup_session_storage(child, owner=owner)
            if policy["retention_days"]:
                _expire_idle_data(child, owner, policy["retention_days"])
        except (WorkbenchError, OSError, ValueError, TypeError, KeyError):
            continue


def manage(command: dict | None = None) -> dict:
    """Preview, compare-and-set policy or explicitly clean expired unpublished stages."""
    root = history._sessions_root()
    owner = history.resolve_active_owner_key()
    if command is None:
        view = _view(root, owner)
        history.assert_active_owner(owner)
        return view
    if not isinstance(command, dict):
        raise WorkbenchError(400, "INVALID_STORAGE_POLICY", "Invalid command")
    with history.claim_desktop(root):
        view = _view(root, owner)
        history.assert_active_owner(owner)
        if command.get("revision") != view["revision"]:
            raise WorkbenchError(409, "STORAGE_CHANGED", "Refresh the inventory")
        fields = {k: v for k, v in command.items() if k not in {"revision", "action"}}
        removed = 0
        if command.get("action") == "configure":
            policy = _validated(fields)
            path = _policy_path(root, owner)
            temp = root / (".storage-" + uuid4().hex)
            try:
                with temp.open("xb") as stream:
                    stream.write(batch_store.encode(policy))
                history.assert_active_owner(owner)
                temp.replace(path)
            finally:
                temp.unlink(missing_ok=True)
        elif command.get("action") == "cleanup" and not fields:
            for item in view["sessions"]:
                if item["reclaimable_count"]:
                    history.assert_active_owner(owner)
                    directory, _ = history._require_owned_session_dir(item["id"], owner_key=owner)
                    receipt = cleanup_session_storage(directory, expected=item["preview"], owner=owner)
                    removed += int(receipt["removed_bytes"])
        else:
            raise WorkbenchError(400, "INVALID_STORAGE_POLICY", "Unknown command")
        result = _view(root, owner)
        history.assert_active_owner(owner)
        return {**result, "removed_bytes": removed}
