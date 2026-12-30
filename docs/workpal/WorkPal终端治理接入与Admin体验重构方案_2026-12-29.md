# WorkPal 终端治理接入与 Admin 体验重构方案

> 日期：2026-12-29
> 文档层次：总体设计 + 核心跨端契约设计（覆盖 WorkPal 端、Genesis Platform API 与启元AI Admin 前端）
> 关联基线：
> - [WorkPal一期账号审计端侧开发说明](WorkPal一期账号审计端侧开发说明_2026-12-29.md)
> - [WorkPal统一环境配置契约与私有化部署架构设计方案](WorkPal统一环境配置契约与私有化部署架构设计方案_2026-12-29.md)

---

## 1. 背景与问题诊断

当前 WorkPal 一期账号审计与终端治理已完成端云核心链路闭环（设备快照上报、策略上下文协商、受管任务门禁、模型代理单次句柄、界面交付回执与 Admin 管理/审计台）。但在实际部署与使用验收中，暴露出显著的**工程实现细节外泄**与**高门槛配置**问题，使企业管理员和实施人员难以顺畅上手：

| 序号 | 现状痛点 | 影响环节 | 根因 |
|---|---|---|---|
| 1 | 端侧接入需手工编辑 `workpal-governance.json`，人工复制 `tenant_ids`、`deployment_id`，且重复填写 `platform_base_url`、`auth_issuer`、`client_id` 与 45 个 `allowed_fields` | WorkPal 端 + 实施交付 | 治理配置与统一环境配置（`genesis-env.json`）割裂；本应由服务端下发或自动生成的标识被前置成了客户端静态手写文件 |
| 2 | 本地源码/测试联调缺 `install-description.json` 签名夹具即锁死 `INSTALL_IDENTITY_UNAVAILABLE` | WorkPal 端开发联调 | 未区分正式发版包与本地非受管开发态 |
| 3 | 冷启动无正向反馈：Admin 未发布首版策略前，客户端登录后既无设备台账也不提示原因；审计页默认打开「上个自然周」空看板 | Platform + Admin 前端 | 设备登录感知与任务管控发布强耦合；审计默认视图放在历史周期归档报表而非实时状态与日志 |
| 4 | 后台界面充斥协议与运维术语：`受理根任务数（分母）`、`已呈现确认数（分子）`、`已观察流/缺口流`、`上下文刷新 300s / 离线队列 16.0 MiB`、`wp-enterprise-kylin10-la1-deb >= 1`、`按显式部门集合保存` | Admin 前端 + Platform 视图契约 | 直接将后端协议字段、数据库口径和运维限流参数映射到租户业务界面 |
| 5 | 策略配置交互繁琐且割裂：部门不支持「全员」与「包含下级新建部门」；版本限制未复用「WorkPal 版本管理」；改一个开关必须走「保存草稿 → 再发布」两步；「管理」与「审计」入口分散且缺少接入指引 | Admin 前端 + Platform API | 缺少面向企业 IT 管理员的任务动线设计 |

---

## 2. 设计目标、非目标与核心不变量

### 2.1 设计目标

1. **零手工抄 UUID、零重复配 URL**：彻底消除人工复制 `tenant_ids`、`deployment_id` 和重复配置服务端地址；90% 企业场景实现“装包登录即纳管（Zero-Touch）”，10% 政务/强内网锁死场景实现“Admin 一键导出签名配置，0 手写 JSON”。
2. **协议参数系统内置，前台只留核心业务开关**：把 45 个采集字段白名单、6 个时间窗参数、心跳/流时长/离线队列上限全部收口为系统内置基线，租户管理员只关心「管哪些人、放哪些入口、最低啥版本、给员工看什么告知」。
3. **开箱即用的实时正反馈**：端云连通后 10 秒内即可在 Admin 看到已登录终端与实时任务流水；首次使用提供 3 步极简开通向导与清晰的接入状态自检。
4. **全面业务化语言与动线收敛**：Admin 界面去工程黑话、复用「WorkPal 版本管理」版本下拉、支持全员/动态子部门继承、支持「保存并生效」一键发布。
5. **平滑演进、向后兼容**：保留既有 `/api/workpal-audit/v1/*` 核心可靠投递协议、本地加密防丢队列与 `workpal-governance.json` 旧包兼容性，不推倒重来。

### 2.2 非目标

- **不扩大一期采集内容边界**：仍严格维持 `body_mode=off`，不采集对话正文、任务输入输出、附件、文件清单、工具参数或原始运行日志。
- **不改变既有安全与合规底线**：不放松强合规包的 Fail-Closed 防降级约束，不取消聚合统计的小样本保护与无个人考勤/排行原则，不取消审计调阅留痕。
- **不建设在线二进制重打包服务（作为 P2 可选增强）**：本次推荐方案通过「零配置账号驱动 + Admin 一键导出只读配置包」解决分发痛点，不将复杂的跨平台（Windows EXE / 麒麟 DEB）服务端在线重签名打包纳入 P0/P1 必选范围。
- **不改造数字员工、群聊、定时任务与外部 IM 的一期拦截边界**。

### 2.3 核心不变量（Invariants）

1. **隐私告知前置不变量**：无论账号驱动模式还是强锁死模式，**在用户明确确认当前版本隐私/审计告知前，端侧绝对不得采集设备硬件快照，也不得上报 `POST /logins` 或任何业务审计事件**。
2. **双层防绕过与强锁死不变量（诚实安全边界）**：
   - **账号级防逃逸（所有安装包通用，不可绕过）**：只要登录账号属于已开启治理的租户，即使在用户级安装目录（如 Windows `%LocalAppData%`）下被删改了本地 `governance` 配置，登录后仍由服务端权威拉入受管态并执行门禁；已确认受管的会话在重启断网期间保持受管，绝不降级回 `ordinary`。
   - **机器级强锁死（轨道 B，Fail-Closed）**：当安装包携带受管锁定声明（`genesis-env.json` 中 `governance.required == true`，或旧版 `workpal-governance.json` 中 `managed == true`）且配合操作系统只读安装目录（如 Linux `/opt/workpal` root 权限或 Windows 机级安装）+ 独立签名发行标识（`install-description.json` / `genesis-env.required`）时，自动强制 `config_locked = true`，忽略环境变量与本地覆写；配置损坏或目标不匹配时进入 `restricted`，绝不回退普通模式。对于用户可写目录的个人级安装，本地锁死用于合规预告知与防误登私号，不宣称能抵抗本机文件写权限用户的刻意逆向。
