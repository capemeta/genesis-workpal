---
id: F_20261228_0546_workbench-automation-group-c
type: F
title: 应用助理浏览器自动化能力组 C（C-1～C-3：编号/接口分页、交互分页与增量/虚拟列表）实施与审查记录
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-28
designs: []
design_note: 本次实施对照 docs/workpal/应用助理/应用助理浏览器自动化与可信执行架构优化设计_2026-12-26.md 第 7、8、13.2、14、15、16 节，不属于 .agents/agent-docs/designs/ 正式编号 D 文档。
modules:
  - jiuwenswarm/genesis_workbench
  - jiuwenswarm/channels/desktop/electron
  - jiuwenswarm/channels/web/frontend/src/i18n/locales
files:
  - jiuwenswarm/genesis_workbench/automation_runner.py
  - jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - tests/fixtures/genesis_workbench/pagination_cases.json
  - tests/unit_tests/genesis_workbench/test_automation_c1_pagination.py
  - tests/electron/workbench_automation_c1.test.cjs
  - tests/electron/workbench_automation_c2.test.cjs
  - tests/electron/workbench_automation_c3.test.cjs
---

# 应用助理浏览器自动化能力组 C（C-1～C-3）实施与审查记录

## 1. 背景与实施范围

按《应用助理浏览器自动化与可信执行架构优化设计_2026-12-26.md》第 14.1.1 节第四轮规划，依序完成 **C-1（编号与接口分页）→ C-2（交互分页）→ C-3（增量与虚拟列表）**，并在第 8.3 节放行表上完成 **C01～C16、X09～X11** 逐项验证、A/B 组回归、前端 i18n 核对与 `/review-fix-rereview` 两轮闭环。

所有测试均使用本机合成 HTTP/DOM 夹具与真实本机 Chromium（Playwright）及 Python Runner/账本测试，零真实业务提交；不提前进入第五轮（D-1 / D-2 / E-1）。

## 2. 核心实现与设计决策

### 2.1 C-1 编号与接口分页

- **跨端共享分页状态机**：新增 `tests/fixtures/genesis_workbench/pagination_cases.json`（6 组向量），并在 `automation_runner.py::classify_page_transition` 与 `target_mcp_wrapper.cjs::classifyPageTransition` 保持 100% 行为一致，覆盖第 4 页起步拒收（`COLLECTION_START_REQUIRED`）、页码先变后行稳（连续 2 次稳定采样）、`1->2->1` 循环阻断（`COLLECTION_PAGE_GAP`）、同总量漏一重一阻断（`COLLECTION_DUPLICATE_KEY`）、旧查询代次 `q1 < q2` 拦截（`STALE_QUERY_RESPONSE`）、页容量切换致查询条件漂移阻断（`COLLECTION_SCOPE_MISMATCH`）。
- **起点、合计行与选区约束**：
  - `automation_runner.py::run_table_loop` 与 `target_mcp_wrapper.cjs::collectObservedPages` 统一拒绝全量任务从非第 1 页起采（`COLLECTION_START_REQUIRED`，0 写入、0 点击）。
  - `automation_runner.py::validate_selection_scope` 实现 X11 核验：显式核对已选业务键集、界面声明选中总数与获准键集，阻断“仅选当前页 20 条却宣称全选 600 条”的越权提交。
  - `target_mcp_wrapper.cjs::extractVisibleTable` 排除显式合计行（`tr.summary-row, tr[data-row-type="summary"], tr.el-table__row--summary, tr.ant-table-summary`），满足 X10。
- **动态列表与断点/损坏账本**：复用 A-3 冻结清单、`RowLedger` 写前 WAL 与只读业务回查，验证 50 行动态缩表每键仅派发 1 次且批准外第 51 条零触碰（C10）；20 行中断后篡改账号/输入/定义全部拒绝，原任务仅续跑剩余 5 条（C11）；写前退出、写完未更新断点（悬空 `dispatching` 冷启动收敛为 `unknown_outcome`）、翻页未确认与损坏账本尾部截断均阻止自动续写（C13）。

### 2.2 C-2 交互分页边界

- **默认关闭与 MCP 参数剥离**：`collectObservedPages` 默认对无 `href` 或 `manual=true` 的交互分页返回 `REQUIRES_HUMAN_CONFIRMATION`（0 点击）。在 MCP 工具 `workbench_collect_paginated_table` 入口强制剥离 `allow_interactive_pager`、`interactive_pager_policy`、`jsp_pager_contract`、`allow_incremental_collect`、`incremental_mode`，阻止模型或不可信调用方自声明交互权限。
- **受控授权路径 `advanceInteractivePager`**：仅宿主显式授权 `allow_interactive_pager: true` + 策略（`spa_icon_pager` / `jsp_bound_pager`）时启用；`spa_icon_pager` 拒绝 `<form>` 内提交/POST 按钮，`jsp_bound_pager` 核对唯一 `form_selector` 与 `allowed_action`；统一拒绝高风险文案（如“确认提交”）、阻断原生弹窗、派发前即时复核可见/启用/归属/`elementFromPoint` 中心点命中、最多派发 1 次，超时或未知结果绝不重发；允许 SPA URL 不变并经 `classifyPageTransition` 校验查询代次与 2 次稳定采样；通过 `framenavigated` 监听侦测同网址子 frame 替换（C15）并释放旧句柄。

### 2.3 C-3 增量与虚拟列表

