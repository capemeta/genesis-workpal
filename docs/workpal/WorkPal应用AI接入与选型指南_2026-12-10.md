# WorkPal 应用 AI 接入与选型指南

WorkPal 应用可以通过宿主 Gateway 复用已配置的模型和会话。**应用已经拿到材料，只需要 AI 理解、生成或对话时，选轻量角色会话。AI 需要操作文件、调用技能、使用专家或访问企业系统时，选普通执行会话。** 这里的两种模式指运行时执行配置，与开发应用时选择单 Agent 或集群、项目选择 `work` 或 `code` 分别设置。

## 两种模式

| 维度 | 轻量角色会话 | 普通执行会话 |
| --- | --- | --- |
| 创建方式 | `session.create` 指定 `execution_profile: "app_role"` 和 `role_instructions` | `session.create` 省略 `execution_profile`。应用角色传 `npc_session: true`，会话历史在 WorkPal 内只读，对话由应用发起 |
| 上下文 | 精简基础提示、创建时固定的角色规则、当前业务输入和自身对话历史 | 按普通 Agent 或 Team 配置装配上下文和工具。角色规则可由应用放入消息，或由所选专家提供 |
| 技能和工具 | 拒绝传入技能、专家、专家团、插件、MCP 和宿主工具 | 可按会话配置和授权使用宿主工具、已装载的技能、专家、专家团、插件和连接器 |
| 适用场景 | NPC 对话、已提供材料的出题和摘要、内容改写、将业务输入转成结构化数据 | 通过连接器查询知识库、从项目目录读取资料、借助已有技能执行业务流程、由固定专家团分工 |

`app_role` 的 `role_instructions` 支持 1–12,000 字符，创建后固定，规则变更时新建绑定。当前宿主的角色输入上下文上限为 48,000 字符，包含系统规则、当前输入和历史。宿主可裁剪较早的对话，当前输入和规则超限时会报错。多个独立角色各建一个会话。同一轮需要角色分工并各自发言时，可以创建原生 Team NPC，仍保留轻量角色的工具边界。 [应用角色会话协议](../zh/AppRoleSessions.md)

普通执行会话可在 `chat.send` 中使用以下配置。应用服务端传入实际安装的标识，连接器继续使用宿主上的授权。

| 配置 | 用法 |
| --- | --- |
| `skills` | 选择技能。单 Agent 将其作为使用提示，普通 Team 将其纳入团队技能可见性。绑定专家团后使用团包声明的技能，非空的额外 `skills` 会被拒绝 |
| `agent_template_name` | 为普通单 Agent 会话选择专家模板 |
| `agent_group_name` | 在首次构建普通 Team 时选择专家团，绑定后固定 |
| `mcp` | 为普通会话选择已配置的 MCP 连接器，由 Agent 在执行中调用 |
| `plugin_names` | 选择会话插件。专家和插件声明的连接器也可参与装载 |

[会话参数契约](../../jiuwenswarm/common/schema/chat_send.py) · [连接器装载规则](../../jiuwenswarm/server/runtime/agent_adapter/interface.py) · [轻量角色参数校验](../../jiuwenswarm/runtime/app_role.py)

## 应用怎么接入

**调用链**是 HTML 页面 → 应用同源业务接口 → 应用服务端 → WorkPal Gateway WebSocket `/ws`。应用包提供入口 HTML 和自己的 `scripts/app_server.py`。应用市场负责托管、分配端口和启停。使用纯静态托管时，页面本身只有静态资源服务，需要运行时 AI 的应用应随包提供服务端。 [应用市场接入说明](../../jiuwenswarm/extensions/app_market/README.md)

1. 从市场启动应用。服务端按宿主分配的 `WORKSWARM_APP_HOST` 和 `WORKSWARM_APP_PORT` 监听，读取 `WORKSWARM_GATEWAY_API_URL` 接入 Web Gateway，成对读取 `WORKSWARM_APP_PROJECT_ID` 和 `WORKSWARM_APP_WORK_MODE`。等待 `connection.ack` 再发请求。需要登录的部署使用 WebChannel 鉴权，`WORKSWARM_STATUS_TOKEN` 用于应用的生命周期接口。
2. 用 `session.create` 创建业务绑定。待确认的创建请求复用稳定的 `create_token`，保存宿主返回的 `session_id` 和实际会话模式。采用轻量角色时检查返回的 `execution_profile` 是否为 `app_role`。应用自管生命周期的临时角色可按指南传 `persist_session: false`。
3. 用 `chat.send` 发送本次输入。新代码优先使用 `content`，结构化输入先序列化为字符串。服务端按会话及请求 ID 关联响应。成功的 `res` 表示已受理，`chat.delta` 是增量，单角色的 `chat.final` 用于提交本轮业务结果。失败的响应或 `chat.error` 应转成应用可识别的错误。
4. 应用负责超时、取消、去重和清理。同一个会话绑定一次只提交一轮，重试保留业务操作 ID，超时后确认旧回合结束再重试。退出时只清理应用持有的临时会话，按产品需求单独保存业务结果。发布给应用市场时，用 `app-ai-roles.json` 说明角色与实际会话生命周期。

[单角色接入示例](../../jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/workswarm-app-builder/references/single-npc.md) · [团队角色接入示例](../../jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/workswarm-app-builder/references/team-npc.md) · [AI 角色清单](../../jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/workswarm-app-builder/references/ai-roles.md)

## 已安装应用的做法

| 应用 | 接入方式 | 可复用的做法 |
| --- | --- | --- |
| 黄沙镇往事 · Dust Creek Tales 2.0.2 | 页面向自己的 `/api/chat` 发送玩家台词和场景。服务端通过 Gateway 为 Rose、Cole、Pete 分别创建普通 Agent 会话，将角色设定拼入首条消息。安装包未显式选择技能、专家或连接器 | 每个角色独立绑定、复用各自的对话，停止后清理临时会话 |
| 微缩生活岛 · Living Island 1.0.2 | 页面向自己的 `/api/chat` 发送 NPC、台词和场景。服务端为阿海和林晚微分别创建轻量 `app_role` 会话，用 `role_instructions` 固定人设、业务规则和输出格式。后续只发送业务 JSON，等到 `chat.final` 后返回台词和情绪 | 将固定规则与每轮业务数据分开。用业务操作 ID 去重，按角色保留独立的会话和页面历史 |

版本和接入方式已对照本机安装包的 `scripts/app_server.py`、前端请求及 AI 角色清单核实。示例路径为安装包相对路径。本次核对未发起新的模型请求。

## 场景建议

- **材料出题与组卷**用一个轻量「出题助手」。应用解析材料并保留页码、章节和片段标识，按范围和题量分批送给 AI。收到最终结果后校验 JSON、题型、数量、答案、分值和来源，校验通过后写入试卷。材料不足时要求模型明确返回缺口。试卷编辑、统计和 Word/PDF 导出由应用负责。
- **从企业知识库或业务系统取材后再出题**分两步。取材用有相应授权的普通 Agent 和连接器，出题用轻量角色，只接收取回的必要材料和来源。需要重跑时，可以复用已确认的取材结果。
- **已有专家或技能流程需要复用**时，选普通 Agent 并显式指定所需配置。多个角色确实要在同一轮协作时再用 Team。单纯为应用固定人设、语言或 JSON 格式，用轻量角色即可。

联调时从市场启动应用，验证真实模型返回、结构校验失败、超时或取消、刷新后的会话复用，以及停止后的会话清理。把真实模型联调、协议样本验证和页面检查分别记录。

文档日期 2026-12-10
