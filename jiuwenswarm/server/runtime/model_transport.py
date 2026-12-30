# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Configure model transport independently of the Agent event stream."""

from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import urlparse

from openjiuwen.core.foundation import llm
from openjiuwen.core.foundation.llm import (
    AssistantMessageChunk,
    BaseMessage,
    LLMApiMode,
    LLMAuthMode,
    Model,
    ModelClientConfig,
    ModelRequestConfig,
    ProviderType,
)
from openjiuwen.core.foundation.llm.utils.endpoint_profiles import normalize_model_client_config


class _NonStreamingTransportModel(Model):
    """Publish a completed model response through the ordinary chunk interface."""

    async def stream(
        self,
        messages: str | list[BaseMessage] | list[dict],
        **kwargs: Any,
    ) -> AsyncIterator[AssistantMessageChunk]:
        kwargs.pop("stream", None)
        kwargs.pop("stream_options", None)
        response = await self.invoke(messages, **kwargs)
        yield AssistantMessageChunk.model_validate(response, from_attributes=True)


def _is_trusted_local_model_proxy(api_base: str) -> bool:
    """Return True only when api_base targets the local loopback Genesis model proxy."""
    if not api_base:
        return False
    try:
        from jiuwenswarm.genesis_models.proxy_state import get_local_proxy_config

        expected_base, _ = get_local_proxy_config()
    except Exception:  # noqa: BLE001
        return False
    if not expected_base:
        return False
    target = urlparse(api_base.strip())
    expected = urlparse(expected_base.strip())
    if target.scheme not in ("http", "https") or target.scheme != expected.scheme:
        return False
    host = (target.hostname or "").lower()
    if host not in ("127.0.0.1", "localhost", "::1"):
        return False
    if target.port != expected.port:
        return False
    return target.path.rstrip("/") == expected.path.rstrip("/")


def _prepare_governed_call_kwargs(
    model_client_config: ModelClientConfig | None,
    model_config: ModelRequestConfig | None,
    kwargs: dict[str, Any],
) -> dict[str, Any]:
    """Validate managed model access and attach a fresh single-use handle via per-request custom_headers.

    Reuses the existing Model / httpx client pool instead of reconstructing an SDK client per call.
    """
    from jiuwenswarm.genesis_governance.config import is_governance_active

    if not is_governance_active():
        return kwargs

    existing_req_headers = kwargs.get("custom_headers")
    if isinstance(existing_req_headers, dict) and any(
        str(k).lower() == "x-workpal-local-call" and str(v or "").strip()
        for k, v in existing_req_headers.items()
    ):
        return kwargs

    api_base = str(getattr(model_client_config, "api_base", "") or "")
    if not _is_trusted_local_model_proxy(api_base):
        from jiuwenswarm.genesis_governance.model_bridge import policy_allows_personal_pool

        if policy_allows_personal_pool() is True:
            return kwargs
        raise RuntimeError("GOVERNANCE_LOCAL_MODEL_BLOCKED")

    from jiuwenswarm.genesis_governance.context import current_task_context
    from jiuwenswarm.genesis_governance.model_bridge import HEADER_LOCAL_CALL, issue_per_call_handle

    ctx = current_task_context()
    if ctx is None or not ctx.task_ref:
        raise RuntimeError("GOVERNANCE_MODEL_CONTEXT_MISSING")

    resolved_model = str(
        kwargs.get("model")
        or getattr(model_config, "model_name", "")
        or getattr(model_client_config, "model_name", "")
        or ""
    )
    handle = issue_per_call_handle(target_model=resolved_model, purpose="chat")
    if not handle:
        raise RuntimeError("GOVERNANCE_MODEL_DENIED")

    updated_kwargs = dict(kwargs)
    merged_headers = dict(existing_req_headers) if isinstance(existing_req_headers, dict) else {}
    merged_headers[HEADER_LOCAL_CALL] = handle
    updated_kwargs["custom_headers"] = merged_headers
    return updated_kwargs


