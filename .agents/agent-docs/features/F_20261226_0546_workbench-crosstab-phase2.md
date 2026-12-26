---
id: F_20261226_0546_workbench-crosstab-phase2
type: F
title: 应用助手跨标签表单预填护栏与轻量断点续跑（Phase 2）实施记录
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-26
designs: [D-20261226-0518-workbench-crosstab-fill-and-resume]
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/channels/desktop/electron, jiuwenswarm/channels/web/frontend]
files:
  - jiuwenswarm/genesis_workbench/resume_ticket.py
  - jiuwenswarm/genesis_workbench/multi_source.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/task_planning.py
  - jiuwenswarm/genesis_workbench/execution_contract.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/genesis_workbench/callable_flows.py
  - jiuwenswarm/genesis_workbench/verification.py
  - jiuwenswarm/channels/desktop/electron/workbench_views.cjs
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/types.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchApi.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchUxHelpers.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/useWorkbenchStore.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchAiDrawer.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchEmbeddedView.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbench.css
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - tests/unit_tests/genesis_workbench/test_workbench_crosstab_phase2.py
  - jiuwenswarm/channels/web/frontend/tests/workbenchUxHelpers.test.mjs
---

# 应用助手跨标签表单预填护栏与轻量断点续跑（Phase 2）实施记录

## 1. 实施概况

依据已批准设计 `D-20261226-0518-workbench-crosstab-fill-and-resume`，完成跨系统多标签协同 **Phase 2（I-01 至 I-06）** 全链路开发与 `/review-fix-rereview` 闭环复审。

### 关键实现定位

- **I-01 目标表单采集契约与轻量续跑票据**：新增 `jiuwenswarm/genesis_workbench/resume_ticket.py`，实现 `FormInspectField`、`FormInspectReceipt`、`PendingFormInspect`、`InspectedTargetForm`（服务端隔离 `fill_guard`，永不暴露给 LLM，二次过滤密码/敏感字段）、`CompletedTabStep`、`WaitingTabStep`、`CrossTabResumeTicket`、`CrossTabResumeStore`（单次原子消费、TTL 30m、`session_id`/`owner_key`/`user_prompt`/`nav_token` 交叉绑定）及 `check_cross_app_write_boundary`（默认拦截企业应用向个人自建 `local:*` 写入）。
- **I-02 Electron 后台视口兜底与回合级表单回调**：
  - `workbench_views.cjs:inspectPage` 对尚未切到前台的嵌入式 0×0 隐藏 `WebContentsView` 临时赋予离屏默认布局尺寸（1280×800，保持 `setVisible(false)`）并触发同步 reflow，保证 `getBoundingClientRect()` 可见性判定准确。
  - `runtime_bridge.py` 新增 `POST /api/v1/genesis/workbench/form-inspected`、`entry.pending_form_inspect` 与 `_inspect_target_form`，通过 SSE `browser.inspect_form.requested` 复用 Electron 原生 `workbench:inspect-page` 签发权威 `fillGuard` 并做实时 `expected_origins` 复验。
- **I-03 跨标签预填工具、规划与跨域门禁**：
  - `task_planning.py` 新增 `TabFillTarget`、`TaskIntent.fill_target`（`route="multi_source"` 带 `fill_target` 放宽至 1..4 源并允许 `action` 目标；`route="action"` 下与 `navigation` 互斥），同步更新 Stage-1 规划提示词与 `_build_bind_schema()` 隔离；`verification.py` 在 `TurnEvidence` 新增 `fill_plan_target_tab` / `fill_plan_count` 解耦 `TaskIntent.gaps()` 签名；1 源无 SQL 预填经 `verification["host_summary"]` 输出确定性摘要并维持 `allow_text=False`。
  - `execution_contract.py` 在 `route="multi_source"` 存在 `fill_target` 且 `guided_auto` + `fill` 权限时仅额外开放 `workbench_propose_fill_plan`（禁裸点/裸填）；`route="action"` 开放 `workbench_inspect_target_form` 与只读 `workbench_inspect_dataset`/`workbench_list_datasets`。
  - `workbench_toolset.py` 新增 `workbench_inspect_target_form`，扩展 `workbench_propose_fill_plan` 支持 `target_tab_id`/`source_dataset_id`、服务端 `valid_field_ids` 白名单校验、敏感字段过滤、跨域边界拦截并透传 `target_fill_guard` 到 `ui.fill_plan`。
  - `callable_flows.py` 与 `runtime_bridge.py` 自动将唯一打开/已钉选的 `authorized_open_tabs` 纳入 `discover_callable_flows`，并在 `build_proposal_from_dataset` 接入 `check_cross_app_write_boundary`。
