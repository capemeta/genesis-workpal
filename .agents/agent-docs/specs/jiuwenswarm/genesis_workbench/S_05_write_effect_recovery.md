---
id: S_05_workbench_write_effect_recovery
type: S
title: 工作台表单复核与业务操作结果恢复契约
author: caoshouling
author_email: 1046757614@qq.com
updated: 2027-01-02
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/genesis_automation, jiuwenswarm/channels/desktop/electron, jiuwenswarm/channels/web/frontend/src/genesis/workbench]
files:
  - jiuwenswarm/genesis_workbench/experience.py
  - jiuwenswarm/genesis_workbench/callable_flows.py
  - jiuwenswarm/genesis_workbench/task_drafts.py
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/ExperienceReview.tsx
  - jiuwenswarm/genesis_workbench/purchase_deployment.py
  - jiuwenswarm/genesis_workbench/purchase_target.py
  - jiuwenswarm/genesis_workbench/purchase_pilot.py
  - jiuwenswarm/genesis_workbench/automation_runner.py
  - jiuwenswarm/genesis_workbench/automation_safety.py
  - jiuwenswarm/genesis_workbench/automation_dataset.py
  - jiuwenswarm/genesis_workbench/automation_dependencies.py
  - jiuwenswarm/genesis_workbench/automation_flow.py
  - jiuwenswarm/genesis_workbench/extraction_contract.py
  - jiuwenswarm/genesis_workbench/jsonl_integrity.py
  - jiuwenswarm/genesis_auth/dev_server.py
  - jiuwenswarm/genesis_workbench/navigation/engine.py
  - jiuwenswarm/genesis_workbench/navigation/memory.py
  - jiuwenswarm/genesis_workbench/navigation/models.py
  - jiuwenswarm/genesis_workbench/navigation/strategies/llm.py
  - jiuwenswarm/genesis_workbench/navigation/strategies/vision.py
  - jiuwenswarm/genesis_workbench/navigation/adapter.py
  - jiuwenswarm/genesis_workbench/navigation/primitives.py
  - jiuwenswarm/genesis_workbench/navigation/landing.py
  - jiuwenswarm/genesis_workbench/tab_opening.py
  - jiuwenswarm/genesis_workbench/datasets.py
  - jiuwenswarm/genesis_workbench/callable_flows.py
  - jiuwenswarm/genesis_workbench/runtime_execution.py
  - jiuwenswarm/channels/desktop/electron/main.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_element_evidence.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_nav/scan_dom.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_nav/scan.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_nav/act.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_nav/verify.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_nav/index.cjs
  - jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/runtime_execution.py
  - jiuwenswarm/genesis_workbench/task_planning.py
  - jiuwenswarm/genesis_workbench/multi_source.py
  - jiuwenswarm/genesis_workbench/verification.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/genesis_automation/router.py
  - jiuwenswarm/genesis_automation/run_state.py
  - jiuwenswarm/genesis_automation/runner.py
  - jiuwenswarm/channels/desktop/electron/workbench_views.cjs
  - jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchApi.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/useWorkbenchStore.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/verification.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/automationAdmission.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/AutomationBatchModal.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TaskMaintenance.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/BatchRecovery.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/FlowProposalCard.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TaskDraftCards.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchSkillRunnerView.tsx
  - jiuwenswarm/genesis_workbench/skills_recorder.py
  - jiuwenswarm/genesis_workbench/task_drafts.py
  - jiuwenswarm/channels/desktop/electron/workbench_recording.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_targets.cjs
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TeachingPanel.tsx
---

# 工作台表单复核与业务操作结果恢复契约

- **导航回执与落地（B3、B4）**：工作台扫描声明 `stats.nav_binding_version=1`。动作提交预期标签、路径与已知其他路径，核验携带同一预期和宿主签发的 `action_id`。回执只在原连接、目标和页面有效，十秒内消费一次。换页、后续调用、断连、取消或过期使其失效。目标区域的地址、来源和变化必须一致，无地址菜单需有激活与内容变化。已在目标需明确激活。标题只作辅助。
- **临时标签（B6）**：`open_sandbox_tabs_complete` 仅在上报完整时为真。缺省、过滤损失或截断时保留遗漏项的待核实元数据，本轮不授权。关闭、撤权、来源变化及容量淘汰移除对应授权。数据集和派生项追溯原始标签与来源，禁止借用同源其他标签。见 [实施记录](../../../features/F_20270102_0517_workbench-nav-receipts-and-tabs.md)。
- **Navigation receipts (B3, B4)**. A scan advertises `stats.nav_binding_version=1`. The action and verification use the same expected target. The host issues an `action_id` for one verification within ten seconds on the same connection, page and target. Later calls, navigation, disconnects and cancellation invalidate the receipt. Only the selected region can establish a landing. A title alone cannot establish success.
- **Temporary tabs (B6)**. Only a complete `open_sandbox_tabs_complete` report proves absence. Omitted tabs in partial reports retain dormant metadata without access. Closure, revoked permission, origin changes and eviction remove access. Dataset lineage must match the original live tab and origin.

- **导航尝试与控件归属（B1、B5）**：同一次导航中，已成功展开的目标按标签、完整路径、类型、链接、target 和 frame 上下文唯一匹配，投影到本轮编号。模型、视觉与按点补扫共享记录。缺失稳定子帧身份、扫描截断、帧错误、歧义及不完整路径不参与排重。仅有结构作用的外层保留区域上下文，独立动作分别呈现。多重控制归属、危险或禁用控件阻断。派发仍需 B2 复核。见 [B1、B5 实施记录](../../../features/F_20270101_2258_workbench-navigation-attempts.md)。
- **Navigation attempts and ownership (B1, B5)**. Within one navigation, a successful expansion maps to the current candidate ID only on a unique match of label, complete path, kind, link, target and frame context. Model and visual selection share the history, including point rescans. Ambiguous or incomplete scans and unbound child frames cannot establish a match. Structural wrappers provide context. Independent controls remain separate. Conflicting ownership, unsafe or disabled controls block input. B2 checks still apply.

- **导航派发（B2）**：同一宿主内的扫描代次绑定页面、目标及 frame。每次受理最多消费一次。派发前核对文档内节点、业务键、角色、名称、真实链接、归属和控制关系。试探滚动后复核，漂移或旧代次返回 `STALE_SCAN`，停止本次导航。仅凭同名或同路径不可自动重绑。超时、断连或回执缺失按效果待核验处理，禁止补点、坐标回退和失败后改用旧链接。无变化仅允许只读核验。见 [B2 实施记录](../../../features/F_20270101_2240_workbench-navigation-target.md)。
- **Navigation dispatch (B2)**. A scan is bound to the host page, target and frames. An accepted action consumes it once. The host rechecks the node, business keys, role, name, full link, ownership and control relations before input and after trial scrolling. Drift or supersession stops navigation with `STALE_SCAN`. A matching label or path cannot authorize rebinding. Timeouts, lost connections and missing receipts require reconciliation without another click, coordinate fallback or a retry through an old link. A no-effect response permits read-only verification.

- 新版桌面的预填建议附带宿主签发的单次页面校验标识。宿主核对页签目标、文档代次、字段存在性、原始值和类型。导航、重载、重复使用、表单字段变化或页面切换导致原建议失效，有保护标识的预填先核对全部引用，旧值预览有损或有字段失效时整组停止。缺少保护标识的旧手工入口仅接受空字段。预填后由用户确认提交。
- 普通 GET 重采使旧数据失效后，`workbench_propose_fill_plan` 只接受明确指定且当前可交付的数据集，沿真实父项拒绝旧派生结果，并保留人工提交。先前的预填建议与页面校验标识不能转移到新输入。原有字段来源标识、跨应用授权与目标检查仍独立生效。
- After an ordinary GET recovery, a new fill proposal requires an explicit eligible input and human submission. Superseded inputs, including their derived results, cannot carry a previous approval or page guard into a new proposal.
- 工作台交互浏览器的高风险审批关联真实待点击控件、文档和当前表单。宿主消费一次审批标识，页面或表单内容变化时拒绝执行。工作台协同服务的审批还必须匹配当前回合。审批未被服务端接受时，前端保留待确认卡片。
- 工作台服务端可接受显式 `request_id`。同一运行目录内，相同请求标识和输入返回原运行记录。相同标识用于不同输入时返回冲突。同一运行每次只允许一个执行者持锁。审批放行要求对应当前检查点标识；后续检查点需要单独确认。
- 服务端在派发点击、表单操作或批量行写入前记录 `operation_id`。业务调用中断或 worker 停在派发期间时，运行进入待核对。重复请求和续跑会读取这个状态。批量行按步骤与业务键记录完成项，输入中同一个业务键对应不同记录时先失败。没有业务键的待写入记录无法可靠去重。
- 停止工作台回合后，技能回放等待已派发步骤写回结果，再释放浏览器连接。收到停止信号后，回放不派发后续步骤。无法确认已发出的操作结果时，保留待核对记录并在停止回执中提示用户。
- 回放用固定版本的 Playwright MCP `target` 参数传递重新可定位的目标。宿主在派发前确认实时控件。浏览器明确要求用户手动操作时，运行进入人工处理，避免把被拦截的操作记录为结果未知。
- `verify_workbench_outcome` 接受已接入的业务侧只读查询函数。业务证明已提交时跳过相同操作；确认未提交时恢复到待继续状态；无法证明时保留待核对。核对函数本身只读取业务结果。交互式技能页在暂未确认结果时阻止继续或重跑该版本，用户可根据业务页面确认已完成后跳过本步。真实业务适配器及统一的跨客户端恢复交互仍需逐系统接入。

## 桌面录制流程的执行权与行定位

- 表格扫描在生成行键前校验整张目标表，包括未选中的前置行。单层表头及正文须逐列对应。跨度、隐藏错位、混入汇总行、嵌套表、列数或显式索引冲突等无法证明列身份的结构返回 `scope_ambiguous`，不产出行或高亮。行重定位时结构失效返回 `precondition_changed`。宿主在租约内以表节点和布局共同分配 `tableInstance`，重排保持有效，布局变化使原绑定失效。行内抽取先校验所有行作用域，失效时整步拒绝。已经派发的操作仍按独立业务核验和未决账本处理。

