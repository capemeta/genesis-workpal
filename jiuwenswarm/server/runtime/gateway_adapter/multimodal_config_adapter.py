# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Personal-settings multimodal RPCs, executed by the owning Runtime Worker."""

from copy import deepcopy
import asyncio
import inspect
import logging

from jiuwenswarm.common.config import get_config
from jiuwenswarm.common.context_window import parse_positive_int
from jiuwenswarm.common.model_catalog import ModelCatalog
from jiuwenswarm.common.model_errors import ModelSelectionError
from jiuwenswarm.common.multimodal_models import MultimodalError
from jiuwenswarm.common.multimodal_store import MultimodalStore
from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponse
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.runtime.gateway_adapter.base import GatewayAdapter

logger = logging.getLogger(__name__)


def _hydrate_source_model_connection(params: dict) -> dict:
    """Resolve an existing chat/Genesis model reference into multimodal connection fields."""
    model = params.get("model")
    if not isinstance(model, dict):
        return params
    source_model_id = str(model.get("source_model_id") or "").strip()
    if not source_model_id:
        return params
    if model.get("purpose") != "understanding":
        raise MultimodalError("MM_VALIDATION_FAILED", {"field_errors": [{"field": "purpose", "key": "invalid"}]})
    try:
        hit = ModelCatalog().get_model(source_model_id)
    except ModelSelectionError as exc:
        raise MultimodalError("MM_VALIDATION_FAILED", {"field_errors": [{"field": "model", "key": "invalid"}]}) from exc
    entry = hit.get("entry") if isinstance(hit, dict) else None
    if not isinstance(entry, dict):
        raise MultimodalError("MM_VALIDATION_FAILED", {"field_errors": [{"field": "model", "key": "invalid"}]})
    mcc = entry.get("model_client_config") or {}
    mco = entry.get("model_config_obj") or {}
    api_base = str(mcc.get("api_base") or "").strip()
    api_key = str(mcc.get("api_key") or "").strip()
    model_name = str(mcc.get("model_name") or "").strip()
    vendor_key = str(mcc.get("vendor_key") or entry.get("vendor_key") or "").strip()
    if hit.get("source") == "genesis-platform" or source_model_id.startswith("genesis_"):
        vendor_key = "genesis-platform"
    provider = str(mcc.get("client_provider") or "OpenAI").strip() or "OpenAI"
    if hit.get("source") == "genesis-platform" or vendor_key == "genesis-platform":
        genesis_meta = entry.get("genesis_meta") if isinstance(entry.get("genesis_meta"), dict) else {}
        provider_name = str(genesis_meta.get("provider_name") or "").strip()
        provider = f"启元AI · {provider_name}" if provider_name else "启元AI"
    context_window = parse_positive_int(mco.get("context_window")) or 262144
    hydrated = deepcopy(params)
    hydrated_model = hydrated["model"]
    hydrated_model.pop("source_model_id", None)
    hydrated_model["connection"] = {
        "provider": provider,
        "protocol": "openai",
        "api_base": api_base,
        "api_key": api_key,
        "model_name": model_name,
        "endpoint_profile": str(mcc.get("endpoint_profile") or "").strip(),
        "vendor_key": vendor_key,
        "plan": str(mcc.get("plan") or entry.get("plan") or "").strip(),
        "context_window_tokens": context_window,
    }
    return hydrated


class MultimodalConfigAdapter(GatewayAdapter):
    methods = frozenset({
        ReqMethod.MULTIMODAL_MODELS_LIST.value, ReqMethod.MULTIMODAL_MODELS_GET.value,
        ReqMethod.MULTIMODAL_MODELS_UPSERT.value, ReqMethod.MULTIMODAL_MODELS_DELETE.value,
        ReqMethod.MULTIMODAL_TOOLS_UPDATE.value, ReqMethod.MULTIMODAL_CONFIG_APPLY.value,
    })

    def __init__(self, on_config_saved=None) -> None:
        self._store = MultimodalStore()
        self._on_config_saved = on_config_saved
        self._save_lock = asyncio.Lock()

    async def handle(self, request: AgentRequest) -> AgentResponse:
        params = request.params or {}
        operation = request.req_method.value.removeprefix("multimodal.")
        try:
            if operation == "models.list":
                payload = self._store.read()
            elif operation == "models.get":
                model_id = params.get("model_id")
                if not isinstance(model_id, str) or not model_id:
                    raise MultimodalError("MM_VALIDATION_FAILED")
                payload = self._store.read(model_id)
            else:
                async with self._save_lock:
                    effective_params = _hydrate_source_model_connection(params) if operation == "models.upsert" else params
                    # Match ConfigAdapter: finish the small synchronous file
                    # transaction before yielding to another config request.
                    payload, updates = self._store.mutate(operation, effective_params)
                    applied = False
                    if self._on_config_saved is not None:
                        try:
                            callback = self._on_config_saved(
                                list(updates), env_updates=updates, config_payload=get_config(),
                                reload_options={"reload_scopes": ["multimodal"]},
                            )
                            applied = bool(await callback) if inspect.isawaitable(callback) else bool(callback)
                        except Exception:
                            logger.warning("Multimodal reload failed after save")
                    payload["applied_without_restart"] = applied
            return AgentResponse(request_id=request.request_id, channel_id=request.channel_id,
                                 ok=True, payload=payload, metadata=request.metadata)
        except MultimodalError as exc:
            return AgentResponse(request_id=request.request_id, channel_id=request.channel_id,
                                 ok=False, payload=exc.payload, metadata=request.metadata)
        except OSError:
            code = "MM_STORAGE_FAILED"
            return AgentResponse(request_id=request.request_id, channel_id=request.channel_id, ok=False,
                                 payload=MultimodalError(code).payload, metadata=request.metadata)
