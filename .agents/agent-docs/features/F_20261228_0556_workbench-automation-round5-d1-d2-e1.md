---
id: F_20261228_0556_workbench-automation-round5-d1-d2-e1
type: F
title: 应用助理浏览器自动化第五轮（D-1 来源资格与文件输入、D-2 受控导出、E-1 采购订单联合核对）实施与审查记录
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-28
designs: []
design_note: 本次实施对照 docs/workpal/应用助理/应用助理浏览器自动化与可信执行架构优化设计_2026-12-26.md 第 9、11.1～11.3、11.5、13.1、14、16 节，不属于 .agents/agent-docs/designs/ 正式编号 D 文档。
modules:
  - jiuwenswarm/genesis_workbench
  - jiuwenswarm/channels/web/frontend/src/i18n/locales
files:
  - jiuwenswarm/genesis_workbench/task_planning.py
  - jiuwenswarm/genesis_workbench/table_ingest.py
  - jiuwenswarm/genesis_workbench/automation_runner.py
  - jiuwenswarm/genesis_workbench/reconciliation.py
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - tests/unit_tests/genesis_workbench/test_source_eligibility_d1.py
  - tests/unit_tests/genesis_workbench/test_controlled_export_d2.py
  - tests/unit_tests/genesis_workbench/test_po_reconciliation_e1.py
---

# 应用助理浏览器自动化第五轮（D-1 → D-2 → E-1）实施与审查记录

## 1. 背景与实施范围

按《应用助理浏览器自动化与可信执行架构优化设计_2026-12-26.md》第 14.1.1 节第五轮规划，以“采购订单应付与实付差异”为贯穿场景，依序完成 **D-1（来源资格与文件输入）→ D-2（受控导出）→ E-1（采购订单联合核对）**，验收 **D01～D04、X12、E01～E06、E10～E11、E13、X08** 与第 13.1 节金额守恒及异常隔离，并完成 `/review-fix-rereview` 两轮闭环。

全部验证使用本机合成数据与隔离临时目录，零真实业务提交；未提前实施第六轮（D-3）或第七轮（E-2）。

## 2. 核心实现与设计决策

### 2.1 D-1 来源资格与文件输入（D01～D03、D04 输入部分）

- **来源资格先筛后排**：在 `task_planning.py` 新增纯函数 `resolve_source_candidates`，按 §9.1 最小候选字段先筛除不合格项（`PERMISSION_DENIED`、`SCOPE_MISMATCH`、`OBJECT_MISMATCH`、`DICTIONARY_SOURCE`、`STALE_SOURCE`、`PAGE_TAP_UNTRUSTED`、`POST_REPLAY_BLOCKED`、`OBSERVATION_ONLY_UNSUPPORTED`、`MISSING_REQUIRED_FIELDS`），再按 6 级优先级排序；无合格候选时返回 `action="clarify_or_stop"`（错误来源采集为 0）。
- **规划入口对齐**：`try_select_tab_source_deterministically` 与 `select_tab_source` 同步拦截 `scope_match=False`、`object_match=False`、字典源、`page_tap` 与未授权 `POST`；`select_tab_source` 在 `plan.full_scope=True` 且 `allow_all_pages=False` 时于调用模型前直接返回受限提示，不再静默降级 `all_pages=False`。
- **配方漂移隔离**：验证 `observed_recipes.py::match_live_api_for_recipe` 在字段漂移时返回精确缺失字段原因且不原位篡改旧配方对象。
- **原生表格文件输入**：`table_ingest.py::import_table` 保留原有 6 位置参数向后兼容，新增 `exclude_summary_rows` 与 `expected_total_rows`：保留前导零（字符串存储）、支持过滤显式合计行并计数 `summary_rows_excluded`、当实见行数小于 `expected_total_rows` 时标记 `truncated=True` 与 `coverage={status:'partial', reason:'EXPORT_TRUNCATED'}`，正常文件保持 `FILE_SCOPE_ONLY` 不自动认定等于系统全量。

### 2.2 D-2 受控导出与附件回执（D04 完整、X12）

- **宿主导出绑定与防重/防旧**：在 `table_ingest.py` 新增 `DownloadBinding`、`DownloadReceiptRegistry` 与 `bind_and_verify_export`：
  - 默认 `export_authorized=False`（失败关闭 -> `EXPORT_NOT_AUTHORIZED`，0 导入）；
  - 校验绑定 ID、防重复到达消费（`EXPORT_DUPLICATE_ARRIVAL`）、下载状态（`EXPORT_CANCELLED` / `EXPORT_FAILED` / `EXPORT_PENDING`）、页签与规范化 origin（`EXPORT_ORIGIN_MISMATCH`）、查询摘要（`EXPORT_QUERY_MISMATCH`）、文件 `mtime_ms < started_at_ms` 同名旧文件（`EXPORT_STALE_FILE`）、全量要求下的仅当前页导出（`EXPORT_CURRENT_PAGE_ONLY`）、受控路径与禁用后缀，以及截断行数检测（`EXPORT_TRUNCATED`）。
- **Runner 受控导出门禁**：`UnifiedAutomationRunner` 新增服务端 `authorized_export_steps`（默认空集合），受控 `browser.download` 仅认可服务端注册授权，杜绝流程 JSON 自声明绕过。
- **X12 附件回执**：`verify_upload_attachment_receipt` 仅在受控路径、非空文件、目标单号一致、非空服务端 `attachment_id` 且 `parse_status == "parsed"` 时确认；进度 100% 但解析失败（`ATTACHMENT_PARSE_FAILED`）或缺少 `attachment_id`（`ATTACHMENT_RECEIPT_MISSING`）严禁判完成。