3. **单一环境真相源不变量**：`genesis_governance` 的 `platform_base_url`、`auth_issuer`、`client_id` 统一从 `genesis_env` 解析结果继承，不再维护第二套独立端点来源。
4. **服务端策略权威不变量**：租户是否纳入托管、部门成员归属、允许入口、最低客户端版本、采集画像档位与告知文案版本，一律以服务端权威配置为准；客户端不得自行放宽策略或篡改租户归属。
5. **合规报表与运行监控分层不变量**：
   - **运行态监控与审计流水**（已登录终端数、今日任务/拦截总数、同步健康灯、授权审计员查看的流水明细）面向端云联通验证与安全追溯，不受小样本人数阈值遮蔽，单条调阅记入调阅日志；
   - **合规周期报表**（按部门/组织维度的使用率、覆盖率、交付率周/月聚合）严格执行小样本保护阈值（默认 3 人）且绝不提供个人排行或考勤判断；
   - 所有策略变更均生成递增修订号（`revision`）与管理员操作审计记录。

---

## 3. 端云接入架构重构（核心架构设计）

### 3.1 双轨零手工接入模型

借鉴 Chrome Enterprise（云端托管 + Enrollment Token）、Microsoft Intune 与钉钉/飞书企业管理后台的成熟实践，将 WorkPal 接入收口为两条清晰轨道，**全部消除手工编辑治理 JSON**：

| 维度 | 轨道 A：账号驱动（Zero-Touch，默认推荐，覆盖 ~90% 场景） | 轨道 B：部署锁死（Managed Lock，强合规/政务，覆盖 ~10% 场景） |
|---|---|---|
| 典型场景 | 企业私有化标准交付、SaaS/混合企业租户、研发测试联调 | 政务内网、涉密/强合规单位（要求登录前即告知、单租户锁死、禁止降级为普通版） |
| 客户端本地治理配置 | **无**（只需标准 `genesis-env.json` 配好 `base_url`） | 合并入随包 `genesis-env.json` 的 `governance` 块，**由 Admin 后台一键导出** |
| 触发纳管时机 | 用户使用企业账号完成 OIDC 登录后，向 Platform 探测当前租户治理状态 | 启动即进入受管态，登录前展示预登录告知，并强校验登录账号所属租户匹配 |
| 用户拒绝告知的处理 | 阻止进入该企业租户受管功能，引导退出企业账号（零设备采样、零事件上报） | 阻断全部受管入口（保持现有 `notice_required` / 未登录态，零设备采样） |
| 个人账号/非受管租户 | 保持 `ordinary` 模式，零采样、零上报、零队列 | 明确拦截并提示“当前客户端已由本单位锁定，仅允许登录指定组织账号” |

### 3.2 配置合一：收口进 `genesis-env.json` v2（兼容旧版 `workpal-governance.json`）

废除独立的“手工填写 `workpal-governance.json`”路径，将其简化并合并进 [genesis-env.example.json](../../jiuwenswarm/resources/genesis-env.example.json) 的可选 `governance` 字段中：

#### 场景 1：轨道 A（标准企业私有化 —— 仅 1 个 `base_url`，无需写 `governance`）

```json
{
  "schema_version": 2,
  "environment_name": "XX集团启元AI环境",
  "deployment_mode": "private",
  "base_url": "https://ai.corp.internal",
  "client_id": "genesis-workpal-native",
  "config_locked": true
}
```

#### 场景 2：轨道 B（强合规锁死 —— 由 Admin 一键下载生成，禁止人工手写）

```json
{
  "schema_version": 2,
  "environment_name": "XX单位政务内网环境",
  "deployment_mode": "private",
  "base_url": "https://ai.gov.internal",
  "client_id": "genesis-workpal-native",
  "config_locked": true,
  "governance": {
    "required": true,
    "deployment_id": "服务端自动生成的部署UUID",
    "allowed_tenant_ids": ["服务端自动填入的当前租户UUID"],
    "prelogin_notice": {
      "title": "组织空间托管与安全审计告知",
      "controller": "XX单位信息中心",
      "contact": "it-support@gov.internal",
      "purpose": "保障受管办公任务合规运行、故障排查与安全审计追溯",
      "recipients": "本单位获授 WorkPal 管理与审计权限的管理员",
      "collected_scope": "受管账号登录设备概要、获准应用打开结果、任务状态与策略记录（不保存对话与任务正文、附件与产物）",
      "retention_summary": "按本单位合规留存周期保管，到期自动清理",
      "rights_channel": "通过本单位信息化服务台提交查阅或异议申请"
    }
  }
}
```

**端侧配置解析与兼容规则**：
1. 端点来源统一从 `genesis_env.load_genesis_env()` 获取，不再从 `governance` 中读取或重复校验 `platform_base_url` / `auth_issuer` / `client_id`。
2. `deployment_id` 权威来源：
   - **轨道 B（锁死包）**：以 `genesis-env.json` 中 `governance.deployment_id` 为本地锚点，登录后与已认证的 `GET /api/workpal-audit/v1/session-init` 返回的 `deployment_id` 严格比对，不一致时直接 Fail-Closed 报 `DEPLOYMENT_MISMATCH`；
   - **轨道 A（账号驱动）**：直接以已认证的 `GET /api/workpal-audit/v1/session-init` 返回的 `deployment_id` 作为本机隔离键（不再依赖可能尚未完成的异步 `bootstrap` 缓存，消除冷启动竞态且安全级别更高）。
3. 兼容旧包：若检测到历史 `workpal-governance.json`（或 `WORKPAL_GOVERNANCE_RELEASE_CONFIG`），仍按轨道 B 解析；若与 `genesis-env.json` 同时存在，则以 `workpal-governance.json` 优先并打印弃用告警日志，确保存量测试和灰度包零破坏。

### 3.3 端云统一握手与状态流转（解决“未确认先采”“窗口超时”与“跨进程动态判定”）

#### 端云全流程时序

