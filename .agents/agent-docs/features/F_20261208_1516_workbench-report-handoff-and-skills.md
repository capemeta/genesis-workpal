---
id: F_20261208_1516_workbench-report-handoff-and-skills
type: F
title: 工作台 PPT 追加、报告移交与隔离技能回放
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/genesis_automation, jiuwenswarm/channels/desktop/electron, jiuwenswarm/channels/web/frontend/src/genesis/workbench]
files:
  - jiuwenswarm/genesis_workbench/reconciliation.py
  - jiuwenswarm/genesis_workbench/reconciliation_skills.py
  - jiuwenswarm/genesis_workbench/automation_skill_storage.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/genesis_automation/compiler.py
  - jiuwenswarm/genesis_automation/router.py
  - jiuwenswarm/genesis_automation/runner.py
  - jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchReportHandoff.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/library/libraryChatBridge.ts
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/InputArea.tsx
  - jiuwenswarm/channels/web/frontend/src/App.tsx
designs:
  - D-20261208-1005-workbench-cross-system-office
---

# 工作台 PPT 追加、报告移交与隔离技能回放

## 实施与边界

- PPT 使用现有核对结果，延续 Excel 和 Word 的口径与来源信息。报告移交先校验整批标识，然后复用既有附件入口。移交消息仅交给新草稿的编辑器，已有草稿仍可继续编辑。当前交付范围为核对办公文件。
- 成功核对之后可保存工作台只读技能。应用、列和输出格式来自实际执行记录。回放按当前授权重新取数，表头歧义直接失败。对任意通用录制或聊天轨迹，预览仍使用现有编译器。新包在工作台专属目录中保存，预览内继续支持修订参数和步骤。旧包的读取及既有使用路径继续兼容。
- 通用技能服务端续跑启用版本一致性检查。新增只读回放通过现有工作台浏览器适配器串行执行。主 Agent 的模型、浏览器工具、默认技能目录与 Runtime 装配均沿用原路径。跨系统预填与提交、写入审批、未知写入结果恢复、通用录制技能在真实业务页面的端到端回放仍待验收。

## 验证

- 通过 131 项 Python、26 项 Electron 及 7 项前端定向测试。覆盖三个办公格式口径一致、移交去重与会话归属、草稿编辑器隔离、录制与聊天编译目录隔离，以及修改技能后拒绝续跑原审批回合。
- 真实 Electron、Playwright MCP 和 FastAPI 在两个本地来源上运行。追加 PPT 后独立读取原生图表，验证所选报告准备接口及跨来源拒绝。保存技能后变更两个测试页数据，回放重新采集并产生新 PPT。制造两张符合表头的表格后，回放给出失败终态，未输出报告。同一 Electron 实例内的任务空间浏览器在此期间持续读取自己的目标，模型使用脚本夹具。
- 任务空间既有浏览器集成测试在临时运行器补齐原测试缺失的 SVG loader 后通过，覆盖任务空间浏览器会话隔离、并发、目标切换和登录态。整套主 Agent 的线上同跑负载及真实业务系统验收仍未执行。

[当前实现契约](../specs/jiuwenswarm/genesis_workbench/S_04_report_handoff_and_skills.md)
