---
type: D
id: D-20261224-0905-workbench-menu-navigation-engine
title: 应用助手菜单导航引擎设计方案
slug: workbench-menu-navigation-engine
status: shipped
stage: archive
author: caoshouling
author_email: 1046757614@qq.com
reviewers: []
created: 2026-12-24
updated: 2026-12-25
approved-date: 2026-12-24
archived-date: 2026-12-25
domain: tooling
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/channels/desktop/electron, jiuwenswarm/channels/web/frontend]
tags: [workbench, navigation, menu, llm, vision, memory]
scope: 应用助手（Workbench）按菜单路径打开目标页面的感知、交互、验证、决策、确认与记忆；不含取数逻辑
related: [D-20261209-1528-workbench-universal-multitab-and-atomic-tools, D-20261207-2255-workbench-skill-runtime-unification, D-20261220-0810-workbench-web-workflows]
files:
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/task_planning.py
  - jiuwenswarm/genesis_workbench/observed_recipes.py
  - jiuwenswarm/genesis_workbench/vision_ocr.py
  - jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchAiDrawer.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/useWorkbenchStore.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/types.ts
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
---

# 应用助手菜单导航引擎设计方案

## 1. 设计定位与阅读说明

本文解决应用助手"按菜单路径打开目标页面"在老旧/模板化系统上失败（`WORKBENCH_PLAN_UNRESOLVED / workbenchPlan.navigationBlocked`）的问题，并把导航抽成可独立维护的引擎。阅读顺序：§2 问题与证据 → §4 总体方案与决策 → §5 详细设计 → §8 验证。取数逻辑（`staged_data` 之后）不在范围内。实际实施归档到 features，不回填本文。

本文为已交付归档的设计基线（`stage: archive` / `status: shipped`），保留开发前目标方案与决策依据；实际实施、验证证据、复查记录与后续遗留均归档于 `F_20261224_1106_workbench-menu-navigation-engine`。

## 2. 背景、目标与范围

### 2.1 背景与问题

**触发场景**：会话 `wb_abc65a04…` 在 JSP 管理系统上要求打开「云视频预约 → 云视频预约待审核」，回合以 `NOT_A_NAVIGATION_MENU` 终止，界面提示"请手动打开页面后继续"。

**已证实事实**

| 事实 | 依据 |
| --- | --- |
| 浏览器连接、规划均正常；失败发生在导航工具，46ms 即返回 | 会话时间线与 `browser_mcp_window`（startup → cdp-connected → target-resolved → mcp-ready），`stage=planning` 8766ms |
| L2 大模型纠错只看到 2 个候选并返回 `no_match` | 日志 `l2_heal_navigation status=no_match avail=2` |
| 根因是写死的容器白名单漏掉侧栏 | 真实浏览器复现：把用户 JSP 菜单放进 `div.sidebar-wrapper > ul.metismenu`，调用真实 `navigateMenu`，得到 `NOT_A_NAVIGATION_MENU` 且 `available_menus=["视频任务","后台管理"]`（与线上 `avail=2` 一致） |
| 容器命中后仍有第二层问题 | 对照夹具（外包 `<aside>`）：点击使子菜单展开，但返回 `NAVIGATION_NO_EFFECT`（jQuery 手风琴无 `aria-expanded`） |
| 静态链接捷径永远命中不了 | `listVisibleLinks` 返回字段 `label`，`_run_guided_navigation` 读取 `text`；且只列可见链接，折叠菜单内的真实 href 被排除（读代码确认） |
| 现有测试无法发现选择器未命中 | `tests/electron/target_mcp_wrapper_policy.test.cjs` 的导航用例使用手写假 DOM，`querySelectorAll` 对任何选择器都返回容器 |
| 现有 LLM 修复会静默改写目标页 | `repair_navigation_path` 提示词示例把"证明申请统计"映射到"证明申请"，且结果自动采用 |
| 标签黑名单为子串匹配 | `MENU_UNSAFE_ACTION_RE` 含 `审批|通过|确认|保存|pay`，"待审批""已通过"类菜单会被拒绝 |
| 现有写请求检测只认 `DELETE/PUT/PATCH`，`POST` 视为读 | wrapper 的 `NAV_WRITE_HTTP_METHODS`，且 networkRing 把 POST 列表接口当作可采集的列表 API；老系统常以 POST 查询 |
| networkRing 在主框架导航时按目标清空，`nav_start_seq` 为全局序号 | wrapper 的 `framenavigated` 处理；整页刷新（MPA）后仍可用 `seq` 过滤新接口 |
| 页面视觉识别有既有策略开关 | `vision_ocr._page_vision_caller` 读取 `WORKPAL_PAGE_VISION`（`local` 默认，仅回环地址模型；`configured`/`enterprise`；其他值即 `VISION_DISABLED`），页面截图不故障转移到其他目的地 |
| wrapper 只管理宿主分配的页面，不接管新开窗口 | `allowedPagesById` 由宿主传入的目标集合构成；无 `context.on('page')` 接管逻辑 |
| 沉淀的 recipe 保存的是解析后的菜单路径 | `observed_recipes` 以 `active_menu_path`（来自 `resolved_menu_path`）保存；recipe 回放调用导航且不传 `planner_model` |
| 技能回放里的 `navigate` 按 URL 执行，与菜单引擎无耦合 | `genesis_automation/mcp_executor.py` |

**推断（未在真实站点核验）**：用户线上页面 DOM 与复现夹具结构一致。夹具由用户提供的菜单片段构造，侧栏外层容器类名取自典型 Bootstrap 管理模板。

### 2.2 目标与关键场景

