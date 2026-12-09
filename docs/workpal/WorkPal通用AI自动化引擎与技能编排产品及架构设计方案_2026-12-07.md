# 启元AI WorkPal 通用 AI 自动化引擎与技能编排产品及架构设计方案

> **文档日期**：2026-12-07  
> **适用仓库**：`genesis-workpal`（基于 `openJiuwen-ai/jiuwenswarm` 二次开发）  
> **设计层次**：顶层战略 + 总体架构 + 关键机制详细契约（已经 `/design-review` 分层审查与全链路推演修订）  
> **前置依据**：
> - [个人工作台与AI无侵入协作产品及架构设计方案_2026-12-05.md](./个人工作台与AI无侵入协作产品及架构设计方案_2026-12-05.md)
> - [WorkPal与启元生态统一认证及跨端SSO设计方案_2026-12-07.md](./WorkPal与启元生态统一认证及跨端SSO设计方案_2026-12-07.md)
> - [政务合规与端云协同治理设计方案_2026-12-06.md](./政务合规与端云协同治理设计方案_2026-12-06.md)

---

## 一、背景、现状核查与顶层战略决策

### 1.1 核心业务诉求与四类业务模式
企业与政务员工的高频业务大量分布在多个异构 Web 系统（OA、ERP、CRM、BI、研发/AI 平台、政务专网系统）与本地办公文档（Excel/Word/PDF）之间。本方案旨在构建一套**科学、可靠、通用、可沉淀为定制化技能的 AI 自动化引擎**，统一覆盖 4 类业务模式：

| 业务模式 | 典型场景示例 | 核心痛点与硬指标 |
|---|---|---|
| **M1：即席协同操作（Ad-hoc Interactive）** | “帮我打开顶部‘智能体’菜单，看看当前有多少个智能体，按状态分类告诉我” | 需要多步点击、导航、翻页与即时读数，过程透明可视、人可随时介入 |
| **M2：精准取数与规则报表（Extract → Transform → Report）** | “拉取业务系统全量列表数据，按部门和月份去重汇总，按模板规则写入《月度台账.xlsx》” | **统计必须 100% 精准、零漏页、零 LLM 心算幻觉**，支持上百页数据秒级获取 |
| **M3：跨系统搬运与协同填报（Cross-System Sync）** | “把系统 A 的审批单与附件数据提取出来，校验合规后填入系统 B 的报送表单” | 必须尊重目标系统前端校验与级联逻辑，高危提交 100% 人工把关，支持一键撤销 |
| **M4：技能沉淀与周期编排（Skillize & Scheduled Orchestration）** | 将跑通的操作或人工示范一键沉淀为可传参的定制技能，支持一键复用、团队共享或挂载至「定时任务」 | 避免每次从零摸索（慢且贵），同时克服传统 RPA 页面微调即崩溃的脆性 |

### 1.2 基于本仓库真实源码的现状差距审计
经对当前代码实证核查，定位现有工作台能力断层与已就绪资产：

1. **右侧 AI 协同助手现状（单轮静态快照捷径）**：
   - `jiuwenswarm/genesis_workbench/assistant.py`（`analyze_workbench_page`）为单轮无工具循环 REST 接口，仅读取当前页静态 DOM 快照并输出固定 JSON（`reply / risk_findings / fill_plan`）；
   - `jiuwenswarm/channels/desktop/electron/workbench_views.cjs` 目前仅实现 `inspectPage`（表单与纯文本快照）与 `applyFillPlan`（给已有输入框填值），缺少 `click / navigate / scroll / wait / network_capture / python_excel` 工具与多步循环。
2. **录制技能现状（单页操作笔记生成器）**：
   - `workbench_views.cjs`（`startRecording / stopRecording`）仅在当前页监听 `click / change / blur` 并提取文本 `label`，未采集多维稳定定位器，未捕获网络 API；`did-navigate` 会直接清空重置 `entry.recording = false`，无法跨页/跨标签录制；
   - `jiuwenswarm/genesis_workbench/skills_recorder.py` 仅将步骤拼成自然语言 `SKILL.md`，缺少可执行确定性回放能力。
3. **现存工程缺口（必须同步修复）**：
   - `jiuwenswarm/genesis_workbench/agents.py` 中默认「通用 AI 助手」为硬编码函数（`skills=["网页表单解析", "风险条款审查", "文档字段提取"]` 仅为前端静态 UI 标签，无真实配置文件与技能装载）；且在 `assistant.py` 执行时，已选中的「专家 / 专家团 / 数字员工」仅拼接了 `system_prompt`，其声明的 `skills / knowledge_bases / mcps` 并未真正装配执行；
   - `workbench_views.cjs` 中 `acquireMcpTarget` 在标签未打开时直接返回 `null`（无法支撑后台技能自动唤醒）；且 `enforceLiveViewBudget` 目前未接入 `browser_panels.cjs` 已有的 `hasLiveLease(entry)` 检查，会导致活跃后台标签在超过 `MAX_LIVE_VIEWS = 5` 时被误休眠；
   - `target_mcp_wrapper.cjs` 的 `guardedContext` 硬锁单页且 `isHighRiskActionArgs` 仅做参数字符串正则，缺少目标元素真实 DOM 二次校验与跨标签白名单机制。
4. **关键利好底座（70% 底层管道已就绪）**：
   - `electron/main.cjs` 已将 `workbench:<tabId>` 接入 Electron CDP `browserTargetResolver`；
   - `electron/target_mcp_wrapper.cjs` 与 `jiuwenswarm/agents/harness/common/electron_sideview.py` 已打通按 `CDP TargetID` 隔离的 `@playwright/mcp` 通道及 `ELECTRON_RUN_AS_NODE=1` 离线打包契约；
   - WorkPal 主内核已具备完整的 `AgentRuntime`（多步 ReAct、`RootPermissionQueue` 统一审批中断、`SysOperationRail`、`SkillUseRail`）、`jiuwenswarm/office/excel/`、`jiuwenswarm/runtime/cron/` 及 `jiuwenswarm/genesis_skills/`（S-3 Fail-Closed 在线准入与完整性校验）。

### 1.3 自动化技术范式与 RPA 选型决策（是否引入影刀/开源 RPA？）

