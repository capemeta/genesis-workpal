---
id: S_02_workbench_session_datasets
type: S
title: 工作台会话数据集契约
author: caoshouling
author_email: 1046757614@qq.com
updated: 2027-01-01
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/genesis_automation, jiuwenswarm/channels/desktop/electron]
files:
  - jiuwenswarm/genesis_workbench/dom_read.py
  - jiuwenswarm/genesis_workbench/dom_resume.py
  - jiuwenswarm/genesis_workbench/read_sources.py
  - jiuwenswarm/genesis_workbench/session_storage.py
  - jiuwenswarm/genesis_workbench/vision_ocr.py
  - jiuwenswarm/genesis_workbench/history_store.py
  - jiuwenswarm/genesis_workbench/router.py
  - jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_targets.cjs
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchAiDrawer.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/useWorkbenchStore.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/collectionPresentation.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchCollectionCard.tsx
  - jiuwenswarm/genesis_workbench/batch_store.py
  - jiuwenswarm/genesis_workbench/page_stream.py
  - jiuwenswarm/genesis_workbench/source_binding.py
  - jiuwenswarm/genesis_workbench/collection_state.py
  - jiuwenswarm/genesis_workbench/delivery_selection.py
  - jiuwenswarm/genesis_workbench/task_execution.py
  - jiuwenswarm/channels/desktop/electron/workbench_source.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_observed_post.cjs
  - jiuwenswarm/genesis_workbench/table_ingest.py
  - jiuwenswarm/genesis_workbench/sql_query.py
  - jiuwenswarm/genesis_workbench/datasets.py
  - jiuwenswarm/genesis_workbench/analysis.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_automation/excel_exporter.py
---

# 工作台会话数据集契约

- 工作台宿主工具在 `<workspace_root>/workbench_sessions/<wb_session_id>/work/datasets/` 保存数据集。一次保存产生一个 `ds_` ID，允许同名数据集并存。记录和元数据以同目录重命名一起发布。显式引用只在当前工作台会话解析。
- `workbench_register_records` 登记已取得的 JSON 记录。`dataset_name` 可选，未提供采集页数时默认为一页。这个内联入口最多接收 4 MiB 和 10000 条对象记录。无效页数、无效输入和存储错误返回失败结果。结果含名称、记录数、来源系统、页数、时间、数据集 ID 及受限样例。
- `workbench_combine_datasets` 按给定顺序追加 2 至 64 份列一致的会话数据集。相同输入 ID、来源批次重叠或不同记录列返回错误。可见表格保存经授权读取的页面和记录摘要，同一页面与同一份记录重复采集后，合并要求重新确认。独立来源中业务内容相同的行仍会保留。采集范围由调用者核实。
- `workbench_capture_visible_table` 可保存 `page_evidence`。证据来自顶层文档明确的当前页标记和总量文本，包含页码、总页数、总记录数与查询摘要。查询摘要考虑页面路径、查询参数和表格列。在同一回合再次读取同一标签的相同表格内容时返回原数据集 ID。直接提交的记录不生成分页证据。
- 合并时传 `verify_pagination: true` 可核对最多 64 份逐页数据集。宿主要求同一标签和查询范围、连续唯一的页码、声明总量与保存行数一致。通过后按页码合并，覆盖仍为 `unknown`，因为逐页采样没有固定快照。失败时返回缺口，原批次可供检查。
- 来源声明的查询快照只有通过版本、筛选、业务粒度、行起点、终止条件、唯一键和有序业务键摘要复核，才记录 `complete`。这个状态限于当前身份下经该接口执行的查询。来源未提供等价保证时，可记录已观察的数据及 `partial` 或 `unknown`。导入文件的记录数只覆盖文件。虚拟列表的记录只覆盖观察到的视图。
- 新数据集落盘时记录内容摘要。载入时核对摘要和快照业务键。v2 清单只返回 metadata_only 摘要，覆盖标为 unknown。复算、导出、核验必须重新载入。未核验的全量请求不能通过当轮 Word、Excel 或通用文件入口正式交付。后续按数据集导出的文档保留实际范围提示。
- `workbench_analyze_dataset` 保存指标定义、输入 ID 与摘要、排除项、参与行数、粒度、核验值和检查结果。日期按来源时间字符串的日历日期，使用左闭右开区间。比率为分子合计除以分母合计，零分母显示无定义。金额和其他数值按明确单位计算，混合单位拒绝，缺失值独立记录。均值和百分比在展示时按半偶规则舍入。
- 统计复算按键核对，报表使用已发布的结果行。超过常用表格数字精度的值以精确十进制文本交付。Top N 作用于预览和图表。SQL 保存完整查询、表名映射和绑定的输入摘要，结论按探索结果处理。跨源逐键逐值核对见 [S_03](S_03_cross_system_reconciliation.md)。
- 来源地址若提供，必须符合当前工作台会话的允许来源。保存的来源地址移除查询参数和片段。数据集内容按字段名称过滤常见凭据字段。宿主保存工具接收调用方提供的记录，本身不会抓取或证明源系统实际返回了这些记录。
- `workbench_list_datasets` 返回最近十项匹配的摘要，可按名称检索。使用同一个 `wb_session_id` 重建工作台桥接时可读取此前已发布的数据集。
- `workbench_export_excel` 需要显式提供 `dataset_id` 或 `records_json`。空数组是明确给出的空输入。无效数据或不存在的数据集返回失败结果。按 ID 生成的工作簿在汇总页写入数据集 ID、来源地址和页数。工作台导出保留业务字符串的文本类型。
- 数据集文件读写和 Excel 生成在工作线程执行。取消可能发生在本地文件操作期间，已经提交的数据集可以在后续回合查找。交付事件仅在成功完成导出并收到结果之后发送。
- 旧回合产生的 `tmp/raw_records.json` 不进入清单。已授权页签的表格采集、会话再绑定、跨数据集核对与双格式报告按 [S_03](S_03_cross_system_reconciliation.md) 执行。
- `workbench_count_dataset` 接收同会话的数据集 ID，可按给定列分组，并按实际日期列逐日、逐周或逐月计数。周以周一作为起始日。统计结果登记新的数据集 ID，并保留原数据集引用、输入记录数及因日期无效排除的记录数。未知粒度或字段错误返回失败。
- `workbench_render_count_chart` 接收按时间聚合的结果 ID，通过 `ui.trend` 展示折线图。单图最多展示 2000 个时间点和 12 个分组。 `workbench_generate_word_summary` 接收同一统计结果 ID，可独立生成校验后的 Word 文件。图表和 Word 复用已保存的统计结果，交付前按已固定的来源复算，不重新采集。

