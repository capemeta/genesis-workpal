# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""S3 bounded candidate-ID LLM strategy (design D-03, I-2, I-6, I-08).

The model ONLY receives sanitized menu labels/hierarchy and ONLY returns a candidate ID.
Any out-of-bounds ID, unsafe candidate, rejected candidate, or contrast-word crossing is
discarded on the host. Semantic leaf matches are handed back for Tier C open-then-confirm.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Iterable, Mapping

from jiuwenswarm.genesis_workbench.datasets import sensitive_field
from jiuwenswarm.genesis_workbench.navigation.diag import log_nav_diag
from jiuwenswarm.genesis_workbench.navigation.matching import is_exact, squash_label
from jiuwenswarm.genesis_workbench.navigation.models import Candidate, ScanResult
from jiuwenswarm.genesis_workbench.navigation.policy import contrast_conflict

MAX_LLM_ROUNDS = 3
MAX_LLM_BUDGET_S = 30.0
MAX_LLM_CANDIDATES = 120

# Use ASCII/digit boundaries instead of `\b` because CJK chars are `\w` in Python 3 regex,
# so `\b` would fail to mask "手机号13812345678的预约" or "邮箱alice@corp.com记录".
_PII_TOKEN_RE = re.compile(
    r"(?:(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?![A-Za-z0-9.-])"
    r"|(?<!\d)1[3-9]\d{9}(?!\d)"
    r"|(?<!\d)\d{15,18}[0-9Xx]?(?![0-9A-Za-z]))",
)
_SECRET_KV_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_])(?:token|secret|password|passwd|apikey|api_key|session_id|cookie|authorization)\s*[=:]\s*[^\s&;\"']+",
)
_CTRL_WS_RE = re.compile(r"[\r\n\t\x00-\x1f]+")
_URL_QUERY_RE = re.compile(r"https?://[^\s\"']+\?[^\s\"']+")
_VALID_ACTIONS = frozenset({"open", "expand", "none"})
_VALID_CONFIDENCE = frozenset({"high", "medium", "low"})

LlmProposeFn = Callable[[dict[str, Any]], Awaitable[Mapping[str, Any] | None]]


@dataclass(frozen=True)
class LlmNavProposal:
    """Validated host-side proposal produced by one S3 LLM round."""

    action: str  # open | expand
    candidate: Candidate
    confidence: str = "medium"


def sanitize_prompt_for_nav(prompt: str, *, max_len: int = 400) -> str:
    """Strip credentials, query strings, and PII tokens from user text before sending to S3."""
    text = str(prompt or "").strip()
    if not text:
        return ""
    text = _URL_QUERY_RE.sub("[URL]", text)
    text = _SECRET_KV_RE.sub("[REDACTED]", text)
    text = _PII_TOKEN_RE.sub("[REDACTED]", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:max_len]


def _is_safe_label_for_llm(label: str) -> bool:
    clean = str(label or "").strip()
    if not clean or len(clean) > 60:
        return False
    if sensitive_field(clean) or _PII_TOKEN_RE.search(clean):
        return False
    return True


def build_llm_candidate_payload(
    scan: ScanResult,
    *,
    target: list[str],
    prompt: str = "",
    expanded_parents: Iterable[str] = (),
    tried_ids: Iterable[str] = (),
    rejected_labels: Iterable[str] = (),
    limit: int = MAX_LLM_CANDIDATES,
) -> tuple[dict[str, Any], set[str]]:
    """Serialize up to ``limit`` safe, PII-filtered candidates for the S3 candidate-ID protocol.

    Returns ``(payload, allowed_candidate_ids)``. Never includes href queries, DOM text, or cookies.
    """
    rejected = {squash_label(lbl) for lbl in rejected_labels if squash_label(lbl)}
    tried = {str(cid) for cid in tried_ids if cid}
    ranked = sorted(
        (c for c in scan.candidates if not c.unsafe),
        key=lambda c: (
            {"sidebar": 0, "top": 1}.get(c.region, 2),
            0 if c.visible else 1,
            0 if c.kind in {"link", "toggle"} else 1,
        ),
    )

    items: list[dict[str, Any]] = []
    allowed_ids: set[str] = set()
    for cand in ranked:
        if len(items) >= min(limit, MAX_LLM_CANDIDATES):
            break
        if not _is_safe_label_for_llm(cand.label):
            continue
        if squash_label(cand.label) in rejected:
            continue
        safe_path = [_CTRL_WS_RE.sub(" ", seg).strip()[:60] for seg in cand.path if _is_safe_label_for_llm(seg)][:4]
        items.append({
            "id": cand.id,
            "label": _CTRL_WS_RE.sub(" ", cand.label).strip()[:60],
            "path": safe_path,
            "kind": cand.kind,
            "visible": cand.visible,
            "region": cand.region or "other",
        })
        allowed_ids.add(cand.id)

    payload = {
        "user_request": sanitize_prompt_for_nav(prompt),
        "target_menu_path": [
            sanitize_prompt_for_nav(seg, max_len=60)
            for seg in target
            if isinstance(seg, str) and sanitize_prompt_for_nav(seg, max_len=60)
        ][:6],
        "already_expanded": sorted({_CTRL_WS_RE.sub(" ", str(p)).strip()[:60] for p in expanded_parents if p})[:8],
        "tried_ids": sorted(tried)[:12],
        "candidates": items,
    }
    return payload, allowed_ids