```mermaid
sequenceDiagram
    autonumber
    actor User as 员工 (WorkPal 客户端)
    participant Env as genesis_env
    participant Auth as WebHost/OIDC
    participant Gov as AgentServer/governance
    participant Plat as Genesis Platform API
    participant Admin as Admin 管理后台

    Note over Env,Plat: 阶段 1：启动拓扑发现（无认证、不阻塞启动）
    Env->>Plat: GET /api/v1/workpal/bootstrap
    Plat-->>Env: { endpoints, auth, governance_supported }

    Note over User,Auth: 阶段 2：账号登录（写入 session.governance_session_mode="verifying"）
    User->>Auth: OIDC 登录完成（携带 platform.workpal.audit.write）
    Auth->>Gov: POST /internal/session-changed（只要已登录即触发）
    Gov->>Plat: GET /api/workpal-audit/v1/session-init (Bearer token)
    Plat-->>Gov: { managed, tenant_id, deployment_id, policy_state,<br/>in_scope, observe_only, profile_preset, profile_revision,<br/>allowed_fields, notice_required, notice, notice_ref }

    alt managed == false (轨道 A 且租户未开启治理)
        Gov-->>Auth: 更新 session.governance_session_mode = "ordinary"
        Gov-->>User: 零采样、零上报、零弹窗、零定时轮询
    else managed == true 且 notice_required == true
        Gov-->>Auth: 更新 session.governance_session_mode = "managed"（阻断受管业务）
        Gov-->>User: 弹出云端下发的审计告知对话框（此时尚未采集设备！）
        alt 用户点击「同意并继续」
            User->>Gov: POST /api/genesis/governance/notice/ack
            Gov->>Plat: POST /api/workpal-audit/v1/notice-ack { notice_ref, notice_revision }
            Plat-->>Gov: { acked: true, acked_at, report_deadline_at }
            Note over Gov: 获准后以 max(login_at, acked_at) 为采集窗基准，执行单次受控采样
            Gov->>Plat: POST /api/workpal-audit/v1/logins { login_ref, snapshot, missing, ... }
            Plat-->>Gov: { status: "stored", admission_mode: "account", ... }
            Plat-->>Admin: 「终端设备」列表立刻出现该终端！
        else 用户点击「暂不同意（退出组织账号）」或关闭弹窗
            Gov-->>User: 保持 notice_required 阻断全部受管入口与企业模型，提供一键退登
        end
    else managed == true 且 notice_required == false (本版本已同意过)
        Gov-->>Auth: 更新 session.governance_session_mode = "managed"
        Note over Gov: 按服务端 allowed_fields 采样并上报登录设备
        Gov->>Plat: POST /api/workpal-audit/v1/logins
        Plat-->>Gov: { status: "stored" }
    end

    Note over Gov,Plat: 阶段 3：策略上下文协商与业务执行
    Gov->>Plat: POST /api/workpal-audit/v1/context
    alt 首版策略已生效且用户在适用范围内
        Plat-->>Gov: { state: "ready", stream_id, allowed_surfaces, min_build, ... }
        Gov-->>User: 正常使用受管入口，实时上报任务/策略/回执事件
        Plat-->>Admin: 「任务与安全日志」秒级可见！
    else 管理员处于草稿态且显式开启了「设备登录预登记」
        Plat-->>Gov: { state: "observe_only", reason_code: "POLICY_DRAFT_OBSERVE" }
        Gov-->>User: 仅维持设备台账上报，不拦截日常任务
        Plat-->>Admin: 「终端设备」可见（标注“仅预登记·未纳管任务”）
    end
```

### 3.4 关键机制取舍与精确契约（消除开发期歧义）

1. **必须拆分「静态发行版锁死」与「运行时动态受管」两个判定原语（关键架构修正）**：
   - 现有端侧 12 个模块、25+ 处代码（`oidc.py`、`store.py`、`routes.py`、`remote.py`、`agent_routes.py`、`gating.py`、`model_bridge.py`、`genesis_workbench/*`、`model_transport.py`）直接以静态配置 `is_managed_release()` 作为短路开关；且前端 `GovernanceNoticeGate.tsx` 在初始 `managed=false` 时不订阅刷新事件。若不拆层，轨道 A 登录后所有门禁与弹窗都会静默失效。
   - **目标拆分**：
     - `is_locked_managed_release()`（静态发行级，等价原 `is_managed_release()`）：仅控制启动期预登录告知、`config_locked` 强制锁死、失败是否 `restricted`。
     - `is_governance_active()`（运行时会话级，跨进程统一读取加密 `GenesisSessionRecord.governance_session_mode`）：
       - 值为 `"none"`（未登录）或 `"ordinary"`（`session-init` 明确返回 `managed: false`）：全链路零开销短路，不建 outbox、不启动后台线程、不发任何审计请求；
       - 值为 `"verifying"`（刚登录待握手）或 `"managed"`（`session-init` 确认受管）：全链路激活 Web 宿主转发、AgentServer 门禁、模型单次句柄与前端告知；
       - **断网防降级**：已落盘为 `"managed"` 的 session 在重启断网时保持 `"managed"`，绝不回退 `"ordinary"`；新登录的 `"verifying"` 遇临时网络故障时受管功能等待握手（不放行绕过），直至 `session-init` 明确返回结果。
     - **前端零轮询事件驱动**：`GovernanceNoticeGate` 改为始终订阅认证登录/登出/切号事件（零定时器、零额外常驻轮询）；仅在登录完成或切号瞬间拉取 1 次 `/api/genesis/governance/status`，确认 `managed: true` 后才展示告知窗或开启受管态低频兜底刷新。
     - **存量在线用户的平滑纳管（解决“先登录、后开启策略”）**：若员工在管理员开启治理前已登录并落盘 `"ordinary"`，通过两条零常驻轮询路径自动感知策略开启：① 客户端重启恢复登录态或 `refresh_session` 刷新 Token 时，后台静默复查 1 次 `session-init`；② Platform 业务网关（模型代理 / 应用目录）在检测到该租户已开启治理但请求未带受管句柄时，返回响应头 `X-WorkPal-Governance-Required: 1`（或 `403 GOVERNANCE_ENROLLMENT_REQUIRED`），WorkPal 捕获后立即将当前会话切回 `"verifying"` 并触发 `session-init` 与前端告知弹窗，**无需用户手动退出重登**。
     - **进程间回环密钥就绪保证**：AgentServer 路由始终挂载；启动时除 `is_locked_managed_release()` 外，若存在 `governance_session_mode in {"verifying", "managed"}` 的已登录会话也自动触发 `resume_if_needed()`；内部回环密钥由 Web 宿主与 AgentServer 统一通过带文件锁的 `read_or_create_internal_secret()` 按需初始化，杜绝轨道 A 首次登录发送 `POST /internal/session-changed` 时因密钥未生成而 403。

