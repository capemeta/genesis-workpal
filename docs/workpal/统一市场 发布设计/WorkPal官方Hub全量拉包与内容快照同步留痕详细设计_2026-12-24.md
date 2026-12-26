# WorkPal 官方 Hub 全量拉包、内容快照与同步留痕详细设计

2026-12-24 · 开发详细设计 · 状态：已实现（P1–P4；按用户最新指示采用“单包快照对象 + 本地解压缓存 + 实时进度动画”，见 §3.1/§3.5/§4.3；design-review 3 轮闭环 + 实现后 review-fix-rereview）

依据与配套：
- [顶层设计_2026-12-24](./WorkPal官方Hub镜像与Studio能力市场统一治理顶层设计_2026-12-24.md)
- [镜像与同步详细设计_2026-12-24](./WorkPal官方Hub镜像与同步详细设计_2026-12-24.md)（本册是其**增补修订**：同步阶段全量拉包、内容快照、同步留痕与保留策略；未冲突部分继续有效）
- [市场接入与消费网关详细设计_2026-12-24](./WorkPal桌面制品市场接入与消费网关详细设计_2026-12-24.md)

证据约定：`HUB` = `D:\Work\workspace\python\ai-coding-refererce\openjiuwen-skillhub`；`PLATFORM` = `genesis-ai/genesis-ai-platform`。行号基于当前工作区。

---

## 0. 用户决策记录（2026-12-24）

| 编号 | 决策 | 设计落点 |
|---|---|---|
| D1 | 若上游可增量则首版全部拉；若只能全量则定时全量且间隔拉长。担心“某大类只有一个大包” | §1 核实粒度与增量能力；§4 首版全量 + 高频辅轨 + 低频主轨 |
| D2 | 直接拉官方，暂不设置限制或至少放宽 | §2.3 默认全八类、预览上限放宽可配置；安全硬上限保留 |
| D3 | 不自动后台回填 1235 条，由用户在页面操作 | §4.6 手动同步/预热/重建入口；部署不自动下载存量 |
| D4 | 定时同步记录保留 30 条、手动约 15 条，**分开保留互不覆盖** | §5.3 按 trigger_type 分轨保留；§4.5 定时节奏不被手动重置 |

---

## 1. 上游粒度与增量能力核实

### 1.1 包粒度：不是“大类一个大包”

- 列表 `GET /api/v1/plugins?plugin_type=...` 返回**逐资产** items（`asset_id`、`public_latest_version`、`all_versions`、`update_time`），分页 page_size≤200（`HUB/marketplace/plugins_market/schemas/plugin.py:378-425`；`PLATFORM/services/hub_mirror/client.py:168-195`）。
- 制品 `GET /api/v1/artifacts/{asset_id}?version=...` 返回**单资产单版本**的预签名 `download_url + checksum_sha256 + file_size`（`client.py:214-229`）。
- 实测各 kind 独立计数：agent-template 452、agent-group 138、agent-plugin 287、agent-mcp 135、system-plugin 14、app 33、swarmskill 1295、skill 31701。**不存在类别级合并大包**。
- 结论：可以按资产/版本粒度增量拉取与跳过；“全量拉”指把白名单内所有资产的当前修订包拉到本地，而非下载一个类别压缩包。

### 1.2 增量能力

- ✔ `order_by=update_time&desc=true` 可用，且计数自增不改写 update_time（`HUB/repositories/market_assets_repository.py:751-763,810-819`）→ 辅轨水位线增量成立。
- ✘ 无 `since/updated_after` 参数、无 webhook、无 delta/tombstone（`schemas/plugin.py:378-425` 全字段核对）→ **删除只能靠主轨全量差集发现**。
- ⚠ `pin_order` 置顶与搜索重排会破坏跨页时间单调 → 辅轨终止必须“整页最大 update_time 严格早于水位线”才停，时间缺失保守继续（`PLATFORM/services/hub_mirror/diff.py:82-91` 已实现）。

### 1.3 策略结论

