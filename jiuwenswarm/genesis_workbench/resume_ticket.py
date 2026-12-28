# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Turn-scoped target-form inspection receipts and session-scoped CrossTabResumeTicket store (Phase 2).

Provides two cohesive, zero-overengineering primitives:
1. ``PendingFormInspect`` / ``FormInspectReceipt`` / ``InspectedTargetForm``:
   Mirrors ``PendingTabOpen`` so Python can ask the desktop renderer to invoke Electron's
   authoritative ``workbench:inspect-page(tabId)`` (minting ``entry.fillGuards[uuid]`` and
   tagging ``[data-genesis-field-id]``), cache ``fill_guard`` strictly server-side (never
   exposed to LLMs), and validate model-proposed ``fill_plan`` ``field_id``s.
2. ``CrossTabResumeStore`` / ``CrossTabResumeTicket``:
   Lightweight in-memory session-scoped resume ticket (TTL 30m, one-time atomic consume,
   ``nav_token`` and ``user_prompt`` cross-bound) referencing already-persisted immutable
   ``ds_*`` datasets by ``records_sha256`` so paused multi-tab collection skips Stage-1
   re-planning drift and avoids re-scraping earlier systems.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from dataclasses import dataclass, field
import re
import secrets
import time
from typing import Any, Callable, Iterable, Literal
import uuid

from pydantic import BaseModel, ConfigDict, Field

from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.tab_opening import TAB_ID_PATTERN, safe_tab_url_path

RESUME_TICKET_PATTERN = r"^ctrt_[a-f0-9]{24}$"
FORM_INSPECT_ID_PATTERN = r"^wbi_[a-f0-9]{32}$"

_RESUME_TICKET_RE = re.compile(RESUME_TICKET_PATTERN)
_FORM_INSPECT_ID_RE = re.compile(FORM_INSPECT_ID_PATTERN)

_RESUME_TICKET_TTL_S = 30 * 60.0
_MAX_RESUME_TICKETS_PER_SESSION = 8
FORM_INSPECT_TIMEOUT_S = 15.0

_SECRET_FORM_FIELD_RE = re.compile(
    r"(password|passwd|pwd|secret|token|pin|cvv|passcode|密码|口令|密钥)",
    re.IGNORECASE,
)


class FormInspectField(BaseModel):
    """Sanitized form control descriptor reported by Electron ``inspectPage``."""

    model_config = ConfigDict(extra="ignore")

    fieldId: str = Field(min_length=1, max_length=64)
    tag: str = Field(default="input", max_length=32)
    inputType: str = Field(default="text", max_length=32)
    name: str = Field(default="", max_length=80)
    label: str = Field(default="", max_length=80)
    placeholder: str = Field(default="", max_length=120)
    required: bool = False
    disabled: bool = False
    currentValue: str = Field(default="", max_length=300)
    options: list[dict[str, str]] = Field(default_factory=list, max_length=40)


class FormInspectReceipt(BaseModel):
    """Reply from desktop renderer after running authoritative Electron ``inspectPage(tabId)``."""

    model_config = ConfigDict(extra="forbid")

    wb_session_id: str = Field(min_length=1, max_length=80)
    turn_id: str = Field(pattern=r"^wbt_[a-f0-9]{12}$")
    inspect_id: str = Field(pattern=FORM_INSPECT_ID_PATTERN)
    tab_id: str = Field(pattern=TAB_ID_PATTERN)
    url: str = Field(default="", max_length=2048)
    title: str = Field(default="", max_length=200)
    fill_guard: str | None = Field(default=None, max_length=80)
    forms: list[FormInspectField] = Field(default_factory=list, max_length=100)
    error: str | None = Field(
        default=None,
        pattern=r"^(FORM_INSPECT_FAILED|DESKTOP_REQUIRED|TAB_NOT_FOUND|TAB_BUSY|ORIGIN_MISMATCH)$",
    )


