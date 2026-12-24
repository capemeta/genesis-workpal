"""Deterministic 10-primitive runner with bounded AI self-healing and unprivileged transform execution."""

from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any, Callable, Literal
from urllib.parse import quote, urlparse
import uuid

from jiuwenswarm.genesis_automation.compiler import load_compiled_skill
from jiuwenswarm.genesis_automation.run_state import RunStateStore
from jiuwenswarm.genesis_workbench.errors import WorkbenchError

logger = logging.getLogger(__name__)

MAX_HEALS_PER_RUN = 3
TRANSFORM_TIMEOUT_S = 60

StepExecutor = Callable[[dict[str, Any], dict[str, Any], dict[str, Any]], dict[str, Any]]
SelfHealResolver = Callable[[dict[str, Any], dict[str, Any], str], dict[str, Any] | None]
OutcomeVerifier = Callable[[dict[str, Any]], Literal["applied", "not_applied", "unknown"]]
_MUTATING_STEPS = frozenset({"click", "fill", "select", "foreach_row"})
_PRE_DISPATCH_FAILURES = frozenset({"locator_not_found", "executor_not_configured", "policy_blocked", "requires_human_confirmation"})

_FORBIDDEN_ENV_PREFIXES = (
    "PLAYWRIGHT_MCP_",
    "PLAYWRIGHT_CDP_",
    "GENESIS_",
    "OPENAI_",
    "ANTHROPIC_",
    "AZURE_",
    "AWS_",
)
_FORBIDDEN_ENV_SUBSTRINGS = ("TOKEN", "SECRET", "API_KEY", "PASSWORD", "COOKIE")


def build_unprivileged_transform_env() -> dict[str, str]:
    """Strip all browser CDP tokens, model API keys, and auth secrets before spawning transform.py."""
    clean: dict[str, str] = {}
    for key, val in os.environ.items():
        upper = key.upper()
        if any(upper.startswith(p) for p in _FORBIDDEN_ENV_PREFIXES):
            continue
        if any(sub in upper for sub in _FORBIDDEN_ENV_SUBSTRINGS):
            continue
        clean[key] = val
    clean["WORKPAL_TRANSFORM_UNPRIVILEGED"] = "1"
    return clean


def execute_unprivileged_transform(
    transform_path: Path,
    input_json: Path,
    runs_base_dir: Path,
    run_id: str,
    *,
    expected_sha256: str = "",
    timeout_s: int = TRANSFORM_TIMEOUT_S,
) -> dict[str, Any]:
    """Run scripts/transform.py in a credential-stripped child process after SHA-256 verification."""
    if not transform_path.is_file():
        raise WorkbenchError(404, "TRANSFORM_NOT_FOUND", "未找到技能数据变换脚本 transform.py")
    if not expected_sha256:
        raise WorkbenchError(403, "TRANSFORM_UNSIGNED", "缺少脚本完整性哈希，已拒绝执行未校验的 transform.py")
    actual_sha = hashlib.sha256(transform_path.read_bytes()).hexdigest()
    if actual_sha != expected_sha256:
        raise WorkbenchError(403, "TRANSFORM_INTEGRITY_MISMATCH", "transform.py 完整性校验失败（文件可能被篡改），已拒绝执行")
    if not input_json.is_file():
        raise WorkbenchError(400, "TRANSFORM_INPUT_MISSING", "缺少待变换的原始数据文件 raw_records.json")

    proc = subprocess.run(
        [sys.executable, str(transform_path), str(input_json), str(runs_base_dir), run_id],
        capture_output=True,
        text=True,
        timeout=timeout_s,
        env=build_unprivileged_transform_env(),
        cwd=str(input_json.parent),
        check=False,
    )
    if proc.returncode != 0:
        err_tail = (proc.stderr or proc.stdout or "transform failed")[-400:]
        raise WorkbenchError(500, "TRANSFORM_FAILED", f"数据变换脚本执行失败: {err_tail}")
    raw_out = (proc.stdout or "").strip()
    try:
        parsed = json.loads(raw_out.splitlines()[-1]) if raw_out else {}
        return parsed if isinstance(parsed, dict) else {"raw_output": raw_out[:400]}
    except ValueError:
        return {"raw_output": raw_out[:400]}


