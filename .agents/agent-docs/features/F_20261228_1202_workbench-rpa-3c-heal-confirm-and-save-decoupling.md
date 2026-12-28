---
id: F_20261228_1202_workbench-rpa-3c-heal-confirm-and-save-decoupling
type: F
title: 应用助理操作核验第 3C 轮（候选确认、另存解耦与续跑重验）实施记录
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-28
designs: []
design_note: 对照 docs/workpal/应用助理/应用助理操作结果核验与局部恢复优化设计_2026-12-28.md 第 5.1～5.6、4.2 节与分批交接文档第 3C 轮。
modules:
  - jiuwenswarm/genesis_workbench
  - jiuwenswarm/channels/desktop/electron
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench
files:
  - jiuwenswarm/genesis_workbench/heal_protocol.py
  - jiuwenswarm/genesis_workbench/automation_runner.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/channels/desktop/electron/workbench_views.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchApi.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TaskMaintenance.tsx
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - tests/electron/workbench_heal_3c.test.cjs
  - tests/unit_tests/genesis_workbench/test_3c_heal_confirm_and_save_decoupling.py
  - tests/unit_tests/genesis_workbench/test_automation_m5_dataset_heal.py
---

# 应用助理操作核验第 3C 轮实施记录

## 1. 范围与外部参考借鉴

本轮覆盖设计矩阵 `G2-05～09、12～13、26、30` 与贯穿场景 1、2、13、14。编码前逐项打开以下外部参考源码：

| 外部参考位置 | 核心符号 | 借鉴点 | 明确不照搬的行为 |
| --- | --- | --- | --- |
| `open-skydive/src/openskydive/live/resolve.py:357` | `Resolver.find` | 限时可见性过滤与候选查找边界 | 不在确认或查找阶段调用视觉模型 / grounder 做坐标猜点 |
| `open-skydive/src/openskydive/live/agent.py:526, 611` | `_refresh_ref` / `tool_act` | 消费引用前必须实时刷新复核，失配即废止引用并停步 | 确认修复本身绝不派发真实业务点击或写入；不将坐标回退当作合法候选 |
| `stagehand/packages/extension/understudy/locatorActions.test.ts:386, 432, 515, 858` | `locatorActions.test.ts` | 超时/过期后停止派发、迟到清理与独立并发调用互不干扰 | 不放开无限清理等待；租约与状态落盘严格受服务端锁保护 |

## 2. 核心实现变更

1. **宿主文档标识与实时只读复核（`workbench_views.cjs`、`workbench_automation_dom.cjs`）**：
   - `workbench_views.cjs` 新增 `ensureAutomationDocumentKey(entry, contents, url)`，将 `documentKey` 与临时租约 `owner.generation` 分离：同页释放再重取租约时 `documentKey` 不变，同 URL 重载或宿主重启时变化；随 `beginAutomation` 与 `runAutomationDom` 透传。
   - `observeCandidatesDom` 过滤被业务层遮挡与禁用的不可用候选，支持限定作用域的 `targetKind: 'extract'` 观察且不扩扫整页。
   - `execAutomationStepDom` 新增只读 `browser.verify_candidate`，在原作用域内核对唯一性、可见性、禁用态与多点可达性，全程零点击派发（`dispatch: 'not_dispatched'`）。
2. **候选票据协议与作用范围绑定（新增 `heal_protocol.py`、`automation_runner.py`）**：
   - `issue_active_heal` 由服务端统一签发含 UTC 时区的 `expires_at`（默认 120s）、`failure_batch_id`、`document_key`、作用域摘要及每批唯一 `candidate_id`，过滤遮挡/禁用候选。
   - `ConfirmHealRequest` 强制校验：`confirm_heal` 必须同时带 `ticket` 与 `candidate_id`（拒绝仅凭下标确认），`reject_heal` 必须带 `ticket`，`reobserve` 带 `ticket` 或 `failure_batch_id`，`save_patch_as_draft` 必须同时带 `draft_id` 与 `expected_edit_version` 且拒绝无关字段。
   - `resolve_heal` 统一按写互斥 → 运行锁 → 页签租约顺序执行确认与 `reobserve`（拒绝操作不占页签）；检查跨账号、取消、未决写入、旧票据（保留当前新卡）、精确截止时间与缺有效期、文档代次变化与 `browser.verify_candidate` 实时复核；确认原子消费票据、写入按 `(step_id, definition_digest, revision, scope_digest, row_key_hash)` 限定的 `healed_targets`、零业务派发并置 `paused / HEAL_CONFIRMED`。
   - `reobserve` 从运行持久化预算扣减 `readonly_retry` 并原子替换新票据，废止旧票据，零流程体执行。
3. **临时修复与另存草稿解耦及投影隔离（`runtime_bridge.py`、`workbenchApi.ts`、`TaskMaintenance.tsx`、`zh.json`、`en.json`）**：
   - 移除 `sync_run_digest`：原运行始终绑定原 `definition_digest`，临时修复不修改原运行摘要。
   - `confirm_automation_heal` 先完成临时确认并释放运行锁，再独立在任务锁内校验单一引用与可参数化条件后执行 `revise_automation_draft`；另存版本冲突或不可自动另存时返回 HTTP 200 与 `draft_save: "conflict" | "failed"`，保留已确认的临时修复并防止重放票据；响应剥离私有 `strategies`。
   - `run_automation_draft` 与 `GET /task-drafts/automation/runs/{run_id}` 统一走 `operator_card` 投影（`Cache-Control: no-store`，剥离 `strategies`，过期惰性投影为 `heal_expired` + `failure_batch_id`）；`summary` 投影与通用自动化路由不暴露票据与策略。
   - 前端接入 `getAutomationRunDetail`、`ticket` + `candidate_id` 提交、`reobserve` 按钮、`draft_save` 冲突/失败提示与中英文文案同步。

## 3. 验证记录

| 套件 | 命令 | 结果 |
| --- | --- | --- |
| Chromium 3C 真实宿主候选遮挡排除、只读复核与 M5/3B 回归 | `node --test tests/electron/workbench_heal_3c.test.cjs tests/electron/workbench_automation_m5.test.cjs tests/electron/workbench_hit_mask_3b.test.cjs` | **7/7 PASS** |
| Python 3C 公开只读提取漂移自愈全链、另存解耦、并发、崩溃去重及 M5/D3/E2E/3B/3A 回归 | `.venv\Scripts\python.exe -m pytest tests\unit_tests\genesis_workbench\test_3c_heal_confirm_and_save_decoupling.py tests\unit_tests\genesis_workbench\test_automation_m5_dataset_heal.py tests\unit_tests\genesis_workbench\test_controlled_recovery_d3.py tests\unit_tests\genesis_workbench\test_runtime_wirings_e2e.py tests\unit_tests\genesis_workbench\test_3b_reachability_loop_and_recovery.py tests\unit_tests\genesis_workbench\test_3a_receipts_scope_and_export.py -q --no-cov` | **44/44 PASS** |
| 前端准入契约与中英文 locale 对称性测试 | `npm run test:workbench-automation-admission` + `npm run test:i18n-locales` | **15/15 PASS** |

## 4. 遗留与后续入口

- 本轮全部目标矩阵项（`G2-05～09、12～13、26、30`）验证通过；下一轮进入 **3D（只读历史、异常行与恢复为新版本）**。
