---
id: F_20261231_1419_workbench-reload-receipts
type: F
title: 应用助理当前页刷新回执与异常收尾（A1a）
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/channels/desktop/electron]
files:
  - jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs
  - jiuwenswarm/genesis_workbench/live_source_hydration.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - tests/electron/target_mcp_wrapper_policy.test.cjs
  - tests/unit_tests/genesis_workbench/test_live_source_hydration_and_history_recipe.py
  - tests/unit_tests/genesis_workbench/test_observed_recipes.py
  - tests/unit_tests/genesis_workbench/test_workbench_tab_opening.py
  - tests/unit_tests/genesis_workbench/test_workbench_execution_acceptance.py
designs: [D-20261231-1327-workbench-browser-reliability]
---

# 应用助理当前页刷新回执与异常收尾（A1a）

## 范围与版本

基于 `d63859980` 的本地工作区，按[浏览器可靠性设计](../designs/active/D-20261231-1327-workbench-browser-reliability/design.md) §5.1 交付 A1a。仅覆盖现有刷新入口，工具入参与用户提示键保持不变。当前行为见[只读执行契约](../specs/jiuwenswarm/genesis_workbench/S_01_read_only_execution.md)，复现与独立副作用证据见[缺陷记录](../bugfix/jiuwenswarm/genesis_workbench/B_20261231_1419_workbench-reload-write-cursor.md)。

## 实施与取舍

- Electron 的 `reloadCurrentPage` 在刷新前取得两个游标。派发后各出口均检查写记录、取消、页面与目标有效性及最终来源。列表到达只缩短轮询，末尾等待仍在核验范围内。复用传输层按请求 ID 管理的取消控制器，调用结束即移除。
- `live_source_hydration.py` 的 `safe_reload_current_page` 统一负责加锁、目标标签路由、调用与回执解析。导航恢复、页面接口重绑定、`runtime_bridge.py` 的配方复用共享同一结果。只有确认成功才消费响应序号。等待锁时取消不登记操作，在途取消登记实际标签后继续传播取消。
- 兼容已有成功回执省略 `unsafe_effect` 或 `reloaded`，仍要求成功标志、合法地址和有效序号。仅识别已知派发前拒绝。空响应无法证明工具未调用，保守停止。旧宿主可能也返回形式合法的成功，须同步部署桌面端与后端。
- 保留既有 `turn.incomplete` 及丢弃摘要语义，不新建异常通道。没有扩大自动刷新条件，没有引入新的文档代次或时间预算参数。

## 验证与复审

在 Windows 使用仓库虚拟环境、Playwright、本机 Chrome 和匹配项目的 MCP 包。使用本地页面与隔离测试数据，不调用真实业务站点。

| 入口 | 验证结果 |
|---|---|
| Node 的 target_mcp_wrapper_policy、workbench_nav、workbench_universal_pagination | 71 项通过，无跳过。含真实 Chromium 列表后写入、双向游标偏移、等待末尾、超时、取消、观察中断、分页与导航 |
| pytest 的 live_source_hydration_and_history_recipe、observed_recipes、workbench_multitab_phase1、workbench_navigation_engine、workbench_tab_opening | 149 项通过。覆盖主标签、临时标签与配方 HTTP 事件，断连、无效回执与取消 |
| pytest 的 workbench_execution_acceptance | 204 项。首次 203 项通过，1 项等待旧版提示超时。按现行前端契约修正后该项单独复跑通过，随后 3 项 Chromium 验收联合复跑全部通过。其余 201 项沿用本轮首次结果 |

对照当前实现复核了三处测试差异。临时标签替身补齐真实回执并断言只刷新一次。已知菜单地址时要求地址命中，另测未知地址的中等证据。分页采集提示改为核对 `ui_table_extract`、警示级别与中英文文案。未修改导航策略、前端组件或语言资源。复审补测短暂写观察异常、取消与写入同时发生、深层畸形响应，防止未知状态被当成正常完成。

## 遗留与下一步

A1a 只发现观察范围内的可识别写入。已发送的请求无法撤回，观察窗口以外的异步行为和企业站点未覆盖。A1b 先验证宿主能否证明文档可重载、无未保存输入及请求保护安装和清理成功，再决定能否启用受保护刷新。未完成其余设计阶段，未提交或发布。
