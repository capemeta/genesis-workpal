---
id: S_01_workbench_read_only_execution
type: S
title: 工作台本机统一执行契约
author: caoshouling
author_email: 1046757614@qq.com
updated: 2027-01-02
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/channels/desktop/electron, jiuwenswarm/channels/web]
files:
  - jiuwenswarm/genesis_workbench/task_lifecycle.py
  - jiuwenswarm/genesis_workbench/agents.py
  - jiuwenswarm/genesis_workbench/automation_skill_storage.py
  - jiuwenswarm/genesis_workbench/task_drafts.py
  - jiuwenswarm/genesis_workbench/history_store.py
  - jiuwenswarm/genesis_workbench/reload_operations.py
  - jiuwenswarm/genesis_workbench/session_storage.py
  - jiuwenswarm/genesis_workbench/storage_manager.py
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/StorageManager.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/verification.ts
  - jiuwenswarm/genesis_workbench/read_sources.py
  - jiuwenswarm/genesis_workbench/execution_contract.py
  - jiuwenswarm/genesis_workbench/runtime_execution.py
  - jiuwenswarm/genesis_workbench/verification.py
  - jiuwenswarm/genesis_workbench/task_planning.py
  - jiuwenswarm/genesis_workbench/task_execution.py
  - jiuwenswarm/genesis_workbench/repair_advice.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/authentication_handoff.py
  - jiuwenswarm/channels/desktop/electron/workbench_handoff.cjs
  - jiuwenswarm/genesis_workbench/live_source_hydration.py
  - jiuwenswarm/genesis_workbench/page_observation.py
  - jiuwenswarm/genesis_workbench/source_binding.py
  - jiuwenswarm/genesis_workbench/observed_recipes.py
  - jiuwenswarm/genesis_workbench/browser_pool.py
  - jiuwenswarm/genesis_workbench/multi_source.py
  - jiuwenswarm/genesis_workbench/delegation_bridge.py
  - jiuwenswarm/genesis_workbench/navigation/adapter.py
  - jiuwenswarm/genesis_workbench/navigation/engine.py
  - jiuwenswarm/genesis_workbench/navigation/primitives.py
  - jiuwenswarm/channels/desktop/electron/workbench_observation.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_source.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_observed_post.cjs
  - jiuwenswarm/genesis_workbench/tab_opening.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/channels/desktop/electron/workbench_views.cjs
  - jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/useWorkbenchStore.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/pageTrend.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchAiDrawer.tsx
---

# 工作台本机统一执行契约

## P5.2 草稿试跑

- [个人任务草稿](S_04_report_handoff_and_skills.md)通过现有 `POST /api/v1/genesis/workbench/turn` 提交 `draft_trial = {draft_id, flow_ref, values, activation_id?, entry_id?}`。本轮只定位来源、检查依赖、组装完整任务意图与读取契约。试跑不调用规划模型。不能同时传入旧计划、其他技能、附件或新增要求。
- 浏览器 API 的准备终态为 `turn.incomplete / workbenchPlan.reviewDraft`，已登记的快照 MCP 为 `turn.incomplete / workbenchPlan.reviewSnapshot`。前端检查草稿标识、输入值、原文、意图摘要、来源与交付范围。准备阶段收到完成事件、缺少匹配计划或不一致时停止确认。返回草稿可重新填写条件。
- 确认另起请求，复核绑定、完整契约、十分钟内有效的一次性令牌、草稿内容与当前依赖。浏览器按已授权标签中的当前 GET 重新确认，MCP 重新核对服务和工具。沿用实时运行记录、证据、回执和文件核验。访问变化、定位歧义、空集无有效计算证据或中断均不能凭旧结果完成任务。
- 仅实时已核验回合提供保存材料。`taskPlan`、`verificationCandidate` 和 `verifiedInput` 从前端历史消息和服务端历史读写剥离，历史回看无需也无法复用旧授权。

Draft trials prepare a new review through the existing turn endpoint. A review is pending until the user confirms the current sources, parameters and outputs. The host rechecks live permissions and evidence. History cannot replay a confirmation or certify an earlier result.

## 运行与授权

- 工作台在终态写入会话记录后发出最终核验状态。响应提前结束或返回错误时，接收端清除尚未确认的正文。独立提交的文件仍按各自交付凭据核验。请求响应丢失时，使用原请求 ID 查找接收记录，避免再次派发。