2. **解决“先告知后采样”与 `max_first_report_delay_s`（300 秒）的时间窗冲突**：
   - 一期逻辑在 `service.py` 与 Platform 均按 `now - login_at <= 300s` 校验首次 `POST /logins`。在轨道 A 下，员工阅读告知弹窗可能超过 5 分钟，若仍只按 `login_at` 计时，点完同意就会立刻触发 `LOGIN_WINDOW_EXPIRED`。
   - **修订契约**：
     - `POST /api/workpal-audit/v1/notice-ack` 成功后返回服务端权威 `acked_at` 与 `report_deadline_at`（默认 `acked_at + max_first_report_delay_s`，且不超过本次登录的 `login_validity_s` 上限）；
     - Platform 校验 `POST /logins` 时，若该 `user_id` 在本次登录后刚刚完成 `notice-ack`，首次上报窗口基准取 `max(login_at, acked_at)`；端侧同步以 `acked_at` 刷新本次登录采样超时基准；
     - 若用户在告知窗停留超过整个登录会话有效期（如 8 小时），返回 `LOGIN_WINDOW_EXPIRED` 并由前端展示明确的“登录已过期，请重新登录”按钮，不静默卡死。

3. **轨道 A 拒绝告知 / 关闭弹窗时的强闭环**：
   - 在 `session-init` 返回 `managed: true, notice_required: true` 后，后端会话态立刻锁定为 `notice_required`，**拦截全部受管入口（应用助理、受管主聊天）与企业模型代理调用**。
   - 前端弹窗支持两个清晰动作：**「同意并继续」** 与 **「暂不同意并退出当前组织账号」**；若用户按 `Esc` 暂时收起弹窗，后端拦截依然生效，用户下次发起受管操作时自动重新唤起告知弹窗，杜绝关闭弹窗绕过审计。

4. **内置 2 档采集画像（消灭客户端手写 45 个字段）**：
   - Platform 与 WorkPal 共同约定 2 个命名画像预设（服务端通过 `session-init` 下发 `profile_preset` + `profile_revision` + 权威 `allowed_fields`）：
     - `standard`（默认）：基础运行环境与设备概要（系统、架构、版本、CPU/内存/磁盘概况、局域网 IP、显示与显卡概况；**不含** `asset_tag`、`serial_number`、`bios_version`、`interfaces[].mac`）。
     - `asset`（增强资产）：在 `standard` 基础上启用上述 4 项硬件资产标识，由管理员在 Admin 后台通过单个开关控制。
   - 客户端采样器只按服务端本次下发的 `allowed_fields`（与本地 `SNAPSHOT_FIELD_NAMES` 安全白名单取交集）采集，**客户端配置文件不再存放 `login_profile` 数组**，彻底消灭 `PROFILE_CHANGED` 错配故障。

5. **消除「策略未发布」的中间模糊态（拍板明确语义）**：
   - **默认最佳实践**：将「开启治理」与「发布首版策略」合并为 Admin 3 步向导中的单个原子操作（**「开启管控并立即生效」**），避免出现“开了治理却没发策略”的半成品态。
   - **草稿态明确规则**：若管理员选择「仅存为草稿」尚未生效（`policy_state == "draft"`）：
     - 默认情况下（`observe_before_publish == false`），`session-init` 返回 `managed: false`，不打扰员工正常办公；
     - 仅当管理员在「客户端接入与分发」页主动开启 **「设备登录预登记（联调/盘点模式）」** 时，`session-init` 返回 `managed: true, policy_state: "draft", observe_only: true`：用户同意告知后上报 `POST /logins` 使 Admin「终端设备」立即可见，随后 `POST /context` 返回 `state: "observe_only"`（明确语义：**仅维持设备台账上报，不拦截业务任务、不强绑模型句柄**），直到首版策略发布后平滑切换为 `ready` 正式纳管。
   - **非适用部门员工处理**：策略已发布但当前登录员工不在适用部门内时，`session-init` 返回 `managed: true, in_scope: false, observe_only: false` → 端侧不做无意义弹窗与设备采集，保持 `ordinary`（除非管理员额外开启「全员设备盘点」），实现最小化采集。

6. **本地开发模式的安装身份处理（解决 `INSTALL_IDENTITY_UNAVAILABLE`）**：
   - 正式打包版本（`sys.frozen == True` 或 `deployment_mode == "private"` 或轨道 B 强锁死包）：**强制要求**校验已签名的 `install-description.json` + `install-description.sig.json` + `trust.json`，不可绕过。
   - 仅当 **同时满足** `not sys.frozen` 且 `deployment_mode == "standard"` 且非轨道 B 强锁死（研发本地源码跑 `start-backend.bat`）且未显式指定 `WORKPAL_UPDATE_DESCRIPTION_DIR` 时，自动生成带 `dev` 标记的本地开发身份（按当前 OS 自动推导 `target_key`，`build_no: 1`，`display_version: "0.0.0-dev"`，`edition: "enterprise"`），让研发本地联调开箱即用，同时不降低任何生产/私有化打包态的安全边界。

7. **旧版 Auth / 非启元登录的 Scope 兼容**：
   - `DEFAULT_SCOPES` 保持包含 `platform.workpal.audit.write`；若目标 Auth 服务未识别该可选 scope 而仅返回基础 scopes（`scope_authoritative` 中不含 `platform.workpal.audit.write`）：
     - 轨道 A 下若租户未开启治理，不应阻塞普通登录；仅当 `session-init` 确认租户要求受管或处于轨道 B 强锁死态时，才报 `AUDIT_SCOPE_MISSING` 并提示管理员检查 Auth 客户端 scope 授权。

---

## 4. Admin 管理端产品与交互重构方案

### 4.1 信息架构与导航收敛

将当前割裂的「WorkPal 管理」与「WorkPal 审计」按管理员核心工作流重组为 **5 个直观视图**（建议在左侧「运行与系统治理」下保留清晰入口，或将两者融合为「WorkPal 终端治理」主模块下的 5 个一级标签页；若需兼容现有菜单权限拆分为「治理配置」与「安全审计」，则将两页内部分区对齐如下）：

