# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Persistent user-confirmed menu navigation memory and drift fingerprints (M3 / I-07).

Security & accuracy invariants (D-06, I-4, I-6):
- Isolated by ``(owner_key, app_id)`` via SHA-256 namespace under ``workbench_skills/nav_memory/``,
  with file locking (portalocker), atomic writes, and tamper-evident SHA-256 document digest.
- Stores ONLY user-confirmed mappings (``confirmed_by == "user"``) after turn verification succeeds.
  Model guesses are NEVER persisted.
- Every memory hit still requires live fingerprint verification and landing verification; drift
  downgrades to interactive confirmation (or fails with ``FINGERPRINT_DRIFT`` in unattended mode).
- User rejections immediately remove any stale mapping and persist the rejected label so it is
  not proposed again; 2 consecutive landing failures auto-delete the entry; 90-day TTL and
  per-app entry cap prevent unbounded growth.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
import re
from typing import Any, Iterable, Iterator, Mapping
from urllib.parse import urlsplit

import portalocker

from jiuwenswarm.genesis_workbench.batch_store import atomic
from jiuwenswarm.genesis_workbench.datasets import sensitive_field
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.models import utc_now_iso
from jiuwenswarm.genesis_workbench.navigation.matching import is_exact, path_matches, squash_label
from jiuwenswarm.genesis_workbench.navigation.models import Candidate, ScanResult
from jiuwenswarm.genesis_workbench.task_planning import digest

_SAFE_APP_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")
logger = logging.getLogger(__name__)

_VALID_KINDS = frozenset({"link", "toggle", "unknown"})
DEFAULT_TTL_DAYS = 90
MAX_ENTRIES_PER_APP = 128
MAX_REJECTIONS_PER_PHRASE = 16
MAX_REJECTION_KEYS = 256
MAX_FAILURES_BEFORE_DELETE = 2


def normalize_origin(raw_url: object) -> str:
    """Return canonical ``scheme://host[:port]`` (http/https only), or empty string."""
    if not isinstance(raw_url, str) or not raw_url.strip():
        return ""
    try:
        parts = urlsplit(raw_url.strip())
        if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None:
            return ""
        host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname.encode("idna").decode("ascii")
        default_port = 443 if parts.scheme == "https" else 80
        port = f":{parts.port}" if parts.port is not None and parts.port != default_port else ""
        return f"{parts.scheme}://{host.lower()}{port}"
    except ValueError:
        return ""


def normalize_href_path(raw_href: object) -> str | None:
    """Normalize a menu href (preserving SPA hash routes like ``#/system/user``; strips scheme/host/secret query)."""
    if not isinstance(raw_href, str):
        return None
    text = raw_href.strip()
    if not text:
        return None
    hash_part = ""
    try:
        parsed = urlsplit(text)
        if parsed.scheme and parsed.scheme.lower() not in {"http", "https"}:
            return None
        path = parsed.path or ""
        raw_frag = parsed.fragment or ""
        if raw_frag.startswith(("/", "!")):
            frag_path = raw_frag.split("?", 1)[0].rstrip("/") or "/"
            hash_part = "#" + frag_path
    except ValueError:
        path = text.split("?", 1)[0].split("#", 1)[0]
    stripped = path.strip("/")
    clean = ("/" + stripped) if stripped else "/"
    return (clean + hash_part)[:240]


def normalize_phrase_key(menu_path: Iterable[str]) -> str:
    """Canonical key for a requested menu path (e.g. ``["云视频预约", "预约待办"]``)."""
    parts = [squash_label(seg) for seg in menu_path if isinstance(seg, str) and squash_label(seg)]
    return "/".join(parts[:6])


def _clean_path(raw: Iterable[Any]) -> tuple[str, ...]:
    out: list[str] = []
    for seg in raw:
        if isinstance(seg, str):
            clean = seg.strip()[:60]
            if clean:
                out.append(clean)
        if len(out) >= 6:
            break
    return tuple(out)


def _has_sensitive_text(values: Iterable[str]) -> bool:
    return any(v and sensitive_field(v) for v in values)


def _parse_iso(ts: str | None) -> datetime | None:
    if not isinstance(ts, str) or not ts.strip():
        return None
    text = ts.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _utc_now(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _format_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True)
