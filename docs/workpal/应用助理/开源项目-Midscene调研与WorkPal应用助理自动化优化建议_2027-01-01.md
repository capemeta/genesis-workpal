---
title: Midscene 调研与 WorkPal 应用助理自动化优化建议
date: 2027-01-01
status: draft
author: caoshouling
author_email: 1046757614@qq.com
---

# Midscene 调研与 WorkPal 应用助理自动化优化建议

> **调研性质与研究草案，尚未评审、尚未实施。** 本文记录对开源项目 Midscene 的源码级调研结论，以及与 WorkPal 应用助理现有浏览器自动化 / 轻量 RPA 实现的客观对比和优化建议，供评审与拆分开发任务使用。
>
> **WorkPal 基线**：2027-01-01 工作区，Git HEAD `006b88e89`，与 [WorkPal应用助理浏览器自动化与轻量RPA设计实现现状](./WorkPal应用助理浏览器自动化与轻量RPA设计实现现状_2027-01-01.md) 同一基线。
>
> **参考仓**：`D:/Work/workspace/python/ai-coding-refererce/AI办公参考/浏览器自动化与RPA/midscene`，基线提交 `f15734f80`，版本 `package.json:4` 为 `1.20.1`，许可证 **MIT**（`package.json` 声明）。本文以只读源码阅读为主；虽然 MIT 允许代码复用，仍按本项目习惯优先借鉴**行为、结构与局部算法**，不整体引入其运行时或依赖。
>
> **路径约定**：第 3～6 节中 Midscene 源码路径均相对参考仓根（如 `packages/core/src/agent/tasks.ts:674`），行号基于上述基线，迁移时按符号检索；WorkPal 源码路径相对本仓根。
>
> **与既有设计的关系**：[可信执行架构优化设计](./应用助理浏览器自动化与可信执行架构优化设计_2026-12-26.md)、[操作结果核验与局部恢复优化设计](./应用助理操作结果核验与局部恢复优化设计_2026-12-28.md)、[Skyvern 调研与优化建议](./开源项目-Skyvern调研与WorkPal应用助理自动化优化建议_2027-01-01.md) 已覆盖写入安全、读回三态、失败 episode、资产回归基线等议题。本文只补充 Midscene 独有且**尚未落入上述设计**的机制；凡与其冲突处以后者与 [S_01～S_05 契约](../../../.agents/agent-docs/specs/jiuwenswarm/genesis_workbench/) 为准。

---

## 1. 结论摘要

1. **Midscene 与 WorkPal 不是同类产品，整体架构不值得照搬**。Midscene 是**视觉驱动（截图 + 坐标）的 GUI Agent 与 E2E 测试框架**：没有写入安全、幂等账本、业务回查、分页连续性证明、条件/循环控制流，也没有 WorkPal 的 DOM 语义定位与证据体系。它解决的是"界面不认识时怎么点下去"，不是"政企批量业务怎么可靠、可审计地做完"。
2. **WorkPal 在确定性执行与安全保障上明显更强，应保持不变**：强策略集合求交 + 遮挡/命中判定、`RowLedger` 两阶段 WAL、`WriteContract` 业务回查、一次性确认票据、试跑证据门禁、抽取 `FieldReading` 的 value/gap 语义、Kleene 三值条件、分页连续性证明链、录制不存输入值、`isTrusted` 事件来源。Midscene 均无对应机制（详见 §5.3）。
3. **Midscene 的真正资产是"探索型 Agent 的工程化韧性"与"面向人/模型的资产可读性"**，集中在四处：
   - **上下文与反馈预算**：历史截图配额与历史压缩、工具反馈显式截断、子目标/记忆分层、规划建议"仅为建议"的注入框架（`tasks.ts`、`standard-planning.ts`、`conversation-history.ts`）；
   - **模型调用韧性**：解析失败才带错误反馈重试、请求错误不盲重试、覆盖完整响应生命周期的硬超时、按任务类型降级并记录 `modelFallback`、有界错误/报告序列化（`semantic-retry.ts`、`request-timeout.ts`、`model-fallback.ts`、`sanitize.ts`）；
   - **元素语义描述与回验**：在截图点上"描述 → 回定位校验（中心距 ≤20px 或矩形包含）"，并对"弱描述/把输入值当字段说明"做质量门禁（`element-describer.ts`、`recorder-ui-describer.ts`）；
   - **证据可视化与运行纪律**：给截图画框/编号作为证据、录制→语义步骤→可读流程说明；测试框架的 LIFO 清理、失败传播表、结果摘要（`box-select.ts`、`recorder-generation/*`、`midscene-test/execution.mdx`）。
4. **最终建议按两层吸收**：
   - **P0（小改动、低风险、直接提升探索链可靠性）**：探索链上下文/回执预算 + 统一模型调用韧性层，并核查"已派发动作不得因就绪/等待失败而重放"这一边界（Midscene `tasks.ts:954` 的明确约束）。
   - **P1（中等价值）**：自愈/示教的**展示层**语义标注与标注截图证据（只读、非执行证据）；经验失效卫生规则核查；运行清理与结果摘要纪律。
   - **P2 / 暂缓**：有界观测窗口（折中为关键节点前后帧）；应用知识上下文（先解决资产治理）；视觉两阶段定位 `deepLocate`（仅探索可评估，不推荐优先）。
   - **明确不借鉴**：视觉坐标进入 v2.1 写路径、XPath 定位缓存、LLM 生成 YAML/Playwright 作为回放主资产、录制值/截图直接送模型、YAML `javascript` 逃逸、MCP→CLI Skills 路线、Midscene Test 框架整体、以"缓存"作为经验沉淀主形态。
5. **没有替 WorkPal 补上分页形态、失败经验沉淀、数据 schema 校验这些最大缺口**——这些仍以 Skyvern 调研的 P0/P1 与 12-26/12-28 设计为准；Midscene 在这几项上反而比 WorkPal 弱。若"必须参考"，只需吸收 §6 的 2 项 P0 + 1 项 P1。

---

## 2. 调研基线与 WorkPal 现状口径

| 项 | WorkPal | Midscene |
|---|---|---|
| 形态 | 桌面端 Electron 内嵌业务页签 + Python 后端；应用内助手 | Node/TS 库 + CLI + 多平台 Agent（Web/Android/iOS/HarmonyOS/Desktop） + 测试框架 |
| 定位目标 | 政企第三方业务系统**声明式确定性执行 + AI 探索 + 经验沉淀**的混合自动化 | 视觉驱动 E2E 测试与 GUI Agent，面向开发者/测试工程 |
| 定位核心 | DOM/isolated world 执行、强证据、写安全、审计与恢复 | 截图 + VLM 定位、自然语言驱动、报告回放 |
| 执行模型 | v2.1 流程（12 ops，0-LLM）、`wb-*` 技能（14 原语，回放 0-LLM）、AI 探索 ReAct | `act()` 规划循环（每轮调模型）、即时动作（仅定位调模型）、`query/assert/waitFor` 读值 |
| 录制与沉淀 | 录制静态提示 → 确定性编译 v2.1 草稿；`ObservedRecipe`；`wb-*` 技能；`callable_flows` | 录制事件 → AI 语义标注 → 生成 YAML / Playwright / Markdown；运行时 `plan + locate` 缓存 |
| 写安全 | WAL 行账本、业务回查契约、确认票据、试跑证据、未知不重试 | 无；动作失败由调用方/测试框架重试处理 |
| 现状基线文档 | [现状基线](./WorkPal应用助理浏览器自动化与轻量RPA设计实现现状_2027-01-01.md) §1～§10 | 本文章节与路径 |

