---
id: F_20261220_2316_workbench-design-advice
type: F
title: WorkPal P5.10 固定流程独立执行与可选分页定位建议
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/genesis_auth, jiuwenswarm/channels/desktop/electron, jiuwenswarm/channels/web/frontend]
files:
  - jiuwenswarm/genesis_workbench/agents.py
  - jiuwenswarm/genesis_workbench/execution_contract.py
  - jiuwenswarm/genesis_workbench/repair_advice.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/workbench_context_rail.py
  - jiuwenswarm/genesis_auth/dev_server.py
  - jiuwenswarm/channels/desktop/electron/workbench_targets.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_views.cjs
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/ReadProbe.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TeachingPanel.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchApi.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbench.css
  - jiuwenswarm/channels/web/frontend/src/types/electron.ts
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/tests/workbenchTeachingBrowser.test.mjs
  - tests/electron/workbench_picker_integration.cjs
  - tests/unit_tests/genesis_workbench/test_workbench_runtime_proxy.py
  - tests/unit_tests/genesis_workbench/test_workflow_binding.py
  - tests/unit_tests/genesis_workbench/test_workbench_execution_acceptance.py
designs: [D-20261220-0810-workbench-web-workflows]
---

# P5.10 固定流程独立执行与可选分页定位建议

## 结论与操作

普通用户继续在常用任务中选参数、预览和确认。固定的只读流程在未配置规划模型或模型服务不可用时仍可运行。业务系统连接、MCP、登录态、权限、来源证据和交付检查仍是各自任务的必要条件。自然语言理解和需要模型的技能仍需可用模型。

具备个人编辑权限时，在业务标签打开示教侧栏的网页试读，选择记录区、两条样例、唯一键字段及分页区域。未配置专用模型时仍可手动选择下一页并试读。有配置时可点“帮我找下一页”。查看接收主机和数据类别后允许一次，核对分页区域、原目标与候选、受影响的试读步骤。采用后仍需再次试读。随时可以放弃并手选。页面变化、候选歧义、超时或遮挡时保留原选择。原选择本身仍须通过当前页验证。

## 先读源码与取舍

工作机源码根为 `../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/`。开发前按专项设计 §1.4 核对下列 Git 修订和函数。

- page-agent d8dd33448 的 `packages/page-controller/src/PageController.ts`，getBrowserState、updateTree、clickElement。参考每次观察更新目标表。WorkPal 不把整页树、标题、网址、可访问名称或可重用点击序号交给辅助模型。
- stagehand ac32c0fec 的 `packages/extension/services/observeService.ts` 中 observe 和 `packages/extension/handlers/handlerUtils/actHandlerUtils.ts` 中 performUnderstudyMethod。参考受限候选回查，保留观察与执行隔离。辅助服务没有分派器、XPath、工具参数、页面句柄和坐标接口。
- midscene f15734f80 的 `packages/core/src/ai-model/workflows/recorder-generation/yaml.ts` 中 generateRecorderYamlTest、normalizeGeneratedYaml 和 `packages/core/src/agent/task-cache.ts` 中 matchCache。候选必须重新核验，不能让模型输出的正文进入定义。没有复用外部缓存或新增运行时依赖。
- 本仓回查 P5.2 的 API 与 MCP 路由验收、P5.4 代理、DraftStore、Lifecycle、compile_read_checks、task_execution、mcp_executor、workbench_targets 和 Electron 原生选择器。先复现断开规划模型导致预览失败，再引入明确的固定任务分支。共享既有受理、采集、计算及核验路径。
- 本仓 `jiuwenswarm/agents/swarm/providers/code_subagents.py` 的 build_swarm_cua_agent 和 `jiuwenswarm/common/cua_config.py` 表明通用 Computer Use 使用宿主桌面和父模型。无法据此证明按业务标签隔离，所以不挂载到应用助理。未启动真实鼠标键盘操作。

## 边界与数据流

1. 固定请求由 draft_trial 和服务端挂起的计划识别，确认延续原版本绑定。启动过程不创建 DeepAgent、不加载技能正文和旧会话、不构造规划模型。只读 API 由已授权工具在需要时按 app、tab、origins 连接，MCP 使用原有的配置、适配器和快照检查。请求无效即停止，禁止转自由对话补做。未注册浏览器不等于浏览器连接失败。
2. 观察待修复位置时 Electron 隔离世界读取用户指定区域。限主文档、当前页码唯一、稳定 id 或 data-testid、显式 rel=next 或紧邻后继数字。要求可见、命中、非表单提交、区域与样例检查成立。超出 40 个分页控件或 8000 个页面元素放弃自动建议。复杂 JSP 事件、无法解释的图标、封闭组件和 Canvas 请手选或改用可核验来源。
3. 可选受限视觉试验只做本机布局、中心及周边命中、穿透遮罩相交检查和重新观察。图标存在性来自结构。不抓屏、不上传像素、不做图像推理。几何检查不能证明任意视觉效果均可识别，任何结果都不能作为操作或全量证据。页面原始视觉工具从绑定会话的模型工具清单中剔除，附件 OCR 保持独立。
4. 仅在用户批准后，代理转发 POST /runtime/task-drafts/repair。身份与应用范围在本机核验。模型只收固定指令和候选 relation、symbol 两个枚举。禁止任意文本、控件 id、表单值、样例值和模型携带的工具调用。模型只返回一个整数索引。错索引、多余字段、重复 JSON 键、越界、含工具调用都拒绝。上游响应和异常不作为界面文案。服务端在请求前后复查授权和配置。
5. 仅 Electron 保留一次性的 30 秒观察，关联文档、区域、布局、目标节点与边界。模型返回时和用户采用时分别复查。重绘、导航、录制、并发占用、超时和重复确认均不得直接套用。候选只能更新试读选择，不写入 Definition v2、原运行、资格或业务页面，不能成为自动翻页的操作授权。
6. 本轮不承诺选中率，未用真实客户页面或外部模型评估准确率。无需模型就可完成的固定流程不自动调用建议。正式执行版本仍需按 P5.9 保存、冻结、重验。页面试读定位未开放自动写入正式修订。

