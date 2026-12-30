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


class _GovernedPerCallProxyModel(Model):
    """Mints a fresh single-use X-WorkPal-Local-Call handle per model call without polluting shared caches."""

    def __init__(
        self,
        *,
        model_config: ModelRequestConfig,
        model_client_config: ModelClientConfig,
        non_streaming: bool = False,
    ) -> None:
        super().__init__(model_config=model_config, model_client_config=model_client_config)
        self._non_streaming = non_streaming

    def _build_per_call_delegate(self, target_model: str = "") -> Model:
        from jiuwenswarm.genesis_governance.config import is_governance_active

        if not is_governance_active():
            if self._non_streaming:
                return _NonStreamingTransportModel(
                    model_config=self.model_config,
                    model_client_config=self.model_client_config,
                )
            return llm.Model(model_config=self.model_config, model_client_config=self.model_client_config)

        api_base = str(getattr(self.model_client_config, "api_base", "") or "")
        if not _is_trusted_local_model_proxy(api_base):
            from jiuwenswarm.genesis_governance.model_bridge import policy_allows_personal_pool

            if policy_allows_personal_pool() is True:
                if self._non_streaming:
                    return _NonStreamingTransportModel(
                        model_config=self.model_config,
                        model_client_config=self.model_client_config,
                    )
                return llm.Model(model_config=self.model_config, model_client_config=self.model_client_config)
            raise RuntimeError("GOVERNANCE_LOCAL_MODEL_BLOCKED")

        from jiuwenswarm.genesis_governance.context import current_task_context
        from jiuwenswarm.genesis_governance.model_bridge import HEADER_LOCAL_CALL, issue_per_call_handle

        ctx = current_task_context()
        if ctx is None or not ctx.task_ref:
            raise RuntimeError("GOVERNANCE_MODEL_CONTEXT_MISSING")

        resolved_model = str(target_model or getattr(self.model_config, "model_name", "") or "")
        handle = issue_per_call_handle(target_model=resolved_model, purpose="chat")
        if not handle:
            raise RuntimeError("GOVERNANCE_MODEL_DENIED")

        existing_headers = dict(getattr(self.model_client_config, "custom_headers", None) or {})
        existing_headers[HEADER_LOCAL_CALL] = handle
        per_call_client_cfg = self.model_client_config.model_copy(
            update={"custom_headers": existing_headers},
        )
        if self._non_streaming:
            return _NonStreamingTransportModel(
                model_config=self.model_config,
                model_client_config=per_call_client_cfg,
            )
        return llm.Model(model_config=self.model_config, model_client_config=per_call_client_cfg)

    async def invoke(
        self,
        messages: str | list[BaseMessage] | list[dict],
        **kwargs: Any,
    ) -> Any:
        delegate = self._build_per_call_delegate(str(kwargs.get("model") or ""))
        return await delegate.invoke(messages, **kwargs)

    async def stream(
        self,
        messages: str | list[BaseMessage] | list[dict],
        **kwargs: Any,
    ) -> AsyncIterator[AssistantMessageChunk]:
        delegate = self._build_per_call_delegate(str(kwargs.get("model") or ""))
        async for chunk in delegate.stream(messages, **kwargs):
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
