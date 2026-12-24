---
id: F_20261220_1310_workbench-definition-v2
type: F
title: WorkPal P5.5 只读流程契约、统一受理和版本一致性
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/genesis_auth, jiuwenswarm/channels/web/frontend, jiuwenswarm/resources]
files:
  - jiuwenswarm/genesis_workbench/flow_contract.py
  - jiuwenswarm/genesis_workbench/read_plan.py
  - jiuwenswarm/genesis_workbench/read_workflow.py
  - jiuwenswarm/genesis_workbench/task_drafts.py
  - jiuwenswarm/genesis_workbench/task_planning.py
  - jiuwenswarm/genesis_workbench/task_lifecycle.py
  - jiuwenswarm/genesis_workbench/execution_contract.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/runtime_execution.py
  - jiuwenswarm/resources/definition-v2.schema.json
  - jiuwenswarm/genesis_auth/dev_server.py
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TaskDraftCards.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TeachingPanel.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchAiDrawer.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchScopeCard.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchApi.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/useWorkbenchStore.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/verification.ts
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - tests/unit_tests/genesis_workbench/test_workflow_v2.py
  - tests/unit_tests/genesis_workbench/test_workbench_execution_acceptance.py
  - tests/unit_tests/genesis_workbench/test_workbench_runtime_proxy.py
  - jiuwenswarm/channels/web/frontend/tests/workbenchBudgetResume.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/workbenchSkillActivationBrowser.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/workbenchTeachingBrowser.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/workbenchVerificationBrowser.test.mjs
designs: [D-20261220-0810-workbench-web-workflows]
---

# P5.5 本机只读工作流

## 依据与范围

用户按[轻量工作流设计](../designs/active/D-20261220-0810-workbench-web-workflows/design.md)确认 P5.5。实际接口见 [S_01](../specs/jiuwenswarm/genesis_workbench/S_01_read_only_execution.md) 和 [S_04](../specs/jiuwenswarm/genesis_workbench/S_04_report_handoff_and_skills.md)。基线 d118bcef3 上已有未提交的 P5.0–P5.4 实现，保留这些调用方的业务能力。未新增旧草稿兼容层，未删除历史业务文件。

## 开发前源码对照

路径和符号见[详细设计 §1.4–1.5](../../../docs/workpal/应用助理/轻量级Web工作流设计器与浏览器自动化设计_2026-12-20.md#contract-research)。本地核对 Astron RPA 21737748 的录制和语法解析、Midscene f15734f80 的节点编译与输入校验、OpenRPA da885a99 的定义与实例分离、Page Agent d8dd334 的页面引用失效、Stagehand ac32c0fec 的操作分派和缓存边界，以及 openJiuwen 0.1.22 的 workflow。采用封闭动作、参数按类型解析、短期引用重查与独立实例。未引入外部执行引擎、脚本求值、任意循环、坐标回放或旧格式迁移。

## 决策与实施

1. 先运行 W14 样例和已有保存链路的新增断言。原实现缺少 v2 校验器，保存成功后磁盘缺少 revision。新增运行时 Schema，测试要求它与设计附件一致。结构与语义编译通过后仍须用受信目录校验整个计划能无损往返。未支持的步骤、检查项和目标一律拒绝。内部 ReadPlan 只提供已有读取器需要的操作数，不接受外部提交。
2. 首次从已核验任务派生未启用的冻结修订。示教、手工和技能提炼都使用同一编译器。后两者现为本机受限服务接口，从已核验基础派生，不解析任意技能代码。资料摘要与运行参数、目标、计划、收据独立。日期参数、业务列和交付格式由受信目录映射。指定普通网页操作的执行器留到后续阶段。
3. 工作副本、激活代次、当前修订与最近 16 次启停请求的指纹由每任务一个清单管理。版本冲突拒绝，旧的已启用版本可与在测版本共存。按任务清单枚举，旧修订、孤立文档不进目录。终态重新核对原会话和产物，证据丢失即失效。
4. 服务受理统一进入 /turn。会话互斥下先复核请求，确认阶段在任务锁内检查候选、入口、参数和权限，写入确定性运行引用及预览摘要，释放任务锁后创建运行。重发没有二次派发权。核验回执和确认卡绑定同一修订及入口。工作流不经过旧脚本插值或反向写入。

## 验收与复查

- W14 覆盖三个定义、冻结示例及 28 个分层反例，另测重复键、数值边界、非法 Unicode 和检查降级。W01、W02 用受控样例验证换条件、重复字段、范围偏移和不支持的目标。
- W08、W13、W15、W18 覆盖两个编辑者、停用再启用、双入口范围及映射修订、重复确认、同号异参、三类创作的语义一致与资格隔离，以及固定 r2 后切至 r3。双入口使用宿主注入的服务夹具，未连接 Studio。
- 受控 API 换条件后返回两页。MCP 适配器夹具真实请求两次游标，第二页重复键、快照更换均不交付。正常三条记录合计 6，核验 Word 和 Excel。实际浏览器夹具使用 Chromium Headless Shell 1208 和 @playwright/mcp 0.0.78。系统 Chrome 的持久上下文首次启动超时，未作为通过证据。
- review-fix-rereview 第一轮复现未声明筛选项仍能进入预览。修正筛选与分页槽核对、候选截断、回执绑定、跨版本和启用重放。第二轮复查持久受理顺序、目录读放大、前后端字段与代理路径。开发代理最初对 revisions 返回 404，新增代理回归后修复。
- 工作台 pytest 共 441 项全部通过，包括真实 Chromium 与 MCP 测试，无跳过。前端 workbenchBudgetResume、workbenchVerificationBrowser、workbenchTeachingBrowser、workbenchSkillActivationBrowser 四组 Node 测试共 34 项通过。test:i18n-locales 8 项通过。业务系统、真实模型、桌面安装包与断电恢复尚无正式验收证据。本次只对受控环境作结论。

## 后续边界

P5.6 开始再验证真实元素拾取与页面代次。相对日期和可选输入只具备结构表达，现有读取器未接入。未实现正式企业分发、收藏管理、历史修订回退或专业编辑器 UI。宿主目录与本地身份是信任边界，文件摘要不能替代组织签发。没有可核验证据的运行不能自动恢复为成功。
