---
id: F_20270102_0737_workbench-read-page
title: 应用助理当前页只读复用与复用前回归
type: F
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/channels/desktop/electron, jiuwenswarm/channels/web/frontend/src/genesis/workbench, tests/unit_tests/genesis_workbench, tests/electron, jiuwenswarm/channels/web/frontend/tests]
files:
  - jiuwenswarm/genesis_workbench/automation_flow.py
  - jiuwenswarm/genesis_workbench/automation_runner.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_views.cjs
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TaskMaintenance.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TaskDraftCards.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/AutomationBatchModal.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchApi.ts
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - tests/unit_tests/genesis_workbench/test_automation_a3.py
  - tests/electron/workbench_recording.integration.cjs
  - jiuwenswarm/channels/web/frontend/tests/workbenchReadPageBrowser.test.mjs
designs: [D-20261231-1327-workbench-browser-reliability]
---

# 当前页只读复用与复用前回归

## 交付范围

依据[总体路线 §6.3.1](../../../docs/workpal/应用助理/WorkPal应用助理浏览器自动化与轻量RPA后续开发总体设计与落地路线_2027-01-01.md) 和 [浏览器可靠性设计](../designs/active/D-20261231-1327-workbench-browser-reliability/design.md)，联合实现参数化当前页读取及复用前核验。现有草稿保留版本身份，按本次参数重新取得结果。只读模式可直接使用，协同模式的提案仍由用户选择准确草稿并填写参数。

- 在工作台插入行内文本抽取，明确重复范围、业务键与筛选列。选择运行参数后生成 `cell_compare` 和唯一 `input` 引用。限定单页、单循环、单抽取步骤，按等于或不等于比较。空白、控制字符、超长、未知参数和错误类型拒绝。
- 草稿卡片及工作台先预演，再由用户确认。执行携带 `preview_run_id`，服务端核对当前版本、权限、身份、来源、标签页和参数摘要。参数化读取的预演只保留摘要及账本。各次运行独立，预演不产生抽取文件。
- Electron 在隔离世界为文档内的表和抽取节点分配标识。每次扫描核对行数、列、业务键和顺序。在各行按键重定位，核对目标身份、回执和抽取值。写出前再次扫描。零命中属于已验证的当前页结果。
- 历史展示当前版本在本账号最近运行中的最多十次成功读取。按高精度完成时间排序。抽取导出检查执行状态、结果数量和内容摘要。参数变化、目标漂移、权限或版本变化要求重新预演。

## 复审

沿编排、权限、预演、只读租约、抽取与导出追踪。首轮修正旧预演复用、行作用域和缺少身份校验。第二轮在真实宿主复现同秒历史次序错误，并验证同文字新节点、读数缺失和载荷变化。补充对不完整结果及历史导出的核验。前端按实际回执区分预演与本次读取。正式执行使用本次页面重新取值，不通过模型选择候选。

## 验证

本地隔离 Electron 隐藏窗口、真实工作台桥、HTTP 路由和 Python 执行器联测。相同版本切换 Open、Closed、无匹配，分别验证 001 和 003、002、零行。确认历史顺序、前导零和零额外提交，替换同文本目标、重排行、空筛选值或缺失列均阻断。HTTP 回归覆盖缺参、来源撤销、权限、草稿修订、历史及导出，篡改文件和预演均拒绝导出。前端浏览器在中英文环境验证参数变化后必须重新预演。生产站点的业务含义、跨会话来源及多页完整性需独立验收。

运行验证使用 `tests/electron/workbench_recording.integration.cjs`、`node --test --test-concurrency=1 tests/electron/workbench*.test.cjs`、前端工作台和双语测试以及 `python -B -m pytest tests/unit_tests/genesis_workbench`。完整后端回归 1498 项通过、1 项跳过。导出与历史补强后，受影响后端定向复验 89 项通过。Electron 197 项、前端 165 项均通过。最终复查未发现待修复的实质问题。

## English summary

The current-page workflow uses one runtime filter and row-scoped text extraction. A successful preview binds the exact draft, user, tab, origin and arguments. Execution rechecks the table, row keys, target identities and extracted values. Only a completed read with matching stored records can be exported.
