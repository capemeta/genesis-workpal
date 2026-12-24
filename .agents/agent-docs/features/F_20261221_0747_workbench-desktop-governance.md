---
id: F_20261221_0747_workbench-desktop-governance
type: F
title: WorkPal 桌面应用助理独占执行与会话存储治理
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-21
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/genesis_automation, jiuwenswarm/channels/desktop/electron, jiuwenswarm/channels/web/frontend]
files:
  - jiuwenswarm/genesis_workbench/history_store.py
  - jiuwenswarm/genesis_workbench/storage_manager.py
  - jiuwenswarm/genesis_workbench/session_storage.py
  - jiuwenswarm/genesis_workbench/router.py
  - jiuwenswarm/genesis_workbench/batch_store.py
  - jiuwenswarm/genesis_workbench/datasets.py
  - jiuwenswarm/genesis_workbench/page_stream.py
  - jiuwenswarm/genesis_workbench/reconciliation.py
  - jiuwenswarm/genesis_workbench/runtime_execution.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/task_execution.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/genesis_workbench/assistants/extension_routes.py
  - jiuwenswarm/genesis_automation/mcp_executor.py
  - jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_views.cjs
  - jiuwenswarm/channels/web/frontend/src/genesis/auth/useGenesisAuthStore.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/StorageManager.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/storageManager.css
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchPage.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchStorage.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchAiDrawer.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/useWorkbenchStore.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchApi.ts
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/src/i18n/overrides/genesis.zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/overrides/genesis.en.json
  - jiuwenswarm/channels/web/frontend/tests/workbenchStorageBrowser.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/workbenchVerificationBrowser.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/workbenchBudgetResume.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/genesisAuth.test.mjs
  - tests/electron/workbench_views.test.cjs
  - tests/electron/target_mcp_wrapper_policy.test.cjs
  - tests/electron/workbench_run_view_integration.cjs
  - tests/unit_tests/genesis_workbench/test_session_storage.py
  - tests/unit_tests/genesis_workbench/test_history_and_mentions.py
  - tests/unit_tests/genesis_workbench/test_workbench_execution_acceptance.py
  - tests/unit_tests/genesis_automation/test_m1_m4_skill_unification.py
designs: [D-20261220-0810-workbench-web-workflows]
---

# 桌面应用助理独占执行与会话存储治理

本次 P0、P1 是 [P5.11 综合验收](F_20261221_0655_workbench-integrated-acceptance.md) 后的增量。保留 P6、P7 的助理、能力、委托、审批及分发模型。受托扩展运行入口复用所属工作区的执行锁。未改变其他工作台、外部程序或操作系统的调度。

## P0　谁在执行，处理的是谁的数据

- 同一工作区可以开多个业务页，查看和编辑各自的内容。普通用户同一时间只让一个助理操作。一个任务仍可访问显式指定的多个目标。等待列表只存标签标识，轮到后保留 60 秒，仍需手动发送。切换身份、关页或取消移除等待。刷新窗口不会恢复队列。
- 对话、直接运行、恢复、工作台扩展确认执行共享跨进程文件锁。会话互斥先于工作区互斥，同一已受理请求仍走幂等查询。冲突返回 WORKBENCH_DESKTOP_BUSY，不登记新运行。桌面 UI 的排队顺序只在当前窗口生效。录制、拾取与自动化在 Electron 侧复核目标冲突。查询、取消和历史读取无需抢占执行权。
- 主体沿用签发方、租户、用户标识。本机未登录使用独立 local-personal 范围，同一系统账户下未登录的多人仍共享该范围。换号、注销和登录过期清空工作台内存，关闭个人与组织网页，清理共享浏览器状态。清理出错阻止再开页。正常续期不清页。关闭网页会丢失网页里未提交的表单。
- 受控浏览器调用前后检查目标网站的可见登录状态及页面存储，缓存摘要用于同一会话再次启动时比对。发生变化或不可读取即拒绝该调用，需核实账号后新建对话，勿自动重试有副作用的操作。服务端静默切换、调用中短暂变化、其他窗口或人工干预没有普遍可证性。轮换凭据和非身份缓存更新也可能触发保护。普通标签共享 SSO，不能作为同站多账号并行容器。敏感流程仍需业务系统提供可验证的主体和租户。

## P1　数据放在哪里，什么时候删除

