"""Durable Workbench execution for authorized, read-only business workflows."""

from __future__ import annotations

import asyncio
from contextvars import copy_context
from dataclasses import dataclass
from hashlib import sha256
import json
import logging
from pathlib import Path
import re
from typing import Any, Callable
from urllib.parse import unquote_plus

from jiuwenswarm.common.config_persistence import atomic_write
from jiuwenswarm.genesis_automation.compiler import load_compiled_skill
from jiuwenswarm.genesis_automation.mcp_executor import McpStdioStepExecutor
from jiuwenswarm.genesis_automation.run_state import RunStateStore
from jiuwenswarm.genesis_automation.runner import AutomationSkillRunner
from jiuwenswarm.genesis_workbench.agents import WorkbenchAgentOption
from jiuwenswarm.genesis_workbench.automation_skill_storage import compiled_skill_root, require_current_workflow
from jiuwenswarm.genesis_workbench.datasets import load_dataset
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.execution_contract import RunRequirements
from jiuwenswarm.genesis_workbench.flow_contract import check_value
from jiuwenswarm.genesis_workbench.purchase_target import PurchaseTarget
from jiuwenswarm.genesis_workbench.read_sources import SnapshotAdapter
from jiuwenswarm.genesis_workbench.reload_operations import ReloadOperations, require_available
from jiuwenswarm.genesis_workbench.task_planning import digest
from jiuwenswarm.genesis_workbench.history_store import (
    bind_runtime_session, claim_execution, claim_session_activity, read_owned_binding, read_runtime_session, snapshot_artifact_evidence,
)
from jiuwenswarm.genesis_workbench.tab_opening import TAB_ID_PATTERN

_REQUEST_ID = re.compile(r"[A-Za-z0-9_-]{8,80}")
_TERMINAL = frozenset({"completed", "failed", "aborted"})
_READ_WORKFLOW = frozenset({"navigate", "wait_for", "capture_api"})
_REPLAY_PERMISSIONS = {"navigate": "navigate", "wait_for": "wait", "capture_api": "read_api_data"}
logger = logging.getLogger(__name__)


async def await_claimed_work(
    worker: asyncio.Future, on_cancel: Callable[[], Any] | None = None,
) -> Any:
    """Keep the caller's lease until the underlying work settles, even across repeated cancellation."""
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        if on_cancel is not None:
            try:
                on_cancel()
            except Exception as exc:
                logger.warning("Cannot request worker stop (%s), waiting for completion", type(exc).__name__)
        completion = asyncio.gather(worker, return_exceptions=True)
        while not completion.done():
            try:
                await asyncio.shield(completion)
            except asyncio.CancelledError:
                continue
        raise


def _digest(value: Any) -> str:
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).hexdigest()


@dataclass(frozen=True)
class ExecutionSession:
    session_id: str
    directory: Path
    binding: dict[str, str]
    origins: list[str]

    @property
    def instance_id(self) -> str:
        return self.binding["session_instance_id"]

    @property
    def store(self) -> RunStateStore:
        return RunStateStore(self.directory / "runtime_runs")


