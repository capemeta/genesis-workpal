---
type: D
id: D-20261226-0340-workbench-multitab-pool-and-multisource
title: 应用助手跨系统多标签连接池与多源 SQL 联合分析详细设计（Phase 1）
slug: workbench-multitab-pool-and-multisource
status: in-development
stage: active
author: caoshouling
author_email: 1046757614@qq.com
reviewers: [caoshouling]
created: 2026-12-26
updated: 2026-12-26
approved-date: 2026-12-26
domain: core
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/channels/web/frontend]
tags: [workbench, multitab, browser-pool, navigation, sql-query, phase1]
scope: 跨系统多标签协同 Phase 1：多标签 LRU 连接池、标签解析与 AMBIGUOUS_TAB 消歧、NavigationEngine(tab_id) 端到端贯通与 (origin, tab_id) 隔离、多源跨标签采集与既有 SQLite 8 表联合分析编排
related: [D-20261209-1528-workbench-universal-multitab-and-atomic-tools, D-20261224-0905-workbench-menu-navigation-engine]
files:
  - jiuwenswarm/genesis_workbench/browser_pool.py
  - jiuwenswarm/genesis_workbench/tab_opening.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/task_planning.py
  - jiuwenswarm/genesis_workbench/task_execution.py
  - jiuwenswarm/genesis_workbench/execution_contract.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/genesis_workbench/datasets.py
  - jiuwenswarm/genesis_workbench/verification.py
  - jiuwenswarm/genesis_workbench/navigation/adapter.py
  - jiuwenswarm/genesis_workbench/navigation/ask.py
  - jiuwenswarm/genesis_workbench/navigation/engine.py
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/types.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/useWorkbenchStore.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchAiDrawer.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchNavChoiceCard.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/verification.ts
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
---

# 应用助手跨系统多标签连接池与多源 SQL 联合分析详细设计（Phase 1）

## 1. 设计定位与阅读说明

本文是总体架构 [跨系统多标签协同与助理委派架构设计](../../../../../docs/workpal/应用助理/跨系统多标签协同与助理委派架构设计_2026-12-25.md) 的 **Phase 1 开发详细设计**，解决「多标签浏览器连接频繁重建 / 次标签导航断开 / 同应用多标签歧义 / 3 源及以上跨系统取数无编排路由」四类工程阻塞问题。阅读顺序：§2 基线核实与范围 → §4 方案与关键决策 → §5 类/契约/状态机/并发/异常详细设计 → §6 实施顺序 → §8 验收通过条件。

本文已于 2026-12-26 经用户确认进入开发实施（`stage: active` / `status: in-development`），实施证据将归档至 `features/`，不回填本文。

## 2. 背景、目标与范围

### 2.1 背景与问题（已核实代码基线）

逐行核实 `jiuwenswarm/genesis_workbench/` 与前端 `src/genesis/workbench/` 源码后，确认当前存在 5 处阻碍 A+B+C 跨系统取数与关联分析的具体缺口：

| 已核实事实 | 代码依据 | 直接后果 |
| --- | --- | --- |
| `_WorkbenchBrowserRouter.secondary` 仅为单槽位 `tuple \| None`，且 `read_secondary` 闭包不按需建连 | `runtime_bridge.py:1203, 1663-1671, 5394` | 回合内交替访问 Tab B/C 会反复断连重建独立 Node MCP 子进程；`navigation/adapter.py` 与 `_invoke_callable_flow` 调次标签直接报 `BROWSER_UNAVAILABLE`；`workbench_toolset._read_browser` 退化为每次调用拉起临时 `stdio_client` 子进程 |
| `NavTokenStore` 别名与否决缓存未按 `(origin, tab_id)` 隔离；`runtime_bridge` 忽略 `resolved_choice.target_tab_id` | `navigation/ask.py:160-185, 301-326`；`runtime_bridge.py:3914-3951, 4182-4345` | 次标签选卡恢复与导航后刷新仍打到主标签 `context_tab_id` 与主 `page_snapshot`，并污染主应用的 `NavMemoryStore`；`_invoke_callable_flow` 硬性限制仅主标签可做无人值守导航（`L3124`） |
| 前端 `/turn` 未发送 `open_tabs`，且 `AMBIGUOUS_TAB` 缺少交互消歧卡 | `useWorkbenchStore.ts:3578-3602, 3995`；`tab_opening.py:121` | 用户未显式 `@标签` 且同应用打开 ≥2 个标签页时，后台无法安全选择，只能静默失败或盲猜 |
| 规划与工具门禁不存在 3+ 源联合分析路由 | `task_planning.py:706, 199-236`；`execution_contract.py:113-136` | `TaskIntent.sources` 上限 2 且仅双源支持 `compare`；`workbench_capture_*` 不对 DeepAgent 开放；`workbench_query_datasets`（底层 `sql_query.py` 已原生支持 8 表 SQLite `:memory:`）仅在 `route is None` 或 `route=="skill" and callable_flows` 时开放，导致无预存流程时 A+B+C 联合取数完全无路可走 |
| 多源 `sql_query` 产出结果在收口与前端展示侧存在口径断层 | `workbench_toolset.py:360-423, 739`；`runtime_bridge.py:5030, 5410`；`verification.ts:318-360` | `workbench_query_datasets` 以 `derivation.status="unverified"` 标记 `calculation_pending=True`；若任一上游来自 JSP `visible_table` 导致 `can_deliver_observed_review=False`，回合被 `CALCULATION_UNVERIFIED` 阻断；且 `status="observed"` 时 SSE 丢弃模型正文、前端只渲染 `facts` 而不展示 SQL 查询摘要 |

### 2.2 目标与关键场景

| 场景 / 触发条件 | 当前行为 | 目标行为 / 可观察变化 |
| --- | --- | --- |
| A/B/C 三系统连续切换导航与取数 | 反复销毁重建次标签 MCP 进程；次标签菜单导航报 `BROWSER_UNAVAILABLE` | 经 `_WorkbenchBrowserPool`（默认 2 槽 LRU）复用连接，低配机浏览器 MCP 子进程总数 ≤ `1 + max_secondary_tabs`（默认 ≤3），次标签可完整执行 M1–M4 导航 |
| 用户说「从系统 A 和系统 B 取数对比」，系统 B 打开了 2 个标签页 | 无法解析或 `workbench_open_tab` 返回裸错误 `AMBIGUOUS_TAB` | 宿主下发一次性 `tab_token` 选卡（`action="choose_tab"`），列出系统 B 各打开标签标题与路径；用户点选后精确绑定 `tab_id` 继续 |
| 用户要求在系统 A/B/C 各自进菜单取数后按订单号 SQL 关联统计并出报告 | 规划器无法表达 3 源或无权调 `workbench_query_datasets` | 规划为 `route="multi_source"`：宿主串行完成各标签解析、菜单导航与单源采集落盘 `ds_*`，再开放只读计算交付工具集完成 8 表 SQLite 关联与图表/文档交付，结果清晰标注来源与采集时间 |
| 已保存 `ObservedRecipe` 位于次标签 Tab B 且页面不在目标菜单 | `_invoke_callable_flow` 跳过导航返回 `RECIPE_API_NOT_READY` | 次标签自动以 `mode="unattended"` 执行 `NavigationEngine(tab_id=tab_B)` 指纹校验导航并采集 |
| 采集过程中用户关闭 Tab B、跳转越域或切换登录态 | 报错模糊或残留坏连接 | 立即摘除坏槽位并释放子进程，返回明确错误码（`TAB_CLOSED` / `TARGET_ORIGIN_CHANGED` / `IDENTITY_CHANGED`），不影响主标签与其余槽位 |

### 2.3 本次范围与非目标

- **本次包含（Phase 1）**：
  1. 独立模块 `browser_pool.py`（`_WorkbenchBrowserPool` LRU 连接池、按需懒连、空闲回收、配置漂移重建与故障槽位摘除）及 `runtime_bridge.py` 接线。
  2. 标签解析与 `AMBIGUOUS_TAB` 一次性令牌消歧（`TabChoiceTokenStore`、`/turn` 轻量 `open_tabs` 与 `tab_choice`、前端 `choose_tab` 卡片与双语文案）。
  3. `NavigationEngine(tab_id)` 端到端贯通与 `(origin, tab_id)` 隔离（`adapter.py`、`ask.py`、`engine.py`、`runtime_bridge.py`、前端 `WorkbenchNavChoiceCard` 目标系统徽章）。
  4. `route="multi_source"` 宿主串行多标签采集 + 只读计算交付阶段（复用 `sql_query.py` SQLite 8 表引擎）、`datasets.py` 可选来源元数据补齐，以及 `verification.py` / `verification.ts` 多源 SQL 摘要展示。
- **本次不包含**：
  - 跨标签表单预填写回（`ui.fill_plan` + `target_fill_guard`）与跨步骤断点续跑票据（`CrossTabResumeTicket`）——归属 **Phase 2**。
  - 领域专用助理受限委派（`workbench_delegate_tab_task`、`assistants/resolver.py` `forced` 编排、跨域数据出境交集）——归属 **Phase 3**。
  - 多标签真并行浏览器采集（Phase 1 保持串行锁保护 `collector` 一致性）。
  - 修改 `TaskIntent.sources <= 2` 或改动现有单源 `data` / 双源 `compare`（`reconciliation.py` / `TaskContract`）核验语义。

## 3. 设计约束、假设与待决问题