> 本文只对照 [现状基线 §8 维度索引](./WorkPal应用助理浏览器自动化与轻量RPA设计实现现状_2027-01-01.md) 与本仓现有实现，不重复其细节。

---

## 3. Midscene 调研结果

### 3.1 包结构与架构分层

Midscene 1.20.1 是大型 monorepo（`packages/` 下 20+ 包，`nx` + `pnpm`）：

| 包 | 职责 | 关键入口（相对参考仓根） |
|---|---|---|
| `packages/core` | Agent 核心、任务执行、规划/定位/读值工作流、模型适配、报告、测试引擎 | `src/agent/agent.ts:195`（`Agent`）、`src/agent/tasks.ts:128`（`TaskExecutor`）、`src/agent/task-builder.ts:135`（`TaskBuilder`）、`src/task-runner.ts:160`（`TaskRunner`） |
| `packages/shared` | DOM 抽取、XPath、图像合成、通用 agent 工具（CLI/MCP 形状）、录制语义类型 | `src/extractor/locator.ts:157`、`src/img/box-select.ts:651`、`src/recorder.ts:73` |
| `packages/web-integration` | Playwright / Puppeteer / Chrome 扩展 / CDP 代理 / Bridge / 静态页适配 | `src/web-page.ts`、`src/cdp-proxy.ts`、`src/bridge-mode/*`、`src/common/browser-agent.ts` |
| `packages/recorder` | 浏览器内事件录制 UI（click/input/scroll/navigation） | `src/recorder.ts`（`EventRecorder`） |
| `packages/test` | `@midscene/test` 框架入口（引擎在 `core/src/test-runner`） | `src/index.ts` 导出 engine/node/parser/report |
| `packages/playground` | 可视化 Playground + 录制器服务端（含 `aiDescribe` 语义标注） | `src/recorder-ui-describer.ts:633`、`src/server.ts:2122` |
| `packages/cli` / `connect` / 移动端/桌面端包 | CLI 批量运行、跨平台设备控制、Agent Skills CLI | `apps/site/docs/zh/skills.mdx`、`mcp.mdx` |

**核心执行链分层**（`packages/core/src/agent/`）：

```text
Agent (对外 API: act / tap / input / query / assert / waitFor / startObserving)
  └─ TaskExecutor (规划循环、错误计数、反馈收集、waitFor 轮询)          tasks.ts
       ├─ TaskBuilder (plan → locate/action 执行任务，三级定位回退)      task-builder.ts
       │    └─ Service (locate / describe / extract)                    ai-model/workflows/*
       │         └─ model adapters (按 modelFamily 适配协议/坐标/图像)   ai-model/models/*, model-adapter/*
       └─ TaskRunner (线性任务执行、uiContext 300ms TTL、事件与错误)     task-runner.ts
            └─ AgentReportManager / ExecutionDump / HTML 报告           agent-report-manager.ts, dump/*
```

这与 WorkPal 的分层不同：Midscene 的 `Agent` 是**单步/短流程对话式**执行器，没有跨页业务状态、预算、账本或恢复协议；所有状态在内存 `ExecutionDump` 中，重启即弃。

### 3.2 三条核心执行链路

1. **自主链路 `act()`（规划循环）**：每轮把最新截图 + 历史 + 反馈交给 planning 模型，输出一个动作与 `<complete>`/`<error>`；`TaskBuilder` 为动作的定位字段先插 Locate 任务（三级回退：模型给的像素 → XPath → 定位缓存 → AI 定位，`task-builder.ts:535-652`），再执行动作。`replanningCycleLimit` 限制循环次数（`tasks.ts:1009-1012`），单轮执行错误上限 5 次（`tasks.ts:99`、`:957`），下一轮以 `pendingFeedbackMessage` 带上时间与被截断的反馈（`:104-123`、`:946-952`）。
2. **即时动作**：`tap/input/hover/scroll/keyboardPress` 类 API 直接走单动作执行，只调定位模型，不做规划；文档明确用它获得更快、更可预测的执行（`apps/site/docs/zh/blog-introducing-instant-actions-and-deep-think.md`）。`aiAssert/aiWaitFor/aiQuery` 走 `Insight` 读值链路（`tasks.ts:1047-1172`；`waitFor` 以 15s 超时 / 3s 间隔轮询，`agent.ts:1669-1686`，`tasks.ts:1228-1319`）。
3. **录制 → 语义标注 → 生成回放**：浏览器录制器采集事件（`packages/recorder/src/recorder.ts`）；Playground 对每个事件截图加框后让模型生成 `elementDescription/replayInstruction/actionSummary/confidence` 语义（`recorder-ui-describer.ts:446-720`），落成 `MidsceneRecorderSemantic`（`packages/shared/src/recorder.ts:73-102`）；之后可生成 YAML（`recorder-generation/yaml.ts:218`）、Playwright 测试（`playwright.ts:70`）或 Markdown 回放提示（`markdown.ts:175`）。

另有 **Midscene Test**（独立测试框架）：线性 YAML + 自定义 TS Node，支持项目/文件/用例生命周期、`onTeardown()` LIFO 清理、并发与隔离、超时/重试/bail、结果 `summary.json`/`result.md`（`apps/site/docs/zh/midscene-test/execution.mdx`、`writing.mdx`、`running.mdx:137`）。其文档明确"**YAML 仅描述线性步骤，不引入 DAG、条件分支或循环语法**"，复杂编排交给代码生成线性步骤（`writing.mdx` §用例设计约定）。

### 3.3 模型适配与调用层

