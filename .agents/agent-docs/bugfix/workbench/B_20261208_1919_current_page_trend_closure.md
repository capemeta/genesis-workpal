---
id: B_20261208_1919_current_page_trend_closure
title: 当前页趋势统计闭环与执行详情保留
type: B
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-08
modules:
  - jiuwenswarm/channels/desktop/electron
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench
files:
  - jiuwenswarm/channels/desktop/electron/workbench_views.cjs
  - jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/useWorkbenchStore.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/pageTrend.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchPageTrendCard.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchAiDrawer.tsx
designs:
  - D-20261208-1005-workbench-cross-system-office
---

# 当前页趋势统计闭环与执行详情保留

## 现象与根因

用户请求分析云视频预约列表当前页并绘制曲线。工作台审计记录显示，兼容路径识别过接口，随后导航并多次点击分页控件，停止前未见实际取数或交付图表的动作。规划接口记录过 `done`，该状态仅表示规划器结束，不能证明图表已交付。截图中的简短说明同时显示规划器把当前页扩大成三页。分页点击本身只改变页面，未留下可以累计或者直接作图的表格数据。

时间轴把实际结果和操作说明放在同一个显示位置，结果到达后优先显示结果。兼容路径中有些步骤还直接替换在途记录，导致旧说明丢失。

## 修复与适用边界

明确请求当前页折线计数时，从指定工作台标签读取表格，按可确定的日期列统计记录数。统计摘要列出样本范围、日期粒度和无效日期条数。读取失败、页面切换、多个表格、无可识别日期或超时可直接结束并说明原因。工作台在本地生成结果，不调用任务空间主 Agent。表格和执行详情的规则见 [工作台本机只读执行契约](../../specs/jiuwenswarm/genesis_workbench/S_01_read_only_execution.md)。

完成或中止后可从消息展开执行详情，查看该回合已记录的说明、结果和用时。保留同一工作台标签内的聊天记录，已结束的旧回合不会重建缺失说明。

## 回归证据

- Windows 下通过工作台前端行为测试，覆盖原提示词、算出的日期点和数量、中止后的迟到结果、多表格失败，以及兼容执行结束后说明和结果并存。
- Electron 工作台和浏览器回归覆盖目标页签隔离、读取时导航、既有审批与只读边界。
- 使用本机 Electron 和隔离的本地模拟预约网页测试实际工作台抽屉。发送原提示词后可以看见图表和正确数量，执行详情可以展开，分页按钮未被点击。另验证含多张表格的页面和拆分表头的表格。
- 云视频真实账号与业务数据待使用更新后的桌面端复测。这次修复的快速路径覆盖当前页计数图。跨页、虚拟列表未渲染的记录及其他指标不属于这条路径。

## 19:29～19:40 再次复现

本机审计记录显示，云视频第 1 步识别接口，第 2～6 步依次点击 2、1、2、1、2，第 7 步模型请求导出 Excel，第 8～9 步又切到第 1、2 页。审计未记录原始提示词，也未记录任何执行成功的结构化取数动作。截图补充了第 7 步的实际结果，即没有可导出的结构化记录。

兼容规划器的结构化取数使用接口模板，宿主的接口捕获筛选 JSON。传统 HTML 文档跳转只触发浏览器导航，查看页面的正文摘要也不会注册为数据集。目录没有新增原始结果是缺少采集动作的结果。上一轮快路径还排除了「按业务类型」，而且只认 `thead`，无法覆盖部分传统表格。

后续修复支持当前页分组折线和首行 `th` 表头，兼容路径在缺少结构化来源且触发空导出或重复分页时结束，并解释实际缺口。使用真实 Electron 和纯 HTML 分页测试页，从第 2 页发起分组统计，读取到 3 条记录，渲染 2 条分组曲线，页码保持原样。前端、工作台宿主及浏览器面板系列回归共 47 项通过。真实业务页 DOM、服务端实现技术及全量分页数据未验证。

## 云视频页面复测发现选择列和开发入口问题

Electron 桌面桥在用户已打开的预约列表上返回 `TABLE_HEADERS_UNSUPPORTED`。该列表是主文档内的标准 HTML 表格，共 10 列，首列为空标题的全选框。所有业务列有明确标题。解析器按原始列位置校验数据行并排除仅供勾选的列；有可见文本内容的空标题列仍会报错。使用更新后的解析器在同一真实页面只读验证，得到 10 条记录和 9 个有标题的列，其中包含预约时间和业务类型。

Vite 开发代理原先把 `/api/genesis/workbench/runtime/turn` 交给普通工作台路由，收到 404 后客户端进入兼容路径。同时该环境的 Agent HTTP 服务默认关闭，通用 Agent HTTP 基址通常还指向 WebSocket 文件桥。Windows 开发启动脚本现在启用仅供工作台使用的环回 HTTP 路由；开发代理和本机 Web 入口解析该实际监听端口。隔离的真实 Vite 到 Agent 回合端点验证收到 SSE，跨站请求被拒绝，完整 Agent HTTP 的聊天路由仍未开放。业务页面的生产模型端到端复测需使用更新后重启的本地进程。
