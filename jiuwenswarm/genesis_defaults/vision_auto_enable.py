"""Two-phase, non-blocking, one-shot auto-activation for Vision image processing."""

from __future__ import annotations

import logging
import threading
from uuid import uuid4

from jiuwenswarm.genesis_defaults.loader import get_multimodal_defaults

logger = logging.getLogger(__name__)

_STATE_LOCK = threading.Lock()
_VISION_AUTO_ENABLE_DONE = False
_SCHEDULED = False


def reset_vision_auto_enable_state() -> None:
    """Reset in-process fast-path flags (used in tests)."""
    global _VISION_AUTO_ENABLE_DONE, _SCHEDULED
    with _STATE_LOCK:
        _VISION_AUTO_ENABLE_DONE = False
        _SCHEDULED = False


def _pick_best_vision_source() -> tuple[str, dict, str] | None:
    """Pick the highest-priority vision-capable Genesis model from local cache.

    Priority:
      1. Tenant default chat model with supports_vision_input=True
      2. First tenant chat/vision model with supports_vision_input=True
      3. First personal chat/vision model with supports_vision_input=True
    """
    defaults = get_multimodal_defaults()
    if not defaults.get("vision_auto_bind_from_genesis", True):
        return None
    try:
        from jiuwenswarm.genesis_models.catalog import (
            list_genesis_model_entries,
            list_genesis_multimodal_entries,
        )

        chat_entries = list_genesis_model_entries(allow_network=False)
        mm_entries = [
            entry
            for entry in list_genesis_multimodal_entries(allow_network=False)
            if isinstance(entry, dict)
            and (entry.get("genesis_meta") or {}).get("model_type") == "vision"
        ]
    except Exception:  # noqa: BLE001
        return None

    candidates: list[dict] = []
    for entry in (*chat_entries, *mm_entries):
        if not isinstance(entry, dict):
            continue
        meta = entry.get("genesis_meta") if isinstance(entry.get("genesis_meta"), dict) else {}
        mcc = entry.get("model_client_config") if isinstance(entry.get("model_client_config"), dict) else {}
        if meta.get("supports_vision_input") is True or mcc.get("supports_vision") is True:
            candidates.append(entry)

    if not candidates:
        return None

    def _rank(entry: dict) -> tuple[int, int]:
        meta = entry.get("genesis_meta") if isinstance(entry.get("genesis_meta"), dict) else {}
        is_personal = meta.get("resource_scope") == "user"
        is_org_default = bool(meta.get("is_org_default"))
        if is_org_default and not is_personal:
            return (0, 0)
        if not is_personal:
            return (1, 0)
        return (2, 0)

    candidates.sort(key=_rank)
    chosen = candidates[0]
    source_id = str(chosen.get("model_id") or "").strip()
    if not source_id:
        return None
    return source_id, chosen, "genesis-platform"


def maybe_auto_enable_vision_tool() -> bool:
    """Atomically bind and enable vision once on fresh installs once a vision model is available."""
    global _VISION_AUTO_ENABLE_DONE
    with _STATE_LOCK:
        if _VISION_AUTO_ENABLE_DONE:
            return False

    defaults = get_multimodal_defaults()
    if not defaults.get("vision_auto_enable", True):
        with _STATE_LOCK:
            _VISION_AUTO_ENABLE_DONE = True
        return False

    picked = _pick_best_vision_source()
    if picked is None:
        return False
    source_model_id, entry, source_kind = picked

    try:
        from jiuwenswarm.common.config import config_write_lock
        from jiuwenswarm.common.multimodal_models import MultimodalError, transition
        from jiuwenswarm.common.multimodal_store import MultimodalStore
        from jiuwenswarm.common.utils import get_config_file
        from jiuwenswarm.server.runtime.gateway_adapter.multimodal_config_adapter import (
            _build_connection_from_source,
        )

        path = get_config_file()
        if not path.is_file():
            return False
        with config_write_lock(config_path=path):
            try:
                raw, state = MultimodalStore._load(path, migrate=True)
            except MultimodalError:
                return False
            if state.get("vision_auto_enable_consumed") is True:
                with _STATE_LOCK:
                    _VISION_AUTO_ENABLE_DONE = True
                return False
            vision_binding = (state.get("tools") or {}).get("vision") or {}
            if vision_binding.get("model_id") is not None or vision_binding.get("enabled") is True:
                with _STATE_LOCK:
                    _VISION_AUTO_ENABLE_DONE = True
                return False

            connection, display_name = _build_connection_from_source(
                entry,
                source_model_id=source_model_id,
                source_kind=source_kind,
                purpose="understanding",
            )
            params = {
                "tool_id": "vision",
                "enabled": True,
                "source_model_payload": {
                    "model_id": f"mm_{uuid4()}",
                    "display_name": display_name,
                    "purpose": "understanding",
                    "capabilities": ["vision"],
                    "source_model_id": source_model_id,
                    "auto_managed": True,
                    "connection": connection,
                },
            }
            candidate, result = transition(state, "tools.update", params)
            candidate["vision_auto_enable_consumed"] = True
            if result.get("changed"):
                MultimodalStore._commit(path, raw, candidate)
            with _STATE_LOCK:
                _VISION_AUTO_ENABLE_DONE = True
            return bool(result.get("changed"))
    except Exception as exc:  # noqa: BLE001
        logger.debug("Deferred vision auto-enable skipped: %s", exc)
        return False


def schedule_vision_auto_enable() -> None:
    """Trigger one-shot vision auto-activation off the calling thread (O(1) no-op once done)."""
    global _SCHEDULED
    with _STATE_LOCK:
        if _VISION_AUTO_ENABLE_DONE or _SCHEDULED:
            return
        _SCHEDULED = True

    def _run() -> None:
        global _SCHEDULED
        try:
            maybe_auto_enable_vision_tool()
        finally:
            with _STATE_LOCK:
                _SCHEDULED = False

    thread = threading.Thread(target=_run, name="workpal-vision-auto-enable", daemon=True)
    thread.start()
