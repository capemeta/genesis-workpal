---
id: F_20261208_1032_workbench-read-only-first-stage
type: F
title: 工作台跨系统办公第一阶段的只读执行与隔离验证
author: caoshouling
author_email: 1046757614@qq.com
modules:
  - jiuwenswarm/genesis_workbench
  - jiuwenswarm/genesis_automation
  - jiuwenswarm/channels/desktop/electron
  - jiuwenswarm/channels/web
files:
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/genesis_automation/mcp_executor.py
  - jiuwenswarm/channels/desktop/electron/workbench_views.cjs
  - jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs
  - jiuwenswarm/channels/web/app_web.py
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/useWorkbenchStore.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchApi.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchAiDrawer.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/types.ts
designs:
  - D-20261208-1005-workbench-cross-system-office
  - D-20261207-2255-workbench-skill-runtime-unification
---

# 工作台跨系统办公第一阶段的只读执行与隔离验证

## 实施与选择

- 共享 Runtime 前置探针验证了两个阻塞项。工作台回合触发技能准入变更时，Web 主 Agent 和工作台技能各刷新一次。工作台会话标识通过现有通用历史解析后得到 `profile/agent/sessions/` 下的路径。因此本期通过工作台桥接层交付只读能力。共享 Runtime 接入保持待验证状态。
- 工作台只读浏览器由专有工具在一次调用内获得和释放 Electron 连接。同时统一了 MCP 与工作台自动化的页签租约裁决。浏览器子进程采用选定的环境变量，避免浏览器发现修改共享进程配置。快照只面向当前工作台目标及其来源。
- 工作台终态使用明确的 SSE 事件。会话内复用的宿主工具在每轮连接新的事件接收端。断流和失败保留已到达的产物并显示错误。取消需带回合 ID。会话回合事件独立落盘。当前文件交付作用域收紧至会话目录。回放工具的 RPC 错误作为失败返回。

## 验证与后续边界

- Windows 上使用隔离 Electron 配置、本地测试页、真实 Playwright MCP、FastAPI 路由和锁定的 `DeepAgent`，以脚本模型驱动同一工作台会话连续两轮。两轮均实际读取测试页标题、通过现有工具生成 Excel、收到产物和 `turn.done` 事件，并写入独立工作台回合记录。两份工作簿均重新打开并核对了测试数据，隔离目录中未出现任务空间会话活动记录。
- 定向 Python 128 项、Electron 26 项、前端状态机 5 项通过。覆盖工作台取消、跨轮产物、断流、租约、任务空间浏览器和 Runtime SDK 的既有行为。
- 上述证据覆盖本机个人版的第一阶段只读能力。线上模型、实际工作台 UI、主 Agent 负载同跑、共享 Runtime 接入仍待联调。完整对话恢复、多系统中间产物清单、Office 复合交付及可回放技能协议按总体设计分阶段验收。

[工作台只读执行契约](../specs/jiuwenswarm/genesis_workbench/S_01_read_only_execution.md)
