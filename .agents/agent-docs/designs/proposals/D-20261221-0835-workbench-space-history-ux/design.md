---
id: D-20261221-0835-workbench-space-history-ux
type: D
title: WorkPal 应用助理空间形态、全量历史与后台执行体验设计
slug: workbench-space-history-ux
status: in-review
stage: proposals
author: caoshouling
author_email: 1046757614@qq.com
reviewers: []
created: 2026-12-21
updated: 2026-12-21
domain: core
modules:
  - jiuwenswarm/genesis_workbench
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench
  - jiuwenswarm/channels/desktop/electron
files: []
tags: [workbench, assistant-ux, space-mode, session-history, electron]
scope: 应用助理三态空间形态（伴随/对照/专注双栏）、顶栏减负、单卡片放大、突破5条上限的全量历史与交付文件视图、只读交互闭环及 Electron 后台防节流
plan: 分三批交付：批次1 全量历史与交付视角；批次2 顶栏减负、三态空间与卡片放大；批次3 Electron 后台防节流
related:
  - D-20261220-1415-workbench-local-assembly
  - D-20261220-0810-workbench-web-workflows
---

# WorkPal 应用助理空间形态、全量历史与后台执行体验设计

## 1. 设计定位与依据

[详细设计正文](../../../../../docs/workpal/应用助理/应用助理空间形态与全量历史体验设计_2026-12-21.md)是本方案的唯一正文，配套可离线体验的[交互原型](../../../../../docs/workpal/应用助理/应用助理空间形态与历史体验交互原型_2026-12-21.html)。

本设计承接 [D-20261220-1415-workbench-local-assembly](../D-20261220-1415-workbench-local-assembly/design.md) 与 [D-20261220-0810-workbench-web-workflows](../../active/D-20261220-0810-workbench-web-workflows/design.md)，聚焦应用助理升级为企业级业务执行工作台后的**日常交互布局、全量历史回溯与后台执行体验**，不改变 P5/P6 的可信核验与隔离安全契约。

## 2. 关键决策与取舍

- **D-01 取消 5 条硬截断，对齐存储策略**：`GET /api/genesis/workbench/sessions` 支持分页（默认 20，最大 100）、关键词搜索、按来源筛选与交付文件聚合视图，新增 `PATCH /sessions/<id>` 支持置顶（保护不被到期清理）与自定义重命名，彻底消除“磁盘全量留存、界面只露 5 条”的幽灵历史矛盾。
- **D-02 历史升格为抽屉内平级视图 + 专注态常驻侧栏**：淘汰 `304px` 临时气泡，在伴随/对照态作为抽屉内「历史」Tab 呈现，在专注态自动展开为左侧 `276px` 可收起历史与交付件目录。
- **D-03 两级放大体系 + 顶部减负**：容器级支持伴随（Overlay + 46% 磁吸拖拽）/ 对照（50% Split）/ 专注（100% 双栏，保留顶部应用标签栏，正文限宽 720px、报表延展 1040px），内容级支持单卡片 Lightbox 放大；顶栏收敛为 2 层 4 控件，独立拆出 `WorkbenchHistoryView.tsx`、`WorkbenchArtifactLightbox.tsx`、`WorkbenchDrawerHeader.tsx` 避免继续膨胀巨石文件。
- **D-04 后台防节流先行，保留现有 `desktop.lock` 互斥**：在 `workbench_views.cjs` 活跃自动化租约期间动态关闭 `backgroundThrottling`，解决切走标签/切外部软件时 DOM 翻页降频问题；同时保留既有 `claim_desktop` 契约，避免破坏存储清理及既有验收测试，多标签并发留作后续独立读写锁演进。
- **D-05 只读历史闭环与空态即用**：打开应用默认展示可立即输入的新对话空态（附最近 3 条快捷回看）；查看只读历史时以明确的只读操作条替换底部输入框，避免禁用发送键的交互死角。

## 3. 实施批次与验证交接

- **批次 1**：后端全量历史分页/搜索/筛选/交付件/`PATCH` 置顶重命名 + 置顶防清理 + 前端 `WorkbenchHistoryView.tsx`、空态欢迎页与只读操作条。
- **批次 2**：前端 `WorkbenchDrawerHeader.tsx`、`WorkbenchArtifactLightbox.tsx`、三态空间切换与 Electron `hideAll` 协同、专注态触控页面自动退回。
- **批次 3**：Electron `workbench_views.cjs` 动态 `setBackgroundThrottling` 生命周期接线与单测。
- 详细验收项与旧测试影响面见 [详细设计 §4.4 与 §7](../../../../../docs/workpal/应用助理/应用助理空间形态与全量历史体验设计_2026-12-21.md#7-分批实施计划与验收标准)。

## 4. 按日期记录的评审与设计修订

| 日期 | 主题 | 结论及修订依据 |
|---|---|---|
| 2026-12-21 | 初稿起草与代码/测试影响面审计 | 基于 `history_store.py`、`storage_manager.py`、`WorkbenchAiDrawer.tsx`、`WorkbenchEmbeddedView.tsx`、`workbench_views.cjs` 及既有测试断言完成方案起草，并配套产出离线交互原型；待用户评审确认 §8 待决项后交接 `jw-dev` 分批实施。 |