| 场景 | 策略 |
|---|---|
| 首版/存量补齐 | 用户在治理页手动触发全量同步，把白名单内所有资产当前修订拉包+生成快照（D3：不自动执行） |
| 日常变更 | 辅轨 watermark 高频增量（默认 30 分钟），只处理 update_time ≥ 水位线的候选 |
| 删除/对账 | 主轨 full 低频全量（默认每日 1 次，间隔可拉长），完整性门禁 + 两轮 suspect 确认 |
| 若上游未来连排序增量都不可用 | 配置退化为纯定时全量，间隔拉长；辅轨关闭 |

---

## 2. 目标、不变量与限制口径

### 2.1 目标

1. 同步后 Studio 详情、文件预览、审核、WorkPal 安装**均不依赖公网**：读本地不可变修订与内容快照。
2. 先比较再处理：清单差集 → 完整性门禁 → 只对新增/变更/快照缺失的修订拉包。
3. 新增、版本更新、同版本 force 覆盖、上游删除、恢复、人工撤回全部有状态机与留痕。
4. 定时与手动同一管道、同一事件表；保留策略分轨，互不覆盖。

### 2.2 关键不变量

- 修订唯一键 `(asset_id, upstream_version, artifact_sha256)`；内容列只读；force 覆盖产生 supersedes 新行，旧行不改写。
- 内容快照与修订 1:1，绑定同一 artifact_sha；快照可由已存原包重建，不回源。
- 删除只写状态（`upstream_removed`/`revoked`），对象与版本行保留；在架 target 钉住已批准修订，不自动换版。
- 人工 `revoked` 不被上游同步复活；`upstream_removed` 上游重新出现可恢复 active。
- 匿名橱窗只下发名称/简介/图标/标签，**绝不下发文件内容或文件树**。

### 2.3 限制口径（D2：放宽产品限制，保留安全硬上限）

| 项 | 默认 | 说明 |
|---|---|---|
| 品类白名单 | 空 = 全八类（含 skill） | 不再默认排除 skill；31k 量级靠并发/分批/断点续跑承载（§4.4） |
| 文本快照单文件 | 2 MiB（可配置） | 超出只进文件树索引，标记不可预览 |
| 文本快照单修订总量 | 32 MiB（可配置） | 超出截断并置 truncated=true |
| 文本快照文件数 | 2000（可配置） | 超出截断 |
| 图片/二进制 | 默认不提取内容，仅文件树元数据 | 可选增强：小图提取（后置，不在本期） |
| ZIP 安全硬上限 | 512 MiB 包 / 1000 条目 / 解压 512 MiB / 单文件 64 MiB / 深度 32 / 拒绝对路径、`..`、符号链接、加密包 | **安全边界，不可关闭**（`PLATFORM/services/hub_mirror/package.py:12-66`） |
| 并发 | 单类目 4 + 跨类目制包全局 4（`HUB_MIRROR_CONCURRENCY` / `HUB_MIRROR_PACKAGE_CONCURRENCY`） | 多 kind 手动并行时避免 7×8 并发压垮事件循环/上游；ZIP 解析放线程池 |
| 下载边界 | https（loopback 受控例外）、SSRF 拦截、下载主机白名单、禁重定向 | 安全边界保留 |
| 许可 | `redistribution_license=approved` 才允许自动拉包/内化 | 顶层风险④保留 |

---

## 3. 数据模型增量（Platform PostgreSQL）

### 3.1 新增 `hub_asset_contents`（修订内容快照，1:1）

