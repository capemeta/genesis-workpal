"""P6.3 ExtensionRuntimeService: isolated post-run supplements, fixed-order dual locks, and idempotency.

Strictly implements the P6.3/P6.4 isolation invariants without touching P5.6 active files:
- Independent physical directory per ``(workspace_id, owner_key, source_session_id, extension_id)``
  under ``<workspace_root>/workbench_extensions/<ext_session_id>/``.
- Preview phase holds NO long lock while awaiting user confirmation (default TTL 5 minutes).
- Confirm phase checks ``(owner_key, request_id)`` idempotency FIRST, then acquires session locks
  in strict ascending lexicographical order ``(min(a, b), max(a, b))`` to guarantee zero deadlocks.
- Execution phase holds NO source lock and consumes ONLY the atomic ``input_projection.json`` copy.
- Main verified report and main verification state are NEVER mutated; sibling extensions are independent.
"""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any, Callable, Iterator, Protocol
from uuid import uuid4

import portalocker

from jiuwenswarm.common.paths import get_workspace_root_dir
from jiuwenswarm.genesis_workbench.assistants.delegate_sandbox import (
    DelegateBudget,
    DelegateRequest,
    ReadOnlyDelegateSandbox,
)
from jiuwenswarm.genesis_workbench.assistants.projection_contracts import (
    STATUS_COUNTS_CONTRACT_ID,
    VERIFIED_SUMMARY_TABLE_CONTRACT_ID,
    extract_whitelisted_projection,
)
from jiuwenswarm.genesis_workbench.assistants.schema import sha256_canonical
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.models import utc_now_iso

DEFAULT_PREVIEW_TTL_SECONDS = 300
MAX_PREVIEW_TTL_SECONDS = 300
VALID_RECEIVER_KINDS: frozenset[str] = frozenset({"local_formatter", "local_skill", "local_subagent"})
VALID_FORMATTER_IDS: frozenset[str] = frozenset({"summary_bullets@1", "markdown_brief@1", "table_highlight@1"})
_PREVIEW_ID_RE = re.compile(r"^extprv_[a-f0-9]{16,32}$")
_RUN_ID_RE = re.compile(r"^extrun_[a-f0-9]{16,32}$")


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    fd, tmp_name = tempfile.mkstemp(prefix=".ext_", suffix=".tmp", dir=str(path.parent))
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


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        parsed = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed
    except ValueError:
        return None


def derive_extension_session_id(
    *,
    workspace_id: str,
    owner_key: str,
    source_session_id: str,
    extension_id: str,
) -> str:
    """Deterministically derive an isolated extension session directory ID."""
    seed = f"{workspace_id}|{owner_key}|{source_session_id}|{extension_id}".encode("utf-8")
    return f"ext_{hashlib.sha256(seed).hexdigest()[:24]}"


@dataclass(frozen=True)
class ExtensionPolicySwitches:
    """Four-combination independent switches governing standalone personal vs post-run extensions."""

    personal_independent_enabled: bool = True
    personal_extension_enabled: bool = True
    allowed_extension_slots: tuple[str, ...] = ("format_summary", "review_check")
    allow_external_transfer: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "personal_independent_enabled": self.personal_independent_enabled,
            "personal_extension_enabled": self.personal_extension_enabled,
            "allowed_extension_slots": list(self.allowed_extension_slots),
            "allow_external_transfer": self.allow_external_transfer,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> ExtensionPolicySwitches:
        data = raw if isinstance(raw, dict) else {}
        slots = data.get("allowed_extension_slots")
        parsed_slots = (
            tuple(str(s) for s in slots)
            if isinstance(slots, list)
            else ("format_summary", "review_check")
        )
        return cls(
            personal_independent_enabled=bool(data.get("personal_independent_enabled", True)),
            personal_extension_enabled=bool(data.get("personal_extension_enabled", True)),
            allowed_extension_slots=parsed_slots,
            allow_external_transfer=bool(data.get("allow_external_transfer", False)),
        )


