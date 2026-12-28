---
id: F_20261228_1228_workbench-rpa-4a-query-generation-and-recipe-v2
type: F
title: 应用助理操作核验第 4A 轮（查询代次、常用任务 v2 与交付边界）实施记录
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-28
designs: []
design_note: 对照 docs/workpal/应用助理/应用助理操作结果核验与局部恢复优化设计_2026-12-28.md 第 7.1～7.4 节与分批交接文档第 4A 轮。
modules:
  - jiuwenswarm/genesis_workbench
  - jiuwenswarm/channels/desktop/electron
files:
  - jiuwenswarm/genesis_workbench/recipe_freshness.py
  - jiuwenswarm/genesis_workbench/observed_recipes.py
  - jiuwenswarm/genesis_workbench/task_planning.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs
  - tests/electron/workbench_query_gen_4a.test.cjs
  - tests/unit_tests/genesis_workbench/test_4a_query_generation_and_recipe_v2.py
  - tests/unit_tests/genesis_workbench/test_1b_wait_and_recipe_freshness.py
---

# 应用助理操作核验第 4A 轮实施记录

## 1. 范围与外部参考借鉴

本轮覆盖设计矩阵 `G4-01～12`（其中 `G4-06` 的跨轮选列消费于 4B 闭环复验）与贯穿场景 4、8、13、14。编码前逐项打开以下外部参考源码：

| 外部参考位置 | 核心符号 | 借鉴点 | 明确不照搬的行为 |
| --- | --- | --- | --- |
| `skyvern/skyvern/forge/sdk/cache/extraction_cache.py:223, 481` | `_canonical_url` / `compute_cache_key` | 保留 SPA Hash 业务路由；区分空值与裸参数、保留重复键顺序、仅对非空跟踪 nonce 脱敏 | 不引入外部数据缓存服务，不保存业务数据或原始筛选明文，只做结构摘要比对 |
| `skyvern/tests/unit/test_extraction_cache.py:37, 75, 194, 204` | `test_canonical_url_normalization_matrix` | 覆盖 `None`/空串、裸标志与空值、nonce 空与非空、不同 Hash 路由区分矩阵 | 不将普通页面内容或模型参数当作查询代次凭据 |
| `stagehand/packages/extension/services/cacheService.ts:94, 159, 222` | `shouldBypassCacheForLocatorScope` / `withCache` | 作用域变化或约束不匹配时绕过旧复用路径 | 不以弱命中回退到外部缓存，不因命中失败追加未授权模型调用 |
| `stagehand/packages/extension/services/actService.ts:123` | `actService` 缓存绕过条件 | 将作用域校验前置在执行路径之前 | 不自动重放未知请求或跨查询代次抓取 |

## 2. 核心实现变更

1. **宿主请求发起代次与范围归属（`target_mcp_wrapper.cjs`）**：
   - `createNetworkRingCollector` 在 `page.on('request')` 阶段分配单调 `startSeq`、计算规范化 `queryScopeDigest` / `sortSignature` / `pagePosition` 并维护 `queryGeneration`（同查询翻页保持不变，切换筛选、排序或主框架导航推进代次）。
   - `page.on('response')` 继承发起时记录，标记 `initiationVerified`（缺失发起记录置 `false`，绝不按返回时页面补造范围）与 `verifiedEmpty`（仅 `200`、合法列表、`itemCount === 0 && totalCount === 0 && !truncated` 时置真）。
   - `captureApiDataset` 支持 `expected_document_generation`、`expected_query_generation`、`expected_query_scope_digest` 实时复核，失配或未核实发起即返 `WORKBENCH_QUERY_SCOPE_CHANGED`。
2. **Hash 业务路由、统一纯选择与字段对齐隔离（新增 `recipe_freshness.py`、`task_planning.py`、`runtime_bridge.py`）**：
   - `normalize_page_route` 与 `page_route_matches_recipe` 将页面路由规范化与 API 路径规范化分离：区分 `#/orders` 与 `#/refunds`、忽略 `#section-top` 普通锚点、拒绝未知 Hash（`unknown_hash_route`），并在保存模板中将动态数字/UUID 段模板化为 `{id}` 同时运行时仍区分具体对象。
   - `select_live_api_for_recipe` 成为普通运行与助理代调共享的单一纯选择函数：先核权限与路由，再按 `(queryGeneration, startSeq, seq)` 选优（旧查询慢返回即使 `seq` 更大也不覆盖新查询），独立返回 `verified_empty`（绝不回读旧 20 条，不伪造统计/Excel 交付）、`scope_unverified`、`stale`、`schema_drift`、`ambiguous_field`、`permission_denied`；普通运行在模型重绑定前分流归属/新鲜度/可信空结果失败，零新增模型调用。
   - `task_planning.py::api_catalog` 仅透传来自可信 CDP 宿主的查询代次字段，剥离 `page_tap` 伪造字段；`runtime_bridge.py::_merge_profile_api_alignments` 改为严格按 `reqId`（及代次）合并，禁止按 `(method, urlPath)` 串用其他查询的截断或非标量标记。
3. **v1/v2 双阶段存储保护与并发替换（`observed_recipes.py`）**：
   - `ObservedRecipeStore._read_all_for_write_unlocked` 保护全部写者（`save`、`mark_run`、`set_ai_callable`、`delete`）：锁内读到未知版本或不可校验条目一律拒绝整库写回（`409 WORKBENCH_RECIPE_STORE_UNSUPPORTED_VERSION`），原文件字节不变。
   - 支持 v2 字段（`target_route_template`、`scope_mode`、`fixed_scope_filters`）并纳入签名摘要，同时 100% 保持既有 v1 摘要兼容；替换操作支持 `expected_digest` 乐观锁（冲突返 `409 WORKBENCH_RECIPE_CONFLICT`）。

## 3. 验证记录

| 套件 | 命令 | 结果 |
| --- | --- | --- |
| Node 宿主 4A 查询代次与既有策略全套 | `node --test tests/electron/workbench_query_gen_4a.test.cjs tests/electron/target_mcp_wrapper_policy.test.cjs` | **27/27 PASS** |
| Python 4A 专项 + `test_observed_recipes.py` + 1B 回归 | `.venv\Scripts\python.exe -m pytest tests\unit_tests\genesis_workbench\test_4a_query_generation_and_recipe_v2.py tests\unit_tests\genesis_workbench\test_observed_recipes.py tests\unit_tests\genesis_workbench\test_1b_wait_and_recipe_freshness.py -q --no-cov` | **15/15 PASS** |

## 4. 遗留与后续入口

- `G4-06` 的跨轮澄清选列消费在下一轮 **4B（单字段澄清与长历史恢复）** 闭环验证。
