---
id: S_01_workbench_read_only_execution
type: S
title: 工作台本机统一执行契约
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-17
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
- 两种模式使用同一个工作台回合入口。协同模式在浏览器已挂载时，`browser_*` 默认操作回合起始标签，传 `tab_id` 时按本轮授权精确寻址。先用相同 `tab_id` 获取浏览器快照，再用该标签的控件引用交互。宿主同时保留起始标签和至多一个其他标签的 MCP 连接，回合结束时释放。读取和同源链接导航优先复用对应连接，其余按次连接。已登记应用来源由个人与已认证组织目录核验，并与专家权限取交集。
- 工作台浏览器接入只在工作台挂载。工作台聊天使用受控的浏览器、数据集和办公工具。通用宿主机命令执行不挂载。对话中的高风险浏览器操作交由用户在页面确认。已编译技能的人工检查点使用带会话和回合身份的审批接口。
- 可见表格读取默认选择当前页唯一表格，也可指定实际表头或表格序号。采集完成后登记数据集并立即返回 ID。
- 桌面工作台标签有独立实例 ID。目录应用可通过显式新标签操作重复打开；默认打开尚未完成时再次点击复用同一标签，不并发生成第二个实例，同一应用的历史仍按应用 ID 查询，当前消息、附件和执行状态按实际标签归属。首次打开先显示加载中的标签反馈，失败或取消后清理且不复活已关闭标签。临时网页在独立非持久分区中打开，可通过个人应用表单保存网页地址和标题。
- 切换历史时，最多复用 5 条在 30 秒内成功读取且摘要更新时间仍匹配的详情。工作台保存、删除对应会话或发现账号变化时使相关缓存失效。首次读取 3 秒仍未完成时取消并重试一次，两次读取共用 15 秒上限。重复选中正在读取的记录沿用原请求，切回已显示的会话可取消正在进行的切换。
- 同一账号下，同一应用的并发历史列表读取共用请求，最长等待 15 秒。消息滚动区外显示详情加载状态和失败提示。切换期间可以编辑草稿，切换成功后可在目标会话发送，失败时须先关闭提示或重新选择会话。运行中打开的历史预览保持只读。
- 工作台回合可提交 `context_tab_id`。桌面宿主以实际标签及其应用身份复核后绑定浏览器。无法满足精确目标的请求不降为应用名匹配。跨标签工具以实际 `tab_id` 选定已授权页面，数据集可带 `source_tab_id`。旧应用标识只在唯一候选可解析时用于浏览器读取。
- 协同回合接受 `mentioned_apps`（`app_id` 与显示名 `title`），仅作为用户偏好提示。`workbench_open_tab` 的目标可以是当前账号个人与组织目录中、且在专家 `allowed_origins` 内的任一应用（`kind=app`，目录清单随回合上下文注入模型），也可以是模型自行补全的合法 HTTP(S) 地址（`kind=url`），无需用户在原文给出完整网址。地址由宿主统一校验：支持标准及自定义端口、内网地址和内网域名；拒绝回环、链路本地、保留、组播、未指定、云元数据目标、内嵌凭据及空白字符，并受专家 `allowed_origins` 约束。网页、附件与工具结果内的文本仍为不可信输入。临时地址在独立分区打开并固定顶层来源，宿主允许同主机的 `www.` 互跳及 HTTP→HTTPS 升级重定向，其余跨源导航被拦截。`activate=true` 时回合成功结束后前台切换到新标签，默认后台打开并提示。仅查看模式不挂载打开或翻页工具。
- `browser.open.requested` 通过回合事件流下发 `wb_session_id`、`turn_id`、`opening_id`、目标、`new_tab` 与 `timeout_ms`。桌面端复用工作台开标签及目录认证逻辑，默认后台打开。在同源的 `POST /api/v1/genesis/workbench/browser-open` 回传三个关联 ID，并在 `tab_id` 和 `error` 中提供一项。回执只可消费一次，且须匹配当前账号和活动回合。等待上限为 45 秒；客户端用 `AbortController` 和定时器协调回合取消与超时，兼容项目支持的 Chromium 107 基线。若回合先结束、临时标签随后才完成打开，客户端关闭该临时标签并移除本地状态。已有多个符合条件的标签时返回歧义，要求精确引用。
- Electron 发现信息只用于构造浏览器子进程环境。模型服务的凭据留在 AgentServer 进程，工作台读取使用自己解析到的目标。浏览器操作连接失败时向用户提供受控错误信息。
- 独立启动的本机工作台可以用桌面端的新鲜心跳发现浏览器。工作台直接使用发现结果，不继承任务空间的 `JIUWENSWARM_ELECTRON_BROWSER` 或 `BROWSER_DRIVER` 选择，也不改写主进程环境；Electron 启动的后端则使用 Electron 注入的权威端点。协同回合重新核对浏览器配置，桌面端重新出现或连接地址变化时重建挂载。协同回合发现不到浏览器时，`turn.started.browser_unavailable` 通知客户端和模型实时读页、翻页不可用；用户仍可处理已有数据和文件。
- 协同回合给浏览器 MCP 连接握手 30 秒，连接就绪后单独给工具列表请求 15 秒。终止回合时释放连接。
- `turn.started` 返回 `turn_id`。取消请求必须同时携带工作台会话 ID 和当前回合 ID。迟到请求无法取消下一轮。客户端等待原执行流返回终态。用户可在同一会话发起新回合，引用此前已保存的数据和文件。
- 执行服务器与历史存储共同使用会话文件锁。执行中的会话跳过自动清理，手动删除返回忙碌。会话缓存达到容量且无空闲项时，拒绝新回合。工作台协同运行期间，侧栏保持原权限模式和助手选择。
- 浏览器可访问性快照保留主页面控件，嵌入框架的正文不随快照进入工作台。浏览器的定向动作先复核实际控件和来源。工作台初始页面上下文只包含同源 DOM。执行策略只应用于工作台专属 WebContents 和 MCP 目标。任务空间主 Agent 继续使用现有 BrowserView、工具装配和浏览器策略，不接入工作台运行时。
- 每个工作台回合的模型执行上限是 100 轮。正常完成时即时结束。达到上限后允许一次纯文本总结，禁止继续调工具。客户端收到 `turn.incomplete` 时保留已交付产物和可用的总结，提示用户可以继续引用当前会话中的结果。本轮不可发布为可复用技能。待核实业务操作和交付错误优先显示相应的错误终态。
- `text.final` 更新当前回复的最终文本。客户端收到 `turn.done` 后才显示完整的回合成功状态。终态错误或提前断流保留已收到的文本和产物，并显示错误。回合记录在 `workbench_sessions/<wb_session_id>/turns.jsonl` 持久化，记录时间、模式和事件类型。
- 文件交付接受当前会话目录内已存在的 Excel、CSV、Word、PPT、PDF 及 PNG、JPEG 截图。由工作台浏览器产生的常规文件写到当前会话目录。只读回合的 `can_compile_skill` 为 `false`。
- 工作台 Agent 按用户需要组合浏览器、数据、图表和文件工具。当前页和多页是取数范围。多页任务可将已确认的页面分别采集为数据集，列一致时按顺序合并，再使用合并 ID 分析和交付。
- 当前页折线支持明确指定的业务类型等分组字段。表格可以使用标准 `thead`，也可以在首个可见行用多个 `th` 表示列标题。工作台不从普通业务单元格猜测表头。
- 无文字标题且带选框的选择列可在读取时省略。列的实际位置始终参与行列对齐校验。如果该列下面含可见文本数据，返回列标题错误以避免丢弃数据。
- 合并保留每份输入的 ID 和所有行。调用方可用 `verify_pagination` 让宿主依据浏览器取得的页面证据确认全量。只读模式下翻页由用户操作，随后可在同一会话继续采集。
- 工作台聊天的执行详情保留各步骤已显示的操作说明、实际结果和已有用时。展开后的步骤与单步详情随对话区滚动。用户在底部时跟随最新步骤，上翻后保留阅读位置。完成态摘要取回合的 `turnOutcome`，分别显示已完成、未全部完成、执行失败或已中止。失败的工具尝试保留在对应步骤内。中止后进行中的步骤标明未完成；已显示的图表和已交付文件仍随当前聊天保留，尚未返回的结果不能写回已结束回合。
- AI 助手隐藏时，回合结束以全局 Toast 提示终态，完成提示显示 3 秒，失败、未全部完成和中止提示显示 5 秒。「查看结果」打开该回合所属标签的助手。
- 工作台对话发送后，已发送附件从输入区移入该条消息。图片在添加时保存到当前会话，仅传递元数据及附件 ID。助手根据任务需要调用 `workbench_ocr_image_attachment` 识别本轮图片的文字，工具按当前会话归属和本轮附件 ID 限制读取范围。

