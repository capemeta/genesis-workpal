---
title: workflow-use 调研与 WorkPal 应用助理自动化优化建议
date: 2027-01-01
status: draft
author: caoshouling
author_email: 1046757614@qq.com
---

# workflow-use 调研与 WorkPal 应用助理自动化优化建议

> **调研性质与研究草案，尚未评审、尚未实施。** 本文记录对开源项目 workflow-use 的源码级调研结论，以及与 WorkPal 应用助理现有浏览器自动化 / 轻量 RPA 实现的客观对比和优化建议，供评审与拆分开发任务使用。
>
> **WorkPal 基线**：2027-01-01 工作区，Git HEAD `006b88e89`。实现现状以 [WorkPal 应用助理浏览器自动化与轻量 RPA 设计实现现状](./WorkPal应用助理浏览器自动化与轻量RPA设计实现现状_2027-01-01.md) 为准，本文不重复其源码走读，只引用与本调研直接相关的入口与边界。
>
> **参考仓**：`D:/Work/workspace/python/ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use`，基线 `8b72e5e`（2026-11-29），核心代码在 `workflows/workflow_use/`。仓库为 **AGPL-3.0**（README/许可证），本文仅做只读源码阅读与**行为层借鉴**，不复制代码、不引入其依赖（browser-use、rrweb）、服务或运行时。
>
> **与既有设计的关系**：[自动化流程与 RPA 能力升级方案](./应用助理自动化流程与RPA能力升级方案_2026-12-22.md)、[可信执行架构优化设计](./应用助理浏览器自动化与可信执行架构优化设计_2026-12-26.md)（A～F 组）、[操作结果核验与局部恢复优化设计](./应用助理操作结果核验与局部恢复优化设计_2026-12-28.md)（G-1～G-5）、[Skyvern 调研](./开源项目-Skyvern调研与WorkPal应用助理自动化优化建议_2027-01-01.md) 已覆盖大部分运行时可靠性与自愈闭环。本文**不重复**这些结论；凡是与既有设计重合的建议，只说明与哪份设计合并推进、以及 workflow-use 能补充的具体实现要点。若与既有设计、[S_01～S_05 契约](../../../.agents/agent-docs/specs/jiuwenswarm/genesis_workbench/)或评审结论冲突，以后者为准。

---

## 1. 结论摘要

