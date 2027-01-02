# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Warm the process-wide image-modality probe cache.

``DeepAgent._ensure_initialized`` warms native image support when
``enable_read_image_multimodal`` is left on auto. Native-image call sites read
the cache dynamically; when no verdict exists yet,
``schedule_image_support_probe`` fires a background probe (one LLM round-trip
carrying a tiny PNG) and image input stays disabled until a verdict is cached.

Two properties of that mechanism make the verdict unreliable in the agent
server unless it is warmed up here:

- The probe is an ``asyncio`` task, so it dies with the loop that scheduled
  it. The code adapter initializes the main agent inside a throwaway loop
  (``asyncio.run`` on a worker thread, see
  ``JiuwenSwarmCodeAdapter.create_instance``), so the probe scheduled there is
  cancelled before it can cache anything.
- ``create_subagent`` does not forward ``enable_read_image_multimodal``, so
  every sub-agent starts on auto and re-schedules the probe whenever the cache
  is still empty.

The net effect is a stray "what color is this image" request appearing at
sub-agent start-up. Probing once at server start (and again whenever the model
configuration changes) makes the cache authoritative, so agents read the
verdict instead of re-probing.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from openjiuwen.core.foundation.llm import Model
from openjiuwen.harness.image_modality_probe import (
    probe_cache_key,
    probe_image_support,
    reset_image_support_cache,
    set_cached_image_support,
)

from jiuwenswarm.common.config import (
    get_config,
    get_configured_read_image_multimodal,
    get_default_models,
)
from jiuwenswarm.common.utils import get_user_workspace_dir

logger = logging.getLogger(__name__)

# Upper bound for one warm-up round. Each probe already carries its own 5s
# timeout (plus one retry without the vendor reasoning switches), and probes
# run concurrently, so this only guards against a model client that ignores
# its own deadline -- server start-up must never hang on a probe.
_WARMUP_TOTAL_TIMEOUT_SECONDS = 30.0
_PROBE_RETRY_DELAY_SECONDS = 0.5
_DISK_CACHE_FILENAME = "image_modality_probe.json"
_DISK_CACHE_VERSION = 1
_DISK_CACHE_TTL_SECONDS = 7 * 24 * 3600.0
_DISK_CACHE_KEY_SEP = "\x00"


def _format_probe_key(key: tuple[str, str]) -> str:
    """Render a probe cache key for a log line."""
    api_base, model_name = key
    return f"api_base={api_base!r} model_name={model_name!r}"


def _entry_label(origin: str, index: int, entry: dict[str, Any]) -> str:
    """Name one configuration entry by its position in the file.

    The label identifies the entry as written. The key it resolves to is
    logged next to the label, because the two can differ.
    """
    label = f"{origin}[{index}]"
    alias = entry.get("alias")
    if alias:
        label = f"{label} alias={str(alias)!r}"
    return label


@dataclass
class _ProbeTarget:
    """One probe cache key and every configuration entry that resolved to it."""

    key: tuple[str, str]
    model: Model
    model_client_config: dict[str, Any]
    labels: list[str]
    declarations: list[bool]


def _declared_image_support(target: _ProbeTarget) -> bool | None:
    """Return the ``supports_vision`` verdict the operator declared, if any.

    Args:
        target: The probe target and the entries that resolved to it.

    Returns:
        The declared verdict, or ``None`` when no entry declared one or when
        entries sharing the key contradict each other.
    """
    declared = set(target.declarations)
    if not declared:
        return None
    if len(declared) == 1:
        return declared.pop()
    logger.warning(
        "[ImageModalityWarmup] %s: entries sharing this target declare conflicting "
        "supports_vision values (%s); probing instead of trusting either",
        _format_probe_key(target.key),
        ", ".join(target.labels),
    )
    return None


