---
id: F_20261231_1506_workbench-isolated-reload-host
type: F
title: 应用助理专用视图原生刷新与收尾实验（A1b-2）
author: caoshouling
author_email: 1046757614@qq.com
modules: [tests/electron]
files:
  - tests/electron/workbench_reload_isolated.guard.cjs
  - tests/electron/workbench_reload_isolated.fixture.cjs
  - tests/electron/workbench_reload_isolated.test.cjs
designs: [D-20261231-1327-workbench-browser-reliability]
---

# 应用助理专用视图原生刷新与收尾实验（A1b-2）

## 结论与边界

在 `d63859980` 加工作区 [A1b-1](F_20261231_1453_workbench-reload-readonly-fallback.md) 的基础上，落实[设计 §5.1.6 第二步](../designs/active/D-20261231-1327-workbench-browser-reliability/design.md)。本次新增的三个文件只在 `tests/electron`。生产桌面、MCP、Python 和[只读契约](../specs/jiuwenswarm/genesis_workbench/S_01_read_only_execution.md)均保持不变。普通页面继续无刷新降级，录制与人工流程不继承任何能力。

[前次实验](F_20261231_1430_workbench-reload-host-probe.md)表明重新注册监听器可替换已有策略。因此本阶段只在独立 Electron 进程运行可信合成页面。结论限于这个入口、该版本及下述 HTTP 请求。只证明宿主在这些约束下可以完成一次刷新并读取新列表，不能授权任意站点自动刷新。

## 实施与证据

1. [测试入口](../../../tests/electron/workbench_reload_isolated.test.cjs)使用临时 userData、独立 Electron 子进程及外层超时，退出后清理临时目录。[本地应用](../../../tests/electron/workbench_reload_isolated.fixture.cjs)每次绑定新的回环端口，独立记录服务端方法和路径，统计原生刷新入口调用，并核对分区不复用、首次访问无上一例的 Cookie 及最终无存活 WebContents。
2. [宿主夹具](../../../tests/electron/workbench_reload_isolated.guard.cjs)在创建视图前申请随机内存 Session，注册请求及终态处理器。限制实例上已占用的注册入口，普通二次注册触发失效。安装期间的故障注入只存在于测试程序。该办法不能约束任意同进程代码或其预先取得的函数引用，禁止直接搬到共享分区。
3. 合成页由本地服务固定生成，通过 CSP 收窄资源范围，沙箱视图不挂载到窗口。仅允许本次回环来源的精确 GET。首载只允许 `/list`，冷页就绪后由主进程同步消费资格。重载仅允许一次 `/list` 和新文档提交后的主框架 `/rows`。用同一请求 ID、视图、方法、地址与类型核对终态。拒绝项必须有对应的 `net::ERR_BLOCKED_BY_CLIENT` 才能结算为已拦截。
4. 每份视图仅容纳一个操作。同 ID 共享原 Promise，其他 ID 被拒绝。固定读取合成页的 `window.fixtureReady` 验证数据，不把页面自报用作网络授权。通过主框架提交、200、类型、非缓存、加载完成、列表终态和 400 毫秒末尾等待联合判定。主文档代次由 1 到 2，独立服务端确认实际请求序列。此处没有生产 CDP 游标或跨进程回执。
5. 观察截止后结束操作，关闭前等待取消事件，250 毫秒仍未结算时尝试关闭视图，收尾上限 750 毫秒。仅在视图已销毁且未决为零时解除过滤。未明状态不交付数据，故障分区不再复用，最终随子进程退出回收。取消在最终结算前始终有效。

## 两轮审查与修复

- 第一轮核对创建、派发、请求和销毁。早期正例已发第二个主文档请求却在提交前收到 destroyed，保留 WebContentsView 强引用并复核其与 WebContents 的对应后通过。303 用例中立即关闭会遗失取消终态，改为在响应头阶段拒绝并有界等待，复验无后续跳转、未决为零。
- 第二轮核对并发、取消和最后一次异步收尾。在 destroyed 回调发出取消，旧实现仍返回成功列表。取消监听延续到结算，补充截止时刻复验。同步抛错以派发未知处理。初始读取与网络完成允许任意先后，二者都到达才允许准备。最终通读三个文件，核对测试入口到服务端命中、回执消费、资源释放及故障后新分区，未发现本次实验范围内尚待修正的实质问题。

## 验证记录

Windows 本机 Electron 43.7.6、Chromium 150.0.7871.250。仓库根目录运行。合跑另将 `SWARM_TEST_PLAYWRIGHT` 指向虚拟环境的 Playwright driver/package、`SWARM_TEST_BROWSER` 与 `WORKPAL_TEST_CHROMIUM` 指向本机 Chrome，`SWARM_TEST_MODULES` 指向已有 Playwright 和锁定 MCP 包的 node_modules。

```powershell
node --test tests/electron/workbench_reload_isolated.test.cjs
node --test tests/electron/workbench_views.test.cjs tests/electron/workbench_nav/workbench_nav.test.cjs tests/electron/target_mcp_wrapper_policy.test.cjs tests/electron/workbench_reload_isolated.test.cjs
```

合跑 103 项通过，失败与跳过均为零。新增测试作为其中一项，另行单跑也通过。其内部共 20 种场景、21 次运行，最后重复成功场景确认故障不污染后继任务。以下均核对服务端实际命中序列。

| 场景 | 结果 |
|---|---|
| 正常、空列表、故障后再次正常 | 每个视图重载 1 次，服务端仅收到两个 GET /list 和一个 GET /rows，返回新列表或空列表 |
| 不透明 POST、未许可 GET、重复查询参数、末尾迟到 GET | 拒绝项均未到服务端，三个并发拒绝及一个独立迟到拒绝分别核验终态，停止交付 |
| 200 登录页、SPA 路由变化、303、附件响应 | 无列表交付，303 没有访问跳转地址，附件未进入下载流程 |
| 注册失败、预先取消、再次注册、准备后取消、准备后销毁 | 刷新调用零次。前两项没有创建页面 |
| 同步抛错、拒绝回调抛错、错误终态替换、取消终态丢失 | 使用故障注入。均无列表交付。普通网络错误不算可靠拦截。丢失终态时保持 1 条未决，视图销毁且过滤未解除 |
| 在途取消、关闭时取消、列表响应悬挂超时 | 已进入派发，结果未核验，取消及超时均不交付列表 |

## 交接

后续建议先细化 A1b-3 的跨层验收与恢复设计，衔接 §5.2 回合预算和 §5.3 同连接观测。需另证真实宿主租约、身份与授权变化、不可替换的监听注册权、受信只读策略、未决持久化与重启恢复。尚未验证生产装配、其他平台、任意后台通信、真实账号或第三方应用。专用视图直接销毁，未验证长期复用。现有证据不足以启用生产自动刷新。
