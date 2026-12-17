---
id: B_20261216_2343_workpal-interaction-latency
title: WorkPal 会话切换与模型列表交互卡顿的线程与链路修复
type: B
author: caoshouling
author_email: 1046757614@qq.com
modules:
  - jiuwenswarm/genesis_ssas
  - jiuwenswarm/server/runtime/agent_adapter
  - jiuwenswarm/common/config_panel
  - jiuwenswarm/common
  - jiuwenswarm/server/supervisor
  - jiuwenswarm/channels/web/frontend
  - jiuwenswarm/resources
files:
  - jiuwenswarm/genesis_ssas/agent_moss_offload.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - jiuwenswarm/common/config_panel/models_handlers.py
  - jiuwenswarm/common/config.py
  - jiuwenswarm/server/supervisor/runtime_supervisor.py
  - jiuwenswarm/channels/web/frontend/src/genesis/sessionRestore/latestSessionRestoreQueue.ts
  - jiuwenswarm/channels/web/frontend/src/App.tsx
  - jiuwenswarm/channels/web/frontend/src/multi-session/sidebar/ConversationSidebar.tsx
  - jiuwenswarm/channels/web/frontend/src/multi-session/sidebar/ConversationSidebar.css
  - jiuwenswarm/resources/config.yaml
  - jiuwenswarm/resources/config.team.distributed.leader.yaml
  - jiuwenswarm/resources/config.team.distributed.teammate.yaml
  - tests/unit_tests/test_ssas_agent_moss_offload.py
  - tests/unit_tests/test_models_list_local_fast_path.py
  - tests/unit_tests/agentserver/test_worker_loop_liveness.py
  - tests/unit_tests/common/test_available_models_merge.py
  - jiuwenswarm/channels/web/frontend/tests/sessionRestoreQueue.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/sessionEventGate.test.mjs
designs: []
design_note: 基于 2026-12-16 的日志、调用栈与离线复测直接修复；本轮限定在线程内隔离，不引入独立进程。
---

# WorkPal 会话切换与模型列表交互卡顿的线程与链路修复

## 现象与根因

桌面版在会话执行工具调用时，点击聊天记录长时间无反馈，随后多条切换连续自动完成；自定义模型列表偶发等待超过前端 15s 超时；Windows 休眠唤醒后 Worker 可能被误判卡死并重启。

根因链路：

- AgentMoss 的 `analyze` 虽声明为 async，但在共享 Runtime Worker 事件循环上执行同步的纯 Python 行为图计算；历史模型输入巨大且重复，单次可达十余秒，阻塞同一 Worker 上的会话切换、模型列表等业务。
- `models.list` 在请求路径上同步等待企业模型网络刷新和到期缓存刷新；前端在收到响应后才提交会话状态，且切换队列串行执行全部点击，放大后台阻塞并造成连续切换的观感。
- 健康检测使用 Windows 下包含休眠时间的 `time.monotonic()`；主机休眠期间累积的 `loop_beat_age` 在唤醒后被当成 Worker 业务循环停顿。

## 修复

