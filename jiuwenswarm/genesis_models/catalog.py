"""Enterprise model catalog and quota synchronization from Genesis Platform."""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Literal
from urllib.parse import urlparse

import httpx

from jiuwenswarm.genesis_auth.config import GenesisAuthConfig, get_genesis_auth_dir, prefer_ipv4_loopback
from jiuwenswarm.genesis_auth.errors import (
    GenesisAuthError,
    make_auth_timeout_error,
    make_auth_unreachable_error,
)
from jiuwenswarm.genesis_auth.oidc import GenesisAuthService, get_genesis_auth_service
from jiuwenswarm.genesis_models.proxy_state import get_local_proxy_config

logger = logging.getLogger(__name__)

GENESIS_PLATFORM_MODEL_SOURCE = "genesis-platform"
# Do NOT use ":" in model_id — JiuwenSwarm encodes selections as "model:<id>" / "model_group:<id>[:<route_id>]"
# and parses them with split(":", 2).
GENESIS_MODEL_ID_PREFIX = "genesis_"
# Default per-request output budget for Genesis chat/vision models (32K fits long
# office deliverables plus reasoning tokens without over-reserving shared windows).
DEFAULT_GENESIS_MAX_OUTPUT_TOKENS = 32_768
_MIN_GENESIS_WINDOW_OUTPUT_CAP = 2_048
_CHAT_COMPLETION_MODEL_TYPES: frozenset[str] = frozenset({"chat", "vision"})
ModelEgressZone = Literal["local", "intranet", "external", "unknown"]
VALID_MODEL_EGRESS_ZONES: frozenset[str] = frozenset({"local", "intranet", "external", "unknown"})
_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})
_CACHE_TTL_SECONDS = 120.0
_ERROR_CACHE_TTL_SECONDS = 10.0
_CACHE_LOCK = threading.RLock()

HttpClientFactory = Callable[[float], httpx.Client]


def _default_http_client(timeout: float) -> httpx.Client:
    return httpx.Client(timeout=timeout, follow_redirects=False)


def _cache_file_path() -> Path:
    return get_genesis_auth_dir() / "genesis_models_cache.json"


_GOVERNANCE_WAKEUP_CODES: frozenset[str] = frozenset(
    {
        "GOVERNANCE_ENROLLMENT_REQUIRED",
        "GOVERNANCE_STREAM_REQUIRED",
        "WORKPAL_GOVERNANCE_REQUIRED",
        "GOVERNANCE_NOT_READY",
        "GOVERNANCE_REQUIRED",
    },
)


def _governance_catalog_error(governance_error: str) -> dict[str, Any]:
    """Map an actionable governance gate code to a user-facing catalog error payload."""
    code = str(governance_error or "GOVERNANCE_NOT_READY").strip().upper()
    mapping: dict[str, tuple[str, str, bool]] = {
        "GOVERNANCE_HANDSHAKING": (
            "正在同步组织策略与模型目录…",
            "后台正在建立受管组织连接，通常数秒内自动就绪，也可点击重试。",
            True,
        ),
        "GOVERNANCE_REAUTH_REQUIRED": (
            "组织受管登录态已过期，请重新登录",
            "当前登录已超过组织安全有效期或缺少必要授权，刷新无法恢复，请重新登录后获取模型目录。",
            True,
        ),
        "GOVERNANCE_NOTICE_REQUIRED": (
            "请先确认组织合规告知",
            "完成组织托管与安全审计告知确认后，模型目录将自动同步。",
            True,
        ),
        "GOVERNANCE_UPGRADE_REQUIRED": (
            "当前客户端版本低于组织最低要求",
            "请先升级 WorkPal 客户端后再使用企业模型目录。",
            False,
        ),
        "GOVERNANCE_PERMISSION_DENIED": (
            "当前账号或组织暂未获准访问受管模型",
            "请联系组织管理员确认账号与租户托管权限。",
            False,
        ),
        "GOVERNANCE_PAUSED": (
            "受管组织策略已暂停，模型目录暂不可用",
            "请联系组织管理员确认托管策略状态后重试。",
            True,
        ),
        "GOVERNANCE_RESTRICTED": (
            "受管配置受限，模型目录暂不可用",
            "请检查客户端托管环境配置或联系管理员处理。",
            False,
        ),
    }
    if code in mapping:
        message, hint, recoverable = mapping[code]
        return {
            "code": code,
            "message": message,
            "hint": hint,
            "recoverable": recoverable,
        }
    return {
        "code": "GOVERNANCE_NOT_READY",
        "message": "受管组织策略尚未就绪，模型目录暂不可用",
        "hint": "请等待组织策略协商完成或联系管理员确认托管策略已发布。",
        "recoverable": True,
    }


