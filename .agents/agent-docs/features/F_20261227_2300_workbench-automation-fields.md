---
id: F_20261227_2300_workbench-automation-fields
type: F
title: 应用助理浏览器自动化第一阶段 A-2 字段回读与提交复核
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-27
designs: []
design_note: 依据已确认的浏览器自动化专项设计第 4.2 和第 14.1 节，方案在 docs/workpal 下，无独立 D 编号。
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/channels/desktop/electron, jiuwenswarm/channels/web/frontend/src]
files:
  - jiuwenswarm/genesis_workbench/automation_runner.py
  - jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_views.cjs
  - jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/FlowProposalCard.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TaskDraftCards.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TeachingPanel.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TaskMaintenance.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchApi.ts
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - tests/electron/target_mcp_wrapper_policy.test.cjs
  - tests/electron/workbench_automation_a2.test.cjs
  - tests/electron/workbench_automation_a1.integration.cjs
  - tests/electron/workbench_automation_m2_m3.test.cjs
  - tests/electron/workbench_automation_m5.test.cjs
  - tests/electron/workbench_views.test.cjs
  - tests/unit_tests/genesis_workbench/test_automation_a2.py
  - tests/unit_tests/genesis_workbench/test_automation_m5_dataset_heal.py
---

# 应用助理浏览器自动化 A-2

## 实施依据与适用范围

开发前阅读[专项设计](<../../../docs/workpal/应用助理/应用助理浏览器自动化与可信执行架构优化设计_2026-12-26.md>) 第 4.2、5、14.1、16.1 节、[A-1 实施记录](F_20261227_0830_workbench-automation-ownership.md) 和 [S_05 写入契约](../specs/jiuwenswarm/genesis_workbench/S_05_write_effect_recovery.md)。比较基线为 22031bb50 加本地已有的 A-1 候选与同目录既有修改。实现沿用原流程定义、业务行核验、桌面租约、隔离执行环境和行账本。

**上线条件。** 预演可定位。正式执行和试跑的字段要求桌面 /automation/begin 返回 fieldProtocol 1，字段组预检返回 field_ready，执行返回 confirmed 和明确的派发状态。储存到服务端的录制内容、页面属性、输入参数、定位自愈均无权声明无持久化副作用。当前常规入口构造 Runner 时默认没有经业务方审核的本地字段规则，旧流程会在字段处暂停，页面可手工处理。部署前须区分自动保存、即时外发和本地编辑，用受信适配器接入；未知及自动保存路径首版关闭。人工确认的交互预填仍与录制批量流程分开。

## 实施决策与接入契约

- `automation_runner.py` 的 `field_rules` 由受信调用方按命名空间、明确来源、流程定义摘要、步骤 ID 四元组提供。仅 `effect=local` 允许输入。站点规则、已授权业务对象、字段类型和控件事件需要业务所有者核实。规则随版本和来源失效，禁止把客户端提交的字典当作受信授权。使用 M5 测试的本地表单替身只用于回归。支持 dependsOn 开始新分组。以触发事件为界，静态连续组先预检全部控件，动态组等父项稳定再观察。预演只读，单步缺少上下文时拒绝输入及关联提交。
- `workbench_automation_dom.cjs` 在 Electron 专用隔离世界、当次文档和租约内保持字段计划。选项编码、审批比较值和预览快照仅在内存使用。动作回执以 observed.dispatch、verification、reason 记录派发和生效事实。前导零保留，声明 en-US、单位及小数位数时才按十进制定点比较。原生日期时间只核对浏览器可无损表示的值。自定义下拉首版限显式关联弹层、唯一业务码和可读标签。无绑定、多选、数据不完整等拒绝自动操作。控件没有生效只能停止。
- 首版沿实际条件分支共享依赖，批次用业务键哈希隔离。发起每个后续点击时由宿主在同一次脚本内重定位，核对当前行、表单实例、弹窗、控件有效性和实际值。仅本地表单已确认的字段可以进入提交。行内缺少提交边界则停止。暂停记录步骤 ID 与行哈希，恢复只读回验已有项，拒绝覆盖人工编辑。行级未决结果由原账本核对入口处理。顶层弹窗缺少业务回查依据时阻止普通续跑。
- `workbench_views.cjs` 复用单次 fillGuard 和审批标识，损失精度的旧值展示、重复引用、选项冲突或业务标识漂移会停止。用户确认前后的自定义表单控件与文档在隔离世界重新核对。工作台 MCP 限制弹窗工具的展示和调用。桌面观察 Page.javascriptDialogOpening 和卸载拦截，人工处置后按未知结果停止，不代答、不自动续发。页面提示及主要运行入口提供中文和英文原因。
- 预检与读回使用既有 exec-step 桥，原流程结构、账本结构和运行状态枚举保持兼容。现场扩展先读 Runner 的 prepare_group、run_step_list，Electron 的 beginAutomation、runAutomationDom 和 execAutomationStepDom。对照生产策略审阅全部接入路径。未经确认的外部页面保留 A-3 放行门槛。