- 旧接口或 DOM 分页记录实际观察范围。行数相等、分页无报错和未发现下一页均不能单独证明全量。截断、重复、未知游标和无效结构给出具体限制。直接采集的元信息与已保存数量矛盾时会降低覆盖结论，派生集仍可单独描述输入范围。
- 全量请求若缺少足够证据，当轮保留已采数据、标记未完成，并阻止 Excel 导出与通用文件交付。

## P4 本地核验边界

- 只有直接的 `api_capture` 或本机登记的 `mcp_snapshot` 快照能证明查询内覆盖。范围摘要包括来源、路径、记录数组路径和排序后的筛选键值。清单另绑定应用、标签、粒度和主键。采集完整性与业务范围独立。缺少协议、终止或主键证据时保留观察结果，不能承诺全量。
- 正式聚合必须基于原始快照。第二遍独立遍历原始记录核对纳入行、排除原因、单位及逐组结果。缺分组字段、分子复用为分母、跨单位、未核实的标签映射、嵌套统计均不能升级为已核验。比率使用合计分子除以合计分母，输出 %，另存输入单位。非计数趋势缺测保留空值，图表断线。负数与零按实际基线展示，超精度转表格。
- 版本 1 清单仅覆盖单来源的计数、求和、均值、最小值、最大值、比率或双来源逐值核对。指标包括分组、数值、分母、单位列、日期列、时间粒度、左闭右开区间、输入与输出单位。清单与宿主派生证据逐字段匹配，排序与预览条数不改变统计总体。

## P5.1 统一读取结果和快照协议

ReadResult 从宿主核实的数据集元信息派生 dataset_id、kind、rows、scope、reason。scope 为 snapshot、file 或 observed。普通 MCP 预览在临时目录计算，输出观察提示，不留下可复用的正式输入。浏览器和文件沿用各自的来源证明。只有经确认的原始快照可申请正式核验，计数相同或文件读完都不能提升证明等级。

登记来源必须每页返回一个 JSON 文本对象。以下是单页结束的结构示意，摘要占位符需替换为实际值。

```json
{
  "protocol": "workpal.snapshot.v1", "ok": true, "truncated": false,
  "snapshot": "inventory-42", "total": 1, "offset": 0,
  "scope": {"area": "east"},
  "items": [{"id": "a", "qty": "2.10", "unit": "kg", "area": "east"}],
  "done": true, "next_cursor": null, "records_sha256": "<64 lowercase hex digits>"
}
```

