---
id: F_20261227_2340_workbench-automation-admission
type: F
title: 应用助理 A-3 批写受理、独立业务核对、恢复与前端闭环
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-28
designs: []
design_note: 依据 docs/workpal 下浏览器自动化专项设计第 4.1.1、4.2、4.3、5、13.3、13.4、14.1.1 节与七轮交接提示词，无独立 D 编号。
modules:
  - jiuwenswarm/genesis_workbench
  - jiuwenswarm/genesis_automation
  - jiuwenswarm/channels/desktop/electron
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench
  - tests/unit_tests/genesis_workbench
  - tests/electron
files:
  - jiuwenswarm/genesis_workbench/automation_runner.py
  - jiuwenswarm/genesis_workbench/automation_safety.py
  - jiuwenswarm/genesis_workbench/callable_flows.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/runtime_execution.py
  - jiuwenswarm/genesis_automation/run_state.py
  - jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_views.cjs
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/automationAdmission.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/AutomationBatchModal.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TaskMaintenance.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/FlowProposalCard.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TaskDraftCards.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchApi.ts
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/package.json
  - jiuwenswarm/channels/web/frontend/tests/workbenchAutomationAdmission.test.mjs
  - tests/unit_tests/genesis_workbench/test_automation_a2.py
  - tests/unit_tests/genesis_workbench/test_automation_a3.py
  - tests/unit_tests/genesis_workbench/automation_interpreter_fixture.py
  - tests/unit_tests/genesis_workbench/test_automation_m2_m3.py
  - tests/unit_tests/genesis_workbench/test_automation_m4_safety.py
  - tests/unit_tests/genesis_workbench/test_automation_m5_dataset_heal.py
  - tests/unit_tests/genesis_workbench/test_callable_flows.py
  - tests/electron/workbench_automation_a2.test.cjs
  - tests/electron/workbench_automation_m4.test.cjs
  - tests/electron/workbench_views.test.cjs
---

# A-3 批写受理、独立业务核对、恢复与前端闭环

第一轮工作包 A-3 全部实施、审查修复与回归验收完成。基线为工作区既有 A-1、A-2 与 A-3 后端交接改动，严格保持单页批写限制与严格单提交策略，未提前实施 A-4 分页或 B 组定位重构。依据：[架构优化设计](../../../docs/workpal/应用助理/应用助理浏览器自动化与可信执行架构优化设计_2026-12-26.md)第 2.4、3、4.1.1、4.2、4.3、5、13.3、13.4、14、15、16 节与[七轮交接提示词](../../../docs/workpal/应用助理/应用助理浏览器自动化七轮开发与AI交接提示词_2026-12-27.md)。

## 实施摘要

1. **批写受理、业务回查工厂与 WAL 恢复（`automation_runner.py`、`automation_safety.py`、`runtime_execution.py`）**
   - `build_readonly_write_contract` 封装失败关闭的只读业务核对工厂，校验 `business_id`、`org_id`、`state`、`version`、`proof`、`operation_id`、`value_digest` 与 `evidence_ref`。`WorkbenchExecution` 显式初始化 `automation_write_contracts` / `automation_field_rules` 并提供服务端注册方法（默认空注册、失败关闭）。
   - `ConfirmationTokenStore` 持久化业务身份哈希 `identity`，`check_admissions(..., identity=...)` 扫描同工作区兄弟命名空间，阻断跨命名空间缺失快照绕过；原请求仅回放 `ADMISSION_UNKNOWN`（只核对不重派），新请求阻断派发。
   - 补齐 `_validate_action_bindings`（输入缺失、列映射遗漏）、损坏数据集捕获、`RowLedger.append` 在 `flush + fsync` 成功后才更新内存态、诊断日志钩子异常隔离（`_emit_diagnostic`）、授权单次自动保存（`autosaveAuthorized=True` + 唯一写边界 + 写前 `dispatching` + `autosaveTracked=True`，未授权默认零输入）。
   - 统一 `finalize_row_outcome` 结算数据集循环与表循环，使用 `attempted_in_run` 防止 `BUSINESS_REJECTED` 行被二次重选，使用 `_row_snapshot_eq` 兼容 `shrink_on_mutate` 导致的 `domIndex` 位移而不误报前置漂移；`resolve_unknown_row` 签发全局一次性 `retry_grant_id`，`_prior_confirmed` 支持 `exclude_run_id` 保持续跑已确认计数准确并强制 `retry_grant_id` 全局单次消费。
   - 新增 `is_strictly_readonly_flow` 保留独立只读流程（仅 `browser.wait_for`、`data.extract_fields` 及 `flow.if`）的免写确认运行能力；`execute_single_step` 在抢占租约和蒙层前拒绝危险动作，允许 `wait_for` / `extract_fields` 单步正例且不记试跑证据。
