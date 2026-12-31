# WorkPal 桌面端发布打包指南（Windows x64 & 龙芯麒麟 V10）

本文档说明如何为 **启元AI WorkPal** 构建带有完整签名安装身份、原生版本号与后端环境配置的正式/联调发布包，用于上传至 **启元AI Admin（WorkPal 版本管理）** 并在门户下载与客户端「关于与更新」中正常识别和升级。

---

## 1. 两类打包入口的区别

| 入口脚本 | 适用平台 | 是否带签名身份 (`workpal-update/`) | 用途 |
|---|---|---|---|
| `build-win-release.bat` | Windows x64 | **是**（含 Ed25519 签名 + 四段 PE 版本） | **正式发布 & 上传 Platform/Admin 联调更新** |
| `build-kylin-release.sh` | 龙芯 3A6000 / 银河麒麟 V10 SP1 (`loongarch64-abi1`) | **是**（含 Ed25519 签名 + `.deb` `Version`） | **正式发布 & 上传 Platform/Admin 联调更新** |
| `build-win.bat` | Windows x64 | 否 | 仅限本机开发冒烟，客户端「关于与更新」会报 `INSTALL_DESCRIPTION_MISSING` |
| `packaging/linux/build.sh` | Linux 多架构 | 否 | 仅限本机开发冒烟 |

---

## 2. 多环境配置管理（类 Spring Profile，版本号 & 后端地址分离）

本仓采用类似 Java Spring Profile 的**编译期多环境 Profile** 机制：不同环境（如 `local` / `test` / `prod`）各自独立维护一份发布配置、后端地址配置与 Ed25519 签名私钥，互不串扰、不互覆盖产物目录。

所有本地环境配置与私钥目录均已加入 `.gitignore`（`packaging/profiles/`、`packaging/*.local.json`、`packaging/keys/`），不会误提交到仓库：

```text
packaging/
├── release-config.example.json          # 模板（入 Git）
├── genesis-env.local.example.json       # 模板（入 Git）
├── profiles/                            # 【已被 .gitignore 忽略】
│   ├── local/                           # 本地开发环境（默认）
│   │   ├── release-config.json
│   │   └── genesis-env.json
│   ├── test/                            # 测试环境（独立密钥 & 独立 build_no）
│   │   ├── release-config.json
│   │   └── genesis-env.json
│   └── prod/                            # 生产环境（按需创建）
│       ├── release-config.json
│       └── genesis-env.json
└── keys/                                # 【已被 .gitignore 忽略】
    ├── workpal-release-ed25519.pem      # local 私钥（或 keys/local/）
    └── test/workpal-release-ed25519.pem # test 独立私钥
```

配置解析优先级（与 Spring Boot 一致）：
1. 显式传入 `--config <路径>`（与 `--profile` 互斥）；
2. 显式传入 `--profile <名称>`，或设置环境变量 `WORKPAL_RELEASE_PROFILE=<名称>`；
3. 均未指定时，自动优先读取 `packaging/profiles/local/release-config.json`（兼容旧路径 `packaging/release-config.local.json`）。

查看当前所有已配置的环境 Profile：
```powershell
build-win-release.bat --list-profiles
# 或在龙芯麒麟上：
bash build-kylin-release.sh --list-profiles
```

### 2.1 发布与版本号配置：`packaging/profiles/<env>/release-config.json`

从模板 [packaging/release-config.example.json](packaging/release-config.example.json) 复制生成：

```json
{
  "edition": "personal",
  "display_version": "0.2.10",
  "build_no": 1,
  "app_id": "workpal-personal-example",
  "release_signing_key": "packaging/keys/test/workpal-release-ed25519.pem",
  "release_key_id": "workpal-manifest-v1",
  "release_signer": "WorkPal Release Manifest",
  "trust_domain": "workpal-production",
  "genesis_env_config_path": "genesis-env.json",
  "signed_https_pins": {
    "api_base_url": "",
    "portal_url": "",
    "tuf_metadata_base_url": "",
    "apt_source_uri": ""
  },
  "windows": {
    "auto_update_enabled": true,
    "reuse_backend": false,
    "require_code_signing": false
  },
  "kylin": {
    "target": "loongarch64-abi1",
    "skip_pyinstaller": false
  }
}
```

核心字段说明：

