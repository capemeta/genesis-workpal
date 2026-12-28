---
id: F_20261228_1315_workbench-rpa-task-d-controlled-download
type: F
title: 应用助理操作核验独立任务 D（受控下载生命周期、防迟到串单与 4A 查询口径绑定）实施记录
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-28
designs: []
design_note: 对照 docs/workpal/应用助理/应用助理操作结果核验与局部恢复优化设计_2026-12-28.md 第 5.7、4.4、7.3 节与分批交接文档独立任务 D。
modules:
  - jiuwenswarm/genesis_workbench
  - jiuwenswarm/channels/desktop/electron
files:
  - jiuwenswarm/channels/desktop/electron/workbench_views.cjs
  - jiuwenswarm/channels/desktop/electron/main.cjs
  - jiuwenswarm/genesis_workbench/table_ingest.py
  - jiuwenswarm/genesis_workbench/automation_runner.py
  - tests/electron/workbench_controlled_download_d.test.cjs
  - tests/unit_tests/genesis_workbench/test_task_d_controlled_download.py
---

# 应用助理操作核验独立任务 D 实施记录

## 1. 范围、授权边界与外部参考借鉴

本轮覆盖独立任务 D「受控下载的独立验收」（设计矩阵 `G2-20～21`、贯穿场景第 9 项），依赖 3B（取消隔离）与 4A（查询代次与口径）。

- **生产授权核查结论**：核查全仓 `authorized_export_steps`，当前 `UnifiedAutomationRunner.authorized_export_steps` 默认为空集（`set()`），生产源码尚未配置自动填充的授权提供方或撤销配置源。按方案约束**严格保留默认拒绝策略**，未放宽任何默认允许列表、未拿真实业务导出测试；仅完成并验收隔离夹具可覆盖的通用受控下载生命周期、恢复与 4A 衔接逻辑，生产授权接入保持单列为未验证外部前提。
- **外部参考源码（编码前逐项打开核对）**：

| 外部参考位置 | 核心符号 | 借鉴点 | 明确不照搬的行为 |
| --- | --- | --- | --- |
| `skyvern/skyvern/webeye/native_downloads.py:28, 62, 111` | `NativeDownloadAttempt` / `NativeDownloads` | 单次尝试绑定生命周期、`closed` 后拒收迟到事件、新尝试自动结束旧尝试以防串单 | 不做全局常驻下载监听或按下载目录扫描认领，严格按 Electron 租约内 `bindingId` 显式接管 |
| `skyvern/skyvern/forge/sdk/services/file_download_utils.py:5` | `publish_unique_download` | 先落临时位置、通过后以不覆盖方式（序号后缀）发布并保留同名原件 | 不假定所有系统与共享卷均支持 `os.link`，补充 `O_CREAT \| O_EXCL` 原子复制 + `fsync` 跨设备回退 |
| `skyvern/tests/unit/test_download_artifact_claim_dedupe.py:103, 163` | 重复到达与消费去重测试 | 校验同一下载/绑定最多入库一次，不误吞不同内容的新下载 | 仅按服务端受控绑定 ID + `download_id` 持久化去重，不做按目录自动认领 |
| `skyvern/tests/unit/test_download_upload_readiness.py:34, 59` | 等待中消失与完成就绪测试 | 覆盖等待期间临时文件消失及最终名称就绪边界 | 禁止用“文件存在即完成”推定成功，强制核对 `done` 终态与字节数一致性 |

## 2. 核心实现

1. **Electron 宿主受控下载尝试生命周期与迟到隔离（`workbench_views.cjs`、`main.cjs`）**：
   - 新增 `closeControlledDownloadAttempt(entry, reason)` 与受租约保护的 `/automation/download-close`（`closeControlledDownload`），在超时、取消、新绑定覆盖（`superseded`）、页签导航（`tab_navigated`）、页签关闭（`tab_closed`）及租约释放（`lease_released`）时立即关闭尝试并取消在途 `item`。
   - `recordDownload` 将受控下载暂存到 `<allowedDir>/.staging/<bindingId>_<safeName>`，记录 `phase`（`awaiting_event` / `downloading` / `terminal`）与可选 `query_generation`；已关闭/已消费尝试的迟到 `will-download` 直接取消且不串单，迟到 `done` 回调因闭包检测 `cd.closed || cd.consumed` 绝不污染新旧回执。
   - `consumeControlledDownload` 区分 `EXPORT_PENDING`（含 `phase`、`downloadCaptured`）、`EXPORT_ATTEMPT_CLOSED`、`EXPORT_CANCELLED` 与 `EXPORT_DUPLICATE_ARRIVAL`。
