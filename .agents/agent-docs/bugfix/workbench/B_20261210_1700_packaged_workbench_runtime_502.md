---
id: B_20261210_1700_packaged_workbench_runtime_502
title: 打包安装版工作台高级运行时 HTTP 502
type: B
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-10
modules:
  - jiuwenswarm/channels/desktop/electron
  - jiuwenswarm/channels/desktop
  - jiuwenswarm/server
files:
  - jiuwenswarm/channels/desktop/electron/main.cjs
  - jiuwenswarm/channels/desktop/desktop_app.py
  - jiuwenswarm/app.py
  - jiuwenswarm/dotenv_early.py
  - tests/electron/startup_shutdown.test.cjs
  - tests/unit_tests/test_desktop_port_resolve.py
designs: []
design_note: 工作台高级运行时既有环回 HTTP 代理契约不变，补齐打包启动链路注入的开关。
---

# 打包安装版工作台高级运行时 HTTP 502

## 现象与根因

打包安装版在 AI 助手里发送需要操控业务页面的指令，回复显示「工作台高级运行时请求失败（HTTP 502）」。开发机通过 `start-backend.bat` 启动后端时相同指令可正常执行。

前端 `streamWorkbenchRuntimeTurnApi` 请求 `/api/genesis/workbench/runtime/turn`，由本机 Web 入口代理到 AgentServer 的环回 HTTP 端口（`resolve_workbench_runtime_base()`，默认 `127.0.0.1:8766`）。该端口上的 **仅工作台** FastAPI 应用只有在 `start_http_if_enabled()` 判定 `http_server.enabled` 为真，或 `WORKBENCH_LOCAL_RUNTIME=1` 时才启动。上一轮修复只在 `start-backend.bat` 里导出了这个开关；打包 Electron 与 Python 桌面启动链路都未注入它，配置模板也没有 `http_server.enabled`。于是 Web 代理目标端口确定存在，但 AgentServer 从未监听，`_proxy_http` 连接失败并回 502（并非上游 FastAPI 返回的业务错误）。

## 修复

把 `WORKBENCH_LOCAL_RUNTIME=1` 作为会话注入变量下沉到实际拉起 AgentServer 的子进程环境，与开发脚本对齐：

- Electron `main.cjs` 的 `spawnService` 仅对 `agent`（及兼容的 `app`）服务注入。
- Python 桌面启动器 `desktop_app.py::_build_child_env` 对 `agent`（及 `app`）注入。
- `app.py` 的 `agent_env` 主动注入，app 模式不再依赖父 shell 预先导出。

`dotenv_early.py` 的 `DESKTOP_PRESERVED_ENV_KEYS` 增加该键，避免子进程的 `load_dotenv(override=True)` 被用户本地 `.env` 覆盖成关闭值。其他服务不注入，通用 Agent HTTP 路由仍保持默认关闭；`http_server.enabled=true` 的既有行为不变，完整 HTTP 应用本来就注册了工作台路由。

## 回归证据

- `tests/unit_tests/test_desktop_port_resolve.py`：桌面子进程仅向 agent 注入开关；桌面 dotenv 加载保留该开关。
- `tests/electron/startup_shutdown.test.cjs`：Electron 打包子进程仅向 agent 注入该开关。
- `tests/unit_tests/genesis_workbench/test_workbench_runtime_proxy.py`、`tests/unit_tests/server/test_http_server.py`、`tests/unit_tests/test_desktop_electron_contract.py` 相关用例共 104 项通过；新增 Electron 用例通过。该文件另有 16 项启动退出时序用例在本机基线亦失败，与本次改动无关。
- 打包安装版的真实端到端复测仍需在更新后的安装包上执行；当前仅验证注入链与单测，未用真实打包进程确认端口 8766 已监听。

## 遗留

环回 HTTP 端口仍为固定默认值，多开桌面实例时后启动者可能连到先前实例的工作台监听器；属于既有约束，未纳入本次修复。