- **独立增量分支 `collectIncrementalList`**：默认关闭（未授权返回 `REQUIRES_HUMAN_CONFIRMATION`，0 点击/滚动）；`load_more` 在单次原子 `evaluate` 内完成唯一性、高风险、遮挡命中复核并点击，要求原有前缀业务键严格保持不变，整表替换立刻以 `INCREMENTAL_PREFIX_REPLACED` 阻断；`infinite_scroll` 校验窗口重叠锚点，滚到底部无终止证明时固定返回 `coverage.status = 'unknown'` 与 `INFINITE_SCROLL_END_UNVERIFIED`（绝不发布全量）。
- **虚拟表格增强（`extractAriaGrid` / `collectVirtualGrid`）**：
  - 过滤 `aria-hidden="true"` 与固定列克隆容器（`.fixed-column-clone, [data-fixed-clone="true"]`），同 `aria-rowindex` 重复克隆去重并核验一致性；实测 20 个 DOM 节点承载 500 行两轮扫描精确采集 500 唯一键且检出中间窗口缺口（C08）。
  - 缺少有效 `aria-rowindex` 或 `aria-rowcount` 时返回 `VIRTUAL_INDEX_UNVERIFIED`（C14），绝不发布全量。
  - 对不含表单控件的单元格剥离倒计时节点（`.countdown-timer, [role="timer"], [data-live-timer="true"]`），避免倒计时破坏稳定性或伪造进展，同时保留敏感表单控件检测及真实业务状态变更检测（`COLLECTION_DATA_CHANGED`）；变高行跳空时在同一已确认快照内执行最多 3 次有界折半锚点回退补读（C16）。
- **非快照覆盖口径**：`collectObservedPages`、`collectVirtualGrid` 与 `collectIncrementalList` 对非 `snapshot_v1` DOM 观察统一保持 `status !== 'complete'`，不把非快照遍历冒充为快照完备。

## 3. 国际化同步

在 `zh.json` 与 `en.json` 的自动化 `stopReasons` 与 `workbench` 顶层错误码表对称新增：`COLLECTION_START_REQUIRED`、`STALE_QUERY_RESPONSE`、`VIRTUAL_INDEX_UNVERIFIED`、`INCREMENTAL_PREFIX_REPLACED`、`INFINITE_SCROLL_END_UNVERIFIED`，经 `npm run test:i18n-locales` 与 `npm run test:workbench-automation-admission` 验证零重复、双语结构一致。

## 4. `/review-fix-rereview` 审查闭环（2 轮收敛）

- **第 1 轮发现与修复（4 项）**：
  1. `[阻塞]` `target_mcp_wrapper.cjs` MCP 工具 `workbench_collect_paginated_table` 透传未净化 `args`，不可信调用方可自声明交互/增量标志 → 在 MCP 入口强制剥离 5 个特权字段。
  2. `[重要]` `extractAriaGrid::readGridCell` 处理含计时器单元时绕过 `readCell` 敏感表单控件校验 → 限定仅无 `input/select/textarea` 单元剥离计时器。
  3. `[重要]` `jsp_bound_pager` 未在实时 DOM 核对 `form_selector`，`load_more` 分两次 `evaluate` 存在 TOCTOU 风险 → 实时核对唯一 `form_selector` 并合并 `load_more` 为原子命中点击。
  4. `[次要]` 新增 4 个受限码仅在自动化 `stopReasons` 未同步到顶层错误码映射 → 在 `zh.json` / `en.json` 同步补齐。
- **第 2 轮最终全链路复审**：全链路核对 C-1/C-2/C-3 与 A/B 组回归，无新实质问题，2 轮收敛。

## 5. 验证结果汇总

- **C-1/C-2/C-3 真实 Chromium + Policy/DOM/Views 复测**：`workbench_automation_c1/c2/c3` + `target_mcp_wrapper_policy` + `workbench_dom_records` **54/54 PASS**；`workbench_views.test.cjs (A30|X01)` **7/7 PASS**。
- **Electron/Chromium 全量回归（含 B 组、A 组、M2～M5、nav、collection/ordinary integration）**：**170/170 PASS**（修复轻量 mock `page.on?.` 可选链后全绿）。
- **Python 全量回归（C-1、A-2、A-3、A-4/A-6、M2～M5、B-2 导航、DOM 读取、可调用流程、A-5 多标签）**：**185/185 PASS**。
- **前端与 i18n 回归**：`test:workbench-automation-admission`（5/5）、`test:i18n-locales`（8/8）、`test:workbench-ux-helpers`（17/17）、`test:workbench-diagnostics`（5/5）共 **35/35 PASS**。

## 6. 暂缓项、残余风险与第五轮交接入口

- **保持默认关闭的能力**：普通 MCP 工具的交互分页点击（C-2）、`jsp_bound_pager` 与加载更多/无限滚动（C-3）均保持默认关闭，仅在宿主按站点显式授权并绑定契约后启用；无终点证明的无限滚动与无索引虚拟列表保持拒绝全量发布；生产真实业务写入仍保持默认空注册失败关闭。
- **第五轮（D-1 → D-2 → E-1）入口**：从设计文档第 9、11、13.1、14.1.1 节与本记录、`S_05_write_effect_recovery.md` 切入，先实施来源资格判定与原生文件输入（D-1）、受控下载绑定（D-2，缺授权保留关闭与拒绝测试）及“采购订单应付与实付差异”首个跨系统对账指标（E-1）。