def _enumerate_probe_targets(config_base: dict[str, Any]) -> dict[tuple[str, str], _ProbeTarget]:
    """Group every configured model entry by the probe cache key it resolves to.

    Each entry is logged with the key it produced. The start-up log therefore
    shows which entries were read, and which of them landed on a key that an
    earlier entry had already claimed.

    Args:
        config_base: The resolved ``config.yaml`` mapping.

    Returns:
        The probe targets, keyed by cache key, in configuration order.
    """
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        build_model_from_entry,
    )

    entries = [entry for entry in get_default_models(config_base) if isinstance(entry, dict)]
    logger.info("[ImageModalityWarmup] enumerating %d configured model entry(ies)", len(entries))

    targets: dict[tuple[str, str], _ProbeTarget] = {}
    counters = {"models.defaults": 0, "models.agentos": 0}
    for entry in entries:
        model_client_config = entry.get("model_client_config") or {}
        model_config_obj = entry.get("model_config_obj") or {}
        origin = (
            "models.agentos"
            if isinstance(model_config_obj, dict) and model_config_obj.get("_source") == "agentos"
            else "models.defaults"
        )
        # ``origin`` is always one of the two keys ``counters`` was built with, so
        # the default is unreachable. A bare subscript would leave that implicit.
        index = counters.get(origin, 0)
        counters[origin] = index + 1

        label = _entry_label(origin, index, entry)
        if not model_client_config.get("model_name"):
            logger.info("[ImageModalityWarmup] %s: no model_name, not probed", label)
            continue
        try:
            model = build_model_from_entry(model_client_config, model_config_obj)
        except Exception as exc:  # noqa: BLE001 - a bad entry must not stop the rest
            logger.warning("[ImageModalityWarmup] %s: unusable entry, not probed: %s", label, exc)
            continue
        key = probe_cache_key(model)
        if key is None:
            logger.warning("[ImageModalityWarmup] %s: no probe cache key, not probed", label)
            continue

        declared = model_client_config.get("supports_vision")
        existing = targets.get(key)
        if existing is None:
            targets[key] = _ProbeTarget(
                key=key,
                model=model,
                model_client_config=dict(model_client_config),
                labels=[label],
                declarations=[declared] if isinstance(declared, bool) else [],
            )
            logger.info("[ImageModalityWarmup] %s -> %s", label, _format_probe_key(key))
            continue

        existing.labels.append(label)
        if isinstance(declared, bool):
            existing.declarations.append(declared)
        logger.info(
            "[ImageModalityWarmup] %s -> %s (already claimed by %s)",
            label,
            _format_probe_key(key),
            existing.labels[0],
        )

    return targets


def _neutralize_contested_target(target: _ProbeTarget) -> bool:
    """Strip the per-entry request configuration from a contested target.

    Several entries that resolve to one cache key are probed once. At most one
    of their ``model_config_obj`` blocks could go out with that probe. The
    entries were written as different things, so any one block sent this way
    speaks for entries that did not ask for it.

    ``model_config_obj`` shapes the request body: sampling parameters,
    ``extra_body``, and the rest. ``model_client_config`` only states how to
    reach the endpoint, and every entry in this group agrees on the endpoint
    and on the model name. The target therefore keeps the connection settings
    of the first entry and sends no request configuration.

    Args:
        target: The probe target to rebuild in place.

    Returns:
        True when the target is still probeable.
    """
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        build_model_from_entry,
    )

    logger.warning(
        "[ImageModalityWarmup] %d entries resolve to one probe target %s: %s. "
        "Probing it once, with no model_config_obj, so no entry's request "
        "configuration is sent on another entry's behalf.",
        len(target.labels),
        _format_probe_key(target.key),
        ", ".join(target.labels),
    )
    try:
        target.model = build_model_from_entry(target.model_client_config, {})
    except Exception as exc:  # noqa: BLE001 - a bad entry must not stop the rest
        logger.warning(
            "[ImageModalityWarmup] %s: cannot rebuild without request configuration, "
            "not probed: %s",
            _format_probe_key(target.key),
            exc,
        )
        return False
    return True


