# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Run a frozen bundle check without initializing the user's workspace."""

import argparse
import logging
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory


def run_frozen_script(
    executable: Path,
    script: Path,
    label: str,
    *,
    environment: dict[str, str] | None = None,
    gateway_log_dir: str = "logs",
) -> int:
    """Launch the actual frozen executable with a private, migration-free workspace."""
    # Preserve interpreter symlinks for source probes using a virtual environment.
    executable = Path(os.path.abspath(executable))
    script = script.resolve()
    if not script.is_file():
        raise FileNotFoundError(f"Missing frozen bundle verification script: {script}")
    env = dict(os.environ if environment is None else environment)
    with TemporaryDirectory(prefix="frozen-bundle-check-") as directory:
        root = Path(directory).resolve()
        (root / "config").mkdir()
        env.update({
            "JIUWENSWARM_DATA_DIR": str(root),
            "JIUWENSWARM_HOME": str(root),
            "AGENTOS_GATEWAY_LOG_DIR": str(root / gateway_log_dir),
            # The verifier has no legacy user data and does not start services.
            "JIUWENSWARM_RUNTIME_WORKSPACE_READY": "1",
        })
        result = subprocess.run(
            [str(executable), str(script)],
            cwd=root,
            env=env,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if result.returncode:
            logging.error("Frozen %s verification failed (exit %s)", label, result.returncode)
            for output in (result.stdout, result.stderr):
                if output:
                    logging.error("%s", output[-16000:])
            for log in sorted(root.rglob("*.log")):
                logging.error("%s", log.read_text(encoding="utf-8", errors="replace")[-16000:])
        else:
            logging.info("Frozen %s verification passed", label)
        return result.returncode


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--executable", required=True, type=Path)
    parser.add_argument("--script", required=True, type=Path)
    args = parser.parse_args()
    raise SystemExit(run_frozen_script(args.executable, args.script, args.script.stem))
