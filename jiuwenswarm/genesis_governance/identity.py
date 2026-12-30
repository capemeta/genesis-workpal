"""Machine-scoped governance references: client_ref, login_seq, workspace_ref, owner_ref.

Stored under the protected auth partition (``<root>/auth/governance``) for
machine identity and under ``<workspace_root>/.genesis_governance`` for
workspace-scoped queue partitions. Files are sealed; plaintext fallback is
forbidden in managed mode.
"""

from __future__ import annotations

import json
import os
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import portalocker

from jiuwenswarm.common.paths import get_workspace_root_dir
from jiuwenswarm.genesis_auth.config import get_genesis_auth_dir
from jiuwenswarm.genesis_governance.seal import seal_json, unseal_json

GOVERNANCE_DIR_NAME = "governance"
OUTBOX_ROOT_NAME = ".genesis_governance"


class IdentityStoreError(RuntimeError):
    """Raised when governance identity state is unavailable or corrupted."""


def get_governance_auth_dir() -> Path:
    path = get_genesis_auth_dir() / GOVERNANCE_DIR_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_governance_workspace_root() -> Path:
    path = get_workspace_root_dir() / OUTBOX_ROOT_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


@contextmanager
def _file_lock(path: Path, *, timeout: float = 5.0) -> Iterator[None]:
    lock_path = path.with_name(path.name + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with portalocker.Lock(str(lock_path), mode="a+", timeout=timeout):
            yield
    except (OSError, portalocker.LockException) as exc:
        raise IdentityStoreError("IDENTITY_STORE_BUSY") from exc


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        if os.name != "nt":
            os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _read_sealed_file(path: Path, *, purpose: str) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        blob = path.read_bytes()
    except OSError as exc:
        raise IdentityStoreError("IDENTITY_STORE_UNREADABLE") from exc
    payload = unseal_json(blob, purpose=purpose)
    if payload is None:
        raise IdentityStoreError("IDENTITY_STORE_CORRUPT")
    return payload


def _write_sealed_file(path: Path, payload: dict[str, Any], *, purpose: str) -> None:
    blob = seal_json(payload, purpose=purpose)
    _write_atomic(path, blob)


def _client_state_path() -> Path:
    return get_governance_auth_dir() / "client_state.sealed"


def _workspace_state_path() -> Path:
    return get_governance_auth_dir() / "workspace_state.sealed"


def _owner_state_path() -> Path:
    return get_governance_auth_dir() / "owner_state.sealed"


def reserve_login_identity(deployment_id: str, tenant_id: str, user_id: str) -> tuple[str, int]:
    """Reserve a deployment-isolated instance client_ref and next monotonic login_seq for a subject."""
    if not deployment_id or not tenant_id or not user_id:
        raise IdentityStoreError("IDENTITY_INPUT_INVALID")
    path = _client_state_path()
    with _file_lock(path):
        state = _read_sealed_file(path, purpose="client-state")
        clients = state.get("clients")
        if not isinstance(clients, dict):
            clients = {}
            legacy_dep = str(state.get("deployment_id") or "")
            legacy_ref = str(state.get("client_ref") or "")
            if legacy_dep and legacy_ref:
                clients[legacy_dep] = legacy_ref
        client_ref = str(clients.get(deployment_id) or "")
        if not client_ref:
            client_ref = str(uuid.uuid4())
            clients[deployment_id] = client_ref
        seqs = state.get("seqs")
        if not isinstance(seqs, dict):
            seqs = {}
        key = f"{deployment_id}|{tenant_id}|{user_id}"
        current = seqs.get(key)
        try:
            current_int = int(current) if current is not None else 0
        except (TypeError, ValueError):
            raise IdentityStoreError("IDENTITY_STORE_CORRUPT") from None
        next_seq = current_int + 1
        seqs[key] = next_seq
        _write_sealed_file(
            path,
            {"v": 2, "clients": clients, "seqs": seqs},
            purpose="client-state",
        )
        return client_ref, next_seq


def get_client_ref(deployment_id: str) -> str:
    if not deployment_id:
        return ""
    path = _client_state_path()
    with _file_lock(path):
        state = _read_sealed_file(path, purpose="client-state")
        clients = state.get("clients")
        if isinstance(clients, dict):
            return str(clients.get(deployment_id) or "")
        legacy_dep = str(state.get("deployment_id") or "")
        if legacy_dep == deployment_id:
            return str(state.get("client_ref") or "")
        return ""


def get_or_create_workspace_ref(deployment_id: str, tenant_id: str, user_id: str, space: str = "org") -> str:
    path = _workspace_state_path()
    key = f"{deployment_id}|{tenant_id}|{user_id}|{space}"
    with _file_lock(path):
        state = _read_sealed_file(path, purpose="workspace-state")
        spaces = state.get("spaces")
        if not isinstance(spaces, dict):
            spaces = {}
        ref = str(spaces.get(key) or "")
        if ref:
            return ref
        ref = str(uuid.uuid4())
        spaces[key] = ref
        _write_sealed_file(path, {"v": 1, "spaces": spaces}, purpose="workspace-state")
        return ref


def get_or_create_owner_ref(
    deployment_id: str,
    tenant_id: str,
    user_id: str,
    workspace_ref: str,
    client_ref: str,
) -> str:
    """Persistent random partition ref for the local reliable queue."""
    path = _owner_state_path()
    key = f"{deployment_id}|{tenant_id}|{user_id}|{workspace_ref}|{client_ref}"
    with _file_lock(path):
        state = _read_sealed_file(path, purpose="owner-state")
        owners = state.get("owners")
        if not isinstance(owners, dict):
            owners = {}
        ref = str(owners.get(key) or "")
        if ref:
            return ref
        ref = str(uuid.uuid4())
        owners[key] = ref
        _write_sealed_file(path, {"v": 1, "owners": owners}, purpose="owner-state")
        return ref


def outbox_partition_dir(owner_ref: str) -> Path:
    clean = owner_ref.strip()
    if not clean or any(ch in clean for ch in "/\\.."):
        raise IdentityStoreError("OWNER_REF_INVALID")
    path = get_governance_workspace_root() / clean
    path.mkdir(parents=True, exist_ok=True)
    return path


def outbox_path(owner_ref: str) -> Path:
    return outbox_partition_dir(owner_ref) / "outbox.sqlite3"


def login_pending_path() -> Path:
    return get_governance_auth_dir() / "login_pending.sealed"


def read_pending_login(*, purpose: str = "login-pending-v1") -> tuple[dict[str, Any] | None, bool]:
    """Read the sealed pending login package under its file lock.

    Returns ``(payload_or_none, corrupted)``; never silently deletes a possibly delivered package.
    """
    path = login_pending_path()
    with _file_lock(path):
        if not path.is_file():
            return None, False
        try:
            blob = path.read_bytes()
        except OSError:
            return None, True
        payload = unseal_json(blob, purpose=purpose)
        if payload is None:
            return None, True
        return payload, False


def write_pending_login(payload: dict[str, Any], *, purpose: str = "login-pending-v1") -> None:
    """Atomically write the sealed pending login package under its file lock."""
    path = login_pending_path()
    with _file_lock(path):
        _write_sealed_file(path, payload, purpose=purpose)


def delete_pending_login_if_matches(
    login_ref: str,
    login_generation: str = "",
    *,
    purpose: str = "login-pending-v1",
) -> bool:
    """Delete pending login package ONLY when the on-disk package matches login_ref (and generation if given)."""
    path = login_pending_path()
    with _file_lock(path):
        if not path.is_file():
            return False
        try:
            blob = path.read_bytes()
        except OSError:
            return False
        existing = unseal_json(blob, purpose=purpose)
        if not isinstance(existing, dict):
            return False
        if str(existing.get("login_ref") or "") != login_ref:
            return False
        if login_generation and str(existing.get("login_generation") or "") != login_generation:
            return False
        try:
            path.unlink(missing_ok=True)
            return True
        except OSError:
            return False


def clear_pending_login_unconditional() -> None:
    """Delete any pending login package under its file lock (used on explicit logout/reset)."""
    path = login_pending_path()
    with _file_lock(path):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def internal_secret_path() -> Path:
    return get_governance_auth_dir() / "internal.key"


def read_or_create_internal_secret() -> str:
    """Shared loopback secret used between Web host and AgentServer governance calls."""
    path = internal_secret_path()
    with _file_lock(path):
        if path.is_file():
            try:
                value = path.read_text(encoding="utf-8").strip()
            except OSError:
                value = ""
            if value:
                return value
        value = uuid.uuid4().hex + uuid.uuid4().hex
        _write_atomic(path, value.encode("utf-8"))
        return value


def read_internal_secret() -> str:
    path = internal_secret_path()
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def load_json_file(path: Path) -> dict[str, Any] | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return raw if isinstance(raw, dict) else None
