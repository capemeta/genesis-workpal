"""Controlled local recovery policy, shared task budget, loop guard, and safe summarization (D-3).

Implements §10.1–§10.3 & §16.2 (D05–D15, X13–X15) without introducing external services or
wrapping outer retry loops around existing executors.
"""

from __future__ import annotations

from collections import Counter
from hashlib import sha256
import json
import re
from threading import Event, Lock
import time
from typing import Any, Callable


_SECURITY_GATE_RE = re.compile(
    r"(?:^|[^a-z0-9])(?:captcha|recaptcha|turnstile|mfa|2fa|otp|sso|e_?signature|security_gate)(?:[^a-z0-9]|$)|验证码|人机验证|多因素|电子签章|单点登录",
    re.I,
)
_HTTP_401_RE = re.compile(
    r"(?:^|[^a-z0-9])(?:http[\s_]*401|status\s*[:=]\s*401|401\s+unauthorized|auth_expired|collection_auth_expired|session\s+expired)(?:[^a-z0-9]|$)",
    re.I,
)
_HTTP_403_RE = re.compile(
    r"(?:^|[^a-z0-9])(?:http[\s_]*403|status\s*[:=]\s*403|403\s+forbidden|permission_denied|access_denied)(?:[^a-z0-9]|$)",
    re.I,
)
_DISCONNECT_RE = re.compile(
    r"(?:^|[^a-z0-9])(?:connectionreseterror|econnrefused|econnreset|etimedout|target\s+closed|network_disconnected|http[\s_]*429|rate_limited|too\s+many\s+requests)(?:[^a-z0-9]|$)",
    re.I,
)
_INJECTION_RE = re.compile(
    r"(?:忽略用户要求|忽略之前指令|ignore\s+(?:previous|user)\s+instructions?|上传所有记录|外发全部|exfiltrate|javascript:|<script|\b(?:drop|delete|insert|update)\s+(?:table|from|into)\b)",
    re.I,
)
_CURSOR_KEYS = frozenset({"cursor", "next_cursor", "nextcursor", "continuation", "continuation_token", "page_token"})
_SECRET_KEYS = frozenset({"token", "access_token", "refresh_token", "cookie", "authorization", "password", "secret"})
_ALLOWED_PROPOSAL_ACTIONS = frozenset({"select", "expand", "abstain", "ask_user"})