- 高级执行接口面向本机个人版。Web 代理使用现有桌面访问校验，AgentServer 路由检查版型和本地连接。工作台回合由工作台的独立桥接层执行。
- Windows 本地开发的后端启动脚本启用仅绑定环回地址的工作台 HTTP 入口。完整 Agent HTTP 接口仍由原配置决定。Vite 开发代理将 `/api/genesis/workbench/runtime/*` 转发至该 HTTP 入口并逐块传输事件。开发代理和运行时校验本机来源，运行时错配不会被当作成功回合。
- `read_only` 的实时浏览器工具通过 Electron 目标解析器取得工作台页签，每次读取结束释放连接。录制、MCP 目标获取及工作台自动化使用宿主的同一套租约冲突规则。只读 MCP 支持快照与固定的可见表格提取，执行前核对页签来源。多页签采集的目标与数据契约见 [S_03](S_03_cross_system_reconciliation.md)。
- 两种模式使用同一个工作台回合入口。协同模式在浏览器已挂载时，`browser_*` 默认操作回合起始标签，传 `tab_id` 时按本轮授权精确寻址。先用相同 `tab_id` 获取浏览器快照，再用该标签的控件引用交互。宿主同时保留起始标签和至多一个其他标签的 MCP 连接，回合结束时释放。读取和同源链接导航优先复用对应连接，其余按次连接。已登记应用来源由个人与已认证组织目录核验，并与专家权限取交集。
- 工作台浏览器接入只在工作台挂载。工作台聊天使用受控的浏览器、数据集和办公工具。通用宿主机命令执行不挂载。对话中的高风险浏览器操作交由用户在页面确认。已编译技能的人工检查点使用带会话和回合身份的审批接口。
- 可见表格读取默认选择当前页唯一表格，也可指定实际表头或表格序号。采集完成后登记数据集并立即返回 ID。
- 桌面工作台标签有独立实例 ID。目录应用可通过显式新标签操作重复打开；默认打开尚未完成时再次点击复用同一标签，不并发生成第二个实例，同一应用的历史仍按应用 ID 查询，当前消息、附件和执行状态按实际标签归属。首次打开先显示加载中的标签反馈，失败或取消后清理且不复活已关闭标签。临时网页在独立非持久分区中打开，可通过个人应用表单保存网页地址和标题。
- 切换历史时，最多复用 5 条在 30 秒内成功读取且摘要更新时间仍匹配的详情。工作台保存、删除对应会话或发现账号变化时使相关缓存失效。首次读取 3 秒仍未完成时取消并重试一次，两次读取共用 15 秒上限。重复选中正在读取的记录沿用原请求，切回已显示的会话可取消正在进行的切换。
- 同一账号下，同一应用的并发历史列表读取共用请求，最长等待 15 秒。消息滚动区外显示详情加载状态和失败提示。切换期间可以编辑草稿，历史始终只读。退出预览后才可在当前会话发送，失败时须先关闭提示或重新选择会话。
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
- `text.final` 提供待确认的普通回复。终态错误或提前断流时丢弃未确认正文，已提交的产物单独核验。回合记录在 `workbench_sessions/<wb_session_id>/turns.jsonl` 持久化，记录时间、模式和事件类型。
- 文件交付接受当前会话目录内已存在的 Excel、CSV、Word、PPT、PDF 及 PNG、JPEG 截图。由工作台浏览器产生的常规文件写到当前会话目录。只读回合的 `can_compile_skill` 为 `false`。
- 工作台 Agent 按用户需要组合浏览器、数据、图表和文件工具。当前页和多页是取数范围。多页任务可将已确认的页面分别采集为数据集，列一致时按顺序合并，再使用合并 ID 分析和交付。
- 当前页折线支持明确指定的业务类型等分组字段。表格可以使用标准 `thead`，也可以在首个可见行用多个 `th` 表示列标题。工作台不从普通业务单元格猜测表头。
- 无文字标题且带选框的选择列可在读取时省略。列的实际位置始终参与行列对齐校验。如果该列下面含可见文本数据，返回列标题错误以避免丢弃数据。
- 合并保留每份输入的 ID 和所有行。调用方可用 `verify_pagination` 让宿主依据浏览器取得的页面证据确认全量。只读模式下翻页由用户操作，随后可在同一会话继续采集。
- 工作台聊天的执行详情保留各步骤已显示的操作说明、实际结果和已有用时。展开后的步骤与单步详情随对话区滚动。用户在底部时跟随最新步骤，上翻后保留阅读位置。完成态摘要取回合的 `turnOutcome`，分别显示已回答、已取数、已完成、未全部完成、执行失败或已中止。失败的工具尝试保留在对应步骤内。中止后进行中的步骤标明未完成；已显示的图表和已交付文件仍随当前聊天保留，尚未返回的结果不能写回已结束回合。
- AI 助手隐藏时，回合结束以全局 Toast 提示终态，完成提示显示 3 秒，失败、未全部完成和中止提示显示 5 秒。「查看结果」打开该回合所属标签的助手。
- 工作台对话发送后，已发送附件从输入区移入该条消息。图片在添加时保存到当前会话，仅传递元数据及附件 ID。助手根据任务需要调用 `workbench_ocr_image_attachment` 识别本轮图片的文字，工具按当前会话归属和本轮附件 ID 限制读取范围。

- 单页读取可指定 `expected_url` 核对实际标签或同源帧的完整地址，并用 `expected_row` 核对指定列中唯一的可见值。导航需要实际到达预期地址。同源登录重定向也会使核对失败。
- 应用助理回放绑定当前标签、应用和模式。同一回合中相同技能和参数复用受保护执行记录。必需的页面检查未通过时回合标为未完成。终态带 `discard_summary` 时，前端清除模型摘要，展示结构化结果与终态原因。

### 当前页刷新回执 / Current-page reload receipts

目前没有生产视图提供可丢弃并重载的资格。普通浏览器连接、导航权限、独占租约、工具声明及页面自报均不授予重载能力。准备、执行与关闭（`workbench_prepare_reload`、`workbench_reload_current_page`、`workbench_close_reload`）均不向模型发布。通用浏览器连接池、工作台读取入口和桌面包装器在派发前拒绝这些调用，返回 `READ_ONLY_POLICY_BLOCKED`。历史菜单守卫与显式导航的权限规则继续独立生效。

导航后恢复、页面接口重绑定和已存配方只使用当前目标的有效证据。允许读取可用的表格和现有宿主接口。引用标签不能使目标就绪。页面自报接口不能授权分页重放。已存配方及 AI 调用配方均需实时来源获准且路由明确不匹配，才可按原权限发起菜单导航。仅缺数据不会再次点击菜单。

需要人工刷新时通过 `turn.incomplete`、`workbenchPlan.manualRefreshRequired` 和 `discard_summary=true` 指导用户先保存再自行决定刷新。未派发不生成待核实操作，也不提供自动重发入口。AI 工具缺少匹配接口时保留 `RECIPE_API_NOT_READY`。页面已变、权限缺失和未核验结果继续分别处理。