- **已确认约束与依赖**：
  - **隔离原则（AGENTS.md）**：连接池抽为 `jiuwenswarm/genesis_workbench/browser_pool.py`，避免继续膨胀 `runtime_bridge.py`；前端新增类型与组件保持在 `src/genesis/workbench/`，双语同步 `zh.json` / `en.json`。
  - **禁止焦点抢占（D-20261209-1528 D-02）**：次标签拉起与操作全程后台执行，不调用 `bringToFront`。
  - **Electron 租约隔离与回合级释放（已代码核实）**：`workbench_views.cjs:1496-1589` 按独立 `tabId` 维护 `entry.leases` 并校验 `expectedAppId` 与解除后台节流，支持单会话同时持有多标签租约互不抢占；但未释放的租约会使该标签的拾取器/录制报 `tab_busy`（`workbench_views.cjs:3993`），而 `runtime_bridge.py:5394` 在每轮终态（`turn.done`/`turn.incomplete`/`turn.error`/`turn.cancelled`/`turn.disconnected`）都会调用 `_release_browser_turn(entry)`。因此次标签池复用作用于**回合内**，回合结束即刻释放全部次标签租约，杜绝跨回合 `tab_busy` 残留。
  - **工具权限单点计算（D-20261209-1528 D-07）**：`execution_contract.py:permitted_tools` 是唯一工具门禁真相源；`workbench_capture_api_dataset` / `workbench_capture_visible_table` 继续由宿主独占，不开放给 DeepAgent 自由循环。
  - **锁非重入约束（已核实）**：`collector.browser_read_lock` 为普通 `asyncio.Lock`（不可重入）；`navigation/adapter.py` 与 `workbench_toolset.py:_read_browser` 在调用 `read_secondary_browser` 前**已持有**该锁，而 `_WorkbenchBrowserRouter.call_tool` 调用前**未持有**该锁。池接口必须显式区分加锁与持锁入口。
  - **客户端 `open_tabs` 零信任约束（已核实）**：`open_tabs` 由前端上报，属于不可信目录输入；且 `read_only` 模式下 `runtime_bridge.py:2140` 的 `open_app_targets` 为空。任何来自 `open_tabs` 的标签在参与复用或 `choose_tab` 签发前，必须经 `_resolve_read_targets(..., require_current_catalog=True)` 按账号目录与 `agent.allowed_origins` 完成服务端鉴权与 origin 核验。
  - **SQL 核验口径（已核实）**：`sql_query.py` 输出恒为 `derivation.status="unverified"`，`verification.py:_candidate()` 在 `len(sources) > 2` 时恒返回 `None`。因此多源 SQL 联合分析终态恒为 `observed`（提示用户复核），不伪装为 `verified` 正式核验。
- **关键假设**：
  - **H-01（容量）**：在 8GB 内存终端上，单回合内同时活跃 `1 + 2` 个 Node MCP 子进程（共享 Electron 单一 Chromium 实例、仅轻量 stdio wrapper）峰值额外内存可控。默认保守设 `max_secondary_tabs = 2`、回合内长空闲 `idle_ttl_s = 120s` 回收，并支持通过 `WORKPAL_MAX_SECONDARY_TABS=1` 降载。
- **待决问题**：
  - **Q-01（需评审确认）**：当 `route="multi_source"` 中某一张表来自传统 JSP DOM 采集（`source_kind="visible_table"`，非 `api_capture`）时，是否允许该回合输出「带明显复核警告的 SQL 联合分析观察结论」（即针对 `multi_source` 在确认无致命截断/冲突的前提下放行 `observed` 展示并附带各源覆盖率警告），还是强制报 `CALCULATION_UNVERIFIED` 阻断？**本文推荐前者（按源如实标注覆盖率，不因一张 JSP 表阻断整个跨系统分析，见 D-05），待评审确认。**

## 4. 总体方案与设计取舍

### 4.1 方案概览

Phase 1 在不引入多 Agent 委派和持久化状态机的前提下，打通「多标签连接复用 → 确定性标签解析 → 任意标签菜单导航 → 宿主多源采集 → 8 表 SQLite 联合计算与呈现」闭环：

```mermaid
flowchart TB
    FE["前端抽屉 (useWorkbenchStore)<br/>发送 open_tabs / referenced_tabs / tab_choice / nav_choice"] --> RB["runtime_bridge.stream_turn"]
    RB --> TabRes["标签解析 & TabChoiceTokenStore<br/>单标签复用 / AMBIGUOUS_TAB→choose_tab / open_tab"]
    RB --> Plan["task_planning.interpret<br/>新增 route='multi_source' (2~4 TabReadPlan)<br/>NavigationTarget 增加可选 tab_id / app_hint"]
    Plan -->|"multi_source"| HostLoop["宿主串行多标签采集循环 (不暴露采集工具给模型)"]
    HostLoop --> Nav["NavigationEngine(tab_id, origin)<br/>NavTokenStore 按 (origin, tab_id) 隔离"]
    HostLoop --> Collect["单源轻选 (L0 Recipe / 唯一列表接口 / select_tab_source)<br/>+ collect_browser_source 纯采集"]
    Nav --> Pool["_WorkbenchBrowserPool (browser_pool.py)<br/>primary + 2 槽 LRU · 回合末全释 · 120s 长回合兜底"]
    Collect --> Pool
    Collect -.->|"落盘不可变 ds_1..ds_n"| Bus["Session Dataset Bus (datasets.py)<br/>补齐 source_app_name / source_menu_path"]
    HostLoop -->|"仅传 ds_* Schema 摘要"| Compute["DeepAgent 只读计算交付阶段<br/>permitted_tools = _COMPUTE_AND_DELIVER"]
    Compute --> SQL["既有 sql_query.py (SQLite :memory: 8 表)"]
    SQL --> Verify["verification.py (status=observed + sql_summaries)"]
    Verify --> FE
```

箭头含义：实线为控制面调用与数据流；虚线为数据集落盘（原始业务行永不进入模型上下文）。

### 4.2 关键决策

#### D-01 独立 `_WorkbenchBrowserPool`、显式锁分层与回合级租约释放

- **选择与依据**：新建 `jiuwenswarm/genesis_workbench/browser_pool.py` 替代 `_WorkbenchBrowserRouter` 的单槽 `secondary`。采用 `OrderedDict[str, BrowserPoolSlot]` 实现回合内 LRU 复用（默认 `max_secondary_tabs=2`，上限 4；长回合内兜底空闲回收 `idle_ttl_s=120s`），每次命中校验 `config_digest`（涵盖 `tab_id`、`app_id`、`exec_mode`、`sorted(origins)`）；回合终态经 `_release_browser_turn` 立即释放全部次标签租约，防止跨回合占用 Electron `entry.leases` 导致用户拾取/录制报 `tab_busy`。显式拆分 `call_tool()`（获取 `browser_read_lock`）与 `read_tab_unlocked()`（要求调用方已持锁，绑定为 `collector.read_secondary_browser`），从接口层杜绝 `asyncio.Lock` 不可重入死锁。
- **代价与成立条件**：跨标签调用保持串行，换取 `collector` 状态零竞态与低配机内存安全；跨回合首次访问次标签重新拉起轻量 stdio wrapper（耗时数百毫秒，换取零 `tab_busy` 干扰）。
- **实现体现**：§5.2.1、§5.6、§5.9、I-01、MT-V-01/02/03。
- **相关候选**：R-01。

#### D-02 服务端零信任鉴权 + 一次性 `tab_token` 消歧与会话内固定（`session_pins`）

- **选择与依据**：前端 `/turn` 随请求发送精简 `open_tabs`（上限 16 项，仅 `tab_id`、`app_id`、`title`、`url`，不含正文与接口）。服务端将其视为不可信清单，一律经 `_resolve_read_targets(..., require_current_catalog=True)` 与 origin 校验过滤。当用户请求提及某授权应用且该应用已打开 ≥2 个标签页（且未 `@标签` 固定）时，服务端通过 `TabChoiceTokenStore` 签发一次性 `tab_token` 并下发 `turn.incomplete(recovery.action="choose_tab")`，由用户一键点选。消费成功后同步写入会话级 `session_pins[app_id] = tab_id`（每轮按实时 `open_tabs` 校验存活，标签关闭即自动失效），防止同轮存在两个多开应用（B 与 C 各开 2 标签）时串行消歧陷入死循环。
- **代价与成立条件**：同应用多开时多一次点选；与既有 `NavTokenStore` 安全模型一致（会话绑定、30m TTL、服务端权威 `option_id -> tab_id` 映射）。
- **实现体现**：§5.2.1、§5.3、I-02、MT-V-04。
- **相关候选**：R-02。

#### D-03 `NavigationEngine(tab_id)` 端到端贯通与 `(origin, tab_id)` 隔离

- **选择与依据**：`adapter.py` 在每次次标签调用前复核 `read_target_tabs` + `origins_for_tab`，并在 `tool.start`/`tool.end` 与 `diag_context` 透传 `tab_id`；`NavTokenStore` 的 `_confirmed_aliases` 与 `_rejected_targets` 统一加 `(origin, tab_id)` 作用域键（默认空串保持全量既有单测兼容）；`runtime_bridge._execute_guided_nav_stage` 与 `_invoke_callable_flow` 按目标 `tab_id` 解析 `target_app_id`、`target_origin` 与 `NavMemoryStore(owner, target_app_id)`。
- **代价与成立条件**：`NavTokenStore` 方法新增关键字参数 `origin`、`tab_id`；`WorkbenchNavChoiceCard` 仅在 `target_tab_id != currentTabId` 时渲染目标系统徽章，单标签界面零噪音。
- **实现体现**：§5.2、§5.3、I-03、MT-V-05/06。

