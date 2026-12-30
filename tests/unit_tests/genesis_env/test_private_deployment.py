"""Regression coverage for WorkPal launch, market policy and update transport."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import threading
import urllib.error
import urllib.request
from unittest.mock import patch

import certifi
import httpx
import pytest

from jiuwenswarm.genesis_env.bridge import apply_compat_env_to_process
from jiuwenswarm.genesis_env.loader import load_genesis_environment, save_bootstrap_cache
from jiuwenswarm.genesis_env.schema import GenesisEnvError
from jiuwenswarm.genesis_platform_hub import PrivateHubPolicyError, resolve_base_url
from jiuwenswarm.genesis_updates.transport import open_update_request
from scripts.bundle_genesis_env import bundle_environment


@pytest.fixture
def private_env(tmp_path: Path):
    base = {key: value for key, value in os.environ.items()
            if not key.startswith(("GENESIS_", "WORKPAL_", "TEAM_SKILLS_HUB_"))}
    with patch.dict(os.environ, {
        **base,
        "JIUWENSWARM_DATA_DIR": str(tmp_path),
        "GENESIS_BASE_URL": "https://platform.example.test",
        "GENESIS_DEPLOYMENT_MODE": "private",
        "GENESIS_ALLOW_PUBLIC_EGRESS": "1",
        "NO_PROXY": "*",
    }, clear=True):
        yield


def test_gateway_reload_preserves_policy(private_env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_gateway import dotenv_early
    from jiuwenswarm.channels.desktop.gateway_entry import configure_gateway_environment

    monkeypatch.setattr(dotenv_early, "DEPLOY_PRESERVED_ENV_KEYS", dotenv_early.DEPLOY_PRESERVED_ENV_KEYS)
    monkeypatch.setattr(dotenv_early, "parse_dotenv_early", lambda: None)
    workspace = tmp_path / "gateway.env"
    workspace.write_text("GENESIS_DEPLOYMENT_MODE=private\n", encoding="utf-8")
    monkeypatch.setattr("agent_gateway.common.paths.get_env_file", lambda: workspace)
    os.environ.pop("GENESIS_DEPLOYMENT_MODE")
    calls = []

    def fake_get(self, url, **kwargs):
        calls.append(url)
        return httpx.Response(200, json={"schema_version": 1, "endpoints": {"hub_gateway_base": "/market"}})

    monkeypatch.setattr(httpx.Client, "get", fake_get)
    os.environ["GENESIS_ALLOW_PRIVATE_HTTP"] = "0"
    configure_gateway_environment()
    assert calls == ["https://platform.example.test/api/v1/workpal/bootstrap"]
    stale = tmp_path / ".env"
    stale.write_text(
        "TEAM_SKILLS_HUB_BASE_URL=https://swarmskills.openjiuwen.com\n"
        "GENESIS_ALLOW_PRIVATE_HTTP=1\nIMPORT_LOCAL_ALLOWED_DOWNLOAD_HOSTS=*.obs.*.myhuaweicloud.com\n"
        "JIUWENSWARM_CONFIG_URL=https://aigw.openjiuwen.com\nWORKPAL_UPDATES_ISOLATION=0\n",
        encoding="utf-8",
    )
    dotenv_early.load_dotenv_runtime(stale)
    from agent_gateway.auth.remote_config import config_url

    assert config_url() == ""
    assert os.environ["TEAM_SKILLS_HUB_BASE_URL"] == "https://platform.example.test/market"
    assert os.environ["GENESIS_ALLOW_PRIVATE_HTTP"] == "0"
    assert "myhuaweicloud" not in os.environ["IMPORT_LOCAL_ALLOWED_DOWNLOAD_HOSTS"]
    assert os.environ["JIUWENSWARM_CONFIG_URL"] == "off"
    assert os.environ["WORKPAL_UPDATES_ISOLATION"] == "1"
    assert load_genesis_environment(strict=True).network.allow_public_egress


def test_other_process_refresh_is_observed(private_env) -> None:
    apply_compat_env_to_process()
    first = load_genesis_environment(strict=True)
    save_bootstrap_cache(first.base_url, {"schema_version": 1, "endpoints": {"hub_gateway_base": "/new-hub"}})
    assert resolve_base_url() == first.base_url + "/new-hub"


@pytest.mark.parametrize("value", ["not-present", "{", '{"deployment_mode":"privte"}'])
def test_bad_config_stops_startup(private_env, tmp_path: Path, value: str) -> None:
    from jiuwenswarm.dotenv_early import load_dotenv_runtime

    path = tmp_path / "genesis-env.json"
    if value != "not-present":
        path.write_text(value, encoding="utf-8")
    os.environ["GENESIS_ENV_CONFIG_PATH"] = str(path)
    with pytest.raises(GenesisEnvError):
        load_dotenv_runtime(tmp_path / ".env")
    assert os.environ["JIUWENSWARM_CONFIG_URL"] == "off"


def test_relative_ca_staged_and_revalidated(private_env, tmp_path: Path) -> None:
    src = tmp_path / "source.json"
    output = tmp_path / "app"
    output.mkdir()
    src.write_text(json.dumps({"schema_version": 2, "deployment_mode": "private",
                               "network": {"ca_bundle_path": "ca.pem"}}), encoding="utf-8")
    (tmp_path / "ca.pem").write_bytes(Path(certifi.where()).read_bytes())
    bundle_environment(src, output)
    os.environ["GENESIS_ENV_CONFIG_PATH"] = str(output / "genesis-env.json")
    assert (output / "genesis-env.required").is_file()
    apply_compat_env_to_process()
    assert Path(os.environ["REQUESTS_CA_BUNDLE"]).is_file()
    load_genesis_environment(strict=True)
    (output / "genesis-ca.pem").write_text("-----BEGIN CERTIFICATE-----\nbroken", encoding="ascii")
    with pytest.raises(GenesisEnvError):
        apply_compat_env_to_process()


@pytest.mark.parametrize("base", [
    "https://hub.openjiuwen.com", "https://bucket.obs.cn.myhuaweicloud.com",
    "http://119.8.233.112:8080", "http://platform.example.test",
])
def test_private_hub_policy_ignores_legacy_http(private_env, base: str) -> None:
    os.environ["TEAM_SKILLS_HUB_ALLOW_INSECURE_HTTP"] = "true"
    os.environ["GENESIS_HUB_BASE_URL"] = base
    with pytest.raises(GenesisEnvError):
        apply_compat_env_to_process()


@pytest.mark.asyncio
async def test_market_lock_includes_import_and_direct_rpc(private_env) -> None:
    from jiuwenswarm.server.runtime.marketplace.hub_client import HubClient
    from jiuwenswarm.server.runtime.marketplace.hub_package_downloader import HubDownloadError, HubPackageDownloader
    from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager

    client = HubClient(base_url="https://swarmskills.openjiuwen.com")
    assert client.base_url == client.transport.base_url == "https://platform.example.test/api/hub-gateway"
    assert client._normalize_icon_uri("/logo") == "https://platform.example.test/logo"
    assert client._normalize_icon_uri("https://bucket.obs.cn.myhuaweicloud.com/old.png") == ""
    with pytest.raises(HubDownloadError):
        HubPackageDownloader(allowed_download_hosts=("*.obs.*.myhuaweicloud.com",)).assert_download_url_allowed(
            "https://bucket.obs.cn.myhuaweicloud.com/package.zip",
        )

    os.environ["IMPORT_LOCAL_ALLOWED_DOWNLOAD_HOSTS"] = "*.obs.*.myhuaweicloud.com"
    assert resolve_base_url("https://swarmskills.openjiuwen.com") == "https://platform.example.test/api/hub-gateway"
    with pytest.raises(PrivateHubPolicyError):
        resolve_base_url("https://unconfigured.example.test")
    with pytest.raises(RuntimeError):
        SkillManager._assert_import_local_download_url_allowed("https://bucket.obs.cn.myhuaweicloud.com/skill.zip")
    with pytest.raises(RuntimeError):
        SkillManager._assert_team_skills_hub_download_url_allowed("http://platform.example.test/skill.zip")
    manager = object.__new__(SkillManager)
    for action in ("clawhub_search", "clawhub_download", "skillnet_search", "skillnet_install", "skillnet_evaluate"):
        result = await getattr(manager, "handle_skills_" + action)({})
        assert result == {"success": False, "detail_key": "skills.thirdPartySourceDisabled"}


def test_no_token_redirect_on_real_loopback(private_env) -> None:
    requests = []

    class Redirect(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            requests.append((self.command, self.path, self.headers.get("Authorization")))
            self.send_response(302 if self.path == "/manifest" else 200)
            self.send_header("Location", "/other")
            self.end_headers()

        do_POST = do_GET

    with HTTPServer(("127.0.0.1", 0), Redirect) as server:
        origin = f"http://127.0.0.1:{server.server_port}"
        os.environ["GENESIS_BASE_URL"] = origin
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for method in ("GET", "POST"):
                req = urllib.request.Request(origin + "/manifest", headers={"Authorization": "Bearer demo"}, method=method)
                with pytest.raises(urllib.error.HTTPError) as exc:
                    open_update_request(req, timeout=2)
                assert exc.value.code == 302
                exc.value.close()
            with pytest.raises(ValueError, match="UNTRUSTED_UPDATE_ENDPOINT"):
                open_update_request(urllib.request.Request("https://other.example.test/manifest"), timeout=2)
            from tuf.api.exceptions import DownloadHTTPError
            from jiuwenswarm.genesis_updates.tuf_verifier import _PrivateUpdateFetcher

            with pytest.raises(DownloadHTTPError) as tuf_error:
                list(_PrivateUpdateFetcher().fetch(origin + "/manifest"))
            assert tuf_error.value.status_code == 302
        finally:
            server.shutdown()
            thread.join(timeout=2)
    assert requests == [("GET", "/manifest", "Bearer demo"), ("POST", "/manifest", "Bearer demo"), ("GET", "/manifest", None)]
