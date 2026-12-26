---
id: F_20261226_0639_workbench-delegation-phase3
type: F
title: 应用助手跨系统领域专用助理受限委派与企业出境策略完整交集（Phase 3）实施记录
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-26
designs: [D-20261226-0605-workbench-specialist-delegation-and-egress]
modules:
  - jiuwenswarm/genesis_workbench
  - jiuwenswarm/genesis_workbench/assistants
  - jiuwenswarm/genesis_models
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench
files:
  - jiuwenswarm/genesis_workbench/egress_policy.py
  - jiuwenswarm/genesis_workbench/tab_delegation.py
  - jiuwenswarm/genesis_workbench/delegation_bridge.py
  - jiuwenswarm/genesis_workbench/execution_contract.py
  - jiuwenswarm/genesis_workbench/resume_ticket.py
  - jiuwenswarm/genesis_workbench/multi_source.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/task_planning.py
  - jiuwenswarm/genesis_workbench/verification.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/genesis_workbench/navigation/adapter.py
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/types.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/useWorkbenchStore.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchSpanTimeline.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchAiDrawer.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/verification.ts
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - tests/unit_tests/genesis_workbench/test_workbench_delegation_phase3.py
  - jiuwenswarm/channels/web/frontend/tests/workbenchDelegateTimeline.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/workbenchMultiSourceVerification.test.mjs
---

# 应用助手跨系统领域专用助理受限委派与企业出境策略完整交集（Phase 3）实施记录

## 1. 实施概况

依据已批准设计 [D-20261226-0605-workbench-specialist-delegation-and-egress](../designs/active/D-20261226-0605-workbench-specialist-delegation-and-egress/design.md)，完成跨系统多标签协同 **Phase 3（I-01 至 I-06）** 全链路开发、测试回归与 `/review-fix-rereview` 闭环复审。

### 关键实现定位

- **I-01 企业出境策略交集与不静默切模门禁**（[egress_policy.py](../../../jiuwenswarm/genesis_workbench/egress_policy.py)、[adapter.py](../../../jiuwenswarm/genesis_workbench/navigation/adapter.py)）：
  - 实现 `AppEgressParticipant`、`CrossSystemEgressEnvelope`（单调收紧 `tightening_with()`）、`ModelEgressBinding`、`resolve_app_egress_participant`（企业应用默认 Fail-Closed `False`、兼容 `meta.expires_at` 与顶层 `expires_at`、融合 `expert.model_policy.max_egress_zone`）、`collect_runtime_model_candidates`（复用 `get_available_models(cfg)` 识别启元平台内网模型）与 `validate_active_model_binding`（严格落地 **Q-01**：校验当前默认/已选模型，绝不静默自动切模，仅提供合规模型提示名，按需抛 `403 DELEGATE_MODEL_EGRESS_FORBIDDEN` 或 `422 DELEGATE_NO_COMPLIANT_MODEL`）。
  - 在 `navigation/adapter.py:run_guided_navigation` 接入 `collector.vision_egress_allowed` 门禁，当视觉模型超出有效出境上限时自动关闭 S4 页面截图外发。
  - 在 `resume_ticket.py:check_cross_app_write_boundary` 支持 `egress_envelope` 参数，将企业→`local:*` 写入隔离与出境交集统一。
- **I-02 最小权限白名单与续跑票据扩展**（[execution_contract.py](../../../jiuwenswarm/genesis_workbench/execution_contract.py)、[resume_ticket.py](../../../jiuwenswarm/genesis_workbench/resume_ticket.py)）：
  - 新增 `route="tab_delegate"` 白名单，物理剔除 `workbench_delegate_tab_task`、`workbench_open_tab`、`workbench_switch_target`、`workbench_propose_fill_plan`、`browser_type`、`browser_fill_form`、`browser_select_option`、`workbench_deliver_file`、`workbench_export_excel`，`ceiling == 0` 时退化为纯只读；主控 `multi_source` 与 `action` 路由按 `allow_tab_delegation` 暴露 `workbench_delegate_tab_task`。
  - `WaitingTabStep` 增补可选 `delegate_binding_id`、`delegate_source`、`delegate_selection`、`policy_digest` 字段，100% 向后兼容。
