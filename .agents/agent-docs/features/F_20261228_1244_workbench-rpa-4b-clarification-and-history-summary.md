---
id: F_20261228_1244_workbench-rpa-4b-clarification-and-history-summary
type: F
title: 应用助理操作核验第 4B 轮（单字段澄清状态机与 320 字符关键事实优先历史摘要）实施记录
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-28
designs: []
design_note: 对照 docs/workpal/应用助理/应用助理操作结果核验与局部恢复优化设计_2026-12-28.md 第 6、10 节与分批交接文档第 4B 轮。
modules:
  - jiuwenswarm/genesis_workbench
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/genesis_workbench/field_clarification.py
  - jiuwenswarm/genesis_workbench/task_planning.py
  - jiuwenswarm/genesis_workbench/history_store.py
  - jiuwenswarm/genesis_workbench/workbench_context_rail.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/types.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchApi.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchUxHelpers.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/useWorkbenchStore.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchAiDrawer.tsx
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - tests/unit_tests/genesis_workbench/test_4b_clarification_and_history_summary.py
---

# 应用助理操作核验第 4B 轮实施记录

## 1. 范围与外部参考借鉴

本轮覆盖设计矩阵 `G3-01～11`、`G4-06`（跨轮筛选变化后选列失效）与贯穿场景 6、13、14，并完成第 4 批（`4A → 4B`）的 `/review-fix-rereview` 两轮闭环。编码前逐项打开以下 5 个外部参考源码：

| 外部参考位置 | 核心符号 | 借鉴点 | 明确不照搬的行为 |
| --- | --- | --- | --- |
| `open-skydive/src/openskydive/brain/loop.py:1203` | `status = "asked"` | 将等待用户回答的澄清态视为非异常结构化终止态，不触发误报错并等待下一轮回复 | 不跳过服务端状态持久化，不在客户端本地决定已选列 |
| `open-skydive/src/openskydive/server/session.py:775, 792` | `status == "asked"` 处理分支 | 将提问暂停与普通失败/中断区分，避免前端展示异常崩溃态 | 不允许凭“提问态”绕过 `claim_execution` 或同源校验 |
| `open-skydive/tests/test_task_asked.py:12` | `test_asked_is_noted_not_an_error` | 验证提问暂停返回清晰提示且不触发错误流 | 补充原卡片保活、改口径失效、双窗并发与崩溃恢复全矩阵测试 |
| `MiniSkydive/src/skydive_agent/context/memory.py:230` | `_build_compaction_pair` | 按时间倒序预算优先保留最新步骤与关键进展，再恢复正序呈现 | 不以自由摘要覆盖宿主事实；硬性将未决未知写入置于最高优先级 Tier 1 |
| `MiniSkydive/src/skydive_agent/context/history_store.py:844` | `build_startup_digest` | 冷启动仅恢复纯文本关键摘要，不回放截图、令牌或原始页面正文 | 不信任历史助手文本中的“已完成”声明，过期/缺失文件路径一律剥离 |

## 2. 核心实现

1. **单字段澄清判定与原子三步状态机（`jiuwenswarm/genesis_workbench/field_clarification.py`）**：
   - `detect_single_slot_field_conflict` 严格限定双路计划在来源、范围、排除项、交付物和指标形态全部一致，且仅在单一指标槽位与单一列角色（`group_column`/`value_column`/`date_column`/`denominator_column`/`unit_column`）存在真实实测列分歧时才签发结构化澄清卡片；多槽位、跨来源、换角色及无实测列证据的候选一律拒绝。同名列（如 `order.status` 与 `payment.status` 均显示「状态」）自动生成可区分标签（`订单信息 · 状态` / `付款信息 · 状态`）。
   - `validate_clarification_reply_payload` 严格校验 `{question_id, option_id?}` 键集，并与 `nav_choice`、`tab_choice`、`resume_ticket_id`、`plan_token`、`intent_digest`、`draft_trial`、`observed_recipe_id`、`continue_from_session_id` 及 `attachments` 互斥（混用拒 `409 WORKBENCH_REQUEST_CONFLICT`）。
   - `PendingClarificationStore`（`pending_clarification.json`）在会话执行锁下执行原子三步消费（`pending -> consuming -> turn_requests -> answered`），强制校验归属（`wb_session_id`/`owner_key`/`app_id`/`agent_id`/`mode`）、10 分钟 UTC 过期、页面 Hash 路由/结构摘要/`query_generation`/`query_scope_digest` 一致性，支持中断恢复、双窗互斥（`409 WORKBENCH_CLARIFICATION_CONFLICT` / `WORKBENCH_CLARIFICATION_CONSUMED`）、模糊/越界回复保持 `pending` 不失效（`keep_pending`）、取消/改口径立即失效（`cancelled` / `scope_modified`）及旧 `question_id` 不破坏当前新卡片。