```sql
CREATE TABLE hub_asset_contents (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  version_id UUID NOT NULL REFERENCES hub_asset_versions(id) ON DELETE RESTRICT,
  status VARCHAR(16) NOT NULL DEFAULT 'pending',      -- pending | ready | failed
  file_index JSONB NOT NULL DEFAULT '[]',             -- 全量文件树元数据，见 §3.1.1
  overview JSONB NOT NULL DEFAULT '{}',               -- 解析出的结构化概览，见 §3.1.2
  snapshot_object_key VARCHAR(512) NOT NULL DEFAULT '', -- 单个内容快照包（gzip JSON：path -> text）
  snapshot_bytes BIGINT NOT NULL DEFAULT 0,
  file_count INTEGER NOT NULL DEFAULT 0,              -- 包内条目总数
  text_file_count INTEGER NOT NULL DEFAULT 0,         -- 已提取文本文件数
  text_bytes BIGINT NOT NULL DEFAULT 0,               -- 已提取文本总字节
  truncated BOOLEAN NOT NULL DEFAULT FALSE,           -- 是否因上限截断
  extractor_version INTEGER NOT NULL DEFAULT 1,       -- 解析器版本，升级可重建
  error TEXT NOT NULL DEFAULT '',
  generated_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  CONSTRAINT uq_hub_contents_version UNIQUE (version_id),
  CONSTRAINT ck_hub_contents_status CHECK (status IN ('pending','ready','failed'))
);
CREATE INDEX ix_hub_contents_status ON hub_asset_contents (status, updated_at);
COMMENT ON TABLE hub_asset_contents IS '镜像修订内容快照：文件树索引+结构化概览+单个内容快照包对象（不逐文件存对象）';
```

> **存储形态（用户 2026-12-24 指示，已按此实现）**：对象存储里**不**按文件拆开存大量小对象；每个修订只增加**一个** `content.json.gz` 快照包（内含文本文件映射）+ 原有的原包/安装包/图标。文件预览时把快照包解压到**本地缓存目录**（默认系统临时目录 `genesis-hub-content-cache/{artifact_sha}/`，可用 `HUB_CONTENT_CACHE_DIR` 指定），按路径直接读本地文件；缓存按修订数上限（`HUB_CONTENT_CACHE_MAX_REVISIONS`，默认 300）淘汰最旧目录。

选择 1:1 独立表而非塞进 `hub_asset_versions`：file_index/overview 可能较大，列表/修订链查询不需要加载；快照有独立生成状态与重建生命周期。

#### 3.1.1 file_index 条目结构

```json
{
  "path": "agents/leader/AGENT.md",
  "size": 12345,
  "sha256": "…64hex…",
  "is_text": true,
  "language": "markdown",
  "previewable": true
}
```

- 全部条目都进索引（含二进制/超大文件），`previewable=false` 时不在内容快照包内；包装类（agent-*/system-plugin/app）路径按安装包形态去掉外层 `top_dir`，与 WorkPal 文件预览一致。
- 文本内容进入**单个** `content.json.gz`（路径 -> 文本），预览时下载到本地缓存目录解包后按路径读文件；不在对象存储逐文件建对象。
- 路径规范化后拒绝穿越/符号链接（与 ZIP 校验一致）。

#### 3.1.2 overview 结构（best-effort，解析不到置空，不硬失败）

```json
{
  "main_doc_path": "agents/leader/AGENT.md",
  "members": [{"name": "…", "role": "leader"}],
  "skills": ["family-education"],
  "tools": ["behavior_observation_summary"],
  "domains": ["家庭教育"],
  "sample_prompts": ["帮我改善孩子拖延和亲子冲突的问题"],
  "changelog": "…",
  "dependencies": ["…"]
}
```

解析来源：`plugin.yaml`、`manifest.json`、`SKILL.md` frontmatter、`AGENT.md`/`README.md` 标题与约定段落。主文档优先级：agent-template/agent-group 取 `AGENT.md`（leader 优先），skill/swarmskill 取 `SKILL.md`，其余兜底 `README.md`。解析失败只记 evidence，不阻断快照 ready。

### 3.2 `hub_sync_runs` 增列（留痕与分轨保留）

```sql
ALTER TABLE hub_sync_runs
  ADD COLUMN trigger_type VARCHAR(16) NOT NULL DEFAULT 'schedule',
  ADD COLUMN triggered_by UUID REFERENCES users(id) ON DELETE SET NULL,
  ADD COLUMN batch_id UUID,
  ADD COLUMN total_count INTEGER NOT NULL DEFAULT 0,
  ADD COLUMN processed_count INTEGER NOT NULL DEFAULT 0,
  ADD COLUMN skipped_count INTEGER NOT NULL DEFAULT 0,
  ADD COLUMN failed_count INTEGER NOT NULL DEFAULT 0,
  ADD COLUMN resume_cursor VARCHAR(128) NOT NULL DEFAULT '',
  ADD COLUMN stage VARCHAR(32) NOT NULL DEFAULT '',
  ADD COLUMN current_item VARCHAR(255) NOT NULL DEFAULT '',
  ADD CONSTRAINT ck_hub_runs_trigger CHECK (trigger_type IN ('schedule','manual'));
CREATE INDEX ix_hub_runs_retention ON hub_sync_runs (source_id, kind, track, trigger_type, started_at DESC);
CREATE INDEX ix_hub_runs_batch ON hub_sync_runs (batch_id) WHERE batch_id IS NOT NULL;
```