- **`display_version`**：展示版本号（如 `0.2.10`、`0.3.0`）。无需手工改 `pyproject.toml`，Windows 会自动生成 `WorkPal-<display_version>-windows.exe` 并同步 Inno Setup 与 `install-description.json`。
- **`build_no`**：构建号（范围 **`1..65535`**，受 Windows PE 版本资源 16 位限制）。各环境独立计数（如 `local` 可在 `#2`，`test` 从 `#1` 起步）。
  - **与 Admin 中的「构建号」是同一个字段，且必须严格一致**：
    - Windows 原生版本自动派生为 `<display_version>.<build_no>`（如 `0.2.10.1`）；
    - 龙芯麒麟 `.deb` 原生版本自动派生为 `<display_version>-<build_no>`（如 `0.2.10-1`）；
    - 客户端升级比对完全按整数 `build_no` 单调比较。
  - **多平台同批次发版规范**：发布新版本批次（如 `v0.2.11 #2`）时，Windows 打包机与龙芯麒麟打包机使用**相同的 `display_version` 和 `build_no`**；上传至 Admin 时，平台会自动解析包内原生版本并核对/匹配对应批次。
- **`genesis_env_config_path`**：支持相对当前 Profile 目录的路径（直接写 `"genesis-env.json"` 即可），也支持相对仓库根目录或绝对路径。
- **`signed_https_pins`**：仅在公网/HTTPS 固定锚点场景填写。**内网 HTTP 或单包多环境交付请全部留空**，统一由 `genesis_env_config_path` 驱动。

### 2.2 后端地址配置：`packaging/profiles/<env>/genesis-env.json`

从模板 [packaging/genesis-env.local.example.json](packaging/genesis-env.local.example.json)（多端口/显式路由）或 [jiuwenswarm/resources/genesis-env.example.json](jiuwenswarm/resources/genesis-env.example.json)（标准单域反代）复制生成，打包时会自动打入 `resources/app/genesis-env.json`：

- **标准单域反代（根路径 `/api/` 已直连 Platform，最简只改 1 行）**：只设置 `"base_url": "https://ai.your-corp.internal"` 并删除 `endpoints`，系统自动派生各端地址。
- **反代前缀定制环境（如测试环境 `/api/` 挂在 `/genesis-portal/api/` 下、Studio 挂在 `/genesis-studio`）**：保留 `endpoints` 逐项显式填写 `auth_issuer`、`platform_base_url`、`hub_base_url`、`update_api_base_url`、`admin_web_url`、`studio_web_url`、`assistant_web_url`、`portal_web_url`、`update_portal_url`。
- **本地 HTTP 多端口联调**：在 `network` 中设置 `"allow_private_http": true`；HTTPS 测试/生产环境保持 `"allow_private_http": false`。
- **企业自建私有 CA**：将根证书 PEM 放在同目录并在 `network.ca_bundle_path` 填写相对路径（如 `./corp-ca.pem`），打包脚本会自动校验证书格式并随包打入。

---

## 3. 快速上手步骤

### 步骤 1：按环境生成独立的 Ed25519 发布签名密钥对

建议 **local / test / prod 各自使用独立密钥**，防止不同环境串升级。

Windows：
```powershell
build-win-release.bat --init-key packaging\keys\test\workpal-release-ed25519.pem
```

龙芯麒麟：
```bash
bash build-kylin-release.sh --init-key packaging/keys/test/workpal-release-ed25519.pem
```

命令会在目标目录生成私钥 `.pem` 与公钥 `.pub.pem`（并打印 Base64 公钥）。同一环境的 Windows 与龙芯麒麟共用这把私钥，同时将其配置到对应环境服务器 `genesis-ai-platform` 的 `.env` 中：
```env
CLIENT_RELEASE_MANIFEST_SIGNING_KEY=/path/to/workpal-release-ed25519.pem
```

### 步骤 2：创建目标环境 Profile 配置

1. 创建 `packaging/profiles/<env>/`（如 `local`、`test`、`prod`）；
2. 复制模板生成 `release-config.json` 与 `genesis-env.json`，填好 `display_version`、`build_no`、`app_id`、私钥路径与后端地址；
3. 运行 `build-win-release.bat --list-profiles` 确认环境与目标地址无误。

### 步骤 3：按 Profile 执行发布打包