| 场景 / 触发条件 | 当前行为 | 目标行为 / 可观察变化 |
| --- | --- | --- |
| 模板化 JSP 菜单（非 `nav/aside/.el-menu` 容器） | `NOT_A_NAVIGATION_MENU`，要求手动打开 | 自动展开并打开目标页，到达验证后继续 |
| 折叠父菜单下的叶子 | 叶子不可见，静态链接捷径失效 | 先展开再点击；点不了时兜底直达 |
| 整页刷新（MPA）导航 | 点击后上下文销毁被吞成通用错误 | 视为导航成功，等待加载并验证 |
| 菜单在 frameset/iframe 内 | 只看主页面 | 按 frame 搜索与点击，验证看 frame URL |
| 用户说法与菜单名不同（语义近似） | LLM 自动改写目标，可能取错页 | 先打开后确认；用户确认后记住，同一说法只问一次 |
| "待审核 / 已审核"等仅差对比词的菜单 | 可能被模糊匹配到另一个 | 永不自动，阻塞选择 |
| 页面确实没有该菜单（无权限） | 笼统提示手动打开 | 如实报告 `NOT_PRESENT` 并展示现有菜单 |
| 沉淀流程/定时回放 | 复用同一导航函数，无模型 | 保证零确认、零 LLM；找不到就明确失败 |

### 2.3 本次范围与非目标

- 本次包含：导航引擎（感知、交互、验证、安全内核、策略阶梯、置信分级、确认卡、用户确认记忆、recipe 指纹、诊断）；`_run_guided_navigation` 的引擎薄壳；真实 DOM 夹具回归套件；前端 `choose_menu`/`confirm_menu` 卡片及 zh/en 文案。开发阶段不保留旧引擎与旧导航工具兼容（见 D-09）。
- 本次不包含：取数、核验、`staged_data` 流程；技能回放中按 URL 的 `navigate` 步骤；A2UI 渲染接入（协议保持中立，另立"通用询问卡"专题）；设置页的记忆管理界面；canvas/图片地图/Flash/ActiveX 菜单；自动接管 `window.open` 新窗口；等待用户确认期间保持回合挂起（见 §9.2）。

### 2.4 术语

- **候选**：scan 产出的可点击元素记录，带稳定 `candidate_id`。
- **指纹**：叶子 href 路径 + 祖先标签链 + 元素角色，用于记忆与回放的漂移检测。
- **对比词**：区分页面语义的词（待/已/未、全部/我的、统计/明细/列表等），目标与候选的差异落在其中时禁止自动匹配。
- **交互 / 无人值守**：引擎的两种运行模式，前者允许询问用户和调用模型，后者只允许精确或指纹命中。

## 3. 设计约束、假设与待决问题

- 已确认约束与依赖：
  - 二开隔离：新代码放独立目录，上游文件只留薄插槽（AGENTS.md）。
  - `_run_guided_navigation` 返回契约 `(ok, reason, meta)`，`meta` 含 `nav_start_seq`、`url`、`resolved_menu_path`，以及 `collector.evidence.navigation_via_spa_click`（决定 `can_compile_skill`）必须保持并如实设置。
  - 新增浏览器工具必须登记到：wrapper 的工具清单（`WORKBENCH_READ_ONLY_TOOLS` 仅放只读的 scan/verify/shot；`WORKBENCH_SCOPED_ONLY_TOOLS` 放全部）、工具 schema 与 `handleCustomTool` 分发、Python 侧 `_INTERNAL_BROWSER_TOOLS` 与 `_TOOL_FRIENDLY_LABELS`。`read_only` 策略下 `act` 因不在只读清单而不可用；`unrestricted` 策略下受限工具不暴露（与旧导航工具一致）；旧 `workbench_navigate_menu` 工具已移除。
  - Web 展示文案走 `react-i18next` 并同步 `zh.json`/`en.json`；跨边界错误携带 `detail_key`。
  - 配置沿用 `WORKPAL_*` 环境变量约定（既有 `WORKPAL_PAGE_VISION`）。
  - 取数逻辑与核验链路不改。
- 关键假设：
  - 线上页面 DOM 与复现夹具一致（§2.1 推断）。核实方式：M1 内在用户环境用只读脚本导出该页侧栏结构（仅标签与标签名，不含数据）做一次比对；真实站点上下文由 M1 夹具与用户复现提供。
  - 记忆存储沿用 `ObservedRecipeStore` 的目录与加锁约定（`workbench_skills/` 下按 owner×app 命名空间）。
  - scan 的 `frame` 标识与 `workbench_frame_snapshot` 的 `frame_id` 可对齐。核实方式：M1 spike（I-00）。不一致时 scan 自建标识并在 act 时校验页面代次。
  - CDP `Fetch` 拦截与现有 networkRing（`Network` 域监听）可共存。核实方式：I-00 spike，用夹具验证拦截 PUT 不影响接口采集。不成立则退回事后检测并在设计中降级 D-08。
- 待决问题：
  - 评审人尚未指定；用户已对确认项表示无异议并授权按最佳实践决策，但**未形成正式评审批准**。
  - 黑名单拆分、POST 写动词启发式、视觉数据外发口径属安全策略变更，需评审人复核（影响 M1 安全内核与 M4）。
  - I-00 spike 的结论可能使 D-08 降级为事后检测；不影响其余设计。

## 4. 总体方案与设计取舍

### 4.1 方案概览

把导航拆成**浏览器原语**与 **Python 决策编排**两部分。浏览器侧只提供看（scan）、做（act）、验（verify）、守（safety），不含"选哪个"的决策，也不调用模型。Python 侧按策略阶梯决策、分级确认、记忆；LLM/VLM 只在这一层。`_run_guided_navigation` 保留签名，变为调用引擎的薄壳；旧实现与旧导航工具已删除。

```mermaid
flowchart LR
    RB["runtime_bridge._run_guided_navigation<br/>(薄壳, 签名不变)"] --> E["navigation.engine<br/>状态机 + 预算 + 模式"]
    E --> ST["strategies: exact / structural / memory / llm / vision"]
    E --> PO["policy: 置信分级 + 对比词"]
    E --> ME["memory: 用户确认的映射"]
    E --> AS["ask: choose_menu / confirm_menu"]
    E -- "workbench_nav_scan / act / verify / shot (MCP)" --> W["target_mcp_wrapper.cjs<br/>仅注册与分发"]
    W --> N["workbench_nav/*.cjs<br/>scan · act · verify · safety"]
    AS -- "turn.blocked.recovery" --> FE["WorkbenchAiDrawer 卡片"]
```

箭头含义：实线为调用；标注 MCP 的为 Python 经 wrapper 调浏览器原语；`recovery` 为 SSE 帧下行。

### 4.2 关键决策

