---
id: D-20261207-2255-workbench-skill-runtime-unification
title: 工作台技能标准化沉淀、显式调用与 AgentRuntime 统一接入设计方案
slug: workbench-skill-runtime-unification
status: approved
stage: active
author: caoshouling
author_email: 1046757614@qq.com
reviewers: []
created: 2026-12-07
updated: 2026-12-08
approved-date: 2026-12-08
domain: core
modules:
  - jiuwenswarm/genesis_automation
  - jiuwenswarm/genesis_workbench
  - jiuwenswarm/channels/web
  - jiuwenswarm/server/runtime
tags:
  - workbench
  - skill-creator
  - agent-runtime
  - slash-command
  - automation
scope: 覆盖工作台对话沉淀/操作录制技能标准化（M1/P0）、问答框斜杠显式技能调用（M2/P1）、工作台 AI 协同侧边栏隔离接入 AgentRuntime（M3）、以及两阶段技能上下文治理与三端复用打通（M4/P2）；严守任务空间问答主 Agent 零影响红线。
related: []
type: D
files: []
---

# 工作台技能标准化沉淀、显式调用与 AgentRuntime 统一接入设计方案

## 1. 设计定位与阅读说明

本方案解决启元 AI WorkPal 个人工作台当前在**技能沉淀质量**、**技能显式调用体验**以及**侧边栏执行内核分裂**三个维度上的结构性问题，并将四个演进阶段（M1/P0、M2/P1、M3/AgentRuntime 统一、M4/P2）收口到同一套架构契约中。

阅读顺序：
- 第 2~3 节明确已核实的现状问题、目标边界与核心红线（特别是**任务空间问答主 Agent 零影响约束**）；
- 第 4 节说明总体架构、进程拓扑与关键架构取舍（D-01 ~ D-06）；
- 第 5 节按模块展开 M1~M4 的详细设计、接口契约、并发安全与异常恢复；
- 第 6~7 节定义兼容迁移、回滚开关与可观察验收标准。

---

## 2. 背景、目标与范围

### 2.1 背景与问题（均经源码与本机实盘文件核实）

1. **沉淀与录制技能质量低、未对齐 `skill-creator` 规范（P0）**
   - **已核实事实**：在 `WorkbenchAiDrawer.tsx:1690-1696`，点击「将本次 N 步沉淀为可复用技能」时，前端直接硬编码传入名称 `${currentAppName}自动流程` 与描述 `由协同对话沉淀，共 N 个步骤`，无用户命名确认卡，无 LLM 提纯。
   - **已核实事实**：后端 `genesis_automation/compiler.py:245-381` 与 `genesis_workbench/skills_recorder.py:138-201` 均为纯字符串模板拼接，**零 LLM 参与、未调用 `skill-creator`、未产出 `skill_display.md`**。
   - **已核实后果**：
     - 实盘产物 `wb-ai-studio--ai-studio-cdb735` 的 `SKILL.md` 中 `description` 仅为 `由协同对话沉淀，共 4 个步骤`，大模型在路由层（`SkillRetrievalPromptRail` 仅注入 `name + description`）无法理解其语义，几乎不可能自主触发；
     - `workflow/steps.json` 将一次性 UUID（如 `/agents/67d151dc-...`）写死，`params_schema` 为空 `[]`，不可跨条目复用；
     - 同系统第二次沉淀时因 `app_name + name` 相同，`_make_slug()` 计算出相同目录名，**直接静默覆盖前一个技能**。

2. **工作台问答框缺失显式技能调用入口（P1）**
   - **已核实事实**：主任务空间 `ChatPanel/InputArea.tsx` 已支持 `/` 斜杠菜单与 `+ -> 技能`（`SkillPickerPanel`），但入口提示偏弱；而工作台侧边栏 `WorkbenchAiDrawer.tsx:1836-1916` 仅为普通 `<textarea>`，**无 `/` 唤起、无技能选择器、无技能 Chip**。用户想调用已沉淀技能必须切到顶部「技能」Tab 点运行，无法在对话流中显式指定技能并叠加参数微调或后续分析。

3. **工作台侧边栏未接入主内核 `AgentRuntime`，存在严重能力预期差（M3 核心架构债）**
   - **已核实事实**：既有顶层设计文档（`docs/workpal/个人工作台与AI无侵入协作产品及架构设计方案_2026-12-05.md` 与 `docs/workpal/WorkPal通用AI自动化引擎与技能编排产品及架构设计方案_2026-12-07.md`）明确要求右侧 AI 协同统一复用主内核 `AgentRuntime` 并真实装配专家的 `skills`、`knowledge_bases`、`mcps`。
   - **已核实事实**：当前落地走的是 `app_web.py` 内的轻量直连 JSON 循环（`genesis_workbench/assistant.py`），`tool_allowlist` 仅有 14 个浏览器/Excel 动作。`default_workbench_agent.yaml` 挂载了 `ppt-generator`、`docx-pro`、`pdf-extraction`、`xlsx` 等 14 个办公技能，但 `assistant.py` 中对 `AgentRuntime`、`knowledge_bases`、`mcps` 的引用次数均为 0——这些配置仅有 Prompt 文本进入，没有文件/Python/KB/MCP 工具执行手脚，用户只能先导出 Excel 再手工转任务空间。

4. **上下文粗暴全量注入与跨端复用割裂（P2）**
   - **已核实事实**：`genesis_workbench/agents.py:447-545` 的 `hydrate_agent_skills()` 不做语义初筛，按域名/应用名直接把最多 5 篇 `SKILL.md` 正文全文硬塞进 System Prompt，浪费 Token 且干扰普通问答；同时沉淀技能的 `SKILL.md` 未声明标准执行工具，导致在主任务空间选中后也无法驱动 `AutomationSkillRunner` 确定性回放。

### 2.2 目标与关键场景

| 场景 / 触发条件 | 当前行为 | 目标行为 / 可观察变化 |
| --- | --- | --- |
| 协同对话完成多步操作后点击「沉淀为可复用技能」 | 无弹窗、直接落盘硬编码名称与描述，同系统二次沉淀静默覆盖 | 触发单轮 LLM 提纯（约 3~5 秒，失败自动降级确定性提纯）→ 展示「沉淀预览确认卡」（含 AI 预填语义名称、双语 `skill_display.md`、推式触发 `SKILL.md`、抽离参数、可删步骤、触发策略）→ 确认保存且自动防重名覆盖，并支持一键转入 `skill-creator` 深度优化 |
| 点击「录制」完成示范操作并停止 | 弹窗仅手填名称/描述，直接机械落盘原始 DOM 步骤，无参数化 | 与对话沉淀共用同一套提纯编译器与预览确认卡，产出同构标准技能包 |
| 在工作台 AI 协同输入框输入 `/` 或点击底部「技能」按钮 | 无反应，无入口 | 弹出按「当前系统置顶 → 通用工作台 → 其他系统」分组的技能浮层，支持键盘导航与模糊检索；选中生成技能 Chip，支持“确定性快车道回放”或“技能 + 自然语言参数微调” |
| 在工作台侧边栏下达复合办公任务（如“抓取当前页列表 → 结合知识库标准 → 直接生成 Word/PPT 报告”） | 仅有 Prompt 文本无执行工具，只能导出 Excel 后手动移交任务空间 | 通过隔离接入的 `AgentRuntime` 在侧边栏内一步完成：浏览器协同取数 + KB/MCP 调用 + Python/办公技能生成文件并输出可下载/可存资料库交付卡片 |
| 在工作台选择自定义专家（配了 `knowledge_bases`、`mcps`、`skills`）对话 | `knowledge_bases` 与 `mcps` 静默不生效 | 侧边栏 `AgentRuntime` 会话真实挂载该专家的 `skills`、`mcps`、`knowledge_bases` 与权限策略 |
| 在主任务空间进行普通问答、代码开发或团队协作 | 正常运行 | **零影响**：会话列表、系统提示词、默认工具集、Token 消耗、Model 路由与既有测试行为 100% 保持不变 |

### 2.3 本次范围与非目标

- **本次包含**：
  - M1（P0）：`genesis_automation` 标准化技能提纯/编译/校验流水线、`skill_display.md` 生成、防覆盖 slug 策略、工作台沉淀/录制统一预览确认卡、衔接 `skill-creator`（`scene=edit_skill`）入口；
  - M2（P1）：工作台侧边栏输入框 `/` 唤起与底部「技能」按钮、技能 Chip、混合路由分流（快车道回放 vs LLM 协同）；主任务空间 `InputArea` 轻量 `/` 引导文案增强（不改动其消息协议与主 Agent 行为）；
  - M3（AgentRuntime 接入）：在 `agent_server` 侧以严格隔离会话方式提供工作台执行端点，`app_web.py` 仅作同源鉴权与 SSE 代理；封装 `WorkbenchToolset` 与 `WorkbenchContextRail` 承接浏览器协同、高危拦截与前端结构化卡片事件；
  - M4（P2）：下线 `hydrate_agent_skills()` 全文硬塞，复用 `AgentRuntime` 渐进披露；提供 `run_workbench_automation_skill` 工具实现三端安全按需回放；能力中心展示工作台技能来源与目标系统徽标。
