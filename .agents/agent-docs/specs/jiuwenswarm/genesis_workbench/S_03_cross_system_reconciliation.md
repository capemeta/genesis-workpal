---
id: S_03_workbench_cross_system_reconciliation
type: S
title: 工作台双系统只读核对与办公交付契约
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-09
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/channels/desktop/electron, jiuwenswarm/channels/web/frontend/src/genesis/workbench]
files:
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/genesis_workbench/reconciliation.py
  - jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/useWorkbenchStore.ts
---

# 工作台双系统只读核对与办公交付契约

## 浏览器目标与采集范围

- 本机个人版桌面工作台接受当前应用及用户选择引用的最多四个打开标签。协同模式还可按本轮授权打开新目标。AgentServer 对照个人及当前组织目录解析应用来源，专家 Profile 可以进一步限制来源。客户端快照地址用于页面上下文。
- `workbench_capture_visible_table` 默认读当前标签。跨标签用实际 `tab_id`，并可指定表格序号或列名。宿主在读取前后核对页面地址及来源。表格需要单行、唯一列名且无合并单元格，单次最多 2000 行、40 列。
- `workbench_list_page_links` 查找目标标签已经渲染的同源链接，包括屏幕外的分页区，接受按文字或地址片段筛选。`workbench_follow_link` 仅在协同模式下运行，核对实时 DOM 中存在的同源地址及敏感操作约束。逐页采集和完整性校验见 [S_02](S_02_session_datasets.md)。
- 保存的表格标为 `visible_table`，记录来源应用、去除查询与片段的地址、行数和可供选择的列名。现有手动 JSON 导入标为 `provided_records`。核对工具从当前会话磁盘读取数据集，表格采集工具只向模型返回摘要。

## 核对、发布与恢复

- `workbench_reconcile_datasets` 接受两个同会话的数据集 ID 和各自的关联字段。支持一对一和左多对右一。字符串去除首尾空格并保留大小写和前导零，整数按十进制文本比较。空白及其他类型计入无效记录。结果保留两个输入 ID、字段和核对口径。
- Excel 与 Word 由同一个核对结果生成。Excel 包含按状态统计的原生可编辑图表、关联键明细和来源。Word 使用同一统计口径，列出异常样例和来源。每种格式分别校验并原子发布至 `outputs/<dataset_id>/`。同一核对结果与格式可重复提出交付。已通过文件校验的结果直接复用。失败格式会出现在回合错误内，已经发出的文件卡片继续可用。
- 追加 PPT、选择报告移交以及核对技能的保存与回放见 [S_04](S_04_report_handoff_and_skills.md)。
- 工作台服务端把运行目录绑定到主应用及当前本机身份。已登录身份使用颁发方、租户和主体绑定。未登录使用本机个人身份。前端保存最近一次成功启动的会话 ID，重新打开同一应用和助手后提交给服务端校验。已绑定且存在的命名数据集与报告可再次引用。旧版没有归属记录的目录保留在磁盘。当前恢复范围覆盖数据和交付件，历史对话重建、活动回合续跑和整包移交仍属后续能力。

## English summary

In the desktop Workbench read-only mode, select additional open applications and capture the visible rows of one authorized HTML table per call. Reconcile two same-session datasets with explicit keys, then generate an editable Excel chart and a Word exception report from the same result. The server validates the session owner and application before reopening saved data and reports.