1. 连接摘要使用实际配置去掉会话派生的 server_id。工具摘要覆盖服务、工具、描述、输入 schema、声明和输出 schema。均用 task_planning.digest。来源地址保存 mcp://服务/工具/摘要，末段绑定登记修订及有类型的参数。清单记录可审阅的筛选值。不得携带凭据，不能安全记录的值在查询前拒绝。
2. 参数与 scope 按类型一致，逐行核对登记的等值列。行结构须精确匹配，键是非空字符串或安全整数。数值支持安全整数、精确十进制字符串，另有字符串和布尔列。度量指定对应的单位列和固定单位。字段缺失、额外字段、空页、原始浮点数、重复 JSON 键、混合单位均阻断。
3. 首次请求无 cursor，随后只使用上一页返回的非空且未出现过的 next_cursor。offset 从零按已接收行数推进。快照标识、总量、全量摘要固定。只有累计行数恰好等于总量、done 为 true 且游标为 null 才可结束。每页最多 10000 条、4 MiB，默认 1000 页，登记上限 2000 页。若剩余页容量已经不足，立即停止。总量、磁盘、会话空间另受桌面预算约束。
4. 全量摘要对按接收次序拼接的单个 JSON 数组计算 SHA-256。每行按登记字段顺序输出，UTF-8，无额外空格，不转义非 ASCII 字符，保留十进制字符串原值。分批校验，落盘前复核有序键摘要并用临时唯一索引排重。仅一次性发布 v2 数据集。失败清理暂存，原始游标和快照令牌不写入正式元数据。

## 普通系统的观察与恢复

- 已授权页面的 GET 分页要求协同模式和读取、翻页两项权限。仅在浏览器真实记录绑定当前文档、同源且位置明确时执行。支持从 0 或 1 开始的页号、offset/skip、cursor/after。普通 POST 只能读取已观察响应，`observed_page_ids` 是首个 req_id 之后按顺序排列的响应 ID。检查同一文档、请求结构、筛选和连续位置，不发送 POST。
- `coverage.status` 沿用 complete、partial、unknown。另存 traversal、consistency、passes、scope_digest、issues，以及不同键、缺键与重复数。普通接口用用户确认的 `scope_filters` 和单一或复合 `record_key` 控制复读。按业务键对齐，比较所有已采字段。可检查行位置的虚拟网格复读后恢复滚动位置。无快照时两遍相符仍为 unknown。issues 保存次要异常，主原因优先展示撤权、来源失败和数据变化。
- 仅对无异常、非空、两遍遍历结束、行数及唯一键数量一致的观察展示 matched。普通系统仍可能两次漏掉同一行。不能以复读相符、文件比对相符或用户确认替代可信快照。脱敏占位值不能参与已核验的业务键、分组、计量单位或逐值比较。
- 文件摘要取自实际解析的字节，工作表名称随文件摘要记录。CSV 和 XLSX 的表头上限为 512 列，列数冲突直接失败。清单的列名预览仍限前 40 个。长整数和精确小数在接口解码前保留文本。单次页数、条数、传输大小与时间限制独立生效。
- 直接登记的记录保留 raw_json_path 单文件契约。其余 v1 数据集超过 2000 行以每批 1000 行存放，元数据按顺序记录批次摘要。先写暂存区再整体发布。读取时检查批次路径、行数、逐批和整体摘要。保留旧版单文件读取。v1 不续用未提交的半成品。
- 普通 GET 中断返回了可用批次后，`retry_dataset_id` 指向同会话内原始数据集。重新授权并确认应用、标签、查询摘要和业务键后，重新从起点读取，不复用旧游标。只在新结果复读相符时逐键比对旧记录是否仍存在且值相同，`previous_rows` 单列 matched、changed 或 unchecked。重采保存新 ID。权限、范围、时点及内容冲突不能经重采自动升级为已核验。

### 普通 GET 的恢复资格 / Ordinary GET recovery

1. 直接工具只能选本轮任务已登记的中断数据集或用户明确指定的历史 ID，正式计划仍要求显式 ID。授权、应用、原标签、域、完整来源路径、记录摘要和实际数量均须通过检查。只允许有行、可核验范围摘要及业务键的普通 `api_capture` 部分数据。中断原因限定为 `COLLECTION_INTERRUPTED`、`COLLECTION_TIMEOUT`、`PAGE_LIMIT_REACHED`、`ROW_LIMIT_REACHED`。普通分文件存储可以重采。流式、快照、POST 序列和派生表不适用。
2. 同一回合同一前驱只允许一次在途，已恢复后不再派发。再次中断仍须核对最初的前驱。仅使用当前标签的原生 GET，显式提供固定筛选（无筛选传 `{}`）和一至八个互异的键路径。站点请求前由宿主核对原范围摘要。从起点重读，最多 50 页、10,000 行，同轮沿用较低预算。跨回合重新准入，历史普通数据集没有原自定义上限时不能推断旧预算。
3. 只有规范化后遍历耗尽、当前两遍一致、计数无冲突且逐键核实全部旧行时才结算后继。允许重排与新增，保留整数和字符串的区别。缺键、重复键、遮蔽、路径冲突、旧行变更或核验不足均不解除阻断。成功也仅证明本次观察，不能获得快照、核对或写入权限。

