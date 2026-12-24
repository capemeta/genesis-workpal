---
id: F_20261218_0728_workbench-calculation-delivery
type: F
title: WorkPal P3 确定性计算、跨源核对与可验证交付
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/genesis_automation, jiuwenswarm/channels/desktop/electron, jiuwenswarm/channels/web/frontend/src/genesis/workbench]
files:
  - jiuwenswarm/genesis_workbench/measurement.py
  - jiuwenswarm/genesis_workbench/analysis.py
  - jiuwenswarm/genesis_workbench/reconciliation.py
  - jiuwenswarm/genesis_workbench/word_report.py
  - jiuwenswarm/genesis_automation/excel_exporter.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/history_store.py
  - jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs
  - tests/unit_tests/genesis_workbench/test_workbench_calculation_evidence.py
  - tests/unit_tests/genesis_workbench/test_workbench_execution_acceptance.py
designs: []
design_note: 按用户确认的 WorkPal 应用助理实施计划 P3 开发。
---

# WorkPal P3 确定性计算、跨源核对与可验证交付

[实施计划 P3](../../../docs/workpal/应用助理/应用助理开发实施与验收计划_2026-12-17.md#p3) · [会话数据集契约](../specs/jiuwenswarm/genesis_workbench/S_02_session_datasets.md) · [跨系统核对](../specs/jiuwenswarm/genesis_workbench/S_03_cross_system_reconciliation.md) · [取件与移交](../specs/jiuwenswarm/genesis_workbench/S_04_report_handoff_and_skills.md)

## 实施决策

- 精确分组按字段口径读取已保存的数据集，固定输入 ID、数据摘要、分组、日历范围、单位和计算参数。原始十进制量使用有理数计算，按分组键独立重建输入并复算。金钱保留有效小数，均值保留四位小数，百分比保留两位。源系统时间戳使用自身日历时区。证据记录参与行、排除理由和已计算的结果。长尾显示限制只影响预览与图表。
- 逐键核对独立记录仅左、仅右、重复、无效键、值差异和无法比较。相同总额仍逐项比较。只有两侧覆盖、应用地址、业务粒度、带 UTC `as_of` 的实际筛选值和字段比较通过，才显示已核验。对不匹配的快照范围，保留实际观察和待核验提示。数值字段要求同一明确单位，多币种分开计算。
- Word 与 Excel 读取同一已发布结果。各自从暂存文件回读可见指标、明细、来源和适用的图表内容后提交。文件校验和业务核验分别记录。证据不足或有冲突时交付带状态提示的复核件，回合收敛到待核验。文件生成失败保留已保存结果，允许独立重试。
- 报告卡片走受校验的下载入口，记录业务结论之外的文件完整性。交付后更改的文件拒绝下载。初期使用当前回合已授权的业务系统，不分发 Studio 配置。SQL 的统计、关联和 LIMIT 结果保留来源和查询定义，适用于探索与复核。

## 验收

验收数据使用人工预先固定的业务答案，并通过同一套 WorkPal HTTP 路由和 MCP 工具运行测试。零售源为页码 HTTP 接口，账本源为不同本地来源的游标接口，两者使用不同键和值结构。政务与仓储使用独立固定样本。

| 用例 | 实际核对 |
|---|---|
| 零售订单 | 历史稳定快照包含退款，三单净额 25.25 元。重复运行对应的结果行摘要一致。Word 与 Excel 回读合计一致 |
| 源系统对账 | 三项一致可以完成。等额但键值变化时发现一项值不同、左右各一项独有。明细全部一致但来源时点不同时显示证据不足 |
| 政务与仓储 | 399 条对照四个部门、六个状态和 24 个交叉格。仓储分子分母分别汇总为 10 和 12，结果 83.33%。零分母、空值及期末边界单独断言 |
| 故障注入 | 重新打开可解压但数字被改写的 Excel、删除必需表格的 Word、下载前修改文件内容、撤销引用系统权限及丢失一致性证据 |

在 `d118bcef3` 上已有的 P0–P2 工作区改动基础上验证本次候选。

- `python -m pytest tests/unit_tests/genesis_workbench tests/unit_tests/genesis_automation` 共 149 项通过，包含真实 Chromium 和 MCP 的 WorkPal HTTP 验收。
- `node --test` 的桌面采集、权限、视图、观察与恢复五组套件共 40 项通过。
- 前端双语文案、工作台反馈与历史引用三组测试共 24 项通过，`npm run build` 构建成功。
- `review-fix-rereview` 两轮。首轮补上文件首屏核验状态、图表引用复核和下载摘要。复审补上源权限变化拒绝取件，以及模型跳过显式对账时阻止成功摘要。最终核对授权、取数、逐键复算、文件暂存、终态、发卡和取件链路。

验收范围限本地 Chromium、MCP、WorkPal 运行服务和 Office 文件结构。未覆盖客户生产数据、安装包、Office 实际排版、任意 SQL 的业务正确性或跨时区换算。逐值对账要求一对一，旧多对一继续提供关联键检查。源系统需履行固定快照和同一时点语义，尤其要保证业务筛选代表相同人群和范围。

本实施记录与索引已同步。全仓文档检查仍受既有 `F_20261209_1122_mcp-api-v2.md` 的空设计列表缺少 `design_note` 影响。
