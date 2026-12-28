"""HTTP router for /api/genesis/automation/* (Excel export, compiled skills, runs, expert builder)."""

from __future__ import annotations

import json
import logging
import mimetypes
from pathlib import Path
import queue
import threading
import time
from typing import Any
from urllib.parse import ParseResult, parse_qs, quote, unquote
from uuid import uuid4

from jiuwenswarm.genesis_automation.agent_builder import (
    create_workbench_expert,
    draft_workbench_expert,
)
from jiuwenswarm.genesis_automation.compiler import (
    apply_skill_locator_patch,
    compile_automation_skill,
    delete_compiled_skill,
    load_compiled_skill,
    rollback_skill_locators,
    update_compiled_skill,
)
from jiuwenswarm.genesis_automation.excel_exporter import (
    archive_run_artifact_to_library,
    export_records_to_excel,
    resolve_workbench_artifact_for_user,
)
from jiuwenswarm.genesis_automation.mcp_executor import (
    McpStdioStepExecutor,
    create_llm_heal_resolver,
    is_electron_mcp_available,
)
from jiuwenswarm.genesis_automation.creator_handoff import prepare_skill_creator_handoff
from jiuwenswarm.genesis_automation.refiner import (
    DEFAULT_REFINE_TIMEOUT_S,
    refine_automation_skill_draft,
)
from jiuwenswarm.genesis_automation.run_state import RunStateStore, is_workbench_automation_run
from jiuwenswarm.genesis_automation.runner import AutomationSkillRunner
from jiuwenswarm.genesis_workbench.assistant import _default_llm_caller, append_audit_event
from jiuwenswarm.genesis_workbench.automation_skill_storage import (
    compiled_skill_root,
    list_workbench_compiled_skills,
    workbench_compiled_skills_dir,
)
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.router import _is_same_origin, _read_json_body, _write_json

logger = logging.getLogger(__name__)

GENESIS_AUTOMATION_PREFIX = "/api/genesis/automation"
_MAX_EXPORT_BODY_BYTES = 16 * 1024 * 1024
_MAX_CONCURRENT_REFINE_STREAMS = 4
_REFINE_SSE_HEARTBEAT_INTERVAL_S = 2.5
_REFINE_SSE_MAX_QUEUE_SIZE = 64
_REFINE_SSE_HARD_GRACE_S = 15.0
_REFINE_STREAM_SEMAPHORE = threading.BoundedSemaphore(_MAX_CONCURRENT_REFINE_STREAMS)


def _notify_workbench_runtime_skills_changed() -> None:
    """Best-effort cross-process cache invalidation ping to agent_server workbench bridge."""
    try:
        import urllib.request
        from jiuwenswarm.common.client.agent_http_bridge import resolve_agent_http_base

        base = (resolve_agent_http_base() or "").rstrip("/")
        if not base:
            return
        req = urllib.request.Request(
            f"{base}/api/v1/genesis/workbench/invalidate-skills",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=1.0):
            pass
    except Exception:
        pass


def _write_sse_frame(handler: Any, event: str, payload: dict[str, Any]) -> bool:
    """Write a single Server-Sent Event frame and flush immediately; returns False if client disconnected."""
    data = json.dumps(payload, ensure_ascii=False)
    frame = f"event: {event}\ndata: {data}\n\n".encode("utf-8")
    try:
        handler.wfile.write(frame)
        handler.wfile.flush()
        return True
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError, ValueError):
        return False