An explicit ordinary GET retry starts from the origin on the authorized native tab. The host checks the original scope digest before fetching pages. Only one retry per predecessor may be in flight within a turn. The effective budget cannot increase during that turn. Both fresh passes must agree and all previous redacted rows must still match by unique typed keys. The immutable successor remains an observation. No old cursor, write action or POST is replayed.

### 重采后的计算依赖 / Recomputing after recovery

- 宿主先核实本轮原始依赖图。已核准替代的前驱及每个直接或间接依赖它的节点停止用于新计算和交付。缺少父项、依赖环、身份冲突或派生证据不一致时拒绝使用。原始数据与回执不改写，已消费的旧来源仍参与权限复查。
- 允许受核验回合使用新 ID 分步重算。旧终端目标需要本轮唯一匹配的新结果，以完整 SQL、表角色、有序父项、计算定义、单位、粒度及各自输入摘要核对。未被替代的独立输入要保持身份。旧结果不能通过更名、重复导出或返回相同数字恢复资格。
- 多源联合分析需要按计划逐位置匹配，重算分支的 SQL 输入需覆盖要求的位置。装载的数据表范围不能证明每张表都影响了结果。仍按观察等级反馈。重采不继承严格核对、预填、写入或流程确认。

Only an authorized, verified runtime turn can use new computations to satisfy earlier goals. The host checks the complete dependency graph and matches new results by their full definitions and ordered inputs. A superseded input and its descendants stay in the original evidence. Multi-source coverage describes the tables supplied to the query. It does not establish their contribution to the result or grant write access.

### 当前回合的恢复提示 / Same-turn recovery cards

- 普通 API 重采在同一回合成功替代前驱时，若宿主已发原卡，后继的 `ui.collection` 和来源补充帧可在顶层带 `recovered_dataset_id`，指向原卡。两端均为 `ds_` 加 32 位小写十六进制。例子中 Q 的 `dataset_id` 指向本次读取，`recovered_dataset_id` 指向 P，原有覆盖证据各自保留。历史重采、DOM 续采或中途失败不产生此关系。旧客户端可忽略。
- 前端按流保留最近 12 张卡、至多 12 对临时关系及有界淘汰 ID。重复和乱序不按名称关联。冲突、串联、关系超限、基础证据矛盾或无法再核实的重放均不确认。终态必须通过当前请求、回合、计划、摘要及验证检查，且两卡仍在、范围与行数证据一致、有效来源含 Q 不含 P。此时才在 P 标注恢复，保留原始局限、Q 的观察等级、字段损失、图表及其他失败。只有当前回执包含的计算事实才可显示对应预览。
- `collectionView` 仅随当前消息在内存中显示。卡片关系不产生重试、录制、编排、审批或续采权限。取消、未完成、断流、失效请求与历史消息均不能确认。写入消息时去除临时字段，历史重开和跨会话继续时忽略伪造关系并按原记录重新校验附件。

An ordinary API retry may link its new `ui.collection` to an earlier card by the optional top-level `recovered_dataset_id`. The UI marks the earlier card only after validating the current turn and its receipt, with both cards present and only the successor selected as a source. The original row count, coverage, and unrelated warnings remain visible. History, cancellation, interrupted turns and ambiguous links cannot restore a current verification badge or grant execution rights. Older clients can ignore this display-only field.

## English summary

The local workpal.snapshot.v1 reader requires typed filter equality, a stable snapshot, contiguous offsets, unique keys, consistent units, an explicit end and a matching ordered record digest. It publishes one checked dataset or discards the staged read. Imported files prove file scope only. A provider's self-consistent omission requires an independent reference to detect.

Ordinary sources retain traversal, key counts, scope digest, issues and repeat consistency independently from coverage. Only observed native POST responses can be combined, without replay. A matching repeat or export comparison cannot authorize full coverage. Ordinary GET retries start at the beginning of an authorized query, compare previously captured rows and never splice live batches. For v1, except for explicitly registered records retaining their raw JSON path, datasets over 2,000 rows are committed atomically as ordered batches with per-batch and aggregate integrity checks. Unpublished v1 work cannot resume.


Only direct browser API or registered MCP snapshots with complete evidence can support verified calculations. The scope digest binds the array path as well as the endpoint and filters. A control pass rereads the raw input and checks admission, exclusions, units and groups. Ratios retain their input units and report percentages. Missing measurements stay missing and negative values retain their sign.

