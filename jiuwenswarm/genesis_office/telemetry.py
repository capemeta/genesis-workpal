"""Sanitized observability telemetry for WorkPal Online Office (§10).

Strict privacy invariant:
- ONLY allowlisted operational metadata is accepted and stored:
  event, format, durationMs, sizeBucket, outcome, errorCode, reasonCode,
  engineVersion, contractVersion, sessionHash, timestamp.
- Document text, formulas, paths, filenames, raw IDs, screenshots, prompts,
  and approval contents are NEVER recorded and any non-allowlisted input keys
  are silently dropped.
"""

from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
import hashlib
import math
import threading
from typing import Any

OFFICE_CONTRACT_VERSION = "v1"
OFFICE_ENGINE_VERSION = "workpal-office-1.0"

ALLOWED_EVENTS: frozenset[str] = frozenset(
    {
        "session_open",
        "session_close",
        "save",
        "save_copy",
        "export",
        "restore_version",
        "compare_versions",
        "proposal_create",
        "proposal_apply",
        "proposal_reject",
        "create_blank",
        "pdf_render",
        "pdf_region",
        "conflict",
        "error",
    }
)

ALLOWED_FORMATS: frozenset[str] = frozenset({"xlsx", "docx", "pptx", "pdf", "unknown"})

ALLOWED_OUTCOMES: frozenset[str] = frozenset({"ok", "conflict", "rejected", "degraded", "error"})

ALLOWED_SIZE_BUCKETS: frozenset[str] = frozenset(
    {"<100KB", "100KB-1MB", "1MB-10MB", ">10MB", "unknown"}
)

_MAX_EVENTS = 2000


def size_bucket(byte_size: int | None) -> str:
    """Bucket a file size into coarse privacy-preserving bands."""
    if byte_size is None or not isinstance(byte_size, int) or byte_size < 0:
        return "unknown"
    if byte_size < 100 * 1024:
        return "<100KB"
    if byte_size < 1024 * 1024:
        return "100KB-1MB"
    if byte_size < 10 * 1024 * 1024:
        return "1MB-10MB"
    return ">10MB"


def hash_session_token(raw_id: str | None) -> str:
    """One-way truncated SHA-256 hash so raw session/document IDs are never stored."""
    if not raw_id:
        return "anon"
    digest = hashlib.sha256(str(raw_id).encode("utf-8")).hexdigest()
    return digest[:12]


def _clean_code(value: Any, *, max_len: int = 64) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = "".join(ch for ch in value.strip() if ch.isalnum() or ch in {"_", ".", "-"})
    return cleaned[:max_len] if cleaned else None