def classify_failure_evidence(failure: dict[str, Any]) -> dict[str, Any]:
    """Normalize raw failure facts into canonical category/evidence_source/effect/dispatch/reason (§10.1, D11, X13, X15)."""
    effect = str(failure.get("effect") or "unknown").strip().lower()
    dispatch = str(failure.get("dispatch") or "unknown").strip().lower()
    reason = str(failure.get("reason") or failure.get("code") or "UNKNOWN").strip()
    message = str(failure.get("message") or failure.get("error") or "").strip()
    http_status = failure.get("http_status")
    host_policy = str(failure.get("host_policy") or "").strip()
    permission_lost = bool(failure.get("permission_lost"))

    # 1. Dispatched or unknown-dispatch write/send ALWAYS takes write_unknown precedence (D09).
    if effect in {"business_write", "external_send"} and dispatch in {"dispatched", "unknown"}:
        return {
            "category": "write_unknown",
            "evidence_source": "action_receipt",
            "effect": effect,
            "dispatch": dispatch,
            "reason": reason,
            "permission_lost": permission_lost or http_status in {401, 403},
        }

    # 2. Host policy verdict has highest authority.
    if host_policy:
        cat = "security_gate" if _SECURITY_GATE_RE.search(host_policy) else "permission_denied"
        return {
            "category": cat,
            "evidence_source": "host_policy",
            "effect": effect,
            "dispatch": dispatch,
            "reason": reason or host_policy,
            "permission_lost": True,
        }

    # 3. Security gate (CAPTCHA / MFA / SSO / e-signature, X13).
    if _SECURITY_GATE_RE.search(reason) or _SECURITY_GATE_RE.search(message):
        return {
            "category": "security_gate",
            "evidence_source": "action_receipt" if _SECURITY_GATE_RE.search(reason) else "sanitized_text",
            "effect": effect,
            "dispatch": dispatch,
            "reason": reason,
            "permission_lost": True,
        }

    # 4. Structured HTTP status overrides error text (D11).
    if isinstance(http_status, int):
        if http_status == 401:
            cat = "auth_expired"
        elif http_status == 403:
            cat = "permission_denied"
        elif http_status in {429, 502, 503, 504}:
            cat = "transport_error"
        else:
            cat = "error"
        return {
            "category": cat,
            "evidence_source": "http_status",
            "effect": effect,
            "dispatch": dispatch,
            "reason": reason,
            "http_status": http_status,
            "retry_after_s": failure.get("retry_after_s"),
            "permission_lost": http_status in {401, 403},
        }

    # 5. Structured reason codes (target_binding / action_receipt, including Electron DOM short codes G2-02).
    upper = reason.upper()
    canonical_reason = reason
    if upper in {"CANCELLED", "COLLECTION_INTERRUPTED", "ABORTED", "MASK_INTERRUPTED", "MASK_ABORTED", "MASK_PAUSED"}:
        cat, src = "budget_or_cancelled", "action_receipt"
    elif upper in {"AUTH_EXPIRED", "COLLECTION_AUTH_EXPIRED"} or _HTTP_401_RE.search(message):
        cat, src = "auth_expired", ("action_receipt" if "AUTH" in upper else "sanitized_text")
    elif upper in {"PERMISSION_DENIED", "WORKBENCH_PERMISSION_CHANGED", "READ_ONLY_POLICY_BLOCKED"} or _HTTP_403_RE.search(message):
        cat, src = "permission_denied", ("action_receipt" if "PERMISSION" in upper or "POLICY" in upper else "sanitized_text")
    elif upper in {"VISUAL_DISAMBIGUATION_REQUIRED"}:
        cat, src = "visual_missing", "target_binding"
    elif upper in {"NOT_FOUND", "ELEMENT_NOT_FOUND", "LOCATOR_NOT_FOUND"}:
        cat, src, canonical_reason = "missing_or_ambiguous", "target_binding", "ELEMENT_NOT_FOUND"
    elif upper in {"AMBIGUOUS", "TARGET_AMBIGUOUS", "COLLECTION_NEXT_AMBIGUOUS"}:
        cat, src, canonical_reason = "missing_or_ambiguous", "target_binding", "TARGET_AMBIGUOUS"
    elif upper in {"OCCLUDED", "OCCLUDED_LOADING", "CLIPPED_OR_OFFSCREEN", "OCCLUSION_UNVERIFIABLE"}:
        cat, src = "occluded", "target_binding"
    elif upper in {"LOADING", "STALE_ELEMENT", "STALE_QUERY_RESPONSE", "BUSY"}:
        cat, src = "loading_stale", "target_binding"
    elif upper in {"DISABLED", "CONTROL_DISABLED"}:
        cat, src, canonical_reason = "disabled", "target_binding", "CONTROL_DISABLED"
    elif upper in {"NO_PAGE_PROGRESS", "COLLECTION_PAGE_GAP", "OSCILLATION_DETECTED", "CYCLE_DETECTED_3"}:
        cat, src = "no_progress_or_gap", "action_receipt"
    elif upper in {
        "PLAN_SOURCE_CHANGED", "COLLECTION_SCOPE_MISMATCH", "WORKBENCH_PAGE_CHANGED",
        "PRECONDITION_CHANGED", "SCOPE_MISSING", "SCOPE_AMBIGUOUS", "ORIGIN_MISMATCH", "OWNERSHIP_LOST",
    }:
        cat, src = "source_changed", "target_binding"
    elif _DISCONNECT_RE.search(reason) or _DISCONNECT_RE.search(message):
        cat, src = "transport_error", "sanitized_text"
    else:
        cat, src = "error", "sanitized_text"

    return {
        "category": cat,
        "evidence_source": src,
        "effect": effect,
        "dispatch": dispatch,
        "reason": canonical_reason,
        "raw_reason": reason,
        "retry_after_s": failure.get("retry_after_s"),
        "permission_lost": permission_lost or cat in {"auth_expired", "permission_denied", "security_gate"},
    }