| 视图 | 定位 | 默认时间/内容 | 面向角色 |
|---|---|---|---|
| **1. 实时概览与接入向导** | 第一眼看“通没通、管了多少、今天情况” | 未开通时展示 **3 步开通向导**；已开通时展示 **今日 / 近 7 天实时指标**（活跃终端、受管任务数、交付成功率、策略拦截数）+ **端云健康状态灯** | IT 管理员 / 审计员 |
| **2. 任务与安全日志** | 实时流水排查（验证有没有日志的首选页） | 默认展示 **近 24 小时** 实时流水（时间、用户、部门、入口、应用、结果、拦截原因），支持按用户/部门/入口/状态筛选；点击单条进入时间线详情（触发调阅留痕） | 审计员 / 安全运维 |
| **3. 终端设备** | 合并原「登录设备」+「终端同步」 | 展示已登记终端列表（用户、设备名、操作系统、客户端版本、最近活跃、管控状态、同步健康度），支持筛选“同步异常/版本过低”终端 | IT 管理员 / 运维 |
| **4. 管控策略** | 极简 4 卡片配置 + 一键生效 | ① 管控范围（全员/指定部门） ② 允许使用的功能 ③ 客户端版本要求（关联版本管理下拉） ④ 员工隐私告知文案（内置默认模板） | IT 管理员 / 合规负责人 |
| **5. 客户端接入与分发** | 零手工接入闭环 | 展示当前租户接入模式、一键下载 **专属环境配置文件（`genesis-env.json`）**（区分普通企业版与政务锁死版）、内置接入验证检测器（实时检测是否有终端上报） | IT 管理员 / 实施运维 |
| *(归档子视图)* **合规周期报表** | 承载原「使用概览」的周/月合规统计 | 支持切换 **本自然周（累计）/ 上个自然周 / 上个自然月**，严格保留 **小样本保护阈值** 与“不提供个人排行/考勤”合规提示 | 合规负责人 / 管理层 |

### 4.2 首次开通「3 步极简向导」（消灭满屏 0 与配置门槛）

当租户首次进入（`policy_revision == 0`）时，顶部展示引导卡，替代当前的“尚未开放受管任务 / 未选部门（不可发布）”死锁提示：

```text
┌─────────────────────────────────────────────────────────────────────────┐
│  开启 WorkPal 终端治理（3 步完成，约 30 秒）                              │
│                                                                         │
│  ① 选择管控范围        ② 选择开放功能            ③ 确认并生效            │
│  ● 全公司所有员工       ☑ 应用助理                员工告知已预置标准模板   │
│  ○ 指定部门             ☑ AI 主对话               [预览/编辑告知文案]    │
│    (自动包含下级新部门)  □ 允许个人云模型                                 │
│                         客户端版本：不限制 ▾                             │
│                                                                         │
│                                    [仅存为草稿]  [开启管控并立即生效]    │
└─────────────────────────────────────────────────────────────────────────┘
```

- **默认勾选策略**：
  - 范围默认选中 **「全公司所有员工」**（不再强制展开部门树逐个勾选）；
  - 入口默认同时勾选 **`应用助理`** 与 **`AI 主对话`**（避免用户开启后在主聊天发消息却被静默拦截或无日志）；
  - 客户端最低版本默认 **「不限制（兼容所有已发版本）」**；
  - 员工隐私告知文案预置**开箱即用的合规默认模板**（自动代入租户名称），管理员只需确认或按需微调，无需从零编写。
- **一键生效机制**：点击 **「开启管控并立即生效」**，服务端在单个数据库事务内原子完成草稿创建与发布（生成 `revision = N` 并写入操作审计日志），同时保留「仅存为草稿」满足需要提前评审的场景。

### 4.3 管控策略页极简设计（前后台对照）

#### 暴露给管理员的 4 项核心配置（全部业务语言）

1. **管控范围**
   - 单选：`全公司` / `指定部门`
   - 选择指定部门时，默认开启 **`自动包含所有下级部门（含后续新建）`**（同时支持按需关闭为仅当前所选部门）。
2. **功能与模型权限**
   - 开关：`应用助理`（允许在业务应用侧栏使用 AI 助理）
   - 开关：`AI 主对话`（允许在 WorkPal 主界面使用受管对话）
   - 开关：`允许使用个人云模型`（关闭时仅允许使用本企业授权模型）
3. **客户端版本基线**
   - 按操作系统展示（如 `Windows (64位)`、`麒麟 V10 (龙芯)`），每个平台对应一个**版本下拉框**，选项直接读取「WorkPal 版本管理」已发布版本列表：`不限制`、`v0.2.10 及以上`、`v0.2.11 及以上`……
   - 彻底隐藏内部 `wp-enterprise-kylin10-la1-deb >= 1` 字符串，但在后台提交时自动映射为既有 `min_builds: { target_key: build_no }` 契约。
4. **隐私告知与设备信息级别**
   - 设备采集级别单选：`标准设备信息（推荐，仅采集系统与版本概要）` / `增强资产信息（额外采集设备序列号、资产编号与网卡 MAC）`
   - 告知文案编辑区（标题、责任部门、联系方式、查阅渠道等，修改并生效后自动递增 `notice_revision` 并触发终端重新确认）。

#### 彻底隐藏/内置的底层技术项（从租户后台移除）

- 移除 `上下文刷新 300s · 流时长 8h · 单任务 10m · 离线队列 16.0 MiB` 展示栏（收口为系统默认常量，仅平台级运维配置文件可调）。
- 移除 `45 个 allowed_fields` JSON 明细配置。
- 移除 `deployment_id` / `tenant_id` 人工复制要求（在「客户端接入与分发」页提供一键下载配置，如确需排障可在折叠的“技术诊断信息”中只读查看）。

### 4.4 全局文案去技术化词典（Admin 前端强制统一）

| 废弃的工程/协议文案 | 统一替换为业务文案 | 补充说明（放入问号 Tooltip 或帮助抽屉） |
|---|---|---|
| `受理根任务数（分母）` | `受管任务总数` | 按任务去重统计，包含完成、失败与取消的任务 |
| `已呈现确认数（分子）` | `成功交付任务数` | AI 生成完成并已呈现在员工客户端界面的任务数 |
| `问答交付呈现率` | `任务交付成功率` | 成功交付任务数 ÷ 受管任务总数 |
| `实际策略阻断数` | `策略拦截次数` | 因超出部门范围、入口限制或版本不达标而被拦截的次数 |
| `已观察流：0 · 缺口/冲突流：0` | 状态标签：`同步正常` / `有 N 台终端同步异常` | 仅在异常时可点进「终端设备」排查具体终端 |
| `账号审计模式 (account)` / `正文：锁定关闭 (off)` | `隐私合规模式 · 不留存对话正文` | 系统仅记录操作与安全元数据，不保存聊天正文与文件 |
| `应用助理 (workbench)` / `受管主聊天 (main_chat)` | `应用助理` / `AI 主对话` | — |
| `生效策略修订：未发布` | `未开启管控` / `已生效（第 N 版）` | 点击可查看版本变更历史 |

