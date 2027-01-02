"""Atomic RunState checkpointing and idempotency ledger for automation runs."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import threading
from typing import Any, Iterator
import uuid

import portalocker

from jiuwenswarm.common.paths import get_workspace_root_dir
from jiuwenswarm.common.config import _atomic_replace
from jiuwenswarm.genesis_workbench.errors import WorkbenchError

_LOCK = threading.RLock()
_RUN_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")
VALID_RUN_STATUSES = frozenset(
    {
        "pending",
        "running",
        "paused",
        "waiting_human",
        "waiting_heal",
        "waiting_auth",
        "completed",
        "failed",
        "aborted",
        "skipped_offline",
    },
)

_WORKBENCH_RUN_CONTEXT_KEYS = frozenset({
    "namespace",
    "write_manifest",
    "active_heal",
    "healed_targets",
    "definition_digest",
    "expected_origin",
    "tab_id",
    "admission_category",
    "pending_field_ids",
})


def is_workbench_automation_run(state: dict[str, Any] | None) -> bool:
    """Identify new and legacy Workbench runs purely from server-owned state fields (G2-26)."""
    if not isinstance(state, dict):
        return False
    if state.get("run_kind") == "workbench_automation":
        return True
    return any(k in state and state.get(k) is not None for k in _WORKBENCH_RUN_CONTEXT_KEYS)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class RunStateStore:
    """Persist per-run checkpoints, idempotency keys, heal budgets, and pending patches."""

    def __init__(self, base_dir: Path | None = None) -> None:
        self.base_dir = (
            base_dir if base_dir is not None else (get_workspace_root_dir() / "workbench" / "runs")
        ).resolve()
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def _resolve_run_dir(self, run_id: str) -> Path:
        clean = str(run_id or "").strip()
        if not _RUN_ID_RE.fullmatch(clean):
            raise WorkbenchError(400, "INVALID_RUN_ID", "运行 ID 格式无效")
        target = (self.base_dir / clean).resolve()
        if not target.is_relative_to(self.base_dir):
            raise WorkbenchError(400, "INVALID_RUN_ID", "运行目录路径非法")
        return target

    @contextmanager
    def claim_workbench_writer(self, identity: str) -> Iterator[None]:
        """Serialize executions sharing the same owner and application across tabs and processes."""
        digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
        path = self.base_dir / f".writer-{digest}.lock"
        lock = portalocker.Lock(str(path), mode="a", timeout=0, fail_when_locked=True)
        try:
            lock.acquire()
        except portalocker.exceptions.LockException as exc:
            raise WorkbenchError(409, "WORKBENCH_RUN_BUSY", "该账号的目标应用正在执行其他操作") from exc
        try:
            yield
        finally:
            lock.release()

    @contextmanager
    def claim_workbench_execution(self, run_id: str) -> Iterator[None]:
        """Serialize Workbench execution, cancellation and outcome checks for one run."""
        run_dir = self._resolve_run_dir(run_id)
        run_dir.mkdir(parents=True, exist_ok=True)
        lock = portalocker.Lock(str(run_dir / ".execution.lock"), timeout=0, fail_when_locked=True)
        try:
            lock.acquire()
        except portalocker.exceptions.LockException as exc:
            raise WorkbenchError(409, "WORKBENCH_RUN_BUSY", "该工作台运行正在处理上一项操作") from exc
        try:
            yield
        finally:
            lock.release()

    def create_run(
        self,
        *,
        skill_slug: str,
        params: dict[str, Any] | None = None,
        trigger: str = "manual",
        run_id: str | None = None,
        request_fingerprint: str = "",
        execution_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        cid = run_id or f"run_{uuid.uuid4().hex[:12]}"
        run_dir = self._resolve_run_dir(cid)
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "data").mkdir(exist_ok=True)
        (run_dir / "artifacts").mkdir(exist_ok=True)
        now = _utc_now()
        state: dict[str, Any] = {
            "run_id": cid,
            "skill_slug": str(skill_slug or "").strip(),
            "trigger": str(trigger or "manual").strip(),
            "status": "pending",
            "params": params if isinstance(params, dict) else {},
            "current_step_index": 0,
            "completed_keys": [],
            "unknown_outcome_keys": [],
            "heal_count": 0,
            "pending_checkpoint": None,
            "pending_patch": None,
            "artifacts": [],
            "trace": [],
            "error": None,
            "created_at": now,
            "updated_at": now,
        }
        if request_fingerprint:
            state["workbench_request_fingerprint"] = request_fingerprint
        if execution_context is not None:
            state.update(execution_context)
        self.record_progress(state)
        self.save_state(cid, state)
        return state

    @staticmethod
    def _progress_digest(state: dict[str, Any]) -> str:
        # Bind the page and trace to the admission. Status-only writes must never recertify progress.
        fields = ("run_id", "session_instance_id", "requirements_digest", "skill_slug", "params",
                  "current_step_index", "trace", "verified_page_url", "observed_rows")
        encoded = json.dumps([state.get(key) for key in fields], ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    @classmethod
    def record_progress(cls, state: dict[str, Any]) -> None:
        """Advance the read checkpoint only at admission and after a successful step."""
        if (state.get("requirements") or {}).get("kind") == "workflow":
            state["progress_digest"] = cls._progress_digest(state)

    def save_state(self, run_id: str, state: dict[str, Any]) -> dict[str, Any]:
        run_dir = self._resolve_run_dir(run_id)
        run_dir.mkdir(parents=True, exist_ok=True)
        status = str(state.get("status") or "pending")
        if status not in VALID_RUN_STATUSES:
            raise WorkbenchError(400, "INVALID_RUN_STATUS", f"非法的运行状态: {status}")
        state["updated_at"] = _utc_now()
        if "state_version" in state:
            state["state_version"] += 1
        state_path = run_dir / "state.json"
        encoded = json.dumps(state, ensure_ascii=False, indent=2)
        with _LOCK:
            fd, tmp_name = tempfile.mkstemp(prefix="state_", suffix=".tmp", dir=str(run_dir))
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(encoded)
                _atomic_replace(Path(tmp_name), state_path)
            except Exception:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
                raise
        return state

    def get_state(self, run_id: str) -> dict[str, Any]:
        run_dir = self._resolve_run_dir(run_id)
        state_path = run_dir / "state.json"
        if not state_path.is_file():
            raise WorkbenchError(404, "RUN_NOT_FOUND", "未找到对应的自动化运行记录")
        try:
            with _LOCK:
                data = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise WorkbenchError(500, "RUN_STATE_CORRUPTED", "运行状态文件已损坏") from exc
        if not isinstance(data, dict):
            raise WorkbenchError(500, "RUN_STATE_CORRUPTED", "运行状态格式无效")
        manifest = data.get("requirements")
        if (isinstance(manifest, dict) and manifest.get("kind") == "workflow"
                and data.get("progress_digest") != self._progress_digest(data)):
            raise WorkbenchError(409, "WORKBENCH_EVIDENCE_CHANGED", "Workflow checkpoint changed")
        return data

    def list_runs(self, limit: int = 30, *, scope: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """Apply exact scope filters before the recent-run limit."""
        results: list[dict[str, Any]] = []
        if not self.base_dir.is_dir():
            return results
        for child in self.base_dir.iterdir():
            if not child.is_dir():
                continue
            state_path = child / "state.json"
            if not state_path.is_file():
                continue
            try:
                data = json.loads(state_path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and data.get("run_id"):
                    if scope and any(data.get(key) != value for key, value in scope.items()):
                        continue
                    results.append(data)
            except (OSError, ValueError):
                continue
        results.sort(key=lambda item: str(item.get("updated_at") or ""), reverse=True)
        return results[: max(1, min(100, limit))]

    def mark_key_completed(self, run_id: str, idempotency_key: str) -> dict[str, Any]:
        state = self.get_state(run_id)
        key = str(idempotency_key or "").strip()
        if key and key not in state["completed_keys"]:
            state["completed_keys"].append(key)
        return self.save_state(run_id, state)

    def mark_key_unknown_outcome(self, run_id: str, idempotency_key: str, reason: str) -> dict[str, Any]:
        state = self.get_state(run_id)
        key = str(idempotency_key or "").strip()
        if key and key not in state["unknown_outcome_keys"]:
            state["unknown_outcome_keys"].append(key)
        state["status"] = "waiting_human"
        state["pending_checkpoint"] = {
            "kind": "unknown_outcome",
            "idempotency_key": key,
            "reason": reason[:300],
        }
        return self.save_state(run_id, state)

    def hold_workbench_effect(self, state: dict[str, Any], reason: str) -> dict[str, Any]:
        """Keep the persisted operation available for read-only outcome verification."""
        effect = state["workbench_effect"]
        state["status"] = "waiting_human"
        state["pending_checkpoint"] = {
            "kind": "unknown_outcome",
            "idempotency_key": effect["key"],
            "operation_id": effect["operation_id"],
            "step_id": effect["step_id"],
            "reason": reason,
        }
        keys = state.setdefault("unknown_outcome_keys", [])
        if effect["key"] not in keys:
            keys.append(effect["key"])
        return self.save_state(state["run_id"], state)

    def abort_workbench_execution(self, run_id: str, *, checkpoint_id: str = "") -> dict[str, Any]:
        with self.claim_workbench_execution(run_id):
            state = self.get_state(run_id)
            pending = state.get("pending_checkpoint") or {}
            if state.get("workbench_effect"):
                return self.hold_workbench_effect(state, "操作已发起，需先核对业务结果")
            if pending.get("kind") == "unknown_outcome" or state.get("status") in {"completed", "aborted"}:
                return state
            if checkpoint_id and pending.get("checkpoint_id") != checkpoint_id:
                raise WorkbenchError(409, "WORKBENCH_APPROVAL_STALE", "当前审批已变化，请重新复核待执行步骤")
            state.update(status="aborted", pending_checkpoint=None, error="USER_ABORTED")
            return self.save_state(run_id, state)
