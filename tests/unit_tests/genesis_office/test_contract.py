"""Unit tests for WorkPal Office v1 shared message contract and RFC 8785 digests."""

from __future__ import annotations

import copy
import math
from typing import Any

import pytest

from jiuwenswarm.genesis_office.contract import (
    MAX_BATCH_CELLS,
    MAX_BATCH_OPERATIONS,
    OfficeContractError,
    canonical_json_str,
    compute_content_digest,
    compute_proposal_digest,
    load_message_schema,
    parse_strict_utc_timestamp,
    validate_office_message,
)


def _base_binding() -> dict[str, Any]:
    return {
        "documentId": "doc_A",
        "editSessionId": "ed_C",
        "bindingEpoch": 3,
    }


def test_all_schema_examples_pass() -> None:
    """Every canonical example shipped in office_messages_v1.json must pass."""
    schema = load_message_schema()
    examples = schema["examples"]
    assert len(examples) == 10
    seen_types: list[str] = []
    for example in examples:
        validated = validate_office_message(copy.deepcopy(example))
        seen_types.append(validated["type"])

    assert seen_types == [
        "office.session",
        "office.selection",
        "office.propose",
        "office.proposed",
        "office.apply",
        "office.granted",
        "office.applied",
        "office.save",
        "office.saved",
        "office.failed",
    ]


def test_canonical_json_and_proposal_digest_stability() -> None:
    """RFC 8785 canonicalization is key-order invariant and matches cross-stack digest."""
    a = {"b": 1.0, "a": -0.0, "c": [True, None, "中文\n换行"]}
    b = {"c": [True, None, "中文\n换行"], "a": 0, "b": 1}
    assert canonical_json_str(a) == '{"a":0,"b":1,"c":[true,null,"中文\\n换行"]}'
    assert canonical_json_str(a) == canonical_json_str(b)

    schema = load_message_schema()
    propose = schema["examples"][2]
    digest_1 = compute_proposal_digest(
        propose["binding"],
        propose["expectedRevision"],
        propose["changes"],
    )
    reordered_binding = {
        "bindingEpoch": 3,
        "editSessionId": "ed_C",
        "documentId": "doc_A",
    }
    digest_2 = compute_proposal_digest(
        reordered_binding,
        12,
        copy.deepcopy(propose["changes"]),
    )
    assert digest_1 == digest_2
    assert len(digest_1) == 43
    assert "=" not in digest_1

    content_digest = compute_content_digest(b"workpal-office-v1")
    assert len(content_digest) == 43
    assert "=" not in content_digest


def test_valid_diagnostic_detail_params_and_selections() -> None:
    """Valid detail_params and all four selection variants are accepted."""
    failed = {
        "schemaVersion": 1,
        "type": "office.failed",
        "binding": _base_binding(),
        "operationId": "op_lim",
        "error": {
            "code": "LIMIT_EXCEEDED",
            "detail_key": "office.error.batchCellsExceeded",
            "retryable": False,
            "detail_params": {"limit": 10000, "unit": "cells"},
        },
    }
    assert validate_office_message(failed)["error"]["detail_params"]["limit"] == 10000

    for selection in [
        {
            "kind": "docx.span",
            "span": {
                "partId": "document",
                "paragraphId": "p_1",
                "startUtf16": 0,
                "endUtf16": 12,
                "textDigest": "abc_123",
            },
        },
        {
            "kind": "pptx.shape",
            "shape": {
                "slideId": "slide_1",
                "shapeId": "sp_2",
                "textDigest": "def_456",
            },
        },
        {
            "kind": "pdf.region",
            "page": 2,
            "box": [0.1, 0.2, 0.8, 0.6],
        },
    ]:
        msg = {
            "schemaVersion": 1,
            "type": "office.selection",
            "binding": _base_binding(),
            "revision": 4,
            "selection": selection,
        }
        assert validate_office_message(msg)["selection"]["kind"] == selection["kind"]


def test_schema_version_upgrade_required() -> None:
    """Unknown schemaVersion returns UPGRADE_REQUIRED."""
    schema = load_message_schema()
    msg = copy.deepcopy(schema["examples"][0])
    msg["schemaVersion"] = 2
    with pytest.raises(OfficeContractError) as exc_info:
        validate_office_message(msg)
    assert exc_info.value.problem.code == "UPGRADE_REQUIRED"


