"""Transparent local OpenAI-compatible proxy for Genesis Platform model gateway."""

from __future__ import annotations

import json
import logging
from typing import Any, Callable

import httpx

from jiuwenswarm.genesis_auth.config import prefer_ipv4_loopback
from jiuwenswarm.genesis_auth.errors import GenesisAuthError
from jiuwenswarm.genesis_auth.oidc import GenesisAuthService, get_genesis_auth_service
from jiuwenswarm.genesis_auth.store import AuthSessionIdentity
from jiuwenswarm.genesis_models.proxy_state import verify_local_proxy_key

logger = logging.getLogger(__name__)

_ALLOWED_TOP_LEVEL_KEYS = {
    "model",
    "messages",
    "stream",
    "stream_options",
    "max_tokens",
    "max_completion_tokens",
    "temperature",
    "top_p",
    "frequency_penalty",
    "presence_penalty",
    "stop",
    "n",
    "tools",
    "tool_choice",
    "parallel_tool_calls",
}
_ALLOWED_MESSAGE_KEYS = {"role", "content", "name", "tool_calls", "tool_call_id"}

HttpClientFactory = Callable[[float], httpx.Client]


def _default_http_client(timeout: float) -> httpx.Client:
    return httpx.Client(timeout=timeout, follow_redirects=False)


def _normalize_content(content: Any) -> str | list[dict[str, Any]] | None:
    if content is None or isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[dict[str, Any]] = []
        for item in content:
            if isinstance(item, dict):
                part_type = item.get("type")
                if part_type == "text" and isinstance(item.get("text"), str):
                    parts.append({"type": "text", "text": item["text"]})
                elif part_type == "image_url":
                    raw_img = item.get("image_url")
                    if isinstance(raw_img, dict) and isinstance(raw_img.get("url"), str) and raw_img["url"].strip():
                        img_payload: dict[str, Any] = {"url": raw_img["url"]}
                        if isinstance(raw_img.get("detail"), str) and raw_img["detail"].strip():
                            img_payload["detail"] = raw_img["detail"].strip()
                        parts.append({"type": "image_url", "image_url": img_payload})
                    elif isinstance(raw_img, str) and raw_img.strip():
                        parts.append({"type": "image_url", "image_url": {"url": raw_img.strip()}})
                elif part_type == "input_audio" and isinstance(item.get("input_audio"), dict):
                    raw_audio = item["input_audio"]
                    if isinstance(raw_audio.get("data"), str) and raw_audio["data"].strip():
                        audio_payload: dict[str, Any] = {"data": raw_audio["data"]}
                        if isinstance(raw_audio.get("format"), str) and raw_audio["format"].strip():
                            audio_payload["format"] = raw_audio["format"].strip()
                        parts.append({"type": "input_audio", "input_audio": audio_payload})
                elif part_type == "video_url":
                    raw_video = item.get("video_url")
                    if isinstance(raw_video, dict) and isinstance(raw_video.get("url"), str) and raw_video["url"].strip():
                        parts.append({"type": "video_url", "video_url": {"url": raw_video["url"].strip()}})
                    elif isinstance(raw_video, str) and raw_video.strip():
                        parts.append({"type": "video_url", "video_url": {"url": raw_video.strip()}})
            elif isinstance(item, str):
                parts.append({"type": "text", "text": item})
        if parts:
            return parts
        return ""
    return str(content)


def _sanitize_tool_calls(raw_calls: Any) -> list[dict[str, Any]] | None:
    if not isinstance(raw_calls, list) or not raw_calls:
        return None
    cleaned: list[dict[str, Any]] = []
    for item in raw_calls:
        if not isinstance(item, dict):
            continue
        fn = item.get("function")
        if not isinstance(fn, dict):
            continue
        call_id = str(item.get("id") or "").strip()
        fn_name = str(fn.get("name") or "").strip()
        if not call_id or not fn_name:
            continue
        args = fn.get("arguments")
        args_str = args if isinstance(args, str) else json.dumps(args or {}, ensure_ascii=False)
        cleaned.append(
            {
                "id": call_id,
                "type": "function",
                "function": {"name": fn_name, "arguments": args_str},
            },
        )
    return cleaned or None