语义约定：
- 现有 `seen/added/updated/suspect/removed_count` 保持**扫描/计划计数**（与现状兼容）。
- `total_count/processed/skipped/failed_count` 与 `stage/current_item` 为**实时进度字段**：`processed/total` 驱动前端进度条，`stage` 表示 scanning/fetching/done，`current_item` 显示当前处理条目标识（已实现）。
- `resume_cursor`：候选处理断点，分轨语义见 §4.4（full=asset_id 游标；watermark=page:offset）；success 时清空。
- `batch_id`：一次手动触发多 kind 的归组 ID；定时为 NULL。
- 存量行迁移默认 `trigger_type='schedule'`。

### 3.3 新增 `hub_sync_events`（item 级留痕，只追加）

```sql
CREATE TABLE hub_sync_events (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  seq BIGINT GENERATED BY DEFAULT AS IDENTITY,          -- 事件单调序号（同事务内时间线稳定排序）
  run_id UUID NOT NULL REFERENCES hub_sync_runs(id) ON DELETE CASCADE,
  source_id UUID NOT NULL REFERENCES hub_upstream_sources(id) ON DELETE RESTRICT,
  kind VARCHAR(32) NOT NULL,
  upstream_asset_id VARCHAR(64) NOT NULL,
  asset_id UUID REFERENCES hub_assets(id) ON DELETE SET NULL,
  version_id UUID REFERENCES hub_asset_versions(id) ON DELETE SET NULL,
  change_type VARCHAR(32) NOT NULL,
  from_version VARCHAR(32),
  to_version VARCHAR(32),
  artifact_sha256 CHAR(64),
  message TEXT NOT NULL DEFAULT '',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  CONSTRAINT ck_hub_events_type CHECK (change_type IN (
    'added','version_added','version_superseded','metadata_updated',
    'content_generated','content_rebuilt','suspect_removed','confirmed_removed',
    'restored','skipped_unchanged','failed'
  )),
  CONSTRAINT ck_hub_events_sha CHECK (artifact_sha256 IS NULL OR artifact_sha256 ~ '^[0-9a-f]{64}$')
);
CREATE INDEX ix_hub_events_run ON hub_sync_events (run_id, seq);
CREATE INDEX ix_hub_events_asset ON hub_sync_events (asset_id, seq);
CREATE INDEX ix_hub_events_source_type ON hub_sync_events (source_id, change_type, created_at);
COMMENT ON TABLE hub_sync_events IS '同步 item 级变更事件（只追加），随 run 保留策略级联清理';
COMMENT ON COLUMN hub_sync_events.seq IS '事件单调序号，run 事件按 seq 升序、资产历史按 seq 降序游标分页';
```

### 3.4 `hub_upstream_sources` 增列（双轨调度）

```sql
ALTER TABLE hub_upstream_sources
  ADD COLUMN watermark_schedule_cron VARCHAR(64) NOT NULL DEFAULT '*/30 * * * *';
```

- `schedule_cron`：主轨 full 周期，默认改为 `0 3 * * *`（每日，间隔拉长，D1）。
- `watermark_schedule_cron`：辅轨增量周期，默认 30 分钟；**空串 = 关闭辅轨**（D1 退化场景：纯定时全量）。
- 两轨到期判定都只看 **trigger_type='schedule' 且同 track** 的最近 run（§4.5），手动不重置定时节奏。

### 3.5 对象存储布局增补

