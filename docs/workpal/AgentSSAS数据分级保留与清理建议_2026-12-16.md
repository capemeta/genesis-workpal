# AgentSSAS 数据分级保留与清理建议

日期：2026-12-16

本文梳理 WorkPal 本机 `~/.jiuwenswarm/ssas` 各类数据的用途，并给出现阶段可落地的保留策略。AgentSSAS 由 `openjiuwen-security` 分发，源码不在本仓；本仓只调整上游已支持的配置契约，不直接读写其 SQLite 文件，也不依赖私有属性做清理。

## 数据用途

| 数据 | 当前位置 | 作用 | 是否可重建 | 建议保留 |
|---|---|---|---|---|
| `raw_events` | `ssas_core.db` | 预处理前的原始事件，审计溯源与重新分析的事实源 | 不可重建 | 默认 7 天 |
| `events` | `ssas_core.db` | 标准化事件与检测器的历史输入，包含完整模型输入输出、工具结果等大负载 | 派生数据 | 默认 7 天 |
| `alerts` | `ssas_core.db` | 风险等级、类型、关联 trace/session、时间、确认状态等告警摘要 | 原始证据清理后不可重建 | 默认 90 天，可按合规调整 |
| `result.db` | `modules/<module>/` | 检测模块的过程/结果明细，AgentMoss 的单条记录包含完整 `event_node` 原文 | 可重算 | 当前跟随 `alert_ttl_days` |
| `reports/threat_log/*.json` | `reports/` | OCSF 威胁报告。当前每条告警落一个文件，内嵌完整 `ai_operation` 输入输出 | 有事件时可重算 | 默认 7 天；长期应摘要化 |
| `logs/agent`、`logs/run`、`logs/runtime` | `~/.jiuwenswarm/logs/` | 应用排障日志，不是安全审计数据，已有轮转 | 不可重建 | 按日志轮转策略，建议 7–14 天 |

本机实测（2026-12-16）数据仅积累约 15 天，SSAS 已约 8.6 GB：`ssas_core.db` 4.76 GB（`events` 3.06 GB、`raw_events` 1.65 GB、`alerts` 13 MB）、AgentMoss `result.db` 1.29 GB、威胁报告 2,142 个文件 2.55 GB。`events` 中 `llm_input` 与 `one_llmcall_event` 合计约占 96%，与 `raw_events`、威胁报告存在多份重复上下文。

## 当前实现与限制

- AgentSSAS 支持 `event_ttl_days`、`alert_ttl_days`、`report_file_ttl_days`、`cleanup_interval_hours`，分别对应环境变量 `SSAS_EVENT_TTL_DAYS`、`SSAS_ALERT_TTL_DAYS`、`SSAS_REPORT_FILE_TTL_DAYS`、`SSAS_CLEANUP_INTERVAL_HOURS`。
- `event_ttl_days` 管理主库 `events`/`raw_events` 与模块 `process.db`；`alert_ttl_days` 同时管理主库 `alerts` 与模块 `result.db`，**无法单独缩短 `result.db` 明细而保留更久的主库告警**。
- 当前 `config.yaml`、`config.team.distributed.leader.yaml`、`config.team.distributed.teammate.yaml` 默认：`event_ttl_days: 7`、`alert_ttl_days: 90`、`report_file_ttl_days: 7`、`cleanup_interval_hours: 24`。不要把 `alert_ttl_days` 直接调到 180：在上游拆分独立模块明细 TTL 前，会把 AgentMoss `result.db` 的完整明细一并延长到 180 天。
- 上游清理为无 `timestamp` 索引的全表 `DELETE`，且不执行 `VACUUM`：TTL 删除的行不会自动缩小 SQLite 文件。清理在 `to_thread` 中运行，不直接占事件循环，但可能持有较长写锁并带来磁盘 IO。完整回收空间需要上游支持或停机离线维护。
- 配置模板只对**新安装**或缺失字段生效；已有用户配置里已写死的 `event_ttl_days: 30` 不会被模板改掉。已有安装需自行在 `config.yaml` 的 `ssas:` 段改为 7，并补 `report_file_ttl_days: 7`，然后**重启 WorkPal**；也可在用户 `.env` 设置对应的 `SSAS_*` 环境变量覆盖（环境变量优先于 yaml）。不要在运行中在线修改 TTL 后依赖热重载；TTL 变化会重建 backend，应在重启后生效。
- HTTP 模式的服务端数据由独立的 AgentSSAS 服务持有，WorkPal 客户端配置的 TTL 不作用于服务端存储；需在服务端按其配置/上游能力维护。

## 建议的后续上游改动

以下能力需在 `openjiuwen-security`（AgentSSAS）上游实现，WorkPal 不宜通过 monkey-patch 私有存储实现替代：

1. 拆分 `module_result_ttl_days`（或按模块覆盖），使 `result.db` 明细可保留 7–14 天，而主库 `alerts` 摘要保留 90–180 天。
2. 威胁报告与模块结果默认摘要化：保留 alert id、trace/session、风险字段、长度/哈希等摘要，省略或截断 `ai_operation`、`message_context`、`event_node.input_content/output_content` 等完整原文；完整证据按需导出并短留。
3. 清理性能与空间回收：为 `timestamp` 建索引、批量限流删除、提供受控的增量 vacuum 或离线维护命令、处理无效时间戳行；最好提供公开维护 API（而非宿主访问 `_storage`/`_module_manager`）。
4. HTTP 服务端入口应用同一套配置，并提供受保护的维护入口。

## 运维提醒

- 桌面版的新配置默认关闭 AgentSSAS。升级保留已有配置。企业需要审计时，可使用 `ssas.enabled: true`、`ssas.mode: http` 连接受信任的独立服务，并配置 `http_endpoint` 和 `http_token`。关闭采集后，本地历史审计文件仍按原位置保留。

- 原始事件和威胁报告包含完整提示词、模型输出与工具结果，可能含凭据/业务数据，按敏感数据保护：不要分享、上传到问题日志或遥测，不要纳入普通备份外发。
- 不要直接对运行中的 `ssas_core.db` 执行 `VACUUM` 或自行 `DELETE`；如确需立即回收主库磁盘，先停止所有相关进程、备份数据库，再做离线维护并校验。
- 清理后优先回收报告文件与原始明细，`alerts` 摘要应长期保留；若上游将来提供 `evidence_expired` 标记，可据此区分“告警仍在、原始证据已过期”。

## 本机生效记录（2026-12-17）

- 已把用户实际配置 `~/.jiuwenswarm/config/config.yaml` 的 `ssas` 段改为 `event_ttl_days: 7`、`alert_ttl_days: 90`、`report_file_ttl_days: 7`、`cleanup_interval_hours: 24`；原配置备份为 `config.yaml.ssas-ttl-20261217.bak`。这之前没有修改用户配置，只有仓库模板和文档已改。
- 确认 WorkPal 未运行时，使用 AgentSSAS 官方 `AgentSSASBackend.initialize()` 执行了一次启动 TTL 清理（未手工 DELETE、未 VACUUM）。
- 清理结果：主库 `events` 17,369 → 8,745 行，`raw_events` 11,509 → 5,806 行，`alerts` 保持 2,142 行；AgentMoss `result.db` 保持 2,130 行（`alert_ttl_days=90`，仍保留明细）；`threat_log` 文件 2,142 → 1,128 个，约释放 508 MB 文件空间。主库文件仍为 4,755 MB、`result.db` 仍为 1,291 MB（SQLite 释放页保留为 freelist，未 VACUUM）。