#### D-01 感知以标签为锚，去掉容器白名单

- 选择与依据：在整页（含折叠项、同源 iframe、open shadow root）按标签找可点元素，用排除区（form/dialog/input/正文表格）和结构排序消歧。依据：已证实根因是白名单漏容器（§2.1）。
- 代价与成立条件：同名元素更多，需要消歧与歧义上报；成立条件是目标标签来自用户请求且做归一化精确匹配。
- 相关候选：R-01、R-02。

#### D-02 最小偏离人类操作

- 选择与依据：优先真实交互（逐级展开再点击）；`href` 直达仅在元素存在但不可点击时兜底，且按 frame 处理。依据：老系统有框架页、Referer 校验、点击前脚本，直接 `goto` 会跳出框架壳或绕过脚本。`target=_blank` 的同源 `a[href]`，因 wrapper 无法接管新窗口，改为在当前页以 href 打开（属兜底路径，`navigation_via_spa_click=false`）。
- 代价：多一步展开与等待；成立条件是交互效果检测可靠（多信号）。
- 相关候选：R-03。

#### D-03 LLM 负责语义映射，不负责感知；只返回候选 ID

- 选择与依据：感知缺口靠 scan 修复；LLM 循环只做语义/消歧，输入为标签与层级，输出必须是候选 ID，越权丢弃。依据：本次已证明输入缺失时 LLM 无能为力。
- 代价：多一套候选序列化与校验；预算限定 ≤3 轮、≤30s、候选 ≤120。
- 相关候选：R-04。

#### D-04 到达验证分级，且验证不被记忆绕过

- 选择与依据：自己点击的 `<a href>` 目标 URL 一致为强信号；active/展开状态、标题/面包屑为辅助；信号不足降级为确认，矛盾则失败。依据：老系统常缺标题和面包屑，不能要求信号齐全；放开感知后错页风险上升，验证是数据准确的闸门。

#### D-05 置信分级与对比词规则

- 选择与依据：A 自动 / B 自动并披露 / C 先开后确认 / D 阻塞选择（§5.11）。对比词差异一律 D。依据：待审核与已审核列结构几乎相同，只能靠名称区分；确认频率须可控。
- 代价：部分原先自动放行的语义近似场景多一次点击；以"每个（应用×说法）至多问一次"限制。
- 相关候选：R-08。

#### D-06 记忆只记用户确认的决定，只省"问"不省"验"

- 选择与依据：只写入用户点"是"或在选择卡中选定，且该回合取数核验成功的映射；使用时仍做指纹校验与到达验证；漂移降级重新问。依据：避免模型猜测自我强化，错误面限定为用户自己的决定。
- 代价：新增小型存储与失效规则。
- 相关候选：R-05。

#### D-07 无人值守模式只允许 A 级

- 选择与依据：回放/定时/技能调用不弹卡、不调用 LLM/VLM、不做语义猜测；失败即明确失败。依据：保证"沉淀的流程零确认"与"数据准确"同时成立。

#### D-08 安全内核与策略解耦；写请求事前拦截的范围与现有口径一致

- 选择与依据：同源/排除区/预算对所有策略统一生效。导航窗口内通过 CDP Fetch **事前拒绝 `DELETE/PUT/PATCH`**（与现有 `NAV_WRITE_HTTP_METHODS` 一致）；`POST` 保持现状放行并计数记录，因为老系统常以 POST 查询、列表接口常为 POST，整体拦截会破坏后续取数。对 `POST` 额外应用**路径写动词启发式**：路径按分隔符与驼峰切分后，命中 `save/delete/del/remove/update/submit/approve/insert/create/add/edit` 等词元的请求事前拒绝；该启发式只用于导航窗口，命中即按 `UNSAFE_WRITE_BLOCKED` 失败（安全失败，不影响已有数据）。
- 标签黑名单拆为"操作动词"（提交/删除/驳回/作废/支付，命中即拒）与"歧义词"（审批/通过/确认/保存）；歧义词在菜单树项上放行，由上面的事前拦截与到达验证兜底。
- 代价：路径启发式可能误伤个别 `addXxxList` 一类的读接口，表现为导航失败而不是错数据；成立条件是 Fetch 拦截可用（I-00 spike）。
- 确认依据：安全策略变更，待评审人复核（§3 待决）。
- 相关候选：R-09。

#### D-09 唯一新引擎，不保留旧路径与灰度开关

- 选择与依据：开发阶段统一采用新引擎与 `workbench_nav_*` 原语；删除旧的 `workbench_navigate_menu` 工具、wrapper 内的 `navigateMenu` 实现与 `_run_guided_navigation` 旧实现，不保留 `WORKPAL_NAV_ENGINE` 开关、legacy 或 shadow 路径。依据：需求方确认当前为开发阶段，不提供兼容层，减少双路径维护与误用；真实站点验证通过夹具与后续集成验收完成。
- 代价：无法以环境变量回退到旧实现；需要保证新引擎回归与契约测试覆盖。
- 相关候选：R-07。

### 4.3 替代方案与排除理由

| 候选 / 关联决策 | 候选目的与关键差异 | 拒绝或暂缓原因 | 重新评估条件 |
| --- | --- | --- | --- |
| R-01 / D-01 | 继续补类名选择器（`[class*=menu]`、`.metismenu` 等） | 打地鼠，类名子串还会引入误点；无法覆盖自研后台 | 无 |
| R-02 / D-01 | 用无障碍快照（`browser_snapshot`）作为唯一感知 | 不包含 `display:none` 的折叠子项与 href，且点击经通用 `browser_click` 绕过菜单安全规则 | I-00 中可作为 scan 的补充信号评估 |
| R-03 / D-02 | href 直达作为首选 | 框架页/Referer/脚本风险 | 仅作为兜底保留 |
| R-04 / D-03 | 让 LLM 直接生成选择器或坐标点击 | 无法被安全内核约束，不可审计 | 无 |
| R-05 / D-06 | 全自动学习（含模型猜测、跨应用泛化） | 错误自我强化，错页静默放行；收益不抵风险 | 有长期线上数据证明准确率后再议 |
| R-06 / 范围 | 直接用 A2UI 渲染确认卡 | A2UI 属主聊天通道，动作回到 `chat.send`；工作台是独立 SSE 链路，接入成本高于收益 | 通用询问卡专题落地时 |
| R-07 / D-09 | 引擎全部写在 JS（wrapper 同进程） | LLM、记忆、确认卡都在 Python，跨语言来回复杂；JS 单测难覆盖决策 | 无 |
| R-08 / D-05 | 所有语义近似都先确认 | 频繁打扰；对用户说法与菜单名一致的主流场景无价值 | 无 |
| R-09 / D-08 | 导航窗口内拦截所有非 GET | 破坏老系统的 POST 查询与取数所依赖的列表接口 | 无 |

