"""Read-only environment diagnostic CLI: ``python -m jiuwenswarm.genesis_env.doctor``."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Sequence
from urllib.parse import urlsplit

from jiuwenswarm.genesis_env.bridge import build_no_proxy_value, derive_compat_env
from jiuwenswarm.genesis_env.loader import is_upstream_host, load_genesis_environment
from jiuwenswarm.genesis_env.schema import (
    BLOCKED_PUBLIC_HUB_HOSTS,
    BLOCKED_PUBLIC_REMOTE_CONFIG_HOSTS,
    LOOPBACK_HOSTS,
    GenesisEnvironment,
)


def inspect_environment(env: GenesisEnvironment | None = None) -> dict[str, Any]:
    """Produce a structured diagnostic report and detect private-mode public leaks."""
    resolved = env or load_genesis_environment(refresh=True)
    issues: list[str] = list(resolved.validation_errors)
    warnings: list[str] = []

    if resolved.is_private or resolved.network.private_hub_lock or not resolved.network.allow_public_egress:
        for name, value in resolved.endpoints.to_dict().items():
            if not value or value == "about:blank":
                continue
            host = (urlsplit(value).hostname or "").strip().lower()
            if (
                host in BLOCKED_PUBLIC_HUB_HOSTS
                or host in BLOCKED_PUBLIC_REMOTE_CONFIG_HOSTS
                or is_upstream_host(host)
            ):
                issues.append(f"PUBLIC_HOST_DETECTED:{name}={host}")
        for host_rule in resolved.effective_download_hosts:
            if is_upstream_host(host_rule):
                issues.append(f"PUBLIC_DOWNLOAD_HOST_DETECTED:{host_rule}")

    if resolved.is_private and resolved.has_packaged_env and not resolved.base_url:
        for ep_name in ("auth_issuer", "platform_base_url", "hub_base_url"):
            ep_val = getattr(resolved.endpoints, ep_name, "")
            ep_host = (urlsplit(ep_val).hostname or "").strip().lower()
            if ep_host in LOOPBACK_HOSTS:
                warnings.append(f"PRIVATE_LOOPBACK_ENDPOINT_WARNING:{ep_name}={ep_val}")

    compat = {} if issues else derive_compat_env(resolved, materialize_ca=False)
    report: dict[str, Any] = {
        "ok": len(issues) == 0,
        "issues": issues,
        "warnings": warnings,
        "environment": resolved.to_diagnostic_dict(),
        "compat_env_preview": {
            key: compat[key]
            for key in sorted(compat)
            if key not in {"SSL_CERT_FILE", "REQUESTS_CA_BUNDLE"}
        },
        "no_proxy_preview": build_no_proxy_value(resolved) if resolved.network.bypass_proxy_for_genesis else "",
    }
    return report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m jiuwenswarm.genesis_env.doctor",
        description="Inspect effective WorkPal Genesis environment and private-deployment isolation.",
    )
    parser.add_argument("--json", action="store_true", help="Output machine-readable JSON.")
    args = parser.parse_args(argv)

    report = inspect_environment()
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        env_info = report["environment"]
        print(f"Environment : {env_info['environment_name'] or '(unnamed)'}")
        print(f"Mode        : {env_info['deployment_mode']} (locked={env_info['config_locked']}, managed={env_info['managed_locked']})")
        print(f"Base URL    : {env_info['base_url'] or '(none)'}")
        print(f"Fingerprint : {env_info['environment_fingerprint']}")
        print("Endpoints   :")
        for key, val in env_info["endpoints"].items():
            src = env_info["field_sources"].get(key, "-")
            print(f"  - {key}: {val or '(disabled)'} [{src}]")
        print(f"Download OK : {', '.join(env_info['effective_download_hosts']) or '(none)'}")
        print(f"Status      : {'OK' if report['ok'] else 'FAILED'}")
        if report["issues"]:
            print("Issues      :")
            for issue in report["issues"]:
                print(f"  ! {issue}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