## 审查与验证

以候选工作区为对象执行三轮审查、修复、复测和完整复审。第一轮处理驱动证据、事件时序、审批和跨版本兼容。第二轮从草稿、对话提案、可调用任务、条件分支、单步和两种循环追踪到提交、恢复及用户回显。第三轮补查未确认字段的恢复、旧宿主协议和行内分支的作用域。以下运行结果注明证据边界。

| 级别、归属、证据 | 位置、触发条件与后果 | 修改与复核 |
| --- | --- | --- |
| [阻塞｜相关既有｜已复现] 事件成功时实际值已经回滚 | execAutomationStepDom。change 清空、定时撤销、勾选被拦、同名选项或受控组件可能误报成功 | 分开上报派发与生效，稳定回读后返回。任一依赖失效阻断提交。在受控 HTTP 页面记录动作顺序、请求次数和目标键 |
| [阻塞｜本次引入｜已复现] 已修改字段与自身的旧值冲突 | dependenciesValid 在写后仍比较本字段预览，正常处理会被拒绝；按钮的空 value 也会遮住可见下拉标签 | 编辑中暂时排除当前计划的旧值，保留其他依赖检查；按控件区分可见标签和业务编码。正例请求 1 次，错例 0 次 |
| [重要｜本次引入｜已复现] 上下文跨人工处理和批次 | Runner 恢复时重放输入，行内人工允许重试后旧引用会拦住定位修复 | 续跑重新预检，先前已确认字段仅做 verifyOnly。未决行未经核实禁止自动重派。人工明确裁决本行后释放该行待复核步骤。重跑定位漂移与批次修复成功 |
| [阻塞｜相关既有｜已证明] 审批及原生弹窗存在旁路 | executePageAction 旧调用可仅带 humanApproved，原生弹窗拒绝也可能产生请求 | 引导运行消耗一次性批准，绑定实际表单、上下文与控件。协同 MCP 工具发现和调用均阻止自动处置。监测弹窗后隔离当前租约，停止自动恢复 |
| [重要｜本次引入｜已复现] 多框架及旧版手工预填回归 | applyFillPlan 第一版校验错误排除跨框架本应匹配的项 | 执行前逐帧确认匹配集合。旧手工调用仅允许空字段，动作入口要求填表保护。跨框架、手工预填、撤销和单次消费均已复测 |
| [重要｜本次引入｜已证明] 首个字段派发后回读失败 | run_step_list 只保留已确认字段，恢复时可能覆盖人工修订 | 按已派发或派发不明记录待核对步骤。分支继承行键，仅在真正行边界检查依赖。补测回读失败后继续及旧宿主零业务动作 |

### 验收对照

| 设计条款 | 已执行的检查 | 结果和边界 |
| --- | --- | --- |
| A17、A18 | Chromium 实际事件、延迟改回、遮罩、前导零、已知金额格式与超精度、勾选取消和混合态 | 不符、未证实均无保存；已满足跳过事件，正常路径保存 1 次 |
| A19 | 同名异码、选择后改名、禁用项、旧列表、异步关闭、虚拟列表或不完整集 | 明确编码唯一时选择指定人。局部唯一、候选冲突、关联不明时无选项点击。慢联动只选 1 次 |
| A20、A22 | Python 编译文档、静态分组、flow.if 嵌套、两条数据行、旧回执、恢复和 Chromium 保存前回滚、表单替换、改记录、证据清空 | 第二行不继承第一行状态，坏行没有提交。确认后人工改值不会被恢复覆盖。测试驱动检查实际保存调用；浏览器单独断言网络请求。服务端是否真正持久化在 A-3 查证 |
| A21 | 未知规则、即时自动保存标记、模拟未决行、明确人工处置 | 未经授权输入事件为零。未开放自动保存；有权限的写前记录、回查和断网切点联合测试随 A-3 |
| A25 | MCP 协议两种应答、缺参及提示文字，Electron 协议注入 confirm、prompt、beforeunload、未知事件，Runner 遇未知恢复拦截 | 停止后续动作，不返回自动选择。真实 OS 模态框两种人工选择及业务结果核实仍需出厂实测 |
| A26 | Electron 跨代审批、同前缀不同尾部、金额变化、自定义人员同名异码、一次性审批 | 旧预览未覆盖原值，变化对照零请求；新批准正常一次，令牌复用被拒 |
| A27 | 静态组第三项丢失、父项触发挂载、依赖延迟出现 | 静态组首个字段事件 0，动态组先确认父项再定位依赖。只支持可验证的适配契约 |

