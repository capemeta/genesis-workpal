"""Controlled AI Office tool bridge enforcing scoped read authorization and proposal-only writes.

Honors all four non-negotiable user constraints:
1. Scoped read authorization (never reads full document without explicit range grant).
2. Proposal-only writes (AI registers office.proposed; user explicitly triggers HTTP grant_apply).
3. Server-side restricted formula parser & dependency authorization check.
4. Explicit single-step completion with post-apply verification payload (no blind auto-chaining).
"""

from __future__ import annotations

import secrets
from typing import Any

from jiuwenswarm.genesis_office.contract import (
    OfficeContractError,
    OfficeProblem,
    validate_change_batch_domain,
)
from jiuwenswarm.genesis_office.docx_package import (
    hydrate_docx_document,
    read_docx_paragraphs_slice,
    utf16_offset_to_py_index,
)
from jiuwenswarm.genesis_office.pptx_package import hydrate_pptx_presentation
from jiuwenswarm.genesis_office.formula_guard import (
    CellRect,
    analyze_restricted_formula,
    index_to_col_letters,
    is_rect_within_authorized,
)
from jiuwenswarm.genesis_office.service import OfficeCollaborationService
from jiuwenswarm.genesis_office.workbook_model import (
    extract_formula_dependencies,
    read_sheet_range_matrix,
)


def _rect_from_dict(rect_dict: dict[str, Any]) -> CellRect:
    return CellRect(
        row_start=int(rect_dict["rowStart"]),
        row_end=int(rect_dict["rowEnd"]),
        col_start=int(rect_dict["colStart"]),
        col_end=int(rect_dict["colEnd"]),
    )


def format_rect_a1(rect_dict: dict[str, Any]) -> str:
    """Format a schema Rect dictionary as a human-readable A1 range (e.g. 'D4' or 'E4:E7')."""
    r1 = int(rect_dict["rowStart"])
    r2 = int(rect_dict["rowEnd"])
    c1 = int(rect_dict["colStart"])
    c2 = int(rect_dict["colEnd"])
    start = f"{index_to_col_letters(c1)}{r1 + 1}"
    if r2 - r1 == 1 and c2 - c1 == 1:
        return start
    end = f"{index_to_col_letters(c2 - 1)}{r2}"
    return f"{start}:{end}"


def read_authorized_xlsx_range(
    service: OfficeCollaborationService,
    *,
    binding: dict[str, Any],
    principal_id: str,
    target_range: dict[str, Any],
) -> dict[str, Any]:
    """Read an authorized range for AI context; rejects cells outside authorized_read_ranges."""
    doc, session = service._require_active_session(binding, principal_id, required_scope="read")
    sheet_id = str(target_range["sheetId"])
    rect = _rect_from_dict(target_range)

    if not is_rect_within_authorized(sheet_id, rect, session.authorized_read_ranges):
        raise OfficeContractError(
            "Requested read range is outside authorized read scope",
            OfficeProblem(
                code="NOT_ALLOWED",
                detail_key="office.error.readRangeNotAuthorized",
                retryable=False,
            ),
        )

    raw_bytes = service._storage.read_bytes(doc.storage_domain, doc.canonical_locator)
    matrix = read_sheet_range_matrix(raw_bytes, sheet_id, rect)
    matrix["binding"] = binding
    matrix["revision"] = session.revision
    matrix["fileVersion"] = doc.file_version
    return matrix


def propose_xlsx_changes(
    service: OfficeCollaborationService,
    *,
    binding: dict[str, Any],
    principal_id: str,
    expected_revision: int,
    changes: list[dict[str, Any]],
    operation_id: str | None = None,
    summary: str = "",
) -> dict[str, Any]:
    """Register an AI proposal (never auto-applies) and return structured preview metadata."""
    op_id = operation_id or f"op_ai_{secrets.token_hex(6)}"
    proposed = service.register_proposal(
        {
            "schemaVersion": 1,
            "type": "office.propose",
            "binding": binding,
            "operationId": op_id,
            "expectedRevision": expected_revision,
            "changes": changes,
        },
        principal_id=principal_id,
        summary=summary,
    )

    change_summaries: list[dict[str, Any]] = []
    for change in changes:
        action = change["action"]
        a1 = format_rect_a1(change["range"])
        entry: dict[str, Any] = {
            "action": action,
            "sheetId": change["range"]["sheetId"],
            "a1": a1,
        }
        if action == "xlsx.set_formula":
            analyze_restricted_formula(change["formula"])
            entry["formula"] = change["formula"]
            entry["dependencies"] = extract_formula_dependencies(change["formula"])
        elif action == "xlsx.set_values":
            entry["values"] = change["values"]
        change_summaries.append(entry)

    return {
        "proposed": proposed,
        "summary": summary,
        "requiresUserConfirmation": True,
        "changesPreview": change_summaries,
    }


