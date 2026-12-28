---
id: F_20261228_1150_workbench-rpa-3b-reachability-loop-and-recovery
type: F
title: 应用助理操作核验第 3B 轮（多点命中遮罩、失败分流与共享预算）实施记录
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-28
designs: []
design_note: 对照 docs/workpal/应用助理/应用助理操作结果核验与局部恢复优化设计_2026-12-28.md 第 3.7、4.1～4.4 节与分批交接文档第 3B 轮。
modules:
  - jiuwenswarm/genesis_workbench
  - jiuwenswarm/channels/desktop/electron
files:
  - jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs
  - jiuwenswarm/genesis_workbench/recovery_policy.py
  - jiuwenswarm/genesis_workbench/browser_pool.py
  - jiuwenswarm/genesis_workbench/automation_runner.py
  - tests/electron/workbench_hit_mask_3b.test.cjs
  - tests/unit_tests/genesis_workbench/test_3b_reachability_loop_and_recovery.py
  - tests/unit_tests/genesis_workbench/test_automation_m5_dataset_heal.py
---

# 应用助理操作核验第 3B 轮实施记录

## 1. 范围与外部参考借鉴

本轮覆盖设计矩阵 `G1-07～09、16～17`、`G2-01～04、10～11、18～19、30`（共享预算与跨并发竞争部分）。编码前逐项打开以下外部参考源码：

| 外部参考位置 | 核心符号 | 借鉴点 | 明确不照搬的行为 |
| --- | --- | --- | --- |
| `MiniSkydive/src/skydive_agent/agent/runtime.py:1011` | `_detect_cycle` | 在最近操作签名序列中检测周期 $k=1,2,3$ 的循环模式 | 不由模型自动绕开阻断，不脱离业务对象与查询范围做全局混算 |
| `open-skydive/src/openskydive/brain/loop.py:922, 1002, 1073` | `_repeats` / `_after_repeat` / `_settle` | 首次命中短周期循环先给收敛提示、再次复发直接硬停；状态变更后清零计数 | 不调用决策模型改写动作，不把普通页面滚动视作业务状态变化 |
| `stagehand/packages/extension/dom/locatorScripts/scripts.ts:112` | `findClickablePoint` | 多点裁剪片段 + `elementsFromPoint` 分层可达性检测，兼容折行/子节点 | **拒绝**全部点受阻后退回中心点强点的兜底；仅跳过宿主登记的可信遮罩节点引用与代次 |
| `stagehand/packages/extension/understudy/progress.ts:11, 32, 41` | `Progress.remainingMs` / `throwIfStopped` / `onLateResult` | 剩余时限沿步骤阶段透传、异步返回前复核停止条件、迟到回执隔离清理 | 不跨进程持久化单调时钟，只持久化已用计数并按本进程单调时钟重建时限 |
| `skyvern/skyvern/webeye/actions/handler.py:4590, 12053` | `_is_dropdown_surrogate_blocker` | 识别隐藏原生控件与替代下拉组件关联，校验选项可达性 | 不凭空间重叠自动改选其他控件，展开后若选项受阻不重放展开点击 |

## 2. 核心实现变更

1. **宿主多点命中检测与可信双层遮罩（`workbench_automation_dom.cjs`）**：
   - `setExecutionMaskDom` 在隔离世界登记 `globalThis.__workpalTrustedMask = { node, generation }`（`mode='off'` 时清理），仅凭节点对象引用与代次严格识别，拒绝同 ID 或同样式伪造遮罩。
   - 新增 `resolveEventTarget`、`isTransientLoadingBlocker`、`probeClickableHitTest`：在 `actionWaitMs` 预算内对短暂业务加载层等待并重定位，对业务弹窗/伪造遮罩/全裁剪目标立即停止并返回 `observed.dispatch = 'not_dispatched'`；点击、自定义下拉选项展开前均执行可达性校验，并显式区分 `dispatched` 与 `not_dispatched`。
2. **D-3 失败分类、共享预算与短周期防循环（`recovery_policy.py`、`browser_pool.py`）**：
   - 补齐 Electron DOM 短码映射（`not_found` → `ELEMENT_NOT_FOUND`、`ambiguous` → `TARGET_AMBIGUOUS`、`occluded`/`clipped_or_offscreen` → `occluded`、`scope_missing`/`precondition_changed`/`ownership_lost` → `source_changed`、`mask_interrupted` → `budget_or_cancelled`）。
   - `RecoveryBudget` 新增 `create_shared_child`（与父预算共享底层配额且仅可收紧）、`export_usage`/`restore_usage`（跨重启持久化已用计数不刷新额度）及严格 `retry_after_s` 校验。
   - `ActionLoopGuard` 与 `browser_pool.py` 扩展周期 3（ABC）检测（先提示后阻断）并按 `(business_object, query_digest)` 隔离不同对象与查询范围。
3. **Runner 失败接线与未决写入压制自愈（`automation_runner.py`）**：
   - `UnifiedAutomationRunner` 在独立运行中构造 `RecoveryBudget(max_model_calls=0, max_vision_calls=0, max_readonly_retries=2)` 并与可选 `parent_budget` 共享，已用计数持久化至 `recovery_budget_used`。
   - `translate_step_error` 接入 `classify_failure_evidence` 与 `choose_recovery`，保留原始短码与派发事实；缺失 `dispatch` 字段的潜在写入按 `write_unknown` 保守阻断。
   - `decide_run_status`、`build_run_receipt`、`maybe_trigger_heal` 在存在未决写入（`unknown_outcome` 或悬空 `dispatching`）时统一压制 `waiting_heal` 与可消费 `active_heal`。

## 3. 验证记录

| 套件 | 命令 | 结果 |
| --- | --- | --- |
| Chromium 真实宿主多点命中、双层遮罩与回归（3B + B1 + M5） | `node --test tests/electron/workbench_hit_mask_3b.test.cjs tests/electron/workbench_automation_b1.test.cjs tests/electron/workbench_automation_m5.test.cjs` | **9/9 PASS** |
| Python 3B 专项 + D-3 / E2E / 3A / M5 回归 | `.venv\Scripts\python.exe -m pytest tests\unit_tests\genesis_workbench\test_3b_reachability_loop_and_recovery.py tests\unit_tests\genesis_workbench\test_controlled_recovery_d3.py tests\unit_tests\genesis_workbench\test_runtime_wirings_e2e.py tests\unit_tests\genesis_workbench\test_3a_receipts_scope_and_export.py tests\unit_tests\genesis_workbench\test_automation_m5_dataset_heal.py -q --no-cov` | **41/41 PASS** |

## 4. 遗留与后续入口

- `G2-30` 中另存草稿冲突与运行锁解耦、以及 `G2-05～09、12～13、26` 留待 **3C（候选确认、另存与继续）** 闭环验证。