2. **HTTP 权限/来源边界与跨系统提案协调（`runtime_bridge.py`、`callable_flows.py`）**
   - `preflight_automation_draft`、写入 `run_automation_draft`、`resolve_automation_unknown_row` 及 `reauthorize()` 统一强制 `mode == "guided_auto"` 与服务端 `_verify_automation_origin`（含空授权来源列表失败关闭），防止仅凭设计权限或客户端声明放行。
   - `execute_callable_flow_proposal` 接入 `evaluate_proposal_preview`（缺父级持久化保护时仅验证映射并返回 `not_started` 预览，零子流程派发）；新增 `CallableProposalBatchRunner` 受保护父级协调器，支持全量映射预检、三行中断（第 2 行异常/等待/失败/中止/暂停即停，第 3 行零派发）、同 `request_id` 刷新回放与第 3.2 节互斥计数。
3. **Electron 宿主蒙层代次、在途取消与授权自动保存（`workbench_automation_dom.cjs`、`workbench_views.cjs`）**
   - `setExecutionMaskDom` 绑定 `data-generation` 校验，旧代次 `mode=off` 返回 `ownership_lost` 不得清除新蒙层；`workbench_views.cjs` 透传 `owner.generation`。
   - `execAutomationStepDom` 在 `wait_for`、`actionWaitMs`、自定义下拉与稳定等待循环中持续检查 `maskInterrupt`，立即返回 `status: 'mask_interrupted'` 与 `maskControl`；`runAutomationDom` 保留 `res.maskControl` 不被 `'none'` 覆盖。
   - `workbench_automation_dom.cjs` 放行经授权且已写前跟踪的自动保存（`autosaveAuthorized === true && request.autosaveTracked === true`），未授权及仅凭页面标记的自动保存继续在输入前拒绝。
4. **前端受控受理闭环与中英资源（`automationAdmission.ts`、`AutomationBatchModal.tsx`、`TaskMaintenance.tsx`、`FlowProposalCard.tsx`、`TaskDraftCards.tsx`、`workbenchApi.ts`、`zh.json`、`en.json`）**
   - 试跑、放量与写入续跑统一走预检弹窗，分别展示总条数、已确认数、本次键集指纹；预检与执行复用完全一致的参数集合，并附带 `confirm_write_batch: true`、`confirmation_token` 与稳定 `request_id`。
   - 受理前将 `PendingWriteSubmission` 持久化到 `sessionStorage`，刷新/断网/异常后展示待核对横幅并复用原 `request_id` 与令牌核对，禁止自动创建新请求。
   - 未知行核对要求非空 `evidence_ref`；自愈确认后停留在 `paused`（`HEAL_CONFIRMED`）不自动续跑；`TaskDraftCards` 仅对严格只读流程提供快捷执行并将 `waiting_human` 改为警告态；`FlowProposalCard` 诚实展示受限原因与 `not_started`；旧客户端无 `outcome_summary` 时展示未核实提示；所有受限原因与新增文案双语对称落地。
5. **旧 M5 覆盖恢复与 250 条收缩列表正反例**
   - `test_automation_m5_dataset_heal.py` 恢复独立只读提取 + Excel 导出、定位自愈 + 版本修订、账本导出与下载的独立测试覆盖。
   - `test_automation_m2_m3.py` 恢复 250 条 `shrink_on_mutate` 表格循环正向用例（接入可核验模拟业务回查），同时保留行消失无证据反例。

## 审查、修复与复审记录（`review-fix-rereview` / `jw-review`）