@pytest.mark.parametrize(
    ("label", "payload", "expected_code"),
    [
        (
            "non_object",
            ["not", "an", "object"],
            "INVALID_REQUEST",
        ),
        (
            "unknown_type",
            {"schemaVersion": 1, "type": "office.unknown", "binding": _base_binding()},
            "INVALID_REQUEST",
        ),
        (
            "extra_top_level_field",
            {
                "schemaVersion": 1,
                "type": "office.applied",
                "binding": _base_binding(),
                "operationId": "op_1",
                "revision": 13,
                "undoable": True,
                "unexpected": "x",
            },
            "INVALID_REQUEST",
        ),
        (
            "trailing_newline_in_id",
            {
                "schemaVersion": 1,
                "type": "office.applied",
                "binding": {
                    "documentId": "doc_A\n",
                    "editSessionId": "ed_C",
                    "bindingEpoch": 3,
                },
                "operationId": "op_1",
                "revision": 13,
                "undoable": True,
            },
            "INVALID_REQUEST",
        ),
        (
            "zero_binding_epoch",
            {
                "schemaVersion": 1,
                "type": "office.applied",
                "binding": {
                    "documentId": "doc_A",
                    "editSessionId": "ed_C",
                    "bindingEpoch": 0,
                },
                "operationId": "op_1",
                "revision": 13,
                "undoable": True,
            },
            "INVALID_REQUEST",
        ),
        (
            "saved_revision_exceeds_revision",
            {
                "schemaVersion": 1,
                "type": "office.session",
                "binding": _base_binding(),
                "format": "xlsx",
                "revision": 5,
                "fileVersion": "v2",
                "scopes": ["read"],
                "actions": [],
                "savedRevision": 6,
            },
            "INVALID_REQUEST",
        ),
        (
            "pdf_with_write_scope",
            {
                "schemaVersion": 1,
                "type": "office.session",
                "binding": _base_binding(),
                "format": "pdf",
                "revision": 1,
                "fileVersion": "v1",
                "scopes": ["read", "apply"],
                "actions": [],
                "savedRevision": 1,
            },
            "INVALID_REQUEST",
        ),
        (
            "pdf_with_action",
            {
                "schemaVersion": 1,
                "type": "office.session",
                "binding": _base_binding(),
                "format": "pdf",
                "revision": 1,
                "fileVersion": "v1",
                "scopes": ["read"],
                "actions": ["xlsx.set_values"],
                "savedRevision": 1,
            },
            "INVALID_REQUEST",
        ),
        (
            "xlsx_with_docx_action",
            {
                "schemaVersion": 1,
                "type": "office.session",
                "binding": _base_binding(),
                "format": "xlsx",
                "revision": 1,
                "fileVersion": "v1",
                "scopes": ["read"],
                "actions": ["docx.replace_text"],
                "savedRevision": 1,
            },
            "INVALID_REQUEST",
        ),
        (
            "duplicate_scopes",
            {
                "schemaVersion": 1,
                "type": "office.session",
                "binding": _base_binding(),
                "format": "xlsx",
                "revision": 1,
                "fileVersion": "v1",
                "scopes": ["read", "read"],
                "actions": [],
                "savedRevision": 1,
            },
            "INVALID_REQUEST",
        ),
        (
            "mixed_format_change_batch",
            {
                "schemaVersion": 1,
                "type": "office.propose",
                "binding": _base_binding(),
                "operationId": "op_mix",
                "expectedRevision": 12,
                "changes": [
                    {
                        "action": "xlsx.set_formula",
                        "range": {
                            "sheetId": "s_1",
                            "rowStart": 0,
                            "rowEnd": 1,
                            "colStart": 0,
                            "colEnd": 1,
                        },
                        "formula": "=1+1",
                    },
                    {
                        "action": "docx.replace_text",
                        "span": {
                            "partId": "doc",
                            "paragraphId": "p1",
                            "startUtf16": 0,
                            "endUtf16": 3,
                            "textDigest": "d1",
                        },
                        "text": "abc",
                    },
                ],
            },
            "INVALID_REQUEST",
        ),
        (
            "empty_change_batch",
            {
                "schemaVersion": 1,
                "type": "office.propose",
                "binding": _base_binding(),
                "operationId": "op_empty",
                "expectedRevision": 12,
                "changes": [],
            },
            "INVALID_REQUEST",
        ),
        (
            "inverted_rect",
            {
                "schemaVersion": 1,
                "type": "office.selection",
                "binding": _base_binding(),
                "revision": 12,
                "selection": {
                    "kind": "xlsx.range",
                    "range": {
                        "sheetId": "s_east",
                        "rowStart": 4,
                        "rowEnd": 4,
                        "colStart": 0,
                        "colEnd": 1,
                    },
                },
            },
            "INVALID_REQUEST",
        ),
        (
            "inverted_docx_span",
            {
                "schemaVersion": 1,
                "type": "office.selection",
                "binding": _base_binding(),
                "revision": 12,
                "selection": {
                    "kind": "docx.span",
                    "span": {
                        "partId": "doc",
                        "paragraphId": "p1",
                        "startUtf16": 5,
                        "endUtf16": 2,
                        "textDigest": "dig",
                    },
                },
            },
            "INVALID_REQUEST",
        ),
        (
            "inverted_pdf_box",
            {
                "schemaVersion": 1,
                "type": "office.selection",
                "binding": _base_binding(),
                "revision": 12,
                "selection": {
                    "kind": "pdf.region",
                    "page": 1,
                    "box": [0.7, 0.2, 0.4, 0.8],
                },
            },
            "INVALID_REQUEST",
        ),
        (
            "multi_cell_set_formula",
            {
                "schemaVersion": 1,
                "type": "office.propose",
                "binding": _base_binding(),
                "operationId": "op_f",
                "expectedRevision": 12,
                "changes": [
                    {
                        "action": "xlsx.set_formula",
                        "range": {
                            "sheetId": "s_east",
                            "rowStart": 3,
                            "rowEnd": 5,
                            "colStart": 4,
                            "colEnd": 5,
                        },
                        "formula": "=C4+D4",
                    }
                ],
            },
            "INVALID_REQUEST",
        ),
        (
            "formula_without_equals",
            {
                "schemaVersion": 1,
                "type": "office.propose",
                "binding": _base_binding(),
                "operationId": "op_f2",
                "expectedRevision": 12,
                "changes": [
                    {
                        "action": "xlsx.set_formula",
                        "range": {
                            "sheetId": "s_east",
                            "rowStart": 3,
                            "rowEnd": 4,
                            "colStart": 4,
                            "colEnd": 5,
                        },
                        "formula": "SUM(C4:D4)",
                    }
                ],
            },
            "INVALID_REQUEST",
        ),
        (
            "formula_with_newline",
            {
                "schemaVersion": 1,
                "type": "office.propose",
                "binding": _base_binding(),
                "operationId": "op_f3",
                "expectedRevision": 12,
                "changes": [
                    {
                        "action": "xlsx.set_formula",
                        "range": {
                            "sheetId": "s_east",
                            "rowStart": 3,
                            "rowEnd": 4,
                            "colStart": 4,
                            "colEnd": 5,
                        },
                        "formula": "=1+1\n",
                    }
                ],
            },
            "INVALID_REQUEST",
        ),
        (
            "matrix_shape_mismatch",
            {
                "schemaVersion": 1,
                "type": "office.propose",
                "binding": _base_binding(),
                "operationId": "op_m",
                "expectedRevision": 12,
                "changes": [
                    {
                        "action": "xlsx.set_values",
                        "range": {
                            "sheetId": "s_east",
                            "rowStart": 0,
                            "rowEnd": 2,
                            "colStart": 0,
                            "colEnd": 2,
                        },
                        "values": [[1, 2]],
                    }
                ],
            },
            "INVALID_REQUEST",
        ),
        (
            "non_existent_calendar_date_feb_30",
            {
                "schemaVersion": 1,
                "type": "office.proposed",
                "binding": _base_binding(),
                "operationId": "op_p",
                "expectedRevision": 12,
                "proposalId": "pr_1",
                "proposalDigest": "dig_1",
                "expiresAt": "2026-02-30T03:10:00Z",
            },
            "INVALID_REQUEST",
        ),
        (
            "non_utc_offset_timestamp",
            {
                "schemaVersion": 1,
                "type": "office.proposed",
                "binding": _base_binding(),
                "operationId": "op_p",
                "expectedRevision": 12,
                "proposalId": "pr_1",
                "proposalDigest": "dig_1",
                "expiresAt": "2026-12-13T11:10:00+08:00",
            },
            "INVALID_REQUEST",
        ),
        (
            "short_ticket_in_granted",
            {
                "schemaVersion": 1,
                "type": "office.granted",
                "binding": _base_binding(),
                "operationId": "op_a",
                "expectedRevision": 12,
                "proposalId": "pr_1",
                "proposalDigest": "dig_1",
                "associationId": "chat_1",
                "changes": [
                    {
                        "action": "xlsx.set_formula",
                        "range": {
                            "sheetId": "s_east",
                            "rowStart": 3,
                            "rowEnd": 4,
                            "colStart": 4,
                            "colEnd": 5,
                        },
                        "formula": "=C4+1",
                    }
                ],
                "ticket": "too_short_ticket",
                "executeBefore": "2026-12-13T03:01:15Z",
            },
            "INVALID_REQUEST",
        ),
        (
            "empty_detail_params",
            {
                "schemaVersion": 1,
                "type": "office.failed",
                "binding": _base_binding(),
                "operationId": "op_e",
                "error": {
                    "code": "LIMIT_EXCEEDED",
                    "detail_key": "office.error.limit",
                    "retryable": False,
                    "detail_params": {},
                },
            },
            "INVALID_REQUEST",
        ),
        (
            "leaking_path_in_detail_params",
            {
                "schemaVersion": 1,
                "type": "office.failed",
                "binding": _base_binding(),
                "operationId": "op_e",
                "error": {
                    "code": "INVALID_REQUEST",
                    "detail_key": "office.error.bad",
                    "retryable": False,
                    "detail_params": {"path": "/secret/report.xlsx"},
                },
            },
            "INVALID_REQUEST",
        ),
        (
            "bad_detail_key_prefix",
            {
                "schemaVersion": 1,
                "type": "office.failed",
                "binding": _base_binding(),
                "operationId": "op_e",
                "error": {
                    "code": "INVALID_REQUEST",
                    "detail_key": "common.error.bad",
                    "retryable": False,
                },
            },
            "INVALID_REQUEST",
        ),
        (
            "nan_cell_value",
            {
                "schemaVersion": 1,
                "type": "office.propose",
                "binding": _base_binding(),
                "operationId": "op_nan",
                "expectedRevision": 1,
                "changes": [
                    {
                        "action": "xlsx.set_values",
                        "range": {
                            "sheetId": "s1",
                            "rowStart": 0,
                            "rowEnd": 1,
                            "colStart": 0,
                            "colEnd": 1,
                        },
                        "values": [[math.nan]],
                    }
                ],
            },
            "INVALID_REQUEST",
        ),
    ],
)
def test_invalid_messages_rejected(
    label: str,
    payload: Any,
    expected_code: str,
) -> None:
    """All malformed, boundary-violating, or unsafe messages are rejected."""
    with pytest.raises(OfficeContractError) as exc_info:
        validate_office_message(payload)
    assert exc_info.value.problem.code == expected_code, f"Unexpected code for {label}"


