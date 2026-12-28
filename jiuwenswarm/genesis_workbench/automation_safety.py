"""Enterprise write-safety primitives for Definition v2.1 automation flows:

- TrialEvidenceStore: persists verified dry_run / sample_trial receipts per (namespace, definition_digest)
- ConfirmationTokenStore: single-use, context-bound confirmation tokens with atomic file-locked consumption
- export_ledger_xlsx: sanitized audit Excel export for batch row ledgers
"""

from __future__ import annotations

from datetime import datetime, timezone
from io import BytesIO
import json
from pathlib import Path
import re
import time
from typing import Any, Literal
from uuid import uuid4

import openpyxl
from openpyxl.styles import Font, PatternFill
import portalocker

from .batch_store import atomic
from .errors import WorkbenchError
from .task_planning import digest

CONFIRMATION_TTL_SECONDS = 300
_TOKEN_RE = re.compile(r"^wbc_[0-9a-f]{32}$")
_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
_SAFE_NS_RE = re.compile(r"^[0-9a-f]{64}$")


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class TrialEvidenceStore:
    """Persist per-revision dry_run / sample_trial verification receipts under DraftStore namespace."""

    def __init__(self, workspace: Path, namespace: str) -> None:
        if not _SAFE_NS_RE.fullmatch(namespace):
            raise WorkbenchError(400, "WORKBENCH_DRAFT_INVALID", "Invalid namespace")
        self.namespace = namespace
        self.root = (
            workspace.resolve()
            / "workbench_skills"
            / "task_drafts"
            / namespace[:32]
            / "automation_evidence"
        )
        if self.root.resolve() != self.root:
            raise WorkbenchError(400, "WORKBENCH_DRAFT_INVALID", "Invalid evidence path")

    def _storage_stem(
        self,
        definition_digest: str,
        *,
        draft_id: str | None = None,
        revision: int | None = None,
        binding_digest: str | None = None,
    ) -> str:
        if not _DIGEST_RE.fullmatch(definition_digest):
            raise WorkbenchError(400, "WORKBENCH_DRAFT_INVALID", "Invalid definition digest")
        if draft_id is None and revision is None and binding_digest is None:
            return definition_digest[:32]
        return digest([
            self.namespace,
            definition_digest,
            str(draft_id or ""),
            int(revision or 0),
            str(binding_digest or ""),
        ])[:32]

    def _path(
        self,
        definition_digest: str,
        *,
        draft_id: str | None = None,
        revision: int | None = None,
        binding_digest: str | None = None,
    ) -> Path:
        stem = self._storage_stem(
            definition_digest,
            draft_id=draft_id,
            revision=revision,
            binding_digest=binding_digest,
        )
        path = self.root / f"{stem}.json"
        if path.resolve() != path:
            raise WorkbenchError(400, "WORKBENCH_DRAFT_INVALID", "Invalid evidence path")
        return path

    def record(
        self,
        *,
        definition_digest: str,
        execution_mode: Literal["dry_run", "sample_trial"],
        run_id: str,
        counters: dict[str, Any],
        draft_id: str | None = None,
        revision: int | None = None,
        binding_digest: str | None = None,
    ) -> dict[str, Any]:
        self.root.mkdir(parents=True, exist_ok=True)
        stem = self._storage_stem(
            definition_digest,
            draft_id=draft_id,
            revision=revision,
            binding_digest=binding_digest,
        )
        path = self.root / f"{stem}.json"
        lock_path = self.root / f"{stem}.lock"
        with portalocker.Lock(str(lock_path), mode="a", timeout=2):
            existing = self.get(
                definition_digest,
                draft_id=draft_id,
                revision=revision,
                binding_digest=binding_digest,
            ) or {
                "namespace": self.namespace,
                "definition_digest": definition_digest,
                **({"draft_id": draft_id} if draft_id is not None else {}),
                **({"revision": int(revision)} if revision is not None else {}),
                **({"binding_digest": binding_digest} if binding_digest is not None else {}),
                "dry_run_count": 0,
                "sample_trial_count": 0,
                "last_dry_run": None,
                "last_sample_trial": None,
            }
            receipt = {
                "run_id": run_id,
                "recorded_at": _utc_now(),
                "matched": int(counters.get("matched") or 0),
                "succeeded": int(counters.get("succeeded") or 0),
                "uncertain": int(counters.get("uncertain") or 0),
                "failed": int(counters.get("failed") or 0),
            }
            if execution_mode == "dry_run":
                existing["dry_run_count"] = int(existing.get("dry_run_count") or 0) + 1
                existing["last_dry_run"] = receipt
            else:
                existing["sample_trial_count"] = int(existing.get("sample_trial_count") or 0) + 1
                existing["last_sample_trial"] = receipt
            digest_parts: list[Any] = [
                self.namespace,
                definition_digest,
                existing["dry_run_count"],
                existing["sample_trial_count"],
            ]
            if draft_id is not None or revision is not None or binding_digest is not None:
                digest_parts.extend([draft_id or "", int(revision or 0), binding_digest or ""])
            existing["digest"] = digest(digest_parts)
            atomic(path, json.dumps(existing, ensure_ascii=False, sort_keys=True).encode("utf-8"))
            return existing

    def get(
        self,
        definition_digest: str,
        *,
        draft_id: str | None = None,
        revision: int | None = None,
        binding_digest: str | None = None,
    ) -> dict[str, Any] | None:
        path = self._path(
            definition_digest,
            draft_id=draft_id,
            revision=revision,
            binding_digest=binding_digest,
        )
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            digest_parts: list[Any] = [
                self.namespace,
                definition_digest,
                data.get("dry_run_count"),
                data.get("sample_trial_count"),
            ]
            if draft_id is not None or revision is not None or binding_digest is not None:
                if (
                    data.get("draft_id") != draft_id
                    or data.get("revision") != (int(revision) if revision is not None else None)
                    or data.get("binding_digest") != binding_digest
                ):
                    return None
                digest_parts.extend([draft_id or "", int(revision or 0), binding_digest or ""])
            expected = digest(digest_parts)
            if data.get("namespace") != self.namespace or data.get("digest") != expected:
                return None
            return data
        except (OSError, ValueError, TypeError):
            return None


