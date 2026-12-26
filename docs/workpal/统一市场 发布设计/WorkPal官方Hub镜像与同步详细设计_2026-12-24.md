# WorkPal 官方 Hub 镜像与同步详细设计

2026-12-24 · 开发详细设计 · 依据 [顶层设计_2026-12-24](./WorkPal官方Hub镜像与Studio能力市场统一治理顶层设计_2026-12-24.md)（Q1 v3 / Q2 已随「进入详细设计」指示采纳；Q7 仅阻塞 S3 实施，不阻塞本册契约）

配套册：[WorkPal桌面制品市场接入与消费网关详细设计_2026-12-24](./WorkPal桌面制品市场接入与消费网关详细设计_2026-12-24.md)（市场适配器、网关契约、谓词与版别、前端 IA）。本册只负责：**上游剖析对照、镜像域数据结构、对象存储、同步算法、内化流水线、镜像治理面**。

> **2026-12-24 增补修订**：同步阶段全量拉包、内容快照、同步留痕与分轨保留策略见 [全量拉包与内容快照同步留痕详细设计_2026-12-24](./WorkPal官方Hub全量拉包与内容快照同步留痕详细设计_2026-12-24.md)。该册修订本册 §5 的内化触发时机（拉包+快照前移到同步阶段），并勘误 §3.3/§3.4 DDL 滞后字段（track 长度、install_file_size）；未冲突部分继续有效。

证据约定：`HUB` = `D:\Work\workspace\python\ai-coding-refererce\openjiuwen-skillhub`（develop HEAD 0d55ee9，2026-12-21）；行号基于该工作区。

---

## 1. 上游深度剖析与评价

### 1.1 接口面

- 单一 `/api/v1/plugins` 承载全部类型，`plugin_type` 区分；列表 query 全字段见 `HUB/marketplace/plugins_market/schemas/plugin.py:378-425`：page/page_size(≤200)/asset_id/asset_type/publisher_id/publisher_name/category_id/plugin_type(逗号多值)/plugin_type_exclude/search_keyword/moderation_status/tags/tags_match/order_by/desc/top_k。**无 since/updated_after**。
- 版本详情 `GET /plugins/{asset_id}/versions/{version}`、包内文件 `GET .../files?with_content=`、制品 `GET /artifacts/{id}?version&is_cli_download`（预签名 URL+sha256+size）、302 直跳下载、投稿 multipart（`X-Checksum-SHA256` 必填）、删除 `DELETE /plugins/{id}/versions/{version|all}`、批量删除/导入仅 System Token（`routers/plugin.py:1251-1950`）。
- 信封 `{code,message,data}`；匿名可读 public+已审；private 走用户群组 grants（`routers/groups.py`）。
- **评价**：接口形状简单、可整体兼容（沿用）；但「列表即唯一增量入口 + 无删除台账」是结构性缺口（改进，§4）。

### 1.2 数据结构

- `market_assets`（`HUB/sql/baseline/openjiuwen_market/DDL/market_assets.sql:1-42`、`models/market_assets.py:21-94`）：varchar(64) hex PK；**无租户/组织维度**；counts 为 int 原子自增；`create_time/update_time` bigint 毫秒且**可空**；tags JSON；唯一键 `(publisher_id,asset_type,name)`；14 个单列索引；`pin_order` 置顶；`hot_score` 离线重算；`public_latest_version` 与 `latest_version` 分离（对外只露已审）。
- `market_asset_versions`（DDL:1-18、models:97-123）：唯一 `(asset_id,version)`；`file_path` S3 key、`artifact_sha256`、版本级 `moderation_status/publish_result`；FK 到资产。
- 审核聚合：主表 moderation 由版本行重算（任一通过=APPROVED；无通过有待审=PENDING；全驳=REJECTED，models:37-41）；`market_skill_reviews` 存规则+LLM 审查结果（models:143-181）。
- **评价**：版本/资产两级审核与 public_latest_version 分离**沿用**；但①时间可空、②counts 与内容同表、③**force 可原地覆盖同版本内容**（`services/plugin.py:1347-1358` 直接改 file_path/artifact_sha256）→ 版本号不是内容_immutable 标识（改进，§3.3）；④无租户维度（我们镜像域平台级+市场域租户级分离，沿用其平台级思路但补租户引用边界）。

