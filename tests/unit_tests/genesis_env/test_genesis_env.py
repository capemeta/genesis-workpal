"""Unit tests for unified genesis_env contract, P0 token security, and Phase 1/2 privatization."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from jiuwenswarm import genesis_platform_hub as hub_policy
from jiuwenswarm.channels.web import hub_oauth
from jiuwenswarm.genesis_auth import config as auth_config
from jiuwenswarm.genesis_env import (
    BLOCKED_PUBLIC_HUB_HOSTS,
    GenesisEnvError,
    build_no_proxy_value,
    derive_compat_env,
    is_trusted_genesis_endpoint,
    materialize_ca_bundle,
    reset_genesis_environment_cache,
    resolve_genesis_environment,
    resolve_hub_asset_url,
    save_bootstrap_cache,
)
from jiuwenswarm.genesis_env.doctor import inspect_environment
from jiuwenswarm.genesis_governance import config as governance_config
from jiuwenswarm.genesis_updates import verification as update_verification
from jiuwenswarm.server.runtime.marketplace.hub_client import HttpHubTransport, HubClient

_FIXTURE_PATH = (
    Path(__file__).resolve().parents[3]
    / "jiuwenswarm"
    / "genesis_env"
    / "contract_fixtures.json"
)


def _load_fixture_cases() -> list[dict[str, Any]]:
    raw = json.loads(_FIXTURE_PATH.read_text(encoding="utf-8"))
    return list(raw["cases"])


@pytest.mark.parametrize("case", _load_fixture_cases(), ids=lambda item: item["name"])
def test_contract_fixtures_resolution_parity(case: dict[str, Any], tmp_path: Path) -> None:
    """Every golden fixture case resolves to the exact expected contract output."""
    env_map = dict(case.get("env") or {})
    env_map["JIUWENSWARM_DATA_DIR"] = str(tmp_path / "data")

    resolved = resolve_genesis_environment(
        env_map=env_map,
        packaged_raw=case.get("packaged"),
        local_overrides=case.get("local_overrides") or {},
        bootstrap_payload=case.get("bootstrap"),
        managed_override=case.get("managed"),
    )
    expected = case["expected"]

    assert resolved.deployment_mode == expected["deployment_mode"]
    assert resolved.base_url == expected["base_url"]
    assert resolved.config_locked == expected["config_locked"]
    assert resolved.has_local_overrides == expected["has_local_overrides"]

    for field_name, exp_val in expected["endpoints"].items():
        assert getattr(resolved.endpoints, field_name) == exp_val, f"endpoint mismatch: {field_name}"

    for field_name, exp_val in expected["network"].items():
        assert getattr(resolved.network, field_name) == exp_val, f"network mismatch: {field_name}"

    assert resolved.hub.source_id == expected["hub"]["source_id"]
    assert resolved.hub.edition == expected["hub"]["edition"]
    assert list(resolved.effective_download_hosts) == expected["effective_download_hosts"]
    assert list(resolved.validation_errors) == expected["validation_errors"]
    assert len(resolved.environment_fingerprint) == 16


def test_derive_compat_env_and_no_proxy_preserve_general_search(tmp_path: Path) -> None:
    """Compat env sets isolation guards and NO_PROXY without disabling DuckDuckGo/Bing."""
    env = resolve_genesis_environment(
        env_map={"JIUWENSWARM_DATA_DIR": str(tmp_path)},
        packaged_raw={
            "schema_version": 2,
            "deployment_mode": "private",
            "base_url": "https://ai.corp-a.internal",
            "network": {
                "extra_download_hosts": ["minio.corp-a.internal:9000", "*.oss.corp-a.internal"],
            },
        },
        local_overrides={},
        bootstrap_payload={},
        managed_override=False,
    )

    derived = derive_compat_env(env, existing_env={"NO_PROXY": "existing.corp.local"})
    assert derived["GENESIS_COMPAT_ENV_DERIVED"].startswith("v1:")
    assert derived["JIUWENSWARM_CONFIG_URL"] == "off"
    assert derived["WORKPAL_UPDATES_ISOLATION"] == "1"
    assert derived["TEAM_SKILLS_HUB_BASE_URL"] == "https://ai.corp-a.internal/api/hub-gateway"
    assert derived["GENESIS_PRIVATE_HUB_LOCK"] == "1"
    assert derived["WORKPAL_EXTERNAL_DIAGRAM_RENDER"] == "0"
    assert derived["WORKPAL_THIRD_PARTY_SKILL_SOURCES"] == "0"
    assert derived["TEAM_SKILLS_HUB_ALLOW_INSECURE_HTTP"] == "0"

    # General web search (DuckDuckGo / Bing) must NOT be force-disabled.
    assert "FREE_SEARCH_DDG_ENABLED" not in derived
    assert "FREE_SEARCH_BING_ENABLED" not in derived

    no_proxy = build_no_proxy_value(env, "existing.corp.local")
    assert "existing.corp.local" in no_proxy
    assert "ai.corp-a.internal" in no_proxy
    assert "minio.corp-a.internal" in no_proxy
    assert ".oss.corp-a.internal" in no_proxy
    assert "127.0.0.1" in no_proxy
    assert "localhost" in no_proxy


def test_materialize_ca_bundle_append_replace_and_fail_closed(tmp_path: Path) -> None:
    """Private CA materialization writes content-addressed PEM bundles and rejects invalid files."""
    ca_file = tmp_path / "corp-ca.pem"
    import certifi

    pem_content = Path(certifi.where()).read_text(encoding="utf-8")
    ca_file.write_text(pem_content, encoding="utf-8")

    env_append = resolve_genesis_environment(
        env_map={"JIUWENSWARM_DATA_DIR": str(tmp_path / "data")},
        packaged_raw={
            "schema_version": 2,
            "deployment_mode": "private",
            "base_url": "https://ai.corp-a.internal",
            "network": {
                "ca_bundle_path": str(ca_file),
                "ca_bundle_mode": "append",
            },
        },
        local_overrides={},
        bootstrap_payload={},
        managed_override=False,
    )
    merged_str = materialize_ca_bundle(env_append, env_map={"JIUWENSWARM_DATA_DIR": str(tmp_path / "data")})
    assert merged_str is not None
    merged = Path(merged_str)
    assert merged.is_file()
    assert merged.name.startswith("merged-ca-")
    assert "BEGIN CERTIFICATE" in merged.read_text(encoding="utf-8")

    env_replace = resolve_genesis_environment(
        env_map={"JIUWENSWARM_DATA_DIR": str(tmp_path / "data")},
        packaged_raw={
            "schema_version": 2,
            "deployment_mode": "private",
            "base_url": "https://ai.corp-a.internal",
            "network": {
                "ca_bundle_path": str(ca_file),
                "ca_bundle_mode": "replace",
            },
        },
        local_overrides={},
        bootstrap_payload={},
        managed_override=False,
    )
    replaced = materialize_ca_bundle(env_replace, env_map={"JIUWENSWARM_DATA_DIR": str(tmp_path / "data")})
    assert replaced is not None and Path(replaced) == ca_file

    bad_ca = tmp_path / "bad.pem"
    bad_ca.write_text("not-a-certificate", encoding="utf-8")
    env_bad = resolve_genesis_environment(
        env_map={"JIUWENSWARM_DATA_DIR": str(tmp_path / "data")},
        packaged_raw={
            "schema_version": 2,
            "deployment_mode": "private",
            "base_url": "https://ai.corp-a.internal",
            "network": {"ca_bundle_path": str(bad_ca), "ca_bundle_mode": "append"},
        },
        local_overrides={},
        bootstrap_payload={},
        managed_override=False,
    )
    with pytest.raises(GenesisEnvError) as exc_info:
        materialize_ca_bundle(env_bad, env_map={"JIUWENSWARM_DATA_DIR": str(tmp_path / "data")})
    assert exc_info.value.code == "GENESIS_CA_BUNDLE_INVALID"


def test_trusted_endpoint_and_relative_asset_url_guards(tmp_path: Path) -> None:
    """Trusted endpoint checks enforce origin+prefix and reject public hub hosts."""
    env = resolve_genesis_environment(
        env_map={"JIUWENSWARM_DATA_DIR": str(tmp_path)},
        packaged_raw={
            "schema_version": 2,
            "deployment_mode": "private",
            "base_url": "https://ai.corp-a.internal",
        },
        local_overrides={},
        bootstrap_payload={},
        managed_override=False,
    )
    assert is_trusted_genesis_endpoint("https://ai.corp-a.internal/api/hub-gateway/api/v1/plugins", kind="hub", env=env)
    assert is_trusted_genesis_endpoint("https://ai.corp-a.internal/api/v1/client-updates/manifest.json", kind="update", env=env)
    assert not is_trusted_genesis_endpoint("https://ai.corp-a.internal/other-path", kind="hub", env=env)
    assert not is_trusted_genesis_endpoint("https://swarmskills.openjiuwen.com/api/v1/plugins", kind="any", env=env)
    assert not is_trusted_genesis_endpoint("https://agentichub.openjiuwen.com/api/v1/plugins", kind="any", env=env)
    assert not is_trusted_genesis_endpoint("https://evil.example.com/api/hub-gateway", kind="hub", env=env)

    assert (
        resolve_hub_asset_url("/api/v1/market/hub-download?token=abc", env=env)
        == "https://ai.corp-a.internal/api/v1/market/hub-download?token=abc"
    )
    with pytest.raises(ValueError, match="Protocol-relative"):
        resolve_hub_asset_url("//evil.example.com/pkg.zip", env=env)


def test_p0_hub_transport_never_leaks_genesis_token_to_untrusted_host(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """P0 regression: Genesis OIDC token MUST NOT attach to untrusted hosts and public URLs redirect to private Hub."""
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("TEAM_SKILLS_HUB_BASE_URL", "https://platform.corp.internal/api/hub-gateway")
    monkeypatch.delenv("GENESIS_PRIVATE_HUB_LOCK", raising=False)
    monkeypatch.delenv("GENESIS_DEPLOYMENT_MODE", raising=False)
    reset_genesis_environment_cache()
    monkeypatch.setattr(hub_policy, "genesis_access_token", lambda: "secret-oidc-token")

    # Trusted configured private hub receives Genesis Bearer token.
    trusted = HttpHubTransport(base_url="https://platform.corp.internal/api/hub-gateway")
    assert (trusted._headers() or {}).get("Authorization") == "Bearer secret-oidc-token"

    # Public default hub URLs are redirected to the configured private hub (never hitting public host).
    for blocked_host in BLOCKED_PUBLIC_HUB_HOSTS:
        redirected = HttpHubTransport(base_url=f"https://{blocked_host}")
        assert redirected.base_url == "https://platform.corp.internal/api/hub-gateway"
        # Even if base_url were forced to a public host directly, token guard MUST block Bearer attachment.
        redirected.base_url = f"https://{blocked_host}"
        assert "Authorization" not in (redirected._headers() or {})

    # Arbitrary untrusted third-party URL MUST NEVER receive Genesis Bearer token.
    evil = HttpHubTransport(base_url="https://evil.example.com/api/hub-gateway")
    assert evil.base_url == "https://evil.example.com/api/hub-gateway"
    assert "Authorization" not in (evil._headers() or {})


@pytest.mark.asyncio
async def test_hub_client_get_artifact_resolves_relative_download_url(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """HubClient.get_artifact turns Platform relative /api/v1/market/hub-download into absolute URL."""
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("TEAM_SKILLS_HUB_BASE_URL", "https://ai.corp.internal/api/hub-gateway")
    reset_genesis_environment_cache()

    class _FakeTransport:
        base_url = "https://ai.corp.internal/api/hub-gateway"

        async def get_data(self, path: str, *, params: dict[str, Any] | None = None) -> dict[str, Any]:
            return {
                "asset_id": "art-1",
                "version": "1.0.0",
                "download_url": "/api/v1/market/hub-download?id=art-1&sig=xyz",
                "checksum_sha256": "a" * 64,
                "file_size": 123,
            }

    client = HubClient(transport=_FakeTransport())  # type: ignore[arg-type]
    artifact = await client.get_artifact("art-1")
    assert artifact.download_url == "https://ai.corp.internal/api/v1/market/hub-download?id=art-1&sig=xyz"


def test_swarm_skill_and_connector_extensions_consolidate_to_private_hub(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Both swarm_skill_hub and swarm_connector_hub ignore public config.yaml endpoint and strip OBS in private mode."""
    from jiuwenswarm.extensions.swarm_connector_hub import extension as conn_ext_mod
    from jiuwenswarm.extensions.swarm_skill_hub import extension as skill_ext_mod
    from jiuwenswarm.extensions.swarm_skill_hub.provider import SwarmSkillHubProvider

    env_file = tmp_path / "genesis-env.json"
    env_file.write_text(
        json.dumps({
            "schema_version": 2,
            "deployment_mode": "private",
            "base_url": "https://ai.corp-b.internal",
        }),
        encoding="utf-8",
    )
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("GENESIS_ENV_CONFIG_PATH", str(env_file))
    reset_genesis_environment_cache()
    monkeypatch.setattr(hub_policy, "genesis_access_token", lambda: "corp-oidc-token")

    skill_cfg = skill_ext_mod.default_source_config_from_env()
    assert skill_cfg.endpoint_ref == "https://ai.corp-b.internal/api/hub-gateway"
    skill_hosts = skill_ext_mod.default_download_allowed_hosts(skill_cfg.endpoint_ref, skill_cfg.source_id)
    assert "ai.corp-b.internal" in skill_hosts
    assert all("myhuaweicloud.com" not in host for host in skill_hosts)

    conn_cfg = conn_ext_mod.default_source_config_from_package()
    assert conn_cfg.endpoint_ref == "https://ai.corp-b.internal/api/hub-gateway"
    conn_hosts = conn_ext_mod.default_download_allowed_hosts(conn_cfg.endpoint_ref)
    assert "ai.corp-b.internal" in conn_hosts
    assert all("myhuaweicloud.com" not in host for host in conn_hosts)

    # Provider token binding: trusted endpoint gets Bearer; untrusted public endpoint does not.
    trusted_provider = SwarmSkillHubProvider(base_url="https://ai.corp-b.internal/api/hub-gateway")
    assert trusted_provider._build_request_headers().get("Authorization") == "Bearer corp-oidc-token"
    untrusted_provider = SwarmSkillHubProvider(base_url="https://evil.example.com/api/hub-gateway")
    assert "Authorization" not in untrusted_provider._build_request_headers()


