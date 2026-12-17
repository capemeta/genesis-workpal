---
id: B_20261217_0843_workbench_app_open_feedback
title: 应用中心应用打开慢且重复点击会开出两个标签
type: B
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-17
modules:
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench
files:
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/useWorkbenchStore.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchEmbeddedView.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbench.css
  - jiuwenswarm/channels/web/frontend/src/i18n/overrides/genesis.zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/overrides/genesis.en.json
  - jiuwenswarm/channels/web/frontend/tests/workbenchOpenFeedback.test.mjs
designs: []
design_note: 沿用现有工作台标签实例与打开模式，仅修正前端打开反馈和并发去重，不改变目录认证与原生打开契约。
---

# 应用中心应用打开慢且重复点击会开出两个标签

## 现象与影响

在应用中心总览点击内置业务应用时，需要等标签出现才有反馈；等待期间再次点击，同一应用会打开两个标签。影响桌面端默认打开路径，类似点击总览、个人应用、左侧常用或极速唤起入口。显式「在新标签打开」仍应能创建多个实例。

## 关联设计与当前契约

沿用 [S_01 工作台本机统一执行契约](../../specs/jiuwenswarm/genesis_workbench/S_01_read_only_execution.md) 中标签实例、历史归属与 SSO 打开语义，无独立设计。本次仅补充默认打开进行中的复用和清理不变量，不改变目录认证、打开模式、历史会话和 AI 协同接口。

## 根因与修复决策

`openApp` 先读取 `openTabs` 判断是否已有同一应用，再等待 SSO 引导与 Electron `wb.open` 返回，最后才写入标签。等待期间没有标签记录，两次点击都会判定为首次打开并各生成一个标签实例。标签出现慢来自同一等待链路：前端在原生视图创建和页面加载完成前没有可见记录。

采用「即时占位 + 打开中合并」：

- 第一次默认打开先在 Zustand 中写入 `loading: true` 的占位标签。前台内置标签立即切换；占位尚无原生视图时隐藏上一个标签的原生视图，避免旧页面盖住加载提示，用户马上看到标签栏加载图标和页面加载提示，不再等待 SSO 响应或原生加载结束。
- 以标签实例 ID 记录进行中的打开 Promise。再次默认点击同一应用时直接加入原请求并聚焦原标签，不再次调用桌面打开 IPC；显式 `newTab` 跳过复用，保留多开功能。后台打开和带超时信号的协同开页仍按原取消语义处理；用户在前台加入尚未完成的协同开页时，不因原超时取消用户刚打开的标签。
- 用户关闭仍在加载的标签、原生上报关闭或打开失败时标记取消并移除占位，尽力关闭已创建的原生标签；失败时若当前仍停留在该占位标签则回到之前的标签。成功后仅在标签仍存在时回写状态，避免已关闭标签被迟到的打开结果复活；用户已切走时，完成加载也不会抢走焦点。

曾考虑只延迟按钮点击或禁用应用卡片：这样只能缓解重复点击，不能改善首次反馈，也会妨碍用户快速切换到其他应用。只在 Electron 主进程提前返回、前端仍等结果再插入标签，也无法在 SSO 等待期间给出反馈。当前方案把用户可见的标签状态前置到点击当下，同时保留原生加载完成后的真实状态和清理。

## 回归证据与适用范围

新增 `workbenchOpenFeedback.test.mjs`（6 项）覆盖：首次点击同步出现加载标签且双点击只调用一次原生打开并返回同一实例；显式新标签仍创建两个不同实例；关闭进行中的标签后迟到的打开结果不会复活标签；后台带信号打开被取消后释放调用方并清理占位；打开失败回滚占位、恢复原活动标签并提示错误；加载期间切走后迟到完成不抢焦点。

Windows 本地执行 `node --test tests/workbenchOpenFeedback.test.mjs` 通过 6 项；现有 `node --test tests/workbenchBudgetResume.test.mjs` 通过 23 项；`workbenchUxHelpers`、`workbenchSsoBadge`、`workbenchHistoryAndMentions` 相关测试通过 24 项。`npm run build` 的 TypeScript 与 Vite 构建通过，两个工作台文案覆盖 JSON 文件解析通过。未在本次运行真实 Electron 界面、企业 SSO 和慢页面联调，现有用户正在使用的桌面进程需重新加载本次前端构建后实机确认；真实桌面验收需观察首个标签立即出现、双击仅一个标签、关闭加载中标签后不复活，以及失败页面提示和回退。

## 防错模式与资料同步

本次修复说明：异步打开 UI 资源时应在首次等待前写入可识别的占位/进行中状态，重复请求复用该状态；所有清理必须核对占位是否仍属于当前请求，迟到结果不得重建用户已关闭的标签。该经验已写入 [S_01 工作台本机统一执行契约](../../specs/jiuwenswarm/genesis_workbench/S_01_read_only_execution.md)，不将其泛化为全仓通用规则。

## 遗留与后续

非桌面端的外部浏览器打开分支未改动，不参与应用中心内置标签的并发合并。真实 Electron/SSO 慢加载的体感指标与录屏需在桌面客户端加载本次构建后补验。