录制输入和自动化定义的结构字段均拒绝本轮观测头、候选、导航绑定及私有读取控制参数。重新计算摘要不改变此限制。脚本输入名称、列名和业务常量按原规则处理。

Recordings and automation structure reject turn-local observations, candidates, navigation bindings and private read controls even when a revision is resealed. Input names, column names and business literals retain their existing rules.

- 自动化草稿、可调用流程和单步的宿主调用使用同一套本地桥。执行请求先核当前应用绑定，每个可能写入的任务按工作空间内的账号和应用互斥。具体运行仍持有自己的执行锁。试跑纳入写者互斥，单步和预演占用目标页签。
- 已认证的桌面解析服务通过 `/automation/begin` 获取排他页签租约。与页签绑定的本次运行标识、宿主签发的临时凭据仅在内部桥上传输。四个自动化调用和 `/automation/end` 都检查这一对值。旧桥、无凭据、同名运行的旧凭据、页签对象或文档代次变化均拒绝继续。按请求排空在途操作后再释放。空闲超时为 60 秒，清理失败时按宿主状态重新检查。
- 宿主在隔离世界记录本轮文档和可见的身份线索，最后一次等待或滚动后重新定位。业务表和静态容器须唯一。行级操作使用批准的键列、完整字符串键、参与检查的列值和可用版本定位。`domIndex` 仅用于显示及预演提示。模糊、缺失或重复键和前置值漂移均停止，候选修复不得扩大范围。拒绝原因按已有运行状态返回，派发后无法确认时保留原账本中的未知结果。
- 键值与比较原值只用于本机校验。历史账本按原键哈希读取，新增展示标签只保留脱敏数字或短摘要。外部并发仍依赖目标系统版本检查与回查。对缺少身份或版本标记的页面，当前保护范围以实际可观测证据为限。

## 桌面字段回读与提交

- 含字段动作的录制流程在试跑或执行时要求 `/automation/begin` 返回 `fieldProtocol: 1`。受信调用方按命名空间、来源、定义摘要和步骤 ID 提供 `field_rules`。当前常规入口缺少规则时在字段动作前暂停。仅明确本地编辑的字段可派发。自动保存留待写前记录和业务回查接入。预演只定位，单步拒绝独立字段写入及同流程关联点击。
- 同组静态字段在首次输入前逐一预检，`dependsOn` 指定的联动控件等父项确认再定位。宿主在本轮租约和文档的隔离环境内保存节点、原值及核对函数。字段执行只接受 `observed.verification=confirmed` 和明确派发状态，已经满足的字段可返回 `not_dispatched`。回执只含短码和验证事实。
- 分支共享当前表单依赖。后续点击前核验原表单实例、业务上下文、所有字段当前值和校验状态。明确提交边界消耗当次依赖。行结束仍有待提交字段时暂停。恢复仅按待核对步骤 ID 和业务行哈希重建计划，对已派发或派发不明的字段只读回验。字段证据无法证明服务端已保存。
- 引导模式下高风险点击要求一次性审批标识，重新比较完整表单和可观测业务标识。工作台 MCP 禁止自动接受或拒绝原生对话框。桌面自动化检测到原生对话框时停止，保留人工核对路径。未决业务结果禁止自动重放。

## 录制流程写入的后端与前端受理保护

- 草稿路由（`preflight`、`run`、`resolve-row`）共用服务端绑定、写模式校验（`mode == "guided_auto"`）与受信任应用来源校验（`_verify_automation_origin`，空来源表亦默认拒绝）。试跑（`sample_trial`）、放量（`execute`）与写入续跑都要求预检、明确确认（`confirm_write_batch`）、单次令牌和稳定 `request_id`。预检绑定账号、应用、页签、来源、定义、输入、数据集、模式、样本上限及恢复参数；写锁内重新生成清单并核对摘要后消费令牌。同票同请求只读原记录；同账号应用的已消费令牌缺失 `state.json` 快照时（含跨命名空间扫描），原请求返回 `ADMISSION_UNKNOWN`（只核对不重派），新请求阻断派发。
- 受信服务端通过 `WorkbenchExecution.register_automation_write_contract` / `register_automation_field_rule` 与 `build_readonly_write_contract` 按账号、应用、来源、定义摘要注册只读业务核对（默认空注册、失败关闭）。当前保留单页/单数据集循环、每行唯一提交边界与本地编辑字段限制；仅当字段规则声明 `effect == "autosave"` + `autosaveAuthorized == True` 且作为唯一提交边界、写前落盘 `dispatching` 并透传 `autosaveTracked: true` 时允许跟踪自动保存，未授权自动保存默认关闭零输入。严格只读流程（仅 `browser.wait_for`、`data.extract_fields` 及其 `flow.if` 分支）可独立运行无需写确认；单步允许 `wait_for`、`extract_fields` 以及点击和字段的定位检查，不计入试跑证据。依赖当前行的单步和未支持的操作不得派发。
- 首次可能写入前写 `dispatching` 与 `operation_id`（`RowLedger.append` 仅在 `flush + fsync` 成功后推进内存态），诊断日志异常不得改变已核对结果。业务核对要求匹配对象、组织、动作、操作标识、值摘要和版本证据。点击成功、行消失或假空均不足以证明保存。明确拒绝（`BUSINESS_REJECTED`）带业务证据记录为失败且不在本轮重选；未知结果暂停后续派发。人工核对必须提供非空 `evidence_ref` 并通过同一受信核对；允许重试签发全局一次性 `retry_grant_id` 且必须重新预检批准。
- 桌面端蒙层绑定宿主代次（`data-generation`），旧代次 `mode=off` 拒绝清除新蒙层；在途等待期间的蒙层中止信号（`abort_requested` / `human_requested` / `pause_requested`）沿 `execAutomationStepDom -> runAutomationDom` 原样透传。
- 前端 Flow Studio（`TaskMaintenance.tsx`、`AutomationBatchModal.tsx`）区分试跑/放量/续跑确认范围、已确认数与本次脱敏键集；预检与执行复用同一参数集合并持久化待核对受理（取消、刷新、断网后复用原 `request_id` 与令牌核对，禁止自动新建请求）；自愈确认后不自动续跑；未决行核对必须填写证据引用；快捷执行仅开放严格只读流程；旧客户端缺失 `outcome_summary` 时展示未核实提示。缺少持久父级协调器的跨系统提案路由仅做映射校验并返回 `not_started` 预览；`CallableProposalBatchRunner` 提供受保护父级协调（全量映射预检、任一行异常即停且第 3 行零派发、同请求回放与互斥计数）。
- 聊天提案只开放 `check_mapping`。卡片、提示与工具回执使用 `preview_only` 描述执行限制。仅明确的协同模式可发起预览。历史消息与只读模式只展示。旧提案 HTTP 路由即使收到 `sample_trial` 或 `execute` 也永久零派发，回执保留 `ok=false` 与 `execution_mode=dry_run`。全量检查必填值，缺值行按原始数据集从 1 编号，示例最多 20 个。拟试跑范围单列，派发数为 0。旧回执须满足原有零处理、零成功及提案和记录数相符的条件，不能推导执行授权。新提案核对来源摘要、行数及当前版本，工作台仅按重新核验的标签页、应用、助理、模式、任务、草稿、版本和定义摘要定位，失配须手动重选。
- The legacy proposal endpoint always checks mappings only. The proposed trial size never limits required-field checks. No children are dispatched. A Studio link carries an exact draft reference, grants no permission to run and drops to manual selection when the binding cannot be verified.
- 以上是 A-3 当前有效契约。实际验证证据、受限能力与生产业务回查接入前提见 [A-3 记录](../../../features/F_20261227_2340_workbench-automation-admission.md)。生产真实业务放行仍依赖按业务系统注册受信只读 `WriteContract` 与跨端端到端实测。

## 翻页停止条件、多来源全量意图与跨端回执一致（A-4～A-6）

- 表循环仅采信已关联分页区的明确总页声明。滑动页码窗口不能推算总页数。全量遍历中按钮禁用且唯一键数少于声明总量时暂停，保留 `PAGES_MISSING`。已知页码、总数与控件矛盾按原冲突规则停止。当前页预演只核对本页。
- Table loops require explicit page totals from the associated pager. A disabled next button with fewer distinct keys than the declared count pauses full traversal.

- 表格分页循环（`run_table_loop`）与扫描（`scanTablePageDom`）输出可选 `pager` 遥测并保持 `nextButtonState` 兼容；使用 `effective_strategies(next_ref)` 覆盖扫描与翻页点击。翻页最多派发一次，之后以可注入单调时钟（`clock_fn`）与 `sleep_fn` 只读轮询直至连续两次非 busy 的页码和去重业务键集均稳定，期间每次采样复核取消、权限与蒙层信号。未获准的跨页写请求在公开入口拒绝。
- 明确末页（`disabled` 且无总数冲突，或 `missing` 同时具备页码与总数一致的末页证据）返回 `LAST_PAGE_CONFIRMED`；其余异常明确区分为 `PAGES_MISSING`、`PAGER_NOT_FOUND`、`PAGER_AMBIGUOUS`、`PAGER_ACTION_FAILED` / `WORKBENCH_TARGET_UNVERIFIED`、`NO_PAGE_PROGRESS`、`COLLECTION_PAGE_GAP`、`COLLECTION_TOTAL_CONFLICT`、`COLLECTION_SNAPSHOT_CHANGED`、`COLLECTION_SCOPE_MISMATCH`、`PAGE_LIMIT_REACHED`、`MAX_ROWS_REACHED`、`RESCAN_LIMIT_REACHED` 并进入暂停/受限态，短路后续步骤且绝不报 `completed`。不命中过滤条件的跳过行在当前页扫描内原地评估而不触发冗余重扫，仅在真实执行命中行后重扫以保持缩表安全。
- 多来源采集的 4 条真实选源路径（单一 JSP 表确定性选择、模型选 DOM、已保存配方命中、权限校验）共用 `enforce_tab_source_scope` 在调用浏览器桥前统一把关：全量意图（`required_full`）必须继承到桥参数并要求 `guided_auto + fetch_paginated + 已授权页签`，不满足时 0 次桥调用并显式阻断；当前页请求禁止被宽配方或模型输出静默放大为跨页采集（跨页调用 0 次）。`can_deliver_multi_source_observed` 与 `TurnEvidence._missing` 在缺少必需来源时标记 `scope` 缺口。
- `decide_run_status` 与 `build_run_receipt` 为运行终态、遍历覆盖（`traversal`）和七项互斥结果汇总（`outcome_summary`）的唯一权威投影，贯通首次执行、刷新（`snapshot_result`）、同请求幂等重放、人工核对（`resolve_unknown_row`）、对话 `kind="automation_flow"` 工具返回、Excel 账本导出（`/ledger/export`）及前端界面（`TaskMaintenance.tsx`、`TaskDraftCards.tsx`、`FlowProposalCard.tsx`、`verification.ts`）。前后端与导出严格区分显式 `0`、`false`、`null`、缺失与旧版无覆盖记录，禁止将部分完成、受限遍历或旧版未核实回执标绿为已完成。
- 能力组 A 完整收口证据、§14.4 性能对比基线及进入第三轮 B 组的条件见 [A-4～A-6 与 A 组收口记录](../../../features/F_20261228_0510_workbench-automation-group-a-closure.md)。

