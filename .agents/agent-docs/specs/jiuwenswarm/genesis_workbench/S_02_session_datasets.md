---
id: S_02_workbench_session_datasets
type: S
title: 工作台会话数据集契约
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-09
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/genesis_automation]
files:
  - jiuwenswarm/genesis_workbench/datasets.py
  - jiuwenswarm/genesis_workbench/analysis.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_automation/excel_exporter.py
---

# 工作台会话数据集契约

- 工作台宿主工具在 `<workspace_root>/workbench_sessions/<wb_session_id>/work/datasets/` 保存数据集。一次保存产生一个 `ds_` ID，允许同名数据集并存。记录和元数据以同目录重命名一起发布。显式引用只在当前工作台会话解析。
- `workbench_register_records` 登记已取得的 JSON 记录。`dataset_name` 可选，未提供采集页数时默认为一页。单个数据集最多接收 4 MiB 和 10000 条对象记录。无效页数、无效输入和存储错误返回失败结果。结果含名称、记录数、来源系统、页数、时间、数据集 ID 及受限样例。
- `workbench_combine_datasets` 按给定顺序追加 2 至 16 份列一致的会话数据集。相同输入 ID、来源批次重叠或不同记录列返回错误。可见表格保存经授权读取的页面和记录摘要，同一页面与同一份记录重复采集后，合并要求重新确认。独立来源中业务内容相同的行仍会保留。采集范围由调用者核实。
- `workbench_capture_visible_table` 可保存 `page_evidence`。证据来自顶层文档明确的当前页标记和总量文本，包含页码、总页数、总记录数与查询摘要。查询摘要考虑页面路径、查询参数和表格列。在同一回合再次读取同一标签的相同表格内容时返回原数据集 ID。直接提交的记录不生成分页证据。
- 合并时传 `verify_pagination: true` 可验证 1 至 16 份逐页数据集。宿主要求同一标签及同一查询范围、页码从 1 到末页连续且唯一，以及真实保存行数和页面声明总数一致。通过后按页码合并并保存 `coverage.status=complete`；失败时返回缺口，原批次仍可读取。游标、虚拟滚动和无明确总量的页面没有这个全量证明。
- 来源地址若提供，必须符合当前工作台会话的允许来源。保存的来源地址移除查询参数和片段。数据集内容按字段名称过滤常见凭据字段。宿主保存工具接收调用方提供的记录，本身不会抓取或证明源系统实际返回了这些记录。
- `workbench_list_datasets` 返回最近十项匹配的摘要，可按名称检索。使用同一个 `wb_session_id` 重建工作台桥接时可读取此前已发布的数据集。
- `workbench_export_excel` 需要显式提供 `dataset_id` 或 `records_json`。空数组是明确给出的空输入。无效数据或不存在的数据集返回失败结果。按 ID 生成的工作簿在汇总页写入数据集 ID、来源地址和页数。工作台导出保留业务字符串的文本类型。
- 数据集文件读写和 Excel 生成在工作线程执行。取消可能发生在本地文件操作期间，已经提交的数据集可以在后续回合查找。交付事件仅在成功完成导出并收到结果之后发送。
- 旧回合产生的 `tmp/raw_records.json` 不进入清单。已授权页签的表格采集、会话再绑定、跨数据集核对与双格式报告按 [S_03](S_03_cross_system_reconciliation.md) 执行。
- `workbench_count_dataset` 接收同会话的数据集 ID，可按给定列分组，并按实际日期列逐日、逐周或逐月计数。周以周一作为起始日。统计结果登记新的数据集 ID，并保留原数据集引用、输入记录数及因日期无效排除的记录数。未知粒度或字段错误返回失败。
- `workbench_render_count_chart` 接收按时间聚合的结果 ID，通过 `ui.trend` 展示折线图。单图最多展示 2000 个时间点和 12 个分组。 `workbench_generate_word_summary` 接收同一统计结果 ID，可独立生成校验后的 Word 文件。图表与 Word 都读取已保存的统计结果，生成文件不会重新采集或计算数据。

## English summary

Workbench host tools store independently identified datasets inside the current workspace session. Dataset summaries remain available when the bridge is recreated with the same session ID. Excel can export an explicitly selected dataset and includes its ID and supplied source metadata in the summary sheet.

Numbered HTML batches may carry page evidence. Verified pagination requires contiguous unique pages, a common tab and query, and an exact row total. The resulting merged dataset records complete coverage.