def _multimodal_vision_keys(config_base: dict[str, Any]) -> set[tuple[str, str]]:
    """Collect ``(normalized_api_base, model_name)`` declared as vision understanding models.

    ``config.yaml`` already declares vision-capable understanding models under
    ``multimodal.models``. Reusing those declarations avoids redundant 5-second
    startup probes for models the operator already registered for vision.
    """
    multimodal = config_base.get("multimodal")
    if not isinstance(multimodal, dict):
        return set()
    entries = multimodal.get("models")
    if not isinstance(entries, list):
        return set()
    keys: set[tuple[str, str]] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        purpose = str(entry.get("purpose") or "").strip().lower()
        if purpose != "understanding":
            continue
        capabilities = entry.get("capabilities")
        if not isinstance(capabilities, (list, tuple, set)):
            continue
        if not any(str(cap).strip().lower() == "vision" for cap in capabilities):
            continue
        conn = entry.get("connection")
        if not isinstance(conn, dict):
            continue
        model_name = str(conn.get("model_name") or "").strip()
        if not model_name:
            continue
        api_base = str(conn.get("api_base") or "").strip().rstrip("/")
        keys.add((api_base, model_name))
    return keys


def _disk_cache_path() -> Path:
    """Return system-state cache file path under ``<data_root>/cache/``."""
    return get_user_workspace_dir() / "cache" / _DISK_CACHE_FILENAME


def _encode_disk_key(key: tuple[str, str]) -> str:
    return f"{key[0].rstrip('/')}{_DISK_CACHE_KEY_SEP}{key[1]}"


def _load_disk_probe_cache(*, now: float | None = None) -> dict[str, float]:
    """Load non-expired confirmed ``image_input=True`` probe verdicts from disk."""
    current = time.time() if now is None else now
    path = _disk_cache_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict) or raw.get("version") != _DISK_CACHE_VERSION:
        return {}
    entries = raw.get("entries")
    if not isinstance(entries, dict):
        return {}
    valid: dict[str, float] = {}
    for encoded_key, meta in entries.items():
        if not isinstance(encoded_key, str) or not isinstance(meta, dict):
            continue
        if meta.get("supported") is not True:
            continue
        updated_at = meta.get("updated_at")
        if (
            isinstance(updated_at, bool)
            or not isinstance(updated_at, (int, float))
            or not math.isfinite(float(updated_at))
        ):
            continue
        age = current - float(updated_at)
        if age < -300.0 or age > _DISK_CACHE_TTL_SECONDS:
            continue
        valid[encoded_key] = float(updated_at)
    return valid


def _save_disk_probe_verdicts(
    confirmed_true_keys: list[tuple[str, str]],
    *,
    evict_keys: list[tuple[str, str]] | None = None,
    now: float | None = None,
) -> None:
    """Persist confirmed ``image_input=True`` verdicts and evict ``False`` keys."""
    evict_encoded = {_encode_disk_key(key) for key in (evict_keys or ())}
    if not confirmed_true_keys and not evict_encoded:
        return
    current = time.time() if now is None else now
    existing = _load_disk_probe_cache(now=current)
    changed = False
    for encoded in evict_encoded:
        if encoded in existing:
            existing.pop(encoded, None)
            changed = True
    for key in confirmed_true_keys:
        existing[_encode_disk_key(key)] = current
        changed = True
    if not changed:
        return
    payload = {
        "version": _DISK_CACHE_VERSION,
        "entries": {
            encoded_key: {"supported": True, "updated_at": updated_at}
            for encoded_key, updated_at in existing.items()
        },
    }
    path = _disk_cache_path()
    tmp_path = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp_path, path)
    except OSError as exc:
        logger.debug("[ImageModalityWarmup] persist disk cache failed: %s", exc)
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass


