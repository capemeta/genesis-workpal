"""Unified AI-callable flow registry, prompt descriptor, and cross-system confirmation proposals.

Exposes user-saved `ObservedRecipe` (data collection/statistics) and `AutomationDraft` (page actions/forms)
as bounded, strictly authorized, parameter-typed callable functions for multi-system LLM orchestration.

Security invariants:
- Strictly scoped by `(owner_key, authorized read_targets, open tabs)`.
- Data recipes return a local `dataset_id` (`ds_*`) + schema summary ONLY (zero bulk raw rows into LLM).
- Write / prefill / cross-system A->B automation flows NEVER mutate pages blindly: they persist a
  session-scoped mapping proposal (`wfp_*`) and emit `ui.flow_proposal` for preview only.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import re
from typing import Any, Literal
from uuid import uuid4

from .batch_store import atomic
from .datasets import build_field_catalog, load_dataset, sensitive_field
from .errors import WorkbenchError
from .models import utc_now_iso
from .observed_recipes import ObservedRecipe, ObservedRecipeStore
from .resume_ticket import check_cross_app_write_boundary
from .task_drafts import DraftStore
from .task_planning import digest

_PROPOSAL_ID_RE = re.compile(r"^wfp_[0-9a-f]{16}$")
_SENSITIVE_NUM_RE = re.compile(r"\d{7,}")
_MAX_EXPOSED_FLOWS = 24
_MAX_PROPOSAL_SAMPLES = 3


def _mask_sample(raw: Any, *, field_name: str = "") -> str:
    text = re.sub(r"\s+", " ", str(raw if raw is not None else "")).strip()[:60]
    if not text:
        return ""
    if field_name and sensitive_field(field_name):
        return "***"
    return _SENSITIVE_NUM_RE.sub(lambda m: f"{m.group(0)[:3]}****{m.group(0)[-4:]}", text)


@dataclass(frozen=True)
class CallableFlowInput:
    ref: str
    label: str
    required: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {"ref": self.ref, "label": self.label, "required": self.required}


@dataclass(frozen=True)
class CallableFlowEntry:
    flow_id: str
    kind: Literal["data_recipe", "automation_flow"]
    app_id: str
    app_name: str
    tab_id: str
    ref_id: str
    name: str
    description: str = ""
    task_id: str = ""
    risk_tier: str = "readonly"
    inputs: tuple[CallableFlowInput, ...] = ()
    has_batch_loop: bool = False
    definition_digest: str = ""
    revision: int | None = None
    activation_id: str | None = None
    menu_path: tuple[str, ...] = ()
    metric_labels: tuple[str, ...] = ()
    deliverables: tuple[str, ...] = ()
    field_labels: dict[str, str] = field(default_factory=dict)

    @property
    def requires_confirmation(self) -> bool:
        return self.kind == "automation_flow" and (
            self.risk_tier != "readonly" or self.has_batch_loop or (bool(self.inputs) and not self.activation_id)
        )

    def to_prompt_dict(self) -> dict[str, Any]:
        base: dict[str, Any] = {
            "flow_id": self.flow_id,
            "kind": self.kind,
            "app_id": self.app_id,
            "app_name": self.app_name or self.app_id,
            "tab_id": self.tab_id,
            "name": self.name,
        }
        if self.description:
            base["description"] = self.description
        if self.kind == "data_recipe":
            if self.menu_path:
                base["menu_path"] = list(self.menu_path)
            if self.metric_labels:
                base["summary"] = list(self.metric_labels)
            base["output"] = "dataset_id (ds_*) + schema + row_count"
        else:
            if self.activation_id:
                base["output"] = (
                    "Verified local text read. Pass flow_id and inputs.match_text from the user's current request. "
                    "The value must be the entire request or its only quoted text. Ask for it if missing. "
                    "The text must match the selected field. Returns run_id and status."
                    if self.inputs else "Verified local text read. Pass only flow_id. Returns run_id and status."
                )
            base["risk_tier"] = self.risk_tier
            base["requires_confirmation"] = self.requires_confirmation
            if self.requires_confirmation:
                base["proposal_actions"] = ["check_mapping"]
            if self.has_batch_loop:
                base["has_batch_loop"] = True
            if self.inputs:
                base["inputs"] = [item.to_dict() for item in self.inputs]
        return base


def _extract_automation_inputs_and_loop(view: dict[str, Any]) -> tuple[list[CallableFlowInput], bool]:
    """Read authoritative effective inputs and loop usage via `analyze_automation_dependencies` (G5-02/G5-04)."""
    from jiuwenswarm.genesis_workbench.automation_dependencies import analyze_automation_dependencies

    analysis = analyze_automation_dependencies(view)
    fields = [
        CallableFlowInput(
            ref=str(item["ref"]),
            label=str(item["label"]),
            required=bool(item["required"]),
        )
        for item in analysis.effective_inputs
        if item.get("referenced") or item.get("status") == "unused_preserved"
    ]
    return fields, analysis.has_batch_loop


def discover_callable_flows(
    workspace: Path,
    *,
    owner_key: str,
    read_targets: dict[str, list[str]],
    read_target_tabs: dict[str, str],
    app_titles: dict[str, str] | None = None,
    draft_bindings_by_app: dict[str, dict[str, Any]] | None = None,
) -> list[CallableFlowEntry]:
    """Discover all AI-callable saved data recipes and automation flows for currently authorized open apps."""
    if not owner_key or not read_targets:
        return []
    titles = app_titles or {}
    # Map each authorized app_id to its active tab_id (preferring the first matching open tab).
    tab_by_app: dict[str, str] = {}
    for tab_id, target_app in read_target_tabs.items():
        if target_app and target_app in read_targets and target_app not in tab_by_app:
            tab_by_app[target_app] = tab_id

    entries: list[CallableFlowEntry] = []
    for target_app, tab_id in tab_by_app.items():
        if len(entries) >= _MAX_EXPOSED_FLOWS:
            break
        app_name = str(titles.get(target_app) or target_app).strip()[:80]
        # 1. Observed data recipes
        try:
            recipe_store = ObservedRecipeStore(workspace, owner_key=owner_key, app_id=target_app)
            for recipe in recipe_store.list_recipes():
                if len(entries) >= _MAX_EXPOSED_FLOWS:
                    break
                if not recipe.ai_callable:
                    continue
                summary = recipe.to_summary_dict()
                entries.append(
                    CallableFlowEntry(
                        flow_id=f"recipe:{target_app}:{recipe.recipe_id}",
                        kind="data_recipe",
                        app_id=target_app,
                        app_name=recipe.app_name or app_name,
                        tab_id=tab_id,
                        ref_id=recipe.recipe_id,
                        name=recipe.name,
                        description=recipe.ai_description,
                        risk_tier="readonly",
                        menu_path=tuple(recipe.menu_path),
                        metric_labels=tuple(summary.get("metric_labels") or []),
                        deliverables=tuple(recipe.deliverables),
                        field_labels=dict(recipe.field_labels),
                    ),
                )
        except WorkbenchError:
            pass

        # 2. Automation flows (Definition v2.1)
        binding = (draft_bindings_by_app or {}).get(target_app)
        if isinstance(binding, dict):
            try:
                draft_store = DraftStore(workspace, binding)
                seen_tasks: set[str] = set()
                for draft, _plan, _head in draft_store.catalog():
                    if len(entries) >= _MAX_EXPOSED_FLOWS:
                        break
                    if draft.get("purpose") != "automation" or draft.get("status") != "draft":
                        continue
                    if (draft.get("catalog") or {}).get("recording_blocked"):
                        continue
                    summary = draft.get("summary") if isinstance(draft.get("summary"), dict) else {}
                    draft_id = str(draft.get("draft_id") or "")
                    flow_ref = draft.get("flow_ref") if isinstance(draft.get("flow_ref"), dict) else {}
                    task_id = str(flow_ref.get("task_id") or "")
                    # `catalog()` may yield both current and active revisions; expose the editable current one once.
                    if not draft_id or not task_id or task_id in seen_tasks or draft.get("editable") is False:
                        continue
                    seen_tasks.add(task_id)
                    if summary.get("ai_callable") is False:
                        continue
                    experience = draft["catalog"].get("experience")
                    activation = _head["activation_id"] if experience else None
                    if experience:
                        from .experience import verify_source

                        try:
                            verify_source(draft_store, experience)
                        except WorkbenchError:
                            continue
                        if not activation or experience["origin"] not in read_targets[target_app]:
                            continue
                    inputs, has_batch_loop = _extract_automation_inputs_and_loop(draft)
                    entries.append(
                        CallableFlowEntry(
                            flow_id=f"flow:{target_app}:{draft_id}" + (f":{activation}" if activation else ""),
                            kind="automation_flow",
                            app_id=target_app,
                            app_name=app_name,
                            tab_id=tab_id,
                            ref_id=draft_id,
                            task_id=task_id,
                            name=str(summary.get("name") or task_id or draft_id)[:60],
                            description=str(summary.get("ai_description") or "")[:240],
                            risk_tier=str(summary.get("risk_tier") or "prefill"),
                            inputs=tuple(inputs),
                            has_batch_loop=has_batch_loop,
                            definition_digest=str(flow_ref.get("definition_digest") or ""),
                            revision=(int(flow_ref["revision"]) if flow_ref.get("revision") is not None else None),
                            activation_id=activation,
                        ),
                    )
            except WorkbenchError:
                pass

    return entries


def bind_automation_call(entry: CallableFlowEntry, store: DraftStore, execution, binding: dict, origins: list[str]):
    """Recheck cached discovery against live grants and the exact publication on every read."""
    from .experience import projection, verify_source
    from .task_lifecycle import Lifecycle

    def current() -> dict:
        scope = execution.draft_binding(entry.app_id, binding["agent_id"], binding["mode"], strict_catalog=True)
        if scope != binding or scope["owner"] != store.owner or scope["app_id"] != entry.app_id:
            raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "Application authorization changed")
        Lifecycle(store, execution).require("design")
        doc, ref, head = store.load_automation_document(entry.ref_id)
        experience = projection(doc)
        if experience:
            verify_source(store, experience)
            allowed = (head["active"] == entry.ref_id and bool(entry.activation_id)
                       and entry.activation_id == head["activation_id"] and experience["origin"] in origins)
        else:
            allowed = doc["revision"]["definition"]["policy"].get("ai_callable") is not False
        if (not allowed or head["current"] != entry.ref_id or ref["task_id"] != entry.task_id
                or ref["revision"] != entry.revision or ref["definition_digest"] != entry.definition_digest):
            raise WorkbenchError(409, "WORKBENCH_EXPERIENCE_CHANGED", "Publication changed")
        return doc

    document = current()
    return document, lambda: current() == document


def format_callable_flows_section(entries: list[CallableFlowEntry]) -> str:
    """Format a compact, unambiguous tool-orchestration section for WorkbenchContextRail."""
    if not entries:
        return ""
    lines: list[str] = [
        "## 已沉淀的可调用业务流程（支持单系统复用与跨系统编排）",
        "以下流程由用户在当前已打开的应用中沉淀并允许 AI 调用。遇到匹配或跨系统组合任务时，优先通过 `workbench_invoke_saved_flow` 调用它们，而不是从零摸索页面：",
        "- **数据取数流程（`kind=data_recipe`）**：调用后零幻觉全量采集目标应用数据，直接返回本地 `dataset_id`（`ds_*`）、列名和条数（不向对话暴露明细）。跨系统汇总/对比时，可依次调用系统 A、系统 B 的取数流程拿到 `ds_1`、`ds_2`，再调用 `workbench_query_datasets` / `workbench_analyze_dataset` / `workbench_reconcile_datasets` 及 Word/Excel/PPT 工具完成交付。",
        "- **已发布的只读经验**：按条目要求传流程号及用户明确提供的核对值。缺少核对值时先询问，禁止从页面反推。只返回运行号和状态。",
        "- **页面操作/录入流程（`kind=automation_flow`）**：",
        "  - 单条录入：传 `flow_id` + `inputs`（键必须使用下方 `inputs[].ref`）；",
        "  - 跨系统 A→B 批量录入：先调用系统 A 取数流程得到 `source_dataset_id`（`ds_*`），再调用系统 B 录入流程并传 `source_dataset_id` + `field_mapping`（格式 `{\"<目标 input ref>\": \"<源数据集列名>\"}`）；",
        "  - 生成映射提案时返回 `status=preview_only`。只说明字段对应与条数，提示用户在卡片检查映射。"
        "检查覆盖全部记录，未试跑、未派发。严禁声称已执行或绕过卡片操作页面。",
    ]
    for item in entries[:_MAX_EXPOSED_FLOWS]:
        lines.append(f"- `{json.dumps(item.to_prompt_dict(), ensure_ascii=False)}`")
    return "\n".join(lines)


def build_proposal_from_dataset(
    *,
    session_dir: Path,
    owner_key: str,
    entry: CallableFlowEntry,
    source_dataset_id: str | None,
    field_mapping: dict[str, str] | None,
    inputs: dict[str, Any] | None,
    source_app_name: str = "",
    expected_origin: str = "",
    agent_id: str = "",
) -> dict[str, Any]:
    """Validate inputs or dataset field_mapping and construct a desensitized confirmation proposal."""
    input_by_ref = {item.ref: item for item in entry.inputs}
    clean_mapping: dict[str, str] = {}
    clean_inputs: dict[str, str] = {}
    source_row_count = 0
    source_digest = None
    sample_preview: list[dict[str, str]] = []
    mode: Literal["single", "batch_from_dataset"] = "single"

    if source_dataset_id:
        if entry.has_batch_loop:
            raise WorkbenchError(
                409,
                "WORKBENCH_BATCH_FLOW_REQUIRES_STUDIO",
                "该流程已内置循环结构，不支持再按源数据集逐行外层循环执行；请在流程工作台打开执行，或选择单条录入流程进行跨系统批量映射。",
            )
        mode = "batch_from_dataset"
        meta, records = load_dataset(session_dir, source_dataset_id)
        check_cross_app_write_boundary(
            source_app_ids=[str(meta.get("source_app_id") or "")],
            target_app_id=entry.app_id,
        )
        if not records:
            raise WorkbenchError(409, "WORKBENCH_DATASET_EMPTY", "源数据集为空，无法发起批量录入")
        source_row_count = len(records)
        source_digest = meta.get("records_sha256")
        catalog = build_field_catalog(records, metadata=meta, max_depth=4, max_fields=120, scan_limit=100)
        available_cols = {item["path"] for item in catalog if isinstance(item.get("path"), str)}
        if not isinstance(field_mapping, dict) or not field_mapping:
            raise WorkbenchError(400, "WORKBENCH_MAPPING_REQUIRED", "请先提供目标字段与源数据列的对应关系（field_mapping）")
        for target_ref, src_col in field_mapping.items():
            ref_clean = str(target_ref or "").strip()
            col_clean = str(src_col or "").strip()
            if input_by_ref and ref_clean not in input_by_ref:
                raise WorkbenchError(400, "WORKBENCH_INVALID_INPUT_REF", f"目标流程不存在参数：{ref_clean}")
            if not col_clean or col_clean not in available_cols:
                raise WorkbenchError(400, "WORKBENCH_UNKNOWN_SOURCE_COLUMN", f"源数据集中不存在字段：{col_clean}")
            clean_mapping[ref_clean] = col_clean
        missing_req = [item.label for item in entry.inputs if item.required and item.ref not in clean_mapping]
        if missing_req:
            raise WorkbenchError(
                400,
                "WORKBENCH_MISSING_REQUIRED_MAPPING",
                f"缺少必填参数映射：{'、'.join(missing_req)}",
            )
        for row in records[:_MAX_PROPOSAL_SAMPLES]:
            preview_row: dict[str, str] = {}
            for ref, col in clean_mapping.items():
                val = _read_dotted_value(row, col)
                label = input_by_ref[ref].label if ref in input_by_ref else ref
                preview_row[label] = _mask_sample(val, field_name=col or ref)
            sample_preview.append(preview_row)
    else:
        raw_inputs = inputs if isinstance(inputs, dict) else {}
        for ref, val in raw_inputs.items():
            ref_clean = str(ref or "").strip()
            if input_by_ref and ref_clean not in input_by_ref:
                continue
            clean_inputs[ref_clean] = str(val if val is not None else "").strip()[:240]
        missing_req = [item.label for item in entry.inputs if item.required and not clean_inputs.get(item.ref)]
        if missing_req:
            raise WorkbenchError(
                400,
                "WORKBENCH_MISSING_REQUIRED_INPUT",
                f"缺少必填参数：{'、'.join(missing_req)}",
            )

    mapping_display = [
        {
            "target_ref": ref,
            "target_label": input_by_ref[ref].label if ref in input_by_ref else ref,
            "source_column": col,
        }
        for ref, col in clean_mapping.items()
    ]
    input_display = [
        {
            "ref": ref,
            "label": input_by_ref[ref].label if ref in input_by_ref else ref,
            "value_preview": _mask_sample(val, field_name=ref),
        }
        for ref, val in clean_inputs.items()
    ]
    proposal_id = f"wfp_{uuid4().hex[:16]}"
    return {
        "proposal_id": proposal_id,
        "owner_key": owner_key,
        "agent_id": agent_id,
        "flow_id": entry.flow_id,
        "draft_id": entry.ref_id,
        "task_id": entry.task_id,
        "flow_definition_digest": entry.definition_digest,
        "flow_revision": entry.revision,
        "flow_name": entry.name,
        "app_id": entry.app_id,
        "app_name": entry.app_name,
        "tab_id": entry.tab_id,
        "expected_origin": str(expected_origin or "").strip(),
        "risk_tier": entry.risk_tier,
        "has_batch_loop": entry.has_batch_loop,
        "mode": mode,
        "inputs": clean_inputs,
        "input_display": input_display,
        "source_dataset_id": source_dataset_id,
        "source_app_name": source_app_name,
        "source_row_count": source_row_count,
        "source_records_sha256": source_digest,
        "field_mapping": clean_mapping,
        "mapping_display": mapping_display,
        "sample_preview": sample_preview,
        "created_at": utc_now_iso(),
    }


def _read_dotted_value(row: dict[str, Any], path: str) -> Any:
    if path in row:
        return row[path]
    cur: Any = row
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return ""
    return cur


def _mapped_row(row: dict[str, Any], field_mapping: dict[str, str]) -> dict[str, str]:
    mapped: dict[str, str] = {}
    for ref, col in field_mapping.items():
        value = _read_dotted_value(row, col)
        if value is None:
            mapped[ref] = ""
        elif isinstance(value, bool):
            mapped[ref] = "true" if value else "false"
        else:
            mapped[ref] = str(value).strip()
    return mapped


def extract_mapped_rows_from_dataset(
    session_dir: Path,
    dataset_id: str,
    field_mapping: dict[str, str],
    *,
    limit: int | None = None,
) -> list[dict[str, str]]:
    """Materialize mapped `{input_ref: str_value}` rows locally without passing raw rows through LLM."""
    _, records = load_dataset(session_dir, dataset_id)
    cap = len(records) if limit is None else max(1, min(int(limit), len(records)))
    out: list[dict[str, str]] = []
    for row in records[:cap]:
        if not isinstance(row, dict):
            continue
        out.append(_mapped_row(row, field_mapping))
    return out


class CallableFlowProposalStore:
    """Session-local tamper-evident store for pending cross-system flow execution proposals."""

    def __init__(self, session_dir: Path) -> None:
        self.root = session_dir.resolve() / "flow_proposals"
        if self.root.resolve() != self.root:
            raise WorkbenchError(403, "INVALID_PROPOSAL_STORAGE", "提案存储路径无效")

    def _path(self, proposal_id: str) -> Path:
        if not isinstance(proposal_id, str) or not _PROPOSAL_ID_RE.fullmatch(proposal_id):
            raise WorkbenchError(400, "INVALID_PROPOSAL_ID", "执行确认单标识无效")
        return self.root / f"{proposal_id}.json"

    def save(self, proposal: dict[str, Any]) -> dict[str, Any]:
        self.root.mkdir(parents=True, exist_ok=True)
        proposal_id = str(proposal["proposal_id"])
        signed = {**proposal, "digest": digest(proposal)}
        atomic(self._path(proposal_id), json.dumps(signed, ensure_ascii=False, indent=2).encode("utf-8"))
        return signed

    def load(self, proposal_id: str, *, owner_key: str) -> dict[str, Any]:
        path = self._path(proposal_id)
        if not path.is_file():
            raise WorkbenchError(404, "WORKBENCH_PROPOSAL_NOT_FOUND", "执行确认单不存在或已过期")
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise WorkbenchError(409, "WORKBENCH_PROPOSAL_INVALID", "执行确认单已损坏") from exc
        if not isinstance(raw, dict):
            raise WorkbenchError(409, "WORKBENCH_PROPOSAL_INVALID", "执行确认单格式无效")
        stored_digest = raw.get("digest")
        unsigned = {k: v for k, v in raw.items() if k != "digest"}
        if stored_digest != digest(unsigned):
            raise WorkbenchError(409, "WORKBENCH_PROPOSAL_TAMPERED", "执行确认单校验失败")
        if raw.get("owner_key") != owner_key:
            raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "当前账号无权执行该确认单")
        return unsigned

    @staticmethod
    def public_card_payload(proposal: dict[str, Any]) -> dict[str, Any]:
        """Expose the mapping preview without private inputs or execution authority."""
        return {
            "proposal_id": proposal["proposal_id"],
            "available_actions": ["check_mapping"],
            "execution_blocker": "preview_only",
            "flow_id": proposal["flow_id"],
            "draft_id": proposal["draft_id"],
            "task_id": proposal["task_id"],
            "flow_name": proposal["flow_name"],
            "app_id": proposal["app_id"],
            "app_name": proposal["app_name"],
            "tab_id": proposal["tab_id"],
            "risk_tier": proposal["risk_tier"],
            "has_batch_loop": bool(proposal.get("has_batch_loop")),
            "mode": proposal["mode"],
            "input_display": proposal.get("input_display") or [],
            "source_dataset_id": proposal.get("source_dataset_id"),
            "source_app_name": proposal.get("source_app_name") or "",
            "source_row_count": int(proposal.get("source_row_count") or 0),
            "mapping_display": proposal.get("mapping_display") or [],
            "sample_preview": proposal.get("sample_preview") or [],
            "created_at": proposal.get("created_at") or "",
        }


def _required_input_refs_from_doc(doc: dict[str, Any]) -> list[str]:
    from jiuwenswarm.genesis_workbench.automation_dependencies import analyze_automation_dependencies

    analysis = analyze_automation_dependencies(doc)
    return [
        str(item["ref"])
        for item in analysis.effective_inputs
        if item.get("required") and (item.get("referenced") or item.get("status") == "unused_preserved")
    ]


def evaluate_proposal_preview(
    *,
    session_dir: Path,
    proposal: dict[str, Any],
    doc: dict[str, Any],
    execution_mode: str,
    sample_limit: int,
) -> dict[str, Any]:
    """Validate proposal version binding & mappings/inputs and produce an honest preview summary."""
    flow_ref = (doc.get("revision") or {}).get("flow_ref") if isinstance(doc.get("revision"), dict) else {}
    prop_digest = str(proposal.get("flow_definition_digest") or "").strip()
    doc_digest = str((flow_ref or {}).get("definition_digest") or "").strip()
    if prop_digest and prop_digest != doc_digest:
        raise WorkbenchError(
            409,
            "WORKBENCH_PROPOSAL_STALE",
            "目标流程定义已修订，当前映射提案已失效，请重新生成提案",
        )
    prop_rev = proposal.get("flow_revision")
    doc_rev = (flow_ref or {}).get("revision")
    if prop_rev is not None and prop_rev != doc_rev:
        raise WorkbenchError(
            409,
            "WORKBENCH_PROPOSAL_STALE",
            "目标流程版本已变更，当前映射提案已失效，请重新生成提案",
        )
    required_refs = _required_input_refs_from_doc(doc)
    mode = proposal["mode"]
    if mode == "single":
        total = 1
        rows = (proposal["inputs"],)
    elif mode == "batch_from_dataset":
        metadata, records = load_dataset(session_dir, proposal["source_dataset_id"])
        total = len(records)
        if total < 1:
            raise WorkbenchError(409, "WORKBENCH_DATASET_EMPTY", "源数据集为空")
        if total != proposal["source_row_count"] or (
            proposal.get("source_records_sha256") and proposal["source_records_sha256"] != metadata.get("records_sha256")
        ):
            raise WorkbenchError(409, "WORKBENCH_PROPOSAL_STALE", "源记录已变化，请重新生成提案")
        check_cross_app_write_boundary(
            source_app_ids=[str(metadata.get("source_app_id") or "")],
            target_app_id=proposal["app_id"],
        )
        rows = (_mapped_row(row, proposal["field_mapping"]) for row in records)
    else:
        raise WorkbenchError(400, "INVALID_PROPOSAL_REQUEST", "提案类型无效")

    # Row numbers refer to the original dataset. Keep only bounded diagnostics, never field values.
    failed_count = 0
    mapping_failed_indices: list[int] = []
    missing_refs: set[str] = set()
    for index, values in enumerate(rows, 1):
        missing = [ref for ref in required_refs if not str(values.get(ref) or "").strip()]
        if missing:
            failed_count += 1
            missing_refs.update(missing)
            if len(mapping_failed_indices) < 20:
                mapping_failed_indices.append(index)

    trial_rows = min(total, sample_limit)
    scope_rows = trial_rows if execution_mode == "sample_trial" else total
    not_started = max(0, total - failed_count)
    summary = {
        "prior_confirmed": 0,
        "succeeded": 0,
        "skipped_condition": 0,
        "failed": failed_count,
        "uncertain": 0,
        "unknown_outcome": 0,
        "not_started": not_started,
    }
    return {
        "ok": False,
        "proposal_id": proposal["proposal_id"],
        "mode": mode,
        "execution_mode": "dry_run",
        "status": "failed" if failed_count == total else "paused",
        "stop_reason": (
            "WORKBENCH_MISSING_REQUIRED_MAPPING" if failed_count > 0 else "WORKBENCH_WRITE_CONFIRMATION_REQUIRED"
        ),
        "total_rows": total,
        "scope_rows": scope_rows,
        "processed_rows": 0,
        "succeeded_rows": 0,
        "failed_rows": failed_count,
        "mapping_failed_rows": failed_count,
        "available_actions": ["check_mapping"],
        "execution_blocker": "preview_only",
        "mapping_checked_rows": total,
        "mapping_valid": failed_count == 0,
        "proposed_trial_rows": trial_rows,
        "dispatched_rows": 0,
        "mapping_failed_indices": mapping_failed_indices,
        "mapping_indices_truncated": failed_count > len(mapping_failed_indices),
        "missing_required_refs": [ref for ref in required_refs if ref in missing_refs],
        "not_started": not_started,
        "outcome_summary": summary,
        "waiting_human": False,
        "human_instruction": None,
    }


class CallableProposalBatchRunner:
    """Durable parent-level coordinator for protected callable-flow proposal execution (A34).

    Validates all row mappings before starting any child, persists parent admission keyed by
    `request_id` for idempotent refresh/replay, stops immediately on wait/fail/cancel/unknown,
    and maintains mutually exclusive section 3.2 outcome counts.
    """

    def __init__(self, state_dir: Path) -> None:
        self.root = state_dir.resolve() / "proposal_runs"
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, request_id: str) -> Path:
        if not isinstance(request_id, str) or not re.fullmatch(r"^[A-Za-z0-9_-]{8,80}$", request_id):
            raise WorkbenchError(400, "INVALID_REQUEST_ID", "提案请求标识无效")
        return self.root / f"{request_id}.json"

    def get_snapshot(self, request_id: str) -> dict[str, Any] | None:
        path = self._path(request_id)
        if not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def execute(
        self,
        *,
        request_id: str,
        session_dir: Path,
        proposal: dict[str, Any],
        doc: dict[str, Any],
        execution_mode: Literal["sample_trial", "execute"],
        sample_limit: int,
        run_child: Any,
        prior_confirmed: int = 0,
    ) -> dict[str, Any]:
        existing = self.get_snapshot(request_id)
        if existing is not None:
            if existing.get("proposal_id") != proposal["proposal_id"] or existing.get("execution_mode") != execution_mode:
                raise WorkbenchError(409, "WORKBENCH_REQUEST_CONFLICT", "相同请求标识绑定了不同的提案参数")
            return {**existing, "replayed": True}

        preview = evaluate_proposal_preview(
            session_dir=session_dir,
            proposal=proposal,
            doc=doc,
            execution_mode=execution_mode,
            sample_limit=sample_limit,
        )
        scope_rows = preview["scope_rows"]
        total_rows = preview["total_rows"]
        if preview["mapping_failed_rows"] > 0:
            record = {
                **preview,
                "request_id": request_id,
                "execution_mode": execution_mode,
                "child_runs": [],
            }
            atomic(self._path(request_id), json.dumps(record, ensure_ascii=False, indent=2).encode("utf-8"))
            return record

        if proposal["mode"] == "single":
            rows_inputs = [dict(proposal.get("inputs") or {})]
        else:
            rows_inputs = extract_mapped_rows_from_dataset(
                session_dir,
                str(proposal["source_dataset_id"]),
                dict(proposal.get("field_mapping") or {}),
                limit=scope_rows,
            )

        summary = {
            "prior_confirmed": max(0, int(prior_confirmed)),
            "succeeded": 0,
            "skipped_condition": 0,
            "failed": 0,
            "uncertain": 0,
            "unknown_outcome": 0,
            "not_started": scope_rows,
        }
        child_runs: list[dict[str, Any]] = []
        status = "completed"
        stop_reason: str | None = None
        waiting_human = False
        human_instruction: str | None = None

        for idx, row_inputs in enumerate(rows_inputs):
            child_req_id = f"{request_id[:60]}_r{idx + 1}"
            try:
                res = run_child(index=idx, inputs=row_inputs, request_id=child_req_id)
            except Exception:
                summary["not_started"] -= 1
                summary["unknown_outcome"] += 1
                status = "paused"
                stop_reason = "DISPATCH_EXCEPTION"
                child_runs.append({"index": idx, "request_id": child_req_id, "status": "paused", "stop_reason": stop_reason})
                break

            c_status = str(res.get("status") or "failed")
            c_reason = res.get("stop_reason")
            child_runs.append({
                "index": idx,
                "request_id": child_req_id,
                "run_id": res.get("run_id"),
                "status": c_status,
                "stop_reason": c_reason,
            })
            summary["not_started"] -= 1
            if c_status == "completed":
                summary["succeeded"] += 1
                continue
            if c_status == "waiting_human":
                summary["uncertain"] += 1
                status = "waiting_human"
                stop_reason = c_reason or "WAITING_HUMAN"
                waiting_human = True
                human_instruction = res.get("human_instruction")
                break
            if c_status == "aborted":
                summary["uncertain"] += 1
                status = "aborted"
                stop_reason = c_reason or "MASK_ABORTED"
                break
            if c_status == "paused" or (res.get("counters") or {}).get("unknown_outcome"):
                summary["unknown_outcome"] += 1
                status = "paused"
                stop_reason = c_reason or "ROW_VERIFICATION_UNAVAILABLE"
                break
            summary["failed"] += 1
            status = "failed"
            stop_reason = c_reason or "CHILD_RUN_FAILED"
            break

        processed = scope_rows - summary["not_started"]
        ok_all = (
            status == "completed"
            and summary["succeeded"] == scope_rows
            and summary["not_started"] == 0
            and summary["failed"] == 0
            and summary["uncertain"] == 0
            and summary["unknown_outcome"] == 0
        )
        record = {
            "ok": ok_all,
            "request_id": request_id,
            "proposal_id": proposal["proposal_id"],
            "mode": proposal["mode"],
            "execution_mode": execution_mode,
            "status": status,
            "stop_reason": stop_reason,
            "total_rows": total_rows,
            "scope_rows": scope_rows,
            "processed_rows": processed,
            "succeeded_rows": summary["succeeded"],
            "failed_rows": summary["failed"],
            "not_started": summary["not_started"],
            "outcome_summary": summary,
            "waiting_human": waiting_human,
            "human_instruction": human_instruction,
            "child_runs": child_runs,
        }
        atomic(self._path(request_id), json.dumps(record, ensure_ascii=False, indent=2).encode("utf-8"))
        return record