每次正式执行重建本回合的恢复预算，三入口及内嵌自动化共享剩余额度。仅当服务端独立绑定单页任务并验证目标仍冷、权限和容量有效，才在浏览器锁内扣除一次 `readonly_retry`。同一回合同一标签最多一次准备，拒绝也不退款。试跑、分页、观察序列和旧文本回调均不能授权。安全撤销只禁用原视图。拦截、未明或完成停止本轮后续浏览器恢复。

业务等待包含锁排队并预留关闭时间。结果只含状态、原因、可选操作号及是否可继续普通读取。无可跨调用复用的序号或数据。可能派发后禁止旧页续读，仅原发起者在证实释放、结算并重验后可于锁外消费一次。未核实返回 `turn.incomplete`、`WORKBENCH_PAGE_READ_UNVERIFIED`、`discard_summary=true` 和 `recoverable=false`。在途取消保留取消终态，存在待核实时仅经重新授权返回原操作定位。

Each active turn has its own recovery budget shared with embedded automation. Only a server-bound current list can reserve a retry, once per exact tab even if preparation fails. Waiting for the browser lock consumes the same deadline. A safely revoked view cannot be reused. An unresolved outcome blocks further recovery and retry. Only the original requester may consume the staged data once, outside the browser lock, after release, durable settlement and renewed authorization.

Production views cannot authorize automatic reloads. The model cannot discover prepare, execute or close controls. Generic Workbench browser paths and the desktop wrapper reject them before dispatch. Existing tables and eligible host captures remain readable. Missing data cannot trigger menu reactivation or paginated replay of page-reported responses. When manual intervention is needed, save edits before refreshing and request the data again. An unverified operation stops delivery and suppresses its summary.

### 隔离工作空间未决保护 / Isolated workspace recovery

仅显式初始化的单机测试空间启用。`.reload-managed` 固定受信业务域表摘要，`.reload-pending.json` 定位原 `turn_requests` 记录。每次准备必须先登记定位再合入 `reload_operations`，两处成功读回才可发送。每请求最多 16 个操作，同标签限一次，定位上限为 256 项及 256 KiB。回填运行编号保留操作字段。会话删除持会话、桌面及资产锁，未决或无法核对时拒绝删除。缺失定位、映射变化或恢复冲突时拒绝自动执行，不重建发送权。

同主体和受信业务域跨会话阻断。请求指纹冲突优先，未决返回 `turn.incomplete` 并丢弃摘要。经重新授权可附 `pending_reload` 三个标识。只有显式装配核验服务才注册 `GET /reload-operations/status` 和 `POST /reload-operations/review`。核实要求原授权、同源确认、独立停止证明和 `pending` 状态，核实重放幂等。`reviewed` 不产生成功数据或补发。既有生产空间保持未启用。

Only explicitly initialized test workspaces use durable admission. A pending operation blocks automation for the same owner and trusted business domain across sessions. Recovery never resends an operation. An authorized review requires independent stop evidence and explicit confirmation. It records only that the user checked the outcome. Production has no review endpoint or reload dispatcher.

### 合成应用当前列表 / Synthetic current list

只在测试中装配专用 Electron 视图和 stdio 客户端。仅采信新文档、原标签和匹配范围下的单页响应。受保护期间暂存，确认关闭与释放、原请求持久化完成及权限仍有效后才交付。已核验空列表不再刷新。已拦截、刷新后无来源、交付失败与未核实均不生成成功摘要。未决时禁止重试，取消仍记为取消，操作标识仅重新授权后返回。录制与人工编排不接受私有刷新工具。

The synthetic desktop test accepts a single observed page after a verified release, durable completion and renewed authorization. An empty list is valid. Missing data, a blocked request, failed delivery and an unknown outcome are distinct. Cancellation preserves pending protection. Recording and authored workflows cannot invoke private reload controls.

### 目标页观测 / Target page discovery

受限工作台在实际槽上协商画像与列表的私有 v1 可选参数。导航前同步取绑定、下一响应序号与下一请求发起序号。主槽、次槽和临时页均按完整标签加锁成对读取。画像票据仅限同一绑定、主帧、文档、路由、修订与双下界，12 秒内一次核销。普通 MCP、模型工具及人工流程不得传入私有参数。旧调用沿用展示接口，失配或失败不降级取证。

本页业务就绪按原生环最多 30 条元数据判断。独立的已证实列表可以成立，明确零行还须总数为零且没有冲突。证据丢失、请求在途或正文截断且无独立正例时结论未知。网页线索、最多 20 条的展示目录、试跑投影和引用标签均不能证明本页就绪。观测不授予重载、分页、重绑定、写操作或已应用筛选的证明。回合临时编号不进入计划、历史、录制和人工编排。

Restricted WorkPal connections negotiate v1 on the actual client. One locked profile/list pair must agree on the page binding, frame, document, route, revision and both inclusive request and response bounds. A ticket is consumed once within 12 seconds. Only native metadata from the target can establish readiness. Missing evidence remains unknown unless an independent positive result exists. Discovery grants no execution or reload authority. Private identifiers stay out of plans, history and recordings.

完整索引与展示裁剪分开判断。仅在画像和列表两张工具卡均支持时，全量配方可传入不含查询参数的精确 `preferred_get_path`。同一票据两次必须相同。无缺口且无在途时，唯一当前 GET 可前移到 20 个展示名额内，候选顺序与执行校验不变。已核对的就绪画像固定等待中的页面与查询，即使首次列表失败也不能改用另一页面。失败后清除可执行索引。首次流式读取前核对当前槽的请求、校验、续读和释放参数。

The native index and the display limit are independent. A full-scope recipe may request the same exact GET path without a query on both cards if both advertise the hint. Only a complete, settled index can promote a unique current GET. Selection and execution checks still apply. A validated profile pins the route, document and query through a failed listing. A failed pair clears executable evidence. Streaming checks the actual slot's read, verification, continuation and release parameters before the first request.