def read_authorized_docx_paragraphs(
    service: OfficeCollaborationService,
    *,
    binding: dict[str, Any],
    principal_id: str,
    start_index: int = 0,
    max_paragraphs: int = 40,
    paragraph_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Read a bounded slice of paragraphs from the bound DOCX document for controlled AI context."""
    doc, session = service._require_active_session(binding, principal_id, required_scope="read")
    if doc.format != "docx":
        raise OfficeContractError(
            "Bound document is not a DOCX document",
            OfficeProblem(
                code="INVALID_REQUEST",
                detail_key="office.error.unsupportedFormat",
                retryable=False,
            ),
        )
    raw_bytes = service._storage.read_bytes(doc.storage_domain, doc.canonical_locator)
    data = read_docx_paragraphs_slice(
        raw_bytes,
        start_index=start_index,
        max_paragraphs=max_paragraphs,
        paragraph_ids=paragraph_ids,
    )
    data["binding"] = binding
    data["revision"] = session.revision
    data["fileVersion"] = doc.file_version
    return data


def propose_docx_changes(
    service: OfficeCollaborationService,
    *,
    binding: dict[str, Any],
    principal_id: str,
    expected_revision: int,
    changes: list[dict[str, Any]],
    operation_id: str | None = None,
    summary: str = "",
) -> dict[str, Any]:
    """Register a proposal-only DOCX edit batch (`docx.replace_text`) with diff preview metadata."""
    doc, _ = service._require_active_session(binding, principal_id, required_scope="propose")
    if doc.format != "docx":
        raise OfficeContractError(
            "Bound document is not a DOCX document",
            OfficeProblem(
                code="INVALID_REQUEST",
                detail_key="office.error.unsupportedFormat",
                retryable=False,
            ),
        )
    raw_bytes = service._storage.read_bytes(doc.storage_domain, doc.canonical_locator)
    hydrated = hydrate_docx_document(raw_bytes)
    para_lookup: dict[str, dict[str, Any]] = {}
    for blk in hydrated["blocks"]:
        if blk["kind"] == "paragraph":
            para_lookup[blk["id"]] = blk
        elif blk["kind"] == "table":
            for row in blk["rows"]:
                for cell in row:
                    for cp in cell["paragraphs"]:
                        para_lookup[cp["id"]] = cp

    change_summaries: list[dict[str, Any]] = []
    for change in changes:
        if change.get("action") != "docx.replace_text":
            raise OfficeContractError(
                f"Unsupported DOCX proposal action: {change.get('action')!r}",
                OfficeProblem(
                    code="INVALID_REQUEST",
                    detail_key="office.error.unsupportedAction",
                    retryable=False,
                ),
            )
        span = change["span"]
        pid = str(span["paragraphId"])
        para = para_lookup.get(pid)
        if para is None:
            raise OfficeContractError(
                f"Paragraph '{pid}' not found in document",
                OfficeProblem(
                    code="INVALID_REQUEST",
                    detail_key="office.error.invalidSpan",
                    retryable=False,
                ),
            )
        if para.get("protected"):
            raise OfficeContractError(
                f"Paragraph '{pid}' is protected and cannot be modified",
                OfficeProblem(
                    code="NOT_ALLOWED",
                    detail_key="office.error.protectedParagraph",
                    retryable=False,
                ),
            )
        cur_text = str(para["text"])
        try:
            start_py = utf16_offset_to_py_index(cur_text, int(span["startUtf16"]))
            end_py = utf16_offset_to_py_index(cur_text, int(span["endUtf16"]))
        except ValueError as exc:
            raise OfficeContractError(
                str(exc),
                OfficeProblem(
                    code="INVALID_REQUEST",
                    detail_key="office.error.invalidSpan",
                    retryable=False,
                ),
            ) from exc
        if start_py > end_py:
            raise OfficeContractError(
                "Invalid UTF-16 span order",
                OfficeProblem(
                    code="INVALID_REQUEST",
                    detail_key="office.error.invalidSpan",
                    retryable=False,
                ),
            )
        new_fragment = str(change.get("text") or "")
        after_text = cur_text[:start_py] + new_fragment + cur_text[end_py:]
        change_summaries.append(
            {
                "action": "docx.replace_text",
                "paragraphId": pid,
                "beforeText": cur_text,
                "afterText": after_text,
                "span": span,
                "text": new_fragment,
            }
        )

    op_id = operation_id or f"op_ai_{secrets.token_hex(6)}"
    proposed = service.register_proposal(
        {
            "schemaVersion": 1,
            "type": "office.propose",
            "binding": binding,
            "operationId": op_id,
            "expectedRevision": expected_revision,
            "changes": changes,
        },
        principal_id=principal_id,
        summary=summary,
    )
    return {
        "proposed": proposed,
        "summary": summary,
        "requiresUserConfirmation": True,
        "changesPreview": change_summaries,
    }


def read_authorized_pptx_slides(
    service: OfficeCollaborationService,
    *,
    binding: dict[str, Any],
    principal_id: str,
    slide_numbers: list[int] | None = None,
    max_slides: int = 20,
) -> dict[str, Any]:
    """Read editable shapes and slide summaries from the bound PPTX presentation."""
    doc, session = service._require_active_session(binding, principal_id)
    if session.format != "pptx":
        raise OfficeContractError(
            "pptx_read only applies to active PPTX presentation sessions",
            OfficeProblem(code="UNSUPPORTED", detail_key="office.error.unsupportedFormat", retryable=False),
        )
    if "read" not in session.scopes:
        raise OfficeContractError(
            "Session lacks read scope",
            OfficeProblem(code="NOT_ALLOWED", detail_key="office.error.scopeNotAllowed", retryable=False),
        )
    raw_bytes, _ = service.read_document_bytes(session.document_id, principal_id)
    pres = hydrate_pptx_presentation(raw_bytes)
    all_slides = pres["slides"]

    wanted = {int(n) for n in slide_numbers if isinstance(n, int) and n >= 1} if slide_numbers else None
    selected: list[dict[str, Any]] = []
    cap = max(1, min(50, int(max_slides)))
    for sl in all_slides:
        if wanted is not None and sl["index"] not in wanted:
            continue
        selected.append(
            {
                "slideId": sl["slideId"],
                "index": sl["index"],
                "title": sl["title"],
                "notes": sl.get("notes", ""),
                "shapes": [
                    {
                        "shapeId": sh["shapeId"],
                        "name": sh["name"],
                        "kind": sh["kind"],
                        "placeholderType": sh.get("placeholderType", "other"),
                        "text": sh.get("text", ""),
                        "textDigest": sh.get("textDigest", ""),
                        "editable": bool(sh.get("editable")),
                        "protected": bool(sh.get("protected")),
                    }
                    for sh in sl["shapes"]
                ],
            }
        )
        if len(selected) >= cap:
            break

    return {
        "revision": session.revision,
        "fileVersion": session.file_version,
        "slideCount": pres["slideCount"],
        "slides": selected,
    }


def propose_pptx_changes(
    service: OfficeCollaborationService,
    *,
    binding: dict[str, Any],
    principal_id: str,
    expected_revision: int,
    changes: list[dict[str, Any]],
    operation_id: str | None = None,
    summary: str = "",
) -> dict[str, Any]:
    """Validate PPTX shape text changes and register an immutable proposal for live slide preview."""
    _doc, session = service._require_active_session(binding, principal_id)
    if session.format != "pptx":
        raise OfficeContractError(
            "pptx_edit only applies to active PPTX presentation sessions",
            OfficeProblem(code="UNSUPPORTED", detail_key="office.error.unsupportedFormat", retryable=False),
        )
    if "propose" not in session.scopes:
        raise OfficeContractError(
            "Session lacks propose scope",
            OfficeProblem(code="NOT_ALLOWED", detail_key="office.error.scopeNotAllowed", retryable=False),
        )
    if "pptx.set_text" not in session.actions:
        raise OfficeContractError(
            "Presentation is read-only or pptx.set_text action is not enabled",
            OfficeProblem(code="NOT_ALLOWED", detail_key="office.error.actionNotAllowed", retryable=False),
        )

    validate_change_batch_domain(changes)

    raw_bytes, _ = service.read_document_bytes(session.document_id, principal_id)
    pres = hydrate_pptx_presentation(raw_bytes)
    slide_map = {sl["slideId"]: sl for sl in pres["slides"]}

    change_summaries: list[dict[str, Any]] = []
    for ch in changes:
        if ch.get("action") != "pptx.set_text":
            raise OfficeContractError(
                f"Unsupported PPTX action: {ch.get('action')!r}",
                OfficeProblem(code="NOT_ALLOWED", detail_key="office.error.actionNotAllowed", retryable=False),
            )
        shape_ref = ch["shape"]
        slide_id = shape_ref["slideId"]
        shape_id = shape_ref["shapeId"]
        slide = slide_map.get(slide_id)
        if slide is None:
            raise OfficeContractError(
                f"Unknown slideId: {slide_id!r}",
                OfficeProblem(code="INVALID_REQUEST", detail_key="office.error.slideNotFound", retryable=False),
            )
        target_shape = next((sh for sh in slide["shapes"] if sh["shapeId"] == shape_id), None)
        if target_shape is None:
            raise OfficeContractError(
                f"Unknown shapeId {shape_id!r} on {slide_id}",
                OfficeProblem(code="INVALID_REQUEST", detail_key="office.error.shapeNotFound", retryable=False),
            )
        if not target_shape.get("editable") or target_shape.get("protected"):
            raise OfficeContractError(
                f"Shape {shape_id!r} on {slide_id} is protected and cannot be edited",
                OfficeProblem(code="NOT_ALLOWED", detail_key="office.error.protectedShape", retryable=False),
            )
        if shape_ref.get("textDigest") and shape_ref["textDigest"] != target_shape["textDigest"]:
            raise OfficeContractError(
                f"Shape {shape_id!r} textDigest does not match live slide text",
                OfficeProblem(code="STALE_REVISION", detail_key="office.error.staleRevision", retryable=False),
            )
        change_summaries.append(
            {
                "action": "pptx.set_text",
                "slideId": slide_id,
                "slideIndex": slide["index"],
                "shapeId": shape_id,
                "shapeName": target_shape["name"],
                "beforeText": target_shape["text"],
                "afterText": ch["text"],
            }
        )

    op_id = operation_id or f"op_ai_{secrets.token_hex(6)}"
    propose_msg = {
        "schemaVersion": 1,
        "type": "office.propose",
        "binding": binding,
        "operationId": op_id,
        "expectedRevision": expected_revision,
        "changes": changes,
    }
    proposed = service.register_proposal(
        propose_msg,
        principal_id=principal_id,
        summary=summary,
    )
    return {
        "proposed": proposed,
        "summary": summary,
        "requiresUserConfirmation": True,
        "changesPreview": change_summaries,
    }


def verify_applied_proposal(
    service: OfficeCollaborationService,
    *,
    proposal_id: str,
    principal_id: str,
) -> dict[str, Any]:
    """Produce a verifiable single-step status report after an apply step."""
    detail = service.get_proposal(proposal_id, principal_id=principal_id)
    binding = detail["binding"]
    doc = service._documents.get(binding["documentId"])
    return {
        "proposalId": detail["proposalId"],
        "status": detail["status"],
        "proposalDigest": detail["proposalDigest"],
        "expectedRevision": detail["expectedRevision"],
        "fileVersion": doc.file_version if doc else None,
        "changeCount": len(detail["changes"]),
        "canProceedNextStep": detail["status"] == "applied",
    }