## 共享候选证据、菜单父路径与旧系统适配（B-1～B-3）

- 共享候选与命中诊断收敛于 `workbench_element_evidence.cjs`：`observeElementEvidenceDom` 保持自包含可序列化，在 Playwright `frame.evaluate` 与 Electron `toString()` 注入下行为一致；统一校验 `expectedOrigin`、`allowedFrameIds` 与 `generation`，支持开放 Shadow Root（绝不穿透封闭根），归并嵌套图标点击根，基于 `getClientRects()` 与滚动裁剪做纯只读折行命中探测（0 点击），支持虚拟行 `expectedRowKey` 复用复核，并对日历、轮播、业务行动作、方向冲突、禁用、遮挡与无标签图标给出明确排除理由。扫描上限（`scanLimit`）与展示预算（`outputLimit`）分离，超限时标记 `scan_incomplete` 或 `summaryTruncated` 且禁止直接执行。
- 强定位器交集（`intersectStrategyResults` 与 `workbench_automation_dom.cjs::locateByStrategies`）在两个强策略命中互不相交的真实节点时判定冲突阻断（0 误点）；候选模型清洗与 `workbench_nav/scan_dom.cjs` 统一转义 Unicode 行分隔符（`\u0085`/`\u2028`/`\u2029`）、剥离伪造 `ref=` 控制串与匹配副本私用区图标字形（不改写原业务值），`javascript:` 链接仅提取安全函数名线索、零实参、永不执行。`workbench_automation_dom.cjs` 与 `workbench_element_evidence.cjs` 已同步加入 Windows/macOS Electron 打包脚本。
- 菜单导航引擎 `NavigationEngine._narrow` 在用户指定显式父路径时，严禁自动点击已知归属属于其他父菜单的同名叶子（仅在未指定父路径、平铺无层级菜单或经 LLM/Vision 语义展开的别名父菜单且请求父菜单不存在于页面时放行）。`automation_flow.py::upgrade_batch` 默认翻页策略不再限定 `tag: "button"`，兼容 `a`/`li`/`div`/`span` 与链接角色。
- 旧系统适配收敛于 `target_mcp_wrapper.cjs`：`clickInSameOriginFrame` 逐跳验证最多 4 层同源 frame / frameset 祖先链与逐跳坐标命中，跨授权边界 0 动作；`extractVisibleTable` 过滤纯布局外壳表、仅在提供显式 `expectedHeaders` 时识别纯 `<td>` 表头（避免静默丢弃首行真实数据）、支持 2–3 行合并表头并保留父级路径（不可消歧重名列拒算）；`parseSnapshotJson` 与网络环观察、快照采集、普通分页统一消费原始字节并严格校验 `utf-8`/`gbk`/`gb18030`，拒绝冲突/错误/不支持编码、损坏字节与无原始字节的已解码字符串（禁止盲猜轮试）。
- 能力组 B（B01～B15、X05～X07）完整验证证据与进入第四轮 C 组交接见 [B 组实施记录](../../../features/F_20261228_0530_workbench-automation-group-b.md)。

## 编号、接口、交互与虚拟列表分页边界（C-1～C-3）

- 跨端共享分页状态机 `classify_page_transition`（`automation_runner.py`）与 `classifyPageTransition`（`target_mcp_wrapper.cjs`）受同一组向量（`tests/fixtures/genesis_workbench/pagination_cases.json`）约束，统一判定起点页（`COLLECTION_START_REQUIRED`）、页码先变等待与两次稳定采样、页码循环/跳页（`COLLECTION_PAGE_GAP`）、重复键（`COLLECTION_DUPLICATE_KEY`）、旧查询代次拦截（`STALE_QUERY_RESPONSE`）与查询条件漂移（`COLLECTION_SCOPE_MISMATCH`）。
- 编号与接口分页（C-1）：全量表循环及 `collectObservedPages` 首次打开非第 1 页时立即以 `COLLECTION_START_REQUIRED` 停机（0 写入、0 点击）；`validate_selection_scope` 核对勾选键集、界面声明总数与获准清单，阻断“只选当前页却宣称全选”越权提交（X11）；`extractVisibleTable` 排除显式合计行（X10）；GET offset / 零基页 / cursor 循环 / 快照总量漂移由 `scanOrdinary` 与 `captureOrdinaryPages` 校验，非法后继零派发；动态缩表复用 A-3 冻结清单与只读回查，批准外新增记录零触碰；断点/损坏账本与悬空 `dispatching` 均阻断自动续写。
- 交互分页（C-2）：普通 MCP 工具调用 `workbench_collect_paginated_table` 默认关闭交互翻页，并在 MCP 入口强制剥离不可信参数中的 `allow_interactive_pager`、`interactive_pager_policy`、`jsp_pager_contract`、`allow_incremental_collect`、`incremental_mode`，未授权点击恒为 0（返回 `REQUIRES_HUMAN_CONFIRMATION`）。仅当宿主显式授权时进入 `advanceInteractivePager`：`spa_icon_pager` 拒绝表单提交/POST，`jsp_bound_pager` 额外校验唯一 `form_selector` 与 `allowed_action`；均拒绝高风险动作文案与原生确认弹窗、执行即时元素命中复核、最多派发 1 次，超时或未知效果永不重发；同网址子 frame 替换由 `framenavigated` 实时侦测并释放旧句柄（`WORKBENCH_PAGE_CHANGED`）。
- 增量与虚拟列表（C-3）：独立分支 `collectIncrementalList` 默认关闭（未授权返回 `REQUIRES_HUMAN_CONFIRMATION`，0 点击/滚动）；`load_more` 原子复核命中点击并校验原有前缀严格不变（整表替换立刻以 `INCREMENTAL_PREFIX_REPLACED` 阻断）；`infinite_scroll` 校验重叠锚点且缺终点证明时返回 `status: 'unknown', reason: 'INFINITE_SCROLL_END_UNVERIFIED'`（绝不发布全量）。虚拟表格 `extractAriaGrid` / `collectVirtualGrid` 忽略固定列克隆、对无表单控件单元格剥离倒计时计时器（保留真实业务状态变化与敏感控件拦截）、缺少可核验 `aria-rowindex` / `aria-rowcount` 时拒绝 `VIRTUAL_INDEX_UNVERIFIED`、变高行跳空时在同一快照内最多执行 3 次有界折半锚点回退补读（真实缺口仍判 `COLLECTION_PAGE_GAP`）。所有非 `snapshot_v1` DOM/虚拟/增量遍历均保持非完备覆盖口径，绝不伪造快照完备。
- 能力组 C（C01～C16、X09～X11）分包验收证据、暂缓能力拒绝证据及进入第五轮 D-1 → D-2 → E-1 交接见 [C 组实施记录](../../../features/F_20261228_0546_workbench-automation-group-c.md)。

## 来源资格、受控导出与采购订单联合核对（D-1～D-2、E-1）

- 来源资格判定与排序（D-1）：`task_planning.py::resolve_source_candidates` 先筛除不合格来源（权限不足、范围不符 `SCOPE_MISMATCH`、对象不符 `OBJECT_MISMATCH`、字典源、过期源 `STALE_SOURCE`、`page_tap` 页面自报响应、无已观察完整页链的 `POST`、全量下的 `observationOnly` 或缺少 `fetch_paginated`、缺必需字段），再按复用同口径集 → 正式授权接口/MCP 快照 → 原生导出 → 授权网络接口 → DOM → 截图/OCR 排序；无合格来源时返回 `clarify_or_stop`（错误源采集为 0）。`try_select_tab_source_deterministically` 与 `select_tab_source` 同步落地负向过滤，全量权限不足时直接返回受限提示，不再静默降级 `all_pages=False`；`match_live_api_for_recipe` 在字段漂移时保持旧配方不可变。`table_ingest.py::import_table` 保持前导零、支持排除显式合计行、对少于声明总量的文件标记 `truncated=True` 与 `EXPORT_TRUNCATED`，非快照文件保持 `FILE_SCOPE_ONLY` / `partial` 保守口径。
- 受控导出与附件回执（D-2）：`table_ingest.py::DownloadBinding`、`DownloadReceiptRegistry` 与 `bind_and_verify_export` 默认失败关闭（`export_authorized=False` -> `EXPORT_NOT_AUTHORIZED`）；已授权导出逐项校验绑定 ID、防重复到达（`EXPORT_DUPLICATE_ARRIVAL`）、下载完成态（阻断取消/失败/进行中）、页签与规范 origin、`query_digest`、文件修改时间早于触发时间的同名旧文件（`EXPORT_STALE_FILE`）、全量下的仅当前页导出（`EXPORT_CURRENT_PAGE_ONLY`）、受控路径/可执行后缀及截断标记。`UnifiedAutomationRunner` 通过服务端 `authorized_export_steps`（默认空集）控制受控 `browser.download`，不采信流程步骤自声明。`verify_upload_attachment_receipt` 要求受控路径、非空文件、单号一致、服务端 `attachment_id` 与 `parse_status == "parsed"`，100% 传输但解析失败绝不判完成（X12）。
- 采购订单应付与实付差异联合核对（E-1）：`reconciliation.py` 提供 `purchase.payment_difference` 专用确定性核算链路：`resolve_purchase_diff_slots` 冻结已确认月份（跨月不重算）、唯一口径 0 追问、多候选只问缺项并提供手动指定选项、用户否决保留已确认槽位并递增 `spec_revision` 失效下游；`verify_user_constraints` 审计原话约束不遗漏；`normalize_join_keys` 白名单前缀剥离并保留前导零、检出同侧碰撞与缺强制前缀；`convert_amount_exact` 精确 `Decimal` 换算（元/分/万元）并拒绝超精度静默四舍五入（`PRECISION_EXCEEDED`，X08）；`reconcile_purchase_payment_difference` 核验双源覆盖态与采集时点（缺时间戳 `CAPTURE_TIME_MISSING`、超容差 `CAPTURE_TIME_DRIFT`）、隔离未知状态/非法金额/重复键/混币种、一对多先聚合后核对并保持金额守恒与原始行追溯，所有异常项与未闭合对账均严禁进入 `prefill_eligible_rows`。
- 第五轮（D01～D04、X12、E01～E06、E10～E11、E13、X08）分包验收证据与进入第六轮 D-3 交接见 [第五轮实施记录](../../../features/F_20261228_0556_workbench-automation-round5-d1-d2-e1.md)。

