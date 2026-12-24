---
id: F_20261220_1702_workbench-page-control
type: F
title: WorkPal P5.6 只读拾取、语义目标与页面动作核验
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/genesis_automation, jiuwenswarm/channels/desktop/electron, jiuwenswarm/channels/web/frontend, scripts, packaging/linux/common]
files:
  - jiuwenswarm/channels/desktop/electron/workbench_targets.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_views.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_recording.cjs
  - jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs
  - jiuwenswarm/channels/desktop/electron/package.json
  - jiuwenswarm/channels/web/frontend/src/types/electron.ts
  - jiuwenswarm/genesis_workbench/flow_contract.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/genesis_workbench/workbench_context_rail.py
  - jiuwenswarm/genesis_workbench/runtime_execution.py
  - jiuwenswarm/genesis_automation/runner.py
  - jiuwenswarm/genesis_automation/mcp_executor.py
  - scripts/build-electron-exe.ps1
  - scripts/build-electron-exe.sh
  - packaging/linux/common/build-payload.sh
  - tests/electron/workbench_picker_integration.cjs
  - tests/electron/workbench_page_control.test.cjs
  - tests/electron/workbench_views.test.cjs
  - tests/electron/workbench_collection_integration.cjs
  - tests/electron/target_mcp_wrapper_policy.test.cjs
  - tests/unit_tests/genesis_automation/test_m1_m4_skill_unification.py
  - tests/unit_tests/genesis_workbench/test_workbench_universal_automation.py
  - tests/unit_tests/genesis_workbench/test_workbench_execution_acceptance.py
designs: [D-20261220-0810-workbench-web-workflows]
---

# P5.6 页面控制

## 用户路径和范围