def _clear_disk_probe_cache() -> None:
    """Remove persisted probe cache on model reconfiguration."""
    try:
        _disk_cache_path().unlink(missing_ok=True)
    except OSError as exc:
        logger.debug("[ImageModalityWarmup] clear disk cache failed: %s", exc)


def _build_probe_models(config_base: dict[str, Any]) -> list[Model]:
    """Build one Model per distinct probe cache key in ``models.defaults``.

    The probe verdict is cached by ``(api_base, model_name)``. That key is
    computed after environment substitution, so entries written as different
    things can still land on one key. Such entries are probed once, and the
    probe then sends none of their request configuration. See
    :func:`_neutralize_contested_target`.

    Entries that declare ``supports_vision`` in ``model_client_config`` or
    match a ``vision`` understanding entry in ``multimodal.models`` are not
    probed at all. The declared verdict is written into the cache instead.

    Args:
        config_base: The resolved ``config.yaml`` mapping.

    Returns:
        The models to probe, in configuration order.
    """
    multimodal_vision_keys = _multimodal_vision_keys(config_base)
    models: list[Model] = []
    for target in _enumerate_probe_targets(config_base).values():
        # The explicit declaration on models.defaults is read first.
        declared = _declared_image_support(target)
        if declared is not None:
            set_cached_image_support(target.key, declared)
            logger.info(
                "[ImageModalityWarmup] %s image_input=%s (declared via supports_vision)",
                _format_probe_key(target.key),
                declared,
            )
            continue

        # Fall back to multimodal.models vision declaration only when no
        # contradictory supports_vision declarations exist on models.defaults.
        if (
            not target.declarations
            and (target.key[0].rstrip("/"), target.key[1]) in multimodal_vision_keys
        ):
            set_cached_image_support(target.key, True)
            logger.info(
                "[ImageModalityWarmup] %s image_input=True (declared via multimodal.models)",
                _format_probe_key(target.key),
            )
            continue

        if len(target.labels) > 1 and not _neutralize_contested_target(target):
            continue

        models.append(target.model)
    return models