## 5. 详细设计

### 5.1 模块责任与关键不变量

| 模块 | 责任 | 不承担 |
| --- | --- | --- |
| `jiuwenswarm/channels/desktop/electron/workbench_nav/` | scan、act、verify、shot、safety；纯浏览器原语 | 选哪个、问不问、记不记 |
| `jiuwenswarm/genesis_workbench/navigation/` | 状态机、策略、置信分级、对比词、确认载荷、记忆、诊断 | 直接操作 DOM |
| `target_mcp_wrapper.cjs` | 注册 `workbench_nav_*` 工具并分发 | 导航逻辑；旧 `workbench_navigate_menu` 已移除 |
| `runtime_bridge.py` | `_run_guided_navigation` 薄壳；recovery 帧透传 | 导航决策 |
| 前端 | 渲染 `choose_menu`/`confirm_menu`；回传选择 | 匹配与决策 |

关键不变量：

- **I-1** 返回契约不变：`(ok, reason, meta)`，`nav_start_seq` 在第一次交互前记录；`navigation_via_spa_click` 点击导航为真、`goto` 兜底为假。
- **I-2** 模型输出只接受候选 ID；越权丢弃。
- **I-3** 无人值守下永不弹卡、永不调用模型、永不做语义猜测。
- **I-4** 记忆命中不跳过指纹校验与到达验证。
- **I-5** 取数入口、核验、`staged_data` 流程不因本设计改变；`POST` 查询在导航窗口内不被整体拦截。
- **I-6** 给模型与诊断的内容不含业务数据、cookie、含敏感键的 query、PII 标签。
- **I-7** 导航只经 `workbench_nav_*` 原语与 Python 引擎完成，不保留旧导航引擎与旧工具兼容路径。

### 5.2 关键类与函数设计

#### 5.2.1 关键类

| 类名 / 所属模块 | 变更类型与可见范围 | 职责与边界 | 组合关系 |
| --- | --- | --- | --- |
| `NavigationEngine` / `genesis_workbench/navigation/engine.py` | 新增 / 公开 | 状态机、预算、模式；按策略阶梯编排 | 组合 `Strategy` 列表、`ConfidencePolicy`、`NavMemory`、`BrowserPrimitives` |
| `Strategy`（Protocol）/ `navigation/strategies/base.py` | 新增 / 公开 | `propose(ctx) -> list[Proposal]`；不执行动作 | 实现：`ExactStrategy`、`StructuralStrategy`、`MemoryStrategy`、`LlmStrategy`、`VisionStrategy` |
| `ConfidencePolicy` / `navigation/policy.py` | 新增 / 公开 | 给 Proposal 定级 A/B/C/D；对比词判定 | 纯函数，无 I/O |
| `NavMemory` / `navigation/memory.py` | 新增 / 公开 | 读写用户确认映射；漂移/否决/过期 | 复用 `ObservedRecipeStore` 的锁与原子写约定 |
| `BrowserPrimitives` / `navigation/primitives.py` | 新增 / 内部 | 封装 `read_registered_browser` 对 `workbench_nav_*` 的调用与超时 | 注入 `collector` |

#### 5.2.2 关键函数

| 函数 / 所属模块 | 签名与变更 | 职责与调用方 | 约束 |
| --- | --- | --- | --- |
| `runtime_bridge._run_guided_navigation` | 签名不变；薄壳直接调用导航引擎 | 三个调用点：规划后导航、recipe 回放、重试路径 | recipe 回放显式 `mode=unattended` |
| `task_planning.repair_navigation_path` | 修改 | 由 `LlmStrategy` 调用；改为接收完整候选并返回候选 ID | 语义近似结果不得自动采用，交 `ConfidencePolicy` |
| `workbench_nav.scan(page, opts)` | 新增（JS） | 返回候选树与 `stats` | 只读；按 frame 执行；节点上限 3000、候选上限 200、单 frame ≤1.5s |
| `workbench_nav.act(page, step, safety)` | 新增（JS） | 单步：展开 / 点击 / 悬停 / 兜底直达一个候选 | 点击前后过安全内核；窗口内按 D-08 拦截；检测新开页并上报 |
| `workbench_nav.verify(page, expected)` | 新增（JS） | 返回 `landing_signals` 与 `contradictions` | 无副作用 |
| `workbench_nav.shot(page, clip?)` | 新增（JS） | 仅供 S4：视口截图，可选导航区带裁剪 | 不支持整页；密码类输入遮罩沿用 |

`act` 为单步原语，引擎循环"scan → 选下一级 → act → 观察效果"，而不是一次传整条路径。这样 DOM 变化后每一步都重新感知，决策仍留在 Python。

### 5.3 接口定义与消息契约

**MCP 工具（草案）**

| 工具 | 调用方 | 输入与成功结果 | 失败语义 |
| --- | --- | --- | --- |
| `workbench_nav_scan` | `BrowserPrimitives` | `{query?, include_collapsed=true}` → `{generation, candidates[], stats}` | `{error}`；`stats` 始终返回以便诊断 |
| `workbench_nav_act` | 同上 | `{generation, candidate_id, via: click\|hover\|goto, expect_list_api?}` → `{ok, url, nav_start_seq, effect, opened_new_page?}` | 候选已过期返回 `STALE_SCAN`；`unsafe_effect:true` 表示不可恢复 |
| `workbench_nav_verify` | 同上 | `{expected:{href_path?, labels[], known_href_paths[]}}` → `{signals[], contradictions[]}` | 无副作用 |
| `workbench_nav_shot` | `VisionStrategy` | `{clip?}` → `{data_url}` | 受 `WORKPAL_PAGE_VISION` 约束的调用在 Python 侧完成；此工具只截图 |