def _extract_gateway_403_info(resp: httpx.Response) -> tuple[bool, str, str]:
    """Extract (is_governance_wakeup, safe_code, safe_detail) from a 403 response."""
    header_wakeup = str(resp.headers.get("X-WorkPal-Governance-Required") or "").strip() == "1"
    code = ""
    detail = ""
    try:
        body = resp.json()
    except Exception:  # noqa: BLE001
        body = None
    if isinstance(body, dict):
        raw_err = body.get("error") if isinstance(body.get("error"), dict) else None
        raw_code = body.get("code") or (raw_err.get("code") if raw_err else None)
        raw_detail = (
            body.get("detail")
            or body.get("message")
            or (raw_err.get("message") if raw_err else None)
        )
        if isinstance(raw_code, str):
            code = raw_code.strip()[:64]
        if isinstance(raw_detail, str):
            cleaned = " ".join(raw_detail.split()).strip()
            if cleaned and ":\\" not in cleaned and not cleaned.startswith("/"):
                detail = cleaned[:160]
    is_wakeup = header_wakeup or code.upper() in _GOVERNANCE_WAKEUP_CODES
    return is_wakeup, code, detail


def _managed_cache_scope(session_summary: dict[str, Any] | None = None) -> tuple[str, int, str]:
    """Return ``(deployment_id, policy_revision, login_ref)`` for managed catalog cache scoping."""
    try:
        from jiuwenswarm.genesis_governance.config import (
            is_governance_active,
            load_release_config,
            read_session_governance_binding,
        )
        from jiuwenswarm.genesis_governance.model_bridge import current_managed_policy_revision

        if not is_governance_active():
            return "", 0, ""
        cfg = load_release_config()
        deployment_id = cfg.deployment_id
        login_ref = ""
        user_sub = ""
        if isinstance(session_summary, dict):
            if not deployment_id:
                deployment_id = str(session_summary.get("governance_deployment_id") or "")
            login_ref = str(session_summary.get("governance_login_ref") or "")
            raw_user = session_summary.get("user")
            if isinstance(raw_user, dict):
                user_sub = str(raw_user.get("sub") or "")
        # Public session summaries from get_status() omit internal governance fields;
        # fall back to the mtime-cached on-disk session binding without leaking them to UI.
        if not deployment_id or not login_ref:
            disk_dep, disk_login_ref = read_session_governance_binding(expected_user_sub=user_sub)
            if not deployment_id:
                deployment_id = disk_dep
            if not login_ref:
                login_ref = disk_login_ref
        return deployment_id, current_managed_policy_revision(), login_ref
    except Exception:  # noqa: BLE001
        return "", 0, ""


def _matches_catalog_identity(
    cached: dict[str, Any],
    session: dict[str, Any],
    config: GenesisAuthConfig,
) -> bool:
    user = session.get("user") or {}
    deployment_id, policy_rev, login_ref = _managed_cache_scope(session)
    if deployment_id or policy_rev:
        if (
            cached.get("deployment_id") != deployment_id
            or cached.get("login_ref") != login_ref
            or int(cached.get("policy_revision") or 0) != policy_rev
        ):
            return False
    return bool(
        user.get("sub")
        and cached.get("user_sub") == user["sub"]
        and cached.get("tenant_id") == str(user.get("tenant_id") or "")
        and cached.get("issuer") == session.get("issuer") == config.auth_issuer
        and cached.get("platform_base_url") == config.platform_base_url
    )


_ALLOWED_BILLING_TONES: frozenset[str] = frozenset({"emerald", "sky", "amber", "violet", "slate"})
_ALLOWED_BILLING_SOURCES: frozenset[str] = frozenset({"auto", "manual", "free"})
_ALLOWED_PRICING_SOURCES: frozenset[str] = frozenset({"tenant_override", "platform_inherited", "unpriced"})
_ALLOWED_PRICE_STATUSES: frozenset[str] = frozenset({"normal", "discounted", "free_promo", "peak"})