Counts observed by legacy API and DOM pagination are evidence of what was read. Full coverage requires additional source evidence. A row limit, incompatible payload, repeated page or unresolved cursor cannot produce a full-coverage claim. Dataset metadata with contradictory captured counts is downgraded for direct API and visible-table collections. Derived data may retain coverage of its inputs separately from its output row count.

A full-collection attempt with unresolved coverage leaves any saved observations accessible in the conversation. The current turn ends as incomplete, with Excel export and general file delivery withheld for that turn.

Workbench host tools store independently identified datasets inside the current workspace session. Dataset summaries remain available when the bridge is recreated with the same session ID. Excel can export an explicitly selected dataset and includes its ID and supplied source metadata in the summary sheet.

Numbered HTML batches may carry page evidence. Contiguous page numbers and matching totals leave snapshot consistency unknown. Only the validated source snapshot contract can establish coverage within a declared query scope. Virtualized views and imported files retain their observed scope. Committed datasets are checked against their content digest when loaded.

## 桌面批处理与恢复

宿主读取 `WORKPAL_DATA_PROFILE`。未设置时采用 standard，非法档名按 compact 执行。档位是进程部署选项，工具参数只可进一步收紧。资源门槛是输入与工作集的保护措施，不能保证操作系统进程内存的绝对峰值。

| 档位 | 单份行数 | 单份字节 | 会话占用预算 |
|---|---:|---:|---:|
| compact | 50,000 | 32 MiB | 256 MiB |
| standard | 200,000 | 128 MiB | 1 GiB |
| large | 1,000,000 | 512 MiB | 3 GiB |

- 文件入口先限制源文件，再独立限制脱敏、规范化后 JSON 的字节。派生结果同样受限。保留 512 MiB 可用磁盘。批处理按进程互斥，数据集、上传和报表写入检查会话目录内的占用，包含历史和未发布暂存。会话终态仍可写入。浏览器、系统临时目录及其他会话不计入。
- v2 只经受控写入器创建。每块最多 1,000 行和 1 MiB，最多 512 个顶层字段。清单按序列出块摘要。整表摘要沿用 v1 紧凑 JSON 数组，和分块边界无关。读取失败不可展示为已核验。摘要用于发现损坏，不能抵抗可以重写全部本机文件的主体。
- CSV/TSV 按完整记录写入进度，断点绑定会话、应用、格式、编码及整文件摘要。同一份文件重新导入时复核已写入块和字节位置。重新导入 XLSX 从头读取，拒绝公式和错误单元格。普通 JSON 数组仍走受限解析。工作表及文件都只证明实际观察范围。
- 同源 GET 的 `fetch_all_pages` 配合 `max_records > 10000` 或 `max_pages > 50` 进入逐页模式，要求固定标签、筛选条件和持续连接。最多 2,000 页/遍、15 分钟，默认页数仍为 50。每次续读凭据仅使用一次。缺快照需明确唯一键或组合键，复读按键匹配全部脱敏字段，顺序变化可接受。断开后从起点重采。POST、虚拟滚动不增加自动重放权限。
- 统计最多 10,000 组，结果仍须满足内联统计数据集的字节上限。探索 SQL 保留 50,000 行、20 MiB 输入和 10,000 行、4 MiB 输出。样式化小表 Excel 最多 25 万个明细单元格，大表流式 Excel 受 200 万单元格和 16 MiB 文件上限约束，超过时缩小范围或改交汇总。不得用部分明细冒充完整交付。

### Desktop batch processing

The host profile limits rows, serialized bytes and session dataset storage independently. A v2 reader checks ordered blocks, the manifest and the original compact-array digest. Only an unchanged CSV or TSV can resume from its last verified record boundary. Live API reads restart at the beginning. Ordinary DOM tables use the separate recovery rules below. Two matching passes through an ordinary system do not establish full coverage. Limit errors withhold the result. These limits do not guarantee a fixed process RSS.

### API 读取与发布 / API capture and publication

- v1 采集逐次核对选中记录。普通和快照遍历每个实际 GET 前后都检查来源、身份和停止信号，重试和复读也适用。普通遍历使用包含原始非位置参数的范围摘要，分页大小变化后不可拼接旧行。流式续读固定计划，每包仅改变一次性凭据。忙时拒绝，定向关闭或空闲 30 秒回收。
- 已观察 POST 限同一目标、文档、端点和固定请求结构。首条加后续 1–29 条，按发起顺序逐项验证，缺页、冲突、重复位置或最新发起变化即拒绝。只读取缓存，不重发。保留观察覆盖度，未到末页不得宣称完整。
- 普通与流式保存共用发布前检查。取消时等待写入线程退出。撤权或来源失效阻断未发布工作，提交后失效保留存储事实并停止本轮交付。后台撤权通知可能晚于已经发出的请求。