def _stream_skill_refine_sse(
    handler: Any,
    body: dict[str, Any],
    *,
    timeout_s: float = DEFAULT_REFINE_TIMEOUT_S,
    heartbeat_interval_s: float = _REFINE_SSE_HEARTBEAT_INTERVAL_S,
) -> None:
    """Stream real-time stage transitions and liveness heartbeats with strict leak protection."""
    raw_steps = body.get("steps") if isinstance(body.get("steps"), list) else []
    export_config = body.get("export_config") if isinstance(body.get("export_config"), dict) else None
    if not raw_steps and not export_config:
        raise WorkbenchError(400, "EMPTY_STEPS", "未找到可提纯的有效操作步骤")

    if not _REFINE_STREAM_SEMAPHORE.acquire(blocking=False):
        raise WorkbenchError(429, "REFINE_BUSY", "当前技能提纯任务较多，请稍候片刻再试")

    slot_lock = threading.Lock()
    slot_released = False

    def _release_slot_once() -> None:
        nonlocal slot_released
        with slot_lock:
            if slot_released:
                return
            slot_released = True
        _REFINE_STREAM_SEMAPHORE.release()

    use_llm = body.get("use_llm", True) is not False
    effective_timeout_s = max(1.0, float(timeout_s))
    effective_heartbeat_s = max(0.05, float(heartbeat_interval_s))

    # Close HTTP connection cleanly when SSE ends so keep-alive sockets are never left half-open.
    if hasattr(handler, "close_connection"):
        try:
            handler.close_connection = True
        except Exception:
            pass

    try:
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
        handler.send_header("Cache-Control", "no-store, no-cache")
        handler.send_header("Connection", "close")
        handler.send_header("X-Accel-Buffering", "no")
        handler.end_headers()
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError, ValueError):
        _release_slot_once()
        return

    events: queue.Queue[tuple[str, dict[str, Any]]] = queue.Queue(maxsize=_REFINE_SSE_MAX_QUEUE_SIZE)
    cancel_event = threading.Event()
    stage_lock = threading.Lock()
    current_stage = "cleaning"
    started_at = time.monotonic()
    hard_deadline = started_at + effective_timeout_s + _REFINE_SSE_HARD_GRACE_S

    def _put_event(event_name: str, payload: dict[str, Any], *, critical: bool = False) -> None:
        if cancel_event.is_set() and not critical:
            return
        try:
            events.put_nowait((event_name, payload))
            return
        except queue.Full:
            if not critical:
                return
            # Evict one oldest non-terminal frame so terminal done/error always lands without blocking.
            try:
                events.get_nowait()
            except queue.Empty:
                pass
            try:
                events.put_nowait((event_name, payload))
            except queue.Full:
                pass

    def _on_progress(progress: dict[str, Any]) -> None:
        nonlocal current_stage
        if cancel_event.is_set():
            return
        stage = str(progress.get("stage") or "").strip()
        if stage:
            with stage_lock:
                current_stage = stage
        _put_event("progress", progress)

    def _worker() -> None:
        terminal_sent = False
        try:
            refined = refine_automation_skill_draft(
                body,
                llm_caller=_default_llm_caller if use_llm else None,
                timeout_s=effective_timeout_s,
                on_progress=_on_progress,
                cancel_event=cancel_event,
            )
            if not cancel_event.is_set():
                _put_event("done", refined, critical=True)
                terminal_sent = True
        except WorkbenchError as exc:
            if not cancel_event.is_set():
                _put_event("error", {"code": exc.code, "message": exc.message}, critical=True)
                terminal_sent = True
        except Exception as exc:
            logger.exception("[genesis_automation] Stream skill refine failed")
            if not cancel_event.is_set():
                _put_event(
                    "error",
                    {"code": "REFINE_STREAM_ERROR", "message": str(exc) or "技能提纯服务异常"},
                    critical=True,
                )
                terminal_sent = True
        finally:
            if not terminal_sent:
                _put_event(
                    "error",
                    {"code": "REFINE_STREAM_ENDED", "message": "技能提纯流程已结束"},
                    critical=True,
                )
            _release_slot_once()

    worker = threading.Thread(target=_worker, name="workbench-skill-refine-sse", daemon=True)
    try:
        worker.start()
    except Exception:
        _release_slot_once()
        raise

    try:
        while True:
            now = time.monotonic()
            if now >= hard_deadline:
                cancel_event.set()
                _write_sse_frame(
                    handler,
                    "error",
                    {"code": "LLM_TIMEOUT", "message": "技能提纯超出最大等待时长，请重试。"},
                )
                return
            wait_s = min(effective_heartbeat_s, max(0.05, hard_deadline - now))
            try:
                event_name, payload = events.get(timeout=wait_s)
            except queue.Empty:
                if not worker.is_alive() and events.empty():
                    _write_sse_frame(
                        handler,
                        "error",
                        {"code": "REFINE_STREAM_ENDED", "message": "技能提纯工作线程已结束，请重试。"},
                    )
                    return
                with stage_lock:
                    stage_snapshot = current_stage
                if not _write_sse_frame(
                    handler,
                    "heartbeat",
                    {
                        "stage": stage_snapshot,
                        "elapsed_s": round(max(0.0, time.monotonic() - started_at), 1),
                    },
                ):
                    cancel_event.set()
                    return
                continue
            if not _write_sse_frame(handler, event_name, payload):
                cancel_event.set()
                return
            if event_name in {"done", "error"}:
                return
    finally:
        cancel_event.set()
        if not worker.is_alive():
            _release_slot_once()