- **I-03 领域专用助理受限委派引擎**（[tab_delegation.py](../../../jiuwenswarm/genesis_workbench/tab_delegation.py)）：
  - `resolve_target_tab_assistant` 复用 `assistants/resolver.py` 与 `ManagedPackageInstaller.list_installed`（兼容 `package_ref.package_id` 与 C4 `revoked` 状态拦截），原子加载不可变 `LoadedSpecialistBundle`；强制绑定不可用/吊销/过期时 Fail-Closed。
  - `decide_tab_execution_tier` 实现确定性 `Forced Check → L0 → L1 → L2` 三层阶梯，企业 `selection == "forced"` 严禁绕过。
  - `TabTaskDelegateEngine` + `TabPinnedToolProxy` 实现物理 `max_depth == 1`、宿主层强制覆盖 `tab_id` 锁死单页签、4 重工具交集（严格保留 P6-09 `allowed_tools=[]` 零权限语义）、`lookup_hints` 扁平标量脱敏（`<= 2 KiB`）、5 重回执清洗（复用 P6.4 保留键/外发 URL/敏感内容原语，零修改 `ReadOnlyDelegateSandbox`）及 `register_delegate_datasets_into_hub` 自动验真登记入 `TurnEvidence`。
- **I-04 多标签编排与运行时桥接**（[multi_source.py](../../../jiuwenswarm/genesis_workbench/multi_source.py)、[runtime_bridge.py](../../../jiuwenswarm/genesis_workbench/runtime_bridge.py)、[workbench_toolset.py](../../../jiuwenswarm/genesis_workbench/workbench_toolset.py)）：
  - `multi_source.py` 在 `Phase 2A-2`（先于任何探测/导航/采集/续跑）解析所有参与应用助理并校验全回合出境交集，实现续跑 TOCTOU 重验；在 `Phase 2B` 接入三层阶梯与 L2 委派及 Spoke 暂停→`CrossTabResumeTicket` 签发。
  - `runtime_bridge.py` 扩展 `_build_model_with_entry`、记录 `entry.cached_model_entry` / `cached_model_zone`（保持 `_build_model` 签名与测试 monkeypatch 兼容）、注册 `workbench_delegate_tab_task` 主控工具并透传 `ui.delegate_start` / `tool.start` (`parent_span_id`) / `tool.end` / `ui.delegate_end` SSE 事件。
- **I-05 前端嵌套委派时间线与双语**（[types.ts](../../../jiuwenswarm/channels/web/frontend/src/genesis/workbench/types.ts)、[useWorkbenchStore.ts](../../../jiuwenswarm/channels/web/frontend/src/genesis/workbench/useWorkbenchStore.ts)、[WorkbenchSpanTimeline.tsx](../../../jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchSpanTimeline.tsx)、[zh.json](../../../jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json)、[en.json](../../../jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json)）：
  - 新增 `kind: 'delegate'`、`WorkbenchDelegateSpanMeta`、`parentSpanId`、`groupTimelineSpans`（$O(N)$ 归组且不重复计入子步骤耗时）及 `<button aria-expanded>` 可折叠委派卡片，流异常结束/取消时由既有 `finalizedTimeline` 自动收口残留运行态；同步补齐 `workbenchAssistants.delegate.*` 双语键。

## 2. 实际决策与 `/review-fix-rereview` 修复记录

1. **确认产品策略**：落地 **Q-01**（不自动静默切模，默认按当前默认/已选模型校验，不合规直接 Fail-Closed 提示手动切换）与 **Q-02**（L2 仅只读导航 + 数据采集 + 目标表单探测，写回仍收口主控 Phase 2 预填审批卡）。
2. **源码契约对齐修复（开发自测与 R1 复审）**：
   - 修复 `resolver.py` 企业候选 `package_ref.package_id` 与 `meta.expires_at` 字段匹配；
   - 修复 `distribution_routes.get_package_installer` 导入名并直接对接 `ManagedPackageInstaller.list_installed(owner_key=...)` 验真与吊销检查；
   - 修复 `_build_deep_agent` 保持调用 `self._build_model()`（避免破坏 monkeypatch 兼容性），同时独立缓存模型出境元信息；
   - **R1-01**：`_spoke_runner` 改用底层 `_run_guided_navigation` 替代 `_execute_guided_nav_stage`，避免菜单暂停时绕过 `DelegatePauseContext` 重复触发主控 `stop_plan` 并保留真实 `nav_token`；
   - **R1-02**：`_delegate_tab_task_tool` 对 `action` 路由从 `authorized_open_tabs` 自动补齐 `collector.read_target_tabs` 授权，并同步对 `hub_res` 执行 blocker 校验；
   - **R1-03**：`TAB_DELEGATE_MIN_TIMEOUT_S` 从 `5.0` 调至 `0.05`，避免覆盖短剩余回合预算；
   - **R1-04**：`multi_source.py` 对非强制专用助理先检查已沉淀 `ObservedRecipe` 走 L0 快速路径，仅强制助理保持不可绕过。