class ConfirmationTokenStore:
    """Single-use, file-locked confirmation token store bound to exact execution context."""

    def __init__(self, workspace: Path, namespace: str) -> None:
        if not _SAFE_NS_RE.fullmatch(namespace):
            raise WorkbenchError(400, "WORKBENCH_DRAFT_INVALID", "Invalid namespace")
        self.namespace = namespace
        self.root = (
            workspace.resolve()
            / "workbench_skills"
            / "task_drafts"
            / namespace[:32]
            / "confirmation_tokens"
        )
        if self.root.resolve() != self.root:
            raise WorkbenchError(400, "WORKBENCH_DRAFT_INVALID", "Invalid token path")

    def _context_digest(
        self,
        *,
        definition_digest: str,
        inputs: dict[str, Any],
        tab_id: str,
        expected_origin: str | None,
    ) -> str:
        return digest([
            self.namespace,
            definition_digest,
            inputs or {},
            tab_id,
            expected_origin or "",
        ])

    def issue(
        self,
        *,
        definition_digest: str,
        inputs: dict[str, Any],
        tab_id: str,
        expected_origin: str | None,
        risk_tier: str,
        manifest_digest: str | None = None,
        identity: str | None = None,
        require_trial_evidence: bool = True,
        evidence_store: TrialEvidenceStore | None = None,
        draft_id: str | None = None,
        revision: int | None = None,
        binding_digest: str | None = None,
    ) -> dict[str, Any]:
        evidence = (
            evidence_store.get(
                definition_digest,
                draft_id=draft_id,
                revision=revision,
                binding_digest=binding_digest,
            )
            if evidence_store
            else None
        )
        if risk_tier == "write_batch" and require_trial_evidence:
            has_trial = bool(
                evidence
                and (int(evidence.get("dry_run_count") or 0) > 0 or int(evidence.get("sample_trial_count") or 0) > 0)
            )
            if not has_trial:
                raise WorkbenchError(
                    403,
                    "WORKBENCH_TRIAL_EVIDENCE_REQUIRED",
                    "受控批量写入放量前，必须至少对当前版本完成一次「预演高亮」或「试跑前 3 条」核验。",
                )

        self.root.mkdir(parents=True, exist_ok=True)
        token = "wbc_" + uuid4().hex
        now = time.time()
        expires_at = now + CONFIRMATION_TTL_SECONDS
        record = {
            "token": token,
            "namespace": self.namespace,
            "identity": identity,
            "definition_digest": definition_digest,
            "context_digest": self._context_digest(
                definition_digest=definition_digest,
                inputs=inputs,
                tab_id=tab_id,
                expected_origin=expected_origin,
            ),
            "manifest_digest": manifest_digest,
            "issued_at": _utc_now(),
            "expires_epoch": expires_at,
            "consumed_request_id": None,
            "run_id": None,
        }
        atomic(self.root / f"{token}.json", json.dumps(record, ensure_ascii=False, sort_keys=True).encode("utf-8"))
        return {
            "confirmation_token": token,
            "expires_in_seconds": CONFIRMATION_TTL_SECONDS,
            "evidence": evidence,
        }


    def check_admissions(self, run_root: Path, *, identity: str | None = None) -> None:
        """A consumed ticket without a snapshot must never silently become a fresh batch."""
        paths = list(self.root.glob("wbc_*.json"))
        seen = {p.resolve() for p in paths}
        if identity and self.root.parent.parent.is_dir():
            for peer_path in self.root.parent.parent.glob("*/confirmation_tokens/wbc_*.json"):
                resolved = peer_path.resolve()
                if resolved not in seen:
                    seen.add(resolved)
                    paths.append(peer_path)
        for path in paths:
            is_own_dir = path.parent.resolve() == self.root.resolve()
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(record, dict):
                    raise ValueError("invalid token record")
            except (OSError, ValueError) as exc:
                if is_own_dir:
                    raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "受理记录已损坏，请核对") from exc
                continue
            same_scope = record.get("namespace") == self.namespace or (
                bool(identity) and record.get("identity") == identity
            )
            if not same_scope:
                continue
            if record.get("consumed_request_id") and record.get("manifest_digest"):
                run_id = record.get("run_id")
                if not isinstance(run_id, str) or not re.fullmatch(r"run_[A-Za-z0-9_-]{4,60}", run_id):
                    raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "受理记录缺少有效运行标识，请核对")
                if not (run_root / run_id / "state.json").is_file():
                    raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "受理记录缺少运行快照，请核对")

    def consume(
        self,
        token: str,
        *,
        definition_digest: str,
        inputs: dict[str, Any],
        tab_id: str,
        expected_origin: str | None,
        request_id: str,
        run_id: str,
        manifest_digest: str | None = None,
        replay_only: bool = False,
        request_digest: str | None = None,
        lookup_only: bool = False,
    ) -> tuple[bool, str]:
        """Atomically consume a single-use token.

        Returns `(replayed, effective_run_id)`.
        - First valid consumption returns `(False, run_id)`.
        - Idempotent retry with the SAME `request_id` returns `(True, original_run_id)`.
        - Replay with a DIFFERENT `request_id` raises 409 `WORKBENCH_CONFIRMATION_CONSUMED`.
        """
        if not isinstance(token, str) or not _TOKEN_RE.fullmatch(token):
            raise WorkbenchError(403, "WORKBENCH_CONFIRMATION_INVALID", "放量确认令牌无效或已过期，请重新预检确认")
        path = self.root / f"{token}.json"
        lock_path = self.root / f"{token}.lock"
        if path.resolve() != path:
            raise WorkbenchError(403, "WORKBENCH_CONFIRMATION_INVALID", "放量确认令牌非法")
        self.root.mkdir(parents=True, exist_ok=True)
        with portalocker.Lock(str(lock_path), mode="a", timeout=2):
            if not path.is_file():
                raise WorkbenchError(403, "WORKBENCH_CONFIRMATION_INVALID", "放量确认令牌无效或不存在，请重新预检确认")
            try:
                rec = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise WorkbenchError(403, "WORKBENCH_CONFIRMATION_INVALID", "放量确认令牌已损坏") from exc

            if lookup_only:
                if not rec.get("consumed_request_id") or not rec.get("request_digest"):
                    return False, run_id
                if (
                    request_digest and rec["request_digest"] == request_digest
                    and rec["consumed_request_id"] == request_id and rec.get("run_id")
                    and rec.get("namespace") == self.namespace and rec.get("definition_digest") == definition_digest
                ):
                    return True, str(rec["run_id"])
                return False, run_id

            expected_ctx = self._context_digest(
                definition_digest=definition_digest,
                inputs=inputs,
                tab_id=tab_id,
                expected_origin=expected_origin,
            )
            if (
                rec.get("namespace") != self.namespace
                or rec.get("definition_digest") != definition_digest
                or rec.get("context_digest") != expected_ctx
            ):
                raise WorkbenchError(403, "WORKBENCH_CONFIRMATION_INVALID", "执行页面、参数或流程版本已变化，请重新确认")

            consumed_req = rec.get("consumed_request_id")
            if consumed_req is not None:
                if rec.get("request_digest") and rec["request_digest"] != request_digest:
                    raise WorkbenchError(409, "WORKBENCH_CONFIRMATION_CONSUMED", "确认请求的参数已变化，请重新预检")
                if consumed_req == request_id and rec.get("run_id"):
                    return True, str(rec["run_id"])
                raise WorkbenchError(409, "WORKBENCH_CONFIRMATION_CONSUMED", "该放量确认令牌已被使用，不能重复提交")

            if time.time() > float(rec.get("expires_epoch") or 0):
                raise WorkbenchError(403, "WORKBENCH_CONFIRMATION_EXPIRED", "放量确认令牌已超时，请重新预检确认")

            if replay_only:
                return False, run_id
            if rec.get("manifest_digest") != manifest_digest:
                raise WorkbenchError(409, "WORKBENCH_CONFIRMATION_INVALID", "批准范围已变化，请重新预检")
            rec["request_digest"] = request_digest
            rec["consumed_request_id"] = request_id
            rec["run_id"] = run_id
            rec["consumed_at"] = _utc_now()
            atomic(path, json.dumps(rec, ensure_ascii=False, sort_keys=True).encode("utf-8"))
            return False, run_id


