---
id: F_20261209_1609_workbench_tab_instances
type: F
title: 工作台标签实例与任务会话
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-09
modules:
  - jiuwenswarm/genesis_workbench
  - jiuwenswarm/genesis_automation
  - jiuwenswarm/channels/desktop/electron
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench
files:
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/genesis_workbench/datasets.py
  - jiuwenswarm/genesis_automation/mcp_executor.py
  - jiuwenswarm/channels/desktop/electron/workbench_views.cjs
  - jiuwenswarm/channels/desktop/electron/browser_panels.cjs
  - jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/useWorkbenchStore.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchEmbeddedView.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchAiDrawer.tsx
designs:
  - D-20261209-1528-workbench-universal-multitab-and-atomic-tools
---

# 工作台标签实例与任务会话

首批交付增加了新建标签、可编辑地址、同应用多开、将临时标签存为个人应用，以及打开现有应用时按实际标签绑定浏览器。工作台前端按标签 ID 管理窗体、消息及执行状态，按应用 ID 查询已有历史。临时页使用独立的非持久会话分区。保存为个人应用沿用确认表单，只保存应用信息。

新的回合携带 `context_tab_id`。Electron 在签发目标前复核实例与应用，精确目标不匹配时拒绝派发。旧调用按应用找标签时，需要能唯一定位。仅查看模式中，被明确引用的已打开业务页可按标签 ID 读取，采集结果记录对应标签。目标接入继续使用现有环回发现、MCP 包装器和工作台执行器。任务空间浏览器及主 Agent 的调用保持独立。

## 设计落实与剩余工作

标签分配由桌面前端生成实例 ID，Electron 对已加载标签和应用身份负责。空白页在输入地址前仅有标签壳体。会话仍沿用既有已登记应用的历史归属，迁移到跨应用行程的独立会话契约属于后续闭环。当前 `@` 精确引用已打开的目录标签。目录中未打开的目标由聊天启动、临时 URL AI 授权、多目标协同写入、全量覆盖清单、真实 SSO 接续和跨标签技能回放尚待接入。

## 验证

- Electron 与 Playwright 的隔离 Windows 复测使用同一应用的两个实际网页实例。A 最初在第 1 页，B 在第 3 页。指定 B 导航至第 2 页并重新采集后，A 仍在第 1 页。
- Electron 回归覆盖同应用双开、错误应用身份、临时页隔离、目标租约及既有工作台浏览器护栏。
- 后端与前端回归覆盖既有会话和浏览器策略、独立标签及会话 ID、打开临时地址、已有历史及 `@` 选择。
- 真实组织 SSO、未打开目录应用的 AI 自动启动和两系统组合交付进入下一批联调。

现行契约见 [S_01](../specs/jiuwenswarm/genesis_workbench/S_01_read_only_execution.md)，规划见 [多标签与原子工具设计](../designs/active/D-20261209-1528-workbench-universal-multitab-and-atomic-tools/design.md)。
