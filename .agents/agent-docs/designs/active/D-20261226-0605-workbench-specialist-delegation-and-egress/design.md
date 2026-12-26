---
type: D
files: []
id: D-20261226-0605-workbench-specialist-delegation-and-egress
title: 应用助手跨系统协同 Phase 3：领域专用助理受限委派与企业出境策略完整交集设计
status: approved
stage: active
created: 2026-12-26
updated: 2026-12-26
author: caoshouling
author_email: 1046757614@qq.com
reviewers:
  - caoshouling
domain: genesis_workbench
modules:
  - jiuwenswarm/genesis_workbench
  - jiuwenswarm/genesis_workbench/assistants
  - jiuwenswarm/genesis_models
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench
tags:
  - workbench
  - multi-tab
  - delegation
  - specialist-assistant
  - egress-policy
  - security
related:
  - D-20261226-0340-workbench-multitab-pool-and-multisource
  - D-20261226-0518-workbench-crosstab-fill-and-resume
  - D-20261224-0905-workbench-menu-navigation-engine
supersedes: []
superseded_by: null
---

# 应用助手跨系统协同 Phase 3：领域专用助理受限委派与企业出境策略完整交集设计

## 1. 背景与定位

在跨系统多标签协同路线图（[跨系统多标签协同与助理委派架构设计](../../../../../docs/workpal/%E5%BA%94%E7%94%A8%E5%8A%A9%E7%90%86/%E8%B7%A8%E7%B3%BB%E7%BB%9F%E5%A4%9A%E6%A0%87%E7%AD%BE%E5%8D%8F%E5%90%8C%E4%B8%8E%E5%8A%A9%E7%90%86%E5%A7%94%E6%B4%BE%E6%9E%B6%E6%9E%84%E8%AE%BE%E8%AE%A1_2026-12-25.md)）中：

- **Phase 1**（[D-20261226-0340-workbench-multitab-pool-and-multisource](../../active/D-20261226-0340-workbench-multitab-pool-and-multisource/design.md)）已打通 N 槽位 `WorkbenchBrowserPool`、全链路 `tab_id` 隔离、`MultiSourceContext` 串行采集与多源 SQL 关联（含 0 行空关联自动诊断提示）。
- **Phase 2**（[D-20261226-0518-workbench-crosstab-fill-and-resume](../../active/D-20261226-0518-workbench-crosstab-fill-and-resume/design.md)）已打通跨标签表单预填（`target_tab_id` + 宿主权威 `fill_guard` + `CrossTabResumeTicket` 断点续跑 + `check_cross_app_write_boundary` 企业→个人应用写入阻断）。

当前系统在跨系统编排中仍存在三项关键缺口，属于 **Phase 3** 的收口目标：

1. **目标系统专用助理未接入跨标签执行链**：用户从系统 A 发起跨系统任务（访问系统 B/C）时，当前仅由主控 A 的通用能力直接执行 L0/L1 菜单导航与采集，未按 [resolver.py](../../../../../jiuwenswarm/genesis_workbench/assistants/resolver.py) 解析目标系统 B/C 的官方强制/默认/个人专用助理；一旦系统 B 配置了企业强制绑定（`selection == "forced"`）或拥有领域专用 Prompt/Skill/MCP，主控可能绕过企业治理策略，也无法利用 B 系统的领域知识完成复杂页面操作。
2. **缺少单层受限的页签任务委派沙箱**：既有 [delegate_sandbox.py](../../../../../jiuwenswarm/genesis_workbench/assistants/delegate_sandbox.py)（P6.4 `ReadOnlyDelegateSandbox`）是面向**主任务完成后零权限排版/复核**的离线投影沙箱（禁止 `browser.*`/`mcp.*`/`read_dataset`，上限 4 步 / 30s），不能直接承担跨标签的页面导航、数据采集与表单探测任务；同时绝不能为了支持跨标签任务而放宽 P6.4 沙箱的零权限不变量。
3. **跨系统出境策略尚未在整条推理链上取交集**：当前 `classify_model_egress_zone`（[catalog.py](../../../../../jiuwenswarm/genesis_models/catalog.py)）与 `validate_delegate_model_egress`（[delegate_sandbox.py](../../../../../jiuwenswarm/genesis_workbench/assistants/delegate_sandbox.py)）仅用于助手装配目录与 P6.4 扩展运行，尚未接入 `runtime_bridge.py` 的模型选择与跨标签编排全链路（包括 `select_tab_source`、导航 S3 LLM / S4 视觉 VLM、Spoke 推理、以及 Hub 下游汇总）。如果系统 A 允许外网模型，而系统 B 禁止数据出境（`allow_external_transfer = false`），系统 B 的截图、接口 Schema 或采集结果若经任何外网模型处理，将造成企业数据出境漏洞。

本文给出 Phase 3 的代码级详细设计，坚持 **Hub-and-Spoke（一主多从）**、**控制面与数据面分离**、**最小必要抽象、复用既有 `assistants/` 与 `WorkbenchBrowserPool` 基础设施** 的工程原则。

---

## 2. 目标、范围与非目标

### 2.1 目标

1. **三层执行阶梯（`Forced Check → L0 → L1 → L2`）与强制助理治理**：对跨系统任务中的每个目标页签先通过 `resolve_assistant_context()` 完成确定性绑定解析；存在阻断项（`blockers`）时 Fail-Closed；存在企业强制专用助理（`selection == "forced"`）时严禁绕过；无强制且能走 L0/L1 快速路径时不启动冗余 L2 LLM 循环。同时覆盖数据分析（`multi_source`）与通用跨系统页面交互/查询（`action` / `general`）。
2. **轻量单层受限委派引擎（`workbench_delegate_tab_task`）**：独立实现 `jiuwenswarm/genesis_workbench/tab_delegation.py`，复用已连接的 `WorkbenchBrowserPool`（零重复浏览器冷启动），通过 `TabPinnedToolProxy` 在宿主层硬绑定 `target_tab_id`，硬编码 `max_depth == 1`、步数/超时/输出体积硬上限、结构化回执 5 重清洗；数据资产直写主控 A 的 `entry.session_dir` 并由宿主 Python 验真后自动登记入 `TurnEvidence`（反幻觉数据面闭环）；聊天记录与核验账本 100% 统一归档在主控 A 会话。
3. **企业 `allow_external_transfer` 全链路出境交集（不自动静默切模）**：新增 `jiuwenswarm/genesis_workbench/egress_policy.py`，在单应用或跨系统回合准入及每次新增参与应用时单调收紧所有参与应用与专用助理的出境策略交集（`effective_allow_external`、`effective_max_egress_zone`、`allow_org_to_local_write`），复用 `get_available_models()` 识别当前默认/已选模型（含启元平台内网模型）的出境区域，同步校验 `select_tab_source`、导航 S3 LLM、S4 视觉 VLM、所有 Spoke 与 Hub 下游汇总；**默认按当前默认/已选模型执行，若不合规或执行报错，绝不自动静默切换其他模型**，而是直接 Fail-Closed 阻断并提示用户手动切换合规模型（`DELEGATE_MODEL_EGRESS_FORBIDDEN` / `DELEGATE_NO_COMPLIANT_MODEL`）。
4. **Spoke 暂停与 `CrossTabResumeTicket` 协同（含 TOCTOU 重验）**：Spoke 在目标系统遇到菜单歧义/人工导航时返回结构化 `paused_for_user` 回执，由主控 A 签发绑定了 `delegate_binding_id` 的 `CrossTabResumeTicket`；用户确认续跑时重新核验最新企业绑定与出境交集（防吊销/策略收紧绕过），跳过已完成步骤实现零重爬。
5. **嵌套委派时间线与透明 UX**：在主控 A 的 [WorkbenchSpanTimeline.tsx](../../../../../jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchSpanTimeline.tsx) 中支持语义可访问、可折叠的 `kind='delegate'` 委派卡片及子 Span 归组展示（含断连/取消幽灵态收口），并在后端补充 `[workbench.diag] stage=egress` 与 `stage=delegate` 脱敏诊断日志。

### 2.2 范围