- **本次不包含**：
  - 不改造任务空间主 Agent（`channel_id="web"`）的默认 Rail 链、默认系统提示词、默认工具集、团队模式编排或会话持久化格式；
  - 不在工作台侧边栏引入商业 RPA 底座或多智能体团队群聊编排；
  - 不支持纯 Web 浏览器部署下的第三方页面 `iframe` 自动化（沿用桌面端 Electron 独占约束，纯 Web 端明确提示并仅允许资料库/办公/后端 MCP 能力）；
  - 不改动 `skill-creator` / `skill-creator-normal` 上游技能正文，只消费其已有标准与 `edit_skill` 入口。

---

## 3. 设计约束、假设与待决问题

### 3.1 已确认约束与依赖（红线）

1. **红线 C-01（任务空间问答主 Agent 零影响）**：
   - 任何工作台专属上下文 Rail、浏览器 DOM/API 工具、工作台会话历史不得渗入 `channel_id="web"` 普通任务会话；
   - 任务空间主会话列表（`session.list`）与置顶区（`set_session_pinned`）严禁展示 `channel_id="workbench"` 会话；
   - 主任务空间只有在用户显式选中 `wb-*` 技能（`skills_to_use`）时，才按需开放只读受控的 `run_workbench_automation_skill` 执行桥接（否则工具列表与 System Prompt 与改造前完全一致）。
2. **红线 C-02（单进程唯一 `AgentRuntime` 拓扑）**：
   - 已核实 `/api/genesis/workbench/*` 运行在同步 `ThreadingHTTPServer` 进程 `jiuwenswarm/channels/web/app_web.py` 中，而主内核 `AgentRuntime` 运行在异步 FastAPI/WS 进程 `agent_server` 中。
   - **禁止**在 `app_web.py` 进程内实例化第二份 `AgentRuntime` 或重复打开 SQLite/MCP/Electron CDP；M3 必须通过 `app_web.py` 代理至 `agent_server` 内部专属 HTTP/SSE 端点执行。
3. **红线 C-03（单一 CDP 所有者与安全防注入铁律）**：
   - 同一 Electron `WebContentsView` 任何时刻仅允许单一 CDP 控制器（`target_mcp_wrapper.cjs`）连接，沿用现有 `workbench_views.cjs` 读写互斥 Lease；
   - 页面文本、DOM 属性、截图 OCR、API 返回体全部视为不可信数据，无法越权修改 `exec_mode`（`read_only` 下物理不挂载写工具）或绕过高危提交拦截（`human_checkpoint` / `RootPermissionQueue`）；
   - 密码/口令/Cookie/Token 字段严禁写入任何技能文件或回传给 LLM。
4. **红线 C-04（二次开发代码隔离约定）**：
   - 新增后端逻辑收口在 `jiuwenswarm/genesis_workbench/` 与 `jiuwenswarm/genesis_automation/`，新增前端组件收口在 `jiuwenswarm/channels/web/frontend/src/genesis/workbench/`；
   - 对上游 `jiuwenswarm/server/` 与 `ChatPanel/InputArea.tsx` 仅保留最小声明式注册入口或文案提示，不扩散侵入性改动。
5. **红线 C-05（运行时数据所有权分层）**：
   - 工作台会话运行产物与状态走 `get_workspace_root_dir()` 派生路径（`<workspace_root>/workbench_sessions/<wb_session_id>/`），技能落盘走 `get_agent_skills_dir()`，遵循 `AGENTS.md` 数据分层约定。

### 3.2 关键假设

- **H-01（`agent_server` 侧对 `knowledge_bases` 的真实挂载方式）**：经源码检索，`jiuwenswarm/server/` 中当前仅在 `jiuwenmate` 与专家 manifest 解析阶段出现 `knowledge_bases` 字段，主 `agent_adapter` 侧如何检索企业/本地知识库（通过资料库/平台检索 MCP 或专用 RAG 工具）需在 M3 开发启动前结合 `genesis_library` 与平台 KB 接口做一次前置核实（若专家配置的是平台 KB ID，由 `WorkbenchSessionBuilder` 注入对应的只读 KB 检索工具；若为本地资料库路径，则绑定资料库只读检索工具）。
- **H-02（`app_web.py` 到 `agent_server` 的内部 HTTP/SSE 转发能力）**：经 Round 1 源码核实，`app_web.py:906-1017` 的 `_proxy_http(..., stream_sse=True)` 已原生支持无缓冲 SSE 实时转发，`resolve_agent_http_base()` 已提供 `agent_server` 地址解析，可直接复用，无需新增端口或自建代理。
- **H-03（Electron CDP 工具能力与单次放行）**：经 Round 1 源码核实，`target_mcp_wrapper.cjs` 已原生提供 `@playwright/mcp` 浏览器工具、`WORKBENCH_ACTION_POLICY` 物理过滤、`verifyLiveDomHighRisk` 实时 DOM 二次校验以及 `workbench_list_apis` / `workbench_export_api_data` / `workbench_switch_target` 三个自定义 MCP 工具；仅需补充**宿主独占的 `approval_token` 单次放行机制**以闭环 `approve_once`。

### 3.3 待决问题

- **Q-01（M3 默认灰度开关策略）**：M3 上线初期，工作台侧边栏切换至 `AgentRuntime` 是否默认开启并保留一键回退开关（`workbench.runtime_mode: "agent_runtime" | "legacy_loop"`），还是先默认开启 `agent_runtime` 并在 `agent_server` 不可达时自动降级 `legacy_loop`？**建议**：默认 `agent_runtime` + 检测到 `agent_server` 不可达或用户显式配置 `legacy_loop` 时自动降级，保障可用性且支持秒级回滚。
- **Q-02（主任务空间调用 `wb-*` 技能的默认策略）**：当用户在主任务空间**未显式选中** `wb-*` 技能时，是否默认将 `wb-*` 从主对话自动检索结果中排除（仅允许在主对话通过 `/` 显式选用或在工作台内使用），以彻底防止主对话误触发桌面端自动化？**建议**：默认设置 `manifest.json` 的 `scope_policy: "workbench_auto_main_explicit"`（工作台内可自动匹配，主任务空间需 `/` 显式选中才触发），兼顾零干扰与全域复用。

---

## 4. 总体方案与设计取舍

### 4.1 方案概览

整体采用 **「一条标准编译管线 + 一套统一显式调用交互 + 单一隔离 `AgentRuntime` 执行内核 + 确定性回放快车道」** 的四层协同架构：

1. **标准化沉淀与录制层（M1）**：对话沉淀与操作录制合流，统一经 `POST /api/genesis/automation/skills/refine`（单轮 LLM 提纯 + 黄金路径剪枝 + 参数抽离 + 确定性降级）产出草稿 → 前端「沉淀预览确认卡」由用户确认 → `POST /api/genesis/automation/skills/compile` 校验并原子落盘 `SKILL.md` + `skill_display.md` + `workflow/steps.json` + `meta/locators.json` + `meta/manifest.json`。
2. **显式调用交互层（M2）**：工作台侧边栏底部输入框支持 `/` 唤起与「技能」按钮，生成技能 Chip；按是否附带改写指令自动分流到“0-Token 确定性快车道”或“显式技能 + Agent 协同”。
3. **隔离运行时层（M3）**：在 `agent_server` 内新增轻量路由 `/api/v1/genesis/workbench/*`，构建与任务空间主 Agent 物理隔离的 `WorkbenchSessionAdapter`（`channel_id="workbench"`、独立 session 目录、独立工具白名单与 `WorkbenchContextRail`），真实挂载专家的 `skills`、`mcps`、`knowledge_bases`、Python/办公工具与浏览器协同工具；通过 SSE 推送标准流式文本、工具进度与前端专有结构化事件（`fill_plan` / `risk_findings` / `step_trace` / `artifact` / `approval_required`）。
4. **上下文治理与三端复用层（M4）**：工作台侧边栏复用 `SkillRetrievalPromptRail` / `SkillUseRail` 实现两阶段披露，下线 `hydrate_agent_skills()` 全文拼接；注册 `run_workbench_automation_skill` 工具并写入 `SKILL.md` 契约，打通工作台、主任务空间（显式选用）、定时任务三端复用。

```mermaid
flowchart TB
    subgraph WebUI["Web / Electron 前端"]
        WDrawer["WorkbenchAiDrawer\n/ 技能唤起 + Chip + 预览确认卡"]
        MainChat["主任务空间 ChatPanel\n仅增强 / 引导文案（主链路不变）"]
        CapHub["能力中心 SkillPanel\n展示 skill_display.md + 来源徽标"]
    end

    subgraph WebServer["app_web.py 同步 Web 服务"]
        AutoAPI["/api/genesis/automation/*\nrefine / compile / runs"]
        WbProxy["/api/genesis/workbench/runtime/*\n同源校验 + 复用 _proxy_http SSE 转发"]
    end

    subgraph AgentServer["agent_server 异步进程（唯一 AgentRuntime）"]
        MainRT["任务空间主 Agent\nchannel_id=web（零修改）"]
        WbRT["WorkbenchRuntimeBridge\nchannel_id=workbench（物理隔离实例）"]
        WbTools["target_mcp_wrapper.cjs + 5 个宿主工具\n+ 专家 Skills / KB / MCP / 办公沙箱"]
    end

    subgraph Execution["底层执行与资产"]
        SkillFS["agent/workspace/skills/wb-*/\nSKILL.md + skill_display.md + steps.json"]
        FastLane["AutomationSkillRunner\n0-Token 确定性回放 + 有界自愈"]
        ElectronCDP["target_mcp_wrapper.cjs\n单一 CDP 所有者 + 读写租约"]
    end

    WDrawer -->|refine / compile| AutoAPI
    WDrawer -->|快车道回放| AutoAPI
    WDrawer -->|AI 协同 SSE| WbProxy
    MainChat -->|原 WS/HTTP 通道| MainRT
    WbProxy -->|内部 HTTP SSE| WbRT
    WbRT --> WbTools
    AutoAPI --> SkillFS
    AutoAPI --> FastLane
    WbTools -->|共享同一 MCP 连接回放| FastLane
    WbTools -->|标准 MCP stdio| ElectronCDP
    FastLane -->|MCP stdio| ElectronCDP
    MainRT -. 仅显式选中 wb-* 时按需调用 .-> FastLane
    CapHub -->|原生 _apply_skill_display| SkillFS
```