async def warm_image_modality_cache(
    config_base: dict[str, Any] | None = None,
    *,
    reason: str,
    report_status: bool = False,
) -> bool | None:
    """Probe every configured model once and cache the verdicts.

    Never raises and never leaves the caller hanging: probe failures are
    swallowed by ``probe_image_support`` itself, and the whole round is bounded
    by :data:`_WARMUP_TOTAL_TIMEOUT_SECONDS`.

    Args:
        config_base: The resolved ``config.yaml`` mapping. Read from
            ``get_config()`` when omitted.
        reason: Short tag for the log line ("startup" / "model config change").
    """
    effective_config = config_base if isinstance(config_base, dict) else get_config()

    # 企业版进程预热时尚无 request 路由，本地 yaml/env 往往仍是 .env.template
    # 占位模型；此时视为「未配置好模型」，不做多模态探测，避免打到 example.com。
    # 真正会话会按企业库模型在 DeepAgent auto 路径按需探测。
    from jiuwenswarm.enterprise import is_enterprise

    if is_enterprise():
        logger.info(
            "[ImageModalityWarmup] skipped (%s): "
            "enterprise edition has no process-level model yet",
            reason,
        )
        return True if report_status else None

    if get_configured_read_image_multimodal(effective_config) is not None:
        logger.info(
            "[ImageModalityWarmup] skipped (%s): "
            "react.enable_read_image_multimodal is set explicitly",
            reason,
        )
        return True if report_status else None

    models = _build_probe_models(effective_config)
    if not models:
        logger.info("[ImageModalityWarmup] skipped (%s): no probeable model configured", reason)
        return True if report_status else None

    logger.info("[ImageModalityWarmup] probing %d model(s) (%s)", len(models), reason)
    deadline = time.monotonic() + _WARMUP_TOTAL_TIMEOUT_SECONDS
    try:
        verdicts = list(
            await asyncio.wait_for(
                asyncio.gather(
                    *(probe_image_support(model) for model in models),
                    return_exceptions=True,
                ),
                timeout=_WARMUP_TOTAL_TIMEOUT_SECONDS,
            )
        )
    except asyncio.TimeoutError:
        logger.warning(
            "[ImageModalityWarmup] probe round timed out after %.0fs (%s); "
            "restoring cached verdicts where available",
            _WARMUP_TOTAL_TIMEOUT_SECONDS,
            reason,
        )
        disk_cache = _load_disk_probe_cache()
        for model in models:
            key = probe_cache_key(model)
            if key is not None and _encode_disk_key(key) in disk_cache:
                set_cached_image_support(key, True)
                logger.info(
                    "[ImageModalityWarmup] %s image_input=True "
                    "(restored from disk cache after round timeout)",
                    _format_probe_key(key),
                )
        return False if report_status else None

    # Retry inconclusive (None) probes sequentially once after a short backoff
    # so transient startup bursts / gateway jitter do not leave vision-capable
    # models permanently image-blind for the entire process lifetime.
    retry_indices = [idx for idx, verdict in enumerate(verdicts) if verdict is None]
    if retry_indices and (deadline - time.monotonic()) > _PROBE_RETRY_DELAY_SECONDS:
        await asyncio.sleep(_PROBE_RETRY_DELAY_SECONDS)
        for idx in retry_indices:
            remaining = deadline - time.monotonic()
            if remaining <= 0.5:
                break
            try:
                retried = await asyncio.wait_for(
                    probe_image_support(models[idx]),
                    timeout=remaining,
                )
            except asyncio.TimeoutError:
                retried = None
            except Exception as exc:  # noqa: BLE001
                retried = exc
            verdicts[idx] = retried

    disk_cache: dict[str, float] | None = None
    confirmed_true_keys: list[tuple[str, str]] = []
    confirmed_false_keys: list[tuple[str, str]] = []
    available = True
    for model, verdict in zip(models, verdicts):
        key = probe_cache_key(model)
        label = _format_probe_key(key) if key is not None else "unknown target"
        if isinstance(verdict, BaseException):
            available = False
            logger.warning(
                "[ImageModalityWarmup] probe failed for %s: %s",
                label,
                verdict,
            )
            continue
        if verdict is True and key is not None:
            confirmed_true_keys.append(key)
        elif verdict is False and key is not None:
            confirmed_false_keys.append(key)
        if verdict is None:
            if key is not None:
                if disk_cache is None:
                    disk_cache = _load_disk_probe_cache()
                if _encode_disk_key(key) in disk_cache:
                    set_cached_image_support(key, True)
                    logger.info(
                        "[ImageModalityWarmup] %s image_input=True "
                        "(restored from disk cache after inconclusive probe)",
                        label,
                    )
                    continue
            available = False
        logger.info(
            "[ImageModalityWarmup] %s image_input=%s (probed)",
            label,
            "unknown (not cached)" if verdict is None else verdict,
        )

    if confirmed_true_keys or confirmed_false_keys:
        _save_disk_probe_verdicts(confirmed_true_keys, evict_keys=confirmed_false_keys)
    return available if report_status else None


async def refresh_image_modality_cache(
    config_base: dict[str, Any] | None = None,
    *,
    reason: str,
) -> None:
    """Drop cached verdicts and re-probe the currently configured models.

    Used after a model configuration change: an entry may now point at a
    different endpoint, key or backend behind the same ``(api_base,
    model_name)``, so a stale verdict must not survive.

    Args:
        config_base: The resolved ``config.yaml`` mapping. Read from
            ``get_config()`` when omitted.
        reason: Short tag for the log line.
    """
    reset_image_support_cache()
    _clear_disk_probe_cache()
    await warm_image_modality_cache(config_base, reason=reason)


__all__ = [
    "warm_image_modality_cache",
    "refresh_image_modality_cache",
]
