---
id: F_20261226_0455_workbench-multitab-phase1
type: F
title: 应用助手跨系统多标签连接池与多源 SQL 联合分析（Phase 1）实施记录
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-26
designs: [D-20261226-0340-workbench-multitab-pool-and-multisource]
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/channels/web/frontend]
files:
  - jiuwenswarm/genesis_workbench/browser_pool.py
  - jiuwenswarm/genesis_workbench/multi_source.py
  - jiuwenswarm/genesis_workbench/tab_opening.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/task_planning.py
  - jiuwenswarm/genesis_workbench/task_execution.py
  - jiuwenswarm/genesis_workbench/execution_contract.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/genesis_workbench/sql_query.py
  - jiuwenswarm/genesis_workbench/datasets.py
  - jiuwenswarm/genesis_workbench/verification.py
  - jiuwenswarm/genesis_workbench/navigation/adapter.py
  - jiuwenswarm/genesis_workbench/navigation/ask.py
  - jiuwenswarm/genesis_workbench/navigation/engine.py
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/types.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchApi.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/useWorkbenchStore.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchUxHelpers.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchDiagnostics.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchNavChoiceCard.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchAiDrawer.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/verification.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbench.css
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - tests/unit_tests/genesis_workbench/test_workbench_multitab_phase1.py
  - tests/unit_tests/genesis_workbench/test_workbench_navigation_engine.py
  - jiuwenswarm/channels/web/frontend/tests/workbenchMultiSourceVerification.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/workbenchUxHelpers.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/workbenchDiagnostics.test.mjs
---

# 应用助手跨系统多标签连接池与多源 SQL 联合分析（Phase 1）实施记录

## 1. 实施概况

依据设计 `D-20261226-0340-workbench-multitab-pool-and-multisource`，完成跨系统多标签协同 **Phase 1（I-01 至 I-05）** 全链路落地，并完成一轮全链路最佳实践优化与 `/review-fix-rereview` 复审收口。

### 关键实现定位

