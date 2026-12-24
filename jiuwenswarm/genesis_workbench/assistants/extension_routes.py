"""Isolated HTTP sub-router for P6.3 bounded extensions and P6.4 read-only delegation sandbox.

Mounted under ``/api/genesis/workbench/assistants/extensions/*`` today (zero conflict with P5.6)
and designed for drop-in mounting at ``/api/v1/genesis/workbench/extensions/*`` in P6.2b.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
from typing import Any
from urllib.parse import ParseResult, parse_qs, unquote

import portalocker

from jiuwenswarm.common.paths import get_workspace_root_dir
from jiuwenswarm.genesis_workbench.assistants.delegate_sandbox import (
    DelegateBudget,
    DelegateSandboxConfig,
    ReadOnlyDelegateSandbox,
)
from jiuwenswarm.genesis_workbench.assistants.extension_runtime import (
    DEFAULT_PREVIEW_TTL_SECONDS,
    ExtensionRuntimeService,
    FileBackedSourceRunRegistry,
)
from jiuwenswarm.genesis_workbench.assistants.projection_contracts import list_projection_contracts
from jiuwenswarm.genesis_workbench.assistants.runtime_snapshot_adapter import (
    WorkbenchExecutionSnapshotProvider,
)
from jiuwenswarm.genesis_workbench.errors import WorkbenchError

_DEFAULT_SOURCE_REGISTRY: FileBackedSourceRunRegistry | None = None
_DEFAULT_EXTENSION_SERVICE: ExtensionRuntimeService | None = None


def _delegate_config_path(workspace_root: Path | None = None) -> Path:
    root = workspace_root if workspace_root is not None else get_workspace_root_dir()
    return root / "workbench_extensions" / "delegate_config.json"


def _load_delegate_config(workspace_root: Path | None = None) -> DelegateSandboxConfig:
    path = _delegate_config_path(workspace_root)
    if not path.exists():
        return DelegateSandboxConfig()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return DelegateSandboxConfig()
    if not isinstance(raw, dict):
        return DelegateSandboxConfig()
    b_raw = raw.get("default_budget") if isinstance(raw.get("default_budget"), dict) else {}
    return DelegateSandboxConfig(
        enabled=bool(raw.get("enabled", False)),
        allow_intranet_when_no_external=bool(raw.get("allow_intranet_when_no_external", False)),
        default_budget=DelegateBudget.clamped(
            max_steps=b_raw.get("max_steps"),
            max_output_bytes=b_raw.get("max_output_bytes"),
            timeout_ms=b_raw.get("timeout_ms"),
        ),
    )


def _save_delegate_config(config: DelegateSandboxConfig, workspace_root: Path | None = None) -> None:
    path = _delegate_config_path(workspace_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_file = path.parent / ".locks" / "delegate_config.lock"
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(config.to_dict(), ensure_ascii=False, indent=2)
    with portalocker.Lock(str(lock_file), mode="a+", timeout=10):
        fd, tmp_name = tempfile.mkstemp(prefix=".dcfg_", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise


def get_extension_runtime_service() -> ExtensionRuntimeService:
    """Return singleton P6.3/P6.4 ExtensionRuntimeService backed by real Workbench sessions + fallback registry."""
    global _DEFAULT_SOURCE_REGISTRY, _DEFAULT_EXTENSION_SERVICE
    if _DEFAULT_SOURCE_REGISTRY is None:
        _DEFAULT_SOURCE_REGISTRY = FileBackedSourceRunRegistry()
    if _DEFAULT_EXTENSION_SERVICE is None:
        sandbox = ReadOnlyDelegateSandbox(config=_load_delegate_config())
        provider = WorkbenchExecutionSnapshotProvider(fallback_registry=_DEFAULT_SOURCE_REGISTRY)
        _DEFAULT_EXTENSION_SERVICE = ExtensionRuntimeService(
            source_provider=provider,
            delegate_sandbox=sandbox,
        )
    return _DEFAULT_EXTENSION_SERVICE


def dispatch_extension_request(
    *,
    method: str,
    rest: str,
    parsed: ParseResult,
    read_json_body: Any,
    write_json: Any,
    owner_key: str,
    extension_service: ExtensionRuntimeService | None = None,
    workspace_root: Path | None = None,
) -> bool:
    """Dispatch /assistants/extensions/* routes (or /extensions/* when mounted under runtime)."""
    parts = [unquote(seg) for seg in rest.split("/") if seg]
    if not parts or parts[0] != "extensions":
        return False

    service = extension_service if extension_service is not None else get_extension_runtime_service()
    tail = parts[1:]

    if tail == ["contracts"] and method == "GET":
        write_json(200, {"contracts": list_projection_contracts()})
        return True

    if tail == ["delegate-config"]:
        if method == "GET":
            write_json(200, {"delegate_config": service.delegate_sandbox.config.to_dict()})
            return True
        if method == "PUT":
            body = read_json_body()
            cur = service.delegate_sandbox.config
            b_override = body.get("default_budget") if isinstance(body.get("default_budget"), dict) else {}
            updated = DelegateSandboxConfig(
                enabled=bool(body.get("enabled", cur.enabled)),
                allow_intranet_when_no_external=bool(
                    body.get("allow_intranet_when_no_external", cur.allow_intranet_when_no_external),
                ),
                default_budget=DelegateBudget.clamped(
                    max_steps=b_override.get("max_steps", cur.default_budget.max_steps),
                    max_output_bytes=b_override.get("max_output_bytes", cur.default_budget.max_output_bytes),
                    timeout_ms=b_override.get("timeout_ms", cur.default_budget.timeout_ms),
                ),
            )
            effective_root = workspace_root if workspace_root is not None else service.workspace_root
            service.delegate_sandbox.set_config(updated)
            _save_delegate_config(updated, workspace_root=effective_root)
            write_json(200, {"delegate_config": updated.to_dict()})
            return True

    if tail == ["preview"] and method == "POST":
        body = read_json_body()
        if "projected_fields" in body:
            raise WorkbenchError(
                422,
                "CLIENT_PROJECTION_OVERRIDE_FORBIDDEN",
                "客户端禁止提交或伪造投影数据，投影由服务端从已核验主运行生成",
                detail={"detail_key": "workbenchAssistants.extensions.errors.clientProjectionOverrideForbidden"},
            )
        workspace_id = str(body.get("workspace_id") or "default").strip() or "default"
        preview = service.create_preview(
            workspace_id=workspace_id,
            owner_key=owner_key,
            source_session_id=str(body.get("source_session_id") or "").strip(),
            source_run_id=str(body.get("source_run_id") or "").strip(),
            extension_id=str(body.get("extension_id") or "").strip(),
            slot=str(body.get("slot") or "").strip(),
            contract_id=str(body.get("input_contract") or body.get("contract_id") or "").strip(),
            receiver_kind=str(body.get("receiver_kind") or "").strip(),
            receiver_id=str(body.get("receiver_id") or "").strip(),
            receiver_revision_digest=str(body.get("receiver_revision_digest") or "").strip(),
            purpose=str(body.get("purpose") or "format").strip(),
            model_egress_zone=str(body.get("model_egress_zone") or "local").strip(),
            allowed_tools=body.get("allowed_tools") if isinstance(body.get("allowed_tools"), list) else (),
            budget_override=body.get("budget") if isinstance(body.get("budget"), dict) else None,
            current_depth=int(body.get("current_depth") or 0),
            ttl_seconds=int(body.get("ttl_seconds") or DEFAULT_PREVIEW_TTL_SECONDS),
        )
        write_json(201, {"preview": preview})
        return True

    if tail == ["runs"] and method == "POST":
        body = read_json_body()
        workspace_id = str(body.get("workspace_id") or "default").strip() or "default"
        from ..history_store import claim_desktop

        effective_root = workspace_root if workspace_root is not None else service.workspace_root
        with claim_desktop(effective_root / "workbench_sessions" if effective_root else None):
            run = service.confirm_and_run(
                workspace_id=workspace_id,
                owner_key=owner_key,
                request_id=str(body.get("request_id") or "").strip(),
                preview_id=str(body.get("preview_id") or "").strip(),
                preview_digest=str(body.get("preview_digest") or "").strip(),
                expected_source_state_version=int(body.get("expected_source_state_version") or 0),
                required_by_parent_request=bool(body.get("required_by_parent_request", False)),
                client_projected_fields=body.get("projected_fields"),
            )
        write_json(200, {"run": run})
        return True

    if tail == ["runs"] and method == "GET":
        qs = parse_qs(parsed.query)
        workspace_id = (qs.get("workspace_id") or ["default"])[0].strip() or "default"
        source_run_id = (qs.get("source_run_id") or [""])[0].strip() or None
        runs = service.list_runs(
            workspace_id=workspace_id,
            owner_key=owner_key,
            source_run_id=source_run_id,
        )
        write_json(200, {"runs": runs})
        return True

    if len(tail) == 2 and tail[0] == "runs" and method == "GET":
        qs = parse_qs(parsed.query)
        workspace_id = (qs.get("workspace_id") or ["default"])[0].strip() or "default"
        run = service.get_run(workspace_id=workspace_id, owner_key=owner_key, run_id=tail[1])
        write_json(200, {"run": run})
        return True

    if len(tail) == 3 and tail[0] == "runs" and tail[2] == "cancel" and method == "POST":
        body = read_json_body()
        workspace_id = str(body.get("workspace_id") or "default").strip() or "default"
        run = service.cancel_run(workspace_id=workspace_id, owner_key=owner_key, run_id=tail[1])
        write_json(200, {"run": run})
        return True

    return False
