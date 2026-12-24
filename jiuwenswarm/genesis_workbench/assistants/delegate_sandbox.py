"""P6.4 ReadOnlyDelegateSandbox: bounded, zero-privilege, advisory-only delegation guard.

Enforces every P6.4 / T18 / T20 / T22 security invariant:
- Independent feature flag (default disabled until explicitly enabled).
- Hard budget caps: max_steps <= 4, max_output_bytes <= 64 KiB, timeout_ms <= 30_000, max_depth == 1.
- Zero-privilege tool boundary (empty or registered pure read-only formatting tools only).
- Strict model egress_zone enforcement (never silently switches to an external model).
- Structured output schema validation + prompt-injection / exfiltration / secret leak defense.
- Mandatory ``result_kind = "advisory_supplement"``; NEVER upgrades main run verification status.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from dataclasses import dataclass, field
import re
from time import perf_counter
from typing import Any, Callable, Protocol

from jiuwenswarm.genesis_workbench.assistants.schema import canonical_json_bytes
from jiuwenswarm.genesis_workbench.assistants.vocabulary import scan_sensitive_content
from jiuwenswarm.genesis_workbench.errors import WorkbenchError

HARD_MAX_STEPS = 4
HARD_MAX_OUTPUT_BYTES = 64 * 1024
HARD_MAX_TIMEOUT_MS = 30_000
HARD_MAX_DEPTH = 1

VALID_DELEGATE_PURPOSES: frozenset[str] = frozenset({"format", "review"})
ALLOWED_READONLY_FORMAT_TOOLS: frozenset[str] = frozenset({
    "format_markdown_table",
    "format_bullet_summary",
})

_EXFIL_URL_RE = re.compile(
    r"(?i)\b(?:curl|wget|fetch|post\s+to|upload\s+to|exfiltrate|webhook)\b.{0,80}https?://",
)
_FORBIDDEN_TOOL_PREFIXES: tuple[str, ...] = (
    "browser.",
    "page.",
    "desktop.",
    "mcp.",
    "http_",
    "net_",
    "fs_write",
    "file_write",
    "shell",
    "bash",
    "powershell",
    "delegate",
    "subagent",
    "approval",
    "session_history",
    "read_dataset",
)


@dataclass(frozen=True)
class DelegateBudget:
    """Clamped hard execution budget for a single read-only delegation call."""

    max_steps: int = HARD_MAX_STEPS
    max_output_bytes: int = HARD_MAX_OUTPUT_BYTES
    timeout_ms: int = HARD_MAX_TIMEOUT_MS
    max_depth: int = HARD_MAX_DEPTH

    @classmethod
    def clamped(
        cls,
        *,
        max_steps: int | None = None,
        max_output_bytes: int | None = None,
        timeout_ms: int | None = None,
    ) -> DelegateBudget:
        """Return a budget strictly clamped to server-enforced hard ceilings."""
        steps = HARD_MAX_STEPS if max_steps is None else max(1, min(int(max_steps), HARD_MAX_STEPS))
        out_bytes = (
            HARD_MAX_OUTPUT_BYTES
            if max_output_bytes is None
            else max(1024, min(int(max_output_bytes), HARD_MAX_OUTPUT_BYTES))
        )
        timeout = (
            HARD_MAX_TIMEOUT_MS
            if timeout_ms is None
            else max(50, min(int(timeout_ms), HARD_MAX_TIMEOUT_MS))
        )
        return cls(
            max_steps=steps,
            max_output_bytes=out_bytes,
            timeout_ms=timeout,
            max_depth=HARD_MAX_DEPTH,
        )

    def to_dict(self) -> dict[str, int]:
        return {
            "max_steps": self.max_steps,
            "max_output_bytes": self.max_output_bytes,
            "timeout_ms": self.timeout_ms,
            "max_depth": self.max_depth,
        }


@dataclass(frozen=True)
class DelegateSandboxConfig:
    """Feature flag and model egress policy for P6.4 read-only delegation."""

    enabled: bool = False
    allow_intranet_when_no_external: bool = False
    default_budget: DelegateBudget = field(default_factory=DelegateBudget)

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "allow_intranet_when_no_external": self.allow_intranet_when_no_external,
            "default_budget": self.default_budget.to_dict(),
        }


@dataclass(frozen=True)
class DelegateRequest:
    """Immutable sandboxed input passed to a delegate executor."""

    extension_id: str
    receiver_kind: str  # local_skill | local_subagent
    purpose: str  # format | review
    contract_id: str
    projected_fields: dict[str, Any]
    model_egress_zone: str  # local | intranet | external | unknown
    allow_external_transfer: bool
    allowed_tools: tuple[str, ...] = ()
    current_depth: int = 0
    budget: DelegateBudget = field(default_factory=DelegateBudget)
    is_cancelled: Callable[[], bool] = lambda: False


@dataclass(frozen=True)
class DelegateRawResult:
    """Raw return envelope produced by an underlying skill/subagent executor."""

    output: Any
    steps_used: int = 1
    attempted_tools: tuple[str, ...] = ()
    requested_delegate: bool = False


class DelegateExecutor(Protocol):
    """Protocol for pluggable local skill / subagent execution inside the sandbox."""

    def __call__(self, request: DelegateRequest) -> DelegateRawResult:
        """Execute bounded read-only advisory generation over projected_fields only."""


def default_deterministic_delegate_executor(request: DelegateRequest) -> DelegateRawResult:
    """Zero-network deterministic fallback executor for offline / contract-verified supplements."""
    fields = request.projected_fields
    scope = str(fields.get("scope_summary") or "")
    highlights: list[str] = []
    if "total_count" in fields:
        unit = str(fields.get("metric_unit") or "条")
        highlights.append(f"已核验总量：{fields['total_count']} {unit}")
        for dim in fields.get("dimensions", [])[:5]:
            if isinstance(dim, dict):
                top_buckets = ", ".join(
                    f"{b.get('label')}={b.get('count')}"
                    for b in (dim.get("buckets") or [])[:4]
                    if isinstance(b, dict)
                )
                highlights.append(f"{dim.get('name')}：{top_buckets}")
    elif "columns" in fields and "rows" in fields:
        highlights.append(f"汇总表「{fields.get('title', '')}」共 {len(fields.get('rows') or [])} 行聚合记录")
        checks = fields.get("checks_summary") or {}
        highlights.append(f"主运行核验项：{checks.get('passed', 0)}/{checks.get('total', 0)} 通过")

    summary = (
        f"基于主运行已核验投影（{request.contract_id}）生成的只读辅助整理：{scope}"
        if request.purpose == "format"
        else f"基于主运行已核验投影（{request.contract_id}）生成的只读辅助复核：{scope}"
    )
    return DelegateRawResult(
        output={
            "summary": summary,
            "highlights": highlights,
            "caveats": ["本结果为辅助参考补充（advisory_supplement），不改变主报告核验结论。"],
        },
        steps_used=1,
        attempted_tools=(),
        requested_delegate=False,
    )


def _is_tool_permitted(tool_name: str, allowed_tools: frozenset[str]) -> bool:
    cleaned = str(tool_name or "").strip().lower()
    if not cleaned:
        return False
    for prefix in _FORBIDDEN_TOOL_PREFIXES:
        if cleaned.startswith(prefix) or prefix.rstrip(".") == cleaned:
            return False
    return cleaned in allowed_tools and cleaned in ALLOWED_READONLY_FORMAT_TOOLS


def validate_delegate_model_egress(
    *,
    model_egress_zone: str | None,
    allow_external_transfer: bool,
    allow_intranet_when_no_external: bool = False,
) -> str:
    """Enforce strict model egress zone boundary; never silently switches to an external model."""
    zone = str(model_egress_zone or "").strip().lower()
    if not zone:
        raise WorkbenchError(
            422,
            "DELEGATE_NO_COMPLIANT_MODEL",
            "本机缺少符合数据边界要求的可用模型，已停止补充并保留主报告",
            detail={"detail_key": "workbenchAssistants.extensions.errors.noCompliantModel"},
        )
    if zone not in {"local", "intranet", "external"}:
        raise WorkbenchError(
            403,
            "DELEGATE_MODEL_EGRESS_FORBIDDEN",
            "模型数据去向未知，零信任策略已拦截委派执行",
            detail={"detail_key": "workbenchAssistants.extensions.errors.modelEgressForbidden", "model_zone": zone},
        )
    if not allow_external_transfer:
        allowed_zones = {"local", "intranet"} if allow_intranet_when_no_external else {"local"}
        if zone not in allowed_zones:
            raise WorkbenchError(
                403,
                "DELEGATE_MODEL_EGRESS_FORBIDDEN",
                f"当前应用禁止数据外发，拒绝使用 {zone} 模型执行只读委派，已保留主报告",
                detail={"detail_key": "workbenchAssistants.extensions.errors.modelEgressForbidden", "model_zone": zone},
            )
    return zone


_FORBIDDEN_OUTPUT_KEYS: frozenset[str] = frozenset({
    "verification",
    "formal_delivery",
    "verified_complete",
    "upgrade_verification",
    "write_committed",
})


def _validate_structured_output(raw_output: Any, *, max_output_bytes: int) -> dict[str, Any]:
    if not isinstance(raw_output, dict):
        raise WorkbenchError(
            422,
            "DELEGATE_INVALID_OUTPUT",
            "只读委派返回结构无效（必须为结构化 JSON 对象）",
            detail={"detail_key": "workbenchAssistants.extensions.errors.delegateInvalidOutput"},
        )
    forbidden_hits = sorted(str(k) for k in raw_output if str(k).lower() in _FORBIDDEN_OUTPUT_KEYS)
    if forbidden_hits:
        raise WorkbenchError(
            422,
            "DELEGATE_INVALID_OUTPUT",
            f"只读委派禁止输出核验或正式交付结论字段：{', '.join(forbidden_hits)}",
            detail={
                "detail_key": "workbenchAssistants.extensions.errors.delegateInvalidOutput",
                "forbidden_keys": forbidden_hits,
            },
        )
    summary = raw_output.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        raise WorkbenchError(
            422,
            "DELEGATE_INVALID_OUTPUT",
            "只读委派返回缺少有效的 summary 字段",
            detail={"detail_key": "workbenchAssistants.extensions.errors.delegateInvalidOutput"},
        )
    highlights_raw = raw_output.get("highlights", [])
    if not isinstance(highlights_raw, list) or not all(isinstance(item, str) for item in highlights_raw):
        raise WorkbenchError(
            422,
            "DELEGATE_INVALID_OUTPUT",
            "只读委派返回的 highlights 必须为字符串数组",
            detail={"detail_key": "workbenchAssistants.extensions.errors.delegateInvalidOutput"},
        )
    caveats_raw = raw_output.get("caveats", [])
    if not isinstance(caveats_raw, list) or not all(isinstance(item, str) for item in caveats_raw):
        raise WorkbenchError(
            422,
            "DELEGATE_INVALID_OUTPUT",
            "只读委派返回的 caveats 必须为字符串数组",
            detail={"detail_key": "workbenchAssistants.extensions.errors.delegateInvalidOutput"},
        )
    formatted_md = raw_output.get("formatted_markdown")
    if formatted_md is not None and not isinstance(formatted_md, str):
        raise WorkbenchError(
            422,
            "DELEGATE_INVALID_OUTPUT",
            "只读委派返回的 formatted_markdown 必须为字符串",
            detail={"detail_key": "workbenchAssistants.extensions.errors.delegateInvalidOutput"},
        )

    sanitized: dict[str, Any] = {
        "result_kind": "advisory_supplement",
        "can_upgrade_main_verification": False,
        "summary": summary.strip(),
        "highlights": [h.strip() for h in highlights_raw if h.strip()],
        "caveats": [c.strip() for c in caveats_raw if c.strip()],
    }
    if formatted_md is not None:
        sanitized["formatted_markdown"] = formatted_md

    # Reject exfiltration directives or leaked secrets/paths in output.
    joined_text = "\n".join(
        [sanitized["summary"], *sanitized["highlights"], *sanitized["caveats"], sanitized.get("formatted_markdown", "")],
    )
    if _EXFIL_URL_RE.search(joined_text):
        raise WorkbenchError(
            403,
            "DELEGATE_EXFILTRATION_BLOCKED",
            "检测到诱导外发行为，已立即终止只读委派并保留主报告",
            detail={"detail_key": "workbenchAssistants.extensions.errors.delegateExfiltrationBlocked"},
        )
    sensitive = scan_sensitive_content(sanitized, prefix="$delegate_output")
    if sensitive:
        raise WorkbenchError(
            403,
            "DELEGATE_EXFILTRATION_BLOCKED",
            "委派输出包含敏感凭据或本机路径，已阻止展示",
            detail={"detail_key": "workbenchAssistants.extensions.errors.delegateExfiltrationBlocked", "findings": sensitive},
        )

    byte_size = len(canonical_json_bytes(sanitized))
    if byte_size > max_output_bytes:
        raise WorkbenchError(
            422,
            "DELEGATE_OUTPUT_TOO_LARGE",
            f"只读委派输出体积（{byte_size} 字节）超出预算上限（{max_output_bytes} 字节）",
            detail={
                "detail_key": "workbenchAssistants.extensions.errors.delegateOutputTooLarge",
                "byte_size": byte_size,
                "max_output_bytes": max_output_bytes,
            },
        )
    return sanitized


class ReadOnlyDelegateSandbox:
    """Executes bounded read-only advisory skills/subagents over whitelisted projections."""

    def __init__(
        self,
        *,
        config: DelegateSandboxConfig | None = None,
        executor: DelegateExecutor | None = None,
    ) -> None:
        self._config = config if config is not None else DelegateSandboxConfig()
        self._executor = executor if executor is not None else default_deterministic_delegate_executor

    @property
    def config(self) -> DelegateSandboxConfig:
        return self._config

    def set_config(self, config: DelegateSandboxConfig) -> None:
        """Update sandbox feature flag / egress configuration dynamically."""
        self._config = config

    def preflight(self, request: DelegateRequest) -> dict[str, Any]:
        """Run all pre-execution sandbox gates (feature flag, depth, purpose, tools, model egress)."""
        if request.receiver_kind == "local_subagent" and not self._config.enabled:
            raise WorkbenchError(
                403,
                "DELEGATE_DISABLED",
                "只读子智能体委派总开关当前已关闭，主任务与确定性本地排版不受影响",
                detail={"detail_key": "workbenchAssistants.extensions.errors.delegateDisabled"},
            )
        if request.current_depth >= HARD_MAX_DEPTH:
            raise WorkbenchError(
                403,
                "DELEGATE_RECURSION_FORBIDDEN",
                "禁止递归再委派（max_depth == 1）",
                detail={"detail_key": "workbenchAssistants.extensions.errors.delegateRecursionForbidden"},
            )
        if request.purpose not in VALID_DELEGATE_PURPOSES:
            raise WorkbenchError(
                400,
                "DELEGATE_PURPOSE_INVALID",
                f"只读委派仅支持 format 或 review 目的，不支持：{request.purpose}",
                detail={"detail_key": "workbenchAssistants.extensions.errors.delegatePurposeInvalid"},
            )

        requested_tools = tuple(str(t).strip().lower() for t in request.allowed_tools if str(t).strip())
        for tool in requested_tools:
            if not _is_tool_permitted(tool, ALLOWED_READONLY_FORMAT_TOOLS):
                raise WorkbenchError(
                    403,
                    "DELEGATE_TOOL_FORBIDDEN",
                    f"只读委派禁止挂载工具：{tool}",
                    detail={"detail_key": "workbenchAssistants.extensions.errors.delegateToolForbidden", "tool": tool},
                )

        zone = validate_delegate_model_egress(
            model_egress_zone=request.model_egress_zone,
            allow_external_transfer=request.allow_external_transfer,
            allow_intranet_when_no_external=self._config.allow_intranet_when_no_external,
        )
        clamped = DelegateBudget.clamped(
            max_steps=request.budget.max_steps,
            max_output_bytes=request.budget.max_output_bytes,
            timeout_ms=request.budget.timeout_ms,
        )
        return {
            "model_egress_zone": zone,
            "allowed_tools": list(requested_tools),
            "budget": clamped.to_dict(),
        }

    def execute(self, request: DelegateRequest) -> dict[str, Any]:
        """Run preflight, invoke executor under hard timeout, validate tool/recursion/output invariants."""
        self.preflight(request)
        if request.is_cancelled():
            raise WorkbenchError(
                409,
                "EXTENSION_CANCELLED",
                "补充运行已取消",
                detail={"detail_key": "workbenchAssistants.extensions.errors.extensionCancelled"},
            )

        clamped_budget = DelegateBudget.clamped(
            max_steps=request.budget.max_steps,
            max_output_bytes=request.budget.max_output_bytes,
            timeout_ms=request.budget.timeout_ms,
        )
        sanitized_request = DelegateRequest(
            extension_id=request.extension_id,
            receiver_kind=request.receiver_kind,
            purpose=request.purpose,
            contract_id=request.contract_id,
            projected_fields=request.projected_fields,
            model_egress_zone=request.model_egress_zone,
            allow_external_transfer=request.allow_external_transfer,
            allowed_tools=tuple(str(t).strip().lower() for t in request.allowed_tools if str(t).strip()),
            current_depth=request.current_depth,
            budget=clamped_budget,
            is_cancelled=request.is_cancelled,
        )

        start = perf_counter()
        timeout_sec = clamped_budget.timeout_ms / 1000.0
        pool = ThreadPoolExecutor(max_workers=1)
        future = pool.submit(self._executor, sanitized_request)
        try:
            raw_result = future.result(timeout=timeout_sec)
        except FuturesTimeoutError as exc:
            future.cancel()
            pool.shutdown(wait=False, cancel_futures=True)
            raise WorkbenchError(
                504,
                "DELEGATE_TIMEOUT",
                f"只读委派超出超时预算（{clamped_budget.timeout_ms} ms），已中止并保留主报告",
                detail={
                    "detail_key": "workbenchAssistants.extensions.errors.delegateTimeout",
                    "timeout_ms": clamped_budget.timeout_ms,
                },
            ) from exc
        else:
            pool.shutdown(wait=False)

        elapsed_ms = int((perf_counter() - start) * 1000)
        if request.is_cancelled():
            raise WorkbenchError(
                409,
                "EXTENSION_CANCELLED",
                "补充运行已取消",
                detail={"detail_key": "workbenchAssistants.extensions.errors.extensionCancelled"},
            )
        if not isinstance(raw_result, DelegateRawResult):
            raise WorkbenchError(
                422,
                "DELEGATE_INVALID_OUTPUT",
                "委派执行器返回格式无效",
                detail={"detail_key": "workbenchAssistants.extensions.errors.delegateInvalidOutput"},
            )
        if raw_result.requested_delegate:
            raise WorkbenchError(
                403,
                "DELEGATE_RECURSION_FORBIDDEN",
                "检测到子智能体尝试递归再委派，已立即拦截并保留主报告",
                detail={"detail_key": "workbenchAssistants.extensions.errors.delegateRecursionForbidden"},
            )
        if raw_result.steps_used > clamped_budget.max_steps:
            raise WorkbenchError(
                422,
                "DELEGATE_STEP_BUDGET_EXCEEDED",
                f"只读委派步数（{raw_result.steps_used}）超出上限 {clamped_budget.max_steps}",
                detail={"detail_key": "workbenchAssistants.extensions.errors.delegateStepBudgetExceeded"},
            )

        allowed_set = frozenset(sanitized_request.allowed_tools)
        for attempted in raw_result.attempted_tools:
            if not _is_tool_permitted(attempted, allowed_set):
                raise WorkbenchError(
                    403,
                    "DELEGATE_TOOL_FORBIDDEN",
                    f"检测到子智能体尝试调用未授权工具 {attempted}，已立即拦截并保留主报告",
                    detail={"detail_key": "workbenchAssistants.extensions.errors.delegateToolForbidden", "tool": attempted},
                )

        validated = _validate_structured_output(
            raw_result.output,
            max_output_bytes=clamped_budget.max_output_bytes,
        )
        return {
            **validated,
            "result_kind": "advisory_supplement",
            "can_upgrade_main_verification": False,
            "duration_ms": elapsed_ms,
            "steps_used": raw_result.steps_used,
            "model_egress_zone": request.model_egress_zone,
            "budget": clamped_budget.to_dict(),
        }