def _sanitize_tools(raw_tools: Any) -> list[dict[str, Any]] | None:
    if not isinstance(raw_tools, list) or not raw_tools:
        return None
    cleaned: list[dict[str, Any]] = []
    for item in raw_tools:
        if not isinstance(item, dict) or item.get("type") != "function":
            continue
        fn = item.get("function")
        if not isinstance(fn, dict) or not isinstance(fn.get("name"), str):
            continue
        fn_clean: dict[str, Any] = {"name": fn["name"]}
        if isinstance(fn.get("description"), str):
            fn_clean["description"] = fn["description"]
        if isinstance(fn.get("parameters"), dict):
            fn_clean["parameters"] = fn["parameters"]
        if isinstance(fn.get("strict"), bool):
            fn_clean["strict"] = fn["strict"]
        cleaned.append({"type": "function", "function": fn_clean})
    return cleaned or None


def sanitize_gateway_chat_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Filter OpenAI chat payload to strictly match Platform's extra='forbid' schema."""
    out: dict[str, Any] = {}
    for key in _ALLOWED_TOP_LEVEL_KEYS:
        if key in payload and payload[key] is not None:
            out[key] = payload[key]

    # Gateway requires system/developer messages only at index 0; fold any extra system messages into index 0.
    raw_messages = out.get("messages")
    if isinstance(raw_messages, list):
        system_texts: list[str] = []
        non_system: list[dict[str, Any]] = []
        for msg in raw_messages:
            if not isinstance(msg, dict):
                continue
            role = str(msg.get("role") or "")
            cleaned_msg: dict[str, Any] = {}
            for mkey in _ALLOWED_MESSAGE_KEYS:
                if mkey in msg and msg[mkey] is not None:
                    cleaned_msg[mkey] = msg[mkey]
            cleaned_msg["role"] = role
            if "content" in cleaned_msg:
                cleaned_msg["content"] = _normalize_content(cleaned_msg["content"])
            if "tool_calls" in cleaned_msg:
                sanitized_calls = _sanitize_tool_calls(cleaned_msg["tool_calls"])
                if sanitized_calls:
                    cleaned_msg["tool_calls"] = sanitized_calls
                else:
                    cleaned_msg.pop("tool_calls", None)
            if role in {"system", "developer"}:
                content = cleaned_msg.get("content")
                if isinstance(content, str) and content.strip():
                    system_texts.append(content)
                elif isinstance(content, list):
                    joined = "\n".join(part.get("text", "") for part in content if isinstance(part, dict))
                    if joined.strip():
                        system_texts.append(joined)
            else:
                if cleaned_msg.get("content") is None and not cleaned_msg.get("tool_calls"):
                    cleaned_msg["content"] = ""
                non_system.append(cleaned_msg)

        final_messages: list[dict[str, Any]] = []
        if system_texts:
            final_messages.append({"role": "system", "content": "\n\n".join(system_texts)})
        final_messages.extend(non_system)
        out["messages"] = final_messages

    # Gateway allows only one of max_tokens or max_completion_tokens.
    if "max_tokens" in out and "max_completion_tokens" in out:
        out.pop("max_tokens", None)

    # Gateway forbids stream_options unless stream=True.
    if not out.get("stream"):
        out.pop("stream_options", None)
    elif isinstance(out.get("stream_options"), dict):
        out["stream_options"] = {"include_usage": bool(out["stream_options"].get("include_usage", False))}

    # Sanitize tools and strip tool_choice/parallel_tool_calls if tools are absent.
    if "tools" in out:
        sanitized_tools = _sanitize_tools(out["tools"])
        if sanitized_tools:
            out["tools"] = sanitized_tools
        else:
            out.pop("tools", None)
    if not out.get("tools"):
        out.pop("parallel_tool_calls", None)
        if out.get("tool_choice") not in (None, "none"):
            out.pop("tool_choice", None)
    elif isinstance(out.get("tool_choice"), dict):
        tc = out["tool_choice"]
        fn = tc.get("function") if isinstance(tc.get("function"), dict) else None
        fn_name = str(fn.get("name") or "").strip() if fn else ""
        if tc.get("type") == "function" and fn_name:
            out["tool_choice"] = {"type": "function", "function": {"name": fn_name}}
        else:
            out.pop("tool_choice", None)

    # Gateway requires n == 1.
    if "n" in out and out["n"] != 1:
        out["n"] = 1

    return out