| 方案路线 | 代表产品 / 项目 | 授权与成本 | 核心优势 | 致命短板 | 决策定位 |
|---|---|---|---|---|---|
| **国产商业 RPA** | 影刀 RPA、来也 UiBot、实在智能 | 商业闭源；企业版/中控/无人值守按机器人按年高额收费 | Windows C/S 老旧客户端、财务网银 UKey 支持极佳 | 无法白标融合进 WorkPal；强依赖脆弱定位器、改版即挂；信创私有化受制于第三方商业授权 | **不作为核心底座**；仅面向已自购影刀客户按需提供外部 MCP 桥接 |
| **开源传统 RPA** | Robocorp / `rpaframework`（Python）、OpenRPA、TagUI（停滞） | `rpaframework` Apache-2.0 免费（云控制面收费） | Python 生态全，内置 Windows UIA / SAP / Excel 封装 | 无低门槛可视化交互与 AI 自愈，本质是面向程序员的脚本库 | **不照搬框架**；仅按需引入底层库（如 Windows `uiautomation` 兜底） |
| **AI 浏览器自动化** | `@playwright/mcp`（微软）、Stagehand（MIT）、Browser-Use（MIT） | Apache-2.0 / MIT 商业友好（Skyvern 为 AGPL-3.0 具传染性，不选用） | 契合大模型语义适应；支持无障碍树与网络捕获；**本仓已内置 `@playwright/mcp` + CDP 桥接** | 仅覆盖 Web/Electron 页面（已覆盖现代企业高频系统 85%~90%） | **核心主力底座**（自研“双通道执行 + 双层混合技能引擎”） |
| **桌面 GUI Agent** | UI-TARS（Apache-2.0）、OmniParser（MIT） | 开源免费（消耗视觉模型算力） | 能操作无 DOM 的本地 C/S 客户端与远程桌面 | 速度慢、占鼠键、误点率高于 DOM/API | **后置可选增强**（覆盖最后 10% 非 Web 客户端） |

**核心战略决策**：**不引入商业 RPA 作为底座**，依托 WorkPal 既有的 Electron `WebContentsView` + CDP + `@playwright/mcp` + `AgentRuntime` + Python 沙箱，打造**完全自主可控、零商业授权费、私有化/信创友好的 AI-Native 混合自动化引擎**。

### 1.4 顶层目标、非目标与核心不变量

- **目标（Goals）**：
  1. 打通工作台侧边 AI 助手的真实多步浏览器操控与最小权限跨标签协作；
  2. 建立**UI 交互 + CDP Network 只读取数 + Python 确定性计算/Excel 落表**三合一引擎，确保统计 100% 精准、写入 100% 安全可控；
  3. 升级技能体系为**安全解耦的双层混合技能（宿主受控 10 原子原语 + 纯数据变换脚本 + AI 失败自愈）**，100% 兼容 WorkPal Skill 资产与准入体系，支持对话跑通一键生成（Chat-to-Skill）与跨页录制；
  4. 提供零遮挡、透明可控、人一介入即让路的驾驶舱级交互体验。
- **非目标（Non-Goals）**：
  1. **不自造图灵完备的可视化拖拽 RPA 编程语言 / 复杂流程 DSL**（不重造影刀或 n8n）；
  2. **一期/二期不覆盖 Windows 原生 C/S 桌面软件**与硬件 UKey 网银；
  3. **不做绕过系统安全机制的反爬破解**（验证码/登录过期必须优雅暂停交由人工接管）；
  4. **不另起第二套聊天引擎或第二套审批队列**，恪守单执行内核原则。
- **核心架构不变量（Invariants，维度冲突裁决优先级：`正确性与安全 > 可靠性 > 性能与容量 > 效率与体验便利`）**：
  1. **宿主隔离铁律**：自动化引擎永远不得访问或操控 WorkPal 自身的受信任 Electron UI 窗口，仅可访问显式白名单授权的业务 `tabId`；
  2. **凭据零出站铁律**：Cookie、Authorization Header、SSO Token 与密码框内容绝不进入 LLM Prompt、对话历史、技能文件或审计日志；
  3. **读写通道分治铁律**：网络层（CDP/API）通道严格限定**只读取数且基于已观测只读模板重放**；业务系统写操作必须经由 UI 层触发前端校验，高危提交强制人工确认；
  4. **浏览器特权与数据脚本分离铁律**：用户技能中的自定义 Python 数据脚本**永远不持有** CDP 端口、Resolver Token 或浏览器控制权，浏览器交互统一由受信任宿主进程按声明式原子原语代执行；
  5. **单一 CDP 所有者铁律**：同一 `WebContentsView` 任何时刻仅允许单一 CDP 控制器（`target_mcp_wrapper.cjs`）连接，严禁主进程 `webContents.debugger` 与外部 Playwright CDP 并发抢占。

---

## 二、核心架构思想：安全解耦的双层混合技能与单内核融合

### 2.1 第一性原理决策：为什么采用「宿主受控原语 + 纯数据 Python 脚本」双层技能包？

在自动化技能的持久化形式上，存在两个典型误区：
- **误区 1（过度设计）**：自创图灵完备的 `workflow.json` 编程语言（带条件表达式、嵌套循环、变量运算、Excel 样式映射），等价于重造一个难调试的简陋版影刀；
- **误区 2（安全失控）**：让每个技能直接打包任意 `run.py` 并直接授予其浏览器 CDP 控制权，仅靠 Python 静态 AST 黑名单防恶意代码（Python 动态反射可轻易绕过 AST 黑名单，企业技能广场共享时存在严重本机 RCE 与横向越权风险）。

**本方案采用“控制面声明化 + 计算面代码化”的最优解耦结构**（100% 兼容 WorkPal Skill 目录规范）：

```text
<agent_skills_dir>/wb-<skill_slug>/
├── SKILL.md                # 【意图与契约层】业务目标、参数说明、安全边界、供 AI 自愈与人阅读
├── workflow/
│   └── steps.json          # 【浏览器交互层·非图灵完备】仅支持 10 个受控原子原语 + 简单行级批处理，由受信任宿主解释执行
├── scripts/
│   └── transform.py        # 【纯数据加工层·无浏览器特权】纯输入(raw_data/附件) -> 纯输出(Excel/fill_payload.json)，零网络/零CDP权限
└── meta/
    ├── locators.json       # 【定位与接口指纹】每步四级鲁棒定位器（role+name > testid > text > css）与只读 API 模板签名
    └── manifest.json       # 【元信息与合规校验】版本、参数 Schema、允许业务域名、认证跳转白名单、SHA-256 哈希
```