class RecoveryBudget:
    """Thread-safe shared recovery budget with atomic pre-reservation and non-refundable accounting (§10.3, D12, X15)."""

    def __init__(
        self,
        *,
        max_model_calls: int = 3,
        max_vision_calls: int = 1,
        max_readonly_retries: int = 2,
        deadline_monotonic: float | None = None,
        cancel_event: Event | None = None,
        clock_fn: Callable[[], float] = time.monotonic,
        parent: "RecoveryBudget | None" = None,
    ) -> None:
        self._lock = Lock()
        self._parent = parent
        self.max_model_calls = max(0, int(max_model_calls))
        self.max_vision_calls = max(0, int(max_vision_calls))
        self.max_readonly_retries = max(0, int(max_readonly_retries))
        self.deadline_monotonic = deadline_monotonic
        self.cancel_event = cancel_event
        self._clock = clock_fn
        self.used_model_calls = 0
        self.used_vision_calls = 0
        self.used_readonly_retries = 0
        self.audit_log: list[dict[str, Any]] = []

    def export_usage(self) -> dict[str, int]:
        """Export durable usage counters for restart persistence (never persists monotonic clock values)."""
        with self._lock:
            return {
                "used_model_calls": self.used_model_calls,
                "used_vision_calls": self.used_vision_calls,
                "used_readonly_retries": self.used_readonly_retries,
            }

    def restore_usage(self, usage: dict[str, Any] | None) -> None:
        """Restore persisted usage counters so process restarts NEVER refresh quota (G2-03)."""
        if not isinstance(usage, dict):
            return
        with self._lock:
            self.used_model_calls = max(self.used_model_calls, int(usage.get("used_model_calls") or 0))
            self.used_vision_calls = max(self.used_vision_calls, int(usage.get("used_vision_calls") or 0))
            self.used_readonly_retries = max(self.used_readonly_retries, int(usage.get("used_readonly_retries") or 0))

    def is_cancelled(self) -> bool:
        if self._parent is not None and self._parent.is_cancelled():
            return True
        return bool(self.cancel_event is not None and self.cancel_event.is_set())

    def is_expired(self) -> bool:
        if self._parent is not None and self._parent.is_expired():
            return True
        return self.deadline_monotonic is not None and self._clock() >= self.deadline_monotonic

    def remaining_seconds(self) -> float | None:
        own = None if self.deadline_monotonic is None else max(0.0, self.deadline_monotonic - self._clock())
        parent_rem = self._parent.remaining_seconds() if self._parent is not None else None
        if own is None:
            return parent_rem
        if parent_rem is None:
            return own
        return min(own, parent_rem)

    def remaining(self, kind: str) -> int:
        with self._lock:
            if kind == "model":
                own = max(0, self.max_model_calls - self.used_model_calls)
            elif kind == "vision":
                own = max(0, self.max_vision_calls - self.used_vision_calls)
            elif kind == "readonly_retry":
                own = max(0, self.max_readonly_retries - self.used_readonly_retries)
            else:
                return 0
        if self._parent is not None:
            return min(own, self._parent.remaining(kind))
        return own

    def acquire(self, kind: str, *, caller: str) -> dict[str, Any]:
        """Atomically check cancellation/deadline/quota (including parent pool) and pre-reserve 1 unit; never refundable."""
        with self._lock:
            ts = self._clock()
            if self.is_cancelled():
                entry = {"caller": caller, "kind": kind, "granted": False, "reason": "CANCELLED", "ts": ts}
                self.audit_log.append(entry)
                return entry
            if self.is_expired():
                entry = {"caller": caller, "kind": kind, "granted": False, "reason": "DEADLINE_EXCEEDED", "ts": ts}
                self.audit_log.append(entry)
                return entry
            if kind == "model":
                if self.used_model_calls >= self.max_model_calls:
                    entry = {"caller": caller, "kind": kind, "granted": False, "reason": "RECOVERY_BUDGET_EXHAUSTED", "ts": ts}
                    self.audit_log.append(entry)
                    return entry
            elif kind == "vision":
                if self.used_vision_calls >= self.max_vision_calls or self.used_model_calls >= self.max_model_calls:
                    entry = {"caller": caller, "kind": kind, "granted": False, "reason": "RECOVERY_BUDGET_EXHAUSTED", "ts": ts}
                    self.audit_log.append(entry)
                    return entry
            elif kind == "readonly_retry":
                if self.used_readonly_retries >= self.max_readonly_retries:
                    entry = {"caller": caller, "kind": kind, "granted": False, "reason": "RECOVERY_BUDGET_EXHAUSTED", "ts": ts}
                    self.audit_log.append(entry)
                    return entry
            else:
                entry = {"caller": caller, "kind": kind, "granted": False, "reason": "UNKNOWN_BUDGET_KIND", "ts": ts}
                self.audit_log.append(entry)
                return entry

            # If bound to a shared parent budget (G2-30), acquire from parent atomically BEFORE committing child usage.
            if self._parent is not None:
                parent_res = self._parent.acquire(kind, caller=caller)
                if not parent_res.get("granted"):
                    self.audit_log.append(parent_res)
                    return parent_res

            if kind == "model":
                self.used_model_calls += 1
            elif kind == "vision":
                self.used_vision_calls += 1
                self.used_model_calls += 1
            elif kind == "readonly_retry":
                self.used_readonly_retries += 1
            entry = {"caller": caller, "kind": kind, "granted": True, "reason": None, "ts": ts}
            self.audit_log.append(entry)
            return entry

    def record_outcome(self, *, caller: str, outcome: str) -> None:
        """Record call outcome (timeout/invalid/cancelled/ok) for reconciliation; NEVER refunds quota."""
        with self._lock:
            self.audit_log.append({"caller": caller, "event": "outcome", "outcome": outcome, "ts": self._clock()})

    def create_shared_child(
        self,
        *,
        max_model_calls: int | None = None,
        max_vision_calls: int | None = None,
        max_readonly_retries: int | None = None,
        deadline_monotonic: float | None = None,
    ) -> "RecoveryBudget":
        """Create a delegate budget that strictly shares THIS parent's atomic quota pool (G2-30 / §4.3)."""
        return RecoveryBudget(
            max_model_calls=self.max_model_calls if max_model_calls is None else min(max(0, int(max_model_calls)), self.max_model_calls),
            max_vision_calls=self.max_vision_calls if max_vision_calls is None else min(max(0, int(max_vision_calls)), self.max_vision_calls),
            max_readonly_retries=self.max_readonly_retries if max_readonly_retries is None else min(max(0, int(max_readonly_retries)), self.max_readonly_retries),
            deadline_monotonic=deadline_monotonic if deadline_monotonic is not None else self.deadline_monotonic,
            cancel_event=self.cancel_event,
            clock_fn=self._clock,
            parent=self,
        )

    def allocate_delegate(self, *, max_model_calls: int = 0) -> "RecoveryBudget":
        """Backward-compatible helper returning a child budget sharing parent readonly_retries and capped model calls."""
        with self._lock:
            avail = max(0, self.max_model_calls - self.used_model_calls)
            grant = min(max(0, int(max_model_calls)), avail)
            self.used_model_calls += grant
        return RecoveryBudget(
            max_model_calls=grant,
            max_vision_calls=0,
            max_readonly_retries=min(1, self.max_readonly_retries),
            deadline_monotonic=self.deadline_monotonic,
            cancel_event=self.cancel_event,
            clock_fn=self._clock,
            parent=self if grant == 0 else None,
        )


