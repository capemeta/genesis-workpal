---
id: B_20261221_0655_workbench-scope-and-recovery
type: B
title: WorkPal 查询错批与恢复回执冲突
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-21
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/channels/desktop/electron, jiuwenswarm/channels/web/frontend]
files:
  - jiuwenswarm/genesis_workbench/datasets.py
  - jiuwenswarm/genesis_workbench/batch_store.py
  - jiuwenswarm/genesis_workbench/page_stream.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/genesis_workbench/task_execution.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchSkillRunnerView.tsx
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/tests/workbenchVerificationBrowser.test.mjs
  - tests/electron/workbench_run_view_integration.cjs
  - tests/unit_tests/genesis_workbench/test_workbench_field_integrity.py
  - tests/unit_tests/genesis_workbench/test_workbench_universal_automation.py
  - tests/unit_tests/genesis_workbench/test_workbench_execution_acceptance.py
designs: [D-20261220-0810-workbench-web-workflows]
---

# WorkPal 查询错批与恢复回执冲突

## 现象与复现

- 用固定业务时钟试跑“篮球”上月统计。返回与预期 ID、日期、数量一致的“足球”记录。整个旧响应会被原来的受理检查拦下，但仅替换明细并保留本次快照头时曾得到 turn.done。新增普通与分块回归初次 12 个反例均漏拦。
- 原桌面用例仍寻找已经移除的启动按钮。改为实际的既有运行入口后，截断 HTTP 200 导致页面丢失恢复信息。错误运行号、状态降序、矛盾进度和动作未做运行时校验。操作权限拒绝还可能被紧随的只读刷新覆盖。

## 修复依据

原快照校验比较查询摘要和有序键，没有核实返回行中直接可比的筛选字段。现在先比较显式请求与快照，再在原有键扫描中校验同名或嵌套字段，普通与流式写入、重开共用。发现冲突停止发布，任务给出中英文核对与重查提示。只出现于请求的字段不推断行条件。模糊查询与同名结果字段语义不同可能被保守拒绝，应采用有明确映射的适配器。MCP 沿用注册映射。

恢复界面仅接收原运行的合法工作流快照，撤掉冲突状态的按钮。动作拒绝保留提示，断流后按原会话、实例和运行号查状态。网络可能重发请求，服务端以暂停状态和期望版本共同防重，不以 HTTP 次数冒充执行次数。

## 回归

见[综合验收](../../features/F_20261221_0655_workbench-integrated-acceptance.md)。检查未产生正式完成、未增加试跑资格、重复请求无新增派发、无误取文件。重启后同版本恢复重放三次均被拒绝。没有更改用户原有会话和文件。
