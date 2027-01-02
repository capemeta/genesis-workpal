---
title: Skyvern 调研与 WorkPal 应用助理自动化优化建议
date: 2027-01-01
status: draft
author: caoshouling
author_email: 1046757614@qq.com
---

# Skyvern 调研与 WorkPal 应用助理自动化优化建议

> **调研性质与研究草案，尚未评审、尚未实施。** 本文记录对开源项目 Skyvern 的源码级调研结论，以及与 WorkPal 应用助理现有浏览器自动化 / 轻量 RPA 实现的客观对比和优化建议，供评审与拆分开发任务使用。
>
> **WorkPal 基线**：2027-01-01 工作区，Git HEAD `006b88e89`，包含工作区中正在进行的采集恢复、页面观测与 DOM 断点续采改动（见 [collection-recovery](../../../.agents/agent-docs/features/F_20270101_1036_workbench-collection-recovery.md)、[dom-resume](../../../.agents/agent-docs/features/F_20270101_1108_workbench-dom-resume-acceptance.md) 等 F 记录）。
>
> **参考仓**：`D:/Work/workspace/python/ai-coding-refererce/AI办公参考/浏览器自动化与RPA/skyvern`，Skyvern 基线 `b74c4052f`。Skyvern 核心为 AGPL-3.0，本文仅做只读源码阅读与**行为层借鉴**，不复制代码、不引入其运行时、服务或权限。
>
> **与既有设计的关系**：[可信执行架构优化设计](./应用助理浏览器自动化与可信执行架构优化设计_2026-12-26.md)（A～F 组）与[操作结果核验与局部恢复优化设计](./应用助理操作结果核验与局部恢复优化设计_2026-12-28.md)（G-1～G-5）已经吸收过 Skyvern / Stagehand 的部分判定逻辑（两文 §2.4、§11.3 有清单）。本文补充的是**整体架构与闭环对比**，以及**尚未落入上述设计或尚未排期的建议**；若与既有设计、[S_01～S_05 契约](../../../.agents/agent-docs/specs/jiuwenswarm/genesis_workbench/)或评审结论冲突，以后者为准。

---

## 1. 结论摘要

1. **Skyvern 的架构不值得照搬**：它同时维护 v1 / Task V2 / Task V3 / 脚本缓存多套引擎，核心文件体量在 1.5 万～3 万行量级，强依赖 FastAPI + Postgres + artifact 存储 + 会话池，面向云端多租户浏览器农场；桌面端无法整包复用。
2. **WorkPal 在写入安全、审计、确定性、抽取契约、分页证明链、桌面安全隔离上已强于 Skyvern**，这些是定位决定的优势，不应因调研而改动。
3. **Skyvern 真正的资产是"学习与验证闭环"**：选择器优先 + AI 兜底 → 失败 episode 沉淀 → 离线评审生成版本化补丁 → 回归校验 → 回滚；以及独立验收、读回三态、内容指纹去噪、schema 校验等具体判定片段。
4. **WorkPal 的主要缺口不在浏览器技术，而在三处**：复杂分页形态覆盖不足且与 read 链割裂；失败只当场消费、不沉淀为可演化资产，自愈分档缺失；资产缺少健康度指标与可重放回归基线。
5. 建议按 **P0（分页复用、自愈闭环、数据/步骤可靠性补丁）→ P1（资产台账与探索沉淀通道、回归基线与影子校验、探索侧小步增强）** 推进；**明确不借鉴** Python 代码生成 / ScriptReviewer、36 种 block 的通用 DAG 与 Jinja 表达式、LLM 语义条件进确定性流程、坐标/JS 兜底进写路径、服务端会话池与并行批处理。
6. 以上均为建议，**没有改动当前运行时契约**；涉及额外模型调用、存储位置或权限的能力（尤其是只读步骤 AI 自动重定位）需先评审并默认关闭/受预算约束。

---

## 2. WorkPal 现状基线（实证）

### 2.1 三条并行执行链

