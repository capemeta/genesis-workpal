"""Host-owned admission requirements for local Workbench runs."""

from dataclasses import dataclass
from typing import Any

from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.task_planning import TaskIntent, digest
from jiuwenswarm.genesis_workbench.verification import TaskContract


@dataclass(frozen=True)
class RunRequirements:
    """Keep the exact user intent and the executable plan distinct from a result."""

    kind: str
    intent_digest: str
    definition_digest: str
    goals: tuple[str, ...]
    contract_digest: str | None = None
    trial: dict[str, Any] | None = None
    plan_digest: str | None = None
    step_order: tuple[tuple[str, str], ...] = ()

    @staticmethod
    def order(steps: list[dict]) -> tuple[tuple[str, str], ...]:
        return tuple((str(step.get("step_id") or f"step_{i+1:02d}"), step["op"]) for i, step in enumerate(steps))

    @classmethod
    def workflow(cls, task: str, params: dict, revision: str, steps: list[dict], origin: str | None):
        return cls(
            "workflow", digest([task, params, origin]), revision,
            tuple(digest([index, step]) for index, step in enumerate(steps)),
            step_order=cls.order(steps),
        )

    @classmethod
    def data(
        cls, prompt: str, intent: TaskIntent, binding: str, contract: TaskContract | None, provider: str | None,
        trial: dict[str, Any] | None = None,
    ) -> "RunRequirements":
        original = digest([prompt, intent.model_dump(exclude_none=True)])
        expected = digest(contract.model_dump(exclude_none=True)) if contract else None
        plan = digest([binding, original, expected, provider, trial])
        definition = plan
        if trial is not None:
            pin = trial["pin"]
            definition = pin["flow_ref"]["definition_digest"]
            if not contract or [row["kind"] for row in pin["coverage"]] != [goal.kind for goal in intent.goals]:
                raise WorkbenchError(409, "WORKBENCH_REQUIREMENTS_UNMET", "Incomplete workflow")
        return cls(
            "data", original, definition,
            tuple(digest([index, goal.model_dump(exclude_none=True)]) for index, goal in enumerate(intent.goals)),
            expected, trial, plan,
        )

    def manifest(self, binding: dict[str, str]) -> dict[str, Any]:
        if not self.goals:
            raise WorkbenchError(409, "WORKBENCH_REQUIREMENTS_UNMET", "Missing required goals")
        return {
            "version": 1, "kind": self.kind, "binding_digest": digest(binding),
            "intent_digest": self.intent_digest, "definition_digest": self.definition_digest,
            "goals": list(self.goals), "contract_digest": self.contract_digest,
            **({"step_order": [list(item) for item in self.step_order]} if self.step_order else {}),
            **({"trial": self.trial, "plan_digest": self.plan_digest} if self.trial else {}),
        }

    def validate_receipt(self, receipt: dict, turn_id: str, intent: TaskIntent) -> None:
        """Reject empty, unrelated or downgraded receipts before they reach a terminal event."""
        if (self.kind != "data" or not self.goals or receipt.get("turn_id") != turn_id
                or receipt.get("intent_digest") != self.intent_digest
                or receipt.get("contract_digest") != self.contract_digest
                or self.trial and receipt.get("flow_pin_digest") != digest(self.trial["pin"])
                or receipt.get("missing") != []
                or receipt.get("status") != ("verified" if self.contract_digest else "observed")
                or receipt.get("goals") != [goal.quote for goal in intent.goals]
                or tuple(digest([i, goal.model_dump(exclude_none=True)]) for i, goal in enumerate(intent.goals)) != self.goals
                or self.contract_digest and (
                    digest(receipt.get("contract")) != self.contract_digest or not receipt.get("sources")
                    or len(receipt.get("facts", [])) != len(intent.metrics) + bool(intent.comparisons)
                )):
            raise WorkbenchError(409, "WORKBENCH_EVIDENCE_CHANGED", "Unmatched execution receipt")


# The planner classifies requests. Only this finite set of host operations can be
# delegated to the tool-using model. Data operations are dispatched by execute_data.
_READ = {
    "browser_snapshot": "inspect_page", "workbench_inspect_page": "inspect_page",
    # No raw page images or computer-control tools in a model's delegated surface.
    "workbench_list_page_links": "inspect_page",
    "workbench_ocr_image_attachment": "read_attachment",
}
_NAVIGATE = {
    "browser_navigate": "navigate", "browser_navigate_back": "go_back",
    "browser_wait_for": "wait", "workbench_open_tab": "switch_tab",
    "workbench_follow_link": "navigate", "workbench_list_read_targets": "inspect_page",
    "workbench_request_human_handoff": "inspect_page",
}
_ACTION = {
    "browser_click": "click", "browser_type": "fill", "browser_press_key": "click",
    "browser_select_option": "fill", "browser_scroll": "inspect_page",
    "workbench_frame_click": "click", "workbench_propose_fill_plan": "fill",
    "workbench_inspect_target_form": "fill", "workbench_request_human_handoff": "inspect_page",
}


