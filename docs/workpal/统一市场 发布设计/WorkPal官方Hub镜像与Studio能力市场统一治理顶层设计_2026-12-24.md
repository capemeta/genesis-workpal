# WorkPal 官方 Hub 镜像与 Studio 能力市场统一治理顶层设计

2026-12-24 · 顶层设计评审稿 · Q1 v3 / Q2 已随「进入详细设计」指示采纳；详细设计见 [镜像与同步册](./WorkPal官方Hub镜像与同步详细设计_2026-12-24.md) 与 [市场接入与消费网关册](./WorkPal桌面制品市场接入与消费网关详细设计_2026-12-24.md)

[总评审与实施路线](./能力市场与应用助理治理及客户端更新评审方案_2026-12-12.md) ｜ [企业能力市场与私有资源分发](./企业能力市场与私有资源分发设计_2026-12-12.md) ｜ [12-05 长期演进初稿](./启元AI全矩阵能力市场客户端发版与长期产品架构演进方案_2026-12-05.md) ｜ [P1c 云端上架详设](./Studio智能体、对话编排与任务工作流上架详细设计_2026-12-18.md) ｜ [第一阶段市场授权管理](./Studio第一阶段市场授权管理与各方案开通详细设计_2026-12-13.md)

**范围纠正（2026-12-24 用户确认）**：不部署、不 fork openjiuwen-skillhub；其源码仅作契约参照。方向为 **官方 hub → Platform 定时镜像内化 → Studio 能力市场统一治理与授权 → WorkPal 只连 Platform**。授权与展示维度必须覆盖：租户、部门（含下级）、角色、个人、**匿名/登录**、**版别（个人版/企业版/未来其他版别）**、渠道。应用助理由用户另行自研，本设计只留兼容位。

---

## 0. 结论速览：三个猜测的核验

| 猜测 | 结论 | 关键证据 |
|---|---|---|
| `ai-coding-refererce/openjiuwen-skillhub` 是 `swarmskills.openjiuwen.com/?type=swarmskill` 的源码 | **是**。现产品名 openJiuwen Agentic Hub，旧域名与新域名 `agentichub.openjiuwen.com` 同一套代码；线上 `/api/v1/site/config`、`/api/v1/plugins` 响应与本地 schema 逐字吻合 | `frontend/index.html:7`；`CHANGELOG.md:24`；git `855d11a`（域名更名）、`93affe9`；`marketplace/plugins_market/routers/site_public.py:32-46` |
| WorkPal 的专家/专家团/技能/插件/连接器/应用都从官方 hub 获取，且有缓存与更新机制 | **是，但比想象更集中也更分散**：只有一个 hub 域名；6 类资产走 `HubClient`，技能走同域名 legacy 客户端；**应用助理、组织技能、工作台应用目录早已私有化到 Platform**，是现成范式 | `jiuwenswarm/server/runtime/marketplace/hub_client.py:46,90,112-117`；`genesis_workbench/assistants/worker_assist_client.py:35`；`genesis_skills/client.py:305` |
| 接口非常复杂 | **不复杂**。上游消费面仅 4 个读接口 + 1 个推荐 + 1 个投稿；全部资源共用一套 `/api/v1/plugins`，靠 `plugin_type` 区分 8 类。复杂度不在接口数量，而在**治理语义**（审核、授权、撤回、版本冻结）与**同步缺口**（无增量参数、无删除台账） | 上游 `routers/plugin.py:1251-1420`；桌面 `hub_client.py:241-402` |

**真正的难点只有三个**：① 上游删除是硬删、无 tombstone，镜像必须靠全量差集捕获；② WorkPal 存在第二套 Hub 客户端在 `agent_gateway` 安装包内（源码不在本仓），**复核确认其读同一组环境变量，经配置覆盖切源**（§5.2）；③ 匿名与版别两个展示维度在现有市场模型中尚不存在，需要新增投放侧字段与判定谓词。其余全部复用既有市场、授权、审核、对象存储与 Celery 基础设施。

---

## 1. 现状事实基线（2026-12-24 静态核对，含抽查复核）

### 1.1 WorkPal 现网获取链路