**受信任宿主支持的 10 个原子原语（绝不膨胀为通用编程语言）**：
`switch_tab` / `navigate` / `click` / `fill` / `select` / `wait_for` / `capture_api` / `fetch_paginated` / `extract_table` / `human_checkpoint`，外加两个编排节点：`run_transform`（调用隔离的 `transform.py` 处理落盘数据）与 `foreach_row`（按 `fill_payload.json` 记录行循环填表，强制绑定业务幂等键由宿主记录断点）。

**该设计的 4 个核心优势**：
1. **零过度设计**：浏览器端仅维护 10 个稳定原语，所有复杂业务规则、条件分档、多表关联、Excel 样式写入全部交给 `transform.py`（Python + `pandas/openpyxl`）天然承接；
2. **本质安全（Capability Separation）**：`transform.py` 拿不到任何 CDP 端口、Resolver Token 或浏览器 Cookie，仅能读写当前 `run_id` 的隔离数据目录；且企业共享技能必须经 `genesis_skills/admission.py` 准入与完整性验证（未签名/未审查的第三方 `transform.py` 默认禁止直接执行，降级为纯 `SKILL.md` 经 `AgentRuntime` 逐工具审批运行）；
3. **快车道 + AI 自愈无缝结合**：常规执行由宿主 `runner.py` 经受控 MCP stdio 驱动 `steps.json` + `transform.py`（**0 LLM Token、毫秒级、100% 确定性**）；单步定位失效时宿主自动捕获异常并唤醒 AI 自愈层重定位完成该步；
4. **一等公民复用**：原生融入 WorkPal `SkillUseRail`、`genesis_skills` 治理与 `runtime/cron` 定时调度。

### 2.2 总体分层架构与进程通信拓扑（零新增监听端口）

```mermaid
flowchart TB
    subgraph FE["前端隔离层 src/genesis/workbench/"]
        F1["WorkbenchEmbeddedView\n(WebContentsView视口 + 独立布局行AI控制条/录制条，零原生遮挡)"]
        F2["WorkbenchAiDrawer\n(三档权限 / Plan卡 / 执行时间轴 / 统一审批卡 / 交付卡 / 一键转技能)"]
        F3["SkillRunnerModal\n(参数表单 / 断点续跑 / 自愈Patch确认)"]
    end

    subgraph Runtime["统一执行大脑（复用 WorkPal 主内核）"]
        R1["AgentRuntime + RootPermissionQueue + SkillUseRail\n(M1/M2/M3 探索态多步ReAct / 统一审批中断 / Python沙箱)"]
        R2["genesis_automation（新增隔离后端包）\n(Skill编译器 / 宿主runner.py / 自愈协调器 / RunState幂等账本)"]
        R3["transform.py 纯数据子进程\n(仅读写 runs/<run_id>/data，无浏览器Token；企业高敏走 jiuwenbox)"]
    end

    subgraph Electron["Electron 桌面控制面（Single CDP Owner）"]
        E1["workbench_views.cjs\n(多标签生命周期 / 读写互斥Lease / hasLiveLease免休眠 / before-input-event急停 / 跨页录制)"]
        E2["target_mcp_wrapper.cjs（标准 stdio MCP 子进程）\n(Scoped Multi-Target白名单 / 同源只读Network环缓存 / DOM二次高危校验)"]
    end

    subgraph Data["持久化与生态（落 profile/ 与本机运行态）"]
        D1["profile/agent/skills/wb-*/ (SKILL.md + steps.json + transform.py)"]
        D2["profile/workbench/runs/<run_id>/ (state.json断点 + 落盘JSON + Excel + 审计)"]
        D3["genesis_library / genesis_skills (S-3准入) / runtime/cron"]
    end

    F2 <-->|统一 AgentSession 流 + RootPermission审批| R1
    F3 <-->|REST /api/genesis/automation/*| R2
    F1 <-->|IPC window.jiuwenDesktop.workbench| E1
    R1 <-->|MCP stdio（现有 electron_sideview 通道）| E2
    R2 <-->|标准 MCP stdio Client（复用同一 wrapper 契约）| E2
    R2 -->|无特权子进程| R3
    E2 <-->|单一 CDP 连接 + browserTargetResolver 租约| E1
    R1 --> D2
    R2 --> D1
    R2 --> D2
    D1 -.->|准入/共享/定时触发| D3
```

> **通信拓扑说明（关键约束）**：`target_mcp_wrapper.cjs` 始终保持为 **stdio MCP 子进程**，**不暴露任何额外 HTTP/RPC 端口**。探索态由 `AgentRuntime` 通过既有 `electron_sideview.py` 通道启动它；确定性技能回放态由 `genesis_automation/runner.py` 作为标准 MCP stdio Client 以完全相同的 `ELECTRON_RUN_AS_NODE=1` 与 `PLAYWRIGHT_MCP_TARGET_RESOLVER` 契约拉起同一 `target_mcp_wrapper.cjs`，复用 100% 一致的隔离与安全闸门。

### 2.3 智能体配置与技能装配模型（统一内核 + 独立 Agent Profile）

在自动化能力之上，必须严格区分 **执行内核（Runtime Engine）** 与 **智能体配置（Agent Profile）**：
- **执行内核 100% 复用**：所有场景共用唯一的 WorkPal `AgentRuntime`（ReAct、工具审批、MCP、Python、审计），杜绝维护两套引擎；
- **智能体配置按需独立隔离**：绝不把所有业务自动化能力粗暴塞进高权限、工具繁杂的“任务空间主 Agent”中，而是通过独立的声明式 **Agent Profile** 按岗位与安全边界精准装配：

