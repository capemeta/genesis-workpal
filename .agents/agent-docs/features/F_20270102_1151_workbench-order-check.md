---
id: F_20270102_1151_workbench-order-check
title: 应用助理订单与财务多源核对和交付
type: F
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/channels/desktop/electron, jiuwenswarm/channels/web/frontend/src/genesis/workbench, tests/unit_tests/genesis_workbench, tests/electron, jiuwenswarm/channels/web/frontend/tests]
files:
  - jiuwenswarm/genesis_workbench/automation_flow.py
  - jiuwenswarm/genesis_workbench/order_check.py
  - jiuwenswarm/genesis_workbench/automation_runner.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TaskMaintenance.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TaskDraftCards.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/AutomationBatchModal.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/OrderCheckResult.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchApi.ts
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - tests/unit_tests/genesis_workbench/test_order_check.py
  - tests/electron/workbench_recording.integration.cjs
  - jiuwenswarm/channels/web/frontend/tests/workbenchOrderCheckBrowser.test.mjs
designs: [D-20261231-1327-workbench-browser-reliability]
---

# 订单与财务核对和交付

## 入口与约束

依据[总体路线 §6.3.3](../../../docs/workpal/应用助理/WorkPal应用助理浏览器自动化与轻量RPA后续开发总体设计与落地路线_2027-01-01.md)和[双系统契约](../specs/jiuwenswarm/genesis_workbench/S_03_cross_system_reconciliation.md)。在工作台插入抽取时选择订单或财务，映射五个行内文本字段。升级为分页表循环，选择独立行键及业务月份参数。先完成订单读取，再在财务草稿绑定订单读取号。两侧都用当前页面的查询范围。财务预演展示订单应用、主体、截至时点、月份和笔数。确认后从本次运行或财务历史打开核对，下载与当前摘要对应的 Excel。

前一批的分页证据可以证明所见行与声明范围吻合。现有快照协议另有来源证明要求，故保留分页证据的原始语义，复用同一逐键连接。账务场景使用单币种、一单一笔和整数分。固定角色、独立授权、业务月列、同一主体和 UTC 时点是本批放行条件。对账的有效范围是两次页面查询的匹配行，缺少跨库事务快照证明。允许每次重新读取后的明确交接。30 分钟限制适用于两次读取之间，历史查看仍需实时权限和版本核验。

## 审查与修正

基线为 `006b88e89` 加已有工作区修改。两轮独立审查、修正与复核。沿字段映射、当前授权、分页、运行状态、逐键计算、历史和下载检查。

- 重要，已复现。第二个站点打开后，测试夹具按路径寻找页签，误选同路径的另一个站点。按完整来源定位，关闭财务页签后恢复订单视口。双系统同名路径可独立执行。
- 重要，已证明。旧的下载请求只携带布尔开关，缺少展示结果的摘要，文件可能与界面摘要错位。下载按本次摘要重算，校验来源位置和文件内容。浏览器覆盖实际下载和错误后清除结果。
- 重要，已证明。单独校验去重后的记录摘要会遗漏重复追加的同一物理行。额外检查物理行数、不同输出数、页数和新增行数。按运行号顺序申请锁，重新读取双方文件与授权后交付。订单应用授权或版本变化时停止使用。
- 重要，已证明。金额精度、负值和净额抵消会影响明细解释。输入拒绝过精度，整数分逐单运算。原值及差额以精确文本回读，净差为零时仍展示各个差异。

## 验证

- Windows 下 `electron.exe tests/electron/workbench_recording.integration.cjs` 使用真实 Electron 隔离视图、两个独立端口、临时目录、真实运行器、ASGI 路由和 Excel 文件。业务站点、用户与授权目录为夹具。订单替换与财务追加各三页五行，分别命中三笔。核对结果为一致一笔、金额差一笔、仅订单一笔、仅财务一笔。订单总额 18014398509481986.32 元，净差 0.01 元。重新读取明细、来源和历史，验证角色、月份、撤权、账号变化、缺页、同键重复、超精度、时点变化、摘要错误、锁冲突及文件追加。
- `python -B -m pytest tests/unit_tests/genesis_workbench/` 开发中全量 1511 项通过，1 项因 A3 前 Git 历史等前提跳过。最终对订单核对、分页、A3 和双系统核对定向重跑 64 项通过。
- 前端目录 `node --test --test-concurrency=1 tests/workbench*test.mjs tests/i18nLocales.test.mjs` 166 项通过。真实 Chromium 和双语资源验证结果组件、下载参数及错误恢复。浏览器测试使用接口夹具。实际生产站点、业务口径、线上账号及跨设备权限变更需另行验证。

## English summary

Two independently authorized reads are paired by a finance preview bound to the order run. Exact cents, unique order keys and a shared business month, entity and UTC cutoff determine the local comparison. The XLSX export is rebuilt and verified against the displayed summary and current source permissions.
