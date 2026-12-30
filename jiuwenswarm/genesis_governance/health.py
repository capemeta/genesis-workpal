"""In-memory health snapshot aggregator (never persisted in the reliable queue)."""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from typing import Any

_COMPONENTS = frozenset({"desktop", "web", "agent", "model_proxy", "workbench", "updater", "sync"})
_ERROR_CODES = frozenset(
    {
        "AUTH_EXPIRED",
        "POLICY_DENIED",
        "POLICY_UNAVAILABLE",
        "GATEWAY_UNAVAILABLE",
        "USER_CANCELLED",
        "STREAM_INTERRUPTED",
        "DELIVERY_FAILED",
        "AUDIT_UNAVAILABLE",
        "OTHER",
        "START_FAILED",
        "PROCESS_EXIT",
        "UPDATE_FAILED",
        "QUEUE_PRESSURE",
        "DEPENDENCY_DOWN",
    }
)
_SATURATE = 65535


def latency_bucket(duration_ms: float) -> str:
    if duration_ms < 1000:
        return "lt_1s"
    if duration_ms < 5000:
        return "1_5s"
    return "gt_5s"


def pending_bucket(pending_count: int) -> str:
    if pending_count <= 0:
        return "empty"
    if pending_count <= 50:
        return "1_50"
    if pending_count <= 500:
        return "51_500"
    return "gt_500"


class HealthAggregator:
    """Merges and rate-limits bounded diagnostic state without recursion."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counts: "OrderedDict[tuple[str, str], int]" = OrderedDict()
        self._other_count = 0
        self._last_sent_at = 0.0
        self._last_fault_at = 0.0
        self._last_recovered = True

    def record_error(self, component: str, code: str, *, delta: int = 1) -> None:
        """Merge a runtime error bucket. Callers must never pass raw messages or logs."""
        comp = component if component in _COMPONENTS else "desktop"
        error_code = code if code in _ERROR_CODES else "OTHER"
        try:
            with self._lock:
                key = (comp, error_code)
                current = self._counts.get(key, 0)
                if current >= _SATURATE:
                    return
                if current == 0 and len(self._counts) >= 32:
                    self._other_count = min(_SATURATE, self._other_count + delta)
                    return
                self._counts[key] = min(_SATURATE, current + max(0, delta))
                self._last_recovered = False
        except Exception:  # noqa: BLE001
            pass

    def mark_recovered(self) -> bool:
        """Return True when this call is the first recovery after faults."""
        try:
            with self._lock:
                if self._last_recovered:
                    return False
                self._last_recovered = True
                return True
        except Exception:  # noqa: BLE001
            return False

    def should_emit_fault(self, *, now: float | None = None, min_interval_s: float = 300.0) -> bool:
        now_ts = time.monotonic() if now is None else now
        with self._lock:
            if now_ts - self._last_fault_at >= min_interval_s:
                self._last_fault_at = now_ts
                return True
            return False

    def mark_sent(self, *, now: float | None = None) -> None:
        with self._lock:
            self._last_sent_at = time.monotonic() if now is None else now

    def build_snapshot(
        self,
        *,
        phase: str,
        pending_count: int,
        latency_ms: float | None = None,
        reason_code: str | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            counts = list(self._counts.items())
            other = self._other_count
        return self._format_snapshot(
            counts=counts,
            other=other,
            phase=phase,
            pending_count=pending_count,
            latency_ms=latency_ms,
            reason_code=reason_code,
        )

    def take_snapshot(
        self,
        *,
        phase: str,
        pending_count: int,
        latency_ms: float | None = None,
        reason_code: str | None = None,
    ) -> tuple[dict[str, Any], dict[tuple[str, str], int], int]:
        """Atomically drain current error buckets into a snapshot so concurrent new errors are never lost."""
        with self._lock:
            drained_counts = dict(self._counts)
            drained_other = self._other_count
            self._counts.clear()
            self._other_count = 0
        snapshot = self._format_snapshot(
            counts=list(drained_counts.items()),
            other=drained_other,
            phase=phase,
            pending_count=pending_count,
            latency_ms=latency_ms,
            reason_code=reason_code,
        )
        return snapshot, drained_counts, drained_other

    def merge_back(self, drained_counts: dict[tuple[str, str], int], drained_other: int) -> None:
        """Restore unsent error counts after a failed health report for the same identity/stream."""
        try:
            with self._lock:
                for key, count in drained_counts.items():
                    if count <= 0:
                        continue
                    current = self._counts.get(key, 0)
                    if current == 0 and len(self._counts) >= 32:
                        self._other_count = min(_SATURATE, self._other_count + count)
                    else:
                        self._counts[key] = min(_SATURATE, current + count)
                if drained_other > 0:
                    self._other_count = min(_SATURATE, self._other_count + drained_other)
                if drained_counts or drained_other > 0:
                    self._last_recovered = False
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _format_snapshot(
        *,
        counts: list[tuple[tuple[str, str], int]],
        other: int,
        phase: str,
        pending_count: int,
        latency_ms: float | None = None,
        reason_code: str | None = None,
    ) -> dict[str, Any]:
        errors: list[dict[str, Any]] = []
        top_sum = 0
        for (component, code), count in counts[:3]:
            clamped = min(_SATURATE, max(0, int(count)))
            errors.append({"component": component, "code": code, "count": clamped})
            top_sum += clamped
        overflow = sum(max(0, int(count)) for _, count in counts[3:])
        effective_other = min(_SATURATE, max(0, int(other)) + overflow)
        total_errors = top_sum + effective_other
        if counts and reason_code is None:
            reason_code = counts[0][0][1]
        if total_errors == 0:
            result = "ok"
        elif len(counts) > 3 or total_errors >= 20:
            result = "failed" if total_errors >= 100 else "degraded"
        else:
            result = "degraded"
        return {
            "phase": phase if phase in {"ready", "upgrade", "sync", "runtime"} else "ready",
            "result": result,
            "reason_code": reason_code if reason_code in _ERROR_CODES else (counts[0][0][1] if counts else None),
            "latency_bucket": latency_bucket(latency_ms) if latency_ms is not None else None,
            "pending_bucket": pending_bucket(pending_count),
            "errors": errors,
            "other_count": effective_other,
        }

    def clear_counts(self) -> None:
        with self._lock:
            self._counts.clear()
            self._other_count = 0

    def reset(self) -> None:
        with self._lock:
            self._counts.clear()
            self._other_count = 0
            self._last_sent_at = 0.0
            self._last_fault_at = 0.0
            self._last_recovered = True