### 1.3 存储

- key 布局 `{root}/{publisher_id}/{asset_id}/{version}/{name}_{version}.zip`，root 按类型八目录（`services/plugin.py:399-414,2633-2656`）；另存解包重打的 `.raw.zip`（去外层 wrapper，供非 CLI 安装）。
- 预签名 GET 默认 **1800s**（`core/s3_storage_client.py:156-157,333-363`）；图标/预览响应期预签名。
- 删除：先删 DB 行（事务内）→ 逐 prefix 删 S3 → 失败 `db.rollback()`（`services/plugin.py:2484-2505`）。**缺陷**：多 prefix 中途失败回滚后，已删的 S3 对象无法恢复 → 存储与 DB 不一致窗口；且硬删无 tombstone。
- **评价**：zip+sha256+双包（原包/安装包）**沿用**；预签名 TTL 我们收紧到 300s 且逐请求鉴权复核（改进）；删除不一致窗口与无 tombstone **不采用**（我们永不删上游对象、本地撤回只写状态，§4.4）。

### 1.4 发布与更新机制

- 发布：校验流水线 → 上传 S3 → 事务写资产+版本 → 失败清理已传对象（`services/plugin.py:1390-1393`）；`plugin_type` 一经确定不可变（:1320-1333）；同版本冲突 409 `version_exists`，force 才覆盖（:1400-1406）。
- `update_time` 刷新点仅四处：新建发布(:1261)、续版发布(:1337)、删版本回退 latest(:2475)、审核通过(:3364)；**计数原子自增绝不改写 update_time**（`repositories/market_assets_repository.py:751-763,810-819`）。
- 排序：`pin_order` 非空恒排最前升序，其余按 order_by（repo:674-681）；`top_k` 截断 total（repo:664-693）；搜索走 retrieval 索引（BM25/向量/能力树），不可用回退 MySQL LIKE（repo:605-616）。
- **评价**：update_time 语义干净 **沿用**（辅轨水位线依赖它）；pin/top_k 陷阱 **规避**（主轨不传 top_k/keyword，辅轨不提前终止）；force 覆盖 **防御**（sha 变化即新内部修订，§3.3）。

### 1.5 校验流水线

- `validation/_pipeline.py`：zip 安全（DecompressCounter、safe_read_zip_member、validate_zip_safety）、外层 `plugin.yaml` 唯一且恰两段（:63-79）、按类型 layout 校验（skill frontmatter、agent_asset 外层引用、agent_mcp、app）、PNG 预览校验；限额 512MiB/1000 条目/解压 512MiB（`validation/constants.py:133-136`）。
- **评价**：校验清单 **沿用并补齐**（我们加单文件/深度/符号链接限制与脱敏 lint，§5）；LLM 审查（skill_review）**不采用**为必需依赖（我们审核以人工+规则预检为准，LLM 可选后置）。

### 1.6 调度与搜索

- APScheduler cron：索引全量重建、skill-tag LLM 分类、hot_score 重算（`main.py:472-494`）；Redis 增量 index flush 间隔≥60s、flush 锁 TTL 3600s（:495-543）。**无对外 delta/webhook/sitemap**。
- **评价**：离线重算类任务 **不采用**（hot_score/LLM 分类/Milvus 推荐非必需）；我们调度用平台既有 Celery beat；搜索首期 PostgreSQL 谓词查询+LIKE，不引检索引擎（顶层已决）。

---

## 2. 对照决策总表

