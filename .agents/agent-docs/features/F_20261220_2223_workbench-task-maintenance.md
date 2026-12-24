---
id: F_20261220_2223_workbench-task-maintenance
type: F
title: WorkPal P5.9 常用任务、网页试读与同一修订的两种编辑视图
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/genesis_auth, jiuwenswarm/channels/desktop/electron, jiuwenswarm/channels/web/frontend]
files:
  - jiuwenswarm/genesis_workbench/read_plan.py
  - jiuwenswarm/genesis_workbench/read_workflow.py
  - jiuwenswarm/genesis_workbench/task_drafts.py
  - jiuwenswarm/genesis_workbench/task_entries.py
  - jiuwenswarm/genesis_workbench/task_execution.py
  - jiuwenswarm/genesis_workbench/task_lifecycle.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/runtime_execution.py
  - jiuwenswarm/genesis_auth/dev_server.py
  - jiuwenswarm/channels/desktop/electron/workbench_targets.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_views.cjs
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/ReadProbe.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TaskDraftCards.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TaskEditor.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TaskMaintenance.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TeachingPanel.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchAiDrawer.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/assistants/AssistantWorkbenchPage.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/useWorkbenchStore.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/verification.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchApi.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbench.css
  - jiuwenswarm/channels/web/frontend/src/types/electron.ts
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/tests/workbenchTeachingBrowser.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/workbenchVerificationBrowser.test.mjs
  - tests/electron/workbench_picker_integration.cjs
  - tests/unit_tests/genesis_workbench/test_workbench_runtime_proxy.py
  - tests/unit_tests/genesis_workbench/test_workflow_binding.py
  - tests/unit_tests/genesis_workbench/test_workbench_execution_acceptance.py
designs: [D-20261220-0810-workbench-web-workflows]
---

# WorkPal P5.9 业务侧栏与流程维护

## 边界和源码依据

本机 WorkPal，沿用 P5.5–P5.8 的 Definition v2、只读执行器、服务端权限与证据核验。开发前按专项设计 §1.4 阅读工作区同级 ai-coding-refererce/AI办公参考/浏览器自动化与RPA 下的源码。

- Astron RPA 21737748 的 `frontend/packages/web-app/src/views/Arrange/utils/record.ts`。对照 addRecordAtomData、modifyFormConfig 的录制插入、表单映射。示教材料独立保留，只有经校验的查询条件能转成可试跑定义。
- Midscene f15734f80 的 `packages/core/src/ai-model/workflows/recorder-generation/yaml.ts` 与 `packages/core/src/agent/task-cache.ts`。对照 generateRecorderYamlTest 和 matchCache 区分候选生成、查找和实际执行。复用的是选择，页面和版本证据重新取得。未引入外部运行时或脚本执行。

## 使用与数据

1. 员工从原业务标签的已核验结果或可用任务收藏。只有宿主提供稳定入口时才显示收藏，后台将入口、映射内容及启用身份绑定成摘要，在草稿作用域中最多保留 256 项。换入口不会沿用条件，失效后可单独移除。收藏和试跑分别受理，不复制正文、数据、登录态和上次输入。普通聊天无表单。
2. 示教支持保留说明。可在 Electron 主文档选择列表、两个记录样本以及可选的翻页区域和控件，选定相对字段作为记录键。复用采集器做隔离试读，只回传本页匹配数量，不点击、不翻页、不保存行、不认定完整。切去授权查询时不使用定位，返回网页后需重验。正式试跑仍要求可核验的 API 或 MCP 来源。没有可绑定的授权查询就只能保留示教。
3. 简明与详细视图共用 TaskEditor。业务侧栏与能力中心经保存工作副本交接，未保存内容仅属于当前编辑器。用 configure 更新允许的字段，不能上传一套平行执行计划。支持设置文本和日期输入方式、统计分组、增补总数和 Word/Excel、移除无依赖的末项、收紧单来源等待时间。生成版本前展示修改差异。专业视图可看步骤和来源，拾取要回到可见业务页面完成。
4. 所有变更走同一编译、回读与版本检查。保存工作副本不改变可执行版本。冻结成功后只产生试跑版，启用仍要求原有核验。并发编辑冲突保留界面输入，需先核对再刷新。试跑、启用、历史核验及文件交付沿用既有入口。
5. 个人维护要求 personal 与 flow 同时有效。受托开发不能借企业开发资格修改个人流程。个人收藏受 personal 控制。目录无设计权时不下发个人流程正文，保留授权入口和待整理说明。运行前再次校验入口映射和调用者限制。

