---
id: F_20261228_1033_workbench-rpa-1a-draft-dataset-grouping
type: F
title: 应用助理轻量 RPA 第 1A 轮（原稿与同名重编保护、CSV/XLSX 无损导入与列映射、连续编组与预览）实施记录
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-28
designs: []
design_note: 对照 docs/workpal/应用助理/应用助理操作结果核验与局部恢复优化设计_2026-12-28.md 第 8.1、8.2(预览协议)、8.3、8.4、9.1、10.5 节与分批交接文档第 1A 轮。
modules:
  - jiuwenswarm/genesis_workbench
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench
  - jiuwenswarm/channels/web/frontend/src/i18n/locales
files:
  - jiuwenswarm/genesis_workbench/task_drafts.py
  - jiuwenswarm/genesis_workbench/automation_dataset.py
  - jiuwenswarm/genesis_workbench/automation_flow.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchApi.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/automationAdmission.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/AutomationBatchModal.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TeachingPanel.tsx
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - tests/unit_tests/genesis_workbench/test_rpa_1a_draft_dataset_grouping.py
  - jiuwenswarm/channels/web/frontend/tests/workbenchAutomationAdmission.test.mjs
---

# 应用助理轻量 RPA 第 1A 轮实施记录

## 1. 背景与范围

按 2026-12-28 新版设计方案与分批交接文档完成独立起点 **第 1A 轮（先保护原稿、导入列和编组范围）**，覆盖验收编号 **G5-01、G5-05～07、G5-09～11** 及贯穿场景 10、11 的 1A 范围。动态上传跨次绑定留给 2B，历史恢复留给 3D，不做重编替换。

## 2. 核心实现

- **[task_drafts.py](../../../jiuwenswarm/genesis_workbench/task_drafts.py)**：
  - `compile_teaching_note` 在 `writing(task_id)` 锁内先比对当前草稿：仅未修订初稿且完全一致时幂等返回原版本；已有修改或定义差异时抛 `409 WORKBENCH_COMPILE_NAME_CONFLICT`，不覆盖 `head["current"]`，原 `.note` 字节不变。
  - `revise_automation_draft` 支持 `preview_only=True` 内存预览，校验 `expected_edit_version` 后返回 `loop_step_ids`、`outside_step_ids`、`formal_write_eligible`，零磁盘写入。
- **[automation_dataset.py](../../../jiuwenswarm/genesis_workbench/automation_dataset.py)**：
  - 新增 `_col_index_to_letter`、`_build_unique_headers_and_columns`、`parse_tabular_bytes_detailed`、`_check_xlsx_uncompressed_limit`（100 MiB）与 `_row_to_lossless_dict`：先预留所有原生非空规范化表头再为重复/空标题生成 ≤ 64 字符唯一键，保存 1-based `columns`、`columns_digest`、`rows_sha256`；拒绝超 80 列或超表头非空数据（`WORKBENCH_DATASET_TOO_WIDE`）；`get_meta` 与 `iter_rows` 校验表头唯一性与行文件摘要。
- **[automation_flow.py](../../../jiuwenswarm/genesis_workbench/automation_flow.py)**：
  - `AutomationRevisionRequest` 增加 `preview_only: bool = False`；新增 `_select_contiguous_top_level_steps` 统一约束 `upgrade_batch` 与 `upgrade_dataset_batch`，分别拒绝 `empty_step_selection`、`duplicate_step_selection`、`invalid_step_selection`、`nested_loop_forbidden`、`non_contiguous_step_selection`。
- **[runtime_bridge.py](../../../jiuwenswarm/genesis_workbench/runtime_bridge.py)**：`_RUNTIME_DETAIL_KEYS` 注册 `"WORKBENCH_COMPILE_NAME_CONFLICT": "workbenchTeaching.compileNameConflict"`。
- **前端与双语**（`workbenchApi.ts`、`automationAdmission.ts`、`AutomationBatchModal.tsx`、`TeachingPanel.tsx`、`zh.json`、`en.json`）：
  - 取消 `includes()` 模糊匹配、位置下标兜底与默认首列业务键，仅精确唯一非重名才预选，重名列选项带列字母提示，缺失业务键提交前拦截；`TeachingPanel` 区分 `WORKBENCH_COMPILE_NAME_CONFLICT` 展示专用中英文提示。

## 3. 验证与回归结果

- **1A 验收与上游回归（Python）**：`test_rpa_1a_draft_dataset_grouping.py`（5 项，含 FastAPI HTTP 入口）+ `test_teaching_automation_m1.py`、`test_automation_m5_dataset_heal.py`、`test_automation_m2_m3.py`、`test_automation_m4_safety.py`、`test_automation_a3.py` → **69/69 PASS**。
- **前端与双语回归**：`npm run test:workbench-automation-admission`（7/7）+ `npm run test:i18n-locales`（8/8）→ **15/15 PASS**。