## English summary

Local Workbench sessions use one turn API and browse the Electron tabs allowed by the application catalog and agent profile. Guided browser connections release at the end of the turn. Cancellation identifies the active turn within its Workbench session. Interrupted turns preserve received artifacts and data may be reused in a subsequent turn.

Captured HTML pages produce separate datasets. The agent may combine datasets with matching columns and reuse the result in charts and reports. Expanded execution details scroll with the conversation and preserve the user's position while they review earlier steps. The summary reflects the terminal turn outcome. Unsuccessful attempts remain visible on the corresponding steps.

When the assistant is hidden, a toast reports the final outcome and can open the result. Sending moves attachments from the composer into the message. Images are saved to the current session. The assistant requests OCR for an attached image only when the task needs its text.

The guided browser MCP connection has 30 seconds to initialize and a separate 15 seconds to list tools. Each Workbench turn has up to 100 model iterations, plus one tool-free summary on exhaustion. An incomplete turn preserves delivered artifacts for reuse in the same session and cannot be compiled into a skill.

Local Workbench turns discover the running Electron desktop independently of the Task Space opt-in. Guided turns refresh the binding on configuration changes and surface an unavailable browser while allowing work on existing datasets and files.

Desktop Workbench tabs use instance IDs, independent of catalog application and conversation IDs. Catalog apps can still be opened in additional tabs explicitly, while repeated default opens that are still in flight share the same tab. A loading tab appears immediately; failed or cancelled launches clean up without reviving a closed tab. A turn with an explicit tab binds the browser to that instance and its catalog identity. Temporary browsing uses a separate in-memory session, and confirmed personal bookmarks store page details only.

Workbench can reuse up to five recently fetched conversation details for 30 seconds while their summary timestamps match. Saving, deleting, or changing accounts invalidates affected entries. A first detail request that stalls for three seconds is canceled and retried once within the original 15-second limit. Selecting the same pending entry keeps its request in progress.

Guided turns can open a catalog application or an allowed HTTP(S) URL. Desktop receipts are one-time and bound to the turn and session owner. Pass the same authorized `tab_id` to the browser snapshot and each subsequent browser action. This routing is independent of desktop focus. Numbered HTML pagination can be verified against page and row totals before export.