Each GET, retry and second pass checks the bound source before and after dispatch. Stream tokens are single-use and tied to one plan. A cached POST sequence contains 2–30 requests in initiation order, with no gaps, replay or snapshot promotion. Both save paths verify authority before publication and delivery. Cancellation waits for the writer. A committed dataset survives a later delivery failure.

## 分页和字段证据

同一快照跨页保留首次可比总数，清单总数为空也不能覆盖先前观察。下一页信号、连续位置、业务键序列和终止数量必须相容。显式 nextCursor 是后续信号，endCursor 单独出现不能证明还有下一页。冲突保留首次总数、矛盾页及矛盾总数。分批读取有冲突时不发布暂存数据。

接口采集在去除受保护值之前统计字段路径。field_coverage 独立报告被移除、遮蔽、非每行都有的字段数。最多跟踪 2048 个路径，超界为 unknown。字段证据不留被移除字段名或值。明细要求字段完整并锁定 schema_digest，包含嵌套路径。指标只核验自身依赖。字段完整指本次返回的结构，无法证明上游永远没有返回的字段。普通来源重复一致仍不证明全量。

A comparable count persists across pages even if the manifest omits it. Pagination conflicts stop verification. Field evidence is bounded and separate from row coverage. A raw detail replay requires a matching field schema. This describes returned fields only, never undisclosed source columns.

## 普通页面采集与留存

页面能提供的证据决定可报告的范围。工具选择只改变读取成本和留存内容。应用助理使用 `workbench_capture_visible_table`，协同模式下以 `collect_all_pages=true` 发起一次本地分页任务。只读模式可查页面声明或读取已授权的当前页。跨页动作需要分页权限。

| mode | 适用问题 | 读取和留存 |
|---|---|---|
| page_total | 页面写着多少条 | 只取明确且相容的总数，捕获行数记 0，不创建数据集 |
| count | 实际逐页读到多少条 | 在桌面进程逐页计数，可用业务键摘要查重，返回数字和原因，不保存逐行明细 |
| project | 按部门、状态分组或按金额统计 | 保留 columns 指定的字段及业务键供确定性计算。缺列停止，不自动补抓其他字段 |
| detail | 需要明细、对账或后续追问 | 保存授权范围内经处理的记录。单页兼容入口仍用此默认值 |

计数不等于无数据处理。浏览器仍需解析行，虚拟滚动可在任务期间暂存有界记录用于去重。计数回执和对话可保留。未保存的字段须重新授权读取并注明时点，不能拿新数据补旧快照。API、导入、复算或正式对账继续走可验证数据集。

- 当前支持普通 HTML 表格、可辨识的网格、受控下一页和同路径页码链接。页参数可从连续变动推断。表单提交、控件歧义、遮挡、范围或列变化、无进展、重复业务键均停止或降级。只见页面声明、两遍一致或浏览器走到底仍不能出具全量凭证。
- 单次 DOM 分页上限为 200 页、10,000 行，保留记录载荷约 3 MiB，普通翻页循环预算 270 秒，主机超时 300 秒。优先选择可核验接口或正式导出处理更大任务。超限不自动拆分和提交。普通表格只有在下述断点校验通过后才能合并旧批次。无有效断点时从首页重新采集。
- 若首页明确声明的页数或条数达到或超过本次有效上限，返回 DOM_LIMIT_PREDICTED，不点击下一页。页大小并不恒定，不能仅凭首页条数推断页数。仅询问页面声明总数时可读取该数字，仍标明未逐行核验。
- 实际读取达到页数或条数上限时，即使预计条数恰好相等也标为部分读取。主机按实际下发的预算独立复查，不接受客户端自报的成功。返回的 limits 包含 pages、rows，expected_pages、expected_rows 为页面声明，captured_pages、captured_rows 为已观察值。触顶不发布明细数据集，不提供正式报告，不接受同一轮在该标签再次批量翻页。系统显示导出核对和分批方案草稿，用户可修改后另起一轮。其他渠道的批处理预算不变。
- 自然语言只提供风险提示和缺项线索，不能授予权限或生成核验凭据。明确的任务契约优先。计数不能代替分组或求和。终态核验使用主机证据，即使没有任何全量关键词，触顶也必须终止，丢弃模型成功摘要。
- 接口清单按实际来源和请求方法标识分页候选。只有浏览器网络记录中的 GET 可以标为 paginatable。POST 和页面自行提供的响应标为 observationOnly。即使候选可分页，仍须核对授权、原始请求、来源和参数。URL 名称不提供重放权限。
- 分组结果最多预览 100 项，正式任务超过预览时须有匹配的 Excel 交付。未核验试算单独提示。字段路径、键的类型、统计单位和时间范围属于比较依据。
- `WORKPAL_PAGE_VISION` 默认 local，只选 models.vision 的回环端点。configured 显式允许所配置的视觉服务。enterprise 还须设置 `WORKPAL_PAGE_VISION_MODEL` 并匹配企业目录。off 或未知值禁用。页面截图不自动改投其他服务。视觉仅作为可见内容辅助，不授权点击、不证明全量。截图遮罩不能消除所有页面敏感信息。
- 当前账号使用 `GET /api/genesis/workbench/sessions/{id}/storage` 查看逻辑字节。相同地址 POST 提交 `{"action":"cleanup_expired"}` 只清理闲置超过 24 小时且结构可识别的未发布暂存。持有任务、会话及资产锁时重新核实。保留已发布数据集、上传、报告和历史。清理后旧暂存无法续读。