## 失败证据规范化、共享预算、防循环与受控恢复（D-3）

- 失败证据分类（`recovery_policy.py::classify_failure_evidence` 与 `mcp_executor.py::_classify_mcp_error`）：严格按已派发写入优先 → 宿主授权结论 → 安全门禁（CAPTCHA/SSO/MFA/电子签章，X13）→ 结构化 HTTP 状态 → 目标绑定/动作回执 → 净化错误文本的优先级分类。彻底消除 `#order401` / `login_time` 误判登录，精准区分真实 HTTP 401（`auth_expired`）、真实 HTTP 403（`permission_denied`）与断线（`transport_disconnected`）。
- 共享任务预算与防循环（`RecoveryBudget`、`ActionLoopGuard`）：临界区内原子预占配额并完整记账，主任务与委派并发争抢最后 1 次模型额度最多授予 1 次，超时/非法输出/取消均不回退或重置配额；休眠或延迟跨过 `deadline_monotonic` 后拒绝一切积压补发（X15）。宿主防循环剥离随机 `ref` 与时间戳，连续无进展 3 次提示、5 次阻断（`STAGNATION_LIMIT_REACHED`），A→B→A→B 振荡立即阻断（`OSCILLATION_DETECTED`），合法连续推进 0 误杀；正常确定性分页模型调用恒为 0。
- 受控恢复决策与模型输出校验（`choose_recovery`、`validate_recovery_proposal`、`diff_incremental_feedback`、`summarize_tool_payload_safely`）：已派发或派发不明的写入仅允许只读回查（权限丢失则保持未知），绝不自动重提（D09）；视觉外发禁令（`vision_egress_allowed=False`）或无视觉端点时截图调用为 0 且禁止静默切换供应商（D07）；安全门禁强制人工且禁截图（X13）；模型输出仅接受 `select/expand/abstain/ask_user` 并强制校验候选白名单、代次一致、非危险目标、预期效果一致、对象边界、有效 URL 引用及提示词注入拦截（D06/D13/D14/X14）；增量反馈按 `(doc, frame, dialog, role, text)` 计数对比，新弹层相同报错不误去重；工具摘要先保状态/失败数/覆盖等级再裁预览并剥离原始游标与敏感键（D15）。
- `automation_runner.py::resolve_heal` 同步加固 D10：用户自愈确认仅对当前 `run_id` 生效，运行已取消（`WORKBENCH_RUN_ABORTED`）、自愈建议过期（`WORKBENCH_HEAL_EXPIRED`）或跨账号（`WORKBENCH_PERMISSION_CHANGED`）一律拒绝；`build_run_receipt` 按运行态真实统计 `llm_calls`。
- 第六轮（D05～D15、X13～X15）验收证据与进入第七轮 E-2 交接见 [第六轮实施记录](../../../features/F_20261228_0602_workbench-automation-round6-d3.md)。

## 跨系统 OA 草稿预填与人工复核（E-2）

- `resume_ticket.py::build_oa_draft_prefill_plan` 仅从 E-1 已通过完整核验的 `prefill_eligible_rows` 生成 OA 草稿计划，前置校验全部来源属于授权应用集（`WORKBENCH_SOURCE_NOT_AUTHORIZED`，E07）、复用 `check_cross_app_write_boundary` 阻止企业数据流入个人自建应用，并逐字段保留来源引用、原始行追溯、转换规则、目标应用/页签/文档代次、原始值、建议值与 `pending_review` 状态；异常项与未匹配项计入 `excluded_review_count` 绝不进入预填；默认 `user_action_cap="draft_only"` 且 `submit_authorized=False`，禁止自动正式提交（E09）。
- `resume_ticket.py::execute_oa_draft_prefill` 在每次写入前验证窗口焦点与视口/DPI（失焦或缩放变化即以 `COORDINATE_CONTEXT_INVALIDATED` 作废旧坐标，X16）、`fill_guard` 与 `doc_generation`（重建阻断 `FORM_CONTEXT_REBUILT`，E08）、同名控件唯一性（`AMBIGUOUS_FORM_FIELD`）、恢复前先读实时值跳过手工修改字段（`skipped_user_modified`，严禁覆盖，E08）、无回读控件仅出人工区域提示（`manual_region_hint`，X16）；逐项防御级联过期查询（`STALE_CASCADE_RESULT`）、同名异 ID 人员（`AMBIGUOUS_PERSON_ID`）、级联刷新回滚（`CASCADE_VALUE_ROLLBACK`，E12）、截断远程下拉（`REMOTE_DROPDOWN_INCOMPLETE`）、空多选搜索框防误清、日期日月歧义（`DATE_FORMAT_AMBIGUOUS`）、月末自动修正（`DATE_AUTO_CORRECTED`）与表格行内编辑换行（`INLINE_EDIT_ROW_CHANGED`，E14）。
- 默认未提交时输出明确摘要（如“已预填 1 条，未提交。另有 2 条记录需要核对。”），严禁伪造“已创建单据”；仅在满足 A 组放行并显式授权提交时最多派发一次，响应超时转 `unknown_outcome + verify_readonly` 绝不重发。跨账号恢复与旧票据二次复用由 `CrossTabResumeStore.consume` 原子拒绝且零数据泄露（E07）。
- 第七轮（E07～E09、E12、E14、X16 及第 13.1 节完整业务链）验收证据与第 1～7 轮收口状态见 [第七轮实施记录](../../../features/F_20261228_0606_workbench-automation-round7-e2.md)。

## 经验复用、参数化守卫与版本隔离（F-1）

- 导航记忆（`navigation/memory.py::NavMemoryStore`）：严格按 `(owner_key, app_id)` SHA-256 隔离（跨租户/跨应用零命中），用户否决标签持久屏蔽不再推荐（F04）；`record_landing_failure` 区分真实结构漂移（`failure_kind="drift"`，连续 2 次淘汰坏缓存）与临时故障（`transient_loading`、`permission_denied`、`timeout`、`auth_expired`，绝不永久删除有效旧映射，F05）。
- 参数化保存守卫（`automation_flow.py::validate_reusable_parameterization`）：保存可复用配方或修订前拦截具体业务单号字面量（`LITERAL_BUSINESS_ID_FORBIDDEN`）、临时前端节点 ID（`EPHEMERAL_NODE_ID_FORBIDDEN`）、带查询参数 URL（`PARAMETERIZED_URL_REQUIRED`）、静态 `nth-child`/无显式排序规则的“最新一条/第 N 条”位置（`STATIC_POSITION_FORBIDDEN`）以及未参数化的个人姓名等字面量（`UNDECLARED_LITERAL_FORBIDDEN`），仅接受参数模板（`{{param}}`）与带显式 `sort_by` 规则的动态位置意图（F06）。
- 临时修复与正式修订隔离（`automation_runner.py`、`automation_flow.py`、`automation_safety.py`）：同版本确定性回放模型调用恒为 0（F01）；`resolve_heal` 确认的临时修复仅存运行态 `healed_targets`，正式流程 `definition_digest` 不变（F02）；`apply_automation_revision` 产生新修订后，旧版本的试跑证据、确认令牌、字段规则与写契约均无法沿用到新版本，切回旧版本亦拒收新版本令牌，且编辑草稿绝不消除旧版本运行账本中的未决写入 `unknown_outcome`（F03、F07）。
- 条件工作包 F-1（F01～F07）验收证据见 [F-1 实施记录](../../../features/F_20261228_0611_workbench-automation-f1.md)。

## 只读经验草稿与发布

仅接受用户选定的成功正式读取，单页 1 至 8 个必填行外文本字段，精确受信来源和静态页面路径。来源运行须在 24 小时内，授权、当前版本、单条抽取文件摘要、真实宿主回执均有效。候选重建通用字段和目标，保留来源编号、版本、路径和元素结构。原始值、用户标签、截图、登录信息和模型内容不进入候选。

`policy.experience` 绑定来源运行及源草稿版本，`verified_experience` 进入定义锁。候选只允许修改已有字段的定位器。编辑新版本清除发布，普通 AI 开关和恢复旧版本不能启用。回归使用 `dry_run`，启动前替换本任务最近回归记录，核验两次读取的路径、节点、结构和非空文本一致。发布需要最近十分钟内成功的同版本回归和明确复核。已经启用时须先撤销再试验。

