---
type: D
files: []
id: D-20261229-1100-unified-model-selection-and-workpal-defaults
title: 统一模型体系与多模态直选、启元平台多模态网关协同及 WorkPal 独立安装默认配置设计方案
slug: unified-model-selection-and-workpal-defaults
status: draft
stage: proposals
author: caoshouling
author_email: 1046757614@qq.com
reviewers: []
created: 2026-12-29
updated: 2026-12-29
domain: core
modules:
  - jiuwenswarm/genesis_models
  - jiuwenswarm/genesis_defaults
  - jiuwenswarm/common
  - jiuwenswarm/server/runtime/gateway_adapter
  - jiuwenswarm/server/personal_context
  - jiuwenswarm/agents/harness/common/tools
  - jiuwenswarm/channels/web/frontend/src/genesis/models
  - jiuwenswarm/channels/web/frontend/src/features/settings
  - genesis-ai/genesis-ai-platform/api/v1
  - genesis-ai/genesis-ai-platform/schemas
  - genesis-ai/genesis-ai-platform/services/model_platform
tags:
  - model-catalog
  - multimodal
  - genesis-platform
  - ux
  - workpal-defaults
  - installation
scope: WorkPal 统一模型选择体验与多模态引用架构、启元平台 WorkPal 模型网关多模态理解/生成扩展、弹窗下拉层级修复，以及 WorkPal 独立安装默认配置体系（19 项产品默认设置）
related: []
---

# 统一模型体系与多模态直选、启元平台多模态网关协同及 WorkPal 独立安装默认配置设计方案

## 1. 设计定位与阅读说明

本方案面向开发落地（总体 + 详细设计深度），系统解决两大紧密耦合的产品与工程问题：

1. **统一模型选择与多模态能力贯通（含启元 AI 平台网关协同）**：消除「主模型池（启元 AI 组织/个人模型 + 本地自定义模型）」与「多模态模型目录 / 话题推荐 / 知识整理与辅助视觉」的割裂与重复配置，修复弹窗内下拉菜单层级遮挡缺陷，并在不引入额外性能开销的前提下，让启元 AI 返回的多模态理解（含图片/音频/视频）与生成（生图/生视频）模型直接可过滤、可直选、可安全调用。
2. **WorkPal 独立安装默认配置体系**：通过独立配置文件 `workpal-defaults.json` 与 `jiuwenswarm/genesis_defaults/` 隔离加载层承载 19 项开箱即用的产品默认设置，最小化对上游 `config.yaml` / `.env.template` 的合并冲突，不破坏老用户既有配置；并与部分一联动，优雅解决「图片处理默认开启」对有效视觉模型绑定的强前置约束。

阅读顺序：第 2–3 章明确已核实的问题事实、目标与前提；第 4 章阐述核心架构与关键取舍；第 5 章给出双仓数据结构、API/RPC 契约、状态机、UI 交互与安全性能设计；第 6–9 章明确跨仓实施顺序、滚动升级兼容策略、验收条件与残余风险。

---

## 2. 背景、目标与范围

### 2.1 背景与问题（源码实证）

1. **模型资产池与消费场景割裂，重复配置体验差**：
   - WorkPal 底层存在两套独立模型表：通用模型池（`models.defaults` + 运行时叠加的 `genesis-platform` 启元模型）与多模态目录（`config.yaml` 的 `multimodal.models`，每条以 `mm_<uuid>` 持久化独立连接快照）。
   - 「设置 → 智能体 → 工具（图片处理 / 音频处理 / 视频理解 / 视频生成 / 图像生成）」的下拉仅读取 `multimodal.models`，无法直选启元模型或主池本地模型；即便 `MultimodalModelDialog.tsx:168-185` 曾为「理解类」补过“从已有模型选择”，也仅是弹窗二次克隆，`multimodal_config_adapter.py:55` 保存时还 `pop("source_model_id")` 丢弃了来源引用；生图/生视频则完全无法复用已有模型。
   - 「设置 → 知识 → 个人上下文」的整理模型仍用旧 `ModelPicker` 且 RPC `personal_context.runtime.select_model` 仅接收脆弱数组下标 `model_index`（`host_api.py:1250`、`personalContextApi.ts:366`）；辅助视觉模型 `vision_model_ref` 用原生 `<Select>` 平铺全量模型，不区分启元/本地也不标注视觉能力，误选纯文本模型需白等 60 秒真图探测失败（`vision_config.py:114-163`）。
   - 「设置 → 常规 → 话题推荐」虽在 `topic_controls.py` 已支持 `genesis_*`，但首次开启与已有手动配置切换心智不统一，下拉缺少轻量推荐与清晰的来源分组标识。
2. **启元 AI 平台元数据丢弃、网关校验拦截与预算门禁缺口**：
   - **元数据丢弃**：启元平台 `schemas/worker_model_gateway.py:9-36` 的 `GatewayModel` 已返回 `capabilities`、`supports_multimodal`、`supports_vision_input`、`supports_audio_input`、`supports_audio_output`、`max_input_tokens`、`max_output_tokens`、`supports_reasoning`，但 WorkPal `jiuwenswarm/genesis_models/catalog.py:90-137` 反序列化时全部丢弃，且未向 `model_client_config` 写入 `supports_vision`，导致每次启动仍对启元模型触发多余的 `image_modality_warmup` 视觉盲探。
   - **多模态目录与类型缺口**：平台 `worker_gateway.py:221` 写死 `TenantModel.model_type == "chat"`，既漏掉了管理员配置的专属 `vision` 视觉模型（`CAPABILITY_TYPES` 含 `"vision"`），也未暴露平台 `ModelMediaInvocationService` 已完整支持的 `image`（生图）与 `video`（生视频）模型及对应网关端点。
   - **多模态调用链 4 处真实阻塞（源码核实）**：
     1. 平台 `schemas/worker_model_gateway.py:137` 的 `ChatMessage.content` 仅允许 `str | list[TextPart]`（`extra="forbid"`），拒绝 `image_url` / `input_audio` / `video_url`；
     2. 平台 `api/v1/worker_model_gateway.py:55,75` 的 `WorkerGatewayRoute` 全局写死 POST 请求体上限 `_MAX_CHAT_BODY_BYTES = 2MB`，无法承载多模态 Base64 负载；
     3. 平台 `services/model_platform/invocation_budget.py:74-77` 强拦截所有无专用计量器的多模态消息（`if _contains_multimodal_payload(messages) and counted_input_tokens is None: raise ChatInvocationBudgetError`），而 `image_input_count.py:19` 仅支持官方 MiniMax M3 / M3.1-Flash，且 `worker_gateway.py:372` 写死 `capability_type="chat"` 未触发视觉计量；
     4. WorkPal 侧 `proxy.py:40-67` 未放行 `video_tools.py:181` 实际发送的 `video_url` 部件；`image_tools.py:157` / `video_tools.py:95` 会把远程 `http(s)://` URL 直接塞给模型（与服务端禁外链防 SSRF 冲突）；且 5 个多模态工具均未在受管模式下注入 `X-WorkPal-Local-Call` 治理头（`genesis_governance/model_bridge.py:66-85`）。
3. **弹窗内 `UnifiedModelSelect` 下拉层级错误（图 4 现象）**：
   - `FormDrawer.css:4` 定义弹窗层 `z-index: 10000`（原生 `Select.css:50` 为 `10001`），而 `UnifiedModelSelect.css:67` 仅设 `z-index: 2600`，导致 Portal 挂载到 `document.body` 的下拉列表被压在弹窗底层。
4. **缺少 WorkPal 独立的安装默认配置机制**：
   - 当前仅有认证端点的 `genesis-env.json` 与托管治理的 `workpal-governance.json`，无面向产品开关的独立默认配置文件；19 项期望安装默认设置中 14 项与上游当前默认存在差异，分布于 `config.yaml`（15 项）、`.env`（2 项）、`<profile>/.personal_context/personal_context.yaml`（1 项）和强绑定约束的 `multimodal.tools.vision`（1 项）。

### 2.2 目标与关键场景