## 审查与验证

- 第一轮回归先复现编辑期间可误试旧版本、重复追加相同总数。修复后编辑或待冻结时隐藏原版试跑，拒绝重复追加，迟到的来源响应即使吞掉取消也不能放行。切换页面或来源清除上次试读提示。
- 第二轮回归先复现受托权限与个人权限混淆、冻结后丢失响应不能重试。现在按真实权限组合判断，完全相同的冻结请求只在指针未再变化时返回原候选。其他旧版本仍拒绝。

## 验收范围

- W01–W03、W11、W13、W15–W18 用本机合成业务页面、受控只读来源和授权夹具覆盖。重点核对双入口独立收藏、空参数和固定值、错作用域、停用、重映射、草稿冲突、重试、依赖删除、超时、断线与证据不足。真实 Chromium 驱动生产组件，通过进程内 HTTP 连接注册路由，模拟桌面标签，在侧栏保存、能力中心回读和冻结，回侧栏核对 r2 参数，再撤权验证。该用例停在发出试跑请求，执行及交付由独立运行时回归覆盖。
- 独立 Electron 用例验证真实拾取及错误区域、重复键、页面变化和零业务副作用。浏览器测试用中英文窄侧栏验证示教、简明和专业视图、修改冲突、入口收藏与恢复提示。
- 运行记录见下文。真实企业目录与发布、跨空间包导入、实际模型、业务系统和安装包不在本次验收。没有把演示数据、页面观察或旧执行结果当成本次正式交付。

## 复验记录

2026-12-20 在本机工作树完成两轮审查、修复与复审。最终沿目录权限、预览、受理、版本、超时、证据状态和侧栏回显重新核对，未发现本轮范围内需要继续修复的实质问题。执行使用本地 Python 虚拟环境，浏览器测试设置 WORKPAL_TEST_CHROMIUM 及本机 Playwright 模块路径。以下均为最终适用结果，不重复统计失败后重跑的子集。

- `python -B -m pytest -o addopts="" -o log_cli=false --asyncio-mode=auto -q --tb=short tests/unit_tests/genesis_workbench tests/unit_tests/genesis_automation tests/unit_tests/test_desktop_electron_contract.py -rs --show-capture=no`，605 通过，无跳过。覆盖新增 Chromium 跨视图与注册路由用例、同请求重试、过时请求拒绝、迟到结果与组合权限。
- 前端目录通过 `npm run test:workbench-history-mentions`、`npm run test:workbench-sso-badge`、`npm run test:workbench-ux-helpers`、`npm run test:workbench-assistants` 运行 31 项。其余 8 个 workbench*.test.mjs 分两组用 `node --test` 运行 49 和 9 项。合计 89 通过。另有 `npm run test:i18n-locales` 8 通过。
- `node --test` 运行 tests/electron 下的 workbench_dom_records、workbench_page_control、workbench_views、target_mcp_wrapper_policy 四个 test.cjs 及 workbench_collection、workbench_ordinary、workbench_observation 三个 integration.cjs，131 通过。另用 electron.exe 执行 tests/electron/workbench_picker_integration.cjs，W03 Electron PASS。
- 本轮三份受管文档限定范围同步通过。专项设计、实施计划和设计归属记录指向本文件的链接与 feature 索引均已验证。全仓文档检查被既有 F_20261209_1122_mcp-api-v2.md 缺少 design_note 阻断，未修改无关资产。