- **I-04 链式断点续跑**：`multi_source.py` 与 `runtime_bridge.py` 在 Phase 2B/2C 暂停（`choose_menu` / `confirm_menu` / `continue_on_current_page`）且已完成 ≥1 个采集步骤时签发 `CrossTabResumeTicket`；恢复时复验活权与磁盘 `ds_*` `records_sha256`，跳过 Stage-1 规划与已完成系统采集，并支持 `manual_continue` / `fill_target_nav` 跳过失败菜单重放与链式多段中断。
- **I-05 前端跨标签预填卡与流式提示条**：`types.ts`、`workbenchApi.ts`、`workbenchUxHelpers.ts`、`useWorkbenchStore.ts`、`WorkbenchAiDrawer.tsx`、`WorkbenchEmbeddedView.tsx`、`workbench.css`、`zh.json`/`en.json` 实现 `browser.inspect_form.requested` 回调、跨标签预填卡目标/来源徽章、先切页再高亮预填（含主/目标模式最小交集、目标标签繁忙保护、目标页撤销及 `FILL_PLAN_STALE` 审计/提示）、`WorkbenchEmbeddedView` 上方同级流式槽位 `CrossTabFillBanner`、`messages.json` 持久化剥离一次性 `fillPlanGuard`、以及 `resume_ticket_id` 动作白名单回传。

## 2. 审查修复与实现要点

- `/review-fix-rereview` 复审阶段捕获并修复 7 项实质缺陷：
  1. `WorkbenchAiDrawer.tsx` 将目标标签撤销状态由非响应式 `getState()` 改为响应式 `undoAvailableByTab` selector；
  2. `useWorkbenchStore.ts:persistTabSession` 持久化前剥离一次性 `fillPlanGuard` 对齐 §5.5；
  3. `task_planning.py` 补齐 Stage-1 `fill_target` 规划引导与 `_build_bind_schema()` 清理；
  4. `multi_source.py` 补齐 `manual_continue` / `fill_target_nav` 在 `resume_on_current_page=True` 下跳过重复菜单导航；
  5. `useWorkbenchStore.ts:applyFillPlanToTab` 跨标签时补充目标标签 `analyzingByTab[targetTabId]` 繁忙保护；
  6. `runtime_bridge.py` `/turn` 受理层白名单补齐 `resume_ticket_id` 正则校验（原缺失会导致携带票据请求被拒 `WORKBENCH_REQUEST_CONFLICT`）；
  7. `task_planning.py` 修复 `TabReadPlan.target_hint` 与 `TabFillTarget.goal_hint` 空串在 `StrictModel`（`str_min_length=1`）往返 `model_dump -> model_validate` 时触发 `ValidationError` 导致续跑退化的问题。

## 3. 验证结果

- **Python 核心回归（含 Phase 2 新增与 Phase 1/导航/配方/流程/开页回归）**：
  - `$env:PYTHONPATH='.'; .\.venv\Scripts\python.exe -m pytest tests/unit_tests/genesis_workbench/test_workbench_crosstab_phase2.py tests/unit_tests/genesis_workbench/test_workbench_multitab_phase1.py tests/unit_tests/genesis_workbench/test_workbench_navigation_engine.py tests/unit_tests/genesis_workbench/test_observed_recipes.py tests/unit_tests/genesis_workbench/test_workbench_loop2_matrix.py tests/unit_tests/genesis_workbench/test_workbench_staged_planning.py tests/unit_tests/genesis_workbench/test_callable_flows.py tests/unit_tests/genesis_workbench/test_workbench_tab_opening.py -k "not test_platform_client_timeout_is_10s_and_logs_observability_fields" -q --no-cov`
  - 结果：**141 passed, 0 failed**（含 `test_workbench_crosstab_phase2.py` 6 大项覆盖 `MT2-V-01`/`MT2-V-04`..`MT2-V-09`、`test_callable_flows.py` 与 `test_workbench_tab_opening.py` 全绿）。
- **前端与 Electron 验证**：
  - `npm run test:i18n-locales`：**8 passed, 0 failed**
  - `npm run test:workbench-diagnostics`：**5 passed, 0 failed**
  - `npm run test:workbench-ux-helpers`：**16 passed, 0 failed**
  - `node --test tests/workbenchMultiSourceVerification.test.mjs`：**2 passed, 0 failed**
  - `npx tsc --noEmit`：**0 errors**
  - `node --check jiuwenswarm/channels/desktop/electron/workbench_views.cjs` + `node --test tests/electron/target_mcp_wrapper_policy.test.cjs`：**25 passed, 0 failed**
- **未覆盖范围**：真实 Electron 桌面端对后台未聚焦 SPA 新开页的实机 DOM 表单渲染与 `CrossTabFillBanner` 视觉走查（留待桌面联调验证）。

## 4. 遗留与后续

- 待桌面真机验收后可将 `D-20261226-0518-workbench-crosstab-fill-and-resume` 由 `designs/active/` 归档至 `designs/archive/`（`status: shipped`）。
- 后续按总体路线图推进 **Phase 3（领域专用助理受限委派 `workbench_delegate_tab_task` + 企业 `allow_external_transfer` 完整出境交集）**。