*箭头说明：实线为正常请求/调用流；虚线为主任务空间仅在用户显式选用 `wb-*` 技能时的受控按需调用路径，普通问答完全不触发。*

### 4.2 关键决策

#### D-01 沉淀与录制采用「LLM 单轮提纯 + `skill-creator` 规范同源 + 一键转深度优化」，而非直接跑多轮对话式 `skill-creator`

- **选择与依据**：`skill-creator` 的多轮访谈、社区搜索、评测与 `.zip` 交付流程耗时 2~5 分钟，不适合工作台“随手沉淀/录制”的高频轻交互；但产物必须遵守同一套 `SKILL.md` + `skill_display.md` + 触发型 `description` + 校验器标准。因此采用 Single-Shot LLM 提纯（3~5 秒）+ 预览确认卡 + 一键转 `skill-creator`（`scene=edit_skill`）的分层设计。
- **代价与成立条件**：单轮 LLM 提纯对极其复杂的条件分支无法一次完美抽象，需依靠“转技能大师深度优化”承接；若当前无可用 LLM 或超时（12 秒），自动降级为确定性提纯器并标注“建议补充适用场景”，绝不阻塞保存。
- **实现体现**：M1 的 `genesis_automation/refiner.py`、`compiler.py` 与前端 `SkillSavePreviewCard.tsx`。
- **相关候选**：关联 R-01、R-02。

#### D-02 工作台侧边栏通过 `agent_server` 独立隔离路由接入唯一 `AgentRuntime`，严禁在 `app_web.py` 另起内核或修改主 Agent 主流程

- **选择与依据**：遵循红线 C-01 与 C-02。`app_web.py` 为同步 HTTP 线程服务，不能承载异步 `AgentRuntime`；同时直接在 `interface_deep.py` 中塞入大量 `if workbench:` 分支会威胁主任务空间稳定性。参考仓库现有 `AppRoleAdapter` 与 `JiuwenMate` 隔离范式，在 `genesis_workbench/runtime_bridge.py` 中构造隔离的 `WorkbenchSessionAdapter`（复用 `openjiuwen` 的 `DeepAgent`、`SkillRetrievalPromptRail`、`SkillUseRail`、`model_factory` 与 MCP 装载器），仅在 `agent_http_routes.py` 注册一条轻量前缀分发入口 `/api/v1/genesis/workbench/*`。
- **代价与成立条件**：`app_web.py` 与 `agent_server` 之间增加一次本地回环 SSE 转发（实测延迟 < 5ms）；当 `agent_server` 离线时自动降级回现有 `legacy_loop` 并在 UI 提示“高级办公工具暂不可用”。
- **实现体现**：M3 的 `genesis_workbench/runtime_bridge.py`、`workbench_toolset.py`、`workbench_context_rail.py`。
- **相关候选**：关联 R-03、R-04。

#### D-03 工作台会话采用 `channel_id="workbench"` 与独立工作空间目录，物理阻断对主任务空间的污染

- **选择与依据**：已核实 `session_metadata.py:2093` 仅接纳 `channel_id == "web"`、外部 IM 渠道与 cron 会话进入主侧边栏与置顶区；进一步在 `session.list` 与工作台持久化层中明确隔离：工作台会话**不写入** `<workspace_root>/agent/sessions/`，而是落盘在 `<workspace_root>/workbench_sessions/<wb_session_id>/`（仅保留轻量会话摘要与交付物目录）。
- **代价与成立条件**：工作台历史对话不出现在任务空间左侧历史栏中，符合用户“工作台按业务系统 Tab 协同，任务空间按综合任务管理”的心智；用户若希望把某次工作台产出升级为长期任务，继续使用现有的「转任务空间」按钮显式交接。
- **实现体现**：M3 的 `WorkbenchSessionStore` 与路径约束。
- **相关候选**：无（红线硬约束直接推导）。

#### D-04 浏览器交互直接复用 `target_mcp_wrapper.cjs` 标准 MCP + 5 个宿主机专有工具，严守单一 CDP 连接与零自死锁

- **选择与依据**：经 Round 1 源码核实，`target_mcp_wrapper.cjs` 已原生实现 `@playwright/mcp` 浏览器原语、`WORKBENCH_ACTION_POLICY=read_only|guided_auto` 物理过滤、`verifyLiveDomHighRisk` 实时 DOM 二次校验，以及 `workbench_list_apis` / `workbench_export_api_data` / `workbench_switch_target`。因此**不再对浏览器点击/导航/填表做二次包装**，直接挂载为工作台会话的标准 MCP Server，宿主机 Python 侧仅补充 5 个高价值专有工具（表单预填提案、分页取数、Excel 导出、文件交付、`run_workbench_automation_skill`）。
- **防止嵌套 CDP 死锁**：`WorkbenchSessionAdapter` 在回合内调用 `run_workbench_automation_skill` 时，**必须把当前会话已持有的同一 `target_mcp_wrapper.cjs` 连接句柄注入 `AutomationSkillRunner`（复用连接）**，严禁为同一个 `app_id` 嵌套启动第二个 `target_mcp_wrapper.cjs` 子进程去争抢同一 `workbench:<app_id>` CDP 租约。
- **高危审批单次放行闭环**：当 `target_mcp_wrapper.cjs` 的 `verifyLiveDomHighRisk` 拦截高危点击时，生成一个绑定 `(targetId, elementFingerprint, ttl=60s)` 的一次性 `approval_token` 返回给**宿主 MCP 代理层**（宿主截获并剥离 token，**绝不回传给 LLM**）。前端人工点「允许一次（`approve_once`）」经 `/approval` 验证后，由宿主代理层携带该 `approval_token` 重放被拦截的那一次点击并立即作废 token，彻底防止提示词注入伪造放行，同时解决无限重拦死循环。
- **代价与成立条件**：需要在 `target_mcp_wrapper.cjs` 中增加约 40 行 `approval_token` 一次性签发/核销逻辑；在无 Electron CDP 的纯 Web 环境下，不启动 `target_mcp_wrapper.cjs`，自动退化为仅消费前端随请求上传的 `page_snapshot`（只读分析 + 办公/KB/MCP 能力正常可用）。
- **实现体现**：M3 的 `workbench_toolset.py`、`runtime_bridge.py` 与 `target_mcp_wrapper.cjs`。
- **相关候选**：关联 R-05。

#### D-05 问答框 `/` 显式技能调用采用「单主技能 Chip + 意图分流（快车道 vs 协同态）」

- **选择与依据**：一次输入允许绑定 1 个主技能 Chip（避免同时选多个自动化流程造成执行顺序歧义），支持在 Chip 后追加自然语言指令。若用户仅选中已编译技能且未追加改写指令（或仅提供参数值），前端/后端直接走 `AutomationSkillRunner` 0-Token 确定性快车道；若附带复杂分析、改写或办公文档生成诉求，则携带 `explicit_skill_slug` 进入 `WorkbenchRuntimeBridge`，在 `AgentRuntime` 中精准激活该技能并协同后续工具完成。
- **代价与成立条件**：需要在预览卡与 Chip 中清晰区分“直接回放”与“按技能协同”两种反馈状态，避免用户困惑。
- **实现体现**：M2 的 `WorkbenchSlashMenu.tsx`、`useWorkbenchStore.ts` 与后端分流逻辑。

#### D-06 沉淀技能默认采用 `scope_policy: "workbench_auto_main_explicit"`

- **选择与依据**：工作台沉淀的 `wb-*` 技能强依赖目标业务系统页面上下文。在工作台内打开对应系统时允许自动语义匹配；但在主任务空间普通对话中，若默认参与自动路由，极易在无关任务中误触发桌面端自动化。设置 `workbench_auto_main_explicit` 后，主对话经 `SkillRetrievalToolkit` 原生的 `DisabledSkillsProvider` 扩展点默认过滤该技能，仅在用户通过 `/` 显式选中时将其纳入 `skills_to_use` 并按需暴露 `run_workbench_automation_skill`，既守住主 Agent 零干扰红线，又保留主对话按需调用能力。
- **代价与成立条件**：用户若想在主对话里让模型完全自主发现某个工作台技能，可在技能编辑中将其策略显式切换为 `global_auto`（可选开关）。
- **实现体现**：M1 `manifest.json` 字段与 M4 `DisabledSkillsProvider` 过滤规则。

### 4.3 替代方案与排除理由