def _openai_error_payload(code: str, message: str, err_type: str = "api_error") -> dict[str, Any]:
    return {"error": {"message": message, "type": err_type, "param": None, "code": code}}


def _write_sse_error(handler: Any, code: str, message: str, err_type: str = "api_error") -> None:
    payload = json.dumps(_openai_error_payload(code, message, err_type), ensure_ascii=False).encode("utf-8")
    try:
        handler.wfile.write(b"data: " + payload + b"\n\n")
        handler.wfile.flush()
    except OSError:
        pass


def _write_json(handler: Any, status: int, payload: dict[str, Any]) -> None:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Content-Length", str(len(data)))
    handler.end_headers()
    if getattr(handler, "command", "POST") != "HEAD":
        handler.wfile.write(data)


class GenesisModelProxy:
    """Loopback HTTP proxy forwarding OpenAI chat requests to Genesis Platform."""

    def __init__(
        self,
        auth_service: GenesisAuthService | None = None,
        http_client_factory: HttpClientFactory | None = None,
    ) -> None:
        self._auth = auth_service if auth_service is not None else get_genesis_auth_service()
        self._http_factory = http_client_factory if http_client_factory is not None else _default_http_client

    def _authorize_local_caller(self, handler: Any) -> bool:
        auth_header = str(handler.headers.get("Authorization") or "")
        scheme, _, token = auth_header.partition(" ")
        if scheme.lower() != "bearer":
            return False
        return verify_local_proxy_key(token.strip())

    def _try_rotate_after_401(
        self,
        failed_token: str,
        expected_identity: AuthSessionIdentity,
    ) -> str | None:
        """Force-refresh once after an upstream 401 and return the new token if rotated."""
        try:
            refreshed = self._auth.refresh_session(
                force=True,
                stale_access_token=failed_token,
                probe_platform=False,
                expected_identity=expected_identity,
            )
        except GenesisAuthError as exc:
            if exc.http_status != 401:
                raise
            return None
        if refreshed.access_token and refreshed.access_token != failed_token:
            return refreshed.access_token
        return None

    def _maybe_wakeup_governance(self, resp: httpx.Response, session: Any) -> None:
        """Wake up Track A governance when Platform indicates tenant governance is now active."""
        if resp.status_code != 403:
            return
        from jiuwenswarm.genesis_models.catalog import _extract_gateway_403_info

        is_wakeup, _, _ = _extract_gateway_403_info(resp)
        if not is_wakeup:
            return
        try:
            gen = str(getattr(session, "login_generation", "") or "")
            if hasattr(self._auth, "update_governance_metadata"):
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

    def handle_models_list(self, handler: Any) -> None:
        if not self._authorize_local_caller(handler):
            _write_json(handler, 401, _openai_error_payload("unauthorized", "本机代理凭证无效", "authentication_error"))
            return
        cfg = self._auth.get_config()
        try:
            session = self._auth.get_valid_session()
        except GenesisAuthError as exc:
            self._write_auth_error(handler, exc)
            return

        access_token = session.access_token
        url = prefer_ipv4_loopback(f"{cfg.platform_base_url.rstrip('/')}/api/model-gateway/v1/models")
        model_headers = {"Authorization": f"Bearer {access_token}", "Accept": "application/json"}
        from jiuwenswarm.genesis_governance.model_bridge import managed_stream_headers

        managed, governance_headers, governance_error = managed_stream_headers()
        if managed and governance_error:
            _write_json(
                handler,
                403,
                _openai_error_payload("governance_denied", "受管策略未就绪，无法获取模型目录", "permission_error"),
            )
            return
        model_headers.update(governance_headers)
        try:
            with self._http_factory(min(cfg.http_timeout_seconds, 15.0)) as client:
                resp = client.get(url, headers=model_headers)
                if resp.status_code == 401:
                    new_token = self._try_rotate_after_401(access_token, session.auth_identity)
                    if new_token:
                        model_headers["Authorization"] = f"Bearer {new_token}"
                        resp = client.get(url, headers=model_headers)
            self._maybe_wakeup_governance(resp, session)
            body = resp.content
            handler.send_response(resp.status_code)
            handler.send_header("Content-Type", resp.headers.get("content-type", "application/json; charset=utf-8"))
            handler.send_header("Cache-Control", "no-store")
            handler.send_header("Content-Length", str(len(body)))
            handler.end_headers()
            handler.wfile.write(body)
        except GenesisAuthError as exc:
            self._write_auth_error(handler, exc)
        except httpx.TimeoutException:
            _write_json(handler, 504, _openai_error_payload("upstream_timeout", "连接启元模型网关超时"))
        except httpx.HTTPError:
            _write_json(handler, 503, _openai_error_payload("service_unavailable", "暂无法连接启元模型网关"))

    def handle_chat_completions(self, handler: Any, raw_body: bytes) -> None:
        if not self._authorize_local_caller(handler):
            _write_json(handler, 401, _openai_error_payload("unauthorized", "本机代理凭证无效", "authentication_error"))
            return

        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except Exception:
            _write_json(handler, 400, _openai_error_payload("invalid_request", "请求体不是有效 JSON", "invalid_request_error"))
            return
        if not isinstance(payload, dict):
            _write_json(handler, 400, _openai_error_payload("invalid_request", "请求体必须为 JSON 对象", "invalid_request_error"))
            return

        cfg = self._auth.get_config()
        if not cfg.platform_base_url:
            _write_json(handler, 503, _openai_error_payload("service_unavailable", "尚未配置启元平台地址"))
            return

        try:
            session = self._auth.get_valid_session()
        except GenesisAuthError as exc:
            self._write_auth_error(handler, exc)
            return

        access_token = session.access_token
        sanitized = sanitize_gateway_chat_payload(payload)
        is_stream = bool(sanitized.get("stream", False))
        url = prefer_ipv4_loopback(f"{cfg.platform_base_url.rstrip('/')}/api/model-gateway/v1/chat/completions")
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream" if is_stream else "application/json",
        }
        from jiuwenswarm.genesis_governance.model_bridge import (
            HEADER_APP,
            HEADER_LOCAL_CALL,
            HEADER_STREAM,
            HEADER_SURFACE,
            HEADER_TASK,
            claim_task_headers,
        )

        # Always drop any caller-supplied governance headers; only the local authority issues them.
        headers.pop(HEADER_STREAM, None)
        headers.pop(HEADER_TASK, None)
        headers.pop(HEADER_SURFACE, None)
        headers.pop(HEADER_APP, None)
        headers.pop(HEADER_LOCAL_CALL, None)

        local_call_handle = str(handler.headers.get(HEADER_LOCAL_CALL) or "").strip()
        target_model = str(sanitized.get("model") or "").strip()
        managed, governance_headers, governance_error = claim_task_headers(
            local_call_handle,
            target_model=target_model,
            purpose="chat",
            expected_login_ref=str(getattr(session, "governance_login_ref", "") or ""),
            expected_generation=str(getattr(session, "login_generation", "") or ""),
        )
        if managed and governance_error:
            _write_json(
                handler,
                403,
                _openai_error_payload("governance_denied", "受管任务当前无模型调用资格", "permission_error"),
            )
            return
        if governance_headers:
            headers.update(governance_headers)

        headers_sent = False
        try:
            if not is_stream:
                with self._http_factory(120.0) as client:
                    resp = client.post(url, json=sanitized, headers=headers)
                    if resp.status_code == 401:
                        new_token = self._try_rotate_after_401(access_token, session.auth_identity)
                        if new_token:
                            access_token = new_token
                            headers["Authorization"] = f"Bearer {access_token}"
                            resp = client.post(url, json=sanitized, headers=headers)
                self._maybe_wakeup_governance(resp, session)
                body = resp.content
                handler.send_response(resp.status_code)
                handler.send_header("Content-Type", resp.headers.get("content-type", "application/json; charset=utf-8"))
                handler.send_header("Cache-Control", "no-store")
                handler.send_header("Content-Length", str(len(body)))
                handler.end_headers()
                headers_sent = True
                handler.wfile.write(body)
                return

            # Stream SSE chunks directly to the local OpenAI client, with a single transparent
            # retry on HTTP 401 before the first response frame is sent.
            with self._http_factory(300.0) as client:
                for attempt in range(2):
                    with client.stream("POST", url, json=sanitized, headers=headers) as resp:
                        if resp.status_code == 401 and attempt == 0:
                            resp.read()
                            new_token = self._try_rotate_after_401(access_token, session.auth_identity)
                            if new_token:
                                access_token = new_token
                                headers["Authorization"] = f"Bearer {access_token}"
                                continue
                        if resp.status_code != 200:
                            err_body = resp.read()
                            self._maybe_wakeup_governance(resp, session)
                            handler.send_response(resp.status_code)
                            handler.send_header(
                                "Content-Type",
                                resp.headers.get("content-type", "application/json; charset=utf-8"),
                            )
                            handler.send_header("Cache-Control", "no-store")
                            handler.send_header("Content-Length", str(len(err_body)))
                            handler.end_headers()
                            headers_sent = True
                            handler.wfile.write(err_body)
                            return

                        handler.send_response(200)
                        handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
                        handler.send_header("Cache-Control", "no-store")
                        handler.send_header("Connection", "close")
                        handler.send_header("X-Accel-Buffering", "no")
                        handler.end_headers()
                        handler.close_connection = True
                        headers_sent = True
                        for chunk in resp.iter_bytes():
                            if chunk:
                                handler.wfile.write(chunk)
                                handler.wfile.flush()
                        return
        except GenesisAuthError as exc:
            self._write_auth_error(handler, exc)
        except httpx.TimeoutException:
            try:
                from jiuwenswarm.genesis_governance.service import get_governance_service

                get_governance_service().record_health_error("model_proxy", "GATEWAY_UNAVAILABLE")
            except Exception:  # noqa: BLE001
                pass
            if headers_sent:
                _write_sse_error(handler, "upstream_timeout", "启元模型网关响应超时")
            else:
                _write_json(handler, 504, _openai_error_payload("upstream_timeout", "启元模型网关响应超时"))
        except httpx.HTTPError:
            try:
                from jiuwenswarm.genesis_governance.service import get_governance_service

                get_governance_service().record_health_error("model_proxy", "GATEWAY_UNAVAILABLE")
            except Exception:  # noqa: BLE001
                pass
            if headers_sent:
                _write_sse_error(handler, "service_unavailable", "与启元模型网关连接中断")
            else:
                _write_json(handler, 503, _openai_error_payload("service_unavailable", "暂无法连接启元模型网关"))
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            logger.debug("Local client closed SSE stream early")
        except Exception as exc:
            logger.warning("Unexpected error in GenesisModelProxy: %s", type(exc).__name__)
            if headers_sent:
                _write_sse_error(handler, "upstream_error", "企业模型代理转发中断")
            else:
                _write_json(handler, 502, _openai_error_payload("upstream_error", "企业模型代理转发失败"))

    def handle_media_post(
        self,
        handler: Any,
        raw_body: bytes,
        *,
        upstream_subpath: str,
        purpose: str,
        timeout: float,
        allow_401_retry: bool = True,
    ) -> None:
        """Forward POST /images/generations or POST /videos to Genesis Platform."""
        if not self._authorize_local_caller(handler):
            _write_json(handler, 401, _openai_error_payload("unauthorized", "本机代理凭证无效", "authentication_error"))
            return
        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except Exception:
            _write_json(handler, 400, _openai_error_payload("invalid_request", "请求体不是有效 JSON", "invalid_request_error"))
            return
        if not isinstance(payload, dict):
            _write_json(handler, 400, _openai_error_payload("invalid_request", "请求体必须为 JSON 对象", "invalid_request_error"))
            return

        cfg = self._auth.get_config()
        if not cfg.platform_base_url:
            _write_json(handler, 503, _openai_error_payload("service_unavailable", "尚未配置启元平台地址"))
            return
        try:
            session = self._auth.get_valid_session()
        except GenesisAuthError as exc:
            self._write_auth_error(handler, exc)
            return

        access_token = session.access_token
        url = prefer_ipv4_loopback(f"{cfg.platform_base_url.rstrip('/')}/api/model-gateway/v1{upstream_subpath}")
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        from jiuwenswarm.genesis_governance.model_bridge import (
            HEADER_APP,
            HEADER_LOCAL_CALL,
            HEADER_STREAM,
            HEADER_SURFACE,
            HEADER_TASK,
            claim_task_headers,
        )

        headers.pop(HEADER_STREAM, None)
        headers.pop(HEADER_TASK, None)
        headers.pop(HEADER_SURFACE, None)
        headers.pop(HEADER_APP, None)
        headers.pop(HEADER_LOCAL_CALL, None)
        local_call_handle = str(handler.headers.get(HEADER_LOCAL_CALL) or "").strip()
        target_model = str(payload.get("model") or "").strip()
        managed, governance_headers, governance_error = claim_task_headers(
            local_call_handle,
            target_model=target_model,
            purpose=purpose,
            expected_login_ref=str(getattr(session, "governance_login_ref", "") or ""),
            expected_generation=str(getattr(session, "login_generation", "") or ""),
        )
        if managed and governance_error:
            _write_json(
                handler,
                403,
                _openai_error_payload("governance_denied", "受管任务当前无模型调用资格", "permission_error"),
            )
            return
        if governance_headers:
            headers.update(governance_headers)

        try:
            with self._http_factory(timeout) as client:
                resp = client.post(url, json=payload, headers=headers)
                if resp.status_code == 401 and allow_401_retry:
                    new_token = self._try_rotate_after_401(access_token, session.auth_identity)
                    if new_token:
                        headers["Authorization"] = f"Bearer {new_token}"
                        resp = client.post(url, json=payload, headers=headers)
            self._maybe_wakeup_governance(resp, session)
            body = resp.content
            handler.send_response(resp.status_code)
            handler.send_header("Content-Type", resp.headers.get("content-type", "application/json; charset=utf-8"))
            handler.send_header("Cache-Control", "no-store")
            handler.send_header("Content-Length", str(len(body)))
            handler.end_headers()
            handler.wfile.write(body)
        except GenesisAuthError as exc:
            self._write_auth_error(handler, exc)
        except httpx.TimeoutException:
            _write_json(handler, 504, _openai_error_payload("upstream_timeout", "启元媒体生成网关响应超时"))
        except httpx.HTTPError:
            _write_json(handler, 503, _openai_error_payload("service_unavailable", "暂无法连接启元媒体生成网关"))
        except Exception as exc:
            logger.warning("Unexpected error in GenesisModelProxy.handle_media_post: %s", type(exc).__name__)
            _write_json(handler, 502, _openai_error_payload("upstream_error", "企业媒体生成代理转发失败"))

    def handle_media_get(
        self,
        handler: Any,
        *,
        upstream_subpath: str,
        query: str = "",
        stream_binary: bool = False,
    ) -> None:
        """Forward GET media task poll or binary asset download from Genesis Platform."""
        if not self._authorize_local_caller(handler):
            _write_json(handler, 401, _openai_error_payload("unauthorized", "本机代理凭证无效", "authentication_error"))
            return
        cfg = self._auth.get_config()
        if not cfg.platform_base_url:
            _write_json(handler, 503, _openai_error_payload("service_unavailable", "尚未配置启元平台地址"))
            return
        try:
            session = self._auth.get_valid_session()
        except GenesisAuthError as exc:
            self._write_auth_error(handler, exc)
            return

        access_token = session.access_token
        suffix = f"{upstream_subpath}?{query}" if query else upstream_subpath
        url = prefer_ipv4_loopback(f"{cfg.platform_base_url.rstrip('/')}/api/model-gateway/v1{suffix}")
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Accept": "*/*" if stream_binary else "application/json",
        }
        from jiuwenswarm.genesis_governance.model_bridge import managed_stream_headers

        managed, governance_headers, governance_error = managed_stream_headers()
        if managed and governance_error:
            _write_json(
                handler,
                403,
                _openai_error_payload("governance_denied", "受管策略未就绪，无法访问媒体任务", "permission_error"),
            )
            return
        if governance_headers:
            headers.update(governance_headers)

        headers_sent = False
        try:
            timeout = 180.0 if stream_binary else 30.0
            with self._http_factory(timeout) as client:
                if not stream_binary:
                    resp = client.get(url, headers=headers)
                    if resp.status_code == 401:
                        new_token = self._try_rotate_after_401(access_token, session.auth_identity)
                        if new_token:
                            headers["Authorization"] = f"Bearer {new_token}"
                            resp = client.get(url, headers=headers)
                    self._maybe_wakeup_governance(resp, session)
                    body = resp.content
                    handler.send_response(resp.status_code)
                    handler.send_header("Content-Type", resp.headers.get("content-type", "application/json; charset=utf-8"))
                    handler.send_header("Cache-Control", "no-store")
                    handler.send_header("Content-Length", str(len(body)))
                    handler.end_headers()
                    handler.wfile.write(body)
                    return

                for attempt in range(2):
                    with client.stream("GET", url, headers=headers) as resp:
                        if resp.status_code == 401 and attempt == 0:
                            resp.read()
                            new_token = self._try_rotate_after_401(access_token, session.auth_identity)
                            if new_token:
                                headers["Authorization"] = f"Bearer {new_token}"
                                continue
                        if resp.status_code != 200:
                            err_body = resp.read()
                            self._maybe_wakeup_governance(resp, session)
                            handler.send_response(resp.status_code)
                            handler.send_header(
                                "Content-Type",
                                resp.headers.get("content-type", "application/json; charset=utf-8"),
                            )
                            handler.send_header("Cache-Control", "no-store")
                            handler.send_header("Content-Length", str(len(err_body)))
                            handler.end_headers()
                            headers_sent = True
                            handler.wfile.write(err_body)
                            return

                        handler.send_response(200)
                        handler.send_header(
                            "Content-Type",
                            resp.headers.get("content-type", "application/octet-stream"),
                        )
                        content_len = resp.headers.get("content-length")
                        if content_len and content_len.isdigit():
                            handler.send_header("Content-Length", content_len)
                        handler.send_header("Cache-Control", "no-store")
                        handler.send_header("Connection", "close")
                        handler.end_headers()
                        handler.close_connection = True
                        headers_sent = True
                        for chunk in resp.iter_bytes(chunk_size=65536):
                            if chunk:
                                handler.wfile.write(chunk)
                                handler.wfile.flush()
                        return
        except GenesisAuthError as exc:
            self._write_auth_error(handler, exc)
        except httpx.TimeoutException:
            if not headers_sent:
                _write_json(handler, 504, _openai_error_payload("upstream_timeout", "启元媒体服务响应超时"))
        except httpx.HTTPError:
            if not headers_sent:
                _write_json(handler, 503, _openai_error_payload("service_unavailable", "暂无法连接启元媒体服务"))
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            logger.debug("Local client closed media download stream early")
        except Exception as exc:
            logger.warning("Unexpected error in GenesisModelProxy.handle_media_get: %s", type(exc).__name__)
            if not headers_sent:
                _write_json(handler, 502, _openai_error_payload("upstream_error", "企业媒体产物代理下载失败"))

    @staticmethod
    def _write_auth_error(handler: Any, error: GenesisAuthError) -> None:
        error_type = "authentication_error" if error.http_status == 401 else "api_error"
        _write_json(handler, error.http_status, _openai_error_payload(error.code, error.message, error_type))
