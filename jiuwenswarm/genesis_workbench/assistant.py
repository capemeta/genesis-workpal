"""Model calls for skill preparation, audit events, and Workbench download archiving."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
import yaml

from jiuwenswarm.common.paths import get_config_file, get_env_file, get_workspace_root_dir
from jiuwenswarm.genesis_auth.config import prefer_ipv4_loopback
from jiuwenswarm.genesis_auth.errors import GenesisAuthError
from jiuwenswarm.genesis_auth.oidc import get_genesis_auth_service
from jiuwenswarm.genesis_library.storage import (
    _entry_to_dict,
    _unique_child_path,
    _update_meta,
    get_library_root,
    library_item_key,
    normalize_abs_path,
    record_recent,
    resolve_library_path,
    validate_entry_name,
)
from jiuwenswarm.genesis_models.catalog import get_genesis_model_catalog_service
from jiuwenswarm.genesis_models.proxy import sanitize_gateway_chat_payload
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.file_parser import (
    _resolve_allowed_local_file,
    get_default_downloads_dirs,
    is_forbidden_download_suffix,
)
from jiuwenswarm.genesis_workbench.models import utc_now_iso
logger = logging.getLogger(__name__)

_SECRET_FIELD_RE = re.compile(
    r"(password|passwd|pwd|secret|token|api_?key|access_?key|private_?key|authorization|cookie|credential|pin|cvv|passcode|密码|口令)",
    re.IGNORECASE,
)
_ENV_PLACEHOLDER_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-(.*?))?\}")
_AUDIT_LOCK = threading.RLock()
def _audit_log_path(base_dir: Path | None = None) -> Path:
    root = base_dir if base_dir is not None else (get_workspace_root_dir() / "workbench")
    root.mkdir(parents=True, exist_ok=True)
    return root / "audit_logs.jsonl"


def _sanitize_audit_detail(raw_detail: Any) -> dict[str, Any]:
    if not isinstance(raw_detail, dict):
        return {}
    cleaned: dict[str, Any] = {}
    for k, v in list(raw_detail.items())[:20]:
        key = str(k)[:64]
        if _SECRET_FIELD_RE.search(key):
            cleaned[key] = "[REDACTED]"
            continue
        if isinstance(v, (bool, int, float)) or v is None:
            cleaned[key] = v
        elif isinstance(v, str):
            cleaned[key] = v[:200]
        elif isinstance(v, list):
            cleaned[key] = [str(item)[:80] for item in v[:50]]
        else:
            cleaned[key] = str(v)[:200]
    encoded = json.dumps(cleaned, ensure_ascii=False)
    if len(encoded) > 2048:
        return {"truncated": True, "keys": list(cleaned.keys())[:10]}
    return cleaned


def append_audit_event(
    action: str,
    *,
    app_id: str = "",
    agent_id: str = "",
    mode: str = "read_only",
    page_url: str = "",
    detail: dict[str, Any] | None = None,
    base_dir: Path | None = None,
) -> dict[str, Any]:
    """Write a sanitized JSONL audit event without secrets or raw form values."""
    parsed = urlparse(page_url or "")
    host = parsed.hostname or ""
    record: dict[str, Any] = {
        "timestamp": utc_now_iso(),
        "action": str(action or "unknown")[:64],
        "app_id": str(app_id or "")[:120],
        "agent_id": str(agent_id or "")[:120],
        "mode": str(mode or "read_only")[:32],
        "page_host": host[:128],
        "detail": _sanitize_audit_detail(detail),
    }
    path = _audit_log_path(base_dir)
    line = json.dumps(record, ensure_ascii=False) + "\n"
    with _AUDIT_LOCK:
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line)
    return record


def _load_dotenv_map() -> dict[str, str]:
    env_map: dict[str, str] = {}
    try:
        env_path = get_env_file()
        if env_path.is_file():
            for raw_line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, _, v = line.partition("=")
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if k:
                    env_map[k] = v
    except OSError:
        pass
    return env_map


def _expand_env_str(value: Any, dotenv_map: dict[str, str]) -> str:
    text = str(value or "").strip()
    if not text:
        return ""

    def _replace(match: re.Match[str]) -> str:
        var_name = match.group(1)
        default_val = match.group(2) if match.group(2) is not None else ""
        return os.environ.get(var_name) or dotenv_map.get(var_name) or default_val

    return _ENV_PLACEHOLDER_RE.sub(_replace, text).strip()


def _resolve_local_model_endpoint() -> tuple[str, str, str] | None:
    """Resolve an OpenAI-compatible local model config from ~/.jiuwenswarm/config/config.yaml."""
    try:
        cfg_path = get_config_file()
        if not cfg_path.is_file():
            return None
        data = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    models_section = data.get("models")
    if not isinstance(models_section, dict):
        return None

    dotenv_map = _load_dotenv_map()
    candidates: list[dict[str, Any]] = []
    defaults = models_section.get("defaults")
    if isinstance(defaults, dict):
        candidates.append(defaults)
    elif isinstance(defaults, list):
        candidates.extend(item for item in defaults if isinstance(item, dict))
    backups = models_section.get("backups")
    if isinstance(backups, list):
        candidates.extend(item for item in backups if isinstance(item, dict))

    for entry in candidates:
        client_cfg = entry.get("model_client_config")
        if not isinstance(client_cfg, dict):
            client_cfg = entry
        api_base = _expand_env_str(client_cfg.get("api_base"), dotenv_map)
        api_key = _expand_env_str(client_cfg.get("api_key"), dotenv_map)
        model_name = _expand_env_str(client_cfg.get("model_name"), dotenv_map)
        if not api_base or not model_name:
            continue
        parsed = urlparse(api_base)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            continue
        # Skip local genesis proxy entries here since we invoke Genesis Gateway directly with fresh OIDC token.
        if "/api/genesis/model-proxy" in api_base:
            continue
        if not api_key and parsed.hostname not in {"127.0.0.1", "localhost"}:
            continue
        return api_base.rstrip("/"), api_key, model_name
    return None


def _call_genesis_enterprise_llm(
    messages: list[dict[str, str]],
    *,
    timeout_s: float = 60.0,
) -> tuple[str, str] | None:
    """Try invoking Genesis Platform Model Gateway when the user is signed in."""
    auth_service = get_genesis_auth_service()
    cfg = auth_service.get_config()
    if not cfg.platform_base_url:
        return None
    try:
        session = auth_service.get_valid_session()
    except GenesisAuthError:
        return None

    model_id = ""
    try:
        catalog_resp = get_genesis_model_catalog_service().get_catalog(force_refresh=False)
        models = catalog_resp.get("models") if isinstance(catalog_resp, dict) else []
        if isinstance(models, list) and models:
            default_item = next((m for m in models if isinstance(m, dict) and m.get("is_default")), None)
            chosen = default_item or next((m for m in models if isinstance(m, dict) and m.get("id")), None)
            if chosen:
                model_id = str(chosen.get("id") or "").strip()
    except Exception:
        logger.debug("[genesis_workbench] Could not list enterprise models from catalog", exc_info=True)

    if not model_id:
        return None

    url = prefer_ipv4_loopback(f"{cfg.platform_base_url.rstrip('/')}/api/model-gateway/v1/chat/completions")
    payload = sanitize_gateway_chat_payload(
        {
            "model": model_id,
            "messages": messages,
            "temperature": 0.2,
            "stream": False,
        },
    )
    access_token = session.access_token
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    from jiuwenswarm.genesis_governance.model_bridge import claim_task_headers, current_model_handle

    managed, governance_headers, governance_error = claim_task_headers(
        current_model_handle(target_model=model_id, purpose="workbench_assistant"),
        target_model=model_id,
        purpose="workbench_assistant",
        expected_login_ref=str(getattr(session, "governance_login_ref", "") or ""),
        expected_generation=str(getattr(session, "login_generation", "") or ""),
    )
    if managed:
        if governance_error:
            raise WorkbenchError(403, "GOVERNANCE_MODEL_DENIED", "受管任务当前无模型调用资格")
        headers.update(governance_headers)
    try:
        with httpx.Client(timeout=max(5.0, float(timeout_s)), follow_redirects=False) as client:
            resp = client.post(url, json=payload, headers=headers)
            if resp.status_code == 401:
                try:
                    refreshed = auth_service.refresh_session(
                        force=True,
                        stale_access_token=access_token,
                        probe_platform=False,
                        expected_identity=session.auth_identity,
                    )
                    if refreshed.access_token and refreshed.access_token != access_token:
                        headers["Authorization"] = f"Bearer {refreshed.access_token}"
                        resp = client.post(url, json=payload, headers=headers)
                except GenesisAuthError:
                    pass
    except httpx.TimeoutException as exc:
        raise WorkbenchError(504, "LLM_TIMEOUT", "调用启元企业模型超时，请稍后重试") from exc
    except httpx.HTTPError as exc:
        logger.warning("[genesis_workbench] Enterprise model gateway unreachable: %s", exc)
        return None

    if resp.status_code >= 400:
        logger.warning("[genesis_workbench] Enterprise model gateway HTTP %s", resp.status_code)
        return None

    try:
        data = resp.json()
    except ValueError as exc:
        raise WorkbenchError(502, "LLM_INVALID_RESPONSE", "启元企业模型网关返回了无效 JSON 响应") from exc
    choices = data.get("choices") if isinstance(data, dict) else None
    if not isinstance(choices, list) or not choices:
        raise WorkbenchError(502, "LLM_EMPTY_RESPONSE", "大模型未返回有效内容")
    content = choices[0].get("message", {}).get("content", "")
    return str(content or ""), f"genesis:{model_id}"


def _default_llm_caller(
    messages: list[dict[str, str]],
    *,
    timeout_s: float = 60.0,
) -> tuple[str, str]:
    enterprise_result = _call_genesis_enterprise_llm(messages, timeout_s=timeout_s)
    if enterprise_result is not None:
        return enterprise_result

    from jiuwenswarm.genesis_governance.config import is_governance_active
    from jiuwenswarm.genesis_governance.model_bridge import policy_allows_personal_pool

    if is_governance_active() and policy_allows_personal_pool() is not True:
        raise WorkbenchError(
            403,
            "GOVERNANCE_LOCAL_MODEL_BLOCKED",
            "受管任务不允许使用本机直连模型，请使用获准的企业模型",
        )

    local_cfg = _resolve_local_model_endpoint()
    if local_cfg is None:
        raise WorkbenchError(
            503,
            "MODEL_NOT_CONFIGURED",
            "尚未配置可用大模型：请先登录启元 AI 账号使用企业模型，或在「设置 → 模型」中配置本地模型。",
        )

    api_base, api_key, model_name = local_cfg
    url = f"{api_base}/chat/completions"
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    payload = {
        "model": model_name,
        "messages": messages,
        "temperature": 0.2,
        "stream": False,
    }
    try:
        with httpx.Client(timeout=max(5.0, float(timeout_s)), follow_redirects=False) as client:
            resp = client.post(url, json=payload, headers=headers)
    except httpx.TimeoutException as exc:
        raise WorkbenchError(504, "LLM_TIMEOUT", "调用本地模型超时，请稍后重试") from exc
    except httpx.HTTPError as exc:
        raise WorkbenchError(503, "LLM_UNREACHABLE", f"无法连接配置的模型服务 ({api_base})") from exc

    if resp.status_code >= 400:
        raise WorkbenchError(502, "LLM_HTTP_ERROR", f"模型服务返回错误状态码 HTTP {resp.status_code}")

    try:
        data = resp.json()
    except ValueError as exc:
        raise WorkbenchError(502, "LLM_INVALID_RESPONSE", "模型服务返回了无效 JSON 响应") from exc
    choices = data.get("choices") if isinstance(data, dict) else None
    if not isinstance(choices, list) or not choices:
        raise WorkbenchError(502, "LLM_EMPTY_RESPONSE", "模型服务未返回有效内容")
    content = choices[0].get("message", {}).get("content", "")
    return str(content or ""), f"local:{model_name}"


def archive_workbench_download(
    *,
    source_path: str,
    target_dir: str = "工作台下载",
    app_name: str = "",
    library_root: Path | None = None,
    downloads_dir: Path | None = None,
    audit_base_dir: Path | None = None,
) -> dict[str, Any]:
    """Safely archive a completed browser download from Downloads folder into Genesis Library."""
    dl_roots = [downloads_dir.resolve()] if downloads_dir is not None else get_default_downloads_dirs()
    resolved, _ = _resolve_allowed_local_file(source_path, allowed_roots=dl_roots)
    if is_forbidden_download_suffix(resolved):
        raise WorkbenchError(403, "FORBIDDEN_FILE_TYPE", "出于安全限制，不允许将可执行脚本或安装程序自动归档至资料库")

    lib_base = (library_root or get_library_root()).resolve()
    lib_base.mkdir(parents=True, exist_ok=True)
    clean_target_dir = str(target_dir or "工作台下载").strip().strip("/\\")
    dest_parent, _ = resolve_library_path(clean_target_dir, lib_base)
    dest_parent.mkdir(parents=True, exist_ok=True)

    clean_name = validate_entry_name(resolved.name)
    dest = _unique_child_path(dest_parent, clean_name)
    shutil.copy2(resolved, dest)

    new_rel = dest.relative_to(lib_base).as_posix()
    lib_key = library_item_key(new_rel)
    source_title = f"工作台下载 · {app_name}" if app_name else "工作台下载"

    def _mutate(meta: dict[str, Any]) -> None:
        meta["archived_sources"][lib_key] = {
            "source_path": str(resolved),
            "source_path_norm": normalize_abs_path(resolved),
            "session_id": None,
            "session_title": source_title,
            "archived_at": int(time.time() * 1000),
        }

    meta = _update_meta(_mutate, root=lib_base)
    item = _entry_to_dict(dest, lib_base, meta)
    record_recent(
        key=item["key"],
        source="library",
        path=item["path"],
        name=item["name"],
        session_id=None,
        session_title=source_title,
        root=lib_base,
    )
    append_audit_event(
        "download_archived_to_library",
        detail={"filename": clean_name, "library_path": item["path"], "app_name": app_name},
        base_dir=audit_base_dir,
    )
    return item
