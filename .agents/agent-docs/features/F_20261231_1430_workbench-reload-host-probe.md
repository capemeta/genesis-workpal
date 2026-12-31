---
id: F_20261231_1430_workbench-reload-host-probe
type: F
title: 应用助理 A1b 宿主刷新保护能力验证
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/channels/desktop/electron]
files:
  - tests/electron/workbench_reload_host.probe.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_views.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_nav/safety.cjs
  - jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs
designs: [D-20261231-1327-workbench-browser-reliability]
---

# 应用助理 A1b 宿主刷新保护能力验证

## 范围

在 `d63859980` 与工作区 [A1a 变更](F_20261231_1419_workbench-reload-receipts.md) 上验证[方案 §5.1](../designs/active/D-20261231-1327-workbench-browser-reliability/design.md) 的前提。只新增隔离实验，未接入桌面运行路径。下述结果不能作为允许真实站点自动刷新的依据。

## 可重复的入口

Windows 本地使用项目锁定的 Electron 43.7.6，内置 Chromium 150.0.7871.250。从仓库根目录运行[探针](../../../tests/electron/workbench_reload_host.probe.cjs)，使用项目桌面依赖，无需运行中的工作台、企业账号或外部服务。

```powershell
$env:ELECTRON_RUN_AS_NODE=$null
node -e "const r=require('node:child_process').spawnSync(require('./jiuwenswarm/channels/desktop/electron/node_modules/electron'),[require('node:path').resolve('tests/electron/workbench_reload_host.probe.cjs')],{windowsHide:true,stdio:'inherit',timeout:40000});process.exit(r.status ?? 1)"
```

每次使用新临时 userData、回环 HTTP 服务、实际 `createWorkbenchViews` 和源站固定的沙箱标签。窗口隐藏，只操作合成输入。真实 CDP 实验将 Electron debugger 的命令和事件适配到现有 `installWriteGuard`，没有启动生产 MCP 进程。会话级拦截为探针内的独立实验，先卸载 CDP，再切换策略。服务端独立记录请求。故障注入使用替身，不代表故障时请求一定已送达。

## 结果与解释

| 场景 | 观察结果 | 对决策的约束 |
|---|---|---|
| 租约、输入与路由 | 真实 MCP 租约拒绝第二个独占申请。脚本写入草稿时输入事件为 0。pushState 和 replaceState 能返回相同地址且没有新增主文档请求。草稿在这两次变化后仍在，刷新后消失 | 互斥、无输入、相同 URL 均不足以证明可丢弃。需要从创建起的所有权和页面用途约束 |
| 主文档 | 同一路径既有 GET 也有 POST。POST /redirect 经 303 到 GET /list 时两跳共享请求 ID，最终地址与直接 GET 一致。主文档事件能关联到实际 webContentsId | 必须保留每一跳及提交事实。按 ID 覆盖或只查最后方法会丢失前序 POST |
| 当前导航守卫 | 服务端未收到 POST /delete，收到 POST /opaque 与 GET /mark，后两者返回 200 | 词法规则适合已知风险筛查，不能给刷新签发只读证明 |
| 会话级限制 | 限定两个 GET 后，服务端只收到 GET /list 和 GET /read。另三次请求分别为不透明 POST、未列入清单的 GET 和 PATCH，三个请求 ID 均对应 `net::ERR_BLOCKED_BY_CLIENT` | 证明该版本对这些 HTTP 请求有派发前控制能力。未证明任意传输、任意分区或新协议可控 |
| 再注册监听器 | 另一个 onBeforeRequest 注册后，原监听器新增调用 0，后一个调用 1，服务端收到合成 POST /replacement | 禁止在共享会话按动作覆盖监听器。专用会话也需要唯一注册点，不能靠旧的安装标志证明当前仍有保护 |
| 连接与清理故障 | 创建 CDP 会话失败时 active 为 false。注入 failRequest、continueRequest、disable 和 detach 全部拒绝，stop 仍返回，blocked 长度为 1 | 计数只说明曾经决定拦截，不能断言命令成功或清理完成 |

最终探针退出 0。另用配置了本机 Chrome 和 Playwright 的 Node 测试运行器执行以下三组，101 项通过，0 跳过。覆盖现有菜单守卫、A1a、租约、标签生命周期和已有自动化互斥，未验证拟议 A1b 协议。

```text
node --test tests/electron/workbench_views.test.cjs tests/electron/workbench_nav/workbench_nav.test.cjs tests/electron/target_mcp_wrapper_policy.test.cjs
```

## 仍缺的证据

尚未以生产 Python → MCP → Electron 链路运行新协议。未证明共享登录态可安全迁入隔离视图，不复制凭据。未覆盖 Service Worker、跨进程子框架、下载、弹窗、长连接、会话清理时迟到请求、进程崩溃、真实权限撤销、其他操作系统与真实业务站点。清单的可信来源、不可被替换的监听器所有权和不支持通道的禁用证据不足时，产品端保持不派发。