```mermaid
flowchart TB
    RT["1. 统一执行内核：WorkPal AgentRuntime（唯一，零分裂）"]

    subgraph Profiles["2. 独立可配置的 Agent Profile（按配置装配工具、技能与最小权限）"]
        P1["任务空间主 Agent\n(工作/代码/设计全能基座)\n• 全量通用工具\n• 按需调用任意 wb-* 技能完成综合大任务"]
        P2["内置「工作台默认协同 Agent」\n(profiles/default_workbench_agent.yaml)\n• 替代现硬编码，专注无侵入协作\n• 白名单: Browser+API+Excel，默认禁Shell\n• 自动加载当前应用匹配的 wb-* 技能"]
        P3["用户/企业自定义专用 Agent\n(复用「能力中心·专家」或「数字员工」Profile)\n• 专属业务口径 Prompt + 制度知识库\n• 精绑 1~N 个 wb-* 技能与目标系统\n• 锁定最小工具集、允许域名与默认安全模式"]
    end

    subgraph Skills["3. 标准化技能池 profile/agent/skills/wb-*（多对多全局复用）"]
        S1["wb-studio-agent-stats\n(智能体精准统计写台账)"]
        S2["wb-oa-procurement-fill\n(合同提取自动填报OA)"]
        S3["wb-cross-system-sync\n(系统A取数→系统B录单)"]
    end

    RT --> P1 & P2 & P3
    P1 -.->|综合任务按需调用| S1 & S2 & S3
    P2 -.->|按当前应用动态加载| S1 & S2
    P3 -->|显式精绑定| S1 & S3
```

**关键装配约束（解决当前硬编码与空挂缺陷）**：
1. **默认助手配置文件化**：将 `genesis_workbench/agents.py` 中硬编码的 `default_workbench_agent()` 迁出为内置声明式 Profile（`jiuwenswarm/genesis_workbench/profiles/default_workbench_agent.yaml`），支持按组织/个人安全覆盖；
2. **真实全量装配**：工作台切换至任意专家、专家团或数字员工时，会话装配层必须真实挂载该 Profile 中声明的 `skills`、`knowledge_bases`、`mcps`、`tool_allowlist`（如默认禁任意 Shell）、`allowed_origins` 及默认执行模式，彻底消除“只拼 Prompt、技能未生效”的断层；
3. **资产一份沉淀、两端互通**：原子 `wb-*` 技能存放在统一技能池中，**高频专职业务**通过独立专用 Agent 实现高准确率与最小权限隔离，**跨界综合大任务**仍可由任务空间主 Agent 直接调用同一批技能或 `@专用Agent` 协同完成。

---

## 三、通用自动化引擎核心机制设计

### 3.1 单一 CDP 所有者、最小权限多标签白名单与自动唤醒

1. **单一 CDP 所有者（Single CDP Owner）**：
   - 所有浏览器自动化控制与网络响应捕获，统一由 `target_mcp_wrapper.cjs` 通过 Playwright 单条 CDP 连接完成；主进程 `workbench_views.cjs` 不对同一 `WebContentsView` 调用 `webContents.debugger.attach`，彻底避免双 CDP 抢占与断连；
   - 录制态与执行态按 `tabId` 严格互斥（同一标签录制中禁止申请 AI 执行租约，反之亦然）。
2. **最小权限多标签白名单（Scoped Multi-Target Allowlist）**：
   - 会话或技能启动时，宿主基于用户当前标签 + 显式 `@引用` 标签（或技能 `manifest.json` 声明的目标应用）向 `browserTargetResolver` 申请白名单租约：
     ```json
     {
       "lease_id": "lease_9f2a...",
       "owner_pid": 18420,
       "mode": "exclusive",
       "targets": [
         {
           "tab_id": "app-studio",
           "target_id": "E1A2...",
           "policy": "read_only",
           "allowed_origins": ["http://127.0.0.1:8100"],
           "auth_redirect_origins": ["https://auth.corp.local"]
         },
         {
           "tab_id": "app-oa",
           "target_id": "B7C4...",
           "policy": "guided_auto",
           "allowed_origins": ["https://oa.corp.local"],
           "auth_redirect_origins": ["https://auth.corp.local"]
         }
       ]
     }
     ```
   - `guardedContext` 仅映射白名单内 `pageProxy`，WorkPal 宿主 UI 及未授权标签物理不可见；
   - **域名边界精细化**：允许导航阶段 302 经由 `auth_redirect_origins`（平台登记 IdP）完成 SSO 跳转，但**所有 DOM 写入与 API 重放严格锁定在 `allowed_origins` 内**；若页面意外跳至白名单外域名，自动挂起交由人工确认。
3. **后台标签受控自动唤醒（修复 `acquireMcpTarget` 空返回缺口）**：
   - 扩展 `browserTargetResolver` 的 `workbench:<app_id>` 协议，支持参数 `auto_open=1`；
   - 当定时任务或一键运行技能的目标应用尚未打开时，Electron 主进程校验 `app_id` 存在于已登记的企业/个人工作台目录后（绝不接受未登记任意 URL），后台静默创建 `WebContentsView` 并加载目录登记 URL，再签发 `TargetID` 租约。

### 3.2 双通道执行与只读 Network 嗅探管道

#### 通道自动路由铁律
- **读/统计/全量明细（Read & Aggregate）**：优先走 **CDP Network 只读嗅探通道** 拿到后端原始 JSON 落盘 → 交给 **Python（`pandas / openpyxl`）** 精确核算与写 Excel；若遇纯服务端 HTML 渲染或二进制协议无 JSON 接口，自动降级为 **UI 表格解析 / 翻页抽取**，并在结果卡中诚实标注数据来源；
- **改/填/审批（Write & Submit）**：**强制走 UI 通道**（Playwright 模拟输入与事件触发），确保不绕过前端表单校验与级联逻辑，且绝不通过接口通道发起写操作。

#### Network 嗅探实现与安全硬契约
在 `target_mcp_wrapper.cjs` 中对白名单 `realPage` 监听 `page.on('response', ...)`：
1. **过滤、脱敏与容量边界**：
   - 仅捕获 `200~299` 且响应为 JSON 的 XHR/Fetch；跳过静态资源与埋点；
   - 每个 `tab_id` 维护固定上限 Ring Buffer（**最多 30 条、单条上限 2MB、单连接总缓存上限 16MB**，超限 LRU 淘汰）；
   - 自动剥离 `Cookie / Authorization / Set-Cookie / X-CSRF-Token` 等敏感头；JSON 响应体中键名匹配凭据正则的字段统一替换为 `[REDACTED]`。