- **唯一远端域名** `https://swarmskills.openjiuwen.com`，由 `TEAM_SKILLS_HUB_BASE_URL` 覆盖；默认值在 **8 处重复**（`hub_client.py:46`、`skill_manager.py:672`、`extensions/swarm_skill_hub/extension.py:40` 与 `config.yaml:3`、`extensions/swarm_connector_hub/config.yaml:5`、`channels/web/hub_oauth.py:32`、`channels/desktop/desktop_app.py:932`、前端 `TeamSkillsHubModal/index.tsx:11`、Gateway `agent_gateway/extensions_v2/management/hub.py:25`）。切源必须逐处覆盖，历史已因不一致出过 bug（`.agents/agent-docs/bugfix/jiuwenswarm/channels/web/B_20261103_1451_hub-default-url-consistency.md`）。
- **类型映射**（`hub_asset_type_adapter.py:23-60`）：`agent_template→agent-template`、`agent_group→agent-group`、`plugin→agent-plugin`、`mcp→agent-mcp`、`system_plugin→system-plugin`、`app→app`；技能 `skill/swarmskill/skillpack` 走 legacy `skill_manager.py` 自带传输（同域名）。
- **消费接口**（桌面→hub，信封 `{code:200,data}`）：`GET /api/v1/plugins`（page/page_size≤100、plugin_type、search_keyword、category_id、order_by、desc）、`GET /plugins/{asset_id}/versions/{version}`、`GET .../files?with_content=`、`GET /artifacts/{asset_id}?version&is_cli_download`（返回预签名 `download_url`+`checksum_sha256`）、`POST /api/v1/recommend`、`POST /api/v1/plugins`（multipart 投稿）、`DELETE /plugins/{id}/versions/{version|all}`。证据 `hub_client.py:241-402`、`hub_publish_client.py:239-330`。
- **鉴权**：目录/详情/制品默认**匿名不带 token**；写操作 `X-System-Token` 优先否则 `Bearer`（`hub_client.py:112-117`）。非 loopback 强制 HTTPS、禁重定向跟随；下载主机白名单为华为 OBS 域（`hub_package_downloader.py:29-34`）。
- **缓存与更新**：`hub_catalog_cache.py` 内存 OrderedDict + SQLite（`<workspace>/cache/marketplace/catalog-cache.sqlite`），**TTL 600s / stale 86400s**，鉴权态降为 ≤60s 且不落盘；**SWR 非阻塞刷新**，只有完整快照才覆盖旧完整快照；无 etag/revision 协商。刷新触发=前端轮询（miss 1.5s×40、stale 4s×30）+ 手动刷新 + 启动预热；**后端无定时轮询**。截图「当前显示旧缓存。上次更新时间…」即 `CatalogCacheNotice.tsx:39-64` ← `catalogCache.ts:16-26`。
- **更新检查**：技能/连接器 SPI `check_updates` 逐资产比 `version_id/fingerprint/version`，产出 `remote_status ∈ {available, removed, no_access, unknown}`（`swarm_skill_hub/provider.py:217-277`、`swarm_connector_hub/provider.py:183-222`）——**这是现成的"下架/撤回"消费语义**。
- **安装**：统一安装器 `hub_asset_installer.py:114-259`，ZIP + 最浅唯一 `manifest.json`（技能为 `SKILL.md`），SHA-256 强制、zip 安全限额、staging 原子替换、失败回滚；台账 `hub_state.json`（key=`(source_id,asset_id)`，默认 `source_id='openjiuwen-hub'`）。**无 git/npm 安装路径**。
- **删除表现**：远端消失→下次完整快照后卡片消失（延迟≤TTL+轮询窗口）；详情 404→`HUB_ASSET_NOT_FOUND`+invalidate；**已安装本地副本不受影响，无服务端 kill switch 消费逻辑**。
- **已私有化范式（直接复用）**：应用助理 `/api/worker-assist/v1/*`（含 `if_none_match` 协商，`worker_assist_client.py:35,359`）、组织技能 `/api/worker-skills/v1/skills` + 任务前 `verify` fail-closed、工作台目录 `/api/v1/workbench/apps?surface=workpal`。
- **隐式入口清单**（切源验收必覆盖）：飞书 CLI 自动装 MCP（`lark_cli_runtime.py:134-158`）、头像缓存、前端兜底、OAuth 浏览器跳转、桌面外壳白名单、Gateway 第二客户端。

### 1.2 官方 hub 契约（参照源，不部署）

- **一套接口承载 8 类**：`skill / swarmskill / agent-plugin / agent-mcp / agent-template / agent-group / system-plugin / app`（`validation/constants.py:94-125`；swarmskill 为 skill 子形态）。无独立 expert/connector/app 路由。
- **数据模型**：`market_assets`（asset_id 32hex、name slug、display_name、short/detail_desc、publisher、tags、category、status PUBLISHED/OFFLINE、moderation_status、visibility public/private、latest_version 与 **public_latest_version**、计数、**create/update_time 毫秒 epoch**、pin_order）；`market_asset_versions`（version semver、file_path S3 key、**artifact_sha256**、版本级审核）。证据 `models/market_assets.py:21-123`。
- **同步友好度**：✔ `order_by=update_time&desc=true` 可用且**计数不改写 update_time**（`repositories/market_assets_repository.py:751-763,810-819`）；✔ 版本级 sha256、列表项带 `all_versions/public_latest_version`；✔ ClawHub 兼容层匿名 `GET /skills?sort=updated`。✘ **无 since/updated_after 参数**（`schemas/plugin.py:378-425` 全字段核对）、✘ 无 webhook、✘ 无 sitemap、✘ **硬删除无 tombstone**（`services/plugin.py:2430-2509` 删 DB 行+删 S3 前缀）；⚠ `pin_order` 置顶行恒排最前、搜索按相关性重排、`top_k` 截断 total → **不能假设跨页 update_time 单调**；page_size≤200。
- **载荷**：一律 ZIP 存 S3 私有桶；专家/团/插件/连接器/扩展=外层 `plugin.yaml`+内层 `manifest.json`；app=plugin.yaml+HTML 目录（入口 index.html）；图标 `icon.png`、预览 `assets/preview.png` 响应期为预签名 URL。上传 512MiB、zip≤1000 条目。
- **鉴权**：匿名可读 public+已审版本；写=会话 Cookie+CSRF / `Bearer skhub_sess_` / `X-System-Token` 三选一；审核管理员按用户名配置。
- **文档**：完整 OpenAPI 3.1 YAML 与中文接口参考（`docs/zh/7. API参考/`），可直接提取为兼容契约测试样本。

### 1.3 Studio / Platform 市场现状

- 模型：`market_entries → market_targets → market_target_channels + market_audience_rules + market_plans/market_entitlements/market_usage_events`（[models/market.py](../../../../genesis-ai/genesis-ai-platform/models/market.py)）。**受众规则已支持 `user / organization(含下级) / role / tenant` × `view/use`**（:302-330）；渠道已含 `studio/assistant/workpal/third_party`（:290）。
- 来源适配器：`skill / mcp / knowledge_base / agent` 四种（`services/market/sources/__init__.py:13-31`），Protocol 为 `validate_submission / revalidate / source_available / perform`（`sources/base.py:41-65`）。
- 前端品类已预留 `desk_expert / desk_team / assistant / miniapp` 四个「即将开放」占位（`market-catalog-meta.ts:48-78`）；**没有插件/扩展品类**。
- 治理页 4 页签：上架审批/在架条目/使用授权/用量统计（`market-governance-page.tsx:18,46-51`），**无「来源与同步」**。
- **Platform 无任何私有 Hub 网关、上游同步、镜像台账代码**（全仓 grep `worker-hub|hub_mirror|upstream_sync|swarmskills|openjiuwen` 零命中）。
- 版别词汇已存在于客户端发版域：`edition IN ('personal','enterprise')`（`models/client_release.py:50,89`）；**租户表无 edition 字段**（`models/tenant.py:15-57`）。
- 可复用件：`capability_suites` 的隔离解压/验签/撤回经验（12-12 评审已决：桌面 ZIP 不得伪装成套件，只复用组件不复用表）、S3 预签名与 `X-Accel-Redirect` 双分发、Celery、资源授权服务与按人预览。

