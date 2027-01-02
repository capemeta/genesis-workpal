---
id: S_04_workbench_report_handoff_and_skills
type: S
title: 工作台报告追加、移交与技能契约
author: caoshouling
author_email: 1046757614@qq.com
updated: 2027-01-01
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/genesis_automation, jiuwenswarm/channels/desktop/electron, jiuwenswarm/channels/web/frontend/src/genesis/workbench]
files:
  - jiuwenswarm/genesis_workbench/task_lifecycle.py
  - jiuwenswarm/genesis_workbench/agents.py
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchAiDrawer.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchSkillRunnerView.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchSlashMenu.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchApi.ts
  - jiuwenswarm/channels/desktop/electron/workbench_recording.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_views.cjs
  - jiuwenswarm/genesis_workbench/skills_recorder.py
  - jiuwenswarm/genesis_automation/refiner.py
  - jiuwenswarm/genesis_automation/router.py
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TeachingPanel.tsx
  - jiuwenswarm/genesis_workbench/task_drafts.py
  - jiuwenswarm/genesis_automation/compiler.py
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TaskDraftCards.tsx
  - jiuwenswarm/genesis_workbench/reconciliation.py
  - jiuwenswarm/genesis_workbench/automation_skill_storage.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/genesis_workbench/delivery_selection.py
  - jiuwenswarm/genesis_automation/runner.py
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchReportHandoff.tsx
---

# 工作台报告追加、移交与技能契约

## 从核验结果保存个人任务草稿

1. 在当前应用助理对话的已核验结果中选择保存。输入名称，检查目标顺序、来源、口径、约束和交付项。筛选与日期默认每次询问。勾选固定会将该条件的值保存在本地。名称和保留的约束文本也会落盘，请避免录入隐私信息。
2. Web 代理 `/api/genesis/workbench/runtime/task-drafts` 对应本机 `/api/v1/genesis/workbench/task-drafts`。POST 提交会话绑定、运行编号、原文、意图、契约、名称与固定字段列表。只在会话和运行锁内复核目标摘要、终态日志、当前权限、数据集与产物后编译。只提交文件、历史消息或数据集编号无法保存。
3. 工作空间根下 `workbench_skills/task_drafts/<namespace>/wbd_<digest>.json` 保存不可变修订及其本机依赖，定义必须符合 Definition v2。命名空间含账号、应用、助理、模式与权限版本。同一来源运行、同一内容的保存重试复用原编号。GET 按 app_id、agent_id 和 mode 解析当前账号的目录，损坏项不参与选择。草稿始终为 `status=draft, runnable=false`。
4. 定义包含具名依赖、定位约束、业务键、粒度、按序目标、度量及字段映射、参数、背景、排除项、本地去向与检查清单。参数 `s1.area` 表示首个来源的 area，`g2.until_date` 表示第二个目标的日期上界。要求类型与 ask/fixed 模式一致。定义不复制原始对话全文、数据行、地址、请求和标签编号、会话引用或批准。目标语义取自核验时的结构化清单，试跑使用草稿名称与保留约束组装提示。
5. 在技能页选择草稿。浏览器来源需要先在业务页面应用筛选并查询，跨系统时在对话区关联另一标签。仅匹配授权应用、原路径摘要、数组位置和当前条件唯一对应的 GET。MCP 需要已登记的只读快照适配器及一致修订。仅可见表格、观察样本和通用 MCP 预览缺乏此类证据，不能升级为可复用的已核验任务。试跑须遵守[统一执行契约](S_01_read_only_execution.md)。

Save an eligible verified run as a personal draft. Filters and date bounds are requested each time unless explicitly fixed. Fixed values and retained instructions are stored locally. A draft cannot run directly. Apply the current page filters, link any second tab and review the new scope before confirming. Registered snapshot MCP sources must match their approved revision. Previous approvals and result rows are never copied.

## P5.5 只读工作流契约

