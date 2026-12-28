---
id: F_20261228_0510_workbench-automation-group-a-closure
type: F
title: 应用助理第二轮（A-4～A-6）与能力组 A 全量收口记录
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-28
designs: []
design_note: 依据 docs/workpal 下应用助理浏览器自动化专项设计第 3～5、13.2、14.1～14.4、15 节与七轮交接提示词，无独立 D 编号。
modules:
  - jiuwenswarm/genesis_workbench
  - jiuwenswarm/channels/desktop/electron
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench
  - tests/unit_tests/genesis_workbench
  - tests/electron
files:
  - jiuwenswarm/genesis_workbench/automation_runner.py
  - jiuwenswarm/genesis_workbench/automation_safety.py
  - jiuwenswarm/genesis_workbench/task_planning.py
  - jiuwenswarm/genesis_workbench/multi_source.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/genesis_workbench/verification.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchApi.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/automationAdmission.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TaskMaintenance.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TaskDraftCards.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/FlowProposalCard.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/verification.ts
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - tests/unit_tests/genesis_workbench/test_automation_pagination_failures.py
  - tests/unit_tests/genesis_workbench/test_automation_a6_consistency.py
  - tests/unit_tests/genesis_workbench/test_automation_m2_m3.py
  - tests/unit_tests/genesis_workbench/test_workbench_multitab_phase1.py
  - tests/electron/workbench_automation_m2_m3.test.cjs
  - jiuwenswarm/channels/web/frontend/tests/workbenchAutomationAdmission.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/workbenchMultiSourceVerification.test.mjs
---

# 应用助理第二轮（A-4～A-6）与能力组 A 全量收口记录

## 1. 背景与源码核对

- 上游交接基线：[A-3 记录](F_20261227_2340_workbench-automation-admission.md)、[S_05 有效契约](../specs/jiuwenswarm/genesis_workbench/S_05_write_effect_recovery.md)、专项设计 `docs/workpal/应用助理/应用助理浏览器自动化与可信执行架构优化设计_2026-12-26.md`（第 3～5、13.2、14.1～14.4、15 节）。
- 按顺序逐包完成 A-4（翻页与停止条件）→ A-5（多来源全量意图）→ A-6（对话、历史和界面一致），未提前实施 Group B 定位重构或 Group C 完整分页能力。

## 2. 分包实现摘要

### A-4 翻页与停止条件

- 在 `automation_runner.py` 新增纯函数 `decide_run_status` 与 `build_run_receipt`，为 `UnifiedAutomationRunner` 增加可注入单调时钟 `clock_fn`。
- 升级 `run_table_loop`：维护 `traversal[step_id]`（`scope`、`state`、`confirmed_pages`、`last_page`、`expected_rows`、`distinct_keys`、`reason`）；使用 `effective_strategies(next_ref)` 覆盖扫描与翻页点击；翻页动作最多派发一次，之后只读轮询直至连续两次非 busy 的页码和键集稳定（每次采样校验取消、权限与蒙层信号），稳定后才更新确认页数。
- 明确区分 `LAST_PAGE_CONFIRMED`、`PAGES_MISSING`、`PAGER_NOT_FOUND`、`PAGER_AMBIGUOUS`、`PAGER_ACTION_FAILED` / `WORKBENCH_TARGET_UNVERIFIED`、`NO_PAGE_PROGRESS`、`COLLECTION_PAGE_GAP`、`COLLECTION_TOTAL_CONFLICT`、`COLLECTION_SNAPSHOT_CHANGED`、`COLLECTION_SCOPE_MISMATCH`、`PAGE_LIMIT_REACHED`、`MAX_ROWS_REACHED`、`RESCAN_LIMIT_REACHED`；未闭合范围或上限命中一律暂停并短路后续步骤。
- 优化本页只读跳过行评估（在当前扫描快照内原地记录 `skipped_condition` / `uncertain`，仅在真实派发命中行后重扫），保持 shrink-on-mutate 正确性同时将 100 页 1000 行扫描次数从 1499 降至 799。
- `workbench_automation_dom.cjs::scanTablePageDom` 增加可选 `pager` 遥测（保留 `nextButtonState` 兼容）；公开入口继续拒绝未获准的跨页写请求。

### A-5 多来源全量意图

- 在 `task_planning.py` 提取共享门禁 `enforce_tab_source_scope`，在 `multi_source.py::run_multi_source_collection` 调用浏览器桥前统一强制校验：
  - 修复单一 JSP 表确定性选择（不再写死 `all_pages=False`）；
  - 修复模型选 DOM 路径的提示词与后置收敛（全量请求继承 `all_pages=True`，当前页请求强制截断模型扩页）；
  - 修复已保存配方命中路径（宽配方在当前页请求下不再扩大为全量，跨页请求为 0）；
  - 缺少 `guided_auto` 或 `fetch_paginated` 或页签授权时，在桥调用前显式拒绝（0 次桥调用）。
