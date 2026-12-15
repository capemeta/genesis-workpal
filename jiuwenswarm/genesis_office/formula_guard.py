"""Server-side restricted Excel formula grammar parser and read-dependency guard.

This module intentionally implements a real tokenizer and recursive-descent parser
rather than keyword filtering. It enforces a strict pure-function allowlist, blocks
cross-sheet references, external workbooks, DDE/volatile/network functions, and
extracts exact cell/range read dependencies so the server can reject formulas that
attempt to infer unauthorized cells.
"""

from __future__ import annotations

from dataclasses import dataclass
import re

from jiuwenswarm.genesis_office.contract import OfficeContractError, OfficeProblem

MAX_FORMULA_LENGTH = 8192
MAX_AST_DEPTH = 32
MAX_DEPENDENCY_CELLS = 10_000
MAX_EXCEL_ROW = 1_048_576
MAX_EXCEL_COL = 16_384

# Pure, deterministic, non-volatile, non-network Excel functions permitted in v1.
# Maps uppercase function name -> (min_args, max_args or None for variadic).
ALLOWED_FUNCTIONS: dict[str, tuple[int, int | None]] = {
    "IF": (2, 3),
    "IFERROR": (2, 2),
    "AND": (1, 255),
    "OR": (1, 255),
    "NOT": (1, 1),
    "SUM": (1, 255),
    "AVERAGE": (1, 255),
    "MIN": (1, 255),
    "MAX": (1, 255),
    "COUNT": (1, 255),
    "COUNTA": (1, 255),
    "ROUND": (2, 2),
    "ROUNDUP": (2, 2),
    "ROUNDDOWN": (2, 2),
    "ABS": (1, 1),
    "INT": (1, 1),
    "MOD": (2, 2),
    "POWER": (2, 2),
    "SQRT": (1, 1),
    "PRODUCT": (1, 255),
    "SUMIF": (2, 3),
    "COUNTIF": (2, 2),
    "LEN": (1, 1),
    "LEFT": (1, 2),
    "RIGHT": (1, 2),
    "MID": (3, 3),
    "TRIM": (1, 1),
    "CONCAT": (1, 255),
    "TEXT": (2, 2),
}

