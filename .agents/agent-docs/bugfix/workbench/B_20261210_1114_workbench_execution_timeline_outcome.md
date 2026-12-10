---
id: B_20261210_1114_workbench_execution_timeline_outcome
title: 工作台执行详情裁切与回合状态误判
type: B
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-10
modules: [jiuwenswarm/channels/web/frontend/src/genesis/workbench]
files:
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchAiDrawer.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchSpanTimeline.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbench.css
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/useWorkbenchStore.ts
designs: []
design_note: 沿用工作台回合终态事件与对话抽屉布局，修正前端呈现。
---

# 工作台执行详情裁切与回合状态误判

执行中的时间轴是对话区的 flex 子元素。高度不足时卡片会收缩，超出卡片的步骤随 `overflow: hidden` 被裁切。单步详情还存在 240 像素高度上限。完成态卡片则根据任意步骤失败推导整轮异常，即使运行时已发送 `turn.done`。

展开后的步骤与详情使用对话区滚动，用户在底部时跟随新增步骤，上翻后继续保留阅读位置。回合终态存入 `turnOutcome` 并随消息保存，历史消息沿用已有 `error` 与 `errorCode`。错误尝试的诊断留在对应步骤。当前契约见 [S_01](../../specs/jiuwenswarm/genesis_workbench/S_01_read_only_execution.md)。

前端 36 项回归通过，覆盖失败尝试后成功、执行上限、断流、中止及历史兼容。用 Playwright 在本地加载实际工作台抽屉组件及样式，验证 20 步时间轴、约 592 像素长的单步详情、追加时保留上翻位置、回到底部后恢复跟随及四种完成态。浏览器验证使用模拟回合数据。