---

## 2. 目标架构：三层单向水流

```text
官方 openJiuwen Hub（只读上游，可断）
   │  ① 定时镜像：清单差集(增/改/删) + update_time 快速通道
   ▼
Platform 镜像域（平台超管）
   hub_upstream_sources / hub_assets / hub_asset_versions / hub_sync_runs
   制品内化：ZIP+sha256+manifest+图标 → 本部署对象存储（客户端永不追原链接）
   │  ② 租户引入 + 投稿审核（复用 publication_requests/review_service）
   ▼
Studio 能力市场治理层（租户管理员/审核人）
   market_entries / market_targets / channels / audience_rules
   + 新增：edition 允许集合、install_desktop/connect_account 动作（匿名橱窗标记在镜像域，§6.2）
   │  ③ 统一消费谓词（登录态×租户×主体×版别×渠道）
   ├── Studio Web：品类开放、卡片、唤起桌面、匿名橱窗
   └── WorkPal：/hub-gateway 兼容网关（唯一 hub 源，策略锁死公网回退）
```

原则（继承 12-12 评审，不重新发明）：

1. **镜像入库 ≠ 上架批准**。公共镜像库由平台超管维护；租户货架由租户管理员从公共库勾选引入并走人工审核；私有稿件永不自动转公共。
2. **一个目录、按交付目标独立审核**。同名资源不自动合并；云端 Release 与桌面制品是不同 target。
3. **可见 ≠ 可用 ≠ 可下载**。谓词分层判定，权限过滤发生在分页/计数/推荐之前。
4. **冻结快照**。在架 target 指向不可变 `hub_asset_versions` 行；上游发新版不自动换版；安全撤回例外（§4.4）。
5. **WorkPal 零重写消费**。保留其包解析/安装/台账/SWR 缓存，仅换源与鉴权；格式映射在独立适配模块。

---

## 3. 资源类型映射与建模

### 3.1 映射表

| 上游 plugin_type | WorkPal kind | Studio source_type（新增） | 前端品类 kind | 交付动作（新增） | 执行位置 | 主渠道 |
|---|---|---|---|---|---|---|
| agent-template | agent_template | `desk_expert` | desk_expert 专家（WorkPal 组） | `install_desktop` | local | workpal（studio 展示+唤起） |
| agent-group | agent_group | `desk_team` | desk_team 专家团（WorkPal 组） | `install_desktop` | local | workpal |
| skill / swarmskill / skillpack | skill | `desk_skill` | **desk_skill 技能（WorkPal 组独立品类）** | `install_desktop` | local | workpal |
| agent-plugin | plugin | `desk_plugin` | **desk_plugin 插件与扩展（新品类）** | `install_desktop` | local | workpal |
| system-plugin | system_plugin | `desk_extension` | desk_plugin 同品类（高风险子类型，审核分岗） | `install_desktop` | local | workpal |
| agent-mcp | mcp | `connector_template` | **desk_connector 连接器（WorkPal 组独立品类）** | `connect_account` | local | workpal |
| app | app | `miniapp` | miniapp 小应用（WorkPal 组） | `install_desktop` | local | workpal |
| —（上游无） | assistants | `assistant_plan` **仅预留枚举位** | assistant 应用助理 | 本期不实现 | — | 用户自研 |

说明：

- `desk_skill` 与现有 `skill`（Studio SkillVersion、cloud/studio）**并列而非改造**：外来桌面包不进入云端执行池，保留 pin/follow 与 SkillVersion 语义不动（12-12 已决）。**市场品类同样独立**（`desk_skill` vs `skill`、`desk_connector` vs `connector`），不共用一个菜单（§5.4 v3）。
- `connector_template` 只含连接方式/授权方案/占位符，**不含凭据**；个人安装后绑定自己的连接实例；企业托管 MCP 继续走现有 `mcp` source 与 `worker_mcp` 网关。
- `desk_extension`（系统插件）可执行宿主能力、风险最高：默认仅平台超管可引入、租户审核需安全分岗（分岗要求沿用 12-12 §6.1）。
- **首期计费口径（默认决策）**：桌面制品（desk_* / miniapp / connector_template）仅允许 `free` 方案；计量单位 `desktop_install` 仅统计不扣减（沿用计量灰度开关语义）；`connect_account` 为凭据绑定动作不计费。付费桌面分发后置，与 P1c 禁付费决策一致。
- 专家团整团校验：展开成员/技能/连接器引用，缺必需成员或循环依赖禁止启用，禁止静默换同名专家（12-12 §3）。
- **单一权威归属（single-home）**：每个资产只有一个维护 home。Studio 原生技能（含勾选 WorkPal 适用端者）home 在资源中心「能力组件·技能」，桌面端以「组织技能」只读消费（既有 worker-skills 通道），不另建制品条目；hub 镜像/桌面投稿的制品 home 在镜像域与市场治理（§5.4），**不**进入资源中心任何列表。市场是跨端消费货架，云端技能与桌面技能包分属 `skill` / `desk_skill` 两个品类菜单（§5.4 v3），不再挤在同一个「技能」里。目录、授权、审核、撤回始终一套，分的只是消费/治理/创作三个面与品类菜单。