- 后端新增模块（严格单向依赖 DAG，无循环依赖）：
  - `jiuwenswarm/genesis_workbench/egress_policy.py`（跨系统出境策略交集 + 合规模型筛选 + 视觉出境门禁 + 跨边界写回策略统一）
  - `jiuwenswarm/genesis_workbench/tab_delegation.py`（目标页签助理上下文解析 + 已安装包原子加载验签 + 三层路由判定 + `TabPinnedToolProxy` + `TabTaskDelegateEngine` + `TabDelegateReceipt` 5 重清洗 + `TurnEvidence` 数据面登记）
- 后端增量改造：
  - [execution_contract.py](../../../../../jiuwenswarm/genesis_workbench/execution_contract.py)：新增 `route="tab_delegate"` 工具白名单（物理剔除 `workbench_delegate_tab_task` / `workbench_open_tab` / `workbench_switch_target` / 静默填表工具），并在主控 `multi_source` / `action` 路由按需开放 `workbench_delegate_tab_task`。
  - [resume_ticket.py](../../../../../jiuwenswarm/genesis_workbench/resume_ticket.py)：`WaitingTabStep` 增补可选 `delegate_binding_id` / `delegate_source` / `delegate_selection` / `policy_digest` 字段；`check_cross_app_write_boundary` 与 `CrossSystemEgressEnvelope` 对齐。
  - [multi_source.py](../../../../../jiuwenswarm/genesis_workbench/multi_source.py)：在 `Phase 2A` 预检解析所有目标页签后立即计算全回合 `CrossSystemEgressEnvelope` 并锁定回合级合规模型（含视觉门禁），在每个 `TabReadPlan` 执行前接入三层路由判定与 L2 委派执行分支，续跑时重验最新治理与出境策略。
  - [runtime_bridge.py](../../../../../jiuwenswarm/genesis_workbench/runtime_bridge.py)：扩展 `_build_model(envelope=...)` 复用 `get_available_models(cfg)` 纳入启元平台内网模型，支持回合级合规模型与合规 Hub 汇总实例（不污染或盲信跨回合缓存的外网 `entry.agent`）；接入 `workbench_delegate_tab_task` 主控工具、视觉出境门禁及 `ui.delegate_start` / `ui.delegate_end` SSE 事件发射。
- 前端增量改造：
  - [types.ts](../../../../../jiuwenswarm/channels/web/frontend/src/genesis/workbench/types.ts)：`WorkbenchExecutionSpanKind` 增补 `'delegate'`，新增 `parentSpanId?: string` 与 `delegateMeta?: WorkbenchDelegateSpanMeta`。
  - [useWorkbenchStore.ts](../../../../../jiuwenswarm/channels/web/frontend/src/genesis/workbench/useWorkbenchStore.ts)：消费 `ui.delegate_start` / `ui.delegate_end` 帧、保留工具 Span 的 `parentSpanId`，并在 SSE 断连/错误/停止时统一收口残留运行中 `delegate` Span。
  - [WorkbenchSpanTimeline.tsx](../../../../../jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchSpanTimeline.tsx)：将 `parentSpanId` 对应的子 Span 归组渲染在可折叠 `<button aria-expanded>` `delegate` 卡片内。
  - [zh.json](../../../../../jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json) / [en.json](../../../../../jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json)：补齐委派状态、出境降级提示、以及 3 类治理拦截的可操作双语文案。

### 2.3 非目标

- **不做多 Agent 自由群聊 / 网状对等通信 / 递归委派（`depth > 1`）**：所有跨系统协调必须经主控 A 中转。
- **不放宽或修改 P6.4 `ReadOnlyDelegateSandbox` 的零权限不变量**：P6.4 后置排版/复核沙箱与 Phase 3 页签委派引擎保持独立类、共享纯函数安全原语。
- **不开放多标签并发浏览器操作**：继续复用 Phase 1 `WorkbenchBrowserPool` 串行互斥锁（已接受取舍：换取 Electron `WebContentsView` 零焦点抖动、零内存峰值暴涨与单确认卡确定性恢复）。
- **不允许 Spoke 在后台静默写入或提交目标系统表单**：写回审批仍 100% 收口于 Phase 2 主控预填审批卡（由用户一键切页确认）。
- **不新增独立的 Spoke 会话目录、数据库表或账本文件**：不写 `<profile>/workbench_sessions/<spoke_id>/`。

---

## 3. 现状代码核实与关键约束

以下事实均已直接核对当前仓库源码（区分“已证实”与“待确认决策”）：

### 3.1 已证实的既有能力与契约

1. **绑定解析器**（[resolver.py](../../../../../jiuwenswarm/genesis_workbench/assistants/resolver.py)）：
   - `resolve_assistant_context(...)` 已实现纯确定性优先级解析：`forced` 企业绑定拥有最高优先级且置 `personal_allowed=False, general_allowed=False, extensions_allowed=False`；当 `forced` 目标不可用或企业解析过期时返回 `default_selection=None` 并在 `blockers` 中写入 `FORCED_TARGET_UNAVAILABLE` / `ENTERPRISE_RESOLUTION_EXPIRED` / `CLIENT_VERSION_TOO_LOW`，并输出 `policy_digest`。
   - 对 `local:*` 自建应用自动跳过企业绑定，无自定义绑定时提供零配置 `local-default-general` 兜底候选。
2. **运行时约束注入与包安装结构**（[runtime_snapshot_adapter.py](../../../../../jiuwenswarm/genesis_workbench/assistants/runtime_snapshot_adapter.py)、[package_installer.py](../../../../../jiuwenswarm/genesis_workbench/assistants/package_installer.py)）：
   - `apply_resolved_assistant_constraints(...)` 已实现 P6-09 安全不变量：显式空列表 `[]` 表示零权限（严禁转成 `None` 无限制放行）。
   - 企业安装包落盘在 `<root>/workbench_packages/`，含 `manifest.json`（含 `expert`, `capabilities`, `tasks`, `slots`）及 `skills/<key>/`，并由 `ManagedDistributionStore` 维护 C4 吊销状态与 C2 分发缓存（[managed_cache.py](../../../../../jiuwenswarm/genesis_workbench/assistants/managed_cache.py)）。