| 场景 / 触发条件 | 当前行为 | 目标行为 / 可观察变化 |
| --- | --- | --- |
| 登录启元 AI 后查看「设置 → 模型 → 模型」 | 仅展示工具调用/流式/上下文，启动期触发视觉盲探 | 展示平台下发的真实能力标签（视觉/音频/推理等）；`supports_vision` 直接写入运行态条目，跳过启动视觉盲探 |
| 打开「设置 → 模型 → 多模态模型」Tab | 仅显示本地手配 `multimodal.models`，看不到启元模型 | 上方只读分组展示「启元 AI 多模态模型（自动同步）」及当前工具绑定徽标；下方仅展示本地/手工多模态模型，不重复展示内部影子条目 |
| 在「智能体 → 图片处理 / 音频处理 / 视频理解 / 视频生成 / 图像生成」选模型 | 只能选 `multimodal.models`，选启元或本地主池模型需弹窗克隆，生图/生视频不可复用 | 点开下拉按「启元 AI 推荐（按能力/类型过滤）→ 本地已配置模型 → 展开全部模型 → 底部快捷新增」一步直选并绑定；切换后自动回收无引用的影子条目 |
| 在弹窗中打开 `UnifiedModelSelect`（图 4） | 下拉菜单压在弹窗底层无法点选 | 菜单稳定浮于弹窗之上（`z-index: 10002`），支持键盘导航且点击不误关弹窗 |
| 在「常规 → 话题推荐」切换或首次开启模型 | 首次配置与已开启态体验不统一 | 统一使用 `UnifiedModelSelect` 直选启元 AI 组织/个人模型或本地模型（推荐轻量模型），仍支持独立手配 |
| 在「知识 → 个人上下文」选整理模型或辅助视觉模型 | 整理模型按脆弱下标选择；辅助视觉模型平铺无能力标注 | 均升级为 `UnifiedModelSelect`：整理模型按稳定 `model_id` 绑定；辅助视觉模型优先过滤/标注视觉能力模型 |
| 实际调用启元视觉/音频/视频理解或生图/生视频工具 | 平台返 400/413/422 或 404；受管模式返 403 | 全链路打通：支持本地/远程图片视频安全内嵌、多模态保守预算兜底、受管头注入、异步轮询与流式产物下载 |
| 新用户安装 WorkPal 首次启动 | 14 项默认开关偏离产品预期 | 自动应用随包 `workpal-defaults.json`，19 项配置全部精准落位；图片处理在首次同步到启元视觉模型或配置首个视觉模型后一次性自动激活；老用户既有配置不被覆盖 |

### 2.3 本次范围与非目标

- **本次包含**：
  1. `genesis-ai-platform`：扩展 `/api/model-gateway/v1/models`（新增 `model_type` 及 `?include_media=true` 滚动兼容开关，纳入 `vision` / `image` / `video`）；扩展 `/api/model-gateway/v1/chat/completions`（放行受限 `image_url` / `input_audio` / `video_url`、按路由区分请求体上限、完善多模态预算两层计量策略并避免误杀未标注私有模型与纯音频输入）；新增薄封装媒体生成网关端点（`/images/generations`、`/videos`、`/videos/{task_id}`、`/videos/{task_id}/content`、`/media/tasks/{task_id}`、`/media/tasks/{task_id}/assets/{index}`）。
  2. `genesis-workpal` 后端：完整缓存启元能力画像并注入 `supports_vision`；隔离聊天池与专属视觉/媒体生成池；`MultimodalStore` 支持 `source_model_id` + `auto_managed` 自动 GC 与无锁重入/无二次加密的动态解析，以及 `tools.update` 一步绑定；本地代理新增 `video_url`、生图/生视频/媒体任务流式转发与按次现签受管治理头注入；客户端本机将远程图片/视频 URL 安全转内嵌 `data:` URI；`personal_context.runtime.select_model` 扩展支持 `model_id`；新增 `workpal-defaults.json` 与 `jiuwenswarm/genesis_defaults/` 覆盖 19 项默认配置与视觉两阶段自动激活。
  3. `genesis-workpal` 前端：修复 `UnifiedModelSelect` `z-index: 10002` 并升级能力过滤、分组、折叠全量、底部快捷新增与键盘可访问性；严格约束 `GenesisOrgModelsSection` 仅展示 `chat` 对话模型（防止非聊天模型出现“设为默认”）；改造多模态模型 Tab（新增 `GenesisMultimodalModelsSection`）、智能体 5 工具、话题推荐与个人上下文双选择器；对齐前端初始态与 `zh.json` / `en.json` 双语。
- **本次不包含**：
  - 启元平台实时音视频双工（WebSocket `realtime`）网关代理；
  - 启元平台音乐生成（`music_gen`）与新厂商原生 SDK；
  - 强制覆盖已初始化老用户的本地设置；
  - TUI / 移动端独立设置栈改造。

---

## 3. 设计约束、假设与待决问题

- **已确认约束与依赖**：
  1. **代码与文档隔离**（`AGENTS.md`）：WorkPal 核心逻辑收口在 `jiuwenswarm/genesis_models/`、`jiuwenswarm/genesis_defaults/` 与前端 `src/genesis/models/`；上游文件仅保留最小钩子。
  2. **启元平台鉴权与受管边界**（`core/modules/registry.py:244`、`api/v1/worker_model_gateway.py`）：`/api/model-gateway/v1/*` 统一走 `genesis-model-gateway` OIDC Bearer + 实时撤权校验；受管租户在发起推理/生成前必须执行 `_release_readonly_preflight_tx()` 与短事务 `record_gateway_link_short_tx()`；服务端绝不代取任意未校验外链。
  3. **多模态目录不变量**（`multimodal_models.py`）：`tools.<tool>.enabled == True` 必须具备有效 `model_id` 绑定；保留 `.env` 投影以兼容上游 5 个工具的运行期读取。
  4. **性能约束**：单次 `/models` 同步 + 120s 磁盘缓存，零额外网络 RTT；媒体下载全程流式 chunk 传输，不将大文件整包载入内存；读配置锁内绝不发网络请求。
  5. **双语约束**（`AGENTS.md`）：前端可见文案同步维护 `zh.json` 与 `en.json`。
- **关键假设**：
  - 启元平台 `ModelInvocationService` 的 OpenAI 兼容聊天适配器（`OpenAICompatibleChatAdapter` / `LiteLLMChatAdapter`）已原生透传 OpenAI 规范的 `content` 列表部件（`image_url` / `input_audio` / `video_url`），实施阶段在平台单测 V-02 实测核验。
  - 管理员在平台配置私有部署视觉模型时可能未勾选能力标签，因此前端提供折叠“显示其他模型”作为兜底。
- **待决问题**：无（三大核心决策——平台协同范围、未声明能力模型折叠策略、独立默认配置仅新装生效策略——已获用户确认）。

---

## 4. 总体方案与设计取舍

### 4.1 方案概览

系统由两条解耦的主链路组成：

1. **统一模型目录与多模态直选链路**：
   启元平台 `GET /api/model-gateway/v1/models?include_media=true` 单次下发含 `model_type`（`chat`/`vision`/`image`/`video`）与能力画像的完整目录 → WorkPal `GenesisModelCatalogService` 缓存并按类型投影到「对话池（仅 `chat`）」与「多模态/媒体池（`vision`/`image`/`video`）」→ 前端 `UnifiedModelSelect` 在各消费点按能力过滤、分组展示、折叠兜底、支持底部快捷新增 → 选中已有模型时后端记录 `source_model_id`（`auto_managed: true` 并在换绑后自动 GC），运行期动态解析代理地址与受管头，经本机代理流式转发至启元平台 `/chat/completions`、`/images/generations`、`/videos*`。
2. **WorkPal 独立安装默认配置链路**：
   随包交付 `workpal-defaults.json` → 首次安装 `prepare_workspace()` 拷贝上游模板后，由 `genesis_defaults` 一次性覆写 `config.yaml` 与 `.env`；`PersonalContextHostAPI` 首次落盘时读取同一配置源；运行时缺省回退统一对齐；第 19 项「图片处理」通过异步非阻塞两阶段状态机在首次获得可用视觉模型时一次性自动绑定开启。

```mermaid
flowchart LR
  subgraph Platform["启元平台 genesis-ai-platform (/api/model-gateway/v1)"]
    GWModels["GET /models?include_media=true\n(chat/vision/image/video + capabilities)"]
    GWChat["POST /chat/completions\n(text + image_url + input_audio + video_url\n+ 两层多模态预算计量)"]
    GWImg["POST /images/generations\nGET /media/tasks/:id & assets/:idx"]
    GWVid["POST /videos\nGET /videos/:id & /content"]
    InvSvc["ModelInvocationService"]
    MediaSvc["ModelMediaInvocationService"]
    GWChat --> InvSvc
    GWImg --> MediaSvc
    GWVid --> MediaSvc
  end

  subgraph WorkPalBackend["WorkPal 后端 (genesis-workpal)"]
    Catalog["GenesisModelCatalogService\n(120s缓存 + supports_vision注入\n+ chat/media 分池)"]
    Proxy["GenesisModelProxy\n(Loopback + OIDC自动轮换 + 流式转发\n+ 受管 X-WorkPal-Local-Call)"]
    MMStore["MultimodalStore\n(source_model_id动态解析\n+ auto_managed自动GC)"]
    Tools["5大多模态工具(本机URL转data:)\n+ Topic + PersonalContext(model_id)"]
    Defaults["genesis_defaults\n(workpal-defaults.json 首次覆写\n+ 视觉异步一次性激活)"]
    Catalog --> MMStore
    MMStore --> Tools
    Tools --> Proxy
    Defaults -.首次安装覆写.-> MMStore
  end

  subgraph WorkPalUI["WorkPal 前端"]
    ModelsTab["设置 -> 模型 & 多模态总览(去重展示)"]
    UnifiedPicker["UnifiedModelSelect\n(能力过滤 + 分组 + 折叠全量 + 快捷新增 + z-index 10002)"]
    ModelsTab --> UnifiedPicker
  end

  GWModels -->|"单次请求同步"| Catalog
  Proxy -->|"HTTPS + OIDC Bearer"| GWChat
  Proxy -->|"HTTPS + OIDC Bearer"| GWImg
  Proxy -->|"HTTPS + OIDC Bearer"| GWVid
  WorkPalUI <-->|"RPC /api/genesis/models"| WorkPalBackend
```

