"""Unit tests for genesis_fs_patch (ReadFileTool non-UTF-8 total_lines=0 deadlock fix)."""

from __future__ import annotations

from pathlib import Path

import pytest

from jiuwenswarm import genesis_fs_patch as fs_patch


@pytest.mark.asyncio
async def test_non_utf8_file_overwrite_deadlock_fixed_by_patch(tmp_path: Path) -> None:
    from openjiuwen.core.sys_operation import LocalWorkConfig, SysOperation, SysOperationCard
    from openjiuwen.harness.tools import filesystem as fs_mod
    from openjiuwen.harness.tools.filesystem import ReadFileTool, WriteFileTool

    target = tmp_path / "profile_gbk.py"
    # Write a non-UTF-8 (GBK) multi-line file like Windows bash heredoc produces.
    gbk_content = "# 订单分析脚本\nline2 = '短袖T恤'\nline3 = '完成'\nline4 = '取消'\n"
    target.write_bytes(gbk_content.encode("gbk"))

    card = SysOperationCard(
        id="test_genesis_fs_patch_card",
        mode="local",
        work_config=LocalWorkConfig(work_dir=str(tmp_path)),
    )
    sys_op = SysOperation(card)
    read_tool = ReadFileTool(operation=sys_op)
    write_tool = WriteFileTool(operation=sys_op)

    resolved = str(target.resolve())
    fs_mod._FILE_READ_REGISTRY.pop(resolved, None)
    fs_patch.reset_filesystem_read_state_patch()

    try:
        # Reproduce the upstream deadlock without patch: total_lines stays 0.
        raw_before = await read_tool._read_raw_text_for_edit_state(resolved)
        assert raw_before is None

        # Install patch (idempotent).
        assert fs_patch.install_filesystem_read_state_patch() is True
        assert fs_patch.install_filesystem_read_state_patch() is True

        # Partial read followed by remaining lines should cover total_lines=4.
        r1 = await read_tool.invoke({"file_path": resolved, "offset": 0, "limit": 2})
        assert r1.success is True
        state1 = fs_mod._FILE_READ_REGISTRY.get(resolved)
        assert state1 is not None
        assert state1.total_lines == 4

        # Partial read alone still blocks overwrite with the REAL line count (not 0).
        w_partial = await write_tool.invoke({"file_path": resolved, "content": "# rewritten\n"})
        assert w_partial.success is False
        assert "of 4 lines" in (w_partial.error or "")

        # Reading the rest completes coverage and unlocks full-file overwrite.
        r2 = await read_tool.invoke({"file_path": resolved, "offset": 2, "limit": 10})
        assert r2.success is True

        w_full = await write_tool.invoke({"file_path": resolved, "content": "# clean utf-8\nprint('订单')\n"})
        assert w_full.success is True, w_full.error
        assert target.read_text(encoding="utf-8") == "# clean utf-8\nprint('订单')\n"
    finally:
        fs_mod._FILE_READ_REGISTRY.pop(resolved, None)
        fs_patch.reset_filesystem_read_state_patch()


@pytest.mark.asyncio
async def test_read_raw_fallback_returns_none_for_missing_and_directory(tmp_path: Path) -> None:
    from openjiuwen.core.sys_operation import LocalWorkConfig, SysOperation, SysOperationCard
    from openjiuwen.harness.tools.filesystem import ReadFileTool

    card = SysOperationCard(
        id="test_genesis_fs_patch_edges",
        mode="local",
        work_config=LocalWorkConfig(work_dir=str(tmp_path)),
    )
    sys_op = SysOperation(card)
    read_tool = ReadFileTool(operation=sys_op)

    fs_patch.reset_filesystem_read_state_patch()
    assert fs_patch.install_filesystem_read_state_patch() is True
    try:
        assert await read_tool._read_raw_text_for_edit_state(str(tmp_path)) is None
        assert await read_tool._read_raw_text_for_edit_state(str(tmp_path / "does_not_exist.txt")) is None
    finally:
        fs_patch.reset_filesystem_read_state_patch()
