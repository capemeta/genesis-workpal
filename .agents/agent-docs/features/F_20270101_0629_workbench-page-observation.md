---
id: F_20270101_0629_workbench-page-observation
type: F
title: 应用助理目标页面观测与规划目录隔离（A3a、A3b）
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/channels/desktop/electron, tests/unit_tests/genesis_workbench, tests/electron]
files:
  - jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_observation.cjs
  - jiuwenswarm/genesis_workbench/page_observation.py
  - jiuwenswarm/genesis_workbench/browser_pool.py
  - jiuwenswarm/genesis_workbench/live_source_hydration.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/multi_source.py
  - jiuwenswarm/genesis_workbench/delegation_bridge.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/genesis_workbench/navigation/engine.py
  - jiuwenswarm/genesis_workbench/navigation/adapter.py
  - jiuwenswarm/genesis_workbench/navigation/primitives.py
  - tests/electron/workbench_observation.test.cjs
  - tests/unit_tests/genesis_workbench/test_page_observation.py
  - tests/unit_tests/genesis_workbench/test_workbench_tab_opening.py
  - tests/unit_tests/genesis_workbench/test_workbench_delegation_phase3.py
designs: [D-20261231-1327-workbench-browser-reliability]
---

# 目标页面观测与规划目录隔离

## 范围

2027-01-01 用户确认[设计 §5.3](../designs/active/D-20261231-1327-workbench-browser-reliability/design.md)。在工作区 `006b88e89` 和已有 A1、A2 修改上实施 A3a 与 A3b，更新[统一执行契约](../specs/jiuwenswarm/genesis_workbench/S_01_read_only_execution.md)。未修改 openJiuwen、业务站点授权、持久格式及录制或人工 RPA 定义。生产刷新保持关闭。

## 运行路径和取舍

1. [宿主环](../../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs)在实际发起时登记主帧与端点，后发请求失败也隔离旧响应。导航基线一次取得当前绑定、下一个响应序号和下一个发起序号，两个下界均包含。重新挂载和新文档隔离旧回调。请求范围的补充比较保留页长、重复查询和有界 POST 体的差异。无法证明位置时按独立请求处理，不能由此推导序列连续。
2. [配对](../../../jiuwenswarm/channels/desktop/electron/workbench_observation.cjs)只在受限连接下由 v1 参数启用。短期票据只允许同一页面、主帧、修订和窗口取一次。正文仍在原有环内。未完成、丢弃和淘汰分别标明，无法定位时保守标记文档缺口。原生候选与展示分开扫描，最多 30 项元数据，列表仍最多 20 项。页面自报不能建立就绪。旧调用和人工流程精确响应接口保持独立。
3. [浏览器池](../../../jiuwenswarm/genesis_workbench/browser_pool.py)按实际客户端协商。使用公开 `call_tool`，不从渲染文本恢复协议。主槽延迟连接及次槽重连各自发现。抛错、失败对象、缺失版本、重复键、非有限数、类型冲突、错配均不能构造成功。未声明能力的旧端只保留旧读取。公开工具拒绝私有参数。
4. [页面读取](../../../jiuwenswarm/genesis_workbench/page_observation.py)在同一读锁内检查回合、授权与精确标签，分别核对两份头、请求归属、当前性和数据结构。已确认列表为真，完整窗口无业务列表为假，证据缺口为未知。可信空要求有明确零行和零总数且无冲突。就绪只表示可以停止泛发现。
5. [回合桥接](../../../jiuwenswarm/genesis_workbench/runtime_bridge.py)在阶段发现、跟随可见链接、配方导航及后续回合使用成对读取。目标判断先于试跑裁剪和引用合并。引用页不参与目标进度和列对齐统计。已有等待在锁外执行，不额外嵌套重试。原页复用另取独立窗口。严格观测不会触发 A2 的私有恢复。循环保护在有明确选择器时忽略临时引用变化，只有临时目标时仍按目标区分。

## 验证与复审

在 Windows、仓库虚拟环境、本机 Playwright Chromium 与已安装的 @playwright/mcp 上验证。测试仅使用合成页面、回环地址或测试拦截，不访问真实业务系统。真实 stdio 用例需要 `SWARM_TEST_MODULES` 指向含 @playwright/mcp 的 node_modules，`SWARM_TEST_BROWSER` 指向可调试的 Chromium 可执行文件。

### 复审修正

- 首轮检查主次槽、临时标签、阶段等待及目录。修正作用域变化后异步派发、跨标签相同请求号、前次枚举残留和覆盖空结果的问题。首轮回归还发现相同选择器加轮换引用时原有循环保护失效，已同时修正并验证不同目标不会互相锁死。
- 第二轮检查新旧连接、配对消费、事件回调和退出。重新挂载时撤销旧监听，过期或已用票据释放。请求失败与正文解析交错时禁止迟到正文恢复旧记录。GET 页长及重复参数变化、同址 POST 体变化会隔离旧响应。
- 第三轮从导航结果追踪多来源与委派分支。两处共用的 `probe_single_tab` 先前只保留响应序号，已改为携带导航三元组并按同一标签成对读取。委派要求数据集却缺少有效观测或没有产出时返回失败，避免空成功。

