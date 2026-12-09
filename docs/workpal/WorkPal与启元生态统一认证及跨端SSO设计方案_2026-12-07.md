# WorkPal 与启元生态统一认证及跨端 SSO 设计方案

> **文档日期**：2026-12-07  
> **适用仓库**：`genesis-workpal`（本仓落地实现）与 `genesis-ai`（`genesis-auth`、`genesis-ai-platform`、`genesis-studio-web`、`genesis-assistant` 跨仓契约对齐）  
> **实施范围**：覆盖 P0 + P1 全部核心改造及本机凭据加密存储（1~5 项）；明确**不实施** RFC 8707 多受众分票改造（继续沿用封闭受众集 + 最小 Scope 校验）

---

## 一、背景与现网根因剖析

在 WorkPal 已保持长期登录态的情况下，点击访问启元 Studio（或 Assistant）仍被重定向到 `genesis-auth/login`，同时工作台顶部出现 `启元平台应用目录暂不可用（HTTP 401）` 而账号弹层仍亮绿灯 `启元平台连接正常`。经全链路核对源码，存在以下 4 个叠加根因：

1. **桌面登录违背 RFC 8252，导致 Cookie 裂成 3 座孤岛**
   - 前端 `useGenesisAuthStore.ts` 通过 `window.open(authorize_url)` 发起登录，而 Electron 主窗口 `mainWindow` 未配置 `setWindowOpenHandler` 转交 `shell.openExternal`，导致登录弹窗实际运行在 **Electron `defaultSession`**。
   - 结果形成 3 个互不相通的 Cookie 容器，却共享同一份本机磁盘会话 `<root>/auth/genesis_session.json`：
     - **孤岛 A**：Electron 主窗 `defaultSession`（桌面端登录时 IdP Cookie 落在此处）；
     - **孤岛 B**：Electron 工作台内置标签分区 `persist:genesis-workbench`（打开 Studio/Assistant 时吃不到孤岛 A 的 Cookie）；
     - **孤岛 C**：系统默认浏览器 Chrome/Edge（访问网页端或点外链跳转时，从未种过 IdP Cookie）。
2. **原生离线会话与网页 SSO 会话生命周期天然分离**
   - WorkPal 本机持有 `offline_access` Refresh Token（长周期，后台静默轮换）；
   - 认证中心 `genesis-auth` 的网页 IdP Session Cookie 生命周期更短（且后端静默刷新 Token 不会续期浏览器 Cookie）。
3. **跨端跳转入口未统一走一次性 SSO Handoff**
   - 账号弹层的「启元 Studio / 启元 Assistant」为纯外链 `window.open(url)`；
   - 工作台原 L1 方案通过 Platform 特权代理 `/api/v1/auth/sso/exchange-code`，且在 Electron 端使用临时假标签 `__genesis_sso_bootstrap__` 打开即关闭，既闪窗又无法复用到外部浏览器和账号弹层。
4. **平台受权请求与状态展示不一致**
   - `genesis-workpal-native` 令牌受众封闭为 `[genesis-model-gateway, genesis-worker-skills]`（刻意不含 `genesis-platform-api`），而工作台目录调用 `/api/v1/workbench/apps`；
   - `genesis_workbench/platform_client.py` 遇 `401` 未触发 `refresh_session(force=True)` 重试；
   - `/api/genesis/auth/status` 返回历史缓存的 `platform_connected`，且 `_probe_platform_after_login` 仅以无鉴权 `/api/v1/health` 判定绿灯，导致 `401` 与「连接正常」并存。

---

## 二、启元全产品矩阵：各端认证与 SSO 处理全景

为保证安全边界清晰、用户体验无感，启元家族各产品遵循 **「IdP 统一发证 + 原生端令牌与网页端 Cookie 分域治理 + 一次性 Handoff 票据桥接」** 架构：