| 主题 | 上游做法 | 我们的决策 | 理由 / 代价 |
|---|---|---|---|
| 资源类型与接口形状 | 单 /plugins + plugin_type | **沿用**（网关兼容同形状） | 客户端零重写；代价=网关需精确别名适配 |
| 版本/资产两级审核 + public_latest_version | 有 | **沿用语义**（镜像只收已审版本） | 避免把待审内容镜像进内网 |
| zip + sha256 + 原包/安装包双包 | 有（raw.zip） | **沿用**（install.zip 语义对齐） | 安装器期望最浅 manifest |
| 版本内容不可变 | **否**（force 原地覆盖） | **改进**：内部修订以 (asset,version,sha) 唯一，force 覆盖产生 supersedes 新行 | 冻结快照不被上游静默换内容；代价=多一列 supersedes |
| 删除 | 硬删 DB+S3，无 tombstone，回滚有不一致窗口 | **改进**：mirror_status 台账 + 两轮确认 + 完整性门禁；对象永不物理删 | 可审计可回滚；代价=存储占用与回收任务后置 |
| 增量 | 无 since/delta | **改进**：主轨全量差集 + 辅轨 update_time 水位线（持久化、成功才推进） | 捕获硬删；代价=周期全量扫描（实测千级/类，可控） |
| 预签名 | 1800s 默认 | **改进**：300s + 签发前谓词复核 + 不转凭证 | 撤权延迟收敛；代价=客户端需续签重试（既有重试链覆盖） |
| 租户/授权 | 无租户；private 靠用户群组 | **不采用群组**：市场受众规则（部门/角色/个人）+ 版别 + 匿名分离 | 复用既有治理；群组语义与企业组织模型冲突 |
| hot_score / LLM 分类 / Milvus 推荐 / Playground | 有 | **不采用**（首期） | 非必需依赖，私有化运维爆炸；推荐降级本地排序 |
| 搜索 | retrieval 索引 + LIKE 回退 | **首期 LIKE + 谓词**，索引后置 | 千级目录谓词查询足够；有测量再引索引 |
| 计数 | int 原子自增同表 | **沿用原子自增**，但镜像域不存互动计数（市场用量走 market_usage_events） | 单一用量事实源 |
| 时间字段 | bigint ms 可空 | **改进**：timestamptz 非空 + 上游 ms 原值保留列 | 可排序可审计；兼容上游 ms 展示 |

---

## 3. 数据结构（Platform PostgreSQL，平台级，无 tenant_id）

### 3.1 hub_upstream_sources

```sql
CREATE TABLE hub_upstream_sources (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  source_key VARCHAR(64) NOT NULL,                -- 稳定标识，如 openjiuwen-official
  base_url VARCHAR(512) NOT NULL,                 -- 上游基址；租户投稿源（tenant-upload:*）为空串；服务层强制 https（loopback 受控例外）+ SSRF 拦截
  kind_whitelist JSONB NOT NULL DEFAULT '[]',     -- hub plugin_type 数组，空=全部八类
  schedule_cron VARCHAR(64) NOT NULL DEFAULT '0 */6 * * *',
  enabled BOOLEAN NOT NULL DEFAULT TRUE,
  credential_ref VARCHAR(128) NOT NULL DEFAULT '',-- 凭据管理器引用，不存明文
  download_host_whitelist JSONB NOT NULL DEFAULT '[]',
  redistribution_license VARCHAR(16) NOT NULL DEFAULT 'unverified',
  last_watermark_ms BIGINT,                       -- 辅轨水位线，成功才推进
  version INTEGER NOT NULL DEFAULT 1,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  CONSTRAINT uq_hub_sources_key UNIQUE (source_key),
  CONSTRAINT ck_hub_sources_license CHECK (redistribution_license IN ('unverified','approved','restricted')),
  CONSTRAINT ck_hub_sources_url CHECK (source_key LIKE 'tenant-upload:%' OR base_url LIKE 'https://%'),
  CONSTRAINT ck_hub_sources_version CHECK (version >= 1)
);
COMMENT ON TABLE hub_upstream_sources IS '官方 hub 上游源配置（平台级）';
```

`redistribution_license <> 'approved'` 的源**禁止自动镜像**，仅允许离线导包（顶层风险④）。

### 3.2 hub_assets