```text
hub-mirror/{source_key}/{upstream_asset_id}/{artifact_sha256}/artifact.zip    -- 规范包：上游 raw.zip（安装就绪，单包）
hub-mirror/{source_key}/{upstream_asset_id}/{artifact_sha256}/content.json.gz -- 单个内容快照包（文本映射）
hub-mirror/{source_key}/{upstream_asset_id}/icon/{icon_sha}.webp
```

> **实现修正（2026-12-24 首轮真同步发现）**：上游存在两套包——原始 ZIP（外带 wrapper，声明摘要在部分资产过期）与 raw.zip（安装就绪、摘要与字节一致、外层 wrapper 已剥离）。统一以 `is_cli_download=false` 的 **raw.zip 作为规范包**：每个修订只存 1 个制品 ZIP（同时作为安装包）+ 1 个内容快照包 + 图标；不再二次重打包 install.zip。既解决 18 条校验和过期、24 条 swarmskill 嵌套 SKILL.md 校验失败，也符合 WorkPal 实际消费的 raw.zip 形态；历史按原始 ZIP 落库的旧修订保留不改写，新同步会生成 supersedes 新修订。

同 sha 前缀天然幂等去重；**不按包内文件拆对象**。预览本地缓存：`{HUB_CONTENT_CACHE_DIR 或系统临时目录}/genesis-hub-content-cache/{artifact_sha}/files/{path}`；孤儿对象由回收任务按“无 DB 引用”清理（后置 P2）。

### 3.6 实现勘误与权威来源

- 现网/模型中 `hub_sync_runs.track` 已为 `VARCHAR(16)`（'watermark' 9 字符），旧册 §3.4 DDL 的 `VARCHAR(8)` 滞后；`hub_asset_versions.install_file_size` 已存在，旧册 §3.3 未列。
- 本册 DDL 均为**增量**；全量结构权威来源为 `PLATFORM/models/hub_mirror.py` 与 `docker/postgresql/init-schema.sql` + 按日期增量迁移。旧册冲突片段以本册与模型为准。

---

## 4. 同步流水线（先比较，再拉包）

### 4.1 主轨 full

```text
claim lock(source, kind, track=full)；stale running 回收 failed
scan 全量清单（page_size=200，不传 top_k/keyword）
integrity = 翻页未超限 且 fetched == total
if not integrity:
    只处理 adds/updates；跳过删除判定；run.partial
else:
    diff plan：added / update_candidates / suspect_first / confirmed_removed
    （沿用 diff.plan_full_run，两轮 suspect 确认）
处理候选（§4.3）；写 events
seen 清 suspect；suspect_first 标记；confirmed_removed → upstream_removed + 联动 suspend
upstream_removed 资产重新出现在 seen → 恢复 active + 写 restored 事件（revoked 不复活）
finish：status = success（integrity 且 failed_count=0 且无断点，清空 resume_cursor）/ partial（integrity=false、或 failed_count>0、或超预算留断点）/ failed（扫描或锁致命错误）
partial 原因写入 run.error（incomplete_scan / item_failures / budget_checkpoint），UI 据此区分展示
```

### 4.2 辅轨 watermark

```text
claim lock(source, kind, track=watermark)
按 update_time desc 翻页；候选 = update_time ≥ 水位线（时间缺失保守纳入）
整页最大 update_time < 水位线 才停；空页/短页终止
处理候选（§4.3）；不做删除判定
全程成功才推进 source.last_watermark_ms；run 记录 before/after
```

### 4.3 候选处理：比较 → 拉包 → 快照 → 落库

对每个候选资产：

1. 拉版本详情得 `(version, sha)`（sha 空则 artifacts 兜底，沿用现状）。
2. **比较本地**：
   - 修订 `(asset, version, sha)` 已存在且 `hub_asset_contents.status='ready'` → `skipped_unchanged`，只刷新元数据/last_seen；
   - 修订存在但快照 pending/failed 且原包已存 → 从本地原包重建快照（不回源），记 `content_rebuilt`；
   - 修订不存在、或 sha 变化、或修订存在但原包/快照缺失 → 进入拉包流水线。