- **按模型族声明能力**：`models/registry.ts:33` 汇总 15+ 模型族适配器（OpenAI 兼容、Qwen、GLM、Kimi、Doubao、Gemini、UI-TARS 等），适配规划/定位/读值协议、坐标格式、图像预处理、prompt 顺序；`models/model-fallback.ts:6-35` 当模型不支持某任务类型时退回默认模型并记录 `modelFallback {requestedModel, requestedSlot, taskType, reason}`。
- **调用韧性**（`ai-model/service-caller/`）：
  - `semantic-retry.ts:4-34,55-98`：**只在响应结构解析失败时重试**，并把上一条校验错误作为 user 消息回灌（`withSemanticRetryFeedback`）；请求错误直接透传不重试。
  - `request-timeout.ts:15,67,107`：默认 180s **覆盖完整响应生命周期**（防"头快体慢"），按 intent 配置超时；可 abort；`runWithAbortSignal` 立刻停止等待并继续向下游透传取消；每次重试重新计时。
  - `call-ai.ts:46,202`：请求级重试（`retryCount+1` 次），流式输出一旦吐出首块后续错误不重试（防重复内容）；usage 记录 `requestRetryCount/parseRetryCount` 与耗时；`model-call-recorder.ts` 可选落盘调用事件。
- **有界序列化**：`packages/shared/src/agent-tools/error-formatter.ts:12-13,50,175` 把未知异常压成 ≤4096 字符的结构化错误；`core/src/test-runner/reporting/sanitize.ts:21,31,154` 对报告值做深度 6、字符串 2000、数组/键 50、总量 64KiB 的有界 JSON 安全化并记录截断路径。

### 3.4 其他相关模块速览

- **缓存体系**（见 §4.6）：`TaskCache` 存两类——`PlanningCache`（`act` 的 YAML 计划，回放时整段重放）与 `LocateCache`（由截图坐标反查的 XPath 列表，复用时验证矩形）。文档明确提示"**缓存是加速脚本执行的手段，但它不是确保脚本长期稳定执行的工具**"（`apps/site/docs/zh/caching.mdx`）。
- **深度定位 `deepLocate`**：先粗定位"包含目标的区域"（可带参考元素），合并区域、外扩 ≥100px 且最小 400×400、裁剪放大 2 倍后精定位并映射回原图（`grounding/section-locate.ts:30`、`search-area.ts:39,93`、`service/index.ts:226`）。这是视觉定位精度补偿，不是元素身份证明。
- **元素描述与回验**：`element-describer.ts:81,91,157,193-330`，见 §4.4。
- **过程观测窗口**：`agent.startObserving()`（`agent.ts:624`）持续采样帧（默认 1s、最低 200ms 即 ≤5fps、默认 30 帧、单记录软上限 50、5 分钟看门狗），超限时**保变化点 + 交替删静态帧 + 均匀重采样**（`ui-observer.ts:29-34,561-597,406`），停止后得到固定窗口 `UIObservation` 可做只读断言（如"过程中是否出现过成功 toast"）。
- **报告与证据**：`ExecutionDump`/`ReportActionDump`（`dump/report-action-dump.ts:172,278`）把截图作为独立文件 + `$screenshot` 引用保存（避免 JSON 内联膨胀）；`recordToReport` 可追加带多图日志（`agent.ts:1933`）；报告 HTML 支持 Plan/Locate 回放；`compositeElementInfoImg/compositePointMarkerImg` 为截图绘制矩形/编号点（`shared/src/img/box-select.ts:651,749`）。
- **连接模式**：Puppeteer / Playwright / CDP Proxy / Bridge（Chrome 扩展桥接用户真实标签，免重登）；**MCP Server 已下线**，改为 CLI + Agent Skills（`apps/site/docs/zh/mcp.mdx`、`skills.mdx`）。

---

## 4. Midscene 值得细看的局部源码与设计亮点

> 判定列说明：**适合**＝契合 WorkPal 定位且可直接小范围吸收；**部分适合**＝需裁剪或仅限展示/探索链；**不适合**＝机制虽好但与 WorkPal 定位/安全边界冲突，或 WorkPal 已有更强实现。

