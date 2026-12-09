---
id: F_20261208_2116_workbench_runtime_only
title: 工作台统一执行入口与可组合的多页采集
type: F
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-08
modules:
  - jiuwenswarm/genesis_workbench
  - jiuwenswarm/channels/desktop/electron
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench
files:
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/router.py
  - jiuwenswarm/genesis_workbench/assistant.py
  - jiuwenswarm/genesis_workbench/skills_recorder.py
  - jiuwenswarm/genesis_workbench/workbench_context_rail.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/genesis_workbench/datasets.py
  - jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_views.cjs
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/useWorkbenchStore.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchAiDrawer.tsx
designs:
  - D-20261208-1005-workbench-cross-system-office
---

# 工作台统一执行入口与可组合的多页采集

## 实现决策

- 工作台对话统一使用独立的 DeepAgent 流式回合。移除前端逐步规划循环、关键词统计、旧规划 HTTP 接口及专用 Electron 读表旁路。服务启动失败直接显示错误。运行流使用 SSE 心跳维持连接。取消按回合确认，保留已收到的图表与产物，并允许在同一会话开始新回合。迟到的历史保存响应不能切回用户已离开的聊天。
- 浏览器范围来自已授权应用目录与专家权限交集。手动打开到其他来源时，工作台拒绝将该页面用于工具操作或读取结果。协同模式复用回合内的 Workbench MCP 连接并释放租约。只读模式保留短连接及多系统授权。任务空间主 Agent 的装配、通用工具和浏览器策略沿用各自入口。
- SDK 的空 shell 白名单会放行命令，工作台移除宿主机通用命令工具。办公和本地加工通过工作台受控能力按数据集 ID 调用。对话中的高风险浏览器提交在页面由用户完成，已编译流程的人机检查点继续使用回合绑定的审批。
- 采集每页后保存命名数据集。合并工具支持列一致的多份记录，保留原始行和来源 ID。登记外部记录明确与取数区分。导出要求显式提供数据集 ID 或记录。
- 新录制统一经过结构化预览与编译，旧版已保存的说明文件仍可查询。录制不把同时发生的网络请求直接加入执行计划。会话流程只有可核实的导航回合可直接保存。多步分析仍可按已支持的场景保存为核对技能。

## 验证范围

- Python、Electron 和前端回归覆盖工作台、自动化技能、任务空间 Electron 接入、前端中止及历史会话。
- 本地隔离 Electron、实际 Playwright MCP 和 Workbench HTTP 回合验证了单页只读，以及协同模式下两页传统 HTML 的采集、合并、出图和 Word 交付。协同用例的两页分别有 3 条和 2 条数据，图表与 Word 均使用合并后的 5 条记录。工具调用由模拟模型发起。
- 用户业务页面上的真实模型选路尚待验证。逐页采集由模型协调，工具回执提供页面记录数与合并来源。页面重定向后会屏蔽范围外结果，浏览器自身仍按站点规则发起请求。

现行契约见 [统一执行](../specs/jiuwenswarm/genesis_workbench/S_01_read_only_execution.md)、[会话数据集](../specs/jiuwenswarm/genesis_workbench/S_02_session_datasets.md)及[交付与技能](../specs/jiuwenswarm/genesis_workbench/S_04_report_handoff_and_skills.md)。
