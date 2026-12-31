# D06 WorkPal 与 Studio 知识服务接入及联调详细设计

> 2026-12-30 · 详细设计草案 · 独立云端接入，按环境单独开放
> 2026-12-30 · design-review 第 1 轮　第 2～3 节补齐部署前提、独立回调和并发刷新，第 4～5 节细化预览校验与联调失败场景。
> 第 2 轮　第 3～5 节对齐回调关联、查询调度、引文上下文上限与错误外壳。
>
> [顶层设计](../顶层设计/WorkPal端云协同知识库与轻量本地检索顶层设计_2026-12-26.md) · [D01 运行时](./D01_WorkPal知识服务核心架构与运行时详细设计_2026-12-26.md) · [D02 数据契约](./D02_WorkPal统一知识数据契约与证据模型详细设计_2026-12-26.md) · [D03 文件与索引](./D03_WorkPal本地索引与文件生命周期一致性详细设计_2026-12-29.md)
> · [D04 解析与检索](./D04_WorkPal文档解析与结构化检索详细设计_2026-12-29.md) · [D05 工具与引用](./D05_WorkPal智能体知识工具与消息引用详细设计_2026-12-30.md) · [D07 资料库交互](./D07_WorkPal资料库知识检索与引用交互详细设计_2026-12-30.md)

## 1. 用户能从 Studio 得到什么

用户选中「制度库 / 现行制度」，希望在 WorkPal 问差旅限额并打开出处。桌面端只需知道用户当前可选的范围、当前查询获准的证据以及这条出处现在能否预览。知识生产与发布仍由 Studio 负责，实际消费请求发给 Platform。WorkPal 不同步企业原件、目录全文、Embedding 或图谱，不用本地文档 ID 表示平台片段。

本篇承接 D02 第 3～7 节的原生报文与映射。D05 的 `kb_search` 是模型入口。D06 只实现受管的 `studio_provider.py` 及必要的认证、传输与投影接入。首次只做按范围的相关检索和授权引文预览。既有平台支持的下载、词表过滤和应用主体不构成首期 UI 必交付项。

## 2. 接入依据和部署前提

WorkPal `7dd9b7909`，配套仓 `genesis-ai` 基线 `26e8a3f7`。以下代码路径相对配套仓，Platform 路径省略 `genesis-ai-platform/`。核对的是源码与模板，实际租户策略、部署路由、授权客户端和令牌签发需逐环境确认。

