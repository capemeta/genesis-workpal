---
title: WorkPal 应用助理浏览器自动化与轻量 RPA 设计实现现状
date: 2027-01-01
status: baseline
author: caoshouling
author_email: 1046757614@qq.com
---

# WorkPal 应用助理浏览器自动化与轻量 RPA 设计实现现状

> **文档定位**：面向后续开源项目对标与调研的**现行设计与实现基线**。以源码实证为主，描述"现在有什么、怎么实现、边界在哪"，不提出新方案、不修改运行时契约。
>
> **基线**：2027-01-01 工作区，Git HEAD `006b88e89`，包含工作区中已落地的页面观测、来源绑定、采集恢复与 DOM 断点续采改动（见 [collection-recovery](../../../.agents/agent-docs/features/F_20270101_1036_workbench-collection-recovery.md)、[dom-resume](../../../.agents/agent-docs/features/F_20270101_1108_workbench-dom-resume-acceptance.md) 等 F 记录）。行号按该基线，漂移时按符号检索。
>
> **口径说明**：设计意图以 `docs/workpal/应用助理/` 系列设计与 [S_01～S_05 契约](../../../.agents/agent-docs/specs/jiuwenswarm/genesis_workbench/) 为准；本文以**实际代码**为准描述实现，并标注设计已写但尚在分批实现的部分。所有结论来自源码走读与测试文件盘点，未在真实业务站点做端到端验收。
>
> **配套文档**：[可信执行架构优化设计](./应用助理浏览器自动化与可信执行架构优化设计_2026-12-26.md)、[操作结果核验与局部恢复优化设计](./应用助理操作结果核验与局部恢复优化设计_2026-12-28.md)、[Skyvern 调研与优化建议](./Skyvern调研与WorkPal应用助理自动化优化建议_2027-01-01.md)、[自动化流程与 RPA 能力升级方案](./应用助理自动化流程与RPA能力升级方案_2026-12-22.md)。

---

## 1. 定位与能力总览

WorkPal 应用助理不是普通 Browser Agent，也不是传统 RPA，而是运行在桌面端（Electron 内嵌业务页签 + Python 后端）的**声明式确定性执行 + AI 探索 + 经验沉淀**混合自动化体系。核心能力分布：

