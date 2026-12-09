# WorkPal 技能沉淀高质量提纯与 Skill Creator 融合设计方案

- **日期**：2026-12-09
- **范围**：工作台（Workbench）AI 协同轨迹与操作录制 → 标准化技能沉淀（提纯内核、居中确认弹窗、任务空间 `skill-creator` 深度打磨通道）

---

## 1. 背景与核心问题

此前工作台「沉淀为标准技能」采用“12 秒硬超时 + 静默降级为确定性规则草稿”的策略，存在三个明显短板：

1. **低质量静默降级污染技能资产**：大模型调用（尤其带推理链的模型或高峰期企业模型网关）在非流式完整 JSON 生成场景下经常超过 12 秒，超时后直接退化为模板拼接草稿（例如英文名出现 `Workbench Flow (1 steps)`、描述直接复制用户原话），导致沉淀出的技能难以精准命中或容易误触发。
2. **上下文单薄、正文依赖死模板**：提纯器仅接收精简后的 `{op, label}` 列表，缺少页面标题、AI 产出摘要与报表结构；落盘 `SKILL.md` 也仅靠固定模板拼装，达不到主 Agent 关联的 `skill-creator` 技能所产出的专业水准。
3. **缺少与任务空间 `skill-creator` 的生态衔接**：对于需要补充复杂业务口径、多轮共创脚本或评测集的复杂技能，用户无法把已采集好的工作台步骤与定位器一键移交给主 Agent 深度打磨。

---

## 2. 核心设计原则

> **执行层程序保真 + 语义层对齐 `skill-creator` 标准精炼（宁可等待、绝不静默降级） + 居中弹窗人工定稿 + 可选一键移交任务空间深磨**

| 分层 | 职责与资产 | 负责方 | 质量保障方式 |
|---|---|---|---|
| **执行层（强确定性）** | `workflow/steps.json`（受控 14 原语）、`meta/locators.json`（5 维 DOM 定位器 + API 路径）、`scripts/transform.py` 与 SHA-256 校验 | 确定性后端程序 | 严格按 `source_index` 合并，绝不因模型自由改写丢失定位器或破坏安全护栏 |
| **语义层（高质量）** | `SKILL.md`（frontmatter 触发描述 + 结构化正文）、`skill_display.md`（中英文名称/简介）、`params_schema`、`trigger_policy` | 对齐 `skill-creator` 标准的 AI 提纯器 | 5 分钟合理超时 + 富上下文输入 + 自动质检与 1 轮自修正；失败显式报错与重试，绝不静默降级 |
| **人工把关层** | 全屏居中标准化双栏弹窗 | 用户 + 复用 `Modal` / `AutoGrowTextarea` | 支持长文本自适应编辑、步骤剪枝、高危确认、按补充要求重新 AI 提纯、`SKILL.md` 审阅与微调 |
| **深度共创层（可选）** | 移交任务空间 `skill-creator`（`scene=create_skill`） | 主 Agent | 导出 `blueprint.md` + `execution_layer.json` 蓝图包并无缝切入任务空间新会话，完整保留执行层定位器 |

---

## 3. 详细技术方案

### 3.1 端到端 5 分钟超时与取消控制
- **后端 LLM 调用层**（`jiuwenswarm/genesis_workbench/assistant.py`）：为 `_call_genesis_enterprise_llm` 与 `_default_llm_caller` 增加可选 `timeout_s: float = 60.0` 参数（默认保持 60 秒不影响其他链路），供技能提纯按需传入 **`300.0` 秒（5 分钟）**。
- **后端提纯器与路由**（`jiuwenswarm/genesis_automation/refiner.py`、`router.py`）：`refine_automation_skill_draft` 默认 `timeout_s = 300.0`，路由层调用 `_default_llm_caller` 同步透传 `timeout_s=300.0`，确保外层线程池超时与底层 `httpx.Client` 超时严格对齐。
- **前端取消支持**（`workbenchApi.ts`、`WorkbenchAiDrawer.tsx`）：`refineAutomationSkillApi` 支持 `AbortSignal`，弹窗加载态展示已用时计时与分阶段进度说明，用户随时可点击「取消提纯」中止本次等待。

### 3.2 对齐 `skill-creator` 的高质量提纯内核与自动质检
1. **富上下文输入**：除步骤列表与 `user_intent` 外，补充传入 `page_title`、`assistant_summary`（本轮协同结论摘要）、`artifact_summary`（导出文件名、列名、统计汇总信息）以及用户二次精修时填写的 `custom_instruction`。
2. **结构化 `skill_md_body` 输出**：升级 `_REFINE_SYSTEM_PROMPT`，对齐主 Agent `skill-creator` 写作规范，要求模型直接产出高质量的：
   - 语义化中英文名称与说明（明确禁止 `Workbench Flow`、`自动流程`、`由协同对话沉淀` 等模板占位文案）；
   - 推式路由触发描述 `agent_description`（包含典型正例问法与明确负边界）；
   - 结构化 `skill_md_body`（业务场景与触发边界、参数使用说明、核心业务口径、异常处理与人工确认、输出交付标准）。