| 产品 / 组件 | 身份载体与会话存储 | 登录 / 免登处理方式 | 登出与撤权行为 |
|---|---|---|---|
| **Genesis Auth（IdP，Spring Boot）** | 权威认证中心；签发 OIDC JWT + 维护浏览器 IdP Session Cookie + Redis 短期一次性 Handoff Ticket | 1. 对所有 Web/原生端提供标准 OIDC Auth Code + PKCE；<br>2. 新增 `POST /oauth2/web-sso-handoff`（验 Bearer Token + 白名单目标 + `max_handoff_age` 签发 30s 单次票据）；<br>3. 新增 `GET /sso/handoff?ticket=...`（Redis `GETDEL` 原子消费、种下 IdP Session Cookie 后 302 直达目标应用）。 | 撤销 Refresh Token、注销 IdP Session Cookie、实时支持 `/oauth2/introspect` 撤权判定；停用用户/租户或改密立即拒绝 Handoff 签发。 |
| **WorkPal 桌面端（Electron + 本地后端）** | 本机 `<root>/auth/genesis_session.json`（**敏感 Token 经 OS 级加密保护**）；内置工作台视图使用独立持久化分区 `persist:genesis-workbench` | 1. **登录**：严格遵循 RFC 8252，通过 `shell.openExternal` 唤起**系统默认浏览器**完成 OIDC + PKCE 登录，回调本地 loopback；<br>2. **API 调用**：统一走受权请求层，携带 Bearer Token，遇 `401` 自动单次强制刷新重试；<br>3. **跳转 Studio / Assistant / OIDC 企业应用**：统一先向本地后端请求 `POST /api/genesis/auth/sso/launch`，拿到一次性 `launch_url` 后直接在目标容器（系统浏览器或内置标签）打开，一次 302 免登直达；接口未就绪时静默降级打开原 URL。 | 1. **本地退出**：先删本机加密会话、推进登录代次、撤销远端 Refresh Token、清空 `persist:genesis-workbench` 全部 Cookie/存储并关闭企业标签；<br>2. **统一退出**：完成上述本地清理后，经**系统浏览器**打开 `end_session_endpoint`（附 `id_token_hint`）同步注销浏览器 IdP 会话。 |
| **WorkPal 浏览器模式（开发 / Web 访问）** | 复用本地后端同一份受保护 `genesis_session.json`；不向前端暴露原始 Token | 1. 登录在本浏览器新标签完成，自然种下同浏览器 IdP Cookie；<br>2. 点击账号弹层或工作台 OIDC 应用时，同样先调用 `POST /api/genesis/auth/sso/launch` 换取 `launch_url` 并在新标签打开，即使浏览器 IdP Cookie 已过期也能无感续接；<br>3. 所有写操作与 `sso/launch` 强制同源校验防 CSRF。 | 同上；统一退出时在当前浏览器打开 `end_session_endpoint` 清理浏览器 IdP Cookie。 |
| **Genesis Studio（编排与治理 Web）** | 遵循既有 Web OIDC / BFF Session Cookie 模式（不信任 URL 中的任意 Token） | **零特殊侵入改造**：作为标准 OIDC 客户端，当 WorkPal 通过 `launch_url` 经 Auth 种下 IdP Session Cookie 并 302 到 Studio 时，Studio 发现本地 BFF 无会话 → 跳转 Auth 授权端点 → 命中刚种下的 IdP Cookie → 静默 302 完成登录进入工作台。 | 退出时清自身 BFF Cookie，并按需联动 Auth `end_session_endpoint`。高危治理操作可按需在 Studio/Auth 侧结合 `max_age` 触发二次认证。 |
| **Genesis Assistant（云端 AI 助手 Web）** | 遵循既有 Web OIDC / BFF Session Cookie 模式 | 同 Studio：**零特殊侵入改造**，只需在 Auth 白名单登记 `genesis-assistant` 入口地址，由 Auth `/sso/handoff` 种下 IdP Cookie 后 302 跳转即可完成静默免登；若用户之前已在系统浏览器登录过且 IdP Cookie 仍有效，即使降级直开也能直接复用。 | 同 Studio。与 WorkPal 保持会话资产独立，登出互不残留越权会话。 |
| **未来 Portal / 接入 OIDC 的企业系统（OA、GitLab 等）** | 各自维护标准 OIDC / BFF 会话 | 只要在 Auth 登记为合法 OIDC 客户端并纳入 Handoff 白名单，即可与 Studio / Assistant **共用同一套 Handoff 协议**自动免登；未接 OIDC 的存量第三方系统在桌面内置标签自动兜底走 **L3 `persist:genesis-workbench` 持久化分区记忆**。 | WorkPal 登出或切组织时，统一清空 `persist:genesis-workbench` 存储，杜绝串号。 |
| **Genesis Platform（业务与能力供给层）** | 校验 WorkPal 桌面 Bearer Token（封闭受众白名单 + 最小 Scope + 实时 `/oauth2/introspect`）及 Web 端 BFF Cookie | 1. `/api/model-gateway/v1/*` 与 `/api/worker-skills/v1/*` 维持现有受众与 Scope 校验；<br>2. 消费端工作台目录 `/api/v1/workbench/apps` 需明确放行 `genesis-workpal-native` 的受众/Scope（**绝不下发 `genesis-platform-api` 高权受众给桌面端**）；<br>3. 不再承担特权代理向 Auth 换取 IdP Cookie 的中转职责（由 Auth 原生端点收口；旧 `/api/v1/auth/sso/exchange-code` 仅作为向后兼容回退）。 | 每次受权请求校验用户/租户活跃态与撤权状态，停用后立即返 `401/403`。 |

