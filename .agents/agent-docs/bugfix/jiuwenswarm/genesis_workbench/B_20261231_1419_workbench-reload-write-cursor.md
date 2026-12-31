---
id: B_20261231_1419_workbench-reload-write-cursor
type: B
title: 工作台刷新漏判写请求与回执丢失后继续采集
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
designs: [D-20261231-1327-workbench-browser-reliability]
---

# 工作台刷新漏判写请求与回执丢失后继续采集

## 现象与复现

本地受控复现，未使用用户站点或会话。在同一标签先产生一条列表响应，下一响应序号为 2，下一写序号仍为 1。刷新触发第一条写请求时，旧代码按响应序号 2 过滤，写请求 1 被漏掉。反过来，历史写入较多时可能把刷新前的写请求算进本轮。

另有两个独立出口。列表到达后的 400 ms 等待结束直接返回，加载抛错时也直接返回。即使游标正确也可能跳过最后的写检查。上层把超时、断连或无效回执按普通获取失败处理，允许继续尝试后续数据路径。

## 根因与修复

`createNetworkRingCollector` 为响应和写请求独立计数。保留响应游标用于刷新后的列表查询，另取写游标用于同一目标的写检查。刷新调用之前检查观察能力，调用之后集中判定。观察中断、关闭和取消不能变成成功回执。上层将没有可信回执的调用交给既有未核验终态。三条消费路径及兼容策略见[实施记录](../../../features/F_20261231_1419_workbench-reload-receipts.md)。

## 回归证据与边界

- 修复前新增的游标与异常用例能复现问题。修复后真实采集器覆盖双向序号偏移，定向用例覆盖超时伴随写入、取消伴随写入、等待末尾写入、观察短暂缺失及派发前缺失，后者调用次数为零。
- Chromium 在本机回环服务读取列表，刷新发现新列表后发起一次 POST。独立确认服务端收到一次请求且返回 204，工具报告 `UNSAFE_WRITE_REQUEST_DETECTED`。这证明能发现已发送请求，不能证明阻止了请求。
- Python 覆盖丢失、冲突和畸形回执及在途取消。配方经 HTTP 事件流验证只发起一次刷新，不继续采集或交付正常摘要。未验证真实企业站点、未分类请求和观察窗口结束后的异步效果。
