"""Config-driven release launcher for WorkPal Windows and Kylin LoongArch64 packages."""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
PROFILES_DIR_REL = Path("packaging") / "profiles"
PROFILE_CONFIG_FILENAME = "release-config.json"
DEFAULT_CONFIG_REL = Path("packaging") / "release-config.local.json"
EXAMPLE_CONFIG_REL = Path("packaging") / "release-config.example.json"
PROFILE_ENV_VAR = "WORKPAL_RELEASE_PROFILE"
_PROFILE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def validate_profile_name(profile: str) -> str:
    cleaned = profile.strip()
    if not cleaned or not _PROFILE_NAME_RE.fullmatch(cleaned) or ".." in cleaned:
        raise ValueError(
            f"非法的环境 profile 名称: {profile!r}（仅允许字母、数字、点、下划线与连字符，禁止路径分隔符）"
        )
    return cleaned


def list_available_profiles(project_root: Path = PROJECT_ROOT) -> list[str]:
    profiles_root = project_root / PROFILES_DIR_REL
    if not profiles_root.is_dir():
        return []
    found: list[str] = []
    for child in sorted(profiles_root.iterdir(), key=lambda p: p.name):
        if child.is_dir() and (child / PROFILE_CONFIG_FILENAME).is_file():
            found.append(child.name)
    return found


def resolve_config_target(
    *,
    profile: str = "",
    config_arg: str = "",
    project_root: Path = PROJECT_ROOT,
    env: dict[str, str] | None = None,
) -> tuple[Path, str]:
    """Resolve (config_path, active_profile) with Spring-style profile precedence.

    Precedence:
    1. Explicit ``--config <path>`` (mutually exclusive with explicit ``--profile``).
    2. Explicit ``--profile <name>`` or env ``WORKPAL_RELEASE_PROFILE``.
    3. ``packaging/profiles/local/release-config.json`` if present (profile ``local``).
    4. Legacy fallback ``packaging/release-config.local.json`` (profile ``""``).
    """
    env_map = env if env is not None else os.environ
    explicit_profile = profile.strip()
    explicit_config = config_arg.strip()
    if explicit_profile and explicit_config:
        raise ValueError("--profile 与 --config 不能同时指定，请只选择一种方式指定配置。")

    if explicit_config:
        cfg_path = Path(os.path.expandvars(explicit_config)).expanduser()
        if not cfg_path.is_absolute():
            cfg_path = (project_root / cfg_path).resolve()
        return cfg_path, ""

    env_profile = (env_map.get(PROFILE_ENV_VAR) or "").strip()
    active_profile = explicit_profile or env_profile
    if active_profile:
        valid_name = validate_profile_name(active_profile)
        cfg_path = (project_root / PROFILES_DIR_REL / valid_name / PROFILE_CONFIG_FILENAME).resolve()
        if not cfg_path.is_file():
            available = list_available_profiles(project_root)
            available_hint = ", ".join(available) if available else "（暂无已配置 profile）"
            raise FileNotFoundError(
                f"未找到环境 profile {valid_name!r} 的配置文件: {cfg_path}\n"
                f"当前可用 profile: {available_hint}\n"
                f"可参考 packaging/release-config.example.json 创建 {PROFILES_DIR_REL / valid_name / PROFILE_CONFIG_FILENAME}"
            )
        return cfg_path, valid_name

    local_profile_cfg = (project_root / PROFILES_DIR_REL / "local" / PROFILE_CONFIG_FILENAME).resolve()
    if local_profile_cfg.is_file():
        return local_profile_cfg, "local"

    return (project_root / DEFAULT_CONFIG_REL).resolve(), ""


def _resolve_input_path(raw: str, *, config_dir: Path, project_root: Path) -> Path:
    stripped = raw.strip()
    expanded = Path(os.path.expandvars(stripped)).expanduser()
    if expanded.is_absolute():
        return expanded
    # Prefer profile/config-local files (e.g. "genesis-env.json"), then repo-root paths (e.g. "packaging/keys/...").
    config_candidate = (config_dir / expanded).resolve()
    if config_candidate.exists():
        return config_candidate
    root_candidate = (project_root / expanded).resolve()
    if root_candidate.exists():
        return root_candidate
    if stripped.startswith(("./", ".\\", "../", "..\\")):
        return config_candidate
    return root_candidate


