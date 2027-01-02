"""Unit tests for Windows non-login Git Bash optimization."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from jiuwenswarm import genesis_shell_patch as patch_mod


def test_rewrite_plan_noop_on_linux_and_macos() -> None:
    plan = (["/bin/bash", "-lc", "echo hi"], False, "bash")
    assert patch_mod._rewrite_windows_bash_plan(plan, is_windows=False, force_login=False) == plan


def test_rewrite_plan_rewrites_git_bash_on_windows() -> None:
    plan = ([r"D:\Work\Git\bin\bash.exe", "-lc", "echo hi"], False, "bash")
    rewritten = patch_mod._rewrite_windows_bash_plan(plan, is_windows=True, force_login=False)
    assert rewritten == ([r"D:\Work\Git\bin\bash.exe", "-c", "echo hi"], False, "bash")


def test_rewrite_plan_skips_wsl_and_forced_login() -> None:
    wsl_plan = ([r"C:\Windows\System32\bash.exe", "-lc", "echo hi"], False, "bash")
    assert patch_mod._rewrite_windows_bash_plan(wsl_plan, is_windows=True, force_login=False) == wsl_plan

    git_plan = ([r"D:\Work\Git\bin\bash.exe", "-lc", "echo hi"], False, "bash")
    assert patch_mod._rewrite_windows_bash_plan(git_plan, is_windows=True, force_login=True) == git_plan

    ps_plan = (["powershell.exe", "-NoProfile", "-Command", "echo hi"], False, "powershell")
    assert patch_mod._rewrite_windows_bash_plan(ps_plan, is_windows=True, force_login=False) == ps_plan


def test_compute_path_delta_preserves_prepend_and_append_order() -> None:
    non_login = [r"C:\Windows\System32", r"C:\Program Files\nodejs"]
    login = [
        r"C:\Users\dev\.nvm\v22",
        r"C:\Windows\System32",
        r"C:\Program Files\nodejs",
        r"D:\Git\usr\local\bin",
        r"C:\WINDOWS\SYSTEM32",  # duplicate with different case
    ]
    prepended, appended = patch_mod._compute_path_delta(login, non_login)
    assert prepended == (r"C:\Users\dev\.nvm\v22",)
    assert appended == (r"D:\Git\usr\local\bin",)


def test_merge_path_delta_preserves_existing_path_key_case_and_immutability() -> None:
    orig_env = {"Path": r"C:\Windows\System32;C:\Program Files\nodejs", "FOO": "bar"}
    merged = patch_mod._merge_path_delta(
        orig_env,
        ((r"C:\Users\dev\.nvm\v22",), (r"D:\Git\usr\local\bin", r"C:\windows\system32")),
    )
    assert merged is not orig_env
    assert orig_env["Path"] == r"C:\Windows\System32;C:\Program Files\nodejs"
    assert "PATH" not in merged
    assert merged["Path"] == (
        r"C:\Users\dev\.nvm\v22;C:\Windows\System32;C:\Program Files\nodejs;D:\Git\usr\local\bin"
    )
    assert merged["FOO"] == "bar"


@pytest.mark.asyncio
async def test_cached_login_path_delta_probes_once_and_invalidates_on_profile_change(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_mod.clear_windows_bash_cache()
    calls: list[str] = []

    def fake_probe(bash_exe: str, *, probe_env=None) -> tuple[tuple[str, ...], tuple[str, ...]]:
        calls.append(bash_exe)
        return ((f"C:\\probe\\run{len(calls)}",), ())

    monkeypatch.setattr(patch_mod, "_probe_login_path_delta_sync", fake_probe)

    first = await patch_mod._get_cached_login_path_delta(r"D:\Git\bin\bash.exe", home_dir=tmp_path)
    second = await patch_mod._get_cached_login_path_delta(r"D:\Git\bin\bash.exe", home_dir=tmp_path)
    assert first == second == ((r"C:\probe\run1",), ())
    assert len(calls) == 1

    # Adding ~/.bash_profile changes the profile fingerprint and triggers a fresh probe.
    profile = tmp_path / ".bash_profile"
    profile.write_text('export PATH="$HOME/bin:$PATH"\n', encoding="utf-8")
    third = await patch_mod._get_cached_login_path_delta(r"D:\Git\bin\bash.exe", home_dir=tmp_path)
    assert third == ((r"C:\probe\run2",), ())
    assert len(calls) == 2

    patch_mod.clear_windows_bash_cache()


def test_probe_login_path_delta_degrades_gracefully_on_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(*_args, **_kwargs):
        raise OSError("spawn failed")

    monkeypatch.setattr(patch_mod.subprocess, "run", boom)
    assert patch_mod._probe_login_path_delta_sync(r"D:\Git\bin\bash.exe") is None

    monkeypatch.setattr(
        patch_mod.subprocess,
        "run",
        lambda *_a, **_kw: SimpleNamespace(returncode=1, stdout="", stderr="err"),
    )
    assert patch_mod._probe_login_path_delta_sync(r"D:\Git\bin\bash.exe") is None


@pytest.mark.asyncio
async def test_transient_probe_failure_retries_after_backoff(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_mod.clear_windows_bash_cache()
    clock = {"now": 100.0}
    monkeypatch.setattr(patch_mod.time, "monotonic", lambda: clock["now"])

    attempts = 0

    def flaky_probe(_bash_exe: str, *, probe_env=None):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return None
        return ((r"C:\recovered\bin",), ())

    monkeypatch.setattr(patch_mod, "_probe_login_path_delta_sync", flaky_probe)

    # First call fails transiently -> returns empty, backs off without permanently caching.
    assert await patch_mod._get_cached_login_path_delta(r"D:\Git\bin\bash.exe", home_dir=tmp_path) == ((), ())
    assert attempts == 1

    # Within backoff window -> does not re-probe.
    clock["now"] = 120.0
    assert await patch_mod._get_cached_login_path_delta(r"D:\Git\bin\bash.exe", home_dir=tmp_path) == ((), ())
    assert attempts == 1

    # After backoff expires -> retries and caches recovered PATH delta.
    clock["now"] = 200.0
    assert await patch_mod._get_cached_login_path_delta(r"D:\Git\bin\bash.exe", home_dir=tmp_path) == (
        (r"C:\recovered\bin",),
        (),
    )
    assert attempts == 2

    # Subsequent calls hit cache.
    assert await patch_mod._get_cached_login_path_delta(r"D:\Git\bin\bash.exe", home_dir=tmp_path) == (
        (r"C:\recovered\bin",),
        (),
    )
    assert attempts == 2
    patch_mod.clear_windows_bash_cache()


def test_extract_sentinel_path_ignores_profile_motd_banners() -> None:
    noisy_stdout = (
        "Welcome to dev shell!\n"
        "Loaded conda & nvm successfully\n"
        f"{patch_mod._PATH_SENTINEL_BEGIN}"
        r"C:\Users\中文用户\bin;D:\Git\usr\local\bin;C:\Windows\System32"
        f"{patch_mod._PATH_SENTINEL_END}\n"
    )
    extracted = patch_mod._extract_sentinel_path(noisy_stdout)
    assert extracted == [
        r"C:\Users\中文用户\bin",
        r"D:\Git\usr\local\bin",
        r"C:\Windows\System32",
    ]
    assert patch_mod._extract_sentinel_path("no markers at all") is None


@pytest.mark.asyncio
async def test_cached_login_path_delta_isolates_custom_env_home(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_mod.clear_windows_bash_cache()
    home_a = tmp_path / "home_a"
    home_b = tmp_path / "home_b"
    home_a.mkdir()
    home_b.mkdir()
    seen_homes: list[str] = []

    def fake_probe(_bash_exe: str, *, probe_env=None):
        h = (probe_env or {}).get("HOME", "")
        seen_homes.append(h)
        return ((f"{h}\\bin",), ())

    monkeypatch.setattr(patch_mod, "_probe_login_path_delta_sync", fake_probe)
    delta_a = await patch_mod._get_cached_login_path_delta(
        r"D:\Git\bin\bash.exe", probe_env={"HOME": str(home_a)}
    )
    delta_b = await patch_mod._get_cached_login_path_delta(
        r"D:\Git\bin\bash.exe", probe_env={"HOME": str(home_b)}
    )
    assert delta_a == ((f"{home_a}\\bin",), ())
    assert delta_b == ((f"{home_b}\\bin",), ())
    assert seen_homes == [str(home_a), str(home_b)]
    patch_mod.clear_windows_bash_cache()


@pytest.mark.asyncio
@pytest.mark.skipif(os.name != "nt", reason="Windows-only Git Bash integration verification")
async def test_install_windows_bash_fast_patch_live_execution() -> None:
    from openjiuwen.core.sys_operation.local.shell_operation import (
        ShellOperation,
        ShellType,
        _available_bash,
    )

    if not _available_bash():
        pytest.skip("Git Bash not installed")

    patch_mod.clear_windows_bash_cache()
    assert patch_mod.install_windows_bash_fast_patch() is True

    args, use_shell, name = ShellOperation._resolve_execution_plan("echo hi", ShellType.BASH)
    assert use_shell is False
    assert name == "bash"
    assert isinstance(args, list) and args[1] == "-c"


def test_has_unquoted_heredoc_and_extra_posix_detection() -> None:
    assert patch_mod._has_unquoted_heredoc("python - <<'EOF'\nprint(1)\nEOF") is True
    assert patch_mod._has_unquoted_heredoc('cat > a.py <<"EOF"\nhi\nEOF') is True
    assert patch_mod._has_unquoted_heredoc("python - <<-EOF\nprint(1)\nEOF") is True
    assert patch_mod._has_unquoted_heredoc("cat <<< 'hello'") is True
    assert patch_mod._has_unquoted_heredoc('echo "a << b"') is False
    assert patch_mod._has_unquoted_heredoc("python -c 'print(1 << 2)'") is False
    assert patch_mod._has_unquoted_heredoc("echo a << b") is False

    assert patch_mod._looks_like_extra_posix("export PYTHONIOENCODING=utf-8; python -c 'print(1)'") is True
    assert patch_mod._looks_like_extra_posix("unset FOO && echo ok") is True
    assert patch_mod._looks_like_extra_posix("python - <<'EOF'\nprint(1)\nEOF") is True
    assert patch_mod._looks_like_extra_posix("Get-ChildItem | Select-Object Name") is False
    assert patch_mod._looks_like_extra_posix("dir /b") is False


def test_upgrade_auto_posix_plan_routes_only_windows_auto_cmd() -> None:
    cmd_plan = ("export FOO=1; python -V", True, "cmd")
    upgraded = patch_mod._upgrade_auto_posix_plan(
        cmd_plan,
        "export FOO=1; python -V",
        "auto",
        is_windows=True,
        available_bash_fn=lambda **_kw: r"D:\Git\bin\bash.exe",
        normalize_paths_fn=lambda c: c,
    )
    assert upgraded == ([r"D:\Git\bin\bash.exe", "-lc", "export FOO=1; python -V"], False, "bash")

    # Explicit cmd shell_type must not be hijacked.
    assert (
        patch_mod._upgrade_auto_posix_plan(
            cmd_plan,
            "export FOO=1; python -V",
            "cmd",
            is_windows=True,
            available_bash_fn=lambda **_kw: r"D:\Git\bin\bash.exe",
            normalize_paths_fn=lambda c: c,
        )
        == cmd_plan
    )

    # Non-Windows is a no-op.
    assert (
        patch_mod._upgrade_auto_posix_plan(
            cmd_plan,
            "export FOO=1; python -V",
            "auto",
            is_windows=False,
            available_bash_fn=lambda **_kw: r"D:\Git\bin\bash.exe",
            normalize_paths_fn=lambda c: c,
        )
        == cmd_plan
    )


def test_prepare_windows_utf8_env_replaces_system_gbk_and_respects_overrides() -> None:
    base_env = {"PATH": r"C:\Windows", "LANG": "C.GBK"}
    updated = patch_mod._prepare_windows_utf8_env(
        base_env,
        is_git_bash=True,
        system_encoding="cp936",
        disable_utf8_patch=False,
    )
    assert updated is not base_env
    assert updated["LANG"] == "C.UTF-8"
    assert updated["PYTHONUTF8"] == "1"
    assert updated["PYTHONIOENCODING"] == "utf-8"

    # Explicit user overrides must be preserved.
    custom_env = {"LANG": "ja_JP.UTF-8", "PYTHONIOENCODING": "gbk", "PYTHONUTF8": "0"}
    preserved = patch_mod._prepare_windows_utf8_env(
        custom_env,
        is_git_bash=True,
        system_encoding="cp936",
        disable_utf8_patch=False,
    )
    assert preserved is custom_env

    # Opt-out flag leaves env untouched.
    assert (
        patch_mod._prepare_windows_utf8_env(
            base_env,
            is_git_bash=True,
            system_encoding="cp936",
            disable_utf8_patch=True,
        )
        is base_env
    )


def test_utf8_fallback_codec_handles_utf8_gbk_mixed_and_incremental_chunks() -> None:
    import codecs

    codec_name = patch_mod._utf8_fallback_codec_name("cp936")
    assert codec_name.startswith(patch_mod._CODEC_PREFIX)

    utf8_bytes = "订单管理 ¥2025.76 跳至\n".encode("utf-8")
    gbk_bytes = "'export' 不是内部或外部命令\r\n".encode("gbk")
    mixed = utf8_bytes + gbk_bytes

    assert utf8_bytes.decode(codec_name) == "订单管理 ¥2025.76 跳至\n"
    assert gbk_bytes.decode(codec_name) == "'export' 不是内部或外部命令\r\n"
    assert mixed.decode(codec_name) == "订单管理 ¥2025.76 跳至\n'export' 不是内部或外部命令\r\n"

    # Incremental decoding across arbitrary byte boundaries (splitting multi-byte UTF-8 chars).
    dec = codecs.getincrementaldecoder(codec_name)("replace")
    pieces: list[str] = []
    for idx in range(0, len(mixed), 2):
        pieces.append(dec.decode(mixed[idx : idx + 2], final=False))
    pieces.append(dec.decode(b"", final=True))
    assert "".join(pieces) == "订单管理 ¥2025.76 跳至\n'export' 不是内部或外部命令\r\n"


@pytest.mark.asyncio
@pytest.mark.skipif(os.name != "nt", reason="Windows-only live UTF-8 & POSIX execution test")
async def test_windows_live_shell_operation_utf8_and_posix_routing(tmp_path: Path) -> None:
    import sys

    from openjiuwen.core.sys_operation import LocalWorkConfig, SysOperation, SysOperationCard
    from openjiuwen.core.sys_operation.local.shell_operation import _available_bash

    if not _available_bash():
        pytest.skip("Git Bash not installed")

    patch_mod.clear_windows_bash_cache()
    assert patch_mod.install_windows_bash_fast_patch() is True

    card = SysOperationCard(
        id="test_genesis_shell_live_utf8",
        mode="local",
        work_config=LocalWorkConfig(work_dir=str(tmp_path), shell_allowlist=[]),
    )
    op = SysOperation(card).shell()
    # 1. export + UTF-8 Chinese + yen symbol under shell_type="auto"
    py_exe = sys.executable.replace("\\", "/")
    cmd1 = f'export JW_TEST_LABEL="订单管理"; "{py_exe}" -c "import os; print(os.environ[\'JW_TEST_LABEL\'], \'¥2025.76\')"'
    res1 = await op.execute_cmd(cmd1, cwd=str(tmp_path), shell_type="auto", timeout=30)
    assert res1.data.exit_code == 0, res1.data.stderr
    assert "订单管理" in res1.data.stdout
    assert "¥2025.76" in res1.data.stdout

    # 2. heredoc under shell_type="auto"
    cmd2 = f'"{py_exe}" - <<\'EOF\'\nprint("跳至第5页 完成")\nEOF'
    res2 = await op.execute_cmd(cmd2, cwd=str(tmp_path), shell_type="auto", timeout=30)
    assert res2.data.exit_code == 0, res2.data.stderr
    assert "跳至第5页 完成" in res2.data.stdout

    # 3. Native cmd.exe GBK diagnostic still decodes cleanly without mojibake
    res3 = await op.execute_cmd("nonexistent_cmd_xyz_12345", cwd=str(tmp_path), shell_type="cmd", timeout=30)
    assert res3.data.exit_code != 0
    assert "\ufffd" not in res3.data.stderr

    # 4. Streaming execution (execute_cmd_stream) also decodes UTF-8 cleanly
    chunks: list[str] = []
    async for item in op.execute_cmd_stream(cmd1, cwd=str(tmp_path), shell_type="auto", timeout=30):
        if item.data and getattr(item.data, "text", None):
            chunks.append(item.data.text)
    streamed = "".join(chunks)
    assert "订单管理" in streamed
    assert "¥2025.76" in streamed

    # 5. Explicit non-default caller encoding (e.g. latin-1) is respected verbatim
    res5 = await op.execute_cmd(
        f'"{py_exe}" -c "import sys; sys.stdout.buffer.write(b\'\\xe9\')"',
        cwd=str(tmp_path),
        shell_type="auto",
        options={"encoding": "latin-1"},
        timeout=30,
    )
    assert res5.data.exit_code == 0
    assert res5.data.stdout == "é"

    # 6. PowerShell 5.1 pipeline (external UTF-8 JSON -> ConvertFrom-Json) and here-string
    ps_pipe_cmd = (
        f'& "{sys.executable}" -X utf8 -c '
        '"import json; print(json.dumps({\'t\':\'订单管理 ¥9.99\'}, ensure_ascii=False))" '
        "| ConvertFrom-Json | ForEach-Object { $_.t }"
    )
    res6 = await op.execute_cmd(ps_pipe_cmd, cwd=str(tmp_path), shell_type="powershell", timeout=30)
    assert res6.data.exit_code == 0, res6.data.stderr
    assert "订单管理 ¥9.99" in res6.data.stdout

    ps_herestring_cmd = f"@'\nprint('跳至第5页 ¥2025.76')\n'@ | & \"{sys.executable}\" -X utf8 -"
    res7 = await op.execute_cmd(ps_herestring_cmd, cwd=str(tmp_path), shell_type="auto", timeout=30)
    assert res7.data.exit_code == 0, res7.data.stderr
    assert "跳至第5页 ¥2025.76" in res7.data.stdout


def test_wrap_windows_powershell_utf8_plan_behavior() -> None:
    ps_plan = (["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", "Get-Location"], False, "powershell")
    wrapped = patch_mod._wrap_windows_powershell_utf8_plan(ps_plan, is_windows=True, disable_utf8_patch=False)
    assert wrapped[0][-1].startswith(patch_mod._PS_UTF8_PREFIX)
    assert wrapped[0][-1].endswith("Get-Location")

    # Skip when script already configures OutputEncoding or begins with param(...)
    custom_enc = (["powershell.exe", "-Command", "$OutputEncoding=[Text.Encoding]::ASCII; echo hi"], False, "powershell")
    assert patch_mod._wrap_windows_powershell_utf8_plan(custom_enc, is_windows=True, disable_utf8_patch=False) == custom_enc

    param_plan = (["powershell.exe", "-Command", "param($x) echo $x"], False, "powershell")
    assert patch_mod._wrap_windows_powershell_utf8_plan(param_plan, is_windows=True, disable_utf8_patch=False) == param_plan

    # No-op on non-Windows or when opted out
    assert patch_mod._wrap_windows_powershell_utf8_plan(ps_plan, is_windows=False, disable_utf8_patch=False) == ps_plan
    assert patch_mod._wrap_windows_powershell_utf8_plan(ps_plan, is_windows=True, disable_utf8_patch=True) == ps_plan

