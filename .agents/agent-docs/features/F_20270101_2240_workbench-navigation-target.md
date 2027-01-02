---
id: F_20270101_2240_workbench-navigation-target
title: 应用助理导航目标核验与单次派发
type: F
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench/navigation, jiuwenswarm/channels/desktop/electron, tests/unit_tests/genesis_workbench, tests/electron]
files:
  - jiuwenswarm/channels/desktop/electron/workbench_nav/scan.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_nav/scan_dom.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_nav/act.cjs
  - jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs
  - jiuwenswarm/genesis_workbench/navigation/primitives.py
  - jiuwenswarm/genesis_workbench/navigation/engine.py
  - jiuwenswarm/genesis_workbench/navigation/adapter.py
  - tests/electron/workbench_nav/workbench_nav.test.cjs
  - tests/electron/target_mcp_wrapper_policy.test.cjs
  - tests/unit_tests/genesis_workbench/test_workbench_navigation_engine.py
  - tests/unit_tests/genesis_workbench/test_workbench_staged_planning.py
designs: [D-20261231-1327-workbench-browser-reliability]
---

# B2 导航目标核验与单次派发

## 实施范围

按可靠性设计 §5.6 导航目标核验和 V12 的身份漂移场景实施。对照 BrowserSkill 的 `action-checks.ts`、`controller.ts` 与 `action-guard.ts`，将试探后复核放在宿主。沿用工作台专用导航工具和既有 MCP 传输。B5 的独立子控件识别单独验收。

| 位置 | 约束 |
| --- | --- |
| `scan.cjs` | 在宿主内分配代次，按 Page 弱引用持有目标键、候选编号和 frame 对象、顺序、名称、URL。只接受当前扫描。动作互斥，受理后在 finally 消费扫描 |
| `scan_dom.cjs` | 文档内保留节点引用、祖先和菜单归属、可见性、文本和标签引用、真实链接与 base、控制关系、业务属性、风险标记和可见处理器。只比较当前目标相关事实。原始绑定不进入模型、录制或流程定义 |
| `act.cjs` | 初检后安装写保护。原生输入绑定 ElementHandle，试探滚动后等一个渲染帧，再核对身份和中心命中。试探超时、遮挡、漂移或取消均停止。直接跳转只用于符合策略的链接，保留原有折叠叶子和新窗口链接的明确入口 |
| `target_mcp_wrapper.cjs` | 导航的账号预检失败明确返回 `dispatched: false`。动作后身份变化可能覆盖原回执，保留不确定性。既有危险效果回执优先 |
| Python 导航 | 旧代次、同名异键与目标漂移均中止本次操作。失败后禁止坐标补点、重新展开或改走旧链接。无变化时只读核验已有落地。派发后断连、取消、异常或无法确认的回执登记本页待核验操作 |

## 设计取舍与复审

- 第一轮发现滚动事件可能晚于试探返回。加入限时渲染帧等待与二次检查，保留写保护、弹窗和越界判断优先级。试探本身可以引发站点事件，`dispatched` 只描述目标输入或跳转。
- 复审发现扫描覆盖后，同名、同路径和同编号仍可能指向另一笔业务。取消旧代次自动重绑，重选时重新发起导航。未来允许自动恢复须证明原身份连续、授权有效且未派发。
- 阶段计划回归发现账号预检与动作后检查共用错误码。增加预检证据，确认预检仍提示身份变化，缺少证据时保留待核验记录。测试覆盖两种时序和断连、取消。
- 原生浏览器输入与最后检查之间仍有短暂窗口。页面脚本闭包、未暴露的业务数据和延迟事件无法靠 DOM 证实。B3/B4 继续补动作关联与落地证据，当前保留原有只读落地分级。

## 验证

本地 Chromium 通过 CDP 连接工作台 MCP stdio 包装器，经 BrowserMoveStdioClient、WorkbenchBrowserPool 和 Python 引导导航执行。扫描订单 A 后把同一节点改成 B，目标请求为 0，回执为 `STALE_SCAN`。重新导航只请求一次正确页面。另覆盖链接、风险、归属和控制关系变化、滚动、遮挡、跨页、同址换帧、并发和重复调用。

- Node 测试运行器串行执行导航和包装器策略两套测试，71 项通过。
- pytest 执行导航引擎、B2、来源回填与历史配方、跨标签、第二轮矩阵、多标签、阶段计划、观察配方和标签打开共九个模块，219 项通过。
- 范围为本地浏览器和受控页面夹具。后续 B1 与 B5 共用 V11/V12 夹具，B3/B4 需要额外验证真实 Electron 隔离宿主中的连接及 Page 连续性。