2. **直接与分阶段双规划入口统一接线（`task_planning.py`、`runtime_bridge.py`）**：
   - `TaskIntent` 新增宿主专用可选字段 `clarification`（从 LLM 提取/绑定 JSON Schema 中移除，严禁模型伪造）；直接 `interpret()` 与分阶段 `bind_data_intent()`（含仲裁回退 `clarify`）两条路径统一通过 `_build_field_conflict_clarify` 生成结构化单字段澄清。
   - `runtime_bridge.py` 在 `stream_turn` 受理并原子消费 `clarification_reply`，有效回答直接跳过冗余 `interpret()` 并还原原任务请求文本到 `user_prompt` / `effective_query`（零额外模型调用），执行前再结合实时页面与接口复核路由/列/查询代次；普通新回合受理后自动失效废弃旧卡片；发出结构化澄清卡片时不提供 `continue_on_current_page` 绕过按钮。
3. **320 字符关键事实优先历史摘要（`history_store.py`、`workbench_context_rail.py`、`runtime_bridge.py`）**：
   - 新增 `build_priority_history_summary(..., max_chars=320)`，按 4 级硬优先级分配预算：Tier 1 宿主持久化未决未知写入（`_collect_verified_pending_unknown_writes`） > Tier 2 活动等待选择/暂停原因 > Tier 3 倒序优先最新步骤去重正序还原 > Tier 4 目标背景。
   - `load_recent_history_turns` 校验产物路径是否真实仍存于 `session_dir`（过期/缺失路径剥离），并在存在宿主未决写入时对历史助手文本加注宿主事实警示，防止伪造“已完成”覆盖真实状态；冷启动 ContextEngine 灌入（`_build_seed_messages_from_history`）与回退 prompt rail（`workbench_context_rail.py`）共享同一 320 字符优先摘要，热会话已有 ContextEngine 消息时不重复灌入。
   - `get_session_detail` 仅对原活跃会话投影安全 `pending_clarification`（不含 `base_intent_dump`）。
4. **前端单字段澄清交互与双语资源（`types.ts`、`workbenchApi.ts`、`workbenchUxHelpers.ts`、`useWorkbenchStore.ts`、`WorkbenchAiDrawer.tsx`、`zh.json`、`en.json`）**：
   - 支持解析 `turn.incomplete` 的 `clarification` 卡片并渲染序号按钮，仅在活跃原会话最后一条未过期消息可点击（历史预览、续聊、分析中均不可点；`persistTabSession` 不持久化临时按钮，以服务端 `pending_clarification` 为单一事实源并在 `reconcileLoadedSessionClarification` 同步）；输入框提交短回复时自动绑定当前 `question_id`；同步补齐 `workbenchPlan.clarifyCancelled` / `clarifyInvalidated` / `clarifyConsumed` / `clarifySourceChanged` / `clarifyOptionHint` 中英词条。

## 3. 逐项验收证据表（G3-01～11、G4-06）