| 候选 / 关联决策 | 候选目的与关键差异 | 拒绝或暂缓原因 | 重新评估条件 |
| --- | --- | --- | --- |
| R-01 / D-01 直接把沉淀/录制请求路由进对话式 `skill-creator` | 100% 复用 `skill-creator` 全部多轮访谈、评测与 zip 打包交付 | 交互过重（耗时 2~5 分钟 + 多轮问答 + 手动点保存卡片），破坏工作台“随手沉淀”心智 | 仅作为“用技能大师深度优化”的进阶入口保留，不作为默认一键沉淀主路径 |
| R-02 / D-01 继续纯规则模板拼接，只加前端弹窗让用户手填名称描述 | 开发成本最低，不调 LLM | 无法解决步骤冗余剪枝、UUID 动态参数抽离、以及面向大模型的推式触发描述质量问题，普通员工难以写出高质量 LLM trigger description | 仅作为 LLM 超时/不可用时的兜底降级方案 |
| R-03 / D-02 在 `app_web.py` 进程内直接实例化第二套 `DeepAgent` | 省去一次本机 HTTP SSE 转发 | 违反单一 `AgentRuntime` 原则；`app_web.py` 为同步线程模型，双进程会争抢 `config.yaml`、技能热重载状态、MCP 子进程与 Electron CDP 租约 | 仅当未来 `app_web.py` 与 `agent_server` 合并为单进程时重新评估 |
| R-04 / D-02 直接复用主任务空间 `chat.send`（`channel_id="web"`）并在 `interface_deep.py` 中用 `if is_workbench:` 改造 | 表面上少写一个桥接层 | 直接触碰主任务空间核心代码路径，极易引入主 Agent 提示词污染、会话列表泄漏和回归风险，违背红线 C-01 与二次开发隔离约定 | 不采用 |
| R-05 / D-04 保留现有轻量直连循环，仅手工给 `assistant.py` 补加 2~3 个写死的 `generate_ppt`/`generate_docx` 动作 | 短期代码量小 | 无法覆盖自定义专家的 `knowledge_bases`、`mcps`、全部 `workswarm-builtin` 技能与 Python 沙箱，持续形成第二套阉割引擎维护债务 | 不采用 |

---

## 5. 详细设计

### 5.1 模块责任与关键不变量

#### 模块责任边界

| 模块目录 | 新增/修改类型 | 核心职责 | 明确不承担 |
| --- | --- | --- | --- |
| `jiuwenswarm/genesis_automation/` | 新增 `refiner.py`、`validator.py`；修改 `compiler.py`、`router.py` | M1 技能 LLM 单轮提纯、确定性降级、规范校验、`skill_display.md` 生成、防覆盖 slug 分配、参数模板替换回放 | 不直接管理用户对话会话状态 |
| `jiuwenswarm/genesis_workbench/` | 新增 `runtime_bridge.py`、`workbench_toolset.py`、`workbench_context_rail.py`、`session_store.py`；修改 `router.py`、`agents.py`、`profiles/default_workbench_agent.yaml` | M3 隔离 `AgentRuntime` 会话构造、工作台工具集封装、页面上下文与安全护栏 Rail、工作台独立会话存储与事件映射 | 不修改任务空间主 Agent 配置与存储目录 |
| `jiuwenswarm/server/` | 最小修改 `agent_http_routes.py`（注册 `/api/v1/genesis/workbench/*` 路由分发）；M4 复用 `SkillRetrievalToolkit` 原生 `DisabledSkillsProvider` 扩展点 | 托管 `WorkbenchRuntimeBridge` 异步执行、复用进程内模型/MCP/Skill 基础设施 | 不改动 `channel_id="web"` 主流程与 `SkillRetrievalPromptRail` 核心逻辑 |
| `jiuwenswarm/channels/web/app_web.py` | 最小修改：增加 `/api/genesis/workbench/runtime/*` 同源校验 + SSE 透传代理 | 统一 Web 入口代理与 `agent_server` 离线检测 | 不运行 `AgentRuntime` |
| `jiuwenswarm/channels/web/frontend/src/genesis/workbench/` | 新增 `SkillSavePreviewCard.tsx`、`WorkbenchSlashMenu.tsx`、`workbenchSkillBridge.ts`；修改 `WorkbenchAiDrawer.tsx`、`useWorkbenchStore.ts`、`workbenchApi.ts` | M1 沉淀/录制预览确认卡与转 `skill-creator` 跳转；M2 `/` 唤起浮层、底部技能按钮与 Chip；M3 SSE 流式消费与文件交付卡片渲染 | 不改动主任务空间消息发送协议 |
| `jiuwenswarm/channels/web/frontend/src/components/` | 极轻量修改 `ChatPanel/InputArea.tsx`（placeholder 提示）、`SkillPanel/`（展示工作台来源徽标与目标系统） | 提升 `/` 可发现性与工作台技能视觉区分 | 不改动主对话核心编排逻辑 |

#### 关键不变量（Invariants）

- **INV-01（主 Agent 零回归）**：对于任意 `channel_id="web"` 且未显式指定 `wb-*` 技能的会话，其 System Prompt 文本、默认挂载 Tool 名称集合、`session.list` 返回列表与修改前 100% 一致。
- **INV-02（技能目录规范完整性）**：经 `compile_automation_skill()` 落盘的任意技能目录，必同时存在通过 `validate_automation_skill_bundle()` 校验的 `SKILL.md`、`skill_display.md`（四语字段非空）、`workflow/steps.json`、`meta/locators.json`、`meta/manifest.json`，写入采用临时目录 + 原子替换，绝不产生半成品目录。
- **INV-03（默认零静默覆盖）**：未显式传入 `overwrite_slug` 时，`compile_automation_skill()` 绝不覆盖磁盘上已存在的同名技能目录。
- **INV-04（只读物理隔离与模式切换生效）**：当 `exec_mode == "read_only"` 时，`target_mcp_wrapper.cjs` 必须以 `WORKBENCH_ACTION_POLICY=read_only` 启动（物理隐藏所有 `WORKBENCH_WRITE_TOOLS`），且宿主机工具层不注册含写步骤的回放执行；当用户在同 Tab 将 `exec_mode` 从 `guided_auto` 切回 `read_only` 时，**强制销毁并按 `read_only` 策略重建该 Tab 的 `target_mcp_wrapper.cjs` 子进程**，绝不遗留高权限进程。
- **INV-05（高危动作零静默放行与防伪造）**：任何命中高危语义（提交、审批通过、付款、删除、发布、确认下单等）的动作，均由 `target_mcp_wrapper.cjs` 实时 DOM 二次校验拦截；单次放行凭证 `approval_token` 仅在宿主内存中短暂持有（TTL 60s、绑定目标元素指纹），绝不进入 LLM 上下文。
- **INV-06（凭证零落盘与零外泄）**：密码、口令、Cookie、Authorization Header、Token 永不写入 `SKILL.md`、`steps.json`、`locators.json`、工作台会话历史或审计日志。
- **INV-07（服务端权限与租户权威）**：`agent_server` 的 `/api/v1/genesis/workbench/*` 强制通过 `_rebuild_identity_from_headers` 还原多租户上下文，硬编码 `channel_id="workbench"`，并从服务端权威目录解析 `allowed_origins` 与专家配置，绝不采信客户端请求体篡改权限边界。

---

### 5.2 M1（P0）详细设计：标准化技能沉淀与录制管线

#### 5.2.1 关键模块与函数设计

1. **`jiuwenswarm/genesis_automation/refiner.py`（新增）**
   - `refine_automation_skill_draft(payload: dict[str, Any], *, llm_caller: Callable | None = None, timeout_s: float = 12.0) -> dict[str, Any]`（同步函数，供 HTTP 路由调用）
   - **职责**：对协同对话 `stepTrace` 或操作录制 `steps` 执行黄金路径提纯与参数化草稿生成。
   - **输入要点**：
     - `source_type`: `"chat_trace" | "recording"`（必填）
     - `user_intent`: `str`（对话沉淀时必带用户原始指令 + 最终摘要；录制时为可选场景说明）
     - `app_id`, `app_name`, `page_url`
     - `raw_steps`: 原始步骤列表（含 locator、apiMeta、value 等）
     - `export_config`: 可选 Excel 导出配置
   - **处理流水线**：
     1. **敏感字段与失败步骤预清洗**：先执行 `_SECRET_RE` 剔除敏感输入、剔除 `status=="error"` 步骤、合并连续重复只读查询与无效来回切换。
     2. **单轮 LLM 提纯（遵循 `skill-creator` 规范 prompt）**：要求模型严格返回 JSON：
        - `slug_base`: 语义化英文 kebab-case（如 `inspect-agent-detail-screenshot`，长度 4~36，不含 `wb-` 前缀）；
        - `display_name_zh` / `display_name_en`: 简洁业务名（中文 ≤ 20 字，如「查看智能体详情并截图」）；
        - `description_zh` / `description_en`: 给用户看的一句话业务说明；
        - `agent_description`: 给大模型看的推式触发描述（明确包含“做什么 + 适用系统 + 典型用户触发说法 + 不适用边界”，60~260 字）；
        - `params_schema`: 自动识别并抽离的动态参数（例如检测 URL 中的 UUID/数字 ID、输入值、序号词“第 3 个”，抽离为 `{"name": "target_agent", "label": "目标智能体名称或序号", "type": "string", "required": false, "default": "第3个", "example": "Assistant 知识问答工作流"}`）；
        - `refined_steps`: 剪枝并替换 `{{param_name}}` 模板变量后的标准原语步骤（每步保留原 `step_id` 映射以便回溯 `locators`）；
        - `trigger_policy`: `"auto" | "manual_only"`（若含表单写入或强特定参数默认 `"manual_only"`，纯查询导出默认 `"auto"`）；
        - `warnings`: 提示给用户的注意事项（如“检测到第 3 步包含具体实例 ID，已自动抽离为参数 `target_agent`”）。
     3. **确定性降级兜底**：当 `llm_caller is None`、超时（> 12s）、返回非 JSON 或校验失败时，自动运行 `_deterministic_refine()`：从 `user_intent` 提取前 18 字作中文名，检测 URL UUID / 输入框值生成基础参数提示，生成结构化触发描述，并在返回体标记 `refined_by: "fallback"` 与 `fallback_reason`，绝不让前端报错卡死。