class NavFingerprint:
    """Structural fingerprint of a menu leaf (href pathname + ancestor chain + role)."""

    label: str
    path: tuple[str, ...] = ()
    href_path: str | None = None
    kind: str = "unknown"
    frame: str = "main"

    @classmethod
    def from_candidate(cls, candidate: Candidate) -> "NavFingerprint":
        kind = candidate.kind if candidate.kind in _VALID_KINDS else "unknown"
        return cls(
            label=candidate.label.strip()[:60],
            path=_clean_path(candidate.path),
            href_path=normalize_href_path(candidate.href_path),
            kind=kind,
            frame=str(candidate.frame or "main")[:32],
        )

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any] | None) -> "NavFingerprint | None":
        if not isinstance(raw, Mapping):
            return None
        label = str(raw.get("label") or "").strip()[:60]
        if not label or sensitive_field(label):
            return None
        raw_path = raw.get("path")
        path = _clean_path(raw_path) if isinstance(raw_path, (list, tuple)) else ()
        if _has_sensitive_text(path):
            return None
        href = normalize_href_path(raw.get("href_path"))
        kind = str(raw.get("kind") or "unknown").strip().lower()
        if kind not in _VALID_KINDS:
            kind = "unknown"
        frame = str(raw.get("frame") or "main").strip()[:32] or "main"
        return cls(label=label, path=path, href_path=href, kind=kind, frame=frame)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "label": self.label,
            "path": list(self.path),
            "kind": self.kind,
            "frame": self.frame,
        }
        if self.href_path:
            data["href_path"] = self.href_path
        return data


class NavigationAttempts:
    """Project successful expansions onto a scan without persisting transient identifiers."""

    def __init__(self) -> None:
        self._attempts: dict[tuple[NavFingerprint, str], str] = {}

    @staticmethod
    def _unique(scan: ScanResult) -> dict[tuple[NavFingerprint, str], str]:
        if scan.stats.get("truncated") or scan.stats.get("frame_errors"):
            return {}
        unique = {}
        duplicates = set()
        for candidate in scan.candidates:
            scope = candidate.frame_scope or ("main" if candidate.frame == "main" else "")
            if not scope or not candidate.attempt_eligible or candidate.id.endswith(":pt1"):
                continue
            # Keep full values here. Persistent fingerprints deliberately shorten paths and strip queries.
            fp = NavFingerprint(candidate.label, tuple(candidate.path), candidate.href_path, candidate.kind, scope)
            key = (fp, candidate.target)
            if key in unique:
                duplicates.add(key)
            unique[key] = candidate.id
        for key in duplicates:
            del unique[key]
        return unique

    def record(self, scan: ScanResult, candidate: Candidate, via: str) -> None:
        for key, cid in self._unique(scan).items():
            if cid == candidate.id:
                self._attempts[key] = via
                break

    def project(self, scan: ScanResult) -> dict[str, str]:
        return {cid: self._attempts[key] for key, cid in self._unique(scan).items() if key in self._attempts}


def fingerprint_matches_candidate(fp: NavFingerprint, candidate: Candidate) -> bool:
    """Return True when ``candidate`` still matches ``fp`` without structural drift."""
    if candidate.unsafe:
        return False
    if not is_exact(fp.label, candidate.label):
        return False
    if fp.href_path:
        cand_href = normalize_href_path(candidate.href_path)
        if not cand_href or cand_href != fp.href_path:
            return False
    if fp.kind in {"link", "toggle"} and candidate.kind in {"link", "toggle"} and fp.kind != candidate.kind:
        return False
    if fp.path:
        if not candidate.path or not path_matches(candidate.path, fp.path):
            return False
    return True