### Ordinary pages and retention

If an explicit total exceeds the job budget, WorkPal stops on the first page. Reaching either limit, including an exact match, blocks publication and repeated bulk traversal of the tab within the turn. The user can draft an export check or a partitioning plan. Text hints cannot prove completeness or authorize an action.

Only GET records captured by the browser network collector can be advertised as pagination candidates. POST and page-provided responses are observation-only. The host still checks permissions and request scope.

Use one host call for a bounded local traversal. A displayed total and a traversed count save no row dataset. Projection retains requested columns and business keys. Detail retains sanitized rows. Counts and matching passes cannot prove a complete snapshot. Unsupported or unsafe transitions stop traversal. Screenshots are advisory and never switch providers automatically. The session inventory includes staging, reports, uploads and history. Explicit cleanup removes only recognized inactive unpublished stages older than 24 hours.

## 标准分页和断点恢复 / Table pagination and recovery

- 页码、总页数、总行数分别取自当前表关联的可见声明。独立总数须有记录单位，专用总数节点允许无单位整数。表尾金额、跨格拼文、窗口最大页码和本页行数不能生成完整页证据。单页合并要求三项齐备。仅有条数可显式读取页面声明，覆盖仍为未知。冲突不产生续采资格。
- DOM 明细拒绝共享列。投影只允许明确独立的字段、必需列及业务键。计数遇共享列须有独立且逐行唯一的键。原始共享值仅用于内部结构和指纹校验。垂直跨度不得跨组、穿越跳过行或覆盖选择列。表体横向合并、非法跨度和稀疏错位列拒绝。范围摘要绑定解析规则、列布局和总量，旧新页不可混合。
- DOM page evidence requires an observed page number, page count and record count. A record count alone remains a declaration. Merged body cells prevent detail delivery. Projection and keyed counting require independent fields and keys. A changed page, scope or count requires a fresh user-initiated collection.

