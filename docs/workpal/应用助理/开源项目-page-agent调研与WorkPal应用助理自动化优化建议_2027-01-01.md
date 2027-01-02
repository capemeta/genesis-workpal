---
title: page-agent 调研与 WorkPal 应用助理自动化优化建议
date: 2027-01-01
status: draft
author: caoshouling
author_email: 1046757614@qq.com
---

# page-agent 调研与 WorkPal 应用助理自动化优化建议

> **调研性质与研究草案，尚未评审、尚未实施。** 本文记录对开源项目 page-agent 的源码级调研结论，以及与 WorkPal 应用助理现有浏览器自动化 / 轻量 RPA 实现的客观对比和优化建议，供评审与拆分开发任务使用。
>
> **WorkPal 基线**：2027-01-01 工作区，Git HEAD `006b88e89`，实现口径见[《WorkPal 应用助理浏览器自动化与轻量 RPA 设计实现现状》](./WorkPal应用助理浏览器自动化与轻量RPA设计实现现状_2027-01-01.md)。
>
> **参考仓**：`D:/Work/workspace/python/ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent`，基线 commit `d8dd334`（`page-agent` 1.12.4，MIT 许可，Alibaba / SimonLuvRamen）。本文仅做只读源码阅读与**行为层借鉴**，不复制代码、不引入其运行时、扩展或 npm 依赖。
>
> **与既有设计的关系**：[可信执行架构优化设计](./应用助理浏览器自动化与可信执行架构优化设计_2026-12-26.md)（A～F 组，含 §C-3 加载更多/无限滚动/虚拟表格）、[操作结果核验与局部恢复优化设计](./应用助理操作结果核验与局部恢复优化设计_2026-12-28.md)（G-1～G-5）、[Skyvern 调研](./开源项目-Skyvern调研与WorkPal应用助理自动化优化建议_2027-01-01.md)、[Stagehand 调研](./开源项目-Stagehand调研与WorkPal应用助理自动化优化建议_2027-01-01.md)、[qz-browser-agent 调研](./开源项目-qz-browser-agent调研与WorkPal应用助理自动化优化建议_2027-01-01.md)、[workflow-use 调研](./开源项目-workflow-use调研与WorkPal应用助理自动化优化建议_2027-01-01.md)、[Midscene 调研](./开源项目-Midscene调研与WorkPal应用助理自动化优化建议_2027-01-01.md) 已覆盖分页形态、失败 episode、资产台账、受限决策协议、可验证等待、输出契约、探索沉淀等主线。本文**不重复这些主线**，只补充 page-agent 独有的增量：**页面内 DOM 文本感知与交互启发式、页内动作协议细节（富文本/滚动/事件序列）、探索循环的观测注入**；若与既有设计、[S_01～S_05 契约](../../../.agents/agent-docs/specs/jiuwenswarm/genesis_workbench/)或评审结论冲突，以后者为准。

---

## 1. 结论摘要

