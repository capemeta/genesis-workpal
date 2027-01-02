"""Read the optional server-managed purchase binding. No client can supply this configuration."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .errors import WorkbenchError
from .purchase_pilot import PurchasePilot, build_pilot
from .purchase_target import PurchaseTarget, _unique, require


def _read_file(variable: str) -> str:
    path = Path(os.environ.get(variable, ""))
    require(path.is_absolute())
    try:
        require(stat.S_ISREG(path.stat().st_mode))
        with path.open("rb") as handle:
            raw = handle.read(8193)
        require(0 < len(raw) <= 8192)
        return raw.decode("utf-8")
    except (OSError, ValueError):
        raise WorkbenchError(409, "WORKBENCH_PURCHASE_UNVERIFIED", "Purchase configuration unavailable") from None


class PurchaseDeployment(BaseModel):
    """One explicitly authorized deployment, scoped to a single reviewed draft."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, str_min_length=1, str_max_length=512)

    owner: str
    app_id: str
    agent_id: str
    draft_id: str
    origin: str
    path: str
    organization: str
    rule_version: str
    endpoint: str
    principal: str
    grant: str
    order_prefix: str = Field(pattern=r"^[A-Z0-9][A-Z0-9-]{0,31}$")

    @classmethod
    def load(cls) -> PurchaseDeployment | None:
        if not os.environ.get("WORKPAL_PURCHASE_BINDING_FILE"):
            return None
        try:
            raw = _read_file("WORKPAL_PURCHASE_BINDING_FILE")
            return cls.model_validate(json.loads(raw, object_pairs_hook=_unique))
        except (ValueError, ValidationError, RecursionError):
            raise WorkbenchError(409, "WORKBENCH_PURCHASE_UNVERIFIED", "Invalid purchase binding") from None

    def read_token(self) -> str:
        require(self.load() == self)
        return _read_file("WORKPAL_PURCHASE_TOKEN_FILE").rstrip("\r\n")

    def bind(self, scope: dict, namespace: str, origin: str, draft_id: str, doc: dict) -> PurchasePilot | None:
        if (scope["mode"] != "guided_auto" or scope["owner"] != self.owner or scope["app_id"] != self.app_id
                or scope["agent_id"] != self.agent_id or origin != self.origin or draft_id != self.draft_id):
            return None
        return build_pilot(
            doc, app_id=self.app_id, draft_id=draft_id, origin=origin, organization=self.organization,
            rule_version=self.rule_version, path=self.path, namespace=namespace, order_prefix=self.order_prefix,
            target=PurchaseTarget(self.endpoint, self.principal, self.grant, self.read_token),
        )