class AutomationSkillRunner:
    """Host interpreter executing 10 deterministic primitives with idempotent resume & bounded healing."""

    def __init__(
        self,
        *,
        run_store: RunStateStore | None = None,
        skills_dir: Path | None = None,
        step_executor: StepExecutor | None = None,
        heal_resolver: SelfHealResolver | None = None,
        require_same_workflow_on_resume: bool = False,
        protect_workbench_effects: bool = False,
        stop_requested: Callable[[], bool] | None = None,
        loaded_definition: dict[str, Any] | None = None,
        check_authorization: Callable[[], None] | None = None,
    ) -> None:
        self.run_store = run_store or RunStateStore()
        self.skills_dir = skills_dir
        self.step_executor = step_executor
        self.heal_resolver = heal_resolver
        self.require_same_workflow_on_resume = require_same_workflow_on_resume
        self.protect_workbench_effects = protect_workbench_effects
        self.stop_requested = stop_requested
        self.loaded_definition = loaded_definition
        self.check_authorization = check_authorization

    def run_skill(
        self,
        skill_slug: str,
        *,
        params: dict[str, Any] | None = None,
        run_id: str | None = None,
        trigger: str = "manual",
        approved_checkpoint: bool = False,
        skip_current_checkpoint: bool = False,
        desktop_online: bool = True,
        checkpoint_id: str = "",
        request_id: str = "",
        expected_state_version: int | None = None,
    ) -> dict[str, Any]:
        if self.protect_workbench_effects:
            if request_id:
                if run_id or not re.fullmatch(r"[A-Za-z0-9_-]{8,80}", request_id):
                    raise WorkbenchError(400, "INVALID_WORKBENCH_REQUEST", "请提供有效的新运行请求标识")
                return self._start_workbench_request(skill_slug, params, trigger, desktop_online, request_id)
            execution_id = run_id or f"run_{uuid.uuid4().hex[:12]}"
            with self.run_store.claim_workbench_execution(execution_id):
                if expected_state_version is not None:
                    current = self.run_store.get_state(execution_id)
                    if current.get("state_version") != expected_state_version:
                        raise WorkbenchError(409, "WORKBENCH_STATE_CHANGED", "运行状态已变化")
                return self._execute_skill(
                    skill_slug, params, run_id, trigger, approved_checkpoint, skip_current_checkpoint, desktop_online,
                    checkpoint_id, execution_id,
                )
        return self._execute_skill(
            skill_slug, params, run_id, trigger, approved_checkpoint, skip_current_checkpoint, desktop_online,
            checkpoint_id, None,
        )

    def _start_workbench_request(
        self, skill_slug: str, params: dict[str, Any] | None, trigger: str, desktop_online: bool, request_id: str,
    ) -> dict[str, Any]:
        execution_id = "run_req_" + hashlib.sha256(request_id.encode("utf-8")).hexdigest()[:32]
        data = json.dumps([skill_slug, params or {}, trigger], ensure_ascii=False, sort_keys=True).encode("utf-8")
        fingerprint = hashlib.sha256(data).hexdigest()
        with self.run_store.claim_workbench_execution(execution_id):
            try:
                previous = self.run_store.get_state(execution_id)
            except WorkbenchError as exc:
                if exc.code != "RUN_NOT_FOUND":
                    raise
                return self._execute_skill(
                    skill_slug, params, None, trigger, False, False, desktop_online, "", execution_id, fingerprint,
                )
            if previous.get("workbench_request_fingerprint") != fingerprint:
                raise WorkbenchError(409, "WORKBENCH_REQUEST_CONFLICT", "相同请求标识已用于不同的运行参数")
            if previous.get("workbench_effect") and (previous.get("pending_checkpoint") or {}).get("kind") != "unknown_outcome":
                return self.run_store.hold_workbench_effect(previous, "上次执行已发起操作，需先核对业务结果")
            return previous

    def _execute_skill(
        self,
        skill_slug: str,
        params: dict[str, Any] | None,
        run_id: str | None,
        trigger: str,
        approved_checkpoint: bool,
        skip_current_checkpoint: bool,
        desktop_online: bool,
        checkpoint_id: str,
        execution_id: str | None,
        request_fingerprint: str = "",
    ) -> dict[str, Any]:
        loaded = self.loaded_definition or load_compiled_skill(skill_slug, skills_dir=self.skills_dir)
        manifest = loaded["manifest"]
        steps: list[dict[str, Any]] = loaded["steps"]
        locators: dict[str, Any] = dict(loaded["locators"])

        if run_id:
            state = self.run_store.get_state(run_id)
        else:
            state = self.run_store.create_run(
                skill_slug=skill_slug, params=params, trigger=trigger, run_id=execution_id,
                request_fingerprint=request_fingerprint,
            )

        if self.protect_workbench_effects and run_id:
            if state.get("skill_slug") != skill_slug:
                raise WorkbenchError(409, "WORKBENCH_RUN_SKILL_CHANGED", "运行记录对应其他技能")
            previous = state.get("pending_checkpoint") or {}
            if state.get("status") in {"completed", "aborted"} or previous.get("kind") == "unknown_outcome":
                return state
            if state.get("workbench_effect"):
                return self.run_store.hold_workbench_effect(state, "上次执行已发起操作，需先核对业务结果")
            if approved_checkpoint or skip_current_checkpoint:
                if previous.get("kind") != "high_risk_confirm" or not checkpoint_id or previous.get("checkpoint_id") != checkpoint_id:
                    raise WorkbenchError(409, "WORKBENCH_APPROVAL_STALE", "当前审批已变化，请重新复核待执行步骤")

        if self.require_same_workflow_on_resume:
            data = json.dumps([manifest, steps, locators], ensure_ascii=False, sort_keys=True).encode("utf-8")
            version = hashlib.sha256(data).hexdigest()
            if run_id and state.get("workflow_version") != version:
                raise WorkbenchError(409, "SKILL_VERSION_CHANGED", "技能已更新，请重新开始执行")
            state["workflow_version"] = version

        cid = state["run_id"]
        if not steps:
            state.update(status="failed", error="WORKBENCH_STEPS_REQUIRED")
            return self.run_store.save_state(cid, state)
        if not desktop_online:
            state["status"] = "skipped_offline"
            state["error"] = "DESKTOP_OFFLINE: 桌面客户端离线，将在下次启动时提示补跑"
            return self.run_store.save_state(cid, state)

        state["status"] = "running"
        state["pending_checkpoint"] = None
        state = self.run_store.save_state(cid, state)

        run_dir = self.run_store.base_dir / cid
        raw_records_path = run_dir / "data" / "raw_records.json"
        pending_patch: dict[str, dict[str, Any]] = dict(state.get("pending_patch") or {})

        idx = int(state.get("current_step_index") or 0)
        raw_run_params: dict[str, Any] = state.get("params") if isinstance(state.get("params"), dict) else {}
        run_params = self._resolve_runtime_params(
            raw_run_params,
            manifest.get("params_schema") if isinstance(manifest.get("params_schema"), list) else [],
        )
        allowed_origins = [
            str(o).strip().lower()
            for o in (manifest.get("allowed_origins") or [])
            if str(o).strip()
        ]
        while idx < len(steps):
            if self.check_authorization is not None:
                self.check_authorization()
            if self.stop_requested is not None and self.stop_requested():
                return self._stop_before_dispatch(state)
            raw_step = steps[idx]
            step = self._bind_step_params(raw_step, run_params, allowed_origins=allowed_origins)
            if "state_version" in state and step.get("op") in {"capture_api", "wait_for"}:
                step["expected_page_url"] = state.get("verified_page_url") or manifest.get("target_url")
            step_id = str(step.get("step_id") or f"step_{idx + 1:02d}")
            op = str(step.get("op") or "")
            step_locator = self._bind_locator_params(
                dict(locators.get(step_id) or {}),
                run_params,
                allowed_origins=allowed_origins,
            )

            # User already completed the paused high-risk step manually: skip re-executing it!
            if skip_current_checkpoint and (op == "human_checkpoint" or step.get("high_risk")):
                skip_current_checkpoint = False
                state["trace"].append(
                    {
                        "step_id": step_id,
                        "op": op,
                        "status": "manual_done",
                        "intent": step.get("intent") or "",
                    },
                )
                idx += 1
                state["current_step_index"] = idx
                self.run_store.save_state(cid, state)
                continue

            # High-risk human checkpoint pauses unless explicitly resumed with approval.
            if (op == "human_checkpoint" or step.get("high_risk")) and not approved_checkpoint:
                state["status"] = "waiting_human"
                state["current_step_index"] = idx
                state["pending_checkpoint"] = {
                    "kind": "high_risk_confirm",
                    "step_id": step_id,
                    "op": op,
                    "intent": step.get("intent") or "高危操作确认",
                    "allowed_origins": manifest.get("allowed_origins") or [],
                }
                if self.protect_workbench_effects:
                    state["pending_checkpoint"]["checkpoint_id"] = uuid.uuid4().hex
                return self.run_store.save_state(cid, state)
            approved_checkpoint = False

            if op == "run_transform":
                t_path_str = loaded.get("transform_path")
                if not t_path_str:
                    state.update(status="failed", error="TRANSFORM_NOT_FOUND")
                    return self.run_store.save_state(cid, state)
                expected_sha = str((manifest.get("integrity") or {}).get("transform_sha256") or "")
                try:
                    result = execute_unprivileged_transform(
                        Path(t_path_str), raw_records_path, self.run_store.base_dir, cid, expected_sha256=expected_sha,
                    )
                except (WorkbenchError, OSError, subprocess.TimeoutExpired) as exc:
                    code = exc.code if isinstance(exc, WorkbenchError) else "TRANSFORM_FAILED"
                    state.update(status="failed", error=code)
                    self.run_store.save_state(cid, state)
                    if isinstance(exc, WorkbenchError):
                        raise
                    return state
                if self.protect_workbench_effects:
                    file_path = result.get("file_path")
                    artifact = Path(file_path).resolve() if isinstance(file_path, str) and file_path else None
                    if (
                        artifact is None or not artifact.is_relative_to(run_dir.resolve())
                        or not artifact.is_file() or artifact.stat().st_size == 0
                    ):
                        state.update(status="failed", error="TRANSFORM_OUTPUT_UNVERIFIED")
                        return self.run_store.save_state(cid, state)
                if result.get("file_path"):
                    state["artifacts"].append(result)
                state["trace"].append({"step_id": step_id, "op": op, "status": "done", "detail": result.get("filename") or "ok"})
                idx += 1
                state["current_step_index"] = idx
                self.run_store.save_state(cid, state)
                continue

            if op == "foreach_row":
                rows = self._load_batch_rows(run_dir, state.get("params") or {})
                key_field = str(step.get("idempotency_key") or "id")
                if self.protect_workbench_effects:
                    keyed_rows = self._unique_workbench_rows(rows, key_field)
                else:
                    keyed_rows = [(str(row.get(key_field) or f"row_{i}"), row) for i, row in enumerate(rows)]
                for row_key, row in keyed_rows:
                    if self.stop_requested is not None and self.stop_requested():
                        return self._stop_before_dispatch(state)
                    idem_key = f"{step_id}:{row_key}" if self.protect_workbench_effects else row_key
                    if idem_key in state["completed_keys"]:
                        continue
                    exec_res = self._dispatch_tracked_step(
                        state, {**step, "row": row, "idempotency_key": row_key}, step_locator, manifest, idem_key,
                    )
                    status_str = str(exec_res.get("status") or "ok")
                    if status_str == "outcome_unknown":
                        return self.run_store.hold_workbench_effect(state, "外部记录写入结果未知，请先核对业务结果")
                    if status_str == "timeout":
                        # Timeout != did not happen: never blindly retry a mutating row write.
                        return self.run_store.mark_key_unknown_outcome(
                            cid,
                            idem_key,
                            f"批量写入键 {idem_key} 发生超时，结果未知，已暂停防止重复提交",
                        )
                    if status_str == "auth_expired":
                        state["status"] = "waiting_auth"
                        state["current_step_index"] = idx
                        state["pending_checkpoint"] = {"kind": "auth_expired", "step_id": step_id}
                        return self.run_store.save_state(cid, state)
                    if not exec_res.get("ok"):
                        state["status"] = "failed"
                        state["error"] = str(exec_res.get("error") or f"批量项 {idem_key} 执行失败")
                        return self.run_store.save_state(cid, state)
                    if self.protect_workbench_effects:
                        state["completed_keys"].append(idem_key)
                        state = self.run_store.save_state(cid, state)
                    else:
                        state = self.run_store.mark_key_completed(cid, idem_key)
                state["trace"].append({"step_id": step_id, "op": op, "status": "done", "count": len(rows)})
                idx += 1
                state["current_step_index"] = idx
                self.run_store.save_state(cid, state)
                continue

            # Standard browser primitive execution with bounded AI self-healing on locator failure.
            exec_res = self._dispatch_tracked_step(state, step, step_locator, manifest, step_id)
            res_status = str(exec_res.get("status") or ("ok" if exec_res.get("ok") else "error"))

            if res_status == "outcome_unknown":
                return self.run_store.hold_workbench_effect(state, "外部操作结果未知，请先核对业务结果")

            if res_status == "requires_human_confirmation":
                state.update(status="waiting_human", current_step_index=idx, pending_checkpoint={
                    "kind": "manual_required", "step_id": step_id, "op": op,
                    "reason": "浏览器要求用户在页面中确认此操作。",
                })
                return self.run_store.save_state(cid, state)

            if res_status == "auth_expired":
                state["status"] = "waiting_auth"
                state["current_step_index"] = idx
                state["pending_checkpoint"] = {"kind": "auth_expired", "step_id": step_id}
                return self.run_store.save_state(cid, state)

            if res_status == "timeout" and op in {"click", "fill", "select"}:
                return self.run_store.mark_key_unknown_outcome(
                    cid,
                    step_id,
                    f"步骤 {step_id} 执行超时，结果未知，禁止自动重试",
                )

            if not exec_res.get("ok") and res_status == "locator_not_found":
                if int(state.get("heal_count") or 0) >= MAX_HEALS_PER_RUN or self.heal_resolver is None:
                    state["status"] = "waiting_human"
                    state["current_step_index"] = idx
                    state["pending_checkpoint"] = {
                        "kind": "heal_exhausted",
                        "step_id": step_id,
                        "intent": step.get("intent") or step_id,
                        "reason": f"定位失败且已达单次运行自愈上限 ({MAX_HEALS_PER_RUN})，请人工接管",
                    }
                    return self.run_store.save_state(cid, state)

                healed_locator = self.heal_resolver(step, manifest, loaded["skill_md"])
                if self.stop_requested is not None and self.stop_requested():
                    return self._stop_before_dispatch(state)
                if not isinstance(healed_locator, dict) or not healed_locator:
                    state["status"] = "waiting_human"
                    state["current_step_index"] = idx
                    state["pending_checkpoint"] = {
                        "kind": "heal_failed",
                        "step_id": step_id,
                        "intent": step.get("intent") or step_id,
                    }
                    return self.run_store.save_state(cid, state)

                state["heal_count"] = int(state.get("heal_count") or 0) + 1
                retry_res = self._dispatch_tracked_step(state, step, healed_locator, manifest, step_id)
                if not retry_res.get("ok"):
                    if retry_res.get("status") == "outcome_unknown":
                        return self.run_store.hold_workbench_effect(state, "重新定位后的操作结果未知，请先核对业务结果")
                    state["status"] = "waiting_human"
                    state["current_step_index"] = idx
                    state["pending_checkpoint"] = {"kind": "heal_retry_failed", "step_id": step_id}
                    return self.run_store.save_state(cid, state)
                pending_patch[step_id] = healed_locator
                state["pending_patch"] = pending_patch
                exec_res = retry_res

            if exec_res.get("ok") is not True:
                state["status"] = "failed"
                state["current_step_index"] = idx
                state["error"] = str(exec_res.get("error") or f"步骤 {step_id} 执行失败")
                return self.run_store.save_state(cid, state)

            if op in {"capture_api", "fetch_paginated"} and not isinstance(exec_res.get("records"), list):
                state.update(status="failed", error="CAPTURE_RECORDS_REQUIRED")
                return self.run_store.save_state(cid, state)
            if isinstance(exec_res.get("records"), list):
                raw_records_path.write_text(
                    json.dumps(exec_res["records"], ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                if "state_version" in state:
                    state["observed_rows"] = len(exec_res["records"])

            if "state_version" in state and op == "navigate":
                state["verified_page_url"] = step.get("url")
            state["trace"].append(
                {
                    "step_id": step_id,
                    "op": op,
                    "status": "healed" if step_id in pending_patch else "done",
                    "intent": step.get("intent") or "",
                },
            )
            idx += 1
            state["current_step_index"] = idx
            RunStateStore.record_progress(state)
            self.run_store.save_state(cid, state)

        if self.stop_requested is not None and self.stop_requested():
            return self._stop_before_dispatch(state)
        if self.check_authorization is not None:
            self.check_authorization()
        state["status"] = "completed"
        state["error"] = None
        return self.run_store.save_state(cid, state)

    def _stop_before_dispatch(self, state: dict[str, Any]) -> dict[str, Any]:
        status = "paused" if "state_version" in state else "aborted"
        state.update(status=status, pending_checkpoint=None, error="USER_ABORTED")
        return self.run_store.save_state(state["run_id"], state)

    @staticmethod
    def _unique_workbench_rows(rows: list[dict[str, Any]], key_field: str) -> list[tuple[str, dict[str, Any]]]:
        by_key: dict[str, dict[str, Any]] = {}
        for row in rows:
            value = row.get(key_field)
            if type(value) is not int and (not isinstance(value, str) or not value.strip()):
                raise WorkbenchError(400, "WORKBENCH_ROW_KEY_REQUIRED", "每条待写入记录都需要可核对的业务键")
            key = str(value).strip()
            if key in by_key and by_key[key] != row:
                raise WorkbenchError(409, "WORKBENCH_DUPLICATE_ROW_KEY", "批次中同一个业务键对应不同记录")
            by_key[key] = row
        return list(by_key.items())

    def _dispatch_tracked_step(
        self, state: dict[str, Any], step: dict[str, Any], locator: dict[str, Any], manifest: dict[str, Any], key: str,
    ) -> dict[str, Any]:
        op = str(step.get("op") or "")
        if not self.protect_workbench_effects or op not in _MUTATING_STEPS:
            return self._dispatch_step(step, locator, manifest)
        operation_id = hashlib.sha256(f"{state['run_id']}:{key}".encode("utf-8")).hexdigest()
        state["workbench_effect"] = {
            "operation_id": operation_id,
            "key": key,
            "step_id": step.get("step_id") or key,
            "op": op,
            "target_app_id": manifest.get("app_id"),
            "record_key": step.get("idempotency_key") or "",
        }
        self.run_store.save_state(state["run_id"], state)
        try:
            result = self._dispatch_step({**step, "operation_id": operation_id}, locator, manifest)
        except Exception as exc:
            logger.debug("[workbench] browser action interrupted (%s)", type(exc).__name__)
            return {"ok": False, "status": "outcome_unknown"}
        if not isinstance(result, dict) or (not result.get("ok") and result.get("status") not in _PRE_DISPATCH_FAILURES):
            return {"ok": False, "status": "outcome_unknown"}
        state.pop("workbench_effect", None)
        return result

    def verify_workbench_outcome(self, run_id: str, operation_id: str, verify: OutcomeVerifier) -> dict[str, Any]:
        """Settle a pending write using a registered business-side, read-only verifier."""
        if not self.protect_workbench_effects:
            raise WorkbenchError(403, "WORKBENCH_VERIFIER_UNAVAILABLE", "当前入口未启用业务结果核对")
        with self.run_store.claim_workbench_execution(run_id):
            state = self.run_store.get_state(run_id)
            effect = state.get("workbench_effect") or {}
            last_verification = state.get("workbench_last_verification") or {}
            if operation_id and not effect and operation_id == last_verification.get("operation_id"):
                return state
            if not operation_id or operation_id != effect.get("operation_id"):
                raise WorkbenchError(409, "WORKBENCH_OUTCOME_CHANGED", "当前待核对的操作已变化")
            try:
                outcome = verify(dict(effect))
            except OSError:
                outcome = "unknown"
            if outcome not in {"applied", "not_applied"}:
                return self.run_store.hold_workbench_effect(state, "业务系统尚未提供可确认的操作结果")
            if outcome == "applied":
                if effect["op"] == "foreach_row":
                    if effect["key"] not in state["completed_keys"]:
                        state["completed_keys"].append(effect["key"])
                else:
                    state["current_step_index"] += 1
                state["trace"].append({"step_id": effect["step_id"], "op": effect["op"], "status": "verified_applied"})
            state["unknown_outcome_keys"] = [key for key in state.get("unknown_outcome_keys", []) if key != effect["key"]]
            state["status"] = "paused"
            state["pending_checkpoint"] = None
            state["workbench_last_verification"] = {"operation_id": operation_id, "outcome": outcome}
            state.pop("workbench_effect", None)
            return self.run_store.save_state(run_id, state)

    def _dispatch_step(
        self,
        step: dict[str, Any],
        locator: dict[str, Any],
        manifest: dict[str, Any],
    ) -> dict[str, Any]:
        if self.step_executor is None:
            return {
                "ok": False,
                "status": "executor_not_configured",
                "error": "DESKTOP_EXECUTOR_UNAVAILABLE: 未连接到桌面浏览器自动化执行器，已拒绝空跑",
            }
        return self.step_executor(step, locator, manifest)

    @staticmethod
    def _resolve_runtime_params(
        params: dict[str, Any],
        params_schema: list[dict[str, Any]],
    ) -> dict[str, Any]:
        resolved: dict[str, Any] = dict(params or {})
        missing: list[dict[str, str]] = []
        for item in params_schema or []:
            if not isinstance(item, dict):
                continue
            p_name = str(item.get("name") or "").strip()
            if not p_name:
                continue
            val = resolved.get(p_name)
            if val is None or (isinstance(val, str) and not val.strip()):
                default_val = item.get("default")
                if default_val is not None and str(default_val).strip() != "":
                    resolved[p_name] = default_val
                elif bool(item.get("required")):
                    missing.append({"name": p_name, "label": str(item.get("label") or p_name)})
        if missing:
            names = "、".join(m["label"] for m in missing)
            raise WorkbenchError(
                400,
                "MISSING_REQUIRED_PARAMS",
                f"缺少必填执行参数：{names}",
                detail={"missing": missing},
            )
        return resolved

    @staticmethod
    def _validate_same_origin_url(url_value: str, allowed_origins: list[str]) -> None:
        if not allowed_origins or not url_value:
            return
        parsed = urlparse(url_value.strip())
        if parsed.scheme in {"http", "https"} and parsed.netloc:
            origin = f"{parsed.scheme}://{parsed.netloc}".lower()
            if origin not in allowed_origins:
                raise WorkbenchError(
                    403,
                    "PARAM_ORIGIN_FORBIDDEN",
                    f"参数替换后的目标地址超出技能允许域名范围: {origin}",
                )

    @staticmethod
    def _render_template(template: str, params: dict[str, Any], *, url: bool = False) -> str:
        """Substitute each original slot once. User data is never another template."""
        def replace(match: re.Match) -> str:
            name = match.group(1)
            if name not in params or params[name] is None:
                raise WorkbenchError(400, "MISSING_REQUIRED_PARAMS", "Missing workflow input")
            value = str(params[name])
            if url and "?" in template[:match.start()]:
                return quote(value, safe="")
            return value

        return re.sub(r"\{\{([^{}]*)\}\}", replace, template)

    @classmethod
    def _bind_step_params(
        cls,
        step: dict[str, Any],
        params: dict[str, Any],
        *,
        allowed_origins: list[str] | None = None,
    ) -> dict[str, Any]:
        bound = dict(step)
        param_name = str(bound.get("param_name") or "").strip()
        if param_name:
            if param_name not in params or params[param_name] is None:
                raise WorkbenchError(400, "MISSING_REQUIRED_PARAMS", "Missing workflow input")
            bound["value"] = str(params[param_name])
        for field in ("value", "url", "intent", "api_url_pattern"):
            if field == "value" and param_name:
                continue
            raw_val = bound.get(field)
            if isinstance(raw_val, str) and "{{" in raw_val:
                raw_val = cls._render_template(raw_val, params, url=field == "url")
                if field == "url":
                    cls._validate_same_origin_url(raw_val, allowed_origins or [])
                bound[field] = raw_val
        return bound

    @classmethod
    def _bind_locator_params(
        cls,
        locator: dict[str, Any],
        params: dict[str, Any],
        *,
        allowed_origins: list[str] | None = None,
    ) -> dict[str, Any]:
        if not locator:
            return dict(locator)
        bound = dict(locator)
        for field in ("name", "text", "aria_label", "container_text", "href", "url_pattern"):
            raw_val = bound.get(field)
            if isinstance(raw_val, str) and "{{" in raw_val:
                raw_val = cls._render_template(raw_val, params, url=field == "href")
                if field == "href":
                    cls._validate_same_origin_url(raw_val, allowed_origins or [])
                bound[field] = raw_val
        return bound

    @staticmethod
    def _load_batch_rows(run_dir: Path, params: dict[str, Any]) -> list[dict[str, Any]]:
        if isinstance(params.get("rows"), list):
            return [r for r in params["rows"] if isinstance(r, dict)]
        payload_path = run_dir / "data" / "fill_payload.json"
        if payload_path.is_file():
            try:
                raw = json.loads(payload_path.read_text(encoding="utf-8"))
                if isinstance(raw, list):
                    return [r for r in raw if isinstance(r, dict)]
            except (OSError, ValueError):
                return []
        return []