@dataclass(frozen=True)
class NavMemoryEntry:
    """One persisted user-confirmed mapping from requested phrase to verified menu leaf."""

    origin: str
    phrase_key: str
    requested_path: tuple[str, ...]
    resolved_path: tuple[str, ...]
    fingerprint: NavFingerprint
    confirmed_by: str = "user"
    ok_count: int = 1
    consecutive_failures: int = 0
    created_at: str = ""
    updated_at: str = ""
    last_ok_at: str = ""
    rejected: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "NavMemoryEntry | None":
        if not isinstance(raw, Mapping):
            return None
        if raw.get("confirmed_by") != "user":
            return None
        origin = normalize_origin(raw.get("origin"))
        req_path = _clean_path(raw.get("requested_path") or [])
        res_path = _clean_path(raw.get("resolved_path") or [])
        phrase_key = str(raw.get("phrase_key") or "").strip() or normalize_phrase_key(req_path)
        fp = NavFingerprint.from_dict(raw.get("fingerprint"))
        if not origin or not phrase_key or not req_path or not res_path or fp is None:
            return None
        if _has_sensitive_text(req_path) or _has_sensitive_text(res_path):
            return None
        raw_rej = raw.get("rejected")
        rejected = tuple(
            squash_label(item)
            for item in (raw_rej if isinstance(raw_rej, list) else [])
            if isinstance(item, str) and squash_label(item)
        )[:MAX_REJECTIONS_PER_PHRASE]
        created_at = str(raw.get("created_at") or "")
        updated_at = str(raw.get("updated_at") or created_at)
        last_ok_at = str(raw.get("last_ok_at") or updated_at or created_at)
        try:
            ok_count = max(1, int(raw.get("ok_count") or 1))
            consecutive_failures = max(0, int(raw.get("consecutive_failures") or 0))
        except (TypeError, ValueError):
            return None
        return cls(
            origin=origin,
            phrase_key=phrase_key,
            requested_path=req_path,
            resolved_path=res_path,
            fingerprint=fp,
            confirmed_by="user",
            ok_count=ok_count,
            consecutive_failures=consecutive_failures,
            created_at=created_at,
            updated_at=updated_at,
            last_ok_at=last_ok_at,
            rejected=rejected,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "origin": self.origin,
            "phrase_key": self.phrase_key,
            "requested_path": list(self.requested_path),
            "resolved_path": list(self.resolved_path),
            "fingerprint": self.fingerprint.to_dict(),
            "confirmed_by": "user",
            "ok_count": self.ok_count,
            "consecutive_failures": self.consecutive_failures,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "last_ok_at": self.last_ok_at,
            "rejected": list(self.rejected),
        }


@dataclass(frozen=True)
class PendingNavMemory:
    """In-memory candidate staged after user confirmation; persisted only after turn verification."""

    origin: str
    requested_path: tuple[str, ...]
    resolved_path: tuple[str, ...]
    fingerprint: NavFingerprint


