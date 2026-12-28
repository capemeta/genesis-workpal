---
id: F_20261228_0602_workbench-automation-round6-d3
type: F
title: 应用助理浏览器自动化第六轮（D-3 受控恢复：失败证据、共享预算、防循环与受限模型恢复）实施记录
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-28
designs: []
design_note: 本次实施对照 docs/workpal/应用助理/应用助理浏览器自动化与可信执行架构优化设计_2026-12-26.md 第 10、14、16 节，不属于 .agents/agent-docs/designs/ 正式编号 D 文档。
modules:
  - jiuwenswarm/genesis_workbench
  - jiuwenswarm/genesis_automation
  - jiuwenswarm/channels/web/frontend/src/i18n/locales
files:
  - jiuwenswarm/genesis_workbench/recovery_policy.py
  - jiuwenswarm/genesis_automation/mcp_executor.py
  - jiuwenswarm/genesis_workbench/automation_runner.py
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - tests/unit_tests/genesis_workbench/test_controlled_recovery_d3.py
---

# 应用助理浏览器自动化第六轮（D-3 受控恢复）实施记录

## 1. 背景与实施范围

按《应用助理浏览器自动化与可信执行架构优化设计_2026-12-26.md》第 14.1.1 节第六轮规划，完成 **D-3（受控恢复）**，覆盖失败证据规范化、共享任务预算与并发预占、宿主防循环与振荡检测、受限模型输出严格校验、视觉外发门禁、未决写入只回查、增量弹窗反馈对比、安全摘要裁剪以及 X13～X15 风险边界，并复跑 B 组、C 组核心与 A-3 未决恢复。

说明：本机工作区未包含外部参考仓库 Skyvern / Stagehand 源码克隆（已检查 `d:\Work\workspace\python\{skyvern,stagehand}` 与 `d:\Work\workspace\{skyvern,stagehand}` 均不存在），严格依据设计文档第 10.4 节提炼的适用机制（单点恢复决策、历史感知振荡检测、分类证据、受限二次观察与精确引用回填）直接落地，不引入外部运行时。

## 2. 核心实现

- **新增 [recovery_policy.py](../../../jiuwenswarm/genesis_workbench/recovery_policy.py)**：
  - `classify_failure_evidence`：按已派发写入 → 宿主策略 → 安全门禁（X13）→ 结构化 HTTP 状态 → 目标绑定/回执 → 净化文本的优先级归类。
  - `RecoveryBudget`：线程安全共享预算对象，临界区内原子预占且超时/非法输出/取消不退款；支持 `allocate_delegate` 跨进程预分配（默认 0）与可注入 `clock_fn` 验证休眠跨截止时间（X15）。
  - `ActionLoopGuard`：剥离随机 `ref` 与时间戳，连续无进展 3 次 hint / 5 次 block（`STAGNATION_LIMIT_REACHED`），A→B→A→B 振荡立即 block（`OSCILLATION_DETECTED`），正常连续推进 100 页 0 误杀、0 模型调用（D05/D08/D13）。
  - `choose_recovery`：严格遵循 §10.1 决策序；未知写仅 `verify_readonly`（权限丢失则 `ask_user`，0 自动重提，D09）；安全门禁与视觉外发受限均 0 截图且不静默换供应商（D07/X13）。
  - `validate_recovery_proposal`：严格 JSON 校验，拒绝非法动作、不存在 ID、过期代次、危险候选、错误期望、越界对象、过期 URL 引用、半截 JSON 与提示词注入（D06/D13/D14/X14），安全受理 `abstain`/`ask_user`。
  - `diff_incremental_feedback`：按 `(doc_id, frame_id, dialog_id, role, normalized_text)` 计数对比，新弹层相同报错不误去重（D14）。
  - `summarize_tool_payload_safely`：优先保真 `status/reason/scope/coverage/pending_count/failed_count`，剥离原始游标与敏感键（含 `coverage` 内部），严格区分 `preview_truncated` 与 `data_truncated`（D15）。
- **修复 [mcp_executor.py](../../../jiuwenswarm/genesis_automation/mcp_executor.py)**：提取 `_classify_mcp_error` 取代第 394 行脆弱子串判断，彻底解决 `#order401`、`login_time` 误判登录，精准区分真实 HTTP 401（`auth_expired`）、真实 HTTP 403（`permission_denied`）与断线（`transport_disconnected`）（D11）。
- **加固 [automation_runner.py](../../../jiuwenswarm/genesis_workbench/automation_runner.py)**：`resolve_heal` 补齐运行已取消（`WORKBENCH_RUN_ABORTED`）与自愈建议过期（`WORKBENCH_HEAL_EXPIRED`）拒绝（D10）；`build_run_receipt` 改为按运行态真实输出 `llm_calls`。
- **双语同步**：在 `zh.json` / `en.json` 对称新增 6 个 D-3 受限码（`STAGNATION_LIMIT_REACHED`、`OSCILLATION_DETECTED`、`RECOVERY_BUDGET_EXHAUSTED`、`SECURITY_GATE_HUMAN_REQUIRED`、`VISION_EGRESS_DENIED`、`RECOVERY_PROPOSAL_REJECTED`）。

## 3. 验证与回归结果

- **D-3 定向验收（D05～D15、X13～X15）**：`test_controlled_recovery_d3.py` **11/11 PASS**。
- **Python 回归（A-3 未决恢复 + B-2 导航 + C-1 分页 + 导航引擎 + Phase3 委派与外发交集）**：**98/98 PASS**（合并运行 109/109 全部通过）。
- **B 组与 C 组真实 Chromium 核心回归**：`workbench_automation_b1/b2/b3` + `c1/c2/c3` **10/10 PASS**。
- **前端与双语回归**：`test:i18n-locales`（8/8）+ `test:workbench-automation-admission`（5/5）共 **13/13 PASS**。

## 4. 残余风险与第七轮（E-2）交接入口

- 视觉与 LLM 局部恢复的真实线上端点调用仍受应用外发策略与宿主显式开关控制，默认确定性路径保持零模型调用。
- **第七轮（E-2）入口**：从设计文档第 11.4～11.5、13.1、14.1.1、16.2 节与本记录、`S_05_write_effect_recovery.md` 切入，把 E-1 已核实的差额结果（仅合法 001，排除 003 与 999）预填到 OA 草稿，执行字段回读与人工复核，验收 **E07～E09、E12、E14、X16** 并回归 D01～D15、E01～E14、X08、X12～X16 及第 13.1 节完整业务链。