---

## 三、五大核心策略详细设计

### 策略 1：RFC 8252 系统浏览器登录与隔离域收敛
- **Electron 主窗口规则**（`jiuwenswarm/channels/desktop/electron/main.cjs`）：
  - 在 `mainWindow` 上注册 `mainWindow.webContents.setWindowOpenHandler`，凡前端意外调用 `window.open` 打开 `http://` 或 `https://` 外部地址（不含内嵌凭据），统一通过 `shell.openExternal` 交由系统默认浏览器打开并返回 `{ action: 'deny' }`，彻底禁止再弹出 Electron `defaultSession` 窗口。
- **前端外链与认证弹窗统一封装**（`useGenesisAuthStore.ts`、`GenesisAccountDock.tsx`）：
  - 在 Electron 环境下优先调用 `window.jiuwenDesktop.openAppLink(url)`（底层 `shell.openExternal`），在普通浏览器模式下使用 `window.open(url, '_blank', ...)`。
  - 登录轮询与 `postMessage` 双通道继续保留：系统浏览器完成 OIDC 回调后，后端 `/api/genesis/auth/callback` 写盘完成，前端轮询（1.5s）立即感知并刷新状态；浏览器模式额外享受 `window.opener.postMessage` 即时通知。
- **隔离域收敛为 2 个清晰边界**：
  - **系统浏览器域**：登录、统一退出、外部浏览器打开的 Studio / Assistant / Portal；
  - **Electron `persist:genesis-workbench` 域**：工作台内置多标签 Web 应用，登录退出与租户切换时强制 `clearStorageData()`。

### 策略 2：Auth 原生一次性 `web-sso-handoff` 跨端单点登录

#### 2.1 时序流程

```mermaid
sequenceDiagram
    participant UI as WorkPal前端(账号菜单/工作台)
    participant Local as WorkPal本地后端
    participant Auth as Genesis Auth(IdP)
    participant Target as 系统浏览器或内置WebContentsView
    participant App as Studio或Assistant

    UI->>Local: POST /api/genesis/auth/sso/launch {target_app, fallback_url}
    Local->>Auth: POST /oauth2/web-sso-handoff (Bearer access_token)
    alt Auth返回401
        Local->>Auth: refresh_session(force=True) 轮换Token并单次重试
    end
    Auth->>Auth: 验Token/用户/租户/白名单/max_handoff_age
    Auth-->>Local: 200 {launch_url, expires_in: 30}
    Local-->>UI: {supported: true, mode: "handoff_redirect", launch_url}
    UI->>Target: 直接打开 launch_url
    Target->>Auth: GET /sso/handoff?ticket=one_time_ticket
    Auth->>Auth: Redis GETDEL 原子消费并种下 IdP Session Cookie
    Auth-->>Target: 302 Location: Studio或Assistant入口
    Target->>App: 标准 OIDC 静默 302 登录成功
```

#### 2.2 Auth 侧接口契约（供 `genesis-ai` 仓库 `genesis-auth` 落地）

