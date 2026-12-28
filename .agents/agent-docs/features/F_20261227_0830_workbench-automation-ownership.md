---
id: F_20261227_0830_workbench-automation-ownership
type: F
title: 应用助理浏览器自动化第一阶段 A-1 执行权与业务行复核
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-27
designs: []
design_note: 本次依据用户确认的 WorkPal 专项设计第 14.1.1 节实施，方案在 docs/workpal 下，无独立 D 编号。
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/genesis_automation, jiuwenswarm/channels/desktop/electron]
files:
  - jiuwenswarm/genesis_workbench/automation_runner.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_automation/run_state.py
  - jiuwenswarm/channels/desktop/electron/workbench_views.cjs
  - jiuwenswarm/channels/desktop/electron/main.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs
  - tests/unit_tests/genesis_workbench/test_automation_m2_m3.py
  - tests/electron/workbench_views.test.cjs
  - tests/electron/workbench_automation_a1.test.cjs
  - tests/electron/workbench_automation_a1.integration.cjs
---

# 应用助理浏览器自动化 A-1

## 实施依据

本包依据[架构优化设计第 14.1.1 节](../../../docs/workpal/应用助理/应用助理浏览器自动化与可信执行架构优化设计_2026-12-26.md#next-task)及第 4.1 节实施。沿用 [S_05 业务操作结果恢复契约](../specs/jiuwenswarm/genesis_workbench/S_05_write_effect_recovery.md) 的单运行锁和未知结果保护。基线为 22031bb50 附当时工作区已有差异。首次覆盖草稿、单步、对话流程和可调用流程共用的桌面自动化驱动。配套的 Python 和 Electron 版本须同时部署。旧桥或缺少持有证明时停下检查，读历史、人工处理和查看账本沿用已有入口。

## 检视与修复

| 定位 | 复现场景与影响 | 本包处理 |
|---|---|---|
| [阻塞｜相关既有｜已复现] 错表与错行。workbench_automation_dom.cjs 的 resolveScope 与候选观察 | 缺表、双表、原行消失及排序时按下标命中同名控件。浏览器夹具记录实际点击键 | 注入同一个扫描函数，在隔离世界重读原键各分量、前置列、记录版本与表实例。静态范围失效停下。全表扫描与修复不扩大搜索根 |
| [阻塞｜相关既有｜已复现] 重名截断。execAutomationStepDom | 首尾 Save，共 3001 和 3100 个候选，旧逻辑在过滤前切片，点击第一项 | 扫完整体，首组多匹配可由后续策略在原集合内缩小。候选推荐池超过 400 返回空及未完成原因。A23 另覆盖 20 和 3000 |
| [阻塞｜相关既有｜已证明] 相同页签的竞争。run_state.py、workbench_views.cjs | 仅运行锁时，不同运行能同时取锁。原始宿主检查拒绝自己的排他租约，其余页面动作可能绕过租约 | 复用本地文件锁与页签租约。带账号与应用的写锁、运行锁、宿主排他租约依次获取。扫描、蒙层、动作、修复共用凭据，MCP、填表、撤销和页面动作互斥。凭据不写页面与账本 |
| [重要｜本次引入｜已复现] 兼容性与收尾。automation_runner.py、runtime_bridge.py | 单步取不到步骤 ID，提案替身缺初始化方法，账本原有的脱敏数字标签丢失，异步等待时旧操作可能越过释放点 | 从原步骤读 ID，入口传入现有绑定。保留数字脱敏回执，其余行标签取哈希末八位。等待期间撤销旧代次，待调用返回再释放。复跑 Python 与宿主测试 |

## 验证与边界

- Windows 工作区，项目虚拟环境执行 `python -B -m pytest -q --no-cov tests/unit_tests/genesis_workbench -k "automation or callable_flow" --tb=short`。72 项通过，覆盖批写条件、并发、桥凭据清理、恢复、账本导出与提案入口。
- Node 24 使用仓内 Playwright 及本机 Chromium 无头浏览器。执行 `node --test --test-force-exit --test-skip-pattern="P5.3 real DOM recording" tests/electron/workbench_automation*.test.cjs tests/electron/workbench_views.test.cjs tests/electron/workbench_nav/workbench_nav.test.cjs tests/electron/target_mcp_wrapper_policy.test.cjs tests/electron/workbench_dom_records.test.cjs`。144 项通过。全量尝试中，录制器 P5.3 的最近动作多出 controlRef 和 hintLabel。用 git show HEAD 取原宿主、DOM 和原测试内存加载，单独重现相同差异，保留既有断言。
- 用桌面项目的 node_modules/electron/dist/electron.exe 启动 `tests/electron/workbench_automation_a1.integration.cjs`，本机 HTTP 业务页通过。真实 WebContents 和隔离世界换序后只收到 A 的一次请求。等待时撤销租约及同址换组织的新增保存均为零。未使用真实账号。
- 本包覆盖 A13～A16、A23、A30、X01、X02 的合成场景。组织检测只适用于宿主可见的应用、来源、DOM 标识和存储线索。无可观察组织标记、版本或服务端条件更新时，无法证明外部并发安全。活动页签文档替换要求重新检查。首包尚缺安装包、客户站点、跨操作系统、人工暂停续跑时身份再确认、服务端业务回查及桌面双语界面实测。不可据此放行批量写入。

## 后续工作安排

同一阶段接续 A-2。开发前先读设计第 2.4、4.2、5 和 14.1 节，定位执行桥对字段动作的实际回执和调用者。依次完成以下独立评审项。

1. A17～A19。先从 workbench_automation_dom.cjs 的 browser.fill、check、select 入口写首组反例。执行结果用 observed 带回已确认、不一致、无法确认三类事实和脱敏原因，复用现有行作用域和动作等待预算。用现有 Chromium 行夹具分别注入 change 清空、异步回滚、取消勾选、两个同名下拉项和正常对照。按控件读真实值，保留文本前导零，用声明的格式规则比较金额、日期与选项 ID。字段未核实则保存请求 0。
2. A20～A22、A25～A27。Runner 按业务对象和表单实例保留必填依赖，确认期间换弹窗、改旧值、异步生成控件或出现原生对话框时逐项复核。受信宿主在提交前最后一次检查。自保存控件依赖 A-3 的写前证据和核对能力，当前保持保守拒绝。
3. 复跑 A-1、A-2 及相关接口。对照请求记录与目标 ID，确认正常组一次、故障组零次，未决项在恢复后不重发。A-3 随后补全真实试跑与正式运行的分离授权和回查。A-4、A-5、A-6 沿用原依赖与阶段放行要求。