_CELL_REF_RE = re.compile(r"\A\$?([A-Za-z]{1,3})\$?([1-9][0-9]{0,6})\Z")
_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_.]*")
_NUMBER_RE = re.compile(r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


@dataclass(frozen=True)
class CellRect:
    """Zero-based half-open cell rectangle matching schema Rect semantics."""

    row_start: int
    row_end: int
    col_start: int
    col_end: int

    @property
    def cell_count(self) -> int:
        return (self.row_end - self.row_start) * (self.col_end - self.col_start)


@dataclass(frozen=True)
class FormulaAnalysis:
    """Result of parsing and inspecting a restricted Excel formula."""

    formula: str
    functions_used: tuple[str, ...]
    referenced_rects: tuple[CellRect, ...]
    total_dependency_cells: int


@dataclass(frozen=True)
class _Token:
    kind: str
    value: str
    position: int


def col_letters_to_index(letters: str) -> int:
    """Convert Excel column letters (e.g. 'A', 'Z', 'AA', 'XFD') to 0-based index."""
    result = 0
    for ch in letters.upper():
        result = result * 26 + (ord(ch) - ord("A") + 1)
    idx = result - 1
    if idx < 0 or idx >= MAX_EXCEL_COL:
        raise ValueError(f"Column out of Excel range: {letters!r}")
    return idx


def index_to_col_letters(col_index: int) -> str:
    """Convert 0-based column index to Excel column letters."""
    if col_index < 0 or col_index >= MAX_EXCEL_COL:
        raise ValueError(f"Column index out of range: {col_index}")
    n = col_index + 1
    chars: list[str] = []
    while n > 0:
        n, rem = divmod(n - 1, 26)
        chars.append(chr(ord("A") + rem))
    return "".join(reversed(chars))


def parse_a1_cell(ref: str) -> tuple[int, int]:
    """Parse an A1-style cell reference (e.g. '$C$4') into 0-based (row, col)."""
    match = _CELL_REF_RE.fullmatch(ref)
    if match is None:
        raise ValueError(f"Not a valid A1 cell reference: {ref!r}")
    col_letters = match.group(1)
    row_one_based = int(match.group(2))
    if row_one_based < 1 or row_one_based > MAX_EXCEL_ROW:
        raise ValueError(f"Row out of Excel range: {ref!r}")
    col_index = col_letters_to_index(col_letters)
    return (row_one_based - 1, col_index)


def _reject_formula(message: str, code: str, detail_key: str) -> OfficeContractError:
    return OfficeContractError(
        message,
        OfficeProblem(code=code, detail_key=detail_key, retryable=False),
    )


def _tokenize(expression: str) -> list[_Token]:
    """Tokenize an Excel formula body (after the leading '=')."""
    tokens: list[_Token] = []
    pos = 0
    length = len(expression)

    while pos < length:
        ch = expression[pos]

        if ch in (" ", "\t"):
            pos += 1
            continue

        if ord(ch) < 0x20:
            raise _reject_formula(
                "Control characters are forbidden in formulas",
                "INVALID_REQUEST",
                "office.error.invalidFormulaSyntax",
            )

        # Explicitly block external workbook links, cross-sheet refs, DDE, structured refs.
        if ch in ("[", "]", "!", "'", "|", "@", "{", "}", "#"):
            raise _reject_formula(
                f"Forbidden reference or operator character in formula: {ch!r}",
                "NOT_ALLOWED",
                "office.error.formulaReferenceNotAllowed",
            )

        # String literal "..." with "" escape
        if ch == '"':
            start = pos
            pos += 1
            buf: list[str] = []
            closed = False
            while pos < length:
                cur = expression[pos]
                if cur == '"':
                    if pos + 1 < length and expression[pos + 1] == '"':
                        buf.append('"')
                        pos += 2
                        continue
                    pos += 1
                    closed = True
                    break
                if ord(cur) < 0x20:
                    raise _reject_formula(
                        "Control characters are forbidden inside formula strings",
                        "INVALID_REQUEST",
                        "office.error.invalidFormulaSyntax",
                    )
                buf.append(cur)
                pos += 1
            if not closed:
                raise _reject_formula(
                    "Unterminated string literal in formula",
                    "INVALID_REQUEST",
                    "office.error.invalidFormulaSyntax",
                )
            tokens.append(_Token("STRING", "".join(buf), start))
            continue

        # Two-character comparison operators
        two = expression[pos : pos + 2]
        if two in ("<>", "<=", ">="):
            tokens.append(_Token("CMP", two, pos))
            pos += 2
            continue

        # Single-character operators and punctuation
        if ch in ("=", "<", ">"):
            tokens.append(_Token("CMP", ch, pos))
            pos += 1
            continue
        if ch in ("+", "-", "*", "/", "^", "&", "%", "(", ")", ",", ":"):
            tokens.append(_Token(ch, ch, pos))
            pos += 1
            continue

        # Number literal
        if ch.isdigit() or ch == ".":
            num_match = _NUMBER_RE.match(expression, pos)
            if num_match is None:
                raise _reject_formula(
                    f"Malformed number at position {pos}",
                    "INVALID_REQUEST",
                    "office.error.invalidFormulaSyntax",
                )
            tokens.append(_Token("NUMBER", num_match.group(0), pos))
            pos = num_match.end()
            continue

        # Cell reference starting with '$' (e.g. $C4, $C$4)
        if ch == "$":
            start = pos
            end = pos + 1
            while end < length and (expression[end].isalnum() or expression[end] == "$"):
                end += 1
            raw = expression[start:end]
            if _CELL_REF_RE.fullmatch(raw) is None:
                raise _reject_formula(
                    f"Invalid absolute cell reference: {raw!r}",
                    "INVALID_REQUEST",
                    "office.error.invalidFormulaSyntax",
                )
            tokens.append(_Token("CELL", raw, start))
            pos = end
            continue

        # Identifier: function name, boolean literal, or A1/A$1 cell reference
        if ch.isalpha() or ch == "_":
            start = pos
            # Check for A$1 style cell reference first
            end = pos
            while end < length and (expression[end].isalnum() or expression[end] in ("$", "_", ".")):
                end += 1
            raw = expression[start:end]
            upper = raw.upper()

            # Peek ahead past whitespace to see if this is a function call
            peek = end
            while peek < length and expression[peek] in (" ", "\t"):
                peek += 1
            if peek < length and expression[peek] == "(":
                if _IDENT_RE.fullmatch(raw) is None:
                    raise _reject_formula(
                        f"Invalid function identifier: {raw!r}",
                        "INVALID_REQUEST",
                        "office.error.invalidFormulaSyntax",
                    )
                tokens.append(_Token("FUNC", upper, start))
                pos = end
                continue

            if upper in ("TRUE", "FALSE"):
                tokens.append(_Token("BOOL", upper, start))
                pos = end
                continue

            if _CELL_REF_RE.fullmatch(raw) is not None:
                tokens.append(_Token("CELL", raw, start))
                pos = end
                continue

            raise _reject_formula(
                f"Unknown identifier or named reference not allowed: {raw!r}",
                "NOT_ALLOWED",
                "office.error.formulaReferenceNotAllowed",
            )

        raise _reject_formula(
            f"Unexpected character in formula at position {pos}: {ch!r}",
            "INVALID_REQUEST",
            "office.error.invalidFormulaSyntax",
        )

    tokens.append(_Token("EOF", "", length))
    return tokens


class _RestrictedFormulaParser:
    """Recursive-descent parser for restricted Excel formulas."""

    def __init__(self, tokens: list[_Token]) -> None:
        self._tokens = tokens
        self._pos = 0
        self._depth = 0
        self.functions_used: list[str] = []
        self.referenced_rects: list[CellRect] = []
        self.total_dependency_cells = 0

    def _current(self) -> _Token:
        return self._tokens[self._pos]

    def _advance(self) -> _Token:
        token = self._tokens[self._pos]
        if self._pos < len(self._tokens) - 1:
            self._pos += 1
        return token

    def _enter(self) -> None:
        self._depth += 1
        if self._depth > MAX_AST_DEPTH:
            raise _reject_formula(
                f"Formula nesting exceeds maximum depth ({MAX_AST_DEPTH})",
                "LIMIT_EXCEEDED",
                "office.error.formulaTooComplex",
            )

    def _exit(self) -> None:
        self._depth -= 1

    def _record_rect(self, rect: CellRect) -> None:
        self.referenced_rects.append(rect)
        self.total_dependency_cells += rect.cell_count
        if self.total_dependency_cells > MAX_DEPENDENCY_CELLS:
            raise OfficeContractError(
                f"Formula references exceed maximum allowed dependency cells ({MAX_DEPENDENCY_CELLS})",
                OfficeProblem(
                    code="LIMIT_EXCEEDED",
                    detail_key="office.error.formulaDependenciesExceeded",
                    retryable=False,
                    detail_params={"limit": MAX_DEPENDENCY_CELLS, "unit": "cells"},
                ),
            )

    def parse(self) -> None:
        self._parse_comparison()
        if self._current().kind != "EOF":
            raise _reject_formula(
                f"Unexpected trailing token in formula: {self._current().value!r}",
                "INVALID_REQUEST",
                "office.error.invalidFormulaSyntax",
            )

    def _parse_comparison(self) -> None:
        self._parse_concat()
        while self._current().kind == "CMP":
            self._advance()
            self._parse_concat()

    def _parse_concat(self) -> None:
        self._parse_additive()
        while self._current().kind == "&":
            self._advance()
            self._parse_additive()

    def _parse_additive(self) -> None:
        self._parse_multiplicative()
        while self._current().kind in ("+", "-"):
            self._advance()
            self._parse_multiplicative()

    def _parse_multiplicative(self) -> None:
        self._parse_power()
        while self._current().kind in ("*", "/"):
            self._advance()
            self._parse_power()

    def _parse_power(self) -> None:
        self._parse_unary()
        while self._current().kind == "^":
            self._advance()
            self._parse_unary()

    def _parse_unary(self) -> None:
        if self._current().kind in ("+", "-"):
            self._enter()
            try:
                self._advance()
                self._parse_unary()
            finally:
                self._exit()
            return
        self._parse_postfix()

    def _parse_postfix(self) -> None:
        self._parse_primary()
        while self._current().kind == "%":
            self._advance()

    def _parse_primary(self) -> None:
        token = self._current()
        if token.kind in ("NUMBER", "STRING", "BOOL"):
            self._advance()
            return

        if token.kind == "CELL":
            first_ref = self._advance().value
            try:
                r1, c1 = parse_a1_cell(first_ref)
            except ValueError as exc:
                raise _reject_formula(
                    str(exc),
                    "INVALID_REQUEST",
                    "office.error.invalidFormulaSyntax",
                ) from exc

            if self._current().kind == ":":
                self._advance()
                if self._current().kind != "CELL":
                    raise _reject_formula(
                        "Range operator ':' must be followed by a cell reference",
                        "INVALID_REQUEST",
                        "office.error.invalidFormulaSyntax",
                    )
                second_ref = self._advance().value
                try:
                    r2, c2 = parse_a1_cell(second_ref)
                except ValueError as exc:
                    raise _reject_formula(
                        str(exc),
                        "INVALID_REQUEST",
                        "office.error.invalidFormulaSyntax",
                    ) from exc
                rect = CellRect(
                    row_start=min(r1, r2),
                    row_end=max(r1, r2) + 1,
                    col_start=min(c1, c2),
                    col_end=max(c1, c2) + 1,
                )
            else:
                rect = CellRect(
                    row_start=r1,
                    row_end=r1 + 1,
                    col_start=c1,
                    col_end=c1 + 1,
                )
            self._record_rect(rect)
            return

        if token.kind == "FUNC":
            func_name = self._advance().value
            if func_name not in ALLOWED_FUNCTIONS:
                raise _reject_formula(
                    f"Formula function {func_name!r} is not allowed",
                    "NOT_ALLOWED",
                    "office.error.formulaFunctionNotAllowed",
                )
            if self._current().kind != "(":
                raise _reject_formula(
                    f"Expected '(' after function {func_name!r}",
                    "INVALID_REQUEST",
                    "office.error.invalidFormulaSyntax",
                )
            self._enter()
            try:
                self._advance()  # consume '('
                arg_count = 0
                if self._current().kind != ")":
                    while True:
                        self._parse_comparison()
                        arg_count += 1
                        if self._current().kind == ",":
                            self._advance()
                            continue
                        break
                if self._current().kind != ")":
                    raise _reject_formula(
                        f"Expected ')' to close function {func_name!r}",
                        "INVALID_REQUEST",
                        "office.error.invalidFormulaSyntax",
                    )
                self._advance()  # consume ')'
            finally:
                self._exit()

            min_args, max_args = ALLOWED_FUNCTIONS[func_name]
            if arg_count < min_args or (max_args is not None and arg_count > max_args):
                raise _reject_formula(
                    f"Function {func_name!r} received {arg_count} arguments",
                    "INVALID_REQUEST",
                    "office.error.invalidFormulaArity",
                )
            self.functions_used.append(func_name)
            return

        if token.kind == "(":
            self._enter()
            try:
                self._advance()
                self._parse_comparison()
                if self._current().kind != ")":
                    raise _reject_formula(
                        "Missing closing parenthesis ')' in formula",
                        "INVALID_REQUEST",
                        "office.error.invalidFormulaSyntax",
                    )
                self._advance()
            finally:
                self._exit()
            return

        raise _reject_formula(
            f"Unexpected token in formula: {token.value or token.kind!r}",
            "INVALID_REQUEST",
            "office.error.invalidFormulaSyntax",
        )


def analyze_restricted_formula(formula: str) -> FormulaAnalysis:
    """Parse and validate a restricted Excel formula and extract read dependencies.

    Args:
        formula: Formula string starting with '='.

    Returns:
        FormulaAnalysis containing used functions and referenced cell rectangles.

    Raises:
        OfficeContractError: When syntax, function allowlist, reference rules, or
            dependency limits are violated.
    """
    if not isinstance(formula, str) or not formula.startswith("="):
        raise _reject_formula(
            "Formula must be a string starting with '='",
            "INVALID_REQUEST",
            "office.error.invalidFormulaSyntax",
        )
    if len(formula) > MAX_FORMULA_LENGTH:
        raise _reject_formula(
            f"Formula exceeds maximum length ({MAX_FORMULA_LENGTH})",
            "INVALID_REQUEST",
            "office.error.invalidFormulaSyntax",
        )
    body = formula[1:]
    if not body.strip():
        raise _reject_formula(
            "Formula body cannot be empty",
            "INVALID_REQUEST",
            "office.error.invalidFormulaSyntax",
        )

    tokens = _tokenize(body)
    parser = _RestrictedFormulaParser(tokens)
    parser.parse()
    return FormulaAnalysis(
        formula=formula,
        functions_used=tuple(dict.fromkeys(parser.functions_used)),
        referenced_rects=tuple(parser.referenced_rects),
        total_dependency_cells=parser.total_dependency_cells,
    )


def _is_rect_covered_by_union(target: CellRect, allowed: list[CellRect]) -> bool:
    """Exact 2D rectangle union coverage check via coordinate compression."""
    relevant = [
        CellRect(
            row_start=max(target.row_start, rect.row_start),
            row_end=min(target.row_end, rect.row_end),
            col_start=max(target.col_start, rect.col_start),
            col_end=min(target.col_end, rect.col_end),
        )
        for rect in allowed
        if rect.row_start < target.row_end
        and rect.row_end > target.row_start
        and rect.col_start < target.col_end
        and rect.col_end > target.col_start
    ]
    if not relevant:
        return False

    row_splits = sorted(
        {target.row_start, target.row_end}
        | {r.row_start for r in relevant}
        | {r.row_end for r in relevant}
    )
    col_splits = sorted(
        {target.col_start, target.col_end}
        | {r.col_start for r in relevant}
        | {r.col_end for r in relevant}
    )

    for r_idx in range(len(row_splits) - 1):
        rs = row_splits[r_idx]
        re_ = row_splits[r_idx + 1]
        for c_idx in range(len(col_splits) - 1):
            cs = col_splits[c_idx]
            ce = col_splits[c_idx + 1]
            covered = any(
                rect.row_start <= rs
                and rect.row_end >= re_
                and rect.col_start <= cs
                and rect.col_end >= ce
                for rect in relevant
            )
            if not covered:
                return False
    return True


def is_rect_within_authorized(
    sheet_id: str,
    target: CellRect,
    authorized_ranges: list[dict[str, int | str]],
) -> bool:
    """Check whether a target rectangle on sheet_id is covered by authorized ranges."""
    same_sheet = [
        CellRect(
            row_start=int(item["rowStart"]),
            row_end=int(item["rowEnd"]),
            col_start=int(item["colStart"]),
            col_end=int(item["colEnd"]),
        )
        for item in authorized_ranges
        if item.get("sheetId") == sheet_id
    ]
    return _is_rect_covered_by_union(target, same_sheet)


def check_formula_read_authorization(
    analysis: FormulaAnalysis,
    sheet_id: str,
    authorized_read_ranges: list[dict[str, int | str]],
) -> None:
    """Verify every cell read by a formula falls inside authorized read ranges.

    Raises:
        OfficeContractError: With code NOT_ALLOWED if any dependency is unauthorized.
    """
    for dep_rect in analysis.referenced_rects:
        if not is_rect_within_authorized(sheet_id, dep_rect, authorized_read_ranges):
            raise _reject_formula(
                "Formula reads cells outside the authorized read range",
                "NOT_ALLOWED",
                "office.error.formulaDependencyNotAuthorized",
            )
