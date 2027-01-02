---
id: F_20270102_1300_workbench-purchase-deployment
title: 应用助理采购系统部署接入与批次边界验收
type: F
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, tests/unit_tests/genesis_workbench, tests/electron]
files:
  - jiuwenswarm/genesis_workbench/purchase_deployment.py
  - jiuwenswarm/genesis_workbench/purchase_pilot.py
  - jiuwenswarm/genesis_workbench/automation_runner.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - tests/unit_tests/genesis_workbench/test_purchase_pilot.py
  - tests/electron/workbench_purchase.integration.cjs
  - tests/electron/workbench_purchase_replay.py
designs: [D-20261231-1327-workbench-browser-reliability]
---

# 采购系统部署接入与批次边界验收

依据[总体路线 §7.2.3](../../../docs/workpal/应用助理/WorkPal应用助理浏览器自动化与轻量RPA后续开发总体设计与落地路线_2027-01-01.md)及[当前契约](../specs/jiuwenswarm/genesis_workbench/S_05_write_effect_recovery.md)。用户确认暂无外部采购系统与授权环境，完成可独立开发和验证的部分。接入按既有 `purchase.v1` 协议和两字段表单约定实施，现场适配及生产放行仍需实际系统证据。

## 部署与权限

服务进程从 `WORKPAL_PURCHASE_BINDING_FILE` 读取一份非密钥授权配置，从 `WORKPAL_PURCHASE_TOKEN_FILE` 读取仅供独立查询的短期令牌。两个环境变量都指向受部署方保护的独立绝对路径。文件采用 UTF-8，每个文件最多 8 KiB。配置只允许以下字段，样例值须由部署方按实际授权替换。

```json
{
  "owner": "<工作台已解析的账号标识>",
  "app_id": "<应用标识>",
  "agent_id": "<助理标识>",
  "draft_id": "<当前草稿内容键>",
  "origin": "https://buy.example",
  "path": "/entry",
  "organization": "HQ",
  "rule_version": "v1",
  "endpoint": "https://query.example/v1/purchase/verify",
  "principal": "buyer",
  "grant": "grant1",
  "order_prefix": "TEST-"
}
```

当前绑定只匹配协同模式下的指定账号、应用、助理、草稿、来源及授权单号前缀。当前草稿及目录权限由工作台校验。配置不进入客户端或上传数据。授权文件和令牌由部署方放在用户可写业务目录之外。令牌轮换无需改变业务规则。撤销配置后停止新写入。工作台在每次受控请求建立局部验证器，重启后可从同一部署绑定恢复。原有受信程序注册仍可单独使用，冲突时拒绝执行。

部署方需先核实目标系统组织与单号唯一性、操作号约束、用户权限、编辑无自动保存、查询一致性和回执真实性。按[适配器记录](F_20270102_1249_workbench-purchase-target.md)提供现场接口。先验收单行，再逐步扩大到上限。所有写入须由用户显式确认。

## 复审与修复

以 `006b88e89` 和本批开始时的工作区为基线，按 review-fix-rereview 执行两轮审查、修复与复审，依次核对部署接入及授权撤销后的恢复。基线已含受控写入、试点校验器和独立 HTTP 查询。

- 重要，相关既有，已证明。只有隔离测试调用注册函数，正常工作台启动缺少部署接入。补充服务端授权文件与请求级绑定，使用真实工作台运行对象执行预检、写入和人工核对。
- 重要，相关既有，已证明。原请求重发可直接返回已保存回执，未检查当前采购绑定。重放入口增加签名与当前权限复验，撤销后禁止继续重发。
- 重要，本次引入，已证明。填完本地字段后取消部署授权可能把尚未点击的行记为结果未知。按唯一提交调用边界区分未提交与未知结果。先记录字段回读要求，再检查授权。提交已开始或无法确认时继续按未知结果处理。

## 验证

隔离 Electron 通过工作台 HTTP 路由导入 CSV，采用临时数据库、独立查询服务和本地临时凭据。工作台身份、目录和授权由测试夹具提供。覆盖绑定错误、撤销、超限、双击、查询异常、进程退出、重发及重新核对。令牌轮换由单元测试验证。通过实际提交审计逐项比对，旧请求未重复写入。

- `electron.exe tests/electron/workbench_purchase.integration.cjs` 验证权限、提交中断及剩余行恢复。
- 同一命令设置 `WP_PURCHASE_LOAD=1` 验证 101 行预检拒绝，100 行受理和重发。100 个操作号各出现一次。最终版本预检 4.58 秒，执行及重发 92.83 秒，仅代表该隔离站点的单次测量。
- `electron.exe tests/electron/workbench_recording.integration.cjs` 验证录制、编译、只读复用、分页、对账和经验复用。
- `python -B -m pytest` 定向回归采购、A3、分页、订单核对、对账、示范、可调用流程及历史恢复，147 项通过。

## English summary

A server-managed deployment can bind a reviewed purchase draft to one account, application, assistant, origin, organization and authorized order prefix. The runtime checks current authority on replay and before submitting. The isolated acceptance run covers the 100-row limit, recovery and authorization revocation. External procurement onboarding remains pending until an authorized test environment is available.