### 执行记录

在仓库根目录、Windows 本机执行，运行时使用项目虚拟环境，桌面使用 Electron、Playwright 及本机 Chromium。所有业务页、审批、网络请求及业务行使用受控测试数据。

- `python -B -m pytest -q --no-cov tests/unit_tests/genesis_workbench -k "automation or callable_flow" --tb=short`。88 项通过，687 项未选中。
- `node --test --test-force-exit --test-timeout=60000 --test-skip-pattern="P5.3 real DOM recording" tests/electron/workbench_automation*.test.cjs tests/electron/workbench_views.test.cjs tests/electron/workbench_nav/workbench_nav.test.cjs tests/electron/target_mcp_wrapper_policy.test.cjs tests/electron/workbench_dom_records.test.cjs`。163 项通过。包含 A-1、A-2、M2～M5、页面预填、MCP 和导航回归。完整尝试仍有 P5.3 基线断言不一致，A-1 已在 22031bb50 独立复现，记录动作多出控件引用与标签提示。旧 DOM 桩改测缺少字段计划时不发生事件，正例移至真实 Chromium。
- 启动桌面依赖里的 Electron 运行 `tests/electron/workbench_automation_a1.integration.cjs`。沿用临时用户目录和本机回环 HTTP。真实 WebContents 复用同一页签走
  inspect → apply → review → approve，再切换到隔离世界做预检、执行和保存。断言本地 HTTP 请求次数、重复请求、调试器释放和重建租约。另用 Chromium 测试列表的单次选择和表单切换。
- 前端目录执行 `npm run test:workbench-ux-helpers`、`npm run test:workbench-history-mentions` 和 `npm run test:i18n-locales`，共 29 项通过。打包、完整 UI 实机验收、客户站点和跨系统验证仍待执行。

**放行范围。** A-2 的受控场景可进入 A-3 联验。实际客户站点的受信规则、原生对话框人工选择后的业务回查和自动保存仍需补齐。预演可用于定位，现有常规入口缺少受信规则时暂停在首个字段。

## A-3 实施顺序与交接

按专项设计第 4.3、14.1 节安排。每组以真实副作用数、原业务键与业务查询为验收依据。保留 A-1 的执行权和 A-2 的字段门槛。

1. **绑定批准对象和试跑范围**。先读 automation_safety.py、automation_flow.py、automation_dataset.py、runtime_bridge.py 及 Runner 的 execute_single_step、两种行循环。试跑作为真实写入单独授权，按不可变来源和业务行集合区分试跑、正式执行、重启与人工续跑。单步、提案和可调用流程共同检查；审批对象变化回到预演。验收 A07～A10、A24 与 X03，试跑过的已核实对象放量不重写。
2. **先记证据，再派发首个可能产生持久化的事件**。复用 run_state.py、RowLedger 和已有待核对入口。为每个业务操作稳定绑定操作号、主体、上下文版本和可查业务键。自动保存的首个输入也纳入派发边界。故障注入覆盖写前落盘失败、超时、取消、原生弹窗、宿主退出及点击后失联。写前失败派发 0 次，派发后证据不足保留待核对。验收 A21～A22、A29、A31～A35。
3. **查证与恢复**。按原键与登记的只读适配器回查，核对摘要、状态和版本，结果不明继续暂停。核对成功跳过、明确允许重试才按原授权恢复，验证未决任务重启后重发 0 次。联验 X03～X04、A-2 和原业务写入保护，至少用一套真实授权测试系统校验前后回执，再评估开放自动保存。