**候选字段（草案）**

| 字段 | 类型与默认 | 约束 | 语义 |
| --- | --- | --- | --- |
| `id` | string，必填 | 单次 scan（`generation`）内唯一 | 候选稳定引用 |
| `label` | string | ≤40，过 PII/secret 过滤 | 可见文本首行 |
| `kind` | `link\|toggle\|unknown` | | `toggle` = `javascript:`/`#`/空 href/有隐藏子列表 |
| `path` | string[] | | 祖先菜单标签链 |
| `visible` / `collapsed_by` | bool / id? | | 折叠项带所属父候选 |
| `active` | bool | | 具备 active/selected/current 等状态 |
| `href_path` | string? | 仅同源，剔除含敏感键的 query | 用于指纹与验证 |
| `frame` | string | | 所在 frame 标识 |
| `region` | `sidebar\|top\|other` | | 结构推断，仅用于排序 |

**`recovery` 新增动作**（经 `turn.blocked.recovery`）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `action` | `choose_menu \| confirm_menu` | 旧前端不识别时只显示既有"修改原始要求"按钮 |
| `question_key` | string | i18n key |
| `options[]` | `{id, label, path[]}` | `confirm_menu` 为单个已打开页面 |
| `original_prompt` | string | 沿用 |
| `nav_token` | string | 服务端签发的一次性令牌，绑定会话、回合与候选集；回传时校验 |

用户选择后以 `nav_choice: {token, option_id}` 随重跑请求回传；服务端按令牌取回候选，不信任前端传入的标签。选择视为用户明确授权，将所选标签并入 `allowed_labels`。

### 5.4 配置与能力控制

| 配置 | 默认 | 说明 |
| --- | --- | --- |
| `WORKPAL_NAV_LLM` | `1` | `0` 时只用 S0–S2 与人工 |
| `WORKPAL_NAV_MEMORY` | `1` | `0` 时不读不写记忆 |
| `WORKPAL_PAGE_VISION` | 既有，默认 `local` | S4 完全沿用：经 `vision_ocr._page_vision_caller`，策略为 `VISION_DISABLED` 或无可用端点时静默跳过 S4；不新增视觉开关 |

### 5.5 数据模型与事实归属

| 数据 | 语义与隔离范围 | 权威位置 | 创建、更新与释放 |
| --- | --- | --- | --- |
| 导航记忆记录 | 键 `(owner × app_id × origin × 归一化说法)`；值 `resolved_path`、`fingerprint`、`confirmed_by=user`、`ok_count`、`last_ok_at`、`rejected[]` | `workbench_skills/nav_memory/<namespace>/memory.json`（与 recipe 同目录约定，文件锁 + 原子写） | 用户确认且取数核验成功后转正；否决删除；90 天未命中清理；每应用上限 |
| Recipe 的 `nav_fingerprint` | 随 recipe 保存，随 recipe 生命周期 | `ObservedRecipe`（新增可选字段，旧数据缺省为空） | 保存 recipe 时写入 |
| 待定映射 | 本回合内存中；取数核验成功才落盘 | 内存 | 回合结束释放 |
| 诊断 | 计数与分类，不含业务数据 | `<root>/logs/agent/`（`[workbench.diag]`） | 日志轮转 |

### 5.6 状态机与生命周期

| 当前状态 | 触发条件与主体 | 下一状态 | 写入 / 事件 | 非法或重复操作 |
| --- | --- | --- | --- | --- |
| `scanning` | 进入导航 | `resolving` | scan 事件 | scan 失败 → `failed(PERCEPTION_EMPTY)` |
| `resolving` | 策略产出 Proposal；`ConfidencePolicy` 定级 | A/B → `acting`；C → `acting`（标记待确认）；D → `asking` | 诊断记录 tier | 预算耗尽 → `failed` |
| `acting` | `act` 返回 | `verifying`（叶子）/ `scanning`（中间级，重新感知） | `tool.start/end` | `unsafe_effect` → 终止 |
| `verifying` | 信号评估 | 通过 → `done`；C 级或信号不足 → `confirming`；矛盾 → `failed(LANDING_MISMATCH)`；未到达 → `resolving`（下一轮或下一策略） | | |
| `confirming` / `asking` | 发出 `recovery` 并结束本回合 | 终态（等待用户） | `turn.blocked` | 用户回传后重跑，携带 `nav_choice` |
| `done` / `failed` | | 终态 | 记忆写入仅在取数核验成功后 | |

无人值守下 `asking`、`confirming` 不可达，直接 `failed`。

### 5.7 正常执行流程

1. `_run_guided_navigation` 直接调用导航引擎，并在第一次交互前记录 `nav_start_seq`。
2. 引擎 scan 得到候选树；S0 精确匹配沿路径逐级展开并点击；未命中依次 S1、S2。
3. 仍未解决且模式为交互：S3（有界 LLM 循环）；候选为空且视觉可用：S4。
4. 每次叶子 act 后 verify；通过则返回 `ok` 与 `resolved_menu_path`，recipe 沉淀 `nav_fingerprint`。
5. C/D 级发出 `recovery`，本回合结束；用户选择后带 `nav_choice` 重跑，直接走 S0 并跳过确认。
6. 取数核验成功后，将用户确认的映射写入记忆。

### 5.8 异常、中断与重试处理

| 失败类别 | 含义 | 判定与结果 |
| --- | --- | --- |
| `NOT_PRESENT` | 页面上确实没有（可能无权限） | scan 识别到成簇的同构兄弟菜单结构（≥3 项）且无标签匹配；展示当前可见菜单，如实说明 |
| `PERCEPTION_EMPTY` | 无法判断有没有 | 未识别到可信的菜单结构（候选过少/无结构）；**不得声称"不存在"**；视觉可用且交互模式则 S4，否则退回手动路径并记录诊断 |
| `AMBIGUOUS` | 多个同名且无法消歧 | D 级选择卡 |
| `LANDING_MISMATCH` | 到达但与预期矛盾 | 停止，不取数 |
| `UNSAFE` / `UNSAFE_WRITE_BLOCKED` | 命中安全内核 | 沿用现有 `unsafe_effect` 处理 |
| `NEW_PAGE_OPENED` | 点击经 `window.open` 在新窗口打开，wrapper 无法接管 | 报告并转人工路径，文案说明"页面在新窗口打开"；`a[href][target=_blank]` 同源时已按 D-02 在当前页打开，不会出现 |
| `FINGERPRINT_DRIFT` | 记忆或 recipe 指纹对不上 | 交互：降级重新问；无人值守：失败 |