#### D-04 新增 `route="multi_source"` + 抽离纯采集原语 `collect_browser_source`（保护 `TaskIntent.sources <= 2`）

- **选择与依据**：不放宽 `TaskIntent.sources` 的 `max_length=2`（保护单表 `data`、双表 `compare`、`TaskContract` 签名与 `reconciliation.py` 零回归）。新增 `route="multi_source"` 与 `tab_plans: list[TabReadPlan]`（2–4 项）：
  - **Stage 1（`interpret`）**：与 `staged_data` 一致，跳过通用 `review`（因源与字段延迟至 Stage 2 绑定），由确定性 `TaskIntent.parse`（含将 `tab_plans[].app_hint`/`menu_path` 计入引文覆盖掩码 `covered`）守卫不变量。
  - **Stage 2（宿主串行多标签纯采集）**：从 `task_execution.py:execute_data` 抽离可复用的纯采集原语 `collect_browser_source(source: BrowserRead, ...)`（只采集落盘 `ds_*`，不跑单表指标/图表/文档）。每个标签按极简三阶选源：**① L0 匹配已保存 `ObservedRecipe`（0 LLM）→ ② 目标页存在唯一对齐/非 meta 业务列表接口直接确定性选源（0 LLM）→ ③ 多接口或 DOM 备选时调用单次轻量 `select_tab_source()` 返回 `BrowserRead | clarify`**（相比套用双路 `bind_data_intent`，3 源采集额外 LLM 调用由 6 次降至 **0~3 次**）。
  - **Stage 3（只读 SQL 计算交付）**：仅向 DeepAgent 开放 `_COMPUTE_AND_DELIVER`（含 `workbench_query_datasets` 8 表 SQLite 引擎、图表、Word/Excel/PPT 交付），不开放任何浏览器采集或页面写入工具。
- **代价与成立条件**：若某一标签中途需要 `choose_menu`/`confirm_menu`，Phase 1 中断交由用户确认（跨步骤跳过已完成标签的 `CrossTabResumeTicket` 留待 Phase 2，确认后用户重跑时已完成标签的菜单记忆会零确认直接命中）。
- **实现体现**：§5.2、§5.3、§5.7、I-04/I-05、MT-V-07/08。
- **相关候选**：R-03、R-04。

#### D-05 多源 SQL 联合分析的可信展示与混合源口径边界

- **选择与依据**：`route="multi_source"` 终态恒为 `verification.status = "observed"`、`candidate = None`，且 `runtime_bridge.py` 保持 `allow_text = False`（不放行未经核验的模型自由文本数字，杜绝模型在回复正文篡改 SQL 汇总数字）。为确保用户能清晰看到真实计算结果并兼容混合 JSP DOM 源：
  1. 在 `verification.py` 对 `route == "multi_source"` 且至少有 1 份 `source_kind == "sql_query"` 的结果落盘时，构建宿主生成的脱敏 `verification["sql_summaries"]`（纳入 `receipt_digest` 签名，含表名、行数、列名、前 20 行脱敏预览、参与源及各自 `created_at` / 覆盖状态），前端 `verification.ts` 直接渲染，并可配合图表或 Word/Excel/PPT 产物卡呈现。
  2. 对 `route == "multi_source"`，只要所有参与上游源均无致命采集失败（无 `fatal_full_capture`、无 `CALCULATION_CONFLICT`），允许 `sql_query` 结果以 `observed` 形态交付并**强制对 `partial`/`unknown` 上游源展示覆盖率警示**（即放行带警示的复核态，而非因单源是 JSP DOM 表就整轮阻断）。
- **代价与成立条件**：待决项 Q-01 确认后生效；严禁将此类回合升级为 `verified` 或生成 `TaskContract`。
- **实现体现**：§5.3、§5.11、I-05、MT-V-08/09。

### 4.3 替代方案与排除理由

| 候选 / 关联决策 | 候选目的与关键差异 | 拒绝或暂缓原因 | 重新评估条件 |
| --- | --- | --- | --- |
| R-01 / D-01 多标签并发只读采集 | 在 Phase 1 允许多个次标签并发跑 `workbench_capture_api` | `WorkbenchTurnEventCollector` 共享 `evidence.sources`、`field_labels`、`step_counter` 等可变状态且单锁保护；并发需重构整套 collector 缓冲，复杂度高且增高 8GB 终端峰值内存 | Phase 1 上线后实测 3+ 源串行采集延迟成为真实瓶颈时再拆 per-tab 缓冲 |
| R-02 / D-02 模型自行从 `open_tabs` 挑标签 | 把同应用多个标签页交给规划模型猜选 | 违背“绝不静默取错页/错账号标签”原则；两个同应用标签常见为不同筛选/不同子系统页，模型猜错会导致无声算错数 | 不重新评估（硬安全边界） |
| R-03 / D-04 直接放宽 `TaskIntent.sources` 到 8 | 复用 `route="data"` 与 `execute_data` 处理 3+ 源 | `execute_data`、`TaskContract`、`verification.py` 与 `reconciliation.py` 全链路假设 1 源统计或 2 源一对一对账；强改会破坏已验证的正式核验契约，且 `Metric` 无法表达多表 `JOIN` | 不重新评估 |
| R-04 / D-04 把 `workbench_capture_*` 开放给 DeepAgent 自由循环 | 让模型直接调导航+采集+SQL 一步到位 | 绕过 Stage-2/3 双路核验、绕过截断 Schema 自动展开与 `NavigationEngine` 确认卡契约，回归自由 Agent Loop 的高幻觉与死循环风险 | 不重新评估 |

## 5. 详细设计

### 5.1 模块责任与关键不变量

- **核心模块职责**：
  - `browser_pool.py`（新增）：管理 `primary` + 有界 LRU 次标签槽位（`OrderedDict`）、配置漂移检测、空闲回收、异常槽位自愈与统一工具调用入口。
  - `tab_opening.py`（修改）：新增 `TabChoiceOption`、`TabChoiceTokenStore`，负责同应用多标签 `choose_tab` 一次性令牌签发与原子消费。
  - `navigation/{adapter,ask,engine}.py`（修改）：完成 `tab_id` 权限复核、事件/诊断透传与 `(origin, tab_id)` 隔离。
  - `task_planning.py` & `execution_contract.py`（修改）：新增 `TabReadPlan`、`route="multi_source"`、`NavigationTarget.tab_id/app_hint`，并在 `permitted_tools` 为 `multi_source` 计算阶段仅开放 `_COMPUTE_AND_DELIVER`。
  - `runtime_bridge.py`（修改）：接入 `_WorkbenchBrowserPool`、标签预检消歧、`_execute_guided_nav_stage(target_tab_id)`、`_run_multi_source_collection` 及 `_invoke_callable_flow` 次标签导航。
  - `datasets.py` & `verification.py`（修改）：白名单扩展可选 `source_app_name` / `source_menu_path`，输出 `sql_summaries`。
  - 前端 `src/genesis/workbench/`（修改）：发送精简 `open_tabs`、支持 `choose_tab` 选卡、`WorkbenchNavChoiceCard` 目标系统徽章、`verification.ts` 渲染 `sql_summaries`。
- **关键不变量**：
  - **I-P1-1（进程上限）**：单会话活跃浏览器 MCP 子进程数恒 `<= 1 + max_secondary_tabs`（默认 `<= 3`，硬上限 `5`）；异常或断开后 0 僵尸子进程。
  - **I-P1-2（锁无死锁）**：所有浏览器 I/O 仍由 `collector.browser_read_lock` 串行化；`read_tab_unlocked` 绝不重入申请该锁，调用前以断言/契约保证持锁。
  - **I-P1-3（每次调用再鉴权）**：池内复用次标签槽位不豁免鉴权；每次调用前必须校验 `check_runtime_access()`、`origins_for_tab(app_id, tab_id)` 与 `config_digest`。
  - **I-P1-4（会话决策零串台）**：`NavTokenStore` 别名/否决按 `(origin, tab_id)` 隔离；`NavMemoryStore` 按 `(owner_key, target_app_id, target_origin)` 隔离。
  - **I-P1-5（权限不外泄）**：`multi_source` 计算阶段 DeepAgent 仅获 `_COMPUTE_AND_DELIVER`（无浏览器写/采工具），输入仅含 `ds_*` Schema 元数据，不含原始业务行。
  - **I-P1-6（契约零回归）**：单源 `data`、双源 `compare`、`TaskContract` 与历史 `storage_version=2` 数据集 seal 100% 兼容。

### 5.2 关键类与函数设计

#### 5.2.1 关键类定义与说明

