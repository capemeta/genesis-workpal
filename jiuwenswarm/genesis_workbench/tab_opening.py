"""Turn-scoped authorization and native Workbench tab opening receipts."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import ipaddress
import re
from urllib.parse import urlsplit
import uuid

from pydantic import BaseModel, ConfigDict, Field

from jiuwenswarm.genesis_workbench.errors import WorkbenchError

TAB_ID_PATTERN = r"^tab_[a-f0-9]{32}$"
_URL_RE = re.compile(r"https?://[^\s<>\x22\x27`，。；！？、“”‘’（）【】]+", re.IGNORECASE)
_NUMERIC_HOST_RE = re.compile(r"^(?:0x[0-9a-f]+|[0-9]+)(?:\.(?:0x[0-9a-f]+|[0-9]+))*$", re.IGNORECASE)


def explicit_web_urls(prompt: str) -> dict[str, str]:
    """Return the literal user-provided addresses eligible for isolated tabs."""
    urls = {}
    for match in _URL_RE.finditer(prompt):
        raw = match.group().rstrip(".,;!)]")
        if len(raw) > 2048 or "\\" in raw:
            continue
        try:
            parts = urlsplit(raw)
            if parts.scheme.lower() not in {"http", "https"} or parts.username is not None or parts.password is not None:
                continue
            host = (parts.hostname or "").encode("idna").decode("ascii").lower()
            host = host.rstrip(".")
            if (
                not host or "%" in host or host == "localhost" or host.endswith(".localhost")
                or host in {"metadata", "metadata.google.internal"}
            ):
                continue
            try:
                address = ipaddress.ip_address(host)
            except ValueError:
                address = None
                if _NUMERIC_HOST_RE.fullmatch(host):
                    continue
            if address is not None and (
                address.is_loopback or address.is_link_local or address.is_unspecified
                or address.is_multicast or address.is_reserved
            ):
                continue
            port = parts.port
            if port is not None and not 1 <= port <= 65535:
                continue
            default_port = 443 if parts.scheme.lower() == "https" else 80
            normalized_port = f":{port}" if port is not None and port != default_port else ""
            origin = f"{parts.scheme.lower()}://{host}{normalized_port}"
            urls[raw] = origin
        except ValueError:
            continue
        if len(urls) == 4:
            break
    return urls


class TabOpenReceipt(BaseModel):
    """Reply from the desktop renderer after handling a particular open request."""

    model_config = ConfigDict(extra="forbid")

    wb_session_id: str = Field(min_length=1, max_length=80)
    turn_id: str = Field(pattern=r"^wbt_[a-f0-9]{12}$")
    opening_id: str = Field(pattern=r"^wbo_[a-f0-9]{32}$")
    tab_id: str | None = Field(default=None, pattern=TAB_ID_PATTERN)
    error: str | None = Field(default=None, pattern=r"^(TAB_OPEN_FAILED|AMBIGUOUS_TAB|DESKTOP_REQUIRED)$")


@dataclass(frozen=True)
class PendingTabOpen:
    turn_id: str
    opening_id: str
    future: asyncio.Future[TabOpenReceipt]

    @classmethod
    def create(cls, turn_id: str) -> PendingTabOpen:
        return cls(turn_id, f"wbo_{uuid.uuid4().hex}", asyncio.get_running_loop().create_future())

    def resolve(self, receipt: TabOpenReceipt) -> bool:
        if self.future.done() or (receipt.turn_id, receipt.opening_id) != (self.turn_id, self.opening_id):
            return False
        if (receipt.tab_id is None) == (receipt.error is None):
            raise WorkbenchError(400, "INVALID_TAB_RECEIPT", "工作台打开回执必须包含标签或错误。")
        self.future.set_result(receipt)
        return True