```sql
CREATE TABLE hub_assets (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  source_id UUID NOT NULL REFERENCES hub_upstream_sources(id) ON DELETE RESTRICT,
  upstream_asset_id VARCHAR(64) NOT NULL,
  kind VARCHAR(32) NOT NULL,                      -- agent-template/agent-group/skill/swarmskill/agent-plugin/agent-mcp/system-plugin/app
  name VARCHAR(128) NOT NULL,
  display_name VARCHAR(128) NOT NULL,
  summary VARCHAR(4096) NOT NULL DEFAULT '',
  category VARCHAR(64) NOT NULL DEFAULT '',
  tags JSONB NOT NULL DEFAULT '[]',
  icon_object_key VARCHAR(512) NOT NULL DEFAULT '',
  latest_public_version VARCHAR(32),
  upstream_update_time_ms BIGINT,                 -- 上游原值，仅展示与辅轨比对
  mirror_status VARCHAR(16) NOT NULL DEFAULT 'active',
  status_reason VARCHAR(500) NOT NULL DEFAULT '',
  showcase BOOLEAN NOT NULL DEFAULT FALSE,        -- 平台匿名橱窗精选（顶层 §6.2）
  first_synced_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  last_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  missing_suspect_since TIMESTAMPTZ,
  missing_suspect_run_id UUID,                    -- 上一轮 full run 也 suspect 才确认删除
  revoked_at TIMESTAMPTZ,
  version INTEGER NOT NULL DEFAULT 1,
  CONSTRAINT uq_hub_assets_upstream UNIQUE (source_id, upstream_asset_id),
  CONSTRAINT ck_hub_assets_status CHECK (mirror_status IN ('active','upstream_removed','revoked')),
  CONSTRAINT ck_hub_assets_status_reason CHECK (mirror_status = 'active' OR length(btrim(status_reason)) > 0),
  CONSTRAINT ck_hub_assets_kind CHECK (kind IN ('agent-template','agent-group','skill','swarmskill','agent-plugin','agent-mcp','system-plugin','app'))
);
CREATE INDEX ix_hub_assets_kind_status ON hub_assets (kind, mirror_status);
CREATE INDEX ix_hub_assets_showcase ON hub_assets (id) WHERE showcase;
COMMENT ON TABLE hub_assets IS '官方 hub 镜像资产台账（平台级，删除只写状态不物理删）';
```

### 3.3 hub_asset_versions（内部不可变修订）

```sql
CREATE TABLE hub_asset_versions (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  asset_id UUID NOT NULL REFERENCES hub_assets(id) ON DELETE RESTRICT,
  upstream_version VARCHAR(32) NOT NULL,
  artifact_sha256 CHAR(64) NOT NULL,
  install_sha256 CHAR(64),                        -- 去 wrapper 安装包摘要
  object_key VARCHAR(512) NOT NULL,               -- 原包
  install_object_key VARCHAR(512) NOT NULL DEFAULT '',
  file_size BIGINT NOT NULL,
  manifest JSONB NOT NULL DEFAULT '{}',           -- 解析后的 manifest/plugin.yaml 摘要快照
  preview_object_key VARCHAR(512) NOT NULL DEFAULT '',
  upstream_moderation_status VARCHAR(16) NOT NULL DEFAULT 'APPROVED',
  internalized_at TIMESTAMPTZ,                    -- NULL=清单已见、制品未内化
  supersedes_id UUID REFERENCES hub_asset_versions(id) ON DELETE RESTRICT,
  revoked_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  CONSTRAINT uq_hub_versions_content UNIQUE (asset_id, upstream_version, artifact_sha256),
  CONSTRAINT ck_hub_versions_sha CHECK (artifact_sha256 ~ '^[0-9a-f]{64}$'),
  CONSTRAINT ck_hub_versions_install_sha CHECK (install_sha256 IS NULL OR install_sha256 ~ '^[0-9a-f]{64}$')
);
CREATE INDEX ix_hub_versions_asset_ver ON hub_asset_versions (asset_id, upstream_version);
COMMENT ON TABLE hub_asset_versions IS '镜像不可变内容修订；上游 force 覆盖同版本号时新增行并 supersedes 旧行';
```

