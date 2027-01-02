"""Server-owned contract for a single, independently verified purchase entry form."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from .purchase_target import PurchaseTarget, require
from .task_planning import digest


def cents(value: str) -> int:
    require(isinstance(value, str) and re.fullmatch(r"(?:0|[1-9][0-9]{0,12})(?:\.[0-9]{1,2})?", value))
    whole, _, fraction = value.partition(".")
    total = int(whole) * 100 + int(fraction.ljust(2, "0"))
    require(total > 0)
    return total


@dataclass(frozen=True)
class PurchasePilot:
    """Only a trusted deployment can supply the read adapter and register an exact definition."""

    organization: str
    rule_version: str
    path: str
    target: PurchaseTarget
    order_field: str
    amount_field: str
    number_ref: str
    amount_ref: str
    namespace: str
    draft_id: str
    order_prefix: str = ""

    @property
    def signature(self) -> str:
        return digest([self.organization, self.rule_version, self.path, self.order_field, self.amount_field,
                       self.number_ref, self.amount_ref, self.namespace, self.draft_id,
                       self.target.endpoint, self.target.principal, self.target.grant, self.order_prefix])

    @property
    def form(self) -> dict[str, str]:
        return {"organization": self.organization, "path": self.path,
                "principal": self.target.principal, "grant": self.target.grant}

    def field_rules(self, origin: str, definition: str) -> dict:
        return {
            (self.namespace, origin, definition, step_id): {"effect": "local", "purchase": self.signature}
            for step_id in (self.order_field, self.amount_field)
        }

    def check_capabilities(self) -> None:
        capabilities = self.target.query({"org": self.organization, "id": "", "op": ""})
        require(capabilities.get("status") == "ready" and capabilities.get("currency") == "CNY")

    def check_rows(self, rows: dict, context: dict) -> None:
        require(context.get("draft_id") == self.draft_id and not context["inputs"])
        require(len(rows) <= 100)
        for key, row in rows.items():
            require(key.startswith(self.order_prefix) and re.fullmatch(r"[A-Z0-9][A-Z0-9-]{0,31}", key))
            require(row["fields"][self.number_ref] == key and len(row["raw"]) == 2)
            cents(row["fields"][self.amount_ref])

    def value_digest(self, fields: dict[str, str]) -> str:
        return digest([fields[self.number_ref], cents(fields[self.amount_ref])])

    def verify(self, request: dict[str, Any]) -> dict[str, Any]:
        from .automation_runner import _hmac_row_key

        phase = request["phase"]
        row = request.get("row")
        operation = request["operation_id"]
        require(phase in ("before", "after", "prior", "resolve"))
        require(phase == "before" or re.fullmatch(r"[a-f0-9]{32}", operation))
        record = self.target.query({
            "org": self.organization, "id": row["key"] if row else "", "op": operation,
        })
        require(isinstance(record, dict) and record.get("org") == self.organization and record.get("currency") == "CNY")
        key = record.get("id")
        proof = record.get("proof")
        version = record.get("version")
        require(isinstance(key, str) and _hmac_row_key(self.namespace, key) == request["key"])
        require(all(isinstance(v, str) and 0 < len(v.strip()) <= 128 for v in (version, proof)))
        state = record.get("status")
        if phase == "before":
            require(state == "absent" and not record.get("op") and not record.get("amount"))
            return {**request, "status": "ready", "proof": proof, "version": version}
        require(record.get("op") == operation and state in ("committed", "rejected"))
        amount = record.get("amount")
        fields = {self.number_ref: key, self.amount_ref: amount}
        require(self.value_digest(fields) == request["value"])
        if row:
            require(key == row["key"])
        if phase == "resolve":
            require(request["evidence_ref"] == proof)
        return {**request, "proof": proof, "version": version,
                "status": "confirmed" if state == "committed" else "rejected"}


def build_pilot(
    doc: dict, *, app_id: str, draft_id: str, origin: str, organization: str, rule_version: str,
    path: str, target: PurchaseTarget, namespace: str, order_prefix: str = "",
) -> PurchasePilot:
    """Validate the sealed definition before accepting any deployment-specific authority."""
    parts = urlsplit(origin)
    require(parts.hostname and not parts.username
            and (parts.scheme == "https" or (parts.scheme == "http" and parts.hostname == "127.0.0.1"))
            and not parts.path and not parts.fragment and not parts.query)
    require(isinstance(target, PurchaseTarget) and re.fullmatch(r"[A-Z0-9_-]{1,32}", organization)
            and re.fullmatch(r"[a-zA-Z0-9_.-]{1,48}", rule_version)
            and re.fullmatch(r"/[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*", path))
    target.validate(origin)
    body = doc["revision"]["definition"]
    steps = body["steps"]
    require(doc["catalog"]["app_id"] == app_id and not body["inputs"]
            and body["purpose"] == "automation" and doc["catalog"]["entry_page"]["path_prefix"] == path
            and len(steps) == 1 and steps[0]["op"] == "dataset.for_each")
    loop = steps[0]
    actions = loop["body"]
    require(len(actions) == 3 and [item["op"] for item in actions] == ["browser.fill", "browser.fill", "browser.click"]
            and actions[-1].get("mutating") is True and not loop.get("filter") and not loop.get("post_assert"))
    columns = doc["catalog"]["dataset_columns"]
    refs = [item["value_binding"]["ref"] for item in actions[:2]]
    require(len(columns) == 2 and set(refs) == set(columns) and loop["key_column_ref"] == refs[0]
            and all(columns[ref].get("header") for ref in refs)
            and columns[refs[0]]["header"] != columns[refs[1]]["header"]
            and all(item["value_binding"]["source"] == "row_field" for item in actions[:2]))
    for action, selector in zip(actions, ("#order", "#amount", "#submitOrder")):
        control = doc["catalog"]["targets"][action["target_ref"]]
        require(control["strategies"] == [{"by": "css_safe", "selector": selector}]
                and not control.get("frame_chain") and not control.get("within_ref") and control["cardinality"] == "one")
    return PurchasePilot(organization, rule_version, path, target, actions[0]["id"], actions[1]["id"],
                          refs[0], refs[1], namespace, draft_id, order_prefix)


def register(
    execution, *, app_id: str, agent_id: str, draft_id: str, origin: str, organization: str,
    rule_version: str, path: str, target: PurchaseTarget, workspace,
) -> PurchasePilot:
    """Bind the business verifier to one reviewed, two-field form, never to a client-supplied rule."""
    from .automation_runner import WriteContract
    from .task_drafts import DraftStore
    from .task_lifecycle import Lifecycle

    scope = execution.draft_binding(app_id, agent_id, "guided_auto", strict_catalog=True)
    store = DraftStore(workspace, scope)
    Lifecycle(store, execution).require("design")
    agent = execution.agent_for(agent_id)
    require(origin in execution.strict_origins_for(app_id, agent))
    doc, ref, head = store.load_automation_document(draft_id)
    require(head["current"] == draft_id)
    pilot = build_pilot(doc, app_id=app_id, draft_id=draft_id, origin=origin, organization=organization,
                        rule_version=rule_version, path=path, target=target, namespace=store.namespace)
    pilot.check_capabilities()
    definition = ref["definition_digest"]
    for (_, _, _, step_id), rule in pilot.field_rules(origin, definition).items():
        execution.register_automation_field_rule(
            namespace=store.namespace, origin=origin, definition_digest=definition, step_id=step_id, rule=rule,
        )
    execution.register_automation_write_contract(
        owner=scope["owner"], app_id=app_id, origin=origin, definition_digest=definition,
        contract=WriteContract("purchase.create", pilot.verify, pilot),
    )
    return pilot
