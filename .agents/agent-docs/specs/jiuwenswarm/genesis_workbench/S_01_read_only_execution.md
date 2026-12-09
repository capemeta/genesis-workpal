---
id: S_01_workbench_read_only_execution
type: S
title: 工作台本机统一执行契约
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-09
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/channels/desktop/electron, jiuwenswarm/channels/web]
files:
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/tab_opening.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/channels/desktop/electron/workbench_views.cjs
  - jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/useWorkbenchStore.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/pageTrend.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchAiDrawer.tsx
---

# 工作台本机统一执行契约

- 高级执行接口面向本机个人版。Web 代理使用现有桌面访问校验，AgentServer 路由检查版型和本地连接。工作台回合由工作台的独立桥接层执行。
- Windows 本地开发的后端启动脚本启用仅绑定环回地址的工作台 HTTP 入口。完整 Agent HTTP 接口仍由原配置决定。Vite 开发代理将 `/api/genesis/workbench/runtime/*` 转发至该 HTTP 入口并逐块传输事件。开发代理和运行时校验本机来源，运行时错配不会被当作成功回合。
- `read_only` 的实时浏览器工具通过 Electron 目标解析器取得工作台页签，每次读取结束释放连接。录制、MCP 目标获取及工作台自动化使用宿主的同一套租约冲突规则。只读 MCP 支持快照与固定的可见表格提取，执行前核对页签来源。多页签采集的目标与数据契约见 [S_03](S_03_cross_system_reconciliation.md)。
- 两种模式使用同一个工作台回合入口。协同模式当前应用的浏览器工具共享 MCP 连接，在回合结束时释放。指定其他标签的读取和同源链接导航使用该标签的短连接，操作结束释放。已登记应用来源由个人与已认证组织目录核验，并与专家权限取交集。
- 工作台浏览器接入只在工作台挂载。工作台聊天使用受控的浏览器、数据集和办公工具。通用宿主机命令执行不挂载。对话中的高风险浏览器操作交由用户在页面确认。已编译技能的人工检查点使用带会话和回合身份的审批接口。
- 可见表格读取默认选择当前页唯一表格，也可指定实际表头或表格序号。采集完成后登记数据集并立即返回 ID。
- 桌面工作台标签有独立实例 ID。目录应用可重复打开，同一应用的历史仍按应用 ID 查询，当前消息、附件和执行状态按实际标签归属。临时网页在独立非持久分区中打开，可通过个人应用表单保存网页地址和标题。
- 工作台回合可提交 `context_tab_id`。桌面宿主以实际标签及其应用身份复核后绑定浏览器。无法满足精确目标的请求不降为应用名匹配。跨标签工具以实际 `tab_id` 选定已授权页面，数据集可带 `source_tab_id`。旧应用标识只在唯一候选可解析时用于浏览器读取。
- 协同回合接受 `mentioned_apps`，每项包含用户选择的 `app_id` 和显示名 `title`。`workbench_open_tab` 的目标须为本轮选择的目录项，或本轮用户消息中明确出现的完整 HTTP(S) 地址。显式地址支持标准及自定义端口、内网地址和内网域名；拒绝回环、链路本地、保留、组播、未指定及云元数据目标，避免本机服务与云环境元数据被误当作业务页面。临时地址在独立分区打开并固定顶层来源。仅查看模式不挂载打开或翻页工具。
- `browser.open.requested` 通过回合事件流下发 `wb_session_id`、`turn_id`、`opening_id`、目标、`new_tab` 与 `timeout_ms`。桌面端复用工作台开标签及目录认证逻辑，默认后台打开。在同源的 `POST /api/v1/genesis/workbench/browser-open` 回传三个关联 ID，并在 `tab_id` 和 `error` 中提供一项。回执只可消费一次，且须匹配当前账号和活动回合。等待上限为 45 秒；客户端用 `AbortController` 和定时器协调回合取消与超时，兼容项目支持的 Chromium 107 基线。若回合先结束、临时标签随后才完成打开，客户端关闭该临时标签并移除本地状态。已有多个符合条件的标签时返回歧义，要求精确引用。
- Electron 发现信息只用于构造浏览器子进程环境。模型服务的凭据留在 AgentServer 进程，工作台读取使用自己解析到的目标。浏览器操作连接失败时向用户提供受控错误信息。
- 独立启动的本机工作台可以用桌面端的新鲜心跳发现浏览器。工作台直接使用发现结果，不继承任务空间的 `JIUWENSWARM_ELECTRON_BROWSER` 或 `BROWSER_DRIVER` 选择，也不改写主进程环境；Electron 启动的后端则使用 Electron 注入的权威端点。协同回合重新核对浏览器配置，桌面端重新出现或连接地址变化时重建挂载。协同回合发现不到浏览器时，`turn.started.browser_unavailable` 通知客户端和模型实时读页、翻页不可用；用户仍可处理已有数据和文件。
- 协同回合给浏览器 MCP 连接握手 30 秒，连接就绪后单独给工具列表请求 15 秒。终止回合时释放连接。
- `turn.started` 返回 `turn_id`。取消请求必须同时携带工作台会话 ID 和当前回合 ID。迟到请求无法取消下一轮。客户端等待原执行流返回终态。用户可在同一会话发起新回合，引用此前已保存的数据和文件。
- 执行服务器与历史存储共同使用会话文件锁。执行中的会话跳过自动清理，手动删除返回忙碌。会话缓存达到容量且无空闲项时，拒绝新回合。工作台协同运行期间，侧栏保持原权限模式和助手选择。
- 浏览器可访问性快照保留主页面控件，嵌入框架的正文不随快照进入工作台。浏览器的定向动作先复核实际控件和来源。工作台初始页面上下文只包含同源 DOM。执行策略只应用于工作台专属 WebContents 和 MCP 目标。任务空间主 Agent 继续使用现有 BrowserView、工具装配和浏览器策略，不接入工作台运行时。
- 每个工作台回合的模型执行上限是 50 轮。正常完成时即时结束。达到上限后允许一次纯文本总结，禁止继续调工具。客户端收到 `turn.incomplete` 时保留已交付产物和可用的总结，提示用户可以继续引用当前会话中的结果。本轮不可发布为可复用技能。待核实业务操作和交付错误优先显示相应的错误终态。
- `text.final` 更新当前回复的最终文本。客户端收到 `turn.done` 后才显示完整的回合成功状态。终态错误或提前断流保留已收到的文本和产物，并显示错误。回合记录在 `workbench_sessions/<wb_session_id>/turns.jsonl` 持久化，记录时间、模式和事件类型。
- 文件交付接受当前会话目录内已存在的 Excel、CSV、Word、PPT、PDF 及 PNG、JPEG 截图。由工作台浏览器产生的常规文件写到当前会话目录。只读回合的 `can_compile_skill` 为 `false`。
- 工作台 Agent 按用户需要组合浏览器、数据、图表和文件工具。当前页和多页是取数范围。多页任务可将已确认的页面分别采集为数据集，列一致时按顺序合并，再使用合并 ID 分析和交付。
- 当前页折线支持明确指定的业务类型等分组字段。表格可以使用标准 `thead`，也可以在首个可见行用多个 `th` 表示列标题。工作台不从普通业务单元格猜测表头。
- 无文字标题且带选框的选择列可在读取时省略。列的实际位置始终参与行列对齐校验。如果该列下面含可见文本数据，返回列标题错误以避免丢弃数据。
- 合并保留每份输入的 ID 和所有行。调用方可用 `verify_pagination` 让宿主依据浏览器取得的页面证据确认全量。只读模式下翻页由用户操作，随后可在同一会话继续采集。
- 工作台聊天的执行详情保留各步骤已显示的操作说明、实际结果和已有用时。中止后进行中的步骤标明未完成；已显示的图表和已交付文件仍随当前聊天保留，尚未返回的结果不能写回已结束回合。