2. **先校验入库、后无覆盖发布与跨重启持久化去重（`table_ingest.py`）**：
   - 新增跨平台 `publish_unique_download`（优先 `os.link`，跨卷/SMB/NFS 自动回退 `O_CREAT | O_EXCL` 独占写入 + `fsync` + 删除临时件），同名旧文件原样保留。
   - `DownloadReceiptRegistry` 支持可选 `storage_path` 原子落盘与重启重读，损坏记录 fail-closed 抛 `EXPORT_RECEIPT_CORRUPTED`。
   - `bind_and_verify_export` 细分全部终态：`cancelled`（`EXPORT_CANCELLED`）、`interrupted`（`EXPORT_INTERRUPTED`）、`failed`（`EXPORT_FAILED`）、`rejected`（透传白名单拒绝码如 `FORBIDDEN_FILE_TYPE`）、等待态（`EXPORT_PENDING`）及未知态（`EXPORT_STATE_UNVERIFIED`，绝不推定完成）；新增 `total_bytes`/`received_bytes` 字节数一致性校验、4A `query_generation` 与 `require_verified_query_scope` 强校验（拒绝空值或 `q_<step_id>` 占位符）；先对暂存文件执行 `import_table` 校验与入库，通过后再执行 `publish_unique_download` 与 `registry.mark_consumed`（损坏文件零污染发布目录）；覆盖口径始终维持 `FILE_SCOPE_ONLY` / `partial`，绝不因行数相等伪造全量证明。
3. **Runner 缺省等待 vs 显式 0 与 4A 查询口径衔接（`automation_runner.py`）**：
   - 保留 `authorized_export_steps = set()` 默认拒绝；接入持久化 `controlled_download_receipts.json`、`close_controlled_download` 清理及真实 `run_id` 记账。
   - 严格区分缺省 `download_timeout_ms=None`（默认等待 10s，受桥接 `timeout_s` 与 `run_budget.deadline_monotonic` 双重约束）与显式 `0`（仅轮询 1 次即停并关闭尝试，0 次重复点击）；非整数超时（含布尔）拒 `EXPORT_TIMEOUT_INVALID`。
   - 取消事件触发时立即关闭宿主尝试并返回 `EXPORT_CANCELLED`；`export_scope == "current_filter"` 或 `require_verified_query_scope=True` 时在触发点击前即校验有效非占位 `query_digest`（缺口零点击拦截 `EXPORT_QUERY_UNVERIFIED`）。

## 3. 逐项验收证据表（G2-20～21）

| 编号 | 用例路径 | 运行命令 | 实际结果 |
| --- | --- | --- | --- |
| G2-20（Python） | `tests/unit_tests/genesis_workbench/test_task_d_controlled_download.py::test_g2_20_default_wait_vs_explicit_zero_and_terminal_states` | `.venv\Scripts\python.exe -m pytest tests\unit_tests\genesis_workbench\test_task_d_controlled_download.py tests\unit_tests\genesis_workbench\test_controlled_export_d2.py tests\unit_tests\genesis_workbench\test_runtime_wirings_e2e.py -q --no-cov` | 通过（默认未授权 0 点击、缺省 10s 等待可过 2 次 pending、显式 0 只查 1 次且 0 重点、取消/中断/失败/拒绝/未知态均精确区分） |
| G2-21（Python） | `...::test_g2_21_publish_unique_download_never_overwrites_with_link_and_fallback`, `test_g2_21_cross_restart_durable_registry_query_scope_and_non_full_coverage` | 同上（11/11 passed） | 通过（`os.link` 与 EXDEV 回退均保留同名原件、重启后拒绝重复消费、损坏账本 fail-closed、缺有效查询摘要 0 点击、查询代次漂移拒收、文件消失/字节不符/损坏 CSV 零发布污染、覆盖口径保持 `FILE_SCOPE_ONLY`） |
| G2-20～21（Electron） | `tests/electron/workbench_controlled_download_d.test.cjs` | `node --test tests/electron/workbench_controlled_download_d.test.cjs tests/electron/workbench_automation_m5.test.cjs tests/electron/workbench_query_gen_4a.test.cjs tests/electron/workbench_views.test.cjs` | 通过（35 passed, 2 existing Chromium-gated skipped；验证 `awaiting_event`/`downloading`/`.staging/` 暂存/重复到达取消/超时关闭后迟到回调不串单/禁止后缀与中断终态） |
| 未验证生产接入项 | 生产环境 `authorized_export_steps` 授权提供方、应用级白名单与撤销联调 | — | 未验证（外部生产授权机制未定义，当前保持 `authorized_export_steps = set()` 默认拒绝） |

