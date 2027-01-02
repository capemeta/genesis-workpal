---
id: F_20270101_1536_workbench-delivery-recomputation
type: F
title: 应用助理重采后的计算依赖与交付核验（A5a、A5b）
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, tests/unit_tests/genesis_workbench]
files:
  - jiuwenswarm/genesis_workbench/delivery_selection.py
  - jiuwenswarm/genesis_workbench/collection_state.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/task_execution.py
  - tests/unit_tests/genesis_workbench/test_collection_state.py
  - tests/unit_tests/genesis_workbench/test_workbench_execution_acceptance.py
designs: [D-20261231-1327-workbench-browser-reliability]
---

# 应用助理重采后的计算依赖与交付核验

## 范围与依据

2027-01-01 按[已确认设计 §5.5](../designs/active/D-20261231-1327-workbench-browser-reliability/design.md)实施 A5a 与 A5b。以 `006b88e89` 上已有的 A1–A4 工作区为基线，沿用 [GET 精确恢复](F_20270101_1036_workbench-collection-recovery.md)和 [DOM 续采](F_20270101_1108_workbench-dom-resume-acceptance.md)的权限、预算、原始证据及恢复资格。当前契约见 [S_02](../specs/jiuwenswarm/genesis_workbench/S_02_session_datasets.md)、[S_04](../specs/jiuwenswarm/genesis_workbench/S_04_report_handoff_and_skills.md) 与 [S_05](../specs/jiuwenswarm/genesis_workbench/S_05_write_effect_recovery.md)。

## 可达路径与实施决定

- 本回合硬中断后直接使用原始部分数据仍被拒绝。真实可达的另一种顺序是先在已授权的历史部分表上通过工具建立 SQL 和聚合，再显式指定原表重采。此前全图检查会因旧 SQL 引用前驱而同时拒绝新表的重算。本次先核实全图，再区分允许计算的输入和仍欠缺的目标。路径不齐、已发布项失效及未决冲突保守拒绝，不删原图。
- `dependency_order` 做非递归遍历。`select_delivery` 对受影响分支按父项顺序、完整 SQL 与表角色、聚合定义、单位及粒度分组。仅同一回合实际算出的合规新结果可抵扣旧目标。不涉及替代的兄弟分支保留 ID。计划来源按位置核实，只有声明的输入依赖可作为观察范围。SQL 是否正确实现业务意图仍需专门核对。
- 计算、报告、图表及终态共用选择规则。多章节文件核实总览、章节与内嵌图，失败按原请求区分。图表生成后重验，受检文件先校验再记账。已登记文件或已发图依赖失效时保留历史、停止完成，要求另起回合。观察限制不随重算提升，预填与确认不继承。
- 最终授权仍含已消费的旧表。只让选中证据进入验证器、回执、候选与后续摘要。验证器专用摘要表经当前回合与回执摘要复核后交给执行凭据。成功前不发布本轮新的后续数据摘要。仅在完成后向原采集器回填一份诊断副本。
- 延续原有数据格式与协议。未修改 openJiuwen MCP、页面控制与录制执行器。将来每个录制或人工编排步骤仍需解析本次输入并独立认证，不能复制上次运行的 ID、授权或确认。

## 检视与修正

- 第一轮从历史来源到交付推演，并用工具及 HTTP 复现。补充缺上游、部分重算、同格式不同请求、回合封口或换代、文件已发布、旧权限撤销与最后一次活来源漂移。将可归属的报告观察限制归给真实章节，避免全局错误遮蔽可交付的观察结果。修复章节检查调用字典键视图不存在的方法导致的 Word 报告异常。
- 第二轮检查输入身份、异步边界、凭据与后续消费。补充不允许用同定义不同 ID 的未变更兄弟项替换另一输入。核验终态回执与内部摘要的对应关系，计划执行也核对实际 ID。检视旧端、原有图表和文件事件、历史及取消路径。
- 第三轮复查预填建议的前后顺序。历史派生表仅校验自身 ID 时，间接父项可能已被替代。补登记历史父项，重采后只允许根据明确的有效输入新建需人工提交的建议。在当前回合复核输入身份，保持原目标页和跨应用许可检查。

## 行为验证

在 Windows 项目虚拟环境执行 `python -B -m pytest -o addopts="" --asyncio-mode=auto -p no:cacheprovider -p no:html -o log_cli=false --show-capture=no --disable-warnings -v --tb=short`。使用独立短临时目录及本机隔离的 Chromium、Node 和 Playwright，开启 `WORKPAL_TEST_A3_BASE=1`。未运行静态检查或格式化。

- [依赖与发布测试](../../../tests/unit_tests/genesis_workbench/test_collection_state.py)覆盖共享父项、长链、冲突、重复、错误摘要、旧图表、无归属问题、同件重试、图表异步换代与多源位置。
- [HTTP 及执行验收](../../../tests/unit_tests/genesis_workbench/test_workbench_execution_acceptance.py)使用本地模拟站点读数、真实工具、数据集、SQL、汇总、Excel 与 Word 文件、授权、SSE、回执和请求重放。核实前驱不进入新回执，原有 1 行变为 2 行，拒绝半途重算、改写 SQL、篡改附件、漂移、撤权与先前已发旧件。真实 Chromium/MCP 既有验收单列于同组，模拟读数不代表企业站点已实测。
- 首次覆盖默认参数时缺少异步开关，修正命令后重跑。长临时目录下多例报存储不可用，改用短路径整组复跑通过，未更改生产目录或放宽权限。
- 以测试节点 ID 去重核对 `tests/unit_tests/genesis_workbench` 的 77 个文件，共 1,440 项通过。三组分别为执行验收 219 项、采集与隔离宿主 330 项、其余 886 项。针对后续调整复跑采集相关 154 项、依赖及跨标签预填与委托 60 项，其中含 5 个新增预填场景。按受影响范围复验，重复通过的用例不重复计数。

## 边界

后续 A5c 与 A5d 另行确认。当前客户端仍可能对已恢复的旧卡保留提示。无前端新字段、跨回合自动恢复或新写入权限。尚未覆盖生产企业站点、多机并发和长时间运行的容量实测。
