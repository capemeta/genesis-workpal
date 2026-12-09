---
id: F_20261208_1542_workbench-write-effect-recovery
type: F
title: 工作台预填复核、单次审批和业务结果核对
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/genesis_automation, jiuwenswarm/channels/desktop/electron, jiuwenswarm/channels/web/frontend/src/genesis/workbench]
files:
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/genesis_automation/router.py
  - jiuwenswarm/genesis_automation/run_state.py
  - jiuwenswarm/genesis_automation/runner.py
  - jiuwenswarm/channels/desktop/electron/workbench_views.cjs
  - jiuwenswarm/channels/desktop/electron/preload.cjs
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/useWorkbenchStore.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchSkillRunnerView.tsx
  - tests/unit_tests/genesis_automation/test_workbench_effect_recovery.py
  - tests/unit_tests/genesis_automation/test_m1_m4_skill_unification.py
  - tests/electron/workbench_views.test.cjs
designs:
  - D-20261208-1005-workbench-cross-system-office
---

# 工作台预填复核、单次审批和业务结果核对

## 实施范围

- 既有服务端运行流程已经记录超时的业务键。问题出现在续跑重新标记 `running` 并清空检查点时，同一外部写入可能再次派发。本次在工作台服务端入口启用单运行锁、请求标识、派发前的操作记录及待核对状态，保留业务侧取证的接口。任务空间主 Agent 的初始装配、工具入口和显式旧技能调用契约沿用已有路径。
- Electron 预填使用表单校验标识。交互式技能和工作台兼容执行通过单次审批校验绑定当前真实控件。执行响应未知时，交互式技能保留当前版本及待核对步骤；业务已确认完成后跳过该步。工作台协同审批要求当前回合校验通过。
- 当前以本机模拟业务验证。真实系统接入还需明确可写字段、记录标识、业务回执或状态查询，以及授权范围。通用 DOM 操作缺少统一业务回执时仍交由用户核对。线上主 Agent 的全链路响应指标和发布阈值仍待实测。

## 验证

- 本地业务 HTTP 夹具先提交记录再主动断开响应，随后从新执行器恢复。重复启动和续跑均保留待核对状态。只读查询确认已提交后，跳过该记录并继续下一条。并发放行、worker 中断、无法确认结果和确认未提交均已覆盖。
- 真实 Electron 内置表单验证预填可以正常执行，表单值变化和同源换页后的旧预填会被拒绝。批准后编辑表单的旧授权失效，同一个令牌第二次提交被拒绝。模拟提交计数为一次。
- 通过 134 项 Python、27 项 Electron 和 8 项前端定向测试。真实 Electron 浏览器并行测试在工作台继续双系统核对、追加报告和技能回放时，从同实例持续读取任务空间浏览器。空闲 30 次快照的 P95 为 30.7 ms，并行 50 次为 46.0 ms。两组快照错误数均为 0。该结果覆盖浏览器调用耗时。
- 任务空间既有真实 Electron 集成测试在临时运行器补齐其 SVG 加载配置后通过，覆盖浏览器目标隔离、并发会话、标签切换、忙碌回收及登录态。线上模型和主 Agent 整轮耗时与取消率还需另测。

[当前实现契约](../specs/jiuwenswarm/genesis_workbench/S_05_write_effect_recovery.md)