### 执行来源 / Capture source

原生 API 读取与宽表字段扩展使用本轮目标页索引，复核主体、授权、连接、文档、主帧、路由、端点、字段路径及最新发起。不同标签即使请求号相同也不能混用。失效后停止，不能到网页缓存找同号响应。选中的网页分页线索只有在原合同明确筛选、页面和字段、完整索引唯一匹配同源 GET，并通过宿主复验后才可替换。试跑、旧行重采和 POST 序列不自动换源。多个标签分别验证，全部通过后一起更新选择。

普通回合和受保护回合均在派发、返回、数据集发布与交付时检查当前权限。失效后不发成功摘要。已提交的数据集按原保留规则处理。录制、人工流程和恢复不能继承连接身份、分页令牌或本轮执行资格。

Native reads and schema expansion are scoped to the selected tab, current turn, connection, document, route, endpoint, field path and request start. Never substitute page data for an expired native record. A replacement requires a unique GET match with explicit filters and a host check. Trials, retries and POST sequences cannot switch sources. All selected tabs must pass before replacements take effect. Check authority again at publication and delivery. Recordings cannot inherit a live binding.

### 采集任务与交付证据 / Collection tasks and delivery evidence

宿主为每个必需读取分配回合内位置，区分未开始、执行中、已结算和未解决的失败。位置随回合结束失效。相同标签、接口、参数或名称不能证明是同一任务。多源输入按计划顺序、别名、解析后的应用、标签和实际数据集绑定，独立读取或额外导入不能顶替缺项。未轮到的步骤不妨碍下一次读取。计算、生成交付物和最终成功均受必需项状态约束。委派、历史复用与预填沿用原有权限和证据要求。

仅 [S_02](S_02_session_datasets.md) 规定的合格后继能解除原任务的采集中断。原数据集、原始错误和事件记录保留。采集工具返回的中断仅在能精确关联到对应调用时由采集任务统一判定。无法关联、同名的独立工具失败、策略拒绝、未决写入和计算冲突仍分别阻断。回合交付前封存采集状态，按当前来源验证依赖、回执、配方候选和两次活来源检查。任何仍依赖已退出输入的结果、环或缺项阻止交付。旧回合的迟到结果不能解除新回合的失败。

DOM 续采单独占用新回合中的一个读取位置。用户选择原数据集，服务端重建计划，只有本次受理的调用可以携带断点。恢复与菜单选择、流程票据、写入核验、配方、审批和执行确认互斥，不能继承关闭弹窗的同意。第三方身份已过期且无法证明连续性时停止。成功仅开放本表获准的分析与交付，不继续先前的多源流程或写入。录制与人工编排不能保存或注入 `resume_state`。

The host assigns each required read a turn-local position. Multi-source reads must match the ordered plan and the resolved app and tab. Extra datasets cannot replace a missing input. Only a validated successor can resolve its own interrupted task. The original dataset and diagnostics remain available. Unlinked errors, stale dependencies, cycles, missing inputs and unresolved effects prevent delivery. Receipts and both live source checks use the same selected dataset IDs.

A DOM continuation occupies one read in a new turn. The host reconstructs the original plan, validates the current tab and permissions, and owns the checkpoint. It cannot inherit dialog consent, carry a workflow ticket or resume a write. An expired third-party identity with no continuity proof blocks continuation. Recordings and manually authored flows cannot supply `resume_state`.

## P4 本地核验边界

- 工作台 HTTP 回合的 `verification.version=2` 区分 `reply`（模型回答）、`observed`（已取得数据）、`verified`（确认清单已核验）与 `incomplete`（缺证）。`turn.done` 只标志传输完成。客户端仅在本次提交清单并收到相符的核验终态时标记已完成。普通问答单列未经核验提示，数据回合正文来自宿主事实。无终态、丢失核验字段、错误和中断清除未确认正文与过程中的模型备注。
- 可复用的候选清单只出现在当前最新的观察结果。用户查看范围并确认后发起独立的新回合，重新采集，不能把旧回合追认为成功。新问题不继承清单。复核回合重建受限工具集，不提供点击、填写、任意外部 MCP 或技能回放。仍按现有仅查看与协同模式控制翻页。
- 回合开始和结束的标识必须一致。终态绑定会话、本次请求、确认清单、来源、业务键、可展示筛选值、输入摘要、指标定义、文件摘要和内嵌图表。客户端以 UTF-8 紧凑 JSON 对象键按 Unicode 码点排序后计算 SHA-256，分别核对清单和终态，再检查实际收到的文件与图表。摘要用于检测错配和变化，不能代替授权或签名。旧版或缺证回包一律降级。受管回合的模型增量及推理片段不作为进度或结论。咨询正文默认折叠，历史不恢复核验状态。
- 仅允许展示可安全传输的查询条件。含受限值或无法还原摘要时不提供确认入口。范围限定当前账号可访问的查询结果，不推断全部组织。重采、重导和差异核对采用用户确认的草稿。权限问题返回业务页，磁盘不足、执行繁忙及结果未知不提供自动重放。
- 清单随请求指纹固定。请求重试返回原受理凭据。操作待核实项按步骤、工具和标签区分，另一条读取不能证明写入生效。未知外部结果需要人工核实。解除本机跟踪只清理本机恢复入口，不会停止、重试或回滚原任务。

- 读取已缓存响应与主动翻页分开授权。自动接口分页同时要求 read_api_data 和 fetch_paginated。普通查询双遍读取相符只显示观察结果。存在撤权、范围变化或证据不足时，不显示已核验终态。应用助理按原因提供起草重采或导出核对，用户自行确认后发送，禁止自动重放 POST。历史结果不自动使用当前标签重新执行。

## P4-AP 至 P4-AW · 原始要求与执行计划

