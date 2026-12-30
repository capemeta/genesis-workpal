"""Stage WorkPal environment and public trust anchors for all Electron builds."""

from __future__ import annotations

import json
from pathlib import Path
import re
import ssl
import sys


def bundle_environment(source: Path, destination: Path) -> None:
    """Bundle relative trust stores only. Absolute paths refer to the target machine."""
    data = json.loads(source.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("Genesis environment must be a JSON object")
    network = data.get("network", {})
    if not isinstance(network, dict):
        raise ValueError("Invalid Genesis network configuration")
    path = str(network.get("ca_bundle_path") or "").strip()
    if path and not Path(path).is_absolute():
        content = (source.parent / path).read_text(encoding="utf-8")
        certs = re.findall(r"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", content, re.S)
        if not certs or "PRIVATE KEY-----" in content:
            raise ValueError("Expected a public CA certificate bundle")
        for cert in certs:
            ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).load_verify_locations(cadata=cert)
        network["ca_bundle_path"] = "genesis-ca.pem"
        (destination / "genesis-ca.pem").write_text("\n".join(certs) + "\n", encoding="ascii")
    (destination / "genesis-env.required").write_text("1\n", encoding="ascii")
    (destination / "genesis-env.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    bundle_environment(Path(sys.argv[1]), Path(sys.argv[2]))