def _sanitize_billing_badge(raw: Any, *, resource_scope: str) -> dict[str, Any] | None:
    """Whitelist-sanitize a model billing badge from Platform so procurement prices never leak."""
    if resource_scope == "user" or not isinstance(raw, dict):
        return None
    pricing_source = str(raw.get("pricing_source") or "unpriced").strip()
    if pricing_source not in _ALLOWED_PRICING_SOURCES:
        pricing_source = "unpriced"
    billing_mode_raw = raw.get("billing_mode")
    billing_mode = str(billing_mode_raw).strip() if isinstance(billing_mode_raw, str) and billing_mode_raw.strip() else None
    raw_bps = raw.get("multiplier_bps")
    multiplier_bps = int(raw_bps) if type(raw_bps) is int and 0 <= raw_bps <= 1_000_000 else None
    raw_label = raw.get("multiplier_label")
    multiplier_label = str(raw_label).strip()[:32] if isinstance(raw_label, str) and raw_label.strip() else None
    raw_mult_source = raw.get("multiplier_source")
    multiplier_source = (
        str(raw_mult_source).strip()
        if isinstance(raw_mult_source, str) and str(raw_mult_source).strip() in _ALLOWED_BILLING_SOURCES
        else None
    )
    raw_promo = raw.get("promo_label")
    promo_label = str(raw_promo).strip()[:32] if isinstance(raw_promo, str) and raw_promo.strip() else None
    raw_tone = str(raw.get("tone") or "slate").strip()
    tone = raw_tone if raw_tone in _ALLOWED_BILLING_TONES else "slate"
    raw_unit = raw.get("credit_unit_name")
    credit_unit_name = str(raw_unit).strip()[:32] if isinstance(raw_unit, str) and raw_unit.strip() else "积分"
    raw_base_bps = raw.get("base_multiplier_bps")
    base_multiplier_bps = int(raw_base_bps) if type(raw_base_bps) is int and 0 <= raw_base_bps <= 1_000_000 else None
    raw_base_label = raw.get("base_multiplier_label")
    base_multiplier_label = (
        str(raw_base_label).strip()[:32] if isinstance(raw_base_label, str) and raw_base_label.strip() else None
    )
    raw_price_status = str(raw.get("price_status") or "normal").strip()
    price_status = raw_price_status if raw_price_status in _ALLOWED_PRICE_STATUSES else "normal"
    raw_detail = raw.get("promo_detail")
    promo_detail = str(raw_detail).strip()[:200] if isinstance(raw_detail, str) and raw_detail.strip() else None
    raw_schedule = raw.get("schedule_hint")
    schedule_hint = str(raw_schedule).strip()[:160] if isinstance(raw_schedule, str) and raw_schedule.strip() else None
    return {
        "pricing_source": pricing_source,
        "billing_mode": billing_mode,
        "multiplier_bps": multiplier_bps,
        "multiplier_label": multiplier_label,
        "multiplier_source": multiplier_source,
        "promo_label": promo_label,
        "tone": tone,
        "is_free": bool(raw.get("is_free", False)),
        "is_priced": bool(raw.get("is_priced", False)),
        "credit_unit_name": credit_unit_name,
        "base_multiplier_bps": base_multiplier_bps,
        "base_multiplier_label": base_multiplier_label,
        "price_status": price_status,
        "promo_detail": promo_detail,
        "schedule_hint": schedule_hint,
    }


def _parse_positive_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value > 0 else None


@dataclass
class GenesisEnterpriseModel:
    """Normalized enterprise model metadata returned by Platform /api/model-gateway/v1/models."""

    id: str
    display_name: str
    provider_code: str = ""
    provider_name: str = ""
    resource_scope: str = "tenant"
    model_type: str = "chat"
    is_default: bool = False
    supports_stream: bool = True
    supports_tools: bool = True
    capabilities: list[str] = field(default_factory=list)
    supports_multimodal: bool = False
    supports_vision_input: bool = False
    supports_audio_input: bool = False
    supports_audio_output: bool = False
    supports_video_input: bool = False
    supports_reference_image: bool = False
    context_window: int | None = None
    max_input_tokens: int | None = None
    max_output_tokens: int | None = None
    supports_reasoning: bool = False
    reasoning_mode: str = "none"
    created: int = 0
    owned_by: str = "enterprise"
    egress_zone: str = "intranet"
    billing_badge: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> GenesisEnterpriseModel | None:
        model_id = str(data.get("id") or "").strip()
        if not model_id:
            return None
        context_window = _parse_positive_int(data.get("context_window"))
        max_input_tokens = _parse_positive_int(data.get("max_input_tokens"))
        max_output_tokens = _parse_positive_int(data.get("max_output_tokens"))
        raw_scope = str(data.get("resource_scope") or "").strip().lower()
        owned_by = str(data.get("owned_by") or "enterprise").strip().lower() or "enterprise"
        if raw_scope in {"tenant", "user"}:
            resource_scope = raw_scope
        else:
            resource_scope = "user" if owned_by == "user" else "tenant"
        raw_type = str(data.get("model_type") or "chat").strip().lower()
        model_type = raw_type if raw_type in {"chat", "vision", "image", "video"} else "chat"
        raw_caps = data.get("capabilities")
        capabilities = [str(item).strip().lower() for item in raw_caps if isinstance(item, str) and item.strip()] if isinstance(raw_caps, list) else []
        supports_vision_input = bool(data.get("supports_vision_input", False)) or model_type == "vision"
        supports_audio_input = bool(data.get("supports_audio_input", False))
        supports_audio_output = bool(data.get("supports_audio_output", False))
        supports_video_input = bool(data.get("supports_video_input", False))
        supports_reference_image = bool(data.get("supports_reference_image", False))
        supports_multimodal = bool(
            data.get("supports_multimodal", False)
            or model_type in {"vision", "image", "video"}
            or supports_vision_input
            or supports_audio_input
            or supports_audio_output
            or supports_video_input
        )
        raw_zone = str(data.get("egress_zone") or "").strip().lower()
        egress_zone = raw_zone if raw_zone in {"local", "intranet", "external"} else "intranet"
        return cls(
            id=model_id,
            display_name=str(data.get("display_name") or model_id).strip(),
            provider_code=str(data.get("provider_code") or "").strip(),
            provider_name=str(data.get("provider_name") or "").strip(),
            resource_scope=resource_scope,
            model_type=model_type,
            is_default=bool(data.get("is_default", False)) and model_type == "chat",
            supports_stream=bool(data.get("supports_stream", True)),
            supports_tools=bool(data.get("supports_tools", True)),
            capabilities=capabilities,
            supports_multimodal=supports_multimodal,
            supports_vision_input=supports_vision_input,
            supports_audio_input=supports_audio_input,
            supports_audio_output=supports_audio_output,
            supports_video_input=supports_video_input,
            supports_reference_image=supports_reference_image,
            context_window=context_window,
            max_input_tokens=max_input_tokens,
            max_output_tokens=max_output_tokens,
            supports_reasoning=bool(data.get("supports_reasoning", False)),
            reasoning_mode=str(data.get("reasoning_mode") or "none").strip() or "none",
            created=int(data.get("created") or 0),
            owned_by=owned_by,
            egress_zone=egress_zone,
            billing_badge=_sanitize_billing_badge(data.get("billing_badge"), resource_scope=resource_scope),
        )


