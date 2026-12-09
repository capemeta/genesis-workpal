---
id: S_04_workbench_report_handoff_and_skills
type: S
title: 工作台报告追加、移交与技能契约
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-08
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/genesis_automation, jiuwenswarm/channels/desktop/electron, jiuwenswarm/channels/web/frontend/src/genesis/workbench]
files:
  - jiuwenswarm/genesis_workbench/reconciliation.py
  - jiuwenswarm/genesis_workbench/reconciliation_skills.py
  - jiuwenswarm/genesis_workbench/automation_skill_storage.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/genesis_automation/runner.py
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchReportHandoff.tsx
---

# 工作台报告追加、移交与技能契约

- 同一个核对结果 ID 支持独立生成或追加 `xlsx`、`docx`、`pptx`。PPT 具备可编辑图表、异常样例及计算口径和来源 ID。追加格式复用已保存的数据，文件校验和原子发布沿用 [S_03](S_03_cross_system_reconciliation.md)。
- 当前本机账号可显式选择同一工作台会话中最多五份核对报告。服务端按会话、账号、核对结果 ID 和格式查找并校验全部文件。选择项重复时去重。校验失败返回错误。前端把文件交给任务空间未来的新草稿，保留用户现有的未发送草稿。附件到账以目标草稿实际显示为准。自动发送、截图移交及整包移交另行验收。
- 从真实双系统核对结果保存只读技能时，两个输入必须来自不同的实际工作台页签，并已有可用报告。技能保存应用 ID、表头、关联字段、核对口径和输出格式。技能目录按本机身份隔离。相同定义复用同一技能 ID。技能定义中没有历史数据行。
- 核对技能回放要求当前轮已授权两个来源应用。它按保存的表头分别定位唯一表格，并重新采集当前页。无匹配表格或多个候选时失败，保留已完成的采集。日期范围由用户在来源系统设置，回放可覆盖输出格式。技能回放失败时回合显示错误。成功时新数据及报告具有新的产物引用。
- 工作台录制和成功步骤提纯的自动化技能使用现有编译器，新包写入工作台专属目录。工作台兼容读取此前位于通用目录的旧技能。新的工作台通用自动化技能在服务端续跑时核对保存版本，修改版本后需重新运行。任务空间主 Agent 继续使用既有技能目录和执行入口。
- 预填绑定、单次审批、业务操作待核对及服务端恢复见 [S_05](S_05_write_effect_recovery.md)。

新录制经技能预览和结构化编译生成可重放的技能。已采集的网络记录可用于分析。单次录制中恰好出现的网络接口不会自动写进回放计划。工作台回合只有在完整记录了可重放的导航操作时才显示保存流程入口。跨系统核对继续从核对结果保存专用技能。

## English summary

Workbench can append an editable PowerPoint report from an existing reconciliation and transfer a selected batch of authorized reports into a Task Space draft. Read-only reconciliation skills store their app and table criteria under the Workbench account and capture fresh data during replay. Newly compiled automation bundles stay in Workbench storage.