2. **`jiuwenswarm/genesis_automation/validator.py`（新增）**
   - `validate_automation_skill_bundle(skill_dir: Path) -> list[str]`
   - **职责**：对齐 `skill-creator-normal/scripts/quick_validate.py` 与 `skill-creator` 强制交付规则，校验：
     - `SKILL.md` 存在、以合法 YAML frontmatter 开头、`name == skill_dir.name`（kebab-case，≤ 64 字符）、`description` 非空且 ≥ 15 字符且不含禁止占位语（如 `"由协同对话沉淀"`）；
     - `skill_display.md` 存在且四字段 `display_name_zh` / `description_zh` / `display_name_en` / `description_en` 均非空；
     - `workflow/steps.json`、`meta/locators.json`、`meta/manifest.json` 为合法 JSON 且 `steps` 非空、所有 `op` 在 `ALLOWED_STEP_PRIMITIVES` 内、无敏感字段残留、SHA-256 哈希一致。
   - 返回错误列表；空列表代表校验通过，非空时拒绝原子提交并抛 `WorkbenchError(422, "SKILL_VALIDATION_FAILED", ...)`。

3. **`jiuwenswarm/genesis_automation/compiler.py`（修改）**
   - **防覆盖 Slug 分配**：
     - 若传入 `overwrite_slug`，校验该 slug 存在且属于 `workbench-automation` 后执行覆盖更新（并自动备份 `locators.prev.json`）；
     - 若未传入 `overwrite_slug`，生成 `wb-{app_ascii}-{slug_base}`；若目标目录已存在，则自动追加 `-{6位唯一短随机/时间哈希}`，确保 **INV-03**。
   - **跨平台原子落盘（兼顾 Windows / macOS / Linux）**：所有文件先写入同级隐藏临时目录 `.tmp-{slug}-{uuid}` → 运行 `validate_automation_skill_bundle()`；校验通过后：
     - **新建技能（目标目录不存在）**：`os.replace(tmp_dir, target_dir)`；
     - **显式 `overwrite_slug` 覆写（目标非空目录存在）**：因 Windows 下 `os.replace()` 无法直接覆盖非空目录，统一采用安全两步交换：`os.replace(target_dir, backup_dir)` → `os.replace(tmp_dir, target_dir)` → 删除 `backup_dir`；若第二步失败则将 `backup_dir` 迁回原位并清理 `tmp_dir`，确保任意异常不丢旧技能、不留半成品。
   - **标准 `SKILL.md` 正文升级**：
     - Frontmatter 保留 `name`、`description`（高质量推式触发词）、`source: workbench-automation`、`scope_policy`、`app_name`、`target_url`、`step_count`、`created_at`；
     - 正文结构：
       1. `## 适用场景与触发边界`
       2. `## 输入参数`（渲染 `params_schema` 表格）
       3. `## 执行方式（双层混合）`：**明确写入工具调用契约**——“优先调用工具 `run_workbench_automation_skill(skill_slug="<slug>", params={...})` 执行确定性回放；若需按用户要求做额外筛选、比对或生成办公文档，在回放获取结果后结合其他工具继续完成。”
       4. `## 流程步骤概览`
       5. `## 安全与合规护栏`
   - **同步生成 `skill_display.md`**：
     ```yaml
     ---
     display_name_zh: 查看智能体详情并截图
     description_zh: 在启元AI Studio 中定位指定智能体、打开详情页并截取完整配置页面。
     display_name_en: Inspect Agent Detail & Screenshot
     description_en: Locate a target agent in Genesis AI Studio, open its detail page, and capture a screenshot.
     ---
     ```
   - **参数模板增强（修复 `runner.py` 现有缺口）**：经 Round 1 核实，`runner.py:335-350` 的 `_bind_step_params` 已有 `{{k}}` 替换但存在两处缺口（无入参时不填 `default`；不替换 `locators.json` 中的 `{{k}}`）。本次同步扩展：
     - 新增 `_resolve_runtime_params(params, params_schema)`：自动补齐 `default` 默认值，校验 `required=true` 的必填参数（缺失时抛出结构化 `WorkbenchError(400, "MISSING_REQUIRED_PARAMS", ..., detail={"missing": [...]})` 供前端弹窗补填）；
     - 新增 `_bind_locator_params(locator, resolved_params)`：对 `locators[step_id]` 的 `name`/`text`/`aria_label`/`container_text`/`href`/`url_pattern` 执行 `{{k}}` 安全替换，替换后对 `url`/`href` 执行 `allowed_origins` 同源二次校验，防止参数注入导致跨站跳转（SSRF/Open Redirect）。
   - **跨进程技能缓存同步**：`compile_automation_skill()` 在 `app_web.py` 原子落盘完成后，主动向 `agent_server` 发送轻量通知（或由前端同时触发刷新 `compiledSkills` 与 `WorkbenchRuntimeBridge` 的会话技能目录失效标记），确保新沉淀的技能在 1 秒内对侧边栏和能力中心立即可见，无需重启服务。

#### 5.2.2 M1 接口契约

| 入口 | 调用方 | 输入与成功结果 | 失败语义 |
| --- | --- | --- | --- |
| `POST /api/genesis/automation/skills/refine` | `WorkbenchAiDrawer`（沉淀按钮 / 停止录制） | 输入：`source_type`、`user_intent`、`app_id`、`app_name`、`page_url`、`steps`、`export_config`。<br/>返回 `200`：`{ "draft": SkillRefinedDraft, "refined_by": "llm" \| "fallback", "warnings": [...] }` | 400（空步骤/非法结构）；LLM 失败不报错，降级 `fallback` 返回 200 |
| `POST /api/genesis/automation/skills/compile`（向后兼容扩展） | `SkillSavePreviewCard` | 兼容旧字段，新增可选 `slug_base`、`overwrite_slug`、`display_name_zh/en`、`description_zh/en`、`agent_description`、`params_schema`、`trigger_policy`、`scope_policy`。<br/>返回 `201`：`{ "skill": { "slug", "manifest", "steps", "locators", "path" } }` | 400（参数非法）；422（结构校验失败，无磁盘残留）；409（`overwrite_slug` 不属于工作台自动化技能） |

#### 5.2.3 前端交互设计（`SkillSavePreviewCard.tsx`）

- 无论是点击协同消息下的「将本次 N 步沉淀为可复用技能」，还是停止录制，均打开同一个轻量「技能沉淀预览确认卡」（内嵌于抽屉顶部/浮层，不打断页面）：
  - **加载态**：骨架屏 + 文案“正在按标准规范提纯步骤与参数…（约 3~5 秒）”；
  - **编辑态**：
    - 技能中文名（AI 预填，可改）+ 给人看的适用场景说明（可改）；
    - 折叠项「高级：大模型触发描述与英文展示」（默认折叠，AI 已按 `skill-creator` 写好，进阶用户可展开微调）；
    - 「识别出的动态参数」Chips（如 `target_agent: 目标智能体`，可删减或改默认值）；
    - 「提纯后的步骤清单」（可勾选剔除多余步骤、标记高危确认点）；
    - 「触发策略」单选：`本系统自动匹配 + / 调用`（`auto`） / `仅手动或 / 显式调用`（`manual_only`）；
    - 若检测到已有同系统相似技能，提示“作为新技能保存”或“更新已有技能”。
  - **操作区**：
    - 主按钮：「保存为标准技能」；
    - 次按钮：「保存并交由技能大师深度优化」（保存草稿后，直接复用现有 `SkillPanel` 的 `edit_skill` 跳转协议打开主聊天并预置 `skill-creator` + `target_skill=<slug>`，零重复开发！）；
    - 取消按钮：「放弃」。

---

### 5.3 M2（P1）详细设计：问答框 `/` 显式技能调用

#### 5.3.1 工作台侧边栏显式调用（`WorkbenchSlashMenu.tsx` + `WorkbenchAiDrawer.tsx`）

1. **双触发入口**：
   - **键盘触发**：在输入框光标位于行首或空格后键入 `/` 时立即唤起浮层，支持继续输入关键词实时过滤（匹配 `display_name_zh`、`name`、`slug`、`description_zh`、`app_name`）；
   - **按钮触发**：在输入框底部左下角工具栏 `本地`、`资料库` 旁新增 `技能` 轻按钮（带当前系统可用技能数角标），点击直接打开同一浮层；
   - **Placeholder 引导**：升级为 `输入 / 调用技能，或向 AI 描述你想在「${currentAppName}」完成的操作…`。
