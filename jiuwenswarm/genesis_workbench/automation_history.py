"""Verified revision parent chain, read-only history, restore_revision, and full-ledger querying (Round 3D).

Implements §5.8 (full-ledger snapshot pagination & latest-row folding), §5.9 (leaf failure context
localization & error classification), and §8.5 (verified parent chain & restore_revision).
"""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import re
from typing import Any

from jiuwenswarm.genesis_workbench.automation_flow import (
    _seal_automation_revision,
    validate_automation_document,
)
from jiuwenswarm.genesis_workbench.errors import WorkbenchError

_DRAFT_ID_RE = re.compile(r"^wbd_[a-f0-9]{64}$")
ALLOWED_LEDGER_VIEWS = frozenset({"all", "issues", "pending"})
ALLOWED_ERROR_CATEGORIES = frozenset({
    "data_binding",
    "business_rejected",
    "locator_or_field",
    "auth_or_cancelled",
    "write_unknown",
    "other",
})
MAX_HISTORY_LIMIT = 20
MAX_LEDGER_LIMIT = 100


def _cursor_sig(namespace: str, payload: dict[str, Any]) -> str:
    raw = json.dumps([namespace, payload], ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]


def encode_cursor(namespace: str, payload: dict[str, Any]) -> str:
    envelope = {"p": payload, "s": _cursor_sig(namespace, payload)}
    raw = json.dumps(envelope, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(namespace: str, token: str) -> dict[str, Any]:
    if not isinstance(token, str) or not token.strip() or len(token) > 1024:
        raise WorkbenchError(409, "WORKBENCH_CURSOR_INVALID", "分页游标无效，请重新拉取")
    padded = token + "=" * (-len(token) % 4)
    try:
        envelope = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    except Exception as exc:
        raise WorkbenchError(409, "WORKBENCH_CURSOR_INVALID", "分页游标格式无效，请重新拉取") from exc
    if not isinstance(envelope, dict) or not isinstance(envelope.get("p"), dict) or not isinstance(envelope.get("s"), str):
        raise WorkbenchError(409, "WORKBENCH_CURSOR_INVALID", "分页游标结构无效，请重新拉取")
    if _cursor_sig(namespace, envelope["p"]) != envelope["s"]:
        raise WorkbenchError(409, "WORKBENCH_CURSOR_INVALID", "分页游标已失效或不属于当前会话，请刷新")
    return envelope["p"]


def classify_ledger_error_category(error_code: str | None, outcome: str | None) -> str:
    """Classify a ledger event into the §5.9 operator action category."""
    code = str(error_code or "").upper()
    out = str(outcome or "").lower()
    if out == "unknown_outcome" or code in {"DISPATCH_EXCEPTION", "DIALOG_OUTCOME_UNKNOWN", "VERIFY_UNKNOWN", "WRITE_UNKNOWN"}:
        return "write_unknown"
    if code == "BUSINESS_REJECTED":
        return "business_rejected"
    if code in {
        "DATASET_INVALID", "ROW_KEY_MISSING", "ROW_KEY_COLLISION", "BINDING_MISMATCH",
        "FIELD_INPUT_MISSING", "REQUIRED_FIELDS_MISSING",
    }:
        return "data_binding"
    if code in {
        "NOT_FOUND", "AMBIGUOUS", "OCCLUDED", "DISABLED", "CLIPPED_OR_OFFSCREEN",
        "FIELD_UNVERIFIED", "FIELD_PREFLIGHT_FAILED", "FIELD_READBACK_REQUIRED",
        "FIELD_DEPENDENCY_CHANGED", "FIELD_GROUP_INCOMPLETE", "FIELD_CONTEXT_MISSING",
        "FIELD_EFFECT_UNKNOWN", "HEAL_SUGGESTED", "CLICK_FAILED", "INPUT_FAILED",
        "CONDITION_UNKNOWN", "EXTRACT_FAILED", "WAIT_TIMEOUT",
    }:
        return "locator_or_field"
    if code in {
        "AUTH_EXPIRED", "PERMISSION_DENIED", "WORKBENCH_PERMISSION_CHANGED",
        "MASK_ABORTED", "MASK_PAUSED", "WAITING_HUMAN", "OWNERSHIP_LOST",
        "PRECONDITION_CHANGED", "ORIGIN_MISMATCH", "CAPTCHA_REQUIRED",
    }:
        return "auth_or_cancelled"
    return "other"


def default_recovery_for_category(category: str, dispatch: str | None) -> str:
    if category == "write_unknown" or dispatch == "dispatched":
        return "verify_first"
    if category == "business_rejected":
        return "review_business_rule"
    if category == "data_binding":
        return "fix_binding_and_preflight"
    if category == "auth_or_cancelled":
        return "reauthorize_or_human"
    if category == "locator_or_field":
        return "locate_step_and_recheck"
    return "inspect_step"


def _collect_dataset_ids(steps: list[dict[str, Any]]) -> list[str]:
    found: list[str] = []
    for step in steps:
        if not isinstance(step, dict):
            continue
        if step.get("op") == "dataset.for_each":
            ds_id = step.get("dataset_id")
            if isinstance(ds_id, str) and ds_id:
                found.append(ds_id)
        for key in ("body", "then", "else"):
            sub = step.get(key)
            if isinstance(sub, list):
                found.extend(_collect_dataset_ids(sub))
    return found


def walk_verified_parent_chain(
    store: Any,
    start_draft_id: str,
    *,
    max_depth: int = 200,
) -> tuple[list[dict[str, Any]], bool]:
    """Walk immutable edit_meta.parent_draft_id strictly along verified content keys.

    Stops immediately at any missing file, digest mismatch, cross-task/app/namespace reference,
    non-decreasing revision, or cycle. Never scans orphan files on disk (G5-12 / G5-13).
    """
    start_doc, start_ref, _ = store.load_automation_document(start_draft_id)
    expected_task_id = start_ref["task_id"]
    expected_namespace = store.namespace
    expected_app_id = (start_doc.get("catalog") or {}).get("app_id")

    chain: list[dict[str, Any]] = []
    visited: set[str] = set()
    cur_id: str | None = start_draft_id
    prev_revision: int | None = None
    stopped_unverified = False

    while cur_id and len(chain) < max_depth:
        if cur_id in visited or not _DRAFT_ID_RE.fullmatch(cur_id):
            stopped_unverified = True
            break
        visited.add(cur_id)
        try:
            doc = start_doc if cur_id == start_draft_id else store.document(cur_id)
            if (doc.get("revision") or {}).get("definition", {}).get("purpose") != "automation":
                stopped_unverified = True
                break
            validate_automation_document(doc, expected_namespace)
        except Exception:
            stopped_unverified = True
            break

        ref = doc["revision"]["flow_ref"]
        rev = int(ref["revision"])
        cat = doc.get("catalog") or {}
        if ref.get("task_id") != expected_task_id or ref.get("namespace") != expected_namespace:
            stopped_unverified = True
            break
        if expected_app_id and cat.get("app_id") and cat.get("app_id") != expected_app_id:
            stopped_unverified = True
            break
        if prev_revision is not None and rev >= prev_revision:
            stopped_unverified = True
            break

        edit_meta = doc.get("edit_meta") if isinstance(doc.get("edit_meta"), dict) else {}
        chain.append({
            "draft_id": cur_id,
            "revision": rev,
            "definition_digest": ref["definition_digest"],
            "task_id": expected_task_id,
            "name": doc.get("name"),
            "edit_meta": edit_meta,
            "doc": doc,
        })
        prev_revision = rev
        parent_id = edit_meta.get("parent_draft_id")
        if parent_id is None:
            break
        if not isinstance(parent_id, str) or not _DRAFT_ID_RE.fullmatch(parent_id):
            stopped_unverified = True
            break
        cur_id = parent_id

    chain_complete = (not stopped_unverified) and bool(chain) and chain[-1]["revision"] == 1
    return chain, chain_complete


def summarize_revision_entry(entry: dict[str, Any], *, is_current: bool = False) -> dict[str, Any]:
    """Return read-only summary & comparable editable metadata for a verified historical revision."""
    doc = entry["doc"]
    body = doc["revision"]["definition"]
    cat = doc.get("catalog") or {}
    edit_meta = entry.get("edit_meta") or {}
    steps = body.get("steps") or []
    return {
        "draft_id": entry["draft_id"],
        "revision": entry["revision"],
        "definition_digest": entry["definition_digest"],
        "name": entry.get("name"),
        "is_current": is_current,
        "action": edit_meta.get("action"),
        "parent_draft_id": edit_meta.get("parent_draft_id"),
        "restored_from_draft_id": edit_meta.get("restored_from_draft_id"),
        "step_count": len(steps),
        "step_ids": [str(s.get("id") or "") for s in steps if isinstance(s, dict)],
        "step_labels": dict(cat.get("step_labels") or {}),
        "dataset_ids": _collect_dataset_ids(steps),
        "risk_tier": (body.get("policy") or {}).get("risk_tier"),
        "inputs": sorted((body.get("inputs") or {}).keys()),
    }


def paginate_history_chain(
    chain: list[dict[str, Any]],
    *,
    namespace: str,
    current_draft_id: str,
    chain_complete: bool,
    cursor: str | None = None,
    limit: int = MAX_HISTORY_LIMIT,
) -> dict[str, Any]:
    """Return cursor-paginated verified revision history (max 20 items per page, §8.5)."""
    if isinstance(limit, bool) or not isinstance(limit, int) or not (1 <= limit <= MAX_HISTORY_LIMIT):
        raise WorkbenchError(400, "WORKBENCH_INVALID_LIMIT", "历史分页条数必须在 1 到 20 之间")
    offset = 0
    if cursor is not None and cursor.strip():
        decoded = decode_cursor(namespace, cursor.strip())
        if decoded.get("k") != "history" or decoded.get("cur") != current_draft_id:
            raise WorkbenchError(409, "WORKBENCH_CURSOR_INVALID", "历史游标已与当前草稿版本失配，请重新拉取")
        raw_offset = decoded.get("off")
        if isinstance(raw_offset, bool) or not isinstance(raw_offset, int) or raw_offset < 0 or raw_offset > len(chain):
            raise WorkbenchError(409, "WORKBENCH_CURSOR_INVALID", "历史游标偏移无效，请重新拉取")
        offset = raw_offset

    page = chain[offset : offset + limit]
    items = [summarize_revision_entry(e, is_current=(e["draft_id"] == current_draft_id)) for e in page]
    next_offset = offset + len(page)
    next_cursor = (
        encode_cursor(namespace, {"k": "history", "cur": current_draft_id, "off": next_offset})
        if next_offset < len(chain)
        else None
    )
    return {
        "current_draft_id": current_draft_id,
        "total_verified": len(chain),
        "chain_complete": chain_complete,
        "items": items,
        "next_cursor": next_cursor,
    }


def resolve_verified_historical_revision(
    store: Any,
    *,
    current_draft_id: str,
    target_draft_id: str,
) -> dict[str, Any]:
    """Load a historical revision strictly read-only ONLY if it lies on current_draft_id's verified parent chain."""
    if not _DRAFT_ID_RE.fullmatch(target_draft_id):
        raise WorkbenchError(400, "WORKBENCH_DRAFT_INVALID", "历史版本标识格式无效")
    chain, _ = walk_verified_parent_chain(store, current_draft_id)
    for entry in chain:
        if entry["draft_id"] == target_draft_id:
            doc = entry["doc"]
            return {
                **summarize_revision_entry(entry, is_current=(target_draft_id == current_draft_id)),
                "read_only": True,
                "runnable": False,
                "definition": copy.deepcopy(doc["revision"]["definition"]),
                "catalog": {
                    "targets": copy.deepcopy((doc.get("catalog") or {}).get("targets") or {}),
                    "columns": copy.deepcopy((doc.get("catalog") or {}).get("columns") or {}),
                    "step_labels": copy.deepcopy((doc.get("catalog") or {}).get("step_labels") or {}),
                    "input_meta": copy.deepcopy((doc.get("catalog") or {}).get("input_meta") or {}),
                    "extract_labels": copy.deepcopy((doc.get("catalog") or {}).get("extract_labels") or {}),
                    "extract_step_labels": copy.deepcopy((doc.get("catalog") or {}).get("extract_step_labels") or {}),
                },
            }
    raise WorkbenchError(404, "WORKBENCH_REVISION_UNVERIFIED", "目标版本不在当前流程的可验证历史链中，禁止访问")


def build_restore_revision_document(
    current_doc: dict[str, Any],
    source_doc: dict[str, Any],
    *,
    current_draft_id: str,
    source_draft_id: str,
    namespace: str,
    dataset_store: Any | None = None,
) -> dict[str, Any]:
    """Merge verified historical execution content into a brand-new revision (current + 1, §8.5).

    Preserves current source_teaching_id, name, ai_callable, permissions, and task_id.
    Validates referenced datasets exist before publishing.
    """
    src_body = copy.deepcopy(source_doc["revision"]["definition"])
    src_cat = copy.deepcopy(source_doc.get("catalog") or {})
    dataset_ids = _collect_dataset_ids(src_body.get("steps") or [])
    if dataset_ids and dataset_store is not None:
        for ds_id in dict.fromkeys(dataset_ids):
            try:
                dataset_store.load_rows(ds_id)
            except Exception as exc:
                raise WorkbenchError(
                    409,
                    "WORKBENCH_DATASET_INVALID",
                    f"历史版本引用的数据集（{ds_id}）已失效，请重新上传并绑定数据集后再恢复",
                ) from exc

    merged = copy.deepcopy(current_doc)
    cur_cat = merged.setdefault("catalog", {})
    # Merge execution content from source_doc while keeping current identity, teaching link, and callable permissions.
    merged["revision"]["definition"] = src_body
    for cat_key in (
        "targets",
        "columns",
        "step_labels",
        "input_meta",
        "entry_page",
        "extract_labels",
        "extract_step_labels",
        "review_items",
    ):
        if cat_key in src_cat:
            cur_cat[cat_key] = copy.deepcopy(src_cat[cat_key])
        else:
            cur_cat.pop(cat_key, None)

    cur_rev = int(current_doc["revision"]["flow_ref"]["revision"])
    task_id = str(current_doc["revision"]["flow_ref"]["task_id"])
    merged["edit_meta"] = {
        "parent_draft_id": current_draft_id,
        "action": "restore_revision",
        "restored_from_draft_id": source_draft_id,
    }
    sealed = _seal_automation_revision(
        merged,
        namespace=namespace,
        task_id=task_id,
        next_revision=cur_rev + 1,
    )
    validate_automation_document(sealed, namespace)
    return sealed


def _manifest_allows_row_folding(state: dict[str, Any], ledger_entries: list[dict[str, Any]]) -> bool:
    manifest = state.get("write_manifest")
    if manifest is None and ledger_entries:
        loop = ledger_entries[0].get("step_id")
        return bool(loop) and all(
            item.get("step_id") == loop and item.get("row_key_hash")
            and item.get("readonly") is True and item.get("mutated") is False
            and item.get("phase") == "final" for item in ledger_entries
        )
    if not isinstance(manifest, dict):
        return False
    step_id = manifest.get("step_id")
    approved = manifest.get("approved")
    if not isinstance(step_id, str) or not step_id or not isinstance(approved, list):
        return False
    approved_set = set(approved)
    for rec in ledger_entries:
        if rec.get("step_id") != step_id or rec.get("row_key_hash") not in approved_set:
            return False
    return True


def _project_ledger_item(
    rec: dict[str, Any],
    *,
    can_fold_rows: bool,
    ledger_leads_state: bool,
    latest_seq_by_key: dict[str, int],
) -> dict[str, Any]:
    outcome = rec.get("outcome")
    phase = rec.get("phase")
    error_code = rec.get("error_code")
    cat = rec.get("error_category") or classify_ledger_error_category(error_code, outcome)
    if cat not in ALLOWED_ERROR_CATEGORIES:
        cat = "other"
    dispatch = rec.get("dispatch")
    if dispatch not in {"not_dispatched", "dispatched", "unknown"}:
        if phase == "dispatching" or outcome == "unknown_outcome":
            dispatch = "unknown"
        elif rec.get("mutated") is True:
            dispatch = "dispatched"
        else:
            dispatch = "not_dispatched"
    recovery = rec.get("recovery") or default_recovery_for_category(cat, dispatch)
    rk = rec.get("row_key_hash")
    seq = int(rec.get("seq") or 0)
    is_latest_for_key = isinstance(rk, str) and latest_seq_by_key.get(rk) == seq
    can_resolve = bool(
        can_fold_rows
        and rec.get("readonly") is not True
        and not ledger_leads_state
        and is_latest_for_key
        and outcome == "unknown_outcome"
    )
    out: dict[str, Any] = {
        "seq": seq,
        "step_id": rec.get("step_id"),
        "failed_step_id": rec.get("failed_step_id"),
        "step_path": list(rec["step_path"]) if isinstance(rec.get("step_path"), list) else None,
        "stage": rec.get("stage"),
        "error_category": cat,
        "error_code": error_code,
        "dispatch": dispatch,
        "recovery": recovery,
        "page_index": rec.get("page_index"),
        "row_key_hash": rk,
        "display_label": rec.get("display_label"),
        "phase": phase,
        "outcome": outcome,
        "post_assert": rec.get("post_assert"),
        "can_resolve": can_resolve,
    }
    if isinstance(rec.get("source_row_number"), int) and not isinstance(rec.get("source_row_number"), bool):
        out["source_row_number"] = rec["source_row_number"]
    return out


def query_ledger_snapshot(
    *,
    run_id: str,
    namespace: str,
    state: dict[str, Any],
    ledger: Any,
    view: str = "issues",
    error_category: str | None = None,
    cursor: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Query full ledger snapshot with latest-row folding, category counts, and bound cursor (§5.8)."""
    if view not in ALLOWED_LEDGER_VIEWS:
        raise WorkbenchError(400, "WORKBENCH_INVALID_VIEW", "账本视图参数仅支持 all、issues 或 pending")
    if error_category is not None and error_category != "" and error_category not in ALLOWED_ERROR_CATEGORIES:
        raise WorkbenchError(400, "WORKBENCH_INVALID_CATEGORY", "异常分类枚举无效")
    if isinstance(limit, bool) or not isinstance(limit, int) or not (1 <= limit <= MAX_LEDGER_LIMIT):
        raise WorkbenchError(400, "WORKBENCH_INVALID_LIMIT", "分页条数必须在 1 到 100 之间")

    state_seq = int(state.get("ledger_seq") or 0)
    snapshot_seq = int(ledger.seq or 0)
    if state_seq > snapshot_seq:
        raise WorkbenchError(409, "WORKBENCH_LEDGER_INCOMPLETE", "运行状态领先于账本文件，无法核实异常数量")
    ledger_leads_state = snapshot_seq > state_seq

    entries = list(ledger.entries)
    can_fold_rows = _manifest_allows_row_folding(state, entries)
    latest_by_key: dict[str, dict[str, Any]] = {}
    latest_seq_by_key: dict[str, int] = {}
    for rec in entries:
        rk = rec.get("row_key_hash")
        if isinstance(rk, str) and rk:
            latest_by_key[rk] = rec
            latest_seq_by_key[rk] = int(rec.get("seq") or 0)

    def _is_issue(r: dict[str, Any]) -> bool:
        return r.get("phase") == "dispatching" or r.get("outcome") in {"failed", "uncertain", "unknown_outcome"}

    def _is_pending(r: dict[str, Any]) -> bool:
        return r.get("phase") == "dispatching" or r.get("outcome") == "unknown_outcome"

    # Compute snapshot-wide counts on the same verified snapshot.
    if can_fold_rows:
        folded_rows = sorted(latest_by_key.values(), key=lambda r: int(r.get("seq") or 0))
        all_events = [r for r in entries if r.get("phase") == "final" or (r.get("phase") == "dispatching" and latest_seq_by_key.get(r.get("row_key_hash") or "") == int(r.get("seq") or 0))]
        issue_pool = [r for r in folded_rows if _is_issue(r)]
        pending_pool = [r for r in folded_rows if _is_pending(r)]
        counting_unit = "row" if view in {"issues", "pending"} else "event"
    else:
        all_events = list(entries)
        issue_pool = [r for r in entries if _is_issue(r)]
        pending_pool = [r for r in entries if _is_pending(r)]
        counting_unit = "event"

    if view == "all":
        selected = all_events
    elif view == "pending":
        selected = pending_pool
    else:
        selected = issue_pool

    projected_all = [
        _project_ledger_item(
            r,
            can_fold_rows=can_fold_rows,
            ledger_leads_state=ledger_leads_state,
            latest_seq_by_key=latest_seq_by_key,
        )
        for r in selected
    ]
    by_category: dict[str, int] = {}
    for item in projected_all:
        cat = item["error_category"]
        by_category[cat] = by_category.get(cat, 0) + 1

    cat_filter = error_category if error_category else None
    filtered = [item for item in projected_all if cat_filter is None or item["error_category"] == cat_filter]

    after_seq = 0
    if cursor is not None and cursor.strip():
        decoded = decode_cursor(namespace, cursor.strip())
        if (
            decoded.get("k") != "ledger"
            or decoded.get("run") != run_id
            or decoded.get("view") != view
            or decoded.get("cat") != cat_filter
            or decoded.get("snap") != snapshot_seq
        ):
            raise WorkbenchError(409, "WORKBENCH_LEDGER_CURSOR_STALE", "账本快照已更新或筛选条件已变更，请重新拉取")
        raw_last = decoded.get("last")
        if isinstance(raw_last, bool) or not isinstance(raw_last, int) or raw_last < 0:
            raise WorkbenchError(409, "WORKBENCH_LEDGER_CURSOR_STALE", "账本游标序号无效，请重新拉取")
        after_seq = raw_last

    remaining = [item for item in filtered if item["seq"] > after_seq]
    page_items = remaining[:limit]
    has_more = len(remaining) > limit
    next_cursor = (
        encode_cursor(
            namespace,
            {
                "k": "ledger",
                "run": run_id,
                "view": view,
                "cat": cat_filter,
                "snap": snapshot_seq,
                "last": page_items[-1]["seq"],
            },
        )
        if has_more and page_items
        else None
    )

    return {
        "run_id": run_id,
        "view": view,
        "error_category": cat_filter,
        "counting_unit": counting_unit,
        "snapshot_seq": snapshot_seq,
        "ledger_leads_state": ledger_leads_state,
        "revision": state.get("revision"),
        "draft_id": state.get("draft_id"),
        "definition_digest": state.get("definition_digest"),
        "total": len(filtered),
        "counts": {
            "all": len(all_events),
            "issues": len(issue_pool),
            "pending": len(pending_pool),
            "by_category": by_category,
        },
        "items": page_items,
        "next_cursor": next_cursor,
    }
