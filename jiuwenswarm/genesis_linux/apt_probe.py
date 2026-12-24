"""只读本机 APT 探针：读取系统事实/源/候选版本并返回 JSON，不修改系统源或执行安装。"""
from __future__ import annotations

import argparse
import functools
import glob
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Sequence

from jiuwenswarm.genesis_linux.apt_policy import KylinHostFacts, compare_deb_versions, evaluate_local_apt_state


def parse_packages_versions(text: str, package: str, arch: str) -> list[str]:
    versions: list[str] = []
    for block in (text or "").split("\n\n"):
        fields: dict[str, str] = {}
        for line in block.splitlines():
            if line.startswith((" ", "\t")) or ":" not in line:
                continue
            key, value = line.split(":", 1)
            fields.setdefault(key.strip(), value.strip())
        if fields.get("Package") == package and fields.get("Architecture") == arch:
            version = fields.get("Version")
            if version:
                versions.append(version)
    return versions


def _read_text(path: str | Path, max_bytes: int = 2 * 1024 * 1024) -> str:
    try:
        with open(path, "rb") as stream:
            return stream.read(max_bytes).decode("utf-8", errors="replace")
    except OSError:
        return ""


def _read_sources(root: str = "/etc/apt", expected_uri: str = "") -> str:
    """仅读取 WorkPal 专用源与匹配目标 URI 的条目，避免把系统官方 OS 源误判为多源冲突。"""
    chunks: list[str] = []
    expected = expected_uri.rstrip("/")
    for pattern in (
        os.path.join(root, "sources.list.d", "*workpal*.list"),
        os.path.join(root, "sources.list.d", "*workpal*.sources"),
    ):
        for path in sorted(glob.glob(pattern)):
            content = _read_text(path)
            if content:
                chunks.append(content)
    # 兼容把 WorkPal 源直接写在 sources.list 或非 workpal 命名的独立文件中的场景：仅摘取含目标 URI 或 workpal 的行。
    extra_paths = [str(Path(root) / "sources.list")]
    for pattern in (
        os.path.join(root, "sources.list.d", "*.list"),
        os.path.join(root, "sources.list.d", "*.sources"),
    ):
        for path in sorted(glob.glob(pattern)):
            if "workpal" not in os.path.basename(path).lower():
                extra_paths.append(path)
    for path in extra_paths:
        content = _read_text(path)
        if not content:
            continue
        matched_lines = [
            line for line in content.splitlines()
            if (expected and expected in line) or ("workpal" in line.lower())
        ]
        if matched_lines:
            chunks.append("\n".join(matched_lines))
    return "\n".join(chunk for chunk in chunks if chunk)


def _read_candidate(lists_root: str = "/var/lib/apt/lists", package: str = "workpal", arch: str = "loongarch64") -> list[str]:
    versions: list[str] = []
    for path in sorted(glob.glob(os.path.join(lists_root, "*Packages*"))):
        versions.extend(parse_packages_versions(_read_text(path), package, arch))
    return versions


def _dpkg_locked() -> bool:
    for path in ("/var/lib/dpkg/lock", "/var/lib/dpkg/lock-frontend", "/var/lib/apt/lists/lock"):
        if not os.path.exists(path):
            continue
        try:
            import fcntl

            with open(path, "rb") as stream:
                try:
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
                except OSError:
                    return True
        except OSError:
            continue
    return False


def _probe_glibc_version() -> str:
    explicit = os.environ.get("WORKPAL_GLIBC_VERSION", "").strip()
    if explicit:
        return explicit
    try:
        output = subprocess.check_output(["getconf", "GNU_LIBC_VERSION"], text=True, timeout=5, stderr=subprocess.DEVNULL).strip()
    except Exception:  # noqa: BLE001
        return ""
    match = re.search(r"glibc\s+([0-9.]+)", output, re.I)
    return match.group(1) if match else ""