| 类名 / 所属模块 | 变更类型与可见范围 | 职责与边界 | 组合与依赖关系 |
| --- | --- | --- | --- |
| `browser_pool.BrowserPoolSlot` | 新增；内部 | 记录单个次标签 MCP 客户端、配置摘要与最近活跃时间戳 | 被 `WorkbenchBrowserPool` 持有 |
| `browser_pool.WorkbenchBrowserPool` | 新增；模块公开 | 替代原 `_WorkbenchBrowserRouter`；负责主/次标签路由、LRU 淘汰、空闲回收、故障摘除与锁边界 | 持有 `primary`、`OrderedDict[str, BrowserPoolSlot]`、注入 `collector` 与 `build_config` 工厂 |
| `tab_opening.TabChoiceOption` / `TabChoiceTokenStore` | 新增；模块公开 | 签发与消费一次性 `tab_token`（`choose_tab` 消歧卡），仅在服务端保存 `option_id -> tab_id` 权威映射 | 挂在 `_WorkbenchSessionEntry` 上（同 `NavTokenStore` 生命周期） |
| `task_planning.TabReadPlan` | 新增；模块公开 | 描述 `multi_source` 路由下单个目标标签的采集子计划（应用/标签提示、可选菜单路径、采集意图提示） | 被 `TaskIntent.tab_plans` 持有（2~4 项） |
| `navigation.ask.NavTokenStore` | 修改；模块公开 | 会话级导航令牌与别名/否决存储，增加 `(origin, tab_id)` 隔离键 | 被 `runtime_bridge` 与 `NavigationEngine` 消费 |

##### `WorkbenchBrowserPool`（`jiuwenswarm/genesis_workbench/browser_pool.py`）

- **类定义**：`class WorkbenchBrowserPool`（无基类；兼容原 `_WorkbenchBrowserRouter` 的 `primary`、`call_tool`、`close_secondary` 协议）。
- **构造与生命周期**：随 `_build_deep_agent` 创建并绑定到 `entry.browser_router`；会话结束、空闲回收或 `_close_agent` 时调用 `await close_all_secondary()`（`CancelScope(shield=True)` 内逐个 `disconnect(timeout=5)`）。

| 关键属性 | 类型与初始值 | 含义与约束 | 更新主体与时机 |
| --- | --- | --- | --- |
| `primary` | `BrowserMoveStdioClient` | 主标签固定连接，永不进入 LRU 淘汰 | 构造注入，只读 |
| `_slots` | `OrderedDict[str, BrowserPoolSlot]`（初始空） | 次标签连接池，key=`tab_id`，尾部为最近使用 | 仅在持有 `collector.browser_read_lock` 时读写 |
| `max_secondary_tabs` | `int`（默认 `2`，范围 `1..4`） | 次标签最大并发存活子进程数，由 `WORKPAL_MAX_SECONDARY_TABS` 解析 | 构造确定，只读 |
| `idle_ttl_s` | `float`（默认 `120.0`，范围 `30.0..600.0`） | 长回合内次标签槽位空闲淘汰阈值（回合终态由 `_release_browser_turn` 立即全释） | 构造确定，只读 |

| 关键方法签名 | 职责与调用条件 | 参数与返回值说明 | 异常与副作用 |
| --- | --- | --- | --- |
| `async def call_tool(self, tool_name: str, arguments: dict[str, Any], *, timeout: float = NO_TIMEOUT) -> Any` | DeepAgent 浏览器工具总入口（调用方**未持锁**） | `arguments` 可含 `tab_id`；返回 `McpToolResult` | 获取 `collector.browser_read_lock` → 鉴权 → 委派 `_call_unlocked`；错误封装为 `McpToolResult(isError=True)` |
| `async def read_tab_unlocked(self, tab_id: str, tool_name: str, args: dict[str, Any]) -> tuple[bool, str]` | 宿主读页/导航/采集入口，绑定为 `collector.read_secondary_browser`（调用方**必须已持 `browser_read_lock`**） | 校验 `tab_id` 授权与权限后按需懒连或复用槽位，返回 `(ok, raw_text)` | 权限缺失返回 `(False, json(TARGET_NOT_AUTHORIZED))`；连接失败/进程断开自动摘除槽位并返回规范错误 JSON |
| `async def _acquire_slot_unlocked(self, tab_id: str, app_id: str, origins: list[str]) -> BrowserPoolSlot` | 池内获取/建连核心方法（调用方已持锁） | 先 `evict_idle_unlocked()`；命中且 `config_digest` 一致则 `move_to_end` 复用；否则按需淘汰最久未用槽位后连接新客户端 | 连接超时或失败时清理半建客户端，不入池 |
| `async def evict_tab_unlocked(self, tab_id: str, *, reason: str = "") -> None` | 主动摘除单个坏槽位（`TAB_CLOSED` / `TARGET_ORIGIN_CHANGED` / `IDENTITY_CHANGED` / `config_digest` 漂移） | 从 `_slots` 移除并在 `CancelScope(shield=True)` 内 `disconnect(timeout=5)` | 记 `[workbench.diag] stage=browser_pool action=evict` |
| `async def evict_idle(self) -> int` | 供桥接层空闲巡检调用（获取锁后清理超时槽位） | 返回本次关闭槽位数 | 无业务副作用 |
| `async def close_all_secondary(self) -> None` | 替代 `close_secondary()`（保留 `close_secondary` 作为别名兼容）；关闭全部次标签槽位 | 在 `CancelScope(shield=True)` 中并发/顺序 `disconnect(timeout=5)` 并清空 `_slots` | 释放所有次标签 Node 子进程 |

##### `TabChoiceTokenStore`（`jiuwenswarm/genesis_workbench/tab_opening.py`）

- **类定义**：`class TabChoiceTokenStore`（镜像 `NavTokenStore` 安全模式，上限 `MAX_TOKENS = 16`，TTL `1800s`）。
- **核心数据结构**：
  - `TabChoiceOption(id: str, tab_id: str, app_id: str, app_name: str, title: str, url_path: str)`（`frozen=True`）
  - `ResolvedTabChoice(app_id: str, tab_id: str, app_name: str, title: str, original_prompt: str)`（`frozen=True`）
- **核心方法**：
  - `issue(*, session_id: str, turn_id: str, app_id: str, app_name: str, original_prompt: str, candidates: list[TabChoiceOption]) -> dict[str, Any] | None`：至少 2 个候选时签发一次性 `tab_token`（`wbtab_<24hex>`）并返回前端 `recovery` 对象（不下发原始完整含查询串 URL，仅下发脱敏 `url_path`）。
  - `consume(*, token: str, option_id: str, session_id: str) -> ResolvedTabChoice | None`：原子校验未消费、未过期、归属当前 `session_id`，消费后标为已用、写入 `self._session_pins[app_id] = selected.tab_id`，并返回服务端权威 `tab_id`。
  - `lookup_pinned_tab(self, app_id: str, live_open_tab_ids: set[str]) -> str | None`：查询本会话对该应用已选固定的 `tab_id`；若该 `tab_id` 已不在实时 `open_tabs` 中则自动清除并返回 `None`，确保同轮依次消歧多个多开应用（B 与 C）零死循环且绝不返回已关闭标签。

##### `TabReadPlan` & `TaskIntent` 扩展（`jiuwenswarm/genesis_workbench/task_planning.py`）

- `NavigationTarget` 新增可选字段：`tab_id: str | None = Field(default=None, pattern=r"^tab_[a-f0-9]{32}$")`、`app_hint: str | None = Field(default=None, max_length=80)`（均默认 `None`，单标签全兼容）。
- 新增 `TabReadPlan(StrictModel)`：
  - `alias: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,31}$")`（供下游 SQL 语义对齐的表别名，如 `orders` / `shipping` / `settlement`）
  - `tab_id: str | None = Field(default=None, pattern=r"^tab_[a-f0-9]{32}$")`（用户 `@标签` 或上下文明确时直接填）
  - `app_hint: str = Field(max_length=80)`（目标应用名或 `app_id`）
  - `menu_path: list[str] = Field(default_factory=list, max_length=5)`（可选；空表示当前页直接采集）
  - `target_hint: str = Field(default="", max_length=120)`
  - `goal_hint: str = Field(max_length=240)`（该标签要采集的业务实体与所需字段提示，供单标签 `select_tab_source` 轻选源）
  - `full_scope: bool = False`
- `TaskIntent` 扩展：
  - `route` 新增 `"multi_source"`；`Goal.kind` 同步新增 `"multi_source"`。
  - 新增 `tab_plans: list[TabReadPlan] = Field(default_factory=list, max_length=4)`。
  - **严格解析不变量**：
    - `route == "multi_source"` 时：`2 <= len(tab_plans) <= 4`、`sources == []`、`navigation is None`、`deferred_goals == []`、`len(goals) >= 1`（包含分析/交付引文，至少一条 `kind == "multi_source"`，允许附带 `chart`/`docx`/`xlsx`/`pptx` 交付意图）、`alias` 大小写不敏感去重且禁止 `sqlite_` 前缀；`TaskIntent.parse` 须将 `tab_plans[].app_hint` 与 `tab_plans[].menu_path` 的命中文段标入 `covered` 掩码，避免菜单名含「导出/统计」等词时误触 `_check_unaccounted_safety_invariants`；`interpret()` 对 `route == "multi_source"` 与 `staged_data` 一样跳过通用 `review` 调用。
    - 非 `multi_source` 路由时：`tab_plans` 必须为空，拒绝越界字段。
    - `TaskIntent.sources` 保持 `max_length=2` 不变。
    - `TaskIntent.gaps(evidence)` 在 `route == "multi_source"` 时须校验：所有目标源均已落盘、至少产出 1 份 `source_kind == "sql_query"` 的衍生结果（防止模型未跑 SQL 直接收口），且 `goals` 中显式请求的图表/文档交付项已满足；否则返回缺失项阻止静默通过。

