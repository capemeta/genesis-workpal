---
id: F_20261231_2141_workbench-reload-isolated-turn
type: F
title: 应用助理受保护刷新合成应用全链路（A1b-3c）
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/channels/web/frontend, tests/electron, tests/unit_tests/genesis_workbench]
files:
  - jiuwenswarm/genesis_workbench/reload_operations.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - tests/unit_tests/genesis_workbench/reload_stdio_probe.py
  - tests/unit_tests/genesis_workbench/reload_turn_capture.py
  - tests/unit_tests/genesis_workbench/reload_turn_restart.py
  - tests/unit_tests/genesis_workbench/test_reload_turn.py
  - tests/electron/workbench_reload_isolated.guard.cjs
  - tests/electron/workbench_reload_turn.host.cjs
  - tests/electron/workbench_reload_turn.stdio.cjs
  - tests/electron/workbench_views.test.cjs
designs: [D-20261231-1327-workbench-browser-reliability]
---

# 应用助理受保护刷新合成应用全链路（A1b-3c）

## 实施边界

依据[设计 §5.1.12、§7](../designs/active/D-20261231-1327-workbench-browser-reliability/design.md)，在 Windows 本地临时工作空间连接 [3a 传输](F_20261231_2031_workbench-reload-stdio-contract.md) 和 [3b 恢复](F_20261231_2052_workbench-reload-recovery.md)。测试使用真实 ASGI 路由、执行租约、请求受理、MCP stdio、独立 Electron 进程与回环 HTTP 站点。模型由固定读取意图替代，身份与应用域由夹具提供。测试专用工具、主进程路由与授权没有装配到生产，未修改 openJiuwen MCP。

## 关键决策

1. Python 分别启动宿主与 Node 包装器。宿主使用独立临时目录、内存分区和一次性视图。包装器从私有回环连接接收宿主观测，按连接、目标、标签、租约、代次和操作关联准备与执行。回环凭据通过测试进程环境传入，服务只监听本机。该信任模型限受控测试进程，不提供生产身份认证。
2. 独占的 Electron 请求守卫只准入指定主文档和列表 GET。调试协议采集文档和响应，检查模板摘要、加载器、主框架、请求发起与完成。包装器以事件适配器复用 `createNetworkRingCollector`、`captureApiDataset`，核对写游标与逐项取消证据。封闭请求窗口后才返回新观测，缺事件、普通网络失败和未明释放均不能当作明确拦截。400 毫秒观察窗口仅服务固定模板。
3. 按当前列表意图校验操作、标签、观测、代次、范围摘要与请求序号。暂存限一页、1,000 行、1 MiB 的规范化快照。只读已观测响应，禁止补发 GET、翻页、页面自报回退和把当前页升级为全量。销毁视图并核验释放、结算原受理、再验授权和持久化终态后，才经 `validate_sources`、`collect_browser_source` 与 `save_dataset` 发出采集卡片。
4. 宿主结果和业务交付分别记账。可信空列表保留为空。已刷新缺来源、已拦截、待核实、已刷新但交付失败分别返回本地化键并抑制摘要。取消保留 `TURN_CANCELLED` 和原业务操作，未决时附不可重试提示，授权失败不返回操作标识。既有生产路径无服务时不读取新增记录。
5. 手工同址刷新保留录制缺口。将私有工具植入循环内的条件分支，预检、单步、试跑、样本试跑与正式运行均须在派发前拒绝。人工流程不携带宿主能力。

## 验证依据与限制

| 范围 | 证据 |
| --- | --- |
| V01–V06、V03a/b/h/i/j | 复用只读来源、引用页、导航、配方、stdio 能力与共享预算回归。合成回合三次并发争用同一探针，重复执行和关闭复用原结果。三个生产入口仍沿用无自动刷新策略。 |
| V03c–f、l | 站点独立记录方法、路径、次数，宿主另记原生调用数、在途请求和存活视图。覆盖有效、空、延迟、缺来源、登录页、303、POST、延迟写型 GET、错代次、超限、撤权、交付写入失败。核对 SSE 与落盘数据。 |
| V03g/k/n | 实际终止包装器、丢失释放回执、提交后取消。重新装配服务后重放 HTTP 请求，断连场景再用新 Python 进程读取原目录，重建 ASGI 路由、重放同一请求并在另一会话换标签发起新请求。两次均须在进入执行流前返回原待办，站点记录不增加。3b 另测进程中断、注册、核实与删除保护。 |
| V03m | 录制事件、嵌套非法操作与既有教学、人工编排和运行器回归。 |

本记录按证据范围列举，不代表 V03a–n 每项组合均在真实宿主执行。未用真实账号、在线模型、完整桌面 UI 或其他操作系统。新进程独立恢复服务状态，原测试进程继续托管站点以统计实际请求。跨平台崩溃、旧 UI 与实时断流、全部故障交叉和真实业务清单仍须单独验收。不得据此为普通页面开启自动刷新。

## 检视与修正

基线为 `006b88e89` 加工作区已有的 3a、3b 变更。仅审查本阶段增量和相邻调用链。主要问题按触发条件和证据列示。

