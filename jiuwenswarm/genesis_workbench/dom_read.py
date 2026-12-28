"""Finite, turn-local DOM reads. These plans cannot issue snapshot receipts."""

import re
from typing import Annotated, Any, Literal

from pydantic import Field, model_validator

from .datasets import sensitive_field
from .flow_contract import valid_next_target
from .verification import StrictModel

Label = Annotated[str, Field(max_length=120, pattern=r"^[^\x00-\x1f]+$")]


class Anchor(StrictModel):
    by: Literal["id", "test_id"]
    value: Label


class RelativeMatch(StrictModel):
    by: Literal["class", "itemprop", "data_field", "test_id", "tag", "role"]
    value: Label

    @model_validator(mode="after")
    def check_token(self) -> "RelativeMatch":
        if self.value.strip() != self.value or self.by == "class" and any(c.isspace() for c in self.value):
            raise ValueError("Expected one exact token")
        return self


class RecordField(RelativeMatch):
    name: Label
    cardinality: Literal["one", "optional", "many"]


class RecordLayout(StrictModel):
    region: Anchor
    row: RelativeMatch | None = None
    samples: list[Anchor] | None = Field(default=None, min_length=2, max_length=2)
    exclude: list[Anchor] | None = Field(default=None, max_length=8)
    fields: list[RecordField] = Field(min_length=1, max_length=40)

    @model_validator(mode="after")
    def check_layout(self) -> "RecordLayout":
        if bool(self.row) == bool(self.samples):
            raise ValueError("Specify two examples or an explicit row")
        refs = [self.region, *(self.samples or []), *(self.exclude or [])]
        if len(set(refs)) != len(refs) or any(ref.value.strip() != ref.value for ref in refs):
            raise ValueError("Ambiguous examples")
        names = {field.name for field in self.fields}
        if (len(names) != len(self.fields) or len({(f.by, f.value) for f in self.fields}) != len(names)
                or names & {"__proto__", "constructor", "prototype"}
                or any(n != n.strip() or sensitive_field(n) for n in names)):
            raise ValueError("Ambiguous or restricted fields")
        return self