@dataclass(frozen=True)
class PendingFormInspect:
    """Turn-scoped pending RPC waiting for desktop Electron form inspection receipt."""

    turn_id: str
    inspect_id: str
    tab_id: str
    expected_origins: tuple[str, ...]
    future: asyncio.Future[FormInspectReceipt]

    @classmethod
    def create(cls, turn_id: str, tab_id: str, expected_origins: list[str]) -> PendingFormInspect:
        return cls(
            turn_id=turn_id,
            inspect_id=f"wbi_{uuid.uuid4().hex}",
            tab_id=tab_id,
            expected_origins=tuple(str(o).lower() for o in expected_origins if o),
            future=asyncio.get_running_loop().create_future(),
        )

    def resolve(self, receipt: FormInspectReceipt) -> bool:
        if (
            self.future.done()
            or (receipt.turn_id, receipt.inspect_id, receipt.tab_id)
            != (self.turn_id, self.inspect_id, self.tab_id)
        ):
            return False
        self.future.set_result(receipt)
        return True


@dataclass(frozen=True)
class InspectedTargetForm:
    """Server-side authoritative cache of one inspected target tab form (``fill_guard`` never sent to LLM)."""

    tab_id: str
    app_id: str
    app_name: str
    url: str
    url_path: str
    title: str
    fill_guard: str
    valid_field_ids: frozenset[str]
    forms_for_prompt: tuple[dict[str, Any], ...]
    inspected_at: float

    @classmethod
    def from_receipt(
        cls,
        receipt: FormInspectReceipt,
        *,
        app_id: str,
        app_name: str,
        now: float | None = None,
    ) -> InspectedTargetForm:
        """Build a scrubbed, model-safe target form cache entry from a verified Electron receipt."""
        valid_ids: list[str] = []
        prompt_forms: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for fld in receipt.forms[:60]:
            fid = fld.fieldId.strip()[:64]
            if not fid or fid in seen_ids:
                continue
            if (
                fld.inputType.lower() == "password"
                or _SECRET_FORM_FIELD_RE.search(fid)
                or _SECRET_FORM_FIELD_RE.search(fld.name)
                or _SECRET_FORM_FIELD_RE.search(fld.label)
            ):
                continue
            seen_ids.add(fid)
            valid_ids.append(fid)
            clean_options = [
                {
                    "value": str(opt.get("value") or "")[:100],
                    "text": str(opt.get("text") or "")[:100],
                }
                for opt in fld.options[:40]
                if isinstance(opt, dict)
            ]
            entry: dict[str, Any] = {
                "field_id": fid,
                "label": fld.label[:80] or fld.name[:80] or fid,
                "input_type": fld.inputType[:32],
                "required": bool(fld.required),
                "disabled": bool(fld.disabled),
            }
            if fld.name:
                entry["name"] = fld.name[:80]
            if fld.placeholder:
                entry["placeholder"] = fld.placeholder[:120]
            if fld.currentValue and not _SECRET_FORM_FIELD_RE.search(fld.currentValue):
                entry["current_value"] = fld.currentValue[:160]
            if clean_options:
                entry["options"] = clean_options
            prompt_forms.append(entry)
        return cls(
            tab_id=receipt.tab_id,
            app_id=app_id[:80],
            app_name=(app_name or app_id)[:80],
            url=receipt.url[:2048],
            url_path=safe_tab_url_path(receipt.url),
            title=receipt.title[:160],
            fill_guard=str(receipt.fill_guard or ""),
            valid_field_ids=frozenset(valid_ids),
            forms_for_prompt=tuple(prompt_forms),
            inspected_at=time.monotonic() if now is None else now,
        )

    def to_llm_payload(self) -> dict[str, Any]:
        """Return a strictly desensitized representation for the LLM (NEVER includes ``fill_guard``)."""
        return {
            "ok": True,
            "tab_id": self.tab_id,
            "app_id": self.app_id,
            "app_name": self.app_name,
            "url_path": self.url_path,
            "title": self.title,
            "form_count": len(self.forms_for_prompt),
            "forms": list(self.forms_for_prompt),
        }


