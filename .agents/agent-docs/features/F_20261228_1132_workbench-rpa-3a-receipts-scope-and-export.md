---
id: F_20261228_1132_workbench-rpa-3a-receipts-scope-and-export
type: F
title: 应用助理操作核验第 3A 轮（操作回执、字段限域提取与无损导出）实施记录
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-28
designs: []
design_note: 对照 docs/workpal/应用助理/应用助理操作结果核验与局部恢复优化设计_2026-12-28.md 第 3.1～3.3、3.5、5.4、9.3 节与分批交接文档第 3A 轮。
modules:
  - jiuwenswarm/genesis_workbench
  - jiuwenswarm/channels/desktop/electron
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench
files:
  - jiuwenswarm/genesis_workbench/extraction_contract.py
  - jiuwenswarm/genesis_workbench/automation_flow.py
  - jiuwenswarm/genesis_workbench/automation_runner.py
  - jiuwenswarm/genesis_workbench/automation_dataset.py
  - jiuwenswarm/genesis_workbench/jsonl_integrity.py
  - jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/AutomationBatchModal.tsx
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - tests/electron/workbench_extract_scope_3a.test.cjs
  - tests/unit_tests/genesis_workbench/test_3a_receipts_scope_and_export.py
---

# 应用助理操作核验第 3A 轮实施记录

## 1. 范围与外部参考借鉴

覆盖验收编号 **G1-01～03、05～06、10～14、18～19、21**（贯穿场景 1、4、5）：
- 借鉴 `MiniSkydive/src/skydive_agent/agent/runtime.py:479`（`_capture_post_action_frame`）动作与观察严格先后关联思想（通过 `actionCorrelationId` 拦截陈旧回执），严禁照搬截图/画面采集；
- 借鉴 `open-skydive/src/openskydive/decide/structured.py:53`（`answers`）与 `tests/test_decide_malformed.py:46/62/67` 对返回键集合互斥与完备分区的本地强校验，不引入外部决策模型；
- 借鉴 `skyvern/.../runResultFields.ts:24/143/172`（`ResultFieldReading`）区分真实值（`"0"`、`0`、`"false"`、`""`）与结构化缺失原因（`missing` / `ambiguous` / `scope_missing` / `not_a_number` / `redacted` / `restricted` / `truncated`）。

## 2. 核心实现

- **[extraction_contract.py](../../../jiuwenswarm/genesis_workbench/extraction_contract.py)**（新增独立契约模块）：提供 `StepObservation`、`FieldReading`、`classify_field_reading`、`resolve_target_scope_payload`、`build_extract_fields_payload`、`validate_extract_receipt` 与 `disambiguate_export_headers`。
- **[workbench_automation_dom.cjs](../../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs)**：
  - `browser.wait_for` 对 `until="network_idle"` 立即失败关闭返回 `network_idle_unverifiable`（不再 400 ms 休眠假成功，G1-05）；
  - `data.extract_fields` 按字段独立解析并缓存 `field.scope`（`withinRow` / `withinStrategies` / `withinStrategiesChain` / `unboundScope`），缺失或歧义作用域仅报该字段 `scope_missing`/`scope_ambiguous`，绝不回退 `document`（G1-19）；严格返回互斥分区的 `extracted`、`missing`、`missingReasons`、只读派发标记与回显 `actionCorrelationId`。
- **[automation_flow.py](../../../jiuwenswarm/genesis_workbench/automation_flow.py)**：`insert_extract_fields` 拒绝 >20 字段（禁止静默截断，保留旧合法定义 ≤30 上限）、拒绝步内/跨步重复别名、拒绝非法/矛盾 `required_aliases`、将每项 `required` 转换为对应生成别名的 `required_aliases` 并在 `_build_lock` / `require.checks` 锁定 `extract_required_aliases`；新增分步标题表 `catalog.extract_step_labels` 避免覆盖早先步骤标题。
- **[automation_runner.py](../../../jiuwenswarm/genesis_workbench/automation_runner.py)**：单步与整跑共用 `build_extract_fields_payload` 与 `validate_extract_receipt`；进入 `data.extract_fields` 前立即失效本步旧变量（零跨行泄漏，G1-06）；异常协议回执零写盘、零发布变量、零自愈卡（G1-13）；单缺必需字段自愈继承该字段自身作用域（`resolve_target_scope_payload`，不跨行生成候选，G1-19）；先 `flush + fsync` 落盘 v2 抽取记录再发布变量；当前页纯只读表格遍历纳入 `is_strictly_readonly_flow`。
- **[jsonl_integrity.py](../../../jiuwenswarm/genesis_workbench/jsonl_integrity.py)** & **[automation_dataset.py](../../../jiuwenswarm/genesis_workbench/automation_dataset.py)**：先升级读取端与导出端支持 v1 旧格式 + v2 按 `(step_id, alias)` 索引格式（拒未知未来版本、v1/v2 混合分表导出不合并）；`export_extracted_xlsx` 与 `disambiguate_export_headers` 保证同名「状态」按来源消歧、避让元数据列与 48 字符截断冲突、公式前缀转义后再次校验唯一，并独立输出「缺失与异常说明」工作表（G1-11/14/18）。
- **[AutomationBatchModal.tsx](../../../jiuwenswarm/channels/web/frontend/src/genesis/workbench/AutomationBatchModal.tsx)** + **[zh.json](../../../jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json)** / **[en.json](../../../jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json)**：`InsertExtractModal` 增加「必须匹配该字段」选项（默认关闭）及对称中英文案（G1-21）。

## 3. 验证与 `/review-fix-rereview` 结果

- 真实 Chromium 验收：`node --test tests/electron/workbench_extract_scope_3a.test.cjs tests/electron/workbench_wait_states_1b.test.cjs tests/electron/workbench_automation_b1.test.cjs tests/electron/workbench_automation_m5.test.cjs` → **10/10 PASSED**。
- Python 验收与跨轮回归：`pytest` 覆盖 `test_3a_receipts_scope_and_export.py`、`test_automation_m5_dataset_heal.py`、`test_automation_a3.py`、`test_automation_pagination_failures.py`、`test_1b`～`test_2c` → **78/78 PASSED**。
- 前端与双语测试：`npm run test:workbench-automation-admission`（7/7）+ `npm run test:i18n-locales`（8/8）→ **15/15 PASSED**。
- `/review-fix-rereview`（2 轮收敛）：第 1 轮修复了单缺必需字段触发自愈未继承字段行作用域（G1-19）及删除步骤未清理 `extract_step_labels`；第 2 轮修复了当前页纯只读 `table.for_each_row` 误写 `dispatching` WAL 账本破坏 G5-17 边界及 `max_heals_per_run = 0` 被 `or 3` 吞掉的显式零缺陷，并完成全量复测与全链路复审。
- 留待后续轮次：3B 可达性/防循环/有限重读；3C 真实自愈卡签发与确认（贯穿场景 1 完整闭环）。
