---
id: F_20261220_0656_workbench-skill-activation
title: WorkPal P5.4 技能启用、停用和版本核验
type: F
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/genesis_automation, jiuwenswarm/genesis_auth, jiuwenswarm/channels/web/frontend]
files:
  - jiuwenswarm/genesis_workbench/agents.py
  - jiuwenswarm/genesis_workbench/automation_skill_storage.py
  - jiuwenswarm/genesis_workbench/execution_contract.py
  - jiuwenswarm/genesis_workbench/router.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/runtime_execution.py
  - jiuwenswarm/genesis_workbench/skills_recorder.py
  - jiuwenswarm/genesis_workbench/task_drafts.py
  - jiuwenswarm/genesis_workbench/task_lifecycle.py
  - jiuwenswarm/genesis_workbench/task_planning.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/genesis_automation/compiler.py
  - jiuwenswarm/genesis_automation/router.py
  - jiuwenswarm/genesis_auth/dev_server.py
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/SkillSavePreviewCard.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TaskDraftCards.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchAiDrawer.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchQuickLauncher.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchScopeCard.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchSkillRunnerView.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchSlashMenu.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/types.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/useWorkbenchStore.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/verification.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbench.css
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchApi.ts
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/tests/workbenchBudgetResume.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/workbenchVerificationBrowser.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/workbenchSkillActivationBrowser.test.mjs
  - tests/unit_tests/genesis_automation/test_genesis_automation.py
  - tests/unit_tests/genesis_automation/test_m1_m4_skill_unification.py
  - tests/unit_tests/genesis_workbench/test_genesis_workbench.py
  - tests/unit_tests/genesis_workbench/test_workbench_execution_acceptance.py
  - tests/unit_tests/genesis_workbench/test_workbench_reconciliation.py
  - tests/unit_tests/genesis_workbench/test_workbench_tab_opening.py
  - tests/unit_tests/genesis_workbench/test_workbench_runtime_proxy.py
designs: []
design_note: 按用户确认的 docs/workpal/应用助理 实施计划执行。开发期间明确取消旧数据与旧结构的兼容，无独立 D。
---

# WorkPal P5.4 技能启用、停用和版本核验

接续 [P5.3](F_20261220_0209_workbench-teaching.md) 和[实施计划 §9](../../../docs/workpal/应用助理/应用助理开发实施与验收计划_2026-12-17.md)。基线为 d118bcef3 和进入本阶段前的未提交工作区。契约见 [S_01](../specs/jiuwenswarm/genesis_workbench/S_01_read_only_execution.md) 与 [S_04](../specs/jiuwenswarm/genesis_workbench/S_04_report_handoff_and_skills.md)。

## 使用和执行边界

- 选择已声明的方法后可补充自然语言，确认发送才交给模型。方法内容变化或不可用时须重新选择。技能页和斜杠只显示当前上下文可选择的项。
- 已核验数据任务可保存为不可变定义。带变量的流程要求两组不同输入，固定流程要求两次独立试跑。这是本阶段的保守启用门槛，不能证明未测试条件。用户点击启用后，运行仍须逐次确认范围并重新核验。
- 手工示教与操作说明不能自动回放。启用只针对已独立验证的读取和计算。脚本、交互写入、任意混合编排与通用 MCP 观察不能升级为直接运行。人工批准或操作完成不会生成业务核验结论。
- 取消历史迁移。删除旧录制列表、快捷搜索转提示词、按名称或域名自动注入、独立核对技能存储和编译目录回退。移除 reconciliation_skills.py，未触碰用户数据和 openJiuwen 核心结构。运行视图只跟踪、取消或恢复当前运行。

## 复审与验收

1. 先复现旧包仍被接受、草稿无启用证据。复审补测了步骤文件更改、定位文件缺失、旧录制误入方法列表。方法和观察器分别校验策略、版本与内容。验证旧目录同名包无法在当前流程撤下时补位。
2. 再查保存、停用和重试。对照受控 HTTP MCP 的两组参数、重复输入、停用后确认、重新启用、文件篡改和错误来源。只有两次有效核验可启用，重复确认及失效证据不派发。UI 对照启用标识、参数和任务编号，缺证据不显示运行。
3. 代理复审发现开发代理拒绝 GET 和嵌套子路径，Windows 上拒绝请求时可能丢失 403。增加受限路由、查询透传及小请求体处理，并以本机 HTTP 服务复测拒绝、目录、示教、启用和取消。
4. 最终验收使用独立数据目录运行 pytest 的 genesis_workbench、genesis_automation 和桌面契约，共 491 项通过。Electron 两组 Node 测试 40 项、Web workbench 测试 82 项、国际化 8 项均通过。Chromium 使用真实组件和受控目录响应，测试中英文窄栏、键盘和鼠标选择、补充文本阻止直接运行和方法版本传递。浏览器用例捕获派发请求，服务端通过本机 HTTP、受控 MCP 和模型替身验收，未连接真实业务、真实大模型或安装包。
5. 限制与恢复。目录会复查引用证据，长期积累大量任务时的读取成本仍需现场测量。依赖或历史证据不可用时先检查来源，再停用并重新试跑。关闭入口须保留在途运行记录，不能切换回旧执行器。

**English.** Declared model methods, verified read tasks and manual demonstrations have separate actions. Trial evidence enables a specific revision. Every new execution requires confirmation and verification. Unsupported WorkPal formats are excluded. Local tests used controlled fixtures and do not grant production release.
