---
id: F_20261228_1114_workbench-rpa-2c-jsonl-and-resume-admission
type: F
title: 应用助理操作核验第 2C 轮（JSONL 完整性校验与续跑准入前移）实施记录
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-28
designs: []
design_note: 对照 docs/workpal/应用助理/应用助理操作结果核验与局部恢复优化设计_2026-12-28.md 第 5.4～5.6、2.4 节与分批交接文档第 2C 轮。
modules:
  - jiuwenswarm/genesis_workbench
files:
  - jiuwenswarm/genesis_workbench/jsonl_integrity.py
  - jiuwenswarm/genesis_workbench/automation_runner.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - tests/unit_tests/genesis_workbench/test_2c_jsonl_integrity_and_resume.py
---

# 应用助理操作核验第 2C 轮实施记录

## 1. 范围与外部参考借鉴

覆盖验收编号 **G2-14～17、G2-27**（贯穿场景 3、5、13）：
- 借鉴 `open-skydive/src/openskydive/telemetry.py:62`（`iter_run`）及 `tests/test_replay_tail.py:19/48/58/68` 以二进制 LF 边界逐行严格 UTF-8 解码与物理行号/未闭合尾行分类思路；
- 严格拒绝照搬回放容错（绝不忽略坏尾行继续、绝不截断/补写/自动修复原件、不动 `history_store.py` 会话 `turns.jsonl`）。

## 2. 核心实现

- **[jsonl_integrity.py](../../../jiuwenswarm/genesis_workbench/jsonl_integrity.py)**（新增独立校验与逻辑输出契约模块）：
  - `read_jsonl_strict` 以二进制 `b"\n"` 切分物理行（兼容 CRLF，字符串内 U+2028/U+2029 不拆行），逐行严格 UTF-8 解码与 JSON 解析，精确分类 `tail_incomplete`（`truncated_json` / `truncated_utf8`）、`invalid_utf8`、`invalid_json`、`invalid_record`、`sequence_mismatch`、`missing_trailing_lf`、`content_conflict`；返回文件种类、物理行号、已验证条数与受控字节偏移，不向文案泄漏原行数据或绝对路径；
  - `compute_extract_output_id`、`read_extracted_jsonl_strict` 与 `append_extracted_record_durable`（完整 LF + `flush` + `os.fsync`）为本轮与 3A 提供统一去重、内容冲突拦截与持久化顺序契约。
- **[automation_runner.py](../../../jiuwenswarm/genesis_workbench/automation_runner.py)**：
  - `RowLedger` 接入 `read_jsonl_strict`：仅在整份校验通过、具备终止 LF 且持有独占运行锁时收敛悬空 `dispatching` 为 `unknown_outcome`；缺终止 LF 或尾行损坏时保留原件零修改并禁止追加；
  - 新增 `_validate_resume_preconditions` 前移至 `preflight` 与 `execute` 消费新确认令牌之前（同步覆盖只读续跑与正式续跑），在运行互斥锁内校验归属、状态（拒 `waiting_heal`/`running`/`completed`/`failed`）、修订/输入/数据集/绑定范围、两份 JSONL 完整性与检查点领先、悬空派发与未决行，不合格请求零新令牌消耗、零写入；已消费 `request_id` 仍走 `replay_only` 回放原结果；
  - `extracted.jsonl` 续跑计数、去重与落盘统一接入 `read_extracted_jsonl_strict` / `append_extracted_record_durable`。
- **[runtime_bridge.py](../../../jiuwenswarm/genesis_workbench/runtime_bridge.py)**：账本与抽取 Excel 导出拦截 `status == "running"`（返 `409 WORKBENCH_RUN_BUSY`，避免将活动写入窗口误判为损坏）；抽取导出复用 `read_extracted_jsonl_strict(..., require_trailing_lf=False)`（完整无 LF 尾行可只读导出，坏行或内容冲突返 409 拒绝交付残缺 Excel）。

## 3. 验证结果

- 定向与 1A～2C 全量回归：`.venv\Scripts\python.exe -m pytest tests\unit_tests\genesis_workbench\test_2b_dependencies_and_binding.py tests\unit_tests\genesis_workbench\test_2c_jsonl_integrity_and_resume.py tests\unit_tests\genesis_workbench\test_2a_run_version_and_isolation.py tests\unit_tests\genesis_workbench\test_1b_wait_and_recipe_freshness.py tests\unit_tests\genesis_workbench\test_rpa_1a_draft_dataset_grouping.py tests\unit_tests\genesis_workbench\test_callable_flows.py tests\unit_tests\genesis_workbench\test_automation_a3.py tests\unit_tests\genesis_workbench\test_automation_m4_safety.py tests\unit_tests\genesis_workbench\test_automation_m5_dataset_heal.py -q --no-cov` → **66/66 PASSED**。
- `history_store.py`（会话 `turns.jsonl`）保持零改动。
