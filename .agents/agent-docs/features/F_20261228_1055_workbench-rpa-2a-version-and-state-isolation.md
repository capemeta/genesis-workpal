---
id: F_20261228_1055_workbench-rpa-2a-version-and-state-isolation
type: F
title: 应用助理操作核验第 2A 轮（运行版本、试跑证据隔离与私有状态边界）实施记录
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-28
designs: []
design_note: 对照 docs/workpal/应用助理/应用助理操作结果核验与局部恢复优化设计_2026-12-28.md 第 2.4、5.2～5.3、9.3 节与分批交接文档第 2A 轮（无须引入外部参考实现，依据本仓存储与准入契约实施）。
modules:
  - jiuwenswarm/genesis_automation
  - jiuwenswarm/genesis_workbench
  - jiuwenswarm/genesis_auth
files:
  - jiuwenswarm/genesis_automation/run_state.py
  - jiuwenswarm/genesis_automation/router.py
  - jiuwenswarm/genesis_workbench/automation_safety.py
  - jiuwenswarm/genesis_workbench/automation_runner.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_auth/dev_server.py
  - tests/unit_tests/genesis_workbench/test_2a_run_version_and_isolation.py
---

# 应用助理操作核验第 2A 轮实施记录

## 1. 范围与设计依据

覆盖验收编号 **G5-17、G2-26（隔离部分）** 及主方案 §2.4 修订/试跑/令牌绑定契约（贯穿场景 3、13、14）：
- 同 `definition_digest`、不同 `draft_id`/`revision` 的两次修订不得共享试跑凭据（`TrialEvidenceStore`）或确认令牌（`ConfirmationTokenStore`），同时保留跨版本业务对象去重能力；
- `_prior_confirmed` 仅放行可确证的严格只读运行（`admission_category == "strict_readonly"` 且非运行态、无未知弹窗、无账本派发），缺少 `write_manifest` 的旧交互运行仍以 `409 WORKBENCH_RESUME_MISMATCH` 阻断；
- 隔离应用助理私有运行态与通用自动化路由，新增受鉴权专属详情投影接口，并同步放行开发代理路由白名单。

## 2. 核心实现

- **[run_state.py](../../../jiuwenswarm/genesis_automation/run_state.py)**：新增 `is_workbench_automation_run(state)`，同时识别新版（`run_kind == "workbench_automation"`）与历史旧版应用助理运行记录。
- **[router.py](../../../jiuwenswarm/genesis_automation/router.py)**：`GET /runs` 过滤应用助理私有运行；`GET /runs/<id>` 与 `POST /runs/<id>/resume` 对新旧应用助理运行返回 `403 WORKBENCH_RUNTIME_REQUIRED`，防止泄露策略/票据或绕过准入。
- **[automation_safety.py](../../../jiuwenswarm/genesis_workbench/automation_safety.py)**：`TrialEvidenceStore` 与 `ConfirmationTokenStore` 支持按 `(definition_digest, draft_id, revision, binding_digest)` 隔离试跑证据与令牌上下文（缺省向后兼容旧调用）。
- **[automation_runner.py](../../../jiuwenswarm/genesis_workbench/automation_runner.py)**：
  - 新增 `project_run_receipt(..., audience="operator_card" | "summary")`：`operator_card` 剔除 `strategies`/`write_manifest`/`healed_targets`；`summary` 同时剔除 `active_heal` 与 `ticket` 并暴露 `has_active_heal`；
  - 更新 `_prior_confirmed`（G5-17）区分可确证严格只读运行与缺清单旧交互记录；
  - 将 `draft_id`、`revision`、`run_kind="workbench_automation"`、`admission_category`、`inputs_digest` 纳入 `_context`、试跑证据与运行态持久化，并在续跑时强制校验。
- **[runtime_bridge.py](../../../jiuwenswarm/genesis_workbench/runtime_bridge.py)** & **[dev_server.py](../../../jiuwenswarm/genesis_auth/dev_server.py)**：新增 `GET /task-drafts/automation/runs/{run_id}` 专属投影路由（`Cache-Control: no-store`，跨账号/应用返 403，返回 `operator_card` 投影），并将 `draft_id` 透传至 `preflight`/`execute`；`dev_server.py` 同步放行该 GET 路由。

## 3. 验证结果

- 定向验收：`.venv\Scripts\python.exe -m pytest tests\unit_tests\genesis_workbench\test_2a_run_version_and_isolation.py -v --no-cov` → **4/4 PASSED**（含 HTTP 路由、跨账号阻断与 `dev_server._RUNTIME_ROUTES` 校验）。
- 上游回归：`.venv\Scripts\python.exe -m pytest tests\unit_tests\genesis_workbench\test_automation_a3.py tests\unit_tests\genesis_workbench\test_automation_m4_safety.py tests\unit_tests\genesis_workbench\test_automation_m5_dataset_heal.py -q --no-cov` → **36/36 PASSED**（与 2A 合计 **40/40 PASSED**）。
- 留待后续轮次：3C 签发新候选自愈卡与旧 `build_run_receipt` 完整下线；3D 历史恢复同摘要整链验收（G5-13/G5-16）。
