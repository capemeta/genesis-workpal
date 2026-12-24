"""Managed Platform C1/C2/C4/C7 cache, PlatformCapabilityPolicy, and local-to-remote sync index (P7.1-P7.3).

Storage layering per AGENTS.md:
- Auth/capability/catalog/resolution caches live in machine-scoped system state
  (<root>/auth/worker_assist_cache/<owner_hash>/).
- User revision sync links live in workspace profile data
  (<workspace_root>/workbench/assistant_sync/<owner_hash>.json).
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import tempfile
import threading
import time
from typing import Any, Callable, Iterator

import portalocker

from jiuwenswarm.common.paths import get_workspace_root_dir
from jiuwenswarm.genesis_auth.config import get_genesis_auth_dir
from jiuwenswarm.genesis_workbench.assistants.package_installer import ManagedPackageInstaller
from jiuwenswarm.genesis_workbench.assistants.policy import (
    ALL_CAPABILITY_KEYS,
    CapabilityDecision,
    EffectiveCapabilityPolicy,
    LocalUnrestrictedPolicy,
    parse_c7_policy_payload,
)
from jiuwenswarm.genesis_workbench.assistants.worker_assist_client import (
    WorkerAssistApiError,
    WorkerAssistPlatformClient,
)
from jiuwenswarm.genesis_workbench.models import utc_now_iso

logger = logging.getLogger(__name__)


_C7_UNREACHABLE_BACKOFF_SECONDS = 30.0


def _owner_hash(owner_key: str) -> str:
    return hashlib.sha256((owner_key or "local").encode("utf-8")).hexdigest()[:24]


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    fd, tmp_name = tempfile.mkstemp(prefix=".wac_", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _read_json(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else None
    except (OSError, ValueError):
        return None


def _is_expired(expires_at: str | None, now: datetime) -> bool:
    if not expires_at:
        return True
    try:
        exp = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        return now >= exp
    except ValueError:
        return True


class PlatformCapabilityPolicy:
    """C7 CapabilityPolicyProvider backed by Platform /me/capabilities with ETag + offline degradation."""

    def __init__(
        self,
        *,
        client: WorkerAssistPlatformClient,
        cache_root: Path | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._client = client
        self._cache_root = cache_root
        self._now_fn = now_fn or (lambda: datetime.now(timezone.utc))
        self._local_fallback = LocalUnrestrictedPolicy()
        self._backoff_lock = threading.RLock()
        self._unreachable_until: dict[str, float] = {}

    def _cache_dir(self, owner_key: str) -> Path:
        base = self._cache_root if self._cache_root is not None else (get_genesis_auth_dir() / "worker_assist_cache")
        return base / _owner_hash(owner_key)

    def _c7_path(self, owner_key: str) -> Path:
        return self._cache_dir(owner_key) / "c7_capabilities.json"

    @contextmanager
    def _locked(self, owner_key: str) -> Iterator[None]:
        lock_file = self._cache_dir(owner_key) / ".locks" / "c7.lock"
        lock_file.parent.mkdir(parents=True, exist_ok=True)
        with portalocker.Lock(str(lock_file), mode="a+", timeout=10):
            yield

    def get_effective_policy(self, owner_key: str, *, force_refresh: bool = False) -> EffectiveCapabilityPolicy:
        """Return effective C7 policy; falls back to standalone LocalUnrestrictedPolicy if unauthenticated."""
        readiness = self._client.get_auth_readiness()
        if not readiness["authenticated"]:
            return self._local_fallback.get_effective_policy(owner_key)

        if not readiness["has_assist_scope"]:
            return EffectiveCapabilityPolicy(
                source="platform_c7",
                authenticated=True,
                offline_expired=False,
                capabilities={
                    "personal": CapabilityDecision(True),
                    "local_app": CapabilityDecision(True),
                    "flow": CapabilityDecision(True),
                    "share": CapabilityDecision(False, "ASSIST_SCOPE_MISSING"),
                    "submit_review": CapabilityDecision(False, "ASSIST_SCOPE_MISSING"),
                    "enterprise_dev": CapabilityDecision(False, "ASSIST_SCOPE_MISSING"),
                },
            )

        now = self._now_fn()
        with self._locked(owner_key):
            cached = _read_json(self._c7_path(owner_key))
            if (
                not force_refresh
                and cached is not None
                and isinstance(cached.get("payload"), dict)
                and not _is_expired(cached["payload"].get("expires_at"), now)
            ):
                payload = dict(cached["payload"])
                payload["etag"] = cached.get("etag")
                payload["authenticated"] = True
                return parse_c7_policy_payload(payload, source="platform_c7", now=now)

        # Perform Platform network I/O outside the file lock so slow or restarting
        # Platform hosts never block concurrent local cache readers or other requests.
        etag = str(cached.get("etag") or "").strip() or None if cached else None
        backoff_key = _owner_hash(owner_key)
        skip_network = False
        if not force_refresh:
            with self._backoff_lock:
                until = self._unreachable_until.get(backoff_key, 0.0)
                if until > time.monotonic():
                    skip_network = True
        if skip_network:
            fallback_cached = cached
            if fallback_cached is None or not isinstance(fallback_cached.get("payload"), dict):
                with self._locked(owner_key):
                    fallback_cached = _read_json(self._c7_path(owner_key))
            if fallback_cached is not None and isinstance(fallback_cached.get("payload"), dict):
                payload = dict(fallback_cached["payload"])
                payload["etag"] = fallback_cached.get("etag")
                payload["authenticated"] = True
                return parse_c7_policy_payload(payload, source="platform_c7", now=now)
            return EffectiveCapabilityPolicy(
                source="platform_c7",
                authenticated=True,
                offline_expired=True,
                capabilities={
                    key: CapabilityDecision(False, "OFFLINE_CACHE_EXPIRED")
                    for key in ALL_CAPABILITY_KEYS
                },
            )
        try:
            resp = self._client.get_capabilities(if_none_match=etag)
            with self._backoff_lock:
                self._unreachable_until.pop(backoff_key, None)
            if resp.not_modified:
                with self._locked(owner_key):
                    latest = _read_json(self._c7_path(owner_key))
                    base_cached = latest if (latest is not None and isinstance(latest.get("payload"), dict)) else cached
                    if base_cached is not None and isinstance(base_cached.get("payload"), dict):
                        base_cached["checked_at"] = utc_now_iso()
                        if resp.etag:
                            base_cached["etag"] = resp.etag
                        _atomic_write_json(self._c7_path(owner_key), base_cached)
                        payload = dict(base_cached["payload"])
                        payload["etag"] = base_cached.get("etag")
                        payload["authenticated"] = True
                        return parse_c7_policy_payload(payload, source="platform_c7", now=now)
            if resp.payload is not None:
                envelope = {
                    "etag": resp.etag,
                    "checked_at": utc_now_iso(),
                    "payload": resp.payload,
                }
                with self._locked(owner_key):
                    _atomic_write_json(self._c7_path(owner_key), envelope)
                payload = dict(resp.payload)
                payload["etag"] = resp.etag
                payload["authenticated"] = True
                return parse_c7_policy_payload(payload, source="platform_c7", now=now)
        except WorkerAssistApiError as exc:
            logger.warning("Failed to refresh C7 capabilities (%s): %s", exc.code, exc.message)
            if exc.retryable or exc.http_status in {502, 503, 504} or exc.code == "SERVICE_UNAVAILABLE":
                with self._backoff_lock:
                    self._unreachable_until[backoff_key] = time.monotonic() + _C7_UNREACHABLE_BACKOFF_SECONDS
            if exc.code == "ASSIST_SCOPE_MISSING":
                return EffectiveCapabilityPolicy(
                    source="platform_c7",
                    authenticated=True,
                    offline_expired=False,
                    capabilities={
                        "personal": CapabilityDecision(True),
                        "local_app": CapabilityDecision(True),
                        "flow": CapabilityDecision(True),
                        "share": CapabilityDecision(False, "ASSIST_SCOPE_MISSING"),
                        "submit_review": CapabilityDecision(False, "ASSIST_SCOPE_MISSING"),
                        "enterprise_dev": CapabilityDecision(False, "ASSIST_SCOPE_MISSING"),
                    },
                )
            fallback_cached = cached
            if fallback_cached is None or not isinstance(fallback_cached.get("payload"), dict):
                with self._locked(owner_key):
                    fallback_cached = _read_json(self._c7_path(owner_key))
            if fallback_cached is not None and isinstance(fallback_cached.get("payload"), dict):
                payload = dict(fallback_cached["payload"])
                payload["etag"] = fallback_cached.get("etag")
                payload["authenticated"] = True
                return parse_c7_policy_payload(payload, source="platform_c7", now=now)

        # Authenticated to enterprise, no valid cache, and Platform unreachable -> fail closed for managed edits.
        return EffectiveCapabilityPolicy(
            source="platform_c7",
            authenticated=True,
            offline_expired=True,
            capabilities={
                key: CapabilityDecision(False, "OFFLINE_CACHE_EXPIRED")
                for key in ALL_CAPABILITY_KEYS
            },
        )


class ManagedDistributionStore:
    """Manages local-to-remote revision sync index, C1/C2 caches, and C4 revocation-first verification."""

    def __init__(
        self,
        *,
        client: WorkerAssistPlatformClient,
        installer: ManagedPackageInstaller,
        workspace_root: Path | None = None,
        cache_root: Path | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._client = client
        self._installer = installer
        self._workspace_root = workspace_root
        self._cache_root = cache_root
        self._now_fn = now_fn or (lambda: datetime.now(timezone.utc))

    def _sync_path(self, owner_key: str) -> Path:
        root = self._workspace_root if self._workspace_root is not None else get_workspace_root_dir()
        return root / "workbench" / "assistant_sync" / f"{_owner_hash(owner_key)}.json"

    def _cache_dir(self, owner_key: str) -> Path:
        base = self._cache_root if self._cache_root is not None else (get_genesis_auth_dir() / "worker_assist_cache")
        return base / _owner_hash(owner_key)

    @contextmanager
    def _sync_lock(self, owner_key: str) -> Iterator[None]:
        path = self._sync_path(owner_key)
        lock_file = path.parent / ".locks" / f"{_owner_hash(owner_key)}.lock"
        lock_file.parent.mkdir(parents=True, exist_ok=True)
        with portalocker.Lock(str(lock_file), mode="a+", timeout=10):
            yield

    @contextmanager
    def _cache_lock(self, owner_key: str, name: str) -> Iterator[None]:
        lock_file = self._cache_dir(owner_key) / ".locks" / f"{name}.lock"
        lock_file.parent.mkdir(parents=True, exist_ok=True)
        with portalocker.Lock(str(lock_file), mode="a+", timeout=10):
            yield

    # ── Local <-> Remote Sync Index ──────────────────────────────────────────

    def record_synced_revision(
        self,
        *,
        owner_key: str,
        package_key: str,
        local_revision_no: int,
        remote_summary: dict[str, Any],
    ) -> dict[str, Any]:
        """Persist mapping between a local frozen revision and its uploaded Platform C5 revision."""
        entry = {
            "package_key": package_key,
            "local_revision_no": int(local_revision_no),
            "remote_package_id": str(remote_summary["package_id"]),
            "remote_revision_no": int(remote_summary["revision_no"]),
            "bundle_sha256": str(remote_summary["bundle_sha256"]),
            "content_digest": str(remote_summary["content_digest"]),
            "size_bytes": int(remote_summary.get("size_bytes") or 0),
            "ceiling": int(remote_summary.get("ceiling") or 0),
            "egress": list(remote_summary.get("egress") or []),
            "requires": list(remote_summary.get("requires") or []),
            "scan_status": str(remote_summary.get("scan_status") or "passed"),
            "synced_at": utc_now_iso(),
        }
        with self._sync_lock(owner_key):
            doc = _read_json(self._sync_path(owner_key)) or {"schema_version": 1, "revisions": {}}
            revisions = doc.setdefault("revisions", {})
            revisions[f"{package_key}:{local_revision_no}"] = entry
            _atomic_write_json(self._sync_path(owner_key), doc)
        return entry

    def list_synced_revisions(self, owner_key: str, *, package_key: str | None = None) -> list[dict[str, Any]]:
        with self._sync_lock(owner_key):
            doc = _read_json(self._sync_path(owner_key)) or {"revisions": {}}
            items = list((doc.get("revisions") or {}).values())
        if package_key:
            items = [item for item in items if item.get("package_key") == package_key]
        return sorted(items, key=lambda x: str(x.get("synced_at") or ""), reverse=True)

    # ── C1 Catalog Cache ─────────────────────────────────────────────────────

    def refresh_catalog(self, owner_key: str) -> dict[str, Any]:
        """Fetch C1 /catalog using ETag conditional caching without holding file locks over network I/O."""
        path = self._cache_dir(owner_key) / "catalog.json"
        with self._cache_lock(owner_key, "catalog"):
            cached = _read_json(path)
        etag = str(cached.get("etag") or "").strip() or None if cached else None
        resp = self._client.get_catalog(if_none_match=etag)
        with self._cache_lock(owner_key, "catalog"):
            latest_cached = _read_json(path) or cached
            if resp.not_modified and latest_cached is not None:
                latest_cached["checked_at"] = utc_now_iso()
                if resp.etag:
                    latest_cached["etag"] = resp.etag
                _atomic_write_json(path, latest_cached)
                return latest_cached
            record = {
                "etag": resp.etag,
                "checked_at": utc_now_iso(),
                "payload": resp.payload or {"data": []},
            }
            _atomic_write_json(path, record)
            return record

    def get_cached_catalog(self, owner_key: str) -> dict[str, Any] | None:
        return _read_json(self._cache_dir(owner_key) / "catalog.json")

    # ── C2 Resolution Cache ──────────────────────────────────────────────────

    def _resolution_path(self, owner_key: str, app_instance_id: str) -> Path:
        safe = hashlib.sha256(app_instance_id.encode("utf-8")).hexdigest()[:24]
        return self._cache_dir(owner_key) / "resolutions" / f"{safe}.json"

    def refresh_app_resolution(self, owner_key: str, app_instance_id: str) -> dict[str, Any]:
        """Fetch C2 /apps/{app_instance_id}/resolution with ETag caching and anti-downgrade checks."""
        path = self._resolution_path(owner_key, app_instance_id)
        with self._cache_lock(owner_key, "resolution"):
            cached = _read_json(path)
        etag = str(cached.get("etag") or "").strip() or None if cached else None
        resp = self._client.get_app_resolution(app_instance_id, if_none_match=etag)
        with self._cache_lock(owner_key, "resolution"):
            latest_cached = _read_json(path) or cached
            if resp.not_modified and latest_cached is not None:
                latest_cached["checked_at"] = utc_now_iso()
                if resp.etag:
                    latest_cached["etag"] = resp.etag
                _atomic_write_json(path, latest_cached)
                return latest_cached
            payload = resp.payload or {}
            # Ignore stale out-of-order responses whose release_no is older than cached.
            if latest_cached and isinstance(latest_cached.get("payload"), dict):
                old_rel = int(((latest_cached["payload"].get("meta") or {}).get("release_no")) or 0)
                new_rel = int(((payload.get("meta") or {}).get("release_no")) or 0)
                if new_rel > 0 and old_rel > new_rel:
                    return latest_cached
            record = {
                "app_instance_id": app_instance_id,
                "etag": resp.etag,
                "checked_at": utc_now_iso(),
                "status": "active",
                "reason_code": None,
                "payload": payload,
            }
            _atomic_write_json(path, record)
            return record

    def list_cached_resolutions(self, owner_key: str) -> list[dict[str, Any]]:
        res_dir = self._cache_dir(owner_key) / "resolutions"
        if not res_dir.is_dir():
            return []
        records: list[dict[str, Any]] = []
        for path in sorted(res_dir.glob("*.json")):
            rec = _read_json(path)
            if rec is not None:
                records.append(rec)
        return records

    # ── C4 Revocation-First Batch Verification ───────────────────────────────

    def verify_all_managed(self, owner_key: str) -> dict[str, Any]:
        """Run C4 /verify for all installed peer shares and cached enterprise releases (<=100 chunked).

        Applies revocation-first: any ``revoked``, ``expired``, ``not_found``, ``digest_changed``,
        or ``unavailable`` outcome immediately disables the corresponding local entry without
        touching any personal draft.
        """
        installed = self._installer.list_installed(owner_key=owner_key)
        cached_resolutions = self.list_cached_resolutions(owner_key)

        verify_items: list[dict[str, Any]] = []
        install_lookup: dict[tuple[str, str, int], list[str]] = {}
        release_lookup: dict[tuple[str, str, int], str] = {}

        for rec in installed:
            if rec.get("source") != "peer_share":
                continue
            pkg_id = rec.get("remote_package_id")
            rev_no = rec.get("remote_revision_no")
            if not pkg_id or not isinstance(rev_no, int):
                continue
            key = ("package_revision", str(pkg_id).lower(), rev_no)
            if key not in install_lookup:
                item: dict[str, Any] = {
                    "type": "package_revision",
                    "id": str(pkg_id),
                    "revision_no": rev_no,
                }
                if rec.get("content_digest"):
                    item["digest"] = str(rec["content_digest"])
                verify_items.append(item)
            install_lookup.setdefault(key, []).append(str(rec["install_id"]))

        for res in cached_resolutions:
            app_inst = str(res.get("app_instance_id") or "")
            meta = (res.get("payload") or {}).get("meta") or {}
            rel_no = meta.get("release_no")
            if not app_inst or not isinstance(rel_no, int) or rel_no < 1:
                continue
            key = ("release", app_inst.lower(), rel_no)
            if key not in release_lookup:
                item = {
                    "type": "release",
                    "id": app_inst,
                    "release_no": rel_no,
                }
                if meta.get("digest"):
                    item["digest"] = str(meta["digest"])
                verify_items.append(item)
                release_lookup[key] = app_inst

        if not verify_items:
            return {
                "verified_at": utc_now_iso(),
                "checked_count": 0,
                "allowed_count": 0,
                "disabled_count": 0,
                "results": [],
            }

        results_map = self._client.verify_batch(verify_items)
        allowed_count = 0
        disabled_count = 0
        summary_rows: list[dict[str, Any]] = []

        status_by_result = {
            "allowed": "active",
            "revoked": "disabled_revoked",
            "expired": "disabled_expired",
            "not_found": "disabled_revoked",
            "digest_changed": "disabled_digest_changed",
            "unavailable": "disabled_unavailable",
        }

        for key, outcome in results_map.items():
            res_value = str(outcome.get("result") or "unavailable")
            reason = outcome.get("reason_code")
            target_status = status_by_result.get(res_value, "disabled_unavailable")
            if target_status == "active":
                allowed_count += 1
            else:
                disabled_count += 1

            if key in install_lookup:
                for install_id in install_lookup[key]:
                    self._installer.mark_verification_status(
                        install_id=install_id,
                        status=target_status,
                        reason_code=str(reason) if reason else (None if target_status == "active" else res_value.upper()),
                        owner_key=owner_key,
                    )
            if key in release_lookup:
                app_inst = release_lookup[key]
                path = self._resolution_path(owner_key, app_inst)
                with self._cache_lock(owner_key, "resolution"):
                    existing = _read_json(path)
                    if existing is not None:
                        existing["status"] = target_status
                        existing["reason_code"] = str(reason) if reason else (None if target_status == "active" else res_value.upper())
                        existing["verified_at"] = utc_now_iso()
                        _atomic_write_json(path, existing)

            summary_rows.append({
                "type": outcome.get("type"),
                "id": str(outcome.get("id") or ""),
                "revision_no": outcome.get("revision_no"),
                "release_no": outcome.get("release_no"),
                "result": res_value,
                "status": target_status,
                "reason_code": reason,
            })

        return {
            "verified_at": utc_now_iso(),
            "checked_count": len(summary_rows),
            "allowed_count": allowed_count,
            "disabled_count": disabled_count,
            "results": summary_rows,
        }
