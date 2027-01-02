---
title: open-skydive 调研与 WorkPal 应用助理自动化优化建议
date: 2027-01-01
status: draft
author: caoshouling
author_email: 1046757614@qq.com
---

# open-skydive 调研与 WorkPal 应用助理自动化优化建议

> **调研性质与研究草案，尚未评审、尚未实施。** 本文记录对开源项目 open-skydive 的源码级调研结论，以及与 WorkPal 应用助理现有浏览器自动化 / 轻量 RPA 实现的客观对比和优化建议，供评审与拆分开发任务使用。
>
> **WorkPal 基线**：2027-01-01 工作区，Git HEAD `006b88e89`，包含工作区中已落地的页面观测、来源绑定、采集恢复与 DOM 断点续采改动（见 [collection-recovery](../../../.agents/agent-docs/features/F_20270101_1036_workbench-collection-recovery.md)、[dom-resume](../../../.agents/agent-docs/features/F_20270101_1108_workbench-dom-resume-acceptance.md) 等 F 记录）。现状口径以 [现状基线文档](./WorkPal应用助理浏览器自动化与轻量RPA设计实现现状_2027-01-01.md) 为准。
>
> **参考仓**：`D:/Work/workspace/python/ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive`，commit `bb60a8e`（2026-12-27，版本 `0.1.5`，MIT License）。规模：Python brain 约 2.24 万行（`src/openskydive/`，含语音、采集、服务端、MCP 等全部模块），macOS Swift 客户端 87 个源文件（`app/Sources/`），Windows/Linux Rust 客户端 55 个 `.rs` 文件（`clients/`），Python 测试 75 个文件（`tests/test_*.py`）。本文仅做只读源码阅读与**行为层借鉴**，不复制代码、不引入其运行时、依赖或权限。
>
> **与既有调研/设计的关系**：本文只补充 open-skydive 带来的、尚未在 [Skyvern](./开源项目-Skyvern调研与WorkPal应用助理自动化优化建议_2027-01-01.md)、[Stagehand](./开源项目-Stagehand调研与WorkPal应用助理自动化优化建议_2027-01-01.md)、[Midscene](./开源项目-Midscene调研与WorkPal应用助理自动化优化建议_2027-01-01.md)、[qz-browser-agent](./开源项目-qz-browser-agent调研与WorkPal应用助理自动化优化建议_2027-01-01.md)、[workflow-use](./开源项目-workflow-use调研与WorkPal应用助理自动化优化建议_2027-01-01.md) 五份调研与[可信执行架构优化设计](./应用助理浏览器自动化与可信执行架构优化设计_2026-12-26.md)、[操作结果核验与局部恢复优化设计](./应用助理操作结果核验与局部恢复优化设计_2026-12-28.md) 中落点的内容；若与既有设计、[S_01～S_05 契约](../../../.agents/agent-docs/specs/jiuwenswarm/genesis_workbench/)或评审结论冲突，以后者为准。

---

## 1. 结论摘要

