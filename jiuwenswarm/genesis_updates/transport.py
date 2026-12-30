"""Network boundary shared by WorkPal release checks and artifact downloads."""

from __future__ import annotations

from typing import Any
import urllib.request

from jiuwenswarm.genesis_env.bridge import is_trusted_genesis_endpoint
from jiuwenswarm.genesis_env.loader import load_genesis_environment


class _NoUpdateRedirects(urllib.request.HTTPRedirectHandler):
    """Never forward credentials or download tickets to a redirect target."""

    def redirect_request(
        self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str,
    ) -> None:
        return None


def require_update_target(url: str) -> None:
    """Reject stale or cross-environment update targets in private deployments."""
    env = load_genesis_environment(strict=True)
    if env.is_private and not is_trusted_genesis_endpoint(url, kind="update", env=env):
        raise ValueError("UNTRUSTED_UPDATE_ENDPOINT")


def open_update_request(request: urllib.request.Request, *, timeout: float) -> Any:
    """Send a single request with no automatic redirects, including HTTP 30x."""
    require_update_target(request.full_url)
    return urllib.request.build_opener(_NoUpdateRedirects()).open(request, timeout=timeout)