## 4. 任务 D 的 `/review-fix-rereview` 闭环记录（共 2 轮收敛）

- **Round 1 发现并修复 3 项实质问题**：
  1. `[重要]` `table_ingest.py`：`publish_unique_download` 原先在 `import_table` 之前执行，损坏 CSV/XLSX 失败后已污染 `exports/`；改为先校验入库、通过后再无覆盖发布，并补零污染回归断言。
  2. `[重要]` `automation_runner.py`：`DownloadBinding.run_id` 误读 `getattr(ledger, "run_id", "")` 恒为空串，且 10s 缺省等待未受 `run_budget.deadline_monotonic` 与桥接 `timeout_s` 约束、未拒绝布尔超时、未对 `export_scope == "current_filter"` 自动开启查询口径强检；已全部修复并补断言。
  3. `[次要]` `table_ingest.py` 补齐顶层 `import json`。
- **Round 2 最终全链路复审**：贯通入口默认拒绝、租约鉴权、尝试生命周期、迟到隔离、暂存校验、无覆盖发布、重启防重与 4A 查询口径绑定，无新实质问题，闭环收敛。

## 5. 方案 A：用户自有流程的受控导出自动授权

按产品决定，用户用自己的账号登录并主动运行自己的 RPA 流程时，不再要求管理员白名单，目标系统自身的账号权限即为权限边界。

- **改动**：[runtime_bridge.py](file:///d:/Work/workspace/python/genesis-workpal/jiuwenswarm/genesis_workbench/runtime_bridge.py) 的 `automation_runner_for` 新增 `allow_controlled_exports` 与 `document`；`run` 路由对纯导出流程不再要求 `confirm_write_batch`，`preflight` 路由同步传入文档。[automation_runner.py](file:///d:/Work/workspace/python/genesis-workpal/jiuwenswarm/genesis_workbench/automation_runner.py) 新增 `collect_all_controlled_export_step_ids`，并修正纯导出判定，使只读分支可与导出分支并存。
- **授权条件（全部满足才放行）**：`guided_auto`；`expected_origin` 通过应用来源校验；流程仅含只读步骤与受控导出；非 `dry_run`；非 `single_step_id`。授权仅对本次运行有效，不持久化。
- **仍拒绝**：`read_only`（403）；来源缺失或越界（403）；混合写入流程（仍须确认令牌）；循环内导出；单步检查。
- **未改变**：任务 D 的全部下载安全核验和 4A 查询口径校验；缺有效 `query_digest` 的 `current_filter` 导出仍在点击前拦截。

### 方案 A 验收

| 场景 | 用例 | 结果 |
| --- | --- | --- |
| `guided_auto` 纯导出流程直接运行并入库 | `test_task_d_controlled_download.py::test_plan_a_http_run_auto_authorizes_user_guided_auto_controlled_export_and_preserves_guards` | 通过（200、`controlled_exports == 1`、1 次点击、回执落盘、文件发布） |
| `read_only`、越界来源、混合写入、单步检查、缺查询口径 | 同上 | 通过（均 0 次导出点击） |
| 回归 | `pytest` 任务 D、D-2、运行时接线、3D、loop2 矩阵 | 22 passed |

### `/review-fix-rereview`（方案 A，2 轮）

- **Round 1**：`[重要｜本次引入｜已证明]` 初版对任何含导出步骤的流程（含混合写入、循环内导出）都授权。已收窄为仅纯只读 + 导出流程，并补测试。同时补充单步检查测试，纠正“单步为 dry_run、不应触发下载”的断言。
- **Round 2**：全链路复审（HTTP 入口 → 来源校验 → Runner 授权 → 宿主下载 → 校验入库 → 发布）无新增实质问题，收敛。

## 6. 遗留

生产环境下由管理员统一管控导出的企业治理能力不在方案 A 范围内；如日后需要，可在 `automation_runner_for` 中追加策略查询，底层无需改动。真实桌面 Chromium 与业务系统联调仍未执行。