1. **签发一次性 Handoff 票据：`POST <auth_issuer>/oauth2/web-sso-handoff`**
   - **鉴权**：`Authorization: Bearer <workpal_access_token>`（校验签名、`exp`、`iss`、`azp == genesis-workpal-native`、会话未撤销；若启用细粒度 scope，可按需校验 `sso.web.handoff`）。
   - **请求体（JSON）**：
     ```json
     {
       "target_app": "genesis-studio",
       "org_id": "23ea94c8-5490-4972-8503-fb25a11d1ea7",
       "surface": "external_browser"
     }
     ```
     - `target_app`：必填，必须是 Auth 注册白名单内的应用/客户端标识（如 `genesis-studio`、`genesis-assistant`、`genesis-portal` 或管理员在目录登记的 OIDC 客户端 ID）。**严禁直接信任客户端传入的任意 URL 作为 302 目标，杜绝 Open Redirect。**
     - `surface`：可选，用于审计标注（`external_browser` / `workpal_embedded`）。
   - **成功响应（HTTP `200`）**：
     ```json
     {
       "launch_url": "https://auth.company.corp/genesis-auth/sso/handoff?ticket=<256bit_urlsafe_random>",
       "expires_in": 30,
       "mode": "handoff_redirect"
     }
     ```
   - **重认证闸门响应（HTTP `403`）**：
     ```json
     {
       "error": "reauth_required",
       "error_description": "Interactive login exceeded max_handoff_age",
       "max_handoff_age_seconds": 604800
     }
     ```
   - **未启用或不支持目标**：返回 `404` / `400 (unsupported_target)`，WorkPal 静默降级为打开 `fallback_url`。

2. **消费票据并建立网页 SSO 会话：`GET <auth_issuer>/sso/handoff?ticket=<ticket>`**
   - Redis 使用原子 **`GETDEL sso:handoff:<ticket>`**（或 Lua 脚本原子读删），确保严格单次消费、杜绝并发重放；
   - 复核票据绑定用户与租户当前仍为活跃态；
   - 调用 Spring Security 现有机制在 `genesis-auth` 域下建立 IdP Session，写入 `HttpOnly; Secure; SameSite=Lax` Cookie；
   - 响应头强制附加：
     - `Cache-Control: no-store, no-cache, must-revalidate`
     - `Pragma: no-cache`
     - `Referrer-Policy: no-referrer`
   - 返回 **`302 Found`** 跳转至 `target_app` 对应的权威注册入口 URL（例如 Studio 首页或 OIDC 启动路径）。
   - 若票据不存在、已过期或已使用：安全重定向至登录页或返回提示页，不暴露内部详情。

#### 2.3 WorkPal 侧统一启动接口与平滑降级策略
- 新增本地接口 **`POST /api/genesis/auth/sso/launch`**（强制同源校验，支持 `target_app`、`fallback_url`、`surface`）：
  1. 校验 `fallback_url` 为合法 `http://` / `https://` 且无内嵌凭据；
  2. 优先调用 Auth 原生 `POST <auth_issuer>/oauth2/web-sso-handoff`（自动走统一受权请求层，遇 `401` 刷新一次重试）；
  3. 若 Auth 返回 `404/405/501`（尚未发版），且当前调用面向 Electron 内置分区（`surface == "workpal_embedded"`），可自动向后兼容回退尝试既有 Platform `POST <platform>/api/v1/auth/sso/exchange-code`（返回 `mode: "bootstrap_only"`）；
  4. 若 Auth 返回 `403 reauth_required`，返回 `{supported: false, reason: "reauth_required", reauth_required: true, launch_url: fallback_url}`，前端弹出轻量提示并打开目标页（自然进入登录页完成重认证）；
  5. 若接口未启用、超时或网络异常，始终返回 `{supported: false, reason: "...", launch_url: fallback_url}`，前端无感降级打开原 URL，**绝不卡死跳转**。
- **消灭假标签闪屏**：Electron 工作台打开 OIDC 应用拿到 `mode === "handoff_redirect"` 时，直接让目标应用自身的 `WebContentsView` 打开 `launch_url`，一次 302 直达目标应用，不再创建临时 `__genesis_sso_bootstrap__` 假标签。

### 策略 3：统一受权请求层、`401` 自动刷新与平台状态纠偏
1. **统一受权请求辅助**（`GenesisAuthService.request_with_auth_retry`）：
   - 由 `genesis_auth` 统一提供给 `genesis_workbench`、`genesis_models`、`genesis_skills` 等所有消费端复用：
     - 自动通过 `get_valid_session()` 获取有效会话与 Bearer Token；
     - 响应为 `401` 时，携带 `expected_identity=session.auth_identity` 与 `stale_access_token` 执行**单次** `refresh_session(force=True, probe_platform=False)`，换得新 Token 后重发原请求；
     - 若刷新确认 `SESSION_EXPIRED`（`invalid_grant` / 无刷新令牌），立即清本地会话并通知上层刷新前端登录状态；
     - 若刷新成功但目标接口**依然返回 `401`**，调用 `report_platform_auth_issue(...)` 记录当前会话的平台鉴权异常（不再显示假绿点），并返回清晰可操作诊断提示（区分会话过期与受众/权限未对齐）。
