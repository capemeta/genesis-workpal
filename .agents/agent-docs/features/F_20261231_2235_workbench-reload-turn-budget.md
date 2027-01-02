---
id: F_20261231_2235_workbench-reload-turn-budget
type: F
title: 应用助理回合内受保护恢复的预算与结算（A2a、A2b）
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, tests/unit_tests/genesis_workbench]
files:
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/live_source_hydration.py
  - jiuwenswarm/genesis_workbench/reload_operations.py
  - jiuwenswarm/genesis_workbench/reload_turn.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - tests/unit_tests/genesis_workbench/reload_turn_capture.py
  - tests/unit_tests/genesis_workbench/reload_stdio_probe.py
  - tests/unit_tests/genesis_workbench/test_live_source_hydration_and_history_recipe.py
  - tests/unit_tests/genesis_workbench/test_observed_recipes.py
  - tests/unit_tests/genesis_workbench/test_reload_stdio.py
  - tests/unit_tests/genesis_workbench/test_reload_operations.py
  - tests/unit_tests/genesis_workbench/test_reload_scheduler.py
  - tests/unit_tests/genesis_workbench/test_reload_turn.py
designs: [D-20261231-1327-workbench-browser-reliability]
---

# 回合内受保护恢复的预算与结算

## 范围与基线

2026-12-31 用户确认 A2a 和 A2b 一起实施。以工作区 `006b88e89` 上已有的 A1b-3a 至 3c 为起点，依据[设计 §5.2 和 V04](../designs/active/D-20261231-1327-workbench-browser-reliability/design.md)与[当前只读契约](../specs/jiuwenswarm/genesis_workbench/S_01_read_only_execution.md)。不改 openJiuwen MCP、宿主协议、录制格式、人工编排节点或业务页启用策略。

## 实施决策

- [桥接层](../../../jiuwenswarm/genesis_workbench/runtime_bridge.py)在创建工作任务前建立一次带当前取消事件的恢复预算。内嵌运行器继续引用同一父预算，恢复进度和已用次数仍由原运行器限制。复用 Agent 不复用上一轮预算。重放在初始化前结束。
- [调度器](../../../jiuwenswarm/genesis_workbench/reload_turn.py)单独成模块，避免把持有权、计时和结算混在页面解析里。只有正式受理且有隔离服务的回合才构造私有上下文。无绑定时仅普通读取。测试用受信固定单页绑定，允许精确目标的一次 GET。历史配方的未知范围及分页、观察序列不升级为单页。所有入口的判断见[读取与重绑定](../../../jiuwenswarm/genesis_workbench/live_source_hydration.py)。
- 锁前取绝对截止，等待、查验、配对、准备、登记和采集共同消耗。最迟在硬截止前两秒结束业务等待。按剩余毫秒向下取整，准备和执行须超过 2400 ms，关闭不增加前次下发量。一次原子计费后立即记录精确标签。准备被拒也不退款，视图销毁后不能沿用旧数据。
- [受理服务](../../../jiuwenswarm/genesis_workbench/reload_operations.py)使用相同的注册校验和序列化规则试算请求与索引，登记再验一次。线程写入和有界释放在执行持有权内等到结束。无法确认派发或释放时停止整轮，不虚构待核实编号。正常及兜底取消沿用原取消类型，重放未决禁止重试。
- [隔离读取器](../../../tests/unit_tests/genesis_workbench/reload_stdio_probe.py)只操作已固定的连接。协议单测可模拟受理服务，正式回合不接受空服务绕过登记。新文档快照经同一连接暂存，锁内确认释放和结算，锁外重验权限及完成记录后由原发起者消费一次。回执没有可复用游标。

## 检视与修正

1. 首轮故障注入复现 3 个失败用例。观察或准备期间捕获并吞掉取消会使后续步骤继续。增加任务取消检查，仍在锁内释放已准备的视图。安全撤销 B 后，原先的全回合停止标志也误挡 C。改为仅保留 B 的占位和禁用状态，C 仍受父额度与独立授权限制。定向复验 60 项通过。
2. 再沿并发时序检查，关闭等待中不应把临时不确定性发布为最终失败。延后到唯一清理任务结束、放锁之前确定结论。新增关闭中到达的等待者测试。补充交付前撤权优先、准备过期、索引及请求容量复验。
3. 最终复审按正式受理、两次观察、一次性准备、派发、受保护复读、释放、结算、消费及断线恢复顺序核对。普通入口独立检查缺能力、路由失配、旧回调、暖数据与分页回退。

## 验证依据与限制

- 组合复验使用下列四组刷新测试及配方、重绑定、3b 恢复和 D3 控制恢复，共 233 项通过。之后增加了更大父预算下的 16 项上限和次标签二次观测漂移断言，针对性复验 64 项通过。两批与相邻回归有交集，数字不可直接相加。

```powershell
$t = 'tests/unit_tests/genesis_workbench'
python -B -m pytest -q --asyncio-mode=auto -p no:cacheprovider -o addopts='' --tb=short -o log_cli=false --show-capture=no $t/test_reload_scheduler.py $t/test_reload_stdio.py $t/test_reload_operations.py $t/test_reload_turn.py $t/test_live_source_hydration_and_history_recipe.py $t/test_observed_recipes.py $t/test_3b_reachability_loop_and_recovery.py $t/test_controlled_recovery_d3.py -s
python -B -m pytest -q --asyncio-mode=auto -p no:cacheprovider -o addopts='' $t/test_reload_scheduler.py $t/test_reload_operations.py $t/test_reload_stdio.py -k "scheduler or capacity or limits or ordinary_secondary or three_recovery_paths"
```

复现前按 [3c 执行记录](F_20261231_2141_workbench-reload-isolated-turn.md)准备本地桌面与浏览器依赖。测试数按运行时的文件版本记录。

- Windows 当前工作区，使用项目虚拟环境运行 `python -B -m pytest -q --asyncio-mode=auto -p no:cacheprovider -o addopts=''`。测试目录为 `tests/unit_tests/genesis_workbench`。观察配方、页面重绑定、开页、多标签、导航、DOM、自动化、历史恢复、恢复预算与正式 HTTP 验收共 450 项通过。
- 桌面执行 `node --test --test-concurrency=1` 的浏览器、视图、导航、包装器、隔离保护、分页和自动化 A1/A2 八组共 154 项通过。Web 执行 `npm run test:i18n-locales` 及 `workbenchUxHelpers`、`workbenchCollectionProvenance`、`workbenchHistoryAndMentions` 共 39 项通过。
- 正例使用本地合成站点、真实 stdio、桌面专用视图和 HTTP 回合，替换模型任务与私有绑定供给。未在第三方生产网站、其他操作系统或任意真实模型输出上验证。原生读写隔离依赖独立宿主，Python 等待超时不替代释放证明。线程写入收敛可能超过动作时限。
- 回退须先停止新绑定并排空现有操作，保留 A1b-3b 的未决核实和删除保护。调度器、三个调用点与测试读取器一起回退。后续 A3 单独处理页面观测完整性与数据来源判定。