**force 覆盖防御**：同步发现同 `(asset, upstream_version)` 的 sha 与台账不同 → 插入新行（supersedes 旧行），**不更新旧行**；市场冻结 target 继续引用旧行；治理页显示「上游同版本号内容已变更」提示送审新修订。

### 3.4 hub_sync_runs

```sql
CREATE TABLE hub_sync_runs (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  source_id UUID NOT NULL REFERENCES hub_upstream_sources(id) ON DELETE RESTRICT,
  kind VARCHAR(32) NOT NULL,                      -- run 粒度=(source,kind,track)，锁同粒度
  track VARCHAR(8) NOT NULL,                      -- full | watermark
  status VARCHAR(16) NOT NULL DEFAULT 'running',
  integrity_ok BOOLEAN NOT NULL DEFAULT FALSE,    -- 全量翻页完整且 fetched==total 才真
  watermark_before_ms BIGINT,
  watermark_after_ms BIGINT,
  seen_count INTEGER NOT NULL DEFAULT 0,
  added_count INTEGER NOT NULL DEFAULT 0,
  updated_count INTEGER NOT NULL DEFAULT 0,
  suspect_count INTEGER NOT NULL DEFAULT 0,
  removed_count INTEGER NOT NULL DEFAULT 0,
  error TEXT NOT NULL DEFAULT '',
  started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  finished_at TIMESTAMPTZ,
  CONSTRAINT ck_hub_runs_track CHECK (track IN ('full','watermark')),
  CONSTRAINT ck_hub_runs_status CHECK (status IN ('running','success','partial','failed'))
);
CREATE INDEX ix_hub_runs_source_time ON hub_sync_runs (source_id, started_at DESC);
CREATE INDEX ix_hub_runs_prev_ok ON hub_sync_runs (source_id, kind, track, started_at DESC) WHERE integrity_ok;
COMMENT ON TABLE hub_sync_runs IS '同步批次账目（追加为主），供治理页与对账';
```

### 3.5 对象存储布局

```text
正式桶  hub-mirror/{source_key}/{upstream_asset_id}/{artifact_sha256}/artifact.zip
        hub-mirror/{source_key}/{upstream_asset_id}/{artifact_sha256}/install.zip
        hub-mirror/{source_key}/{upstream_asset_id}/{artifact_sha256}/icon.webp
        hub-mirror/{source_key}/{upstream_asset_id}/{artifact_sha256}/preview.webp
隔离桶  hub-staging/{run_id}/{upstream_asset_id}/...   （校验通过后 copy 到正式键，失败整目录清理）
```

键含 sha → 同资产同内容天然幂等去重；**不做全局内容地址 CAS**（跨资产同包概率低，属过度设计）。分发复用 S3 预签名（300s）或 Nginx X-Accel 受保护路径（内网未暴露 S3 时）。

---

## 4. 同步算法

### 4.1 主轨（full，权威）

```text
acquire 锁(source, kind)（主辅轨同粒度共用，串行；单 kind 一轮预算远小于后台 2h 上限）
run = insert(kind, track=full, status=running)
items, ok, total = fetch_all_pages(kind)          # page_size=200；不传 top_k/search_keyword
if not ok or len(items) != total:
    run.integrity_ok = False; process_adds_updates(items); finish(partial)   # 跳过删除判定
else:
    run.integrity_ok = True
    seen = {asset_id}
    adds    = seen - ledger
    updates = {a: version_set(a) 有新 version 或 public_latest_version 变化
                  或 upstream_update_time_ms 变化}   # 仅这些候选拉版本详情比 sha；
                                                    # force 覆盖必刷新 update_time(上游:1337)，故可被发现
    missing = ledger_active(kind) - seen
    prev_ok = 该(source,kind)最近 integrity_ok=true 的 full run
    for a in missing:
        if a.missing_suspect_run_id == prev_ok.id: confirm_removed(a)
        else: a.missing_suspect_run_id = run.id; a.missing_suspect_since = now
    for a in seen: a.last_seen_at = now; 清 suspect 字段
    apply adds/updates（sha 变化 → 新修订 supersedes）
finish(success); release lock
emit events: hub_asset_added / updated / removed_confirmed / content_superseded
```

