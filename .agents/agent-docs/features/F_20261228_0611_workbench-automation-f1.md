---
id: F_20261228_0611_workbench-automation-f1
type: F
title: 应用助理浏览器自动化条件工作包 F-1（经验复用、参数化守卫与版本隔离）实施记录
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-28
designs: []
design_note: 本次实施对照 docs/workpal/应用助理/应用助理浏览器自动化与可信执行架构优化设计_2026-12-26.md 第 12、15 节，不属于 .agents/agent-docs/designs/ 正式编号 D 文档。
modules:
  - jiuwenswarm/genesis_workbench
  - jiuwenswarm/channels/web/frontend/src/i18n/locales
files:
  - jiuwenswarm/genesis_workbench/navigation/memory.py
  - jiuwenswarm/genesis_workbench/automation_flow.py
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - tests/unit_tests/genesis_workbench/test_experience_versioning_f1.py
---

# 应用助理浏览器自动化条件工作包 F-1 实施记录

## 1. 背景与实施范围

按《应用助理浏览器自动化与可信执行架构优化设计_2026-12-26.md》第 12、15 节完成条件工作包 **F-1（经验复用与版本控制）**，复用现有 `NavMemoryStore`、`ObservedRecipeStore`、`apply_automation_revision`、`TrialEvidenceStore`、`ConfirmationTokenStore` 与 `RowLedger`，落地临时故障不误删旧记忆与保存前参数化守卫两项确定性检查，并完整验收 **F01～F07**。

## 2. 核心实现

- **[navigation/memory.py](../../../jiuwenswarm/genesis_workbench/navigation/memory.py)**：`record_landing_failure` 新增向后兼容参数 `failure_kind: str = "drift"`；临时加载超时/权限错误（`transient_loading`、`permission_denied`、`timeout`、`auth_expired`）绝不累加失败计数或删除旧记忆，仅已证实结构漂移连续 2 次才淘汰坏缓存（F05），并保持 `(owner_key, app_id)` 跨租户/跨应用隔离与用户否决标签屏蔽（F04）。
- **[automation_flow.py](../../../jiuwenswarm/genesis_workbench/automation_flow.py)**：新增 `validate_reusable_parameterization`，保存前拦截具体单号（`LITERAL_BUSINESS_ID_FORBIDDEN`）、临时前端节点 ID（`EPHEMERAL_NODE_ID_FORBIDDEN`）、带参 URL（`PARAMETERIZED_URL_REQUIRED`）、静态 `nth-child` 及缺少 `sort_by` 的“最新一条/第 N 条”位置（`STATIC_POSITION_FORBIDDEN`）和个人姓名等未声明字面量（`UNDECLARED_LITERAL_FORBIDDEN`）；接受 `{{param}}` 参数引用与带显式排序规则的动态位置意图（F06）。
- **版本隔离与未决写入保护**：端到端验证同版本 0 模型回放（F01）、临时自愈不改正式 `definition_digest`（F02）、新修订隔离旧试跑/旧契约/旧字段规则且切回旧版拒收新令牌（F03、F07），修订草稿绝不消除旧版本运行账本中的未决写入 `unknown_outcome`（F07）。
- **双语资源同步**：在 `zh.json` / `en.json` 对称新增 5 个参数化受限码，经 `npm run test:i18n-locales` 与 `npm run test:workbench-automation-admission` 验证通过。

## 3. 验证与回归结果

- **F-1 验收（F01～F07）**：`test_experience_versioning_f1.py` **4/4 PASS**。
- **上游回归**（`test_workbench_navigation_engine.py`、`test_automation_m4_safety.py`、`test_observed_recipes.py`、`test_controlled_recovery_d3.py`、`test_cross_system_prefill_e2.py`）：**79/79 PASS**（含 F-1 共 **83/83 PASS**）。
- **前端与双语回归**：`test:i18n-locales`（8/8）+ `test:workbench-automation-admission`（5/5）共 **13/13 PASS**。