class WorkbenchExecution:
    """Resolve runtime authority and reuse one runner for direct and assistant execution."""

    def __init__(
        self,
        owner: Callable[[], str],
        agent_for: Callable[[str], WorkbenchAgentOption],
        origins_for: Callable[[str, WorkbenchAgentOption], list[str]],
        skills_dir: Path | None,
        *,
        cached_origins_for: Callable[[str, WorkbenchAgentOption], list[str]] | None = None,
        strict_origins_for: Callable[[str, WorkbenchAgentOption], list[str]] | None = None,
        authorize_sources: Callable[[Path, str, WorkbenchAgentOption, list[str]], dict] | None = None,
    ) -> None:
        self.owner = owner
        self.agent_for = agent_for
        self.origins_for = origins_for
        self.cached_origins_for = cached_origins_for or origins_for
        self.strict_origins_for = strict_origins_for or origins_for
        self.skills_dir = skills_dir
        self.authorize_sources = authorize_sources
        self.reload_operations: ReloadOperations | None = None
        self.workers: set[asyncio.Task] = set()
        self.read_adapters: tuple[SnapshotAdapter, ...] = ()
        self.flow_entries: dict[tuple[str, str], dict] = {}
        self.automation_write_contracts: dict[tuple[str, str, str, str], Any] = {}
        self.automation_field_rules: dict[tuple[str, str, str, str], dict[str, Any]] = {}

    def register_purchase_pilot(
        self, *, app_id: str, agent_id: str, draft_id: str, origin: str, organization: str, rule_version: str,
        path: str, target: PurchaseTarget, workspace: Path,
    ) -> None:
        from .purchase_pilot import register

        register(self, app_id=app_id, agent_id=agent_id, draft_id=draft_id, origin=origin,
                 organization=organization, rule_version=rule_version, path=path, target=target, workspace=workspace)

    def register_automation_write_contract(
        self,
        *,
        owner: str,
        app_id: str,
        origin: str,
        definition_digest: str,
        contract: Any,
    ) -> None:
        """Register a server-trusted business verifier for one exact owner/app/origin/definition."""
        if not owner or not app_id or not origin or not definition_digest:
            raise WorkbenchError(400, "WORKBENCH_BINDING_INVALID", "注册业务回查缺少必要绑定字段")
        self.automation_write_contracts[(owner, app_id, origin, definition_digest)] = contract

    def register_automation_field_rule(
        self,
        *,
        namespace: str,
        origin: str,
        definition_digest: str,
        step_id: str,
        rule: dict[str, Any],
    ) -> None:
        """Register a server-trusted field side-effect contract for one step."""
        if not namespace or not origin or not definition_digest or not step_id or not isinstance(rule, dict):
            raise WorkbenchError(400, "WORKBENCH_BINDING_INVALID", "注册字段规则缺少必要绑定字段")
        self.automation_field_rules[(namespace, origin, definition_digest, step_id)] = dict(rule)

    @staticmethod
    def task_access(owner: str) -> dict[str, bool]:
        """Use the same local/managed policy as the capability hub, including offline expiry."""
        from .assistants.distribution_routes import get_platform_capability_policy

        policy = get_platform_capability_policy().get_effective_policy(owner)
        personal = policy.allows("personal")
        return {"design": personal and policy.allows("flow"), "favorite": personal}

    def readers_for(self, app_id: str, agent: WorkbenchAgentOption) -> dict[tuple[str, str], SnapshotAdapter]:
        result = {}
        for reader in self.read_adapters:
            if reader.app_id != app_id or reader.agent_id != agent.agent_id or reader.server not in agent.mcps:
                continue
            key = (reader.server, reader.tool)
            if key in result:
                raise WorkbenchError(409, "WORKBENCH_BINDING_INVALID", "Ambiguous MCP registration")
            result[key] = reader
        return result

    def _policy(
        self,
        app_id: str,
        agent_id: str,
        mode: str,
        *,
        allow_cached_catalog: bool = False,
        strict_catalog: bool = False,
    ) -> tuple[str, list[str], WorkbenchAgentOption]:
        agent = self.agent_for(agent_id)
        if not agent.enabled or agent.agent_id != agent_id or (agent.bound_app_ids and app_id not in agent.bound_app_ids):
            raise WorkbenchError(403, "WORKBENCH_AGENT_UNAVAILABLE", "此助理已不可用于当前应用")
        if mode == "guided_auto" and agent.kind != "default" and agent.default_exec_mode == "read_only":
            raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "此助理仅允许查看")
        if strict_catalog:
            origins_resolver = self.strict_origins_for
        elif allow_cached_catalog:
            origins_resolver = self.cached_origins_for
        else:
            origins_resolver = self.origins_for
        origins = sorted(origins_resolver(app_id, agent))
        # Bind the resolved policy, not a caller-supplied manifest or display label.
        digest = _digest([origins, agent.kind, agent.default_exec_mode, agent.tool_allowlist, agent.skills,
                          agent.knowledge_bases, agent.mcps, sha256(agent.system_prompt.encode()).hexdigest()])
        if agent.kind == "default" and not agent.dynamic_app_skills:
            digest = _digest([digest, "declared_workflows_only"])
        readers = self.readers_for(app_id, agent)
        if readers:
            digest = _digest([digest, sorted(reader.revision for reader in readers.values())])
        return digest, origins, agent

    def draft_binding(
        self,
        app_id: str,
        agent_id: str,
        mode: str,
        *,
        allow_cached_catalog: bool = False,
        strict_catalog: bool = False,
    ) -> dict[str, str]:
        if not app_id or mode not in {"guided_auto", "read_only"}:
            raise WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "Unknown application or mode")
        owner = self.owner()
        policy, _, _ = self._policy(
            app_id,
            agent_id,
            mode,
            allow_cached_catalog=allow_cached_catalog,
            strict_catalog=strict_catalog,
        )
        return {"owner": owner, "app_id": app_id, "agent_id": agent_id, "mode": mode, "policy_digest": policy}

    def create_session(self, payload: dict[str, Any]) -> dict[str, Any]:
        session_id = str(payload.get("wb_session_id") or "")
        request_id = str(payload.get("request_id") or "")
        app_id = str(payload.get("app_id") or "")
        tab_id = str(payload.get("context_tab_id") or "")
        agent_id = str(payload.get("agent_id") or "default-general")
        mode = str(payload.get("mode") or "")
        if request_id != session_id or not _REQUEST_ID.fullmatch(request_id) or not re.fullmatch(TAB_ID_PATTERN, tab_id):
            raise WorkbenchError(400, "WORKBENCH_BINDING_INVALID", "会话请求或宿主标签无效")
        if not app_id or len(app_id) > 80 or mode not in {"read_only", "guided_auto"} or len(agent_id) > 120:
            raise WorkbenchError(400, "WORKBENCH_BINDING_INVALID", "应用或执行模式无效")
        raw_source = str(payload.get("binding_source") or "personal").strip()
        if raw_source not in {"official", "shared", "personal"}:
            raise WorkbenchError(400, "WORKBENCH_BINDING_INVALID", "无效的助理绑定来源")
        raw_binding_id = str(payload.get("binding_id") or "").strip()
        raw_app_instance_id = str(payload.get("app_instance_id") or "").strip()
        raw_environment = str(payload.get("environment") or "").strip()
        raw_scene_key = str(payload.get("scene_key") or "").strip()
        raw_assistant_ref = payload.get("assistant_ref")

        owner = self.owner()
        policy, _, _ = self._policy(app_id, agent_id, mode)
        if self.owner() != owner:
            raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "当前登录身份已变化")

        runtime_ctx: dict[str, Any] = {
            "context_tab_id": tab_id,
            "agent_id": agent_id,
            "mode": mode,
            "policy_digest": policy,
        }
        has_v2_meta = any(
            (
                payload.get("binding_source") is not None,
                bool(raw_binding_id),
                bool(raw_app_instance_id),
                bool(raw_environment),
                bool(raw_scene_key),
                isinstance(raw_assistant_ref, dict) and bool(raw_assistant_ref.get("package_key")),
            ),
        )
        if has_v2_meta:
            runtime_ctx["binding_source"] = raw_source
            runtime_ctx["binding_id"] = raw_binding_id or agent_id
            if raw_app_instance_id:
                runtime_ctx["app_instance_id"] = raw_app_instance_id
            if raw_environment:
                runtime_ctx["environment"] = raw_environment
            if raw_scene_key:
                runtime_ctx["scene_key"] = raw_scene_key
            if isinstance(raw_assistant_ref, dict) and raw_assistant_ref.get("package_key"):
                runtime_ctx["assistant_ref"] = {
                    "package_key": str(raw_assistant_ref["package_key"]),
                    "revision_no": int(raw_assistant_ref.get("revision_no") or 0),
                    "content_digest": str(raw_assistant_ref.get("content_digest") or ""),
                }

        binding = bind_runtime_session(session_id, owner, app_id, runtime_ctx)
        binding_ref: dict[str, Any] = {
            "source": str(binding.get("binding_source") or raw_source),
            "id": str(binding.get("binding_id") or agent_id),
            "revision": policy,
        }
        if binding.get("app_instance_id"):
            binding_ref["app_instance_id"] = binding["app_instance_id"]
        if binding.get("scene_key"):
            binding_ref["scene_key"] = binding["scene_key"]
        if binding.get("assistant_ref"):
            binding_ref["assistant_ref"] = binding["assistant_ref"]
        return {
            "wb_session_id": session_id,
            "session_instance_id": binding["session_instance_id"],
            "binding_ref": binding_ref,
            "mode": mode,
        }

    def authorize(
        self, session_id: str, instance_id: str, *, allow_cached_catalog: bool = False,
    ) -> ExecutionSession:
        owner = self.owner()
        directory, binding = read_runtime_session(session_id, owner, instance_id)
        policy, origins, _ = self._policy(
            binding["app_id"], binding["agent_id"], binding["mode"], allow_cached_catalog=allow_cached_catalog,
        )
        if policy != binding["policy_digest"] or self.owner() != owner:
            raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "应用权限已变化，请新建对话")
        return ExecutionSession(session_id, directory, binding, origins)

    def match_context(
        self, payload: dict[str, Any], *, allow_cached_catalog: bool = False,
    ) -> ExecutionSession:
        session = self.authorize(
            str(payload.get("wb_session_id") or ""),
            str(payload.get("session_instance_id") or ""),
            allow_cached_catalog=allow_cached_catalog,
        )
        if any(payload.get(key) != session.binding[key] for key in ("app_id", "context_tab_id", "agent_id", "mode")):
            raise WorkbenchError(409, "WORKBENCH_SESSION_TARGET_CHANGED", "会话已绑定其他页面、助理或执行模式")
        for v2_key in ("binding_source", "binding_id", "app_instance_id", "environment", "scene_key"):
            incoming = payload.get(v2_key)
            existing = session.binding.get(v2_key)
            if incoming is not None:
                incoming_str = str(incoming).strip()
                existing_str = str(existing or "").strip()
                if existing is not None and incoming_str != existing_str:
                    raise WorkbenchError(409, "WORKBENCH_SESSION_TARGET_CHANGED", "会话绑定来源或目标场景已变化，请新建对话")
                if existing is None and incoming_str:
                    raise WorkbenchError(409, "WORKBENCH_SESSION_TARGET_CHANGED", "会话绑定来源或目标场景已变化，请新建对话")
        if payload.get("assistant_ref") is not None:
            raw_ref = payload.get("assistant_ref")
            existing_ref = session.binding.get("assistant_ref")
            if not isinstance(raw_ref, dict) or not isinstance(existing_ref, dict):
                raise WorkbenchError(409, "WORKBENCH_SESSION_TARGET_CHANGED", "会话绑定的助理版本已变化，请新建对话")
            raw_rev = raw_ref.get("revision_no")
            if isinstance(raw_rev, bool):
                raise WorkbenchError(409, "WORKBENCH_SESSION_TARGET_CHANGED", "会话绑定的助理版本已变化，请新建对话")
            try:
                parsed_rev = int(raw_rev or 0)
            except (TypeError, ValueError) as exc:
                raise WorkbenchError(409, "WORKBENCH_SESSION_TARGET_CHANGED", "会话绑定的助理版本已变化，请新建对话") from exc
            normalized_incoming_ref = {
                "package_key": str(raw_ref.get("package_key") or ""),
                "revision_no": parsed_rev,
                "content_digest": str(raw_ref.get("content_digest") or ""),
            }
            if normalized_incoming_ref != existing_ref:
                raise WorkbenchError(409, "WORKBENCH_SESSION_TARGET_CHANGED", "会话绑定的助理版本已变化，请新建对话")
        return session

    def authorize_history(self, session_id: str, owner: str) -> ExecutionSession:
        binding = read_owned_binding(session_id, owner)
        instance_id = binding.get("session_instance_id")
        if not instance_id:
            raise WorkbenchError(404, "FILE_NOT_FOUND", "历史文件缺少执行实例证据")
        return self.authorize(session_id, instance_id)

    def _definition(
        self, session: ExecutionSession, task_id: str, *, for_dialogue: bool = False,
        agent: WorkbenchAgentOption | None = None,
    ) -> dict[str, Any]:
        if session.binding["mode"] != "guided_auto" or not session.origins:
            raise WorkbenchError(403, "WORKBENCH_REPLAY_NOT_ALLOWED", "需要允许执行的应用与协同模式")
        agent = agent or self.agent_for(session.binding["agent_id"])
        if not agent.permits_workflow(task_id):
            raise WorkbenchError(403, "WORKBENCH_REPLAY_NOT_ALLOWED", "流程不属于此助理")
        try:
            loaded = load_compiled_skill(
                task_id, skills_dir=compiled_skill_root(self.skills_dir), include_instructions=False,
            )
        except (ValueError, OSError, AttributeError) as exc:
            raise WorkbenchError(422, "WORKBENCH_DEFINITION_INVALID", "流程定义不可读取") from exc
        manifest, steps, locators = loaded["manifest"], loaded["steps"], loaded["locators"]
        if not isinstance(manifest, dict) or not isinstance(steps, list) or not isinstance(locators, dict):
            raise WorkbenchError(422, "WORKBENCH_DEFINITION_INVALID", "流程定义格式无效")
        require_current_workflow(loaded)
        if ((for_dialogue and (
                manifest.get("enabled_for_chat") is not True or manifest.get("trigger_policy") != "auto"))
                or manifest.get("app_id") != session.binding["app_id"]):
            raise WorkbenchError(403, "WORKBENCH_REPLAY_NOT_ALLOWED", "流程不属于此应用或助理")
        if not steps or any(
            not isinstance(step, dict) or not isinstance(step.get("op"), str)
            or step["op"] not in _READ_WORKFLOW or step.get("high_risk")
            or (step["op"] == "wait_for" and (
                not isinstance(step.get("api_url_pattern"), str) or not step["api_url_pattern"].startswith("/")
                or "read_api_data" not in agent.tool_allowlist
            ))
            for step in steps
        ) or all(step.get("op") == "wait_for" for step in steps):
            raise WorkbenchError(422, "WORKBENCH_STEP_UNVERIFIABLE", "此流程包含暂不能核验的操作，请手动处理")
        if any(_REPLAY_PERMISSIONS[step["op"]] not in agent.tool_allowlist for step in steps):
            raise WorkbenchError(403, "WORKBENCH_REPLAY_NOT_ALLOWED", "助理无权执行流程所需的操作")
        return loaded

    def dialogue_catalog(
        self, session: ExecutionSession, agent: WorkbenchAgentOption, items: list[dict], explicit: str,
    ) -> dict[str, tuple[dict, str]]:
        """Expose only runnable definitions, pinned to the exact revision reviewed this turn."""
        result = {}
        for item in items:
            slug = item.get("slug")
            if (not isinstance(slug, str) or not slug or (explicit and slug != explicit)
                    or item.get("app_id") != session.binding["app_id"]
                    or item.get("trigger_policy") != "auto" or item.get("enabled_for_chat") is not True):
                continue
            try:
                loaded = self._definition(session, slug, for_dialogue=True, agent=agent)
                result[slug] = (loaded["manifest"], self._revision(loaded))
            except WorkbenchError:
                continue
            if len(result) >= 32:
                break
        return result

    @staticmethod
    def _revision(loaded: dict) -> str:
        try:
            return _digest([loaded["manifest"], loaded["steps"], loaded["locators"]])
        except (ValueError, TypeError) as exc:
            raise WorkbenchError(422, "WORKBENCH_DEFINITION_INVALID", "Invalid workflow revision") from exc

    @staticmethod
    def _validate_inputs(loaded: dict, params: dict) -> None:
        """Only bind declared scalar inputs to complete query values on read-only navigations."""
        schema = loaded["manifest"].get("params_schema", [])
        if not isinstance(schema, list) or any(
            not isinstance(item, dict) or not isinstance(item.get("name"), str)
            or not item["name"].strip() or item.get("type") not in ("string", "integer", "boolean", "date")
            for item in schema
        ):
            raise WorkbenchError(422, "WORKBENCH_DEFINITION_INVALID", "Invalid workflow parameters")
        names = {item["name"] for item in schema}
        used = set()
        try:
            for step in loaded["steps"]:
                url = step.get("url", "") if step["op"] == "navigate" else ""
                if "{{" in url or "}}" in url:
                    base, _, query = url.partition("?")
                    query, _, fragment = query.partition("#")
                    if any(token in base or token in fragment for token in ("{{", "}}")):
                        raise ValueError("Dynamic URL outside query")
                    keys = set()
                    for pair in query.split("&"):
                        decoded = unquote_plus(pair.partition("=")[0], errors="strict")
                        if not decoded.strip() or decoded in keys:
                            raise ValueError("Ambiguous query key")
                        keys.add(decoded)
                        if "{{" not in pair and "}}" not in pair:
                            continue
                        key, _, value = pair.partition("=")
                        slot = re.fullmatch(r"\{\{([^{}]+)\}\}", value)
                        if not slot or not key or "{{" in key or "}}" in key:
                            raise ValueError("Invalid query slot")
                        used.add(slot[1])
                if step.get("param_name") or "{{" in str(step.get("api_url_pattern", "")):
                    raise ValueError("Unsupported read binding")
            if len(names) != len(schema) or names != used or params.keys() != names:
                raise ValueError("Unexpected or missing parameters")
            for item in schema:
                check_value(item, params[item["name"]], item["name"])
            for step in loaded["steps"]:
                AutomationSkillRunner._bind_step_params(
                    step, params, allowed_origins=loaded["manifest"].get("allowed_origins"),
                )
        except (ValueError, WorkbenchError) as exc:
            raise WorkbenchError(422, "WORKBENCH_RUN_INVALID", "Unmatched workflow parameters") from exc

    def check_reload_access(self, session: ExecutionSession) -> None:
        require_available(
            session.directory.parent, self.reload_operations, session.binding["owner"], {session.binding["app_id"]},
        )

    def _prepare(
        self, session: ExecutionSession, task_id: str, params: dict[str, Any], request_id: str,
        revision: str | None,
        turn_id: str | None = None, *, origin: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        if not _REQUEST_ID.fullmatch(request_id):
            raise WorkbenchError(400, "INVALID_WORKBENCH_REQUEST", "运行请求标识无效")
        store = session.store
        run_id = "run_req_" + _digest([session.instance_id, request_id])[:32]
        fingerprint = self._fingerprint(session, task_id, params, revision, origin)
        with store.claim_workbench_execution(run_id):
            try:
                previous = self._view(session, run_id)
            except WorkbenchError as exc:
                if exc.code != "RUN_NOT_FOUND":
                    raise
            else:
                if previous.get("workbench_request_fingerprint") != fingerprint:
                    raise WorkbenchError(409, "WORKBENCH_REQUEST_CONFLICT", "同一运行请求的输入已改变")
                return previous, False
            self.check_reload_access(session)
            loaded = self._definition(session, task_id, for_dialogue=turn_id is not None)
            version = self._revision(loaded)
            if revision is not None and revision != version:
                raise WorkbenchError(409, "SKILL_VERSION_CHANGED", "流程已更新，请重新选择")
            self._validate_inputs(loaded, params)
            requirements = RunRequirements.workflow(task_id, params, version, loaded["steps"], origin)
            if turn_id is None:
                from .storage_manager import maintain

                maintain(session.directory.parent, session.binding["owner"])
            return self._admit(session, run_id, task_id, params, turn_id, fingerprint, requirements), True

    @staticmethod
    def _fingerprint(
        session: ExecutionSession, task_id: str, params: dict, revision: str | None, origin: str | None,
    ) -> str:
        return _digest([session.binding, task_id, params, revision, origin])

    def _admit(
        self, session: ExecutionSession, run_id: str, task_id: str, params: dict, turn_id: str | None,
        fingerprint: str, requirements: RunRequirements,
    ) -> dict:
        """Commit a new run while holding the session and per-run claims."""
        self._guard(session)
        manifest = requirements.manifest(session.binding)
        if requirements.kind == "workflow":
            manifest["inputs_digest"] = digest([task_id, params])
        return session.store.create_run(
            skill_slug=task_id, params=params, run_id=run_id, trigger="workbench_runtime",
            request_fingerprint=fingerprint, execution_context={
                "state_version": 0, "workflow_version": requirements.definition_digest,
                "session_instance_id": session.instance_id, "attempt_start_version": 1,
                "turn_id": turn_id, "requirements": manifest, "requirements_digest": digest(manifest),
            },
        )

    @staticmethod
    def data_run_id(session: ExecutionSession, request_id: str) -> str:
        if not _REQUEST_ID.fullmatch(request_id):
            raise WorkbenchError(400, "INVALID_WORKBENCH_REQUEST", "Invalid execution request")
        return "run_req_" + _digest([session.instance_id, request_id])[:32]

    def admit_data(
        self, session: ExecutionSession, request_id: str, turn_id: str, requirements: RunRequirements,
    ) -> dict:
        """Reserve the run before the first read. The turn journal owns duplicate handling."""
        if requirements.kind != "data" or not requirements.plan_digest:
            raise WorkbenchError(400, "INVALID_WORKBENCH_REQUEST", "Invalid execution request")
        run_id = self.data_run_id(session, request_id)
        self._guard(session)
        with session.store.claim_workbench_execution(run_id):
            try:
                session.store.get_state(run_id)
            except WorkbenchError as exc:
                if exc.code != "RUN_NOT_FOUND":
                    raise
            else:
                raise WorkbenchError(409, "WORKBENCH_REQUEST_CONFLICT", "Run already reserved")
            fingerprint = self._fingerprint(session, "data", {}, requirements.plan_digest, requirements.intent_digest)
            return self._admit(session, run_id, "data", {}, turn_id, fingerprint, requirements)

    def rebind_observed_data_requirements(
        self, session: ExecutionSession, admitted: dict, requirements: RunRequirements,
    ) -> dict:
        """Allow a pending observed (non-contract, non-trial) data run to commit a bounded group-column heal."""
        run_id = admitted["run_id"]
        store = session.store
        with store.claim_workbench_execution(run_id):
            state = self._view(session, run_id)
            if state != admitted or state["status"] != "pending":
                raise WorkbenchError(409, "WORKBENCH_STATE_CHANGED", "Run changed before rebind")
            old_manifest = state.get("requirements") or {}
            if (
                old_manifest.get("kind") != "data"
                or old_manifest.get("contract_digest") is not None
                or old_manifest.get("trial")
                or requirements.contract_digest is not None
                or requirements.trial
                or len(requirements.goals) != len(old_manifest.get("goals") or [])
            ):
                raise WorkbenchError(409, "WORKBENCH_EVIDENCE_CHANGED", "Cannot rebind locked run requirements")
            new_manifest = requirements.manifest(session.binding)
            if new_manifest["binding_digest"] != old_manifest.get("binding_digest"):
                raise WorkbenchError(409, "WORKBENCH_EVIDENCE_CHANGED", "Cannot change run binding")
            state.update(
                requirements=new_manifest,
                requirements_digest=digest(new_manifest),
            )
            store.save_state(run_id, state)
            return dict(state)

    def finish_data(
        self, session: ExecutionSession, admitted: dict, event: str, receipt: dict | None, evidence: dict,
        journal_offset: int | None = None,
    ) -> None:
        """Store a compact receipt only after the terminal journal write."""
        run_id = admitted["run_id"]
        store = session.store
        with store.claim_workbench_execution(run_id):
            state = self._view(session, run_id)
            if state != admitted or state["status"] != "pending":
                raise WorkbenchError(409, "WORKBENCH_STATE_CHANGED", "Run changed before commit")
            if event == "turn.done" and receipt:
                self._guard(session)
                manifest = state["requirements"]
                if (manifest["intent_digest"] != receipt.get("intent_digest")
                        or manifest["contract_digest"] != receipt.get("contract_digest")
                        or manifest.get("trial") and receipt.get("flow_pin_digest") != digest(manifest["trial"]["pin"])
                        or state["turn_id"] != receipt.get("turn_id")
                        or receipt.get("status") == "verified" and (
                            not evidence or set(evidence) != {
                                item["dataset_id"] for item in receipt["sources"] + receipt["facts"]
                            }
                        )
                        or receipt.get("missing") != [] or receipt.get("status") not in {"observed", "verified"}
                        or bool(manifest["contract_digest"]) != (receipt["status"] == "verified")):
                    raise WorkbenchError(409, "WORKBENCH_EVIDENCE_CHANGED", "Invalid run evidence")
                proof = {
                    "requirements_digest": state["requirements_digest"], "turn_id": state["turn_id"],
                    "status": receipt["status"], "receipt_digest": digest(receipt),
                    "journal_offset": journal_offset, "datasets": evidence, "artifacts": {
                        item["ref"]: item["sha256"] for item in receipt["deliveries"]
                    },
                }
                if not self._journal_matches(session, proof):
                    raise WorkbenchError(409, "WORKBENCH_EVIDENCE_CHANGED", "Terminal receipt missing")
                state.update(status="completed", current_step_index=len(manifest["goals"]),
                             evidence=proof, evidence_digest=digest(proof))
            else:
                state.update(status="aborted" if event == "turn.cancelled" else "failed",
                             error="WORKBENCH_REQUIREMENTS_UNMET")
            store.save_state(run_id, state)

    @staticmethod
    def _is_data(state: dict) -> bool:
        return (state.get("requirements") or {}).get("kind") == "data"

    @staticmethod
    def _journal_matches(session: ExecutionSession, proof: dict) -> bool:
        """Recheck the exact terminal row without scanning an unbounded conversation."""
        offset = proof.get("journal_offset")
        if type(offset) is not int or not 0 <= offset < 2**63:
            return False
        try:
            with (session.directory / "turns.jsonl").open("rb") as journal:
                journal.seek(offset)
                line = journal.readline(256 * 1024)
            if not line.endswith(b"\n"):
                return False
            record = json.loads(line)
            return (isinstance(record, dict) and record.get("event") == "turn.done"
                    and record.get("turn_id") == proof["turn_id"]
                    and record.get("mode") == session.binding["mode"]
                    and record.get("receipt_digest") == proof["receipt_digest"]
                    and record.get("artifact_digests", {}) == proof["artifacts"])
        except (OSError, ValueError, KeyError, OverflowError):
            return False

    def _validated_datasets(self, session: ExecutionSession, state: dict) -> dict[str, dict] | None:
        proof = state.get("evidence")
        manifest = state.get("requirements") or {}
        if (not isinstance(proof, dict) or state.get("evidence_digest") != digest(proof)
                or proof.get("requirements_digest") != digest(manifest) or proof.get("turn_id") != state["turn_id"]
                or not manifest.get("goals") or state["current_step_index"] != len(manifest["goals"])
                or not manifest.get("contract_digest") or proof.get("status") != "verified"
                or not proof.get("datasets") or not self._journal_matches(session, proof)):
            return None
        if self.authorize_sources is None:
            return None
        self.authorize_sources(
            session.directory, session.binding["app_id"], self.agent_for(session.binding["agent_id"]),
            list(proof["datasets"]),
        )
        try:
            datasets = {}
            for key, expected in proof["datasets"].items():
                stored, _ = load_dataset(session.directory, key)
                if digest(stored) != expected:
                    return None
                datasets[key] = stored
            files = [{"file_path": str(session.directory / ref)} for ref in proof["artifacts"]]
            return datasets if snapshot_artifact_evidence(session.directory, files) == proof["artifacts"] else None
        except (WorkbenchError, OSError, ValueError, TypeError):
            return None

    def verified_input(self, session: ExecutionSession, run_id: str) -> tuple[dict, dict[str, dict]]:
        """Recheck live evidence under the caller's session and run locks."""
        state = self._view(session, run_id)
        datasets = self._validated_datasets(session, state) if self._is_data(state) and state["status"] == "completed" else None
        if not datasets:
            raise WorkbenchError(409, "WORKBENCH_EVIDENCE_CHANGED", "Verified input required")
        self._guard(session)
        return state, datasets

    def _guard(self, session: ExecutionSession) -> None:
        self.authorize(session.session_id, session.instance_id)

    def definition_revision(self, session: ExecutionSession, task_id: str) -> str:
        return self._revision(self._definition(session, task_id))

    @staticmethod
    def validate_prefix(state: dict, steps: list[dict] | None = None) -> None:
        """A cursor cannot stand in for a contiguous prefix of successful steps."""
        cursor = state.get("current_step_index")
        trace = state.get("trace")
        manifest = state["requirements"]
        goals = manifest["goals"]
        order = manifest.get("step_order")
        if steps is not None and (
            goals != [digest([i, step]) for i, step in enumerate(steps)]
            or order != [list(item) for item in RunRequirements.order(steps)]
        ):
            raise WorkbenchError(409, "WORKBENCH_EVIDENCE_CHANGED", "Workflow steps changed")
        if (not goals or not isinstance(order, list) or len(order) != len(goals)
                or type(cursor) is not int or not 0 <= cursor <= len(goals)
                or not isinstance(trace, list) or len(trace) != cursor
                or state.get("status") == "completed" and cursor != len(goals)
                or state.get("pending_patch")
                or state.get("unknown_outcome_keys") and state.get("status") != "waiting_human"
                or state.get("workbench_effect") and state.get("status") == "completed"):
            raise WorkbenchError(409, "WORKBENCH_EVIDENCE_CHANGED", "Workflow progress is inconsistent")
        for index, row in enumerate(trace):
            if (not isinstance(row, dict) or row.get("status") != "done"
                    or [row.get("step_id"), row.get("op")] != order[index]):
                raise WorkbenchError(409, "WORKBENCH_EVIDENCE_CHANGED", "Workflow step is not verified")

    def _execute(self, session: ExecutionSession, state: dict[str, Any]) -> dict[str, Any]:
        run_id = state["run_id"]
        store = session.store
        stop = self._stop_marker(session, state)
        executor = None
        try:
            self._guard(session)
            loaded = self._definition(session, state["skill_slug"], for_dialogue=state.get("turn_id") is not None)
            self.validate_prefix(state, loaded["steps"])
            manifest_origins = loaded["manifest"].get("allowed_origins") or session.origins
            origins = [origin for origin in session.origins if origin in manifest_origins]
            if not origins:
                raise WorkbenchError(403, "WORKBENCH_REPLAY_NOT_ALLOWED", "流程来源超出授权范围")
            executor = McpStdioStepExecutor(
                app_id=session.binding["app_id"], tab_id=session.binding["context_tab_id"], auto_open=False,
                allowed_origins=origins, require_discovery_opt_in=False, verify_navigation=True,
                identity_dir=session.directory,
            )
            runner = AutomationSkillRunner(
                run_store=store, step_executor=executor, protect_workbench_effects=True,
                require_same_workflow_on_resume=True, loaded_definition=loaded,
                check_authorization=lambda: self._guard(session), stop_requested=stop.is_file,
            )
            return runner.run_skill(
                state["skill_slug"], run_id=run_id, expected_state_version=state["state_version"],
            )
        except WorkbenchError as exc:
            if exc.code in {"WORKBENCH_RUN_BUSY", "WORKBENCH_STATE_CHANGED"}:
                return store.get_state(run_id)
            return self._fail(store, run_id, exc.code)
        except (OSError, ValueError, RuntimeError) as exc:
            logger.debug("Workbench runtime interrupted (%s)", type(exc).__name__)
            return self._fail(store, run_id, "WORKBENCH_EXECUTION_ERROR")
        finally:
            if executor is not None:
                executor.close()

    @staticmethod
    def _fail(store: RunStateStore, run_id: str, code: str) -> dict[str, Any]:
        with store.claim_workbench_execution(run_id):
            state = store.get_state(run_id)
            if state.get("workbench_effect"):
                return store.hold_workbench_effect(state, "操作已发出，需先核对实际结果")
            if state["status"] not in _TERMINAL:
                state.update(status="failed", error=code)
                store.save_state(run_id, state)
            return state

    @staticmethod
    def project(state: dict[str, Any]) -> dict[str, Any]:
        status = state["status"]
        reason = state.get("error")
        if reason and (not isinstance(reason, str) or not re.fullmatch(r"[A-Z_]{4,80}", reason)):
            reason = "WORKBENCH_STEP_UNVERIFIED"
        manifest = state.get("requirements") or {}
        return {
            "intent_digest": manifest.get("intent_digest"), "goal_count": len(manifest.get("goals", [])),
            "run_id": state["run_id"], "state_version": state["state_version"],
            "status": status, "step_index": state["current_step_index"],
            "reason_key": reason,
            "observed_rows": state.get("observed_rows"),
            "verification": "unknown",
            "actions": ["stop"] if status in {"pending", "running"} else ["resume"] if status == "paused" else [],
        }

    def _view(self, session: ExecutionSession, run_id: str) -> dict[str, Any]:
        state = session.store.get_state(run_id)
        if state.get("session_instance_id") != session.instance_id or state.get("run_id") != run_id:
            raise WorkbenchError(404, "RUN_NOT_FOUND", "未找到当前会话的运行")
        manifest = state.get("requirements")
        if manifest is None and state.get("status") == "completed":
            # Preserve a readable failure for history without allowing replay or evidence reuse.
            return {**state, "status": "failed", "current_step_index": 0, "observed_rows": None,
                    "verification": "unknown", "error": "WORKBENCH_EVIDENCE_CHANGED"}
        if (
            not isinstance(manifest, dict) or digest(manifest) != state.get("requirements_digest")
            or manifest.get("kind") not in ("data", "workflow") or not manifest.get("goals")
            or manifest.get("binding_digest") != digest(session.binding) or manifest.get("version") != 1
        ):
            raise WorkbenchError(409, "WORKBENCH_EVIDENCE_CHANGED", "Run binding changed")
        if manifest["kind"] == "workflow" and (
            manifest.get("inputs_digest") != digest([state.get("skill_slug"), state.get("params")])
            or state.get("workflow_version") != manifest.get("definition_digest")
        ):
            raise WorkbenchError(409, "WORKBENCH_EVIDENCE_CHANGED", "Workflow inputs changed")
        if manifest["kind"] == "workflow":
            self.validate_prefix(state)
        return state

    def snapshot(self, session: ExecutionSession, run_id: str) -> dict[str, Any]:
        state = self._view(session, run_id)
        if state["status"] in {"pending", "running"}:
            try:
                with claim_session_activity(session.session_id), session.store.claim_workbench_execution(run_id):
                    state = self._view(session, run_id)
                    if self._is_data(state) and state["status"] in {"pending", "running"}:
                        state.update(status="failed", error="WORKBENCH_INTERRUPTED")
                        session.store.save_state(run_id, state)
                    elif state.get("workbench_effect"):
                        state = session.store.hold_workbench_effect(state, "操作已发出，需先核对实际结果")
                    elif state["status"] in {"pending", "running"}:
                        state.update(status="paused", error="WORKBENCH_INTERRUPTED")
                        session.store.save_state(run_id, state)
            except WorkbenchError as exc:
                if exc.code not in {"WORKBENCH_TURN_BUSY", "WORKBENCH_RUN_BUSY"}:
                    raise
        view = self.project(state)
        if self._is_data(state):
            view["actions"] = []
            if state["status"] == "completed" and state["requirements"].get("contract_digest"):
                if self._validated_datasets(session, state):
                    self._guard(session)
                    view["verification"] = "verified"
                else:
                    view.update(status="failed", reason_key="WORKBENCH_EVIDENCE_CHANGED")
        return view

    def request_snapshot(self, session: ExecutionSession, request_id: str) -> dict[str, Any]:
        if not _REQUEST_ID.fullmatch(request_id):
            raise WorkbenchError(400, "INVALID_WORKBENCH_REQUEST", "运行请求标识无效")
        return self.snapshot(session, self.data_run_id(session, request_id))

    @staticmethod
    def _stop_marker(session: ExecutionSession, state: dict[str, Any]) -> Path:
        return session.store.base_dir / state["run_id"] / f"stop.{int(state.get('attempt_start_version', 1))}"

    def cancel(self, session: ExecutionSession, run_id: str, expected_version: int) -> dict[str, Any]:
        state = self._view(session, run_id)
        if self._is_data(state):
            raise WorkbenchError(409, "WORKBENCH_STATE_CHANGED", "Cancel the owning turn")
        if not state.get("attempt_start_version", 1) <= expected_version <= state["state_version"]:
            raise WorkbenchError(409, "WORKBENCH_STATE_CHANGED", "停止请求对应的运行已变化")
        if state["status"] in {"pending", "running"}:
            atomic_write(self._stop_marker(session, state), b"stop")
        return self.snapshot(session, run_id)

    async def start(self, session: ExecutionSession, payload: dict[str, Any]) -> dict[str, Any]:
        accepted = {"wb_session_id", "session_instance_id", "app_id", "context_tab_id", "mode", "agent_id",
                    "request_id", "task_id", "params", "revision"}
        if set(payload) - accepted:
            raise WorkbenchError(409, "WORKBENCH_REQUEST_CONFLICT", "Unsupported execution fields")
        params = payload.get("params", {})
        revision = payload.get("revision")
        if not isinstance(params, dict) or not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{64}", revision):
            raise WorkbenchError(400, "WORKBENCH_RUN_INVALID", "运行参数或流程版本无效")
        lease = claim_execution(session.session_id)
        try:
            lease.__enter__()
        except WorkbenchError as exc:
            if exc.code != "WORKBENCH_TURN_BUSY":
                raise
            state = self._existing_request(session, payload)
            if state is not None:
                return self.project(state)
            raise
        preparation = asyncio.create_task(asyncio.to_thread(
            self._prepare, session, str(payload.get("task_id") or ""), params,
            str(payload.get("request_id") or ""), revision,
        ))
        try:
            state, created = await await_claimed_work(preparation)
        except asyncio.CancelledError:
            # Wait for durable acceptance before handing off or releasing its lease.
            try:
                state, created = preparation.result()
            except (Exception, asyncio.CancelledError):
                lease.__exit__(None, None, None)
            else:
                if created:
                    self._launch(session, state, lease)
                else:
                    lease.__exit__(None, None, None)
            raise
        except BaseException:
            lease.__exit__(None, None, None)
            raise
        if created:
            self._launch(session, state, lease)
        else:
            lease.__exit__(None, None, None)
        return self.project(state)

    def _existing_request(self, session: ExecutionSession, payload: dict[str, Any]) -> dict[str, Any] | None:
        run_id = "run_req_" + _digest([session.instance_id, str(payload.get("request_id") or "")])[:32]
        try:
            state = self._view(session, run_id)
        except WorkbenchError as exc:
            if exc.code == "RUN_NOT_FOUND":
                return None
            raise
        fingerprint = self._fingerprint(
            session, str(payload.get("task_id") or ""), payload.get("params", {}), payload.get("revision"), None,
        )
        if state.get("workbench_request_fingerprint") != fingerprint:
            raise WorkbenchError(409, "WORKBENCH_REQUEST_CONFLICT", "同一运行请求的输入已改变")
        return state

    async def _run_worker(self, session: ExecutionSession, state: dict[str, Any]) -> dict[str, Any]:
        # Cancellation of an asyncio wrapper cannot stop an already running thread.
        worker = asyncio.get_running_loop().run_in_executor(None, copy_context().run, self._execute, session, state)
        return await await_claimed_work(worker, lambda: self.cancel(session, state["run_id"], state["state_version"]))

    def _launch(self, session: ExecutionSession, state: dict[str, Any], lease: Any) -> None:
        task = asyncio.create_task(self._run_worker(session, state))
        self.workers.add(task)

        def finished(done: asyncio.Task) -> None:
            # A task cancelled before its first event loop tick never enters its own finally block.
            self.workers.discard(done)
            lease.__exit__(None, None, None)
            if not done.cancelled():
                done.exception()

        task.add_done_callback(finished)

    async def resume(self, session: ExecutionSession, run_id: str, expected_version: int) -> dict[str, Any]:
        lease = claim_execution(session.session_id)
        lease.__enter__()
        try:
            with session.store.claim_workbench_execution(run_id):
                state = self._view(session, run_id)
                if self._is_data(state) or state["status"] != "paused" or state["state_version"] != expected_version:
                    raise WorkbenchError(409, "WORKBENCH_STATE_CHANGED", "运行状态已变化")
                self.check_reload_access(session)
                self._stop_marker(session, state).unlink(missing_ok=True)
                state.update(status="pending", error=None, attempt_start_version=state["state_version"] + 1)
                session.store.save_state(run_id, state)
            self._launch(session, state, lease)
        except BaseException:
            lease.__exit__(None, None, None)
            raise
        return self.project(state)

    async def execute_in_turn(
        self, session: ExecutionSession, turn_id: str, task_id: str, params: dict[str, Any],
        on_accepted: Callable[[dict[str, Any]], None], *, origin: str | None = None, revision: str | None = None,
    ) -> dict[str, Any]:
        preparation = asyncio.create_task(asyncio.to_thread(
            self._prepare, session, task_id, params, _digest([turn_id, task_id, params]), revision, turn_id, origin=origin,
        ))
        state, created = await await_claimed_work(preparation)
        on_accepted(self.project(state))
        if created:
            state = await self._run_worker(session, state)
        return self.project(state)