@dataclass(frozen=True)
class CompletedTabStep:
    """Immutable pointer to one already-collected source dataset for mid-workflow resume."""

    step_index: int
    alias: str
    tab_id: str
    app_id: str
    app_name: str
    menu_path: tuple[str, ...]
    dataset_id: str
    records_sha256: str
    source_kind: str
    total_records: int
    columns: tuple[str, ...]
    column_labels: dict[str, str]
    coverage_status: str
    captured_at: str


@dataclass(frozen=True)
class WaitingTabStep:
    """Description of the exact paused step waiting for user confirmation/action."""

    step_index: int | None  # 0..len(tab_plans)-1 for collection steps; None for fill_target nav pause
    alias: str
    tab_id: str
    app_id: str
    app_name: str
    pause_kind: Literal["nav_choice", "manual_continue", "fill_target_nav"]
    nav_token: str | None = None
    delegate_binding_id: str | None = None
    delegate_source: str | None = None
    delegate_selection: str | None = None
    policy_digest: str | None = None


@dataclass
class CrossTabResumeTicket:
    """Session-scoped one-time resume ticket pinning completed datasets and validated TaskIntent."""

    ticket_id: str
    session_id: str
    owner_key: str
    exec_mode: str
    original_prompt: str
    intent_dump: dict[str, Any]
    resolved_tabs: tuple[tuple[str, str, str], ...]
    completed_steps: tuple[CompletedTabStep, ...]
    waiting_step: WaitingTabStep
    created_at: float = field(default_factory=time.monotonic)
    consumed: bool = False