### 理解和路由

受管 HTTP 回合在工作台本地调用当前模型。第一次无工具调用产出 TaskIntent，第二次无工具调用在相同原文和可用上下文上独立复核。直接澄清、协议错误可提前结束。复核使用同一配置的模型，不能视作独立业务证据。上下文仅协助解析指代，不能扩大权限。历史最多取最近六条消息中的用户要求，每条最多 1200 字。模型没有获得任意接口、数据集写入或用户确认权限。

- 原话按连续子串映射到目标、排除项和上下文。未覆盖文字、杜撰片段、重复指标、无效操作数和互斥请求都不能进入受管数据执行。标点分隔不构成任务分类规则。原文覆盖仅证明片段可追溯，不能证明模型理解了每个隐含条件。
- answer 是无工具的建议。正文默认折叠。general 仅限指定的观察、附件和知识库工具。navigation 限观察和导航工具。action 和 skill 仅可派发当前授权与路由共同允许的具名工具，mcp 路由无任意工具调用权限。这些路径均不能取得数据核验成功。实际操作仍看运行或业务侧回执。缺少执行证据时不展示模型的完成声明。
- data 接受单来源明细或指标、双来源指定键的逐值核对。指标使用现有 count、sum、avg、min、max、ratio 计算契约。交付能力沿用宿主工具范围。无法表达的组合、意图不清或缺来源时先请求澄清。数据任务不会执行模型提供的任意脚本、SQL、外部 URL 或记录内容。

### 数据与确认

1. 宿主按当前会话、标签、可读应用、模式和已授权能力绑定来源。接口 ID 必须来自对应标签的捕获目录。DOM 表格需要表头。分页在宿主程序内执行。满足大批量条件时走既有受限流式采集。纯跨页计数使用 DOM count 模式，不保留逐行明细。
2. 宿主按已审阅的目标执行确定性计算、对账、图表和文件工具，并核对目标和证据的一一对应。未满足目标返回 goal:N（从 1 开始）。提前终止可能只返回来源、计算或权限原因。单次观察不能取得核验成功。只有全部目标和来源证明满足要求才会给出可复核清单。
3. TaskPlan v3 包含原始请求、结构化意图、摘要与一次性令牌，内部保留权限绑定、过期时间和可选 v2 TaskContract。v2 只表达已绑定的来源、指标、核对与交付证明。客户端从 ui.task_plan 获取预览，核对摘要；确认时携带原文、plan_token、intent_digest 和对应 task_contract，以新的 turn_request_id 发送。复核按原计划重新采集，无模型重规划。必须同时通过目标、输入、输出、文件和终态摘要验证。
4. 计划仅在当前本地会话内保存，十分钟过期，下一回合消费。会话实例、身份、模式、目标页、关联标签、来源口径或权限变化均可使确认无效。修改原话会生成新任务。历史不恢复令牌、确认或核验结论。请求去重与计划令牌分别限制请求重放和跨请求重复执行。
5. MCP 取数接受已启用且助理可用的具名服务、工具、标量参数和 JSON 数组路径。仅协同模式，先确认服务、参数和范围，再重新解析配置并核对服务配置摘要。工具须声明只读且无破坏性标记。声明不代表服务实现可信。普通 MCP 仅试算单次 JSON 返回的记录，临时目录在计算结束后清理。上限 4 MiB 和 10000 条，遇到错误、重复 JSON 键、缺字段、计算检查失败或权限变化不出试算结论。不采信外部 complete 或总量声明，不生成正式交付或全量回执。本地登记的快照读取另见 P5.1。

## P5.0 本地受理与证据投影

- 受管数据任务的第二次无工具调用独立解析原话，不接收第一版提案。服务端比对来源顺序、范围、参数类型、各目标操作数、排除项和背景。不同目标可共享原文，排除项与背景不可覆盖目标。存在差异时按交付、范围或禁止事项提示复述，停止采集。同一模型的两次解释仍可能共同误读，用户核对原话及计划后才能申请正式核验。
- 工具配置缺项保留旧默认，显式空值不回填。受管会话按当前授权过滤页面、接口、附件、声明技能和模型工具。默认助理按 dynamic_app_skills 决定是否发现本应用流程。流程发现与直接受理检查同一应用、定义、只读步骤和逐步权限。仅手动流程不进入对话。目录先解析工作台版本，再兼容旧目录。执行时重查修订与当前身份，重复请求不能改参数、目标或接收人。
- MCP 计划在已配置的指定服务上读取工具声明，先核对具名只读工具和参数结构。此时不发送查询参数。确认后核对配置摘要、工具声明摘要和权限，使用刚核对过的连接发出查询。无本地登记时仅提供试算。服务端声明与实际行为的差异无法靠此协议证明。
- 流程和数据任务均在首个业务操作前受理到当前会话的 RunStateStore。requirements v1 包含类型、绑定、原始意图、临时定义、逐项目标及可选核验契约的摘要。数据运行不重复保存原话与明细。普通无工具答复不创建运行。数据任务随会话回合取消，异常退出留下的待执行项在首次空闲查询时转为失败，不能从流程恢复入口重放。
- 数据的 ui.run 只携带 run_id 和 kind=data。重复发送返回原运行标识，按请求或运行标识查询。只有确认过的完整任务能得到 verified。重查会校验来源权限、需求、数据集、交付摘要与终态日志位置。缺证据时拒绝或退回 unknown。流程 completed 仅表示步骤已结束。历史消息不恢复核验标志、计划令牌或执行许可。

## P5.1 本地只读来源