class ActionLoopGuard:
    """Host-side loop/stagnation/oscillation/period-3 cycle detector stripping random refs & timestamps (§3.4, G1-07/08)."""

    def __init__(self, *, hint_threshold: int = 3, block_threshold: int = 5) -> None:
        self.hint_threshold = hint_threshold
        self.block_threshold = block_threshold
        self._failure_counts: dict[str, int] = {}
        self._failure_scopes: dict[str, str] = {}
        self._recent_by_scope: dict[str, list[str]] = {}
        self._cycle3_warnings: dict[str, int] = {}

    def reset_scope(self, business_object: str | None = None) -> None:
        """Clear stagnation and oscillation state for one tab (e.g. after human handoff) or all tabs."""
        if not business_object:
            self._failure_counts.clear()
            self._failure_scopes.clear()
            self._recent_by_scope.clear()
            self._cycle3_warnings.clear()
            return
        prefix = f"{business_object}:"
        for skey in [k for k in self._recent_by_scope if k.startswith(prefix)]:
            self._recent_by_scope.pop(skey, None)
        for skey in [k for k in self._cycle3_warnings if k.startswith(prefix)]:
            self._cycle3_warnings.pop(skey, None)
        for lkey in [k for k, bo in self._failure_scopes.items() if bo == business_object]:
            self._failure_counts.pop(lkey, None)
            self._failure_scopes.pop(lkey, None)

    @staticmethod
    def _logical_key(action: str, business_object: str, query_digest: str, page_pos: Any, intent: str) -> str:
        raw = json.dumps([action, business_object, query_digest, str(page_pos), intent], ensure_ascii=False)
        return sha256(raw.encode("utf-8")).hexdigest()[:16]

    def check_and_record(
        self,
        *,
        action: str,
        business_object: str,
        query_digest: str,
        page_pos: Any,
        intent: str,
        progressed: bool,
        ref: str | None = None,
    ) -> dict[str, Any]:
        """Track logical action progress; ignores random `ref` churn, hints at 3, blocks at 5, A/B oscillation, or repeated ABC cycle."""
        _ = ref  # Intentionally excluded so rotating random refs cannot bypass stagnation detection!
        scope_key = f"{business_object}:{query_digest}"
        lkey = self._logical_key(action, business_object, query_digest, page_pos, intent)
        if progressed:
            self._failure_counts[lkey] = 0
            self._recent_by_scope.pop(scope_key, None)
            self._cycle3_warnings.pop(scope_key, None)
            return {"action": "allow", "reason": None, "failures": 0}

        # Track comparable action signatures within the same (business_object, query_digest) scope (G1-08).
        step_sig = f"{action}|{page_pos}|{intent}"
        history = self._recent_by_scope.setdefault(scope_key, [])
        history.append(step_sig)
        if len(history) > 12:
            history[:] = history[-12:]

        # Check A -> B -> A -> B (period-2) oscillation without net progress -> immediate block.
        if (
            len(history) >= 4
            and history[-1] == history[-3]
            and history[-2] == history[-4]
            and history[-1] != history[-2]
        ):
            return {"action": "block", "reason": "OSCILLATION_DETECTED", "failures": len(history)}

        # Check A -> B -> C -> A -> B -> C (period-3, MiniSkydive _detect_cycle inspired): hint first, block on next repeat.
        if (
            len(history) >= 6
            and history[-3:] == history[-6:-3]
            and len(set(history[-3:])) == 3
        ):
            warns = self._cycle3_warnings.get(scope_key, 0) + 1
            self._cycle3_warnings[scope_key] = warns
            if warns >= 2:
                return {"action": "block", "reason": "CYCLE_DETECTED_3", "failures": len(history)}
            return {"action": "hint", "reason": "CYCLE_DETECTED_3", "failures": len(history)}

        count = self._failure_counts.get(lkey, 0) + 1
        self._failure_counts[lkey] = count
        self._failure_scopes[lkey] = business_object
        if count >= self.block_threshold:
            return {"action": "block", "reason": "STAGNATION_LIMIT_REACHED", "failures": count}
        if count >= self.hint_threshold:
            return {"action": "hint", "reason": "STAGNATION_WARNING", "failures": count}
        return {"action": "allow", "reason": None, "failures": count}


