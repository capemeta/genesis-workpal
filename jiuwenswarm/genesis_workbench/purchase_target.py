"""Trusted, read-only HTTP boundary for one procurement principal and grant."""

from __future__ import annotations

import json
import re
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import httpx

from .errors import WorkbenchError


def require(ok: Any) -> None:
    if not ok:
        raise WorkbenchError(409, "WORKBENCH_PURCHASE_UNVERIFIED", "Purchase entry cannot be verified")


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    values = dict(pairs)
    require(len(values) == len(pairs))
    return values


@dataclass(frozen=True)
class PurchaseTarget:
    """Deployment-owned endpoint. Tokens stay outside drafts, manifests and host requests."""

    endpoint: str
    principal: str
    grant: str
    read_token: Callable[[], str] = field(repr=False)

    def validate(self, origin: str) -> None:
        try:
            url = urlsplit(self.endpoint)
            site = urlsplit(origin)
            verify_origin = httpx.URL(self.endpoint)
            form_origin = httpx.URL(origin)
        except (ValueError, httpx.InvalidURL):
            raise WorkbenchError(409, "WORKBENCH_PURCHASE_UNVERIFIED", "Invalid purchase endpoint") from None
        require(url.hostname and not url.username and not url.password and not url.query and not url.fragment
                and url.path == "/v1/purchase/verify" and self.endpoint == url.geturl()
                and (url.scheme == "https" or (url.scheme == site.scheme == "http"
                     and url.hostname == site.hostname == "127.0.0.1"))
                and verify_origin.copy_with(path="/") != form_origin.copy_with(path="/"))
        require(callable(self.read_token) and all(
            isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", v) for v in (self.principal, self.grant)
        ))

    def query(self, request: dict[str, str]) -> dict[str, Any]:
        nonce = uuid.uuid4().hex
        payload = {**request, "nonce": nonce, "principal": self.principal, "grant": self.grant}
        try:
            token = self.read_token()
        except Exception:
            raise WorkbenchError(409, "WORKBENCH_PURCHASE_UNVERIFIED", "Purchase credentials unavailable") from None
        try:
            require(isinstance(token, str) and re.fullmatch(r"[A-Za-z0-9._~+/=-]{1,4096}", token))
            deadline = time.monotonic() + 3
            with httpx.stream(
                "POST", self.endpoint, json=payload, headers={
                    "Authorization": "Bearer " + token, "Accept": "application/json", "Accept-Encoding": "identity",
                    "Cache-Control": "no-store",
                }, timeout=2.0, follow_redirects=False, trust_env=False,
            ) as response:
                require(response.status_code == 200 and response.headers.get("content-type", "").split(";")[0]
                        == "application/json" and response.headers.get("content-encoding", "identity") == "identity")
                raw = bytearray()
                for chunk in response.iter_raw():
                    require(time.monotonic() < deadline and len(raw) + len(chunk) <= 8192)
                    raw.extend(chunk)
            result = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        except (httpx.HTTPError, ValueError, OSError, RecursionError):
            raise WorkbenchError(409, "WORKBENCH_PURCHASE_UNVERIFIED", "Purchase lookup failed") from None
        require(isinstance(result, dict) and all(
            result.get(key) == payload[key] for key in ("nonce", "principal", "grant", "org")
        ))
        require(result.get("contract") == "purchase.v1" and result.get("unique_key") == "org,id"
                and result.get("field_effect") == "local" and result.get("can_read") is True
                and type(result.get("can_write")) is bool)
        if result.get("status") == "rejected":
            require(result.get("no_effect") is True)
        if not request["op"]:
            require(result["can_write"] and result.get("id") == request["id"])
        return result