2. **受控暴露的 3 个只读数据工具**：
   - `workbench_list_apis(tab_id, keyword?)`：返回近期业务 JSON 接口摘要（`req_id`、`method`、`url_path`、自动推断的 `total_count` 与 `items_path`、字段名列表），体积极小；
   - `workbench_export_api_data(tab_id, req_id, filename?)`：将完整 JSON 落盘至 `profile/workbench/runs/<run_id>/data/<filename>.json`，仅向 LLM 返回文件路径、总条数与前 3 条脱敏样本（防 Context 爆炸）；
   - `workbench_fetch_paginated(tab_id, template_req_id, page_param_path, max_pages=50, delay_ms=200)`：
     - **防越权写请求硬门禁**：调用方**只能**引用本会话刚真实捕获的 `template_req_id`，**禁止**指定任意 URL/Method/Body，仅允许替换白名单分页字段（如 `page / pageNum / pageNo / offset / cursor`）的递增整数或游标值；
     - **POST 查询二次门禁**：若原模板为 `POST` 查询接口（如 GraphQL/RPC 列表查询），非已确认技能白名单场景下，首次触发分页重放需经用户审批确认（展示目标接口路径与分页参数）；
     - **同源、频控与熔断**：在页面同源上下文内复用会话 Cookie 执行（凭据不离开浏览器），硬上限 `max_pages <= 50` 且总条数 `<= 10,000`，页间隔 `>= 200ms`，遇 `401/403/429` 立即熔断并返回结构化错误码触发人工接管或降级。

### 3.3 双层混合技能引擎：编译、跨页录制与自愈闭环

1. **两条技能生产路径（统一输出同一套 Skill 目录）**：
   - **路径 A：Chat-to-Skill（对话成功轨迹一键编译，核心主力）**
     - 探索任务执行期间，后端自动记录 `Normalized Execution Trace`（动作原语、成功命中的四级定位器、捕获的只读 API 模板、执行通过的 Python 统计/Excel 变换逻辑、触发过的高危确认点）；
     - 任务成功后，用户点击交付卡底部 **`[✨ 将本次流程存为可复用技能]`**，`genesis_automation/compiler.py` 一次编译出 `SKILL.md` + `workflow/steps.json` + `scripts/transform.py`（如有数据处理）+ `meta/locators.json` + `meta/manifest.json`，自动抽离可变参数（日期/关键字/文件路径）并在试跑确认后落盘。
   - **路径 B：升级版跨页示范录制（Teach by Showing v2）**
     - 录制状态由主进程 `workbench_views.cjs` 托管，在 `did-navigate` / 新 Frame 加载 / 跨标签切换后自动续接轻量事件采集器，彻底解决现存切页断录问题；
     - 录制期间以 `ownerType='recorder'` 独占租约复用 `target_mcp_wrapper.cjs` 的只读观测模式（仅挂载 `page.on('response')`），**保持单一 CDP 所有者铁律与同一套脱敏代码复用**，同步采集四级定位器（`role+name` > `data-testid/id` > `label/placeholder/text` > `css`）与操作前后 2 秒内的只读 JSON API 指纹；
     - 用户可通过独立录制状态条点击 `[📊 标记取数]` 或 `[🏷️ 设为变量]`，停止后走同一 `compiler.py` 生成标准技能包。
2. **技能回放与 AI 失败自愈状态机**：
   - **正常路径（确定性快车道）**：宿主 `runner.py` 按 `steps.json` 通过 MCP stdio 依次驱动操作原语，数据加工调用无浏览器特权子进程运行 `transform.py`——**0 LLM Token 消耗、毫秒级、结果确定**；
   - **异常路径（受限 AI 自愈）**：当某步 4 级定位器全部超时未命中或接口字段微调时，宿主暂停该步并唤醒自愈 Agent（只传入当前页无障碍树 + `SKILL.md` 该步意图），单次运行**硬上限最多 3 次单步自愈**；自愈严格继承原步骤的 `policy` 与 `allowed_origins`，绝不越权；
   - **Patch 审查与回滚**：若本次运行触发过自愈，执行完成后弹出差异确认条询问是否更新 `locators.json`，**禁止静默覆盖技能文件**，更新时自动保留上一版本快照支持一键回滚。

```mermaid
stateDiagram-v2
    [*] --> Preflight: 手动触发 / 定时调度
    Preflight --> WaitingHuman: 登录态过期或目标页异常
    Preflight --> FastPath: 域名/准入/登录态校验通过
    FastPath --> StepExecute: 宿主按 steps.json 执行原语 (0 Token)
    StepExecute --> FastPath: 成功并写入 RunState Checkpoint
    StepExecute --> HumanCheckpoint: 命中高危提交 / 显式确认点
    HumanCheckpoint --> FastPath: 人工确认或手动完成后继续
    HumanCheckpoint --> Aborted: 人工中止
    StepExecute --> SelfHealing: 定位失效 (限 ≤3 次/次运行)
    SelfHealing --> FastPath: AI 重定位成功并暂存候选 Patch
    SelfHealing --> WaitingHuman: 超预算 / 验证码 / 页面剧变
    WaitingHuman --> FastPath: 人工接管处理完毕点击继续
    WaitingHuman --> Aborted: 超时或取消
    FastPath --> Completed: 交付产物 (若触发自愈则提示审查 Patch)
    Completed --> [*]
    Aborted --> [*]
```

---

## 四、安全、并发、可靠性与性能保障

### 4.1 纵深安全防御与统一审批对齐
1. **防 Prompt Injection**：网页内容、API JSON 与 OCR 文本全程作为不可信数据，工具策略闸门由 `target_mcp_wrapper.cjs` 与宿主进程硬校验，不依赖大模型提示词自觉。
2. **高危动作 DOM 二次校验 + 统一审批链路（杜绝双轨审批冲突）**：
   - `target_mcp_wrapper.cjs` 在执行点击前，不仅检查参数文本，还通过 Playwright 实时读取目标元素真实 `innerText`、`aria-label`、`type="submit"` 及表单提交语义，补齐图标按钮与模糊文案（如“确定保存并生效”）的识别盲区；
   - **探索交互态（M1/M2/M3）**：命中高危动作后，**直接复用 WorkPal 现有 `PermissionRailGroup` / `RootPermissionQueue`（`permission_dispatch.py`）标准审批中断协议**，由主内核队列统一推送审批卡并承接 `InteractiveInput` 恢复，绝不另建平行审批机制；
   - **确定性技能回放态（M4 `runner.py`）**：因处于独立运行态，由 `RunState` 状态机挂起至 `waiting_human`，经 `/api/genesis/automation/runs/{run_id}/resume` 明确人工放行（支持 `[我已手动点击，继续]` / `[仅本次授权点击]` / `[中止]`）。