def _resolve_output_path(raw: str, *, project_root: Path) -> Path:
    expanded = Path(os.path.expandvars(raw.strip())).expanduser()
    if expanded.is_absolute():
        return expanded
    return (project_root / expanded).resolve()


def _require_str(data: dict[str, Any], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"配置文件缺少必填字段或为空: {key}")
    return value.strip()


def _optional_str(data: dict[str, Any], key: str, default: str = "") -> str:
    value = data.get(key)
    if value is None:
        return default
    if not isinstance(value, str):
        raise ValueError(f"配置字段必须为字符串: {key}")
    return value.strip()


def _optional_bool(data: dict[str, Any], key: str, default: bool = False) -> bool:
    value = data.get(key)
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    raise ValueError(f"配置字段必须为布尔值 (true/false): {key}")


def _require_positive_int(data: dict[str, Any], key: str) -> int:
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0 or value > 65535:
        raise ValueError(f"配置字段必须为 1..65535 范围内的正整数（受 Windows PE 版本资源 16 位限制）: {key}")
    return value


def _summarize_genesis_env(env_path: Path | None) -> str:
    if env_path is None or not env_path.is_file():
        return ""
    try:
        data = json.loads(env_path.read_text(encoding="utf-8-sig"))
    except Exception:
        return str(env_path)
    if not isinstance(data, dict):
        return str(env_path)
    name = str(data.get("environment_name") or "").strip()
    endpoints = data.get("endpoints") if isinstance(data.get("endpoints"), dict) else {}
    api_url = (
        str(endpoints.get("update_api_base_url") or "").strip()
        or str(endpoints.get("platform_base_url") or "").strip()
        or str(data.get("base_url") or "").strip()
    )
    parts = [p for p in (name, api_url) if p]
    return " | ".join(parts) if parts else str(env_path)


