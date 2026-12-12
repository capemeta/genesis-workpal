---
id: B_20261211_1721_app-publish-session-offload
title: Hub 应用发布预检跳过编辑会话工具结果缓存
type: B
author: caoshouling
author_email: 1046757614@qq.com
modules:
  - jiuwenswarm/common
  - jiuwenswarm/extensions/app_market
  - jiuwenswarm/server/runtime/marketplace
files:
  - jiuwenswarm/common/safe_archive.py
  - jiuwenswarm/server/runtime/marketplace/asset_package_builder.py
  - tests/unit_tests/server/marketplace/test_asset_publish_api.py
designs: []
design_note: 沿用 Hub 应用分发契约中排除本地运行数据的规则。
---

# Hub 应用发布预检跳过编辑会话工具结果缓存

## 现象与根因

Windows WorkPal 0.2.10 在合法应用名和版本下返回 `INVALID_PACKAGE`。应用编辑会话使用应用目录作为项目根，Core 将工具结果写进 `context/<session_id>_context/offload/`。打包器把缓存复制到发布快照时，目标路径达到 274 个字符，冻结进程在创建文件时抛出 `FileNotFoundError`，发布页面只能显示通用错误。

## 修复

打包器在遍历时排除这个固定路径结构，以现有 `excluded` 字段向发布预览报告。应用目录中的缓存留在本地。同名业务目录中的其他资源继续沿用已有收集规则。契约与适用范围见 [Hub 应用分发与本地安装契约](../../../../specs/jiuwenswarm/extensions/app_market/S_03_app-hub-distribution.md#从-swarm-发布本地应用)。

## 验证

- Windows 11 上调用实际发布预检入口。旧版 WorkPal 复现长路径报错。在同一冻结进程的隔离工作区加载候选过滤函数后，预检通过，缓存出现在排除列表，业务 JSON 进入制品，原缓存仍存在。真实应用移出临时目录后也通过旧版预检，制品包含 118 个文件。
- 发布 API、打包器和安全归档定向测试共 117 项通过、1 项跳过。其余 9 项在基线过滤逻辑下同样失败，涉及 Windows 的符号链接权限、POSIX 文件执行位和换行差异。
- 验证覆盖本地预检和模拟 Hub 上传。新安装包的构建与真实 Hub 发布尚待执行。

## 同次发布的 Hub 脚本校验

缓存移出后本地预检通过，Hub 提交仍返回 HTTP 400。对同一 SHA-256 制品运行 SkillHub 官方校验，查明 WebSocket 依赖的 `legacy/protocol.py` 因 CRLF 达 65,663 字节，超过 64 KiB。换成 LF 后为 64,016 字节，校验随后发现随包携带的 WebSocket 命令行入口。该入口未被应用调用。备份并移出两个命令行入口文件后，应用的 116 文件制品通过官方离线校验，应用使用随包库与本机模拟 Gateway 完成一次 WebSocket 请求和响应。

WorkPal 把相关检查前移到发布预检，在打包副本内转换可修复的 Python 换行，并在同一检查结果里列出必须编辑的脚本及相对路径。应用生成指引要求随包库只保留运行所需模块与许可证。同步规则见 [Hub 脚本校验](https://github.com/openJiuwen-ai/skillhub/blob/c4b21eb6fd70272d9a59fba128bf690597709406/marketplace/plugins_market/validation/types/app_asset.py)。
