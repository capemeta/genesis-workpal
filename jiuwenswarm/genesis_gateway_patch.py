# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Keep adopted WebSocket reconnect lineages alive past the 55s reattach grace window.

In ``agent_gateway.channel_manager.web.web_connect.WebChannel``:

1. ``_claim_detached_origin`` already enforces ``record.expires_at > now`` (the
   55-second ``REATTACH_GRACE_SECONDS`` window), same ``user_id``,
   ``registered_at > record.registered_at``, ``session_id in record.session_ids``,
   and unique match (``len(matches) == 1``) when adopting a reconnected socket.
2. However, ``_lineage_peer`` also checks ``record.expires_at <= time.monotonic()``
   on every subsequent outbound frame *after* ``record.successor_ws_id`` has been
   adopted, and ``_remember_detached_origin`` prunes entries solely by
   ``record.expires_at <= now``. As a result, any in-flight task that continues
   for more than 55 seconds after a WebSocket reconnect loses its live stream
   with ``detail=request-target-gone`` even though the adopted successor socket
   is still connected and registered for the session.

This runtime patch preserves the exact 55-second grace window and all
multi-session / multi-tab isolation checks for *unclaimed* detached origins,
while allowing already-adopted lineages to keep delivering as long as their
successor chain remains alive and registered for the target ``session_id``.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

logger = logging.getLogger(__name__)

_installed = False
_install_lock = threading.Lock()
_originals: dict[str, Any] = {}


def _is_detached_origin_live(channel: Any, ws_id: str, now: float) -> bool:
    """Return True if ``ws_id`` is still within claim grace or leads to a live peer."""
    detached_origins = getattr(channel, "_detached_origins", None)
    if not isinstance(detached_origins, dict):
        return False
    current = str(ws_id or "")
    seen: set[str] = set()
    while current and current not in seen:
        seen.add(current)
        record = detached_origins.get(current)
        if record is None:
            return False
        successor = str(getattr(record, "successor_ws_id", "") or "")
        if not successor:
            return float(getattr(record, "expires_at", 0.0)) > now
        if channel._lookup_peer(successor) is not None:
            return True
        current = successor
    return False


def install_web_lineage_patch() -> bool:
    """Idempotently patch ``WebChannel`` so adopted reconnect lineages do not expire mid-stream."""
    global _installed
    with _install_lock:
        if _installed:
            return True
        try:
            from agent_gateway.channel_manager.web import web_connect

            web_channel_cls = web_connect.WebChannel
            orig_lineage_peer = web_channel_cls._lineage_peer
            orig_remember = web_channel_cls._remember_detached_origin

            if not getattr(orig_lineage_peer, "jiuwenswarm_web_lineage_patched", False):
                def _patched_lineage_peer(
                    self: Any,
                    origin_ws_id: str,
                    session_id: str,
                ) -> Any | None:
                    if not session_id:
                        return None
                    current = str(origin_ws_id or "")
                    seen: set[str] = set()
                    while current and current not in seen:
                        seen.add(current)
                        record = self._detached_origins.get(current)
                        if record is None or not record.successor_ws_id:
                            return None
                        current = record.successor_ws_id
                        peer = self._lookup_peer(current)
                        if peer is None:
                            continue
                        if peer not in self._peers_for_session(session_id):
                            return None
                        return peer
                    return None

                _patched_lineage_peer.jiuwenswarm_web_lineage_patched = True  # type: ignore[attr-defined]
                _originals["lineage_peer"] = orig_lineage_peer
                web_channel_cls._lineage_peer = _patched_lineage_peer  # type: ignore[method-assign]

            if not getattr(orig_remember, "jiuwenswarm_web_lineage_patched", False):
                def _patched_remember_detached_origin(
                    self: Any,
                    ws: Any,
                    session_ids: set[str],
                ) -> None:
                    ws_id = str(getattr(ws, "_jiuwen_ws_id", "") or "")
                    if not ws_id or not session_ids:
                        return
                    now = time.monotonic()
                    record = web_connect._DetachedWebOrigin(
                        user_id=self.connection_user_id(ws),
                        session_ids=frozenset(session_ids),
                        expires_at=now + web_connect._WEB_REATTACH_GRACE_SECONDS,
                        registered_at=getattr(ws, web_connect._WEB_REGISTERED_AT_ATTR, None),
                    )
                    # Record and attempt immediate successor adoption BEFORE pruning so
                    # multi-hop ancestors pointing to ``ws_id`` see its fresh grace window.
                    self._detached_origins[ws_id] = record
                    self._claim_registered_successor(ws, record)

                    stale_keys = [
                        key
                        for key in list(self._detached_origins.keys())
                        if key != ws_id and not _is_detached_origin_live(self, key, now)
                    ]
                    for stale in stale_keys:
                        self._detached_origins.pop(stale, None)

                    max_kept = max(1, int(getattr(web_connect, "_WEB_DETACHED_ORIGINS_KEPT", 64)))
                    while len(self._detached_origins) > max_kept:
                        evict_key = next(
                            (
                                key
                                for key, entry in self._detached_origins.items()
                                if key != ws_id and not getattr(entry, "successor_ws_id", "")
                            ),
                            None,
                        )
                        if evict_key is None:
                            evict_key = next(
                                (key for key in self._detached_origins if key != ws_id),
                                None,
                            )
                        if evict_key is None:
                            break
                        self._detached_origins.pop(evict_key, None)

                _patched_remember_detached_origin.jiuwenswarm_web_lineage_patched = True  # type: ignore[attr-defined]
                _originals["remember_detached_origin"] = orig_remember
                web_channel_cls._remember_detached_origin = _patched_remember_detached_origin  # type: ignore[method-assign]

            _installed = True
            return True
        except Exception as exc:  # noqa: BLE001
            logger.debug("WebChannel lineage patch skipped: %s", exc)
            return False
