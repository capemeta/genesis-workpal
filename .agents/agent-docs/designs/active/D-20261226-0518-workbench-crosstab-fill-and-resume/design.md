---
type: D
files: []
id: D-20261226-0518-workbench-crosstab-fill-and-resume
title: 应用助手跨标签表单预填护栏与轻量断点续跑（Phase 2）详细设计
slug: workbench-crosstab-fill-and-resume
status: in-development
stage: active
approved-date: 2026-12-26
author: caoshouling
author_email: 1046757614@qq.com
reviewers: []
created: 2026-12-26
updated: 2026-12-26
domain: harness
modules:
  - jiuwenswarm/genesis_workbench
  - jiuwenswarm/channels/desktop/electron
  - jiuwenswarm/channels/web/frontend
tags:
  - workbench
  - multi-tab
  - fill-plan
  - fill-guard
  - resume-ticket
  - phase2
scope: 跨系统单条/轻量表单预填（target_tab_id + Electron 权威 target_fill_guard + 先切页高亮预填）、批量 A->B 流程发现与外流护栏、以及会话级轻量断点续跑票据 CrossTabResumeTicket（不引入跨进程状态机，不含 Phase 3 领域专助委派）
related:
  - D-20261226-0340-workbench-multitab-pool-and-multisource
  - D-20261224-0905-workbench-menu-navigation-engine
---

# 应用助手跨标签表单预填护栏与轻量断点续跑（Phase 2）详细设计

## 1. 设计定位与阅读说明

本设计承接总体架构 [跨系统多标签协同与助理委派架构设计_2026-12-25.md](../../../../../docs/workpal/应用助理/跨系统多标签协同与助理委派架构设计_2026-12-25.md) 与 Phase 1 详细设计 [D-20261226-0340-workbench-multitab-pool-and-multisource](../../active/D-20261226-0340-workbench-multitab-pool-and-multisource/design.md)（已落地于 [F_20261226_0455_workbench-multitab-phase1](../../../features/F_20261226_0455_workbench-multitab-phase1.md)），为 **Phase 2（跨标签表单预填护栏 + 轻量断点续跑）** 提供代码级可落地的接口、数据结构、安全不变量与验收设计。

阅读顺序：§2 明确问题与范围 → §4 审阅核心取舍（为何复用 Electron `inspectPage` 而不另造第二套 `fillGuard`，为何 `CrossTabResumeTicket` 仅存会话内存）→ §5 查阅类/消息/状态机契约 → §6–§8 核对实施顺序与验证矩阵。

## 2. 背景、目标与范围

### 2.1 背景与问题（基于当前代码核实）

1. **跨标签表单预填存在两个结构性断层**：
   - `workbench_toolset.py:workbench_propose_fill_plan`（L585）仅接收 `fill_plan` / `risk_findings` / `requires_human_submit`，既无 `target_tab_id` / `target_app_id` / `source_dataset_id`，也无法校验模型生成的 `field_id` 是否来自真实目标页。
   - Electron `workbench_views.cjs:applyFillPlan`（L2122）依赖本进程 `entry.fillGuards`（由 `inspectPage(tabId)` 在同一 `tabId` 上打标 `[data-genesis-field-id]` 并签发一次性 UUID，页面 `did-start-navigation` 自动清空）。当前前端 `useWorkbenchStore.ts`（L4255、L4419）强绑定主标签 `pageSnapshot?.fillGuard` 与 `tab.tabId`，既无法为次标签 B 签发权威 `target_fill_guard`，也无法切换并高亮预填/撤销次标签 B；且 `workbench_views.cjs` 对从未切到前台的后台新开标签仅 `setVisible(false)` 未初始化视口尺寸，直接调用 `inspectPage` 时 `getBoundingClientRect()` 可能返回 `0×0`。
2. **多系统串行采集/导航中断后重复劳动**：
   - Phase 1 的 `multi_source.py` 在系统 A 采集完 `ds_A` 后，若系统 B 触发 `choose_menu` / `confirm_menu` / `continue_on_current_page`，用户在 Turn 2 确认恢复时会重新执行 Stage-1 LLM 规划（可能产生规划漂移）并**重新采集系统 A**，在慢接口或分页系统上增加数秒至数十秒等待。
3. **批量 A→B 流程发现缺口**：
   - `callable_flows.py:discover_callable_flows`（L182）当前仅读取 `read_target_tabs`（主标签与显式 `@` 引用标签），未自动纳入 Phase 1 已零信任鉴权的 `authorized_open_tabs`，也缺企业受控域向个人自建 `local:*` 应用写入的保守拦截。

### 2.2 目标与关键场景

| 场景 / 触发条件 | 当前行为 | 目标行为 / 可观察变化 |
| --- | --- | --- |
| **S-01 单条跨标签预填（当前页 A → 表单 B）**：用户在系统 A 对话框要求把当前记录填入系统 B 某表单页 | 无法读取 B 的 `fillGuard`，预填卡只能尝试填主标签 A 且必然失配 | 宿主解析并按需导航 Tab B，经 Electron 权威采集 Tab B 表单与 `target_fill_guard`，在 A 抽屉展示带目标系统徽章的预填卡；用户点击「切换至「系统 B」并高亮预填」后先切页至 B、核验指纹、蓝色高亮预填并拦截提交，支持在 B 上一键撤销 |
| **S-02 多源统计后预填（A/A+B 取数计算 → 表单 B）**：要求统计系统 A（或 A+B）结果并填入系统 B 汇总表单 | `multi_source` 不支持写入目标表单 | `multi_source` 采集并经 SQLite 算完确定性结果后，宿主导航并采集目标表单 `target_fill_guard`，Stage-3 仅额外开放 `workbench_propose_fill_plan`（绝不开放裸点/裸填工具），将精确汇总值映射为受护栏预填卡 |
| **S-03 预填前目标页漂移/切走**：生成预填卡后、用户点击预填前，Tab B 发生跳转、刷新或关闭 | 无跨标签护栏校验 | Electron `applyFillPlan` 命中 `FILL_PLAN_STALE`（或标签已关闭），前端拒绝填入并明确提示「目标页面已变化，请切回目标表单页后重试」，零误填 |
| **S-04 跨标签权限最小交集阻断**：主标签 A 为 `guided_auto` 但目标应用 B 为 `read_only`（或反向） | 仅检查主标签模式 | 前后端均按 `min(primary_mode, target_mode)` 校验，任一端为只读即阻断跨标签预填/写回并清晰说明原因 |
| **S-05 批量 A→B 复用已保存流程**：用户已录制系统 B 单条录入流程，要求把系统 A 数据批量录入 B | 未 `@` 引用 B 时无法自动发现 B 的流程 | `discover_callable_flows` 自动纳入唯一匹配/已钉选的 `authorized_open_tabs`，经 `wfp_*` 提案卡强制走「前 3 条试跑 → 人工核验 → 批量执行」 |
| **S-06 串行中断轻量断点续跑**：A 采集完成后 B 触发 `choose_menu`/`confirm_menu`/`continue_on_current_page` | Turn 2 重跑 Stage-1 规划并重抓 A | Turn 1 签发 `CrossTabResumeTicket`（`ctrt_*`）；Turn 2 校验票据/权限/`ds_A` SHA-256 一致后跳过 Stage-1 与 A 重抓，直接续跑 B 并支持链式续跑至 C；最终报告如实展示各源 `captured_at` |
| **S-07 票据过期、重放或源数据失效**：票据超 30m、被二次提交、或对应 `ds_*`/权限失效 | 不适用 | 服务端拒绝重放或降级为干净重采（日志显式记录原因），不产生脏数据或崩溃 |

### 2.3 本次范围与非目标

- **本次包含**：
  1. 回合级目标表单采集 RPC（`browser.inspect_form.requested` + `POST /api/v1/genesis/workbench/form-inspected` + `workbench_views.cjs` 未激活后台标签零尺寸布局兜底）。
  2. `workbench_inspect_target_form` 工具、`workbench_propose_fill_plan` 跨标签扩展、`ui.fill_plan` 扩展协议、`TaskIntent.fill_target`（`TabFillTarget`），以及前端跨标签预填卡（先切页再高亮预填 + 撤销绑定目标标签 + 审计日志）。
  3. `callable_flows.py` 自动接入 `authorized_open_tabs` 与企业受控域向 `local:*` 个人自建应用写回的保守门禁。
  4. `resume_ticket.py`（`CrossTabResumeTicket` / `CrossTabResumeStore`）与 `multi_source.py` / `runtime_bridge.py` / 前端恢复链路闭环。
- **本次不包含**：
  - Phase 3 领域专用助理委派引擎（`workbench_delegate_tab_task`、`assistants/resolver.py` `forced` 专助加载与多模型出境策略交集）。
  - 跨进程持久化断点状态机（服务重启后不尝试跨进程续跑，明示用户重跑）。
  - 绕过人工点击提交的静默跨系统提交。
  - 多源跨系统 `ObservedRecipe` 复合流程沉淀。

## 3. 设计约束、假设与待决问题

