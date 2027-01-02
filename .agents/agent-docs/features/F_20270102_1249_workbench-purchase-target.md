---
id: F_20270102_1249_workbench-purchase-target
title: 应用助理采购系统 HTTP 适配器与批次验收
type: F
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/channels/desktop/electron, jiuwenswarm/channels/web/frontend/src/i18n, tests/unit_tests/genesis_workbench, tests/electron]
files:
  - jiuwenswarm/genesis_workbench/purchase_target.py
  - jiuwenswarm/genesis_workbench/purchase_pilot.py
  - jiuwenswarm/genesis_workbench/runtime_execution.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/automation_runner.py
  - jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - tests/unit_tests/genesis_workbench/test_purchase_pilot.py
  - tests/electron/workbench_purchase.integration.cjs
  - tests/electron/workbench_purchase_replay.py
designs: [D-20261231-1327-workbench-browser-reliability]
---

# 采购系统 HTTP 适配器与批次验收

## 接入边界

依据[总体路线 §7.2.2](../../../docs/workpal/应用助理/WorkPal应用助理浏览器自动化与轻量RPA后续开发总体设计与落地路线_2027-01-01.md)和[写入与恢复契约](../specs/jiuwenswarm/genesis_workbench/S_05_write_effect_recovery.md)。本批在独立端口的隔离采购系统验证 HTTP 协议、浏览器身份和实际提交。仓库没有外部采购系统接口、授权环境或业务凭据。外部接入由部署方在受信后端完成。

部署端调用 `WorkbenchExecution.register_purchase_pilot`，将 `target=PurchaseTarget(endpoint, principal, grant, read_token)` 与当前草稿、应用、组织、路径和规则版本一并注册。原任意查询回调已替换。地址、业务主体和授权版本进入清单摘要。提供凭据的函数须有界，在每次读取时返回有效令牌。令牌禁止写入草稿、页面、日志或执行证据。注册先核实角色及字段模式，再绑定受控表单。浏览器身份由目标站点的登录会话及提交时的授权检查保证。

## 查询和恢复

查询端独立于提交页面，采用只读 POST。隔离站点使用回环地址，部署环境使用 HTTPS。拒绝同源、重定向、重复字段、超限响应、权限或标识漂移。连接和读取超时为 2 秒，按分块检查总耗时，响应上限 8 KiB。只接受与本次随机请求号、主体、组织及授权版本对应的结果。

| 阶段 | 所需证据 | 行为 |
|---|---|---|
| 注册 | 当前可读可写、组织与单号唯一、编辑无保存 | 授权站点须独立实测这些条件 |
| 预检和执行 | 完整数据、版本、字段和授权绑定 | 逐行编辑前及点击前再次查询。编辑后失去写权限时阻断点击，重新预检并回读已填字段 |
| 确认 | 同一操作号、业务键、币种、精确金额及独立回执 | 只读授权仍有效时可核对已提交行。下一行必须重新取得写权限 |
| 未决 | 独立结果、当前流水序号及凭据 | 无凭据保持暂停。明确拒绝且确认无副作用才允许一次人工重试 |
| 并发 | 写锁、运行锁、一次性确认票，站点唯一约束 | 同票只受理一次，外部竞争以目标系统约束为准，异操作号不得认作成功 |

## 审查、修复与验证

基线为 `006b88e89` 加开发前工作区，包含上一批采购单试点。本批按 review-fix-rereview 执行三轮审查、修复及复审，覆盖能力注册、请求与回执、页签与真实派发、账本恢复、用户核对和共享执行器回归。

- 重要，相关既有，已证明。原始查询回调无法统一约束授权版本、组织主体、超时和响应边界。引入受信 HTTP 适配器，绑定授权和随机请求号并限制读取。
- 重要，相关既有，已复现。字段填写和点击之间可能发生撤权。补充提交前查询及表单身份检查，核验失败保留回读要求。明确区分未点击和已派发但结果未知。
- 重要，本次引入，已证明。拒绝状态单独不足以证明无副作用。要求明确无副作用的独立回执，人工核对使用最新序号，重试资格随下一次派发消耗。检查默认端口及根路径归一化后的独立来源。

实际验证通过工作台上传接口导入 CSV，真实 Electron 页签执行表单，授权模拟站点用 SQLite 唯一约束和独立查询端口记录业务事实。验证跨组织查询拒绝、同号跨组织区分、无自动保存、错误映射、同票并发、查询超时、提交后查询中断、进程退出、重新签票、两次撤权、拒绝后一次重试和外部竞争。对照实际写入与账本，确认 P001 至 P007 各有一张业务单，P008 仅有外部操作，P009 未启动。

- `electron.exe tests/electron/workbench_purchase.integration.cjs` 覆盖采购单全链路。
- `electron.exe tests/electron/workbench_recording.integration.cjs` 覆盖录制、分页、对账及经验复用。
- `python -B -m pytest` 采购单、A3、历史恢复、教学、可调用流程、订单核对、分页和对账定向回归 141 项通过。
- `node --test --test-concurrency=1 tests/electron/workbench*.test.cjs` 197 项通过。前端目录运行 `node --test --test-concurrency=1 tests/workbench*test.mjs tests/i18nLocales.test.mjs` 167 项通过。

## 待验证

取得目标系统接口契约、授权测试账号、表单和只读查询凭据后，核验组织身份、登录会话、唯一约束、字段副作用、拒绝凭据及查询延迟。试点仍限 100 行，实际负载和跨实例行为须独立验证。

## English summary

The purchase adapter binds a trusted endpoint to a business principal and grant. It checks proof of authority before editing and again before submission. Recovery requires an independently verified receipt, and a retry requires explicit evidence of no effect. The acceptance tests use an isolated procurement service. External deployment requires its own authorization and acceptance run.
