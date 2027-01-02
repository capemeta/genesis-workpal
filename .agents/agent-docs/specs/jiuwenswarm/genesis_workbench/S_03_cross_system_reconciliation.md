---
id: S_03_workbench_cross_system_reconciliation
type: S
title: 工作台双系统只读核对与办公交付契约
author: caoshouling
author_email: 1046757614@qq.com
updated: 2027-01-02
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/channels/desktop/electron, jiuwenswarm/channels/web/frontend/src/genesis/workbench]
files:
  - jiuwenswarm/genesis_workbench/order_check.py
  - jiuwenswarm/genesis_workbench/automation_runner.py
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/OrderCheckResult.tsx
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/genesis_workbench/reconciliation.py
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchCollectionCard.tsx
  - jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/useWorkbenchStore.ts
---

# 工作台双系统只读核对与办公交付契约

## 浏览器目标与采集范围

- 本机个人版桌面工作台接受当前应用及用户选择引用的最多四个打开标签。协同模式还可按本轮授权打开新目标。AgentServer 对照个人及当前组织目录解析应用来源，专家 Profile 可以进一步限制来源。客户端快照地址用于页面上下文。
- `workbench_capture_visible_table` 默认读当前标签。跨标签用实际 `tab_id`，并可指定表格序号或列名。宿主在读取前后核对页面地址及来源。表头需要单行、唯一列名且无合并单元格，单次最多 2000 行、40 列。表体只展开能确定列归属的矩形合并区域，结构或控件值不确定时停止采集。
- `workbench_list_page_links` 查找目标标签已经渲染的同源链接，包括屏幕外的分页区，接受按文字或地址片段筛选。`workbench_follow_link` 仅在协同模式下运行，核对实时 DOM 中存在的同源地址及敏感操作约束。逐页采集和完整性校验见 [S_02](S_02_session_datasets.md)。
- 保存的表格标为 `visible_table`，记录来源应用、去除查询与片段的地址、行数和可供选择的列名。现有手动 JSON 导入标为 `provided_records`。核对工具从当前会话磁盘读取数据集，表格采集工具只向模型返回摘要。

## 核对、发布与恢复

- `workbench_reconcile_datasets` 接受两个同会话的数据集 ID 和各自的关联字段，支持点号嵌套路径、一对一和左多对右一。关联键保留字符串大小写、空格和前导零。整数只和整数比较，字符串只和字符串比较，包括 CSV 中的数字文本。空白及其他类型计入无效记录。核验通过要求两侧使用各自快照声明的业务键。
- 统计与对账在扫描时分别绑定每列的唯一实际路径。平面列与嵌套路径重名、同名字段跨行路径变化、数组下标与对象属性混用均阻断计算。带点号的列通过 `field_paths` 在确认和复算时保留路径，值为数组序列化的 JSON 字符串，数组下标用数字，对象属性用字符串。对账按左值、右值、左单位、右单位顺序记录点路径，统计按日期、分组、数值、分母、单位顺序记录去重后的点路径。字段缺失、空值、空字符串和原始业务标签分别处理，显示标签冲突时停止汇总。
- 一对一可用 `value_fields` 逐值核对最多十组字段。文本按原值比较，十进制要求双侧实际单位相同。结果分别记录仅左、仅右、重复、无效、值不同和无法比较。字段差异保留截断后的可比较值。仅核对键时仍可导出观察报告。
- 两份已核验快照须来自不同应用和业务地址，声明相同业务粒度，并通过含 UTC `as_of` 的实际筛选范围摘要比较。来源对相同筛选值、身份可见范围及时间点定义负责。同一时点和范围、值比较和完整性检查齐备时可返回 `verified`；确认差异为 `conflict`；口径、值或来源证据不足为 `unverified`。
- Excel 与 Word 从同一份结果生成，并重读具名输入验证摘要和逐键结果。Excel 有原生可编辑图表、逐键明细和来源。Word 有同一指标、差异样例和来源。文件回读检查表格、来源或图表引用后原子发布至 `outputs/<dataset_id>/`。异常和证据不足的文件标为差异报告或复核件。已通过回读的文件可按原 ID 复用，失败格式可单独重试。
- 仅在替换报告文件遇到 Windows 共享或锁冲突（32、33）时，依次等待 50、150 毫秒，最多再尝试两次。每次均重新回读核验、检查容量及当前发布资格。永久拒绝、授权变化或证据失效均停止。不重新采集或调用外部业务操作。
- On Windows, only sharing and lock violations during atomic report replacement allow two further attempts after 50 and 150 ms. Each attempt revalidates the staged file, storage budget and current publication authority. Denied access or invalidated evidence stops publication. No business requests are repeated.
- 追加 PPT、选择报告移交以及核对技能的保存与回放见 [S_04](S_04_report_handoff_and_skills.md)。
- 工作台服务端把运行目录绑定到主应用及当前本机身份。已登录身份使用颁发方、租户和主体绑定。未登录使用本机个人身份。前端保存最近一次成功启动的会话 ID，重新打开同一应用和助手后提交给服务端校验。已绑定且存在的命名数据集与报告可再次引用。旧版没有归属记录的目录保留在磁盘。当前恢复范围覆盖数据和交付件，历史对话重建、活动回合续跑和整包移交仍属后续能力。