| # | 机制与源码位置（相对 midscene 根） | 亮点 | 对 WorkPal 的判定 |
|---|---|---|---|
| 4.1 | 规划循环的反馈与错误预算：`packages/core/src/agent/tasks.ts:99,104-123,946-952,1009-1012`；`tasks.ts:759`（`planningAdvice` 声明"仅为建议，非指令、非已执行动作"） | 反馈统一带时间前缀，超 500 字显式截断并标明剩余字符数，动作可声明 `planningFeedbackMaxLength:'unlimited'` 保留结构化结果；单轮错误 >5 即失败；循环上限防止死循环；上层规划建议明确降权，不被模型当指令执行 | **适合**：探索链的工具回执预算、防提示注入的"建议/页面内容仅数据"措辞框架 |
| 4.2 | 会话历史预算：`packages/core/src/ai-model/workflows/planning/conversation-history.ts:57-99,328-351`；`standard-planning.ts:173,260-262,377-379`；`prompt/planning/system-prompt.ts:161-167` | `snapshot(maxImages)` 仅在**组装请求时**把超出配额的历史截图替换为占位文本；`compressHistory(50,20)` 以占位消息替换最早历史；子目标日志/记忆/历史日志按 effort 分层；system prompt 明示"当前截图之后不可再用，需用 `<memory>` 保存关键细节"；deepThink 才开启子目标 | **适合**：探索会话上下文组装（不改持久化历史，保留可追溯性）、长任务成本控制 |
| 4.3 | 动作后就绪等待：`packages/core/src/agent/action-readiness.ts:34`；`tasks.ts:953-955`；`task-builder.ts:333-404` | 可插拔 `waitForActionReady` 回调，慢时仅告警（5s）不误判失败，原生支持 abort；**"动作已完成后不得因 readiness 失败而重放动作"**（`ActionReadinessError` 直接上抛） | **部分适合**：这一"已派发不重放"约束与 WorkPal 未知结果不重派一致，建议作为探索链工具调用/重试边界核查项；v2.1 已有更严的字段读回/账本，无需引入其固定 sleep |
| 4.4 | 元素"描述→回验"与质量门禁：`packages/core/src/element-describer.ts:81,91,157,193-330`；`packages/playground/src/recorder-ui-describer.ts:300,400,446-630,633-720`；`server.ts:94-95,2122` | 点位置描述元素 → 再用该描述回定位校验（中心距 ≤20px 或矩形包含），首次失败自动升级 `deepDescribe/deepLocate`，默认最多 3 次；`isWeakDescription` 过滤"当前页面/红框/附近"等无效描述；`isInputValueUsedAsFieldDescription` 拒绝把用户输入值当字段说明；服务端实际把回验关掉（30s 超时）说明**回验慢、必须预算化/异步** | **适合（展示层）**：自愈候选/试跑说明/配方标签的语义标注；不得作为定位器或执行证据 |
| 4.5 | 标注截图证据：`packages/shared/src/img/box-select.ts:651,749`；`recorder-ui-describer.ts:582`；`agent.ts:1933` | 在截图上画框/编号点作为证据；`recordToReport` 支持多帧日志；报告截图独立文件化 | **适合**：自愈确认卡、未知行核对、试跑/预检截图证据（WorkPal 已有候选几何与证据数据，只缺标注图） |
| 4.6 | 缓存失效卫生：`packages/core/src/agent/agent.ts:1417-1495`；`task-cache.ts:439-510`；`apps/site/docs/zh/caching.mdx` | ① 缓存计划回放失败后走重新规划，且**回退生成的流程不写回原计划缓存**（写入空 flow 视作失效，下次重新生成）；② 失败批次消费过的缓存条目标记 `stale`，重定位时**原地替换**而非追加重复项（注释 #2529 解释否则会永久命中坏条目）；③ 重复 prompt 正常情况仍追加，不覆盖仍有效条目；④ 文档直言缓存不是稳定性工具 | **部分适合**：XPath 缓存本身不适合（WorkPal 用多策略 DOM 语义定位，更强）；应吸收其"失败经验不回写、坏条目作废、不覆盖仍有效旧资产"原则做核查清单 |
| 4.7 | 模型调用韧性：`packages/core/src/ai-model/service-caller/semantic-retry.ts:4-34,55-98`、`request-timeout.ts:15,67,107`、`call-ai.ts:46,202`、`models/model-fallback.ts:6-35` | 解析失败才重试并回灌校验错误；请求错误不盲重试；硬超时覆盖响应体读取且可 abort；流式首块后不重试防重复输出；按任务类型能力降级并记录原因；usage 记重试次数 | **适合**：WorkPal 各 AI 辅助调用（自愈选候选、refiner、AI 编译、LLM 选源）统一韧性层 |
| 4.8 | 有界错误/报告序列化：`packages/shared/src/agent-tools/error-formatter.ts:12-13,50,175`；`packages/core/src/test-runner/reporting/sanitize.ts:21,31,154` | 异常压缩为传输安全的有限字段、字符串 ≤4096；报告值按深度/长度/条目/总字节封顶，循环引用/不可序列化值显式标记并输出截断路径 | **适合**：回执、诊断日志、历史消息与运行产物防止大对象/异常对象撑爆 |
| 4.9 | 有界观测窗口：`packages/core/src/agent/ui-observer.ts:29-34,224,406,561-597`；`agent.ts:624` | 恒定低频采样 + 变化点保留/静帧抽稀/均匀重采样；看门狗自动停止；帧延迟解码落盘；固定窗口可只读断言；超帧数明确警告成本 | **部分适合**：仅作探索/审计证据窗口（折中：关键节点前后帧，不持续送模型） |
| 4.10 | 录制→语义→可读回放：`packages/shared/src/recorder.ts:73-102,179`；`recorder-generation/yaml.ts:218`、`playwright.ts:70`、`markdown.ts:175`；`packages/recorder/src/recorder.ts` | 语义字段（元素说明/回放指令/动作摘要/置信度/标注截图）分层保存；生成的 YAML/Playwright 提示优先使用已校验语义；Markdown 回放提示可直接给人或 Agent 阅读；录制器含 label 点击解析、输入/滚动批量节流 | **部分适合**：语义字段与"弱描述/输入值泄漏"门禁可用于 WorkPal `compile_mode="ai"` 的质量门禁、配方与 `callable_flows` 的可读说明；**不采纳"用 LLM 生成回放脚本替代确定性编译"** |
| 4.11 | 测试生命周期与清理：`apps/site/docs/zh/midscene-test/execution.mdx`；`packages/core/src/test-runner/engine/resource-operations.ts`、`scope-teardown.ts`；`running.mdx:137` | setup→fileSetup→beforeAll→用例→afterAll 顺序；每层 `onTeardown()` **逆序 LIFO** 清理；清理失败不吞错、继续剩余清理并记为失败；超时矩阵（用例 120s/准备 120s/清理 30s）；未退出操作阻塞后续；重试复用环境但重跑 beforeEach/afterEach 与本次清理；结果目录统一 `summary.json`/`result.md` | **部分适合**：作为 WorkPal 运行收尾（遮罩→下载通道→页签租约）与批量摘要的核查清单；**不引入其测试框架/并发调度** |
| 4.12 | 应用知识上下文：`apps/site/docs/zh/provide-application-knowledge-to-gui-agent.mdx`；`agent.ts:301-345` | `aiContexts` 作用域：默认 → 按 API → 单次调用覆盖（`''` 表示禁用继承，不自动合并）；文档给出该补哪三类知识（导航路径、交互规则/约束、相似内容业务语义）及反例（别塞全量知识库、别写死坐标、别连续 tap+sleep） | **暂缓**：理念正确，但 WorkPal 已有 3 类资产缺统一治理，先不新增第 4 类知识资产；可折叠进现有配方/草稿的可选字段 |
| 4.13 | 两级 API 与 effort 档位：`agent.ts:1326-1470`（`act` effort: fast/balance/deepThink）；`tasks.ts:599-602`（deepThink 双图）、`standard-planning.ts:173` | 明确操作可用"即时动作"（只定位不规划）降本提速；`act` 用 effort 档位控制是否包含定位、子目标、日志与图片数量；同一 Agent 可混合使用 | **适合（理念）**：探索链预算档位（轮次/图片/是否子目标），不改变 v2.1 |
| 4.14 | `deepLocate` 两阶段区域定位：`grounding/section-locate.ts:30`、`search-area.ts:39,93`、`service/index.ts:226` | 粗定位区域（可带参考元素）→ 合并外扩 → 裁剪放大 2× → 精定位 → 坐标映射回原图 | **不适合当前主路径**：与 WorkPal"确定性路径无坐标/无视觉"冲突；仅当未来探索链遇到 canvas/自定义控件瓶颈时可作只读探索兜底 |
| 4.15 | DOM 树文本描述：`packages/shared/src/extractor/tree.ts:54`；`tasks.ts:1093-1102` | `domIncluded` 时把可见节点树按缩进文本（含 rect、截断 150/200 字）给读值模型 | **不借鉴**：WorkPal 已有观测票据、元素证据（role/name 来源、hitTest、遮挡、forgedRef、shadowRoot）远更严谨；Midscene 此路径是视觉模型的补充上下文 |

---

## 5. Midscene 的强项与弱项（客观评价）

### 5.1 强项

1. **探索型 Agent 的上下文工程成熟**：预算、截断、历史压缩、图片配额、反馈长度上限都有明确默认值，并显式告知模型截断/省略；不是"无限塞上下文"。
2. **模型调用工程化扎实**：按任务类型/协议/坐标格式声明适配器；解析重试与请求重试分离；硬超时覆盖完整响应；取消透传；usage/fallback 可观测；错误有界可序列化。
3. **定位失败补偿手段丰富**：`deepLocate` 粗到细；`describe → verify` 回验闭环；对弱描述/泄漏输入值的过滤；适合"看不懂的 UI"。
4. **资产可读性与证据呈现**：录制语义字段、可读回放说明、标注截图、HTML 报告、独立截图文件存储。
5. **测试/运行纪律清晰**：生命周期、清理顺序、失败传播、超时、结果摘要文档化程度高，并明确声明框架边界（线性 YAML、不引入 DAG/分支/循环）。
6. **许可证友好**：MIT，可作为局部算法与结构的直接参考。