| 链 | 职责 | 入口 | 强项 | 短板 |
|---|---|---|---|---|
| ① v2.1 确定性流程解释器 | 0-LLM 解释执行录制/修订的 `purpose:"automation"` 流程 | [`UnifiedAutomationRunner`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L907)、[`ALLOWED_AUTOMATION_OPS`](../../../jiuwenswarm/genesis_workbench/automation_flow.py#L51) | 强证据、强写安全、非图灵完备（12 ops） | 分页形态窄、无 AI 自动自愈、无失败经验沉淀 |
| ② 编译型 `wb-*` 技能 | 录制/对话轨迹编译为技能包并回放 | [`compile_automation_skill`](../../../jiuwenswarm/genesis_automation/compiler.py#L404)、[`create_llm_heal_resolver`](../../../jiuwenswarm/genesis_automation/mcp_executor.py#L499)、[`ALLOWED_STEP_PRIMITIVES`](../../../jiuwenswarm/genesis_automation/validator.py#L13) | 14 原语、跨标签/API、有界 LLM 定位自愈、`transform.py` 权限隔离 | 与链①模型割裂，安全/循环语义不一致 |
| ③ AI 探索（ReAct） | 自主探索、读表/API、常用任务 | [`runtime_bridge.py`](../../../jiuwenswarm/genesis_workbench/runtime_bridge.py)、[`target_mcp_wrapper.cjs`](../../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs#L1168)、[`ObservedRecipe`](../../../jiuwenswarm/genesis_workbench/observed_recipes.py#L208) | 观察票据/身份守卫/抗伪造证据/配方新鲜度 | 探索成功不能自动沉淀为 v2.1 资产 |

确定性执行不经过 Playwright：Electron isolated world 直接操作 DOM（[`execAutomationStepDom`](../../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs#L487)），录制只接受 `isTrusted` 用户事件（[`workbench_recording.cjs`](../../../jiuwenswarm/channels/desktop/electron/workbench_recording.cjs#L9)）。`browser_pool.py` 只服务 AI 探索链的 Playwright MCP 连接。

### 2.2 已做实、应保留的能力

- **写入安全与审计**：`RowLedger` 两阶段 WAL（`dispatching → final`）、未知结果永不自动重派、`WriteContract` 服务端业务回查、HMAC 行键、一次性确认票据、试跑证据门禁（[`RowLedger`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L724)、[`WriteContract`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L831)、[`TrialEvidenceStore`](../../../jiuwenswarm/genesis_workbench/automation_safety.py#L37)、[`ConfirmationTokenStore`](../../../jiuwenswarm/genesis_workbench/automation_safety.py#L196)）。
- **抽取契约**：`FieldReading` 区分真值与缺失原因，精确 key 划分、`correlationId` 防陈旧回执、`required` 缺失即失败（[`FieldReading`](../../../jiuwenswarm/genesis_workbench/extraction_contract.py#L48)、[`validate_extract_receipt`](../../../jiuwenswarm/genesis_workbench/extraction_contract.py#L261)）。
- **三值条件求值**：`true/false/unknown`，`unknown` 走 `mark_uncertain_and_skip` 或 `pause_human`，不冒充 false（[`evaluate_condition`](../../../jiuwenswarm/genesis_workbench/automation_flow.py#L262)）。
- **分页连续性证明链**：页码 +1、行键集合稳定、总量/分页器冲突硬阻断（[`classify_page_transition`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L370)、`_check_pager_conflicts`）。
- **定位与原地自愈**：多策略集合求交、强策略冲突视为歧义；失败仅 `not_found + not_dispatched` 时生成 heal 候选（60 候选上限、最多 8 个给用户、TTL 120s、每 run 3 次），人确认后作用域受限生效并可选回存修订（[`issue_active_heal`](../../../jiuwenswarm/genesis_workbench/heal_protocol.py#L84)、[`resolve_scoped_healed_strategies`](../../../jiuwenswarm/genesis_workbench/heal_protocol.py#L233)）。
- **桌面安全模型**：单一 CDP 所有者、域名白名单、凭据零出站、DOM 二次高危校验、隔离世界执行。
- **配方新鲜度**：SPA hash 路由模板、query 规范摘要、`queryGeneration/documentGeneration`、`verified_empty` 与 `schema_drift` 区分（[`select_live_api_for_recipe`](../../../jiuwenswarm/genesis_workbench/recipe_freshness.py#L256)）。

### 2.3 现状缺口

1. **探索 → 资产断层**：v2.1 流程只能录制/手工修订产生；AI 探索与可验证自动化资产之间没有自动沉淀通道（Chat-to-Skill 走的是另一套 `wb-*` 模型）。
2. **分页形态与采集链割裂**：v2.1 `table.for_each_row` 只支持 `next_button`，要求从第 1 页起、页码 +1（[`run_table_loop`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L3780)）。read 链已有的分页/断点续采能力（`workbench_collect_paginated_table`、`collectObservedPages`、[`dom_resume.py`](../../../jiuwenswarm/genesis_workbench/dom_resume.py)）不能直接复用为流程步骤。
3. **自愈分档与经验沉淀缺失**：v2.1 只有"人确认候选"原地自愈，无 AI 自动重定位；`wb-*` 的 LLM 自愈不作用于 v2.1；失败信息当场消费、不落 episode、不聚合、不产生修订提案。
4. **数据准确性的"契约之后"缺口**：抽取字段是标量字符串，无类型/精度/枚举/唯一键校验；`reconciliation.py` 只在分析与报告链使用，未接入 v2.1 runner；DOM 抽取与实时 API 无交叉核验（`post_assert` 仅限表循环）。
5. **资产健康度与回归基线缺失**：v2.1 草稿、`ObservedRecipe`、`wb-*` 三类资产分散；试跑证据只累计次数，不是可重放回归用例；无统一成功率 / 自愈率 / 最近漂移指标。
6. **录制范围**：仅同标签、轮询 450ms、导航/弹窗/上传/下载记 gap；跨标签录制尚未实现。

---

## 3. Skyvern 调研结果

以下路径相对 Skyvern 仓库根 `skyvern/`，行号基于基线 `b74c4052f`，迁移时按符号检索。

### 3.1 执行引擎与核心循环

- **Task V3（当前主力）**：单会话、工具调用式循环（[`loop.py:5466`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/skyvern/skyvern/forge/taskv3/loop.py#L5466)），模型主动调用 `observe` 拿 `ref=N`，批量执行动作工具，以 `finish` 为唯一终态出口。预算：`DEFAULT_MAX_TURNS=80`、`DEFAULT_MAX_TOOL_CALLS=300`、tokens 1.5M、1800s（[`engine.py:140`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/skyvern/skyvern/forge/taskv3/engine.py#L140)）；带感知停滞与动作循环的 nudge/terminate 阈值。
- **v1 step 引擎**：每步抓页 → 规划一批 JSON actions → 执行 → 并行 `complete_verify` 目标验证与下一步推测性规划；失败按 `max_retries` 重试并分类汇总。
- **多引擎张力**：Task V3 的动作不记录元素/选择器数据，**V3 run 不参与脚本生成**（[`TaskV3RunNotScriptableError`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/skyvern/skyvern/core/script_generations/transform_workflow_run.py#L19)、[`_ran_a_block_on_v3`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/skyvern/skyvern/forge/sdk/workflow/service.py#L11862)），导致新引擎下"首次 AI → 后续脚本复用"收益丢失。

### 3.2 感知与元素定位

- 传统 scraper（[`scrape_web_unsafe`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/skyvern/skyvern/webeye/scraper/scraper.py#L816)）：主 frame + 可见子 iframe 递归拼接，不可读 frame 用占位节点；DOM 侧 `isInteractable` 组合可见性、role、事件绑定、`tabindex`、指针样式等启发式；元素 ID 写入 `unique_id` 属性；提供 economy / lean 两种压缩树；`IncrementalScrapePage`（[`scraper.py:1296`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/skyvern/skyvern/webeye/scraper/scraper.py#L1296)）用 MutationObserver 只重解析变更节点。
- Task V3 不走传统 scraper：`observe`（[`tools.py:17587`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/skyvern/skyvern/forge/taskv3/tools.py#L17587)）输出紧凑 `ref=N` 行，服务端保存 live handle + selector + frame/document 身份；动作前经 `_with_ref_resolution` 校验（[`tools.py:28291`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/skyvern/skyvern/forge/taskv3/tools.py#L28291)），失效返回 `stale_ref` / `ref_not_in_latest`，**绝不把旧 ref 静默解析到相似元素**。`look()` 只截 viewport，服务端在截图上画编号框供 `click(mark=N)`，不在 DOM 注入 overlay。
- 观察结果有元素/字符预算与显式截断提示，超限会告知模型"未列出"而非让模型误以为完整。

### 3.3 动作执行与读写验证

- 点击回退链（[`handle_click_action`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/skyvern/skyvern/webeye/actions/handler.py#L8407)、[`chain_click`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/skyvern/skyvern/webeye/actions/handler.py#L13448)）：href 导航 → Playwright 点击 → label 关联控件回退 → 坐标点击 → JS 点击；**一旦物理点击已派发，后续等待超时也不再走 fallback**，避免重复副作用。
- 输入/选择/勾选均做读回，统一归类为 `OK / DID_NOT_COMMIT / UNVERIFIED`（[`CommitStatus`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/skyvern/skyvern/forge/taskv3/field_commit.py#L23)、[`_classify_commit`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/skyvern/skyvern/forge/taskv3/field_commit.py#L33)）；`compare_text`（[`field_commit.py:184`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/skyvern/skyvern/forge/taskv3/field_commit.py#L184)）处理千分位、空格、全半角、手机号、脱敏值等比较折叠。
- 批次内元素失效：同文档且有稳定锚点时尝试结构重映射；否则中止批次，下一步重新规划。

### 3.4 工作流与 Block 模型

- 36 种 `BlockType`（[`workflows.py:589`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/skyvern/skyvern/schemas/workflows.py#L589)），显式 `next_block_label` 组成 DAG，带孤儿/环/悬空校验与 `finally`。
- 控制流：`ForLoopBlock`（[`block.py:4394`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/skyvern/skyvern/forge/sdk/workflow/models/block.py#L4394)）、`WhileLoopBlock`（[`block.py:5481`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/skyvern/skyvern/forge/sdk/workflow/models/block.py#L5481)）、`ConditionalBlock`（[`block.py:23397`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/skyvern/skyvern/forge/sdk/workflow/models/block.py#L23397)，支持 Jinja 或 **LLM 语义分支**）。上限：总迭代 1000、单迭代 50 步；`continue_on_failure` / `next_loop_on_failure`；每轮保存/恢复 `loop_internal_state`，并在 block/迭代开始前快照下载基线（`capture_block_download_baseline`，[`block.py:636`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/skyvern/skyvern/forge/sdk/workflow/models/block.py#L636)）以避免串文件；部分输出按迭代持久化。
- 参数通过沙箱 Jinja 渲染，支持 `| json` 注入原生类型与缺失变量预检；secret 按是否暴露给 LLM 分路径解析/脱敏。
- 重试：block 级 `max_retries`，workflow 级 `WorkflowRetryPolicy` 按终态/错误码匹配。

### 3.5 脚本生成、缓存与自愈闭环（核心借鉴对象）

1. **生成**：v1 run 的动作历史经 [`generate_workflow_script`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/skyvern/skyvern/services/workflow_script_service.py#L986) / [`generate_workflow_script_python_code`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/skyvern/skyvern/core/script_generations/generate_script.py#L3573) 生成 Python：`@skyvern.cached` 的 block 函数、Pydantic 参数模型；[`_action_to_stmt`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/skyvern/skyvern/core/script_generations/generate_script.py#L974) 把动作映射为 `page.click(selector=..., prompt=..., ai='fallback')`；无稳定选择器时降级为 `ai='proactive'`（每次调模型）。
2. **回放**：选择器优先，失败才调 AI（`skyvern_page.click`，[`skyvern_page.py:441`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/skyvern/skyvern/core/script_generations/skyvern_page.py#L441)；`ai_click`，[`real_skyvern_page_ai.py:273`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/skyvern/skyvern/core/script_generations/real_skyvern_page_ai.py#L273)）。
3. **失败 episode**：[`_record_element_fallback_episode`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/skyvern/skyvern/core/script_generations/real_skyvern_page_ai.py#L1017) 记录失败 selector、意图、元素信息、AI 选中项与候选建议；run 级 `_record_fallback_episode`（[`service.py:11733`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/skyvern/skyvern/forge/sdk/workflow/service.py#L11733)）保存 URL、文本摘要与表单字段快照。
4. **离线评审**：[`review_fallback_episodes`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/skyvern/skyvern/services/script_reviewer.py#L479) 按 block 聚合 episode → triage；[`_review_block`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/skyvern/skyvern/services/script_reviewer.py#L976) 多轮静态/编译/API/参数保留/结构回归/防硬编码/防脆弱选择器校验后发布新版本，旧版可回滚。
5. 运行期还有脚本失败 → `_fallback_to_ai_run` → 只重生成失败 block；`CodeBlock` 自愈后必须通过声明输出 schema 校验。

### 3.6 数据提取与准确性

- `extraction_cache`（[`extraction_cache.py:481`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/skyvern/skyvern/forge/sdk/cache/extraction_cache.py#L481)）对元素树/URL/query/目标/schema 做内容指纹：`_canonical_element_tree`（[`extraction_cache.py:445`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/skyvern/skyvern/forge/sdk/cache/extraction_cache.py#L445)）去 UUID/随机 hex/CSRF/时间戳，`_canonical_url` 排序 query 并脱敏非确定性参数；命中时后台 `extraction_shadow`（[`extraction_shadow.py:253`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/skyvern/skyvern/forge/sdk/cache/extraction_shadow.py#L253)）抽样重调 LLM 比对，监控误命中率；重试第 2 次起强制失效。
- 提取结果按 JSON Schema Draft 2020-12 校验：先 shape 匹配（[`extraction_shape_matches`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/skyvern/skyvern/forge/sdk/api/llm/schema_validator.py#L276)），shape 不匹配时保留原结果而不是填成"权威全空数据"（[`validate_and_fill_extraction_result`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/skyvern/skyvern/forge/sdk/api/llm/schema_validator.py#L292)）。
- 终态验证：finish gate 检查页面稳定双采样、未读页面文本、在途提交、下载落盘等；独立 goal judge **不看 actor 自述的 reason / 输出**（[`goal_check.py`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/skyvern/skyvern/forge/taskv3/goal_check.py#L1)、[`_judge_goal`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/skyvern/skyvern/forge/taskv3/engine.py#L725)）；答案基础审计在可能提交前检查答案是否有页面依据。
- 分页：主要靠 `while_loop` + 提取 `has_next_page` 类型字段；**引擎不强制跨页去重/连续性**，去重与停止规则是技能与提示词约定（`skyvern/cli/skills/skyvern/references/pagination.md`）。

### 3.7 会话、批处理与可观测

- 每个 run 独立 BrowserState；持久化 session 由 DB 管理，profile 快照/work 副本与 session cookie 侧车（`.skyvern_session_cookies.json`）补齐 Chromium 不落盘的 session cookie；本地 Chromium 用 persistent context。
- 实时预览用 CDP `Page.startScreencast` + 有界帧队列（满时丢最旧帧）。
- 批处理为 `WorkflowRunGroup`：按 item 并行、`max_concurrency`、幂等提交、hold/resume/cancel，每个 item 独立 fresh browser。
- artifact 齐全：截图、HAR、视频、DOM、动作记录、error code、retry/fallback 记录。

### 3.8 强项

1. 多层验证与防幻觉（读回三态、stale 失效、finish gate、独立裁判、答案依据审计、schema 强制校验）。
2. "执行 → 脚本 → 失败 episode → 离线评审 → 版本化补丁 → 回滚"的完整学习闭环，且评审有多轮静态校验兜底。
3. 工作流表达力完整（DAG、嵌套循环、条件、失败跳过、重试策略、参数沙箱、部分结果持久化、每迭代下载基线）。
4. 观察上下文工程成熟（紧凑快照、感知压缩淘汰、截图单次出现、截断显式告知）。
5. 提取缓存指纹规范化 + 影子抽样，可迁移到任何"缓存/配方命中"校验。

### 3.9 弱项

1. **复杂度与耦合失控**：`agent.py` 约 1.5 万行、`handler.py` 约 1.84 万行、`block.py` 约 2.5 万行、`taskv3/tools.py` 约 3 万行；多引擎 + 大量实验开关；强依赖 FastAPI、Postgres、redis-like 缓存、artifact 存储、全局 service locator（`browser_session_service.py` 为空文件）。桌面端无法整包复用。
2. **v1 与 V3 路线张力**：V3 run 不可脚本化，削弱了它自己"脚本缓存"的核心卖点；代码生成 + Reviewer 的维护代价很高。
3. **兜底以求"不漏"牺牲确定性**：点击可退到坐标/JS；条件可用 LLM 判语义分支；分页去重靠约定而非引擎强制。
4. **首次运行纯 LLM 驱动**，成本、延迟、供应商稳定性直接决定成功率。
5. **AGPL-3.0**，只能借鉴行为与不变量，不能复制代码。

### 3.10 值得精读的局部源码片段

| 片段 | 位置（Skyvern 仓库根相对） | 价值 | 是否适合 WorkPal |
|---|---|---|---|
| 字段提交三态 + 文本比较折叠 | `skyvern/forge/taskv3/field_commit.py:23, 33, 184` | 读回判定与格式化折叠（千分位/空格/全半角/手机号/脱敏值） | **适合**：统一 click/check/select 读回 |
| 失败 episode 记录 | `skyvern/forge/sdk/workflow/service.py:11733`、`skyvern/core/script_generations/real_skyvern_page_ai.py:1017` | 失败上下文结构化 schema | **适合**：脱敏后落本地，不进页面原文 |
| episode 聚合与修补评审 | `skyvern/services/script_reviewer.py:479, 976` | 按 block 聚合、triage、回归校验后出补丁 | 借**流程思想**，不借"生成代码" |
| 独立验收裁判 | `skyvern/forge/taskv3/goal_check.py:1`、`engine.py:725` | 裁判不看 actor 理由/自述输出 | **适合**：作为探索完成判定原则 |
| 内容指纹噪声规范化 | `skyvern/forge/sdk/cache/extraction_cache.py:223, 445, 481` | 去 UUID/hex/CSRF/时间戳/排序 query | **适合**：页指纹与配方校验 |
| 缓存影子抽样 | `skyvern/forge/sdk/cache/extraction_shadow.py:253` | 采样重算比对，监控误命中 | 适合作为可选"校验配方" |
| 迭代下载基线隔离 | `skyvern/forge/sdk/workflow/models/block.py:636, 3306` 等 | 每 block/迭代快照下载基线并过滤产物 | **适合**：防上一行下载串到下一行 |
| 多页表单字段签名停滞检测 | `skyvern/core/script_generations/skyvern_page.py:2427` | 字段签名不变即"未前进"停止 | **适合**：有界多页表单循环 |
| V3 ref 绑定与显式失效 | `skyvern/forge/taskv3/tools.py:17587, 27959, 28291` | 绝不把旧 ref 静默解析到相似元素 | 原则已对齐，可对照检查语义 |
| 提取 schema 校验 | `skyvern/forge/sdk/api/llm/schema_validator.py:276, 292` | shape 先匹配再校验，不把错误结构填成全空 | **适合**：补 v2.1 抽取后校验 |
| 脚本缓存/自愈全链 | `workflow_script_service.py:986`、`generate_script.py:974`、`script_service.py` | 了解完整闭环成本 | **不建议照搬 codegen** |
| 脚本失败重试禁用 | `skyvern/core/script_generations/transform_workflow_run.py:19`、`service.py:11862` | 证明 codegen 路线的维护张力 | 仅作反面参考 |

---

## 4. 逐项对比：谁更强

| 维度 | WorkPal 现状 | Skyvern | 结论 |
|---|---|---|---|
| 写入安全与审计 | RowLedger WAL、HMAC 行键、未知不重派、业务回查、确认票据、试跑门禁 | finish gate + 读回 + 提交拦截 + 下载去重，无逐行业务账本 | **WorkPal 强**，保留 |
| 流程表达力（循环/条件/重试） | 12 ops，表循环/数据集循环，三值条件，无嵌套/while/通用重试 | DAG、嵌套 for/while、条件、重试策略、失败跳过，完整但偏重 | 形态 Skyvern 全；**只借有限扩展**，不造 DSL |
| 分页正确性 | 页码+行键证明链、连续性/总量硬阻断 | while + LLM 提 `has_next_page`，引擎不强制去重 | **正确性 WorkPal 强，形态 Skyvern 全** → 保留证明链、扩形态、复用 read 链 |
| 数据准确性 | 抽取契约严格、真值/缺失区分；无类型/精度校验、无交叉核验 | schema 校验、缓存规范化、影子抽样、独立裁判 | 契约 WorkPal 强；**借 schema/类型 + 可选影子校验** |
| 自愈/学习闭环 | 人确认原地自愈 + `wb-*` 有界 LLM 自愈，割裂且不沉淀 | episode → 离线 review → 版本化补丁 → 回滚 | **Skyvern 闭环强** → 借闭环思想，落 WorkPal 声明式修订 |
| 观察/定位 | 多策略集合求交、强策略冲突即歧义、观察票据代次、抗伪造 | ref 绑定 + 显式 `stale_ref`、紧凑快照、感知压缩 | 双方都强；WorkPal 反伪造更细，可借"失效显式 + 上下文预算" |
| 安全/桌面适配 | 单一 CDP、域名白名单、凭据零出站、能力分离、本地 profile | 服务端多租户、vault、Cookie 侧车、会话池 | **WorkPal 明显更优**，不引入重量级 |
| 工程负荷 | `runtime_bridge.py` 9570 行、`automation_runner.py` 4445 行、`workbench_toolset.py` 3875 行，也偏重 | 多引擎 + 巨文件 + DB | 双方都需防单体膨胀 |

---

## 5. 优化建议（按功能定位与最佳实践排序）

> 优先级依据"对 Agentic RPA 定位（自主探索 / 稳定执行 / 自主学习 + 政企安全与数据准确）的收益"而非实现复杂度；每条注明与既有 12-26 / 12-28 设计的关系。

### 5.1 P0-1 复杂分页：保留证明链、扩形态并复用现有采集链

- **问题**：v2.1 `table.for_each_row` 仅 `next_button`，且要求从第 1 页起、只认页码 +1；read 链已有的分页/断点续采能力不能用于流程。
- **借鉴**：Skyvern 用 `while_loop + 提取 has_next_page` 支持任意分页形态，但其引擎不强制连续性与去重；只借"形态覆盖"，**不借其判据**。多页表单可借 `fill_multipage_form` 的"字段签名未变化即停"防死循环。
- **建议**：
  1. 扩展 `table.for_each_row.pagination.mode`：新增 `url_page_param`（页码/offset）、`load_more`（追加行），后续 `cursor`、`scroll`。每种形态继续产出页码/游标序列连续、行键集合、总量一致等证明证据，复用 `classify_page_transition` 与 `_check_pager_conflicts`。
  2. 新增流程操作 `data.collect_paged`：直接复用 read 链的 `workbench_collect_paginated_table` / `captureApiDataset` / `dom_resume.py` 的断点续采与证据校验，返回 dataset 供后续导出/填表；支持从断点开始，不必从第 1 页重来。
  3. 有界多页表单循环：字段签名不变即停，纳入 `table`/有界循环语义。
- **折中**：先做 `url_page_param` + `load_more`（覆盖政企系统绝大多数分页），`cursor`/`scroll` 后置。
- **边界**：不引入通用 `while_loop` DSL；不把翻页正确性交给模型判断。
- **验收建议**：URL 参数分页从非首页续采、加载更多与追加行去重、跳页/重复页/总量漂移仍被硬阻断；断点后重放不重复计数。

### 5.2 P0-2 自愈分档 + 失败 episode 沉淀 + 离线补丁提案

与 12-26 F 组、12-28 G-2 同方向；本文补充的是**具体闭环与落点**。原则：借 `_record_fallback_episode` + `review_fallback_episodes` 的闭环思想，落到 WorkPal 已有的修订/依赖分析/试跑/回滚机制上，**不生成代码、不静默改写**。

1. **记录**：`maybe_trigger_heal` 失败时，除现有 heal ticket 外，落一条脱敏 episode：`flow_ref`、`revision`、`target_ref`、策略摘要、步骤意图/标签、路由与 `queryGeneration`、候选摘要、失败码。不存页面原文、不存输入值/凭据。
2. **分档自愈**：
   - 只读步骤：可在显式开启、有界预算下由 AI 在 `observeCandidatesDom` 候选中选一，必须经 `verify_candidate` 复用文档 key 重验且策略集合一致才可用（等价于把 `wb-*` 的 `create_llm_heal_resolver` 能力收口到 v2.1，但仅限只读）。
   - 写入/提交步骤：保持现有人确认，不放宽。遵循 `RecoveryBudget`，`has_pending_unknown_write()` 时仍禁止生成自愈卡。
3. **聚合 → 补丁提案**：同一 `(flow_ref, target_ref)` 在 ≥2 次不同 run 出现同一失败，自动生成 `update_target` 修订预览（附证据与候选来源），走 `validate_automation_document`、`automation_dependencies`、预检与 `sample_trial`；保留历史版本与一键回滚（参考 `apply_skill_locator_patch` / `rollback_skill_locators` 的补丁与回滚语义）。
4. **预算与开关**：AI 自动重定位属于额外模型调用，**默认关闭或需用户显式开启**，遵守 12-28 "不新增持续截图、常驻感知、额外模型调用"的默认约束；上线前需独立评审。
- **验收建议**：同一目标连续两次不同 run 失败生成修订提案且不修改当前草稿；只读步骤自动重定位必须通过二次 verify 才生效；写入路径仍全部走人确认；episode 不含明文值/凭据；回滚可用。

### 5.3 P0-3 数据与步骤可靠性三个补丁

1. **抽取后类型/Schema 校验**：参考 `schema_validator.py` 的"shape 先匹配再校验、错误结构不补全空"，在 `data.extract_fields` 写入记录前做字段类型/精度/枚举/唯一键校验；不合规落 `gap`（沿用 `FieldReading` 语义，不静默转字符串）；金额复用 `reconciliation.convert_amount_exact` 的 Decimal 路径。关键指标可选开"二次核验"（DOM 抽取 vs 已授权 API / 二次扫描行数比对），结论记 `inconclusive` 而非硬失败。
2. **循环迭代下载隔离**：借 `capture_block_download_baseline` 的"每轮重置下载基线"，在 `run_table_loop` / `run_dataset_loop` 每行开始前快照下载基线并绑定新 receipt，防止上一行下载被下一行认领。
3. **读回三态统一到 click/check/select**：对照 `field_commit.py` 的 `OK / DID_NOT_COMMIT / UNVERIFIED` 与 `compare_text` 折叠规则，检查 `fieldProtocol` 是否只覆盖填值；若点击/勾选/下拉缺读回，补"操作后读 checked/selected/pressed/aria-pressed"，未验证记 `UNVERIFIED` 不记成功。
- **验收建议**：类型错误/精度超限落 gap 而非错误数值；跨行下载不串文件；未读回的勾选/下拉不得进入成功终态。

### 5.4 P1-1 统一经验资产台账 + 探索 → v2.1 草稿编译

- **问题**：三类资产（v2.1 草稿、`ObservedRecipe`、`wb-*`）分散；AI 探索成功结果不能沉淀为 v2.1 资产。
- **借鉴**：Skyvern"成功 run → 可复用资产"的编译思想；落点是 WorkPal 声明式 JSON，**不是 Python 代码生成**。
- **建议**：
  1. 建统一资产清单（不合并运行时）：类型、绑定应用、版本、最近运行、成功率、自愈率、最近漂移/最后验证时间、状态（可用/待复核/已停用）。
  2. 新增显式编译路径：从一次成功的 AI 探索 tool trace（观察定位器证据 + 动作原语 + 已授权 API 摘要）生成 **v2.1 草稿提案**（复用 `compile_teaching_note` 的编译与校验管线），只读/填表类先行，写入提交类仍需用户确认；复杂跨标签/API/transform 仍走 `wb-*`。明确两模型边界，共享安全与故障语义。
- **折中**：先做"成功的只读/填表探索 → 草稿提案、预览后用户保存"，不做自动发布。

### 5.5 P1-2 回归基线与配方影子校验

- **借鉴**：Skyvern 的版本生命周期（脚本版本/回滚）、评审回归校验、reliability 指标聚合；`extraction_shadow` 的影子抽样思路。
- **建议**：
  1. 每个已发布修订/配方绑定基线样本（典型输入 + 期望：行数/键集摘要/关键字段摘要/最后成功证据）；更新定义或用户开启的只读巡检时重放比对；试跑证据从"次数"升级为"基线通过记录"（延续 12-28 2A 的 revision 身份绑定）。
  2. 对 `ObservedRecipe` 提供手动/低频"校验配方"：重放只读查询比对总数与键集摘要，发现 `schema_drift` 主动降级待复核，而不是等用户跑出报表才发现。
  3. 补资产级指标：`success_rate`、`heal_rate`、`last_verified`、`drift_count`，支撑"经验沉淀质量"。
- **边界**：不引入后台持续采集/常驻监听，默认仅手动或用户开启的低频只读巡检。

### 5.6 P1-3 探索侧小步增强

- **独立验收**：任何 LLM 辅助的完成判断，judge 输入不含 actor 自述的 reason/输出，只看页面证据与工具轨迹（`verification.py` / `TurnEvidence` 已是证据型，补此约束）。
- **无进展检测**：把稳定页面证据摘要纳入无进展判定（配合 `ActionLoopGuard`），连续 N 步无新证据则要求重规划或停止。
- **页指纹去噪**：借 `_canonical_element_tree` 思路，剥离 UUID/随机 hex/CSRF/时间戳/排序 query，降低翻页稳定采样与配方匹配误判。
- **截图标注**：视觉兜底标注编号时服务端画框生成，不 DOM 注入 overlay（保持既有不注入遮罩原则）。

### 5.7 P2 明确不建议借鉴

| 项 | 原因 | 替代 |
|---|---|---|
| Python 代码生成 + 3 千行 ScriptReviewer 体系 | 攻击面与维护代价高；Skyvern V3 自身已不支持脚本化 | 声明式 v2.1 JSON + 无特权 `transform.py` |
| 36 种 block 的通用 DAG + 沙箱 Jinja 表达式 | 等于重造 RPA DSL，违背 12-07 "非图灵完备"决策 | 现 12 ops 定向扩展（P0-1） |
| LLM 语义分支条件 / LLM 裁判作为确定性流程成功判据 | 与"数据准确、可审计"冲突 | 规则化三值条件；模型只用于探索/助手层 |
| 坐标点击 / JS eval 自动兜底进入写路径 | 写路径需 DOM 二次校验 + 审批，不能"宁可不漏" | 仅可借 label→label[for]→label 子控件的无损 DOM 关联回退 |
| 服务端会话池 / vault / Cookie 侧车 / S3 artifacts / 并行 WorkflowRunGroup | 桌面端已有本地 profile 与单会话行账本；并行写有副作用冲突风险 | 保持单会话顺序 + 行账本 |
| Task V3 式纯工具循环替换现有 ReAct | 现有 ReAct + MCP + 证据工具已成型，12-26 已决定保留 | 只优化观察格式/预算 |

---

## 6. 落地顺序与与既有设计的衔接

### 6.1 如果只做三件事

1. **P0-1 分页**：`url_page_param` / `load_more` + `data.collect_paged` 复用现有采集与断点续采。
2. **P0-2 自愈闭环**：失败 episode 落盘 → 只读步骤有界 AI 重定位（需二次 verify）→ 聚合生成修订提案；写路径保持人确认。
3. **P1-1 / P1-2 资产台账与回归基线**：统一三类资产健康度，试跑证据升级为基线通过记录，配方支持影子校验。

### 6.2 与现有工作包的对应关系（避免重复设计与冲突）

| 本文建议 | 关联既有工作包 | 说明 |
|---|---|---|
| P0-1 分页形态 + 采集复用 | 12-26 C 组（分页连续性与中断恢复）、[RPA 能力升级方案](./应用助理自动化流程与RPA能力升级方案_2026-12-22.md) | 形态扩展与复用采集器为新增；连续性/恢复证明仍以现行设计为准 |
| P0-2 自愈分档 + episode + 补丁提案 | 12-26 F 组（经验复用）、12-28 G-2（局部恢复与目标有效性） | 与 F 组方向一致；补充 episode schema、聚合阈值、修订提案与回滚落点 |
| P0-3 类型校验 / 下载隔离 / 读回三态 | 12-28 G-1（操作结果与进展判断）、G-2、3A 回执 | 作为 G 组的实现细节与验收补充 |
| P1-1 资产台账 + 探索沉淀 | 12-26 F 组、12-07 技能编排设计 | 新增统一清单与编译通道；不合并运行时 |
| P1-2 回归基线 / 影子校验 | 12-28 2A（运行版本与试跑证据）、G-4（新鲜度） | 试跑证据从计数升级为基线记录 |
| P1-3 探索侧增强 | 12-26 D/E 组、12-28 全链路 | 小步、默认不改权限与模型预算 |

### 6.3 不可突破的边界

- 遵守 12-07 五条不变量（宿主隔离、凭据零出站、读写分治、浏览器特权与数据脚本分离、单一 CDP 所有者）。
- 遵守 12-28 约束：不新增持续截图、常驻感知、额外模型调用、全局拦截或新权限；本文涉及 AI 自动重定位与影子校验的部分需单独评审并默认关闭/受预算约束。
- 任何建议实施前必须先读目标文件、核对当前行号与契约，不得直接照搬 Skyvern 行号、常量或测试夹具；测试使用临时工作区与合成数据，不操作真实业务系统。

---

## 7. 调研边界与待核实事项

1. 本文为**源码走读结论**，未在真实政企业务站点实测，也未改动任何运行时契约；所有行号基于 2027-01-01 工作区与 Skyvern `b74c4052f`，后续按符号检索。
2. Skyvern 核心文件体量大（`handler.py`、`block.py`、`taskv3/tools.py`、`agent.py` 等），本文只列与 WorkPal 定位相关的要点与片段，未穷举全部策略与实验开关。
3. 需评审决定的事项：
   - 只读步骤 AI 自动重定位是否开启、开关与预算口径；
   - 分页扩展的最小形态集合（先 `url_page_param` + `load_more` 是否足够）；
   - episode 存储位置、保留周期与脱敏字段清单；
   - 统一资产台账与基线样本的落点（`profile/` 或 `workbench_skills/`）及与 `genesis_skills` 准入的关系；
   - `data.collect_paged` 与既有 read 链工具卡/Tool 声明的兼容方式（含旧端降级）。
4. 本文部分建议（尤其 P0-2 的 AI 分档自愈、P1-1 的探索编译）可能改变权限/模型调用/存储约定，须先完成设计评审与契约同步，不在本文内视为已批准或已实施。

---

## 8. 参考资料

- 参考仓：`D:/Work/workspace/python/ai-coding-refererce/AI办公参考/浏览器自动化与RPA/skyvern`（`b74c4052f`，AGPL-3.0，仅行为借鉴）。
- WorkPal 现行设计：[可信执行架构优化设计](./应用助理浏览器自动化与可信执行架构优化设计_2026-12-26.md)、[操作结果核验与局部恢复优化设计](./应用助理操作结果核验与局部恢复优化设计_2026-12-28.md)、[自动化流程与 RPA 能力升级方案](./应用助理自动化流程与RPA能力升级方案_2026-12-22.md)、[通用 AI 自动化引擎与技能编排设计](../WorkPal通用AI自动化引擎与技能编排产品及架构设计方案_2026-12-07.md)。
- WorkPal 契约：`.agents/agent-docs/specs/jiuwenswarm/genesis_workbench/S_01_read_only_execution.md`～`S_05_write_effect_recovery.md`。
- WorkPal 近期实现记录：`.agents/agent-docs/features/F_20270101_*.md`（页面观测、来源绑定、采集恢复、DOM 断点续采）。