### 3.2 镜像域新表（Platform，PostgreSQL）

| 表 | 职责 | 关键约束 |
|---|---|---|
| `hub_upstream_sources` | 上游源配置：base_url、kind 白名单、调度周期、enabled、凭据引用、下载主机白名单、再分发许可标记 | 强制 https（loopback 例外受控）；SSRF 拦截私网/元数据 IP |
| `hub_assets` | 镜像资产台账：source_id、upstream_asset_id、kind、name、display_name、summary、category、tags、icon_object_key、latest_public_version、upstream_update_time_ms、mirror_status(`active/upstream_removed/revoked`)、**showcase（平台匿名橱窗精选标记）**、first_synced_at、last_seen_at、missing_suspect_since | 唯一 (source_id, upstream_asset_id)；name 仅展示不参与身份 |
| `hub_asset_versions` | 不可变版本：asset_id、version、artifact_sha256、object_key、file_size、manifest JSONB、preview_object_key、upstream_moderation_status、internalized_at | 唯一 (asset_id, version)；内容列只读；撤回只写状态 |
| `hub_sync_runs` | 同步批次：source_id、起止、watermark_ms、seen/added/updated/removed 计数、status、error | 追加为主；供治理页展示与对账 |

- 与 `capability_suites` 关系：**不复用其表**承载桌面 ZIP；复用隔离解压、sha256 校验、撤回与审计组件。
- 市场上架引用：`publication_requests.source_type` 扩展为新类型，`source_id` 指向 `hub_assets.id`、`source_revision_id` 指向 `hub_asset_versions.id`、`source_content_hash` = artifact_sha256；`market_targets` 同构扩展 CHECK 枚举。迁移按 §5.3 规范同步全量初始化 SQL + 日期增量 + COMMENT。
- **平台级与租户级的引用边界**：`hub_*` 四表为平台级（**无 tenant_id**）；租户级 `publication_requests/market_targets` 对其引用**不建跨级复合外键**，按 12-12 §3.1 以类型化解析器在投稿、批准与取用时复核存在性、状态与撤回；`source_content_hash` 冻结 sha256 作防篡改基线。
- 制品内化时机：**引入上架审核通过时内化**（Q5 已采纳）；图标/预览在镜像清单阶段即内化（小文件），保证匿名橱窗与卡片不追原链接。

---

## 4. 上游同步：增 / 改 / 删 双轨机制

### 4.1 主轨（权威）：周期全量清单差集

每源每 kind 串行执行：`GET /api/v1/plugins?plugin_type=<t>&page=N&page_size=200`（**不传 top_k、不传 search_keyword**，避免截断与重排）翻完全量，收集 `(asset_id, public_latest_version, all_versions, update_time)` 轻量清单，与 `hub_assets/hub_asset_versions` 台账比对：

- **新增**：台账无 asset_id → 建台账行（mirror_status=active）。
- **更新**：版本集合出现新 version，或 public_latest_version 变化 → 记候选更新（制品在送审批准时内化，Q5）。
- **删除**：台账有、本轮清单无 → 先记 `missing_suspect_since`（不更新 last_seen_at、不改 mirror_status）；**连续两轮确认**才置 `mirror_status=upstream_removed`，保留制品（**不物理删**，审计与回滚需要）。

**完整性门禁**：仅当该 kind 全量翻页全部成功、信封正常且 `fetched == total`（无 truncated）时才执行删除判定；任一页失败/超时/5xx → 本轮只处理新增与更新，跳过删除判定并在 run 记录 error。防止分页竞态（翻页期间上游增删）与上游瞬时故障造成误下架。

全量扫描成本可控：线上 swarmskill 约 1295 条、其余类型量级更小，每类几十页轻字段请求；默认周期 6h（Q6）。

### 4.2 辅轨（快速通道）：update_time 水位线

`order_by=update_time&desc=true` 翻页，**跳过 pin_order 置顶行不提前终止**：仅当连续整页 `max(update_time) < watermark` 才停；命中候选立即拉版本详情比对 sha256。辅轨只缩短发现延迟，**不作为删除依据**（上游硬删无 tombstone，删除只能靠主轨差集）。水位线持久化于 `hub_upstream_sources.last_watermark_ms`；仅当本轮辅轨完整成功且命中候选全部处理后才推进；失败不推进，重放靠版本 sha256 比对幂等。

### 4.3 内容内化与安全

下载 ZIP → 隔离目录校验（sha256、PK 魔数、CRC、条目数/解压总量/单文件/深度限额、拒绝对路径/`..`/符号链接，复用套件组件）→ 存本部署对象存储 → 内化 icon/preview → 写 `hub_asset_versions`。下载主机白名单替换为 Platform 自身；**客户端与前端永不追上游原链接**。再分发许可逐源评估登记（Q4 关联）。

### 4.4 变化传播与撤回

| 上游变化 | 镜像域 | 市场/消费面 |
|---|---|---|
| 发新版 | 新版本行 + 候选更新标记 | 在架 target **不自动换版**；治理页显示「可更新」，租户管理员决定是否送审新版（新 publication_request） |
| 改介绍/分类 | 台账展示字段刷新 | 仅运营审计，不改制品、不改授权 |
| 硬删除 | upstream_removed | 引用该制品的 active target 自动 `suspended`（reason=upstream_removed）停止新取得 + 通知租户管理员；已安装副本默认保留运行，`check_updates` 报 `removed`；受管副本禁用见 S5 |
| 平台安全撤回 | revoked（超管一键） | 全渠道阻断新签发与未来执行，按摘要反查受影响团/助理/租户/安装记录（12-12 §4） |

调度：Celery beat（平台既有）+ 治理页手动触发；**主轨与辅轨共用同一 per-source 分布式锁串行执行**（防两轨并发写台账/版本行的状态竞争）；失败指数退避尊重 Retry-After；每轮写 `hub_sync_runs`。**与官方一致性验收**：连续 N 轮清单差集为 0（新增/删除集合空）。

