# WorkPal 客户端更新 P0-1 脱敏夹具

> 仅用于测试与联调。签名密钥是公开、确定性的测试密钥，位于 `test_keys/`。
> 夹具包是脱敏的模拟安装包格式，不可执行、不可用于生产发布或作为信任根。

- 重建：`.venv/Scripts/python.exe scripts/workpal_release.py fixtures --out tests/fixtures/workpal_updates`
- 校验单个夹具：`.venv/Scripts/python.exe scripts/workpal_release.py verify --bundle <bundle_dir> --allow-test`
- 索引：`index.json` 列出全部 case、目标、版本、摘要与预期校验结果；`cases/<id>/` 内包含
  `install-description.json`、`install-description.sig.json`、`trust.json`、`release-manifest.json`、
  `release-manifest.sig.json` 以及最终制品（`.exe` 或 `.deb`）。

覆盖范围：
- 双版别（`personal` / `enterprise`）× 两个首批目标（`win-x64-user-exe` / `kylin10-la1-deb`）×
  两个连续构建号（230 / 231），展示版本均为 `0.2.10`，原生版本随构建号递增。
- 负例：换字节（`ARTIFACT_DIGEST_MISMATCH`）、错签名（`SIGNATURE_INVALID`）、
  错目标（`TARGET_MISMATCH`）、龙芯 abi2 反例（`TARGET_NOT_ALLOWED`）。

签名顺序：构建输入 → 派生并签名安装描述 → 封装制品（内嵌安装描述与信任材料）→
计算成品长度与 SHA-256 → 外层清单 → 外层清单签名（`release-manifest.sig.json`）。