用户授权进入[专项设计](../../../docs/workpal/应用助理/轻量级Web工作流设计器与浏览器自动化设计_2026-12-20.md#accept)的 W03、W04。配置阶段选择目标不会执行页面动作。收集列表时程序只按受限的整页文档导航规则前进。若显示“请手动处理”，在业务页自行确认筛选和操作，核对起点后新开采集，或切换到正式导出。停止时保留已观察范围，不拼接未知批次。

开发前在本机的 AI办公参考/浏览器自动化与RPA 下阅读了 Astron RPA 21737748 的 similar.ts 与 browser_element.py、OpenRPA da885a99 的 GetElement.cs 与 NMSelector.cs、Page Agent d8dd334 的 PageController.ts、Stagehand ac32c0fec 的 observeService.ts 与 actHandlerUtils.ts、Midscene f15734f80 的 recorder-generation/yaml.ts 与 task-cache.ts。参考范围限定、探测重名、文档代次、观察与执行分离、缓存失效。详细路径见[源码清单](../../../docs/workpal/应用助理/轻量级Web工作流设计器与浏览器自动化设计_2026-12-20.md#source-guide)。未引入新的运行时依赖。

## 实现决策

| 场景 | 执行边界 | 停止和恢复 |
|---|---|---|
| 拾取 | 主进程打开只读候选菜单。隔离世界保存短期节点引用，最多 80 项。禁用用户手势，拒绝敏感输入，不读取输入值。按页面、视图、版本、节点、边界、遮挡再核实 | 页面变化、切换标签、超时或取消后重新选取。没有原生菜单或非内嵌主文档时不在页面注入补点 |
| 自动识别及指定下一页 | 运行参数 next_target 使用 Definition v2 定位类型。locator 指定目标，within 指定可选区域，不能携带脚本或 CSS。显式条件失败不回退到模糊文字 | 同名区、行内按钮、遮挡或重绘停止。清除弹层、明确范围再试。图标父链接可由 id 单独定位 |
| 查询导航 | 分页要求同源同资源、页码从一开始逐次加一、筛选不变、有当前页声明、唯一可见链接、无表单和内联动作。重新读取表格并比对原节点，CDP 约束本次主文档目的地和响应，禁止重定向或附件。不触发 DOM 点击 | POST、脚本、未识别的页码语义、子框架批量翻页交给人工。直接同源子框架仅允许唯一可见静态链接导航 |
| 刷新证据 | 等待列表非忙碌、页码推进、数据变化。声明了业务键时校验整页键，混入上页数据不能加入。超时、重复、预算耗尽均不算全量 | 用户仍需核实来源、筛选和整体范围。页面无快照协议时不产生全量证明 |
| 受保护回放 | 导航、精确 GET 响应等待和 API 采集共用原受理入口。绑定工作台标签、当前文档和同源路径。每个文档最多跟踪 4096 个不同请求地址摘要，任何额外未跟踪地址不能证明唯一。正文淘汰不消除重复记录 | 同地址重载、响应替换、重复或迟到、格式不符停止。仅延时无条件的等待无法受理。运行时请求标识不写入定义 |
| 辅助操作 | 桌面显式辅助填写核实页面实际值，选项精确唯一，部分填写或页面拒绝改值返回未核实。普通交互派发与业务结果分开 | 未将点击、填写或提交加入 Definition v2 自动回放白名单。业务写入仍待 P8 设计验收 |

示例为一次只读定位参数。页面、框架和权限仍须由本机执行上下文确定。

```json
{"next_target":{"within":{"by":"role","role":"navigation","name":"Pages"},"locator":{"by":"id","value":"advance"}}}
```

## 回归与审查

1. 开发前复现旧拾取重放、图片与 SVG 漏判、同名冲突、脚本副作用、等待直接成功。第一轮复审修正同源框架任意点击、表单文案豁免、模糊命中和部分填写，补充 Windows、macOS、Linux 载荷依赖。
2. 第二轮复审用 5 个失败反例锁定等待后换响应、同路径前缀、方法和状态不符、重复响应。统一精确请求查找，补充混合旧行与命名导航区域。
3. 第三轮复审发现只统计已保存成功响应会漏掉并发、失败或已被淘汰的请求，改为按主文档请求发起计数，复测子框架和重载。
4. 最终复核覆盖契约输入、宿主菜单、动作授权、导航、后置条件、观察范围、人工恢复和打包引用。验证以受控本机夹具为限。

## 复测入口和限制

- 设置 SWARM_TEST_MODULES 指向含 Playwright 与固定版本 MCP 的 node_modules，WORKPAL_TEST_CHROMIUM 指向本机 Chromium。仓库根目录运行 `npm --prefix jiuwenswarm/channels/desktop/electron run test:page-control`。W03 使用真实 Electron 隐藏窗口、真实隔离世界及页面，菜单点击由测试驱动代选，监听焦点、指针、拖拽、键盘、网络、下载。W04 使用真实 Chromium 与本地 HTTP 服务。
- Node 测试组包括 workbench_views、target_mcp_wrapper_policy、workbench_page_control、workbench_collection_integration、workbench_ordinary_integration、workbench_observation_integration。核对 100 页 JSP、200 页和 10,000 行边界、断网、撤权、虚拟表格、跳页、遮挡、重绘及延迟列表。
- Python 验证覆盖 tests/unit_tests/genesis_workbench、tests/unit_tests/genesis_automation 和 tests/unit_tests/test_desktop_electron_contract.py。独立复测 test_runtime_http_with_real_chromium_and_mcp 与等待和采集反例。
- 当前没有对任意业务系统只读语义的保证。对无法证明无业务副作用的系统应禁用自动导航并优先使用已审核接口。候选识别采用有限 DOM 语义，未覆盖完整可访问性树、跨域嵌套、Canvas、坐标拾取及各平台原生菜单的人工操作。未运行真实系统或正式安装包，P5.7 及后续阶段未放行。

本轮本机结果为 Python 549 项通过，末次定向复验 40 项通过。Node 107 项通过，另有 Electron 隐藏窗口验证通过。专项入口的 Chromium 用例已计入 Node 组，定向复验也不重复累加。

## Execution boundary

The picker returns a short-lived, revalidated semantic candidate without dispatching page events. A pinned document link can advance one page under a bounded navigation policy. A timer, a click receipt or a matching displayed total cannot verify the business outcome. Protected replay requires the same unique response in the current document. The local fixtures do not certify production systems or installer behavior.