---

## 5. 消费面：WorkPal 只连 Platform

### 5.1 私有 Hub 兼容网关

- 挂载点 `/hub-gateway`，**内部保留 `/api/v1/...` 路径形状**：客户端硬拼 `base_url + "/api/v1/plugins"`，故 `TEAM_SKILLS_HUB_BASE_URL=https://<platform>/hub-gateway` 即可零改拼接（12-12 已指出直接填 `/api/worker-hub/v1` 会重复前缀）。
- 首期只读面：`/api/v1/plugins`、`/plugins/{id}/versions/{v}`、`/plugins/{id}/versions/{v}/files`、`/artifacts/{id}`；信封 `{code:200,data}` 与字段别名（icon_uri/icon_url、short_desc/short_description、update_time ms）按 `hub_models.py:225-247` 精确适配；`/recommend` 降级为 Platform 本地排序（不依赖上游 Redis/Milvus）。
- **投稿不走网关模拟上游 OAuth**：走 Platform 原生隔离投稿区（复用 publication_requests），客户端显示「提交成功=待审」。
- 鉴权：匿名→仅匿名橱窗子集（§6.3）；`Authorization: Bearer <Genesis OIDC>`→按消费谓词过滤；请求头 `X-WorkPal-Version / X-WorkPal-Platform / X-WorkPal-Edition` 做兼容与版别判定。
- 下载：`/artifacts/{id}` 返回 Platform 短期预签名或受保护代理地址 + sha256；**不转发平台凭证到对象存储**。
- 契约测试：从 skillhub OpenAPI/路由提取固定样本（列表/版本/文件/制品/信封/别名），网关与上游样本双向比对，防协议漂移。

### 5.2 切源策略与覆盖清单

- 登录企业账号自动切 base；企业策略 `allow_public_hub_fallback=false` 锁死公网回退（登录失败/退出/断网/缓存失效均不回退）；个人未登录保留本机能力与匿名橱窗。**产品行为变化（用户已确认方向）**：切源后未登录广场从「全公网目录」收缩为「平台精选橱窗 + 本机能力」，公网目录不再对未登录员工直接可见。
- 覆盖 §1.1 的 8 处默认 URL + 隐式入口（飞书 CLI、头像、前端兜底、OAuth、桌面白名单）+ **来源标识改写**：安装台账 `hub_state.json` 的 `source_id` 与技能 `hub-provenance.json` 的 `hub_url` 切源后必须写 Platform 源标识（不再留 `openjiuwen-hub`），否则来源展示与按来源的撤回反查失真；存量已安装记录按迁移策略一次性改写或双标识兼容读取（详细设计定）。
- **已复核解除（原阻塞项）**：`agent_gateway` 安装包内第二套 Hub 客户端源码不在本仓，但复核确认其 base_url/timeout/token/下载白名单全部读 `TEAM_SKILLS_HUB_*` 环境变量（hub.py:71,88,96-101,235），与主仓同组配置即可切源；S3 只需验证 Gateway 独立进程启动时继承该组 env（.env/设置面板 → 进程环境）。
- 缓存兼容：客户端 SWR/TTL 不变；撤回消费复用 `check_updates remote_status=removed` 与详情 404 invalidate；安装前在线 verify 复用 worker-skills fail-closed 范式。

### 5.3 Studio 前端与治理

- 品类占位转可用并按端分组：desk_expert/desk_team/miniapp + 新品类 desk_plugin、desk_skill、desk_connector；侧栏渲染「云端能力 / WorkPal 桌面 / 业务应用内」组头（§5.4 v3）；卡片主动作按 target 显示「安装到 WorkPal / 连接账号」，无桌面环境时显示安装条件与唤起入口（可点击即成功原则：未就绪禁用并提示）。
- 治理页新增第 5 页签「来源与同步」：超管视图=上游源/同步批次/镜像库/撤回；租户视图=公共库引入/可更新/上游下架影响。
- 迁移规范：全量初始化 SQL + `docker/postgresql/migrations/` 日期增量 + COMMENT + 模型/Schema/契约/测试同步；先建空关系验证全新安装与升级一致。

### 5.4 WorkPal 制品的维护面落位与命名（Q1 设计 v3，待确认）

**v1 纠偏（2026-12-24 用户质疑后撤销）**：v1 曾建议在资源中心新增「WorkPal 桌面」分组——**撤销**。资源中心是云端创作车间；WorkPal 制品不在 Studio 创作，引入即把治理对象混进创作车间，正是「混一起」问题换地方重演，无必要性。

**结论：WorkPal 制品只落三个面，资源中心零引入。**

| 面 | 入口 | 承载内容 | 角色 |
|---|---|---|---|
| 消费货架 | 能力市场（Studio Web）+ WorkPal 各广场 | 品类对齐桌面端：专家 / 专家团 / 技能 / 连接器 / 小应用 / 插件与扩展（WorkPal 组） | 员工发现与取得 |
| 商店后台 | 设置 → 平台治理 → 市场治理 | 「来源与同步」（超管镜像库 / 租户公共库引入）+「上架审批」（桌面投稿）+「在架条目」（kind 筛选、受众、暂停、下架）+ 使用授权 / 用量 | 管理员 / 审核人维护 |
| 创作端 | WorkPal 客户端 | 专家 / 技能包调教与投稿、离线包上传 | 桌面作者 |

- **类型一致靠单一 kind 枚举三面共用**：市场左侧品类、治理 kind 筛选、WorkPal 广场分类读同一枚举与同一受治理目录；不靠菜单前缀、不靠重复分组。管理员按生命周期管理（来源/待审/在架/暂停/撤回），员工按任务类型消费，两套文案各司其职。
- **市场品类分组（v3 核心，回应「市场只有一个技能菜单」）**：左侧能力品类由平铺改为按权威端分组，组内文案与 WorkPal 桌面端逐字一致：