- 使用 get_workspace_root_dir() 派生 workbench_sessions，个人默认 ~/.jiuwenswarm/profile/workbench_sessions。按账号过滤会话。设置为工作区内分账号保存，租户、数据目录环境变量可改变路径。存储盘点不计其他独立资源库或扩展工作区。
- 应用中心概览进入“助理存储”。查看每个会话的应用、修改时间、总量、数据集和报告用量。列表展示最近 5 条历史，追加第 6 条不再触发递归删除。存储面板仍计入较早会话。用户主动删除整条历史仍会删除其关联文件。
- 默认账号预算 5 GiB，可选 1、2、5、10 GiB，工作区会话预算共 10 GiB。标准单会话 1 GiB，数据规模仍受 WORKPAL_DATA_PROFILE 和各工具单独限制。降低额度不删除现有内容。上传、截图、数据集发布和报告检查增长，终态说明允许落盘。预算依据文件逻辑字节，不能等同操作系统硬配额，临时写入、日志和并发外部写入可能使实际占用更高。
- SQLite 用于临时核验、去重和对账，SQL 探索仍在内存中进行。会话 work/datasets 下 .index- 临时索引正常和异常退出上下文都会尝试清理。进程被强杀后的残留与 .p- 未发布暂存按 24 小时规则处理。不会扫描或删除旧系统临时目录。正式复算依据仍是数据集、清单及核验记录，未新增 DuckDB。
- 自动清理默认关闭。可单独开启自动清理过期暂存，或选择按 7、30、90 天清理闲置会话的原始数据。后续新对话任务或直接工作流受理时检查，跳过活动会话、链接、异常文件结构、变更记录和无法验证的明细。闲置按会话树最近修改时间计算。保留报告、上传文件和历史，删除明细后可能无法复算，原报告不能凭文件存在重获可信标记。保留期不是合规擦除时限。衍生数据及报告中可能仍含业务信息。
- GET /storage 返回账号范围的策略、会话和 revision。POST /storage 只接受带原版本的 configure 或 cleanup。单会话清理还要求对应 preview。两个入口都先预览再确认，清理只涉及过期暂存。复核对象变化、跨账号、并发占用或不完整回执均不能显示成功。多文件删除没有事务回滚，意外中断需刷新盘点，禁止盲重试。

## 回归、复审和证据

以本轮开始时含 P6、P7 的工作树为基线。review-fix-rereview 使用本机审查、修复、复测模式。

1. 先复现两个运行同时受理、按历史条数误删、同体积暂存替换、未知文件、明细篡改和委托扩展工作区选择错误。补锁与保留策略后复测。SQLite 迁移曾导致报表导出的临时目录导入缺失，已恢复并复验。
2. 复查账号、浏览器和 UI。复现切换后个人页残留及路径限定登录信息变化未被检测，关闭旧页，补目标路径和切换时的内存清理。会话清理同步绑定预览并增加确认步骤。
3. 复查容量和身份续期。先验证空间耗尽仍能新增截图、静默换签发方没有重置，再补共享预算和统一身份对比。重新走对话、直接运行、受托执行、恢复、注销、清理和结果展示。未对外部应用授权，也未把本地回归当成真实业务上线依据。
4. 在停止标记写入失败时复现真实工作线程未结束就释放锁。在受理过程中连续取消也能提前结束等待。对话内运行与直接运行改用同一等待机制，取消等待不代表底层线程退出。重复取消时保留独占锁，首次调度前取消也会释放两把锁。复查了受理、运行、拒绝、查询、恢复和退出，回归含模拟磁盘满及重复取消。无法通知工作线程时可能需要继续等待，已经发出的业务动作不保证撤回。

- Python 使用 .venv 下的 python -B -m pytest -o addopts="" -o log_cli=false --asyncio-mode=auto -q tests/unit_tests/genesis_workbench tests/unit_tests/genesis_automation tests/unit_tests/test_desktop_electron_contract.py。覆盖跨进程抢占及强杀后恢复、同系统与不同系统双标签、抢占失败不登记、不串读、旧请求、重复执行、报告、拒绝访问和存储。全量在最后一次取消逻辑修复前通过 653 项。修复后复跑执行验收、会话存储、P6、P7 及技能统一相关 310 项，全部通过，含新增的 3 项取消场景。P6、P7 的四组测试共 47 项。两次范围重叠。
- node --test 运行 Electron 工作台、浏览器封装、采集与页面集成共 134 项。另用实际 electron.exe 运行 tests/electron/workbench_picker_integration.cjs，确认 W03 Electron PASS。真实本地 Chromium 覆盖网页存储、路径限定状态及重新启动封装。
- 前端 workbench 系列 94 项、test:i18n-locales 8 项、test:genesis-auth 5 项。另在独立临时工作区启动实际 Python 路由，用 Chromium 390 像素中文界面挂载 React 存储管理组件。GET → 预览 → POST 清理 → 保存 30 天 → 关闭重开，检查另一个模拟账号的暂存和配置不变，双方报告未删。另模拟预览后提交前切换账号，服务端拒绝并返回 409，界面清除旧明细，双方暂存、报告保留。该补充实验使用临时 HTTP 宿主和模拟身份，未替代完整桌面分发包验收。
- 未做真实客户系统、真实模型、桌面安装升级、物理断电及多设备共享卷测试。发生错目标、错账号、重复派发或误报时停止相应入口，保留只读查询，关闭自动清理并核对文件；已删除的数据需从业务源重新采集。
- 本次三份受管资料定向同步通过。全仓文档检查仍报告已有 F_20261209_1122_mcp-api-v2.md 缺少 design_note，本次未改动该无关文档。
