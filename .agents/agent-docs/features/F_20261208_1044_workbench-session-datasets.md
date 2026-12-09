---
id: F_20261208_1044_workbench-session-datasets
type: F
title: 工作台命名数据集与 Excel 来源追溯
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/genesis_automation]
files:
  - jiuwenswarm/genesis_workbench/datasets.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/workbench_context_rail.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/genesis_automation/excel_exporter.py
  - tests/unit_tests/genesis_workbench/test_workbench_datasets.py
designs:
  - D-20261208-1005-workbench-cross-system-office
---

# 工作台命名数据集与 Excel 来源追溯

## 实施边界

- 共享 `AgentRuntime.stream_agent()` 会回到通用回合准备和会话解析路径。该路径按租户使用通用会话目录，并在技能准入有变化时触发跨渠道技能刷新。当前接入沿用工作台桥接与专属工具。工作台导出显式启用 Excel 的文本单元格模式和来源标记，原有导出调用沿用默认行为。
- 结构化数据从回合临时单槽改为工作台会话内的命名数据集。数据和元数据提交成功后才返回 ID。导出支持显式 ID，保留本轮最近一次成功保存作为无参数导出的便捷入口。按 ID 导出的 Excel 包含数据集来源说明。
- 当前发布门槛仍由总体设计约束。已保存的数据集可以由同一个服务端会话引用。工作台前端的完整恢复、目标授权、双源确定性加工、跨格式输出和主 Agent 同跑负载须分别验证后进入复合能力发布。

## 验证

- Windows 定向 pytest 覆盖工作台、自动化、Runtime SDK 和 HTTP Server。新增回归覆盖同名数据集、跨会话拒绝、缺省参数、大小限制、发布失败后的已保存数据，以及重新打开 Excel 检查内容、单元格类型与来源。
- 使用隔离的 Electron、Playwright MCP、FastAPI 和真实 `DeepAgent` 桥接配合脚本模型，第一轮读取本地测试页并保存订单与客户两份合成数据。销毁并重建桥接，同一会话在第二轮找到第一份数据集，生成 Excel，重新打开核对只包含订单数据和其数据集 ID。测试目录没有任务空间会话记录。该验证使用一个浏览器目标与合成记录，未接入真实业务系统。

[工作台会话数据集契约](../specs/jiuwenswarm/genesis_workbench/S_02_session_datasets.md)