2. **账号弹层状态真实反映鉴权健康度**：
   - 修正 `oidc.py` 的 `_probe_platform_after_login`：`/api/v1/health` 仅证明网络可达；若受权探测（如 `/api/model-gateway/v1/models`）返回 `401`，将 `platform_connected` 标记为 `False`（状态降级为 `degraded` 琥珀色，提示「平台已连通，但当前登录令牌鉴权未通过（HTTP 401），请重新登录」），不再亮绿灯误导用户。
   - 在 `GenesisAccountDock.tsx` 账号弹层中，当 `statusTone` 为 `degraded` 或 `error` 时，直接提供一键 **「重新登录」** 操作，缩短恢复路径。
   - 当 `genesis_workbench` 或 `genesis_models` 在请求中发现 `SESSION_EXPIRED` 时，同步触发 `useGenesisAuthStore.getState().refreshStatus(true)`，使侧栏登录态即时收敛。
3. **Platform 侧 `/api/v1/workbench/apps` 受众对齐（供 `genesis-ai-platform` 核对）**：
   - 在不放开 `genesis-platform-api` 高权受众的前提下，由 `genesis-ai-platform` 将 `GET /api/v1/workbench/apps` 的 Bearer 鉴权接入 `_validate_worker_access_token`（允许 `genesis-workpal-native` 的封闭受众集及/或新增 `platform.workbench.read` scope），彻底消除 WorkPal 令牌调工作台目录时的结构性 `HTTP 401`。

### 策略 4：`max_handoff_age` 安全闸门与重认证策略
- **Auth 侧配置项**（建议配置在 `genesis-auth` `application.yml`）：
  - `genesis.auth.web-sso-handoff.enabled: true`
  - `genesis.auth.web-sso-handoff.ticket-ttl-seconds: 30`
  - `genesis.auth.web-sso-handoff.max-handoff-age-seconds: 604800`（默认 7 天，政企强合规场景可调低至 24 小时，设为 `0` 表示与 Refresh Token 同寿）
  - `genesis.auth.web-sso-handoff.allowed-targets`: 白名单映射 `{ "genesis-studio": "...", "genesis-assistant": "...", "genesis-portal": "..." }`
- **判定逻辑**：
  - Auth 在签发 Token/会话时记录原始交互式登录时间 `auth_time`（由初始 Authorization Code 登录写入，Refresh Token 轮换时继承不重置）；
  - 每次 `POST /oauth2/web-sso-handoff` 时检查 `now - auth_time <= max_handoff_age_seconds`，且用户未被停用/改密/强制踢出；超期则拒绝签发票据并返回 `403 {"error": "reauth_required"}`。
- **WorkPal 侧配合**：
  - 登录成功解析 `id_token` 时记录 `auth_time` 到会话元数据（供诊断展示与前端预判）；
  - 收到 `reauth_required` 时向用户提示「为保障账号安全，网页端需要重新验证身份」并顺畅跳转至目标页完成登录，不影响本机已登录会话的正常使用（若用户希望同步刷新桌面认证时间，可点击「重新登录」）。

### 策略 5：本机凭据加密存储（DPAPI / Keychain + 透明无损迁移）
为避免本机 `<root>/auth/genesis_session.json` 明文落地 `access_token` / `refresh_token` / `id_token`，采用 **OS 原生凭据保护 + 零外部强依赖 + 历史明文自动迁移** 策略（实现于 `jiuwenswarm/genesis_auth/protector.py` 与 `store.py`）：

| 操作系统 | 保护机制 | 说明与容错策略 |
|---|---|---|
| **Windows** | 原生 **DPAPI**（`ctypes` 调用 `crypt32.dll` `CryptProtectData` / `CryptUnprotectData`，带 `CRYPTPROTECT_UI_FORBIDDEN` 与应用专属 entropy） | 绑定当前 Windows 用户账户，零第三方依赖；同用户下 Electron 宿主、AgentServer、Vite 桥接进程均透明互通；无需额外弹窗。 |
| **macOS** | **macOS Keychain + AES-256-GCM**（通过 `/usr/bin/security` 在登录钥匙串存放一把 256-bit 随机主密钥，使用 `cryptography` `AESGCM` 加密敏感 Token 载荷） | 避免将大体积多字段 JWT 直接塞进 Keychain 条目，支持任意刷新轮换且仅需一次主密钥读写；无头/CI 环境钥匙串不可用时自动优雅降级为受限权限文件（`0600`）并记录告警。 |
| **Linux / 其他** | 优先检测可用系统密钥环或受限文件权限 `0o600` | 保证在无桌面密钥环的服务器/容器环境中稳定运行不丢会话。 |

