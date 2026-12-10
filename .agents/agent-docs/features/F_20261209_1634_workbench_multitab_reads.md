---
id: F_20261209_1634_workbench_multitab_reads
type: F
title: 工作台聊天开标签、跨页采集与核对
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-09
modules:
  - jiuwenswarm/genesis_workbench
  - jiuwenswarm/channels/desktop/electron
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench
files:
  - jiuwenswarm/genesis_workbench/tab_opening.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/workbench_context_rail.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/genesis_workbench/datasets.py
  - jiuwenswarm/channels/desktop/electron/workbench_views.cjs
  - jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchAiDrawer.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchMentionMenu.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/useWorkbenchStore.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchApi.ts
designs:
  - D-20261209-1528-workbench-universal-multitab-and-atomic-tools
---

# 工作台聊天开标签、跨页采集与核对

协同模式下，聊天可以请求在后台打开用户通过 @ 选择的目录应用或消息中给出的完整网址。显式网址支持内网域名、自定义端口及私有地址，但拒绝本机回环、链路本地、保留、组播、未指定和云元数据目标。目录应用沿用当前工作台的桌面认证逻辑。打开回执绑定活动会话和回合，宿主按标签实例复核应用身份与页面来源。临时网页使用独立分区，并固定到初始顶层来源。

Agent 可组合查看链接、跟随已观察链接、提取表格、核对数据集和生成 Excel。链接读取包含当前屏幕以外已渲染的分页区。每页单独保存。对带有明确当前页和总量提示的 HTML 列表，宿主能按页码与总记录数核验合并结果。有效契约见 [S_01](../specs/jiuwenswarm/genesis_workbench/S_01_read_only_execution.md)、[S_02](../specs/jiuwenswarm/genesis_workbench/S_02_session_datasets.md) 和 [S_03](../specs/jiuwenswarm/genesis_workbench/S_03_cross_system_reconciliation.md)。

## 实施取舍

开页请求和回执复用现有版本化回合协议，由桌面客户端调用现有标签与登录入口。当前版本实现的是开页回执和精确目标读取，并以每页的数据集元数据和已验证的合并结果持久化分页证据。设计中的独立桌面控制面、持续采集清单、无页码或无总量的全量证明及跨回合临时页授权仍待实现。协同模式可执行显式标签上的同源 HTML 链接导航。其他控件及跨标签写操作由后续阶段接入。

## 复审

检查范围涵盖工作台聊天选取、回合授权、桌面打开、租约和来源复核、分页保存、双系统核对及交付。复审修复了主标签重复取得独占租约、屏幕外分页链接在快照截断中丢失、浏览器连接或授权错误被当成文件写入失败、开页请求超时后迟到的临时标签残留、Chromium 107 不支持 `AbortSignal.any` 的兼容问题，以及主 Agent 的 `BROWSER_DRIVER=managed/extension` 误阻止工作台发现 Electron 的问题。工作台策略仅作用于工作台独立 WebContents 与 MCP 会话，Electron 主窗口的 RFC 8252 外部弹窗路由、任务空间 BrowserView 的浏览器与工具策略分别保留。新增回执和工具均由工作台入口挂载，任务空间浏览器的工具过滤与启动链路纳入回归。

## 跨标签浏览器交互

2026-12-10，协同模式的浏览器工具接入 `tab_id` 寻址。打开目录应用或临时网页后，可在原标签中获取快照、点击或输入。宿主复用浏览器 MCP 和 Electron 标签租约，按当前回合授权核验目标身份和来源。在同一个标签上的后续交互复用连接，前台显示仍由开页请求的 `activate` 控制。历史失败与本次回归证据见 [跨标签交互故障记录](../bugfix/workbench/B_20261210_1056_workbench_opened_tab_interaction.md)。

## 验证

- Windows 真实 Electron 和 Playwright 使用两个隔离的本地业务站点。A 的三页列表含 5 条记录，分页区在首屏之外。按精确标签采集，漏一页时拒绝全量核验。补齐后合并、与 B 核对并生成 Excel，回读工作簿核对。验证时同应用另一标签保持原页，站点发起到未授权来源的重定向在网络请求阶段被拦截。
- 使用独立工作台会话检查合法回执、跨账号、跨回合、重复回执、中止和超时。模拟桌面传输检查目录应用和临时地址在后台打开，应用入口保持原标签。
- 前端回归覆盖开页等待被中止后 Electron 才完成打开的情况，确认迟到的临时标签关闭并从工作台状态移除。
- 前端开页回归在移除 `AbortSignal.any` 后运行，验证受支持的 Chromium 107 基线仍可回传开页回执。
- 真实业务系统的组织 SSO、登录等待和实际视频办的分页标记需在已登录的桌面环境验收。
