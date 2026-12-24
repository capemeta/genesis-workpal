---
id: F_20261217_2320_workbench-collection-evidence
type: F
title: WorkPal P2 通用采集与覆盖证据
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/genesis_automation, jiuwenswarm/channels/desktop/electron, jiuwenswarm/channels/web/frontend/src/genesis/workbench]
files:
  - jiuwenswarm/genesis_workbench/datasets.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchAiDrawer.tsx
  - jiuwenswarm/genesis_automation/excel_exporter.py
  - tests/electron/workbench_collection_integration.cjs
  - tests/unit_tests/genesis_workbench/test_workbench_execution_acceptance.py
designs: []
design_note: 用户确认的独立实施计划位于 docs/workpal 应用助理专题。
---

# WorkPal P2 通用采集与覆盖证据

[实施计划](../../../docs/workpal/应用助理/应用助理开发实施与验收计划_2026-12-17.md#p2) · [会话数据集契约](../specs/jiuwenswarm/genesis_workbench/S_02_session_datasets.md)

## 使用及边界

| 来源 | 当前行为 |
|---|---|
| 提供固定快照的授权 GET 接口 | 采集端核对实际确认的筛选和同一快照，按页码、偏移量或显式游标读取。来源证据和存储校验通过后，侧栏显示「已核对来源查询快照」 |
| 无固定快照的列表接口、传统 DOM 分页 | 执行受控观察，记录已保存记录、页序和上限。页码连续、总数相等也保留未核验状态。旧 POST 响应可读取已观察的内容 |
| 虚拟列表 | 标记只覆盖已观察视口，保留当前可读行，提供正式导出或可核验接口的下一步 |
| CSV、TSV、Excel、JSON 导入 | 文件本身可复算。文件解析成功无法证明它包含业务系统全部记录 |

业务统计和文件交付读取当前会话的数据集。明确的全量采集请求需要当轮通过来源核验，即使模型未调用采集工具也会结束为待核验。采集失败时保留已保存的观察数据，清除成功摘要并标出原因。历史结果保留采集范围提示。Excel 与 Word 的范围说明随文件保存。SQL 选择、连接或 LIMIT 的输出范围要独立核验。

## 来源接口接入

该契约为可选适配方式。已有来源可以继续提供已观察结果，也可以通过业务系统正式导出补充证据。接入方承诺在用户授权范围内固定查询快照。快照失效需要返回明确错误。响应头为 `X-WorkPal-Collection: 1`，JSON 响应附带 `workpal_collection`。示例为第一页。

```json
{
  "data": {
    "rows": [{"id": "001"}]
  },
  "workpal_collection": {
    "snapshot": "orders-20261217T1400Z",
    "items_path": "data.rows",
    "grain": "order",
    "key": "id",
    "key_digest": "7eb380318203cc3acbecd69f7c13b5525d304191bb8819b9bab13f0624709ce9",
    "filters": {"team": "A"},
    "start_row": 0,
    "next": "2",
    "total": 2
  }
}
```

- `filters` 表示来源实际生效的业务筛选，必须同时匹配用户确认范围及原请求。隐式或额外筛选造成失配时停止。集合仅覆盖当前用户有权读取的查询。应用端计算相对日期时须将解析后的固定边界作为查询条件。
- `start_row` 从 0 开始并按实际返回行数连续增长。`next` 必须是明确的分页位置或不透明游标。末页明确返回 null。`total` 为安全整数或 null。空集需要第一批明确终止且记录数组有效。
- 采集从首页开始。后续 GET 保留原业务参数，在同源的原接口传递 `workpal_snapshot`。来源须执行指定快照。快照、粒度、主键或声明总量变化时停止。已通过检查的前缀可以查看，每次重新采集建立独立批次。
- 来源用查询稳定顺序下的全量业务键生成 `key_digest`，取紧凑 JSON 数组的 UTF-8 SHA-256。业务主键使用原始字符串或安全整数，每页声明同一个摘要。末页到达后由浏览器采集器与 Python 数据集层分别复算。示例摘要对应 `["001","002"]`。
- 数据集保存页行数、收到的行数、键路径、粒度、终止证明、快照、范围、业务键与落盘内容摘要。旧的页码拼接和没有来源证明的历史数据按现有证据判定。
- 采集器分开限制页数、行数、字节和时间。快照令牌只存在本次浏览器调用中，失败后从第一页重新取同一查询。采集期间字段值的一致性依赖来源冻结查询快照的实现，业务值的独立对账留给 P3。

## 验收和审查

以 WorkPal 实施计划 P2 和会话数据集契约为判断依据，对工作区 P2 候选进行了实机浏览器验收及两轮审查、修复和复审。

| 系统及路径 | 运行验证 |
|---|---|
| 页码订单服务、游标工单服务 | 真实 Chromium 验证稳定快照完整读取、无总量的游标终止、合法空集、遗漏位置、重复主键、游标环、等量换键、快照变化、隐藏筛选冲突、错误响应和采集配额 |
| 传统表格、虚拟列表 | 真实 Chromium 验证页码连续、漏页、重复、多个「下一页」控件和虚拟视口。匹配行数的传统分页仍显示待核验，虚拟视口显示已观察行 |
| WorkPal 会话入口 | 通过 HTTP、真实 MCP 和 Chromium 读取来源，检查事件、原子落盘、重新载入后的数据和终止证明。另测模型未读来源就宣称全量时，拦截说明和 Excel 交付并保存待核验状态 |
| 数据集及展示 | 覆盖旧历史降级、落盘篡改、写入失败保留旧结果、未核验报告阻断，以及前端历史和双语文案回归 |

- Python 的 `tests/unit_tests/genesis_workbench` 和 `tests/unit_tests/genesis_automation` 共 **143** 项通过。
- `node --test` 运行采集、桌面视图、包装器权限、页面观察和运行页恢复五个套件，共 **40** 项通过。
- 前端 `test:i18n-locales`、`test:workbench-ux-helpers`、`test:workbench-history-mentions` 共 **24** 项通过。

首轮审查修复了等量换键、分页控件不唯一、读取预算和旧覆盖标记的问题。后续复审核对了会话授权、来源、持久化、反馈和交付的连贯性，补上当轮缺失来源核验时的终态与交付守卫。验收使用本地测试系统。客户环境与安装包、全容限矩阵、来源值独立对账和虚拟列表跨视口采集均需单独验证。跨中断采集重新开始，正式导入文件继续按文件范围解释。相对日期以来源解析出的固定筛选为准，WorkPal 尚未提供跨系统的日期口径转换。