2. **浮层分组与无障碍键盘体验**：
   - 分组顺序：**① 当前系统技能（置顶）→ ② 通用工作台与办公技能 → ③ 其他系统技能**；
   - 每行显示：技能中文展示名 + 一行简介 + 来源标签（如 `确定性回放` / `办公技能`）+ 参数数量徽标；
   - 键盘支持：`↑` / `↓` 移动高亮，`Enter` 或 `Tab` 选中插入 Chip，`Esc` 关闭浮层；IME 中文输入法组合态（`isComposing`）下不误触发。
3. **结构化技能 Chip 与路由分流**：
   - 选中后在输入框顶部（或内联头部）展示可点击 `×` 或行首 `Backspace` 删除的技能 Chip：`[⚡ 查看智能体详情]`，若该技能定义了 `params_schema`，在 Chip 旁轻量提示可填参数（例如提示：`可补充：目标智能体名称或序号`）。
   - **发送时的双轨路由规则**：
     - **规则 A（纯确定性快车道）**：选中的是 `workbench-automation` 已编译技能 + 用户未在输入框填写额外自然语言指令 + 必填参数均有默认值（或全部在 Chip 参数表单填完）→ 直接调用 `AutomationSkillRunner` 0-Token 执行并展示 `WorkbenchSkillRunnerView` / `LiveAutomationCard`；
     - **规则 B（显式技能 + AI 协同）**：选中的是办公技能/通用技能，**或**选中已编译技能但用户附带了自然语言指令（如“看第 5 个，对比 Stable/Preview 并生成 Word”）→ 携带 `explicit_skill_slug: string` 与 `explicit_skill_params?: Record<string, unknown>` 发送给工作台 AI 运行时（M3 中直接映射为 `AgentRuntime` 的 `skills_to_use=[explicit_skill_slug]`）。
4. **主任务空间 `InputArea.tsx` 最小增强**：
   - 仅更新空输入框 placeholder 提示文案加入“输入 `/` 快速调用技能或命令”，以及在 `SkillPickerPanel` 中为 `source === "workbench-automation"` 展示小型徽标 `工作台`（不触碰任何发送、存储或主 Agent 逻辑）。

---

### 5.4 M3（核心架构对齐）详细设计：工作台侧边栏隔离接入 `AgentRuntime`

这是本次设计的核心架构章节，重点保证 **“复用唯一内核能力 + 物理零影响主任务空间 + 保留工作台全部专有交互”**。

#### 5.4.1 进程拓扑与路由边界

```mermaid
sequenceDiagram
    participant UI as WorkbenchAiDrawer (前端)
    participant Web as app_web.py (同步 Web 进程)
    participant Srv as agent_server (唯一 AgentRuntime)
    participant Tools as target_mcp_wrapper + 5宿主工具
    participant Elec as Electron WebContentsView (CDP)

    UI->>Web: POST /api/genesis/workbench/runtime/turn (SSE)
    Web->>Web: _is_same_origin() + 复用 _proxy_http(stream_sse=True)
    Web->>Srv: 内部转发 POST /api/v1/genesis/workbench/turn (携带身份头)
    Srv->>Srv: 校验多租户身份 + 硬编码 channel_id=workbench
    Note over Srv: 独立 DeepAgent 实例 + 按 exec_mode 挂载受控 MCP\n真实装配 Expert 的 skills / mcps / kb / 办公沙箱
    Srv->>Tools: 浏览器取数 / 同连接回放技能 / KB检索 / Python生成PPT
    Tools->>Elec: 标准 MCP stdio (读写互斥租约 + 同源白名单)
    Elec-->>Tools: 页面数据 / 截图 / 高危拦截 (含宿主独占 approval_token)
    Tools-->>Srv: Tool Result (已剥离 token，含结构化 UI payload)
    Srv-->>Web: SSE: text_delta / step_trace / fill_plan / approval_required / artifact / done
    Web-->>UI: 无缓冲实时透传 SSE 帧
    UI->>UI: 渲染步骤卡 / 高亮表单 / 人工审批卡 / PPT下载卡
```

- **单点最小挂接**：仅在 `jiuwenswarm/server/agent_http_routes.py` 注册 3 个隔离路由并委托给 `jiuwenswarm/genesis_workbench/runtime_bridge.py`：
  - `POST /api/v1/genesis/workbench/turn`：发起一轮工作台 AI 协同（`Content-Type: text/event-stream`），强制走 `_rebuild_identity_from_headers` 校验租户身份并硬编码 `channel_id="workbench"`；
  - `POST /api/v1/genesis/workbench/approval`：提交人工高危确认结果（`approve_once` / `manual_done` / `abort`），验证 `approval_id` 归属当前 `wb_session_id` 后唤醒挂起协程（`approve_once` 由宿主层携带暂存的 `approval_token` 单次放行）；
  - `POST /api/v1/genesis/workbench/cancel`：取消正在运行的工作台回合，释放 CDP 租约与异步任务。
- **`app_web.py` 复用既有 SSE 代理**：新增 `/api/genesis/workbench/runtime/*` 分发分支，复用 `_is_same_origin` 与现有 `_proxy_http(..., stream_sse=True)`（`app_web.py:906-1017`）及 `resolve_agent_http_base()`，零自造代理轮子；若 `agent_server` 不可达（502/503），返回可识别错误码 `WORKBENCH_RUNTIME_UNAVAILABLE`，前端在配置允许时自动降级调用原 `/api/genesis/workbench/assistant/step` 并显示“基础协同模式”轻提示。

#### 5.4.2 隔离会话构造与主 Agent 零干扰保证（`WorkbenchRuntimeBridge`）

新增 `jiuwenswarm/genesis_workbench/runtime_bridge.py`：

| 组件 | 职责 | 与主任务空间主 Agent 的隔离机制 |
| --- | --- | --- |
| `WorkbenchSessionKey` | 唯一标识：`wb:{app_id}:{tab_session_id}:{agent_id}` | 独立缓存字典 `self._sessions`，**不进入** `SessionAssembler.adapters` 主会话池 |
| `WorkbenchSessionStore` | 落盘于 `<workspace_root>/workbench_sessions/<wb_session_id>/`（含 `history.jsonl`、`artifacts/`、`tmp/`） | **完全不写入** `<workspace_root>/agent/sessions/`，从物理磁盘上杜绝污染主任务空间历史列表、置顶区与归档列表 |
| `WorkbenchAgentFactory` | 复用 `model_factory.py`（共享企业/个人模型配置）、`SkillRetrievalPromptRail`、`SkillUseRail`、MCP 连接器与办公/Python 执行工具，构造独立 `DeepAgent` 实例 | 每次按工作台所选 `WorkbenchAgentOption`（通用助手 / 自定义专家 / 数字员工）组装专属 `ability_manager` 与 `system_prompt_builder`，绝不修改主 Agent 的全局单例或默认 Rail |
| `WorkbenchContextRail` | `before_model_call` 阶段将本次请求的左侧页面精简快照、跨标签 `@引用`、附件摘要包裹在 `<untrusted_webpage_content>` 注入临时上下文，回合结束清理 | 仅注册在 `WorkbenchSessionAdapter` 中，主任务空间 Agent 零感知 |
| `WorkbenchApprovalGate` | 复用 `asyncio.Event` + `approval_id` 挂起等待用户审批高危浏览器动作（超时 180 秒自动中止并释放租约） | 独立于主任务空间的 `RootPermissionQueue` 会话键，不会与主会话审批弹窗串台 |

#### 5.4.3 真实全量能力装配（解决预期差的核心）

当用户在侧边栏选择某位专家（含 `default-general`、自定义专家 `expert:<id>`、数字员工 `colleague:<id>`）时，`WorkbenchAgentFactory` 按以下契约**真实装配全部能力**：

1. **`skills` 真实装配**：
   - 将 `default_workbench_agent.yaml` 或专家 `manifest.json` 声明的 `skills` 目录纳入该会话的 `SkillUseRail` / `SkillRetrievalPromptRail` 范围（启用标准三层渐进披露，不再截断为 5 篇全文硬塞）；
   - 同时启用对应的办公文件与 Python 执行沙箱工具（工作目录限定在当前 `workbench_sessions/<wb_session_id>/artifacts/` 与资料库只读挂载目录），使 `ppt-generator`、`docx-pro`、`pdf-extraction`、`xlsx` 等技能**真正具备运行脚本并产出 `.pptx`/`.docx`/`.xlsx`/`.pdf` 文件的能力**！
2. **`mcps` 真实装配**：
   - 解析专家 `manifest.json` 中的 `mcps` / `mcp_servers`，复用 `jiuwenswarm/common/mcp_config.py` 的 `build_mcp_server_config()` 装载到该工作台会话实例（仅装载已启用且通过 `preflight_mcp_server_reachable` 校验的服务，失败项记日志并作为轻提示返回，不阻断对话）。
3. **`knowledge_bases` 真实装配**：
   - 解析专家 `manifest.json` 中的 `knowledge_bases`，挂载只读知识库检索工具（具体数据源适配见假设 H-01，实现前核实平台 KB API 与本地 `genesis_library` 索引接口，统一暴露 `search_workbench_knowledge(query, kb_ids, top_k)`）。
