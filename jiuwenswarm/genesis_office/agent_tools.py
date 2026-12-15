"""Controlled Agent Office tools (office_get_state, excel_read, excel_edit) per §6.1.

Strictly enforces the human-in-the-loop collaboration boundary:
1. Tools target ONLY the server-verified active document bound to this conversation
   (never accept arbitrary file paths or infer recent files).
2. Read operations (`excel_read`) are constrained to user-authorized read ranges.
3. Write operations (`excel_edit`) ONLY register immutable `office.proposed` proposals
   for live preview in the right-hand editor; they NEVER mutate disk directly and
   NEVER auto-apply without explicit user confirmation.
4. Works seamlessly both in-process (same process / unit tests) and across processes
   (separate AgentServer calling the loopback Office HTTP bridge).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
import json
import logging
import math
from pathlib import Path
import re
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen

from openjiuwen.core.foundation.tool.base import Tool, ToolCard

from jiuwenswarm.genesis_office.ai_bridge import (
    format_rect_a1,
    propose_docx_changes,
    propose_pptx_changes,
    propose_xlsx_changes,
    read_authorized_docx_paragraphs,
    read_authorized_pptx_slides,
    read_authorized_xlsx_range,
)
from jiuwenswarm.genesis_office.contract import OfficeContractError, OfficeProblem
from jiuwenswarm.genesis_office.docx_package import text_digest, utf16_len
from jiuwenswarm.genesis_office.feature_flags import is_office_flag_enabled
from jiuwenswarm.genesis_office.formula_guard import parse_a1_cell
from jiuwenswarm.genesis_office.router import (
    _SERVICE_LOCK,
    _safe_binding_filename,
    get_registered_office_services,
)
from jiuwenswarm.genesis_office.service import OfficeCollaborationService

logger = logging.getLogger(__name__)

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_A1_RANGE_RE = re.compile(r"^\$?([A-Za-z]{1,3})\$?(\d+)(?::\$?([A-Za-z]{1,3})\$?(\d+))?$")
_MAX_AI_READ_CELLS = 2000

OFFICE_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "office_get_state",
        "excel_read",
        "excel_edit",
        "word_read",
        "word_edit",
        "pptx_read",
        "pptx_edit",
    }
)


def _tool_inputs(inputs: Any) -> dict[str, Any]:
    data: dict[str, Any] = {}
    if isinstance(inputs, dict):
        data = dict(inputs)
    elif isinstance(inputs, str):
        try:
            parsed = json.loads(inputs)
            if isinstance(parsed, dict):
                data = dict(parsed)
        except (ValueError, TypeError):
            return {}
    else:
        dump = getattr(inputs, "model_dump", None)
        if callable(dump):
            val = dump()
            if isinstance(val, dict):
                data = dict(val)

    nested_args = data.get("args")
    if isinstance(nested_args, str):
        try:
            nested_args = json.loads(nested_args)
        except (ValueError, TypeError):
            nested_args = None
    if isinstance(nested_args, dict):
        merged = dict(nested_args)
        for key, value in data.items():
            if key != "args":
                merged[key] = value
        return merged
    return data


def _coerce_non_negative_int(raw: Any, field_name: str) -> int:
    """Coerce LLM tool-call integer parameters (int, integer-valued float, numeric string) strictly."""
    if isinstance(raw, bool):
        raise ValueError(f"{field_name} must be an integer")
    if isinstance(raw, int):
        if raw < 0:
            raise ValueError(f"{field_name} must be a non-negative integer")
        return raw
    if isinstance(raw, float):
        if not math.isfinite(raw) or not raw.is_integer() or raw < 0:
            raise ValueError(f"{field_name} must be an integer")
        return int(raw)
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            raise ValueError(f"{field_name} must be an integer")
        try:
            val = int(text)
        except ValueError:
            try:
                fval = float(text)
            except ValueError as exc:
                raise ValueError(f"{field_name} must be an integer") from exc
            if not math.isfinite(fval) or not fval.is_integer() or fval < 0:
                raise ValueError(f"{field_name} must be an integer")
            return int(fval)
        if val < 0:
            raise ValueError(f"{field_name} must be a non-negative integer")
        return val
    raise ValueError(f"{field_name} must be an integer")


def parse_a1_range_to_rect(sheet_id: str, a1_range: str) -> dict[str, int | str]:
    """Convert an Excel A1 reference ('D4' or 'A1:E10') into a 0-based schema Rect."""
    cleaned = a1_range.strip()
    if "!" in cleaned:
        cleaned = cleaned.rsplit("!", 1)[-1].strip()
    match = _A1_RANGE_RE.match(cleaned)
    if not match:
        raise ValueError(f"Invalid A1 range: {a1_range!r}")
    c1_str, r1_str, c2_str, r2_str = match.groups()
    start = parse_a1_cell(f"{c1_str}{r1_str}")
    if start is None:
        raise ValueError(f"Invalid A1 start cell: {a1_range!r}")
    if c2_str and r2_str:
        end = parse_a1_cell(f"{c2_str}{r2_str}")
        if end is None:
            raise ValueError(f"Invalid A1 end cell: {a1_range!r}")
    else:
        end = start
    row_start = min(start[0], end[0])
    row_end = max(start[0], end[0]) + 1
    col_start = min(start[1], end[1])
    col_end = max(start[1], end[1]) + 1
    return {
        "sheetId": str(sheet_id),
        "rowStart": row_start,
        "rowEnd": row_end,
        "colStart": col_start,
        "colEnd": col_end,
    }


def _normalize_range_arg(
    raw: dict[str, Any],
    default_sheet_id: str,
) -> dict[str, int | str]:
    if isinstance(raw.get("range"), dict):
        rng = raw["range"]
        return {
            "sheetId": str(rng.get("sheetId") or default_sheet_id),
            "rowStart": _coerce_non_negative_int(rng["rowStart"], "rowStart"),
            "rowEnd": _coerce_non_negative_int(rng["rowEnd"], "rowEnd"),
            "colStart": _coerce_non_negative_int(rng["colStart"], "colStart"),
            "colEnd": _coerce_non_negative_int(rng["colEnd"], "colEnd"),
        }
    sheet_id = str(raw.get("sheetId") or default_sheet_id)
    a1 = raw.get("a1Range") or raw.get("cell") or raw.get("a1")
    if isinstance(a1, str) and a1.strip():
        return parse_a1_range_to_rect(sheet_id, a1)
    if all(k in raw for k in ("rowStart", "rowEnd", "colStart", "colEnd")):
        return {
            "sheetId": sheet_id,
            "rowStart": _coerce_non_negative_int(raw["rowStart"], "rowStart"),
            "rowEnd": _coerce_non_negative_int(raw["rowEnd"], "rowEnd"),
            "colStart": _coerce_non_negative_int(raw["colStart"], "colStart"),
            "colEnd": _coerce_non_negative_int(raw["colEnd"], "colEnd"),
        }
    raise ValueError("Missing range specification (provide a1Range or range object)")


def _is_loopback_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"}:
        return False
    return (parsed.hostname or "").lower() in _LOOPBACK_HOSTS


def _binding_candidate_dirs(project_dir: str | Path | None = None) -> list[Path]:
    candidates: list[Path] = []
    try:
        from jiuwenswarm.common.paths import get_user_workspace_dir, get_workspace_root_dir

        candidates.append(Path(get_workspace_root_dir()) / ".office_collab" / "active_bindings")
        candidates.append(Path(get_user_workspace_dir()) / ".office_collab" / "active_bindings")
    except Exception:
        pass
    if project_dir:
        candidates.append(Path(project_dir) / ".office_collab" / "active_bindings")
    return candidates


def _load_active_binding_pointer(
    association_id: str,
    project_dir: str | Path | None = None,
) -> dict[str, Any] | None:
    fname = _safe_binding_filename(association_id)
    for base in _binding_candidate_dirs(project_dir):
        fp = base / fname
        if not fp.is_file():
            continue
        try:
            data = json.loads(fp.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("apiBase"), str):
                return data
        except Exception:
            continue
    return None


def is_ai_collab_enabled_for_session(
    session_id: str,
    project_dir: str | Path | None = None,
) -> bool:
    """Check whether the user has enabled left-panel AI Office Collaboration for this session."""
    if not is_office_flag_enabled("office.aiEdit"):
        return False
    assoc_fname = f"ai_collab_{_safe_binding_filename(session_id)}"
    global_fname = f"ai_collab_{_safe_binding_filename('__global__')}"
    for base in _binding_candidate_dirs(project_dir):
        for fname in (assoc_fname, global_fname):
            fp = base / fname
            if not fp.is_file():
                continue
            try:
                data = json.loads(fp.read_text(encoding="utf-8"))
                if isinstance(data, dict) and isinstance(data.get("enabled"), bool):
                    return bool(data["enabled"])
            except Exception:
                continue
    return True


def resolve_active_office_format(
    session_id: str,
    *,
    project_dir: str | Path | None = None,
    user_id: str | None = None,
) -> str | None:
    """Return active bound Office format ('xlsx' | 'docx') when AI Collab is enabled, else None.

    Used by AgentServer to dynamically inject ONLY the tools matching the currently open online
    editor—and prune all Office tools when the user turns off the left-panel AI Collab toggle or
    has no document open in Online Edit mode.
    """
    if not session_id or not is_ai_collab_enabled_for_session(session_id, project_dir):
        return None
    principal = str(user_id or "").strip() or "local_user"
    for svc in get_registered_office_services():
        with _SERVICE_LOCK:
            active = svc.get_active_binding(association_id=session_id, principal_id=principal)
            if active is None and not _is_enterprise_mode():
                active = svc.get_active_binding(association_id=session_id, principal_id=None)
        if isinstance(active, dict) and active.get("format") in {"xlsx", "docx", "pptx"}:
            return str(active["format"])

    pointer = _load_active_binding_pointer(session_id, project_dir)
    if pointer is None:
        return None
    fmt = str(pointer.get("format") or "xlsx").lower()
    if fmt in {"xlsx", "docx", "pptx"}:
        return fmt
    return None


def _is_enterprise_mode() -> bool:
    try:
        from jiuwenswarm.enterprise import is_enterprise

        return bool(is_enterprise())
    except Exception:
        return False


class _OfficeToolContext:
    """Mutable per-turn runtime context shared by the 3 tools in a GenesisOfficeToolkit."""

    def __init__(
        self,
        *,
        session_id: str,
        principal_id: str = "local_user",
        project_dir: str | Path | None = None,
        service: OfficeCollaborationService | None = None,
    ) -> None:
        self.session_id = session_id or "chat_default"
        self.principal_id = principal_id or "local_user"
        self.project_dir = project_dir
        self.service = service

    def _find_in_process_service(self) -> tuple[OfficeCollaborationService, dict[str, Any]] | None:
        services: list[OfficeCollaborationService] = []
        if self.service is not None:
            services.append(self.service)
        else:
            services.extend(get_registered_office_services())

        for svc in services:
            with _SERVICE_LOCK:
                active = svc.get_active_binding(
                    association_id=self.session_id,
                    principal_id=self.principal_id,
                )
            if active is not None:
                return svc, active
        return None

    def _loopback_request(
        self,
        api_base: str,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        principal_override: str | None = None,
    ) -> dict[str, Any]:
        if not _is_loopback_url(api_base):
            raise OfficeContractError(
                "Refusing non-loopback Office bridge endpoint",
                OfficeProblem(code="NOT_ALLOWED", detail_key="office.error.forbiddenOrigin", retryable=False),
            )
        url = f"{api_base.rstrip('/')}{path}"
        parsed = urlparse(api_base)
        host_header = parsed.netloc
        origin_header = f"{parsed.scheme}://{parsed.netloc}"
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        headers = {
            "Host": host_header,
            "Origin": origin_header,
            "Sec-Fetch-Site": "same-origin",
            "X-WorkPal-Principal": principal_override or self.principal_id,
            "Accept": "application/json",
        }
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = Request(url=url, data=data, headers=headers, method=method)
        try:
            with urlopen(req, timeout=8) as resp:  # noqa: S310 — strictly validated loopback URL above
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except HTTPError as exc:
            try:
                err_body = json.loads(exc.read().decode("utf-8"))
            except Exception:
                err_body = {"error": {"code": "INVALID_REQUEST", "detail_key": "office.error.requestFailed"}}
            return err_body
        except (URLError, TimeoutError, OSError) as exc:
            logger.debug("Loopback office request failed (%s %s): %s", method, path, exc)
            return {
                "error": {
                    "code": "CONFLICT",
                    "detail_key": "office.error.bridgeUnavailable",
                    "message": str(exc),
                }
            }

    def get_active_state(self) -> dict[str, Any]:
        found = self._find_in_process_service()
        if found is not None:
            _, active = found
            return {"bound": True, "active": active}

        pointer = _load_active_binding_pointer(self.session_id, self.project_dir)
        if pointer is None:
            return {"bound": False, "active": None}
        api_base = str(pointer.get("apiBase") or "")
        if not _is_loopback_url(api_base):
            return {"bound": False, "active": None}
        # In single-user local desktop mode, align with the local principal recorded by the UI bridge
        # (browser requests don't carry an enterprise user header and default to "local_user").
        effective_principal = (
            str(pointer.get("principalId") or self.principal_id)
            if not _is_enterprise_mode()
            else self.principal_id
        )
        res = self._loopback_request(
            api_base,
            "GET",
            f"/api/genesis/office/active-binding?associationId={quote(self.session_id, safe='')}",
            principal_override=effective_principal,
        )
        active = res.get("active") if isinstance(res, dict) else None
        if not isinstance(active, dict):
            return {"bound": False, "active": None}
        return {"bound": True, "active": active, "_apiBase": api_base, "_principal": effective_principal}

    def read_range(self, target_range: dict[str, int | str]) -> dict[str, Any]:
        found = self._find_in_process_service()
        if found is not None:
            svc, active = found
            with _SERVICE_LOCK:
                return read_authorized_xlsx_range(
                    svc,
                    binding=active["binding"],
                    principal_id=self.principal_id,
                    target_range=target_range,
                )

        state = self.get_active_state()
        if not state.get("bound") or not isinstance(state.get("active"), dict):
            return {
                "error": {
                    "code": "STALE_BINDING",
                    "detail_key": "office.error.noActiveDocument",
                    "message": "No active online Office document is bound to this conversation.",
                }
            }
        active = state["active"]
        api_base = str(state.get("_apiBase") or "")
        effective_principal = str(state.get("_principal") or self.principal_id)
        doc_id = active["binding"]["documentId"]
        return self._loopback_request(
            api_base,
            "POST",
            f"/api/genesis/office/documents/{quote(doc_id, safe='')}/read-range",
            {"binding": active["binding"], "range": target_range},
            principal_override=effective_principal,
        )

    def propose_changes(
        self,
        *,
        expected_revision: int,
        changes: list[dict[str, Any]],
        summary: str,
        operation_id: str | None = None,
    ) -> dict[str, Any]:
        found = self._find_in_process_service()
        if found is not None:
            svc, active = found
            with _SERVICE_LOCK:
                return propose_xlsx_changes(
                    svc,
                    binding=active["binding"],
                    principal_id=self.principal_id,
                    expected_revision=expected_revision,
                    changes=changes,
                    operation_id=operation_id,
                    summary=summary,
                )

        state = self.get_active_state()
        if not state.get("bound") or not isinstance(state.get("active"), dict):
            return {
                "error": {
                    "code": "STALE_BINDING",
                    "detail_key": "office.error.noActiveDocument",
                    "message": "No active online Office document is bound to this conversation.",
                }
            }
        active = state["active"]
        api_base = str(state.get("_apiBase") or "")
        effective_principal = str(state.get("_principal") or self.principal_id)
        doc_id = active["binding"]["documentId"]
        payload: dict[str, Any] = {
            "binding": active["binding"],
            "expectedRevision": expected_revision,
            "changes": changes,
            "summary": summary,
        }
        if operation_id:
            payload["operationId"] = operation_id
        return self._loopback_request(
            api_base,
            "POST",
            f"/api/genesis/office/documents/{quote(doc_id, safe='')}/proposals",
            payload,
            principal_override=effective_principal,
        )

    def read_pptx_slides(
        self,
        *,
        slide_numbers: list[int] | None = None,
        max_slides: int = 20,
    ) -> dict[str, Any]:
        found = self._find_in_process_service()
        if found is not None:
            svc, active = found
            with _SERVICE_LOCK:
                return read_authorized_pptx_slides(
                    svc,
                    binding=active["binding"],
                    principal_id=self.principal_id,
                    slide_numbers=slide_numbers,
                    max_slides=max_slides,
                )

        state = self.get_active_state()
        if not state.get("bound") or not isinstance(state.get("active"), dict):
            return {
                "error": {
                    "code": "STALE_BINDING",
                    "detail_key": "office.error.noActiveDocument",
                    "message": "No active online PowerPoint presentation is bound to this conversation.",
                }
            }
        active = state["active"]
        api_base = str(state.get("_apiBase") or "")
        effective_principal = str(state.get("_principal") or self.principal_id)
        doc_id = active["binding"]["documentId"]
        req_payload: dict[str, Any] = {
            "binding": active["binding"],
            "maxSlides": max_slides,
        }
        if slide_numbers:
            req_payload["slideNumbers"] = slide_numbers
        return self._loopback_request(
            api_base,
            "POST",
            f"/api/genesis/office/documents/{quote(doc_id, safe='')}/read-slides",
            req_payload,
            principal_override=effective_principal,
        )

    def propose_pptx_changes(
        self,
        *,
        expected_revision: int,
        changes: list[dict[str, Any]],
        summary: str,
        operation_id: str | None = None,
    ) -> dict[str, Any]:
        found = self._find_in_process_service()
        if found is not None:
            svc, active = found
            with _SERVICE_LOCK:
                return propose_pptx_changes(
                    svc,
                    binding=active["binding"],
                    principal_id=self.principal_id,
                    expected_revision=expected_revision,
                    changes=changes,
                    operation_id=operation_id,
                    summary=summary,
                )

        state = self.get_active_state()
        if not state.get("bound") or not isinstance(state.get("active"), dict):
            return {
                "error": {
                    "code": "STALE_BINDING",
                    "detail_key": "office.error.noActiveDocument",
                    "message": "No active online PowerPoint presentation is bound to this conversation.",
                }
            }
        active = state["active"]
        api_base = str(state.get("_apiBase") or "")
        effective_principal = str(state.get("_principal") or self.principal_id)
        doc_id = active["binding"]["documentId"]
        payload: dict[str, Any] = {
            "binding": active["binding"],
            "expectedRevision": expected_revision,
            "changes": changes,
            "summary": summary,
        }
        if operation_id:
            payload["operationId"] = operation_id
        return self._loopback_request(
            api_base,
            "POST",
            f"/api/genesis/office/documents/{quote(doc_id, safe='')}/proposals",
            payload,
            principal_override=effective_principal,
        )

    def read_docx_paragraphs(
        self,
        *,
        start_index: int = 0,
        max_paragraphs: int = 40,
        paragraph_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        found = self._find_in_process_service()
        if found is not None:
            svc, active = found
            with _SERVICE_LOCK:
                return read_authorized_docx_paragraphs(
                    svc,
                    binding=active["binding"],
                    principal_id=self.principal_id,
                    start_index=start_index,
                    max_paragraphs=max_paragraphs,
                    paragraph_ids=paragraph_ids,
                )

        state = self.get_active_state()
        if not state.get("bound") or not isinstance(state.get("active"), dict):
            return {
                "error": {
                    "code": "STALE_BINDING",
                    "detail_key": "office.error.noActiveDocument",
                    "message": "No active online Word document is bound to this conversation.",
                }
            }
        active = state["active"]
        api_base = str(state.get("_apiBase") or "")
        effective_principal = str(state.get("_principal") or self.principal_id)
        doc_id = active["binding"]["documentId"]
        req_payload: dict[str, Any] = {
            "binding": active["binding"],
            "startIndex": start_index,
            "maxParagraphs": max_paragraphs,
        }
        if paragraph_ids:
            req_payload["paragraphIds"] = paragraph_ids
        return self._loopback_request(
            api_base,
            "POST",
            f"/api/genesis/office/documents/{quote(doc_id, safe='')}/read-paragraphs",
            req_payload,
            principal_override=effective_principal,
        )

    def propose_docx_changes(
        self,
        *,
        expected_revision: int,
        changes: list[dict[str, Any]],
        summary: str,
        operation_id: str | None = None,
    ) -> dict[str, Any]:
        found = self._find_in_process_service()
        if found is not None:
            svc, active = found
            with _SERVICE_LOCK:
                return propose_docx_changes(
                    svc,
                    binding=active["binding"],
                    principal_id=self.principal_id,
                    expected_revision=expected_revision,
                    changes=changes,
                    operation_id=operation_id,
                    summary=summary,
                )

        state = self.get_active_state()
        if not state.get("bound") or not isinstance(state.get("active"), dict):
            return {
                "error": {
                    "code": "STALE_BINDING",
                    "detail_key": "office.error.noActiveDocument",
                    "message": "No active online Word document is bound to this conversation.",
                }
            }
        active = state["active"]
        api_base = str(state.get("_apiBase") or "")
        effective_principal = str(state.get("_principal") or self.principal_id)
        doc_id = active["binding"]["documentId"]
        payload: dict[str, Any] = {
            "binding": active["binding"],
            "expectedRevision": expected_revision,
            "changes": changes,
            "summary": summary,
        }
        if operation_id:
            payload["operationId"] = operation_id
        return self._loopback_request(
            api_base,
            "POST",
            f"/api/genesis/office/documents/{quote(doc_id, safe='')}/proposals",
            payload,
            principal_override=effective_principal,
        )

    def read_pptx_slides(
        self,
        *,
        slide_numbers: list[int] | None = None,
        max_slides: int = 20,
    ) -> dict[str, Any]:
        found = self._find_in_process_service()
        if found is not None:
            svc, active = found
            with _SERVICE_LOCK:
                return read_authorized_pptx_slides(
                    svc,
                    binding=active["binding"],
                    principal_id=self.principal_id,
                    slide_numbers=slide_numbers,
                    max_slides=max_slides,
                )

        state = self.get_active_state()
        if not state.get("bound") or not isinstance(state.get("active"), dict):
            return {
                "error": {
                    "code": "STALE_BINDING",
                    "detail_key": "office.error.noActiveDocument",
                    "message": "No active online PowerPoint presentation is bound to this conversation.",
                }
            }
        active = state["active"]
        api_base = str(state.get("_apiBase") or "")
        effective_principal = str(state.get("_principal") or self.principal_id)
        doc_id = active["binding"]["documentId"]
        req_payload: dict[str, Any] = {
            "binding": active["binding"],
            "maxSlides": max_slides,
        }
        if slide_numbers:
            req_payload["slideNumbers"] = slide_numbers
        return self._loopback_request(
            api_base,
            "POST",
            f"/api/genesis/office/documents/{quote(doc_id, safe='')}/read-slides",
            req_payload,
            principal_override=effective_principal,
        )

    def propose_pptx_changes(
        self,
        *,
        expected_revision: int,
        changes: list[dict[str, Any]],
        summary: str,
        operation_id: str | None = None,
    ) -> dict[str, Any]:
        found = self._find_in_process_service()
        if found is not None:
            svc, active = found
            with _SERVICE_LOCK:
                return propose_pptx_changes(
                    svc,
                    binding=active["binding"],
                    principal_id=self.principal_id,
                    expected_revision=expected_revision,
                    changes=changes,
                    operation_id=operation_id,
                    summary=summary,
                )

        state = self.get_active_state()
        if not state.get("bound") or not isinstance(state.get("active"), dict):
            return {
                "error": {
                    "code": "STALE_BINDING",
                    "detail_key": "office.error.noActiveDocument",
                    "message": "No active online PowerPoint presentation is bound to this conversation.",
                }
            }
        active = state["active"]
        api_base = str(state.get("_apiBase") or "")
        effective_principal = str(state.get("_principal") or self.principal_id)
        doc_id = active["binding"]["documentId"]
        payload: dict[str, Any] = {
            "binding": active["binding"],
            "expectedRevision": expected_revision,
            "changes": changes,
            "summary": summary,
        }
        if operation_id:
            payload["operationId"] = operation_id
        return self._loopback_request(
            api_base,
            "POST",
            f"/api/genesis/office/documents/{quote(doc_id, safe='')}/proposals",
            payload,
            principal_override=effective_principal,
        )


def _format_authorized_ranges(ranges: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "sheetId": str(r.get("sheetId") or "1"),
            "a1Range": format_rect_a1(r),
            "rowStart": r.get("rowStart"),
            "rowEnd": r.get("rowEnd"),
            "colStart": r.get("colStart"),
            "colEnd": r.get("colEnd"),
        }
        for r in ranges
    ]


class OfficeGetStateTool(Tool):
    """Query the currently bound online Office document state and authorized ranges."""

    def __init__(self, ctx: _OfficeToolContext) -> None:
        super().__init__(
            ToolCard(
                id="genesis-office-get-state",
                name="office_get_state",
                description=(
                    "Query the active online Office document currently bound to this conversation, "
                    "including its fileVersion, revision, editable scopes, authorized read/write cell ranges, "
                    "and recent user approval decisions. Always call this before excel_read or excel_edit."
                ),
                input_params={
                    "type": "object",
                    "properties": {},
                    "additionalProperties": False,
                },
                parallel_safe=True,
            )
        )
        self._ctx = ctx

    async def invoke(self, inputs: Any, **kwargs: Any) -> dict[str, Any]:
        del inputs, kwargs
        if not is_office_flag_enabled("office.aiEdit"):
            return {"bound": False, "error": "office.aiEdit feature flag is disabled"}
        state = await asyncio.to_thread(self._ctx.get_active_state)
        if not state.get("bound") or not isinstance(state.get("active"), dict):
            return {
                "bound": False,
                "message": (
                    "No active online Office document is bound to this conversation. "
                    "Ask the user to open the spreadsheet in Online Edit mode."
                ),
            }
        active = state["active"]
        return {
            "bound": True,
            "fileName": active.get("fileName"),
            "format": active.get("format"),
            "fileVersion": active.get("fileVersion"),
            "revision": active.get("revision"),
            "savedRevision": active.get("savedRevision"),
            "scopes": active.get("scopes", []),
            "actions": active.get("actions", []),
            "authorizedReadRanges": _format_authorized_ranges(active.get("authorizedReadRanges", [])),
            "authorizedWriteRanges": _format_authorized_ranges(active.get("authorizedWriteRanges", [])),
            "pendingProposalCount": active.get("pendingProposalCount", 0),
            "recentDecisions": active.get("recentDecisions", []),
        }

    async def stream(self, inputs: Any, **kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        yield await self.invoke(inputs, **kwargs)


class ExcelReadTool(Tool):
    """Read cells strictly within the user-authorized read ranges of the bound spreadsheet."""

    def __init__(self, ctx: _OfficeToolContext) -> None:
        super().__init__(
            ToolCard(
                id="genesis-office-excel-read",
                name="excel_read",
                description=(
                    "Read values and formulas from an authorized cell range of the currently bound online Excel "
                    "spreadsheet. Only ranges within authorizedReadRanges (reported by office_get_state) can be read."
                ),
                input_params={
                    "type": "object",
                    "properties": {
                        "sheetId": {
                            "type": "string",
                            "description": "Target worksheet ID (e.g. '1'). Defaults to the first authorized range's sheetId.",
                        },
                        "a1Range": {
                            "type": "string",
                            "description": "Excel A1 cell or range within authorizedReadRanges, e.g. 'A1:E10' or 'D4'.",
                        },
                    },
                    "required": ["a1Range"],
                    "additionalProperties": False,
                },
                parallel_safe=True,
            )
        )
        self._ctx = ctx

    async def invoke(self, inputs: Any, **kwargs: Any) -> dict[str, Any]:
        del kwargs
        if not is_office_flag_enabled("office.aiEdit"):
            return {"error": "office.aiEdit feature flag is disabled", "code": "NOT_ALLOWED"}
        data = _tool_inputs(inputs)
        state = await asyncio.to_thread(self._ctx.get_active_state)
        if not state.get("bound") or not isinstance(state.get("active"), dict):
            return {"error": "No active bound spreadsheet. Ask user to open Online Edit mode.", "code": "STALE_BINDING"}

        active = state["active"]
        read_ranges = active.get("authorizedReadRanges", [])
        default_sheet = str(read_ranges[0]["sheetId"]) if read_ranges else "1"
        try:
            rect = _normalize_range_arg(data, default_sheet)
        except (ValueError, KeyError, TypeError) as exc:
            return {"error": str(exc), "code": "INVALID_REQUEST"}

        cell_count = (int(rect["rowEnd"]) - int(rect["rowStart"])) * (int(rect["colEnd"]) - int(rect["colStart"]))
        if cell_count > _MAX_AI_READ_CELLS:
            return {
                "error": f"Requested range has {cell_count} cells (limit {_MAX_AI_READ_CELLS}); read a smaller slice.",
                "code": "LIMIT_EXCEEDED",
            }

        try:
            res = await asyncio.to_thread(self._ctx.read_range, rect)
        except OfficeContractError as exc:
            return {"error": str(exc), "code": exc.problem.code, "detail_key": exc.problem.detail_key}

        if "error" in res:
            return res
        return {
            "sheetId": rect["sheetId"],
            "sheetName": res.get("sheetName"),
            "a1Range": format_rect_a1(rect),
            "revision": res.get("revision"),
            "fileVersion": res.get("fileVersion"),
            "rows": res.get("cells") if isinstance(res.get("cells"), list) else res.get("rows", []),
        }

    async def stream(self, inputs: Any, **kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        yield await self.invoke(inputs, **kwargs)


class ExcelEditTool(Tool):
    """Submit a structured, proposal-only Excel edit batch for live user review in the editor."""

    def __init__(self, ctx: _OfficeToolContext) -> None:
        super().__init__(
            ToolCard(
                id="genesis-office-excel-edit",
                name="excel_edit",
                description=(
                    "Propose structured cell value or restricted formula edits on the currently bound online Excel "
                    "spreadsheet. Proposals are previewed live in the user's spreadsheet UI and ONLY applied when the "
                    "user clicks Confirm/Apply in the editor (with single-step Ctrl+Z undo). "
                    "Batch ALL related cell/range edits for the user's request into a SINGLE excel_edit call (multiple "
                    "items in `changes`) so the user only reviews and confirms ONCE. "
                    "When the user has already requested a specific edit in chat, call office_get_state and excel_edit "
                    "directly without asking for an extra text confirmation round—the live editor preview banner IS "
                    "the user's confirmation. "
                    "CRITICAL: Once excel_edit returns status='pending_user_confirmation', IMMEDIATELY stop calling tools "
                    "and end your turn with a concise reply inviting the user to confirm or reject in the right-hand editor. "
                    "NEVER run bash sleep/ping or poll office_get_state in a loop waiting for the user to click Confirm, "
                    "and do not overwrite the .xlsx file on disk with scripts while bound."
                ),
                input_params={
                    "type": "object",
                    "properties": {
                        "expectedRevision": {
                            "type": "integer",
                            "description": (
                                "Optional current revision from office_get_state (prevents overwriting concurrent "
                                "manual edits; defaults to the active session revision if omitted)."
                            ),
                        },
                        "summary": {
                            "type": "string",
                            "description": (
                                "Short, scannable title of the proposed batch (ideally under 40 Chinese characters, "
                                "e.g. '修改 5 处设备名称与汇总公式'). Detailed per-cell diffs are displayed automatically "
                                "in the editor's review drawer."
                            ),
                        },
                        "changes": {
                            "type": "array",
                            "minItems": 1,
                            "items": {
                                "type": "object",
                                "properties": {
                                    "action": {"type": "string", "enum": ["xlsx.set_values", "xlsx.set_formula"]},
                                    "sheetId": {"type": "string"},
                                    "a1Range": {
                                        "type": "string",
                                        "description": "Target A1 cell or rectangular range, e.g. 'A2' or 'D4:D5'.",
                                    },
                                    "values": {
                                        "type": "array",
                                        "description": "2D row-major matrix of scalar values for xlsx.set_values.",
                                    },
                                    "formula": {
                                        "type": "string",
                                        "description": "Restricted Excel formula starting with '=' for single-cell xlsx.set_formula.",
                                    },
                                },
                                "required": ["action", "a1Range"],
                            },
                        },
                    },
                    "required": ["changes"],
                    "additionalProperties": False,
                },
                parallel_safe=False,
            )
        )
        self._ctx = ctx

    async def invoke(self, inputs: Any, **kwargs: Any) -> dict[str, Any]:
        del kwargs
        if not is_office_flag_enabled("office.aiEdit"):
            return {"error": "office.aiEdit feature flag is disabled", "code": "NOT_ALLOWED"}
        data = _tool_inputs(inputs)
        raw_expected = data.get("expectedRevision")
        raw_changes = data.get("changes")
        summary = str(data.get("summary") or "").strip()[:300]

        parsed_expected_rev: int | None = None
        if raw_expected is not None:
            try:
                parsed_expected_rev = _coerce_non_negative_int(raw_expected, "expectedRevision")
            except ValueError as exc:
                return {"error": str(exc), "code": "INVALID_REQUEST"}

        if isinstance(raw_changes, str):
            try:
                raw_changes = json.loads(raw_changes)
            except (ValueError, TypeError):
                return {"error": "changes must be a non-empty list", "code": "INVALID_REQUEST"}
        if not isinstance(raw_changes, list) or not raw_changes:
            return {"error": "changes must be a non-empty list", "code": "INVALID_REQUEST"}

        state = await asyncio.to_thread(self._ctx.get_active_state)
        if not state.get("bound") or not isinstance(state.get("active"), dict):
            return {"error": "No active bound spreadsheet. Ask user to open Online Edit mode.", "code": "STALE_BINDING"}

        active = state["active"]
        expected_rev = (
            parsed_expected_rev
            if parsed_expected_rev is not None
            else _coerce_non_negative_int(active.get("revision", 0), "expectedRevision")
        )
        write_ranges = active.get("authorizedWriteRanges", [])
        default_sheet = str(write_ranges[0]["sheetId"]) if write_ranges else "1"

        normalized_changes: list[dict[str, Any]] = []
        for item in raw_changes:
            if isinstance(item, str):
                try:
                    item = json.loads(item)
                except (ValueError, TypeError):
                    return {"error": "Each change item must be an object", "code": "INVALID_REQUEST"}
            if not isinstance(item, dict):
                return {"error": "Each change item must be an object", "code": "INVALID_REQUEST"}
            action = item.get("action")
            try:
                rect = _normalize_range_arg(item, default_sheet)
            except (ValueError, KeyError, TypeError) as exc:
                return {"error": str(exc), "code": "INVALID_REQUEST"}

            if action == "xlsx.set_values":
                values = item.get("values")
                if isinstance(values, str):
                    try:
                        values = json.loads(values)
                    except (ValueError, TypeError):
                        return {"error": "xlsx.set_values requires a 2D 'values' array", "code": "INVALID_REQUEST"}
                if not isinstance(values, list):
                    return {"error": "xlsx.set_values requires a 2D 'values' array", "code": "INVALID_REQUEST"}
                if (
                    values
                    and all(not isinstance(v, list) for v in values)
                    and (int(rect["rowEnd"]) - int(rect["rowStart"])) == 1
                    and len(values) == (int(rect["colEnd"]) - int(rect["colStart"]))
                ):
                    values = [values]
                normalized_changes.append({"action": "xlsx.set_values", "range": rect, "values": values})
            elif action == "xlsx.set_formula":
                formula = item.get("formula")
                if not isinstance(formula, str):
                    return {"error": "xlsx.set_formula requires a string 'formula'", "code": "INVALID_REQUEST"}
                normalized_changes.append({"action": "xlsx.set_formula", "range": rect, "formula": formula})
            else:
                return {"error": f"Unsupported action: {action!r}", "code": "INVALID_REQUEST"}

        try:
            res = await asyncio.to_thread(
                self._ctx.propose_changes,
                expected_revision=expected_rev,
                changes=normalized_changes,
                summary=summary,
            )
        except OfficeContractError as exc:
            return {"error": str(exc), "code": exc.problem.code, "detail_key": exc.problem.detail_key}

        if "error" in res:
            return res

        proposed = res.get("proposed", {})
        return {
            "status": "pending_user_confirmation",
            "requiresUserConfirmation": True,
            "nextAction": "STOP_AND_REPLY_TO_USER",
            "proposalId": proposed.get("proposalId"),
            "proposalDigest": proposed.get("proposalDigest"),
            "expectedRevision": proposed.get("expectedRevision"),
            "expiresAt": proposed.get("expiresAt"),
            "summary": summary,
            "changesPreview": res.get("changesPreview", []),
            "message": (
                "Proposal submitted and previewing live in the user's spreadsheet editor. "
                "STOP calling tools immediately and end your turn now with a brief reply asking the user "
                "to click Confirm/Apply or Reject in the right-hand editor. "
                "NEVER sleep, ping, or poll office_get_state waiting for user confirmation, "
                "and do not overwrite the file on disk."
            ),
        }

    async def stream(self, inputs: Any, **kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        yield await self.invoke(inputs, **kwargs)


class WordReadTool(Tool):
    """Read bounded paragraph slices and document outline from the currently bound online Word (.docx)."""

    def __init__(self, ctx: _OfficeToolContext) -> None:
        super().__init__(
            ToolCard(
                id="genesis-office-word-read",
                name="word_read",
                description=(
                    "Read paragraphs, heading outline, and paragraphIds from the currently bound online Word (.docx) "
                    "document. Always call this (or office_get_state) before word_edit to get exact paragraphId values."
                ),
                input_params={
                    "type": "object",
                    "properties": {
                        "startIndex": {
                            "type": "integer",
                            "description": "0-based starting paragraph index (default 0).",
                        },
                        "maxParagraphs": {
                            "type": "integer",
                            "description": "Maximum number of paragraphs to return (1-100, default 40).",
                        },
                        "paragraphIds": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Optional explicit list of paragraphIds (e.g. ['p_2', 'p_5']) to read.",
                        },
                    },
                    "additionalProperties": False,
                },
                parallel_safe=True,
            )
        )
        self._ctx = ctx

    async def invoke(self, inputs: Any, **kwargs: Any) -> dict[str, Any]:
        del kwargs
        if not is_office_flag_enabled("office.aiEdit") or not is_office_flag_enabled("office.word"):
            return {"error": "Word AI collaboration is disabled", "code": "NOT_ALLOWED"}
        data = _tool_inputs(inputs)
        try:
            start_index = (
                _coerce_non_negative_int(data["startIndex"], "startIndex")
                if data.get("startIndex") is not None
                else 0
            )
            max_paragraphs = (
                _coerce_non_negative_int(data["maxParagraphs"], "maxParagraphs")
                if data.get("maxParagraphs") is not None
                else 40
            )
        except ValueError as exc:
            return {"error": str(exc), "code": "INVALID_REQUEST"}

        raw_pids = data.get("paragraphIds")
        if isinstance(raw_pids, str):
            try:
                raw_pids = json.loads(raw_pids)
            except (ValueError, TypeError):
                raw_pids = [raw_pids]
        para_ids = [str(p).strip() for p in raw_pids if str(p).strip()] if isinstance(raw_pids, list) else None

        try:
            res = await asyncio.to_thread(
                self._ctx.read_docx_paragraphs,
                start_index=start_index,
                max_paragraphs=max(1, min(100, max_paragraphs)),
                paragraph_ids=para_ids,
            )
        except OfficeContractError as exc:
            return {"error": str(exc), "code": exc.problem.code, "detail_key": exc.problem.detail_key}
        return res

    async def stream(self, inputs: Any, **kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        yield await self.invoke(inputs, **kwargs)


class WordEditTool(Tool):
    """Submit a structured, proposal-only Word (.docx) paragraph edit batch for inline Git-diff review."""

    def __init__(self, ctx: _OfficeToolContext) -> None:
        super().__init__(
            ToolCard(
                id="genesis-office-word-edit",
                name="word_edit",
                description=(
                    "Propose structured paragraph text edits on the currently bound online Word (.docx) document. "
                    "Proposals render live in-place as Git-style red/green inline diffs in the Word editor and are "
                    "ONLY applied when the user clicks Accept/Apply (with single-step Ctrl+Z undo). "
                    "Batch ALL related paragraph revisions into ONE word_edit call so the user reviews once. "
                    "CRITICAL: Once word_edit returns status='pending_user_confirmation', IMMEDIATELY stop calling tools "
                    "and end your turn with a concise reply inviting the user to review and apply in the right-hand editor. "
                    "NEVER run bash sleep/ping or poll office_get_state waiting for confirmation, and do not overwrite "
                    "the .docx file on disk while bound."
                ),
                input_params={
                    "type": "object",
                    "properties": {
                        "expectedRevision": {
                            "type": "integer",
                            "description": "Optional current revision from office_get_state (defaults to active revision).",
                        },
                        "summary": {
                            "type": "string",
                            "description": (
                                "Short, scannable title of the proposed batch (ideally under 40 Chinese characters, "
                                "e.g. '润色第 2、4 段项目背景与风险说明')."
                            ),
                        },
                        "changes": {
                            "type": "array",
                            "minItems": 1,
                            "items": {
                                "type": "object",
                                "properties": {
                                    "paragraphId": {
                                        "type": "string",
                                        "description": "Target paragraphId from word_read (e.g. 'p_2' or 'tbl_0_r0_c1_p0').",
                                    },
                                    "oldText": {
                                        "type": "string",
                                        "description": "Optional exact substring inside the paragraph to replace; omit to replace the full paragraph.",
                                    },
                                    "text": {
                                        "type": "string",
                                        "description": "Replacement text for the paragraph or matched oldText substring.",
                                    },
                                },
                                "required": ["paragraphId", "text"],
                            },
                        },
                    },
                    "required": ["changes"],
                    "additionalProperties": False,
                },
                parallel_safe=False,
            )
        )
        self._ctx = ctx

    async def invoke(self, inputs: Any, **kwargs: Any) -> dict[str, Any]:
        del kwargs
        if not is_office_flag_enabled("office.aiEdit") or not is_office_flag_enabled("office.word"):
            return {"error": "Word AI collaboration is disabled", "code": "NOT_ALLOWED"}
        data = _tool_inputs(inputs)
        raw_expected = data.get("expectedRevision")
        raw_changes = data.get("changes")
        summary = str(data.get("summary") or "").strip()[:300]

        parsed_expected_rev: int | None = None
        if raw_expected is not None:
            try:
                parsed_expected_rev = _coerce_non_negative_int(raw_expected, "expectedRevision")
            except ValueError as exc:
                return {"error": str(exc), "code": "INVALID_REQUEST"}

        if isinstance(raw_changes, str):
            try:
                raw_changes = json.loads(raw_changes)
            except (ValueError, TypeError):
                return {"error": "changes must be a non-empty list", "code": "INVALID_REQUEST"}
        if not isinstance(raw_changes, list) or not raw_changes:
            return {"error": "changes must be a non-empty list", "code": "INVALID_REQUEST"}

        state = await asyncio.to_thread(self._ctx.get_active_state)
        if not state.get("bound") or not isinstance(state.get("active"), dict):
            return {"error": "No active bound Word document. Ask user to open Online Edit mode.", "code": "STALE_BINDING"}

        active = state["active"]
        if active.get("format") != "docx":
            return {"error": "Active bound document is not a Word (.docx) document.", "code": "INVALID_REQUEST"}

        expected_rev = (
            parsed_expected_rev
            if parsed_expected_rev is not None
            else _coerce_non_negative_int(active.get("revision", 0), "expectedRevision")
        )

        # Resolve target paragraphs once so we compute exact UTF-16 spans and SHA-256 textDigest safely.
        needed_pids: list[str] = []
        parsed_items: list[dict[str, Any]] = []
        for raw_item in raw_changes:
            item = raw_item
            if isinstance(item, str):
                try:
                    item = json.loads(item)
                except (ValueError, TypeError):
                    return {"error": "Each change item must be an object", "code": "INVALID_REQUEST"}
            if not isinstance(item, dict):
                return {"error": "Each change item must be an object", "code": "INVALID_REQUEST"}
            parsed_items.append(item)
            if isinstance(item.get("span"), dict) and item["span"].get("paragraphId"):
                needed_pids.append(str(item["span"]["paragraphId"]))
            elif item.get("paragraphId"):
                needed_pids.append(str(item["paragraphId"]))

        para_map: dict[str, dict[str, Any]] = {}
        if needed_pids:
            try:
                read_res = await asyncio.to_thread(
                    self._ctx.read_docx_paragraphs,
                    paragraph_ids=list(dict.fromkeys(needed_pids)),
                )
            except OfficeContractError as exc:
                return {"error": str(exc), "code": exc.problem.code, "detail_key": exc.problem.detail_key}
            if "error" in read_res:
                return read_res
            for p in read_res.get("paragraphs", []):
                if isinstance(p, dict) and p.get("paragraphId"):
                    para_map[str(p["paragraphId"])] = p

        # Collapse multiple changes targeting the same paragraphId into one canonical full-paragraph
        # replacement (applied cleanly to original text) so UTF-16 offsets never drift across edits.
        merged_by_pid: dict[str, dict[str, Any]] = {}
        ordered_pids: list[str] = []
        raw_span_changes: list[dict[str, Any]] = []

        for item in parsed_items:
            if not isinstance(item.get("text"), str):
                return {"error": "Each change item requires a string 'text'", "code": "INVALID_REQUEST"}
            new_text = item["text"]
            if isinstance(item.get("span"), dict):
                span = dict(item["span"])
                span.setdefault("partId", "document")
                pid = str(span.get("paragraphId") or "")
                p_info = para_map.get(pid)
                if p_info is not None and not span.get("textDigest"):
                    span["textDigest"] = str(p_info["textDigest"])
                try:
                    span["startUtf16"] = _coerce_non_negative_int(span["startUtf16"], "startUtf16")
                    span["endUtf16"] = _coerce_non_negative_int(span["endUtf16"], "endUtf16")
                except (KeyError, ValueError) as exc:
                    return {"error": str(exc), "code": "INVALID_REQUEST"}
                raw_span_changes.append({"action": "docx.replace_text", "span": span, "text": new_text})
                continue

            pid = str(item.get("paragraphId") or "").strip()
            if not pid:
                return {"error": "Missing paragraphId in change item", "code": "INVALID_REQUEST"}
            p_info = para_map.get(pid)
            if p_info is None:
                return {"error": f"Paragraph '{pid}' not found; call word_read first.", "code": "INVALID_REQUEST"}
            if p_info.get("protected"):
                return {"error": f"Paragraph '{pid}' is protected and cannot be edited.", "code": "NOT_ALLOWED"}

            orig_text = str(p_info.get("text") or "")
            entry = merged_by_pid.get(pid)
            if entry is None:
                entry = {
                    "orig_text": orig_text,
                    "cur_text": orig_text,
                    "text_digest": str(p_info.get("textDigest") or text_digest(orig_text)),
                    "single_sub": None,
                    "edit_count": 0,
                }
                merged_by_pid[pid] = entry
                ordered_pids.append(pid)

            old_sub = item.get("oldText")
            if isinstance(old_sub, str) and old_sub:
                idx = entry["cur_text"].find(old_sub)
                if idx < 0:
                    return {
                        "error": f"oldText not found in paragraph '{pid}'. Read the paragraph again or omit oldText to replace the whole paragraph.",
                        "code": "STALE_REVISION",
                    }
                if entry["edit_count"] == 0:
                    start_u16 = utf16_len(orig_text[:idx])
                    end_u16 = start_u16 + utf16_len(old_sub)
                    entry["single_sub"] = (start_u16, end_u16, new_text)
                else:
                    entry["single_sub"] = None
                entry["cur_text"] = entry["cur_text"][:idx] + new_text + entry["cur_text"][idx + len(old_sub) :]
                entry["edit_count"] += 1
            else:
                entry["single_sub"] = None
                entry["cur_text"] = new_text
                entry["edit_count"] += 1

        normalized_changes: list[dict[str, Any]] = list(raw_span_changes)
        for pid in ordered_pids:
            entry = merged_by_pid[pid]
            if entry["single_sub"] is not None:
                start_u16, end_u16, frag = entry["single_sub"]
                normalized_changes.append(
                    {
                        "action": "docx.replace_text",
                        "span": {
                            "partId": "document",
                            "paragraphId": pid,
                            "startUtf16": start_u16,
                            "endUtf16": end_u16,
                            "textDigest": entry["text_digest"],
                        },
                        "text": frag,
                    }
                )
            else:
                normalized_changes.append(
                    {
                        "action": "docx.replace_text",
                        "span": {
                            "partId": "document",
                            "paragraphId": pid,
                            "startUtf16": 0,
                            "endUtf16": utf16_len(entry["orig_text"]),
                            "textDigest": entry["text_digest"],
                        },
                        "text": entry["cur_text"],
                    }
                )

        try:
            res = await asyncio.to_thread(
                self._ctx.propose_docx_changes,
                expected_revision=expected_rev,
                changes=normalized_changes,
                summary=summary,
            )
        except OfficeContractError as exc:
            return {"error": str(exc), "code": exc.problem.code, "detail_key": exc.problem.detail_key}

        if "error" in res:
            return res

        proposed = res.get("proposed", {})
        return {
            "status": "pending_user_confirmation",
            "requiresUserConfirmation": True,
            "nextAction": "STOP_AND_REPLY_TO_USER",
            "proposalId": proposed.get("proposalId"),
            "proposalDigest": proposed.get("proposalDigest"),
            "expectedRevision": proposed.get("expectedRevision"),
            "expiresAt": proposed.get("expiresAt"),
            "summary": summary,
            "changesPreview": res.get("changesPreview", []),
            "message": (
                "Word edit proposal submitted and previewing live as inline Git diffs in the user's editor. "
                "STOP calling tools immediately and end your turn now with a concise reply asking the user "
                "to review and accept or reject in the right-hand Word editor. "
                "NEVER sleep, ping, or poll office_get_state waiting for user confirmation, "
                "and do not overwrite the file on disk."
            ),
        }

    async def stream(self, inputs: Any, **kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        yield await self.invoke(inputs, **kwargs)


class PptxReadTool(Tool):
    """Read slides and editable text shapes from the active online PowerPoint presentation."""

    def __init__(self, ctx: _OfficeToolContext) -> None:
        super().__init__(
            ToolCard(
                id="genesis-office-pptx-read",
                name="pptx_read",
                description=(
                    "Read slides and editable text shapes (with slideId, shapeId, textDigest, and current text) "
                    "from the active online PowerPoint (.pptx) presentation currently bound to this conversation. "
                    "Always read target slides before calling pptx_edit."
                ),
                input_params={
                    "type": "object",
                    "properties": {
                        "slideNumbers": {
                            "type": "array",
                            "items": {"type": "integer", "minimum": 1},
                            "description": "Optional 1-based slide numbers to read (omit to read from slide 1).",
                        },
                        "maxSlides": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 50,
                            "default": 20,
                        },
                    },
                    "additionalProperties": False,
                },
            )
        )
        self._ctx = ctx

    async def invoke(self, inputs: Any, **kwargs: Any) -> dict[str, Any]:
        data = _tool_inputs(inputs)
        raw_nums = data.get("slideNumbers")
        slide_numbers: list[int] | None = None
        if isinstance(raw_nums, list):
            slide_numbers = []
            for item in raw_nums:
                try:
                    n = _coerce_non_negative_int(item, "slideNumbers[]")
                    if n >= 1:
                        slide_numbers.append(n)
                except ValueError:
                    continue
        try:
            max_slides = _coerce_non_negative_int(data.get("maxSlides", 20), "maxSlides") if data.get("maxSlides") is not None else 20
        except ValueError as exc:
            return {"error": str(exc), "code": "INVALID_REQUEST"}
        max_slides = max(1, min(50, max_slides))
        try:
            return await asyncio.to_thread(
                self._ctx.read_pptx_slides,
                slide_numbers=slide_numbers or None,
                max_slides=max_slides,
            )
        except OfficeContractError as exc:
            return {"error": str(exc), "code": exc.problem.code, "detail_key": exc.problem.detail_key}

    async def stream(self, inputs: Any, **kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        yield await self.invoke(inputs, **kwargs)


class PptxEditTool(Tool):
    """Submit a structured PPTX shape text edit proposal for live user preview & confirmation."""

    def __init__(self, ctx: _OfficeToolContext) -> None:
        super().__init__(
            ToolCard(
                id="genesis-office-pptx-edit",
                name="pptx_edit",
                description=(
                    "Submit a structured PowerPoint text edit proposal for live preview in the user's online PPT editor. "
                    "NEVER writes directly to disk; the user reviews inline diffs on the slide and clicks Confirm or Reject. "
                    "Provide slideId, shapeId, and either newText (full shape replacement) or oldText + newText (targeted replacement). "
                    "After submitting, STOP calling tools immediately and ask the user to confirm in the right-hand PPT editor."
                ),
                input_params={
                    "type": "object",
                    "properties": {
                        "expectedRevision": {
                            "type": "integer",
                            "minimum": 0,
                            "description": "Optional current document revision from office_get_state / pptx_read.",
                        },
                        "summary": {
                            "type": "string",
                            "description": "Concise human-readable summary of proposed slide changes.",
                        },
                        "edits": {
                            "type": "array",
                            "minItems": 1,
                            "maxItems": 40,
                            "items": {
                                "type": "object",
                                "properties": {
                                    "slideId": {"type": "string", "description": "Slide ID e.g. 'slide_1'."},
                                    "shapeId": {"type": "string", "description": "Shape ID e.g. 'sp_2'."},
                                    "oldText": {
                                        "type": "string",
                                        "description": "Optional exact substring to replace inside this shape.",
                                    },
                                    "newText": {
                                        "type": "string",
                                        "description": "Replacement text (replaces oldText if provided, otherwise full shape text).",
                                    },
                                },
                                "required": ["slideId", "shapeId", "newText"],
                            },
                        },
                    },
                    "required": ["edits"],
                    "additionalProperties": False,
                },
            )
        )
        self._ctx = ctx

    async def invoke(self, inputs: Any, **kwargs: Any) -> dict[str, Any]:
        data = _tool_inputs(inputs)
        raw_edits = data.get("edits")
        if not isinstance(raw_edits, list) or not raw_edits:
            return {"error": "edits must be a non-empty list", "code": "INVALID_REQUEST"}

        summary = str(data.get("summary") or "").strip() or "AI 幻灯片文本修改建议"
        live_state = await asyncio.to_thread(self._ctx.get_active_state)
        if not live_state.get("bound") or not isinstance(live_state.get("active"), dict):
            return {
                "error": "No active online PowerPoint presentation is bound to this conversation.",
                "code": "STALE_BINDING",
            }
        active_rev = int(live_state["active"].get("revision") or 0)
        raw_rev = data.get("expectedRevision")
        if raw_rev is None or raw_rev == "":
            expected_rev = active_rev
        else:
            try:
                expected_rev = _coerce_non_negative_int(raw_rev, "expectedRevision")
            except ValueError as exc:
                return {"error": str(exc), "code": "INVALID_REQUEST"}

        # Read live slides to resolve exact textDigest & perform safe substring replacement
        slides_res = await asyncio.to_thread(self._ctx.read_pptx_slides, max_slides=50)
        if "error" in slides_res:
            return slides_res
        shape_lookup: dict[tuple[str, str], dict[str, Any]] = {}
        for sl in slides_res.get("slides", []):
            for sh in sl.get("shapes", []):
                shape_lookup[(str(sl["slideId"]), str(sh["shapeId"]))] = sh

        # Collapse multiple targeted edits on the same (slideId, shapeId) cleanly
        pending_by_key: dict[tuple[str, str], dict[str, Any]] = {}
        order_keys: list[tuple[str, str]] = []

        for item in raw_edits:
            if not isinstance(item, dict):
                return {"error": "Each edit must be an object", "code": "INVALID_REQUEST"}
            slide_id = str(item.get("slideId") or "").strip()
            shape_id = str(item.get("shapeId") or "").strip()
            if not slide_id or not shape_id:
                return {"error": "Each edit requires slideId and shapeId", "code": "INVALID_REQUEST"}
            key = (slide_id, shape_id)
            live_shape = shape_lookup.get(key)
            if live_shape is None:
                return {"error": f"Shape {shape_id} not found on {slide_id}", "code": "INVALID_REQUEST"}
            if not live_shape.get("editable") or live_shape.get("protected"):
                return {
                    "error": f"Shape {shape_id} on {slide_id} is protected and cannot be edited",
                    "code": "NOT_ALLOWED",
                }
            if key not in pending_by_key:
                pending_by_key[key] = {
                    "origDigest": str(live_shape["textDigest"]),
                    "currentText": str(live_shape.get("text") or ""),
                }
                order_keys.append(key)

            new_text = str(item.get("newText") if item.get("newText") is not None else "")
            old_text = item.get("oldText")
            if isinstance(old_text, str) and old_text:
                cur_text = pending_by_key[key]["currentText"]
                if old_text not in cur_text:
                    return {
                        "error": f"oldText not found in {slide_id}/{shape_id}",
                        "code": "STALE_REVISION",
                    }
                pending_by_key[key]["currentText"] = cur_text.replace(old_text, new_text, 1)
            else:
                pending_by_key[key]["currentText"] = new_text

        normalized_changes = [
            {
                "action": "pptx.set_text",
                "shape": {
                    "slideId": slide_id,
                    "shapeId": shape_id,
                    "textDigest": pending_by_key[(slide_id, shape_id)]["origDigest"],
                },
                "text": pending_by_key[(slide_id, shape_id)]["currentText"],
            }
            for slide_id, shape_id in order_keys
        ]

        try:
            res = await asyncio.to_thread(
                self._ctx.propose_pptx_changes,
                expected_revision=expected_rev,
                changes=normalized_changes,
                summary=summary,
            )
        except OfficeContractError as exc:
            return {"error": str(exc), "code": exc.problem.code, "detail_key": exc.problem.detail_key}

        if "error" in res:
            return res

        proposed = res.get("proposed", {})
        return {
            "status": "pending_user_confirmation",
            "requiresUserConfirmation": True,
            "nextAction": "STOP_AND_REPLY_TO_USER",
            "proposalId": proposed.get("proposalId"),
            "proposalDigest": proposed.get("proposalDigest"),
            "expectedRevision": proposed.get("expectedRevision"),
            "expiresAt": proposed.get("expiresAt"),
            "summary": summary,
            "changesPreview": res.get("changesPreview", []),
            "message": (
                "PowerPoint edit proposal submitted and previewing live on the slide canvas. "
                "STOP calling tools immediately and end your turn now with a concise reply asking the user "
                "to review and accept or reject in the right-hand PPT editor. "
                "NEVER sleep, ping, or poll office_get_state waiting for user confirmation, "
                "and do not overwrite the file on disk."
            ),
        }

    async def stream(self, inputs: Any, **kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        yield await self.invoke(inputs, **kwargs)


class GenesisOfficeToolkit:
    """Session-scoped Office AI collaboration toolkit (Excel + Word + PowerPoint, format-filterable)."""

    def __init__(
        self,
        *,
        session_id: str,
        user_id: str | None = None,
        project_dir: str | Path | None = None,
        service: OfficeCollaborationService | None = None,
    ) -> None:
        self._ctx = _OfficeToolContext(
            session_id=session_id,
            principal_id=str(user_id or "").strip() or "local_user",
            project_dir=project_dir,
            service=service,
        )

    def update_runtime_context(
        self,
        *,
        session_id: str,
        user_id: str | None = None,
        project_dir: str | Path | None = None,
    ) -> None:
        self._ctx.session_id = session_id or "chat_default"
        self._ctx.principal_id = str(user_id or "").strip() or "local_user"
        if project_dir is not None:
            self._ctx.project_dir = project_dir

    def get_tools(self, doc_format: str | None = None) -> list[Tool]:
        if doc_format == "xlsx":
            return [
                OfficeGetStateTool(self._ctx),
                ExcelReadTool(self._ctx),
                ExcelEditTool(self._ctx),
            ]
        if doc_format == "docx":
            return [
                OfficeGetStateTool(self._ctx),
                WordReadTool(self._ctx),
                WordEditTool(self._ctx),
            ]
        if doc_format == "pptx":
            return [
                OfficeGetStateTool(self._ctx),
                PptxReadTool(self._ctx),
                PptxEditTool(self._ctx),
            ]
        return [
            OfficeGetStateTool(self._ctx),
            ExcelReadTool(self._ctx),
            ExcelEditTool(self._ctx),
            WordReadTool(self._ctx),
            WordEditTool(self._ctx),
            PptxReadTool(self._ctx),
            PptxEditTool(self._ctx),
        ]