1. **page-agent 是"页面内嵌式轻量 GUI Agent"，与 WorkPal 不在同一复杂度层级，整体架构不值得照搬**。它没有独立后端、不走 CDP/Playwright，直接把 Agent 脚本注入页面：`flat DOM → 索引文本树 → 单步 LLM 决策（反思+动作）→ 页内 DOM 动作`。Monorepo 分包为 `core / llms / page-controller / ui`，另有可选扩展与 MCP 桥（[`packages/core`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/core/src/PageAgentCore.ts)、[`packages/page-controller`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/PageController.ts)）。规模约 1.3 万行非测试源码（core 1665、page-controller 3929、llms 816、ui 1028、extension 5131、mcp 239；7 个测试文件），默认 `maxSteps=40`，面向"给任意网页装一个 AI 操作员"的 SaaS Copilot 场景。
2. **它覆盖不了 WorkPal 的"稳定执行 / 数据准确 / 经验沉淀"目标**：没有确定性流程引擎（无循环、条件、分页、变量、批处理），没有写入安全（无账本、无审批票据、无业务回查、无试跑门禁），没有抽取契约与结构化输出（工具清单里 `extract_structured_data / upload_file / send_keys` 仍是 `@todo`，表格解析也被作者自己标注"useless"），没有自动化资产概念（扩展只把会话历史存 IndexedDB 导出 JSON，不是可回放/可回归的资产），循环保护仅停留在提示词（代码里 `@todo loop detection`）。**在 WorkPal 的定位上，page-agent 明显更弱**，这些优势与不变量不应因调研而改动。
3. **WorkPal 在感知-动作链上也有强于 page-agent 的地方**：强策略集合求交与歧义拦截、多点命中/遮挡判定、弹窗层级与固定列克隆处理、观测票据（`bindingId/seq/queryGeneration/documentGeneration`）、候选证据（`role/name/hitTest/occlusion/iconOnly/forgedRef/shadowRoot`）、`since_seq` 增量、执行遮罩、身份守卫与单一 CDP 所有者、抽取 `FieldReading` 真值/gap、Kleene 三值条件、分页连续性证明、桌面隔离。page-agent 的"整页可见即顶层"（默认 `viewportExpansion=-1` 时 `isTopElement` 直接返回 true，[`dom_tree/index.js:966`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/dom_tree/index.js#L966)）与只看 `offsetWidth/Height` 的可见性判断（[`:680`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/dom_tree/index.js#L680)）在政企复杂弹窗/遮挡页面下比 WorkPal 粗得多。
4. **page-agent 真正可借的增量集中在"页内感知与动作原语的细节"与"探索循环的小机制"，且数量有限**：
   - **富文本（contenteditable）输入协议**：`beforeinput + innerText + input → 验证 → execCommand delete/insertText 回退 → change/blur`，并显式声明 Monaco/CodeMirror/Draft.js 不可保证（[`actions.ts:139`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/actions.ts#L139)）。这正对 WorkPal 的真实缺口：v2.1 录制遇到 contenteditable 记 `unsupported` gap（[`workbench_recording.cjs:244`](../../../jiuwenswarm/channels/desktop/electron/workbench_recording.cjs#L244)）、`browser.fill` 对 contenteditable 返回 `FIELD_UNSUPPORTED`（[`workbench_automation_dom.cjs:1345`](../../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs#L1345)）、AI 预填的 richtext 仅做 `innerText` 赋值 + `input/change/blur`（[`workbench_views.cjs:2301`](../../../jiuwenswarm/channels/desktop/electron/workbench_views.cjs#L2301)）。
   - **真实组件库动作回归清单**：page-agent 有一份针对 AntD Select/Tree、Element Plus Select/Menu/DatePicker/Tree/Scrollbar、MUI Autocomplete、Radix Select、Quill、Bing 建议的交互回归清单（[`docs/agentic-testing/actions.md`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/docs/agentic-testing/actions.md)）。WorkPal 的测试边界是合成 DOM 夹具，这份清单可直接改造成 WorkPal 的动作层真实组件回归矩阵。
   - **交互元素识别启发式与嵌套裁剪**：computed `cursor` 集合、`aria-haspopup`/`role`/dropdown class、`isElementDistinctInteraction` 的父高亮子裁剪、React 根容器排除补丁（[`dom_tree/index.js:699`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/dom_tree/index.js#L699)、[`:1292`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/dom_tree/index.js#L1292)、[`patches/react.ts:4`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/patches/react.ts#L4)）。可作为 WorkPal 候选发现（`ACTION_NODE_SEL`、`interactiveSelector`）的"补充通道"参考，但不能直接替换现有选择器型策略。
   - **滚动容器检测与滚动距离原语**：`isScrollableElement` 的块级判定、`overflow auto/scroll`、`scrollbar-width/gutter` 信号、4px 阈值、四向滚动距离（[`dom_tree/index.js:488`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/dom_tree/index.js#L488)），以及 `scrollVertically` 的"向上找 ≤10 层可滚祖先、夹紧到最大滚动、返回是否到达顶/底"（[`actions.ts:273`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/actions.ts#L273)）。它是 12-26 设计 §C-3「无限滚动：识别实际滚动容器」与 Skyvern P0-1 分页形态扩展的**实现级参考**，不构成新方向。
   - **系统观测注入**：page-agent 把"累计等待过久 / URL 变化 + 0.5s 稳定 / 剩余步数 5 与 2 的警告"作为 `<sys>` 观察注入历史（[`PageAgentCore.ts:538`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/core/src/PageAgentCore.ts#L538)）；WorkPal 的 `ActionLoopGuard` 已返回 `hint`（停滞 3 次警告、周期 3 提示）但当前 `call_tool` 只处理 `block`、`hint` 被丢弃（[`browser_pool.py:825`](../../../jiuwenswarm/genesis_workbench/browser_pool.py#L825)），可借这个观测通道把 `hint` 变成模型可见的提示。
   - **动作序列细节**：完整 W3C pointer/mouse 事件顺序、命中点取元素内最深子节点、点击前 blur 上一个点击元素（[`actions.ts:44`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/actions.ts#L44)、[`:64`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/actions.ts#L64)），以及 `wait` 扣减"距上次树更新的已流逝时间"（[`tools/index.ts:54`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/core/src/tools/index.ts#L54)）。这些是**验证项**而非直接改动：WorkPal 的 `.click()` 路径更接近原生激活、避免合成事件双触发，贸然全局改派发语义风险大于收益；应先由回归夹具证伪再定向补丁。
5. **机制优秀但不适合 WorkPal，明确不借**：页面内 JS Agent 替代 Playwright MCP；浏览器扩展 + Hub WebSocket + MCP 外部驱动；`modelPatch`/`autoFixer`（WorkPal 经企业模型网关，`sanitize_gateway_chat_payload` 顶层白名单禁止 `thinking/reasoning_effort` 等参数，工具调用解析由框架负责，[`proxy.py:19`](../../../jiuwenswarm/genesis_models/proxy.py#L19)、[`:132`](../../../jiuwenswarm/genesis_models/proxy.py#L132)）；`transformPageContent` 脱敏钩子（WorkPal 的 `sanitizeCandidateForModel` / `PRIVATE_FIELDS` / `egress_policy` 更强）；`/llms.txt` 与页面指令注入；WeakMap 新元素标记（WorkPal 已有 `since_seq/seq/generation` 与更稳的观测票据）；`getPageInfo` 滚动提示（page-agent 因快照受视口限制才需要，WorkPal 快照已带屏外候选与整页 aria 树）；`SimulatorMask` 动画光标/遮罩穿透（WorkPal 执行遮罩已更完整，动画光标仅是可选的展示增强）；强制 MacroTool 三字段反思（DeepAgent 已有 ReAct，强制字段只增 token）；`execute_javascript` 工具（与 WorkPal 的 `guided_auto`/只读策略冲突）。
6. **经反思后的最终方案**：**P0 两项**——R-1「contenteditable 富文本全链路（录制→编译→执行→AI 预填→读回）」与 R-2「真实组件库动作回归夹具（含富文本、滚动容器、mousedown/focus 依赖控件）」；**P1 两项**——R-3「ActionLoopGuard `hint` 观测投递」与 R-4「滚动容器检测原语并入既有 C-3/Skyvern P0-1 工作包」；**观察项一项**——R-5「候选发现补充通道（cursor:pointer / aria-haspopup，带根容器排除与上限）」，默认不改主快照、先以夹具与真实站点指标评估；其余列为 P2/明确不借（§6 反思轮给出逐条保留/合并/撤回结论）。所有建议**不改变现行 v2.1 安全不变量与 ABI**，不引入新运行时依赖、不复制 page-agent 源码。

---

## 2. WorkPal 现状基线（与 page-agent 直接相关的切片）

完整基线见[现状文档](./WorkPal应用助理浏览器自动化与轻量RPA设计实现现状_2027-01-01.md)，此处只摘与本文对标相关的实现与边界。

### 2.1 三条执行链与安全底座

| 链 | 与 page-agent 对照的实现 | 对 page-agent 的强弱 |
|---|---|---|
| ① v2.1 确定性流程 | 12 个白名单 op、三值条件、多策略 `TargetLocator`、`UnifiedAutomationRunner`、`RowLedger`/`WriteContract`/确认票据/试跑门禁（[`automation_flow.py:51`](../../../jiuwenswarm/genesis_workbench/automation_flow.py#L51)、[`automation_runner.py:907`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L907)、[`:724`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L724)） | WorkPal 独有；page-agent 无对应物 |
| ② `wb-*` 编译型技能 | 14 原语、回放 0-LLM、有界 LLM 定位自愈、`transform.py` 权限隔离（[`validator.py:13`](../../../jiuwenswarm/genesis_automation/validator.py#L13)、[`mcp_executor.py:499`](../../../jiuwenswarm/genesis_automation/mcp_executor.py#L499)） | WorkPal 独有；page-agent 无技能资产 |
| ③ AI 探索（ReAct） | Playwright MCP 包装 + workbench 自定义工具、观测票据、`ObservedRecipe`+新鲜度、可调用流程（[`target_mcp_wrapper.cjs:1107`](../../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs#L1107)、[`observed_recipes.py:208`](../../../jiuwenswarm/genesis_workbench/observed_recipes.py#L208)、[`recipe_freshness.py:256`](../../../jiuwenswarm/genesis_workbench/recipe_freshness.py#L256)） | WorkPal 观察/防伪造/票据更强；page-agent 的页内文本快照更轻、更省 token |

写入安全、审计、抽取契约、三值条件、分页证明链、桌面安全模型均为 WorkPal 现有优势（见现状文档 §3、§6.2），本文不建议改动。

### 2.2 与本文直接相关的实现细节（实证）

- **确定性页内动作（`execAutomationStepDom`）**：[`workbench_automation_dom.cjs:487`](../../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs#L487)。
  - 定位：`locateByStrategies`（[`:663`](../../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs#L663)）对强策略集合求交、强策略冲突即 `ambiguous`；命中前多轮 `actionWaitMs` 重试；多点命中探测 `probeClickableHitTest`（[`:997`](../../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs#L997)）跳过宿主可信遮罩；`resolveEventTarget`（[`:978`](../../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs#L978)）仅做 ElementUI/AntD 子菜单标题特判。
  - 点击派发：`dispatchClick`（[`:1221`](../../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs#L1221)）对 `HTMLElement` 调 `.click()`；仅对非 `HTMLElement`（如 SVG）才派发 `pointerdown → mousedown → pointerup → mouseup → click` 五事件。**不派发** `pointerover/enter`、`mouseover/enter`、`focus`，也不 blur 上一次点击元素。
  - 填写：`browser.fill` 仅接受 `HTMLInputElement`（text/email/tel/search/url/number/date/time/datetime-local）与 `HTMLTextAreaElement`，**其他类型（包括 contenteditable）直接返回 `FIELD_UNSUPPORTED`**（[`:1345-1347`](../../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs#L1345)）；原生 setter + `input` + `change`，写后读回校验；`browser.select` 支持原生 `<select>` 与受控的 custom 弹层选择（需 `aria-controls/owns`、`data-value`、`aria-expanded=false` 等契约，等待弹层选项稳定与命中，[`:1342-1440`](../../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs#L1342)）。
  - 页内滚动：仅 `scrollIntoView({block:'center'})`（[`:1175`](../../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs#L1175)）与分页控件居中时的祖先滚动（`target_mcp_wrapper.cjs:4368+`），没有"滚动容器检测 + 滚动距离 + 到达边界"的通用原语。
- **录制与编译**：
  - `extractHint`（[`workbench_recording.cjs:73`](../../../jiuwenswarm/channels/desktop/electron/workbench_recording.cjs#L73)）只产出静态线索，不存输入值；
  - `input` 事件仅接受 `input,textarea`，contenteditable 的 `input` 直接记 `unsupported` gap（[`:244-248`](../../../jiuwenswarm/channels/desktop/electron/workbench_recording.cjs#L244)）；`change` 只处理 select/checkbox/radio；`click` 对 ElementUI/AntD 组件有大量白名单选择器（[`:185-215`](../../../jiuwenswarm/channels/desktop/electron/workbench_recording.cjs#L185)），说明政企系统组件适配是真实的持续工作量；
  - 编译：`input` → `browser.fill`（[`automation_flow.py:1868-1877`](../../../jiuwenswarm/genesis_workbench/automation_flow.py#L1868)）；v2.1 分页仅 `next_button`（[`:645-649`](../../../jiuwenswarm/genesis_workbench/automation_flow.py#L645)）。
- **AI 预填链（另一条独立路径）**：`applyFillPlan`（[`workbench_views.cjs:2154`](../../../jiuwenswarm/channels/desktop/electron/workbench_views.cjs#L2154)）把 `contenteditable/role=textbox` 识别为 `richtext` 字段并纳入白名单字段清单（[`:1763-1815`](../../../jiuwenswarm/channels/desktop/electron/workbench_views.cjs#L1763)），但写入仅是 `el.innerText = item.value; input; change; blur`（[`:2301-2307`](../../../jiuwenswarm/channels/desktop/electron/workbench_views.cjs#L2301)），随后 160ms 后比较 `innerText`（[`:2341-2349`](../../../jiuwenswarm/channels/desktop/electron/workbench_views.cjs#L2341)）。对依赖 `beforeinput`/选区/编辑器状态的富文本组件（TinyMCE、ProseMirror、部分 Quill/Slate 封装）没有回退与提交态校验；`undoLastFill` 也只是还原 `innerText`（[`:2473-2486`](../../../jiuwenswarm/channels/desktop/electron/workbench_views.cjs#L2473)）。
- **AI 探索观察面**：
  - `workbench_page_profile`（`inspectPageProfile`，带 `since_seq` 增量参数，[`target_mcp_wrapper.cjs:1107-1115`](../../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs#L1107)）与 `workbench_views.cjs:1874+` 的页面快照：`ACTION_NODE_SEL` 选择器清单（[`:1877`](../../../jiuwenswarm/channels/desktop/electron/workbench_views.cjs#L1877)）、弹窗优先采集（`DIALOG_SEL`，[`:1875`](../../../jiuwenswarm/channels/desktop/electron/workbench_views.cjs#L1875)）、视口/屏外双上限（视口 240、总量 `MAX_INTERACTIVE_ELEMENTS=80`，[`:51`](../../../jiuwenswarm/channels/desktop/electron/workbench_views.cjs#L51)）、`tier` 排序、`containerText`、`highRisk` 标注；
  - `observeElementEvidenceDom`（[`workbench_element_evidence.cjs:14`](../../../jiuwenswarm/channels/desktop/electron/workbench_element_evidence.cjs#L14)）：`interactiveSelector`（[`:307`](../../../jiuwenswarm/channels/desktop/electron/workbench_element_evidence.cjs#L307)）`a,button,input,textarea,select,[role=button/link/menuitem/tab],[onclick],li[class*=next/prev]`，`visitTree`（[`:314`](../../../jiuwenswarm/channels/desktop/electron/workbench_element_evidence.cjs#L314)）只遍历该集合与开放 shadowRoot，内部对嵌套 span/svg 做归并；证据字段含 `role/nameSource/iconOnly/forgedRefDetected/hitTest/region/priority`；
  - `workbench_observation.cjs` 观测票据与 `page_observation.py` 的 `PageReader/TargetObservation`（[`workbench_observation.cjs:24`](../../../jiuwenswarm/channels/desktop/electron/workbench_observation.cjs#L24)、[`page_observation.py:330`](../../../jiuwenswarm/genesis_workbench/page_observation.py#L330)），以及 `workbench_inspect_page` 可附带 `browser_snapshot`（截断 16000 字符，[`workbench_toolset.py:2854`](../../../jiuwenswarm/genesis_workbench/workbench_toolset.py#L2854)）。
- **探索循环守卫**：`ActionLoopGuard`（[`recovery_policy.py:322`](../../../jiuwenswarm/genesis_workbench/recovery_policy.py#L322)）检测停滞（3 次 hint / 5 次 block）、A-B-A-B 振荡、A-B-C 周期 3；`browser_pool.call_tool`（[`browser_pool.py:825-847`](../../../jiuwenswarm/genesis_workbench/browser_pool.py#L825)）只在 `block` 时返回错误，**`hint` 分支没有任何投递动作**。
- **模型网关**：`sanitize_gateway_chat_payload`（[`genesis_models/proxy.py:132`](../../../jiuwenswarm/genesis_models/proxy.py#L132)）按顶层白名单过滤字段（[`:19`](../../../jiuwenswarm/genesis_models/proxy.py#L19)，不含 `thinking/reasoning_effort`），收拢多条 system 消息、归一 `tool_choice`、`n=1`、`tools` 缺失时移除 `tool_choice/parallel_tool_calls`。
- **测试边界**：`tests/unit_tests/genesis_workbench/` 82 个文件、`tests/electron/` 70 个文件，以合成 DOM 夹具与模拟驱动为主，未覆盖真实组件库与真实站点（现状文档 §9.9）。

---

## 3. page-agent 调研结果

行号基于参考仓 commit `d8dd334`，路径相对 page-agent 仓根；迁移时按符号检索。

### 3.1 定位、架构与模块边界

- **定位**：README 明确"页面内嵌式 GUI Agent（The GUI Agent Living in Your Webpage）"，为网站开发者提供页面内 Copilot；不依赖扩展/Python/无头浏览器；纯文本 DOM 操作，不用截图与多模态；由 [browser-use](https://github.com/browser-use/browser-use) 移植 DOM 提取与提示词（README 致谢）。
- **包结构**（[`package.json`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/package.json)、[`AGENTS.md`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/AGENTS.md)）：
  - `@page-agent/core`：`PageAgentCore`（无 UI 的 Agent 循环，[`PageAgentCore.ts:61`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/core/src/PageAgentCore.ts#L61)）+ 内部工具表（[`tools/index.ts:36`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/core/src/tools/index.ts#L36)）；
  - `@page-agent/page-controller`：`PageController`、`actions.ts`、`dom/dom_tree/index.js`（1745 行，browser-use 移植）、`mask/SimulatorMask`、`patches/react`；**显式不依赖 LLM**（[`PageController.ts:1`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/PageController.ts#L1)）；
  - `@page-agent/llms`：`LLM` 封装 + 重试 + `OpenAIClient`（OpenAI 兼容 `/chat/completions`，[`OpenAIClient.ts:20`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/llms/src/OpenAIClient.ts#L20)）；
  - `@page-agent/ui`：Panel + i18n，通过 `PanelAgentAdapter` 与 Agent 解耦；
  - `extension`：WXT + React 的 Chrome 扩展（多标签 `MultiPageAgent`、`TabsController`、`RemotePageController`、side panel / hub）；
  - `mcp`：Node MCP stdio server + localhost HTTP/WS 桥（`hub-bridge.js`），让 Claude/Copilot 等外部客户端驱动扩展里的 hub 标签。
- **信息流模型**（`PageAgentCore` 文档注释，[`:31-60`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/core/src/PageAgentCore.ts#L31)）：
  - **history**（持久、属于 Agent 记忆、进入后续 LLM 上下文）：`step / observation / user_takeover / retry / error`；
  - **activity**（瞬态、只喂 UI）：`thinking / executing / executed / retrying / error`；
  - 事件：`statuschange / historychange / activity / dispose`。
- **工程原则**（AGENTS.md 末句）："Traceability and predictability is more important than success rate." 与 WorkPal 的证据优先哲学一致。
- **体量与测试**：7 个单元测试文件（`PageAgentCore.test.ts`、`OpenAIClient.test.ts`、`index.test.ts`、`PageController.test.ts`、`TabsController.test.ts` 等），以 LLM 生命周期/停止/并发/响应修复为主；无 E2E，另有面向 computer-use/vision 的人工交互检查清单 `docs/agentic-testing`。

### 3.2 Agent 循环、反思协议与观测注入

- **主循环**（`execute`，[`PageAgentCore.ts:210`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/core/src/PageAgentCore.ts#L210)）：
  1. `getBrowserState()` 刷新 DOM 树并取简化文本（[`:268`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/core/src/PageAgentCore.ts#L268)）；
  2. 组装 `system_prompt` + `user_prompt`（`<instructions>`、`<agent_state>`、`<agent_history>`、`<browser_state>`，[`:579`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/core/src/PageAgentCore.ts#L579)）；
  3. 调用 LLM，强制 `tool_choice = AgentOutput`（[`:285`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/core/src/PageAgentCore.ts#L285)）；
  4. `MacroTool` 执行单个动作并返回；`done` 动作结束任务，`success/data` 作为 `ExecutionResult`。
- **反思前置（reflection-before-action）**：所有工具被合并为一个 `AgentOutput` macro tool，输入 Schema 为 `{ evaluation_previous_goal, memory, next_goal, action: union }`（[`:386-470`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/core/src/PageAgentCore.ts#L386)）；即使某步无思考，也必须填 `action`。历史 `<step_N>` 只回灌 `Evaluation of Previous Step / Memory / Next Goal / Action Results`（[`:609-631`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/core/src/PageAgentCore.ts#L609)）。
- **系统观测注入** `#handleObservations`（[`:538-577`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/core/src/PageAgentCore.ts#L538)）：
  - 累计 `wait` 时间 ≥3s → 注入"不要无理由继续等待"；
  - URL 变化 → 注入 `Page navigated to → URL` 并额外等 0.5s；
  - 剩余步数 =5 / =2 → 注入收尾警告；
  - observation 统一进入 `history` 并出现在下一轮 `<sys>` 中。
- **失败与错误边界**：
  - `error` 事件**不进入** LLM 上下文（注释：避免瞬时错误污染推理，[`:625-628`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/core/src/PageAgentCore.ts#L625)），只给 Panel 渲染；
  - LLM 重试通过 `withRetry`（[`llms/index.ts:58`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/llms/src/index.ts#L58)），`AbortError` 与不可重试 `InvokeError` 直接抛出；重试会产生 `retry` 历史事件。
- **取消与生命周期**：
  - `stop()` 触发 `AbortController` 并**等待运行 Promise 完全 settled**（[`:200-204`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/core/src/PageAgentCore.ts#L200)），测试覆盖 `stop/dispose/concurrent/retry`（[`PageAgentCore.test.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/core/src/PageAgentCore.test.ts)）；
  - `AbortSignal` 传递到 fetch、`waitFor`、工具 `ctx.signal`；工具返回后再 `throwIfAborted()` 强制取消（[`:440-442`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/core/src/PageAgentCore.ts#L440)）；
  - 并发保护：`status === 'running'` 时再 `execute` 直接抛错；`dispose` 后禁止执行（[`:212-213`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/core/src/PageAgentCore.ts#L212)）。
- **提示词**（[`system_prompt.md`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/core/src/prompts/system_prompt.md)）：只允许操作带 `[index]` 的元素、不跳出当前页、不点 `target=_blank`、同一动作不重复超过 3 次、明确"允许失败/用户可能错了/不要硬试"、`done` 必须单独调用；`*[index]` 表示本步新出现。语言设置可替换；支持 `instructions.system / getPageInstructions(url) / 实验性 llms.txt`（[`:492-531`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/core/src/PageAgentCore.ts#L492)）与 `transformPageContent` 后置脱敏钩子（[`types.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/core/src/types.ts)）。
- **内置工具**（[`tools/index.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/core/src/tools/index.ts)）：`done / wait / ask_user / click_element_by_index / input_text / select_dropdown_option / scroll / scroll_horizontally / execute_javascript`（默认移除，需 `experimentalScriptExecutionTool`，[`:144-146`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/core/src/PageAgentCore.ts#L144)）；文件末尾明确 `@todo send_keys / upload_file / extract_structured_data`，表格解析标注"useless"（[`:162-165`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/core/src/tools/index.ts#L162)）。
- **`wait` 的耗时扣减**（[`:54-72`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/core/src/tools/index.ts#L54)）：向 PageController 取 `lastTimeUpdate`（上次树更新时间），`actualWait = max(0, seconds - 已流逝)`，返回实际等待秒数；避免模型"模型思考 2 秒 + 再等 3 秒"的重复等待。

### 3.3 感知层：flat DOM → 索引文本树

#### 3.3.1 提取流水线

1. `getFlatTree(config)`（[`dom/index.ts:57`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/index.ts#L57)）调用 browser-use 移植的 `domTree(...)`（[`dom_tree/index.js`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/dom_tree/index.js)），得到 `{ rootId, map }` 扁平节点表，节点含 `tagName/attributes/isVisible/isTopElement/isInteractive/isInViewport/highlightIndex/shadowRoot/ref/extra`。
2. `flatTreeToString`（[`:193`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/index.ts#L193)）把扁树转成带 `[index]` 与缩进的紧凑文本；`getSelectorMap` 产出 `index → InteractiveElementDomNode`；`updateTree` 重建 `selectorMap` 与 `elementTextMap`（[`PageController.ts:174`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/PageController.ts#L174)）。
3. `getBrowserState()` 返回 `{ url, title, header, content, footer }`，header/footer 带页面尺寸与滚动位置提示（`pixels_above/below`、`pages_above/below`、"scroll to see more"，[`PageController.ts:129-165`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/PageController.ts#L129)）。

#### 3.3.2 交互元素识别（`isInteractiveElement`，[`dom_tree/index.js:699`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/dom_tree/index.js#L699)）

- 黑/白名单优先（`interactiveBlacklist` / `interactiveWhitelist` 直接短路，[`:707-712`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/dom_tree/index.js#L707)）。
- **computed `cursor` 启发式**：约 30 个交互光标（`pointer/move/text/grab/...`）即判可交互（"what actually worked best was just combining most things with computed cursor style"，[`:714-780`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/dom_tree/index.js#L714)）；反向排除 `not-allowed/no-drop/wait/progress/initial/inherit`。注意它把 `text` 光标也算交互，可能引入大量噪声元素。
- 原生交互标签（`a/button/input/select/textarea/details/summary/label/option/optgroup/fieldset/legend`）排除 `disabled/readonly/inert` 与非交互光标（[`:782-835`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/dom_tree/index.js#L782)）。
- `contenteditable`、`class` 含 `button/dropdown-toggle`、`data-index`、`data-toggle="dropdown"`、`aria-haspopup="true"`（[`:839-860`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/dom_tree/index.js#L839)）。
- ARIA role 集合（button/menu/menuitem/menuitemradio/menuitemcheckbox/radio/checkbox/tab/switch/slider/spinbutton/combobox/searchbox/textbox/listbox/option/scrollbar，[`:855-890`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/dom_tree/index.js#L855)）。
- 事件监听探测：`getEventListeners` / `getEventListenersForNode` 仅 Chrome DevTools/CDP 上下文可用，页面内通常不可用，实际退化为 `onclick/onmousedown/...` 属性检查（[`:895-945`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/dom_tree/index.js#L895)）——**文档化启发式中，这条在纯页面上下文效用有限**。
- 可滚动元素也算交互（`isScrollableElement(element)` 为真则 `return true`，[`:950-958`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/dom_tree/index.js#L950)）。

#### 3.3.3 嵌套裁剪、React 根补丁与忽略标记

- `isElementDistinctInteraction`（[`:1292-1390`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/dom_tree/index.js#L1292)）：父元素已被高亮时，只有"独立交互"的子元素才另给索引：`iframe`、独立标签/role、`contenteditable`、`data-testid/data-cy/data-test`、`onclick`、交互 ARIA 属性、事件监听、启发式交互（`isHeuristicallyInteractive`，[`:1248`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/dom_tree/index.js#L1248)：可见子节点 + 位于 `button/a/[role=button]/.menu/.dropdown/.list/.toolbar` 容器 + 非 `body` 直接子级）、**可滚动容器永远独立**（[`:1388-1391`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/dom_tree/index.js#L1388)），否则不重复编号。
- `handleHighlighting`（[`:1420`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/dom_tree/index.js#L1420)）分配 `highlightIndex`；`viewportExpansion` 为 `-1`（默认）时所有可交互元素都编号、且不检查遮挡；正数时只给视口扩展范围内的元素编号。
- **React 根容器补丁**（[`patches/react.ts:4-12`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/patches/react.ts#L4)）：把 `[data-reactroot] / [data-reactid] / #root / #app / [id^=root-] / [id^=app-]` 等标记为 `data-page-agent-not-interactive="true"`，避免 React 17+ 在根容器挂事件导致的误判。
- 节点忽略：`data-page-agent-ignore="true"` / `data-browser-use-ignore="true"` 整棵子树跳过，`aria-hidden="true"` 子树跳过，`<svg>/<script>/<style>/<link>/<meta>/<noscript>/<template>` 拒绝，空 `<a>` 且无尺寸/无子节点跳过（`buildDomTree`，[`:1472-1745`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/dom_tree/index.js#L1472)、`isElementAccepted` [`:643`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/dom_tree/index.js#L643)）。
- iframe：仅同源可读（`contentDocument || contentWindow.document`，try/catch），递归 `buildDomTree(child, node)`（[`:1671-1685`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/dom_tree/index.js#L1671)）；shadow DOM 仅 open（[`:1699-1708`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/dom_tree/index.js#L1699)）；富文本编辑器额外对 TinyMCE 容器做特殊遍历（`:1685-1698`）。
- 性能与缓存：`DOM_CACHE` 用 WeakMap 缓存 `getBoundingClientRect / getComputedStyle / getClientRects`，一次提取结束清空（[`:60-120`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/dom_tree/index.js#L60)）。
- **可见性/顶层判定较粗**：`isElementVisible` 仅 `offsetWidth>0 && offsetHeight>0 && visibility!=='hidden' && display!=='none'`（[`:680-688`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/dom_tree/index.js#L680)），不看 `opacity:0`、`hidden`、clip；`isTopElement` 在 `viewportExpansion===-1` 时直接 `return true`（[`:966-971`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/dom_tree/index.js#L966)），否则才用 `elementFromPoint` 采样（含 shadowRoot 与 iframe 分支）。

#### 3.3.4 简化文本格式与压缩规则（`flatTreeToString`，[`dom/index.ts:193-463`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/index.ts#L193)）

- 行格式：`缩进*?[index]<tag attr=value ...>文本 />`；缩进表示父子；`*` 表示新出现元素（[`:378-380`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/index.ts#L378)）。
- 默认包含属性清单（`title/type/checked/name/role/value/placeholder/alt/aria-label/aria-expanded/data-state/aria-checked/id/for/target/aria-haspopup/aria-controls/aria-owns/contenteditable` 等，[`:198-227`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/index.ts#L198)），支持 `includeAttributes` glob 匹配（`matchAttributes`，[`:125-148`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/index.ts#L125)）。
- 去重/压缩：值长度 >5 的属性出现重复值时只保留第一次（[`:332-352`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/index.ts#L332)）；`role === tagName` 删除；`aria-label/placeholder/title` 与文本相同删除（[`:354-368`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/index.ts#L354)）；属性值按 20 字符截断（[`:372`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/index.ts#L372)）。
- 可滚动元素附加 `data-scrollable="left=.., top=.., right=.., bottom=.."`（来自 `extra.scrollData`，[`:390-402`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/index.ts#L390)）。
- 文本归属：交互元素收集"下一个可点击元素之前"的文本（`getAllTextTillNextClickableElement`，[`:466`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/index.ts#L466)），避免重复；可选保留语义地标标签 `nav/menu/header/footer/aside/dialog`（`keepSemanticTags`，[`:40-50`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/index.ts#L40)、[`:420-441`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/index.ts#L420)）。
- 新元素标记实现较粗：用 `WeakMap<HTMLElement, string>` 只按"是否见过该 DOM 节点对象"标记 `isNew`（[`:97-108`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/index.ts#L97)），代码注释自认"先简单做"，browser-use 用位置+属性 hash 更稳；它不能处理"元素被删除后重新添加/页面卸载重挂"。

#### 3.3.5 滚动容器检测（`isScrollableElement`，[`dom_tree/index.js:488-555`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/dom_tree/index.js#L488)）

- 只检 block 级（`display` 非 `inline/inline-block`）；
- `overflowX/Y ∈ {auto, scroll}`，或 `scrollbar-width/scrollbar-gutter` 非 `auto`（"滚动意图信号"，即使 `overflow:hidden`）；
- `scrollWidth - clientWidth` / `scrollHeight - clientHeight` 均 <4px 视为不可滚；
- 计算四向剩余距离 `{top: scrollTop, left: scrollLeft, right: scrollWidth - clientWidth - scrollLeft, bottom: scrollHeight - clientHeight - scrollTop}`，写入 `extra.scrollable/scrollData`，供文本格式标注与 `scroll(index=...)` 使用。

### 3.4 动作层

- **按索引取活元素**（[`actions.ts:23-42`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/actions.ts#L23)）：从 `selectorMap` 取 `ref`（直接持有 DOM 节点），不是按 CSS 重新查询；节点被卸载即抛错（不会静默解析到"看起来一样"的新元素）。`assertIndexed` 要求先 `updateTree` 才能动作（[`PageController.ts:235`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/PageController.ts#L235)）；动作失败返回 `{success:false, message}` 文本给模型（[`:244-313`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/PageController.ts#L244)）。
- **点击协议**（`clickElement`，[`actions.ts:64-126`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/actions.ts#L64)）：
  1. `blurLastClickedElement()`：对上次点击元素派发 `pointerout/pointerleave/mouseout/mouseleave` 并 `blur()`（[`:44-55`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/actions.ts#L44)）——处理建议浮层/自动补全残留；
  2. `scrollIntoViewIfNeeded`（优先 `scrollIntoViewIfNeeded()`，否则 `scrollIntoView({block:'center'})`）；若在 iframe 内，也滚动 iframe 自身；
  3. 取中心点，触发模拟光标移动（mask 事件，`waitFor(0.3)`）；
  4. **命中测试取元素内最深子节点**：临时 `enablePassThrough()` 让遮罩不拦截 `elementFromPoint` 后取 `hitTarget`，若在点击元素内则作为事件目标（[`:86-91`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/actions.ts#L86)）；
  5. 按 W3C 顺序派发：`pointerover → pointerenter → mouseover → mouseenter → pointerdown → mousedown → focus(原元素) → pointerup → mouseup → click()`，随后 `waitFor(0.2)`（[`:93-125`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/actions.ts#L93)）。
- **输入协议**（`inputTextElement`，[`:131-230`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/actions.ts#L131)）：
  - 先 `clickElement(element)` 聚焦；
  - 普通 `input/textarea`：从元素自身原型取 `value` 的 native setter 调用（iframe 安全，[`utils/index.ts:39-43`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/utils/index.ts#L39)），派发 `input`；`waitFor(0.1)`。**注意它没有写后读回校验**。
  - **contenteditable**（[`:139-219`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/actions.ts#L139)）：
    - Plan A：派发 `beforeinput(deleteContent)`，若未被 `preventDefault` 则 `innerText=''` + `input`；再派发 `beforeinput(insertText, data=text)`，未被取消则 `innerText=text` + `input`；
    - 验证 `innerText.trim() === text.trim()`；
    - Plan B（仅 Plan A 失败）：`focus` → 全选内容 → `execCommand('delete')` → `execCommand('insertText', false, text)`；
    - 末尾派发 `change` 并 `blur()`；
    - 注释说明已知边界：React contenteditable、Quill 可用；Slate.js 等忽略合成事件；**Monaco/CodeMirror 无通用方案**；Draft.js 无响应且已停止维护。
- **下拉**（`selectOptionElement`，[`:236-252`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/actions.ts#L236)）：只支持原生 `<select>`，按 option 文本精确匹配后设 `value` + `change`；作者注释"browser-use 版本很复杂、支持 menu 标签，需跟进"——**远弱于 WorkPal 的 custom 弹层选择契约**。
- **滚动**（`scrollVertically`，[`:273-415`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/actions.ts#L273)）：
  - 带 `index` 时：从目标元素向上最多 10 层找 `overflow auto/scroll/overlay` 或 `scrollbar-width/gutter` 非 auto 且可滚的祖先，滚动量取 `dy/3` 并夹紧到 `[0, maxScroll]`，返回 `Scrolled container (TAG) by Npx` 或 `No scrollable container found`；
  - 无 `index` 时：从 `document.activeElement` 向上找，找不到退化为 `document.querySelectorAll('*')` 全页找（作者已标 `@deprecated`，建议模型用带索引的滚动）；页面滚动返回到达底/顶提示；容器滚动用 `scrollBy({behavior:'smooth'})`。
  - `scrollHorizontally` 同构（[`:417-552`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/actions.ts#L417)）。
- **执行 JS**（[`PageController.ts:383-398`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/PageController.ts#L383)）：`eval('(async (signal) => { ... })')`，向脚本暴露 `signal`；默认不在工具集启用。
- **遮罩与视觉反馈**（`SimulatorMask`，[`SimulatorMask.ts:8-112`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/mask/SimulatorMask.ts#L8)）：全屏 wrapper 拦截 click/mousedown/mousemove/wheel/keydown 等事件（stopPropagation+preventDefault），内嵌动画 AI 光标（requestAnimationFrame 缓动）与点击涟漪；监听 `PageAgent::MovePointerTo / ClickPointer / EnablePassThrough / DisablePassThrough` 自定义事件；通过 `ai-motion` 做亮/暗色遮罩动画；`updateTree` 期间临时 `pointerEvents='none'` 绕过遮罩取 DOM（[`PageController.ts:180-214`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/PageController.ts#L180)）。

### 3.5 LLM 适配层（`@page-agent/llms`）

- **工具 Schema**：Zod v4 `z.toJSONSchema(..., {target:'openapi-3.0'})` 转 OpenAI function tools（[`utils.ts:14-24`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/llms/src/utils.ts#L14)）；请求固定 `parallel_tool_calls: false`、`tool_choice: 'required'` 或具名 `{type:'function', function:{name}}`（[`OpenAIClient.ts:42-53`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/llms/src/OpenAIClient.ts#L42)），支持 `disableNamedToolChoice`（某些模型不认对象形式 tool_choice）。
- **错误分类与重试**（[`errors.ts:6-45`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/llms/src/errors.ts#L6)）：`NETWORK_ERROR/RATE_LIMIT/SERVER_ERROR/NO_TOOL_CALL/INVALID_TOOL_ARGS/TOOL_EXECUTION_ERROR/INVALID_RESPONSE/INVALID_SCHEMA/UNKNOWN` 可重试；`CONFIG_ERROR/AUTH_ERROR/CONTEXT_LENGTH/CONTENT_FILTER` 不可重试；`withRetry` 固定 100ms 退避，不尊重服务器 `Retry-After`（[`index.ts:58-81`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/llms/src/index.ts#L58)）。
- **响应校验**：检查 `finish_reason`（`length`→`CONTEXT_LENGTH`、`content_filter`→`CONTENT_FILTER`，[`OpenAIClient.ts:147-174`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/llms/src/OpenAIClient.ts#L147)），`normalizeResponse` 之后解析 JSON、按工具 schema `safeParse`，失败抛 `INVALID_TOOL_ARGS` 触发整次 LLM 重试（[`:176-235`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/llms/src/OpenAIClient.ts#L176)）；工具执行异常转 `TOOL_EXECUTION_ERROR`。
- **`autoFixer.normalizeResponse`**（[`autoFixer.ts:21-121`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/core/src/utils/autoFixer.ts#L21)）：应对模型不按 `tool_calls` 返回的常见畸形——内容里嵌 JSON、外层再包 `name/arguments` 或 `{type:'function'}`、双层字符串化、缺 `action` 降级 `wait`、单字段工具传原始值（如 `{"click_element_by_index": 2}` → `{"index":2}`），并用 `validateAction` 给出比 union schema 可读性更好的错误（[`:130-168`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/core/src/utils/autoFixer.ts#L130)）。
- **按厂商/模型的请求补丁 `modelPatch`**（[`utils.ts:41-225`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/llms/src/utils.ts#L41)）：`qwen*` 关 thinking、部分调高温度；`deepseek*` 关 thinking 并删 `tool_choice`；`gpt-5.1/5.2` `reasoning_effort=none`、`gpt-5` `minimal`、`chat-latest` 删 reasoning/temperature；`claude` 关 thinking 并把 `tool_choice` 转成 `{type:'any'}/{type:'tool',name}`；`gemini/glm/kimi/minimax/grok/hunyuan` 各有分支；OpenRouter 转 `reasoning` 对象；`normalizeModelName` 统一 `provider/model_x.y` 形态。这是**针对多模型实测踩坑的兼容层**，不是抽象架构。
- **上下文**：`messages` 只保留 system + 单条 user 提示（`<agent_state>/<agent_history>/<browser_state>` 全塞在 user 消息里，历史不裁剪、不做 token 预算，[`PageAgentCore.ts:273-276`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/core/src/PageAgentCore.ts#L273)、[`:579-647`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/core/src/PageAgentCore.ts#L579)）；超长页面只能靠用户 `transformPageContent` 自行裁剪。

### 3.6 多标签与扩展/MCP 桥（与 WorkPal 关系不大）

- `MultiPageAgent`（[`MultiPageAgent.ts:24`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/extension/src/agent/MultiPageAgent.ts#L24)）继承 core，替换 `RemotePageController` 与三个 tab 工具（`open_new_tab / switch_to_tab / close_tab`，[`tabTools.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/extension/src/agent/tabTools.ts)）；
- `TabsController`（[`:38`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/extension/src/agent/TabsController.ts#L38)）管理初始标签、`includeInitialTab`/`experimentalIncludeAllTabs`、标签组、`summarizeTabs` 注入 `browserState.header`（[`RemotePageController.ts:58-87`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/extension/src/agent/RemotePageController.ts#L58)）；
- 遮罩由 content script 每 500ms 轮询 `chrome.storage` 的 `isAgentRunning/agentHeartbeat/currentTabId` 决定是否显示（[`RemotePageController.content.ts:36-66`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/extension/src/agent/RemotePageController.content.ts#L36)）；side panel 关闭时靠 1s 心跳兜底（[`MultiPageAgent.ts:52-88`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/extension/src/agent/MultiPageAgent.ts#L52)）；
- 页面 JS 调用扩展 API 需 `localStorage` 与扩展 `chrome.storage` 的双端 token 相等（[`content.ts:17-28`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/extension/src/entrypoints/content.ts#L17)）；
- MCP：stdio server 暴露 `execute_task/get_status/stop_task`（[`mcp/src/index.js`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/mcp/src/index.js)），通过 localhost HTTP+WS 桥到扩展 hub 标签（`hub-ws.ts` 协议仅 `execute/stop → ready/result/error`，[`extension/src/entrypoints/hub/hub-ws.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/extension/src/entrypoints/hub/hub-ws.ts)）。
- 会话历史：扩展用 IndexedDB 存 `{task, history, status, createdAt}` 并可导出 JSON（[`lib/db.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/extension/src/lib/db.ts)、[`lib/history-export.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/extension/src/lib/history-export.ts)），**没有**可回放步骤、选择器资产、回归验证或健康度。

### 3.7 测试与评测实践

- 单元测试集中在生命周期/停止/并发/响应修复（`PageAgentCore.test.ts`、`OpenAIClient.test.ts`、`index.test.ts`），强调"不要写实现翻译式测试"（AGENTS.md Testing）。
- **`docs/agentic-testing/actions.md`** 是一份真实站点/组件库的动作回归清单：Bing 建议保留焦点、AntD Select 搜索可选、Element Plus Select clearable/disabled、Element Plus Menu 子菜单、AntD Tree、Element Plus DatePicker 区间、Quill 富文本替换/清空/重输/失焦重编辑、Element Plus Scrollbar 双向滚动、MUI Autocomplete 受控输入、Radix Select 重开；执行说明要求通过构建产物直接调用导出 action 函数、用 computer-use 做 setup、用 vision 验证 UI，并记录 revision/case/status/evidence 与上一版对比。**没有自动化入口**，但清单本身很有参考价值。

### 3.8 强项

1. **极低集成门槛与模块边界清晰**：整包注入页面即可用，无后端/无 CDP；`page-controller` 完全独立于 LLM，`ui` 通过 adapter 解耦，`llms` 可换客户端、可注自定义 `customFetch`。
2. **紧凑文本感知 + 明确索引协议**：`[index]<tag attrs>text` + 缩进，属性去重/截断/去语义重复，模型只需引用数字；`*[n]` 新元素、`data-scrollable` 距离、语义地标可选保留，都是省 token 的实用细节。
3. **交互启发式覆盖面广**：computed cursor、ARIA role、dropdown class、`aria-haspopup`、嵌套独立交互裁剪、开放 shadow DOM、同源 iframe、TinyMCE、React 根容器排除、`data-page-agent-ignore` 忽略标记；对陌生页面"找得到可点元素"有实战价值。
4. **contenteditable 输入协议考虑到了真实编辑器**：`beforeinput`+`input` 合成 → 自验证 → `execCommand` 回退 → change/blur，并明确列出不支持编辑器；这是全仓对 WorkPal 最有直接借鉴意义的片段。
5. **动作地址用活 DOM 引用**：索引表保存节点引用而非选择器，元素卸载即失败，不会把动作落到"同选择器的另一个新元素"；对外只暴露一个 `AgentOutput` 宏工具，强制反思三字段 + 单动作，历史/活动分离。
6. **系统观测注入**：把确定性信号（等待累计、URL 变化、剩余步数）作为 `<sys>` 注入而不是等模型自己发现，小而有效。
7. **生命周期与取消语义严谨**：`stop()` 等 run 完全 settled、工具后强校验 abort、`AbortError` 不重试、并发执行保护、`dispose` 后禁止执行，并有对应单测。
8. **多模型兼容补丁有实战细节**：`modelPatch` 对 thinking/tool_choice/温度/推理力度的按厂商处理（按模型名归一），`autoFixer` 对畸形 tool_calls 的修复与可读错误。

### 3.9 弱项与不适配 WorkPal 目标之处

1. **无流程/RPA 能力**：只有最多 40 步的单步 ReAct；无循环、条件、变量、批处理、分页抽象、断点续跑、幂等、账本、审批、回查。无法承载"稳定执行 + 批次批量 + 异常恢复"。
2. **数据抽取与准确性几乎没有**：任务终态只有 `done(text, success)`，没有结构化输出 schema、无类型/精度/唯一键校验、无表格解析（作者自注 `scroll_horizontally` "Tables need a dedicated parser. This tool is useless"）、`extract_structured_data` 仍是 `@todo`。
3. **写入无安全设计**：点击/输入无派发前确认、无审批、无回读校验（仅 contenteditable 自验；普通 input 不校验）、无未知结果语义、无幂等；`done` 是否成功由模型自述 `success` 决定。
4. **循环/停滞保护只在提示词**：`@todo loop detection`（[`PageAgentCore.ts:535`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/core/src/PageAgentCore.ts#L535)），无代码级守卫；无重试/恢复预算。
5. **感知鲁棒性有限**：默认 `viewportExpansion=-1` 下 `isTopElement` 恒真，被弹窗遮挡、透明层盖住、离屏重复元素都会进入列表；可见性不看 opacity/clip；`cursor:text` 算交互易产生噪声；事件监听探测在页面上下文基本不可用；新元素靠 WeakMap 节点身份，重挂/卸载后判断失真；无 token/字符预算，整页 DOM 可能撑爆上下文。
6. **覆盖范围窄**：单页 SPA 为设计中心（扩展才有多标签）；iframe 仅同源；shadow DOM 仅 open；无 upload/download/dialog/network 观察/跨域 iframe/坐标或视觉兜底/截图；`select` 只支持原生；无 `send_keys`；`execute_javascript` 默认关闭且是高危逃逸口。
7. **同步靠固定等待**：`stepDelay 0.4s`、`waitFor(0.1~0.3s)`、远程点击后硬等 1s、URL 变化等 0.5s；无条件等待、无网络空闲、无 DOM 稳定判定、无独立验收；`wait` 扣减只是小修小补。
8. **测试与工程化偏薄**：无 E2E，核心动作交互靠人工 computer-use 清单；LLM 重试固定 100ms、无 `Retry-After`；`modelPatch` 以模型名硬编码，维护成本高；对大型页面的一次性 `getComputedStyle/getBoundingClientRect` 遍历没有增量/预算控制。
9. **安全能力弱**：仅靠提示词 + 元素黑/白名单 + 简单 `transformPageContent` 正则钩子；无身份守卫、无租约、无凭据零出站、无审计账本、无外发分区；扩展授权仅双端 token 相等，MCP 桥无版本校验（代码 TODO），页面可就地发起任意任务。

### 3.10 值得精读的局部源码片段

| 片段 | 位置 | 可借鉴点 |
|---|---|---|
| contenteditable 输入 Plan A/Plan B + 验证 | [`actions.ts:131-230`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/actions.ts#L131) | beforeinput/input 合成→验证→execCommand 回退→change/blur；明确不支持编辑器清单 |
| 点击完整 W3C 序列 + 最深层命中 + blur 上一个 | [`actions.ts:44-126`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/actions.ts#L44) | 事件顺序、`elementFromPoint` 取子目标、浮层残留处理；仅作回归验证项 |
| 滚动容器检测与滚动距离 | [`dom_tree/index.js:488-555`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/dom_tree/index.js#L488) | block 判定、overflow/scrollbar-gutter 信号、4px 阈值、四向距离 |
| 祖先滚动查找与边界返回 | [`actions.ts:273-415`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/actions.ts#L273) | ≤10 层 ancestor 查找、滚动量夹紧、到达顶/底消息 |
| 交互识别与嵌套 distinct 裁剪 | [`dom_tree/index.js:699-960`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/dom_tree/index.js#L699)、[`:1248-1390`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/dom_tree/index.js#L1248) | cursor/aria-haspopup/class 补充信号、父高亮后仅独立交互另编号、滚动容器独立 |
| React 根容器补丁 | [`patches/react.ts:4-12`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/patches/react.ts#L4) | 若引入 cursor/事件启发式，先排除 `#root/#app/[data-reactroot]` 整页容器 |
| 文本快照压缩规则 | [`dom/index.ts:193-463`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/index.ts#L193) | 属性 glob、重复值去重、role==tag 删除、与文本重复的 aria-label/placeholder/title 删除、20 字符截断 |
| 系统观测注入 | [`PageAgentCore.ts:538-577`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/core/src/PageAgentCore.ts#L538) | 把确定性提示以观察形式喂给模型（等待/URL/剩余预算） |
| 停止/并发/取消语义 | [`PageAgentCore.ts:200-375`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/core/src/PageAgentCore.ts#L200) | stop 等 settled、工具后强校验 abort、错误事件不污染上下文 |
| `wait` 扣减已流逝时间 | [`tools/index.ts:54-72`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/core/src/tools/index.ts#L54) | 固定等待与模型耗时的去重小技巧 |
| 真实组件库动作回归清单 | [`docs/agentic-testing/actions.md`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/docs/agentic-testing/actions.md) | AntD/Element Plus/MUI/Radix/Quill/Scrollbar 组件用例清单 |
| 按厂商模型参数补丁 | [`llms/utils.ts:41-225`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/llms/src/utils.ts#L41) | 多模型兼容踩坑清单（WorkPal 网关路径不适用，见 §5.8） |
| 响应畸形修复 | [`core/utils/autoFixer.ts:21-168`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/core/src/utils/autoFixer.ts#L21) | 工具调用容错与可读错误（仅记录，不引入） |

---

## 4. 逐项对比：谁更强

| 维度 | page-agent | WorkPal 现状 | 结论 |
|---|---|---|---|
| 自主探索（找元素、操作页面） | 文本 DOM 树 + cursor/role 启发式 + 直接页内动作；轻且快 | Playwright MCP + 自定义观察/证据工具 + 票据 + 视觉兜底；重但证据链强 | WorkPal 证据/安全更强；page-agent 的**交互启发式补充**与**紧凑文本格式**有局部参考价值 |
| 文本感知压缩 | 属性去重/截断/语义地标/新元素标记/可滚动距离；无 token 预算 | 结构化 JSON 候选 + `since_seq` + aria 快照 16k 截断；候选发现依赖选择器清单 | 各有所长；page-agent 的压缩规则仅在 WorkPal 自建平面文本快照时有用（当前不需要） |
| 遮挡/顶层/可见判定 | 粗（`viewportExpansion=-1` 时顶层恒真，只看 offset 尺寸） | 多点命中、遮挡分类、弹窗层级、固定列克隆、执行遮罩跳过 | **WorkPal 明显更强** |
| 元素身份/陈旧引用 | 索引表存活 DOM 引用，卸载即失败；每步重建索引 | 多策略求交 + 生成代次 + 现场复核 + live key 重解 | WorkPal 更强（更显式） |
| 点击/输入动作原语 | 完整 W3C 序列、最深层命中、blur 上一个、contenteditable 三阶段 + 自验 | `.click()` 原生激活 + 元素类型特判 + 受控输入事件 + 字段读回协议；**contenteditable 不支持** | 普通输入/选择 WorkPal 更强；**contenteditable 是 page-agent 强、WorkPal 明确缺口**；事件序列待夹具验证 |
| 下拉/日期/自定义控件 | 仅原生 select；无日期/级联 | 原生 select + 受控 custom 弹层（aria-controls/data-value/aria-expanded/选项稳定等待） | **WorkPal 明显更强** |
| 滚动与复杂分页 | 滚动容器检测 + 四向距离 + 按索引滚动；无分页抽象、无去重证明 | v2.1 仅 next_button + 强证明链；read 链有虚拟表格滚动采集、collect_paginated_table；C-3 无限滚动已设计未实现 | WorkPal 分页证明强；**page-agent 的滚动检测/滚动夹紧原语可作为 C-3 实现参考** |
| 流程/循环/条件/批量 | 无（40 步单步循环，硬停） | v2.1 12 ops + 三值条件 + 表/数据集循环 + 账本续跑 | **WorkPal 明显更强** |
| 数据抽取/准确性 | 几乎无（`done` 文本；结构化提取 todo） | `FieldReading` value/gap、精确 key、correlationId、required 失败、对账/报告 | **WorkPal 明显更强** |
| 写入安全/审计 | 无（提示词约定；输入无读回；成功自述） | 两阶段 WAL、未知不重派、WriteContract、确认票据、试跑证据、字段读回、作用域自愈 | **WorkPal 明显更强** |
| 经验沉淀/自愈 | 无（IndexedDB 会话历史 JSON） | 录制编译、ObservedRecipe+新鲜度、wb-* 技能、callable_flows、人工确认自愈 | **WorkPal 明显更强** |
| 循环/停滞保护 | 仅提示词"同一动作不超过 3 次"+ `@todo loop detection` | `ActionLoopGuard` 停滞/振荡/周期检测（但 `hint` 未投递） | WorkPal 强；**hint 投递可借 page-agent 观测注入** |
| 等待/同步 | 固定等待 + 小扣减；无网络/条件等待 | wait_for 条件/页面过渡证明/观测 POST 链；网络等待见 qz 调研 | WorkPal 强（page-agent 无增量） |
| 多标签/会话隔离 | 扩展标签组 + 初始标签；心跳遮罩；token 授权 | 宿主 WebContentsView + 租约 + 身份守卫 + 策略档位 + 多标签授权/委派 | **WorkPal 明显更强** |
| 模型接入适配 | 多厂商 `modelPatch`、错误分类重试、畸形响应修复 | 企业网关 payload 白名单 + tool_choice 归一；框架负责工具解析 | 目标不同；**page-agent 的 modelPatch/autoFixer 不适用于 WorkPal 网关路径** |
| 安全与合规 | 提示词 + 元素黑白名单 + 简单脱敏钩子；`execute_javascript` 逃逸口 | 单一 CDP 所有者、白名单、凭据零出站、引导策略、高危 DOM 复核、外发分区、same-origin | **WorkPal 明显更强** |
| 测试工程 | 少量单测 + 人工组件回归清单（无 E2E） | 152 个测试文件（Python+Electron）但以合成夹具为主，无真实组件库矩阵 | WorkPal 覆盖广；**page-agent 的组件清单补真实组件回归** |
| 模块化与可维护性 | 包边界清晰、常被测试覆盖的 core 较小 | 单文件偏大（`runtime_bridge.py` 9570 行等） | page-agent 在"小内核 + LLM 无关控制层"上更干净，仅作观念对照 |

---

## 5. 优化建议（按功能定位与最佳实践排序）

> **原则**：只做与"稳定执行、数据准确、步骤可靠、经验可沉淀"直接相关、且不破坏现行 v2.1 安全不变量的改动；page-agent 是弱于 WorkPal 的体系，建议全部是**局部机制借鉴**，不做架构迁移。

### 5.1 P0-1：补齐 contenteditable 富文本全链路（录制 → 编译 → 执行 → AI 预填 → 读回）

**为何值得做（对定位的直接价值）**：政企 OA/审批/公文系统的"审核意见/办文说明/正文"大量是 contenteditable 富文本。当前三处现状导致"录制能采到线索但记 unsupported gap、编译出的 `browser.fill` 运行直接 `FIELD_UNSUPPORTED`、AI 预填只写 innerText 且 160ms 即判成功"：
- 录制：[`workbench_recording.cjs:244-248`](../../../jiuwenswarm/channels/desktop/electron/workbench_recording.cjs#L244) 对 `input` 事件仅接受 `input,textarea`，对 `[contenteditable]` 记 `unsupported` gap；
- 执行：[`workbench_automation_dom.cjs:1345-1347`](../../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs#L1345) 只接受 input/textarea 类型，其他返回 `FIELD_UNSUPPORTED`；
- AI 预填：[`workbench_views.cjs:2301-2307`](../../../jiuwenswarm/channels/desktop/electron/workbench_views.cjs#L2301) `innerText = value; input; change; blur`，随后 160ms 比较 `innerText`（[`:2341-2349`](../../../jiuwenswarm/channels/desktop/electron/workbench_views.cjs#L2341)）。没有 `beforeinput` 协商、没有编辑器提交态验证（blur 后、保存后）、没有回退方案。

**page-agent 可直接参考的做法**：[`actions.ts:139-219`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/actions.ts#L139)
1. Plan A：派发可取消的 `beforeinput(deleteContent)` → 未被取消时清空 `innerText` 并派发 `input(deleteContent)`；再派发 `beforeinput(insertText, data)` → 未被取消时写入文本并派发 `input(insertText)`；
2. 验证：读 `innerText` 与目标规范化后比较（WorkPal 复用 `FieldReading` 语义）；
3. Plan B（仅 Plan A 验证失败）：`focus` → 选中全部内容 → `execCommand('delete')` → `execCommand('insertText', false, text)`；
4. 收尾：`change` + `blur`（触发编辑器提交/校验）；
5. 明确边界：Monaco/CodeMirror 需直接访问实例、无通用合成方案；Draft.js 对合成事件不响应；Plan A 对 React contenteditable/Quill 有效，Plan B 对 Quill/Slate/React contenteditable 更有效。

**WorkPal 的落地建议（借鉴机制，不照搬）**：
- **执行侧**：在 `browser.fill` 的元素类型判定中增加 `contenteditable` / `[role=textbox]` 分支（保持 12 ops 与 ABI 不变；可定义 `fill_mode` 或按元素类型路由），按上面的分层协议写入，并复用既有 `verify()`/`fieldProtocol`：验证必须包含"写入后读回文本一致 + `aria-invalid!=true` + 编辑器容器未重建（引用/代次一致）"；对无法确认的编辑器返回明确的 gap 码（例如 `FIELD_UNSUPPORTED_EDITOR` / `FIELD_INSERTION_NOT_COMMITTED`），遵守"未知不冒充成功、`FieldReading` gap 语义"的现行原则；`blur` 后再次确认，不通过则 `field_unverified`。
- **录制侧**：把 `input` 事件对 contenteditable 的处理从 `unsupported` gap 改为记录 `input` 步骤（仍只存静态 hint，不存输入值；密码/验证码/敏感判定不变）；编译已有 `tstep.kind == "input"` → `browser.fill` 路径（[`automation_flow.py:1868-1877`](../../../jiuwenswarm/genesis_workbench/automation_flow.py#L1868)），无需新增 op；`extractHint` 已对 `[contenteditable]` 做 isInputLike 处理，只需确认 hint 带 `tag/contenteditable` 与唯一性策略（`id/test_id/role/label/attr/text/css_safe`）能构造多策略目标。若某些编辑器无法可靠定位/插入，保留 `manual`/`human.pause` 评审项，不静默降级。
- **AI 预填侧**：`applyFillPlan` 的 richtext 写入改用同一套多阶段协议与提交态验证；`undoLastFill` 保留现有恢复，但记录更多编辑前状态（如未提交/已提交）以免脏写。
- **测试**：纯函数/Electron 夹具单测覆盖：普通 contenteditable、未处理 `beforeinput` 的编辑器（强制走 Plan B）、`preventDefault` 的编辑器、写入后回读不一致 → 必须 `unverified` 且不重派、`blur` 后内容被编辑器回滚 → `unverified`。同时把典型编辑器（Quill、Slate 极简封装、React 受控 contenteditable）纳入 R-2 夹具矩阵。
- **不动**：不改变 `browser.fill` 对 input/textarea 的 native setter 路径；不引入 `execCommand` 之外的任意 JS 执行；不改变写票据/试跑证据/`PRIVATE_FIELDS`。

### 5.2 P0-2：建立真实组件库动作回归夹具（借 page-agent `docs/agentic-testing/actions.md` 的清单）

**为何值得做**：现状测试以合成 DOM 夹具为主（现状文档 §9.9），但 WorkPal 已经积累了大量针对 ElementUI/AntD 现场的硬编码适配（录制点击白名单 [`workbench_recording.cjs:185-215`](../../../jiuwenswarm/channels/desktop/electron/workbench_recording.cjs#L185)、子菜单标题特判 [`workbench_automation_dom.cjs:978-987`](../../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs#L978)、表头/固定列克隆、弹窗/下拉选择契约），这类适配最怕组件库升级或新控件类型漏测。page-agent 的清单已经给出了被真实项目验证过的高频坑位（[`actions.md`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/docs/agentic-testing/actions.md)）。

**建议的夹具矩阵（本地静态页 / Electron 测试窗口加载，不引入外网依赖）**：
| 组件 | 用例 | 验证点 |
|---|---|---|
| Element Plus / AntD Select（可搜索 / 可清空 / 禁用项） | 打开→过滤→选择→重开→清空 | 选中值、`aria-expanded`、禁用项不可选、弹层关闭后值保留 |
| Element Plus / AntD Menu 子菜单 | 展开→选子项→收起 | 只切换一次、子项独立可点（对应现有 el-submenu 特判） |
| AntD / Element Tree | 展开→选节点→勾选子节点 | 状态更新、父子联动 |
| DatePicker（区间） | 选区间→重开→清空 | 日期持久、清空双清 |
| MUI Autocomplete / Radix Select（受控） | 输入→选择→清空→重选 | 显示值与内部值一致、焦点回归 |
| Quill / contenteditable 编辑器 | 替换→清空→重输→blur→再编辑 | 无重复/旧内容回弹、提交态正确（R-1 验证） |
| Element Plus Scrollbar / 内嵌滚动表格 | 双向滚动到底/顶 | 到达边界提示、滚动容器正确（R-4 参考） |
| 含 mousedown/focus 依赖的弹层/控件 | 点击/聚焦打开 | 验证 WorkPal `.click()` 派发是否足够；若失败，记录为定向补丁证据（R-5 观察项） |

- 断言只做行为与读回（不截图对比），可复用现有 Electron 测试栈；失败用例要能直接变成定向补丁或白名单（像现有 `.el-submenu__title` 一样）的回归保护。
- 这是**测试资产**：不进入运行时，不改 ABI；建议放 `tests/electron/` 或独立 fixtures 目录并配说明。

### 5.3 P1-1：把 `ActionLoopGuard` 的 `hint` 投递给模型（借"系统观测注入"）

**现状**：`ActionLoopGuard.check_and_record` 已返回 `hint`（停滞 3 次 `STAGNATION_WARNING`、周期 3 提示 `CYCLE_DETECTED_3`，[`recovery_policy.py:392-410`](../../../jiuwenswarm/genesis_workbench/recovery_policy.py#L392)），但 `browser_pool.call_tool` 只处理 `block`（[`browser_pool.py:834-847`](../../../jiuwenswarm/genesis_workbench/browser_pool.py#L834)），`hint` 被无声丢弃；模型要到第 5 次才被硬停，多花了 2 次无效工具调用。page-agent 的 `#handleObservations`（[`PageAgentCore.ts:538-577`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/core/src/PageAgentCore.ts#L538)）示范了把确定性警告作为 `<sys>` 观察注入。

**建议**：在 `call_tool` 收到 `verdict.action == "hint"` 时，向该次工具结果追加一段**宿主生成的固定模板提示**（不拼接页面内容，避免 prompt injection；例如"检测到同一操作已重复 3 次且无进展，请改变策略或调用人工协助"），或在工具结果结构里增加 `loop_warning` 字段由 Agent 提示层消费；`block` 行为保持不变；记录 hint 计数/原因到诊断日志，便于评估效果。零额外模型调用、零安全边界变化。

### 5.4 P1-2：把滚动容器检测与滚动夹紧原语并入既有 C-3 / Skyvern P0-1 工作包

**现状**：[12-26 设计 §C-3](../../../docs/workpal/应用助理/应用助理浏览器自动化与可信执行架构优化设计_2026-12-26.md) 已定义"无限滚动：识别实际滚动容器…仅滚到底部、连续多次无变化只能停止观察，缺终点证据时标未知"，Skyvern 调研 P0-1 已把分页形态扩展列为优先项；WorkPal 目前 `table.for_each_row` 仅 `next_button`（[`automation_flow.py:645-649`](../../../jiuwenswarm/genesis_workbench/automation_flow.py#L645)），read 链有虚拟表格滚动与 `collect_paginated_table`，但通用"滚动容器识别 + 滚动距离/边界"原语尚未沉淀。

**可借的 page-agent 具体实现**：
- `isScrollableElement`（[`dom_tree/index.js:488-555`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/dom_tree/index.js#L488)）：块级过滤、`overflow auto/scroll` 或 `scrollbar-width/gutter` 信号、4px 增量阈值、四向剩余距离——可作为 C-3 第一步"识别实际滚动容器"的候选启发式（仍需叠加 WorkPal 的容器唯一性、可见性、遮挡、弹窗与行键约束）；
- `scrollVertically`（[`actions.ts:273-415`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/actions.ts#L273)）：从目标向上 ≤10 层找可滚祖先、滚动量取其分数并夹紧到 `[0, maxScroll]`、返回"是否到达顶/底"——可作为滚动动作的边界语义参考；
- **必须保留 WorkPal 的证明纪律**：page-agent 的"Reached the bottom"只是 UI 提示，不能作为完成证据；C-3 现行设计要求"原前缀保持 + 新增尾部键集合计增量"、"缺终点证据标未知"，滚动到边界后仍需按现有 `classify_page_transition`/行键覆盖/总量一致做判定（[`automation_runner.py:370`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L370)）。不要在滚动容器里引入基于坐标比例/视觉猜测的完成判定。
- **排期建议**：不单独立项、不新增 op；作为 C-3 无限滚动/加载更多实现时的"检测算法参考"，并顺带给 AI 探索工具增加 `scrollable` 容器与剩余距离的可读标注（可选）。

### 5.5 R-5（观察项，默认不改主快照）：候选发现的补充通道

**现状**：WorkPal 页面快照的 `ACTION_NODE_SEL`（[`workbench_views.cjs:1877`](../../../jiuwenswarm/channels/desktop/electron/workbench_views.cjs#L1877)）与证据观察的 `interactiveSelector`（[`workbench_element_evidence.cjs:307`](../../../jiuwenswarm/channels/desktop/electron/workbench_element_evidence.cjs#L307)）都是显式选择器集合，**不会发现**仅靠 `cursor:pointer` / `aria-haspopup` / `data-toggle=dropdown` / 组件 class（如 `.btn`、`.dropdown-toggle`）声明的自定义可点 `div/span`。page-agent 的对应启发式（[`dom_tree/index.js:699-960`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/dom_tree/index.js#L699)）与 `isElementDistinctInteraction`（[`:1292-1390`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/dom_tree/index.js#L1292)）已给出可行信号，并且有 React 根容器排除补丁（[`patches/react.ts:4-12`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/patches/react.ts#L4)）来抑制 React 根事件导致的误判。

**建议（有护栏才做）**：
- 仅在**分页/自愈候选观察**这类已有强排除与打分机制的通道里补充：`[aria-haspopup]`、`[aria-expanded]`、`[data-toggle="dropdown"]`、`[tabindex]:not([tabindex="-1"])`，以及"叶子级、可见、非已有交互根的子节点、computed `cursor:pointer`、位于已知容器且非 `body` 直系、尺寸不成整页"的 `div/span`；
- 必须排除：React/Vue 应用根容器（`#root/#app/[data-reactroot]/[data-v-app]`）、整页尺寸 wrapper、已有交互根内部的子节点、弹窗背后元素；沿用现有上限/优先级/脱敏/`forgedRef`/`highRisk` 规则；
- **不把 `cursor:text` 当交互**（page-agent 如此做会引入大量噪声），不引入事件监听探测（页面上下文基本不可用）；
- 交付前先跑 R-2 夹具与若干真实业务页面指标（新增候选数、误报数、是否出现模型误点），指标变差则回滚或只保留 `aria-*` 这类低噪信号。

### 5.6 R-6（验证项，不直接改派发语义）：点击事件序列、blur 残留浮层、最深层命中

- page-agent 的点击派发（[`actions.ts:44-126`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/actions.ts#L44)）与 WorkPal 的 `dispatchClick`（[`workbench_automation_dom.cjs:1221-1255`](../../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs#L1221)）差异：WorkPal 对 HTMLElement 只调 `.click()`，不派发 `pointerdown/mousedown/mouseover/focus`，也不 blur 上一次点击元素，不按命中点取最深子节点。
- **不建议全局替换为 W3C 合成序列**：`.click()` 是原生激活行为，合成序列可能因 `mousedown`/`focus` 额外触发业务处理器（打开下拉、聚焦校验、表单脏标记），存在重复副作用风险；WorkPal 现有 `probeClickableHitTest` 已做命中/遮挡检测，且 `el-submenu` 采用了定向特判而非全局重写，这是正确的工程取舍。
- **建议**：把"依赖 `mousedown/pointerdown/focus` 打开的控件、上一步浮层未关闭导致下一次点击被拦截、嵌套子节点持有点击处理器"作为 R-2 夹具用例；出现真实失败时，再按组件/场景做**定向补丁**（类似现有 submenu 特判，或支持显式步骤选项），不扩大默认语义。`blurLastClickedElement` 的"点击前失焦"思路可在确认存在"建议浮层残留"问题时以局部方式（仅对带 `aria-expanded`/`role=combobox` 的上一次焦点）引入。

### 5.7 R-7（仅记录，不排期）：`wait` 扣减耗时、强制反思三字段、系统观测里的步数警告

- `wait` 扣减"距上次观察已流逝时间"（[`tools/index.ts:54-72`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/core/src/tools/index.ts#L54)）是 nice-to-have；仅当 WorkPal 探索工具里存在纯定时 `wait` 且模型常重复等待时考虑；
- 强制 `evaluation_previous_goal/memory/next_goal` 宏工具（[`PageAgentCore.ts:386-470`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/core/src/PageAgentCore.ts#L386)）与 DeepAgent ReAct 机制重叠，强加字段会增加 token 与延迟；其中 `memory` 的"跨步进度笔记"若未来做失败 episode/探索沉淀（Skyvern P1-1、workflow-use W-1）可作为提示词级可选内容，不单列为机制改造；
- "剩余 5/2 步警告"（[`:555-566`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/core/src/PageAgentCore.ts#L555)）视 WorkPal 探索回合的步数/预算机制决定是否补，同 R-3 属观测注入范畴。

### 5.8 明确不借鉴（附理由）

| 机制 | 为什么优秀 / 为什么不要 |
|---|---|
| 页面内 JS Agent（无 CDP、整库注入页面） | 极简、零后端、适合 SaaS 页面 Copilot；WorkPal 的确定性执行本来就不过 Playwright（isolated world 直接 DOM），AI 探索走 Playwright MCP 是为了 iframe/下载/网络/多标签等更强能力与授权边界，替换会丢掉隔离与策略闸门 |
| 扩展 + Hub WebSocket + MCP 外部驱动 | WorkPal 是 Electron 桌面端，已有标签租约/身份守卫/策略档位；让外部 MCP 直接驱动业务页签违反现有授权模型；桌面端也无需浏览器扩展 |
| `modelPatch` 按厂商补丁 | WorkPal 生产链路走企业模型网关，`sanitize_gateway_chat_payload` 顶层白名单（[`proxy.py:19-39`](../../../jiuwenswarm/genesis_models/proxy.py#L19)）不允许 `thinking/reasoning_effort` 等字段透传，网关另有模型治理；若未来存在不经网关的本地直连模型路径，可把 `llms/utils.ts:41-225` 当踩坑清单参考，不属于当前主线 |
| `autoFixer.normalizeResponse` / Zod 工具校验 | WorkPal 探索链由 DeepAgent/框架处理工具调用与参数校验；`genesis_models/proxy.py` 已有 tool_choice/tools 清洗；自研一套响应修复会与框架重复 |
| `transformPageContent` 脱敏钩子 | 只是把整页文本交给用户正则处理；WorkPal 已有 `sanitizeCandidateForModel`、`PRIVATE_FIELDS`、凭据零出站、`egress_policy`、录制不存输入值，强得多 |
| `getPageInfo` 滚动提示 / `*[n]` 新元素标记 | 解决 page-agent 自身限制（视口受限快照、WeakMap 弱身份）；WorkPal 页面快照已带屏外候选/分级，`workbench_page_profile` 有 `since_seq` 增量与观测票据代次，不需要重复造 |
| `flatTreeToString` 文本快照格式与压缩规则 | WorkPal 当前用结构化候选 JSON + Playwright aria 快照，没有这套文本树；仅当未来自建平面 DOM 文本快照时，属性去重/截断规则（[`dom/index.ts:193-463`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/index.ts#L193)）可作局部参考 |
| `SimulatorMask` 动画光标/点击涟漪 | WorkPal 已有执行遮罩与阻断，遮罩穿透/命中跳过也已实现；动画光标是 UX 展示增强，可在 dry_run/sample_trial 视觉可读性需求出现时再评估，不进核心 |
| 强制 MacroTool 三字段反思 | 与 DeepAgent ReAct 重叠；`memory` 价值可留给探索沉淀线 |
| `/llms.txt`、`getPageInstructions(url)` | 依赖公网站点配合；政企内网系统无此约定，WorkPal 的站点/应用约束应走 `ObservedRecipe`/绑定与策略，不引入网络抓取 |
| `execute_javascript` 工具 | 与 WorkPal `guided_auto/read_only` 策略及"任意 JS/上传/控制台/网络拦截"红线冲突（现状文档 §5.2） |
| `select_dropdown_option` 仅原生 select | WorkPal 原生 + custom 弹层契约更强，不倒退 |

---

## 6. 反思轮：自审计与最终借鉴方案

按要求对 §5 的建议逐条做"是否合适 / 是否优雅、符合最佳实践 / 是否真有提升"的复审，并给出保留、合并、降级、撤回的最终结论。

### 6.1 逐条自审计

| 建议 | 是否已存在/他文覆盖 | 是否优雅/符合 WorkPal 架构 | 是否真有提升 | 最终结论 |
|---|---|---|---|---|
| R-1 contenteditable 全链路 | 无；Skyvern/Stagehand/workflow-use 均未覆盖富文本输入；12-26/12-28 设计也未含 | 是：复用现有 `browser.fill`/`FieldReading`/`fieldProtocol`/录制 hint，不动 op 数与写入安全；分阶段且可回退，显式 gap 不冒充成功 | 高：直接解决政企富文本表单"录制不到/填不了/不可信"三连缺口，且动作层通用 | **保留 P0-1**；范围限定 contenteditable/`role=textbox`，不含 Monaco/CodeMirror；Plan A/B 借鉴、验证与读回按 WorkPal 契约重写；新增 gap 码走既有 `FieldReading` 枚举，不新造成功语义 |
| R-2 真实组件库回归夹具 | 无；Stagehand 调研提过"本地夹具回归思路"，但未给组件清单/用例 | 是：纯测试资产、零运行时风险；清单来自 page-agent 实战坑位，能保护现有 el-/ant- 特判 | 中高：补"合成夹具→真实组件"的测试边界，且为 R-1/R-5/R-6 提供证伪依据 | **保留 P0-2**（可降为 P1 若排期紧张，但建议与 R-1 同批，因为 R-1 需要富文本夹具） |
| R-3 hint 投递 | 无；`hint` 分支空置是实证缺口 | 是：宿主固定模板提示，不拼页面内容，不改 `block` 与安全边界，零模型调用 | 中：让模型提前 2 次改变策略，降低无效调用/停滞；收益取决于探索链实际使用 `browser_pool` | **保留 P1-1**；实现前确认 `hint` 所在守卫被探索链实际调用（`browser_pool.call_tool` 已实证）以及工具结果文本会回灌模型 |
| R-4 滚动检测原语并入 C-3/Skyvern P0-1 | 方向已被 Skyvern P0-1 与 12-26 C-3 覆盖 | 是：仅作实现算法参考，不新增 op、不动证明链；滚动到边界不当作完成证据 | 中：为 C-3 无限滚动/加载更多提供现成检测与边界语义，减少重复试验 | **合并 P1-2**，不单独排期；仅随 C-3 工作包带入，文档记录实现要点即可 |
| R-5 候选发现补充通道 | 策略上 12-26 设计已强调"只向模型发送必要候选、无标签图标不伪造名称"（设计 §661），page-agent 只是新信号 | 有条件：必须配根容器排除/上限/优先级，否则大 SPA 噪声与误点风险 | 不确定：取决于真实站点确实存在"选择器清单漏掉的可点元素"的比例；当前无证据 | **降级为观察项（不默认改主快照）**；先跑夹具/真实页面离线指标，有漏检证据且噪声可控再做；不作为本轮交付 |
| R-6 点击事件序列/blur/最深层 | 无；属验证项 | 全局改派发不优雅且有副作用风险（重复触发 mousedown/focus）；定向补丁才符合现有风格（submenu 特判先例） | 证据不足 | **撤回直接改动**；把相关控件用例并入 R-2 夹具，失败再定向补丁 |
| R-7 wait 扣减/强制反思/步数警告 | 思考注入部分与 R-3 同类；强制反思与 DeepAgent 重叠 | 强制反思不优雅（token/延迟）；`wait` 扣减小却非核心 | 低 | **不排期**；`memory` 想法留给未来 episode/沉淀线；步数警告并回 R-3 主题 |
| R-8 modelPatch/autoFixer | 与网关白名单、框架职责冲突 | 不适用 | 无（当前链路） | **不借鉴**（仅留作本地直连模型踩坑参考） |
| R-9 getPageInfo / 新元素标记 / 文本压缩 | WorkPal 已有更强等价物 | 重复造轮子 | 无 | **不借鉴**（文本压缩规则仅记入备查） |
| R-10 SimulatorMask 动画光标 | WorkPal 已有执行遮罩/阻断/穿透 | 非核心，属展示增强 | 低 | **不排期**（可选 UX 储备） |
| R-11 扩展/Hub/MCP、页面内 Agent、execute_javascript、llms.txt、selectOption | 与 WorkPal 架构/安全/能力相反或更弱 | 不适用 | 无 | **明确不借** |

### 6.2 反思发现的问题与修正

1. **"R-4 滚动"容易滑向新造分页能力**：复审后确认 12-26 设计 §C-3 与 Skyvern P0-1 已经定义无限滚动/加载更多及其证明边界，page-agent 只能提供检测算法与边界语义，**不新增 op、不单独排期**；并且要明确反对把它的"到达底部提示"当作完成证明——这与 WorkPal"缺终点证据标未知"的原则相反。
2. **"R-6 点击序列"看起来直观但违反最小改动原则**：`.click()` 是原生激活，换成合成 W3C 序列会改变 mousedown/focus 触发面，可能引入重复副作用或破坏既有写批次语义；WorkPal 现有 `probeClickableHitTest`+live key 复核已解决"点到被遮挡/错元素"的主要问题。因此从 P1 降为"夹具验证项"。若夹具证明某类常见控件确实需要前置事件，应以定向补丁/显式步骤选项实现并配回归，不全局改。
3. **"R-5 候选发现"看似提升探索覆盖，但缺乏本地证据**：WorkPal 的选择器清单已包含大量组件专用项，且 `interactiveSelector`/`ACTION_NODE_SEL` 与证据/防伪造/弹窗/上限体系绑定；引入 cursor 启发式会显著扩大候选面，和"只给模型必要候选、避免上下文噪声"的设计方向冲突。因此不默认启用到主快照，先做为离线实验与观察项；且明确排除 `cursor:text`、事件监听探测（页面上下文基本无效）与整页容器。
4. **R-1 还需核对一个容易忽略的点**：`applyFillPlan`（AI 预填）与 v2.1 `browser.fill` 是两套填写实现；R-1 应同时覆盖两者，否则 AI 预填仍可能写入不可靠的 innerText。另外 `undoLastFill` 要能恢复编辑器原状态，不能只还原 innerText 字符串。富文本的"读回"不应仅比较 `innerText` 字符串——需定义规范化（换行/空白折叠/不换行空格）并记录 gap，避免把编辑器格式化差异误判失败或把未提交误判成功。
5. **所有建议都必须避免与既有别调研重复排期**：分页形态主线以 Skyvern P0-1 和 12-26 C-3 为准；等待与网络观测以 qz 调研为准；探索沉淀以 Skyvern P1-1 / workflow-use W-1 为准；本文只提供 page-agent 独有的动作原语与测试实践增量。
6. **不引入新依赖与代码复制**：page-agent 为 MIT 许可，但本文只做行为层借鉴；R-1 的 beforeinput/execCommand 协议需按 WorkPal 的 `workbench_automation_dom.cjs` 风格与字段读回契约重写，不复制其 TypeScript 代码；R-2 清单只参考用例形态，不引入其 npm 包或 CDN 资源（夹具使用本地资源）。

### 6.3 最终借鉴方案（结论表）

| 编号 | 建议 | 优先级 | 与既有工作关系 | 是否改运行时契约 |
|---|---|---|---|---|
| R-1 | contenteditable 富文本全链路（录制/编译/执行/AI 预填/读回/gap） | **P0** | 新增，填补动作层缺口；不改 op 数与安全不变量 | 是：`browser.fill` 元素支持范围与 gap 码扩展，需评审并同步 F/S 文档 |
| R-2 | 真实组件库动作回归夹具（含富文本、滚动、mousedown/focus 观察） | **P0** | 新增测试资产；为 R-1/R-5/R-6 提供验证基础 | 否（仅测试） |
| R-3 | `ActionLoopGuard` `hint` 观测投递 | **P1** | 修补既有守卫的断点；与 Skyvern 失败 episode 主线互补 | 轻微：探索工具结果/日志字段，需评审 |
| R-4 | 滚动容器检测/边界原语 | **P1（并入）** | 并入 Skyvern P0-1 / 12-26 C-3 工作包 | 否（实现参考，随 C-3 契约而定） |
| R-5 | 候选发现补充通道 | 观察项 | 先离线评估，不做默认改动 | 若实施：快照/候选输出范围变更，需评审 |
| R-6 | 点击序列/blur/最深层命中 | 验证项 | 并入 R-2 用例，不直接改 | 否 |
| — | modelPatch/autoFixer/transformPageContent/getPageInfo/新元素标记/文本压缩/动画光标/强制反思/扩展+HUB/MCP/execute_javascript/llms.txt/selectOption | 不借/备查 | — | 否 |

---

## 7. 落地顺序与与既有设计的衔接

1. **先做 R-1 + R-2（同批）**：R-2 的 Quill/React contenteditable/Slate 极简夹具是 R-1 的验收床；依次完成：填充分支 → 录制输入事件支持 → AI 预填统一 → gap/读回测试 → 真实组件夹具回归；最后同步 F 记录与 S 契约（如扩展了 `FieldReading` gap 码或 `browser.fill` 元素范围）。
2. **再做 R-3**：与现有 `ActionLoopGuard` 测试同批，只改 `browser_pool.call_tool` 的 `hint` 分支与断言；观察一个迭代周期的日志后评估是否需调整阈值。
3. **R-4 跟随 C-3 工作包**：在 C-3 无限滚动/加载更多实现时引用本文 §5.4 的检测/边界要点，并保留现有行键/前缀/总量证明；不要把 page-agent 的"到达底部"当完成证据。
4. **R-5 只在出现漏检证据后进行**：先以 R-2 夹具 + 真实业务页做"现有选择器清单 vs 增加 cursor/aria-haspopup 后"的离线对比（新增候选数、噪声比、模型误点率）；指标不达标就保持现状。
5. **与既有工作包的去重对照**：
   - 分页形态/复杂分页 → Skyvern P0-1 + 12-26 C-3（本文 R-4 仅补检测原语）;
   - 只读自愈/失败 episode/资产台账/回归基线 → Skyvern P0-2/P1-1/P1-2、Stagehand 调研;
   - 可验证等待/网络观测 → qz 调研 P0-1;
   - 输出契约校验 → qz 调研 P0-2 / Skyvern P0-3;
   - 探索→v2.1 沉淀 → workflow-use W-1 / Skyvern P1-1;
   - 上下文/模型调用韧性 → Midscene 调研 P0。
6. **不可突破的边界**：v2.1 `purpose:"automation"` 仍 0-LLM；未知结果永不自动重派；写路径必经确认票据/试跑证据/业务回查；`PRIVATE_FIELDS`、录制不存值、凭据零出站、单一 CDP 所有者、隔离世界执行均不变；R-1 的 `execCommand` 回退只在页面 DOM 内、不引入任意 JS 执行能力。

---

## 8. 调研边界与待核实事项

- **只读调研**：未运行 page-agent 的任何代码或 LLM 调用，未在真实政企站点做端到端验收；page-agent 的 `actions.ts` 富文本方案、`isScrollableElement`、`isInteractiveElement` 的实际命中率/误报率以其自身注释与测试清单为依据，需在 WorkPal 夹具（R-2）上复测。
- **待确认 1**：WorkPal 现有 `browser.fill`/`fieldProtocol` 的 `FieldReading` gap 枚举是否已有可复用的"不支持/未提交"类错误码；若没有，R-1 扩展 gap 码需同步 `extraction_contract.py`、前后端映射与 i18n（按 AGENTS 国际化要求 zh+en）。
- **待确认 2**：`ActionLoopGuard` 的 `hint` 是否在 `workbench_toolset.py` 或其他路径另有消费（本轮 grep 仅见 `browser_pool.py` 调用 `check_and_record` 与 `workbench_toolset.py:310` 持有字段）；R-3 实施前核对。
- **待确认 3**：WorkPal 的探索链工具结果是否直接以文本形式回灌 DeepAgent（R-3 前提），以及提示注入防护是否会拦截宿主追加文本。
- **待确认 4**：`workbench_page_profile` 的 `since_seq` 增量覆盖范围与 page-agent `*[n]` 新元素标记语义差异；本文结论是"无需借新元素标记"，但仍建议核对 `since_seq` 是否覆盖"同 URL 下 DOM 局部变化"场景。
- **待确认 5**：真实业务系统中 contenteditable 富文本的编辑器类型分布（自研/Quill/TinyMCE/ProseMirror/Slate/Monaco）——决定 R-1 的 Plan B 覆盖与是否需要把某类编辑器显式标为不支持。
- **未覆盖**：page-agent 的 Chrome 扩展打包/WXT 工程细节、`@page-agent/ui` Panel 交互细节、MCP 协议细节与本文建议无关，未展开。

---

## 9. 参考资料（源码索引）

**参考仓 page-agent（commit `d8dd334`，`page-agent@1.12.4`，MIT）**

- [`README.md`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/README.md)、[`AGENTS.md`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/AGENTS.md)、[`package.json`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/package.json)
- [`packages/core/src/PageAgentCore.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/core/src/PageAgentCore.ts)（`:200` stop、`:210` execute、`:386` MacroTool、`:538` observations、`:579` user prompt）
- [`packages/core/src/tools/index.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/core/src/tools/index.ts)（`:54` wait、`:163-202` todo）
- [`packages/core/src/utils/autoFixer.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/core/src/utils/autoFixer.ts)
- [`packages/core/src/prompts/system_prompt.md`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/core/src/prompts/system_prompt.md)
- [`packages/page-controller/src/PageController.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/PageController.ts)（`:129` getBrowserState、`:174` updateTree）
- [`packages/page-controller/src/dom/index.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/index.ts)（`:57` getFlatTree、`:97` 新元素、`:193` flatTreeToString）
- [`packages/page-controller/src/dom/dom_tree/index.js`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/dom/dom_tree/index.js)（`:488` isScrollableElement、`:680` isElementVisible、`:699` isInteractiveElement、`:966` isTopElement、`:1171` isInteractiveCandidate、`:1248` isHeuristicallyInteractive、`:1292` isElementDistinctInteraction、`:1472` buildDomTree）
- [`packages/page-controller/src/actions.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/actions.ts)（`:44` blurLastClicked、`:64` clickElement、`:131` inputTextElement contenteditable、`:236` selectOptionElement、`:273` scrollVertically）
- [`packages/page-controller/src/utils/index.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/utils/index.ts)、[`packages/page-controller/src/patches/react.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/patches/react.ts)、[`packages/page-controller/src/mask/SimulatorMask.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/page-controller/src/mask/SimulatorMask.ts)
- [`packages/llms/src/index.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/llms/src/index.ts)、[`errors.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/llms/src/errors.ts)、[`OpenAIClient.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/llms/src/OpenAIClient.ts)、[`utils.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/llms/src/utils.ts)
- [`packages/extension/src/agent/MultiPageAgent.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/extension/src/agent/MultiPageAgent.ts)、[`TabsController.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/extension/src/agent/TabsController.ts)、[`RemotePageController.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/extension/src/agent/RemotePageController.ts)、[`RemotePageController.content.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/extension/src/agent/RemotePageController.content.ts)
- [`packages/mcp/src/index.js`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/mcp/src/index.js)、[`hub-bridge.js`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/packages/mcp/src/hub-bridge.js)
- [`docs/agentic-testing/actions.md`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/page-agent/docs/agentic-testing/actions.md)

**WorkPal 本仓相关实现**

- 现状基线：[`WorkPal应用助理浏览器自动化与轻量RPA设计实现现状_2027-01-01.md`](./WorkPal应用助理浏览器自动化与轻量RPA设计实现现状_2027-01-01.md)
- 动作与字段：[`workbench_automation_dom.cjs`](../../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs)（`:978` resolveEventTarget、`:997` probeClickableHitTest、`:1221` dispatchClick、`:1345` fill 类型限制）、[`workbench_views.cjs`](../../../jiuwenswarm/channels/desktop/electron/workbench_views.cjs)（`:1874` 页面快照、`:1877` ACTION_NODE_SEL、`:2154` applyFillPlan、`:2301` richtext 写入、`:2341` 校验）
- 录制与编译：[`workbench_recording.cjs`](../../../jiuwenswarm/channels/desktop/electron/workbench_recording.cjs)（`:73` extractHint、`:163` flush、`:185-215` 组件点击白名单、`:247` input 事件限制）、[`automation_flow.py`](../../../jiuwenswarm/genesis_workbench/automation_flow.py)（`:51` ops、`:645` 分页校验、`:1868` input→fill）
- 观察与证据：[`workbench_element_evidence.cjs`](../../../jiuwenswarm/channels/desktop/electron/workbench_element_evidence.cjs)（`:14` observeElementEvidenceDom、`:307` interactiveSelector、`:314` visitTree）、[`target_mcp_wrapper.cjs`](../../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs)（`:1107` page_profile）、[`workbench_observation.cjs`](../../../jiuwenswarm/channels/desktop/electron/workbench_observation.cjs)、[`page_observation.py`](../../../jiuwenswarm/genesis_workbench/page_observation.py)
- 循环守卫与模型代理：[`recovery_policy.py`](../../../jiuwenswarm/genesis_workbench/recovery_policy.py)（`:322` ActionLoopGuard）、[`browser_pool.py`](../../../jiuwenswarm/genesis_workbench/browser_pool.py)（`:825` call_tool 守卫）、[`proxy.py`](../../../jiuwenswarm/genesis_models/proxy.py)（`:19` 白名单、`:132` sanitize）
- 相关既有设计/调研：[12-26 可信执行设计](./应用助理浏览器自动化与可信执行架构优化设计_2026-12-26.md)（§C-3）、[12-28 操作核验设计](./应用助理操作结果核验与局部恢复优化设计_2026-12-28.md)、[Skyvern 调研](./开源项目-Skyvern调研与WorkPal应用助理自动化优化建议_2027-01-01.md)（P0-1 分页、P1-1 探索沉淀）、[Stagehand 调研](./开源项目-Stagehand调研与WorkPal应用助理自动化优化建议_2027-01-01.md)、[qz 调研](./开源项目-qz-browser-agent调研与WorkPal应用助理自动化优化建议_2027-01-01.md)、[workflow-use 调研](./开源项目-workflow-use调研与WorkPal应用助理自动化优化建议_2027-01-01.md)、[Midscene 调研](./开源项目-Midscene调研与WorkPal应用助理自动化优化建议_2027-01-01.md)
