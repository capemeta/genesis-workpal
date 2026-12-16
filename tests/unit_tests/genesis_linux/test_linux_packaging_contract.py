"""Contract tests for isolated Linux packaging assets and scripts."""

from __future__ import annotations

import ast
import re
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]
LINUX_PACKAGING_DIR = PROJECT_ROOT / "packaging" / "linux"


def _parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, raw_val = stripped.split("=", 1)
        values[key.strip()] = raw_val.strip().strip('"')
    return values


def test_linux_packaging_scripts_use_lf_line_endings() -> None:
    patterns = ("*.sh", "*.env", "*.tpl", "*.desktop", "postinst", "prerm", "constraints.txt")
    checked = 0
    for pattern in patterns:
        for path in LINUX_PACKAGING_DIR.rglob(pattern):
            raw = path.read_bytes()
            assert b"\r\n" not in raw, f"CRLF found in Linux packaging file: {path}"
            checked += 1
    assert checked >= 12


def test_linux_python_packaging_files_parse_cleanly() -> None:
    for rel in ("common/pyinstaller.spec", "common/rthook_linux_env.py"):
        source = (LINUX_PACKAGING_DIR / rel).read_text(encoding="utf-8")
        ast.parse(source, filename=rel)


def test_linux_target_profiles_define_expected_arches() -> None:
    expected = {
        "loongarch64-abi1": ("loongarch64", "loongarch64"),
        "loongarch64-abi2": ("loongarch64", "loong64"),
        "arm64": ("aarch64", "arm64"),
        "x86_64": ("x86_64", "amd64"),
    }
    for target_id, (uname_arch, deb_arch) in expected.items():
        target_dir = LINUX_PACKAGING_DIR / "targets" / target_id
        env_values = _parse_env_file(target_dir / "target.env")
        assert env_values["TARGET_ID"] == target_id
        assert env_values["UNAME_ARCH"] == uname_arch
        assert env_values["DEB_ARCH"] == deb_arch
        assert (target_dir / "constraints.txt").is_file()


def test_linux_payload_builder_copies_same_electron_shell_files_as_windows() -> None:
    win_script = (PROJECT_ROOT / "scripts" / "build-electron-exe.ps1").read_text(
        encoding="utf-8"
    )
    linux_script = (LINUX_PACKAGING_DIR / "common" / "build-payload.sh").read_text(
        encoding="utf-8"
    )
    win_cjs = set(
        re.findall(
            r'Copy-Item\s+-Path\s+\(Join-Path\s+\$DesktopDir\s+"([^"]+\.cjs)"\)',
            win_script,
        )
    )
    assert win_cjs, "Failed to parse Electron .cjs list from build-electron-exe.ps1"
    for filename in sorted(win_cjs):
        assert filename in linux_script, (
            f"packaging/linux/common/build-payload.sh is missing Electron shell file: {filename}"
        )