### 4.5 交互边界与可访问性要求

- **空状态与错误状态**：每个列表（终端设备、任务流水、周期报表）必须区分 4 种明确状态并给出下一步操作按钮：
  1. `未开启管控` → 引导跳转「开启管控」；
  2. `已开启但无终端接入` → 引导跳转「客户端接入与分发」下载配置或检查客户端登录；
  3. `已接入但当前筛选时间无任务` → 提供“切换为近 7 天”快捷按钮；
  4. `接口加载失败 / 无权限` → 明确错误提示与重试按钮（关键报错直接内联展示，不藏在 Tooltip 中）。
- **表单提交与防重**：点击「开启管控并立即生效」或「保存并生效」时禁用按钮并展示提交中状态；服务端通过 `expected_revision`（乐观锁）防止多管理员并发覆盖彼此配置，冲突时提示刷新最新策略后重试。
- **键盘与焦点**：3 步向导、告知文案预览弹窗、终端详情抽屉支持 `Esc` 关闭与标准键盘导航。

---

## 5. 三端改动边界与核心契约设计

为确保跨仓（`genesis-workpal`、`genesis-ai-platform`、`genesis-admin`）并行推进且接口清晰，明确三端职责边界如下：

### 5.1 Platform API 改动边界（`genesis-ai-platform`）

| 能力项 | 接口 / 数据变更 | 关键字段与约束 | 兼容策略 |
|---|---|---|---|
| **1. Bootstrap 保持轻量** | 可选扩展 `GET /api/v1/workpal/bootstrap` | 可选新增只读 `governance_supported: bool`（展示/诊断提示）；`deployment_id` 由 Platform 首次启动自动生成并持久化到系统配置表，在已认证的 `session-init` 与 Admin 配置导出中权威下发（不在未认证冷启动阶段引入竞态依赖） | 向后兼容，纯增量字段 |
| **2. 新增登录后治理初始化接口** | 新增 `GET /api/workpal-audit/v1/session-init`（Bearer Token；受管租户校验 `platform.workpal.audit.write` scope） | 返回：`managed: bool`、`deployment_id: UUID`（轨道 A 本机隔离键权威来源）、`tenant_id: UUID`、`policy_state: "disabled" \| "draft" \| "active"`、`in_scope: bool`、`observe_only: bool`、`profile_preset: "standard" \| "asset"`、`profile_revision: int`、`allowed_fields: string[]`、`asset_fields_enabled: bool`、`notice_required: bool`、`notice: object \| null`、`notice_revision: int`、`notice_ref: UUID \| null`；错误语义：`401` 未认证、`403 AUDIT_SCOPE_MISSING`（仅租户实际受管且缺 scope 时返回）、`503` 暂不可用；此外，Platform 模型代理与应用目录接口在租户已开启治理且请求未携带受管句柄时，返回 `X-WorkPal-Governance-Required: 1`（或在强策略下返回 `403 GOVERNANCE_ENROLLMENT_REQUIRED`）以唤醒存量在线客户端 | 新增接口；旧版客户端不调用时仍可走原 `POST /logins` 兼容路径 |
| **3. 新增前置告知确认接口** | 新增 `POST /api/workpal-audit/v1/notice-ack`（Bearer Token） | 请求：`{ protocol: 1, notice_ref: UUID, notice_revision: int }`；幂等落库 `(tenant_id, user_id, notice_revision)` 同意记录；返回 `{ acked: true, notice_revision, acked_at, report_deadline_at }`；`POST /logins` 校验首次上报延迟窗时以 `max(login_at, acked_at)` 为起点 | 同时保留 `POST /context` 里的 `notice_ref` 确认兼容旧客户端 |
| **4. 策略模型支持全员与动态子部门** | 扩展租户托管策略表及 Admin 策略读写接口 | 新增：`scope_mode: "all" \| "departments"`（默认 `"all"`）、`include_subdepartments: bool`（默认 `true`）、`profile_preset: "standard" \| "asset"`（默认 `"standard"`）、`observe_before_publish: bool`（默认 `false`）；保留 `department_ids: UUID[]`、`allowed_surfaces`、`min_builds`、`expected_revision`（乐观锁）；`POST /policy/apply` 在单事务内原子创建并发布新 `revision`（若存在旧未发布草稿，明确取代并标记为 `superseded`，避免草稿悬挂）；`POST /context` 新增 `state: "observe_only"` 用于显式开启预登记的草稿态 | 既有显式部门策略自动映射为 `scope_mode="departments", include_subdepartments=false`，零迁移风险 |
| **5. 部门实时归属与审计快照隔离** | `/context` 与 `session-init` 判定逻辑 | 运行时按 `scope_mode` + 租户组织树实时判定成员归属（支持租户级短缓存并在部门变更时失效）；任务/登录事件落库时记录当时的 `department_id` 与 `policy_revision`，不因后续调岗篡改历史审计 | 纯服务端内部优化 |
| **6. 一键生成客户端配置文件接口** | 新增 `GET /api/v1/admin/workpal/client-config?mode=standard\|locked`（需租户管理员权限） | 基于服务端与 `bootstrap` 同源的拓扑配置（含多子域 `endpoints` 与可选部署级 `network` 模板，避免覆盖客户自定义多域/CA 配置）生成可直接下载的 `genesis-env.json`；`mode=locked` 时自动嵌入当前 `deployment_id`、当前租户 `allowed_tenant_ids` 与当前生效/默认 `prelogin_notice`；同时支持前端仅复制 `governance` 片段以便增量合入已有 `genesis-env.json` | 新增 Admin 导出接口，严格按当前管理员租户隔离，不暴露任何私钥/密钥 |
| **7. 实时概览与合并终端视图接口** | 扩展 Admin 审计查询 API | ① 概览查询支持 `period=today \| last_7d \| current_week \| last_week \| last_month`：`today`/`last_7d` 返回实时运行态汇总（活跃终端数、受管任务总数、策略拦截数、同步异常终端数，不受小样本人数阈值遮蔽），而部门/群体分布聚合与周/月报表严格执行小样本阈值；② 终端列表接口聚合「登录快照 + 终端同步水位/异常状态」单次返回并分页，避免前端 N+1 拼装 | 保留原 `last_week` / `last_month` 参数兼容 |

