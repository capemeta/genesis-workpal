---
id: F_20261228_1106_workbench-rpa-2b-deps-and-dynamic-binding
type: F
title: 应用助理操作核验第 2B 轮（参数依赖分析与动态数据绑定）实施记录
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-28
designs: []
design_note: 对照 docs/workpal/应用助理/应用助理操作结果核验与局部恢复优化设计_2026-12-28.md 第 8.2～8.4、2.4 节与分批交接文档第 2B 轮。
modules:
  - jiuwenswarm/genesis_workbench
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench
files:
  - jiuwenswarm/genesis_workbench/automation_dependencies.py
  - jiuwenswarm/genesis_workbench/automation_flow.py
  - jiuwenswarm/genesis_workbench/task_drafts.py
  - jiuwenswarm/genesis_workbench/callable_flows.py
  - jiuwenswarm/genesis_workbench/automation_runner.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TaskMaintenance.tsx
  - tests/unit_tests/genesis_workbench/test_2b_dependencies_and_binding.py
---

# 应用助理操作核验第 2B 轮实施记录

## 1. 范围与外部参考借鉴

覆盖验收编号 **G5-02～04、G5-08、G5-14～15、G5-18**（贯穿场景 10、11）：
- 借鉴 Astron RPA `useFlowStore.ts:196`（`flowVariableUpdate`）递归遍历所有表单与条件槽位思想，但不采用自由文本正则全局替换，改用 WorkPal 结构化 AST 绑定；
- 借鉴 OpenRPA `Workflow.cs:590`（`ParseParameters`）与 `WFDesigner.xaml.cs:544`（`GetParameters`）从规范定义单一事实源重建参数并区分方向，但不照搬全量清空（`Parameters.Clear()`），而是严格保留用户声明与旧版未知来源参数；
- 借鉴 Astron RPA `datatable.py:223, 244` 显式 1-based 列位置与列名转换，拒绝越界、结构变化与空白/重复业务键。

## 2. 核心实现

- **[automation_dependencies.py](../../../jiuwenswarm/genesis_workbench/automation_dependencies.py)**（新增纯分析模块）：递归遍历步骤、循环、`flow.if`（`then`/`else`）、`when`/`filter`/`post_assert` 条件和 `data.extract_fields` 生产者，区分运行级手填输入、逐行列与步骤产物，检出悬空变量/输入/目标/列引用；仅清理前序受信任文档中标记 `origin == "compiler_generated"` 且无外部契约、零引用的参数，保留用户自定义与旧版来源不明参数并产出告警。
- **[automation_flow.py](../../../jiuwenswarm/genesis_workbench/automation_flow.py)** & **[task_drafts.py](../../../jiuwenswarm/genesis_workbench/task_drafts.py)**：`compile_teaching_note` 写入 `origin="compiler_generated"`；修订预览（`preview_only=True`）与提交共用 `apply_dependency_cleanup_and_diff`，有断引用时预览列出 `blocking_reasons`、提交抛 `FlowError("dangling_reference")` 保持 `head` 不变；`describe_automation_draft` 输出统一 `catalog.effective_inputs` 与 `summary.parameters`。
- **[callable_flows.py](../../../jiuwenswarm/genesis_workbench/callable_flows.py)** & **[TaskMaintenance.tsx](../../../jiuwenswarm/channels/web/frontend/src/genesis/workbench/TaskMaintenance.tsx)**：目录提取、必填校验、提案预览与维护页弹窗统一消费 `analyze_automation_dependencies` / `effective_inputs`；提案绑定 `flow_definition_digest` 与 `flow_revision`，流程修订后旧提案以 `409 WORKBENCH_PROPOSAL_STALE` 拒绝。
- **[automation_runner.py](../../../jiuwenswarm/genesis_workbench/automation_runner.py)** & **[runtime_bridge.py](../../../jiuwenswarm/genesis_workbench/runtime_bridge.py)**：新增 `DatasetBindingSpec` 与统一校验入口 `_load_and_validate_dataset_rows`（`dry_run`/`preflight`/`execute` 共用）；禁止固定来源被替换或覆盖、禁止试跑生成伪键；`runtime_upload` 强制校验 1-based 列序号、`columns_digest`、`draft_id` 与服务端重算 `binding_digest` 并纳入令牌与试跑证据。

## 3. 验证结果

- 定向与全量回归：`.venv\Scripts\python.exe -m pytest tests\unit_tests\genesis_workbench\test_2b_dependencies_and_binding.py tests\unit_tests\genesis_workbench\test_callable_flows.py tests\unit_tests\genesis_workbench\test_rpa_1a_draft_dataset_grouping.py tests\unit_tests\genesis_workbench\test_automation_m5_dataset_heal.py tests\unit_tests\genesis_workbench\test_automation_a3.py tests\unit_tests\genesis_workbench\test_2a_run_version_and_isolation.py -q --no-cov` → **53/53 PASSED**。
- 前端准入与双语测试：`npm run test:workbench-automation-admission` + `npm run test:i18n-locales` → **15/15 PASSED**。