#### 5.2.2 关键函数与工具门禁变更

| 函数 / 模块 | 完整签名与变更类型 | 职责与行为约束 |
| --- | --- | --- |
| `execution_contract.permitted_tools` | 保持签名不变；修改内部路由判断 | `route == "multi_source"` 时**仅开放** `_COMPUTE_AND_DELIVER`（按 `permissions` 过滤）与可选 `workbench_export_excel`（需 `export_excel` 权限）及 `search_workbench_knowledge`（若 `knowledge=True`）；**禁止开放** `_READ`、`_NAVIGATE`、`_ACTION`、`run_workbench_automation_skill` 与 `workbench_invoke_saved_flow`（采集已在宿主阶段完成）。 |
| `task_execution.collect_browser_source` | 新增异步公开函数 `(source: BrowserRead, collector: WorkbenchTurnEventCollector, api_choices: list[dict], *, dataset_name: str, source_app_name: str = "", source_menu_path: list[str] | None = None, timeout: float | None = None) -> dict[str, Any]` | 从 `execute_data` 抽离的单源纯采集原语（封装 `workbench_capture_api_dataset` / `workbench_capture_visible_table`、耗时/诊断日志与 `tool.start`/`tool.end`）；由 `execute_data` 与 `_run_multi_source_collection` 共用，避免重复采集代码。 |
| `task_planning.select_tab_source` | 新增异步公开函数 `(model: Any, plan: TabReadPlan, tab_context: dict[str, Any], *, diag_context: dict[str, str] | None = None) -> BrowserRead \| str` | 仅当目标页无法通过 L0 `ObservedRecipe` 或唯一对齐业务列表接口确定性选源时触发的单次轻量选源调用；返回校验过的 `BrowserRead`（`kind="api"` 或 `kind="dom"`）或澄清问题字符串，单标签至多 1 次 LLM 调用。 |
| `runtime_bridge._resolve_tab_for_plan` | 新增异步内部函数 `(plan: TabReadPlan, ...) -> tuple[str | None, str | None, dict[str, Any] | None]` | 按确定性优先级解析 `tab_id`（所有来自 `open_tabs` 的候选必先过 `_resolve_read_targets(..., require_current_catalog=True)` + origin 鉴权）：① 显式 `plan.tab_id`（须在 `read_target_tabs`）或 `tab_tokens.lookup_pinned_tab(app_id, live_open_tab_ids)`；② 经鉴权的 `open_tabs` 中唯一匹配的授权应用标签（自动并入 `read_target_tabs` 与 `read_targets`）；③ 同应用匹配 ≥2 个已鉴权标签 → 签发 `TabChoiceTokenStore` 返回 `choose_tab` 阻断；④ 匹配 0 个且 `guided_auto` 下属于 `open_app_targets` → 调现有 `_open_tab({"kind":"app","app_id":...}, new_tab=False, activate=False)` 后台拉起；否则返回 `TAB_UNAVAILABLE`。 |
| `runtime_bridge._execute_guided_nav_stage` | 修改：新增 `*, target_tab_id: str | None = None, target_app_id: str | None = None` | 统一按 `eff_tab_id = target_tab_id or context_tab_id` 解析 `eff_app_id`、`eff_origins`、`eff_origin` 与 `target_mem = _open_nav_memory(owner_key, eff_app_id)`；导航后刷新对应标签的画像与接口，不再写死主标签。 |
| `runtime_bridge._run_multi_source_collection` | 新增异步内部函数 `(intent: TaskIntent, ...) -> tuple[bool, list[dict[str, Any]]]` | 串行遍历 `intent.tab_plans`：解析标签 →（若 `menu_path` 非空）调 `_execute_guided_nav_stage(target_tab_id=...)` → 探测该标签接口与表格 → 按三阶轻选源（L0 `ObservedRecipe` → 唯一业务接口 0-LLM → `select_tab_source`）取得 `BrowserRead` → 调 `collect_browser_source` 落盘 `ds_*` → 产出脱敏 `collected_catalog` 供计算阶段使用。任一标签触发 `choose_tab` / `choose_menu` / `confirm_menu` / 澄清或致命错时立即中止并向用户呈现清晰阻断卡。 |
| `navigation.adapter.run_guided_navigation` | 保持既有参数，内部增强 | `_make_caller` 在 `use_secondary=True` 时先校验 `origins_for_tab(app_id, tab_id)`，在 `tool.start`/`tool.end` 事件附带 `tab_id`，在 `diag_context` 写入 `tab=effective_tab_id`。 |

### 5.3 接口定义与消息契约

#### 5.3.1 `/turn` 请求新增/启用字段（`runtime_bridge.py` & `workbenchApi.ts`）

| 字段 | 类型、必填与默认值 | 约束 | 语义与作用域 |
| --- | --- | --- | --- |
| `open_tabs` | `list[OpenTabMeta]`，可选，默认 `[]` | 最多 16 项；每项仅含 `tab_id`（`^tab_[a-f0-9]{32}$`）、`app_id`（非空且 `<=80`）、`title`（`<=120`）、`url`（可选，服务端仅取 origin 与脱敏 path） | 前端真实已打开工作台标签快照，用于无 `@` 时的确定性单标签复用与 `AMBIGUOUS_TAB` 检测；不含正文与接口列表 |
| `tab_choice` | `{token: str, option_id: str} \| None`，可选 | `token` 须匹配 `^wbtab_[a-f0-9]{24}$`，一次性消费 | 用户点击 `choose_tab` 卡片后的回传；服务端查 `TabChoiceTokenStore` 取出权威 `(app_id, tab_id)` 并注入本轮 `read_target_tabs` |

#### 5.3.2 `turn.incomplete` 新增 `choose_tab` 恢复契约（`WorkbenchTurnRecovery`）

```json
{
  "code": "WORKBENCH_PLAN_UNRESOLVED",
  "phase": "preflight",
  "detail_key": "workbenchPlan.ambiguousTab",
  "recoverable": true,
  "recovery": {
    "action": "choose_tab",
    "question_key": "workbenchPlan.ambiguousTab",
    "tab_token": "wbtab_0123456789abcdef01234567",
    "target_app_id": "app_erp",
    "target_app_name": "订单系统",
    "tab_options": [
      { "id": "topt_1", "app_id": "app_erp", "app_name": "订单系统", "title": "订单列表 - 华东区", "url_path": "/orders/east" },
      { "id": "topt_2", "app_id": "app_erp", "app_name": "订单系统", "title": "订单列表 - 华南区", "url_path": "/orders/south" }
    ],
    "original_prompt": "汇总订单系统和发货系统本月数据"
  }
}
```
注：Wire 协议不向前端暴露敏感查询串；`option_id` 到真实 `tab_id` 的映射仅存服务端 `TabChoiceTokenStore`，防止前端/不可信输入篡改 `tab_id`。

#### 5.3.3 `turn.done` 中 `verification.sql_summaries` 扩展（向后兼容可选字段）

当 `route == "multi_source"` 且至少生成 1 份 `source_kind == "sql_query"` 的结果数据集时，宿主在 `verification` 对象中追加可选字段 `sql_summaries`（最多 4 项，纳入 `receipt_digest` 签名）：

| 字段 | 类型与约束 | 语义 |
| --- | --- | --- |
| `dataset_id` | `str`（`^ds_[a-f0-9]{32}$`） | SQL 结果数据集 ID |
| `name` | `str`（`<=120`） | 结果表名称 |
| `total_records` | `int`（`>=0`） | 输出总行数 |
| `columns` | `list[str]`（`<=20`） | 输出列名（已脱敏） |
| `preview_rows` | `list[dict[str, str \| int \| float \| None]]`（`<=20` 行） | 宿主直接从落盘 `ds_*` 读取的脱敏预览行（每格截断 `<=120` 字符，零模型改写） |
| `source_notes` | `list[{app_name, menu_path?, captured_at, rows, coverage_status}]` | 各参与上游来源的名称、采集时间与覆盖状态，供用户核对口径与时效 |

前端 `verification.ts:verificationSummary` 在 `raw.status === 'observed'` 且存在非空 `raw.sql_summaries` 时，按宿主签名数据渲染汇总说明（含各系统来源条数、采集时间及 `partial`/`unknown` 覆盖警示），同时保留 `sources` 与 `facts` 展示。

#### 5.3.4 浏览器槽位规范错误码

| 错误码 | 触发来源 | 池处置 | 上层语义 |
| --- | --- | --- | --- |
| `TARGET_NOT_AUTHORIZED` | `origins_for_tab(app_id, tab_id)` 为空或 `tab_id` 未在 `read_target_tabs` | 若该 `tab_id` 在池中则立即摘除 | 拒绝访问，不自动重连 |
| `TAB_CLOSED` | `Target closed` / `BrokenPipeError` / `EOFError` / 客户端断开 / target resolver 404 | 立即摘除槽位并 `disconnect` | 提示用户目标标签已关闭，可重新打开或重试 |
| `TARGET_ORIGIN_CHANGED` | 工具返回 `WORKBENCH_PAGE_OUTSIDE_SCOPE` 或实时 origin 越界 | 立即摘除槽位并 `disconnect` | 提示目标标签已跳转至未授权域名 |
| `IDENTITY_CHANGED` | 工具返回 `WORKBENCH_IDENTITY_CHANGED` | 立即摘除槽位并 `disconnect` | 提示目标系统登录态变化，需重新核验 |

### 5.4 配置与能力控制

