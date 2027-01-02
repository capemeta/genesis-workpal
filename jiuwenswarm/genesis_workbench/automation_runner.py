"""Deterministic Definition v2.1 automation flow runner (0-LLM execution).

Executes `purpose: "automation"` workflows including:
- `flow.if` with Kleene 3-valued `ConditionExpr`
- `table.for_each_row` across up to 500–2000 pages with:
  - Page-level batch scanning (`POST /automation/scan-table`)
  - Intra-page duplicate key collision hard block (`ROW_KEY_COLLISION`)
  - Processed-key set difference supporting both `in_place` and `shrink_on_mutate` pagination
  - Two-phase WAL ledger (`dispatching` -> `final`) preventing double-submission on crash/resume
  - HMAC-hashed `row_key_hash` and masked `display_label`
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
from threading import Event
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import time
from typing import Any, Callable, Iterator, Literal, Protocol
import uuid

import httpx
from pydantic import BaseModel, ConfigDict, Field, model_validator

from jiuwenswarm.common.paths import get_workspace_root_dir
from jiuwenswarm.genesis_automation.run_state import RunStateStore
from .automation_dataset import AutomationDatasetStore
from .purchase_pilot import PurchasePilot
from .read_pagination import Page, PageStop, ReadTraversal
from .automation_flow import (
    DEFAULT_MAX_PAGES,
    DEFAULT_MAX_ROWS,
    evaluate_condition,
    parameterized_page,
    is_paged_read,
    _walk_steps,
    validate_automation_admission,
    validate_strategy,
)
from .automation_safety import ConfirmationTokenStore, TrialEvidenceStore
from .task_planning import digest
from .order_check import page_contract, source_seal
from .experience import matches, projection, selectors, valid_observation, validate_inputs
from .errors import WorkbenchError
from .extraction_contract import (
    build_extract_fields_payload,
    resolve_target_scope_payload,
    validate_extract_receipt,
)
from .heal_protocol import (
    DEFAULT_HEAL_TTL_SECONDS,
    build_healed_target_entry,
    compute_scope_digest,
    is_heal_expired,
    issue_active_heal,
    resolve_scoped_healed_strategies,
    sanitize_active_heal_for_operator,
    sanitize_scope_for_persistence,
)
from .jsonl_integrity import (
    JsonlIntegrityError,
    _extract_business_content,
    append_extracted_record_durable,
    compute_extract_output_id,
    read_extracted_jsonl_strict,
    read_jsonl_strict,
)
from .recovery_policy import (
    RecoveryBudget,
    choose_recovery,
    classify_failure_evidence,
)
from .verification import StrictModel

_SENSITIVE_NUMBER_RE = re.compile(r"\d{7,}")
_MAX_RESCANS_PER_PAGE = 200


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _mask_display_label(raw: str) -> str:
    cleaned = re.sub(r"\s+", " ", str(raw or "")).strip()[:80]
    if not cleaned:
        return "未命名记录"
    return _SENSITIVE_NUMBER_RE.sub(lambda m: f"{m.group(0)[:3]}****{m.group(0)[-4:]}", cleaned)


def _row_display_label(raw_key: str, row_key_hash: str) -> str:
    """Keep existing masked numeric labels without copying free-form keys into receipts."""
    if raw_key.isascii() and raw_key.isdecimal() and len(raw_key) >= 8:
        return f"{raw_key[:3]}****{raw_key[-4:]}"
    return f"#{row_key_hash[-8:]}"


def _hmac_row_key(namespace: str, raw_key: str) -> str:
    digest_hex = hmac.new(
        namespace.encode("utf-8"),
        str(raw_key or "").encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"hmac:{digest_hex[:32]}"


class DatasetBindingSpec(StrictModel):
    """Explicit column-index & key confirmation binding for `dataset_ref == "runtime_upload"` (G5-08/G5-18)."""

    dataset_id: str = Field(pattern=r"^ds_[0-9a-f]{24}$")
    columns_digest: str = Field(min_length=16, max_length=128)
    draft_id: str = Field(pattern=r"^wbd_[0-9a-f]{64}$")
    column_indices: dict[str, int] = Field(default_factory=dict)
    key_column_index: int = Field(ge=1, le=80)


class AutomationPreflightRequest(StrictModel):
    app_id: str
    agent_id: str
    mode: str
    tab_id: str = Field(min_length=1, max_length=128)
    expected_origin: str | None = Field(default=None, max_length=256)
    inputs: dict[str, Any] = Field(default_factory=dict)

    execution_mode: Literal["sample_trial", "execute"] = "execute"
    sample_limit: int = Field(default=3, ge=1, le=50)
    dataset_id: str | None = Field(default=None, pattern=r"^ds_[0-9a-f]{24}$")
    dataset_binding: DatasetBindingSpec | None = None
    resume_run_id: str | None = Field(default=None, pattern=r"^run_[A-Za-z0-9_-]{4,60}$")
    checkpoint_id: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]{0,62}$")


class ResolveUnknownRowRequest(StrictModel):
    app_id: str
    agent_id: str
    mode: str
    row_key_hash: str = Field(pattern=r"^hmac:[0-9a-f]{32}$")
    expected_seq: int = Field(ge=1)
    resolution: Literal["mark_succeeded", "retry_once"]
    evidence_ref: str = Field(min_length=1, max_length=128)


class UploadDatasetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    app_id: str = Field(min_length=1, max_length=128)
    agent_id: str = Field(min_length=1, max_length=128)
    mode: str = Field(min_length=1, max_length=64)
    filename: str = Field(min_length=1, max_length=120)
    content_base64: str = Field(min_length=1, max_length=15_000_000)
    max_rows: int = Field(default=DEFAULT_MAX_ROWS, ge=1, le=20000)


class ConfirmHealRequest(StrictModel):
    app_id: str
    agent_id: str
    mode: str
    action: Literal["confirm_heal", "reject_heal", "reobserve"]
    ticket: str | None = Field(default=None, min_length=6, max_length=128)
    candidate_id: str | None = Field(default=None, min_length=6, max_length=128)
    failure_batch_id: str | None = Field(default=None, min_length=6, max_length=128)
    candidate_index: int | None = Field(default=None, ge=0, le=20)
    save_patch_as_draft: bool = False
    draft_id: str | None = Field(default=None, pattern=r"^wbd_[0-9a-f]{64}$")
    expected_edit_version: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def _validate_heal_action_fields(self) -> "ConfirmHealRequest":
        if self.action == "confirm_heal":
            if not self.ticket or not self.candidate_id:
                raise ValueError("confirm_heal requires both ticket and candidate_id (index-only authorization is forbidden)")
            if self.failure_batch_id is not None:
                raise ValueError("confirm_heal does not accept failure_batch_id")
            if self.save_patch_as_draft:
                if not self.draft_id or not self.expected_edit_version:
                    raise ValueError("save_patch_as_draft requires both draft_id and expected_edit_version")
            elif self.draft_id is not None or self.expected_edit_version is not None:
                raise ValueError("draft_id and expected_edit_version are only allowed when save_patch_as_draft is true")
        elif self.action == "reject_heal":
            if not self.ticket:
                raise ValueError("reject_heal requires ticket")
            if (
                self.candidate_id is not None
                or self.failure_batch_id is not None
                or self.save_patch_as_draft
                or self.draft_id is not None
                or self.expected_edit_version is not None
            ):
                raise ValueError("reject_heal does not accept candidate or save_patch_as_draft fields")
        elif self.action == "reobserve":
            if not self.ticket and not self.failure_batch_id:
                raise ValueError("reobserve requires ticket or failure_batch_id")
            if (
                self.candidate_id is not None
                or self.candidate_index is not None
                or self.save_patch_as_draft
                or self.draft_id is not None
                or self.expected_edit_version is not None
            ):
                raise ValueError("reobserve does not accept candidate or save_patch_as_draft fields")
        return self


class AutomationRunRequest(StrictModel):
    order_run_id: str | None = Field(default=None, pattern=r"^run_[a-f0-9]{12}$")
    confirm_page_turns: bool = Field(default=False, strict=True)
    preview_run_id: str | None = Field(default=None, pattern=r"^run_[a-f0-9]{12}$")
    app_id: str
    agent_id: str
    mode: str
    tab_id: str = Field(min_length=1, max_length=128)
    expected_origin: str | None = Field(default=None, max_length=256)
    execution_mode: Literal["dry_run", "sample_trial", "execute"] = "dry_run"
    sample_limit: int = Field(default=3, ge=1, le=50)
    confirm_write_batch: bool = False
    confirmation_token: str | None = Field(default=None, pattern=r"^wbc_[0-9a-f]{32}$")
    request_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{8,80}$")
    checkpoint_id: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]{0,62}$")
    dataset_id: str | None = Field(default=None, pattern=r"^ds_[0-9a-f]{24}$")
    dataset_binding: DatasetBindingSpec | None = None
    single_step_id: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]{0,62}$")
    inputs: dict[str, Any] = Field(default_factory=dict)
    resume_run_id: str | None = Field(default=None, pattern=r"^run_[A-Za-z0-9_-]{4,60}$")


_FIELD_OPS = {"browser.fill", "browser.select", "browser.check"}
_READONLY_LEAF_OPS = frozenset({"browser.wait_for", "data.extract_fields"})
_LOCAL_FIELD_STOPS = {
    "FIELD_EFFECT_UNKNOWN", "FIELD_PREFLIGHT_FAILED", "FIELD_INPUT_MISSING",
    "FIELD_UNVERIFIED", "FIELD_DEPENDENCY_CHANGED", "FIELD_CONTEXT_MISSING",
    "FIELD_READBACK_REQUIRED", "FIELD_GROUP_INCOMPLETE",
}


def _has_fields(steps: list[dict[str, Any]]) -> bool:
    return any(
        step.get("op") in _FIELD_OPS or any(_has_fields(step.get(key) or []) for key in ("body", "then", "else"))
        for step in steps
    )


def is_strictly_readonly_flow(steps: list[dict[str, Any]]) -> bool:
    """Return True only when every step in the tree is proven side-effect free."""
    if not steps:
        return False
    for step in steps:
        op = step.get("op")
        if op in _READONLY_LEAF_OPS:
            continue
        if op == "flow.if":
            then_branch = step.get("then") or []
            else_branch = step.get("else") or []
            if not is_strictly_readonly_flow(then_branch):
                return False
            if else_branch and not is_strictly_readonly_flow(else_branch):
                return False
            continue
        if op == "table.for_each_row":
            pag_mode = str((step.get("pagination") or {}).get("mode") or "current_page")
            if pag_mode != "current_page":
                return False
            if not is_strictly_readonly_flow(step.get("body") or []):
                return False
            continue
        return False
    return True


def _field_binding(step: dict[str, Any]) -> dict[str, Any] | None:
    if step["op"] == "browser.fill":
        return step["value_binding"]
    if step["op"] == "browser.select":
        return step["option_binding"]
    return None


def _validate_field_input(value: Any) -> None:
    if value is None or (isinstance(value, str) and not value.strip()):
        raise WorkbenchError(400, "WORKBENCH_INPUT_MISSING", "缺少必填运行输入参数")
    if not isinstance(value, str) or len(value) > 4096 or "\x00" in value:
        raise WorkbenchError(400, "WORKBENCH_DRAFT_INVALID", "字段需要有效的文本参数")


def _validate_runtime_fields(steps: list[dict[str, Any]], inputs: dict[str, Any]) -> None:
    page = parameterized_page(steps)
    if page:
        ref = page["filter"]["value"]["ref"]
        value = inputs.get(ref)
        _validate_field_input(value)
        if set(inputs) != {ref} or len(value) > 120 or value != value.strip() or any(ord(c) < 32 for c in value):
            raise WorkbenchError(400, "WORKBENCH_DRAFT_INVALID", "筛选参数必须是完整的短文本")
    for step in _walk_steps(steps):
        binding = _field_binding(step)
        if binding and binding["source"] == "input":
            _validate_field_input(inputs.get(binding["ref"]))


def automation_admission(steps: list[dict[str, Any]]) -> str:
    """Classify the whole flow consistently across preflight and dispatch."""
    page = parameterized_page(steps)
    if page and is_paged_read(page) and len(page.get("body") or []) == 1 and page["body"][0]["op"] == "data.extract_fields":
        return "guarded_paging"
    if is_strictly_readonly_flow(steps):
        return "strict_readonly"
    # Only explicit, top-level handoffs followed by side-effect-free steps can resume.
    pauses = [i for i, step in enumerate(steps) if step.get("op") == "human.pause"]
    if pauses and all(
        step.get("op") == "browser.wait_for"
        or (step.get("op") == "human.pause" and step.get("reason_code") == "manual_verification")
        or (step.get("op") == "data.extract_fields" and i > pauses[-1])
        for i, step in enumerate(steps)
    ):
        return "manual_checkpoint"
    if _collect_controlled_export_step_ids(steps):
        return "controlled_export"
    return "write_or_interactive"


def collect_all_controlled_export_step_ids(steps: list[dict[str, Any]]) -> list[str]:
    """Collect every step ID with op='browser.download' and controlled_export=True across the step tree."""
    found: list[str] = []
    for step in steps or []:
        if not isinstance(step, dict):
            continue
        op = step.get("op")
        if op == "browser.download" and step.get("controlled_export") is True:
            step_id = str(step.get("id") or "").strip()
            if step_id and step_id not in found:
                found.append(step_id)
        elif op == "flow.if":
            for sid in collect_all_controlled_export_step_ids(step.get("then") or []):
                if sid not in found:
                    found.append(sid)
            for sid in collect_all_controlled_export_step_ids(step.get("else") or []):
                if sid not in found:
                    found.append(sid)
        elif op in {"flow.loop_table", "flow.loop_dataset"}:
            for sid in collect_all_controlled_export_step_ids(step.get("steps") or []):
                if sid not in found:
                    found.append(sid)
    return found


def _collect_controlled_export_step_ids(steps: list[dict[str, Any]]) -> list[str] | None:
    """Return all controlled_export download step IDs if the flow contains ONLY readonly ops and controlled exports."""
    if not steps:
        return None
    export_ids: list[str] = []
    for step in steps:
        op = step.get("op")
        if op in _READONLY_LEAF_OPS:
            continue
        if op == "browser.download" and step.get("controlled_export") is True:
            step_id = str(step.get("id") or "").strip()
            if not step_id:
                return None
            export_ids.append(step_id)
            continue
        if op == "flow.if":
            then_branch = step.get("then") or []
            else_branch = step.get("else") or []
            for branch in (then_branch, else_branch):
                if not branch:
                    continue
                if is_strictly_readonly_flow(branch):
                    continue
                branch_ids = _collect_controlled_export_step_ids(branch)
                if branch_ids is None:
                    return None
                export_ids.extend(branch_ids)
            continue
        return None
    return export_ids if export_ids else None


def _row_snapshot_eq(live: dict[str, Any], saved: dict[str, Any]) -> bool:
    """Compare live row identity, cells and version without failing on domIndex shifts."""
    return (
        live.get("rawKey") == saved.get("rawKey")
        and (live.get("cells") or {}) == (saved.get("cells") or {})
        and live.get("recordVersion") == saved.get("recordVersion")
        and live.get("tableInstance") == saved.get("tableInstance")
        and sorted(live.get("cellMissing") or []) == sorted(saved.get("cellMissing") or [])
    )


_SCOPE_ERRORS = frozenset({
    "scope_missing", "scope_ambiguous", "row_key_missing", "row_key_collision", "precondition_changed",
    "ownership_lost", "tab_busy", "tab_unavailable", "origin_mismatch",
})
_SCOPE_STOP_CODES = {code.upper() for code in _SCOPE_ERRORS} | _LOCAL_FIELD_STOPS | {"DIALOG_OUTCOME_UNKNOWN"}
_PAGINATION_PAUSE_CODES = frozenset({
    "NO_PAGE_PROGRESS",
    "COLLECTION_PAGE_GAP",
    "PAGER_NOT_FOUND",
    "PAGER_AMBIGUOUS",
    "PAGES_MISSING",
    "PAGER_ACTION_FAILED",
    "WORKBENCH_TARGET_UNVERIFIED",
    "PAGE_LIMIT_REACHED",
    "MAX_ROWS_REACHED",
    "RESCAN_LIMIT_REACHED",
    "COLLECTION_TIMEOUT",
    "COLLECTION_SNAPSHOT_CHANGED",
    "COLLECTION_SCOPE_MISMATCH",
    "COLLECTION_TOTAL_CONFLICT",
    "COLLECTION_START_REQUIRED",
})
_PRE_DISPATCH_ERRORS = _SCOPE_ERRORS | {"field_dependency_changed", "not_found", "ambiguous", "disabled", "mask_interrupted"}
_PAGE_TRANSITION_TIMEOUT_S = 8.0
_PAGE_POLL_INTERVAL_S = 0.2


def classify_page_transition(
    before: dict[str, Any] | None,
    observation: dict[str, Any],
    state: dict[str, Any],
) -> dict[str, Any]:
    """Pure pagination transition classifier shared by vector tests (Python <-> JS parity)."""
    obs_page = observation.get("page")
    obs_keys = list(observation.get("keys") or [])
    obs_query = observation.get("query")
    obs_qgen = observation.get("queryGen")
    busy = bool(observation.get("busy"))

    if before is None:
        if obs_page is not None and obs_page != 1:
            return {"decision": "blocked", "reason": "COLLECTION_START_REQUIRED"}
        if busy:
            state["last_sig"] = None
            state["stable_hits"] = 0
            return {"decision": "wait", "reason": None}
        return {"decision": "advanced", "reason": None}

    prev_qgen = before.get("queryGen")
    if isinstance(prev_qgen, int) and isinstance(obs_qgen, int) and obs_qgen < prev_qgen:
        return {"decision": "blocked", "reason": "STALE_QUERY_RESPONSE"}
    if before.get("query") is not None and obs_query is not None and obs_query != before.get("query"):
        return {"decision": "blocked", "reason": "COLLECTION_SCOPE_MISMATCH"}

    prev_page = before.get("page")
    prev_keys = list(before.get("keys") or [])
    seen_pages = set(before.get("seenPages") or ([prev_page] if prev_page is not None else []))
    seen_keys = set(before.get("seenKeys") or prev_keys)

    page_changed = prev_page is not None and obs_page is not None and obs_page != prev_page
    keys_changed = obs_keys != prev_keys

    if busy or (not page_changed and not keys_changed) or (page_changed and not keys_changed and bool(prev_keys)):
        state["last_sig"] = None
        state["stable_hits"] = 0
        return {"decision": "wait", "reason": None}

    if prev_page is not None and obs_page is not None:
        if obs_page != prev_page + 1 or obs_page in seen_pages:
            return {"decision": "blocked", "reason": "COLLECTION_PAGE_GAP"}

    if len(set(obs_keys)) != len(obs_keys) or any(k in seen_keys for k in obs_keys):
        return {"decision": "blocked", "reason": "COLLECTION_DUPLICATE_KEY"}

    sig = (obs_page, tuple(obs_keys))
    if state.get("last_sig") == sig:
        state["stable_hits"] = int(state.get("stable_hits") or 0) + 1
    else:
        state["last_sig"] = sig
        state["stable_hits"] = 1
    if state["stable_hits"] >= 2:
        return {"decision": "advanced", "reason": None}
    return {"decision": "wait", "reason": None}


def validate_selection_scope(
    *,
    selected_keys: list[str],
    reported_total: int | None,
    approved_keys: list[str],
) -> dict[str, Any]:
    """X11: Verify 'select current page' vs 'select all matching' never widens approved scope."""
    clean_sel = [str(k).strip() for k in selected_keys if isinstance(k, str) and k.strip()]
    if len(clean_sel) != len(selected_keys) or len(set(clean_sel)) != len(clean_sel):
        return {"ok": False, "reason": "ROW_KEY_COLLISION"}
    approved_set = set(approved_keys)
    if not set(clean_sel).issubset(approved_set):
        return {"ok": False, "reason": "COLLECTION_SCOPE_MISMATCH"}
    if reported_total is not None and reported_total != len(clean_sel):
        return {"ok": False, "reason": "COLLECTION_SCOPE_MISMATCH"}
    return {"ok": True, "reason": None, "count": len(clean_sel)}


def decide_run_status(
    *,
    ok_all: bool,
    err_all: str | None,
    stop_reason: str | None,
    execution_mode: str,
    counters: dict[str, Any],
    traversal: dict[str, dict[str, Any]] | None,
) -> tuple[str, str | None]:
    """Unified terminal status projection following §4.2 priority order (unknown_outcome ALWAYS suppresses waiting_heal)."""
    effective_reason = err_all or stop_reason
    if not ok_all:
        if err_all == "MASK_ABORTED":
            return "aborted", err_all
        if counters.get("unknown_outcome"):
            return "paused", err_all or stop_reason or "ROW_VERIFICATION_UNAVAILABLE"
        if err_all == "WAITING_HUMAN":
            return "waiting_human", err_all
        if err_all == "HEAL_SUGGESTED":
            return "waiting_heal", err_all
        if err_all in (
            _SCOPE_STOP_CODES
            | _PAGINATION_PAUSE_CODES
            | {"WORKBENCH_PURCHASE_NOT_SUBMITTED", "TIMEOUT", "WAIT_TIMEOUT", "INSTANCE_UNKNOWN",
               "DISPATCH_EXCEPTION", "MASK_PAUSED", "MASK_INTERRUPTED", "PERSISTENCE_OR_ACCESS_STOP"}
        ):
            return "paused", err_all
        return "failed", err_all
    if counters.get("unknown_outcome"):
        return "paused", effective_reason or "ROW_VERIFICATION_UNAVAILABLE"
    if execution_mode == "execute" and traversal:
        for info in traversal.values():
            if info.get("state") in {"blocked", "limited"}:
                return "paused", str(info.get("reason") or effective_reason or "COLLECTION_INCOMPLETE")
    if counters.get("failed") or (execution_mode == "execute" and counters.get("uncertain")):
        return "failed", effective_reason or "COLLECTION_INCOMPLETE"
    return "completed", stop_reason


def build_run_receipt(run_id: str, state: dict[str, Any], ledger: RowLedger) -> dict[str, Any]:
    """Single canonical projection shared by execute, snapshot_result, replay and resolve_unknown_row."""
    final_rows = [
        {
            "seq": r.get("seq"),
            "page_index": r.get("page_index"),
            "row_key_hash": r.get("row_key_hash"),
            "display_label": r.get("display_label"),
            "outcome": r.get("outcome"),
            "filter_result": r.get("filter_result"),
            "post_assert": r.get("post_assert"),
            "error_code": r.get("error_code"),
            "duration_ms": r.get("duration_ms"),
            "ts": r.get("ts"),
        }
        for r in ledger.entries
        if r.get("phase") == "final"
        and ledger.latest_by_key.get(r.get("row_key_hash"), r) == r
    ]
    counters = dict(state.get("counters") or {})
    status = state.get("status")
    stop_reason = state.get("stop_reason")
    traversal = state.get("traversal")
    summary = None
    plan = state.get("write_manifest")
    if plan:
        prior = 0 if state["execution_mode"] == "sample_trial" else len(plan["prior"])
        summary = dict.fromkeys(("succeeded", "failed", "skipped_condition", "uncertain", "unknown_outcome",
                                 "not_started"), 0)
        summary["prior_confirmed"] = prior
        for key in plan["approved"]:
            item = ledger.latest_by_key.get(key)
            outcome = "not_started" if not item else item.get("outcome") or "unknown_outcome"
            if outcome not in summary:
                outcome = "unknown_outcome"
            summary[outcome] += 1
        counters.update(summary)
        if summary["unknown_outcome"] or state.get("ledger_seq", 0) > ledger.seq:
            status = "paused"
        elif status == "completed" and sum(summary[k] for k in ("failed", "uncertain", "not_started")):
            status = "failed"
    if status == "completed" and state.get("execution_mode") == "execute" and isinstance(traversal, dict):
        for info in traversal.values():
            if isinstance(info, dict) and info.get("state") in {"blocked", "limited"}:
                status = "paused"
                if not stop_reason and info.get("reason"):
                    stop_reason = str(info["reason"])
                break
    if status == "completed" and (
        counters.get("failed") or (state.get("execution_mode") == "execute" and counters.get("uncertain"))
    ):
        status, stop_reason = "failed", stop_reason or "COLLECTION_INCOMPLETE"
    has_unknown_write = bool(
        counters.get("unknown_outcome")
        or any(
            r.get("phase") == "dispatching" or r.get("outcome") == "unknown_outcome"
            for r in ledger.latest_by_key.values()
        )
    )
    if has_unknown_write and status != "aborted":
        status = "paused"
    projected_heal = None if (has_unknown_write or status == "aborted") else state.get("active_heal")
    return {
        "run_id": run_id,
        "status": status,
        "outcome_summary": summary,
        "traversal": traversal if isinstance(traversal, dict) and traversal else None,
        "execution_mode": state.get("execution_mode"),
        "stop_reason": stop_reason,
        "human_instruction": state.get("human_instruction"),
        "active_heal": projected_heal,
        "counters": counters,
        "llm_calls": int(state.get("llm_calls") or 0),
        "exports": state.get("exports") or {},
        "ledger_preview": final_rows[-100:],
        "ledger_total": len(ledger.entries),
        "sample_limit": state.get("sample_limit"),
        "checkpoint_id": state.get("pending_pause_step_id") if status == "waiting_human" else None,
        "interrupted_purchase": state.get("status") == "running" and bool(plan and plan.get("purchase")),
        **({"read_page": state["read_page"]} if state.get("read_page") else {}),
        **({"learnable": True, "learning_fields": state["learning_fields"]}
           if state.get("experience_output") and state.get("learning_fields") and state.get("status") == "completed"
           else {}),
    }


def project_run_receipt(
    run_id: str,
    state: dict[str, Any],
    ledger: RowLedger,
    *,
    audience: Literal["operator_card", "summary"] = "operator_card",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Purpose-scoped run projection isolating private strategies and consumable tickets (G2-26)."""
    base = build_run_receipt(run_id, state, ledger)
    raw_heal = base.get("active_heal")
    safe_card, heal_expired = sanitize_active_heal_for_operator(raw_heal, now=now)
    has_heal = safe_card is not None
    status = base.get("status")
    stop_reason = base.get("stop_reason")
    if heal_expired and status == "waiting_heal":
        status = "paused"
        stop_reason = "HEAL_EXPIRED"
    last_failure = state.get("last_heal_failure") if isinstance(state.get("last_heal_failure"), dict) else None
    failure_batch_id = (
        (raw_heal.get("failure_batch_id") if isinstance(raw_heal, dict) else None)
        or (last_failure.get("failure_batch_id") if last_failure else None)
    )
    extra_meta = {
        "status": status,
        "stop_reason": stop_reason,
        "has_active_heal": has_heal,
        "heal_expired": heal_expired,
        "revision": state.get("revision"),
        "draft_id": state.get("draft_id"),
        "definition_digest": state.get("definition_digest"),
        "admission_category": state.get("admission_category"),
        **({"failure_batch_id": str(failure_batch_id)} if audience == "operator_card" and failure_batch_id else {}),
    }
    if audience == "summary":
        return {
            **base,
            **extra_meta,
            "active_heal": None,
        }
    return {
        **base,
        **extra_meta,
        "active_heal": safe_card,
    }


