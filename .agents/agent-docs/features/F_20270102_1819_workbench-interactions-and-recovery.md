---
id: F_20270102_1819_workbench-interactions-and-recovery
title: 应用助理审批、选择、人工检查点与历史批次恢复
type: F
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/genesis_automation, jiuwenswarm/channels/web/frontend, tests/electron, tests/unit_tests/genesis_workbench]
files:
  - jiuwenswarm/genesis_workbench/automation_runner.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_automation/run_state.py
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/BatchRecovery.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TaskMaintenance.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchApi.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/automationAdmission.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/types.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchApprovalCard.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchNavChoiceCard.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchAiDrawer.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/useWorkbenchStore.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbench.css
  - jiuwenswarm/channels/web/frontend/src/genesis/interaction/InteractionCard.tsx
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/overrides/genesis.en.json
  - jiuwenswarm/channels/web/frontend/src/i18n/overrides/genesis.zh.json
  - jiuwenswarm/channels/web/frontend/tests/workbenchAutomationAdmission.test.mjs
  - tests/electron/workbench_purchase_replay.py
  - tests/electron/workbench_purchase.integration.cjs
  - tests/unit_tests/genesis_workbench/test_automation_a3.py
  - tests/unit_tests/genesis_workbench/test_automation_m4_safety.py
  - tests/unit_tests/genesis_workbench/test_teaching_automation_m1.py
designs: [D-20270102-1314-workbench-human-handoff, D-20261231-1327-workbench-browser-reliability]
---

# 应用助理审批、选择、人工检查点与历史批次恢复

依据[交互设计](../designs/active/D-20270102-1314-workbench-human-handoff/design.md)与[写入效果和恢复契约](../specs/jiuwenswarm/genesis_workbench/S_05_write_effect_recovery.md)。

审批、菜单和页签选择、人工暂停共用 React 卡片。审批提交以当次审批号锁定，只有同一等待项能消费响应。选择保留候选令牌及菜单路径。人工核验仅允许明确编排的顶层暂停、等待与末次暂停后读取，使用步骤编号替代布尔确认。用户在原页操作，恢复时核验权限、版本、页签与输入。登录核验、技能审批和批次写入各自判断权限。

工作台从修订历史进入当前版本的最近批次。未知行按账本事件序号与独立回执核对。刷新失败时撤销旧账本操作入口，迟到响应不能覆盖当前账本。原列映射留在服务端，恢复重新验证原数据和批准范围。核实最后一行后全部成功则结束。未完成时重新预检并单独确认剩余项。

复审处理了重复审批、旧检查点跳步、历史映射缺失、旧账本回填及空范围提示。开发期同步更新前后端接口，不迁移旧流程。Python 定向回归 178 项通过，含 5 项真实 Electron 登录接管。前端 20 项通过。Windows Electron 采购夹具通过真实工作台渲染与 ASGI 请求转发，独立查询核实 P002 后仅批准 P003。流水中 P001、P002、P003 各一次。覆盖进程中断、撤权、拒绝后一次重试及并发竞争。审批使用受控会话，菜单和页签选择核对组件输出的令牌及选项。连续两次人工核验拒绝旧步骤确认。未连接实际采购系统。

## English summary

The Workbench shares an interaction card across approvals, menu and tab choices, and manual checkpoints. The current step ID guards a checkpoint resume. Batch history reopens the original run and checks the latest ledger against independent evidence. The server revalidates the saved upload mapping and requires fresh confirmation for remaining writes. The Electron fixture recorded each of three purchase orders exactly once.