3. 拉包流水线（单修订，raw.zip 规范包）：
   ```text
   artifact(is_cli_download=false) → 下载 raw.zip → 校验 artifact.checksum_sha256
   ZIP 安全校验 + analyze_package（内存 zipfile；CPU 解析/哈希/gzip 放线程池 asyncio.to_thread）
   跨类目全局制包信号量 HUB_MIRROR_PACKAGE_CONCURRENCY（默认 4），避免 7 个 kind 并行叠并发
   extract_content_snapshot：
     - 遍历条目生成 file_index（path/size/sha/is_text/language/previewable）
     - raw.zip 已是安装形态（wrapper 已剥离）；包装类若仍有顶层目录按 top_dir 归一
     - 文本判定：扩展名 + UTF-8 可解码 + 单文件≤上限；文本汇入单个 content.json.gz（gzip JSON）
     - 总量/文件数超限 → truncated=true，停止继续提取但索引完整
     - parse overview（best-effort）
   upload artifact.zip（raw 同时即安装包）+ 单个 content.json.gz
   DB 事务：upsert hub_asset_versions（supersedes 旧行）+ upsert hub_asset_contents(status=ready)
            + 写 hub_sync_events（version_added / version_superseded / content_generated）
   失败：savepoint 回滚该修订；写 failed 事件；不阻断整批；已传孤儿对象交回收
   ```
   预查本地修订/内容状态后立即结束只读事务，再等待网络下载，避免长网络等待占用数据库连接。
4. 仅元数据变化（包 sha 未变）→ 更新 HubAsset 展示字段，记 `metadata_updated`。
5. 网络并发 semaphore（默认 8，可配置），DB 写串行、按批 savepoint + commit；单资产失败隔离。

### 4.4 容量与断点续跑（skill 31k 量级）

- 候选按批处理（批大小 = 并发数），每批 commit；断点语义：
  - full：候选按 upstream_asset_id 排序，`resume_cursor` = 已处理到的 asset_id，**仅当因预算中断且本轮无失败条目时**保留并自动续跑（成功、item_failures、incomplete_scan 均清空游标重扫，避免跳过失败项）；
  - watermark：partial（超预算或有失败条目）**不推进水位线**，下一轮从第一页重新扫描，靠 `(version,sha)` 比对幂等跳过已处理项；`resume_cursor=page:offset` 仅作进度记录（避免分页漂移错位）。
- 单 kind 单轮预算 `HUB_MIRROR_RUN_BUDGET_SECONDS`（默认 3300s，小于 Celery soft_time_limit 3600s）；接近预算时主动 finish partial 并保留断点。最新 partial run 必在保留窗口内，续跑不会丢断点。
- 首版全量由用户按 kind 手动触发（D3），可逐类推进；不要求一轮跑完全部 31k。
- **待验证假设**：skill 31k 全量的耗时/存储/上游请求量未实测。验证路径：先手动单 kind（swarmskill 1295）试跑，记录 processed/耗时/存储增量，再推算 skill 量级并调整并发与批大小；不预设指标。
- 监控指标：每轮 processed/skipped/failed、耗时、存储增量；失败率超阈值告警（复用平台任务监控）。

### 4.5 调度与手动互不影响（D4）

- beat 派发器对每个 enabled source：
  - full 到期 = `croniter(schedule_cron, 最近 schedule+full run.started_at) <= now`；
  - watermark 到期 = `croniter(watermark_schedule_cron, 最近 schedule+watermark run.started_at) <= now`；
  - **手动 run 不参与到期判定**，避免手动频繁导致定时永不执行。
- 手动同步：`POST /sources/{id}/sync` 记录 `trigger_type='manual'、triggered_by、batch_id`，逐 kind 走 **track=full** 同一管道（含拉包+快照）；辅轨 watermark 仅定时调度。返回 batch_id 供 UI 轮询。
- 锁粒度沿用 `(source, kind, track)` running 部分唯一索引；full 与 watermark 可重叠，但修订唯一键 + 行锁 + sha 比对保证幂等；删除判定仅 full 权威。
- 运行中批次每批 commit 刷新 `updated_at` 作为心跳；超过 `HUB_MIRROR_RUN_IDLE_SECONDS`（默认 300s）无心跳回收为 failed，避免后端重启后 running 记录阻塞新同步长达 2 小时。