- **I-01 多标签 LRU 连接池**：新增 `jiuwenswarm/genesis_workbench/browser_pool.py`（`WorkbenchBrowserPool`、`BrowserPoolSlot`），替代原单槽 `_WorkbenchBrowserRouter.secondary`（保留兼容别名）。实现默认 2 槽（上限 4）回合内 LRU 复用、回合终态经 `_release_browser_turn` 立即全释、120s 长回合兜底空闲回收、`config_digest` 漂移重建、`TAB_CLOSED`/`TARGET_ORIGIN_CHANGED`/`IDENTITY_CHANGED` 故障槽位即时摘除，以及 `call_tool()`（取锁）与 `read_tab_unlocked()`（持锁断言）显式锁分层。
- **I-02 标签解析与 `AMBIGUOUS_TAB` 消歧**：在 `tab_opening.py` 新增 `sanitize_open_tabs`、`safe_tab_url_path`、`TabChoiceOption`、`TabChoiceTokenStore`（含一次性 `wbtab_*` 令牌与 `session_pins`）；`runtime_bridge.py` 接入 `_authorize_open_tabs` 零信任鉴权（拒绝未授权应用、越域及空 URL 次标签）、`tab_choice`/`open_tabs` 受理校验、精确名称匹配优先于子串匹配以及 Phase 2A 全目标标签前置预检。
- **I-03 `NavigationEngine(tab_id)` 端到端贯通**：`navigation/ask.py` 为 `_confirmed_aliases`/`_rejected_targets` 增加 `(origin, tab_id)` 隔离键（兼容无作用域历史调用方）；`navigation/adapter.py` 在每次次标签调用前强制复核 `origins_for_tab` 并在 `tool.start`/`tool.end` 与 `diag_context` 透传 `tab_id`；`runtime_bridge.py` 按目标 `tab_id` 解析 `target_app_id`、`origin` 与对应 `NavMemoryStore`，并解除 `_invoke_callable_flow` 仅主标签导航限制。
- **I-04/I-05 `route="multi_source"` 与 SQL 联合分析交付**：
  - 独立编排模块 `jiuwenswarm/genesis_workbench/multi_source.py`（`MultiSourceContext`、`authorize_open_tabs`、`extract_column_labels`、`resolve_tab_for_plan`、`probe_single_tab`、`run_multi_source_collection`）：将跨标签鉴权、Phase 2A 前置消歧、单标签探活、三阶轻选源与串行采集从 `runtime_bridge.py` 抽离，为 Phase 2/3 预留清晰边界。
  - `task_planning.py` 新增 `TabReadPlan`、`route="multi_source"`、`NavigationTarget.tab_id/app_hint`、`try_select_tab_source_deterministically`（0-LLM）与单次轻量 `select_tab_source`，并在 `TaskIntent.gaps()` 守卫所有目标源落盘 + 至少 1 份 `sql_query` 结果 + 显式交付物；同步修复 `_EXCLUSION_SIGNAL_RE` 中裸字 `别` 误匹配「分别/类别/级别」的问题。
  - `execution_contract.py` 在 `route="multi_source"` 仅开放 `_COMPUTE_AND_DELIVER`（+ 可选 Excel/知识库），彻底屏蔽浏览器采/写工具。
  - `task_execution.py` 抽离纯采集原语 `collect_browser_source` 供 `execute_data` 与 `multi_source.run_multi_source_collection` 共用。
  - `datasets.py` 白名单支持可选脱敏 `source_app_name`、`source_menu_path`（向后兼容旧 `storage_version=2`）；`sql_query.py` 在 `save_as_dataset=True` 时透传完整 `saved_meta`（修复 `workbench_query_datasets` 结果进入 `evidence.evaluate()` 缺少 `records_sha256` 触发 `409 WORKBENCH_EVIDENCE_CHANGED` 的既有隐患），并在多表查询返回 0 行时返回脱敏 `empty_result_hint`（含安全样例、空格检测、PII 形状脱敏与空表诊断）；`verification.py` 自动过滤被后续非空 SQL 替代的 0 行尝试回执。
  - `workbench_toolset.py` 新增 `hard_collection_failure`、`can_deliver_multi_source_observed` / `can_deliver_any_observed_review`，并在 `route="multi_source"` 服务端强制 `effective_save=True` 防止 LLM 误传 `save_as_dataset=False` 导致 `sql_summaries` 缺失。
  - `verification.py` 与前端 `verification.ts`、`workbenchUxHelpers.ts`（`parseWorkbenchTurnRecovery`、`shouldAppendRecoveryExtraHint`）、`workbenchDiagnostics.ts`、`WorkbenchNavChoiceCard.tsx`、`WorkbenchAiDrawer.tsx`、`useWorkbenchStore.ts`、`workbenchApi.ts`、`types.ts`、`zh.json`/`en.json` 贯通 `open_tabs`、`choose_tab` 选卡、目标系统徽章与宿主签名 `sql_summaries`（支持链式多步 SQL 传递溯源 `source_notes`）展示。

## 2. 实际决策与设计偏差

- **独立抽离 `multi_source.py`**：将多标签授权、前置解析、探活与三阶选源采集从 `runtime_bridge.py` 抽离成独立模块（`runtime_bridge.py` 净减约 400 行），与 `browser_pool.py`、`navigation/` 并列，降低后续 Phase 2/3 改动耦合。
- **全目标标签前置预检（Phase 2A，优于初版串行解析）**：在全链路审查中发现，若 B、C 两应用均各开 2 标签且逐个边解析边采集，Turn 2 会在发现 C 歧义前白采 A/B 并破坏 `phase="preflight"`。实现中改为在任何导航或采集前统一预检解析全部 `tab_plans`，零浪费完成多应用串行消歧。
- **第二轮全链路审查与加固（#1–#7 + 3 项边界修复）**：
  1. 前端 SSE `turn.incomplete` 解析器抽出纯函数 `parseWorkbenchTurnRecovery`，补齐 `choose_tab` / `tab_token` / `target_app_name` / `tab_options` 与 `workbenchDiagnostics.ts` 引导码白名单。
  2. 次标签 `nav_choice` 彻底隔离于主标签 Stage-1 上下文；`already_open=True` 时按 `authorized_open_tabs` 精确解析目标 `app_id`；同标签多计划时 `chosen_nav` 单次消费防串用；`pending_nav_memories` / `memory_hit_turns` 升级为列表避免跨系统串行导航覆盖早先应用记忆。
  3. `tab_choice` 消费后立即对照实时 `authorized_open_tabs` 做 TOCTOU 复验，标签已关闭或漂移时 `unpin_tab` 并返回 `workbenchPlan.expired`。
  4. `workbench_query_datasets` 在 `multi_source` 路由服务端强制落盘 `save_as_dataset=True`，`verification.py:_build_sql_summary` 传递展开链式 SQL 的叶级源 `source_notes`，保证 `captured_at` 与 `partial` 警示不丢失。
  5. 将宿主 `tableAlignment` 脱敏 `column_labels` 透传至 `collected_catalog`，提升 SQL `JOIN` 列名理解准确率。
