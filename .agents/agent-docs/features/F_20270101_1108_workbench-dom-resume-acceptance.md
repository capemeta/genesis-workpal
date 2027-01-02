---
id: F_20270101_1108_workbench-dom-resume-acceptance
type: F
title: 应用助理 DOM 断点续采与采集恢复联合验收（A4c、A4d）
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/channels/desktop/electron, tests/unit_tests/genesis_workbench, tests/electron]
files:
  - jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs
  - jiuwenswarm/genesis_workbench/dom_resume.py
  - jiuwenswarm/genesis_workbench/browser_pool.py
  - jiuwenswarm/genesis_workbench/page_observation.py
  - jiuwenswarm/genesis_workbench/collection_state.py
  - jiuwenswarm/genesis_workbench/datasets.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - tests/unit_tests/genesis_workbench/test_dom_read.py
  - tests/unit_tests/genesis_workbench/test_dom_resume.py
  - tests/unit_tests/genesis_workbench/test_workbench_execution_acceptance.py
  - tests/electron/workbench_universal_pagination.test.cjs
designs: [D-20261231-1327-workbench-browser-reliability]
---

# DOM 断点续采与采集恢复联合验收

承接 [A4a、A4b](F_20270101_1036_workbench-collection-recovery.md)，落实[设计 §5.4.5 与 V07–V08](../designs/active/D-20261231-1327-workbench-browser-reliability/design.md)。现行契约见 [S_01](../specs/jiuwenswarm/genesis_workbench/S_01_read_only_execution.md) 和 [S_02](../specs/jiuwenswarm/genesis_workbench/S_02_session_datasets.md)。本批基线为 `006b88e89` 加开始时工作区已有的浏览器可靠性改动，含未跟踪的采集状态与来源模块。

## 先验证实际宿主

开发前使用本地 Chromium，经项目安装的 BrowserMoveStdioClient 和原 WorkPal 包装器调用真实分页工具。在首页加遮挡，采到一行后暂停。关闭遮挡，传入同一断点和 `version=1`。工具卡仅声明 object，实际返回第二页和 `resumed_from_pages=1`，缺少起点模式和范围摘要。仅靠调用成功无法区分是否理解新参数。改造后重新探测，连接上可见 integer 枚举 [1]，三项证明完整返回，才接入业务端。保持 openJiuwen 的 MCP 代码不变。

## 实施决策

- 以恢复请求 ID 和精确数据集 ID 分别解决重复受理与目标选择。复用原会话主体和授权。与其他确认、导航、流程票据互斥，不继承旧提示里的弹窗许可。一个回合只保留是否开始的标记。已加载的前驱由私有调用持有，普通工具没有消费入口。
- 在实际主槽或次槽持锁核对工具声明和本次字段，经原始调用结果取证。错误、断开、超时与取消都不自动补发。共享普通分页的取消断连逻辑。旧端仍可发出无版本调用。私有参数在通用入口和流程定义中被拒绝。
- 主机按当前页号、表格范围和指纹认定原页、紧邻页或显式首页重开。重开只计新数据。校验失败、跳页、多页回到首页、重复键、无进展且未证实耗尽均无新断点。发布前通过已有工作线程保护再次核对权限、断点元数据和文件摘要。旧行只物化一次，重验以受限文件字节为准。
- 录制和手工编排可以复用表格计划及读取位置，不能持久化临时调用权。选择一个来源只恢复这张表。未决写入、预填、跨表计算和更早的审批不会自动接续。原生 GET 的恢复约束仍由 A4b 独立执行。

## 检视与修正

1. 复核旧路径中全局断点被先到的工具消费、缺少版本时已经翻页、基数 0 误算旧行的风险。拆开公开工具和受信前驱。第一轮 HTTP 测试发现投影记录对象键顺序不同会丢失合法入口，改为核对投影字段集合，并依原计划复核回执声明的列序。
2. 复查资源释放、断连重用和无进展。连接关闭或异常中断时失效能力缓存，用同一个客户端对象切换声明分别验证主槽和次槽。保留无进展的受控错误，阻止空转断点。第三方身份过期且无连续性证据时禁止拼接。
3. 容量探测发现恢复后仍能经弱引用取得前驱。消除为一次恢复构建全部模型工具的路径，普通读取和受信恢复直接共用分页函数。新增成功和拒绝后的对象释放断言，重跑受影响路径。