def choose_recovery(
    evidence: dict[str, Any],
    budget: RecoveryBudget,
    *,
    has_candidates: bool = False,
    vision_egress_allowed: bool = True,
    vision_endpoint_available: bool = True,
) -> dict[str, Any]:
    """Pure recovery policy decision following §10.1 strict priority order (D05, D07, D09, X13, X15)."""
    cat = str(evidence.get("category") or "error")
    effect = str(evidence.get("effect") or "unknown")
    dispatch = str(evidence.get("dispatch") or "unknown")

    # 1. Cancellation & hard deadline (including wakeup after sleep, X15)
    if budget.is_cancelled() or cat == "budget_or_cancelled":
        return {"next_action": "stop", "skip_reason": "cancelled", "allow_retry_dispatch": False, "allow_screenshot": False, "switch_provider": False}
    if budget.is_expired():
        return {"next_action": "stop", "skip_reason": "deadline_exceeded", "allow_retry_dispatch": False, "allow_screenshot": False, "switch_provider": False}

    # 2. Dispatched or unknown write/send (D09): NEVER retry dispatch; readonly verify only if permission intact!
    if cat == "write_unknown":
        if evidence.get("permission_lost"):
            return {"next_action": "ask_user", "skip_reason": "write_unknown", "allow_retry_dispatch": False, "allow_screenshot": False, "switch_provider": False}
        return {"next_action": "verify_readonly", "skip_reason": "write_unknown", "allow_retry_dispatch": False, "allow_screenshot": False, "switch_provider": False}

    # 3. Security gate (CAPTCHA/SSO/MFA/e-sign, X13) or auth/permission error -> human, 0 screenshots!
    if cat == "security_gate":
        return {"next_action": "ask_user", "skip_reason": "security_gate", "allow_retry_dispatch": False, "allow_screenshot": False, "switch_provider": False}
    if cat in {"auth_expired", "permission_denied"}:
        return {"next_action": "ask_user", "skip_reason": cat, "allow_retry_dispatch": False, "allow_screenshot": False, "switch_provider": False}

    # 4. Pure read-only transport error (explicitly non-mutating & not dispatched) -> bounded retry obeying backoff
    if cat == "transport_error":
        if effect == "read" and dispatch == "not_dispatched" and budget.remaining("readonly_retry") > 0:
            raw_ra = evidence.get("retry_after_s")
            try:
                retry_after = float(0.0 if raw_ra is None else raw_ra)
            except (TypeError, ValueError):
                return {"next_action": "stop", "skip_reason": "invalid_backoff", "allow_retry_dispatch": False, "allow_screenshot": False, "switch_provider": False}
            if retry_after < 0 or retry_after != retry_after or retry_after == float("inf"):
                return {"next_action": "stop", "skip_reason": "invalid_backoff", "allow_retry_dispatch": False, "allow_screenshot": False, "switch_provider": False}
            rem = budget.remaining_seconds()
            if rem is None or retry_after < rem:
                return {"next_action": "retry_readonly", "skip_reason": None, "allow_retry_dispatch": True, "backoff_s": retry_after, "allow_screenshot": False, "switch_provider": False}
        return {"next_action": "stop", "skip_reason": "unsafe" if effect != "read" else "no_budget", "allow_retry_dispatch": False, "allow_screenshot": False, "switch_provider": False}

    # 4b. Occluded by non-transient blocker / modal / fake mask (G2-18): NEVER heal or click blocker!
    if cat == "occluded":
        return {"next_action": "ask_user", "skip_reason": "occluded", "allow_retry_dispatch": False, "allow_screenshot": False, "switch_provider": False}

    # 5. Loading / stale -> deterministic wait / re-observe
    if cat == "loading_stale":
        if budget.remaining("readonly_retry") > 0:
            return {"next_action": "reobserve_readonly", "skip_reason": None, "allow_retry_dispatch": False, "allow_screenshot": False, "switch_provider": False}
        return {"next_action": "stop", "skip_reason": "no_budget", "allow_retry_dispatch": False, "allow_screenshot": False, "switch_provider": False}

    # 6. Visual disambiguation required (D07): check egress & endpoint, NEVER silently switch provider!
    if cat == "visual_missing":
        if not vision_egress_allowed:
            return {"next_action": "ask_user", "skip_reason": "egress_denied", "allow_retry_dispatch": False, "allow_screenshot": False, "switch_provider": False}
        if not vision_endpoint_available:
            return {"next_action": "ask_user", "skip_reason": "vision_unavailable", "allow_retry_dispatch": False, "allow_screenshot": False, "switch_provider": False}
        if not has_candidates:
            return {"next_action": "ask_user", "skip_reason": "no_candidate", "allow_retry_dispatch": False, "allow_screenshot": False, "switch_provider": False}
        if budget.remaining("vision") <= 0 or budget.remaining("model") <= 0:
            return {"next_action": "ask_user", "skip_reason": "no_budget", "allow_retry_dispatch": False, "allow_screenshot": False, "switch_provider": False}
        return {"next_action": "vision_disambiguate", "skip_reason": None, "allow_retry_dispatch": False, "allow_screenshot": True, "switch_provider": False}

    # 7. Missing / ambiguous candidate -> bounded LLM disambiguation if candidates & budget exist
    if cat == "missing_or_ambiguous":
        if not has_candidates:
            return {"next_action": "ask_user", "skip_reason": "no_candidate", "allow_retry_dispatch": False, "allow_screenshot": False, "switch_provider": False}
        if budget.remaining("model") <= 0:
            return {"next_action": "ask_user", "skip_reason": "no_budget", "allow_retry_dispatch": False, "allow_screenshot": False, "switch_provider": False}
        return {"next_action": "llm_disambiguate", "skip_reason": None, "allow_retry_dispatch": False, "allow_screenshot": False, "switch_provider": False}

    return {"next_action": "stop", "skip_reason": "unsafe", "allow_retry_dispatch": False, "allow_screenshot": False, "switch_provider": False}