- `workbench_toolset.py::can_deliver_multi_source_observed` 与 `verification.py::TurnEvidence._missing` 在采集来源数少于 `tab_plans` 时显式标记 `scope` 缺失，禁止把部分来源包装为全量。

### A-6 对话、历史和界面一致

- `runtime_bridge.py` 中对话 `kind="automation_flow"` 工具返回附带 `run_id`、`traversal`、`outcome_summary` 与严格 `ok`（任一失败/未知/未开始或受限遍历均 `ok=False`）；`/ledger/export` 通过 `automation_runner_for` 与 `build_run_receipt` 导出，并捕获损坏账本异常。
- `automation_safety.py::export_ledger_xlsx` 消费规范 `receipt`：非 `completed` 绝不写 `"正常完成"`，完整输出七项互斥统计与 `traversal` 字段，显式保留 `0` 并以 `"未知"` 表示 `None`，旧版记录输出 `"旧版运行，覆盖范围未记录"`。
- 前端 `workbenchApi.ts`、`automationAdmission.ts`、`TaskMaintenance.tsx`、`TaskDraftCards.tsx`、`FlowProposalCard.tsx`、`verification.ts` 共用 `isStrictlyCompletedReceipt`、`formatOptionalInteger` 与 `describeLedgerRowState`，区分显式 `0`/`false`/`null`/缺失/未知；同步补齐 `zh.json` 与 `en.json` 对称文案并清除重复键 `MAX_ROWS_REACHED`。

## 3. 验证与性能基线

- **Python A 组核心回归**（`test_automation_*.py`、`test_callable_flows.py`、`test_workbench_multitab_phase1.py`）：117 passed（含 A-1～A-6 公开 Runner、HTTP 路由与内部解释器夹具）。
- **Python 上游回归**（`test_dom_read.py`、`test_observed_recipes.py`、`test_workbench_datasets.py`、`test_workbench_crosstab_phase2.py`、`test_workbench_reconciliation.py`、`test_workbench_calculation_evidence.py`、`test_workbench_field_integrity.py`）：95 passed。
- **Electron / 真实 Chromium Playwright**：131/131 + 7/7（A30/X01/X02）+ Electron WebContents 真实集成测试 `workbench_automation_a1.integration.cjs`（exit 0）。
- **前端测试与转译**：`test:workbench-automation-admission`（5/5）、`workbenchMultiSourceVerification.test.mjs`（4/4）、`test:workbench-ux-helpers`（17/17）、`test:workbench-history-mentions`、 `test:workbench-sso-badge`（8/8）、`test:i18n-locales`（8/8），以及 8 个变更 TS/TSX 文件 `esbuild` 转译检查（exit 0）。
- **§14.4 性能对比实测**（`test_section_14_4_performance_baseline_single_page_vs_100_pages_1000_rows`）：
  - 单页 10 行（3 命中）：`65.8 ms`，峰值内存 `172.8 KB`，`scan_calls = 7`，`next_clicks = 0`，`llm_calls = 0`。
  - 100 页 1000 行（300 命中）：`3160.73 ms`，峰值内存 `3058.6 KB`（约 3.0 MB），`scan_calls = 799`（跳过行原地评估优化前为 1499，下降 46.7%），`next_clicks = 99`，`llm_calls = 0`。

## 4. 代码审查与收敛

- 遵循 `review-fix-rereview` 与 `jw-review` 执行 2 轮闭环：
  - 第 1 轮修复：`en.json`/`zh.json` 重复键去重；`run_table_loop` 非命中跳过行消除冗余重扫；`verification.ts` 保留单页上限提示原格式同时支持 `null -> 未知`；`TaskDraftCards.tsx` 改用 `isStrictlyCompletedReceipt` 避免快捷入口误标绿；`runtime_bridge.py::export_automation_run_ledger` 改用 `automation_runner_for` 并增加损坏账本异常转换。
  - 第 2 轮全链路复审与复测：无新增实质问题，所有 117 + 95 + 131 + 7 + 前端套件全绿收敛。

## 5. 能力组 A 放行与第三轮（B 组）交接

- **放行判定**：能力组 A（A01～A35、X01～X04）全部合成夹具、跨端契约、真实 Chromium/Electron 集成与 §14.4 性能基线已满足研发放行门槛，**可进入第三轮（B-1 → B-2 → B-3）**。
- **生产仍受限项（不盲目放开）**：
  1. 真实生产业务批写仍依赖按业务系统注册受信只读 `WriteContract`（当前默认空注册、失败关闭）；
  2. 公开入口默认禁止未冻结键集的跨页批写与多写循环，完整跨页采集与动态断点留待第四轮（C 组）；
  3. 未授权自动保存控件默认保持关闭零输入。
- **第三轮入口**：先读专项设计第 2.4、6、14.1.1、16.2 节（B01～B15、X05～X07），核对 `workbench_automation_dom.cjs`、`workbench_targets.cjs`、`target_mcp_wrapper.cjs` 与 `workbench_nav/`，按 B-1 → B-2 → B-3 顺序实施。
