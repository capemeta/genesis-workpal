---
title: 设计文档索引
author: sync_documents.py
generated: true
---

<!-- 本文件由 .agents/skills/jw-design/scripts/generate_index.py 自动生成，请勿手改。重新生成：python .agents/skills/jw-design/scripts/generate_index.py -->

# 设计文档索引 (INDEX)

按模块目录分组，组内按生命周期展示；跨模块设计在各相关模块下列出。

## 模块目录

| 模块 |
|---|
| [agent-core/openjiuwen/agent_teams](#module-agent-core-openjiuwen-agent_teams) |
| [agent-core/openjiuwen/core/events](#module-agent-core-openjiuwen-core-events) |
| [agent-gateway/agent_gateway/channel_manager/web](#module-agent-gateway-agent_gateway-channel_manager-web) |
| [agent-gateway/agent_gateway/common](#module-agent-gateway-agent_gateway-common) |
| [agent-gateway/agent_gateway/message_handler](#module-agent-gateway-agent_gateway-message_handler) |
| [agent_teams](#module-agent_teams) |
| [agent_teams/workflow](#module-agent_teams-workflow) |
| [channels/web/frontend](#module-channels-web-frontend) |
| [docs](#module-docs) |
| [gateway](#module-gateway) |
| [genesis-ai/genesis-ai-platform/api/v1](#module-genesis-ai-genesis-ai-platform-api-v1) |
| [genesis-ai/genesis-ai-platform/schemas](#module-genesis-ai-genesis-ai-platform-schemas) |
| [genesis-ai/genesis-ai-platform/services/model_platform](#module-genesis-ai-genesis-ai-platform-services-model_platform) |
| [jiuwenswarm](#module-jiuwenswarm) |
| [jiuwenswarm/agents/harness/common](#module-jiuwenswarm-agents-harness-common) |
| [jiuwenswarm/agents/harness/common/tools](#module-jiuwenswarm-agents-harness-common-tools) |
| [jiuwenswarm/agents/harness/ptc](#module-jiuwenswarm-agents-harness-ptc) |
| [jiuwenswarm/agents/harness/team](#module-jiuwenswarm-agents-harness-team) |
| [jiuwenswarm/agents/swarm](#module-jiuwenswarm-agents-swarm) |
| [jiuwenswarm/channels/desktop/electron](#module-jiuwenswarm-channels-desktop-electron) |
| [jiuwenswarm/channels/web](#module-jiuwenswarm-channels-web) |
| [jiuwenswarm/channels/web/frontend](#module-jiuwenswarm-channels-web-frontend) |
| [jiuwenswarm/channels/web/frontend/src/features/settings](#module-jiuwenswarm-channels-web-frontend-src-features-settings) |
| [jiuwenswarm/channels/web/frontend/src/genesis](#module-jiuwenswarm-channels-web-frontend-src-genesis) |
| [jiuwenswarm/channels/web/frontend/src/genesis/models](#module-jiuwenswarm-channels-web-frontend-src-genesis-models) |
| [jiuwenswarm/channels/web/frontend/src/genesis/workbench](#module-jiuwenswarm-channels-web-frontend-src-genesis-workbench) |
| [jiuwenswarm/common](#module-jiuwenswarm-common) |
| [jiuwenswarm/common/config_panel](#module-jiuwenswarm-common-config_panel) |
| [jiuwenswarm/extensions/app_market](#module-jiuwenswarm-extensions-app_market) |
| [jiuwenswarm/extensions/runtime_management_extension](#module-jiuwenswarm-extensions-runtime_management_extension) |
| [jiuwenswarm/extensions/video_duplex](#module-jiuwenswarm-extensions-video_duplex) |
| [jiuwenswarm/gateway/channel_manager/web](#module-jiuwenswarm-gateway-channel_manager-web) |
| [jiuwenswarm/genesis_automation](#module-jiuwenswarm-genesis_automation) |
| [jiuwenswarm/genesis_defaults](#module-jiuwenswarm-genesis_defaults) |
| [jiuwenswarm/genesis_models](#module-jiuwenswarm-genesis_models) |
| [jiuwenswarm/genesis_workbench](#module-jiuwenswarm-genesis_workbench) |
| [jiuwenswarm/genesis_workbench/assistants](#module-jiuwenswarm-genesis_workbench-assistants) |
| [jiuwenswarm/observability](#module-jiuwenswarm-observability) |
| [jiuwenswarm/resources/agent/workspace/skills](#module-jiuwenswarm-resources-agent-workspace-skills) |
| [jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin](#module-jiuwenswarm-resources-agent-workspace-skills-workswarm-builtin) |
| [jiuwenswarm/runtime](#module-jiuwenswarm-runtime) |
| [jiuwenswarm/server](#module-jiuwenswarm-server) |
| [jiuwenswarm/server/control](#module-jiuwenswarm-server-control) |
| [jiuwenswarm/server/jiuwenmate](#module-jiuwenswarm-server-jiuwenmate) |
| [jiuwenswarm/server/personal_context](#module-jiuwenswarm-server-personal_context) |
| [jiuwenswarm/server/runtime](#module-jiuwenswarm-server-runtime) |
| [jiuwenswarm/server/runtime/agent_adapter](#module-jiuwenswarm-server-runtime-agent_adapter) |
| [jiuwenswarm/server/runtime/gateway_adapter](#module-jiuwenswarm-server-runtime-gateway_adapter) |
| [jiuwenswarm/server/runtime/session](#module-jiuwenswarm-server-runtime-session) |
| [jiuwenswarm/server/runtime/skill](#module-jiuwenswarm-server-runtime-skill) |
| [openjiuwen/agent_teams](#module-openjiuwen-agent_teams) |
| [packages/ptc-v8-native](#module-packages-ptc-v8-native) |
| [scripts](#module-scripts) |
| [server/runtime/agent_adapter](#module-server-runtime-agent_adapter) |
| [server/runtime/mcp](#module-server-runtime-mcp) |
| [server/runtime/session](#module-server-runtime-session) |
| [tests/electron](#module-tests-electron) |
| [tests/unit_tests/genesis_workbench](#module-tests-unit_tests-genesis_workbench) |

<a id="module-agent-core-openjiuwen-agent_teams"></a>

## agent-core/openjiuwen/agent_teams

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261120-1701-swarmchat-auto-reply](proposals/D-20261120-1701-swarmchat-auto-reply/design.md) | SwarmChat 群成员自动判断是否回复设计方案 | draft | weichenhao | messaging | 2026-11-24 |

<a id="module-agent-core-openjiuwen-core-events"></a>

## agent-core/openjiuwen/core/events

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261202-1105-ptc-mode](active/D-20261202-1105-ptc-mode/design.md) | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | in-development | yangzequ | harness | 2026-12-02 |

<a id="module-agent-gateway-agent_gateway-channel_manager-web"></a>

## agent-gateway/agent_gateway/channel_manager/web

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261202-1105-ptc-mode](active/D-20261202-1105-ptc-mode/design.md) | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | in-development | yangzequ | harness | 2026-12-02 |

<a id="module-agent-gateway-agent_gateway-common"></a>

## agent-gateway/agent_gateway/common

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261202-1105-ptc-mode](active/D-20261202-1105-ptc-mode/design.md) | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | in-development | yangzequ | harness | 2026-12-02 |

<a id="module-agent-gateway-agent_gateway-message_handler"></a>

## agent-gateway/agent_gateway/message_handler

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261202-1105-ptc-mode](active/D-20261202-1105-ptc-mode/design.md) | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | in-development | yangzequ | harness | 2026-12-02 |

<a id="module-agent_teams"></a>

## agent_teams

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [SDD-0029](proposals/SDD-0029-team-session-runtime-integration/design.md) | Team 模式接入统一 Session Runtime | draft | @zhanglongmin | core | 2026-10-09 |

<a id="module-agent_teams-workflow"></a>

## agent_teams/workflow

### 开发后 (archive)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [SDD-0009](archive/SDD-0009-jiuwen-tui-swarmflow-human-session-adaptation/design.md) | jiuwen TUI 适配 SwarmFlow 三算子（human / human_session / agent_session） | shipped | @chenchunzhou | core | 2026-07-28 |
| [SDD-0010](archive/SDD-0010-jiuwen-tui-nested-workflow-and-budget-observability/design.md) | jiuwen TUI 嵌套 Workflow 与 Budget 可观测性 | shipped | @chenchunzhou | observability | 2026-08-06 |
| [SDD-0028](archive/SDD-0028-swarmflow-verify-fork-observability/design.md) | swarmflow verify / fork 可观测与前端呈现 | shipped | @xiajing | observability | 2026-09-29 |

<a id="module-channels-web-frontend"></a>

## channels/web/frontend

<a id="module-docs"></a>

## docs

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261104-1141-npc-team-member-sessions](active/D-20261104-1141-npc-team-member-sessions/design.md) | NPC 主从会话与按需搜索工具 | in-development | kdgmpw | harness | 2026-11-04 |

<a id="module-gateway"></a>

## gateway

<a id="module-genesis-ai-genesis-ai-platform-api-v1"></a>

## genesis-ai/genesis-ai-platform/api/v1

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261229-1100-unified-model-selection-and-workpal-defaults](proposals/D-20261229-1100-unified-model-selection-and-workpal-defaults/design.md) | 统一模型体系与多模态直选、启元平台多模态网关协同及 WorkPal 独立安装默认配置设计方案 | draft | caoshouling | core | 2026-12-29 |

<a id="module-genesis-ai-genesis-ai-platform-schemas"></a>

## genesis-ai/genesis-ai-platform/schemas

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261229-1100-unified-model-selection-and-workpal-defaults](proposals/D-20261229-1100-unified-model-selection-and-workpal-defaults/design.md) | 统一模型体系与多模态直选、启元平台多模态网关协同及 WorkPal 独立安装默认配置设计方案 | draft | caoshouling | core | 2026-12-29 |

<a id="module-genesis-ai-genesis-ai-platform-services-model_platform"></a>

## genesis-ai/genesis-ai-platform/services/model_platform

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261229-1100-unified-model-selection-and-workpal-defaults](proposals/D-20261229-1100-unified-model-selection-and-workpal-defaults/design.md) | 统一模型体系与多模态直选、启元平台多模态网关协同及 WorkPal 独立安装默认配置设计方案 | draft | caoshouling | core | 2026-12-29 |

<a id="module-jiuwenswarm"></a>

## jiuwenswarm

### 开发后 (archive)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [SDD-0009](archive/SDD-0009-jiuwen-tui-swarmflow-human-session-adaptation/design.md) | jiuwen TUI 适配 SwarmFlow 三算子（human / human_session / agent_session） | shipped | @chenchunzhou | core | 2026-07-28 |
| [SDD-0010](archive/SDD-0010-jiuwen-tui-nested-workflow-and-budget-observability/design.md) | jiuwen TUI 嵌套 Workflow 与 Budget 可观测性 | shipped | @chenchunzhou | observability | 2026-08-06 |
| [SDD-0028](archive/SDD-0028-swarmflow-verify-fork-observability/design.md) | swarmflow verify / fork 可观测与前端呈现 | shipped | @xiajing | observability | 2026-09-29 |

<a id="module-jiuwenswarm-agents-harness-common"></a>

## jiuwenswarm/agents/harness/common

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261103-1123-builtin-skill-catalog](active/D-20261103-1123-builtin-skill-catalog/design.md) | 内置 Skill 总目录与按需加载设计方案 | in-development | kdgmpw | harness | 2026-11-03 |
| [D-20261104-1141-npc-team-member-sessions](active/D-20261104-1141-npc-team-member-sessions/design.md) | NPC 主从会话与按需搜索工具 | in-development | kdgmpw | harness | 2026-11-04 |
| [D-20261202-1105-ptc-mode](active/D-20261202-1105-ptc-mode/design.md) | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | in-development | yangzequ | harness | 2026-12-02 |

<a id="module-jiuwenswarm-agents-harness-common-tools"></a>

## jiuwenswarm/agents/harness/common/tools

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261229-1100-unified-model-selection-and-workpal-defaults](proposals/D-20261229-1100-unified-model-selection-and-workpal-defaults/design.md) | 统一模型体系与多模态直选、启元平台多模态网关协同及 WorkPal 独立安装默认配置设计方案 | draft | caoshouling | core | 2026-12-29 |

<a id="module-jiuwenswarm-agents-harness-ptc"></a>

## jiuwenswarm/agents/harness/ptc

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261202-1105-ptc-mode](active/D-20261202-1105-ptc-mode/design.md) | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | in-development | yangzequ | harness | 2026-12-02 |

<a id="module-jiuwenswarm-agents-harness-team"></a>

## jiuwenswarm/agents/harness/team

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261111-1722-team-goal-config](active/D-20261111-1722-team-goal-config/design.md) | Swarm 团队 Goal 配置接入方案 | in-development | alan_cheng | harness | 2026-11-11 |

<a id="module-jiuwenswarm-agents-swarm"></a>

## jiuwenswarm/agents/swarm

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261120-1701-swarmchat-auto-reply](proposals/D-20261120-1701-swarmchat-auto-reply/design.md) | SwarmChat 群成员自动判断是否回复设计方案 | draft | weichenhao | messaging | 2026-11-24 |

<a id="module-jiuwenswarm-channels-desktop-electron"></a>

## jiuwenswarm/channels/desktop/electron

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261208-1005-workbench-cross-system-office](proposals/D-20261208-1005-workbench-cross-system-office/design.md) | 工作台跨系统浏览与办公交付最佳实践 | draft | caoshouling | core | 2026-12-08 |
| [D-20261221-0835-workbench-space-history-ux](proposals/D-20261221-0835-workbench-space-history-ux/design.md) | WorkPal 应用助理空间形态、全量历史与后台执行体验设计 | in-review | caoshouling | core | 2026-12-21 |

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261209-1528-workbench-universal-multitab-and-atomic-tools](active/D-20261209-1528-workbench-universal-multitab-and-atomic-tools/design.md) | 工作台通用多标签浏览、全量系统提及与原子工具设计方案 | in-development | caoshouling | core | 2026-12-09 |
| [D-20261220-0810-workbench-web-workflows](active/D-20261220-0810-workbench-web-workflows/design.md) | WorkPal 轻量级 Web 工作流设计器与浏览器自动化 | in-development | caoshouling | core | 2026-12-21 |
| [D-20261226-0518-workbench-crosstab-fill-and-resume](active/D-20261226-0518-workbench-crosstab-fill-and-resume/design.md) | 应用助手跨标签表单预填护栏与轻量断点续跑（Phase 2）详细设计 | in-development | caoshouling | harness | 2026-12-26 |
| [D-20261231-1327-workbench-browser-reliability](active/D-20261231-1327-workbench-browser-reliability/design.md) | WorkPal 应用助理第三方网站操作、数据恢复与录制回放可靠性设计 | in-development | caoshouling | tooling | 2027-01-01 |
| [D-20270101-2025-workbench-dom-table-evidence](active/D-20270101-2025-workbench-dom-table-evidence/design.md) | WorkPal 应用助理分页计数与合并单元格保护详细设计 | in-development | caoshouling | tooling | 2027-01-01 |
| [D-20270102-1314-workbench-human-handoff](active/D-20270102-1314-workbench-human-handoff/design.md) | WorkPal 应用助理可复用交互组件与登录接管设计 | in-development | caoshouling | tooling | 2027-01-02 |

### 开发后 (archive)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261224-0905-workbench-menu-navigation-engine](archive/D-20261224-0905-workbench-menu-navigation-engine/design.md) | 应用助手菜单导航引擎设计方案 | shipped | caoshouling | tooling | 2026-12-25 |

<a id="module-jiuwenswarm-channels-web"></a>

## jiuwenswarm/channels/web

<a id="module-jiuwenswarm-channels-web-frontend"></a>

## jiuwenswarm/channels/web/frontend

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261120-1701-swarmchat-auto-reply](proposals/D-20261120-1701-swarmchat-auto-reply/design.md) | SwarmChat 群成员自动判断是否回复设计方案 | draft | weichenhao | messaging | 2026-11-24 |
| [SDD-0026](proposals/SDD-0026-trajectory-observability-web-ui/design.md) | 轨迹观测前端：单 Agent、Subagent 与 Team 多 Agent 轨迹 UI | draft | @alan_cheng | observability | 2026-09-15 |

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261202-1105-ptc-mode](active/D-20261202-1105-ptc-mode/design.md) | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | in-development | yangzequ | harness | 2026-12-02 |
| [D-20261204-1016-my-skills-batch-uninstall](active/D-20261204-1016-my-skills-batch-uninstall/design.md) | 我的技能批量卸载设计方案 | in-development | william9200000 | tooling | 2026-12-04 |
| [D-20261204-1537-skills-list-page](active/D-20261204-1537-skills-list-page/design.md) | 技能列表分页查询设计方案 | in-development | william9200000 | tooling | 2026-12-04 |
| [D-20261226-0340-workbench-multitab-pool-and-multisource](active/D-20261226-0340-workbench-multitab-pool-and-multisource/design.md) | 应用助手跨系统多标签连接池与多源 SQL 联合分析详细设计（Phase 1） | in-development | caoshouling | core | 2026-12-26 |
| [D-20261226-0518-workbench-crosstab-fill-and-resume](active/D-20261226-0518-workbench-crosstab-fill-and-resume/design.md) | 应用助手跨标签表单预填护栏与轻量断点续跑（Phase 2）详细设计 | in-development | caoshouling | harness | 2026-12-26 |

### 开发后 (archive)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261224-0905-workbench-menu-navigation-engine](archive/D-20261224-0905-workbench-menu-navigation-engine/design.md) | 应用助手菜单导航引擎设计方案 | shipped | caoshouling | tooling | 2026-12-25 |

<a id="module-jiuwenswarm-channels-web-frontend-src-features-settings"></a>

## jiuwenswarm/channels/web/frontend/src/features/settings

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261229-1100-unified-model-selection-and-workpal-defaults](proposals/D-20261229-1100-unified-model-selection-and-workpal-defaults/design.md) | 统一模型体系与多模态直选、启元平台多模态网关协同及 WorkPal 独立安装默认配置设计方案 | draft | caoshouling | core | 2026-12-29 |
| [D-20261202-2112-vllm-omni-duplex-protocol](proposals/D-20261202-2112-vllm-omni-duplex-protocol/design.md) | 在 OmniModelProtocol 下接入 vLLM-Omni 双工与工具调用 | in-review | chickeyton | protocol | 2026-12-03 |

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261111-1722-team-goal-config](active/D-20261111-1722-team-goal-config/design.md) | Swarm 团队 Goal 配置接入方案 | in-development | alan_cheng | harness | 2026-11-11 |

<a id="module-jiuwenswarm-channels-web-frontend-src-genesis"></a>

## jiuwenswarm/channels/web/frontend/src/genesis

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261220-1415-workbench-local-assembly](proposals/D-20261220-1415-workbench-local-assembly/design.md) | WorkPal 应用助理本机组装、隔离契约与并行实施设计 | in-review | caoshouling | core | 2026-12-20 |

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20270102-1314-workbench-human-handoff](active/D-20270102-1314-workbench-human-handoff/design.md) | WorkPal 应用助理可复用交互组件与登录接管设计 | in-development | caoshouling | tooling | 2027-01-02 |

<a id="module-jiuwenswarm-channels-web-frontend-src-genesis-models"></a>

## jiuwenswarm/channels/web/frontend/src/genesis/models

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261229-1100-unified-model-selection-and-workpal-defaults](proposals/D-20261229-1100-unified-model-selection-and-workpal-defaults/design.md) | 统一模型体系与多模态直选、启元平台多模态网关协同及 WorkPal 独立安装默认配置设计方案 | draft | caoshouling | core | 2026-12-29 |

<a id="module-jiuwenswarm-channels-web-frontend-src-genesis-workbench"></a>

## jiuwenswarm/channels/web/frontend/src/genesis/workbench

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261208-1005-workbench-cross-system-office](proposals/D-20261208-1005-workbench-cross-system-office/design.md) | 工作台跨系统浏览与办公交付最佳实践 | draft | caoshouling | core | 2026-12-08 |
| [D-20261220-1415-workbench-local-assembly](proposals/D-20261220-1415-workbench-local-assembly/design.md) | WorkPal 应用助理本机组装、隔离契约与并行实施设计 | in-review | caoshouling | core | 2026-12-20 |
| [D-20261221-0835-workbench-space-history-ux](proposals/D-20261221-0835-workbench-space-history-ux/design.md) | WorkPal 应用助理空间形态、全量历史与后台执行体验设计 | in-review | caoshouling | core | 2026-12-21 |

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261209-1528-workbench-universal-multitab-and-atomic-tools](active/D-20261209-1528-workbench-universal-multitab-and-atomic-tools/design.md) | 工作台通用多标签浏览、全量系统提及与原子工具设计方案 | in-development | caoshouling | core | 2026-12-09 |
| [D-20261220-0810-workbench-web-workflows](active/D-20261220-0810-workbench-web-workflows/design.md) | WorkPal 轻量级 Web 工作流设计器与浏览器自动化 | in-development | caoshouling | core | 2026-12-21 |
| [D-20261231-1327-workbench-browser-reliability](active/D-20261231-1327-workbench-browser-reliability/design.md) | WorkPal 应用助理第三方网站操作、数据恢复与录制回放可靠性设计 | in-development | caoshouling | tooling | 2027-01-01 |

<a id="module-jiuwenswarm-common"></a>

## jiuwenswarm/common

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261208-1641-server-memory-optimization](proposals/D-20261208-1641-server-memory-optimization/design.md) | Server 内存优化设计 | draft | kdgmpw | core | 2026-12-08 |
| [D-20261229-1100-unified-model-selection-and-workpal-defaults](proposals/D-20261229-1100-unified-model-selection-and-workpal-defaults/design.md) | 统一模型体系与多模态直选、启元平台多模态网关协同及 WorkPal 独立安装默认配置设计方案 | draft | caoshouling | core | 2026-12-29 |

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261103-1123-builtin-skill-catalog](active/D-20261103-1123-builtin-skill-catalog/design.md) | 内置 Skill 总目录与按需加载设计方案 | in-development | kdgmpw | harness | 2026-11-03 |
| [D-20261204-1016-my-skills-batch-uninstall](active/D-20261204-1016-my-skills-batch-uninstall/design.md) | 我的技能批量卸载设计方案 | in-development | william9200000 | tooling | 2026-12-04 |
| [D-20261204-1537-skills-list-page](active/D-20261204-1537-skills-list-page/design.md) | 技能列表分页查询设计方案 | in-development | william9200000 | tooling | 2026-12-04 |

<a id="module-jiuwenswarm-common-config_panel"></a>

## jiuwenswarm/common/config_panel

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261111-1722-team-goal-config](active/D-20261111-1722-team-goal-config/design.md) | Swarm 团队 Goal 配置接入方案 | in-development | alan_cheng | harness | 2026-11-11 |

<a id="module-jiuwenswarm-extensions-app_market"></a>

## jiuwenswarm/extensions/app_market

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261103-1444-app-role-session](active/D-20261103-1444-app-role-session/design.md) | 应用角色会话的最小提示词运行配置 | in-development | kdgmpw | harness | 2026-11-03 |

<a id="module-jiuwenswarm-extensions-runtime_management_extension"></a>

## jiuwenswarm/extensions/runtime_management_extension

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261204-1016-my-skills-batch-uninstall](active/D-20261204-1016-my-skills-batch-uninstall/design.md) | 我的技能批量卸载设计方案 | in-development | william9200000 | tooling | 2026-12-04 |
| [D-20261204-1537-skills-list-page](active/D-20261204-1537-skills-list-page/design.md) | 技能列表分页查询设计方案 | in-development | william9200000 | tooling | 2026-12-04 |

<a id="module-jiuwenswarm-extensions-video_duplex"></a>

## jiuwenswarm/extensions/video_duplex

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261202-2112-vllm-omni-duplex-protocol](proposals/D-20261202-2112-vllm-omni-duplex-protocol/design.md) | 在 OmniModelProtocol 下接入 vLLM-Omni 双工与工具调用 | in-review | chickeyton | protocol | 2026-12-03 |

<a id="module-jiuwenswarm-gateway-channel_manager-web"></a>

## jiuwenswarm/gateway/channel_manager/web

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [SDD-0025](proposals/SDD-0025-trajectory-session-store-and-serving/design.md) | 轨迹数据面：会话级 SQLite 存储、实时变更提示与读取 API | draft | @alan_cheng | observability | 2026-09-15 |

<a id="module-jiuwenswarm-genesis_automation"></a>

## jiuwenswarm/genesis_automation

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261208-1005-workbench-cross-system-office](proposals/D-20261208-1005-workbench-cross-system-office/design.md) | 工作台跨系统浏览与办公交付最佳实践 | draft | caoshouling | core | 2026-12-08 |

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261220-0810-workbench-web-workflows](active/D-20261220-0810-workbench-web-workflows/design.md) | WorkPal 轻量级 Web 工作流设计器与浏览器自动化 | in-development | caoshouling | core | 2026-12-21 |

<a id="module-jiuwenswarm-genesis_defaults"></a>

## jiuwenswarm/genesis_defaults

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261229-1100-unified-model-selection-and-workpal-defaults](proposals/D-20261229-1100-unified-model-selection-and-workpal-defaults/design.md) | 统一模型体系与多模态直选、启元平台多模态网关协同及 WorkPal 独立安装默认配置设计方案 | draft | caoshouling | core | 2026-12-29 |

<a id="module-jiuwenswarm-genesis_models"></a>

## jiuwenswarm/genesis_models

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261229-1100-unified-model-selection-and-workpal-defaults](proposals/D-20261229-1100-unified-model-selection-and-workpal-defaults/design.md) | 统一模型体系与多模态直选、启元平台多模态网关协同及 WorkPal 独立安装默认配置设计方案 | draft | caoshouling | core | 2026-12-29 |
| [D-20261220-1415-workbench-local-assembly](proposals/D-20261220-1415-workbench-local-assembly/design.md) | WorkPal 应用助理本机组装、隔离契约与并行实施设计 | in-review | caoshouling | core | 2026-12-20 |

<a id="module-jiuwenswarm-genesis_workbench"></a>

## jiuwenswarm/genesis_workbench

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261208-1005-workbench-cross-system-office](proposals/D-20261208-1005-workbench-cross-system-office/design.md) | 工作台跨系统浏览与办公交付最佳实践 | draft | caoshouling | core | 2026-12-08 |
| [D-20261220-1415-workbench-local-assembly](proposals/D-20261220-1415-workbench-local-assembly/design.md) | WorkPal 应用助理本机组装、隔离契约与并行实施设计 | in-review | caoshouling | core | 2026-12-20 |
| [D-20261221-0835-workbench-space-history-ux](proposals/D-20261221-0835-workbench-space-history-ux/design.md) | WorkPal 应用助理空间形态、全量历史与后台执行体验设计 | in-review | caoshouling | core | 2026-12-21 |

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261209-1528-workbench-universal-multitab-and-atomic-tools](active/D-20261209-1528-workbench-universal-multitab-and-atomic-tools/design.md) | 工作台通用多标签浏览、全量系统提及与原子工具设计方案 | in-development | caoshouling | core | 2026-12-09 |
| [D-20261220-0810-workbench-web-workflows](active/D-20261220-0810-workbench-web-workflows/design.md) | WorkPal 轻量级 Web 工作流设计器与浏览器自动化 | in-development | caoshouling | core | 2026-12-21 |
| [D-20261226-0340-workbench-multitab-pool-and-multisource](active/D-20261226-0340-workbench-multitab-pool-and-multisource/design.md) | 应用助手跨系统多标签连接池与多源 SQL 联合分析详细设计（Phase 1） | in-development | caoshouling | core | 2026-12-26 |
| [D-20261226-0518-workbench-crosstab-fill-and-resume](active/D-20261226-0518-workbench-crosstab-fill-and-resume/design.md) | 应用助手跨标签表单预填护栏与轻量断点续跑（Phase 2）详细设计 | in-development | caoshouling | harness | 2026-12-26 |
| [D-20261231-1327-workbench-browser-reliability](active/D-20261231-1327-workbench-browser-reliability/design.md) | WorkPal 应用助理第三方网站操作、数据恢复与录制回放可靠性设计 | in-development | caoshouling | tooling | 2027-01-01 |
| [D-20270101-2025-workbench-dom-table-evidence](active/D-20270101-2025-workbench-dom-table-evidence/design.md) | WorkPal 应用助理分页计数与合并单元格保护详细设计 | in-development | caoshouling | tooling | 2027-01-01 |
| [D-20270102-1314-workbench-human-handoff](active/D-20270102-1314-workbench-human-handoff/design.md) | WorkPal 应用助理可复用交互组件与登录接管设计 | in-development | caoshouling | tooling | 2027-01-02 |

### 开发后 (archive)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261224-0905-workbench-menu-navigation-engine](archive/D-20261224-0905-workbench-menu-navigation-engine/design.md) | 应用助手菜单导航引擎设计方案 | shipped | caoshouling | tooling | 2026-12-25 |

<a id="module-jiuwenswarm-genesis_workbench-assistants"></a>

## jiuwenswarm/genesis_workbench/assistants

<a id="module-jiuwenswarm-observability"></a>

## jiuwenswarm/observability

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [SDD-0025](proposals/SDD-0025-trajectory-session-store-and-serving/design.md) | 轨迹数据面：会话级 SQLite 存储、实时变更提示与读取 API | draft | @alan_cheng | observability | 2026-09-15 |

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261202-1105-ptc-mode](active/D-20261202-1105-ptc-mode/design.md) | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | in-development | yangzequ | harness | 2026-12-02 |

<a id="module-jiuwenswarm-resources-agent-workspace-skills"></a>

## jiuwenswarm/resources/agent/workspace/skills

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261103-1123-builtin-skill-catalog](active/D-20261103-1123-builtin-skill-catalog/design.md) | 内置 Skill 总目录与按需加载设计方案 | in-development | kdgmpw | harness | 2026-11-03 |

<a id="module-jiuwenswarm-resources-agent-workspace-skills-workswarm-builtin"></a>

## jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261103-1444-app-role-session](active/D-20261103-1444-app-role-session/design.md) | 应用角色会话的最小提示词运行配置 | in-development | kdgmpw | harness | 2026-11-03 |

<a id="module-jiuwenswarm-runtime"></a>

## jiuwenswarm/runtime

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261208-1005-workbench-cross-system-office](proposals/D-20261208-1005-workbench-cross-system-office/design.md) | 工作台跨系统浏览与办公交付最佳实践 | draft | caoshouling | core | 2026-12-08 |
| [D-20261202-2112-vllm-omni-duplex-protocol](proposals/D-20261202-2112-vllm-omni-duplex-protocol/design.md) | 在 OmniModelProtocol 下接入 vLLM-Omni 双工与工具调用 | in-review | chickeyton | protocol | 2026-12-03 |

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261103-1444-app-role-session](active/D-20261103-1444-app-role-session/design.md) | 应用角色会话的最小提示词运行配置 | in-development | kdgmpw | harness | 2026-11-03 |
| [D-20261104-1141-npc-team-member-sessions](active/D-20261104-1141-npc-team-member-sessions/design.md) | NPC 主从会话与按需搜索工具 | in-development | kdgmpw | harness | 2026-11-04 |
| [D-20261202-1105-ptc-mode](active/D-20261202-1105-ptc-mode/design.md) | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | in-development | yangzequ | harness | 2026-12-02 |

<a id="module-jiuwenswarm-server"></a>

## jiuwenswarm/server

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261208-1641-server-memory-optimization](proposals/D-20261208-1641-server-memory-optimization/design.md) | Server 内存优化设计 | draft | kdgmpw | core | 2026-12-08 |

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261104-1141-npc-team-member-sessions](active/D-20261104-1141-npc-team-member-sessions/design.md) | NPC 主从会话与按需搜索工具 | in-development | kdgmpw | harness | 2026-11-04 |
| [D-20261204-1016-my-skills-batch-uninstall](active/D-20261204-1016-my-skills-batch-uninstall/design.md) | 我的技能批量卸载设计方案 | in-development | william9200000 | tooling | 2026-12-04 |
| [D-20261204-1537-skills-list-page](active/D-20261204-1537-skills-list-page/design.md) | 技能列表分页查询设计方案 | in-development | william9200000 | tooling | 2026-12-04 |

<a id="module-jiuwenswarm-server-control"></a>

## jiuwenswarm/server/control

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261111-1722-team-goal-config](active/D-20261111-1722-team-goal-config/design.md) | Swarm 团队 Goal 配置接入方案 | in-development | alan_cheng | harness | 2026-11-11 |

<a id="module-jiuwenswarm-server-jiuwenmate"></a>

## jiuwenswarm/server/jiuwenmate

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261120-1701-swarmchat-auto-reply](proposals/D-20261120-1701-swarmchat-auto-reply/design.md) | SwarmChat 群成员自动判断是否回复设计方案 | draft | weichenhao | messaging | 2026-11-24 |

<a id="module-jiuwenswarm-server-personal_context"></a>

## jiuwenswarm/server/personal_context

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261229-1100-unified-model-selection-and-workpal-defaults](proposals/D-20261229-1100-unified-model-selection-and-workpal-defaults/design.md) | 统一模型体系与多模态直选、启元平台多模态网关协同及 WorkPal 独立安装默认配置设计方案 | draft | caoshouling | core | 2026-12-29 |

<a id="module-jiuwenswarm-server-runtime"></a>

## jiuwenswarm/server/runtime

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261120-1701-swarmchat-auto-reply](proposals/D-20261120-1701-swarmchat-auto-reply/design.md) | SwarmChat 群成员自动判断是否回复设计方案 | draft | weichenhao | messaging | 2026-11-24 |

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261104-1141-npc-team-member-sessions](active/D-20261104-1141-npc-team-member-sessions/design.md) | NPC 主从会话与按需搜索工具 | in-development | kdgmpw | harness | 2026-11-04 |
| [D-20261202-1105-ptc-mode](active/D-20261202-1105-ptc-mode/design.md) | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | in-development | yangzequ | harness | 2026-12-02 |

<a id="module-jiuwenswarm-server-runtime-agent_adapter"></a>

## jiuwenswarm/server/runtime/agent_adapter

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261103-1444-app-role-session](active/D-20261103-1444-app-role-session/design.md) | 应用角色会话的最小提示词运行配置 | in-development | kdgmpw | harness | 2026-11-03 |
| [D-20261104-1141-npc-team-member-sessions](active/D-20261104-1141-npc-team-member-sessions/design.md) | NPC 主从会话与按需搜索工具 | in-development | kdgmpw | harness | 2026-11-04 |
| [D-20261202-1105-ptc-mode](active/D-20261202-1105-ptc-mode/design.md) | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | in-development | yangzequ | harness | 2026-12-02 |

<a id="module-jiuwenswarm-server-runtime-gateway_adapter"></a>

## jiuwenswarm/server/runtime/gateway_adapter

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261229-1100-unified-model-selection-and-workpal-defaults](proposals/D-20261229-1100-unified-model-selection-and-workpal-defaults/design.md) | 统一模型体系与多模态直选、启元平台多模态网关协同及 WorkPal 独立安装默认配置设计方案 | draft | caoshouling | core | 2026-12-29 |

<a id="module-jiuwenswarm-server-runtime-session"></a>

## jiuwenswarm/server/runtime/session

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261104-1141-npc-team-member-sessions](active/D-20261104-1141-npc-team-member-sessions/design.md) | NPC 主从会话与按需搜索工具 | in-development | kdgmpw | harness | 2026-11-04 |
| [D-20261202-1105-ptc-mode](active/D-20261202-1105-ptc-mode/design.md) | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | in-development | yangzequ | harness | 2026-12-02 |

<a id="module-jiuwenswarm-server-runtime-skill"></a>

## jiuwenswarm/server/runtime/skill

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261103-1123-builtin-skill-catalog](active/D-20261103-1123-builtin-skill-catalog/design.md) | 内置 Skill 总目录与按需加载设计方案 | in-development | kdgmpw | harness | 2026-11-03 |
| [D-20261204-1016-my-skills-batch-uninstall](active/D-20261204-1016-my-skills-batch-uninstall/design.md) | 我的技能批量卸载设计方案 | in-development | william9200000 | tooling | 2026-12-04 |
| [D-20261204-1537-skills-list-page](active/D-20261204-1537-skills-list-page/design.md) | 技能列表分页查询设计方案 | in-development | william9200000 | tooling | 2026-12-04 |

<a id="module-openjiuwen-agent_teams"></a>

## openjiuwen/agent_teams

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261111-1722-team-goal-config](active/D-20261111-1722-team-goal-config/design.md) | Swarm 团队 Goal 配置接入方案 | in-development | alan_cheng | harness | 2026-11-11 |

<a id="module-packages-ptc-v8-native"></a>

## packages/ptc-v8-native

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261202-1105-ptc-mode](active/D-20261202-1105-ptc-mode/design.md) | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | in-development | yangzequ | harness | 2026-12-02 |

<a id="module-scripts"></a>

## scripts

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261202-1105-ptc-mode](active/D-20261202-1105-ptc-mode/design.md) | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | in-development | yangzequ | harness | 2026-12-02 |

<a id="module-server-runtime-agent_adapter"></a>

## server/runtime/agent_adapter

<a id="module-server-runtime-mcp"></a>

## server/runtime/mcp

<a id="module-server-runtime-session"></a>

## server/runtime/session

<a id="module-tests-electron"></a>

## tests/electron

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20270101-2025-workbench-dom-table-evidence](active/D-20270101-2025-workbench-dom-table-evidence/design.md) | WorkPal 应用助理分页计数与合并单元格保护详细设计 | in-development | caoshouling | tooling | 2027-01-01 |

<a id="module-tests-unit_tests-genesis_workbench"></a>

## tests/unit_tests/genesis_workbench

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20270101-2025-workbench-dom-table-evidence](active/D-20270101-2025-workbench-dom-table-evidence/design.md) | WorkPal 应用助理分页计数与合并单元格保护详细设计 | in-development | caoshouling | tooling | 2027-01-01 |

## ⚠ 无法解析（已跳过，请运行 validate 修复）

- `proposals/D-20270102-1314-workbench-human-handoff/design.md` — 文件夹缺少 design.md