- 运行时加载 [Definition v2 Schema](../../../../../jiuwenswarm/resources/definition-v2.schema.json)。冻结修订包含 definition、lock、flow_ref。flow_ref 绑定 namespace、task_id、revision、definition_digest。摘要覆盖规范化定义与有序依赖锁，依赖包括本地只读来源、字段映射、指标、比对、模板、操作及核验器。引用与摘要本身不授予权限。
- 目录中的 definition 是 v2 正文，summary 是展示用派生视图，不能反写。只展示当前冻结候选和仍在使用的已启用修订。单独的示教说明用 .note 保存。旧数据、孤立文件和不可核验内容均不能作为运行入口。旧目录不会被自动删除。
- 从已核验结果首次保存会生成未启用的 r1。POST task-drafts/revisions 接收 app_id、agent_id、mode、draft_id、version、action。version 取目录 edit_version。edit 传完整 definition，只接受可按当前受信资源无损重建的参数绑定修改。freeze 和 discard 不接受正文，分别冻结已保存副本或丢弃修改。写入使用任务锁和预期版本。保留旧启用修订直至停用或新修订通过试跑并明确启用。
- manual 和 skill 接受完整 definition，从上述受信基础分别派生个人候选，不接受客户端目录、权限、脚本或测试结果。示教关联仍走 task-drafts/teaching。所有路径共用校验、冻结、编译、试跑、启用及 /turn。仅支持可由现有只读执行器完整表达的 API 和登记的 MCP 任务。普通网页动作、相对日期、可选输入等无法无损转换时拒绝，后续再开放。
- 启用或停用同时校验 flow_ref、edit_version、activation.version 和请求号。每任务保留最近 16 个变更的请求指纹。同号同参返回当前状态和当时操作方向，异参拒绝。超过窗口时旧版本仍受冲突检查。生效后启用代次改变，旧确认不能复用。
- 确认卡的 pin 绑定修订、入口、激活代次与目标覆盖。入口映射仅支持宿主在当前命名空间登记固定流程引用、映射版本及必需参数值。用户不能自带映射。试跑和正式结果均需逐项核验证据，另校验 flow_pin_digest、intent_digest、contract_digest。单次 plan_digest 含当次参数、来源及绑定，不能当成流程摘要。审批、跨空间导入、组织分发、收藏管理不在本期。
- 版本或入口变更后请刷新技能列表，重新选择任务和范围。查询有额外筛选、重复键或无法确定唯一请求时，请清除额外条件并重新查询。未通过核验的结果不计算试跑次数。

The catalog separates the v2 authoring body from a derived summary. Saving an edit, freezing it and activating a tested revision are separate operations. All supported workflows require current permissions, exact scope, a fresh confirmation and independent result evidence. After a revision or entry change, refresh Skills and select the task again. If the query cannot be uniquely matched, remove extra filters and repeat the query.

## P5.3 录制示教

- 在应用助理选择「录制示教」，确认自己已经登录并位于目标页面。点击开始后可暂停、继续、停止整理或丢弃。右侧提示最近动作、页面和控件编号。输入原值、页面文本、URL 和截图不进入示教数据。复选框保留勾选或取消动作，清空单列。关闭带有未保存示教的标签需要确认。更换身份时清空编辑状态。
- 录制协议 v2 绑定当前标签与录制实例。页面按文档生成递增序号。宿主按框架和文档维护接收位置，下一次收取时确认。每次读取等待上限 1.5 秒。重复传输去重，重复业务动作保持原次数。达到 240 步时按可能截断处理，建议分段。无法读取的框架、文档更换、顺序不明、登录字段、弹窗、下载、超时和中断均保留位置与原因。进程中断后没有可靠终态时无法断言完整。
- 在整理页逐项删除、插入或在缺口位置补录，标记翻页候选与末步预期结果。补录为空或有缺口时保留原提示。页面与控件编号仅供整理，不是可执行定位器。翻页标记不能证明范围或数量。复用读取时，采集器仍须独立证明全量。
- GET `task-drafts` 返回当前隔离范围的摘要和目录。POST `task-drafts/teaching` 提交该范围、应用、助理、模式、名称、版本、步骤与缺口。没有关联任务时保存 v2 示教草稿，状态 `needs_review`，可从技能页重新整理，不能提交试跑。旧录制请求无法通过技能提纯、流式提纯、创建器移交或编译接口获得新背书。
- 要试跑读取任务，需明确选择当前应用已核验的单来源浏览器读取草稿。末步标记结果，每个输入或选择映射到一个不同的可变参数，参数必须全部覆盖。手动操作、勾选、清空、缺口、超限或不兼容类型仅支持整理。新的 Definition v2 读取草稿附带 v2 示教说明，保留原读取定义的来源、目标、条件、固定值、排除项、检查和交付。服务端不从点击或网络时序推断业务条件。用户需在页面应用本次条件，再确认只读试跑。当前不自动点击、填表、提交或下载。
- 保存回执须符合当前名称、步骤、缺口和关联读取定义。待整理、待试跑与业务已核验分开展示。示教保存、补录或只读试跑均不能将示教动作标记为已验证。仅已核验的只读部分可以申请启用。

