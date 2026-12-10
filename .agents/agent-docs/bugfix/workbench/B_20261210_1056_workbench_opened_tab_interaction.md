---
id: B_20261210_1056_workbench_opened_tab_interaction
title: 工作台聊天打开应用后浏览器操作落在起始标签
type: B
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-10
modules: [jiuwenswarm/genesis_workbench]
files:
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/workbench_context_rail.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - tests/unit_tests/genesis_workbench/test_workbench_tab_opening.py
designs: [D-20261209-1528-workbench-universal-multitab-and-atomic-tools]
---

# 工作台聊天打开应用后浏览器操作落在起始标签

## 现象与根因

工作台会话中，助手打开百度并取得标签 ID。随后 `browser_snapshot` 仍读取政务平台，百度页面快照里的输入框引用被送到政务平台进行匹配，输入失败。助手分别使用实际 `tab_id` 和目录 `app_id` 调用 `workbench_switch_target`，两次收到 `TARGET_NOT_IN_ALLOWLIST`。最终另开临时结果页。

开页回执只把新标签登记到 Python 宿主的回合授权中。旧切换工具查询的是 MCP 启动时的 CDP TargetID 集合，新的工作台标签身份未进入这个静态集合。`activate=true` 由客户端在回合完成后处理，回合中的工具寻址需要独立实现。

## 修复与验证

按已确认设计的显式寻址方向，协同模式 `browser_*` 可传本轮已授权 `tab_id`。每次调用由宿主解析应用身份及来源，复用 Electron 精确标签租约和现有 MCP 动作护栏。模型使用同一标签的浏览器快照和控件引用继续操作。当前契约见 [S_01](../../specs/jiuwenswarm/genesis_workbench/S_01_read_only_execution.md)。

Windows 本地运行 `tests/unit_tests/genesis_workbench` 与 `tests/unit_tests/genesis_automation`，129 项通过。回归通过运行时回合入口模拟开页回执和浏览器传输，检查目录应用与临时网页的快照、输入落点、应用身份和来源、连接释放及过期授权。运行 Electron 的 `target_mcp_wrapper_policy.test.cjs` 和 `workbench_views.test.cjs`，30 项通过。桌面端实际百度搜索需加载本次代码后复验。
