---
id: F_20261220_1726_workbench-dom-read
type: F
title: WorkPal P5.7 DOM 记录读取、分页预算与观察证据
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/channels/desktop/electron, jiuwenswarm/channels/web/frontend]
files:
  - jiuwenswarm/genesis_workbench/dom_read.py
  - jiuwenswarm/genesis_workbench/task_planning.py
  - jiuwenswarm/genesis_workbench/task_execution.py
  - jiuwenswarm/genesis_workbench/datasets.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/genesis_workbench/workbench_context_rail.py
  - jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_targets.cjs
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchCollectionCard.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/types.ts
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/tests/workbenchChartAndChannel.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/workbenchVerificationBrowser.test.mjs
  - tests/electron/workbench_dom_records.test.cjs
  - tests/electron/workbench_collection_integration.cjs
  - tests/electron/workbench_ordinary_integration.cjs
  - tests/electron/workbench_runtime_browser_fixture.cjs
  - tests/unit_tests/genesis_workbench/test_dom_read.py
  - tests/unit_tests/genesis_workbench/test_workbench_universal_automation.py
  - tests/unit_tests/genesis_workbench/test_workbench_execution_acceptance.py
designs: [D-20261220-0810-workbench-web-workflows]
---

# P5.7 通用读取

## 边界与参考

按[设计中的 W04–W07](../../../docs/workpal/应用助理/轻量级Web工作流设计器与浏览器自动化设计_2026-12-20.md#accept)开发。开发前在指定本地源码树核对 Astron RPA 21737748 的 similar.ts 与 browser_element.py、OpenRPA da885a99 的 GetElement.cs 与 NMSelector.cs、Page Agent d8dd334 的 PageController.ts、Stagehand ac32c0fec 的 extractService.ts 和 Midscene f15734f80 的 task-cache.ts。对应取舍是用正例提炼结构、限定相对区域、重新绑定当前页面、校验字段基数、禁止把缓存的命中当作新证据。路径见[参考清单](../../../docs/workpal/应用助理/轻量级Web工作流设计器与浏览器自动化设计_2026-12-20.md#source-guide)。未引入外部执行器。

## 读法与结果

- 任务计划和直接工具共享 DomReadPlan。可信 ReadPlan 仍只复用经认证的来源。示例锚点不会被写入已启用的流程。缺少可确认的定位依据时要求补充信息或导出。普通 DOM 结果留在观察范围。
- 指定区域应当是记录项的共同父元素。支持 id 和 data-testid。两个样例须位于不同的直属记录内，取相同标签、角色、类型和共有类。后续页面只复用结构。也可以显式指定行规则。每个直属元素须能归类为一条记录或明确排除项。含业务键的排除项、规则重叠与未知结构均停止。普通表格、ARIA 网格和重复记录不会在失败时任意互相替换。
- 多页沿用主文档只读导航限制。同一来源的静态链接、当前页码、目标和前后内容共同约束翻页。程序执行一项批采。计数不保存明细，投影保留指定列和业务键，明细抽取有限样例。容量检查以保留的 UTF-8 JSON 记录数组为准，虚拟网格重读还受内部缓存约束。虚拟窗口需要连续重叠、位置与行内容一致。
- 记录结构错误时，能定位的提示显示本次读取的页序和页面内列表项序号，包括排除项。请核对缺失字段、广告、小计，或用同范围导出核对。位置不用于重放。达到或预计达到上限时不保存本次批量明细，不自动改小预算或拆分重试。

## 回归与验收

首轮回归复现了普通表格入口无法表达卡片、已知等于上限仍遍历、假空集、独立复核缺失。补测表头与序号冲突、悬空跨行、无交集的连续虚拟窗口、异常位置和样例留存。真实 Chromium 使用本机可控业务页。Python HTTP → 浏览器 MCP → Chromium → 会话数据集与回合事件验证卡片 A/B/C、100 页 JSP、取消后访问停止、模型输出不能覆盖证据。W07 复用普通来源同数换行和同键变值、可信 API/MCP、计算、对账及文件取件测试。

本批未开放生产系统放行、真实模型准确率声明、安装包回滚、任意脚本翻页、跨域页面或可视化规则编辑。后续 P5.8 与 P5.9 分别处理可复用执行与编辑体验。

## 复审与最终验证

以 P5.6 工作区和 W04–W07 为基线，按 review-fix-rereview 完成两轮。第一轮用相同内容的两个区域、父子嵌套字段、单页重复键与错框架回执复现风险。指纹和分页范围加入区域、框架与业务键，字段不能互相包含，单页与批采都核对键。第二轮核查计数通道，拒绝无空态证据的零条遍历和矛盾键计数，页面声明总数继续单列。回看受理、授权、批采、留存、核验和提示，测试未发现上述反例再放行。

- Python 使用项目虚拟环境和 pytest，范围为 tests/unit_tests/genesis_workbench、tests/unit_tests/genesis_automation、tests/unit_tests/test_desktop_electron_contract.py。最终 568 项通过。期间工作区 P7 分发测试发生变化并有失败，独立复跑 13 项通过，最终扩大回归也通过。未修改 P7 代码。
- Node 在 tests/electron 下运行 workbench_dom_records.test.cjs、workbench_page_control.test.cjs、workbench_views.test.cjs、target_mcp_wrapper_policy.test.cjs、workbench_collection_integration.cjs、workbench_ordinary_integration.cjs 和 workbench_observation_integration.cjs，131 项通过，无跳过。另用项目 Electron 运行 workbench_picker_integration.cjs，通过。使用已安装的 Playwright 和 Chromium 指定 SWARM_TEST_MODULES、WORKPAL_TEST_CHROMIUM。
- 真实本机页面逐次对照 199 页 9,999 个不同键，页长变化仍按顺序访问，保持未核验。已知等于或超过限制只访问首页，未知总量的 200 页 × 50 行在触顶时停止。字节边界用缩小预算和真实 UTF-8 编码，时间边界用注入的单调时钟，不代表对生产网站的耗时承诺。
- 前端 node --test tests/workbenchChartAndChannel.test.mjs tests/workbenchVerificationBrowser.test.mjs 通过 7 项。npm run test:i18n-locales 通过 8 项。344 像素中英文侧栏验证告警位置、横向溢出和导出草稿，点击不自动提交。
