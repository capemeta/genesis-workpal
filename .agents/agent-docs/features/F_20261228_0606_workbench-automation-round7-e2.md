---
id: F_20261228_0606_workbench-automation-round7-e2
type: F
title: 应用助理浏览器自动化第七轮（E-2 跨系统预填与复核及第 1～7 轮全链收口）实施记录
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-28
designs: []
design_note: 本次实施对照 docs/workpal/应用助理/应用助理浏览器自动化与可信执行架构优化设计_2026-12-26.md 第 11.4～11.5、13.1、14、16 节，不属于 .agents/agent-docs/designs/ 正式编号 D 文档。
modules:
  - jiuwenswarm/genesis_workbench
  - jiuwenswarm/channels/web/frontend/src/i18n/locales
files:
  - jiuwenswarm/genesis_workbench/resume_ticket.py
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - tests/unit_tests/genesis_workbench/test_cross_system_prefill_e2.py
---

# 应用助理浏览器自动化第七轮（E-2 跨系统预填与复核）实施记录

## 1. 背景与实施范围

按《应用助理浏览器自动化与可信执行架构优化设计_2026-12-26.md》第 14.1.1 节第七轮规划，完成 **E-2（跨系统预填与复核）**，将 E-1 已核对的采购订单差异项（§13.1 样例：仅订单 001 差额 30.00 元，严格排除未匹配 003 与孤立 999）转化为逐字段可追溯的 OA 草稿预填计划并执行回读复核，验收 **E07～E09、E12、E14、X16**，并回归 **D01～D15、E01～E14、X08、X12～X16** 与第 13.1 节完整业务链。至此第 1～7 轮核心工作包全部落地并验证闭环。

## 2. 核心实现

- **[resume_ticket.py](../../../jiuwenswarm/genesis_workbench/resume_ticket.py)**：
  - `build_oa_draft_prefill_plan`：前置校验所有来源均属于授权应用集（`WORKBENCH_SOURCE_NOT_AUTHORIZED`，E07）、复用 `check_cross_app_write_boundary` 阻止企业数据流入个人应用、校验上游 E-1 `can_certify_full=True`、仅接收 `prefill_eligible_rows`（异常项与未匹配项计入 `excluded_review_count` 严禁进入预填）、逐字段保留来源数据集/原始行追溯/转换规则/目标应用与文档代次/编辑前后值与 `pending_review` 状态；默认 `user_action_cap="draft_only"` 且 `submit_authorized=False`（正式提交次数恒为 0）。
  - `execute_oa_draft_prefill`：
    - 窗口失焦或视口/DPI 变更立即以 `COORDINATE_CONTEXT_INVALIDATED` 作废旧坐标（X16）；
    - `fill_guard` 或 `doc_generation` 变化立即以 `FORM_CONTEXT_REBUILT` 阻断（E08）；
    - 恢复前先读实时值，对已被用户手工修改的字段标记 `skipped_user_modified` 绝不覆盖（E08）；同名控件歧义阻断 `AMBIGUOUS_FORM_FIELD`；
    - Canvas/远程桌面等无回读控件仅出 `manual_region_hint`（0 派发，X16）；
    - 部门联动复核父字段已确认实体编码、拒绝晚到过期查询（`STALE_CASCADE_RESULT`）、拦截同名异 ID（`AMBIGUOUS_PERSON_ID`）、检出刷新后回滚（`CASCADE_VALUE_ROLLBACK`，E12）；
    - 特殊控件防御：截断远程下拉拒盲选（`REMOTE_DROPDOWN_INCOMPLETE`）、空多选搜索框禁发多余清空、日期日月歧义阻断（`DATE_FORMAT_AMBIGUOUS`）、月末自动修正回读拦截（`DATE_AUTO_CORRECTED`）、表格行内编辑换行即停（`INLINE_EDIT_ROW_CHANGED`，E14）；
    - 默认未提交摘要准确展示「已预填 1 条，未提交。另有 2 条记录需要核对。」且绝不出现「已创建单据」；授权提交若响应超时转 `unknown_outcome + verify_readonly` 绝不重发（E09）。
- **双语资源同步**：在 `zh.json` / `en.json` 对称新增 10 个 E-2 受限码，经 `npm run test:i18n-locales` 与 `npm run test:workbench-automation-admission` 验证零重复、结构对称。

## 3. 验证与全链回归结果

- **E-2 + D01～D15 + E01～E14 + X08 + X12～X16 + A/B/C 核心回归**：`test_cross_system_prefill_e2.py`、`test_po_reconciliation_e1.py`、`test_source_eligibility_d1.py`、`test_controlled_export_d2.py`、`test_controlled_recovery_d3.py`、`test_workbench_crosstab_phase2.py`、`test_workbench_delegation_phase3.py`、`test_automation_a3.py`、`test_automation_a6_consistency.py`、`test_automation_c1_pagination.py`、`test_navigation_b2.py` 共 **86/86 PASS**。
- **前端 4 组测试**：`test:i18n-locales`（8/8）、`test:workbench-automation-admission`（5/5）、`test:workbench-ux-helpers`（17/17）、`test:workbench-diagnostics`（5/5），共 **35/35 PASS**。

## 4. 后续可选演进与生产放行条件

- **F-1（可选经验复用与版本控制）**：按设计文档第 12、14.1.1 节，待真实生产站点稳定运行并出现重复可修复故障后随对应版本实施（验收 F01～F07）。
- **生产真实业务放行前提**：所有高风险能力（普通 MCP 交互分页/增量滚动、受控自动导出、OA 正式提交、以及生产批写）默认保持失败关闭；上线前须按具体业务系统注册受信只读 `WriteContract`、分页/导出契约并完成真实客户站点端到端核验。