### 实际验证

以下为分组运行，存在重叠。PowerShell 从仓库根使用虚拟环境，`$t` 为 `tests/unit_tests/genesis_workbench`。未执行仓库禁止的静态检查和格式化。

```powershell
python -B -m pytest -q --asyncio-mode=auto -p no:cacheprovider -o addopts='' --tb=short -o log_cli=false --show-capture=no $t/test_live_source_hydration_and_history_recipe.py $t/test_workbench_tab_opening.py $t/test_workbench_multitab_phase1.py $t/test_workbench_navigation_engine.py $t/test_dom_read.py $t/test_teaching_automation_m1.py $t/test_automation_a2.py $t/test_automation_a3.py $t/test_automation_m2_m3.py $t/test_3d_history_ledger_and_restore.py $t/test_observed_recipes.py $t/test_3b_reachability_loop_and_recovery.py $t/test_controlled_recovery_d3.py $t/test_reload_scheduler.py $t/test_page_observation.py $t/test_4a_query_generation_and_recipe_v2.py $t/test_1b_wait_and_recipe_freshness.py $t/test_callable_flows.py $t/test_runtime_wirings_e2e.py -s $t/test_workbench_loop2_matrix.py $t/test_navigation_b2.py $t/test_automation_pagination_failures.py $t/test_automation_a6_consistency.py $t/test_automation_m5_dataset_heal.py
python -B -m pytest -q --asyncio-mode=auto -p no:cacheprovider -o addopts='' --tb=short -o log_cli=false --show-capture=no $t/test_page_observation.py $t/test_workbench_multitab_phase1.py $t/test_workbench_crosstab_phase2.py $t/test_workbench_delegation_phase3.py $t/test_cross_system_prefill_e2.py $t/test_workbench_tab_opening.py -s
node --test --test-concurrency=1 tests/electron/browser_panels.test.cjs tests/electron/workbench_views.test.cjs tests/electron/workbench_nav/workbench_nav.test.cjs tests/electron/target_mcp_wrapper_policy.test.cjs tests/electron/workbench_reload_isolated.test.cjs tests/electron/workbench_universal_pagination.test.cjs tests/electron/workbench_automation_a1.test.cjs tests/electron/workbench_automation_a2.test.cjs tests/electron/workbench_query_gen_4a.test.cjs tests/electron/workbench_observation.test.cjs tests/electron/workbench_automation_m2_m3.test.cjs tests/electron/workbench_dom_records.test.cjs tests/electron/workbench_automation_m5.test.cjs
node --test tests/electron/workbench_observation.test.cjs
python -B -m pytest -q --asyncio-mode=auto -p no:cacheprovider -o addopts='' --tb=short -o log_cli=false --show-capture=no "$t/test_reload_turn.py::test_real_turn[lost_close]" "$t/test_reload_turn.py::test_real_turn[disconnect]" "$t/test_reload_turn.py::test_real_turn[redirect]" -s
```

- Python 定向回归 378 项通过，覆盖真实 stdio、导航、主次标签、配方、数据采集、回合、录制相关测试和自动化。实际 Chromium 用例让基线前请求延迟返回，对照普通列表和严格窗口。另增 0、20、257 条引用与试跑的组合、联合读取对照。
- 补齐联合采集和委派后重跑 98 项通过，含跨标签、跨应用、错误委派回执、主次槽和真实 stdio。临时标签经 HTTP 受理、SSE、规划和 DOM 采集的回合使用测试读取器。真实包装器、浏览器池和页面的契约另行贯通，未把两组证据合称一次真实业务站点运行。
- Node 与 Electron 组合 195 项通过，追加容量和页面来源案例后单独重跑宿主观测 8 项全部通过。
- 扩大 Python 回归时 494 项通过、1 项初始观测失败。不同轮次隔离 Electron 的 `disconnect` 和 `redirect` 在首次画像前后退出，派发为零。加入临时诊断后 22 项回合测试及 32 次独立首次画像全部通过。撤掉诊断后另一次 `lost_close` 已有销毁和释放回执，进程等待仍超过 5 秒。三个场景在原始测试宿主上定向复跑通过。无法稳定复现，未放宽等待阈值或释放要求，保留 Windows 隔离宿主稳定性风险。此处不能用重试成功证明根因已消除。

- 最终恢复原测试宿主，执行 `python -B -m pytest -q --asyncio-mode=auto -p no:cacheprovider -o addopts='' --tb=short -o log_cli=false --show-capture=no $t/test_reload_turn.py -s`，22 项全部通过（76.67 秒）。未改测试超时、准入或销毁断言。

## 后续边界

本次没有把候选提升成捕获许可。A3c 接着核验已选来源的绑定、筛选和读取合同，补上宽表执行点的绑定复核、逐页 GET、续读、已观察 POST 序列、选择后重绑定和交付前校验。宽表本轮先以标签和请求号分隔尝试。A3d 负责跨版本及多消费者联合验收和性能对照。录制与人工流程只能持久化业务条件，重新执行时仍需取得新的运行证据。
