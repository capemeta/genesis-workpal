from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
LINUX_RELEASE_SCRIPT = ROOT / "packaging" / "linux" / "release" / "build-release.sh"
WINDOWS_RELEASE_SCRIPT = ROOT / "scripts" / "build-workpal-release.ps1"


def test_linux_release_script_is_lf_and_only_enables_first_phase_target() -> None:
    raw = LINUX_RELEASE_SCRIPT.read_bytes()
    assert b"\r\n" not in raw
    text = raw.decode("utf-8")
    assert 'TARGET="loongarch64-abi1"' in text
    assert 'TARGET}" != "loongarch64-abi1"' in text
    assert "workpal_release.py" in text
    assert "WORKPAL_INSTALL_DESCRIPTION_DIR" in text
    assert "loongarch64-abi2" not in text


def test_linux_packaging_includes_update_module_and_identity_material() -> None:
    payload = (ROOT / "packaging" / "linux" / "common" / "build-payload.sh").read_text(encoding="utf-8")
    assert "workpal_updates" in payload
    assert "WORKPAL_INSTALL_DESCRIPTION_DIR" in payload
    assert "resources/app/workpal-update/install-description.json" in payload
    deb = (ROOT / "packaging" / "linux" / "packagers" / "deb" / "build-deb.sh").read_text(encoding="utf-8")
    assert 'PACKAGE_VERSION="${WORKPAL_NATIVE_VERSION:-${BUILD_VERSION}}"' in deb
    assert "workpal_${PACKAGE_VERSION}_" in deb
    assert "s|@VERSION@|${PACKAGE_VERSION}|g" in deb


def test_linux_payload_copies_workpal_updates_directory() -> None:
    payload = (ROOT / "packaging" / "linux" / "common" / "build-payload.sh").read_text(encoding="utf-8")
    assert 'cp -a "${DESKTOP_DIR}/workpal_updates" "${APP_DIR}/workpal_updates"' in payload


def _powershell() -> str | None:
    for candidate in ("powershell", "pwsh"):
        found = shutil.which(candidate)
        if found:
            return found
    return None


@pytest.mark.skipif(_powershell() is None, reason="Windows PowerShell is required")
def test_windows_formal_entry_refuses_build_without_real_signing_certificate(tmp_path: Path) -> None:
    shell = _powershell()
    assert shell is not None
    env = {
        "SYSTEMROOT": r"C:\Windows",
        "PATH": r"C:\Windows\System32;C:\Windows\System32\WindowsPowerShell\v1.0",
        "TEMP": str(tmp_path),
        "TMP": str(tmp_path),
    }
    release_dir = tmp_path / "release-out"
    result = subprocess.run(
        [
            shell, "-NoProfile", "-ExecutionPolicy", "Bypass",
            "-File", str(WINDOWS_RELEASE_SCRIPT),
            "-Edition", "personal",
            "-BuildNo", "230",
            "-AppId", "workpal-personal-example",
            "-SigningCertificateThumbprint", "0000000000000000000000000000000000000000",
            "-OutDir", str(release_dir),
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=90,
    )
    combined = f"{result.stdout}\n{result.stderr}"
    assert result.returncode != 0, combined
    assert "not available" in combined or "refused" in combined.lower()
    assert not release_dir.exists()


def test_windows_formal_entry_requires_signing_material_before_build() -> None:
    text = WINDOWS_RELEASE_SCRIPT.read_text(encoding="utf-8")
    assert "RequireCodeSigning" in text
    assert "Write-Warning" in text
    assert "advisory" in text
    assert "A release metadata signing key is required" in text
    assert "Test fixture signing keys cannot be used" in text
    assert "Get-AuthenticodeSignature" in text
    assert "ShellVersionInfo" in text
    assert "-RequireSigning" in text
    assert "-NoSign" in text
    assert "-WorkpalInstallDescriptionDir" in text


def test_local_windows_test_entry_remains_unsigned_capable() -> None:
    batch = (ROOT / "build-win.bat").read_text(encoding="utf-8", errors="replace")
    assert "-NoSign" in batch

def test_windows_packaging_includes_update_module_and_release_identity_inputs() -> None:
    script = (ROOT / "scripts" / "build-electron-exe.ps1").read_text(encoding="utf-8-sig")
    assert "WorkpalInstallDescriptionDir" in script
    assert "WorkpalNativeVersion" in script
    assert 'Copy-Item -Path $WorkpalUpdatesSrc -Destination (Join-Path $AppDir "workpal_updates")' in script
    for name in ("index.cjs", "identity.cjs", "service.cjs", "ipc.cjs", "package.json"):
        assert f'workpal_updates\{name}' in script
    for name in ("install-description.json", "install-description.sig.json", "trust.json"):
        assert f"workpal-update\{name}" in script

