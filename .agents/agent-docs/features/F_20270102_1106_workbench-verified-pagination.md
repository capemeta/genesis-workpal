---
id: F_20270102_1106_workbench-verified-pagination
title: 应用助理跨会话读取与验证分页复用
type: F
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/channels/desktop/electron, jiuwenswarm/channels/web/frontend/src/genesis/workbench, tests/unit_tests/genesis_workbench, tests/electron, jiuwenswarm/channels/web/frontend/tests]
files:
  - jiuwenswarm/genesis_workbench/automation_flow.py
  - jiuwenswarm/genesis_workbench/read_pagination.py
  - jiuwenswarm/genesis_workbench/automation_runner.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_views.cjs
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TaskMaintenance.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TaskDraftCards.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/AutomationBatchModal.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/automationAdmission.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchApi.ts
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - tests/unit_tests/genesis_workbench/test_read_pagination.py
  - tests/electron/workbench_recording.integration.cjs
  - jiuwenswarm/channels/web/frontend/tests/workbenchReadPageBrowser.test.mjs
designs: [D-20261231-1327-workbench-browser-reliability]
---

# 跨会话读取与分页复用

## 范围与取舍

依据[总体路线 §6.3.2](../../../docs/workpal/应用助理/WorkPal应用助理浏览器自动化与轻量RPA后续开发总体设计与落地路线_2027-01-01.md)和[浏览器可靠性方案](../designs/active/D-20261231-1327-workbench-browser-reliability/design.md)。从[单页复用](./F_20270102_0737_workbench-read-page.md)扩展到同一查询下的多页。沿用应用助理已有草稿执行、表格扫描、行内字段抽取、账本和下载。参数只过滤页面已返回的行。业务系统筛选条件由用户先设置。用户离开原对话后选择已保存草稿和当前页面，重新取得授权。原会话、原页面定位缓存和历史数据集均不授予访问权。

1. 先在真实 Electron 隔离页签用新的执行对象读取临时草稿。开放授权成功，关闭设计权限或移除来源时拒绝。新对象没有回合和对话工作者。再接入分页。当前页继续允许只读模式，翻页需协同模式、当前草稿权限、严格目录授权和站点来源。普通预检、单步、样本试跑、模型直接执行、断点续翻和写入票不能启动翻页。
2. 在批处理编辑器勾选运行参数、指定唯一业务键和状态列，选择下一页替换或加载更多。编译为锁定能力的单表、单参数、单个行内文本抽取。分页模式与普通点击分开准入。预演只核对首页，展示站点声明的总量与上限。确认按钮携带同一预演和显式翻页许可。预演号按独占文件一次性消费。输入、用户、修订、页签、查询、目标、行值或文档漂移要求重验。
3. 在同一文档中要求唯一原生表和明确归属的分页器，稳定查询标识、页码、总页数、总行数、唯一非提交按钮。隔离世界用弱引用区分文档内真实节点，旧预演只保留摘要。点击前在同一脚本重验身份、行和按钮遮挡，一次派发。观察可以等待，每轮须重新验权，禁止重发点击。每次等待最多 8 秒，本轮预算 90 秒，定义最多 50 页及 5000 行。时间在宿主调用边界检查。取消通过中止请求传回执行器，已发动作留在原页签核对。
4. 替换模式拒绝重复键，追加模式必须保留完整可见前缀并复核命中目标与结果。页码连续、查询稳定、末页控件禁用、全程唯一键数与声明总行数吻合，才发布本次结果。明确区分筛选零命中和范围无法证明。完整性限于观察到的查询，不承诺事务快照。虚拟窗口、匿名滚动、跨文档跳转及无总数站点暂不开放。

## 审查与修正