### 4.2 关键决策

#### D-01 多模态槽位采用「`source_model_id` 动态引用 + `auto_managed` 自动回收」
- **选择与依据**：保留 `multimodal.models` 的可选 `source_model_id` 与 `auto_managed: bool`。通过智能体下拉直选启元/主池模型时，后端自动创建或复用 `auto_managed: true` 的轻量引用条目；切换至其他模型后，在同一次事务中自动删除无任何工具引用的 `auto_managed` 影子条目，防止多模态列表出现僵尸卡片；运行期加载动态刷新源模型连接与最新本机代理凭证。
- **代价与成立条件**：`multimodal_models.py` 需放行 `source_model_id` 与 `auto_managed` 两个可选字段（向后兼容旧数据）；「多模态模型」Tab 下方自定义列表隐藏指向启元模型的 `auto_managed` 影子条目，统一在顶部「启元 AI 多模态模型」分区聚合显示其当前绑定的工具徽标，消除视觉重复。
- **相关候选**：R-01（静态拷贝快照）、R-02（废弃上游 `multimodal.models`）。

#### D-02 启元平台目录按 `?include_media=true` 滚动兼容，并按 `model_type` 分池投影
- **选择与依据**：平台 `GET /api/model-gateway/v1/models` 新增 `model_type: Literal["chat", "vision", "image", "video"]` 及查询参数 `include_media: bool = False`（旧版 WorkPal 不传参仅收到 `chat`，实现零风险滚动升级；新版 WorkPal 传 `include_media=true` 拉回全量 4 类模型）。WorkPal 侧严格分池：仅 `model_type == "chat"` 进入主对话池 `get_available_models()`；`vision` / `image` / `video` 仅进入多模态理解/生成池，防止生图/生视频或纯视觉模型污染聊天主选择器。
- **代价与成立条件**：对 `model_type in {"image", "video"}`，平台目录查询走 `_SUPPORTED_MEDIA_PROTOCOLS` 且跳过文本 `worker_input_token_limit` 校验，避免生图/生视频模型因未配文本上下文窗口被漏掉。

#### D-03 平台多模态理解采用「精确计量器优先 + 保守上界估算兜底」两层预算策略
- **选择与依据**：核查 `invocation_budget.py:74-77` 发现平台当前会拒绝除官方 MiniMax M3/M3.1-Flash 以外的所有多模态聊天请求。为在坚守窗口守恒与防爆仓不变量的前提下放开通用视觉/音频/视频理解模型，改为两层计量：
  1. 有精确供应商计量器（如 MiniMax 官方 `count_image_input_tokens`）→ 继续走精确计量；
  2. 无专用计量器 → 对文本部分走精确字符/Token 估算，对多模态部件按保守固定上界预留（图片按分辨率或 `detail` 档位：`low=512` / `high|auto=2048` tokens/张；音频按解码字节估算时长×`50 tokens/s`，保底 `256`；视频按解码字节估算保底 `4096` tokens/段，上限封顶），完成前置窗口守恒校验；实际计量账单仍由上游响应 `usage` 精确结算。
- **代价与成立条件**：保守上界可能对极小上下文窗口模型偏严格（但当前企业模型上下文窗口普遍 $\ge 32\text{K}$–$1\text{M}$，余量充裕）；同时通过网关层单请求多模态部件数与总字节上限硬保护防止异常放大。

#### D-04 启元平台媒体生成网关薄封装 `ModelMediaInvocationService` + 客户端流式下载
- **选择与依据**：直接复用平台已完备的 `ModelMediaInvocationService`（含配额预检、并发租约、SSRF 安全校验、分布式单飞锁轮询与本地/S3 存储流式代理），暴露与 WorkPal `video_gen_tools.py` / `gen_toolkits.py` 对齐的薄端点；状态 `"succeeded"` 规范化映射为 `"completed"`；产物全部通过安全流式下载端点取回（64KB chunk），不在 JSON 响应体塞大体积 Base64。
- **代价与成立条件**：生图/生视频创建端点走受管 `require_task=True` + 释放预查事务 + `gateway.link`；只读轮询与产物下载端点走 `require_task=False`（仅校流头与本人/同租户 `_load_authorized_task` 归属权），确保慢速异步任务在原任务流结束后仍能完成取回与落盘。

#### D-05 独立安装默认配置文件 `workpal-defaults.json` + 首次初始化覆写 + 非阻塞视觉自动激活
- **选择与依据**：采用与 `genesis-env.json` 同构的 `jiuwenswarm/resources/workpal-defaults.json` 和隔离模块 `jiuwenswarm/genesis_defaults/`，仅在新装首次初始化生成文件时写入，不覆盖老用户既有设置；第 19 项「图片处理」通过独立非阻塞回调（而非只读 `get_catalog()` 路径内同步写盘）+ 内存快路径短路 + `config_write_lock` Double-Check 完成一次性激活。

### 4.3 替代方案与排除理由

| 候选 / 关联决策 | 候选目的与关键差异 | 拒绝或暂缓原因 | 重新评估条件 |
| --- | --- | --- | --- |
| R-01 / D-01 继续静态拷贝快照 | 不改 `multimodal_models.py` schema | 丢弃来源引用，主模型变更/下线无法联动，且反复切换会在多模态列表遗留大量僵尸卡片 | 无 |
| R-02 / D-01 彻底删除 `multimodal.models` | 全部合并进 `models.defaults` | 上游 5 个工具、Realtime 语音及 MiniMax/Ark/DashScope/vLLM-Omni 专用生成协议均深度绑定 `multimodal` 目录，大改会导致严重上游同步冲突 | 上游自身废弃该目录时 |
| R-03 / D-03 在多模态聊天中直接关闭预算检查 | 改动最小 | 破坏平台上下文窗口守恒与防大上下文误扣费不变量，存在容量安全风险 | 无 |
| R-04 / D-05 直接改上游 `resources/config.yaml` 和 `.env.template` | 少建一个文件 | 每次同步上游产生大量冲突，无法覆盖独立 `personal_context.yaml`，且不支持交付渠道打包期定制 | 不再同步上游时 |

---

## 5. 详细设计

### 5.1 模块责任与关键不变量

