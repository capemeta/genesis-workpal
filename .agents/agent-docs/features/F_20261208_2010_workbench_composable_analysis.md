---
id: F_20261208_2010_workbench_composable_analysis
title: 工作台可组合的当前页统计与办公交付
type: F
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-08
modules:
  - jiuwenswarm/genesis_workbench
  - jiuwenswarm/channels/desktop/electron
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench
files:
  - jiuwenswarm/genesis_workbench/analysis.py
  - jiuwenswarm/genesis_workbench/datasets.py
  - jiuwenswarm/genesis_workbench/profiles/default_workbench_agent.yaml
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/workbench_context_rail.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/useWorkbenchStore.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchAiDrawer.tsx
designs:
  - D-20261208-1005-workbench-cross-system-office
---

# 工作台可组合的当前页统计与办公交付

本次实现原设计 §4.1 的单页端到端阶段。实际契约见 [S_01](../specs/jiuwenswarm/genesis_workbench/S_01_read_only_execution.md) 和 [S_02](../specs/jiuwenswarm/genesis_workbench/S_02_session_datasets.md)。旧故障及兼容路径的问题保留在 [故障记录](../bugfix/workbench/B_20261208_1919_current_page_trend_closure.md)。

## 实现决策

- 默认执行将单页分析交给工作台 Agent，保留旧的客户端统计用于兼容路径。工作台上下文给出采集、统计、绘图和追加 Word 的例子，工具参数和回执用于选择操作和判断结果。
- 协同模式的结构化读表复用当前工作台会话已注册的 MCP 工具，避免为同一目标再申请浏览器连接。读表依据页签范围和已校验的来源，按表头、序号或唯一可见表格采集。只读模式保留短连接和多个已授权目标的原有行为。
- 取数、确定性计数、显示图表和 Word 交付可分别调用。计数实现于工作台内部模块，沿用会话数据集文件，原始记录和派生结果使用独立 ID。图表和 Word 从同一统计结果构建。按周时以周一开始，非法日期计入排除数。
- 已展示的图表及已交付文件随中止消息保留。代码和配置限定在工作台入口、宿主的工作台模式和工作台前端，其他浏览器模式仍按各自工具策略装配。

## 验证与已知边界

- Windows 下通过 54 项工作台与浏览器接入 Python 测试、29 项 Electron 工作台与浏览器面板测试、20 项前端状态测试。覆盖传统 HTML 表格、同页按周计数、相同结果生成折线和 Word、晚到结果、用户中止和目标授权。
- 使用真实 Electron 和工作台 HTTP 回合入口，分别以只读和协同模式打开本地模拟的传统 HTML 预约列表。模拟模型分别调用读表、周统计、Word 和图表，已验证两段周统计为 2 条和 1 条，Word 明细合计为 3 条。模拟网页的凭据测试列未进入数据集。真实业务页和真实模型的选路待复测。
- 协同模式端到端回合能完成并交付。关闭测试会话时观察到 stdio 客户端的跨任务关闭警告；未调用本次新增能力的协同对照回合也复现了该警告。共享客户端的生命周期实现保持现有契约。
- 本次覆盖当前页。HTML 多页合并、断点继续批次和更多加工、图表及交付类型沿原设计分阶段实施。