- 将 AgentMoss 计算卸载到单专用线程执行器，保留每 analyzer 的串行顺序与取消/异常安全；默认入口保留为 `interface_deep.py` 的一行 import 与一行调用，实现移入 `jiuwenswarm/genesis_ssas/` 的 WorkPal 自有模块，减少上游冲突。单 worker 是有意选择：纯 Python 计算受 GIL 制约，多线程只会增加竞争。增加积压与慢分析诊断日志、专属执行器测试。
- `models.list` 只叠加本地缓存的企业模型，网络刷新由既有 `/api/genesis/models` 链路负责；登录模型目录读取传 `allow_refresh=False`，避免请求路径触发同步凭据/目录刷新。
- 前端引入 `LatestSessionRestoreQueue`：仍在途的切换保留生命周期并在提交前校验 token，排队中的旧目标被最新目标取代；增加每个 await 之后的过期检查、过期失败静默、目标专属副作用延后到最终校验之后。被忽略的旧 `session.switch` 若在服务端成功，记录服务端前台，下一次切换使用正确的 `previous_session_id`，避免前台参与者在旧目标残留。路由引起的直接导航、新建会话、设计/群聊入口、登录账号切换、首条消息创建会话等会显式失效待处理恢复；cron 结果到达改为原地刷新当前会话，刷新频道会话的迟到回调不再抢占导航。侧栏待切换行显示 pending 旋转指示并设置 `aria-busy`，不改当前 `sessionId`，避免加载错误会话或把消息发到未确认会话。
- Supervisor 检测到自身事件循环滞后达到心跳超时（典型为休眠/恢复）时建立 `_worker_beat_floor`：由恢复前时间戳推出的 Worker beat 被钳到恢复基线；恢复后收到真正新鲜的 beat 会清空基线；若恢复后 Worker 持续无新鲜 beat，仍按原 30s 告警/180s 重启阈值处理。阈值与真实卡死检测不变。
- 配置模板补上 `report_file_ttl_days: 7`、`cleanup_interval_hours: 24`，并把 `event_ttl_days` 默认值改为 7（`alert_ttl_days` 保持 90，因上游同时用它清理 `result.db` 完整明细）。长期数据治理依据、已有安装生效方式、不能只靠配置实现的分级 TTL/报告摘要化/空间回收见 [AgentSSAS 数据分级保留与清理建议](../../../../../docs/workpal/AgentSSAS数据分级保留与清理建议_2026-12-16.md)。

## 验证

- 后端定向 pytest（`test_ssas_agent_moss_offload.py`、`test_models_list_local_fast_path.py`、`test_model_resource_fixes.py`、`test_model_config_null_recovery.py`、`test_available_models_merge.py`、`test_unified_model_selection.py`、`genesis_models/test_genesis_models.py`、`agentserver/test_worker_loop_liveness.py` 等）：265 passed（2026-12-16 23:43 本地 Windows）。
- 前端定向测试：`test:session-restore-queue` 3 passed；`test:session-event-gate` 14 passed（含“过期 switch 成功后下一跳使用正确 previous_session_id”回归）；`test:history-recovery`、`test:session-live`、`test:sidebar-model`、`test:secondary-sidebar`、`test:app-market`、`tests/channelSessionSync.test.mjs` 通过；`npx tsc --noEmit` 通过。
- 已知基线问题（非本次改动引入，但阻断了相关套件）：`test:app-request-context` 的 `late metadata success` 用例在当前环境会挂起，对照 HEAD 版 App.tsx 同样挂起；`test:app-personal-workflow` 仍有 1 个既有 `shareImageExportErrorKey is not defined` 切片测试失败。本机未执行真实 Windows 休眠/恢复测试，只通过缩短阈值的 watchdog 模拟和 fake 时间单测验证。

## 边界与遗留

- 线程隔离只改善交互响应，不降低 AgentMoss 的绝对计算耗时；在大量工具调用下仍会排队，后续需独立进程与增量分析（本轮明确不做，避免与官网升级冲突面扩大）。
- `models.list` 的本地/登录凭据读取若被其他同步调用链拖慢仍可能慢；本次已消除了请求路径的企业网络与登录目录刷新。
- 数据分级 TTL 中“缩短 result.db 明细而长期保留 alerts 摘要”“报告默认摘要化”“清理空间回收”需要上游 `openjiuwen-security`/AgentSSAS 改动；本轮只在 WorkPal 模板落地其已支持的配置，不直接改 SQLite。

## 后续修复

- 普通桌面版新配置默认关闭 AgentSSAS。升级保留已有配置值，启用时仍可选择独立 HTTP 服务。模型与工具权限仍由各自的运行链路管理。
- 主聊天区分连续点击与上下文失效。旧请求可以在同一上下文内记录服务端实际切换结果，不能在上下文失效后写回。切换期间暂停发送，并在异步发送前核对提交来源会话。会话生命周期调用继续串行。
- 应用助理在消息滚动区外提供切换反馈。切换中或失败待确认时保留草稿并阻止发送。并发列表读取按应用合并。详情加载的超时、缓存及预览契约见 [应用助理规格](../../../specs/jiuwenswarm/genesis_workbench/S_01_read_only_execution.md)。
- 应用历史身份解析和模型缓存读取绕开登录凭据更新长锁。企业模型缓存校验平台地址、签发方、租户和用户。设置页刷新时保留已知自定义模型。
