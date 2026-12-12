# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Verify JiuwenMemory SDK tools and the HTTP Portal in an isolated frozen backend."""

import argparse
import asyncio
import json
import logging
import os
import sys
import traceback
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit, urlunsplit
from urllib.request import ProxyHandler, Request, build_opener


def verify_memory_portal(url: str | None) -> None:
    """Load the loopback page and exchange its one-time launch token."""
    page = urlsplit(url or "")
    if page.scheme != "http" or page.hostname != "127.0.0.1" or not page.port:
        raise RuntimeError("JiuwenMemory Portal did not issue a loopback launch link")
    token = parse_qs(page.fragment).get("access", [""])[0]
    if not token:
        raise RuntimeError("JiuwenMemory Portal launch link is missing its access token")
    authority = f"127.0.0.1:{page.port}"
    origin = urlunsplit(("http", authority, "", "", ""))
    page_url = urlunsplit(("http", authority, page.path, page.query, ""))
    bootstrap_url = urlunsplit(("http", authority, "/portal/api/bootstrap", "", ""))
    opener = build_opener(ProxyHandler({}))
    request = Request(
        bootstrap_url,
        data=json.dumps({"token": token, "embedded": True}).encode(),
        headers={"Content-Type": "application/json", "Origin": origin, "X-Memory-Portal-Browser": "1"},
    )
    try:
        with opener.open(page_url, timeout=10) as response:
            if response.status != 200 or response.headers.get_content_type() != "text/html" or not response.read(1):
                raise RuntimeError("JiuwenMemory Portal did not serve its entry page")
        with opener.open(request, timeout=10) as response:
            session = json.load(response)
            if response.status != 200 or not isinstance(session, dict) or not session.get("session_token"):
                raise RuntimeError("JiuwenMemory Portal did not accept its launch token")
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise RuntimeError("JiuwenMemory Portal returned an invalid bootstrap response") from exc
    except OSError as exc:
        raise RuntimeError("JiuwenMemory Portal HTTP request failed") from exc


async def verify_memory_runtime(root: Path, *, check_portal: bool = False) -> None:
    """Assemble the real provider without sending model requests or ingesting media."""
    from jiuwen_memory_adapter.jiuwenswarm.agent_memory_provider import AgentMemoryMemoryProvider
    from jiuwenswarm.agents.harness.common.memory.jiuwen_rail_builder import _build_security_provider

    supports_portal = hasattr(AgentMemoryMemoryProvider, "open_portal")
    if check_portal and not supports_portal:
        logging.warning("Skipping HTTP Portal check because the bundled JiuwenMemory SDK lacks Portal support")
    verify_portal = check_portal and supports_portal

    for video in (False, True):
        profile_root = root / ("video" if video else "text")
        profile_root.mkdir()
        settings = {
            "watch_document": False,
            "llm_base_url": "http://127.0.0.1:9/v1",
            "llm_api_key": "bundle-check",
            "embedder_base_url": "http://127.0.0.1:9/v1",
            "embedder_api_key": "bundle-check",
        }
        if video:
            settings.update({
                "local_media_roots": [{
                    "scope": {"org": "local", "user": "bundle-check"},
                    "root": str(profile_root),
                }],
                "asr_base_url": "http://127.0.0.1:9/v1",
                "asr_model": "bundle-check",
                "asr_api_key": "bundle-check",
                "video_base_url": "http://127.0.0.1:9/v1",
                "video_model": "bundle-check",
                "video_api_key": "bundle-check",
            })
        portal_options = {}
        if supports_portal:
            portal_options["portal"] = {"enabled": verify_portal and not video}
        provider = AgentMemoryMemoryProvider(
            user_id="bundle-check",
            security_provider=_build_security_provider("local", "bundle-check"),
            config_dict={
                "globals": settings,
                "markdown_store": {"default": {"target": "local", "params": {
                    "root": str(profile_root / "markdown"),
                }}},
            },
            **portal_options,
        )
        try:
            await provider.initialize(scope_id="local", session_id="bundle-check")
            if not provider.is_initialized:
                raise RuntimeError("JiuwenMemory SDK provider did not initialize")
            names = {schema["name"] for schema in provider.get_tool_schemas()}
            required = {"agent_memory_search", "agent_memory_conclude", "agent_memory_read_md_file"}
            if not required <= names:
                raise RuntimeError(f"Missing memory tools: {sorted(required - names)}")
            video_tools = {"agent_memory_video_submit", "agent_memory_video_status"}
            if video and not video_tools <= names:
                raise RuntimeError(f"Missing video memory tools: {sorted(video_tools - names)}")
            if not video and video_tools & names:
                raise RuntimeError("Video tools registered without a video profile")
            if verify_portal and not video:
                await asyncio.to_thread(verify_memory_portal, await provider.open_portal())
        finally:
            await provider.shutdown()


def run_isolated(executable: Path) -> int:
    """Set private paths before the executable imports user configuration."""
    if __package__:
        from .verify_frozen_script import run_frozen_script
    else:
        from verify_frozen_script import run_frozen_script

    model_prefixes = ("JIUWEN_MEMORY_", "EMBED_")
    env = {key: value for key, value in os.environ.items() if not key.startswith(model_prefixes)}
    return run_frozen_script(executable, Path(__file__), "JiuwenMemory", environment=env)


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if getattr(sys, "frozen", False):
        try:
            # Check the HTTP entry's flat imports even when the SDK hosts Portal directly.
            import_module("jiuwen_memory_entry.http_server.__main__")
            with TemporaryDirectory(prefix="memory-profile-check-") as directory:
                asyncio.run(verify_memory_runtime(Path(directory), check_portal=True))
        except Exception:
            # Third-party imports can replace stderr and the exception hook.
            # Preserve diagnostics for the launcher independently of logging.
            root = Path(os.environ.get("JIUWENSWARM_DATA_DIR", os.getcwd()))
            (root / "memory-bundle-check.log").write_text(traceback.format_exc(), encoding="utf-8")
            return 1
        logging.info("JiuwenMemory frozen bundle verification passed")
        return 0
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--executable", required=True, type=Path)
    return run_isolated(parser.parse_args().executable)


if __name__ == "__main__":
    raise SystemExit(main())