| 模块 | 核心责任 | 不承担的责任 |
| --- | --- | --- |
| `genesis-ai-platform`: `schemas/worker_model_gateway.py`, `api/v1/worker_model_gateway.py`, `services/model_platform/worker_gateway.py`, `invocation_budget.py`, `invocation_service.py` | 暴露统一 4 类模型目录（支持 `?include_media=true`）；放行受限 `image_url`/`input_audio`/`video_url` 与按路径区分请求体上限；提供两层多模态预算计量；薄封装 `ModelMediaInvocationService` 提供生图/生视频与流式产物代理 | 不暴露上游 API Key/内网地址；不代取外链 URL |
| `jiuwenswarm/genesis_models/`: `catalog.py`, `proxy.py`, `router.py`, `proxy_headers.py`（新增） | 解析并缓存全量能力字段；注入 `model_client_config.supports_vision`；隔离聊天池与专属视觉/媒体生成池；本地代理透传 `video_url` 及 `/images/generations`、`/videos*`、`/media/tasks*`（流式 chunk 下载）；为多模态工具统一提供受管 `X-WorkPal-Local-Call` 头 | 不向 `config.yaml` 的 `models.defaults` 持久化启元模型 |
| `jiuwenswarm/common/`: `multimodal_models.py`, `multimodal_store.py`, `server/runtime/gateway_adapter/multimodal_config_adapter.py` | 放行 `source_model_id`、`auto_managed`、`vision_auto_enable_consumed` 与 `genesis-platform` 协议；加载期只读缓存动态解析源模型凭证；`tools.update` 一步直选绑定并 GC 无引用 `auto_managed` 条目 | 不在读锁内发网络请求；不写入空 `model_id` 的 `enabled: true` |
| `jiuwenswarm/agents/harness/common/tools/`: `image_tools.py`, `audio_tools.py`, `video_tools.py`, `gen_toolkits.py`, `visual_gen_tools.py`, `video_gen_tools.py` | 目标指向本机启元代理时：① 注入受管 `X-WorkPal-Local-Call` 头；② 本机下载远程 `http(s)://` 图片/视频并转内嵌 `data:` URI（校验上限）；③ `gen_toolkits` 新增 `genesis-platform` 后端对接代理生图/生视频 | 不硬编码平台域名或直接触碰 OIDC Token |
| `jiuwenswarm/server/personal_context/host_api.py` | `select_model` 扩展支持稳定 `model_id`；首次创建 `personal_context.yaml` 与未配置投影读取 `genesis_defaults` | 不破坏已有 `model_index` 旧调用方 |
| `jiuwenswarm/genesis_defaults/`（新增）& `resources/workpal-defaults.json` | 加载独立默认配置文件；在 `prepare_workspace()` 首次新建时覆写 `config.yaml`/`.env`；提供缺省回退查询与非阻塞视觉一次性自动激活 | 不覆盖已存在配置的老用户自定义值 |
| `frontend/src/genesis/models/` & `features/settings/` | 修复 `UnifiedModelSelect` `z-index: 10002` 并升级能力过滤、分组、折叠兜底、快捷新增与键盘导航；接入多模态 Tab、智能体 5 工具、话题推荐、个人上下文双选择器；同步双语 i18n | 不硬编码云端厂商模型白名单 |

**关键不变量（Invariants）**：
1. **I-1（对话池纯净性）**：`get_available_models()` 与聊天主模型选择器**仅含** `model_type == "chat"` 模型，绝不混入 `vision` / `image` / `video` 专用模型。
2. **I-2（零凭证落盘与动态代理绑定）**：OIDC Access Token 永不落盘；所有带 `source_model_id` 的多模态条目在加载时动态解析当前 `proxy_state` 与源模型配置，无静态凭证漂移。
3. **I-3（服务端零 SSRF 与严格负载边界）**：启元平台网关的 `image_url`、`video_url`、生图/生视频参考图均只接受校验过 MIME 与字节上限的 `data:...;base64,...` 内嵌数据，拒绝 `http(s)://` / `file://` 外链；`system`/`developer`/`assistant`/`tool` 角色禁止携带多模态部件。
4. **I-4（多模态启用完整性）**：持久化态 `multimodal.tools.<tool>.enabled == True` 必然对应非空 `model_id`；未具备视觉模型时保持 `enabled: False` + `vision_auto_enable_consumed: False`。
5. **I-5（老用户零侵扰与影子零残留）**：`workpal-defaults.json` 仅在新装首次初始化时写入；切换走 `auto_managed` 影子引用且无其他工具引用时在同一事务中原子清理。
6. **I-6（一次性自动激活不反复）**：`vision_auto_enable_consumed` 一旦置 `True`（自动激活成功或用户手工配置/关闭任意视觉操作），永不再次自动开启。

---

### 5.2 接口与数据结构契约

#### 5.2.1 启元平台目录契约（`GET /api/model-gateway/v1/models`）

- 查询参数：`include_media: bool = False`（缺省 `False` 仅返回 `model_type == "chat"` 兼容旧版 WorkPal；新版 WorkPal 请求 `?include_media=true` 返回 `model_type in ("chat", "vision", "image", "video")`）。
- `GatewayModel` 字段扩展（均带向后兼容默认值）：

| 字段 | 类型与默认值 | 约束 | 语义与作用域 |
| --- | --- | --- | --- |
| `model_type` | `Literal["chat", "vision", "image", "video"] = "chat"` | 仅开放这 4 类 | 主能力类型；WorkPal 据此分池 |
| `capabilities` | `list[str] = []` | `CAPABILITY_TYPES` 子集 | 平台生效能力标签（`chat/vision/audio/video/image` 等） |
| `supports_multimodal` | `bool = False` | 布尔 | 是否支持任意多模态能力 |
| `supports_vision_input` | `bool = False` | 布尔 | 是否支持图片输入（`model_type == "vision"` 时恒为 `True`） |
| `supports_audio_input` | `bool = False` | 布尔 | 是否支持音频输入 |
| `supports_audio_output` | `bool = False` | 布尔 | 是否支持音频输出 |
| `supports_video_input` | `bool = False` | 布尔（新增） | 是否支持视频理解输入（由 `capabilities` 含 `"video"` 或规格声明派生） |
| `supports_reference_image` | `bool = False` | 布尔（新增） | `image`/`video` 模型是否支持参考图输入 |
| `context_window` / `max_input_tokens` / `max_output_tokens` | `int \| None = None` | 正整数或空 | `image`/`video` 模型可为 `None` |

#### 5.2.2 启元平台多模态理解契约（`POST /api/model-gateway/v1/chat/completions`）

- 路由级请求体上限（修订 `WorkerGatewayRoute`）：按请求路径后缀分发上限：
  - `/chat/completions`：`24MB`（覆盖多图 / 音频 / 短视频 Base64，同时校验纯文本内容总字符数 $\le 2,000,000$ 字符防纯文本滥用）；
  - `/images/generations`、`POST /videos`：`24MB`；
  - 其余 POST 默认 `2MB`。
- `schemas/worker_model_gateway.py` 扩展（保持 `extra="forbid"`）：
  - `ImageUrlPart`：`type="image_url"`，`image_url: {url: data:image/(png|jpeg|jpg|webp|gif);base64,..., detail?: "auto"|"low"|"high"}`，解码后字节 $\le 10\text{MB}$；
  - `InputAudioPart`：`type="input_audio"`，`input_audio: {data: base64, format: "wav"|"mp3"|"m4a"|"ogg"|"flac"|"webm"}`，解码后字节 $\le 12\text{MB}$；
  - `VideoUrlPart`：`type="video_url"`，`video_url: {url: data:video/(mp4|webm|quicktime);base64,...}`，解码后字节 $\le 15\text{MB}$；
  - `ChatMessage.content` 扩展为 `str | list[Annotated[TextPart | ImageUrlPart | InputAudioPart | VideoUrlPart, Field(discriminator="type")]] | None`；单条消息最多 16 个非文本部件，整次请求最多 32 个非文本部件；仅 `role == "user"` 可携带非文本部件。
- `WorkerModelGateway._invocation_arguments` 校验与路由：
  - 允许 `model_type in ("chat", "vision")` 走 `/chat/completions`；对 `image`/`video` 生成型模型返回 HTTP 400；
  - **关键避免误杀规则**：`capability_type` 按模型自身 `model_type` 传递（`model_type == "vision"` 时传 `"vision"`，`model_type == "chat"` 时保持 `"chat"`），避免直接把含纯音频或未标注私有视觉模型的 `chat` 请求强改 `"vision"` 触发 `invocation_service.py:1553` 的硬拦截；同时在 `invocation_service.py` 中对任意含多模态 `messages` 的 `chat` / `vision` 调用统一尝试精确计量器（`count_image_input_tokens`），未命中时回落至 `estimate_multimodal_input_tokens_upper_bound(messages)` 保守上界值进入窗口守恒校验（仅当模型在平台被管理员**显式覆写** `supports_vision_input=false` / `supports_audio_input=false` 时才拒绝对应模态输入）。

#### 5.2.3 启元平台媒体生成网关契约（`/api/model-gateway/v1/`）