class NavMemoryStore:
    """Account- and app-isolated persistent store for user-confirmed navigation mappings."""

    def __init__(
        self,
        workspace: Path,
        *,
        owner_key: str,
        app_id: str,
        ttl_days: int = DEFAULT_TTL_DAYS,
        max_entries: int = MAX_ENTRIES_PER_APP,
    ) -> None:
        if not owner_key or not _SAFE_APP_ID_RE.fullmatch(app_id):
            raise WorkbenchError(400, "INVALID_NAV_MEMORY_SCOPE", "导航记忆作用域无效")
        self.owner_key = owner_key
        self.app_id = app_id
        self.ttl_days = max(1, int(ttl_days))
        self.max_entries = max(1, int(max_entries))
        self.namespace = digest(["nav_memory_v1", owner_key, app_id])
        self.root = workspace.resolve() / "workbench_skills" / "nav_memory" / self.namespace[:32]
        if self.root.resolve() != self.root:
            raise WorkbenchError(403, "INVALID_NAV_MEMORY_STORAGE", "导航记忆目录路径无效")

    def _compute_digest(self, payload: dict[str, Any]) -> str:
        return digest([self.namespace, payload])

    @contextmanager
    def _locked(self) -> Iterator[None]:
        self.root.mkdir(parents=True, exist_ok=True)
        lock = portalocker.Lock(str(self.root / ".lock"), timeout=5.0)
        try:
            lock.acquire()
        except portalocker.exceptions.LockException as exc:
            raise WorkbenchError(409, "WORKBENCH_NAV_MEMORY_BUSY", "导航记忆正在更新，请稍后重试") from exc
        try:
            yield
        finally:
            lock.release()

    def _is_expired(self, entry: NavMemoryEntry, now_dt: datetime) -> bool:
        ref = _parse_iso(entry.last_ok_at) or _parse_iso(entry.updated_at) or _parse_iso(entry.created_at)
        if ref is None:
            return True
        return (now_dt - ref) > timedelta(days=self.ttl_days)

    def _read_state_unlocked(self, now_dt: datetime) -> tuple[list[NavMemoryEntry], dict[str, list[str]], bool]:
        path = self.root / "memory.json"
        if not path.is_file():
            return [], {}, False
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.warning("[workbench.nav_memory] Corrupt or unreadable memory.json (%s); resetting in-memory view", type(exc).__name__)
            return [], {}, False
        if not isinstance(raw, dict) or raw.get("version") != 1:
            logger.warning("[workbench.nav_memory] Unsupported memory.json schema; ignoring")
            return [], {}, False
        payload = {
            "version": 1,
            "app_id": raw.get("app_id"),
            "entries": raw.get("entries"),
            "rejections": raw.get("rejections"),
        }
        if raw.get("app_id") != self.app_id or raw.get("digest") != self._compute_digest(payload):
            logger.warning("[workbench.nav_memory] Integrity digest mismatch on memory.json; ignoring")
            return [], {}, False

        raw_entries = raw.get("entries")
        entries: list[NavMemoryEntry] = []
        pruned = False
        if isinstance(raw_entries, list):
            for item in raw_entries:
                parsed = NavMemoryEntry.from_dict(item)
                if parsed is None:
                    pruned = True
                    continue
                if parsed.consecutive_failures >= MAX_FAILURES_BEFORE_DELETE or self._is_expired(parsed, now_dt):
                    pruned = True
                    continue
                entries.append(parsed)

        raw_rej = raw.get("rejections")
        rejections: dict[str, list[str]] = {}
        if isinstance(raw_rej, dict):
            for k, vals in list(raw_rej.items())[:MAX_REJECTION_KEYS]:
                if not isinstance(k, str) or not isinstance(vals, list):
                    continue
                clean_vals: list[str] = []
                for v in vals:
                    sv = squash_label(v)
                    if sv and sv not in clean_vals:
                        clean_vals.append(sv)
                    if len(clean_vals) >= MAX_REJECTIONS_PER_PHRASE:
                        break
                if clean_vals:
                    rejections[k] = clean_vals

        return entries, rejections, pruned

    def _write_state_unlocked(
        self,
        entries: list[NavMemoryEntry],
        rejections: dict[str, list[str]],
    ) -> None:
        # Enforce per-app entry cap by keeping the most recently successful entries.
        ordered = sorted(entries, key=lambda e: (e.last_ok_at, e.updated_at, e.created_at), reverse=True)
        capped = ordered[:self.max_entries]
        trimmed_rej = dict(list(rejections.items())[-MAX_REJECTION_KEYS:])
        payload = {
            "version": 1,
            "app_id": self.app_id,
            "entries": [e.to_dict() for e in capped],
            "rejections": trimmed_rej,
        }
        doc = {
            **payload,
            "digest": self._compute_digest(payload),
        }
        self.root.mkdir(parents=True, exist_ok=True)
        atomic(self.root / "memory.json", json.dumps(doc, ensure_ascii=False, indent=2).encode("utf-8"))

    @staticmethod
    def _rej_key(origin: str, phrase_key: str) -> str:
        return f"{origin}|{phrase_key}"

    def list_entries(self, *, origin: str | None = None, now: datetime | None = None) -> list[NavMemoryEntry]:
        now_dt = _utc_now(now)
        norm_orig = normalize_origin(origin) if origin else ""
        with self._locked():
            entries, rejections, pruned = self._read_state_unlocked(now_dt)
            if pruned:
                self._write_state_unlocked(entries, rejections)
        if norm_orig:
            entries = [e for e in entries if e.origin == norm_orig]
        return entries

    def lookup(
        self,
        origin: str,
        menu_path: list[str],
        *,
        now: datetime | None = None,
    ) -> NavMemoryEntry | None:
        norm_orig = normalize_origin(origin)
        phrase_key = normalize_phrase_key(menu_path)
        if not norm_orig or not phrase_key:
            return None
        now_dt = _utc_now(now)
        with self._locked():
            entries, rejections, pruned = self._read_state_unlocked(now_dt)
            if pruned:
                self._write_state_unlocked(entries, rejections)
            for entry in entries:
                if entry.origin == norm_orig and entry.phrase_key == phrase_key:
                    return entry
        return None

    def rejected_labels(self, origin: str, menu_path: list[str], *, now: datetime | None = None) -> frozenset[str]:
        norm_orig = normalize_origin(origin)
        phrase_key = normalize_phrase_key(menu_path)
        if not norm_orig or not phrase_key:
            return frozenset()
        now_dt = _utc_now(now)
        with self._locked():
            entries, rejections, _ = self._read_state_unlocked(now_dt)
            out: set[str] = set(rejections.get(self._rej_key(norm_orig, phrase_key), ()))
            for entry in entries:
                if entry.origin == norm_orig and entry.phrase_key == phrase_key:
                    out.update(entry.rejected)
            return frozenset(out)

    def record_user_confirmed(
        self,
        *,
        origin: str,
        requested_path: Iterable[str],
        resolved_path: Iterable[str],
        fingerprint: NavFingerprint,
        confirmed_by: str = "user",
        now: datetime | None = None,
    ) -> NavMemoryEntry | None:
        """Persist a user-confirmed mapping. Rejects non-user sources and sensitive labels."""
        if confirmed_by != "user":
            return None
        norm_orig = normalize_origin(origin)
        req_tuple = _clean_path(requested_path)
        res_tuple = _clean_path(resolved_path)
        phrase_key = normalize_phrase_key(req_tuple)
        if not norm_orig or not phrase_key or not req_tuple or not res_tuple:
            return None
        if _has_sensitive_text(req_tuple) or _has_sensitive_text(res_tuple) or sensitive_field(fingerprint.label):
            return None
        if _has_sensitive_text(fingerprint.path):
            return None

        now_dt = _utc_now(now)
        now_iso = _format_iso(now_dt) if now is not None else utc_now_iso()
        sel_leaf_key = squash_label(fingerprint.label)

        with self._locked():
            entries, rejections, _ = self._read_state_unlocked(now_dt)
            rk = self._rej_key(norm_orig, phrase_key)
            existing_rej = list(rejections.get(rk, []))
            if sel_leaf_key in existing_rej:
                existing_rej = [r for r in existing_rej if r != sel_leaf_key]
                if existing_rej:
                    rejections[rk] = existing_rej
                else:
                    rejections.pop(rk, None)

            prev = next((e for e in entries if e.origin == norm_orig and e.phrase_key == phrase_key), None)
            kept = [e for e in entries if not (e.origin == norm_orig and e.phrase_key == phrase_key)]
            if prev is not None and prev.resolved_path == res_tuple and prev.fingerprint == fingerprint:
                updated = NavMemoryEntry(
                    origin=norm_orig,
                    phrase_key=phrase_key,
                    requested_path=req_tuple,
                    resolved_path=res_tuple,
                    fingerprint=fingerprint,
                    confirmed_by="user",
                    ok_count=prev.ok_count + 1,
                    consecutive_failures=0,
                    created_at=prev.created_at or now_iso,
                    updated_at=now_iso,
                    last_ok_at=now_iso,
                    rejected=tuple(existing_rej[:MAX_REJECTIONS_PER_PHRASE]),
                )
            else:
                updated = NavMemoryEntry(
                    origin=norm_orig,
                    phrase_key=phrase_key,
                    requested_path=req_tuple,
                    resolved_path=res_tuple,
                    fingerprint=fingerprint,
                    confirmed_by="user",
                    ok_count=1,
                    consecutive_failures=0,
                    created_at=now_iso,
                    updated_at=now_iso,
                    last_ok_at=now_iso,
                    rejected=tuple(existing_rej[:MAX_REJECTIONS_PER_PHRASE]),
                )
            kept.insert(0, updated)
            self._write_state_unlocked(kept, rejections)
            return updated

    def record_hit_success(
        self,
        origin: str,
        menu_path: list[str],
        *,
        now: datetime | None = None,
    ) -> bool:
        norm_orig = normalize_origin(origin)
        phrase_key = normalize_phrase_key(menu_path)
        if not norm_orig or not phrase_key:
            return False
        now_dt = _utc_now(now)
        now_iso = _format_iso(now_dt) if now is not None else utc_now_iso()
        with self._locked():
            entries, rejections, _ = self._read_state_unlocked(now_dt)
            found = False
            next_entries: list[NavMemoryEntry] = []
            for entry in entries:
                if entry.origin == norm_orig and entry.phrase_key == phrase_key:
                    found = True
                    next_entries.append(
                        NavMemoryEntry(
                            origin=entry.origin,
                            phrase_key=entry.phrase_key,
                            requested_path=entry.requested_path,
                            resolved_path=entry.resolved_path,
                            fingerprint=entry.fingerprint,
                            confirmed_by="user",
                            ok_count=entry.ok_count + 1,
                            consecutive_failures=0,
                            created_at=entry.created_at,
                            updated_at=now_iso,
                            last_ok_at=now_iso,
                            rejected=entry.rejected,
                        ),
                    )
                else:
                    next_entries.append(entry)
            if found:
                self._write_state_unlocked(next_entries, rejections)
            return found

    def record_landing_failure(
        self,
        origin: str,
        menu_path: list[str],
        *,
        failure_kind: str = "drift",
        now: datetime | None = None,
    ) -> bool:
        """Increment failure counter on confirmed drift; delete entry after 2 consecutive drift failures.

        Transient loading or permission failures NEVER evict valid persisted mappings (F05).
        Returns True when the entry was deleted.
        """
        if str(failure_kind or "drift").strip().lower() in {"transient_loading", "permission_denied", "timeout", "auth_expired"}:
            return False
        norm_orig = normalize_origin(origin)
        phrase_key = normalize_phrase_key(menu_path)
        if not norm_orig or not phrase_key:
            return False
        now_dt = _utc_now(now)
        now_iso = _format_iso(now_dt) if now is not None else utc_now_iso()
        deleted = False
        with self._locked():
            entries, rejections, _ = self._read_state_unlocked(now_dt)
            changed = False
            next_entries: list[NavMemoryEntry] = []
            for entry in entries:
                if entry.origin == norm_orig and entry.phrase_key == phrase_key:
                    changed = True
                    next_fail = entry.consecutive_failures + 1
                    if next_fail >= MAX_FAILURES_BEFORE_DELETE:
                        deleted = True
                        continue
                    next_entries.append(
                        NavMemoryEntry(
                            origin=entry.origin,
                            phrase_key=entry.phrase_key,
                            requested_path=entry.requested_path,
                            resolved_path=entry.resolved_path,
                            fingerprint=entry.fingerprint,
                            confirmed_by="user",
                            ok_count=entry.ok_count,
                            consecutive_failures=next_fail,
                            created_at=entry.created_at,
                            updated_at=now_iso,
                            last_ok_at=entry.last_ok_at,
                            rejected=entry.rejected,
                        ),
                    )
                else:
                    next_entries.append(entry)
            if changed:
                self._write_state_unlocked(next_entries, rejections)
        return deleted

    def record_rejection(
        self,
        *,
        origin: str,
        requested_path: Iterable[str],
        rejected_label: str,
        now: datetime | None = None,
    ) -> bool:
        """Persist a user rejection ("不是，换一个") and delete any matching stored mapping."""
        norm_orig = normalize_origin(origin)
        req_tuple = _clean_path(requested_path)
        phrase_key = normalize_phrase_key(req_tuple)
        rej_key = squash_label(rejected_label)
        if not norm_orig or not phrase_key or not rej_key:
            return False
        now_dt = _utc_now(now)
        deleted = False
        with self._locked():
            entries, rejections, _ = self._read_state_unlocked(now_dt)
            rk = self._rej_key(norm_orig, phrase_key)
            cur = list(rejections.get(rk, []))
            if rej_key not in cur:
                cur.append(rej_key)
                rejections[rk] = cur[-MAX_REJECTIONS_PER_PHRASE:]

            kept: list[NavMemoryEntry] = []
            for entry in entries:
                same_phrase = entry.origin == norm_orig and entry.phrase_key == phrase_key
                same_target = (
                    squash_label(entry.fingerprint.label) == rej_key
                    or (entry.resolved_path and squash_label(entry.resolved_path[-1]) == rej_key)
                )
                if same_phrase and same_target:
                    deleted = True
                    continue
                kept.append(entry)
            self._write_state_unlocked(kept, rejections)
        return deleted