def _probe_glibcxx_version() -> str:
    explicit = os.environ.get("WORKPAL_GLIBCXX_VERSION", "").strip()
    if explicit:
        return explicit
    candidates = (
        "/lib/loongarch64-linux-gnu/libstdc++.so.6",
        "/usr/lib/loongarch64-linux-gnu/libstdc++.so.6",
        "/usr/lib64/libstdc++.so.6",
    )
    best_tuple: tuple[int, ...] = ()
    best_str = ""
    for lib_path in candidates:
        if not os.path.exists(lib_path):
            continue
        try:
            output = subprocess.check_output(["strings", lib_path], text=True, timeout=5, stderr=subprocess.DEVNULL)
        except Exception:  # noqa: BLE001
            continue
        for match in re.finditer(r"GLIBCXX_([0-9]+\.[0-9]+(?:\.[0-9]+)?)", output):
            ver_str = match.group(1)
            ver_tuple = tuple(int(part) for part in ver_str.split("."))
            if ver_tuple > best_tuple:
                best_tuple = ver_tuple
                best_str = ver_str
        if best_str:
            break
    return best_str


def system_host_facts(os_release: str | None = None, dpkg_arch: str | None = None, cpuinfo: str | None = None) -> KylinHostFacts:
    release_text = os_release if os_release is not None else _read_text("/etc/os-release")
    fields: dict[str, str] = {}
    for line in release_text.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            fields[key.strip()] = value.strip().strip('"').strip("'")
    version_text = fields.get("VERSION", "")
    sp_match = re.search(r"SP\s*([0-9]+)", fields.get("KYLIN_SP", version_text), re.I)
    release_id_match = re.search(r"([0-9]{4})", fields.get("KYLIN_RELEASE_ID", fields.get("BUILD_ID", version_text)))
    if dpkg_arch is None:
        try:
            dpkg_arch = subprocess.check_output(["dpkg", "--print-architecture"], text=True, timeout=5, stderr=subprocess.DEVNULL).strip()
        except Exception:  # noqa: BLE001
            dpkg_arch = ""
    abi = "abi1" if dpkg_arch == "loongarch64" else "abi2" if dpkg_arch == "loong64" else "unknown"
    cpu_text = cpuinfo if cpuinfo is not None else _read_text("/proc/cpuinfo")
    model_text = _read_text("/proc/device-tree/model") + cpu_text
    return KylinHostFacts(
        model="Loongson-3A6000" if re.search(r"3A6000", model_text, re.I) else "",
        uname_machine=os.uname().machine if hasattr(os, "uname") else "",
        distribution="kylin-desktop" if "kylin" in (fields.get("ID", "") + fields.get("NAME", "")).lower() else fields.get("ID", ""),
        release=fields.get("VERSION_ID", "").lower(),
        sp=f"sp{sp_match.group(1)}" if sp_match else "",
        release_id=release_id_match.group(1) if release_id_match else "",
        abi=abi,
        dpkg_arch=dpkg_arch,
        elf_interpreter="/lib64/ld.so.1" if os.path.exists("/lib64/ld.so.1") else "",
        glibc=_probe_glibc_version(),
        glibcxx=_probe_glibcxx_version(),
        cpu_features=("lsx",) if re.search(r"\blsx\b", cpu_text, re.I) else (),
    )


def evaluate_probe(
    *,
    destination_uri: str,
    current_version: str,
    host_facts: KylinHostFacts,
    sources_text: str,
    packages_versions: list[str],
    dpkg_locked: bool = False,
    index_expired: bool = False,
) -> dict[str, Any]:
    candidate = (
        sorted(packages_versions, key=functools.cmp_to_key(compare_deb_versions))[-1]
        if packages_versions
        else None
    )
    return evaluate_local_apt_state(
        host_facts,
        current_version=current_version,
        candidate_version=candidate,
        sources_text=sources_text,
        expected_uri=destination_uri,
        dpkg_locked=dpkg_locked,
        index_expired=index_expired,
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="workpal-apt-probe")
    parser.add_argument("--destination-uri", required=True)
    parser.add_argument("--current-version", required=True)
    parser.add_argument("--package", default="workpal")
    parser.add_argument("--arch", default="loongarch64")
    args = parser.parse_args(argv)
    result = evaluate_probe(
        destination_uri=args.destination_uri,
        current_version=args.current_version,
        host_facts=system_host_facts(),
        sources_text=_read_sources(expected_uri=args.destination_uri),
        packages_versions=_read_candidate(package=args.package, arch=args.arch),
        dpkg_locked=_dpkg_locked(),
    )
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