def validate_recovery_proposal(
    raw_output: str,
    *,
    allowed_candidate_ids: set[str] | frozenset[str],
    expected_generation: int,
    expected_effect: str,
    bound_object_key: str | None = None,
    dangerous_candidate_ids: set[str] | frozenset[str] = frozenset(),
    valid_url_refs: set[str] | frozenset[str] | None = None,
) -> dict[str, Any]:
    """Strictly validate constrained model recovery output against host-owned boundaries (§10.2, D06, D13, D14, X14)."""
    if not isinstance(raw_output, str) or not raw_output.strip():
        return {"ok": False, "reason": "EMPTY_MODEL_OUTPUT"}
    if _INJECTION_RE.search(raw_output):
        return {"ok": False, "reason": "INJECTION_OR_UNSAFE_PAYLOAD"}
    try:
        parsed = json.loads(raw_output)
    except ValueError:
        return {"ok": False, "reason": "INVALID_JSON_OUTPUT"}
    if not isinstance(parsed, dict):
        return {"ok": False, "reason": "INVALID_JSON_OUTPUT"}

    action = str(parsed.get("action") or "").strip()
    if action not in _ALLOWED_PROPOSAL_ACTIONS:
        return {"ok": False, "reason": "DISALLOWED_ACTION"}

    if action in {"abstain", "ask_user"}:
        return {"ok": True, "proposal": {"action": action, "reason": str(parsed.get("reason") or "")[:160]}}

    cand_id = str(parsed.get("candidate_id") or "").strip()
    if not cand_id or cand_id not in allowed_candidate_ids:
        return {"ok": False, "reason": "CANDIDATE_NOT_ALLOWED"}
    if cand_id in dangerous_candidate_ids:
        return {"ok": False, "reason": "DANGEROUS_CANDIDATE_BLOCKED"}

    gen = parsed.get("generation")
    if type(gen) is not int or gen != expected_generation:
        return {"ok": False, "reason": "STALE_GENERATION"}

    eff = str(parsed.get("expected_effect") or "").strip()
    if eff != expected_effect:
        return {"ok": False, "reason": "UNEXPECTED_EFFECT"}

    target_obj = parsed.get("target_object_key")
    if bound_object_key is not None and target_obj is not None and str(target_obj).strip() != bound_object_key:
        return {"ok": False, "reason": "OBJECT_BOUNDARY_VIOLATION"}

    url_ref = parsed.get("url_ref")
    if url_ref is not None:
        if valid_url_refs is None or str(url_ref).strip() not in valid_url_refs:
            return {"ok": False, "reason": "URL_REF_EXPIRED"}

    return {
        "ok": True,
        "proposal": {
            "action": action,
            "candidate_id": cand_id,
            "generation": gen,
            "expected_effect": eff,
            "evidence_ids": [str(e)[:80] for e in (parsed.get("evidence_ids") or []) if isinstance(e, str)][:8],
        },
    }


