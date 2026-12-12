---
id: B_20261211_0809_symphony-legacy-retrieval-layout
title: 技能图谱首次构建被旧索引目录阻断
type: B
author: caoshouling
author_email: 1046757614@qq.com
modules:
  - jiuwenswarm/common
files:
  - jiuwenswarm/common/paths.py
  - tests/unit_tests/symphony/test_runtime_contract_integration.py
designs: []
design_note: 恢复 Core 的集合绑定约束，沿用既有旧图谱导入流程。
---

# 技能图谱首次构建被旧索引目录阻断

## 现象与根因

2026-12-11 08:02，本机技能图谱的构建日志先记录 `model.probe.done`，随后记录 `Artifact directory was populated before collection binding`。工作区的 `symphony/runtime` 缺少 `runtime.json`，其中的旧 `skill_retrieval` 目录仍有遗留索引锁。profile 迁移曾把 `symphony/` 下的旧目录批量搬入 `runtime/`，导致 Core 在首次写入时发现这个未经集合绑定的目录含有旧版工件，遂拒绝构建。

## 修复

profile 迁移停止批量搬入旧工件。曾被错迁的 `skill_retrieval` 移到 `runtime` 同级的隐藏目录，留给已有工作区自行清理。新版构建读取当前技能来源。宿主构建日志迁往 `runtime_jobs/graph`，上游既有的旧图谱导入流程继续通过配置升级入口运行。[旧图谱导入修复记录](../runtime/B_20261128_1100_legacy-skill-graph-migration.md)

## 验证

- Windows 上使用仓库锁定的 Core `808b3431f938cce48347f1d6941f74402c353f38`。短路径临时目录中的 Symphony 运行时契约测试和 profile 迁移测试共 35 项通过，覆盖旧索引位于原位置、已错迁、旧入口为 Windows 目录联接的布局，以及迁移后的首次集合绑定、模拟模型构建和旧图谱导入。
- 本机迁移前，Core 的只读存储检查拒绝原目录。迁移后查询成功。清理遗留的空锁文件后，Core 在实际工作区创建了新版集合绑定。归档上次失败的构建日志后，服务状态查询返回空闲，图谱尚未发布。真实模型构建留待页面发起。