## 工作台订单与财务核对

在协同模式下，两个不同应用、不同来源和不同页签使用当前授权的分页读取草稿。左侧订单、右侧财务分别按业务月份等值筛选。表头使用「业务月」「业务月份」或「Business Month」。行内文本映射 `order_id`、`currency`、`entity`、`as_of` 及各侧的 `order_amount` 或 `posted_amount`。目录返回 `check_role`。两个来源须分别完成预演与确认。财务的预演和执行都须传 `order_run_id`，同一用户与助理，订单完成至财务完成最多 30 分钟。财务回执在 `read_page.check` 记录左侧位置。预演绑定订单摘要、应用、主体、截止时间、命中数和运行号。

带角色的读取在运行目录保留每页新增行数和页面摘要。交付重验执行状态、分页范围、文件物理记录数、内容摘要、当前授权、版本和有序来源。只接受 CNY 元，最多 18 位整数与 2 位小数。按整数分计算，业务键逐侧唯一。按各侧命中行验证相同主体和 UTC 截止时间。双方非空且满足范围约束才能核对。只有单侧存在的订单和金额不同的订单均进入明细。净额按订单总计减财务总计，逐单差额只计算双方都有的订单。

`GET /task-drafts/automation/runs/{finance_run_id}/order-check` 使用财务应用的当前作用域返回核对摘要，指定同一 `result_digest` 才返回 XLSX。报告包含汇总、逐键明细和来源。金额使用文本存储，保留前导零和精确小数。下载重新计算、回读并核验。历史按财务运行号重开，当前权限、版本或证据失效时停止交付。范围限定于本次页面查询的命中行。详见 [实施记录](../../../features/F_20270102_1151_workbench-order-check.md)。

## 实时采集结果与复核提示

- `ui.collection.coverage` 以 `observed_source` 标记宿主认可的连续遍历，以 `observed_calculation` 标记来自可追溯输入的 SQL 或聚合计算。已处理不授予 `snapshot_verified`，来源范围说明在明细组展示。新异常优先于旧预览。
- 成功的数据结果在末尾展示一次轻量复核提示。已恢复的步骤错误保留在执行轨迹中，不单独显示警示。覆盖不足、视觉提取和实际冲突继续按各自状态提示。
- 结果卡片不提供上传导出文件核对入口。业务数据的显式核对继续使用既有数据集与核对契约。

## P4 本地核验边界

