---
id: F_20270102_1211_workbench-experience
title: 应用助理只读经验转草稿、回归与发布撤销
type: F
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/channels/desktop/electron, jiuwenswarm/channels/web/frontend/src/genesis/workbench, tests/unit_tests/genesis_workbench, tests/electron, jiuwenswarm/channels/web/frontend/tests]
files:
  - jiuwenswarm/genesis_workbench/automation_flow.py
  - jiuwenswarm/genesis_workbench/experience.py
  - jiuwenswarm/genesis_workbench/task_drafts.py
  - jiuwenswarm/genesis_workbench/callable_flows.py
  - jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs
  - jiuwenswarm/genesis_workbench/automation_runner.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TaskMaintenance.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TaskDraftCards.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/ExperienceReview.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchApi.ts
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - tests/electron/workbench_recording.integration.cjs
  - jiuwenswarm/channels/web/frontend/tests/workbenchExperienceBrowser.test.mjs
designs: [D-20261231-1327-workbench-browser-reliability]
---

# 只读经验转草稿、回归与发布撤销

## 入口与边界

依据[总体路线 §8.1.1](../../../docs/workpal/应用助理/WorkPal应用助理浏览器自动化与轻量RPA后续开发总体设计与落地路线_2027-01-01.md)和[当前契约](../specs/jiuwenswarm/genesis_workbench/S_05_write_effect_recovery.md)。选择工作台里完成的单字段文本读取，从本次读取生成独立候选。使用已保存的只读执行证据，限单个全局必填字段、无输入、静态选择器和同源单页。候选采用通用名称和字段，保留来源运行和版本、来源地址、路径及目标结构。原样本值、原始名称、示范内容及临时节点标识只留在原有证据路径。候选无权直接执行站点修改。

在运行面板核对目标，必要时修改定位器。执行回归，确认通过的版本，再勾选授权发布。已发布的草稿可撤销。来源取证有效期 24 小时，发布使用最近十分钟内的最新回归。发布后再次验证须先撤销。每次自动调用都会重验授权、源草稿、当前版本、启用标识和目标。输出沿现有运行记录保存，调用只返回运行号与状态。编辑候选时同步清空启用指针。

## 复审

以 `006b88e89` 加开发前工作区为基线，执行两轮审查与修正。核对发现、调用、宿主、回执、回归、版本变更、撤销、界面刷新及历史入口。

- 重要，相关既有，已证明。缓存的可调用条目在撤销后可能继续被选中。发现时记录启用标识，执行前与每次读取之间重验权限，重新发布产生新的调用标识。旧回调直接拒绝。
- 重要，本次引入，已证明。成功回归后再次试验失败可能遗留旧通过记录。先在任务锁内更新最近回归号，发布校验精确版本、最新运行号和用户复核。源草稿改版或删除后停止自动复用。
- 重要，本次引入，已证明。分屏模式使用紧凑工具栏，原先完整面板入口会被隐藏。将复核控件放入运行面板，分屏工具栏提供入口。切换版本和回归结果时清理复核状态。
- 重要，本次引入，已复现。Windows 上扩展测试后命令行超长导致 Python 子进程启动失败。将夹具脚本写到临时工作区，采用文件路径启动。完整运行恢复。

## 验证

- `electron.exe tests/electron/workbench_recording.integration.cjs`。隔离 Electron、临时工作区、测试站点、真实宿主和进程内 ASGI 路由。核对候选脱敏、重复创建、空值、多目标、未复核、授权变化、旧回归拒绝、发布、撤销、重新发布、编辑和来源版本变化。第一次读取后撤销时仅有一次读取，结果文件未产生。通过实际目录和调用授权函数驱动真实执行器，未连接在线模型。
- `python -B -m pytest` 定向运行工作台的 callable flows、教学编译、历史恢复、A3、分页及双系统对账测试，97 项通过。
- `node --test --test-concurrency=1 tests/electron/workbench*.test.cjs` 197 项通过。前端目录执行 `node --test --test-concurrency=1 tests/workbench*test.mjs tests/i18nLocales.test.mjs` 167 项通过，包含 Chromium 双语复核、版本失效和撤销。浏览器组件使用接口替身。

适用范围为本机授权应用中的单字段读取。未覆盖生产站点、跨设备授权回收、模型自行提炼多步流程及实际外站写入。网页语义由用户复核，页面结构与读数一致性检查依赖实际宿主。

## English summary

An explicitly selected text read creates an unpublished local draft. The latest regression and a manual review authorize publication. Live grants, source revision and publication identity are checked before reuse and between reads. Revocation invalidates cached calls.
