"""P0-5 龙芯银河麒麟 APT 本机约束与受限仓库校验（不修改系统源/文件，不提权）。"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping


@dataclass(frozen=True)
class KylinHostFacts:
    model: str
    uname_machine: str
    distribution: str
    release: str
    sp: str
    release_id: str
    abi: str
    dpkg_arch: str
    elf_interpreter: str
    glibc: str
    glibcxx: str
    cpu_features: tuple[str, ...]


def _version_tuple(value: str) -> tuple[int, ...]:
    parts = re.findall(r"\d+", value or "")
    return tuple(int(part) for part in parts) if parts else (0,)


def validate_kylin_host(facts: KylinHostFacts) -> tuple[bool, str]:
    if "3a6000" not in (facts.model or "").lower():
        return False, "HOST_MODEL_UNVERIFIED"
    if (facts.uname_machine or "").lower() != "loongarch64":
        return False, "ARCH_MISMATCH"
    if facts.abi != "abi1" or facts.dpkg_arch != "loongarch64":
        return False, "ABI_MISMATCH"
    if (
        (facts.distribution or "").lower() != "kylin-desktop"
        or (facts.release or "").lower() != "v10"
        or (facts.sp or "").lower() != "sp1"
        or str(facts.release_id) != "2403"
    ):
        return False, "PLATFORM_UNVERIFIED"
    if facts.elf_interpreter != "/lib64/ld.so.1":
        return False, "PLATFORM_UNVERIFIED"
    if _version_tuple(facts.glibc) < (2, 28) or _version_tuple(facts.glibcxx) < (3, 4, 25):
        return False, "PLATFORM_UNVERIFIED"
    if "lsx" not in {feature.lower() for feature in facts.cpu_features}:
        return False, "PLATFORM_UNVERIFIED"
    return True, ""


def compare_deb_versions(left: str, right: str) -> int:
    """Debian dpkg 版本比较子集：epoch、upstream、revision、~ 排序。"""
    def split_version(value: str) -> tuple[int, str, str]:
        text = value.strip()
        epoch = 0
        if ":" in text:
            epoch_text, text = text.split(":", 1)
            epoch = int(epoch_text) if epoch_text.isdigit() else 0
        if "-" in text:
            upstream, revision = text.rsplit("-", 1)
        else:
            upstream, revision = text, ""
        return epoch, upstream, revision

    def order_char(char: str) -> int:
        if char == "~":
            return -1
        if not char:
            return 0
        if char.isdigit():
            return 0
        if char.isalpha():
            return ord(char)
        return ord(char) + 256

    def compare_part(a: str, b: str) -> int:
        i = j = 0
        while i < len(a) or j < len(b):
            while (i < len(a) and not a[i].isdigit()) or (j < len(b) and not b[j].isdigit()):
                ca = a[i] if i < len(a) and not a[i].isdigit() else ""
                cb = b[j] if j < len(b) and not b[j].isdigit() else ""
                oa, ob = order_char(ca), order_char(cb)
                if oa != ob:
                    return -1 if oa < ob else 1
                if ca:
                    i += 1
                if cb:
                    j += 1
            # 比较数字段（去前导 0）
            start_i = i
            while i < len(a) and a[i].isdigit():
                i += 1
            start_j = j
            while j < len(b) and b[j].isdigit():
                j += 1
            na = a[start_i:i].lstrip("0") or "0"
            nb = b[start_j:j].lstrip("0") or "0"
            if len(na) != len(nb):
                return -1 if len(na) < len(nb) else 1
            if na != nb:
                return -1 if na < nb else 1
        return 0

    le, lu, lr = split_version(left)
    re_, ru, rr = split_version(right)
    if le != re_:
        return -1 if le < re_ else 1
    upstream_cmp = compare_part(lu, ru)
    if upstream_cmp != 0:
        return upstream_cmp
    return compare_part(lr, rr)


def parse_apt_sources_uris(text: str) -> list[str]:
    uris: list[str] = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("deb "):
            parts = line.split()
            if len(parts) >= 2:
                if parts[1].startswith("["):
                    if len(parts) >= 3:
                        uris.append(parts[2])
                else:
                    uris.append(parts[1])
        elif line.startswith("URIs:"):
            uri = line.split(":", 1)[1].strip()
            if uri:
                uris.append(uri)
    return uris


def evaluate_local_apt_state(
    facts: KylinHostFacts,
    *,
    current_version: str,
    candidate_version: str | None,
    sources_text: str,
    expected_uri: str,
    dpkg_locked: bool = False,
    index_expired: bool = False,
) -> dict[str, Any]:
    valid, reason = validate_kylin_host(facts)
    if not valid:
        return {"action": "show_recovery", "reason": reason, "allowed": False}
    if dpkg_locked:
        return {"action": "show_recovery", "reason": "DPKG_LOCKED", "allowed": False}
    uris = [uri.rstrip("/") for uri in parse_apt_sources_uris(sources_text)]
    expected = expected_uri.rstrip("/")
    matching = [uri for uri in uris if uri == expected]
    if not matching:
        return {"action": "show_recovery", "reason": "SOURCE_NOT_CONFIGURED", "allowed": False}
    if len(set(uris)) > 1:
        return {"action": "show_recovery", "reason": "MULTIPLE_SOURCES", "allowed": False}
    if index_expired:
        return {"action": "show_recovery", "reason": "INDEX_EXPIRED", "allowed": False}
    if not candidate_version:
        return {"action": "show_recovery", "reason": "NO_CANDIDATE", "allowed": False}
    if compare_deb_versions(candidate_version, current_version) <= 0:
        return {"action": "none", "reason": "UP_TO_DATE", "allowed": True}
    return {
        "action": "use_package_manager",
        "reason": "UPDATE_AVAILABLE",
        "allowed": True,
        "candidate_version": candidate_version,
    }


def parse_release_sha256(release_text: str) -> dict[str, str]:
    entries: dict[str, str] = {}
    in_sha256 = False
    for raw in (release_text or "").splitlines():
        if raw.startswith("SHA256:"):
            in_sha256 = True
            continue
        if in_sha256:
            if not raw.strip():
                break
            parts = raw.split()
            if len(parts) >= 3:
                entries[parts[2]] = parts[0]
    return entries


def verify_apt_release_index(
    release_text: str,
    *,
    suite: str,
    component: str,
    arch: str,
    packages_path: str,
    packages_bytes: bytes,
) -> tuple[bool, str]:
    if f"Suite: {suite}" not in (release_text or "") and f"Codename: {suite}" not in (release_text or ""):
        return False, "RELEASE_SUITE_MISMATCH"
    if f"Architectures: {arch}" not in (release_text or ""):
        return False, "RELEASE_ARCH_MISMATCH"
    expected_relative = f"{component}/binary-{arch}/Packages"
    entries = parse_release_sha256(release_text)
    if packages_path not in entries and expected_relative not in entries:
        return False, "RELEASE_PACKAGE_ENTRY_MISSING"
    expected_digest = entries.get(packages_path) or entries.get(expected_relative)
    if hashlib.sha256(packages_bytes).hexdigest() != expected_digest:
        return False, "PACKAGE_INDEX_DIGEST_MISMATCH"
    return True, ""


def verify_inrelease_signature(
    inrelease_path: str | Path,
    keyring_path: str | Path,
    *,
    gpg_runner: Callable[[list[str]], Any] | None = None,
) -> tuple[bool, str]:
    """调用系统 gpg 校验 InRelease；本模块不生成/保存密钥，也不修改 APT 源。"""
    args = [
        "gpg", "--batch", "--no-tty", "--verify",
        "--keyring", str(keyring_path), str(inrelease_path),
    ]
    if gpg_runner is None:
        import subprocess

        def gpg_runner(command: list[str]) -> Any:
            return subprocess.run(command, capture_output=True, timeout=30, check=False)

    try:
        completed = gpg_runner(args)
    except Exception:  # noqa: BLE001
        return False, "GPG_UNAVAILABLE"
    return (True, "") if getattr(completed, "returncode", 1) == 0 else (False, "INRELEASE_SIGNATURE_INVALID")


def build_packages_index(packages: list[Mapping[str, Any]]) -> bytes:
    """生成确定性 Packages 索引；只描述已登记 DEB 字节，不读取或修改系统目录。"""
    blocks: list[str] = []
    for package in sorted(packages, key=lambda item: (str(item.get("Package", "")), str(item.get("Version", "")))):
        fields = [
            ("Package", str(package["Package"])),
            ("Version", str(package["Version"])),
            ("Architecture", str(package["Architecture"])),
            ("Filename", str(package["Filename"])),
            ("Size", str(package["Size"])),
            ("SHA256", str(package["SHA256"])),
        ]
        if package.get("Depends"):
            fields.append(("Depends", str(package["Depends"])))
        if package.get("Description"):
            fields.append(("Description", str(package["Description"])))
        blocks.append("\n".join(f"{key}: {value}" for key, value in fields))
    return ("\n\n".join(blocks) + "\n").encode("utf-8")


def build_release_file(
    *,
    suite: str,
    component: str,
    arch: str,
    packages_bytes: bytes,
    date_utc: str,
    packages_path: str | None = None,
) -> str:
    relative = packages_path or f"{component}/binary-{arch}/Packages"
    digest = hashlib.sha256(packages_bytes).hexdigest()
    return (
        f"Origin: WorkPal\nLabel: WorkPal\nSuite: {suite}\nCodename: {suite}\n"
        f"Date: {date_utc}\nArchitectures: {arch}\nComponents: {component}\n"
        f"'SHA256':\n {digest} {len(packages_bytes)} {relative}\n"
    ).replace("'SHA256':", "SHA256:")


def build_isolated_apt_repository(
    output_dir: str | Path,
    *,
    suite: str,
    component: str,
    arch: str,
    packages: list[Mapping[str, Any]],
    date_utc: str,
    signer: Callable[[bytes], bytes] | None = None,
) -> dict[str, Any]:
    """在隔离目录生成 Packages/Release（可选 InRelease 签名），不触碰系统源或权限。"""
    root = Path(output_dir)
    packages_bytes = build_packages_index(packages)
    relative = f"{component}/binary-{arch}/Packages"
    packages_file = root / "dists" / suite / relative
    packages_file.parent.mkdir(parents=True, exist_ok=True)
    packages_file.write_bytes(packages_bytes)
    release_text = build_release_file(
        suite=suite, component=component, arch=arch, packages_bytes=packages_bytes,
        date_utc=date_utc, packages_path=relative,
    )
    release_file = root / "dists" / suite / "Release"
    release_file.write_text(release_text, encoding="utf-8")
    inrelease_file = None
    if signer is not None:
        signed = signer(release_text.encode("utf-8"))
        inrelease_file = root / "dists" / suite / "InRelease"
        inrelease_file.write_bytes(signed)
    ok, reason = verify_apt_release_index(
        release_text, suite=suite, component=component, arch=arch,
        packages_path=relative, packages_bytes=packages_bytes,
    )
    if not ok:
        raise ValueError(reason)
    return {
        "packages_path": str(packages_file),
        "release_path": str(release_file),
        "inrelease_path": str(inrelease_file) if inrelease_file else None,
        "packages_sha256": hashlib.sha256(packages_bytes).hexdigest(),
    }


def sign_inrelease_with_gpg(
    release_bytes: bytes,
    *,
    key_id: str,
    gpg_home: str | None = None,
    gpg_runner: Callable[[list[str], bytes, dict[str, str]], Any] | None = None,
) -> bytes:
    """用系统 gpg 对 Release 做 clearsign 生成 InRelease；口令不得进入命令行。"""
    if not key_id or not key_id.strip():
        raise ValueError("APT_GPG_KEY_REQUIRED")
    command = [
        "gpg", "--batch", "--yes", "--pinentry-mode", "loopback",
        "--local-user", key_id.strip(), "--clearsign",
    ]
    env = {}
    if gpg_home:
        env["GNUPGHOME"] = str(gpg_home)
    if gpg_runner is None:
        import os
        import subprocess

        def gpg_runner(args: list[str], payload: bytes, extra_env: dict[str, str]) -> Any:
            return subprocess.run(
                args, input=payload, capture_output=True, check=False, timeout=30,
                env={**os.environ, **extra_env},
            )
    completed = gpg_runner(command, release_bytes, env)
    if getattr(completed, "returncode", 1) != 0:
        raise RuntimeError("APT_INRELEASE_SIGN_FAILED")
    signed = getattr(completed, "stdout", b"")
    if not isinstance(signed, (bytes, bytearray)) or not signed:
        raise RuntimeError("APT_INRELEASE_SIGN_INVALID")
    return bytes(signed)