def classify_model_egress_zone(entry: Any) -> ModelEgressZone:
    """Derive a zero-trust data egress zone for a runtime model config entry."""
    if not isinstance(entry, dict):
        return "unknown"
    meta = entry.get("genesis_meta")
    meta = meta if isinstance(meta, dict) else {}
    explicit = str(entry.get("egress_zone") or meta.get("egress_zone") or "").strip().lower()
    if explicit in {"local", "intranet", "external"}:
        return explicit  # type: ignore[return-value]
    if is_genesis_model_entry(entry):
        return "intranet"
    client_cfg = entry.get("model_client_config")
    client_cfg = client_cfg if isinstance(client_cfg, dict) else {}
    api_base = str(client_cfg.get("api_base") or entry.get("api_base") or "").strip()
    if not api_base:
        return "unknown"
    parsed = urlparse(api_base)
    host = (parsed.hostname or "").strip().lower()
    if not host:
        return "unknown"
    if host in _LOOPBACK_HOSTS:
        return "local"
    return "external"


def is_genesis_model_entry(entry: Any) -> bool:
    """Return True if a WorkPal model config entry comes from Genesis Platform."""
    if not isinstance(entry, dict):
        return False
    return entry.get("source") == GENESIS_PLATFORM_MODEL_SOURCE


