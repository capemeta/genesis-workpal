---
id: B_20261209_1513_workbench_split_browser_discovery
title: 分开启动时的工作台浏览器发现
type: B
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-09
modules:
  - jiuwenswarm/agents/harness/common
  - jiuwenswarm/genesis_automation
  - jiuwenswarm/genesis_workbench
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench
files:
  - jiuwenswarm/agents/harness/common/electron_sideview.py
  - jiuwenswarm/genesis_automation/mcp_executor.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/workbench_context_rail.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/useWorkbenchStore.ts
designs:
  - D-20261208-1005-workbench-cross-system-office
---

# 分开启动时的工作台浏览器发现

云视频列表显示 3 页、30 条。一次分开启动的协同回合只从页面上下文登记了首屏 10 条，未挂载翻页能力。桌面端已发布发现心跳，但工作台复用了任务空间的浏览器发现开关。给独立诊断进程开启该开关后，实际页签的 Playwright 快照读到第 2、3 页的链接，点击后逐页提取到各 10 条记录。页面是服务端还是客户端渲染，与这次挂载失败无关。

本机工作台的实时浏览器调用单独读取发现信息，生成只传给浏览器子进程的配置。任务空间的默认发现策略沿用原契约。协同回合检查最新连接信息，桌面端晚启动或重启后的同一会话可重建工具挂载。连接缺失时流式协议通知侧栏和模型，处理已有文件及数据的能力仍可使用。工具列表缺少快照或点击时，返回浏览器启动错误。详见 [工作台统一执行契约](../../specs/jiuwenswarm/genesis_workbench/S_01_read_only_execution.md)。

Windows 后端回归 98 项、前端行为验证 15 项、Electron 页签和工具策略 27 项通过。覆盖发现文件新鲜度、强制托管驱动、进程环境隔离、同一会话连接重建和侧栏提示。

分开运行隔离 Electron 与工作台 HTTP 入口，双方仅通过发现文件交换浏览器配置，均未设置任务空间的浏览器发现开关。真模型通过 Playwright 逐页核验并合并 3 页共 5 条模拟预约，生成趋势图、Word 统计说明并正常结束。检查同一后端进程的任务空间发现仍未自动启用。真实云视频已返回登录页，修复后的完整回合使用模拟列表验证。

## 后续复现：主 Agent 驱动模式阻断工作台

桌面标签和发现文件均有效，工作台回合仍报告浏览器未连接。根因是协同执行虽关闭任务空间的 `JIUWENSWARM_ELECTRON_BROWSER` 要求，但通用 Electron 发现仍拒绝非 `remote` 的 `BROWSER_DRIVER`。主 Agent 浏览器子代理启用后会在 AgentServer 进程设置 `BROWSER_DRIVER=managed`；工作台继承了该全局选择，尚未启动目标 MCP 就把 Electron 判为不可用。

工作台本机分支现在直接消费 Electron 子进程注入的权威端点，或读取新鲜的 Electron 心跳文件，并忽略主 Agent 的 `BROWSER_DRIVER` 和通用 resolver 配置。配置只写入工作台自己的 MCP 子进程环境，AgentServer 的 `os.environ` 保持原值。通用任务空间发现路径仍默认尊重 `managed`、`extension` 等驱动选择。

修复后，工作台发现及工具装配的定向回归 95 项通过，覆盖 `managed`、`extension`、Electron 直接注入和外部后端心跳发现。使用当前桌面端的新鲜发现文件，在临时子进程模拟 `BROWSER_DRIVER=managed`，工作台成功构造精确标签的连接参数，主进程变量仍为 `managed`。页面内真实云证明菜单和列表的用户验收仍待进行。