- WorkbenchRuntimeBridge 的 read_adapters 默认空。登记项 SnapshotAdapter 绑定应用、助理、连接名称与配置摘要、工具名称与声明摘要、行字段类型及顺序、键、粒度、等值筛选列、度量单位列和页数预算。同一应用、助理、服务、工具有多个匹配时拒绝。助理必须声明该服务，协同查询还须具有读取接口和翻页权限。注册版本参与本机会话策略摘要，撤销注册后旧会话不能继续取数或核验。
- 用户核对原话、目标、排除项、服务、工具、参数、数组路径、粒度、键、单位和交付项。普通查询只试算。快照查询由 ui.task_plan.read_contract 提供 v2 清单，确认时须连同原文、意图摘要与一次性令牌原样提交。核对时最多读取工具元数据。确认后才发送业务参数，后续游标由程序控制。改动、缺项、过期或作用域变化需重新确认。
- 首期只支持单个登记来源的完整匹配范围、确定性指标和可选图表、Word、Excel。跨来源对账仍使用原有双浏览器来源契约。读取前后重查权限和本地配置，每页请求前核对只读声明、输入及输出结构摘要与实际参数。无法取得原生响应、工具目录不完整、错误响应、内容块含混、文本与结构化响应不一致时中止。不得自动改用其他来源。
- 通过 [会话数据集契约](S_02_session_datasets.md) 后复用原有计算、产物及回执复核。确认范围仅覆盖该连接当前身份下的这次查询。来源自己遗漏数据并同时返回自洽的错误总量及摘要时，仍需独立台账核对。
- 核验失败提示核对字段、范围、单位或连接。容量不足时提示缩小范围或导入导出文件。中断不续用旧游标，先查原运行并重新确认。启用实际业务适配器需另行验收。

## 登录接管 / Authentication handoff

前台 guided_auto 回合的接管绑定会话、回合、审批编号和原标签租约。认证接管只接受 verify，结束任务走回合取消。外链只接受单次批准或拒绝。技能检查点的人工完成表示跳步。核验失败可换号重试，每标签每回合最多三次，同一次等待共享 180 秒上限。

恢复要求同一可操作视图、来源、业务地址、账号和组织标记一致，权限与身份保护通过。旧定位和网络观察失效，先取新快照。分页中断或存在待核对写入时停止，按原业务规则核对。

Interactive handoffs bind the session, turn, approval and leased view. Verification requires fresh access checks and matching page evidence. Resume with a new snapshot. Interrupted collection and uncertain writes require separate recovery.

## English summary

P5.1 adds an opt-in local snapshot reader. Grants pin the application, assistant, connector, tool declaration, row types, filters, measure units and budget. A single approval binds the original request and the read contract. The host fetches pages, checks authorization and validates the entire snapshot before publishing. A changed source, incomplete response, conflicting payload or limit stops delivery. Retry with a new confirmation. No production provider is enabled by default.

Managed data requests use two tool-free interpretations of the original message. Disagreement blocks collection. Local workflows and statistics share admission and durable run records. An observed preview or a completed workflow cannot prove a business outcome. A verified data run requires a confirmed contract and matching goals, permissions, datasets, files and terminal receipt. MCP tool metadata is checked before confirmation and again before sending arguments. Without a local snapshot grant, its results remain previews.


Managed WorkPal turns use tool-free intent interpretation and review, with literal request coverage and typed host-side validation. Advice, observation, navigation, skills and actions are distinct from deterministic data processing. Browser coverage and report receipts remain host-owned. A session-scoped v3 plan preserves original goals and exclusions alongside the v2 evidence contract. Confirmation consumes a short-lived reference and reruns the bound plan without model replanning. Unmet goals, changed scope or missing proof cannot produce a verified result. Unregistered read-only MCP tools support bounded, temporary previews only. History never restores approval.


Active API pagination requires both read and pagination permissions. Matching observations never grant verified completion. Recovery drafts require user confirmation and never replay POST requests.


Version 2 binds the session, request, turn, selected filters and metrics, source digests, and actual delivered files and charts. The client checks canonical JSON digests and the received artifacts. Older or incomplete responses cannot authorize success. Consultation text is collapsed and cannot act as a business receipt. Filter values outside the display policy disable confirmation.

The HTTP terminal event closes the stream. A green completion requires a submitted checklist and a verified verdict. Ordinary answers and observed facts are separate. Confirming a candidate starts a fresh collection with restricted tools. Ordinary messages do not inherit that checklist. Losing the stream discards unconfirmed claims. Forgetting a local receipt does not cancel the original job.

- `POST /runtime/sessions` establishes a durable instance for the current owner, app, live tab reference, agent, mode and policy digest. HTTP turns and direct runs require this instance. History previews do not reopen the execution binding.
- Direct and dialogue workflow runs use the same protected runner. The HTTP API returns a versioned execution snapshot and permits stop/resume on the current attempt. Duplicate request identifiers return the original run, with a conflict for different input. The new entry provides verified read-only business steps and keeps full data coverage separate.

Single-page collection accepts `expected_url` for an exact live tab or frame address and `expected_row` for a unique visible value in a named column. It records the observed view only. A followed link must arrive at the requested address. A redirect to another page in the same application cannot satisfy that check.

Replay launched by the assistant uses its current tab, application and mode. Repeated requests for the same skill and parameters in the same turn share the protected runner record. An unresolved required page check produces `turn.incomplete`. When a terminal frame sets `discard_summary`, the client drops the model summary and retains the structured results and terminal notice.

Local Workbench sessions use one turn API and browse the Electron tabs allowed by the application catalog and agent profile. Guided browser connections release at the end of the turn. Cancellation identifies the active turn within its Workbench session. Interrupted turns preserve received artifacts and data may be reused in a subsequent turn.

Captured HTML pages produce separate datasets. The agent may combine datasets with matching columns and reuse the result in charts and reports. Expanded execution details scroll with the conversation and preserve the user's position while they review earlier steps. The summary reflects the terminal turn outcome. Unsuccessful attempts remain visible on the corresponding steps.

