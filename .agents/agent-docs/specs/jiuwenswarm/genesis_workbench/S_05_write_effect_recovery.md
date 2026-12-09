---
id: S_05_workbench_write_effect_recovery
type: S
title: 工作台表单复核与业务操作结果恢复契约
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-08
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/genesis_automation, jiuwenswarm/channels/desktop/electron, jiuwenswarm/channels/web/frontend/src/genesis/workbench]
files:
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/genesis_automation/router.py
  - jiuwenswarm/genesis_automation/run_state.py
  - jiuwenswarm/genesis_automation/runner.py
  - jiuwenswarm/channels/desktop/electron/workbench_views.cjs
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchSkillRunnerView.tsx
---

# 工作台表单复核与业务操作结果恢复契约

- 新版桌面的预填建议附带宿主签发的单次页面校验标识。宿主核对页签目标、文档代次、字段存在性、原始值和类型。导航、重载、重复使用、表单字段变化或页面切换导致原建议失效，字段变化可按项跳过。预填只操作已复核表单控件，继续由用户确认提交。
- 工作台交互浏览器的高风险审批关联真实待点击控件、文档和当前表单。宿主消费一次审批标识，页面或表单内容变化时拒绝执行。工作台协同服务的审批还必须匹配当前回合。审批未被服务端接受时，前端保留待确认卡片。
- 工作台服务端可接受显式 `request_id`。同一运行目录内，相同请求标识和输入返回原运行记录。相同标识用于不同输入时返回冲突。同一运行每次只允许一个执行者持锁。审批放行要求对应当前检查点标识；后续检查点需要单独确认。
- 服务端在派发点击、表单操作或批量行写入前记录 `operation_id`。业务调用中断或 worker 停在派发期间时，运行进入待核对。重复请求和续跑会读取这个状态。批量行按步骤与业务键记录完成项，输入中同一个业务键对应不同记录时先失败。没有业务键的待写入记录无法可靠去重。
- 停止工作台回合后，技能回放等待已派发步骤写回结果，再释放浏览器连接。收到停止信号后，回放不派发后续步骤。无法确认已发出的操作结果时，保留待核对记录并在停止回执中提示用户。
- 回放用固定版本的 Playwright MCP `target` 参数传递重新可定位的目标。宿主在派发前确认实时控件。浏览器明确要求用户手动操作时，运行进入人工处理，避免把被拦截的操作记录为结果未知。
- `verify_workbench_outcome` 接受已接入的业务侧只读查询函数。业务证明已提交时跳过相同操作；确认未提交时恢复到待继续状态；无法证明时保留待核对。核对函数本身只读取业务结果。交互式技能页在暂未确认结果时阻止继续或重跑该版本，用户可根据业务页面确认已完成后跳过本步。真实业务适配器及统一的跨客户端恢复交互仍需逐系统接入。

## English summary

Workbench binds form reviews to the observed document and applies approvals once. Protected server-side runs use a request identifier, a per-run execution lock and an operation journal. An interrupted write stays pending until a registered business-side verifier can determine the actual outcome.
