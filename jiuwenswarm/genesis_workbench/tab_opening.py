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


def validate_open_url(raw: str) -> tuple[str, str] | None:
    """Validate and normalize a single HTTP(S) address eligible for an isolated tab."""
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if not cleaned or len(cleaned) > 2048 or "\\" in cleaned or any(ch.isspace() for ch in cleaned):
        return None
    try:
        parts = urlsplit(cleaned)
        scheme = parts.scheme.lower()
        if scheme not in {"http", "https"} or parts.username is not None or parts.password is not None:
            return None
        host = (parts.hostname or "").encode("idna").decode("ascii").lower().rstrip(".")
        if (
            not host
            or "%" in host
            or host == "localhost"
            or host.endswith(".localhost")
            or host in {"metadata", "metadata.google.internal"}
        ):
            return None
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            address = None
            if _NUMERIC_HOST_RE.fullmatch(host):
                return None
        if address is not None and (
            address.is_loopback
            or address.is_link_local
            or address.is_unspecified
            or address.is_multicast
            or address.is_reserved
        ):
            return None
        port = parts.port
        if port is not None and not 1 <= port <= 65535:
            return None
        default_port = 443 if scheme == "https" else 80
        normalized_port = f":{port}" if port is not None and port != default_port else ""
        host_for_origin = f"[{host}]" if ":" in host else host
        origin = f"{scheme}://{host_for_origin}{normalized_port}"
        return cleaned, origin
    except ValueError:
        return None


def compatible_temporary_origins(origin: str) -> list[str]:
    """Return the primary origin plus safe canonical www./HTTPS redirect siblings."""
    origins = [origin]
    try:
        parts = urlsplit(origin)
        scheme = parts.scheme.lower()
        host = (parts.hostname or "").lower()
        if not host or parts.port is not None:
            return origins
        try:
            ipaddress.ip_address(host)
            return origins
        except ValueError:
            pass
        if "." not in host:
            return origins
        if scheme == "http":
            https_same = f"https://{host}"
            if https_same not in origins:
                origins.append(https_same)
        sibling_host = host[4:] if host.startswith("www.") else f"www.{host}"
        sibling_origin = f"https://{sibling_host}"
        if sibling_origin not in origins:
            origins.append(sibling_origin)
    except ValueError:
        return origins
    return origins


def explicit_web_urls(prompt: str) -> dict[str, str]:
    """Return the literal user-provided addresses eligible for isolated tabs."""
    urls: dict[str, str] = {}
    for match in _URL_RE.finditer(prompt):
        raw = match.group().rstrip(".,;!)]")
        validated = validate_open_url(raw)
        if validated is None:
            continue
        cleaned, origin = validated
        urls[cleaned] = origin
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
