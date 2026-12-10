---
id: B_20261210_1041_workbench_history_switch_timeout
title: 工作台历史切换等待和超时
type: B
author: caoshouling
updated: 2026-12-10
modules:
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench
files:
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/useWorkbenchStore.ts
  - jiuwenswarm/channels/web/frontend/tests/workbenchBudgetResume.test.mjs
designs: []
design_note: 现有历史读取的客户端响应修正，沿用原会话详情和持久化接口。
author_email: 1046757614@qq.com
---

# 工作台历史切换等待和超时

用户在桌面工作台报告切换历史超过 20 秒，并看到历史聊天记录加载超时。正常时同机详情接口约 20–74 毫秒，开发版 Electron 连续六次真实界面切换约 47–215 毫秒。调试期间看到实际加载及错误状态，发生慢请求时的分段样本尚未取得。

此前每次切到其它已读记录都重新请求详情。重复点击尚在加载的记录会取消并重新发起请求，单次请求卡住则等到总时限后报错。现在有近期有效详情时即时切换，相同的待加载记录继续使用原请求。冷读取首次卡住 3 秒后中止并重试一次，两次共用原 15 秒时限。缓存跟随历史摘要版本以及本地保存、删除和账号生命周期失效。生效约定见 [工作台本机统一执行契约](../../specs/jiuwenswarm/genesis_workbench/S_01_read_only_execution.md)。

Windows 定向前端行为测试通过 21 项，覆盖响应体卡住后重试、重复点击、总时限耗尽后保留当前对话、已读记录即时切换、摘要版本与缓存过期，以及新操作取消旧请求。