3. **P0 + P1 全链路收口加固与第 2 轮 `/review-fix-rereview` 修复**：
   - **P0-1**：在 `runtime_bridge.py` 路由分派前统一调用 `delegation_coord.preflight_primary_app()`，单标签企业回合（`staged_data` / `action` / `navigation` / `general`）与跨标签共享同一套出境门禁（Q-01）、视觉 VLM 门禁与 `forced` 阻断；
   - **P0-2**：`delegation_bridge.py` 在 Spoke 导航命中 `chooseMenu`/`confirmMenu` 时通过 `NavTokenStore.issue()` 签发真实 `nav_token` 与 `options` 恢复载荷；同时将专员 `system_prompt`、`embedded_skill_docs` 与 `lookup_hints` 真正注入 `select_tab_source(..., specialist_guidance=...)` 与单页签有界决策循环（`_run_bounded_specialist_decision_loop`）；
   - **P0-3**：`verification.py` 为 `>=2` 系统 `multi_source` 联合分析增加强制计算门禁（无 `sql_query`/`reconciliation`/`aggregation` 落盘结果则追加 `missing=["metric"]` 降级 `incomplete`，绝不伪装 `observed`），并在 `_build_sql_summary` 标记整页截断启发式提醒 `suspected_single_page_cap`；前端 `verification.ts` 显式展示 `singlePageCapWarning` 与 `zeroRowSqlWarning`；`workbench_toolset.py` 与 `WorkbenchAiDrawer.tsx` 为 `fill_plan` 增加 `dataset_matched` / `ai_inferred` 溯源标记（第 2 轮复审顺带修复了数值溯源的精确相等判定，杜绝 `"12500"` 子串误匹配 `"125000"`）；
   - **P1-1 / P1-2 / P1-3**：`execution_contract.py` 在 `route="general"` 开放只读委派（`delegate_tab_task_tool` 自动收敛为 `dataset`/`summary`）；抽离 [delegation_bridge.py](../../../jiuwenswarm/genesis_workbench/delegation_bridge.py)（`TurnDelegationCoordinator`），`runtime_bridge.py` 净减 338 行深嵌套闭包；在 `_WorkbenchSessionEntry` 增补 `active_cancel_event` 并透传至 `TabDelegateRequest`。

## 3. 验证证据

- **Python 全量回归**（`--no-cov`，9 个测试文件共 **129 passed, 0 failed**）：
  - `test_workbench_delegation_phase3.py`（9 passed，覆盖 `MT3-V-01..MT3-V-10`、`ManagedPackageInstaller.list_installed` 吊销、`NavigationEngine` 视觉门禁、单标签前置出境/VLM 门禁、Spoke 真实选单卡与专员循环、多源强制计算门禁、整页截断标记、预填数值精确溯源、`general` 只读委派与 `cancel_event` 中止）
  - `test_workbench_crosstab_phase2.py`、`test_workbench_multitab_phase1.py`、`test_workbench_navigation_engine.py`、`test_observed_recipes.py`、`test_callable_flows.py`、`test_workbench_tab_opening.py`
  - `test_workbench_assistants_p6_extensions.py`、`test_workbench_assistants_p6_2b_wiring.py`（24 passed，证实 `MT3-V-12` P6.4 零权限沙箱零回归）
- **前端回归与类型检查**（`FE_EXITS=0,0,0,0,0,0`）：
  - `tests/workbenchDelegateTimeline.test.mjs`（1/1）、`npm run test:i18n-locales`（8/8）、`npm run test:workbench-ux-helpers`（16/16）、`npm run test:workbench-diagnostics`（5/5）、`tests/workbenchMultiSourceVerification.test.mjs`（3/3，含 `singlePageCapWarning` 与 `zeroRowSqlWarning`）、`npx tsc --noEmit`（0 错）
- **Electron 回归**（`EL_EXITS=0,0`）：
  - `node --check workbench_views.cjs`、`tests/electron/target_mcp_wrapper_policy.test.cjs`（25/25）

## 4. 遗留与后续

- 真实桌面 Electron + 启元平台企业租户（含内网模型与企业 `forced` 官方专员包）端到端联调待发版/测试环境验证。
- 复合多系统任务沉淀为多源 `ObservedRecipe` 仍按路线图留作后续独立增强专题。
