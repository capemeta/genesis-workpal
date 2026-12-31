---
id: B_20261231_0915_workbench-pagination-resume
type: B
title: 工作台标准分页目标校验、末页判断与跨标签页续采
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/channels/desktop/electron, jiuwenswarm/channels/web/frontend/src/genesis/workbench]
files:
  - jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_targets.cjs
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/datasets.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchAiDrawer.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchUxHelpers.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/useWorkbenchStore.ts
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - tests/electron/workbench_universal_pagination.test.cjs
  - tests/unit_tests/genesis_workbench/test_dom_read.py
  - tests/unit_tests/genesis_workbench/test_workbench_execution_acceptance.py
  - jiuwenswarm/channels/web/frontend/tests/workbenchUxHelpers.test.mjs
  - .agents/skills/jw-session-debug/scripts/inspect_session.py
  - tests/unit_tests/common/test_inspect_session_script.py
designs: []
design_note: 依据用户确认的故障修复范围直接实施，沿用工作台会话数据集契约。
---

# 分页采集与恢复

## 故障与根因

协同模式下同一回合四次从首页采集只得到 1 页 10 行，返回 WORKBENCH_TARGET_UNVERIFIED。普通点击仍能到第 5 页，但单页数据缺少连续遍历证据，约 242 秒后回合以 WORKBENCH_FULL_SCOPE_UNVERIFIED 停止。现场未保留完整分页 DOM。合成表格复现了无 href 锚点无法解析、模型定位未命中覆盖自动识别结果，以及显式指定的末页禁用控件被误判失效三种情形。

## 修复与边界

- 采用宿主分页识别和一次点击前重读，保留原来的防误点、翻页连续性与交付校验。恢复失败即停止后续模型工具，不进行逐页拼接或无条件重试。
- 断点由服务端保存经校验的读取参数、查询范围摘要、已采页和指纹。原会话持有数据，来源标签持有页面。恢复时沿用宿主工具与权限校验，拒绝换标签续读。投影读取保留列限制。计划确认重放共用回合诊断上下文。
- 复审发现同地址翻页改变筛选条件时会混入新范围的数据。现在点击前和接收页面时复核范围，页数与总量冲突时中断。仅因按钮歧义中断时保留独立的页码与筛选证据。卡片样例即使遍历结束，也不获得普通表格的遍历结论。
- 断点保留原有页数和行数上限，合并后按整体载荷复核字节限制。恢复回合在意图未就绪时仍受结果处理工具清单约束。通过子控件解析分页目标仅适用于分页，普通可见性检查不扩大匹配范围。
- 诊断使用固定分类和页码，在采集脚本中仅公开白名单字段。现场排查无需读取表格明细。
- 当前约束见 [工作台会话数据集契约](../../../specs/jiuwenswarm/genesis_workbench/S_02_session_datasets.md)。

## 回归证据

Windows 本地 Chromium 使用合成的 5 页 45 行表格验证实际点击次数、主键数量、冲突、无控件、末页禁用及筛选变化。HTTP 测试经原会话受理和 SSE 事件校验，模拟浏览器读取，检查并发重复采集、同一来源恢复、关闭、域名变化以及同源不同标签。补测明细与投影的受限恢复、合并字节预算、同地址筛选变化、页码反证和歧义解除后的续采。真实 Chromium 与 MCP 联测检查卡片列表的完成边界。前端验证恢复参数、双语资源与诊断。未登录原业务站点，未读取客户明细。后续修改定位规则、断点格式或权限路由时需重跑上述用例。
