---
id: F_20261228_0822_workbench-automation-runtime-wirings
type: F
title: 应用助理浏览器自动化运行时主链路接线（D-2 / D-3 / E-1～E-2 / F-1）实施与审查闭环记录
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-28
designs: []
design_note: 本次将第 1～7 轮及 F-1 已实现的受控导出、防循环与摘要、跨系统 OA 预填与参数化守卫全部接入真实 Electron / Python / Web 运行时主链路，并完成 /review-fix-rereview 闭环。
modules:
  - jiuwenswarm/channels/desktop/electron
  - jiuwenswarm/genesis_workbench
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench
  - jiuwenswarm/channels/web/frontend/src/i18n/locales
files:
  - jiuwenswarm/channels/desktop/electron/workbench_views.cjs
  - jiuwenswarm/channels/desktop/electron/main.cjs
  - jiuwenswarm/genesis_workbench/automation_runner.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/genesis_workbench/browser_pool.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/multi_source.py
  - jiuwenswarm/genesis_workbench/automation_flow.py
  - jiuwenswarm/genesis_workbench/observed_recipes.py
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/automationAdmission.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TaskDraftCards.tsx
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - tests/electron/workbench_download_binding.test.cjs
  - tests/unit_tests/genesis_workbench/test_runtime_wirings_e2e.py
  - jiuwenswarm/channels/web/frontend/tests/workbenchAutomationAdmission.test.mjs
---

# 应用助理浏览器自动化运行时主链路接线实施与审查闭环记录

## 1. 接线总览

在第 1～7 轮与 F-1 全部能力模块验收通过后，本次一次性打通 4 项生产运行时主链路接线，消除“能力已实现但主链路未挂载”的缺口，并按 `review-fix-rereview` 技能完成 2 轮审查-修复-复测-全链路复审收敛：

| 接线项 | 贯通路径 | 核心变更文件 | 独立验证 |
| --- | --- | --- | --- |
| ① D-2 受控导出 | `UnifiedAutomationRunner.execute` → `/automation/download-begin` → Electron `will-download` (`recordDownload`) → `/automation/download-consume` → `table_ingest.bind_and_verify_export` | `workbench_views.cjs`, `main.cjs`, `automation_runner.py` | `workbench_download_binding.test.cjs` + `test_runtime_wirings_e2e.py::test_wiring_d2_*` |
| ② D-3 防循环与摘要 | `WorkbenchTurnEventCollector(recovery_budget, loop_guard)` → `WorkbenchBrowserPool.call_tool` → `runtime_bridge._summarize_tool_result` | `workbench_toolset.py`, `browser_pool.py`, `runtime_bridge.py` | `test_runtime_wirings_e2e.py::test_wiring_d3_*` |
| ③ E-1/E-2 编排与 UI | `multi_source.prepare_reconciled_oa_draft` (`reconcile` → `prepare_fill_target` → `build_oa_draft_prefill_plan`) → `parseOaDraftPrefillReview` → `OaDraftPrefillReviewCard` + `zh/en.json` | `multi_source.py`, `automationAdmission.ts`, `TaskDraftCards.tsx`, `zh.json`, `en.json` | `test_runtime_wirings_e2e.py::test_wiring_e1_e2_*` + `workbenchAutomationAdmission.test.mjs` |
| ④ F-1 保存守卫 | `automation_flow.apply_automation_revision` (`update_target`/`upgrade_batch`) + `ObservedRecipeStore.save` → `validate_reusable_parameterization` | `automation_flow.py`, `observed_recipes.py` | `test_runtime_wirings_e2e.py::test_wiring_f1_*` |

## 2. `/review-fix-rereview` 两轮闭环摘要

- **第 1 轮审查发现并修复 5 项实质问题**（含 E2E 阶段暴露的 1 项公开入口阻断）：
  1. **阻塞（公开入口不可达）**：`UnifiedAutomationRunner.execute` 将仅含只读操作 + 受控 `browser.download` 的流程误判为写批处理导致 `WORKBENCH_WRITE_CONFIRMATION_REQUIRED` / `WORKBENCH_DRAFT_INVALID`。修复：新增 `_collect_controlled_export_step_ids`，在 `execute()` 中强制核验服务端 `authorized_export_steps`、`expected_origin` 与 `export_session_dir`（未授权 0 点击拒绝，已授权走独占锁受控下载）。
  2. **重要（Electron 下载边界与租约泄漏）**：`recordDownload` 在 `EXPORT_ORIGIN_MISMATCH` 与重复到达时未 `item.cancel()`，`releaseAutomation` 未清理残留 `entry.controlledDownload`，且 `beginControlledDownload` 未拒绝相对 `allowedDir`。修复：补齐即时取消、路径逃逸校验（`EXPORT_PATH_OUTSIDE_ROOT`）与租约释放清理，并新增回归用例。
  3. **重要（`WorkbenchBrowserPool` 停滞误判与过粗锁死）**：原 `digest_key = (tab, tool)` 与 `block_key = tab:tool` 会把连续点击不同按钮返回相同 `"Clicked"` 误判为停滞并锁死整个工具。修复：收窄 `digest_key = (tab, tool, intent_sig)`，区分 `stagnation_key` 与 `osc_key`，合法换目标点击 0 误杀。
  4. **重要（`_summarize_tool_result` 丢弃正常短消息）**：原对含 `status` 的普通小 JSON 也强走 `summarize_tool_payload_safely` 丢弃 `message`/`url`。修复：仅对含列表/覆盖度/游标/密钥字段或长度超 900 的负载执行安全裁剪，并保留 `ok`/`message`/`summary_text`/`error`。
  5. **重要（跨层结构对齐与菜单数字误杀）**：对齐 `multi_source.prepare_reconciled_oa_draft` 与前端 `parseOaDraftPrefillReview` 至真实 `reconcile_purchase_payment_difference` / `build_oa_draft_prefill_plan` / `execute_oa_draft_prefill` 契约；`ObservedRecipeStore.save` 对 `menu_path` 仅检静态位置词，避免误杀合法数字菜单名（如 `202604`）。
- **第 2 轮最终全链路复审**：逐条核对 4 项接线从入口、授权、执行、异步副作用、持久化到 UI 投影的完整链路与回归证据，未发现新的实质问题，闭环收敛。

## 3. 最终验证结果

- **Electron 语法与测试**：`node --check workbench_views.cjs && main.cjs` + `node --test tests/electron/workbench_download_binding.test.cjs tests/electron/target_mcp_wrapper_policy.test.cjs` → **27/27 PASS**。
- **Python E2E 与全量相关回归**：`test_runtime_wirings_e2e.py`（5 项）+ D-1～F-1、ObservedRecipe、MultiTab/CrossTab/Delegation、M2～M5、A-3、C-1 共 **146/146 PASS**。
- **前端与双语回归**：`npm run test:workbench-automation-admission`（6/6）+ `npm run test:i18n-locales`（8/8）→ **14/14 PASS**。

## 4. 未放行生产门槛（保持默认 fail-closed）

- 高风险默认开关仍保持关闭：MCP 交互翻页、增量滚动、受控自动导出（`authorized_export_steps` 默认空集）、OA 正式提交（`user_action_cap="draft_only"` / `submit_authorized=False`）、生产级 `WriteContract` 与 `field_rules`（需按真实客户目标系统通过只读接口注册）。
- 尚未执行桌面打包真实安装测试、macOS/Linux 跨平台桌面回归及用户授权的 Git 提交。
