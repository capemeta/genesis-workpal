---
id: F_20270101_1036_workbench-collection-recovery
type: F
title: 应用助理采集任务归属与普通 GET 重采（A4a、A4b）
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, tests/unit_tests/genesis_workbench]
files:
  - jiuwenswarm/genesis_workbench/collection_state.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/datasets.py
  - jiuwenswarm/genesis_workbench/task_execution.py
  - jiuwenswarm/genesis_workbench/multi_source.py
  - jiuwenswarm/genesis_workbench/verification.py
  - jiuwenswarm/genesis_workbench/task_planning.py
  - tests/unit_tests/genesis_workbench/test_collection_state.py
  - tests/unit_tests/genesis_workbench/test_workbench_observation.py
  - tests/unit_tests/genesis_workbench/test_workbench_multitab_phase1.py
  - tests/unit_tests/genesis_workbench/test_workbench_tab_opening.py
  - tests/unit_tests/genesis_workbench/test_workbench_execution_acceptance.py
  - tests/unit_tests/genesis_workbench/test_page_observation.py
  - tests/unit_tests/genesis_workbench/test_workbench_crosstab_phase2.py
  - tests/unit_tests/genesis_workbench/test_workbench_analysis.py
  - tests/unit_tests/genesis_workbench/test_workbench_delegation_phase3.py
designs: [D-20261231-1327-workbench-browser-reliability]
---

# 采集任务归属与普通 GET 重采

延续 [A3 来源绑定](F_20270101_0718_workbench-source-binding.md)，实施[设计 §5.4](../designs/active/D-20261231-1327-workbench-browser-reliability/design.md) 的 A4a、A4b。现行行为见 [S_01](../specs/jiuwenswarm/genesis_workbench/S_01_read_only_execution.md) 与 [S_02](../specs/jiuwenswarm/genesis_workbench/S_02_session_datasets.md)。

## 实施与取舍

- 原先同一应用和标签存在一项干净采集时，另一项中断可能被清掉。回合内用宿主创建的 `ReadTask` 对象标识计划位置，直接调用独立分配，只有显式前驱允许回到原任务。`Attempt` 在进入异步读取前取得占用。失败、取消、计数和落盘结果均在原回合结算，发卡晚于结算，分页排队遇到已暂停任务时沿用原断点。
- 保留原工具参数和权限检查。正式计划把位置绑定到本次私有工具闭包，模型和流程定义无法指定尝试对象。多源计划按解析后的步骤登记，委派和复用也要核对归属。多源采集抛错提前退出时不附带通用重试，不在原计划中重放其它步骤。
- 旧数据集先验元数据再加载记录。按业务键比较全部旧行和经相同脱敏的新行，独立检查本次复读与历史比对。普通批次允许物理分文件，流式数据不能作为重采前驱。保存与交付分开检查。撤权、预算、断连和来源变化不能借同标签的新读取绕过。
- 只在内部可确认同一次重采的纯中断时避免第二次登记。正式计划使用绑定位置，直接工具观察者只接受相同的宿主返回对象且只能消费一次。若框架复制或重新编码了出错回执，保留独立工具失败，避免按名称、参数或文本误清。无数据集失败不新增自动重试。
- 原始数据和历史证据保留。交付按有效来源生成浅层视图，共用 `checked_datasets` 回写。对计算、图表和文件检查依赖，失效输入不自动换成新数据。后继只解除对应的采集中断，不改变原快照、写入和授权要求。

## 复核与修正

1. 将旧的同页成功清错正例拆成独立失败与正常观察两条路径。修复工具省略可选行数时传入空值、导出文件范围提示误阻断对比、历史合并表缺父项的问题。保留原计数校验入口。
2. 核对多源、暂停及交付的失败顺序，修正排队重复采集遮蔽断点、页面校验错误被泛化、交付视图变量覆盖 MCP 复验所需配置的问题。增加 HTTP 成功、来源漂移、无关失败、再次中断和重复请求回归。
3. 复核同一尝试的冲突回执、同一前驱的多次中断和写盘复验。保留较低预算、按保存后证据核对关键字段，拒绝悬空、环路、同 ID 冲突和来源类型不明的依赖。新增真实 stdio 原范围不符时站点零请求的验证。

## 验证口径

Windows、Python 3.12、本地 Chromium 和项目 WorkPal 包装器。基线为 `006b88e89` 加开始时已有的 A1–A3 等工作区改动。只核对本批受影响路径，工作区其它修改未纳入本次实施。测试使用独立临时会话和本地模拟站点。

在仓库虚拟环境中按测试文件分组运行，使用 `python -B -m pytest -q --asyncio-mode=auto -p no:cacheprovider -o addopts='' --tb=short -o log_cli=false --show-capture=no -p no:html --disable-warnings`，追加各组文件、`-v` 和独立 `--basetemp`。真实浏览器用本机 Playwright、Chromium 与 Node，旧宿主对照组启用 `WORKPAL_TEST_A3_BASE=1`。

- [真实 stdio](../../../tests/unit_tests/genesis_workbench/test_page_observation.py) 通过本地站点记录请求。原范围重采新增四次 GET，页序为 1、2、1、2。范围摘要不匹配时新增请求为零。POST 仅有页面主动发出的两次。
- [HTTP 回合](../../../tests/unit_tests/genesis_workbench/test_workbench_execution_acceptance.py) 通过可控读取注入恢复、独立成功、旧行变化、无关工具失败、交付前漂移和再次中断，验证交付与重复请求。与真实 stdio 分层验证。
- [并发与旧行](../../../tests/unit_tests/genesis_workbench/test_workbench_observation.py) 和[任务归属](../../../tests/unit_tests/genesis_workbench/test_collection_state.py) 用异步屏障和合成证据覆盖竞争、取消、回合关闭、旧数据复核与依赖拒绝。

最终版本在 `tests/unit_tests/genesis_workbench/` 下的 76 个测试文件分为四组，核对文件无遗漏和重复。定向回归 264 项、执行验收 210 项、刷新回合与 stdio 77 项、其余回归含旧宿主对照 807 项，共 1,358 项通过，无跳过。未计入修复前的中间运行。最终从原始任务、实际读取、保存和事件到交付复验再查一轮，未发现本批仍需修复的阻断问题。

## 后续边界

回合内占用不提供跨实例唯一执行保证。历史数据没有自定义额度时依照当前明确请求重新准入。A4c 另行验证 DOM 续采协议与实际连接能力，A4d 再做整批联合验收。按新输出独立重算和恢复卡片归 A5。未改 openJiuwen MCP、站点权限、自动刷新或录制格式，未连接真实第三方生产站点。