### 5.2 WorkPal 客户端改动边界（`genesis-workpal`）

| 模块 | 文件范围 | 改动要点 |
|---|---|---|
| **环境契约层** | `jiuwenswarm/genesis_env/schema.py`、`loader.py`、`bridge.py`、`channels/desktop/electron/genesis_env.cjs` | ① `genesis-env.json` v2 Schema 增加可选 `governance` 块（`required`、`deployment_id`、`allowed_tenant_ids`、`prelogin_notice`）；② 当 `governance.required == true` 时强制 `config_locked = true` 并阻断 Layer 2/3 覆写 |
| **治理配置与双层判定层** | `jiuwenswarm/genesis_governance/config.py`、`routes.py`、`remote.py`、`agent_routes.py`、`gating.py`、`model_bridge.py`、`genesis_workbench/*`、`model_transport.py` | ① 拆分 `is_locked_managed_release()`（静态发行锁定）与 `is_governance_active()`（静态锁定或当前加密 session 的 `governance_session_mode in {"verifying", "managed"}`），全链路门禁、路由转发与模型句柄统一改为消费 `is_governance_active()`；② `agent_routes.py` 路由始终挂载、回环密钥按需带锁创建，且存在活跃受管会话时启动期自动 `resume_if_needed()`；③ `load_release_config()` 继承 `genesis_env` 端点，支持从 `genesis-env.json` 的 `governance` 块构建轨道 B 配置，并保留旧版 `workpal-governance.json` 只读兼容；④ 内置 `STANDARD_ALLOWED_FIELDS` 与 `ASSET_ALLOWED_FIELDS` 两套默认画像常量与默认窗口参数 |
| **登录与握手层** | `jiuwenswarm/genesis_auth/oidc.py`、`store.py`、`router.py`、`jiuwenswarm/genesis_models/proxy.py`、`jiuwenswarm/genesis_governance/client.py`、`service.py` | ① `GenesisSessionRecord` 新增持久化字段 `governance_session_mode: "none" \| "verifying" \| "managed" \| "ordinary"`；登录完成后置为 `"verifying"`（并生成 `governance_login_ref`）且始终触发 `notify_agent_session_changed()`；② `client.py` 新增 `get_session_init()` 与 `post_notice_ack()`；③ `service.py` 先调 `session-init`：若 `managed=false` 落盘 `"ordinary"` 静默结束；若 `notice_required=true` 落盘 `"managed"` 并锁定在 `notice_required` 阻断受管业务，待用户确认 `notice-ack` 后以 `max(login_at, acked_at)` 为窗口基准采样并发送 `POST /logins`；④ 支持 `POST /context` 返回 `state: "observe_only"`（仅维持设备登记不拦截任务）；⑤ 支持按服务端下发的 `allowed_fields` 动态构造 `LoginProfileConfig`（与本地 `SNAPSHOT_FIELD_NAMES` 白名单取交集）；⑥ Token 刷新/重启恢复或收到 Platform `X-WorkPal-Governance-Required: 1` / `403 GOVERNANCE_ENROLLMENT_REQUIRED` 时，自动唤醒存量 `"ordinary"` 会话重新探测 `session-init` |
| **开发态身份适配** | `jiuwenswarm/genesis_updates/identity.py`、`jiuwenswarm/genesis_governance/service.py` | 仅在 `not sys.frozen` 且 `deployment_mode == "standard"` 且非轨道 B 锁死包时，提供确定性的本地开发身份回退，避免本地开发联调被 `INSTALL_IDENTITY_UNAVAILABLE` 阻塞；打包态与私有化/强锁死模式保持 100% 严格签名校验 |
| **前端告知与状态** | `jiuwenswarm/channels/web/frontend/src/genesis/governance/GovernanceNoticeGate.tsx`、`governanceStatus.ts`、`src/genesis/auth/*`、`src/i18n/locales/{zh,en}.json` | ① `GovernanceNoticeGate` 始终订阅认证登录/切号/登出事件（零常驻定时器），登录后自动刷新 `/api/genesis/governance/status`，确保轨道 A 也能秒级弹告知；② 告知弹窗明确提供「同意并继续」与「暂不同意（退出组织账号）」动作，关闭弹窗不绕过后端拦截；③ `LOGIN_WINDOW_EXPIRED` 等终态提供清晰的“重新登录”操作引导；④ 同步中英文文案，对未受管用户零打扰 |

### 5.3 Admin 前端改动边界（`genesis-admin`）

| 页面 / 组件 | 改动要点 |
|---|---|
| **导航与页面结构** | 整合/联动「WorkPal 管理」与「WorkPal 审计」，将实时流水与端云接入状态前置；「合规周期报表」独立为子 Tab |
| **首次开通向导** | 当 `policy_revision == 0` 时渲染 3 步开通向导，默认选中全员 + 应用助理 & 主对话 + 不限制版本 + 预置告知模板，主按钮调用 `POST /policy/apply` 一键生效 |
| **管控策略表单** | ① 部门选择器支持「全公司 / 指定部门 + 自动包含下级部门」；② 客户端最低版本对接「WorkPal 版本管理」API，按 OS 分组展示版本号下拉；③ 增加「设备信息采集级别（标准 / 增强资产）」开关；④ 移除底层流控/队列参数展示，增加 `expected_revision` 并发冲突友好提示 |
| **终端设备列表** | 合并原「登录设备」与「终端同步」，一屏展示终端、版本、管控状态、最近上报时间与同步健康灯 |
| **客户端接入与分发页** | 提供「标准企业版（登录即自动接入）」说明与「政务强锁死版 — 一键下载 `genesis-env.json`」按钮，并附“检测终端上报”刷新按钮 |
| **全量业务化文案** | 按 §4.4 词典完成中英文文案重构，隐藏内部枚举与公式分母/分子措辞 |

---

## 6. 并发、安全、性能与可靠性保障

