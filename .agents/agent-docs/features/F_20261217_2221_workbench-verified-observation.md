---
id: F_20261217_2221_workbench-verified-observation
type: F
title: WorkPal 应用助理 P0 与 P1 首批实施
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/genesis_automation, jiuwenswarm/channels/desktop/electron, jiuwenswarm/channels/web/frontend/src/genesis/workbench]
files:
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/runtime_execution.py
  - jiuwenswarm/genesis_workbench/history_store.py
  - jiuwenswarm/genesis_workbench/router.py
  - jiuwenswarm/genesis_workbench/datasets.py
  - jiuwenswarm/genesis_automation/mcp_executor.py
  - jiuwenswarm/genesis_automation/runner.py
  - jiuwenswarm/genesis_automation/run_state.py
  - jiuwenswarm/genesis_automation/compiler.py
  - jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_views.cjs
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchSkillRunnerView.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/useWorkbenchStore.ts
  - tests/electron/workbench_observation_integration.cjs
  - tests/electron/workbench_run_view_integration.cjs
  - tests/unit_tests/genesis_workbench/test_workbench_execution_acceptance.py
designs: []
design_note: 本批依据 docs/workpal 中的用户确认实施计划，当前无独立受管 D 文档。
---

# WorkPal 应用助理 P0 与 P1 首批实施

[实施与验收计划](../../../docs/workpal/应用助理/应用助理开发实施与验收计划_2026-12-17.md) · [执行契约](../specs/jiuwenswarm/genesis_workbench/S_01_read_only_execution.md) · [数据集契约](../specs/jiuwenswarm/genesis_workbench/S_02_session_datasets.md) · [技能与交付契约](../specs/jiuwenswarm/genesis_workbench/S_04_report_handoff_and_skills.md)

## 实际实施与取舍

- **P0 采集与交付。** 页内采集和浏览器网络采集携带截断信号。适配器校验列表结构和行数矛盾，按观察证据标记部分或未知范围。观察行数与页面总数相等仍需完整性证据。无法证实的全量请求保留数据集，当轮暂停交付并标记未完成。终态通知会替换模型的未核验摘要，保留结构化结果。
- **P0 回放与录制。** 所需脚本缺失、接口没有唯一匹配、捕获结果没有行列表、必需产物缺失及未支持的步骤均停止。录制达到既有上限时提示分段。直接技能需要协同模式，旧版分页执行暂时受限。同名字段须唯一并持有表单校验标识。点选示教更新定位后重新执行该步。
- **P1 浏览器闭环。** 复用 WorkPal 标签作用域和 MCP，核对实际导航目的、同源帧、预期 URL、表头与唯一业务标识。读取时页面变化则丢弃结果。单页结果标注观察范围。预期页面尚未核实时，回合保持未完成。
- **P1 服务端执行。** 复用受保护 Runner 的落盘、互斥、停止与结果核实。回合内按会话、标签、技能和参数复用运行记录。服务端回放指定精确标签、模式与来源，缺少可靠定位时暂停。

## 验证与放行范围

基线 `d118bcef3`，Windows 工作区，使用隔离的 Python 数据根。Python 通过 136 项，覆盖工作台和自动化模块。Electron 通过 35 项，包含截断、分页上限、录制限制和目标选择。前端辅助逻辑、历史引用与国际化通过 24 项。真实 Chrome 本地测试通过 1 项，读取合成订单页并拒绝跨标签、错误单号和登录重定向。服务端事件流回归用可控模型模拟肯定结论，验证服务端只发出带明确原因的未完成终态。

```powershell
python -B -m pytest -q --asyncio-mode=auto -o addopts='' -o log_cli=false -p no:cacheprovider tests/unit_tests/genesis_workbench tests/unit_tests/genesis_automation --tb=short
node --test tests/electron/target_mcp_wrapper_policy.test.cjs tests/electron/workbench_views.test.cjs
node --test tests/electron/workbench_observation_integration.cjs
```

真实浏览器测试通过 `SWARM_TEST_MODULES` 选择含 Playwright 的依赖目录，可用 `WORKPAL_TEST_CHROMIUM` 指定 Chrome。前端目录运行 `test:workbench-ux-helpers`、`test:workbench-history-mentions`、`test:i18n-locales`。这些回归覆盖本批改动，权限和效果以各自被测入口的结果为准。

## 会话、统一执行、恢复与历史核验

- `POST /runtime/sessions` 为当前主体、应用、真实标签引用、助理和执行模式建立单独实例。旧历史打开为预览。曾执行过的旧会话须另建实例。上传和快照写入检查实例标识，删除和保留策略留下已删除标记，迟到的请求无法恢复已删除实例。
- 直接执行与对话中的固定流程共用 `runtime_execution.py` 和同一个 Runner。直接执行先取流程内容摘要，再以会话实例、请求号和输入受理。回合也持久化请求号。重发直接请求可查询原运行，异参重发返回冲突。对话重发返回原回合标识及已受理提示。流程恢复固定原版本，每一步检查当前主体和应用权限。
- 侧栏轮询原运行快照。暂停或断线后可在同一桌面标签恢复已保存检查点，旧运行版本的恢复和旧执行轮次的停止请求被拒绝。无法核实的业务影响保持人工核对。新运行入口只支持可核验的导航、等待和当前页接口观察。范围不足的分页和业务写入保持限制。
- 历史从服务端终态日志读取执行事实。图表和模型文本保留历史用途标识。存在服务端摘要的文件在取件时复查当前权限与实际内容，被替换的文件拒绝下载。摘要只证明文件字节与交付时一致。

## 补齐验收与复审

按用户指定的 `review-fix-rereview` 检查 `d118bcef3` 到应用助理相关工作区差异。沿受理、权限、实际派发、检查点、恢复、历史证据和展示完成一轮审查、修复及复审。审查修复覆盖旧执行轮次取消、同源重定向、采集来源页面、组织目录过期、历史下载前文件被替换和权限撤销。

Windows 隔离验收执行 142 项 Python 测试、36 项 Electron 回归、24 项前端定向测试和 2 项浏览器测试。Python 包含从正式 HTTP 路由经 Playwright MCP 0.0.78 到真实 Chromium 的导航与取数链路。浏览器侧另测实际 React 运行面板在 HTTP 应答丢失后重载、查询原运行并恢复。业务对象使用本机合成页面。权限撤销、运行中断、新客户端取回、旧执行轮次停止与历史文件校验另有确定性用例。

```powershell
python -B -m pytest -q --asyncio-mode=auto -o addopts='' -o log_cli=false -p no:cacheprovider tests/unit_tests/genesis_workbench tests/unit_tests/genesis_automation --tb=short
node --test tests/electron/target_mcp_wrapper_policy.test.cjs tests/electron/workbench_views.test.cjs
node --test tests/electron/workbench_run_view_integration.cjs tests/electron/workbench_observation_integration.cjs
```

真实浏览器验收使用 `SWARM_TEST_MODULES` 和 `WORKPAL_TEST_CHROMIUM`。P0 与 P1 的本地范围已验证。关闭业务标签后新建标签的执行转移、真实客户授权系统、签发方权限时效以及打包安装版仍需实测。全量数据稳定快照和业务独立对账由后续阶段验证。