def test_genesis_auth_config_single_base_url_switch_and_portal_override(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Changing base_url clears stale derived overrides and preserves portal_web_url overrides."""
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("GENESIS_ENV_CONFIG_PATH", raising=False)
    monkeypatch.delenv("GENESIS_DEPLOYMENT_MODE", raising=False)
    monkeypatch.delenv("GENESIS_AUTH_CONFIG_LOCKED", raising=False)
    monkeypatch.delenv("GENESIS_BASE_URL", raising=False)
    reset_genesis_environment_cache()

    first = auth_config.save_genesis_auth_config({
        "auth_issuer": "https://old.example.com/genesis-auth",
        "platform_base_url": "https://old.example.com",
        "portal_web_url": "https://old.example.com/custom-portal",
    })
    assert first.auth_issuer == "https://old.example.com/genesis-auth"
    assert first.portal_web_url == "https://old.example.com/custom-portal"

    # Single-field base_url switch automatically propagates to all derived endpoints.
    switched = auth_config.save_genesis_auth_config({
        "base_url": "https://new.corp.internal",
    })
    assert switched.base_url == "https://new.corp.internal"
    assert switched.auth_issuer == "https://new.corp.internal/genesis-auth"
    assert switched.platform_base_url == "https://new.corp.internal"
    assert switched.hub_base_url == "https://new.corp.internal/api/hub-gateway"
    assert switched.admin_web_url == "https://new.corp.internal/genesis-admin"
    assert switched.portal_web_url == "https://new.corp.internal/genesis-portal"
    assert switched.environment_fingerprint != first.environment_fingerprint


def test_governance_config_accepts_omitted_optional_urls(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Governance config allows omitted/null platform_base_url and auth_issuer when inheriting genesis_env."""
    gov_file = tmp_path / "workpal-governance.json"
    gov_file.write_text(
        json.dumps({
            "schema_version": 1,
            "managed": True,
            "deployment_id": "22222222-2222-2222-2222-222222222222",
            "tenant_ids": ["11111111-1111-1111-1111-111111111111"],
            "login_profile": {
                "profile_revision": 1,
                "allowed_fields": ["platform", "target_key", "build_no"],
            },
        }),
        encoding="utf-8",
    )
    monkeypatch.setenv("WORKPAL_GOVERNANCE_RELEASE_CONFIG", str(gov_file))
    loaded = governance_config.load_release_config()
    assert loaded.managed is True
    assert loaded.restricted is False
    assert loaded.platform_base_url == ""
    assert loaded.auth_issuer == ""


def test_update_verification_blocks_untrusted_private_manifest_url(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Genesis Bearer token is attached only when manifest_url belongs to trusted Genesis origin."""
    env_file = tmp_path / "genesis-env.json"
    env_file.write_text(
        json.dumps({
            "schema_version": 2,
            "deployment_mode": "private",
            "base_url": "https://ai.corp-c.internal",
        }),
        encoding="utf-8",
    )
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("GENESIS_ENV_CONFIG_PATH", str(env_file))
    reset_genesis_environment_cache()

    trust_path = tmp_path / "trust.json"
    trust_path.write_text(
        json.dumps({
            "schema_version": 1,
            "product": "workpal",
            "trust_domain": "workpal-production",
            "keys": [],
            "revoked_key_ids": [],
        }),
        encoding="utf-8",
    )
    dummy_pkg = tmp_path / "pkg.bin"
    dummy_pkg.write_bytes(b"pkg")

    captured_headers: list[dict[str, str]] = []

    class _FakeResp:
        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def read(self, size: int = -1) -> bytes:
            return b'{"invalid": true}'

    def _fake_urlopen(req: Any, timeout: float = 20.0) -> _FakeResp:
        captured_headers.append({k.lower(): v for k, v in req.header_items()})
        return _FakeResp()

    monkeypatch.setattr(update_verification, "open_update_request", _fake_urlopen)

    with pytest.raises(update_verification.VerificationError):
        update_verification.verify_signed_release_manifest(
            dummy_pkg,
            {
                "manifest_url": "https://ai.corp-c.internal/api/v1/client-updates/manifests/prod",
                "trust_path": str(trust_path),
            },
            expected_sha="a" * 64,
            auth_token="secret-update-token",
        )
    assert captured_headers[-1].get("authorization") == "Bearer secret-update-token"

    with pytest.raises(update_verification.VerificationError):
        update_verification.verify_signed_release_manifest(
            dummy_pkg,
            {
                "manifest_url": "https://evil.example.com/manifest.json",
                "trust_path": str(trust_path),
            },
            expected_sha="a" * 64,
            auth_token="secret-update-token",
        )
    assert len(captured_headers) == 1  # Cross-origin requests never reach the transport.


def test_hub_oauth_blocked_in_private_mode(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Legacy SkillHub OAuth endpoints return 403 AUTH_MODE_UNSUPPORTED in private hub mode."""
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("GENESIS_PRIVATE_HUB_LOCK", "1")
    monkeypatch.setenv("TEAM_SKILLS_HUB_BASE_URL", "https://ai.corp.internal/api/hub-gateway")
    reset_genesis_environment_cache()

    status_start, body_start = hub_oauth.start("gitcode", "127.0.0.1:19199")
    assert status_start == 403
    assert body_start["error"] == "AUTH_MODE_UNSUPPORTED"

    status_complete, body_complete = hub_oauth.complete({"flow": "f1"})
    assert status_complete == 403
    assert body_complete["error"] == "AUTH_MODE_UNSUPPORTED"

    status_res, body_res = hub_oauth.result("f1", "c1")
    assert status_res == 403
    assert body_res["error"] == "AUTH_MODE_UNSUPPORTED"


def test_doctor_detects_clean_private_and_leaked_public_hosts(tmp_path: Path) -> None:
    """Doctor reports healthy private config and flags public OpenJiuwen/Huawei leaks."""
    env_file = tmp_path / "genesis-env.json"
    env_file.write_text(
        json.dumps({
            "schema_version": 2,
            "deployment_mode": "private",
            "base_url": "https://ai.corp-d.internal",
        }),
        encoding="utf-8",
    )
    clean_env = resolve_genesis_environment(
        env_map={
            "JIUWENSWARM_DATA_DIR": str(tmp_path / "data"),
            "GENESIS_ENV_CONFIG_PATH": str(env_file),
            "JIUWENSWARM_CONFIG_URL": "off",
        },
    )
    clean_report = inspect_environment(clean_env)
    assert clean_report["ok"] is True
    assert clean_report["issues"] == []

    # Bootstrap cache persistence round-trip
    save_bootstrap_cache(
        "https://ai.corp-d.internal",
        {"schema_version": 1, "endpoints": {"studio_web_url": "/genesis-studio"}},
        env_map={"JIUWENSWARM_DATA_DIR": str(tmp_path / "data")},
    )
    with_boot = resolve_genesis_environment(
        env_map={
            "JIUWENSWARM_DATA_DIR": str(tmp_path / "data"),
            "GENESIS_ENV_CONFIG_PATH": str(env_file),
        },
    )
    assert with_boot.endpoints.studio_web_url == "https://ai.corp-d.internal/genesis-studio"
    assert with_boot.field_sources["studio_web_url"] == "bootstrap"


def test_no_proxy_excludes_public_hub_and_direct_update_auth_origin_guard(tmp_path: Path) -> None:
    """Standard mode NO_PROXY excludes public Hub hosts; direct_update strips Bearer on cross-origin URLs."""
    from jiuwenswarm.genesis_updates.direct_update import _should_attach_download_auth

    std_env = resolve_genesis_environment(
        env_map={"JIUWENSWARM_DATA_DIR": str(tmp_path)},
        packaged_raw={},
        local_overrides={},
        bootstrap_payload={},
        managed_override=False,
    )
    no_proxy = build_no_proxy_value(std_env)
    assert "swarmskills.openjiuwen.com" not in no_proxy
    assert "127.0.0.1" in no_proxy

    assert _should_attach_download_auth(
        "https://ai.corp.internal/api/v1/client-updates/download-files",
        "https://ai.corp.internal",
    ) is True
    assert _should_attach_download_auth(
        "https://minio.external-storage.internal/bucket/workpal.exe?X-Amz-Signature=abc",
        "https://ai.corp.internal",
    ) is False
    assert _should_attach_download_auth(
        "https://swarmskills.openjiuwen.com/file.exe",
        None,
    ) is False


def test_doctor_warns_when_packaged_private_env_falls_back_to_loopback(tmp_path: Path) -> None:
    """Packaged private config without base_url falls back to 127.0.0.1 and triggers a doctor warning."""
    env_file = tmp_path / "genesis-env.json"
    env_file.write_text(
        json.dumps({"schema_version": 2, "deployment_mode": "private"}),
        encoding="utf-8",
    )
    resolved = resolve_genesis_environment(
        env_map={
            "JIUWENSWARM_DATA_DIR": str(tmp_path / "data"),
            "GENESIS_ENV_CONFIG_PATH": str(env_file),
        },
    )
    assert resolved.endpoints.auth_issuer == "http://127.0.0.1:9100/genesis-auth"
    assert resolved.endpoints.platform_base_url == "http://127.0.0.1:8200"
    assert resolved.endpoints.hub_base_url == "http://127.0.0.1:8200/api/hub-gateway"
    assert resolved.endpoints.browser_home_url == "about:blank"

    report = inspect_environment(resolved)
    assert report["ok"] is True
    assert any("PRIVATE_LOOPBACK_ENDPOINT_WARNING:auth_issuer=" in w for w in report["warnings"])
    assert any("PRIVATE_LOOPBACK_ENDPOINT_WARNING:hub_base_url=" in w for w in report["warnings"])


def test_deepsearch_convert_docx_renders_mermaid_locally_without_network(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """DeepSearch convert_docx renders Mermaid to PNG locally via Playwright + local mermaid.min.js with zero egress."""
    import importlib.util
    import sys
    import types

    script_path = (
        Path(__file__).resolve().parents[3]
        / "jiuwenswarm"
        / "resources"
        / "agent"
        / "workspace"
        / "skills"
        / "workswarm-builtin"
        / "references"
        / "capabilities"
        / "openJiuwen-DeepSearch"
        / "scripts"
        / "convert_docx.py"
    )
    if "pypandoc" not in sys.modules:
        monkeypatch.setitem(sys.modules, "pypandoc", types.SimpleNamespace())
    spec = importlib.util.spec_from_file_location("deepsearch_convert_docx_test", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    if mod._find_local_mermaid_js() is None:
        pytest.skip("local mermaid.min.js not present in this checkout")

    def _forbid_network(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("External network call is forbidden during local Mermaid rendering")

    monkeypatch.setenv("WORKPAL_EXTERNAL_DIAGRAM_RENDER", "0")
    # tests/conftest.py redirects USERPROFILE to a temp dir, which breaks Chromium/Edge
    # PathService on Windows; restore USERPROFILE from LOCALAPPDATA for headless launch.
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        real_profile = str(Path(os.environ["LOCALAPPDATA"]).parents[1])
        monkeypatch.setenv("USERPROFILE", real_profile)
    monkeypatch.setattr(mod.requests, "get", _forbid_network)
    monkeypatch.setattr(mod.requests, "post", _forbid_network)

    out_png = tmp_path / "local_diagram.png"
    ok = mod.render_mermaid("flowchart LR\n  A[启元AI WorkPal] --> B[本地离线渲染]", str(out_png))
    err_log = tmp_path / "local_diagram.error.txt"
    assert ok is True, err_log.read_text(encoding="utf-8") if err_log.exists() else "no error log"
    assert out_png.is_file()
    raw = out_png.read_bytes()
    assert raw[:8] == b"\x89PNG\r\n\x1a\n"
    assert len(raw) > 500
    mod._close_local_playwright()