def install_governed_model_headers() -> None:
    """Idempotently hook openjiuwen Model.invoke/stream so direct callers (e.g. JiuwenMate) inject per-call handles."""
    if getattr(llm.Model.invoke, "_genesis_governance_headers_installed", False):
        return
    orig_invoke = llm.Model.invoke
    orig_stream = llm.Model.stream

    def _effective_client_config(model_obj: Model) -> ModelClientConfig | None:
        cfg = getattr(model_obj, "model_client_config", None)
        if cfg is not None:
            return cfg
        client = getattr(model_obj, "_client", None)
        return getattr(client, "model_client_config", None)

    async def _governed_invoke(self: Model, messages: Any, **kwargs: Any) -> Any:
        call_kwargs = _prepare_governed_call_kwargs(
            _effective_client_config(self),
            getattr(self, "model_config", None),
            kwargs,
        )
        return await orig_invoke(self, messages, **call_kwargs)

    async def _governed_stream(self: Model, messages: Any, **kwargs: Any) -> AsyncIterator[AssistantMessageChunk]:
        call_kwargs = _prepare_governed_call_kwargs(
            _effective_client_config(self),
            getattr(self, "model_config", None),
            kwargs,
        )
        async for chunk in orig_stream(self, messages, **call_kwargs):
            yield chunk

    _governed_invoke._genesis_governance_headers_installed = True  # type: ignore[attr-defined]
    _governed_stream._genesis_governance_headers_installed = True  # type: ignore[attr-defined]
    llm.Model.invoke = _governed_invoke  # type: ignore[method-assign]
    llm.Model.stream = _governed_stream  # type: ignore[method-assign]


class _GovernedPerCallProxyModel(Model):
    """Mints a fresh single-use X-WorkPal-Local-Call handle per call while reusing the pooled HTTP client."""

    def __init__(
        self,
        *,
        model_config: ModelRequestConfig,
        model_client_config: ModelClientConfig,
        non_streaming: bool = False,
    ) -> None:
        super().__init__(model_config=model_config, model_client_config=model_client_config)
        self._non_streaming = non_streaming

    async def invoke(
        self,
        messages: str | list[BaseMessage] | list[dict],
        **kwargs: Any,
    ) -> Any:
        call_kwargs = _prepare_governed_call_kwargs(self.model_client_config, self.model_config, kwargs)
        return await super().invoke(messages, **call_kwargs)

    async def stream(
        self,
        messages: str | list[BaseMessage] | list[dict],
        **kwargs: Any,
    ) -> AsyncIterator[AssistantMessageChunk]:
        call_kwargs = _prepare_governed_call_kwargs(self.model_client_config, self.model_config, kwargs)
        if self._non_streaming:
            call_kwargs.pop("stream", None)
            call_kwargs.pop("stream_options", None)
            response = await super().invoke(messages, **call_kwargs)
            yield AssistantMessageChunk.model_validate(response, from_attributes=True)
            return
        async for chunk in super().stream(messages, **call_kwargs):
            yield chunk


def build_runtime_model(
    model_config: ModelRequestConfig, model_client_config: ModelClientConfig,
) -> Model:
    """Apply the configured transport mode to a directly selected model."""
    provider_streaming = getattr(model_client_config, "provider_streaming", True)
    non_streaming = False
    if provider_streaming is False:
        normalized = normalize_model_client_config(model_client_config)
        if (
            normalized.client_provider != ProviderType.OpenAI
            or normalized.api_mode not in (None, LLMApiMode.ChatCompletions)
            or normalized.auth_mode == LLMAuthMode.OpenAIAccountOAuth
        ):
            raise ValueError("provider_streaming: false requires an OpenAI-compatible Chat Completions endpoint")
        request_config = model_config.model_copy()
        if request_config.model_extra is not None:
            request_config.model_extra.pop("stream", None)
            request_config.model_extra.pop("stream_options", None)
        model_config = request_config
        non_streaming = True
    elif provider_streaming is not True:
        raise ValueError("model_client_config.provider_streaming must be a boolean")

    try:
        from jiuwenswarm.genesis_governance.config import is_governance_active

        if is_governance_active():
            return _GovernedPerCallProxyModel(
                model_config=model_config,
                model_client_config=model_client_config,
                non_streaming=non_streaming,
            )
    except Exception:  # noqa: BLE001
        pass

    if non_streaming:
        return _NonStreamingTransportModel(model_config=model_config, model_client_config=model_client_config)
    return llm.Model(model_config=model_config, model_client_config=model_client_config)
