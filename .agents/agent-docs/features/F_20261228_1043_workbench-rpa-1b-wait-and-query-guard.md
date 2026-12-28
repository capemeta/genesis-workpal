---
id: F_20261228_1043_workbench-rpa-1b-wait-and-query-guard
type: F
title: 应用助理操作核验第 1B 轮（等待状态谓词拆分与旧查询误用防护）实施记录
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-28
designs: []
design_note: 对照 docs/workpal/应用助理/应用助理操作结果核验与局部恢复优化设计_2026-12-28.md 第 3.6、7.1、7.3～7.4 节与分批交接文档第 1B 轮。
modules:
  - jiuwenswarm/channels/desktop/electron
  - jiuwenswarm/genesis_workbench
files:
  - jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs
  - jiuwenswarm/genesis_workbench/observed_recipes.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - tests/electron/workbench_wait_states_1b.test.cjs
  - tests/unit_tests/genesis_workbench/test_1b_wait_and_recipe_freshness.py
---

# 应用助理操作核验第 1B 轮实施记录

## 1. 范围与外部参考借鉴

覆盖验收编号 **G1-04、G1-15、G1-20、G4-05、G4-10**（贯穿场景 7、8）：
- 借鉴 Stagehand `waitForSelector.ts:66` (`checkState`) 拆分 `visible`/`hidden`/`detached` 谓词，保留 WorkPal 对 `hidden` 兼容已移除但父范围丢失绝不通过的契约；
- 借鉴 Stagehand `cacheService.ts:94/159/222` 作用域变化即清旧缓存原则，消除常用任务普通运行与助理代调两入口的旧候选回退与全量权限静默降级。

## 2. 核心实现

- **[workbench_automation_dom.cjs](../../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs)**：新增 `isElementTrulyHidden`，拆分 `browser.wait_for` 的 `visible` / `hidden` / `detached` 判定（`display:none` 仍连接满足 `hidden` 但不满足 `detached`；父范围丢失返 `scope_missing` 绝不通过）；支持 `actionCorrelationId` + `trackContainerStrategies` 隔离世界节点跟踪，弹窗改名仍可见不误判已关闭，跨文档重载返 `instance_unknown`。
- **[observed_recipes.py](../../../jiuwenswarm/genesis_workbench/observed_recipes.py)**：`match_live_api_for_recipe` 移除旧非空优先权重，按最新 `seq` 选择，缺可信零条证据时返 `query_result_unverified` 绝不回退旧非空请求；新增 `select_fresh_recipe_api_after_navigation` 与 `check_recipe_execution_permissions` 供两入口共用。
- **[runtime_bridge.py](../../../jiuwenswarm/genesis_workbench/runtime_bridge.py)**：助理代调删除 `live_apis2 or live_apis`，调用前重查 `ai_callable` 与 `full_scope` 分页权限（撤权返 403，缺权限返 `FULL_SCOPE_PERMISSION_REQUIRED`，禁止降级当前页）；普通运行 `since_seq > 0` 失败或空列表不再回退 `prof_apis`。

## 3. 验证结果

- **Electron / Chromium**：`workbench_wait_states_1b.test.cjs` + `workbench_automation_m5.test.cjs` + `target_mcp_wrapper_policy.test.cjs` → **32/32 PASS**。
- **Python**：`test_1b_wait_and_recipe_freshness.py` + `test_observed_recipes.py` + `test_source_eligibility_d1.py` → **16/16 PASS**。