| 端点 | 受管门控 | 请求契约 | 成功响应契约 | 失败语义 |
| --- | --- | --- | --- | --- |
| `POST /images/generations` | `require_task=True` + 释放预查事务 + `gateway.link` | `{model: UUID, prompt: str(1..4000), negative_prompt?: str(<=2000), reference_images?: list[data:image/...](<=8), aspect_ratio?: str, resolution?: str, size?: str, n?: int(1..4)=1, seed?: int}` | `{id: str(task_id), status: "completed"\|"queued"\|"running"\|"failed", created: int, assets: [{asset_index: int, mime_type: str, size_bytes: int\|None, download_path: "/media/tasks/{id}/assets/{idx}"}], error?: {code, message}}` | `400` 参数/类型错、`403` 权限/治理拒、`404` 模型不存在、`413` 超限、`429` 配额/并发满、`502/503` 上游故障 |
| `POST /videos` | `require_task=True` + 释放预查事务 + `gateway.link` | `{model: UUID, prompt: str(1..7000), negative_prompt?: str(<=2000), aspect_ratio?: str, resolution?: str, duration?: int(4..15), generate_audio?: bool, first_frame_url?: data:image/..., last_frame_url?: data:image/..., reference_images?: list[data:image/...](<=8)}` | `{id: str(task_id), status: "queued"\|"running"\|"completed"\|"failed", created: int, error?: {code, message}}` | 同上；**提交超时绝不自动重试**（沿用 `create_video_task` 幂等语义） |
| `GET /videos/{task_id}` | `require_task=False`（校流头 + 本人/同租户归属） | Path `task_id: UUID` | `{id: str, status: "queued"\|"running"\|"completed"\|"failed"\|"cancelled"\|"expired", assets: [...], error?: {code, message}}` | `404` 非本人或不存在、`403` 越权 |
| `GET /videos/{task_id}/content` | `require_task=False` | Query `index: int = 0`（$\ge 0$） | `200 StreamingResponse`（64KB chunk，来自 `stream_task_asset`） | `404` 产物未就绪或已过期 |
| `GET /media/tasks/{task_id}` | `require_task=False` | Path `task_id: UUID` | 同 `GET /videos/{task_id}`（供异步生图轮询复用） | 同上 |
| `GET /media/tasks/{task_id}/assets/{index}` | `require_task=False` | Path `task_id: UUID`, `index: int`（$\ge 0$） | `200 StreamingResponse`（64KB chunk） | 同上 |

- **状态规范映射表**（`worker_model_gateway.py` 统一投影）：
  - `succeeded` → `completed`
  - `submit_uncertain` → `running`（供客户端继续轮询确认，不误判失败）
  - `queued` / `running` / `failed` / `cancelled` / `expired` → 原样透传。
- **注意 `ModelMediaInvocationService._resolve_media_context`**：需确认网关传入 `personal_context = (tenant_model.resource_scope == "user") and gateway.allow_personal`，严格服从受管个人池策略。

#### 5.2.4 WorkPal 后端扩展契约

1. **`jiuwenswarm/genesis_models/catalog.py`**：
   - `GenesisEnterpriseModel` 补齐：`model_type: str = "chat"`、`capabilities: list[str]`、`supports_multimodal: bool = False`、`supports_vision_input: bool | None = None`、`supports_audio_input: bool | None = None`、`supports_audio_output: bool | None = None`、`supports_video_input: bool | None = None`、`supports_reference_image: bool = False`、`max_input_tokens: int | None = None`、`max_output_tokens: int | None = None`、`supports_reasoning: bool = False`；
   - 请求平台时调用 `GET {base}/api/model-gateway/v1/models?include_media=true`（若旧平台忽略未知 query 参数仍返回 `chat` 列表，零破坏）；
   - `build_genesis_model_entry()`：当 `supports_vision_input is not None` 时写入 `model_client_config["supports_vision"] = model.supports_vision_input`，直接令 `image_modality_warmup` 跳过盲探；
   - `list_genesis_model_entries()` 仅返回 `model_type == "chat"`；新增 `list_genesis_multimodal_only_entries()` 返回 `model_type in {"vision", "image", "video"}` 的只读条目供多模态模块消费。
2. **`jiuwenswarm/genesis_models/proxy.py` & `router.py` & `proxy_headers.py`**：
   - `proxy.py` 的 `_normalize_content` 放行 `video_url`；`router.py` 的 `_MAX_CHAT_BODY_BYTES` 提升至 `24MB`；新增 `/v1/images/generations`、`/v1/videos`、`/v1/videos/{task_id}`、`/v1/videos/{task_id}/content`、`/v1/media/tasks/{task_id}`、`/v1/media/tasks/{task_id}/assets/{index}` 路由（严格正则校验 `task_id` 为 UUID、`index` 为非负整数）；下载端点全程用 `client.stream(...)` + 64KB chunk 流式写回 `handler.wfile`；
   - 新增 `proxy_headers.py` 提供 `build_genesis_proxy_headers(api_base, target_model, purpose)`，在受管模式下为 `image_tools`、`audio_tools`、`video_tools`、`gen_toolkits` 统一注入 `X-WorkPal-Local-Call` 头。**单次使用与重试并发规则**：因 `issue_per_call_handle()` 签发的是 single-use 句柄，所有含重试循环的工具（如 `image_tools.py` 的 `_RetryExecutor`）必须在**每次实际发起 HTTP 请求的 attempt 内部、且在主协程上下文中**重新签发并传入本次请求头，绝不在重试循环外复用旧句柄。
3. **`jiuwenswarm/common/multimodal_models.py` & `multimodal_store.py` & `multimodal_config_adapter.py`**：
   - `multimodal.models[]` 允许可选字段 `source_model_id: str | None` 与 `auto_managed: bool`（默认 `False`），顶级允许 `vision_auto_enable_consumed: bool`；生成类允许 `protocol == "genesis-platform"`；
   - `public_snapshot()` 对每条模型补充 `source_model_id: str | None`、`auto_managed: bool`、`source_available: bool`；
   - **无锁重入 & 无二次加密的动态刷新（`MultimodalStore._load()`）**：
     - 对 `source_model_id` 指向 `genesis_*`：仅读取本地 `genesis_models_cache.json`（`allow_network=False`）与 `get_local_proxy_config()` 动态刷新，不碰 `config_write_lock` 也不发网络请求；
     - 对 `source_model_id` 指向本地 `mdl_*`：**绝不在持有 `config_write_lock` 的 `_load()` 内部重入调用 `get_config()`**，而是直接读取当前已加载的 `raw["models"]["defaults"]`，经由与 `MultimodalStore` 同一解密链路 `_credentials(..., encrypt=False)` + 同目录 `.env` 变量展开得到明文连接（若源条目 `api_key` 为 `exec:` 引用式声明，则保留 `exec:` 引用字符串透传，不落盘明文、不二次加密）；
     - 源模型缺失时标记 `source_available = False` 而不抛致命错误；
   - `multimodal.tools.update` 新增可选参数 `source_model_id?: string`（与 `model_id` 互斥）：在单次事务中原子查找或新建 `auto_managed: True` 引用条目、绑定 `tools[tool_id].model_id`、并在换绑后 GC 掉无引用的原 `auto_managed` 条目；若 `tool_id == "vision"` 被用户手动修改，同步置 `vision_auto_enable_consumed = True`。
4. **`jiuwenswarm/server/personal_context/host_api.py`**：
   - 扩展 `select_model(self, model_index: int | None = None, *, model_id: str | None = None)`：优先按 `model_id` 在 `_host_models()` 中查找对应下标并落盘，保持对仅传 `model_index` 的旧调用 100% 兼容。
5. **客户端远程媒体 URL 安全内嵌（`image_tools.py` & `video_tools.py`）**：
   - 当 `api_base` 指向本地启元代理（`"/api/genesis/model-proxy/" in api_base`）且 `src` / `video_path` 为 `http(s)://` 外链时，在客户端本机通过受超时与体积上限保护的 `httpx`/`requests` 流式下载（图片 $\le 10\text{MB}$、视频 $\le 15\text{MB}$），转成 `data:<mime>;base64,...` 再发给本地代理，兼顾公网 URL 使用体验与平台服务端零 SSRF。

---

### 5.3 前端 UI / UX 与组件契约

1. **`UnifiedModelSelect`（`src/genesis/models/UnifiedModelSelect.tsx` & `.css`）**：
   - **修复图 4 层级缺陷**：`.unified-model-select__menu` 调整为 `z-index: 10002`（高于 `FormDrawer` `10000` 与 `Select` `10001`），菜单内点击与展开阻止冒泡至弹窗遮罩；
   - **扩展 Props**（完全向后兼容既有调用点）：
     - `capabilityFilter?: 'chat' | 'vision' | 'audio' | 'video' | 'visual_gen' | 'video_gen' | 'topic'`
     - `extraModels?: UnifiedModelOption[]`（用于合并 `multimodal.models` 专用条目及启元 `vision`/`image`/`video` 条目）
     - `onAddCustomModel?: () => void`、`addCustomModelLabel?: string`
     - `emptyOptionLabel?: string`（供辅助视觉模型提供「不使用」首项）
   - **分组排序与兜底交互**：
     1. 启元 AI 组织模型（匹配能力，带启元标识 + 能力胶囊，话题场景对 `flash`/`mini`/`lite` 标「推荐」）；
     2. 启元 AI 个人云端模型（匹配能力）；
     3. 本地已配置模型（主池匹配模型 + 多模态专用条目，标来源）；
     4. 折叠区 `显示其他模型（N）`（收纳未声明该能力的模型，点击原地展开，选中后展示温和提示“未声明支持此能力，若调用失败请切换模型”）；
     5. 底部粘性栏 `+ 手动新增模型配置...`（点击关闭下拉并打开手配弹窗）。
   - **键盘与无障碍**：支持 `ArrowUp`/`ArrowDown`/`Enter`/`Escape` 焦点导航，`aria-selected` / `aria-expanded` 完整；失效源模型展示明确行内提示（不只藏在 Tooltip）。