```text
全部能力
云端能力      智能体 / 技能 / 知识库 / 连接器
WorkPal 桌面  专家 / 专家团 / 技能 / 连接器 / 插件与扩展 / 小应用
业务应用内    应用助理（预留）
```

  - kind 枚举相应拆分：`skill`(云端 SkillVersion) 与 `desk_skill`(桌面技能包)、`connector`(租户 MCP) 与 `desk_connector`(连接模板) 为**不同 kind、不同菜单**，不再靠子来源徽标在同一个菜单里消歧；`desk_expert/desk_team/desk_plugin/miniapp` 归 WorkPal 组。
  - 组头承载端上下文，组内条目不加前缀（与 WorkPal 文案一致）；卡片、面包屑与跨组搜索结果用运行端徽标自描述。
  - 「运行与适用端」筛选保持横切：选「WorkPal 桌面」时同时命中 desk_* 品类与勾选了桌面端的云端技能（组织技能通道）——这是按「能在哪用」提问，与按品类提问正交，不属于混类。
  - 前端 `MARKET_KINDS` 增加 group 字段渲染组头（`market-catalog-meta.ts`）；治理 kind 筛选与 WorkPal 广场分类读同一枚举，三面文案同源。
- **治理页扩展**：新增第 5 页签「来源与同步」；「在架条目」支持 `kind=desk_*` 筛选与批量受众；详情抽屉复用审核专业只读视图（专家成员图 / 包文件树 / 依赖校验，12-12 §6），**不新建编辑器**。
- **single-home 重述**：hub 镜像 / 桌面投稿制品的权威 home = 镜像域 + 市场治理；Studio 原生技能（含勾选 WorkPal 适用端者）home = 资源中心「能力组件·技能」，桌面以「组织技能」只读消费（既有 worker-skills 通道）。任何一个列表都不混两种权威对象；云端技能与桌面技能包在市场分属 `skill` / `desk_skill` 两个品类菜单（v3）。
- **管理面消歧**：治理 kind 筛选没有组头，筛选文案带端前缀（云端·技能 / WorkPal·技能）；消费面靠组头、管理面靠前缀，各自语境消歧。
- **命名**：市场品类文案对齐桌面端用语；新增「插件与扩展」品类（系统插件为其高风险子类型）。资源中心侧栏维持现有三分组不变。
- 未来拆 Admin：治理页签整体平移，市场与 WorkPal 消费面、kind 枚举不变。

---

## 6. 授权与展示维度：统一消费谓词

### 6.1 消费方上下文

```text
ConsumerContext = {
  channel:   studio | workpal | assistant | third_party
  auth:      anonymous | user(id, tenant_id, orgs[], roles[])
  edition:   personal | enterprise | <未来版别>
  client:    version / platform（仅桌面）
}
```

版别来源（Q2 设计见 §6.4：三方封顶取交集）：Web 面取 **租户 edition**（`tenants.edition` 新列，存量默认 enterprise）；桌面面取 **客户端 build edition**（发版域既有词汇）；二者与部署许可取交集，任何单方不能抬高。

### 6.2 判定谓词

```text
匿名面（不经过租户 target，直接读镜像域投影）:
showcase(ctx) = hub_assets.showcase=true ∧ mirror_status=active
                ∧ 仅返回公共介绍字段（无租户归属、无目标数量、无计数、无直链）
登录面:
discover(ctx, target) =
    租户有效 ∧ target.status=active ∧ channel 启用 ∧ edition 允许
    ∧ audience(view) 命中 ∧ 显式拒绝排除
use/install(ctx, target) =
    discover ∧ audience(use) 命中 ∧ 权益有效
    ∧ 制品未撤回 ∧ 端兼容(min_client_version/os/arch) ∧ 依赖各自获权
```

- 受众规则**零改动复用** `market_audience_rules`（user/organization 含下级/role/tenant × view/use）；空范围=无人，全员须显式选择。
- **新增投放侧字段**：`market_target_editions(target_id, edition)` 多行表（与 `market_target_channels` 同构；**无行=不限版别**，语义在 CHECK 与服务层注明）。
- **匿名橱窗标记落在平台级 `hub_assets.showcase`**（超管精选镜像资产），**不在租户级 market_entries 上**：官方内容在租户引入前不存在市场条目，橱窗无条目可挂；租户条目开匿名口还会带出租户归属与在架信息。匿名只读 API 直接读镜像域投影，与租户谓词完全分离。
- 权限过滤先于分页/计数/推荐；匿名面禁止返回私有名称、目标数量、计数与直链。

### 6.3 维度支撑矩阵

| 维度 | 存储/判定位置 | 现状 | 本期改动 |
|---|---|---|---|
| 租户 | 全表 tenant_id + 复合外键 | 已有 | 无 |
| 部门（含下级） | audience_rules organization + include_descendants（LTREE） | 已有 | 无 |
| 角色 | audience_rules role | 已有 | 无 |
| 个人 | audience_rules user + 定向共享独立路径 | 已有 | 无 |
| 渠道 | market_target_channels | 已有 | 无 |
| 登录/匿名 | 谓词 auth 分支 + hub_assets.showcase | **无** | 镜像域精选标记 + 匿名只读 API |
| 版别 | market_target_editions + tenants.edition + 客户端头 | **无**（仅发版域有词汇） | 新增表/列/头解析 |
| 端兼容 | target 兼容条件 + X-WorkPal-Version | 设计已有 | 落地校验 |

匿名橱窗内容=超管在**镜像域**精选的公共介绍（标题/简介/图标/品类/「登录后可用」），**不是**全租户公开条目聚合、也不挂在租户条目上（防跨租户信息泄露，Q3）。WorkPal 未登录=本机能力+匿名橱窗只读；登录后=租户货架。