- **既有缺陷顺手修复**：
  1. `sql_query.py:query_datasets` 原返回结构漏传 `saved_meta` 的 `records_sha256`/`derivation` 等字段，导致真实 SQL 结果在 `verification.py:evaluate` 必报 `WORKBENCH_EVIDENCE_CHANGED`，已修复并经真实 SQLite 端到端测试验证。
  2. `task_planning.py:_EXCLUSION_SIGNAL_RE` 原正则裸匹配「别」导致「分别从 A/B/C 采集」误报未计入排除项，已收紧负向前瞻避免误伤常见词。

## 3. 验证结果

- **Python 定向与全量模块回归验证**：
  - 定向核心回归：`$env:PYTHONPATH='.'; .\.venv\Scripts\python.exe -m pytest tests/unit_tests/genesis_workbench/test_workbench_multitab_phase1.py tests/unit_tests/genesis_workbench/test_workbench_navigation_engine.py tests/unit_tests/genesis_workbench/test_observed_recipes.py tests/unit_tests/genesis_workbench/test_workbench_loop2_matrix.py tests/unit_tests/genesis_workbench/test_workbench_staged_planning.py -k "not test_platform_client_timeout_is_10s_and_logs_observability_fields" -q --no-cov` -> **119 passed, 0 failed**（含 `test_workbench_multitab_phase1.py` 13 项覆盖 `MT-V-01`..`MT-V-09`、双多开预检、TOCTOU、次标签确认隔离、强落盘、列标签脱敏、链式 SQL 传递溯源与同标签单次消费）。
  - 全量 `tests/unit_tests/genesis_workbench/` 回归（排除既有无关改动 `test_platform_client_timeout_is_10s_and_logs_observability_fields`）：725+ 用例通过，仅 `test_session_storage.py::test_process_exit_releases_desktop_slot` 为独立桌面锁时序测试。
- **前端测试与类型检查**：
  - `npm run test:i18n-locales`：**8 passed, 0 failed**
  - `npm run test:workbench-diagnostics`：**5 passed, 0 failed**
  - `npm run test:workbench-ux-helpers`：**15 passed, 0 failed**
  - `node --test tests/workbenchMultiSourceVerification.test.mjs`：**2 passed, 0 failed**
  - `npx tsc --noEmit`：退出码 `0`（0 TypeScript 错误）
- **未覆盖范围**：真实 Electron 桌面端 8GB 终端多进程峰值内存压测与真实三系统真机联调耗时测量（待桌面打包联调验证）。

## 4. 遗留与后续

- Phase 2（跨标签表单预填 `target_fill_guard` + `CrossTabResumeTicket` 断点续跑）与 Phase 3（领域专用助理受限委派 + 跨域合规出境交集）仍按总体架构路线图排期，未纳入本次变更。
- 涉及设计状态收口：本特性已就绪待用户确认验收后，可将 `D-20261226-0340-workbench-multitab-pool-and-multisource` 由 `designs/active/` 归档至 `designs/archive/`（`status: shipped`）。