- 核验清单的两端分别绑定不同标签和独立业务来源。每端逐一匹配本轮来源，按左右顺序比对原始记录摘要与核对结果的输入引用。一对一连接需要真实配对，逐值字段不能拿连接键自身代替。核对项必须包含左右字段及类型，十进制比较还需两侧单位列。
- 通用快照协议仅在两侧筛选及有效 UTC `as_of` 时间相同时提供可比较范围证据。宿主按字段名 UTF-16 顺序排列 `scope_values` 的完整键值对，独立复算来源范围与 `comparison_scope_digest`，并校验 `YYYY-MM-DDTHH:mm:ssZ` 日期时间有效。缺少可复核条件、日期无效或摘要不符时，即使两端提交相同摘要也不能确认一致或认定业务冲突。其他时间语义、同一应用内两份来源、多对一和无共同键的场景暂不核发一致结论。需要新来源协议时，由适配器提供可验证的等价范围和时间语义及反例测试。

- 无可信快照时，观察层可以说明“已采记录逐值相符”或“已采记录存在差异”。前者要求实际配对、逐值字段、有效键、无不可比值、记录守恒且无差异。两者均保留未核验状态。占位符不能证明键值或单位相同。

## English summary

The Studio order check uses two independent, authorized paged reads. Finance preview and execution bind the same order run. The report checks business month, entity, UTC cutoff and unique keys, and compares exact CNY cents. Download requires the displayed result digest and validates both inputs again.

A comparison of captured rows may show observed agreement or differences without establishing a common effective time or a complete source. Masked keys, units and values do not establish agreement. The host recomputes comparison digests from the complete filter set and checks the UTC instant. Each side must use its declared key. Text and integer keys remain distinct. Aggregation and reconciliation pin typed paths for dotted fields across records and confirmed runs. Ambiguous paths and colliding group labels block calculation.


Two-source verification binds ordered fresh inputs, independent sources, one-to-one business keys, actual matched pairs and explicit field mappings. A join key cannot double as a value check. Decimal comparisons require matching units. Unsupported time semantics or ambiguous source independence cannot establish agreement.

Workbench can compare one-to-one business keys and mapped text or decimal values from two authorized systems. A verified conclusion requires comparable source scope and time, complete snapshots, and successful checks. Word and Excel show the same published metrics and exceptions. The service reopens each file to check its contents before delivery.

## 大数据对账及页面读取

会话的原始表和核对表可采用 [v2 分块存储](S_02_session_datasets.md#桌面批处理与恢复)。逐键核对在进程私有临时目录建立 SQLite 索引，保留每侧出现次数、首条比较数据和无效计数。重复时不选任意一行代表该键。键按稳定次序输出，每份核对表独立服从桌面预算。两侧各自未超限时，并集仍可能超限，此时返回明确失败。

报告生成前从两侧重新计算明细摘要、计数及核验状态。大表 Excel 逐行写入、回读明细和汇总、核对图表引用。Word 限量展示异常示例，合计使用全部核对结果。达到输出上限时可起草分批方案，须经用户确认才能开始新任务。

浏览器内部流使用有序序号、遍次、单次有效的不透明续读标识及结束信号，执行体逐页复核权限。失效、跳页、重复页、串标、缺终态均不得交付全量。`ui.data_progress` 只反映已暂存条数和桌面预算，不能充当来源总量或完成凭据。

### Large reconciliations

A local scratch index counts both sides by key. The reconciliation output has its own budget. Reports replay the comparison and verify the ordered result digest. A page continuation is single-use and bound to its browser context. Temporary row counts are never completion evidence.

## 文件原值与重采

CSV、TSV 和工作簿文本保留首尾空白及前导零，非空白行和含空白文本的行均进入对账。空白键按无效键统计。CSV 的 csv-v2 断点与旧的去空格断点隔离。拒绝歧义表头、列数不齐的分隔文本、JSON 重复属性和歧义数组。工作簿按原始数字节点核实浮点转换，精度会损失时使用十进制文本。工作簿公式和错误值不能作为已核验输入。同一时点无法证明时保留观察差异，不判定业务台账同一时点冲突或一致。

Delimited files and spreadsheet text retain surrounding whitespace and leading zeros. Ambiguous columns and JSON sources fail closed. The csv-v2 checkpoint cannot reuse trimmed rows. Worksheet decimal values retain their stored precision. File differences alone do not prove a shared business snapshot.
