---
id: F_20270102_1235_workbench-purchase
title: 应用助理采购单受控写入与批次恢复
type: F
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/channels/desktop/electron, jiuwenswarm/channels/web/frontend/src/i18n, tests/unit_tests/genesis_workbench, tests/electron]
files:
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

# 采购单受控写入与批次恢复

## 实施边界

按[总体路线 §7.2.1](../../../docs/workpal/应用助理/WorkPal应用助理浏览器自动化与轻量RPA后续开发总体设计与落地路线_2027-01-01.md)和[当前契约](../specs/jiuwenswarm/genesis_workbench/S_05_write_effect_recovery.md)实施第⑤步采购单试点。只有受信端可调用 `WorkbenchExecution.register_purchase_pilot`，以当前账号、应用、助理、组织、来源、草稿、路径及规则版本注册。测试站点在临时工作区运行。生产接入须重新验证权限、业务约束与独立查询，并配置业务适配器。

试点限单一数据集、两个本地填写字段、一个提交按钮。列名与草稿一致，单号保留前导零，金额以整数分核验。每批至多 100 行，并受流程上限约束。预检、正式执行及恢复均使用原数据、映射、授权和当前版本。正式写入前须有相应版本的预演或试跑证据。样本和完整批次各自签票。以用户确认的范围为上限。

独立查询接受组织、单号与操作号。新单必须确认不存在，核对时须返回唯一结果、组织、单号、操作号、币种、金额、版本及凭据。部署方须确保独立读权限、强一致查询及有界超时。独立查询不能以提交响应或页面提示代替。查询前后重验授权。提交前的字段回读、页面校验及操作号由真实宿主执行。

## 中断处理

行级派发先落盘。操作号随提交保留在业务侧。相同请求返回原运行，待核对的行禁止自动重发。进程中断后，重发原请求或发起续跑预检可在账户写锁与运行锁内恢复悬空派发。缺少完整流水、规则变化或权限失效时阻断。人工核对使用最新行序号及独立回执，明确拒绝才可申请一次重试。再次执行必须重验已完成行、确认剩余项并重新获得页签租约。

## 审查与回归

基线为 `006b88e89` 加开发前工作区，按 review-fix-rereview 执行三轮审查与复审，依次验证表单和业务证据、中断恢复、重发与原有流程回归。重点核对注册授权、预检、签票、真实派发、账本、核对、重发及续跑。

- 重要，本次引入，已复现。试点表单重置后保留隐藏操作号，后续预检失败。修正站点提交成功后的清理，保留对非空操作号的阻断。
- 重要，本次引入，已复现。进程退出后旧租约仍占用页签，预检无法整理账本。将恢复提前到独占锁内的页签申请前，实际提交仍须取得租约。
- 重要，相关既有，已证明。重复请求只投影运行状态时，待核对行无法通过账本接口处理。重发原请求也走同一恢复逻辑，验证账本可核对并保留原序号校验。
- 重要，本次引入，已证明。数字列可能误映射同一字段，金额文本等值但格式变化会影响恢复。绑定精确表头，使用整数分生成行值摘要。补充错误映射及金额边界回归。

真实 Electron 使用隔离 Chromium、临时 SQLite 站点、独立 HTTP 查询和进程内 ASGI 路由。验证同组织重复单号拒绝、跨组织同号可区分，编辑与失焦无提交。预演、重复键、错误映射、站点已有单号、错误组织、篡改样本范围均无提交。试跑一行，重复请求沿用原结果。第二行提交后查询不可用，先暂停，拒绝错误序号、错误凭据及错误重试。核对后撤权、来源变化和规则变化均阻断，恢复授权并重新签票后完成第三行。

第二批在第四行提交后让隔离写入进程直接退出，重启后重发请求，账本显示待核对。核对后等待旧租约过期，重新签票，只提交第五行。业务端审计记录五个不同单号，各提交一次。

- `electron.exe tests/electron/workbench_purchase.integration.cjs` 通过，包含真实进程中断。
- `electron.exe tests/electron/workbench_recording.integration.cjs` 通过，覆盖 C1～C7、单页复用、分页、订单对账及经验复用。
- `python -B -m pytest` 定向运行采购单、订单核对、分页、A3、对账、可调用流程、示范及历史恢复，118 项通过。
- `node --test --test-concurrency=1 tests/electron/workbench*.test.cjs` 197 项通过。前端目录运行 `node --test --test-concurrency=1 tests/workbench*test.mjs tests/i18nLocales.test.mjs` 167 项通过。

## 后续

实际采购系统的唯一约束、字段自动保存、权限与查询延迟须在授权环境单独验证。下一批联合验证目标适配器、真实导入、并发竞争、权限中断和负载。当前证据覆盖隔离试点，尚未覆盖生产系统或千行负载。

## English summary

The isolated purchase pilot binds a reviewed draft to a trusted verifier and a single form. It checks business identity and exact amounts, journals dispatches, and requires an independent receipt before settling an uncertain order. In the Electron restart test, all five orders were submitted exactly once. Production onboarding requires separate target-system verification.