2. **四大消费页面与模型主 Tab 接入**：
   - **「设置 → 模型 → 模型」主 Tab（`GenesisOrgModelsSection.tsx`）**：严格过滤仅渲染 `model_type === 'chat'`（缺省视为 `'chat'`）的启元组织/个人模型，防止 `vision`/`image`/`video` 专用模型在主 Tab 出现“设为默认”对话模型按钮引发误设；卡片新增能力标签展示（视觉/音频/推理等）。
   - **「设置 → 模型 → 多模态模型」Tab（`MultimodalModelsSettings.tsx` + 新增 `GenesisMultimodalModelsSection.tsx`）**：顶部新增「启元 AI 多模态模型」只读区（过滤展示 `model_type !== 'chat' || supports_multimodal || supports_vision_input || supports_audio_input || supports_video_input`，并直接聚合展示其当前绑定的工具徽标如 `图片处理`）；下方「本地/自定义多模态模型」自动过滤 `auto_managed && source_model_id?.startsWith("genesis_")` 的影子条目；`MultimodalModelDialog` 对理解类与生成类**均提供**「从已有模型选择 / 手动配置新模型」双 Tab。
   - **「设置 → 智能体 → 工具（5 项）」**：替换为 `UnifiedModelSelect` 直选；选启元/主池模型走 `multimodal.tools.update({ tool_id, source_model_id })`，选已有专用条目走 `model_id`，点底部 `+ 手动新增模型配置...` 唤起 `MultimodalModelDialog(defaultCapability=tool)`。
   - **「设置 → 常规 → 话题推荐」**：统一在摘要栏与首次配置弹窗均使用 `UnifiedModelSelect(capabilityFilter="topic", onAddCustomModel=...)`，一步直选启元/本地模型。
   - **「设置 → 知识 → 个人上下文」**：整理模型改为 `UnifiedModelSelect` 并传稳定 `model_id`；辅助视觉模型改为 `UnifiedModelSelect(capabilityFilter="vision", emptyOptionLabel=...)`，合并主池与视觉多模态条目。

---

### 5.4 WorkPal 独立安装默认配置（19 项全量闭环）

#### 5.4.1 独立文件与加载优先级

- 随包默认配置：`jiuwenswarm/resources/workpal-defaults.json`；
- 加载模块：`jiuwenswarm/genesis_defaults/loader.py`，查找顺序：① 环境变量 `WORKPAL_DEFAULTS_PATH` → ② 打包安装目录 `workpal-defaults.json` → ③ 包内 `jiuwenswarm/resources/workpal-defaults.json`；JSON 非法或文件不可读时记录告警并回退内置安全字典，不阻断启动；
- 打包脚本（`scripts/build-electron-exe.ps1`、`scripts/build-electron-exe.sh`、`packaging/linux/common/build-payload.sh`）新增可选参数 `--WorkPalDefaultsPath` / `WORKPAL_DEFAULTS_PATH`，默认拷贝 `jiuwenswarm/resources/workpal-defaults.json`。

#### 5.4.2 19 项配置精确映射与兜底同步

| # | 设置项 | `workpal-defaults.json` 键路径 | 期望值 | 首次写入目标 | 缺省兜底对齐点 |
|---|---|---|---|---|---|
| 1 | 记忆管理 | `config_yaml.memory.builtin.jiuwen.portal.enabled` | `false` | `config.yaml` | 既有默认 `false` |
| 2 | DuckDuckGo 搜索 | `env.FREE_SEARCH_DDG_ENABLED` | `"true"` | `.env` | `utils.py:3059` 及 `search_tools.py` / `mcp_toolkits.py` / `config_service.py` 改读 `get_env_default()` |
| 3 | Bing 搜索 | `env.FREE_SEARCH_BING_ENABLED` | `"true"` | `.env` | 同 #2 |
| 4 | 技能自动检索 | `config_yaml.symphony.retrieval.enabled` | `true` | `config.yaml` | 首次写入落盘 |
| 5 | 本地技能自动演进与沉淀 | `config_yaml.react.evolution.skill_evolution` | `false` | `config.yaml` | 既有默认 `false` |
| 6 | 本地环境事实与任务经验自动演进 | `config_yaml.react.ttse.enabled` | `false` | `config.yaml` | 既有默认 `false` |
| 7 | 浏览器运行方式 | `config_yaml.browser.headless` | `false`（前台显示） | `config.yaml` | 首次写入落盘 |
| 8 | 浏览器决策 | `config_yaml.browser.decision.mode` | `"llm"`（仅 LLM） | `config.yaml` | 既有默认 `"llm"` |
| 9 | 启用个人上下文知识 | `personal_context.{master_enabled,collection_enabled,agent_use_enabled}` | `false` | `<profile>/.personal_context/personal_context.yaml` | `host_api.py:210,2104` 与前端 `personalContextStore.ts:26-27` 统一对齐 `false` |
| 10 | A2UI 界面生成 | `config_yaml.a2ui.enabled` | `true` | `config.yaml` | 首次写入落盘 |
| 11 | 启用轨迹诊断 | `config_yaml.trajectory_ui.{enabled,diagnosis_enabled}` | `true` | `config.yaml` | 联动写 `enabled: true` 保证轨迹采集 |
| 12 | 启用 Swarm Organization 界面 | `config_yaml.experimental.team_organization_ui_enabled` | `true` | `config.yaml` | 首次写入落盘 |
| 13 | 启用电脑操控 | `config_yaml.react.subagents.cua_agent.enabled` | `true` | `config.yaml` | 首次写入落盘（无驱动平台仍由 UI 硬件检测保护） |
| 14 | 启用工具检索优化 | `config_yaml.progressive_tool_optimize`（配合 `progressive_tool_enabled: true`） | `true` | `config.yaml` | 首次写入落盘 |
| 15 | 启用调度模式 | `config_yaml.modes.team.jiuwen_team.dispatch_mode` | `"autonomous"`（关闭） | `config.yaml` | 既有默认 `"autonomous"` |
| 16 | 发现技能包 | `config_yaml.symphony.orchestration.experience.enabled` | `true` | `config.yaml` | 首次写入落盘 |
| 17 | 启用逆向 | `config_yaml.rea.enabled` | `false` | `config.yaml` | `config_service.py` / `config_set_handlers.py` 缺失键回退与前端 `reaSetup/featureConfig.ts:4` 对齐 `false` |
| 18 | 启用 RSI | `config_yaml.rsi.enabled` | `false` | `config.yaml` | `config_service.py` / `config_set_handlers.py` 缺失键回退与前端 `rsi/featureConfig.ts:3` 对齐 `false` |
| 19 | 图片处理 | `multimodal.{vision_auto_enable,vision_auto_bind_from_genesis}` | `true` | `config.yaml` (`multimodal`) + `.env` | 两阶段非阻塞一次性自动激活（见第 5.5 节） |

- **仅新装生效保障**：`prepare_workspace()` 记录 `config_created`、`env_created` 布尔值，**仅当本次确实新建对应文件时**才调用 `apply_workpal_config_defaults()` / `apply_workpal_env_defaults()`；`PersonalContextHostAPI.start()` 仅在 `personal_context.yaml` 不存在时按 `get_personal_context_defaults()` 新建。老用户升级时已有文件存在，零覆盖。

---

### 5.5 状态机与并发控制：图片处理两阶段一次性自动激活

为解耦只读查询与配置写入并严守不变量 **I-4 / I-6**：

```mermaid
stateDiagram-v2
  [*] --> Pending: 新装初始化\n(vision_auto_enable=true,\nvision_auto_enable_consumed=false)
  Pending --> Activated: 登录后目录同步完成\n或用户新增首个视觉本地模型\n[后台串行加锁 Double-Check\n绑定 model_id + enabled=true + consumed=true]
  Pending --> ConsumedManual: 用户手动配置/关闭图片处理\n[consumed=true]
  Activated --> UserControlled: 后续任意手动切换/关闭\n(永不再次自动重开)
  ConsumedManual --> UserControlled
```

