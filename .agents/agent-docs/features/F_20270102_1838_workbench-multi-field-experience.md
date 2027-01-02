---
id: F_20270102_1838_workbench-multi-field-experience
title: 应用助理重启恢复与参数化多字段只读经验
type: F
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/channels/desktop/electron, jiuwenswarm/channels/web/frontend, tests/electron, tests/unit_tests/genesis_workbench]
files:
  - jiuwenswarm/genesis_workbench/experience.py
  - jiuwenswarm/genesis_workbench/automation_runner.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/callable_flows.py
  - jiuwenswarm/genesis_workbench/automation_flow.py
  - jiuwenswarm/genesis_workbench/automation_dependencies.py
  - jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_views.cjs
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TaskMaintenance.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchApi.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/ExperienceReview.tsx
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - tests/electron/workbench_purchase_replay.py
  - tests/electron/workbench_purchase.integration.cjs
  - tests/electron/workbench_recording.integration.cjs
  - jiuwenswarm/channels/web/frontend/tests/workbenchExperienceBrowser.test.mjs
  - tests/unit_tests/genesis_workbench/test_callable_flows.py
designs: [D-20270102-1314-workbench-human-handoff, D-20261231-1327-workbench-browser-reliability]
---

# 重启恢复与参数化多字段只读经验

依据[局部设计](../designs/active/D-20270102-1314-workbench-human-handoff/design.md)和[有效契约](../specs/jiuwenswarm/genesis_workbench/S_05_write_effect_recovery.md)。

历史批次以原运行号重新读取详情和账本。上次进程失联时先通过受锁预检恢复悬空派发，核对响应丢失后只读刷新。数据文件缺失或损坏时停止续跑。人工检查点使用 Electron 隔离世界的页面身份标识。标识绑定文档根和可观察的身份信号，跨租约比较。旧页面失效保留原暂停，用户重新发起流程。

多字段经验支持同页 2 至 8 个独立、必填的静态文本目标。用户选择核对字段，输入仅用于逐字匹配，不能改变定位和范围。AI 调用要求当前请求全文或唯一一段引号内文本。两次核验必须一致，完整结果一次写入。原始标签、值和节点标识不进入草稿。编辑后重新回归发布。单字段沿用无参路径。

## 复审与验收

- [重要｜相关既有｜已复现] 人工暂停跨租约仅依赖页签与来源，无法发现同页面切换组织。宿主生成不透明标识，恢复前比较，跨组织与关闭页签请求保持暂停。
- [重要｜本次引入｜已证明] 新参数与原调用说明不一致，模型可能自行猜测核对值。更新调用说明，并在服务端核实用户文本来源及输入结构。
- [重要｜本次引入｜已复现] 测试把只读模式的写入预检当成读取入口。保留原权限边界，直接验证执行器预检，正式只读回归使用 run。

Windows Electron 夹具重建工作台渲染进程与 Python 服务。通过历史入口核对 P004，丢弃已受理的回执响应后刷新，确认剩余 P005。核对真实提交流水。覆盖数据缺失、权限撤销、并发竞争、同页组织变化与旧卡失效。只读经验通过真实 DOM、ASGI 和发布绑定验证，前端通过 Chromium 验证选择及复核。Python 定向回归 253 项，前端 12 项。实际采购站点和真实模型对话未参与。

## English summary

The workstation recovers an interrupted purchase from history and refreshes the ledger after a lost resolution response. Manual checkpoints verify the original document and observable identity across leases. A multi-field read requires an explicit match value and two consistent observations before delivery. Publication binds the reviewed revision and the latest successful regression.
