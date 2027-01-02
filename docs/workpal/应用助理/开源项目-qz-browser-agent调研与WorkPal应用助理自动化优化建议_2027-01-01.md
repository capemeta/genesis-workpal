---
title: qz-browser-agent 调研与 WorkPal 应用助理自动化优化建议
date: 2027-01-01
status: draft
author: caoshouling
author_email: 1046757614@qq.com
---

# qz-browser-agent 调研与 WorkPal 应用助理自动化优化建议

> **调研性质与研究草案，尚未评审、尚未实施。** 本文记录对开源项目 **qz-browser-agent（轻舟，alibaba/qz-browser-agent）** 的源码级调研结论，以及与 WorkPal 应用助理现有浏览器自动化 / 轻量 RPA 实现的客观对比和优化建议，供评审与拆分开发任务使用。
>
> **WorkPal 基线**：2027-01-01 工作区，Git HEAD `006b88e89`；现状口径以 [WorkPal 应用助理浏览器自动化与轻量 RPA 设计实现现状](./WorkPal应用助理浏览器自动化与轻量RPA设计实现现状_2027-01-01.md) 为准。
>
> **参考仓**：`D:/Work/workspace/python/ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent`，基线提交 `b5d613efd8c2e149925086164fc40f7006121e2b`（2026-12-17）。项目为 **Apache-2.0** 许可；本文仅做只读源码阅读与**行为/机制层借鉴**，不复制代码、不引入其运行时、扩展或 CDP 架构。
>
> **与既有设计的关系**：本文与 [Skyvern 调研与优化建议](./开源项目-Skyvern调研与WorkPal应用助理自动化优化建议_2027-01-01.md) 同日完成，二者互补而不重复——Skyvern 调研侧重「学习闭环 / 引擎对照 / 分页形态 / 回归基线」，本文侧重「**等待与页面同步、输出契约、资产知识化与证据等级、观察/定位与安全边界的具体机制形状**」。若与 [S_01～S_05 契约](../../../.agents/agent-docs/specs/jiuwenswarm/genesis_workbench/)、12-26 / 12-28 设计文档或既有评审结论冲突，以后者为准。

---

## 1. 结论摘要

1. **qz 的形态与 WorkPal 不同，但目标问题高度重叠**：qz 是运行在用户 Chrome 里的 MV3 扩展型 Browser Agent（Background 管状态、Side Panel 管展示、Content 读/操作 DOM、CDP 调试器做输入与网络观测、可选 MCP/CLI 桥接），核心卖点是「自主探索 + 跑通后一句话存成站点 Skill 复用 + 多任务并行 + 本地优先」。WorkPal 是桌面端 Electron 宿主 + Python 后端的**确定性流程 + 编译技能 + AI 探索**混合体系，两者不在一个复杂度层级，**不应照搬 qz 架构**。
2. **WorkPal 在写入安全、确定性、审计、抽取契约、分页证明链、桌面隔离上明显强于 qz**，这些是定位决定的优势，不应因调研而改动（逐项见 §4）。
3. **qz 真正值得借鉴的是四个「小而硬」的机制**：
   - **可验证的等待与页面同步**：先武装观测再触发动作的 `runWaitWithTrigger`、等待工具族、`network_watch/recent/body/wait_for_response/wait_for_network_idle`、导航观察 `navigated: true|false|unknown`；而 WorkPal 当前 `browser.wait_for(until=network_idle)` 直接返回 `wait_network_idle_unverifiable`，是「流程稳定」上最直接的一块短板。
   - **输出契约即校验**：Skill 工具在清单里声明 JSON Schema `outputSchema` + `examples`，写入时校验 schema 与样例、运行时校验真实返回值（`SKILL_OUTPUT_INVALID`，`executed:true, automaticReplay:false`），不做类型修复/默认填充；参数越界返回结构化 `ARGUMENT`，合法空结果是成功业务值（`emptyReason`）。
   - **经验资产的结构化知识与证据门禁**：Skill 正文把 `## Site Memory`（站点事实/坑/下一次验证命令）与 `## Verification`（草稿验证 vs runtime 验证）作为规范章节；生成方法论有证据分级（`observed_*` / `inferred` / `runtime_pass`…）、Definition of Done 与最终状态枚举（`complete / draft_verified / runtime_pending / partial_written / autofix_blocked`）、11 类失败归因与 Autofix。WorkPal 的三类资产（v2.1 草稿、`ObservedRecipe`、`wb-*`）缺这类**随资产走、按需读取、可校验的沉淀段与统一证据词汇**。
   - **观察与定位的边界语义**：AX 快照按视口带裁剪并**显式告知省略数量**（`viewportOmitted.above/below/unmeasured`、fold 标记、`omitted` 计数、guaranteed actions 保留祖先）；`text` 查询只保留**最内匹配节点**、匹配按 tier 排序；元素 UID 失效显式化且「绝不把旧句柄静默解析到相似元素」。
4. **qz 有若干优秀但不适合本轮引入的机制**：通用工具并行调度器（数据流图 + 10 in-flight + per-tab lane）、以任意 JS 脚本 + SDK 作为 Skill 工具表达层、Skill 的 ZIP/Git 分发、扩展/MV3/CDP 形态本身。理由与折中见 §5.7 与 §6。
5. **最终建议按 P0 → P1 → P2 推进**：P0 只做两件——**可验证等待/网络观测（宿主 `webRequest` 通道，不新增 CDP、不新增模型调用）** 与 **输出契约校验（与 Skyvern P0-3 合并）**；P1 做**资产知识化 + 证据等级/状态门禁**与**定位/观察小补丁**；其余列为 P2 或明确不做。所有建议不改变现行 v2.1 安全不变量（0-LLM、未知不重派、写路径人确认）。

---

## 2. WorkPal 现状基线（对照视角）

现状详见 [现状文档](./WorkPal应用助理浏览器自动化与轻量RPA设计实现现状_2027-01-01.md)，此处只保留与 qz 对照相关的强项与缺口。

### 2.1 三条并行执行链

