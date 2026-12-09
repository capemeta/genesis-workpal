---
id: F_20261208_0825_workbench-skill-runtime-unification
title: 工作台技能标准化沉淀、显式调用与 AgentRuntime 隔离统一接入
type: F
author: caoshouling
author_email: 1046757614@qq.com
modules:
  - jiuwenswarm/genesis_automation
  - jiuwenswarm/genesis_workbench
  - jiuwenswarm/channels/desktop/electron
  - jiuwenswarm/channels/web
  - jiuwenswarm/server
  - jiuwenswarm/server/runtime
files:
  - jiuwenswarm/genesis_automation/validator.py
  - jiuwenswarm/genesis_automation/refiner.py
  - jiuwenswarm/genesis_automation/scope_policy.py
  - jiuwenswarm/genesis_automation/compiler.py
  - jiuwenswarm/genesis_automation/runner.py
  - jiuwenswarm/genesis_automation/router.py
  - jiuwenswarm/genesis_workbench/agents.py
  - jiuwenswarm/genesis_workbench/assistant.py
  - jiuwenswarm/genesis_workbench/workbench_context_rail.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs
  - jiuwenswarm/channels/web/app_web.py
  - jiuwenswarm/server/agent_http_routes.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/SkillSavePreviewCard.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchSlashMenu.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchAiDrawer.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/useWorkbenchStore.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchApi.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/types.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbench.css
  - tests/unit_tests/genesis_automation/test_m1_m4_skill_unification.py
  - tests/electron/target_mcp_wrapper_policy.test.cjs
designs:
  - D-20261207-2255-workbench-skill-runtime-unification
---

# 工作台技能标准化沉淀、显式调用与 AgentRuntime 隔离统一接入

按照已评审设计 [D-20261207-2255-workbench-skill-runtime-unification](../designs/active/D-20261207-2255-workbench-skill-runtime-unification/design.md)，完成了 M1 → M2 → M3 → M4 四个阶段的实现与多轮 `/review-fix-rereview` 闭环验证，同时严守「任务空间问答主 Agent 零影响」红线。

## 关键实现

- **M1（P0 技能沉淀与录制标准化）**：
  - 新增 `genesis_automation/refiner.py` 与 `POST /api/genesis/automation/skills/refine`，对齐 `skill-creator` 的单次 LLM 提纯（12s 超时降级确定性提取 UUID/序号/表单参数），保留原定位器不改写；
  - 新增 `genesis_automation/validator.py` 校验 `SKILL.md`、`skill_display.md`、参数覆盖率与白名单原语；
  - 升级 `compiler.py` 支持非覆盖 slug 递增分配、Windows 安全原子目录替换、自动生成 `skill_display.md`、`trigger_policy` / `scope_policy` 与 `run_workbench_automation_skill` 工具契约，并同步维护 `update_compiled_skill` 与 `rollback_skill_locators`；
  - 升级 `runner.py` 落地 `params_schema` 默认值回填、必填缺失结构化报错、`locators.json` 占位符替换与同源 SSRF 校验；
  - 前端新增 `SkillSavePreviewCard.tsx`，统一承接对话沉淀与操作录制两类来源，并复用既有 `jiuwen:new-conversation` (`scene: 'edit_skill'`) 事件一键移交 `skill-creator` 深度优化。

- **M2（P1 问答框显式技能调用）**：
  - 新增 `WorkbenchSlashMenu.tsx` 及输入区 `/` 触发 + 底部「技能」按钮 + 显式技能 Chip，支持「0-Token 极速直跑」与「协同带参/续做」双路由；
  - 后端 `genesis_workbench/agents.py` 与 `assistant.py` 支持 `explicit_skill_slug` 优先水合，显式点名可绕过 `trigger_policy: manual_only` 限制。

- **M3（工作台 AI 侧边栏隔离接入 `AgentRuntime`）**：
  - 在 `agent_server` 侧通过 `agent_http_routes.py`（仅 6 行可选挂接）注册 `genesis_workbench/runtime_bridge.py` 提供的 `/api/v1/genesis/workbench/*` 接口，并通过 `app_web.py` 经同源校验后使用 `_proxy_http(..., stream_sse=True)` 透传 SSE；
  - `WorkbenchRuntimeBridge` 强制 `channel_id="workbench"`，会话目录隔离在 `<workspace_root>/workbench_sessions/`（绝不写入主任务空间 `agent/sessions/`），LRU=16 / TTL=30m，真实装配专家的 `skills`、`mcps`（带 `credential_resolver` 与异步 `preflight_mcp_server_reachable`）、`knowledge_bases` 与办公 Python `SysOperation`；
  - 新增工作台专属 `WorkbenchContextRail` 与 `workbench_toolset.py`（5 个宿主工具 + 知识库检索工具 + 异步 `run_workbench_automation_skill` 与交互式 `approval.required` 审批环路）；
  - `target_mcp_wrapper.cjs` 新增宿主侧一次性 `approval_token`（绑定 `targetId + elementFingerprint`，TTL=60s，防重放）；
  - 前端 `streamWorkbenchRuntimeTurnApi` 校验 `text/event-stream` 响应头，支持离线/未启动/非 SSE 自动平滑降级至 `legacy_loop`，并修复暂停/中止时的竞态保护。

- **M4（P2 上下文治理与跨端隔离）**：
  - 新增 `genesis_automation/scope_policy.py` 与 `interface_deep.py` 中 14 行增量挂接，将 `scope_policy == "workbench_auto_main_explicit"` 的工作台技能默认排除出任务空间主 Agent 的自动检索池（`DisabledSkillsProvider`），避免污染主 Agent 路由，同时保留显式调用与 fail-closed 跨端桥接函数 `execute_workbench_skill_from_external_surface`。

## 核对与验证证据

- **后端定向单测**：`.venv\Scripts\python.exe -m pytest tests/unit_tests/genesis_automation tests/unit_tests/genesis_workbench -q --no-cov` → **44 passed**；
- **Electron 策略与视图测试**：`node --test tests/electron/target_mcp_wrapper_policy.test.cjs tests/electron/workbench_views.test.cjs` → **19 passed, 0 failed**；
- **前端工作台状态机测试与类型检查**：`node --test tests/workbenchBudgetResume.test.mjs` → **4 passed, 0 failed**；`npx tsc --noEmit` → **0 errors**；
- **主 Agent 服务端回归抽检**：`.venv\Scripts\python.exe -m pytest tests/unit_tests/server/test_http_server.py tests/unit_tests/server/test_session_metadata.py tests/unit_tests/server/runtime/test_request_expert_packages.py -q --no-cov` → **258 passed, 1 failed**（唯一失败为 `test_a4p_config_http_round_trip_without_session` 在本机沙箱下写入 `AppData\Local\WorkPal` 触发 `[Errno 13] Permission denied`，与本次改动无关）。

## 遗留与待实机验证项

- 当前在沙箱与单元测试环境中验证了 M1~M4 全部模块契约、降级链路、并发审批与隔离红线；**真实 Electron 桌面端 + 在线 `agent_server` + 真实 LLM + `target_mcp_wrapper.cjs` 联调**（例如工作台内直出 PPTX/DOCX 及多步点击后审批放行）需在实际桌面运行态做一次端到端冒烟确认。