### 2.3 E-1 采购订单联合核对（E01～E06、E10～E11、E13、X08）

- **口径槽位、跨月冻结与用户限制审计**：`reconciliation.py::resolve_purchase_diff_slots` 冻结已确认月份（跨月不重算），唯一绑定 0 追问，多候选仅问缺项并附“都不是，手动指定”，用户否决后保留已确认月份并递增 `spec_revision` 失效下游计算与预填；`verify_user_constraints` 逐项审计两来源、排除条件、全量范围、只填草稿与差异表交付物。
- **跨表键转换与精确十进制换算**：`normalize_join_keys` 支持白名单前缀剥离并保留前导零（`001` 与 `1` 严格分离），检出同侧碰撞与缺强制前缀；`convert_amount_exact` 采用 `Decimal` 精确换算（元/分/万元），超声明小数精度直接返回 `PRECISION_EXCEEDED`，严禁静默四舍五入。
- **联合核对与异常隔离**：`reconcile_purchase_payment_difference` 先校验双源覆盖态与采集时点（缺时间戳 `CAPTURE_TIME_MISSING`、超容差 `CAPTURE_TIME_DRIFT`），隔离未知状态码（E03）、非法金额/键、重复订单或付款 ID、碰撞与混币种；对合法付款按订单聚合后一对一核对，精确复现 §11.3 / §13.1 样例（应付 200.00、流水 155.00、匹配应付 180.00、匹配实付 150.00、确认差额 30.00，守恒无误，绝不输出 45.00），保留原始行引用，且仅确认差额 001 进入 `prefill_eligible_rows`（003、999 及所有全局异常项严禁进入预填）。

## 3. 国际化同步

在 `zh.json` 与 `en.json` 对称新增 12 个受限码（`EXPORT_NOT_AUTHORIZED`、`EXPORT_STALE_FILE`、`EXPORT_ORIGIN_MISMATCH`、`EXPORT_QUERY_MISMATCH`、`EXPORT_CANCELLED`、`EXPORT_CURRENT_PAGE_ONLY`、`EXPORT_TRUNCATED`、`EXPORT_DUPLICATE_ARRIVAL`、`ATTACHMENT_PARSE_FAILED`、`PRECISION_EXCEEDED`、`CAPTURE_TIME_DRIFT`、`CAPTURE_TIME_MISSING`），经 `npm run test:i18n-locales`（8/8）与 `npm run test:workbench-automation-admission`（5/5）验证零重复、双语对称。

## 4. `/review-fix-rereview` 审查闭环（2 轮收敛）

- **第 1 轮发现与修复（4 项）**：
  1. `[重要]` `automation_runner.py` 受控 `browser.download` 读取了 `step` 自身的 `export_authorized`，存在流程 JSON 自声明风险 → 改为仅认服务端 `UnifiedAutomationRunner.authorized_export_steps`（默认空集）。
  2. `[重要]` `table_ingest.py::bind_and_verify_export` 未规范化比对 `origin` 且未校验事件携带的 `query_digest` → 增加规范 origin 比较与 `EXPORT_QUERY_MISMATCH` 校验。
  3. `[重要]` `reconciliation.py::reconcile_purchase_payment_difference` 在缺采集时间戳时静默跳过容差校验、行内空 `currency` 静默回退默认币种且非法金额直接抛异常中断结构化输出 → 补充 `CAPTURE_TIME_MISSING`、显式空币种归入冲突、非法金额归入 `exceptions["invalid_amounts"]` 并阻断 `can_certify_full` 与 `prefill_eligible_rows`。
  4. `[次要]` `task_planning.py::resolve_source_candidates` 未拦截 `freshness in {"stale", "expired"}` → 增加 `STALE_SOURCE` 过滤。
- **第 2 轮最终全链路复审**：贯通来源资格 → 文件/导出绑定 → 采购订单联合对账与预填边界，无新实质问题，2 轮收敛。

## 5. 验证结果汇总

- **第五轮定向与核心回归**：`test_source_eligibility_d1.py` + `test_controlled_export_d2.py` + `test_po_reconciliation_e1.py` + `test_workbench_reconciliation.py` + `test_observed_recipes.py` + `test_automation_m5_dataset_heal.py` **30/30 PASS**。
- **上游扩展回归**：含 `test_workbench_datasets.py`、`test_workbench_multitab_phase1.py`、`test_workbench_crosstab_phase2.py`、`test_workbench_analytics_and_report.py`、`test_automation_c1_pagination.py` 共 **123/124 PASS**（唯一无关失败为 `test_session_storage.py::test_process_exit_releases_desktop_slot` 的 Windows `portalocker` 子进程句柄释放时序，未修改 `history_store.py`）。
- **前端与双语回归**：`test:i18n-locales`（8/8）+ `test:workbench-automation-admission`（5/5）共 **13/13 PASS**。

## 6. 暂缓项、残余风险与第六轮交接入口

- **默认关闭与重验条件**：自动导出触发（D-2）与桌面宿主实时下载监听接通在真实业务站获得明确授权前保持默认关闭（`authorized_export_steps` 默认空、`export_authorized=False`），E-1 核对使用已核验的合成输入与受控表格文件闭环。
- **第六轮（D-3）入口**：从设计文档第 10、14.1.1 节与本记录、`S_05_write_effect_recovery.md` 切入，实现失败证据规范化、共享任务预算与宿主防循环、以及受限模型/视觉局部恢复（验收 D05～D15、X13～X15，复跑 B/C 核心路径，确保正常分页零模型调用）。