多字段创建时通过 `match_field` 选择源字段。单字段无输入。多字段只接受 `inputs.match_text`，长度 1 至 120，首尾无空白，逐字匹配目标读数。AI 调用须取当前用户完整请求或其中唯一一段引号内文本。运行参数不写入草稿或运行参数快照。每次读取须返回全部必填字段、互异节点和一致的路径、结构、内容。两次读取间的节点替换也阻断交付。全部通过后才写一条完整结果。编辑和回归沿用版本和发布指针保护。[多字段实施记录](../../../features/F_20270102_1838_workbench-multi-field-experience.md)

`POST /task-drafts/automation/experience/{action}/{key}` 以 `expected_edit_version` 检查并发修改。创建使用 `create` 和来源运行号，发布与撤销使用 `publish` 或 `revoke` 和候选草稿号。发布额外传递 `reviewed=true` 与 `regression_run_id`。发布指针保存到同一任务头，每次启用建立新标识。发现和运行重验源草稿、当前授权和启用标识。撤销阻断后续自动读取，已完成的文件仍受原访问权限约束。[实施记录](../../../features/F_20270102_1211_workbench-experience.md)

## 运行时主链路接线边界（D-2 / D-3 / E-1～E-2 / F-1）

- **D-2 Electron 下载绑定与公开 Runner 入口**：`workbench_views.cjs` 在 `owned()` 租约保护下暴露 `beginControlledDownload` / `consumeControlledDownload` 并升级 `recordDownload(contents, item)`（`main.cjs` 注册 `/automation/download-begin`、`/automation/download-consume` 与 `will-download` 传入 `item`），在 `will-download` 阶段即阻断并 `cancel()` 错域（`EXPORT_ORIGIN_MISMATCH`）、可执行后缀（`FORBIDDEN_FILE_TYPE`）、路径逃逸（`EXPORT_PATH_OUTSIDE_ROOT`）与重复到达，按 `${bindingId}_<safeName>` 隔离落盘并在 `releaseAutomation` 释放租约时清理残留绑定；`UnifiedAutomationRunner.execute` 对纯受控导出流程（`_collect_controlled_export_step_ids`）在派发前强制校验服务端 `authorized_export_steps`、`expected_origin` 与 `export_session_dir`，未授权 0 点击拒绝，已授权走 `begin -> exec_step -> consume(含 EXPORT_PENDING 轮询与重复到达拒绝) -> table_ingest.bind_and_verify_export`。
- **D-3 宿主机防循环与工具摘要裁剪**：`WorkbenchTurnEventCollector` 持有回合级 `recovery_budget` 与 `loop_guard`；`WorkbenchBrowserPool.call_tool` 按 `(tab_id, tool_name, intent_sig)` 追踪逻辑动作进展（剥离随机 `ref`/`ts`），连续失败或同一逻辑动作结果停滞达 5 次阻断该动作（`STAGNATION_LIMIT_REACHED`，不锁死换目标后的合法点击），A→B→A→B 振荡立即阻断（`OSCILLATION_DETECTED`）；`runtime_bridge._summarize_tool_result` 对含列表/覆盖度/敏感游标或超 900 字符的结构化 JSON 经 `summarize_tool_payload_safely` 剥离游标与密钥并保留状态、失败数、覆盖等级与短消息，小体量正常响应不丢失提示文案。
- **E-1 / E-2 跨系统编排与前端草稿复核卡片**：`multi_source.prepare_reconciled_oa_draft` 串联 `reconcile_purchase_payment_difference` → `can_certify_full` 门控（未闭合 0 次表单采集）→ `prepare_fill_target` → `build_oa_draft_prefill_plan`（默认 `user_action_cap="draft_only"`、`submit_authorized=False`）；前端 `automationAdmission.ts::parseOaDraftPrefillReview` 与 `TaskDraftCards.tsx::OaDraftPrefillReviewCard`（配对 `workbenchPrefill.*` 中英词条）直通后端计划与执行回执，展示来源、转换、原值/建议值/回读值、隔离异常数，未获正式提交外部确认前绝不展示为已提交。
- **F-1 保存路径参数化守卫**：`automation_flow.py::apply_automation_revision`（`update_target` / `upgrade_batch` 策略列表）与 `observed_recipes.py::ObservedRecipeStore.save`（`nav_fingerprint`、`menu_path` 静态位置词、`exclusions` 字面业务单号）在持久化前强制执行 `validate_reusable_parameterization`，拦截临时节点 ID、静态位置与具体单号。
- 4 项运行时接线与 `/review-fix-rereview` 两轮闭环记录见 [运行时主链路接线实施记录](../../../features/F_20261228_0822_workbench-automation-runtime-wirings.md)。

## 轻量 RPA 原稿保护、无损导入与连续编组边界（1A：G5-01/05～07/09～11）

- **示教原稿与同名重编冲突（G5-01、G5-11）**：`task_drafts.py::DraftStore.compile_teaching_note` 在任务写锁内校验现有 `head["current"]`；仅当未修订初稿（`revision == 1`）与新编译结果在来源示教、名称、编译模式、定义摘要与目录完全一致时幂等返回已有草稿，其余同名编译一律抛 `409 WORKBENCH_COMPILE_NAME_CONFLICT`（透传 `detail_key: workbenchTeaching.compileNameConflict`），绝不将已编辑草稿（r2+）退回 r1，且全程不触碰原始 `.note` 文件或整份删除入口。
- **CSV / XLSX 无损表头与最小列身份（G5-05、G5-06）**：`automation_dataset.py::_build_unique_headers_and_columns` 先预留全部原生非空规范化表头（≤ 64 字符），再为重复列与空表头挑选未占用唯一后缀键（截断时为后缀留位并重新判重），同步落盘 1-based `columns`（`source_index`、`col_letter`、`raw_header`、`normalized_header`、`storage_key`、`duplicate_header`、`truncated_header`、`empty_header`）、`columns_digest` 与 `rows_sha256`（先写行文件、后写元数据作为发布点）；超 80 列、数据行超出表头含非空值（`WORKBENCH_DATASET_TOO_WIDE`）、XLSX 解压超 100 MiB（`WORKBENCH_DATASET_TOO_LARGE`）或旧元数据含重复键（`WORKBENCH_DATASET_INVALID`）一律拒绝。
- **确定性列映射与必选业务键（G5-07）**：`automationAdmission.ts::suggestDatasetColumnMapping` 与 `AutomationBatchModal.tsx` 仅在非重名精确唯一匹配时预选，取消包含关系与位置下标兜底，取消默认取首列作业务键；重名列选项附带列字母（如 `（B 列）`）；缺失业务键在提交前与服务端 `_batch_rows` 双重阻断（0 写入）。
- **连续步骤编组与只读预览协议（G5-09、G5-10）**：`automation_flow.py::_select_contiguous_top_level_steps` 同时约束 `upgrade_batch` 与 `upgrade_dataset_batch`：显式空数组（`empty_step_selection`）、重复 ID（`duplicate_step_selection`）、非顶层/未知 ID（`invalid_step_selection`）、嵌套循环（`nested_loop_forbidden`）及非连续选区如 `[step_1, step_3]`（`non_contiguous_step_selection`）均拒绝且不改动当前草稿；`AutomationRevisionRequest.preview_only=True` 在内存中校验并返回 `loop_step_ids`、`outside_step_ids`、`formal_write_eligible`（零落盘）；合法局部循环可保存但仍受 `_batch` 单循环正式写准入约束。
- 1A 轮完整实施与验收证据见 [1A 实施记录](../../../features/F_20261228_1033_workbench-rpa-1a-draft-dataset-grouping.md)。

## 操作核验、版本与状态隔离、依赖绑定及 JSONL 完整性（1B、2A～2C）

