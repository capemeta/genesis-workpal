#!/usr/bin/env python3
"""龙芯麒麟实机只读验收辅助：校验主机/ABI/本机 APT 候选/InRelease 签名，不修改系统。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from jiuwenswarm.genesis_linux.apt_policy import verify_inrelease_signature
from jiuwenswarm.genesis_linux.apt_probe import (
    _dpkg_locked,
    _read_candidate,
    _read_sources,
    evaluate_probe,
    system_host_facts,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-uri", required=True)
    parser.add_argument("--current-version", required=True)
    parser.add_argument("--inrelease", default="")
    parser.add_argument("--keyring", default="")
    parser.add_argument("--package", default="workpal")
    parser.add_argument("--arch", default="loongarch64")
    args = parser.parse_args()
    host = system_host_facts()
    probe = evaluate_probe(
        destination_uri=args.source_uri,
        current_version=args.current_version,
        host_facts=host,
        sources_text=_read_sources(),
        packages_versions=_read_candidate(package=args.package, arch=args.arch),
        dpkg_locked=_dpkg_locked(),
    )
    report = {
        "schema_version": 1,
        "host": {
            "model": host.model, "uname_machine": host.uname_machine,
            "distribution": host.distribution, "release": host.release,
            "sp": host.sp, "release_id": host.release_id,
            "abi": host.abi, "dpkg_arch": host.dpkg_arch,
            "elf_interpreter": host.elf_interpreter,
            "glibc": host.glibc, "glibcxx": host.glibcxx,
            "cpu_features": list(host.cpu_features),
        },
        "apt_probe": probe,
        "inrelease": None,
        "manual_checks": [
            "运行构建与安装身份一致",
            "默认 KySec 与有效沙箱下启动",
            "真实图形渲染、中文输入、内嵌页、对话与文件持久化",
            "两版升级、冲突与重装演练",
        ],
    }
    exit_code = 0 if probe.get("action") == "use_package_manager" else 2
    if args.inrelease and args.keyring:
        ok, reason = verify_inrelease_signature(Path(args.inrelease), Path(args.keyring))
        report["inrelease"] = {"ok": ok, "reason": reason}
        if not ok:
            exit_code = 3
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