Choose Teach a task after signing in. Pause, resume, stop, edit or discard the lesson. WorkPal records action types and temporary control numbers, omitting field values and page content. Split tasks before the 240-step limit. Review any missing steps and mark the expected final result. You can save an incomplete lesson for later review. Linking a compatible verified browser read task requires explicit parameter mapping. A trial checks the read and delivery only. Recorded clicks and submissions are never executed or certified.

## 报告移交与当前流程

- 同一个核对结果 ID 支持独立生成或追加 `xlsx`、`docx`、`pptx`。PPT 具备可编辑图表、异常样例及计算口径和来源 ID。追加格式复用已保存的数据，文件校验和原子发布沿用 [S_03](S_03_cross_system_reconciliation.md)。
- 经回读的 WorkPal 交付文件在发出卡片前保存相对路径和内容摘要。当前对话与历史卡片使用同一受校验的下载入口。取件核对会话、当前身份、交付时记录的引用应用权限和文件字节。计算未通过的已验证文件可以作为差异或复核件取回，回合仍显示待核验。
- 本机统一执行会话读取、转换或再次生成既有数据集的报表时，沿输入数据集追溯浏览器来源与实际地址，再检查当前应用授权。报表回执保存数据本身关联的来源。加载授权清单、再次生成、下载和核对报告移交均不能借省略第二个标签绕过核权。旧版会话缺少执行实例时仍可查看归属会话中的旧数据，新的核验下载要求执行实例与取件凭据。
- 缺少来源权限版本的旧核验报表保留历史索引，需从仍有权限的数据集重新生成后取件。路径与摘要均有效只证明其原始字节，不能补齐旧文件的来源权限证据。
- 已经登记的独立文件凭据在回合断开后仍可恢复。运行时管理的报表、原始记录和数据集不能从旧版按文件路径下载接口取件。
- 当前本机账号可显式选择同一工作台会话中最多五份核对报告。服务端按会话、账号、核对结果 ID 和格式查找并校验全部文件。选择项重复时去重。校验失败返回错误。前端把文件交给任务空间未来的新草稿，保留用户现有的未发送草稿。附件到账以目标草稿实际显示为准。自动发送、截图移交及整包移交另行验收。
- 双系统核对和单来源统计共用当前任务定义、试跑和启用入口。不得从可见表格、文件、聊天记录或录制步骤推断已通过全量核验。工作台流程仅从工作空间专属目录解析，主 Agent 的核心方法目录不承接同名流程。
- 预填绑定、单次审批、业务操作待核对及服务端恢复见 [S_05](S_05_write_effect_recovery.md)。

新录制只能生成待整理的示教或关联只读试跑草稿。已采集的网络记录可用于分析。单次录制中恰好出现的网络接口不会自动写进回放计划。工作台回合只有在完整记录了可重放的导航操作时才显示保存流程入口。受管会话的跨系统任务统一从已核验运行保存个人草稿，文件卡片仅提供交付和移交。

### 逐件发布与终态 / Publication and completion

- 对每份受检文件、章节、总览、内嵌图及独立图核对输入。总览必须属于章节输入。按格式汇总不能替代逐件验证。多章节报告的失败由相同格式、章节顺序、总览及图表要求的同一请求成功重试解除。
- 已发布项依赖失效时，本回合不能宣告完成，也不能把旧文件指向新数据。保留已登记证据和原取件约束。观察结果可按原范围复核，不能被当成严格核验结果。
- 终态核验只选用当前有效依赖。执行凭据使用本轮核验得到的元数据摘要，观察回执的显示条数不限制凭据范围。回合成功前不发布新的后续数据摘要。断流、失败和撤权不能从卡片重建交付资格。