- 提交前失败（scan 失败）：无副作用。
- 部分成功（已展开父菜单但叶子失败）：展开是只读 UI 状态，不补偿；下一轮从当前状态重新 scan。
- 超时：以 `deadline` 与步数共同限制；超时返回 `NAVIGATION_BUDGET_EXCEEDED`，不重试。总预算：S0–S2 ≤30s；启用 S3 时总计 ≤45s。
- 点击后整页刷新：视为导航成功信号，等待 `load` 再验证，不报错。
- 弹出对话框（`alert/confirm/beforeunload`）：宿主默认拒绝，不替用户确认，按 `UNSAFE` 处理。
- 取消：回合取消时中止循环，已展开的菜单不回收。
- 重复请求：同一 `nav_token` 只可使用一次；重复回传返回既有结果或拒绝。

### 5.9 并发与一致性

- 同一标签页的导航串行：沿用 `collector.browser_read_lock`。
- scan 的 `generation` 在每次页面变化后递增；`act` 携带 `generation`，过期返回 `STALE_SCAN`，由引擎重新 scan。
- 记忆写入用文件锁与原子写；同键并发以后写覆盖并累计 `ok_count`，不会产生半写。
- `nav_token` 一次性且绑定会话/回合，防止前端回传被篡改或跨会话重放。

### 5.10 持久化与恢复

- 记忆与 recipe 指纹落盘；待定映射不落盘，进程崩溃只丢失未确认的决定。
- 旧 recipe 无 `nav_fingerprint` 时回放退化为按 `menu_path` 精确匹配（现状），不报错。
- MPA 整页刷新会清空 networkRing 的目标环；引擎以第一次交互前记录的全局 `nav_start_seq` 取新接口，行为与现状一致。

### 5.11 按需专项设计

**置信分级与确认策略**

| 级别 | 来源 | 动作 |
| --- | --- | --- |
| A 自动 | 归一化相等；记忆命中且指纹完好 | 直接导航，验证通过即继续（记忆命中在回执披露） |
| B 自动并披露 | 词形包含、唯一、无对比词差异 | 继续；回执注明"实际使用页面" |
| C 先开后确认 | LLM/VLM 的语义近似，首次出现 | 先打开并验证，再发 `confirm_menu`；用户点"是"才继续取数 |
| D 阻塞选择 | 歧义、对比词冲突、验证信号不足、候选多 | 不导航，发 `choose_menu` |

- 同一回合至多一张卡；同会话内确认过的说法不再询问。
- 对比词集合可配置，初始含：待/已/未、全部/我的/本部门、统计/明细/列表/汇总、本月/本年/历史、数字与年份。目标与候选的差异词若在集合内，一律 D。
- 用户点"不是，换一个"：写入 `rejected` 并删除对应记忆；后续不再提议该映射。
- 确认后的重跑沿用现有"继续执行"的整回合重跑机制，会重新连接与规划（现状约 15 秒）；本期接受，见 §9.2。

**记忆规则**

| 动作 | 规则 |
| --- | --- |
| 写入 | 仅用户点"是"或在选择卡选定，且本回合取数核验成功；模型自行选择的映射永不写入 |
| 使用 | 指纹完好且到达验证通过才按 A 级自动 |
| 漂移 | 候选缺失或指纹变化 → 交互降级为 C/D；无人值守失败 |
| 连续失败 | 连续 2 次到达验证失败删除 |
| 过期 | 90 天未命中清理；每应用条目上限 |

**LLM 有界循环（S3）**：观察（候选树，标签与层级）→ 决策（候选 ID 路径、置信度）→ 宿主校验并 act → verify；≤3 轮、≤30s、候选 ≤120。只含导航工具，不含取数工具。

**视觉兜底（S4）**：仅候选为空或全不匹配、交互模式时启用；通过 `vision_ocr._page_vision_caller` 调用，受 `WORKPAL_PAGE_VISION` 约束（默认仅本机回环模型、不故障转移）；截图经 `workbench_nav_shot`，优先裁剪导航区带，不使用整页截图；模型只给目标文字/大致位置，宿主 `elementFromPoint` 映射回候选并过安全内核；无人值守永不启用。

**安全与授权边界**：安全内核对所有策略统一生效：同源与 `allowedOrigins`（含每个 frame）；排除区；导航窗口内按 D-08 事前拦截；预算。给模型的输入过 PII/secret 过滤；诊断只记计数与分类。

**可观测性**：`[workbench.diag]` 增加 `strategy`、`tier`、候选数（总/可见/折叠/按区域）、`frames`、`rounds`、`failure_class`、`landing_signals`、`memory`（hit/miss/drift）、`post_during_nav`、`ms`。用于判断各策略命中占比、确认卡触发率、记忆命中率与 `PERCEPTION_EMPTY` 占比，决定是否收缩或加强 S3/S4。

## 6. 影响面与实施设计

### 6.1 修改点与实施顺序

