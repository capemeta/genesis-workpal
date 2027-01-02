---
title: openrpa 调研与 WorkPal 应用助理自动化优化建议
date: 2027-01-01
status: draft
author: caoshouling
author_email: 1046757614@qq.com
---

# openrpa 调研与 WorkPal 应用助理自动化优化建议

> **调研性质与研究草案，尚未评审、尚未实施。** 本文记录对开源项目 OpenRPA 的源码级调研结论，以及与 WorkPal 应用助理现有浏览器自动化 / 轻量 RPA 实现的客观对比和优化建议，供评审与拆分开发任务使用。
>
> **WorkPal 基线**：2027-01-01 工作区，Git HEAD `006b88e89`，包含工作区中已落地的页面观测、来源绑定、采集恢复与 DOM 断点续采改动。实现现状以 [WorkPal 应用助理浏览器自动化与轻量 RPA 设计实现现状](./WorkPal应用助理浏览器自动化与轻量RPA设计实现现状_2027-01-01.md) 为准；本文不重复其源码走读，只引用与本调研直接相关的入口与边界，并对本文新涉及的四点（`fill` 事件派发、预检范围、`BUSINESS_REJECTED` 落账与重试授权、定位器编译）做了源码复核。
>
> **参考仓**：`D:/Work/workspace/python/ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa`，基线 commit `da885a99`，工程版本 `1.4.57.13`（[`OpenRPA/OpenRPA.csproj:14`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/OpenRPA.csproj#L14)）。仓库许可证为 **MPL-2.0**（[`LICENSE`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/LICENSE)），本文仅做只读源码阅读与**行为/设计层借鉴**，不复制源码、不引入其运行时、服务端或权限。
>
> **定位说明**：OpenRPA 是 Windows 桌面传统 RPA 套件（WPF + Windows Workflow Foundation），不是 Browser Agent，也不是 Agentic RPA。对其调研的价值在于它积累了十余年的"录制器、选择器模型、元素等待/循环、工作项队列、工作流调试与运维"等经典 RPA 工程经验，而不是作为可复用的执行引擎。
>
> **与既有设计的关系**：[自动化流程与 RPA 能力升级方案](./应用助理自动化流程与RPA能力升级方案_2026-12-22.md)、[可信执行架构优化设计](./应用助理浏览器自动化与可信执行架构优化设计_2026-12-26.md)（A～F 组）、[操作结果核验与局部恢复优化设计](./应用助理操作结果核验与局部恢复优化设计_2026-12-28.md)（G-1～G-5）、[Skyvern 调研](./开源项目-Skyvern调研与WorkPal应用助理自动化优化建议_2027-01-01.md)（P0-1 分页、P0-2 自愈闭环、P0-3 数据/读回）、[workflow-use 调研](./开源项目-workflow-use调研与WorkPal应用助理自动化优化建议_2027-01-01.md)（W-1～W-4 录制与沉淀）已覆盖大部分运行时可靠性、分页、自愈与录制增强。本文**不重复**这些结论；与既有设计重合的建议只说明合并落点，OpenRPA 独有的可借鉴点单列，若与既有设计、[S_01～S_05 契约](../../../.agents/agent-docs/specs/jiuwenswarm/genesis_workbench/)或评审结论冲突，以后者为准。

---

## 1. 结论摘要

1. **OpenRPA 的架构与安全模型不适合 WorkPal 照搬**：它是 Windows 专属的 .NET Framework/WPF/Windows Workflow Foundation 桌面 RPA，表达式图灵完备，脚本在机器人进程内以当前用户权限运行，浏览器侧通过"扩展 + Native Messaging + 命名管道"驱动用户真实浏览器（不经过 CDP/Playwright），没有写入账本、确认票据、结果读回、版本化修订与自愈机制。其技术栈、状态模型与安全姿态同 WorkPal（Electron 内嵌视图 + Python 后端、0-LLM 确定性解释器、fail-closed 写安全、凭据零出站）冲突，**整包或局部源码均不可移植**。
2. **WorkPal 在 Agentic RPA 的关键能力上已明显强于 OpenRPA**：两阶段行账本与未知不重派、服务端业务回查契约、一次性确认票据与试跑证据、三值条件与分页连续性证明、定位器多策略集合求交与歧义拦截、抽取 value/gap 判别、观察票据与抗伪造证据、桌面隔离与单一 CDP 所有者、版本链与可恢复历史、无模型自动兜底的确定性执行。以上均应保持，不因调研而改动。
3. **OpenRPA 真正有借鉴价值、且其他调研尚未覆盖的是五处**：
   - **（O-1，合并现有 P0-1）增量重扫差量循环**：`GetElement` 以"超时轮询 + 已见集合差量 + 循环体后重扫（`LoopAction`）"处理动态列表/追加加载（[`GetElement.cs:60`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/Activities/GetElement.cs#L60)、[`:176`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/Activities/GetElement.cs#L176)）。它给 Skyvern 调研 P0-1 里"`load_more`/追加行"形态提供了具体实现机制与"连续两次稳态扫描即终止"的收敛思路；但其元素身份是属性哈希（[`NMEqualityComparer.cs`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/Activities/NMEqualityComparer.cs)、[`NMElement.cs:919`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/NMElement.cs#L919)），远弱于 WorkPal 的行键账本，必须用 WorkPal 的 HMAC 行键与单调性证明替换。
   - **（O-2，新增，P0/P1）"定位器体检"工作台与编译质量提示**：OpenRPA 的选择器编辑器支持把选择器同步到实时 DOM 树、逐项匹配、高亮与属性开关（[`SelectorWindow.xaml.cs:230`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.Interfaces/Selector/SelectorWindow.xaml.cs#L230)、[`:312`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.Interfaces/Selector/SelectorWindow.xaml.cs#L312)），并在 UIA 等插件中做"最小唯一属性集"挑选（[`WindowsSelectorItem.cs:194`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.Windows/WindowsSelectorItem.cs#L194)）。经核对，WorkPal 编译期只按 hint 优先级生成策略、不做在线唯一性/歧义核验，预检也不做定位器在线校验（[`automation_flow.py:406`](../../../jiuwenswarm/genesis_workbench/automation_flow.py#L406)、[`automation_runner.py:2135`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L2135)）。建议借其"实时核验体验"与"区分度意识"，做**只读的在线试定位体检 + 保守的编译静态提示**；**不借**"裁剪到最小属性子集"（会削弱 WorkPal 多策略求交的抗漂移能力）。
   - **（O-3，新增，反思后降为 P2 条件项）动作保真度：按键/提交语义**：OpenRPA 同时提供"值注入"（`updateelementvalue`）、DOM 合成键盘事件（`sendtext`/`sendkeys`，[`content.js:1131`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NativeMessagingHost/addon2/content.js#L1131)）与 OS 级物理键盘/鼠标路径（[`TypeText.cs:26`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/Activities/TypeText.cs#L26)、[`ClickElement.cs:54`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/Activities/ClickElement.cs#L54)）。经复核，WorkPal `browser.fill` 只做原生 setter 值注入 + `input` 事件（绑定时补 `change`），不派发 `blur`/按键（[`workbench_automation_dom.cjs:1344`](../../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs#L1344)）。对只响应 Enter/失焦才查询的老系统这是真实缺口，但 DOM 合成键盘事件不会触发浏览器原生默认行为，可信按键需要 Electron 主进程 `sendInputEvent` 新通道，牵涉焦点/遮挡/租约/确认语义，**先验证真实案例再决定，不做任意快捷键宏与坐标点击**。
   - **（O-4，新增，P1 低成本）业务驳回与技术失败的区分度**：OpenRPA 用 `BusinessRuleException` 将业务规则失败与应用程序故障分开（[`ThrowBusinessRuleException.cs:24`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.WorkItems/Activities/ThrowBusinessRuleException.cs#L24)、[`UpdateWorkitem.cs:53`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.WorkItems/Activities/UpdateWorkitem.cs#L53)），业务失败不进入技术重试。经核对，WorkPal 已经能识别 `BUSINESS_REJECTED` 并保留证据、且不会由此自动产生重试授权（[`automation_runner.py:2015`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L2015)、[`:1328`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L1328)），**比初读时更完善**；剩余缺口是回执/计数/终态原因把业务驳回并入 `failed`（[`automation_runner.py:3555`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L3555)），建议单列计数与原因口径，方便批量对账与业务跟进。
   - **（O-5，新增，P2）录制期"结构化语义提升"提示**：OpenRPA 录制时若点在 HTML/div 表格内会自动改录 `GetTable`（[`Plugin.cs:325`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/Plugin.cs#L325)、[`:393`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/Plugin.cs#L393)），并对易变文本截断加通配符（[`WindowsSelectorItem.cs:134`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.Windows/WindowsSelectorItem.cs#L134)）。WorkPal 录制不自动改语义，但可借其"识别祖先容器/重复兄弟"的思路，在示教面板或编译结果里给出**非阻断提示**（可升级为批量/表格提取、文本策略含易变内容），不自动改写。
4. **明确不借鉴清单**（详细理由见 §5.8）：WF 图灵完备表达式与 VB/C# 条件、进程内 Python/C#/VB 脚本、XPath/`zn_id`/字符串插值定位器、物理坐标点击与图像 OCR 兜底进入写路径、表抽取的宽松类型猜测、WorkItems 分布式队列与自动重试/退避、常驻 Detectors 监听、扩展+NativeMessaging 替代宿主内嵌视图、离线同步与 OpenFlow 控制面、全量变量快照/明文录制值、父子工作流运行时调用（本期不做）。
5. **反思后的最终建议（详见 §7）**：
   - **O-1（P0，与 Skyvern 调研 P0-1 合并）**：`load_more`/追加分页采用"重扫差量 + 双稳态终止"，证明仍用行键单调/顺序/重复阻断与账本；不新造一套与既有分页语义平行的形态。
   - **O-2（P0 只读在线试定位 + P1 编译静态提示）**：定位器编辑器/草稿维护提供"试定位"（复用现有 Electron 策略求交能力，展示匹配数、逐策略命中、冲突/弱策略/遮挡），可选只读预检摘要；编译生成保守的评审提示项；不做门禁、不裁剪策略。
   - **O-4（P1，低成本）**：`BUSINESS_REJECTED` 在回执 counters、终态原因与导出报表中单列，明确不可重试；不改变既有写安全语义。
   - **O-5（P2）**：示教/编译的表格与易变文本提示。
   - **O-3（P2 条件项）**：受限按键原语仅在真实老系统案例证明必要时评审启动，必须走可信输入通道与 `mutating` 分类。
   - **O-6（不纳入本轮）**：只读/prefill 子流程组合（运行时会破坏摘要/锁/账本/票据闭包，编译期内联失去单一维护点），保留为观察项。
6. 以上均为建议，**没有改动当前运行时契约**；涉及新增可选字段、新接口或新执行通道的部分（尤其 O-1 的 schema 扩展、O-2 的校验接口、O-3 的输入通道）需先完成评审与测试，不因本文视为已批准。

---

## 2. 调研范围与基线

| 项 | 说明 |
|---|---|
| 参考仓 | `ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa`，commit `da885a99`（MERGE PR #802），csproj 版本 `1.4.57.13` |
| 许可证 | MPL-2.0；仅行为/设计层借鉴，不复制源码 |
| 规模 | 20+ 个 C# 子项目，核心 C# 约 10.1 万行（含 Designer 生成代码）；浏览器扩展 `OpenRPA.NativeMessagingHost/addon2/` 与 `openrpautil.js` 约 5.9k 行 JS。最大单文件：`MainWindow.xaml.cs` 4087 行、`RobotInstance.cs` 2455 行、`WorkflowInstance.cs` 1107 行、`NMHook.cs` 1475 行、`content.js` 1980 行 |
| 技术栈 | .NET Framework / WPF / Windows Workflow Foundation（`System.Activities`）；FlaUI（UIA）/ EmguCV + Tesseract（图像与 OCR）/ Python.NET + CodeDom（脚本）/ WebSocket；Chrome/Firefox/Edge 扩展 + Native Messaging 宿主 + 命名管道；服务端 OpenFlow 为独立项目，**不在本参考仓内** |
| 架构形态 | 桌面 RPA 工作室 + 机器人运行时（可走 OpenFlow 控制面，也可离线）；工作流是用户用可视化设计器编排的 WF 活动树（XAML），支持表达式、脚本与任意 .NET 活动 |
| 调研方法 | 只读源码走读 + 官方文档目录（`docs/pages/*` 已迁至在线文档，内容以源码为准）；**未运行 OpenRPA，未在真实政企站点实测**；行号基于上述 commit |
| WorkPal 基线 | 2027-01-01 工作区 HEAD `006b88e89`；三条执行链、12 ops、`compile_teaching_note`、`ObservedRecipe`、`wb-*`、heal 协议等以现状文档为准；本文新增核对点见 §3.6、§4、§5 |

---

## 3. OpenRPA 全面分析

### 3.1 组成与定位

OpenRPA 的产品形态是"可视化流程设计器 + 录制器 + 机器人运行时"，按领域插件扩引擎能力（Windows 桌面、浏览器、图像、IE、Java、SAP、终端、Office、数据库、表单、脚本），再由可选服务端 OpenFlow 负责账号、资产、队列调度与远程指令；`RDService` 提供无人值守/高密度 RDP 会话机器人。

| 分组 | 子项目 | 职责 |
|---|---|---|
| 宿主与运行时 | `OpenRPA/` | WF 设计器、录制面板、工作流/实例模型、机器人 WebSocket 控制面、活动库（点击/输入/剪贴板/循环/调用子流程/工作项等）、检测器与运行插件 |
| 接口与通用 | `OpenRPA.Interfaces/` | `IPlugin` / `IRecordPlugin` / `IDetectorPlugin` / `IRunPlugin` / `ISnippet` / `IStorage` 插件契约；选择器模型与选择器窗口；FlaUI `UIElement` 包装；日志/跟踪/配置 |
| 浏览器 | `OpenRPA.NM/` + `OpenRPA.NativeMessagingHost/` | 浏览器自动化插件（Chrome/Firefox/Edge 扩展 + 原生消息宿主 + 命名管道）与网页侧 `openrpautil` |
| 桌面/其他界面 | `OpenRPA.Windows`、`OpenRPA.IE`、`OpenRPA.Java`、`OpenRPA.SAP`、`OpenRPA.Image`、`OpenRPA.TerminalEmulator` | UIA、MSHTML、Java Access Bridge、SAP GUI Scripting、OpenCV 模板匹配 + Tesseract OCR、终端仿真 |
| 数据与办公 | `OpenRPA.Utilities`、`OpenRPA.Office`、`OpenRPA.Database`、`OpenRPA.Forms` | Excel/CSV/JSON/PDF 读写、正则、压缩、凭据管理器、Office COM、数据库、表单 |
| 控制面 | `OpenRPA.Net`、`OpenRPA.OpenFlowDB`、`OpenRPA.WorkItems`、`OpenRPA.RDService`、`OpenRPA.Storage.LiteDB` | WebSocket 消息/队列/存储 API、OpenFlow 实体、工作项队列活动、RDP 无人值守服务、本地 LiteDB 存储 |
| 脚本与编辑 | `OpenRPA.Script`、`OpenRPA.CodeEditor`、`OpenRPA.AviRecorder` | CodeDom C#/VB 与 Python.NET 脚本活动、代码编辑器、会话录像插件 |

### 3.2 插件模型与扩展点

- `Plugins.LoadPlugins` 反射扫描当前 AppDomain 的程序集，自动实例化五类插件：录制插件 `IRecordPlugin`、探测器插件 `IDetectorPlugin`、运行插件 `IRunPlugin`、代码片段 `ISnippet`、本地存储 `IStorage`；并支持从项目目录 `extensions/*.dll` 动态加载（[`Plugins.cs:68`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.Interfaces/Plugins.cs#L68)、[`:272`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.Interfaces/Plugins.cs#L272)）。
- `IRecordPlugin` 同时承担"录制输入解析 + 选择器枚举/匹配 + 启动关闭目标"三件事，并以 `Priority` 排序（纯 Windows 用 10、NM 浏览器 30、Image 9000 等），录制时按优先级让插件依次尝试解析同一用户动作（[`IRecordPlugin.cs:12`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.Interfaces/IRecordPlugin.cs#L12)、[`MainWindow.xaml.cs:3277`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/MainWindow.xaml.cs#L3277)）。
- `IRunPlugin` 提供 `onWorkflowStarting / onWorkflowResumeBookmark / onWorkflowCompleted / onWorkflowAborted / onWorkflowIdle` 钩子（[`IRunPlugin.cs:10`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.Interfaces/IRunPlugin.cs#L10)），用于配额、审计、拦截等横切扩展；`ICustomWorkflowExtension` 作为 WF 扩展注入实例（[`WorkflowInstance.cs:267`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/WorkflowInstance.cs#L267)）。
- 优点：多界面统一接入、录制器与执行器同构；缺点：反射扫描脆弱、插件接口把"录制/匹配/发现"耦合在一个接口、无显式能力声明与权限边界。

### 3.3 工作流模型与执行引擎

- **模型**：工作流是 WF 活动树 XAML（`Workflow.Xaml`，参数带类型与方向 `in/out/inout`），表达式为 VB/C#，控制流（`If/While/DoWhile/ForEach/TryCatch/Parallel` 等）来自 WF 标准活动，OpenRPA 补充 `BreakableWhile/DoWhile`（带 `Break/Continue`，[`BreakableLoop.cs`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.Interfaces/BreakableLoop.cs)）、`ForEachDataRow`、`InvokeOpenRPA`、`InvokeOpenFlow`、`InvokeRemoteOpenRPA`、剪贴板/鼠标/窗口/工作项等活动。
- **执行**：`WorkflowInstance` 包装 `System.Activities.WorkflowApplication`，维护状态 `loaded/running/idle/completed/failed/aborted/unloaded`、`Bookmarks`、异常与错误来源、耗时与变量快照（[`WorkflowInstance.cs:799`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/WorkflowInstance.cs#L799)、[`WorkflowTrackingParticipant.cs:62`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/WorkflowTrackingParticipant.cs#L62)）。
- **持久化与恢复**：标记 `Serializable` 的工作流会挂 `OpenFlowInstanceStore`，空闲时持久化 bookmarks（[`WorkflowInstance.cs:280`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/WorkflowInstance.cs#L280)、[`:864`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/WorkflowInstance.cs#L864)）；但**重启后恢复实例的函数 `RunPendingInstances` 整体被注释、保留 `TODO`**（[`WorkflowInstance.cs:941`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/WorkflowInstance.cs#L941)），`disable_instance_store` 也可关闭持久化；持久化可靠性弱于 WorkPal 的运行态 + 严格账本。
- **错误与复用**：未发现专用重试活动；错误处理依赖 WF `TryCatch`/循环与 WorkItem 状态机。`InvokeOpenRPA` 以 bookmark 等待子流程完成并回传参数，子流程失败时抛出带 `Source` 的异常，`BusinessRuleException` 原样上抛（[`InvokeOpenRPA.cs:186`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/Activities/InvokeOpenRPA.cs#L186)、[`:282`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/Activities/InvokeOpenRPA.cs#L282)），并透传 `traceId/spanId`（[`:43`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/Activities/InvokeOpenRPA.cs#L43)）。
- **脚本**：`InvokeCode` 支持 CodeDom C#/VB 与 Python.NET 嵌入式解释器（[`InvokeCode.cs:359`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.Script/Activities/InvokeCode.cs#L359)、[`:605`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.Script/Activities/InvokeCode.cs#L605)），在机器人进程内以当前用户权限执行，无权限隔离。
- **调试体验**：设计器支持断点、单步、慢动作、可视化跟踪、变量查看（[`WFDesigner.xaml.cs:1410`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/Views/WFDesigner.xaml.cs#L1410)），这是面向开发者的 IDE 体验；WorkPal 的用户面向是业务人员，调试语义由 `single_step_id`、`human.pause`、账本回执承担，不需要引入这类设计器。

### 3.4 浏览器自动化链（OpenRPA.NM）

#### 3.4.1 桥接架构：扩展 + Native Messaging + 命名管道

```text
页面 openrpautil(content.js，按帧注入)
   ↕ chrome.runtime / tabs.sendMessage
扩展后台 background.js（标签/窗口/下载事件、消息路由、坐标偏移）
   ↕ Native Messaging（stdio，注册表清单）
OpenRPA.NativeMessagingHost（本地消息宿主进程）
   ↕ NamedPipe（按 Windows Session 区分 chrome/ff/edge）
OpenRPA.NM.NMHook → 工作流活动（GetElement/ClickElement/GetTable/WaitForDownload...）
```

- `NMHook.checkForPipes` 为 Chrome/Firefox/Edge 各建一条 `SessionId_<PIPE>_<browser>` 命名管道（[`NMHook.cs:56`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/NMHook.cs#L56)）；扩展负责标签/窗口枚举、消息路由到指定 tab/frame、窗口坐标换算（[`background.js:113`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NativeMessagingHost/addon2/background.js#L113)、[`:155`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NativeMessagingHost/addon2/background.js#L155)）。
- 跨 iframe：顶层与子帧用 `postMessage` 传递物理坐标与父链信息（[`content.js:19`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NativeMessagingHost/addon2/content.js#L19)、[`:586`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NativeMessagingHost/addon2/content.js#L586)）。
- 优点：直接复用用户真实浏览器与登录态，不需要自动化标志或 CDP；缺点：依赖扩展安装、浏览器版本与宿主注册表（Windows 专属），页面与机器人之间靠轮询/超时协议耦合（宿主每 5 秒 ping，[`Program.cs`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NativeMessagingHost/Program.cs)），消息协议无版本/鉴权/能力协商。
- 对 WorkPal 不适用：WorkPal 自身就是 Electron 宿主，业务页签由 `WebContentsView` 管理，直接在 isolated world 注入受控 DOM 函数（[`workbench_automation_dom.cjs`](../../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs#L487)），桌面隔离与授权模型远比扩展桥接严格。仅当未来要接管**用户自有的外部 Chrome/Edge 登录态**时，NM 架构才可作参考。

#### 3.4.2 选择器模型

- 选择器是 JSON 数组，每项是一组"属性键值 + 是否启用（`Enabled`）"的 `SelectorItem`；序列化只输出启用的属性（[`SelectorItem.cs:55`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.Interfaces/Selector/SelectorItem.cs#L55)、[`Selector.cs:72`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.Interfaces/Selector/Selector.cs#L72)）。
- NM 选择器通常为两项：根项记录 `browser/frame/url`，元素项记录 `xpath/cssselector/id/Name/type/tagname`，其中 `xpath` 默认启用、捕获锚点时改用相对 `cssselector`（[`NMSelectorItem.cs:20`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/NMSelectorItem.cs#L20)、[`NMSelector.cs:28`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/NMSelector.cs#L28)）。属性匹配用通配符掩码 `PatternMatcher.FitsMask`（支持手工写 `Approval*` 一类匹配，[`PatternMatcher.cs:19`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.Interfaces/PatternMatcher.cs#L19)、[`NMSelectorItem.cs:212`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/NMSelectorItem.cs#L212)）。
- **最小唯一属性集**：`EnumNeededProperties` 依次扩大启用属性集合，直到在当前父节点的子元素中只匹配到 1 个目标（UIA/IE/Java 在构建选择器时调用，如 [`WindowsSelector.cs:292`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.Windows/WindowsSelector.cs#L292)、[`WindowsSelectorItem.cs:194`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.Windows/WindowsSelectorItem.cs#L194)）；NM 的 `NMSelectorItem` 保留该实现但 NM 构造路径未见调用（[`NMSelector.cs:28`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/NMSelector.cs#L28)）。
- **元素句柄 `zn_id`**：页面侧为被访问节点临时打 `zn_id` 属性作为句柄（[`content.js:774`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NativeMessagingHost/addon2/content.js#L774)）；`GetElement` 返回 `zn_id`，后续 `ClickElement`/`updateelementvalue`/`focus` 等动作**只带 `zn_id`**、不带 xpath/css 重新解析（[`NMElement.cs:570`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/NMElement.cs#L570)、[`content.js:171`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NativeMessagingHost/addon2/content.js#L171)）。DOM 重渲染后句柄失效即动作失败，需重新 `GetElement`；无策略回退、无命中检验。
- 选择器支持 `{{变量}}` 字符串插值（[`Selector.cs:14`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.Interfaces/Selector/Selector.cs#L14)），可把业务变量拼进 XPath——灵活但会把数据注入定位表达式，WorkPal 明确禁止（`validate_reusable_parameterization`）并以 `within_ref/$current_row` 做范围绑定，这是 WorkPal 更安全的设计。
- 代码质量瑕疵示例：`NMSelectorItem.Match` 对 `id` 属性判断写成 `p.Name == "Id"`，与构造时写入的 `"id"` 大小写不一致，id 匹配分支永远不会执行（[`NMSelectorItem.cs:302`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/NMSelectorItem.cs#L302) vs [`:38`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/NMSelectorItem.cs#L38)）。

#### 3.4.3 元素获取、等待与增量循环

- `GetElement` 是"循环原语 + 轮询定位"：默认超时 3 秒，反复调用 `NMSelector.GetElementsWithuiSelector` 直到找到或超时；支持 `MinResults/MaxResults`、`WaitForReady`（按 tab 状态等待 10 秒）与 `From` 锚点；超时未达最小数量抛 `ElementNotFoundException`（[`GetElement.cs:60`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/Activities/GetElement.cs#L60)、[`:134`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/Activities/GetElement.cs#L134)）。
- **已见集合差量**：每次重扫会减去曾经返回过的元素（`allelements`），只处理"新出现"的元素；循环体结束后执行 `LoopAction`，休眠 500ms 再重扫，形成"处理新行 → 等待新增 → 再处理 → 直至无新增"的增量模式（[`GetElement.cs:120`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/Activities/GetElement.cs#L120)、[`:176`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/Activities/GetElement.cs#L176)）。它能兜住"加载更多/无限滚动/轮询新通知"一类动态列表，但元素身份是 `xpath/id/css/class/Text/zn_id` 的哈希和（[`NMElement.cs:919`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/NMElement.cs#L919)），同一行状态文本变化或属性微调即被当成新元素，存在重复处理与漏处理风险，且无连续性/重复键证明。
- 等待原语：`WaitForTab` 轮询 `tab.status` 直到 `ready/complete`（[`NMHook.cs:1058`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/NMHook.cs#L1058)）；`NMElement.WaitForVanish` 每 100ms `Refresh` 判断元素消失（[`NMElement.cs:894`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/NMElement.cs#L894)）；动作后可选 `wait_for_tab_after_set_value` / `wait_for_tab_click` 等 tab 就绪等待。相对 WorkPal 的 `visible/hidden/detached` 条件等待与 block 内轮询（[`workbench_automation_dom.cjs:777`](../../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs#L777)），OpenRPA 依赖固定睡眠与页面加载状态，粒度较粗。

#### 3.4.4 动作与输入

- **虚拟点击与物理点击双路径**：`NMElement.Click(VirtualClick)` 为 true 时发送 `clickelement` 由页面派发合成 `mousedown/mouseup/click` 事件（[`content.js:171`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NativeMessagingHost/addon2/content.js#L171)）；为 false 时按页面上报的窗口绝对坐标移动 OS 鼠标并点击（[`NMElement.cs:570`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/NMElement.cs#L570)）。`ClickElement` 活动还支持偏移、鼠标键、双击、`KeyModifiers`（Ctrl/Shift/Alt 按压）与 `PostWait`（[`ClickElement.cs:54`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/Activities/ClickElement.cs#L54)）。虚拟点击**无命中检测、无遮挡判断、无滚动入视**，对遮挡/禁用元素也会尝试派发。
- **赋值路径**：`updateelementvalue(s)` 直接 `ele.value = data`（或 `innerText`/`innerHTML`），再派发合成 `change/input`（[`content.js:449`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NativeMessagingHost/addon2/content.js#L449)、[`:524`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NativeMessagingHost/addon2/content.js#L524)）；未用原生属性 setter、未派发 `blur`/键盘事件、**无赋值后读回校验**，成功仅以回复非空判断（[`NMElement.cs:536`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/NMElement.cs#L536)）。对 React/Vue 受控组件与依赖 blur/keydown 校验的老系统存在失效风险。对照 WorkPal：`browser.fill` 用原生 setter + `input`（绑定时再 `change`）并做读回校验与格式/精度校验（[`workbench_automation_dom.cjs:1344`](../../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs#L1344)），同一路径下更强。
- **键盘路径**：`NMElement.SendText/SetText/SendKeys` 发送 `sendtext` 在页面派发合成 `KeyboardEvent(keydown/keypress/keyup)` + `InputEvent(beforeinput)` 并逐字符 `element.value += ...`（[`content.js:1131`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NativeMessagingHost/addon2/content.js#L1131)），支持 `{enter}`、`{tab}` 等键名表；实现较粗糙（如 keyCode 计算用循环下标取单字符码点，多数字符为非数，[`content.js:1148`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NativeMessagingHost/addon2/content.js#L1148)）。`TypeText` 活动则走 OS 级键盘输入并支持延时/特殊键语法（[`TypeText.cs:26`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/Activities/TypeText.cs#L26)）。
- **可借鉴的只有"意识"而非实现**：① 区分"值注入"与"用户式输入"两条语义；② 输入前聚焦、输入后提交/失焦在真实系统中可能触发校验或查询。WorkPal 当前只覆盖值注入路径。

#### 3.4.5 表格、下载与事件探测器

- `GetTable`/`gettablev1`：按 XPath 找表，对 `table` 与常见 `div` 布局做行/列启发式推断（`row/col/tableRow/tableCell` 等类名，[`NMHook.cs:216`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/NMHook.cs#L216)），表头尝试 `span/b/strong/em/...` 回退（[`:316`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/NMHook.cs#L316)）；未关闭类型检查时对文本做**宽松类型猜测**：匹配 `^-?\d+(?:[.,]\d*?)?$` 即 `parseFloat`（逗号小数按点前截断、前导零丢失，如 `"00123"` 变 `123`，"1,5" 变 `1`），`true/false` 转布尔，复选框读 `checked`（[`:374`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/NMHook.cs#L374)）。**这是数据准确性的反面样本**，不得借鉴；WorkPal 抽取契约保持字符串真值 + 显式 Decimal 规格（locale/scale）的做法更好。
- `WaitForDownload` 在活动体内创建 bookmark，等待扩展的 `downloadcomplete` 事件唤醒，超时则由定时器以空结果恢复 bookmark（[`WaitForDownload.cs:28`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/Activities/WaitForDownload.cs#L28)、[`NMHook.cs:645`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/NMHook.cs#L645)）；下载与运行/行的绑定、去重、落盘路径约束完全依赖流程作者，弱于 WorkPal 受控下载生命周期。
- 探测器：`URLDetectorPlugin` 在标签导航更新时用正则匹配 URL 触发（[`NMHook.cs:532`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/NMHook.cs#L532)），`DownloadDetectorPlugin`、`WindowsClickDetectorPlugin/WindowsElementDetectorPlugin`（UI 元素出现、点击）、`KeyboardDetectorPlugin`（热键可限定前台进程，[`KeyboardDetectorPlugin.cs:99`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.Interfaces/KeyboardDetectorPlugin.cs#L99)）等，统一经 `Detector` 实体与 `DetectorsView` 管理、以 exchange（fanout）注册事件（[`Detector.cs:98`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/Detector.cs#L98)）。注意 `DetectorCheck` 在 URL 命中时会恢复名为 `DownloadDetectorPlugin` 的 bookmark（[`NMHook.cs:558`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/NMHook.cs#L558)），属复用粗糙留下的耦合味道。
- 对 WorkPal：常驻监听与 WorkPal 的"最小授权、不新增常驻监听/全局拦截"约束冲突，不引入；但"下载完成事件、URL 规整匹配"在 WorkPal 已有受控下载生命周期与 `recipe_freshness` 路由模板中覆盖。

### 3.5 录制器

- 录制由 `MainWindow.OnRecord` 启动，Windows 插件用全局钩子捕获输入并生成 `GetElement + ClickElement` 活动树；对浏览器内点击，Windows 插件先拿到前台进程，再让优先级更低的 NM 插件用页面上报的最近鼠标元素 `ParseUserAction` 解析（[`MainWindow.xaml.cs:3266`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/MainWindow.xaml.cs#L3266)、[`Plugin.cs:296`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/Plugin.cs#L296)）。
- 录制期启发式：
  - 向上最多 6 层寻找 `table/tr/td/th/thead` 或 `row/col/tablerow/tablecell` 类名，命中则把"点击"改录为 `GetTable`（加 Google 搜索结果的特殊识别）（[`Plugin.cs:325`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/Plugin.cs#L325)、[`:393`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/Plugin.cs#L393)）；
  - 开始录制时若浏览器当前有标签页，自动补一个 `OpenURL` 作为首步（[`Plugin.cs:463`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/Plugin.cs#L463)）；
  - 记录控件若支持输入/下拉，弹出 `InsertText` / `InsertSelect` 对话框让用户提供值或选项（[`MainWindow.xaml.cs:3324`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/MainWindow.xaml.cs#L3324)），值以字面量 `Assign item.value = <value>` 写入工作流（[`Plugin.cs:515`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/Plugin.cs#L515)）——**业务输入值明文进入流程资产并同步到服务端**，与 WorkPal "不存输入值、参数化编译 + 凭据零出站"口径相反，绝不借鉴；
  - UIA 选择器对不稳定文本做截断加通配符（如 SAP 会话 ID，[`WindowsSelectorItem.cs:134`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.Windows/WindowsSelectorItem.cs#L134)）；
  - 录制活动可批量暂存到 `EndRecording` 时一次性插入设计器（`recording_add_to_designer` 可切换实时插入，[`WFDesigner.xaml.cs:764`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/Views/WFDesigner.xaml.cs#L764)）。
- 编辑器体验：`SelectorWindow` 支持浏览实时 DOM 树、点击选取锚点、逐属性启用/停用、把选择器同步到当前页面树并高亮目标（[`SelectorWindow.xaml.cs:230`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.Interfaces/Selector/SelectorWindow.xaml.cs#L230)、[`:312`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.Interfaces/Selector/SelectorWindow.xaml.cs#L312)）。

### 3.6 WorkItems 队列与错误分类

- OpenFlow 侧提供工作项队列概念；机器人侧活动围绕它实现任务分发：`PopWorkitem`（弹出并下载附件）、`UpdateWorkitem`（回写状态/异常/附件）、`AddWorkitem`、`BulkAddWorkitems`、`DeleteWorkitem`（[`PopWorkitem.cs:30`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.WorkItems/Activities/PopWorkitem.cs#L30)、[`UpdateWorkitem.cs:37`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.WorkItems/Activities/UpdateWorkitem.cs#L37)）。
- 状态与重试字段：队列配置 `maxretries / retrydelay / initialdelay / success_wiq / failed_wiq`（[`WorkitemQueue.cs:38`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/WorkitemQueue.cs#L38)）；工作项字段 `state / retries / priority / lastrun / nextrun / errormessage / errortype / success_wiqid / failed_wiqid`（[`:180`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/WorkitemQueue.cs#L180)）；更新时允许 `successful / retry / processing`，并有 `IgnoreMaxRetries` 开关（[`UpdateWorkitem.cs:40`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.WorkItems/Activities/UpdateWorkitem.cs#L40)）。服务端具体退避/超时回收/流转实现不在本仓，未核实（见 §8）。
- **业务错误 vs 应用程序错误**：`ThrowBusinessRuleException` 抛 `BusinessRuleException`（[`ThrowBusinessRuleException.cs:24`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.WorkItems/Activities/ThrowBusinessRuleException.cs#L24)），`UpdateWorkitem` 据此设置 `errortype = "business"`（否则 `"application"`，[`UpdateWorkitem.cs:53`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.WorkItems/Activities/UpdateWorkitem.cs#L53)）；`InvokeOpenRPA` 对子流程的 `BusinessRuleException` 原样上抛（[`InvokeOpenRPA.cs:282`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/Activities/InvokeOpenRPA.cs#L282)），便于上层按业务失败处理而非重试。
- 优点：业务失败与技术重试分离的语义成熟；缺点：客户端不维护幂等/副作用账本，崩溃或超时后重试可能重复提交副作用；"未知结果"无第一类模型，需要流程作者自行保证幂等；这与 WorkPal 的"两阶段 WAL + 未知永不重派 + 业务回查"直接相悖，不可照搬其重试队列。

### 3.7 控制面、离线与可观测

- **机器人控制面**：`RobotInstance` 通过 WebSocket 连接 OpenFlow，按用户与角色注册队列（[`RobotInstance.cs:1863`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/RobotInstance.cs#L1863)），接收 `invoke / killworkflow / killallworkflows / invokecompleted` 等指令；忙碌时设置 `e.isBusy` 让消息过期由其他机器人接手（[`:1661`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/RobotInstance.cs#L1661)、[`:1703`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/RobotInstance.cs#L1703)），并校验参数、回传结果与错误（[`:1729`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/RobotInstance.cs#L1729)）。
- **离线优先**：实体继承 `LocallyCached`，写优先落本地 LiteDB，再增量同步 OpenFlow；按 `_version/isDirty/isLocalOnly` 处理冲突与重复键（[`LocallyCached.cs:14`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/LocallyCached.cs#L14)、[`StorageProvider.cs:11`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/StorageProvider.cs#L11)）。锁超时配置下会直接 `Environment.Exit(1)`（[`LocallyCached.cs:137`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/LocallyCached.cs#L137)），属于粗放治理。
- **可观测**：`WorkflowTrackingParticipant` 将工作流/活动状态写入日志，并以 `System.Diagnostics.Activity` 为每个活动创建 span、打标签、维护计时器，同时在 `TraceId/SpanId` 上贯穿调用子流程与远程指令（[`WorkflowTrackingParticipant.cs:102`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/WorkflowTrackingParticipant.cs#L102)、[`:230`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/WorkflowTrackingParticipant.cs#L230)、[`RobotInstance.cs:1802`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/RobotInstance.cs#L1802)）；实例级日志 `WorkflowInstance.console` 供界面查看；另有会话录像插件 `OpenRPA.AviRecorder`。无失败自动截图/DOM 快照留证机制。
- **安全姿态**：页面脚本注入/执行无域名与能力策略（[`content.js:787`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NativeMessagingHost/addon2/content.js#L787)）；脚本活动与机器人同进程同权限；无凭据零出站、外发分区、统一审计账本与审批票据；业务输入值可能以明文进流程定义（§3.5）。这些都是 WorkPal 已明确拒绝的模式。

### 3.8 强项与弱项（客观）

**强项**

1. **覆盖面广的经典 RPA 工程能力**：桌面 UIA、SAP、Java、IE、终端、图像/OCR、Office、数据库都有插件；对 Windows 企业内网应用经验沉淀多。
2. **录制器与选择器编辑器体验成熟**：多插件按优先级解析动作、实时 DOM 树同步/高亮/属性开关、表格与下拉的录制期语义提升（程度有限但方向清楚）。
3. **元素等待与增量循环原语**：`GetElement` 把"轮询直到出现 + 结果集循环 + 处理后再重扫差量"合为一个活动，简单直接地表达动态列表/追加加载。
4. **业务错误与技术错误分离**：`BusinessRuleException` + WorkItem `errortype` + retry/maxretries/success-failed 队列，是经典 RPA 队列运维范式。
5. **远程机器人控制面与追踪**：队列化指令分发、忙闲让渡、kill 控制、参数校验、trace 上下文贯穿子流程与远程调用。
6. **离线可运行**：本地 LiteDB 缓存 + 连接后同步，断网仍可执行。

**弱项**

1. **安全与审计先天缺失**：无写入账本/幂等键/未知结果模型/确认票据/动作读回；脚本同进程全权限；输入字面量可入流程定义；坐标点击与物理键鼠无遮挡/命中校验。
2. **无自愈与资产治理**：选择器漂移只能人工在 `SelectorWindow` 修改；无失败 episode、无版本化修订/回滚、无试跑门禁、无健康度/回归基线；工作流 `_version` 只是同步版本。
3. **恢复能力名不副实**：`RunPendingInstances` 未实现，崩溃恢复依赖 WF InstanceStore 且可被配置关闭；`WorkflowInstance.RunThis` 留有大段被注释的反射 hack（[`WorkflowInstance.cs:433`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/WorkflowInstance.cs#L433)）。
4. **定位与输入底层粗糙**：动作仅靠易失 `zn_id` 句柄（不在动作时重新解析选择器）；虚拟点击无命中/遮挡/滚动；赋值直接 `ele.value=` 无原生 setter 与读回；合成键盘事件 keyCode 计算有误；`Id/id` 匹配大小写缺陷；`tagtype == "type"` 判定错误（[`content.js:196`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NativeMessagingHost/addon2/content.js#L196)）。
5. **数据准确性薄弱**：`GetTable` 的穷举式表头回退与宽松数值猜测会静默丢前导零/错读小数（§3.4.5）；无 Schema/类型/精度/唯一键校验。
6. **平台与技术栈锁定**：Windows + WPF + WF（WF 已非微软主推方向）+ 每浏览器扩展 + 注册表安装；无法在 Electron/跨平台形态复用。
7. **工程健康度**：核心巨文件（`MainWindow.xaml.cs` 4087 行、`RobotInstance.cs` 2455 行）与大量注释死代码；全局静态/单例 + `Environment.Exit(1)` 式错误退出；同步阻塞 UI 线程与固定 `Thread.Sleep`；扩展与宿主协议无版本协商，靠现场注入 `gettablev1` 兜底（[`NMHook.cs:153`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/NMHook.cs#L153)）。
8. **文档线下化**：仓内 `docs/pages/*.md` 已全部跳转在线文档，可维护性依赖外部站点。

---

## 4. 逐维度对比：WorkPal 现状 vs OpenRPA

> 结论列中"WorkPal 强"表示保持现有设计、不因 OpenRPA 改动；"可借"表示本文建议或既有调研已覆盖的借鉴点；"不借"表示明确拒绝。

| 维度 | WorkPal 现状（基线） | OpenRPA 做法（源码证据） | 结论 |
|---|---|---|---|
| 整体定位 | Electron 内嵌业务页签 + Python 后端；声明式确定性 12 ops（0-LLM）+ AI 探索 + 经验沉淀；本地账本与票据 | Windows 桌面 WF 图灵完备工作流 + 可视化设计器 + 插件执行面 + OpenFlow 控制面 | 定位不同；**WorkPal 更适合可审计的 Agentic RPA**；OpenRPA 只作局部参考 |
| 页面感知与元素身份 | 观察票据（bindingId/seq/queryGeneration/documentGeneration）、候选证据（role/name/hitTest/occlusion/forgedRef/shadowRoot）；每步策略重新解析 | DOM 映射返回 xpath/css/属性 + 临时 `zn_id` 句柄；动作只用 `zn_id`，不重解析；无命中/遮挡校验 | **WorkPal 强**；`zn_id` 易失句柄不借 |
| 定位器模型 | `TargetLocator`：≤5 条白名单策略（id/test_id/label/alt/role(+name)/text(exact\|contains)/class_tokens/attr/css_safe）；运行时**强策略集合求交**，冲突即歧义；`within_ref/$current_row/frame_chain` 范围；禁止变量插值 | 每项属性可启用/停用、通配符掩码匹配；UIA 等做"最小唯一属性子集"挑选；支持 `{{变量}}` 插值；NM 以 XPath 主、CSS 备 | WorkPal 语义更强更安全；**借"在线体检/区分度意识"（O-2）**，不借最小裁剪与插值 |
| 动作执行与输入保真 | 隔离世界 DOM 执行；`probeHitTest`/多点遮挡判定；原生 setter + input/change + 读回；格式/精度/必填校验；无按键原语；无坐标 | 虚拟点击合成事件 / 物理坐标点击双路径；KeyModifiers/Focus/PostWait；`ele.value=` + change/input 无读回；合成键盘事件（keyCode 有缺陷）；OS 级 TypeText/SendKeys | **WorkPal 强**（安全/读回）；按键/失焦提交是唯一真实缺口 → **O-3 条件评估**，坐标/宏不借 |
| 等待与页面同步 | `browser.wait_for`（visible/hidden/detached，block 内轮询，`network_idle` 明确不可验证）；表循环按页码+行键稳定判定切页；观测 POST 分页链 | 轮询 `GetElement` 至超时（默认 3s）；`WaitForTab` 等 `tab.status=complete`；`WaitForVanish` 100ms 轮询；动作后可选等 tab 加载；大量固定 sleep | WorkPal 条件等待更精确；**不借**固定睡眠/tab 状态启发式 |
| 循环/条件/分页 | 三值条件 `flow.if`；`table.for_each_row`（仅 `next_button`、须从第 1 页、页码 +1、行键/总量/分页器冲突硬阻断）；`dataset.for_each`；无 while/嵌套/嵌套循环 | WF 任意循环/嵌套/条件/并行/TryCatch；分页无内建语义，靠 `GetElement` 重扫差量或手写 While + 模板；无连续性证明 | 表达力 OpenRPA 全但不可审计；**WorkPal 正确性证明强**；借其重扫差量机制补 `load_more`（**O-1**，合并 Skyvern P0-1） |
| 数据抽取与类型 | 抽取契约 value/gap 判别；alias 精确划分；correlationId 防陈旧；required 缺失失败；结果保持字符串；对账/报告链做精确金额与双源核对 | `GetTable` XPath + 启发式表头 + 宽松类型猜测（parseFloat/布尔/复选框），可跳过类型检查；无 Schema 校验 | **WorkPal 强**；OpenRPA 的类型猜测是反面样本，不借 |
| 录制与示教编译 | 只收 `isTrusted` 用户事件；静态控件提示（≤6 层路径、tableContext 等）；不存值；示教编译生成多策略目标与评审项；自定义下拉触发+选项合并；易变文本/低区分度无提示 | 全局钩子 + 插件依优先级解析动作；录制期查表容器改录 `GetTable`；`InsertText/InsertSelect` 采集字面量值写入流程；SAP 等易变文本截断加 `*`；实时选择器树同步/高亮 | 安全口径 WorkPal 强；**借表格/易变文本提示（O-5）**；不借明文值采集 |
| 写入安全与幂等审计 | `RowLedger` 两阶段 WAL（逐行 fsync、严格 JSONL）；未知不重派；`WriteContract` 业务回查（confirmed/rejected/unknown）；一次性确认票据；试跑证据门禁；字段组预检与读回 | 无内建写入账本/票据/回查；依赖流程作者 TryCatch 与 WorkItems 状态；重试可能重复副作用 | **WorkPal 远强**，保持 |
| 失败分类与重试 | `RecoveryBudget`（模型 0、只读重试 ≤2）；失败分类 + `ActionLoopGuard`；heal 票据（not_found + not_dispatched）；`BUSINESS_REJECTED` 已有证据与不可自动重试保护，但归入 `failed` 计数 | 无专用重试活动；WorkItem `retry/maxretries/retrydelay/initialdelay/nextrun/priority` + `IgnoreMaxRetries`；`errortype=business/application` | 队列重试不借（与未知不重派冲突）；**借业务驳回计数/口径区分（O-4）** |
| 自愈与经验沉淀 | 录制编译/修订链、版本历史与恢复、`ObservedRecipe` 新鲜度、`wb-*` 有界 LLM 自愈、heal 协议（人确认）；探索→v2.1 自动沉淀仍缺（Skyvern P1-1） | 无自愈；选择器漂移人工编辑；无版本历史/回滚/试跑基线/健康度 | **WorkPal 强**；OpenRPA 无可借自愈机制 |
| 触发/调度/批量队列 | 主 Agent/cron 触发可调用流程/技能；无独立调度器与分布式队列；本地行账本批量顺序执行 | Detectors（热键/URL/下载/UI 元素/点击/Exchange）+ OpenFlow 队列遥控；WorkItems 多机器人分发与成功/失败队列；RDService RDP 会话 | 多机器人/RDService 不适用；常驻监听与最小授权冲突 → 不借；批量并发不借（写副作用冲突） |
| 安全与合规隔离 | 单一 CDP 所有者、标签租约、域名白名单、策略档位（`guided_auto` 只读/禁 JS/禁上传）、凭据零出站、外发分区、`transform.py` 独立子进程与权限剥离、same-origin | 页面任意脚本注入/执行；进程内 Python/C#/VB 全权限；明文输入值入流程；无域名/外发策略；`Environment.Exit(1)` | **WorkPal 远强**，保持；不因 OpenRPA 引入进程内脚本/注入执行 |
| 可观测与诊断 | `[workbench.diag]` 结构化字段（session/turn/req/stage/reason/exc/ms）、运行态、账本、回执、`duration_ms`、`business_rejected` post_assert、诊断码、历史与审计 | 每活动 OTel span + tag/计时，`traceId/spanId` 贯穿子流程与远程指令；实例 console 日志；无失败截图/DOM 快照 | 各有侧重；WorkPal 已够用；**核对 trace 贯通作为诊断清单项**，不新增采集 |
| 扩展性与 UI | 浏览器单执行面但链路很深（v2.1 / wb-* / read 链）；前端有录制、任务维护、定位器编辑、批量、历史、账本、自愈卡；无拖拽流程设计器 | 插件化多执行面与多界面统一录制；可视化 WF 设计器、断点/单步/慢动作、选择器树同步窗口 | Agentic RPA 不需要图灵完备设计器；桌面/多端执行面若未来扩展到 C/S 系统，应另建独立执行器与同构账本，不引 OpenRPA |
| 工程健康 | 单体偏大（`runtime_bridge.py` 9570 行等）但契约与测试较完整（82+70+3 测试文件）；有 F/S 文档 | 核心巨文件、注释死代码、静态单例、阻塞 sleep、无版本协议、代码缺陷如 `Id/id` 失配 | WorkPal 健康度更好；OpenRPA 的工程教训（防巨文件/防静默宽松转换/防固定睡眠）有警示价值 |

---

## 5. 候选优化建议（初稿，含适配性分析）

> 优先级先按"对 Agentic RPA 定位（自主探索 / 稳定执行 / 自主学习）+ 政企数据准确与安全"的潜在收益给出；§6 反思后再定稿。所有建议均不改变现行 12 ops 与写安全不变量为前提（除非显式说明需评审）。

### 5.1 O-1（P0，与 Skyvern 调研 P0-1 合并）：追加式动态列表/分页的"重扫差量"实现

- **现状问题**：v2.1 `table.for_each_row` 仅支持 `pagination.mode="next_button"`，须从第 1 页起、页码严格 +1（[`automation_flow.py:645`](../../../jiuwenswarm/genesis_workbench/automation_flow.py#L645)、[`automation_runner.py:3780`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L3780)）；政企系统的"加载更多/滚动追加/自动加载"与大量卡片列表无法稳定批处理。Skyvern 调研 P0-1 已建议扩展 `url_page_param`/`load_more`，但未给出"如何证明追加过程没有漏行/重行"。
- **OpenRPA 依据**：`GetElement` 的"处理完循环体 → 等 500ms → 重扫同一目标 → 去掉已见集合 → 只处理新增"机制（[`GetElement.cs:120`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/Activities/GetElement.cs#L120)、[`:176`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/Activities/GetElement.cs#L176)）是处理追加列表/无限滚动的经典且简洁的工程模式；其"已见集合"用属性哈希（[`NMElement.cs:919`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/NMElement.cs#L919)），同时存在"文本变化即当新行"的重复风险，恰好反证 WorkPal 必须用业务行键与账本做身份与证明。
- **建议（合并落点）**：把 `load_more`/追加分页（Skyvern P0-1 的最小形态之一）的实现规范定为"重扫差量 + 双稳态终止"，并沿用 WorkPal 的全部证明链：
  1. **角色与边界**：作为 `table.for_each_row.pagination.mode` 的一种（命名建议 `load_more`，语义为"同一 `table_ref/row_ref` 目标在操作后只追加新行"），不新增第 4 套并行分页模型；仅适用于追加语义，不试图覆盖 URL 参数/游标/滚动。
  2. **扫描与身份**：仍由 `scan-table` 产出每行键；行键使用现有 `key_column_refs` + HMAC（续跑/跨运行去重语义不变）；`key_column_refs` 缺失或重复仍硬阻断（基线 `ROW_KEY_MISSING` 逻辑复用）。
  3. **追加证明**：每次循环体完成并 settle 后重扫，校验：① 已见行键集合为当前行键集合的子集，或仅在 `list_mutation_mode` 允许的 `shrink_on_mutate` 语义下记录收缩事件且不发生"收缩后又重现"；② 已见行键的相对顺序不漂移，新增行只出现在末尾追加区间（否则硬阻断，建议新错误码 `ROW_ORDER_DRIFT`/`ROW_SET_REWIND`，与 `ROW_KEY_COLLISION`/`ROW_KEY_MISSING` 同级）；③ 跨页重复键沿用 `ROW_KEY_COLLISION`；④ 连续两次重扫键集合与顺序完全一致且无新增（双稳态）才正常结束；也可选配一个三值 `end_when`（复用 `ConditionExpr` 与 `on_unknown` 语义，`unknown` 不冒充 false）表达"已无更多"显式结束。
  4. **预算与账本**：每次重扫计一次 `page_index` 并受 `max_pages`/`max_rows` 约束；截断时明确标记；每行仍写两阶段账本，续跑按行键跳过；下载/回执/字段组协议不变。
  5. **实现位置**：仅扩展 runner 的 `run_table_loop` 分支与 schema 校验 + 对应测试（含乱序/回退/重复/中途新增/双稳态/断点续跑/下载隔离）；编译示教（`compile_teaching_note` / 修订动作）可后置到独立小步，不阻塞运行时能力。
- **折中**：若不想扩充 `pagination.mode` 枚举，可先仅在 `pagination.mode="load_more"` 的 `max_pages` 语义下支持；不动 `current_page`/`next_button` 原行为。
- **明确不做**：不引入 OpenRPA 式"哈希相等即去重"；不让"未发现新行"在页面仍在加载时草率结束（需双稳态 + 可选 `wait_for`/条件）；不做无界滚动；不把 key 缺失的列表当可批量对象（宁可拒绝执行）。

### 5.2 O-2（P0/P1）：定位器体检（只读在线试定位）与保守的编译静态提示

- **现状问题**：编译期 `build_target_from_hint` 按 `test_id > id > role+name > label > text > data-* > class_tokens > css_safe` 顺序生成 ≤5 条策略，仅做语法校验（[`automation_flow.py:406`](../../../jiuwenswarm/genesis_workbench/automation_flow.py#L406)），不做唯一性/歧义/易变性判断；`preflight` 对 `strict_readonly`/`controlled_export` 只返回准入分类、不校验定位器，对写流程只构建审批清单与票据（[`automation_runner.py:2135`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L2135)）。问题往往在批量跑到第 N 行或首次点击时才以 `AMBIGUOUS`/`NOT_FOUND` 暴露，用户只能事后靠 heal 处理。
- **OpenRPA 依据**：`SelectorWindow` 提供实时 DOM 树同步、逐项匹配、定位高亮（[`SelectorWindow.xaml.cs:230`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.Interfaces/Selector/SelectorWindow.xaml.cs#L230)）；UIA 等的 `EnumNeededProperties` 用"在兄弟中是否唯一命中"挑选属性（[`WindowsSelectorItem.cs:194`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.Windows/WindowsSelectorItem.cs#L194)）。
- **建议**：
  - **O-2A 只读在线试定位（P0）**：在 `AutomationLocatorEditor` / `TaskMaintenance` 提供"试定位"操作（草稿编辑态与预检均可触发，读操作、不发写动作、不弹模型）：对单个 target 调用现有策略求交能力（Electron 侧可用 `element_exists` / 扫描只读探针或复用 `selectStrategyMatches` 的只读入口），返回：匹配总数、逐策略命中数、是否存在强策略冲突（`conflict`）、是否仅剩弱策略（`class_tokens`）、遮挡状态（`occluded`）、是否在权限范围外（`scope_missing`）；`cardinality=one` 的目标若匹配 0/多/冲突给出可读诊断与建议方向（例如需要 `within_ref` 行锚点、补充 `data-*` 策略、去掉过于宽泛的 `text contains`）。写流程的试定位仍在执行租约/同源/权限校验下只读执行，不签发也不消费写票据。
  - **O-2B 可选只读预检摘要（P0 子项）**：对 `strict_readonly` / `controlled_export` 预检（[`preflight`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L2135)）可附带一份"当前页可解析目标体检摘要"，仅作提示，不阻断；不支持的元素状态（如需翻页后才出现、行模板目标）标为 `not_checked` 而不是失败。
  - **O-2C 编译静态提示（P1）**：利用已有 `review_items` 机制（现有 `MUTATING_STEP`、`MISSING_LOCATOR`、`RECORDING_GAPS` 等）新增**非阻断**提示项，规则保持保守可解释：
    1. `LOCATOR_WEAK_ONLY`：目标只有弱策略（`class_tokens`/`css_safe`）或策略为空；
    2. `LOCATOR_VOLATILE_TEXT`：`text`（exact/contains）、`label` 或 `role.name` 含明显易变片段（四位年份+日期/时间格式、连续流水号/长数字串、会话/令牌样式）；
    3. `LOCATOR_DUPLICATE_STRATEGY`：同一策略重复出现。
    提示只进入待办/评审列表，不自动改目标、不自动删策略、不阻断保存与运行。
- **对"最小唯一属性集"的取舍**：**不借"把策略裁剪到唯一匹配的最小子集"**。OpenRPA 匹配是单属性组合（AND 直接硬匹配），精简属性可减少脆弱因素；WorkPal 是"多条独立策略运行时集合求交、冲突即歧义"，保留多条相互独立的强策略正是抗漂移能力来源（某条策略失效时其余仍能定位且能互相印证），按当前页面样本裁剪反而会降低未来漂移后的存活率。只借其"唯一性/区分度"检查意识用于诊断。
- **明确不做**：不做自动"修复/重写"定位器；不因体检结果阻断保存/运行（避免把动态页面误判变成堵塞）；不在体检中调用模型或用视觉坐标。

### 5.3 O-3（P1 初稿，反思后降为 P2 条件项）：受限按键/提交语义

- **现状问题（已复核）**：`browser.fill` 仅接受 textarea 与常见文本类 input，用原生 setter 写值并派发 `input`、`if (bound()) change()`（[`workbench_automation_dom.cjs:1344`](../../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs#L1344)）；不派发 `blur`/`keydown`/`keypress`，12 ops 中也没有按键/提交原语（[`automation_flow.py:51`](../../../jiuwenswarm/genesis_workbench/automation_flow.py#L51)）。部分老系统（JSP/ASP/ExtJS）在搜索框输入后必须按 Enter（keydown）或失焦（blur）才发起查询/校验，否则用户只能额外找"查询"按钮点击——多数能兜住，但确有只能 Enter 触发或失焦必触发校验的场景。
- **OpenRPA 依据**：同时有 `sendtext/sendkeys`（页面合成键盘事件 + 键名表，[`content.js:1131`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NativeMessagingHost/addon2/content.js#L1131)、[`:1195`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NativeMessagingHost/addon2/content.js#L1195)）与 `TypeText`（OS 级按键、支持特殊键语法与逐键延时，[`TypeText.cs:26`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/Activities/TypeText.cs#L26)）；`ClickElement` 还支持 `KeyModifiers` 与 `Focus`（[`ClickElement.cs:54`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/Activities/ClickElement.cs#L54)）。
- **建议（若做）**：
  1. 新增受限原语 `browser.press_key`（或作为 `browser.fill` 的受控 `commit` 变体）：键集合白名单仅 `Enter / Tab / Escape`（可讨论是否加 `ArrowDown/ArrowUp` 且仅作用于自定义下拉打开后的选项选择），**不接受**任意组合键/字符输入/系统快捷键/重复击键宏；参数必须绑定 `target_ref`（先在目标上校验可达/未遮挡/未禁用/身份绑定未漂移），不允许"对当前焦点盲按"。
  2. 语义分类必须并入写安全：`Enter` 可能触发表单提交/保存，默认按 `mutating=true` 对待（由服务端按步骤重算 `risk_tier`，不能由客户端声明降级），进入既有的写批次判定/确认票据/试运行门禁；`Escape` 可配置但不默认提交；`Tab` 属焦点移动，也可能触发 blur 校验，需 `mutating` 声明与读回/后续 `wait_for`。
  3. 可信输入通道：页面内合成 `KeyboardEvent` 不会触发浏览器原生默认行为（如回车提交表单、Tab 移焦），真实的 Enter 需 Electron 主进程对授权 `WebContentsView` 用 `webContents.sendInputEvent` 注入键事件；这引入了"隔离世界 DOM 执行"之外的新输入面，必须复用既有执行租约、执行遮罩、身份/代际守卫，校验目标仍处于焦点与可达，并保持可取消；事件后续效果仍需用既有观察/回执判定，不能假设"已派发即成功"。
  4. 若只想最小改动：仅评估"在 `browser.fill` 后可选派发 `blur`"是否安全；`blur` 同样可能触发自动保存/校验，需遵守 `mayPersist`/`authorizedAutosave` 守卫，不能无条件加。
- **边界与折中**：不做坐标键鼠、不做 OS 级 TypeText 宏、不做粘贴/剪贴板活动；先收集真实业务站点中"必须 Enter/blur 才工作"的证据，再决定是否值得引入新操作与新输入通道（这也是反思后降级的原因）。

### 5.4 O-4（P1，低成本）：业务驳回（`BUSINESS_REJECTED`）的终态与回执口径区分

- **现状（源码复核，修正初读印象）**：当写回查返回 `rejected` 或步骤失败但业务明确驳回时，runner 置 `err_body="BUSINESS_REJECTED"`、`post_assert="business_rejected"`，但账本 `outcome` 仍为 `failed`（[`automation_runner.py:3555`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L3555)）；`_prior_confirmed` 对带 proof 的业务驳回**不计为已确认、也不产生重试授权**（[`automation_runner.py:2015`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L2015)）；`resolve-row` 的 `retry_once` 只适用于 `unknown_outcome`（[`:1328`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L1328)），重试授权仅由 `HUMAN_RETRY_APPROVED` 产生。因此**不存在"业务驳回被自动重试"的漏洞**，与 OpenRPA `errortype=business` 的精神一致。
- **OpenRPA 依据**：`BusinessRuleException` → `errortype="business"`（[`UpdateWorkitem.cs:53`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.WorkItems/Activities/UpdateWorkitem.cs#L53)）、业务拒绝流程原样上抛（[`InvokeOpenRPA.cs:282`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/Activities/InvokeOpenRPA.cs#L282)）——业务失败与技术故障分列是 RPA 对账的成熟实践。
- **真正缺口**：回执 counters `summary` 只区分 `succeeded/failed/skipped_condition/uncertain/unknown_outcome/...`（[`automation_runner.py:511`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L511)），`business_rejected` 混在 `failed` 中；`decide_run_status` 可能把整批标为 `failed` 但原因未区分"存在业务驳回"与"存在技术失败"（[`:446`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L446)）。批量对账与业务跟进时无法一眼区分"技术故障需重跑"和"业务规则拒绝需人工/业务处理"。
- **建议（最小改动）**：
  1. 回执 counters 与导出报表新增独立计数 `business_rejected`（`failed` 计数可保持总数不变或另拆 `failed_technical`，评审定口径），`run receipt`/`ledger export` 带出；
  2. 终态原因在 `failed` 基础上可区分 `BUSINESS_REJECTED_ROWS`（与 `COLLECTION_INCOMPLETE`、`UNKNOWN_OUTCOME` 等并列），UI 显示"业务驳回 N 行"；
  3. 文档与测试明确：`BUSINESS_REJECTED` 不进入自动重试与 `retry_once`（现状已满足，补回归测试防回退）；`mark_succeeded` 仍需 `evidence_ref` 业务确认路径不变。
- **明确不做**：不改 `RowLedger.is_processed` 对已处理/可重试的核心语义；不改账本阶段模型；不为了"区分"发明新的行状态机。

### 5.5 O-5（P2）：录制/编译的表格与易变文本提示

- **现状**：录制提示已包含 `tableContext`（`inTable/columnHeader`）等静态结构（见基线 §3.3），但编译环节没有利用表格上下文提示用户"这次点击位于表格行内，是否升级为表格批处理/抽取"，也不会提示某个精确文本策略包含明显易变内容。
- **OpenRPA 依据**：录制点击落在表格/类表格容器内时自动改录 `GetTable`（[`Plugin.cs:325`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/Plugin.cs#L325)、[`:393`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/Plugin.cs#L393)）；对易变名称做截断+通配符（[`WindowsSelectorItem.cs:134`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.Windows/WindowsSelectorItem.cs#L134)）。
- **建议**：仅在示教完成页/编译结果/定位器编辑器给出**非阻断、可忽略的提示**：① 若记录的 click/input 位于 `in_table` 且同一行结构重复，提示可考虑 `upgrade_batch`（表格循环）或 `insert_extract_fields`；提示不自动改写示教或草稿。② 若编译生成的 `text`/`label`/`role.name` 含高熵/日期型片段，在 `review_items` 增加与 O-2C 一致的 `LOCATOR_VOLATILE_TEXT` 提示并说明可改用 `data-*`/`contains`/`within_ref`。不引入通配符定位策略（WorkPal 的 `exact|contains` 已足够且更可控）。
- **明确不做**：不自动把点击转批处理、不自动生成通配符选择器、不在录制时收集字面量输入值。

### 5.6 O-6（P2，评估项）：只读/prefill 子流程组合（InvokeOpenRPA 语义参考）

- **OpenRPA 依据**：`InvokeOpenRPA` 支持带类型/方向的参数传递、以 bookmark 等待子流程完成并回传输出、异常沿子流程传递（含 `BusinessRuleException` 原样上抛）、`traceId/spanId` 透传、`WaitForCompleted` 与 `killIfRunning`（[`InvokeOpenRPA.cs:39`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/Activities/InvokeOpenRPA.cs#L39)、[`:186`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/Activities/InvokeOpenRPA.cs#L186)）。
- **对 WorkPal 的含义**：WorkPal 已有 Agent 侧可调用流程（`workbench_invoke_saved_flow`、`callable_flows` 提案）与 `dataset.for_each`，但 v2.1 流程 A 内部不能调用已验证的流程 B。"把常用只读/prefill 组合成子流程"对"经验沉淀/复用"有概念吸引力。
- **为何本期不做（初评即倾向拒绝）**：运行期 `flow.call` 会引入嵌套定义摘要/`lock` 闭包（子流程修订变化是否让父流程审批失效）、账本归属与行键作用域、写票据与试运行证据传递、预算/嵌套深度/取消语义、依赖锁定与历史恢复等一整套新契约；编译期内联（把子流程步骤展开进父流程）虽零运行时改动，但失去单一维护点（子流程修复不自动传播），与其"沉淀可复用资产"的初衷相悖。在已有 `wb-*` 技能、观测配方、可调用流程三条复用路径之下，收益不足以支撑本轮复杂度，**列为观察项**。重启条件：真实业务出现稳定的"只读/预填序列被多流程复用且需单点更新"需求，且愿同步评审 lock/digest 闭包与回归基线。

### 5.7 O-7（核对项，不单列功能）：trace/诊断一致性

- OpenRPA 用每活动 OTel span、计时与 `traceId/spanId` 透传把子流程/远程调用的追踪串起来（[`WorkflowTrackingParticipant.cs:230`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/WorkflowTrackingParticipant.cs#L230)、[`RobotInstance.cs:1802`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/RobotInstance.cs#L1802)）。WorkPal 已有 `[workbench.diag]` 字段、`run_id`、`duration_ms`、extract `correlationId` 与账本 `operation_id`；建议只做一次核对：确认同一 run 的 `run_id`/`request_id` 能从回合日志贯穿到 Electron 桥调用、抽取回执、账本与导出，缺失则补字段对齐，**不新增持续遥测或截图**。

### 5.8 明确不建议借鉴清单

| 项 | OpenRPA 依据 | 为什么不适合 WorkPal | 替代/保持 |
|---|---|---|---|
| WF 图灵完备表达式与 VB/C# 条件 | 工作流即 WF 活动树，表达式任意 | 与"非图灵完备 12 ops、可审计、条件三值防未知冒充"的确定性边界冲突 | 保持 12 ops 与三值条件；扩展只做定向受限原语 |
| 进程内 Python/C#/VB 脚本 | `InvokeCode` + Python.NET/CodeDom | 同进程同权限、无隔离、攻击面大 | 保持 `wb-*` 无特权 `execute_unprivileged_transform` |
| XPath/`zn_id`/字符串插值定位器 | `NMSelector`、`Selector.ReplaceVariables`、`content.js` | 属性哈希/易失句柄/字符串拼接易变且可被数据注入；无歧义拦截 | 保持白名单策略 + 强策略求交 + `within_ref` |
| 物理坐标点击 / 视觉 OCR 兜底进入写路径 | `NMElement.Click(VirtualClick=false)`、`OpenRPA.Image`、Tesseract | 写安全要求 DOM 可达/遮挡/身份二级校验，坐标不可审计且依赖布局 | 保持无坐标写路径；OCR 仅限只读附件场景 |
| 宽松表格类型猜测 | `NMHook.cs` `gettablev1` parseFloat/布尔 | 前导零丢失、逗号小数错读、静默改类型，违背数据准确 | 保持字符串真值 + 显式格式/精度/枚举校验 |
| 录制字面量值入流程 | `InsertText` + `Assign item.value` | 明文业务值/凭据进入资产与同步链路，违背凭据零出站 | 保持只存控件静态提示 + `arg_n` 参数化 |
| WorkItems 分布式队列/自动重试/多机器人 | `WorkItem` 字段、`Pop/UpdateWorkitem`、`isBusy` 让渡 | 与"未知结果永不自动重派 + 逐行业务账本"直接冲突；本地单用户无需分布式 | 保持单 run 账本与人工核对授权 |
| 常驻 Detectors 监听 | 热键/URL/下载/UI 元素探测器 | 与"最小授权、不新增常驻监听/全局拦截"约束冲突 | 保持主 Agent/cron 触发与宿主受控事件 |
| 扩展+NativeMessaging 替代内嵌视图 | `addon2` + host + pipe | WorkPal 拥有 Electron 宿主，隔离世界更可控；扩展方案用于外部浏览器另有安全/版本负担 | 仅未来"接管用户自有外部浏览器登录态"时评估 |
| OpenFlow 控制面/离线同步 | `RobotInstance` WebSocket 队列、`LocallyCached`、`Watch` | 本地桌面与云端账号体系是两套治理；WorkPal 本地文件与租约契约更严格 | 保持本地资产/账本与现有平台接口 |
| 最小唯一属性裁剪选择器 | `EnumNeededProperties` | 单属性集合裁剪降低多策略求交抗漂移力 | 只借唯一性体检（O-2），不裁剪 |
| 父子流程运行时调用 | `InvokeOpenRPA` bookmark 等待 | 破坏定义摘要/锁/票据/账本闭包，见 O-6 | 本期不做，保留观察 |

---

## 6. 反思一轮：适配性、优雅度与真实增益

> 目的：不把"复杂度"当收益，也不把"看起来优雅"当适配。逐项自问：是否贴合 WorkPal 的 Agentic RPA 定位（自主探索 / 稳定执行 / 自主学习）、是否符合最佳实践、相比现状是否真有提升、是否引入新的安全/契约负担。

| 初稿建议 | 对定位的真实增益 | 优雅度 / 最佳实践 | 风险与代价 | 反思结论 |
|---|---|---|---|---|
| **O-1** 重扫差量分页 | 高：直接补"复杂分页/动态列表"能力缺口，服务批量读取与写入 | 中高：已有 `scan-table`/行键/分页冲突检查，可复用；但若新造一套与 `next_button` 平行的证明逻辑会重复且易分叉 | 需新增 schema/分支/测试；追加语义的边界（重排/收缩/虚拟列表）必须硬阻断，不能让"重扫"变成宽容判定 | **保留，但合并为 Skyvern P0-1 `load_more` 的实现规范**：不另起形态编号、不复造证明；用"双稳态 + 行键单调/不回退/不重复"实现；仅 append-only，其余形态按原 P0-1 分步 |
| **O-2** 定位器体检 + 编译提示 | 高：把"试错后 heal"前移为"保存/运行前发现"，提升步骤可靠性与示教沉淀质量 | 高：只读复用现有策略求交，不触写安全、不新增模型；符合"可点击即成功"（提前暴露未就绪） | 在线检查受页面状态影响（待翻页/行模板/异步加载），误报会伤害体验；若做成门禁会堵塞用户 | **保留主项，收敛范围**：体检只做提示与编辑器辅助、不做保存/运行门禁；`cardinality`/`within_ref` 感知，行模板显示"N 行匹配"而非失败；静态提示只用保守规则；**否决**裁剪策略（与 WorkPal 多策略求交哲学相冲突） |
| **O-3** 受限按键/提交 | 中：只对少数"必须 Enter/blur"的老系统成立，多数场景可由点击查询按钮/现有 `fill+change` 覆盖 | 中低：DOM 合成按键不触发原生默认行为，必须新增 Electron `sendInputEvent` 可信输入面；会扩大确定性执行模型的攻击面与测试矩阵 | 新 op/新通道/新 `mutating` 分类/确认票据与遮挡焦点语义，成本中偏大；Enter 触发提交的副作用语义需要严审 | **降级为 P2 条件项**：先收集真实站点证据；若做，必须白名单 + 绑定目标 + 默认 `mutating=true` + 写票据/租约/遮罩/守卫测试齐全；不做任意键宏/坐标；可先评估更小的 `fill` 可选 `blur`（受 autosave 守卫约束），但不默认开启 |
| **O-4** 业务驳回收口 | 中：批量对账/报表把"业务规则拒绝"与"技术失败"分开，减少误判与重复排查 | 高：极小改动、沿用既有 `post_assert=business_rejected` 与 proof，不动账本状态机 | 初稿误以为业务驳回可被重试——核源码后已确认现有保护完善（[`_prior_confirmed`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L1974)、[`resolve_row`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L1312)），无需安全修复 | **保留但降预期**：仅补回执/计数/终态原因与回归测试；不夸大收益，不改核心不变量 |
| **O-5** 录制表格/易变文本提示 | 中低：对经验沉淀与沉降低级错误有辅助价值，不解决核心执行问题 | 中：复用已有 `tableContext` 与 `review_items`，零运行时影响 | 提示过多会噪声化；误判易变文本可能干扰用户 | **保留 P2**：非阻断、可忽略、规则保守；不自动转换示教 |
| **O-6** 只读/prefill 子流程 | 概念上有复用价值，但当前三套复用资产（v2.1 / ObservedRecipe / wb-*）已覆盖多数场景 | 低：运行时调用破坏 lock/digest/账本/票据闭包，编译期内联破坏单一维护点；两种实现都不够优雅 | 若强做会扩大审批/回归/恢复面 | **放弃本轮**：列为观察项，写清重启条件 |
| **O-7** trace 核对 | 低：诊断可用性小优化 | 高：只核对不扩采集 | 无 | **并入诊断清单核对**，不单列 |

**反思后的关键认识**

1. **OpenRPA 的优点几乎都是"经典 RPA 的工程体验"**（录制提示、选择器编辑器、循环原语、队列错误分类、远程运维），而不是 Agentic RPA 的"探索—验证—学习"闭环；对 WorkPal 最有价值的不是任何一段可直接抄的代码，而是几处**产品化取舍的反面/正面参照**：肯定其"业务错误分列""实时选择器体检""差量重扫思想"；否定其"明文录制值、易失句柄、宽松类型猜测、自动重试队列、进程内脚本"。
2. **WorkPal 的哲学是"证据与保守"，不是"覆盖更多界面"**：O-2 如果做成"自动裁剪到单属性"或"阻断式门禁"，会和这套哲学背道而驰。保留"只诊断、不改写、不阻断"才是优雅解。
3. **真正值得排期的只有三件事**：分页追加形态（O-1）、只读定位器体检与保守编译提示（O-2）、业务驳回计数口径（O-4）；O-3/O-5 作为条件项与体验项，O-6 明确不做。这样既回应了用户"复杂分页有问题、流程稳定、数据准确、经验沉淀"的诉求，又不扩张运行时契约与攻击面。

---

## 7. 最终借鉴方案（收敛后）

| 编号 | 优先级 | 收敛后动作 | 借鉴来源（OpenRPA） | 与既有工作包关系 | 规模 | 验收要点 |
|---|---|---|---|---|---|---|
| **O-1** | **P0** | 以"重扫差量 + 双稳态终止 + 行键单调/不回退/不重复证明"落地 `table.for_each_row.pagination.mode="load_more"`（追加语义） | `GetElement` 的已见集合差量与 `LoopAction` 重扫（[`GetElement.cs:120`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/Activities/GetElement.cs#L120)、[`:176`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/Activities/GetElement.cs#L176)） | **合并进 Skyvern 调研 P0-1** 的 `load_more` 形态，不新增平行分页模型；复用现有行键/账本/冲突阻断/续跑 | M | 乱序/回退/重复键硬阻断；连续两稳态才结束；`end_when` 三值未知不冒充 false；续跑不重派；下载/回执不串行；`next_button` 原行为回归通过 |
| **O-2A** | **P0** | 定位器编辑器/草稿维护"只读试定位"：匹配数、逐策略命中、冲突/弱策略/遮挡/范围外诊断，`cardinality` 感知，不做门禁 | `SelectorWindow` 实时同步/高亮（[`SelectorWindow.xaml.cs:230`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.Interfaces/Selector/SelectorWindow.xaml.cs#L230)）与唯一性意识（[`WindowsSelectorItem.cs:194`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.Windows/WindowsSelectorItem.cs#L194)） | 接入现有 `AutomationLocatorEditor`/`TaskMaintenance` 与 Electron 策略求交只读入口；仅扩展 UI/只读接口 | M | 不触发写动作/写票据/模型；当前页不可判定项标 `not_checked`；强策略冲突与仅弱策略可复现提示；权限/同源/租约校验保持 |
| **O-2B/2C** | P1 | 只读预检附带体检摘要（可选）；编译生成保守静态提示项（弱策略/易变文本/重复策略）到 `review_items` | 同上 | 与 12-26/12-28 预检与评审提示衔接；不改 `validate_automation_document` 阻断规则 | S | 提示不阻断保存/运行；易变文本规则无已知业务误伤样本；现有评审项契约兼容 |
| **O-4** | **P1（低成本）** | 回执 counters/导出/终态原因区分"业务驳回"与"技术失败"；补回归测试锁定 `BUSINESS_REJECTED` 不可重试 | `BusinessRuleException`/`errortype=business`（[`UpdateWorkitem.cs:53`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.WorkItems/Activities/UpdateWorkitem.cs#L53)） | 接入 12-28 3A 回执口径；不动 `RowLedger` 状态机 | S | 业务驳回单列计数且场景可对账；`retry_once` 仍只作用于 `unknown_outcome`；既有回执字段向后兼容（如需新增字段遵循既有 schema 扩展方式） |
| **O-5** | P2 | 示教/编译的表格行提示与易变文本提示（非阻断、可忽略） | 录制期表格识别（[`Plugin.cs:325`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/Plugin.cs#L325)）、易变文本截断思想（[`WindowsSelectorItem.cs:134`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.Windows/WindowsSelectorItem.cs#L134)） | 复用录制 `tableContext` 与现有 `review_items`/示教面板 | S | 不自动改写示教/草稿；提示可关闭；不影响既有编译测试 |
| **O-3** | P2 条件项 | 仅在真实老系统证据支持时评估 `browser.press_key`（白名单 Enter/Tab/Escape，目标绑定，默认 `mutating=true`，可信 `sendInputEvent` 通道 + 既有守卫）或受限 `fill` 的 `blur` 变体 | `TypeText`/`sendkeys`/`ClickElement`（[`TypeText.cs:26`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/Activities/TypeText.cs#L26)、[`content.js:1131`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NativeMessagingHost/addon2/content.js#L1131)） | 新契约，需设计评审；先产出证据清单与威胁模型 | M/L | 写票据/准入/遮罩/租约/身份守卫/读回测试齐全；不引入任意键宏/坐标/系统快捷键 |
| **O-6** | 暂不纳入 | 只读/prefill 子流程组合不进入本轮；保留观察项与重启条件 | `InvokeOpenRPA` 参数/等待/错误/追踪语义（[`InvokeOpenRPA.cs:39`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/Activities/InvokeOpenRPA.cs#L39)） | 不触现有 v2.1 契约 | — | — |
| **O-7** | 核对项 | 核对 `run_id/request_id` 在回合日志→桥→抽取回执→账本→导出的贯通性，缺字段则对齐 | 活动 span 与 trace 透传（[`WorkflowTrackingParticipant.cs:230`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/WorkflowTrackingParticipant.cs#L230)） | 并入诊断/可观测常规维护 | S | 不新增持续采集；同一 run 的日志可按一个 id 串起来 |

### 7.1 如果只做三件事

1. **O-1**：把 `load_more`/追加列表用"重扫差量 + 双稳态 + 行键证明"做稳（与 Skyvern P0-1 同一工作包），覆盖政企系统常见的"加载更多/自动追加"。
2. **O-2**：上线只读"试定位"体检与编译期静态提示，让定位歧义/易变文本在保存与运行前被发现，而不是跑到第 N 行才由 heal 兜底。
3. **O-4**：把业务驳回在回执与终态口径里从技术失败中分列出来，直接服务批量对账与业务跟进。

### 7.2 不可突破的边界

- 遵守 12-07 五条不变量（宿主隔离、凭据零出站、读写分治、浏览器特权与数据脚本分离、单一 CDP 所有者）与 12-26/12-28 约束：不新增持续截图、常驻感知、额外模型调用、全局拦截或新权限。
- O-1 新形态必须**用行键与连续性证明替换** OpenRPA 的哈希去重，不得放宽既有硬阻断；O-2 是只读诊断，不得成为阻断门禁；O-3 若启动须走完整写安全评审；不复制 OpenRPA 源码（MPL 且其实现模式已被否定），只做行为/设计层借鉴。
- 任何实施前先读目标文件、核对当前行号与契约；测试使用临时工作区与合成 DOM 夹具，不操作真实业务系统。

---

## 8. 调研边界与待核实事项

1. 本文为**源码走读结论**，未运行 OpenRPA、未在真实政企业务站点实测；所有 OpenRPA 行号基于 commit `da885a99`、WorkPal 行号基于 2027-01-01 工作区 HEAD `006b88e89`，漂移时按符号检索。
2. **OpenFlow 服务端不在参考仓内**：WorkItem 的 `retry/nextrun/priority/failed/abandoned/success_wiq` 服务端退避与回收逻辑、exchange 实际投递语义，本文仅依据客户端字段与活动行为描述，未核实服务端实现。
3. 浏览器扩展存在 `addon/` 与 `addon2/` 两套（`addon2` 为当前主用，旧 `addon` 为早期版本），本文以 `addon2/content.js` 与 `addon2/background.js` 为准；`openrpautil.js` 为同源副本。扩展在 Firefox/Edge 的差异（如 `browser.*` 命名空间适配）未逐项核对。
4. OpenRPA 的 `NMSelectorItem.EnumNeededProperties` 在 NM 构造路径未被调用（仅 UIA/IE/Java 调用），因此"最小唯一属性集"在浏览器侧只代表设计意图，不代表实际启用。
5. 需评审决定的事项：
   - O-1 的最终模式名（`load_more` 或其他）、`end_when` 是否纳入首版、双稳态扫描的 settle 条件与错误码命名；
   - O-2 的体检入口落点（仅编辑器 / 预检摘要 / 独立只读接口）、`cardinality` 与行模板的展示规则、静态提示规则清单与阈值；
   - O-4 的计数口径（`business_rejected` 是否从 `failed` 拆出、终态原因枚举、导出表列）；
   - O-3 是否有真实系统案例可作为启动依据，以及是否接受在确定性执行模型中新增可信按键输入面；
   - O-5 示教/编译提示的 UI 位置与可关闭策略。
6. 本文未改任何运行时契约、schema、权限或存储布局，不视为已批准或已实施。

---

## 9. 参考资料

- 参考仓：`D:/Work/workspace/python/ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa`（commit `da885a99`，版本 `1.4.57.13`，MPL-2.0，仅行为/设计层借鉴）。
- WorkPal 现行基线：[WorkPal 应用助理浏览器自动化与轻量 RPA 设计实现现状](./WorkPal应用助理浏览器自动化与轻量RPA设计实现现状_2027-01-01.md)。
- WorkPal 既有设计：[自动化流程与 RPA 能力升级方案](./应用助理自动化流程与RPA能力升级方案_2026-12-22.md)、[可信执行架构优化设计](./应用助理浏览器自动化与可信执行架构优化设计_2026-12-26.md)、[操作结果核验与局部恢复优化设计](./应用助理操作结果核验与局部恢复优化设计_2026-12-28.md)、[通用 AI 自动化引擎与技能编排产品及架构设计方案](../WorkPal通用AI自动化引擎与技能编排产品及架构设计方案_2026-12-07.md)。
- 同系列调研：[Skyvern 调研](./开源项目-Skyvern调研与WorkPal应用助理自动化优化建议_2027-01-01.md)、[workflow-use 调研](./开源项目-workflow-use调研与WorkPal应用助理自动化优化建议_2027-01-01.md)、Midscene / Stagehand / qz-browser-agent 调研（同目录）。
- WorkPal 契约：`.agents/agent-docs/specs/jiuwenswarm/genesis_workbench/S_01_read_only_execution.md`～`S_05_write_effect_recovery.md`。

---

## 附录 A：OpenRPA 关键源码地图

| 子系统 | 文件与锚点 | 说明 |
|---|---|---|
| 插件加载 | [`OpenRPA.Interfaces/Plugins.cs:68`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.Interfaces/Plugins.cs#L68)、[`:272`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.Interfaces/Plugins.cs#L272) | 反射扫描五类插件 + 目录 DLL 扩展 |
| 插件契约 | [`IRecordPlugin.cs:12`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.Interfaces/IRecordPlugin.cs#L12)、[`IRunPlugin.cs:10`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.Interfaces/IRunPlugin.cs#L10)、[`IElement.cs`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.Interfaces/IElement.cs) | 录制解析/选择器枚举/生命周期钩子/元素操作 |
| 选择器模型 | [`OpenRPA.Interfaces/Selector/Selector.cs:14`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.Interfaces/Selector/Selector.cs#L14)、[`SelectorItem.cs:55`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.Interfaces/Selector/SelectorItem.cs#L55)、[`PatternMatcher.cs:19`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.Interfaces/PatternMatcher.cs#L19) | 变量插值、属性启用序列化、通配符掩码 |
| 选择器编辑器 | [`SelectorWindow.xaml.cs:230`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.Interfaces/Selector/SelectorWindow.xaml.cs#L230)、[`:312`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.Interfaces/Selector/SelectorWindow.xaml.cs#L312)、[`SelectorModel.cs:159`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.Interfaces/Selector/SelectorModel.cs#L159) | 实时树同步/属性开关/高亮 |
| UIA 选择器 | [`WindowsSelectorItem.cs:194`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.Windows/WindowsSelectorItem.cs#L194)、[`:134`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.Windows/WindowsSelectorItem.cs#L134)、[`WindowsSelector.cs:230`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.Windows/WindowsSelector.cs#L230) | 最小唯一属性、SAP 文本通配截断、层级链选择 |
| NM 选择器 | [`NMSelector.cs:28`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/NMSelector.cs#L28)、[`NMSelectorItem.cs:20`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/NMSelectorItem.cs#L20)、[`:134`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/NMSelectorItem.cs#L134)、[`:302`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/NMSelectorItem.cs#L302) | 根项+元素项、锚点相对选择、属性枚举（含 `Id/id` 缺陷） |
| 元素循环/等待 | [`OpenRPA.NM/Activities/GetElement.cs:60`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/Activities/GetElement.cs#L60)、[`:120`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/Activities/GetElement.cs#L120)、[`:176`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/Activities/GetElement.cs#L176) | 超时轮询、已见集合差量、循环体重扫 |
| 元素动作 | [`NMElement.cs:570`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/NMElement.cs#L570)、[`:536`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/NMElement.cs#L536)、[`:894`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/NMElement.cs#L894)、[`:919`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/NMElement.cs#L919) | 虚拟/物理点击、赋值、消失等待、哈希身份 |
| 页面脚本 | [`addon2/content.js:171`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NativeMessagingHost/addon2/content.js#L171)、[`:449`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NativeMessagingHost/addon2/content.js#L449)、[`:774`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NativeMessagingHost/addon2/content.js#L774)、[`:1131`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NativeMessagingHost/addon2/content.js#L1131) | 合成点击、赋值、`zn_id`、合成键入（含 keyCode 缺陷） |
| 扩展后台 | [`addon2/background.js:113`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NativeMessagingHost/addon2/background.js#L113)、[`:155`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NativeMessagingHost/addon2/background.js#L155)、[`:270`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NativeMessagingHost/addon2/background.js#L270) | 消息路由、标签/窗口/下载事件、openurl |
| NM 钩子 | [`NMHook.cs:56`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/NMHook.cs#L56)、[`:120`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/NMHook.cs#L120)、[`:532`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/NMHook.cs#L532)、[`:1058`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/NMHook.cs#L1058) | 命名管道、表格抓取、URL 探测器、等待标签就绪 |
| 录制 | [`MainWindow.xaml.cs:3266`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/MainWindow.xaml.cs#L3266)、[`OpenRPA.NM/Plugin.cs:296`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/Plugin.cs#L296)、[`:325`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/Plugin.cs#L325)、[`:463`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.NM/Plugin.cs#L463)、[`WFDesigner.xaml.cs:764`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/Views/WFDesigner.xaml.cs#L764) | 插件优先级解析、表格启发式、首步 OpenURL、延迟插入 |
| 执行与实例 | [`WorkflowInstance.cs:171`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/WorkflowInstance.cs#L171)、[`:280`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/WorkflowInstance.cs#L280)、[`:799`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/WorkflowInstance.cs#L799)、[`:941`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/WorkflowInstance.cs#L941) | 实例创建/持久化/事件处理/未实现的恢复 |
| 子流程/活动 | [`InvokeOpenRPA.cs:39`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/Activities/InvokeOpenRPA.cs#L39)、[`:186`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/Activities/InvokeOpenRPA.cs#L186)、[`ClickElement.cs:54`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/Activities/ClickElement.cs#L54)、[`TypeText.cs:26`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/Activities/TypeText.cs#L26) | 子流程调用/等待/错误传播、点击修饰键、物理键入 |
| 工作项队列 | [`WorkitemQueue.cs:38`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/WorkitemQueue.cs#L38)、[`:180`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/WorkitemQueue.cs#L180)、[`UpdateWorkitem.cs:37`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.WorkItems/Activities/UpdateWorkitem.cs#L37)、[`ThrowBusinessRuleException.cs:24`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.WorkItems/Activities/ThrowBusinessRuleException.cs#L24) | 队列配置/项字段、状态与业务错误分类 |
| 控制面/离线 | [`RobotInstance.cs:1557`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/RobotInstance.cs#L1557)、[`:1863`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/RobotInstance.cs#L1863)、[`LocallyCached.cs:14`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/LocallyCached.cs#L14) | 远程指令/队列注册/本地缓存同步 |
| 可观测 | [`WorkflowTrackingParticipant.cs:62`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/WorkflowTrackingParticipant.cs#L62)、[`:230`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/WorkflowTrackingParticipant.cs#L230) | 活动 span/计时/追踪上下文 |
| 脚本/图像 | [`InvokeCode.cs:359`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.Script/Activities/InvokeCode.cs#L359)、[`OpenRPA.Image/ocr.cs:38`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.Image/ocr.cs#L38) | 进程内脚本、Tesseract OCR |
| 探测器 | [`KeyboardDetectorPlugin.cs:99`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA.Interfaces/KeyboardDetectorPlugin.cs#L99)、[`Detector.cs:98`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/openrpa/OpenRPA/Detector.cs#L98) | 热键/事件触发与 exchange 注册 |