3. **企业技能准入与数据脚本分级隔离（诚实边界）**：
   - `scripts/transform.py` 运行在独立子进程中，**不注入任何浏览器 CDP 端点、Resolver Token 或业务系统 Cookie**，仅接收本次 `run_id` 沙箱数据路径与显式授权的输出路径；
   - **个人本机默认边界**：在未启用容器沙箱的个人 PC 上，遵循与 WorkPal 本地 Python 工具一致的透明确认原则——生成或修改 `transform.py` 时向用户展示数据处理摘要与涉及路径，经确认后启用；
   - **企业共享与高敏边界**：经企业广场分发的自动化技能强制走 `genesis_skills/admission.py` 现有 S-3 Fail-Closed 准入与 `provenance.py` SHA-256 校验（企业高敏环境挂载至本仓既有的 `jiuwenbox` 沙箱实现真正的 OS 级网络与文件隔离）；未经签名的外部技能默认禁用 `transform.py` 直跑，仅允许降级为纯 `SKILL.md` 经 `AgentRuntime` 逐工具审批运行。
4. **登出与切组织强清理**：退出启元账号或切换组织时，立即中止所有活跃自动化 Lease，清理 `persist:genesis-workbench` 分区及未落库临时数据。

### 4.2 并发控制与“人一碰即让路”的人机协作机制
1. **读写互斥租约 + 僵尸租约清理（修复现有并发与 LRU 缺陷）**：
   - 将 `workbench_views.cjs` 的 `entry.leases` 升级为**读写互斥模型**（独占写租约 `exclusive` 与共享只读租约 `shared_read`）；
   - 复用 `browser_panels.cjs` 的 `hasLiveLease(entry, processAlive)` 机制：自动回收异常崩溃子进程的僵尸租约，并**保证持有活跃租约的标签页绝对豁免 `MAX_LIVE_VIEWS = 5` 的 LRU 休眠**；
   - 跨系统多标签任务申请租约时，按 `tabId` 字典序一次性原子加锁（All-or-Nothing），任一标签被占用则立即失败回退并明确提示冲突，杜绝死锁；
   - 定时任务不抢占用户当前可见活跃标签，若目标系统已被用户打开占用则按配置排队或在独立后台视图执行。
2. **“人一碰即让路”与主进程 `Esc` 急停（根治遮罩冲突与焦点丢失）**：
   - **严禁**向网页注入全屏指针拦截遮罩（否则会拦截 Playwright 自身发出的 CDP 鼠标点击事件）；
   - 改为在 Electron 主进程为执行中的 `WebContentsView` 监听 **`contents.on('before-input-event')`**：
     - 当用户按下 `Esc` 键（无论焦点在主窗口还是内嵌网页内，主进程 100% 捕获），或用户主动在左侧业务页发生真实人工鼠标点击/键盘输入时，主进程 **100ms 内**自动下发暂停信号将任务切换至 `paused_by_user` 并交还页面控制权（顶部状态条提示“你已接管页面，操作完点 [▶ 继续执行]”）。

### 4.3 可靠性、幂等性与诚实降级边界
1. **RunState 断点账本与未知副作用保护**：
   - 每次技能运行在 `profile/workbench/runs/<run_id>/state.json` 持久化原子落盘进度（`status`、`current_step`、`completed_keys`、`artifacts`）；
   - `foreach_row` 批量写入强制绑定业务幂等键（如单据号/行号），中断恢复后自动跳过已完成记录；
   - **超时 ≠ 未发生**：写入/提交类动作遇超时时状态标为 `UNKNOWN_OUTCOME`，**严禁盲目自动重试**，必须先执行回查或交人工确认。
2. **定时任务运行前提与登录失效人机续跑（HITL Resume）**：
   - **诚实运行前提**：依赖桌面端持久化登录态的 Web 自动化定时任务，需 WorkPal 桌面客户端常驻运行（托盘保活）；若触发时刻桌面客户端离线，记录 `SKIPPED_CLIENT_OFFLINE` 并在下次启动时提示用户一键补跑；
   - **登录态探活**：启动前先执行轻量 Session Liveness Check，若检测到跳转登录页或出现二维码/验证码，立即挂起为 `waiting_auth`，经桌面通知及飞书/钉钉渠道（复用 `runtime/cron` 通知路由）提醒员工扫码续期后一键续跑。
3. **跨形态降级矩阵**：
   - **Electron 桌面端**：完整支持四类业务模式；
   - **纯 Web 浏览器部署**：禁止 `iframe` 硬嵌第三方系统，仅支持基于上传/资料库文件的 Python/Excel 加工技能与已授权后端 MCP/API 技能，网页交互类技能明确引导至桌面端执行。

### 4.4 性能与资源容量边界
- **内存与缓存上限**：`target_mcp_wrapper` 单连接 Network 缓存 ≤ 16MB；`MAX_LIVE_VIEWS = 5`（活跃租约标签豁免，释放后立即恢复淘汰）；
- **Token 预算控制**：大 JSON 一律落盘由 Python 读取，单次工具返回截断 ≤ 8KB；编译后确定性技能常规执行 **0 LLM Token**；
- **执行护栏**：探索态默认最大 20 步、单步超时 15s、总任务超时 10min；自愈单次运行 ≤ 3 次。

---

## 五、最佳产品设计、用户体验与视觉设计方案

### 5.1 布局架构铁律：彻底根治 Electron 原生视口遮挡
针对 Electron `WebContentsView` 永远压在 React DOM 上方的 OS 特性，确立**零遮挡视觉铁律**：
- **左侧所有 AI 控制条与录制控制条，均作为独立弹性布局行置于 `WebContentsView` 上方/下方**（与现有 `gwb-download-bar` 一致，由 `ResizeObserver` 实时同步 `setBounds`），绝不做叠加在网页矩形上的浮层胶囊（彻底避免被原生网页遮挡或受目标站 CSP 影响）；
- 弹窗/下拉菜单打开时继续复用既有的 `pushOverlay / popOverlay` 静帧替换机制。

### 5.2 视觉信息架构与界面重构蓝图