_COMPUTE_AND_DELIVER = {
    "workbench_inspect_dataset": "inspect_page",
    "workbench_analyze_dataset": "read_api_data",
    "workbench_query_datasets": "read_api_data",
    "workbench_reconcile_datasets": "read_api_data",
    "workbench_render_chart": "read_api_data",
    "workbench_generate_word_report": "read_api_data",
    "workbench_generate_ppt_report": "read_api_data",
    "workbench_generate_reconciliation_reports": "read_api_data",
    "workbench_deliver_file": "inspect_page",
}


_TAB_DELEGATE_READ = {
    "browser_snapshot": "inspect_page",
    "workbench_inspect_page": "inspect_page",
    "workbench_list_page_links": "inspect_page",
    "workbench_list_apis": "inspect_page",
    "workbench_read_visible_table": "inspect_page",
    "workbench_capture_api_dataset": "read_api_data",
    "workbench_inspect_dataset": "inspect_page",
    "workbench_inspect_target_form": "fill",
}
_TAB_DELEGATE_NAV = {
    "workbench_navigate_menu": "navigate",
    "browser_click": "click",
    "browser_wait_for": "wait",
    "workbench_frame_click": "click",
}
# Explicitly forbidden on route="tab_delegate" (physical max_depth == 1 & Q-02 no silent writes):
# workbench_delegate_tab_task, workbench_open_tab, workbench_switch_target,
# workbench_propose_fill_plan, browser_type, browser_fill_form, browser_select_option,
# workbench_deliver_file, workbench_export_excel.


def permitted_tools(
    permissions: frozenset[str], *, guided: bool, knowledge: bool, route: str | None = None,
    callable_flows: bool = False, has_fill_target: bool = False,
    allow_tab_delegation: bool = False, ceiling: int | None = None,
    allow_external_data_tools: bool = False,
) -> set[str]:
    """Intersect declared local permissions with a route, never with untrusted tool descriptions."""
    if route == "tab_delegate":
        allowed = {name for name, permission in _TAB_DELEGATE_READ.items() if permission in permissions}
        if knowledge:
            allowed.add("search_workbench_knowledge")
        if guided and (ceiling is None or ceiling > 0):
            allowed.update(name for name, permission in _TAB_DELEGATE_NAV.items() if permission in permissions)
        # Never expose form inspection if ceiling == 0 (pure read-only ceiling)
        if ceiling == 0:
            allowed.discard("workbench_inspect_target_form")
        return allowed
    if route == "multi_source":
        allowed = {name for name, permission in _COMPUTE_AND_DELIVER.items() if permission in permissions}
        if "export_excel" in permissions:
            allowed.add("workbench_export_excel")
        if knowledge:
            allowed.add("search_workbench_knowledge")
        if has_fill_target and guided and "fill" in permissions:
            allowed.add("workbench_propose_fill_plan")
        if allow_tab_delegation and "inspect_page" in permissions:
            allowed.add("workbench_delegate_tab_task")
        return allowed
    if route not in {None, "general", "action", "navigation", "skill"}:
        return set()
    allowed = {name for name, permission in _READ.items() if permission in permissions}
    if route == "action" and "inspect_page" in permissions:
        allowed.update({"workbench_inspect_dataset", "workbench_list_datasets"})
        if allow_tab_delegation:
            allowed.add("workbench_delegate_tab_task")
    if (route is None or route == "action") and allow_external_data_tools:
        if "read_api_data" in permissions:
            allowed.add("workbench_capture_api_dataset")
        if "inspect_page" in permissions:
            allowed.add("workbench_capture_visible_table")
        allowed.update(name for name, permission in _COMPUTE_AND_DELIVER.items() if permission in permissions)
        if "export_excel" in permissions:
            allowed.add("workbench_export_excel")
    if route == "general" and allow_tab_delegation and "inspect_page" in permissions:
        allowed.add("workbench_delegate_tab_task")
    if knowledge:
        allowed.add("search_workbench_knowledge")
    if route in {None, "skill", "action", "general"} and permissions:
        allowed.add("workbench_invoke_saved_flow")
    # Compute/deliver tools are only opened on the skill route when authorized saved flows can feed datasets.
    if route is None or (route == "skill" and callable_flows):
        allowed.update(name for name, permission in _COMPUTE_AND_DELIVER.items() if permission in permissions)
        if "export_excel" in permissions:
            allowed.add("workbench_export_excel")
    if guided:
        if route in {None, "navigation", "action"}:
            allowed.update(name for name, permission in _NAVIGATE.items() if permission in permissions)
        if route in {None, "action"}:
            allowed.update(name for name, permission in _ACTION.items() if permission in permissions)
        if route in {None, "skill"} and permissions:
            allowed.add("run_workbench_automation_skill")
    return allowed