## 验证与证据

- [真实回合](../../../tests/unit_tests/genesis_workbench/test_workbench_execution_acceptance.py) 使用已注册 HTTP 路由、受控模型输出、本地 Chromium、实际 stdio、连接池与落盘。投影采集在两页分别被弹窗阻挡，人工解除后各恢复一次。站点页序为 1、2、3，三次分页调用，只有末次进入答案生成。原来两个断点分别仍为一行和两行，重放相同请求不会再派发，变更同一请求的前驱得到冲突。临时页关闭、同源换页和权限变化另用受控回执测试。
- [Chromium 分页](../../../tests/electron/workbench_universal_pagination.test.cjs) 实测三种起点、总量变化、跳页、多页倒退、旧调用及不合格参数。[Python 续采测试](../../../tests/unit_tests/genesis_workbench/test_dom_resume.py) 覆盖新旧主次槽、严格 JSON、撤权、篡改、磁盘失败、竞争、取消及工作线程退出。原 S_05 待核对效果、历史与 A2 互斥走模块回归。
- 额外容量抽样在 Windows、Python 3.12 下执行，使用受控小回执、已发现的工具卡和无竞争锁。普通暖页、单行续采、9,998 行加 1 行、连续三次请求同一已拒绝断点四组各只派发一次，新增能力发现均为 0，响应分别为 357、501、504、501 字节。采样锁等待均小于 0.01 毫秒，tracemalloc 峰值分别为 111、5,576、13,652、4,118 KiB。回合结束并回收后前驱弱引用存活数均为 0。5,000 层共享父项的依赖遍历完成。数字只描述本机合成样本，不代表生产并发、站点或模型延迟。

- 混合版本复验从 Git `006b88e89` 取出旧包装器及同版依赖到临时目录，原生客户端获取的 `resume_state` 声明只有 object。新端加载实际暂停数据，在页面遮挡已解除时拒绝恢复，返回 `COLLECTION_SCOPE_MISMATCH`。从恢复入口到返回的浏览器工具调用列表为空，站点仍停在第一页。

## 最终回归

Windows 虚拟环境中执行 `python -B -m pytest -q --asyncio-mode=auto -p no:cacheprovider -o addopts='' --tb=short -o log_cli=false --show-capture=no -p no:html --disable-warnings`，按文件分组追加 `-v` 和独立 `--basetemp`。设置本机 Playwright、Chromium 和 Node，启用 `WORKPAL_TEST_A3_BASE=1`。核对 `tests/unit_tests/genesis_workbench/` 的 77 个测试文件，三组互不重叠。执行验收 211 项和其他回归 948 项通过，采集及刷新组 247 项中 246 项首次通过。

并行运行中 `test_reload_turn.py::test_real_turn[delayed]` 一次在首次 `workbench_page_profile` 时拒绝。隔离宿主释放记录为 `cancelled`、第一代页面、原生刷新次数 0、未结算请求 1、剩余视图 0。此时尚未登记刷新尝试，也没有进入 DOM 续采。单例隔离复跑通过。证据不足以归因为机器负载或断点协议，未放宽保护或修改判定。

`node --test --test-concurrency=1` 运行 `tests/electron/workbench_*.test.cjs` 中的 universal_pagination、dom_records、observation、source、observed_post、page_control、automation_c1、automation_c2、automation_c3，89 项通过。前端 `npm run test:workbench-ux-helpers` 23 项通过。未执行静态检查与格式化。

随后独立运行 `test_reload_turn.py`，23 项全部通过。最终版本按用例去重共 1,406 项通过，无跳过，包含上述单项复跑，不将其记作首轮全绿。复核 HTTP 受理、权限重验、浏览器锁与工具发现、分页、取消、合并、持久化、事件及交付，未发现 A4 范围内已知未修复的阻断项。隔离刷新偶发取消仍需关注。

## 边界

测试没有操作外部生产站点或使用真实模型账号。真实连接使用本地浏览器和项目包装器，故障与权限切换部分使用合成证据。只有显式可验证的原范围能续采，未保留完整断点的历史数据需另行读取。未新增跨进程恰好一次保证、第三方身份协议、录制格式或 RPA 自动续跑。A5 的卡片、重新计算和结果选择单独安排。