def parse_llm_nav_response(raw: Any) -> dict[str, Any] | None:
    """Parse a JSON dict from model text or mapping; returns None on malformed output."""
    if isinstance(raw, Mapping):
        obj = dict(raw)
    elif isinstance(raw, str):
        text = raw.strip()
        if text.startswith("```"):
            text = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", text)
            text = re.sub(r"\s*```$", "", text).strip()
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            return None
        try:
            parsed = json.loads(text[start:end + 1])
        except ValueError:
            return None
        if not isinstance(parsed, dict):
            return None
        obj = parsed
    else:
        return None

    action = str(obj.get("action") or "none").strip().lower()
    if action not in _VALID_ACTIONS:
        return None
    raw_id = obj.get("candidate_id")
    candidate_id = str(raw_id).strip() if isinstance(raw_id, str) and raw_id.strip() else None
    conf = str(obj.get("confidence") or "medium").strip().lower()
    if conf not in _VALID_CONFIDENCE:
        conf = "medium"
    return {"action": action, "candidate_id": candidate_id, "confidence": conf}


class LlmStrategy:
    """Bounded S3 candidate-ID selector (<=3 rounds, <=30s, <=120 candidates)."""

    def __init__(
        self,
        propose_fn: LlmProposeFn,
        *,
        max_rounds: int = MAX_LLM_ROUNDS,
        max_budget_s: float = MAX_LLM_BUDGET_S,
        max_candidates: int = MAX_LLM_CANDIDATES,
        diag_context: dict[str, str] | None = None,
    ) -> None:
        self._propose = propose_fn
        self.max_rounds = max(1, min(int(max_rounds), MAX_LLM_ROUNDS))
        self.max_budget_s = max(1.0, min(float(max_budget_s), MAX_LLM_BUDGET_S))
        self.max_candidates = max(1, min(int(max_candidates), MAX_LLM_CANDIDATES))
        self._diag_context = diag_context

    async def propose(
        self,
        scan: ScanResult,
        *,
        target: list[str],
        requested_leaf: str,
        prompt: str,
        expanded_parents: set[str],
        tried_ids: set[str],
        rejected_labels: frozenset[str],
        rounds_used: int,
        elapsed_s: float,
        remaining_deadline_s: float,
    ) -> tuple[LlmNavProposal | None, float]:
        """Run one bounded S3 round and return ``(validated_proposal, seconds_spent)``."""
        if rounds_used >= self.max_rounds:
            return None, 0.0
        rem_llm_s = min(self.max_budget_s - elapsed_s, remaining_deadline_s)
        if rem_llm_s <= 0.5:
            return None, 0.0

        payload, allowed_ids = build_llm_candidate_payload(
            scan,
            target=target,
            prompt=prompt,
            expanded_parents=expanded_parents,
            tried_ids=tried_ids,
            rejected_labels=rejected_labels,
            limit=self.max_candidates,
        )
        if not allowed_ids:
            return None, 0.0

        t0 = time.monotonic()
        try:
            raw = await asyncio.wait_for(self._propose(payload), timeout=rem_llm_s)
        except TimeoutError:
            spent = time.monotonic() - t0
            log_nav_diag(self._diag_context, "nav_llm", status="timeout", ms=int(spent * 1000))
            return None, spent
        except Exception as exc:
            spent = time.monotonic() - t0
            log_nav_diag(self._diag_context, "nav_llm", status="error", exc=type(exc).__name__, ms=int(spent * 1000))
            return None, spent
        spent = time.monotonic() - t0
        parsed = parse_llm_nav_response(raw)
        if parsed is None or parsed["action"] == "none" or not parsed["candidate_id"]:
            log_nav_diag(self._diag_context, "nav_llm", status="no_match", cands=len(allowed_ids), ms=int(spent * 1000))
            return None, spent

        cid = parsed["candidate_id"]
        action = parsed["action"]
        cand = scan.get(cid)
        # Invariant I-2: only candidate IDs present in this scan's safe allow-list are accepted.
        if cand is None or cid not in allowed_ids or cand.unsafe:
            log_nav_diag(
                self._diag_context, "nav_llm",
                status="discarded_out_of_bounds", action=action, cands=len(allowed_ids), ms=int(spent * 1000),
            )
            return None, spent
        if cid in tried_ids:
            log_nav_diag(self._diag_context, "nav_llm", status="discarded_repeat", ms=int(spent * 1000))
            return None, spent
        expanded_keys = {squash_label(p) for p in expanded_parents if squash_label(p)}
        cand_key = squash_label(cand.label)
        if (
            action == "open"
            and cand.kind == "toggle"
            and not cand.href_path
            and not cand.expanded
            and cand.visible
            and cand_key not in expanded_keys
            and not is_exact(requested_leaf, cand.label)
        ):
            # Model asked to "open" a collapsed parent toggle; treat as expand so the loop reveals children.
            action = "expand"
        if action == "expand":
            if not cand.visible or cand_key in expanded_keys:
                log_nav_diag(self._diag_context, "nav_llm", status="discarded_expand", ms=int(spent * 1000))
                return None, spent
            log_nav_diag(
                self._diag_context, "nav_llm",
                status="proposed", action="expand", conf=parsed["confidence"], ms=int(spent * 1000),
            )
            return LlmNavProposal(action="expand", candidate=cand, confidence=parsed["confidence"]), spent

        # action == "open": enforce rejection list and contrast-word guard (D-05).
        if squash_label(cand.label) in rejected_labels:
            log_nav_diag(self._diag_context, "nav_llm", status="discarded_rejected", ms=int(spent * 1000))
            return None, spent
        if contrast_conflict(requested_leaf, cand.label):
            log_nav_diag(self._diag_context, "nav_llm", status="discarded_contrast", ms=int(spent * 1000))
            return None, spent
        log_nav_diag(
            self._diag_context, "nav_llm",
            status="proposed", action="open", conf=parsed["confidence"], ms=int(spent * 1000),
        )
        return LlmNavProposal(action="open", candidate=cand, confidence=parsed["confidence"]), spent
