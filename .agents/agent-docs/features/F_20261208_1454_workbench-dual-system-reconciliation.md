---
id: F_20261208_1454_workbench-dual-system-reconciliation
type: F
title: 工作台双系统只读采集与 Excel、Word 核对交付
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/channels/desktop/electron, jiuwenswarm/channels/web/frontend/src/genesis/workbench]
files:
  - jiuwenswarm/genesis_workbench/datasets.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/reconciliation.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/genesis_workbench/workbench_context_rail.py
  - jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/useWorkbenchStore.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchApi.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchAiDrawer.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/types.ts
  - jiuwenswarm/channels/web/frontend/tests/workbenchBudgetResume.test.mjs
  - tests/electron/target_mcp_wrapper_policy.test.cjs
  - tests/unit_tests/genesis_workbench/test_workbench_reconciliation.py
designs:
  - D-20261208-1005-workbench-cross-system-office
---

# 工作台双系统只读采集与 Excel、Word 核对交付

## 实施决策

- 工作台桥接接收用户勾选的应用 ID，按服务端目录与专家来源范围解析。每次采集按指定目标获得工作台租约并在结束时释放。Electron 使用固定的顶层 HTML 表格提取器。表格原始行在本机入库，模型收到可选字段和数据集 ID。
- 两个输入先保存，再做明确键值与基数规则的确定性核对。Excel 与 Word 可按格式独立生成和重试。报表引用同一核对结果，并保留两份输入来源。会话恢复从磁盘数据集继续，网页需按当前状态重新确认目标。
- 复用已有工作台工具、SSE 文件卡和本机文件打开方式。任务空间主 Agent 沿用现有运行路径和装配。新报告通过工作台 `outputs/` 交付，资料库归档和移交仍须使用后续产物授权流程。

## 验证与发布条件

- 在 Windows 上通过真实 Electron、Playwright MCP 和工作台 FastAPI 路由读取两个不同本机来源的 HTML 表格。脚本模型按两份实际采集 ID 生成报告。工作台桥接重建后仍能读取同一会话数据，另一身份尝试恢复时被拒绝。独立打开 Excel 和 Word 后核对统计数值与原生图表。
- 定向验证通过 130 项 Python、26 项 Electron 和 6 项前端测试。并行联调在同一 Electron 实例中维持任务空间的真实浏览器 MCP 会话，同时完整运行工作台双来源核对。任务空间 MCP 浏览器能持续读取自己的页面，其工具列表没有工作台工具。联调使用本地站点与脚本模型。
- 仓库既有浏览器集成夹具的打包缺少 SVG loader。仅在临时运行器补齐 SVG 资源处理后，真实 Electron 集成测试通过，覆盖任务空间多个浏览器会话、UI 切换和持久会话。实际测试范围以该夹具提供的模拟页面为准。
- 真实业务系统、多页或虚拟滚动全量采集、在线模型及整套主 Agent 的响应时延、错误率和取消成功率仍待验收。浏览器并行联调只覆盖主 Agent 的浏览器入口。

[当前实现契约](../specs/jiuwenswarm/genesis_workbench/S_03_cross_system_reconciliation.md)