Each checked file and chart must retain its own authorized inputs. A different report of the same format cannot settle a failed request. Published evidence remains bound to the original bytes. A turn that invalidates a published dependency cannot succeed. Execution proofs include checked intermediate datasets even when the observed summary omits them.

## P5.4 技能使用和停用

- 方法由当前助理声明并通过 SKILL.md 身份和策略检查。点「让助理使用」将方法带入对话，可补充要求。方法需要模型，选择后不会自动执行。内容改变时请重新选择。
- 只读流程在「技能」中填写参数，确认来源和条件后试跑。两次独立通过核验才可点击「启用此版本」。有可变参数时须覆盖两组不同输入，相同输入重复试跑不增加覆盖数。试跑通过不能证明其他参数或后续数据仍可靠。
- 已启用流程可从技能页或斜杠菜单选择。点「运行」先核对参数和范围，确认后程序重新读取、计算和核验。已有补充请求或附件时请先处理，程序不会忽略它们直接执行。示教只验证其关联的只读任务，人工步骤留在示教中。含写入、脚本或未验证操作的混合任务不能一键运行。
- 在「技能」中展开流程可停用。已打开但尚未受理的确认卡同步失效，已开始的运行另用停止操作。最新结果或证据失效时暂停，核对运行记录后停用并重新试跑。权限或来源变化时重新选择应用、授权与来源。
- 开发期不提供历史技能迁移。应用中心不扫描过去的录制或对账技能，不执行旧脚本。保留 openJiuwen 主流程的核心结构与磁盘原件。

**English.** Use a declared method in chat with the model. For a read-only task, review its scope and pass two independent trials before explicitly enabling a revision. Variable inputs must differ. The Skills panel and slash menu both require fresh confirmation. A recording does not certify manual steps or writes. Disable a revision to invalidate pending confirmations. Stop running work separately. If evidence changes, check the run history and repeat the trials. Development builds do not import earlier WorkPal skill formats.

## P4 本地核验边界

- Word 已核验章节使用计算定义、实际指标、单位和来源，禁止模型补写结论数字。概览数据集必须是每个章节的输入之一。Excel 正式汇总只接受已核验计算的结果路径，直接记录导出不再接受分组和求和参数。未核验文件供复核。
- 文件证据按结果 ID 和格式关联。要求含图的 Word 必须读回对应章节的嵌图。提交终态前再核对文件摘要。受管交付取件必须有版本 2 发布事件及来源权限记录。仅有终态摘要、文件变化、授权失效时均拒绝。独立交付的文件不使整个回合成功。历史预览不恢复核验结论或候选清单。

## English summary

Verified Word sections use computation evidence and require a shared source for an overview. Spreadsheet summaries use the same calculation path. Each requested format and embedded chart must cover the required result IDs. Terminal publication rechecks file hashes. Managed downloads require a version 2 publication receipt and current source access. Historical previews never reinstate a verified verdict.

WorkPal's skill panel now uses the durable runtime endpoint. A retained request receipt reconnects to its run without starting another execution. Historical results show that business conclusions have not been reverified. A historical download requires the original delivery digest, current access and matching content bytes. File integrity alone does not establish business accuracy.

An over-limit recording can be saved for review. Split and re-record the task before linking it to a read trial. An over-limit workflow is rejected by the compiler. Direct replay requires collaboration mode. Missing input, ambiguous selection, unsupported steps, and missing outputs stop replay. Legacy direct pagination remains unavailable while full coverage cannot be established. Selecting a replacement element teaches a locator and reattempts the current step.

Workbench can append an editable PowerPoint report from an existing reconciliation and transfer a selected batch of authorized reports into a Task Space draft. Only local Definition v2 revisions can be used as reusable read workflows. A recorded demonstration alone is never executable.

## 明细交付边界

API 明细字段证据缺失、被移除或遮蔽时，拒绝完整明细导出。与该字段无关的指标可以依据独立核算结果交付。任务清单确认后，每个格式都必须有覆盖全部所需结果的文件回执。下载仍重新检查权限和文件摘要，历史文件不可直接认定业务核验通过。

Incomplete API field evidence blocks full detail exports. Unaffected measures may be verified independently. Every requested format must cover the required result IDs with actual delivery receipts. A stored file is not proof of current business correctness.