| 环境变量 | 默认值 | 允许范围 | 生效时机 |
| --- | --- | --- | --- |
| `WORKPAL_MAX_SECONDARY_TABS` | `2` | 整数 `[1, 4]`（越界钳位） | 创建 `WorkbenchBrowserPool` 时读取 |
| `WORKPAL_SECONDARY_IDLE_TTL_S` | `120` | 浮点 `[30.0, 600.0]`（秒） | 长回合内 `evict_idle` / `_acquire_slot_unlocked` 检查（回合终态立即全释） |

能力门控：`read_only` 模式下禁止通过 `_open_tab` 新开应用标签、禁止次标签自动菜单导航（若 `TabReadPlan.menu_path` 非空且当前不在目标页，返回 `navigationRequired` 并附 `target_tab_id` 提示用户手动切页或切换协同模式）；仅允许读取用户已打开且位于目标页的授权标签。

### 5.5 数据模型与事实归属

| 数据 | 语义与隔离范围 | 权威位置 | 创建、更新与释放 |
| --- | --- | --- | --- |
| `BrowserPoolSlot` | 次标签活跃 MCP 子进程与配置摘要；会话级 | `entry.browser_router._slots`（进程内存） | 按需创建；回合终态全释、LRU 淘汰、120s 长回合兜底空闲、故障摘除、会话关闭或断开时释放 |
| `TabChoiceTokenStore` | 一次性 `tab_token` 与 `option_id -> tab_id` 映射；会话级 | `entry.tab_tokens`（进程内存） | `AMBIGUOUS_TAB` 时签发；消费即失效、30m TTL 清理、会话关闭销毁 |
| `NavTokenStore` 别名/否决 | 按 `(normalize_origin(origin), tab_id)` 隔离的会话导航记忆 | `entry.nav_tokens`（进程内存） | 导航成功后写入；会话关闭销毁 |
| 数据集可选来源元信息 | `source_app_name: str \| None`（`<=80`，过 `sensitive_field` 过滤）、`source_menu_path: list[str] \| None`（`<=5`，逐段过 `sensitive_field` 过滤）；复用已有 `source_tab_id` 与 `created_at` | `entry.session_dir/datasets/<ds_id>/metadata.json`（含 seal） | `save_dataset` 写入；`_read_metadata` 白名单读取；旧数据集缺失时返回 `None`，完全兼容 |

### 5.6 状态机与生命周期（`BrowserPoolSlot`）

```mermaid
stateDiagram-v2
    [*] --> Connecting: acquire_slot(tab_id, app_id, origins)\n[已通过 origins_for_tab 鉴权]
    Connecting --> Active: connect 成功\n[入 _slots 尾部, 若满则先淘汰头部 LRU]
    Connecting --> [*]: connect 失败/超时\n[立即 disconnect 清理]
    Active --> Active: 同 tab_id 命中且 config_digest 一致\n[move_to_end, 更新 last_used_at]
    Active --> Evicting: 1) LRU 溢出\n2) 空闲超 idle_ttl_s\n3) config_digest 变化\n4) TAB_CLOSED/ORIGIN/IDENTITY 异常\n5) 鉴权撤销或会话关闭
    Evicting --> [*]: CancelScope(shield=True) disconnect(5s)\n从 _slots 移除
```

| 当前状态 | 触发条件与责任方 | 下一状态 | 副作用与并发语义 |
| --- | --- | --- | --- |
| 不存在 | `_acquire_slot_unlocked`（已持 `browser_read_lock`） | `Connecting → Active` | 若 `len(_slots) >= max_secondary_tabs`，先同步摘除最久未用头部槽位再建连 |
| `Active` | `config_digest` 变化（如 `exec_mode` 或 `origins` 变更） | `Evicting → Connecting` | 关闭旧权限进程，以新配置重建，绝不复用旧权限子进程 |
| `Active` | 工具调用出现断连 / 越域 / 身份漂移 | `Evicting → 终止` | 立即移除并 `disconnect`，向上返回规范错误码，不自动盲目重试 |
| `Active` | 回合取消（`CancelledError`）或 `turn.disconnected` | `Evicting → 终止` | `finally` 中在 `CancelScope(shield=True)` 内释放全部次标签槽位 |

### 5.7 正常执行流程（`route="multi_source"` A+B+C 联合分析）

1. **前置受理与标签视图构建**：前端发送 `user_prompt`、`context_tab_id`、`referenced_tabs`、`mentioned_apps`、精简 `open_tabs`（以及可选的 `tab_choice` / `nav_choice`）。服务端对 `open_tabs` 按 `_resolve_read_targets(..., require_current_catalog=True)` + origin 过滤，仅把授权应用的脱敏摘要（`app_id`/`app_name`/`title`/数量，不含原始查询串）注入 Stage-1 `context["open_tabs"]`。若携带 `tab_choice`，服务端原子消费 `TabChoiceTokenStore` 并把权威 `(app_id, tab_id)` 注入本轮 `referenced_tabs` 与 `read_target_tabs`。
2. **Stage 1 规划**：`interpret()` 结合 `tabs`、已鉴权 `open_tabs` 摘要与 `other_pages`，识别跨 2~4 个目标页的联合分析请求，输出 `route="multi_source"` 与 `tab_plans`（每项含 `alias`、`app_hint`、可选 `tab_id` / `menu_path`、`goal_hint`、`full_scope`），并跳过通用 `review`（由确定性 `TaskIntent.parse` 守卫不变量）。
3. **Stage 2 宿主串行多标签采集（`_run_multi_source_collection`）**：
   - 按 `tab_plans` 顺序逐标签执行（`stage_tracker.start("collecting", f"正在采集第 {i}/{n} 个系统：{app_name}")`）：
     a. **解析标签**：`_resolve_tab_for_plan` 命中唯一已开标签 / 遇 ≥2 同应用标签发 `choose_tab` 暂停 / 未开且在 `guided_auto` 时调 `_open_tab` 后台拉起。
     b. **可选菜单导航**：若 `plan.menu_path` 非空，调 `_execute_guided_nav_stage(NavigationTarget(...), target_tab_id=tab_id, target_app_id=app_id)`；若触发 `choose_menu` / `confirm_menu` 则暂停并返回带 `target_tab_id` 的确认卡。
     c. **页面探测与单源纯采集**：经 `collector.read_secondary_browser`（或主标签 `read_registered_browser`）调 `workbench_page_profile` + `workbench_list_apis`，按三阶轻选源（L0 `ObservedRecipe` → 唯一对齐业务列表接口 0-LLM → 单次轻量 `select_tab_source`）取得 `BrowserRead`，再调 `collect_browser_source` 落盘不可变 `ds_k`（写入 `source_tab_id`、`source_app_name`、`source_menu_path`）并登记至 `collector.evidence.sources`。
4. **Stage 3 只读 SQL 联合计算与交付**：
   - 将所有 `ds_1 .. ds_n` 的脱敏元数据目录（`alias`、`dataset_id`、`app_name`、`rows`、`columns`、`field_labels`、`coverage`、`created_at`）拼入计算上下文；`collector.evidence.intent` 保持 `route="multi_source"`。
   - DeepAgent 在 `permitted_tools` 仅开放 `_COMPUTE_AND_DELIVER`（+ 可选 Excel/知识库）的沙箱下运行，调用 `workbench_query_datasets`（底层 `_authorize_dataset_sources` 在 `runtime_bridge.py:1025-1068` 已原生支持主应用 + 最多 4 个次应用的跨源权限校验，与 `tab_plans <= 4` 完全对齐；SQLite 8 表引擎完成关联/分组/聚合），按需调用 `workbench_render_chart` / `workbench_generate_word_report` / `workbench_export_excel` / `workbench_deliver_file`。
5. **Stage 4 核验与终态呈现**：
   - `verification.py` 核验所有 `sources` 与 `results` 落盘 SHA-256 完整性，签发 `status="observed"`、`candidate=None` 与宿主生成的 `sql_summaries`（附各系统 `created_at` 与覆盖率）。
   - 前端呈现各系统采集来源、覆盖率提示、SQL 脱敏摘要与图表/文档下载卡。

### 5.8 异常、中断与重试处理

- **提交前失败（`AMBIGUOUS_TAB` / `choose_menu` / `confirm_menu` / 权限不足）**：在任何写副作用前以 `turn.incomplete(phase="preflight")` 暂停，附带一次性 `tab_token` 或 `nav_token` 恢复卡，零脏数据。
- **部分标签采集成功、后续标签失败（如 Tab C 关闭或菜单未找到）**：已落盘的 `ds_A`、`ds_B` 保留在会话目录且元数据不可变，本次回合不进入 SQL 计算阶段，以 `turn.incomplete` 明确告知哪个系统（如「系统 C」）及具体原因（`TAB_CLOSED` / `workbenchPlan.navigationBlocked`），避免拿残缺表静默算错数。
- **单源绑定或 SQL 执行超时 / 语法错**：`sql_query.py` 已有 5s 超时与只读 authorizer 保护，出错时返回清晰错误给计算阶段允许模型修正一次 SQL，超过迭代上限以 `WORKBENCH_ITERATION_LIMIT` 终止。
- **重复点击消歧卡 / 重放令牌**：`TabChoiceTokenStore.consume` 与 `NavTokenStore.consume` 原子标记 `consumed=True`，二次提交立即返回 `workbenchPlan.expired`。
- **取消或断连**：`finally` 在 `CancelScope(shield=True)` 内调用 `browser_router.close_all_secondary()`，保证所有次标签 Node MCP 子进程退出，且若中途挂起 `pending_tab_open` 则取消 future。