## 配置与验证

可选配置放在现有配置的 models.workbench_repair 下，沿用 model_client_config 和可选 model_config_obj。未配置、enabled 为 false、缺模型名或明确地址时不提供建议。使用显式 HTTPS 接口或回环 HTTP 接口。不能用默认模型代替。目录只返回主机与目标版本，切换模型或地址后需重新获取目录。仅需手工拾取时无需配置。此轮没有改动本机实际模型设置。

- 初次回归复现模型离线阻断固定预览、可选辅助接口与代理缺失、拾取器不能提供受限候选。
- 第一轮复审复现固定任务误报浏览器不可用、可选配置错误中断任务列表、透明穿透浮层遮挡时仍给候选。修复后把 API 测试替身移至 stdio 层，核对预览零连接、确认后只连接原标签、同请求不重复执行。增加中途撤权、拒绝工具调用与白色遮罩回归。
- 第二轮复审补充批准前显示接收主机、配置切换失效、请求期间反馈和真实模型客户端的本地线协议核对。复查目录、前端、IPC、代理、模型、受理执行及证据链，确认建议与执行分离。

## W12 验收证据

2026-12-20 本地 Windows 工作树。执行 Python 时使用仓库虚拟环境并设置 PYTHONPATH、WORKPAL_TEST_CHROMIUM。前端使用本机 Chromium 驱动。各层分别验收，未把模拟服务称为真实客户数据源。

| 入口 | 操作与结果 |
|---|---|
| Python 业务与桌面契约 | `python -B -m pytest -o addopts="" -o log_cli=false --asyncio-mode=auto -q --tb=short tests/unit_tests/genesis_workbench tests/unit_tests/genesis_automation tests/unit_tests/test_desktop_electron_contract.py -rs --show-capture=no`，608 项通过。固定 API 关闭模型、MCP 断开规划器、错误预览、撤权、代理和本机模型协议均覆盖 |
| 装配复验 | 同一 pytest 配置运行 `tests/unit_tests/genesis_workbench/test_workbench_execution_acceptance.py -k "p510 or p58_business"`，4 项通过。含上述批次收集后新增的实际工具装配检查，其余 3 项为重复验证。具备截图权限时仍无页面视觉、截图和桌面控制工具。模拟 OpenAI 服务只监听回环地址，接入实际模型客户端，检查真实请求路径、消息和工具字段 |
| 桌面浏览器 | `node --test` 运行 tests/electron 下 workbench_dom_records、workbench_page_control、workbench_views、target_mcp_wrapper_policy 四个 test.cjs 和 workbench_collection、workbench_ordinary、workbench_observation 三个 integration.cjs，131 项通过，含百页 JSP、DOM 上限和证据不足 |
| Electron 独立进程 | `electron.exe tests/electron/workbench_picker_integration.cjs` 退出码 0。真实页面验证图片入口、提交诱导、浮层、节点替换、查看后重绘、越界和重用票据。拾取及核对期间页面收到的交互事件、额外业务请求、下载均为 0 |
| 侧栏 | 前端目录 `node --test tests/workbenchChartAndChannel.test.mjs tests/workbenchVerificationBrowser.test.mjs tests/workbenchTeachingBrowser.test.mjs tests/workbenchSkillActivationBrowser.test.mjs`，9 项通过。中英文 344 像素宽侧栏使用受控宿主和模型响应，覆盖授权前无请求、拒绝错索引、显示差异、采用后无自动试读或点击。另有 `npm run test:i18n-locales` 8 项通过 |

两轮 review-fix-rereview 已完成本地范围复验。三份受管资产限定同步通过，三条新增引用和 feature 索引有效。全仓文档检查仍受既有 F_20261209_1122_mcp-api-v2.md 缺少 design_note 影响。

未进行 P5.11 现场验收、真实提供商准确率评估、安装包验证或桌面控制放行。试读、建议和业务结果的可信等级分开，未获得本轮证据的场景保持不可用。
