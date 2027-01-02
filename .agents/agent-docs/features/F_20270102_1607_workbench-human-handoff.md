---
id: F_20270102_1607_workbench-human-handoff
title: 应用助理登录接管与可复用交互组件
type: F
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/channels/desktop/electron, jiuwenswarm/channels/web/frontend/src/genesis]
files:
  - jiuwenswarm/genesis_workbench/authentication_handoff.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/browser_pool.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/channels/desktop/electron/workbench_handoff.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_views.cjs
  - jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchHandoffSlot.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/interaction/HandoffCard.tsx
  - tests/unit_tests/genesis_workbench/test_authentication_handoff.py
  - tests/electron/workbench_handoff.integration.cjs
designs: [D-20270102-1314-workbench-human-handoff]
---

# 应用助理登录接管与可复用交互组件

2027-01-02 按[设计](../designs/active/D-20270102-1314-workbench-human-handoff/design.md)实施。当前约束见[执行契约](../specs/jiuwenswarm/genesis_workbench/S_01_read_only_execution.md)。

桌面工作台在浏览器工具发现登录阻断时请求用户接管。宿主检查原租约、可见性与目标，暂停网络采集。用户提交核验后重新授权并核对页面，核验成功重新建立观察，先读快照。受控 React 卡片通过属性传入文案和回调。当前自动恢复要求已观察到带账号和组织标记的业务区，且已有身份指纹检查通过。凭据变化、跨源、缺失证据或未决效果可能要求新回合。

复审修复取消原因丢失、采集监听恢复、迟到响应和旧定位提前使用。测试使用本地站点、真实 Electron、stdio MCP、工作台 ASGI 路由和 React 渲染。模型使用固定工具序列，夹具转发事件与请求。Python 定向回归 207 项通过，旧定位用例改为直接调用浏览器路由后重跑五项 Electron 场景全部通过。前端移植与双语 9 项通过。Electron 与 Chromium 回归 125 项通过，末次快照保护修改后复跑策略用例 36 项通过。

Windows 和 Linux 打包脚本及 Linux 共用载荷清单包含宿主模块，三套模块加载测试通过。龙芯 ABI 1 和 ABI 2 使用共用载荷，按用户意见跳过整机测试。真实第三方身份证明与实际采购系统验收依赖站点条件。
