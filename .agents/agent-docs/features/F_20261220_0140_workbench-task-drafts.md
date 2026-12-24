---
id: F_20261220_0140_workbench-task-drafts
title: WorkPal P5.2 从已核验运行保存个人任务草稿
type: F
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/genesis_automation, jiuwenswarm/channels/web/frontend]
files:
  - jiuwenswarm/genesis_workbench/task_drafts.py
  - jiuwenswarm/genesis_workbench/runtime_execution.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/task_planning.py
  - jiuwenswarm/genesis_workbench/history_store.py
  - jiuwenswarm/genesis_automation/compiler.py
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TaskDraftCards.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchScopeCard.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchAiDrawer.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchReportHandoff.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/useWorkbenchStore.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchApi.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/verification.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/types.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbench.css
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/tests/workbenchBudgetResume.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/workbenchVerificationBrowser.test.mjs
  - tests/unit_tests/genesis_workbench/test_workbench_execution_acceptance.py
designs: []
design_note: 用户按 docs/workpal/应用助理 的修订设计与实施计划授权 P5.2，仅本地 WorkPal 验收，无独立 D。
---

# WorkPal P5.2 从已核验运行保存个人任务草稿

承接 [P5.1](F_20261219_1930_workbench-read-sources.md)，按[实施计划 §9](../../../docs/workpal/应用助理/应用助理开发实施与验收计划_2026-12-17.md)落地。基线为 d118bcef3 上已有 P5.0 与 P5.1 等工作区改动。生效契约见 [S_01](../specs/jiuwenswarm/genesis_workbench/S_01_read_only_execution.md) 和 [S_04](../specs/jiuwenswarm/genesis_workbench/S_04_report_handoff_and_skills.md)。

## 设计与取舍

- 新增数据任务专用的个人草稿与保存卡。原流程录制编译器提供有序检查模板，原有运行记录负责重新核验。受管会话禁止从单份报告保存旧核对技能，旧版无执行实例的入口仍保留。录制示教、激活、旧包转换和组织分发另行实施。
- 服务端对照受理时的清单验证原文、意图、顺序、范围与交付。只提取结构化目标和需要保留的约束，按来源或目标编号绑定参数。支持字符串、整数、布尔值及日期。固定值必须显式选择，未选择的历史条件不作为下次默认值。只要存在未解决的依赖、未绑定目标或冲突参数，停止保存或试跑。
- 复用受管读取协议。定位依赖当前已捕获的 GET 或已登记的快照 MCP。浏览器条件需要先在业务页面设定，宿主不拼接任意查询。新试跑按定义生成计划，重新确认和重新取数。不会将录制动作、模型回答、DOM 可见片段或旧文件当作已核验的全量结果。

## 回归与复审

先复现缺少保存接口、确认和保存材料进入历史、参数与名称冲突、确认前后来源变化等问题。修复 Windows 长路径临时写入，保存按内容去重，历史隔离一次性材料。随后按 review-fix-rereview 在同一工作区复审。

1. 双系统来源的规划结果可以省略数组路径，改从已核验且唯一匹配的数据集提取。草稿加载即检查参数类型和位置，拒绝错误日期、越界来源、顺序或去向变化。
2. 前端按本次选择校验草稿编号与参数值，拒绝同名错卡、错条件和准备阶段直接成功。草稿确认可返回设置，页面明确告知先筛选及跨标签关联操作。
3. 窄屏回归复现回执丢失固定选项仍提示已保存。保存预览、回执核对与试跑共用参数提取，逐项检查类型、模式、值、目标、来源、去向和限制。最终沿保存、落盘、加载、定位、确认、重采、核验、交付及历史重看复查。

## 本地验收

- 隔离数据目录，执行 `uv run --no-sync python -B -m pytest --asyncio-mode=auto -o addopts="" -o log_cli=false -p no:cacheprovider -v tests/unit_tests/genesis_workbench tests/unit_tests/genesis_automation`，440 项通过。HTTP/SSE 运行时与本地受控数据源联测，MCP 东区 10、西区 23，核对实际调用参数及 Word、Excel 回执。空集与服务故障不返回成功或产物。浏览器接口模拟东区 1、西区 2，验证更换标签和请求、重复候选、筛选变化。双系统不同数组路径和键字段可重复对账。覆盖重复保存、账号和权限变化、错误原文、草稿与报告篡改。
- 前端 `node --test tests/workbench*.test.mjs` 80 项通过，包含受控 API 的中英文 344px Chromium 卡片交互。前端 `npm run test:i18n-locales` 8 项通过。仓库根 `node --test tests/electron/workbench_views.test.cjs tests/electron/target_mcp_wrapper_policy.test.cjs` 37 项通过。集合分层运行，未将定向复测再次计数。
- 本次使用模拟规划、受控浏览器与 MCP 来源。未做真实生产业务、实际模型或安装包的正式放行。核验能防止保存后遗漏已有结构化目标，无法证明初次自然语言理解涵盖每项业务语义，仍需用户核对目标和条件。
