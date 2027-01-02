---
id: F_20270101_2204_workbench-proposal-preview
title: 应用助理字段映射提案与工作台版本定位
type: F
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/channels/web/frontend/src/genesis/workbench, jiuwenswarm/channels/web/frontend/tests, tests/unit_tests/genesis_workbench]
files:
  - jiuwenswarm/genesis_workbench/callable_flows.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/FlowProposalCard.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/proposalPreview.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TaskMaintenance.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchAiDrawer.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchApi.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/types.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchBridgeEvents.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbench.css
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/tests/workbenchProposalPreview.test.mjs
  - tests/unit_tests/genesis_workbench/test_callable_flows.py
  - tests/unit_tests/genesis_workbench/test_2b_dependencies_and_binding.py
designs: []
design_note: 依据用户同意的总体路线 §6.1 对齐现有预览能力，沿用受理与执行权边界，无独立设计编号。
---

# 字段映射提案与工作台版本定位

[后续路线 §6.1](../../../docs/workpal/应用助理/WorkPal应用助理浏览器自动化与轻量RPA后续开发总体设计与落地路线_2027-01-01.md) 所列第一批提案入口纠偏。基线为 `006b88e89` 加当时工作区内已有的运行时、前端与自动化变更。现行边界见 [S_05](../specs/jiuwenswarm/genesis_workbench/S_05_write_effect_recovery.md)。

## 用户路径与选择依据

用户从卡片检查必填值。按数据集实际行号定位缺值，修正数据或映射后重新生成提案。映射通过仅说明本次检查未发现必填值缺失。跨应用写入依然需要正式工作台的独立受理、检查与授权。既有严格只读快捷流程、取数配方和后台协调器沿原入口运行。

- 能力清单、模型提示、调用结果、进度与卡片都明确映射提案的预览性质。前端只请求 `guided_auto` 与 `dry_run`，明确指定 3 条拟试跑上限。只读、历史、对象来源不可核实及能力不匹配时仅展示。新卡片读取旧服务时校验原有预览回执，缺少可信版本信息时手选。旧客户端携带试跑或执行意图时仍返回无执行权的预览。
- 一次加载源数据，逐条检查，失败总数独立于最多 20 个从 1 开始的示例行号。保留零和布尔值，结果只给字段引用和行号。新提案绑定源摘要、应用、标签、助理、流程和版本。权限、范围、数据或版本变化后要求重新生成，检查结果不作为执行凭据。
- 卡片请求期间合并重复点击。上下文变化时卸载旧卡、终止等待。成功接收同一提案的检查回执后，仅服务端返回完整定位信息时才可请求打开草稿。工作台用最新目录复核应用、标签、助理、协同模式、任务、草稿、版本及定义摘要。待审、只读、停用或无匹配时保留空选中态并提示重选。跳转只传定位信息，字段值、授权及试跑范围均不随导航传递。
- 复审发现独立父级协调器也会调用映射检查，且其内部文档允许精简结构。路由在读取已核验草稿指针后校验任务归属和现行可调用状态。共享检查继续支持该协调器原有输入。前端复审修复只读目录覆盖草稿失效提示的问题。

## 验收

- Python 虚拟环境执行 `python -B -m pytest -q`，按可调用流程、输入依赖、A3 自动化、等待与配方、跨应用五个模块回归。52 项通过。真实 FastAPI 路由覆盖权限、来源、只读、参数、旧调用、重复点击、任务或版本不符、旧卡片与明确动作。监控父级与子级入口、磁盘和回执。三条拟试跑范围之外第 4 条开始缺值，全部 24 条均检查，21 条缺值全部计数，前 20 个行号明确截断。响应不含输入原值。
- 前端执行 `node --test --test-concurrency=1 tests/workbenchProposalPreview.test.mjs tests/i18nLocales.test.mjs tests/workbenchAutomationAdmission.test.mjs`，19 项通过。React 与 JSDOM 渲染真实提案卡、工作台和桥接事件，使用测试目录与受控网络响应。验证双击一次请求、只读与历史零请求、旧回执、失败与重试、过期响应、同应用两个标签及目录只剩同一任务旧版的情况。
- 本地 Chromium 通过实际 React 卡片和 HTTP 客户端请求 FastAPI 测试应用。五行数据展示全量检查 5 条、拟试跑 3 条、派发 0 条，选择工作台时取得原草稿标识。一轮用例误取拒绝场景中的其他助理，HTTP 返回 409。修正夹具选取后验证有效身份。使用合成数据、受控用户与目录，未接生产站点、真实模型或生产写入。

## 交接

旧提案或旧端只保证其原有能力范围可查看，缺少定位证据时需自行重选。协议保留旧字段供旧客户端读取。新端按专用映射字段展示，不从 HTTP 成功、旧状态或通过检查推导试跑或业务执行结果。后续 B2 的受理与父子运行仍须独立设计、确认和验收。