`confirm_removed`：mirror_status=upstream_removed + status_reason；联动引用该资产任一修订的 active market_target → suspended(reason=upstream_removed) + 通知租户管理员（市场册 §3）；**对象与版本行保留**。

### 4.2 辅轨（watermark，快速通道）

```text
同一把锁(source,kind)内执行（主轨之后或独立调度）
page=1; stop=False
while not stop:
    resp = GET plugins(plugin_type, order_by=update_time, desc=true, page, 200)
    失败 → run.status=failed; 不推进水位线; break
    if resp.items 为空: stop=True; break                 # 越界空页即终止
    for item in resp.items:
        if item.update_time < watermark: continue        # pin 行可能旧，跳过但不终止
        candidate → 拉版本详情比 sha → 新修订/更新台账
    if max(item.update_time for page) < watermark: stop=True   # 连续整页旧才停
    page += 1
完整成功且候选全部处理 → source.last_watermark_ms = max_seen_update_time; run.watermark_after_ms
```

辅轨**不做删除判定**；重放幂等靠 sha 比对。水位线为**源级共享**：逐 kind 辅轨推进取 max；某 kind 辅轨可能遗漏的旧更新由主轨版本集合差集兜底（主轨权威）。

### 4.3 调度与失败

Celery beat 按 source.schedule_cron（默认 6h）逐 kind 派发 + 治理页手动（幂等键=source+kind+触发者+分钟桶）；失败指数退避 5·2^n 上限 300s、尊重 Retry-After；**锁粒度=(source,kind)**，单 kind 单轮翻页+候选详情预算控制在后台任务 2h 上限内（千级/类实测几十页），超时即 partial 不推进水位线。每轮写 run；`partial` 轮不清 suspect、不推进水位线。

### 4.4 撤回与回收

- 超管撤回：hub_assets.mirror_status=revoked + revoked_at；版本行 revoked_at；全渠道阻断（市场册）；按 sha 反查受影响 target/安装记录。
- 对象回收任务（后置 P2）：仅回收「无任何市场引用、无安装记录、revoked/removed 超过保留期」的正式键；删除前复核引用；隔离桶按 run 结束即清。

---

## 5. 内化流水线

触发：**引入送审即异步启动内化**（introductions / 投稿预检通过后派发任务），**批准事务前必须已完成**（市场册 revalidate 复核 internalized_at 与 sha，未完成 409 INTERNALIZING）；清单阶段仅内化 icon/preview。Q5 语义据此细化：内化完成不晚于上架批准。

> **已被增补册修订（2026-12-24）**：拉包+内容快照前移到同步阶段（新增/变更修订即拉包生成快照）；引入时若快照已就绪直接复用，未就绪才走本流水线兜底。详见 [全量拉包与内容快照同步留痕详细设计](./WorkPal官方Hub全量拉包与内容快照同步留痕详细设计_2026-12-24.md) §4。

```text
1 取上游 artifact 预签名 → 下载到隔离桶（下载主机白名单校验；禁重定向到白名单外）
2 校验：sha256==上游声明；PK 魔数；CRC；条目≤1000；解压总量≤512MiB；单文件≤64MiB；深度≤32；
        拒绝绝对路径 / .. / 符号链接；plugin.yaml 唯一且恰两段；最浅唯一 manifest.json；
        按 kind schema（skill frontmatter name==目录名；agent manifest；mcp.json/cli.json；app index.html）
3 脱敏 lint：本机绝对路径 / 疑似密钥 / PII → 记 evidence；镜像不阻断，上架预检阻断（市场册 §3）
4 生成 install.zip：仅 wrapped 类型（agent-*/system-plugin/app）去外层 plugin.yaml wrapper（对齐上游 raw.zip 语义），重压并算 install_sha256；
        plain skill/swarmskill 包无外层 wrapper → install_object_key=object_key、install_sha256=artifact_sha256（不重压）
5 icon.png≤5MB→256px webp；preview≤5MB→1600px/≤2MB webp
6 copy 隔离→正式键；事务**更新清单阶段已建的版本行**（object_key/install_object_key/install_sha256/manifest/internalized_at=now），非新插；失败清隔离目录、行保持未内化
```

