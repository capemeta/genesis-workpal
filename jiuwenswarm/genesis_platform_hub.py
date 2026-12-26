"""启元私有 Hub 接入策略（独立模块，默认不改变上游 Hub 行为）。

仅在显式配置时生效：
- ``TEAM_SKILLS_HUB_BASE_URL`` 指向启元 Platform 私有 Hub 基址；
- ``GENESIS_PRIVATE_HUB_LOCK=1`` 时强制要求私有基址，禁止空白配置回退公网默认；
- ``GENESIS_HUB_SOURCE_ID`` 覆盖安装台账来源标识，默认按基址判定 genesis-platform / openjiuwen-hub；
- ``GENESIS_WORKPAL_EDITION`` 声明客户端版别（personal/enterprise），缺失按 personal 保守封顶；
- ``GENESIS_WORKPAL_VERSION`` / ``GENESIS_WORKPAL_PLATFORM`` 可选，随 X-WorkPal-* 请求头上报。
"""
from __future__ import annotations

import os
import platform
import sys

PUBLIC_HUB_DEFAULT_BASE_URL = "https://swarmskills.openjiuwen.com"
_PRIVATE_SOURCE_ID = "genesis-platform"
_LEGACY_SOURCE_ID = "openjiuwen-hub"
_TRUTHY = {"1", "true", "yes", "on", "enabled"}


class PrivateHubPolicyError(RuntimeError):
    """企业策略锁定私有 Hub 时，拒绝回退公网默认地址。"""


def _truthy(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in _TRUTHY


def private_hub_locked() -> bool:
    return _truthy("GENESIS_PRIVATE_HUB_LOCK")


def configured_base_url() -> str:
    return (os.getenv("TEAM_SKILLS_HUB_BASE_URL") or "").strip().rstrip("/")


def is_private_hub_configured() -> bool:
    base = configured_base_url()
    return bool(base) and base != PUBLIC_HUB_DEFAULT_BASE_URL


def resolve_base_url(
    override: str | None = None,
    *,
    default: str = PUBLIC_HUB_DEFAULT_BASE_URL,
) -> str:
    raw = (override or configured_base_url() or default).strip().rstrip("/")
    if private_hub_locked() and (not raw or raw == PUBLIC_HUB_DEFAULT_BASE_URL):
        raise PrivateHubPolicyError("企业策略锁定私有 Hub：必须配置 TEAM_SKILLS_HUB_BASE_URL，禁止回退公网默认")
    return raw


def hub_source_id() -> str:
    override = os.getenv("GENESIS_HUB_SOURCE_ID", "").strip()
    if override:
        return override
    return _PRIVATE_SOURCE_ID if is_private_hub_configured() else _LEGACY_SOURCE_ID


def workpal_edition() -> str:
    raw = os.getenv("GENESIS_WORKPAL_EDITION", "").strip().lower()
    return raw if raw in {"personal", "enterprise"} else "personal"


def workpal_platform() -> str:
    override = os.getenv("GENESIS_WORKPAL_PLATFORM", "").strip()
    if override:
        return override
    if sys.platform.startswith("win"):
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    if sys.platform.startswith("linux"):
        return "linux"
    return platform.system().lower() or "unknown"


def genesis_access_token() -> str:
    """复用 WorkPal 既有启元登录会话令牌（企业版读写网关货架/投稿用）；不可用时返回空串。"""
    try:
        from jiuwenswarm.genesis_auth.oidc import get_genesis_auth_service

        token = get_genesis_auth_service().get_valid_access_token()
        return str(token or "").strip()
    except Exception:  # noqa: BLE001 - 未登录或认证模块不可用时按匿名处理
        return ""


def hub_client_headers() -> dict[str, str]:
    """随 Hub 请求上报的客户端声明头；服务端只会据此压低、不会据此扩权。"""
    headers = {
        "X-WorkPal-Edition": workpal_edition(),
        "X-WorkPal-Platform": workpal_platform(),
    }
    version = os.getenv("GENESIS_WORKPAL_VERSION", "").strip()
    if version:
        headers["X-WorkPal-Version"] = version
    return headers
