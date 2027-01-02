---
id: F_20270101_2258_workbench-navigation-attempts
title: 应用助理导航跨扫描排重、独立子控件与隔离宿主验证
type: F
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/channels/desktop/electron/workbench_nav, tests/electron/workbench_nav, tests/unit_tests/genesis_workbench]
files:
  - jiuwenswarm/channels/desktop/electron/workbench_nav/scan.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_nav/scan_dom.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_nav/act.cjs
  - jiuwenswarm/genesis_workbench/navigation/models.py
  - jiuwenswarm/genesis_workbench/navigation/memory.py
  - jiuwenswarm/genesis_workbench/navigation/engine.py
  - jiuwenswarm/genesis_workbench/navigation/strategies/llm.py
  - jiuwenswarm/genesis_workbench/navigation/strategies/vision.py
  - jiuwenswarm/genesis_workbench/task_planning.py
  - tests/unit_tests/genesis_workbench/test_workbench_navigation_engine.py
  - tests/electron/workbench_nav/workbench_nav.test.cjs
  - tests/electron/workbench_nav/isolated_host.cjs
  - tests/electron/workbench_nav/continuity_probe.cjs
designs: [D-20261231-1327-workbench-browser-reliability]
---

# B1、B5 导航排重与独立控件

依据可靠性设计 §5.6、§5.7 和 V11、V12，在 [B2 派发保护](./F_20270101_2240_workbench-navigation-target.md) 上实现。当前契约见 [S05](../specs/jiuwenswarm/genesis_workbench/S_05_write_effect_recovery.md)。

## 运行规则

- `scan.cjs` 以 Frame 弱引用维护随机 `frame_scope`。同一 Page、目标、Frame、名称和地址下编号可变，作用域保持。换帧或名称、地址变化后重新分配。作用域仅在宿主和导航引擎之间使用。
- `NavigationAttempts` 只记当前导航成功展开的候选及方式。使用 `NavFingerprint` 的结构，保留原始路径和可见链接字段，另核对 target。源扫描和当前扫描都必须唯一。截断、帧错误、缺少稳定子帧上下文、临时图标及 `attempt_eligible=false` 均跳过。旧主帧扫描沿用任务内部的 main 上下文。保留原有总轮数和时限。
- `NavigationEngine` 在每次解析时投影。模型提示词与执行校验只按当前 `tried_ids` 排除，已展开名称只供参考。视觉补扫重新投影。隐藏子项仅在点击成功且仍未展开时尝试一次 hover。失败和未决效果继续遵循 B2。
- `scan_dom.cjs` 区分结构容器和独立控件。保留原生链接、按钮、选择状态和显式控制关系。外层提供区域与归属信息。冲突控制关系、危险祖先、禁用控件及编辑区均阻断误投。选择状态变化触发派发前复核，仍以实际命中为准。

## 复审与修正

- [重要｜相关既有｜已复现] 编号重排与同名排除。位置为 `engine.py::_loop`、`task_planning.py::repair_navigation_path`。编号复用时旧记录会排除新菜单，视觉补扫可再次命中原项。用同名异路径和换号测试复现，改为共享任务记录并按当前扫描投影。
- [重要｜本次引入｜已复现] 旧路径兼容。位置为 `memory.py::NavigationAttempts` 与 `engine.py::_narrow`。列表路径导致散列异常，缺父编号的旧扫描丢失语义展开关系。统一为元组，仅允许同帧唯一完整父路径补证。
- [重要｜相关既有｜已复现] 嵌套控件误选。位置为 `scan_dom.cjs::collectNavCandidates`。继承指针样式的容器被识别为首项，老逻辑还会吸收同名按钮。阻断结构容器代选，独立子控件单独保留。覆盖图标、遮挡、选择状态和多个面板控制者。
- [重要｜本次引入｜已证明] 截断字段碰撞。位置为 `scan_dom.cjs` 候选构造和 `memory.py::_unique`。超过四层的路径、超长或被脱敏的链接不能证明同一目标。标记为不参与排重，保留原派发安全判断。

## 真实宿主与回归

Electron 测试使用独立临时配置、内存隔离分区、同源本地页面、真实 WebContentsView 和独占租约。主窗口先加载文档，工作台设置有效视口后再连接。空白主窗口曾导致 CDP 超时，缺少视口时原生试探失败。隐藏窗口连续两次原生输入曾触发 `render_timeout`，保持零补发并保留诊断原因。

通过 BrowserMoveStdioClient、WorkbenchBrowserPool 和真实工作台 MCP 运行两条路径。普通链接原生点击后核验，及展开菜单、重新扫描、按原有新窗口链接策略同页跳转后核验。测试探针在包装进程内比较 Browser、Context、Page、主 Frame 和目标键，核验前文档已替换。两条路径各只请求一次正确页面，错误页零请求，租约释放成功。

- Python 九个模块共 224 项通过，覆盖导航、来源、跨标签、阶段计划、配方与标签打开。
- Node 三套共 76 项通过，覆盖 Chromium 导航、包装器策略与自动化 B2 回归。
- 正常连接连续性已验证。断连重建、页面替换、回执过期和重复消费留给 B3/B4 的协议验证。当前证据不能代替动作关联回执。