### 5.9 并发与一致性

- **进程拓扑**：单 `agent_server` 进程内，每个 `wb_session_id` 拥有独立 `_WorkbenchSessionEntry`（含独立 `WorkbenchBrowserPool`、`TabChoiceTokenStore`、`NavTokenStore`），回合级互斥（`entry.active_task` 禁止同会话并发跑两轮）。
- **锁归属与防死锁约定**：
  - `collector.browser_read_lock` 保护该会话对全部浏览器连接（`primary` + `_slots`）的串行访问与 `_slots` 变更。
  - **严格规则**：`WorkbenchBrowserPool.call_tool`（DeepAgent MCP 路径）负责 `async with browser_read_lock`；`read_tab_unlocked`（`navigation/adapter.py`、`workbench_toolset._read_browser`、`_invoke_callable_flow` 路径）由调用方持锁调用，内部检查 `browser_read_lock.locked()` 且绝不再次 `async with` 申请。
  - 空闲巡检 `evict_idle()` 使用非阻塞检查或获取 `browser_read_lock`（回合进行中跳过巡检，避免争抢锁）。
- **窗口说明**：多标签串行采集存在 A 与 B 之间数秒至数十秒的时间窗（非跨系统分布式事务快照），因此不声称跨系统强一致快照，而是通过 `sql_summaries[].source_notes[].captured_at` 如实披露各表采集时刻（延续总体架构 §5.4 透明原则）。

### 5.10 持久化与恢复

- `BrowserPoolSlot` 与 `TabChoiceTokenStore` 为纯进程内瞬态运行态，进程重启后自动清空，不落盘，无脏句柄遗留；用户重试旧令牌时明确提示 `expired` 重新发起。
- 采集到的 `ds_*` 数据集按既有 `datasets.py` `storage_version=2` 原子落盘加 `seal` 校验；新增可选 `source_app_name` / `source_menu_path` 写入 `metadata.json` 并纳入 `seal` 摘要，缺失时向下兼容。

### 5.11 专项设计：前端交互与混合源核验细节

- **前端 `choose_tab` 卡片与 `WorkbenchNavChoiceCard` 增强**：
  - 复用 `gwb-nav-choice` 样式族在 `WorkbenchAiDrawer.tsx` 渲染 `choose_tab` 选项芯片（显示 `title` + 次级灰字 `url_path`；键盘可聚焦、`role="group"`、`aria-label` 完整；无选项时隐藏卡片）。
  - `WorkbenchNavChoiceCard` 新增可选 `targetAppLabel?: string`：当 `recovery.target_tab_id && recovery.target_tab_id !== currentTabId` 时，在卡片顶部展示目标系统徽章（如「在「系统 B」确认菜单」），并在 `onSelect` / `onContinueManual` 恢复调用时保留 `mentionTabIds`（含 `target_tab_id`），避免二次请求丢失次标签上下文。
  - 双语同步 `zh.json` / `en.json`：`workbenchPlan.ambiguousTab`、`workbenchPlan.chooseTabHint`、`workbenchPlan.navOnTargetApp`、`workbenchVerification.sqlSummaryTitle`、`workbenchVerification.partialSourceWarning`。
- **混合源（含 JSP DOM 表）的 `multi_source` 核验边界**：
  - 在 `workbench_toolset.py` 新增只读属性 `can_deliver_multi_source_observed`：仅当 `evidence.intent.route == "multi_source"`、`not evidence.contract`、`not fatal_full_capture`、`bool(evidence.sources)`、`any(r.get("source_kind") == "sql_query" for r in evidence.results.values())`、且无 `CALCULATION_CONFLICT` 时为 `True`。
  - 在 `runtime_bridge.py` 的两处终态闸门（`L5016` `full_scope_unverified` 与 `L5058` `calculation_pending`）同步放行 `or collector.can_deliver_multi_source_observed`（遇真实采集报错 `fatal_full_capture` 或 `CALCULATION_CONFLICT` 仍严格阻断），使其进入 `evidence.evaluate()` 输出 `status="observed"` 与纳入 `receipt_digest` 的 `sql_summaries`；若任一上游 `coverage.status != "complete"`（含 JSP DOM 表），`sql_summaries[].source_notes` 强制标出该源 `coverage_status`，前端展示醒目复核提示条。

## 6. 影响面与实施设计

### 6.1 修改点与实施顺序

| 实施项 | 模块 / 文件或符号 | 修改内容与责任 | 必要前置 / 独立验证产物 |
| --- | --- | --- | --- |
| I-01 | `browser_pool.py`（新增）、`runtime_bridge.py`、`_build_deep_agent`、`_release_browser_turn` | 实现 `WorkbenchBrowserPool`（2 槽回合内 LRU、回合终态全释、120s 长回合兜底 TTL、`config_digest`、异常摘除、`call_tool` vs `read_tab_unlocked` 锁分层），替换 `_WorkbenchBrowserRouter` 与旧 `read_secondary` 闭包 | Electron `workbench_views.cjs` 多 lease 已代码核实；单测 MT-V-01/02/03 |
| I-02 | `tab_opening.py`、`runtime_bridge.py`、`useWorkbenchStore.ts`、`types.ts`、`WorkbenchAiDrawer.tsx`、`zh.json`/`en.json` | 新增 `TabChoiceTokenStore`；前端发送精简 `open_tabs` 与 `tab_choice`；实现 `choose_tab` 恢复卡与双语文案 | 依赖 I-01 接入后联调；单测 MT-V-04 |
| I-03 | `navigation/ask.py`、`navigation/adapter.py`、`navigation/engine.py`、`runtime_bridge.py`、`WorkbenchNavChoiceCard.tsx` | `NavTokenStore` `(origin, tab_id)` 隔离；`adapter` 每次调用鉴权与 `tab_id` 透传；`_execute_guided_nav_stage` 与 `_invoke_callable_flow` 支持任意 `tab_id`；前端徽章与 `mentionTabIds` 保留 | 依赖 I-01；单测 MT-V-05/06 |
| I-04 | `task_planning.py`、`task_execution.py`、`execution_contract.py`、`datasets.py` | 新增 `TabReadPlan`、`route="multi_source"`、`NavigationTarget.tab_id/app_hint`、`select_tab_source`；从 `execute_data` 抽离 `collect_browser_source`；`permitted_tools` 为 `multi_source` 仅开放 `_COMPUTE_AND_DELIVER`；`datasets.py` 白名单支持可选 `source_app_name`/`source_menu_path` | 独立单测 MT-V-07/10 |
| I-05 | `runtime_bridge.py`、`workbench_toolset.py`、`verification.py`、`verification.ts`、`WorkbenchAiDrawer.tsx` | 实现 `_resolve_tab_for_plan`、`_run_multi_source_collection`、`can_deliver_multi_source_observed`、`verification.sql_summaries` 与前端脱敏 SQL 摘要呈现 | 依赖 I-01~I-04；SSE 集成测试 MT-V-08/09 |

- **既有边界核对**：`TaskIntent.sources <= 2`、`execute_data`、`reconciliation.py`、`TaskContract` 与单标签 `data`/`staged_data`/`navigation`/`action`/`general` 均无破坏性改动；`NavTokenStore` 新增参数均有默认空串，既有 52 项导航单测无需改签名。

### 6.2 文档同步

- **spec**：本仓尚未为 `browser_pool` / `multi_source` 建独立 `S_*` spec，落地后视稳定度决定是否沉淀。
- **架构文档**：Phase 1 实施完成后更新 [跨系统多标签协同与助理委派架构设计](../../../../../docs/workpal/应用助理/跨系统多标签协同与助理委派架构设计_2026-12-25.md) §2/§6 基线状态，并在 `.agents/agent-docs/features/` 新增 `F_YYYYMMDD_HHMM_workbench-multitab-phase1.md` 记录实施与验证证据。
- **多语言**：同 PR 同步 `zh.json` / `en.json` 并运行 `npm run test:i18n-locales`。

## 7. 兼容与迁移

- **旧数据集**：缺失 `source_app_name` / `source_menu_path` 的历史 `storage_version=2` 数据集正常通过 `seal` 校验并按 `None` 读取。
- **旧前端 / 未发 `open_tabs` 客户端**：`open_tabs` 缺省为空列表，退化为仅识别显式 `referenced_tabs`，不破坏现有单标签和 `@标签` 流程；旧前端遇到不识别的 `recovery.action="choose_tab"` 时仍显示 `detail_key` 提示与「修改原始要求」。
- **旧 `NavTokenStore` 调用方**：`origin=""`、`tab_id=None` 作为默认作用域，100% 向后兼容。
- **回退边界**：Phase 1 无磁盘 Schema 不可逆迁移；环境变量 `WORKPAL_MAX_SECONDARY_TABS=1` 可瞬间降回单次标签进程预算，代码回滚无数据遗留。

## 8. 验证设计与通过条件

### 8.1 验证设计与通过条件