- **落盘结构（版本 `version: 2`）**：
  - 非敏感元数据（`issuer`、`client_id`、`expires_at`、`user`、`platform_connected` 等）保持 JSON 可读，便于诊断；
  - 敏感凭据（`access_token`、`refresh_token`、`id_token`）打包序列化后加密写入 `protected_credentials: { "scheme": "win_dpapi_v1" | "macos_keychain_aesgcm_v1" | "plaintext_fallback_v1", "ciphertext": "<base64>" }`，磁盘顶层不再存放明文 Token 字段。
- **向后兼容与故障隔离**：
  - 读取历史 `version: 1` 明文 `genesis_session.json` 时自动正常解析，并在首次读取或下次写入时透明升级为加密格式；
  - 若密文被篡改或跨系统用户复制导致解密失败，`store.load()` 安全返回 `None`（视为未登录并记录告警，绝不抛出未捕获异常导致应用崩溃）。

---

## 四、明确不做项（范围边界）

- **不做 RFC 8707 按资源拆多张单受众 Token**：保持当前单 Access Token 携带封闭受众白名单 + 最小 Scope 的方案，避免引入 Spring Authorization Server 签发管道大改与客户端多令牌缓存复杂性。

---

## 五、分仓落地清单

### 1. 本仓（`genesis-workpal`）立即落地
- `jiuwenswarm/genesis_auth/protector.py`：跨平台本机凭据加解密模块（Windows DPAPI / macOS Keychain+AES-GCM / 安全降级）。
- `jiuwenswarm/genesis_auth/store.py`：接入凭据加密落盘（`version: 2`）、明文平滑迁移、`auth_time` 与 `platform_auth_degraded` 状态字段。
- `jiuwenswarm/genesis_auth/oidc.py`：
  - 新增统一 `request_with_auth_retry(...)` 受权 HTTP 请求辅助与 `report_platform_auth_issue(...)`；
  - 修正 `_probe_platform_after_login` 与 `get_status`，避免 `401` 下报假绿；
  - 新增 `request_sso_launch(...)`（支持 Auth 原生 `/oauth2/web-sso-handoff`、401 重试、`reauth_required` 识别、向后兼容 Platform 旧端点及静默降级）。
- `jiuwenswarm/genesis_auth/router.py`：新增 `POST /api/genesis/auth/sso/launch`（同源保护）。
- `jiuwenswarm/genesis_workbench/platform_client.py`：接入 `request_with_auth_retry` 解决 `401` 不刷新问题；`request_sso_bootstrap` 收口复用 `genesis_auth.request_sso_launch`。
- `jiuwenswarm/channels/desktop/electron/main.cjs`：`mainWindow` 补齐 `setWindowOpenHandler`，强制外部 `http(s)` 链接走 `shell.openExternal`。
- `jiuwenswarm/channels/web/frontend/src/genesis/auth/` & `workbench/`：
  - `useGenesisAuthStore.ts`：Electron 下登录/统一登出改走系统浏览器 `openAppLink`，新增 `openEcosystemApp` / `requestGenesisSsoLaunch`；
  - `GenesisAccountDock.tsx`：「启元 Assistant / 启元 Studio」改走统一 SSO 启动入口，状态异常时提供「重新登录」快捷入口；
  - `useWorkbenchStore.ts`：`openApp` 接入统一 SSO `handoff_redirect` 直达打开，消除 `__genesis_sso_bootstrap__` 假标签闪屏；目录刷新遇 `SESSION_EXPIRED` 同步刷新认证态；
  - 中英文 i18n 文案同步补齐。

### 2. 跨仓（`genesis-ai`）配合项
- **`genesis-auth`**：按 §3.2 与 §3.4 新增 `POST /oauth2/web-sso-handoff`、`GET /sso/handoff?ticket=...` 与 `max_handoff_age` 配置。
- **`genesis-ai-platform`**：按 §3.3 确认 `GET /api/v1/workbench/apps` 放行 `genesis-workpal-native` 封闭受众/Scope（并保留 `X-Genesis-Org-Id` 兼容约定）。
