---
id: F_20261231_2031_workbench-reload-stdio-contract
type: F
title: 应用助理受保护刷新单连接 stdio 契约验证（A1b-3a）
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/channels/desktop/electron, tests/unit_tests/genesis_workbench, tests/electron]
files:
  - jiuwenswarm/genesis_workbench/browser_pool.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs
  - tests/unit_tests/genesis_workbench/reload_stdio_host.py
  - tests/unit_tests/genesis_workbench/reload_stdio_probe.py
  - tests/unit_tests/genesis_workbench/test_reload_stdio.py
  - tests/unit_tests/genesis_workbench/test_workbench_tab_opening.py
  - tests/electron/target_mcp_wrapper_policy.test.cjs
  - tests/electron/workbench_reload_isolated.fixture.cjs
designs: [D-20261231-1327-workbench-browser-reliability]
---

# 应用助理受保护刷新单连接 stdio 契约验证（A1b-3a）

## 决定与适用范围

基线为 `006b88e89`。按[设计 §5.1.7–5.1.12](../designs/active/D-20261231-1327-workbench-browser-reliability/design.md)和用户确认，仅验证 3a。复查期间工作区另有桌面连接与诊断修改，包括同一包装器内的 `acquireTarget` 与进程异常日志。保留这些修改，按最终工作区运行回归。本次在该包装器只补充私有关闭工具的拒绝规则。

- Windows 本机安装 openJiuwen 0.1.22、Python MCP SDK 1.30.0。两次独立的对照实验使用同一份[模拟宿主](../../../tests/unit_tests/genesis_workbench/reload_stdio_host.py)程序。宿主同时返回展示文本和结构化观测。`BrowserMoveStdioClient.call_tool` 的公开返回只有展示文本。SDK 的 `ClientSession.call_tool` 还能取到结构化字段。现有浏览器客户端还会在部分场景重连，仅靠相同工具名不能证明仍是原连接。
- [单连接实验](../../../tests/unit_tests/genesis_workbench/reload_stdio_probe.py)直接使用仓库已有 SDK 的公开 `ClientSession.list_tools` 和 `send_request`。用严格类型读取错误标志与唯一结构化结果，不解析展示文本，不访问私有 `_session`，未修改 openJiuwen、依赖或通用 MCP 逻辑。对照实验的两次启动相互独立。受保护操作的每个目标只有一次初始化，在同一会话完成发现、观测、准备、执行、关闭。没有为同一目标额外附加 SDK 客户端。
- 实验代码仅在测试目录。普通工作台继续使用原客户端。生产侧在 [连接池](../../../jiuwenswarm/genesis_workbench/browser_pool.py)、[工具装配及主标签读取](../../../jiuwenswarm/genesis_workbench/runtime_bridge.py)和[桌面包装器](../../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs)统一拒绝准备、执行、关闭，不发布给模型。未给生产 `protected_reload` 绑定实现。现行约束见 [S_01](../specs/jiuwenswarm/genesis_workbench/S_01_read_only_execution.md)。

## 实验与证据

[专项测试](../../../tests/unit_tests/genesis_workbench/test_reload_stdio.py)从真实 stdio 子进程独立记录调用顺序、剩余毫秒与关闭模式，不记录凭据、原始参数或业务数据。测试进程只处理合成消息。逐项证据如下。

