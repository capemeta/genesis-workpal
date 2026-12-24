---
id: F_20261220_0209_workbench-teaching
title: WorkPal P5.3 录制示教与只读试跑
type: F
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/genesis_automation, jiuwenswarm/channels/desktop/electron, jiuwenswarm/channels/web/frontend, scripts]
files:
  - jiuwenswarm/channels/desktop/electron/main.cjs
  - jiuwenswarm/channels/desktop/electron/preload.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_recording.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_views.cjs
  - scripts/build-electron-exe.sh
  - scripts/build-electron-exe.ps1
  - jiuwenswarm/genesis_automation/refiner.py
  - jiuwenswarm/genesis_automation/router.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/skills_recorder.py
  - jiuwenswarm/genesis_workbench/task_drafts.py
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TeachingPanel.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchAiDrawer.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchEmbeddedView.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TaskDraftCards.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/useWorkbenchStore.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchApi.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/verification.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbench.css
  - jiuwenswarm/channels/web/frontend/src/types/electron.ts
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/tests/workbenchTeachingBrowser.test.mjs
  - tests/electron/workbench_views.test.cjs
  - tests/unit_tests/genesis_workbench/test_workbench_execution_acceptance.py
  - tests/unit_tests/genesis_automation/test_genesis_automation.py
designs: []
design_note: 按用户确认的 docs/workpal/应用助理 实施计划完成 WorkPal P5.3，本地受控数据验收，无独立 D。
---

# WorkPal P5.3 录制示教与只读试跑

接续 [P5.2](F_20261220_0140_workbench-task-drafts.md)，落实[实施计划 §9](../../../docs/workpal/应用助理/应用助理开发实施与验收计划_2026-12-17.md)。基线为 d118bcef3 与进入本阶段前的工作区。详细协议见 [S_04](../specs/jiuwenswarm/genesis_workbench/S_04_report_handoff_and_skills.md)。

## 设计决定

- 旧版 Chromium 回归在输入、双击、点击另一个同名按钮时只收到 2 个动作，预期 4 个。改用文档、框架和事件序号去重，框架独立回执。停止时收取未提交的编辑。重复点击原样保留，表单改动参数化。输入值与页面文本在页面侧剥离，主进程再次按字段白名单组装。
- 为桌面设置每段最多 240 个动作、64 条缺口提示、单次读取每个框架最多等待 1.5 秒及单个持久定义 64 KiB。步数达到边界即提醒，停止在可整理状态。此上限用于限制内存和人工复核成本，未以真实生产负载标定。采集数据量与示教步数分别管理。
- 录制入口与旧版提纯分开。原录制 API 可直接返回 201 编译成功，现在返回 409 并提示使用新版示教。服务端对示教使用严格模型和既有草稿存储。录制未验证定位、权限和业务效果，禁止将录屏轨迹直接编译为自动点击或写操作。
- 示教可单独保存，重新打开后继续整理。关联当前系统已有的单来源 API 读取草稿时，输入按位置逐个映射，原任务的固定条件、目标、去向、约束和检查保持不变。仅试跑已绑定的读取。没有可靠读取定义、仅 DOM 操作、跨系统动作、交互写入等场景保留待整理示教。技能启用、旧包迁移及实际业务放行另行实施。

## 审查修复

1. 复现录制中页面仍可被检查、勾选可误映射为文本参数。增加宿主互斥、前端阻止并行发送、服务端类型约束和身份切换清理。带示教的接口试跑再验收查询条件由 East 变成 West，计数由 1 变成 2。错误条件、来源歧义、确认期间变化都停止。
2. 复现回执丢失原始目标仍显示已保存。现在比对完整读取配置、步骤和缺口，旧版或错配应答不能确认保存。录制期间禁用缩略图、目标查询和其他租约入口。
3. 从侧栏状态、页面采集、停止、暂停、删除、补录、参数映射、旧入口、当前身份与审批、回执、目录和再试跑完整复查。增加最近一次动作反馈，显式区分保留与丢弃，确认新版桌面模块随两个打包脚本分发。

## 本地验证

- 隔离工作区执行 `uv run --no-sync python -B -m pytest --asyncio-mode=auto -o addopts="" -o log_cli=false -p no:cacheprovider -v tests/unit_tests/genesis_workbench tests/unit_tests/genesis_automation tests/unit_tests/test_desktop_electron_contract.py`。首次 485 项通过。修复后定向复测 10 项通过，最终同范围完整复测 485 项通过，耗时 181.83 秒。
- `node --test tests/electron/workbench_views.test.cjs tests/electron/target_mcp_wrapper_policy.test.cjs` 40 项通过。含真实 Chromium 页面输入、同名控件、连续点击、跨框架、键盘、清空、选择、勾选、暂停、登录字段及 61 步。模拟框架覆盖序号缺口、超时、关窗、弹窗、下载、上限和权限互斥。
- 前端 `node --test tests/workbench*.test.mjs` 81 项通过。344px 中英文侧栏与真实 Chromium 业务页面通过测试桥连接，保存接口用受控回执。后端由 HTTP/SSE 测试覆盖持久化和重新读取。`npm run test:i18n-locales` 8 项通过。各层分开验收，未使用生产系统、真实模型或桌面安装包。
- Windows、macOS 打包脚本只复查文件纳入方式。遵守本地约束，未运行格式化或静态检查。
