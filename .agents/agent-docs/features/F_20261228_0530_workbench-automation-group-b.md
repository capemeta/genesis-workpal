---
id: F_20261228_0530_workbench-automation-group-b
type: F
title: 应用助理第三轮（B-1～B-3）共享候选诊断、菜单父路径与旧系统适配记录
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-28
designs: []
design_note: 依据 docs/workpal 下应用助理浏览器自动化专项设计第 2.4、6、14.1.1、14.3、16.2 节与七轮交接提示词，无独立 D 编号。
modules:
  - jiuwenswarm/channels/desktop/electron
  - jiuwenswarm/genesis_workbench
  - scripts
  - tests/electron
  - tests/unit_tests/genesis_workbench
files:
  - jiuwenswarm/channels/desktop/electron/workbench_element_evidence.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_nav/scan_dom.cjs
  - jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs
  - jiuwenswarm/channels/desktop/electron/package.json
  - jiuwenswarm/genesis_workbench/navigation/engine.py
  - jiuwenswarm/genesis_workbench/automation_flow.py
  - scripts/build-electron-exe.ps1
  - scripts/build-electron-exe.sh
  - tests/electron/workbench_automation_b1.test.cjs
  - tests/electron/workbench_automation_b2.test.cjs
  - tests/electron/workbench_automation_b3.test.cjs
  - tests/unit_tests/genesis_workbench/test_navigation_b2.py
---

# 应用助理第三轮（B-1～B-3）共享候选诊断、菜单父路径与旧系统适配记录

## 1. 背景与参考源码核对

- 上游交接基线：[A 组收口记录](F_20261228_0510_workbench-automation-group-a-closure.md)、[S_05 有效契约](../specs/jiuwenswarm/genesis_workbench/S_05_write_effect_recovery.md)、专项设计 `docs/workpal/应用助理/应用助理浏览器自动化与可信执行架构优化设计_2026-12-26.md`（第 2.4、6、14.1.1、14.3、16.2 节）。
- 按第 2.4 节阅读并抽取参考机制：
  - Stagehand `ac32c0fec` `packages/extension/dom/locatorScripts/scripts.ts::findClickablePoint`（`getClientRects()` 折行片段与多点纯只读探测）；
  - Stagehand `ac32c0fec` `packages/extension/understudy/annotatedPageContent/describe.ts::quote`（`\u0085`/`\u2028`/`\u2029` 行分隔符安全转义）；
  - Skyvern `b74c4052f` `skyvern/utils/lean_html.py::_strip_javascript_wrapper`（仅剥离并提取 `javascript:` 函数名线索，绝不暴露实参、不执行脚本）。
- 严格遵循先复现失败、后最小修复的顺序依次完成 B-1 → B-2 → B-3，未提前开发 C 组完整分页能力。

## 2. 分包实现摘要

### B-1 共享候选与诊断（B03～B09、B13～B15）

- 新增 [workbench_element_evidence.cjs](../../../jiuwenswarm/channels/desktop/electron/workbench_element_evidence.cjs)：
  - 自包含页面只读观察函数 `observeElementEvidenceDom`（同时支持 Playwright `frame.evaluate` 与 Electron `toString()` 注入），校验 `expectedOrigin`、`allowedFrameIds`、`generation`；支持开放 Shadow Root（绝不穿透封闭根）；归并嵌套 `div/span/svg/use/img` 到点击根；采集 `aria-labelledby`/`aria-label`/`label`/`visible_text`/`img_alt`/`svg_title`/`title` 与无标签图标证据。
  - 纯只读 `getClientRects()` 片段裁剪与 `elementFromPoint` 多点探测（0 点击），区分透明遮罩、外层模态框、正常内部图标子节点与虚拟行 `expectedRowKey` 复用漂移（`row_key_reused_mismatch`）。
  - 分离 `scanLimit` 与 `outputLimit`：超扫描上限报 `scan_incomplete`，超展示预算优先保留活动表单、告警错误、已选项、禁用项与纯图标并标记 `summaryTruncated=true`、`omittedCount` 且禁止直接执行。
  - 宿主纯判定函数：`classifyCandidateSet`、`intersectStrategyResults`、`classifyHitOutcome`、`sanitizeCandidateForModel`、`extractSafeJsActionHint`。
- 修复 [workbench_automation_dom.cjs](../../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs) `locateByStrategies`：两个强定位器命中互不相交的真实节点时不再早退放行首策略，改为冲突歧义阻断（0 误点）。
- 补齐 [build-electron-exe.ps1](../../../scripts/build-electron-exe.ps1)、[build-electron-exe.sh](../../../scripts/build-electron-exe.sh) 与 Electron `package.json` 对 `workbench_automation_dom.cjs` 与 `workbench_element_evidence.cjs` 的打包与语法校验。

### B-2 菜单与示范回放（B01～B09、B15、X05～X07）

