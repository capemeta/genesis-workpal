---
id: B_20261211_0928_electron-frozen-verifier-workspace
title: Windows Electron 打包校验触发工作区迁移
type: B
author: caoshouling
author_email: 1046757614@qq.com
modules:
  - scripts
files:
  - scripts/build-electron-exe.ps1
  - scripts/verify_frozen_script.py
  - scripts/verify_gateway_adapter_bundle.py
  - scripts/verify_swarm_resources_bundle.py
  - scripts/verify_memory_bundle.py
  - tests/unit_tests/test_electron_windows_packaging.py
  - tests/unit_tests/test_gateway_adapter_bundle.py
  - tests/unit_tests/test_swarm_resources_bundle.py
designs: []
design_note: 沿用启动子进程已有的工作区就绪约定，修复安装包校验对用户工作区迁移的误触发。
---

# Windows Electron 打包校验触发工作区迁移

## 现象与根因

Windows 构建日志记录 PyInstaller 的 EXE 和 COLLECT 均成功，紧接着 Gateway 校验退出 `1`。冻结入口在执行校验脚本之前初始化 Windows npm 路径，期间导入 `common.utils`，触发创建兼容符号链接的工作区迁移。校验子进程使用临时目录，其中没有迁移历史，但旧启动器主动移除了工作区就绪标志。普通权限下符号链接探测失败，触发授权流程并中断校验。

## 修复与验证

抽出共享校验启动器，为每个校验子进程准备独立工作目录和日志目录，并设置 `JIUWENSWARM_RUNTIME_WORKSPACE_READY=1`。Electron 安装包的冻结校验统一使用该启动方式，复用后端时也执行校验。失败时输出子进程结果和临时日志。应用启动和升级仍沿用现有工作区迁移流程。[安装器恢复进程的迁移隔离](B_20261125_2150_windows-installer-restore-bootstrap.md)

Windows 普通权限进程直接创建符号链接返回 `WinError 1314`。同一权限下，用故障构建已经生成的 `workswarm.exe` 重跑 Gateway 校验通过。相关回归测试 47 项通过。用例在冻结入口初始化前装入遇到迁移即失败的替身，验证校验仍执行，用户工作区保持原样，失败时能返回诊断。

使用 `build-electron-exe.ps1 -NoSign -ReuseBackend` 在普通权限下通过全部冻结校验、资源组装与 Inno Setup 编译，产出 `dist/WorkPal-0.2.10-windows.exe`。产物为未签名本地测试包，本次验证范围截至安装包生成。