def dispatch_genesis_automation_request(
    handler: Any,
    parsed: ParseResult,
    *,
    run_store: RunStateStore | None = None,
    skills_dir: Path | None = None,
    expert_roots: tuple[Path, Path, Path] | None = None,
    audit_base_dir: Path | None = None,
) -> bool:
    """Dispatch /api/genesis/automation/* HTTP endpoints."""
    path = parsed.path.rstrip("/") or "/"
    if path != GENESIS_AUTOMATION_PREFIX and not path.startswith(f"{GENESIS_AUTOMATION_PREFIX}/"):
        return False

    method = getattr(handler, "command", "GET").upper()
    subpath = path[len(GENESIS_AUTOMATION_PREFIX):] or "/"
    store = run_store or RunStateStore()

    if method in {"POST", "PUT", "PATCH", "DELETE"} and not _is_same_origin(handler):
        _write_json(handler, 403, WorkbenchError(403, "FORBIDDEN_ORIGIN", "拒绝跨站修改请求").to_dict())
        return True

    try:
        # POST /api/genesis/automation/export-excel
        if method == "POST" and subpath == "/export-excel":
            body = _read_json_body(handler, max_bytes=_MAX_EXPORT_BODY_BYTES)
            records = body.get("records") if isinstance(body.get("records"), list) else []
            raw_json_path_str = str(body.get("raw_json_path") or "").strip()
            if raw_json_path_str and not records:
                candidate_path = Path(raw_json_path_str).resolve()
                if not candidate_path.is_file() or not candidate_path.is_relative_to(store.base_dir):
                    raise WorkbenchError(403, "DATA_PATH_NOT_ALLOWED", "仅允许读取自动化运行沙箱数据目录内的落盘文件")
                try:
                    loaded_records = json.loads(candidate_path.read_text(encoding="utf-8"))
                    if isinstance(loaded_records, list):
                        records = loaded_records
                except (OSError, ValueError) as exc:
                    raise WorkbenchError(400, "INVALID_DATA_FILE", "无法读取落盘原始数据文件") from exc
            result = export_records_to_excel(
                records,
                filename=str(body.get("filename") or "工作台统计台账.xlsx"),
                title=str(body.get("title") or "WorkPal 数据统计报表"),
                sheet_name=str(body.get("sheet_name") or "明细数据"),
                group_by=str(body.get("group_by") or "") or None,
                sum_fields=body.get("sum_fields") if isinstance(body.get("sum_fields"), list) else None,
                columns=body.get("columns") if isinstance(body.get("columns"), list) else None,
                source_channel=str(body.get("source_channel") or "api"),
                source_url=str(body.get("source_url") or ""),
                pages_fetched=int(body.get("pages_fetched") or 1),
                run_id=str(body.get("run_id") or "") or None,
                runs_base_dir=store.base_dir,
            )
            append_audit_event(
                "automation_export_excel",
                app_id=str(body.get("app_id") or ""),
                page_url=str(body.get("source_url") or ""),
                detail={
                    "filename": result["filename"],
                    "total_records": result["summary"]["total_records"],
                    "source_channel": result["source_channel"],
                },
                base_dir=audit_base_dir,
            )
            _write_json(handler, 200, {"artifact": result})
            return True

        # POST /api/genesis/automation/archive-artifact
        if method == "POST" and subpath == "/archive-artifact":
            body = _read_json_body(handler)
            item = archive_run_artifact_to_library(
                file_path=str(body.get("file_path") or ""),
                target_dir=str(body.get("target_dir") or "工作台报表"),
                app_name=str(body.get("app_name") or ""),
                runs_base_dir=store.base_dir,
            )
            append_audit_event(
                "automation_artifact_archived",
                detail={"filename": item["name"], "library_path": item["path"]},
                base_dir=audit_base_dir,
            )
            _write_json(handler, 201, {"item": item})
            return True

        # GET /api/genesis/automation/download-artifact?file_path=...&inline=1
        if method in {"GET", "HEAD"} and subpath == "/download-artifact":
            qs = parse_qs(parsed.query or "")
            raw_file_path = str((qs.get("file_path") or [""])[0] or "").strip()
            inline_mode = str((qs.get("inline") or [""])[0] or "").strip().lower() in {"1", "true", "yes"}
            src = resolve_workbench_artifact_for_user(raw_file_path, runs_base_dir=store.base_dir)
            raw_bytes = src.read_bytes()
            mime_overrides = {
                ".pdf": "application/pdf",
                ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                ".xlsm": "application/vnd.ms-excel.sheet.macroenabled.12",
                ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
                ".pptm": "application/vnd.ms-powerpoint.presentation.macroenabled.12",
                ".md": "text/markdown",
                ".markdown": "text/markdown",
                ".json": "application/json",
                ".jsonl": "application/x-ndjson",
                ".csv": "text/csv",
                ".html": "text/html",
                ".htm": "text/html",
                ".svg": "image/svg+xml",
                ".webp": "image/webp",
            }
            mime = mime_overrides.get(src.suffix.lower()) or mimetypes.guess_type(src.name)[0] or "application/octet-stream"
            encoded_name = quote(src.name, safe="")
            disposition_type = "inline" if inline_mode else "attachment"
            handler.send_response(200)
            handler.send_header("Content-Type", mime)
            handler.send_header(
                "Content-Disposition",
                f"{disposition_type}; filename=\"artifact{src.suffix}\"; filename*=UTF-8''{encoded_name}",
            )
            handler.send_header("X-Content-Type-Options", "nosniff")
            if inline_mode:
                if mime in {"text/html", "application/xhtml+xml", "image/svg+xml"}:
                    handler.send_header(
                        "Content-Security-Policy",
                        "sandbox allow-scripts allow-forms allow-popups allow-modals allow-downloads",
                    )
            else:
                handler.send_header("Content-Security-Policy", "sandbox")
            handler.send_header("Cache-Control", "private, no-store")
            handler.send_header("Content-Length", str(len(raw_bytes)))
            handler.end_headers()
            if method != "HEAD":
                handler.wfile.write(raw_bytes)
            return True

        # GET /api/genesis/automation/skills
        if method == "GET" and subpath == "/skills":
            skills = list_workbench_compiled_skills(skills_dir)
            _write_json(handler, 200, {"skills": skills})
            return True

        if method == "POST" and subpath in {
            "/skills/refine", "/skills/refine-stream", "/skills/prepare-creator-handoff", "/skills/compile",
        }:
            body = _read_json_body(handler)
            if str(body.get("source_type") or "").strip().lower() == "recording":
                _write_json(handler, 409, {"error": {"code": "WORKBENCH_TEACHING_REQUIRED",
                                                     "detail_key": "workbenchTeaching.incompatible"}})
                return True

        # POST /api/genesis/automation/skills/refine (skill-creator aligned LLM refiner, 5-min timeout, no silent fallback)
        if method == "POST" and subpath == "/skills/refine":
            use_llm = body.get("use_llm", True) is not False
            refined = refine_automation_skill_draft(
                body,
                llm_caller=_default_llm_caller if use_llm else None,
                timeout_s=DEFAULT_REFINE_TIMEOUT_S,
            )
            _write_json(handler, 200, refined)
            return True

        # POST /api/genesis/automation/skills/refine-stream (SSE real-time stage & heartbeat stream)
        if method == "POST" and subpath == "/skills/refine-stream":
            _stream_skill_refine_sse(handler, body)
            return True

        # POST /api/genesis/automation/skills/prepare-creator-handoff (export blueprint for Task Space skill-creator)
        if method == "POST" and subpath == "/skills/prepare-creator-handoff":
            handoff = prepare_skill_creator_handoff(body, base_dir=store.base_dir)
            append_audit_event(
                "automation_skill_creator_handoff",
                app_id=str(body.get("app_id") or ""),
                page_url=str(body.get("page_url") or ""),
                detail={"handoff_id": handoff["handoff_id"], "step_count": handoff["step_count"]},
                base_dir=audit_base_dir,
            )
            _write_json(handler, 201, handoff)
            return True

        # POST /api/genesis/automation/skills/compile
        if method == "POST" and subpath == "/skills/compile":
            destination = compiled_skill_root(skills_dir)
            body.pop("overwrite_slug", None)
            body.update(source_type="chat_trace", trigger_policy="manual_only", enabled_for_chat=False,
                        scope_policy="workbench_auto_main_explicit", slug=f"wb-local-{uuid4().hex}")
            compiled = compile_automation_skill(body, skills_dir=destination)
            _notify_workbench_runtime_skills_changed()
            append_audit_event(
                "automation_skill_compiled",
                app_id=str(body.get("app_id") or ""),
                page_url=str(body.get("page_url") or ""),
                detail={"slug": compiled["slug"], "step_count": len(compiled["steps"])},
                base_dir=audit_base_dir,
            )
            _write_json(handler, 201, {"skill": compiled})
            return True

        # POST /api/genesis/automation/heal-step (bounded AI locator self-heal for interactive replay)
        if method == "POST" and subpath == "/heal-step":
            body = _read_json_body(handler)
            slug = str(body.get("skill_slug") or "").strip()
            loaded = load_compiled_skill(slug, skills_dir=compiled_skill_root(skills_dir))
            step = body.get("step") if isinstance(body.get("step"), dict) else {}
            snapshot = body.get("page_snapshot") if isinstance(body.get("page_snapshot"), dict) else {}
            healer = create_llm_heal_resolver(_default_llm_caller, page_snapshot=snapshot)
            healed = healer(step, loaded["manifest"], loaded["skill_md"])
            _write_json(handler, 200, {"healed_locator": healed})
            return True

        # GET / PATCH / DELETE /api/genesis/automation/skills/<slug>
        if subpath.startswith("/skills/"):
            rest = subpath[len("/skills/"):]
            if "/" not in rest:
                slug = unquote(rest).strip()
                root = compiled_skill_root(skills_dir)
                if method == "GET":
                    loaded = load_compiled_skill(slug, skills_dir=root)
                    _write_json(handler, 200, {"skill": loaded})
                    return True
                if method == "PATCH":
                    body = _read_json_body(handler)
                    updated = update_compiled_skill(slug, body, skills_dir=root)
                    append_audit_event(
                        "automation_skill_updated",
                        detail={"slug": slug, "step_count": len(updated["steps"])},
                        base_dir=audit_base_dir,
                    )
                    _write_json(handler, 200, {"skill": updated})
                    return True
                if method == "DELETE":
                    deleted = delete_compiled_skill(slug, skills_dir=root)
                    append_audit_event(
                        "automation_skill_deleted",
                        detail={"slug": slug},
                        base_dir=audit_base_dir,
                    )
                    _write_json(handler, 200, deleted)
                    return True

        # POST /api/genesis/automation/skills/<slug>/apply-patch or /rollback
        if method == "POST" and subpath.startswith("/skills/"):
            rest = subpath[len("/skills/"):]
            if rest.endswith("/apply-patch"):
                slug = unquote(rest[: -len("/apply-patch")]).strip()
                body = _read_json_body(handler)
                patched = apply_skill_locator_patch(
                    slug,
                    body.get("patch") if isinstance(body.get("patch"), dict) else {},
                    skills_dir=compiled_skill_root(skills_dir),
                )
                _write_json(handler, 200, patched)
                return True
            if rest.endswith("/rollback"):
                slug = unquote(rest[: -len("/rollback")]).strip()
                restored = rollback_skill_locators(slug, skills_dir=compiled_skill_root(skills_dir))
                _write_json(handler, 200, restored)
                return True

        # GET /api/genesis/automation/runs
        if method == "GET" and subpath == "/runs":
            public_runs = [r for r in store.list_runs() if not is_workbench_automation_run(r)]
            _write_json(handler, 200, {"runs": public_runs})
            return True

        # POST /api/genesis/automation/runs
        if method == "POST" and subpath == "/runs":
            body = _read_json_body(handler)
            skill_slug = str(body.get("skill_slug") or "").strip()
            root = compiled_skill_root(skills_dir)
            loaded = load_compiled_skill(skill_slug, skills_dir=root)
            if loaded["manifest"].get("source") == "workbench-automation":
                _write_json(handler, 409, {"error": {"code": "WORKBENCH_RUNTIME_REQUIRED",
                                                     "detail_key": "workbenchSkills.changed"}})
                return True
            mcp_exec = None
            if is_electron_mcp_available():
                manifest = loaded["manifest"]
                mcp_exec = McpStdioStepExecutor(
                    app_id=str(manifest.get("app_id") or ""),
                    allowed_origins=manifest.get("allowed_origins") or [],
                    auto_open=True,
                )
            try:
                runner = AutomationSkillRunner(
                    run_store=store,
                    skills_dir=root,
                    step_executor=mcp_exec,
                    heal_resolver=create_llm_heal_resolver(_default_llm_caller) if mcp_exec is not None else None,
                    require_same_workflow_on_resume=root == workbench_compiled_skills_dir().resolve(),
                    protect_workbench_effects=True,
                )
                state = runner.run_skill(
                    skill_slug,
                    params=body.get("params") if isinstance(body.get("params"), dict) else {},
                    trigger=str(body.get("trigger") or "manual"),
                    desktop_online=bool(body.get("desktop_online", True)),
                    request_id=str(body.get("request_id") or ""),
                )
            finally:
                if mcp_exec is not None:
                    mcp_exec.close()
            _write_json(handler, 201, {"run": state})
            return True

        # GET /api/genesis/automation/runs/<run_id> and POST .../resume
        if subpath.startswith("/runs/"):
            rest = subpath[len("/runs/"):]
            if method == "GET" and "/" not in rest:
                run_id = unquote(rest).strip()
                run_state = store.get_state(run_id)
                if is_workbench_automation_run(run_state):
                    _write_json(handler, 403, {"error": {"code": "WORKBENCH_RUNTIME_REQUIRED",
                                                         "detail_key": "workbenchSkills.changed"}})
                    return True
                _write_json(handler, 200, {"run": run_state})
                return True
            if method == "POST" and rest.endswith("/resume"):
                run_id = unquote(rest[: -len("/resume")]).strip()
                body = _read_json_body(handler)
                existing = store.get_state(run_id)
                if is_workbench_automation_run(existing):
                    _write_json(handler, 403, {"error": {"code": "WORKBENCH_RUNTIME_REQUIRED",
                                                         "detail_key": "workbenchSkills.changed"}})
                    return True
                root = compiled_skill_root(skills_dir)
                workbench_local = root == workbench_compiled_skills_dir().resolve()
                decision = str(body.get("decision") or "resume").strip().lower()
                if decision == "abort":
                    aborted = store.abort_workbench_execution(run_id, checkpoint_id=str(body.get("checkpoint_id") or ""))
                    _write_json(handler, 200, {"run": aborted})
                    return True
                loaded = load_compiled_skill(existing["skill_slug"], skills_dir=root)
                if loaded["manifest"].get("source") == "workbench-automation":
                    _write_json(handler, 409, {"error": {"code": "WORKBENCH_RUNTIME_REQUIRED",
                                                         "detail_key": "workbenchSkills.changed"}})
                    return True
                mcp_exec = None
                if is_electron_mcp_available():
                    manifest = loaded["manifest"]
                    mcp_exec = McpStdioStepExecutor(
                        app_id=str(manifest.get("app_id") or ""),
                        allowed_origins=manifest.get("allowed_origins") or [],
                        auto_open=True,
                    )
                try:
                    runner = AutomationSkillRunner(
                        run_store=store,
                        skills_dir=root,
                        step_executor=mcp_exec,
                        heal_resolver=create_llm_heal_resolver(_default_llm_caller) if mcp_exec is not None else None,
                        require_same_workflow_on_resume=workbench_local,
                        protect_workbench_effects=True,
                    )
                    state = runner.run_skill(
                        existing["skill_slug"],
                        run_id=run_id,
                        approved_checkpoint=(decision in {"approve", "approve_once"}),
                        skip_current_checkpoint=(decision == "manual_done"),
                        checkpoint_id=str(body.get("checkpoint_id") or ""),
                    )
                finally:
                    if mcp_exec is not None:
                        mcp_exec.close()
                _write_json(handler, 200, {"run": state})
                return True

        # POST /api/genesis/automation/experts/draft (1-sentence AI draft)
        if method == "POST" and subpath == "/experts/draft":
            body = _read_json_body(handler)
            draft = draft_workbench_expert(
                body,
                llm_caller=_default_llm_caller if body.get("use_llm", True) else None,
            )
            _write_json(handler, 200, {"draft": draft})
            return True

        # POST /api/genesis/automation/experts (create structured Expert in Capability Hub)
        if method == "POST" and subpath == "/experts":
            body = _read_json_body(handler)
            created = create_workbench_expert(body, expert_roots=expert_roots)
            append_audit_event(
                "automation_expert_created",
                app_id=",".join(body.get("bound_app_ids") or []),
                agent_id=created["agent_id"],
                detail={"pkg_id": created["pkg_id"], "skills": body.get("skills") or []},
                base_dir=audit_base_dir,
            )
            _write_json(handler, 201, {"expert": created})
            return True

        _write_json(handler, 404, WorkbenchError(404, "NOT_FOUND", "未找到对应的自动化接口").to_dict())
        return True
    except WorkbenchError as exc:
        _write_json(handler, exc.status, exc.to_dict())
        return True
    except Exception:
        logger.exception("Unhandled error in genesis_automation router")
        _write_json(handler, 500, WorkbenchError(500, "INTERNAL_ERROR", "自动化引擎服务内部错误").to_dict())
        return True