| 触发 | 验证 |
|---|---|
| 工具缺失、发现不完整、重复声明、类型与必填字段不符、没有停止能力 | 不准备、不执行、不预扣。主标签不能把连接借给别名或未绑定标签 |
| 画像和接口代次错配、数据已就绪、观测被截断 | 不派发。观测只覆盖夹具固定的单路由与查询，不代表已实现生产 A3 的完整查询验证 |
| 额度耗尽、锁等待超时、资格过期、准备后撤权或换槽 | 预留前不扣费。预留后即便拒绝也不退款。已丢失的槽不重连或转向新槽关闭 |
| 同一回合并发 | 通过 `safe_reload_current_page` 的配方公共入口、真实导航恢复函数和页面重绑定函数竞争同一标签。测试接缝只返回旧路径可理解的拒绝，三个调用只准备一次。两个独立目标分别用各自连接，共享父预算时仅一个派发 |
| 执行成功、零个新接口、可靠拦截和明确拒绝 | 核对操作 ID、协议、双层错误状态、派发组合、新旧文档、观测、路由、游标和单独的释放证明。完成只代表模拟控制操作结算，不能用来声称采集成功 |
| 断连、超时、回执矛盾、文本伪装、关闭只有 released、未决计数不为零 | 未核验，保留内存 pending，不重发。因执行取消或关闭中取消保留取消异常；原连接可用时尝试有界停止。测试无真实站点写入 |
| 工具装配 | 用模拟客户端向工作台声明三个私有工具，核对实际传给智能体构造函数的名单。桌面测试覆盖三种执行策略与伪造参数，转发次数为零 |

## 两轮检视与修复

1. 先复现普通连接池向下层转发准备、执行和桌面暴露关闭名称，补齐拒绝。执行取消后注入错误关闭回执，旧实验实现吞掉取消。分开收尾结果与取消传播，执行开始前登记、确认安全释放与授权后才移除未决。
2. 复查异步边界，补充准备有效期、槽别名、配对观测声明、关闭后回合变化、父级额度与智能体装配检查。桌面合跑暴露 A1b-2 夹具回调故障未触发就返回成功的问题。三个故障场景改为等待真实拒绝请求，独立末尾迟到用例及观察窗口不变。修订后重新核对声明、授权、线上的实际调用顺序、取消、结果消费、重复调用和故障退出。

## 验证

在仓库根目录激活 `.venv`，`PYTHONPATH` 指向仓库根目录。既有 Chromium 用例使用本机 Chrome 设置 `SWARM_TEST_BROWSER` 和 `WORKPAL_TEST_CHROMIUM`。`SWARM_TEST_PLAYWRIGHT` 指向虚拟环境的 driver/package，`SWARM_TEST_MODULES` 指向包含已安装 Playwright 与锁定 MCP 包的 node_modules。

```powershell
$t = 'tests/unit_tests/genesis_workbench'
python -B -m pytest -q --asyncio-mode=auto -p no:cacheprovider -o addopts='' --tb=short -o log_cli=false --show-capture=no tests/unit_tests/genesis_workbench/test_reload_stdio.py
python -B -m pytest -q --asyncio-mode=auto -p no:cacheprovider -o addopts='' --tb=short -o log_cli=false --show-capture=no $t/test_live_source_hydration_and_history_recipe.py `
  $t/test_observed_recipes.py `
  $t/test_workbench_multitab_phase1.py `
  $t/test_workbench_tab_opening.py `
  $t/test_workbench_analytics_and_report.py `
  $t/test_controlled_recovery_d3.py `
  $t/test_workbench_loop2_matrix.py `
  $t/test_workbench_execution_acceptance.py::test_runtime_http_with_real_chromium_and_mcp `
  $t/test_workbench_execution_acceptance.py::test_task_mcp_real_local_stdio
node --test tests/electron/browser_panels.test.cjs tests/electron/workbench_views.test.cjs tests/electron/workbench_nav/workbench_nav.test.cjs tests/electron/target_mcp_wrapper_policy.test.cjs tests/electron/workbench_reload_isolated.test.cjs
```

最终三组分别通过 53、157、111 项，共 321 项，无失败或跳过。第二组覆盖已有普通浏览器真实 Chromium + MCP 和本地 stdio 验收。第三组包含此前的独立 Electron 宿主实验。未将两者合并视为新协议端到端通过。

## 下一阶段

建议先进入 3b 的独立工作空间验证。当前操作状态只保留在每个测试回合的内存对象中。进程重启、未决定位、人工核实、删除保护和多进程竞争尚未实现。3c 在测试装配中必须从取得目标时就由一个会话拥有该槽，完成同连接受保护复读与释放。无法做到时继续拒绝，不能对同一生产槽外挂第二个客户端。尚未验证真实第三方网站、生产独占所有权、其他操作系统或跨版本放量。