- **已确认约束与依赖**：
  - 复用 Phase 1 既有底座：[browser_pool.py](../../../../../jiuwenswarm/genesis_workbench/browser_pool.py)、[multi_source.py](../../../../../jiuwenswarm/genesis_workbench/multi_source.py)、[tab_opening.py](../../../../../jiuwenswarm/genesis_workbench/tab_opening.py)、[navigation/ask.py](../../../../../jiuwenswarm/genesis_workbench/navigation/ask.py)。
  - 复用 Electron 既有 IPC 通道 `workbench:inspect-page`、`workbench:apply-fill-plan`、`workbench:undo-last-fill`（[preload.cjs](../../../../../jiuwenswarm/channels/desktop/electron/preload.cjs#L174-L186)），不另造平行 DOM 注入或第二套 `fillGuard` 引擎。
  - 强制遵循既有国际化和隔离约定：前后端新增用户可见文案同步更新 `zh.json` / `en.json`；新增逻辑优先隔离在 `genesis_workbench/` 与 `src/genesis/workbench/`。
  - 聊天记录、预填卡、确认卡与审计账本 100% 收敛在主会话 A（`wb_session_A`）。
- **关键假设**：
  - 桌面端多标签操作运行在 Electron 内置工作台（`window.jiuwenDesktop.workbench` 可用）；Web 非桌面环境无法调用 `inspectPage` / `applyFillPlan`，须返回明确错误码 `DESKTOP_REQUIRED` 并降级为可读建议文本。
  - 单桌面实例 / 粘性会话拓扑：`CrossTabResumeStore` 与 `NavTokenStore`、`TabChoiceTokenStore` 同属会话内存态（与 Phase 1 拓扑假设一致）。
- **待决问题**：无（初稿两项待决问题已于 2026-12-26 由用户按最佳实践确认并收敛至设计正文）：
  1. **企业应用 → 个人自建 `local:*` 应用写回拦截（已确认，见 D-05）**：默认保守阻断（企业内部应用间、个人自建应用间正常放行）。
  2. **切页预填后目标页轻提示条（已确认，见 D-02 & §5.11）**：点击「切换至「系统 B」并高亮预填」切到 Tab B 后，在 `WorkbenchEmbeddedView` 的 `viewportRef` 上方流式布局槽位展示 `CrossTabFillBanner`（「已从「系统 A」预填 N 项 · 撤销 / 返回「系统 A」」），避免被 Electron 原生 `WebContentsView` 遮挡，原预填卡与聊天记录仍统一收敛在系统 A 抽屉。

## 4. 总体方案与设计取舍

### 4.1 方案概览

Phase 2 在 Phase 1 的多标签连接池与 `multi_source.py` 编排器之上叠加两条正交、极简的闭环机制：
1. **跨标签表单预填闭环**：Python 宿主通过回合级 `browser.inspect_form.requested` 请求前端调用 Electron 原生 `workbench:inspect-page(tab_B, {disableAutoVisual: true, sameOriginOnly: true})`，由 Electron 在 Tab B 上统一打标 `[data-genesis-field-id]` 并签发本进程权威 `fillGuard`；前端回传脱敏表单字段与 `fill_guard` 给后端，后端缓存于 `collector.inspected_target_forms[tab_B]`（**绝不向 LLM 暴露 `fill_guard`**），再校验模型调用 `workbench_propose_fill_plan` 产出的 `field_id` 合法性后，经 `ui.fill_plan` 下发带 `target_tab_id` + `target_fill_guard` 的预填卡；用户点击按钮后先切页至 Tab B 再调用 `applyFillPlan`。
2. **轻量断点续跑闭环**：在 `multi_source.py`（及 `action` 带 `fill_target` 的跨标签导航）执行过程中，每当后续步骤触发 `choose_menu` / `confirm_menu` / `continue_on_current_page` 暂停时，将已完成步骤的不可变 `dataset_id` + `records_sha256` + `captured_at` 与锁定后的 `TaskIntent` 打包为会话内存票据 `CrossTabResumeTicket`（`ctrt_*`），随 `turn.incomplete.recovery.resume_ticket_id` 下发；下一回合携带该票据恢复时，经权限与哈希双重校验后跳过 Stage-1 与已完成步骤，直奔暂停节点续跑。

```mermaid
flowchart TB
    subgraph TabA["主控会话 A (唯一聊天/交付真相源)"]
        User["用户在系统 A 抽屉发起任务 / 点击确认卡"]
        Store["useWorkbenchStore (SSE 监听 + 切页/预填/撤销)"]
    end

    subgraph Backend["Python Workbench Runtime"]
        Bridge["runtime_bridge.py (Turn 入口 + /form-inspected 回调)"]
        Resume["resume_ticket.py (CrossTabResumeStore · 内存 TTL 30m)"]
        MS["multi_source.py (Phase 2A 预检 / Phase 2B 续跑采集 / 导航目标表单)"]
        Tool["workbench_toolset.py (workbench_inspect_target_form / workbench_propose_fill_plan)"]
        Flows["callable_flows.py (authorized_open_tabs 发现 + wfp_* 批量护栏)"]
        DS["datasets/ds_*.json (SHA-256 不可变数据面)"]
    end

    subgraph Electron["Electron 主进程 (workbench_views.cjs)"]
        Inspect["inspectPage(tab_B, sameOriginOnly=true) -> 签发 entry.fillGuards[uuid]"]
        Apply["applyFillPlan(tab_B, items, guided_auto, guardId) -> 校验指纹 + 高亮 + undoStack"]
    end

    User -->|"POST /turn (+ nav_choice, resume_ticket_id)"| Bridge
    Bridge <-->|"签发 / 一次性消费 + 校验 ds_* SHA-256"| Resume
    Bridge --> MS
    MS -.->|"落盘 / 复用 ds_*"| DS
    MS -->|"SSE browser.inspect_form.requested"| Store
    Store -->|"IPC workbench:inspect-page(tab_B)"| Inspect
    Inspect -->|"forms + fillGuard"| Store
    Store -->|"POST /form-inspected"| Bridge
    Bridge -->|"缓存 fillGuard (不给 LLM)"| Tool
    Tool -->|"SSE ui.fill_plan (target_tab_id + target_fill_guard)"| Store
    Flows -->|"SSE ui.flow_proposal (wfp_*)"| Store
    User -->|"点击「切换至系统 B 并高亮预填」"| Store
    Store -->|"1. setActiveTabId(tab_B)  2. IPC applyFillPlan"| Apply
```

### 4.2 关键决策

#### D-01 复用 Electron `inspectPage` 签发 `target_fill_guard`（回合级异步回调，镜像 `browser.open.requested`）

- **选择与依据**：新增回合级 SSE 事件 `browser.inspect_form.requested` 与回调接口 `POST /api/v1/genesis/workbench/form-inspected`（结构完全镜像已验证稳定的 `browser.open.requested` + `POST /tab-opened`）。前端调用既有 `workbench:inspect-page(tabId, { disableAutoVisual: true, sameOriginOnly: true })` 直接在 Electron 主进程签发 `entry.fillGuards[uuid]` 并打标 `[data-genesis-field-id]`。同步在 `workbench_views.cjs:inspectPage` 中对尚未展示过（`width === 0`）的嵌入式后台 `WebContentsView` 临时赋予离屏默认布局尺寸（`1280×800`，保持 `setVisible(false)`），解决后台新开页 `getBoundingClientRect()` 返回 0 的隐患。
- **代价与成立条件**：增加一次 50–200ms 的局部 HTTP 回调；仅在 Electron 桌面客户端成立（Web 端明确返回 `DESKTOP_REQUIRED`）。
- **实现体现**：§5.2 `PendingFormInspect` / `FormInspectReceipt`、§5.3 协议、实施项 I-01/I-02、验证 `MT2-V-01`/`MT2-V-02`。
- **相关候选**：排除 R-01。

#### D-02 单条跨标签预填采用「先切页再高亮预填」，且权限取主/目标最小交集

- **选择与依据**：正式明确总体设计 §7 待决项——用户点击跨标签预填按钮时，前端先执行 `setActiveTabId(targetTabId)` 将系统 B 置于前台，再调用 `wb.applyFillPlan(targetTabId, items, 'guided_auto', guardId)`，确保「所见即所得」且用户立即看到蓝色高亮与琥珀色提交拦截框；同时撤销状态 `undoAvailableByTab[targetTabId]` 与 `undoTabLastFill` 均绑定目标标签，不误撤主标签 A。前后端同时按 `guided_auto ∩ target_mode` 执行最小权限校验。
- **代价与成立条件**：点击预填后焦点切到系统 B，用户若需继续在系统 A 对话需切回 Tab A；通过在 `WorkbenchEmbeddedView.tsx` 的 `viewportRef` 上方同级流式槽位挂载 `CrossTabFillBanner`（与既有 `showEmbeddedLiveBar` 相同流式机制，绝不使用会被原生 `WebContentsView` 遮挡的 `position: absolute` 浮层），提供一键「撤销」与「返回「系统 A」」快捷入口（已于 2026-12-26 经用户确认）。
- **实现体现**：§5.7 流程、实施项 I-05、验证 `MT2-V-02`/`MT2-V-03`/`MT2-V-04`。
- **相关候选**：排除 R-02。

#### D-03 通过统一 `TabFillTarget` 承接「当前页 A → 表单 B」与「多源汇总 → 表单 B」，不新增第 7 条路由

- **选择与依据**：在 `TaskIntent` 新增可选字段 `fill_target: TabFillTarget | None`（含 `app_hint`、`tab_id`、`menu_path`、`target_hint`）：
  - 若为简单 A 页读数 → B 填表（无需全量多表 SQL），走既有 `route="action"` + `fill_target`：宿主负责前置消歧、导航 B 到表单页并采集 `target_fill_guard`，Stage-3 `action` 代理调用 `workbench_propose_fill_plan(target_tab_id=tab_B)`（并开放 `workbench_inspect_target_form` 与只读 `workbench_inspect_dataset`/`workbench_list_datasets` 供按需刷新表单或查阅已有数据集）。
  - 若为「先从 A（或 A+B）全量采数/SQL 计算 → 再填入 B 表单」，走既有 `route="multi_source"` + `fill_target`：Stage-2 采数落盘并导航/采集 B 的 `target_fill_guard`，Stage-3 在 `_COMPUTE_AND_DELIVER` 基础上**仅额外开放 `workbench_propose_fill_plan`**（仍严格禁止 `browser_click`/`browser_type`），保证填进表单的数字 100% 来自不可变 SQLite 计算结果。
- **代价与成立条件**：`TaskIntent` 增加 1 个可选子模型；需在 `TaskIntent.gaps()` 中区分含 `fill_target` 的 `multi_source` 交付终态（满足 SQL 汇总 + `fill_plan` 即可，不强求再额外生成文件）。
- **实现体现**：§5.2 `TabFillTarget`、§5.4 工具门控、实施项 I-03、验证 `MT2-V-01`/`MT2-V-05`。
- **相关候选**：排除 R-03。

#### D-04 `CrossTabResumeTicket` 采用会话内存态 + 磁盘数据集哈希校验（不建持久化状态机）

- **选择与依据**：已完成的源数据集 `ds_*` 本就通过原子落盘与 `seal` 存于 `entry.session_dir/datasets/`。续跑票据只需在 `WorkbenchSessionEntry` 内存中保存轻量指针（TTL 30 分钟、单次消费、与 `nav_token` 交叉绑定），恢复时重读磁盘 `load_dataset()` 并比对 `records_sha256` 与实时应用授权。服务端进程重启时，内存态 `NavTokenStore` 与 `CrossTabResumeStore` 同步清空，客户端收到 `workbenchPlan.expired` 清晰提示重跑，零半残状态。
- **代价与成立条件**：后端重启后无法跨进程续跑（但已生成的 `ds_*` 仍保留在会话目录）；已满足桌面端单会话交互 99% 以上的中断恢复场景。
- **实现体现**：§5.2 `CrossTabResumeStore`、§5.6 状态机、实施项 I-04、验证 `MT2-V-06`/`MT2-V-07`/`MT2-V-08`。
- **相关候选**：排除 R-04。

#### D-05 跨系统写回域边界保守拦截（企业受控域 → 个人自建 `local:*`）

- **选择与依据**：在 Phase 3 接入平台级完整 `allow_external_transfer` 策略表之前，Phase 2 在 `workbench_propose_fill_plan` 与 `callable_flows.py:build_proposal_from_dataset` 均接入统一校验 `check_cross_app_write_boundary(source_app_ids, target_app_id)`：若任一来源为非 `local:*` 企业目录应用而目标应用为 `local:*` 个人自建应用，默认拒绝生成写回提案（返回 `WORKBENCH_CROSS_BOUNDARY_WRITE_BLOCKED`），防止企业业务数据借自动填表外泄至个人自建站点；同企业目录应用间与 `local:*` 内部互填不受限。
- **代价与成立条件**：企业应用默认不可向个人自建测试站自动填表（已于 2026-12-26 经用户确认采用保守默认）；后续 Phase 3 接入企业 `allow_external_transfer` 字段后可按策略精细放行。
- **实现体现**：§5.11 安全边界、实施项 I-03、验证 `MT2-V-09`。

### 4.3 替代方案与排除理由

| 候选 / 关联决策 | 候选目的与关键差异 | 拒绝或暂缓原因 | 重新评估条件 |
| --- | --- | --- | --- |
| R-01 / D-01 在 `target_mcp_wrapper.cjs` 用 Playwright 自造 `fillGuard` | 免去一次经前端转 Electron 的 `inspectPage` 回调 | 与 `workbench_views.cjs` 的 `entry.fillGuards` / `did-start-navigation` / `undoStack` 彻底割裂，形成两套 DOM 注入与两套护栏状态，维护和一致性风险极高 | 仅当未来彻底废弃 Electron `workbench_views.cjs` 改为纯 Playwright 填表时重评 |
| R-02 / D-02 后台静默填入 Tab B 后再切页展示 | 减少一次视觉切换停顿 | 后台盲填时用户看不到页面当时状态，且若页面正弹登录框/遮罩容易引发困惑；总体设计 §7 已推荐「先切页再高亮预填」 | 仅在用户明确要求批量后台流水线时（已由 `callable_flows` `wfp_*` 承接） |
| R-03 / D-03 新增第 7 条 `route="cross_tab_fill"` 路由 | 将跨标签取数填表独立为全新规划路由 | 与 `action`、`multi_source` 高度重叠，徒增 Stage-1 分类歧义与 `TaskIntent` 分支复杂度 | 当跨标签写回演进为多目标表同时填报编排时再评估独立路由 |
| R-04 / D-04 将 `CrossTabResumeTicket` 持久化到 SQLite / 磁盘 | 试图支持后端进程崩溃重启后继续原中断点 | 伴随的 `NavTokenStore` / `TabChoiceTokenStore` / 浏览器租约均为内存态，单持久化票据无法真正续跑且徒增崩溃清理复杂度 | 仅当企业版演进为无状态多 Pod 水平飘移架构时统一外置存储 |

## 5. 详细设计

### 5.1 模块责任与关键不变量

- **`jiuwenswarm/genesis_workbench/resume_ticket.py`（新增）**：唯一维护 `CrossTabResumeTicket`、`CompletedTabStep`、`WaitingTabStep`、`CrossTabResumeStore` 与 `PendingFormInspect` / `FormInspectReceipt` / `InspectedTargetForm` 契约模型。不接触浏览器，不直接写业务日志。
- **`jiuwenswarm/genesis_workbench/multi_source.py`（修改）**：在 Phase 2A/2B 接入 `CrossTabResumeTicket`（跳过已验证完成步骤、在暂停处签发新票据支持链式多段中断）；新增 `resolve_and_prepare_fill_target(...)` 统一处理 `TabFillTarget` 的标签解析、导航与目标表单 `fillGuard` 采集。
- **`jiuwenswarm/genesis_workbench/runtime_bridge.py`（修改）**：注册 `POST /api/v1/genesis/workbench/form-inspected` 回调端点；在 `WorkbenchSessionEntry` 持有 `pending_form_inspect` 与 `resume_tickets`；在 `POST /turn` 受理 `resume_ticket_id` 并执行 Stage-1 跳过与已采集数据集复验回注；为 `discover_callable_flows` 传入授权 `open_tabs` 映射。
- **`jiuwenswarm/genesis_workbench/workbench_toolset.py`（修改）**：新增 `workbench_inspect_target_form` 工具；扩展 `workbench_propose_fill_plan` 支持 `target_tab_id` / `source_dataset_id`、服务端 `inspected_target_forms` 字段白名单校验与域边界拦截。
- **`jiuwenswarm/genesis_workbench/execution_contract.py`、`task_planning.py` & `verification.py`（修改）**：新增 `TabFillTarget`；在 `TurnEvidence` 新增 `fill_plan_target_tab: str | None` 与 `fill_plan_count: int` 供 `TaskIntent.gaps(evidence)` 纯粹校验（不破坏 `gaps()` 签名）；更新 `TaskIntent.parse()` 放行 `fill_target` 相关 `covered` 片段与 `multi_source + fill_target` 1..4 源组合；在 `route="multi_source"` 存在 `fill_target` 且 `guided_auto` + `fill` 权限时仅额外开放 `workbench_propose_fill_plan`；在 `route="action"` 开放 `workbench_inspect_target_form` 及只读 `workbench_inspect_dataset` / `workbench_list_datasets`。
- **`jiuwenswarm/channels/desktop/electron/workbench_views.cjs`（修改，轻量 <20 行）**：在 `inspectPage(tabId, options)` 入口，若目标为嵌入式且尚未分配视口尺寸（`bounds.width <= 0 || bounds.height <= 0`）的隐藏 `WebContentsView`，在保持 `setVisible(false)` 的前提下临时赋予 `{x: 0, y: 0, width: 1280, height: 800}` 布局尺寸，并在注入脚本读取 `getBoundingClientRect()` 前触发一次同步 reflow（`void document.body?.offsetHeight`），确保后台新开页的可见性判定稳定返回非零尺寸。
- **`jiuwenswarm/channels/web/frontend/src/genesis/workbench/`（修改）**：处理 `browser.inspect_form.requested` SSE 回调、扩展 `ui.fill_plan` 与 `WorkbenchAssistantMessage` 跨标签目标元信息、实现先切页再预填与目标页撤销、透传 `resume_ticket_id`、更新 `zh.json` / `en.json`。

**七条必须保持的详细不变量**：
1. **`I-P2-1`（`fillGuard` 不可伪造与模型不可见）**：`target_fill_guard` 由 Electron `workbench_views.cjs` 签发并由 Python 服务端缓存，绝不出现在 LLM 提示词或工具返回 JSON 中；LLM 只能引用 `inspected_target_forms[tab_id].valid_field_ids` 中的真实 `field_id`。
2. **`I-P2-2`（先切页、验指纹、不自动提交）**：跨标签单条预填点击时，前端先切到 `target_tab_id`，再携 `target_fill_guard` 调 Electron `applyFillPlan`；任何 URL 漂移、导航递增或字段变更均触发 `FILL_PLAN_STALE` 硬拒绝；绝不触发提交按钮点击。
3. **`I-P2-3`（跨标签写权限最小交集）**：仅当 `primary_mode == "guided_auto"` **且**目标标签对应应用模式为 `"guided_auto"` **且** `fill` 权限在 `collector.runtime_permissions` 中时，才允许采集目标表单护栏与执行预填。
4. **`I-P2-4`（企业向个人自建域防外流）**：当来源数据集或主控上下文来自企业目录应用（非 `local:*`）且目标为 `local:*` 个人自建应用时，默认阻断 `fill_plan` 与 `wfp_*` 写回提案（`WORKBENCH_CROSS_BOUNDARY_WRITE_BLOCKED`）。
5. **`I-P2-5`（续跑票据单次原子消费、Prompt 一致性与交叉绑定）**：`CrossTabResumeTicket` 仅在 `recovery.action in {"choose_menu", "confirm_menu", "continue_on_current_page"}` 时签发，仅能在同一 `(wb_session_id, owner_key)` 内消费一次；恢复时必须满足 `user_prompt.strip() == ticket.original_prompt.strip()`（用户改写需求立即作废旧票据重走 Stage-1），且若 `waiting_step.nav_token` 非空则必须与 `nav_choice.token` 严格相等；`edit_prompt` / `retry` / `choose_tab` 绝不回传 `resume_ticket_id`。
6. **`I-P2-6`（复用数据集完整性与活权复验）**：消费票据复用 `CompletedTabStep.dataset_id` 前，必须通过实时 `authorized_open_origins` 复验应用权限，并重读磁盘核对 `stored["records_sha256"] == step.records_sha256`；任一不符即作废票据并安全退化。
7. **`I-P2-7`（单标签行为零回归）**：未传 `target_tab_id`（或 `target_tab_id == context_tab_id`）的原有主标签预填、撤销及无 `resume_ticket_id` 的单/多系统流程保持 100% 向后兼容。

### 5.2 关键类与函数设计

#### 5.2.1 新增模块 `jiuwenswarm/genesis_workbench/resume_ticket.py`

```python
RESUME_TICKET_PATTERN = r"^ctrt_[a-f0-9]{24}$"
FORM_INSPECT_ID_PATTERN = r"^wbi_[a-f0-9]{32}$"
_RESUME_TICKET_TTL_S = 30 * 60.0
_MAX_RESUME_TICKETS_PER_SESSION = 8
_FORM_INSPECT_TIMEOUT_S = 15.0

class FormInspectField(BaseModel):
    model_config = ConfigDict(extra="ignore")
    fieldId: str = Field(min_length=1, max_length=64)
    tag: str = Field(default="input", max_length=32)
    inputType: str = Field(default="text", max_length=32)
    name: str = Field(default="", max_length=80)
    label: str = Field(default="", max_length=80)
    placeholder: str = Field(default="", max_length=120)
    required: bool = False
    disabled: bool = False
    currentValue: str = Field(default="", max_length=300)
    options: list[dict[str, str]] = Field(default_factory=list, max_length=40)

class FormInspectReceipt(BaseModel):
    model_config = ConfigDict(extra="forbid")
    wb_session_id: str = Field(min_length=1, max_length=80)
    turn_id: str = Field(pattern=r"^wbt_[a-f0-9]{12}$")
    inspect_id: str = Field(pattern=FORM_INSPECT_ID_PATTERN)
    tab_id: str = Field(pattern=TAB_ID_PATTERN)
    url: str = Field(default="", max_length=2048)
    title: str = Field(default="", max_length=200)
    fill_guard: str | None = Field(default=None, max_length=80)
    forms: list[FormInspectField] = Field(default_factory=list, max_length=100)
    error: str | None = Field(
        default=None,
        pattern=r"^(FORM_INSPECT_FAILED|DESKTOP_REQUIRED|TAB_NOT_FOUND|TAB_BUSY|ORIGIN_MISMATCH)$",
    )

@dataclass(frozen=True)
class PendingFormInspect:
    turn_id: str
    inspect_id: str
    tab_id: str
    expected_origins: tuple[str, ...]
    future: asyncio.Future[FormInspectReceipt]

@dataclass(frozen=True)
class InspectedTargetForm:
    """Server-side authoritative cache of one inspected target tab form (fill_guard never sent to LLM)."""
    tab_id: str
    app_id: str
    app_name: str
    url: str
    url_path: str
    title: str
    fill_guard: str
    valid_field_ids: frozenset[str]
    forms_for_prompt: tuple[dict[str, Any], ...]  # Desensitized, SECRET_FIELD_RE filtered
    inspected_at: float

@dataclass(frozen=True)
class CompletedTabStep:
    step_index: int
    alias: str
    tab_id: str
    app_id: str
    app_name: str
    menu_path: tuple[str, ...]
    dataset_id: str
    records_sha256: str
    source_kind: str
    total_records: int
    columns: tuple[str, ...]
    column_labels: dict[str, str]
    coverage_status: str
    captured_at: str

@dataclass(frozen=True)
class WaitingTabStep:
    step_index: int | None  # 0..len(tab_plans)-1 表示采集步骤；None 表示 fill_target 导航暂停
    alias: str
    tab_id: str
    app_id: str
    app_name: str
    pause_kind: Literal["nav_choice", "manual_continue", "fill_target_nav"]
    nav_token: str | None = None

@dataclass
class CrossTabResumeTicket:
    ticket_id: str
    session_id: str
    owner_key: str
    exec_mode: str
    original_prompt: str
    intent_dump: dict[str, Any]
    resolved_tabs: tuple[tuple[str, str, str], ...]
    completed_steps: tuple[CompletedTabStep, ...]
    waiting_step: WaitingTabStep
    created_at: float
    consumed: bool = False
```

`CrossTabResumeStore` 方法签名：
- `issue(*, session_id: str, owner_key: str, exec_mode: str, original_prompt: str, intent_dump: dict[str, Any], resolved_tabs: list[tuple[str, str, str]], completed_steps: list[CompletedTabStep], waiting_step: WaitingTabStep) -> str`：签发 `ctrt_<24hex>`，按 LRU 维持每会话上限 8 张，清理超时票据。
- `consume(*, ticket_id: str, session_id: str, owner_key: str, user_prompt: str, nav_token: str | None = None) -> CrossTabResumeTicket | None`：单次原子消费；校验存在、未过期（≤1800s）、未消费、归属 `(session_id, owner_key)`、`user_prompt.strip() == ticket.original_prompt.strip()`、且若 `waiting_step.nav_token` 非空则必须与 `nav_token` 严格相等；任一项不符立即作废该票据并返回 `None`（不重放）。

#### 5.2.2 `task_planning.py` 新增 `TabFillTarget`

```python
class TabFillTarget(StrictModel):
    app_hint: str = Field(min_length=1, max_length=80)
    tab_id: str | None = Field(default=None, pattern=TAB_ID_PATTERN)
    menu_path: list[str] = Field(default_factory=list, max_length=4)
    target_hint: str | None = Field(default=None, max_length=100)
    goal_hint: str = Field(default="", max_length=200)
```

挂载在 `TaskIntent` 上：`fill_target: TabFillTarget | None = None`（仅允许 `route in {"action", "multi_source"}` 时非空；其他路由校验拒绝；且在 `route == "action"` 上 `navigation` 与 `fill_target` 互斥，不可同时非空以避免双导航目标歧义）。

**`TaskIntent.parse()`、`TurnEvidence` 与终态守卫（已核实 `task_planning.py:868/1045` 与 `runtime_bridge.py:5703`）**：
- `TaskIntent.parse()`：
  - 当 `route == "multi_source"` 且 `fill_target is None`：保持既有 `2 <= len(tab_plans) <= 4` 与 `goal.kind in {"multi_source", "chart", "docx", "xlsx", "pptx"}`；
  - 当 `route == "multi_source"` 且 `fill_target is not None`：放宽至 `1 <= len(tab_plans) <= 4`（覆盖「从系统 A 查数 → 填到系统 B 表单」的 1 源写回场景），`goal.kind` 额外放行 `"action"`（要求至少包含 `"multi_source"` 或 `"action"` 之一），并将 `fill_target.app_hint` 与 `fill_target.menu_path` 一并标入 `covered` 防误触发 `_check_unaccounted_safety_invariants`；
  - 当 `route == "action"` 且 `fill_target is not None`：同样将 `fill_target.app_hint` 与 `fill_target.menu_path` 标入 `covered`。
- `TurnEvidence`（`verification.py`）新增只读事实字段 `fill_plan_target_tab: str | None = None` 与 `fill_plan_count: int = 0`（由 `workbench_propose_fill_plan` 写入），保持 `TaskIntent.gaps(self, evidence: TurnEvidence)` 签名零破坏：
  - `TaskIntent.gaps(evidence)` 在 `route == "multi_source"` 下：要求 `len(evidence.sources) >= len(self.tab_plans)`；若 `self.fill_target is not None`，要求 `evidence.fill_plan_count > 0`，且当 `len(self.tab_plans) >= 2` 时须至少有 1 份 `sql_query`（1 源写回不强迫 LLM 跑无意义的 `SELECT *`）；
  - `workbench_toolset.py:can_deliver_multi_source_observed` 同步放行「`intent.fill_target is not None` 且 `self.evidence.fill_plan_count > 0` 且（`len(intent.tab_plans) == 1` 或已存在 `sql_query`）」；
  - 宿主摘要衔接（`runtime_bridge.py:5413/5703`）：当 `route == "multi_source"` + `fill_target` 完成且 `status == "observed"`、同时无 `sql_summaries`（1 源直接预填）时，后端写入确定性 `verification["host_summary"]`（复用既有 `host_summary` 协议，例如「已基于「系统 A」（N 条）生成「系统 B」表单预填建议（M 项），请复核后点击切页预填。」），仍坚持 `allow_text=False` 防模型自由文本数字幻觉。

#### 5.2.3 跨系统写边界校验函数（`multi_source.py`）

```python
def check_cross_app_write_boundary(
    *,
    source_app_ids: Iterable[str],
    target_app_id: str,
    allow_org_to_local: bool = False,
) -> None:
    """Block enterprise catalog data from being prefilled/written into personal local:* apps by default."""
```

规则：若 `target_app_id.startswith("local:")` 且存在任一非空 `src_aid in source_app_ids` 满足 `not src_aid.startswith("local:")` 且 `not allow_org_to_local`，抛出 `WorkbenchError(403, "WORKBENCH_CROSS_BOUNDARY_WRITE_BLOCKED", "出于数据安全隔离策略，禁止将企业应用数据自动填报至个人自建应用。")`。

### 5.3 接口定义与消息契约

#### 5.3.1 回合级目标表单采集 RPC（新增）

| 入口 / 消息 | 调用方 / 消费者 | 输入与成功结果 | 失败语义 |
| --- | --- | --- | --- |
| SSE `browser.inspect_form.requested` | Python Runtime → Frontend (`useWorkbenchStore`) | `{wb_session_id, turn_id, inspect_id, tab_id, expected_origins: string[], timeout_ms: 15000}` | 超时 15s 由后端清理 `entry.pending_form_inspect` 并返回 `FORM_INSPECT_TIMEOUT` |
| `POST /api/v1/genesis/workbench/form-inspected` | Frontend → Python Runtime (`runtime_bridge.py`) | Body: `FormInspectReceipt`；响应 `{ok: true}` | 未知/已结束/会话不匹配返回 `404/409`；`url` 域名不在 `expected_origins` 时后端拒收并置错 `ORIGIN_MISMATCH` |

前端消费逻辑：收到 `browser.inspect_form.requested` 后，校验 `wb_session_id` / `turn_id` 匹配当前流式回合 -> 若无 `window.jiuwenDesktop?.workbench?.inspectPage` 立即回传 `error: "DESKTOP_REQUIRED"` -> 调用 `inspectPage(tab_id, { disableAutoVisual: true, sameOriginOnly: true })` -> 校验返回 `url` 的 origin 在 `expected_origins` 内 -> 回传 `{forms, fill_guard, url, title}`（不传 `screenshotDataUrl` / `textExcerpt`）。

#### 5.3.2 扩展工具 Schema（`workbench_toolset.py`）

- **`workbench_inspect_target_form`**（新增，权限 `fill`，仅 `guided_auto` 开放）：
  - 入参：`{target_tab_id: string, target_app_id?: string}`
  - 返回（**不含 `fill_guard`**）：`{ok: true, tab_id, app_id, app_name, url_path, title, form_count, forms: [{field_id, label, input_type, name, placeholder, required, disabled, current_value, options}]}`（过滤 `SECRET_FIELD_RE` 敏感字段）。
- **`workbench_propose_fill_plan`**（向后兼容扩展）：
  - 新增可选入参：`target_tab_id?: string`、`source_dataset_id?: string`。
  - 服务端行为：
    1. 确定 `eff_tab_id = target_tab_id or collector.context_tab_id`。
    2. 若 `eff_tab_id != collector.context_tab_id`（跨标签预填）：
       - 校验 `exec_mode == "guided_auto"` 与 `"fill" in collector.runtime_permissions`；
       - 校验 `eff_tab_id` 在 `collector.read_target_tabs` 且 `origins_for_tab(eff_app_id, eff_tab_id)` 非空；
       - 校验 `inspected = collector.inspected_target_forms.get(eff_tab_id)` 存在（若未先采集则返回 `code="TARGET_FORM_NOT_INSPECTED"` 引导先调用 `workbench_inspect_target_form`）；
       - 校验 `clean_plan` 的每一项 `field_id` 必须属于 `inspected.valid_field_ids`（未知 `field_id` 丢弃并在 `dropped_field_ids` 返回告知模型）；
       - 执行 `check_cross_app_write_boundary`（源集合 = `[collector.app_id]` + `[source_dataset.source_app_id]` + `collector.evidence.sources` 涉及的 `source_app_id`）；
       - 若传入 `source_dataset_id`，调用 `await collector.require_dataset_sources([source_dataset_id])` 核权并读取 `source_app_name`。
    3. 发出 `ui.fill_plan` SSE 事件，在原有字段基础上附加：
       ```json
       {
         "fill_plan": [...],
         "risk_findings": [...],
         "requires_human_submit": true,
         "target_tab_id": "tab_bbb...",
         "target_app_id": "app_b",
         "target_app_name": "发货系统",
         "target_url_path": "/shipping/apply",
         "target_fill_guard": "<uuid>",
         "source_dataset_id": "ds_...",
         "source_app_name": "订单系统"
       }
       ```
       （当 `eff_tab_id == collector.context_tab_id` 时仅可选附带 `target_tab_id`，`target_fill_guard` 为 `null`，前端自动回退原有 `pageSnapshot?.fillGuard`，实现零回归）。

#### 5.3.3 `POST /turn` 与 `turn.incomplete` 续跑票据契约（向后兼容扩展）

- **`turn.incomplete.recovery`** 新增可选字段：`resume_ticket_id?: string`（`^ctrt_[a-f0-9]{24}$`），**仅**在 `action in {"choose_menu", "confirm_menu", "continue_on_current_page"}` 且 `len(completed_steps) >= 1` 时签发。
- **`POST /api/v1/genesis/workbench/turn`** 新增可选字段：`resume_ticket_id?: string`。
- 前端 `parseWorkbenchTurnRecovery`（[workbenchUxHelpers.ts](../../../../../jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchUxHelpers.ts)）提取并按 `^ctrt_[a-f0-9]{24}$` 白名单校验 `resume_ticket_id`；仅当用户点击 `choose_menu` / `confirm_menu` / `continue_on_current_page` 恢复动作时由 `useWorkbenchStore` 原样回传至下一轮 `/turn`（`edit_prompt` / `retry` / `choose_tab` 绝不回传）。

### 5.4 配置与能力控制

- **工具面精确门控（`execution_contract.py:permitted_tools`）**：
  - `route == "multi_source"`：
    - 默认仍仅开放 `_COMPUTE_AND_DELIVER`（+ 可选 Excel / 知识库）。
    - 新增可选布尔参数 `has_fill_target: bool = False`：仅当 `has_fill_target and guided and "fill" in permissions` 时，额外向白名单加入 `"workbench_propose_fill_plan"`（**绝不开放** `browser_click` / `browser_type` / `workbench_capture_*`）。
  - `route == "action"`：
    - 在 `_READ` 基础上，为 `route == "action"` 开放只读 `"workbench_inspect_dataset"`、`"workbench_list_datasets"`（便于读取前置数据集），在 `_ACTION` 中新增 `"workbench_inspect_target_form": "fill"`（仅 `guided=True` 且具备 `fill` 权限时开放）。
- **多语言同步**：`zh.json` 与 `en.json` 同步新增跨标签预填卡标签、目标系统徽章、按钮文案（`切换至「{{app}}」并高亮预填`）、只读模式交集提示、目标页已变更提示、以及「返回原系统 / 撤销」轻提示文案，并通过 `npm run test:i18n-locales` 校验对称性。

### 5.5 数据模型与事实归属

| 数据 | 语义与隔离范围 | 权威位置 | 创建、更新与释放 |
| --- | --- | --- | --- |
| `entry.fillGuards[guardId]` | 目标标签表单 URL、导航版本与字段基线快照 | Electron 主进程 `workbench_views.cjs` | `inspectPage` 签发，`applyFillPlan` 消费一次销毁，`did-start-navigation` / 关闭标签自动清空 |
| `collector.inspected_target_forms[tab_id]` | 回合内目标表单字段白名单与对应 `fill_guard` 句柄 | Python 单回合 `collector` 内存 | `inspect_target_form` 写入，回合终态随 `collector` 释放 |
| `entry.resume_tickets` | 会话内跨步骤轻量断点续跑票据（含 `ds_*` 哈希指针） | Python `WorkbenchSessionEntry` 内存 | `multi_source` / `action` 暂停时签发，恢复时单次消费，TTL 30m 或会话释放清空 |
| `datasets/ds_*.json` + `seal` | 已完成步骤的不可变源数据集 | 磁盘 `entry.session_dir/datasets/` | 采集阶段原子落盘；续跑时只读复验 `records_sha256` |
| `WorkbenchAssistantMessage.fillPlanTarget*` | 前端展示用目标标签 ID、系统名、来源数据集与 `fillPlanGuard` | 系统 A 抽屉消息状态（`messages.json` 持久化不含一次性 `fillPlanGuard`） | `ui.fill_plan` 写入；历史消息重开后无 `fillPlanGuard` 自动隐藏「一键填入」按钮防误填旧页 |

### 5.6 状态机与生命周期

#### 5.6.1 `CrossTabResumeTicket` 生命周期

> 说明：Phase 2A 的 `AMBIGUOUS_TAB`（`choose_tab`）发生在任何数据采集之前（`completed_steps` 为空），已由 `TabChoiceTokenStore.session_pins` 零浪费承接，无需签发 `CrossTabResumeTicket`；票据仅在 Phase 2B 至少完成 1 个采集步骤（`len(completed_steps) >= 1`）后发生 `nav_choice` / `manual_continue` / `fill_target_nav` 暂停时签发。

```mermaid
stateDiagram-v2
    [*] --> Issued : 步骤 i 暂停 (已存 completed_steps[0..i-1])
    Issued --> Validating : 下一回合回传 resume_ticket_id
    Issued --> Expired : TTL > 30m 或会话关闭/进程重启
    Validating --> ConsumedResumed : 会话/owner/nav_token 匹配 + 活权通过 + ds_* SHA-256 一致
    Validating --> FallbackFresh : ds_* 丢失/篡改 或 票据不匹配 (记 diag 降级重采)
    Validating --> RejectedAuth : 源应用权限已撤销 (返回 403/turn.incomplete)
    ConsumedResumed --> Issued : 步骤 j(j>i) 再次触发人工确认 (签发新票据, 累计 completed_steps)
    ConsumedResumed --> [*] : 全部步骤完成并进入计算/预填
    FallbackFresh --> [*]
    RejectedAuth --> [*]
    Expired --> [*]
```

### 5.7 正常执行流程

#### 流程 A：多源采集 + 断点续跑 + 目标表单预填（S-02 + S-06 组合主链路）

```mermaid
sequenceDiagram
    participant U as 用户 (系统 A 抽屉)
    participant FE as Frontend (useWorkbenchStore)
    participant EL as Electron (workbench_views.cjs)
    participant PY as Python (runtime_bridge + multi_source)

    U->>FE: 从系统 A 采待审汇总，填到系统 B 月报表单
    FE->>PY: POST /turn (open_tabs=[TabA, TabB])
    PY->>PY: Stage-1 interpret -> route=multi_source, tab_plans=[A], fill_target=B
    PY->>PY: Phase 2A 预检解析 TabA & TabB (含 AMBIGUOUS_TAB 消歧)
    PY->>PY: Phase 2B 采集 TabA -> 落盘 ds_A (sha256_A, captured_at_A)
    PY->>PY: 导航 TabB -> NavigationEngine 返回 confirm_menu (nav_token)
    PY->>PY: CrossTabResumeStore.issue(completed=[A:ds_A], waiting=B:nav_token)
    PY-->>FE: SSE turn.incomplete (confirm_menu, nav_token, resume_ticket_id=ctrt_1)
    FE-->>U: 展示确认卡「在系统 B 确认菜单」

    U->>FE: 点击「确认就是此页，继续执行」
    FE->>PY: POST /turn (nav_choice={nav_token, opt_1}, resume_ticket_id=ctrt_1)
    PY->>PY: 消费 ctrt_1 -> 复验 A 活权 + ds_A SHA-256 -> 跳过 Stage-1 与 A 采集!
    PY->>PY: 跳过 B 导航(already_open) -> 发起目标表单采集
    PY-->>FE: SSE browser.inspect_form.requested (inspect_id=wbi_1, tab_id=TabB)
    FE->>EL: IPC workbench:inspect-page(TabB, {disableAutoVisual:true, sameOriginOnly:true})
    EL-->>FE: {url, title, forms[fieldId...], fillGuard=uuid_B}
    FE->>PY: POST /form-inspected (wbi_1, forms, fill_guard=uuid_B)
    PY->>PY: 缓存 inspected_target_forms[TabB] (含 uuid_B, 脱敏 forms 给 Stage-3)
    PY->>PY: Stage-3: SQLite 汇总 ds_A -> workbench_propose_fill_plan(target_tab_id=TabB, source_dataset_id=ds_sql)
    PY-->>FE: SSE ui.fill_plan (target_tab_id=TabB, target_fill_guard=uuid_B, fill_plan=[...])
    PY-->>FE: SSE turn.done (verification.sql_summaries 披露 captured_at_A)
    FE-->>U: 在系统 A 抽屉展示 SQL 汇总与「切换至「系统 B」并高亮预填」卡片

    U->>FE: 点击「切换至「系统 B」并高亮预填」
    FE->>FE: 校验 min(mode_A, mode_B) == guided_auto 且 TabB 仍打开
    FE->>FE: setActiveTabId(TabB) (先切页)
    FE->>EL: IPC workbench:apply-fill-plan(TabB, items, 'guided_auto', uuid_B)
    EL->>EL: 校验 entry.fillGuards[uuid_B] + 蓝框高亮填入 + 琥珀色标出提交按钮 + 入 undoStack
    EL-->>FE: {appliedCount, undoAvailable: true, submitGuardHighlighted}
    FE-->>U: 提示已预填 N 项（可一键撤销），人工复核后点击提交
```

### 5.8 异常、中断与重试处理

- **提交前失败（表单采集超时/非桌面端/页面无表单）**：
  - `browser.inspect_form.requested` 超时 15s 或 Electron 返回 `DESKTOP_REQUIRED` / `TAB_NOT_FOUND` / `ORIGIN_MISMATCH`：`entry.pending_form_inspect` 在 `finally` 中必清理，不阻塞后续回合；工具返回结构化错误，模型向用户诚实说明无法读取目标表单，不输出虚假预填卡。
  - 若目标页 `forms` 为空（0 个可填控件）：返回 `TARGET_FORM_EMPTY`，提示用户先在目标系统点击「新增/编辑」打开具体表单页后再试。
- **预填点击时目标页漂移 / 二次点击重放**：
  - 用户在生成预填卡后切到 Tab B 手动点了刷新或跳转，Electron `did-start-navigation` 已清空 `entry.fillGuards`，点击预填触发 `FILL_PLAN_STALE`；前端捕获后不覆盖已有数据，弹窗提示用户停留在目标表单页后重新触发，并写审计日志 `apply_fill_plan_stale`。
  - 首次预填成功后 `entry.fillGuards.delete(guardId)` 已销毁一次性护栏，按钮自动变为「已填入 N 项」并禁用重复盲点（保留「一键撤销」按钮），避免二次点击触发 `FILL_PLAN_STALE`。
- **续跑票据异常**：
  - 票据过期 / 不存在：若 `nav_choice` 仍有效，降级为完整重采（记 `[workbench.diag] stage=resume_ticket reason=expired_fallback`）；若 `nav_choice` 也已过期，统一返回 `workbenchPlan.expired`。
  - 已采 `ds_*` 被磁盘清理或哈希校验不通过：废弃票据并退化为全量重采，绝不复用损坏数据集。
  - 取消或连接断开：`finally` 清理 `entry.pending_form_inspect` 与 `browser_pool.close_all_secondary()`，不留悬挂 Future 或僵尸子进程。

### 5.9 并发与一致性

- **单会话单在途表单采集**：`WorkbenchSessionEntry.pending_form_inspect` 同一时刻只允许 1 个未决请求（与 `pending_tab_open` 同模式），并发调用直接拒绝 `409 FORM_INSPECT_IN_PROGRESS`。
- **票据消费原子性**：同一 `wb_session_id` 在 `runtime_bridge.py` 已由会话级执行互斥锁串行化回合；`CrossTabResumeStore.consume()` 在首次进入时立即置 `ticket.consumed = True` 并从表移除，防止重复提交同一 `resume_ticket_id` 导致双倍消费。
- **前后端护栏一致性窗口**：Electron 签发 `fillGuard` 到用户点击「切换并预填」之间存在人工阅读时间窗；此窗口内的任何页面跳转、iframe 刷新或字段手动编辑都会被 Electron `applyFillPlan` 内部的 `isGuardCurrent()` 与 `guardedFields` 逐字段比对拦截（L2147–L2230），不存在静默误填窗口。

### 5.10 持久化与恢复

- **可恢复部分**：已完成步骤的不可变数据集 `ds_*` 持久化在 `entry.session_dir/datasets/`；同进程 30 分钟内可通过内存 `CrossTabResumeTicket` 直接跳过前序步骤。
- **不可恢复部分**：跨标签一次性 `fillGuard` 仅存 Electron 主进程内存，历史会话重新打开后不恢复可点击预填状态（历史消息卡片仅作只读回顾展示，不显示「一键填入」按钮），防止把昨天生成的旧预填建议误填进今天的新单据。

### 5.11 专项设计：安全边界与批量写回衔接

- **批量 A→B 写回（`callable_flows.py`）**：
  1. `runtime_bridge.py` 构建 `discover_callable_flows` 时，将 `authorized_open_tabs` 中**唯一打开或已通过 `session_pins` 钉选**的授权应用 `tab_id` 一并合并进 `flow_tabs`（保持原 `read_target_tabs` 优先，不因多开歧义盲选标签）。
  2. `callable_flows.py:build_proposal_from_dataset` 在保存 `wfp_*` 提案前调用 `check_cross_app_write_boundary(source_app_ids=[source_meta["source_app_id"]], target_app_id=entry.app_id)`，与单条预填保持完全一致的跨域隔离标准。
- **前端切页预填与 `CrossTabFillBanner` 布局规范（避免原生视图遮挡与竞态）**：
  1. `applyFillPlanToTab` 点击跨标签预填按钮时：先按 `resolveEffectiveExecMode(primaryTabId, primaryApp, state) === 'guided_auto' && resolveEffectiveExecMode(targetTabId, targetApp, state) === 'guided_auto'` 执行最小权限交集校验，再确认 `targetTabId` 仍在 `openTabs` 且非 `sandbox`；
  2. 先执行 `setActiveTabId(targetTabId)` 将系统 B 置前（即便后续命中 `FILL_PLAN_STALE`，用户也能立刻在 Tab B 直观看到目标页当前状态），等待一帧（`requestAnimationFrame`）后调用 `wb.applyFillPlan(targetTabId, items, 'guided_auto', message.fillPlanGuard)`；
  3. 预填成功后，在 `useWorkbenchStore` 记录 `crossTabFillBannerByTab[targetTabId] = { sourceTabId, sourceAppName, appliedCount, filledAt }`，并在 [WorkbenchEmbeddedView.tsx](../../../../../jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchEmbeddedView.tsx) 中 `viewportRef` **上方同级流式布局槽位**（与 `showEmbeddedLiveBar` 共用 Flex 列布局，自动触发 `ResizeObserver` 刷新 `setViewport` bounds，绝不用 `position: absolute` 覆盖原生 `WebContentsView`）渲染 `CrossTabFillBanner`，提供「撤销预填（调 `undoTabLastFill(targetTabId, targetApp)`）」「返回「系统 A」」「关闭提示」三项操作（标签跳转、撤销或关闭时自动清除该条提示）。
- **反注入与敏感字段清洗**：
  - `FormInspectField` 经 Pydantic 严格字段白名单与长度截断，服务端二次按 `_SECRET_FIELD_RE` 过滤，绝不将密码、口令、Token 字段暴露给 LLM 或允许列入 `fill_plan`。
  - 预填卡片展示 `target_url_path`（仅路径，剥离 query/fragment/凭据）与 `source_app_name`，不泄露内部路径或敏感参数。

## 6. 影响面与实施设计

### 6.1 修改点与实施顺序

| 实施项 | 模块 / 文件或符号 | 修改内容与责任 | 必要前置 / 独立验证产物 |
| --- | --- | --- | --- |
| **I-01** | `jiuwenswarm/genesis_workbench/resume_ticket.py`（新增） | 实现 `FormInspectField`、`FormInspectReceipt`、`PendingFormInspect`、`InspectedTargetForm`、`CompletedTabStep`、`WaitingTabStep`、`CrossTabResumeTicket`、`CrossTabResumeStore` | 无；单测覆盖 `MT2-V-06`/`MT2-V-07`/`MT2-V-08` |
| **I-02** | `jiuwenswarm/channels/desktop/electron/workbench_views.cjs` + `jiuwenswarm/genesis_workbench/runtime_bridge.py` | Electron `inspectPage` 补后台零尺寸布局兜底；Runtime 新增 `POST /form-inspected`、`entry.pending_form_inspect` 与 `_inspect_target_form` 回调协程 | 依赖 I-01；单测覆盖 `MT2-V-01`/`MT2-V-03` |
| **I-03** | `task_planning.py`、`verification.py`、`execution_contract.py`、`workbench_toolset.py`、`callable_flows.py`、`multi_source.py` | 新增 `TabFillTarget`、`TurnEvidence.fill_plan_target_tab/fill_plan_count`、`TaskIntent.parse()` 覆盖与 1..4 源放宽、无 SQL 时 `verification["host_summary"]` 兜底、`check_cross_app_write_boundary`、`workbench_inspect_target_form`、扩展 `workbench_propose_fill_plan`（含 `target_tab_id` 与白名单校验）、`permitted_tools` 精确门控、`discover_callable_flows` 纳入授权已开标签 | 依赖 I-01/I-02；单测覆盖 `MT2-V-01`/`MT2-V-05`/`MT2-V-09`/`MT2-V-10` |
| **I-04** | `multi_source.py`、`runtime_bridge.py` | 接入 `CrossTabResumeTicket` 签发/消费（含 `user_prompt` 一致性与 `action` 白名单门禁）、Stage-1 跳过、`ds_*` 哈希与活权复验、链式多段中断续跑与 `turn.incomplete.recovery.resume_ticket_id` 透传 | 依赖 I-01；FastAPI SSE 端到端测试覆盖 `MT2-V-06`/`MT2-V-07`/`MT2-V-08` |
| **I-05** | 前端 `types.ts`、`workbenchApi.ts`、`workbenchUxHelpers.ts`、`useWorkbenchStore.ts`、`WorkbenchAiDrawer.tsx`、`WorkbenchEmbeddedView.tsx`、`workbench.css`、`zh.json`、`en.json` | 消费 `browser.inspect_form.requested` 并回调 `/form-inspected`；扩展 `ui.fill_plan` 与消息模型；实现先切页再预填、最小权限交集、目标页撤销、`WorkbenchEmbeddedView` 流式槽位 `CrossTabFillBanner`、审计日志、以及 `resume_ticket_id` 条件回传 | 依赖 I-02/I-04；前端单测 + `tsc --noEmit` + `test:i18n-locales` 覆盖 `MT2-V-02`/`MT2-V-04`/`MT2-V-10` |
| **I-06** | 回归测试与实施文档归档 | 新增 `tests/unit_tests/genesis_workbench/test_workbench_crosstab_phase2.py`、前端 `workbenchCrossTabFill.test.mjs`，归档 Phase 2 `features/` 实施记录 | 依赖 I-01..I-05 |

### 6.2 文档同步

- 总体架构文档：[跨系统多标签协同与助理委派架构设计_2026-12-25.md](../../../../../docs/workpal/应用助理/跨系统多标签协同与助理委派架构设计_2026-12-25.md) §6/§7 在本设计批准或实施后同步引用本设计 ID 及「先切页再高亮预填」决策结论。
- 多语言文案：`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json` 与 `en.json` 同 PR 同步更新。
- 实施归档：进入 `jw-dev` 落地后新建 `features/F_YYYYMMDD_HHMM_workbench-crosstab-phase2.md` 并关联本设计。

## 7. 兼容与迁移

- **兼容范围**：旧版会话历史 `messages.json`、旧版 `ui.fill_plan`（无 `target_tab_id`/`target_fill_guard`）、旧版客户端不传 `resume_ticket_id` 的 `/turn` 请求。
- **处理策略**：所有新增请求/响应/SSE 字段均为可选字段；当 `target_tab_id` 缺失或等于 `context_tab_id` 时完全沿用主标签预填路径；`resume_ticket_id` 缺失时走 Phase 1 既有全量流程；历史消息无 `fillPlanGuard` 时只读展示不暴露写入按钮。
- **回退边界**：无数据库 Schema 变更、无磁盘格式破坏性修改；代码回退即可完整恢复至 Phase 1 行为。

## 8. 验证设计与通过条件

### 8.1 验证矩阵

| 验证 ID | 场景 / 前置状态与输入 | 操作或验证入口 | 预期结果 / 通过条件 | 验证层级与环境 |
| --- | --- | --- | --- | --- |
| **MT2-V-01** | S-01：Tab A 与 Tab B 均已打开授权；Tab B 为表单页（含普通输入框与 1 个密码框） | FastAPI SSE 模拟 `browser.inspect_form.requested` → POST `/form-inspected` → `workbench_propose_fill_plan(target_tab_id=TAB_B)` | `fill_guard` 绝不出现在 LLM 工具返回中；密码框与伪造 `field_id` 被拒绝；`ui.fill_plan` 携带权威 `target_tab_id`、`target_app_name`、`target_fill_guard` | Python 集成单测（FastAPI + mock 回调） |
| **MT2-V-02** | 前端跨标签预填与撤销 | 前端单测驱动 `useWorkbenchStore.applyFillPlanToTab`（消息带 `fillPlanTargetTabId=TAB_B`, `fillPlanGuard=uuid_B`） | 先调用 `setActiveTabId(TAB_B)`，再调用 `wb.applyFillPlan(TAB_B, items, 'guided_auto', uuid_B)`；撤销绑定 `TAB_B` 且记录含目标应用信息的审计日志 | 前端 Node 单测 |
| **MT2-V-03** | S-03：预填前 Tab B 跳转或重复点击 | 模拟 Electron `applyFillPlan` 抛出 `FILL_PLAN_STALE` / Tab B 已关闭 | 拒绝填入并展示清晰引导提示，不破坏 Tab A/B 状态，不写脏计数 | Electron/前端单测 |
| **MT2-V-04** | S-04：A=`guided_auto` 但 B=`read_only`（或反向） | 前后端分别校验跨标签预填请求与点击 | 后端拒绝签发表单采集/预填提案；前端按钮阻断并提示只读交集限制 | Python + 前端单测 |
| **MT2-V-05** | S-02：`route="multi_source"` + `fill_target=TAB_B`（分别测 1 源直接填表与 2 源 SQL 汇总填表） | FastAPI SSE 跑通「1 源 A 采数 → B 导航+采集表单 → `workbench_propose_fill_plan`」与「2 源 SQLite 汇总 → B 预填」 | Stage-3 `permitted_tools` 仅开放 `_COMPUTE_AND_DELIVER` + `workbench_propose_fill_plan`（无 `browser_click`/`browser_type`）；1 源无需无意义 SQL 且输出 `verification["host_summary"]`；2 源预填值与 SQL 结果一致并附 `source_dataset_id` | Python FastAPI SSE 端到端单测 |
| **MT2-V-06** | S-06：三系统 A+B+C 中 B 触发 `confirm_menu`，再在 C 触发 `choose_menu`（链式中断） | FastAPI SSE 3 回合连续执行，统计 Tab A / Tab B 采集调用次数 | Turn 1 采 A 并签发 `ctrt_1`；Turn 2 复用 `ds_A`（A 采集计数仍为 1），采 B 后签发 `ctrt_2`；Turn 3 复用 `ds_A`+`ds_B`（A/B 计数均为 1），采 C 并完成 SQL 联合汇总，`sql_summaries` 保留各源原始 `captured_at` | Python FastAPI SSE 端到端单测 |
| **MT2-V-07** | S-07：票据重放、跨会话冒用、TTL 超期、`nav_token` 不匹配、用户改写 `user_prompt` | 直接单测 `CrossTabResumeStore` 与 `/turn` 注入非法/重复/改写 Prompt 的 `resume_ticket_id` | 跨会话/重放/不匹配/改写 Prompt 全部拒绝并退化干净执行；TTL 超期安全退化重采并记 `workbench.diag`；零崩溃 | Python 单元 + SSE 单测 |
| **MT2-V-08** | S-07：票据复用前磁盘 `ds_A` 被篡改或系统 A 授权被撤销 | 修改 `ds_A/records.json` 或撤销 `app_a` 授权后提交合法 `resume_ticket_id` | 篡改时拒绝复用并安全降级/报错 `WORKBENCH_EVIDENCE_CHANGED`；撤权时拒绝复用并按未授权阻断 | Python 单测 |
| **MT2-V-09** | D-05：源数据为企业目录应用 `erp_orders`，目标为个人自建 `local:my_form` | 调用 `workbench_propose_fill_plan` 与 `callable_flows.build_proposal_from_dataset` | 两条写回路径均返回 `WORKBENCH_CROSS_BOUNDARY_WRITE_BLOCKED`；企业→企业、个人→个人正常放行 | Python 单测 |
| **MT2-V-10** | 兼容回归：主标签单页预填 + 前端 `parseWorkbenchTurnRecovery` + i18n | 跑既有多标签、导航、UX helper 与 locale 回归套 | 主标签原有预填 0 回归；`resume_ticket_id` 经 `parseWorkbenchTurnRecovery` 校验透传；`zh.json`/`en.json` 与 `tsc --noEmit` 全绿 | Python + 前端回归套 |

## 9. 设计风险与已知限制

### 9.1 设计风险

| 风险 / 触发条件 | 对本次方案的影响 | 已有应对措施 | 核实或验证方式 |
| --- | --- | --- | --- |
| 后台从未显示过的 `WebContentsView` 在 Electron 中渲染尚未稳定（SPA 路由刚加载完表单组件未挂载） | 首次 `inspectPage(tab_B)` 可能采到 0 个表单字段 | 导航阶段已复用 `NavigationEngine` 着陆核验；表单为空时返回明确 `TARGET_FORM_EMPTY` 允许重试，且 `workbench_views.cjs` 补齐离屏默认视口尺寸 | 桌面真机联调验证新开 SPA 后台表单采集 |
| 用户在系统 A 抽屉点了「切换至系统 B 并高亮预填」后忘记原对话在系统 A | 影响连续操作体验 | 切页后在 B 页给出轻提示条，支持一键撤销或返回系统 A 对话 | 真机交互走查 |

### 9.2 已知设计限制

- `CrossTabResumeTicket` 仅在同进程 30 分钟内有效，后端重启后需用户重新发起；单次中断恢复仅跳过已完成采集步骤，不对单个系统内部未完成的半途分页做中途断点拼接（沿用既有 `datasets.py` 不可变全量原则）。
- 单条跨标签预填不自动点击最终提交按钮，必须人工核验点击；批量写入仍须经用户录制 `AutomationDraft` 与 `wfp_*` 抽样试跑确认。

## 10. 按日期记录的评审与设计修订

| 日期 | 评审人 / 确认方 | 评审或修订主题 | 结论 | 修改与依据 |
| --- | --- | --- | --- | --- |
| 2026-12-26 | 待确认（初稿自审） | Phase 2 详细设计初稿：跨标签 `target_fill_guard` RPC、`TabFillTarget`、`CrossTabResumeTicket` 与安全边界 | 初稿完成 | 基于 `workbench_views.cjs`、`runtime_bridge.py`、`callable_flows.py` 与 Phase 1 实现核实后成稿 |
| 2026-12-26 | 用户 + `/design-review` 审查修订 | 写入两项已确认决策（D-05 企业→`local:*` 保守阻断、D-02 `CrossTabFillBanner` 流式提示条），并对代码契约执行全链路分层审查 | 已修订收口，可进入开发 | 捕获并修复 5 项实质设计缺口：① `TurnEvidence` 增补 `fill_plan_target_tab`/`fill_plan_count` 解耦 `TaskIntent.gaps()` 签名；② `TaskIntent.parse()` 补齐 `fill_target` 覆盖与 1..4 源/`action` 目标白名单及互斥约束；③ `CrossTabFillBanner` 明确落位 `WorkbenchEmbeddedView` 上方同级流式槽位防 Electron 原生 `WebContentsView` 遮挡，并补齐 `setActiveTabId` 后一帧执行顺序；④ `CrossTabResumeTicket` 增补 `user_prompt` 一致性校验与仅在 `choose_menu`/`confirm_menu`/`continue_on_current_page` 签发回传的白名单门禁；⑤ 1 源无 SQL 预填经既有 `verification["host_summary"]` 兜底同时维持 `allow_text=False` |
| 2026-12-26 | 用户 | 批准 Phase 2 详细设计，授权转入开发落地与 `/review-fix-rereview` | 已批准 | 转入 `designs/active/`（`status: in-development`）并按 I-01～I-06 推进实现 |

## 11. 参考与交接

- 总体架构：[跨系统多标签协同与助理委派架构设计_2026-12-25.md](../../../../../docs/workpal/应用助理/跨系统多标签协同与助理委派架构设计_2026-12-25.md)
- 前置设计：[D-20261226-0340-workbench-multitab-pool-and-multisource](../../active/D-20261226-0340-workbench-multitab-pool-and-multisource/design.md) · [D-20261224-0905-workbench-menu-navigation-engine](../../archive/D-20261224-0905-workbench-menu-navigation-engine/design.md)
- Phase 1 实施归档：[F_20261226_0455_workbench-multitab-phase1](../../../features/F_20261226_0455_workbench-multitab-phase1.md)
- 关联 Phase 2 实施归档：尚无（待本设计确认后由 `jw-dev` 创建）