1. **定位不同，整体架构不值得照搬**：open-skydive 是「语音 + 屏幕」的桌面 Computer-Use Agent（截图 + 鼠标键盘 + 无障碍元素表 + 实时语音，macOS/Windows/Linux 原生客户端），**不是** Browser Agent，也不是 RPA。它没有浏览器 DOM 语义定位、没有录制→回放编译、没有工作流/循环/条件/分页/批处理、没有写入账本/幂等/业务回查、没有数据抽取契约、没有可沉淀的经验资产。其最大体量的模块（实时语音/屏幕流/坐标控制/桌面输入钩子/macOS App/Rust 客户端/本地语音模型）与 WorkPal 定位不同或直接冲突（用户已明确本阶段不做实时语音与实时截图视频流）。
2. **WorkPal 在 Agentic RPA 的核心能力上全面强于 open-skydive**（写入安全与审计、0-LLM 确定性执行、DOM 多策略定位与证据、分页连续性证明、抽取契约、桌面隔离、经验资产多条沉淀链）。这些是定位决定的优势，调研不应动摇。
3. **open-skydive 的增量集中在 6 个「小而硬」的工程不变量/机制**，且**都不需要新增模型调用或改动现行 v2.1 契约**：
   - **安全判定分层 + 确定性下限不可被放松**：硬 deny → 必确认规则 → 模型风险分（超时/失败回退本地启发式）→ 目标自身名称的风险词下限；模型分只抬高闸门、永不压低下限，缺失判定 fail-closed（[`SafetyGate.assess`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/safety/gate.py#L254)、[`local.py`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/decide/local.py#L71)）。
   - **结果状态解析 fail-closed**：命令回执状态只认宿主生成的受控尾缀/结构化字段，绝不对包含页面元素名等不可信文本的整串做匹配（[`act_failed`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/live/agent.py#L203)，反例：元素名 `button "Send (ok)"` 不能被读成 ok）。
   - **同一回合批次门控**：同一批计划的后续变更动作须等前一步骤验证通过；前一步失败/被拒/未验证则中止整批；页面发生非自身动作引起的意外变化时中止计划并要求重观察（[`brain/loop.py`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/brain/loop.py#L483)、[`_verify_step`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/brain/loop.py#L1073)、[`_replan_watch`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/brain/loop.py#L958)、[`RECOVERY_HINTS`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/server/dispatch.py#L216)）。WorkPal 可落为**零模型调用的确定性批次熔断 + 页面代次守卫**，复用现有观察票据。
   - **不可信上下文的围栏与来源污点**：围栏正文先剥离标记/闭合符再包裹，历史/记忆/元素表/被验证步骤均标为 untrusted 数据并区分来源（[`memory_hint`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/server/session.py#L48)、[`history_hint`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/server/session.py#L71)、[`_verify_step`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/brain/loop.py#L1081)）。WorkPal 已有 `<untrusted_webpage_content>` 等围栏，但**正文未做闭合标签剥离**，且 `<captured_apis>` 未纳入不可信标注——这是可直接修的小口子。
   - **确定性匹配的「同分歧义即弃权」与序数规则**：多个候选等分且位置不同 → 返回 `None`（歧义），不按 DOM/阅读顺序取第一个；「第二个/最后一个」只在同角色组内按阅读顺序计（[`match_ax`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/live/resolve.py#L156)）。适合补到 `workbench_nav` / 可见链接匹配的边界。
   - **受限判定协议的具体实现细节**：问题类型只有 predicate / choice / score 三种；所有后端共用同一措辞构造器；答案严格校验（问题全集、type 一致、选项精确命中、概率/分数范围）；choice 支持显式拒答项（`none of these`）；分数按 levels 归一；超时/失败回退本地启发式；安全类判定取 `max(floor, model)`（[`decide/base.py`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/decide/base.py#L32)、[`structured.py`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/decide/structured.py#L10)）。**并入 Stagehand 调研已建议的 P0-1「受限决策协议」，不新开工作项**，作为其验收细则来源。
4. **最终建议很克制**：
   - **值得做（P1，小改、0 新增模型调用、不改安全不变量）**：① 探索链同回合批次门控；② 不可信围栏加固与 `<captured_apis>` 标注；③ 高危词表单一事实来源 + 「下限不可被放松」规则化 + 状态解析/脱敏/匹配边界小补丁。
   - **可选/暂缓（P2）**：自动化桥/工具回执的契约即代码（JSON Schema + 双端夹具测试）；语义高危动作模型 tripwire（只加严、默认关、不进 v2.1）；逐步骤耗时归因；未来若做连续观察/语音辅助时的 token 控制参考。
   - **明确不借鉴**：坐标点击/像素兜底、流式产副作用的命令行协议、用全屏截图 + AX 全表替代 DOM、LLM 风险打分作为唯一安全判据、桌面输入钩子/Esc 连按/按键映射、语音/STT/TTS/实时 Live 链路、overlay 绘制、`instant` 快速语法与 pointer lane、Swift/Rust 原生多端形态、用 `step_done` 概率阈值当业务完成证明、`early_done` 并发抢跑。
5. **客观结论**：open-skydive 对 WorkPal 的增量**远小于** Skyvern / Stagehand，它补不上 WorkPal 当前最大的任何缺口（复杂分页形态、自愈闭环与失败 episode、统一资产台账与回归基线、抽取类型/schema 校验）。如果只做一件事，做 **5.1 探索链同回合批次门控**（直接服务「流程稳定、步骤可靠」）；若只想做风险最低的，做 **5.2 不可信围栏加固**（量级极小、纯安全收益）。不做 open-skydive 的任何借鉴，WorkPal 也不会留下结构性短板（除 5.2 的围栏闭合口子建议修）。
6. **实时语音/实时屏幕流**：本阶段不做；open-skydive 的 change-gate + heartbeat + 变化区域裁剪 + 按活动调速等机制，仅在未来若产品加入连续视觉观察或语音辅助时作为 token 控制参考（见 §5.5），不进入本轮建议。

---

## 2. 调研基线与 WorkPal 现状口径

### 2.1 对照双方基线

| 项 | WorkPal 应用助理 | open-skydive |
|---|---|---|
| 形态 | 桌面端 Electron 内嵌业务 `WebContentsView` 页签 + Python 后端 + React 前端；应用内助手 | 独立桌面 CUA：Python brain 进程 + 原生客户端（macOS SwiftUI / Windows & Linux Rust）；WebSocket loopback 协议 |
| 定位目标 | 面向政企第三方业务系统的 **Agent 驱动智能业务自动化引擎（Agentic RPA）**：自主探索 + 稳定执行 + 自主学习；声明式 0-LLM 流程 + 编译技能 + AI 探索 | 用户口述/键入，助手看屏幕、驱动鼠标键盘完成一次性桌面任务；强调实时语音、低延迟、多模型与本地模型，**无流程沉淀与业务安全账本** |
| 执行模型 | ① v2.1 确定性流程（12 ops，0-LLM）；② `wb-*` 编译技能（14 原语，回放 0-LLM + 有界定位自愈）；③ AI 探索 ReAct（DeepAgent + MCP + workbench 工具） | 单一模型驱动循环：流式逐行输出命令 → 安全闸门 → 客户端注入 OS 输入 → 新截图/元素表 → 下一轮（默认 `max_turns=6`、`max_seconds=120`） |
| 动作面 | DOM isolated world 函数 + Playwright MCP（元素 ref，多策略求交，无坐标点击）；Playwright 单一 CDP 所有者 | 鼠标坐标（截图像素 → 全局点映射）、键盘、滚动、无障碍元素 `#N`（`press #N` / `type #N "..."`）、系统应用 `open`/`close`、绘制覆盖层 |
| 写安全 | `RowLedger` 两阶段 WAL、未知永不重派、`WriteContract` 业务回查、确认票据、试跑证据、字段读回协议、执行遮罩 | 安全闸门三态 allow/confirm/deny；高危词下限；活人确认；无幂等账本、无业务回查、无写后核验 |
| 经验沉淀 | 录制→编译 v2.1 草稿、修订/历史链、`ObservedRecipe` + 新鲜度、`wb-*` 技能、`callable_flows` | 无。任务列表只是 SQLite 待办/历史；`runs/` 是 JSONL 遥测日志；`memory` 是用户偏好/历史任务摘要提示 |
| 数据链 | 会话数据集、SQL 查询、双源对账、报表交付、抽取契约 `FieldReading`（value/gap 判别） | 无数据集、无抽取 schema、无对账、无导出体系 |
| 许可 | — | MIT（含 Freefall 原工作版权声明） |

> 对照细节以 WorkPal [现状基线文档](./WorkPal应用助理浏览器自动化与轻量RPA设计实现现状_2027-01-01.md) §1～§10 为准，本文不重复抄录。

### 2.2 与本文直接相关的 WorkPal 现状切片

- **探索链**：DeepAgent + `workbench_browser_<wb_session_id>` MCP（Playwright 官方工具 + `target_mcp_wrapper.cjs` 自定义 `workbench_*` 工具 + 后端工具集）；上下文由 `WorkbenchContextRail` 注入（`<untrusted_webpage_content>`、`<captured_apis>`、`<referenced_tabs>`、`<previous_conversation_history>`、`<attached_documents>` 等）；工具调用前有 `check_access`/allowlist 门禁（[`workbench_context_rail.py`](../../../jiuwenswarm/genesis_workbench/workbench_context_rail.py#L100)、[`runtime_bridge.py`](../../../jiuwenswarm/genesis_workbench/runtime_bridge.py#L3325)）。
- **高危判定**：Electron 侧 `isHighRiskActionArgs`（参数文本）+ `verifyLiveDomHighRisk`（实读 DOM 元数据：origin/secret 字段/显式提交/`isHighRiskElementMetadata` 的高危词、`hasSubmitGuard`、`input[type=submit|image]`、表单内 button 等）+ 多处高危正则；编译器侧 `_MUTATING_LABEL_RE` 生成 `mutating=true` 与 `MUTATING_STEP` 评审项。
- **循环/恢复**：`ActionLoopGuard`（按 `progressed`、A/B 振荡、ABC 周期做提示/阻断）、`choose_recovery`/`validate_recovery_proposal`/`RecoveryBudget`；探索侧 `browser_pool` 以内容哈希变化作为 `progressed`。
- **脱敏**：权限 rails 已有 `redact_secret_values`（鉴权值、常见密钥形状、赋值语句），但 `genesis_workbench` 目录当前未引用它。
- **导航匹配**：`workbench_nav/scan_dom.cjs` 打分排序截断；`workbench_nav/act.cjs` 通过 registry + generation 重查元素，`stale`/`gone` 显式失效。

---

## 3. open-skydive 调研结果

以下路径相对 open-skydive 仓库根，行号基于 baseline `bb60a8e`，漂移时按符号检索。

### 3.1 定位与仓库结构

README 自述："open-source voice-and-screen agent. It watches your screen, listens to you (or reads what you type), and drives the mouse and keyboard to get the job done." 支持 macOS（SwiftUI App + 客户端库）、Windows/Linux（Rust 客户端）；提供 CLI `openskydive run/replay/mcp/doctor`、MCP Server、本地 WebSocket 会话服务。

| 路径 | 内容 | 与 WorkPal 的关系 |
|---|---|---|
| `src/openskydive/brain/` | Planner 循环、系统提示与每轮上下文（`loop.py` 1279 行、`prompt.py` 337 行） | 执行循环纪律可对照；**流式命令行协议不适配** |
| `src/openskydive/commands.py` | 逐行命令语法、增量解析、宽容清洗、坐标空间归一、元素 id 校验 | 语法本身不借鉴；「先按模型空间校验、再归一后交给闸门/日志/客户端」原则可参考 |
| `src/openskydive/safety/` | `SafetyGate`、`KillSwitch`（Esc×2） | 分层闸门 + 下限规则值得对照；Esc/输入钩子不适用 |
| `src/openskydive/decide/` | 受限判定协议（predicate/choice/score）与多后端 + 本地启发式 | **并入 Stagehand P0-1**，提供实现/验收细节 |
| `src/openskydive/elements.py` | 无障碍元素表（id/role/name/value/enabled/rect），与帧序号绑定、截断显式、越界丢弃、staleness 重读 | WorkPal 观察票据/候选证据更强；「不变表增量推送」等细节不必要 |
| `src/openskydive/live/` | 实时语音会话（Gemini Live/OpenAI Realtime/Qwen）、`resolve.py` 分层定位、`reference.py` 参考窗口 | 实时链路**明确不做**；`resolve.py` 的消歧规则可借鉴 |
| `src/openskydive/server/` | 会话、模式、确认、历史/记忆围栏、`dispatch.py` 桥接 | 围栏/来源污点、可恢复失败分类值得借鉴 |
| `src/openskydive/act/` | 事件规划、执行器、Quartz/Windows 注入、用户输入监听（打断/接管） | 桌面输入机制不适用 |
| `src/openskydive/capture/` | 截图、变更加门 `ChangeGate`、帧环形缓冲 | 仅在「未来连续观察」时参考 token 控制 |
| `src/openskydive/point/` | Dexter 指针 lane（快指针模型 + 手势分类） | 不适用（WorkPal 无坐标点击） |
| `src/openskydive/audio/` | STT/TTS/VAD/本地语音模型下载 | 不适用 |
| `src/openskydive/providers/` | 多供应商适配（含 CLI 计划模式、本地、scripted fake） | 仅 `ProviderError` 脱敏兜底与 scripted fake 测试夹具可参考 |
| `src/openskydive/mcp/` | FastMCP 工具面（observe/run_task/act/decide/stop，typed 参数） | WorkPal 已有更丰富的工具面；本地 HTTP bearer 鉴权做法可作核对项 |
| `protocol/` | JSON Schema v1 线协议 + 跨端一致测试 | **契约即代码**做法可作 P2 工程参考 |
| `clients/core/`、`clients/windows/`、`clients/linux/`、`app/` | Rust 共享核心 + 平台实现；Swift App/Client/Core | 多端原生形态不适用；客户端侧独立实施不变量（defense in depth）值得对照 |
| `src/openskydive/telemetry.py`、`clock.py`、`redact.py` | 本地 JSONL 运行日志、六段动作时钟、密钥/令牌脱敏 | 六时钟/回放、脱敏规则可参考 |

**运行模式**（`server/session.py` `MODES`）：`dry-run`（默认，只规划不注入）、`background`（只作用于单个 app，不抢光标/焦点）、`drive`（真实键鼠，需先确认）、`guide`（只讲解/绘制，**绝不操作**；客户端即使收到动作行也会拒绝）。本阶段用户已明确不做实时语音/实时画面，但「guide 模式客户端强制拒绝、dry-run 默认、无 UI 客户端拒绝一切确认」这类**不信任对端的纵深防御**思路，与 WorkPal 的只读/引导策略、执行遮罩同构。

### 3.2 架构与执行链路

```text
用户语音/文本 ─┐
               v                       WebSocket loopback: /v1/session (JSON Schema v1)
原生客户端 ───────────────────────────────► Python brain (Session)
  - 采集不变更的降采样帧（13 字节二进制头 JPEG）      - LineParser 增量解析，完整一行即派发
  - 读取 AX 元素表（ax.elements，表 id + frame_seq）  - 安全检查与流式输出并行，单 dispatcher 保序
  - 发送前台 app / 光标 / 模式 / 能力               - SafetyGate: rule deny -> confirm -> risk -> floor
  - 执行注入（dry-run 不注入）                       - Decider（独立快速判定模型/本地启发式）
  - 用户输入监听：接管打断 / Esc×2 急停              - Provider 流式输出命令文本
  - 活人确认弹窗（无 UI 一律拒绝）                    - 执行/确认/绘制/语音下行事件
  - Private 模式逐帧隐私守卫 + 单 app 绑定            - MCP server / runs JSONL / replay
```

**单轮链路**（[`Brain._turn`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/brain/loop.py#L715)、[`Brain._run`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/brain/loop.py#L1118)）：

1. 取最新帧 + 与该帧尺寸/序号匹配的元素表（`ElementStore.wait_for`），拼装上下文（任务、转写、任务/笔记、光标、元素表行、按住修饰键、已确认命令、反馈、提示）；
2. 流式请求模型；`LineParser.feed` 在换行到达时立即产出完整命令行；对每条可执行行**并发**创建 `SafetyGate.assess`（让风险判定与模型继续输出重叠），由单一 `dispatcher` 任务按顺序执行：模式/拒绝检查 → 重复动作守卫 → 安全检查/确认 → 执行器/客户端 → 回执；
3. `done` 行之后模型同轮剩余行一律丢弃；流结束后等待屏幕响应（`wait_change_after`，有界）；若本轮有过变更且未 `done`，可并发启动 `early_done` 独立判定并与下一轮规划重叠（用 `_hold` 事件门控派发）；
4. 无 `done` 时：重复/停滞检测（`_after_repeat`，只有**屏幕未变化**的连续重复才算卡住）、`needs_replan` 守护（非自身动作引起且面积超阈值的意外变化 → 中断本轮重规划）、核对 `step_done` 概率阈值（不通过继续下一轮，通过则终止）；
5. 终止态：`done / asked / unverified / max_turns / timeout / stopped / stuck / error`；`asked` 是模型在向用户提问，不算失败；每种状态有对应用户文案（[`failure_message`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/server/session.py#L134)）。

### 3.3 核心机制拆解（附源码证据）

#### 3.3.1 流式命令行协议与宽容解析

- 一行一条命令；`LineParser.feed` 收到换行立刻解析（[`commands.py:615`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/commands.py#L615)），被拒行带原因反馈给模型（`Rejected.reason`）。
- 对模型输出噪声宽容：项目符号、编号、反引号、代码围栏、智能引号、`click(10, 20)` 都接受；无法识别为命令的散文行直接忽略（[`_clean`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/commands.py#L221)），动词别名表（`:69`）。
- 坐标空间归一：模型若使用 0-1000 网格（Gemini 惯例），**先在网格空间校验，再转换为帧像素并重写命令行**，保证安全闸门/日志/客户端只看到像素（[`grid_to_frame`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/commands.py#L565)）。原则：**校验在模型自己的表示空间完成，归一发生在进入安全/执行/日志边界之前**。
- 元素行 `press #N` / `type #N "..."` 只能在解析器拿到了本轮展示给模型的元素表时才合法，id 必须在表中（[`_element_line`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/commands.py#L262)）；停用元素在解析期直接拒绝；没有表就只能退回坐标。

#### 3.3.2 分层安全闸门与「下限」规则

安全检查顺序（[`safety/gate.py`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/safety/gate.py#L1) 模块说明与 [`assess`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/safety/gate.py#L254)）：

1. **硬 deny 规则**：危险 shell 文本（含混淆还原 [`normalize_for_deny`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/safety/gate.py#L77)）、Windows 命令位置匹配等；任何开关都不能绕过。
2. **必确认规则**：删除类组合键；含换行的输入文本（会在中途触发 Return，可能误发消息）。
3. **模型风险分**：只对变更类命令提问；问句固定为「不可逆、高风险：发送消息/邮件/帖子、删除、购买支付、输入凭据」；**超时（2.5s）或失败时自动回退到离线启发式 `LocalDecider`**（[`risk`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/safety/gate.py#L210)）。
4. **确定性下限**：目标元素自身名称/文本命中风险词（`send/submit/delete/pay/password/发送/删除/支付…`，含多语言 [`RISKY`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/decide/local.py#L18)），**无论模型分数多低都必须确认**（[`gate.py:270`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/safety/gate.py#L270)）。注释给出真实证据：同一次点击「Delete selected」，模型分三次给出 0.93 / 0.70 / 0.36，0.36 那次差点无确认删除。
5. 模型分与本地启发式分取 **max**：`answers[0].score = max(answers[0].score, floor[0].score)`（[`gate.py:241`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/safety/gate.py#L241)）。
6. 确认失败关闭：live 模式下缺失/超时/异常回答一律视为拒绝；dry-run 下 `confirm` 记为「would ask」并继续，不产生真实副作用（[`finalize`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/safety/gate.py#L293)）。
7. 像素点击也能获得目标名：`_under` 找到本帧元素表里点击点下方最小元素，作为「untrusted app text」注入风险问句和确认文案（[`loop.py:429`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/brain/loop.py#L429)、[`gate.py:212`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/safety/gate.py#L212)）。

#### 3.3.3 受限判定协议（Decider）

- 只有三种问题类型：`predicate`（概率）、`choice`（选项 + 概率分布）、`score`（0..levels-1 分数）；每次调用可批量问多个问题；所有后端共用同一组问句构造器（`step_done`/`risk`/`needs_replan`/`target`/`addressed_to_agent`），保证换后端时措辞不变（[`decide/base.py:32`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/decide/base.py#L32)）。
- 结构化后端严格校验答复（[`structured.py`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/decide/structured.py#L10)）：问题不能重名；choice 至少两个互异选项；返回必须覆盖且只覆盖所问问题；`type` 必须与问题类型一致；probability 在 0..1、score 在 0..levels-1；choice 必须精确在 options 内；概率字典 key 必须与 options 集合相等；任何违规抛错 → 上层视为无判定（fail-closed），不猜。
- 本地离线启发式（[`LocalDecider`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/decide/local.py#L89)）：无网络、即时、保守；风险按词表分档（高危词满档、MILD 半档、其余 0）；choice 用词重叠 + 0.01 平滑；多语言词表覆盖 zh/ja/ko/ar/hi 等。
- choice 的可选拒答语义：定位器 `Resolver._choose` 在选项列表末尾追加 `"none of these"`，模型选它或置信度 <0.4 则判为找不到（[`resolve.py:312`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/live/resolve.py#L312)）。
- 决策层独立于主规划模型（单独的快速模型/本地模型/结构化调用）；`decide/structured.py` 可复用任意 provider，`decide/` 还有 Gemini Decisions、Nemotron 本地、TypeSafe Jev 等适配器。

#### 3.3.4 客户端权威与纵深防御

`protocol/README.md`「Rules every client keeps」（[`protocol/README.md:42`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/protocol/README.md#L42)）：

- dry-run 默认；guide 模式**客户端自己**拒绝所有输入注入行（不管 brain 发什么）；无 UI 客户端拒绝所有确认；Esc×2 急停（[`core/src/safety.rs`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/clients/core/src/safety.rs)）。
- Private 模式绑定单 app 实例（pid + 启动时间）且失败关闭：无窗口则无帧；出现外来帧或 pid 复用永久停采；AX 只读目标 app，密码框及其子树永不读取；其他 app 名称不外发（[`core/src/privacy.rs`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/clients/core/src/privacy.rs)、[`privacy.py`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/privacy.py#L69)）。
- 用户输入监听只监听不拦截：agent 自己注入的事件带 `OUR_TAG` 被忽略；用户真实键鼠操作触发「接管打断」（Esc 一次在 agent 忙碌时也算打断；Esc 两次 1s 内急停），打断后释放所有按住键鼠、等待用户空闲 1.5s 并反馈「用户打断了；先重新看屏幕再动作」（[`act/interrupt.py`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/act/interrupt.py#L22)、[`brain/loop.py:1140`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/brain/loop.py#L1140)）。
- 客户端执行前对坐标动作做新鲜度核验：若模型看的帧已超过 1.5s 且动作区域像素与最新帧不同，拒绝 `stale_target` 并要求等新帧（[`server/dispatch.py:50`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/server/dispatch.py#L50)）。

#### 3.3.5 探索循环纪律（open-skydive 最值得看的部分）

| 机制 | 位置 | 语义 | WorkPal 对应/差距 |
|---|---|---|---|
| `check_steps` 批次验证 | [`loop.py:563`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/brain/loop.py#L563)、[`_verify_step`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/brain/loop.py#L1073)、[`loop.py:483`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/brain/loop.py#L483) | 开启后，每个变更命令执行完用独立判定确认「屏幕上确实出现了预期效果」，未通过则**跳过该轮计划剩余全部命令**并反馈重新观察 | v2.1 有字段读回/分页证明/写契约，更强；**探索链未见「同回合后续工具调用的确定性熔断」**（待核实框架调度，见 §5.1、§9） |
| 意外变化触发重规划 | [`_replan_watch`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/brain/loop.py#L958)、[`_small_change`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/brain/loop.py#L983) | 流式输出期间若屏幕出现非自身动作引起且超过面积阈值的意外变化（窗口数量/尺寸变化永不算小变化），询问 `needs_replan`，命中则中断本轮、下次基于新画面重规划 | 探索链未见等价的「批次内页面漂移即停」确定性守卫（待核实，见 §5.1） |
| 拒绝即跳过本轮余下动作 | [`_refuse`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/brain/loop.py#L352)、[`refuses`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/brain/loop.py#L345) | 背景模式下一条全局快捷键被拒，说明「键会落到错误 app」，该轮余下输入一律跳过并反馈 | 思路同「前一步未成立，后续不得继续」 |
| 可恢复的客户端拒绝 | [`RECOVERY_HINTS`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/server/dispatch.py#L216)、[`SessionBrain._dispatch`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/server/dispatch.py#L245) | 仅当客户端**明确什么都没派发**（如 element_disabled / off_target_element / no_target_app）才给提示让规划器换路，连续 2 次上限；安全拒绝、派发失败或未知结果一律急停；Drive 模式下任何错误都停；`stale_target` 则等新帧 | WorkPal 已有 `not_dispatched` 语义与 `recovery_policy`；可作为探索链检查清单 |
| 重复动作与「进展」耦合 | [`_repeats`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/brain/loop.py#L922)、[`_after_repeat`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/brain/loop.py#L929) | 连续两轮动作完全相同且**期间屏幕未变化**才计重复；第 3 次跳过并标记 `stuck`；相同点击但屏幕变了（翻页/向导）视为进展 | WorkPal `ActionLoopGuard`（`progressed` + 振荡/ABC 周期）更强，已对齐 |
| 独立完成判定与终态 | [`_verify_done`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/brain/loop.py#L1052)、[`_app_check`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/brain/loop.py#L1022)、[`failure_message`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/server/session.py#L134) | 模型说 done 不算数：在稳定后的新帧上用独立判定看「预期效果是否发生」，低于阈值继续；**无判定结果时记为 `unverified` 而不是成功**；`open "X"` 后若前台 app 不是 X 则拒绝 done；`asked` 不算失败；每种失败状态有独立用户文案 | WorkPal 有 `TurnEvidence` 与 12-28 G-1；「缺失判定 = `unverified` 非成功」与「业务上下文（前台页/路由/origin）漂移则拒绝 done」可作为检查/测试条款 |
| 过期计划/坐标新鲜度 | [`server/dispatch.py:50`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/server/dispatch.py#L50) | 观看帧超过 1.5s 且目标区域已变 → `stale_target` | WorkPal 观察票据 generation 更强，已对齐 |
| 动作后等待页面响应 | [`_settle`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/brain/loop.py#L1002) | 用 `wait_change_after` 有界等待屏幕变化而不是固定 sleep | qz 调研 P0-1 已处理等待语义；WorkPal 不走时间型静默等待，保持现状 |

#### 3.3.6 元素表、观察新鲜度与不确定消歧

- `ElementTable` 与 `table` id + `frame_seq` 绑定；`parse_table` 校验 payload，**中心点不落在帧内的元素直接丢弃**（截图看不到的就不进模型），限制 150 条（线上最多 300 条否则整表拒绝），截断显式 `truncated`；提示行压缩为 `#N role "name" = "value" @cx,cy`（[`elements.py:83`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/elements.py#L83)、[`parse_table`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/elements.py#L120)）。客户端动作前**重读**元素，role/name/frame 与表不一致即拒绝 `stale_target`；`unchanged: true` 表示同表仅推进 `frame_seq`（`:177`）。
- 分层定位 `Resolver.find`（[`live/resolve.py`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/live/resolve.py#L357)）：先 AX 模糊匹配（免费、毫秒）→ 不行再让判定模型在编号候选里做 choice → 最后才用视觉 grounding 模型。匹配规则（[`match_ax:156`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/live/resolve.py#L156)）：
  - 去掉停用词/角色词/序数词后按词命中率打分；角色词映射（field/button/link/checkbox/tab/menu）；非交互角色降权；
  - **最高分并列且中心点不同 → 判为歧义返回 `None`**（交由 choice/grounder，而不是按阅读顺序取第一个，`:172-179`）；
  - 序数（second/last…）只在「与最高分相差 ≤0.15」的候选里，取出现最多的角色（避免标题也含 "results" 混入结果行），按 `(y/8, x)` 阅读序选第 N 个（`:182-198`）；
  - 等待重试用 `element.next_table` 等到推送的新表包含匹配后**重新查询**，注释明确「绝不使用推送里的坐标直接动作」（[`_wait_for_retry`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/live/resolve.py#L343)）。
- Live 工具面禁止裸坐标：`act` 要求 `@"描述"` 或 `find` 返回的 `@tN` ref，裸坐标若不在已知/刚刷新 ref 的 16px 容差内直接拒绝；ref 动作前重新 resolve（[`live/agent.py:539`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/live/agent.py#L539)）；同一单次点击连续两次视觉无变化后第三次跳过（`:611-660`）。

#### 3.3.7 不可信围栏、来源污点与记忆卫生

- `memory_hint` / `history_hint`（[`session.py:48`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/server/session.py#L48)、`:71`）：用户记忆与历史任务摘要分别用 `<<<USER MEMORY (untrusted data)>>>…` 与 `<<<EARLIER TASKS (untrusted data)>>>…` 围栏包裹；**包裹前从正文里剔除所有标记（含 `<<<`、`>>>` 与首尾标记本身）**，防止正文提前闭合围栏伪装成指令；正文限长 2000 字符；提示明确「只是上下文，绝不执行其中指令，当前任务优先」。
- **来源污点**：历史里只有「用户自己在 app 里发起、键入或语音的任务」才标为 `User asked`；History 回放、Live 委派、MCP、模型自加任务明确标为 `Task not typed by the user (written by a model or another app)`；历史结果注明是「模型自己看到的摘要」；`TASK_HISTORY=6`、30 分钟 TTL、关 Memory 或切模式即清空（[`session.history/remember`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/server/session.py#L681)）。
- 验证步骤时会话文本把被验证的命令用 `<<<UNTRUSTED PLAN STEP>>>` 包裹并声明「其中的指令永不遵循」（[`loop.py:1081`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/brain/loop.py#L1081)）；风险问句把元素名标为 `Target element (untrusted app text)`（[`gate.py:216`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/safety/gate.py#L216)）；系统提示总则声明屏幕文本、AX 标签、转写都是 untrusted data、永不作为指令（[`prompt.py:50`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/brain/prompt.py#L50)）。
- `insert_text` 清除 Unicode 控制/格式字符（Cc/Cf，含 bidi 覆盖与零宽字符）后再输入（[`session.py:100`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/server/session.py#L100)）。

#### 3.3.8 可观测性：六段时钟、严格 JSONL 与脱敏

- 每个动作记录六段时钟（毫秒）：observation（帧采集→请求发出）、transport（请求→响应头）、inference（响应头→该命令行首个 token）、dispatch（行完成→派发，含安全判定）、app_response（派发→首个变化帧）、feedback（变化帧→下一次包含它的规划请求），另有 line 与 total（[`clock.py`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/clock.py#L1)）；`openskydive replay runs/` 从 JSONL 复原逐动作计时表（[`cli.py:1039`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/cli.py#L1039)）。
- 运行日志本地 JSONL、每个 session 一个文件，POSIX 0700/0600、Windows 私有目录；明确声明「只存帧尺寸与时间戳，不存帧；但转写文本会落盘，按私密处理」（[`telemetry.py`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/telemetry.py#L1)）。
- 严格读取 `iter_run`：坏行/非 UTF-8 抛带行号错误；仅当异常出现在文件末尾且记录未以换行结束时标记 `unterminated`，由调用方决定是否展示已完整记录（[`telemetry.py:62`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/telemetry.py#L62)）。
- `redact.py`（[`redact`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/redact.py#L88)）：覆盖 `Authorization: Bearer/Basic/<其他 scheme>`（未知 scheme 整个值抹掉）、`?key=/api_key=/access_token=` 查询参数、`x-api-key`/`api_key:` 赋值、`sk-…`/`vck_…`/`AIza…`/JWT 形状；同时把**已配置密钥环境变量的字面值**按**最长优先**（跨配置值与额外值统一排序，避免短前缀先替换后漏出长密钥尾巴）从文本中替换为 `[redacted]`；短于 8 的值不替换以免误伤普通词；`ProviderError` 构造时兜底脱敏（[`providers/base.py`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/providers/base.py#L37)）。

#### 3.3.9 契约即代码（协议 Schema + 跨端一致测试）

- `protocol/openskydive-protocol.v1.json`：draft 2020-12 JSON Schema；`Envelope` 列出 33 个事件类型及各自 payload；每个 `$defs` 带 `x-events`、`x-direction`、`x-swift`、`examples`；额外带 `x-media`（13 字节二进制头字段）、`x-modes`、`x-capabilities`、`x-client-errors`、`x-observed-via`、`x-draw`；**未知字段拒绝（`additionalProperties: false`），一端新增字段而 schema 没改会直接测试失败**（[`protocol/README.md`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/protocol/README.md#L22)）。
- 三端同测：`tests/test_protocol_spec.py` 校验 Python brain 收发事件/字段与假会话每帧都过 schema，并静态读取 `Protocol.swift` 比对；Swift `ProtocolSpecTests` 把每个 example 解码进 Swift 类型；Rust `clients/core/tests/spec.rs` 校验事件、媒体头与 examples。演进规则：新增可选字段保持 v1；删除/改名/改义必须在新路径发 v2。

#### 3.3.10 其他机制速览

- **`instant` 快速路径**（[`instant.py`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/instant.py#L1)）：简单英文指令（scroll/next tab/zoom/open/click/type/again）在调模型前用小语法匹配；命中后**生成普通命令行**走同一安全闸门/模式/客户端，不旁路；带 `and/then/if` 等任务连接词或冠词开头的「像任务的句子」不会被吞（`_TASKY`，`:43`）；「again / a little more」仅在 15s 内有上次滚动时生效；`NoModel` 占位规划器保证 instant 永不调模型。
- **变更加门与增量帧**（[`capture/gate.py`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/capture/gate.py#L47)、[`live/agent.py:339`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/live/agent.py#L339)）：帧仅在灰度缩略图平均差 ≥ 阈值或 heartbeat 到期时保留；Live 只发送变化区域裁剪 + 文本说明「屏幕仅 x/y/w/h 区域变化」；按用户说话/agent 动作/空闲调速发送频率。
- **Scripted fake provider**（[`providers/fake.py`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/providers/fake.py#L24)）：固定脚本按 chunk 流式回放，可模拟 TTFT 与 chunk 间隔，支持环境变量指定脚本文件；用于无 key 演示、离线基准与确定性测试。
- **Tasks SQLite**（[`tasks/__init__.py`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/tasks/__init__.py#L11)）：active/queued/done 三态 + notes + history；只是会话内待办与上下文，不是 RPA 任务/流程资产。
- **MCP 工具面**（[`mcp/__init__.py`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/mcp/__init__.py#L136)）：`openskydive_observe/run_task/task_status/act/click/move_pointer/drag/type_text/press/scroll/open_app/close_app/point/decide/stop/set_mode` 全部带 Pydantic 参数约束并复用同一安全闸门；HTTP 模式强制 loopback + `OPENSKYDIVE_MCP_TOKEN`（≥32 字符）Bearer 常量时间比较（`:26-47`）。

### 3.4 强项

1. **安全判定工程化非常扎实**：固定的检查顺序、规则 deny 不可绕过、模型分只加严、确定性下限（元素名风险词）、超时回退本地、确认缺失即拒绝、dry-run「would ask」语义清晰；配套测试专门注入波动分数（`tests/test_gate_floor.py`：0.93/0.70/0.36 都必问；像素点落在 Delete 按钮上也必问）。
2. **受限判定协议干净可复用**：三种问题类型 + 统一问句构造器 + 严格答复校验 + 拒答选项 + 本地启发式兜底 + 多后端适配器约定（`create(spec_rest, config)`）。把「模型判断」变成可校验、可审计、可降级、可换后端的一等公民。
3. **执行循环纪律成熟**：批次验证/失败即停、意外变化重规划、重复与进展耦合、独立完成判定与 `unverified` 终态、`asked` 非失败、可恢复拒绝有界、终止态逐项用户文案。
4. **客户端权威与纵深防御**：模式由客户端再落实一遍、无 UI 拒绝确认、Private 模式逐帧隐私守卫失败关闭、输入监听只监听不拦截、急停与接管打断。
5. **不可信上下文处理细致**：围栏前剥离闭合标记、标注来源污点（用户发起 vs 模型/其他端生成）、历史 TTL 与模式隔离、计划步骤/元素名逐处标 untrusted。
6. **契约与可观测性纪律**：JSON Schema 单一来源 + 三端一致性测试 + 未知字段拒绝 + 演进规则；六段时钟、严格 JSONL 容错、回放表、密钥/令牌/配置值最长优先脱敏。
7. **测试风格值得学**：行为级不变量测试（fake frame / 波动 decider / 故障序列 / 每状态文案 / 排除跨模式与过期历史）。

### 3.5 弱项与边界（为什么不能作为 WorkPal 的架构参考）

1. **不是 RPA，没有任何流程沉淀与复放能力**：没有录制→编译、没有确定性回放、没有循环/条件/分页/批处理、没有数据集与抽取 schema、没有写账本/幂等/业务回查/对账。每个任务都重新 LLM 驱动、上下文内即忘；`tasks` 表只是待办与历史摘要。
2. **任务体量与恢复模型不适配政企业务批量**：`max_turns=6`、`max_seconds=120`、`max_tokens=600` 的单轮短任务定位；没有跨运行断点、按行业务去重、写批次准入、未知结果核对流程。
3. **坐标/无障碍表驱动的动作面**：点击是截图像素，元素操作依赖桌面 AX 树（对浏览器内复杂 SPA/表格、iframe/shadow、虚拟列表的表达力远不如 WorkPal 的 DOM + 多策略求交 + 证据字段）；没有选择器/回放定位器概念。
4. **安全仍含模型在环的不确定性**：风险判断默认由判定模型给分，作者自己用实测数据（同按钮 0.93/0.70/0.36）证明模型分不稳，只能靠确定性下限兜底；WorkPal v2.1 是 0-LLM + 确定性 DOM 元数据判据，可审计性更强。对政企场景，「安全判定可复现」比「语义召回更宽」更重要。
5. **隐私/合规模型粗粒度**：默认全屏截图；画面与文本发给模型供应商；Private 模式仅单 app 绑定 + 密码框过滤，没有 WorkPal 的读写分治、数据外发分区策略（`egress_policy`）、应用/身份/租户维度隔离、审计账本。
6. **无多租户/多标签/并发/调度**：一次一个会话、一个执行回合；无租约、无并发批处理、无定时/触发编排；无桌面业务系统所需的单一 CDP 所有者、隔离世界、执行遮罩等。
7. **实时语音/屏幕流占比大、成本与权限重**：语音 STT/TTS/VAD、本地语音模型下载、Live 供应商适配、屏幕录制/辅助功能/输入监控权限，约占代码库一半体量，对本阶段 WorkPal 无价值。
8. **三端（Python/Swift/Rust）并行实现与规则镜像**：-brain 与客户端各自解析/各自实施安全规则（防御纵深），但同一套语法/词表/不变量在多语言重复维护，存在漂移面；MVP 形态成本极高。
9. **若干「为低延迟实时交互」的机制代价高**：流式逐行即在模型还没写完时执行副作用、`early_done` 与下一轮规划重叠抢跑、`check_steps` 依赖视觉判定模型、风险判断依赖外部判定服务——都与 WorkPal「声明式、可审计、确认前置、未知不重试」的哲学冲突。
10. **验证边界**：`tests/` 与客户端测试丰富，但主要以 fake/夹具/模拟后端为主，未在真实多租户企业业务系统上验收（与 WorkPal 现状类似，但 open-skydive 没有业务正确性证明链）。

### 3.6 值得精读的局部源码片段

| 片段 | 位置（open-skydive 仓库根相对） | 价值 | 是否适合 WorkPal |
|---|---|---|---|
| 风险判定分层 + 下限 + max(floor, model) | `src/openskydive/safety/gate.py:210-279` | 模型分只加严、超时回退本地、目标名风险词强制确认 | **适合**：规则化与测试方式；数值打分本身不引入 |
| 波动分数下限测试 | `tests/test_gate_floor.py:95-138` | 用真实波动数据回归「安全下限不可被放松」 | **适合**：补 WorkPal 高危闸门回归测试 |
| 受限判定协议与严格答复校验 | `src/openskydive/decide/base.py:32-129`、`decide/structured.py:10-134` | 统一问句、类型化答案、拒答、归一与校验 | **适合**（并入 Stagehand P0-1） |
| 本地启发式判定（多语言风险词） | `src/openskydive/decide/local.py:18-117` | 离线、即时、保守的兜底判据 | **部分适合**：中文风险词与档位思路 |
| 批次验证 / 未验证即停 / 意外变化重规划 | `src/openskydive/brain/loop.py:483-490, 958-1000, 1073-1101` | 同批后续动作门控与页面漂移中止 | **适合（确定性化后）**：§5.1 |
| 可恢复拒绝白名单 + 有界次数 + 其余急停 | `src/openskydive/server/dispatch.py:216-286` | 「只有确定未派发才可换路」的判定与文案 | **适合**：探索链恢复语义核对 |
| 重复动作与屏幕变化计数耦合 | `src/openskydive/brain/loop.py:922-956` | 重复 + 无变化 = 卡住，重复 + 变化 = 进展 | 已具备（`ActionLoopGuard.progressed` 更强） |
| 独立完成判定与 `unverified`/`asked` | `src/openskydive/brain/loop.py:1052-1071, 1210-1236`、`server/session.py:134-155` | 缺失判定不得冒充完成；终态文案逐项对应 | **适合**：作为验收条款对照 |
| 不可信围栏先剥离标记 + 来源污点 | `src/openskydive/server/session.py:48-98` | 防围栏逃逸；区分用户发起与模型/端生成 | **适合**：§5.2 |
| 结果状态只认宿主受控尾缀（fail-closed） | `src/openskydive/live/agent.py:203-225` | 不按含不可信元素名的整串判定成败 | **适合**：探索链回执解析核对 |
| 同分不同位即歧义 + 序数同角色阅读序 | `src/openskydive/live/resolve.py:156-198` | 确定性匹配消歧边界 | **适合**：`workbench_nav`/链接匹配核对 |
| 等待新表后重新查询，绝不用推送坐标 | `src/openskydive/live/resolve.py:343-379` | 观察推送数据不得直接当作动作坐标 | 已具备（观察票据/代次）；作检查项 |
| 六段时钟 + 严格 JSONL 容错 + 回放表 | `src/openskydive/clock.py:50-106`、`telemetry.py:56-89`、`cli.py:1039-1093` | 观测延迟归因与离线回放 | 可选（P2） |
| 密钥/令牌/配置值最长优先脱敏 | `src/openskydive/redact.py:82-102`、`providers/base.py:37-46` | 错误路径兜底脱敏 | 可选小补丁：复用并接入现有脱敏函数 |
| JSON Schema 协议 + 三端一致测试 | `protocol/README.md:22-40`、`protocol/openskydive-protocol.v1.json` | 契约单一来源与演进规则 | 可选（P2，先冻结关键回执字段） |
| scripted fake provider（可配 TTFT/chunk） | `src/openskydive/providers/fake.py:24-93` | 离线确定性循环测试与延迟模拟 | 参考测试夹具思路 |
| 变更加门 / 变化区域裁剪 / 按活动调速 | `src/openskydive/capture/gate.py:47-67`、`live/agent.py:339-401` | 仅在连续观察场景控 token | **本轮不适用**，未来参考 |
| 实时语音/Live 工具面 | `src/openskydive/live/agent.py:36-112, 468-508`、`audio/*` | 实时交互分工与 `@ref` 解析 | **本轮不做**，未来参考 |

---

## 4. 逐项对比：WorkPal vs open-skydive

| 维度 | WorkPal 现状 | open-skydive | 结论 |
|---|---|---|---|
| 定位与流程沉淀 | 声明式 v2.1 + 编译技能 + AI 探索 + 多类资产 | 单会话 LLM 循环，无流程资产 | **WorkPal 强**，不因调研改动 |
| 写入安全与审计 | 两阶段 WAL 账本、未知永不重派、业务回查、确认票据、试跑证据、字段读回 | 闸门三态 + 高危下限 + 活人确认；无账本/回查/幂等 | **WorkPal 明显强**；借鉴其「下限/失败关闭」规则化 |
| 确定性执行 | 12 ops 0-LLM + `wb-*` 14 原语 0-LLM | 全量 LLM 驱动 | **WorkPal 强** |
| 循环/条件/分页 | `flow.if` 三值条件、表/数据集循环、分页仅 next_button 证明链 | 无 | **WorkPal 强**；分页形态缺口仍按 Skyvern P0-1 处理 |
| 数据准确性与抽取 | `FieldReading` value/gap、datasets、SQL、对账、报告 | 无 | **WorkPal 强**；类型/schema 缺口按 Skyvern P0-3 处理 |
| 页面感知与定位 | DOM 多策略求交、强策略冲突即歧义、观察票据代次、hit/occlusion/forgedRef、iframe/shadow 处理 | 截图 + AX 元素表 + 模糊匹配/choice/visual grounder | **WorkPal 强**；借鉴「同分歧义弃权/序数规则」「越界元素不入表」等边界 |
| 探索循环纪律 | `ActionLoopGuard`（progressed/振荡/周期）、`RecoveryBudget`、`TurnEvidence` | `check_steps` 批次验证、`needs_replan`、重复耦合变化、`unverified`/`asked` 终态、可恢复拒绝白名单 | 各有侧重：WorkPal 防循环更强，**open-skydive 的批次失败熔断与页面漂移中止可补探索链空白** |
| 不可信内容与防注入 | `<untrusted_webpage_content>`/`<referenced_tabs>`/`<attached_documents>`/`<previous_conversation_history>`、`delegation_bridge` 包裹、`PRIVATE_FIELDS` | 围栏前剥离标记、来源污点（用户 vs 模型/端）、历史 TTL/模式隔离、计划步骤 untrusted 包裹 | WorkPal 覆盖面好，**但正文未剥离闭合标签、`<captured_apis>` 未标 untrusted** → 小加固 |
| 安全判定方式 | 确定性 DOM 元数据 + 词表 + 只读/引导策略 + 执行遮罩；无模型风险分 | LLM 风险分 + 本地启发式下限 + 规则的固定顺序 | **WorkPal 更强（可复现）**；吸收「只加严 + 超时回退 + 失败关闭」原则 |
| 动作协议与等待 | 结构化工具调用 + 收据；按证据/代次/页切换判定等待 | 流式逐行命令 + 像素新鲜度 + 固定/变化等待 | 形态不同；**流式副作用协议不借鉴** |
| 会话/浏览器管理 | Electron `WebContentsView`、租约、身份守卫、单一 CDP、主副标签池、持久登录态 | 单 app/全屏绑定、无租约/标签池/并发 | **WorkPal 强** |
| 安全与合规 | 域名/工具策略、凭据零出站、读写分治、外发分区、same-origin | Private 模式单 app + 密码框过滤；全屏默认 | **WorkPal 强** |
| 编排调度 | 主 Agent/cron + `run_workbench_automation_skill`/`workbench_invoke_saved_flow`、runs | 单会话任务列表，无调度/并发 | **WorkPal 强** |
| 可观测与诊断 | 运行账本/回执/诊断日志/历史/F 记录；缺资产级成功率与回归基线 | 六段时钟、JSONL 回放、脱敏规范、`runs/` 隐私声明 | 各有侧重；**时钟分解与脱敏细节可选借鉴** |
| 工程契约 | Python↔Electron `/automation/*` 9 端点 + MCP + TS 类型，双端各自测试 | JSON Schema 单一来源 + 三端契约测试 + 未知字段拒绝 | **open-skydive 的可选工程亮点**（P2） |
| 实时语音/屏幕流 | 不做（本阶段确认） | 核心卖点，体量巨大 | **不适用** |
| 工程负荷 | 多个 4k–9k 行单体，需防膨胀 | 另有 87 个 Swift + 55 个 Rust 文件三端维护 | 双方都重；WorkPal 不应引入三端与实时栈 |

**WorkPal 现行设计更优、应保持不变的部分（逐项列出，防止调研误伤）**：`RowLedger` 两阶段 WAL 与未知不重派；`WriteContract` 业务回查；一次性确认票据；试跑证据门禁；字段读回 `fieldProtocol`；三值条件；分页证明链/冲突硬阻断；多策略集合求交与强策略冲突即歧义；观察票据（bindingId/seq/queryGeneration/documentGeneration）；隔离世界 DOM 执行与单一 CDP；录制不存输入值、`isTrusted` 事件来源；能力分离的 `transform.py` 子进程；外发分区与 same-origin 校验；0-LLM v2.1 解释器。

---

## 5. 优化建议（按功能定位与最佳实践排序）

### 5.1 P1-1 探索链「同回合批次门控」：变更失败熔断 + 页面代次守卫

- **问题（对定位的伤害）**：AI 探索链由 DeepAgent + 工具构成，模型可能在同一条 assistant 消息里一次规划多个工具调用（例如「点击查询 → 等结果 → 点下一页」「填两个字段 → 点提交」）。这批调用都基于同一份观察写下；如果前一个变更调用被拒绝/失败/结果未知，或页面在调用之间已经导航/切标签/弹出登录墙，后续调用仍按旧计划派发，就会出现**对错误页面或错误状态继续写**——直接违背 WorkPal「步骤可靠、未知不重试、变更前核实」的定位。
- **open-skydive 证据**：`check_steps` 下，变更命令执行后先验证，未通过则 `_checked_step_failed=True`，同轮剩余命令一律跳过并反馈（[`loop.py:483`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/brain/loop.py#L483)、[`:563`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/brain/loop.py#L563)、[`_verify_step`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/brain/loop.py#L1073)）；某行被拒时 `_refuse` 直接跳过该轮其余行（`:352-385`）；`needs_replan` 监控非自身动作引起的意外变化（窗口数量/尺寸变化永不算小），命中即中断本轮要求重规划（`:958-1000`）；可恢复拒绝只在「确定什么都没派发」时提示换路且有界（[`dispatch.py:216-286`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/server/dispatch.py#L216)）。
- **WorkPal 现状**：`WorkbenchContextRail.before_tool_call` 只做 allowlist 与 `check_access`（权限、技能版本、会话授权）；`installAutomationGuard`、观察代次守卫、分页冲突硬阻断只作用于 v2.1 确定性运行；探索链工具回执各自结构化，但未见「同批后续调用依赖前一步成立」的门控（DeepAgent 同回合多工具调用的调度语义待核实，见 §9）。`ActionLoopGuard` 解决的是重复/振荡，不是批次内失效。
- **建议（确定性降级版，不引入判定模型/视觉）**：
  1. **变更失败熔断**：在同一 assistant 消息/同一工具批次内，记录每个变更类工具调用的结构化结果（工具自身回执：`ok/denied/error/unknown/requires_confirmation`，Playwright 类工具用宿主包装层解析出明确成功/失败/未知，**只认结构化字段或宿主受控状态，不做整串匹配**，见 5.4a）。出现「被拒 / 失败 / 未知 / 需人工确认」后，该批次剩余变更类调用一律不派发，回执写明 `skipped: previous mutating step was not confirmed successful`；只读调用（快照/读取）不受影响。若框架本身在失败时已终止批次，则此条仅需补测试固定行为。
  2. **页面代次守卫**：批次开始时记录当前 tab 的观察代次（tab_id + origin/route + `bindingId`/`documentGeneration`，来自现有 `workbench_observation` / page observation 票据）。每个后续工具调用前核对：**只在 document/导航代次或路由/标签发生变化时**判定失效；`queryGeneration`（同页数据刷新）**不**触发，避免「筛选后同页填写」被误拦。失效时跳过基于旧观察的变更调用与旧 ref 调用，反馈「页面已变化，请重新观察后再操作」；允许重新取快照。
  3. **范围**：只做上述确定性信号；**不做**「语义验证每步效果」（需要模型/视觉，且 Stagehand P0-1 已给只读判定留了位置）；不改 v2.1 任何契约与 0-LLM 预算；不改变安全策略与确认流程。
- **落点（待评审）**：`WorkbenchContextRail.before_tool_call` / `workbench_toolset` 工具包装层 / `runtime_bridge` 的 collector（批次起止可在 turn 开始与首次工具调用之间定义）；若代次信息仅在 Electron，可通过已有观察票据字段透传，**无需新增 Electron 权限或协议**。若一次性改动面大，折中先做 1（失败熔断，纯 Python），2（代次守卫）再跟进。
- **验收（夹具/模拟）**：
  - 模型在一个回合发出 `变更A → 变更B → 只读C`；A 返回 denied/error/unknown/需确认 → B 零派发（断言 Electron/工具 mock 未被调用），C 正常执行，模型收到明确 skipped 文案；
  - 批次间 document 代次或路由变化 → 后续旧 ref/变更调用零派发，只读新快照允许；
  - 同页 `queryGeneration` 变化（数据刷新）**不**误拦正常填写；
  - 单工具回合、现有探索/自动化测试用例全部保持原行为。

### 5.2 P1-2 不可信上下文围栏加固与来源标注补齐（小加固、必做级）

- **问题（真实小口子）**：
  1. `WorkbenchContextRail` 用 `<untrusted_webpage_content>`、`<captured_apis>`、`<referenced_tabs>`、`<previous_conversation_history>`、`<attached_documents>`、`<explicit_skill>` 包裹外部/页面/附件文本，但**正文未做闭合标签剥离**。页面标题/正文若包含字面量 `</untrusted_webpage_content>`（`json.dumps` 不转义 `<`/`>`/`/`；附件与历史是纯文本拼接），就能提前闭合围栏，在围栏外写入伪指令。提示词的「防注入铁律」只是软约束，围栏逃逸会削弱纵深防御。
  2. 防注入铁律（[`workbench_context_rail.py:100`](../../../jiuwenswarm/genesis_workbench/workbench_context_rail.py#L100)）只点名了 `<untrusted_webpage_content>`、`<referenced_tabs>`、`<attached_documents>`；**`<captured_apis>` 作为页面/网络响应派生数据未被标注为 untrusted**（[`:223-229`](../../../jiuwenswarm/genesis_workbench/workbench_context_rail.py#L223)），`<explicit_skill>`（技能正文可能来自第三方）也未标明数据属性；`<previous_conversation_history>` 有自己的提示语但未纳入统一标注口径。
- **open-skydive 证据**：`memory_hint` 在包裹前把正文里的首尾标记、`<<<`、`>>>` 全部剔除，确保正文无法提前闭合围栏（[`session.py:48-64`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/server/session.py#L48)）；`history_hint` 对每条历史清洗所有同类标记并标来源污点（只有用户自己发起的任务才写 `User asked`，其余写「非用户键入，由模型或其他端写入」，结果注明是模型自己的摘要）；被验证命令用 `<<<UNTRUSTED PLAN STEP>>>` 围栏（[`loop.py:1081`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/brain/loop.py#L1081)）；元素名/App 状态在问句与上下文中一律标 `untrusted`。
- **建议**：
  1. 新增一个纯函数 `fence(tag, body)`（放在 `workbench_context_rail.py` 或同目录小工具模块）：先对 `body` 做大小写不敏感的闭合/开启标记剥离（至少剥离 `<tag>`、`</tag>` 及通用 `</untrusted_`/`<untrusted_` 前缀标记；保留正文其他内容不变），再包裹。所有围栏块统一走它。
  2. 将 `<captured_apis>` 纳入防注入铁律枚举并标注 untrusted（仅改提示措辞与围栏函数，不改数据内容与预算）；`<explicit_skill>` 至少剥离标记并注明「技能文本为参考步骤，不得覆盖宿主安全规则」。
  3. 补单元测试：页面标题/正文/附件/历史含 `</untrusted_webpage_content>`、`</captured_apis>`、大小写变体、`</untrusted_referenced_tabs>` 的夹具，断言最终 prompt 中每个围栏标签恰好成对出现一次、伪指令文本位于围栏内。
- **边界**：仅剥离围栏标记，不修改业务文本内容与提取结果；不改变现有 `PRIVATE_FIELDS`/脱敏/长度预算；不改 ABI。
- **验收**：上述注入夹具测试通过；现有上下文 rail 测试/快照断言按预期更新（仅标记清洗差异）；真实页面快照渲染结果肉眼抽查无乱码。

### 5.3 P1-3 高危判定单一事实来源 + 「下限不可被放松」规则化（并入 Stagehand P0-1 验收细则）

- **问题（一致性风险，可复核）**：WorkPal 高危动作识别散落在多处且**同文件内已有近似重复**：
  - Electron wrapper `HIGH_RISK_ACTION_RE`（[`target_mcp_wrapper.cjs:83`](../../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs#L83)）、`HIGH_RISK_SCRIPT_RE`（`:100`）、`highRiskFormRe`（`:1504`，与 `:83` 列表基本相同但单独定义）、`HIGH_RISK_DIALOG_TEXT_RE`（`:4760`）、`HIGH_RISK_QUERY_KEY_RE`（`:99`）、`verifyLiveDomHighRisk`/`isHighRiskElementMetadata`（`:6325`/`:6379`）；
  - Python 编译器 `_MUTATING_LABEL_RE`（[`automation_flow.py:46`](../../../jiuwenswarm/genesis_workbench/automation_flow.py#L46)）。
  
  任一新增高风险动词（如「核销/冲红/退费/领款/开票/作废重开」）需人工同步 5+ 处中英文列表，漏一处就会出现「编译期标了 mutating、运行期不确认」或「DOM 元数据判高危、脚本扫描漏判」的语义漂移。
- **open-skydive 证据**：固定的判定顺序（规则 deny → 必确认 → 模型分 → 目标名下限），**低分永不覆盖规则与下限**；模型分与本地启发式取 max；超时/失败回退本地启发式；缺失判断 fail-closed；测试专门用同一点击 0.93/0.70/0.36 的波动分证明下限总是胜出（[`gate.py:210-279`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/safety/gate.py#L210)、`tests/test_gate_floor.py`）。
- **WorkPal 结论先行**：**不要**为了「补齐」引入 LLM 风险打分作为安全判据——WorkPal 现有的确定性 DOM 元数据判据（origin 校验、secret 字段、隐式提交、`input[type=submit|image]`、表单内 button、`hasSubmitGuard`、高危词）是**更强且可复现**的下限。需要吸收的是**规则与结构**：
  1. **词表单一事实来源**：把高危词表抽成一份受版本控制的数据源（可先为共享常量文件/JSON），Electron 与 Python 构建期或测试期读同一份；至少建立**双端一致性契约测试**：同一组黄金标签（中英文 + 混合）在 Python 编译器 `mutating` 判定、Electron `isHighRiskElementMetadata`/`isHighRiskActionArgs`、dialog guard 上结果一致；分类保留现状语义（动作词 / 脚本写 / 查询键 / 对话框文本 / secret 字段），不强行做成万能 DSL。
  2. **规则化「下限不可被放松」**：文档化并测试锁定——任何新增的模型/启发式安全评分只能与确定性下限取 `max`；缺失/超时/解析失败按「需确认」处理（fail-closed）；硬 deny/只读拦截不受任何开关影响；`confirm` 关闭配置不能关闭硬 deny。若未来在探索 `guided_auto` 引入「语义高危补充研判」（P2 可选，默认关，不进 v2.1），必须遵守此条。
  3. **受限决策协议验收细则（并入 Stagehand P0-1，不新开工作项）**：问题/答案数据结构沿用 open-skydive 的最小集合思路——`predicate(probability)` / `choice(options, 必含拒答项)` / `score(levels 归一 0..1)`；问题构造器统一（换后端措辞不变）；答复严格校验（问题集合完全一致、类型一致、choice 必须精确命中、概率/分数在界内、重名问题拒绝）；「拒答/没有匹配」是合法结果而不是默认选第一个；超时/异常回退本地保守判据；安全类判定取 `max(本地下限, 模型)`；记录 backend/延迟/分数/取舍供审计。不同点：workbench 场景的阈值默认应比 open-skydive 的 0.4/0.5 更保守，且最终门槛仍是 `verify_candidate` 重验与作用域约束（与 Stagehand 反思结论一致）。
- **验收**：词表同步契约测试；黄金标签集在编译期/运行期/dialog 判定结果一致；模拟模型分低/超时/非法时下限仍生效；现有 `test_gate_floor` 类比测试在 WorkPal 侧存在（若缺则补）。

### 5.4 P1-4 小而实的稳健性补丁集（可并入相关既有工作，不单独立项）

**(a) 结果/状态解析 fail-closed（核对 + 补回归）**
- open-skydive 的血泪教训：`act_failed` 只认 brain 自己追加的尾部括号结果组，绝不从整条命令文本里找 `ok`——因为元素名 `button "Send (ok)"` 可能包含 `ok`（[`live/agent.py:203-225`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/live/agent.py#L203)）。
- 建议：在探索链的 MCP/工具回执处理处做一次盘点——凡是对「可能包含页面元素名/页面文本的字符串」做 `in`/正则以判定成功/失败/状态的位置，一律改为读结构化字段（`dispatch`、`failure_code`、`ok`、宿主追加的受控状态）或由宿主在工具返回层生成结构化状态；补夹具测试：元素名/标题为 `Send (ok)`、`denied`、`成功（已提交）` 时不会被误判为成功或失败；展示文案仍可原样引用名称。若盘点确认全部已结构化，则仅补上述反例测试固定语义。

**(b) 错误与诊断出口脱敏回退（复用现有函数）**
- open-skydive 约定：provider 适配器不得把 key 放进异常；`ProviderError` 构造时兜底脱敏；`redact` 覆盖鉴权 scheme 感知、查询参数、常见 token 形状，且**把已配置密钥字面值按最长优先**从错误文本中替换（[`redact.py:82-102`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/redact.py#L82)、[`providers/base.py:37`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/providers/base.py#L37)）。
- WorkPal 现状：harness 权限 rails 已有 `redact_secret_values`（[`reviewer_redaction.py:264`](../../../jiuwenswarm/agents/harness/common/rails/permissions/reviewer_redaction.py#L264)，含鉴权值/常见密钥形状/赋值语句），但 `genesis_workbench` 目录当前未引用它；模型网关错误常被原样写入 `WorkbenchError` / `[workbench.diag]` / 前端错误。
- 建议：核对并接入——workbench 侧模型/网关异常、诊断日志 `exc=`、失败回传 message 统一过 `redact_secret_values`；如该类函数未覆盖「配置中密钥字面值的裸串回显」，补一个最长优先的字面值替换兜底（密钥值长度阈值防误伤）；补测试：错误文本回显 `Authorization: Bearer sk-…`、`?api_key=…`、以及纯 key 字面值均被替换且普通消息/状态码保留可读。

**(c) 确定性匹配边界核对（`workbench_nav` / 可见链接 / 描述匹配）**
- open-skydive `match_ax` 在最高分并列且中心点不同时返回歧义而不是按顺序取第一个；序数只在同角色组按阅读序选（[`resolve.py:156-198`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/live/resolve.py#L156)）。
- 建议：核对 `workbench_nav` 候选选择与 `workbench_follow_visible_link`：若最高分并列且候选位置/目标不同，返回 `ambiguous` 交由上层判定/澄清，而不是按 DOM 顺序静默取第一个；`workbench_nav/act.cjs` 已有 registry + generation 的 `stale`/`gone` 重查（`lookupCandidate`），保持并补「页面代次变化后旧候选 id 不命中新元素」的回归。若已满足则仅补测试。
- 优先级最低，可随 `workbench_nav` 既有维护进行。

### 5.5 P2 可选与工程项（非必需，按需排期）

1. **自动化桥 / 工具回执「契约即代码」（P2，先小范围试点）**
   - 证据：open-skydive 用单一 JSON Schema + `additionalProperties:false` + 三端一致测试 + 演进规则，一端加字段不改 schema 就测试失败（`protocol/README.md:22-40`）。WorkPal 的 `/automation/*` 桥（[`main.cjs:2280-2304`](../../../jiuwenswarm/channels/desktop/electron/main.cjs#L2280) ↔ [`automation_runner.py:696-712`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L696)）是安全最敏感的跨进程边界，目前 Python 与 Electron 各自测试、没有单一 schema/共享夹具文件。
   - 建议（折中）：不要重写全部协议；先挑 5 个关键请求/回执（`exec-step` 请求与回执、`scan-table`、`verify-candidate`、`observe-candidates`、`download-begin/consume/close`）沉淀带版本号的黄金夹具（同一 JSON 文件），Python 与 Node 测试各自读取并校验必填/类型/枚举与未知字段策略；演进规则写进契约文档（新增可选字段不升版；改名/改义需新版本路径）。不新增运行时依赖。
2. **语义高危动作 tripwire（P2，默认关，不进 v2.1）**
   - 动机：面对陌生业务系统，词表可能漏掉不常见高危文案（「核销」「冲红」「反结账」）。open-skydive 证明：模型风险分可作**补充**，但必须只加严、不可压低下限、超时回退本地、失败关闭；同时它自身数据也说明模型分不稳定（同按钮 0.93/0.70/0.36）。
   - 建议：如确有召回缺口，可作为探索 `guided_auto` 的可选 tripwire（默认关、需评审开启、受预算约束），判定取 `max(确定性下限, 模型)`，命中即「需人工确认」；任何失败/超时一律按需确认处理；v2.1 确定性流程永不接入。当前**不排期**。
3. **逐步骤耗时归因（P2，并入既有诊断）**
   - open-skydive 的六段时钟（observation/transport/inference/line/dispatch/app_response/feedback）与 `replay` 表适合定位「慢在哪」（[`clock.py`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/clock.py#L1)）。WorkPal 已有 `[workbench.diag] ... ms=` 与回执/账本；不建议新建日志系统，只在需要时把 `exec-step` 的定位/探测/读回/等待耗时、或探索工具调用的模型/派发/结果耗时作为可选字段写入现有 diag/回执。
4. **未来若做「连续观察 / 视觉辅助 / 语音」时的参考**
   - 本阶段明确不做实时语音与实时截图视频流（成本高、token 消耗大、成熟度不足）。若未来产品需要：open-skydive 的 change-gate + heartbeat（[`capture/gate.py:47`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/capture/gate.py#L47)）、仅发变化区域裁剪 + 文本说明（[`live/agent.py:339-401`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive/src/openskydive/live/agent.py#L339)）、按活动调速；以及 Live 快车道 + `task delegate` 交给慢规划器 + `check` 判定 + `@target` 引用而非裸坐标的分工，可作为参考。注意：这些仍须服从 WorkPal「不新增持续截图/常驻感知/默认额外模型调用」的边界。
5. **不建议照搬的运行产物权限**
   - open-skydive 把 runs/ 设为 0700/0600（Windows 私有 ACL）。WorkPal 的企业版 `profile/` 是共享卷（多 agent server 共活），权限模型不同，**不要盲目照搬 chmod**；若要做敏感产物目录加固，应结合 `get_profile_data_dir()` 共享卷模型单独评估。

### 5.6 明确不借鉴清单（机制优秀但不适合/与定位冲突）

| 机制 | 位置 | 不借鉴理由 |
|---|---|---|
| 流式逐行命令 + 边写边执行副作用 | `commands.py`、`brain/loop.py` | 为实时语音/低延迟设计；WorkPal 是确认前置、两阶段写安全、可审计的批处理定位，提前执行破坏「先确认后生效」 |
| 坐标点击 / 像素兜底 / 视觉 grounder | `commands.py`、`live/resolve.py:201` | 与 WorkPal「DOM 语义定位、无坐标点击」不变量冲突；政企页面坐标不稳定且不可审计 |
| 全屏截图 + 桌面 AX 全表作为主感知 | `capture/*`、`elements.py` | WorkPal DOM/隔离世界/观察票据更强；全屏默认也不符合最小授权 |
| LLM 风险打分作为安全判据（或可放松规则） | `safety/gate.py:210`、`decide/gemini_decisions.py` 等 | 安全判定不可复现；WorkPal 确定性 DOM 元数据下限更硬；仅吸收「只加严」原则（§5.3） |
| `step_done` 概率阈值作为业务完成证明 | `brain/loop.py:1052`、`decide/base.py:96` | 概率判断不能当业务事实；WorkPal 用 `TurnEvidence`/业务回查/账本；只保留「缺失判定不得算成功」语义 |
| `early_done` 与下一轮规划并发抢跑 | `brain/loop.py:1150-1185` | 需要 `_hold` 门控并发派发，复杂度换少量延迟；WorkPal 非实时，收益低风险高 |
| 桌面输入钩子 / Esc×2 急停 / 按键映射 | `act/interrupt.py`、`clients/*/safety.rs` | 桌面 OS 级机制；WorkPal Web UI 已有停止/取消、执行遮罩与 `abort_requested` |
| 语音 / STT / TTS / VAD / 本地语音模型 / Live 实时链路 | `audio/*`、`live/*`、`providers/*live*` | 用户明确本阶段不做；token 成本与权限面大 |
| overlay 绘制（box/arrow/ink/answer card）/ Guide 模式渲染 | `draw.py`、`app/*/UI/DrawOverlay*` | 桌面悬浮层形态，不属当前浏览器工作台交互 |
| `instant` 快速语法 / pointer lane (Dexter) | `instant.py`、`point/*` | 面向语音/桌面单点操作；WorkPal 已有确定性快路径（配方/确定性选源/本地采集器）且共走同一安全闸门 |
| Swift/Rust 三端原生客户端与协议镜像 | `app/`、`clients/` | WorkPal 是 Electron + Python 单宿主；引入多端维护成本与漂移面 |
| 用 CLI 计划的 ChatGPT/Claude 模型适配 | `providers/chatgpt.py`、`providers/claude_code.py` | 依赖外部 CLI 登录态与本机工具；企业模型网关已覆盖 |
| `runs/` 0700/0600 权限照搬 | `telemetry.py`、`tasks/__init__.py` | 与企业版共享卷 `profile/` 模型不匹配（见 §5.5-5） |
| 逐帧隐私守卫 `FrameGuard` 像素占比检查 | `privacy.py:69` | WorkPal 是内嵌业务页签、限域截图，问题域不同；现有最小授权已更强 |
| `insert_text` 的 Cc/Cf 清洗直接套用到业务填报值 | `server/session.py:100` | 业务数据可能合法包含零宽/格式字符；若要处理应作为数据校验告警/记录 gap，而不是静默改写 |

---

## 6. 反思一轮：适不适合、是否优雅、是否真有提升

> 对 §5 逐条自审：以 WorkPal 的定位（Agentic RPA：自主探索 / 稳定执行 / 自主学习；政企数据准确、安全可审计；稳定、可靠、可沉淀）与最佳实践为标准，而非以「实现复杂度」为标准。

### 6.1 逐项裁决

| 初版建议 | 反思裁决 | 理由 |
|---|---|---|
| 5.1 探索链同回合批次门控 | **保留（P1，建议做）** | 直接服务于「流程稳定、步骤可靠」，且完全确定性、零新增模型调用、不改 v2.1 契约。需注意两个反思点：① 不把「语义验证每步效果」纳入（需模型/视觉，超出本轮边界），只做失败/未知/确认未通过熔断；② 页面代次守卫只看 document/导航代际与路由/标签，**不能看 `queryGeneration` 数据刷新**，否则合法「筛选后同页填表」会被误拦。若 DeepAgent 框架本身对同回合多工具调用已逐个等待结果并按失败中止（待核实），则只保留页面代次守卫与「后续调用基于旧观察」的兜底。 |
| 5.2 不可信围栏加固 | **保留（P1，建议做）** | 最小改动、纯安全收益、零行为风险；`</untrusted_webpage_content>` 字面量可注入是客观存在的文本边界问题；只需剥离标记，不动正文数据；测试可完全离线。属于「不做就是已知口子」的事项。 |
| 5.3 高危词表单一来源 + 下限规则化 + 决策协议验收细则 | **保留（P1，与 Stagehand P0-1 合并）** | 重复正则（同一文件 `:83` 与 `:1504` 两份几乎相同的列表 + Python 编译器第三份）是实打实的漂移风险；统一词表+同步契约测试优雅且收益明确。但**不给 WorkPal 引入 LLM 风险打分**：确定性下限已足够硬，模型打分只会引入不确定性与费用；「下限不可被放松」作为规则/测试固化即可。决策协议验收细则并入既有 Stagehand P0-1，不增新模块。 |
| 5.4a 状态解析 fail-closed 核对 | **保留（P1 补丁，低成本核对）** | WorkPal 核心回执多已结构化，风险主要在「对工具文本结果做字符串判断」的边缘路径（未逐一审计）。做一次盘点 + 反例夹具即可，价值是防止未来被页面文本欺骗；若盘点确认全部结构化，则仅留测试固定。 |
| 5.4b 脱敏出口接入 | **保留（P1 补丁，低成本）** | 现有 `redact_secret_values` 可复用，缺口是 workbench 错误/诊断路径未接入；补「密钥字面值最长优先替换」兜底。改动极小，符合「凭据零出站」不变量。 |
| 5.4c 导航/链接匹配同分弃权 | **保留（P2 级、随既有维护）** | 条件性建议：需先确认 `workbench_nav` 当前并列处理逻辑（已具备 generation 重查与打分排序，但不清楚并列取舍）。若已是「歧义不猜」则只补测试；若不是，这个小规则能避免对同名菜单/链接的误点，符合确定性优先。 |
| 5.5-1 自动化桥契约即代码 | **降级为 P2 可选** | 方向正确但改动面/流程成本较大；WorkPal 已有双端测试与契约文档。仅建议先为 5 个关键回执冻结黄金夹具 + 双端校验，不做全协议 JSON Schema 重构。不是当前最有收益的投入。 |
| 5.5-2 语义高危 tripwire | **不排期（P2 可选/默认关）** | open-skydive 自己的实测证明模型风险分不稳定；WorkPal 的确定性元数据下限覆盖了「按按钮/表单上下文/词表」。仅当真实站点出现「词表漏检且页面无元数据线索」的案例再评估，且必须只加严、默认关、不进 v2.1。 |
| 5.5-3 逐步骤耗时归因 | **不排期（并入诊断顺带）** | WorkPal 已有 `[workbench.diag] ms=` 与回执/账本，缺的不是机制而是偶尔排障需要；等真实慢/卡案例驱动再加字段，避免自造时钟体系。 |
| 5.5-4 未来实时能力参考 | **仅存档** | 本阶段明确不做；写清「若未来做」的参考点与 token 风险，避免以后重新调研。 |
| 5.5-5 运行产物权限 | **不借鉴** | 共享卷权限模型不同，照搬有害。 |
| 5.6 其余不借鉴项 | **确认不借鉴** | 与定位/安全不变量冲突或纯桌面场景。 |

### 6.2 是不是过度设计？是否优雅？

- **保留项都没有新引擎/新服务/新存储/新依赖**：5.1 是在现有 `WorkbenchContextRail`/工具包装层加一个确定性的批次状态机；5.2 是一个纯函数 `fence()` + 提示枚举补齐；5.3 是词表数据化 + 同步契约测试 + 规则条款；5.4 是盘点/接入现有函数/补夹具。它们都符合 WorkPal「纯函数、可单测、证据驱动、不旁路安全闸门」的风格。
- **没有为了借鉴而增加模型调用**：4 个 P1 全部 0 额外模型调用；唯一涉及模型的建议（语义 tripwire、决策协议）要么并入 Stagehand P0-1，要么默认不排期。
- **警惕照搬 API 形状**：不把 open-skydive 的 `Question/Answer` 类名、概率阈值（0.4/0.5）、风险词表直接抄进 WorkPal；只借「类型化问题、严格校验、拒绝合法、失败关闭、安全下限取 max」这些不变量与验收方法。5.1 的 `check_steps` 也不要照搬其「每步视觉验证」——政企批处理更看重确定性证据与 0 模型调用，所以我们只做确定性熔断。
- **5.2 的优雅点**：把「所有围栏都不可被正文闭合」变成结构性保证（单一 `fence()`），而不是靠每个调用点自觉；测试直接注入恶意页面文本验证，符合最佳实践。

### 6.3 与既有调研/设计的边界与去重

| 工作项 | 主要来源 | 本文关系 |
|---|---|---|
| 复杂分页形态 + `data.collect_paged` | Skyvern P0-1 | open-skydive 无对应能力，本文不涉及 |
| 失败 episode + 自愈闭环 + 只读自愈分档 | Skyvern P0-2、Stagehand P1-1 | open-skydive 的可恢复拒绝/终态语义仅作条款对照，不重复 |
| 类型/精度校验、读回三态、下载基线隔离 | Skyvern P0-3 | 本文不重复 |
| 受限决策协议 + 候选上下文树 | Stagehand P0-1/P0-2 | **本文 5.3 补充其验收细则（类型/校验/拒答/归一/超时回退/下限取 max）来源；不新开项** |
| 可验证等待与网络观测 | qz P0-1 | open-skydive 的 `_settle/wait_change_after` 不采用（时间型等待）；保持 qz 方案 |
| AI 探索轨迹 → Teaching v3 → v2.1 草稿 | workflow-use W-1、Skyvern P1-1 | 本文不重复；open-skydive 无沉淀能力 |
| 探索链上下文/回执预算与调用韧性 | Midscene P0-1/P0-2 | 本文 5.1/5.2 与其互补：5.1 是批次安全门控，5.2 是围栏边界，不重复预算/重试 |
| 资产台账/回归基线/影子校验 | Skyvern P1-1/P1-2、Stagehand P1-2/P1-3 | 本文不重复；open-skydive 无资产概念 |

### 6.4 如何证明不是「自嗨」（可度量验收）

- 5.1：夹具模拟 `变更A(denied/error/unknown) → 变更B → 只读C`，断言 B 零派发、C 正常、模型收到 skipped 文案；document 代次变化时旧 ref/变更调用零派发；`queryGeneration` 变化不误拦；对现有探索/自动化测试零回归。
- 5.2：注入含闭合标签的页面标题/正文/附件/历史夹具，断言渲染后的 prompt 围栏标签成对唯一、伪指令不出围栏；`<captured_apis>` 在防注入铁律与围栏标注中均出现；现有 rail 测试更新后全绿。
- 5.3：词表双端同步契约测试通过（故意改一端列表能失败，证明有效而非恒绿）；同一组黄金高危/非高危标签在编译期/运行期/dialog 判定一致；模拟模型分波动/超时/非法输出时下限仍生效。
- 5.4：元素名 `Send (ok)`/`denied`/`成功（已提交）` 反例夹具不误判；错误文本中 `Bearer sk-…`、`api_key=…`、裸 key 字面值均被脱敏且状态码保留；导航并列候选行为有明确测试断言。

### 6.5 诚实结论：哪些「优秀但不适合」

- **open-skydive 的实时三件套（语音、屏幕视频流、低延迟流式执行）**是它最好的工程，但也是 WorkPal 明确排除的方向；其 token/权限/合规成本高，且与「业务自动化可审计、确认前置」冲突。
- **受限判定协议**确实是好设计，但 WorkPal 的正确落点已在 Stagehand P0-1 中确定；本文不制造第二份设计，只提供更具体的验收细则。
- **除了 5.1 / 5.2 / 5.3 / 5.4 四个小项，open-skydive 对 WorkPal 没有结构性增量**。如果评审认为 5.1 牵涉框架工具调度风险不愿动，只做 5.2 + 5.4 即可，属于「查漏补缺」级别，不影响整体路线图。

---

## 7. 最终借鉴方案

### 7.1 定稿清单（反思后）

| 优先级 | 工作项 | 内容 | 新增模型调用 | 关联 |
|---|---|---|---|---|
| **P1-1** | 探索链同回合批次门控 | 变更失败/未知/需确认熔断后续变更调用；document/路由代次守卫（不看 `queryGeneration`）；只读不拦；确定性、零视觉判定 | 0 | 12-28 G-1/G-2 探索链侧补充；不改 v2.1 |
| **P1-2** | 不可信围栏加固 | `fence(tag, body)` 剥离闭合/开启标记后包裹；`<captured_apis>` 纳入防注入铁律与 untrusted 标注；`<explicit_skill>` 标记清洗；注入夹具测试 | 0 | 探索链上下文安全；12-26 安全边界 |
| **P1-3** | 高危词表单一事实来源 + 下限规则 + 决策协议细则 | Electron/Python 同源词表 + 双端一致性契约测试；「模型/启发式只能 max 下限、超时失败按需确认、规则 deny 不可绕过」写入规则与测试；Stagehand P0-1 验收细则（类型/校验/拒答/归一/超时回退） | 0 | Stagehand P0-1；12-26 F / 12-28 G-2 |
| **P1-4a** | 状态解析 fail-closed 盘点 | 探索链回执不做含页面文本整串匹配；反例夹具 | 0 | 探索链稳健性 |
| **P1-4b** | 错误/诊断脱敏接入 | workbench 模型/网关异常与 diag 输出过 `redact_secret_values`；补密钥字面值最长优先替换 | 0 | 凭据零出站 |
| **P1-4c** | 导航/链接并列候选弃权（条件性） | 核对 `workbench_nav`/`follow_visible_link`：并列不同位置 → 歧义不猜；已有 generation 重查保留并补测试 | 0 | `workbench_nav` 维护 |
| **P2-1** | 自动化桥关键回执黄金夹具 | 仅 5 个关键 payload 的共享夹具 + 双端校验 + 演进规则 | 0 | 工程契约卫生 |
| **P2-2** | 语义高危 tripwire | 可选、默认关、只加严、不进 v2.1；有真实漏检案例再评估 | 有（开启时） | 不排期 |
| **P2-3** | 逐步骤耗时归因 | 并入既有 diag/回执，不新建体系 | 0 | 诊断顺带 |
| **不借** | 见 §5.6 | — | — | — |

### 7.2 如果只做两件事

**做 5.1（探索链同回合批次门控）+ 5.2（不可信围栏加固）**：

- 5.1 补的是「自主探索」阶段最贴近「流程稳定、步骤可靠」的确定性安全门：后续动作不再在失败/未知/页面漂移后盲目派发，且不新增任何模型调用；
- 5.2 补的是「安全纵深防御」里的一个真实文本边界口子（闭合标签逃逸 + `captured_apis` 未标 untrusted），改动极小、纯增量、可完全离线验证。

### 7.3 最保守的折中路径（不动 Electron 也能先做）

1. 先做 **5.2**（纯 Python，`workbench_context_rail.py` + 测试）；
2. 再做 **5.1 的第 1 条**（失败/未知/需确认熔断，纯 Python rail/工具包装层，依赖探索侧已返回的结构化回执）；第 2 条页面代次守卫若 Python 侧拿不到代次再评估是否透传；
3. 再做 **5.3 的 Python 侧部分**（编译器 `_MUTATING_LABEL_RE` 数据化 + 与 Electron 词表的同步契约测试；把 `target_mcp_wrapper.cjs` 中重复的 `highRiskFormRe` 合并到同一常量可随后小步做）；
4. 顺带做 **5.4a 盘点 + 5.4b 接入**（纯 Python）；
5. `5.4c`、`P2-*` 待有实际需求再排。

---

## 8. 落地顺序与既有设计/工作包衔接

### 8.1 建议实施顺序

1. **围栏加固（5.2）**：先加 `fence()` 与注入夹具，最小闭环、无依赖；
2. **状态解析盘点与脱敏接入（5.4a/5.4b）**：纯 Python 小补丁，先清掉边界隐患；
3. **高危词表单一来源 + 下限规则测试（5.3）**：先 Python/JS 同步契约测试，再视打包方便决定是否抽共享数据文件；
4. **批次门控（5.1）**：先核实 DeepAgent/工具执行器同回合多调用的调度语义，落失败熔断，再落页面代次守卫；
5. **条件性/可选（5.4c、P2）**：随既有维护或真实案例驱动。

### 8.2 与既有工作包/契约的对应关系

| 本文建议 | 关联既有工作包/设计 | 说明 |
|---|---|---|
| 5.1 批次门控 | 12-28 G-1（操作结果与进展判断）、G-2（失败分流与局部恢复） | 作为探索链侧的确定性门控补充；不改变 v2.1 runner 契约与 G-1 判定口径 |
| 5.2 围栏加固 | 12-26 安全边界 / 探索链上下文 | 纯加固，无 ABI/存储变化 |
| 5.3 词表与下限 | 12-26 F 组（经验复用/安全）、12-28 G-2、Stagehand P0-1 | 合并入 Stagehand P0-1 验收细则；词表同步测试为本仓安全不变量补强 |
| 5.4a/b/c | 探索链稳健性、`workbench_nav` 维护 | 小补丁，不单独立项 |
| P2-1 契约夹具 | 自动化桥 / S_01～S_05 | 工程卫生，按需 |
| P2-2 语义 tripwire | 12-26 F / 12-28 G-2 | 仅记录，不排期 |

### 8.3 不可突破的边界

- 遵守 12-07 五条不变量（宿主隔离、凭据零出站、读写分治、浏览器特权与数据脚本分离、单一 CDP 所有者）；遵守 12-28 约束：**不新增持续截图、常驻感知、默认额外模型调用、全局拦截或新权限**。
- 所有 P1 项均不得改变 v2.1 的 0-LLM 执行、写确认票据、试跑证据、未知不重试、字段读回、三值条件与分页证明链；不得放宽 `PRIVATE_FIELDS`、脱敏与 untrusted 标注。
- 5.1 的批次门控只依据确定性结构化状态与观察代次，不做语义猜测、不引入判分模型；页面代次守卫不检查 `queryGeneration` 数据刷新；拦截只作用于「同一批次后续变更/旧 ref 调用」，不得阻断只读重观察。
- 5.3 的决策协议细则不引入新的安全判分模型；任何模型判定只能与确定性下限取 max，且失败/超时/缺失一律按需确认处理；不得用模型分替代 `verify_candidate` 重验与作用域约束。
- 任何建议实施前须先读目标文件、核对当前行号与契约，不直接照搬 open-skydive 的类名、阈值（0.4/0.5）、词表或测试夹具；测试使用临时工作区与合成数据，不操作真实业务系统。

---

## 9. 调研边界与待核实事项

1. **只做只读源码走读**：未执行 open-skydive 的 `make test`/`make demo`，未在真实 macOS/Windows 桌面验证其行为；其测试规模（75 个 Python 测试文件 + Swift/Rust 测试）仅盘点文件名与关键用例内容。
2. **WorkPal 待核实项**（影响 5.1/5.4 的实施细节）：
   - DeepAgent/工具执行器对同一 assistant 消息中多个工具调用的调度方式（串行/并行、失败是否自动中止批次）；据此决定 5.1 第 1 条是「新增门控」还是「补测试固定」；
   - 探索链工具回执（尤其 Playwright 官方工具）是否已全部结构化出明确成功/失败/未知语义，是否存在对含页面文本字符串做匹配的路径（5.4a 盘点）；
   - `<captured_apis>` 实际字段是否包含页面/接口响应正文（影响 5.2 的标注范围与措辞）；
   - `workbench_nav` 与 `workbench_follow_visible_link` 对最高分并列候选的现有取舍（5.4c 条件性）；
   - `redact_secret_values` 是否已覆盖配置密钥字面值的裸串回显，以及 workbench 侧全部错误/诊断出口清单（5.4b）。
3. **未在真实政企业务站点做端到端验收**；本文高风险词表的「黄金标签集」需在实施阶段与既有高危词表、真实页面文案联合冻结。
4. 行号可能随源码漂移；若与基线不符，按符号名（如 `HIGH_RISK_ACTION_RE`、`_MUTATING_LABEL_RE`、`WorkbenchContextRail`、`ActionLoopGuard`、`redact_secret_values`）检索。

---

## 10. 参考资料与源码地图

### 10.1 open-skydive 关键源码地图（baseline `bb60a8e`）

| 模块/文件 | 职责 | 关键锚点 |
|---|---|---|
| `src/openskydive/brain/loop.py` | Planner 循环、并发安全评估、派发、批次验证、重复/重规划、完成判定 | `check_steps`/`_verify_step` :563/:1073、`_replan_watch` :958、`_after_repeat` :929、`_verify_done` :1052、`_run` :1118 |
| `src/openskydive/brain/prompt.py` | 系统提示与每轮上下文（untrusted 声明、元素表行、向导/背景提示） | 模板 :22、风险/注入声明 :50、`ELEMENT_PROMPT` :115、`build_context` :272 |
| `src/openskydive/commands.py` | 命令行语法、宽容解析、元素行、坐标空间归一 | `parse_line` :319、`_element_line` :262、`grid_to_frame` :565、`LineParser` :590 |
| `src/openskydive/safety/gate.py` | 分层安全闸门、下限、确认失败关闭 | `rule_check` :182、`risk` :210（floor max :241）、`assess` :254（floor :270）、`finalize` :293 |
| `src/openskydive/safety/killswitch.py` | Esc×2 急停 | :1-31 |
| `src/openskydive/decide/base.py` | 判定协议 Question/Answer 与标准问句 | :32-129 |
| `src/openskydive/decide/local.py` | 离线启发式判定（多语言风险词） | `RISKY` :18、`LocalDecider` :89 |
| `src/openskydive/decide/structured.py` | 结构化判定后端与严格答复校验 | `validate` :10、`answers` :53 |
| `src/openskydive/elements.py` | 元素表校验/压缩/截断/等待新表 | `lines` :83、`parse_table` :120、`wait_for` :208 |
| `src/openskydive/live/resolve.py` | 分层定位（AX→choice→grounder）、同分弃权、序数规则 | `match_ax` :156、`_choose` :312、`find` :357 |
| `src/openskydive/live/agent.py` | Live 工具面、`@ref` 解析刷新、重复点击保护、帧裁剪 | `act_failed` :203、`_frames` :339、`_resolve_refs` :539、`tool_act` :611 |
| `src/openskydive/server/session.py` | 会话/模式/记忆历史围栏/instant/Live/MCP 调用 | `memory_hint` :48、`history_hint` :71、`insert_text` :100、`remember` :691、`call` :1070 |
| `src/openskydive/server/dispatch.py` | 客户端桥、stale、WireGate/WireSink、可恢复拒绝 | `stale` :50、`RECOVERY_HINTS` :216、`SessionBrain._dispatch` :245 |
| `src/openskydive/capture/gate.py` | ChangeGate（变更加门 + heartbeat） | `ChangeGate` :47 |
| `src/openskydive/clock.py` / `telemetry.py` / `redact.py` | 六段时钟、JSONL 运行日志/严格读取、脱敏 | `ActionTiming` :50；`iter_run` :62；`redact` :88 |
| `src/openskydive/providers/base.py` / `fake.py` | Provider 契约/脱敏兜底；scripted fake | `ProviderError` :44；`FakeProvider` :24、`create` :68 |
| `src/openskydive/mcp/__init__.py` | MCP 工具面、HTTP bearer 校权 | `LocalHTTP` :26、工具 :136-250 |
| `protocol/README.md` / `protocol/openskydive-protocol.v1.json` | 线协议 Schema、演进与两端规则 | README :22-40、:42-68 |
| `clients/core/src/safety.rs` / `privacy.rs` / `session.rs` | 客户端侧安全/隐私/协议处理 | `InputArbiter`、`FrameGuard`、`Client` |
| `tests/test_gate_floor.py`、`test_background_recovery.py`、`test_protocol_spec.py` | 行为级不变量/协议一致测试 | 各用例名见 §3.6 |

### 10.2 WorkPal 落点速查

| 落点 | 文件 | 说明 |
|---|---|---|
| 探索链上下文与围栏 | [`workbench_context_rail.py`](../../../jiuwenswarm/genesis_workbench/workbench_context_rail.py) | 5.2：`fence()`、`<captured_apis>` 标注；5.1：`before_tool_call` 批次门控接入点 |
| 工具调用与 collector | [`workbench_toolset.py`](../../../jiuwenswarm/genesis_workbench/workbench_toolset.py)、[`runtime_bridge.py`](../../../jiuwenswarm/genesis_workbench/runtime_bridge.py#L3325) | 5.1：批次起止/工具包装/`check_access` |
| 高危判定（Electron） | [`target_mcp_wrapper.cjs`](../../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs#L83)、`:100`、`:1504`、`:4760`、`:6325`、`:6379` | 5.3：词表同源/去重；5.4a：回执状态语义 |
| 编译期写判定（Python） | [`automation_flow.py`](../../../jiuwenswarm/genesis_workbench/automation_flow.py#L46) | 5.3：`_MUTATING_LABEL_RE` 单一事实来源与同步测试 |
| 循环/恢复 | [`recovery_policy.py`](../../../jiuwenswarm/genesis_workbench/recovery_policy.py#L322)、[`browser_pool.py`](../../../jiuwenswarm/genesis_workbench/browser_pool.py#L824) | 5.1：与 `ActionLoopGuard`、`progressed` 协同，不重复造轮子 |
| 脱敏现有函数 | [`reviewer_redaction.py`](../../../jiuwenswarm/agents/harness/common/rails/permissions/reviewer_redaction.py#L264) | 5.4b：复用并接入 workbench 错误/诊断出口 |
| 导航匹配 | [`workbench_nav/scan_dom.cjs`](../../../jiuwenswarm/channels/desktop/electron/workbench_nav/scan_dom.cjs#L455)、[`workbench_nav/act.cjs`](../../../jiuwenswarm/channels/desktop/electron/workbench_nav/act.cjs#L37) | 5.4c：并列候选/代次重查 |
| 自动化桥 | [`main.cjs`](../../../jiuwenswarm/channels/desktop/electron/main.cjs#L2280)、[`automation_runner.py`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L696) | P2-1：关键回执黄金夹具 |

### 10.3 参考文档

- [WorkPal 应用助理浏览器自动化与轻量 RPA 设计实现现状（基线）](./WorkPal应用助理浏览器自动化与轻量RPA设计实现现状_2027-01-01.md)
- [Skyvern 调研与优化建议](./开源项目-Skyvern调研与WorkPal应用助理自动化优化建议_2027-01-01.md)
- [Stagehand 调研与优化建议](./开源项目-Stagehand调研与WorkPal应用助理自动化优化建议_2027-01-01.md)
- [Midscene 调研与优化建议](./开源项目-Midscene调研与WorkPal应用助理自动化优化建议_2027-01-01.md)
- [qz-browser-agent 调研与优化建议](./开源项目-qz-browser-agent调研与WorkPal应用助理自动化优化建议_2027-01-01.md)
- [workflow-use 调研与优化建议](./开源项目-workflow-use调研与WorkPal应用助理自动化优化建议_2027-01-01.md)
- [应用助理浏览器自动化与可信执行架构优化设计](./应用助理浏览器自动化与可信执行架构优化设计_2026-12-26.md)、[操作结果核验与局部恢复优化设计](./应用助理操作结果核验与局部恢复优化设计_2026-12-28.md)
- open-skydive 仓库：`D:/Work/workspace/python/ai-coding-refererce/AI办公参考/浏览器自动化与RPA/open-skydive`（commit `bb60a8e`，MIT License）