- **第 1 轮审查发现并修复**：
  1. `[重要 | 本次引入]` `workbench_views.cjs:4335` `runAutomationDom` 以 `{ ...res, maskControl: 'none' }` 覆盖了 `execAutomationStepDom` 在途返回的 `maskControl`（导致等待期点击中止被误判为普通暂停）→ 修复为 `{ maskControl: 'none', ...res }` 并补齐 `workbench_views.test.cjs` 回归断言。
  2. `[阻塞 | 本次引入]` `workbenchApi.ts:1332` `CallableFlowProposalExecResult` 存在重复冲突字段声明 `execution_mode?` 与 `status?` → 去重收口并用 `esbuild` 验证 5 个 TSX/TS 文件零错误打包。
  3. `[重要 | 本次引入]` `runtime_bridge.py:6388` `_verify_automation_origin` 在 `origins_for` 返回空列表时未失败关闭 → 改为区分未配置空列表（失败关闭拒绝）与无此方法的最小桩对象，并补 HTTP 拒绝测试。
  4. `[重要 | 本次引入]` `TaskMaintenance.tsx:1344,1605` 失败预演误显示续跑按钮，且 `outcomeSummary.uncertain` 未在计数器展示 → 收紧续跑按钮仅限非预演写入运行，补充 `runCounterUncertain` 双语展示与单测。
- **第 2 轮完整复审**：贯通前端 → HTTP 路由 → Runner/Safety/WAL → Electron 桥/DOM 全链路复核，未发现新的实质问题，审查收敛。

## 验证证据汇总

- **Python A-2 / A-3 / M2–M5 / Callable Flows（公开 Runner + HTTP 入口 + 内部解释器夹具）**：`78 passed`（见命令 `.venv\Scripts\python.exe -B -m pytest -q --no-cov (Get-ChildItem tests/unit_tests/genesis_workbench/test_automation*py).FullName tests/unit_tests/genesis_workbench/test_callable_flows.py --tb=short`）。
- **Electron + 真实 Chromium Playwright（A-1 / A-2 / M2–M5 / MCP Policy / DOM Records / Nav + A30/X01/A24）**：`131 passed` + `7 passed`（A30/X01/A24），`0 skipped`；注：`workbench_views.test.cjs` 另有 1 项与 A-3 无关的既有基线失败（`P5.3 real DOM recording` 期待旧字段结构不含 `controlRef`/`hintLabel`）。
- **Electron 真实 WebContents 集成测试**：`electron.exe tests/electron/workbench_automation_a1.integration.cjs` 退出码 `0`。
- **前端单元测试与 i18n 对称性**：`test:workbench-automation-admission`（4/4）、`test:workbench-ux-helpers`（17/17）、`test:workbench-history-mentions`（4/4）、`test:workbench-sso-badge`（8/8）、`test:i18n-locales`（8/8），合计 `41 passed`，且 5 个改动 TSX/TS 模块 `esbuild` 打包成功。注：`test:workbench-assistants` 存在 1 项与 A-3 无关的既有失败（`CapabilityHubBar.css` 硬编码 `rgba`）。
- **第 14.2 节上游 Python 回归（11 个文件）**：`178 passed, 1 failed`；唯一失败为未修改文件的既有基线 `test_workbench_staged_planning.py::test_platform_client_timeout_is_10s_and_logs_observability_fields`（`platform_client._REQUEST_TIMEOUT_SECONDS == 8.0 != 10.0`）。

## 仍受限能力与待办（禁止无生产证据放行）

1. **生产业务回查尚未注册**：`bridge.execution.automation_write_contracts` 与 `automation_field_rules` 默认保持空映射（失败关闭）。接入真实业务系统前，真实批量写入保持阻断（仅允许预演、独立只读流程与只读单步），严禁以测试夹具回显 verifier 或前端点击回执替代生产只读接口验证。
2. **单页批写与严格单提交边界**：维持当前单页表格/单一数据集循环与单提交限制，多页写入与跨页去重留待 **A-4**。
3. **跨系统提案 HTTP 入口保持预览态**：`/callable-flows/execute-proposal` 在未接入持久父级受理/试跑确认与业务回查前保持只预览零派发；受保护父级协调器 `CallableProposalBatchRunner` 已就绪待生产接入。
4. **未接入外部自动保存或复杂复合表单**：无 `autosaveAuthorized=True` 与对应 `WriteContract` 的自动保存控件维持零输入拒绝。
5. **真实操作系统原生对话框**：自动化检测即停留人工核对，生产环境需结合具体浏览器弹窗策略人工复核。

## 下一轮入口

第一轮（A-1 → A-2 → A-3）全部门槛与验收项已满足。下一轮按[七轮交接提示词](../../../docs/workpal/应用助理/应用助理浏览器自动化七轮开发与AI交接提示词_2026-12-27.md)进入 **第二轮（A-4 → A-5 → A-6）**：跨页写入清单与分页漂移守卫、恢复/账本升级与端到端稳定性收敛。