- **触发时机与性能零影响**：
  - 进程内维护轻量快路径标志 `_VISION_AUTO_ENABLE_DONE`（启动加载 `multimodal` 时按 `vision_auto_enable_consumed` 初始化；已为 `True` 时 $O(1)$ 直接返回，不拿任何锁）；
  - 绝不在只读 `get_catalog()` 的磁盘缓存命中路径中同步写盘；仅在 **启元登录完成 / `POST /api/genesis/models/sync` 刷新出新模型 / `models.upsert` 保存显式 `supports_vision: true` 的本地模型** 后，异步调度一次 `maybe_auto_enable_vision_tool()`；
  - 选型优先级：① 启元组织默认且 `supports_vision_input is True` 的 `chat` 模型 → ② 启元首个 `supports_vision_input is True` 的组织模型（`chat` 或 `vision`）→ ③ 启元首个 `supports_vision_input is True` 的个人模型 → ④ 本地首个 `supports_vision is True` 的模型；
  - 写入必须在 `config_write_lock` 内 Double-Check（确认 `vision_auto_enable_consumed is False` 且 `tools["vision"]["model_id"] is None`），成功提交后通过 `on_config_saved` 触发 `multimodal` 作用域热重载，并更新 `_VISION_AUTO_ENABLE_DONE = True`。

---

### 5.6 异常、并发、安全与性能核对

1. **异常与跨版本降级**：
   - 平台未升级时返回旧版 `GatewayModel`：`model_type` 默认 `"chat"`，`supports_vision_input` 保持 `None`（不误判不支持，保留既有探测逻辑）；
   - 平台尚未放行多模态 chat（返回 400）或无媒体生成端点（返回 404）：本地代理与工具翻译为清晰中文可操作报错，不静默吞错；
   - 本地代理收到平台 401：在未写出 HTTP 响应头前强制刷新 OIDC Token 重试 1 次；`POST /videos` 遇网络超时**绝不自动重试**防重复扣费；
   - 所引用的启元模型被下线或账号切换：`MultimodalStore._load()` 标记 `source_available = False` 保持可加载，UI 提示重新选择。
2. **并发与原子性**：
   - 配置写入统一使用 `config_write_lock`（跨进程文件锁）+ 临时文件 `os.replace` 原子提交；
   - 平台异步媒体轮询继续由 `ModelMediaInvocationService` 的 Redis/进程单飞锁 + CAS 状态更新 + 2s 冷却阈值保障。
3. **性能与资源预算**：
   - 目录同步：单次 `GET /api/model-gateway/v1/models?include_media=true` + 120s 磁盘缓存，0 额外 RTT；
   - 冷启动提速：显式透传 `supports_vision` 布尔值后，启元模型 100% 跳过 `image_modality_warmup` 启动发图探测；
   - 内存上限：所有媒体产物下载采用 64KB chunk 流式转发，单请求体严格封顶 24MB。

---

## 6. 影响面与实施顺序

### 6.1 修改点与实施顺序

| 实施项 | 仓库与模块 / 文件 | 修改内容与责任 | 前置与验证关联 |
| --- | --- | --- | --- |
| **I-01** | `genesis-ai-platform`: `schemas/worker_model_gateway.py`, `api/v1/worker_model_gateway.py`, `services/model_platform/worker_gateway.py`, `invocation_budget.py`, `invocation_service.py` | ① `GatewayModel` 补 `model_type`/`supports_video_input`/`supports_reference_image`，`/models` 支持 `?include_media=true` 纳入 `vision`/`image`/`video`；② `ChatMessage` 放行 `ImageUrlPart`/`InputAudioPart`/`VideoUrlPart` 并按路由调整 `WorkerGatewayRoute` 上限（24MB）；③ 落地两层多模态预算计量；④ 薄封装 `/images/generations`、`/videos*`、`/media/tasks/*` 及状态规范化与受管审计 | 独立先行（V-01, V-02, V-03） |
| **I-02** | `genesis-workpal`: `jiuwenswarm/genesis_models/catalog.py`, `proxy.py`, `router.py`, `proxy_headers.py`（新增） | ① 保留全量能力画像并注入 `supports_vision`；② 分池返回 `chat` 与多模态/媒体条目；③ 本地代理支持 `video_url`、生图/生视频/媒体任务流式转发与 UUID 路径校验；④ 封装受管 `X-WorkPal-Local-Call` 头注入 | 兼容旧平台，可与 I-01 并行单测（V-04, V-05） |
| **I-03** | `genesis-workpal`: `common/multimodal_models.py`, `multimodal_store.py`, `server/runtime/gateway_adapter/multimodal_config_adapter.py`, `server/personal_context/host_api.py`, `agents/harness/common/tools/{image_tools,audio_tools,video_tools,gen_toolkits,visual_gen_tools,video_gen_tools}.py` | ① 多模态目录支持 `source_model_id`、`auto_managed` 自动 GC 与动态刷新；② `multimodal.tools.update` 一步直选绑定；③ `personal_context.select_model` 支持 `model_id`；④ 多模态工具接入受管头、客户端远程 URL 安全转 `data:` 与 `gen_toolkits` 的 `genesis-platform` 后端 | 依赖 I-02（V-06, V-07, V-08, V-10） |
| **I-04** | `genesis-workpal`: `resources/workpal-defaults.json`（新增）, `genesis_defaults/`（新增）, `common/utils.py`, `server/personal_context/host_api.py`, `server/control/config_service.py`, `common/config_panel/config_set_handlers.py`, `scripts/build-electron-exe.*`, `packaging/linux/common/build-payload.sh` | ① 落地独立默认配置文件与隔离加载器；② 首次初始化覆写 19 项配置；③ 对齐 Free Search / REA / RSI / PersonalContext 缺省兜底；④ 实现非阻塞视觉一次性自动激活；⑤ 打包脚本随包拷贝 `workpal-defaults.json` | 依赖 I-02/I-03（V-12, V-13, V-14） |
| **I-05** | `genesis-workpal` 前端: `src/genesis/models/{UnifiedModelSelect.tsx,UnifiedModelSelect.css,genesisModelsApi.ts,GenesisOrgModelsSection.tsx}`, `src/types/index.ts`, `features/settings/modules/models/{MultimodalModelsSettings.tsx,MultimodalModelDialog.tsx}`, `features/settings/modules/agent/MultimodalToolSettings.tsx`, `features/settings/modules/general/TopicModelSettings.tsx`, `components/PersonalContext/SettingsPanel.tsx`, `features/settings/modules/personalContext/*`, `services/personalContextApi.ts`, `features/reaSetup/featureConfig.ts`, `features/rsi/featureConfig.ts`, `stores/personalContextStore.ts`, `i18n/locales/{zh,en}.json` | ① 修复 `z-index: 10002`；② 升级 `UnifiedModelSelect` 能力过滤/分组/折叠全量/底部快捷新增/键盘导航；③ 落地多模态 Tab 启元分区与影子去重、智能体 5 工具直选、话题推荐、个人上下文双选择器；④ 对齐前端初始值与双语 i18n | 依赖 I-02/I-03/I-04 契约（V-09, V-10, V-11） |

### 6.2 文档同步

- 本设计文档审定后进入 `jw-dev` 实施，实施证据与偏差归档至 `.agents/agent-docs/features/F_*.md`；
- 同步更新 `zh.json` 与 `en.json` 并通过 `npm run test:i18n-locales`；
- 打包参数 `--WorkPalDefaultsPath` 同步补充至 `docs/workpal/` 下打包指南。

---

## 7. 兼容与迁移

- **旧版 `config.yaml` 与 `multimodal.models`**：无 `source_model_id` / `auto_managed` 的已有条目完全按旧逻辑读写；已有 `multimodal` 节若缺少 `vision_auto_enable_consumed` 则按 `True` 解释，绝不改变老用户已有开关。
- **跨仓滚动升级**：平台 `/models` 默认 `include_media=false` 只返回 `chat`，保证旧 WorkPal 连接新平台不出错；新 WorkPal 请求 `?include_media=true` 并对缺失字段做安全默认值回退，保证新 WorkPal 连接旧平台正常降级。
- **回退边界**：关闭/回退 WorkPal 新代码时，因 `source_model_id` 引用条目同步保留了 `connection` 投影，清理新增元数据键即可安全降级；`workpal-defaults.json` 仅在首次新建时写入，不影响回退。

---

## 8. 验证设计与通过条件