@dataclass(frozen=True)
class SourceRunSnapshot:
    """Authoritative server-side snapshot of a main run eligible for whitelisted projection."""

    workspace_id: str
    owner_key: str
    source_session_id: str
    source_run_id: str
    source_state_version: int
    source_run_digest: str
    status: str  # completed | running | failed | cancelled
    verification: str  # pass | unknown | partial | fail
    deleted: bool = False
    policy_switches: ExtensionPolicySwitches = field(default_factory=ExtensionPolicySwitches)
    projection_sources: dict[str, dict[str, Any]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "workspace_id": self.workspace_id,
            "owner_key": self.owner_key,
            "source_session_id": self.source_session_id,
            "source_run_id": self.source_run_id,
            "source_state_version": self.source_state_version,
            "source_run_digest": self.source_run_digest,
            "status": self.status,
            "verification": self.verification,
            "deleted": self.deleted,
            "policy_switches": self.policy_switches.to_dict(),
            "projection_sources": self.projection_sources,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> SourceRunSnapshot:
        return cls(
            workspace_id=str(raw.get("workspace_id") or "default"),
            owner_key=str(raw.get("owner_key") or ""),
            source_session_id=str(raw.get("source_session_id") or ""),
            source_run_id=str(raw.get("source_run_id") or ""),
            source_state_version=int(raw.get("source_state_version") or 1),
            source_run_digest=str(raw.get("source_run_digest") or ""),
            status=str(raw.get("status") or "completed"),
            verification=str(raw.get("verification") or "unknown"),
            deleted=bool(raw.get("deleted", False)),
            policy_switches=ExtensionPolicySwitches.from_dict(raw.get("policy_switches")),
            projection_sources=dict(raw.get("projection_sources") or {}),
        )


class SourceRunSnapshotProvider(Protocol):
    """Decoupled server-side source snapshot lookup (implemented by runtime_execution in P6.2b)."""

    def get_snapshot(
        self,
        *,
        workspace_id: str,
        owner_key: str,
        source_session_id: str,
        source_run_id: str,
    ) -> SourceRunSnapshot | None:
        """Fetch authoritative main run snapshot; never reads client-supplied projection data."""


class FileBackedSourceRunRegistry:
    """Isolated file-backed snapshot registry for standalone P6.3/P6.4 operation and testing."""

    def __init__(self, *, workspace_root: Path | None = None) -> None:
        self._workspace_root = workspace_root

    def _dir(self) -> Path:
        root = self._workspace_root if self._workspace_root is not None else get_workspace_root_dir()
        return root / "workbench_extensions" / ".source_snapshots"

    def _path(self, source_session_id: str, source_run_id: str) -> Path:
        digest = hashlib.sha256(f"{source_session_id}|{source_run_id}".encode("utf-8")).hexdigest()[:32]
        return self._dir() / f"{digest}.json"

    def put_snapshot(self, snapshot: SourceRunSnapshot) -> None:
        _atomic_write_json(self._path(snapshot.source_session_id, snapshot.source_run_id), snapshot.to_dict())

    def mark_session_deleted(self, source_session_id: str) -> int:
        updated = 0
        folder = self._dir()
        if not folder.is_dir():
            return 0
        for path in sorted(folder.glob("*.json")):
            raw = _read_json(path)
            if raw is not None and raw.get("source_session_id") == source_session_id:
                raw["deleted"] = True
                raw["source_state_version"] = int(raw.get("source_state_version") or 1) + 1
                _atomic_write_json(path, raw)
                updated += 1
        return updated

    def get_snapshot(
        self,
        *,
        workspace_id: str,
        owner_key: str,
        source_session_id: str,
        source_run_id: str,
    ) -> SourceRunSnapshot | None:
        raw = _read_json(self._path(source_session_id, source_run_id))
        if raw is None:
            return None
        snap = SourceRunSnapshot.from_dict(raw)
        if snap.workspace_id != workspace_id:
            return None
        return snap


def _run_deterministic_local_formatter(
    formatter_id: str,
    contract_id: str,
    projected_fields: dict[str, Any],
) -> dict[str, Any]:
    """Pure local deterministic formatter (zero model call, zero data egress)."""
    effective_fmt = formatter_id if formatter_id in VALID_FORMATTER_IDS else "summary_bullets@1"
    scope = str(projected_fields.get("scope_summary") or "")
    lines: list[str] = []

    if contract_id == STATUS_COUNTS_CONTRACT_ID:
        unit = str(projected_fields.get("metric_unit") or "条")
        lines.append(f"### 统计汇总（{scope}）")
        lines.append(f"- 核验总量：**{projected_fields.get('total_count', 0)} {unit}**")
        for dim in projected_fields.get("dimensions", []):
            dim_name = str(dim.get("name") or "")
            buckets = dim.get("buckets") or []
            if effective_fmt == "markdown_brief@1":
                joined = "；".join(
                    f"{b['label']} {b['count']}" + (f"（{b['ratio']}）" if "ratio" in b else "")
                    for b in buckets
                )
                lines.append(f"- **{dim_name}**：{joined}")
            else:
                lines.append(f"\n**{dim_name}**")
                for b in buckets:
                    ratio_part = f" ({b['ratio']})" if "ratio" in b else ""
                    lines.append(f"  - {b['label']}：{b['count']}{ratio_part}")
    elif contract_id == VERIFIED_SUMMARY_TABLE_CONTRACT_ID:
        title = str(projected_fields.get("title") or "汇总表")
        columns = list(projected_fields.get("columns") or [])
        rows = list(projected_fields.get("rows") or [])
        checks = projected_fields.get("checks_summary") or {}
        lines.append(f"### {title}")
        lines.append(f"> 范围：{scope} · 主核验通过：{checks.get('passed', 0)}/{checks.get('total', 0)}")
        if columns:
            lines.append("")
            lines.append("| " + " | ".join(columns) + " |")
            lines.append("| " + " | ".join("---" for _ in columns) + " |")
            for row in rows:
                lines.append("| " + " | ".join("" if c is None else str(c) for c in row) + " |")

    return {
        "result_kind": "deterministic_format",
        "formatter_id": effective_fmt,
        "can_upgrade_main_verification": False,
        "formatted_markdown": "\n".join(lines),
        "summary": f"已按本机排版模板（{effective_fmt}）完成整理，未调用远程模型且未修改主报告。",
        "model_egress_zone": "local",
    }


ReceiverDigestResolver = Callable[[str, str], str | None]


class ExtensionRuntimeService:
    """Isolated runtime service for P6.3 bounded supplements and P6.4 read-only delegation."""

    def __init__(
        self,
        *,
        source_provider: SourceRunSnapshotProvider,
        delegate_sandbox: ReadOnlyDelegateSandbox | None = None,
        workspace_root: Path | None = None,
        now_fn: Callable[[], datetime] | None = None,
        receiver_digest_resolver: ReceiverDigestResolver | None = None,
    ) -> None:
        self._source_provider = source_provider
        self._delegate_sandbox = delegate_sandbox if delegate_sandbox is not None else ReadOnlyDelegateSandbox()
        self._workspace_root = workspace_root
        self._now_fn = now_fn or (lambda: datetime.now(timezone.utc))
        self._receiver_digest_resolver = receiver_digest_resolver

    @property
    def delegate_sandbox(self) -> ReadOnlyDelegateSandbox:
        return self._delegate_sandbox

    @property
    def workspace_root(self) -> Path | None:
        return self._workspace_root

    @contextmanager
    def lock_source_session(self, source_session_id: str) -> Iterator[None]:
        """Acquire the source session activity lock shared with cross-session dual-lock confirmation."""
        with self._acquire_ordered_session_locks(source_session_id):
            yield

    def _base_dir(self) -> Path:
        root = self._workspace_root if self._workspace_root is not None else get_workspace_root_dir()
        return root / "workbench_extensions"

    def _ext_dir(self, ext_session_id: str) -> Path:
        return self._base_dir() / ext_session_id

    def _locks_dir(self) -> Path:
        return self._base_dir() / ".locks"

    def _lock_path_for_id(self, lock_id: str) -> Path:
        digest = hashlib.sha256(lock_id.encode("utf-8")).hexdigest()[:32]
        return self._locks_dir() / f"{digest}.lock"

    @contextmanager
    def _acquire_ordered_session_locks(self, *session_ids: str) -> Iterator[None]:
        """Acquire session locks strictly in ascending lexicographical order (deadlock-free)."""
        ordered = sorted({sid for sid in session_ids if sid})
        lock_dir = self._locks_dir()
        lock_dir.mkdir(parents=True, exist_ok=True)
        with ExitStack() as stack:
            for sid in ordered:
                lock_file = self._lock_path_for_id(sid)
                stack.enter_context(portalocker.Lock(str(lock_file), mode="a+", timeout=15))
            yield

    def _load_authorized_snapshot(
        self,
        *,
        workspace_id: str,
        owner_key: str,
        source_session_id: str,
        source_run_id: str,
    ) -> SourceRunSnapshot:
        snap = self._source_provider.get_snapshot(
            workspace_id=workspace_id,
            owner_key=owner_key,
            source_session_id=source_session_id,
            source_run_id=source_run_id,
        )
        if snap is None:
            raise WorkbenchError(
                404,
                "SOURCE_RUN_NOT_FOUND",
                "未找到来源主运行记录",
                detail={"detail_key": "workbenchAssistants.extensions.errors.sourceRunNotFound"},
            )
        if snap.owner_key != owner_key or snap.workspace_id != workspace_id:
            raise WorkbenchError(
                403,
                "SOURCE_ACCESS_DENIED",
                "无权访问该来源会话的主运行结果",
                detail={"detail_key": "workbenchAssistants.extensions.errors.sourceAccessDenied"},
            )
        if snap.deleted:
            raise WorkbenchError(
                410,
                "SOURCE_SESSION_DELETED",
                "来源会话已删除，无法继续创建或提交补充运行",
                detail={"detail_key": "workbenchAssistants.extensions.errors.sourceSessionDeleted"},
            )
        if snap.status != "completed":
            raise WorkbenchError(
                409,
                "SOURCE_RUN_NOT_COMPLETED",
                "主运行尚未完成，暂不可发起补充处理",
                detail={"detail_key": "workbenchAssistants.extensions.errors.sourceRunNotCompleted"},
            )
        if snap.verification != "pass":
            raise WorkbenchError(
                422,
                "SOURCE_NOT_VERIFIED",
                "主运行未通过核验（verification != pass），禁止发起补充或升级结论",
                detail={"detail_key": "workbenchAssistants.extensions.errors.sourceNotVerified"},
            )
        return snap

    def _validate_policy_and_receiver(
        self,
        *,
        snap: SourceRunSnapshot,
        slot: str,
        receiver_kind: str,
        receiver_id: str,
        receiver_revision_digest: str,
        purpose: str,
        model_egress_zone: str,
        allowed_tools: tuple[str, ...],
        budget: DelegateBudget,
        current_depth: int,
    ) -> None:
        switches = snap.policy_switches
        if not switches.personal_extension_enabled:
            raise WorkbenchError(
                403,
                "EXTENSION_POLICY_DISABLED",
                "当前应用策略已关闭个人增强补充入口（独立个人助理开关不受此项影响）",
                detail={"detail_key": "workbenchAssistants.extensions.errors.extensionPolicyDisabled"},
            )
        if slot not in switches.allowed_extension_slots:
            raise WorkbenchError(
                403,
                "EXTENSION_SLOT_FORBIDDEN",
                f"当前应用策略未开放补充插槽：{slot}",
                detail={"detail_key": "workbenchAssistants.extensions.errors.extensionSlotForbidden", "slot": slot},
            )
        if receiver_kind not in VALID_RECEIVER_KINDS:
            raise WorkbenchError(
                400,
                "INVALID_RECEIVER_KIND",
                f"不支持的补充接收方类型：{receiver_kind}",
                detail={"detail_key": "workbenchAssistants.extensions.errors.invalidReceiverKind"},
            )
        if receiver_kind == "local_formatter" and receiver_id not in VALID_FORMATTER_IDS:
            raise WorkbenchError(
                422,
                "UNKNOWN_LOCAL_FORMATTER",
                f"未注册的本机排版模板：{receiver_id}",
                detail={
                    "detail_key": "workbenchAssistants.extensions.errors.invalidReceiverKind",
                    "formatter_id": receiver_id,
                },
            )
        if self._receiver_digest_resolver is not None:
            live_digest = self._receiver_digest_resolver(receiver_kind, receiver_id)
            if live_digest is None or live_digest != receiver_revision_digest:
                raise WorkbenchError(
                    409,
                    "RECEIVER_REVISION_DRIFTED",
                    "接收方能力修订已发生变化，请重新生成预览并确认",
                    detail={"detail_key": "workbenchAssistants.extensions.errors.receiverRevisionDrifted"},
                )

        if receiver_kind in {"local_skill", "local_subagent"}:
            self._delegate_sandbox.preflight(
                DelegateRequest(
                    extension_id=receiver_id,
                    receiver_kind=receiver_kind,
                    purpose=purpose,
                    contract_id=STATUS_COUNTS_CONTRACT_ID,
                    projected_fields={},
                    model_egress_zone=model_egress_zone,
                    allow_external_transfer=switches.allow_external_transfer,
                    allowed_tools=allowed_tools,
                    current_depth=current_depth,
                    budget=budget,
                ),
            )

    def create_preview(
        self,
        *,
        workspace_id: str,
        owner_key: str,
        source_session_id: str,
        source_run_id: str,
        extension_id: str,
        slot: str,
        contract_id: str,
        receiver_kind: str,
        receiver_id: str,
        receiver_revision_digest: str,
        purpose: str = "format",
        model_egress_zone: str = "local",
        allowed_tools: list[str] | tuple[str, ...] = (),
        budget_override: dict[str, Any] | None = None,
        current_depth: int = 0,
        ttl_seconds: int = DEFAULT_PREVIEW_TTL_SECONDS,
    ) -> dict[str, Any]:
        """Generate a bounded TTL whitelisted projection preview without holding any long lock."""
        if not extension_id or not receiver_id or not receiver_revision_digest:
            raise WorkbenchError(400, "INVALID_REQUEST", "extension_id、receiver_id 与 receiver_revision_digest 不能为空")

        snap = self._load_authorized_snapshot(
            workspace_id=workspace_id,
            owner_key=owner_key,
            source_session_id=source_session_id,
            source_run_id=source_run_id,
        )
        budget = DelegateBudget.clamped(
            max_steps=(budget_override or {}).get("max_steps"),
            max_output_bytes=(budget_override or {}).get("max_output_bytes"),
            timeout_ms=(budget_override or {}).get("timeout_ms"),
        )
        effective_zone = "local" if receiver_kind == "local_formatter" else model_egress_zone
        tools_tuple = tuple(str(t) for t in allowed_tools)

        self._validate_policy_and_receiver(
            snap=snap,
            slot=slot,
            receiver_kind=receiver_kind,
            receiver_id=receiver_id,
            receiver_revision_digest=receiver_revision_digest,
            purpose=purpose,
            model_egress_zone=effective_zone,
            allowed_tools=tools_tuple,
            budget=budget,
            current_depth=current_depth,
        )

        raw_source = snap.projection_sources.get(contract_id)
        if not isinstance(raw_source, dict):
            raise WorkbenchError(
                422,
                "PROJECTION_SOURCE_MISSING",
                f"主运行未产出契约 {contract_id} 所需的已核验结构化汇总",
                detail={
                    "detail_key": "workbenchAssistants.extensions.errors.projectionSourceMissing",
                    "contract_id": contract_id,
                },
            )
        projected = extract_whitelisted_projection(
            contract_id,
            source_verification=snap.verification,
            source_payload=raw_source,
        )

        ext_session_id = derive_extension_session_id(
            workspace_id=workspace_id,
            owner_key=owner_key,
            source_session_id=source_session_id,
            extension_id=extension_id,
        )
        now = self._now_fn()
        clamped_ttl = max(1, min(int(ttl_seconds), MAX_PREVIEW_TTL_SECONDS))
        expires_at = (now + timedelta(seconds=clamped_ttl)).isoformat()
        preview_id = f"extprv_{uuid4().hex[:20]}"

        digest_basis = {
            "workspace_id": workspace_id,
            "owner_key": owner_key,
            "source_session_id": source_session_id,
            "source_run_id": source_run_id,
            "source_run_digest": snap.source_run_digest,
            "source_state_version": snap.source_state_version,
            "extension_id": extension_id,
            "slot": slot,
            "receiver_kind": receiver_kind,
            "receiver_id": receiver_id,
            "receiver_revision_digest": receiver_revision_digest,
            "purpose": purpose,
            "model_egress_zone": effective_zone,
            "contract_id": contract_id,
            "projection_digest": projected["projection_digest"],
        }
        preview_digest = sha256_canonical(digest_basis)

        confirmation_mode = "inline_quick_apply" if receiver_kind == "local_formatter" else "explicit_consent_card"
        destination_egress = (
            [] if effective_zone == "local" else [f"model:{effective_zone}"]
        )

        record: dict[str, Any] = {
            "schema_version": 1,
            "preview_id": preview_id,
            "preview_digest": preview_digest,
            "workspace_id": workspace_id,
            "owner_key": owner_key,
            "ext_session_id": ext_session_id,
            "extension_id": extension_id,
            "slot": slot,
            "source_run_ref": {
                "source_session_id": source_session_id,
                "source_run_id": source_run_id,
                "source_run_digest": snap.source_run_digest,
                "source_state_version": snap.source_state_version,
            },
            "receiver": {
                "kind": receiver_kind,
                "id": receiver_id,
                "revision_digest": receiver_revision_digest,
                "purpose": purpose,
                "model_egress_zone": effective_zone,
                "allowed_tools": list(tools_tuple),
            },
            "budget": budget.to_dict(),
            "current_depth": current_depth,
            "input_contract": contract_id,
            "projected_fields": projected["projected_fields"],
            "projected_field_names": projected["projected_field_names"],
            "byte_size": projected["byte_size"],
            "max_bytes": projected["max_bytes"],
            "projection_digest": projected["projection_digest"],
            "destination_egress": destination_egress,
            "confirmation_mode": confirmation_mode,
            "created_at": now.isoformat(),
            "expires_at": expires_at,
            "consumed": False,
        }
        preview_path = self._ext_dir(ext_session_id) / "previews" / f"{preview_id}.json"
        _atomic_write_json(preview_path, record)
        return record

    def _find_preview_path(self, preview_id: str) -> Path | None:
        if not _PREVIEW_ID_RE.fullmatch(str(preview_id or "")):
            return None
        base = self._base_dir()
        if not base.is_dir():
            return None
        for ext_dir in sorted(base.iterdir()):
            if not ext_dir.is_dir() or ext_dir.name.startswith("."):
                continue
            candidate = ext_dir / "previews" / f"{preview_id}.json"
            if candidate.is_file():
                return candidate
        return None

    def _find_run_path(self, run_id: str) -> Path | None:
        if not _RUN_ID_RE.fullmatch(str(run_id or "")):
            return None
        base = self._base_dir()
        if not base.is_dir():
            return None
        for ext_dir in sorted(base.iterdir()):
            if not ext_dir.is_dir() or ext_dir.name.startswith("."):
                continue
            candidate = ext_dir / "runs" / run_id / "run.json"
            if candidate.is_file():
                return candidate
        return None

    def _is_cancel_requested(self, run_dir: Path) -> bool:
        return (run_dir / "cancel.flag").exists()

    def confirm_and_run(
        self,
        *,
        workspace_id: str,
        owner_key: str,
        request_id: str,
        preview_id: str,
        preview_digest: str,
        expected_source_state_version: int,
        required_by_parent_request: bool = False,
        client_projected_fields: Any = None,
    ) -> dict[str, Any]:
        """Confirm a preview and run isolated extension (idempotency-first + lexicographical dual lock)."""
        if client_projected_fields is not None:
            raise WorkbenchError(
                422,
                "CLIENT_PROJECTION_OVERRIDE_FORBIDDEN",
                "客户端禁止修改或回传投影数据覆盖服务端核验原值",
                detail={"detail_key": "workbenchAssistants.extensions.errors.clientProjectionOverrideForbidden"},
            )
        cleaned_req_id = str(request_id or "").strip()
        if not cleaned_req_id:
            raise WorkbenchError(400, "INVALID_REQUEST", "request_id 不能为空")

        preview_path = self._find_preview_path(preview_id)
        if preview_path is None:
            raise WorkbenchError(
                404,
                "PREVIEW_NOT_FOUND",
                "未找到对应的投影预览令牌",
                detail={"detail_key": "workbenchAssistants.extensions.errors.previewNotFound"},
            )
        preview_hint = _read_json(preview_path)
        if preview_hint is None:
            raise WorkbenchError(404, "PREVIEW_NOT_FOUND", "投影预览令牌已损坏或不存在")
        if preview_hint.get("owner_key") != owner_key or preview_hint.get("workspace_id") != workspace_id:
            raise WorkbenchError(
                403,
                "PREVIEW_ACCESS_DENIED",
                "无权消费其他主体的投影预览令牌",
                detail={"detail_key": "workbenchAssistants.extensions.errors.sourceAccessDenied"},
            )

        ext_session_id = str(preview_hint["ext_session_id"])
        source_session_id = str(preview_hint["source_run_ref"]["source_session_id"])
        ext_dir = self._ext_dir(ext_session_id)
        idem_path = ext_dir / "idempotency.json"
        request_fingerprint = sha256_canonical({
            "preview_id": preview_id,
            "preview_digest": preview_digest,
            "expected_source_state_version": int(expected_source_state_version),
            "required_by_parent_request": bool(required_by_parent_request),
        })

        # Step A: Idempotency-first check under ext_session lock (safe against retries after preview consumption).
        with self._acquire_ordered_session_locks(ext_session_id):
            idem_doc = _read_json(idem_path) or {"records": {}}
            idem_key = f"{owner_key}::{cleaned_req_id}"
            existing_idem = (idem_doc.get("records") or {}).get(idem_key)
            if isinstance(existing_idem, dict):
                if existing_idem.get("request_fingerprint") != request_fingerprint:
                    raise WorkbenchError(
                        409,
                        "IDEMPOTENCY_CONFLICT",
                        "相同 request_id 携带了不同的确认参数",
                        detail={"detail_key": "workbenchAssistants.errors.idempotencyConflict"},
                    )
                existing_run_id = str(existing_idem["ext_run_id"])
                existing_run = _read_json(ext_dir / "runs" / existing_run_id / "run.json")
                if existing_run is not None:
                    return existing_run

        # Step B: Acquire fixed lexicographical dual lock (min, max) -> re-verify & commit isolated input copy.
        ext_run_id = f"extrun_{uuid4().hex[:20]}"
        run_dir = ext_dir / "runs" / ext_run_id
        input_copy_path = run_dir / "input_projection.json"
        run_record_path = run_dir / "run.json"

        with self._acquire_ordered_session_locks(source_session_id, ext_session_id):
            # Double-check idempotency inside dual lock to close any race between Step A and Step B.
            idem_doc = _read_json(idem_path) or {"records": {}}
            idem_key = f"{owner_key}::{cleaned_req_id}"
            existing_idem = (idem_doc.get("records") or {}).get(idem_key)
            if isinstance(existing_idem, dict):
                if existing_idem.get("request_fingerprint") != request_fingerprint:
                    raise WorkbenchError(
                        409,
                        "IDEMPOTENCY_CONFLICT",
                        "相同 request_id 携带了不同的确认参数",
                        detail={"detail_key": "workbenchAssistants.errors.idempotencyConflict"},
                    )
                existing_run = _read_json(ext_dir / "runs" / str(existing_idem["ext_run_id"]) / "run.json")
                if existing_run is not None:
                    return existing_run

            preview = _read_json(preview_path)
            if preview is None:
                raise WorkbenchError(404, "PREVIEW_NOT_FOUND", "投影预览令牌不存在")
            if preview.get("consumed"):
                raise WorkbenchError(
                    409,
                    "PREVIEW_ALREADY_CONSUMED",
                    "该投影预览令牌已被消费，请重新生成预览",
                    detail={"detail_key": "workbenchAssistants.extensions.errors.previewConsumed"},
                )
            exp_dt = _parse_iso(preview.get("expires_at"))
            if exp_dt is None or self._now_fn() >= exp_dt:
                raise WorkbenchError(
                    410,
                    "PREVIEW_EXPIRED",
                    "投影预览令牌已过期，请重新生成预览",
                    detail={"detail_key": "workbenchAssistants.extensions.errors.previewExpired"},
                )
            if str(preview.get("preview_digest") or "").lower() != str(preview_digest or "").lower():
                raise WorkbenchError(
                    422,
                    "PREVIEW_DIGEST_MISMATCH",
                    "预览摘要与服务端记录不一致，拒绝消费",
                    detail={"detail_key": "workbenchAssistants.extensions.errors.previewDigestMismatch"},
                )

            src_ref = preview["source_run_ref"]
            live_snap = self._load_authorized_snapshot(
                workspace_id=workspace_id,
                owner_key=owner_key,
                source_session_id=str(src_ref["source_session_id"]),
                source_run_id=str(src_ref["source_run_id"]),
            )
            if live_snap.source_state_version != int(expected_source_state_version):
                raise WorkbenchError(
                    409,
                    "SOURCE_STATE_CONFLICT",
                    "来源主运行状态已变化，请重新生成预览",
                    detail={"detail_key": "workbenchAssistants.extensions.errors.sourceStateConflict"},
                )
            if live_snap.source_run_digest != str(src_ref["source_run_digest"]):
                raise WorkbenchError(
                    409,
                    "SOURCE_DIGEST_CHANGED",
                    "来源主运行摘要已变化，请重新生成预览",
                    detail={"detail_key": "workbenchAssistants.extensions.errors.sourceStateConflict"},
                )

            receiver = preview["receiver"]
            budget_raw = preview.get("budget") or {}
            budget = DelegateBudget.clamped(
                max_steps=budget_raw.get("max_steps"),
                max_output_bytes=budget_raw.get("max_output_bytes"),
                timeout_ms=budget_raw.get("timeout_ms"),
            )
            self._validate_policy_and_receiver(
                snap=live_snap,
                slot=str(preview["slot"]),
                receiver_kind=str(receiver["kind"]),
                receiver_id=str(receiver["id"]),
                receiver_revision_digest=str(receiver["revision_digest"]),
                purpose=str(receiver["purpose"]),
                model_egress_zone=str(receiver["model_egress_zone"]),
                allowed_tools=tuple(receiver.get("allowed_tools") or ()),
                budget=budget,
                current_depth=int(preview.get("current_depth") or 0),
            )

            # Commit isolated input projection copy, mark preview consumed, and persist running record.
            _atomic_write_json(
                input_copy_path,
                {
                    "contract_id": preview["input_contract"],
                    "projection_digest": preview["projection_digest"],
                    "projected_fields": preview["projected_fields"],
                },
            )
            preview["consumed"] = True
            preview["consumed_at"] = self._now_fn().isoformat()
            preview["ext_run_id"] = ext_run_id
            _atomic_write_json(preview_path, preview)

            now_iso = self._now_fn().isoformat()
            initial_run: dict[str, Any] = {
                "schema_version": 1,
                "ext_run_id": ext_run_id,
                "source": "extension",
                "workspace_id": workspace_id,
                "owner_key": owner_key,
                "ext_session_id": ext_session_id,
                "extension_id": preview["extension_id"],
                "slot": preview["slot"],
                "source_run_ref": src_ref,
                "preview_id": preview_id,
                "input_contract": preview["input_contract"],
                "projection_digest": preview["projection_digest"],
                "receiver": receiver,
                "status": "running",
                "result_kind": (
                    "deterministic_format"
                    if receiver["kind"] == "local_formatter"
                    else "advisory_supplement"
                ),
                "output": None,
                "error": None,
                "main_report_preserved": True,
                "main_verification_mutated": False,
                "required_by_parent_request": bool(required_by_parent_request),
                "parent_completion_allowed": not bool(required_by_parent_request),
                "parent_block_reason_key": "required_supplement_incomplete" if required_by_parent_request else None,
                "created_at": now_iso,
                "completed_at": None,
            }
            _atomic_write_json(run_record_path, initial_run)

            records = idem_doc.setdefault("records", {})
            records[idem_key] = {
                "ext_run_id": ext_run_id,
                "request_fingerprint": request_fingerprint,
                "created_at": now_iso,
            }
            _atomic_write_json(idem_path, idem_doc)
            allow_external = live_snap.policy_switches.allow_external_transfer

        # Step C: Execute WITHOUT holding the source lock, reading ONLY isolated input_projection.json!
        isolated_input = _read_json(input_copy_path)
        if isolated_input is None:
            raise WorkbenchError(500, "ISOLATED_INPUT_MISSING", "增强运行隔离输入副本缺失")

        projected_fields = isolated_input["projected_fields"]
        contract_id = str(isolated_input["contract_id"])
        receiver_kind = str(receiver["kind"])

        try:
            if self._is_cancel_requested(run_dir):
                raise WorkbenchError(
                    409,
                    "EXTENSION_CANCELLED",
                    "补充运行已取消",
                    detail={"detail_key": "workbenchAssistants.extensions.errors.extensionCancelled"},
                )
            if receiver_kind == "local_formatter":
                output = _run_deterministic_local_formatter(
                    str(receiver["id"]),
                    contract_id,
                    projected_fields,
                )
            else:
                output = self._delegate_sandbox.execute(
                    DelegateRequest(
                        extension_id=str(preview["extension_id"]),
                        receiver_kind=receiver_kind,
                        purpose=str(receiver["purpose"]),
                        contract_id=contract_id,
                        projected_fields=projected_fields,
                        model_egress_zone=str(receiver["model_egress_zone"]),
                        allow_external_transfer=allow_external,
                        allowed_tools=tuple(receiver.get("allowed_tools") or ()),
                        current_depth=int(preview.get("current_depth") or 0),
                        budget=budget,
                        is_cancelled=lambda: self._is_cancel_requested(run_dir),
                    ),
                )
            final_status = "cancelled" if self._is_cancel_requested(run_dir) else "completed"
            final_error = None
            if final_status == "cancelled":
                output = None
                final_error = {
                    "code": "EXTENSION_CANCELLED",
                    "message": "补充运行已取消",
                    "detail_key": "workbenchAssistants.extensions.errors.extensionCancelled",
                }
        except WorkbenchError as exc:
            output = None
            if exc.code == "EXTENSION_CANCELLED":
                final_status = "cancelled"
            elif exc.status in {403, 422}:
                final_status = "blocked"
            else:
                final_status = "failed"
            final_error = {
                "code": exc.code,
                "message": exc.message,
                "detail_key": (exc.detail or {}).get("detail_key"),
            }
        except Exception as exc:
            output = None
            final_status = "failed"
            final_error = {
                "code": "EXTENSION_EXECUTION_ERROR",
                "message": f"补充运行执行异常：{type(exc).__name__}",
                "detail_key": "workbenchAssistants.extensions.errors.executionFailed",
            }

        parent_allowed = (final_status == "completed") or (not bool(required_by_parent_request))
        parent_block_reason = None if parent_allowed else "required_supplement_incomplete"

        with self._acquire_ordered_session_locks(ext_session_id):
            latest = _read_json(run_record_path) or initial_run
            latest["status"] = final_status
            latest["output"] = output
            latest["error"] = final_error
            latest["main_report_preserved"] = True
            latest["main_verification_mutated"] = False
            latest["parent_completion_allowed"] = parent_allowed
            latest["parent_block_reason_key"] = parent_block_reason
            latest["completed_at"] = self._now_fn().isoformat()
            _atomic_write_json(run_record_path, latest)
            return latest

    def get_run(self, *, workspace_id: str, owner_key: str, run_id: str) -> dict[str, Any]:
        """Retrieve an isolated extension run; strictly enforces workspace_id + owner_key ownership."""
        path = self._find_run_path(run_id)
        if path is None:
            raise WorkbenchError(
                404,
                "EXTENSION_RUN_NOT_FOUND",
                "未找到补充运行记录",
                detail={"detail_key": "workbenchAssistants.extensions.errors.runNotFound"},
            )
        record = _read_json(path)
        if record is None or record.get("workspace_id") != workspace_id or record.get("owner_key") != owner_key:
            raise WorkbenchError(
                404,
                "EXTENSION_RUN_NOT_FOUND",
                "未找到补充运行记录",
                detail={"detail_key": "workbenchAssistants.extensions.errors.runNotFound"},
            )
        return record

    def list_runs(
        self,
        *,
        workspace_id: str,
        owner_key: str,
        source_run_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """List isolated extension runs belonging exclusively to (workspace_id, owner_key)."""
        base = self._base_dir()
        if not base.is_dir():
            return []
        results: list[dict[str, Any]] = []
        for ext_dir in sorted(base.iterdir()):
            if not ext_dir.is_dir() or ext_dir.name.startswith("."):
                continue
            runs_dir = ext_dir / "runs"
            if not runs_dir.is_dir():
                continue
            for run_dir in sorted(runs_dir.iterdir()):
                rec = _read_json(run_dir / "run.json")
                if rec is None:
                    continue
                if rec.get("workspace_id") != workspace_id or rec.get("owner_key") != owner_key:
                    continue
                if source_run_id and (rec.get("source_run_ref") or {}).get("source_run_id") != source_run_id:
                    continue
                results.append(rec)
        return sorted(results, key=lambda r: str(r.get("created_at") or ""), reverse=True)

    def cancel_run(self, *, workspace_id: str, owner_key: str, run_id: str) -> dict[str, Any]:
        """Cooperatively cancel an extension run without ever affecting the main run."""
        path = self._find_run_path(run_id)
        if path is None:
            raise WorkbenchError(
                404,
                "EXTENSION_RUN_NOT_FOUND",
                "未找到补充运行记录",
                detail={"detail_key": "workbenchAssistants.extensions.errors.runNotFound"},
            )
        record = _read_json(path)
        if record is None or record.get("workspace_id") != workspace_id or record.get("owner_key") != owner_key:
            raise WorkbenchError(
                404,
                "EXTENSION_RUN_NOT_FOUND",
                "未找到补充运行记录",
                detail={"detail_key": "workbenchAssistants.extensions.errors.runNotFound"},
            )
        ext_session_id = str(record["ext_session_id"])
        with self._acquire_ordered_session_locks(ext_session_id):
            latest = _read_json(path) or record
            if latest.get("status") == "running":
                (path.parent / "cancel.flag").write_text(utc_now_iso(), encoding="utf-8")
                latest["status"] = "cancelled"
                latest["output"] = None
                latest["error"] = {
                    "code": "EXTENSION_CANCELLED",
                    "message": "补充运行已取消",
                    "detail_key": "workbenchAssistants.extensions.errors.extensionCancelled",
                }
                if latest.get("required_by_parent_request"):
                    latest["parent_completion_allowed"] = False
                    latest["parent_block_reason_key"] = "required_supplement_incomplete"
                latest["completed_at"] = self._now_fn().isoformat()
                _atomic_write_json(path, latest)
            return latest