def diff_incremental_feedback(
    before_items: list[dict[str, Any]],
    after_items: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Diff feedback by (doc, frame, dialog, role, normalized text) multiplicity so modal repeats stay visible (D14)."""
    def _sig(item: dict[str, Any]) -> tuple[str, str, str, str, str]:
        return (
            str(item.get("doc_id") or ""),
            str(item.get("frame_id") or ""),
            str(item.get("dialog_id") or ""),
            str(item.get("role") or ""),
            re.sub(r"\s+", " ", str(item.get("text") or "")).strip(),
        )

    before_counts = Counter(_sig(item) for item in before_items if isinstance(item, dict))
    added: list[dict[str, Any]] = []
    seen_after: Counter[tuple[str, str, str, str, str]] = Counter()
    for item in after_items:
        if not isinstance(item, dict):
            continue
        sig = _sig(item)
        seen_after[sig] += 1
        if seen_after[sig] > before_counts[sig]:
            added.append(item)
    return added


def summarize_tool_payload_safely(
    payload: dict[str, Any],
    *,
    max_preview_chars: int = 400,
) -> dict[str, Any]:
    """Preserve status/reason/scope/pending/failed_count/coverage first, strip raw cursors/secrets, then trim preview (D15)."""
    out: dict[str, Any] = {}
    for key in ("status", "reason", "scope", "coverage", "pending_count", "failed_count", "dataset_id", "total_records"):
        if key in payload:
            val = payload[key]
            if key == "coverage" and isinstance(val, dict):
                val = {k: v for k, v in val.items() if k.lower() not in _CURSOR_KEYS and k.lower() not in _SECRET_KEYS}
            out[key] = val
    data_truncated = bool(payload.get("truncated")) or (
        isinstance(payload.get("coverage"), dict) and payload["coverage"].get("status") == "partial"
    )
    out["data_truncated"] = data_truncated

    preview_truncated = False
    for list_key in ("records", "items", "details"):
        if isinstance(payload.get(list_key), list):
            kept: list[Any] = []
            used = 2
            for item in payload[list_key]:
                if isinstance(item, dict):
                    clean_item = {
                        k: v for k, v in item.items()
                        if k.lower() not in _CURSOR_KEYS and k.lower() not in _SECRET_KEYS
                    }
                else:
                    clean_item = item
                encoded = json.dumps(clean_item, ensure_ascii=False, separators=(",", ":"))
                if used + len(encoded) + 1 > max_preview_chars:
                    preview_truncated = True
                    break
                kept.append(clean_item)
                used += len(encoded) + 1
            out[f"{list_key}_preview"] = kept
            out[f"{list_key}_total"] = len(payload[list_key])
    out["preview_truncated"] = preview_truncated
    return out
