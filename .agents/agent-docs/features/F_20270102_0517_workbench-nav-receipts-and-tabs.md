---
id: F_20270102_0517_workbench-nav-receipts-and-tabs
title: 应用助理导航单次回执、落地核验与临时标签授权
type: F
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/channels/desktop/electron, jiuwenswarm/channels/web/frontend/src/genesis/workbench, tests/unit_tests/genesis_workbench, tests/electron/workbench_nav, jiuwenswarm/channels/web/frontend/tests]
files:
  - jiuwenswarm/channels/desktop/electron/workbench_nav/scan.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_nav/act.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_nav/verify.cjs
  - jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs
  - jiuwenswarm/genesis_workbench/navigation/engine.py
  - jiuwenswarm/genesis_workbench/navigation/adapter.py
  - jiuwenswarm/genesis_workbench/navigation/primitives.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/tab_opening.py
  - jiuwenswarm/genesis_workbench/datasets.py
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchApi.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/useWorkbenchStore.ts
  - jiuwenswarm/channels/web/frontend/tests/workbenchBudgetResume.test.mjs
  - tests/electron/workbench_nav/workbench_nav.test.cjs
  - tests/electron/workbench_nav/isolated_host.cjs
  - tests/electron/workbench_nav/continuity_probe.cjs
  - tests/unit_tests/genesis_workbench/test_workbench_tab_opening.py
  - jiuwenswarm/channels/desktop/electron/workbench_nav/index.cjs
  - tests/unit_tests/genesis_workbench/test_workbench_staged_planning.py
  - tests/unit_tests/genesis_workbench/test_workbench_multitab_phase1.py
  - tests/unit_tests/genesis_workbench/test_workbench_loop2_matrix.py
  - tests/unit_tests/genesis_workbench/test_observed_recipes.py
  - tests/unit_tests/genesis_workbench/test_workbench_crosstab_phase2.py
  - tests/unit_tests/genesis_workbench/test_workbench_navigation_engine.py
  - tests/unit_tests/genesis_workbench/test_live_source_hydration_and_history_recipe.py
designs: [D-20261231-1327-workbench-browser-reliability]
---

# B3、B4、B6 导航与标签授权

依据可靠性设计 §5.6、§5.7 和 V13～V15，沿用 [B2 派发保护](./F_20270101_2240_workbench-navigation-target.md) 与 [B1、B5 目标识别](./F_20270101_2258_workbench-navigation-attempts.md)。现行契约见 [S05](../specs/jiuwenswarm/genesis_workbench/S_05_write_effect_recovery.md)。

## 运行约束

- 工具扫描声明 `stats.nav_binding_version=1`。旧端在动作前停止。引擎在派发前确定 `expected`，宿主检查候选标签和链接，保留独立副本。动作与核验使用同一预期。每页最多一个宿主随机回执，运行时核对连接、目标、页面和前后 frame 上下文。十秒内消费一次。核验中仍监听导航、关闭和断连。转入新工具、换页、取消或失效时释放记录。
- 目标核验按来源、显式目标、主页面导航和唯一变化区域确定范围。检查 frame 容器及祖先可见性、前后文档、激活状态和内容变化。登录、错误页、越界、写请求、其他已知路径和多区域歧义优先阻断。地址已匹配但没有变化时，需要原目标明确激活。无地址菜单依赖激活和内容变化，标题只作辅助。无效果允许只读核验，已派发失败禁止补发。不能证明效果时保留待核验记录。
- 前端按活动、引用、最近使用、稳定顺序选取最多八项。完整标志显式区分空列表与遗漏。服务端过滤、截断或旧端缺省均按不完整处理。只允许本轮上报、来源匹配、授权仍有效的临时页。遗漏的元数据仅保留在会话容量内。容量淘汰同步撤销读权限、缓存和连接。来源变更、撤权和明确关闭移除对应记录。
- 源数据与派生结果沿原始输入链复核每个临时标签和来源。缺少原始绑定时停止跨轮复用。前端上报仍沿用宿主实际目标和用户授权校验，无法自行授予访问权。

## 审查修复

- [阻塞｜相关既有｜已复现] 跨区域误判。位置为 `verify.cjs::verify`。旧版在所有 frame 搜索相同路径，缓存页可能掩盖错误落地。改为 `gradeRegion` 只接受本次目标区域，隐藏缓存、错误命名 frame 和登录跳转均拒绝。
- [重要｜相关既有｜已证明] 旧端和重复回执。位置为 `primitives.py::act`、`scan.cjs::consumeReceipt`、`target_mcp_wrapper.cjs`。派发前缺能力声明时停止，消费期间保留失效监听，重复、跨页、错连接、改写预期和同址重载均不能复用回执。
- [重要｜相关既有｜已证明] 旧核验入口。位置为 `verify.cjs::verify`。底层调用曾能绕过回执执行全页面匹配。移除旧分支，纯页面状态测试直接读取观察结果，导航测试全部使用原动作回执。
- [重要｜相关既有｜已复现] Electron 隐藏窗口连续输入。位置为 `act.cjs::trialInput`。第二个目标静止时额外渲染帧等待曾超时，原生稳定性检查也曾超过两秒。对主文档静止试探保留原生稳定性和派发前重验，实际滚动或子 frame 仍等待渲染帧。原生单次等待上限调整为 3.5 秒，保持现有总预算，超时禁止重发。
- [重要｜相关既有｜已证明] 八项截断误删和同源权限混用。位置为 `useWorkbenchStore.ts::sandboxTabSnapshot`、`tab_opening.py::reconcile_sandbox_tabs`、`runtime_bridge.py::_authorize_dataset_sources` 与 `datasets.py::dataset_browser_sources`。不完整上报仅停用遗漏页，已打开同源页不能替代原始来源。补充同源异页派生数据、完整空列表、重复上报及来源变化回归。

## 验证边界

- 本地 Windows Electron 使用真实隔离 WebContentsView、独占租约、CDP、工作台 MCP stdio 及 Python 导航入口。普通链接、展开后同页跳转、连续两次原生输入均验证连接、Page、主 frame、目标、预期和动作 ID 连续。文档替换后只访问一次正确页面，错误页零访问，释放租约。
- `python -B -m pytest` 扩展回归覆盖导航、工作台执行验收、跨标签、来源、计划、目录容错和配方等十一模块，459 项通过。移除底层无回执分支后重跑十个相关模块，236 项通过，包含三条隔离宿主链路。两次测试范围重叠。
- `node --test --test-concurrency=1` 执行导航、包装器策略和自动化 B2 三套用例，81 项通过。前端 `node --test tests/workbenchBudgetResume.test.mjs` 覆盖工作台预算、恢复、标签排序和上报，37 项通过。
- 当前证据来自受控页面。其他操作系统、长时间休眠和真实业务站点的渲染调度仍有差异。原生派发与最后一次 DOM 复核之间存在短暂窗口，效果无法证实则停止。