4. **浏览器 MCP + 5 个宿主机专有工具装配（精简去重，杜绝二次包装与 CDP 死锁）**：
   - **直接挂载 `target_mcp_wrapper.cjs` 为标准 stdio MCP Server**（仅当 Electron CDP 可用时启动）：
     - 自动带入 `PLAYWRIGHT_MCP_SESSION_ID=workbench:<app_id>`、`WORKBENCH_ACTION_POLICY=<exec_mode>` 与服务端权威 `allowed_origins`；
     - 原生获得 `@playwright/mcp` 浏览器原语（`read_only` 模式下 `target_mcp_wrapper.cjs` 物理剔除全部 `WORKBENCH_WRITE_TOOLS`）+ 既有 3 个自定义工具（`workbench_list_apis`、`workbench_export_api_data`、`workbench_switch_target`）；
     - 宿主 MCP 代理拦截 `REQUIRES_HUMAN_CONFIRMATION` 与 `approval_token`，剥离 token 后经 `WorkbenchApprovalGate` 推送 `approval.required` SSE 挂起等待。
   - **宿主机 Python 侧仅补充 5 个专有工具**（无浏览器重复包装）：
     1. `workbench_propose_fill_plan`（只读提案：生成 `fill_plan` + `risk_findings` 推送 `ui.fill_plan` 供前端高亮预填，不直接改页）
     2. `workbench_fetch_paginated_api`（只读拉数：基于捕获接口分页抓数落盘会话 `tmp/` 并返回摘要，防大列表撑爆上下文）
     3. `workbench_export_excel`（复用 `excel_exporter.py` 确定性聚合出表，推送 `ui.artifact`）
     4. `workbench_deliver_file`（将办公/Python 技能生成的 `.pptx`/`.docx`/`.pdf`/`.xlsx` 登记为侧边栏交付卡片，推送 `ui.artifact`）
     5. `run_workbench_automation_skill`（**共享同一会话已持有的 `target_mcp_wrapper.cjs` 连接句柄**驱动 `AutomationSkillRunner` 确定性回放，杜绝双进程抢占 CDP 死锁；`read_only` 模式下若技能包含任何写原语则直接拒绝执行）

#### 5.4.4 SSE 统一事件协议（向后兼容前端现有卡片体验）

`POST /api/genesis/workbench/runtime/turn` 输出标准 SSE（`event: <type>\ndata: <json>\n\n`）：

| 事件类型 | 关键字段 | 前端消费行为 |
| --- | --- | --- |
| `turn.started` | `turn_id`, `wb_session_id`, `agent_name`, `loaded_capabilities`（已挂载技能/MCP/KB 计数） | 初始化流式消息气泡与实时状态头 |
| `step.trace` | `step_id`, `type`, `label`, `status` (`running`\|`done`\|`error`), `locator?`, `api_meta?`, `summary?` | 更新 `StepTraceCard`；**M3→M1 桥接映射**：`WorkbenchRuntimeBridge` 在输出 `step.trace` 时，自动将标准 MCP 工具名归一化为 `compiler.py` 的受控原语（`browser_click→click`、`browser_navigate→navigate`、`browser_type`/`browser_fill_form→fill`、`browser_select_option→select`、`workbench_export_api_data`/`workbench_fetch_paginated_api→capture_api`、`browser_take_screenshot→capture_screenshot`、`workbench_export_excel→run_transform`），保障 M3 协同轨迹可直接无缝进入 M1 沉淀管线 |
| `text.delta` | `delta` | 增量渲染 Markdown 回复文本 |
| `ui.fill_plan` | `fill_plan[]`, `risk_findings[]`, `requires_human_submit` | 渲染现有「智能填报方案」与「一键填入左侧表单」卡片 |
| `ui.screenshot` | `image_data_url`, `caption`, `page_url`, `captured_at` | 渲染现有截图卡片与下载按钮 |
| `ui.artifact` | `kind` (`excel`\|`pptx`\|`docx`\|`pdf`\|`file`), `filename`, `file_path`, `preview_rows?`, `summary?` | 渲染通用文件交付卡片（打开 / 存入资料库 / 定位文件） |
| `approval.required` | `approval_id`, `action_type`, `label`, `reason`, `risk_level` | 弹出高危人工确认卡片，用户点击后调 `/approval` 唤醒挂起协程 |
| `turn.done` | `turn_id`, `model_used`, `usage`, `can_compile_skill` | 结束流式态；若有成功浏览器步骤，显示「将本次 N 步沉淀为可复用技能」按钮 |
| `turn.error` | `code`, `message`, `recoverable` | 展示可读错误提示，不丢弃已输出文本与步骤 |

---

### 5.5 M4（P2）详细设计：上下文治理与三端全域打通

1. **下线 `hydrate_agent_skills()` 全文硬塞逻辑**：
   - 在 `AgentRuntime` 模式下，`WorkbenchAgentFactory` 直接复用 `SkillRetrievalPromptRail`（常驻仅注入当前系统匹配的精简目录：`slug` + 推式触发 `description` + 参数摘要；命中或 `/` 显式指定后由 `SkillUseRail` 按需加载 `SKILL.md` 正文）；
   - 仅当降级到 `legacy_loop` 时保留 `hydrate_agent_skills()` 并将单技能截取上限下调且优先加载 `explicit_skill_slug`。
2. **三端复用打通（最小侵入实现，严守主 Agent 红线）**：
   - **工作台侧边栏**：`wb-*` 技能可按域名自动匹配（`trigger_policy == "auto"`）或通过 `/` 显式调用，经共享连接调用 `run_workbench_automation_skill` 秒级回放；
   - **主任务空间（零侵入主流程方案）**：
     - 经 Round 1 核实，`SkillRetrievalToolkit`（`skill_retrieval_toolkits.py:33-37`）已原生提供 `DisabledSkillsProvider` 扩展点。主任务空间无需改动 `SkillRetrievalPromptRail` 或上游 `openjiuwen.SkillFS`，只需在现有 `disabled_skills_provider` 中对 `scope_policy == "workbench_auto_main_explicit"` 的技能做默认过滤（未通过 `/` 显式选中时对主 Agent 不可见，确保 **INV-01**）；
     - 当用户在主任务空间通过 `/` 或 `+ -> 技能` **显式选中**某个 `wb-*` 技能（`skills_to_use` 包含它）时，通过会话级按需工具注册钩子暴露 `run_workbench_automation_skill`（仅当前回合/显式选用时可见，未选时主 Agent 工具列表 0 变化）；桌面端 Electron 在线时调用回放并交付产物，离线（纯 Web）时 fail-closed 返回 `DESKTOP_OFFLINE` 提示。
   - **定时任务（Cron）**：复用现有 `AutomationSkillRunner` 触发通道，执行前检查 `desktop_online` 与高危 checkpoint 策略（无人值守模式遇高危动作强制暂停并发送待确认通知，绝不自动跳过）。
3. **能力中心展示升级**：
   - 经 Round 1 核实，`skill_manager.py:7503-7558` 的 `_parse_skill_display_md` / `_apply_skill_display` **已原生支持 `skill_display.md`**。M1 写出 `skill_display.md` 后，能力中心卡片与 `SkillPickerPanel` 零解析改造即可自动展示中文名与人类友好简介；
   - 仅在前端卡片轻量补充读取 `meta/manifest.json` 的来源/目标系统徽标（`工作台自动化` + `启元AI Studio`），「编辑」按钮直接复用现有 `SkillPanel` 的 `handleEditSkill` → `skill-creator`（`scene=edit_skill`）。

---

### 5.6 并发、生命周期与异常恢复设计

#### 5.6.1 并发与锁保护
- **会话级串行锁**：每个 `wb_session_id` 在 `WorkbenchRuntimeBridge` 内持有一把 `asyncio.Lock`，同一工作台 Tab 同一时刻仅允许 1 个活跃 turn；若前序 turn 仍在运行，新请求返回 `409 WORKBENCH_TURN_BUSY`（或由前端先触发 `/cancel`）。
- **Tab 级 CDP 独占租约**：同一 `app_id` 的 `WebContentsView` 在「侧边栏探索态」「确定性技能回放」「操作录制」三者之间严格互斥（复用现有 `workbench_views.cjs` 读写 Lease 与前端 `recordingByTab` / `skillRunBannerByTab` 守卫），杜绝双控制器抢占 CDP。
- **技能编译跨进程原子落盘与缓存刷新**：因 `app_web.py` 与 `agent_server` 为双进程，不依赖单进程锁防跨进程竞争，而是以 **独立临时目录 `.tmp-{slug}-{uuid}` + `os.replace()` 原子目录迁入 + 默认不覆盖新 slug** 保证落盘原子性；落盘完成后触发 `WorkbenchRuntimeBridge` 对应技能目录缓存失效，确保新技能立即生效。
- **空闲会话回收与模式切换重建**：`WorkbenchRuntimeBridge` 维护会话 LRU（默认上限 16 个活跃工作台会话）与空闲 TTL（默认 30 分钟），超时自动关闭该会话持有的 MCP 子进程与内存对象；用户切换专家（`agent_id` 变更）或切换 `exec_mode`（尤其从 `guided_auto` 切回 `read_only`）时，**强制终止旧 `target_mcp_wrapper.cjs` 子进程并按新策略重建**，防止权限残留与进程泄漏。

#### 5.6.2 异常、超时与取消语义