When the assistant is hidden, a toast reports the final outcome and can open the result. Sending moves attachments from the composer into the message. Images are saved to the current session. The assistant requests OCR for an attached image only when the task needs its text.

The guided browser MCP connection has 30 seconds to initialize and a separate 15 seconds to list tools. Each Workbench turn has up to 100 model iterations, plus one tool-free summary on exhaustion. An incomplete turn preserves delivered artifacts for reuse in the same session and cannot be compiled into a skill.

Local Workbench turns discover the running Electron desktop independently of the Task Space opt-in. Guided turns refresh the binding on configuration changes and surface an unavailable browser while allowing work on existing datasets and files.

Desktop Workbench tabs use instance IDs, independent of catalog application and conversation IDs. Catalog apps can still be opened in additional tabs explicitly, while repeated default opens that are still in flight share the same tab. A loading tab appears immediately; failed or cancelled launches clean up without reviving a closed tab. A turn with an explicit tab binds the browser to that instance and its catalog identity. Temporary browsing uses a separate in-memory session, and confirmed personal bookmarks store page details only.

Workbench can reuse up to five recently fetched conversation details for 30 seconds while their summary timestamps match. Saving, deleting, or changing accounts invalidates affected entries. A first detail request that stalls for three seconds is canceled and retried once within the original 15-second limit. Selecting the same pending entry keeps its request in progress.

Guided turns can open a catalog application or an allowed HTTP(S) URL. Desktop receipts are one-time and bound to the turn and session owner. Pass the same authorized `tab_id` to the browser snapshot and each subsequent browser action. This routing is independent of desktop focus. Numbered HTML pagination can be verified against page and row totals before export.

## P5.4 方法与可启用流程

1. GET `task-drafts` 按当前账号、应用、助理、模式和策略解析命名空间。返回 `drafts` 和 `methods`。方法从明确声明的 openJiuwen SKILL.md 读取，校验身份、调用策略与内容版本。选中方法的对话必须携带 `explicit_skill_slug` 和 `method_revision`，不再把名称、域名相近或手动录制作为匹配依据。
2. 只读任务定义不可变。保存回执中的 `runnable=false` 表示这份定义本身没有执行权。目录单列 `activation`，状态为 testing、ready、active、invalid 或 unavailable。只有 active 且两份核验通过、启用实例存在时显示运行。示教说明、过程草稿与方法均没有直接运行权。
3. 同一命名空间内每个冻结修订有独立的 .state 文件。任务级 .head 保存工作副本、当前修订、启用修订和启用代次，进程间任务锁和原子替换保护变更。修订证据索引只保存试跑引用、最近一次运行引用和核验器版本，不复制业务行、原始参数或文件。核对命名空间、运行 ID、输入摘要、依赖摘要、当前授权、终态日志、数据集及文件。引用失效或读不到证据时暂停。启用前要求两次独立核验，可变输入的摘要必须不同。
4. POST `task-drafts/activation` 接受 app_id、agent_id、mode、draft_id、flow_ref、request_id、edit_version、version、enable。锁内复查版本与授权，每次启用新签发 activation_id，停用使先前确认卡失效。运行与试跑均通过 `/turn` 提交 draft_trial，已启用任务还须携带匹配的 activation_id。确认请求只回传原计划、意图摘要与本次契约，服务端复查依赖、参数、来源与版本后受理。任务锁内用确认请求号对应的会话日志记录预览令牌摘要、计划摘要和确定性运行引用，先登记待核验证据，再释放任务锁创建运行。重复确认不会再次派发。终态缺失或持久化中断时停止，不自动补发。运行和核验之间缺失任何证据都不能将流程标记为已核验。
5. 运行记录视图只跟踪、停止或恢复已有运行。工作台内置只读观察器继续按应用及当前输入文件摘要受理，步骤结束不代表业务目标达成。开发代理支持当前目录、示教、启用、运行与取件路由，拒绝外部来源和未注册路径。

**English.** Declared methods require a model and the selected instruction revision. Read flows require two verified trials, explicit activation and a fresh scope confirmation. Every run rechecks its binding and evidence. The index stores references and digests only. Stale revisions, incomplete proof and unavailable storage cannot authorize execution. Observed steps cannot establish business success.

## P5.6 页面控制 / Page control

- 桌面拾取只返回主文档的脱敏候选。取消、超时、变更、遮挡或标识歧义不派发任何事件。录制、租约和拾取竞争同一标签时停止。结果中的 `locator` 只能用于重新解析，不能充当授权。
- `workbench_capture_visible_table` 批采接受 `next_target = {locator, within?}`。两个定位均取自 Definition v2，文本上限 120，ID、test ID 不交叉匹配。只沿同源、同路径、保持查询范围、页码连续且目标可核实的静态列表链接前进。没有可信页码、脚本或提交操作需要人工。出现重复、缺键、超限、跳页或停滞时不得声称全量。当前页计数与整个业务范围分开表达。
- 受保护回放的 `wait_for` 需要 `api_url_pattern` 精确路径，`ms` 只限定等待预算。当前主文档中仅有一次可关联请求且返回有效 GET 200 才能作为证据。同一路径取数再次核对请求标识。步骤结果不证明业务完成。
- The native picker only selects a redacted main-document candidate. It cannot authorize input. Recording and a browser lease exclude picking on that tab.
- A batch may specify `next_target.locator` and an optional `within` using v2 locators. An exact match never grants permission. Only bounded, consecutive, same-resource document links qualify. Unknown effects require manual action. Observed rows do not certify full coverage.
- Protected waits require an exact observed API path in the current document. The time budget is a deadline. Capture rechecks the same unique request. A completed action alone cannot prove a business outcome.

