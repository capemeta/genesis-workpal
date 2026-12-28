---
id: F_20261228_1210_workbench-rpa-3d-history-ledger-and-restore
type: F
title: 应用助理操作核验第 3D 轮（只读历史、完整账本异常归并与恢复为新版本）实施记录
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-28
designs: []
design_note: 对照 docs/workpal/应用助理/应用助理操作结果核验与局部恢复优化设计_2026-12-28.md 第 5.8～5.9、8.1、8.5 节与分批交接文档第 3D 轮。
modules:
  - jiuwenswarm/genesis_workbench
  - jiuwenswarm/genesis_auth
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench
files:
  - jiuwenswarm/genesis_workbench/automation_history.py
  - jiuwenswarm/genesis_workbench/automation_flow.py
  - jiuwenswarm/genesis_workbench/task_drafts.py
  - jiuwenswarm/genesis_workbench/automation_runner.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_auth/dev_server.py
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchApi.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TaskMaintenance.tsx
  - tests/unit_tests/genesis_workbench/test_3d_history_ledger_and_restore.py
  - tests/unit_tests/genesis_workbench/test_automation_m4_safety.py
  - tests/unit_tests/genesis_workbench/test_automation_a3.py
---

# 应用助理操作核验第 3D 轮实施记录

## 1. 范围与外部参考借鉴

本轮覆盖设计矩阵 `G2-22～25、28～29`、`G5-12～13、16` 与贯穿场景 10、12、13、14。编码前逐项打开以下外部参考源码：

| 外部参考位置 | 核心符号 | 借鉴点 | 明确不照搬的行为 |
| --- | --- | --- | --- |
| `astron-rpa/engine/servers/astronverse-executor/src/astronverse/executor/debug/report.py:82, 117` | `Report.__pre__` | 将运行时失败位置结构化绑定到流程与具体指令节点（`failed_step_id` / `step_path`） | 不猜测缺失叶子节点；历史旧账本缺证据时诚实降级为容器级定位 |
| `openrpa/OpenRPA/Views/WFDesigner.xaml.cs:1167, 1195` | `OnVisualTracking` | 按运行时的活动标识映射回只读设计节点视图 | 定位历史步骤严格只读且锁定原修订版本，绝不切换当前草稿或触发执行 |
| `openrpa/OpenRPA/Activities/Workitems/UpdateWorkitem.cs:51, 59` | `UpdateWorkitem.ExecuteAsync` | 明确区分业务异常（`business`）与应用/技术异常（`application`）分流 | 业务拒绝与回读不一致、写入未知分开分类且保留 `dispatch` 事实，绝不按技术故障重试已派发写入 |
| `astron-rpa/frontend/packages/web-app/src/stores/useProjectDocStore.ts:99, 118` | `undo` / `redo` | 在当前任务范围提供显式历史入口 | 拒绝把编辑器撤销/重做转为外部业务补偿或原地覆盖旧版本 |
| `astron-rpa/frontend/packages/web-app/src/views/Arrange/components/tools/hooks/useToolsUndo.ts:10` | `useToolsUndo` | 仅借鉴运行中禁用与只读入口交互提示 | 不允许任意文件浏览或跨任务历史访问；恢复固定以新修订（r9）发布 |

## 2. 核心实现变更

1. **受限可验证父链、只读历史与 `restore_revision`（新增 `automation_history.py`、`automation_flow.py`、`task_drafts.py`）**：
   - `revise_automation_draft` 在不可变文档内写入 `edit_meta: { parent_draft_id, action, restored_from_draft_id? }`（纳入内容键校验，不写入严格 `head`、不占 16 项 `changes` 上限）；`validate_automation_document` 校验 `edit_meta` 格式。
   - `walk_verified_parent_chain` 从授权当前/启用指针沿 `parent_draft_id` 逐项验证内容键、命名空间、`task_id`、`app_id` 与严格递减 `revision`，遇断链、环或越权即停，绝不扫描目录中的孤立文件（崩溃未切 head 的孤立稿不可见且不可恢复）。
   - 新增 `GET /task-drafts/automation/{draft_id}/history`（游标绑定 `(namespace, current_draft_id, offset)`，上限 20 条）与 `GET /task-drafts/automation/{draft_id}/revisions/{target_draft_id}`（仅返回可验证链内只读视图，`read_only: true, runnable: false`）。
   - `revise_automation_draft` 新增 `action="restore_revision"`（支持 `preview_only=True` 与 `expected_edit_version` 并发保护）：校验来源在可验证父链内、校验引用数据集仍有效，合入历史执行内容同时保留当前名称/示教来源/权限/`ai_callable`，生成全新 `revision = current + 1`（如 r8 恢复 r6 → r9），先 `_store` 写回读核对再 `commit_head`；即使 r9 与 r6 同 `definition_digest`，因 `draft_id` 与 `revision` 均不同，绝不继承 r6 的试跑证据或令牌，也不绕过旧未决写入。
