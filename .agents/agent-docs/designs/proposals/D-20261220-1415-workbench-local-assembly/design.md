---
id: D-20261220-1415-workbench-local-assembly
type: D
title: WorkPal 应用助理本机组装、隔离契约与并行实施设计
slug: workbench-local-assembly
status: in-review
stage: proposals
author: caoshouling
author_email: 1046757614@qq.com
reviewers: []
created: 2026-12-20
updated: 2026-12-20
domain: core
modules:
  - jiuwenswarm/genesis_workbench
  - jiuwenswarm/genesis_models
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench
  - jiuwenswarm/channels/web/frontend/src/genesis
files: []
tags: [workbench, assistant-assembly, isolation, contract, p6]
scope: WorkPal P6.1–P6.4 本机应用助理组装、能力词汇表认领、分区偏好存储、绑定解析隔离、限定补充与只读委派契约
plan: P6.1–P6.4 本机工作台、解析隔离、限定补充与只读委派（支持与 P5.6–P5.9 分层并行）
related:
  - D-20261220-0810-workbench-web-workflows
  - D-20261208-1005-workbench-cross-system-office
---

# WorkPal 应用助理本机组装、隔离契约与并行实施设计

## 1. 设计定位与依据

[详细设计正文](../../../../../docs/workpal/应用助理/应用助理本机组装与隔离契约设计_2026-12-20.md)是本方案的唯一正文。本设计资产维护决策归属、机器可读 Schema、评审修订记录与交接边界。

本文承接 [工作台与分发治理设计](../../../../../docs/workpal/应用助理/应用助理工作台与分发治理设计_2026-12-19.md)、[组织配置与自动化交互设计](../../../../../docs/workpal/应用助理/应用助理组织配置与自动化交互设计_2026-12-17.md)、[统一执行与可信数据设计](../../../../../docs/workpal/应用助理/应用助理统一执行与可信数据设计_2026-12-17.md) 与 [D-20261220-0810-workbench-web-workflows](../../active/D-20261220-0810-workbench-web-workflows/design.md)，补齐 P6.1–P6.4 落盘前缺失的正式契约与模块边界，并与配套 Platform 仓库既有 `manifest.schema.json` v1.0、C1–C7 契约对齐。

## 2. 配套契约资产

- [assistant-assembly.schema.json](assets/assistant-assembly.schema.json)：本机应用助理组装正文、不可变修订快照与工作副本信封的 JSON Schema（Draft 2020-12）。
- [capability-vocabulary.json](assets/capability-vocabulary.json)：WorkPal 认领的能力词汇表，覆盖内置工具、Definition v2 封闭动作集、MCP 连接器与模型 `egress_zone`。
- [personal-binding-settings.schema.json](assets/personal-binding-settings.schema.json)：分区个人绑定、默认选择、增强挂载与删除墓碑契约。
- [assistant-test-cases.schema.json](assets/assistant-test-cases.schema.json)：`tests/cases.json` 回归样例集与修订绑定测试回执契约。
- [p6-contract-cases.json](assets/p6-contract-cases.json)：跨层共用的结构正反例测试向量。

## 3. 关键决策与取舍

- **D-01 独立子包隔离巨石文件**：后端新建 `jiuwenswarm/genesis_workbench/assistants/`、前端新建 `src/genesis/workbench/assistants/` 与独立 Store，避免在 `runtime_bridge.py`（2813 行）、`history_store.py`（1162 行）、`useWorkbenchStore.ts`（3972 行）中持续堆叠，同时为与 P5.6–P5.9 并行开发创造零冲突边界。
- **D-02 组装正文与宿主信封物理分离**：可冻结正文不含 `owner / tenant / revision_no / local_slot_bindings / timestamps`，从结构层杜绝本机隐私与测试映射泄露进候选包。
- **D-03 流程定义归属与助理引用解耦**：流程作为独立零件按作者空间归属，助理清单通过 `Definition v2` 的 `flow_ref` 精确引用；共享定义不共享运行授权。
- **D-04 策略提供者抽象与 Platform 真实契约对齐**：以 `CapabilityPolicyProvider` 统一未登录本机、P6 夹具与 P7 真实 C7；解析引擎直接消费与 Platform C1/C2 一字不差的数据结构；`PersonalPolicy` 兼容现有 `allow_personal / allow_personal_default` 并预留可选 `allow_general_assistant`。
- **D-05 补充运行独立路由 `/runtime/extensions/*`**：避开已被直接工作流占用的 `/runtime/runs`，显式分离主运行与跨会话白名单投影补充。

## 4. 影响面与并行实施边界

- **立即并行**：P6.0（契约与模型 `egress_zone`）→ P6.1（工作台组装/测试/版本）+ P6.2a（纯函数解析引擎 + 分区绑定存储）。
- **节点合流（P5.8 后）**：P6.2b（`runtime_execution` / `history_store` / `runtime_bridge` / `WorkbenchAiDrawer` 隔离接线与旧 `WorkbenchBindingSection` 收敛）。
- **顺序推进（P6.2b 验证后）**：P6.3（限定补充）→ P6.4（只读委派沙箱，可独立开关）。
- 完整验收项见 [详细设计 §9.2](../../../../../docs/workpal/应用助理/应用助理本机组装与隔离契约设计_2026-12-20.md#92-验收矩阵p6-01--p6-14)（P6-01 ~ P6-14），与主设计 T11/T14/T15/T18/T20/T22 对应。

## 5. 按日期记录的评审与设计修订

| 日期 | 主题 | 结论及修订依据 |
|---|---|---|
| 2026-12-20 | 初稿起草与跨仓契约核对 | 对照本仓 P5.5 源码与配套 Platform 仓库 `manifest.schema.json` / `app_assist.py` / `workpal_assist_policy.py` 补齐 4 份权威 Schema 及并行实施边界，待进入 `/design-review` 审查。 |
| 2026-12-20 | `/design-review` 第 1 轮审查与根因修订 | 发现并修订 6 项实质问题：① 从可冻结 `assemblyBody.targets` 剥离 `app_instance_id` 下沉至 `workspaceRecord.local_target_bindings`，恢复与 Platform `manifest.schema.json` 的内容寻址同构；② 分离 `derived.egress`（跨组织外发门禁）与 `derived.model_zone`（模型位置展示/本地委派校验），避免同租户内网只读助理被误杀分享；③ `frozenRevision` 与 `testRunReceipt` 正式补齐 `execution_semantic_digest` 并明确与提审候选 `content_digest` 的边界；④ 补齐 `date_range` 校验及 6 条跨字段编译语义约束；⑤ 补齐 P6.3 增强隔离目录归属、幂等优先顺序及双锁内策略/接收方修订重验；⑥ 去过度设计：用文件级软删标记 `deleted: true` + `settings_revision` CAS 替代 200 条逐项 `tombstones[]` 数组。 |
| 2026-12-20 | `/design-review` 第 2 轮整体复审与全链路推演 | 重跑 4 份 Schema（含全部 `$defs`）及扩充正反例夹具全绿；完成组装→冻结试跑→解析隔离→限定补充与并发软删/跨仓外发异常链路的端到端推演，无新增实质阻塞，足以进入 P6.0 契约锁与 P6.1/P6.2a 并行开发。 |