- [重要｜本次引入｜已复现] Windows 上在首个渲染进程就绪前初始化调试会话会卡在准备阶段。`workbench_reload_isolated.guard.cjs` 先载入受控空白页再挂接，业务请求始终经过守卫。
- [重要｜本次引入｜已复现] `workbench_reload_turn.stdio.cjs` 混用客户端预算和扣除本层耗时后的剩余预算，正常请求也可能被拒绝。分别跟踪输入和下游剩余时间，各自不得回升。
- [重要｜本次引入｜已复现] `test_reload_turn.py` 的早期宿主随包装器进程树退出，断连没有独立销毁记录。分开启动两进程，关闭观测连接即撤销，测试在 MCP 清理前核对释放审计。
- [重要｜本次引入｜已证明] `reload_stdio_probe.py` 在结算后交付异常会落入未派发分支。增加持久化终态复核、交付失败分支和双语反馈。`runtime_bridge.py` 取消时保留待核实提示，历史保留取消状态。分别用模拟落盘失败和实际在途取消检验。
- [重要｜本次引入｜已证明] `reload_turn_capture.py` 原校验用 UTF-8 而暂存用 ASCII 转义。18 万个中文字符的标签可从约 540 KB 放大至 1,080 KB。暂存改用同一编码，覆盖限内无损和超限整份拒绝。

- [重要｜本次引入｜已复现] `test_reload_turn.py` 原本并发提交 GET 和 POST 却只接受一种到达顺序。真实 Chromium 曾先触发 POST 拦截，后续列表 GET 也被守卫挡住。用 Promise 链分别构造读后写和写后读，前者验证明确拦截，后者因额外请求无法完整核对而保留待核实。两者都独立要求服务端写命中为零。

## 执行记录

2026-12-31 Windows 实测。按运行批次报告，存在重复覆盖，不累加。最终 `test_reload_turn.py` 22 项全部通过且无跳过，含 17 个真实回合场景、一次协议往返、一个多字节预算测试和三组非法流程测试。Python 相邻回归 324 项通过。一次额外联合检查因清空 pytest 默认参数未带上异步模式，9 项未执行，恢复 `--asyncio-mode=auto` 后包含这 9 项的定向联合回归 44 项通过。桌面端 154 项通过，调整后重跑守卫与视图 36 项全过。前端语言资源 8 项和交互辅助函数 31 项通过。

## 复现

在仓库根目录激活虚拟环境并设置 `PYTHONPATH` 为仓库根。需 Node、桌面端 Electron 依赖和图形会话。未安装 Node 或 Electron 时桌面联动用例会跳过，验收必须核对跳过数。桌面浏览器回归另需可用的 Playwright 与 Chromium。

```powershell
$t = 'tests/unit_tests/genesis_workbench'
python -B -m pytest -q --asyncio-mode=auto -p no:cacheprovider -o addopts='' --tb=short -o log_cli=false --show-capture=no $t/test_reload_turn.py -s
python -B -m pytest -q --asyncio-mode=auto -p no:cacheprovider -o addopts='' --tb=short -o log_cli=false --show-capture=no $t/test_reload_turn.py $t/test_reload_operations.py $t/test_reload_stdio.py -s
python -B -m pytest -q --asyncio-mode=auto -p no:cacheprovider -o addopts='' --tb=short -o log_cli=false --show-capture=no $t/test_reload_turn.py $t/test_reload_operations.py $t/test_workbench_execution_acceptance.py -k "test_reload_turn or test_stdio_dispatch_requires or test_cancel_during_registration or test_cancellation_after_send or test_http_replay_conflict or test_runtime_http_turn_retries or test_data_plan_http_replay or test_p52_verified_draft or test_repeated_cancel or test_runtime_http_exact_tab or test_cancel_before_first_worker" -s
python -B -m pytest -q --asyncio-mode=auto -p no:cacheprovider -o addopts='' --tb=short -o log_cli=false --show-capture=no $t/test_reload_stdio.py $t/test_reload_operations.py $t/test_live_source_hydration_and_history_recipe.py $t/test_workbench_tab_opening.py $t/test_workbench_multitab_phase1.py $t/test_workbench_navigation_engine.py $t/test_dom_read.py $t/test_teaching_automation_m1.py $t/test_automation_a2.py $t/test_automation_a3.py $t/test_automation_m2_m3.py $t/test_3d_history_ledger_and_restore.py
node --test --test-concurrency=1 tests/electron/browser_panels.test.cjs tests/electron/workbench_views.test.cjs tests/electron/workbench_nav/workbench_nav.test.cjs tests/electron/target_mcp_wrapper_policy.test.cjs tests/electron/workbench_reload_isolated.test.cjs tests/electron/workbench_universal_pagination.test.cjs tests/electron/workbench_automation_a1.test.cjs tests/electron/workbench_automation_a2.test.cjs
Set-Location jiuwenswarm/channels/web/frontend; npm run test:i18n-locales; if ($LASTEXITCODE -ne 0) {exit $LASTEXITCODE}; node --test tests/workbenchUxHelpers.test.mjs tests/workbenchCollectionProvenance.test.mjs tests/workbenchHistoryAndMentions.test.mjs
```
