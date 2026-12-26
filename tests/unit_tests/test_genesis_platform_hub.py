"""启元私有 Hub 切换策略与 WorkPal Hub 传输接入的单测。"""
from __future__ import annotations

import pytest

from jiuwenswarm import genesis_platform_hub as policy
from jiuwenswarm.server.runtime.marketplace.hub_client import HttpHubTransport
from jiuwenswarm.server.runtime.marketplace.hub_install_state import normalize_install_source_id
from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager as _Manager


def test_resolve_base_url_default_and_private(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TEAM_SKILLS_HUB_BASE_URL", raising=False)
    monkeypatch.delenv("GENESIS_PRIVATE_HUB_LOCK", raising=False)
    assert policy.resolve_base_url() == policy.PUBLIC_HUB_DEFAULT_BASE_URL
    monkeypatch.setenv("TEAM_SKILLS_HUB_BASE_URL", "https://platform.example.com/hub-gateway/")
    assert policy.resolve_base_url() == "https://platform.example.com/hub-gateway"
    assert policy.is_private_hub_configured() is True


def test_private_hub_lock_rejects_public_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GENESIS_PRIVATE_HUB_LOCK", "true")
    monkeypatch.delenv("TEAM_SKILLS_HUB_BASE_URL", raising=False)
    with pytest.raises(policy.PrivateHubPolicyError):
        policy.resolve_base_url()
    with pytest.raises(ValueError):
        HttpHubTransport(base_url=None)
    monkeypatch.setenv("TEAM_SKILLS_HUB_BASE_URL", policy.PUBLIC_HUB_DEFAULT_BASE_URL)
    with pytest.raises(policy.PrivateHubPolicyError):
        policy.resolve_base_url()
    monkeypatch.setenv("TEAM_SKILLS_HUB_BASE_URL", "https://platform.example.com/hub-gateway")
    assert HttpHubTransport().base_url == "https://platform.example.com/hub-gateway"


def test_hub_source_id_switches_with_base_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GENESIS_HUB_SOURCE_ID", raising=False)
    monkeypatch.delenv("TEAM_SKILLS_HUB_BASE_URL", raising=False)
    assert policy.hub_source_id() == "openjiuwen-hub"
    assert normalize_install_source_id(None) == "openjiuwen-hub"
    monkeypatch.setenv("TEAM_SKILLS_HUB_BASE_URL", "https://platform.example.com/hub-gateway")
    assert policy.hub_source_id() == "genesis-platform"
    assert normalize_install_source_id("") == "genesis-platform"
    assert normalize_install_source_id("corp-hub") == "corp-hub"
    monkeypatch.setenv("GENESIS_HUB_SOURCE_ID", "custom-source")
    assert policy.hub_source_id() == "custom-source"


def test_hub_client_headers_declare_edition_and_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GENESIS_WORKPAL_EDITION", raising=False)
    monkeypatch.delenv("GENESIS_WORKPAL_VERSION", raising=False)
    headers = policy.hub_client_headers()
    assert headers["X-WorkPal-Edition"] == "personal"
    assert headers["X-WorkPal-Platform"]
    assert "X-WorkPal-Version" not in headers
    monkeypatch.setenv("GENESIS_WORKPAL_EDITION", "enterprise")
    monkeypatch.setenv("GENESIS_WORKPAL_VERSION", "1.2.3")
    transport = HttpHubTransport(base_url="https://platform.example.com/hub-gateway", token="t")
    merged = transport._headers() or {}
    assert merged["Authorization"] == "Bearer t"
    assert merged["X-WorkPal-Edition"] == "enterprise"
    assert merged["X-WorkPal-Version"] == "1.2.3"
    no_token = HttpHubTransport(base_url="https://platform.example.com/hub-gateway")
    assert (no_token._headers() or {})["X-WorkPal-Edition"] == "enterprise"


def test_legacy_ledger_source_id_alias_read_under_private_hub(
    tmp_path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    from jiuwenswarm.server.runtime.marketplace.hub_install_state import HubInstallStateStore

    monkeypatch.setenv("TEAM_SKILLS_HUB_BASE_URL", "https://platform.example.com/hub-gateway")
    monkeypatch.delenv("GENESIS_HUB_SOURCE_ID", raising=False)
    ledger = tmp_path / "hub_state.json"
    ledger.write_text(json.dumps({"packages": [{
        "asset_id": "legacy-a1",
        "kind": "agent_template",
        "version": "1.0.0",
        "checksum_sha256": "c" * 64,
        "installed_at": "2026-01-01T00:00:00+00:00",
        "source_id": "openjiuwen-hub",
    }]}), encoding="utf-8")
    store = HubInstallStateStore(tmp_path)
    # 私有模式下旧 openjiuwen-hub 记录可按当前平台来源标识读取（双标识兼容）
    record = store.get("legacy-a1", source_id="genesis-platform")
    assert record is not None and record.asset_id == "legacy-a1"
    # 公网模式下不产生别名映射
    monkeypatch.delenv("TEAM_SKILLS_HUB_BASE_URL", raising=False)
    assert store.get("legacy-a1", source_id="genesis-platform") is None
    assert store.get("legacy-a1", source_id="openjiuwen-hub") is not None


def test_private_hub_reuses_genesis_session_token_when_no_hub_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEAM_SKILLS_HUB_BASE_URL", "https://platform.example.com/hub-gateway")
    monkeypatch.delenv("GENESIS_WORKPAL_EDITION", raising=False)
    monkeypatch.setattr(policy, "genesis_access_token", lambda: "genesis-session-token")
    transport = HttpHubTransport(base_url="https://platform.example.com/hub-gateway")
    headers = transport._headers() or {}
    assert headers["Authorization"] == "Bearer genesis-session-token"
    # 显式 Hub Token 优先于登录会话令牌
    explicit = HttpHubTransport(base_url="https://platform.example.com/hub-gateway", token="hub-token")
    assert (explicit._headers() or {})["Authorization"] == "Bearer hub-token"
    # 公网默认基址不复用 Genesis 令牌
    monkeypatch.delenv("TEAM_SKILLS_HUB_BASE_URL", raising=False)
    public = HttpHubTransport()
    assert "Authorization" not in (public._headers() or {})


def test_publish_auth_reuses_genesis_token_under_private_hub(monkeypatch: pytest.MonkeyPatch) -> None:
    from jiuwenswarm.server.runtime.marketplace.asset_publish_api import AssetPublishAPI

    monkeypatch.setenv("TEAM_SKILLS_HUB_BASE_URL", "https://platform.example.com/hub-gateway")
    monkeypatch.setattr(policy, "genesis_access_token", lambda: "genesis-publish-token")
    auth = AssetPublishAPI._auth(None)
    assert auth.access_token == "genesis-publish-token"
    assert auth.oauth_provider == "keycloak"


def test_legacy_skill_manager_base_url_and_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEAM_SKILLS_HUB_BASE_URL", "https://platform.example.com/hub-gateway")
    monkeypatch.setenv("GENESIS_WORKPAL_EDITION", "enterprise")
    base = _Manager._get_team_skills_hub_base_url()
    assert base == "https://platform.example.com/hub-gateway"
    headers = _Manager._teamskills_hub_auth_headers(token="user-token")
    assert headers["Authorization"] == "Bearer user-token"
    assert headers["X-WorkPal-Edition"] == "enterprise"
    monkeypatch.setenv("GENESIS_PRIVATE_HUB_LOCK", "1")
    monkeypatch.delenv("TEAM_SKILLS_HUB_BASE_URL", raising=False)
    with pytest.raises(ValueError):
        _Manager._get_team_skills_hub_base_url()