| 编号 | 用例路径 | 运行命令 | 实际结果 |
| --- | --- | --- | --- |
| G3-01 / G3-02 | `tests/unit_tests/genesis_workbench/test_4b_clarification_and_history_summary.py::test_g3_01_single_slot_conflict_labels_and_deterministic_reply_resolution`, `test_g3_02_rejects_multi_slot_role_swap_cross_source_and_ungrounded_candidates` | `.venv\Scripts\python.exe -m pytest tests\unit_tests\genesis_workbench\test_4b_clarification_and_history_summary.py -q --no-cov` | 通过（同名列可区分、点按钮/序数/全名确定性还原原约束、拒多槽/换角色/跨源/无实测列） |
| G3-03 | `...::test_g3_03_ambiguous_and_out_of_range_replies_keep_card_pending`, `test_stream_turn_end_to_end_clarification_admission_and_supersede` | 同上 | 通过（`"状态"`/`"确认"`/`"第三个"` 保持 `pending` 不失效且零执行，随后回复有效） |
| G3-04 / G4-06 | `...::test_g3_04_and_g4_06_refresh_isolation_expiry_and_source_invalidation` | 同上 | 通过（刷新恢复原会话卡片、非原会话拒投、跨人/跨应用 403、超时/换路由/筛选代次变化失效、旧 ID 不破坏新卡） |
| G3-05 | `...::test_g3_05_scope_modification_and_cancel_invalidate_card` | 同上 | 通过（`"第二个，但改成上季度"` 与 `"算了"` 立即失效旧卡、不执行旧计划） |
| G3-06 / G3-10 | `...::test_g3_06_and_g3_10_dual_window_and_three_step_crash_recovery`, `test_stream_turn_end_to_end_clarification_admission_and_supersede` | 同上 | 通过（双窗/双击拒 409、Step1→Step2→Step3 中断恢复复用原 `turn_id` 且零重复执行） |
| G3-07 / G3-08 | `...::test_g3_07_and_g3_08_priority_history_summary_cold_start_fallback_and_untrusted_prose`, `test_g3_07_hot_session_does_not_reseed_existing_context_engine`, `test_build_priority_history_summary_respects_tier_order_under_tight_budget` | 同上 | 通过（≤320 字符 Tier1→Tier4 严格保序、冷启动与回退一致、热会话零重复、伪造已完成与过期路径被隔离） |
| G3-09 | `...::test_g3_09_cross_entry_credential_isolation_rejects_mixing`, `test_stream_turn_end_to_end_clarification_admission_and_supersede` | 同上 | 通过（与导航/标签/续跑票据/试跑/常用任务/续聊/附件混用一律 409） |
| G3-11 | `...::test_g3_11_direct_and_staged_planning_both_emit_single_slot_clarification` | 同上 | 通过（直接 `interpret()` 与分阶段 `bind_data_intent()` 均产出结构化单槽澄清卡片） |
| 4A + 4B 全量回归 | `test_4b_*.py` + `test_4a_*.py` + `test_observed_recipes.py` + `test_1b_*.py` + `test_history_and_mentions.py` + `test_workbench_loop2_matrix.py` + Node 27 项 + Frontend 15 项 | pytest 52 项；`node --test` 27 项；`npm run test:workbench-automation-admission` 7 项；`npm run test:i18n-locales` 8 项 | 全部通过（52/52、27/27、7/7、8/8） |

## 4. `/review-fix-rereview` 闭环记录（第 4 批 `4A → 4B`，共 2 轮收敛）

- **Round 1 发现并修复 5 项实质问题**：
  1. `[阻塞]` `runtime_bridge.py`：澄清回答跳过 `interpret()` 后未将 `user_prompt`/`effective_query` 还原为原任务描述，且 `_run_agent` 需声明 `nonlocal user_prompt, effective_query`；已修复。
  2. `[重要]` `runtime_bridge.py`：新普通回合受理后未失效废弃的旧 `pending_clarification.json`；已补齐 `invalidate(reason="superseded_by_new_turn")`。
  3. `[重要]` `runtime_bridge.py`：`on_target_path` 仍使用 `_normalize_url_pathname` 剥离 Hash，会导致 `#/invoices` 误判在 `#/orders` 目标页；已改用 `page_route_matches_recipe`。
  4. `[重要]` `target_mcp_wrapper.cjs`：`captureApiDataset` 在调用方显式要求 `expected_query_generation` / `expected_document_generation` / `expected_query_scope_digest` 但记录缺失字段时未 fail-closed；已改为缺失即返 `WORKBENCH_QUERY_SCOPE_CHANGED` 并补 Node 回归用例。
  5. `[重要]` `useWorkbenchStore.ts`：未在 `persistTabSession` 剥离临时 `clarification` 且未在加载会话详情时按 `detail.pending_clarification` 对齐活跃/预览态；已新增 `reconcileLoadedSessionClarification` 收口并补齐 `stream_turn` 端到端集成测试。
- **Round 2 最终全链路复审**：贯通 4A（CDP 宿主 → `api_catalog` → `recipe_freshness` → `observed_recipes` → `runtime_bridge`）与 4B（`task_planning` → `field_clarification` → `runtime_bridge` → `history_store`/`workbench_context_rail` → 前端与双语资源），未发现新的实质问题，闭环收敛。
