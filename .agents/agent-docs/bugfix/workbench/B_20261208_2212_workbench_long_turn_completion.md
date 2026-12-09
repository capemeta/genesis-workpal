---
id: B_20261208_2212_workbench_long_turn_completion
title: 工作台长任务收尾和浏览器冷启动
type: B
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-08
modules:
  - jiuwenswarm/genesis_workbench
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench
files:
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/workbench_context_rail.py
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/useWorkbenchStore.ts
designs:
  - D-20261208-1005-workbench-cross-system-office
---

# 工作台长任务收尾和浏览器冷启动

## 现象与根因

云视频真实页面的一次冷启动中，浏览器 MCP 的初始化约 19 秒，超过原先工具发现共用的 15 秒。热启动后，工作台成功逐页采集 30 条记录并生成分组折线与 Word。模型在交付后继续调用工具，最终碰到原有 18 轮预算，执行流呈现普通错误而未返回总结。同一工作台会话的后续请求可直接利用已交付结果给出总结。

## 实施决策

将握手和列举工具的超时分别计时。工作台单回合增加至 50 轮，给跨页、跨系统和多文件任务留出预算。提示词要求复用已取得的证据，在满足交付要求后直接总结。触顶由 SDK 尝试一次禁止工具调用的总结，客户端和持久化记录使用 `turn.incomplete`。工具已经产出的文件和图表保留，用户可在同一会话要求继续。预算、提示词及终态均由工作台桥接层和侧栏消费。当前生效契约见 [工作台本机统一执行契约](../../specs/jiuwenswarm/genesis_workbench/S_01_read_only_execution.md)。

## 验证

- Windows 后端定向回归 90 项通过。用实际 SDK 和可控模型把预算降至一轮，确认触顶后发起的总结请求没有工具、终态为 `turn.incomplete`，且数据集与终态记录仍在会话中。
- 工作台前端行为回归 18 项通过，覆盖触顶提示、已交付 Word 及有效总结保留。
- 隔离 Electron 中运行传统三页 HTML 表格与真实配置模型。人为延迟浏览器 MCP 初始化 19 秒后，工作台仍采集并合并全部 5 条模拟记录，交付图表与 Word，返回总结与 `turn.done`。
- 云视频真实页面上的 30 条和 4 个业务类型来自修复前的交付校验。修复后的收尾通过上述隔离验证。当前已打开的旧后端仍需重新加载后才会采用新规则。