| 实施项 | 模块 / 文件或符号 | 修改内容与责任 | 必要前置 / 独立验证产物 |
| --- | --- | --- | --- |
| I-00 | spike | 核实：Fetch 拦截与 networkRing 共存；scan 与 `frame_id` 对齐；`a[target=_blank]` 的处理 | 无；产出对 D-08、5.3 的确认或降级结论 |
| I-01 | `tests/electron/workbench_nav/` | 真实 DOM 夹具套件（Playwright，本机已装浏览器），首个夹具为用户 JSP 片段 | 无；产出 V-01/V-02 |
| I-02 | `channels/desktop/electron/workbench_nav/` | scan/act/verify/shot/safety 原语 | I-00、I-01 |
| I-03 | `target_mcp_wrapper.cjs` 与 `runtime_bridge._INTERNAL_BROWSER_TOOLS`/`_TOOL_FRIENDLY_LABELS` | 注册 `workbench_nav_*`，只读/受限清单与分发；`package.json` 的 `check` 脚本纳入新文件 | I-02 |
| I-04 | `genesis_workbench/navigation/` | 引擎、精确与结构化策略、`BrowserPrimitives`、诊断 | I-03 |
| I-05 | `runtime_bridge._run_guided_navigation` | 薄壳 + 契约保持；recipe 回放标 `unattended`；删除旧引擎与旧工具 | I-04 |
| I-06 | `navigation/policy.py` + 前端卡片 | 置信分级、对比词、`choose_menu`/`confirm_menu`、`nav_token`、zh/en | I-04 |
| I-07 | `navigation/memory.py` + `observed_recipes.py` | 记忆存储与规则；recipe 增加可选 `nav_fingerprint` | I-06 |
| I-08 | `navigation/strategies/llm.py` + `task_planning.repair_navigation_path` | 候选 ID 协议的有界循环；v2 下不再自动采用语义近似 | I-06 |
| I-09 | `navigation/strategies/vision.py` + `workbench_nav_shot` | 视觉兜底，经 `_page_vision_caller` | I-08 |

里程碑：M1 = I-00–I-05（解决当前问题，可单独发版）；M2 = I-06；M3 = I-07；M4 = I-08–I-09。

### 6.2 文档同步

- spec：导航引擎契约（工具、候选字段、`recovery` 新动作、失败分类）稳定后新增 S 文档；本设计不预建。
- 架构 / 模块约定：`channels/desktop/electron` 与 `genesis_workbench` 的 AGENTS 如有导航相关描述需同步，实施时核对。
- 其他入口：前端 `zh.json`/`en.json`；二开隔离约定无需变更。

## 7. 兼容与迁移

- 影响对象：已存 recipe、既有导航调用点。旧工具 `workbench_navigate_menu` 与旧导航实现已删除，不保留兼容路径。
- 处理策略：导航统一走新引擎；recipe 新字段可选，旧数据缺失字段时按现状回放；旧前端不识别新 `recovery.action` 时仍显示既有"修改原始要求"。
- 必要步骤：上线前以夹具与真实站点集成验收覆盖新引擎行为（不再提供开关灰度）。
- 回退边界：仅可通过代码回滚恢复旧实现；记忆文件可整体删除，不影响 recipe。

## 8. 验证设计与通过条件

### 8.1 验证设计与通过条件

| 验证 ID | 场景 / 前置状态与输入 | 操作或验证入口 | 预期结果 / 通过条件 | 验证层级与环境 |
| --- | --- | --- | --- | --- |
| NAV-V-01 | 用户 JSP 菜单 + `sidebar-wrapper/metismenu`，目标「云视频预约 → 云视频预约待审核」 | 夹具套件调用引擎 | 展开并到达 `/cloudvideoappointlist`，`ok=true`，`resolved_menu_path` 正确 | 真实浏览器夹具 |
| NAV-V-02 | 同菜单外包 `<aside>`（对照） | 同上 | 同样成功；jQuery 展开按多信号判为有效果 | 真实浏览器夹具 |
| NAV-V-03 | 叶子位于折叠 `ul` | 夹具 | 先展开再点击；点不了时 `href` 兜底成功且 `navigation_via_spa_click=false` | 真实浏览器夹具 |
| NAV-V-04 | 点击叶子导致整页刷新 | 夹具 | 不报通用失败，验证通过 | 真实浏览器夹具 |
| NAV-V-05 | frameset 菜单在左 frame、内容在右 frame | 夹具 | 在正确 frame 点击；验证看 frame URL；不跳出框架壳 | 真实浏览器夹具 |
| NAV-V-06 | 悬停展开菜单；`a[target=_blank]`；`window.open`；懒加载子树；`confirm()` 弹窗 | 夹具 | 悬停展开成功；`target=_blank` 在当前页以 href 打开；`window.open` 报 `NEW_PAGE_OPENED`；等待子项出现；弹窗被拒绝并按 `UNSAFE` 终止 | 真实浏览器夹具 |
| NAV-V-07 | 菜单"待审批""已通过""确认单"；操作"删除记录"；点击触发 `PUT`、`POST /saveXxx`、`POST /listXxx` | 夹具与单测 | 前三者可导航；"删除记录"被拒；`PUT` 与写动词 `POST` 被拒（`UNSAFE_WRITE_BLOCKED`）；`POST /listXxx` 放行且 networkRing 仍可采集 | 夹具 + 单测 |
| NAV-V-08 | ElementUI / AntD / Layui 夹具 | 夹具 | 不退化，均成功 | 真实浏览器夹具 |
| NAV-V-09 | 同名歧义；页面有成簇菜单但无此标签；页面无可识别菜单结构 | 夹具 + 单测 | 分别产出 `AMBIGUOUS` 选择卡 / `NOT_PRESENT` 并展示现有菜单 / `PERCEPTION_EMPTY` 且不声称"不存在" | 夹具 + 单测 |
| NAV-V-10 | 目标"云视频预约待审核"，候选仅有"云视频预约已审核"；"证明申请统计"→"证明申请" | `ConfidencePolicy` 单测 | 一律 D 级，不自动 | 纯函数单测 |
| NAV-V-11 | 语义近似首次出现 | 引擎 + 夹具 | 先打开、验证后发 `confirm_menu`；点"是"才继续；回执注明实际页面 | 集成 |
| NAV-V-12 | 记忆命中；指纹完好 / 变化 / 用户否决 / 连续失败 / 过期 | 单测 + 夹具 | 完好则 A 级；变化降级；否决后不再提议；失败与过期按规则删除 | 单测 + 夹具 |
| NAV-V-13 | `unattended` 模式遇到语义不同名 / 指纹漂移 | 单测 | 不弹卡、不调用模型、返回明确失败类别 | 单测 |
| NAV-V-14 | recipe 回放（含旧 recipe 无指纹） | 集成 | 新 recipe 精确/指纹命中零确认；旧 recipe 行为与现状一致 | 集成 |
| NAV-V-15 | LLM 循环给出越权 ID / 超预算 | 单测 | 丢弃越权；预算耗尽返回失败；候选与 prompt 不含 PII/敏感 query | 单测 |
| NAV-V-16 | 契约保持 | 回归 | `(ok, reason, meta)`、`nav_start_seq`、`navigation_via_spa_click`、`can_compile_skill` 与取数入口行为不变；MPA 刷新后可采集到新接口 | 回归 + 集成 |
| NAV-V-17 | 旧引擎与旧工具已删除 | 回归 | wrapper 不再注册 `workbench_navigate_menu`，无 legacy/shadow 分支；导航默认走新引擎，既有导航用例改用 `workbench_nav_*` 通过 | 回归 |
| NAV-V-18 | 前端卡片 | 前端测试 | `choose_menu`/`confirm_menu` 渲染、i18n 键 zh/en 对称、旧前端忽略未知动作 | 前端单测 |
| NAV-V-19 | 折叠 href 的静态路径 | 单测 | 候选匹配可命中折叠项的 href（`label` 字段正确使用） | 单测 |
| NAV-V-20 | 不保留 shadow 灰度 | — | 开发阶段取消 legacy/shadow 开关，由夹具与真实站点集成验证覆盖 | — |
| NAV-V-21 | `WORKPAL_PAGE_VISION` 为禁用值或无本机端点 | 单测 | S4 被静默跳过并进入人工路径，不发起任何外发请求 | 单测 |