### 6.4 版别解析：三方封顶、交集生效（Q2 设计，待确认）

**回答「都有值时以客户端为准？」——不是任何一方单独为准，而是双向封顶取交集。** 客户端声明的是*二进制能力上限*，租户配置的是*合同权益上限*，任何一方都只能压低、不能抬高生效版别：

```text
effective_features = build_features ∩ tenant_features ∩ deployment_features
effective_edition  = 满足 feature 集合包含关系的最高预设版别
匿名（无租户上下文）: tenant_features = personal 预设（登录可选不改变此式）
```

| 场景 | build | tenant | 生效 | 理由 |
|---|---|---|---|---|
| 个人版二进制 + 登录企业租户 | personal | enterprise | **personal** | 二进制缺受管策略执行能力，下发企业受管包不安全 |
| 企业版二进制 + 个人租户/个人登录 | enterprise | personal | **personal** | 合同权益只到个人 |
| 企业版二进制 + 企业租户 | enterprise | enterprise | enterprise | 双上限一致 |
| 未登录（个人版或企业版二进制） | 任意 | —（personal 封顶） | personal + 匿名橱窗 | 无租户即无企业权益 |
| 伪造 `X-WorkPal-Edition: enterprise` 头 | 声明 enterprise | personal | **personal** | 头只是声明；服务端按构建登记/签名复核 build，租户权益独立校验，头不能扩权 |

设计要点：

1. **版别建模为能力集合（feature set），不是标量**。personal/enterprise 是预设集合；未来新增版别（旗舰/行业/ OEM）= 新增预设集合，谓词与表结构不变。这直接兼容「将来可能拆二进制/改版别」：拆包只改变 build_features 的*断言方式*（编译常量 vs 配置 vs 构建登记），不改变判定式。**首期不建 feature 表**：预设集合以代码常量表达，租户差异用 `tenants.feature_overrides` JSONB 覆盖，不为假想版别预建框架。
2. **三个输入各有权威来源**：`build_features` 来自客户端构建登记（发版域 `client_builds.edition` 既有词汇）+ 请求头声明，服务端复核；`tenant_features` 来自 **`tenants.edition` 新列 + 可选 feature 覆盖**（平台超管按租户配置，即**租户级控制成立**：可单独把某租户降为 personal 或关某 feature，无需动二进制）；`deployment_features` 来自部署许可配置（settings，缺省全量）。存量租户 edition 默认 enterprise。
3. **租户内再分层**：租户管理员在生效版别 ceiling 内用受众规则（部门/角色/个人）与租户策略（如 `allow_public_hub_fallback`）继续收紧；租户配置不能突破 deployment/build ceiling。
4. **登录态与版别正交**：个人版可匿名也可登录（个人账号/个人租户），企业版必须登录才有租户上下文；谓词中 auth 与 edition 是两个独立维度（§6.1），不把「个人版=未登录」写死。
5. **市场侧消费**：`market_target_editions` 声明允许的预设版别；判定用 effective_edition；卡片对「版别不符」显示原因与升级路径（可点击即成功原则），不静默隐藏已获权条目以外的信息。
6. 首期落地顺序：S4 先落 `tenants.edition` + 头解析 + 交集谓词（build 复核可先用构建登记表查询，缺失时按 personal 保守封顶）；构建签名复核随客户端发版线补齐。

---

## 7. 应用助理兼容预留（用户自研，本期不实现）

- 前端 `assistant` 品类占位保留；`source_type=assistant_plan` 仅预留枚举位与适配器 Protocol 占位（注册表不注册→统一 422），不建交付动作。
- 助理方案/应用绑定的权威对象留在用户自研域（现 `/api/worker-assist/v1` 范式）；市场侧将来只引用**已批准绑定修订**，遵循 12-12 §5：仅应用内发布不进市场搜索、绑定不授予跨应用读取权。
- 镜像同步**不含 assistant**（上游无此类型）；本设计的镜像域/谓词/网关对其透明可用：自研域产出不可变快照后按同一适配器 Protocol 接入即可。
- 小应用 `miniapp` 与 WorkPal `app_market` 安装链（`hub_install.py`、manifest 台账）对接，不新建安装引擎。

---

## 8. 分期计划与验收

| 切片 | 交付 | 验收证据（真实流程，非演示） |
|---|---|---|
| S0 契约冻结 | 从 skillhub 提取兼容样本与契约测试；**样本/代码复用许可证核对**；映射表/枚举评审定稿 | 样本对上游与网关双向通过；许可结论登记 |
| S1 镜像域 | 4 张新表 + 同步任务（主轨差集+完整性门禁+两轮删除确认+辅轨水位线）+ 内化存储 + 治理「来源与同步」超管视图 | 真实跑一轮：新增/更新/删除三集合正确；硬删资产两轮后被标记；**分页中断/上游 5xx 不产生误删除**；断上游后镜像仍可服务 |
| S2 市场接入 | 7 个新 source adapter + install_desktop/connect_account + kind 拆分（desk_skill/desk_connector）与枚举迁移 + 市场侧栏按端分组 + 治理 kind 筛选与专业只读视图 + single-home 投影 + 租户引入审核 | 租户管理员引入→审核→获权成员可见可安装；范围外搜索/计数/直链全不可见；资源中心不出现桌面制品；市场 WorkPal 技能与云端技能分菜单 |
| S3 消费网关 | /hub-gateway 只读面 + 切源策略 + 8 处 URL 与隐式入口覆盖 + Gateway 第二客户端处置 | 断公网保留企业服务：浏览/安装/更新/投稿/撤回全链；退出/断网/缓存失效不回退公网 |
| S4 维度补全 | edition 表/列/头 + 三方封顶交集谓词 + hub_assets.showcase + 匿名橱窗 API | 同一条目对 个人版/企业版/匿名/跨部门/跨角色 展示差异逐项验收；伪造版别头不扩权；**匿名面零租户条目字段**；转岗/撤权即时失效 |
| S5 更新与撤回闭环 | 可更新提示→送审新版；撤回清单；受管副本禁用（桌面侧改动） | 上游发新版不自动换版；撤回后新签发与未来执行阻断；已安装副本按公示策略处置 |

