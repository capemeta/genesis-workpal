---
id: F_20261220_1826_workbench-parameter-execution
type: F
title: WorkPal P5.8 类型化参数、业务日与执行检查点核验
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/genesis_automation, jiuwenswarm/channels/web/frontend]
files:
  - jiuwenswarm/genesis_workbench/flow_contract.py
  - jiuwenswarm/genesis_workbench/read_plan.py
  - jiuwenswarm/genesis_workbench/read_workflow.py
  - jiuwenswarm/genesis_workbench/task_drafts.py
  - jiuwenswarm/genesis_workbench/task_lifecycle.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/runtime_execution.py
  - jiuwenswarm/genesis_workbench/execution_contract.py
  - jiuwenswarm/genesis_automation/runner.py
  - jiuwenswarm/genesis_automation/run_state.py
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TaskDraftCards.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchScopeCard.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchSkillRunnerView.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/verification.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchApi.ts
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - tests/unit_tests/genesis_workbench/test_workflow_binding.py
  - tests/unit_tests/genesis_workbench/test_workbench_execution_acceptance.py
  - jiuwenswarm/channels/web/frontend/tests/workbenchVerificationBrowser.test.mjs
designs: [D-20261220-0810-workbench-web-workflows]
---

# P5.8 参数与执行

## 适用范围

本机执行已审查的只读查询和可观察的浏览器步骤。用户示教提供候选，Definition v2 是可信读取流程的保存契约。专业编辑、普通草稿和启用引用仍使用同一修订。不增加独立 DSL、远程执行服务、批量、条件或脚本。浏览器步骤记录和可信数据的正式回执保持分离。

## 开发前的源码核对

基于[源码清单](../../../docs/workpal/应用助理/轻量级Web工作流设计器与浏览器自动化设计_2026-12-20.md#source-guide)，在本机“浏览器自动化与RPA”目录阅读以下实现。

- Midscene f15734f80 的 packages/core/src/ai-model/workflows/recorder-generation/yaml.ts、agent/task-cache.ts 和 yaml/test-runner-compat.ts（后两者相对 packages/core/src）。示教生成只负责提议，不能将规划或定位缓存当作新输入的证据。
- OpenRPA da885a99 的 OpenRPA/WorkflowInstance.cs 区分参数和恢复书签。本机拒绝未知输入与隐式类型转换。
- AstronRPA 21737748 的 frontend/packages/web-app/src/views/Arrange/utils/record.ts 和 engine/servers/astronverse-executor/src/astronverse/executor/flow/syntax/parser.py 分离录制配置和执行解析。
- Page Agent d8dd334 的 packages/page-controller/src/PageController.ts 与 Stagehand ac32c0fec 的 packages/extension/services/cacheService.ts 用于比较页面重读和缓存复用。也核对了本地 openjiuwen/core/workflow/workflow.py。没有引入外部运行时。

## 决策与反例

1. 先复现固定值、枚举与布尔混用、动态周期无法落盘、模板二次替换和跳步。参数使用明确来源，枚举限制与实际值都做类型检查。可保存的查询参数包括字符串、布尔、整数和日期。通用值校验覆盖十进制和日期区间，但未对外开放任意指标或自定义类型。
2. 保存时只允许已有日期指标成对选择上月、昨天。业务日期由服务端按 IANA 时区计算，区间左闭右开。计算端不修改 API 或 MCP 来源过滤，也不重解释原业务时间戳。预览包含实际日期与时区，确认与锁内受理重查。试跑按有效输入判重，已受理请求只回查原执行。若唯一变量为上月，需要跨到另一个有效月份才能取得第二组证据。
3. 普通受保护浏览器导航在受理前检查全流程，只允许完整查询值槽位，参数需显式提供。拒绝同名查询键、未知或未用输入。模板仅替换一遍。整条动态地址仍须遵守通用执行器同源检查，应用助理不开放整条动态地址。
4. 步骤目标、顺序和输入固定在运行要求中。只有受理和成功完成步骤可推进进度摘要。状态变更不重签进度。恢复与回查对照已完成前缀、原页面、参数和执行身份。摘要用于发现不一致，不防范能改写本机全部状态和重算摘要的主体。状态缺少依据时显示失败或待核对。普通步骤结束仍为业务未核验。

## 验收与复审

- W01 使用本地 FastAPI 业务样例、HTTPX ASGI 请求和受控采集器。重载后的条件只发送篮球，核对采集键 0–3 和二月目标键 1、2，二月 2 条、三月 1 条。跨月旧确认、附加未绑定要求、错误筛选均不派发。跨月重发不重新读取。单测另覆盖闰月和夏令时。
- W08 覆盖双编辑者冲突、停用和重新启用、重复请求改参、有效样本去重、跨进程中断恢复。W09 覆盖权限、错标签、查询变化、断连、落盘失败及试跑中清理被拒。W10 覆盖跳步、替换进度、删除证据、参数变化和非法分支、批量及循环。复用已有会话、存储、激活与桌面测试。未模拟所有故障的任意并发组合。
- 首次扩大回归发现历史缺证据响应与整条地址的同源检查回归，修复后复测。验收后的审查又复现了三项反例，包括编码别名导致的重复键、同编号异运行轨迹和替换页面。修复后复核保存、编译、绑定、预览、受理、重新执行、回查和前端显示，未发现剩余阻断问题。
- 运行项目虚拟环境的 pytest，范围为 tests/unit_tests/genesis_workbench、tests/unit_tests/genesis_automation、tests/unit_tests/test_desktop_electron_contract.py，601 项通过。追加原始键与试跑中清理断言后，定向复跑 20 项通过，数量不叠加。
- Node 测试运行器执行 tests/electron 下 workbench_dom_records、workbench_page_control、workbench_views、target_mcp_wrapper_policy、workbench_collection_integration、workbench_ordinary_integration、workbench_observation_integration 共 131 项通过。前端 node --test tests/workbenchChartAndChannel.test.mjs tests/workbenchVerificationBrowser.test.mjs 共 7 项通过，npm run test:i18n-locales 共 8 项通过。真实 Chromium 窄侧栏使用模拟接口，覆盖双语预览、日期不一致、切换周期、保存回显及进度区间。
- 本轮仅为本地样例验收。实际模型、生产账套、独立台账和安装包升级不在本批范围。未运行仓库禁止的静态检查和格式化。
