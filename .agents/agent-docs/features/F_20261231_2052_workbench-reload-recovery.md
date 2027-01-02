---
id: F_20261231_2052_workbench-reload-recovery
type: F
title: 应用助理受保护刷新未决登记与恢复（A1b-3b）
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, tests/unit_tests/genesis_workbench]
files:
  - jiuwenswarm/genesis_workbench/reload_operations.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/runtime_execution.py
  - jiuwenswarm/genesis_workbench/history_store.py
  - jiuwenswarm/genesis_workbench/task_lifecycle.py
  - tests/unit_tests/genesis_workbench/reload_stdio_probe.py
  - tests/unit_tests/genesis_workbench/test_reload_operations.py
  - tests/unit_tests/genesis_workbench/test_4b_clarification_and_history_summary.py
designs: [D-20261231-1327-workbench-browser-reliability]
---

# 应用助理受保护刷新未决登记与恢复（A1b-3b）

## 适用范围

按[设计 §5.1.10–12](../designs/active/D-20261231-1327-workbench-browser-reliability/design.md)只在临时单机工作空间装配。测试使用固定合成身份、应用域映射、独立授权与停止核验回调。生产未配置 `WorkbenchExecution.reload_operations`，不创建定位文件、不注册人工核实路由、不给普通页面派发资格，不修改 openJiuwen MCP。测试没有操作实际用户会话。

## 实施决定

- `ReloadOperations.initialize()` 持桌面锁检查旧受理并显式写入管理标记和空定位。标记只保存版本和业务域表摘要。锁定整个映射，避免仅改变别名的归属就绕过旧键。映射变化需要独占迁移。再次启动先 `recover()` 扫描、交叉核对并处理残留，禁止在丢失或损坏时自动初始化。管理空间未装配核验服务时拒绝自动操作。
- 桌面锁提供进程间互斥。回合内部仅在请求文件读改写时加进程内锁。直接回填和试跑预约合并最新字段。受理前先比较请求指纹，未决优先于普通重复提示，已有运行编号只供查询。历史查询、人工核实、行级处置和业务成功各自独立。
- 每个操作先写定位，再合入原受理，两次原子替换均成功并读回才能发送。接收可信回执且确认释放后先写原记录终态，再按完整定位删除。异常时保留证据。进程在定位后、原记录写入前退出时，仅在原请求及归属完整时按原 ID 补 `registration_interrupted`。重启不重建派发权。终态写后清理失败可在恢复时清理，重复人工核实也能清理同一残留定位。
- 主入口、明确引用的目标、历史继续、直接流程及续跑均按授权应用检查。仅被动打开且未决的应用从候选中移除。受管空间不接受无法关联域的临时标签和自由网址。人工编排的预检、单步、执行及自愈在独立工作线程持桌面锁，回合内调用已有流程沿用原锁。删除依次获取会话、桌面、资产锁并核对定位和原请求。
- 仅返回重新授权后的原会话、回合和操作标识。核实接口核对原身份、原请求、目标与停止证明。用户提交 `checked_no_issue` 只改变核实状态，无执行或成功回填。受理写线程遭取消必须先结算。只有未进入发送且宿主撤销确认时才可标为跳过，其余保留未决。

## 验证与审查

以 `006b88e89` 加已有 3a 工作区为基线。新增用例在临时目录运行。子进程分别在四次记录替换前后 `os._exit`，父进程重开并核对定位、原受理和模拟发送标志。另用真实 stdio 与模拟宿主核对执行调用次数、断连、失败释放、取消和磁盘异常。两进程同时竞争会话、桌面与删除权。HTTP 测试使用实际受理和路由，在模拟执行边界注入未决状态。

复审复现了别名漂移、损坏记录删除、核实重试残留定位与授权提示缺失，均补回归。旧路由装配继续兼容未提供核验服务的执行器。澄清卡过期测试改用同一时钟驱动签发和历史查询，保留逾期断言。

共三轮检视、修正和复查。对比当前定位与最近一次读回的内容，出现其他进程写入或旧索引覆盖时重新交叉核对。普通结束回调只接受本实例已登记的操作。最后一轮覆盖入口、授权、受理、发送、取消、恢复、核实、删除和结果投影。

在 Windows 仓库虚拟环境中使用本地 Chrome 和 Playwright，前三组各通过 204、84、235 项，共 523 项，包含新增的 38 项。最终再跑的 14 项验收子集不重复计数。命令如下。

```powershell
$t = 'tests/unit_tests/genesis_workbench'
python -B -m pytest -q --asyncio-mode=auto -p no:cacheprovider -o addopts='' --tb=short -o log_cli=false --show-capture=no $t/test_workbench_execution_acceptance.py
python -B -m pytest -q --asyncio-mode=auto -p no:cacheprovider -o addopts='' --tb=short -o log_cli=false --show-capture=no $t/test_2c_jsonl_integrity_and_resume.py $t/test_3c_heal_confirm_and_save_decoupling.py $t/test_automation_a3.py $t/test_automation_m2_m3.py $t/test_automation_m4_safety.py $t/test_automation_m5_dataset_heal.py $t/test_callable_flows.py $t/test_task_d_controlled_download.py $t/test_teaching_automation_m1.py
python -B -m pytest -q --asyncio-mode=auto -p no:cacheprovider -o addopts='' --tb=short -o log_cli=false --show-capture=no $t/test_history_and_mentions.py $t/test_session_storage.py $t/test_workbench_jsonl_storage.py $t/test_3d_history_ledger_and_restore.py $t/test_4b_clarification_and_history_summary.py $t/test_reload_stdio.py $t/test_workbench_tab_opening.py $t/test_live_source_hydration_and_history_recipe.py $t/test_reload_operations.py
python -B -m pytest -q --asyncio-mode=auto -p no:cacheprovider -o addopts='' --tb=short -o log_cli=false --show-capture=no $t/test_workbench_execution_acceptance.py -k "test_runtime_http_turn_retries or test_data_plan_http_replay or test_p52_verified_draft or test_repeated_cancel or test_runtime_http_exact_tab"
```

## 交接

3c 仍需在隔离 Electron 与回环站点验证原生导航和实际服务器命中次数、同一目标读取新来源、交付与释放。独立测试的退出点覆盖应用级写入边界，未验证操作系统断电、共享卷或生产身份链。生产上线还需真实停止证明、用户核实界面、受信映射治理、实际宿主和跨平台发布验证，须另行确认。