- 标准表格优先省略 `next_target`。宿主在同一表格分页区确认唯一候选。协同模式的 `auto_safe` 在语义提示未命中或应有的下一页暂时缺失时，最多重读一次。重读须保持地址、页码、表格指纹和查询范围一致。显式范围、歧义及相互矛盾的定位不能降级为猜测点击。点击前仍核验节点、遮挡、权限及操作风险。同地址翻页时，若可观察的筛选条件改变，则在接收新页记录前停止。
- 只有明确的禁用态与当前页相符且没有更大页码、总量等反证，或声明总量和采集量吻合且无后续页，才接受相应的终止依据。数字分页器无故丢失控件时停止。连续翻页且核验通过的 `traversal=exhausted` 允许按实际观察范围复核分析，仍不得声称固定快照。手工点击的独立页面不能替代连续遍历。`record_layout` 的卡片样例无法证明所有匹配项均已识别，正常走到末页也保留 `traversal=unknown`，中断则为 `interrupted`。
- 可恢复的中断返回 `turn.incomplete`。存在可复核断点的普通明细或投影采集可提供 `resume_collection`。会话仍归原上下文标签，`target_tab_id` 指向数据集来源。用户在原标签排除阻断，保持在最后已采页或紧邻下一页。服务端用本会话的 `resume_dataset_id` 加载已校验的读取参数，重验来源标签、应用、域名、表格、筛选和权限。已关闭、未授权或同源另一标签不能替代来源。旧断点缺少读取参数、原预算或范围摘要时需重新采集。
- 同一回合的分页请求串行执行。发生可恢复的部分采集时，宿主保留已采记录并返回 `retryable=false`，阻止排队的重复采集。界面在请求期间禁用继续按钮。协同模式再次受理时，宿主复核读页和翻页权限，先执行断点读取，成功后仅向模型开放获准的结果处理工具。恢复失败时停止，不隐式切换为当前页读取。
- `resume_dataset_id` 为 `ds_` 加 32 位小写十六进制字符。服务端从该数据集取得 `read_plan`、投影列（仅投影模式）、`scope_digest`、末页指纹、已采页数和行数。范围摘要绑定表格结构、资源及可观察筛选条件。原页指纹一致时跳过重复入库，紧邻下一页须有连续页码。首页内容变化时停止续采，保留原数据集，由用户另行发起采集。跳页、范围变化或声明总量冲突均停止。重采与续采保留首次生效的 `max_pages`、`max_records` 上限，仍受当前较低预算约束。合并时复核来源、页数、列、累计行数和累计载荷字节数，发布新数据集，原始记录不覆盖。
- 新端只使用实际主槽或次槽所声明的 WorkPal 续采 v1。在浏览器锁内核对 `resume_state.properties.version` 为整数且枚举仅含 1，并检查本次调用字段。无能力时在翻页前停止。恢复只接受单个成功 JSON 对象，必须同时有 `resume_mode`、严格整数 `resumed_from_pages` 及匹配的 `resume_scope_digest`。无版本旧调用保持原协议，不能提供 v1 证明。
- `same_page` 和 `next_page` 的基数为已采页数，仅追加新增行。旧宿主返回 `restart_first` 时拒绝拼接与发布。无进展且未明确耗尽时不生成新断点。多页断点须保留完整且唯一的已见页指纹，有业务键时校验每行键并按宿主字符串数组编码生成摘要。投影按原字段和键校验，完整表结构由宿主范围摘要约束。累计达到 3 MiB、页数或行数上限时不发布明细。保存时重验权限和原文件摘要。
- 分页诊断只提取约定的失败或结束类别和有效页码，排查目标匹配无需输出选择器、筛选值或表格行。
- Standard pagers use a unique host-verified control. A single pre-click refresh can recover a missing semantic hint. Conflicting or scoped targets are never replaced. A disabled control requires corroborating page evidence. An exhausted traversal supports observed analysis only. To resume, clear the blocker on the original tab and stay on the last captured page or the immediately following page. A closed tab, a different source or missing checkpoint evidence requires a fresh capture.
- A pause blocks queued retries in the turn. The host rechecks permissions, the stored plan and original page and row limits before reading. A changed filter on the same URL stops ingestion. The byte budget applies to the merged rows. It skips the matching last page, checks continuity and publishes a new dataset after validating the merged rows. Changed first-page content can restart a one-page capture without reusing old rows. Sample-derived card layouts cannot establish exhausted traversal. Diagnostics use bounded page numbers and approved reason codes.
- DOM continuation requires v1 on the selected live WorkPal connection. Check the original plan, page fingerprints, row keys and scope before accepting a single JSON receipt. Only `same_page` and `next_page` append new rows. Reject legacy `restart_first` receipts and retain the predecessor. No progress without proven exhaustion produces no successor. Refuse unsupported hosts before dispatch and recheck permissions and predecessor integrity at publication.
- 复现及回归见 [分页采集故障记录](../../../bugfix/jiuwenswarm/genesis_workbench/B_20261231_0915_workbench-pagination-resume.md)。

## P5.7 当轮 DOM 观察 / Turn-local DOM observation

- `BrowserRead(kind="dom")` 和宿主工具共同校验 `DomReadPlan`。表格以序号和表头共同约束。重复列表另用 `record_layout`，在唯一的 `region` 下指定 `row` 或两个不同的 `samples`，可加 `exclude`。各字段只在所属项内寻找，`one` 要求唯一非空，`optional` 缺失时为 null，`many` 返回数组。业务键由一至八个必填字段组成，不允许用位置填补。首批样例只产生本轮结构规则。
- `record_evidence` 核对 examined = matched + excluded，返回给工具的明细样例只从保存时已处理的记录抽取。计数不存明细。遇到不可归类项、重复键、缺页、范围变化时停止。可定位的异常通过 `coverage.issue` 返回从 1 起算的 page 和 position，位置包括广告和小计。历史卡不展示当时的位置。禁止以样例、页数相符、复读相符或工具返回 ok 升格可信范围。
- A DOM plan is scoped to one authorized turn. Row and field matches are local to one container. Exact limits stop traversal, including known totals before navigation. Count mode retains no details. Neither a matching count nor repeated observations establish snapshot coverage. A malformed layout receipt cannot publish a dataset. Persistent verified recipes keep their existing snapshot requirements.