| 维度 | 关键场景 | 设计保障 |
|---|---|---|
| **并发正确性** | 多名管理员同时编辑并发布策略；员工登录瞬间切换账号或注销 | ① Admin 策略保存/发布携带 `expected_revision` 乐观锁（数据库 `WHERE revision = :expected` 原子更新），冲突返回 `409 REVISION_CONFLICT`；② WorkPal 端 `session-init`、`notice-ack`、`POST /logins` 全部绑定 `(login_ref, login_generation, auth_identity)`，切号后在途响应一律丢弃，绝不串号确认告知或错发设备快照 |
| **安全与隐私** | 轨道 A 误采个人/未授权用户设备；用户删本地配置逃逸审计；关闭告知弹窗绕过拦截；多子域/私有 CA 被导出覆盖 | ① 轨道 A 严格遵循“先 `session-init` → 未同意先弹告知并由后端锁定拦截 → 同意后再采样”，未纳管租户零采样、零本地 sqlite 建库；② 账号级防逃逸由服务端权威保障（删本地配置登录受管租户仍强制拉入受管态），已确认受管的会话重启断网不降级；③ 轨道 B 配合只读安装目录与已签名发行标识强制 `config_locked=true` 且校验 `deployment_id` + `allowed_tenant_ids`；④ `GET /admin/workpal/client-config` 严格校验管理员权限并仅导出当前租户配置，支持增量合入片段避免破坏私有 CA/多域设置 |
| **性能与容量** | 部门动态继承查询开销；大量终端同时登录；`is_governance_active()` 高频调用开销 | ① Platform 部门归属判定使用租户级短 TTL 缓存（如 60s）并在组织架构变更事件时主动失效，避免每次 `/context` 递归查库；② `session-init` 为轻量只读查询，单次登录仅调用 1 次；③ 端侧 `is_governance_active()` 基于进程内缓存 + session 文件 mtime/generation 快速判定，避免热路径反复读盘解密；④ 终端合并列表采用服务端分页与索引查询，避免前端 N+1 请求 |
| **可靠性与失败恢复** | 启动断网拉不到 `bootstrap`；`session-init` 超时或 5xx；`notice-ack` 超时结果未知；在告知窗停留超 5 分钟 | ① `bootstrap` 异步拉取 + 本地原子缓存，断网不阻塞启动；② 轨道 A 下新登录 `"verifying"` 遇临时故障时退避重试且不放行受管业务，已确认 `"managed"` 的 session 重启断网不降级；轨道 B 持续 fail-closed；③ `notice-ack` 按 `(tenant_id, user_id, notice_revision)` 幂等，超时重试无副作用；④ `POST /logins` 延迟窗口以 `max(login_at, acked_at)` 计算，超会话有效期时引导重登 |

---

## 7. 分阶段实施路线图与验收标准

### 7.1 实施阶段与依赖顺序

| 阶段 | 交付内容 | 涉及仓库 | 依赖关系 |
|---|---|---|---|
| **Phase 1（P0：消灭手工配置与冷启动盲区）** | ① Platform 实现持久化 `deployment_id`、`session-init`、`notice-ack`、存量在线唤醒头（`X-WorkPal-Governance-Required`）、`GET /admin/workpal/client-config` 与一键 `POST /policy/apply`；② WorkPal 接入轨道 A（账号驱动 + 双层判定原语 + 回环密钥按需创建）与 `genesis-env.json` 合并解析、内置 2 档画像、本地开发身份回退；③ Admin 上线「一键下载客户端配置」、审计默认切至实时「任务与安全日志」、策略页支持「保存并生效」 | Platform → WorkPal & Admin 并行 | Platform 接口契约先行冻结 |
| **Phase 2（P1：Admin 体验全面升级）** | ① Platform 支持 `scope_mode=all` + `include_subdepartments` 动态继承、终端合并视图与今日/近 7 天实时概览；② Admin 上线 3 步开通向导、版本管理下拉联动、终端设备合并页、全量业务化文案改造 | Platform → Admin | 依赖 Phase 1 完成 |
| **Phase 3（P2：可选增强）** | 联动「WorkPal 版本管理」提供按租户注入配置的专属安装包在线分发（仅当客户存在大规模无 MDM 自助下载强锁死包诉求时立项，评估构建与签名成本后再启动） | Platform + Admin + 打包链 | 可选，不阻塞 P0/P1 上线 |

### 7.2 可观察的端到端验收标准

1. **零手工配置验收（轨道 A，单人即可验证）**：新部署私有化环境仅配置 `genesis-env.json` 的 1 行 `base_url`（无 `workpal-governance.json`、未配任何 UUID）；管理员在 Admin 3 步向导点击「开启管控并立即生效」；仅 1 名测试员工登录 WorkPal → 自动弹出告知框 → 点「同意并继续」（含故意等待 6 分钟后点击的场景，验证不触发 `LOGIN_WINDOW_EXPIRED`）→ **10 秒内**在 Admin「终端设备」和「实时概览」看到活跃终端（不被小样本阈值遮蔽），在 WorkPal 发一条对话后 **10 秒内**在 Admin「任务与安全日志」看到完整记录。
2. **隐私前置与拒绝闭环验证**：员工登录受管租户后，① 直接按 `Esc` 收起告知弹窗并尝试发消息 → 后端拦截并重新唤起告知窗，0 次 `POST /logins`；② 点击「暂不同意并退出组织账号」→ 退登完成，抓包与后端日志确认 **0 次** `POST /logins` 请求、本地不生成 outbox 文件、不执行硬件采集。
3. **双层防绕过验收（轨道 A 防删配 + 轨道 B 强锁死）**：① 轨道 A：删除本地一切治理字段后登录受管租户账号，仍自动进入受管态且重启断网不降级为 `ordinary`；② 轨道 B：从 Admin 下载 `mode=locked` 的 `genesis-env.json` 放入受管只读安装目录，尝试用环境变量覆盖 `GENESIS_BASE_URL` 或登录非授权租户账号 → 客户端强制拒绝并进入 `restricted` / 拦截提示，不降级为普通模式。
4. **并发与版本校验验收**：两名管理员同时打开策略页提交修改 → 后提交者收到 `409 REVISION_CONFLICT` 提示而非静默覆盖；在 Admin 下拉选择高于当前客户端的版本号并生效 → 客户端下一次策略协商被拦截并给出清晰的升级提示。
5. **非受管普通用户零打扰与存量热切换验收**：① 未开启治理的租户员工登录 WorkPal → `session-init` 返回 `managed: false` 并落盘 `"ordinary"` → 前端无任何弹窗、无定时轮询、零硬件采样、无本地 outbox 文件；② 此时管理员在 Admin 一键开启治理并生效 → 员工无需退出重登，下次发起对话或刷新会话时收到唤醒信号自动弹出告知，同意后立即进入受管并产生日志。