1. **workflow-use 不是工业级 RPA，而是"示教/探索一次 → 编译为语义化确定性步骤 → 回放"的早期原型**：README 明确标注不建议生产使用；工作流模型是**扁平步骤列表**，没有循环、条件、分页、写入安全、版本链与运行时自愈（自愈仍在 roadmap 未勾选）。它解决不了本仓当前最关心的"复杂分页、条件批量、稳定写入、数据准确"问题，运行时的许多做法还是本仓安全红线的反面样本。
2. **真正值得借鉴的是"沉淀与线索"这一层，而不是执行引擎**：
   - **探索轨迹 → 确定性流程步骤的转换管线**：在动作发生前后捕获元素语义线索、以确定性映射生成步骤（步骤不由 LLM 生成）、再做变量识别与校验。这正好补本仓缺口 ①「AI 探索成功不能自动沉淀为 v2.1 草稿」，也直接深化 Skyvern 调研的 P1-1。
   - **录制/编译侧的语义标签推断**：`<fieldset><legend>`、`aria-labelledby`、表格布局上一格 `<td>` 作为标签、radio/checkbox 组名与选项集合。政企老旧系统大量使用表格布局表单，本仓 `inferLabel` 目前未覆盖这些来源（[`workbench_recording.cjs:35`](../../../jiuwenswarm/channels/desktop/electron/workbench_recording.cjs#L35)）。
   - **步骤级"验证检查目录"与表单校验错误探测**：按步骤类型列出确定性检查项，以及常见校验错误容器选择器 + 噪声过滤；其中"表单校验错误探测"在本仓操作核验中尚无对应探针，可作为补充证据。
3. **以下机制优秀但不适合本仓，或本仓已明显更强，明确不借鉴**：写操作纳入步骤重试（会重复提交）、验证失败时"假定成功"降级、把 LLM 抽取作为流程终态、模糊文本/位置猜测/XPath/直接文本点击兜底、LLM 自由重写整份流程、编译期浏览器重放示教、整页录制截图、全量历史（含失败与回退）直接转流程、按 DOM 序号或 LLM 推理正则提取元素文本、跨任务共享单例 browser。
4. **本仓已强于 workflow-use、应保持不动的部分**：写入安全与行账本（`RowLedger` / `WriteContract` / 确认票据 / 试跑证据）、抽取契约（`FieldReading` 真值/gap 区分）、三值条件与分页证明链、定位器多策略求交与歧义拦截、heal 票据与作用域修复、桌面隔离与凭据零出站、草稿版本链与 CAS、录制不存输入值的隐私口径。调研不应动摇这些设计。
5. **落地的最终建议（详见 §6、§7）**：
   - **W-2（可立即做，小改）**：录制静态线索增强——补充 `fieldset/legend`、`aria-labelledby`、表格上一格标签、radio/checkbox 组名等来源；只增 hint 字段，不改策略白名单、不改 ABI、不存值不存截图。
   - **W-1（战略主线，与 Skyvern 调研 P1-1 合并推进）**：AI 探索成功轨迹 → `Teaching v3` → 复用 `compile_teaching_note` 生成 v2.1 **草稿提案**。借鉴 workflow-use 的"动作时刻语义捕获 + 确定性步骤映射 + 逐步进度回调"，但必须修正其三处缺陷：只取成功路径、不猜缺失定位器、不自动生成写步骤。
   - **W-3（随 G-1 / A-2 顺带做，不独立排期）**：把表单校验错误探测作为操作核验的补充证据，范围限定在字段组容器或页面 alert 区域，只降级不直判。
   - **W-4（本期暂缓/撤回）**：输入参数语义命名与格式提示收益有限且触及参数清单在途改造，仅保留为观察项。

---

## 2. 调研范围与基线

| 项 | 说明 |
|---|---|
| 参考仓 | `ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use`，commit `8b72e5e`（2026-11-29） |
| 许可证 | AGPL-3.0（仅行为层借鉴，不复制源码、不引入依赖与运行时） |
| 规模与活跃度 | 约 196 次提交（2025-05 起）；`workflows/workflow_use/` Python 约 1.6 万行（含测试/示例，最大单文件 `semantic_executor.py` 3229 行）；`extension/` TS 约 2200 行；24 个测试文件，多为脚本/集成式测试；近期提交以依赖与 CVE 修复为主，最近一次功能提交为生成步骤进度回调（`cb8fea7`） |
| 成熟度 | README 自述"very early development，不建议生产使用"（[`README.md:17`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/README.md)）；roadmap 中"Self healing, if it fails automatically agent kicks in and updates the workflow file"等仍为未完成项（[`README.md:248-268`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/README.md)） |
| WorkPal 基线 | 2027-01-01 工作区，HEAD `006b88e89`；三条执行链、12 ops、`compile_teaching_note`、`ObservedRecipe`、`wb-*`、heal 协议等均按现状文档与源码核对 |

---

## 3. workflow-use 全面分析

### 3.1 定位与仓库结构

workflow-use 的产品叙事是"Show, don't prompt"：把一次演示或一次 Agent 探索固化为可重复执行的工作流，并带变量参数化与失败回退。它由三部分组成：

| 目录 | 职责 | 关键文件 |
|---|---|---|
| `extension/` | Chrome MV3 扩展（WXT + React sidepanel）：rrweb 录制事件 + 自定义 DOM 事件采集 + 截图 + 多标签事件 | `src/entrypoints/content.ts`、`background.ts`、`sidepanel/*` |
| `workflows/` | Python 后端与 CLI：录制事件服务、Builder、Healing（工作流生成）、执行引擎、存储、MCP、GUI 后端 | `workflow_use/{builder,healing,recorder,controller,workflow,mcp,schema,storage}/`、`cli.py`、`backend/` |
| `ui/` | React 流程可视化与执行日志界面 | `src/components/{workflow-layout,node-config-menu,log-viewer}.tsx`、`utils/json-to-flow.ts` |

**需要特别澄清命名**：`healing/` 目录并不是"运行期漂移自愈"，而是**"用一次 Agent 探索轨迹生成/修正工作流"**（生成阶段的启发式与 LLM 校验）。运行期自愈仍在 README roadmap 未实现。本仓 `heal_protocol.py`（候选观察、票据、作用域修复、可选回存草稿）在理念与安全性上已远超它。

### 3.2 架构与四条数据流

```text
流 A 录制 → 语义工作流
  Chrome extension (rrweb + click/input/select/keydown + captureVisibleTab 截图)
     → HTTP POST 127.0.0.1:7331/event (recorder/service.py)
     → 扩展 background.ts convertStoredEventsToSteps 合并事件
     → cli.py _convert_recording_to_semantic_workflow 打开浏览器重放并提取语义映射
     → workflow YAML（steps + input_schema）
  （或由 BuilderService 把录制步骤 + 截图交给 LLM 直接产出 WorkflowDefinitionSchema）

流 B 提示词探索 → 工作流
  HealingService.generate_workflow_from_prompt
     → browser-use Agent 跑任务（CapturingController 在动作前快照 selector_map）
     → AgentHistoryList（每步 action、interacted_element、截图、推理）
     → 路由：DeterministicWorkflowConverter 确定性映射 或 LLM 读历史生成
     → 可选 WorkflowValidator（LLM 校验并返回 corrected_workflow）
     → 变量识别 + YAML 清理 → WorkflowDefinitionSchema

流 C 执行
  Workflow.run / run_with_no_ai
     → WorkflowController（browser-use Controller + Playwright 确定性动作）
     → SemanticWorkflowExecutor（语义映射 + 层级上下文 + 多策略 ElementFinder）
     → agent step（临时拉起 browser-use Agent 完成整个子任务）
     → extract step（默认 LLM 读 markdown 提取）
     → StepVerifier（可选）+ 错误上下文与重试

流 D 复用与集成
  WorkflowStorageService（metadata.json + workflow YAML）
  MCP server（每个工作流按 input_schema 动态生成工具签名）
  CLI（run-workflow / run-workflow-no-ai / run-workflow-csv / run-as-tool / generate-workflow / launch-gui）
```

### 3.3 核心机制拆解与源码位置

#### （1）探索轨迹 → 工作流（最值得看的机制）

- 入口 [`generate_workflow_from_prompt`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/workflows/workflow_use/healing/service.py#L432)：用 browser-use Agent 执行任务，同时通过 `CapturingController.act`（[`healing/service.py:477-681`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/workflows/workflow_use/healing/service.py#L477)）**在每次动作执行前**抓取整个页面的 `selector_map`，把每个可交互元素的 `tag/text/attributes/xpath/css` 归一化，并为每个元素生成多条 `selectorStrategies`。
- 历史 → 消息：把每步的 `url/title/agent_brain/actions/results/interacted_elements` 序列化成 JSON，并附带截图 base64（[`healing/service.py:183-252`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/workflows/workflow_use/healing/service.py#L183)）。
- 系统提示要求 Agent 在推理中写 `[ELEMENT: "按钮可见文本"]` 标签（[`healing/service.py:796-811`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/workflows/workflow_use/healing/service.py#L796)），供后续正则提取（[`deterministic_converter.py:369-440`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/workflows/workflow_use/healing/deterministic_converter.py#L369)）。
- **确定性转换**（[`DeterministicWorkflowConverter`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/workflows/workflow_use/healing/deterministic_converter.py#L26)）：不调用 LLM 创建步骤，按动作名映射为 `navigation/click/input/key_press/scroll/extract_page_content/go_back/go_forward`，为每步附上 `verification_checks` 和 `wait_time = duration × 0.75`（[`:527-533`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/workflows/workflow_use/healing/deterministic_converter.py#L527)）。对应文档 `docs/DETERMINISTIC.md` 宣称"0 agent steps、生成 5–10s、执行 0 成本"。
- 两种生成方式并存：确定性路线（`use_deterministic_conversion=True`）或 LLM 路线（把历史 JSON + 截图交给模型输出 `WorkflowDefinitionSchema`，[`healing/service.py:288-341`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/workflows/workflow_use/healing/service.py#L288)）。
- 校验与后处理：可选 `WorkflowValidator`（[`healing/validator.py:42`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/workflows/workflow_use/healing/validator.py#L42)）让 LLM 输出 `issues[] + corrected_workflow` 并整体替换；后处理做模式化变量识别与清理（[`healing/service.py:92-181`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/workflows/workflow_use/healing/service.py#L92)）。
- 进度回调：`on_step_recorded` 在每次动作执行后实时回调步骤摘要，`on_status_update` 推送阶段状态（[`healing/service.py:689-764`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/workflows/workflow_use/healing/service.py#L689)、`docs/PROGRESS_TRACKING.md`）。

**关键评价**：思想（动作时刻捕获语义 → 确定性映射 → 变量化 → 可验证）是对的；但实现上有三处明显缺陷：① 把历史里**所有动作**（含失败重试、回退、探索死胡同）都转成步骤；② 依赖 LLM 推理里的 `[ELEMENT]` 正则、DOM highlight index 和启发式命名（`is_human_readable`、技术 ID 拆词，甚至把 `AP00945776` 猜测成 "license number link" + 点击第一个——[`deterministic_converter.py:650-711`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/workflows/workflow_use/healing/deterministic_converter.py#L650)）；③ 没有成功路径判定与写入动作门禁。

#### （2）语义映射、分层上下文与元素查找（`semantic_executor` / `semantic_extractor` / `element_finder`）

- `SemanticExtractor.extract_semantic_mapping`（[`semantic_extractor.py:816`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/workflows/workflow_use/workflow/semantic_extractor.py#L816)）每次执行步骤前扫描页面上可见可交互元素，生成 `可见文本/标签/placeholder/aria → 元素信息(选择器、层级选择器、容器上下文、同级位置、widget 数据)` 映射；重名文本用层级上下文消歧（`_handle_duplicate_text`，[`:161-204`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/workflows/workflow_use/workflow/semantic_extractor.py#L161)）。
- 标签推断策略丰富（`safeGetLabelText`，[`:514-560`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/workflows/workflow_use/workflow/semantic_extractor.py#L514)）：`label[for]`、父级 `label`、`aria-labelledby`、前一个兄弟节点、**表格布局上一格 `td/th`**；扩展侧 `extractSemanticInfo`（[`content.ts:240-554`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/extension/src/entrypoints/content.ts#L240)）还补了 radio/checkbox 组名（`fieldset > legend` 等）与全组选项。
- 查找与消歧：`_find_element_by_text`（[`:867-1017`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/workflows/workflow_use/workflow/semantic_extractor.py#L867)）做精确→包含→Jaccard/词重叠（阈值 0.3）→驼峰拆词匹配；`_find_element_by_pattern`（[`semantic_executor.py:356`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/workflows/workflow_use/workflow/semantic_executor.py#L356)）按"动态 ID 模式 + position_hint + container_hint"四级优先级找元素；`ElementFinder.find_element_with_strategies`（[`element_finder.py:29`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/workflows/workflow_use/workflow/element_finder.py#L29)）按优先级逐个尝试 `selectorStrategies`（语义策略在 selector_map 里匹配，XPath 走 `document.evaluate`），前一个成功即返回。
- 执行策略：`execute_step` 每步都刷新语义映射（[`semantic_executor.py:1863-1866`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/workflows/workflow_use/workflow/semantic_executor.py#L1863)）；点击先尝试"按文本直接 JS 点击"（[`:939-1044`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/workflows/workflow_use/workflow/semantic_executor.py#L939)）再退选择器（[`:1046-1399`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/workflows/workflow_use/workflow/semantic_executor.py#L1046)）；对 radio/checkbox/label、按钮文案、下拉等写了大量分支。

#### （3）录制（extension + recorder）

- 扩展侧：`rrweb` 记录 DOM 流（仅取 scroll 与 meta/fullsnapshot 导航，[`content.ts:115-198`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/extension/src/entrypoints/content.ts#L115)），并注册 click/input/change/keydown 自定义监听；每次自定义事件附带整页 HTML 语义信息与**视口截图**（[`background.ts:615-633`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/extension/src/entrypoints/background.ts#L615)）。
- 事件合并：连续对同一输入框的 input 合并且取最新值（[`background.ts:349-417`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/extension/src/entrypoints/background.ts#L349)）；`EnhancedRecordingService` 合并 label 点击与输入聚焦（[`recorder.py:404-483`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/workflows/workflow_use/recorder/recorder.py#L404)）；`cli.py` 把 2 秒内重复点击分组并挑选"最佳"点击（导航按钮优先→表单选择→有文本→短选择器，[`cli.py:525-684`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/workflows/cli.py#L525)）。
- 多标签：扩展按 `tabId` 分桶记录 tab 创建/更新/激活等事件，`frameUrl` 标出事件所在 frame。
- 编译期重放：`cli.py::_convert_recording_to_semantic_workflow`（[`cli.py:380-522`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/workflows/cli.py#L380)）在本地打开浏览器逐步导航、滚动、模拟交互（`_simulate_step_interaction`，[`:796-826`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/workflows/cli.py#L796)），以保持页面状态并实时提取语义映射再决定每步 `target_text`。

#### （4）执行器、等待、验证与错误报告

- 确定性动作通过 `WorkflowController`（[`controller/service.py:55`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/workflows/workflow_use/controller/service.py#L55)）包装 browser-use Controller，选择器用 `get_best_element_handle` + `generate_stable_selectors`（属性优先、去状态类、去动态 id，[`controller/utils.py:12-150`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/workflows/workflow_use/controller/utils.py#L12)）。
- 等待策略：导航/点击后 `networkidle` 尝试（[`workflow/service.py:249-258`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/workflows/workflow_use/workflow/service.py#L249)）、固定 `asyncio.sleep(2/3/0.5/1)` 多处、按下一步 `cssSelector` 等元素出现（[`:265-281`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/workflows/workflow_use/workflow/service.py#L265)）。
- 验证：`StepVerifier`（[`step_verifier.py:66`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/workflows/workflow_use/workflow/step_verifier.py#L66)）按步骤类型派生确定性检查（URL 匹配、页面加载、输入值回读、无校验错误、页面状态变化、下拉已选、滚动变化、抽取完成），可选 AI 检查（`PASS/FAIL/UNCERTAIN`）；结果枚举 `SUCCESS/FAILURE/UNCERTAIN/SKIPPED`。校验错误探测在 `validation_utils.py`（[`:11`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/workflows/workflow_use/workflow/validation_utils.py#L11) 常见错误容器选择器，过滤页面脚本文本与超长文本）。
- 重试与熔断：`_execute_with_verification_and_retry`（[`semantic_executor.py:1901-2117`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/workflows/workflow_use/workflow/semantic_executor.py#L1901)）默认 `max_retries=3`，**包裹整个步骤执行器**（包括 click/submit），并有 `max_global_failures=5`、连续失败 3、连续验证失败 3 的熔断；失败时汇总 `ErrorContext`（策略尝试记录、失败分类、页面信息、错误截图、建议与根因推测，`error_reporter.py`）。
- 抽取：`extract`/`extract_page_content` 用整页 HTML→markdownify→LLM（[`semantic_executor.py:2586-2716`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/workflows/workflow_use/workflow/semantic_executor.py#L2586)）；`WorkflowDefinitionSchema` 强制最后一步必须是 extract 类步骤（[`schema/views.py:240-258`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/workflows/workflow_use/schema/views.py#L240)），`run_with_no_ai` 只是禁止 agent step（[`workflow/service.py:1106-1110`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/workflows/workflow_use/workflow/service.py#L1106)），抽取仍会调用注入的 `page_extraction_llm`。
- 步骤模型：`schema/views.py` 只有 10 种确定性动作（navigation/click/input/select_change/key_press/scroll/go_back/go_forward/extract_page_content/extract）+ 1 种 `agent` 步骤，**无任何控制流**；`SelectorWorkflowSteps` 带 `selectorStrategies`、`target_text`、`container_hint`、`position_hint`、`interaction_type`（[`:30-61`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/workflows/workflow_use/schema/views.py#L30)）。

#### （5）变量识别、存储与集成

- `VariableIdentifier`（[`workflow/variable_identifier.py:48`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/workflows/workflow_use/workflow/variable_identifier.py#L48)）：正则模式（邮箱/电话/日期/卡号/SSN/数字）0.95 置信度、上下文关键词 0.85、启发式 0.5；从 `label/placeholder/name/id` 生成变量名并规范化去重；生成 `input_schema` 时带 `format` 与**默认值**（默认取录制时的原值，[`:445-504`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/workflows/workflow_use/workflow/variable_identifier.py#L445)）；支持预设（strict/balanced/aggressive/ai_assisted/form_filling/ecommerce，[`variable_config.py:97`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/workflows/workflow_use/workflow/variable_config.py#L97)）；`VariableExtractor` 支持手工标记 `VAR:name:value`（[`healing/variable_extractor.py:103-210`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/workflows/workflow_use/healing/variable_extractor.py#L103)）与 LLM 二次建议。
- `WorkflowStorageService`：`metadata.json` 索引 + `workflows/<id>.workflow.yaml`，记录 `generation_mode`（manual / browser_use）与 `original_task`（[`storage/service.py:21-33`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/workflows/workflow_use/storage/service.py#L21)），无锁、无版本、无校验摘要。
- MCP：`get_mcp_server` 把目录里每个工作流按 `input_schema` 动态生成函数签名注册为工具（[`mcp/service.py:27-116`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/workflows/workflow_use/mcp/service.py#L27)）。
- GUI：`ui/src/utils/json-to-flow.ts` 把步骤列表转成流程图，支持节点配置编辑与日志查看，无编排/校验/试跑/自愈能力。

### 3.4 强项

1. **"确定性地把行为变成步骤"的取舍清晰**：`DeterministicWorkflowConverter` 强调 0 次 LLM 造步骤、保证无 agent step，生成速度与成本显著低于让模型读历史写流程（`docs/DETERMINISTIC.md`）；它把"变量识别"单独作为后处理阶段，而不是混在步骤生成里。
2. **动作时刻的语义快照**：`CapturingController.act` 在动作执行前捕获整页交互元素并生成多策略，而不是事后从截图或文本重建，这比"仅靠历史文本"可靠得多。
3. **录制与编译对"人类操作噪声"有意识**：连续输入合并、重复点击分组优选、label 点击与输入合并、自定义框架组件（Element/Ant/Radix）目标归一、导航事件去重——虽然具体实现偏启发式，但问题清单值得对照本仓录制器逐项检查。
4. **标签推断覆盖面**（`semantic_extractor.safeGetLabelText`、扩展 `extractSemanticInfo`）：`aria-labelledby`、表格布局上一格 `td/th`、`fieldset > legend`、radio 组全量选项、邻近兄弟文本等，对政企老旧页面很实用。
5. **稳定性排序思想**：`SelectorGenerator` 与 `XPathOptimizer` 显式把"属性（id/name/data/aria）> 结构锚点（table/form/nav）> 文本 > 位置 > 绝对路径"分级；`generate_stable_selectors` 会剔除 `focus/hover/active/selected/disabled` 等状态类与动态 id。本仓策略白名单已基本等价（且更严格），但"状态类过滤规则"和"锚点优先"可作为录制/编译侧检查项。
6. **检查目录与表单校验错误探测**：`StepVerifier._get_verification_checks` 按步骤类型定义"应该验证什么"，`validation_utils.py` 汇总跨框架错误提示选择器并过滤明显噪声（页面脚本片段、超长文本）。
7. **体验层小亮点**：生成过程实时进度回调（`on_step_recorded`/`on_status_update`）、`run-workflow-csv` 批量输入、工作流一键转 MCP 工具、可视化步骤图——这些本仓多数有更强对应物（SSE 精炼流、数据集循环、`callable_flows`、任务维护界面），不作为主要借鉴点。

### 3.5 弱项与风险（附证据）

| # | 弱项 | 证据（参考仓路径） | 影响 |
|---|---|---|---|
| 1 | **成熟度低、原型痕迹重** | README:17 自述早期不建议生产；硬编码站点词（`edison.com`、`sqlviewpro`、`flight/booking` 选择器，`healing/service.py:612-616`、`semantic_extractor.py:243-246`）；大量 `print` 与调试日志；`storage` 无锁直接写 YAML；单测数量少且偏脚本 | 不能作为工程基线，只能取思想 |
| 2 | **工作流表达力极弱** | `schema/views.py` 只有线性步骤与 `agent` 步骤，无 if/循环/分页/重试策略/数据 Schema；最后一步强制 LLM extract | 不覆盖本仓"条件判断、复杂分页、批量循环、稳定数据抽取"的核心需求 |
| 3 | **写入安全与重试语义危险** | 重试包裹整步 `click`/提交（`semantic_executor.py:1901-2117`，默认 3 次）；无幂等键、无账本、无确认；`step_verifier.py:444-452` 输入无法回读时"假定成功"；`_verify_click_action` 多处分支直接 `return True`（`:2410-2495`）；提交点击后 URL 未变且无校验错误即"假定同页更新成功"（`semantic_executor.py:1249-1257`） | 会产生重复提交与"假成功"，与本仓"未知不重试、证据判定"红线相反 |
| 4 | **定位可靠性弱于表象** | 先"按文本直接 JS 点击"再看选择器（`semantic_executor.py:1046-1065`）；文本匹配用词重叠 0.3（`semantic_extractor.py:974`）与 SequenceMatcher 0.8（`element_finder.py:596`）；多匹配取第一个（`semantic_executor.py:1385-1389`）；无遮挡/命中测试/唯一性校验；XPath 兜底与 DOM 序号作为身份；注释明确 iframe 未支持 | 在重复按钮、表格行、动态页面上易点错；本仓的多策略求交、歧义即冲突、遮挡检测明显更优 |
| 5 | **等待与同步原始** | 多处固定 `asyncio.sleep`（`semantic_executor.py:720/1222/1234` 等）；`networkidle` 仅最佳努力；等待下一步 `cssSelector` 存在；无页面代次/文档切换证明 | 慢且不稳定；本仓页码+行键+文档代次+观测票据更严谨 |
| 6 | **"自愈与学习"名不副实** | `healing/` 是生成期流程转换；无运行期失败 episode 落盘/聚合/回归；`WorkflowValidator` 只能让 LLM 整体重写 `corrected_workflow`（`validator.py:34-40, 98-118`），无版本、无 CAS、无回滚、无试跑 | 本仓已有更完整的设计（12-26 F 组、12-28 G-2） |
| 7 | **隐私与凭据口径不安全** | 录制把密码替换为 `"********"` 但仍作为 `value` 进入步骤（`content.ts:717`），其余输入**明文**落库并进入 `input_schema.default`（`variable_identifier.py:495-501`）；每个自定义事件保存整页截图（`background.ts:615-633`）；无外发策略 | 与本仓"录制不存值、凭据零出站、默认不新增持久截图"冲突，是明确反面样本 |
| 8 | **安全与并发薄弱** | `backend/service.py:47-48` 所有后台任务共享同一个 `browser_instance`/`controller_instance`；选择器/XPath 文本转义后拼入 `page.evaluate` 字符串（`element_finder.py:469-473`、`semantic_executor.py:777-796`）；无页签租约/身份守卫/高危复核 | 多任务竞争、注入面与越权操作风险 |
| 9 | **变量与默认值语义有隐患** | 无值来源也可凭关键词猜测类型（姓名/金额）；默认值直接取录制值（可能含个人信息）；无"可复用配方禁止字面业务 ID"这类约束 | 参数化可复现性弱；本仓 `validate_reusable_parameterization` 更严谨 |

### 3.6 值得精读的局部源码片段

| 片段 | 参考仓位置 | 价值 | 是否适合 WorkPal |
|---|---|---|---|
| 动作前捕获元素语义并生成多策略 | `workflows/workflow_use/healing/service.py:477-681` | 把"动作"与"当时页面上的目标证据"绑定，是轨迹沉淀最可靠的做法 | **适合（思想）**：W-1 应把线索绑到动作发生时的观测证据上；移植时改用自己的 observation/element evidence，不用 DOM 序号 |
| 动作→步骤的确定性映射表 | `workflows/workflow_use/healing/deterministic_converter.py:535-883` | 可作为轨迹→Teaching 步骤的映射对照清单（click/input/select/enter/scroll/navigate/extract 跳过与合并规则） | **部分适合**：映射表可参考；`wait_time=duration×0.75` 不适合（本仓用条件等待/页切换证明）；动态 ID 猜测（`:650-711`）不适合 |
| 嵌套上下文标签推断（表格上一格、legend、aria-labelledby） | `workflows/workflow_use/workflow/semantic_extractor.py:514-560`；`extension/src/entrypoints/content.ts:240-554` | 覆盖政企表格局表单与 ARIA 组件的标签来源 | **适合**：W-2 录制 hint 增强；去掉站点特定 widget 推断（flight/booking） |
| 表单校验错误选择器与噪声过滤 | `workflows/workflow_use/workflow/validation_utils.py:11-144` | 跨框架错误提示探测 + 过滤页面脚本/超长文本 | **适合（收窄范围）**：W-3 仅在字段组容器或 alert 区域使用，只作补充证据 |
| 步骤验证检查目录 | `workflows/workflow_use/workflow/step_verifier.py:182-302` | 按步骤类型列出应验证项（URL/加载/输入值/无校验错误/状态变化） | **仅作验收清单**：判定模型不借（其"假定成功"降级与本仓三值/fail-closed 相反） |
| 变量类型/命名/格式推断规则 | `workflows/workflow_use/workflow/variable_identifier.py:60-130, 188-253, 326-504` | 正则类型、关键词映射、命名规范化与去重、`format` 映射 | **参考（W-4 暂缓）**：只用静态线索；不借"默认值取录制原值"与值驱动识别 |
| 手工变量标记语法 | `workflows/workflow_use/healing/variable_extractor.py:103-210` | 录制时把某字段声明为具名变量 | **可作 UX 参考**：本仓不存值，仅可"把控件标为具名输入" |
| 录制事件合并与重复点击分组 | `extension/src/entrypoints/background.ts:349-417`；`workflows/workflow_use/recorder/recorder.py:404-483`；`workflows/cli.py:525-684` | 清楚列出录制噪声类型（连续 input、重复 click、label 点击、SPA 导航重复） | **仅作对照项**：本仓录制已在采集端处理更多（isTrusted、敏感字段、输入合并、label 忽略），可逐项核对无遗漏 |
| 时间轴进度回调 | `workflows/workflow_use/healing/service.py:689-764`；`docs/PROGRESS_TRACKING.md` | 生成/转换过程实时向 UI 推进度 | **适合**：W-1 使用本仓 SSE 风格推送"已识别步骤" |
| 编译期重放并模拟交互 | `workflows/cli.py:380-522, 796-826` | 在转换录制步骤时保持页面状态、实时提取映射 | **不适合**：重放点击会产生真实副作用，与本仓读写分治、预检/试跑/账本冲突；其目标已由 `/preflight` + `sample_trial` + heal 覆盖 |
| 录制每步整页截图 | `extension/src/entrypoints/background.ts:615-633` | 方便事后查看点击了什么 | **不适合**：政企业务页截图属于敏感数据持久化，违背本仓默认最小留存 |
| LLM 校验并整体重写流程 | `workflows/workflow_use/healing/validator.py:24-118`、`prompts/workflow_validation_prompt.md` | 模型按清单找问题并给修复 | **不适合**：模型不提高可信等级；本仓应以 `AutomationRevisionRequest` 类型化修订 + CAS/试跑表达 |
| `[ELEMENT: "..."]` 推理标注 | `workflows/workflow_use/healing/service.py:796-811`；`deterministic_converter.py:369-440` | 用约定格式把可见文本带进历史 | **不适合**：脆弱的协议约束；本仓 observation/element evidence 是结构化直达 |
| 工作流转 MCP 工具动态签名 | `workflows/workflow_use/mcp/service.py:27-116` | 参数即工具入参 | **已覆盖**：本仓 `callable_flows` + `workbench_invoke_saved_flow` 更完整（提案、确认、数据/写分流） |
| 元数据 `generation_mode/original_task` | `workflows/workflow_use/storage/service.py:21-33` | 资产来源追溯字段 | **参考**：并入 Skyvern 调研 P1-1 的资产台账 provenance，不单独立项 |

---

## 4. 逐项对比：WorkPal vs workflow-use

| 维度 | WorkPal 现状 | workflow-use | 结论 |
|---|---|---|---|
| 定位与成熟度 | 声明式确定性执行 + AI 探索 + 经验沉淀，带账本/票据/试跑门禁，82+70+3 个测试文件 | 早期原型，扁平步骤列表，无控制流与写入安全 | **WorkPal 定位完整度与工程成熟度远超**；借"示教/探索→确定性步骤"的轻量叙事 |
| 探索 → 资产沉淀 | 录制→编译已成熟；AI 探索成功不能自动生成 v2.1 草稿（缺口 ①） | `generate_workflow_from_prompt` + `DeterministicWorkflowConverter`，可把 Agent 历史转成步骤（但含失败/回退、靠 LLM 推理正则） | **workflow-use 提供了可参考的管线机制**；本仓按 W-1 修正后合并进 Skyvern P1-1 |
| 感知与定位 | 多策略白名单 + 强策略集合求交 + 冲突即歧义 + 遮挡/可达性/抗伪造；无 XPath/坐标/模糊 | 语义映射 + 文本模糊/词重叠 + 多策略优先尝试 + XPath/位置兜底 + DOM 序号 | **WorkPal 明显更强**；仅借标签推断来源与稳定性排序思想，不借模糊/位置/XPath |
| 动作执行 | 12 ops，Electron isolated world 直接执行 DOM 函数；受控输入/自定义下拉/读回 | Playwright/browser-use controller + JS `element.click()` + 大量按站点写死的分支 | WorkPal 更可控 |
| 等待与页面同步 | 页码+行键+文档代次+页切换分类+观测票据 | 固定 sleep + `networkidle` 最佳努力 + 等待下一步选择器 | WorkPal 更严谨；不借 |
| 循环 / 条件 / 分页 | `flow.if` 三值条件、表循环、数据集循环、`next_button` 分页证明链（形态待扩展，见 Skyvern P0-1） | 完全没有 | 不在本调研范围；不因 workflow-use 改变分页设计 |
| 抽取与数据准确 | `data.extract_fields` + `FieldReading` 真值/gap + 回执精确划分 + 数据集/对账/SQL/报告 | 终态 LLM 读整页 markdown；`output_model` 再 LLM 汇总 | **WorkPal 明显更强**；workflow-use 的"抽取必须 LLM"是反面设计 |
| 写入安全与恢复 | 两阶段 WAL 账本、未知不重派、写契约回查、确认票据、试跑门禁、字段读回 | 无账本/幂等/确认；步骤失败含写动作可重试 3 次；校验可"假定成功" | **红线级差距**；不借其执行语义 |
| 自愈与学习 | heal 票据 + 候选 DOM 验证 + 作用域修复 + 可选存草稿；wb-* 有界 LLM 定位自愈；episode/回归基线待补 | `healing/` 只是生成期转换；无运行期自愈、无 episode、validator 自由重写 | WorkPal 更成熟；借鉴只限 W-1/W-3 证据类思路 |
| 录制 | `isTrusted`、跨 frame 轮询、静态 hint、敏感字段规则、不存值、gap 语义、120 控件/240 步上限 | rrweb + 多事件 + 截图 + 多标签；连续输入/重复点击/label 合并；但记录明文输入值与整页截图 | **WorkPal 隐私与语义更严谨**；借标签推断来源与事件噪声对照；截图/多标签暂不借 |
| 会话 / 多标签 / 隔离 | 宿主 `WebContentsView`、租约、身份守卫、单一 CDP 所有者、标签白名单 | 共享单例 Browser 跨任务；多标签仅记录事件，执行不真正编排多标签 | WorkPal 明显更强；多标签录制留作 wb-* 后续议题 |
| 参数化 | `arg_n` + `input_meta.label/required/origin`，禁止字面业务 ID 入配方 | 3 级置信度类型推断、语义命名、format、默认值（取录制值） | 借命名/格式思路需谨慎；W-4 暂缓 |
| 编排与复用 | `callable_flows`、确认提案、定时任务经主 Agent 触发、`ObservedRecipe` 新鲜度 | MCP 动态工具、CSV 批量、run-as-tool 提示解析 | 均已覆盖或更强 |
| 可观测 | RunStateStore、RowLedger、回执/导出、诊断日志、历史链 | 控制台日志、错误报告、可选步骤截图、生成进度回调 | WorkPal 更强；进度回调思想并入 W-1 |
| 前端 | TeachingPanel/TaskMaintenance/LocatorEditor/批量/历史/常用任务 | 简单流程图 + 节点编辑 + 日志 | WorkPal 更强 |
| 工程采用成本 | 自研 Python + Electron，契约严格 | AGPL-3.0、强依赖 browser-use 内部结构（多处注释显示随其 API 重写）、iframe/shadow DOM 未支持 | **不能引入依赖或代码**；只做行为借鉴 |

---

## 5. 优化建议（按定位与最佳实践，而非复杂度排序）

> 排序依据：对"Agentic RPA 三件事（自主探索、稳定执行、自主学习）+ 政企数据准确与安全"的增益。每条给出与既有设计的关系、落点与折中。

### 5.1 W-1（战略主线，与 Skyvern 调研 P1-1 合并）AI 探索成功轨迹 → `Teaching v3` → 复用现有编译器生成 v2.1 草稿提案

- **定位与问题**：本仓当前"录制→编译"很成熟，但 AI 探索成功（ReAct + `workbench_browser` 工具）只留在会话里，不能自动变成可复用流程；这正是缺口 ①，也是 Skyvern 调研 P1-1 的方向。workflow-use 给了这条管线的最小可参考实现（动作时刻抓元素语义 → 确定性映射 → 变量识别 → 校验），并暴露了必须修正的缺陷。
- **建议方案（优雅之处：不新增第二套编译器，以 `Teaching` 作为唯一桥接层）**：
  1. **轨迹采集（动作时刻绑定证据）**：借用 `CapturingController.act` 的思想，但用本仓已有 `observation` 票据 + `observeElementEvidenceDom` 的元素证据 + `workbench_recording` 同款的静态 hint 抽取，在每个成功的工具动作上记录一条轨迹步骤（动作类型、目标证据/hint、页面路由、`queryGeneration/documentGeneration`、成功回执）。绝不使用 DOM 序号、截图坐标或 LLM 推理正则作为目标来源。
  2. **成功路径裁剪**：只转换"最终达成目标且证据成立"的路径（依据 `TurnEvidence` / 工具成功回执 / `verification`），剔除失败重试、回退、探索死胡同与未结算写入。存在 `unknown_outcome` 或未决写时**不生成提案**。这是对 workflow-use "全量历史照转"的直接修正。
  3. **确定性映射到 `Teaching v3`**：动作→`TeachingStep` 映射参照 `deterministic_converter.py:535-883`（click/input/select/enter/scroll/navigate；不映射 `agent`、extract；原因为页面跳转的导航用 gap/导航记录处理）。步骤**完全确定性地生成**，不调用 LLM 造步骤；hint 无法产出满足策略白名单的定位器时，落 `MISSING_LOCATOR`/`manual` 评审项，交由用户补，不猜测（不学 workflow-use 造 "id link"、`{node_name} element`）。不引入 workflow-use 的 `wait_time=duration×0.75`（本仓用条件等待与页切换证明）。
  4. **复用现有编译与门禁**：把映射结果包装为示教，调用 `compile_teaching_note`（[`automation_flow.py:1753`](../../../jiuwenswarm/genesis_workbench/automation_flow.py#L1753)、[`task_drafts.py:511`](../../../jiuwenswarm/genesis_workbench/task_drafts.py#L511)）生成带 `catalog + lock`、`review_items`、`flow_ref` 的 v2.1 文档；写入 `DraftStore` 的**提案/非激活草稿**，保留原会话 `source_task`/来源元数据用于追溯。只读与预填类先行；含写/提交的步骤必须完整走既有确认票据、试跑证据与评审（不自动生成可直接放量的写流程）。
  5. **逐步进度流**：借鉴 `on_step_recorded`/`on_status_update`，在转换与编译期间通过既有 SSE 模式（参照 `skills/refine-stream`）向 UI 推送"已识别步骤 n / 校验结果 / 评审项"，用户可在生成中看到步骤而非黑盒等待。
  6. **可变部分的理性处理**：变量化沿用本仓 `arg_n` 生成与 `validate_reusable_parameterization`；如需语义名/格式，作为可选命名建议（默认关闭，见 W-4），不让模型改写定义。
- **边界**：跨标签/API/`transform.py` 的探索沉淀继续走 `wb-*` 通道，不塞进 v2.1；不改 12 ops 白名单与 `TargetLocator` 策略集；不新增运行时模型调用（仅可选命名建议需显式开启并受预算约束）；不存页面原文、输入值或截图到示教/草稿。
- **折中**：首版只支持单标签、top-level 无分支、只读/预填；写路径与复杂跨系统后置；先做"探索→草稿提案，人工预览后保存"，不做自动发布。
- **验收建议**：成功的只读探索生成 `DraftStore` 提案且通过 `validate_automation_document` 与锁检查；失败/未结算写/含死胡同轨迹不生成或能剔除死胡同；缺失定位器落评审项而非猜测；生成的草稿可预检/`dry_run`/`sample_trial`；草稿不改变现有 effective revision，历史上可回溯与回滚。

### 5.2 W-2（P1，可立即做的小改）录制静态线索增强：政企表格布局与 ARIA 组件的标签/组名来源

- **定位与问题**：政企老系统常见 `<table><tr><td>姓名</td><td><input></td></tr></table>`、`fieldset/legend` 单选组、`aria-labelledby` 关联标签。本仓 `inferLabel`（[`workbench_recording.cjs:35-53`](../../../jiuwenswarm/channels/desktop/electron/workbench_recording.cjs#L35)）目前只覆盖 `el.labels`、Element/Ant form-item、`[role=group]` label 与 placeholder；缺失时录出来的控件只有 role/tag/类名，编译后 target.label 与输入 arg 的 label 质量差，用户还需要手工补定位。
- **借鉴来源**：`semantic_extractor.safeGetLabelText` 的 `aria-labelledby` 与上一格 `td/th`（[`semantic_extractor.py:508-553`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/workflows/workflow_use/workflow/semantic_extractor.py#L508)）；扩展 `extractSemanticInfo` 的 `fieldset > legend`、通用组标签与 radio 组选项枚举（[`content.ts:247-518`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use/extension/src/entrypoints/content.ts#L247)）。
- **建议方案（只增 hint 字段，不改定位策略与 ABI）**：
  1. `inferLabel` 增补来源：`aria-labelledby` 引用文本；表格布局中前一格 `td/th` 文本（沿用现有 `safeStaticText` 长度/敏感过滤规则）；`fieldset > legend`（radio/checkbox 组名）；可降级到相邻前序短文本但需同样经过静态文本白名单。
  2. radio/checkbox 组：在 hint 上记录 `groupLabel`（来自 legend/role=group 标签）与去重后的 `optionLabels`（仅静态可见文本，≤N 项，可用现有 `safeStaticText` 与上限控制），供编译后的评审 UI 展示与 `browser.select`/点击合并判断使用；不改变运行时匹配算法。
  3. 可选记录"最近容器语境"（最近 `form/section/[role=group]/dialog` 的简短标题）作为 `hint.context`，**只用于** target.label 展示、评审消歧提示与 heal 候选排序，**不**新增 `TargetLocator` 策略。
  4. 不记录输入值、不记录截图；沿用 `isTrusted`、敏感字段检测、静态文本白名单；同步更新 `RecordedControlHint` 类型与相关 Electron/Python 测试夹具。
- **边界与折中**：`RecordedControlHint` 新增字段必须可选、旧示教仍可编译（缺省不影响 `build_target_from_hint` 与 `lock` 摘要）；不引入 workflow-use 的站点特定 widget 推断与 `aria`/`title` 全量组合启发式；不改变策略优先级与求交逻辑。
- **验收建议**：合成页面覆盖表格布局表单、fieldset 单选框组、`aria-labelledby` 输入框、Element/Ant 组件；录制 hint 包含预期标签/组名/选项且不含值；编译出的 target.label 与输入 label 正确、策略集合与旧版一致；旧示教回归编译不受影响；敏感字段仍只产生 `sensitive` gap。

### 5.3 W-3（P1，并入 G-1 / A-2 实现，不独立立项）表单校验错误探测作为补充证据

- **定位与问题**：字段读回协议能证明"值已写入控件"，但无法发现"页面随后弹出校验错误/必填提示"；政企表单常见提交后才展示 `.el-message--error` / `.ant-form-item-explain-error` / `[role=alert]` / `.invalid-feedback`。本仓当前没有对应探针（`workbench_automation_dom.cjs`/`automation_runner.py` 未见相关选择器）。
- **借鉴来源**：`validation_utils.py:11-144`（跨框架错误容器清单 + 排除页面脚本片段与超长文本的噪声过滤）；`StepVerifier` 的 `check_no_validation_errors` 检查项。
- **建议方案**：
  1. 在页内执行模块提供一个只读 DOM 探针：在**字段组容器内**（优先）或页面 alert/error 区域（降级）查找可见错误提示，返回文本摘要（截断、脱敏、不进账本原文，只存摘要/哈希或受限诊断字段），沿用"可信执行遮罩不参与错误文本采集"的既有过滤。
  2. 在字段组协议 `prepare_group` 读回之后与写批次提交后的 `post_assert` 所在环节调用：发现可疑提示时记录结构化原因（例如 `FIELD_VALIDATION_SUSPECTED` / `post_assert` 证据 `validation_alert`），使该步结果进入 `uncertain` / 暂停人工核对或写后回查，**不自动重试、不自动判失败也不自动判成功**（与 12-28 G-1 三问判定顺序一致，避免启发式误报成为新的错误源）。
  3. 选择器清单与噪声过滤作为可维护常量放页内模块，不在文档/流程 JSON 中暴露；不新增网络/模型调用。
- **折中**：首版只做容器内 `.invalid-feedback/.field-error/[role=alert]` 等少量高置信选择器 + 文本长度/脚本噪声过滤；命中率不足时再扩展，不追求全框架覆盖。
- **验收建议**：夹具页填值后注入 `.invalid-feedback` 或 `[role=alert]` 时产生证据并阻止"假成功"终态；无错误时不误报；仅写入摘要不落原文；不改变既有写账本阶段与 `unknown_outcome` 语义。

### 5.4 W-4（P2，本期暂缓/观察）输入参数的语义命名与格式提示

- **定位与问题**：本仓编译生成 `arg_1/arg_2` 与 `input_meta.label`（[`automation_flow.py:1869-1889`](../../../jiuwenswarm/genesis_workbench/automation_flow.py#L1869)），所有输入 `type` 固定为 `string`，预检与助理调用无法做格式校验，UI 显示依赖 label。
- **可借鉴部分**：`variable_identifier.py` 的类型/命名规则（正则类型、关键词→类型、规范化与去重、`format` 映射）可作为"从**静态线索**推断"的规则表；`VAR:name:value` 的"具名变量"概念可启发录制时让用户标注"该字段作为具名参数"。
- **为什么不应照搬**：workflow-use 的值驱动识别（先录到值再猜类型）和"默认值取录制原值"（`variable_identifier.py:495-501`）在本仓不可接受——本仓刻意不记录输入值，默认值可能含 PII/业务 ID 且违反 `validate_reusable_parameterization` 的可复用配方约束。`inputs` 结构与 `input_meta` 正被 G-5 参数清单统一改造，此时动键名/结构会与在途工作冲突。
- **结论**：不立项；若真实使用反馈显示"参数命名/格式校验"是痛点，再作为 G-5 收尾后的独立小需求（优先只补 `input_meta` 展示字段与预检校验，不改 `inputs` key）。

### 5.5 明确不借鉴清单

| 项 | 原因 | 本仓替代 |
|---|---|---|
| 步骤内 `click/submit` 自动重试（`semantic_executor.py:1901`） | 写动作重试会重复提交；违反"未知不重派" | 账本 + 确认票据 + 写契约回查 + 人工核对 |
| 验证失败"假定成功"降级（`step_verifier.py:444-452`、`_verify_click_action` 多分支 `return True`） | 把未验证当成功，数据不准确 | 三值逻辑、字段读回、fail-closed |
| LLM 自由重写整份流程（`validator.py`） | 模型不提高可信等级，无审计/CAS | `AutomationRevisionRequest` 类型化修订 + 校验 + 试跑 + 历史回滚 |
| 文本模糊/词重叠点击、XPath/位置/DOM 序号兜底（`semantic_extractor.py:867`、`element_finder.py:596`） | 在业务系统易误点/误操作 | 多策略白名单求交、强策略冲突即歧义、遮挡检测、heal 人工确认 |
| 抽取依赖 LLM 整页 markdown、流程强制以 extract 结尾（`schema/views.py:240`、`semantic_executor.py:2586`） | 数据不可复现、成本与不确定性 | `data.extract_fields` + 抽取契约 + 校验 |
| 编译期重放并模拟录入/点击（`cli.py:796`） | 产生真实副作用，绕过预检/账本 | `/preflight`、`dry_run`、`sample_trial`、heal |
| 录制保存整页截图与明文输入值（`background.ts:615`、`content.ts:717`） | 敏感数据留存与合规风险 | 仅静态 hint、敏感字段 gap、凭据零出站 |
| 按动态 ID 猜"通用链接"再点第一个（`deterministic_converter.py:650-711`） | 丢失业务键身份，易操作错误对象 | 表循环 `filter` + 变量比较 + `within_ref/$current_row`；需要时用 `dataset.for_each` 绑定业务键 |
| `[ELEMENT: "..."]` 推理正则提取目标文本（`healing/service.py:796`） | 协议脆弱、模型可违反 | 观测票据 + 结构化元素证据 |
| 共享单例 Browser/Controller 承载并发任务（`backend/service.py:47`） | 跨任务状态污染与数据串扰 | 页签租约、独占执行、单一 CDP 所有者 |

---

## 6. 反思一轮：逐条自审与收敛

对 §5 的建议逐条做四问：**是否服务定位？是否最佳实践/优雅？是否真有提升？是否与既有设计冲突或重复？**

| 建议 | 定位契合 | 最佳实践与优雅性 | 真实收益 | 冲突/重复检查 | 自审结论 |
|---|---|---|---|---|---|
| W-1 探索轨迹→Teaching→草稿 | 直击"自主学习"与缺口 ① | **是**：不新建编译器/不新建 schema，`Teaching` 作为唯一边界，复用 lock/校验/历史/CAS/试跑/评审；轨迹只产出候选，不直接生效 | **高**：探索成果可沉淀为可校验资产；修正了 workflow-use"全量历史、猜定位器、含写步骤"的三大缺陷，比照搬其管线更可靠 | 与 Skyvern P1-1 同向：**合并推进，不另立设计**；边界明确（只读/预填、单标签、v2.1；跨标签/API 留 wb-*） | **保留为核心项**，但需独立设计评审确认示教轨迹字段、成功路径判定与写入步骤门禁 |
| W-2 录制标签推断增强 | 直接改善定位与输入可读性，服务政企老旧系统 | **是**：只增可选 hint 字段，不改策略白名单/ABI/求交语义；旧示教兼容 | **中高、成本低**：表格上一格/legend/aria-labelledby 是真实高频缺失；风险仅在标签噪声，可通过"仅作为策略源之一 + 静态文本过滤"控制 | 与 G-5/现状无冲突；不触碰隐私红线（不存值/截图） | **保留，且最适合立即做**；补充合成页面与旧示教回归测试 |
| W-3 表单校验错误探测 | 服务数据准确与"假成功"防控 | **是但需克制**：只作证据/降级信号、范围收窄；不新增判定模型 | **中**：能抓"值已填但被页面拒绝"的漏判；启发式存在误报可能，收益取决于真实站点 | 与 12-28 G-1、12-26 A-2 同域：**并入其实现与验收，不单独排期** | **降级并保留**：作为 G-1/A-2 的实现细节；若实现窗口不允许则先只做容器内高置信选择器 |
| W-4 参数命名/格式 | 有辅助价值但非核心痛点 | 设计不难，但触碰正在改造的 `inputs/input_meta`，且静态线索可推断的类型有限 | **低—中**：命名美化与预检格式校验；无值驱动则 type 推断只覆盖有 `type/inputmode` 的字段 | 与 G-5 参数清单统一改造冲突风险；无真实反馈支撑 | **撤回本期立项**，仅保留观察项；先做 W-1/W-2 后再看反馈 |
| 把 workflow-use `verification_checks` 结构搬进 v2.1 | — | 会引入第二套与 12-28 G-1 并行的验证模型，定义膨胀 | 低（G-1 更完整且有三值/账本语义） | 重复 | **否定**；仅把其"检查目录"当 G-1 验收案例清单参考 |
| 编译期在线重放示教 | — | 与读写分治、副作用边界冲突 | 其收益已被 preflight/试跑/heal 覆盖 | 冲突 | **否定** |
| 多标签录制 | 跨系统协同有长期价值 | 当前 v2.1 无 `switch_tab`，需先落到 wb-* 并处理租约/身份 | 现阶段不确定 | 超出 v2.1 与本期范围 | **记录，不本期做** |

**自审后唯一担心的点**：W-1 容易被误解为"再建一条探索生成通道"。收敛口径是——**它不是一个新引擎，而是 `compile_teaching_note` 的新上游输入**：`trace → Teaching v3 → 现有编译器`；凡是编译器已有的校验、评审项、锁、CAS、历史、试跑全部复用，不自造第二套规则。如果评审认为应完全由 Skyvern P1-1 的设计承载，则本文对 P1-1 的唯一增量就是四条实现要点：**动作时刻绑定证据、成功路径裁剪、缺失定位器不猜、进度流**。

---

## 7. 最终借鉴方案

### 7.1 推荐落地顺序

1. **W-2（现在可做，独立小改）**：`workbench_recording.cjs` 的 `inferLabel` 与 hint 结构补充 `legend`、`aria-labelledby`、表格上一格 `td/th`、radio/checkbox 组名/选项；同步 `RecordedControlHint`、编译 `build_target_from_hint` 的 label 取值与测试。零 ABI 变化、零新权限。
2. **W-1（评审后进入排期，与 Skyvern P1-1 合为一份设计/拆包）**：探索轨迹成功路径 → `Teaching v3` → `compile_teaching_note` 草稿提案（只读/预填先行）；进度经 SSE 推送；写步骤保持人工评审、试跑、确认票据，不自动生效。
3. **W-3（不独立排期，随 G-1/A-2 顺带实现）**：页内表单校验错误探针 + 摘要证据，纳入字段组协议/写后回查的补充证据；只降级不直判。
4. **W-4（暂缓）**：待 W-1/W-2 与 G-5 参数清单改造落地、且拿到真实用户反馈后再评估。

### 7.2 交付物与边界一览

| 项 | 优先级 | 主要落点 | 契约/权限影响 | 不做什么 |
|---|---|---|---|---|
| W-2 录制标签推断 | P1（立即） | [`workbench_recording.cjs`](../../../jiuwenswarm/channels/desktop/electron/workbench_recording.cjs#L35)、`RecordedControlHint`、编译 label 取值与测试 | 仅新增可选 hint 字段；旧示教兼容；不改策略 | 不存值/截图；不用站点特定 widget 推断；不改求交语义 |
| W-1 探索→草稿提案 | P1（合并 Skyvern P1-1） | 轨迹采集（观测/证据）、`Teaching` 映射、`compile_teaching_note`、`DraftStore`、SSE 进度、前端预览 | 只产生非激活草稿；不新增运行时模型调用；需设计评审 | 不自动生成/激活写流程；不迁入跨标签/API；不复刻 workflow-use 启发式 |
| W-3 校验错误证据 | P1（并入 G-1/A-2） | `workbench_automation_dom.cjs` 探针、字段组协议/`post_assert` 证据码、回执 | 只增证据码与降级语义；不新增网络/模型 | 不自动重试；不单靠启发式判成功/失败；不存错误原文 |
| W-4 参数命名/格式 | P2（暂缓） | `input_meta` / 预检（候选） | 可能触及 G-5 参数清单 | 本期不动 `inputs` 结构与默认值 |

### 7.3 不可突破的边界

- 遵守 12-07 五条不变量（宿主隔离、凭据零出站、读写分治、浏览器特权与数据脚本分离、单一 CDP 所有者）与 12-28 约束（不新增持续截图、常驻感知、额外模型调用、全局拦截或新权限）。
- 不引入 AGPL 代码、browser-use、rrweb 或 workflow-use 的运行时依赖；只以行为与清单方式借鉴。
- 不改变 `TargetLocator` 策略白名单、v2.1 12 ops、`validate_reusable_parameterization` 与写账本语义；任何涉及契约字段的改动（hint 新字段、证据码）都必须先核对 [`automation_flow.py`](../../../jiuwenswarm/genesis_workbench/automation_flow.py#L713) 的严格校验与旧数据读取兼容。
- 实施前重新读取目标文件与当前行号；测试使用合成 DOM/临时工作区，不操作真实业务系统。

---

## 8. 调研边界与待核实事项

1. 本文为**源码走读结论**，未在真实政企业务站点实测，也未改动任何运行时契约；所有行号基于 2027-01-01 工作区与 workflow-use `8b72e5e`，后续按符号检索。
2. workflow-use 为早期原型（README 自述不建议生产），本文对其实现缺陷的列举来自源码本身；其 `semantic_executor.py`（3千余行）中按站点写死的分支与大量调试日志未逐行穷举，但不影响结论。
3. 需评审决定的事项：
   - W-1 的轨迹字段与"成功路径"判定口径（依赖 `TurnEvidence`/工具成功回执/`verification` 的哪一份为准）、是否进入 `Teaching v3` 还是新示教版本；
   - W-1 是否允许可选 LLM 做参数命名/说明（默认关闭的开关与预算）；
   - W-2 hint 新字段的命名、上限与 `lock`/指纹是否受影响（hint 位于示教与编译输入，需确认是否进入锁定摘要）；
   - W-3 错误探测的选择器清单由谁维护、误报时的用户可见反馈文案与错误码命名；
   - W-4 是否等 G-5 收尾后另立小需求。
4. 本文部分建议（W-1 涉及新草稿来源、W-2 涉及 hint schema 扩展、W-3 涉及证据码）须先完成设计评审与契约同步，不在本文内视为已批准或已实施。

---

## 9. 参考资料

- 参考仓：`D:/Work/workspace/python/ai-coding-refererce/AI办公参考/浏览器自动化与RPA/workflow-use`（`8b72e5e`，AGPL-3.0，仅行为借鉴）。
- workflow-use 关键源码：
  - `workflows/workflow_use/healing/service.py`、`healing/deterministic_converter.py`、`healing/validator.py`、`healing/selector_generator.py`、`healing/xpath_optimizer.py`、`workflow/variable_identifier.py`、`healing/variable_extractor.py`
  - `workflows/workflow_use/workflow/{service,semantic_executor,semantic_extractor,element_finder,step_verifier,validation_utils,error_reporter,variable_config}.py`
  - `workflows/workflow_use/recorder/{recorder,service}.py`、`controller/{service,utils}.py`、`schema/views.py`、`storage/service.py`、`mcp/service.py`、`backend/service.py`、`cli.py`
  - `extension/src/entrypoints/{content,background}.ts`；`workflows/docs/DETERMINISTIC.md`、`docs/PROGRESS_TRACKING.md`、`README.md`
- WorkPal 现行设计：[应用助理自动化流程与 RPA 能力升级方案](./应用助理自动化流程与RPA能力升级方案_2026-12-22.md)、[可信执行架构优化设计](./应用助理浏览器自动化与可信执行架构优化设计_2026-12-26.md)、[操作结果核验与局部恢复优化设计](./应用助理操作结果核验与局部恢复优化设计_2026-12-28.md)、[Skyvern 调研与优化建议](./开源项目-Skyvern调研与WorkPal应用助理自动化优化建议_2027-01-01.md)、[应用助理浏览器自动化与轻量RPA设计实现现状](./WorkPal应用助理浏览器自动化与轻量RPA设计实现现状_2027-01-01.md)。
- WorkPal 契约：`.agents/agent-docs/specs/jiuwenswarm/genesis_workbench/S_01_read_only_execution.md`～`S_05_write_effect_recovery.md`。
- WorkPal 近期实现记录：`.agents/agent-docs/features/F_20270101_*.md`（页面观测、来源绑定、采集恢复、DOM 断点续采）。