- **等待状态拆分与旧查询误用防护（1B：G1-04/15/20、G4-05/10）**：`workbench_automation_dom.cjs` 新增 `isElementTrulyHidden`（64 层祖先隐藏检查），将 `browser.wait_for` 严格拆分为 `visible`、`hidden`（已隐藏仍连接或已移除，父范围丢失 `scope_missing` 绝不通过）与 `detached`（仅彻底脱离文档通过），并以隔离世界 `actionCorrelationId` + `trackContainerStrategies` 跟踪实例（弹窗改名仍可见不误判关闭，跨文档重载返 `instance_unknown`）。`observed_recipes.py`（`match_live_api_for_recipe`、`select_fresh_recipe_api_after_navigation`、`check_recipe_execution_permissions`）与 `runtime_bridge.py` 消除导航前旧候选回退与旧非空响应偏好，缺可信零条证据返 `query_result_unverified`，撤权或缺少 `guided_auto + fetch_paginated` 全量权限时显式阻断且零降级。详见 [1B 实施记录](../../../features/F_20261228_1043_workbench-rpa-1b-wait-and-query-guard.md)。
- **运行版本、试跑隔离与私有投影（2A：G5-17、G2-26 隔离部分）**：`run_state.py::is_workbench_automation_run` 与 `genesis_automation/router.py` 阻断通用 `/runs` 列表/详情/续跑对新旧应用助理运行的访问（403 `WORKBENCH_RUNTIME_REQUIRED`）；`runtime_bridge.py` 新增 `GET /task-drafts/automation/runs/{run_id}`（`dev_server.py` 同步放行，`Cache-Control: no-store`，跨账号 403），通过 `project_run_receipt(..., audience="operator_card" | "summary")` 剥离私有 `strategies`/`write_manifest`/`healed_targets`（`summary` 亦剥离 `ticket`）。`TrialEvidenceStore` 与 `ConfirmationTokenStore` 按 `(definition_digest, draft_id, revision, binding_digest)` 隔离同摘要不同修订；`_prior_confirmed` 仅放行可确证的 `admission_category == "strict_readonly"` 且零账本派发历史，无清单旧交互记录继续阻断。详见 [2A 实施记录](../../../features/F_20261228_1055_workbench-rpa-2a-version-and-state-isolation.md)。
- **参数依赖分析与动态数据绑定（2B：G5-02～04/08/14～15/18）**：`automation_dependencies.py::analyze_automation_dependencies` 统一递归分析步骤、循环、`flow.if`（`then`/`else`）、条件（`when`/`filter`/`post_assert`）与 `data.extract_fields` 生产者，检出悬空变量/输入/目标/列引用并阻断发布；仅自动清理前序受信任文档中标记 `origin == "compiler_generated"` 且无显式契约、零引用的参数，保留用户自定义与旧版未知来源参数并提示；草稿描述、预览、助理目录、提案校验与前端 `TaskMaintenance.tsx` 共享 `effective_inputs` 单一清单，旧提案遇流程修订返 `409 WORKBENCH_PROPOSAL_STALE`。`DatasetBindingSpec` 与 `_load_and_validate_dataset_rows` 统一约束 `dry_run`/`preflight`/`execute`：禁止替换或覆盖固定 `ds_*` 来源、禁止试跑伪造业务键；`runtime_upload` 强制校验 1-based 列序号、`columns_digest`、`draft_id` 与服务端重算 `binding_digest` 并纳入令牌与试跑证据。详见 [2B 实施记录](../../../features/F_20261228_1106_workbench-rpa-2b-deps-and-dynamic-binding.md)。
- **JSONL 严格读取与续跑准入前移（2C：G2-14～17、G2-27）**：`jsonl_integrity.py::read_jsonl_strict` 以二进制 LF 边界逐行严格 UTF-8 解码与 JSON 解析（兼容 CRLF，字符串内 U+2028/U+2029 不拆行），精确区分 `tail_incomplete`（截断 JSON/UTF-8）、`invalid_utf8`、`invalid_json`、`invalid_record`、`sequence_mismatch`、`missing_trailing_lf`、`content_conflict` 且永不修改原件；`RowLedger` 仅在整份校验通过且具备终止 LF 时于独占锁内收敛悬空 `dispatching`；`_validate_resume_preconditions` 前移至 `preflight` 与 `execute` 消费新确认令牌之前，同步校验归属、状态（拒 `waiting_heal`/`running`/`completed`/`failed`）、修订/输入/数据集/绑定一致、两份 JSONL 完整性与检查点领先，不合格请求零新令牌消耗、已消费 `request_id` 仍走 `replay_only`；导出接口拦截活动写入（`409 WORKBENCH_RUN_BUSY`）并拒绝损坏或冲突抽取文件；会话 `turns.jsonl` 保持独立未改。详见 [2C 实施记录](../../../features/F_20261228_1114_workbench-rpa-2c-jsonl-and-resume-admission.md)。
- **操作回执、按字段限域提取与无损导出（3A：G1-01～03/05～06/10～14/18～19/21）**：`extraction_contract.py` 统一 `StepObservation`、`FieldReading`（区分真实 `"0"`/`0`/`"false"`/`""` 与 `missing`/`ambiguous`/`scope_missing`/`not_a_number`/`redacted`/`restricted`/`truncated`）、每字段显式作用域解析（`resolve_target_scope_payload`）、严格回执键集分区校验（`validate_extract_receipt`）及导出表头消歧（`disambiguate_export_headers`）。`network_idle` 在 DOM、单步与整跑均立即失败关闭（`WAIT_NETWORK_IDLE_UNVERIFIABLE`）；`data.extract_fields` 进入即清旧变量防跨行泄漏、单步与整跑共享按字段限域与 `actionCorrelationId`、异常协议回执零写盘/零发布/零自愈卡、单缺必需字段自愈严格继承该字段作用域（不跨行生成候选）；修订入口支持 `required_aliases`（同步锁定 `feature:extract_required_aliases`）并拒绝 >20 项及步内/跨步重名别名（保留旧定义 ≤30 兼容）；`extracted.jsonl` 升级 v2 按 `(step_id, alias)` 无损落盘（先 `flush + fsync` 后发布变量），`export_extracted_xlsx` 支持同名「状态」来源消歧、元数据与公式避让、v1/v2 混合分表及「缺失与异常说明」工作表；前端 `InsertExtractModal` 增加「必须匹配该字段」选项并同步中英词条。详见 [3A 实施记录](../../../features/F_20261228_1132_workbench-rpa-3a-receipts-scope-and-export.md)。
- **多点命中双层遮罩、失败分流与共享预算（3B：G1-07～09/16～17、G2-01～04/10～11/18～19/30）**：`workbench_automation_dom.cjs` 将 `setExecutionMaskDom` 宿主遮罩节点与代次登记为隔离世界 `globalThis.__workpalTrustedMask`，`probeClickableHitTest` 与点击/下拉选项派发仅跳过该可信节点引用（拒绝同 ID 伪造遮罩、拒绝全受阻中心点兜底），在 `actionWaitMs` 预算内等待短暂业务加载层，业务弹窗/全裁剪立即停止并标明 `observed.dispatch = 'not_dispatched'`；`recovery_policy.py` 与 `browser_pool.py` 补齐 Electron DOM 短码映射、`RecoveryBudget.create_shared_child` 共享配额与跨重启已用计数持久化及按 `(business_object, query_digest)` 隔离的周期 3（ABC）防循环；`automation_runner.py` 接入 `classify_failure_evidence` / `choose_recovery`（显式零模型零视觉、最多 2 次只读重试），缺失 `dispatch` 的潜在写入按 `write_unknown` 阻断，存在未决写入或悬空 `dispatching` 时在产生与投影两处压制 `waiting_heal` / `active_heal`。详见 [3B 实施记录](../../../features/F_20261228_1150_workbench-rpa-3b-reachability-loop-and-recovery.md)。
- **候选确认协议、文档代次重验与另存解耦（3C：G2-05～09/12～13/26/30）**：`workbench_views.cjs` 维护与临时租约分离的 `documentKey`（同页重取租约不变、同 URL 重载或宿主重启变化）；`workbench_automation_dom.cjs` 过滤遮挡/禁用候选并新增零派发只读 `browser.verify_candidate`；`heal_protocol.py` 与 `automation_runner.py` 签发含 UTC 截止时间、`failure_batch_id` 与每批唯一 `candidate_id` 的 `active_heal`，`ConfirmHealRequest` 拒绝仅凭下标确认或无关另存字段，`resolve_heal` 统一锁序校验旧票据/到期/文档变更/实时只读复核并按 `(step_id, definition_digest, revision, scope_digest, row_key_hash)` 绑定临时策略（零业务派发），支持 `action="reobserve"`（含过期后凭 `failure_batch_id` 重新观察并扣只读预算）；`runtime_bridge.py` 移除 `sync_run_digest`（原运行摘要不变）、在运行锁释放后独立另存单一引用可参数化目标，另存冲突/失败返 HTTP 200 与 `draft_save: "conflict" | "failed"` 并保留已确认临时策略，全部 HTTP 出口剥离私有 `strategies`。详见 [3C 实施记录](../../../features/F_20261228_1202_workbench-rpa-3c-heal-confirm-and-save-decoupling.md)。
- **受限父链历史、完整账本异常归并与恢复为新版本（3D：G2-22～25/28～29、G5-12～13/16）**：`automation_history.py`、`task_drafts.py` 与 `automation_flow.py` 在不可变文档内记录 `edit_meta`（`parent_draft_id`、`action`、`restored_from_draft_id`），通过 `GET /task-drafts/automation/{draft_id}/history` 与 `GET .../revisions/{target_draft_id}` 仅沿内容键可验证父链提供只读历史（拒绝孤立文件与执行授权），新增 `action="restore_revision"` 将历史执行内容合入全新修订 `current + 1`（保留当前身份/示教/权限、校验数据集有效、先 `_store` 读核再 `commit_head`，同摘要新修订不继承旧试跑或令牌）；`GET /task-drafts/automation/runs/{run_id}/ledger` 持执行锁拍取一致性快照后锁外分页（`all`/`issues`/`pending`、分类计数、绑定快照与视图的游标、101 条首条失败不遗漏、有效写清单按最新行先归并后筛选），`run_step_list` 与 `finalize_row_outcome` 记录叶子 `failed_step_id`/`step_path`/`stage`/`error_category`/`dispatch`/`recovery`；`ResolveUnknownRowRequest` 新增必填正整数 `expected_seq` 防止旧 A 卡处置同一行新未知 B；`ledger/export` 与 `extracted/export` 同步走执行锁快照，`dev_server.py` GET 白名单精确放行上述只读路由。详见 [3D 实施记录](../../../features/F_20261228_1210_workbench-rpa-3d-history-ledger-and-restore.md)。
- **查询代次、Hash 业务路由、常用任务 v2 与交付边界（4A：G4-01～12）**：`recipe_freshness.py` 独立区分页面路由（保留 `#/orders` 等 SPA 业务 Hash、忽略 `#section-1` 锚点、拒绝未知 Hash）与 API 路径，提供结构化查询口径摘要（区分空值与裸参数、保留重复键与排序、仅脱敏非空跟踪 nonce、剔除分页参数）及单一选源函数 `select_live_api_for_recipe`（同时承接直接常用任务运行与助理代理调用，统一输出 `matched`/`verified_empty`/`pending`/`scope_unverified`/`stale`/`schema_drift`/`ambiguous_field`/`permission_denied`）；`target_mcp_wrapper.cjs` 记录请求发起 `startSeq`、`queryGeneration`（翻页不变、筛选/排序/导航递增）、`queryScopeDigest`、`initiationVerified` 与 `verifiedEmpty`，`captureApiDataset` 在调用方声明期望代次/口径时对失配、缺字段或未归属响应一律 fail-closed 返 `WORKBENCH_QUERY_SCOPE_CHANGED`；`task_planning.py::api_catalog` 剥离 `page_tap` 自报的新鲜度字段；`runtime_bridge.py::_merge_profile_api_alignments` 仅按精确 `reqId` + 代次合并、`on_target_path` 复用 `page_route_matches_recipe`、`verified_empty` 阻断假零文件与旧非空回退；`observed_recipes.py` 支持 v1/v2 共存、写前两阶段读取保护未知高版本拒绝整库覆写，并在替换更新时强制 `expected_digest` 乐观锁。详见 [4A 实施记录](../../../features/F_20261228_1228_workbench-rpa-4a-query-generation-and-recipe-v2.md)。
- **单字段澄清状态机与 320 字符关键事实优先历史摘要（4B：G3-01～11、G4-06）**：`field_clarification.py` 仅在双路计划仅单一指标槽位/角色存在同源实测列冲突时生成可区分标签的结构化澄清卡片（拒多槽/跨源/换角色/无实测列，并从 LLM Schema 剔除 `clarification` 防伪造）；`PendingClarificationStore`（`pending_clarification.json`）在会话执行锁下实施原子三步消费（`pending -> consuming -> turn_requests -> answered`），强制归属、10 分钟 UTC 过期、路由/列/查询代次复验、双窗互斥、崩溃恢复、模糊/越界保活、取消/改口径/新普通回合失效及跨入口互斥（`validate_clarification_reply_payload` 禁与导航/标签/续跑票据/试跑/常用任务/续聊/附件混用）；直接 `interpret()` 与分阶段 `bind_data_intent()` 均接入该澄清协议，有效回答零额外模型调用并还原原任务请求；`history_store.py::build_priority_history_summary` 在 320 字符内按 4 级硬优先级保序（宿主未决未知写入 > 等待选择/暂停 > 倒序最新步骤去重 > 目标背景），剥离过期/缺失文件路径并对未核验完成声明加注宿主事实警示，冷启动 ContextEngine 与回退 prompt rail 共享同一摘要且热会话不重复灌入；前端仅在活跃原会话最新未过期消息呈现可点击按钮，经 `reconcileLoadedSessionClarification` 以服务端 `pending_clarification` 为单一事实源并同步中英词条。详见 [4B 实施记录](../../../features/F_20261228_1244_workbench-rpa-4b-clarification-and-history-summary.md)。
- **受控下载生命周期、防迟到串单与 4A 查询口径绑定（独立任务 D：G2-20～21）**：生产默认保持 `authorized_export_steps = set()` 失败关闭；`workbench_views.cjs` 与 `main.cjs` 增设 `/automation/download-close` 与 `closeControlledDownloadAttempt`，在超时、取消、新绑定覆盖、导航、关 tab 或释放租约时关闭尝试并取消在途下载，迟到 `will-download` / `done` 回调绝不串入新绑定，下载先落 `.staging/<bindingId>_<safeName>` 并区分 `awaiting_event` / `downloading` / 终态；`table_ingest.py` 新增跨平台 `publish_unique_download`（优先 `os.link`、跨卷回退 `O_CREAT|O_EXCL` 独占写入 + `fsync`，永不覆盖同名原件）与支持磁盘原子持久化的 `DownloadReceiptRegistry`（跨重启防重、损坏 fail-closed 返 `EXPORT_RECEIPT_CORRUPTED`）；`bind_and_verify_export` 细分 `cancelled`/`interrupted`/`failed`/`rejected`/`pending`/未知态（`EXPORT_STATE_UNVERIFIED`），强验字节数、`query_generation` 与非占位 `query_digest`（`require_verified_query_scope` 或 `current_filter`），先 `import_table` 校验入库、通过后再无覆盖发布并标记消费，覆盖口径保持 `FILE_SCOPE_ONLY`/`partial`；`automation_runner.py` 严格区分缺省 10s 等待（受桥接与运行预算约束）与显式 0（单次轮询且 0 重点），落盘真实 `run_id`。详见 [独立任务 D 实施记录](../../../features/F_20261228_1315_workbench-rpa-task-d-controlled-download.md)。
- **用户自有流程受控导出的自动授权（方案 A）**：`runtime_bridge.py::automation_runner_for` 新增 `allow_controlled_exports` 与 `document`。仅当本次为 `guided_auto`、携带受信 `expected_origin`（经 `_verify_automation_origin` 校验）、用户从自己的账号主动运行，且流程由“严格只读步骤 + 受控导出步骤”构成时，才把该流程声明的 `controlled_export` 步骤填入本次 `runner.authorized_export_steps`，并把 `export_session_dir` 固定为 `<workspace>/automation_exports/<namespace>`。授权按每次运行临时计算，不持久化，也无需管理员白名单。`read_only`、来源缺失或越界、混合写入流程、循环内导出、`dry_run` 与 `single_step_id` 均不授权，生产默认仍是 `authorized_export_steps = set()`。纯导出流程无需 `confirm_write_batch`，混合写入流程仍须确认令牌。任务 D 的下载安全核验（同源、禁止后缀、路径约束、迟到隔离、先校验后无覆盖发布、跨重启防重、4A 查询口径）不受影响。