| 失败场景 | 处置与状态结果 | 副作用与恢复 |
| --- | --- | --- |
| M1 `refine` 阶段 LLM 超时（>12s）或 JSON 解析失败 | 自动降级 `_deterministic_refine()` 返回 200 草稿 + `refined_by="fallback"` | 无副作用；用户可直接在确认卡手改后保存 |
| M1 `compile` 阶段结构校验失败 | 返回 422 与具体错误项，清理 `.tmp-*` 临时目录 | 零磁盘污染，不覆盖已有技能 |
| M3 `agent_server` 不可达或崩溃 | `app_web.py` 返回 503 + `WORKBENCH_RUNTIME_UNAVAILABLE` | 前端提示并在允许时回退 `legacy_loop`；可一键重试 |
| M3 高危审批超时（180s）或用户点击「中止」 | 释放 `WorkbenchApprovalGate`，工具返回 `USER_ABORTED`，通知 LLM 停止后续写操作 | 已完成的只读查询保留，高危操作未发生 |
| M3 用户点击停止或关闭 Tab（前端 `AbortController` 断流） | 触发 `/cancel` 取消后台协程，立即释放 CDP 租约与子进程句柄 | 已生成并落盘的中间文件留在会话隔离目录，不泄漏句柄 |
| M3 某专家配置的外部 MCP 连接失败 | 跳过该不可用 MCP，向前端发送轻提示，继续使用其余可用工具完成任务 | 不阻断整个工作台会话启动 |

---

## 6. 兼容、迁移与回滚策略

1. **存量 `wb-*` 技能向后兼容**：
   - 对于改造前已落盘、缺少 `skill_display.md` 或缺少 `scope_policy` 的旧技能（如用户本机已存在的 `wb-ai-studio--ai-studio-cdb735`）：
     - 读取层默认兜底：`display_name` 回退读取 `SKILL.md` frontmatter 的 `display_name` 或 `manifest.json` 的 `name`；`scope_policy` 默认按 `"workbench_auto_main_explicit"` 处理；
     - 在工作台「技能」Tab 卡片上对旧格式技能提供可选的「一键规范化升级」按钮（调用 `refine` + `compile(overwrite_slug=...)` 补齐 `skill_display.md` 与触发词）。
2. **灰度与秒级回滚开关**：
   - 在配置中提供 `workbench.runtime_mode`（默认 `"agent_runtime"`，可设为 `"legacy_loop"`）；出现非预期问题时切回 `"legacy_loop"` 即可立即恢复既有直连循环，且 M1（标准化沉淀）与 M2（`/` 显式调用）在两种模式下均完全可用。
3. **实施依赖顺序**：
   - **M1（P0）→ M2（P1）→ M3（AgentRuntime 接入）→ M4（P2 上下文治理与全域打通）**；每阶段独立可合并、独立可回归测试，不形成巨型一次性大爆炸改动。

---

## 7. 验证与验收计划

| 验收编号 | 对应阶段/红线 | 验证场景 | 预期可观察结果 |
| --- | --- | --- | --- |
| AC-01 | M1 / INV-02 | 对话执行 4 步（含具体 UUID 跳转）后点击沉淀 | 弹出预览确认卡，自动生成语义中文名、`skill_display.md` 四字段、推式触发 `SKILL.md` 与抽离参数；确认保存后通过 `validate_automation_skill_bundle()` |
| AC-02 | M1 / INV-03 | 在同一业务系统连续沉淀 2 个技能且不传 `overwrite_slug` | 生成 2 个不同 slug 目录，首个技能未被覆盖 |
| AC-03 | M1 / 降级 | 模拟 LLM 超时调用 `/skills/refine` | 12 秒内降级返回确定性草稿（`refined_by="fallback"`），确认后可正常落盘 |
| AC-04 | M1 / 衔接 | 点击预览卡「交由技能大师深度优化」 | 跳转进入现有 `skill-creator` `edit_skill` 会话并自动带上目标技能 |
| AC-05 | M2 | 在工作台输入框输入 `/` 及点击底部「技能」按钮 | 弹出分组浮层（当前系统置顶），支持键盘选定生成 Chip；纯回放走确定性快车道，带追问文本走协同态并透传 `explicit_skill_slug` |
| AC-06 | M3 / 能力闭环 | 在工作台侧边栏下达“读取当前页列表并直接生成一份 PPT/Word 摘要” | 无需移交任务空间，侧边栏内通过 `AgentRuntime` 调取数据 + 办公技能直接产出可打开/可存资料库的文件卡片 |
| AC-07 | M3 / 专家装配 | 切换至配置了自定义 `mcps`、`knowledge_bases`、`skills` 的专家 | 对应 MCP 与 KB 工具真实被调用并体现在步骤轨迹与回复依据中 |
| AC-08 | M3 / INV-04,05 | 切换 `read_only` 模式要求点击按钮；`guided_auto` 模式触发提交按钮 | `read_only` 下写工具物理不存在；`guided_auto` 下高危按钮挂起弹出审批卡，选「中止」后页面无提交副作用 |
| AC-09 | M3,M4 / INV-01（红线） | 在主任务空间进行普通问答、查看左侧会话列表、执行原有单元测试 | 工作台对话不出现在任务空间会话列表与置顶区；主 Agent 的默认 System Prompt、工具集合与普通问答行为零变化 |
| AC-10 | M4 / 全域打通 | 在主任务空间未选技能 vs 显式 `/` 选中某 `wb-*` 技能 | 未选时不自动触发；显式选中后桌面端在线可调用 `run_workbench_automation_skill` 执行回放，离线明确提示需桌面端 |

---

## 8. 评审与修订记录

### 2026-12-07 — AI Design Review（Round 1 源码核实与架构修订）

- 审查范围：整体架构 + M1~M4 详细设计（默认审查并修订模式，未变更业务代码，状态保持 `draft` 待用户最终确认）。
- 已核实并修订的实质问题：
  1. **消除过度设计（工具重复包装）**：核实 `target_mcp_wrapper.cjs` 已原生提供 `@playwright/mcp` 工具、`WORKBENCH_ACTION_POLICY` 物理过滤、`verifyLiveDomHighRisk` 与 3 个自定义工具，砍掉冗余二次包装，精简为直挂标准 MCP + 5 个宿主机专有工具（修订 D-04、§5.4.3）。
  2. **修复嵌套 CDP 自死锁**：明确 `WorkbenchRuntimeBridge` 内部调用 `run_workbench_automation_skill` 时共享同一 `target_mcp_wrapper.cjs` 连接句柄，严禁同 `app_id` 启动双子进程（修订 D-04、§5.4.3）。
  3. **闭环高危审批单次放行与防伪造**：补充宿主独占 `approval_token`（绑定目标指纹、TTL 60s、绝不暴露给 LLM）机制，解决 `approve_once` 再次触发 DOM 拦截的死循环（修订 D-04、INV-05、§5.4.1）。
  4. **补齐服务端多租户与只读切回销毁保证**：新增 INV-07（强制 `_rebuild_identity_from_headers` 与服务端权威配置），修订 INV-04 与 §5.6.1 要求 `guided_auto → read_only` 强制销毁重建 MCP 子进程。
  5. **补齐 `runner.py` 参数替换缺口与跨进程缓存刷新**：核实 `_bind_step_params` 缺失默认值回填与 `locators.json` 参数替换，补充 `_resolve_runtime_params`、`_bind_locator_params`（含同源二次校验）与落盘后缓存失效通知（修订 §5.2.1、§5.6.1）。
  6. **简化 M4 主任务空间过滤与能力中心展示**：核实 `SkillRetrievalToolkit` 原生支持 `DisabledSkillsProvider`、`skill_manager.py` 原生支持 `skill_display.md`，零侵入上游核心完成主 Agent 隔离与展示升级（修订 §5.5）。
  7. **复用 `app_web.py` 既有 SSE 代理 & 规范 Mermaid 语法**：明确复用 `_proxy_http(stream_sse=True)`，清理 Mermaid 标签中的 HTML `<br/>`（修订 H-02、§4.1、§5.4.1）。

### 2026-12-07 — AI Design Review（Round 2 整体复审与全链路推演修订）

- 审查方式：通读全文 + 四条端到端链路推演（沉淀/录制链路、`/` 显式调用链路、M3 复合办公+高危审批链路、主任务空间零回归链路）。
- 已发现并修订的实质问题：
  1. **消除跨阶段（M3 → M1）集成断点**：M3 改用 `target_mcp_wrapper.cjs` 标准工具名后，若直接透出 `browser_click` 等名称，触发 M1 沉淀会命中 `UNSUPPORTED_STEP_OP`。已在 §5.4.4 补充 `WorkbenchRuntimeBridge` 输出 `step.trace` 时的标准原语归一化映射表。
  2. **修复 Windows 跨平台目录原子覆写缺陷**：Windows 上 `os.replace(tmp_dir, existing_non_empty_dir)` 会抛 `PermissionError`，已在 §5.2.1 改为“先移入 backup → 迁入 tmp → 删 backup（失败回滚）”的跨平台安全两步交换协议。
  3. **消除文档内部表述不一致**：同步 D-06 与 §5.1 模块责任表，统一以 `SkillRetrievalToolkit` 原生 `DisabledSkillsProvider` 为过滤落点，不再声称修改 `SkillRetrievalPromptRail`。
- 复审结论：连续核对四条核心链路及全部 7 条不变量（INV-01 ~ INV-07）无新的阻塞级缺陷，方案已收敛并足以支撑用户决策与分阶段实施。
