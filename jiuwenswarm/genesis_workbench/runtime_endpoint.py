"""Resolve the local AgentServer HTTP listener for Workbench requests."""

from jiuwenswarm.common.config import get_config


def resolve_workbench_runtime_base() -> str:
    # The WebSocket listener's file bridge does not serve the Workbench HTTP routes.
    from jiuwenswarm.server.agent_http_server import resolve_http_server_settings

    enabled, host, port = resolve_http_server_settings(config_section=get_config().get("http_server"))
    if not 1 <= port <= 65535:
        return ""
    if not enabled:
        return f"http://127.0.0.1:{port}"
    if host in {"::", "::1"}:
        return f"http://[::1]:{port}"
    if host in {"127.0.0.1", "0.0.0.0", "localhost"}:
        return f"http://127.0.0.1:{port}"
    return ""