## English summary

Local Workbench sessions use one turn API and browse the Electron tabs allowed by the application catalog and agent profile. Guided browser connections release at the end of the turn. Cancellation identifies the active turn within its Workbench session. Interrupted turns preserve received artifacts and data may be reused in a subsequent turn.

Captured HTML pages produce separate datasets. The agent may combine datasets with matching columns and reuse the result in charts and reports. Execution details keep recorded actions and their outcomes after completion or cancellation.

The guided browser MCP connection has 30 seconds to initialize and a separate 15 seconds to list tools. Each Workbench turn has up to 50 model iterations, plus one tool-free summary on exhaustion. An incomplete turn preserves delivered artifacts for reuse in the same session and cannot be compiled into a skill.

Local Workbench turns discover the running Electron desktop independently of the Task Space opt-in. Guided turns refresh the binding on configuration changes and surface an unavailable browser while allowing work on existing datasets and files.

Desktop Workbench tabs use instance IDs, independent of catalog application and conversation IDs. A turn with an explicit tab binds the browser to that instance and its catalog identity. Temporary browsing uses a separate in-memory session, and confirmed personal bookmarks store page details only.

Guided turns can open a selected catalog application or a literal URL from the current user message. Desktop receipts are one-time and bound to the turn and session owner. Cross-tab browsing uses explicit tab IDs. Numbered HTML pagination can be verified against page and row totals before export.