3. **模型清单叠加与出境分类原语**（[config.py:3088](../../../../../jiuwenswarm/common/config.py#L3088-L3140)、[catalog.py](../../../../../jiuwenswarm/genesis_models/catalog.py)、[delegate_sandbox.py](../../../../../jiuwenswarm/genesis_workbench/assistants/delegate_sandbox.py)、[vocabulary.py](../../../../../jiuwenswarm/genesis_workbench/assistants/vocabulary.py)）：
   - `get_available_models(config)` 才是完整的运行时可读模型真源，自动将 `config.yaml` 的 `models.defaults` 与启元平台叠加的企业内网模型（`source == "genesis-platform"`，`egress_zone == "intranet"`）合并返回。
   - **已核实的关键现状缺口**：[runtime_bridge.py:1536](../../../../../jiuwenswarm/genesis_workbench/runtime_bridge.py#L1536-L1575) 的 `_build_model()` 目前只读裸 `get_config()["models"]["defaults/backups"]`（看不到动态叠加的企业内网模型），且将 `entry.planner_model` 与 DeepAgent 跨回合缓存在 `_WorkbenchSessionEntry` 中——Phase 3 必须同时修复这两点。
   - `classify_model_egress_zone(entry)`、`validate_delegate_model_egress(...)`、`scan_sensitive_content()`、`_FORBIDDEN_OUTPUT_KEYS`、`_EXFIL_URL_RE` 均已存在且经过单元测试，可直接复用。
4. **反幻觉核验账本与跨系统恢复**（[verification.py:232](../../../../../jiuwenswarm/genesis_workbench/verification.py#L232-L260)、[execution_contract.py](../../../../../jiuwenswarm/genesis_workbench/execution_contract.py)、[resume_ticket.py](../../../../../jiuwenswarm/genesis_workbench/resume_ticket.py)）：
   - WorkPal 的数据可信保障依赖 `TurnEvidence`（`sources`、`checked_datasets`、`field_labels`、`app_names`）与 `RunRequirements.validate_receipt()`；任何委派采集结果必须经宿主 Python 验真后接入该账本，绝不能仅凭 Spoke 文本摘要输出定量结论。
   - `CrossTabResumeTicket` 已持久化 `completed_steps`（带 `dataset_id` + `records_sha256`）与 `waiting_step`（带 `nav_token`）；`check_cross_app_write_boundary()` 已阻止企业应用向 `local:*` 自动填报。

### 3.2 已确认的产品/策略决策（用户于 2026-12-26 拍板）

| 编号 | 决策项 | 已确认决策 | 依据与边界 |
|---|---|---|---|
| **Q-01** | 企业应用 `allow_external_transfer` 默认出境边界与模型选择策略 | **默认按当前默认/已选模型执行；若当前模型不合规或执行报错，绝不自动静默切换其他模型。** 企业应用未显式声明 `allow_external_transfer` 时按 Fail-Closed（`False`）处理，允许企业内网（`intranet`）与本地（`local`）模型；若当前默认/已选模型属于 `external`/`unknown`，直接 Fail-Closed 阻断（`DELEGATE_MODEL_EGRESS_FORBIDDEN` / `DELEGATE_NO_COMPLIANT_MODEL`），并在提示中告知触发限制的应用名及可选的合规模型名称，由用户主动切换后重试。 | 尊重用户显式模型选择、杜绝静默降级/越权切模或隐藏报错；同时保持企业数据不出境的 Fail-Closed 安全红线。 |
| **Q-02** | L2 领域专用助理在目标页签的写操作权限边界 | **L2 委派仅开放只读导航 + 数据采集 + 目标表单探测（`inspect_target_form`）**；任何表单填报提案仍统一回传主控 Hub，通过 Phase 2 预填审批卡由用户一键切页确认，禁止 Spoke 在后台静默填写或提交表单。 | 保持“跨系统写入必确认”原则，避免不可见标签页产生静默副作用。 |

---

## 4. 核心架构决策与备选方案评估

### 4.1 总体架构：Hub-and-Spoke 控制面与数据面分离

```mermaid
flowchart TD
    User["用户在系统 A 侧栏发起任务"] --> Hub["Hub 主控编排器 (Session A)"]
    Hub --> Phase2A["Phase 2A 预检：解析所有目标页签 + 目标助理绑定"]
    Phase2A -->|"任一目标 blockers 非空"| Block["Fail-Closed 阻断\n(FORCED_TARGET_UNAVAILABLE 等)"]
    Phase2A --> Egress["EgressPolicyEngine\n计算所有参与应用+助理出境交集 (单调收紧)"]
    Egress -->|"校验当前默认/已选模型 (不自动切模)"| ModelGate["出境门禁校验 active_model\n(同步校验 S3/S4 VLM + select_tab_source + Spoke + Hub)"]
    ModelGate -->|"当前模型不合规"| NoModel["Fail-Closed 阻断\n(DELEGATE_MODEL_EGRESS_FORBIDDEN /\nDELEGATE_NO_COMPLIANT_MODEL)"]

    ModelGate --> Router["三层路由判定 (按目标页签逐一执行)"]
    Router -->|"非 forced 命中 L0 或\nforced 命中自身 embedded_flow"| L0["L0 零 LLM 确定性执行"]
    Router -->|"无专用助理且通用读数"| L1["L1 Hub 直接导航+采集\n(使用合规 turn_model + VLM 门禁)"]
    Router -->|"forced 官方助理 或\n就绪领域专用助理 或 复杂领域交互"| L2["L2 TabTaskDelegateEngine\n轻量单层工具循环 (max_depth=1)"]

    L2 -->|"TabPinnedToolProxy 硬锁 target_tab_id"| Pool["WorkbenchBrowserPool (复用已连客户端 · 串行互斥)"]
    L2 -->|"原始全量数据直写"| DataBus["Hub Session A 数据总线\nentry.session_dir/datasets/ds_*.json"]
    L2 -->|"TabDelegateReceipt (5 重清洗 <=64KiB)"| Register["宿主验真登记 TurnEvidence\n(校验 sha256 + app_id + coverage)"]

    L0 --> DataBus
    L1 --> DataBus
    Register --> DataBus
    DataBus --> HubCompute["Hub SQL / 对账 / 报表\n(绑定回合级合规 turn_model 汇总)"]
    L2 -->|"菜单歧义/需人工导航"| Ticket["CrossTabResumeTicket\n(续跑时重验最新绑定与出境交集)"]
    Ticket --> User
```

### 4.2 关键设计决策（ADR）

#### D-01：确定性三层执行阶梯（`Forced Check → L0 → L1 → L2`），同时覆盖分析与通用跨系统交互

- **决策**：对跨系统任务中的每个目标页签执行严格确定的四步路由：
  1. **治理与强制绑定检查（Mandatory First）**：调用 `resolve_assistant_context()`。若 `blockers` 非空 → 立即 Fail-Closed 阻断；若默认选中项为企业 `selection == "forced"` 专用助理 → **锁定为该强制助理执行上下文**（允许命中该强制助理自带的 `embedded_flow` 作为 L0 快速路径，但严禁跳过强制助理直接运行 Hub 通用采集或第三方个人 Recipe）。
  2. **L0（零 LLM 确定性快速路径）**：在满足治理边界前提下，优先匹配目标系统的冻结 `embedded_flow`（强制助理仅限自身声明的 flow）或高置信 `ObservedRecipe`。命中即直接执行，零额外模型开销。
  3. **L1（Hub 直接结构化导航 + 采集）**：目标系统无领域专用助理（仅 `local-default-general` 或无绑定）且任务属于标准“打开菜单 → 读取接口/表格数据”时，沿用 Phase 1 `NavigationEngine` + `collect_browser_source`。
  4. **L2（受限专用助理委派 `workbench_delegate_tab_task`）**：当目标系统解析出 `forced` 专用助理（且未命中其自身 L0 flow）、或解析出已就绪的领域专用助理（具备领域 Prompt / 专属 Skill / 专属 MCP / `allowed_tasks`）、或在 `multi_source` / `action` 路由下需完成领域复杂交互（多步筛选、业务规则钻取、表单探测）时，启动单层受限委派。
- **被否决备选方案**：一律对所有跨系统目标页签启动 L2 子 Agent。
  - **否决原因**：简单双系统取数会白白增加多轮 LLM RTT 与不确定性；相反，若完全忽略 `resolver.py` 则会绕过企业 `forced` 治理约束。

#### D-02：独立轻量 `TabTaskDelegateEngine` + 复用 `WorkbenchBrowserPool` 与 `delegate_sandbox.py` 安全原语

- **决策**：新建 `jiuwenswarm/genesis_workbench/tab_delegation.py`，不修改 P6.4 `ReadOnlyDelegateSandbox`（保持其零权限不变量）。同时**不克隆完整 `_build_deep_agent` 会话冷启动**：
  - 直接复用 `WorkbenchBrowserPool` 已连接的 `target_tab_id` 客户端与独立 `NavigationEngine`；
  - 通过 `TabPinnedToolProxy` 在宿主 Python 层向 Spoke 隐藏或硬锁定 `tab_id == target_tab_id`，物理杜绝模型跨页签越权；
  - 直接复用 `delegate_sandbox.py` 的 `validate_delegate_model_egress`、`_FORBIDDEN_OUTPUT_KEYS`、`_EXFIL_URL_RE`、`vocabulary.py` 的 `scan_sensitive_content` 与 `runtime_snapshot_adapter.py` 的 `apply_resolved_assistant_constraints`。
- **被否决备选方案**：① 在 `ReadOnlyDelegateSandbox` 内增加 `allow_browser_tools=True` 开关；② 为每个 Spoke 独立调用 `_build_deep_agent` 启动新的 MCP 进程与会话。
  - **否决原因**：① 同一沙箱类引入提权开关存在配置误用与 P6.4 安全回归风险；② 重建完整 DeepAgent 会造成二次浏览器连接开销、Skill 目录全量扫描延迟与工具泄露风险。

#### D-03：全链路回合级出境交集与「不静默切模」门禁（覆盖缓存模型、视觉 VLM 与所有辅助 LLM 旁路）

- **决策**：新增 `jiuwenswarm/genesis_workbench/egress_policy.py`，定义单调收紧的 `CrossSystemEgressEnvelope`：
  - 在 `Phase 2A`（以及单应用企业回合准入时）**先于任何探测/导航/截图/采集**计算所有参与应用 + 目标专用助理的出境交集；
  - 通过 `get_available_models(cfg)` 识别当前默认/已选模型（含启元平台动态叠加的企业内网模型 `source == "genesis-platform"`）的真实 `model_zone`；
  - **严格遵循 Q-01「不自动静默切模」**：直接校验当前默认/已选模型（以及会话缓存 `entry.cached_model_zone`）是否满足 `envelope`——合规即按该默认/已选模型贯穿 `select_tab_source`、`NavigationEngine` S3 LLM、所有 Spoke 与 Hub 汇总；**若不合规（或运行期已选模型报错），绝不自动切换至其他备份/候选模型**，而是直接 Fail-Closed 阻断并在报错细节中列出触发限制的应用名与可用合规模型提示（供用户主动切换）；
  - **视觉模型（S4 `_page_vision_caller`）门禁**：对视觉模型同样调用 `classify_model_egress_zone()`，若其超出 `envelope.effective_max_egress_zone`，则在本回合自动禁用 S4 截图上送外网 VLM（回退为 DOM/结构化/人工确认），彻底堵住截图出境旁路；
  - **动态单调收紧**：若运行期动态新增参与应用（如模型新打开或委派了系统 C），立刻调用 `envelope.tightening_with(...)` 重算交集；若当前模型不再满足新交集则立即 Fail-Closed 阻断；
  - **与 Phase 2 跨边界写回统一**：`envelope.allow_org_to_local_write` 统一驱动 `check_cross_app_write_boundary()`。
- **被否决备选方案**：① 仅在 Spoke 内校验出境；② 当前模型不合规或报错时后台自动静默切换到其他模型。
  - **否决原因**：① 存在“外网缓存污染”“Hub 外网汇总洗白”“截图直发外网 VLM”漏洞；② 静默切模违背用户显式选择的模型预期且可能掩盖真实报错。

#### D-04：宿主验真的数据面闭环 + TOCTOU 重验续跑 + 扁平流式嵌套时间线

- **决策**：
  1. **反幻觉数据面登记**：Spoke 结束返回 `TabDelegateReceipt` 后，由宿主 Python 代码（非 LLM）验真 `dataset_ids` 并登记进 Hub `collector.evidence`（`sources`、`checked_datasets`、`field_labels`、`coverage_status`）与 `CompletedTabStep`；定量分析与跨表 JOIN 一律由 Hub SQL/计算工具基于验真数据集完成，绝不信任 Spoke 摘要自报数字。
  2. **续跑 TOCTOU 重验**：消费 `CrossTabResumeTicket` 续跑 Spoke 时，重新执行 `resolve_target_tab_assistant()` 与 `CrossSystemEgressEnvelope` 计算，确保管理员在暂停期间执行的包吊销、强制绑定变更或出境策略收紧立即生效。
  3. **扁平流式嵌套时间线**：在 `WorkbenchExecutionSpan` 增补可选 `parentSpanId` 与 `delegateMeta`（`kind: 'delegate'`），后端流式推送扁平事件，前端 $O(N)$ 归组为语义 `<button aria-expanded>` 折叠卡片，流异常结束/取消时自动收口残留运行态，向后 100% 兼容历史 `messages.json`。

---

## 5. 详细模块设计与契约

### 5.1 出境策略交集与回合级合规模型绑定（`jiuwenswarm/genesis_workbench/egress_policy.py`）

#### 5.1.1 数据结构

```python
EgressZone = Literal["local", "intranet", "external"]
EGRESS_ZONE_ORDER: dict[str, int] = {"local": 0, "intranet": 1, "external": 2}

@dataclass(frozen=True)
class AppEgressParticipant:
    app_id: str
    app_name: str
    is_local_app: bool
    allow_external_transfer: bool
    max_egress_zone: EgressZone
    allow_org_to_local_write: bool
    policy_source: Literal["local_default", "enterprise_resolution", "enterprise_fail_closed", "assistant_policy"]
    assistant_binding_id: str | None = None

@dataclass(frozen=True)
class CrossSystemEgressEnvelope:
    participants: tuple[AppEgressParticipant, ...]
    effective_allow_external: bool
    effective_max_egress_zone: EgressZone
    allow_org_to_local_write: bool
    allow_intranet_when_no_external: bool = True
    restricting_app_ids: tuple[str, ...] = ()
    restricting_app_names: tuple[str, ...] = ()

    def tightening_with(self, *more: AppEgressParticipant) -> CrossSystemEgressEnvelope:
        """Return a monotonically stricter (or equal) envelope incorporating additional participants."""
        ...

@dataclass(frozen=True)
class ModelEgressBinding:
    model_entry: dict[str, Any]
    model_name: str
    model_zone: Literal["local", "intranet", "external", "unknown"]
    vision_allowed: bool
    envelope: CrossSystemEgressEnvelope
    suggested_compliant_models: tuple[str, ...] = ()
```

#### 5.1.2 单应用策略解析权威顺序（Fail-Closed）

`resolve_app_egress_participant(app_id, *, app_name, app_catalog_entry, enterprise_resolution, assistant_body, allow_intranet_when_no_external=True, now=None)`：

1. **判定应用归属**：`is_local = app_id.startswith("local:") or (app_catalog_entry or {}).get("source") == "personal"`。
2. **解析 `allow_external_transfer`**：
   - 若 `is_local`：`allow_external = True`，`policy_source = "local_default"`（若绑定了声明更严格 `max_egress_zone` 的个人助理，后续步骤 3 仍会收紧）。
   - 否则（企业应用）：按顺序读取权威策略源（绝不信任前端透传字段）：
     - `enterprise_resolution["personal_policy"]["allow_external_transfer"]`
     - `enterprise_resolution["policy"]["allow_external_transfer"]`
     - 后端平台目录权威字段 `app_catalog_entry["allow_external_transfer"]`
     - **若均缺失，或 `enterprise_resolution` 已过期（`expires_at <= now`）**：默认 **Fail-Closed `allow_external = False`**，`policy_source = "enterprise_fail_closed"`。
3. **叠加专用助理 `model_policy.max_egress_zone`**：
   - 若 `assistant_body` 中 `expert.model_policy.max_egress_zone` 属于 `{"local", "intranet", "external"}`，取更严格者；若为 `"unknown"` 且参与方为企业应用，收紧至 `"intranet"`（当 `allow_intranet_when_no_external=True`）或 `"local"`。
4. **推导 `max_egress_zone`**：
   - 若 `allow_external == False`：上限封顶为 `"intranet"`（`allow_intranet_when_no_external=True`）或 `"local"`（否则），并与步骤 3 取 `min`。
   - 只要某应用导致 `allow_external == False` 或 `max_egress_zone != "external"`，即记录入 `restricting_app_ids` / `restricting_app_names`（用于前端清晰向用户说明是哪个系统触发了合规降级或阻断）。
5. **推导 `allow_org_to_local_write`**：
   - 仅当 `enterprise_resolution` 显式配置 `allow_org_to_local_write is True` 时为 `True`，否则一律 `False`；与 Phase 2 `check_cross_app_write_boundary()` 严格统一。

#### 5.1.3 当前默认/已选模型校验与「不静默切模」门禁（对接 `get_available_models` 与 `runtime_bridge.py`）

`resolve_active_model_entry(cfg)`：

1. 调用 [get_available_models(cfg)](../../../../../jiuwenswarm/common/config.py#L3088-L3140) 获取用户配置默认模型 + 启元平台动态叠加的企业内网模型（`source == "genesis-platform"`），按配置首选顺序取出当前生效的默认/已选模型 `active_entry`（不静默跳到其他备选模型），同时收集可用的合规模型名称列表 `suggested_compliant_models` 仅用于阻断时的用户提示。

`validate_active_model_binding(active_entry, *, all_candidates, envelope, vision_model_entry=None)`：

1. 判定 `zone = classify_model_egress_zone(active_entry)`；
2. 当 `envelope.effective_allow_external is False` 或 `envelope.effective_max_egress_zone != "external"` 时：
   - 若 `zone == "unknown"` 或 `EGRESS_ZONE_ORDER.get(zone, 99) > EGRESS_ZONE_ORDER[envelope.effective_max_egress_zone]`，或 `validate_delegate_model_egress(...)` 失败：
     - **绝不自动静默切换其他模型**；
     - 统计 `all_candidates` 中满足 `envelope` 的模型名列表 `suggested`（仅用于提示）；
     - 若存在可用合规模型但当前选中了外网模型，抛出 `WorkbenchError(403, "DELEGATE_MODEL_EGRESS_FORBIDDEN", ...)`；若全量候选中均无合规模型，抛出 `WorkbenchError(422, "DELEGATE_NO_COMPLIANT_MODEL", ...)`，均携带 `restricting_apps`、`restricting_app_names`、`required_max_zone`、`active_model_zone`、`suggested_compliant_models`。
3. 当 `envelope.effective_allow_external is True` 且 `envelope.effective_max_egress_zone == "external"` 时：放行当前默认/已选模型（兼容未显式标注区域的存量本地自配模型）。
4. **视觉模型门禁**：计算 `vision_allowed`：若 `envelope.effective_allow_external is False` 且 `vision_model_entry` 的区域超出 `envelope.effective_max_egress_zone`（或为 `"unknown"`），置 `vision_allowed = False`（S4 视觉兜底在本回合自动关闭，防止目标系统截图外发）。

#### 5.1.4 会话缓存校验不变量（`runtime_bridge.py`）

- `_WorkbenchSessionEntry` 记录 `cached_model_entry: dict[str, Any] | None` 与 `cached_model_zone: str`（创建 `entry.planner_model` / `entry.agent` 时的模型配置与出境区域）。
- 每个回合进入规划/采集/汇总前，均基于当前真实默认模型与 `cached_model_zone` 调用 `validate_active_model_binding()`：
  - 合规即直接复用当前默认模型贯穿整条链路；
  - 若回合 1 缓存的是外网模型而回合 2 涉及禁出境企业应用 B → 立即 Fail-Closed 阻断（`DELEGATE_MODEL_EGRESS_FORBIDDEN`），绝不复用缓存外网模型，也不在后台擅自切换成其他模型；
  - 运行期已选模型调用失败报错时，原样向用户上报错误与排查码，绝不自动切换其他模型重试。

---

### 5.2 三层执行阶梯与目标助理上下文解析（`jiuwenswarm/genesis_workbench/tab_delegation.py`）

#### 5.2.1 目标页签助理上下文与原子包加载

```python
@dataclass(frozen=True)
class LoadedSpecialistBundle:
    """Immutable in-memory snapshot of a verified specialist package for one turn."""
    package_key: str
    revision_no: int
    content_digest: str
    manifest_body: dict[str, Any]
    system_prompt: str
    embedded_skill_docs: tuple[tuple[str, str], ...]   # (skill_key, truncated SKILL.md)
    embedded_flow_keys: tuple[str, ...]                # 仅强制助理自身声明的冻结流程键
    allowed_tools: list[str] | None                    # None=未收窄; []=显式零权限(P6-09)
    allowed_skills: list[str] | None
    allowed_mcps: list[str] | None
    allowed_knowledge_bases: list[str] | None

@dataclass(frozen=True)
class TargetTabAssistantResolution:
    app_id: str
    app_instance_id: str
    tab_id: str
    resolved_scene_key: str | None
    selected_source: Literal["official", "shared", "personal", "general"]
    binding_id: str
    selection: Literal["forced", "default", "optional"]
    assistant_name: str
    package_key: str
    ceiling: int
    allowed_tasks: tuple[str, ...]
    bundle: LoadedSpecialistBundle | None
    is_specialist: bool
    blockers: tuple[dict[str, Any], ...]
    egress_participant: AppEgressParticipant
    policy_digest: str
```

解析流程 `resolve_target_tab_assistant(...)`：

1. 从 `ManagedDistributionStore` 本地缓存读取目标 `app_instance_id` 的 C2 `enterprise_resolution`（零阻塞网络 I/O）及 C4 吊销状态；从 `PersonalBindingStore` 读取个人绑定；从 `AssistantWorkbenchStore` 读取本地冻结 revision。
2. 调用既有 `resolve_assistant_context(...)` 得到确定性 `resolved`。
3. **Blocker 阻断**：若 `resolved["blockers"]` 非空，原样保留并返回；上层立刻 Fail-Closed 抛 `WorkbenchError(403, blocker["code"], ..., detail={"detail_key": ..., "app_id": app_id, "app_name": app_name, "blockers": blockers})`。
4. **原子只读加载与验签**：
   - 若选中候选为企业包（`official` / `shared`）：校验其缓存记录非 `revoked`，从 `ManagedPackageInstaller` 安装目录读取 `manifest.json` 并校验 `content_digest` 与 `package_ref.content_digest` 一致，一次性读入内存构建不可变 `LoadedSpecialistBundle`（不受后续后台 GC 或并发更新影响）。
   - 若选中候选为个人包（`personal` 且非 `local-default-general`）：从 `AssistantWorkbenchStore.get_revision()` 读取并核验 `content_digest`。
   - **一致性失败处理**：若 `selection == "forced"` 而包文件缺失、已吊销或摘要不匹配，立即返回 `FORCED_TARGET_UNAVAILABLE` blocker（Fail-Closed，绝不静默降级为通用助理）；若为非强制可选包异常，记录诊断告警并退化为通用助理。
5. 判定 `is_specialist`：
   - `selection == "forced"` → 必为 `True`；
   - `selected_source in {"official", "shared", "personal"}` 且 `package_key != "default-general"` 且 `bundle is not None`（具备自定义 `system_prompt` / `capabilities` / `tasks` / `embedded_skill_docs` 之一）→ `True`；
   - 否则为 `False`（通用兜底助理）。

#### 5.2.2 三层路由判定函数（纯确定性）

```python
ExecutionTier = Literal["L0", "L1", "L2"]

def decide_tab_execution_tier(
    resolution: TargetTabAssistantResolution,
    *,
    has_matching_own_embedded_flow: bool,
    has_matching_observed_recipe: bool,
    requires_domain_interaction: bool,
) -> ExecutionTier:
    if resolution.blockers:
        raise WorkbenchError(403, resolution.blockers[0]["code"], ...)
    if resolution.selection == "forced":
        # 企业强制官方助理严禁绕过：仅允许命中其自身声明的冻结流程走 L0，否则强制走 L2
        return "L0" if has_matching_own_embedded_flow else "L2"
    if has_matching_observed_recipe or has_matching_own_embedded_flow:
        return "L0"
    if resolution.is_specialist:
        return "L2"
    return "L2" if requires_domain_interaction else "L1"
```

---

### 5.3 单层受限委派引擎（`TabTaskDelegateEngine` & `workbench_delegate_tab_task`）

#### 5.3.1 主控工具 Schema（对 Hub 的 `multi_source` 与 `action` 路由按需开放）

工具名：`workbench_delegate_tab_task`（**严禁出现在 `route="tab_delegate"` 白名单内**）。

```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["tab_id", "goal"],
  "properties": {
    "tab_id": {
      "type": "string",
      "pattern": "^[A-Za-z0-9._:-]{1,80}$",
      "description": "Authorized open target tab_id to delegate to."
    },
    "goal": {
      "type": "string",
      "minLength": 1,
      "maxLength": 600,
      "description": "Self-contained domain sub-task for the target tab."
    },
    "menu_path": {
      "type": "array",
      "items": { "type": "string", "maxLength": 80 },
      "maxItems": 6
    },
    "expected_outputs": {
      "type": "array",
      "items": { "enum": ["dataset", "form_inspection", "summary"] },
      "maxItems": 3,
      "default": ["dataset"]
    },
    "lookup_hints": {
      "type": "object",
      "maxProperties": 16,
      "additionalProperties": {
        "type": ["string", "number", "boolean"],
        "maxLength": 160
      },
      "description": "Optional flat scalar lookup hints (<= 2 KiB JSON, scrubbed for sensitive keys/values)."
    },
    "max_steps": {
      "type": "integer",
      "minimum": 1,
      "maximum": 8,
      "default": 8
    },
    "timeout_s": {
      "type": "number",
      "minimum": 5,
      "maximum": 90,
      "default": 60
    }
  }
}
```

> **`lookup_hints` 最小暴露不变量**：宿主预检强制校验 `lookup_hints` 为单层扁平标量字典（键数 `<= 16`、单值 `<= 160` 字符、总 JSON `<= 2 KiB`），并过滤 `sensitive_field(k)` 与 `scan_sensitive_content(v)`，防止主控无意将系统 A 的整表或敏感凭据透传给系统 B 的 Spoke。

#### 5.3.2 沙箱硬上限、工具 4 重交集与 `TabPinnedToolProxy`

- **硬上限常量**：
  - `TAB_DELEGATE_HARD_MAX_DEPTH = 1`
  - `TAB_DELEGATE_HARD_MAX_STEPS = 8`
  - `TAB_DELEGATE_HARD_MAX_TIMEOUT_S = 90.0`
  - `TAB_DELEGATE_HARD_MAX_OUTPUT_BYTES = 65_536`（64 KiB）
  - `TAB_DELEGATE_MAX_LOOKUP_HINTS_BYTES = 2_048`（2 KiB）
- **工具 4 重最小权限交集（`execution_contract.py` 新增 `route="tab_delegate"`）**：
  1. **路由白名单 `route="tab_delegate"`**：
     - 读与单页签导航：`browser_snapshot`、`workbench_inspect_page`、`workbench_list_page_links`、`workbench_navigate_menu`（接入独立导航引擎）、`browser_click`、`browser_wait_for`、`workbench_frame_click`
     - 数据采集（直写 Hub `entry.session_dir`）：`workbench_list_apis`、`workbench_capture_api_dataset`、`workbench_read_visible_table`、`workbench_inspect_dataset`
     - 表单探测（只读探测不写入，对应 Q-02）：`workbench_inspect_target_form`
     - 知识库（仅限该专用助理绑定的知识库）：`search_workbench_knowledge`
     - **物理禁止列表**：`workbench_delegate_tab_task`、`workbench_open_tab`、`workbench_switch_target`、`workbench_propose_fill_plan`、`browser_type`、`browser_fill_form`、`browser_select_option`、`workbench_deliver_file`、`workbench_export_excel`。
  2. **Hub 会话权限交集**：与 `collector.runtime_permissions` 及 `exec_mode`（`read_only` 时剔除所有点击/导航工具）求交集。
  3. **专用助理装配约束交集**：调用既有 `apply_resolved_assistant_constraints(...)` 裁剪 `allowed_tools` / `allowed_skills` / `allowed_mcps` / `allowed_knowledge_bases`（严格保留空列表 `[]` 即零权限语义，绝不退化为无限制）。
  4. **目标应用 `ceiling` 约束**：当 `resolution.ceiling == 0` 时，剔除一切点击/导航工具，仅保留只读快照与 API/表格读取。
- **宿主层 `TabPinnedToolProxy`（零重复连接 + 物理单页签隔离）**：
  - 直接绑定到 `WorkbenchBrowserPool` 中已就绪的 `target_tab_id`（不新起浏览器进程、不重新做全量 MCP 握手）；
  - 向 Spoke 暴露工具 Schema 时**移除或覆盖 `tab_id` 参数**，每次工具调用由宿主闭合注入 `(tab_id=target_tab_id, app_id=target_app_id, allowed_origins=target_origins)`，并强制通过 `WorkbenchBrowserPool` 校验目标页签当前 Origin 未漂移；
  - 每次工具调用开始/结束向前端发射携带 `parent_span_id=delegate_id` 的 `ui.tool_start` / `ui.tool_result`，在主控 A 时间线内实时可见。

#### 5.3.3 `TabDelegateReceipt` 结构化回执、5 重清洗与 `TurnEvidence` 自动登记

```python
class DelegatePauseContext(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pause_kind: Literal["nav_choice", "manual_continue"]
    nav_token: str | None = Field(default=None, max_length=120)
    reason: str = Field(default="", max_length=400)
    suggested_menu_path: list[str] = Field(default_factory=list, max_length=6)

class TabDelegateReceipt(BaseModel):
    model_config = ConfigDict(extra="forbid")
    delegate_id: str = Field(pattern=r"^wbdlg_[a-f0-9]{12}$")
    status: Literal["completed", "paused_for_user", "blocked", "failed"]
    tab_id: str = Field(max_length=80)
    app_id: str = Field(max_length=80)
    app_name: str = Field(max_length=80)
    tier: Literal["L0", "L1", "L2"]
    assistant_source: Literal["official", "shared", "personal", "general"]
    assistant_binding_id: str = Field(max_length=120)
    assistant_name: str = Field(max_length=120)
    selection: Literal["forced", "default", "optional"]
    model_egress_zone: Literal["local", "intranet", "external"]
    evidence_level: Literal["dataset_verified", "form_inspected", "observed_only"]
    dataset_ids: list[str] = Field(default_factory=list, max_length=8)
    inspected_form_tab_id: str | None = Field(default=None, max_length=80)
    summary: str = Field(default="", max_length=2000)
    caveats: list[str] = Field(default_factory=list, max_length=12)
    pause_context: DelegatePauseContext | None = None
    error_code: str | None = Field(default=None, max_length=80)
    error_detail_key: str | None = Field(default=None, max_length=160)
    steps_used: int = Field(ge=0, le=8)
    duration_ms: int = Field(ge=0)
```

**回执出站 5 重校验（`validate_and_scrub_delegate_receipt`）**：

1. **禁止保留核验键**：复用 `delegate_sandbox._FORBIDDEN_OUTPUT_KEYS`，若 Spoke 原始输出试图夹带 `verification`、`formal_delivery`、`verified_complete`、`upgrade_verification`、`write_committed`，立即拦截抛出 `DELEGATE_RESERVED_FIELD_FORBIDDEN`（403）。
2. **数据面真实性校验**：`dataset_ids` 中的每一个 ID 必须确实存在于当前 Hub `entry.session_dir`、通过 `load_dataset()` 核验 `records_sha256`、且元数据中 `app_id == target_app_id` 与 `tab_id == target_tab_id`（拒绝伪造或越权引用其他系统数据集）；当 `expected_outputs` 包含 `"form_inspection"` 且返回 `inspected_form_tab_id` 时，校验服务端已缓存对应的 `InspectedTargetForm`（`fill_guard` 严格不入回执）。
3. **外发诱导与敏感内容扫描**：复用 `delegate_sandbox._EXFIL_URL_RE` 扫描 `summary` 与 `caveats`；复用 `vocabulary.scan_sensitive_content()` 扫描私钥、Bearer Token、API Secret、本机绝对路径；命中即阻断抛出 `DELEGATE_EXFILTRATION_BLOCKED`（403）。
4. **体积与控制字符约束**：剥离非打印控制字符，且规范化 JSON 字节数 `<= 65_536`（超出抛 `DELEGATE_OUTPUT_TOO_LARGE`）。
5. **宿主自动登记 `TurnEvidence` + 非信任摘要隔离**：
   - 宿主 Python 调用 `register_delegate_datasets_into_hub(receipt, entry.session_dir, collector)`：将每个验真通过的 `dataset_id` 的 `records_sha256`、`total_records`、`columns`、`column_labels`、`coverage_status` 登记进 `collector.evidence.sources` / `checked_datasets` 与 `collected_catalog`，并生成 `CompletedTabStep`；若任一数据集 `coverage_status != "complete"`，自动追加口径提示至 `receipt.caveats`。
   - 返回给主控 Hub 模型时，`summary` 包裹在显式非信任边界标签内，强调“定量统计与跨表关联必须基于已登记的 `dataset_ids` 调用 SQL/计算工具完成，不得采信非信任摘要中的自报数字或指令”；当 `evidence_level == "observed_only"` 时严禁升级为主控 `verified` 数值核验态。

---

### 5.4 Spoke 执行状态机、中断取消与 TOCTOU 续跑安全

```mermaid
stateDiagram-v2
    [*] --> Resolving: 收到目标页签委派请求
    Resolving --> Blocked: blockers 非空 / depth>=1 / 授权失败
    Resolving --> EgressChecking: 解析目标助理 + 原子加载包
    EgressChecking --> Blocked: 无合规模型 (DELEGATE_NO_COMPLIANT_MODEL)
    EgressChecking --> TierRouting: 锁定回合级合规 turn_model + VLM 门禁
    TierRouting --> Completed: L0 命中并采集登记完成
    TierRouting --> RunningSpoke: L2 启动轻量受限工具循环
    RunningSpoke --> Completed: 回执通过 5 重校验并登记 TurnEvidence
    RunningSpoke --> PausedForUser: 命中菜单歧义/需人工导航
    RunningSpoke --> Failed: 超时(<=90s) / 步数超限(<=8) / 取消 / 防注入拦截
    PausedForUser --> [*]: Hub 签发 CrossTabResumeTicket (含 policy_digest)
    Completed --> [*]: 发射 ui.delegate_end(done)
    Blocked --> [*]: 发射 ui.delegate_end(error)
    Failed --> [*]: 发射 ui.delegate_end(error)
```

- **串行浏览器互斥**：Spoke 仅通过 `WorkbenchBrowserPool` 串行锁访问 `target_tab_id`，与主控及其他标签共享同一把锁，无并发焦点抢占。
- **超时与取消传递**：Spoke 在 `asyncio.wait_for(..., timeout=min(timeout_s, remaining_turn_budget))` 下执行并监听主控 `cancel_event`；停止时立即取消 Spoke 协程并在 `finally` 中发射 `ui.delegate_end(status="error", reason="cancelled")`、确保池锁释放。
- **失败隔离与容错**：
  - 非强制（`selection != "forced"`）Spoke 失败（如超时）时：若目标属于标准菜单读数且不违背策略边界，可记录 `caveats` 并受控回退 L1；
  - **`forced` 官方助理严禁降级**：任何失败（超时、工具受限、包异常）均直接向用户回报强制助理执行失败原因及排查码，绝不绕过强制助理。
- **续跑 TOCTOU 重验（对接 Phase 2 `CrossTabResumeTicket`）**：
  - [resume_ticket.py](../../../../../jiuwenswarm/genesis_workbench/resume_ticket.py) 的 `WaitingTabStep` 增补 4 个可选字段（默认 `None`，向后兼容）：
    - `delegate_binding_id: str | None = None`
    - `delegate_source: str | None = None`
    - `delegate_selection: str | None = None`
    - `policy_digest: str | None = None`
  - 消费票据续跑时，**必须对 `waiting_step` 及所有已参与应用重新运行 `resolve_target_tab_assistant()` 与 `CrossSystemEgressEnvelope`**：
    - 若最新解析出现 `blockers` → 立刻 Fail-Closed 阻断；
    - 若 `policy_digest` 变化（如管理员刚切换了 `forced` 助理）→ 自动采用最新绑定执行，不复用过时绑定；
    - 若最新出境交集收紧 → 同步用最新合规 `turn_model` 接管续跑与后续 Hub 汇总；
    - 保留所有已通过 `records_sha256` 校验的 `completed_steps`，不重爬系统 A。

---

### 5.5 前端嵌套委派时间线、SSE 协议与可访问性 UX

#### 5.5.1 SSE 帧契约（增量兼容，零破坏）

1. **`ui.delegate_start`**：
   ```json
   {
     "delegate_id": "wbdlg_a1b2c3d4e5f6",
     "tab_id": "tab_b_01",
     "app_id": "erp-finance",
     "app_name": "财务系统",
     "tier": "L2",
     "assistant_name": "财务对账专员",
     "assistant_source": "official",
     "selection": "forced",
     "model_egress_zone": "intranet",
     "egress_downgraded": true,
     "goal_preview": "打开应付台账并采集本月未核销单据"
   }
   ```
2. **子工具帧增强**：Spoke 期间发出的 `ui.tool_start` / `ui.tool_result` 在 `data` 中附带可选 `"parent_span_id": "wbdlg_a1b2c3d4e5f6"`（旧前端忽略即退化为扁平渲染）。
3. **`ui.delegate_end`**：
   ```json
   {
     "delegate_id": "wbdlg_a1b2c3d4e5f6",
     "status": "done",
     "dataset_count": 1,
     "row_count": 148,
     "steps_used": 3,
     "duration_ms": 4210,
     "error_code": null
   }
   ```

#### 5.5.2 前端类型、幽灵态清理与组件交互

- [types.ts](../../../../../jiuwenswarm/channels/web/frontend/src/genesis/workbench/types.ts)：
  - `WorkbenchExecutionSpanKind = 'reasoning' | 'note' | 'tool' | 'stage' | 'delegate'`
  - 新增 `WorkbenchDelegateSpanMeta`（`delegateId`、`targetAppId`、`targetAppName`、`targetTabId`、`tier`、`assistantName`、`assistantSource`、`selection`、`modelEgressZone`、`egressDowngraded`、`datasetCount`、`rowCount`、`stepsUsed`、`errorCode`）
  - `WorkbenchExecutionSpan` 增补可选 `parentSpanId?: string` 与 `delegateMeta?: WorkbenchDelegateSpanMeta`。
- [useWorkbenchStore.ts](../../../../../jiuwenswarm/channels/web/frontend/src/genesis/workbench/useWorkbenchStore.ts)：
  - 收到 `ui.delegate_start` 时追加 `kind: 'delegate', status: 'running'` Span；收到 `ui.delegate_end` 时更新为 `'done' | 'error'` 并补齐 `durationMs` 与计数；
  - **幽灵态收口不变量**：在流结束、异常断连或用户点击停止的 `finally`/cleanup 路径中，自动将所有残留 `kind === 'delegate' && status === 'running'` 的 Span 收口为 `'error'`（停止时为 `'skipped'`）并计算耗时，杜绝卡片永远转圈。
- [WorkbenchSpanTimeline.tsx](../../../../../jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchSpanTimeline.tsx)：
  - 渲染前 $O(N)$ 分组，将 `parentSpanId` 命中某 `delegate` Span 的子工具条目归入其折叠内容区；
  - 头部使用原生 `<button type="button" aria-expanded={isExpanded}>` 支持键盘焦点与无障碍展开/收起；
  - 运行中自动展开、完成后自动折叠为单行高信息密度摘要（`[财务系统 · 财务对账专员（官方强制）· 148 条 · 4.2s]`）；仅在 `egressDowngraded` 或受限内网/本地模式时显示克制的“内网合规”标签，日常无限制场景不制造视觉噪声；
  - 对 3 类治理阻断（`DELEGATE_NO_COMPLIANT_MODEL`、`FORCED_TARGET_UNAVAILABLE`、`ENTERPRISE_RESOLUTION_EXPIRED`）在错误提示区直接呈现触发限制的应用名称与明确恢复动作（不隐藏在 Tooltip 中）。

#### 5.5.3 诊断可观测性（`[workbench.diag]`）

新增两个固定结构化脱敏日志阶段（绝不记录原始记录值、表单值、Cookie 或凭据）：

- `[workbench.diag] session=... turn=... req=... stage=egress participants=... allow_external=... max_zone=... model_zone=... downgraded=... vision_allowed=... restricting=...`
- `[workbench.diag] session=... turn=... req=... stage=delegate delegate_id=... target_app=... target_tab=... tier=... source=... binding=... selection=... egress_zone=... steps=... datasets=... evidence_level=... status=... reason=... ms=...`

---

## 6. 实施顺序与任务拆分

| 步骤 | 目标模块 | 核心交付内容 | 依赖 |
|---|---|---|---|
| **I-01** | `egress_policy.py` + `runtime_bridge.py` + `resume_ticket.py` | 实现 `CrossSystemEgressEnvelope`（单调收紧）、`get_available_models()` 候选汇聚与合规模型筛选、回合级合规模型绑定（隔离缓存外网模型）、S4 视觉出境门禁、与 `check_cross_app_write_boundary` 策略统一 | 无 |
| **I-02** | `execution_contract.py` + `resume_ticket.py` | 新增 `route="tab_delegate"` 最小权限白名单（物理禁再委派/禁跨页签/禁静默写）；主控 `multi_source` / `action` 按需开放 `workbench_delegate_tab_task`；`WaitingTabStep` 增补 `delegate_*` 与 `policy_digest` 可选字段 | I-01 |
| **I-03** | `tab_delegation.py` | 实现 `resolve_target_tab_assistant` + 原子包验签加载 `LoadedSpecialistBundle`、`decide_tab_execution_tier`（`L0/L1/L2` + `forced` 不可绕过）、`TabPinnedToolProxy`、`TabTaskDelegateEngine`、`TabDelegateReceipt` 5 重清洗与 `TurnEvidence` 自动登记 | I-01, I-02 |
| **I-04** | `multi_source.py` + `runtime_bridge.py` | 在 `Phase 2A` 接入全回合出境交集与回合级合规模型绑定、三层执行阶梯、动态新增参与方单调收紧、`workbench_delegate_tab_task` 工具桥接、Spoke 暂停 + 续跑 TOCTOU 重验、以及 `ui.delegate_start`/`end` SSE 发射 | I-03 |
| **I-05** | `types.ts` + `useWorkbenchStore.ts` + `WorkbenchSpanTimeline.tsx` + `zh.json` / `en.json` | 落地 `kind='delegate'` 可访问折叠委派卡片、流断连/取消幽灵态收口、双语状态与可操作治理拦截文案 | I-04 |
| **I-06** | 单元/集成测试 + 前端测试 | 落地完整回归矩阵（`MT3-V-01..MT3-V-12`），完成 `/review-fix-rereview` 闭环 | I-01..I-05 |

---

## 7. 兼容性、迁移与回滚边界

- **向后兼容**：
  - 单系统本地个人应用（`local:*`）无新增企业出境限制，保持现有行为与零额外开销；单系统企业应用开启 `allow_external_transfer=false` 时同样获得回合级出境锁定保护。
  - `WaitingTabStep` 与 `WorkbenchExecutionSpan` 所有新增字段均带安全默认值（`None` / `undefined`），历史 `messages.json` 与 Phase 2 票据 100% 兼容反序列化。
  - 独立离线/未登录启元平台环境：`ManagedDistributionStore` 无缓存时，个人 `local:*` 应用继续走 `local-default-general` 与 `local_default` 策略，不误阻断。
- **可观测降级与开关**：
  - 提供配置开关 `workbench.tab_delegation.enabled`（默认 `True`）；即使临时关闭 L2 委派执行，**出境交集校验、视觉出境门禁与 `forced` blocker 门禁依然生效**（安全红线不可通过特性开关绕过）。

---

## 8. 验证与验收矩阵（`MT3-V-01..MT3-V-12`）

本阶段仅定义验收标准与通过条件，实际执行与证据由开发阶段（`jw-dev`）归档至 Feature 文档：

| 编号 | 验证场景 | 预期行为与硬通过条件 |
|---|---|---|
| **MT3-V-01** | **强制官方助理不可绕过** | 系统 B 配置企业 `selection="forced"` 专用助理：即使系统 B 存在个人 `ObservedRecipe`，路由判定也必须锁定该强制助理（仅允许其自身声明的 `embedded_flow` 走 L0，否则强制走 L2），不得降级到 Hub 通用采集。 |
| **MT3-V-02** | **强制目标不可用 / 吊销 / 策略过期 Fail-Closed** | 系统 B 的 `forced` 包未就绪、摘要不匹配、已被 C4 吊销或 C2 解析过期：`resolve_target_tab_assistant` 返回非空 `blockers`（`FORCED_TARGET_UNAVAILABLE` / `ENTERPRISE_RESOLUTION_EXPIRED`），主控立即阻断并返回带应用名的可操作双语 `detail_key`，0 次浏览器或模型请求。 |
| **MT3-V-03** | **三层执行阶梯精准路由（L0 / L1 / L2）** | ① 非强制目标命中 `ObservedRecipe` → 走 L0（0 次委派模型调用）；② 无领域专用助理的标准查数目标 → 走 L1（复用 Phase 1 采集）；③ 已就绪领域专用助理（非通用兜底）→ 走 L2 `TabTaskDelegateEngine`；④ `action` 路由跨标签调用 `workbench_delegate_tab_task` 正常工作。 |
| **MT3-V-04** | **物理防递归、单页签硬锁与最小权限（`max_depth == 1`）** | ① `route="tab_delegate"` 工具集不含 `workbench_delegate_tab_task`、`workbench_open_tab`、`workbench_switch_target`、`browser_type`、`workbench_propose_fill_plan`；② `current_depth >= 1` 预检必抛 `DELEGATE_RECURSION_FORBIDDEN`（403）；③ `TabPinnedToolProxy` 强制忽略模型传入的其他 `tab_id`；④ 助理 `allowed_tools=[]` 保持零权限（P6-09）。 |
| **MT3-V-05** | **跨系统全链路出境交集（当前默认合规放行 + 外网模型不静默切模阻断 + VLM 门禁）** | ① 当前默认模型为启元内网模型（来自 `get_available_models()`）或本地模型：系统 A 允许外网 ∩ 系统 B 禁止出境 → 放行执行，同时外网 VLM `vision_allowed=False` 禁止截图外发，`[workbench.diag] stage=egress` 记录 `vision_allowed=false`；② 会话回合 1 缓存外网模型，回合 2 跨系统访问禁出境系统 B（即使候选列表里有内网模型）→ **绝不自动静默切模**，立即抛出 `DELEGATE_MODEL_EGRESS_FORBIDDEN`（403，附 `restricting_app_names` 与 `suggested_compliant_models`），0 次向外部 LLM 发送系统 B 数据。 |
| **MT3-V-06** | **无合规模型时 Fail-Closed 阻断** | 跨系统交集要求 `intranet`/`local`，且所有配置及叠加源中仅有外网模型：立即抛出 `DELEGATE_NO_COMPLIANT_MODEL`（422，附 `restricting_app_names`），0 次向外部 LLM 发送系统 B 数据的请求。 |
| **MT3-V-07** | **与 Phase 2 跨边界写回策略统一** | 企业系统 A 数据尝试预填至个人 `local:*` 应用时，由 `CrossSystemEgressEnvelope.allow_org_to_local_write=False` 统一拦截 `WORKBENCH_CROSS_BOUNDARY_WRITE_BLOCKED`；仅当企业策略显式放行时允许生成预填审批卡。 |
| **MT3-V-08** | **回执 5 重防注入、防越权数据集与 `lookup_hints` 过滤** | ① 输出夹带 `verified_complete` / `write_committed` → `DELEGATE_RESERVED_FIELD_FORBIDDEN`；② 输出含外发 URL 或 Bearer Token / 本机路径 → `DELEGATE_EXFILTRATION_BLOCKED`；③ 引用不属于 `target_app_id` 的 `dataset_id` → 拒绝挂载；④ `lookup_hints` 含敏感键或超 2 KiB → 拒绝/剥离；⑤ 超时/超步数/取消及时释放池锁并记录 `ui.delegate_end(error)`。 |
| **MT3-V-09** | **Spoke 数据面自动登记 `TurnEvidence` 与反幻觉保障** | Spoke 采集结果由宿主自动验真 `records_sha256` 并登记入 `collector.evidence.sources` / `checked_datasets`；当 `coverage_status == "partial"` 时自动附加口径提示；Hub 最终统计必须经 SQL/计算工具输出，严禁采信 `summary` 自报数字。 |
| **MT3-V-10** | **Spoke 暂停续跑与 TOCTOU 策略重验** | ① 正常续跑：系统 A 采集完成、Spoke B 暂停签发 `CrossTabResumeTicket`，用户确认后续跑 Spoke B，系统 A 采集次数保持为 1；② TOCTOU 场景：暂停期间系统 B 的强制助理被吊销或出境策略收紧为禁出境，续跑时重新校验立即触发最新阻断/合规模型锁定，绝不沿用过时绑定。 |
| **MT3-V-11** | **前端嵌套委派时间线、断连收口与双语回归** | ① `ui.delegate_start` + 带 `parent_span_id` 子工具 + `ui.delegate_end` 正确渲染为 `<button aria-expanded>` 可折叠卡片；② SSE 异常断连/点击停止时残留 `running` 委派卡片自动收口无幽灵转圈；③ 历史消息向后兼容；④ `npm run test:i18n-locales` 与 `tsc --noEmit` 全绿。 |
| **MT3-V-12** | **P6.4 既有零权限沙箱零回归** | 运行既有 P6.4 委派沙箱全套测试，确认 `ReadOnlyDelegateSandbox` 零改动、零回归。 |

---

## 9. 评审记录

| 日期 | 评审人 | 结论 | 摘要与后续动作 |
|---|---|---|---|
| 2026-12-26 | 待评审 | in-review | 初稿完成（覆盖三层路由、`workbench_delegate_tab_task`、出境交集与嵌套时间线）。 |
| 2026-12-26 | caoshouling | approved | 用户确认 Q-01（默认按当前默认/已选模型执行，不合规或报错绝不自动静默切模，直接 Fail-Closed 提示用户手动切换）与 Q-02（L2 仅只读导航+采集+表单探测，写回仍经主控 Phase 2 审批卡），批准迁入 `designs/active/` 进入实现。 |
