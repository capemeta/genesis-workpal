---
id: B_20261229_1512_private_service_isolation
title: WorkPal 私有发行的服务路由、市场与更新隔离
type: B
author: caoshouling
author_email: 1046757614@qq.com
modules:
  - jiuwenswarm/genesis_env
  - jiuwenswarm/genesis_auth
  - jiuwenswarm/genesis_updates
  - jiuwenswarm/channels/desktop
  - jiuwenswarm/channels/web
  - jiuwenswarm/server/runtime/marketplace
  - jiuwenswarm/server/runtime/skill
  - jiuwenswarm/extensions
  - scripts
  - packaging/linux
files:
  - jiuwenswarm/genesis_env/schema.py
  - jiuwenswarm/genesis_env/loader.py
  - jiuwenswarm/genesis_env/bridge.py
  - jiuwenswarm/genesis_env/doctor.py
  - jiuwenswarm/genesis_auth/config.py
  - jiuwenswarm/genesis_auth/oidc.py
  - jiuwenswarm/genesis_platform_hub.py
  - jiuwenswarm/genesis_updates/transport.py
  - jiuwenswarm/genesis_updates/direct_update.py
  - jiuwenswarm/genesis_updates/verification.py
  - jiuwenswarm/genesis_updates/tuf_verifier.py
  - jiuwenswarm/genesis_updates/helper_cli.py
  - jiuwenswarm/app.py
  - jiuwenswarm/dotenv_early.py
  - jiuwenswarm/channels/desktop/gateway_entry.py
  - jiuwenswarm/channels/desktop/desktop_app.py
  - jiuwenswarm/channels/desktop/electron/genesis_env.cjs
  - jiuwenswarm/channels/desktop/electron/main.cjs
  - jiuwenswarm/channels/web/hub_oauth.py
  - jiuwenswarm/channels/web/frontend/vite.config.ts
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/server/runtime/skill/skill_manager.py
  - jiuwenswarm/server/runtime/marketplace/hub_client.py
  - jiuwenswarm/server/runtime/marketplace/hub_package_downloader.py
  - jiuwenswarm/extensions/swarm_skill_hub/extension.py
  - jiuwenswarm/extensions/swarm_connector_hub/extension.py
  - jiuwenswarm/common/rea_setup.py
  - jiuwenswarm/agents/harness/common/tools/command_tools.py
  - jiuwenswarm/package-lock.json
  - pyproject.toml
  - scripts/bundle_genesis_env.py
  - scripts/build-electron-exe.sh
  - scripts/build-electron-exe.ps1
  - scripts/build.sh
  - scripts/harmony_entry.py
  - scripts/jiuwenswarm.spec
  - packaging/linux/common/build-payload.sh
  - tests/unit_tests/genesis_env/test_genesis_env.py
  - tests/unit_tests/genesis_env/test_private_deployment.py
  - tests/unit_tests/genesis_updates/test_phase1_phase2_updates.py
  - tests/unit_tests/test_desktop_electron_contract.py
  - tests/electron/genesis_env.test.cjs
designs: []
design_note: 沿用 docs/workpal/WorkPal统一环境配置契约与私有化部署架构设计方案_2026-12-29.md，按本次私有化代码复核修补，无独立 D。
---

# WorkPal 私有发行的服务路由、市场与更新隔离

## 现象与影响

本地 2b9979bc1 及未提交开发内容中，Electron 依赖的环境模块未列入三端复制校验，错误配置可能继续使用标准默认值。子进程把显式运维输入也当作派生值，Gateway 再载入 .env 可恢复旧配置。市场的目录与下载、远程导入、第三方 RPC 各走不同策略。默认 urllib 跟随更新重定向。

## 修复决策

- 三端统一打包环境和相对路径公共 CA，保留配置存在标记。诊断允许展示错误，业务入口拒绝错误配置。启动和登录按配置获取同源拓扑，缓存变化触发重读。
- 兼容变量逐键判断来源，保留运维输入。Gateway 加载前注册进程级保留键，CLI、桌面和应用入口统一。禁止直接改写第三方安装目录。
- 私有模式始终停用原远程配置和更新，市场与资源按启元部署解析。保留原接口异常类型，拒绝任意市场覆盖和旧对象存储。单独控制第三方技能源，保留通用搜索与网页访问。
- 更新仅访问当前环境信任前缀，禁止自动重定向。普通包使用当前环境，受管签名地址冲突时禁用更新。移除构建和可选 Python 下载的华为云镜像。
- 扩展桌面契约回归发现原有 Python 剪贴板桥缺失，补齐 Electron 同等长度限制和失败返回，模拟后端测试未触碰真实剪贴板。

## 回归证据与边界

Windows 本地 Python 3.12，使用虚拟环境 pytest，禁用默认覆盖率输出并保留 --asyncio-mode=auto。初测发现旧技能异常类型不兼容、旧断言期望 HTTP 开关缺失、桌面剪贴板契约漂移，分别处理后重验。Python 环境、登录、更新、治理、市场、Gateway、桌面及工具相关用例 794 项通过，3 项因操作系统跳过。Electron 环境及更新 47 项通过，前端国际化、发布和认证共 59 项通过。Node 调用真实 Python 子进程核对显式输入，本机 HTTP 服务返回 302，GET、POST 与 TUF 均未到达重定向目的地。另以回环 HTTP 模拟平台，实际调用 bootstrap、HubClient.list_plugins、get_artifact 和 HubPackageDownloader.download_bytes，确认从旧默认市场切换到 /corp-hub，ZIP 摘要与内容校验成功，模拟令牌仅出现在目录和制品信息请求。打包脚本以复制校验契约与暂存目录验证，示例配置自检通过，原远程配置域名负例失败。

## 防错与交付

交付按 [私有化部署与剩余外联清单](../../../../../docs/workpal/私有化部署与剩余外联清单_2026-12-29.md) 执行。未验证真实客户环境、签名安装升级、三平台制品及全链路网络日志。相邻 Platform 仓库只读核对，定时调度与手动上游同步分别管控。后续合入上游更新时需复跑 CLI、父子进程、历史配置、重定向与市场资源回归。