## 录制身份与自动化准入（C1～C7）

示教入口使用 Teaching v3。宿主确认主 frame 后才记录 `frame_origin: main`，子框架事件只产生缺口。帧编号用于片段内分组，重新编号时同时更新控件引用。原始测试属性按来源记录，`data-testid` 用 `test_id`，`data-test` 用 `attr`。作用域内的强身份缺失或冲突时停止定位。执行器和拾取高亮统一检查。非空 frame 链禁止下发。

自动化定义要求 `recording_contract: 2` 和 `recording_identity_v2` 特性锁。未决的 Enter、缺口、未知来源和缺失定位器生成 `human.pause` 复核节点。预检、单步、预演、回放、续跑和模型调用均受阻断。编辑者必须显式修订，普通暂停批量转换不处理录制复核节点。开发阶段拒绝旧契约，旧数据不迁移。详见 [C1～C4 实施记录](../../../features/F_20270102_0607_workbench-recording-identity.md)。

原生勾选使用最终 `checked`，一次标签操作归并为一次目标状态设置。复合选择只接受已核对的受控列表、唯一业务值和收起后的回读。未证明的选项及缺口阻断回放。原生下拉使用 `mode: native`，`option_by` 明确指定 `value` 或 `label`。复合选择用 `mode: custom` 和 `option_by: value`。两个入口都使用 `option_binding`。选项值来自运行输入或映射列，不保存现场值。服务端在签票前核对匹配方式及全量映射字段。录制和手工拾取共用定义与校验。单步只接受 `dry_run_matched` 和 `dispatch: not_dispatched` 作为字段或点击的定位回执。详见 [C5～C7 实施记录](../../../features/F_20270102_0703_workbench-recording-fields.md)。

有明确页码和总量的末页可以保留独立计数证据，即使指定的下一页控件已消失。采集仍须验证页序、范围、总量与键集合，末页缺少按钮不能单独证明完成。

## 参数化当前页只读复用

工作台基于当前草稿修订生成一个 `table.for_each_row`，限定 `pagination.mode=current_page`、明确业务键、`cell_compare` 输入绑定和一个行内文本抽取步骤。表格升级通过 `filter_parameter: true` 选择运行时填写，服务端分配引用。限定等于或不等于比较，值必填且不超过 120 个字符。没有有效业务键、完整字段或受信页面来源时停止。

`dry_run` 使用只读租约，按键重新定位并校验命中行。预演不落抽取文件。正式读取须提供 `preview_run_id`，核对当前草稿、定义摘要、版本、账号、应用、助理、权限、页签、来源及参数。表节点、行键、顺序、筛选值、抽取节点或结果发生变化时中止。验证通过才写出独立结果，已验证的零命中按当前页零行呈现。

单页 `read_page` 回执只含范围、行数和命中数。运行状态保留输入摘要及本次结果摘要。历史按完成时间列出当前版本最近十条成功读取，重新查看只读历史记录。导出须核对完成状态、作用域、行数和摘要。详见 [当前页实施记录](../../../features/F_20270102_0737_workbench-read-page.md)。

## 跨会话参数化分页读取

保存的草稿在本次上下文中重新检查所有者、目录、应用、助理、执行模式、授权来源和当前版本。重开需要重新预演。不得传递对话授权或把上次的读取文件作为本次输入。

- 表循环的 `pagination.mode` 可选 `read_next` 或 `read_append`。锁定 `verified_read_paging`，运行分类为 `guarded_paging`。仅允许已参数化的单表行内文本抽取，唯一键列一列。限制 1～50 页、1～5000 行。原 `current_page` 与批处理 `next_button` 的权限沿用各自契约。
- 预演只检查第 1 页。执行需协同模式、作用域相同的 `preview_run_id` 和严格布尔 `confirm_page_turns=true`。消费一次。每次翻页重新核对权限、页签、查询和表格。只允许指向该表的唯一分页按钮。执行未收到确定回执时不自动补点。停止不会撤销已发出的翻页请求。
- 替换模式拒绝旧键。追加模式保留前缀键、筛选内容与所有匹配行的目标及抽取值。只核算新增行。两次稳定观测后逐页前进，总行数、总页数与查询保持一致。仅在到达禁用末页、核对所有唯一行后完成。未完成时禁止导出。
- 分页 `read_page` 增加 `scope=read_next|read_append`、`pages`、`expected_pages`、`expected_rows`、`max_pages`、`max_rows`、`verified`。预演只展示首页行数和声明范围，`verified=false`。完成后返回本轮核对范围，历史按同一版本呈现。[分页实施与复核记录](../../../features/F_20270102_1106_workbench-verified-pagination.md)。

## 采购单受控写入与批次恢复

部署端通过 `WorkbenchExecution.register_purchase_pilot` 注册精确草稿、应用、组织、来源、路径、规则版本及 `PurchaseTarget`。当前仅支持一个数据集循环，单号与金额两列，两个本地字段和一个提交按钮。单号保留前导零，金额限正数人民币，按整数分比较。每批最多 100 行，受流程上限约束。注册前须验证唯一约束、操作号关联和编辑无自动保存。缺少注册时拒绝正式执行。

工作台服务端可通过 `WORKPAL_PURCHASE_BINDING_FILE` 和 `WORKPAL_PURCHASE_TOKEN_FILE` 加载单个受信采购授权。配置与凭据使用部署端管理的独立绝对路径。绑定限制账号、应用、助理、草稿、来源及单号前缀。授权文件缺失、内容变化或与程序注册冲突时阻断执行。读取时重新取得凭据，重发和人工处置也须匹配原绑定。字段已确认且提交调用尚未开始时撤权，记录未提交，恢复须重新预检并回读字段。调用开始后结果仍需独立核对。[部署与验收记录](../../../features/F_20270102_1300_workbench-purchase-deployment.md)。