def _init_ed25519_keypair(private_key_path: Path) -> int:
    """Generate a local Ed25519 signing keypair and print public key details for Platform/Admin."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    resolved = private_key_path if private_key_path.is_absolute() else (PROJECT_ROOT / private_key_path).resolve()
    if resolved.exists():
        print(f"[ERROR] 私钥文件已存在，为防覆盖已中止: {resolved}", file=sys.stderr)
        return 1

    resolved.parent.mkdir(parents=True, exist_ok=True)
    key = Ed25519PrivateKey.generate()
    private_pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_key = key.public_key()
    public_pem = public_key.public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    public_raw = public_key.public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    public_path = resolved.with_suffix(".pub.pem")
    resolved.write_bytes(private_pem)
    public_path.write_bytes(public_pem)
    if os.name != "nt":
        os.chmod(resolved, 0o600)

    print("============================================================")
    print("已生成 WorkPal Ed25519 发布签名密钥对（切勿提交私钥到 Git）")
    print(f"  私钥 (PEM): {resolved}")
    print(f"  公钥 (PEM): {public_path}")
    print(f"  公钥 (Base64 Raw): {base64.b64encode(public_raw).decode('ascii')}")
    print("============================================================")
    return 0


def _print_profiles(project_root: Path = PROJECT_ROOT) -> int:
    profiles = list_available_profiles(project_root)
    if not profiles:
        print(f"当前未发现任何环境 profile（目录: {project_root / PROFILES_DIR_REL}）。")
        return 0
    print("可用发布环境 profile（使用 --profile <名称> 切换）：")
    for name in profiles:
        cfg_path = project_root / PROFILES_DIR_REL / name / PROFILE_CONFIG_FILENAME
        try:
            cfg = load_release_config(cfg_path)
            version = _optional_str(cfg, "display_version", "-")
            build_no = cfg.get("build_no", "-")
            edition = _optional_str(cfg, "edition", "-")
            env_raw = _optional_str(cfg, "genesis_env_config_path")
            env_path = _resolve_input_path(env_raw, config_dir=cfg_path.parent, project_root=project_root) if env_raw else None
            env_summary = _summarize_genesis_env(env_path)
            print(f"  - {name:10s} | v{version} #{build_no} ({edition}) | {env_summary or '-'}")
        except Exception as exc:
            print(f"  - {name:10s} | [配置解析失败: {exc}]")
    return 0


def load_release_config(config_path: Path) -> dict[str, Any]:
    if not config_path.is_file():
        raise FileNotFoundError(
            f"未找到发布配置文件: {config_path}\n"
            f"请先复制模板并按需修改版本号、签名私钥与后端环境配置路径：\n"
            f"  模板文件: {PROJECT_ROOT / EXAMPLE_CONFIG_REL}\n"
            f"  推荐目录: {PROJECT_ROOT / PROFILES_DIR_REL / '<env>' / PROFILE_CONFIG_FILENAME}"
        )
    raw = json.loads(config_path.read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict):
        raise ValueError(f"发布配置文件顶层必须为 JSON 对象: {config_path}")
    return raw


def build_command(
    platform: str,
    config: dict[str, Any],
    *,
    config_path: Path,
    project_root: Path = PROJECT_ROOT,
    profile_name: str = "",
    display_version_override: str = "",
    build_no_override: int | None = None,
    edition_override: str = "",
    reuse_backend_override: bool = False,
    skip_pyinstaller_override: bool = False,
    extra_args: list[str] | None = None,
) -> list[str]:
    config_dir = config_path.resolve().parent
    edition = edition_override.strip() or _require_str(config, "edition")
    if edition not in ("personal", "enterprise"):
        raise ValueError(f"edition 必须为 personal 或 enterprise，当前为: {edition!r}")

    display_version = display_version_override.strip() or _optional_str(config, "display_version")
    build_no = build_no_override if build_no_override is not None else _require_positive_int(config, "build_no")
    if build_no <= 0 or build_no > 65535:
        raise ValueError(f"build_no 必须为 1..65535 范围内的正整数，当前为: {build_no!r}")

    app_id = _require_str(config, "app_id")
    signing_key_raw = _optional_str(config, "release_signing_key") or os.environ.get("WORKPAL_RELEASE_SIGNING_KEY", "").strip()
    if not signing_key_raw:
        raise ValueError(
            "未配置 release_signing_key（且未设置环境变量 WORKPAL_RELEASE_SIGNING_KEY）。\n"
            "可先运行以下命令生成一把本地 Ed25519 私钥：\n"
            "  python scripts/run_workpal_release.py --init-key packaging/keys/workpal-release-ed25519.pem"
        )
    signing_key_path = _resolve_input_path(signing_key_raw, config_dir=config_dir, project_root=project_root)
    if not signing_key_path.is_file():
        raise FileNotFoundError(
            f"发布签名私钥文件不存在: {signing_key_path}\n"
            "可运行以下命令生成：\n"
            f"  python scripts/run_workpal_release.py --init-key \"{signing_key_raw}\""
        )

    release_key_id = _optional_str(config, "release_key_id", "workpal-release-v1")
    release_signer = _optional_str(config, "release_signer", "WorkPal Release")
    trust_domain = _optional_str(config, "trust_domain", "workpal-production")
    source_ref = _optional_str(config, "source_ref")

    genesis_env_raw = _optional_str(config, "genesis_env_config_path") or os.environ.get("GENESIS_ENV_CONFIG_PATH", "").strip()
    genesis_env_path: Path | None = None
    if genesis_env_raw:
        genesis_env_path = _resolve_input_path(genesis_env_raw, config_dir=config_dir, project_root=project_root)
        if not genesis_env_path.is_file():
            raise FileNotFoundError(
                f"后端环境配置文件不存在: {genesis_env_path}\n"
                "请先复制 packaging/genesis-env.local.example.json 或 jiuwenswarm/resources/genesis-env.example.json 并填写后端地址。"
            )

    pins = config.get("signed_https_pins") or {}
    if not isinstance(pins, dict):
        raise ValueError("signed_https_pins 必须为 JSON 对象")
    api_base_url = _optional_str(pins, "api_base_url")
    portal_url = _optional_str(pins, "portal_url")
    tuf_metadata_base_url = _optional_str(pins, "tuf_metadata_base_url")
    apt_source_uri = _optional_str(pins, "apt_source_uri")

    valid_profile = validate_profile_name(profile_name) if profile_name.strip() else ""

    if platform == "windows":
        win_cfg = config.get("windows") or {}
        if not isinstance(win_cfg, dict):
            raise ValueError("windows 配置段必须为 JSON 对象")
        ps_cmd = shutil.which("pwsh") or shutil.which("powershell") or "powershell"
        cmd = [
            ps_cmd,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(project_root / "scripts" / "build-workpal-release.ps1"),
            "-Edition",
            edition,
            "-BuildNo",
            str(build_no),
            "-AppId",
            app_id,
            "-ReleaseSigningKey",
            str(signing_key_path),
            "-ReleaseKeyId",
            release_key_id,
            "-ReleaseSigner",
            release_signer,
            "-TrustDomain",
            trust_domain,
        ]
        if display_version:
            cmd.extend(["-DisplayVersion", display_version])
        if source_ref:
            cmd.extend(["-SourceRef", source_ref])
        if genesis_env_path is not None:
            cmd.extend(["-GenesisEnvConfigPath", str(genesis_env_path)])
        if api_base_url:
            cmd.extend(["-ApiBaseUrl", api_base_url])
        if portal_url:
            cmd.extend(["-PortalUrl", portal_url])
        if tuf_metadata_base_url:
            cmd.extend(["-TufMetadataBaseUrl", tuf_metadata_base_url])
        if _optional_bool(win_cfg, "auto_update_enabled", True):
            cmd.append("-AutoUpdateEnabled")
        if reuse_backend_override or _optional_bool(win_cfg, "reuse_backend", False):
            cmd.append("-ReuseBackend")
        if _optional_bool(win_cfg, "require_code_signing", False):
            cmd.append("-RequireCodeSigning")
        thumbprint = _optional_str(win_cfg, "signing_certificate_thumbprint")
        if thumbprint:
            cmd.extend(["-SigningCertificateThumbprint", thumbprint])
        expected_publisher = _optional_str(win_cfg, "expected_publisher")
        if expected_publisher:
            cmd.extend(["-ExpectedPublisher", expected_publisher])
        timestamp_url = _optional_str(win_cfg, "timestamp_url")
        if timestamp_url:
            cmd.extend(["-TimestampUrl", timestamp_url])
        out_dir = _optional_str(win_cfg, "out_dir")
        if out_dir:
            resolved_out = _resolve_output_path(out_dir, project_root=project_root)
            cmd.extend(["-OutDir", str(resolved_out)])
        elif valid_profile:
            default_out = (
                project_root
                / "dist"
                / "workpal-release"
                / valid_profile
                / edition
                / "win-x64-user-exe"
                / f"build-{build_no}"
            ).resolve()
            cmd.extend(["-OutDir", str(default_out)])
        if extra_args:
            cmd.extend(extra_args)
        return cmd

    if platform == "kylin":
        kylin_cfg = config.get("kylin") or {}
        if not isinstance(kylin_cfg, dict):
            raise ValueError("kylin 配置段必须为 JSON 对象")
        target = _optional_str(kylin_cfg, "target", "loongarch64-abi1")
        cmd = [
            "bash",
            str(project_root / "packaging" / "linux" / "release" / "build-release.sh"),
            "--target",
            target,
            "--edition",
            edition,
            "--build-no",
            str(build_no),
            "--app-id",
            app_id,
            "--signing-key",
            str(signing_key_path),
            "--key-id",
            release_key_id,
            "--signer",
            release_signer,
            "--trust-domain",
            trust_domain,
        ]
        if display_version:
            cmd.extend(["--display-version", display_version])
        if source_ref:
            cmd.extend(["--source-ref", source_ref])
        if genesis_env_path is not None:
            cmd.extend(["--genesis-env-config", str(genesis_env_path)])
        if api_base_url:
            cmd.extend(["--api-base-url", api_base_url])
        if portal_url:
            cmd.extend(["--portal-url", portal_url])
        if apt_source_uri:
            cmd.extend(["--apt-source-uri", apt_source_uri])
        out_dir = _optional_str(kylin_cfg, "out_dir")
        if out_dir:
            resolved_out = _resolve_output_path(out_dir, project_root=project_root)
            cmd.extend(["--out-dir", str(resolved_out)])
        elif valid_profile:
            default_out = (
                project_root
                / "dist"
                / "workpal-release"
                / valid_profile
                / edition
                / target
                / f"build-{build_no}"
            ).resolve()
            cmd.extend(["--out-dir", str(default_out)])
        for cfg_key, flag in (
            ("frontend_dist", "--frontend-dist"),
            ("electron_dir", "--electron-dir"),
            ("node_dir", "--node-dir"),
            ("python_bin", "--python-bin"),
        ):
            val = _optional_str(kylin_cfg, cfg_key)
            if val:
                cmd.extend([flag, val])
        if skip_pyinstaller_override or _optional_bool(kylin_cfg, "skip_pyinstaller", False):
            cmd.append("--skip-pyinstaller")
        if _optional_bool(kylin_cfg, "skip_mcp_install", False):
            cmd.append("--skip-mcp-install")
        if _optional_bool(kylin_cfg, "skip_backend_verify", False):
            cmd.append("--skip-backend-verify")
        if extra_args:
            cmd.extend(extra_args)
        return cmd

    raise ValueError(f"不支持的平台: {platform!r}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="WorkPal 多环境配置驱动发布打包启动器（Windows / 麒麟龙芯）")
    parser.add_argument("--platform", choices=("windows", "kylin"), help="目标发布平台")
    parser.add_argument(
        "--profile",
        default="",
        help=f"目标发布环境名称（如 local / test / prod，读取 packaging/profiles/<name>/release-config.json，亦可用环境变量 {PROFILE_ENV_VAR} 指定）",
    )
    parser.add_argument("--config", default="", help="直接指定发布配置文件路径（与 --profile 互斥）")
    parser.add_argument("--list-profiles", action="store_true", help="列出当前所有已配置的环境 profile")
    parser.add_argument("--display-version", default="", help="临时覆盖展示版本号（如 0.2.11）")
    parser.add_argument("--build-no", type=int, default=None, help="临时覆盖构建号（正整数）")
    parser.add_argument("--edition", choices=("personal", "enterprise"), default="", help="临时覆盖发行版")
    parser.add_argument("--reuse-backend", action="store_true", help="Windows: 复用已有 PyInstaller 后端产物")
    parser.add_argument("--skip-pyinstaller", action="store_true", help="麒麟: 复用已有 PyInstaller 后端产物")
    parser.add_argument("--dry-run", action="store_true", help="仅打印解析后的命令，不执行实际构建")
    parser.add_argument("--init-key", default="", help="生成一把新的 Ed25519 发布签名私钥并输出公钥")

    args, extra = parser.parse_known_args(argv)
    if args.init_key:
        return _init_ed25519_keypair(Path(args.init_key))
    if args.list_profiles:
        return _print_profiles(PROJECT_ROOT)
    if not args.platform:
        parser.error("请指定 --platform windows|kylin、--list-profiles 或 --init-key <path>")

    try:
        config_path, active_profile = resolve_config_target(
            profile=args.profile,
            config_arg=args.config,
            project_root=PROJECT_ROOT,
        )
        config = load_release_config(config_path)
        cmd = build_command(
            args.platform,
            config,
            config_path=config_path,
            profile_name=active_profile,
            display_version_override=args.display_version,
            build_no_override=args.build_no,
            edition_override=args.edition,
            reuse_backend_override=args.reuse_backend,
            skip_pyinstaller_override=args.skip_pyinstaller,
            extra_args=extra,
        )
    except (FileNotFoundError, ValueError, json.JSONDecodeError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 2

    env_raw = _optional_str(config, "genesis_env_config_path") or os.environ.get("GENESIS_ENV_CONFIG_PATH", "").strip()
    env_path = _resolve_input_path(env_raw, config_dir=config_path.parent, project_root=PROJECT_ROOT) if env_raw else None
    env_summary = _summarize_genesis_env(env_path)

    print(f"[WorkPal Release] Profile:  {active_profile or '(custom/legacy)'}")
    print(f"[WorkPal Release] Config:   {config_path}")
    if env_summary:
        print(f"[WorkPal Release] Target:   {env_summary}")
    print(f"[WorkPal Release] Platform: {args.platform}")
    print(f"[WorkPal Release] Command:  {' '.join(cmd)}")
    if args.dry_run:
        return 0
    return subprocess.call(cmd, cwd=PROJECT_ROOT)


if __name__ == "__main__":
    raise SystemExit(main())