def layout_schema() -> dict:
    """Inline local definitions when embedding the schema in a tool parameter."""
    schema = RecordLayout.model_json_schema()
    defs = schema.pop("$defs")

    def expand(node):
        if isinstance(node, list):
            return [expand(v) for v in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node:
            return expand(defs[node["$ref"].split("/")[-1]])
        return {k: expand(v) for k, v in node.items()}

    return expand(schema)


class DomReadPlan(StrictModel):
    table_index: int | None = Field(default=None, ge=1, le=100)
    frame_id: str | None = Field(default=None, pattern=r"^(main|frame_[1-9][0-9]*)$")
    required_headers: list[Label] | None = Field(default=None, max_length=40)
    record_key: Label | list[Label] | None = Field(default=None)
    record_layout: RecordLayout | None = None
    next_target: dict[str, Any] | None = None
    collect_all_pages: bool

    def browser_args(self) -> dict:
        return self.model_dump(exclude_none=True, exclude={"collect_all_pages"})

    def preview(self, response: dict, sample: list[dict]) -> dict:
        if not self.record_layout:
            return {}
        tally = response["record_evidence"]
        return {"sample_records": sample, "record_evidence": {
            k: tally[k] for k in ("examined", "matched", "excluded")
        }}

    @property
    def keys(self) -> list[str]:
        return [self.record_key] if isinstance(self.record_key, str) else self.record_key or []

    @model_validator(mode="after")
    def bind(self) -> "DomReadPlan":
        if self.next_target is not None and (not self.collect_all_pages or not valid_next_target(self.next_target)):
            raise ValueError("Unsupported next target")
        if (self.record_key is not None and not 1 <= len(self.keys) <= 8
                or len(set(self.keys)) != len(self.keys)
                or any(k != k.strip() for k in self.keys + (self.required_headers or []))):
            raise ValueError("Invalid scope or keys")
        if self.record_layout:
            fields = self.record_layout.fields
            if (self.table_index is not None or not self.keys
                    or not set(self.keys) <= {f.name for f in fields if f.cardinality == "one"}
                    or not set(self.required_headers or []) <= {f.name for f in fields}):
                raise ValueError("Record layout does not cover the requested fields and keys")
        return self

    def check_receipt(self, response: dict, mode: str, columns: list[str] | None) -> None:
        """Reconcile row counts and field shape before any preview, count or persistence."""
        if response.get("frame_id", "main") != (self.frame_id or "main"):
            raise ValueError("Unexpected source frame")
        rows = response.get("records")
        if not isinstance(rows, list) or (mode in ("detail", "project") and not rows):
            raise ValueError("Unproven empty result")
        if not self.record_layout:
            if mode in ("detail", "project"):
                expected = columns if mode == "project" else self.required_headers
                required = set(expected or []) | set(self.keys)
                for row in rows:
                    if not isinstance(row, dict) or not required <= row.keys():
                        raise ValueError("Missing requested column")
                self._check_keys(rows)
            return
        evidence = response.get("record_evidence")
        if not isinstance(evidence, dict) or any(
            type(evidence.get(k)) is not int or not 0 <= evidence[k] <= 400000
            for k in ("examined", "matched", "excluded")
        ):
            raise ValueError("Missing container evidence")
        matched = evidence["matched"]
        if not matched or matched + evidence["excluded"] != evidence["examined"]:
            raise ValueError("Unaccounted containers")
        fields = {field.name: field.cardinality for field in self.record_layout.fields}
        selected = list(dict.fromkeys([*(columns or []), *self.keys])) if mode == "project" else list(fields)
        if response.get("columns") != selected or not set(selected) <= fields.keys():
            raise ValueError("Unexpected projection")
        if self.collect_all_pages:
            cov = response.get("coverage")
            pages = response.get("pages_fetched")
            counts = {"captured_rows": matched, "captured_pages": pages, "distinct_keys": matched,
                      "missing_keys": 0, "duplicate_keys": 0}
            if (not isinstance(cov, dict) or cov.get("status") != "unknown"
                    or cov.get("reason") != "FULL_SCOPE_UNVERIFIED" or response.get("mode") != mode
                    or type(pages) is not int or not 1 <= pages <= matched
                    or any(type(cov.get(k)) is not int or cov[k] != v for k, v in counts.items())
                    or "expected_rows" in cov and (type(cov["expected_rows"]) is not int or cov["expected_rows"] != matched)):
                raise ValueError("Invalid traversal evidence")
        if len(rows) != (0 if mode == "count" else matched):
            raise ValueError("Invalid retention")
        for row in rows:
            if not isinstance(row, dict) or set(row) != set(selected):
                raise ValueError("Wrong fields")
            for name, value in row.items():
                if fields[name] == "many":
                    if (not isinstance(value, list) or len(value) > 100
                            or any(not isinstance(v, str) or len(v) > 4096 for v in value)):
                        raise ValueError("Wrong list shape")
                elif value is None and fields[name] == "optional":
                    continue
                elif not isinstance(value, str) or len(value) > 4096 or fields[name] == "one" and not value.strip():
                    raise ValueError("Wrong scalar shape")
        self._check_keys(rows)

    def _check_keys(self, rows: list[dict]) -> None:
        keys = self.keys
        if not keys:
            return
        seen = set()
        for row in rows:
            key = tuple(row[k] for k in keys)
            if any(not isinstance(k, str) or not k or k.strip() != k or len(k) > 512 or k.upper() == "[REDACTED]"
                   for k in key) or key in seen:
                raise ValueError("Invalid record key")
            seen.add(key)


_NEGATE_DIALOG_DISMISS_RE = re.compile(
    r"(?:"
    r"(?:不要|别|勿|切勿|严禁|禁止|不能|不可).{0,8}(?:自动|直接)?(?:点|点击|按|关闭|关掉|点掉|确认|确定|忽略|跳过).{0,12}(?:弹窗|弹框|提示框|公告|提醒)"
    r"|(?:遇到|碰到|出现|如有|若有).{0,6}(?:弹窗|弹框|提示框|公告|提醒).{0,10}(?:停下|暂停|停止|别点|不要点|不要关|问我|让我|人工处理|等我)"
    r"|(?:do\s+not|don't|never)\s+(?:auto[- ]?)?(?:dismiss|close|accept|confirm|click)\s+(?:any\s+)?(?:popup|pop-up|dialog|modal|alert|notice)"
    r")",
    re.IGNORECASE,
)

_AUTHORIZE_DIALOG_DISMISS_RE = re.compile(
    r"(?:"
    r"(?:遇到|碰到|出现|如有|若有|有).{0,6}(?:弹窗|弹框|提示框|公告|提醒).{0,14}(?:直接|自动)?(?:点|点击|按|选择)?(?:确定|确认|好的|知道了|我知道了|关闭|关掉|点掉|跳过|忽略)"
    r"|(?:弹窗|弹框|提示框|公告|提醒).{0,8}(?:直接|自动)(?:点|点击|按)?(?:确定|确认|关闭|关掉|点掉|跳过|忽略|我知道了)"
    r"|(?:自动|直接)(?:点|点击|按)?(?:确定|确认|关闭|关掉|点掉|忽略|跳过).{0,8}(?:弹窗|弹框|提示框|公告|提醒)"
    r"|(?:auto[- ]?)?(?:dismiss|close|accept|confirm|click\s+ok\s+on)\s+(?:any\s+)?(?:popup|pop-up|dialog|modal|alert|notice)s?"
    r")",
    re.IGNORECASE,
)


def prompt_authorizes_notice_dialog_dismiss(prompt: str | None) -> bool:
    """Return True only when the user prompt explicitly authorizes dismissing notice dialogs."""
    text = str(prompt or "").strip()
    if not text:
        return False
    if _NEGATE_DIALOG_DISMISS_RE.search(text):
        return False
    return bool(_AUTHORIZE_DIALOG_DISMISS_RE.search(text))