def resolve_genesis_default_max_tokens(model: GenesisEnterpriseModel) -> int | None:
    """Compute a safe default request ``max_tokens`` for a Genesis enterprise model.

    Omitting ``max_tokens`` lets some upstream providers/gateways fall back to a
    small default (e.g. 2048 tokens), truncating reasoning-enabled or long office
    responses. Conversely, forwarding ``model.max_output_tokens`` verbatim (e.g.
    393216) can trigger 400 errors on shared-window endpoints when
    ``prompt_tokens + max_tokens > context_window``.

    Args:
        model: Normalized Genesis enterprise model metadata.

    Returns:
        Positive integer ``max_tokens`` default, or ``None`` when not applicable.
    """
    if model.model_type not in _CHAT_COMPLETION_MODEL_TYPES:
        return None
    max_output = _parse_positive_int(model.max_output_tokens)
    if max_output is None:
        return None

    effective = min(max_output, DEFAULT_GENESIS_MAX_OUTPUT_TOKENS)
    context_window = _parse_positive_int(model.context_window)
    if context_window is None:
        return effective

    max_input = _parse_positive_int(model.max_input_tokens)
    if max_input is None:
        # Reserve at least 75% of shared windows for prompt/context (128K -> 32K,
        # 64K -> 16K, 32K -> 8K), while never exceeding half of an ultra-small window.
        window_cap = min(
            max(1, context_window // 2),
            max(_MIN_GENESIS_WINDOW_OUTPUT_CAP, context_window // 4),
        )
        return min(effective, window_cap)
    if max_input < context_window:
        return min(effective, context_window - max_input)
    return effective


def build_genesis_model_entry(
    model: GenesisEnterpriseModel,
    *,
    proxy_base_url: str,
    local_proxy_key: str,
    tenant_name: str = "",
) -> dict[str, Any]:
    """Convert a GenesisEnterpriseModel into a read-only WorkPal runtime model entry.

    Entries are overlaid at runtime by get_available_models() and never persisted
    to config.yaml. Actual inference requests go through the local loopback proxy
    which injects the fresh OIDC Bearer access_token on every request.
    """
    # model_config_obj maps to openjiuwen ModelRequestConfig (request-level parameters only).
    # Never place client connection keys (model_provider / api_base / api_key) here because
    # ModelRequestConfig has extra='allow' and forwards unknown keys to OpenAI AsyncCompletions.create().
    model_config_obj: dict[str, Any] = {}
    context_window = _parse_positive_int(model.context_window)
    if context_window is not None:
        model_config_obj["context_window"] = context_window
    default_max_tokens = resolve_genesis_default_max_tokens(model)
    if default_max_tokens is not None:
        model_config_obj["max_tokens"] = default_max_tokens

    return {
        "model_id": f"{GENESIS_MODEL_ID_PREFIX}{model.id}",
        "alias": model.display_name,
        "is_default": False,
        "source": GENESIS_PLATFORM_MODEL_SOURCE,
        "egress_zone": model.egress_zone,
        "read_only": True,
        "is_free": False,
        "genesis_meta": {
            "gateway_model_id": model.id,
            "provider_code": model.provider_code,
            "provider_name": model.provider_name,
            "resource_scope": model.resource_scope,
            "model_type": model.model_type,
            "egress_zone": model.egress_zone,
            "is_org_default": model.is_default and model.resource_scope == "tenant",
            "is_personal_default": model.is_default and model.resource_scope == "user",
            "supports_stream": model.supports_stream,
            "supports_tools": model.supports_tools,
            "capabilities": list(model.capabilities),
            "supports_multimodal": model.supports_multimodal,
            "supports_vision_input": model.supports_vision_input,
            "supports_audio_input": model.supports_audio_input,
            "supports_audio_output": model.supports_audio_output,
            "supports_video_input": model.supports_video_input,
            "supports_reference_image": model.supports_reference_image,
            "context_window": model.context_window,
            "max_input_tokens": model.max_input_tokens,
            "max_output_tokens": model.max_output_tokens,
            "supports_reasoning": model.supports_reasoning,
            "reasoning_mode": model.reasoning_mode,
            "tenant_name": tenant_name,
            "billing_badge": dict(model.billing_badge) if isinstance(model.billing_badge, dict) else None,
        },
        "model_client_config": {
            "client_provider": "OpenAI",
            "model_name": model.id,
            "api_base": proxy_base_url,
            "api_key": local_proxy_key,
            "verify_ssl": False,
            "vendor_key": "genesis-platform",
            # Explicit vision declaration skips startup image_modality_warmup probes.
            "supports_vision": model.supports_vision_input,
        },
        "model_config_obj": model_config_obj,
    }


def _read_disk_cache() -> dict[str, Any] | None:
    path = _cache_file_path()
    if not path.exists():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else None
    except Exception as exc:
        logger.debug("Failed to read genesis_models_cache.json: %s", exc)
        return None


def _write_disk_cache(payload: dict[str, Any]) -> None:
    path = _cache_file_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    fd, tmp_name = tempfile.mkstemp(prefix="genesis_models_", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def clear_genesis_models_cache() -> None:
    """Clear cached enterprise models and quota (called on logout or endpoint change)."""
    with _CACHE_LOCK:
        path = _cache_file_path()
        if path.exists():
            try:
                path.unlink()
            except OSError:
                pass


class GenesisModelCatalogService:
    """Synchronizes enterprise models & quota from Genesis Platform for WorkPal."""

    def __init__(
        self,
        auth_service: GenesisAuthService | None = None,
        http_client_factory: HttpClientFactory | None = None,
    ) -> None:
        self._auth = auth_service if auth_service is not None else get_genesis_auth_service()
        self._http_factory = http_client_factory if http_client_factory is not None else _default_http_client

    def get_catalog(self, *, force_refresh: bool = False) -> dict[str, Any]:
        """Return cached or freshly fetched enterprise models and monthly quota."""
        status = self._auth.get_status()
        if not status.get("authenticated"):
            clear_genesis_models_cache()
            return {
                "authenticated": False,
                "gateway_ready": False,
                "tenant_name": "",
                "models": [],
                "quota": None,
                "synced_at": None,
                "error": None,
            }

        session_summary = status.get("session") or {}
        user_info = session_summary.get("user") or {}
        tenant_name = str(user_info.get("tenant_name") or "")
        cfg = self._auth.get_config()

        if not force_refresh:
            with _CACHE_LOCK:
                cached = _read_disk_cache()
            ttl = _ERROR_CACHE_TTL_SECONDS if (cached and cached.get("error")) else _CACHE_TTL_SECONDS
            if (
                cached is not None
                and _matches_catalog_identity(cached, session_summary, cfg)
                and (time.time() - float(cached.get("synced_at") or 0.0)) < ttl
            ):
                from jiuwenswarm.genesis_governance.model_bridge import filter_managed_models

                return {
                    "authenticated": True,
                    "gateway_ready": bool(cached.get("gateway_ready", False)),
                    "tenant_name": str(cached.get("tenant_name") or tenant_name),
                    "models": filter_managed_models(list(cached.get("models") or [])),
                    "quota": cached.get("quota"),
                    "synced_at": cached.get("synced_at"),
                    "error": cached.get("error"),
                }

        result = self._fetch_and_cache(tenant_name=tenant_name)
        raw_models = list(result.get("models") or [])
        if raw_models:
            try:
                from jiuwenswarm.genesis_governance.model_bridge import filter_managed_models

                result = {**result, "models": filter_managed_models(raw_models)}
            except Exception:  # noqa: BLE001
                pass
        return result

    def _fetch_and_cache(self, *, tenant_name: str) -> dict[str, Any]:
        cfg = self._auth.get_config()
        if not cfg.platform_base_url:
            return {
                "authenticated": True,
                "gateway_ready": False,
                "tenant_name": tenant_name,
                "models": [],
                "quota": None,
                "synced_at": time.time(),
                "error": {
                    "code": "PLATFORM_NOT_CONFIGURED",
                    "message": "尚未配置启元平台地址",
                    "hint": "请在服务配置中填写启元平台地址后重试。",
                    "recoverable": True,
                },
            }

        try:
            session = self._auth.get_valid_session()
        except GenesisAuthError as exc:
            return {
                "authenticated": exc.http_status != 401,
                "gateway_ready": False,
                "tenant_name": tenant_name,
                "models": [],
                "quota": None,
                "synced_at": time.time(),
                "error": exc.to_dict(),
            }

        access_token = session.access_token
        tenant_name = session.user.tenant_name
        base = prefer_ipv4_loopback(cfg.platform_base_url.rstrip("/"))
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json",
        }
        from jiuwenswarm.genesis_governance.model_bridge import managed_stream_headers

        managed, governance_headers, governance_error = managed_stream_headers()
        if managed and governance_error:
            return {
                "authenticated": True,
                "gateway_ready": False,
                "tenant_name": tenant_name,
                "models": [],
                "quota": None,
                "synced_at": time.time(),
                "error": _governance_catalog_error(governance_error),
            }
        if governance_headers:
            headers.update(governance_headers)
        timeout = min(cfg.http_timeout_seconds, 8.0)
        models: list[dict[str, Any]] = []
        quota: dict[str, Any] | None = None
        gateway_ready = False
        err_dict: dict[str, Any] | None = None

        try:
            with self._http_factory(timeout) as client:
                models_resp = client.get(f"{base}/api/model-gateway/v1/models", headers=headers)
                if models_resp.status_code == 401:
                    # Attempt a single forced token rotation in case the token expired or was rotated externally.
                    try:
                        refreshed = self._auth.refresh_session(
                            force=True,
                            stale_access_token=access_token,
                            probe_platform=False,
                            expected_identity=session.auth_identity,
                        )
                        if refreshed.access_token and refreshed.access_token != access_token:
                            access_token = refreshed.access_token
                            headers["Authorization"] = f"Bearer {access_token}"
                            models_resp = client.get(f"{base}/api/model-gateway/v1/models", headers=headers)
                    except GenesisAuthError as exc:
                        if exc.http_status != 401:
                            err_dict = exc.to_dict()
                if models_resp.status_code == 200:
                    if hasattr(self._auth, "clear_platform_auth_issue"):
                        self._auth.clear_platform_auth_issue(
                            expected_identity=session.auth_identity,
                            source="models",
                        )
                    payload = models_resp.json()
                    raw_items = payload.get("data") if isinstance(payload, dict) else []
                    if isinstance(raw_items, list):
                        for item in raw_items:
                            if isinstance(item, dict):
                                parsed = GenesisEnterpriseModel.from_dict(item)
                                if parsed is not None:
                                    models.append(parsed.to_dict())
                    gateway_ready = True
                    # Quota fetch is optional and must not break model list display.
                    try:
                        quota_resp = client.get(f"{base}/api/model-gateway/v1/quota", headers=headers)
                        if quota_resp.status_code == 200:
                            q_data = quota_resp.json()
                            if isinstance(q_data, dict):
                                quota = q_data
                    except Exception as exc:
                        logger.debug("Optional quota fetch skipped: %s", exc)
                elif models_resp.status_code == 401:
                    if hasattr(self._auth, "report_platform_auth_issue"):
                        self._auth.report_platform_auth_issue(
                            expected_identity=session.auth_identity,
                            message="企业模型网关令牌未生效或已过期（HTTP 401），请重新登录",
                            source="models",
                        )
                    err_dict = err_dict or {
                        "code": "GATEWAY_UNAUTHORIZED",
                        "message": "企业模型网关令牌未生效或已过期",
                        "hint": "请重新登录启元 AI，并确认认证中心已为客户端授予 genesis-model-gateway 受众与 platform.models.invoke 权限。",
                        "recoverable": True,
                    }
                elif models_resp.status_code == 403:
                    is_wakeup, upstream_code, upstream_detail = _extract_gateway_403_info(models_resp)
                    if is_wakeup:
                        try:
                            already_confirmed_managed = (
                                str(getattr(session, "governance_session_mode", "") or "").strip().lower() == "managed"
                                and not bool(getattr(session, "governance_pending", False))
                                and int(getattr(session, "governance_login_seq", 0) or 0) > 0
                            )
                            gen = str(getattr(session, "login_generation", "") or "")
                            if not already_confirmed_managed and hasattr(self._auth, "update_governance_metadata"):
                                if gen:
                                    self._auth.update_governance_metadata(
                                        gen,
                                        {"governance_session_mode": "verifying", "governance_pending": True},
                                    )
                                else:
                                    self._auth.update_governance_metadata(
                                        "",
                                        {"governance_session_mode": "verifying", "governance_pending": True},
                                        expected_identity=getattr(session, "auth_identity", None),
                                    )
                        except Exception:  # noqa: BLE001
                            pass
                        try:
                            from jiuwenswarm.genesis_governance.remote import notify_agent_session_changed

                            notify_agent_session_changed("wakeup")
                        except Exception:  # noqa: BLE001
                            pass
                        return {
                            "authenticated": True,
                            "gateway_ready": False,
                            "tenant_name": tenant_name,
                            "models": [],
                            "quota": None,
                            "synced_at": time.time(),
                            "error": {
                                "code": "GOVERNANCE_NOT_READY",
                                "message": "受管组织策略同步中，模型目录暂不可用",
                                "hint": "请完成组织告知确认或等待策略同步后点击重试。",
                                "recoverable": True,
                            },
                        }
                    else:
                        default_hint = "请联系组织管理员确认账号与租户状态，或为客户端开通企业模型权限。"
                        if upstream_detail:
                            hint = f"{upstream_detail}（{upstream_code}）" if upstream_code else upstream_detail
                        elif upstream_code:
                            hint = f"{default_hint}（{upstream_code}）"
                        else:
                            hint = default_hint
                        err_dict = {
                            "code": "GATEWAY_FORBIDDEN",
                            "message": "当前账号暂无企业模型访问权限",
                            "hint": hint,
                            "recoverable": True,
                        }
                else:
                    err_dict = {
                        "code": "GATEWAY_ERROR",
                        "message": f"获取企业模型列表失败（HTTP {models_resp.status_code}）",
                        "hint": "请稍后点击刷新重试，或检查启元平台服务日志。",
                        "recoverable": True,
                    }
        except httpx.TimeoutException as exc:
            err_dict = make_auth_timeout_error(cfg.platform_base_url, str(exc)).to_dict()
        except httpx.HTTPError as exc:
            err_dict = make_auth_unreachable_error(cfg.platform_base_url, str(exc)).to_dict()
        except Exception as exc:
            err_dict = {
                "code": "GATEWAY_ERROR",
                "message": "同步企业模型列表时发生异常",
                "hint": "请稍后重试。",
                "detail": str(exc)[:200],
                "recoverable": True,
            }

        now = time.time()
        result = {
            "authenticated": True,
            "gateway_ready": gateway_ready,
            "tenant_name": tenant_name,
            "models": models,
            "quota": quota,
            "synced_at": now,
            "error": err_dict,
        }
        deployment_id, policy_rev, resolved_login_ref = _managed_cache_scope(
            {
                "governance_deployment_id": str(getattr(session, "governance_deployment_id", "") or ""),
                "governance_login_ref": str(getattr(session, "governance_login_ref", "") or ""),
                "user": {"sub": session.user.sub},
            },
        )
        cache_record = {
            **result,
            "user_sub": session.user.sub,
            "tenant_id": session.user.tenant_id,
            "issuer": session.issuer,
            "platform_base_url": cfg.platform_base_url,
            "deployment_id": deployment_id,
            "login_ref": resolved_login_ref,
            "policy_revision": policy_rev,
        }
        with _CACHE_LOCK:
            try:
                _write_disk_cache(cache_record)
            except Exception as exc:
                logger.debug("Failed to write genesis_models_cache.json: %s", exc)
        if gateway_ready and models:
            try:
                from jiuwenswarm.genesis_defaults import schedule_vision_auto_enable

                schedule_vision_auto_enable()
            except Exception:  # noqa: BLE001
                pass
        return result

    def refresh_quota_only(self) -> dict[str, Any]:
        """Lightweight refresh of /api/model-gateway/v1/quota without re-fetching /models."""
        status = self._auth.get_status()
        if not status.get("authenticated"):
            return {"authenticated": False, "quota": None, "error": None}
        cfg = self._auth.get_config()
        if not cfg.platform_base_url:
            return {"authenticated": True, "quota": None, "error": None}

        try:
            session = self._auth.get_valid_session()
        except GenesisAuthError as exc:
            return {
                "authenticated": exc.http_status != 401,
                "quota": None,
                "error": exc.to_dict(),
            }

        access_token = session.access_token
        base = prefer_ipv4_loopback(cfg.platform_base_url.rstrip("/"))
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json",
        }
        from jiuwenswarm.genesis_governance.model_bridge import managed_stream_headers

        managed, governance_headers, governance_error = managed_stream_headers()
        if managed and governance_error:
            return {"authenticated": True, "quota": None, "error": None}
        if governance_headers:
            headers.update(governance_headers)

        timeout = min(cfg.http_timeout_seconds, 6.0)
        quota: dict[str, Any] | None = None
        try:
            with self._http_factory(timeout) as client:
                resp = client.get(f"{base}/api/model-gateway/v1/quota", headers=headers)
                if resp.status_code == 401:
                    try:
                        refreshed = self._auth.refresh_session(
                            force=True,
                            stale_access_token=access_token,
                            probe_platform=False,
                            expected_identity=session.auth_identity,
                        )
                        if refreshed.access_token and refreshed.access_token != access_token:
                            headers["Authorization"] = f"Bearer {refreshed.access_token}"
                            resp = client.get(f"{base}/api/model-gateway/v1/quota", headers=headers)
                    except GenesisAuthError:
                        pass
                if resp.status_code == 200:
                    payload = resp.json()
                    if isinstance(payload, dict):
                        quota = payload
        except Exception as exc:  # noqa: BLE001
            logger.debug("Lightweight quota refresh skipped: %s", exc)

        if quota is not None:
            session_summary = status.get("session") or {}
            with _CACHE_LOCK:
                cached = _read_disk_cache()
                if cached is not None and _matches_catalog_identity(cached, session_summary, cfg):
                    updated = {**cached, "quota": quota}
                    try:
                        _write_disk_cache(updated)
                    except Exception as exc:  # noqa: BLE001
                        logger.debug("Failed to update quota in disk cache: %s", exc)
            return {"authenticated": True, "quota": quota, "error": None}

        # 网络异常时回退返回磁盘缓存中的旧 quota，避免前端闪烁清空
        session_summary = status.get("session") or {}
        with _CACHE_LOCK:
            cached = _read_disk_cache()
            if cached is not None and _matches_catalog_identity(cached, session_summary, cfg):
                return {"authenticated": True, "quota": cached.get("quota"), "error": None}
        return {"authenticated": True, "quota": None, "error": None}

    def _build_runtime_entries(
        self,
        *,
        allow_network: bool = True,
        model_types: frozenset[str] | None = None,
    ) -> list[dict[str, Any]]:
        status = self._auth.get_status(migrate_legacy=allow_network)
        if not status.get("authenticated"):
            return []
        session_summary = status.get("session") or {}
        user_info = session_summary.get("user") or {}
        tenant_name = str(user_info.get("tenant_name") or "")

        catalog: dict[str, Any] | None = None
        if allow_network:
            catalog = self.get_catalog(force_refresh=False)
        else:
            with _CACHE_LOCK:
                cached = _read_disk_cache()
            if cached is not None and _matches_catalog_identity(cached, session_summary, self._auth.get_config()):
                catalog = cached

        if not catalog or not catalog.get("models"):
            return []

        try:
            from jiuwenswarm.genesis_governance.model_bridge import filter_managed_models

            managed_models = filter_managed_models(list(catalog.get("models") or []))
        except Exception:  # noqa: BLE001
            managed_models = list(catalog.get("models") or [])
        proxy_base_url, local_proxy_key = get_local_proxy_config()
        entries: list[dict[str, Any]] = []
        for raw in managed_models:
            if not isinstance(raw, dict):
                continue
            model = GenesisEnterpriseModel.from_dict(raw)
            if model is None:
                continue
            if model_types is not None and model.model_type not in model_types:
                continue
            entries.append(
                build_genesis_model_entry(
                    model,
                    proxy_base_url=proxy_base_url,
                    local_proxy_key=local_proxy_key,
                    tenant_name=tenant_name,
                ),
            )
        return entries

    def list_runtime_entries(self, *, allow_network: bool = True) -> list[dict[str, Any]]:
        """Build read-only WorkPal chat model entries for get_available_models()."""
        return self._build_runtime_entries(allow_network=allow_network, model_types=frozenset({"chat"}))

    def list_multimodal_runtime_entries(self, *, allow_network: bool = True) -> list[dict[str, Any]]:
        """Build read-only WorkPal entries for dedicated vision/image/video Genesis models."""
        return self._build_runtime_entries(
            allow_network=allow_network,
            model_types=frozenset({"vision", "image", "video"}),
        )

    def get_runtime_entry_by_id(
        self,
        model_id: str,
        *,
        allow_network: bool = False,
    ) -> dict[str, Any] | None:
        """Find any Genesis runtime entry (chat/vision/image/video) by stable model_id."""
        target = str(model_id or "").strip()
        if not target:
            return None
        for entry in self._build_runtime_entries(allow_network=allow_network, model_types=None):
            if entry.get("model_id") == target:
                return entry
        return None


_CATALOG_LOCK = threading.Lock()
_DEFAULT_CATALOG: GenesisModelCatalogService | None = None


def get_genesis_model_catalog_service() -> GenesisModelCatalogService:
    """Return process-wide singleton GenesisModelCatalogService."""
    global _DEFAULT_CATALOG
    with _CATALOG_LOCK:
        if _DEFAULT_CATALOG is None:
            _DEFAULT_CATALOG = GenesisModelCatalogService()
        return _DEFAULT_CATALOG


def list_genesis_model_entries(*, allow_network: bool = True) -> list[dict[str, Any]]:
    """Convenience helper for common/config.py and models_handlers.py (chat models only)."""
    try:
        return get_genesis_model_catalog_service().list_runtime_entries(allow_network=allow_network)
    except Exception as exc:
        logger.debug("Skipping Genesis enterprise models: %s", exc)
        return []


def list_genesis_multimodal_entries(*, allow_network: bool = True) -> list[dict[str, Any]]:
    """Convenience helper returning dedicated Genesis vision/image/video model entries."""
    try:
        return get_genesis_model_catalog_service().list_multimodal_runtime_entries(allow_network=allow_network)
    except Exception as exc:
        logger.debug("Skipping Genesis multimodal models: %s", exc)
        return []


def get_genesis_runtime_entry(model_id: str, *, allow_network: bool = False) -> dict[str, Any] | None:
    """Lookup any Genesis runtime model entry across chat/vision/image/video pools."""
    try:
        return get_genesis_model_catalog_service().get_runtime_entry_by_id(model_id, allow_network=allow_network)
    except Exception as exc:
        logger.debug("Skipping Genesis runtime model lookup: %s", exc)
        return None
