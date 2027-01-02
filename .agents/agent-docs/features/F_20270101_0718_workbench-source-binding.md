---
id: F_20270101_0718_workbench-source-binding
type: F
title: 应用助理 API 读取来源绑定与隔离宿主乱序修复（A3c）
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/channels/desktop/electron, tests/unit_tests/genesis_workbench, tests/electron]
files:
  - jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_observation.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_observed_post.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_source.cjs
  - jiuwenswarm/genesis_workbench/browser_pool.py
  - jiuwenswarm/genesis_workbench/live_source_hydration.py
  - jiuwenswarm/genesis_workbench/multi_source.py
  - jiuwenswarm/genesis_workbench/observed_recipes.py
  - jiuwenswarm/genesis_workbench/page_observation.py
  - jiuwenswarm/genesis_workbench/page_stream.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/source_binding.py
  - jiuwenswarm/genesis_workbench/task_execution.py
  - jiuwenswarm/genesis_workbench/task_planning.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - tests/electron/workbench_observation.fixture.cjs
  - tests/electron/workbench_observation.test.cjs
  - tests/electron/workbench_observed_post.test.cjs
  - tests/electron/workbench_reload_turn.host.cjs
  - tests/electron/workbench_source.test.cjs
  - tests/unit_tests/genesis_workbench/test_api_publication.py
  - tests/unit_tests/genesis_workbench/test_page_observation.py
  - tests/unit_tests/genesis_workbench/test_reload_turn.py
  - tests/unit_tests/genesis_workbench/test_source_binding.py
designs: [D-20261231-1327-workbench-browser-reliability]
---

# API 读取来源绑定和发布校验

## 执行路径

延续 [A3a、A3b](F_20270101_0629_workbench-page-observation.md) 的受限 stdio 连接。沿用 openJiuwen 客户端的工具卡、文本成功值和显式错误状态，未改客户端和通用 MCP 服务。原生索引仅在回合内保留，最多 30 条每目标。普通目录每标签仍限 20 项。具体契约见 [S_01](../specs/jiuwenswarm/genesis_workbench/S_01_read_only_execution.md) 和 [S_02](../specs/jiuwenswarm/genesis_workbench/S_02_session_datasets.md)。

1. 通过精确标签的页面画像和接口清单配对，按请求发起顺序建立不可变记录。请求号在另一连接可能复用，连接、主帧、路由、文档、查询和发起位置都要成立。过期原生请求号不得回退到网页缓存。旧连接不支持完整协议时不启用依赖该证明的自动分页。
2. 只有原计划已明确页面、同源 GET、路径、字段和筛选的网页分页线索可以尝试替换。先逐标签验证，再整体应用。缺证据、歧义、试跑和旧行重采不替换。已选择的原生记录失效后需重新发现。
3. 直接工具、计划、跨标签采集、已存配方与宽表扩展在指定槽读取。宽表只扩目标页一项。普通 GET、重试、复读与快照 GET 都在实际请求前后复验。流式计划固定，续读凭据一次有效。主帧变化、换槽和关闭时定向回收，迟到清理不能关闭其他流。
4. 已观察 POST 顺序来自同页已发生的请求。宿主验证连续位置或游标、固定请求结构、响应总数与终止条件，末项必须仍然最新。只向允许多页的规划路径提供完整可选序列。首条不能独立读，链不能截短。结果保持观察范围，当前配方无法表达该序列，不生成对应配方。
5. 普通和流式写入共用发布前回调。取消后等写入线程结束，未发布数据按原暂存规则清理。已提交后复验失败保留事实，撤销本轮成功交付。对跨系统读取只证明各自观察时的来源。

## 隔离 Electron 宿主

历史样本未记录 CDP 顺序。用真实 Chromium 页面延后交付首次 Page.frameNavigated，原实现可在 Network.loadingFinished 先到时因 loader 尚未登记而拒绝初始画像。现在以同一文档请求、主帧和 loader 汇合，正文读取后再次核对，保留内容摘要、网络准入和释放断言。测试宿主结束时等事件流和并发关闭应答排空。仅涉及测试宿主，不启用生产刷新。

## 验证与边界

- 实际 Chromium → WorkPal 包装器 → BrowserMoveStdioClient → 浏览器池 → 计划与数据集工具。GET 站点计数为 9，其中首次 1 次，两种分页各 2 页、每页两遍。POST 页面原始请求 2 次，采集新增 0 次。断言覆盖真实响应、数据集行数、同号换槽、字段扩展及筛选变化。
- 隔离 Electron 双路并发重复 12 组。自然顺序与强制网络先到各 12 次。每次校验一次原生重载、两次文档 GET、一次列表 GET、重复调用幂等、零待处理与零剩余视图、正常退出。不能据此断言历史偶发故障只有这一项原因。
- Python 单次调用内的多次 GET 仍可能早于远端撤权通知。发现失权即停止，不能追回已派发请求。旧摘要与新范围摘要不兼容时要求从起点重新采集。未改变审批、写权限、录制定义、恢复动作或生产重载配置。

## 审查和回归记录

基线为 `006b88e89` 及本次接手时已有的 A1–A3b 工作区。按发现、派发、落盘和最终交付做了两轮修复与复审，另复查一次验收夹具和结果。检查中补齐了次标签回收、主帧变化时迭代器回收、字段确认后重读、直接画像的框架元数据和筛选、发布后撤权及序列不能写成单页配方等边界。

| 命令与范围 | 结果 |
| --- | --- |
| `python -B -m pytest -q --asyncio-mode=auto -p no:cacheprovider -o addopts='' -s`，导航、多标签、配方、读取、自动化、重载与发布等 | 539 项通过 |
| 同命令，来源资格、执行验收、数据集、历史与真实浏览器等 | 首次 358 项通过，一项真实 POST 测试在网页已读完响应而宿主仍更新索引时启动配对，按协议被拒绝。夹具改为等响应序号到位后只配对一次，保留失败断言 |
| 同命令，重新运行 test_page_observation、test_source_binding、test_api_publication、test_reload_turn、test_automation_a2/a3、test_1b_wait_and_recipe_freshness、test_workbench_crosstab_phase2、test_live_source_hydration_and_history_recipe | 171 项通过，含上项失败用例。各批有重叠，不合并计数 |
| `node --test --test-concurrency=1`，浏览器面板、导航、策略、隔离宿主、分页、查询、观测、绑定、POST 和自动化等 | 208 项通过，无跳过 |
| 真实 stdio 重复验证 | 同进程并发写入触发原有 DATASET_BUSY 互斥。改用两个独立进程，每进程连续 4 次，8 次均通过。未放松写入互斥 |

本地使用 Windows、真实 Electron 与 Chromium、回环站点，未在客户站点或其他操作系统上验证。下一步 A3d 评估不同版本组合、连续刷新负载、暖页时延和存量录制定义的联合验收。