```text
+--------------------------------------------------+------------------------------------------+
|  [工作台总览]  [● 启元AI Studio ×] [视频办 ×]    |  ✨ AI 协同 🟢     [● 录制] [◫] [⋯] [×]  | <- 44px单行零折行
+--------------------------------------------------+------------------------------------------+
|  [←][→][↻]  🔒 http://127.0.0.1:8100/... [SSO]   |  🤖 通用 AI 助手 ⌄  [📌 已绑定]          |
+--------------------------------------------------+  [👁 仅查看] [⚡ 协同操作] [🤖 技能]     | <- 三档清晰权限
|  ✨ AI 执行中 (2/4): 抓取智能体接口  [⏸暂停][Esc] |  🛡️ 安全护栏已开启（脱敏·高危强拦）   ⌄  | <- 折叠释出80px
+--------------------------------------------------+------------------------------------------+
|                                                  |  ┌─ 执行轨迹 (已完成 · 3.2s) ──────────┐ |
|  [左侧业务系统 WebContentsView 真实视口]         |  │ ✓ 1. 点击导航「智能体」        [UI]  │ |
|                                                  |  │ ✓ 2. 捕获列表接口 (128条)     [API⚡] │ |
|  • 作业期网页内侧呈 2px 启元蓝柔和内描边         |  │ ✓ 3. 分类统计并生成台账      [Python] │ |
|  • 点击前目标控件闪现 300ms 蓝框靶向微动效       |  └──────────────────────────────────────┘ |
|  • 预填字段保留淡蓝底色 + 来源提示               |  ┌─ 📊 可信交付卡 ─────────────────────┐ |
|  • 高危提交按钮套琥珀色虚线保护框                |  │ 智能体总数：128   ⚡接口精准获取     │ |
|                                                  |  │ • 对话类: 74  • 工作流: 38  • 其他: 16 │ |
|  (录制态时底部弹出独立 38px 录制状态行:)         |  │ [📄 打开 Excel] [📁 存资料库]        │ |
|  [🔴 录制中 · 已记4步 | 📊标记取数 | 🏷️设变量 | ⏹完成] |  │ [✨ 将本次 3 步沉淀为可复用技能]     │ |
|                                                  |  └──────────────────────────────────────┘ |
+--------------------------------------------------+------------------------------------------+
                                                   |  [@跨标签] [📎文件] [📚资料库] [#技能]   |
                                                   |  [ 输入指令，或 # 选择已沉淀自动化技能… ] |
                                                   +------------------------------------------+
```

### 5.3 关键体验细节与全状态覆盖
1. **顶栏瘦身与消除预期落差**：
   - 抽屉顶栏固定 44px、`white-space: nowrap` 杜绝文字折行；状态用 8px 绿色呼吸点承载，4 个静态安全徽章折叠为单行护栏条，释放 ~80px 对话高度；
   - 三档权限开关与真实能力 100% 严格对应（`👁 仅查看` / `⚡ 协同操作` / `🤖 技能`）。
2. **结构化卡片流（Plan → Timeline → Checkpoint → Artifact & Skillize）**：
   - **执行时间轴卡**：通道微标签明确区分 `UI`（灰蓝）、`API⚡`（翠绿）、`Python`（靛紫）、`高危拦截`（琥珀），已完成步自动折叠为单行；
   - **高危审批卡**：完整直出目标按钮文本、所在页面域名及将要提交的关键字段摘要（关键信息绝不藏在 Tooltip），焦点默认落于安全取消/审阅态，禁止误按回车直接提交；
   - **可信交付卡**：强制标注数据溯源徽章（`⚡ 接口精准抓取 · N条` vs `👁 页面翻页提取 · M页`），内置紧凑数据预览表（支持长内容局部滚动），底部黄金转化入口一键触发 **Chat-to-Skill**。
3. **加载 / 空态 / 错误 / 权限不足 / 可访问性全覆盖**：
   - **加载态**：明确区分“规划中 / 页面加载中 / 分页拉取中 (3/8 页) / Python 计算中”；
   - **空态**：提供 3 个场景化一键示例（查数导出 Excel / `@跨标签` 填表 / 录制技能）；
   - **错误态**：结构化展示根因（登录过期 / 域名越界 / 接口限流 / 只读拦截）并附带一键恢复按钮（如 `[切至协同操作]`、`[登录并继续]`）；
   - **键盘与焦点**：Electron 主进程全局拦截 `Esc` 100ms 急停暂停；所有抽屉操作支持键盘 Tab 导航与清晰焦点环。

### 5.4 专属自动化 Agent 的创建交互与产品模块归属（0 新增一级导航）

为避免新增第四套 Agent 概念造成认知分裂，严格遵循 **「对话起草 + 表单精调双模融合」** 与 **「复用现有心智自然归位」** 原则：

1. **交互方式：对话起草（0→80 分） + 结构化表单精调（80→100 分）**：
   - 既不支持“纯对话盲盒配置”（业务边界、允许系统、技能列表与安全护栏必须透明可控、可审计），也不做“纯空白表单”（降低普通员工冷启动门槛）；
   - 创建/编辑弹窗顶部统一内置一行 **`✨ 一句话让 AI 帮我生成配置`**（或从刚跑通的自动化任务一键带入上下文），自动预填下方结构化表单，用户审阅微调后确定性落盘。
2. **模块归属决策（严守左侧导航 0 新增一级菜单）**：
   - **主配置阵地（80% 常规业务场景）→ 复用「能力中心 · 专家（`AgentManagementPanel`）」**：
     - 心智最契合“轻量化专职业务系统助手”（如「智能体统计助手」「OA 采购填报专家」），无需强行赋予拟人性格与群聊负担；
     - 在专家新建/编辑表单中仅增量扩展 **1 个轻量区块「工作台与自动化能力」**（4 项纯业务语言配置，不暴露底层 CDP/JSON 术语）：
       1. **自动化技能**：多选已沉淀的 `wb-*` 技能并预览参数摘要；
       2. **关联业务系统**：多选工作台已登记应用 → 后端自动推导 `allowed_origins` 域名白名单，无需手写 URL 规则；
       3. **默认安全护栏**：`仅查看（物理禁写）` / `协同操作（默认·高危强拦）` / `可信技能回放`（自动收口工具白名单，如默认禁用任意 Shell）；
       4. **默认模板与归档去向**（可选）：绑定资料库中的 Excel 台账模板与输出目录。
   - **重度长期值守场景（20% 跨天岗位场景）→ 「数字员工（`JiuwenMate`）」天然共享同一套 `wb-*` 技能**：
     - 当需求不仅是单点助手，而是需要长期记忆、定时巡检、群聊汇报与异常 `@人` 接管的“常驻数字同事”时，直接在数字员工中装配同一批 `wb-*` 技能与定时任务即可；工作台抽屉下拉框已统一聚合专家与数字员工，两端资产完全打通。
   - **工作台就地极速入口（最短路径闭环）**：
     - 在工作台交付卡沉淀技能后提供 **`[✨ 打包为本系统专属助手]`**，并在抽屉智能体下拉列表底部提供 **`[+ 新建本系统专属助手]`**；点击后**就地弹出复用的精简专家配置窗**（自动预填当前系统与刚沉淀技能），保存即自动设为当前应用默认绑定助手，并同步沉淀至「能力中心 · 专家」供团队复用与共享。