独立查询采用 `POST /v1/purchase/verify`，只读令牌由服务端按请求获取。生产使用独立 HTTPS 来源，隔离测试允许回环不同端口。请求携带 `org`、`principal`、`grant`、`nonce`、`id` 和 `op`。响应回显组织、主体、授权版本及随机请求号，并提供 `contract=purchase.v1`、`unique_key=org,id`、`field_effect=local`、`can_read` 和 `can_write`。两号为空时注册要求 `ready` 与人民币。写前按单号查询，要求可写及 `absent`。核对按操作号查询，要求可读、有效回执和一致的单号、金额与币种。拒绝须明确 `no_effect=true`。凭据不进入草稿、账本或页面。

预检和执行核对整批映射、授权及原始数据，逐行编辑前及点击前再次检查业务键和查询版本。字段编辑后的写前核验失败时停止点击，保留字段回读要求。派发记录先于字段编辑持久化。宿主校验组织、币种、页面、操作号控件、字段回读及提交按钮。查询按组织与单号或操作号返回状态、版本及凭据，提交成功须核实同一操作号、业务键和金额。缺席、查询失败或证据冲突均不能授权重试。

中断后重发原请求或续跑预检，在写锁和运行锁内核对原始清单及流水，悬空派发转为待人工核对。核对需匹配最新行序号和独立凭据。确认成功后重验已完成项，只对原范围内剩余行重新签票。重新写入须取得独占页签。已明确拒绝的操作才可按原账本规则申请一次重试。详见[采购单试点记录](../../../features/F_20270102_1235_workbench-purchase.md)及[适配器与验收记录](../../../features/F_20270102_1249_workbench-purchase-target.md)。

## 人工检查点与历史批次

`history` 首页展示当前草稿与固定修订的最近十次批次或人工检查点，按命名空间、草稿、版本和定义摘要先过滤。仅返回运行号、更新时间、模式和状态。恢复入口读取独立详情和账本。事件序号与行键绑定人工核对，待核对总数按完整账本计算。详情和账本不一致时刷新后再操作。采购最后一行经独立回执核实且批准范围内全部成功时直接结束。其他续跑重新核验原始列绑定、业务状态和权限，重新确认剩余项。历史列表不提供列映射、参数或执行票据。

`manual_checkpoint` 仅允许顶层人工核验、等待和最后一个暂停后的字段读取。录制缺口和混合写入仍按原准入约束处理。用户明确完成后提交 `resume_run_id` 和当前 `checkpoint_id`，服务端在运行锁内验证原页签、来源、参数、修订、权限和当前待办步骤。跨租约核验原文档根节点及宿主观察到的账号、组织等身份信号。重载、身份变化或关闭页签时保留暂停。旧卡重复提交不能消费下一步。审批与导航选择沿用各自的会话标识和令牌。

## English summary

The first history page lists up to ten batches or manual checkpoints for the exact draft revision and namespace. The client checks the ledger snapshot against the run detail. Resolution requires the latest row sequence and independent evidence. A purchase batch closes when every approved row has succeeded. Other resumes revalidate the stored upload mapping, permissions and business results before a new confirmation of remaining rows.

Manual checkpoints allow explicit top-level verification steps, waits and field reads after the last pause. A resume must identify both the run and the current checkpoint. The server rechecks the original tab, origin, inputs, version and permissions under the run lock. A host-generated context key binds the document root and observable account and organization signals across leases. Recording gaps and mixed writes retain their admission rules.

Purchase entry requires a trusted, revision-specific registration and an independent business lookup. The HTTP adapter binds the organization, principal, grant and request nonce. A server-managed binding can restrict the account, assistant, draft, origin and order prefix. Revocation before the submit call stops dispatch and requires field readback on resume. The host checks the form identity, and the runner rechecks write access after editing and before clicking. A rejected operation needs explicit proof of no effect. The pilot validates up to 100 rows, compares positive CNY amounts in integer cents, and journals the operation before editing. A replay or resume preflight reconciles interrupted dispatches under both locks. An unknown outcome requires an exact receipt and current ledger sequence. A new approval and a fresh tab lease are required for remaining rows. Production deployment requires separate verification of the target system.


A selected read of one to eight required text fields can become a local draft. Multi-field reads require a user-selected field and an exact match_text parameter. AI calls use the entire current user request or its sole quoted value. Both reads must agree on every node, shape and value before a result is written. Publication requires explicit review and the latest successful regression for the exact revision. Automatic reuse rechecks the source revision, current grants and publication identity. Revocation blocks subsequent reads and invalidates cached calls.

A guarded table traversal requires guided mode, a new preview and explicit confirmation. It checks authorization, query identity, consecutive page numbers, row keys and final counts. Append also requires an unchanged visible prefix. Incomplete reads cannot be exported.

A parameterized current-page read requires an exact draft, a valid origin and a successful preview bound to the same account, tab and inputs. Execution checks table identity, row keys, order, target identities and values before publishing. A verified empty result is distinct from an incomplete read. History is scoped to the exact draft and exports require matching record counts and content digests.

Teaching v3 records main-frame provenance and preserves the distinction between `data-testid` and `data-test`. Automation requires recording contract 2 and the recording_identity_v2 feature lock. Native changes record the desired state once. A custom selection needs a linked list, a unique business value and verified readback. Recorded and manually picked fields use the same bindings. Preflight checks all mapped rows before a sample can be approved. Single-step field and click previews require a locator match with zero dispatch. Enter, capture gaps, uncertain provenance, and missing locators block execution until an explicit revision. Unsupported frame chains and obsolete automation definitions are rejected. A numbered final page retains independently observed totals when its next button disappears. Scope, sequence, counts and key checks still apply.

Recorded trials and full runs require separate approvals. The backend checks the exact batch again under the writer lock. A consumed ticket can only replay the original run. A trusted business verifier must confirm each outcome. Missing verification blocks writes. Single-step inspection is read-only, and proposals without durable parent admission return a preview. Table pagination dispatches next-page clicks at most once, waits for page and key-set stability with monotonic clock checks, and never reports completed on gaps, limits, missing controls, or unclosed scope. Multi-source collection enforces original scope and permissions before browser bridge calls, preventing both silent full-scope downgrade and current-page widening. All run consumers, exports, and UI surfaces share the canonical `build_run_receipt` projection and preserve explicit `0`, `false`, `null`, missing, and legacy unknown states. Shared element evidence (`workbench_element_evidence.cjs`) provides self-contained read-only observation, fragment hit-testing, strategy-conflict blocking, and prompt-injection sanitization; menu navigation rejects explicit parent-path conflicts; and legacy compatibility supports hop-verified nested same-origin frames/framesets, layout-table isolation, multi-row headers, explicit-header `<td>` tables, and strict raw-byte UTF-8/GBK/GB18030 decoding. Cross-end pagination (`classify_page_transition` / `classifyPageTransition`) enforces page-1 start checks, query-generation matching, duplicate/loop blocking, summary-row exclusion, and selection-scope verification; MCP calls strip privileged interactive/incremental flags so unauthorized clicks stay zero; authorized interactive pagers dispatch at most once without unknown-outcome retries; load-more enforces strict prefix invariance; infinite scroll without end proof reports unknown; and virtual grids require verified row indices, ignore fixed-column clones and live timers while preserving real status diffs, and use bounded anchor backtracking for variable-height rows. Source eligibility (`resolve_source_candidates`) filters wrong-scope, stale, `page_tap`, unapproved POST, and unauthorized sources before ranking; controlled export (`bind_and_verify_export`) and server-registered `authorized_export_steps` fail closed by default and reject stale same-name files, origin/query mismatches, cancelled or current-page-only downloads, truncation, duplicate arrivals, and failed attachment parses; and purchase-order reconciliation (`reconcile_purchase_payment_difference`) enforces exact `Decimal` unit conversion without silent rounding, allowlisted key normalization with leading-zero preservation and collision blocking, capture-time/coverage gating, and strict exception isolation from prefill candidates. Controlled recovery (`recovery_policy.py`, `mcp_executor.py::_classify_mcp_error`, `automation_runner.py::resolve_heal`) separates real HTTP 401/403/disconnects from `#order401`/`login_time` substrings, enforces thread-safe non-refundable shared budgets and host stagnation/oscillation guards, routes unknown writes to read-only verification only, blocks screenshots on security gates or vision egress denial without switching providers, strictly validates constrained model outputs against injection/stale-generation/out-of-bound targets, preserves modal error multiplicity and tail-failure summaries without leaking raw cursors, and rejects aborted/expired/cross-account heal confirmations. Cross-system OA draft prefill (`build_oa_draft_prefill_plan`, `execute_oa_draft_prefill`) enforces authorized sources, one-time account-bound resume tickets, form-rebuild and focus/DPI invalidation, manual-edit preservation, cascade/homonym/rollback/special-control guards, zero unapproved submits, and read-only verification on submit timeout. Experience reuse and versioning (`NavMemoryStore.record_landing_failure`, `validate_reusable_parameterization`, `apply_automation_revision`) isolate tenant/app memory, preserve valid mappings across transient loading/permission failures while evicting confirmed drift, block literal IDs/names/ephemeral selectors/query URLs/static positions, keep temporary heals separate from formal `definition_digest`, reject cross-revision trial/token reuse, and preserve prior-version `unknown_outcome` ledgers independently. Production rollout requires registered read-only business verifiers and cross-client verification.

Recorded form actions require a compatible desktop host and trusted local-edit rules. Missing rules pause the run before input. The host checks each field after dispatch and rechecks dependencies before submission. Resumed runs read back prior edits without overwriting them. Native dialogs require manual handling. Field verification alone cannot establish that the business system saved the record.

Desktop automation holds an exclusive tab lease and resolves the original business key again before dispatch. Ambiguous or stale scope stops execution. Workbench binds form reviews to the observed document and applies approvals once. Protected server-side runs use a request identifier, a per-run execution lock and an operation journal. An interrupted write stays pending until a registered business-side verifier can determine the actual outcome.