**Windows x64**：
```powershell
# 查看所有已配置的环境 Profile
build-win-release.bat --list-profiles

# 打测试环境包（完整构建）
build-win-release.bat --profile test

# 仅改了配置/前端/Electron，复用已有 dist\workswarm 后端以提速（切环境出包仅需几分钟）
build-win-release.bat --profile test --reuse-backend

# 打本地开发包（--profile local 可省略）
build-win-release.bat --profile local --reuse-backend

# 命令行临时覆盖版本号与构建号
build-win-release.bat --profile test --display-version 0.2.11 --build-no 2 --reuse-backend
```

**龙芯 3A6000 / 银河麒麟 V10 SP1（`loongarch64-abi1`）**：
```bash
# 在龙芯麒麟构建机或容器内执行
bash build-kylin-release.sh --profile test

# 复用已有 PyInstaller 后端并临时指定版本与构建号
bash build-kylin-release.sh --profile test --display-version 0.2.11 --build-no 2 --skip-pyinstaller
```

---

## 4. 产物目录与上传至 Admin

当使用 `--profile <env>` 时，产物目录自动按环境隔离，不会互相覆盖：
- Windows：`dist/workpal-release/<profile>/<edition>/win-x64-user-exe/build-<build_no>/`
- 龙芯麒麟：`dist/workpal-release/<profile>/<edition>/loongarch64-abi1/build-<build_no>/`

目录内包含：
- 安装包文件（`.exe` 或 `.deb`）
- `install-description.json` / `install-description.sig.json` / `trust.json`（已自动内置到安装包的 `resources/app/workpal-update/` 中）
- `release-manifest.json` / `release-manifest.sig.json`（外层签名发布清单）

在 **启元AI Admin → WorkPal 版本管理 → 发布新版本** 中上传安装包即可：
1. 选择目标平台并拖入安装包，平台会自动识别包内原生版本与构建号并匹配批次；
2. 填写 Markdown 更新说明，选择更新策略（**可选更新** / **推荐更新（不可跳过）** / **强制安全升级 + 宽限截止时间**）；
3. 校验通过后确认发布上线。

---

## 5. 版本号（`display_version`）、构建号（`build_no`）与 Git Tag 规范

### 5.1 为什么采用「展示版本号 + 构建号」双轨制？

与 Android（`versionName` + `versionCode`）、iOS（`ShortVersion` + `BundleVersion`）及主流桌面客户端一致，WorkPal 底层严格区分两类编号，**不建议删除 `build_no`**：

- **`display_version`（展示版本号，如 `0.2.10`）**：面向用户展示的语义化版本号，**允许在同一发行线内重复**（例如同一对外版本下修复打包配置或发紧急补丁）。
- **`build_no`（构建号，如 `1`、`2`、`3`）**：面向机器比较与防降级校验的**单调递增正整数（`1..65535`）**：
  - Windows PE 文件头 `FileVersion` 为 `0.2.10.<build_no>`，银河麒麟 `.deb` 版本号为 `0.2.10-<build_no>`（若无递增修订号，麒麟 `apt upgrade` 不会覆盖升级同名版本）；
  - 强制安全基线、版本撤回、跳过此版本及多平台（Windows + 麒麟）同批次对齐均以整数 `build_no` 为准。

### 5.2 `build_no` 递增规则与打错后的补救

- **还没上传到 Admin 前**：同一个 `build_no` 可以反复本地重打并覆盖 `dist/workpal-release/`，不需要加 1。
- **给已有批次补传另一平台**：例如 Windows 已上传 `#2`，现在补传银河麒麟龙芯 `.deb`，应继续使用**同一个 `build_no`（`2`）**，并在 Admin 中归入已有批次 `#2`。
- **该平台已在 Admin 上传过 `#2`，准备发下一个版本**：必须递增为 **`3`**（哪怕 `display_version` 仍为 `0.2.10`）。继续传 `#2` 会被 Admin/Platform 拦截（`ARTIFACT_EXISTS` 或批次号不一致），改回 `#1` 会被拒绝（`BUILD_NO_NOT_MONOTONIC` / `BUILD_NOT_INCREASING`）。
- **打错了 `build_no` 能否手动改包内文件？不能。** `build_no` 同时写入了受 Ed25519 签名的 `install-description.json`、Windows `.exe` 的 PE 文件头 `FileVersion` 以及 `.deb` 的 `DEBIAN/control`，手动修改会导致验签或上传校验失败。
  - **最快补救方式**（只要未改 Python 后端代码，几分钟即可重出）：
    ```powershell
    build-win-release.bat --reuse-backend --build-no 3
    ```