验证准备：夹具使用 `page.route` 对 `https://app.example.test/**` 返回静态 HTML，不依赖外网；浏览器取本机已安装的 Chromium 或 Edge，不下载。

## 9. 设计风险与已知限制

### 9.1 设计风险

| 风险 / 触发条件 | 对本次方案的影响 | 已有应对措施 | 核实或验证方式 |
| --- | --- | --- | --- |
| 线上 DOM 与夹具不一致 | 根因推断部分失效 | M1 内做一次只读侧栏结构比对；夹具与真实站点集成验证 | §3 假设 |
| 放开感知后误点同名元素 | 错页风险上升 | 排除区、歧义上报、到达验证、对比词、事前拦截 | NAV-V-07/09/10 |
| CDP Fetch 拦截与 networkRing 冲突或拖慢页面 | D-08 事前拦截不可用 | I-00 spike；不可用则退回事后检测并降级 D-08 | I-00、NAV-V-07 |
| POST 写动词启发式误伤读接口 | 个别导航失败（安全失败） | 仅作用于导航窗口；失败分类明确；诊断计数 | NAV-V-07 |
| 视觉截图含业务数据 | 数据外发 | 复用 `WORKPAL_PAGE_VISION`（默认仅本机，不故障转移），只截视口/导航区带，无人值守禁用 | NAV-V-21 |
| 引擎替换影响技能编译 | `can_compile_skill` 判断变化 | I-1 如实设置 `navigation_via_spa_click` | NAV-V-16 |
| 记忆错误累积 | 同一错误决定被重复使用 | 只学用户确认、取数核验后转正、漂移降级、否决即删 | NAV-V-12 |

### 9.2 已知设计限制

- 不覆盖 canvas/图片地图/Flash/ActiveX/Applet 菜单与跨域 frame；`window.open` 新窗口不自动接管。这类页面走人工路径。
- 目标是"要么到达，要么准确说明原因并让用户一键选"，不承诺全自动。
- 不保证记忆的决定在所有语境下正确；以指纹、验证和一键否决限定影响面。
- 用户确认后通过整回合重跑继续，约增加一次连接与规划耗时；后续可通过回合挂起或规划结果复用优化，本期不做。
- 路径写动词启发式是启发式，不是写操作的完备判定；它与排除区、对比词、到达验证共同降低风险。

## 10. 按日期记录的评审与设计修订

| 日期 | 评审人 / 确认方 | 评审或修订主题 | 结论 | 修改与依据 |
| --- | --- | --- | --- | --- |
| 2026-12-24 | 需求提出人（会话用户） | 方案方向、独立模块、确认策略、记忆、视觉兜底 | 对待确认项无异议，授权按最佳实践决策；**非正式评审批准** | 据此采用 §4.2 的决策；黑名单拆分与视觉数据外发仍待评审人复核 |
| 2026-12-24 | 作者自查（无评审人） | 对照代码核实后的修订 | 修正三处与现状不符的设计 | ① D-08：原"拦截所有非 GET"与现有口径冲突（POST 视为读，老系统用 POST 查询），改为拦截 DELETE/PUT/PATCH 并对 POST 做路径写动词启发式；② 视觉开关已核实为 `WORKPAL_PAGE_VISION`，S4 改走 `_page_vision_caller`；③ wrapper 无法接管新窗口，改为 `target=_blank` 当前页打开 + `NEW_PAGE_OPENED`；另：I-00 spike、`NOT_PRESENT` 与 `PERCEPTION_EMPTY` 的判定规则 |
| 2026-12-24 | 需求提出人（会话用户） | 兼容策略调整 | 开发阶段不保留 legacy/shadow 兼容，代码保持干净 | D-09 改为唯一新引擎：删除 `WORKPAL_NAV_ENGINE` 开关、legacy/shadow 路径、旧引擎、`workbench_navigate_menu` 工具与 wrapper `navigateMenu`；相关测试迁移到 `workbench_nav_*` |
| 2026-12-25 | 需求提出人（会话用户） | 设计状态收口归档 | 确认进入 `shipped` 并由 `active/` 归档至 `archive/` | M1–M4 及配套通用化演进已落地，实际实现、测试证据与真实站点验收遗留归档至 `F_20261224_1106_workbench-menu-navigation-engine` |

## 11. 参考与交接

- 关联设计：D-20261209-1528-workbench-universal-multitab-and-atomic-tools、D-20261207-2255-workbench-skill-runtime-unification、D-20261220-0810-workbench-web-workflows。已检索这些设计，未发现关于菜单导航的既有决定，本设计作为独立新决定。
- 开发交接：已确认范围见 §2.3；关键决策 D-01–D-09；验收场景 NAV-V-01–V-21。
- 关联实施归档：`F_20261224_1106_workbench-menu-navigation-engine`。