2. **完整账本快照查询、最新状态归并、叶子失败上下文与 `expected_seq` 并发控制（`automation_history.py`、`automation_runner.py`、`runtime_bridge.py`、`dev_server.py`）**：
   - 新增 `GET /task-drafts/automation/runs/{run_id}/ledger`（支持 `view=all|issues|pending`、`error_category`、绑定 `(namespace, run_id, view, category, snapshot_seq, last_seq)` 的分页游标、`limit <= 100`、`Cache-Control: no-store`）。
   - 先验证存在与归属，再非阻塞持 `claim_workbench_execution(run_id)` 拍取一致性快照（`status == "running"` 或锁占用返回 `409 WORKBENCH_RUN_BUSY`，状态超前账本返回 `409 WORKBENCH_LEDGER_INCOMPLETE`），锁外分页，绝不修改账本。101 条中首条失败不再被最近 100 条预览遗漏；具备有效 `write_manifest` 时按 `row_key_hash` 取最新事件先归并再筛选，无清单或身份不足时按事件逐条显示（`counting_unit="event"`）并禁用行处置。
   - `run_step_list` 与 `finalize_row_outcome` 为点击、字段、条件、下载、等待、提取全部叶子步骤与 `post_verify` 记录结构化 `failed_step_id`、`step_path`、`stage`、`error_category`、`dispatch`、`recovery`，仅在真实存在来源行号时写入 `source_row_number`。
   - `ResolveUnknownRowRequest` 新增必填正整数 `expected_seq`（拒绝缺失、布尔或 `<=0`）；`resolve_unknown_row` 在写锁与运行锁内强校验 `current["seq"] == expected_seq`（不匹配返 `409 WORKBENCH_ROW_SEQ_CONFLICT`，零追加、零重复签发重试授权）。
   - `export_automation_run_ledger` 与 `export_automation_run_extracted` 同步走 `claim_workbench_execution(run_id)` 原子快照；`dev_server.py` GET 白名单精确放行 `/ledger`、`/history` 与 `/revisions/...`。
3. **前端接入（`workbenchApi.ts`、`TaskMaintenance.tsx`）**：
   - 新增 `getAutomationRunLedger`、`getAutomationDraftHistory`、`getAutomationHistoricalRevision` 与 `restore_revision` 动作类型。
   - `handleResolveUnknownRow` 改为按 `(run_id, row_key_hash, seq)` 独立管理凭证输入与提交，必传 `expected_seq`，成功后重查服务端快照，不再遍历改写同键历史行。

## 3. 验证记录

| 套件 | 命令 | 结果 |
| --- | --- | --- |
| Chromium 3A/3B/3C/1B/B1/M5 全链真实浏览器回归 | `node --test tests/electron/workbench_extract_scope_3a.test.cjs tests/electron/workbench_hit_mask_3b.test.cjs tests/electron/workbench_heal_3c.test.cjs tests/electron/workbench_wait_states_1b.test.cjs tests/electron/workbench_automation_b1.test.cjs tests/electron/workbench_automation_m5.test.cjs` | **12/12 PASS** |
| Python 3D 专项 + Batch 1～3 全套及 M1/M4/M5/A3/D3/E2E 回归 | `.venv\Scripts\python.exe -m pytest tests\unit_tests\genesis_workbench\test_3a_receipts_scope_and_export.py ... test_3d_history_ledger_and_restore.py ...` + `test_2a + 3a..3d` 复测 | **109/109 PASS**（含 2A 协议夹具更新后全绿） |
| 前端准入契约与中英文 locale 对称性测试 | `npm run test:workbench-automation-admission` + `npm run test:i18n-locales` | **15/15 PASS** |

## 4. 遗留与后续入口

- 本批（第 3 批：`3A → 3B → 3C → 3D`）全部目标矩阵项已闭环验证；下一批进入 **4A（查询代次、常用任务版本与交付）**。