### 5.2 弱项与风险

1. **视觉坐标是单点依赖**：定位靠 VLM 返回像素，坐标偏差只能靠 `deepLocate`/重试缓解；没有元素身份、遮挡命中、伪造 ref、文档代次等证明链。`describe→verify` 的回验在服务端实现里都因耗时被关闭（`server.ts:94-95,2122`），足以说明成本与延迟。
2. **完全没有写入安全与业务治理**：无幂等/账本/回查/确认票据/未知结果语义；动作失败即抛出，由外部重试，对"点击成功但结果未知"无保护。用于政企业务批量会直接踩重复提交风险。
3. **无 RPA 控制流与分页能力**：YAML 明确不支持分支/循环；复杂分页/条件/批处理无引擎级支持；`aiWaitFor` 是 VLM 轮询，每次检查都调模型。
4. **"缓存"不是经验沉淀**：计划缓存与 XPath 缓存只是性能优化，文档自述不是稳定性工具；XPath 缓存对 DOM 结构敏感、对同 XPath 文本变化即失效；`#2529` 这类缓存污染问题需要专门补丁逻辑。
5. **录制语义标注把事件值/截图送模型**：`packages/recorder` 记录输入事件值，Playground 把事件与截图送 VLM 生成语义；对政企敏感数据是额外出站面。
6. **生成型资产不可直接信任**：生成的 YAML/Playwright 代码未经静态门禁与安全评审；YAML 还允许任意 `javascript` 步骤（`packages/core/src/yaml.ts:344`），与 WorkPal "非图灵完备 + 无任意 JS" 的安全取向相反。
7. **体量与形态不适合嵌入**：monorepo 20+ 包、多平台适配、`agent.ts` 2154 行、`tasks.ts` 1370 行，以及为多平台服务的模型适配全家桶；WorkPal 通过企业模型网关即可，无需复制这一层。
8. **集成范式已转向外部编码 Agent**：MCP Server 下线、改成 CLI + Skills（`mcp.mdx`、`skills.mdx`），这是面向开发者的形态；WorkPal 的"应用内助手 + MCP 工具面"是另一种定位，不应跟风。

### 5.3 WorkPal 现行设计更优、应保持的方面

| 维度 | WorkPal（现状基线） | Midscene | 结论 |
|---|---|---|---|
| 定位与元素身份 | 多策略集合求交、强策略冲突即歧义、遮挡/命中分类、无 XPath/坐标 | 截图坐标 + XPath 缓存 | **WorkPal 更优**，保持不引入坐标/ XPath |
| 写入安全 | `RowLedger` 两阶段 WAL、`WriteContract` 业务回查、确认票据、试跑证据、未知永不重派、字段读回协议 | 无 | **WorkPal 更优**，不借鉴 |
| 条件/循环/分页 | `flow.if` 三值条件、`table.for_each_row` 分页连续性证明、`dataset.for_each` | YAML 无分支/循环；无分页引擎 | **WorkPal 更优**，不向 Midscene 靠齐 |
| 数据抽取契约 | `FieldReading` value/gap 判别、exact key、`correlationId`、required 缺失失败 | 截图读值 + schema 由 prompt 约束 | **WorkPal 更优** |
| 录制隐私 | 只存静态结构提示、从不存输入值、只收 `isTrusted` 事件 | 记录输入值并送模型生成语义 | **WorkPal 更优**，不得引入其录制语义链路原样做法 |
| 执行成本/离线稳定 | v2.1 与 `wb-*` 回放 0-LLM，确定性执行不连 CDP | 每步依赖 VLM 定位/规划 | **WorkPal 更优** |
| 可追溯与恢复 | 运行态/账本/回执/历史链/恢复 | 内存 dump + 报告文件 | **WorkPal 更优** |

---

## 6. WorkPal 可优化点与落点建议

> 所有建议均限定在**探索链、展示层、运行纪律**，不修改 v2.1 ABI/白名单/安全不变量，不把模型调用引入确定性执行路径。落点文件引用自 [现状基线 §10 源码地图](./WorkPal应用助理浏览器自动化与轻量RPA设计实现现状_2027-01-01.md)。

### 6.1 P0-1：探索链上下文与工具回执预算

**借用点**：Midscene `tasks.ts:99-123,946-952`（截断与反馈）、`conversation-history.ts:57-99,328-351`（请求时图片占位与历史压缩）、`standard-planning.ts:173,260-262,377-379`（effort 分层与记忆）、`tasks.ts:759`（规划建议降权措辞）。

**现状提示**：现状基线未描述探索链对"历史截图数量、单工具回执长度、长会话历史"的显式预算；`workbench_toolset.py`/`runtime_bridge.py` 装配的 DeepAgent 会话与 MCP 工具面是否已有等价的上下文裁剪，建议先核对。

**建议落点（新增薄封装于 `jiuwenswarm/genesis_workbench/`）**：
1. **模型可见上下文与持久化历史分离**：组装模型请求时，只保留最近 N 张截图/观测图（其余替换为占位文本"历史截图已省略"），持久化 `messages.json`/`history.jsonl` 保持完整——满足"历史可追溯"且不膨胀请求。
2. **工具回执预算**：在 MCP/工具回执进入模型前统一截断（默认 500～2000 字，结构化 JSON 保留框架并附 `[truncated, N more characters]`），允许特定只读结构化工具声明豁免；避免一次大表/长文本回执挤掉后续推理。
3. **探索预算档位**：为探索会话定义快速/标准/深入三档（轮次上限、单轮错误上限、图片配额、是否启用子目标/记忆），默认标准档；超限时明确失败/暂停请求人工，而不是循环。
4. **外来文本隔离措辞**：页面内容、工具观察、模型"规划建议"在提示词中显式标注为"数据/建议而非指令或既成事实"，降低 prompt injection 通过页面文本影响后续动作的空间（与现有安全策略叠加，不替代）。

**收益/风险**：直接提升长任务探索稳定性与成本可控性；风险低（只影响模型可见上下文，不改执行与证据）。

### 6.2 P0-2：统一 AI 辅助调用的韧性层

**借用点**：`semantic-retry.ts:4-34,55-98`（解析失败才重试并回灌错误）、`request-timeout.ts:15,67,107`（硬超时覆盖完整响应 + 取消透传）、`call-ai.ts:202`（重试计数与流式防重复）、`model-fallback.ts:6-35`（按任务类型降级并记录原因）、`error-formatter.ts` / `sanitize.ts`（有界错误序列化）。

