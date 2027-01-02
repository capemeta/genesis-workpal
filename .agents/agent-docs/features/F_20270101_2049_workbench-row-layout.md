---
id: F_20270101_2049_workbench-row-layout
title: 应用助理表格布局与行身份保护（BS-2a）
type: F
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/channels/desktop/electron, jiuwenswarm/genesis_workbench, tests/electron, tests/unit_tests/genesis_workbench]
files:
  - jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_views.cjs
  - tests/electron/workbench_automation_a1.test.cjs
  - tests/electron/workbench_automation_a1.integration.cjs
  - tests/electron/workbench_automation_m2_m3.test.cjs
  - tests/unit_tests/genesis_workbench/test_automation_a3.py
  - tests/unit_tests/genesis_workbench/test_automation_m2_m3.py
designs: [D-20270101-2025-workbench-dom-table-evidence]
---

# 应用助理表格布局与行身份保护（BS-2a）

依据[设计 §5.1 与 V1](../designs/active/D-20270101-2025-workbench-dom-table-evidence/design.md)及[行定位契约](../specs/jiuwenswarm/genesis_workbench/S_05_write_effect_recovery.md)。工作区基线为 006b88e89 及本地改动。BS-1 与 BS-2b 单独排期。

## 实施

- 经确认的行键必须来自可解释的布局。扫描器在读取字段前检查目标表所有正文行，包括过滤掉的前置行。跨行、跨列、隐藏错位、嵌套、重复引用标题、歧义表头、缺列、ARIA 位置冲突及可识别的汇总行均阻断。支持独立行策略、无表头等宽索引、可配对的单层分离表头和完整网格。
- 宿主在既有租约内按表节点及布局分配表实例编号。表头、列数或选择列变化时旧编号失效，行重排仍按键重定位。布局信息只用于宿主内比较。运行器复用既有扫描失败、清单校验及未决核对路径。
- 复审发现混合抽取可绕过失效的步骤行保护。补齐字段级扫描注入，读取前先验证全部行作用域。固定列副本只在表选择时排除，主表中带副本标记的行仍可能影响后续列，按歧义处理。使用既有错误状态，结构失效后由宿主释放租约。

## 验证与剩余边界

- Node 24 运行 `node --test`，覆盖 tests/electron 下 workbench_automation*.test.cjs 及 workbench_views.test.cjs，97 项通过，零跳过。使用本地 Playwright 包和 Chromium Headless Shell 145。首次扩大测试时缺少 playwright 模块路径，临时目录映射本地包后重跑通过。
- 使用本地 Electron 启动 workbench_automation_a1.integration.cjs，真实隔离世界、租约、扫描、预演、预检、抽取及点击验证通过。变更表头后旧绑定停止，跨行时零请求，重新扫描和重排后正确发送一次 A 的请求。
- Python 3.12 执行 `python -B -m pytest --no-cov -q`，tests/unit_tests/genesis_workbench 下 test_automation*.py 原 99 项通过。新增两个参数场景及修改后的派发后故障用例定向复跑 3 项通过。模拟驱动验证结构不明时零写入，已发后失去证据时暂停且只记录一次未决。
- 本轮以合成站点和模拟业务核验验证。跨站点的列含义、无显式身份标记的等宽重排和外部并发仍依赖真实业务契约及独立回查。新增的结构检查会限制部分隐藏列、虚拟窗口和非标准表格。未做生产写入或独立性能压测。
