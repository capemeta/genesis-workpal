"""One authorized DOM continuation. Checkpoints and wire receipts never enter a model or a saved flow."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import re
from typing import Any, Awaitable, Callable
from urllib.parse import urlsplit

from .batch_store import budget
from .collection_state import CollectionState
from .datasets import load_dataset, read_dom_predecessor, verify_dom_predecessor
from .dom_read import DomReadPlan
from .page_observation import decode_object

PAGER = "workbench_collect_paginated_table"
MISMATCH = "COLLECTION_SCOPE_MISMATCH"
DOM_COLLECTION_TIMEOUT_S = 300.0
DOM_MAX_PAGES = 200
DOM_MAX_ROWS = 10_000
RESUMABLE_COLLECTION_REASONS = frozenset({
    "WORKBENCH_TARGET_UNVERIFIED", "COLLECTION_NEXT_AMBIGUOUS", "PAGES_MISSING",
    "REQUIRES_HUMAN_CONFIRMATION", "COLLECTION_TIMEOUT", "COLLECTION_INTERRUPTED",
    "NO_PAGE_PROGRESS", "NEXT_CLICK_FAILED", "COLLECTION_AUTH_EXPIRED",
})
_LIMITS = {"DOM_LIMIT_PREDICTED", "ROW_LIMIT_REACHED", "PAGE_LIMIT_REACHED", "API_CAPTURE_LIMIT", "TABLE_READ_LIMIT"}
_ERRORS = RESUMABLE_COLLECTION_REASONS | _LIMITS | {
    MISMATCH, "WORKBENCH_PAGE_OUTSIDE_SCOPE", "COLLECTION_PAGE_GAP", "COLLECTION_SNAPSHOT_CHANGED",
    "COLLECTION_DUPLICATE_KEY", "COLLECTION_KEY_MISSING", "COLUMNS_CHANGED", "COLLECTION_PAGE_EVIDENCE_LOST",
    "TABLE_HEADERS_UNSUPPORTED", "TABLE_ROWS_UNSUPPORTED", "COLLECTION_TOTAL_CONFLICT",
    "WORKBENCH_PERMISSION_CHANGED", "WORKBENCH_REPLAY_NOT_ALLOWED", "TAB_CLOSED", "WORKBENCH_BROWSER_UNAVAILABLE",
}


def _require(valid: object) -> None:
    if not valid:
        raise ValueError(MISMATCH)


def _digest(value: Any) -> bool:
    return isinstance(value, str) and bool(re.fullmatch("[0-9a-f]{64}", value))


def _resource(url: str) -> str:
    _require(isinstance(url, str) and 0 < len(url) < 240)
    parsed = urlsplit(url)
    _require(parsed.scheme in ("http", "https") and parsed.netloc and parsed.username is None
             and not parsed.query and not parsed.fragment)
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"


def _fingerprints(cp: dict) -> list[str]:
    pages = cp["captured_pages"]
    last = cp["last_page_fingerprint"]
    seen = cp.get("seen_fingerprints", [last] if pages == 1 else [])
    _require(type(pages) is int and 1 <= pages < DOM_MAX_PAGES and isinstance(seen, list)
             and len(seen) == pages and all(map(_digest, seen)) and len(set(seen)) == pages and seen[-1] == last)
    return seen


def _key_hashes(rows: list[dict], plan: DomReadPlan) -> list[str]:
    if not plan.keys:
        return []
    result = []
    for row in rows:
        parts = [row[k] for k in plan.keys]
        _require(all(isinstance(v, str) and v.strip() and v.strip().upper() != "[REDACTED]"
                     and len(v.encode("utf-16-le")) <= 1024 for v in parts))
        result.append(sha256(json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest())
    _require(len(set(result)) == len(result))
    return result


def _counts(cov: dict, pages: int, rows: int, keyed: bool) -> None:
    expected = {"captured_pages": pages, "captured_rows": rows}
    if keyed and any(k in cov for k in ("distinct_keys", "missing_keys", "duplicate_keys")):
        expected.update(distinct_keys=rows, missing_keys=0, duplicate_keys=0)
    _require(all(type(cov.get(k)) is int and cov[k] == v for k, v in expected.items()))
    _require(cov.get("channel") in ("ui_pagination", "url_pagination"))
    if "expected_rows" in cov:
        _require(type(cov["expected_rows"]) is int and rows <= cov["expected_rows"] < 2**53)


def checkpoint_plan(meta: dict) -> DomReadPlan:
    """Reject ambiguous or exhausted checkpoints before fetching records or offering a resume action."""
    cp = meta["resume_checkpoint"]
    plan = DomReadPlan.model_validate(cp["read_plan"])
    cov = meta["coverage"]
    pages, rows = meta["pages_fetched"], meta["total_records"]
    _require(plan.collect_all_pages and not plan.record_layout and meta.get("source_kind") == "visible_table"
             and meta.get("source_tab_id") and _digest(meta.get("records_sha256"))
             and cov.get("status") == "partial" and cov.get("reason") in RESUMABLE_COLLECTION_REASONS
             # A restored WorkPal session cannot attest to an expired third-party account.
             and cov["reason"] != "COLLECTION_AUTH_EXPIRED"
             and cov.get("traversal", "interrupted") == "interrupted"
             and 1 <= pages == cp["captured_pages"] < cp["max_pages"] <= DOM_MAX_PAGES
             and pages <= rows == cp["captured_rows"] < min(cp["max_records"], budget().rows, DOM_MAX_ROWS)
             and cov.get("expected_rows", rows) < min(cp["max_records"], budget().rows, DOM_MAX_ROWS)
             and _digest(cp["scope_digest"]) and cp.get("expected_rows") == cov.get("expected_rows")
             and _resource(meta["source_url"]) == _resource(cp["canonical_url"]))
    _counts(cov, pages, rows, bool(plan.keys))
    _fingerprints(cp)
    cols = meta["columns"]
    _require(cols and len(cols) == len(set(cols)) and all(c.strip() for c in cols))
    if "project_columns" in cp:
        projected = cp["project_columns"]
        _require(len(set(projected)) == len(projected) and set(cols) == set(projected) | set(plan.keys))
    else:
        _require(set(plan.required_headers or []) <= set(cols))
    _require(set(plan.keys) <= set(cols))
    return plan


@dataclass(frozen=True)
class DomResume:
    meta: dict
    plan: DomReadPlan
    rows: list[dict]
    state: dict
    turn: CollectionState

    @classmethod
    def load(cls, session_dir: Path, dataset_id: str, turn: CollectionState) -> DomResume:
        meta = read_dom_predecessor(session_dir, dataset_id)
        plan = checkpoint_plan(meta)
        cp = meta["resume_checkpoint"]
        saved, rows = load_dataset(session_dir, dataset_id)
        _require(meta == saved and isinstance(rows, list) and all(set(r) == set(meta["columns"]) for r in rows))
        state = {k: cp[k] for k in (
            "captured_pages", "captured_rows", "last_page_fingerprint", "scope_digest", "canonical_url", "expected_rows",
        ) if k in cp}
        state.update(version=1, seen_fingerprints=_fingerprints(cp), seen_keys=_key_hashes(rows, plan))
        if "project_columns" not in cp:
            state["columns"] = meta["columns"]
        return cls(meta, plan, rows, state, turn)

    def check(self, collector: Any) -> None:
        tab = self.meta["source_tab_id"]
        target = collector.read_target_tabs.get(tab)
        url = urlsplit(self.meta["source_url"])
        _require(collector.collections is self.turn and not self.turn.sealed
                 and collector.resume_dom_dataset_id == self.meta["dataset_id"]
                 and target is not None and (target or "temporary") == self.meta["source_app_id"]
                 and f"{url.scheme}://{url.netloc}".lower() in collector.origins_for_tab(target, tab)
                 and collector.exec_mode == "guided_auto" and not collector.pending_effects
                 and not collector.evidence.pending_operations
                 and {"inspect_page", "fetch_paginated"} <= collector.runtime_permissions)

    async def verify(self, collector: Any, *, publication: bool = False) -> None:
        self.check(collector)
        await collector.require_dataset_sources([self.meta["dataset_id"]], mark_denied=False)
        if publication:
            await asyncio.to_thread(verify_dom_predecessor, collector.session_dir, self.meta)
        self.check(collector)

    def combine(self, raw: str, ok: bool) -> dict:
        """Resolve one start mode, then use the very same rows for budget, receipt and storage."""
        response = decode_object(raw)
        if not ok or "error" in response:
            code = response.get("error")
            _require(response.get("ok") is not True and code in _ERRORS)
            return {k: response[k] for k in ("error", "expected_pages", "expected_rows") if k in response}
        cp = self.meta["resume_checkpoint"]
        start = response["resume_mode"]
        base = response["resumed_from_pages"]
        if start == "restart_first":
            return {"error": "COLLECTION_SNAPSHOT_CHANGED"}
        columns = (list(dict.fromkeys([*cp["project_columns"], *self.plan.keys]))
                   if "project_columns" in cp else self.meta["columns"])
        _require(response.get("ok") is True and start in ("same_page", "next_page")
                 and type(base) is int and base == cp["captured_pages"]
                 and response["resume_scope_digest"] == cp["scope_digest"]
                 and _resource(response["source_url"]) == cp["canonical_url"]
                 and response["frame_id"] == (self.plan.frame_id or "main")
                 and response["mode"] == ("project" if "project_columns" in cp else "detail")
                 and response["columns"] == columns)
        pages = response["pages_fetched"]
        tail = response["records"]
        cov = response["coverage"]
        _require(type(pages) is int and isinstance(tail, list) and isinstance(cov, dict)
                 and all(isinstance(row, dict) and set(row) == set(response["columns"]) for row in tail))
        done = (cov.get("status"), cov.get("traversal"), cov.get("reason")) == (
            "unknown", "exhausted", "FULL_SCOPE_UNVERIFIED",
        )
        _require(done or (cov.get("status") == "partial" and cov.get("traversal") == "interrupted"))
        if not done and (not tail or cov.get("reason") in _ERRORS - RESUMABLE_COLLECTION_REASONS | {"COLLECTION_AUTH_EXPIRED"}):
            code = cov.get("reason")
            _require(code in _ERRORS)
            return {"error": code}
        if not tail:
            _require(done and start == "same_page" and pages == base)
        else:
            _require(1 <= pages - base <= len(tail))
        rows = [*self.rows, *tail]
        _counts(cov, pages, len(rows), bool(self.plan.keys))
        _require(cov.get("expected_rows") == cp.get("expected_rows"))
        if done:
            _require(cov.get("expected_rows", len(rows)) == len(rows) and "resume_checkpoint" not in response)
        else:
            _require(cov.get("reason") in RESUMABLE_COLLECTION_REASONS)
            next_cp = response["resume_checkpoint"]
            seen = _fingerprints(next_cp)
            _require(type(next_cp.get("captured_rows")) is int and next_cp["captured_rows"] == len(rows)
                     and next_cp["captured_pages"] == pages and next_cp.get("expected_rows") == cov.get("expected_rows")
                     and next_cp["canonical_url"] == cp["canonical_url"] and next_cp["scope_digest"] == cp["scope_digest"]
                     and seen[:base] == self.state["seen_fingerprints"])
        _key_hashes(rows, self.plan)
        response["records"] = rows
        return response


class ResumeArgs(dict):
    """Internal dispatch only. Plain user/tool dictionaries cannot opt in."""

    def __init__(self, args: dict, resume: DomResume, verify: Callable[[], Awaitable[None]]) -> None:
        super().__init__(args, resume_state=resume.state)
        self.verify = verify

    def supported(self, cards: list) -> bool:
        if not isinstance(cards, list):
            return False
        matches = [card for card in cards if getattr(card, "name", None) == PAGER]
        if len(matches) != 1:
            return False
        try:
            props = matches[0].input_params["properties"]
            checkpoint = props["resume_state"]["properties"]
            version = checkpoint["version"]
            if version.get("type") != "integer" or version.get("enum") != [1] or type(version["enum"][0]) is not int:
                return False
            for key, value in self.items():
                if key == "mode":
                    if value not in props[key]["enum"]:
                        return False
                    continue
                spec = props[key]
                kind = _wire_type(value)
                if not any(option.get("type") == kind for option in spec.get("oneOf", [spec])):
                    return False
            return all(checkpoint[k].get("type") == _wire_type(v) for k, v in self["resume_state"].items())
        except (KeyError, TypeError, AttributeError):
            return False


def _wire_type(value: Any) -> str:
    return {int: "integer", str: "string", list: "array", dict: "object"}[type(value)]