---

## 六、分期实施路线图、技术前提与验收标准

### 6.1 分期演进计划与上游改动面控制

| 阶段 | 建议周期 | 核心范围与改动落点 | 可观测验收标准（覆盖正常与关键失败路径） |
|---|---|---|---|
| **Phase 1：真手脚打通 + 安全并发底座 + 驾驶舱 UI** | 2 周 | 1. 升级 `workbench_views.cjs`：接入 `hasLiveLease` 防误休眠、读写互斥 Lease、多标签原子锁、`before-input-event` 急停与人碰让路、`auto_open` 后台唤醒；<br>2. 升级 `target_mcp_wrapper.cjs`：Scoped Multi-Target 白名单、DOM 二次高危校验；<br>3. 将 `WorkbenchAiDrawer` 接入统一 `AgentRuntime` + `RootPermissionQueue` 审批链路，**将默认通用助手升级为 `default_workbench_agent.yaml` 并真实装配所选专家/数字员工的 `skills / knowledge_bases / mcps / tool_allowlist`**；<br>4. 落地零遮挡独立布局控制条、顶栏瘦身、三档模式、时间轴与审批卡。 | - “打开智能体并统计数量”多步自动完成；<br>- “@系统A 读取并预填系统B”跑通且宿主 UI 隔离测试 100% 不可见；<br>- 切换专家/数字员工后其绑定的技能、知识库与最小工具集真实生效（默认禁任意 Shell）；<br>- 高危按钮（含图标/中文变体）100% 走统一审批卡挂起；<br>- 任意时刻按 `Esc` 或点击左侧网页，100ms 内暂停移交控制权；<br>- 挂起 6+ 标签时活跃执行标签不被 LRU 误回收。 |
| **Phase 2：CDP Network 精准取数 + Excel 规则落表** | 2 ~ 3 周 | 1. 在 `target_mcp_wrapper.cjs` 落地同源只读 Network Ring Buffer（16MB/30条上限 + 凭据脱敏）及 `list_apis / export_api_data / fetch_paginated`（含模板锁定与 POST 确认门禁）；<br>2. 串联 Python 数据处理与 `jiuwenswarm/office/excel` 模板写入；<br>3. 落地带数据溯源徽章与迷你预览表的可信交付卡。 | - 100+ 条跨页数据经 API ≤5s 全量落表，与后端总数误差为 0；<br>- 纯 SSR 页面自动降级 UI 抽取并标注来源；<br>- 构造恶意 Prompt 诱导 `fetch_paginated` 改写 URL/POST 删库参数，100% 被门禁拦截；<br>- 抽检 LLM 上下文与审计日志，Cookie/Token/密码 0 泄露。 |
| **Phase 3：双层混合技能引擎 + 专属 Agent 装配 + 定时编排** | 3 ~ 4 周 | 1. 新建 `jiuwenswarm/genesis_automation/`（`compiler.py`、`runner.py` 10原语解释器 + MCP stdio Client、无特权 `transform.py` 执行器、RunState 幂等账本、自愈协调器）；<br>2. 落地 Chat-to-Skill 一键编译与跨页/跨标签示范录制 v2；<br>3. **在「能力中心·专家」扩展「工作台与自动化能力」区块（支持一句话 AI 起草 + 表单精调），落地工作台就地新建专属助手闭环，并打通「数字员工」共享挂载 `wb-*` 技能**；<br>4. 对接 `runtime/cron` 定时调度（含登录态探活、桌面离线补跑提示、人工续跑通知）与 `genesis_skills` S-3 准入共享。 | - 跑通一次对话 1 分钟内一键沉淀为可传参技能，二次运行 0 Token、耗时缩短 ≥5 倍；<br>- 业务人员可在工作台或能力中心 1 分钟内将多个 `wb-*` 技能组装为独立专属专家并默认绑定至业务系统，且不新增一级导航菜单；<br>- 修改测试页按钮 DOM/CSS 后，自动触发自愈完成并弹出 Patch 确认（不静默改写）；<br>- 批量写入第 23/50 条断网恢复后按幂等键续跑，无重复脏数据；<br>- 定时任务遇登录失效挂起并推送续跑通知；未签名企业技能默认禁跑 `transform.py`。 |

### 6.2 关键技术前提与前置验证清单
1. **前置验证 1（Phase 1 第 1~2 天）**：编写最小隔离验证脚本，实测 `target_mcp_wrapper.cjs` 同时挂载 2 个 Electron `WebContentsView` 时的 `page.on('response')` 捕获稳定性、白名单切换及宿主 UI 不可见性；
2. **前置验证 2（Phase 1 第 2~3 天）**：验证 `workbench_views.cjs` 中 `before-input-event` 能否准确区分“用户真实鼠标/键盘输入”与“Playwright CDP 合成输入事件”（如存在同源不可区分风险，则采用显式 `Esc` 键 + 顶部状态栏 `[✋ 接管]` 作为硬保障，避免误触发自暂停）；
3. **前置验证 3（Phase 1 架构对齐）**：核对 `AgentRuntime` 中为工作台会话注入动态多 Target MCP 配置时的 `server_id` 隔离键（沿用 `electron_sideview.py` 哈希策略），确保多标签会话之间绝不串用同一个 MCP 子进程。

### 6.3 可选增强方向（按需评估，不阻塞主闭环）
- **可选增强 A：Windows 本地 C/S 桌面软件自动化兜底** — 当客户明确需操作本地用友/金蝶/微信等桌面客户端时，在 `genesis_automation` 下扩展开源 `uiautomation / pywinauto` 适配层（零商业授权费）；代价是需额外治理 OS 焦点与多分辨率适配。
- **可选增强 B：存量商业 RPA（如影刀）外部 MCP 桥接** — 面向已自购影刀且沉淀大量存量流程的客户，将其触发接口包装为标准 MCP Tool 供 WorkPal 统一编排调用，实现“兼容复用但不被商业产品绑定”。