def test_batch_limits_return_limit_exceeded_with_diagnostic_params() -> None:
    """Batch operation count (>100), cell count (>10,000), and size (>1 MiB) limits."""
    too_many_ops = {
        "schemaVersion": 1,
        "type": "office.propose",
        "binding": _base_binding(),
        "operationId": "op_many",
        "expectedRevision": 1,
        "changes": [
            {
                "action": "xlsx.set_formula",
                "range": {
                    "sheetId": "s1",
                    "rowStart": idx,
                    "rowEnd": idx + 1,
                    "colStart": 0,
                    "colEnd": 1,
                },
                "formula": "=1+1",
            }
            for idx in range(MAX_BATCH_OPERATIONS + 1)
        ],
    }
    with pytest.raises(OfficeContractError) as exc_ops:
        validate_office_message(too_many_ops)
    assert exc_ops.value.problem.code == "LIMIT_EXCEEDED"
    assert exc_ops.value.problem.detail_params == {
        "limit": MAX_BATCH_OPERATIONS,
        "unit": "operations",
    }

    too_many_cells = {
        "schemaVersion": 1,
        "type": "office.propose",
        "binding": _base_binding(),
        "operationId": "op_cells",
        "expectedRevision": 1,
        "changes": [
            {
                "action": "xlsx.set_values",
                "range": {
                    "sheetId": "s1",
                    "rowStart": 0,
                    "rowEnd": 101,
                    "colStart": 0,
                    "colEnd": 100,
                },
                "values": [[1] * 100 for _ in range(101)],
            }
        ],
    }
    with pytest.raises(OfficeContractError) as exc_cells:
        validate_office_message(too_many_cells)
    assert exc_cells.value.problem.code == "LIMIT_EXCEEDED"
    assert exc_cells.value.problem.detail_params == {
        "limit": MAX_BATCH_CELLS,
        "unit": "cells",
    }

    # Payload exceeding 1 MiB using 40 large cell strings (~1.12 MiB).
    huge_text = "x" * 28_000
    too_large_bytes = {
        "schemaVersion": 1,
        "type": "office.propose",
        "binding": _base_binding(),
        "operationId": "op_bytes",
        "expectedRevision": 1,
        "changes": [
            {
                "action": "xlsx.set_values",
                "range": {
                    "sheetId": "s1",
                    "rowStart": 0,
                    "rowEnd": 40,
                    "colStart": 0,
                    "colEnd": 1,
                },
                "values": [[huge_text] for _ in range(40)],
            }
        ],
    }
    with pytest.raises(OfficeContractError) as exc_bytes:
        validate_office_message(too_large_bytes)
    assert exc_bytes.value.problem.code == "LIMIT_EXCEEDED"
    assert exc_bytes.value.problem.detail_params["unit"] == "bytes"


def test_parse_strict_utc_timestamp_leap_year_and_invalid() -> None:
    """Strict UTC timestamp parser handles leap day and rejects invalid dates."""
    dt = parse_strict_utc_timestamp("2024-02-29T23:59:59.123456789Z")
    assert dt.year == 2024 and dt.month == 2 and dt.day == 29
    with pytest.raises(ValueError):
        parse_strict_utc_timestamp("2026-02-29T00:00:00Z")