_EXCEL_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _safe_excel_cell(value: Any) -> Any:
    if isinstance(value, str) and value.startswith(_EXCEL_FORMULA_PREFIXES):
        return "'" + value
    return value


def _format_optional_count(value: Any) -> Any:
    """Preserve explicit 0 vs None (unknown) in exported audit summaries."""
    if value is None:
        return "未知"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return value
    return _safe_excel_cell(str(value))


def export_ledger_xlsx(
    *,
    run_id: str,
    state: dict[str, Any],
    ledger_rows: list[dict[str, Any]],
    receipt: dict[str, Any] | None = None,
) -> bytes:
    """Render a sanitized two-sheet Excel audit workbook consistent with canonical run receipts."""
    wb = openpyxl.Workbook()
    header_fill = PatternFill(start_color="EEF2FF", end_color="EEF2FF", fill_type="solid")
    header_font = Font(bold=True, color="1E293B")

    # Sheet 1: Run Summary
    ws_sum = wb.active
    ws_sum.title = "运行摘要"
    ws_sum.append(["指标项", "值"])
    for cell in ws_sum[1]:
        cell.fill = header_fill
        cell.font = header_font
    view = receipt if isinstance(receipt, dict) else state
    status = str(view.get("status") or "")
    stop_reason = view.get("stop_reason")
    reason_display = str(stop_reason) if stop_reason else ("正常完成" if status == "completed" else "未知")
    counters = view.get("counters") or state.get("counters") or {}
    summary_pairs: list[tuple[str, Any]] = [
        ("运行 ID", _safe_excel_cell(run_id)),
        ("执行模式", _safe_excel_cell(str(view.get("execution_mode") or state.get("execution_mode") or ""))),
        ("当前状态", _safe_excel_cell(status)),
        ("停止原因", _safe_excel_cell(reason_display)),
        ("扫描页数", int(counters.get("pages_scanned") or 0)),
        ("匹配条数", int(counters.get("matched") or 0)),
        ("成功条数", int(counters.get("succeeded") or 0)),
        ("条件跳过条数", int(counters.get("skipped_condition") or 0)),
        ("续跑跳过已完成", int(counters.get("skipped_already_done") or 0)),
        ("失败条数", int(counters.get("failed") or 0)),
        ("条件待核实(uncertain)", int(counters.get("uncertain") or 0)),
        ("结果未知待核实(unknown_outcome)", int(counters.get("unknown_outcome") or 0)),
    ]
    outcome_summary = view.get("outcome_summary")
    if isinstance(outcome_summary, dict):
        summary_pairs.extend([
            ("前次已确认(prior_confirmed)", _format_optional_count(outcome_summary.get("prior_confirmed"))),
            ("本次成功(outcome.succeeded)", _format_optional_count(outcome_summary.get("succeeded"))),
            ("条件跳过(outcome.skipped_condition)", _format_optional_count(outcome_summary.get("skipped_condition"))),
            ("明确拒绝/失败(outcome.failed)", _format_optional_count(outcome_summary.get("failed"))),
            ("条件待核实(outcome.uncertain)", _format_optional_count(outcome_summary.get("uncertain"))),
            ("待核对(outcome.unknown_outcome)", _format_optional_count(outcome_summary.get("unknown_outcome"))),
            ("未开始(outcome.not_started)", _format_optional_count(outcome_summary.get("not_started"))),
        ])
    traversal = view.get("traversal") or state.get("traversal")
    if isinstance(traversal, dict) and traversal:
        for step_id, info in traversal.items():
            if not isinstance(info, dict):
                continue
            prefix = f"遍历[{step_id}]"
            summary_pairs.extend([
                (f"{prefix}范围(scope)", _format_optional_count(info.get("scope"))),
                (f"{prefix}状态(state)", _format_optional_count(info.get("state"))),
                (f"{prefix}已确认页数(confirmed_pages)", _format_optional_count(info.get("confirmed_pages"))),
                (f"{prefix}最后确认页码(last_page)", _format_optional_count(info.get("last_page"))),
                (f"{prefix}预期总行数(expected_rows)", _format_optional_count(info.get("expected_rows"))),
                (f"{prefix}去重业务键数(distinct_keys)", _format_optional_count(info.get("distinct_keys"))),
                (f"{prefix}原因(reason)", _format_optional_count(info.get("reason"))),
            ])
    if not isinstance(outcome_summary, dict) and not (isinstance(traversal, dict) and traversal):
        summary_pairs.append(("覆盖与统计口径", "旧版运行，覆盖范围未记录"))
    summary_pairs.extend([
        ("创建时间", _safe_excel_cell(str(state.get("created_at") or ""))),
        ("更新时间", _safe_excel_cell(str(state.get("updated_at") or ""))),
    ])
    for k, v in summary_pairs:
        ws_sum.append([k, v])
    ws_sum.column_dimensions["A"].width = 30
    ws_sum.column_dimensions["B"].width = 42

    # Sheet 2: Sanitized Row Ledger
    ws_rows = wb.create_sheet("逐行执行账本")
    headers = [
        "序号", "页码", "记录脱敏摘要", "幂等键指纹", "条件结果",
        "最终结果", "后置核验", "错误码", "耗时(ms)", "时间(UTC)",
    ]
    ws_rows.append(headers)
    for cell in ws_rows[1]:
        cell.fill = header_fill
        cell.font = header_font

    for row in ledger_rows:
        ws_rows.append([
            row.get("seq"),
            row.get("page_index") or 1,
            _safe_excel_cell(row.get("display_label") or ""),
            _safe_excel_cell(row.get("row_key_hash") or ""),
            _safe_excel_cell(row.get("filter_result") or ""),
            _safe_excel_cell(row.get("outcome") or ""),
            _safe_excel_cell(row.get("post_assert") or ""),
            _safe_excel_cell(row.get("error_code") or ""),
            row.get("duration_ms") if row.get("duration_ms") is not None else "",
            _safe_excel_cell(row.get("ts") or ""),
        ])

    widths = [8, 8, 36, 36, 12, 18, 18, 24, 12, 22]
    for idx, width in enumerate(widths, 1):
        col_letter = openpyxl.utils.get_column_letter(idx)
        ws_rows.column_dimensions[col_letter].width = width

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()