依赖关系：S1→S2→S3 串行；S4 可与 S2 并行（谓词先落）；S5 依赖 S3。客户端发版中心为独立线，不在本设计范围。

---

## 9. 决策状态（2026-12-24 第二轮）

用户已授权 Q3–Q7 按最佳实践采纳默认；Q1 v3 / Q2 随 2026-12-24「进入详细设计」指示采纳，契约与数据结构已落两册详设。

| # | 问题 | 状态 | 决议 |
|---|---|---|---|
| Q1 | WorkPal 资源（含技能）在 Studio 如何露出与维护 | **v3 已采纳**（网关册 §1/§6） | 市场品类按端分组：WorkPal 组独立菜单 专家/专家团/技能/连接器/插件与扩展/小应用（kind 拆 desk_skill/desk_connector）；资源中心零引入；维护在市场治理、创作在 WorkPal 桌面。v1 资源中心分组、v2 单菜单+徽标均已撤销 |
| Q2 | 版别归属与优先级（客户端 vs 租户 vs 部署） | **已采纳**（网关册 §5） | 能力集合三方封顶取交集；客户端与租户都只能压低不能抬高；租户级控制成立（tenants.edition + feature 覆盖）；登录态与版别正交，兼容个人版可选登录与未来拆包 |
| Q3 | 匿名橱窗范围 | 已采纳默认 | 超管在镜像域精选（hub_assets.showcase）；不做全租户公开聚合、不在租户条目上开匿名口 |
| Q4 | 上游硬删存量策略 | 已采纳默认 | 自动暂停新取得 + 通知管理员；已安装副本保留运行，受管禁用见 S5 |
| Q5 | 制品内化时机 | 已采纳默认（详设细化） | 引入送审即异步启动内化、批准事务前必须完成（未完成 409 INTERNALIZING）；图标/预览镜像阶段即内化 |
| Q6 | 同步频率 | 已采纳默认 | 6h + 手动触发 |
| Q7 | `agent_gateway` 第二套 Hub 客户端 | **已解除（2026-12-24 复核）** | 该包客户端读同一组 `TEAM_SKILLS_HUB_*` 环境变量（base_url/timeout/token/下载白名单，`.venv/.../agent_gateway/extensions_v2/management/hub.py:71,88,96-101,235`），配置覆盖即可切源，无需上游仓库；剩余为 S3 实施期验证 Gateway 进程 env 传递 |

---

## 10. 风险与不做范围

**不做**：部署/fork skillhub；镜像自动上架；付费结算与席位；离线许可；Portal/独立 Admin 拆端；改造 Studio 原生 skill/mcp/kb/agent 既有语义。

**风险**：① 上游硬删无 tombstone——已用主轨差集覆盖，但删除发现延迟=同步周期；② `pin_order`/搜索重排排序陷阱——辅轨不提前终止、主轨不传 top_k；③ Gateway 第二客户端经配置切源（已复核），S3 需验证进程 env 传递；④ 再分发许可需逐源法务评估，未获许可的源只允许离线导包不入自动镜像；⑤ 大文件吞吐——复用 S3 预签名 + X-Accel 双分发，不走 FastAPI 读盘；⑥ 上游 `app` 类型线上启用状态未验证（CHANGELOG 属 Unreleased），S0 需线上核对。

**拆分提醒**：WorkPal `server/runtime/skill/skill_manager.py`（约 14397 行）与 `server/runtime/extension_package_manager.py`（约 6111 行）远超 1500 行，S3 切源改造前建议先按职责拆分，否则切源改动会淹没在巨型文件中。

---

## 附：关键证据索引

| 主题 | 位置 |
|---|---|
| 桌面 hub 默认 URL/鉴权/传输约束 | `genesis-workpal/jiuwenswarm/server/runtime/marketplace/hub_client.py:46,90,112-117` |
| 类型映射 | 同目录 `hub_asset_type_adapter.py:23-60` |
| 缓存 SWR/TTL/SQLite | 同目录 `hub_catalog_cache.py:73,89-91,137-138,188-214` |
| 统一安装器/台账 | 同目录 `hub_asset_installer.py:114-259`、`hub_install_state.py:41-86` |
| 更新检查/下架语义 | `extensions/swarm_skill_hub/provider.py:217-277`、`extensions/swarm_connector_hub/provider.py:183-222` |
| 已私有化范式 | `genesis_workbench/assistants/worker_assist_client.py:35,359`、`genesis_skills/client.py:305`、`genesis_workbench/platform_client.py:250` |
| 上游类型/接口/模型 | `ai-coding-refererce/openjiuwen-skillhub/marketplace/plugins_market/validation/constants.py:94-125`、`routers/plugin.py:1251-1420`、`models/market_assets.py:21-123`、`schemas/plugin.py:378-425` |
| 上游硬删/排序陷阱 | `services/plugin.py:2430-2509`、`repositories/market_assets_repository.py:670-681,751-763` |
| Studio 市场模型/适配器/受众 | `genesis-ai/genesis-ai-platform/models/market.py:150-330`、`services/market/sources/__init__.py:13-31`、`sources/base.py:41-65` |
| 前端品类占位/治理页签 | `genesis-ai/genesis-studio-web/apps/web-platform/src/features/studio/resources/market/market-catalog-meta.ts:48-78`、`features/settings/market-governance/market-governance-page.tsx:18,46-51` |
| 版别既有词汇/租户无 edition | `genesis-ai/genesis-ai-platform/models/client_release.py:50,89`、`models/tenant.py:15-57` |