以工作区第④步单页实现为基线，保留原有未提交改动。首轮按保存、验证、预演、确认、宿主派发和导出复核。真实宿主中租约切换曾导致预演与读取的控件标识不一致，改为文档级弱引用和租约级派发记录。扫描和翻页分开授权，扫描透传动作字段无法点击。第二轮复查取消、权限变化、追加前缀、表格重建及重复确认。补充行身份、可见内容、点击后撤权、无命中及草稿卡片停止测试。首次运行 Node 缺少浏览器路径，显式指定 Playwright 及本机 Chromium 后复验。

## 验证

- 真实桌面应用内核使用临时工作区、站点夹具、真实 HTTP 路由与驱动。替换与追加各三页五行，两次翻页后依序得到 001、003、005。两种模式均执行筛选零命中，未调用模型。撤销来源只发生一次翻页，恢复权限后无法重放原确认。跳页、重复、范围变化、总数冲突、翻页无响应、模式错配或追加前缀变化均无法导出。预演越限及起点错误零点击。
- 前端真实 Chromium 测试使用替身 HTTP 返回，覆盖当前页与两种分页、双语确认、改参作废及停止。Python 规则测试覆盖限额、进度、时钟、回执、取消及复核。
- 命令和结果见下方。回退时关闭分页创建与确认入口，保留历史凭据，需在当前页读取时新建对应修订。只在隔离站点验证，生产站点控件行为、真实业务账号和长期高并发仍需按域验证。

### 命令与宿主

基线为 `006b88e89` 加本次开始时的既有工作区修改。按审查、修正、复核方式执行两轮。测试环境为 Windows，Electron 43.7.6，Chromium 150.0.7871.250。每次由测试入口建立临时根。服务端 ASGI 进程内路由，应用、身份目录和业务站点为隔离夹具，浏览器内核、授权执行器、版本存取、Excel 生成和下载核验运行实际实现。单页的拒绝扫描与分页的非法归属、冲突证据会输出预期诊断行。测试程序以断言和退出码裁定。

| 验证入口 | 结果 |
|---|---|
| `electron.exe tests/electron/workbench_recording.integration.cjs` | 两种模式预演零点击。正常及筛选零命中都重新打开真实 XLSX，核对实际列值以及服务端历史。两种模式各含 4 种不允许启动的首页、授权中止、目标重建及 7 种后续异常。核对拒绝导出、请求重放及实际点击数 |
| `node --test --test-concurrency=1 tests/electron/workbench*.test.cjs` | 首次补齐浏览器路径后受控重载夹具在超时场景报待处理请求未释放。单独重跑 1 项通过，完整串行重跑 197 项全部通过（含双 POST 观测），未改该夹具或放宽断言 |
| 前端目录 `node --test --test-concurrency=1 tests/workbench*test.mjs tests/i18nLocales.test.mjs` | 165 项通过。开启实际 Chromium，卡片预演与取消覆盖独立的接口替身 |
| `python -B -m pytest tests/unit_tests/genesis_workbench/` | 1511 项通过、1 项跳过。跳过项 test_browser_observation_matrix 依赖本机浏览器、Node 及 A3 前历史。定向 `test_read_pagination.py` 13 项通过，已计入全量 |

### 证据边界

真实应用宿主走浏览器和分页控件，前端卡片在独立浏览器验证。停止由卡片中止请求和执行器中断检查分别覆盖。真实宿主采用翻页后撤销来源验证后续点击被阻断，未注入实际桌面网络断线。隔离重载超时曾有一次未释放，独立及全量重跑均未复现，根因待确认。未连接生产账号、原用户会话和实际站点。授权及回收取决于当前应用的身份、允许来源以及宿主回执。页面上的“下一页”可能由站点业务脚本处理，需要按业务域确认分页语义。

## English summary

Reopening a draft checks the current binding and site permissions without the original conversation. Guided mode requires an explicit, single-use approval after previewing page one. Replacement and append validate different row invariants. Only a terminal result whose distinct keys match the observed total is eligible for delivery. A request to stop prevents subsequent turns after the current host call settles.