- 修复 [navigation/engine.py](../../../jiuwenswarm/genesis_workbench/navigation/engine.py) `NavigationEngine._narrow`：用户指定显式父路径时，严禁自动点击已知归属属于其他父菜单的同名叶子（仅在平铺无层级菜单，或经 LLM/Vision 语义展开的别名父菜单且请求父菜单不存在于页面时放行），确保错父项点击 0 次。
- 调整 [automation_flow.py](../../../jiuwenswarm/genesis_workbench/automation_flow.py) `upgrade_batch` 默认翻页策略：取消强制 `tag: "button"`，兼容 `role=link`、无 tag 限制的 `class_tokens` 与 `text`。
- 加固 [workbench_nav/scan_dom.cjs](../../../jiuwenswarm/channels/desktop/electron/workbench_nav/scan_dom.cjs)：清洗 `\u0085`/`\u2028`/`\u2029` 与伪造 `ref=` 控制串。
- 真实 Chromium 覆盖 B01（`a`/`li`/`div`/`span`/嵌套 `svg` 各命中 1 次）、B15（恶意菜单名与 `javascript:` 链接无参数泄漏）、X05（多层嵌套弹窗与背景同名“确定”仅命中最高层弹窗）、X06（返回旧页过期代次拒点 + 未授权新弹窗 0 权限）、X07（组织-人员异步级联与同名异码按业务 ID 精确选择）。

### B-3 旧系统适配（B10～B12）

- 在 [target_mcp_wrapper.cjs](../../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs) 落实三项受控旧系统适配：
  - **B10**：`clickInSameOriginFrame` 逐跳验证最多 4 层同源 frame / frameset 祖先链及逐跳坐标与可见性命中，跨域中间帧或重建即拒（跨边界 0 动作）。
  - **B11**：`extractVisibleTable` 过滤纯外层布局表（数据表自身嵌套仍报 `NESTED_TABLE_UNSUPPORTED`）；仅在显式提供 `expectedHeaders` 且首行唯一匹配时识别纯 `<td>` 表头，避免无确认时静默丢弃首行真实数据；支持 2–3 行合并表头保留父级路径（如 `本期 / 金额`、`累计 / 金额`），不可消歧重名列报 `TABLE_HEADERS_UNSUPPORTED`。
  - **B12**：`parseSnapshotJson` 严格支持 `utf-8`/`gbk`/`gb18030` 原始字节解码，拒绝冲突声明、错误声明、不支持编码、损坏字节与无原始字节的非 UTF-8/含 `\uFFFD` 字符串（禁止自动轮试猜测编码）。结合真实 Chromium CDP 行为（`page.on('response')` 已由 Chromium 按声明 charset 转为 UTF-8 且损坏时注入 `\uFFFD`，而 `page.request.get()` 返回原始网络字节），`createNetworkRingCollector` 先校声明 charset 再按 UTF-8+无 `\uFFFD` 校验，`captureSnapshotPages` 与 `fetchOrdinaryPage` 对原始字节按声明 charset 严格解码，实测保证两条路径中文字段与业务键 100% 一致。

## 3. 代码审查（`/review-fix-rereview`）与全量验证

- 第 1 轮审查修复 4 项实质问题：
  1. **[阻塞]** 真实 Chromium 联测发现 `createNetworkRingCollector` 在 `page.on('response')` 改用 `response.body()` 后一方面遗漏 `sizeBytes`（导致 `NAV-V-08`/`NAV-V-25` 丢失列表 API），另一方面 Chromium CDP 对 `application/json; charset=gbk` 已预解码为 UTF-8，二次按 GBK 解码产生乱码 `璁㈠崟` → 修复为响应观察层先校声明 charset、读 Chromium UTF-8 文本并严格拒绝 `\uFFFD`，而 `page.request.get()` 直采路径对原始字节按声明 charset 严格解码，并用真实 Chromium GBK 服务双路径实测断言中文字段完全一致；
  2. **[重要]** `extractVisibleTable` 中 `ownsNode` 对无 `closest` 方法的轻量 mock 对象返回 `false` → 兼容 `typeof node?.closest !== 'function'`；
  3. **[重要]** `workbench_element_evidence.cjs` 补齐 B13 虚拟行复用键校验（`expectedRowKey` + `keyColumnSelector`）并在真实 Chromium 验证复用键漂移拒点；
  4. **[重要]** `workbench_nav/scan_dom.cjs` 补齐伪造 `ref=` 清洗与真实 Chromium B15 导航测试。
- 第 2 轮全链路复审与复测（无新实质问题，闭环收敛）：
  - Electron + 真实 Chromium 全套（B-1/B-2/B-3 + A-1/A-2/M2-M5 + `target_mcp_wrapper_policy` + `workbench_dom_records` + `workbench_nav` + `workbench_views` A30/X01 + Electron WebContents `workbench_automation_a1.integration.cjs` + `npm run check`）：全部 PASS；
  - Python 全套（`test_navigation_b2.py`、`test_workbench_navigation_engine.py`、`test_automation_*.py`、`test_callable_flows.py`、`test_workbench_multitab_phase1.py`、`test_dom_read.py`）：179 passed / 0 failed（另有无关既有 `test_desktop_electron_contract.py::test_pywebview_api_surface_matches_electron_preload` `write_clipboard_text` 失败）。

## 4. 第四轮（C 组）交接入口

- 能力组 B（B01～B15、X05～X07）放行门槛全部满足，且能力组 A 零回归，**可进入第四轮（C-1 → C-2 → C-3）**。
- 第四轮入口：先读专项设计第 7、8、14.1.1、16.2 节（**C01～C16、X09～X11**），基于共享测试向量 `tests/fixtures/genesis_workbench/pagination_cases.json` 实现编号/接口分页连续性、首次打开第 N 页回起点（C01）、查询代次（X09）与受控交互分页边界。