def _percentile(sorted_values: list[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return round(sorted_values[0], 2)
    rank = (pct / 100.0) * (len(sorted_values) - 1)
    low = int(math.floor(rank))
    high = int(math.ceil(rank))
    if low == high:
        return round(sorted_values[low], 2)
    frac = rank - low
    return round(sorted_values[low] * (1.0 - frac) + sorted_values[high] * frac, 2)


class SanitizedOfficeTelemetry:
    """Thread-safe bounded ring buffer for sanitized Office operational telemetry."""

    def __init__(self, max_events: int = _MAX_EVENTS) -> None:
        self._lock = threading.RLock()
        self._events: deque[dict[str, Any]] = deque(maxlen=max(100, max_events))

    def clear(self) -> None:
        with self._lock:
            self._events.clear()

    def record(
        self,
        *,
        event: str,
        doc_format: str = "unknown",
        duration_ms: float | int | None = None,
        byte_size: int | None = None,
        size_bucket_override: str | None = None,
        outcome: str = "ok",
        error_code: str | None = None,
        reason_code: str | None = None,
        session_id: str | None = None,
        engine_version: str | None = None,
    ) -> dict[str, Any]:
        """Sanitize and record a single operational event."""
        norm_event = event if event in ALLOWED_EVENTS else "error"
        norm_fmt = doc_format.lower() if isinstance(doc_format, str) and doc_format.lower() in ALLOWED_FORMATS else "unknown"
        norm_outcome = outcome if outcome in ALLOWED_OUTCOMES else "error"

        if size_bucket_override in ALLOWED_SIZE_BUCKETS:
            bucket = size_bucket_override
        else:
            bucket = size_bucket(byte_size)

        dur_val: float | None = None
        if isinstance(duration_ms, (int, float)) and not isinstance(duration_ms, bool):
            if math.isfinite(float(duration_ms)) and float(duration_ms) >= 0:
                dur_val = round(min(float(duration_ms), 600_000.0), 2)

        entry: dict[str, Any] = {
            "event": norm_event,
            "format": norm_fmt,
            "durationMs": dur_val,
            "sizeBucket": bucket,
            "outcome": norm_outcome,
            "errorCode": _clean_code(error_code),
            "reasonCode": _clean_code(reason_code),
            "engineVersion": _clean_code(engine_version) or OFFICE_ENGINE_VERSION,
            "contractVersion": OFFICE_CONTRACT_VERSION,
            "sessionHash": hash_session_token(session_id),
            "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        with self._lock:
            self._events.append(entry)
        return entry

    def record_client_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Extract ONLY allowlisted keys from an untrusted client telemetry payload."""
        if not isinstance(payload, dict):
            return self.record(event="error", outcome="error", error_code="INVALID_PAYLOAD")
        return self.record(
            event=str(payload.get("event") or "error"),
            doc_format=str(payload.get("format") or "unknown"),
            duration_ms=payload.get("durationMs"),
            size_bucket_override=payload.get("sizeBucket") if isinstance(payload.get("sizeBucket"), str) else None,
            outcome=str(payload.get("outcome") or "ok"),
            error_code=payload.get("errorCode"),
            reason_code=payload.get("reasonCode"),
            session_id=payload.get("sessionId") if isinstance(payload.get("sessionId"), str) else None,
            engine_version=payload.get("engineVersion"),
        )

    def recent_events(self, limit: int = 50) -> list[dict[str, Any]]:
        safe_limit = max(1, min(int(limit), 500))
        with self._lock:
            items = list(self._events)
        return items[-safe_limit:]

    def summary(self) -> dict[str, Any]:
        """Aggregate sanitized metrics per format and event type."""
        with self._lock:
            items = list(self._events)

        by_format: dict[str, dict[str, Any]] = {}
        error_counts: dict[str, int] = {}

        for fmt in ("xlsx", "docx", "pptx", "pdf"):
            fmt_events = [e for e in items if e["format"] == fmt]
            open_durs = sorted(
                float(e["durationMs"])
                for e in fmt_events
                if e["event"] == "session_open" and isinstance(e["durationMs"], (int, float))
            )
            save_events = [e for e in fmt_events if e["event"] == "save"]
            save_durs = sorted(
                float(e["durationMs"])
                for e in save_events
                if isinstance(e["durationMs"], (int, float))
            )
            save_ok = sum(1 for e in save_events if e["outcome"] == "ok")
            save_conflict = sum(1 for e in save_events if e["outcome"] == "conflict")
            save_total = len(save_events)
            by_format[fmt] = {
                "totalEvents": len(fmt_events),
                "openCount": len(open_durs),
                "openLatencyMs": {
                    "p50": _percentile(open_durs, 50),
                    "p95": _percentile(open_durs, 95),
                },
                "saveCount": save_total,
                "saveSuccessRate": round(save_ok / save_total, 4) if save_total else 1.0,
                "saveConflictRate": round(save_conflict / save_total, 4) if save_total else 0.0,
                "saveLatencyMs": {
                    "p50": _percentile(save_durs, 50),
                    "p95": _percentile(save_durs, 95),
                },
            }

        for e in items:
            code = e.get("errorCode")
            if code:
                error_counts[code] = error_counts.get(code, 0) + 1

        return {
            "contractVersion": OFFICE_CONTRACT_VERSION,
            "engineVersion": OFFICE_ENGINE_VERSION,
            "totalEvents": len(items),
            "byFormat": by_format,
            "errorCounts": error_counts,
        }


_GLOBAL_TELEMETRY = SanitizedOfficeTelemetry()


def get_office_telemetry() -> SanitizedOfficeTelemetry:
    """Return process-wide sanitized Office telemetry collector."""
    return _GLOBAL_TELEMETRY