class AutomationDomDriver(Protocol):
    def scan_table(self, tab_id: str, payload: dict[str, Any]) -> dict[str, Any]: ...
    def exec_step(self, tab_id: str, payload: dict[str, Any]) -> dict[str, Any]: ...
    def set_mask(self, tab_id: str, payload: dict[str, Any]) -> dict[str, Any]: ...
    def observe_candidates(self, tab_id: str, payload: dict[str, Any]) -> dict[str, Any]: ...


class ElectronAutomationBridgeClient:
    """Direct local HTTP client to Electron Main's authenticated target resolver bridge."""

    def __init__(self, endpoints_path: Path | None = None, timeout_s: float = 20.0) -> None:
        self.endpoints_path = endpoints_path or (
            get_workspace_root_dir() / "runtime_state" / "electron-browser-endpoints.json"
        )
        self.timeout_s = timeout_s
        self._owner: ContextVar[dict[str, Any] | None] = ContextVar("automation_owner", default=None)

    @contextmanager
    def claim_tab(
        self, tab_id: str, run_id: str, expected_origin: str | None, app_id: str | None,
    ) -> Iterator[None]:
        owner = self._post("/automation/begin", tab_id, {
            "runId": run_id, "ownerPid": os.getpid(), "expectedOrigin": expected_origin, "appId": app_id,
        })
        if not owner.get("ok") or not isinstance(owner.get("credential"), str) or not owner["credential"]:
            raise WorkbenchError(409, "WORKBENCH_RUN_BUSY", "页面已被占用或身份发生变化，请重新检查目标页面")
        token = self._owner.set({
            "credential": owner["credential"], "runId": run_id, "tabId": tab_id,
            "fieldProtocol": owner.get("fieldProtocol"),
            "documentKey": owner.get("documentKey"),
            "contextKey": owner.get("contextKey"),
        })
        try:
            yield
        finally:
            try:
                self._post("/automation/end", tab_id, {})
            except WorkbenchError:
                # Never replace the persisted result with a cleanup failure. Host expiry fences the old owner.
                pass
            finally:
                self._owner.reset(token)

    def supports_field_receipts(self) -> bool:
        return (self._owner.get() or {}).get("fieldProtocol") == 1

    def current_context_key(self) -> str:
        key = (self._owner.get() or {}).get("contextKey")
        if not isinstance(key, str) or not re.fullmatch(r"[a-f0-9-]{36}", key):
            raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "无法核验原业务页面身份")
        return key

    def current_document_key(self) -> str | None:
        dk = (self._owner.get() or {}).get("documentKey")
        return dk if isinstance(dk, str) and dk.strip() else None

    def _load_endpoint(self) -> tuple[str, str]:
        if not self.endpoints_path.is_file():
            raise WorkbenchError(503, "WORKBENCH_ELECTRON_UNAVAILABLE", "未检测到桌面浏览器执行桥，请在桌面端打开业务页后重试")
        try:
            data = json.loads(self.endpoints_path.read_text(encoding="utf-8"))
            base = str(data.get("target_resolver") or "").rstrip("/")
            token = str((data.get("env_json") or {}).get("PLAYWRIGHT_MCP_TARGET_RESOLVER_TOKEN") or "")
            if not base.startswith("http://127.0.0.1:") or not token:
                raise ValueError("invalid endpoint")
            return base, token
        except (OSError, ValueError, TypeError) as exc:
            raise WorkbenchError(503, "WORKBENCH_ELECTRON_UNAVAILABLE", "桌面浏览器执行桥配置不可用") from exc

    def _post(self, route: str, tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        owner = self._owner.get()
        if route != "/automation/begin" and (not owner or owner["tabId"] != tab_id):
            return {"ok": False, "status": "ownership_lost"}
        base, token = self._load_endpoint()
        try:
            with httpx.Client(timeout=self.timeout_s, trust_env=False) as client:
                resp = client.post(
                    f"{base}{route}",
                    headers={"Authorization": f"Bearer {token}"},
                    json={**payload, **(owner or {}), "tabId": tab_id},
                )
            if resp.status_code != 200:
                raise WorkbenchError(
                    502, "WORKBENCH_BRIDGE_ERROR", f"桌面执行桥返回异常 ({resp.status_code})",
                )
            out = resp.json()
            return out if isinstance(out, dict) else {"ok": False, "status": "invalid_response"}
        except WorkbenchError:
            raise
        except Exception as exc:
            raise WorkbenchError(503, "WORKBENCH_ELECTRON_UNAVAILABLE", f"连接桌面浏览器执行桥失败: {exc}") from exc

    def scan_table(self, tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self._post("/automation/scan-table", tab_id, payload)

    def exec_step(self, tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        req = dict(payload)
        if (
            not req.get("dryRun")
            and "actionWaitMs" not in req
            and req.get("op") in {"browser.click", "browser.fill", "browser.select", "browser.check", "browser.download"}
        ):
            req["actionWaitMs"] = 3500
        return self._post("/automation/exec-step", tab_id, req)

    def set_mask(self, tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self._post("/automation/mask", tab_id, payload)

    def observe_candidates(self, tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self._post("/automation/observe-candidates", tab_id, payload)

    def begin_controlled_download(self, tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self._post("/automation/download-begin", tab_id, payload)

    def consume_controlled_download(self, tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self._post("/automation/download-consume", tab_id, payload)

    def close_controlled_download(self, tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self._post("/automation/download-close", tab_id, payload)


class RowLedger:
    """Append-only two-phase WAL ledger persisted in runs/<run_id>/ledger.jsonl."""

    def __init__(self, path: Path, *, recover_dangling: bool = True) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.seq = 0
        self.latest_by_key: dict[str, dict[str, Any]] = {}
        self.entries: list[dict[str, Any]] = []
        self.has_unterminated_final_record = False
        self.physical_lines = 0
        self.byte_length = 0
        self._load_existing(recover_dangling=recover_dangling)

    def _load_existing(self, *, recover_dangling: bool) -> None:
        if not self.path.is_file():
            return

        def validate_ledger_entry(rec: dict[str, Any], expected_seq: int) -> tuple[str, str] | None:
            if rec.get("seq") != expected_seq:
                return ("sequence_mismatch", "账本序号不连续，请核对业务结果")
            if not rec.get("step_id"):
                return ("invalid_record", "账本缺少有效步骤标识")
            key = rec.get("row_key_hash")
            if not isinstance(key, str) or not key or rec.get("phase") not in {"dispatching", "final"}:
                return ("invalid_record", "账本记录缺少有效行键或阶段")
            return None

        result = read_jsonl_strict(
            self.path,
            file_kind="ledger",
            validator=validate_ledger_entry,
            require_trailing_lf=False,
        )
        self.physical_lines = result.physical_lines
        self.byte_length = result.byte_length
        self.has_unterminated_final_record = result.has_unterminated_final_record
        for rec in result.records:
            self.seq += 1
            key = rec["row_key_hash"]
            self.latest_by_key[key] = rec
            self.entries.append(rec)

        if not recover_dangling:
            return
        if self.has_unterminated_final_record:
            raise JsonlIntegrityError(
                "账本末条记录缺少终止换行符，暂停自动收敛与继续追加，已保留原件",
                file_kind="ledger",
                reason="missing_trailing_lf",
                line=self.physical_lines,
                verified_count=len(self.entries),
                byte_offset=self.byte_length,
            )
        # Crash recovery (only under exclusive run lock, after full file validation & trailing LF check):
        # any dangling dispatching record converges to unknown_outcome and is never auto-retried.
        for key, rec in list(self.latest_by_key.items()):
            if rec.get("phase") == "dispatching":
                self.append({
                    "step_id": rec.get("step_id"),
                    "page_index": rec.get("page_index"),
                    "row_key_hash": key,
                    "display_label": rec.get("display_label", "未命名记录"),
                    "phase": "final",
                    "outcome": "unknown_outcome",
                    "mutated": True,
                    "error_code": "CRASH_DURING_DISPATCH",
                })

    def append(self, record: dict[str, Any]) -> dict[str, Any]:
        if self.has_unterminated_final_record:
            raise JsonlIntegrityError(
                "账本末条记录缺少终止换行符，禁止直接追加，已保留原件",
                file_kind="ledger",
                reason="missing_trailing_lf",
                line=self.physical_lines,
                verified_count=len(self.entries),
                byte_offset=self.byte_length,
            )
        next_seq = self.seq + 1
        entry = {"seq": next_seq, "ts": _utc_now(), **record}
        previous = self.latest_by_key.get(record["row_key_hash"], {})
        if record["phase"] == "dispatching":
            entry["operation_id"] = uuid.uuid4().hex
        elif previous.get("operation_id"):
            entry["operation_id"] = previous["operation_id"]
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        self.seq = next_seq
        key = entry.get("row_key_hash")
        if isinstance(key, str) and key:
            self.latest_by_key[key] = entry
        self.entries.append(entry)
        return entry

    def is_processed(self, row_key_hash: str) -> bool:
        rec = self.latest_by_key.get(row_key_hash)
        if not rec:
            return False
        outcome = rec.get("outcome")
        # Succeeded, skipped, uncertain, and unknown_outcome are NEVER re-dispatched automatically.
        return outcome in {"succeeded", "skipped_condition", "uncertain", "unknown_outcome"} or rec.get("phase") == "dispatching"


@dataclass(frozen=True)
class WriteContract:
    """Server-owned integration for one approved definition and business operation."""

    action: str
    verify: Callable[[dict[str, Any]], dict[str, Any]]
    purchase: PurchasePilot | None = None


def build_readonly_write_contract(
    *,
    action: str,
    query_record: Callable[[dict[str, Any]], dict[str, Any] | None],
    ready_states: frozenset[str],
    target_states: frozenset[str],
    rejected_states: frozenset[str] = frozenset(),
    expected_org: str | None = None,
) -> WriteContract:
    """Build a fail-closed WriteContract backed by a server-trusted read-only business query.

    `query_record(request)` must query the business system read-only and return a dict with:
      - `business_id`: matched business identifier (must match the row's business key when present)
      - `org_id`: organization / tenant scope (checked when `expected_org` is configured)
      - `state`: live business state string
      - `version`: non-empty record version token
      - `proof`: non-empty business receipt / audit reference
      - optional `operation_id` / `value_digest` / `evidence_ref` for post-write correlation
    """
    def verify(request: dict[str, Any]) -> dict[str, Any]:
        record = query_record(dict(request))
        if not isinstance(record, dict):
            return {**request, "status": "unknown", "proof": "", "version": ""}
        row = request.get("row") or {}
        row_key = row.get("key")
        business_id = str(record.get("business_id") or "").strip()
        version = str(record.get("version") or "").strip()
        proof = str(record.get("proof") or "").strip()
        state = str(record.get("state") or "").strip()
        if not business_id or not version or not proof:
            return {**request, "status": "unknown", "proof": "", "version": ""}
        if row_key and business_id != str(row_key):
            return {**request, "status": "unknown", "proof": "", "version": ""}
        if expected_org and str(record.get("org_id") or "").strip() != expected_org:
            return {**request, "status": "unknown", "proof": "", "version": ""}
        phase = request.get("phase")
        status = "unknown"
        if phase == "before":
            if state in ready_states:
                status = "ready"
        elif phase in {"after", "prior"}:
            rec_op = record.get("operation_id")
            rec_val = record.get("value_digest")
            op_ok = not request.get("operation_id") or rec_op == request["operation_id"]
            val_ok = rec_val is None or rec_val == request.get("value")
            if state in target_states and op_ok and val_ok:
                status = "confirmed"
            elif phase == "after" and state in rejected_states and op_ok:
                status = "rejected"
        elif phase == "resolve":
            ev = str(request.get("evidence_ref") or "").strip()
            rec_ev = str(record.get("evidence_ref") or proof).strip()
            if ev and ev == rec_ev:
                if state in target_states:
                    status = "confirmed"
                elif state in ready_states or state in rejected_states:
                    status = "rejected"
        return {**request, "status": status, "proof": proof, "version": version}

    return WriteContract(action=action, verify=verify)


@dataclass
class ApprovedBatch:
    manifest: dict[str, Any]
    rows: dict[str, dict[str, Any]]
    contract: WriteContract


class UnifiedAutomationRunner:
    """Deterministic interpreter for Definition v2.1 automation documents."""

    def __init__(
        self,
        *,
        driver: AutomationDomDriver | None = None,
        run_store: RunStateStore | None = None,
        evidence_store: TrialEvidenceStore | None = None,
        dataset_store: AutomationDatasetStore | None = None,
        field_rules: dict[tuple[str, str, str, str], dict[str, Any]] | None = None,
        sleep_fn=time.sleep,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.order_source: dict[str, Any] | None = None
        self.regression_version: str | None = None
        self.begin_regression: Callable[[str], None] | None = None
        self.driver = driver or ElectronAutomationBridgeClient()
        self.run_store = run_store or RunStateStore()
        self.evidence_store = evidence_store
        self.dataset_store = dataset_store
        self.sleep_fn = sleep_fn
        self.clock_fn = clock_fn
        # Supplied by trusted integrations only. Never infer local-only effects from a recording or page text.
        self.field_rules = field_rules if field_rules is not None else {}
        self.application_binding: dict[str, str] | None = None
        self.token_store: ConfirmationTokenStore | None = None
        self.write_contracts: dict[tuple[str, str, str, str], WriteContract] = {}
        self.authorized_export_steps: set[str] = set()
        self.export_registry: Any = None
        self.export_session_dir: Path | None = None
        self.reauthorize: Callable[[], bool] | None = None
        self.cancel_event: Event | None = None
        self.diagnostic_hook: Callable[[dict[str, Any]], None] | None = None
        self.parent_budget: RecoveryBudget | None = None

    def _emit_diagnostic(self, payload: dict[str, Any]) -> None:
        hook = self.diagnostic_hook
        if not callable(hook):
            return
        try:
            hook(dict(payload))
        except Exception:
            # Diagnostic logging failures must never alter verified business outcomes.
            pass

    @contextmanager
    def _claim_target(
        self, namespace: str, run_id: str, tab_id: str, origin: str | None, *, readonly: bool = False,
        before_claim: Callable[[], None] | None = None,
    ) -> Iterator[None]:
        # Agent and policy changes must not partition the same account's writer lock.
        binding = self.application_binding
        app_id = binding["app_id"] if binding else None
        identity = json.dumps([binding["owner"], app_id]) if binding else namespace
        writer = nullcontext() if readonly else self.run_store.claim_workbench_writer(identity)
        claim_tab = getattr(self.driver, "claim_tab", None)
        with writer, self.run_store.claim_workbench_execution(run_id):
            if before_claim:
                before_claim()
            with claim_tab(tab_id, run_id, origin, app_id) if claim_tab else nullcontext():
                yield

    def _safe_set_mask(self, tab_id: str, payload: dict[str, Any]) -> None:
        setter = getattr(self.driver, "set_mask", None)
        if not callable(setter):
            return
        try:
            setter(tab_id, payload)
        except Exception:
            pass

    def _safe_observe_candidates(self, tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        observer = getattr(self.driver, "observe_candidates", None)
        if not callable(observer):
            return {"ok": False, "candidates": []}
        try:
            res = observer(tab_id, payload)
            return res if isinstance(res, dict) else {"ok": False, "candidates": []}
        except Exception:
            return {"ok": False, "candidates": []}

    def resolve_heal(
        self,
        *,
        run_id: str,
        namespace: str,
        action: Literal["confirm_heal", "reject_heal", "reobserve"],
        ticket: str | None = None,
        candidate_id: str | None = None,
        failure_batch_id: str | None = None,
        candidate_index: int | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Approve, reject, or reobserve a localized heal proposal under strict locks and live re-verification (G2-05..09)."""
        # First read outside lock ONLY for routing lock scope & tab target; ALWAYS re-read inside lock!
        peek = self.run_store.get_state(run_id)
        if peek.get("namespace") != namespace:
            raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "无权操作其他账号或应用的自愈建议")
        if peek.get("status") == "aborted":
            raise WorkbenchError(409, "WORKBENCH_RUN_ABORTED", "该运行已取消，禁止确认或恢复自愈建议")

        def _has_unknown_in_ledger(run_dir_p: Path) -> bool:
            lgr = RowLedger(run_dir_p / "ledger.jsonl", recover_dangling=False)
            return any(
                r.get("phase") == "dispatching" or r.get("outcome") == "unknown_outcome"
                for r in lgr.latest_by_key.values()
            )

        if action == "reject_heal":
            with self.run_store.claim_workbench_execution(run_id):
                self._check_access()
                state = self.run_store.get_state(run_id)
                if state.get("namespace") != namespace:
                    raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "无权操作其他账号或应用的自愈建议")
                if state.get("status") == "aborted":
                    raise WorkbenchError(409, "WORKBENCH_RUN_ABORTED", "该运行已取消，禁止操作自愈建议")
                if _has_unknown_in_ledger(self.run_store._resolve_run_dir(run_id)):
                    raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "存在未核实的业务写入结果，请先核账后再处理定位建议")
                active_heal = state.get("active_heal")
                if state.get("status") != "waiting_heal" or not isinstance(active_heal, dict):
                    raise WorkbenchError(409, "WORKBENCH_NO_ACTIVE_HEAL", "当前运行没有待确认的定位自愈建议")
                expected_ticket = active_heal.get("ticket")
                if not ticket or not expected_ticket or ticket != expected_ticket:
                    raise WorkbenchError(409, "WORKBENCH_HEAL_TICKET_MISMATCH", "自愈建议票据已失效或与当前建议不匹配，请刷新后重试")
                if is_heal_expired(active_heal, now=now)[0]:
                    raise WorkbenchError(409, "WORKBENCH_HEAL_EXPIRED", "该自愈建议已过期，请重新观察页面")
                target_ref = str(active_heal.get("target_ref") or "")
                state["active_heal"] = None
                state["status"] = "paused"
                state["stop_reason"] = "HEAL_REJECTED"
                self.run_store.save_state(run_id, state)
                return {
                    "run_id": run_id,
                    "action": "reject_heal",
                    "target_ref": target_ref,
                    "status": "paused",
                    "stop_reason": "HEAL_REJECTED",
                    "heal_count": int(state.get("heal_count") or 0),
                    "draft_save": "not_requested",
                    "saved_draft": None,
                }

        is_readonly_run = peek.get("admission_category") == "strict_readonly"
        tab_id = str(peek.get("tab_id") or "")
        expected_origin = peek.get("expected_origin")
        use_live_claim = bool(tab_id) and not (
            isinstance(self.driver, ElectronAutomationBridgeClient)
            and not self.driver.endpoints_path.is_file()
            and not (isinstance(peek.get("active_heal"), dict) and peek["active_heal"].get("document_key"))
        )
        claim_ctx = (
            self._claim_target(namespace, run_id, tab_id, expected_origin, readonly=is_readonly_run)
            if use_live_claim
            else self.run_store.claim_workbench_execution(run_id)
        )

        with claim_ctx:
            self._check_access()
            state = self.run_store.get_state(run_id)
            if state.get("namespace") != namespace:
                raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "无权操作其他账号或应用的自愈建议")
            if state.get("status") == "aborted":
                raise WorkbenchError(409, "WORKBENCH_RUN_ABORTED", "该运行已取消，禁止确认或恢复自愈建议")
            if state.get("status") == "running":
                raise WorkbenchError(409, "WORKBENCH_RUN_BUSY", "任务正在执行中，请稍后重试")
            run_dir = self.run_store._resolve_run_dir(run_id)
            if _has_unknown_in_ledger(run_dir):
                raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "存在未核实的业务写入结果，请先核账后再处理定位建议")

            if action == "reobserve":
                active_heal = state.get("active_heal")
                last_fail = state.get("last_heal_failure")
                ctx_src: dict[str, Any] | None = None
                if state.get("status") == "waiting_heal" and isinstance(active_heal, dict):
                    card_expired, _ = is_heal_expired(active_heal, now=now)
                    ticket_ok = bool(ticket and ticket == active_heal.get("ticket"))
                    batch_ok = bool(
                        card_expired
                        and failure_batch_id
                        and (
                            failure_batch_id == active_heal.get("failure_batch_id")
                            or (isinstance(last_fail, dict) and failure_batch_id == last_fail.get("failure_batch_id"))
                        )
                    )
                    if not ticket_ok and not batch_ok:
                        raise WorkbenchError(409, "WORKBENCH_HEAL_TICKET_MISMATCH", "重新观察票据已失效，请刷新当前建议")
                    ctx_src = {
                        "step_id": active_heal.get("step_id"),
                        "target_ref": active_heal.get("target_ref"),
                        "target_label": active_heal.get("target_label"),
                        "target_kind": active_heal.get("target_kind") or "interactive",
                        "verify_scope": active_heal.get("verify_scope") or {},
                        "row_key_hash": active_heal.get("row_key_hash"),
                        "failed_strategies": (last_fail or {}).get("failed_strategies") if isinstance(last_fail, dict) else [],
                    }
                elif state.get("status") == "paused" and isinstance(last_fail, dict):
                    if not failure_batch_id or failure_batch_id != last_fail.get("failure_batch_id"):
                        raise WorkbenchError(409, "WORKBENCH_HEAL_TICKET_MISMATCH", "失败批次标识已失效，请刷新后重试")
                    ctx_src = last_fail
                else:
                    raise WorkbenchError(409, "WORKBENCH_NO_ACTIVE_HEAL", "当前运行没有可重新观察的定位失败上下文")

                reobs_budget = (
                    self.parent_budget.create_shared_child(max_model_calls=0, max_vision_calls=0, max_readonly_retries=2)
                    if self.parent_budget is not None
                    else RecoveryBudget(
                        max_model_calls=0,
                        max_vision_calls=0,
                        max_readonly_retries=2,
                        cancel_event=self.cancel_event,
                        clock_fn=self.clock_fn,
                    )
                )
                reobs_budget.restore_usage(state.get("recovery_budget_used"))
                grant = reobs_budget.acquire("readonly_retry", caller=f"{run_id}:reobserve")
                if not grant.get("granted"):
                    raise WorkbenchError(409, "WORKBENCH_BUDGET_EXHAUSTED", "本次运行的只读恢复额度已用尽，请手动修订流程")
                state["recovery_budget_used"] = reobs_budget.export_usage()
                self.run_store.save_state(run_id, state)

                obs = self._safe_observe_candidates(tab_id, {
                    "expectedOrigin": state.get("expected_origin"),
                    "failedTargetRef": ctx_src.get("target_ref"),
                    "targetLabel": ctx_src.get("target_label") or ctx_src.get("target_ref"),
                    "targetKind": ctx_src.get("target_kind") or "interactive",
                    "failedStrategies": ctx_src.get("failed_strategies") or [],
                    **(ctx_src.get("verify_scope") or {}),
                })
                reobs_budget.record_outcome(caller=f"{run_id}:reobserve", outcome="ok" if obs.get("ok") else "failed")
                state["recovery_budget_used"] = reobs_budget.export_usage()
                self._check_access()
                live_doc_key = (
                    getattr(self.driver, "current_document_key", lambda: None)()
                    or obs.get("documentKey")
                )
                new_batch_id = f"hbatch_{uuid.uuid4().hex[:16]}"
                new_heal = issue_active_heal(
                    step_id=str(ctx_src.get("step_id") or ""),
                    target_ref=str(ctx_src.get("target_ref") or ""),
                    target_label=str(ctx_src.get("target_label") or ctx_src.get("target_ref") or ""),
                    target_kind=str(ctx_src.get("target_kind") or "interactive"),
                    raw_candidates=obs.get("candidates") or [] if obs.get("ok") else [],
                    ticket=obs.get("ticket"),
                    document_key=live_doc_key,
                    origin=state.get("expected_origin"),
                    tab_id=tab_id,
                    definition_digest=str(state.get("definition_digest") or ""),
                    revision=int(state.get("revision") or 1),
                    scope_payload=ctx_src.get("verify_scope") or {},
                    row_key_hash=ctx_src.get("row_key_hash"),
                    failure_batch_id=new_batch_id,
                    now=now,
                )
                state["last_heal_failure"] = {
                    **ctx_src,
                    "failure_batch_id": new_batch_id,
                }
                if new_heal is not None:
                    state["active_heal"] = new_heal
                    state["status"] = "waiting_heal"
                    state["stop_reason"] = "HEAL_SUGGESTED"
                else:
                    state["active_heal"] = None
                    state["status"] = "paused"
                    state["stop_reason"] = str(obs.get("status") or "HEAL_NO_CANDIDATES").upper()
                self.run_store.save_state(run_id, state)
                safe_card, _ = sanitize_active_heal_for_operator(state.get("active_heal"), now=now)
                return {
                    "run_id": run_id,
                    "action": "reobserve",
                    "target_ref": str(ctx_src.get("target_ref") or ""),
                    "status": state["status"],
                    "stop_reason": state["stop_reason"],
                    "heal_count": int(state.get("heal_count") or 0),
                    "failure_batch_id": new_batch_id,
                    "active_heal": safe_card,
                    "draft_save": "not_requested",
                    "saved_draft": None,
                }

            # action == "confirm_heal"
            active_heal = state.get("active_heal")
            if state.get("status") != "waiting_heal" or not isinstance(active_heal, dict):
                raise WorkbenchError(409, "WORKBENCH_NO_ACTIVE_HEAL", "当前运行没有待确认的定位自愈建议")

            expected_ticket = active_heal.get("ticket")
            if expected_ticket and ticket != expected_ticket:
                raise WorkbenchError(409, "WORKBENCH_HEAL_TICKET_MISMATCH", "自愈建议票据已失效或与当前建议不匹配，请刷新后重试")

            expired, exp_reason = is_heal_expired(active_heal, now=now)
            if expired:
                state["active_heal"] = None
                state["status"] = "paused"
                state["stop_reason"] = "HEAL_EXPIRED"
                self.run_store.save_state(run_id, state)
                raise WorkbenchError(
                    409,
                    "WORKBENCH_HEAL_EXPIRED",
                    "该自愈建议已过期或缺少有效期，请重新观察页面后确认" if exp_reason != "invalid_expires_at" else "该自愈建议有效期格式无效，请重新观察页面",
                )

            if not expected_ticket or not ticket or not candidate_id:
                raise WorkbenchError(400, "WORKBENCH_HEAL_CANDIDATE_INVALID", "确认自愈必须携带有效票据与候选标识，禁止仅凭下标确认")

            if (
                active_heal.get("definition_digest")
                and state.get("definition_digest")
                and active_heal.get("definition_digest") != state.get("definition_digest")
            ):
                raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "流程版本已变化，原自愈建议已失效")

            candidates = active_heal.get("candidates") or []
            chosen = next(
                (c for c in candidates if isinstance(c, dict) and c.get("candidate_id") == candidate_id),
                None,
            )
            if chosen is None:
                raise WorkbenchError(400, "WORKBENCH_HEAL_CANDIDATE_INVALID", "未找到对应的自愈候选标识")
            strategies = chosen.get("strategies")
            if not isinstance(strategies, list) or not strategies:
                raise WorkbenchError(400, "WORKBENCH_HEAL_CANDIDATE_INVALID", "该候选缺少有效定位策略")
            for strat in strategies:
                validate_strategy(strat)

            # Live document identity & read-only target re-verification (G2-07, zero business dispatch)
            heal_doc_key = active_heal.get("document_key")
            live_doc_key = getattr(self.driver, "current_document_key", lambda: None)()
            if heal_doc_key and live_doc_key and heal_doc_key != live_doc_key:
                state["active_heal"] = None
                state["status"] = "paused"
                state["stop_reason"] = "HEAL_DOCUMENT_CHANGED"
                self.run_store.save_state(run_id, state)
                raise WorkbenchError(409, "WORKBENCH_HEAL_DOCUMENT_CHANGED", "目标页面已重载或切换文档，请重新观察候选")

            should_verify_live = bool(tab_id) and (
                bool(heal_doc_key)
                or not isinstance(self.driver, ElectronAutomationBridgeClient)
                or self.driver.endpoints_path.is_file()
            )
            if should_verify_live:
                verify_res = self.driver.exec_step(tab_id, {
                    "op": "browser.verify_candidate",
                    "dryRun": True,
                    "strategies": strategies,
                    "targetKind": active_heal.get("target_kind") or "interactive",
                    "expectedOrigin": state.get("expected_origin"),
                    **(active_heal.get("verify_scope") or {}),
                })
                res_doc_key = verify_res.get("documentKey") if isinstance(verify_res, dict) else None
                if heal_doc_key and res_doc_key and res_doc_key != heal_doc_key:
                    state["active_heal"] = None
                    state["status"] = "paused"
                    state["stop_reason"] = "HEAL_DOCUMENT_CHANGED"
                    self.run_store.save_state(run_id, state)
                    raise WorkbenchError(409, "WORKBENCH_HEAL_DOCUMENT_CHANGED", "目标页面文档已变化，请重新观察候选")
                if not isinstance(verify_res, dict) or not verify_res.get("ok"):
                    v_status = str((verify_res or {}).get("status") or "not_found")
                    raise WorkbenchError(
                        409,
                        "WORKBENCH_HEAL_REVERIFY_FAILED",
                        f"候选目标在当前页面复核未通过（{v_status}），请重新观察后确认",
                    )

            # Recheck access, cancellation, and expiry right before atomic commit (G2-07 / G2-08)
            self._check_access()
            expired_after, _ = is_heal_expired(active_heal, now=now)
            if expired_after:
                state["active_heal"] = None
                state["status"] = "paused"
                state["stop_reason"] = "HEAL_EXPIRED"
                self.run_store.save_state(run_id, state)
                raise WorkbenchError(409, "WORKBENCH_HEAL_EXPIRED", "确认期间自愈建议已过期，请重新观察页面")

            target_ref = str(active_heal.get("target_ref") or "")
            healed_targets = dict(state.get("healed_targets") or {})
            healed_targets[target_ref] = build_healed_target_entry(
                strategies=strategies,
                step_id=str(active_heal.get("step_id") or ""),
                definition_digest=str(state.get("definition_digest") or active_heal.get("definition_digest") or ""),
                revision=int(state.get("revision") or active_heal.get("revision") or 1),
                scope_digest=str(active_heal.get("scope_digest") or compute_scope_digest(active_heal.get("verify_scope"), row_key_hash=active_heal.get("row_key_hash"))),
                row_key_hash=active_heal.get("row_key_hash"),
            )
            state["healed_targets"] = healed_targets
            state["heal_count"] = int(state.get("heal_count") or 0) + 1
            state["active_heal"] = None
            state["status"] = "paused"
            state["stop_reason"] = "HEAL_CONFIRMED"
            self.run_store.save_state(run_id, state)
            return {
                "run_id": run_id,
                "action": "confirm_heal",
                "target_ref": target_ref,
                "status": "paused",
                "stop_reason": "HEAL_CONFIRMED",
                "heal_count": state["heal_count"],
                "definition_digest": state.get("definition_digest"),
                "draft_save": "not_requested",
                "saved_draft": None,
                "_strategies": strategies,
            }

    def resolve_unknown_row(
        self,
        *,
        run_id: str,
        namespace: str,
        row_key_hash: str,
        resolution: Literal["mark_succeeded", "retry_once"],
        evidence_ref: str,
        expected_seq: int | None = None,
    ) -> dict[str, Any]:
        """Record an explicit human resolution for an unknown_outcome row under the run execution lock."""
        if expected_seq is not None and (isinstance(expected_seq, bool) or not isinstance(expected_seq, int) or expected_seq < 1):
            raise WorkbenchError(400, "WORKBENCH_INVALID_SEQ", "行事件序号必须为正整数")
        binding = self.application_binding or {}
        identity = json.dumps([binding.get("owner"), binding.get("app_id")])
        with self.run_store.claim_workbench_writer(identity), self.run_store.claim_workbench_execution(run_id):
            self._check_access()
            state = self.run_store.get_state(run_id)
            plan = state.get("write_manifest") or {}
            if state.get("namespace") != namespace or plan.get("identity") != digest([binding.get("owner"), binding.get("app_id")]):
                raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "无权操作其他账号或应用的运行账本")
            run_dir = self.run_store._resolve_run_dir(run_id)
            ledger = RowLedger(run_dir / "ledger.jsonl", recover_dangling=True)
            current = ledger.latest_by_key.get(row_key_hash)
            if plan.get("purchase") and (state.get("status") != "paused" or expected_seq is None
                                         or row_key_hash not in plan["approved"]
                                         or state.get("ledger_seq", 0) > ledger.seq):
                raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "Purchase ledger changed")
            if not current or current.get("outcome") != "unknown_outcome":
                raise WorkbenchError(409, "WORKBENCH_ROW_NOT_UNKNOWN", "该记录当前不处于待人工核实状态")
            if expected_seq is not None and int(current.get("seq") or 0) != expected_seq:
                raise WorkbenchError(
                    409,
                    "WORKBENCH_ROW_SEQ_CONFLICT",
                    "该行已产生更新的执行事件，旧处置卡片已失效，请刷新最新账本后再核对",
                )
            contract = self.write_contracts.get((binding["owner"], binding["app_id"], plan["origin"], plan["definition"]))
            if (not contract or contract.action != plan["action"] or not current.get("operation_id")
                    or not evidence_ref.strip() or plan.get("purchase") != (
                        contract.purchase.signature if contract.purchase else None
                    )):
                raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "缺少核对依据")
            verified = self._verify(ApprovedBatch(plan, {}, contract), row_key_hash, "resolve",
                                    current["operation_id"], evidence_ref)
            if verified != ("confirmed" if resolution == "mark_succeeded" else "rejected"):
                raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "业务结果未核实")
            self._check_access()
            new_outcome = "succeeded" if resolution == "mark_succeeded" else "failed"
            extra: dict[str, Any] = {}
            if resolution == "retry_once":
                extra["retry_grant_id"] = f"grant_{uuid.uuid4().hex[:16]}"
                extra["source_operation_id"] = current["operation_id"]
            entry = ledger.append({
                "step_id": current.get("step_id"),
                "page_index": current.get("page_index"),
                "row_key_hash": row_key_hash,
                "display_label": current.get("display_label", "未命名记录"),
                "phase": "final",
                "filter_result": current.get("filter_result", "true"),
                "outcome": new_outcome,
                "mutated": resolution == "mark_succeeded",
                "proof": digest(evidence_ref),
                "post_assert": "human_verified" if resolution == "mark_succeeded" else "human_allow_retry",
                "error_code": None if resolution == "mark_succeeded" else "HUMAN_RETRY_APPROVED",
                **extra,
            })
            state["ledger_seq"] = ledger.seq
            if plan.get("purchase"):
                complete = all(
                    ledger.latest_by_key.get(key, {}).get("outcome") == "succeeded"
                    for key in plan["approved"]
                )
                if complete:
                    state.update(status="completed", stop_reason=None, error=None)
                else:
                    state.update(status="paused", stop_reason="WORKBENCH_PURCHASE_RESUME")
            snapshot = self.snapshot_result(run_id, namespace)
            counters = snapshot["counters"]
            if state.get("pending_field_row") == row_key_hash:
                # An explicit resolution either closes the row or authorizes a fresh preview of that row.
                state.pop("pending_field_ids", None)
                state.pop("pending_field_row", None)
            state["counters"] = counters
            self.run_store.save_state(run_id, state)
            return {
                "run_id": run_id,
                "row_key_hash": row_key_hash,
                "resolution": resolution,
                "outcome": new_outcome,
                "retry_grant_id": extra.get("retry_grant_id"),
                "outcome_summary": snapshot.get("outcome_summary"),
                "counters": counters,
                "entry": entry,
            }

    def snapshot_result(self, run_id: str, namespace: str) -> dict[str, Any]:
        state = self.run_store.get_state(run_id)
        if state.get("namespace") != namespace:
            raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "无权访问该运行记录")
        run_dir = self.run_store._resolve_run_dir(run_id)
        ledger = RowLedger(run_dir / "ledger.jsonl", recover_dangling=False)
        return project_run_receipt(run_id, state, ledger)

    def execute_single_step(
        self,
        *,
        document: dict[str, Any],
        namespace: str,
        tab_id: str,
        step_id: str,
        inputs: dict[str, Any] | None = None,
        expected_origin: str | None = None,
    ) -> dict[str, Any]:
        """Step-Over helper: run exactly one leaf step on the live page for interactive authoring/debugging."""
        validate_automation_admission(document, namespace)
        body = document["revision"]["definition"]
        catalog = document["catalog"]
        targets = catalog.get("targets") or {}
        run_inputs = dict(inputs or {})

        step = next((item for item in _walk_steps(body["steps"]) if item["id"] == step_id), None)
        if step is None:
            raise WorkbenchError(404, "WORKBENCH_STEP_NOT_FOUND", f"未找到步骤 {step_id}")
        op = step.get("op")
        binding = _field_binding(step)
        if binding and binding["source"] == "input":
            _validate_field_input(run_inputs.get(binding["ref"]))
        if binding and binding["source"] == "row_field":
            raise WorkbenchError(400, "WORKBENCH_SINGLE_STEP_UNSUPPORTED", "该字段需要绑定数据行")
        if op in {"table.for_each_row", "dataset.for_each", "flow.if", "human.pause"}:
            raise WorkbenchError(400, "WORKBENCH_SINGLE_STEP_UNSUPPORTED", "容器或人工接管节点不支持单步执行，请使用预演高亮或试跑前 3 条")

        target_ref = step.get("target_ref")
        t_spec = targets.get(target_ref) if target_ref else None
        strategies = list(t_spec["strategies"]) if t_spec else []
        scope_payload: dict[str, Any] = {}
        within_ref = t_spec.get("within_ref") if t_spec else None
        if within_ref == "$current_row":
            raise WorkbenchError(
                400,
                "WORKBENCH_SINGLE_STEP_UNSUPPORTED",
                "该步骤依赖表格当前行上下文，请使用「预演高亮」或「试跑前 3 条」验证",
            )
        if within_ref:
            scope_payload = (
                {"withinStrategies": targets[within_ref]["strategies"]}
                if within_ref in targets else {"unboundScope": True}
            )

        t0 = time.monotonic()
        self._check_access()
        if op == "data.extract_fields":
            # Pre-check per-field scope (e.g. $current_row or cyclic/missing within_ref) BEFORE claiming a lease (G1-19).
            _, scope_err, _, _ = build_extract_fields_payload(
                step,
                targets=targets,
                row_ctx=None,
                expected_origin=expected_origin,
                correlation_id="precheck",
                step_scope_payload=scope_payload,
            )
            if scope_err == "ROW_CONTEXT_MISSING":
                raise WorkbenchError(
                    400,
                    "WORKBENCH_SINGLE_STEP_UNSUPPORTED",
                    "该抽取步骤的字段依赖表格当前行上下文，请使用「预演高亮」或「试跑前 3 条」验证",
                )
            if scope_err is not None:
                raise WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", f"字段作用域无效：{scope_err}")
        with self._claim_target(namespace, f"run_{uuid.uuid4().hex[:12]}", tab_id, expected_origin, readonly=True):
            self._check_access()
            return self._execute_leaf(
                tab_id, step, op, strategies, scope_payload, expected_origin, t0, targets,
            )

    def _execute_leaf(
        self, tab_id: str, step: dict[str, Any], op: str, strategies: list[dict[str, Any]],
        scope_payload: dict[str, Any], expected_origin: str | None, t0: float,
        targets: dict[str, Any],
    ) -> dict[str, Any]:
        observation_dict: dict[str, Any] | None = None
        if op in _FIELD_OPS or op == "browser.click":
            res = self.driver.exec_step(tab_id, {
                "op": op, "dryRun": True, "strategies": strategies,
                "expectedOrigin": expected_origin, **scope_payload,
            })
            if res.get("ok") and (
                res.get("status") != "dry_run_matched" or (res.get("observed") or {}).get("dispatch") != "not_dispatched"
            ):
                res = {"ok": False, "status": "preview_unverified"}
        elif op == "browser.download":
            res = {"ok": False, "status": "field_context_missing"}
        elif op == "browser.wait_for":
            if step.get("until") == "network_idle":
                res = {"ok": False, "status": "wait_network_idle_unverifiable", "observed": {"state": "unknown"}}
            else:
                res = self.driver.exec_step(tab_id, {
                    "op": "browser.wait_for",
                    "until": step.get("until", "visible"),
                    "strategies": strategies,
                    "timeoutMs": int(step.get("timeout_ms") or 5000),
                    "expectedOrigin": expected_origin,
                    **scope_payload,
                })
        elif op == "data.extract_fields":
            corr_id = f"step_{uuid.uuid4().hex[:12]}"
            dom_payload, pre_err, declared_aliases, alias_to_target = build_extract_fields_payload(
                step,
                targets=targets,
                row_ctx=None,
                expected_origin=expected_origin,
                correlation_id=corr_id,
                step_scope_payload=scope_payload,
            )
            if pre_err or dom_payload is None:
                res = {"ok": False, "status": (pre_err or "extract_failed").lower(), "observed": {}}
            else:
                raw_res = self.driver.exec_step(tab_id, dom_payload)
                validated = validate_extract_receipt(
                    declared_aliases=declared_aliases,
                    required_aliases=list(step.get("required_aliases") or []),
                    alias_to_target=alias_to_target,
                    response=raw_res,
                    expected_correlation_id=corr_id,
                )
                observation_dict = validated.observation.to_dict()
                res = {
                    "ok": validated.ok,
                    "status": "applied" if validated.ok else (validated.error_code or "extract_failed").lower(),
                    "observed": {
                        "extracted": validated.values_by_alias,
                        "missing": validated.missing,
                        "missingReasons": validated.missing_reasons,
                        "readings": {k: v.to_dict() for k, v in validated.readings.items()},
                    },
                }
        else:
            raise WorkbenchError(400, "WORKBENCH_SINGLE_STEP_UNSUPPORTED", f"不支持单步执行动作 {op}")

        elapsed_ms = int((time.monotonic() - t0) * 1000)
        ok_step = bool(res.get("ok"))
        status_str = str(res.get("status") or ("applied" if ok_step else "failed"))
        return {
            "run_id": f"step_{uuid.uuid4().hex[:10]}",
            "status": "completed" if ok_step else "failed",
            "execution_mode": "dry_run",
            "single_step_id": step["id"],
            "stop_reason": None if ok_step else status_str.upper(),
            "observed": res.get("observed") or {},
            **({"step_observation": observation_dict} if observation_dict else {}),
            "counters": {
                "pages_scanned": 0,
                "rows_seen": 1,
                "matched": 1 if ok_step else 0,
                "succeeded": 1 if ok_step else 0,
                "skipped_condition": 0,
                "skipped_already_done": 0,
                "failed": 0 if ok_step else 1,
                "uncertain": 0,
                "unknown_outcome": 0,
            },
            "llm_calls": 0,
            "duration_ms": elapsed_ms,
            "ledger_preview": [],
            "ledger_total": 0,
        }

    def _check_access(self) -> None:
        if self.cancel_event and self.cancel_event.is_set():
            raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "运行已取消")
        if self.reauthorize and not self.reauthorize():
            raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "权限已变化")

    def _autosave_step_id(
        self, actions: list[dict[str, Any]], namespace: str, origin: str, definition: str,
    ) -> str | None:
        """Allow an autosave field only when explicitly authorized as the sole write boundary."""
        autosave_ids: list[str] = []
        for idx, item in enumerate(actions):
            if item["op"] not in _FIELD_OPS:
                if item["op"] != "browser.wait_for":
                    return None
                continue
            rule = self.field_rules.get((namespace, origin, definition, item["id"]), {})
            effect = rule.get("effect")
            if effect == "local":
                if autosave_ids:
                    # Do not mix further edits after an autosave commit in the same row.
                    return None
                continue
            if effect == "autosave" and rule.get("autosaveAuthorized") is True:
                autosave_ids.append(item["id"])
                continue
            return None
        return autosave_ids[0] if len(autosave_ids) == 1 else None

    def _validate_action_bindings(
        self,
        actions: list[dict[str, Any]],
        loop_op: str,
        dataset_columns: dict[str, Any],
        inputs: dict[str, Any],
    ) -> None:
        for item in actions:
            op = item.get("op")
            if op not in {"browser.fill", "browser.select"}:
                continue
            key = "value_binding" if op == "browser.fill" else "option_binding"
            binding = item.get(key)
            if not isinstance(binding, dict):
                raise WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "缺少字段绑定配置")
            source = binding.get("source")
            if source == "input":
                ref = binding.get("ref")
                val = inputs.get(ref) if isinstance(ref, str) else None
                if val is None or (isinstance(val, str) and not val.strip()):
                    raise WorkbenchError(400, "WORKBENCH_INPUT_MISSING", "缺少必填运行输入参数")
            elif source == "row_field":
                ref = binding.get("ref")
                if loop_op != "dataset.for_each" or not isinstance(ref, str) or ref not in dataset_columns:
                    raise WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "数据列映射不完整")
            elif source == "constant":
                if binding.get("value") is None:
                    raise WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "缺少常量字段值")
            else:
                raise WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "字段输入来源不受支持")

    def _batch(
        self, document: dict[str, Any], namespace: str, tab_id: str, origin: str | None, context: dict[str, Any],
        *, dataset_binding: DatasetBindingSpec | dict[str, Any] | None = None,
    ) -> ApprovedBatch:
        """Build the exact approved set under the existing writer lock, without dispatching."""
        binding = self.application_binding or {}
        revision = document["revision"]
        definition = revision["flow_ref"]["definition_digest"]
        steps = revision["definition"]["steps"]
        contract = self.write_contracts.get((binding.get("owner"), binding.get("app_id"), origin, definition))
        if not origin or not contract or not contract.action or not binding.get("owner") or not binding.get("app_id"):
            raise WorkbenchError(403, "WORKBENCH_WRITE_CONFIRMATION_REQUIRED", "缺少可信业务验证配置")
        if len(steps) != 1 or steps[0]["op"] not in {"dataset.for_each", "table.for_each_row"}:
            raise WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "只支持单个可核对的写入循环")
        loop = steps[0]
        actions = loop["body"]
        autosave_step_id: str | None = None
        if actions and actions[-1]["op"] == "browser.click" and actions[-1].get("mutating") and all(
            item["op"] in _FIELD_OPS | {"browser.wait_for"} for item in actions[:-1]
        ):
            if any(
                self.field_rules.get((namespace, origin, definition, item["id"]), {}).get("effect") != "local"
                for item in actions if item["op"] in _FIELD_OPS
            ):
                raise WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "缺少字段副作用声明")
        else:
            autosave_step_id = self._autosave_step_id(actions, namespace, origin, definition)
            if not autosave_step_id:
                raise WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "需要唯一的提交动作")
        self._validate_action_bindings(
            actions, loop["op"], document["catalog"].get("dataset_columns") or {}, context["inputs"],
        )
        for item in actions:
            if item["op"] == "browser.select":
                rule = self.field_rules.get((namespace, origin, definition, item["id"]), {})
                if rule.get("optionBy", item["option_by"]) != item["option_by"]:
                    raise WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "选项匹配方式与字段规则冲突")
        if isinstance(self.driver, ElectronAutomationBridgeClient) and not self.driver.supports_field_receipts():
            raise WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "宿主缺少操作回执能力")
        identity = digest([binding["owner"], binding["app_id"]])
        rows = self._batch_rows(
            document, loop, tab_id, origin, context, dataset_binding=dataset_binding, purchase=contract.purchase,
        )
        if contract.purchase:
            contract.purchase.check_rows(rows, context)
            self._check_access()
            contract.purchase.check_capabilities()
            self._check_access()
            form = self.driver.exec_step(tab_id, {
                "op": "browser.click", "dryRun": True, "expectedOrigin": origin,
                "strategies": document["catalog"]["targets"][actions[-1]["target_ref"]]["strategies"],
                "purchase": contract.purchase.form,
            })
            if not form.get("ok") or form.get("status") != "dry_run_matched" or (
                form.get("observed") or {}
            ).get("dispatch") != "not_dispatched":
                raise WorkbenchError(409, "WORKBENCH_PURCHASE_UNVERIFIED", "Purchase form changed")
            if any(self.field_rules.get((namespace, origin, definition, step["id"])) != {
                "effect": "local", "purchase": contract.purchase.signature,
            } for step in actions[:-1]):
                raise WorkbenchError(409, "WORKBENCH_PURCHASE_UNVERIFIED", "Field rules changed")
        keys = {}
        for raw_key, data in rows.items():
            key = _hmac_row_key(namespace, raw_key)
            row_value_basis = (
                data.get("fields")
                if loop["op"] == "dataset.for_each"
                else {"cells": (data.get("raw") or {}).get("cells") or {}, "version": data.get("version")}
            )
            keys[key] = {
                "object": _hmac_row_key(identity, raw_key),
                "value": (contract.purchase.value_digest(data["fields"]) if contract.purchase
                          else digest([context["inputs"], row_value_basis or {}])),
            }
        prior, retry_grants = self._prior_confirmed(
            identity, namespace, contract, keys, exclude_run_id=context["resume"],
        )
        remaining = [key for key in keys if key not in prior]
        sample = context["mode"] == "sample_trial"
        approved = remaining[:context["limit"]] if sample else remaining
        if context["resume"]:
            saved = self.run_store.get_state(context["resume"])
            if saved.get("sample_limit") != context["limit"]:
                raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "原批次试跑范围已变化")
            previous = saved.get("write_manifest") or {}
            run_dir = self.run_store._resolve_run_dir(context["resume"])
            saved_ledger = RowLedger(run_dir / "ledger.jsonl", recover_dangling=False)
            if saved.get("ledger_seq", 0) > saved_ledger.seq:
                raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "原运行账本不完整")
            already_done_in_run: set[str] = set()
            consumed_in_run = {
                e["consumed_retry_grant_id"]
                for e in saved_ledger.entries
                if isinstance(e.get("consumed_retry_grant_id"), str) and e["consumed_retry_grant_id"]
            }
            for rk, rec in saved_ledger.latest_by_key.items():
                if rec.get("phase") == "dispatching" or rec.get("outcome") == "unknown_outcome":
                    raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "请先核对未决的业务结果")
                if rec.get("outcome") == "succeeded":
                    already_done_in_run.add(rk)
                elif rec.get("outcome") == "failed" and rec.get("error_code") == "HUMAN_RETRY_APPROVED":
                    gid = rec.get("retry_grant_id")
                    if isinstance(gid, str) and gid and gid not in consumed_in_run:
                        retry_grants[rk] = gid
            if contract.purchase and (previous.get("purchase") != contract.purchase.signature
                                      or previous.get("keys") != keys or previous.get("action") != contract.action):
                raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "Purchase rules changed")
            prev_approved = list(previous.get("approved") or [])
            remaining_in_run = [key for key in prev_approved if key not in already_done_in_run]
            if (saved.get("namespace") != namespace or saved.get("execution_mode") != context["mode"]
                or saved.get("dataset_id") != context["dataset"] or saved.get("params") != context["inputs"]
                or saved.get("tab_id") != tab_id or previous.get("source") != digest(list(rows.items()))
                or previous.get("definition") != definition or previous.get("origin") != origin
                or not set(remaining_in_run).issubset(set(remaining))):
                raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "原运行范围已变化")
            approved = remaining_in_run
        if len(approved) > int(loop.get("max_rows") or DEFAULT_MAX_ROWS):
            raise WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "超出允许的行数")
        manifest = {
            "identity": identity, "action": contract.action, "step_id": loop["id"], "keys": keys,
            "source": digest(list(rows.items())), "context": digest(context), "prior": prior, "approved": approved,
            "definition": definition, "origin": origin, "app_id": binding["app_id"],
            "retry_grants": {k: retry_grants[k] for k in approved if k in retry_grants},
            **({"autosave_step_id": autosave_step_id} if autosave_step_id else {}),
            **({"purchase": contract.purchase.signature} if contract.purchase else {}),
        }
        batch = ApprovedBatch(manifest, {_hmac_row_key(namespace, raw): data for raw, data in rows.items()}, contract)
        if context["resume"] and contract.purchase:
            for key in already_done_in_run:
                if self._verify(batch, key, "prior", saved_ledger.latest_by_key[key]["operation_id"]) != "confirmed":
                    raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "Purchase result changed")
        for key, operation_id in prior.items():
            if self._verify(batch, key, "prior", operation_id) != "confirmed":
                raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "历史写入与业务状态不一致")
        for key in approved:
            if self._verify(batch, key, "before") != "ready":
                raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "业务对象或目标状态未确认")
        return batch

    def _load_and_validate_dataset_rows(
        self,
        *,
        document: dict[str, Any],
        loop: dict[str, Any],
        namespace: str,
        dataset_id: str | None,
        dataset_binding: DatasetBindingSpec | dict[str, Any] | None,
        draft_id: str | None,
        require_dynamic_binding: bool,
    ) -> tuple[dict[str, dict[str, Any]], str, str, dict[str, str]]:
        """Validate dataset source, fixed-vs-dynamic binding, integrity, and lossless row keys (G5-08/14/18).

        Returns `(rows_by_raw_key, server_binding_digest, resolved_dataset_id, col_to_header_map)`.
        """
        catalog = document["catalog"]
        columns = catalog.get("dataset_columns") or {}
        pinned = str(loop.get("dataset_ref") or "").strip()
        binding_dict: dict[str, Any] | None = None
        if isinstance(dataset_binding, DatasetBindingSpec):
            binding_dict = dataset_binding.model_dump()
        elif isinstance(dataset_binding, dict):
            binding_dict = dict(dataset_binding)

        if pinned.startswith("ds_"):
            if binding_dict is not None:
                raise WorkbenchError(
                    409,
                    "WORKBENCH_DATASET_BINDING_MISMATCH",
                    "固定数据源流程不允许通过动态列绑定覆盖来源",
                )
            if dataset_id and dataset_id != pinned:
                raise WorkbenchError(
                    409,
                    "WORKBENCH_DATASET_BINDING_MISMATCH",
                    "固定数据源流程不允许在试跑或执行时替换数据集",
                )
            source = pinned
        else:
            source = str(dataset_id or "").strip()
            if not source or not source.startswith("ds_"):
                raise WorkbenchError(400, "WORKBENCH_DATASET_REQUIRED", "需要明确的数据源")
            if binding_dict is None and require_dynamic_binding:
                raise WorkbenchError(
                    409,
                    "WORKBENCH_DATASET_BINDING_REQUIRED",
                    "动态数据源须先在维护页确认列映射与业务键绑定后才能执行",
                )

        ds_store = self.dataset_store or AutomationDatasetStore(get_workspace_root_dir(), namespace)
        meta = ds_store.get_meta(source)
        headers = meta.get("headers") or []
        key_ref = loop.get("key_column_ref")
        if meta.get("truncated"):
            raise WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "数据已截断，仅支持预览，禁止进入执行")

        if binding_dict is not None:
            if binding_dict.get("dataset_id") != source:
                raise WorkbenchError(409, "WORKBENCH_DATASET_BINDING_MISMATCH", "动态绑定数据集标识与请求不一致")
            if draft_id and binding_dict.get("draft_id") != draft_id:
                raise WorkbenchError(409, "WORKBENCH_DATASET_BINDING_MISMATCH", "动态绑定流程版本已变化，请重新确认")
            meta_cols_digest = str(meta.get("columns_digest") or "")
            if not meta_cols_digest or binding_dict.get("columns_digest") != meta_cols_digest:
                raise WorkbenchError(409, "WORKBENCH_DATASET_BINDING_MISMATCH", "数据源列结构已变化，请重新确认列映射")
            meta_cols = meta.get("columns")
            if not isinstance(meta_cols, list) or len(meta_cols) != len(headers):
                raise WorkbenchError(409, "WORKBENCH_DATASET_INVALID", "数据源缺少列序号证据，请重新导入原文件")
            raw_key_idx = binding_dict.get("key_column_index")
            if isinstance(raw_key_idx, bool) or not isinstance(raw_key_idx, int) or not (1 <= raw_key_idx <= len(meta_cols)):
                raise WorkbenchError(409, "WORKBENCH_DATASET_BINDING_MISMATCH", "业务键列序号超出数据表范围")
            raw_col_indices = binding_dict.get("column_indices")
            if not isinstance(raw_col_indices, dict):
                raise WorkbenchError(409, "WORKBENCH_DATASET_BINDING_MISMATCH", "列序号映射格式无效")
            expected_col_keys = set(columns.keys())
            provided_col_keys = set(raw_col_indices.keys())
            if provided_col_keys != expected_col_keys:
                raise WorkbenchError(409, "WORKBENCH_DATASET_BINDING_MISMATCH", "列映射与流程定义字段不完整或包含未知字段")
            col_to_header: dict[str, str] = {}
            normalized_indices: list[tuple[str, int]] = []
            for col_id in sorted(expected_col_keys):
                c_idx = raw_col_indices[col_id]
                if isinstance(c_idx, bool) or not isinstance(c_idx, int) or not (1 <= c_idx <= len(meta_cols)):
                    raise WorkbenchError(409, "WORKBENCH_DATASET_BINDING_MISMATCH", f"字段 {col_id} 的列序号无效")
                col_entry = meta_cols[c_idx - 1]
                col_key = str((col_entry.get("storage_key") or col_entry.get("key") or "") if isinstance(col_entry, dict) else "")
                if not col_key or col_key not in headers:
                    raise WorkbenchError(409, "WORKBENCH_DATASET_INVALID", "数据源列结构异常")
                col_to_header[col_id] = col_key
                normalized_indices.append((col_id, c_idx))
            if key_ref and key_ref in raw_col_indices and raw_col_indices[key_ref] != raw_key_idx:
                raise WorkbenchError(409, "WORKBENCH_DATASET_BINDING_MISMATCH", "业务键列序号与字段映射冲突")
            key_entry = meta_cols[raw_key_idx - 1]
            key_header = str((key_entry.get("storage_key") or key_entry.get("key") or "") if isinstance(key_entry, dict) else "")
            server_binding_digest = digest([
                draft_id or "",
                source,
                meta_cols_digest,
                meta.get("rows_sha256") or "",
                normalized_indices,
                raw_key_idx,
            ])
        else:
            if key_ref not in columns or not all(
                isinstance(spec, dict) and spec.get("header") in headers for spec in columns.values()
            ):
                raise WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "数据截断或列映射不完整")
            col_to_header = {ref: str(spec["header"]) for ref, spec in columns.items()}
            key_header = col_to_header[key_ref]
            server_binding_digest = digest([
                draft_id or "",
                source,
                meta.get("columns_digest") or "",
                meta.get("rows_sha256") or "",
                sorted(col_to_header.items()),
                key_header,
            ])

        try:
            row_iter = list(ds_store.iter_rows(source))
        except WorkbenchError:
            raise
        except (OSError, ValueError, TypeError) as exc:
            raise WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "数据源内容已损坏") from exc

        required_refs = set()
        for action in _walk_steps(loop["body"]):
            binding = _field_binding(action)
            if binding and binding.get("source") == "row_field":
                required_refs.add(binding["ref"])
        rows: dict[str, dict[str, Any]] = {}
        for idx, row in row_iter:
            if not isinstance(row, dict) or idx > 20000 or set(row) != set(headers) or not all(
                isinstance(v, str) for v in row.values()
            ):
                raise WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "数据内容不完整")
            fields = {ref: row[hdr] for ref, hdr in col_to_header.items()}
            for ref in required_refs:
                _validate_field_input(fields.get(ref))
            key = row.get(key_header, "")
            if not key.strip() or key != key.strip() or key in rows:
                raise WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "业务键缺失或重复")
            rows[key] = {"fields": fields, "raw": row, "index": idx, "key": key}
        if not rows or len(rows) != meta.get("row_count"):
            raise WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "数据行数不一致")
        return rows, server_binding_digest, source, col_to_header

    def _validate_document_dataset_precondition(
        self,
        *,
        document: dict[str, Any],
        namespace: str,
        dataset_id: str | None,
        dataset_binding: DatasetBindingSpec | dict[str, Any] | None,
        draft_id: str | None,
    ) -> tuple[str | None, dict[str, dict[str, Any]] | None, str | None, dict[str, str] | None]:
        """Find any top-level `dataset.for_each` loop and validate its dataset source & binding up-front."""
        steps = document["revision"]["definition"].get("steps") or []
        ds_loops = [s for s in steps if isinstance(s, dict) and s.get("op") == "dataset.for_each"]
        if not ds_loops:
            if dataset_binding is not None:
                raise WorkbenchError(409, "WORKBENCH_DATASET_BINDING_MISMATCH", "非数据集流程不允许携带动态数据绑定")
            return None, None, dataset_id, None
        loop = ds_loops[0]
        rows, binding_digest, resolved_source, col_map = self._load_and_validate_dataset_rows(
            document=document,
            loop=loop,
            namespace=namespace,
            dataset_id=dataset_id,
            dataset_binding=dataset_binding,
            draft_id=draft_id,
            require_dynamic_binding=(draft_id is not None),
        )
        return binding_digest, rows, resolved_source, col_map

    def _batch_rows(
        self, document: dict[str, Any], loop: dict[str, Any], tab_id: str, origin: str, context: dict[str, Any],
        *, dataset_binding: DatasetBindingSpec | dict[str, Any] | None = None,
        purchase: PurchasePilot | None = None,
    ) -> dict[str, dict[str, Any]]:
        catalog = document["catalog"]
        rows = {}
        if loop["op"] == "dataset.for_each":
            if not self.dataset_store:
                raise WorkbenchError(400, "WORKBENCH_DATASET_REQUIRED", "需要明确的数据源")
            ds_rows, _, _, mapping = self._load_and_validate_dataset_rows(
                document=document,
                loop=loop,
                namespace=self.dataset_store.namespace,
                dataset_id=context["dataset"],
                dataset_binding=dataset_binding,
                draft_id=context.get("draft_id"),
                require_dynamic_binding=(context.get("draft_id") is not None),
            )
            if purchase and any(
                header != catalog["dataset_columns"][ref]["header"] for ref, header in mapping.items()
            ):
                raise WorkbenchError(409, "WORKBENCH_PURCHASE_UNVERIFIED", "Purchase column mapping changed")
            return ds_rows

        if context["dataset"] or (loop.get("pagination") or {}).get("mode", "current_page") != "current_page":
            raise WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "需要可一次核验的当前页清单")
        targets = catalog["targets"]
        refs = loop.get("key_column_refs") or []
        scan = self.driver.scan_table(tab_id, {
            "expectedOrigin": origin, "tableStrategies": targets[loop["table_ref"]]["strategies"],
            "rowStrategies": targets[loop["row_ref"]]["strategies"],
            "columns": {ref: catalog["columns"][ref] for ref in loop["column_refs"]}, "keyColumnRefs": refs,
        })
        if (not scan.get("ok") or scan.get("duplicateKeysDetected") or not scan.get("tableInstance") or not refs
                or scan.get("rowCount") != len(scan.get("rows") or []) or scan.get("truncated")):
            raise WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "无法确认表格范围")
        seen = set()
        for row in scan.get("rows") or []:
            key = row.get("rawKey")
            parts = [row["cells"].get(ref) for ref in refs]
            if not all(isinstance(p, str) and p.strip() and "|" not in p for p in parts) or (
                key != "|".join(parts) or key in seen or row.get("tableInstance") != scan["tableInstance"]
                or not row.get("recordVersion") or row.get("cellMissing")
            ):
                raise WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "表格业务键或版本不完整")
            seen.add(key)
            if loop.get("filter"):
                verdict = evaluate_condition(loop["filter"], cells=row["cells"], inputs=context["inputs"])
                if verdict == "unknown":
                    raise WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "筛选结果不确定")
                if verdict == "false":
                    continue
            rows[key] = {"key": key, "raw": row, "version": row["recordVersion"]}
        return rows

    def _prior_confirmed(
        self,
        identity: str,
        namespace: str,
        contract: WriteContract,
        keys: dict[str, dict[str, str]],
        *,
        exclude_run_id: str | None = None,
    ) -> tuple[dict[str, str], dict[str, str]]:
        by_object = {item["object"]: key for key, item in keys.items()}
        prior: dict[str, str] = {}
        retry_grants: dict[str, str] = {}
        consumed_grants: set[str] = set()
        pending_grants: list[tuple[str, str]] = []
        self.token_store.check_admissions(self.run_store.base_dir, identity=identity)
        paths = list(self.run_store.base_dir.glob("run_*/state.json"))
        if len(paths) > 2000:
            raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "历史超出可核对范围")
        # Pass 1: collect consumed retry grants across runs of the same identity.
        run_records: list[tuple[dict[str, Any], dict[str, Any], RowLedger]] = []
        for path in paths:
            if exclude_run_id and path.parent.name == exclude_run_id:
                continue
            state = self.run_store.get_state(path.parent.name)
            if state.get("execution_mode") not in {"execute", "sample_trial"}:
                continue
            manifest = state.get("write_manifest")
            if not manifest:
                if state.get("namespace") == namespace or state.get("identity") == identity:
                    # G5-17: Exclude ONLY proven strict-readonly executions with zero ledger dispatch evidence.
                    is_proven_readonly = (
                        state.get("admission_category") in ("strict_readonly", "manual_checkpoint")
                        and state.get("status") != "running"
                        and state.get("stop_reason") != "DIALOG_OUTCOME_UNKNOWN"
                    )
                    if is_proven_readonly:
                        ro_ledger_path = path.parent / "ledger.jsonl"
                        if not ro_ledger_path.is_file():
                            continue
                        ro_ledger = RowLedger(ro_ledger_path, recover_dangling=False)
                        if all(
                            r.get("phase") == "final" and r.get("readonly") is True and r.get("mutated") is False
                            for r in ro_ledger.entries
                        ):
                            continue
                    raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "旧运行缺少可核对清单")
                continue
            if manifest["identity"] != identity:
                continue
            ledger = RowLedger(path.parent / "ledger.jsonl", recover_dangling=False)
            if state.get("ledger_seq", 0) > ledger.seq:
                raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "历史账本不完整")
            for entry in ledger.entries:
                cid = entry.get("consumed_retry_grant_id")
                if isinstance(cid, str) and cid:
                    consumed_grants.add(cid)
            run_records.append((state, manifest, ledger))

        # Pass 2: validate history integrity and build prior_confirmed & unconsumed retry grants.
        for _state, manifest, ledger in run_records:
            for old_key, record in ledger.latest_by_key.items():
                if record.get("step_id") != manifest["step_id"] or old_key not in manifest["approved"]:
                    raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "账本归属不明")
                old = manifest["keys"][old_key]
                outcome = record.get("outcome")
                if record.get("phase") == "dispatching" or outcome == "unknown_outcome":
                    raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "请先核对未决的业务结果")
                if (old["object"] in by_object and contract.purchase
                        and manifest.get("purchase") != contract.purchase.signature):
                    raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "Purchase rules changed")
                if outcome == "failed" and record.get("error_code") == "HUMAN_RETRY_APPROVED":
                    key = by_object.get(old["object"])
                    gid = record.get("retry_grant_id")
                    if key and isinstance(gid, str) and gid and gid not in consumed_grants:
                        pending_grants.append((key, gid))
                    continue
                if (contract.purchase and outcome == "failed" and record.get("mutated") is False
                        and record.get("error_code") == "WORKBENCH_PURCHASE_NOT_SUBMITTED"):
                    continue
                if outcome == "failed" and record.get("error_code") == "BUSINESS_REJECTED" and record.get("proof"):
                    # Proven business rejection had no side effect; do not count as confirmed.
                    continue
                if outcome != "succeeded" or not record.get("operation_id") or not record.get("proof"):
                    raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "请先核对未决的业务结果")
                key = by_object.get(old["object"])
                if not key:
                    continue
                if key in prior or old["value"] != keys[key]["value"] or manifest["action"] != contract.action:
                    raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "业务键已有不同写入记录")
                prior[key] = record["operation_id"]
        for key, gid in pending_grants:
            if key not in prior and key not in retry_grants:
                retry_grants[key] = gid
        return prior, retry_grants

    def _verify(
        self, batch: ApprovedBatch, key: str, phase: str, operation_id: str = "", evidence_ref: str = "",
    ) -> str:
        manifest = batch.manifest
        request = {
            "phase": phase, "operation_id": operation_id, "key": key, "action": manifest["action"],
            "identity": manifest["identity"], "origin": manifest["origin"], "app_id": manifest["app_id"],
            "definition": manifest["definition"], "value": manifest["keys"][key]["value"],
            "evidence_ref": evidence_ref,
        }
        self._check_access()
        try:
            result = batch.contract.verify({**request, "row": batch.rows.get(key)})
            self._check_access()
            if not all(result.get(name) == value for name, value in request.items()):
                return "unknown"
            if not isinstance(result.get("proof"), str) or not result["proof"].strip() or not result.get("version"):
                return "unknown"
            status = result.get("status")
            if status in {"ready", "confirmed", "rejected"}:
                if phase == "before":
                    batch.manifest.setdefault("versions", {})[key] = digest(result["version"])
                elif phase == "after" and status in {"confirmed", "rejected"}:
                    batch.rows[key]["proof"] = digest([result["proof"], result["version"]])
                return status
        except Exception:
            return "unknown"
        return "unknown"

    def _recover_purchase_checkpoint(
        self, run_id: str, namespace: str, saved: dict[str, Any], ledger: RowLedger,
    ) -> RowLedger:
        """Reconcile an interrupted purchase under the writer and run locks, without claiming the page."""
        binding = self.application_binding or {}
        plan = saved["write_manifest"]
        contract = self.write_contracts.get((
            binding.get("owner"), binding.get("app_id"), saved.get("expected_origin"), saved.get("definition_digest"),
        ))
        if (saved.get("namespace") != namespace or not contract or not contract.purchase
                or plan["purchase"] != contract.purchase.signature or saved.get("draft_id") != contract.purchase.draft_id
                or plan["definition"] != saved.get("definition_digest") or plan["origin"] != saved.get("expected_origin")
                or plan["identity"] != digest([binding.get("owner"), binding.get("app_id")])
                or saved.get("ledger_seq", 0) > ledger.seq or ledger.has_unterminated_final_record
                or any(v.get("row_key_hash") not in plan["approved"] or v.get("step_id") != plan["step_id"]
                       for v in ledger.entries)):
            raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "Purchase checkpoint changed")
        self._check_access()
        recovered = RowLedger(ledger.path, recover_dangling=True)
        saved.update(status="paused", ledger_seq=recovered.seq, stop_reason="WORKBENCH_PURCHASE_RESUME")
        saved["counters"] = build_run_receipt(run_id, saved, recovered)["counters"]
        self.run_store.save_state(run_id, saved)
        return recovered

    def _validate_resume_preconditions(
        self,
        *,
        resume_run_id: str,
        document: dict[str, Any],
        namespace: str,
        tab_id: str,
        expected_origin: str | None,
        execution_mode: str,
        inputs: dict[str, Any],
        dataset_id: str | None,
        draft_id: str | None,
        binding_digest: str | None,
        checkpoint_id: str | None,
    ) -> dict[str, Any]:
        """Validate resume eligibility, scope, version, and BOTH JSONL files BEFORE consuming any token (G2-14..17/G2-27)."""
        saved = self.run_store.get_state(resume_run_id)
        if saved.get("namespace") != namespace:
            raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "无法跨账号或应用续跑")

        status = str(saved.get("status") or "")
        plan = saved.get("write_manifest") or {}
        interrupted = status == "running" and bool(plan.get("purchase")) and execution_mode in ("execute", "sample_trial")
        if saved.get("admission_category") == "manual_checkpoint" and status != "waiting_human":
            raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "人工检查点已结束")
        if status == "waiting_heal":
            raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "当前存在待确认的局部定位建议，请先确认或拒绝后再续跑")
        if status == "waiting_human":
            if not checkpoint_id or saved.get("pending_pause_step_id") != checkpoint_id:
                raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "当前运行处于人工暂停状态，请先完成人工步骤并明确续跑")
        elif checkpoint_id:
            raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "人工检查点已变化，请刷新运行详情")
        elif status != "paused" and not interrupted:
            raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", f"当前运行状态（{status or 'unknown'}）不支持直接续跑")

        def_digest = document["revision"]["flow_ref"]["definition_digest"]
        rev_num = int(document["revision"]["flow_ref"]["revision"])
        if saved.get("tab_id") != tab_id or (saved.get("expected_origin") or None) != (expected_origin or None):
            raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "原页签或来源发生变化，请重新预检")
        if saved.get("execution_mode") != execution_mode:
            raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "续跑的执行模式与原运行不一致，请重新预检确认后启动")
        if saved.get("definition_digest") != def_digest:
            raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "流程定义已修改，无法沿用旧运行续跑，请重新试跑或放量")
        if saved.get("revision") != rev_num:
            raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "流程修订版本不一致，无法沿用旧运行续跑，请重新预检")
        if saved.get("draft_id") != draft_id:
            raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "草稿内容版本不一致，无法沿用旧运行续跑")
        if (saved.get("params") or {}) != (inputs or {}):
            raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "续跑输入参数与原运行不一致，禁止混合续跑")
        if saved.get("inputs_digest") != digest(inputs or {}):
            raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "续跑输入摘要与原运行不一致，禁止混合续跑")
        if (saved.get("dataset_id") or None) != (dataset_id or None):
            raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "续跑数据源与原运行不一致")
        if (saved.get("binding_digest") or None) != (binding_digest or None):
            raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "续跑数据列绑定与原运行不一致")

        run_dir = self.run_store._resolve_run_dir(resume_run_id)
        saved_ledger = RowLedger(run_dir / "ledger.jsonl", recover_dangling=False)
        if saved_ledger.has_unterminated_final_record:
            raise JsonlIntegrityError(
                "原运行账本末条记录缺少终止换行符，暂停续跑以避免记录拼接，已保留原件",
                file_kind="ledger",
                reason="missing_trailing_lf",
                line=saved_ledger.physical_lines,
                verified_count=len(saved_ledger.entries),
                byte_offset=saved_ledger.byte_length,
            )
        if saved.get("ledger_seq", 0) > saved_ledger.seq:
            raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "原运行账本不完整，状态检查点领先于账本")
        if interrupted:
            saved_ledger = self._recover_purchase_checkpoint(resume_run_id, namespace, saved, saved_ledger)
        dialog_pending = saved.get("stop_reason") == "DIALOG_OUTCOME_UNKNOWN"
        for rec in saved_ledger.latest_by_key.values():
            if rec.get("phase") == "dispatching" or rec.get("outcome") == "unknown_outcome":
                raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "请先核对未决的业务结果")
        if dialog_pending and not saved_ledger.latest_by_key:
            raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "请先核对未决的业务结果")

        ext_path = run_dir / "extracted.jsonl"
        _, _, ext_deduped = read_extracted_jsonl_strict(ext_path, require_trailing_lf=True)
        saved_ext_count = int((saved.get("counters") or {}).get("extracted") or 0)
        if saved_ext_count > len(ext_deduped):
            raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "原运行抽取记录不完整，状态检查点领先于抽取文件")
        return saved

    def _resume_binding(
        self, run_id: str | None, namespace: str, draft_id: str | None, dataset_id: str | None,
        binding: DatasetBindingSpec | dict[str, Any] | None,
    ) -> tuple[str | None, DatasetBindingSpec | dict[str, Any] | None]:
        """Reuse only the original column mapping when a reopened batch has no local upload."""
        if not run_id or dataset_id is not None or binding is not None:
            return dataset_id, binding
        try:
            state = self.run_store.get_state(run_id)
            if state.get("namespace") != namespace or state.get("draft_id") != draft_id:
                raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "无法跨流程恢复数据绑定")
            saved = state.get("runtime_binding")
            if saved is not None:
                return state["dataset_id"], DatasetBindingSpec.model_validate(saved)
        except (FileNotFoundError, KeyError, ValueError) as exc:
            raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "原批次数据绑定不可用") from exc
        return dataset_id, binding

    def _validate_experience_run(
        self, experience: dict, inputs: dict | None, execution_mode: str, expected_origin: str | None,
        draft_id: str | None, resume_run_id: str | None, checkpoint_id: str | None, dataset_id: str | None,
        dataset_binding: DatasetBindingSpec | dict | None,
    ) -> None:
        if (not draft_id or not self.reauthorize or not self.application_binding
                or expected_origin != experience["origin"] or execution_mode not in ("dry_run", "execute")
                or resume_run_id or dataset_id or dataset_binding or checkpoint_id):
            raise WorkbenchError(409, "WORKBENCH_EXPERIENCE_CHANGED", "Invalid experience scope")
        validate_inputs(experience, inputs or {})

    def preflight(
        self, *, document: dict[str, Any], namespace: str, tab_id: str, expected_origin: str | None,
        inputs: dict[str, Any] | None = None, execution_mode: str = "execute", sample_limit: int = 3,
        dataset_id: str | None = None, dataset_binding: DatasetBindingSpec | dict[str, Any] | None = None,
        resume_run_id: str | None = None, checkpoint_id: str | None = None,
        draft_id: str | None = None,
    ) -> dict[str, Any]:
        validate_automation_admission(document, namespace)
        _validate_runtime_fields(document["revision"]["definition"]["steps"], inputs or {})
        experience = projection(document)
        if experience:
            self._validate_experience_run(
                experience, inputs, execution_mode, expected_origin, draft_id, resume_run_id,
                checkpoint_id, dataset_id, dataset_binding,
            )
        dataset_id, dataset_binding = self._resume_binding(
            resume_run_id, namespace, draft_id, dataset_id, dataset_binding,
        )
        binding_digest, _, resolved_dataset_id, _ = self._validate_document_dataset_precondition(
            document=document,
            namespace=namespace,
            dataset_id=dataset_id,
            dataset_binding=dataset_binding,
            draft_id=draft_id,
        )
        category = automation_admission(document["revision"]["definition"]["steps"])
        if category == "guarded_paging":
            raise WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "请先预演首页并确认翻页范围")
        if checkpoint_id and (not resume_run_id or category != "manual_checkpoint"):
            raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "人工检查点不匹配")
        if category != "write_or_interactive":
            self._check_access()
            if resume_run_id:
                self._validate_resume_preconditions(
                    resume_run_id=resume_run_id, document=document, namespace=namespace, tab_id=tab_id,
                    expected_origin=expected_origin, execution_mode=execution_mode, inputs=inputs or {},
                    dataset_id=resolved_dataset_id, draft_id=draft_id, binding_digest=binding_digest,
                    checkpoint_id=checkpoint_id,
                )
            return {"admission_category": category, "execution_mode": execution_mode}
        context = self._context(
            document, inputs or {}, execution_mode, sample_limit, resolved_dataset_id,
            resume_run_id, checkpoint_id, draft_id=draft_id, binding_digest=binding_digest,
        )
        rev_num = int(document["revision"]["flow_ref"]["revision"])
        use_rev_evidence = draft_id is not None or dataset_binding is not None

        def validate_checkpoint() -> None:
            self._check_access()
            if resume_run_id:
                self._validate_resume_preconditions(
                    resume_run_id=resume_run_id,
                    document=document,
                    namespace=namespace,
                    tab_id=tab_id,
                    expected_origin=expected_origin,
                    execution_mode=execution_mode,
                    inputs=inputs or {},
                    dataset_id=resolved_dataset_id,
                    draft_id=draft_id,
                    binding_digest=binding_digest,
                    checkpoint_id=checkpoint_id,
                )
        with self._claim_target(
            namespace, resume_run_id or f"run_{uuid.uuid4().hex[:12]}", tab_id, expected_origin,
            before_claim=validate_checkpoint,
        ):
            self._check_access()
            batch = self._batch(document, namespace, tab_id, expected_origin, context, dataset_binding=dataset_binding)
            plan = batch.manifest
            issued = self.token_store.issue(
                definition_digest=plan["definition"], inputs=context, tab_id=tab_id, expected_origin=expected_origin,
                risk_tier="write_batch", evidence_store=self.evidence_store, manifest_digest=digest(plan),
                identity=plan["identity"],
                draft_id=draft_id if use_rev_evidence else None,
                revision=rev_num if use_rev_evidence else None,
                binding_digest=binding_digest if use_rev_evidence else None,
            )
            return {
                **issued,
                "execution_mode": execution_mode,
                "total": len(plan["keys"]),
                "prior_confirmed": len(plan["prior"]),
                "approved_keys": list(plan["approved"]),
                **({"binding_digest": binding_digest} if binding_digest else {}),
            }

    def _context(
        self, document: dict[str, Any], inputs: dict[str, Any], mode: str, limit: int, dataset: str | None,
        resume: str | None, human: str | None, *, draft_id: str | None = None, binding_digest: str | None = None,
    ) -> dict[str, Any]:
        if not self.token_store or mode not in {"execute", "sample_trial"} or not 1 <= limit <= 50:
            raise WorkbenchError(403, "WORKBENCH_WRITE_CONFIRMATION_REQUIRED", "请先预检确认")
        flow_ref = document["revision"]["flow_ref"]
        ctx: dict[str, Any] = {
            "binding": self.application_binding,
            "task": flow_ref["task_id"],
            "inputs": inputs,
            "mode": mode,
            "limit": limit,
            "dataset": dataset,
            "resume": resume,
            "human": human,
        }
        if draft_id is not None:
            ctx["draft_id"] = draft_id
            ctx["revision"] = int(flow_ref["revision"])
        if binding_digest is not None:
            ctx["binding_digest"] = binding_digest
        return ctx

    def execute(
        self,
        *,
        document: dict[str, Any],
        namespace: str,
        tab_id: str,
        execution_mode: Literal["dry_run", "sample_trial", "execute"] = "dry_run",
        sample_limit: int = 3,
        inputs: dict[str, Any] | None = None,
        expected_origin: str | None = None,
        resume_run_id: str | None = None,
        confirmation_token: str | None = None,
        request_id: str | None = None,
        checkpoint_id: str | None = None,
        dataset_id: str | None = None,
        dataset_binding: DatasetBindingSpec | dict[str, Any] | None = None,
        draft_id: str | None = None,
        preview_run_id: str | None = None,
        confirm_page_turns: bool = False,
    ) -> dict[str, Any]:
        validate_automation_admission(document, namespace)
        run_id = resume_run_id or f"run_{uuid.uuid4().hex[:12]}"
        dry = execution_mode == "dry_run"
        steps = document["revision"]["definition"]["steps"]
        admission_category = automation_admission(steps)
        if admission_category == "manual_checkpoint" and not dry:
            self._check_access()
        if checkpoint_id and (not resume_run_id or admission_category != "manual_checkpoint"):
            raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "人工检查点不匹配")
        readonly_flow = admission_category == "strict_readonly"
        experience = projection(document)
        if experience:
            self._validate_experience_run(
                experience, inputs, execution_mode, expected_origin, draft_id, resume_run_id,
                checkpoint_id, dataset_id, dataset_binding,
            )
            if dry:
                if not self.begin_regression or not self.regression_version:
                    raise WorkbenchError(409, "WORKBENCH_EXPERIENCE_CHANGED", "Missing regression binding")
                self.begin_regression(run_id)
        page = parameterized_page(steps)
        preview = None
        paging = bool(page and is_paged_read(page))
        if self.order_source and not paging:
            raise WorkbenchError(409, "ORDER_CHECK_MAPPING", "Invalid source scope")
        if confirm_page_turns is not (paging and not dry) or (paging and (
            not self.reauthorize or not self.application_binding or self.application_binding.get("mode") != "guided_auto"
            or admission_category != "guarded_paging"
        )):
            raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "请在协同模式下核对翻页范围并确认")
        contract = None
        if page:
            _validate_runtime_fields(steps, inputs or {})
            if paging:
                contract = page_contract(
                    page, inputs or {}, self.order_source and self.order_source["run_id"],
                    document["catalog"]["columns"],
                )
            if (
                not expected_origin or not draft_id or resume_run_id or checkpoint_id or dataset_id
                or dataset_binding or confirmation_token or execution_mode == "sample_trial"
                or dry == bool(preview_run_id)
            ):
                raise WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "请先预演当前页，再确认读取")
            if preview_run_id:
                try:
                    preview = self.run_store.get_state(preview_run_id)
                except (FileNotFoundError, ValueError) as exc:
                    raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "预演范围已变化，请重新预演") from exc
                ref = document["revision"]["flow_ref"]
                if (
                    preview.get("status") != "completed" or preview.get("execution_mode") != "dry_run"
                    or preview.get("page_read") is not True or not preview.get("read_page")
                    or preview.get("namespace") != namespace or preview.get("draft_id") != draft_id
                    or preview.get("revision") != ref["revision"] or preview.get("definition_digest") != ref["definition_digest"]
                    or preview.get("tab_id") != tab_id or preview.get("expected_origin") != expected_origin
                    or preview.get("inputs_digest") != digest(inputs or {})
                    or preview.get("read_binding") != digest(self.application_binding)
                    or preview.get("order_source") != self.order_source
                    or not preview.get("page_digest") or not preview.get("output_digest")
                ):
                    raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "预演范围已变化，请重新预演")
        elif preview_run_id:
            raise WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "预演与流程类型不符")
        if not dry and admission_category == "controlled_export" and (
            not expected_origin or self.export_session_dir is None
            or not set(collect_all_controlled_export_step_ids(steps)).issubset(self.authorized_export_steps)
        ):
            raise WorkbenchError(403, "EXPORT_NOT_AUTHORIZED", "该导出入口未获服务端授权，禁止触发受控下载")
        requires_write_admission = not dry and admission_category == "write_or_interactive"
        if not requires_write_admission and not page:
            _validate_runtime_fields(steps, inputs or {})
        binding_digest: str | None = None
        prevalidated_rows: dict[str, dict[str, Any]] | None = None
        resolved_dataset_id: str | None = dataset_id
        batch = None
        if requires_write_admission:
            if not confirmation_token or not request_id:
                raise WorkbenchError(403, "WORKBENCH_WRITE_CONFIRMATION_REQUIRED", "请确认本次写入范围")
            # Replay uses the original wire identity. New writes still validate the entire live dataset.
            raw_binding = dataset_binding.model_dump() if isinstance(dataset_binding, DatasetBindingSpec) else dataset_binding
            request_digest = digest([
                namespace, self.application_binding, document["revision"]["flow_ref"], draft_id,
                inputs or {}, tab_id, expected_origin, execution_mode, sample_limit, dataset_id,
                raw_binding, resume_run_id, checkpoint_id,
            ])
            self._check_access()
            if not self.token_store:
                raise WorkbenchError(403, "WORKBENCH_WRITE_CONFIRMATION_REQUIRED", "请先预检确认")
            replay, original = self.token_store.consume(
                confirmation_token, definition_digest=document["revision"]["flow_ref"]["definition_digest"],
                inputs={}, tab_id=tab_id, expected_origin=expected_origin, request_id=request_id, run_id=run_id,
                request_digest=request_digest, replay_only=True, lookup_only=True,
            )
            if replay:
                return self._replay(original, namespace)
            _validate_runtime_fields(steps, inputs or {})
            dataset_id, dataset_binding = self._resume_binding(
                resume_run_id, namespace, draft_id, dataset_id, dataset_binding,
            )
            binding_digest, prevalidated_rows, resolved_dataset_id, _ = self._validate_document_dataset_precondition(
                document=document, namespace=namespace, dataset_id=dataset_id,
                dataset_binding=dataset_binding, draft_id=draft_id,
            )
            context = self._context(
                document, inputs or {}, execution_mode, sample_limit, resolved_dataset_id,
                resume_run_id, checkpoint_id, draft_id=draft_id, binding_digest=binding_digest,
            )
            ticket = {
                "definition_digest": document["revision"]["flow_ref"]["definition_digest"], "inputs": context,
                "tab_id": tab_id, "expected_origin": expected_origin, "request_id": request_id, "run_id": run_id,
                "request_digest": request_digest,
            }
            self._check_access()
            replay, original = self.token_store.consume(confirmation_token, **ticket, replay_only=True)
            if replay:
                return self._replay(original, namespace)
        else:
            binding_digest, prevalidated_rows, resolved_dataset_id, _ = (
                self._validate_document_dataset_precondition(
                    document=document,
                    namespace=namespace,
                    dataset_id=dataset_id,
                    dataset_binding=dataset_binding,
                    draft_id=draft_id,
                )
            )
        with self._claim_target(namespace, run_id, tab_id, expected_origin, readonly=(dry or readonly_flow)):
            self._check_access()
            if paging and preview_run_id:
                # Consume once across workers, including after a lost navigation reply.
                marker = self.run_store._resolve_run_dir(preview_run_id) / "page-turn.claim"
                try:
                    with marker.open("x", encoding="ascii") as claim:
                        claim.write(run_id)
                        claim.flush()
                        os.fsync(claim.fileno())
                except FileExistsError as exc:
                    raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "翻页预演已使用，请重新预演") from exc
            if requires_write_admission:
                replay, original = self.token_store.consume(confirmation_token, **ticket, replay_only=True)
                if replay:
                    return self._replay(original, namespace, locked=original == run_id)
                if resume_run_id:
                    self._validate_resume_preconditions(
                        resume_run_id=resume_run_id,
                        document=document,
                        namespace=namespace,
                        tab_id=tab_id,
                        expected_origin=expected_origin,
                        execution_mode=execution_mode,
                        inputs=inputs or {},
                        dataset_id=resolved_dataset_id,
                        draft_id=draft_id,
                        binding_digest=binding_digest,
                        checkpoint_id=checkpoint_id,
                    )
                batch = self._batch(document, namespace, tab_id, expected_origin, context, dataset_binding=dataset_binding)
                self._check_access()
                replay, original = self.token_store.consume(
                    confirmation_token, **ticket, manifest_digest=digest(batch.manifest),
                )
                if replay:
                    return self._replay(original, namespace, locked=original == run_id)
            elif resume_run_id:
                self._check_access()
                self._validate_resume_preconditions(
                    resume_run_id=resume_run_id,
                    document=document,
                    namespace=namespace,
                    tab_id=tab_id,
                    expected_origin=expected_origin,
                    execution_mode=execution_mode,
                    inputs=inputs or {},
                    dataset_id=resolved_dataset_id,
                    draft_id=draft_id,
                    binding_digest=binding_digest,
                    checkpoint_id=checkpoint_id,
                )
            return self._execute_locked(
                batch=batch,
                run_id=run_id,
                document=document,
                namespace=namespace,
                tab_id=tab_id,
                execution_mode=execution_mode,
                sample_limit=sample_limit,
                inputs=inputs,
                expected_origin=expected_origin,
                resume_run_id=resume_run_id,
                checkpoint_id=checkpoint_id,
                dataset_id=resolved_dataset_id,
                draft_id=draft_id,
                admission_category=admission_category,
                binding_digest=binding_digest,
                runtime_binding=dataset_binding,
                use_binding_evidence=(draft_id is not None or dataset_binding is not None),
                prevalidated_rows=prevalidated_rows,
                page_preview=preview,
                contract=contract,
            )

    def _replay(self, run_id: str, namespace: str, *, locked: bool = False) -> dict[str, Any]:
        try:
            state = self.run_store.get_state(run_id)
            plan = state.get("write_manifest") or {}
            if plan.get("purchase"):
                binding = self.application_binding or {}
                contract = self.write_contracts.get((
                    binding.get("owner"), binding.get("app_id"), plan["origin"], plan["definition"],
                ))
                if not contract or not contract.purchase or plan["purchase"] != contract.purchase.signature:
                    raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "Purchase authorization changed")
                self._check_access()
            if state.get("status") == "running" and plan.get("purchase"):
                if not locked:
                    identity = json.dumps([binding.get("owner"), binding.get("app_id")])
                    with self.run_store.claim_workbench_writer(identity), self.run_store.claim_workbench_execution(run_id):
                        return self._replay(run_id, namespace, locked=True)
                path = self.run_store._resolve_run_dir(run_id) / "ledger.jsonl"
                self._recover_purchase_checkpoint(run_id, namespace, state, RowLedger(path, recover_dangling=False))
            return {**self.snapshot_result(run_id, namespace), "replayed": True}
        except WorkbenchError as exc:
            if exc.code != "RUN_NOT_FOUND":
                raise
            return {"run_id": run_id, "replayed": True, "status": "paused", "stop_reason": "ADMISSION_UNKNOWN",
                    "counters": {}, "ledger_preview": [], "ledger_total": 0, "llm_calls": 0}

    def _execute_locked(
        self,
        *,
        batch: ApprovedBatch | None = None,
        run_id: str,
        document: dict[str, Any],
        namespace: str,
        tab_id: str,
        execution_mode: Literal["dry_run", "sample_trial", "execute"] = "dry_run",
        sample_limit: int = 3,
        inputs: dict[str, Any] | None = None,
        expected_origin: str | None = None,
        resume_run_id: str | None = None,
        checkpoint_id: str | None = None,
        dataset_id: str | None = None,
        draft_id: str | None = None,
        admission_category: str = "write_or_interactive",
        binding_digest: str | None = None,
        runtime_binding: DatasetBindingSpec | dict[str, Any] | None = None,
        use_binding_evidence: bool = False,
        prevalidated_rows: dict[str, dict[str, Any]] | None = None,
        page_preview: dict[str, Any] | None = None,
        contract: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        body = document["revision"]["definition"]
        catalog = document["catalog"]
        targets = catalog.get("targets") or {}
        columns = catalog.get("columns") or {}
        dataset_columns = catalog.get("dataset_columns") or {}
        extract_labels = catalog.get("extract_labels") or {}
        extract_step_labels = catalog.get("extract_step_labels") or {}
        policy = body.get("policy") or {}
        run_inputs = dict(inputs or {})
        dry_run = execution_mode == "dry_run"
        read_page = parameterized_page(body["steps"])
        paging = bool(read_page and is_paged_read(read_page))
        experience = projection(document)
        probe = bool(draft_id and expected_origin and self.application_binding and selectors(document))
        use_mask = bool(policy.get("enable_execution_mask", True)) and not dry_run and not read_page and not experience
        def_digest = document["revision"]["flow_ref"]["definition_digest"]
        raw_max_heals = policy.get("max_heals_per_run")
        max_heals = 3 if raw_max_heals is None else max(0, int(raw_max_heals))

        if resume_run_id:
            state = self.run_store.get_state(run_id)
            if state.get("namespace") != namespace:
                raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "无法跨账号或应用续跑")
            if state.get("tab_id") != tab_id or (state.get("expected_origin") or None) != (expected_origin or None):
                raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "原页签或来源发生变化，请重新预检")
            if state.get("execution_mode") != execution_mode:
                raise WorkbenchError(
                    409,
                    "WORKBENCH_RESUME_MISMATCH",
                    "续跑的执行模式与原运行不一致，请重新预检确认后启动",
                )
            if state.get("definition_digest") and state.get("definition_digest") != def_digest:
                raise WorkbenchError(
                    409,
                    "WORKBENCH_RESUME_MISMATCH",
                    "流程定义已修改，无法沿用旧运行续跑，请重新试跑或放量",
                )
            rev_num = int(document["revision"]["flow_ref"]["revision"])
            if state.get("revision") is not None and int(state["revision"]) != rev_num:
                raise WorkbenchError(
                    409,
                    "WORKBENCH_RESUME_MISMATCH",
                    "流程修订版本不一致，无法沿用旧运行续跑，请重新预检",
                )
            if draft_id is not None and state.get("draft_id") and state.get("draft_id") != draft_id:
                raise WorkbenchError(
                    409,
                    "WORKBENCH_RESUME_MISMATCH",
                    "草稿内容版本不一致，无法沿用旧运行续跑",
                )
        else:
            binding_meta = self.application_binding or {}
            identity_hash = (
                digest([binding_meta["owner"], binding_meta["app_id"]])
                if binding_meta.get("owner") and binding_meta.get("app_id")
                else None
            )
            state = self.run_store.create_run(
                skill_slug=document["revision"]["flow_ref"]["task_id"],
                params={} if read_page or experience else run_inputs,
                trigger=execution_mode,
                run_id=run_id,
                execution_context={
                    "run_kind": "workbench_automation",
                    "admission_category": admission_category,
                    "namespace": namespace,
                    **({"identity": identity_hash} if identity_hash else {}),
                    "execution_mode": execution_mode,
                    "tab_id": tab_id,
                    "expected_origin": expected_origin,
                    "definition_digest": def_digest,
                    "revision": int(document["revision"]["flow_ref"]["revision"]),
                    **({"draft_id": draft_id} if draft_id else {}),
                    **({"binding_digest": binding_digest} if binding_digest else {}),
                    "inputs_digest": digest(run_inputs),
                    **({"page_read": True} if read_page else {}),
                    **({"order_source": self.order_source} if self.order_source else {}),
                    "sample_limit": sample_limit,
                    "completed_pause_steps": [],
                    "human_instruction": None,
                },
            )

        completed_pause_steps: set[str] = set(state.get("completed_pause_steps") or [])
        if admission_category == "manual_checkpoint" and not dry_run:
            context_key = self.driver.current_context_key()
            if resume_run_id and state.get("checkpoint_context") != context_key:
                raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "业务页面或组织已变化，请重新核对")
            state["checkpoint_context"] = context_key
        if checkpoint_id:
            completed_pause_steps.add(checkpoint_id)
            state["pending_pause_step_id"] = None
            state["human_instruction"] = None

        run_dir = self.run_store._resolve_run_dir(run_id)
        ledger = RowLedger(run_dir / "ledger.jsonl", recover_dangling=True)
        has_fields = _has_fields(body["steps"])
        dialog_pending = state.get("stop_reason") == "DIALOG_OUTCOME_UNKNOWN"
        unresolved = any(row.get("outcome") == "unknown_outcome" for row in ledger.latest_by_key.values())
        if resume_run_id and (unresolved or (dialog_pending and not ledger.latest_by_key)):
            raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "请先核对未决的业务结果")
        extracted_path = run_dir / "extracted.jsonl"
        _, extracted_by_output_id, ext_deduped = read_extracted_jsonl_strict(
            extracted_path,
            require_trailing_lf=bool(resume_run_id),
        )
        existing_extracted = len(ext_deduped)
        counters = {
            "pages_scanned": 0,
            "rows_seen": 0,
            "matched": 0,
            "succeeded": 0,
            "skipped_condition": 0,
            "skipped_already_done": 0,
            "failed": 0,
            "uncertain": 0,
            "unknown_outcome": 0,
            "extracted": existing_extracted,
            "downloaded": 0,
        }
        for rec in ledger.latest_by_key.values():
            if rec.get("outcome") == "unknown_outcome":
                counters["unknown_outcome"] += 1

        healed_targets: dict[str, list[dict[str, Any]]] = dict(state.get("healed_targets") or {})
        heal_count = int(state.get("heal_count") or 0)
        if dataset_id:
            state["dataset_id"] = dataset_id
        effective_dataset_id = dataset_id or state.get("dataset_id")

        pending_approved: set[str] | None = None
        retry_grants_map: dict[str, str] = {}
        autosave_step_id: str | None = None
        if batch:
            autosave_step_id = batch.manifest.get("autosave_step_id")
            retry_grants_map = dict(batch.manifest.get("retry_grants") or {})
            if resume_run_id:
                pending_approved = set(batch.manifest["approved"])
                # Keep original run manifest scope and prior counts; refresh verified versions and retry grants.
                persisted_manifest = json.loads(json.dumps(state["write_manifest"]))
                persisted_versions = dict(persisted_manifest.get("versions") or {})
                persisted_versions.update(batch.manifest.get("versions") or {})
                persisted_manifest["versions"] = persisted_versions
                persisted_manifest["retry_grants"] = dict(retry_grants_map)
                state["write_manifest"] = persisted_manifest
                batch.manifest = json.loads(json.dumps(persisted_manifest))
            else:
                pending_approved = set(batch.manifest["approved"])
                state["write_manifest"] = json.loads(json.dumps(batch.manifest))
                if runtime_binding is not None:
                    state["runtime_binding"] = DatasetBindingSpec.model_validate(runtime_binding).model_dump()
        state["status"] = "running"
        state["active_heal"] = None
        state["completed_pause_steps"] = sorted(completed_pause_steps)
        self.run_store.save_state(run_id, state)

        stop_reason: str | None = None
        human_instruction: str | None = None
        pending_pause_step_id: str | None = None
        active_heal: dict[str, Any] | None = None
        final_status = "completed"
        variables: dict[str, Any] = {}
        traversal: dict[str, dict[str, Any]] = dict(state.get("traversal") or {})

        def effective_strategies(
            target_ref: str | None,
            *,
            step_id: str | None = None,
            scope_payload: dict[str, Any] | None = None,
            row_key_hash: str | None = None,
        ) -> list[dict[str, Any]]:
            if not target_ref:
                return []
            if target_ref in healed_targets:
                scoped = resolve_scoped_healed_strategies(
                    healed_targets,
                    target_ref,
                    step_id=step_id,
                    definition_digest=def_digest,
                    revision=int(document["revision"]["flow_ref"]["revision"]),
                    scope_digest=compute_scope_digest(scope_payload, row_key_hash=row_key_hash) if scope_payload is not None else None,
                    row_key_hash=row_key_hash,
                )
                if scoped is not None:
                    return scoped
            spec = targets.get(target_ref)
            return list(spec["strategies"]) if spec else []

        run_budget = (
            self.parent_budget.create_shared_child(
                max_model_calls=0,
                max_vision_calls=0,
                max_readonly_retries=2,
            )
            if self.parent_budget is not None
            else RecoveryBudget(
                max_model_calls=0,
                max_vision_calls=0,
                max_readonly_retries=2,
                cancel_event=self.cancel_event,
                clock_fn=self.clock_fn,
            )
        )
        run_budget.restore_usage(state.get("recovery_budget_used"))

        def has_pending_unknown_write() -> bool:
            if counters.get("unknown_outcome"):
                return True
            return any(
                rec.get("phase") == "dispatching" or rec.get("outcome") == "unknown_outcome"
                for rec in ledger.latest_by_key.values()
            )

        last_heal_failure: dict[str, Any] | None = state.get("last_heal_failure") if isinstance(state.get("last_heal_failure"), dict) else None

        def maybe_trigger_heal(
            step_id_h: str,
            target_ref_h: str | None,
            scope_pl: dict[str, Any],
            *,
            target_kind: str = "interactive",
            row_key_hash: str | None = None,
            step_op: str = "",
        ) -> bool:
            nonlocal active_heal, last_heal_failure
            if dry_run or not target_ref_h or target_ref_h not in targets or heal_count >= max_heals:
                return False
            # §5.2: Never substitute download, autosave commit, or write-contract batch targets via candidate guessing.
            if step_op == "browser.download" or (autosave_step_id and step_id_h == autosave_step_id):
                return False
            if batch is not None and target_kind != "extract":
                return False
            # G2-04: Pending unknown write ALWAYS suppresses actionable heal cards!
            if has_pending_unknown_write():
                return False
            # G2-03 / G2-30: Observe candidates consumes shared readonly_retry budget atomically before host call.
            grant = run_budget.acquire("readonly_retry", caller=f"{run_id}:{step_id_h}:observe")
            if not grant.get("granted"):
                return False
            t_spec_h = targets[target_ref_h]
            failed_strats = effective_strategies(
                target_ref_h,
                step_id=step_id_h,
                scope_payload=scope_pl,
                row_key_hash=row_key_hash,
            )
            obs = self._safe_observe_candidates(tab_id, {
                "expectedOrigin": expected_origin,
                "failedTargetRef": target_ref_h,
                "targetLabel": t_spec_h.get("label", target_ref_h),
                "targetKind": target_kind,
                "failedStrategies": failed_strats,
                **scope_pl,
            })
            run_budget.record_outcome(caller=f"{run_id}:{step_id_h}:observe", outcome="ok" if obs.get("ok") else "failed")
            batch_id = f"hbatch_{uuid.uuid4().hex[:16]}"
            last_heal_failure = {
                "failure_batch_id": batch_id,
                "step_id": step_id_h,
                "target_ref": target_ref_h,
                "target_label": t_spec_h.get("label", target_ref_h),
                "target_kind": target_kind,
                "verify_scope": sanitize_scope_for_persistence(scope_pl),
                "row_key_hash": row_key_hash,
                "failed_strategies": failed_strats,
            }
            live_doc_key = (
                getattr(self.driver, "current_document_key", lambda: None)()
                or obs.get("documentKey")
            )
            issued_card = issue_active_heal(
                step_id=step_id_h,
                target_ref=target_ref_h,
                target_label=t_spec_h.get("label", target_ref_h),
                target_kind=target_kind,
                raw_candidates=obs.get("candidates") or [] if obs.get("ok") else [],
                ticket=obs.get("ticket"),
                document_key=live_doc_key,
                origin=expected_origin,
                tab_id=tab_id,
                definition_digest=def_digest,
                revision=int(document["revision"]["flow_ref"]["revision"]),
                scope_payload=scope_pl,
                row_key_hash=row_key_hash,
                failure_batch_id=batch_id,
                ttl_seconds=DEFAULT_HEAL_TTL_SECONDS,
            )
            if issued_card is not None:
                active_heal = issued_card
                return True
            return False

        page_values: dict[str, dict[str, Any]] = {}
        page_targets: dict[str, dict[str, str]] = {}

        def append_extracted_record(
            step_e: dict[str, Any],
            values_by_alias_e: dict[str, Any],
            missing_e: list[str],
            missing_reasons_e: dict[str, str],
            display_label_e: str,
            *,
            scope_key_e: str = "root",
            loop_path_e: tuple[str, ...] = (),
        ) -> None:
            step_id_e = str(step_e["id"])
            per_step_meta = extract_step_labels.get(step_id_e) if isinstance(extract_step_labels.get(step_id_e), dict) else {}
            columns_meta: list[dict[str, Any]] = []
            for f_spec in step_e.get("fields") or []:
                alias_k = str(f_spec.get("alias") or "")
                if not alias_k:
                    continue
                meta_entry = per_step_meta.get(alias_k) if isinstance(per_step_meta.get(alias_k), dict) else {}
                lbl = str(meta_entry.get("label") or extract_labels.get(alias_k) or alias_k)
                src_lbl = str(meta_entry.get("source_label") or "")
                columns_meta.append({
                    "alias": alias_k,
                    "label": lbl,
                    **({"source_label": src_lbl} if src_lbl else {}),
                })
            output_id = compute_extract_output_id(
                run_id=run_id,
                revision=document["revision"]["flow_ref"]["revision"],
                step_id=step_id_e,
                scope_key=scope_key_e,
                loop_path=loop_path_e,
            )
            rec = {
                "schema_version": 2,
                "output_id": output_id,
                "step_id": step_id_e,
                "display_label": display_label_e,
                "columns": columns_meta,
                "values_by_alias": dict(values_by_alias_e),
                "missing": list(missing_e),
                "missing_reasons": dict(missing_reasons_e),
                "ts": _utc_now(),
            }
            existing_rec = extracted_by_output_id.get(output_id)
            if existing_rec is not None:
                if _extract_business_content(existing_rec) != _extract_business_content(rec):
                    raise JsonlIntegrityError(
                        "同一逻辑输出标识存在不一致的抽取内容，已停止继续写入",
                        file_kind="extracted",
                        reason="content_conflict",
                        line=len(extracted_by_output_id),
                        verified_count=len(extracted_by_output_id),
                        byte_offset=0,
                    )
                return
            append_extracted_record_durable(extracted_path, rec)
            extracted_by_output_id[output_id] = rec
            counters["extracted"] += 1

        if use_mask:
            self._safe_set_mask(tab_id, {
                "mode": "active",
                "resetControl": True,
                "statusText": f"WorkPal 正在执行「{document.get('name', '自动化流程')}」",
                "progress": {"page": 1, "maxPages": policy.get("max_pages", DEFAULT_MAX_PAGES), "succeeded": 0, "skipped": 0, "issues": 0},
            })

        def resolve_within(target_spec: dict[str, Any], row_ctx: dict[str, Any] | None) -> dict[str, Any]:
            within_ref = target_spec.get("within_ref")
            if within_ref == "$current_row":
                return {"withinRow": row_ctx} if row_ctx else {"unboundScope": True}
            scope = {"rowGuard": row_ctx} if row_ctx else {}
            if within_ref:
                if within_ref not in targets:
                    return {"unboundScope": True}
                scope["withinStrategies"] = effective_strategies(within_ref)
            return scope

        def probe_element(
            target_ref: str,
            within_ref: str | None,
            visible: bool,
            enabled: bool,
            row_ctx: dict[str, Any] | None = None,
        ) -> Literal["true", "false", "unknown"]:
            t_spec = targets.get(target_ref)
            if not t_spec:
                return "unknown"
            effective_within = within_ref or t_spec.get("within_ref")
            scope_payload: dict[str, Any] = {}
            if effective_within == "$current_row" and row_ctx is not None:
                scope_payload = {"withinRow": row_ctx}
            elif effective_within == "$current_row":
                return "unknown"
            else:
                scope_payload = resolve_within({"within_ref": effective_within}, row_ctx)
            res = self.driver.exec_step(tab_id, {
                "op": "element_exists",
                "strategies": effective_strategies(target_ref),
                "visible": visible,
                "enabled": enabled,
                "expectedOrigin": expected_origin,
                **scope_payload,
            })
            if not res.get("ok"):
                return "unknown"
            obs = res.get("observed") or {}
            return "true" if obs.get("exists") is True else "false"

        # Persist references only. Reconstruct the active branch from the original inputs on resume.
        required_fields: list[str] = []
        readback = list(state.get("pending_field_ids") or [])
        pending_row = state.get("pending_field_row")

        def prepare_group(
            candidates: list[dict[str, Any]], prepared: dict[str, dict[str, Any]],
            row_ctx: dict[str, Any] | None, row_fields: dict[str, str] | None, row_hash: str | None,
            translate_error: Callable[[dict[str, Any], str], str],
        ) -> str | None:
            """Inspect the static group before its first event. Only a trusted dependency splits it."""
            for candidate in candidates:
                if candidate["op"] not in _FIELD_OPS:
                    break
                field_id = candidate["id"]
                if readback and len(prepared) == len(readback):
                    break
                if readback and (pending_row != row_hash or readback[len(prepared)] != field_id):
                    return "FIELD_READBACK_REQUIRED"
                rule = self.field_rules.get((namespace, expected_origin, def_digest, field_id))
                is_authorized_autosave = bool(
                    batch and autosave_step_id == field_id and rule
                    and rule.get("effect") == "autosave" and rule.get("autosaveAuthorized") is True
                )
                if not expected_origin or not rule or (rule.get("effect") != "local" and not is_authorized_autosave):
                    return "FIELD_EFFECT_UNKNOWN"
                parent = rule.get("dependsOn")
                if parent and parent not in required_fields:
                    if parent in prepared:
                        break
                    return "FIELD_DEPENDENCY_CHANGED"
                ref = candidate["target_ref"]
                if (
                    ref not in targets or ref in healed_targets or targets[ref].get("within_ref") in healed_targets
                    or field_id in required_fields or field_id in prepared
                ):
                    return "FIELD_DEPENDENCY_CHANGED"
                request = {
                    "op": candidate["op"],
                    "fieldId": field_id,
                    "fieldRule": rule,
                    **({"purchase": batch.contract.purchase.form}
                       if batch and batch.contract.purchase else {}),
                    "verifyOnly": field_id in readback,
                    **({"autosaveTracked": True} if is_authorized_autosave else {}),
                    "strategies": effective_strategies(ref),
                    "expectedOrigin": expected_origin,
                    **resolve_within(targets[ref], row_ctx),
                }
                if candidate["op"] == "browser.check":
                    request["checked"] = candidate["checked"]
                else:
                    if candidate["op"] == "browser.select":
                        option_by = candidate["option_by"]
                        if rule.get("optionBy", option_by) != option_by:
                            return "OPTION_CONFLICT"
                        request["fieldRule"] = {**rule, "optionBy": option_by}
                        request["selectMode"] = candidate["mode"]
                    binding = _field_binding(candidate)
                    source = binding.get("source")
                    if source == "constant":
                        request["value"] = binding.get("value")
                    elif source == "row_field":
                        request["value"] = (row_fields or {}).get(binding.get("ref"))
                    elif source == "input":
                        request["value"] = run_inputs.get(binding.get("ref"))
                    else:
                        return "FIELD_INPUT_MISSING"
                    if request["value"] is None:
                        return "FIELD_INPUT_MISSING"
                preview = self.driver.exec_step(tab_id, {
                    **request, "dryRun": True, "preflight": True,
                    "actionWaitMs": 2000 if parent else 0,
                    "requiredFields": [*required_fields, *prepared],
                })
                if preview.get("status") == "dialog_outcome_unknown":
                    return "DIALOG_OUTCOME_UNKNOWN"
                if preview.get("status") == "mask_interrupted":
                    return translate_error(preview, "FIELD_PREFLIGHT_FAILED")
                reason = (preview.get("observed") or {}).get("reason")
                if reason in {"FIELD_READBACK_REQUIRED", "FIELD_EFFECT_UNKNOWN", "FIELD_INPUT_MISSING"}:
                    return reason
                if not preview.get("ok") or preview.get("status") != "field_ready":
                    return "FIELD_PREFLIGHT_FAILED"
                prepared[field_id] = request
            return None

        last_failure_detail: dict[str, Any] | None = None

        def _record_failure_detail(
            *,
            failed_step_id: str | None,
            step_path: tuple[str, ...],
            stage: str,
            error_code: str,
            dispatch: str,
        ) -> None:
            nonlocal last_failure_detail
            if last_failure_detail is not None:
                return
            from .automation_history import classify_ledger_error_category, default_recovery_for_category

            cat = classify_ledger_error_category(error_code, None)
            last_failure_detail = {
                "failed_step_id": failed_step_id,
                "step_path": list(step_path),
                "stage": stage,
                "error_category": cat,
                "dispatch": dispatch,
                "recovery": default_recovery_for_category(cat, dispatch),
            }

        def run_read(payload: dict[str, Any], *, retry_safe: bool) -> dict[str, Any]:
            """Only retry observations. A previous mutation forbids automatic recovery."""
            caller = f"{run_id}:{payload['op']}"
            while True:
                self._check_access()
                result = self.driver.exec_step(tab_id, payload)
                if result.get("ok") or not retry_safe or result.get("maskControl"):
                    return result
                observed = result.get("observed") or {}
                if observed.get("dispatch", "not_dispatched") != "not_dispatched":
                    return result
                decision = choose_recovery(classify_failure_evidence({
                    "effect": "read", "dispatch": "not_dispatched", "reason": result.get("status"),
                    "http_status": result.get("httpStatus"), "retry_after_s": result.get("retryAfterSeconds"),
                    "message": result.get("error") or "", "host_policy": result.get("hostPolicy"),
                }), run_budget, has_candidates=False, vision_egress_allowed=False, vision_endpoint_available=False)
                if decision["next_action"] not in {"retry_readonly", "reobserve_readonly"}:
                    return result
                delay = float(decision.get("backoff_s", 0.12))
                if delay > 5 or not run_budget.acquire("readonly_retry", caller=caller)["granted"]:
                    return result
                if self.cancel_event is None:
                    self.sleep_fn(delay)
                elif self.cancel_event.wait(delay):
                    return {"ok": False, "status": "mask_interrupted"}
                if run_budget.is_cancelled() or run_budget.is_expired():
                    return result

        purchase_submit_started = False

        def run_step_list(
            steps: list[dict[str, Any]],
            *,
            row_cells: dict[str, str] | None = None,
            row_missing: set[str] | None = None,
            row_ctx: dict[str, Any] | None = None,
            row_fields: dict[str, str] | None = None,
            row_label: str = "页面记录",
            row_hash: str | None = None,
            row_boundary: bool = False,
            parent_path: tuple[str, ...] = (),
        ) -> tuple[bool, str | None, bool]:
            """Return (ok, error_code, mutated_any)."""
            nonlocal pending_row, last_failure_detail, purchase_submit_started
            if row_boundary:
                last_failure_detail = None
            mutated_any = False
            prepared: dict[str, dict[str, Any]] = {}
            if row_boundary:
                if required_fields or (readback and pending_row != row_hash):
                    return False, "FIELD_READBACK_REQUIRED", False
                pending_row = row_hash
            wait_correlation: dict[int, str] = {}
            for index, step in enumerate(steps):
                self._check_access()
                op = step["op"]
                cur_step_id = str(step.get("id") or "")
                cur_path = (*parent_path, cur_step_id) if cur_step_id else parent_path
                if op == "flow.if":
                    cond_val = evaluate_condition(
                        step["when"],
                        cells=row_cells,
                        cell_missing=row_missing,
                        variables=variables,
                        inputs=run_inputs,
                        probe_element=lambda tr, wr, vis, en: probe_element(tr, wr, vis, en, row_ctx),
                    )
                    if cond_val == "unknown":
                        _record_failure_detail(
                            failed_step_id=cur_step_id or None,
                            step_path=cur_path,
                            stage="condition",
                            error_code="CONDITION_UNKNOWN",
                            dispatch="not_dispatched",
                        )
                        return False, "CONDITION_UNKNOWN", mutated_any
                    branch = step.get("then") if cond_val == "true" else step.get("else")
                    if branch:
                        ok_b, err_b, mut_b = run_step_list(
                            branch,
                            row_cells=row_cells,
                            row_missing=row_missing,
                            row_ctx=row_ctx,
                            row_fields=row_fields,
                            row_label=row_label,
                            row_hash=row_hash,
                            parent_path=cur_path,
                        )
                        mutated_any = mutated_any or mut_b
                        if not ok_b:
                            return False, err_b, mutated_any
                    continue

                if op == "human.pause":
                    step_id_pause = step["id"]
                    if step_id_pause in completed_pause_steps:
                        continue
                    nonlocal human_instruction, pending_pause_step_id
                    pending_pause_step_id = step_id_pause
                    human_instruction = str(step.get("instruction") or "请在业务页面完成人工操作后点击继续执行")
                    return False, "WAITING_HUMAN", mutated_any

                if op in {"table.for_each_row", "dataset.for_each"} and required_fields:
                    return False, "FIELD_CONTEXT_MISSING", mutated_any

                if op == "table.for_each_row":
                    ok_l, err_l = run_table_loop(step)
                    if not ok_l:
                        return False, err_l, True
                    continue

                if op == "dataset.for_each":
                    ok_d, err_d = run_dataset_loop(step)
                    if not ok_d:
                        return False, err_d, True
                    continue

                target_ref = step.get("target_ref")
                t_spec = targets.get(target_ref) if target_ref else None
                scope_payload = resolve_within(t_spec or {}, row_ctx)
                step_strategies = effective_strategies(
                    target_ref,
                    step_id=step["id"],
                    scope_payload=scope_payload,
                    row_key_hash=row_hash,
                )

                def translate_step_error(
                    res_obj: dict[str, Any],
                    default_code: str,
                    *,
                    step_effect: str = "read",
                    row_mutated: bool = False,
                ) -> str:
                    nonlocal human_instruction
                    raw_status = str(res_obj.get("status") or "").lower()
                    if raw_status == "mask_interrupted":
                        mc = str(res_obj.get("maskControl") or "pause_requested")
                        if mc == "abort_requested":
                            return "MASK_ABORTED"
                        if mc == "human_requested":
                            human_instruction = "您已主动请求人工接管，请在业务页处理完成后点击「我已完成，继续执行」"
                            return "WAITING_HUMAN"
                        return "MASK_PAUSED"
                    obs_obj = res_obj.get("observed") if isinstance(res_obj.get("observed"), dict) else {}
                    raw_dispatch = obs_obj.get("dispatch")
                    # G2-02: Missing dispatch field on potential write MUST stay "unknown" (never enters heal).
                    if isinstance(raw_dispatch, str) and raw_dispatch in {"not_dispatched", "dispatched", "unknown"}:
                        dispatch_val = raw_dispatch
                    else:
                        dispatch_val = "unknown" if (step_effect != "read" or row_mutated) else "not_dispatched"
                    evidence = classify_failure_evidence({
                        "effect": "business_write" if (row_mutated or step_effect == "business_write") else step_effect,
                        "dispatch": "unknown" if row_mutated else dispatch_val,
                        "reason": raw_status or default_code,
                        "message": str(res_obj.get("error") or res_obj.get("message") or ""),
                        "http_status": res_obj.get("httpStatus"),
                        "host_policy": str(res_obj.get("hostPolicy") or ""),
                    })
                    decision = choose_recovery(
                        evidence,
                        run_budget,
                        has_candidates=bool(target_ref and target_ref in targets),
                        vision_egress_allowed=False,
                        vision_endpoint_available=False,
                    )
                    if (
                        evidence["category"] == "missing_or_ambiguous"
                        and raw_status == "not_found"
                        and dispatch_val == "not_dispatched"
                        and not row_mutated
                        and decision.get("next_action") in {"ask_user", "llm_disambiguate"}
                        and maybe_trigger_heal(
                            step["id"],
                            target_ref,
                            scope_payload,
                            target_kind="interactive",
                            row_key_hash=row_hash,
                            step_op=op,
                        )
                    ):
                        return "HEAL_SUGGESTED"
                    return (raw_status or default_code).upper()

                if op == "browser.click":
                    self._check_access()
                    is_mut = bool(step.get("mutating"))
                    if readback and (required_fields or is_mut):
                        return False, "FIELD_READBACK_REQUIRED", mutated_any
                    track = {}
                    following = steps[index + 1] if index + 1 < len(steps) else {}
                    if (
                        not dry_run and following.get("op") == "browser.wait_for"
                        and following.get("until") in {"hidden", "detached"}
                    ):
                        correlation = uuid.uuid4().hex
                        wait_correlation[index + 1] = correlation
                        track = {
                            "actionCorrelationId": correlation,
                            "trackContainerStrategies": effective_strategies(following.get("target_ref")),
                        }
                    if batch and batch.contract.purchase:
                        if (self._verify(batch, row_hash, "before") != "ready"
                                or batch.manifest["versions"][row_hash] != state["write_manifest"]["versions"][row_hash]):
                            return False, "WORKBENCH_PURCHASE_NOT_SUBMITTED", False
                        track["purchase"] = {
                            **batch.contract.purchase.form,
                            "operation": ledger.latest_by_key[row_hash]["operation_id"],
                        }
                        purchase_submit_started = True
                    res = self.driver.exec_step(tab_id, {
                        "op": "browser.click",
                        **track,
                        "requiredFields": list(required_fields),
                        "consumeFields": is_mut,
                        "strategies": step_strategies,
                        "dryRun": dry_run,
                        "expectedOrigin": expected_origin,
                        **scope_payload,
                    })
                    self._check_access()
                    if batch and batch.contract.purchase and res.get("ok") and (
                        (res.get("observed") or {}).get("purchaseOperation") != track["purchase"]["operation"]
                    ):
                        return False, "WORKBENCH_PURCHASE_UNVERIFIED", True
                    if not res.get("ok"):
                        if batch and (res.get("observed") or {}).get("dispatch") != "not_dispatched":
                            mutated_any = True
                        if res.get("status") == "dialog_outcome_unknown":
                            _record_failure_detail(
                                failed_step_id=cur_step_id or None,
                                step_path=cur_path,
                                stage="click",
                                error_code="DIALOG_OUTCOME_UNKNOWN",
                                dispatch="unknown",
                            )
                            return False, "DIALOG_OUTCOME_UNKNOWN", True
                        if not dry_run and (
                            str(res.get("status") or "").lower() not in _PRE_DISPATCH_ERRORS
                            or (res.get("observed") or {}).get("dispatch") == "dispatched"
                        ):
                            mutated_any = True
                        code_c = translate_step_error(
                            res,
                            "CLICK_FAILED",
                            step_effect="business_write" if (is_mut or batch is not None) else "read",
                            row_mutated=mutated_any,
                        )
                        _record_failure_detail(
                            failed_step_id=cur_step_id or None,
                            step_path=cur_path,
                            stage="click",
                            error_code=code_c,
                            dispatch=str((res.get("observed") or {}).get("dispatch") or ("unknown" if mutated_any else "not_dispatched")),
                        )
                        return False, code_c, mutated_any
                    if not dry_run:
                        mutated_any = True
                    if is_mut and not dry_run:
                        if required_fields and (res.get("observed") or {}).get("fieldsVerified") is not True:
                            return False, "FIELD_UNVERIFIED", True
                        required_fields.clear()
                        pending_row = None
                        mutated_any = True
                    wait_ms = int(step.get("wait_after_ms") or 0)
                    if wait_ms > 0 and not dry_run:
                        self.sleep_fn(min(wait_ms, 10000) / 1000.0)
                elif op in _FIELD_OPS:
                    if dry_run:
                        preview = self.driver.exec_step(tab_id, {
                            "op": op, "strategies": step_strategies, "dryRun": True,
                            "expectedOrigin": expected_origin, **scope_payload,
                        })
                        if not preview.get("ok"):
                            return False, translate_step_error(preview, "INPUT_FAILED"), mutated_any
                        continue

                    if not prepared:
                        issue = prepare_group(steps[index:], prepared, row_ctx, row_fields, row_hash, translate_step_error)
                        if issue:
                            _record_failure_detail(
                                failed_step_id=cur_step_id or None,
                                step_path=cur_path,
                                stage="field_preflight",
                                error_code=issue,
                                dispatch="not_dispatched",
                            )
                            return False, issue, mutated_any or issue == "DIALOG_OUTCOME_UNKNOWN"

                    field_id = step["id"]
                    is_autosave_commit = bool(batch and autosave_step_id == field_id)
                    self._check_access()
                    response = self.driver.exec_step(tab_id, {
                        **prepared.pop(field_id), "requiredFields": [*required_fields, field_id, *prepared],
                    })
                    evidence = response.get("observed") or {}
                    if is_autosave_commit and (evidence.get("dispatch") != "not_dispatched" or response.get("ok")):
                        # Once an authorized autosave input may have dispatched, persistence may have occurred.
                        mutated_any = True
                    # An unverified event may already have changed the control. A resumed run
                    # must read it back even when it was the first action in the group.
                    if not readback and not is_autosave_commit and (
                        evidence.get("dispatch") != "not_dispatched" or response.get("ok")
                    ):
                        pending_row = row_hash
                        required_fields.append(field_id)
                    self._check_access()
                    if response.get("status") == "dialog_outcome_unknown":
                        _record_failure_detail(
                            failed_step_id=cur_step_id or None,
                            step_path=cur_path,
                            stage="field_readback",
                            error_code="DIALOG_OUTCOME_UNKNOWN",
                            dispatch="unknown",
                        )
                        return False, "DIALOG_OUTCOME_UNKNOWN", True
                    if response.get("status") == "mask_interrupted":
                        code_m = translate_step_error(response, "FIELD_UNVERIFIED")
                        _record_failure_detail(
                            failed_step_id=cur_step_id or None,
                            step_path=cur_path,
                            stage="field_readback",
                            error_code=code_m,
                            dispatch=str(evidence.get("dispatch") or "unknown"),
                        )
                        return False, code_m, mutated_any
                    if not response.get("ok") or evidence.get("verification") != "confirmed" or (
                        evidence.get("dispatch") not in {"dispatched", "not_dispatched"}
                    ):
                        _record_failure_detail(
                            failed_step_id=cur_step_id or None,
                            step_path=cur_path,
                            stage="field_readback",
                            error_code="FIELD_UNVERIFIED",
                            dispatch=str(evidence.get("dispatch") or "unknown"),
                        )
                        return False, "FIELD_UNVERIFIED", mutated_any
                    if is_autosave_commit:
                        required_fields.clear()
                        pending_row = None
                    elif readback:
                        if field_id != readback[0] or evidence.get("dispatch") != "not_dispatched":
                            return False, "FIELD_READBACK_REQUIRED", mutated_any
                        readback.pop(0)
                        required_fields.append(field_id)
                elif op == "browser.download":
                    if readback:
                        return False, "FIELD_READBACK_REQUIRED", mutated_any
                    is_controlled = step.get("controlled_export") is True
                    if is_controlled and not dry_run and step.get("id") not in self.authorized_export_steps:
                        return False, "EXPORT_NOT_AUTHORIZED", mutated_any
                    dl_binding = None
                    if (
                        is_controlled
                        and not dry_run
                        and self.export_session_dir is not None
                        and callable(getattr(self.driver, "begin_controlled_download", None))
                        and callable(getattr(self.driver, "consume_controlled_download", None))
                    ):
                        from jiuwenswarm.genesis_workbench.table_ingest import (
                            DownloadBinding,
                            DownloadReceiptRegistry,
                            bind_and_verify_export,
                        )
                        try:
                            export_root = self.export_session_dir.resolve()
                            export_root.mkdir(parents=True, exist_ok=True)
                            if self.export_registry is None:
                                self.export_registry = DownloadReceiptRegistry(
                                    storage_path=export_root / "controlled_download_receipts.json",
                                )
                        except WorkbenchError as exc:
                            return False, exc.code, mutated_any
                        step_query_digest = str(step.get("query_digest") or "").strip()
                        step_query_gen = step.get("query_generation") if type(step.get("query_generation")) is int else None
                        export_scope_str = str(step.get("export_scope") or "all").strip().lower()
                        require_verified_q = bool(
                            step.get("require_verified_query_scope", False)
                            or export_scope_str == "current_filter"
                        )
                        if require_verified_q and (not step_query_digest or step_query_digest.startswith("q_")):
                            return False, "EXPORT_QUERY_UNVERIFIED", mutated_any
                        binding_id = f"dlb_{uuid.uuid4().hex[:16]}"
                        publish_dir = (
                            export_root / "exports"
                            if step.get("publish_unique", True) is not False
                            else None
                        )
                        dl_binding = DownloadBinding(
                            binding_id=binding_id,
                            app_id=str((self.application_binding or {}).get("app_id") or "app_export"),
                            tab_id=tab_id,
                            origin=expected_origin,
                            query_digest=step_query_digest,
                            started_at_ms=int(time.time() * 1000),
                            export_authorized=True,
                            required_full=bool(step.get("required_full", True)),
                            allowed_roots=(export_root,),
                            query_generation=step_query_gen,
                            require_verified_query_scope=require_verified_q,
                            publish_dir=publish_dir,
                            run_id=str(run_id or ""),
                            step_id=str(step.get("id") or ""),
                        )
                        begin_res = self.driver.begin_controlled_download(tab_id, {
                            "bindingId": dl_binding.binding_id,
                            "origin": dl_binding.origin,
                            "queryDigest": dl_binding.query_digest,
                            "requireVerifiedQueryScope": dl_binding.require_verified_query_scope,
                            **({"queryGeneration": dl_binding.query_generation} if dl_binding.query_generation is not None else {}),
                            "startedAtMs": dl_binding.started_at_ms,
                            "allowedDir": str(export_root),
                            "exportAuthorized": True,
                            "exportScope": str(step.get("export_scope") or "all"),
                            "expectedTotalRows": step.get("expected_total_rows"),
                        })
                        if not begin_res.get("ok"):
                            return False, str(begin_res.get("error") or "EXPORT_NOT_AUTHORIZED"), mutated_any

                    if is_controlled and not dry_run and dl_binding is None:
                        return False, "EXPORT_NOT_AUTHORIZED", mutated_any

                    def _close_dl_attempt(reason: str) -> None:
                        if dl_binding is not None and callable(getattr(self.driver, "close_controlled_download", None)):
                            try:
                                self.driver.close_controlled_download(tab_id, {
                                    "bindingId": dl_binding.binding_id,
                                    "reason": reason,
                                })
                            except Exception:
                                pass

                    res = self.driver.exec_step(tab_id, {
                        "op": "browser.download",
                        "requiredFields": list(required_fields),
                        "strategies": step_strategies,
                        "dryRun": dry_run,
                        "expectedOrigin": expected_origin,
                        **scope_payload,
                    })
                    if not res.get("ok"):
                        _close_dl_attempt("dispatch_failed")
                        code_d = translate_step_error(res, "DOWNLOAD_FAILED")
                        _record_failure_detail(
                            failed_step_id=cur_step_id or None,
                            step_path=cur_path,
                            stage="download",
                            error_code=code_d,
                            dispatch=str((res.get("observed") or {}).get("dispatch") or "unknown"),
                        )
                        return False, code_d, mutated_any
                    if dl_binding is not None:
                        # G2-20: Distinguish omitted default wait (10s, bounded by run/bridge budget) vs explicit 0 (single poll)!
                        raw_dl_timeout = step.get("download_timeout_ms")
                        if raw_dl_timeout is None:
                            dl_timeout_ms = 10_000
                        elif type(raw_dl_timeout) is int:
                            dl_timeout_ms = max(0, raw_dl_timeout)
                        else:
                            _close_dl_attempt("invalid_timeout")
                            return False, "EXPORT_TIMEOUT_INVALID", mutated_any
                        bridge_timeout_s = getattr(self.driver, "timeout_s", None)
                        if isinstance(bridge_timeout_s, (int, float)) and bridge_timeout_s > 0:
                            dl_timeout_ms = min(dl_timeout_ms, int(bridge_timeout_s * 1000))
                        dl_deadline = time.monotonic() + (dl_timeout_ms / 1000.0)
                        budget_deadline = getattr(run_budget, "deadline_monotonic", None)
                        if isinstance(budget_deadline, (int, float)) and budget_deadline > 0:
                            dl_deadline = min(dl_deadline, float(budget_deadline))
                        consumed = self.driver.consume_controlled_download(tab_id, {"bindingId": dl_binding.binding_id})
                        while (
                            dl_timeout_ms > 0
                            and not consumed.get("ok")
                            and consumed.get("error") == "EXPORT_PENDING"
                            and time.monotonic() < dl_deadline
                            and not (self.cancel_event and self.cancel_event.is_set())
                        ):
                            time.sleep(min(0.05, max(0.0, dl_deadline - time.monotonic())))
                            consumed = self.driver.consume_controlled_download(tab_id, {"bindingId": dl_binding.binding_id})
                        if self.cancel_event and self.cancel_event.is_set():
                            _close_dl_attempt("cancelled")
                            return False, "EXPORT_CANCELLED", mutated_any
                        if not consumed.get("ok") or not isinstance(consumed.get("receipt"), dict):
                            err_dl = str(consumed.get("error") or "EXPORT_PENDING")
                            _close_dl_attempt("timeout" if err_dl == "EXPORT_PENDING" else err_dl.lower())
                            return False, err_dl, mutated_any
                        if int(consumed.get("duplicateCount") or 0) > 0:
                            _close_dl_attempt("duplicate")
                            return False, "EXPORT_DUPLICATE_ARRIVAL", mutated_any
                        try:
                            verified_exp = bind_and_verify_export(
                                self.export_session_dir,
                                dl_binding,
                                consumed["receipt"],
                                registry=self.export_registry,
                                cancel=self.cancel_event or Event(),
                                dataset_name=str(step.get("dataset_name") or ""),
                            )
                        except WorkbenchError as exc:
                            _close_dl_attempt(exc.code.lower())
                            return False, exc.code, mutated_any
                        receipt = verified_exp["receipt"]
                        state.setdefault("exports", {})[step["id"]] = {
                            key: receipt[key] for key in (
                                "coverage_status", "coverage_reason", "row_count", "truncated", "export_scope",
                            )
                        }
                        if dl_binding.required_full and receipt["coverage_status"] != "complete":
                            return False, receipt["coverage_reason"], mutated_any
                        counters["controlled_exports"] = int(counters.get("controlled_exports") or 0) + 1
                        variables[f"export_dataset_{step['id']}"] = verified_exp["meta"]["dataset_id"]
                        variables[f"export_receipt_{step['id']}"] = verified_exp["receipt"]
                    if not dry_run:
                        counters["downloaded"] += 1
                elif op == "browser.wait_for":
                    if step.get("until") == "network_idle":
                        return False, "WAIT_NETWORK_IDLE_UNVERIFIABLE", mutated_any
                    if dry_run and step.get("until") in {"hidden", "detached"}:
                        counters["unverified_waits"] = counters.get("unverified_waits", 0) + 1
                        continue
                    res = run_read({
                        "op": "browser.wait_for",
                        **({"actionCorrelationId": wait_correlation[index]} if index in wait_correlation else {}),
                        "until": step.get("until", "visible"),
                        "strategies": step_strategies,
                        "timeoutMs": int(step.get("timeout_ms") or 5000),
                        "expectedOrigin": expected_origin,
                        **scope_payload,
                    }, retry_safe=not mutated_any)
                    if not res.get("ok"):
                        code_w = translate_step_error(res, "WAIT_TIMEOUT")
                        _record_failure_detail(
                            failed_step_id=cur_step_id or None,
                            step_path=cur_path,
                            stage="wait_for",
                            error_code=code_w,
                            dispatch="not_dispatched",
                        )
                        return False, code_w, mutated_any
                elif op == "data.extract_fields":
                    # G1-06: Invalidate all output aliases of this step upon entry so prior row values NEVER leak!
                    for f_decl in (step.get("fields") or []):
                        if isinstance(f_decl, dict) and isinstance(f_decl.get("alias"), str):
                            variables.pop(f_decl["alias"], None)

                    def _extract_effective_strategies(tr_e: str | None) -> list[dict[str, Any]]:
                        f_scope_e, _ = resolve_target_scope_payload(
                            tr_e or "",
                            targets=targets,
                            row_ctx=row_ctx,
                            effective_strategies=effective_strategies,
                        )
                        return effective_strategies(
                            tr_e,
                            step_id=step["id"],
                            scope_payload=f_scope_e if f_scope_e else scope_payload,
                            row_key_hash=row_hash,
                        )

                    corr_id = f"{run_id}:{step['id']}:{uuid.uuid4().hex[:8]}"
                    dom_payload, pre_err, declared_aliases, alias_to_target = build_extract_fields_payload(
                        step,
                        targets=targets,
                        row_ctx=row_ctx,
                        expected_origin=expected_origin,
                        correlation_id=corr_id,
                        effective_strategies=_extract_effective_strategies,
                        step_scope_payload=scope_payload,
                    )
                    if pre_err or dom_payload is None:
                        return False, pre_err or "EXTRACT_FAILED", mutated_any
                    if probe:
                        dom_payload["experienceProbe"] = True
                    res = run_read(dom_payload, retry_safe=not mutated_any and not experience)
                    validated = validate_extract_receipt(
                        declared_aliases=declared_aliases,
                        required_aliases=list(step.get("required_aliases") or []),
                        alias_to_target=alias_to_target,
                        response=res,
                        expected_correlation_id=corr_id,
                    )
                    if not validated.ok:
                        # Protocol violations NEVER trigger target heal (G1-13); only a single missing required target may heal,
                        # and candidate observation MUST inherit that field's own scope (never widening to page root, G1-19).
                        if (
                            not validated.protocol_invalid
                            and validated.single_heal_target_ref
                            and not dry_run and not read_page and not experience
                        ):
                            field_heal_scope, heal_scope_err = resolve_target_scope_payload(
                                validated.single_heal_target_ref,
                                targets=targets,
                                row_ctx=row_ctx,
                                effective_strategies=effective_strategies,
                            )
                            if heal_scope_err is None and maybe_trigger_heal(
                                step["id"],
                                validated.single_heal_target_ref,
                                field_heal_scope if field_heal_scope else scope_payload,
                                target_kind="extract",
                                row_key_hash=row_hash,
                                step_op="data.extract_fields",
                            ):
                                _record_failure_detail(
                                    failed_step_id=cur_step_id or None,
                                    step_path=cur_path,
                                    stage="extract",
                                    error_code="HEAL_SUGGESTED",
                                    dispatch="not_dispatched",
                                )
                                return False, "HEAL_SUGGESTED", mutated_any
                        err_ext = validated.error_code or "EXTRACT_FAILED"
                        _record_failure_detail(
                            failed_step_id=cur_step_id or None,
                            step_path=cur_path,
                            stage="extract",
                            error_code=err_ext,
                            dispatch="not_dispatched",
                        )
                        return False, err_ext, mutated_any

                    if probe:
                        observed = res.get("observed") or {}
                        evidence = observed.get("experience")
                        if valid_observation(evidence, set(declared_aliases)) and observed.get("dispatch") == "not_dispatched" and (
                            observed.get("effect") == "read" and not validated.missing
                            and all(isinstance(v, str) and v.strip() for v in validated.values_by_alias.values())
                        ):
                            if experience:
                                match_field = experience["match_field"]
                                if not matches(experience, evidence) or (
                                    match_field and validated.values_by_alias[match_field] != run_inputs["match_text"]
                                ):
                                    return False, "WORKBENCH_EXPERIENCE_CHANGED", False
                                second = run_read(dom_payload, retry_safe=False)
                                if (not second.get("ok") or second.get("observed") != observed
                                        or second.get("status") != "applied"):
                                    return False, "WORKBENCH_EXPERIENCE_CHANGED", False
                                self._check_access()
                            state["observation"] = evidence
                            state["experience_binding"] = digest(self.application_binding)
                            if dry_run:
                                state["regression_version"] = self.regression_version
                        elif experience:
                            return False, "WORKBENCH_EXPERIENCE_CHANGED", False

                    # Flush & fsync BEFORE publishing variables (§5.4 / §3.5) when writing extracted records.
                    if read_page:
                        if not row_hash or validated.missing or any(
                            not isinstance(value, str) or not value.strip() for value in validated.values_by_alias.values()
                        ):
                            return False, "READ_PAGE_INCOMPLETE", False
                        observed = res.get("observed") or {}
                        identities = observed.get("readTargets")
                        if (
                            observed.get("dispatch") != "not_dispatched" or observed.get("effect") != "read"
                            or not isinstance(identities, dict) or set(identities) != set(declared_aliases)
                            or any(not isinstance(value, str) or not value for value in identities.values())
                            or len(set(identities.values())) != len(identities)
                        ):
                            return False, "READ_PAGE_INCOMPLETE", False
                        page_targets[row_hash] = identities
                        page_values[row_hash] = validated.values_by_alias
                    elif not dry_run and (validated.values_by_alias or validated.missing):
                        append_extracted_record(
                            step,
                            validated.values_by_alias,
                            validated.missing,
                            validated.missing_reasons,
                            row_label,
                            scope_key_e=row_hash or "root",
                        )
                    variables.update(validated.values_by_alias)
            if row_boundary and required_fields:
                # No recognized submit boundary. A different row cannot authorize this pending form.
                return False, "FIELD_GROUP_INCOMPLETE", mutated_any
            return True, None, mutated_any

        def dispatch(step_id: str, key: str, label: str, page: int) -> None:
            self._check_access()
            if batch and (self._verify(batch, key, "before") != "ready" or
                          batch.manifest["versions"][key] != state["write_manifest"]["versions"][key]):
                raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "业务对象状态已变化")
            self._check_access()
            grant_id = retry_grants_map.pop(key, None)
            record_payload: dict[str, Any] = {
                "step_id": step_id, "page_index": page, "row_key_hash": key, "display_label": label,
                "phase": "dispatching", "filter_result": "true", "outcome": None, "mutated": True,
            }
            if grant_id:
                record_payload["consumed_retry_grant_id"] = grant_id
            ledger.append(record_payload)
            state["ledger_seq"] = ledger.seq
            self.run_store.save_state(run_id, state)
            self._emit_diagnostic({"stage": "dispatching", "run_id": run_id, "step_id": step_id, "key": key})

        def verify_effect(key: str) -> str:
            self._check_access()
            if not batch:
                return "unknown"
            return self._verify(batch, key, "after", ledger.latest_by_key[key]["operation_id"])

        def finalize_row_outcome(
            *,
            step: dict[str, Any],
            step_id: str,
            page_index: int,
            rk_hash: str,
            label: str,
            ok_body: bool,
            err_body: str | None,
            mutated: bool,
            post_assert_status: str,
            elapsed_ms: int,
        ) -> tuple[bool, bool, str | None]:
            """Unified post-dispatch business verification and ledger settlement for both loops.

            Returns `(succeeded, should_stop, stop_code)`.
            """
            effect: str | None = None
            if batch and (ok_body or mutated):
                try:
                    effect = verify_effect(rk_hash)
                except WorkbenchError:
                    effect = "unknown"
                if ok_body:
                    if effect == "confirmed":
                        post_assert_status = "business_verified"
                    elif effect == "rejected":
                        ok_body = False
                        err_body = "BUSINESS_REJECTED"
                        post_assert_status = "business_rejected"
                    else:
                        ok_body = False
                        err_body = "ROW_VERIFICATION_UNAVAILABLE"
                        post_assert_status = "unknown"
                else:
                    # Body failed after a possible mutation: check whether business explicitly confirmed rejection.
                    if effect == "rejected":
                        err_body = "BUSINESS_REJECTED"
                        post_assert_status = "business_rejected"
            if ok_body and post_assert_status == "not_configured":
                ok_body = False
                err_body = "ROW_VERIFICATION_UNAVAILABLE"

            if ok_body:
                counters["succeeded"] += 1
                ledger.append({
                    "step_id": step_id, "page_index": page_index,
                    "row_key_hash": rk_hash, "display_label": label,
                    "phase": "final", "filter_result": "true",
                    "outcome": "succeeded", "mutated": mutated,
                    "post_assert": post_assert_status,
                    "proof": batch.rows[rk_hash]["proof"] if batch else post_assert_status,
                    "duration_ms": elapsed_ms,
                })
                self._emit_diagnostic({"stage": "row_settled", "run_id": run_id, "step_id": step_id, "outcome": "succeeded"})
                return True, False, None

            clean_pre_dispatch_fail = err_body in _LOCAL_FIELD_STOPS | {
                "NOT_FOUND", "AMBIGUOUS", "DISABLED", "CONDITION_UNKNOWN",
                "ORIGIN_MISMATCH", "TAB_UNAVAILABLE", "TAB_BUSY",
                "WAITING_HUMAN", "HEAL_SUGGESTED",
                "MASK_INTERRUPTED", "MASK_ABORTED", "MASK_PAUSED",
            } and not mutated
            if batch and batch.contract.purchase:
                clean_pre_dispatch_fail = err_body == "WORKBENCH_PURCHASE_NOT_SUBMITTED" and not mutated
            if effect == "rejected" or clean_pre_dispatch_fail:
                outcome = "failed"
                counters["failed"] += 1
            else:
                outcome = "unknown_outcome"
                counters["unknown_outcome"] += 1
            extra_proof = (
                {"proof": batch.rows[rk_hash]["proof"]}
                if (batch and effect == "rejected" and batch.rows.get(rk_hash, {}).get("proof"))
                else {}
            )
            failure_ctx: dict[str, Any] = {}
            if last_failure_detail is not None:
                failure_ctx = {
                    "failed_step_id": last_failure_detail.get("failed_step_id"),
                    "step_path": last_failure_detail.get("step_path"),
                    "stage": last_failure_detail.get("stage"),
                    "error_category": last_failure_detail.get("error_category"),
                    "dispatch": last_failure_detail.get("dispatch"),
                    "recovery": last_failure_detail.get("recovery"),
                }
            elif effect in {"rejected", "unknown"}:
                from .automation_history import classify_ledger_error_category, default_recovery_for_category

                p_cat = classify_ledger_error_category(err_body, outcome)
                p_disp = "dispatched" if mutated else "unknown"
                failure_ctx = {
                    "failed_step_id": None,
                    "step_path": [step_id],
                    "stage": "post_verify",
                    "error_category": p_cat,
                    "dispatch": p_disp,
                    "recovery": default_recovery_for_category(p_cat, p_disp),
                }
            source_row_num = (
                batch.rows.get(rk_hash, {}).get("source_row_number")
                if batch
                else (prevalidated_rows.get(rk_hash, {}).get("source_row_number") if prevalidated_rows else None)
            )
            source_row_extra = (
                {"source_row_number": source_row_num}
                if isinstance(source_row_num, int) and not isinstance(source_row_num, bool)
                else {}
            )
            ledger.append({
                "step_id": step_id, "page_index": page_index,
                "row_key_hash": rk_hash, "display_label": label,
                "phase": "final", "filter_result": "true",
                "outcome": outcome, "mutated": mutated,
                "post_assert": post_assert_status,
                "error_code": err_body,
                "duration_ms": elapsed_ms,
                **failure_ctx,
                **source_row_extra,
                **extra_proof,
            })
            self._emit_diagnostic({
                "stage": "row_settled", "run_id": run_id, "step_id": step_id,
                "outcome": outcome, "reason": err_body,
            })
            must_stop = (
                outcome == "unknown_outcome"
                or err_body in _SCOPE_STOP_CODES
                or err_body in {"WAITING_HUMAN", "HEAL_SUGGESTED", "MASK_INTERRUPTED", "MASK_ABORTED", "MASK_PAUSED"}
                or step.get("on_row_error") in {"abort", "pause_human"}
                or (batch is not None and (effect != "rejected" or batch.contract.purchase))
            )
            return False, must_stop, err_body

        def run_dataset_loop(step: dict[str, Any]) -> tuple[bool, str | None]:
            nonlocal stop_reason, purchase_submit_started
            step_id = step["id"]
            max_rows = int(step.get("max_rows") or DEFAULT_MAX_ROWS)
            row_limit = 5 if dry_run else (sample_limit if execution_mode == "sample_trial" else max_rows)
            rows_processed_now = 0

            if batch:
                source_entries = [
                    (row["index"], row["key"], row["fields"])
                    for key, row in batch.rows.items()
                    if key in (pending_approved or set())
                ]
            elif prevalidated_rows is not None:
                source_entries = [
                    (row["index"], row["key"], row["fields"])
                    for row in prevalidated_rows.values()
                ]
            else:
                ds_rows, _, _, _ = self._load_and_validate_dataset_rows(
                    document=document,
                    loop=step,
                    namespace=namespace,
                    dataset_id=effective_dataset_id,
                    dataset_binding=None,
                    draft_id=draft_id,
                    require_dynamic_binding=(draft_id is not None),
                )
                source_entries = [
                    (row["index"], row["key"], row["fields"])
                    for row in ds_rows.values()
                ]

            attempted_in_run: set[str] = set()
            for row_idx, raw_key_val, row_fields in source_entries:
                counters["rows_seen"] += 1
                rk_hash = _hmac_row_key(namespace, raw_key_val)
                label = _row_display_label(raw_key_val, rk_hash)

                if not dry_run and rows_processed_now >= row_limit:
                    return False, "MAX_ROWS_REACHED"
                if not dry_run and (ledger.is_processed(rk_hash) or rk_hash in attempted_in_run):
                    counters["skipped_already_done"] += 1
                    continue

                counters["matched"] += 1
                if use_mask and (rows_processed_now == 0 or rows_processed_now % 5 == 0):
                    self._safe_set_mask(tab_id, {
                        "mode": "active",
                        "statusText": f"WorkPal 正在批量录入「{document.get('name', '自动化流程')}」",
                        "progress": {
                            "page": row_idx,
                            "maxPages": row_limit,
                            "succeeded": counters["succeeded"],
                            "skipped": counters["skipped_already_done"],
                            "issues": counters["failed"] + counters["unknown_outcome"],
                        },
                    })

                if dry_run:
                    ok_b, err_b, _ = run_step_list(step["body"], row_fields=row_fields, row_label=label)
                    ledger.append({
                        "step_id": step_id, "page_index": 1,
                        "row_key_hash": rk_hash, "display_label": label,
                        "phase": "final", "filter_result": "true",
                        "outcome": "dry_run_matched" if ok_b else "failed",
                        "mutated": False,
                        "error_code": None if ok_b else err_b,
                    })
                    if not ok_b:
                        stop_reason = err_b
                        return False, err_b
                    rows_processed_now += 1
                    if rows_processed_now >= row_limit:
                        return True, None
                    continue

                attempted_in_run.add(rk_hash)
                dispatch(step_id, rk_hash, label, 1)
                purchase_submit_started = False
                t0 = time.monotonic()
                try:
                    ok_b, err_b, mutated = run_step_list(
                        step["body"],
                        row_fields=row_fields,
                        row_label=label,
                        row_hash=rk_hash,
                        row_boundary=True,
                        parent_path=(step_id,),
                    )
                except Exception as exc:
                    # A lost reply after the sole submit call remains unknown.
                    if (batch and batch.contract.purchase and not purchase_submit_started
                            and isinstance(exc, WorkbenchError) and exc.code == "WORKBENCH_PERMISSION_CHANGED"):
                        ok_b, err_b, mutated = False, "WORKBENCH_PURCHASE_NOT_SUBMITTED", False
                    else:
                        counters["unknown_outcome"] += 1
                        ledger.append({
                            "step_id": step_id, "page_index": 1,
                            "row_key_hash": rk_hash, "display_label": label,
                            "phase": "final", "filter_result": "true",
                            "outcome": "unknown_outcome", "mutated": True,
                            "error_code": "DISPATCH_EXCEPTION",
                            "duration_ms": int((time.monotonic() - t0) * 1000),
                        })
                        stop_reason = "DISPATCH_EXCEPTION"
                        return False, "DISPATCH_EXCEPTION"

                elapsed_ms = int((time.monotonic() - t0) * 1000)
                succeeded, should_stop, stop_code = finalize_row_outcome(
                    step=step, step_id=step_id, page_index=1, rk_hash=rk_hash, label=label,
                    ok_body=ok_b, err_body=err_b, mutated=mutated, post_assert_status="not_configured",
                    elapsed_ms=elapsed_ms,
                )
                if succeeded:
                    rows_processed_now += 1
                elif should_stop:
                    stop_reason = stop_code
                    return False, stop_code

                if rows_processed_now >= row_limit and execution_mode == "sample_trial":
                    stop_reason = "SAMPLE_LIMIT_REACHED" if execution_mode == "sample_trial" else "MAX_ROWS_REACHED"
                    return True, None
            return True, None

        def run_table_loop(step: dict[str, Any]) -> tuple[bool, str | None]:
            nonlocal stop_reason, human_instruction
            step_id = step["id"]
            table_spec = targets[step["table_ref"]]
            row_spec = targets[step["row_ref"]]
            pagination = step.get("pagination") or {"mode": "current_page"}
            is_next_button = pagination.get("mode") == "next_button"
            next_ref = pagination.get("next_ref") if is_next_button else None
            next_spec = targets.get(next_ref or "") if next_ref else None
            step_cols = {c: columns[c] for c in (step.get("column_refs") or []) if c in columns}
            key_col_refs = list(step.get("key_column_refs") or [])
            if not dry_run and (
                not key_col_refs or len(set(key_col_refs)) != len(key_col_refs)
                or not set(key_col_refs).issubset(step_cols)
            ):
                return False, "ROW_KEY_MISSING"

            def bind_row(record: dict[str, Any]) -> dict[str, Any]:
                values = record.get("cells") or {}
                return {
                    "tableStrategies": effective_strategies(step["table_ref"]),
                    "rowStrategies": effective_strategies(step["row_ref"]),
                    "domIndex": record["domIndex"],
                    "columns": step_cols,
                    "keyColumnRefs": key_col_refs,
                    "expectedKeyParts": [values.get(ref) for ref in key_col_refs],
                    "expectedCells": dict(values),
                    "recordVersion": record.get("recordVersion"),
                    "tableInstance": record.get("tableInstance"),
                    **({"readPage": True} if read_page else {}),
                }

            def _scan_payload() -> dict[str, Any]:
                return {
                    "expectedOrigin": expected_origin,
                    "tableStrategies": effective_strategies(step["table_ref"]),
                    "rowStrategies": effective_strategies(step["row_ref"]),
                    "columns": step_cols,
                    "keyColumnRefs": key_col_refs,
                    "nextStrategies": effective_strategies(next_ref) if next_spec else [],
                    **({"readPage": True} if read_page else {}),
                    **({"readPager": pagination["mode"]} if paging else {}),
                }

            def _translate_scan_error(scan_obj: dict[str, Any]) -> str:
                nonlocal human_instruction
                if scan_obj.get("status") == "mask_interrupted":
                    mc = str(scan_obj.get("maskControl") or "pause_requested")
                    if mc == "abort_requested":
                        return "MASK_ABORTED"
                    if mc == "human_requested":
                        human_instruction = "您已主动请求人工接管，请在业务页处理完成后点击「我已完成，继续执行」"
                        return "WAITING_HUMAN"
                    return "MASK_PAUSED"
                return str(scan_obj.get("status") or "SCAN_FAILED").upper()

            def _extract_pager(scan_obj: dict[str, Any]) -> dict[str, Any]:
                raw_p = scan_obj.get("pager")
                pager = raw_p if isinstance(raw_p, dict) else {}
                cur = pager.get("current")
                pc = pager.get("pageCount")
                tr = pager.get("totalRows")
                ns_val = pager.get("nextState") or scan_obj.get("nextButtonState") or "unknown"
                cc = pager.get("candidateCount")
                return {
                    "has_pager": isinstance(raw_p, dict),
                    "current": cur if isinstance(cur, int) and not isinstance(cur, bool) and cur >= 1 else None,
                    "pageCount": pc if isinstance(pc, int) and not isinstance(pc, bool) and pc >= 1 else None,
                    "totalRows": tr if isinstance(tr, int) and not isinstance(tr, bool) and tr >= 0 else None,
                    "nextState": str(ns_val),
                    "candidateCount": cc if isinstance(cc, int) and not isinstance(cc, bool) else None,
                    "busy": bool(pager.get("busy")),
                    "tableRef": pager.get("tableRef") if isinstance(pager.get("tableRef"), str) else None,
                    "queryRef": pager.get("queryRef") if isinstance(pager.get("queryRef"), str) else None,
                }

            max_pages = int(step.get("max_pages") or DEFAULT_MAX_PAGES)
            max_rows = int(step.get("max_rows") or DEFAULT_MAX_ROWS)
            row_limit = sample_limit if execution_mode == "sample_trial" else max_rows
            page_limit = 1 if dry_run else max_pages

            scope_name = (
                "current_page"
                if (dry_run or not is_next_button)
                else ("sample" if execution_mode == "sample_trial" else "all_pages")
            )
            trav: dict[str, Any] = {
                "scope": scope_name,
                "state": "pending",
                "confirmed_pages": 0,
                "last_page": None,
                "expected_rows": None,
                "distinct_keys": 0 if key_col_refs else None,
                "reason": None,
            }
            traversal[step_id] = trav

            seen_distinct_keys: set[str] = set()
            confirmed_page_num: int | None = None
            initial_table_ref: str | None = None
            initial_query_ref: str | None = None
            rows_mutated_this_run = 0
            attempted_in_run: set[str] = set()
            max_page_iterations = max(_MAX_RESCANS_PER_PAGE, row_limit * 2 + 50)
            prefetched_scan: dict[str, Any] | None = None

            def _stop_trav(state_val: str, reason_code: str) -> tuple[bool, str]:
                nonlocal stop_reason
                trav["state"] = state_val
                trav["reason"] = reason_code
                stop_reason = reason_code
                return False, reason_code

            def _check_pager_conflicts(p_info: dict[str, Any], *, expected_total_before_turn: int | None = None) -> str | None:
                nonlocal initial_table_ref, initial_query_ref
                if p_info["tableRef"]:
                    if initial_table_ref is None:
                        initial_table_ref = p_info["tableRef"]
                    elif p_info["tableRef"] != initial_table_ref:
                        return "COLLECTION_SCOPE_MISMATCH"
                if p_info["queryRef"]:
                    if initial_query_ref is None:
                        initial_query_ref = p_info["queryRef"]
                    elif p_info["queryRef"] != initial_query_ref:
                        return "COLLECTION_SCOPE_MISMATCH"
                if expected_total_before_turn is not None and p_info["totalRows"] is not None:
                    if p_info["totalRows"] != expected_total_before_turn:
                        return "COLLECTION_SNAPSHOT_CHANGED"
                cur = p_info["current"]
                pc = p_info["pageCount"]
                ns_val = p_info["nextState"]
                if cur is not None and pc is not None:
                    if cur == pc and ns_val == "enabled":
                        return "COLLECTION_TOTAL_CONFLICT"
                    if cur < pc and ns_val == "disabled":
                        return "COLLECTION_TOTAL_CONFLICT"
                return None

            if read_page:
                mode = pagination["mode"]
                route = ReadTraversal(mode, max_pages, max_rows, self._check_access, self.clock_fn, self.sleep_fn)

                def scan_page() -> Page:
                    route.check()
                    scan = self.driver.scan_table(tab_id, _scan_payload())
                    if (
                        not isinstance(scan, dict) or not scan.get("ok")
                        or not scan.get("pageId") or not scan.get("tableInstance")
                    ):
                        raise WorkbenchError(409, "READ_PAGE_INCOMPLETE", "无法核对表格身份")
                    rows = scan.get("rows")
                    pager = scan.get("pager") or {}
                    if (
                        not isinstance(rows, list) or type(scan.get("rowCount")) is not int
                        or scan["rowCount"] != len(rows) or len(rows) > max_rows
                        or scan.get("truncated") or scan.get("duplicateKeysDetected") is not False
                        or not isinstance(pager, dict) or pager.get("busy") or not scan.get("pageUrl")
                    ):
                        raise WorkbenchError(409, "READ_PAGE_INCOMPLETE", "当前页不完整")
                    seen: set[str] = set()
                    for idx, row in enumerate(rows):
                        if not isinstance(row, dict) or not isinstance(row.get("cells"), dict):
                            raise WorkbenchError(409, "READ_PAGE_INCOMPLETE", "行数据格式不完整")
                        cells = row["cells"]
                        if contract:
                            period = cells.get(step["filter"]["column_ref"])
                            if not isinstance(period, str) or not re.fullmatch(r"[1-9][0-9]{3}-(0[1-9]|1[0-2])", period):
                                raise WorkbenchError(409, "ORDER_CHECK_SCOPE", "Unverified business month")
                        parts = [cells.get(ref) for ref in key_col_refs]
                        if (
                            type(row.get("domIndex")) is not int or row["domIndex"] != idx
                            or row.get("tableInstance") != scan["tableInstance"]
                            or not parts or any(not isinstance(part, str) for part in parts)
                            or row.get("cellMissing") or set(cells) != set(step_cols)
                            or any(not isinstance(v, str) or not v.strip() for v in cells.values())
                            or any("|" in part or re.search(r"[*…]|•{2}|[.]{3}", part) for part in parts)
                            or row.get("rawKey") != "|".join(parts) or row["rawKey"] in seen
                        ):
                            raise WorkbenchError(409, "READ_PAGE_INCOMPLETE", "当前页行键或筛选列不完整")
                        seen.add(row["rawKey"])
                    signature = digest([scan["pageId"], scan["pageUrl"], pager.get("current"), rows])
                    if paging:
                        return Page.from_scan(scan, signature)
                    return Page(signature, rows, {}, 1, 1, len(rows), "")

                def preview_turn() -> Page | None:
                    try:
                        return scan_page()
                    except WorkbenchError as exc:
                        if exc.code == "READ_PAGE_INCOMPLETE":
                            return None
                        raise

                def send_turn(receipt: dict[str, str]) -> dict[str, Any]:
                    payload = {**_scan_payload(), **receipt, "op": "browser.turn_read_page", "dryRun": False}
                    route.check()
                    return self.driver.exec_step(tab_id, payload)

                try:
                    live = scan_page()
                    first_digest = live.signature
                    if page_preview and first_digest != page_preview["page_digest"]:
                        return _stop_trav("blocked", "READ_PAGE_CHANGED")
                    matched: dict[str, tuple[str, int]] = {}
                    first_output = None
                    page_number = 1
                    observed_pages = []
                    while True:
                        offset = route.accept(live, page_number) if paging else 0
                        rows = live.rows
                        if contract:
                            observed_pages.append({"rows": len(rows) - offset, "digest": live.signature})
                        counters["pages_scanned"] += 1
                        counters["rows_seen"] += len(rows) - offset
                        trav.update(confirmed_pages=page_number, distinct_keys=counters["rows_seen"], last_page=page_number)
                        for position, row in enumerate(rows):
                            route.check()
                            verdict = evaluate_condition(step["filter"], cells=row["cells"], inputs=run_inputs)
                            if verdict == "false" and position < offset:
                                continue
                            if verdict == "false":
                                counters["skipped_condition"] += 1
                                continue
                            if verdict != "true":
                                return _stop_trav("blocked", "READ_PAGE_INCOMPLETE")
                            key = _hmac_row_key(namespace, row["rawKey"])
                            label = _row_display_label(row["rawKey"], key)
                            if position >= offset:
                                matched[key] = (label, page_number)
                                counters["matched"] += 1
                            prior = (page_values.get(key), page_targets.get(key))
                            ok, error, _ = run_step_list(
                                step["body"], row_cells=row["cells"], row_ctx=bind_row(row), row_hash=key,
                                row_label=label, row_boundary=False, parent_path=(step_id,),
                            )
                            if position < offset and prior != (page_values.get(key), page_targets.get(key)):
                                return _stop_trav("blocked", "READ_PAGE_CHANGED")
                            if not ok or key not in page_values:
                                counters["failed"] += 1
                                return _stop_trav("blocked", error or "READ_PAGE_INCOMPLETE")
                        if page_number == 1:
                            first_output = digest([page_values, page_targets])
                            if page_preview and page_preview["output_digest"] != first_output:
                                return _stop_trav("blocked", "READ_PAGE_CHANGED")
                        if scan_page().signature != live.signature:
                            return _stop_trav("blocked", "READ_PAGE_CHANGED")
                        if dry_run or page_number == live.pages:
                            break
                        live = route.advance(live, send_turn, preview_turn)
                        page_number += 1

                    route.check()
                    for index, (key, (label, number)) in enumerate(matched.items()):
                        if paging and index and index % 50 == 0:
                            route.check()
                        if not dry_run:
                            append_extracted_record(step["body"][0], page_values[key], [], {}, label, scope_key_e=key)
                            counters["succeeded"] += 1
                        ledger.append({
                            "step_id": step_id, "page_index": number, "row_key_hash": key, "display_label": label,
                            "phase": "final", "filter_result": "true", "readonly": True, "mutated": False,
                            "outcome": "dry_run_matched" if dry_run else "succeeded",
                        })
                    route.check()
                    receipt = {"scope": "current_page", "rows": counters["rows_seen"], "matched": len(matched)}
                    if paging:
                        receipt.update(
                            scope=mode, pages=page_number, expected_rows=live.total, expected_pages=live.pages,
                            verified=not dry_run, max_pages=max_pages, max_rows=max_rows,
                        )
                        if contract:
                            if self.order_source:
                                contract["orders"] = {k: self.order_source[k] for k in ("app", "entity", "as_of", "count")}
                            receipt["check"] = contract
                        trav.update(scope="first_page" if dry_run else "all_pages", expected_rows=live.total)
                    state.update(
                        read_completed_at=datetime.now(timezone.utc).isoformat(timespec="microseconds"),
                        page_digest=first_digest, output_digest=first_output, read_binding=digest(self.application_binding),
                        **({"read_export_digest": digest(list(extracted_by_output_id.values()))} if not dry_run else {}),
                        read_page=receipt,
                    )
                    if paging and contract:
                        state["source_app"] = self.application_binding["app_id"]
                        state["check_pages"] = observed_pages
                        state["check_seal"] = source_seal(state)
                    reason = "READ_SCOPE_VERIFIED" if paging and not dry_run else "CURRENT_PAGE_COMPLETED"
                    trav.update(state="exhausted" if not paging or not dry_run else "preview", reason=reason)
                    return True, None
                except PageStop as exc:
                    return _stop_trav("blocked", str(exc))
                except WorkbenchError as exc:
                    if exc.code == "READ_PAGE_INCOMPLETE":
                        return _stop_trav("blocked", exc.code)
                    raise

            for page_idx in range(1, page_limit + 1):
                counters["pages_scanned"] += 1
                rescan_count = 0
                finished_current_page = False
                last_stable_scan: dict[str, Any] | None = None
                last_stable_keys: frozenset[str] = frozenset()

                if use_mask:
                    self._safe_set_mask(tab_id, {
                        "mode": "active",
                        "statusText": f"WorkPal 正在执行「{document.get('name', '自动化流程')}」",
                        "progress": {
                            "page": page_idx,
                            "maxPages": page_limit,
                            "succeeded": counters["succeeded"],
                            "skipped": counters["skipped_condition"] + counters["skipped_already_done"],
                            "issues": counters["failed"] + counters["uncertain"] + counters["unknown_outcome"],
                        },
                    })

                while rescan_count < max_page_iterations:
                    rescan_count += 1
                    self._check_access()
                    if prefetched_scan is not None:
                        scan = prefetched_scan
                        prefetched_scan = None
                    else:
                        scan = self.driver.scan_table(tab_id, _scan_payload())
                    if not scan.get("ok"):
                        err_scan = _translate_scan_error(scan)
                        return _stop_trav("blocked", err_scan)

                    rows = scan.get("rows") or []
                    if scan.get("duplicateKeysDetected"):
                        return _stop_trav("blocked", "ROW_KEY_COLLISION")

                    if not dry_run:
                        if len({r.get("rawKey") for r in rows}) != len(rows):
                            return _stop_trav("blocked", "ROW_KEY_COLLISION")
                        for record in rows:
                            parts = [(record.get("cells") or {}).get(ref) for ref in key_col_refs]
                            if any(
                                not isinstance(p, str) or not p.strip() or "|" in p or re.search(r"[*…]|•{2}|[.]{3}", p)
                                for p in parts
                            ):
                                return _stop_trav("blocked", "ROW_KEY_MISSING")
                            if "|".join(parts) != record.get("rawKey"):
                                return _stop_trav("blocked", "ROW_KEY_MISSING")

                    p_info = _extract_pager(scan)
                    page_key_hashes = frozenset(_hmac_row_key(namespace, r.get("rawKey", "")) for r in rows)
                    seen_distinct_keys.update(page_key_hashes)
                    if key_col_refs:
                        trav["distinct_keys"] = len(seen_distinct_keys)
                    if p_info["totalRows"] is not None and trav["expected_rows"] is None:
                        trav["expected_rows"] = p_info["totalRows"]
                    if trav["confirmed_pages"] == 0:
                        if scope_name == "all_pages" and p_info["current"] is not None and p_info["current"] != 1:
                            return _stop_trav("blocked", "COLLECTION_START_REQUIRED")
                        conflict = _check_pager_conflicts(p_info)
                        if conflict:
                            return _stop_trav("blocked", conflict)
                        trav["confirmed_pages"] = 1
                        confirmed_page_num = p_info["current"]
                        trav["last_page"] = p_info["current"]

                    last_stable_scan = scan
                    last_stable_keys = page_key_hashes

                    # Dry-run: evaluate every row on current page without mutating, then highlight matched/uncertain rows
                    if dry_run:
                        matched_indices: list[int] = []
                        uncertain_indices: list[int] = []
                        for row in rows:
                            counters["rows_seen"] += 1
                            rk_hash = _hmac_row_key(namespace, row.get("rawKey", ""))
                            label = _row_display_label(row.get("rawKey", ""), rk_hash)
                            cells = row.get("cells") or {}
                            missing = set(row.get("cellMissing") or [])
                            row_ctx = bind_row(row)
                            if step.get("filter") is not None:
                                verdict = evaluate_condition(
                                    step["filter"],
                                    cells=cells,
                                    cell_missing=missing,
                                    variables=variables,
                                    inputs=run_inputs,
                                    probe_element=lambda tr, wr, vis, en: probe_element(tr, wr, vis, en, row_ctx),
                                )
                            else:
                                verdict = "true"
                            if verdict == "true":
                                counters["matched"] += 1
                                matched_indices.append(row["domIndex"])
                                ledger.append({
                                    "step_id": step_id, "page_index": page_idx,
                                    "row_key_hash": rk_hash, "display_label": label,
                                    "phase": "final", "filter_result": "true",
                                    "outcome": "dry_run_matched", "mutated": False,
                                })
                            elif verdict == "unknown":
                                counters["uncertain"] += 1
                                uncertain_indices.append(row["domIndex"])
                                ledger.append({
                                    "step_id": step_id, "page_index": page_idx,
                                    "row_key_hash": rk_hash, "display_label": label,
                                    "phase": "final", "filter_result": "unknown",
                                    "outcome": "uncertain", "mutated": False,
                                    "error_code": "CONDITION_UNKNOWN",
                                })
                            else:
                                counters["skipped_condition"] += 1
                                ledger.append({
                                    "step_id": step_id, "page_index": page_idx,
                                    "row_key_hash": rk_hash, "display_label": label,
                                    "phase": "final", "filter_result": "false",
                                    "outcome": "skipped_condition", "mutated": False,
                                })
                        # Paint highlight boxes on the live page for visual Dry-Run feedback
                        self.driver.scan_table(tab_id, {
                            "expectedOrigin": expected_origin,
                            "tableStrategies": effective_strategies(step["table_ref"]),
                            "rowStrategies": effective_strategies(step["row_ref"]),
                            "columns": {},
                            "highlightPlan": {
                                "matchedDomIndices": matched_indices,
                                "uncertainDomIndices": uncertain_indices,
                            },
                        })
                        trav["state"] = "exhausted"
                        trav["reason"] = "CURRENT_PAGE_COMPLETED"
                        return True, None

                    # Live / sample_trial mode: evaluate non-mutating skips in place within the current scan,
                    # and only re-scan after dispatching a matched row (preserves shrink_on_mutate cleanly
                    # while avoiding redundant IPC bridge scans for skipped rows).
                    next_matched: tuple[dict[str, Any], str, str, dict[str, Any], set[str], dict[str, Any]] | None = None
                    for row in rows:
                        rk_hash = _hmac_row_key(namespace, row.get("rawKey", ""))
                        if batch and rk_hash not in (pending_approved or set()):
                            continue
                        if rk_hash in attempted_in_run:
                            continue
                        if ledger.is_processed(rk_hash):
                            if rescan_count == 1:
                                counters["skipped_already_done"] += 1
                            continue
                        counters["rows_seen"] += 1
                        label = _row_display_label(row.get("rawKey", ""), rk_hash)
                        cells = row.get("cells") or {}
                        missing = set(row.get("cellMissing") or [])
                        row_ctx = bind_row(row)

                        if step.get("filter") is not None:
                            verdict = evaluate_condition(
                                step["filter"],
                                cells=cells,
                                cell_missing=missing,
                                variables=variables,
                                inputs=run_inputs,
                                probe_element=lambda tr, wr, vis, en: probe_element(tr, wr, vis, en, row_ctx),
                            )
                        else:
                            verdict = "true"

                        if verdict == "false":
                            counters["skipped_condition"] += 1
                            ledger.append({
                                "step_id": step_id, "page_index": page_idx,
                                "row_key_hash": rk_hash, "display_label": label,
                                "phase": "final", "filter_result": "false",
                                "outcome": "skipped_condition", "mutated": False,
                            })
                            continue

                        if verdict == "unknown":
                            counters["uncertain"] += 1
                            ledger.append({
                                "step_id": step_id, "page_index": page_idx,
                                "row_key_hash": rk_hash, "display_label": label,
                                "phase": "final", "filter_result": "unknown",
                                "outcome": "uncertain", "mutated": False,
                                "error_code": "CONDITION_UNKNOWN",
                            })
                            continue

                        next_matched = (row, rk_hash, label, cells, missing, row_ctx)
                        break

                    if next_matched is None:
                        finished_current_page = True
                        break

                    row, rk_hash, label, cells, missing, row_ctx = next_matched

                    if rows_mutated_this_run >= row_limit:
                        return _stop_trav("limited", "MAX_ROWS_REACHED")
                    if batch and not _row_snapshot_eq(row, batch.rows[rk_hash]["raw"]):
                        return _stop_trav("blocked", "PRECONDITION_CHANGED")
                    attempted_in_run.add(rk_hash)
                    counters["matched"] += 1
                    is_readonly_table_loop = admission_category == "strict_readonly" and batch is None
                    if is_readonly_table_loop:
                        ok_body, err_body, _ = run_step_list(
                            step["body"], row_cells=cells, row_missing=missing, row_ctx=row_ctx, row_label=label,
                            row_hash=rk_hash, row_boundary=False, parent_path=(step_id,),
                        )
                        ledger.append({
                            "step_id": step_id, "page_index": page_idx,
                            "row_key_hash": rk_hash, "display_label": label,
                            "phase": "final", "filter_result": "true", "readonly": True,
                            "outcome": "succeeded" if ok_body else "failed",
                            "mutated": False, "error_code": err_body,
                        })
                        if ok_body:
                            counters["succeeded"] += 1
                            rows_mutated_this_run += 1
                            if rows_mutated_this_run >= row_limit and execution_mode == "sample_trial":
                                return _stop_trav("limited", "SAMPLE_LIMIT_REACHED")
                            continue
                        counters["failed"] += 1
                        if (
                            err_body in _SCOPE_STOP_CODES
                            or err_body in {"WAITING_HUMAN", "HEAL_SUGGESTED", "MASK_INTERRUPTED", "MASK_ABORTED", "MASK_PAUSED", "EXTRACT_PROTOCOL_INVALID", "STALE_ACTION_RECEIPT"}
                            or step.get("on_row_error") in {"abort", "pause_human"}
                        ):
                            return _stop_trav("blocked", err_body or "EXTRACT_FAILED")
                        continue
                    dispatch(step_id, rk_hash, label, page_idx)
                    t0 = time.monotonic()
                    try:
                        ok_body, err_body, mutated = run_step_list(
                            step["body"], row_cells=cells, row_missing=missing, row_ctx=row_ctx, row_label=label,
                            row_hash=rk_hash, row_boundary=True, parent_path=(step_id,),
                        )
                    except Exception:
                        counters["unknown_outcome"] += 1
                        ledger.append({
                            "step_id": step_id, "page_index": page_idx,
                            "row_key_hash": rk_hash, "display_label": label,
                            "phase": "final", "filter_result": "true",
                            "outcome": "unknown_outcome", "mutated": True,
                            "error_code": "DISPATCH_EXCEPTION",
                            "duration_ms": int((time.monotonic() - t0) * 1000),
                        })
                        return _stop_trav("blocked", "DISPATCH_EXCEPTION")

                    post_assert_status = "not_configured"
                    if ok_body and step.get("post_assert") is not None:
                        # Re-scan this row's live state after mutation for accurate post_assert
                        verify_scan = self.driver.scan_table(tab_id, {
                            "expectedOrigin": expected_origin,
                            "tableStrategies": effective_strategies(step["table_ref"]),
                            "rowStrategies": effective_strategies(step["row_ref"]),
                            "columns": step_cols,
                            "keyColumnRefs": key_col_refs,
                        })
                        live_row = next(
                            (r for r in (verify_scan.get("rows") or []) if _hmac_row_key(namespace, r.get("rawKey", "")) == rk_hash),
                            None,
                        )
                        if (
                            not verify_scan.get("ok") or verify_scan.get("duplicateKeysDetected")
                            or verify_scan.get("tableInstance") != row_ctx["tableInstance"]
                        ):
                            ok_body = False
                            err_body = "ROW_VERIFICATION_UNAVAILABLE"
                            post_assert_status = "unknown"
                        elif live_row is None:
                            post_assert_status = "missing"
                            if not batch:
                                ok_body = False
                                err_body = "ROW_VERIFICATION_UNAVAILABLE"
                        else:
                            pa_ctx = bind_row(live_row)
                            pa_val = evaluate_condition(
                                step["post_assert"],
                                cells=live_row.get("cells") or {},
                                cell_missing=set(live_row.get("cellMissing") or []),
                                variables=variables,
                                inputs=run_inputs,
                                probe_element=lambda tr, wr, vis, en: probe_element(tr, wr, vis, en, pa_ctx),
                            )
                            if pa_val == "true":
                                post_assert_status = "passed"
                            else:
                                ok_body = False
                                err_body = "POST_ASSERT_FAILED"
                                post_assert_status = f"failed:{pa_val}"

                    elapsed_ms = int((time.monotonic() - t0) * 1000)
                    succeeded, should_stop, stop_code = finalize_row_outcome(
                        step=step, step_id=step_id, page_index=page_idx, rk_hash=rk_hash, label=label,
                        ok_body=ok_body, err_body=err_body, mutated=mutated,
                        post_assert_status=post_assert_status, elapsed_ms=elapsed_ms,
                    )
                    if succeeded:
                        rows_mutated_this_run += 1
                    elif should_stop:
                        return _stop_trav("blocked", stop_code or "ROW_FAILED")

                    if rows_mutated_this_run >= row_limit and execution_mode == "sample_trial":
                        trav["state"] = "exhausted"
                        trav["reason"] = "SAMPLE_LIMIT_REACHED"
                        stop_reason = "SAMPLE_LIMIT_REACHED"
                        return True, None

                if not finished_current_page:
                    return _stop_trav("limited", "RESCAN_LIMIT_REACHED")

                # End of current page -> explicit termination or single verified page transition
                if not is_next_button or next_spec is None:
                    trav["state"] = "exhausted"
                    trav["reason"] = "CURRENT_PAGE_COMPLETED"
                    return True, None

                end_pager = _extract_pager(last_stable_scan or {})
                end_conflict = _check_pager_conflicts(end_pager)
                if end_conflict:
                    return _stop_trav("blocked", end_conflict)

                next_state = end_pager["nextState"]
                if next_state == "ambiguous" or (end_pager["candidateCount"] is not None and end_pager["candidateCount"] > 1):
                    return _stop_trav("blocked", "PAGER_AMBIGUOUS")

                if next_state == "disabled":
                    if (
                        scope_name == "all_pages" and trav["expected_rows"] is not None
                        and trav["distinct_keys"] is not None and trav["distinct_keys"] < trav["expected_rows"]
                    ):
                        return _stop_trav("blocked", "PAGES_MISSING")
                    if (
                        trav["expected_rows"] is not None
                        and trav["distinct_keys"] is not None
                        and trav["distinct_keys"] > trav["expected_rows"]
                    ):
                        return _stop_trav("blocked", "COLLECTION_TOTAL_CONFLICT")
                    trav["state"] = "exhausted"
                    trav["reason"] = "LAST_PAGE_CONFIRMED"
                    return True, None

                if next_state == "missing":
                    has_last_page_proof = (
                        end_pager["current"] is not None
                        and end_pager["pageCount"] is not None
                        and end_pager["current"] == end_pager["pageCount"]
                        and (trav["expected_rows"] is None or trav["distinct_keys"] == trav["expected_rows"])
                    )
                    if has_last_page_proof:
                        trav["state"] = "exhausted"
                        trav["reason"] = "LAST_PAGE_CONFIRMED"
                        return True, None
                    known_remaining = (
                        (end_pager["current"] is not None and end_pager["pageCount"] is not None
                         and end_pager["current"] < end_pager["pageCount"])
                        or (trav["expected_rows"] is not None and trav["distinct_keys"] is not None
                            and trav["distinct_keys"] < trav["expected_rows"])
                    )
                    return _stop_trav("blocked", "PAGES_MISSING" if known_remaining else "PAGER_NOT_FOUND")

                if next_state != "enabled":
                    return _stop_trav("blocked", "PAGER_NOT_FOUND")

                if page_idx >= page_limit:
                    return _stop_trav("limited", "PAGE_LIMIT_REACHED")

                # Dispatch Next click AT MOST ONCE, then poll read-only until page + key set stabilize.
                pre_turn_total = end_pager["totalRows"]
                self._check_access()
                turn_res = self.driver.exec_step(tab_id, {
                    "op": "browser.click",
                    "strategies": effective_strategies(next_ref),
                    "dryRun": False,
                    "expectedOrigin": expected_origin,
                })
                if not turn_res.get("ok"):
                    raw_err = str(turn_res.get("status") or "").lower()
                    if raw_err == "mask_interrupted":
                        return _stop_trav("blocked", _translate_scan_error(turn_res))
                    mapped_err = (
                        "WORKBENCH_TARGET_UNVERIFIED"
                        if raw_err in {"not_found", "ambiguous", "scope_missing", "scope_ambiguous"}
                        else "PAGER_ACTION_FAILED"
                    )
                    return _stop_trav("blocked", mapped_err)

                throttle_s = min(
                    max(
                        int(pagination.get("min_page_turn_interval_ms") or 0),
                        int(pagination.get("wait_after_ms") or 0),
                    ),
                    2000,
                ) / 1000.0
                if throttle_s > 0:
                    self.sleep_fn(throttle_s)

                deadline = self.clock_fn() + _PAGE_TRANSITION_TIMEOUT_S
                transition_state: dict[str, Any] = {}
                before_turn = {
                    "page": confirmed_page_num, "keys": sorted(last_stable_keys),
                    "seenKeys": seen_distinct_keys, "query": initial_query_ref,
                }
                stabilized_scan: dict[str, Any] | None = None
                stabilized_pager: dict[str, Any] | None = None

                while True:
                    self._check_access()
                    probe = self.driver.scan_table(tab_id, _scan_payload())
                    if not probe.get("ok"):
                        return _stop_trav("blocked", _translate_scan_error(probe))
                    if probe.get("duplicateKeysDetected"):
                        return _stop_trav("blocked", "ROW_KEY_COLLISION")
                    p_probe = _extract_pager(probe)
                    probe_rows = probe.get("rows") or []
                    probe_keys = frozenset(_hmac_row_key(namespace, r.get("rawKey", "")) for r in probe_rows)

                    transition = classify_page_transition(before_turn, {
                        "page": p_probe["current"], "keys": sorted(probe_keys),
                        "busy": p_probe["busy"], "query": p_probe["queryRef"],
                    }, transition_state)
                    if transition["decision"] == "blocked":
                        return _stop_trav("blocked", transition["reason"])
                    if transition["decision"] == "advanced":
                        stabilized_scan = probe
                        stabilized_pager = p_probe
                        break

                    if self.clock_fn() >= deadline:
                        return _stop_trav("blocked", "NO_PAGE_PROGRESS")
                    self.sleep_fn(_PAGE_POLL_INTERVAL_S)

                assert stabilized_scan is not None and stabilized_pager is not None
                if (
                    confirmed_page_num is not None
                    and stabilized_pager["current"] is not None
                    and stabilized_pager["current"] != confirmed_page_num + 1
                ):
                    return _stop_trav("blocked", "COLLECTION_PAGE_GAP")

                post_conflict = _check_pager_conflicts(stabilized_pager, expected_total_before_turn=pre_turn_total)
                if post_conflict:
                    return _stop_trav("blocked", post_conflict)

                # Update confirmed progress ONLY after page number and row key set stabilized continuously.
                trav["confirmed_pages"] += 1
                confirmed_page_num = stabilized_pager["current"]
                trav["last_page"] = stabilized_pager["current"]
                prefetched_scan = stabilized_scan

            return _stop_trav("limited", "PAGE_LIMIT_REACHED")

        ok_all = False
        err_all: str | None = None
        try:
            if not dry_run and has_fields and isinstance(self.driver, ElectronAutomationBridgeClient) and (
                not self.driver.supports_field_receipts()
            ):
                err_all = "FIELD_CONTEXT_MISSING"
            else:
                ok_all, err_all, _ = run_step_list(body["steps"])
            if ok_all and batch and any(
                ledger.latest_by_key.get(key, {}).get("outcome") != "succeeded" for key in batch.manifest["approved"]
            ):
                ok_all, err_all = False, "BATCH_INCOMPLETE"
            if ok_all and readback:
                ok_all, err_all = False, "FIELD_READBACK_REQUIRED"
            if not ok_all and err_all:
                stop_reason = err_all
        except (OSError, WorkbenchError):
            ok_all, err_all = False, "PERSISTENCE_OR_ACCESS_STOP"
            if read_page or (batch and batch.contract.purchase):
                stop_reason = err_all
        finally:
            if use_mask:
                if err_all in {"WAITING_HUMAN", "HEAL_SUGGESTED"} or stop_reason in {"WAITING_HUMAN", "HEAL_SUGGESTED"}:
                    self._safe_set_mask(tab_id, {
                        "mode": "paused_human",
                        "statusText": (
                            "检测到控件定位漂移，请在工作台确认候选定位后继续"
                            if (err_all == "HEAL_SUGGESTED" or stop_reason == "HEAL_SUGGESTED")
                            else (human_instruction or "已暂停交人工处理，完成后请回到工作台点击继续")
                        ),
                    })
                else:
                    self._safe_set_mask(tab_id, {"mode": "off"})

        final_status, stop_reason = decide_run_status(
            ok_all=ok_all,
            err_all=err_all,
            stop_reason=stop_reason,
            execution_mode=execution_mode,
            counters=counters,
            traversal=traversal or None,
        )

        if required_fields or readback:
            state["pending_field_row"] = pending_row
            state["pending_field_ids"] = list(dict.fromkeys([*required_fields, *readback]))
        else:
            state.pop("pending_field_ids", None)
            state.pop("pending_field_row", None)
        if final_status == "completed" and state.get("observation") and not dry_run and not experience:
            state["experience_output"] = digest(list(extracted_by_output_id.values()))
            state["learning_fields"] = selectors(document)
        state["status"] = final_status
        state["counters"] = counters
        if traversal:
            state["traversal"] = traversal
        state["stop_reason"] = stop_reason
        state["human_instruction"] = human_instruction
        state["active_heal"] = None if (counters.get("unknown_outcome") or final_status == "aborted") else active_heal
        if last_heal_failure is not None:
            state["last_heal_failure"] = last_heal_failure
        state["recovery_budget_used"] = run_budget.export_usage()
        state["pending_pause_step_id"] = pending_pause_step_id
        state["completed_pause_steps"] = sorted(completed_pause_steps)
        state["error"] = None if ok_all else {"code": stop_reason or "RUN_FAILED"}
        state["ledger_seq"] = ledger.seq
        try:
            self.run_store.save_state(run_id, state)
        except OSError:
            return {**self.snapshot_result(run_id, namespace), "status": "paused", "stop_reason": "CHECKPOINT_FAILED"}

        # Record trial evidence for successful dry_run / sample_trial so preflight can verify it
        if (
            final_status == "completed" and execution_mode in {"dry_run", "sample_trial"}
            and not counters.get("unverified_waits") and not counters.get("uncertain") and self.evidence_store is not None
        ):
            rev_num = int(document["revision"]["flow_ref"]["revision"])
            use_rev_evidence = draft_id is not None or use_binding_evidence
            self.evidence_store.record(
                definition_digest=def_digest,
                execution_mode=execution_mode,
                run_id=run_id,
                counters=counters,
                draft_id=draft_id if use_rev_evidence else None,
                revision=rev_num if use_rev_evidence else None,
                binding_digest=binding_digest if use_rev_evidence else None,
            )

        return self.snapshot_result(run_id, namespace)