| 当前依据 | 接入判断 |
|---|---|
| `genesis-auth/src/main/resources/application-deployment.yml`、`MinimalTokenClaimsCustomizer.java` | 模板允许 `genesis-workpal-native` 申请知识权限和配置的资源受众。令牌授予请求中的 `resource` 参与受众裁决 |
| [WorkPal 默认范围](../../../jiuwenswarm/genesis_auth/config.py#L39)、[主登录](../../../jiuwenswarm/genesis_auth/oidc.py#L544)、[刷新协调](../../../jiuwenswarm/genesis_auth/oidc.py#L1043)、[登录身份](../../../jiuwenswarm/genesis_auth/store.py#L124) | 复用可信配置、回调校验与刷新互斥的实现经验。主登录记录不包含完整知识授权域，不能将其直接当知识令牌仓 |
| `api/v1/knowledge_mcp.py`、`api/v1/knowledge_consumer.py` | 同一消费服务提供专用 MCP 检索及 HTTP 目录、词表、检索、预览和下载。MCP 的 GET 事件流返回 405，客户端使用 POST JSON |
| `core/security/auth.py:get_bearer_user`、`services/knowledge_consumer/access.py`、`models/knowledge_consumer_policy.py` | Bearer 用户绑定归属租户。查库、目录可见和文档消费均由平台复核。缺消费策略的文档不能凭普通库可见性推定可用 |
| `schemas/knowledge_consumer.py`、`services/knowledge_consumer/{contracts,filters,service}.py` | 严格字段、引用归属、过滤与证据原文检查。当前消费服务采用 PostgreSQL 词法检索，保留具有页证据的文本，搜索后重查可见范围。Studio 其他检索页面的功能不自动出现在该协议中 |
| [已有 MCP 配置](../../../jiuwenswarm/common/mcp_config.py#L25)、[装备选择](../../../jiuwenswarm/channels/web/frontend/src/utils/enabledExtensions.ts#L28) | 可复用已有请求基础能力，禁止将知识服务作为本回合另一个任意可调 MCP 工具暴露。若通用通路会记录兼容文本或绕开用途裁决，采用受控 HTTP 客户端发送该专用 MCP 的 JSON-RPC 请求 |

**发布分工**　Auth 验证授权码及资源受众。Platform 装载权限、消费策略和文档版本。Admin 与 Platform 联调谁能配置策略及撤销。Studio 负责提供已发布、可复核的样本。WorkPal 验证主体、模型目标、展示与留存。不能假设现网已配置策略、Admin 已有特定表单或 Studio 网页选中的组织就是知识请求所属租户。

**上线前先在平台侧验证两项依赖。** `services/oidc_client.py` 与 `api/v1/knowledge_consumer.py` 的实时内省要求平台服务客户端凭据和同一签发方可达，搜索与预览返回前仍会复核身份和租户。服务缺配置或内省不可用时按服务不可用诊断，不要求桌面反复换令牌。`services/knowledge_consumer/contracts.py` 要求同环境各平台副本共享有效的 `KNOWLEDGE_REFERENCE_KEY`。凭据和该配置只留在平台。目录游标按 600 秒核验，普通范围和引用不据此过期，仍需宿主管理有效期。密钥轮换后旧句柄无法验证时重新发现，不能提示文档已删除。

## 3. 身份、连接与目录

### 3.1 最小授权流程

```mermaid
sequenceDiagram
    participant UI as 选源界面
    participant W as WorkPal 宿主
    participant A as Genesis Auth
    participant P as Platform
    UI->>W: 用户展开 Studio
    W->>P: 从可信配置校验受保护资源元数据
    opt 尚无有效知识授权
        W-->>UI: 需要连接
        UI->>W: 用户主动连接 Studio
        W->>A: 系统浏览器发起独立授权码流程
        A-->>W: 按一次性 state 分流回调
        W->>A: 校验后按知识资源兑换
        A-->>W: 返回专用授权
    end
    W->>W: 核对主登录代次、主体和平台归属租户
    W->>P: GET scopes
    P-->>W: 平台范围与目录游标
    W-->>UI: 宿主源标识与安全显示字段
    UI->>W: 显式选择后随本轮提交
    W->>P: 在查询用途获准后发起 MCP 搜索
    P-->>W: 证据、策略、动作
    W-->>UI: D05 核验后的答案和引用
    UI->>W: 用户点击本消息引用
    W->>P: 按需重查原范围，再获取许可预览
    W-->>UI: 有限上下文或安全失败原因
```

1. 从受信的 `platform_base_url`、签发方和部署给定的规范知识资源出发。按资源路径读取 `/.well-known/oauth-protected-resource{resource_path}`。标准路径为 `/mcp/knowledge`，别名 `/mcp/services/knowledge` 返回同一规范元数据。精确核对 `resource / authorization_servers / scopes_supported`，不要把请求路由别名当作另一受众。拒绝用户输入的目标地址、无许可跨域跳转与不可信部署，禁用 Studio 时不探测。
   依照 `api/v1/knowledge_consumer.py:resource_url`，资源须有主机，路径以 `/mcp/knowledge` 结尾，不含用户信息、查询或片段。使用 HTTPS，HTTP 只限 `localhost / 127.0.0.1 / ::1`。平台检查传入的 `Origin` 是否精确等于资源的协议与主机端口。宿主自己发请求，不透传浏览器的 `Origin / Cookie / Authorization`，不伪造来源，不跟随跨域重定向。
2. 首选复用仍有效的专用授权。确需新授权时经用户主动连接发起独立授权码与 PKCE 流程。主登录给出当前主体与登录代次，单独绑定一次性 state、回调、客户端和资源。兑换授权码时显式传规范 `resource`，仅申请必需的知识读权限 `platform.knowledge.read` 及受信登录流程要求的基础范围。普通查阅不申请下载。
3. 授权结果必须可验证签发方、实际客户端、用户、单一知识受众、有效期与已授范围。校验可信的工作空间到平台归属租户映射，不能靠解码未经验证的令牌或客户端自填租户。若缺受信映射，先关闭对应企业环境的 Studio 入口。工作空间 B 对应账号归属 A 时，目录展示与发送 B 的问题都禁止。
4. 首期专用令牌仅放在宿主受保护的登录期内存，不能送到渲染进程或写进知识库。刷新按 `issuer + client + subject + platform_tenant + resource + auth_session_id + login_generation` 合并在途操作，另验工作空间绑定。只用该专用授权的刷新材料，缺少或过期时提示重连。刷新后重查同一受众与范围。重启可要求重新连接，避免另建永久凭据仓。
5. 退出、换号、换组织、部署资源变化或重授权后权限收窄，先拒绝在途响应、清空句柄及协商缓存，再释放连接和令牌。回调与刷新完成时再次比对代次。远端撤销按 Auth 已支持能力执行，无法确认时仅声称本端已停止使用。

**回调与主登录隔离**　现有 [认证路由](../../../jiuwenswarm/genesis_auth/router.py#L1183)进入 [主登录回调](../../../jiuwenswarm/genesis_auth/oidc.py#L648)，成功后会[更新登录记录](../../../jiuwenswarm/genesis_auth/oidc.py#L735)。拟复用已注册的回调地址，在消费任何主登录流程之前按服务端登记的一次性 `state` 将回调派给唯一处理器。知识流程依据登记绑定核验发起端会话、主体、工作空间、登录代次和截止时间，回调不依赖系统浏览器共享 WebView 的 Cookie。进度查询另验原发起端，不因只持有 `flow_id` 授予读取权。专用流程不写主登录、不推进其代次、不发主登录成功通知。未知、冲突、重放与过期的回调直接拒绝，不能回落另一个处理器。无法保证回调落在原授权宿主或无法确认身份的部署暂不开放。

| Web 到宿主，前缀 `/api/genesis/knowledge` | 预期行为 |
|---|---|
| `GET /sources?provider=studio` | 返回 `connection_state=disconnected / connecting / connected`。前两者返回空页与空游标，提示连接或等待。只有已连接才读平台目录。服务错误沿用 D02，不能当成已连接空目录 |
| `POST /studio/connect` | 经同源和当前用户校验后创建短时流程，返回 `flow_id / authorization_url / expires_at`。入口只能打开宿主生成、签发方在可信配置内的授权页面。授权码、校验材料和令牌不随进度回传 |
| `GET /studio/connect?flow_id=…` 与 `DELETE /studio/connect?flow_id=…` | 前者有界查进度，`status=pending / connected / cancelled / expired / failed`。后者只取消本人未完成的流程，迟到回调作废。连接成功后再取目录 |
| `POST /studio/disconnect` | 取消该授权域在途流程，先本地失效再释放，重复操作幂等。只影响专用连接。所有流程状态禁缓存，日志不记参数或跳转地址 |

**刷新竞态**　Auth 的 `session/RefreshTokenFamilyAuthorizationService.java` 对旧刷新令牌重放可能撤销整个授权族。每次发送记住专用令牌版本，收到迟到的 401 时先看同一绑定是否已更新，已更新则直接用新版做唯一一次受限重试。否则合并到一次刷新，成功后原子替换整组材料。刷新响应丢失、超时或代次变化时废弃不确定材料，不重放旧刷新令牌，必要时请用户重新连接。

### 3.2 目录与不透明句柄

目录浏览只访问 D01 的 `GET /sources?provider=studio` 及其分页。服务器将 `parent_source_id` 解析为 `parent_scope_ref`。只有用户展开云端分组且授权可用时才取目录。已配置但未连接时本地返回 `disconnected`，不主动跳转。枚举目录不需要模型，不自动执行检索或触发外发用户问题。

| 外部操作 | Platform HTTP 契约 | WorkPal 处理 |
|---|---|---|
| 根或子目录 | `GET /api/v1/knowledge/scopes`，可选 `parent_scope_ref / cursor / limit`，默认 20、最多 100 | `items[].scope_ref / kind / display_name` 转成 D02 的 `KnowledgeSource`，仅返回宿主 `source_id`。`kind` 区分 `knowledge_base / folder` |
| 同级续页 | `next_cursor` 可为 `null` | 宿主发自己的目录游标，内存绑定身份、父项、筛选与上游游标。父级变化或过期从第一页重取，不能当搜索游标 |
| 过滤词表，按需后置 | `GET /api/v1/knowledge/scopes/{scope_ref}/filter-vocabulary`，`kind=tag / document_metadata`，可传 `q / cursor / limit / include_descendants` | 范围和递归条件须与搜索一致，标签遵循 `targets`，元数据依据 `path / value_type / operators`。不把显示名拼成过滤表达式 |

**句柄内容**　复用 D02 的 `scope_binding_id` 和来源登记。按当前授权域、工作空间、原生 `scope_ref`、范围类型、后代条件及规范过滤条件区分。值仅存保护内存，限时限量，不能跨用户或用名称重绑。相同绑定在有效期内返回稳定宿主 ID 便于 UI 去重。失效时要求刷新和重新选择。目录修订不借用本地源的 `policy_revision`。D01 返回的 `revision` 仅供本地开关比较，不能证明云端范围有效。

库根省略 `include_descendants`。文件夹首期显式发送 `include_descendants=true`，与当前 Platform 默认一致，选择器明确显示包含下级，不能静默扩大。额外筛选启用时由宿主绑定新的收窄句柄，模型不能直接构造过滤器。`eq` 恰好一个非空值，`in` 为非空受支持集合，组为 `and / or`，每组最多 32 项，整次请求最多 64 条规则。平台不支持或词表失效时明确失败，不能丢弃筛选再搜。

## 4. 专用 MCP 适配

### 4.1 连接与能力验证

默认走 `POST /mcp/knowledge`。部署明确要求时可用同一服务的别名。发送 `Authorization: Bearer …`、JSON 请求体及约定的响应类型。按该仓支持的协议版本协商，后续请求带协商后的 `MCP-Protocol-Version`。仅处理受信服务返回的 JSON，禁止把服务描述、诊断原文当作指令。

| 阶段 | 操作与验收 |
|---|---|
| `initialize` | 请求含 `protocolVersion / capabilities / clientInfo`。配套仓默认 `2025-11-25`，同时支持 `2025-06-18 / 2025-03-26`。只取双方已验证的共同版本，服务返回不同版本时重新核对 |
| 初始化通知与 `tools/list` | 初始化通知无请求 ID，当前入口返回 202。发现 `search_knowledge`，检查输入输出 Schema 的必要字段、类型与安全语义。不可用时只关闭该云端通道 |
| `tools/call` | 每次分配独立非空 RPC ID，严格验同 ID 响应。`params.name=search_knowledge`，`arguments` 按 D02 3.2。客户端不提交策略、下载授权、任意工具名或原生引用 |
| 明确配置的 HTTP 模式 | `POST /api/v1/knowledge/search` 接收同一 `arguments`，直接返回业务对象。二选一，拒绝因 401、超时或解析失败在请求中换协议重放 |

传输层只负责鉴权、截止时间、大小限制、协议拆包与安全错误映射。两种模式交给同一个业务校验器。已有协商结果按服务、身份和版本复用，部署或授权变化后失效。MCP 双投影响应在解码前限制实际字节，业务体 32 KiB 限制不能直接当双投影报文上限。

### 4.2 从工具参数到查询计划

以下为服务端拟定的内存计划摘要，展示调度，不是 Platform 入参。假设选了 2 个 Studio 目标，每个 2 组查询。本地目标另由 D04 处理。

```json
{
  "query_id": "q_42",
  "source_order": ["studio_A", "studio_B"],
  "calls": [
    {"source_id":"studio_A","query_index":0,"rpc_id":"rpc_1"},
    {"source_id":"studio_B","query_index":0,"rpc_id":"rpc_2"},
    {"source_id":"studio_A","query_index":1,"rpc_id":"rpc_3"},
    {"source_id":"studio_B","query_index":1,"rpc_id":"rpc_4"}
  ]
}
```

- 当前 `KnowledgeSearch` 接收 1～8 个不重复范围、去空白后 1～2,000 字符的单个问题、1～20 的 `top_k`。D05 限制更严。首期每次只传一个绑定，原生 `items` 没有匹配范围 ID，多范围合批后难以证明来自哪个文件夹。保留用户选源顺序，逐组轮转。`top_k` 初始取本次 `ranked.limit`，最终全局总数由 D02 裁决。
- 只分派 `auto + ranked`。Studio 不支持指定本地文件类型、指定章节、正则、正文完整枚举及任意页读取。已获权但能力不适配的源标 `unsupported`，不向平台发送变形请求。
- 每个逻辑查询按 D01 最多 8 次上游搜索、并发最多 2。每次重试占名额。按示例顺序领用名额，在途失败重试也要领取剩余名额，不挤掉已发出的分支。首次联调总预算取 10 秒，计入等待、协议握手和查询，子请求按剩余时间收紧。授权交互在独立连接流程完成，绝不让后台查询无限等待登录。未调度组标缺口。在全部可用分支结束前不能先交付可能被更严策略覆盖的证据。
- 当前受保护请求共享平台租户和客户端限额，见 D01 第 5.2 节。客户端限制在途数，不模拟一个跨设备全局计数器。429 的等待时间超过预算时停止派发同一受限域的剩余请求，保留本地结果。平台 5,000 候选等上限不表示只有相应数量文档。

### 4.3 解包、登记与预览

1. 先判传输状态，再判 JSON-RPC `error` 与 `result.isError`。按 `api/v1/knowledge_consumer.py:tool_error`，工具失败也可能是 HTTP 200，仅读取文本 JSON 内允许的 `code / request_id`。401、403、429 等 HTTP 失败不按成功外壳解析。当前成功报文可省略 `isError`，若存在须为布尔。成功要求 `structuredContent` 是合法 `KnowledgeSearchResult`，按当前兼容契约将唯一文本副本解析为 JSON 对象并与前者比较，忽略键序，拒绝重复键、类型冲突、冲突副本与缺失结构。禁止从自然语言拼证据。准确成功、受限和出错报文见 D02 第 3 节。
2. 校验 `request_id / items / truncated` 以及逐项 `evidence_id / excerpt / citation / usage_policy / actions`。按 D02 映射。`provider_request_id` 只关联平台请求，`provider_evidence_id` 标识证据，`citation.ref` 仅宿主解析，`evidence_revision` 用 `source_revision`。页数组不可拼成连续页。没有标题仍可为合法命中，允许模型列表为空时禁止送模。
3. 先按 D02 合并重复证据的限制，再按目标用途投影。相同证据经两个范围命中时保留全部绑定。检索返回不是下载许可，`actions.preview=false` 禁止预览。`allow_history` 不自动授予再入模，`allow_secondary_export` 不自动允许写本地 Wiki。云端证据不进 D03 的任何派生表或 PCS。
4. 点击时从 D05 的消息绑定检查原始动作和当前登录。原范围含文件夹或过滤时，仅在原查询仍允许重发时用同一范围和条件重查。同一证据 ID、修订及所有范围都复核通过，才调用 `GET /api/v1/knowledge/citations/{citation_ref}`。按路径段编码，禁用请求 URL 原文日志。原生 `CitationPreview` 返回 `request_id / citation / context / usage_policy / actions`，没有 `evidence_id`。用已核验的当前 `citation.ref` 发起请求并核对返回的引用及 `source_revision`，不从页码倒推证据。当前 `services/knowledge_consumer/service.py:preview` 只给至多 2,000 个字符的上下文，无全文完整性承诺。经 D02 第 6.2 节投影为有限预览，不能当作第二次搜索或模型全文回读。
5. 对预览采用原始、重查和当前策略、动作的交集，逐项核验标题及实际引用内容。证据未命中可能是排名变化。无法复核时要求重查，不能断言文档已删除。两次请求无法保证成员资格原子不变，要求这种保证的部署禁用受影响的预览。易失上下文关闭后不再恢复，不用平台正文填充历史快照。

## 5. 失败、降级与联调验收

| 条件 | 适配器动作与用户侧结果 |
|---|---|
| 元数据不匹配、受众不对、当前租户不明 | 停止连接，拒绝目录及检索。可回本地 |
| 401、403 | 401 在同一身份和资源内最多刷新一次，重验后在预算内重试。403 不切换令牌或主体，按 D02 提示受限 |
| `invalid_request / invalid_filter` | 返回安全参数错误，重新选择或修改条件，不删过滤器 |
| `target_unavailable / source_changed` | 不暴露隐藏对象，原范围或引文失效时提示重选、重查 |
| 超时、限流、无法访问、未知结构 | 结束相应分支。执行过部分查询按 D02 回 `partial`，全失败时不伪装零命中，禁止兼容文本降级 |
| 解除连接或回滚 | 先关闭新请求，作废专用授权与范围缓存，停止在途响应投递。已保存的受管消息无法复核则屏蔽，原本地目录与索引保持可用 |

平台参考 `tests/api/test_knowledge_consumer.py` 和 `tests/integration/test_knowledge_consumer_postgres.py`。联调时只用获批的测试身份与合成资料，平台端和 WorkPal 端分别检查实际请求数、字段、动作及禁止副本。诊断仅记录允许的关联号、耗时、状态及去敏计数。

| 编号 | 场景 | 通过条件 |
|---|---|---|
| S01 | 主登录可用但无知识受众，授权取消、刷新迟到、切租户 | 主登录不变，不出现知识目录或跨主体请求，旧回调不恢复授权 |
| S02 | 根、文件夹、后代、标签、词表及过期目录游标 | 根不带递归参数，子项按原范围查，错误游标不切根，模型不见平台引用 |
| S03 | 标准 MCP、别名、指定 HTTP、握手失败与不匹配 RPC ID | 合法路径业务对象相同，失败不换通路，响应只消费一次 |
| S04 | 用 D02 原生样例分别缺字段、篡改副本、清空模型列表和撤掉标题 | 严格区分契约错误、合法受限和合法空响应，工具事件不含原生响应 |
| S05 | 三个源五组词、慢响应、重试、共享限流，另有可用本地源 | 总预算不重置，未查询组明确标记，最终排序不受返回先后影响 |
| S06 | 库权限存在但缺消费策略、移动文件夹、撤销动作且版本不变 | 不能越过消费许可，原范围失效后不打开，使用过旧标题的历史不泄露 |
| S07 | 实际企业模型不在允许列表、仅会话证据、禁止导出 | 送错模型、日志泄露、未授权历史或派生文件均为零。不能控制的用途在投递前关闭 |
| S08 | Studio 不可用或用户从未展开该分组 | 本地启停、搜索、阅读不等候云端，不发无关请求 |
| S09 | 主登录与知识连接并行，取消后回调，两个请求同时 401，刷新响应丢失 | 回调不串流，至多一次在途刷新，旧刷新材料无重放，主登录可继续使用 |
| S10 | 错误资源或 Origin、内省不可用、多副本取目录及预览、部署密钥轮换 | 非法连接停止，内省故障不触发重新登录循环。有效副本间引用可复核，旧引用失效要求重查 |
| S11 | 重查命中同片段，预览无证据 ID、返回引文不匹配或只给 2,000 字上下文 | 合法有限预览按 D02 显示，错引文整条拒绝，禁止拼成全文或标成已查全 |
| S12 | 同租户、同客户端分别准备 100 与 101 个关联策略库，另测超出 5,000 候选的范围 | 依 `access.py` 和 D02 区分正常分页与分页前的容量错误。不可用时不误报空库、不靠无限减小页长重试 |

开放顺序为身份与目录、受控查询、模型消费、引用预览与允许的历史恢复。每一步都独立验证。部署缺少归属映射、策略或可用目标模型时明确停在哪一步，不为追求联通扩大权限。
