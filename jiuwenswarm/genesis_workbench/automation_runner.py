"""Deterministic Definition v2.1 automation flow runner (0-LLM execution).

Executes `purpose: "automation"` workflows including:
- `flow.if` with Kleene 3-valued `ConditionExpr`
- `table.for_each_row` across up to 500–2000 pages with:
  - Page-level batch scanning (`POST /automation/scan-table`)
  - Intra-page duplicate key collision hard block (`ROW_KEY_COLLISION`)
  - Processed-key set difference supporting both `in_place` and `shrink_on_mutate` pagination
  - Two-phase WAL ledger (`dispatching` -> `final`) preventing double-submission on crash/resume
  - HMAC-hashed `row_key_hash` and masked `display_label`
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import hmac
import json
from pathlib import Path
import re
import time
from typing import Any, Literal, Protocol
import uuid

import httpx
from pydantic import BaseModel, ConfigDict, Field

from jiuwenswarm.common.paths import get_workspace_root_dir
from jiuwenswarm.genesis_automation.run_state import RunStateStore
from .automation_dataset import AutomationDatasetStore
from .automation_flow import (
    DEFAULT_MAX_PAGES,
    DEFAULT_MAX_ROWS,
    evaluate_condition,
    validate_automation_document,
    validate_strategy,
)
from .automation_safety import TrialEvidenceStore
from .errors import WorkbenchError
from .verification import StrictModel

_SENSITIVE_NUMBER_RE = re.compile(r"\d{7,}")
_MAX_RESCANS_PER_PAGE = 200


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _mask_display_label(raw: str) -> str:
    cleaned = re.sub(r"\s+", " ", str(raw or "")).strip()[:80]
    if not cleaned:
        return "未命名记录"
    return _SENSITIVE_NUMBER_RE.sub(lambda m: f"{m.group(0)[:3]}****{m.group(0)[-4:]}", cleaned)


def _hmac_row_key(namespace: str, raw_key: str) -> str:
    digest_hex = hmac.new(
        namespace.encode("utf-8"),
        str(raw_key or "").encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"hmac:{digest_hex[:32]}"


class AutomationPreflightRequest(StrictModel):
    app_id: str
    agent_id: str
    mode: str
    tab_id: str = Field(min_length=1, max_length=128)
    expected_origin: str | None = Field(default=None, max_length=256)
    inputs: dict[str, Any] = Field(default_factory=dict)


class ResolveUnknownRowRequest(StrictModel):
    app_id: str
    agent_id: str
    mode: str
    row_key_hash: str = Field(pattern=r"^hmac:[0-9a-f]{32}$")
    resolution: Literal["mark_succeeded", "retry_once"]


class UploadDatasetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    app_id: str = Field(min_length=1, max_length=128)
    agent_id: str = Field(min_length=1, max_length=128)
    mode: str = Field(min_length=1, max_length=64)
    filename: str = Field(min_length=1, max_length=120)
    content_base64: str = Field(min_length=1, max_length=15_000_000)
    max_rows: int = Field(default=DEFAULT_MAX_ROWS, ge=1, le=20000)


class ConfirmHealRequest(StrictModel):
    app_id: str
    agent_id: str
    mode: str
    action: Literal["confirm_heal", "reject_heal"]
    candidate_index: int | None = Field(default=None, ge=0, le=20)
    save_patch_as_draft: bool = False
    draft_id: str | None = Field(default=None, pattern=r"^wbd_[0-9a-f]{64}$")
    expected_edit_version: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class AutomationRunRequest(StrictModel):
    app_id: str
    agent_id: str
    mode: str
    tab_id: str = Field(min_length=1, max_length=128)
    expected_origin: str | None = Field(default=None, max_length=256)
    execution_mode: Literal["dry_run", "sample_trial", "execute"] = "dry_run"
    sample_limit: int = Field(default=3, ge=1, le=50)
    confirm_write_batch: bool = False
    confirmation_token: str | None = Field(default=None, pattern=r"^wbc_[0-9a-f]{32}$")
    request_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{8,80}$")
    resume_from_human: bool = False
    dataset_id: str | None = Field(default=None, pattern=r"^ds_[0-9a-f]{24}$")
    single_step_id: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]{0,62}$")
    inputs: dict[str, Any] = Field(default_factory=dict)
    resume_run_id: str | None = Field(default=None, pattern=r"^run_[A-Za-z0-9_-]{4,60}$")


class AutomationDomDriver(Protocol):
    def scan_table(self, tab_id: str, payload: dict[str, Any]) -> dict[str, Any]: ...
    def exec_step(self, tab_id: str, payload: dict[str, Any]) -> dict[str, Any]: ...
    def set_mask(self, tab_id: str, payload: dict[str, Any]) -> dict[str, Any]: ...
    def observe_candidates(self, tab_id: str, payload: dict[str, Any]) -> dict[str, Any]: ...


class ElectronAutomationBridgeClient:
    """Direct local HTTP client to Electron Main's authenticated target resolver bridge."""

    def __init__(self, endpoints_path: Path | None = None, timeout_s: float = 20.0) -> None:
        self.endpoints_path = endpoints_path or (
            get_workspace_root_dir() / "runtime_state" / "electron-browser-endpoints.json"
        )
        self.timeout_s = timeout_s

    def _load_endpoint(self) -> tuple[str, str]:
        if not self.endpoints_path.is_file():
            raise WorkbenchError(503, "WORKBENCH_ELECTRON_UNAVAILABLE", "未检测到桌面浏览器执行桥，请在桌面端打开业务页后重试")
        try:
            data = json.loads(self.endpoints_path.read_text(encoding="utf-8"))
            base = str(data.get("target_resolver") or "").rstrip("/")
            token = str((data.get("env_json") or {}).get("PLAYWRIGHT_MCP_TARGET_RESOLVER_TOKEN") or "")
            if not base.startswith("http://127.0.0.1:") or not token:
                raise ValueError("invalid endpoint")
            return base, token
        except (OSError, ValueError, TypeError) as exc:
            raise WorkbenchError(503, "WORKBENCH_ELECTRON_UNAVAILABLE", "桌面浏览器执行桥配置不可用") from exc

    def _post(self, route: str, tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        base, token = self._load_endpoint()
        try:
            with httpx.Client(timeout=self.timeout_s, trust_env=False) as client:
                resp = client.post(
                    f"{base}{route}",
                    headers={"Authorization": f"Bearer {token}"},
                    json={**payload, "tabId": tab_id},
                )
            if resp.status_code != 200:
                detail = ""
                try:
                    err_body = resp.json()
                    if isinstance(err_body, dict) and err_body.get("error"):
                        detail = f" · {str(err_body['error'])[:120]}"
                except Exception:
                    pass
                raise WorkbenchError(
                    502,
                    "WORKBENCH_BRIDGE_ERROR",
                    f"桌面执行桥返回异常 ({resp.status_code}){detail}",
                )
            out = resp.json()
            return out if isinstance(out, dict) else {"ok": False, "status": "invalid_response"}
        except WorkbenchError:
            raise
        except Exception as exc:
            raise WorkbenchError(503, "WORKBENCH_ELECTRON_UNAVAILABLE", f"连接桌面浏览器执行桥失败: {exc}") from exc

    def scan_table(self, tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self._post("/automation/scan-table", tab_id, payload)

    def exec_step(self, tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        req = dict(payload)
        if (
            not req.get("dryRun")
            and "actionWaitMs" not in req
            and req.get("op") in {"browser.click", "browser.fill", "browser.select", "browser.check", "browser.download"}
        ):
            req["actionWaitMs"] = 3500
        return self._post("/automation/exec-step", tab_id, req)

    def set_mask(self, tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self._post("/automation/mask", tab_id, payload)

    def observe_candidates(self, tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self._post("/automation/observe-candidates", tab_id, payload)


class RowLedger:
    """Append-only two-phase WAL ledger persisted in runs/<run_id>/ledger.jsonl."""

    def __init__(self, path: Path, *, recover_dangling: bool = True) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.seq = 0
        self.latest_by_key: dict[str, dict[str, Any]] = {}
        self.entries: list[dict[str, Any]] = []
        self._load_existing(recover_dangling=recover_dangling)

    def _load_existing(self, *, recover_dangling: bool) -> None:
        if not self.path.is_file():
            return
        for raw_line in self.path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if not isinstance(rec, dict):
                continue
            self.seq = max(self.seq, int(rec.get("seq") or 0))
            key = rec.get("row_key_hash")
            if isinstance(key, str) and key:
                self.latest_by_key[key] = rec
            self.entries.append(rec)

        if not recover_dangling:
            return
        # Crash recovery (only under exclusive run lock): any dangling dispatching record
        # converges to unknown_outcome and is never auto-retried.
        for key, rec in list(self.latest_by_key.items()):
            if rec.get("phase") == "dispatching":
                self.append({
                    "step_id": rec.get("step_id"),
                    "page_index": rec.get("page_index"),
                    "row_key_hash": key,
                    "display_label": rec.get("display_label", "未命名记录"),
                    "phase": "final",
                    "outcome": "unknown_outcome",
                    "mutated": True,
                    "error_code": "CRASH_DURING_DISPATCH",
                })

    def append(self, record: dict[str, Any]) -> dict[str, Any]:
        self.seq += 1
        entry = {"seq": self.seq, "ts": _utc_now(), **record}
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n")
            fh.flush()
        key = entry.get("row_key_hash")
        if isinstance(key, str) and key:
            self.latest_by_key[key] = entry
        self.entries.append(entry)
        return entry

    def is_processed(self, row_key_hash: str) -> bool:
        rec = self.latest_by_key.get(row_key_hash)
        if not rec:
            return False
        outcome = rec.get("outcome")
        # Succeeded, skipped, uncertain, and unknown_outcome are NEVER re-dispatched automatically.
        return outcome in {"succeeded", "skipped_condition", "uncertain", "unknown_outcome"} or rec.get("phase") == "dispatching"


class UnifiedAutomationRunner:
    """Deterministic interpreter for Definition v2.1 automation documents."""

    def __init__(
        self,
        *,
        driver: AutomationDomDriver | None = None,
        run_store: RunStateStore | None = None,
        evidence_store: TrialEvidenceStore | None = None,
        dataset_store: AutomationDatasetStore | None = None,
        sleep_fn=time.sleep,
    ) -> None:
        self.driver = driver or ElectronAutomationBridgeClient()
        self.run_store = run_store or RunStateStore()
        self.evidence_store = evidence_store
        self.dataset_store = dataset_store
        self.sleep_fn = sleep_fn

    def _safe_set_mask(self, tab_id: str, payload: dict[str, Any]) -> None:
        setter = getattr(self.driver, "set_mask", None)
        if not callable(setter):
            return
        try:
            setter(tab_id, payload)
        except Exception:
            pass

    def _safe_observe_candidates(self, tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        observer = getattr(self.driver, "observe_candidates", None)
        if not callable(observer):
            return {"ok": False, "candidates": []}
        try:
            res = observer(tab_id, payload)
            return res if isinstance(res, dict) else {"ok": False, "candidates": []}
        except Exception:
            return {"ok": False, "candidates": []}

    def resolve_heal(
        self,
        *,
        run_id: str,
        namespace: str,
        action: Literal["confirm_heal", "reject_heal"],
        candidate_index: int | None = None,
    ) -> dict[str, Any]:
        """Approve or reject a Midscene-style localized heal proposal under the execution lock."""
        with self.run_store.claim_workbench_execution(run_id):
            state = self.run_store.get_state(run_id)
            if state.get("namespace") != namespace:
                raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "无权操作其他账号或应用的自愈建议")
            active_heal = state.get("active_heal")
            if not isinstance(active_heal, dict):
                raise WorkbenchError(409, "WORKBENCH_NO_ACTIVE_HEAL", "当前运行没有待确认的定位自愈建议")
            target_ref = str(active_heal.get("target_ref") or "")
            if action == "reject_heal":
                state["active_heal"] = None
                state["status"] = "paused"
                state["stop_reason"] = "HEAL_REJECTED"
                self.run_store.save_state(run_id, state)
                if state.get("tab_id"):
                    self._safe_set_mask(str(state["tab_id"]), {"mode": "off"})
                return {
                    "run_id": run_id,
                    "action": "reject_heal",
                    "target_ref": target_ref,
                    "status": "paused",
                    "strategies": None,
                }
            candidates = active_heal.get("candidates") or []
            if candidate_index is None or not (0 <= candidate_index < len(candidates)):
                raise WorkbenchError(400, "WORKBENCH_HEAL_CANDIDATE_INVALID", "选择的自愈候选索引无效")
            chosen = candidates[candidate_index]
            strategies = chosen.get("strategies")
            if not isinstance(strategies, list) or not strategies:
                raise WorkbenchError(400, "WORKBENCH_HEAL_CANDIDATE_INVALID", "该候选缺少有效定位策略")
            for strat in strategies:
                validate_strategy(strat)
            healed_targets = dict(state.get("healed_targets") or {})
            healed_targets[target_ref] = strategies
            state["healed_targets"] = healed_targets
            state["heal_count"] = int(state.get("heal_count") or 0) + 1
            state["active_heal"] = None
            state["status"] = "paused"
            state["stop_reason"] = "HEAL_CONFIRMED"
            self.run_store.save_state(run_id, state)
            return {
                "run_id": run_id,
                "action": "confirm_heal",
                "target_ref": target_ref,
                "strategies": strategies,
                "heal_count": state["heal_count"],
                "status": "paused",
            }

    def resolve_unknown_row(
        self,
        *,
        run_id: str,
        namespace: str,
        row_key_hash: str,
        resolution: Literal["mark_succeeded", "retry_once"],
    ) -> dict[str, Any]:
        """Record an explicit human resolution for an unknown_outcome row under the run execution lock."""
        with self.run_store.claim_workbench_execution(run_id):
            state = self.run_store.get_state(run_id)
            if state.get("namespace") != namespace:
                raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "无权操作其他账号或应用的运行账本")
            run_dir = self.run_store._resolve_run_dir(run_id)
            ledger = RowLedger(run_dir / "ledger.jsonl", recover_dangling=True)
            current = ledger.latest_by_key.get(row_key_hash)
            if not current or current.get("outcome") != "unknown_outcome":
                raise WorkbenchError(409, "WORKBENCH_ROW_NOT_UNKNOWN", "该记录当前不处于待人工核实状态")
            new_outcome = "succeeded" if resolution == "mark_succeeded" else "failed"
            entry = ledger.append({
                "step_id": current.get("step_id"),
                "page_index": current.get("page_index"),
                "row_key_hash": row_key_hash,
                "display_label": current.get("display_label", "未命名记录"),
                "phase": "final",
                "filter_result": current.get("filter_result", "true"),
                "outcome": new_outcome,
                "mutated": resolution == "mark_succeeded",
                "post_assert": "human_verified" if resolution == "mark_succeeded" else "human_allow_retry",
                "error_code": None if resolution == "mark_succeeded" else "HUMAN_RETRY_APPROVED",
            })
            counters = dict(state.get("counters") or {})
            counters["unknown_outcome"] = sum(
                1 for r in ledger.latest_by_key.values() if r.get("outcome") == "unknown_outcome"
            )
            if resolution == "mark_succeeded":
                counters["succeeded"] = int(counters.get("succeeded") or 0) + 1
            else:
                counters["failed"] = int(counters.get("failed") or 0) + 1
            state["counters"] = counters
            self.run_store.save_state(run_id, state)
            return {
                "run_id": run_id,
                "row_key_hash": row_key_hash,
                "resolution": resolution,
                "outcome": new_outcome,
                "counters": counters,
                "entry": entry,
            }

    def snapshot_result(self, run_id: str, namespace: str) -> dict[str, Any]:
        state = self.run_store.get_state(run_id)
        if state.get("namespace") != namespace:
            raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "无权访问该运行记录")
        run_dir = self.run_store._resolve_run_dir(run_id)
        ledger = RowLedger(run_dir / "ledger.jsonl", recover_dangling=False)
        final_rows = [
            {
                "seq": r.get("seq"),
                "page_index": r.get("page_index"),
                "row_key_hash": r.get("row_key_hash"),
                "display_label": r.get("display_label"),
                "outcome": r.get("outcome"),
                "filter_result": r.get("filter_result"),
                "post_assert": r.get("post_assert"),
                "error_code": r.get("error_code"),
                "duration_ms": r.get("duration_ms"),
                "ts": r.get("ts"),
            }
            for r in ledger.entries
            if r.get("phase") == "final"
        ]
        return {
            "run_id": run_id,
            "status": state.get("status"),
            "execution_mode": state.get("execution_mode"),
            "stop_reason": state.get("stop_reason"),
            "human_instruction": state.get("human_instruction"),
            "active_heal": state.get("active_heal"),
            "counters": state.get("counters") or {},
            "llm_calls": 0,
            "ledger_preview": final_rows[-100:],
            "ledger_total": len(final_rows),
        }

    def execute_single_step(
        self,
        *,
        document: dict[str, Any],
        namespace: str,
        tab_id: str,
        step_id: str,
        inputs: dict[str, Any] | None = None,
        expected_origin: str | None = None,
    ) -> dict[str, Any]:
        """Step-Over helper: run exactly one leaf step on the live page for interactive authoring/debugging."""
        validate_automation_document(document, namespace)
        body = document["revision"]["definition"]
        catalog = document["catalog"]
        targets = catalog.get("targets") or {}
        run_inputs = dict(inputs or {})

        def find_step(step_list: list[dict[str, Any]]) -> dict[str, Any] | None:
            for s in step_list:
                if s.get("id") == step_id:
                    return s
                op_s = s.get("op")
                if op_s in {"table.for_each_row", "dataset.for_each"}:
                    hit = find_step(s.get("body") or [])
                    if hit:
                        return hit
                elif op_s == "flow.if":
                    hit = find_step(s.get("then") or []) or find_step(s.get("else") or [])
                    if hit:
                        return hit
            return None

        step = find_step(body.get("steps") or [])
        if step is None:
            raise WorkbenchError(404, "WORKBENCH_STEP_NOT_FOUND", f"未找到步骤 {step_id}")
        op = step.get("op")
        if op in {"table.for_each_row", "dataset.for_each", "flow.if", "human.pause"}:
            raise WorkbenchError(400, "WORKBENCH_SINGLE_STEP_UNSUPPORTED", "容器或人工接管节点不支持单步执行，请使用预演高亮或试跑前 3 条")

        target_ref = step.get("target_ref")
        t_spec = targets.get(target_ref) if target_ref else None
        strategies = list(t_spec["strategies"]) if t_spec else []
        scope_payload: dict[str, Any] = {}
        within_ref = t_spec.get("within_ref") if t_spec else None
        if within_ref == "$current_row":
            raise WorkbenchError(
                400,
                "WORKBENCH_SINGLE_STEP_UNSUPPORTED",
                "该步骤依赖表格当前行上下文，请使用「预演高亮」或「试跑前 3 条」验证",
            )
        if within_ref and within_ref in targets:
            scope_payload = {"withinStrategies": targets[within_ref]["strategies"]}

        t0 = time.monotonic()
        # Clear any stale execution/heal overlay mask from earlier paused runs before stepping over
        self._safe_set_mask(tab_id, {"mode": "off"})
        if op == "browser.click":
            res = self.driver.exec_step(tab_id, {
                "op": "browser.click",
                "strategies": strategies,
                "dryRun": False,
                "expectedOrigin": expected_origin,
                **scope_payload,
            })
        elif op in {"browser.fill", "browser.select"}:
            binding_key = "value_binding" if op == "browser.fill" else "option_binding"
            binding = step.get(binding_key) or {}
            if binding.get("source") == "row_field":
                raise WorkbenchError(
                    400,
                    "WORKBENCH_SINGLE_STEP_UNSUPPORTED",
                    "该步骤绑定了 Excel/CSV 数据行字段，请使用「预演高亮」或「试跑前 3 条」验证",
                )
            val = binding.get("value") if binding.get("source") == "constant" else run_inputs.get(binding.get("ref"), "")
            res = self.driver.exec_step(tab_id, {
                "op": op,
                "strategies": strategies,
                "value": val,
                "dryRun": False,
                "expectedOrigin": expected_origin,
                **scope_payload,
            })
        elif op == "browser.check":
            res = self.driver.exec_step(tab_id, {
                "op": "browser.check",
                "strategies": strategies,
                "checked": bool(step.get("checked", True)),
                "dryRun": False,
                "expectedOrigin": expected_origin,
                **scope_payload,
            })
        elif op == "browser.download":
            res = self.driver.exec_step(tab_id, {
                "op": "browser.download",
                "strategies": strategies,
                "dryRun": False,
                "expectedOrigin": expected_origin,
                **scope_payload,
            })
        elif op == "browser.wait_for":
            res = self.driver.exec_step(tab_id, {
                "op": "browser.wait_for",
                "until": step.get("until", "visible"),
                "strategies": strategies,
                "timeoutMs": int(step.get("timeout_ms") or 5000),
                "expectedOrigin": expected_origin,
                **scope_payload,
            })
        elif op == "data.extract_fields":
            fields_payload = [
                {
                    "alias": f["alias"],
                    "extract": f.get("extract", "text"),
                    "attrName": f.get("attr_name"),
                    "strategies": targets[f["target_ref"]]["strategies"],
                }
                for f in (step.get("fields") or [])
                if f.get("target_ref") in targets
            ]
            res = self.driver.exec_step(tab_id, {
                "op": "data.extract_fields",
                "fields": fields_payload,
                "expectedOrigin": expected_origin,
                **scope_payload,
            })
        else:
            raise WorkbenchError(400, "WORKBENCH_SINGLE_STEP_UNSUPPORTED", f"不支持单步执行动作 {op}")

        elapsed_ms = int((time.monotonic() - t0) * 1000)
        ok_step = bool(res.get("ok"))
        status_str = str(res.get("status") or ("applied" if ok_step else "failed"))
        return {
            "run_id": f"step_{uuid.uuid4().hex[:10]}",
            "status": "completed" if ok_step else "failed",
            "execution_mode": "sample_trial",
            "single_step_id": step_id,
            "stop_reason": None if ok_step else status_str.upper(),
            "observed": res.get("observed") or {},
            "counters": {
                "pages_scanned": 0,
                "rows_seen": 1,
                "matched": 1 if ok_step else 0,
                "succeeded": 1 if ok_step else 0,
                "skipped_condition": 0,
                "skipped_already_done": 0,
                "failed": 0 if ok_step else 1,
                "uncertain": 0,
                "unknown_outcome": 0,
            },
            "llm_calls": 0,
            "duration_ms": elapsed_ms,
            "ledger_preview": [],
            "ledger_total": 0,
        }

    def execute(
        self,
        *,
        document: dict[str, Any],
        namespace: str,
        tab_id: str,
        execution_mode: Literal["dry_run", "sample_trial", "execute"] = "dry_run",
        sample_limit: int = 3,
        inputs: dict[str, Any] | None = None,
        expected_origin: str | None = None,
        resume_run_id: str | None = None,
        run_id_override: str | None = None,
        resume_from_human: bool = False,
        dataset_id: str | None = None,
    ) -> dict[str, Any]:
        validate_automation_document(document, namespace)
        run_id = resume_run_id or run_id_override or f"run_{uuid.uuid4().hex[:12]}"
        with self.run_store.claim_workbench_execution(run_id):
            return self._execute_locked(
                run_id=run_id,
                document=document,
                namespace=namespace,
                tab_id=tab_id,
                execution_mode=execution_mode,
                sample_limit=sample_limit,
                inputs=inputs,
                expected_origin=expected_origin,
                resume_run_id=resume_run_id,
                resume_from_human=resume_from_human,
                dataset_id=dataset_id,
            )

    def _execute_locked(
        self,
        *,
        run_id: str,
        document: dict[str, Any],
        namespace: str,
        tab_id: str,
        execution_mode: Literal["dry_run", "sample_trial", "execute"] = "dry_run",
        sample_limit: int = 3,
        inputs: dict[str, Any] | None = None,
        expected_origin: str | None = None,
        resume_run_id: str | None = None,
        resume_from_human: bool = False,
        dataset_id: str | None = None,
    ) -> dict[str, Any]:
        body = document["revision"]["definition"]
        catalog = document["catalog"]
        targets = catalog.get("targets") or {}
        columns = catalog.get("columns") or {}
        dataset_columns = catalog.get("dataset_columns") or {}
        extract_labels = catalog.get("extract_labels") or {}
        policy = body.get("policy") or {}
        run_inputs = dict(inputs or {})
        dry_run = execution_mode == "dry_run"
        use_mask = bool(policy.get("enable_execution_mask", True)) and not dry_run
        def_digest = document["revision"]["flow_ref"]["definition_digest"]
        max_heals = int(policy.get("max_heals_per_run") or 3)

        if resume_run_id:
            state = self.run_store.get_state(run_id)
            if state.get("namespace") != namespace:
                raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "无法跨账号或应用续跑")
            if state.get("execution_mode") != execution_mode:
                raise WorkbenchError(
                    409,
                    "WORKBENCH_RESUME_MISMATCH",
                    "续跑的执行模式与原运行不一致，请重新预检确认后启动",
                )
            if state.get("definition_digest") and state.get("definition_digest") != def_digest:
                raise WorkbenchError(
                    409,
                    "WORKBENCH_RESUME_MISMATCH",
                    "流程定义已修改，无法沿用旧运行续跑，请重新试跑或放量",
                )
            if state.get("expected_origin") and expected_origin and state.get("expected_origin") != expected_origin:
                raise WorkbenchError(
                    403,
                    "WORKBENCH_PERMISSION_CHANGED",
                    "目标页面来源与原运行不一致，已阻止续跑",
                )
        else:
            state = self.run_store.create_run(
                skill_slug=document["revision"]["flow_ref"]["task_id"],
                params=run_inputs,
                trigger=execution_mode,
                run_id=run_id,
                execution_context={
                    "namespace": namespace,
                    "execution_mode": execution_mode,
                    "tab_id": tab_id,
                    "expected_origin": expected_origin,
                    "definition_digest": def_digest,
                    "completed_pause_steps": [],
                    "human_instruction": None,
                },
            )

        completed_pause_steps: set[str] = set(state.get("completed_pause_steps") or [])
        if resume_from_human and state.get("pending_pause_step_id"):
            completed_pause_steps.add(str(state["pending_pause_step_id"]))
            state["pending_pause_step_id"] = None
            state["human_instruction"] = None

        run_dir = self.run_store._resolve_run_dir(run_id)
        ledger = RowLedger(run_dir / "ledger.jsonl", recover_dangling=True)
        extracted_path = run_dir / "extracted.jsonl"
        existing_extracted = 0
        if extracted_path.is_file():
            existing_extracted = sum(1 for ln in extracted_path.read_text(encoding="utf-8").splitlines() if ln.strip())
        counters = {
            "pages_scanned": 0,
            "rows_seen": 0,
            "matched": 0,
            "succeeded": 0,
            "skipped_condition": 0,
            "skipped_already_done": 0,
            "failed": 0,
            "uncertain": 0,
            "unknown_outcome": 0,
            "extracted": existing_extracted,
            "downloaded": 0,
        }
        for rec in ledger.latest_by_key.values():
            if rec.get("outcome") == "unknown_outcome":
                counters["unknown_outcome"] += 1

        healed_targets: dict[str, list[dict[str, Any]]] = dict(state.get("healed_targets") or {})
        heal_count = int(state.get("heal_count") or 0)
        if dataset_id:
            state["dataset_id"] = dataset_id
        effective_dataset_id = dataset_id or state.get("dataset_id")

        state["status"] = "running"
        state["active_heal"] = None
        state["completed_pause_steps"] = sorted(completed_pause_steps)
        self.run_store.save_state(run_id, state)

        stop_reason: str | None = None
        human_instruction: str | None = None
        pending_pause_step_id: str | None = None
        active_heal: dict[str, Any] | None = None
        final_status = "completed"
        variables: dict[str, Any] = {}

        def effective_strategies(target_ref: str | None) -> list[dict[str, Any]]:
            if not target_ref:
                return []
            if target_ref in healed_targets:
                return healed_targets[target_ref]
            spec = targets.get(target_ref)
            return list(spec["strategies"]) if spec else []

        def maybe_trigger_heal(step_id_h: str, target_ref_h: str | None, scope_pl: dict[str, Any]) -> bool:
            nonlocal active_heal
            if dry_run or not target_ref_h or target_ref_h not in targets or heal_count >= max_heals:
                return False
            t_spec_h = targets[target_ref_h]
            obs = self._safe_observe_candidates(tab_id, {
                "expectedOrigin": expected_origin,
                "failedTargetRef": target_ref_h,
                "targetLabel": t_spec_h.get("label", target_ref_h),
                "failedStrategies": effective_strategies(target_ref_h),
                **scope_pl,
            })
            cands = obs.get("candidates") or []
            if obs.get("ok") and cands:
                active_heal = {
                    "step_id": step_id_h,
                    "target_ref": target_ref_h,
                    "target_label": t_spec_h.get("label", target_ref_h),
                    "ticket": obs.get("ticket"),
                    "candidates": cands[:8],
                }
                return True
            return False

        def append_extracted_record(step_id_e: str, extracted_map: dict[str, Any], display_label_e: str) -> None:
            labeled: dict[str, Any] = {}
            for alias_k, raw_v in extracted_map.items():
                col_title = str(extract_labels.get(alias_k) or alias_k)
                labeled[col_title] = raw_v
            rec = {
                "step_id": step_id_e,
                "display_label": display_label_e,
                "fields": labeled,
                "ts": _utc_now(),
            }
            extracted_path.parent.mkdir(parents=True, exist_ok=True)
            with extracted_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")
                fh.flush()
            counters["extracted"] += 1

        if use_mask:
            self._safe_set_mask(tab_id, {
                "mode": "active",
                "resetControl": True,
                "statusText": f"WorkPal 正在执行「{document.get('name', '自动化流程')}」",
                "progress": {"page": 1, "maxPages": policy.get("max_pages", DEFAULT_MAX_PAGES), "succeeded": 0, "skipped": 0, "issues": 0},
            })

        def resolve_within(target_spec: dict[str, Any], row_ctx: dict[str, Any] | None) -> dict[str, Any]:
            within_ref = target_spec.get("within_ref")
            if within_ref == "$current_row" and row_ctx is not None:
                return {"withinRow": row_ctx}
            if within_ref and within_ref in targets:
                return {"withinStrategies": effective_strategies(within_ref)}
            return {}

        def probe_element(
            target_ref: str,
            within_ref: str | None,
            visible: bool,
            enabled: bool,
            row_ctx: dict[str, Any] | None = None,
        ) -> Literal["true", "false", "unknown"]:
            t_spec = targets.get(target_ref)
            if not t_spec:
                return "unknown"
            effective_within = within_ref or t_spec.get("within_ref")
            scope_payload: dict[str, Any] = {}
            if effective_within == "$current_row" and row_ctx is not None:
                scope_payload = {"withinRow": row_ctx}
            elif effective_within and effective_within in targets:
                scope_payload = {"withinStrategies": effective_strategies(effective_within)}
            res = self.driver.exec_step(tab_id, {
                "op": "element_exists",
                "strategies": effective_strategies(target_ref),
                "visible": visible,
                "enabled": enabled,
                "expectedOrigin": expected_origin,
                **scope_payload,
            })
            if not res.get("ok"):
                return "unknown"
            obs = res.get("observed") or {}
            return "true" if obs.get("exists") is True else "false"

        def run_step_list(
            steps: list[dict[str, Any]],
            *,
            row_cells: dict[str, str] | None = None,
            row_missing: set[str] | None = None,
            row_ctx: dict[str, Any] | None = None,
            row_fields: dict[str, str] | None = None,
            row_label: str = "页面记录",
        ) -> tuple[bool, str | None, bool]:
            """Return (ok, error_code, mutated_any)."""
            mutated_any = False
            for step in steps:
                op = step["op"]
                if op == "flow.if":
                    cond_val = evaluate_condition(
                        step["when"],
                        cells=row_cells,
                        cell_missing=row_missing,
                        variables=variables,
                        inputs=run_inputs,
                        probe_element=lambda tr, wr, vis, en: probe_element(tr, wr, vis, en, row_ctx),
                    )
                    if cond_val == "unknown":
                        return False, "CONDITION_UNKNOWN", mutated_any
                    branch = step.get("then") if cond_val == "true" else step.get("else")
                    if branch:
                        ok_b, err_b, mut_b = run_step_list(
                            branch,
                            row_cells=row_cells,
                            row_missing=row_missing,
                            row_ctx=row_ctx,
                            row_fields=row_fields,
                            row_label=row_label,
                        )
                        mutated_any = mutated_any or mut_b
                        if not ok_b:
                            return False, err_b, mutated_any
                    continue

                if op == "human.pause":
                    step_id_pause = step["id"]
                    if step_id_pause in completed_pause_steps:
                        continue
                    nonlocal human_instruction, pending_pause_step_id
                    pending_pause_step_id = step_id_pause
                    human_instruction = str(step.get("instruction") or "请在业务页面完成人工操作后点击继续执行")
                    return False, "WAITING_HUMAN", mutated_any

                if op == "table.for_each_row":
                    ok_l, err_l = run_table_loop(step)
                    if not ok_l:
                        return False, err_l, True
                    continue

                if op == "dataset.for_each":
                    ok_d, err_d = run_dataset_loop(step)
                    if not ok_d:
                        return False, err_d, True
                    continue

                target_ref = step.get("target_ref")
                t_spec = targets.get(target_ref) if target_ref else None
                scope_payload = resolve_within(t_spec, row_ctx) if t_spec else {}
                step_strategies = effective_strategies(target_ref)

                _PRE_DISPATCH_ERRORS = {
                    "not_found", "ambiguous", "disabled", "origin_mismatch",
                    "tab_unavailable", "tab_busy", "mask_interrupted",
                }

                def translate_step_error(res_obj: dict[str, Any], default_code: str) -> str:
                    nonlocal human_instruction
                    raw_status = str(res_obj.get("status") or "").lower()
                    if raw_status == "mask_interrupted":
                        mc = str(res_obj.get("maskControl") or "pause_requested")
                        if mc == "abort_requested":
                            return "MASK_ABORTED"
                        if mc == "human_requested":
                            human_instruction = "您已主动请求人工接管，请在业务页处理完成后点击「我已完成，继续执行」"
                            return "WAITING_HUMAN"
                        return "MASK_PAUSED"
                    if raw_status == "not_found" and maybe_trigger_heal(step["id"], target_ref, scope_payload):
                        return "HEAL_SUGGESTED"
                    return (raw_status or default_code).upper()

                def resolve_field_value(binding: dict[str, Any]) -> Any:
                    src = binding.get("source")
                    if src == "constant":
                        return binding.get("value", "")
                    if src == "row_field":
                        return (row_fields or {}).get(str(binding.get("ref") or ""), "")
                    return run_inputs.get(binding.get("ref"), "")

                if op == "browser.click":
                    is_mut = bool(step.get("mutating"))
                    res = self.driver.exec_step(tab_id, {
                        "op": "browser.click",
                        "strategies": step_strategies,
                        "dryRun": dry_run,
                        "expectedOrigin": expected_origin,
                        **scope_payload,
                    })
                    if not res.get("ok"):
                        if is_mut and not dry_run and str(res.get("status") or "").lower() not in _PRE_DISPATCH_ERRORS:
                            mutated_any = True
                        return False, translate_step_error(res, "CLICK_FAILED"), mutated_any
                    if is_mut and not dry_run:
                        mutated_any = True
                    wait_ms = int(step.get("wait_after_ms") or 0)
                    if wait_ms > 0 and not dry_run:
                        self.sleep_fn(min(wait_ms, 10000) / 1000.0)
                elif op in {"browser.fill", "browser.select"}:
                    binding_key = "value_binding" if op == "browser.fill" else "option_binding"
                    val = resolve_field_value(step.get(binding_key) or {})
                    res = self.driver.exec_step(tab_id, {
                        "op": op,
                        "strategies": step_strategies,
                        "value": val,
                        "dryRun": dry_run,
                        "expectedOrigin": expected_origin,
                        **scope_payload,
                    })
                    if not res.get("ok"):
                        if not dry_run and str(res.get("status") or "").lower() not in _PRE_DISPATCH_ERRORS:
                            mutated_any = True
                        return False, translate_step_error(res, "INPUT_FAILED"), mutated_any
                elif op == "browser.check":
                    res = self.driver.exec_step(tab_id, {
                        "op": "browser.check",
                        "strategies": step_strategies,
                        "checked": bool(step.get("checked", True)),
                        "dryRun": dry_run,
                        "expectedOrigin": expected_origin,
                        **scope_payload,
                    })
                    if not res.get("ok"):
                        if not dry_run and str(res.get("status") or "").lower() not in _PRE_DISPATCH_ERRORS:
                            mutated_any = True
                        return False, translate_step_error(res, "CHECK_FAILED"), mutated_any
                elif op == "browser.download":
                    res = self.driver.exec_step(tab_id, {
                        "op": "browser.download",
                        "strategies": step_strategies,
                        "dryRun": dry_run,
                        "expectedOrigin": expected_origin,
                        **scope_payload,
                    })
                    if not res.get("ok"):
                        return False, translate_step_error(res, "DOWNLOAD_FAILED"), mutated_any
                    if not dry_run:
                        counters["downloaded"] += 1
                elif op == "browser.wait_for":
                    if dry_run:
                        continue
                    res = self.driver.exec_step(tab_id, {
                        "op": "browser.wait_for",
                        "until": step.get("until", "visible"),
                        "strategies": step_strategies,
                        "timeoutMs": int(step.get("timeout_ms") or 5000),
                        "expectedOrigin": expected_origin,
                        **scope_payload,
                    })
                    if not res.get("ok"):
                        return False, translate_step_error(res, "WAIT_TIMEOUT"), mutated_any
                elif op == "data.extract_fields":
                    fields_payload = [
                        {
                            "alias": f["alias"],
                            "extract": f.get("extract", "text"),
                            "attrName": f.get("attr_name"),
                            "strategies": effective_strategies(f["target_ref"]),
                        }
                        for f in (step.get("fields") or [])
                        if f.get("target_ref") in targets
                    ]
                    res = self.driver.exec_step(tab_id, {
                        "op": "data.extract_fields",
                        "fields": fields_payload,
                        "expectedOrigin": expected_origin,
                        **scope_payload,
                    })
                    if not res.get("ok"):
                        return False, translate_step_error(res, "EXTRACT_FAILED"), mutated_any
                    extracted = (res.get("observed") or {}).get("extracted") or {}
                    variables.update(extracted)
                    if extracted and not dry_run:
                        append_extracted_record(step["id"], extracted, row_label)
            return True, None, mutated_any

        def run_dataset_loop(step: dict[str, Any]) -> tuple[bool, str | None]:
            nonlocal stop_reason
            step_id = step["id"]
            ds_ref = effective_dataset_id or str(step.get("dataset_ref") or "")
            if not ds_ref.startswith("ds_"):
                raise WorkbenchError(400, "WORKBENCH_DATASET_REQUIRED", "请先上传 Excel/CSV 批量数据源文件后再运行")
            ds_store = self.dataset_store or AutomationDatasetStore(get_workspace_root_dir(), namespace)
            max_rows = int(step.get("max_rows") or DEFAULT_MAX_ROWS)
            row_limit = 5 if dry_run else (sample_limit if execution_mode == "sample_trial" else max_rows)
            key_col_ref = step.get("key_column_ref")
            rows_processed_now = 0

            for row_idx, raw_row in ds_store.iter_rows(ds_ref):
                counters["rows_seen"] += 1
                row_fields = {
                    col_id: str(raw_row.get(str(spec.get("header") or ""), ""))
                    for col_id, spec in dataset_columns.items()
                    if isinstance(spec, dict)
                }
                raw_key_val = row_fields.get(key_col_ref, "") if key_col_ref else ""
                if not raw_key_val:
                    raw_key_val = f"ds:{row_idx}:{'|'.join(str(v) for v in list(raw_row.values())[:3])}"
                rk_hash = _hmac_row_key(namespace, raw_key_val)
                label = _mask_display_label(raw_key_val)

                if not dry_run and ledger.is_processed(rk_hash):
                    counters["skipped_already_done"] += 1
                    continue

                counters["matched"] += 1
                if use_mask and (rows_processed_now == 0 or rows_processed_now % 5 == 0):
                    self._safe_set_mask(tab_id, {
                        "mode": "active",
                        "statusText": f"WorkPal 正在批量录入「{document.get('name', '自动化流程')}」",
                        "progress": {
                            "page": row_idx,
                            "maxPages": row_limit,
                            "succeeded": counters["succeeded"],
                            "skipped": counters["skipped_already_done"],
                            "issues": counters["failed"] + counters["unknown_outcome"],
                        },
                    })

                if dry_run:
                    ok_b, err_b, _ = run_step_list(step["body"], row_fields=row_fields, row_label=label)
                    ledger.append({
                        "step_id": step_id, "page_index": 1,
                        "row_key_hash": rk_hash, "display_label": label,
                        "phase": "final", "filter_result": "true",
                        "outcome": "dry_run_matched" if ok_b else "failed",
                        "mutated": False,
                        "error_code": None if ok_b else err_b,
                    })
                    if not ok_b:
                        stop_reason = err_b
                        return False, err_b
                    rows_processed_now += 1
                    if rows_processed_now >= row_limit:
                        return True, None
                    continue

                # Two-phase WAL: write dispatching before form submission
                ledger.append({
                    "step_id": step_id, "page_index": 1,
                    "row_key_hash": rk_hash, "display_label": label,
                    "phase": "dispatching", "filter_result": "true",
                    "outcome": None, "mutated": True,
                })
                t0 = time.monotonic()
                try:
                    ok_b, err_b, mutated = run_step_list(step["body"], row_fields=row_fields, row_label=label)
                except Exception:
                    counters["unknown_outcome"] += 1
                    ledger.append({
                        "step_id": step_id, "page_index": 1,
                        "row_key_hash": rk_hash, "display_label": label,
                        "phase": "final", "filter_result": "true",
                        "outcome": "unknown_outcome", "mutated": True,
                        "error_code": "DISPATCH_EXCEPTION",
                        "duration_ms": int((time.monotonic() - t0) * 1000),
                    })
                    stop_reason = "DISPATCH_EXCEPTION"
                    return False, "DISPATCH_EXCEPTION"

                elapsed_ms = int((time.monotonic() - t0) * 1000)
                if ok_b:
                    counters["succeeded"] += 1
                    rows_processed_now += 1
                    ledger.append({
                        "step_id": step_id, "page_index": 1,
                        "row_key_hash": rk_hash, "display_label": label,
                        "phase": "final", "filter_result": "true",
                        "outcome": "succeeded", "mutated": mutated,
                        "post_assert": "not_configured",
                        "duration_ms": elapsed_ms,
                    })
                else:
                    if err_b in {
                        "NOT_FOUND", "AMBIGUOUS", "DISABLED", "CONDITION_UNKNOWN",
                        "ORIGIN_MISMATCH", "TAB_UNAVAILABLE", "TAB_BUSY",
                        "WAITING_HUMAN", "HEAL_SUGGESTED",
                        "MASK_INTERRUPTED", "MASK_ABORTED", "MASK_PAUSED",
                    } and not mutated:
                        outcome = "failed"
                        counters["failed"] += 1
                    else:
                        outcome = "unknown_outcome"
                        counters["unknown_outcome"] += 1
                    ledger.append({
                        "step_id": step_id, "page_index": 1,
                        "row_key_hash": rk_hash, "display_label": label,
                        "phase": "final", "filter_result": "true",
                        "outcome": outcome, "mutated": mutated,
                        "error_code": err_b,
                        "duration_ms": elapsed_ms,
                    })
                    if err_b in {"ORIGIN_MISMATCH", "WAITING_HUMAN", "HEAL_SUGGESTED", "MASK_INTERRUPTED", "MASK_ABORTED", "MASK_PAUSED"} or step.get("on_row_error") == "abort":
                        stop_reason = err_b
                        return False, err_b
                    if step.get("on_row_error") == "pause_human" or outcome == "unknown_outcome":
                        stop_reason = err_b
                        return False, err_b

                if rows_processed_now >= row_limit:
                    stop_reason = "SAMPLE_LIMIT_REACHED" if execution_mode == "sample_trial" else "MAX_ROWS_REACHED"
                    return True, None
            return True, None

        def run_table_loop(step: dict[str, Any]) -> tuple[bool, str | None]:
            nonlocal stop_reason
            step_id = step["id"]
            table_spec = targets[step["table_ref"]]
            row_spec = targets[step["row_ref"]]
            pagination = step.get("pagination") or {"mode": "current_page"}
            next_spec = targets.get(pagination.get("next_ref", "")) if pagination.get("mode") == "next_button" else None
            step_cols = {c: columns[c] for c in (step.get("column_refs") or []) if c in columns}
            key_col_refs = list(step.get("key_column_refs") or [])
            max_pages = int(step.get("max_pages") or DEFAULT_MAX_PAGES)
            max_rows = int(step.get("max_rows") or DEFAULT_MAX_ROWS)
            row_limit = sample_limit if execution_mode == "sample_trial" else max_rows
            page_limit = 1 if dry_run else max_pages

            prev_page_keys: set[str] | None = None
            rows_mutated_this_run = 0
            max_page_iterations = max(_MAX_RESCANS_PER_PAGE, row_limit * 2 + 50)

            for page_idx in range(1, page_limit + 1):
                counters["pages_scanned"] += 1
                rescan_count = 0
                if use_mask:
                    self._safe_set_mask(tab_id, {
                        "mode": "active",
                        "statusText": f"WorkPal 正在执行「{document.get('name', '自动化流程')}」",
                        "progress": {
                            "page": page_idx,
                            "maxPages": page_limit,
                            "succeeded": counters["succeeded"],
                            "skipped": counters["skipped_condition"] + counters["skipped_already_done"],
                            "issues": counters["failed"] + counters["uncertain"] + counters["unknown_outcome"],
                        },
                    })

                while rescan_count < max_page_iterations:
                    rescan_count += 1
                    scan = self.driver.scan_table(tab_id, {
                        "expectedOrigin": expected_origin,
                        "tableStrategies": table_spec["strategies"],
                        "rowStrategies": row_spec["strategies"],
                        "columns": step_cols,
                        "keyColumnRefs": key_col_refs,
                        "nextStrategies": next_spec["strategies"] if next_spec else [],
                    })
                    if not scan.get("ok"):
                        if scan.get("status") == "mask_interrupted":
                            mc = str(scan.get("maskControl") or "pause_requested")
                            if mc == "abort_requested":
                                stop_reason = "MASK_ABORTED"
                                return False, "MASK_ABORTED"
                            if mc == "human_requested":
                                nonlocal human_instruction
                                human_instruction = "您已主动请求人工接管，请在业务页处理完成后点击「我已完成，继续执行」"
                                stop_reason = "WAITING_HUMAN"
                                return False, "WAITING_HUMAN"
                            stop_reason = "MASK_PAUSED"
                            return False, "MASK_PAUSED"
                        stop_reason = str(scan.get("status") or "SCAN_FAILED").upper()
                        return False, stop_reason

                    rows = scan.get("rows") or []
                    if scan.get("duplicateKeysDetected") and len(rows) > 1:
                        stop_reason = "ROW_KEY_COLLISION"
                        return False, "ROW_KEY_COLLISION"

                    page_key_hashes = {_hmac_row_key(namespace, r.get("rawKey", "")) for r in rows}
                    # Stop cleanly if clicking Next Page did not advance to any new rows
                    if rescan_count == 1 and prev_page_keys is not None and page_key_hashes and page_key_hashes == prev_page_keys:
                        return True, None
                    if rescan_count == 1:
                        prev_page_keys = page_key_hashes

                    # Dry-run: evaluate every row on current page without mutating, then highlight matched/uncertain rows
                    if dry_run:
                        matched_indices: list[int] = []
                        uncertain_indices: list[int] = []
                        for row in rows:
                            counters["rows_seen"] += 1
                            rk_hash = _hmac_row_key(namespace, row.get("rawKey", ""))
                            label = _mask_display_label(row.get("rawKey", ""))
                            cells = row.get("cells") or {}
                            missing = set(row.get("cellMissing") or [])
                            row_ctx = {
                                "tableStrategies": table_spec["strategies"],
                                "rowStrategies": row_spec["strategies"],
                                "domIndex": row["domIndex"],
                            }
                            if step.get("filter") is not None:
                                verdict = evaluate_condition(
                                    step["filter"],
                                    cells=cells,
                                    cell_missing=missing,
                                    variables=variables,
                                    inputs=run_inputs,
                                    probe_element=lambda tr, wr, vis, en: probe_element(tr, wr, vis, en, row_ctx),
                                )
                            else:
                                verdict = "true"
                            if verdict == "true":
                                counters["matched"] += 1
                                matched_indices.append(row["domIndex"])
                                ledger.append({
                                    "step_id": step_id, "page_index": page_idx,
                                    "row_key_hash": rk_hash, "display_label": label,
                                    "phase": "final", "filter_result": "true",
                                    "outcome": "dry_run_matched", "mutated": False,
                                })
                            elif verdict == "unknown":
                                counters["uncertain"] += 1
                                uncertain_indices.append(row["domIndex"])
                                ledger.append({
                                    "step_id": step_id, "page_index": page_idx,
                                    "row_key_hash": rk_hash, "display_label": label,
                                    "phase": "final", "filter_result": "unknown",
                                    "outcome": "uncertain", "mutated": False,
                                    "error_code": "CONDITION_UNKNOWN",
                                })
                            else:
                                counters["skipped_condition"] += 1
                                ledger.append({
                                    "step_id": step_id, "page_index": page_idx,
                                    "row_key_hash": rk_hash, "display_label": label,
                                    "phase": "final", "filter_result": "false",
                                    "outcome": "skipped_condition", "mutated": False,
                                })
                        # Paint highlight boxes on the live page for visual Dry-Run feedback
                        self.driver.scan_table(tab_id, {
                            "expectedOrigin": expected_origin,
                            "tableStrategies": table_spec["strategies"],
                            "rowStrategies": row_spec["strategies"],
                            "columns": {},
                            "highlightPlan": {
                                "matchedDomIndices": matched_indices,
                                "uncertainDomIndices": uncertain_indices,
                            },
                        })
                        return True, None

                    # Live / sample_trial mode: pick the FIRST unprocessed row on the current page.
                    # Re-scanning after every mutation handles BOTH static pagination and shrink_on_mutate cleanly!
                    next_unprocessed = None
                    for row in rows:
                        rk_hash = _hmac_row_key(namespace, row.get("rawKey", ""))
                        if ledger.is_processed(rk_hash):
                            if rescan_count == 1:
                                counters["skipped_already_done"] += 1
                            continue
                        next_unprocessed = (row, rk_hash)
                        break

                    if next_unprocessed is None:
                        # Every row visible on this page has been processed -> break to pagination
                        break

                    row, rk_hash = next_unprocessed
                    counters["rows_seen"] += 1
                    label = _mask_display_label(row.get("rawKey", ""))
                    cells = row.get("cells") or {}
                    missing = set(row.get("cellMissing") or [])
                    row_ctx = {
                        "tableStrategies": table_spec["strategies"],
                        "rowStrategies": row_spec["strategies"],
                        "domIndex": row["domIndex"],
                    }

                    if step.get("filter") is not None:
                        verdict = evaluate_condition(
                            step["filter"],
                            cells=cells,
                            cell_missing=missing,
                            variables=variables,
                            inputs=run_inputs,
                            probe_element=lambda tr, wr, vis, en: probe_element(tr, wr, vis, en, row_ctx),
                        )
                    else:
                        verdict = "true"

                    if verdict == "false":
                        counters["skipped_condition"] += 1
                        ledger.append({
                            "step_id": step_id, "page_index": page_idx,
                            "row_key_hash": rk_hash, "display_label": label,
                            "phase": "final", "filter_result": "false",
                            "outcome": "skipped_condition", "mutated": False,
                        })
                        continue

                    if verdict == "unknown":
                        counters["uncertain"] += 1
                        ledger.append({
                            "step_id": step_id, "page_index": page_idx,
                            "row_key_hash": rk_hash, "display_label": label,
                            "phase": "final", "filter_result": "unknown",
                            "outcome": "uncertain", "mutated": False,
                            "error_code": "CONDITION_UNKNOWN",
                        })
                        continue

                    counters["matched"] += 1
                    # Two-phase WAL: write dispatching BEFORE mutating the external business system!
                    ledger.append({
                        "step_id": step_id, "page_index": page_idx,
                        "row_key_hash": rk_hash, "display_label": label,
                        "phase": "dispatching", "filter_result": "true",
                        "outcome": None, "mutated": True,
                    })

                    t0 = time.monotonic()
                    try:
                        ok_body, err_body, mutated = run_step_list(
                            step["body"], row_cells=cells, row_missing=missing, row_ctx=row_ctx, row_label=label,
                        )
                    except Exception:
                        counters["unknown_outcome"] += 1
                        ledger.append({
                            "step_id": step_id, "page_index": page_idx,
                            "row_key_hash": rk_hash, "display_label": label,
                            "phase": "final", "filter_result": "true",
                            "outcome": "unknown_outcome", "mutated": True,
                            "error_code": "DISPATCH_EXCEPTION",
                            "duration_ms": int((time.monotonic() - t0) * 1000),
                        })
                        stop_reason = "DISPATCH_EXCEPTION"
                        return False, "DISPATCH_EXCEPTION"

                    post_assert_status = "not_configured"
                    if ok_body and step.get("post_assert") is not None:
                        # Re-scan this row's live state after mutation for accurate post_assert
                        verify_scan = self.driver.scan_table(tab_id, {
                            "expectedOrigin": expected_origin,
                            "tableStrategies": table_spec["strategies"],
                            "rowStrategies": row_spec["strategies"],
                            "columns": step_cols,
                            "keyColumnRefs": key_col_refs,
                        })
                        live_row = next(
                            (r for r in (verify_scan.get("rows") or []) if _hmac_row_key(namespace, r.get("rawKey", "")) == rk_hash),
                            None,
                        )
                        if live_row is None:
                            # Row disappeared from filtered list (shrink_on_mutate) -> mutation confirmed
                            post_assert_status = "passed_disappeared"
                        else:
                            pa_ctx = {
                                "tableStrategies": table_spec["strategies"],
                                "rowStrategies": row_spec["strategies"],
                                "domIndex": live_row["domIndex"],
                            }
                            pa_val = evaluate_condition(
                                step["post_assert"],
                                cells=live_row.get("cells") or {},
                                cell_missing=set(live_row.get("cellMissing") or []),
                                variables=variables,
                                inputs=run_inputs,
                                probe_element=lambda tr, wr, vis, en: probe_element(tr, wr, vis, en, pa_ctx),
                            )
                            if pa_val == "true":
                                post_assert_status = "passed"
                            else:
                                ok_body = False
                                err_body = "POST_ASSERT_FAILED"
                                post_assert_status = f"failed:{pa_val}"

                    elapsed_ms = int((time.monotonic() - t0) * 1000)
                    if ok_body:
                        counters["succeeded"] += 1
                        rows_mutated_this_run += 1
                        ledger.append({
                            "step_id": step_id, "page_index": page_idx,
                            "row_key_hash": rk_hash, "display_label": label,
                            "phase": "final", "filter_result": "true",
                            "outcome": "succeeded", "mutated": mutated,
                            "post_assert": post_assert_status,
                            "duration_ms": elapsed_ms,
                        })
                    else:
                        if err_body in {
                            "NOT_FOUND", "AMBIGUOUS", "DISABLED", "CONDITION_UNKNOWN",
                            "ORIGIN_MISMATCH", "TAB_UNAVAILABLE", "TAB_BUSY",
                            "WAITING_HUMAN", "HEAL_SUGGESTED",
                            "MASK_INTERRUPTED", "MASK_ABORTED", "MASK_PAUSED",
                        } and not mutated:
                            outcome = "failed"
                            counters["failed"] += 1
                        else:
                            outcome = "unknown_outcome"
                            counters["unknown_outcome"] += 1
                        ledger.append({
                            "step_id": step_id, "page_index": page_idx,
                            "row_key_hash": rk_hash, "display_label": label,
                            "phase": "final", "filter_result": "true",
                            "outcome": outcome, "mutated": mutated,
                            "post_assert": post_assert_status,
                            "error_code": err_body,
                            "duration_ms": elapsed_ms,
                        })
                        if err_body in {"ORIGIN_MISMATCH", "WAITING_HUMAN", "HEAL_SUGGESTED", "MASK_INTERRUPTED", "MASK_ABORTED", "MASK_PAUSED"} or step.get("on_row_error") == "abort":
                            stop_reason = err_body
                            return False, err_body
                        if step.get("on_row_error") == "pause_human" or outcome == "unknown_outcome":
                            stop_reason = err_body
                            return False, err_body

                    if rows_mutated_this_run >= row_limit:
                        stop_reason = "SAMPLE_LIMIT_REACHED" if execution_mode == "sample_trial" else "MAX_ROWS_REACHED"
                        return True, None

                # End of current page -> decide pagination
                if pagination.get("mode") != "next_button" or next_spec is None or page_idx >= page_limit:
                    break
                if scan.get("nextButtonState") in {"disabled", "missing"}:
                    break

                turn_res = self.driver.exec_step(tab_id, {
                    "op": "browser.click",
                    "strategies": next_spec["strategies"],
                    "dryRun": False,
                    "expectedOrigin": expected_origin,
                })
                if not turn_res.get("ok"):
                    break
                wait_after = max(
                    int(pagination.get("min_page_turn_interval_ms") or 300),
                    int(pagination.get("wait_after_ms") or 600),
                )
                self.sleep_fn(min(wait_after, 10000) / 1000.0)

            return True, None

        ok_all = False
        err_all: str | None = None
        try:
            ok_all, err_all, _ = run_step_list(body["steps"])
            if not ok_all and err_all:
                stop_reason = err_all
        finally:
            if use_mask:
                if err_all in {"WAITING_HUMAN", "HEAL_SUGGESTED"} or stop_reason in {"WAITING_HUMAN", "HEAL_SUGGESTED"}:
                    self._safe_set_mask(tab_id, {
                        "mode": "paused_human",
                        "statusText": (
                            "检测到控件定位漂移，请在工作台确认候选定位后继续"
                            if (err_all == "HEAL_SUGGESTED" or stop_reason == "HEAL_SUGGESTED")
                            else (human_instruction or "已暂停交人工处理，完成后请回到工作台点击继续")
                        ),
                    })
                else:
                    self._safe_set_mask(tab_id, {"mode": "off"})

        if not ok_all:
            if err_all == "WAITING_HUMAN":
                final_status = "waiting_human"
            elif err_all == "HEAL_SUGGESTED":
                final_status = "waiting_heal"
            elif err_all == "MASK_ABORTED":
                final_status = "aborted"
            elif err_all in {"ROW_KEY_COLLISION", "ORIGIN_MISMATCH", "DISPATCH_EXCEPTION", "MASK_PAUSED", "MASK_INTERRUPTED"}:
                final_status = "paused"
            else:
                final_status = "failed"
            stop_reason = err_all

        state["status"] = final_status
        state["counters"] = counters
        state["stop_reason"] = stop_reason
        state["human_instruction"] = human_instruction
        state["active_heal"] = active_heal
        state["pending_pause_step_id"] = pending_pause_step_id
        state["completed_pause_steps"] = sorted(completed_pause_steps)
        state["error"] = None if ok_all else {"code": stop_reason or "RUN_FAILED"}
        self.run_store.save_state(run_id, state)

        # Record trial evidence for successful dry_run / sample_trial so preflight can verify it
        if ok_all and execution_mode in {"dry_run", "sample_trial"} and self.evidence_store is not None:
            self.evidence_store.record(
                definition_digest=def_digest,
                execution_mode=execution_mode,
                run_id=run_id,
                counters=counters,
            )

        final_ledger_rows = [
            {
                "seq": r.get("seq"),
                "page_index": r.get("page_index"),
                "row_key_hash": r.get("row_key_hash"),
                "display_label": r.get("display_label"),
                "outcome": r.get("outcome"),
                "filter_result": r.get("filter_result"),
                "post_assert": r.get("post_assert"),
                "error_code": r.get("error_code"),
                "duration_ms": r.get("duration_ms"),
                "ts": r.get("ts"),
            }
            for r in ledger.entries
            if r.get("phase") == "final"
        ]

        return {
            "run_id": run_id,
            "status": final_status,
            "execution_mode": execution_mode,
            "stop_reason": stop_reason,
            "human_instruction": human_instruction,
            "active_heal": active_heal,
            "counters": counters,
            "llm_calls": 0,
            "ledger_preview": final_ledger_rows[-100:],
            "ledger_total": len(final_ledger_rows),
        }