class CrossTabResumeStore:
    """In-memory session store for one-time ``CrossTabResumeTicket`` instances (TTL 30m, LRU max 8)."""

    def __init__(
        self,
        *,
        ttl_s: float = _RESUME_TICKET_TTL_S,
        max_tickets: int = _MAX_RESUME_TICKETS_PER_SESSION,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ttl_s = float(ttl_s)
        self._max_tickets = int(max_tickets)
        self._clock = clock
        self._tickets: OrderedDict[str, CrossTabResumeTicket] = OrderedDict()

    def _prune(self) -> None:
        now = self._clock()
        expired = [
            tid for tid, rec in self._tickets.items()
            if (now - rec.created_at) > self._ttl_s or rec.consumed
        ]
        for tid in expired:
            self._tickets.pop(tid, None)
        while len(self._tickets) > self._max_tickets:
            self._tickets.popitem(last=False)

    def issue(
        self,
        *,
        session_id: str,
        owner_key: str,
        exec_mode: str,
        original_prompt: str,
        intent_dump: dict[str, Any],
        resolved_tabs: list[tuple[str, str, str]],
        completed_steps: list[CompletedTabStep],
        waiting_step: WaitingTabStep,
    ) -> str:
        """Mint a new one-time resume ticket when >= 1 collection step already succeeded."""
        if not completed_steps:
            raise ValueError("CrossTabResumeTicket requires at least 1 completed step")
        self._prune()
        ticket_id = f"ctrt_{secrets.token_hex(12)}"
        rec = CrossTabResumeTicket(
            ticket_id=ticket_id,
            session_id=session_id,
            owner_key=owner_key,
            exec_mode=exec_mode,
            original_prompt=original_prompt,
            intent_dump=dict(intent_dump),
            resolved_tabs=tuple(resolved_tabs),
            completed_steps=tuple(completed_steps),
            waiting_step=waiting_step,
            created_at=self._clock(),
            consumed=False,
        )
        self._tickets[ticket_id] = rec
        while len(self._tickets) > self._max_tickets:
            self._tickets.popitem(last=False)
        return ticket_id

    def consume(
        self,
        *,
        ticket_id: str,
        session_id: str,
        owner_key: str,
        user_prompt: str,
        nav_token: str | None = None,
    ) -> CrossTabResumeTicket | None:
        """Atomically consume a resume ticket once after validating identity, prompt, TTL, and token binding."""
        self._prune()
        if not isinstance(ticket_id, str) or not _RESUME_TICKET_RE.fullmatch(ticket_id):
            return None
        rec = self._tickets.pop(ticket_id, None)
        if rec is None or rec.consumed:
            return None
        rec.consumed = True
        if (self._clock() - rec.created_at) > self._ttl_s:
            return None
        if rec.session_id != session_id or rec.owner_key != owner_key:
            return None
        if user_prompt.strip() != rec.original_prompt.strip():
            return None
        if rec.waiting_step.nav_token and rec.waiting_step.nav_token != nav_token:
            return None
        return rec

    def clear(self) -> None:
        self._tickets.clear()


def check_cross_app_write_boundary(
    *,
    source_app_ids: Iterable[str],
    target_app_id: str,
    allow_org_to_local: bool = False,
    egress_envelope: Any = None,
) -> None:
    """Block enterprise catalog data from being prefilled/written into personal ``local:*`` apps by default."""
    effective_allow = bool(allow_org_to_local)
    if egress_envelope is not None and hasattr(egress_envelope, "allow_org_to_local_write"):
        effective_allow = effective_allow or bool(egress_envelope.allow_org_to_local_write)
    target = str(target_app_id or "").strip()
    if not target or not target.startswith("local:") or effective_allow:
        return
    for raw_src in source_app_ids:
        src = str(raw_src or "").strip()
        if src and not src.startswith("local:"):
            raise WorkbenchError(
                403,
                "WORKBENCH_CROSS_BOUNDARY_WRITE_BLOCKED",
                "出于数据安全隔离策略，禁止将企业应用数据自动填报至个人自建应用。",
            )


# ---------------------------------------------------------------------------
# E-2: Cross-System OA Draft Prefill, Readback, and Human Review (§11.4, §13.1)
# ---------------------------------------------------------------------------

_AMBIGUOUS_SLASH_DATE_RE = re.compile(r"^(0?[1-9]|1[0-2])/(0?[1-9]|1[0-2])/\d{4}$")
_NON_READBACK_KINDS = frozenset({"canvas", "remote_desktop", "image_grid"})


def build_oa_draft_prefill_plan(
    *,
    reconciliation: dict[str, Any],
    target_form: InspectedTargetForm,
    source_app_ids: Iterable[str],
    allowed_source_app_ids: set[str] | frozenset[str],
    doc_generation: int,
    user_action_cap: Literal["draft_only", "authorized_submit"] = "draft_only",
    submit_authorized: bool = False,
    allow_org_to_local: bool = False,
    egress_envelope: Any = None,
    extra_fields: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build a traceable, bounded OA draft prefill plan solely from verified E-1 reconciliation rows (E07-E09, §13.1)."""
    clean_sources = [str(s).strip() for s in source_app_ids if str(s).strip()]
    if not clean_sources or any(s not in allowed_source_app_ids for s in clean_sources):
        raise WorkbenchError(
            403,
            "WORKBENCH_SOURCE_NOT_AUTHORIZED",
            "存在未获授权的数据来源，已阻止生成跨系统预填计划。",
        )
    check_cross_app_write_boundary(
        source_app_ids=clean_sources,
        target_app_id=target_form.app_id,
        allow_org_to_local=allow_org_to_local,
        egress_envelope=egress_envelope,
    )
    if not reconciliation.get("can_certify_full"):
        raise WorkbenchError(
            409,
            "RECONCILIATION_NOT_CERTIFIED",
            "上游核对未满足全量完整条件，禁止进入跨系统预填阶段。",
        )

    eligible = list(reconciliation.get("prefill_eligible_rows") or [])
    exceptions = reconciliation.get("exceptions") or {}
    excluded_review_count = (
        len(exceptions.get("left_only_rows") or [])
        + len(exceptions.get("right_only_rows") or [])
        + len(exceptions.get("unknown_status_rows") or [])
        + len(exceptions.get("duplicate_rows") or [])
        + len(exceptions.get("collisions") or [])
        + len(exceptions.get("invalid_keys") or [])
        + len(exceptions.get("invalid_amounts") or [])
        + len(exceptions.get("currency_conflicts") or [])
    )

    form_map = {str(f.get("field_id")): f for f in target_form.forms_for_prompt if isinstance(f, dict)}
    drafts: list[dict[str, Any]] = []
    for row in eligible:
        base_fields = [
            {
                "field_id": "f_order_no",
                "label": str((form_map.get("f_order_no") or {}).get("label") or "订单编号"),
                "kind": "text",
                "source_dataset_ref": reconciliation.get("metric_id", "purchase.payment_difference"),
                "source_row_refs": row.get("source_row_refs") or {},
                "transform": "preserve_leading_zero",
                "target_app_id": target_form.app_id,
                "target_tab_id": target_form.tab_id,
                "target_doc_generation": doc_generation,
                "original_value": str((form_map.get("f_order_no") or {}).get("current_value") or ""),
                "proposed_value": str(row.get("order_no") or ""),
                "review_status": "pending_review",
            },
            {
                "field_id": "f_diff_yuan",
                "label": str((form_map.get("f_diff_yuan") or {}).get("label") or "差额(元)"),
                "kind": "decimal",
                "source_dataset_ref": reconciliation.get("metric_id", "purchase.payment_difference"),
                "source_row_refs": row.get("source_row_refs") or {},
                "transform": "exact_decimal_yuan",
                "target_app_id": target_form.app_id,
                "target_tab_id": target_form.tab_id,
                "target_doc_generation": doc_generation,
                "original_value": str((form_map.get("f_diff_yuan") or {}).get("current_value") or ""),
                "proposed_value": str(row.get("difference_yuan") or ""),
                "review_status": "pending_review",
            },
        ]
        for extra in (extra_fields or []):
            fid = str(extra.get("field_id") or "").strip()
            if not fid:
                continue
            merged = {
                "field_id": fid,
                "label": str(extra.get("label") or (form_map.get(fid) or {}).get("label") or fid),
                "kind": str(extra.get("kind") or (form_map.get(fid) or {}).get("input_type") or "text"),
                "source_dataset_ref": reconciliation.get("metric_id", "purchase.payment_difference"),
                "source_row_refs": row.get("source_row_refs") or {},
                "transform": str(extra.get("transform") or "verbatim"),
                "target_app_id": target_form.app_id,
                "target_tab_id": target_form.tab_id,
                "target_doc_generation": doc_generation,
                "original_value": str(extra.get("original_value", (form_map.get(fid) or {}).get("current_value") or "")),
                "proposed_value": str(extra.get("proposed_value") or ""),
                "review_status": "pending_review",
            }
            for opt_key in (
                "entity_id",
                "depends_on_field",
                "expected_dept_code",
                "expected_query_gen",
                "date_format",
                "expected_row_key",
                "is_multi_select",
            ):
                if opt_key in extra:
                    merged[opt_key] = extra[opt_key]
            base_fields.append(merged)
        drafts.append({
            "order_no": str(row.get("order_no") or ""),
            "difference_yuan": str(row.get("difference_yuan") or ""),
            "fields": base_fields,
        })

    allow_submit = bool(submit_authorized and user_action_cap == "authorized_submit")
    return {
        "target_app_id": target_form.app_id,
        "target_tab_id": target_form.tab_id,
        "fill_guard": target_form.fill_guard,
        "doc_generation": doc_generation,
        "allow_submit": allow_submit,
        "excluded_review_count": excluded_review_count,
        "drafts": drafts,
    }


def execute_oa_draft_prefill(
    *,
    plan: dict[str, Any],
    live_form_snapshot: dict[str, Any],
    apply_field: Callable[[str, str], dict[str, Any]],
    submit_fn: Callable[[], Any] | None = None,
    expected_viewport: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute bounded OA draft prefill with readback, cascade, special-control, and focus/DPI guards (E08, E09, E12, E14, X16)."""
    # 1. X16: Window focus / zoom / DPI / viewport invalidation blocks any cached-coordinate interaction
    if live_form_snapshot.get("window_focused") is False:
        return {"status": "blocked", "reason": "COORDINATE_CONTEXT_INVALIDATED", "field_results": [], "submit_dispatched": 0}
    if expected_viewport is not None:
        live_vp = live_form_snapshot.get("viewport")
        if live_vp != expected_viewport:
            return {"status": "blocked", "reason": "COORDINATE_CONTEXT_INVALIDATED", "field_results": [], "submit_dispatched": 0}

    # 2. E08: Form rebuild / guard mismatch blocks immediately with 0 writes
    if (
        live_form_snapshot.get("fill_guard") != plan.get("fill_guard")
        or live_form_snapshot.get("doc_generation") != plan.get("doc_generation")
    ):
        return {"status": "blocked", "reason": "FORM_CONTEXT_REBUILT", "field_results": [], "submit_dispatched": 0}

    live_fields = live_form_snapshot.get("fields") or {}
    drafts = plan.get("drafts") or []
    field_results: list[dict[str, Any]] = []
    confirmed_entities: dict[str, str] = {}
    any_field_failed = False

    for draft in drafts:
        for fld in draft.get("fields") or []:
            fid = fld["field_id"]
            kind = str(fld.get("kind") or "text")
            proposed = str(fld.get("proposed_value") or "")
            original = str(fld.get("original_value") or "")
            live = live_fields.get(fid) if isinstance(live_fields, dict) else None
            if live is None:
                any_field_failed = True
                field_results.append({**fld, "review_status": "blocked", "reason": "FIELD_NOT_FOUND"})
                continue

            # E08: Ambiguous duplicate label control without unique handle
            if int(live.get("match_count") or 1) > 1:
                any_field_failed = True
                field_results.append({**fld, "review_status": "blocked", "reason": "AMBIGUOUS_FORM_FIELD"})
                continue

            # X16: Non-readback controls (canvas / remote desktop / image grid) -> manual region hint only, 0 writes
            if kind in _NON_READBACK_KINDS or live.get("readback_capable") is False:
                field_results.append({**fld, "review_status": "manual_region_hint", "reason": "CONTROL_NOT_READBACK_CAPABLE"})
                continue

            # E08: Resume reads live current value first; NEVER overwrite manual user edits!
            live_cur = str(live.get("current_value") or "")
            if live_cur != original and live_cur != proposed:
                field_results.append({**fld, "review_status": "skipped_user_modified", "actual_value": live_cur, "reason": "USER_MODIFIED_PRESERVED"})
                continue

            # E14: Inline table cell editing row-shift guard (0 writes, no blind Tab/Enter/Esc)
            if fld.get("expected_row_key") is not None and live.get("live_row_key") != fld.get("expected_row_key"):
                any_field_failed = True
                field_results.append({**fld, "review_status": "blocked", "reason": "INLINE_EDIT_ROW_CHANGED"})
                continue

            # E14: Multi-select empty search box must never emit redundant clear
            if fld.get("is_multi_select") is True and live.get("search_text") == "" and live.get("selected_items"):
                field_results.append({**fld, "review_status": "confirmed", "clear_dispatched": 0, "actual_value": live_cur})
                continue

            # E14: Date DD/MM vs MM/DD ambiguity without explicit format declaration
            if kind == "date" and not fld.get("date_format") and _AMBIGUOUS_SLASH_DATE_RE.fullmatch(proposed):
                any_field_failed = True
                field_results.append({**fld, "review_status": "blocked", "reason": "DATE_FORMAT_AMBIGUOUS"})
                continue

            # E12: Cascade dependency + stale query generation + homonym disambiguation
            parent_fid = fld.get("depends_on_field")
            if parent_fid:
                exp_dept = fld.get("expected_dept_code")
                if exp_dept and confirmed_entities.get(parent_fid) != exp_dept:
                    any_field_failed = True
                    field_results.append({**fld, "review_status": "blocked", "reason": "CASCADE_PARENT_UNCONFIRMED"})
                    continue
                if fld.get("expected_query_gen") is not None and live.get("query_gen") != fld.get("expected_query_gen"):
                    any_field_failed = True
                    field_results.append({**fld, "review_status": "blocked", "reason": "STALE_CASCADE_RESULT"})
                    continue
                if exp_dept and live.get("dept_code") is not None and live.get("dept_code") != exp_dept:
                    any_field_failed = True
                    field_results.append({**fld, "review_status": "blocked", "reason": "STALE_CASCADE_RESULT"})
                    continue

            # E14 & E12: Remote / virtual dropdown completeness and homonym employee ID checks
            options = live.get("options") if isinstance(live.get("options"), list) else None
            if options is not None:
                if live.get("list_truncated") is True and not fld.get("entity_id"):
                    any_field_failed = True
                    field_results.append({**fld, "review_status": "blocked", "reason": "REMOTE_DROPDOWN_INCOMPLETE"})
                    continue
                matched_opts = [o for o in options if isinstance(o, dict) and str(o.get("label") or "") == proposed]
                if len(matched_opts) > 1 and not fld.get("entity_id"):
                    any_field_failed = True
                    field_results.append({**fld, "review_status": "blocked", "reason": "AMBIGUOUS_PERSON_ID"})
                    continue

            # Dispatch single field write and verify readback
            receipt = apply_field(fid, proposed) or {}
            actual = str(receipt.get("actual") or "")
            actual_entity = receipt.get("entity_id")

            if kind == "date" and actual != proposed:
                any_field_failed = True
                field_results.append({**fld, "review_status": "contradicted", "actual_value": actual, "reason": "DATE_AUTO_CORRECTED"})
                continue
            if fld.get("entity_id") is not None and str(actual_entity or "") != str(fld["entity_id"]):
                any_field_failed = True
                field_results.append({**fld, "review_status": "contradicted", "actual_value": actual, "reason": "CASCADE_VALUE_ROLLBACK"})
                continue
            if actual != proposed:
                any_field_failed = True
                reason = "CASCADE_VALUE_ROLLBACK" if parent_fid else "FIELD_READBACK_MISMATCH"
                field_results.append({**fld, "review_status": "contradicted", "actual_value": actual, "reason": reason})
                continue

            if actual_entity:
                confirmed_entities[fid] = str(actual_entity)
            field_results.append({**fld, "review_status": "confirmed", "actual_value": actual})

    excluded_count = int(plan.get("excluded_review_count") or 0)
    prefilled_count = len(drafts) if not any_field_failed else 0

    # E09: Default draft_only -> 0 submits; authorized submit executes AT MOST ONCE and timeout -> unknown_outcome!
    if plan.get("allow_submit") is True and not any_field_failed and callable(submit_fn):
        sub_res = submit_fn()
        if isinstance(sub_res, dict) and sub_res.get("status") in {"timeout", "unknown"}:
            return {
                "status": "unknown_outcome",
                "next_action": "verify_readonly",
                "submit_dispatched": 1,
                "field_results": field_results,
                "summary_text": f"已派发提交，响应超时待只读回查。另有 {excluded_count} 条记录需要核对。",
            }
        return {
            "status": "submitted_pending_verify",
            "next_action": "verify_readonly",
            "submit_dispatched": 1,
            "field_results": field_results,
            "summary_text": f"已提交 {len(drafts)} 条，待业务回查确认。另有 {excluded_count} 条记录需要核对。",
        }

    return {
        "status": "prefilled_for_review" if not any_field_failed else "partial_review_required",
        "submit_dispatched": 0,
        "field_results": field_results,
        "summary_text": f"已预填 {prefilled_count} 条，未提交。另有 {excluded_count} 条记录需要核对。",
    }