| 验证 ID | 场景 / 前置状态与输入 | 操作或验证入口 | 预期结果 / 通过条件 | 验证层级与环境 |
| --- | --- | --- | --- | --- |
| MT-V-01 | `max_secondary_tabs=2`，依次访问 Tab B → Tab C → Tab B → Tab D | `WorkbenchBrowserPool` 异步单测 | 访问 B→C→B 时 B 命中复用且 `connect` 仅 2 次；访问 D 时按 LRU 淘汰 C（而非 B），C 的 `disconnect` 被调用；存活槽位恒 `<= 2` | Python 异步单测 |
| MT-V-02 | 槽位空闲超 `idle_ttl_s`；`exec_mode` 或 `origins` 变更；槽位抛 `TAB_CLOSED` / `OUTSIDE_SCOPE` / `IDENTITY_CHANGED` | `WorkbenchBrowserPool` 单测（可控单调时钟 + 故障注入） | 超时槽位被 `evict_idle` 清理；配置变更触发 `config_digest` 重建旧槽断开；故障槽位立即摘除并返回规范错误码；取消/断开后 `disconnect` 全数调用无残留 | Python 异步单测 |
| MT-V-03 | `read_tab_unlocked` 在调用方已持 `browser_read_lock` 下按需懒连次标签；与 `call_tool` 交替调用 | 集成单测（真实 `asyncio.Lock`） | 无死锁；首次 `read_secondary_browser(tab_B, ...)` 自动建连而非返回 `None`；未授权 `tab_id` 拒返回 `TARGET_NOT_AUTHORIZED` | Python 异步单测 |
| MT-V-04 | 同应用 `app_erp` 打开 2 个标签页（及 B、C 两个应用均各开 2 个标签页），`open_tabs` 上报，用户未 `@标签`；以及伪造未授权 `app_id` 的 `open_tabs` | `/turn` SSE 端到端单测 | 未授权 `open_tabs` 被服务端鉴权过滤；首轮返回 `turn.incomplete(action="choose_tab", tab_token=...)` 且不下发敏感查询串；点选 B 后 `session_pins` 保留 B 并在消歧 C 时不循环重问 B；重放 `tab_token` 返回 `expired` | Python SSE + 前端单测 |
| MT-V-05 | 同会话对 Tab B（系统 B）执行 `NavigationEngine(tab_id=tab_B)`：含 `confirm_menu` → 转正 `NavMemoryStore(app_B)`，同时主标签 Tab A 存在同名菜单 | `NavTokenStore` + `runtime_bridge` SSE 端到端测试 | `tool.start`/`tool.end` 与诊断日志含 `tab_id=tab_B`；`NavTokenStore` 别名/否决不串台至 Tab A；记忆写入 `app_B` 命名空间不污染 `app_A`；前端卡显示「在系统 B 确认菜单」 | Python SSE + 前端单测 |
| MT-V-06 | 次标签 Tab B 上有已保存 `ObservedRecipe` 且当前在首页，主标签在 Tab A | `_invoke_callable_flow` 单元测试 | 自动以 `mode="unattended"` 在 Tab B 上执行指纹校验导航并采集返回 `ds_B`，不干扰 Tab A | Python 异步单测 |
| MT-V-07 | 规划解析：`multi_source`（3 源合法、1 源/5 源/重复 alias/`sqlite_` alias/非 `multi_source` 带 `tab_plans` 非法）及 `permitted_tools` | `TaskIntent.parse` + `permitted_tools` 纯函数单测 | 合法 2~4 源解析通过；所有越界均抛 `ValueError`；`permitted_tools(..., route="multi_source")` 仅含计算交付工具，不含任何浏览器采/写工具 | Python 单元测试 |
| MT-V-08 | A/B/C 三系统（A/B 为 API、C 为 JSP DOM 表）经 `route="multi_source"` 联合按订单号 SQL `JOIN` 聚合 | `/turn` SSE 端到端测试（Mock 3 个标签 + 真实 `sql_query.py` + 真实 `datasets.py`） | 宿主依次完成 3 标签导航与采集落盘 `ds_A`/`ds_B`/`ds_C`（含 `source_app_name`/`source_menu_path`）；SQLite 8 表引擎产出准确汇总；`turn.done` 携带 `status="observed"`、`candidate=None`、`sql_summaries`（含 C 表覆盖率警示与各表 `created_at`）；`verificationSummary` 前端断言渲染正确 | Python SSE + 前端 Node 契约验证 |
| MT-V-09 | A+B+C 中途 Tab C 触发 `TAB_CLOSED` 或 `navigationBlocked` | `/turn` SSE 端到端测试 | 不进入 SQL 计算阶段，不产出残缺结论，返回清晰失败原因（指出系统 C）；`ds_A`/`ds_B` 完整留存且无僵尸槽位 | Python SSE 端到端测试 |
| MT-V-10 | 回归：既有单源 `data`、双源 `compare`、`staged_data`、纯 `navigation`、旧 `storage_version=2` 数据集与 Electron `workbench_nav` 56 项夹具 | 既有全量回归套件 | 全部通过，0 回归 | Python + Node + 前端 `tsc --noEmit` |

## 9. 设计风险与已知限制

### 9.1 设计风险

| 风险 / 触发条件 | 对本次方案的影响 | 已有应对措施 | 核实或验证方式 |
| --- | --- | --- | --- |
| 3+ 标签串行采集耗时较长（每标签导航+选源+分页采集） | 用户等待时间增加 | ① 优先复用已保存 `ObservedRecipe`（L0 0-LLM）与唯一业务接口确定性选源（0-LLM）；② `stage_tracker` 实时逐系统播报进度（`1/3`、`2/3`、`3/3`）；③ `browser_pool` 消除回合内次标签进程重建开销 | 真机 3 系统联调测量耗时 |
| 规划模型将 2 源对账误路由为 `multi_source` 或反之 | 误走 `multi_source` 会失去 2 源 `reconciliation.py` 逐键逐值正式核验 | `_INSTRUCTIONS` 明确区分：「两系统逐笔对账/核对差异」优先走既有 `data + compare`；「3 系统联合分析」或「多系统跨表关联聚合/宽表拼接」走 `multi_source` | 规划单测 MT-V-07 |

### 9.2 已知设计限制

- **无跨步骤断点续跑票据（Phase 2 承接）**：Phase 1 中若 A 已采完而 B 触发 `choose_menu`，用户确认后将重跑整轮（但 A/B 的菜单确认记忆会被复用，减少二次询问）；完整跳过 A 重采的 `CrossTabResumeTicket` 在 Phase 2 实现。
- **无领域专助委派与跨域出境交集（Phase 3 承接）**：Phase 1 多源采集统一复用当前会话代理权限与通用单源绑定，不动态切换 B/C 的官方/个人专助；多系统出境交集策略在 Phase 3 落地。
- **非跨系统强一致快照**：A/B/C 串行采集存在数秒时间差，最终摘要通过披露各系统 `created_at` 保证口径透明。

## 10. 按日期记录的评审与设计修订

| 日期 | 评审人 / 确认方 | 评审或修订主题 | 结论 | 修改与依据 |
| --- | --- | --- | --- | --- |
| 2026-12-26 | 作者起草（待评审） | Phase 1 详细设计初稿 | 进入 `/design-review` 审查 | 依据代码基线核实起草 |
| 2026-12-26 | `/design-review` 代码核实修订（第 1–2 轮） | 修正 6 项实质架构/契约问题及第 2 轮全链路复审收口（3 项细节对齐） | 2 轮收敛，无已知阻塞性设计缺陷；待用户确认 Q-01 与整体方案批准后进入开发 | 第 1 轮：① 核实 `workbench_views.cjs` 租约按 `tabId` 独立维护且未释会报 `tab_busy`，收敛连接池为回合内 LRU + 回合终态全释；② 抽离 `collect_browser_source` + 三阶轻选源（`select_tab_source`），避免套用双路 `bind_data_intent`/`execute_data` 造成 6+ 次冗余 LLM；③ 明确 `open_tabs` 零信任鉴权与 `read_only` 路径；④ 明确 `multi_source` 跳过 `interpret` 通用 `review` 与引文 `covered` 掩码；⑤ `TabChoiceTokenStore` 增设 `session_pins` 避免多应用串行消歧死循环；⑥ 保持 `allow_text=False` 由宿主 `sql_summaries` 承接防数字幻觉。<br>第 2 轮：① 核实 `runtime_bridge.py:5016/5058` 双闸门（`full_scope_unverified` 与 `calculation_pending`）均须放行 `can_deliver_multi_source_observed`；② 补全 `TaskIntent.gaps()` 对 `multi_source` 必须产出 `sql_query` 与满足交付目标的缺口校验；③ 核实 `_authorize_dataset_sources` 原生支持主+4 次应用，并清理前文残留的 `180s`/`bind_data_intent`/`I-06`/frontmatter 遗漏 `task_execution.py` 等一致性细节 |
| 2026-12-26 | 用户确认 | Phase 1 设计方案与 Q-01 确认 | 批准并启动按设计开发 | 用户确认严格按本设计开发，流转至 `designs/active/`（`status: in-development`） |

## 11. 参考与交接

- 总体架构路线图：[跨系统多标签协同与助理委派架构设计](../../../../../docs/workpal/应用助理/跨系统多标签协同与助理委派架构设计_2026-12-25.md)
- 关联设计：`D-20261209-1528-workbench-universal-multitab-and-atomic-tools`、`D-20261224-0905-workbench-menu-navigation-engine`（已归档 `shipped`）
- 开发交接：待 `/design-review` 收口并经用户确认（含待决项 Q-01）后，按 §6.1 `I-01 → I-05` 顺序实施。
- 关联实施归档：尚无。