### 4.6 存量与重建入口（D3：不自动回填）

| 入口 | 行为 |
|---|---|
| 治理页「手动同步」 | 对该源白名单逐 kind 全量同步（含拉包+快照），trigger=manual |
| 资产详情「拉取并生成快照」 | 单资产：无原包则拉包流水线；有原包则本地重建 |
| 资产详情「重建快照」 | 仅从已存原包重建（extractor_version 升级后批量可用） |
| 部署/迁移 | **不自动下载存量**；只建表/列与默认值 |

---

## 5. 留痕、保留与治理 UI

### 5.1 Run 级留痕

每次同步（定时/手动）必有 run：trigger_type、triggered_by、batch_id、track、integrity_ok、水位线 before/after、计划计数、processed/skipped/failed、resume_cursor、status、error、起止时间。

### 5.2 Item 级留痕

`hub_sync_events` 只追加；类型覆盖 §3.3 CHECK 列表；资产详情「同步历史」按 asset_id 查最近事件；批次详情按 run_id 查时间线。

### 5.3 保留策略（D4：分轨互不覆盖）

- 保留粒度：`(source_id, kind, track, trigger_type)`。**N=30/15 按每条同步序列计，不是全局总数**：这样手动/定时、全量/增量互不挤占，任何一类的定时历史都不会被手动或其他类覆盖（D4 的核心诉求）。若后续希望限制全局总行数，另加总量上限配置，不改变分轨语义。
- 定时（schedule）每序列保留最近 **30** 条 finished run；手动（manual）每序列保留最近 **15** 条 finished run；配置项 `HUB_SYNC_RUN_RETENTION_SCHEDULED=30`、`HUB_SYNC_RUN_RETENTION_MANUAL=15`。
- 清理任务：每轮 run 结束后异步触发 + 每日兜底；只删 finished 且超出保留数的 run，`hub_sync_events` 随 run CASCADE 删除；**running 永不删**。
- 手动增多不会挤掉定时记录；治理页可按 trigger 过滤，定时是否按时跑一目了然。
- 取舍：超出保留窗口的 item 事件不可查；资产长期 lineage 由版本链 + first_synced_at/last_seen_at 永久保留（已接受）。

### 5.4 治理 UI 增量

- 同步批次列表：触发方式（定时/手动）、track、状态、计划 vs 实际、失败数、耗时；按 trigger 过滤；**运行中批次显示实时进度条动画（百分比/阶段/当前条目/跳过与失败计数，前端每 1.8s 轮询）**；点开看 item 事件时间线。轮询偶发失败保留上次列表并跳过本 tick 决策，避免界面闪回“暂无批次记录”；概览统计每 3 次轮询刷新一次降低后端压力。
- 手动同步按钮：显示 batch 进度（轮询 run status），失败可重试；断点续跑提示。
- 资产详情抽屉页签：**内容详情 / 文件预览 / 概览 / 修订与来源 / 同步历史**（默认打开内容详情）。
  - 内容详情：主文档 Markdown 安全渲染（rehype-sanitize）；快照未生成时显示状态与「拉取并生成快照/重建」；
  - 文件预览：左树右代码查看器（CodeTextPreview 行号/高亮/复制），二进制占位；
  - 概览：包内结构化 overview + 元数据 + 匿名橱窗说明；
  - 修订与来源：版本链、sha、大小、changelog、撤回；
  - 同步历史：该资产最近 events。
- 快照状态：pending/failed 显示明确原因与「拉取并生成 / 重建」按钮；ready 秒开。
- 匿名橱窗不变：仅名称/简介/图标/标签。

---

## 6. API 契约增量

