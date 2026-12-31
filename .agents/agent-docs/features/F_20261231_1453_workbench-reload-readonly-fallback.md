---
id: F_20261231_1453_workbench-reload-readonly-fallback
type: F
title: 应用助理缺少刷新资格时的只读降级（A1b-1）
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/channels/desktop/electron, jiuwenswarm/channels/web/frontend/src/i18n]
files:
  - jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/live_source_hydration.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/genesis_workbench/task_planning.py
  - jiuwenswarm/genesis_workbench/task_execution.py
  - jiuwenswarm/genesis_workbench/recipe_freshness.py
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - tests/electron/target_mcp_wrapper_policy.test.cjs
  - tests/unit_tests/genesis_workbench/test_live_source_hydration_and_history_recipe.py
  - tests/unit_tests/genesis_workbench/test_observed_recipes.py
  - tests/unit_tests/genesis_workbench/test_workbench_tab_opening.py
designs: [D-20261231-1327-workbench-browser-reliability]
---

# 应用助理缺少刷新资格时的只读降级（A1b-1）

## 范围与决定

基于 `d63859980` 加工作区 [A1a](F_20261231_1419_workbench-reload-receipts.md) 和[宿主实验](F_20261231_1430_workbench-reload-host-probe.md)，落实[设计 §5.1.6 第一步](../designs/active/D-20261231-1327-workbench-browser-reliability/design.md)。当前生产视图无法证明页面可安全丢弃重建。应用助理遇到缺少列表数据的页面时，优先读取目标上仍有效且有权限的数据。无可靠来源时，用户需要自行检查、保存编辑并决定是否手动刷新，然后重新发起读取。详见[只读执行契约](../specs/jiuwenswarm/genesis_workbench/S_01_read_only_execution.md)。

## 实施与取舍

- 桌面包装器过滤 `workbench_prepare_reload` 和 `workbench_reload_current_page` 的声明。直接调用也在本地以 `READ_ONLY_POLICY_BLOCKED`、`dispatch=not_dispatched`、`unsafe_effect=false` 拒绝，不转发。A1a 底层函数保留用于隔离回归。
- 已存配方、导航后恢复和页面接口重绑定共用 `safe_reload_current_page`。普通浏览器读取通道没有刷新资格。新增可选的 `protected_reload` 仅供隔离测试注入，生产未绑定。调用替身前在浏览器锁内复核运行权限、执行模式、操作身份和待核实状态。未派发不生成待核实操作，已调用后的取消和未知效果沿用 A1a 保护。
- 目标页与引用页分离。保留目标现有的可用 DOM 和宿主接口，清理失效的来源映射。次标签来源缺失时不回退到主标签。试运行保留 `page_tap` 标记，分页和已观测分页序列均拒绝仅由页面自报的接口，权限错误优先。
- 直接运行和 AI 调用配方共用 `_recipe_needs_navigation`。只有实时获准地址明确发生 `page_path_mismatch` 时才可按原权限导航。缺少数据、画像失败或旧客户端快照都不能授权补点菜单。
- 需人工刷新时返回 `turn.incomplete` 和 `workbenchPlan.manualRefreshRequired`，通过 `discard_summary=true` 清除不可信摘要。前端沿用现有消息处理，新增中英文提示。AI 调用配方保留 `RECIPE_API_NOT_READY`。显式导航、权限不足和在途结果未核实仍走各自路径。

## 两轮审查与修正

1. 复核工具发布和派发、恢复、试运行与执行。修改前的定向用例暴露了普通读取通道仍可触发刷新和桌面仍发布工具的问题。修正两侧入口，并覆盖次标签权限与来源、旧画像、锁前取消和失效引用。
2. 复查等价导航时发现 AI 调用配方在接口未就绪时也会尝试点击菜单。统一直接运行和 AI 调用的导航条件。新增 HTTP 回归用例，令客户端快照指向首页，浏览器画像指向订单页且接口为空。经 ASGI 调用真实回合入口，智能体和浏览器使用替身，断言只访问画像和接口列表。修复后复核桌面、后端、前端提示与测试变更，未发现本阶段待修正的行为问题。

## 验证

Windows 本地激活仓库 `.venv`，`PYTHONPATH` 指向仓库根目录。`SWARM_TEST_MODULES` 指向已安装 Playwright 和 `@playwright/mcp@0.0.78` 的 node_modules，`SWARM_TEST_PLAYWRIGHT` 指向虚拟环境的 Playwright driver/package，`SWARM_TEST_BROWSER` 和 `WORKPAL_TEST_CHROMIUM` 指向本机 Chrome。

```powershell
$t = 'tests/unit_tests/genesis_workbench'
python -B -m pytest -q --asyncio-mode=auto -p no:cacheprovider -o addopts='' --tb=short -o log_cli=false --show-capture=no $t/test_live_source_hydration_and_history_recipe.py `
  $t/test_observed_recipes.py `
  $t/test_workbench_multitab_phase1.py `
  $t/test_workbench_navigation_engine.py `
  $t/test_workbench_tab_opening.py `
  $t/test_workbench_staged_planning.py `
  $t/test_1b_wait_and_recipe_freshness.py `
  $t/test_4a_query_generation_and_recipe_v2.py `
  $t/test_callable_flows.py `
  $t/test_workbench_execution_acceptance.py
python -B -m pytest -q --asyncio-mode=auto -p no:cacheprovider -o addopts='' --tb=short -o log_cli=false --show-capture=no $t/test_observed_recipes.py::test_callable_recipe_on_target_cannot_reclick_menu_for_cold_api
node --test tests/electron/workbench_views.test.cjs tests/electron/workbench_nav/workbench_nav.test.cjs tests/electron/target_mcp_wrapper_policy.test.cjs
Set-Location jiuwenswarm/channels/web/frontend
npm run test:i18n-locales
npm run test:workbench-ux-helpers
npm run test:workbench-history-mentions
```

- Python 十个文件合跑 421 项通过。合跑收集后新增的 AI 配方 HTTP 用例单跑 1 项通过。后续重跑十个文件已包含该用例。
- Electron 三组共 102 项通过，无跳过，含本机 Chromium 验证。前端三组依次通过 8、23、4 项。另在无头 Chromium 加载实际 i18n 入口，切换 zh 和 en 后确认手动刷新提示均正确解析。未做完整 UI 点击验收。
- 用本地夹具和替身验证，不涉及真实第三方业务站点或真实账号。已有桌面进程可能保留旧工具，部署应同时更新并重启后端和桌面端。未验证长期混用不同版本。

## 后续

下一步按 §5.1.6 第二步，仅在合成应用上验证专用分区、主进程保护、单次派发和销毁。正式资格协议、跨中断恢复及生产自动刷新尚未启用。该限制针对助理的自动恢复，不改变网站自身刷新行为，也不赋予录制或人工编排流程刷新资格。
