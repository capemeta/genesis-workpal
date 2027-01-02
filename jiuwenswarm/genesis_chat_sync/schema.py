"""Standard chat archive record builder, credential redaction, and UTF-8 safe truncation.

Strictly matches Platform ``services/workpal_audit/chat_archive_service.py`` contract:
- Allowed record keys: message_uid, surface, raw_session_id, turn_id, seq_in_turn, role,
  content, content_bytes, truncated, created_at, outcome, model_name, task_ref, surface_meta.
- Allowed surface_meta keys: app_key, assistant_ref, mode (<= 2048 B).
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import re
from typing import Any

MAX_CONTENT_BYTES = 16384
MAX_SURFACE_META_BYTES = 2048
_ALLOWED_OUTCOMES = frozenset({"succeeded", "failed", "cancelled", "blocked", "unknown"})
_SAFE_SHORT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")
_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)

# Client-side credential redaction aligned with Platform's server-side safety net.
_PEM_KEY_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
)
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")
_BEARER_RE = re.compile(r"(?i)\b(Bearer\s+)[A-Za-z0-9._~+/=-]{16,}")
_API_KEY_RE = re.compile(
    r"\b(?:(?:sk|ak|pk|rk)-[A-Za-z0-9_-]{16,}|(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|xox[baprs]-[A-Za-z0-9-]{10,})\b",
)
_DSN_CRED_RE = re.compile(
    r"(?i)\b((?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis|amqp)://[^:\s/@]+:)[^@\s/]+(@)",
)


def redact_credentials(text_val: str) -> str:
    """Mask private keys, JWTs, Bearer tokens, API keys, and DSN passwords."""
    out = _PEM_KEY_RE.sub("[REDACTED_PRIVATE_KEY]", text_val)
    out = _JWT_RE.sub("[REDACTED_JWT]", out)
    out = _BEARER_RE.sub(r"\1[REDACTED_TOKEN]", out)
    out = _API_KEY_RE.sub("[REDACTED_SECRET]", out)
    out = _DSN_CRED_RE.sub(r"\1[REDACTED_PASSWORD]\2", out)
    return out


def truncate_utf8_bytes(text_val: str, max_bytes: int) -> tuple[str, bool, int]:
    """Truncate text cleanly on a UTF-8 codepoint boundary."""
    encoded = text_val.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text_val, False, len(encoded)
    cut = encoded[:max_bytes].decode("utf-8", errors="ignore")
    return cut, True, len(cut.encode("utf-8"))


def compute_message_uid(
    *,
    surface: str,
    raw_session_id: str,
    turn_id: str,
    role: str,
    seq_in_turn: int,
) -> str:
    raw = f"{surface}|{raw_session_id}|{turn_id}|{role}|{seq_in_turn}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _clean_identifier(value: Any, *, max_len: int = 128) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = "".join(ch for ch in value.strip() if ord(ch) >= 32 and ord(ch) != 127)
    if not cleaned:
        return None
    return cleaned[:max_len]


def _normalize_outcome(outcome: str | None) -> str:
    raw = str(outcome or "").strip().lower()
    if raw in ("succeeded", "completed", "generated", "paused"):
        return "succeeded"
    if raw in ("cancelled", "stopped"):
        return "cancelled"
    if raw == "blocked":
        return "blocked"
    if raw == "failed":
        return "failed"
    return "unknown"


def _sanitize_surface_meta(raw: dict[str, Any] | None) -> dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    cleaned: dict[str, str] = {}
    for key in ("app_key", "assistant_ref", "mode"):
        val = _clean_identifier(raw.get(key), max_len=64)
        if not val:
            continue
        if key in ("app_key", "assistant_ref") and not _SAFE_SHORT_RE.match(val):
            continue
        cleaned[key] = val
    encoded = json.dumps(cleaned, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(encoded) > MAX_SURFACE_META_BYTES:
        return {}
    return cleaned


def _format_utc_iso(dt: datetime | None = None) -> str:
    now = dt or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def build_turn_records(
    *,
    archive_level: str,
    max_content_bytes: int,
    surface: str,
    raw_session_id: str,
    turn_id: str,
    user_text: str | None,
    assistant_text: str | None,
    outcome: str,
    model_name: str | None = None,
    task_ref: str | None = None,
    surface_meta: dict[str, Any] | None = None,
    created_at: datetime | None = None,
) -> list[dict[str, Any]]:
    """Build 1 or 2 standard chat-archive record dicts for a terminal turn."""
    clean_session = _clean_identifier(raw_session_id, max_len=128)
    clean_turn = _clean_identifier(turn_id, max_len=128)
    if not clean_session or not clean_turn:
        return []
    if archive_level not in ("metadata_only", "full_text"):
        return []

    norm_outcome = _normalize_outcome(outcome)
    clean_model = _clean_identifier(model_name, max_len=128)
    clean_task_ref = task_ref.strip().lower() if isinstance(task_ref, str) and _UUID_RE.match(task_ref.strip()) else None
    clean_meta = _sanitize_surface_meta(surface_meta)
    ts_str = _format_utc_iso(created_at)
    limit = max(1024, min(MAX_CONTENT_BYTES, int(max_content_bytes or MAX_CONTENT_BYTES)))

    entries: list[tuple[int, str, str | None]] = []
    if user_text is not None or archive_level == "metadata_only":
        entries.append((0, "user", user_text))
    if assistant_text is not None or norm_outcome in ("succeeded", "failed", "cancelled", "blocked"):
        entries.append((1, "assistant", assistant_text))

    records: list[dict[str, Any]] = []
    for seq, role, raw_text in entries:
        if archive_level == "metadata_only" or raw_text is None:
            content: str | None = None
            content_bytes = 0
            truncated = False
        else:
            sanitized = str(raw_text).replace("\x00", "")
            redacted = redact_credentials(sanitized)
            content, truncated, content_bytes = truncate_utf8_bytes(redacted, limit)
        rec: dict[str, Any] = {
            "message_uid": compute_message_uid(
                surface=surface,
                raw_session_id=clean_session,
                turn_id=clean_turn,
                role=role,
                seq_in_turn=seq,
            ),
            "surface": surface,
            "raw_session_id": clean_session,
            "turn_id": clean_turn,
            "seq_in_turn": seq,
            "role": role,
            "content": content,
            "content_bytes": content_bytes,
            "truncated": truncated,
            "created_at": ts_str,
            "outcome": norm_outcome,
            "surface_meta": clean_meta,
        }
        if clean_model is not None:
            rec["model_name"] = clean_model
        if clean_task_ref is not None:
            rec["task_ref"] = clean_task_ref
        records.append(rec)
    return records
