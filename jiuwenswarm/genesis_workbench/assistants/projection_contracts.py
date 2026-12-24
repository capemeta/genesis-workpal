"""Closed whitelist registry for P6.3 InputProjectionContract (status_counts@1, verified_summary_table@1).

Enforces strict data-minimization and zero-trust projection boundaries:
- Only registered contract IDs are accepted (no arbitrary field passthrough).
- Only main runs with ``verification == "pass"`` may be projected.
- Only whitelisted aggregate fields are extracted; raw detail rows, HTML, HTTP headers,
  credentials, and local absolute file paths are strictly rejected.
- Byte budgets (32 KiB / 64 KiB) and row caps (200 rows) fail closed rather than silently truncating.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

from jiuwenswarm.genesis_workbench.assistants.schema import canonical_json_bytes, sha256_canonical
from jiuwenswarm.genesis_workbench.assistants.vocabulary import scan_sensitive_content
from jiuwenswarm.genesis_workbench.errors import WorkbenchError

STATUS_COUNTS_CONTRACT_ID = "status_counts@1"
VERIFIED_SUMMARY_TABLE_CONTRACT_ID = "verified_summary_table@1"

_MAX_STATUS_COUNTS_BYTES = 32 * 1024
_MAX_SUMMARY_TABLE_BYTES = 64 * 1024
_MAX_SUMMARY_TABLE_ROWS = 200
_MAX_SUMMARY_TABLE_COLS = 32
_MAX_DIMENSIONS = 24
_MAX_BUCKETS_PER_DIMENSION = 100
_MAX_CELL_STR_LEN = 256
_MAX_SUMMARY_TEXT_LEN = 1000

_HTML_TAG_RE = re.compile(r"<\s*(?:html|body|div|table|tr|td|script|iframe|form|input|span)\b", re.IGNORECASE)
_HTTP_HEADER_RE = re.compile(r"(?im)^(?:authorization|cookie|set-cookie|x-api-key|proxy-authorization)\s*:")
_FORBIDDEN_COLUMN_HINT_RE = re.compile(
    r"(?i)(?:^|_)(?:password|passwd|secret|token|cookie|id_card|idcard|phone|mobile|raw_html|file_path|abs_path)(?:$|_)",
)


@dataclass(frozen=True)
class ProjectionContractSpec:
    """Metadata describing a registered closed-whitelist projection contract."""

    contract_id: str
    required_verification: str
    allowed_fields: tuple[str, ...]
    max_bytes: int
    max_rows: int | None
    description_zh: str
    description_en: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "contract_id": self.contract_id,
            "required_verification": self.required_verification,
            "allowed_fields": list(self.allowed_fields),
            "max_bytes": self.max_bytes,
            "max_rows": self.max_rows,
            "description": {
                "zh": self.description_zh,
                "en": self.description_en,
            },
        }


REGISTERED_PROJECTION_CONTRACTS: dict[str, ProjectionContractSpec] = {
    STATUS_COUNTS_CONTRACT_ID: ProjectionContractSpec(
        contract_id=STATUS_COUNTS_CONTRACT_ID,
        required_verification="pass",
        allowed_fields=("scope_summary", "total_count", "dimensions", "metric_unit"),
        max_bytes=_MAX_STATUS_COUNTS_BYTES,
        max_rows=None,
        description_zh="已核验的状态/维度计数汇总（不含明细行、业务单号原文、HTML 或凭据）",
        description_en="Verified aggregate status and dimension counts (no detail rows, raw IDs, HTML, or credentials)",
    ),
    VERIFIED_SUMMARY_TABLE_CONTRACT_ID: ProjectionContractSpec(
        contract_id=VERIFIED_SUMMARY_TABLE_CONTRACT_ID,
        required_verification="pass",
        allowed_fields=("title", "columns", "rows", "scope_summary", "checks_summary"),
        max_bytes=_MAX_SUMMARY_TABLE_BYTES,
        max_rows=_MAX_SUMMARY_TABLE_ROWS,
        description_zh="已核验的聚合汇总表（最多 200 行汇总数据，不含原始明细或本机路径）",
        description_en="Verified aggregate summary table (up to 200 summary rows, no raw detail rows or local paths)",
    ),
}


def list_projection_contracts() -> list[dict[str, Any]]:
    """Return metadata for all registered input projection contracts."""
    return [spec.to_dict() for spec in REGISTERED_PROJECTION_CONTRACTS.values()]


def _assert_safe_text(value: Any, *, field_path: str, max_len: int) -> str:
    if not isinstance(value, str):
        raise WorkbenchError(
            422,
            "PROJECTION_INVALID_FIELD",
            f"投影字段 {field_path} 必须是文本字符串",
            detail={"detail_key": "workbenchAssistants.extensions.errors.invalidProjectionField", "field": field_path},
        )
    cleaned = value.strip()
    if len(cleaned) > max_len:
        raise WorkbenchError(
            422,
            "PROJECTION_BUDGET_EXCEEDED",
            f"投影字段 {field_path} 超出最大长度限制（{max_len}）",
            detail={"detail_key": "workbenchAssistants.extensions.errors.projectionBudgetExceeded", "field": field_path},
        )
    if _HTML_TAG_RE.search(cleaned) or _HTTP_HEADER_RE.search(cleaned):
        raise WorkbenchError(
            422,
            "PROJECTION_SENSITIVE_BLOCKED",
            f"投影字段 {field_path} 包含禁止透传的页面 HTML 或请求头片段",
            detail={"detail_key": "workbenchAssistants.extensions.errors.projectionSensitiveBlocked", "field": field_path},
        )
    return cleaned


def _assert_non_negative_int(value: Any, *, field_path: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise WorkbenchError(
            422,
            "PROJECTION_INVALID_FIELD",
            f"投影字段 {field_path} 必须是非负整数",
            detail={"detail_key": "workbenchAssistants.extensions.errors.invalidProjectionField", "field": field_path},
        )
    return value


def _project_status_counts(source_data: dict[str, Any]) -> dict[str, Any]:
    scope_summary = _assert_safe_text(
        source_data.get("scope_summary"),
        field_path="scope_summary",
        max_len=_MAX_SUMMARY_TEXT_LEN,
    )
    if not scope_summary:
        raise WorkbenchError(
            422,
            "PROJECTION_INVALID_FIELD",
            "scope_summary 不能为空",
            detail={"detail_key": "workbenchAssistants.extensions.errors.invalidProjectionField", "field": "scope_summary"},
        )
    total_count = _assert_non_negative_int(source_data.get("total_count"), field_path="total_count")

    raw_dims = source_data.get("dimensions")
    if not isinstance(raw_dims, list) or len(raw_dims) > _MAX_DIMENSIONS:
        raise WorkbenchError(
            422,
            "PROJECTION_INVALID_FIELD",
            f"dimensions 必须是 0–{_MAX_DIMENSIONS} 个维度的列表",
            detail={"detail_key": "workbenchAssistants.extensions.errors.invalidProjectionField", "field": "dimensions"},
        )

    dimensions: list[dict[str, Any]] = []
    for d_idx, dim in enumerate(raw_dims):
        if not isinstance(dim, dict):
            raise WorkbenchError(
                422,
                "PROJECTION_INVALID_FIELD",
                f"dimensions[{d_idx}] 必须是对象",
                detail={"detail_key": "workbenchAssistants.extensions.errors.invalidProjectionField"},
            )
        dim_name = _assert_safe_text(dim.get("name"), field_path=f"dimensions[{d_idx}].name", max_len=128)
        raw_buckets = dim.get("buckets")
        if not isinstance(raw_buckets, list) or len(raw_buckets) > _MAX_BUCKETS_PER_DIMENSION:
            raise WorkbenchError(
                422,
                "PROJECTION_INVALID_FIELD",
                f"dimensions[{d_idx}].buckets 超出范围或格式无效",
                detail={"detail_key": "workbenchAssistants.extensions.errors.invalidProjectionField"},
            )
        buckets: list[dict[str, Any]] = []
        for b_idx, bucket in enumerate(raw_buckets):
            if not isinstance(bucket, dict):
                raise WorkbenchError(
                    422,
                    "PROJECTION_INVALID_FIELD",
                    f"dimensions[{d_idx}].buckets[{b_idx}] 必须是对象",
                    detail={"detail_key": "workbenchAssistants.extensions.errors.invalidProjectionField"},
                )
            label = _assert_safe_text(
                bucket.get("label"),
                field_path=f"dimensions[{d_idx}].buckets[{b_idx}].label",
                max_len=128,
            )
            count = _assert_non_negative_int(
                bucket.get("count"),
                field_path=f"dimensions[{d_idx}].buckets[{b_idx}].count",
            )
            projected_bucket: dict[str, Any] = {"label": label, "count": count}
            if "ratio" in bucket and bucket["ratio"] is not None:
                ratio_val = bucket["ratio"]
                if isinstance(ratio_val, str):
                    projected_bucket["ratio"] = _assert_safe_text(
                        ratio_val,
                        field_path=f"dimensions[{d_idx}].buckets[{b_idx}].ratio",
                        max_len=32,
                    )
                elif isinstance(ratio_val, (int, float)) and not isinstance(ratio_val, bool):
                    projected_bucket["ratio"] = round(float(ratio_val), 6)
                else:
                    raise WorkbenchError(
                        422,
                        "PROJECTION_INVALID_FIELD",
                        f"dimensions[{d_idx}].buckets[{b_idx}].ratio 类型无效",
                        detail={"detail_key": "workbenchAssistants.extensions.errors.invalidProjectionField"},
                    )
            buckets.append(projected_bucket)
        dimensions.append({"name": dim_name, "buckets": buckets})

    projected: dict[str, Any] = {
        "scope_summary": scope_summary,
        "total_count": total_count,
        "dimensions": dimensions,
    }
    if source_data.get("metric_unit") is not None:
        projected["metric_unit"] = _assert_safe_text(
            source_data.get("metric_unit"),
            field_path="metric_unit",
            max_len=64,
        )
    return projected


def _project_verified_summary_table(source_data: dict[str, Any]) -> dict[str, Any]:
    title = _assert_safe_text(source_data.get("title"), field_path="title", max_len=128)
    scope_summary = _assert_safe_text(
        source_data.get("scope_summary"),
        field_path="scope_summary",
        max_len=_MAX_SUMMARY_TEXT_LEN,
    )
    raw_cols = source_data.get("columns")
    if not isinstance(raw_cols, list) or not raw_cols or len(raw_cols) > _MAX_SUMMARY_TABLE_COLS:
        raise WorkbenchError(
            422,
            "PROJECTION_INVALID_FIELD",
            f"columns 必须是 1–{_MAX_SUMMARY_TABLE_COLS} 列",
            detail={"detail_key": "workbenchAssistants.extensions.errors.invalidProjectionField", "field": "columns"},
        )
    columns: list[str] = []
    for idx, col in enumerate(raw_cols):
        col_name = _assert_safe_text(col, field_path=f"columns[{idx}]", max_len=64)
        if _FORBIDDEN_COLUMN_HINT_RE.search(col_name):
            raise WorkbenchError(
                422,
                "PROJECTION_SENSITIVE_BLOCKED",
                f"列 {col_name} 涉及敏感或禁止透传字段，已拒绝投影",
                detail={"detail_key": "workbenchAssistants.extensions.errors.projectionSensitiveBlocked", "field": col_name},
            )
        columns.append(col_name)

    raw_rows = source_data.get("rows")
    if not isinstance(raw_rows, list):
        raise WorkbenchError(
            422,
            "PROJECTION_INVALID_FIELD",
            "rows 必须是二维汇总数组",
            detail={"detail_key": "workbenchAssistants.extensions.errors.invalidProjectionField", "field": "rows"},
        )
    if len(raw_rows) > _MAX_SUMMARY_TABLE_ROWS:
        raise WorkbenchError(
            422,
            "PROJECTION_BUDGET_EXCEEDED",
            f"汇总表行数（{len(raw_rows)}）超出上限 {_MAX_SUMMARY_TABLE_ROWS} 行，禁止静默截断",
            detail={
                "detail_key": "workbenchAssistants.extensions.errors.projectionBudgetExceeded",
                "row_count": len(raw_rows),
                "max_rows": _MAX_SUMMARY_TABLE_ROWS,
            },
        )
    rows: list[list[str | int | float | bool | None]] = []
    for r_idx, row in enumerate(raw_rows):
        if not isinstance(row, list) or len(row) != len(columns):
            raise WorkbenchError(
                422,
                "PROJECTION_INVALID_FIELD",
                f"rows[{r_idx}] 列数与 columns 不一致",
                detail={"detail_key": "workbenchAssistants.extensions.errors.invalidProjectionField"},
            )
        clean_row: list[str | int | float | bool | None] = []
        for c_idx, cell in enumerate(row):
            if cell is None or isinstance(cell, (bool, int, float)):
                clean_row.append(cell)
            elif isinstance(cell, str):
                clean_row.append(
                    _assert_safe_text(cell, field_path=f"rows[{r_idx}][{c_idx}]", max_len=_MAX_CELL_STR_LEN),
                )
            else:
                raise WorkbenchError(
                    422,
                    "PROJECTION_INVALID_FIELD",
                    f"rows[{r_idx}][{c_idx}] 仅允许标量单元格值",
                    detail={"detail_key": "workbenchAssistants.extensions.errors.invalidProjectionField"},
                )
        rows.append(clean_row)

    raw_checks = source_data.get("checks_summary")
    if not isinstance(raw_checks, dict):
        raise WorkbenchError(
            422,
            "PROJECTION_INVALID_FIELD",
            "checks_summary 必须是对象",
            detail={"detail_key": "workbenchAssistants.extensions.errors.invalidProjectionField", "field": "checks_summary"},
        )
    passed = _assert_non_negative_int(raw_checks.get("passed"), field_path="checks_summary.passed")
    total = _assert_non_negative_int(raw_checks.get("total"), field_path="checks_summary.total")
    if passed > total:
        raise WorkbenchError(
            422,
            "PROJECTION_INVALID_FIELD",
            "checks_summary.passed 不能大于 total",
            detail={"detail_key": "workbenchAssistants.extensions.errors.invalidProjectionField"},
        )
    checks_summary: dict[str, Any] = {"passed": passed, "total": total}
    if raw_checks.get("summary") is not None:
        checks_summary["summary"] = _assert_safe_text(
            raw_checks.get("summary"),
            field_path="checks_summary.summary",
            max_len=300,
        )

    return {
        "title": title,
        "columns": columns,
        "rows": rows,
        "scope_summary": scope_summary,
        "checks_summary": checks_summary,
    }


def extract_whitelisted_projection(
    contract_id: str,
    *,
    source_verification: str,
    source_payload: dict[str, Any],
) -> dict[str, Any]:
    """Validate source verification status and extract strict whitelist projection.

    Returns ``{contract_id, projected_fields, projected_field_names, byte_size, max_bytes, projection_digest}``.
    """
    spec = REGISTERED_PROJECTION_CONTRACTS.get(contract_id)
    if spec is None:
        raise WorkbenchError(
            422,
            "UNKNOWN_PROJECTION_CONTRACT",
            f"未注册的输入投影契约：{contract_id}",
            detail={
                "detail_key": "workbenchAssistants.extensions.errors.unknownProjectionContract",
                "contract_id": contract_id,
            },
        )

    if str(source_verification or "").strip().lower() != spec.required_verification:
        raise WorkbenchError(
            422,
            "SOURCE_NOT_VERIFIED",
            "仅允许基于已核验通过（verification == pass）的主运行结果生成补充投影",
            detail={
                "detail_key": "workbenchAssistants.extensions.errors.sourceNotVerified",
                "verification": source_verification,
            },
        )

    if not isinstance(source_payload, dict):
        raise WorkbenchError(
            422,
            "PROJECTION_INVALID_FIELD",
            "来源投影数据必须是对象",
            detail={"detail_key": "workbenchAssistants.extensions.errors.invalidProjectionField"},
        )

    # Extract ONLY whitelisted fields (any extra detail rows / raw records in source_payload are never copied).
    if contract_id == STATUS_COUNTS_CONTRACT_ID:
        projected = _project_status_counts(source_payload)
    else:
        projected = _project_verified_summary_table(source_payload)

    # Run sensitive secret & local absolute path scan on the extracted projection.
    sensitive = scan_sensitive_content(projected, prefix="$projection")
    if sensitive:
        raise WorkbenchError(
            422,
            "PROJECTION_SENSITIVE_BLOCKED",
            f"投影结果命中敏感凭据或本机路径，已阻止透传（{sensitive[0]['kind']}）",
            detail={
                "detail_key": "workbenchAssistants.extensions.errors.projectionSensitiveBlocked",
                "findings": sensitive,
            },
        )

    raw_bytes = canonical_json_bytes(projected)
    if len(raw_bytes) > spec.max_bytes:
        raise WorkbenchError(
            422,
            "PROJECTION_BUDGET_EXCEEDED",
            f"投影体积（{len(raw_bytes)} 字节）超出契约上限（{spec.max_bytes} 字节），禁止静默截断",
            detail={
                "detail_key": "workbenchAssistants.extensions.errors.projectionBudgetExceeded",
                "byte_size": len(raw_bytes),
                "max_bytes": spec.max_bytes,
            },
        )

    return {
        "contract_id": contract_id,
        "projected_fields": projected,
        "projected_field_names": sorted(projected.keys()),
        "byte_size": len(raw_bytes),
        "max_bytes": spec.max_bytes,
        "projection_digest": sha256_canonical(projected),
    }
