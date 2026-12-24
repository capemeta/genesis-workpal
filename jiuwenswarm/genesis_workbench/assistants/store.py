"""Cross-process safe local store for WorkPal App Assistant drafts, revisions, and diffs."""

from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any, Iterator

import portalocker

from jiuwenswarm.common.paths import get_workspace_root_dir
from jiuwenswarm.genesis_workbench.assistants.policy import (
    CapabilityPolicyProvider,
    EffectiveCapabilityPolicy,
    LocalUnrestrictedPolicy,
)
from jiuwenswarm.genesis_workbench.assistants.schema import (
    compute_content_digest,
    compute_execution_semantic_digest,
    sha256_canonical,
    validate_assembly_body,
    validate_frozen_revision,
    validate_test_run_receipt,
    validate_test_suite,
    validate_workspace_record,
)
from jiuwenswarm.genesis_workbench.assistants.vocabulary import (
    CapabilityIndex,
    check_export_portability,
    derive_risk_and_requirements,
    get_capability_index,
)
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.models import utc_now_iso

MAX_LOCAL_ASSISTANTS = 100
MAX_REVISIONS_PER_ASSISTANT = 50
_PACKAGE_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}[a-z0-9]$")


def atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    """Atomically persist UTF-8 JSON via same-directory temp file + fsync + replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    fd, tmp_name = tempfile.mkstemp(prefix="wb_assist_", suffix=".tmp", dir=str(path.parent))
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


def _owner_dir_key(owner_key: str) -> str:
    cleaned = (owner_key or "local-personal").strip() or "local-personal"
    if cleaned == "local-personal":
        return "local-personal"
    return sha256(cleaned.encode("utf-8")).hexdigest()[:32]


def _validate_package_key(package_key: str) -> str:
    cleaned = str(package_key or "").strip()
    if not _PACKAGE_KEY_RE.fullmatch(cleaned):
        raise WorkbenchError(
            400,
            "INVALID_PACKAGE_KEY",
            "助理标识仅允许小写字母、数字与连字符（长度 3–64）",
            detail={"detail_key": "workbenchAssistants.errors.invalidPackageKey"},
        )
    return cleaned


def _build_dependency_lock(
    body: dict[str, Any],
    *,
    vocab_index: CapabilityIndex,
) -> list[dict[str, str]]:
    """Build deterministic sorted dependency lock covering expert, capabilities, and vocabulary."""
    items: list[dict[str, str]] = [
        {
            "kind": "expert",
            "key": str(body["expert"]["expert_id"]),
            "digest": str(body["expert"]["revision_digest"]),
        },
        {
            "kind": "vocabulary",
            "key": vocab_index.vocab_version,
            "digest": vocab_index.vocab_digest,
        },
    ]
    for cap in body.get("capabilities", []):
        kind = cap.get("kind")
        if kind == "embedded_skill":
            items.append({
                "kind": "skill",
                "key": str(cap["skill_id"]),
                "digest": str(cap["revision_digest"]),
            })
        elif kind == "embedded_flow":
            flow_ref = cap["flow_ref"]
            items.append({
                "kind": "flow",
                "key": f"{flow_ref['namespace']}:{flow_ref['task_id']}@r{flow_ref['revision']}",
                "digest": str(flow_ref["definition_digest"]),
            })
        elif kind == "org_skill":
            items.append({
                "kind": "org_skill",
                "key": str(cap["ref"]["catalog_key"]),
                "digest": str(cap["ref"]["pin"]["checksum_sha256"]),
            })
        elif kind == "mcp_tool":
            contract_digest = str(
                cap.get("contract_digest")
                or sha256_canonical({"slot": cap["slot"], "tool": cap["tool"]}),
            )
            items.append({
                "kind": "mcp_contract",
                "key": f"{cap['slot']}.{cap['tool']}",
                "digest": contract_digest,
            })

    deduped: dict[tuple[str, str], dict[str, str]] = {}
    for item in items:
        deduped[(item["kind"], item["key"])] = item
    return [deduped[k] for k in sorted(deduped.keys())]


def _require_edit_permission(
    policy: EffectiveCapabilityPolicy,
    *,
    origin: str,
    local_target_bindings: list[dict[str, Any]],
) -> None:
    if origin == "dev":
        if not policy.allows("enterprise_dev"):
            raise WorkbenchError(
                403,
                "PERMISSION_DENIED",
                "缺少开发企业标准版权限",
                detail={
                    "detail_key": "workbenchAssistants.errors.permissionDenied",
                    "capability": "enterprise_dev",
                    "reason_code": policy.denial_reason("enterprise_dev"),
                },
            )
        return
    is_own_app = any(
        str(b.get("app_origin") or "") == "local_own" or str(b.get("app_instance_id") or "").startswith("local:")
        for b in local_target_bindings
    )
    required_cap = "local_app" if is_own_app else "personal"
    if not policy.allows(required_cap):
        raise WorkbenchError(
            403,
            "PERMISSION_DENIED",
            "缺少编辑该应用助理的权限",
            detail={
                "detail_key": "workbenchAssistants.errors.permissionDenied",
                "capability": required_cap,
                "reason_code": policy.denial_reason(required_cap),
            },
        )


def compute_revision_diff(rev_a: dict[str, Any], rev_b: dict[str, Any]) -> dict[str, Any]:
    """Compute structured, human-readable diff between two frozen revisions."""
    body_a = rev_a["body"]
    body_b = rev_b["body"]
    changes: list[dict[str, Any]] = []

    if body_a.get("name") != body_b.get("name"):
        changes.append({"section": "metadata", "kind": "modified", "field": "name", "from": body_a.get("name"), "to": body_b.get("name")})
    if body_a.get("description") != body_b.get("description"):
        changes.append({"section": "metadata", "kind": "modified", "field": "description"})
    if body_a.get("scope") != body_b.get("scope") or body_a.get("targets") != body_b.get("targets"):
        changes.append({"section": "scope", "kind": "modified", "from": body_a.get("targets", []), "to": body_b.get("targets", [])})
    if body_a.get("expert") != body_b.get("expert"):
        changes.append({
            "section": "expert",
            "kind": "modified",
            "from": body_a["expert"]["expert_id"],
            "to": body_b["expert"]["expert_id"],
        })

    caps_a = {c["key"]: c for c in body_a.get("capabilities", [])}
    caps_b = {c["key"]: c for c in body_b.get("capabilities", [])}
    for key in sorted(set(caps_a) | set(caps_b)):
        if key not in caps_a:
            changes.append({"section": "capabilities", "kind": "added", "key": key, "item_kind": caps_b[key]["kind"]})
        elif key not in caps_b:
            changes.append({"section": "capabilities", "kind": "removed", "key": key, "item_kind": caps_a[key]["kind"]})
        elif caps_a[key] != caps_b[key]:
            changes.append({"section": "capabilities", "kind": "modified", "key": key, "item_kind": caps_b[key]["kind"]})

    tasks_a = {t["task_key"]: t for t in body_a.get("tasks", [])}
    tasks_b = {t["task_key"]: t for t in body_b.get("tasks", [])}
    for key in sorted(set(tasks_a) | set(tasks_b)):
        if key not in tasks_a:
            changes.append({"section": "tasks", "kind": "added", "key": key})
        elif key not in tasks_b:
            changes.append({"section": "tasks", "kind": "removed", "key": key})
        elif tasks_a[key] != tasks_b[key]:
            changes.append({"section": "tasks", "kind": "modified", "key": key})

    slots_a = {s["slot"]: s for s in body_a.get("slots", [])}
    slots_b = {s["slot"]: s for s in body_b.get("slots", [])}
    for key in sorted(set(slots_a) | set(slots_b)):
        if key not in slots_a:
            changes.append({"section": "slots", "kind": "added", "key": key})
        elif key not in slots_b:
            changes.append({"section": "slots", "kind": "removed", "key": key})
        elif slots_a[key] != slots_b[key]:
            changes.append({"section": "slots", "kind": "modified", "key": key})

    derived_a = rev_a.get("derived") or {}
    derived_b = rev_b.get("derived") or {}
    if derived_a.get("ceiling") != derived_b.get("ceiling") or derived_a.get("egress") != derived_b.get("egress"):
        changes.append({
            "section": "risk",
            "kind": "modified",
            "from": {"ceiling": derived_a.get("ceiling"), "egress": derived_a.get("egress", [])},
            "to": {"ceiling": derived_b.get("ceiling"), "egress": derived_b.get("egress", [])},
        })

    return {
        "from_revision": rev_a["revision_no"],
        "to_revision": rev_b["revision_no"],
        "semantic_changed": rev_a["execution_semantic_digest"] != rev_b["execution_semantic_digest"],
        "content_changed": rev_a["content_digest"] != rev_b["content_digest"],
        "changes": changes,
    }


class AssistantWorkbenchStore:
    """Owner-isolated persistence store for local App Assistant assembly workspaces."""

    def __init__(
        self,
        *,
        base_dir: Path | None = None,
        policy_provider: CapabilityPolicyProvider | None = None,
        vocab_index: CapabilityIndex | None = None,
    ) -> None:
        self._base_dir = base_dir
        self._policy_provider = policy_provider if policy_provider is not None else LocalUnrestrictedPolicy()
        self._vocab_index = vocab_index if vocab_index is not None else get_capability_index()

    @property
    def policy_provider(self) -> CapabilityPolicyProvider:
        return self._policy_provider

    @property
    def vocab_index(self) -> CapabilityIndex:
        return self._vocab_index

    def _owner_root(self, owner_key: str) -> Path:
        root = (
            self._base_dir
            if self._base_dir is not None
            else (get_workspace_root_dir() / "workbench" / "assistants")
        ).resolve()
        owner_dir = root / _owner_dir_key(owner_key)
        owner_dir.mkdir(parents=True, exist_ok=True)
        return owner_dir

    def _package_dir(self, owner_key: str, package_key: str) -> Path:
        pkg_key = _validate_package_key(package_key)
        root = self._owner_root(owner_key)
        target = (root / pkg_key).resolve()
        if target.parent != root:
            raise WorkbenchError(403, "INVALID_PACKAGE_PATH", "助理存储路径无效")
        return target

    @contextmanager
    def _package_lock(self, owner_key: str, package_key: str) -> Iterator[None]:
        pkg_key = _validate_package_key(package_key)
        locks_dir = self._owner_root(owner_key) / ".locks"
        locks_dir.mkdir(parents=True, exist_ok=True)
        lock_path = locks_dir / f"{pkg_key}.lock"
        lock = portalocker.Lock(str(lock_path), mode="a", timeout=5)
        try:
            lock.acquire()
        except portalocker.exceptions.LockException as exc:
            raise WorkbenchError(
                409,
                "ASSISTANT_LOCK_BUSY",
                "该应用助理正在被另一个窗口修改，请稍后重试",
                detail={"detail_key": "workbenchAssistants.errors.lockBusy"},
            ) from exc
        try:
            yield
        finally:
            lock.release()

    def _record_path(self, pkg_dir: Path) -> Path:
        return pkg_dir / "workspace.json"

    def _revision_path(self, pkg_dir: Path, revision_no: int) -> Path:
        return pkg_dir / "revisions" / f"r{revision_no}.json"

    def _tests_path(self, pkg_dir: Path) -> Path:
        return pkg_dir / "tests.json"

    def _receipts_dir(self, pkg_dir: Path) -> Path:
        return pkg_dir / "receipts"

    def _read_json(self, path: Path) -> dict[str, Any] | None:
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except (OSError, ValueError):
            return None

    def _load_record_or_404(self, owner_key: str, package_key: str) -> tuple[Path, dict[str, Any]]:
        pkg_dir = self._package_dir(owner_key, package_key)
        record = self._read_json(self._record_path(pkg_dir))
        if record is None:
            raise WorkbenchError(
                404,
                "ASSISTANT_NOT_FOUND",
                "未找到指定的应用助理",
                detail={"detail_key": "workbenchAssistants.errors.notFound", "package_key": package_key},
            )
        return pkg_dir, record

    def list_summaries(self, owner_key: str) -> list[dict[str, Any]]:
        """Return lightweight summaries without loading models or connecting external MCP servers."""
        owner_root = self._owner_root(owner_key)
        summaries: list[dict[str, Any]] = []
        for entry in sorted(owner_root.iterdir(), key=lambda p: p.name):
            if not entry.is_dir() or entry.name.startswith("."):
                continue
            record = self._read_json(self._record_path(entry))
            if record is None:
                continue
            body = record.get("draft_body") or {}
            derived = derive_risk_and_requirements(body, index=self._vocab_index, verify_declared_uses=False)
            latest_rev_no = int(record.get("latest_revision_no") or 0)
            latest_rev = self._read_json(self._revision_path(entry, latest_rev_no)) if latest_rev_no > 0 else None
            latest_receipt = self._latest_receipt_for_dir(entry)
            summaries.append({
                "package_key": record["package_key"],
                "origin": record["origin"],
                "expert_id": str((body.get("expert") or {}).get("expert_id") or ""),
                "name": body.get("name"),
                "description": body.get("description"),
                "scope": body.get("scope"),
                "targets": body.get("targets", []),
                "local_target_bindings": record.get("local_target_bindings", []),
                "edit_version": record["edit_version"],
                "latest_revision_no": latest_rev_no,
                "active_revision_no": record.get("active_revision_no"),
                "derived": derived,
                "has_unfrozen_changes": (
                    latest_rev is None
                    or sha256_canonical(body) != sha256_canonical(latest_rev.get("body"))
                ),
                "latest_receipt_passed": bool(latest_receipt.get("passed")) if latest_receipt else None,
                "latest_receipt_revision": latest_receipt.get("revision_no") if latest_receipt else None,
                "updated_at": record.get("updated_at"),
            })
        summaries.sort(key=lambda item: str(item.get("updated_at") or ""), reverse=True)
        return summaries

    def _latest_receipt_for_dir(self, pkg_dir: Path) -> dict[str, Any] | None:
        receipts_dir = self._receipts_dir(pkg_dir)
        if not receipts_dir.is_dir():
            return None
        latest: dict[str, Any] | None = None
        for file in receipts_dir.iterdir():
            if not file.is_file() or file.suffix != ".json":
                continue
            item = self._read_json(file)
            if item is None:
                continue
            if latest is None or str(item.get("executed_at") or "") > str(latest.get("executed_at") or ""):
                latest = item
        return latest

    def list_receipts(self, owner_key: str, package_key: str) -> list[dict[str, Any]]:
        """List stored local test run receipts newest first."""
        pkg_dir, _ = self._load_record_or_404(owner_key, package_key)
        receipts_dir = self._receipts_dir(pkg_dir)
        if not receipts_dir.is_dir():
            return []
        items: list[dict[str, Any]] = []
        for file in receipts_dir.iterdir():
            if file.is_file() and file.suffix == ".json":
                parsed = self._read_json(file)
                if parsed is not None:
                    items.append(parsed)
        items.sort(key=lambda r: str(r.get("executed_at") or ""), reverse=True)
        return items

    def list_revisions(self, owner_key: str, package_key: str) -> list[dict[str, Any]]:
        """List immutable revisions newest first."""
        pkg_dir, _ = self._load_record_or_404(owner_key, package_key)
        rev_dir = pkg_dir / "revisions"
        if not rev_dir.is_dir():
            return []
        revs: list[dict[str, Any]] = []
        for file in rev_dir.iterdir():
            if file.is_file() and file.suffix == ".json":
                parsed = self._read_json(file)
                if parsed is not None:
                    revs.append(parsed)
        revs.sort(key=lambda r: int(r.get("revision_no") or 0), reverse=True)
        return revs

    def get_revision(self, owner_key: str, package_key: str, revision_no: int) -> dict[str, Any]:
        """Load a single immutable revision or raise 404."""
        pkg_dir, _ = self._load_record_or_404(owner_key, package_key)
        rev = self._read_json(self._revision_path(pkg_dir, revision_no))
        if rev is None:
            raise WorkbenchError(
                404,
                "ASSISTANT_REVISION_NOT_FOUND",
                f"未找到修订 r{revision_no}",
                detail={"detail_key": "workbenchAssistants.errors.revisionNotFound", "revision_no": revision_no},
            )
        return rev

    def get_workspace_record(self, owner_key: str, package_key: str) -> dict[str, Any]:
        """Return raw workspace record for an assistant."""
        _, record = self._load_record_or_404(owner_key, package_key)
        return deepcopy(record)

    def get_test_suite(self, owner_key: str, package_key: str) -> dict[str, Any]:
        """Load stored user/custom test suite (defaults to empty suite)."""
        pkg_dir, _ = self._load_record_or_404(owner_key, package_key)
        suite = self._read_json(self._tests_path(pkg_dir))
        if suite is None:
            return {"schema_version": 1, "cases": []}
        return suite

    def save_test_suite(self, owner_key: str, package_key: str, suite: dict[str, Any]) -> dict[str, Any]:
        """Persist validated user-authored test cases under package lock."""
        validate_test_suite(suite)
        policy = self._policy_provider.get_effective_policy(owner_key)
        with self._package_lock(owner_key, package_key):
            pkg_dir, record = self._load_record_or_404(owner_key, package_key)
            _require_edit_permission(
                policy,
                origin=record["origin"],
                local_target_bindings=record.get("local_target_bindings", []),
            )
            valid_task_keys = {str(t["task_key"]) for t in (record.get("draft_body") or {}).get("tasks", [])}
            latest_rev_no = int(record.get("latest_revision_no") or 0)
            if latest_rev_no > 0:
                latest_rev = self._read_json(self._revision_path(pkg_dir, latest_rev_no))
                if latest_rev is not None:
                    valid_task_keys.update(
                        str(t["task_key"]) for t in (latest_rev.get("body") or {}).get("tasks", [])
                    )
            cleaned_cases = [
                deepcopy(case)
                for case in suite.get("cases", [])
                if case.get("origin") == "user_authored"
            ]
            for case in cleaned_cases:
                if str(case.get("task_key") or "") not in valid_task_keys:
                    raise WorkbenchError(
                        422,
                        "TEST_SUITE_INVALID",
                        f"测试样例「{case['case_id']}」引用了不存在的任务入口：{case.get('task_key')}",
                        detail={"detail_key": "workbenchAssistants.errors.invalidCaseTaskKey", "case_id": case["case_id"]},
                    )
            persisted = {"schema_version": 1, "cases": cleaned_cases}
            validate_test_suite(persisted)
            atomic_write_json(self._tests_path(pkg_dir), persisted)
            return persisted

    def save_receipt(self, owner_key: str, package_key: str, receipt: dict[str, Any]) -> dict[str, Any]:
        """Persist a validated test run receipt."""
        validate_test_run_receipt(receipt)
        with self._package_lock(owner_key, package_key):
            pkg_dir, _ = self._load_record_or_404(owner_key, package_key)
            receipts_dir = self._receipts_dir(pkg_dir)
            receipts_dir.mkdir(parents=True, exist_ok=True)
            atomic_write_json(receipts_dir / f"{receipt['receipt_id']}.json", receipt)
            return deepcopy(receipt)

    def create_assistant(
        self,
        owner_key: str,
        *,
        origin: str,
        draft_body: dict[str, Any],
        local_target_bindings: list[dict[str, Any]] | None = None,
        local_slot_bindings: list[dict[str, Any]] | None = None,
        initial_freeze_note: str | None = None,
        flow_ops_by_key: dict[str, list[str]] | None = None,
        page_bound_flow_keys: set[str] | None = None,
    ) -> dict[str, Any]:
        """Create a new local assistant workspace (optionally freezing r1 immediately)."""
        if origin not in {"mine", "dev"}:
            raise WorkbenchError(400, "INVALID_ORIGIN", "助理来源必须是 mine 或 dev")
        pkg_key = _validate_package_key(str(draft_body.get("package_key") or ""))
        target_bindings = list(local_target_bindings or [])
        slot_bindings = list(local_slot_bindings or [])
        policy = self._policy_provider.get_effective_policy(owner_key)
        _require_edit_permission(policy, origin=origin, local_target_bindings=target_bindings)

        validate_assembly_body(
            draft_body,
            local_target_bindings=target_bindings,
            page_bound_flow_keys=page_bound_flow_keys,
            require_target_resolution=False,
        )
        # Recompute derived risk early to verify declared uses consistency.
        derive_risk_and_requirements(
            draft_body,
            flow_ops_by_key=flow_ops_by_key,
            index=self._vocab_index,
        )

        with self._package_lock(owner_key, pkg_key):
            owner_root = self._owner_root(owner_key)
            existing_count = sum(1 for p in owner_root.iterdir() if p.is_dir() and not p.name.startswith("."))
            pkg_dir = self._package_dir(owner_key, pkg_key)
            if self._record_path(pkg_dir).exists():
                raise WorkbenchError(
                    409,
                    "ASSISTANT_ALREADY_EXISTS",
                    f"已存在同标识的应用助理：{pkg_key}",
                    detail={"detail_key": "workbenchAssistants.errors.alreadyExists", "package_key": pkg_key},
                )
            if existing_count >= MAX_LOCAL_ASSISTANTS:
                raise WorkbenchError(
                    400,
                    "ASSISTANT_LIMIT_EXCEEDED",
                    f"本机应用助理数量已达上限（{MAX_LOCAL_ASSISTANTS} 个）",
                    detail={"detail_key": "workbenchAssistants.errors.limitExceeded", "limit": MAX_LOCAL_ASSISTANTS},
                )

            now = utc_now_iso()
            record: dict[str, Any] = {
                "schema_version": 1,
                "package_key": pkg_key,
                "origin": origin,
                "edit_version": 1,
                "base_revision_no": None,
                "draft_body": deepcopy(draft_body),
                "local_target_bindings": target_bindings,
                "local_slot_bindings": slot_bindings,
                "latest_revision_no": 0,
                "active_revision_no": None,
                "updated_at": now,
            }
            validate_workspace_record(record)
            atomic_write_json(self._record_path(pkg_dir), record)

        if initial_freeze_note is not None:
            self.freeze_revision(
                owner_key,
                pkg_key,
                expected_edit_version=1,
                note=initial_freeze_note,
                flow_ops_by_key=flow_ops_by_key,
                page_bound_flow_keys=page_bound_flow_keys,
            )
            return self.get_workspace_record(owner_key, pkg_key)
        return record

    def save_draft(
        self,
        owner_key: str,
        package_key: str,
        *,
        expected_edit_version: int,
        draft_body: dict[str, Any],
        local_target_bindings: list[dict[str, Any]] | None = None,
        local_slot_bindings: list[dict[str, Any]] | None = None,
        flow_ops_by_key: dict[str, list[str]] | None = None,
        page_bound_flow_keys: set[str] | None = None,
    ) -> dict[str, Any]:
        """Optimistically update editable workspace draft under cross-process lock."""
        pkg_key = _validate_package_key(package_key)
        if str(draft_body.get("package_key") or "") != pkg_key:
            raise WorkbenchError(400, "PACKAGE_KEY_IMMUTABLE", "不可修改已有助理的 package_key")

        policy = self._policy_provider.get_effective_policy(owner_key)
        with self._package_lock(owner_key, pkg_key):
            pkg_dir, current = self._load_record_or_404(owner_key, pkg_key)
            next_targets = (
                list(local_target_bindings)
                if local_target_bindings is not None
                else list(current.get("local_target_bindings") or [])
            )
            next_slots = (
                list(local_slot_bindings)
                if local_slot_bindings is not None
                else list(current.get("local_slot_bindings") or [])
            )
            _require_edit_permission(policy, origin=current["origin"], local_target_bindings=next_targets)
            if int(current["edit_version"]) != int(expected_edit_version):
                raise WorkbenchError(
                    409,
                    "ASSISTANT_EDIT_CONFLICT",
                    "该助理已在另一个窗口更新，请刷新后重试",
                    detail={
                        "detail_key": "workbenchAssistants.errors.editConflict",
                        "current_edit_version": current["edit_version"],
                        "expected_edit_version": expected_edit_version,
                    },
                )
            validate_assembly_body(
                draft_body,
                local_target_bindings=next_targets,
                page_bound_flow_keys=page_bound_flow_keys,
                require_target_resolution=False,
            )
            derive_risk_and_requirements(
                draft_body,
                flow_ops_by_key=flow_ops_by_key,
                index=self._vocab_index,
            )

            updated = deepcopy(current)
            updated["edit_version"] = int(current["edit_version"]) + 1
            updated["draft_body"] = deepcopy(draft_body)
            updated["local_target_bindings"] = next_targets
            updated["local_slot_bindings"] = next_slots
            updated["updated_at"] = utc_now_iso()
            validate_workspace_record(updated)
            atomic_write_json(self._record_path(pkg_dir), updated)
            return updated

    def freeze_revision(
        self,
        owner_key: str,
        package_key: str,
        *,
        expected_edit_version: int,
        note: str = "",
        flow_ops_by_key: dict[str, list[str]] | None = None,
        page_bound_flow_keys: set[str] | None = None,
        resolved_model_zone: str | None = None,
    ) -> dict[str, Any]:
        """Freeze the current validated draft into an immutable numbered revision."""
        pkg_key = _validate_package_key(package_key)
        policy = self._policy_provider.get_effective_policy(owner_key)

        with self._package_lock(owner_key, pkg_key):
            pkg_dir, current = self._load_record_or_404(owner_key, pkg_key)
            target_bindings = list(current.get("local_target_bindings") or [])
            _require_edit_permission(policy, origin=current["origin"], local_target_bindings=target_bindings)

            if int(current["edit_version"]) != int(expected_edit_version):
                raise WorkbenchError(
                    409,
                    "ASSISTANT_EDIT_CONFLICT",
                    "工作副本版本已变化，请刷新后再冻结修订",
                    detail={
                        "detail_key": "workbenchAssistants.errors.editConflict",
                        "current_edit_version": current["edit_version"],
                    },
                )

            next_rev_no = int(current.get("latest_revision_no") or 0) + 1
            if next_rev_no > MAX_REVISIONS_PER_ASSISTANT:
                raise WorkbenchError(
                    400,
                    "REVISION_LIMIT_EXCEEDED",
                    f"单个助理修订数量已达上限（{MAX_REVISIONS_PER_ASSISTANT}）",
                    detail={"detail_key": "workbenchAssistants.errors.revisionLimit"},
                )

            body = deepcopy(current["draft_body"])
            validate_assembly_body(
                body,
                local_target_bindings=target_bindings,
                page_bound_flow_keys=page_bound_flow_keys,
                require_target_resolution=(body.get("scope") == "page_bound"),
            )
            derived = derive_risk_and_requirements(
                body,
                flow_ops_by_key=flow_ops_by_key,
                resolved_model_zone=resolved_model_zone,
                index=self._vocab_index,
            )
            dep_lock = _build_dependency_lock(body, vocab_index=self._vocab_index)
            content_digest = compute_content_digest(body, dep_lock)
            exec_digest = compute_execution_semantic_digest(body, dep_lock)

            revision: dict[str, Any] = {
                "revision_no": next_rev_no,
                "package_key": pkg_key,
                "body": body,
                "dependency_lock": dep_lock,
                "content_digest": content_digest,
                "execution_semantic_digest": exec_digest,
                "derived": derived,
                "note": (note or "").strip()[:200],
                "created_at": utc_now_iso(),
                "frozen_for_submission": False,
            }
            validate_frozen_revision(revision)

            # Write immutable revision first, then atomically advance workspace pointers.
            atomic_write_json(self._revision_path(pkg_dir, next_rev_no), revision)
            updated = deepcopy(current)
            updated["latest_revision_no"] = next_rev_no
            updated["base_revision_no"] = next_rev_no
            updated["active_revision_no"] = next_rev_no
            updated["updated_at"] = utc_now_iso()
            validate_workspace_record(updated)
            atomic_write_json(self._record_path(pkg_dir), updated)
            return revision

    def rollback_to_revision(
        self,
        owner_key: str,
        package_key: str,
        *,
        target_revision_no: int,
        expected_edit_version: int,
        revoked_capability_keys: set[str] | None = None,
    ) -> dict[str, Any]:
        """Restore a historical revision as the new editable draft without reviving revoked abilities."""
        pkg_key = _validate_package_key(package_key)
        policy = self._policy_provider.get_effective_policy(owner_key)

        with self._package_lock(owner_key, pkg_key):
            pkg_dir, current = self._load_record_or_404(owner_key, pkg_key)
            target_bindings = list(current.get("local_target_bindings") or [])
            _require_edit_permission(policy, origin=current["origin"], local_target_bindings=target_bindings)

            if int(current["edit_version"]) != int(expected_edit_version):
                raise WorkbenchError(
                    409,
                    "ASSISTANT_EDIT_CONFLICT",
                    "工作副本版本已变化，请刷新后再回退",
                    detail={"detail_key": "workbenchAssistants.errors.editConflict"},
                )

            target_rev = self._read_json(self._revision_path(pkg_dir, target_revision_no))
            if target_rev is None:
                raise WorkbenchError(404, "ASSISTANT_REVISION_NOT_FOUND", f"未找到修订 r{target_revision_no}")

            restored_body = deepcopy(target_rev["body"])
            # Never resurrect capabilities explicitly revoked since that revision.
            if revoked_capability_keys:
                revoked_hit = [
                    cap["key"]
                    for cap in restored_body.get("capabilities", [])
                    if cap["key"] in revoked_capability_keys
                ]
                if revoked_hit:
                    raise WorkbenchError(
                        403,
                        "REVOKED_CAPABILITY_CANNOT_BE_RESTORED",
                        f"历史修订 r{target_revision_no} 包含已撤权能力，禁止回退恢复：{', '.join(revoked_hit)}",
                        detail={
                            "detail_key": "workbenchAssistants.errors.rollbackRevokedCapability",
                            "capabilities": revoked_hit,
                        },
                    )

            # Check flow design permission if the historical revision includes executable flows.
            has_flow = any(cap.get("kind") == "embedded_flow" for cap in restored_body.get("capabilities", []))
            if has_flow and not policy.allows("flow"):
                raise WorkbenchError(
                    403,
                    "PERMISSION_DENIED",
                    "当前账号已无流程设计权限，不能回退含流程的历史修订",
                    detail={"detail_key": "workbenchAssistants.errors.permissionDenied", "capability": "flow"},
                )

            validate_assembly_body(restored_body, local_target_bindings=target_bindings, require_target_resolution=False)
            updated = deepcopy(current)
            updated["edit_version"] = int(current["edit_version"]) + 1
            updated["base_revision_no"] = target_revision_no
            updated["draft_body"] = restored_body
            updated["updated_at"] = utc_now_iso()
            validate_workspace_record(updated)
            atomic_write_json(self._record_path(pkg_dir), updated)
            return updated

    def diff_revisions(self, owner_key: str, package_key: str, from_rev: int, to_rev: int) -> dict[str, Any]:
        """Return structured diff between two frozen revisions."""
        rev_a = self.get_revision(owner_key, package_key, from_rev)
        rev_b = self.get_revision(owner_key, package_key, to_rev)
        return compute_revision_diff(rev_a, rev_b)

    def delete_assistant(self, owner_key: str, package_key: str, *, expected_edit_version: int) -> dict[str, Any]:
        """Delete a local draft assistant (never affects already published enterprise releases)."""
        pkg_key = _validate_package_key(package_key)
        policy = self._policy_provider.get_effective_policy(owner_key)
        with self._package_lock(owner_key, pkg_key):
            pkg_dir, current = self._load_record_or_404(owner_key, pkg_key)
            _require_edit_permission(
                policy,
                origin=current["origin"],
                local_target_bindings=list(current.get("local_target_bindings") or []),
            )
            if int(current["edit_version"]) != int(expected_edit_version):
                raise WorkbenchError(409, "ASSISTANT_EDIT_CONFLICT", "工作副本版本已变化，请刷新后再删除")
            import shutil

            shutil.rmtree(pkg_dir)
            return {"deleted": True, "package_key": pkg_key}

    def check_portability(self, owner_key: str, package_key: str, *, revision_no: int | None = None) -> dict[str, Any]:
        """Run portability preflight against Platform manifest v1.0 rules."""
        record = self.get_workspace_record(owner_key, package_key)
        if revision_no is not None:
            rev = self.get_revision(owner_key, package_key, revision_no)
            body = rev["body"]
            derived = rev["derived"]
        else:
            body = record["draft_body"]
            derived = derive_risk_and_requirements(body, index=self._vocab_index, verify_declared_uses=False)
        return check_export_portability(
            body,
            derived,
            local_target_bindings=record.get("local_target_bindings", []),
            index=self._vocab_index,
        )