| 链 | 职责 | 入口 | 对 qz 的对照意义 |
|---|---|---|---|
| ① v2.1 确定性流程 | 0-LLM 解释录制/修订的声明式流程（12 ops） | [`UnifiedAutomationRunner`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L907)、[`ALLOWED_AUTOMATION_OPS`](../../../jiuwenswarm/genesis_workbench/automation_flow.py#L51) | qz 没有等价物；这是 WorkPal 的核心差异优势 |
| ② 编译型 `wb-*` 技能 | 技能包（`SKILL.md` + 14 原语 + `transform.py`）回放 | [`compile_automation_skill`](../../../jiuwenswarm/genesis_automation/compiler.py#L404)、[`create_llm_heal_resolver`](../../../jiuwenswarm/genesis_automation/mcp_executor.py#L499) | 与 qz 的「Skill 包 + 工具清单」形态最接近，可对照其清单/契约/渐进披露 |
| ③ AI 探索（ReAct） | DeepAgent + `workbench_browser` MCP + 自定义观察/采集工具 | [`runtime_bridge.py`](../../../jiuwenswarm/genesis_workbench/runtime_bridge.py)、[`target_mcp_wrapper.cjs`](../../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs#L1107) | qz 的强项区：等待原语、网络证据通道、上下文明示截断、站点 Skill 作者方法论 |

### 2.2 已做实、应保留的能力

- **写入安全与审计**：`RowLedger` 两阶段 WAL、未知永不自动重派、`WriteContract` 业务回查、一次性确认票据、试跑证据门禁、HMAC 行键（[`RowLedger`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L724)、[`WriteContract`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L831)、[`automation_safety.py`](../../../jiuwenswarm/genesis_workbench/automation_safety.py#L37)）。
- **抽取契约**：`FieldReading` 真值/gap 判别、key 精确划分、`correlationId`、`required_aliases` 缺失即失败（[`extraction_contract.py`](../../../jiuwenswarm/genesis_workbench/extraction_contract.py#L48)）。
- **三值条件与分页证明链**：`flow.if` Kleene 三值；页码 +1 / 行键集合稳定 / 冲突硬阻断（[`evaluate_condition`](../../../jiuwenswarm/genesis_workbench/automation_flow.py#L262)、[`classify_page_transition`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L370)）。
- **定位与原地自愈**：多策略集合求交、强策略冲突视为歧义、人确认作用域自愈（[`heal_protocol.py`](../../../jiuwenswarm/genesis_workbench/heal_protocol.py#L84)）。
- **桌面安全隔离**：单一 CDP 所有者、白名单业务页签、凭据零出站、隔离世界执行、`transform.py` 独立无特权子进程。
- **配方新鲜度**：SPA hash 路由模板、query 规范摘要、`schema_drift` 与 `verified_empty` 区分（[`recipe_freshness.py`](../../../jiuwenswarm/genesis_workbench/recipe_freshness.py#L256)）。

### 2.3 与 qz 调研直接相关的现状缺口

1. **等待能力弱且 `network_idle` 不可验证**：`browser.wait_for(until=network_idle)` 在 runner 与 DOM 执行层都直接返回失败（`wait_network_idle_unverifiable` / `WAIT_NETWORK_IDLE_UNVERIFIABLE`，[`automation_runner.py:1487`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L1487)、[`automation_runner.py:3389`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L3389)、[`workbench_automation_dom.cjs:803`](../../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs#L803)）；没有 `wait_for_url` / `wait_for_response` / 「先武装观测再点击」的触发式等待；表循环页切换依赖「点击后轮询重扫 + 页码/行键稳定」而不是先确认数据已回来的同步信号。
2. **抽取/输出无类型与契约校验**：抽取结果是标量字符串，无字段类型/精度/枚举/唯一键校验（现状文档 §9.4）；`wb-*` 的 14 原语与 `ObservedRecipe` 也没有声明式输出契约。
3. **经验资产无结构化知识与统一证据/状态词汇**：三类资产分散；`ObservedRecipe` 有字段但无「站点记忆/验证记录」约定；试跑证据是次数而非可重放记录；没有 `draft_verified` vs `runtime_pass` 这类证据门禁与终态枚举（现状文档 §9.6）。
4. **观察输出截断不显式 / 文本匹配可能命中祖先容器**（需核实现状）：`observeCandidatesDom` 限 60 候选、`workbench_page_profile` 等输出未约定「省略了多少」；`TargetLocator.text` 是否会把父容器聚合文本算作命中需核实。
5. **无域级节流**：批量循环/多源采集/批量写在冲突敏感的业务系统上没有「同域最小操作间隔」的可选节流。

---

## 3. qz-browser-agent 调研结果

以下路径相对 qz 仓库根 `qz-browser-agent/`，行号基于基线 `b5d613ef`，迁移时按符号检索。架构总览另见其 [`docs/architecture.md`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/docs/architecture.md)。

### 3.1 产品定位与运行形态

- **形态**：Manifest V3 Chrome 扩展（Edge 同源；Firefox 仅开发期临时加载）。Background 拥有任务状态与持久化、Side Panel 只管展示、Content Script 在隔离世界读写 DOM；大消息走带分块的 `Port` 传输协议；可选本地 `MCP bridge` / CLI（`qz`）把扩展能力暴露给外部 Agent（[`src/background/service-worker.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/service-worker.ts)、[`services/mcp-bridge`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/services/mcp-bridge)）。
- **浏览器控制**：通过 `chrome.debugger`（CDP）做键鼠输入、文本输入、网络捕获、AX 树、截图与隔离上下文；CDP 连接有操作租约、空闲 2 秒 detach、按 `uniqueContextId` 选择隔离上下文以避免跨进程导航后的 numeric id 复用（[`src/background/tools/cdp-runtime.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/tools/cdp-runtime.ts)、[`src/background/tools/element-runtime.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/tools/element-runtime.ts)）。
- **会话与任务模型**：`Session` 拥有 run 队列、写租约、epoch、wait、checkpoint（显示态 H/C 分离、1 秒合并保存、崩溃只恢复显示不续跑模型/工具调用）；Agent 每轮可返回多个 `tool_calls`，由工具调度器按数据流依赖并行执行（[`src/background/session/supervisor.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/session/supervisor.ts)、[`src/background/tools/tool-scheduler.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/tools/tool-scheduler.ts)）。
- **Skill / 自动化 / 数据**：嵌入式内置 Skill（`skill-workbench`、`site-skill-author`）+ 用户 Skill（正文 + 资源 + `plugin.json` 工具清单）；`Automation` 以「定时创建新 Session 跑自然语言指令」方式执行；`data_store` 提供带 `revision` 乐观锁的表存储与 UI 网格（[`src/capabilities/skills/workbench.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/capabilities/skills/workbench.ts)、[`src/background/automation/runtime.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/automation/runtime.ts)、[`src/capabilities/data/tools.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/capabilities/data/tools.ts)）。

### 3.2 经验沉淀：Skill 包、三作用域与渐进披露（核心借鉴对象之一）

- **Skill 记录** = 名称/描述/正文 `content` + `resources[]`（`plugin.json`、`scripts/*.js`、文档等）；正文是给模型读的 SOP 与站点记忆，资源里的 `plugin.json` 声明可注册工具（[`src/shared/skills/skill-manifest.ts:66`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/shared/skills/skill-manifest.ts#L66)）。
- **三作用域**（[`skill-utils.ts:21-23`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/shared/skills/skill-utils.ts#L21)）：
  - `resident`：正文全文常驻系统提示词；
  - `global`：只给「名称 + 描述」摘要，需要时用 `load_skill` 全文加载；
  - `site`：按 `domains / urlPatterns / excludePatterns` 在页面上下文匹配后激活（[`skillMatchesContext` 在 `skill-manifest.ts:217`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/shared/skills/skill-manifest.ts#L217)）。
- **渐进披露**：系统提示仅格式化摘要（[`buildSkillPromptSection` 在 `runtime.ts:1254`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/skills/runtime.ts#L1254)）；工具 schema 只有激活后才进入 `getActiveSkillToolSchemasSync`（[`skill-tool-runtime.ts:152`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/skills/skill-tool-runtime.ts#L152)）；大资源用 `load_skill_resource(start,maxChars)` 分段读；工具名规范为 `<manifest_id>__<tool_name>`（[`normalizeSkillToolName` 在 `skill-manifest.ts:204`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/shared/skills/skill-manifest.ts#L204)）。
- **工具声明**：`tools[]` 含 `name/title/description/script/runtime(script|page|inner|host|mcp)/parameters/outputSchema/renderers`；`selection` 渲染器可在工具返回候选集（≤50）时弹出用户选择卡片，**模型只拿到被选中的行**（[`selectSkillResults` 在 `skill-selection.ts:16`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/skills/skill-selection.ts#L16)）。
- **写入治理**：内置 Skill 只读；保存/导入/删除用「期望快照 CAS」防覆盖（[`createSkillWorkspaceService` 在 `skill-workspace.ts:21`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/skills/skill-workspace.ts#L21)）；`SKILL.md` 与资源可导出/导入 ZIP（[`skill-package.ts:46,67`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/shared/skills/skill-package.ts#L46)），并支持从代码托管页导入/发布到 Git（[`page-skill-importer.ts:36`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/skills/page-skill-importer.ts#L36)）。
- **WorkPal 对照**：WorkPal 的 `wb-*` 已有 `SKILL.md` + `meta/manifest.json` + 14 原语 + 补丁/回滚；`ObservedRecipe` 有丰富字段与新鲜度判定；**缺的是**「摘要入提示词、正文/资源按需加载」的披露策略，以及把站点事实/验证记录写入资产正文或元数据并被校验的机制（见 §5.3）。

### 3.3 站点 Skill 生成方法论：证据门禁、验证闭环与终态枚举（核心借鉴对象之二）

[`site-author-zh-CN.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/capabilities/skills/prompts/site-author-zh-CN.ts) 是一份内置于扩展的「站点能力生成器」提示词（561 行），它把「探索陌生站点 → 生成可复用资产」组织成带硬门禁的流程，值得提取的是**结构化原则**，不是整套提示词：

- **四条不可跳过的门禁**（:10）：表单门禁（共同设计信息必须齐全）、**证据门禁**（`run_script`、文档推断、URL 规律只能写 `draft/inferred/deferred`；只有真实注册后的 `<manifest_id>__<tool_name>` runtime 工具调用成功才能写 `pass`）、注册门禁（写入后必须 `load_skill` 并确认工具可见）、作用域门禁（关联域/文档域不纳入核心 `domains`）。
- **侦察与分类**（:62）：Pattern A（SPA/JSON XHR）、B（SSR/inline state）、C（JSONP/script src）、D（Token/CSRF/Bearer）、E（流式/WebSocket/SSE）；`watchNetwork:true` 在导航前启动网络监听以抓首屏请求；执行域验证（页面 `location.origin` vs API origin vs 计划 `urlPatterns`）。
- **Strategy note**（:134）：`Strategy: PUBLIC_API | COOKIE_API | PAGE_FETCH | DOM_STATE | UI_SELECTOR | INTERCEPT`、`Contract: stable | visible-ui | internal-unstable`、证据与回放结果——写代码前先定型数据路径与稳定性判断。
- **证据等级**（:112 等）：`observed_api / observed_state / observed_dom / observed_doc / inferred / needs_verification / blocked / runtime_pass`；只有 `observed_*` 能进核心波次，`inferred/needs_verification` 只能进下一波或先补最小验证。
- **Site Memory 规范**（:175）：`domains/urlPatterns` 激活结果、已验证 endpoint/字段/单位/认证来源（只记字段名不记值）、分页/limit/空态/登录态/风控分支、已知坑、下一次验证命令；**明确禁止** cookie/token/个人隐私/完整 HTML/大响应体。
- **验证循环与两级证据**（:220）：`run_script` 只能记为 `run_script-draft`；只有写入/更新后 `load_skill` 并真实调用 runtime 工具通过，才能记 `plugin-tool pass`。每个工具至少两个 smoke：合法最小 case + 边界 case（越界必须返回结构化 `ARGUMENT`，不得 silent clamp）。
- **Autofix 归因**（:252）：11 类失败码 `REGISTRY / NAVIGATION / AUTH / ARGUMENT / EMPTY_RESULT / SHAPE_MISMATCH / FIELD_DECODE / SELECTOR_CHANGED / NETWORK_CONTRACT / RENDERER_CONTRACT / TIMEOUT`，每类给最小修复；连续两轮失败输出 `autofix_blocked`。
- **Definition of Done 与最终报告门**（:277 / :291）：单一定论枚举——`complete / draft_verified / runtime_pending / tool_registry_refresh_bug / partial_written / autofix_blocked`，禁止把「草稿验证通过」说成「全部完成」。

### 3.4 工具契约与数据准确性

- **输出契约声明与写时校验**（[`skill-output-contract.ts:24`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/shared/skills/skill-output-contract.ts#L24)）：`outputSchema` 为 JSON Schema draft-07（受控子集校验，含引用闭合检查），`examples` 里的每个样例都必须通过 schema 校验后才能让 Skill 工具可调用。
- **运行时校验、不修复**（[`skill-output-contract.ts:64`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/shared/skills/skill-output-contract.ts#L64)、[`runtime.ts:823-836`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/tools/runtime.ts#L823)）：对最终业务值（含人工选择后的结果）校验；违规返回 `SKILL_OUTPUT_INVALID` 并带 `{ executed: true, automaticReplay: false }`——不强制转换、不填默认、不重放副作用；「`ok` / `result` 等脚本字段永远不决定执行状态」（[`script-receipt.ts:19`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/shared/contracts/script-receipt.ts#L19)）。
- **错误 vs 空结果语义**（site-author §3.6.3）：正常空结果是成功业务值 `{rows: [], emptyReason: "..."}` 并在 schema 中声明；参数非法/认证失败/解析失败抛结构化错误，不伪造占位行。参数越界必须 `ARGUMENT`，不 silent clamp。
- **数据落库**：`data_store` 以表/行存储，提供 `create_table / insert / upsert / update / delete / schema / add_column...`，写入带 `revision` 乐观锁；`dedupField` 支持按字段去重（[`src/capabilities/data/tools.ts:34`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/capabilities/data/tools.ts#L34)）。
- **WorkPal 对照**：WorkPal 的 `extraction_contract.py` 在「真值/gap 区分、required、correlationId、严格 JSONL」上比 qz 更严谨；qz 的增量价值是**声明位置 + 两个校验时机（写入时校验样例、运行时校验返回值）+ 不修复/不 clamp/空值成功**的具体形状（见 §5.2）。

### 3.5 页面感知、元素句柄与定位语义

- **AX 快照的上下文预算**（[`accessibility/tools.ts:69`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/capabilities/accessibility/tools.ts#L69)、[`:837`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/capabilities/accessibility/tools.ts#L837)）：
  - `scope: "viewport"` 用垂直带（positive Y overlap）过滤；`scope: "full"` 给整页子树；
  - 越出视口但有结构意义的节点（heading/landmark/list/长链接，≤1800 字符预算）保留位置并用 `↑/↓` fold 标记折叠计数；
  - 输出 `viewportOmitted: { above, below, unmeasured }` 与每节点 `omitted` 计数，明确告知「省略了多少」；BFS 预算默认 120 可选节点（最大 300）+ 必保留的动作锚点及其祖先；深度默认 16；
  - 几何用 `DOMSnapshot.captureSnapshot` 批量取，缺失回落 box model；读失败不静默丢内容（`unmeasured` 单独报告）。
- **元素句柄 UID 与显式失效**（[`element-runtime.ts:204-234`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/tools/element-runtime.ts#L204)、[`:586-609`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/tools/element-runtime.ts#L586)、[`:985-996`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/tools/element-runtime.ts#L985)）：`uid:<snapshotId>.<seq>` 绑定 `backendNodeId + frameId + loaderId/documentId + sessionId`；注册表按文档/会话作用域；失效返回 `STALE_ELEMENT_UID`（区分 `node_unavailable` / `locator_match_changed`）与 `STALE_ELEMENT_UID_PAGE_CHANGED`、`ELEMENT_UID_TAB_MISMATCH`；**旧句柄绝不静默解析到相似元素**。
- **定位器查询**（[`contracts/element-locator.ts:7`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/shared/contracts/element-locator.ts#L7)、[`content/element-locator.ts:62-160`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/content/element-locator.ts#L62)）：`{target(css:/uid:), role, name, text, exact, within, nth, includeHidden}`；匹配按 tier 排序（整值命中 < 前缀 < 子串，同 tier 按树序，[`orderElementMatches` :62`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/content/element-locator.ts#L62)）；**纯文本查询只保留最内匹配节点**，排除祖先聚合文本命中（[`matchElementQuery` :77`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/content/element-locator.ts#L77)）；`within` 限定容器（`uid:`/`css:`，歧义即报错）；多匹配无 `nth` 即报歧义；`includeHidden` 默认 false。
- **WorkPal 对照**：WorkPal 的多策略求交 + 强策略冲突即歧义 + 抗伪造证据（`forgedRef`、`hitTest`、`occlusion`）更严格；可借的是「显式截断告知」「文本取最内节点」两点，且需先核实 WorkPal 现状是否已等效。

### 3.6 动作执行、等待与网络观测（核心借鉴对象之三）

- **执行证据三态**（[`tool-operation.ts:14,47`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/tools/tool-operation.ts#L14)）：`not_started → unconfirmed(dispatch) → completed(confirm)`；任何超时/取消/嵌套错误都携带 `{ status, executed, mayHaveTakenEffect, automaticReplay: false }`；子动作事实不被父级覆盖；超时错误带 `timeoutMs` 并说明「未开始 / 未确认 / 已完成但后续等待超时」。
- **不重放与受限重试**（[`act_on_element` `page/tools.ts:453` 起](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/capabilities/page/tools.ts#L453)）：动作先等待就绪/可见/不被遮挡（不派发输入）；已派发输入后不再重试或回退；仅当「尚未派发」且是 locator 动态查询的 `STALE_ELEMENT_UID(node_unavailable)` 时才重新定位；显式 UID 不重试。
- **触发式等待**（[`runWaitWithTrigger` 在 `wait-observation.ts:14`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/tools/wait-observation.ts#L14)）：**先武装观测，再执行触发动作**，二者共享同一 deadline 与取消信号；触发动作失败即失败；动作成功但未确认则保持 `unconfirmed`；等待结束统一关闭并释放观测。`expect: "navigation" | "popup"` 即这种模式的产品化（[`qz-script-sdk.ts:56` 起](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/shared/qz-script-sdk.ts#L56)）。
- **等待工具族**（[`wait/tools.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/capabilities/wait/tools.ts)）：`wait_for_load`(:404)、`wait_for_navigation`(:417)、`wait_for_url`(:458)、`wait_for_function`(:478)、`wait_for_element`(:497，支持 state/count 与 locator 语义)、`wait_for_user`/`ask_user`(:220/:300)、`wait`/`wait_until`(:575/:595)；所有等待都在调用期限内轮询并响应取消。
- **导航观察三态**（[`page/tools.ts` 的 `observeElementNavigation`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/capabilities/page/tools.ts#L166) 与 [`docs/architecture.md`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/docs/architecture.md)）：点击/提交前记录导航基线，180ms 内观察导航迹象，最多等待 10s；用 documentId 变化识别同 URL 重载；稳定后返回 `navigated: true|false|unknown`（下载、204、取消导航为 false；证据模糊为 unknown），观察从不重放输入。
- **网络观测与等待**（[`diagnostics/tools.ts:565,599,647,679,749`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/capabilities/diagnostics/tools.ts#L565)）：`network_watch`（调用后开启/重置监听，跨脚本保持，`enabled:false` 停止并允许释放调试连接）、`network_recent`（请求摘要倒序）、`network_body`（按 requestId 读响应体，连接释放后不可读）、`wait_for_response({urlPattern,status,includeBody})`、`wait_for_network_idle`；`open_tab/navigate` 支持 `watchNetwork:true` 在**导航前**开监听以捕首屏/重定向请求。
- **WorkPal 对照与本土化落点**：WorkPal v2.1 不使用 CDP，且 `browser.wait_for` 没有触发式等待与网络条件；Electron 宿主可用 `session.webRequest`（`onBeforeRequest/onCompleted/onErrorOccurred`）维护 per-WebContents 的在途请求计数与最近完成响应摘要，**不新增 CDP 连接、不破坏单一 CDP 所有者**（见 §5.1）。

### 3.7 脚本编排、并行调度与自动化调度

- **脚本与沙箱**（[`run_script` `script/tools.ts:227`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/capabilities/script/tools.ts#L227)、[`qz-script-sdk.ts:56`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/shared/qz-script-sdk.ts#L56)、[`runner-sandbox.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/runner-sandbox.ts)）：脚本跑在离屏文档的 inner Worker，只有 Worker API；页面操作通过宿主代理调用工具（保留 Session 权限、调度、取消、期限）；父调用取消会级联到子孙调用（含未 await 的子调用），不影响已成功的兄弟调用；对 Playwright 风格误用有 hint 映射；返回统一 `{ok, result, trace}`。`runtime:"script"` 的 Skill 工具走同一执行器并继承 120s 超时。
- **工具并行调度**（[`tool-scheduler.ts:3,76`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/tools/tool-scheduler.ts#L3)）：一轮模型响应的多个工具调用形成数据流图；总并发上限 10（`MAX_IN_FLIGHT`）；每个 tab 一条串行 lane，不同 tab 可并行；`behavior` 声明可并行角色（`parallelTab / parallelRead / passiveWait / orchestration / barrier`，读/动作可声明 `uidTargets`）；`tab-batch` 规划 creator 先于 consumer，新建 tab 先拿「临时许可」，提交时才发布所有权，未提交的失败/取消会被关闭（[`tab-batch.ts:13`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/tools/tab-batch.ts#L13)）。
- **会话 tab 所有权**（[`session/tabs.ts:67`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/session/tabs.ts#L67)）：Session 拥有 `ownedTabIds`；`list_tabs` 默认列出 owned + unclaimed 并标 `ownership`，只读不 claim；首次变更或显式 `owned` 才 claim；别的 Session 拥有的 tab 只读、仅在 `scope:"all"` 可见。
- **自动化调度**（[`automation/runtime.ts:54`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/automation/runtime.ts#L54)、[`automation-store.ts:32,135`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/shared/automation-store.ts#L32)）：Chrome alarms 每分钟 tick；调度定义含 `schedule(once/hourly/daily/weekly)`、`missedPolicy(run_once/latest_only/skip)`、`notifyPolicy(failure/always/silent)`；同一时刻只允许一个 automation 在跑（`hasActiveRun` :426）；run 记录 `triggerType(schedule/catchup/manual)、plannedAt、startedAt、endedAt、delayed、delayReason`；运行结果通过与 Session 状态对账（`settleRunFromSession` :328）并可从 transcript 推断失败；单次任务执行完自动 disable。
- **WorkPal 对照**：WorkPal 有 `RunStateStore`、租约与更严格的运行门禁，但没有「missed 策略/单实例守卫/触发类型与延迟原因」这类调度侧字段；qz 的「自动化 = 定时启动 Agent」与 WorkPal 的「cron 调确定流程/技能」是不同产品语义，只借记录与对账字段（见 §5.6）。

### 3.8 权限、安全与审计

- **私有 effect 票据**（[`effects.ts:11,25`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/tools/effects.ts#L11)）：`ToolEffect` 存在 `WeakMap` 中由宿主签发、按调用消费，结果里的序列化字段无法伪造 effect。
- **域名级导航节流**（[`security-guardrails-runtime.ts:42`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/security-guardrails-runtime.ts#L42)）：按 host 的 `minOpenIntervalMs` + 20% 抖动，同 host 请求排队、跨 Session 独立队列，可中止。
- **Skill 权限与网络白名单**（[`skill-network.ts:400,409`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/skills/skill-network.ts#L400)）：manifest 的 `network.allowedOrigins` 支持声明常量或引用设置字段（引用需字段类型为 `url`）；执行前按 origin/method 校验。**密钥只在执行边界注入**：`getExecutionConfig(includeSecrets)` 仅对 `script/inner/host` 运行时开启，页面运行时拿不到（[`skill-settings.ts:182`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/skills/skill-settings.ts#L182)）。
- **Guardrails**：[`src/shared/security-guardrails.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/shared/security-guardrails.ts) 定义 URL 拦截、导航/抓取/脚本/Skill/MCP 守卫；`script-policy.ts` 与 `run-script-bridge.ts` 校验页面/内部脚本访问。
- **WorkPal 对照**：WorkPal 的单一 CDP 所有者、域名白名单、凭据零出站、`egress_policy`、`transform.py` 无特权子进程在隔离强度上更强；qz 的「域名节流」与「manifest 声明式网络白名单 + 设置引用」可作为补强参考（见 §5.5）。

### 3.9 强项总结

1. **资产作者体验与证据门禁**：从侦察、共同设计、Strategy note、写入、真实验证、Autofix 到终态枚举，把「不要把没验证过的东西说成通过」落成了协议，而不是靠提示词自觉。
2. **输出契约贯穿声明/样例/运行时**：契约是资产的一部分；写时校验 schema 和 examples，运行时校验真实返回值且不修复、不重放。
3. **等待与同步原语完整**：arm-then-act、共享 deadline、动作三态证据、导航 `navigated` 三态、网络 watch/recent/body/wait_for_response/idle，并明确「首屏请求必须在导航前开启监听」。
4. **上下文预算有边界且显式**：AX 快照视口带 + fold 标记 + omitted 计数 + 必保留动作锚点；截断从不静默。
5. **句柄与定位语义严谨**：UID 绑定文档/帧/加载器身份、失效分类明确、旧句柄不静默重绑；文本查询取最内节点；匹配分级排序。
6. **权限声明与注入边界清晰**：Skill 网络白名单 + 设置引用；密钥只在执行边界注入；私有 effect 票据防结果伪造。
7. **并行调度设计优雅**（但对 WorkPal 不是当前必需）：每 tab 串行 lane + 全局并发预算 + 数据流依赖构图 + 临时 tab 许可。

### 3.10 弱项总结

1. **无确定性流程引擎**：没有声明式流程解释器、修订链、依赖分析、三值条件；可复用的「Skill」本质是「SOP 文本 + 任意 JS 脚本 + 模型判断」，每次自动化都启动 LLM Agent Session，确定性与可审计性弱于 WorkPal v2.1。
2. **无写入安全账本与业务回查**：只有动作读回提示（`confirmationRequired`）与确认类交互，没有逐行两阶段账本、幂等键、未知结果人工核对、确认票据绑定定义摘要/试跑证据；批量写失败恢复靠模型与对话。
3. **无强抽取契约**：核心读取工具返回文本/HTML/截图，`FieldReading` 式的真值/gap 语义、`required` 缺失即失败、防陈旧回执等都没有；`outputSchema` 只约束 Skill 工具的输出。
4. **无分页连续性证明**：翻页正确性主要靠 Skill 提示词约定；引擎不强制跨页去重、页码连续、总量一致。
5. **扩展/MV3 形态限制**：Service Worker 会被回收，长任务依赖 lease/alarm/offscreen 保活；`chrome.debugger` 有调试条与权限模型；多应用桌面标签管理、业务页签租约、隔离世界执行等不如 Electron 宿主可控。
6. **历史包袱与多模型并存**：Skill 运行时并存 `script/page/inner/host/mcp` 多套语义；提示词资产很长（site-author 561 行 + skill-workbench），维护成本不低；Firefox 仍有差异。
7. **无可重放回归基线与漂移指标**：没有资产级成功率/自愈率/最近漂移台账（Site Memory 是文档约定，不是可校验的基线样本）。

### 3.11 值得精读的局部源码片段

| 片段 | 位置（qz 仓库根相对） | 价值 | 是否适合 WorkPal |
|---|---|---|---|
| 触发式等待 `runWaitWithTrigger` | [`src/background/tools/wait-observation.ts:14`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/tools/wait-observation.ts#L14) | 先武装再触发、共享 deadline/取消、动作未确认保持 unconfirmed | **适合**：v2.1 等待/表循环同步语义参照 |
| 等待工具族 | [`src/capabilities/wait/tools.ts:404-497`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/capabilities/wait/tools.ts#L404) | load/navigation/url/function/element(state,count) | **适合**：补 v2.1 wait 条件与探索链工具 |
| 网络观测工具族 | [`src/capabilities/diagnostics/tools.ts:565-749`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/capabilities/diagnostics/tools.ts#L565) | watch/recent/body/wait_for_response/network_idle；预导航 `watchNetwork` | **适合**：Electron 宿主 `webRequest` 实现，不引入 CDP |
| 动作三态证据 `createToolOperation` | [`src/background/tools/tool-operation.ts:14,47`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/tools/tool-operation.ts#L14) | 超时/取消/嵌套错误保留执行事实；`automaticReplay:false` | **适合**：对照核对 WorkPal 错误载荷是否等效 |
| `act_on_element` 就绪/不重放/导航观察 | [`src/capabilities/page/tools.ts:453`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/capabilities/page/tools.ts#L453)、`:166` | 未派发才可重定位；`navigated` 三态；观察不重放输入 | **适合**：动作回执补 `navigated` 三态 |
| 输出契约校验 | [`src/shared/skills/skill-output-contract.ts:24,64`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/shared/skills/skill-output-contract.ts#L24)、[`src/background/tools/runtime.ts:823`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/tools/runtime.ts#L823) | examples 写时校验、运行时校验不修复、`SKILL_OUTPUT_INVALID` | **适合**：抽出通用校验器用于 v2.1/`wb-*`/配方输出 |
| 站点 Skill 方法与门禁 | [`src/capabilities/skills/prompts/site-author-zh-CN.ts:10,175,220,277,291`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/capabilities/skills/prompts/site-author-zh-CN.ts#L10) | 证据等级、Site Memory/Verification 写法、Autofix 分类、DoD 与终态枚举 | **借语义不搬提示词**：转成 WorkPal 的结构化字段/校验与状态词表 |
| 三作用域与渐进披露 | [`src/shared/skills/skill-utils.ts:21`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/shared/skills/skill-utils.ts#L21)、[`src/shared/skills/skill-manifest.ts:217`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/shared/skills/skill-manifest.ts#L217)、[`src/background/skills/runtime.ts:1254`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/skills/runtime.ts#L1254) | 摘要入提示词、全文/资源按需加载、按 URL 激活 | **部分适合**：借「按需披露」原则，作用域沿用 WorkPal 现有 app/namespace 体系 |
| AX 快照视口裁剪与显式省略 | [`src/capabilities/accessibility/tools.ts:69,837`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/capabilities/accessibility/tools.ts#L69)、[`viewport.ts:44`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/capabilities/accessibility/viewport.ts#L44) | fold 标记、`viewportOmitted`、`omitted` 计数、动作锚点保留祖先 | **适合**：观察/候选输出统一显式截断告知 |
| 元素定位匹配与最内节点 | [`src/content/element-locator.ts:62,77,114`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/content/element-locator.ts#L62) | tier 排序、文本查询取最内节点、within/nth 显式化 | **核实后补**：重点核对 `text` 策略祖先命中 |
| UID 失效语义 | [`src/background/tools/element-runtime.ts:224,586,985`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/tools/element-runtime.ts#L224) | `STALE_ELEMENT_UID` 分类、旧句柄不静默重绑 | 已对齐（对照验证即可） |
| 私有 effect 票据 | [`src/background/tools/effects.ts:11`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/tools/effects.ts#L11) | 结果字段不能伪造授权 effect | **适合**：对照 WorkPal 是否已有等效私有票据 |
| 域名导航节流 | [`src/background/security-guardrails-runtime.ts:42`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/security-guardrails-runtime.ts#L42) | 同 host 最小间隔 + 抖动 + 队列 + 可取消 | **适合（可选默认关）**：批量循环节流 |
| 脚本沙箱 + SDK + 取消级联 | [`src/shared/qz-script-sdk.ts:56`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/shared/qz-script-sdk.ts#L56)、[`src/background/tools/wait-observation.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/tools/wait-observation.ts) | 工具代理、receipt、父子取消 | **不建议本轮引入**（WorkPal 已有 `transform.py` + 14 原语） |
| 并行工具调度器 | [`src/background/tools/tool-scheduler.ts:3,76`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/tools/tool-scheduler.ts#L3) | 数据流图 + per-tab lane + 并发预算 | **机制优秀但不适合当前**（见 §6） |
| 自动化 missed 策略与对账 | [`src/shared/automation-store.ts:32`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/shared/automation-store.ts#L32)、[`src/background/automation/runtime.ts:328,361,426`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/automation/runtime.ts#L328) | missedPolicy、单实例、run 字段、transcript 推断失败 | **P2 可选**：看 WorkPal cron 现状 |

---

## 4. 逐项对比：谁更强

| 维度 | WorkPal 现状 | qz-browser-agent | 结论 |
|---|---|---|---|
| 确定性执行 | v2.1 声明式 12 ops、0-LLM 解释器、指纹/lock、修订链与依赖分析 | 无流程引擎；Skill = SOP + JS 脚本 + 模型判断；Automation = 定时起 Agent Session | **WorkPal 强得多**，保留 |
| 写入安全与审计 | RowLedger WAL、WriteContract 业务回查、确认票据、试跑门禁、HMAC 行键、未知不重派 | 动作读回提示 + 等待用户确认；无账本/回查/票据/幂等 | **WorkPal 强**，保留 |
| 抽取契约 | `FieldReading` value/gap、required、correlationId、严格 JSONL、公式注入防护 | `outputSchema` 只约束 Skill 工具输出；核心读取无 gap/required 语义 | 契约语义 WorkPal 强；**输出声明与校验形状 qz 值得借** |
| 条件/循环/分页正确性 | 三值条件、`flow.if`、表/数据集循环、页码+行键证明链、冲突硬阻断 | 条件/分页在脚本与提示词；引擎不强制连续性 | **正确性 WorkPal 强** |
| 等待与页面同步 | 仅元素状态等待；`network_idle` 直接判不可验证；无触发式等待/响应等待 | 触发式等待、wait 族、网络 watch/recent/body/wait_for_response/idle、导航三态 | **qz 明显强** → 本土化借鉴（P0） |
| 输出契约与校验 | 有 gap/required；无类型/精度/枚举/唯一键；无运行时输出契约 | 写时校验 schema+examples；运行时校验不修复不重放；ARGUMENT 不 clamp；空值成功语义 | **qz 强** → 合并 Skyvern P0-3 |
| 观察/上下文预算 | 观察票据、证据核验、抗伪造、60 候选上限；截断未显式告知（待核） | 视口带裁剪、fold 标记、omitted 计数、必保留动作锚点 | qz 在「显式告知」上强，补小改（P1） |
| 定位语义 | 多策略求交 + 强策略冲突即歧义 + 抗伪造；文本祖先命中待核 | 语义查询 + tier 排序 + 文本取最内节点 + within/nth 显式 | WorkPal 更强；借最内节点规则（核实后 P1） |
| 元素句柄失效 | observation bindingId/seq/queryGeneration/documentGeneration | UID 绑定文档/帧身份 + `STALE_ELEMENT_UID` 分类 + 不静默重绑 | 双方都强，对齐即可 |
| 经验资产沉淀 | 三类资产、版本链、配方新鲜度；无统一知识段/证据等级/状态枚举 | 站点 Skill 的 Site Memory / Verification、证据等级、DoD 终态、Autofix 分类 | WorkPal 资产机制更强，**qz 的沉淀语义与门禁值得借**（P1） |
| 上下文披露 | `callable_flows` / 配方按需；无「摘要常驻、正文按需」的作用域披露 | resident/global/site 三作用域 + 摘要入提示词 + 资源分段加载 | 借原则，不搬作用域（P1） |
| 调度与并行 | 租约 + 单会话顺序；多源采集顺序执行 | 每 tab 串行 lane + 全局 10 并发 + 数据流依赖图 + 临时 tab 许可 | **机制优秀**但非当前必需，不建议现在引入 |
| 自动化调度 | 复用主 Agent cron；`RunStateStore` 严格 | alarms 每分钟 + missedPolicy + 单实例 + run 字段 + 对账 | 字段可借鉴（P2） |
| 安全隔离 | Electron 隔离世界、单一 CDP、域名白名单、外发分区、无特权 `transform.py` | MV3 扩展 + `chrome.debugger` + manifest 白名单 + 域名节流 + 边界注入密钥 | **WorkPal 隔离更强**；借域名节流（可选） |
| 数据存储 | 不可变数据集 + SQL 查询 + 双源对账 + 精确金额 | `data_store` 表行 + revision 乐观锁 + upsert/dedupField | 各有所长；WorkPal 分析链更强，无需改存储 |
| 资产分发 | 有发布分享设计产品线（原型/设计文档），无 ZIP/Git 技能包 | ZIP 导入导出、Git 源绑定/发布、内置只读、provenance | 不重复引入，沿用 WorkPal 自有发布设计 |

---

## 5. 优化建议（初稿，按功能定位与最佳实践排序）

> 优先级依据「对 Agentic RPA 定位（自主探索 / 稳定执行 / 自主学习 + 政企数据准确与审计）的真实收益」，而非实现复杂度；每条标注与 12-26 / 12-28 / Skyvern 调研的关系。

### 5.1 P0-1 可验证的等待与页面同步（解决 `network_idle` 不可验证与页切换竞态）

- **问题**：WorkPal 把异步数据刷新后的等待交给「点击后轮询重扫 + 页码/行键稳定」，而唯一能表达网络静默的 `until=network_idle` 直接被判 `wait_network_idle_unverifiable`（[`automation_runner.py:1487`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L1487)、[`automation_runner.py:3389`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L3389)、[`workbench_automation_dom.cjs:803`](../../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs#L803)）。对 SPA / AJAX 表格 / 分页游标类政企业务系统，这是「步骤可靠、流程稳定」最直接的竞态来源。
- **借鉴 qz**：
  1. **arm-then-act**（`runWaitWithTrigger`）：先武装等待，再触发动作，共享 deadline 与取消；动作失败不等待，动作未确认不判成功（[`wait-observation.ts:14`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/tools/wait-observation.ts#L14)）。
  2. **等待条件族**：元素状态/数量、URL、页面函数、响应（urlPattern/method/status）、网络静默（[`wait/tools.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/capabilities/wait/tools.ts)、[`diagnostics/tools.ts:679,749`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/capabilities/diagnostics/tools.ts#L679)）。
  3. **导航观察三态**：动作后返回 `navigated: true|false|unknown`，区分「没跳页 / 同 URL 重载 / 证据不足」，观察不重放输入（[`page/tools.ts:166`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/capabilities/page/tools.ts#L166)）。
  4. **预导航网络监听**：抓首屏/重定向请求必须在导航前开启，否则关键请求已结束（site-author :71）。
- **WorkPal 落点（不破坏「单一 CDP 所有者」）**：
  1. **宿主网络观测通道**：在 Electron 主进程对业务 `WebContentsView` 的 session 挂 `webRequest.onBeforeRequest / onCompleted / onErrorOccurred`，维护 per-tab/per-frame 的在途计数与最近完成请求环（`requestId / method / url / status / resourceType / ts`，不落 body），暴露 `GET /automation/network-state` 与内部等待接口给 runner。**不是 CDP**，不改变 `target_mcp_wrapper.cjs` 的单一 CDP 所有者；不新增页面注入脚本。
  2. **v2.1 `browser.wait_for` 扩展**：
     - `until: "network_idle"`：条件为「在途请求为 0 持续 `quiet_ms`（默认 300–500ms）」，支持 `ignore_url_globs`（排除心跳/埋点）；超时返回现有 `WAIT_TIMEOUT` 语义与观测证据（在途请求摘要），不再直接 `unverifiable`。
     - `until: "response"`：`match: {method?, url_glob?, status_in?}`，等待匹配响应完成（可带 `after_dispatch` 关联，即先点 next 再等对应列表请求）；证据记录命中的 requestId/status/url。
     - `until: "dom_stable"`：MutationObserver 静默窗口（针对无网络请求的纯前端渲染）。
     - 所有等待仍是**只读叶子**，不进入 `strict_readonly` 之外的 admission 变化；等待失败不推进业务成功判定。
  3. **表循环同步升级**：`run_table_loop` 翻页改为「先武装等待（response 或 network_idle 或 dom_stable）→ 派发 next 点击 → 等待结束再 `scan-table`」，保留 `classify_page_transition` 与 `_check_pager_conflicts` 证明链不变；行键/页码冲突仍硬阻断。等待证据写入 step receipt（`waited_for / observed / outcome / quiet_ms`）。
  4. **动作回执补 `navigated` 三态**：`execAutomationStepDom` 在 click/select/navigate 前后记录 `documentId` 与定位状态，返回 `navigated ∈ {true, false, unknown}`（下载/204/取消为 false），仅作证据，不触发自动重放。
  5. **探索链**：为 `workbench_browser` 增加/放开显式等待与网络观测工具（`workbench_wait_for` / `workbench_network_recent` / `workbench_wait_response`），替代被 `guided_auto` 屏蔽的 Playwright `browser_network_requests`；策略仍受现有工具白名单约束。
- **验收建议**：① SPA 表格翻页在慢响应下不再出现「扫描旧页」；② `network_idle` 在有长轮询/心跳的页面用 `ignore_url_globs` 或 `until=response` 可稳定；③ 无在途请求页面等待立即满足但证据标 `already_idle`；④ 超时不判成功、不重放点击；⑤ 不新增 CDP 连接、不新增模型调用；⑥ dry_run/sample_trial/execute 三模式等待行为一致。
- **边界**：network_idle 只用于**同步**，不替代业务回查 `WriteContract` 与写后读回；不把网络证据当业务成功判据。

### 5.2 P0-2 输出契约与数据准确性（与 Skyvern P0-3 合并）

- **问题**：抽取字段是标量字符串，无类型/精度/枚举/唯一键；`wb-*` 原语与配方输出无声明式契约；数据「看起来对」但类型/金额精度/重复键可能错。
- **借鉴 qz**：
  - 契约随资产声明（`outputSchema` + `examples`），写时校验 schema 与样例、运行时校验真实值且**不强制转换/不填默认/不修复**，违规返回 `SKILL_OUTPUT_INVALID` 并标 `executed:true, automaticReplay:false`（[`skill-output-contract.ts:24,64`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/shared/skills/skill-output-contract.ts#L24)、[`runtime.ts:823`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/tools/runtime.ts#L823)）。
  - 合法空结果是成功值 + `emptyReason`；参数越界是结构化 `ARGUMENT`，不 silent clamp（[`site-author-zh-CN.ts` §3.6.3](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/capabilities/skills/prompts/site-author-zh-CN.ts#L205)）。
- **WorkPal 落点**：
  1. 新增一个共享、纯函数校验器 `validate_output_contract(value, contract) -> issues[]`（受控 JSON Schema 子集：`type/integer/number(scale)/string/enum/format(uri|date)/nullable/required/unique`），**先用于显式声明处**：
     - `data.extract_fields` 步骤可选 `output_contract`（字段级类型/精度/枚举/可空）；写入 `extracted.jsonl` 前校验，不符合的字段落 **gap**（延续 `FieldReading` 判别联合，新增 `type_mismatch / precision_invalid / enum_invalid / unique_conflict` 等 reason，不静默转字符串/默认值）；
     - `table.for_each_row` / `dataset.for_each` 可选行级键唯一声明（与行键冲突检测互补）；
     - `wb-*` 的 `meta/manifest.json` 可选 `output_schema` + `examples`，编译时校验 schema 与样例，回放结束时按契约校验（`SKILL_OUTPUT_INVALID` 语义，不覆盖原执行事实）；
     - `ObservedRecipe` 的 `field_labels` 旁可选输出字段类型/单位声明，供配方命中后的数据集发布校验。
  2. 金额/数量复用 `reconciliation.convert_amount_exact` 的 Decimal 路径；校验失败**不改数据**，只标 gap 并参与 `required_aliases` / 行状态判定；「空结果」与「参数/解析错误」严格区分（沿用 `verified_empty` 与 gap 语义）。
  3. 输入边界：给流程 `inputs` / `DatasetBindingSpec` 已有校验补类型与上限的显式错误（越界返回 4xx 结构化码，不 clamp）。
- **验收建议**：① 类型/精度/枚举不合规落 gap 而非脏值；② required 字段缺失或契约违规时该行失败且不写账本终态；③ 空结果成功且带空原因；④ 契约校验失败不触发自动重试/自愈；⑤ 未声明契约的存量草稿行为 100% 不变（向后兼容）。
- **边界**：不把校验做成「自动修复」；不要求所有字段声明类型（可选启用）；与 Skyvern 调研 P0-3 合并排期，避免两套校验器。

### 5.3 P1-1 资产知识化：Site Memory / Verification、证据等级与状态门禁（与 Skyvern P1-1/P1-2 合并）

- **问题**：三类资产分散，`ObservedRecipe` 有字段与新鲜度但无「站点记忆/验证记录」；试跑证据只是次数；没有统一证据水平与「完成状态」词汇；失败只当场消费。
- **借鉴 qz（借语义与字段形状，不搬提示词）**：
  - 资产正文/元数据内的 `Site Memory`（已验证路由/端点/字段/单位/限制/坑/下一验证命令；禁凭据、完整 HTML、大响应）与 `Verification`（按日期记录 target/args/expected/actual/证据引用/修复）。见 [`site-author-zh-CN.ts:175-203`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/capabilities/skills/prompts/site-author-zh-CN.ts#L175)。
  - 证据等级：`observed_* / inferred / needs_verification / blocked / runtime_pass`，草稿验证不算 pass。
  - 终态枚举：`complete / draft_verified / runtime_pending / partial_written / autofix_blocked`（:291），与 Definition of Done（:277）配套。
  - Autofix 11 类失败归因（:252）。
- **WorkPal 落点**：
  1. **资产内结构化段（schema 校验）**：为 v2.1 `catalog`、`ObservedRecipe`、`wb-*` `meta/manifest.json` 增加可选 `site_memory`（`route_template / verified_endpoints[] / fields{name,unit,type} / limits[] / pitfalls[] / next_verification`）与 `verification`（最近 N 条：`date / run_id / revision / target / args_digest / outcome / evidence_ref`）。由编译/修订/试跑管线自动写入，带长度上限、字段白名单与脱敏校验（禁止凭据/大文本/页面原文）；AI 复用资产时按需读取，**不注入全局提示词**。
  2. **证据等级与状态词表（只增字段，不上新状态机）**：资产级 `verification_status ∈ {draft, draft_verified, trial_passed, runtime_passed, runtime_pending, autofix_blocked, partial_written}` 与 `evidence_level` 枚举，供台账/UI/列表过滤使用；`TrialEvidenceStore` 从「次数」升级为「带 `revision` + `inputs_digest` + 样本摘要的通过记录」（与 12-28 2A、Skyvern P1-2 对齐）。
  3. **失败归因映射**：把 `classify_failure_evidence` 的现有分类补齐/映射到 qz 的 11 类（特别是 `NAVIGATION / ARGUMENT / EMPTY_RESULT / SHAPE_MISMATCH / FIELD_DECODE / NETWORK_CONTRACT / TIMEOUT` 这些当前偏少的类），用于 heal 候选生成、修订建议与 UI 展示；不改变现有错误码协议，只作为归因标签。
  4. **渐进披露规则**：`callable_flows` / 配方 / `wb-*` 的提示词注入只放「名称 + 一句话 + 适用范围 + 工具名」，完整 SOP/站点记忆/验证记录通过已有工具按需加载；以降低常驻上下文与误用率。
- **验收建议**：① 资产编译/修订时对 `site_memory`/`verification` 做 schema 与脱敏校验；② 资产列表能显示验证状态与最近验证时间；③ 试跑记录可关联 revision 与输入摘要；④ 失败归因标签可用于 heal/修订建议；⑤ 提示词中不再常驻完整资产正文。
- **边界**：`site_memory` 由确定性证据生成/校正，模型只可提议不得绕过校验写入「已验证」；不记录 cookie/token/完整 HTML/大响应；不新增第四个资产类型。

### 5.4 P1-2 观察与定位的小幅补强

- **显式截断告知**（借 [`buildAccessibilitySnapshot`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/capabilities/accessibility/tools.ts#L69) 与 `viewport.ts:44`）：
  - 为 `workbench_page_profile` / `frame_snapshot` / `observeCandidatesDom` / `read_visible_table` 的输出统一加 `truncated: { reason, omittedCount, scope }`（候选数超限、行数超限、深度超限都要显式），并保留「关键动作候选必在其祖先之下」的完整性；模型看到省略计数后更不倾向编造/误判完整。
- **`text` 查询最内节点**（借 [`matchElementQuery` :77`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/content/element-locator.ts#L77)）：
  - **先核实** WorkPal 的 `validate_strategy` / `element_evidence` 执行 `text(exact|contains, tag)` 时是否可能命中祖先容器聚合文本（整表/整行含关键字）。若存在，改为「无 tag 或聚合文本命中时优先最内匹配节点/排除包含匹配子节点的祖先」；若已等效，补一条回归测试即可。
- **对照（不新增改动）**：`STALE_ELEMENT_UID` 不静默重绑与 WorkPal 的 observation 代次票据语义一致，建议补一份跨契约对照测试（Playwright 快照 ref vs WorkPal bindingId/documentGeneration）防止回归。

### 5.5 P2-1 域级节流与 per-skill 权限对照

- **域级节流（可选、默认关闭）**：借 [`createSiteOpenRateLimitScheduler`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/security-guardrails-runtime.ts#L42) 的「同 host 最小操作间隔 + 抖动 + 队列 + 可取消」，在 `browser_pool` 与表循环/数据集循环的导航/点击前提供按域节流配置（`min_action_interval_ms`，默认 0，由应用/站点配置或用户开启）。对政企业务系统的会话互踢、风控、限频是稳定性与合规双重收益；不进入确定性不变式（节流只影响节奏，不改变结果语义）。
- **per-skill 权限对照**：核对 `wb-*` 的 `meta/manifest.json` 是否显式声明工具/网络域名权限并在执行边界校验（对照 [`skill-network.ts:400`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/skills/skill-network.ts#L400) 与 [`skill-settings.ts:182`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/skills/skill-settings.ts#L182) 的「密钥仅执行边界注入」）；若已有 `execution_contract.permitted_tools` 与 `egress_policy` 覆盖则只需补文档与测试。

### 5.6 P2-2 自动化调度的运行记录与 missed 策略

- 若 WorkPal 的 `runtime/cron` 调 `run_workbench_automation_skill` / `workbench_invoke_saved_flow` 缺少调度侧语义，可借 qz 的字段：`missed_policy(run_once | latest_only | skip)`、同一资产单实例运行守卫、run 记录补充 `trigger_type(schedule/catchup/manual) / planned_at / delayed / delay_reason`、失败结果通过 Session/运行状态对账（[`automation-store.ts:32`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/shared/automation-store.ts#L32)、[`automation/runtime.ts:328,361,426`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/automation/runtime.ts#L328)）。仅补字段与守卫，不引入 qz「定时起 LLM Session」的自动化语义。

### 5.7 明确不建议借鉴

| 项 | 原因 | 替代/取舍 |
|---|---|---|
| 扩展/MV3 + `chrome.debugger` 架构 | WorkPal 已有更可控的 Electron 宿主、隔离世界、单一 CDP 所有者与多应用页签；扩展形态有 SW 回收与调试权限限制 | 保持 Electron；只借等待/网络观测语义并用宿主 `webRequest` 实现 |
| 用任意 JS 脚本 + 工具 SDK 作为流程表达/沉淀层 | 与「0-LLM 确定性、声明式修订、依赖分析、写安全」冲突；审计与回归难度高 | 坚持 v2.1 声明式 JSON + `wb-*` 受控 14 原语 + 无特权 `transform.py` |
| 工具并行调度器（数据流图 + per-tab lane + 10 并发 + 临时 tab 许可） | 设计优雅但改动面大，政企多系统下并发易引发会话/风控/登录态冲突；现有顺序多源采集已可用 | 暂不做；若未来有性能需求，只对明确只读、不同 tab 的观察做受限并发 |
| 三作用域 + URL 自动激活整套搬入 | WorkPal 已有 app/namespace/应用绑定/`ai_callable`/配方新鲜度体系，另起一套会造成双轨 | 只借「摘要入提示词、正文/资源按需加载」的披露原则，作用域沿用现有体系 |
| 整套 site-author / skill-workbench 提示词 | 561 行 + 多门禁属提示词工程，WorkPal 已有编译/校验/契约管线 | 把其证据等级、Site Memory/Verification、DoD/终态、Autofix 分类落成数据结构与校验器 |
| Skill ZIP/Git 分发与 provenance | WorkPal 已有独立发布分享设计产品线 | 沿用 WorkPal 自有分发治理，不引入第二套 |
| `data_store` 替代 WorkPal 数据集 | WorkPal 数据集不可变、SQL 查询、双源对账、精确金额更强 | 保持现有存储，只借 `revision` 乐观锁思想（如草稿/配方编辑已有 CAS） |
| 选择式渲染器（selection renderer）整套 | WorkPal 已有 heal 候选确认、人工接管、澄清机制；额外用户选择与「能自动就自动」偏好冲突 | 仅评估用于「多候选记录归属」等确需人选的场景 |
| qz 的自动化 = 定时启动 Agent Session | 与 WorkPal「稳定执行」定位相反，确定性差 | 保持 cron 调确定流程/技能，只借调度记录字段 |

---

## 6. 反思一轮

按要求对 §5 的每条建议做一次「是否真的适合 WorkPal、是否优雅最佳实践、是否真有提升」的复核，并据此修正。

### 6.1 逐项复核结论

| 建议 | 是否契合定位 | 是否最佳实践 | 是否真有提升 | 复核结论与修正 |
|---|---|---|---|---|
| 5.1 可验证等待与页面同步 | **高**：用户明确说"复杂分页有问题、流程稳定、步骤可靠"；同步是 SPA/政企系统的第一竞态源 | **是**：arm-then-act、共享 deadline/取消、不重放动作、三态导航观察都是被验证的正确模式 | **高**：直接消除「点完就扫旧页」与 `network_idle` 不可验证 | **保留 P0，范围收紧为三步**：宿主 `webRequest` 观测通道 → `wait_for(network_idle|response|dom_stable)` + 动作 `navigated` 三态 → 表循环改「先武装再点击」。**不引入 CDP、不新增模型调用、不改动 admission**。必须支持 `ignore_url_globs`/`quiet_ms`，避免长轮询页误判；`network_idle` 只作同步、不替代 `WriteContract`/读回 |
| 5.2 输出契约校验 | **高**：数据准确是核心要求；WorkPal 契约强在 gap/required，弱在类型/精度/唯一键 | **是**：契约随资产、写时校验样例、运行时校验不修复不重放、空值成功语义、ARGUMENT 不 clamp | **中高**：与 Skyvern P0-3 合并后收益翻倍，避免两套校验器 | **保留 P0，但降级为「可选声明 + 不修复 + 向后兼容」**：先落 `data.extract_fields` 的字段级契约与 gap 扩展；`wb-*` 契约放同批或紧随；不改变未声明契约的存量草稿行为 |
| 5.3 资产知识化 + 证据等级/状态门禁 | **高**：对应"流程沉淀、经验沉淀、下次稳定运行" | **是**：把站点事实/验证记录做成随资产的结构化字段而非提示词；证据分档防止把草稿说成通过 | **中高**：解决"下次复用靠什么知识"与"哪条经验被验证过"；需防止自由文本变新债 | **保留 P1，补两点**：①`site_memory`/`verification` 必须由确定性管线写入与校验、设长度与脱敏白名单，禁止模型直接声称"已验证"；②状态词表只增字段，不新建状态机；与 Skyvern P1-1/P1-2 合并，不新增第四类资产 |
| 5.4 观察显式截断 / 文本最内节点 | **中高**：影响模型判断与误点击 | **是**：显式省略计数、最内节点是成熟语义 | **中**：改动小、风险低；但 WorkPal 是否已等效未知 | **保留 P1，但「先核实再改」**：显式截断可直接补输出字段；文本最内节点先核实现状命中逻辑，若已等效则只补回归测试，不硬改算法 |
| 5.5 域级节流 / per-skill 权限对照 | **中**：政企系统稳定性与合规收益真实，但不是核心痛点 | **是**：域间隔+抖动+队列是可取消的轻量模式 | **低-中**：对触发风控/互踢的场景有用，对普通页面无感 | **降级 P2**：默认关闭（间隔 0），仅在站点/应用配置或用户开启时生效；只做节流与权限核对，不新增安全模型 |
| 5.6 调度 missed 策略/run 记录 | **中低**：取决于 WorkPal cron 现状，非本轮核心 | **是**：字段清晰、对账机制合理 | **低**：主要是审计与可见性 | **保留 P2 可选**，不进入本轮必须项 |
| 5.7 不借鉴清单 | — | — | — | **维持**：明确撤回并行调度器、脚本编排层、三作用域整套、site-author 提示词整套、ZIP/Git 分发、`data_store` 替换；不因"看起来优雅"引入双轨 |

### 6.2 最终借鉴方案

| 编号 | 最终建议 | 优先级 | 落点（预计） | 来源机制（qz） | 默认状态 | 验收要点 |
|---|---|---|---|---|---|---|
| A | **宿主网络观测通道 + 可验证等待**：Electron `webRequest` 在途计数/最近响应摘要；`browser.wait_for` 支持 `network_idle(quiet_ms, ignore_url_globs)`、`response(method/url_glob/status_in)`、`dom_stable`；动作回执补 `navigated` 三态；表循环「先武装等待再点下一页」 | **P0** | `main.cjs`/`workbench_views.cjs` 新增加固通道；`automation_flow.py` wait 校验；`automation_runner.py` 叶子/表循环；`workbench_automation_dom.cjs` 动作回执 | `runWaitWithTrigger`、wait 族、`network_*`/`wait_for_response`、`observeElementNavigation` | 等待属只读兼容；network_idle 失败仍按超时处理 | 异步表格翻页不读旧页；超时不重放；无新增 CDP/模型调用；证据入 step receipt |
| B | **输出契约校验器**：`validate_output_contract`（受控 schema：type/scale/enum/unique/nullable/required）；`data.extract_fields` 可选字段契约→gap 扩展；`wb-*` manifest 可选 `output_schema`+`examples` 写时/回放校验；空值成功语义；不修复不 clamp | **P0** | 新共享纯函数模块；`automation_flow.py`（extract 校验）、`automation_runner.py`（写入前校验）、`extraction_contract.py`（gap 枚举）、`genesis_automation`（manifest/runner） | `skill-output-contract.ts`、`runtime.ts:823`、site-author §3.6.3 | 未声明契约的存量资产行为不变 | 类型/精度/枚举不合规落 gap；required 缺失行失败；不自动重试；金额走 Decimal |
| C | **资产知识与证据**：`site_memory` / `verification` 结构化段（schema+脱敏+长度上限）随 v2.1 catalog、`ObservedRecipe`、`wb-*` meta 走；`verification_status`/`evidence_level` 词表；试跑记录关联 revision+输入摘要；失败归因补齐/映射 11 类；提示词只放资产摘要 | **P1** | `task_drafts.py`/`automation_flow.py` catalog；`observed_recipes.py`；`genesis_automation` manifest/compiler/runner；`heal_protocol.py`/`recovery_policy.py` 归因映射；`callable_flows.py` 披露 | site-author Site Memory/Verification/证据等级/DoD/Autofix；`skillMatchesContext` 按需披露 | 可选字段；旧资产不强制迁移 | 编译/修订写入前校验；资产列表可见状态；试跑可追溯；不含凭据/HTML |
| D | **观察与定位小补丁**：观察输出统一 `truncated{reason, omittedCount, scope}`；核实并视情况补 `text` 最内节点规则；补 stale 语义跨契约回归测试 | **P1** | `workbench_automation_dom.cjs`/`workbench_element_evidence.cjs`/`workbench_targets.cjs` 输出；`workbench_page_profile` 等；`automation_flow.py` 策略 | `buildAccessibilitySnapshot`、`matchElementQuery`、`element-runtime.ts` | 直接生效（只加字段/小规则） | 超限必显式；无误伤既有定位；回归通过 |
| E | **域级节流（可选）**：按 host 最小操作间隔 + 抖动 + 队列；配置默认 0；只影响节奏 | **P2** | `browser_pool.py` / 循环前置；Electron 动作桥可选读取配置 | `createSiteOpenRateLimitScheduler` | **默认关闭** | 开启后同域请求按间隔；可取消；结果不变 |
| F | **调度记录与 missed 策略**：`missed_policy`、单实例守卫、run `trigger_type/planned_at/delayed_reason` | **P2** | 现有 cron/automation 调用处与运行记录 | `automation-store.ts`/`automation/runtime.ts` | 可选 | 不重复起跑；定时记录可追溯 |
| — | 不借鉴：扩展/CDP 架构、脚本编排层、并行调度、三作用域整套、site-author 提示词整套、ZIP/Git 分发、`data_store` 替换、定时起 Agent Session | — | — | — | — | 不引入第二套模型或双轨 |

### 6.3 如果只做三件事

1. **A：可验证等待与网络观测**（尤其 `network_idle`/`response` 与表循环「先武装再点击」）——直接换回「流程稳定、步骤可靠」。
2. **B：输出契约校验**——直接补齐「数据准确」的契约之后缺口（与 Skyvern P0-3 同一实现）。
3. **C：资产 Site Memory/Verification + 证据等级与试跑记录升级**——直接支撑「流程沉淀、经验沉淀、下一次稳定运行」（与 Skyvern P1-1/P1-2 同一实现）。

---

## 7. 落地顺序与与既有设计的衔接

### 7.1 建议分阶段

1. **阶段 1（P0-A 通道与等待）**：先做 Electron `webRequest` 观测通道与 `/automation/network-state`（可与视图生命周期/租约一起测）；再扩 `browser.wait_for` 校验与 runner/DOM 执行；再把 `run_table_loop` 翻页改为「先武装等待再点击」；最后补 `navigated` 三态与探索链等待工具。
2. **阶段 2（P0-B 契约）**：共享校验器 + `FieldReading` gap 枚举扩展 + `data.extract_fields` 接入；同批接入 `wb-*` manifest 校验与回放校验；与 Skyvern P0-3 的类型/精度/唯一键核对合并实现。
3. **阶段 3（P1-C 知识与证据）**：`site_memory`/`verification` schema 与校验；`TrialEvidenceStore` 升级为带 revision/输入摘要的通过记录；资产列表展示验证状态；失败归因映射；披露规则收敛。
4. **阶段 4（P1-D/P2）**：观察显式截断、文本最内节点核实、域级节流可选、调度记录字段。

### 7.2 与既有工作包的对应关系（避免重复设计与冲突）

| 本文建议 | 关联既有设计/工作包 | 说明 |
|---|---|---|
| A 可验证等待/网络观测/导航三态 | 12-26 C 组（分页连续性与中断恢复）、12-26 E 组相关、Skyvern 调研 P0-1（分页形态扩展） | 分页「形态」仍以 Skyvern P0-1 为准；本文补的是「页面同步条件与证据」，不替换证明链 |
| B 输出契约 | 12-28 G-1（操作结果与进展判断）、Skyvern 调研 P0-3（类型/Schema 校验、读回三态） | 同一实现：qz 提供「声明位置 + 写时/运行时校验 + 不修复 + 空值成功」形状；不另起校验器 |
| C 资产知识/证据/试跑升级 | 12-26 F 组（经验复用）、12-28 2A（运行版本与试跑证据）、Skyvern 调研 P1-1/P1-2（资产台账、回归基线） | 合并为同一资产台账字段与存储；不新增第四类资产 |
| D 观察显式截断/最内节点 | 12-26 D 组（观察/上下文）、`workbench_element_evidence.cjs` 既有证据体系 | 仅输出附加字段与单条匹配规则；不改观察票据/抗伪造机制 |
| E 域级节流 | 12-26 安全边界、`browser_pool.py` | 可选策略，默认关闭；不改白名单与外发分区 |
| F 调度记录 | 现有 `runtime/cron` 调用 `run_workbench_automation_skill` / `workbench_invoke_saved_flow` | 只补字段与单实例守卫 |

### 7.3 不可突破的边界

- 遵守现状文档 §6.2 七条不变量与 12-07 五条不变量：单一 CDP 所有者（新网络观测走宿主 `webRequest`，不连 CDP）、宿主隔离与最小授权、凭据零出站（网络观测不落 body/不落敏感头）、读写分治、能力分离、未知不重试、模型不提高可信等级。
- 不引入额外模型调用；不新增页面常驻脚本/后台持续采集（网络观测通道仅在有运行/等待请求时维护内存计数，随运行释放；不持久化抓包）。
- 既有冻结/协议字段保持兼容：新增字段均带默认值，未声明契约/未开启节流时行为与现状一致。

---

## 8. 调研边界与待核实事项

1. **未做真实站点端到端验证**：qz 的结论均来自源码走读与其 [`docs/architecture.md`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/docs/architecture.md)、[`docs/permissions.md`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/docs/permissions.md)、[`docs/skill-result-selection.md`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/docs/skill-result-selection.md) 等文档；未在政企站点上实测其等待/契约机制的真实误判率。
2. **WorkPal Electron 侧能力待核实**：`session.webRequest` 在业务 `WebContentsView` 的可用性、分区 session 与隔离世界页签的对应关系、租约/断点续采下的计数清零时机需开发前确认；若不可用，退路是主进程通过 `webContents.session.webContents` 事件或 `webRequest` 的 `filter` 精细匹配。
3. **WorkPal 现状待核实**：`text` 策略是否命中祖先聚合文本；`Frame`/`within` 语义是否已有最内节点等价规则；`TrialEvidenceStore` 与 12-28 2A 的当前落地进度；`wb-*` manifest 是否已声明工具/网络权限。以上均列为实施前的「先核源码」项（不预设结论）。
4. **`network_idle` 的业务适用边界**：长轮询/心跳/埋点/WebSocket 场景不能单靠空闲判定，需 `ignore_url_globs` 或 `until=response`；开工前应挑选 2–3 个典型政企业务页（表格分页、弹窗保存、异步查询）做等待条件验证。
5. **qz 自动化调度字段的价值取决于 WorkPal 现有 cron 实现**：本文未深入核对其调度器现状，列为 P2 可选，不预设必须改动。
6. **许可**：qz 为 Apache-2.0，可借鉴代码；本文建议以行为/机制层重写并只引用结论，避免复制大段源码引入许可证与风格风险。

---

## 9. 参考资料

- qz-browser-agent 仓库（基线 `b5d613ef`）：
  - 架构总览：[`docs/architecture.md`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/docs/architecture.md)
  - 等待触发与三态证据：[`src/background/tools/wait-observation.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/tools/wait-observation.ts)、[`src/background/tools/tool-operation.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/tools/tool-operation.ts)、[`src/capabilities/wait/tools.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/capabilities/wait/tools.ts)
  - 动作执行与导航观察：[`src/capabilities/page/tools.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/capabilities/page/tools.ts)、[`src/capabilities/page/element-readiness.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/capabilities/page/element-readiness.ts)
  - 网络工具：[`src/capabilities/diagnostics/tools.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/capabilities/diagnostics/tools.ts)
  - 观察与定位：[`src/capabilities/accessibility/tools.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/capabilities/accessibility/tools.ts)、[`src/capabilities/accessibility/viewport.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/capabilities/accessibility/viewport.ts)、[`src/content/element-locator.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/content/element-locator.ts)、[`src/background/tools/element-runtime.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/tools/element-runtime.ts)
  - 输出契约：[`src/shared/skills/skill-output-contract.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/shared/skills/skill-output-contract.ts)、[`src/background/tools/runtime.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/tools/runtime.ts)
  - Skill 模型与披露：[`src/shared/skills/skill-manifest.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/shared/skills/skill-manifest.ts)、[`src/background/skills/runtime.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/skills/runtime.ts)、[`src/background/skills/skill-tool-runtime.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/skills/skill-tool-runtime.ts)、[`src/background/skills/skill-workspace.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/skills/skill-workspace.ts)
  - 站点 Skill 方法论：[`src/capabilities/skills/prompts/site-author-zh-CN.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/capabilities/skills/prompts/site-author-zh-CN.ts)
  - 脚本沙箱与调度：[`src/shared/qz-script-sdk.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/shared/qz-script-sdk.ts)、[`src/background/tools/tool-scheduler.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/tools/tool-scheduler.ts)、[`src/background/tools/tab-batch.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/tools/tab-batch.ts)
  - 自动化调度：[`src/background/automation/runtime.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/automation/runtime.ts)、[`src/shared/automation-store.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/shared/automation-store.ts)
  - 安全与权限：[`src/background/tools/effects.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/tools/effects.ts)、[`src/background/security-guardrails-runtime.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/security-guardrails-runtime.ts)、[`src/background/skills/skill-network.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/qz-browser-agent/src/background/skills/skill-network.ts)
- WorkPal 现状与配套设计：
  - [WorkPal 应用助理浏览器自动化与轻量 RPA 设计实现现状](./WorkPal应用助理浏览器自动化与轻量RPA设计实现现状_2027-01-01.md)
  - [Skyvern 调研与 WorkPal 应用助理自动化优化建议](./开源项目-Skyvern调研与WorkPal应用助理自动化优化建议_2027-01-01.md)
  - [应用助理浏览器自动化与可信执行架构优化设计](./应用助理浏览器自动化与可信执行架构优化设计_2026-12-26.md)
  - [应用助理操作结果核验与局部恢复优化设计](./应用助理操作结果核验与局部恢复优化设计_2026-12-28.md)
  - [应用助理自动化流程与 RPA 能力升级方案](./应用助理自动化流程与RPA能力升级方案_2026-12-22.md)