许可：source.redistribution_license=approved 才允许自动内化；restricted 源仅离线导包入口（离线包束 manifest+sha256sums，校验同 §5.2-3）。

---

## 6. 镜像治理面 API 契约（超管 / 租户引入）

| Method/Path | 权限 | 说明 |
|---|---|---|
| GET `/api/v1/market-governance/hub/sources` | platform.hub.manage | 源列表（含 license/水位线/最近 run） |
| POST/PATCH `/api/v1/market-governance/hub/sources[/{id}]` | platform.hub.manage | expected_version + 幂等键；base_url SSRF 校验 |
| POST `/api/v1/market-governance/hub/sources/{id}/sync` | platform.hub.manage | 手动触发，逐 kind 派发返回 run_ids；同(source,kind)锁排队不并发 |
| GET `/api/v1/market-governance/hub/sources/{id}/runs?cursor&limit` | platform.hub.manage | 批次账目 |
| GET `/api/v1/market-governance/hub/assets?kind&status&q&cursor&limit` | platform.hub.manage | 镜像库浏览（含 suspect/revoked） |
| GET `/api/v1/market-governance/hub/assets/{id}/versions` | platform.hub.manage | 修订链（supersedes） |
| POST `/api/v1/market-governance/hub/assets/{id}/showcase` | platform.hub.manage | 匿名橱窗精选开关，expected_version；**校验 source.redistribution_license=approved，否则 422** |
| POST `/api/v1/market-governance/hub/assets/{id}/revoke` | platform.hub.manage | reason 必填 + 幂等键；联动 suspend |
| GET `/api/v1/market-governance/hub/introducible?kind&cursor` | market.introduce（租户管理员） | 仅 active+license approved 的公共库投影 |
| POST `/api/v1/market-governance/hub/introductions` | market.introduce |  body={asset_id, version_id, 建议标题/简介/分类/受众建议} → 生成 publication_request（市场册 §3） |

错误语义沿用平台稳定原因码（401/404/403/409/422/429/503）；列表 cursor 绑定筛选与排序末键。

---

## 7. 验收矩阵（S1）

| 用例 | 期望 |
|---|---|
| 上游新增资产 | 一轮 full 后台账 active + icon 内化；事件发出 |
| 上游发新版 | 新版本行；在架 target 不换版；治理「可更新」 |
| 上游 force 覆盖同版本换 sha | 新修订 supersedes；旧冻结 target 内容不变；提示送审 |
| 上游硬删 | 第一轮 suspect、第二轮 confirmed；target suspended + 通知；对象保留 |
| 分页中断 / 上游 5xx / fetched!=total | run.partial；**零误删除**；suspect 不推进 |
| 辅轨崩溃重放 | 水位线不推进；sha 比对幂等无重复行 |
| 断上游 | 镜像目录/制品/安装继续服务；run failed 退避 |
| license unverified 源 | 自动镜像拒绝；离线导包可用 |
| 超管撤回 | 全渠道新签发阻断；按 sha 反查覆盖 |
| 并发手动+定时 | 同(source,kind)锁串行；run 不交错 |
| 内化未完成时批准 | 409 INTERNALIZING；审核 UI 显示内化进度；完成后批准通过 |
| showcase 标记未许可源 | 422 拒绝；匿名面不露出 |
| 单 kind 超预算 | run.partial；水位线不推进；下轮续跑幂等 |

---

## 8. 残余风险与后置

- 删除发现延迟 = 周期×2（两轮确认代价，已接受）；上游 `app` 线上启用状态 S0 核对。
- 全局 CAS、检索索引、离线许可、对象回收任务后置 P2/P3。
- 上游契约漂移：S0 契约样本双向比对纳入 CI（市场册 §4）。