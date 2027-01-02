"""MCP stdio step executor & bounded LLM self-heal resolver for AutomationSkillRunner."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import queue
import re
import subprocess
import threading
import time
from typing import Any, Callable
from urllib.parse import urlparse

from jiuwenswarm.agents.harness.common.electron_sideview import (
    FORCE_MANAGED_ENV,
    electron_spawn_host_stale,
    load_electron_browser_endpoints,
)

logger = logging.getLogger(__name__)

_MCP_CALL_TIMEOUT_S = 20.0
_WRAPPER_PATH = (
    Path(__file__).resolve().parent.parent
    / "channels"
    / "desktop"
    / "electron"
    / "target_mcp_wrapper.cjs"
)
_BROWSER_ENV_KEYS = frozenset({
    "APPDATA", "COMSPEC", "ELECTRON_RUN_AS_NODE", "HOME", "LOCALAPPDATA", "PATH", "PATHEXT",
    "SYSTEMDRIVE", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR", "USERPROFILE", "WINDIR",
    "JIUWENSWARM_DATA_DIR", "PLAYWRIGHT_MCP_CDP_ENDPOINT", "PLAYWRIGHT_MCP_CDP_TIMEOUT",
    "PLAYWRIGHT_MCP_DIAGNOSTIC_LOG", "PLAYWRIGHT_MCP_TARGET_RESOLVER", "PLAYWRIGHT_MCP_TARGET_RESOLVER_TOKEN",
})


def resolve_workbench_browser_launch(
    *,
    app_id: str,
    tab_id: str | None = None,
    exec_mode: str = "guided_auto",
    auto_open: bool = True,
    allowed_origins: list[str] | None = None,
    wrapper_path: Path = _WRAPPER_PATH,
    require_discovery_opt_in: bool = True,
) -> tuple[list[str], dict[str, str]] | None:
    """Resolve a Workbench subprocess without changing the agent server environment."""
    env = dict(os.environ)
    workbench_local = not require_discovery_opt_in
    if env.get(FORCE_MANAGED_ENV, "").strip().lower() in {"1", "true", "yes", "on"}:
        return None
    if not workbench_local and env.get("BROWSER_DRIVER", "").strip().lower() not in {"", "remote"}:
        return None

    if workbench_local:
        # Workbench targets belong to the Electron tab strip. Do not inherit the
        # Task Space browser driver or resolver, which may be managed/extension
        # and cannot lease these WebContents. Use the Electron-owned endpoints.
        if env.get("JIUWENSWARM_ELECTRON", "").strip() == "1":
            # Electron-spawned services receive authoritative endpoints directly,
            # unless the spawning Electron host has exited (e.g. a resident Worker
            # reattached by a newer Electron instance): refresh from the live
            # discovery file while keeping non-endpoint env like diagnostic log.
            command = env.get("PLAYWRIGHT_MCP_COMMAND", "").strip()
            try:
                args = json.loads(env.get("PLAYWRIGHT_MCP_ARGS") or "[]")
                direct_env = json.loads(env.get("PLAYWRIGHT_MCP_ENV_JSON") or "{}")
            except ValueError:
                args, direct_env = [], {}
            if isinstance(direct_env, dict):
                env.update({str(key): str(value) for key, value in direct_env.items()})
            if electron_spawn_host_stale(env):
                discovered = load_electron_browser_endpoints(
                    require_opt_in=False,
                    ignore_driver_mode=True,
                )
                if not discovered:
                    return None
                command = str(discovered.get("mcp_command") or "").strip()
                args = discovered.get("mcp_args")
                discovered_env = discovered.get("env_json")
                if isinstance(discovered_env, dict):
                    env.update({str(key): str(value) for key, value in discovered_env.items()})
                env["PLAYWRIGHT_MCP_CDP_ENDPOINT"] = str(discovered.get("cdp_endpoint") or "")
                env["PLAYWRIGHT_MCP_TARGET_RESOLVER"] = str(discovered.get("target_resolver") or "")
            if not env.get("PLAYWRIGHT_MCP_CDP_ENDPOINT", "").strip() or not env.get(
                "PLAYWRIGHT_MCP_TARGET_RESOLVER", "",
            ).strip():
                return None
        else:
            discovered = load_electron_browser_endpoints(
                require_opt_in=False,
                ignore_driver_mode=True,
            )
            if not discovered:
                return None
            command = str(discovered.get("mcp_command") or "").strip()
            args = discovered.get("mcp_args")
            discovered_env = discovered.get("env_json")
            if isinstance(discovered_env, dict):
                env.update({str(key): str(value) for key, value in discovered_env.items()})
            env["PLAYWRIGHT_MCP_CDP_ENDPOINT"] = str(discovered.get("cdp_endpoint") or "")
            env["PLAYWRIGHT_MCP_TARGET_RESOLVER"] = str(discovered.get("target_resolver") or "")
    else:
        command = env.get("PLAYWRIGHT_MCP_COMMAND", "").strip()
        try:
            args = json.loads(env.get("PLAYWRIGHT_MCP_ARGS") or "[]")
            extra_env = json.loads(env.get("PLAYWRIGHT_MCP_ENV_JSON") or "{}")
        except ValueError:
            args, extra_env = [], {}
        if isinstance(extra_env, dict):
            env.update({str(key): str(value) for key, value in extra_env.items()})

        if not env.get("PLAYWRIGHT_MCP_TARGET_RESOLVER", "").strip():
            discovered = load_electron_browser_endpoints(require_opt_in=require_discovery_opt_in)
            if discovered:
                command = str(discovered.get("mcp_command") or "").strip()
                args = discovered.get("mcp_args")
                discovered_env = discovered.get("env_json")
                if isinstance(discovered_env, dict):
                    env.update({str(key): str(value) for key, value in discovered_env.items()})
                env["PLAYWRIGHT_MCP_CDP_ENDPOINT"] = str(discovered.get("cdp_endpoint") or "")
                env["PLAYWRIGHT_MCP_TARGET_RESOLVER"] = str(discovered.get("target_resolver") or "")

    if not env.get("PLAYWRIGHT_MCP_CDP_ENDPOINT", "").strip() or not env.get(
        "PLAYWRIGHT_MCP_TARGET_RESOLVER", "",
    ).strip():
        return None
    cmd = [command, *map(str, args)] if command and isinstance(args, list) and args else ["node", str(wrapper_path)]
    env = {key: value for key, value in env.items() if key.upper() in _BROWSER_ENV_KEYS}
    env["PLAYWRIGHT_MCP_SESSION_ID"] = f"workbench:{tab_id or app_id or 'default'}"
    if tab_id is not None:
        env["WORKBENCH_EXPECTED_APP_ID"] = app_id
    env["WORKBENCH_ACTION_POLICY"] = exec_mode
    if exec_mode == "guided_auto":
        env["WORKBENCH_SAFE_INTERACTIVE_PAGER"] = "1"
    env["PLAYWRIGHT_MCP_AUTO_OPEN"] = "1" if auto_open and tab_id is None else "0"
    if allowed_origins:
        env["WORKBENCH_ALLOWED_ORIGINS"] = ",".join(allowed_origins)
    return cmd, env


def is_electron_mcp_available() -> bool:
    """Return whether the Workbench Electron target resolver is configured."""
    return resolve_workbench_browser_launch(app_id="") is not None


class McpStdioStepExecutor:
    """Standard JSON-RPC stdio client driving target_mcp_wrapper.cjs for deterministic skill replay."""

    def __init__(
        self,
        *,
        app_id: str,
        tab_id: str | None = None,
        exec_mode: str = "guided_auto",
        require_discovery_opt_in: bool = True,
        verify_navigation: bool = False,
        identity_dir: Path | None = None,
        allowed_origins: list[str] | None = None,
        auto_open: bool = True,
        wrapper_path: Path | None = None,
    ) -> None:
        self.app_id = str(app_id or "").strip()
        self.tab_id = tab_id
        self.exec_mode = exec_mode
        self.require_discovery_opt_in = require_discovery_opt_in
        self.verify_navigation = verify_navigation
        self.identity_dir = identity_dir
        self._observed_requests: dict[tuple[str, str], str] = {}
        self.allowed_origins = [o.lower() for o in (allowed_origins or []) if o]
        self.auto_open = auto_open
        self.wrapper_path = wrapper_path or _WRAPPER_PATH
        self._proc: subprocess.Popen[str] | None = None
        self._stdout_queue: queue.Queue[str | None] = queue.Queue()
        self._reader_thread: threading.Thread | None = None
        self._req_id = 0

    def _resolve_command_and_env(self) -> tuple[list[str], dict[str, str]]:
        launch = resolve_workbench_browser_launch(
            app_id=self.app_id,
            tab_id=self.tab_id,
            exec_mode=self.exec_mode,
            require_discovery_opt_in=self.require_discovery_opt_in,
            auto_open=self.auto_open,
            allowed_origins=self.allowed_origins,
            wrapper_path=self.wrapper_path,
        )
        if launch is None:
            raise RuntimeError("Workbench Electron target resolver unavailable")
        return launch

    def _ensure_started(self) -> subprocess.Popen[str]:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        cmd, env = self._resolve_command_and_env()
        if self.identity_dir is not None:
            env = {**env, "WORKBENCH_IDENTITY_DIR": str(self.identity_dir)}
        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env=env,
        )
        self._stdout_queue = queue.Queue()
        proc_ref = self._proc

        def _pump_stdout() -> None:
            try:
                assert proc_ref.stdout is not None
                for raw_line in proc_ref.stdout:
                    self._stdout_queue.put(raw_line)
            finally:
                self._stdout_queue.put(None)

        self._reader_thread = threading.Thread(target=_pump_stdout, daemon=True)
        self._reader_thread.start()
        # Perform standard MCP initialize handshake.
        self._rpc("initialize", {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "workpal-automation-runner", "version": "1.0.0"},
        })
        return self._proc

    def _rpc(self, method: str, params: dict[str, Any], timeout_s: float = _MCP_CALL_TIMEOUT_S) -> dict[str, Any]:
        proc = self._proc
        if proc is None or proc.stdin is None or proc.stdout is None:
            raise RuntimeError("MCP stdio subprocess is not running")
        self._req_id += 1
        req_id = self._req_id
        payload = {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}
        proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        proc.stdin.flush()

        deadline = time.monotonic() + timeout_s
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"MCP RPC timeout waiting for {method}")
            try:
                line = self._stdout_queue.get(timeout=remaining)
            except queue.Empty as exc:
                raise TimeoutError(f"MCP RPC timeout waiting for {method}") from exc
            if line is None:
                raise RuntimeError("MCP stdio transport closed unexpectedly")
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if msg.get("id") == req_id:
                return msg

    def close(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except OSError:
            pass
        try:
            proc.terminate()
            proc.wait(timeout=3)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def __call__(
        self,
        step: dict[str, Any],
        locator: dict[str, Any],
        manifest: dict[str, Any],
    ) -> dict[str, Any]:
        op = str(step.get("op") or "").strip().lower()
        if self.verify_navigation and op not in {"navigate", "wait_for", "capture_api"}:
            return {"ok": False, "status": "requires_human_confirmation"}
        target = ""
        if op in {"click", "fill", "select"}:
            if locator.get("test_id"):
                target = f"[data-testid={json.dumps(str(locator['test_id']), ensure_ascii=False)}]"
            elif locator.get("css_hint"):
                target = str(locator["css_hint"]).strip()
            elif locator.get("aria_label"):
                target = f"[aria-label={json.dumps(str(locator['aria_label']), ensure_ascii=False)}]"
            elif locator.get("text"):
                target = f":text-is({json.dumps(str(locator['text']), ensure_ascii=False)})"
            if not target:
                return {"ok": False, "status": "locator_not_found", "error": "技能步骤缺少可重新定位的选择器"}
        if op == "navigate":
            target_url = str(step.get("url") or "").strip()
            parsed = urlparse(target_url)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                return {"ok": False, "status": "error", "error": f"非法跳转 URL: {target_url}"}
            origin = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
            allowed = self.allowed_origins or [str(o).lower() for o in (manifest.get("allowed_origins") or [])]
            if allowed and origin not in allowed:
                return {"ok": False, "status": "origin_blocked", "error": f"禁止跳转至白名单之外域名: {origin}"}

        try:
            self._ensure_started()
        except Exception as exc:
            return {"ok": False, "status": "executor_error", "error": f"启动 MCP 执行器失败: {exc}"}

        try:
            if op == "navigate":
                if self.verify_navigation:
                    self._observed_requests.clear()
                    response = self._structured_result(self._rpc("tools/call", {
                        "name": "workbench_follow_visible_link", "arguments": {"url": target_url, "accept_current": True},
                    }))
                    if response.get("ok") is not True:
                        return {"ok": False, "status": "navigation_unverified", "error": "未能核实目标页面"}
                    return {"ok": True, "status": "ok"}
                resp = self._rpc("tools/call", {"name": "browser_navigate", "arguments": {"url": step.get("url")}})
            elif op == "click":
                args = {"element": locator.get("name") or step.get("intent") or "", "target": target}
                resp = self._rpc("tools/call", {"name": "browser_click", "arguments": args})
            elif op == "fill":
                args = {
                    "element": locator.get("name") or step.get("intent") or "",
                    "target": target,
                    "text": str(step.get("value") or ""),
                }
                resp = self._rpc("tools/call", {"name": "browser_type", "arguments": args})
            elif op == "select":
                args = {
                    "element": locator.get("name") or step.get("intent") or "",
                    "target": target,
                    "values": [str(step.get("value") or "")],
                }
                resp = self._rpc("tools/call", {"name": "browser_select_option", "arguments": args})
            elif op == "wait_for":
                ms = max(100, min(5000, int(step.get("ms") or 500)))
                if self.verify_navigation:
                    return self._wait_for_response(step, ms)
                resp = self._rpc("tools/call", {"name": "browser_wait_for", "arguments": {"time": ms / 1000.0}})
            elif op in {"capture_api", "fetch_paginated"}:
                keyword = str(locator.get("url_pattern") or "").strip()
                if not keyword:
                    return {"ok": False, "status": "capture_target_missing", "error": "技能缺少接口定位条件"}
                expected = step.get("expected_page_url") if self.verify_navigation else None
                if self.verify_navigation and (not isinstance(expected, str) or not expected
                                               or locator.get("method", "GET") != "GET"):
                    return {"ok": False, "status": "capture_target_unverified"}
                request_id = self._resolve_response(keyword, expected)
                if not request_id:
                    return {"ok": False, "status": "capture_target_unverified", "error": "无法确认唯一的接口响应"}
                arguments = {"req_id": request_id, "fetch_all_pages": op == "fetch_paginated"}
                if self.verify_navigation:
                    arguments["expected_url"] = expected
                    arguments["expected_api_path"] = keyword
                if locator.get("items_path"):
                    arguments["items_path"] = str(locator["items_path"])
                capture = self._structured_result(self._rpc(
                    "tools/call", {"name": "workbench_capture_api", "arguments": arguments},
                ))
                records = capture.get("records")
                coverage = capture.get("coverage")
                if capture.get("ok") is not True or not isinstance(records, list) or not isinstance(coverage, dict):
                    return {"ok": False, "status": "capture_failed", "error": "未读到有效的接口记录"}
                if coverage.get("status") == "partial" or (
                    op == "fetch_paginated" and coverage.get("status") != "complete"
                ):
                    return {"ok": False, "status": "capture_incomplete", "error": "接口数据范围尚未核实，请查看来源或改用正式导出"}
                return {"ok": True, "status": "ok", "records": records, "coverage": coverage}
            elif op == "switch_tab":
                resp = self._rpc(
                    "tools/call",
                    {"name": "workbench_switch_target", "arguments": {"target_id": step.get("tab_id") or ""}},
                )
            else:
                return {"ok": False, "status": "unsupported_op", "error": f"MCP 执行器不支持原语: {op}"}
        except TimeoutError:
            return {"ok": False, "status": "timeout", "error": f"步骤 {op} 执行超时"}
        except Exception as exc:
            return {"ok": False, "status": "error", "error": str(exc)}

        error = resp.get("error")
        if isinstance(error, dict):
            return {"ok": False, "status": "error", "error": str(error.get("message") or "MCP RPC 请求失败")}
        result = resp.get("result")
        if not isinstance(result, dict):
            return {"ok": False, "status": "error", "error": "MCP 响应缺少有效结果"}
        is_error = bool(result and result.get("isError"))
        text_parts = [
            str(c.get("text") or "")
            for c in ((result or {}).get("content") or [])
            if isinstance(c, dict)
        ]
        joined = "\n".join(text_parts).strip()
        if is_error:
            return self._classify_mcp_error(joined, target=target)
        return {"ok": True, "status": "ok", "output": joined[:800]}

    @staticmethod
    def _classify_mcp_error(joined: str, *, target: str = "") -> dict[str, Any]:
        """Classify MCP error using structured prefixes/HTTP status rather than naive '401'/'login' substrings (D11)."""
        if joined.startswith("REQUIRES_HUMAN_CONFIRMATION:"):
            return {"ok": False, "status": "requires_human_confirmation", "error": joined}
        if joined.startswith(("GUIDED_AUTO_POLICY_BLOCKED:", "READ_ONLY_POLICY_BLOCKED:",
                              "SECRET_FIELD_BLOCKED:", "WORKBENCH_FILENAME_REQUIRED:")):
            return {"ok": False, "status": "policy_blocked", "error": joined}
        confirmation = joined.removeprefix("### Error\n").removeprefix("Error: ")
        if target and confirmation == f'"{target}" does not match any elements.':
            return {"ok": False, "status": "locator_not_found", "error": joined}
        if confirmation.startswith("WORKBENCH_TARGET_UNVERIFIED:"):
            return {"ok": False, "status": "locator_not_found", "error": joined}
        if re.search(
            r"(?:^|[\s:(])(?:http\s*401|status\s*[:=]\s*401|401\s+unauthorized|collection_auth_expired|auth_expired|session\s+expired)\b",
            joined,
            re.I,
        ):
            return {"ok": False, "status": "auth_expired", "error": joined}
        if re.search(
            r"(?:^|[\s:(])(?:http\s*403|status\s*[:=]\s*403|403\s+forbidden|permission_denied|access_denied)\b",
            joined,
            re.I,
        ):
            return {"ok": False, "status": "permission_denied", "error": joined}
        if re.search(
            r"\b(?:connectionreseterror|econnrefused|econnreset|target\s+closed|disconnected|network_disconnected)\b",
            joined,
            re.I,
        ):
            return {"ok": False, "status": "transport_disconnected", "error": joined}
        return {"ok": False, "status": "error", "error": joined or "MCP 工具返回错误"}


    def _resolve_response(self, path: str, expected: str | None) -> str | None:
        """Return an exact receipt, an empty string while pending, or None for conflicting evidence."""
        arguments = {"keyword": path}
        if expected:
            if not path.startswith("/") or path.startswith("//") or "#" in path:
                return None
            arguments["expected_url"] = expected
        payload = self._structured_result(self._rpc("tools/call", {
            "name": "workbench_list_apis", "arguments": arguments,
        }))
        apis = payload.get("apis")
        if not isinstance(apis, list) or len(apis) > 1 or payload.get("error"):
            return None
        if not apis:
            return ""
        item = apis[0]
        if not isinstance(item, dict) or not isinstance(item.get("reqId"), str) or not item["reqId"]:
            return None
        if expected:
            if item.get("status") != 200 or item.get("method") != "GET" or item.get("urlPath") != path or item.get("truncated"):
                return None
            if self._observed_requests.setdefault((expected, path), item["reqId"]) != item["reqId"]:
                return None
        return item["reqId"]

    def _wait_for_response(self, step: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
        """Only an observed, exact, current-document response satisfies this condition."""
        expected = step.get("expected_page_url")
        path = step.get("api_url_pattern")
        failure = {"ok": False, "status": "condition_unverified"}
        if not isinstance(expected, str) or not expected or not isinstance(path, str) or not path.startswith("/"):
            return failure
        deadline = time.monotonic() + timeout_ms / 1000
        while time.monotonic() < deadline:
            request_id = self._resolve_response(path, expected)
            if request_id is None or time.monotonic() >= deadline:
                return failure
            if request_id:
                return {"ok": True, "status": "ok"}
            time.sleep(min(0.1, max(0, deadline - time.monotonic())))
        return failure

    @staticmethod
    def _structured_result(response: dict[str, Any]) -> dict[str, Any]:
        result = response.get("result")
        if response.get("error") or not isinstance(result, dict) or result.get("isError"):
            return {}
        content = result.get("content")
        if not isinstance(content, list):
            return {}
        raw = "\n".join(str(item.get("text") or "") for item in content if isinstance(item, dict))
        payload = json.loads(raw) if raw else {}
        return payload if isinstance(payload, dict) else {}


def create_llm_heal_resolver(
    llm_caller: Callable[[list[dict[str, str]]], tuple[str, str]],
    *,
    page_snapshot: dict[str, Any] | None = None,
) -> Callable[[dict[str, Any], dict[str, Any], str], dict[str, Any] | None]:
    """Build a bounded AI locator self-heal resolver constrained to the step's original intent."""

    def _heal(step: dict[str, Any], manifest: dict[str, Any], skill_md: str) -> dict[str, Any] | None:
        elements = (page_snapshot or {}).get("interactive_elements") or (page_snapshot or {}).get("interactiveElements") or []
        forms = (page_snapshot or {}).get("forms") or []
        raw_pool = elements if step.get("op") == "click" else forms
        if not raw_pool:
            return None

        # Prioritize candidates whose text/aria_label/container_text overlaps with step intent so cards aren't truncated.
        intent_str = str(step.get("intent") or "").lower()
        tokens = [t for t in re.split(r"[\s「」【】()（）\-_/.,:：]+", intent_str) if len(t) >= 2]

        def _score(item: Any) -> int:
            if not isinstance(item, dict):
                return 0
            blob = " ".join(
                str(item.get(k) or "")
                for k in ("ariaLabel", "aria_label", "containerText", "container_text", "text", "label", "href")
            ).lower()
            score = 0
            if intent_str and intent_str in blob:
                score += 10
            for tok in tokens:
                if tok in blob:
                    score += 3
            return score

        ranked = sorted([c for c in raw_pool if isinstance(c, dict)], key=_score, reverse=True)
        candidates = ranked[:80]
        valid_element_ids = {
            str(c.get("elementId") or c.get("element_id") or "").strip()
            for c in candidates
            if c.get("elementId") or c.get("element_id")
        }

        messages = [
            {
                "role": "system",
                "content": (
                    "你是受限定位自愈器。仅在候选控件列表中寻找最符合原步骤意图的单个目标，严禁更改业务动作或越权。"
                    "请综合比对 ariaLabel、containerText（所属卡片/行标题）、text 与 href。"
                    '严格返回 JSON：{"element_id":"...","name":"...","text":"...","aria_label":"...","container_text":"...","href":"...","role":"...","test_id":"...","css_hint":"..."}'
                    "，若无可靠匹配返回 {}。"
                ),
            },
            {
                "role": "user",
                "content": (
                    f"目标系统：{manifest.get('app_name') or ''}\n"
                    f"原步骤：{json.dumps(step, ensure_ascii=False)}\n"
                    f"技能意图摘要：{skill_md[:1000]}\n"
                    f"当前页候选控件：{json.dumps(candidates, ensure_ascii=False)[:8000]}"
                ),
            },
        ]
        try:
            raw, _ = llm_caller(messages)
            first = raw.find("{")
            last = raw.rfind("}")
            if first == -1 or last <= first:
                return None
            parsed = json.loads(raw[first : last + 1])
            if not isinstance(parsed, dict):
                return None
            out = {
                k: str(parsed.get(k) or "").strip()[:160]
                for k in ("element_id", "name", "text", "aria_label", "container_text", "href", "role", "test_id", "css_hint")
                if parsed.get(k)
            }
            if out.get("element_id") and valid_element_ids and out["element_id"] not in valid_element_ids:
                out.pop("element_id", None)
            return out or None
        except Exception as exc:
            logger.debug("[genesis_automation] Self-heal LLM call failed: %s", exc)
            return None

    return _heal