3. **自动质检与单轮自修正（Quality Gate）**：
   - 生成后通过 `_assess_draft_quality()` 检查：名称是否空洞、英文名是否退化为模板、触发描述是否缺少边界或过短、是否缺失 `skill_md_body`、是否存在未参数化的硬编码 ID。
   - 若存在质量问题且剩余时间充足，自动追加 1 轮定向自修正请求（仅修复被检出的缺陷项），最大化提升首次出稿质量。
4. **显式失败、拒绝静默降级**：
   - 当 `use_llm=True` 且模型超时、未配置模型或返回不可解析结果时，返回 `refined_by: "failed"`、`error_code`、`error_message`、`draft: null`，同时把确定性结果仅放在 `fallback_draft` 字段中。
   - 弹窗进入明确的「AI 提纯未完成」恢复视图：主操作为 **「重新 AI 提纯」**（支持补充引导语），次级操作提供 **「转入任务空间用 Skill Creator 协助」**，仅在最弱的文字入口提供 **「仍使用基础草稿手动编写」**（由用户主动勾选确认，绝不静默凑合）。

### 3.3 编译器兼容高质量 `SKILL.md` 正文
- `jiuwenswarm/genesis_automation/compiler.py` 的 `_render_skill_md`、`compile_automation_skill` 与 `update_compiled_skill` 支持接收可选 `skill_md_body`（上限 6000 字符）：
  - 保留标准 YAML frontmatter、`slug` 一致性与安全合规护栏；
  - 将 AI 提纯并经人工确认的 `skill_md_body` 写入 `SKILL.md` 业务说明主体，同时在下方附上受控执行原语步骤清单与确定性回放说明，兼顾可读性与执行契约。

### 3.4 居中标准弹窗体验升级
基于已沉淀的通用 `Modal` 与 `AutoGrowTextarea` 组件升级 [SkillSavePreviewCard.tsx](file:///d:/Work/workspace/python/genesis-workpal/jiuwenswarm/channels/web/frontend/src/genesis/workbench/SkillSavePreviewCard.tsx)：
1. **分阶段加载态**：展示「清洗轨迹与定位器 → 按 Skill Creator 规范提纯 → 自动质量校验」阶段进度、实时计时器（`mm:ss`）以及「最长等待 5 分钟」的温和预期提示。
2. **显式失败恢复态**：清晰展示失败原因，支持补充一句引导要求后一键「重新 AI 提纯」，或转入任务空间 `skill-creator`，或显式选择手动填写基础草稿。
3. **就地 AI 再润色**：草稿就绪后，弹窗提供「按补充要求重新 AI 提纯」轻量折叠条，用户无需关闭弹窗即可输入微调意见让 AI 重新润色。
4. **`SKILL.md` 正文编辑**：高级设置内增加自适应长文本 `SKILL.md` 正文编辑框（支持一键展开大视野编辑），与触发描述和双语展示一并审阅。

### 3.5 打通任务空间 `skill-creator` 深度打磨通道
- **后端接口**：新增 `POST /api/genesis/automation/skills/prepare-creator-handoff`，将当前弹窗中的草稿信息、清洗并脱敏后的完整 `steps` + 5 维 `locators` + `apiMeta` + `params_schema` + `export_config` 落盘到用户工作台目录下的独立蓝图目录（`skill_creator_handoffs/<handoff_id>/`）：
  - `blueprint.md`：人类与主 Agent 易读的技能需求、业务上下文、当前草稿与步骤清单；
  - `execution_layer.json`：完整保真的步骤、定位器、API 元数据与参数定义。
- **前端无缝跳转**：点击弹窗中的 **「转入任务空间用 Skill Creator 深磨」** 后，调用上述接口生成蓝图包，隐藏工作台内嵌 `WebContentsView`，通过现有 `jiuwen:new-conversation` 标准事件切换至任务空间单 Agent 新会话，自动挂载 `workswarm-builtin`（`skill-creator` 统一入口，携带 `metadata: { scene: 'create_skill', source: 'workbench_skill_handoff', handoff_dir }`）并预填结构化提示词指向蓝图文件路径，供用户确认发送后继续共创。

---

## 4. 验证计划

1. **后端单元测试**：
   - 验证默认提纯超时为 `300.0` 秒；
   - 验证模型超时/失败/未配置时返回 `refined_by == "failed"` 且 `draft is None`、`fallback_draft` 可按需取用（不再静默降级）；
   - 验证质量门禁检出占位英文名/过短触发描述时自动触发 1 轮定向自修正；
   - 验证 `compile_automation_skill` / `update_compiled_skill` 正确保留自定义 `skill_md_body` 并通过 `validate_automation_skill_bundle` 校验；
   - 验证 `prepare_skill_creator_handoff` 正确落盘 `blueprint.md` 与 `execution_layer.json`、过滤敏感字段并生成提示词。
2. **前端测试与构建**：
   - 验证中英文 i18n 键完整对称且无重复键；
   - 验证弹窗对 `failed` / `loading` / `ready` 三态、重试提纯、`SKILL.md` 编辑与 `jiuwen:new-conversation` 任务空间移交的正确接线；
   - 执行 `npx vite build` 与 TypeScript 检查确保零新增错误。