## P5.8 参数、试跑与恢复 / Inputs, trials and recovery

- 保存已核验的查询时，`fixed` 指定固定目标，`relative_dates` 按指标 ID 指定 `previous_day` 或 `previous_month`，同时提供 `time_zone`。动态日期仅覆盖已有起止日期的同一指标，不能覆盖来源参数。其他目标每次输入。Definition v2 是唯一保存格式，内部 ReadPlan 由受检定义重建。
- 预览的 `pin.calendar` 记录业务时区、业务日和指标区间，包含起日、不含止日。确认和受理重验，跨日需重新预览。已受理的请求不重新计算日期。变量任务的两个试跑样本按解析后的类型和值判重。版本、授权、来源、回执或依赖的证据丢失时拒绝继续使用。
- 只读浏览器步骤的变量限完整查询值。校验输入类型、字段和解码后的键，单次替换并编码。进度与原运行、定义、输入、页面和步骤记录绑定。暂停只允许从连续回执之后恢复。结果不明时人工核对，已执行完全部步骤也不能推断数据完整。
- Verified reads resolve yesterday or the preceding calendar month in the declared business zone. The end date is exclusive. Source filters remain independent. A new business day requires a new preview. Replay returns the admitted run. Variable workflows need two distinct resolved samples with live evidence.
- Protected navigation only accepts declared scalar query values. Checkpoint recovery requires the original run, inputs, page and consecutive successful steps. An uncertain effect needs human review. Completing browser steps does not verify business results.

## P5.9 常用任务与编辑 / Shortcuts and editing

- GET /runtime/task-drafts 返回 access、scope、entries、unavailable、drafts、methods。POST /runtime/task-drafts/favorites 使用当前 app_id、agent_id、mode、scope、key 和 enabled。key 绑定入口映射与启用标识。变更时必须重新选择，不能按名称回退。收藏不创建运行。
- 在 /runtime/task-drafts/revisions 以 configure 和 settings 保存工作副本。更新需匹配 edit_version。仅当前可编辑修订可有 pending 和 pending_summary。freeze 产生新的未启用版本，重复原请求仅在未再次变更时返回同一个版本。discard 不改已启用指针。个人维护必须同时具备 personal 和 flow。
- Current authorization is checked independently of saved shortcuts. A favorite is an opaque reference to one activated entry. No run values or capabilities are saved. Simple and expert views share the same working copy. Freezing requires new qualification. Expired reads and page-only observations cannot establish successful delivery.

## P5.10 设计时建议 / Design-time suggestions

- 已冻结的只读任务及其确认由程序推进，不调用规划模型。权限、输入、受理和证据检查仍然有效。未通过的固定请求不得转给通用模型。
- GET /runtime/task-drafts 的 repair 为 null 或主机与版本。POST /runtime/task-drafts/repair 要求 app_id、agent_id、mode、scope、provider_revision、approved=true 和 candidates。只有分页关系与图标类别可供模型读取。响应仅为 advisory=true 和整数 index。单次观察凭据只在桌面端使用，不进入 HTTP 请求。
- Fixed read workflows can run without the planning model. Optional suggestions require a dedicated provider, design permission and explicit approval. Only paging relations and icon flags reach the model. The host checks the scoped control again before preview. Suggestions cannot click, update a workflow, or certify a result. No raw screen access or Computer Use is granted to the bound model.

## P5.11 运行回执与筛选一致性 / Run receipts and scope consistency

- 恢复面板只接收原工作流的状态。运行号、版本、进度、目标数、动作和证据必须一致。状态变旧、同版本矛盾、取回失败时撤掉动作。可因证据失效降级。拒绝操作后须主动重新查询，回执中断只查原运行。流程结束不代表数据全量。
- API 快照须与显式请求条件一致。在业务键核验过程中同时检查行内同名字段或嵌套路径，拒绝冲突、遮蔽、局部缺失和路径歧义。只出现在查询中的参数不推断行语义，同行字段吻合不提升覆盖等级。MCP 使用已注册映射。两个标签的工作区按会话和实例隔离，浏览器持久分区和进程级数据任务锁共享。
- Recovery is bound to one workflow run. Reject stale, inconsistent or incomplete receipts and remove action controls. A denial stays visible until manual refresh. A lost acknowledgement triggers a lookup, never automatic resubmission. Finishing steps does not certify complete data.
- API snapshots must agree with explicit request filters. During key verification, reject contradictory, masked, ambiguous or partially missing echoes. Query-only parameters do not imply a row predicate. Matching values never upgrade coverage. MCP uses registered mappings. Tabs have separate session workspaces but can share browser login state and a process-wide data job lock.

## 桌面执行与会话保留（2026-12-21）

- 每个工作区同一时刻只允许一个助理任务执行。多标签可以查看、编辑和显式引用。排队只保存标签顺序，轮到后用户重新发送。浏览器上下文变化拒绝工具结果。换号、注销或登录失效关闭工作台网页。普通网页共享同一登录分区。
- 账号预算默认为 5 GiB，工作区为 10 GiB。最近五条只约束历史列表。自动清理默认关闭。手动清理需预览、确认、校验所有权与版本，只删除满 24 小时的可识别暂存。另行选择闲置原始数据到期策略后，后续任务才会检查。报告即使保留也须重新核验证据。
- One assistant task at a time per workspace. Waiting reserves a tab position without replaying commands. Reject changed browser context. Switching owners, signing out or losing authentication closes workbench pages. Regular tabs share a browser login partition.
- The default account budget is 5 GiB within 10 GiB for workspace sessions. Listing five recent conversations does not delete older files. Automatic cleanup is off by default. Manual cleanup requires matching owner and preview, and only removes recognized staging files at least 24 hours old. Optional idle raw data expiry runs on later tasks. Retained reports still need verifiable evidence.