| Method/Path | 权限 | 说明 |
|---|---|---|
| GET `/market-governance/hub/sources/{id}/runs?trigger&track&status&batch_id&cursor&limit` | platform.hub.manage | 批次列表，支持 trigger/track/status/batch 过滤 |
| GET `/market-governance/hub/runs/{run_id}/events?cursor&limit` | platform.hub.manage | item 事件时间线 |
| POST `/market-governance/hub/sources/{id}/sync` | platform.hub.manage | 返回 `{batch_id, kinds[]}`；trigger=manual |
| GET `/market-governance/hub/assets/{id}/content` | platform.hub.manage 或 market.introduce（仅公共 approved 源） | 返回 overview + file_index + status；tenant-upload 源返回 404 |
| GET `/market-governance/hub/assets/{id}/content/file?path=…` | 同上 | 返回单文件文本内容（校验 path 在索引内且 previewable）；tenant-upload 源返回 404 |
| POST `/market-governance/hub/assets/{id}/content/rebuild` | platform.hub.manage | 从已存原包重建；无原包则走拉包流水线 |
| GET `/market-governance/hub/assets/{id}/detail` | 同上 | 现有详情；内容快照状态/索引/概览由 content 接口获取 |
| GET `/market-governance/hub/assets/{id}/events` | 同上 | 资产级同步历史事件（倒序分页） |

错误语义沿用平台稳定原因码；content/file 对未索引/不可预览路径返回 422；匿名接口不暴露 content。

---

## 7. 迁移与实施顺序

1. **P1  schema 与留痕**：新增 contents/events 表、runs/sources 增列、init-schema 与增量迁移同步；存量 runs 默认 schedule；保留任务与配置（同步维护 `.env.example`）。
2. **P2 同步拉包+快照**：候选处理接入拉包流水线与快照提取；断点续跑；events 写入；调度双轨到期判定修正。
3. **P3 内容 API 与 UI**：content/file/rebuild 接口；详情抽屉页签；批次/事件 UI；手动同步进度。
4. **P4 验收与监控**：验收矩阵全量跑；存储/失败率监控；孤儿对象回收任务（P2 后置）。

迁移注意：新列均带默认值，存量行兼容；`hub_asset_contents` 初始为空，存量已内化修订由用户手动「重建快照」补齐（D3）。

---

## 8. 验收矩阵

| 用例 | 期望 |
|---|---|
| 首版手动全量同步 | 白名单内资产当前修订拉包+快照 ready；run trigger=manual、triggered_by 记录 |
| 上游新增资产 | 辅轨/主轨发现 → 拉包+快照 → added/version_added/content_generated 事件 |
| 上游发新版 | 新修订 supersedes；在架 target 不换版；治理提示可更新 |
| 上游 force 同版本换 sha | 新修订 supersedes；旧冻结内容不变；version_superseded 事件 |
| 上游硬删 | 第一轮 suspect、第二轮 confirmed；target suspended；对象保留 |
| 分页中断/fetched!=total | run.partial；零误删除；suspect 不推进 |
| 单 kind 超预算 | partial + resume_cursor；下轮续跑幂等无重复修订 |
| 已存在且 sha 一致 | skipped_unchanged，不重复下载 |
| 快照 failed 后重建 | 从本地原包重建 ready，不回源；content_rebuilt 事件 |
| 定时 vs 手动保留 | 手动 20 条后定时仍保留最近 30 条；分轨互不覆盖 |
| 手动频繁 | 定时 full/watermark 仍按 cron 到期执行（不被手动重置） |
| 断上游 | 详情/文件预览/安装继续可用（读本地快照）；run failed 退避 |
| 匿名访问 content | 401/403；橱窗仅元数据 |
| skill 31k 全量 | 分批+断点可完成；失败隔离；存储/耗时有监控 |
| 文本超限 | truncated=true；索引完整；超限文件不可预览但可见元数据 |
| 路径穿越/符号链接包 | 校验拒绝；failed 事件；不落半成品 |

---

## 9. 残余风险与取舍

- 存储增长：已知 1235 条约 782MB 原包；skill 31k 全量后原包+文本快照体积需实测监控；回收任务后置 P2。
- 上游请求量：全量拉包阶段每新增/变更修订一次 artifacts+download；并发受限+断点续跑+失败退避承载。
- 删除发现延迟 = 主轨周期×2（两轮确认，已接受）。
- 保留窗口外 item 事件不可查（D4 取舍）；长期 lineage 靠版本链。
- 快照解析 best-effort：overview 字段缺失不阻断，UI 不硬凑。
- 图片/二进制内容预览本期不做，仅文件树元数据（可选增强后置）。