| 能力 | 实现形态 | 关键入口 |
|---|---|---|
| 自主探索 | ReAct Agent + `workbench_browser` MCP（Playwright 官方工具 + WorkPal 自定义观察/读取工具）+ 规划与选源 | [`runtime_bridge.py`](../../../jiuwenswarm/genesis_workbench/runtime_bridge.py)、[`workbench_toolset.py`](../../../jiuwenswarm/genesis_workbench/workbench_toolset.py) |
| 稳定执行 | Definition v2.1 确定性流程解释器（0-LLM）+ Electron 隔离世界 DOM 执行 | [`automation_runner.py`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L907)、[`automation_flow.py`](../../../jiuwenswarm/genesis_workbench/automation_flow.py)、[`workbench_automation_dom.cjs`](../../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs#L487) |
| 经验沉淀 | ① 录制示教编译为 v2.1 流程草稿；② 观测 API 配方 `ObservedRecipe`；③ 编译型 `wb-*` 自动化技能；④ 可调用流程 `callable_flows` | [`task_drafts.py`](../../../jiuwenswarm/genesis_workbench/task_drafts.py)、[`observed_recipes.py`](../../../jiuwenswarm/genesis_workbench/observed_recipes.py)、[`compiler.py`](../../../jiuwenswarm/genesis_automation/compiler.py#L404)、[`callable_flows.py`](../../../jiuwenswarm/genesis_workbench/callable_flows.py) |
| 数据与报表 | 会话数据集、流式/批量采集、SQL 查询、双源对账、Excel/Word/PPT 报告与交付 | [`datasets.py`](../../../jiuwenswarm/genesis_workbench/datasets.py)、[`sql_query.py`](../../../jiuwenswarm/genesis_workbench/sql_query.py)、[`reconciliation.py`](../../../jiuwenswarm/genesis_workbench/reconciliation.py)、[`report_generators.py`](../../../jiuwenswarm/genesis_workbench/report_generators.py) |
| 写入安全与审计 | 两阶段 WAL 行账本、业务回查写契约、一次性确认票据、试跑证据门禁、未知结果永不自动重派 | [`RowLedger`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L724)、[`WriteContract`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L831)、[`automation_safety.py`](../../../jiuwenswarm/genesis_workbench/automation_safety.py#L37) |
| 安全与隔离 | 单一 CDP 所有者、多标签白名单、只读/引导策略、高危点击实时 DOM 校验、凭据零出站、数据外发分区策略 | [`target_mcp_wrapper.cjs`](../../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs#L19)、[`egress_policy.py`](../../../jiuwenswarm/genesis_workbench/egress_policy.py) |

**与开源 Browser Agent 的架构区别**：WorkPal 的确定性执行**不经 Playwright**，而是由 Electron 主进程管理的业务 `WebContentsView` 在 isolated world 中直接执行 DOM 函数（[`execAutomationStepDom`](../../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs#L487)）；Playwright 只经 `target_mcp_wrapper.cjs` 的**单一 CDP 连接**用于 AI 探索与 `wb-*` 技能回放，两者不争抢同一标签。

---

## 2. 总体架构与执行链路

### 2.1 组件与进程拓扑

```text
前端 React（channels/web/frontend/src/genesis/workbench/）
  WorkbenchPage / WorkbenchEmbeddedView / WorkbenchAiDrawer / TeachingPanel / TaskMaintenance ...
        |-- HTTP: /api/genesis/workbench/*  (router.py + runtime_bridge.py FastAPI router)
        |-- HTTP: /api/genesis/automation/* (genesis_automation/router.py)
        v
Python 后端
  - runtime_bridge.py        回合编排、Agent 装配、task-drafts / automation 运行接口
  - task_planning / task_execution / multi_source / datasets / verification / ...
  - automation_flow / automation_runner / automation_safety / automation_history / heal_protocol / ...
  - genesis_automation       编译型 wb-* 技能的 compiler / validator / runner / mcp_executor / refiner / router
        |-- HTTP: Electron 本地 /automation/*（main.cjs:2280-2304）
        |-- MCP stdio: target_mcp_wrapper.cjs（按 tab 目标隔离，单 CDP 所有者）
        v
Electron 主进程 / 渲染进程
  - main.cjs                业务页签 WebContentsView、/automation/* 转发、下载、身份与租约
  - workbench_views.cjs     标签生命周期与租约、录制器、隔离世界自动化执行、执行遮罩、受控下载
  - workbench_automation_dom.cjs  扫描/执行/候选观察/提取/下载 DOM 函数
  - workbench_recording.cjs 录制事件采集与控件静态提示
  - target_mcp_wrapper.cjs  @playwright/mcp 目标页签化适配 + 自定义 workbench_* 工具 + 策略闸门
  - workbench_observation.cjs / element_evidence / targets / observed_post / workbench_nav/*
        v
本地持久化（工作区根 `get_workspace_root_dir()` 下）
  workbench/runs/<run_id>/             state.json, ledger.jsonl, extracted.jsonl, 产物
  workbench_skills/task_drafts/<ns>/   流程草稿/修订/示教/数据集/试跑与确认票据
  workbench_skills/observed_recipes/<ns>/  观测 API 配方
  <agent_skills_dir>/wb-*/             编译型自动化技能包
  profile/workbench_sessions/<wb_session_id>/  AI 会话（见 AGENTS 约定）
```

### 2.2 三条并行执行链

| 链 | 触发入口 | 核心执行器 | 模型参与 | 典型产物 |
|---|---|---|---|---|
| ① v2.1 确定性流程 | 录制编译 / 草稿修订 / 预检 → 运行；AI 可通过 `workbench_invoke_saved_flow` 调用 | `UnifiedAutomationRunner` | 0-LLM（失败仅人确认自愈） | `runs/<run_id>/state.json`、`ledger.jsonl`、`extracted.jsonl`、回执 |
| ② 编译型 `wb-*` 技能 | `/api/genesis/automation/skills/*`、`/runs`；定时任务经主 Agent 工具调用 | `AutomationSkillRunner` + `McpStdioStepExecutor` | 回放 0-LLM；仅定位失败有界 LLM 自愈 | 技能包、`runs/<run_id>`、Excel/交付物 |
| ③ AI 探索与采集 | 工作台抽屉对话、`/api/genesis/workbench/sessions/*` | DeepAgent ReAct + `workbench_browser` MCP + workbench 工具 | LLM 主导 | 会话消息、数据集、报告、常用任务配方 |

此外，Definition v2（`purpose: "verified"`）只读计划与 v2.1 共享 JCS 指纹/`catalog + lock` 机制，保持兼容（见 [`flow_contract.py`](../../../jiuwenswarm/genesis_workbench/flow_contract.py) 与 `automation_flow.py` 文件头注释）。

---

## 3. 确定性自动化（Definition v2.1）设计与实现

### 3.1 文档模型与不变量

ABI 常量：`AUTOMATION_VERIFIER = "automation_v2_1"`、`AUTOMATION_ABI = "workpal.automation.2.1"`（[`automation_flow.py:27`](../../../jiuwenswarm/genesis_workbench/automation_flow.py#L27)）。

文档结构（由 `compile_teaching_note` / `DraftStore` 生成与持久化，[`automation_flow.py:1753`](../../../jiuwenswarm/genesis_workbench/automation_flow.py#L1753)）：

```json
{
  "revision": {
    "flow_ref": {"namespace": "...", "task_id": "task_<48hex>", "revision": 1, "definition_digest": "<fingerprint>"},
    "definition": {
      "schema_version": 2,
      "app_ref": "local_app",
      "purpose": "automation",
      "scope": {"filters": "explicit_only", "time_zone": "Asia/Shanghai"},
      "inputs": {"arg_1": {"type": "string"}},
      "policy": {
        "risk_tier": "readonly | prefill | write_batch",
        "require_dry_run_preview": true,
        "sample_trial_count": 3,
        "max_pages": 500, "max_rows": 5000,
        "max_step_attempts": 1, "max_heals_per_run": 3,
        "enable_execution_mask": true
      },
      "steps": [],
      "require": {"outputs": ["step_N"], "checks": ["origin_lock", "row_ledger"]}
    },
    "lock": [{"kind": "app|verifier|op|target|column|dataset_column|feature", "key": "...", "digest": "..."}]
  },
  "catalog": {
    "app_id": "...", "entry_page": {"path_prefix": "/"},
    "input_meta": {}, "step_labels": {}, "columns": {},
    "targets": {"t_1": {"label": "...", "cardinality": "one", "frame_chain": [], "strategies": [], "in_table": false}},
    "dataset_columns": {}, "review_items": [],
    "source_teaching_id": "wbd_...", "compile_mode": "direct | ai"
  },
  "name": "流程名",
  "teaching": { "...原始示教副本，仅追溯..." }
}
```

关键不变量：

- **`catalog + lock` 分离 + JCS 指纹**：`lock` 覆盖 app 入口、verifier/ABI、实际用到的 op、target、column、dataset_column（[`_build_lock`](../../../jiuwenswarm/genesis_workbench/automation_flow.py#L550)）；`definition_digest = fingerprint(definition, lock)`。客户端不能降级 `risk_tier`（服务端由步骤重算，[`derive_risk_tier`](../../../jiuwenswarm/genesis_workbench/automation_flow.py#L463)）。
- **禁止模型私有字段入文档**：`_reject_turn_evidence` 结合 `PRIVATE_FIELDS` 拒绝运行时票据/页面私有字段进入步骤、绑定与分页定义。
- **文档校验**：`validate_automation_document`（[`automation_flow.py:713`](../../../jiuwenswarm/genesis_workbench/automation_flow.py#L713)）校验 schema、白名单 op、引用闭合、嵌套/上限、条件、分页器、risk/require；`automation_dependencies.py` 做依赖分析（悬空 target/input/var/column 阻断）。
- **严格上限**：`MAX_STEP_COUNT=240`、`MAX_NESTING_DEPTH=2`、`MAX_CONDITION_DEPTH=3`、`MAX_STRATEGIES_PER_TARGET=5`、`DEFAULT_MAX_PAGES=500 / HARD=2000`、`DEFAULT_MAX_ROWS=5000 / HARD=20000`（[`automation_flow.py:30-37`](../../../jiuwenswarm/genesis_workbench/automation_flow.py#L30)）。
- **历史不可篡改**：`DraftStore` 出 `head.current/active/activation_id/pending/generation` 与版本化文档；历史链由 [`automation_history.py`](../../../jiuwenswarm/genesis_workbench/automation_history.py#L122) 校验父链并可恢复（见 3.5）。

### 3.2 步骤原语（12 个允许 op）

白名单 `ALLOWED_AUTOMATION_OPS`（[`automation_flow.py:51`](../../../jiuwenswarm/genesis_workbench/automation_flow.py#L51)），非图灵完备、无表达式赋值：

| op | 主要字段 | 语义 / 实现 |
|---|---|---|
| `browser.navigate` | `url` / 绑定 | 页面导航（受 origin 约束） |
| `browser.click` | `target_ref`、`mutating` | 点击；`mutating=true` 进入写批次判定 |
| `browser.fill` | `target_ref`、`value_binding`、`clear_first` | 输入；支持 React/Vue 受控输入事件 |
| `browser.select` | `target_ref`、`option_binding`、`mode: native|custom` | 原生/自定义下拉；自定义触发+选项录制对会合并为单步 |
| `browser.check` | `target_ref`、`checked: true|false` | 勾选/取消 |
| `browser.wait_for` | `target_ref`、状态/超时 | 只读等待（属于只读叶子） |
| `browser.download` | `target_ref` | 受控下载（走宿主下载生命周期，不直接落任意路径） |
| `data.extract_fields` | `fields:[{alias,target_ref}]`、`required_aliases` | 行内/页面字段抽取，写 `extracted.jsonl` |
| `flow.if` | `when: ConditionExpr`、`then`、`else`、`on_unknown` | Kleene 三值条件分支；嵌套 ≤2 |
| `table.for_each_row` | `table_ref`、`row_ref`、`column_refs`、`key_column_refs`、`filter`、`post_assert`、`body`、`pagination`、`list_mutation_mode`、`on_row_error`、`max_pages/max_rows` | 表格逐行循环（仅顶层，禁止嵌套） |
| `dataset.for_each` | `dataset_ref`、`body`、`on_row_error`、`max_rows` | 上传 Excel/CSV 数据集逐行填表 |
| `human.pause` | `reason_code`、`target_ref` | 人工接管暂停，`resume_from_human` 续跑 |

**条件表达式**（[`validate_condition`](../../../jiuwenswarm/genesis_workbench/automation_flow.py#L176)、[`evaluate_condition`](../../../jiuwenswarm/genesis_workbench/automation_flow.py#L262)）：

- 逻辑：`all` / `any` / `not`，深度 ≤3；
- 原子：`element_exists`（target）、`cell_compare` / `var_compare`（12 种比较符：`eq, neq, contains, not_contains, starts_with, is_empty, not_empty, gt, gte, lt, lte, in`）；
- **Kleene 三值求值**：缺值、非数、探测不明确 → `unknown`，按 `on_unknown` 走 `mark_uncertain_and_skip` 或 `pause_human`（禁止把未知当 false）。

**定位器 `TargetLocator`**（[`validate_strategy`](../../../jiuwenswarm/genesis_workbench/automation_flow.py#L126)）：

- 策略白名单：`id`、`test_id`、`label`、`alt`、`role(+name,exact)`、`text(exact|contains, tag)`、`class_tokens(tag, tokens≤4)`、`attr(name∈{name,type,title,aria-label,placeholder}|data-*)`、`css_safe`（严格字符/禁用伪类校验）。
- **无 XPath、无坐标、无视觉**；单目标策略 ≤5。
- 目标可带 `cardinality`、`frame_chain`、`in_table`、`column_header`；运行时以 `selectStrategyMatches` / `intersectStrategyResults`（[`workbench_element_evidence.cjs:574`](../../../jiuwenswarm/channels/desktop/electron/workbench_element_evidence.cjs#L574)）**强策略集合求交**，强策略冲突视为歧义（`conflict`），弱策略（`class_tokens`）不夺权；命中判定区分 `occluded / target_hit / wrong_element_hit`（`classifyHitOutcome`）。
- 行内/范围内定位通过 `within_ref` / `$current_row` 与 `extraction_contract.resolve_target_scope_payload` 表达。

**绑定与参数化**：

- `value_binding` / `option_binding`：`source ∈ {input, row_field, constant}`；
- `validate_reusable_parameterization`（[`automation_flow.py:2071`](../../../jiuwenswarm/genesis_workbench/automation_flow.py#L2071)）禁止把字面业务 ID、临时节点 ID、`:nth-child`、带 query 的 URL 存进可复用配方（G5 相关）。

**抽取契约**（[`extraction_contract.py`](../../../jiuwenswarm/genesis_workbench/extraction_contract.py#L48)）：

- `FieldReading` 判别联合区分**真值**（含 `0`/`false`/`""`）与 **gap**（`missing / ambiguous / scope_missing / not_a_number / redacted / truncated / restricted` 等原因）；
- `validate_extract_receipt`（[`extraction_contract.py:261`](../../../jiuwenswarm/genesis_workbench/extraction_contract.py#L261)）：响应 key 与声明 alias **精确划分**、`correlationId` 匹配（防陈旧回执）、`missingReasons` 枚举、`required_aliases` 缺失即失败（`EXTRACT_REQUIRED_MISSING`）；协议违规 `protocol_invalid` 不发布任何值、也不触发 heal。
- 抽取结果写 `runs/<run_id>/extracted.jsonl`，按 `output_id` 去重、严格 JSONL（截断/坏行/无终止换行有独立错误语义），导出时表头去重并做公式注入防护（`automation_safety.export_ledger_xlsx`、`extraction_contract` 导出函数）。

### 3.3 录制、示教与编译

**录制契约**（[`skills_recorder.py`](../../../jiuwenswarm/genesis_workbench/skills_recorder.py)）：

- `Teaching(version∈{2,3}, steps≤240, gaps≤64, page_path, controls≤120)`；
- `TeachingStep.kind ∈ {click, input, select, check, uncheck, clear, enter, manual}`，带 `frame`、`control`、`control_ref`、`mark(pagination|result)`、`target`；
- `RecordingGap.reason ∈ {limit, sensitive, frame, order, navigation, closed, popup, timeout, unsupported, sequence, pause, download}`；
- `RecordedControlHint` 只存**静态结构提示**：`tag/role/accessibleName/labelText/idAttr/testId/stableClasses/dataAttrs/textExact/tableContext/pathDirs`（≤6 层），**从不存输入值**；密码/验证码标 `sensitive` gap。

**Electron 采集**（[`workbench_recording.cjs`](../../../jiuwenswarm/channels/desktop/electron/workbench_recording.cjs#L9)）：

- `collect()` 只接受 `event.isTrusted` 的用户事件：click / input / change / keydown Enter / dragstart；`extractHint`（:73）构造静态提示；
- `createRecorder`（:286）每 450ms 跨主帧与子帧轮询（`listTargetFrames`），documentId 变化记 `navigation` gap，下载触发记 `download` gap；
- 启停由 `workbench_views.cjs:3889`（startRecording）/ `3904`（stopRecording）托管，与 AI 自动化活动互斥；当前**仅同标签录制**。

**编译**（[`compile_teaching_note`](../../../jiuwenswarm/genesis_workbench/automation_flow.py#L1753)）：

- 控件 → `t_i` 多策略目标（[`build_target_from_hint`](../../../jiuwenswarm/genesis_workbench/automation_flow.py#L406)）：`test_id > id > role(name) > label > text > attr(data-action/data-field/placeholder/name) > class_tokens > css_safe(pathDirs)`，≤5 条；
- 自定义下拉"触发点击 + 选项点击"合并为单个 `browser.select(mode=custom)`；
- `input`/`select` 生成 `arg_n` 输入与 `input_meta`（`origin=compiler_generated`、`required=true`）；
- 命中变更动词正则（提交/审核/审批/保存/submit/approve…）的 click 标 `mutating=true`，生成 `MUTATING_STEP` 评审项；缺少定位器生成 `MISSING_LOCATOR`；未识别语义的 `manual` 生成 `human.pause` + `MANUAL_STEP`；存在 gaps 生成 `RECORDING_GAPS`；
- 生成默认 policy（`risk_tier`、`max_heals_per_run=3`、`enable_execution_mask=true`、`sample_trial_count=3` 等）、`catalog`、`lock`、`flow_ref`，经 `validate_automation_document` 后由 `DraftStore.save_teaching` / `compile_teaching_note`（[`task_drafts.py:474`](../../../jiuwenswarm/genesis_workbench/task_drafts.py#L474)、`:511`）落盘。

### 3.4 草稿修订、版本链与恢复

`AutomationRevisionRequest.action` 共 13 种（[`automation_flow.py:83`](../../../jiuwenswarm/genesis_workbench/automation_flow.py#L83)）：

`update_target`、`upgrade_batch`、`upgrade_dataset_batch`、`insert_if`、`insert_human_pause`、`insert_extract_fields`、`insert_download`、`convert_pause_to_click`、`insert_picked_click`、`delete_step`、`update_step`、`set_ai_callable`、`restore_revision`。

- 修订以 `expected_edit_version` 做 CAS；深拷贝当前文档推进 `revision`；`preview_only` 不落盘（[`preview_automation_revision`](../../../jiuwenswarm/genesis_workbench/automation_flow.py#L1685)、[`apply_automation_revision`](../../../jiuwenswarm/genesis_workbench/automation_flow.py#L1696)）；
- 批量升级只接受**连续、同级**的步骤选择（`_select_contiguous_top_level_steps`，G5-09/G5-10）；变更后有依赖清理与差异（`automation_dependencies.apply_dependency_cleanup_and_diff`）；
- 原稿 `teaching` / `source_teaching_id` 仅用于追溯，修订只作用于当前执行定义；
- **版本历史**：`DraftStore.head` 维护 `current/active/activation_id/pending/generation/changes` 与 `task_<48hex>.head` 锁文件（[`task_drafts.py:225`](../../../jiuwenswarm/genesis_workbench/task_drafts.py#L225)）；[`automation_history.py`](../../../jiuwenswarm/genesis_workbench/automation_history.py#L122) 校验父链、分页历史（`paginate_history_chain`）、可验证地解析历史修订（`resolve_verified_historical_revision`）并构造恢复文档（`build_restore_revision_document`）；`restore_revision` 动作可回到历史修订。
- 草稿/修订/编译接口：`runtime_bridge.py:8333`（POST `/task-drafts`）、`:8348`（`/task-drafts/revisions`）、`:8368`（`/task-drafts/teaching`）、`:8403`（`/teaching/{draft_id}/compile`）、`:8429`（`/automation/{draft_id}/revise`）、`:8535`（`/preflight`）、`:8602`（`/run`）、`:8688`（`/runs/{run_id}/resolve-row`）、`:8716`（ledger 导出）、`:8795/:8837`（运行/账本查询）、`:8898/:8927`（历史/历史修订）、`:8954`（`/heal`）、`:9063`（抽取导出）、`:9109`（删除）、`:9127/:9140`（激活/收藏）、`:9163`（修复）、`:9195`（列表）。
- 前端界面：`TeachingPanel.tsx`（录制/示教）、`TaskMaintenance.tsx`（草稿/预览/预检/运行/自愈/历史/账本）、`AutomationBatchModal.tsx`（批量数据集）、`AutomationLocatorEditor.tsx`、`FlowProposalCard.tsx`、`TaskDraftCards.tsx`、`TaskEditor.tsx`、`WorkbenchHistoryView.tsx`、`WorkbenchCollectionCard.tsx`。

### 3.5 预检、确认、运行与恢复

**请求模型**（[`automation_runner.py:108`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L108) 起）：

- `AutomationPreflightRequest`：`execution_mode∈{sample_trial, execute}`、`sample_limit≤50`、`dataset_id`、`dataset_binding`、`resume_run_id`、`resume_from_human`；
- `AutomationRunRequest`：`execution_mode∈{dry_run, sample_trial, execute}`、`confirm_write_batch`、`confirmation_token`（`wbc_<32hex>`）、`request_id`、`single_step_id`、`dataset_id`、`dataset_binding`、`resume_*`；
- `DatasetBindingSpec`：数据集/列摘要/列下标/业务键列（`dataset_ref == "runtime_upload"` 的显式确认绑定）；
- `ResolveUnknownRowRequest`：`row_key_hash`、`expected_seq`、`resolution∈{mark_succeeded, retry_once}`、`evidence_ref`；
- `ConfirmHealRequest`：`action∈{confirm_heal, reject_heal, reobserve}`，强制 `ticket + candidate_id`（禁止仅下标授权），可带 `save_patch_as_draft` + `draft_id + expected_edit_version`。

**准入与写门禁**：

- `automation_admission(steps)`（[`automation_runner.py:266`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L266)）分三类：`strict_readonly`（仅 `browser.wait_for` / `data.extract_fields` 叶子）、`controlled_export`（受控下载需服务端授权 `export_session_dir` 与 `authorized_export_steps`）、`write_or_interactive`；
- 非 dry_run 的写/交互流程必须持 `confirmation_token + request_id`：`ConfirmationTokenStore`（[`automation_safety.py:196`](../../../jiuwenswarm/genesis_workbench/automation_safety.py#L196)）一次性消费、绑定 `definition_digest / inputs / tab_id / expected_origin / request_id / run_id / request_digest / manifest_digest`，支持幂等回放；
- `TrialEvidenceStore`（[`automation_safety.py:37`](../../../jiuwenswarm/genesis_workbench/automation_safety.py#L37)）按定义摘要与修订累计试跑证据（`dry_run`/`sample_trial` 通过数），正式放量前需要足够试跑证据（12-28 2A 进一步把修订身份绑定到证据，属分批实现项）；
- `strict_readonly` 与 `controlled_export` 的 dry_run 不触发写票据；流程中若有字段/写入步骤，预检阶段（8535 路由）会签发令牌并校验数据集前置条件。

**运行主流程**（[`UnifiedAutomationRunner.execute`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L2226)）：

1. `validate_automation_document` → 判定 admission → 写流程校验令牌（含回放/摘要/清单）→ 校验数据集/绑定前置条件；
2. `_claim_target`：通过 Electron 桥 `POST /automation/begin` 申请页签独占租约（同租户/应用/身份绑定），结束 `/automation/end`；冲突/身份变化/页面文档代次变化即失败或暂停；
3. `_execute_locked`（[`automation_runner.py:2377`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L2377)）：载入/初始化 `RunStateStore` 运行态（`run_kind=workbench_automation`、`admission_category`、`namespace`、`identity`、`execution_mode`、`tab_id`、`expected_origin`、`definition_digest`、`revision`、`draft_id`、`binding_digest`、`inputs_digest`、`completed_pause_steps` 等）；
4. 打开/校验 `RowLedger(run_dir/ledger.jsonl)` 与 `extracted.jsonl`（续跑时严格读取，不自动修复/截断）；
5. 构造 `RecoveryBudget(max_model_calls=0, max_vision_calls=0, max_readonly_retries=2)`（[`recovery_policy.py:153`](../../../jiuwenswarm/genesis_workbench/recovery_policy.py#L153)）；
6. 按步骤树执行：`flow.if`、`browser.*`、`data.extract_fields`、`dataset.for_each`、`table.for_each_row`、`human.pause`；
7. 每个动作经 `ElectronAutomationBridgeClient`（[`automation_runner.py:617`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L617)）POST 到 Electron：`/automation/scan-table`、`/automation/exec-step`、`/automation/mask`、`/automation/observe-candidates`、`/automation/download-begin|consume|close`。

**续跑与恢复约束**（`_execute_locked` 开头）：

- 续跑必须匹配：namespace、tab_id、expected_origin、execution_mode、definition_digest、revision、draft_id、binding_digest；
- 存在 `unknown_outcome` 或待决 dialog 时禁止直接续跑，必须先核对业务结果；
- `resume_from_human` 记录已完成的 `human.pause` 步骤；`completed_pause_steps` 持久化；
- 运行锁：`RunStateStore` 的 writer 锁与运行态互相排斥（`run_state.py`）。

### 3.6 页内执行与字段读回协议

Electron 侧由 `main.cjs:2280-2304` 将 `/automation/*` 转发到 `workbench_views.cjs`，在 isolated world 注入并调用 [`execAutomationStepDom`](../../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs#L487)：

- 支持 op：`element_exists`、`browser.wait_for`、`data.extract_fields`、`browser.verify_candidate`、`browser.click`、`browser.fill`、`browser.select`、`browser.check`、`browser.download`；
- 执行前做**可达性/遮挡检测**（`probeHitTest` / 多点 `elementFromPoint` 跳过可信执行遮罩）、React/Vue 受控输入事件派发、选择框原生/自定义分支；
- 返回结构化动作回执：`dispatch∈{not_dispatched, dispatched, unknown}`、命中与失败证据、掩码/遮罩状态；等待期间检查取消；
- `workbench_views.cjs:4106` `installAutomationGuard` 监控身份/租户/文档代次变化；执行遮罩 `setExecutionMaskDom`（[`workbench_automation_dom.cjs:1894`](../../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs#L1894)）在非 dry_run 时拦截外部干扰并支持 `abort_requested`；
- **字段组协议**（`fieldProtocol=1`）：`prepare_group`（[`automation_runner.py:2790`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L2790)）先对字段组做 dryRun 预检，再填写并读回校验；失败码包含 `FIELD_READBACK_REQUIRED / FIELD_EFFECT_UNKNOWN / FIELD_INPUT_MISSING / FIELD_UNVERIFIED / FIELD_DEPENDENCY_CHANGED / FIELD_CONTEXT_MISSING / FIELD_PREFLIGHT_FAILED / FIELD_GROUP_INCOMPLETE` 等；`pending_field_ids` 支持中断后续填；
- 下载：受控 `browser.download` 经宿主 `/automation/download-begin|consume|close` 生命周期，绑定运行与行范围，重复到达/同名不覆盖等规则见 `downloads.cjs` 与 12-28 设计。

### 3.7 表格循环与数据集循环

**`table.for_each_row`**（[`run_table_loop`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L3780)）：

- 仅顶层、禁止嵌套；`table_ref / row_ref`、`column_refs / key_column_refs`、`filter`、`post_assert`、`body`；
- `pagination` 目前**仅支持 `mode="next_button"`**（需 `next_ref`）；必须从第 1 页开始，页码连续 +1；
- 每页先 `scan-table` 扫描（`scanTablePageDom` 生成行键/列/重复键检测/分页器信息），页处理前/后重扫（每页最多 `_MAX_RESCANS_PER_PAGE=200`），页切换需：
  - 页码 +1 且行键集合/范围稳定（`classify_page_transition`，[`automation_runner.py:370`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L370)）；
  - `_check_pager_conflicts`（:3890）校验 tableRef/queryRef/totalRows 漂移、跳页、跨页重复/缺失行，冲突直接硬阻断（`ROW_KEY_COLLISION`、`ROW_KEY_MISSING`、`COLLECTION_*`、`PRECONDITION_CHANGED` 等）；
- `list_mutation_mode ∈ {in_place, shrink_on_mutate, auto_detect}`：基于已处理行键集合差量，防漏/防重；
- `on_row_error ∈ {skip_and_record, pause_human, abort}`；`post_assert` 在该行处理后重扫校验；
- 每行写账本（`dispatching → final`）；未知/异常按 `decide_run_status` 汇总。

**`dataset.for_each`**（[`run_dataset_loop`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L3661)）：

- 数据集来自 `/task-drafts/automation/datasets/upload`（[`AutomationDatasetStore`](../../../jiuwenswarm/genesis_workbench/automation_dataset.py#L299)，存于草稿命名空间 `automation_datasets/`）：XLSX/CSV 解析保留列位置身份（重名表头生成唯一列身份，`parse_tabular_bytes_detailed`），压缩大小/行数限制、CSV 公式注入防护；
- 行键采用 HMAC（`_hmac_row_key(namespace, raw_key)`），展示用脱敏 `display_label`；
- 行内步骤通过 `row_field` 绑定取值；`on_row_error` 与表循环同枚举；`dataset_binding` 要求显式列索引与业务键列确认（`DatasetBindingSpec`），防止换文件/错列/伪造绑定；
- 续跑按行键 ledger 跳过已完成行；跨运行业务去重继续生效。

**表格/分页辅助（AI 与数据链）**：`workbench_targets.cjs`（`inspectTargets` / `inspectPager`：30 秒观察票据 + MutationObserver + 9 点遮挡检测）、`workbench_observed_post.cjs`（POST 分页响应链校验：first/previous/position/cursor/offset/total 连续性）、`dom_read.py`（`DomReadPlan` / 布局锚点/相对匹配）、`dom_resume.py`（`checkpoint_plan` / `DomResume` 断点续采）、`collection_state.py`、`page_observation.py`、`source_binding.py`。这些目前属于**数据读取链**，尚未成为 v2.1 流程步骤（见 §9 缺口）。

### 3.8 写入安全、账本与回执

**`RowLedger`（append-only 两阶段 WAL，`runs/<run_id>/ledger.jsonl`）**（[`automation_runner.py:724`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L724)）：

- 记录字段：`seq`（物理严格连续）、`ts`、`step_id`、`page_index`、`row_key_hash`（`hmac:<32hex>`）、`display_label`（脱敏）、`phase∈{dispatching, final}`、`operation_id`（首个 `dispatching` 生成并沿用到 `final`）、`outcome`、`mutated`、`error_code`；
- 追加前 `fsync`；严格读取 `read_jsonl_strict`：序号不连续、缺终止换行、坏行均拒绝；
- 崩溃恢复仅在一次持锁、整文件校验通过后进行：悬挂 `dispatching` 收敛为 `final + unknown_outcome + CRASH_DURING_DISPATCH`，**永不自动重试**；
- `is_processed` 将 `succeeded / skipped_condition / uncertain / unknown_outcome / dispatching` 均视为已处理（禁止重复派发）；仅 `failed` 可在授权重试条件下重试。

**`WriteContract`（服务端业务回查）**（[`automation_runner.py:831`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L831)）：

- `build_readonly_write_contract` 要求 `query_record` 返回 `business_id / org_id / state / version / proof`（可选 `operation_id / value_digest / evidence_ref`）；
- phase：`before` 判定 `ready`；`after / prior` 判定 `confirmed`（state 在目标态且 operation/value 匹配）或 `rejected`；`resolve` 用 `evidence_ref` 人工核对；任何缺失字段/不匹配一律 `unknown`（fail-closed）；
- 写批次以 `ApprovedBatch`（`manifest` + 行对象/值摘要 + `ApprovedBatch.rows` + `contract`）冻结已确认范围；`request_digest` 绑定草稿、输入、页签、来源、模式、数据集绑定等；`autosave_step_id`、`retry_grants` 记录在 manifest；
- 未决写必须经 `/runs/{run_id}/resolve-row`（`mark_succeeded` / `retry_once`）并附 `evidence_ref`，且校验 `expected_seq` 防陈旧。

**回执与终态**：

- `build_run_receipt` / `project_run_receipt`（[`automation_runner.py:484`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L484)、`:563`）输出 counters（`pages_scanned / rows_seen / matched / succeeded / skipped_condition / skipped_already_done / failed / uncertain / unknown_outcome / extracted / downloaded`）、`ledger_total`、预览上限的账本项与投影；
- `decide_run_status`（:446）区分 `completed / paused / failed / stopped` 等终态；
- 账本导出 `/runs/{run_id}/ledger/export` 与抽取导出 `/runs/{run_id}/extracted/export` 均从已校验收据生成。

### 3.9 漂移自愈（人确认、作用域受限）

- 触发：步骤失败且分类为 `not_found + not_dispatched` 时 `maybe_trigger_heal`（[`automation_runner.py:2599`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L2599)）；存在 `unknown_outcome`/未决写时禁止生成自愈卡；
- 候选观察：Electron `observeCandidatesDom`（[`workbench_automation_dom.cjs:1526`](../../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs#L1526)）返回限 60 个可见可交互候选，操作员侧最多保留 8 个；含 `induceSimilarLocator` 两样本相似元素归纳；
- 票据：`issue_active_heal`（[`heal_protocol.py:84`](../../../jiuwenswarm/genesis_workbench/heal_protocol.py#L84)）签发 `ticket`（TTL 120s）、候选 `candidate_id`、`scope_digest`；确认必须同时带 `ticket + candidate_id`；
- 确认与保存：`/runs/{run_id}/heal`（`runtime_bridge.py:8954`）→ `resolve_heal` 现场用 `browser.verify_candidate` 以同一文档 key 重验候选 → `resolve_scoped_healed_strategies`（[`heal_protocol.py:233`](../../../jiuwenswarm/genesis_workbench/heal_protocol.py#L233)）生成**仅当前 step/definition_digest/revision/scope_digest/row_key** 生效的临时策略；`save_patch_as_draft` 仅当该 target 仅被单处引用（`is_target_saveable_as_draft`）才走修订 CAS 回存草稿；
- 预算：每 run 默认最多 3 次（`policy.max_heals_per_run`），Runner 的 `RecoveryBudget` 对模型/视觉调用为 **0**，只允许 2 次只读重试；**不存在 AI/视觉自动兜底**；
- 失败分流：`classify_failure_evidence` / `choose_recovery` / `validate_recovery_proposal`（[`recovery_policy.py`](../../../jiuwenswarm/genesis_workbench/recovery_policy.py#L43)）和 `ActionLoopGuard`（:322）提供失败分类、恢复建议校验与防循环；`repair_advice.py` 对分页候选只给出设计建议级 LLM 选择（不直接执行）。

---

## 4. 编译型自动化技能（`wb-*`，`genesis_automation`）

### 4.1 技能包与校验

- 产物目录：`SKILL.md`（frontmatter name 与 slug 一致、description 有语义）、`skill_display.md`（zh/en `display_name`/`description`）、`workflow/steps.json`、`meta/locators.json`、`meta/manifest.json`（SHA-256 完整性）、可选 `scripts/transform.py`；
- `ALLOWED_STEP_PRIMITIVES`（[`validator.py:13`](../../../jiuwenswarm/genesis_automation/validator.py#L13)）共 **14 个原语**：`switch_tab, navigate, click, fill, select, wait_for, capture_api, read_api_data, fetch_paginated, extract_table, capture_screenshot, human_checkpoint, run_transform, foreach_row`；旧工具别名经 `STEP_OP_ALIAS_MAP` 归一；
- `validate_automation_skill_bundle` 校验 frontmatter、双语展示字段、占位文案、manifest 等，与 skill-creator 交付契约对齐。

### 4.2 生成、修订与提纯

- `compile_automation_skill`（[`compiler.py:404`](../../../jiuwenswarm/genesis_automation/compiler.py#L404)）：slug 生成/防冲突、原子提交、定位器规范化与 `locators.json`、默认 `transform.py`、`manifest` 哈希；
- 定位器补丁与回滚：`apply_skill_locator_patch`（:706）、`rollback_skill_locators`（:878），保留上一版本；
- `refiner.py`：确定性预处理 + LLM 语义提纯（300s 超时、可取消、质量门禁 `_assess_draft_quality`、单轮自修、失败显式 `failed` 不静默降级），产物 `skill_md_body`；
- `creator_handoff.py`：导出蓝图移交任务空间 `skill-creator`；
- `agent_builder.py`：从一句话创建"专家"Profile（`/experts/draft` 与 `/experts`）。

### 4.3 回放、自愈与路由

- `AutomationSkillRunner`（[`runner.py:98`](../../../jiuwenswarm/genesis_automation/runner.py#L98)）：按 `steps.json` 顺序执行、幂等续跑、高危 `human_checkpoint` 挂起、调用 `execute_unprivileged_transform`（:58，剥离 CDP/模型密钥等环境变量的独立子进程运行 `transform.py`，仅读写本次 run 数据目录）；
- `McpStdioStepExecutor`（[`mcp_executor.py:152`](../../../jiuwenswarm/genesis_automation/mcp_executor.py#L152)）：以 `ELECTRON_RUN_AS_NODE` 与目标解析器契约拉起 `target_mcp_wrapper.cjs`，把原语映射为 Playwright/WorkBench 工具；
- `create_llm_heal_resolver`（[`mcp_executor.py:499`](../../../jiuwenswarm/genesis_automation/mcp_executor.py#L499)）：`wb-*` 回放时定位失败的**有界 LLM 自愈**——在 ≤80 个页面候选中让模型选一个重定位；仅作用于该链，不进入 v2.1 Runner；
- `RunStateStore`（[`run_state.py:66`](../../../jiuwenswarm/genesis_automation/run_state.py#L66)）：`base_dir = get_workspace_root_dir()/workbench/runs`；维护运行状态、`protect_workbench_effects` 未知结果挂起与快照；
- HTTP：`/api/genesis/automation/*`（[`router.py:271`](../../../jiuwenswarm/genesis_automation/router.py#L271)）提供 `export-excel`、`archive-artifact`、`download-artifact`、`skills`、`skills/refine`、`skills/refine-stream`（SSE）、`skills/prepare-creator-handoff`、`skills/compile`、`heal-step`、`skills/{slug}/apply-patch|rollback`、`runs`（GET/POST/resume）、`experts/draft`、`experts`；
- 定时/复用：无独立调度器；主 Agent/`runtime/cron` 通过 `run_workbench_automation_skill` 工具（[`workbench_toolset.py:2104`](../../../jiuwenswarm/genesis_workbench/workbench_toolset.py#L2104)）与 `workbench_invoke_saved_flow`（:3838）触发。

---

## 5. AI 探索与采集链（ReAct + 工具）

### 5.1 运行时装配

- [`runtime_bridge.py`](../../../jiuwenswarm/genesis_workbench/runtime_bridge.py) 组织回合（`TaskIntent` 规划 → 导航/页面探测 → 单系统或多源选源 → 执行/工具调用 → 数据集发布 → 聚合/对账/报告 → `TurnEvidence` 交付判断）；
- 会话装配 DeepAgent + MCP server `workbench_browser_<wb_session_id>`（`server_name="workbench_browser"`，[`runtime_bridge.py:1781`](../../../jiuwenswarm/genesis_workbench/runtime_bridge.py#L1781)）：Playwright 官方 MCP 工具 + `target_mcp_wrapper` 自定义工具 + 后端 `workbench_*` 工具；
- [`browser_pool.py`](../../../jiuwenswarm/genesis_workbench/browser_pool.py#L285) `WorkbenchBrowserPool` 管理主/副标签的懒连接客户端（LRU、空闲 TTL、预热、错误分类），服务 AI 阅读路径；`browser_pool.call_tool` 走 `recovery_policy.ActionLoopGuard`；
- 会话与历史：`workbench_sessions/<wb_session_id>/session_meta.json`、`binding.json`、`messages.json`、`turns.jsonl`、`turn_requests/`（见 AGENTS 约定与 `session_storage.py` / `history_store.py`）。

### 5.2 工具面

**`target_mcp_wrapper.cjs`（Electron 侧，stdio MCP）**

- 基于 `@playwright/mcp`，单目标/多目标白名单 `guardedContext`、文档/身份守卫（`createIdentityGuard`）、origin 校验、`isHighRiskActionArgs` 文本检查 + `verifyLiveDomHighRisk` 实时 DOM 复核；
- 策略档位：`unrestricted`（默认）、`read_only`（仅观察）、`guided_auto`（禁止任意 JS/上传/控制台/网络等并拦截高危点击）；
- 屏蔽工具：`BLOCKED_TOOLS`（`browser_close / browser_install / browser_tabs`；workbench 会话还禁 `browser_handle_dialog`）；`WORKBENCH_READ_ONLY_TOOLS`；`WORKBENCH_SCOPED_ONLY_TOOLS`；`WORKBENCH_GUIDED_BLOCKED_TOOLS`（`browser_handle_dialog / browser_evaluate / browser_run_code / browser_run_code_unsafe / browser_file_upload / browser_console_messages / browser_network_requests`）；
- **自定义工具**（[`target_mcp_wrapper.cjs:1107-1354`](../../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs#L1107)）：`workbench_page_profile`、`workbench_frame_snapshot`、`workbench_frame_click`（同源 iframe）、`workbench_capture_api`（观测 GET/POST JSON API 全量分页抽取）、`workbench_collect_paginated_table`（SPA/JSP 表格多页翻页，支持断点 `resume_state`）、`workbench_capture_screenshot_data`（限域 JPEG）、`workbench_list_visible_links`、`workbench_follow_visible_link`、`workbench_nav_scan / nav_act / nav_verify / nav_shot`（菜单导航，含视觉兜底截图）、`workbench_read_visible_table`、`workbench_list_apis`、`workbench_inspect_api_schema`、`workbench_export_api_data`、`workbench_switch_target`；
- 页面证据/观测模块：`workbench_observation.cjs`（bindingId/seq/queryGeneration/documentGeneration 票据与基线）、`workbench_observed_post.cjs`（POST 分页链校验）、`workbench_element_evidence.cjs`（`observeElementEvidenceDom`：role/name 来源、region、hitTest、occlusion、iconOnly、forgedRef、shadowRoot、分页方向过滤；`sanitizeCandidateForModel` 脱敏后给模型）、`workbench_targets.cjs`（`inspectTargets` / `inspectPager`）、`workbench_nav/*`（菜单导航 scan/act/verify/shot/safety）。

**后端 `workbench_toolset.py` 工具（节选）**

- 会话/读取：`workbench_inspect_page`、`workbench_capture_api_dataset`、`workbench_visual_inspect`、`workbench_frame_click`、`workbench_open_tab`、`workbench_request_human_handoff`、`workbench_follow_link`、`workbench_list_page_links`、`workbench_list_read_targets`、`workbench_capture_visible_table`、`workbench_ocr_image_attachment`、`workbench_delegate_tab_task`；
- 表单/预填：`workbench_inspect_target_form`、`workbench_propose_fill_plan`；
- 数据集/计算：`workbench_register_records`、`workbench_list_datasets`、`workbench_inspect_dataset`、`workbench_query_datasets`、`workbench_combine_datasets`、`workbench_analyze_dataset`、`workbench_render_chart`、`workbench_import_downloaded_file`；
- 报告/交付：`workbench_generate_word_report`、`workbench_generate_ppt_report`、`workbench_reconcile_datasets`、`workbench_generate_reconciliation_reports`、`workbench_export_excel`、`workbench_deliver_file`；
- 复用：`workbench_invoke_saved_flow`、`run_workbench_automation_skill`。

### 5.3 规划、选源与数据链

- **规划**（[`task_planning.py`](../../../jiuwenswarm/genesis_workbench/task_planning.py)）：`TaskIntent` 含 `Goal / NavigationTarget / BrowserRead / McpRead / ReuseRead / TabFillTarget`；`interpret` 生成意图、`bind_data_intent` 绑定目录字段；校验数据源契约（`validate_data_source_contract`）、字段冲突澄清（`_build_field_conflict_clarify`）；确定性选源 `try_select_tab_source_deterministically` 与模型选源 `select_tab_source` 分层；
- **执行**（[`task_execution.py`](../../../jiuwenswarm/genesis_workbench/task_execution.py#L428)）：`validate_sources`、`collect_browser_source`、`execute_data`、MCP 读取（`inspect_mcp / execute_mcp`）；来源证据/部分采集检测/读预算；
- **多源与跨系统**（[`multi_source.py`](../../../jiuwenswarm/genesis_workbench/multi_source.py#L848)）：`authorize_open_tabs`、`resolve_tab_for_plan`、`probe_single_tab`、`prepare_fill_target`、`prepare_reconciled_oa_draft`、`run_multi_source_collection`（逐页签先配方、再确定性选源、再模型选源）；
- **读取与发布**：`read_sources.py`（快照适配/内容指纹/严格解析）、`page_stream.py`（流式分页采集、取消与进度）、`batch_store.py`（批存预算/原子写/恢复/磁盘保护）、`datasets.py`（不可变数据集元数据、发布与配额）、`sql_query.py`（只读 SQL 查询）、`reconciliation.py`（双源对账、差异报表、精确金额、约束核验）、`report_generators.py` / `word_report.py` / `excel_exporter.py`；
- **交付验证**：`verification.py` 的 `TaskContract / TurnEvidence / RequestHints` 核对指标、来源、计算与交付物，防止模型"口头完成"；
- **新近采集可靠性模块**（2027-01-01 批）：[`page_observation.py`](../../../jiuwenswarm/genesis_workbench/page_observation.py)（观测通道/`TargetObservation`/`PageReader`/`PRIVATE_FIELDS`）、[`source_binding.py`](../../../jiuwenswarm/genesis_workbench/source_binding.py)（来源记录选择/目录匹配/`SourceRead`）、[`collection_state.py`](../../../jiuwenswarm/genesis_workbench/collection_state.py)`CollectionState`、[`dom_read.py`](../../../jiuwenswarm/genesis_workbench/dom_read.py)`DomReadPlan`、[`dom_resume.py`](../../../jiuwenswarm/genesis_workbench/dom_resume.py)`DomResume` 断点续采。

### 5.4 观测 API 配方（`ObservedRecipe`）与可调用流程

- [`ObservedRecipe`](../../../jiuwenswarm/genesis_workbench/observed_recipes.py#L208) / `ObservedRecipeStore`（:293）：按 `(owner, app_id)` 命名空间隔离，落 `workbench_skills/observed_recipes/<ns>`；含 `menu_path`、`nav_fingerprint`、`target_url_path`、路由模板、`api_url_path`、`items_path`、`page_param`、`full_scope`、`scope_mode(follow_current|fixed_constraints)`、`fixed_scope_filters`、`metrics`、`deliverables`、`field_labels`、`exclusions`、`ai_callable` 等；摘要防篡改、含 `run_count/last_run_at`；
- **新鲜度判定**（[`recipe_freshness.py`](../../../jiuwenswarm/genesis_workbench/recipe_freshness.py#L256)）：`normalize_page_route` 区分普通路径/SPA 业务 hash 路由/锚点/未知 hash 并模板化动态段；`canonical_query_scope_digest` 剔除分页/排序/随机参数；`select_live_api_for_recipe` 结合 `queryGeneration/documentGeneration`、`verified_empty`、`schema_drift`、`ambiguous_field` 给出是否可用/降级判定；drifted 时 `build_staged_fallback_from_recipe` 降级为重新探索；
- **可调用流程**（[`callable_flows.py`](../../../jiuwenswarm/genesis_workbench/callable_flows.py#L127)）：`discover_callable_flows` 把 AI 可调用的 v2.1 草稿/配方暴露给主 Agent；数据类返回 `dataset_id`，写类生成 `wfp_*` 确认提案（`CallableProposalStore`、`CallableProposalBatchRunner`、`evaluate_proposal_preview`）。

### 5.5 审批、外发与审计

- 高危动作审批与统一权限队列：探索链通过 `target_mcp_wrapper` 的高危实时复核与 `guided_auto` 策略拦截；v2.1 写批次走 `ConfirmationTokenStore` + 试跑证据 + 预检；`wb-*` 走 `human_checkpoint`；
- 数据外发分区：`egress_policy.py`（`AppEgressParticipant / CrossSystemEgressEnvelope / ModelEgressBinding`、`compute_egress_envelope`、`validate_active_model_binding`）约束跨系统数据与视觉/模型调用合规；
- 身份/授权：`execution_contract.py`（`RunRequirements`、`permitted_tools`）；`browser_pool`/`multi_source` 授权标签与来源；宿主 `createIdentityGuard`（`target_mcp_wrapper.cjs:6875`）防登录身份切换；
- 审计与诊断：`workbench_diagnostics`、`history_store`、`[workbench.diag]` 日志、运行账本与回执导出、`genesis_auth`/same-origin 校验（写入类路由依赖 `_require_same_origin`）。

---

## 6. 存储、安全与通用约束

### 6.1 本地存储布局

| 路径（工作区根 `get_workspace_root_dir()` 下，除非注明） | 内容 | 实现 |
|---|---|---|
| `workbench/runs/<run_id>/state.json` | 运行状态、执行上下文、`completed_pause_steps`、`healed_targets`、`write_manifest`、恢复预算用量等 | [`run_state.py:66`](../../../jiuwenswarm/genesis_automation/run_state.py#L66) |
| `workbench/runs/<run_id>/ledger.jsonl` | 两阶段写账本（严格 JSONL，逐行 fsync） | [`RowLedger`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L724) |
| `workbench/runs/<run_id>/extracted.jsonl` | 抽取记录（`output_id` 去重，严格读取） | `jsonl_integrity.py` |
| `workbench/runs/<run_id>/...` | 文本/报告/Excel/下载产物、交付物 | `report_generators.py`、`reconciliation.py`、`excel_exporter.py` |
| `workbench_skills/task_drafts/<ns[:32]>/` | 示教、草稿修订、head/lock、试跑证据、确认票据、`automation_datasets/` | [`task_drafts.py:231`](../../../jiuwenswarm/genesis_workbench/task_drafts.py#L231)、[`automation_safety.py`](../../../jiuwenswarm/genesis_workbench/automation_safety.py#L46)、[`automation_dataset.py:299`](../../../jiuwenswarm/genesis_workbench/automation_dataset.py#L299) |
| `workbench_skills/observed_recipes/<ns[:32]>/` | 观测 API 配方 | [`observed_recipes.py:302`](../../../jiuwenswarm/genesis_workbench/observed_recipes.py#L302) |
| `<agent_skills_dir>/wb-*/` | 编译型技能包（`SKILL.md` + `workflow/steps.json` + `meta/*` + `scripts/transform.py`） | [`compiler.py`](../../../jiuwenswarm/genesis_automation/compiler.py#L404) |
| `<root>/profile/workbench_sessions/<wb_session_id>/` | AI 会话消息、绑定、轨迹账本（见 AGENTS 约定） | `session_storage.py` / `history_store.py` |

### 6.2 不变量与安全边界（现行实现）

1. **单一 CDP 所有者**：同一 `WebContentsView` 仅 `target_mcp_wrapper.cjs` 一条 CDP 连接；v2.1 确定性执行不连 CDP。
2. **宿主隔离 / 最小授权**：只操作显式白名单业务 `tabId`；`guardedContext` 只映射授权页；标签执行先申请独占租约。
3. **凭据零出站**：录制不存输入值；抽取/账本/日志脱敏；敏感字段名/值不进入可复用配方；下载与导出路径受服务端校验。
4. **读写分治**：读走 DOM 采集或已授权的只读 API 快照/分页重放；写只经 UI 通道并受确认票据、试跑证据、字段读回、高危复核约束；禁止 API 写。
5. **能力分离**：`wb-*` 的 `transform.py` 无浏览器特权/无 CDP/无密钥环境，独立子进程与目录隔离（`execute_unprivileged_transform`）。
6. **未知不重试**：账本 `unknown_outcome` 与 `dispatching` 永不自动重发，必须人工凭 `evidence_ref` 核对或用业务回查契约确认。
7. **模型不提高可信等级**：条件求值三值、抽取 gap 语义、分页证明链、`TurnEvidence` 交付判断均基于证据而非模型自述；v2.1 Runner 模型预算为 0。

---

## 7. 测试与设计资产索引

- **测试规模（基线）**：`tests/unit_tests/genesis_workbench/` 82 个测试文件、`tests/electron/` 70 个、`tests/unit_tests/genesis_automation/` 3 个。代表覆盖：
  - 示教/编译/修订/分组：`test_teaching_automation_m1.py`、`test_automation_m2_m3.py`、`test_automation_a2.py`、`test_automation_a3.py`、`test_automation_a6_consistency.py`、`test_rpa_1a_draft_dataset_grouping.py`、`test_callable_flows.py`；
  - 写入安全/恢复/自愈：`test_automation_m4_safety.py`、`test_automation_m5_dataset_heal.py`、`test_3c_heal_confirm_and_save_decoupling.py`、`test_automation_pagination_failures.py`、`test_workbench_field_integrity.py`；
  - 分页/续采/观测：`test_automation_c1_pagination.py`、`test_dom_read.py`、`test_dom_resume.py`、`test_collection_state.py`、`test_page_observation.py`、`test_source_binding.py`、`test_observation_acceptance.py`；
  - 数据/对账/报告：`test_workbench_datasets.py`、`test_workbench_reconciliation.py`、`test_po_reconciliation_e1.py`、`test_workbench_analytics_and_report.py`、`test_controlled_export_d2.py`；
  - G 批契约（12-28 分批）：`test_1b_wait_and_recipe_freshness.py`、`test_2a_run_version_and_isolation.py`、`test_2b_dependencies_and_binding.py`、`test_2c_jsonl_integrity_and_resume.py`、`test_3a_receipts_scope_and_export.py`、`test_3b_reachability_loop_and_recovery.py`、`test_3d_history_ledger_and_restore.py`、`test_4a_query_generation_and_recipe_v2.py`、`test_4b_clarification_and_history_summary.py`；
  - Electron：`workbench_automation_a1/a2/b1/b2/b3/c1/c2/c3/m2_m3/m4*.test.cjs`、`target_mcp_wrapper_policy.test.cjs` 等。
- **设计/契约资产**：`docs/workpal/应用助理/` 15 份系列文档；`.agents/agent-docs/specs/jiuwenswarm/genesis_workbench/S_01_read_only_execution.md`～`S_05_write_effect_recovery.md`；`features/F_20261231_*.md`、`F_20270101_*.md` 等实现记录；设计总案 `D-20261231-1327-workbench-browser-reliability`。

---

## 8. 供开源对标使用的维度索引

后续调研其他开源项目时，按以下维度对照本仓现有入口与边界：

| 对标维度 | WorkPal 现行入口 / 契约 | 当前能力与边界 | 调研他项时重点看 |
|---|---|---|---|
| 1. 页面感知 / 快照 | `page_observation.py`、`workbench_observation.cjs`、`workbench_element_evidence.cjs`、`target_mcp_wrapper`（`browser_snapshot`、`workbench_page_profile/frame_snapshot`、`workbench_nav_shot`） | 观测票据（bindingId/seq/queryGeneration/documentGeneration）、候选证据（role/name、hitTest、occlusion、iconOnly、forgedRef、shadowRoot）、视觉兜底截图；无坐标点击 | 感知压缩/裁剪、增量 DOM、ref/handle 绑定与失效、a11y vs DOM vs 截图、iframe/shadow/virtual list、上下文预算 |
| 2. 动作执行 / 定位 | 12 ops + `TargetLocator` 多策略 + `execAutomationStepDom`；`target_mcp_wrapper` Playwright 工具 | 多策略求交、强策略冲突即歧义、遮挡/可达性检测、受控输入事件、原生/自定义下拉、无 XPath/坐标回退 | 选择器回退链、stale 元素处理、坐标/视觉兜底（仅作对照）、重试与重复副作用防护 |
| 3. 等待 / 页面同步 | `browser.wait_for`、`classify_page_transition`、`workbench_observed_post.cjs`、`recipe_freshness.py` | 固定等待仅节流；页切换靠页码+行键稳定；观测 POST 分页链；有 generation 概念 | 条件等待、网络空闲、DOM diff/稳定判定、事件/多文档同步、兜底超时 |
| 4. 循环 / 条件 / 分页 | `flow.if`（三值条件）、`table.for_each_row`、`dataset.for_each`、`pagination(next_button)` | 规则化三值条件；表/数据集循环仅顶层、禁止嵌套；分页仅 `next_button`、须从第 1 页且页码+1；无通用 while/变量赋值 | 通用循环/嵌套/DAG、循环失败语义、分页形态（URL 参数/游标/加载更多/滚动）、去重/连续性证明、批处理并发 |
| 5. 数据抽取与准确性 | `extraction_contract.py`、`datasets.py`、`sql_query.py`、`reconciliation.py`、`verification.py` | value/gap 判别、精确 key 划分、correlationId、required 缺失失败；数据集为标量字符串，runner 内无类型/Schema 强校验与交叉核验；对账在分析/报告链 | 输出 schema 校验、类型/精度、提取缓存指纹、影子校验、推断与事实分离、答案依据审计 |
| 6. 写入安全与恢复 | `RowLedger`、`WriteContract`、`ApprovedBatch`、`ConfirmationTokenStore`、`TrialEvidenceStore`、`ResolveUnknownRowRequest` | 两阶段 WAL、未知永不重派、业务回查（business_id/org/state/version/proof）、试跑门禁、字段读回协议、回执投影 | 幂等键、幂等提交、在途提交拦截、下载去重、版本/回滚、崩溃恢复 |
| 7. 自主探索与规划 | `task_planning.py`、`task_execution.py`、`workbench_toolset.py`、ReAct 会话 | 规则/契约驱动规划 + 模型补歧义；多源选源顺序（配方→确定性→模型）；多标签授权与委派；无 AI 自动生成 v2.1 流程通道 | Agent loop 形态（工具循环/多步 ReAct）、目标分解、规划校验与修复、进度/无进展检测、独立验收 |
| 8. 经验沉淀与自愈 | 录制→编译（`compile_teaching_note`）、修订/历史链、`ObservedRecipe`+新鲜度、`wb-*` 编译+LLM heal、`callable_flows`、`heal_protocol` | 多条沉淀链并存、模型不统一；v2.1 仅人确认作用域自愈，无 AI 兜底/失败 episode 沉淀/回归基线；`wb-*` 有界 LLM 定位自愈（不跨链） | 录制→可执行资产编译、缓存/脚本生成、失败 episode 与离线修补、版本生命周期与回滚、资产健康度/回归测试 |
| 9. 浏览器 / 会话管理 | Electron `WebContentsView` + `main.cjs`/`workbench_views.cjs`、`browser_pool.py`、`target_mcp_wrapper` | 业务标签由宿主管理、租约与身份守卫、主/副标签池 LRU、持久化登录态；录制仅同标签；无桌面 C/S 自动化 | 会话隔离、profile/cookie 持久化、多标签/并发池、实时预览流、connect-over-CDP、扩展/权限模型 |
| 10. 安全与合规 | `target_mcp_wrapper` 策略集、`egress_policy.py`、`automation_safety.py`、`execution_contract.py`、`genesis_auth` same-origin | 域名/工具策略、凭据零出站、读写分治、外发分区、审计与诊断；无后台常驻监听/全局网络拦截 | 权限最小化、prompt injection 防护、凭据处理、审批链、审计与可追溯、数据分级外发 |
| 11. 编排与调度 | `runtime/cron` + `run_workbench_automation_skill` / `workbench_invoke_saved_flow`、`genesis_automation/runs` | 复用主 Agent 调度；无独立可视化流程设计器/通用 DAG；无并行批处理编排 | 定时/触发、批处理并发与幂等、跨系统编排、人工检查点、队列与租约 |
| 12. 可观测与诊断 | `RunStateStore`、`RowLedger`、回执/导出、`history_store.py`、`workbench_diagnostics`、F 记录 | 运行态/账本/回执/审计/项目诊断较完整；资产级成功率/漂移指标与回归基线缺失 | artifact/录像/截图/DOM 快照、动作阶段与错误分类、trace、replay、指标与告警 |
| 13. 前端交互与可编辑性 | `TeachingPanel / TaskMaintenance / AutomationBatchModal / AutomationLocatorEditor / ObservedRecipePanel / WorkbenchSkillRunnerView` 等 | 录制示教、草稿修订、预览/预检/运行/自愈/历史/账本、批量上传、常用任务面板；非拖拽式流程设计器 | 可视化编排、步骤编辑、审批卡、进度时间轴、错误恢复 UI、可访问性 |

---

## 9. 现行边界与已知缺口（供后续对标参考）

> 以下为基线时刻的客观现状；部分对应 12-26 / 12-28 已立项的分批工作包，具体实现进度以工作区与 F 记录为准。

1. **两条模型并存**：v2.1 流程（12 ops）与 `wb-*` 技能（14 原语）各自的安全/循环/自愈语义不同；AI 探索成功不能自动沉淀为 v2.1 草稿。
2. **分页形态窄**：v2.1 仅 `next_button` 且须从第 1 页起；read 链的 URL 参数/游标/断点续采/DOM 续采能力尚未作为流程步骤复用。
3. **自愈分级不足**：v2.1 无只读步骤 AI 自动重定位；失败信息只作为当场票据，无 episode 持久化/聚合/修订提案；`wb-*` 的 LLM 自愈不跨链。
4. **数据准确性"契约之后"缺口**：抽取结果为标量字符串，无字段类型/精度/枚举/唯一键强校验；runner 内不与实时 API/二次扫描交叉核验；`reconciliation` 未接入 v2.1 表循环。
5. **迭代下载隔离**：表/数据集循环逐行下载的基线隔离需核对实现（12-26/12-28 设计已涉及，尚未在本文确认完整覆盖）。
6. **资产治理缺口**：三类资产（v2.1 草稿、`ObservedRecipe`、`wb-*`）无统一健康度台账（成功率/自愈率/最近漂移/最后验证）；trial 证据目前是次数，不是可重放回归基线；配方命中后无影子抽样校验。
7. **录制范围**：仅同标签、仅 `isTrusted` 事件、450ms 轮询；跨标签录制、弹窗/上传语义、登录态续接不在示教模型内。
8. **单体体量偏大**：`runtime_bridge.py`（9570 行）、`automation_runner.py`（4445 行）、`workbench_toolset.py`（3875 行）、`task_planning.py`（3801 行）、`target_mcp_wrapper.cjs`（7801 行），后续扩展需防耦合膨胀。
9. **测试边界**：以合成页面/DOM 夹具与模拟驱动为主，未覆盖真实政企站点端到端验收。

---

## 10. 关键源码地图（速查）

| 模块/文件 | 职责 | 关键锚点 |
|---|---|---|
| [`jiuwenswarm/genesis_workbench/automation_flow.py`](../../../jiuwenswarm/genesis_workbench/automation_flow.py) | v2.1 契约、三值条件、定位策略、编译、修订、依赖接入 | `ALLOWED_AUTOMATION_OPS` :51、`validate_strategy` :126、`evaluate_condition` :262、`compile_teaching_note` :1753 |
| [`automation_runner.py`](../../../jiuwenswarm/genesis_workbench/automation_runner.py) | 确定性解释器、预检/令牌、行账本、写契约、循环、自愈触发、回执 | `RowLedger` :724、`WriteContract` :831、`UnifiedAutomationRunner` :907、`execute` :2226、`_execute_locked` :2377、`run_table_loop` :3780 |
| [`automation_safety.py`](../../../jiuwenswarm/genesis_workbench/automation_safety.py) / [`automation_history.py`](../../../jiuwenswarm/genesis_workbench/automation_history.py) | 试跑证据/确认票据/导出脱敏；修订链校验与恢复 | `TrialEvidenceStore` :37、`ConfirmationTokenStore` :196；`resolve_verified_historical_revision` :259 |
| [`heal_protocol.py`](../../../jiuwenswarm/genesis_workbench/heal_protocol.py) / [`recovery_policy.py`](../../../jiuwenswarm/genesis_workbench/recovery_policy.py) | 自愈票据/候选/作用域策略；失败分类、预算、防循环 | `issue_active_heal` :84、`resolve_scoped_healed_strategies` :233；`ActionLoopGuard` :322、`choose_recovery` :414 |
| [`extraction_contract.py`](../../../jiuwenswarm/genesis_workbench/extraction_contract.py) / [`jsonl_integrity.py`](../../../jiuwenswarm/genesis_workbench/jsonl_integrity.py) | 抽取 value/gap 契约、回执校验；严格 JSONL 读写 | `FieldReading` :48、`validate_extract_receipt` :261 |
| [`task_drafts.py`](../../../jiuwenswarm/genesis_workbench/task_drafts.py) / [`automation_dataset.py`](../../../jiuwenswarm/genesis_workbench/automation_dataset.py) | 草稿/示教/修订/head 链；数据集解析与存储 | `save_teaching` :474、`compile_teaching_note` :511、`AutomationDatasetStore` :299 |
| [`observed_recipes.py`](../../../jiuwenswarm/genesis_workbench/observed_recipes.py) / [`recipe_freshness.py`](../../../jiuwenswarm/genesis_workbench/recipe_freshness.py) / [`callable_flows.py`](../../../jiuwenswarm/genesis_workbench/callable_flows.py) | 观测 API 配方、新鲜度、可调用流程与提案 | `ObservedRecipe` :208、`select_live_api_for_recipe` :256、`discover_callable_flows` :127 |
| [`page_observation.py`](../../../jiuwenswarm/genesis_workbench/page_observation.py) / [`source_binding.py`](../../../jiuwenswarm/genesis_workbench/source_binding.py) / [`collection_state.py`](../../../jiuwenswarm/genesis_workbench/collection_state.py) / [`dom_read.py`](../../../jiuwenswarm/genesis_workbench/dom_read.py) / [`dom_resume.py`](../../../jiuwenswarm/genesis_workbench/dom_resume.py) | 页面观测票据、来源绑定、采集状态、DOM 读取计划与断点续采 | `PageReader` :330、`SourceRead` :79、`CollectionState` :150、`DomReadPlan` :75、`DomResume` :118 |
| [`task_planning.py`](../../../jiuwenswarm/genesis_workbench/task_planning.py) / [`task_execution.py`](../../../jiuwenswarm/genesis_workbench/task_execution.py) / [`multi_source.py`](../../../jiuwenswarm/genesis_workbench/multi_source.py) | 规划、选源、执行与采集、多标签协同 | `TaskIntent` :796、`collect_browser_source` :428、`run_multi_source_collection` :848 |
| [`runtime_bridge.py`](../../../jiuwenswarm/genesis_workbench/runtime_bridge.py) / [`workbench_toolset.py`](../../../jiuwenswarm/genesis_workbench/workbench_toolset.py) | 回合编排/Agent 装配/HTTP 路由；工具集 | `workbench_browser` server :1781；task-drafts 路由 :8333-9195；工具注册 :2265-3838 |
| [`jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs`](../../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs) / [`workbench_recording.cjs`](../../../jiuwenswarm/channels/desktop/electron/workbench_recording.cjs) / [`workbench_views.cjs`](../../../jiuwenswarm/channels/desktop/electron/workbench_views.cjs) | 页内扫描/执行/候选观察/遮罩；录制；标签与自动化桥 | `execAutomationStepDom` :487、`observeCandidatesDom` :1526、`collect` :9、`installAutomationGuard` :4106 |
| [`target_mcp_wrapper.cjs`](../../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs) / `workbench_observation.cjs` / `workbench_element_evidence.cjs` / `workbench_targets.cjs` / `workbench_observed_post.cjs` / `workbench_nav/*` | Playwright MCP 目标页签化、策略闸门、自定义工具、观测/证据/导航 | 策略集 :19-105、自定义工具 :1107-1354、`observeElementEvidenceDom` :14 |
| [`jiuwenswarm/genesis_automation/`](../../../jiuwenswarm/genesis_automation/) | `wb-*` 编译器/校验器/运行器/MCP 执行器/提纯器/路由 | `compiler.py:404`、`validator.py:13`、`runner.py:98`、`mcp_executor.py:499`、`router.py:271` |
| [`jiuwenswarm/channels/web/frontend/src/genesis/workbench/`](../../../jiuwenswarm/channels/web/frontend/src/genesis/workbench/) | 工作台 UI、录制/任务维护/批量/常用任务/历史/技能运行 | `TeachingPanel.tsx`、`TaskMaintenance.tsx`、`AutomationBatchModal.tsx`、`ObservedRecipePanel.tsx`、`workbenchApi.ts` |

---

## 11. 维护说明

- 本文是**基线快照**：代码变化导致行号漂移时，优先按上表的符号名搜索定位，并同步更新对应章节。
- 新增/调整自动化执行链、契约字段、存储布局或安全边界时，同步更新本文第 2、3、6、8 节与相关 F/S 文档。
- 本文不替代 [S_01～S_05](../../../.agents/agent-docs/specs/jiuwenswarm/genesis_workbench/) 与设计文档；若出现表述差异，以现行契约、源码与评审结论为准。
