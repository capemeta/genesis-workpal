"""Machine-readable install report evaluator and atomic ref-counted package staging store (P7.0/P7.2).

Per AGENTS.md and P7 governance rules:
- Installed package cache & machine locks stay in system data dir (<root>/workbench_packages/).
- Every installation produces a structured InstallReport (installable | installable_with_warnings | blocked).
- Name collisions with unrelated installed skills are rejected explicitly (no silent random suffixing).
- Atomic staging + cross-process portalocker lock + ref-counted GC protects active/in-use revisions.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import tempfile
from typing import Any, Iterator

import portalocker

from jiuwenswarm.common.paths import get_user_workspace_dir
from jiuwenswarm.genesis_workbench.assistants.package_codec import (
    ArchiveLimits,
    InspectedPackage,
    PackageContractError,
    inspect_package_zip,
)
from jiuwenswarm.genesis_workbench.assistants.vocabulary import CapabilityIndex, get_capability_index
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.models import utc_now_iso

DEFAULT_WORKPAL_CLIENT_VERSION = "1.0.0"
DEFAULT_HOST_CAPABILITIES: frozenset[str] = frozenset({"file.write_local"})


def _parse_semver(version: str) -> tuple[int, ...]:
    parts: list[int] = []
    for segment in str(version or "0.0.0").strip().split("."):
        digits = "".join(ch for ch in segment if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts[:3])


def _version_lt(current: str, minimum: str) -> bool:
    return _parse_semver(current) < _parse_semver(minimum)


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    fd, tmp_name = tempfile.mkstemp(prefix=".pkg_", suffix=".tmp", dir=str(path.parent))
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


def _check_flow_binding_closure(
    inspected: InspectedPackage,
    flow_key: str,
    task: dict[str, Any],
) -> list[dict[str, Any]]:
    """Verify whether an embedded_flow's steps.json proves parameter consumption & output delivery.

    Implements Governance §7.1 reverse test: legacy steps.json containing only raw op names
    without explicit input_bindings / declared outputs cannot silently claim executable readiness.
    """
    reasons: list[dict[str, Any]] = []
    raw = inspected.files.get(f"skills/{flow_key}/workflow/steps.json")
    if raw is None:
        return [
            {
                "code": "FLOW_STEPS_MISSING",
                "severity": "blocking",
                "detail_key": "workbenchAssistants.installReport.flowStepsMissing",
                "target": flow_key,
            },
        ]
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return [
            {
                "code": "FLOW_STEPS_INVALID",
                "severity": "blocking",
                "detail_key": "workbenchAssistants.installReport.flowStepsInvalid",
                "target": flow_key,
            },
        ]
    steps = doc.get("steps") if isinstance(doc, dict) else []
    input_props = ((task.get("input_schema") or {}).get("properties") or {})
    if input_props:
        steps_text = json.dumps(steps, ensure_ascii=False)
        has_param_binding = any(
            isinstance(step, dict)
            and any(k in step for k in ("params", "inputs", "args", "query", "filters", "bindings"))
            for step in steps
        )
        all_params_referenced = all(param_name in steps_text for param_name in input_props)
        if not has_param_binding or not all_params_referenced:
            reasons.append({
                "code": "TASK_PARAM_MAPPING_INCOMPLETE",
                "severity": "warning",
                "detail_key": "workbenchAssistants.installReport.taskParamMappingIncomplete",
                "target": task["task_key"],
            })

    declared_outputs = task.get("outputs") or []
    if declared_outputs:
        has_output_check = any(
            isinstance(step, dict)
            and any(k in step for k in ("outputs", "artifact", "produces", "checks", "verification"))
            for step in steps
        )
        if not has_output_check:
            reasons.append({
                "code": "TASK_DELIVERY_CHECK_MISSING",
                "severity": "warning",
                "detail_key": "workbenchAssistants.installReport.taskDeliveryCheckMissing",
                "target": task["task_key"],
            })
    return reasons


def evaluate_install_report(
    inspected: InspectedPackage,
    *,
    client_version: str = DEFAULT_WORKPAL_CLIENT_VERSION,
    existing_skill_owners: dict[str, str] | None = None,
    available_app_keys: set[str] | None = None,
    mapped_slots: set[str] | None = None,
    granted_org_skills: set[str] | None = None,
    host_capabilities: set[str] | frozenset[str] | None = None,
) -> dict[str, Any]:
    """Generate machine-readable InstallReport per Format Contract §9.4 and Governance §7.1."""
    manifest = inspected.manifest
    package_key = str(manifest["package_key"])
    reasons: list[dict[str, Any]] = []
    blocking = False
    has_warnings = False

    # 1. Host compatibility check.
    hosts = list((manifest.get("requires") or {}).get("hosts") or [])
    if "workpal_local" not in hosts:
        blocking = True
        reasons.append({
            "code": "HOST_UNSUPPORTED",
            "severity": "blocking",
            "detail_key": "workbenchAssistants.installReport.hostUnsupported",
        })

    # 2. Client minimum version check.
    min_version = str(((manifest.get("requires") or {}).get("client") or {}).get("min_version") or "0.0.0")
    if _version_lt(client_version, min_version):
        blocking = True
        reasons.append({
            "code": "CLIENT_VERSION_TOO_LOW",
            "severity": "blocking",
            "detail_key": "workbenchAssistants.installReport.clientVersionTooLow",
            "required": min_version,
            "current": client_version,
        })

    # 3. Unknown capabilities cannot execute silently.
    if inspected.risk.unknown_capabilities:
        has_warnings = True
        reasons.append({
            "code": "UNKNOWN_CAPABILITY_PRESENT",
            "severity": "warning",
            "detail_key": "workbenchAssistants.installReport.unknownCapability",
            "capabilities": list(inspected.risk.unknown_capabilities),
        })

    # 4. Required host capabilities (e.g. file.write_local, desktop.robot).
    available_host_caps = set(host_capabilities) if host_capabilities is not None else set(DEFAULT_HOST_CAPABILITIES)
    missing_host_caps = sorted(cap for cap in inspected.risk.needs if cap not in available_host_caps)
    if missing_host_caps:
        has_warnings = True
        reasons.append({
            "code": "HOST_CAPABILITY_MISSING",
            "severity": "warning",
            "detail_key": "workbenchAssistants.installReport.hostCapabilityMissing",
            "missing": missing_host_caps,
        })

    # 5. Embedded skill key collision check (refuse silent suffixing).
    owners = existing_skill_owners or {}
    for cap in manifest.get("capabilities", []):
        if cap["kind"] in ("embedded_skill", "embedded_flow"):
            owner = owners.get(cap["key"])
            if owner is not None and owner != package_key:
                blocking = True
                reasons.append({
                    "code": "SKILL_NAME_CONFLICT",
                    "severity": "blocking",
                    "detail_key": "workbenchAssistants.installReport.skillNameConflict",
                    "target": cap["key"],
                    "existing_owner": owner,
                })

    # 6. Target app binding readiness (pending_binding is warning, not blocking).
    unbound_apps: list[str] = []
    if manifest.get("scope") == "page_bound" and available_app_keys is not None:
        for target in manifest.get("targets") or []:
            app_key = str(target["app_key"])
            if app_key not in available_app_keys:
                unbound_apps.append(app_key)
                has_warnings = True
                reasons.append({
                    "code": "APP_PENDING_BINDING",
                    "severity": "warning",
                    "detail_key": "workbenchAssistants.installReport.appPendingBinding",
                    "target": app_key,
                })

    # 7. Capability & slot readiness.
    slots_by_key = {item["slot"]: item for item in manifest.get("slots") or []}
    cap_statuses: list[dict[str, Any]] = []
    cap_status_by_key: dict[str, str] = {}
    for cap in manifest.get("capabilities", []):
        ckey = cap["key"]
        ckind = cap["kind"]
        cstatus = "ready"
        creason: str | None = None
        if ckind == "mcp_tool":
            slot_key = cap["slot"]
            if mapped_slots is not None and slot_key not in mapped_slots:
                cstatus = "missing_slot"
                creason = "SLOT_UNMAPPED"
                has_warnings = True
                reasons.append({
                    "code": "SLOT_UNMAPPED",
                    "severity": "warning",
                    "detail_key": "workbenchAssistants.installReport.slotUnmapped",
                    "target": slot_key,
                    "required": bool((slots_by_key.get(slot_key) or {}).get("required", False)),
                })
        elif ckind == "org_skill":
            cat_key = str((cap.get("ref") or {}).get("catalog_key") or "")
            if granted_org_skills is not None and cat_key not in granted_org_skills:
                cstatus = "missing_org_skill"
                creason = "ORG_SKILL_UNAUTHORIZED"
                has_warnings = True
                reasons.append({
                    "code": "ORG_SKILL_UNAUTHORIZED",
                    "severity": "warning",
                    "detail_key": "workbenchAssistants.installReport.orgSkillUnauthorized",
                    "target": cat_key,
                })
        cap_status_by_key[ckey] = cstatus
        cap_statuses.append({
            "key": ckey,
            "kind": ckind,
            "status": cstatus,
            "reason_code": creason,
        })

    # Check required non-MCP slots too (knowledge_base / file_template).
    if mapped_slots is not None:
        for slot in manifest.get("slots") or []:
            skey = slot["slot"]
            if slot.get("required") and skey not in mapped_slots and not any(
                r.get("code") == "SLOT_UNMAPPED" and r.get("target") == skey for r in reasons
            ):
                has_warnings = True
                reasons.append({
                    "code": "SLOT_UNMAPPED",
                    "severity": "warning",
                    "detail_key": "workbenchAssistants.installReport.slotUnmapped",
                    "target": skey,
                    "required": True,
                })

    # 8. PII scan warning.
    if inspected.scan.pii_found:
        has_warnings = True
        reasons.append({
            "code": "PII_WARNING_DETECTED",
            "severity": "warning",
            "detail_key": "workbenchAssistants.installReport.piiWarning",
            "rules": sorted({item.rule for item in inspected.scan.pii}),
        })

    # 9. Per-task executability & closure assessment.
    task_reports: list[dict[str, Any]] = []
    for task in manifest.get("tasks", []):
        tkey = task["task_key"]
        entry = task["entry"]
        treasons: list[dict[str, Any]] = []
        tstatus = "ready"

        if "flow" in entry:
            flow_key = entry["flow"]
            closure_issues = _check_flow_binding_closure(inspected, flow_key, task)
            if closure_issues:
                treasons.extend(closure_issues)
                tstatus = "needs_setup"
                has_warnings = True
                reasons.extend(closure_issues)
            flow_uses = inspected.risk.uses_by_flow.get(flow_key, ())
            for cap_id in flow_uses:
                if cap_id == "desktop.robot" and "desktop.robot" not in available_host_caps:
                    tstatus = "needs_setup"
                    treasons.append({
                        "code": "HOST_CAPABILITY_MISSING",
                        "severity": "warning",
                        "detail_key": "workbenchAssistants.installReport.hostCapabilityMissing",
                        "target": "desktop.robot",
                    })
        elif "skill" in entry:
            skey = entry["skill"]
            if cap_status_by_key.get(skey) not in (None, "ready"):
                tstatus = "needs_setup"
                treasons.append({
                    "code": "TASK_DEPENDENCY_UNAVAILABLE",
                    "severity": "warning",
                    "detail_key": "workbenchAssistants.installReport.taskDependencyUnavailable",
                    "target": skey,
                })

        if unbound_apps:
            tstatus = "needs_setup"
            treasons.append({
                "code": "APP_PENDING_BINDING",
                "severity": "warning",
                "detail_key": "workbenchAssistants.installReport.appPendingBinding",
                "target": unbound_apps[0],
            })
        if blocking:
            tstatus = "blocked"

        task_reports.append({
            "task_key": tkey,
            "title": task.get("title"),
            "status": tstatus,
            "confirm": task.get("confirm"),
            "reasons": treasons,
        })

    status = "blocked" if blocking else ("installable_with_warnings" if has_warnings else "installable")
    return {
        "status": status,
        "package_key": package_key,
        "schema_version": manifest.get("schema_version"),
        "bundle_sha256": inspected.bundle_sha256,
        "content_digest": inspected.content_digest,
        "size_bytes": inspected.size_bytes,
        "derived": {
            "ceiling": inspected.risk.ceiling,
            "egress": list(inspected.risk.egress),
            "requires": list(inspected.risk.needs),
        },
        "scan": inspected.scan.to_dict(),
        "reasons": reasons,
        "capabilities": cap_statuses,
        "tasks": task_reports,
        "evaluated_at": utc_now_iso(),
    }


@dataclass(frozen=True)
class InstalledPackageRecord:
    """Installed/staged package entry persisted in machine-scoped package index (owner-isolated)."""

    install_id: str
    owner_key: str
    package_key: str
    content_digest: str
    bundle_sha256: str
    source: str  # local_import | peer_share | enterprise_release
    source_ref: str
    remote_package_id: str | None
    remote_revision_no: int | None
    manifest: dict[str, Any]
    install_report: dict[str, Any]
    status: str  # active | disabled_revoked | disabled_expired | disabled_digest_changed | disabled_unavailable
    reason_code: str | None
    ref_sources: list[str]
    installed_at: str
    verified_at: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "install_id": self.install_id,
            "owner_key": self.owner_key,
            "package_key": self.package_key,
            "content_digest": self.content_digest,
            "bundle_sha256": self.bundle_sha256,
            "source": self.source,
            "source_ref": self.source_ref,
            "remote_package_id": self.remote_package_id,
            "remote_revision_no": self.remote_revision_no,
            "manifest": self.manifest,
            "install_report": self.install_report,
            "status": self.status,
            "reason_code": self.reason_code,
            "ref_sources": list(self.ref_sources),
            "installed_at": self.installed_at,
            "verified_at": self.verified_at,
        }


class ManagedPackageInstaller:
    """Cross-process locked atomic staging and ref-counted installation store."""

    def __init__(
        self,
        *,
        install_root: Path | None = None,
        client_version: str = DEFAULT_WORKPAL_CLIENT_VERSION,
        vocabulary_index: CapabilityIndex | None = None,
    ) -> None:
        self._root = install_root if install_root is not None else (get_user_workspace_dir() / "workbench_packages")
        self._client_version = client_version
        self._vocab = vocabulary_index

    @property
    def root_dir(self) -> Path:
        return self._root

    def _index_path(self) -> Path:
        return self._root / "index.json"

    def _lock_path(self) -> Path:
        return self._root / ".locks" / "installer.lock"

    @contextmanager
    def _locked(self) -> Iterator[None]:
        lock_file = self._lock_path()
        lock_file.parent.mkdir(parents=True, exist_ok=True)
        with portalocker.Lock(str(lock_file), mode="a+", timeout=15):
            yield

    def _read_index_unlocked(self) -> dict[str, Any]:
        path = self._index_path()
        if not path.exists():
            return {"schema_version": 1, "entries": {}}
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"schema_version": 1, "entries": {}}
        if not isinstance(raw, dict) or not isinstance(raw.get("entries"), dict):
            return {"schema_version": 1, "entries": {}}
        return raw

    def _existing_skill_owners_unlocked(
        self,
        index_doc: dict[str, Any],
        *,
        owner_key: str | None = None,
    ) -> dict[str, str]:
        owners: dict[str, str] = {}
        for entry in index_doc.get("entries", {}).values():
            if not isinstance(entry, dict) or entry.get("status") != "active":
                continue
            if owner_key is not None and str(entry.get("owner_key") or "local") != owner_key:
                continue
            pkg_key = str(entry.get("package_key") or "")
            manifest = entry.get("manifest") if isinstance(entry.get("manifest"), dict) else {}
            for cap in manifest.get("capabilities", []):
                if isinstance(cap, dict) and cap.get("kind") in ("embedded_skill", "embedded_flow"):
                    owners[str(cap["key"])] = pkg_key
        return owners

    def inspect_zip(
        self,
        zip_bytes: bytes,
        *,
        owner_key: str = "local",
        max_bytes: int | None = None,
        declared_bundle_sha256: str | None = None,
        declared_content_digest: str | None = None,
        available_app_keys: set[str] | None = None,
        mapped_slots: set[str] | None = None,
        granted_org_skills: set[str] | None = None,
        host_capabilities: set[str] | frozenset[str] | None = None,
        limits: ArchiveLimits | None = None,
    ) -> tuple[InspectedPackage, dict[str, Any]]:
        """Validate a ZIP bundle and evaluate its InstallReport without mutating disk state."""
        inspected = inspect_package_zip(
            zip_bytes,
            max_bytes=max_bytes,
            declared_bundle_sha256=declared_bundle_sha256,
            declared_content_digest=declared_content_digest,
            limits=limits,
            index=self._vocab if self._vocab is not None else get_capability_index(),
        )
        with self._locked():
            index_doc = self._read_index_unlocked()
            skill_owners = self._existing_skill_owners_unlocked(index_doc, owner_key=owner_key)
        report = evaluate_install_report(
            inspected,
            client_version=self._client_version,
            existing_skill_owners=skill_owners,
            available_app_keys=available_app_keys,
            mapped_slots=mapped_slots,
            granted_org_skills=granted_org_skills,
            host_capabilities=host_capabilities,
        )
        return inspected, report

    def install_zip(
        self,
        zip_bytes: bytes,
        *,
        source: str,
        source_ref: str,
        owner_key: str = "local",
        remote_package_id: str | None = None,
        remote_revision_no: int | None = None,
        max_bytes: int | None = None,
        declared_bundle_sha256: str | None = None,
        declared_content_digest: str | None = None,
        available_app_keys: set[str] | None = None,
        mapped_slots: set[str] | None = None,
        granted_org_skills: set[str] | None = None,
        host_capabilities: set[str] | frozenset[str] | None = None,
    ) -> dict[str, Any]:
        """Atomically stage, verify, and register an owner-scoped package bundle; rejects blocked packages."""
        inspected = inspect_package_zip(
            zip_bytes,
            max_bytes=max_bytes,
            declared_bundle_sha256=declared_bundle_sha256,
            declared_content_digest=declared_content_digest,
            index=self._vocab if self._vocab is not None else get_capability_index(),
        )
        with self._locked():
            index_doc = self._read_index_unlocked()
            skill_owners = self._existing_skill_owners_unlocked(index_doc, owner_key=owner_key)
            report = evaluate_install_report(
                inspected,
                client_version=self._client_version,
                existing_skill_owners=skill_owners,
                available_app_keys=available_app_keys,
                mapped_slots=mapped_slots,
                granted_org_skills=granted_org_skills,
                host_capabilities=host_capabilities,
            )
            if report["status"] == "blocked":
                codes = [item["code"] for item in report["reasons"] if item.get("severity") == "blocking"]
                raise WorkbenchError(
                    422,
                    codes[0] if codes else "PACKAGE_INSTALL_BLOCKED",
                    f"助理包未通过安装检查：{', '.join(codes) or 'blocked'}",
                    detail={
                        "detail_key": "workbenchAssistants.errors.installBlocked",
                        "install_report": report,
                    },
                )

            # Stage files into temporary directory then atomically publish under content_digest.
            digest = inspected.content_digest
            store_dir = self._root / "store" / digest
            if not store_dir.exists():
                staging_root = self._root / "staging"
                staging_root.mkdir(parents=True, exist_ok=True)
                tmp_dir = Path(tempfile.mkdtemp(prefix="stage_", dir=str(staging_root)))
                try:
                    (tmp_dir / "bundle.zip").write_bytes(zip_bytes)
                    files_dir = tmp_dir / "files"
                    for rel_path, content in inspected.files.items():
                        dest = files_dir / rel_path
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        dest.write_bytes(content)
                    store_dir.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(tmp_dir, store_dir)
                except Exception:
                    shutil.rmtree(tmp_dir, ignore_errors=True)
                    raise

            owner_prefix = owner_key or "local"
            install_id = f"{owner_prefix}::{source}:{source_ref}"
            existing = index_doc["entries"].get(install_id)
            ref_sources = sorted(set(list((existing or {}).get("ref_sources") or []) + [source_ref]))
            now = utc_now_iso()
            record = InstalledPackageRecord(
                install_id=install_id,
                owner_key=owner_prefix,
                package_key=str(inspected.manifest["package_key"]),
                content_digest=digest,
                bundle_sha256=inspected.bundle_sha256,
                source=source,
                source_ref=source_ref,
                remote_package_id=remote_package_id,
                remote_revision_no=remote_revision_no,
                manifest=inspected.manifest,
                install_report=report,
                status="active",
                reason_code=None,
                ref_sources=ref_sources,
                installed_at=str((existing or {}).get("installed_at") or now),
                verified_at=now,
            )
            index_doc["entries"][install_id] = record.to_dict()
            _atomic_write_json(self._index_path(), index_doc)
            return record.to_dict()

    def list_installed(self, *, owner_key: str | None = None) -> list[dict[str, Any]]:
        """List registered installed/staged package records, filtered by owner_key when supplied."""
        with self._locked():
            index_doc = self._read_index_unlocked()
            entries = [
                entry
                for entry in index_doc.get("entries", {}).values()
                if isinstance(entry, dict)
                and (owner_key is None or str(entry.get("owner_key") or "local") == owner_key)
            ]
        return sorted(entries, key=lambda item: str(item.get("installed_at") or ""), reverse=True)

    def mark_verification_status(
        self,
        *,
        install_id: str,
        status: str,
        reason_code: str | None = None,
        owner_key: str | None = None,
    ) -> dict[str, Any] | None:
        """Update verification status (revocation-first) for an installed package entry."""
        with self._locked():
            index_doc = self._read_index_unlocked()
            entry = index_doc.get("entries", {}).get(install_id)
            if not isinstance(entry, dict):
                return None
            if owner_key is not None and str(entry.get("owner_key") or "local") != owner_key:
                return None
            entry["status"] = status
            entry["reason_code"] = reason_code
            entry["verified_at"] = utc_now_iso()
            index_doc["entries"][install_id] = entry
            _atomic_write_json(self._index_path(), index_doc)
            return dict(entry)

    def uninstall_reference(self, install_id: str, *, owner_key: str | None = None) -> bool:
        """Remove an owner-scoped install reference; blob cleanup runs safely via gc_unreferenced."""
        with self._locked():
            index_doc = self._read_index_unlocked()
            entry = index_doc.get("entries", {}).get(install_id)
            if not isinstance(entry, dict):
                return False
            if owner_key is not None and str(entry.get("owner_key") or "local") != owner_key:
                return False
            del index_doc["entries"][install_id]
            _atomic_write_json(self._index_path(), index_doc)
            return True

    def gc_unreferenced(self, *, pinned_digests: set[str] | None = None) -> list[str]:
        """Reclaim unreferenced content-addressed package directories without touching active refs."""
        pinned = set(pinned_digests or set())
        removed: list[str] = []
        with self._locked():
            index_doc = self._read_index_unlocked()
            active_digests = {
                str(entry.get("content_digest") or "")
                for entry in index_doc.get("entries", {}).values()
                if isinstance(entry, dict) and entry.get("content_digest")
            }
            protected = active_digests | pinned
            store_root = self._root / "store"
            if store_root.is_dir():
                for child in sorted(store_root.iterdir()):
                    if child.is_dir() and child.name not in protected:
                        shutil.rmtree(child, ignore_errors=True)
                        removed.append(child.name)
        return removed
