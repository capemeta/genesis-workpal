"""Unit tests for server-side restricted Excel formula parser and dependency guard."""

from __future__ import annotations

import pytest

from jiuwenswarm.genesis_office.contract import OfficeContractError
from jiuwenswarm.genesis_office.formula_guard import (
    CellRect,
    analyze_restricted_formula,
    check_formula_read_authorization,
    col_letters_to_index,
    index_to_col_letters,
    parse_a1_cell,
)


def test_column_and_a1_conversions() -> None:
    """Column letter and A1 coordinate conversions cover boundaries accurately."""
    assert col_letters_to_index("A") == 0
    assert col_letters_to_index("Z") == 25
    assert col_letters_to_index("AA") == 26
    assert col_letters_to_index("XFD") == 16383
    assert index_to_col_letters(0) == "A"
    assert index_to_col_letters(25) == "Z"
    assert index_to_col_letters(26) == "AA"
    assert index_to_col_letters(16383) == "XFD"
    assert parse_a1_cell("$C$4") == (3, 2)
    assert parse_a1_cell("E7") == (6, 4)


def test_hero_growth_rate_formula_and_dependencies() -> None:
    """Hero scenario formula parses cleanly and extracts exact C4/D4 read dependencies."""
    analysis = analyze_restricted_formula('=IF(C4=0,"",(D4-C4)/C4)')
    assert analysis.functions_used == ("IF",)
    assert analysis.referenced_rects == (
        CellRect(3, 4, 2, 3),
        CellRect(3, 4, 3, 4),
        CellRect(3, 4, 2, 3),
        CellRect(3, 4, 2, 3),
    )
    assert analysis.total_dependency_cells == 4

    # Authorized C4:D7 covers C4 and D4
    check_formula_read_authorization(
        analysis,
        "s_east",
        [{"sheetId": "s_east", "rowStart": 3, "rowEnd": 7, "colStart": 2, "colEnd": 4}],
    )


def test_complex_whitelisted_formulas_and_union_authorization() -> None:
    """Whitelisted functions, ranges, escapes, unary ops, and union rects succeed."""
    analysis = analyze_restricted_formula('=IFERROR(ROUND(SUM($C$4:$D$7)/AVERAGE(C4:C7), 2), -0.5 + 10%)')
    assert set(analysis.functions_used) == {"IFERROR", "ROUND", "SUM", "AVERAGE"}
    assert analysis.total_dependency_cells == 12

    # Two adjacent authorized rectangles (C4:C7 and D4:D7) together cover C4:D7.
    adjacent_rects = [
        {"sheetId": "s_east", "rowStart": 3, "rowEnd": 7, "colStart": 2, "colEnd": 3},
        {"sheetId": "s_east", "rowStart": 3, "rowEnd": 7, "colStart": 3, "colEnd": 4},
    ]
    check_formula_read_authorization(analysis, "s_east", adjacent_rects)

    # Escaped quotes inside string literal and comparison operators
    quote_analysis = analyze_restricted_formula('=IF(C4<>0, "ok""val", "none")')
    assert quote_analysis.functions_used == ("IF",)


def test_unauthorized_dependency_blocked_a15() -> None:
    """Acceptance A15: formula reading outside authorized range is rejected with NOT_ALLOWED."""
    analysis = analyze_restricted_formula("=IF(Z99>0, D4, C4)")
    authorized = [{"sheetId": "s_east", "rowStart": 3, "rowEnd": 7, "colStart": 2, "colEnd": 4}]
    with pytest.raises(OfficeContractError) as exc_info:
        check_formula_read_authorization(analysis, "s_east", authorized)
    assert exc_info.value.problem.code == "NOT_ALLOWED"
    assert exc_info.value.problem.detail_key == "office.error.formulaDependencyNotAuthorized"

    # Range partially spilling into unauthorized column E
    spill_analysis = analyze_restricted_formula("=SUM(C4:E7)")
    with pytest.raises(OfficeContractError) as exc_spill:
        check_formula_read_authorization(spill_analysis, "s_east", authorized)
    assert exc_spill.value.problem.code == "NOT_ALLOWED"


@pytest.mark.parametrize(
    ("label", "formula", "expected_code"),
    [
        ("cross_sheet_bang", "=Sheet2!A1+1", "NOT_ALLOWED"),
        ("quoted_cross_sheet", "='Payroll 2026'!B2", "NOT_ALLOWED"),
        ("external_workbook", "=[secret.xlsx]Sheet1!A1", "NOT_ALLOWED"),
        ("dde_pipe", "=cmd|'/C calc'!A0", "NOT_ALLOWED"),
        ("indirect_function", '=INDIRECT("Z99")', "NOT_ALLOWED"),
        ("offset_function", "=OFFSET(C4,0,10)", "NOT_ALLOWED"),
        ("hyperlink_function", '=HYPERLINK("https://evil.example","click")', "NOT_ALLOWED"),
        ("webservice_function", '=WEBSERVICE("https://evil.example")', "NOT_ALLOWED"),
        ("importrange_function", '=IMPORTRANGE("url","A1:B2")', "NOT_ALLOWED"),
        ("volatile_now", "=NOW()", "NOT_ALLOWED"),
        ("named_range", "=SecretBonusRate*C4", "NOT_ALLOWED"),
        ("structured_ref_at", "=@C4", "NOT_ALLOWED"),
        ("error_literal_hash", "=#REF!", "NOT_ALLOWED"),
        ("missing_equals", "SUM(C4:D4)", "INVALID_REQUEST"),
        ("empty_body", "=   ", "INVALID_REQUEST"),
        ("unterminated_string", '=IF(C4=0,"abc,1)', "INVALID_REQUEST"),
        ("bad_arity_if", "=IF(C4=0)", "INVALID_REQUEST"),
        ("bad_arity_abs", "=ABS(C4,D4)", "INVALID_REQUEST"),
        ("dangling_range", "=SUM(C4:)", "INVALID_REQUEST"),
        ("unbalanced_paren", "=(C4+D4", "INVALID_REQUEST"),
        ("excessive_dependency_cells", "=SUM(A1:Z1000)", "LIMIT_EXCEEDED"),
        ("excessive_nesting", "=" + "(" * 40 + "1" + ")" * 40, "LIMIT_EXCEEDED"),
    ],
)
def test_unsafe_or_malformed_formulas_rejected(
    label: str,
    formula: str,
    expected_code: str,
) -> None:
    """Unsafe references, forbidden functions, DoS ranges, and syntax errors are rejected."""
    with pytest.raises(OfficeContractError) as exc_info:
        analyze_restricted_formula(formula)
    assert exc_info.value.problem.code == expected_code, f"Unexpected code for {label}"