### 5.3 Git Tag 是什么？和主干/分支有什么关系？

- **`git tag` 只是贴在某一次具体提交（commit）上的固定书签/路标**（例如给 `a3f9c12` 贴上 `v0.2.10` 的标签），用来精准记录“某个发布包是用哪一次提交代码打出来的”。
- **对主干和分支零影响**：打 Tag 不会新建分支、不会切换当前分支、不会改动任何代码，也不会影响 `main`/`develop` 或其他分支继续开发与合并。分支指针会随新提交往前走，而 Tag 永远定格在贴标签的那一次提交上。
- **严禁覆盖已推送/已发包的同名 Tag**：虽然 `git tag -f` 可以强制覆盖，但其他成员与构建机执行 `git pull` 时默认不会同步被覆盖的旧 Tag，会导致代码追溯与回滚混乱。

改了代码需要重新发包时，按阶段采用以下业界标准做法：

| 阶段 | Git Tag 命名 | `display_version` | `build_no` | 说明 |
|---|---|---|---|---|
| 测试/预发反复改 Bug（未正式对外发布） | `v0.2.10-rc.1` → `v0.2.10-rc.2` → 最终 `v0.2.10` | `0.2.10` | 每次递增（`1` → `2` → `3`） | 预发用 `-rc.N` 区分，通过后再打正式 Tag |
| 已正式发布 `v0.2.10` 后修复 Bug（**推荐**） | 新建 **`v0.2.11`** | **`0.2.11`** | 递增（如 `4`） | 直接升修订号（Patch），最清晰且零歧义 |
| 已发布但对外必须保持展示为 `0.2.10` | 新建 **`v0.2.10-b2`**（绝不覆盖 `v0.2.10`） | `0.2.10` | 递增（`2`） | Tag 仍唯一可追溯，对外展示号不变 |

常用命令：
```bash
# 在当前提交上打附注标签（不影响当前分支）
git tag -a v0.2.11 -m "Release WorkPal v0.2.11"

# 将该标签推送到远程（本地 tag 默认不会随 git push 自动推送）
git push origin v0.2.11
```

### 5.4 更新清单签名密钥的长期维护

- `packaging/keys/workpal-release-ed25519.pem` 与 Platform 侧 `.env` 中的 `CLIENT_RELEASE_MANIFEST_SIGNING_KEY` 是**免费本地生成的 Ed25519 密钥**（用于保护更新清单防篡改，**与付费的 Windows 商业代码签名证书完全独立**）。
- **一次配置长期有效**：后续发布 `#2`、`#3`、`v0.2.11` 等新版本均自动沿用同一把私钥，**切勿随意删除或重生成**（否则已安装的旧客户端无法用旧公钥验证新清单）。部署到测试/生产环境时，将对应密钥文件与 `CLIENT_RELEASE_MANIFEST_SIGNING_KEY` 环境变量同步配置到目标服务器即可。

---

## 6. 常见问题速查

| 现象 / 报错 | 原因与解决方法 |
|---|---|
| 客户端「关于与更新」显示 `INSTALL_DESCRIPTION_MISSING` | 安装了 `build-win.bat` 打出的开发测试包，不含 `workpal-update/` 目录。请改用 `build-win-release.bat` 重新打包覆盖安装。 |
| 客户端提示 `UPDATE_SERVICE_NOT_CONFIGURED` | 打包时未配置 `genesis_env_config_path`，或 `genesis-env.local.json` 中未配置 `base_url` / `endpoints.update_api_base_url`。 |
| 校验报错 `NATIVE_VERSION_CONFLICT` / `PE_VERSION_MISMATCH` | 打包配置的 `build_no` 与 Admin 登记批次的构建号不一致。请确保同一版本批次下打包与上传使用相同的 `build_no`。 |
| 内网 HTTP 报 `configured URL must be a clean https` | 在 `release-config.local.json` 的 `signed_https_pins` 中误填了 `http://` 地址。请清空 `signed_https_pins`，把内网 HTTP 地址写到 `genesis-env.local.json` 并开启 `network.allow_private_http: true`。 |
| Windows 无商业代码签名证书 | `build-win-release.bat` 默认以 `advisory` 模式运行（仍强制 Ed25519 + SHA-256 + PE 版本校验），在 Admin 中选择「未签名模式」上传即可。 |
