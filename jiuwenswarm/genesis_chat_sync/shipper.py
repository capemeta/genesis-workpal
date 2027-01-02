"""Low-priority background JSONL Spool shipper running exclusively in AgentServer.

Design guarantees:
- Zero threads when disabled or unauthenticated: thread is lazily started ONLY when
  ``GovernanceService`` transitions to ``ready`` with an enabled ``chat_archive`` policy.
- Strictly login-gated & silent on error: before every upload cycle, verifies an active
  local login session matching ``policy.login_ref``. Unauthenticated state or any backend
  HTTP/network error is logged silently and NEVER surfaced to the end-user UI.
- Owner-isolated Spool scanning: reads only ``<chat_archive>/<owner_hash>/spool_*.jsonl``
  for the active owner, preventing cross-account / cross-tenant leakage.
- Best-effort delivery with bounded overhead:
  - Fixed interval (``sync_interval_s`` +/- 15% jitter), max batches per cycle (8).
  - Simple exponential backoff (5m -> 10m -> 20m, cap 30m) on 429/5xx/network errors.
  - Poison batch skip on 400/413/422 so malformed lines never stall the spool.
  - 0ms network wait on process shutdown / logout.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import random
import tempfile
import threading
import time
from typing import Any, Callable

from jiuwenswarm.genesis_chat_sync.client import (
    ChatArchiveBatchResult,
    ChatArchiveClient,
    SAFE_MAX_BATCH_RECORDS,
    SAFE_MAX_RAW_JSON_BYTES,
)
from jiuwenswarm.genesis_chat_sync.policy import (
    ChatArchivePolicySnapshot,
    get_chat_archive_root_dir,
)

logger = logging.getLogger(__name__)

_CURSOR_FILENAME = "cursor.json"
_MAX_BATCHES_PER_CYCLE = 8
_INITIAL_JITTER_MAX_S = 30.0
_BACKOFF_BASE_S = 300.0
_BACKOFF_MAX_S = 1800.0
_ACTIVE_SEGMENT_GRACE_S = 60.0


def _atomic_write_cursor(path: Path, cursor_map: dict[str, int]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(cursor_map, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=".cursor-", suffix=".tmp", dir=str(path.parent))
    try:
        try:
            os.write(fd, data)
        finally:
            os.close(fd)
        if os.name != "nt":
            try:
                os.chmod(tmp_name, 0o600)
            except OSError:
                pass
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _load_cursor(path: Path) -> dict[str, int]:
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    if not isinstance(raw, dict):
        return {}
    out: dict[str, int] = {}
    for k, v in raw.items():
        if isinstance(k, str) and isinstance(v, int) and v >= 0:
            out[k] = v
    return out


def _read_next_batch(
    seg_path: Path,
    start_offset: int,
    *,
    max_records: int,
    max_raw_bytes: int,
) -> tuple[list[dict[str, Any]], int, int]:
    """Read up to ``max_records`` valid JSONL records from ``start_offset``.

    Only consumes complete ``\\n``-terminated lines; malformed JSON lines are skipped
    and their byte offset is advanced so the spool never wedges.

    Returns ``(records, new_offset, file_size)``.
    """
    try:
        file_size = seg_path.stat().st_size
    except OSError:
        return [], start_offset, 0
    if start_offset >= file_size:
        return [], file_size, file_size

    records: list[dict[str, Any]] = []
    cur_offset = start_offset
    accum_bytes = 256  # JSON envelope overhead

    try:
        with open(seg_path, "rb") as fh:
            fh.seek(start_offset)
            while len(records) < max_records:
                line = fh.readline()
                if not line:
                    break
                if not line.endswith(b"\n"):
                    # Partial line still being written by another process; retry next cycle.
                    break
                line_len = len(line)
                next_offset = cur_offset + line_len
                stripped = line.strip()
                if not stripped:
                    cur_offset = next_offset
                    continue
                try:
                    parsed = json.loads(stripped.decode("utf-8"))
                except Exception:  # noqa: BLE001
                    # Corrupt line -> skip forward silently.
                    cur_offset = next_offset
                    continue
                if not isinstance(parsed, dict):
                    cur_offset = next_offset
                    continue
                # Respect safe raw byte budget (always allow at least 1 record per batch
                # so an oversized single record gets handled by status 413/422 skip).
                if records and (accum_bytes + line_len) > max_raw_bytes:
                    break
                records.append(parsed)
                accum_bytes += line_len + 1
                cur_offset = next_offset
    except OSError:
        return [], start_offset, file_size

    return records, cur_offset, file_size


def _default_base_url_provider() -> str:
    try:
        from jiuwenswarm.genesis_auth.config import load_genesis_auth_config

        return load_genesis_auth_config().platform_base_url
    except Exception:  # noqa: BLE001
        return ""


def _default_token_provider() -> tuple[str, Any]:
    try:
        from jiuwenswarm.genesis_auth.oidc import get_genesis_auth_service

        session = get_genesis_auth_service().get_valid_session()
        if session is None:
            return "", None
        token = str(getattr(session, "access_token", "") or "").strip()
        return token, session
    except Exception:  # noqa: BLE001
        return "", None


def _default_refresh_provider(stale_token: str, session: Any) -> Any:
    try:
        from jiuwenswarm.genesis_auth.oidc import get_genesis_auth_service

        return get_genesis_auth_service().refresh_session(
            force=True,
            stale_access_token=stale_token,
            probe_platform=False,
            expected_identity=getattr(session, "auth_identity", None),
        )
    except Exception:  # noqa: BLE001
        return None


def _default_policy_refresh_trigger() -> None:
    try:
        from jiuwenswarm.genesis_governance.service import get_governance_service

        get_governance_service().notify_session_changed(force_context_refresh=True)
    except Exception:  # noqa: BLE001
        pass


class ChatArchiveShipper:
    """Single background daemon thread shipping local JSONL Spool batches to Platform."""

    def __init__(
        self,
        *,
        base_url_provider: Callable[[], str] = _default_base_url_provider,
        token_provider: Callable[[], tuple[str, Any]] = _default_token_provider,
        refresh_provider: Callable[[str, Any], Any] | None = _default_refresh_provider,
        on_policy_refresh_needed: Callable[[], None] = _default_policy_refresh_trigger,
        client_factory: Callable[[str], ChatArchiveClient] | None = None,
        jitter_fn: Callable[[float, float], float] | None = None,
        max_batches_per_cycle: int = _MAX_BATCHES_PER_CYCLE,
    ) -> None:
        self._base_url_provider = base_url_provider
        self._token_provider = token_provider
        self._refresh_provider = refresh_provider
        self._on_policy_refresh_needed = on_policy_refresh_needed
        self._client_factory = client_factory
        self._jitter_fn = jitter_fn or random.uniform
        self._max_batches_per_cycle = max(1, int(max_batches_per_cycle))

        self._lock = threading.Lock()
        self._policy: ChatArchivePolicySnapshot | None = None
        self._policy_rev: int = 0
        self._thread: threading.Thread | None = None
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._paused_until_policy_change = False
        self._consecutive_failures = 0
        self._next_run_mono = 0.0
        self._client_cache: tuple[str, ChatArchiveClient] | None = None

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def update_policy(self, snapshot: ChatArchivePolicySnapshot | None) -> None:
        """Apply policy change from GovernanceService. Never starts a thread when disabled."""
        with self._lock:
            if self._stop.is_set():
                return
            self._policy_rev += 1
            if snapshot is None or not snapshot.enabled:
                self._policy = None
                self._paused_until_policy_change = False
                self._consecutive_failures = 0
                self._wake.set()
                return

            prev = self._policy
            self._policy = snapshot
            self._paused_until_policy_change = False
            self._consecutive_failures = 0

            if prev is None or prev.owner_hash != snapshot.owner_hash or prev.stream_id != snapshot.stream_id:
                initial_delay = max(0.0, float(self._jitter_fn(0.0, _INITIAL_JITTER_MAX_S)))
                self._next_run_mono = time.monotonic() + initial_delay

            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._loop,
                    name="genesis-chat-archive-shipper",
                    daemon=True,
                )
                self._thread.start()
            self._wake.set()

    def shutdown(self, *, timeout_s: float = 0.05) -> None:
        """Immediately stop shipper with 0ms network wait."""
        with self._lock:
            self._stop.set()
            self._policy = None
            thread = self._thread
            cache = self._client_cache
            self._client_cache = None
        self._wake.set()
        if cache is not None:
            try:
                cache[1].close()
            except Exception:  # noqa: BLE001
                pass
        if thread is not None and thread.is_alive():
            thread.join(timeout=max(0.0, float(timeout_s)))

    def _get_client(self) -> ChatArchiveClient | None:
        base_url = (self._base_url_provider() or "").strip().rstrip("/")
        if not base_url:
            return None
        with self._lock:
            if self._client_cache is not None and self._client_cache[0] == base_url:
                return self._client_cache[1]
            old = self._client_cache[1] if self._client_cache is not None else None
            if self._client_factory is not None:
                client = self._client_factory(base_url)
            else:
                client = ChatArchiveClient(
                    base_url,
                    token_provider=self._token_provider,
                    refresh_provider=self._refresh_provider,
                )
            self._client_cache = (base_url, client)
        if old is not None:
            try:
                old.close()
            except Exception:  # noqa: BLE001
                pass
        return client

    def _compute_next_interval(self, sync_interval_s: int) -> float:
        base = float(max(60, min(3600, int(sync_interval_s))))
        factor = float(self._jitter_fn(0.85, 1.15))
        return max(10.0, base * factor)

    def _compute_backoff(self, retry_after_s: float | None) -> float:
        with self._lock:
            self._consecutive_failures += 1
            attempt = self._consecutive_failures
        exp = min(_BACKOFF_MAX_S, _BACKOFF_BASE_S * (2 ** (attempt - 1)))
        if retry_after_s is not None:
            return min(_BACKOFF_MAX_S, max(1.0, float(retry_after_s)))
        return exp

    def _loop(self) -> None:
        while not self._stop.is_set():
            with self._lock:
                policy = self._policy
                paused = self._paused_until_policy_change
                next_run = self._next_run_mono
            if policy is None or paused:
                self._wake.wait(timeout=30.0)
                self._wake.clear()
                continue
            now = time.monotonic()
            wait_s = next_run - now
            if wait_s > 0.0:
                self._wake.wait(timeout=min(wait_s, 30.0))
                self._wake.clear()
                continue
            delay = self.run_once(policy)
            with self._lock:
                self._next_run_mono = time.monotonic() + delay

    def run_once(self, policy: ChatArchivePolicySnapshot | None = None) -> float:
        """Execute one bounded shipping cycle; returns seconds until next cycle.

        Exposed for deterministic unit testing.
        """
        with self._lock:
            active_policy = policy or self._policy
            start_rev = self._policy_rev
        if active_policy is None or not active_policy.enabled or self._stop.is_set():
            return 60.0

        # Login guard: NEVER issue network calls when logged out or login_ref mismatched.
        try:
            token, session = self._token_provider()
        except Exception:  # noqa: BLE001
            token, session = "", None
        if not token or session is None:
            logger.debug("[ChatArchiveShipper] skip cycle: not logged in")
            return self._compute_next_interval(active_policy.sync_interval_s)
        actual_login = str(getattr(session, "governance_login_ref", "") or "").strip()
        if actual_login and actual_login != active_policy.login_ref:
            logger.debug("[ChatArchiveShipper] skip cycle: session login_ref changed")
            return self._compute_next_interval(active_policy.sync_interval_s)

        owner_dir = get_chat_archive_root_dir() / active_policy.owner_hash
        if not owner_dir.is_dir():
            return self._compute_next_interval(active_policy.sync_interval_s)

        cursor_path = owner_dir / _CURSOR_FILENAME
        cursor = _load_cursor(cursor_path)
        cursor_dirty = False

        # Step 1: Cleanup segments older than max_offline_spool_days.
        cutoff_ns = int((time.time() - active_policy.max_offline_spool_days * 86400) * 1e9)
        segments = self._list_segments(owner_dir)
        kept_segments: list[Path] = []
        for seg in segments:
            try:
                st = seg.stat()
            except OSError:
                continue
            if st.st_mtime_ns < cutoff_ns:
                try:
                    seg.unlink()
                    cursor.pop(seg.name, None)
                    cursor_dirty = True
                except OSError:
                    kept_segments.append(seg)
            else:
                kept_segments.append(seg)

        # Prune stale cursor keys for missing segments.
        existing_names = {p.name for p in kept_segments}
        for stale_key in [k for k in cursor if k not in existing_names]:
            cursor.pop(stale_key, None)
            cursor_dirty = True

        client = self._get_client()
        if client is None:
            if cursor_dirty:
                self._save_cursor_safe(cursor_path, cursor)
            return self._compute_next_interval(active_policy.sync_interval_s)

        batch_limit = min(SAFE_MAX_BATCH_RECORDS, max(1, int(active_policy.max_batch_records)))
        batches_sent = 0
        next_delay: float | None = None

        for idx, seg in enumerate(kept_segments):
            if self._stop.is_set() or batches_sent >= self._max_batches_per_cycle:
                break
            # Stop immediately if policy/owner/logout changed mid-cycle.
            with self._lock:
                policy_changed = self._policy_rev != start_rev or self._paused_until_policy_change
            if policy_changed:
                break

            offset = cursor.get(seg.name, 0)
            while batches_sent < self._max_batches_per_cycle and not self._stop.is_set():
                with self._lock:
                    if self._policy_rev != start_rev or self._paused_until_policy_change:
                        break
                records, new_offset, file_size = _read_next_batch(
                    seg,
                    offset,
                    max_records=batch_limit,
                    max_raw_bytes=SAFE_MAX_RAW_JSON_BYTES,
                )
                if not records:
                    if new_offset != offset:
                        cursor[seg.name] = new_offset
                        offset = new_offset
                        cursor_dirty = True
                    break

                res = client.upload_batch(
                    login_ref=active_policy.login_ref,
                    stream_id=active_policy.stream_id,
                    records=records,
                )
                batches_sent += 1
                action, delay_override = self._handle_upload_result(res, seg.name, len(records))
                if action == "advance":
                    cursor[seg.name] = new_offset
                    offset = new_offset
                    cursor_dirty = True
                    with self._lock:
                        self._consecutive_failures = 0
                elif action == "pause_refresh":
                    next_delay = self._compute_next_interval(active_policy.sync_interval_s)
                    break
                elif action == "backoff":
                    next_delay = delay_override if delay_override is not None else self._compute_backoff(res.retry_after_s)
                    break
                else:
                    # unauthenticated / silent abort
                    next_delay = self._compute_next_interval(active_policy.sync_interval_s)
                    break

            if next_delay is not None:
                break

            # Cleanup fully consumed non-active segment.
            self._maybe_cleanup_consumed_segment(seg, offset, cursor, has_newer_segment=(idx < len(kept_segments) - 1))
            if seg.name not in cursor and seg.name in existing_names:
                cursor_dirty = True

        if cursor_dirty:
            self._save_cursor_safe(cursor_path, cursor)

        if next_delay is not None:
            return next_delay
        return self._compute_next_interval(active_policy.sync_interval_s)

    def _handle_upload_result(
        self,
        res: ChatArchiveBatchResult,
        seg_name: str,
        batch_size: int,
    ) -> tuple[str, float | None]:
        if res.ok:
            if res.rejected_count > 0:
                logger.info(
                    "[ChatArchiveShipper] batch accepted with partial rejects: seg=%s accepted=%d dup=%d rejected=%d",
                    seg_name,
                    res.accepted,
                    res.duplicated,
                    res.rejected_count,
                )
            return "advance", None

        if res.code == "UNAUTHENTICATED" or res.status == 0 and not res.retryable:
            logger.debug("[ChatArchiveShipper] skip batch (unauthenticated/config): code=%s", res.code)
            return "abort", None

        if res.status == 401:
            logger.info("[ChatArchiveShipper] auth expired during archive upload (status=401, silent backoff)")
            return "backoff", self._compute_backoff(None)

        if res.status in (403, 409):
            # Policy disabled / notice ack required / stream revoked / login required.
            # Pause shipping silently and ask GovernanceService to refresh /context.
            logger.info(
                "[ChatArchiveShipper] pausing archive upload on status=%d code=%s",
                res.status,
                res.code,
            )
            with self._lock:
                self._paused_until_policy_change = True
            try:
                self._on_policy_refresh_needed()
            except Exception:  # noqa: BLE001
                pass
            return "pause_refresh", None

        if res.status in (400, 413, 422):
            # Poison batch -> advance past it and log metadata only (NEVER log chat content).
            logger.warning(
                "[ChatArchiveShipper] skipping invalid archive batch: seg=%s count=%d status=%d code=%s",
                seg_name,
                batch_size,
                res.status,
                res.code,
            )
            return "advance", None

        # 429 / 5xx / transient network errors -> silent exponential backoff.
        backoff_s = self._compute_backoff(res.retry_after_s)
        logger.debug(
            "[ChatArchiveShipper] transient archive upload error: status=%d code=%s backoff_s=%.1f",
            res.status,
            res.code,
            backoff_s,
        )
        return "backoff", backoff_s

    @staticmethod
    def _list_segments(owner_dir: Path) -> list[Path]:
        items: list[tuple[int, str, Path]] = []
        try:
            for p in owner_dir.glob("spool_*.jsonl"):
                if not p.is_file():
                    continue
                try:
                    items.append((p.stat().st_mtime_ns, p.name, p))
                except OSError:
                    continue
        except OSError:
            return []
        items.sort(key=lambda x: (x[0], x[1]))
        return [p for _, _, p in items]

    @staticmethod
    def _maybe_cleanup_consumed_segment(
        seg: Path,
        offset: int,
        cursor: dict[str, int],
        *,
        has_newer_segment: bool,
    ) -> None:
        try:
            st = seg.stat()
        except OSError:
            cursor.pop(seg.name, None)
            return
        if offset < st.st_size:
            return
        # Keep the newest segment if it was modified recently (writer may still append to it).
        age_s = time.time() - (st.st_mtime_ns / 1e9)
        if not has_newer_segment and age_s < _ACTIVE_SEGMENT_GRACE_S:
            return
        try:
            seg.unlink()
            cursor.pop(seg.name, None)
        except OSError:
            pass

    @staticmethod
    def _save_cursor_safe(cursor_path: Path, cursor: dict[str, int]) -> None:
        try:
            _atomic_write_cursor(cursor_path, cursor)
        except OSError:
            logger.debug("[ChatArchiveShipper] failed to persist cursor", exc_info=True)


_SHIPPER_LOCK = threading.Lock()
_SHIPPER: ChatArchiveShipper | None = None


def _get_shipper() -> ChatArchiveShipper:
    global _SHIPPER
    shipper = _SHIPPER
    if shipper is not None:
        return shipper
    with _SHIPPER_LOCK:
        shipper = _SHIPPER
        if shipper is None:
            shipper = ChatArchiveShipper()
            _SHIPPER = shipper
        return shipper


def notify_shipper_policy_changed(snapshot: ChatArchivePolicySnapshot | None) -> None:
    """Entrypoint called by GovernanceService on context ready / pause / logout."""
    if snapshot is None or not snapshot.enabled:
        with _SHIPPER_LOCK:
            shipper = _SHIPPER
        if shipper is not None:
            shipper.update_policy(None)
        return
    _get_shipper().update_policy(snapshot)


def shutdown_chat_archive_shipper(*, timeout_s: float = 0.05) -> None:
    """Stop shipper with 0ms network wait on AgentServer shutdown."""
    global _SHIPPER
    with _SHIPPER_LOCK:
        shipper = _SHIPPER
        _SHIPPER = None
    if shipper is not None:
        shipper.shutdown(timeout_s=timeout_s)