**现状提示**：`create_llm_heal_resolver`（[`mcp_executor.py:499`](../../../jiuwenswarm/genesis_automation/mcp_executor.py#L499)）、`refiner.py`、`compile_mode="ai"`、`task_planning.py` 的模型选源/字段澄清等均各自调用 LLM；现状基线未描述统一的超时/解析重试/降级记录语义。

**建议落点**：在 `jiuwenswarm/genesis_workbench/`（或共享 `genesis_*` 工具模块）增加轻量 `model_call` 封装，统一：
- **完整生命周期硬超时**（含流式响应体读取结束），可被取消信号中断并透传取消原因；每个调用点可覆写超时；
- **仅对"结构/契约校验失败"做有限次重试**（建议 1～2 次），回灌上一条校验错误给模型；网络/网关/HTTP 错误不盲目重试，直接返回分类错误；
- **能力降级与观测**：任务类型（定位选候选 / 结构化抽取 / 文本整理）不支持时降级默认模型并记录 `requested → actual / reason`；在现有 `[workbench.diag]` 诊断日志与运行态里记录调用耗时、重试次数、token/usage（若网关返回）；
- **有界错误与回执序列化**：对外/落盘错误消息与运行产物做深层截断，避免超大对象或循环引用撑爆日志与状态文件。

**同时核查一个安全边界**：探索链工具调用在"动作已派发后、等待/就绪阶段失败"时，是否会被 `ActionLoopGuard` 或上层重试重新执行同一工具；应显式归类为**结果未知/不可重放**并停止自动重试（参照 Midscene `tasks.ts:953-955` 的约束，与 WorkPal 账本未知不重派原则一致）。

**收益/风险**：覆盖所有 AI 辅助点，显著减少超时假死、解析失败导致的整步失败与无效重试；风险低，但需确认企业网关的超时/重试语义避免叠加放大。

### 6.3 P1-1：自愈/示教的语义标签与标注截图证据（仅展示层）

**借用点**：`element-describer.ts:81,91,193-330`（描述 + 回定位校验 + 升级重试）、`recorder-ui-describer.ts:300,400,446,582,633-720`（弱描述过滤、禁止输入值当字段说明、重试校验、加框截图、回退 heuristic）、`box-select.ts:651,749`（画框/编号）、`agent.ts:1933`（多帧日志）。

**建议落点**：
1. **自愈确认卡与试跑/预检证据**：在候选/目标确认界面展示"语义说明 + 标注截图"（编号框对应候选列表）。实现可完全离线：后端用候选几何（`element_evidence`/扫描结果已有 region/rect）与截图做 PIL 标注，存到 `runs/<run_id>/` 或票据目录；语义说明由模型异步生成（可关闭、按 `egress_policy` 审批），并标注 `source=model`、不参与匹配/校验/条件判断。
2. **自愈候选校验仍以现有 `browser.verify_candidate` 为准**：Midscene 的"描述→回验"可作为候选说明质量的辅助过滤（弱描述丢弃、重试有限次），不能新增定位策略或改变 `heal_protocol` 的作用域/票据语义。
3. **`compile_mode="ai"`/示教可读性**：若 AI 编译生成步骤说明/标签，套用两条门禁——拒绝"红框/当前页面/附近"等弱描述；禁止把输入值或敏感字段内容写成字段说明（隐私与准确性双约束）。
4. **可选**：为 `callable_flows`/`ObservedRecipe` 补充面向主 Agent 的简短"操作说明"（来自成功验证后的语义摘要），提升其选流程准确率；同样仅作描述字段，不进 `lock`/指纹/证据。

**收益/风险**：人审自愈/未知行的准确率与效率提升；风险在于模型延迟与出站合规。Midscene 自己因回验耗时在服务端关闭了验证（`server.ts:2122`），因此**必须异步/按需/可关闭，不放在关键路径**。

### 6.4 P1-2：经验与缓存失效卫生规则（核查为主）

**借用点**：`agent.ts:1417-1495`（计划回放失败不回写、清空陈旧 flow）、`task-cache.ts:439-510`（只原地替换明确标 `stale` 的条目、不覆盖仍有效条目）、`caching.mdx`（缓存不是稳定性工具）。

WorkPal 现有设计（草稿修订 CAS、历史链、`TrialEvidenceStore`、`recipe_freshness` 降级重探索、heal 仅单引用 target 可回存）在方向上更强，建议以**核查清单**确认是否补齐以下规则，缺则小改：
- 一次运行/一次探索回合**失败或部分失败**时，由其产生的候选配方/流程草稿/观测配方不得被标记为已验证或 `ai_callable`；未验证产出应显式 `provisional` 或丢弃。
- 已有有效修订/配方在降级重探索或人工修补失败时**不得被覆盖**；沿用"只增修订 + 激活指针切换"的版本语义，失败结果不写回原资产。
- 治愈/修补回存必须绑定完整成功证据与作用域（现状已有单引用与 CAS 约束，保持不变）。

### 6.5 P1-3：运行收尾、清理与结果摘要纪律

**借用点**：`apps/site/docs/zh/midscene-test/execution.mdx` 的失败传播表、LIFO 清理与超时矩阵；`resource-operations.ts` 的未结操作追踪；`running.mdx:137` 的结果目录（`summary.json`/`result.md`）；`sanitize.ts` 的有界摘要。

**建议落点**（核查并轻量补齐，不引入框架）：
- 运行收尾顺序固定且逆序清理（例：解除执行遮罩 → 关闭/回滚本行下载通道 → 释放页签租约），清理本身受总体取消/超时约束，清理失败不得吞掉原错误，需写入运行态/回执；
- 单次运行/批量任务在 `runs/<run_id>/` 已有状态与账本基础上，补一个有界的机器可读摘要（终态、计数、失败分类、清理状态、产物引用），供 UI 与后续回归基线引用（衔接 Skyvern 调研的资产健康度/回归基线建议）；
- 不引入 Midscene Test 的多项目调度/并发模型，避免与现有页签租约、写安全语义冲突。

### 6.6 P2（可选、按需）

1. **有界观测窗口（折中）**：不采用持续 5fps 送模型的观测；只在**探索/验证**需要过程性证据时，于关键动作前后各留 1～2 帧（变化点去重，参照 `ui-observer.ts:561-597` 抽稀思路），作为证据附件供人/后续分析；v2.1 写路径仍以业务回查与账本为准，不引入模型帧断言。
2. **应用知识上下文**：待资产台账/健康度就绪后，再考虑把"导航路径、交互规则、相似内容业务语义"折叠为现有配方/草稿的可选字段（带来源与最近验证时间、仅探索注入、明确"知识非证据"）；不新建独立资产类型。
3. **探索链视觉兜底**：`deepLocate` 两阶段思路仅在确认 canvas/强自定义控件是探索瓶颈时评估，且只能作为只读探索辅助，禁止进入 v2.1 写路径。

---

## 7. 明确不借鉴清单

| 不借鉴项 | 原因 |
|---|---|
| 视觉坐标作为 v2.1 定位/点击依据 | 与 WorkPal 无坐标/无视觉、多策略求交、遮挡命中、元素身份证明的确定性安全模型冲突 |
| XPath 缓存（`LocateCache`）作为定位资产 | 文档自述对 DOM 结构敏感、局限多；WorkPal `TargetLocator` 多策略强于 XPath；保留"坏条目作废"原则即可 |
| LLM 生成 YAML/Playwright/脚本作为回放主资产 | 不可审计、不稳定；WorkPal 的确定性编译（静态提示→白名单 op→校验）更符合政企要求 |
| 录制阶段把输入值与截图送模型生成语义 | WorkPal"录制不存输入值"是隐私硬约束；只能做脱敏、可关闭、合规出站的展示层标注 |
| YAML `javascript` 任意脚本步骤 | WorkPal 非图灵完备 DSL + 沙箱 `transform.py` 是安全优势 |
| MCP Server 下线改 CLI + Skills | Midscene 面向外部编码 Agent；WorkPal 是应用内 ReAct 助手，MCP 工具面是合理架构 |
| Midscene Test 框架 / 多平台模型适配全家桶 / 并发调度 | 体量与定位不匹配；只借其生命周期、清理、摘要与有界序列化纪律（§6.5） |
| 以"缓存"承担经验沉淀 | Midscene 文档明确缓存只是加速手段；WorkPal 的 Draft/Recipe/wb-* 资产模型更强 |
| 用 `descriptionOfTree` 简化版 DOM 描述替代现有观测票据/元素证据 | WorkPal 现有观测与证据体系更严谨，倒退无收益 |

---

## 8. 反思一轮与最终借鉴方案

### 8.1 自审：是否真的适合 WorkPal、是否优雅、是否有增量

| 初稿建议 | 自我质疑 | 反思结论 |
|---|---|---|
| 吸收规划循环/历史预算（§6.1） | 是否只是把 Midscene 默认值搬过来？是否与 DeepAgent 自带机制重复？ | **保留为 P0**：重点是"请求组装层占位 + 回执截断 + 显式预算上限 + 建议降权措辞"四条不变量，而不是照抄 500/50/20 这些具体数字；先核对现有装配，缺哪条补哪条。持久化历史不动，符合"历史可追溯" |
| 吸收模型调用韧性（§6.2） | 企业模型网关是否已做超时/重试？ | **保留为 P0**：即使网关有重试，"解析失败回灌错误"、"请求错误不盲重试"、"完整响应体硬超时"、"降级原因可观测"、"已派发动作不因等待失败重放"通常不在网关层；先核对网关与现有封装，补缺口即可 |
| 语义标注 + 标注截图（§6.3） | Midscene 自己都因耗时关闭了验证；会不会增加时延与出站风险？ | **收缩为 P1 且仅展示层**：不放在关键路径，异步/按需/可关；验证复用现有 `verify_candidate`；禁止把模型描述当证据或定位器；重点价值在"人审自愈/未知行"和"资产可读性" |
| 经验失效卫生（§6.4） | WorkPal 是否已经全部覆盖？是否伪需求？ | **降级为核查清单**：现有 CAS/历史链/试跑证据/配方新鲜度大概率已覆盖主体；只核对"失败产物不得标记已验证/`ai_callable`""坏路径不覆盖有效旧资产"两点，避免重复建设 |
| 运行清理与摘要（§6.5） | 是否属于过度工程？ | **保留为 P1 最小清单**：仅固定清理顺序、不吞清理错误、补有界摘要；不引入框架/并发/调度 |
| 有界观测窗口（§6.6-1） | 5fps 持续截图在 Electron 业务页签 + 送模型是否过重？ | **降级为 P2 / 折中**：只在关键节点留前后 1～2 帧作证据；v2.1 不引入模型帧断言，避免冲击"模型预算为 0" |
| 应用知识上下文（§6.6-2） | 在资产治理缺口未解前新增第 4 类资产是否会加剧分散？ | **暂缓**：折叠进现有配方/草稿可选字段，带来源/验证时间/仅探索注入；不新建资产类型 |
| `deepLocate` 两阶段视觉定位 | 机制优秀，但 WorkPal 定位哲学是 DOM 证据；引入会扩大模型依赖与误点面 | **不推荐优先**：仅保留"若未来 canvas 控件成为探索瓶颈再只读评估" |
| 缓存/XPath 体系、录制生成脚本、Midscene Test 框架、MCP→Skills | 是否值得借鉴架构？ | **不借鉴**：定位不同或 WorkPal 已有更强实现（§5.3、§7） |
| 与 Skyvern 调研/12-26/12-28 设计是否重复？ | "失败经验沉淀/回归基线/读回三态"已有安排 | **不重复提**：Midscene 不涉及失败 episode/回写修订/回归基线；本文 §6.4 只做卫生核查，§6.2 的"解析重试/硬超时/降级观测"是新增局部机制 |

### 8.2 优雅性与最佳实践检查

- **不碰契约**：所有 P0/P1 建议均不新增 v2.1 op、不改 `lock/definition_digest`、不引入坐标/视觉/模型到确定性执行路径；探索与展示层的改动与现有 `PRIVATE_FIELDS`、`egress_policy`、`TrialEvidenceStore`、`ConfirmationTokenStore` 等边界正交。
- **隔离优先**：新增能力以薄 helper 放在 `jiuwenswarm/genesis_workbench/`（模型调用封装、上下文预算、标注截图），不扩散修改 `runtime_bridge.py`/`automation_runner.py` 的大函数；只读展示数据挂在现有候选/回执结构上，不新建资产存储。
- **可验证**：每条规则都能落到纯函数与单测（截断/占位/预算计数/清理顺序/有界序列化），符合仓库测试习惯；无需真实业务站点即可回归。
- **不过度设计**：没有为了"借鉴 Midscene"而引入新架构、新依赖、新运行时（不引入 Node 侧模块，不复制其 monorepo 分层）。

### 8.3 最终借鉴方案（定稿）

| 优先级 | 建议 | 是否影响 v2.1 执行 | 预期提升 | 建议落点（均为现有模块内薄封装） |
|---|---|---|---|---|
| **P0-1** | 探索链上下文与工具回执预算（请求时历史图占位、工具回执截断、探索预算档位、外来文本/规划建议降权措辞） | 否 | 长任务探索更稳、成本可控、降低提示注入面 | `runtime_bridge.py`、`workbench_toolset.py`、`task_execution.py`（新增 helper） |
| **P0-2** | 统一 AI 辅助调用韧性层（完整响应硬超时 + 取消透传、解析失败带反馈有限重试、请求错误不盲重试、任务类型降级可观测、有界错误/报告序列化；核查"已派发不重放"边界） | 否（仅探索/AI 辅助） | 减少超时假死与无效重试、错误可诊断、避免重复副作用 | `jiuwenswarm/genesis_workbench/` 内新增 `model_call` helper；改造 `mcp_executor.py:499`、`refiner.py`、`task_planning.py` 等调用点 |
| **P1-1** | 自愈/试跑语义标签 + 标注截图证据（异步、可关、仅展示；弱描述/输入值泄漏过滤；验证仍用 `verify_candidate`） | 否 | 人审自愈/未知行更准更快；资产说明更清晰 | `heal_protocol.py`、`automation_runner.py` 预检/回执、Electron 候选几何、`TaskMaintenance.tsx`/`TeachingPanel.tsx` |
| **P1-2** | 经验/缓存失效卫生核查清单（失败产物不得标记已验证/`ai_callable`；坏路径不覆盖有效旧资产；保留现有 CAS/票据约束） | 否 | 防经验污染，守住"坏路径不固化" | `task_drafts.py`、`observed_recipes.py`、`recipe_freshness.py`、`callable_flows.py`（核对后小补） |
| **P1-3** | 运行收尾固定逆序清理、清理失败可见、有界运行摘要 | 否 | 提升可恢复性与审计质量 | `run_state.py`、`automation_runner.py`、Electron 执行遮罩/下载/租约收尾 |
| **P2** | 关键节点前后帧证据；应用知识折叠进现有资产字段；探索链视觉兜底评估 | 否 | 可选增强 | 按需评估，不预先建设 |

**如果只做一件事**：先做 **P0-2（含"已派发不重放"核查）**。它跨所有 AI 辅助调用且风险最低，直接减少超时假死与无效重试；紧接着做 **P0-1** 的上下文/回执预算，两者共同托住"自主探索"的稳定性。**P1-1** 是性价比最高的人审体验改进；其余按需推进。**没有从 Midscene 找到能直接补齐"复杂分页/条件批处理/失败经验沉淀/资产回归基线"的方案**，这些仍以现有设计与 Skyvern 调研为准。

---

## 9. 附：WorkPal 改造落点速查

| 建议 | WorkPal 相关入口 | 关键约束 |
|---|---|---|
| P0-1 上下文预算 | [`runtime_bridge.py`](../../../jiuwenswarm/genesis_workbench/runtime_bridge.py)（Agent 装配/回合）、[`workbench_toolset.py`](../../../jiuwenswarm/genesis_workbench/workbench_toolset.py)、[`browser_pool.py`](../../../jiuwenswarm/genesis_workbench/browser_pool.py)（`call_tool`/`ActionLoopGuard`） | 只改模型可见上下文；持久化消息/轨迹不改 |
| P0-2 模型调用韧性 | `genesis_automation/mcp_executor.py`（`create_llm_heal_resolver`）、`genesis_automation/refiner.py`、`task_planning.py`、`workbench_toolset.py`（OCR/视觉/选源） | 不重试已派发动作；超时需可取消；诊断写入现有 `[workbench.diag]` |
| P1-1 语义标签与标注证据 | [`heal_protocol.py`](../../../jiuwenswarm/genesis_workbench/heal_protocol.py)、[`automation_runner.py`](../../../jiuwenswarm/genesis_workbench/automation_runner.py)（heal/预检/回执）、`workbench_element_evidence.cjs` 候选几何、`TaskMaintenance.tsx` | 仅展示层；零派发校验仍以 `browser.verify_candidate` 为准；遵守 `egress_policy`；输入值不进描述 |
| P1-2 经验失效卫生 | [`task_drafts.py`](../../../jiuwenswarm/genesis_workbench/task_drafts.py)、[`observed_recipes.py`](../../../jiuwenswarm/genesis_workbench/observed_recipes.py)、[`recipe_freshness.py`](../../../jiuwenswarm/genesis_workbench/recipe_freshness.py)、[`callable_flows.py`](../../../jiuwenswarm/genesis_workbench/callable_flows.py) | 不改变修订链/指纹/CAS；只补"失败不固化、不覆盖有效旧资产" |
| P1-3 清理与摘要 | `run_state.py`、[`automation_runner.py`](../../../jiuwenswarm/genesis_workbench/automation_runner.py)、Electron `workbench_views.cjs`（遮罩/下载/租约） | 清理逆序、错误可见、受取消/超时约束 |

**Midscene 源码精读索引（相对参考仓根，按建议关联）**：
- 规划/上下文：`packages/core/src/agent/tasks.ts:99-123,674-1021`、`packages/core/src/ai-model/workflows/planning/conversation-history.ts:57-99,328-351`、`standard-planning.ts:147-379`、`packages/core/src/ai-model/prompt/planning/system-prompt.ts:161-167`
- 模型调用：`packages/core/src/ai-model/service-caller/semantic-retry.ts:4-98`、`request-timeout.ts:15-120`、`call-ai.ts:46,202`、`packages/core/src/ai-model/models/model-fallback.ts:6-35`、`packages/shared/src/agent-tools/error-formatter.ts`、`packages/core/src/test-runner/reporting/sanitize.ts`
- 描述与回验：`packages/core/src/element-describer.ts:81-330`、`packages/playground/src/recorder-ui-describer.ts:300-720`、`packages/playground/src/server.ts:94-95,2122`
- 证据与录制：`packages/shared/src/img/box-select.ts:651,749`、`packages/shared/src/recorder.ts:73-102,179`、`packages/core/src/ai-model/workflows/recorder-generation/{yaml,playwright,markdown}.ts`
- 缓存卫生：`packages/core/src/agent/agent.ts:1417-1495`、`packages/core/src/agent/task-cache.ts:439-510`、`apps/site/docs/zh/caching.mdx`
- 清理/测试纪律：`apps/site/docs/zh/midscene-test/{execution,writing,running}.mdx`、`packages/core/src/test-runner/engine/{resource-operations,scope-teardown}.ts`
- 观测与报告：`packages/core/src/agent/ui-observer.ts:29-34,561-597`、`packages/core/src/dump/report-action-dump.ts:172,278`
- 边界与定位说明：`apps/site/docs/zh/provide-application-knowledge-to-gui-agent.mdx`、`apps/site/docs/zh/blog-introducing-instant-actions-and-deep-think.md`、`apps/site/docs/zh/skills.mdx`、`apps/site/docs/zh/mcp.mdx`

---

## 10. 维护说明

- 本文为调研草案，不修改现有契约；若后续采纳某条建议，应在对应 F/B 记录中登记实现与偏差，并同步 [现状基线](./WorkPal应用助理浏览器自动化与轻量RPA设计实现现状_2027-01-01.md) 的相关章节。
- Midscene 更新较快（1.20.x），引用行号可能随版本漂移，按符号（`TaskExecutor`、`ConversationHistory`、`callAiAndParseWithRetry`、`describeElementAtPoint` 等）检索即可。