| 验证 ID | 场景 / 前置状态与输入 | 操作或验证入口 | 预期结果 / 通过条件 | 验证层级 |
| --- | --- | --- | --- | --- |
| **V-01** | 平台含 `chat`（视觉+纯文本）、`vision`、`image`、`video` 四类租户模型 | `GET /api/model-gateway/v1/models`（默认 vs `?include_media=true`） | 默认仅返回 `chat`；带参数返回 4 类完整模型与准确 `model_type`/`supports_vision_input`/`capabilities` | 平台单测 |
| **V-02** | 平台多模态理解安全边界与两层预算（合法 PNG/MP3/MP4 Base64、外链 URL、`system` 带图、非 MiniMax 视觉模型、超 24MB） | `POST /api/model-gateway/v1/chat/completions` | 合法非 MiniMax 视觉/音频/视频请求经保守上界预算正常调用成功；外链与 `system` 带图返 400；超 24MB 返 413 | 平台单测 |
| **V-03** | 平台生图与生视频端到端 + 越权隔离 + 受管审计 | `POST /images/generations`、`POST /videos` → `GET /videos/{id}` → `GET /videos/{id}/content`；跨用户查同 `task_id` | 同用户 `succeeded` 映射为 `completed` 并 64KB 流式下载；跨用户返 404/403；受管模式下预查事务已释放且 `gateway.link` 落库 | 平台单测 + 联调 |
| **V-04** | WorkPal 目录分池与启动零盲探 | 模拟平台返回 4 类模型，运行 `list_genesis_model_entries()`、`list_genesis_multimodal_only_entries()` 与 `image_modality_warmup` | `chat` 与 `vision`/`image`/`video` 严格分池；`supports_vision` 精确写入，`image_modality_warmup` 对启元模型探测次数为 0 | WorkPal 后端单测 |
| **V-05** | WorkPal 本地代理 `video_url`、媒体转发、401 刷新与受管头注入 | 经代理调用多模态理解与生图/生视频；模拟 401、路径穿越 `../`、受管模式缺失/携带 `X-WorkPal-Local-Call` | 401 单次刷新重试成功；非法 `task_id` 拒 400；受管模式下多模态工具带头成功放行；视频提交超时不重试 | WorkPal 后端单测 |
| **V-06** | 智能体工具一步直选 + 代理端口动态刷新 + `auto_managed` 自动 GC | `multimodal.tools.update` 依次绑 `genesis_A` → 换绑 `genesis_B`；变更 `proxy_state` 端口后重读 | `genesis_A` 影子条目在换绑后自动清理不留僵尸；重读后 `api_base`/`api_key` 自动同步为新端口与密钥 | WorkPal 后端单测 |
| **V-07** | 启元模型生图/生视频工具 + 客户端远程 URL 安全内嵌 | `generate_visual`、`generate_video` 与传公网图片 URL 给 `visual_question_answering`（目标为启元代理） | 生图/生视频流式落盘成功；公网图片在本机转为 `data:` URI 再经代理发给平台，平台未收到外链 URL | WorkPal 后端单测 + 联调 |
| **V-08** | 引用源模型下线/切换账号降级 | 移除已绑定的 `genesis_xxx` 后加载多模态快照 | 不抛 `MM_CONFIG_READ_FAILED`，快照返回 `source_available: false` | WorkPal 后端单测 |
| **V-09** | 图 4 弹窗下拉层级与键盘交互 | 在「添加多模态模型」弹窗打开 `UnifiedModelSelect`，测试鼠标点选与键盘上下回车 | 菜单 `z-index: 10002` 完整浮于弹窗之上，点击/回车回填且不误关弹窗 | 前端测试 + 真实 UI 验证 |
| **V-10** | 能力过滤、折叠兜底、多模态去重与 `personal_context.select_model(model_id)` | 遍历多模态 Tab、智能体 5 工具、话题推荐、个人上下文双选择器 | 匹配启元模型置顶带徽标；未声明模型收纳于折叠区；多模态 Tab 无影子重复卡片；个人上下文整理模型按 `model_id` 稳定回显 | 前端 + 后端单测 + UI 验证 |
| **V-11** | 双语文案一致性 | 运行 `npm run test:i18n-locales` | `zh.json` / `en.json` 零缺失键、零重复键 | 前端单测 |
| **V-12** | 新装首次初始化 19 项默认配置 | 空临时 `JIUWENSWARM_DATA_DIR` 执行 `prepare_runtime_workspace()` 与 `PersonalContextHostAPI.start()` | 除 #19 待视觉模型绑定外，18 项落盘值与目标表 100% 一致；`vision.enabled` 安全保持 `false` 且无报错 | WorkPal 后端单测 |
| **V-13** | 老用户升级保护 | 预置自定义值的 `config.yaml` / `.env` / `personal_context.yaml` 执行启动流程 | 所有老用户自定义值 100% 保留不被覆盖 | WorkPal 后端单测 |
| **V-14** | 图片处理两阶段非阻塞一次性自动激活 | 新装态同步到含视觉启元模型 → 自动开启；随后手动关闭 → 再次同步 | 首次自动绑定开启并置 `vision_auto_enable_consumed: true`；手动关闭后再次同步不反弹；只读 `get_catalog` 缓存命中不触发写锁 | WorkPal 后端单测 |

---

## 9. 设计风险与已知限制

### 9.1 设计风险

| 风险 / 触发条件 | 对本次方案的影响 | 已有应对措施 | 核实方式 |
| --- | --- | --- | --- |
| 私有部署多模态模型未在平台正确勾选能力标签 | 不会进入下拉“推荐”区 | 折叠区“显示其他模型”允许手动强选；网关兼容 `runtime_config.supports_multimodal_input` | 联调测试 |
| 上游模型网关某些第三方 OpenAI 兼容端点不接受 `video_url` 格式 | 视频理解调用特定厂商模型时可能上游报不支持 | 工具透传清晰上游报错提示用户切换支持视频输入的模型 | 真实厂商联调 |
| 启元账号切换或登出导致已绑定的 `genesis_<uuid>` 失效 | 槽位暂不可调用 | `MultimodalStore` 标记 `source_available: false` 不崩溃，UI 明确提示切换模型或重新登录 | V-08 单测 |

### 9.2 已知设计限制

- 本次不包含启元平台实时音视频双工（WebSocket `realtime`）代理。
- `react.subagents.cua_agent.enabled` 预设为 `true`，但在无电脑操控驱动环境下 UI 仍按硬件检测保护呈现不可用。

---

## 10. 按日期记录的评审与设计修订

| 日期 | 评审人 / 确认方 | 评审或修订主题 | 结论 | 修改与依据 |
| --- | --- | --- | --- | --- |
| 2026-12-29 | 用户确认 | 确认平台协同范围、未声明能力模型折叠策略、独立默认配置仅新装生效策略 | 方向确认 | 产出初稿 `D-20261229-1100` |
| 2026-12-29 | 深度源码反思修订（第 1 轮） | 核查平台 `invocation_budget` / `WorkerGatewayRoute` / `CAPABILITY_TYPES`、WorkPal `video_tools` / `image_tools` / `genesis_governance` / `personal_context` 与影子条目 GC | 修订并消除了 8 处阻塞/架构缺陷 | 补齐两层多模态预算计量、路由级 24MB 上限、`model_type="vision"`、`video_url` 与本机远程 URL 转内嵌、受管 `X-WorkPal-Local-Call` 头、`auto_managed` 自动 GC、非阻塞视觉激活触发点及 `personal_context.select_model(model_id)` |
| 2026-12-29 | `/design-review` 严格复审修订（第 2 轮） | 复审平台 `invocation_service.py:1553` 能力门控、前端主 Tab 非 chat 过滤、`MultimodalStore` 锁重入与密文边界、受管 single-use handle 重试失效，并执行全链路推演 | 全部阻塞问题已修订闭环，可进入 `jw-dev` 实施 | 修订 `capability_type` 按模型类型传参避免误杀音频/私有视觉模型；限制 `GenesisOrgModelsSection` 仅展示 `chat`；禁止 `_load()` 重入 `get_config()` 并统一本地密文/`exec:` 解析；规定重试循环内每次 attempt 现签受管 handle |

---

## 11. 参考与交接

- 关联源码锚点：
  - WorkPal：`jiuwenswarm/genesis_models/{catalog,proxy,router}.py`、`jiuwenswarm/common/{multimodal_models,multimodal_store,multimodal_projection}.py`、`jiuwenswarm/server/runtime/gateway_adapter/multimodal_config_adapter.py`、`jiuwenswarm/server/personal_context/{host_api,vision_config}.py`、`jiuwenswarm/agents/harness/common/tools/{image_tools,audio_tools,video_tools,gen_toolkits,visual_gen_tools,video_gen_tools}.py`、`jiuwenswarm/channels/web/frontend/src/genesis/models/UnifiedModelSelect.tsx`
  - 启元平台：`genesis-ai/genesis-ai-platform/{schemas,api/v1}/worker_model_gateway.py`、`services/model_platform/{worker_gateway,media_invocation_service,invocation_budget,invocation_service}.py`
- 关联实施归档：尚无（待 `/design-review` 闭环确认后进入 `jw-dev` 实施）。
