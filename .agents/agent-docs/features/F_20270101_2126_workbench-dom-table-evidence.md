---
id: F_20270101_2126_workbench-dom-table-evidence
title: 应用助理分页计数与共享列交付保护（BS-1、BS-2b）
type: F
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/channels/desktop/electron, jiuwenswarm/genesis_workbench, jiuwenswarm/channels/web/frontend, tests/electron, tests/unit_tests/genesis_workbench]
files:
  - jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs
  - jiuwenswarm/genesis_workbench/automation_runner.py
  - jiuwenswarm/genesis_workbench/dom_resume.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - tests/electron/target_mcp_wrapper_policy.test.cjs
  - tests/electron/workbench_collection_integration.cjs
  - tests/electron/workbench_universal_pagination.test.cjs
  - tests/electron/workbench_automation_a1.test.cjs
  - tests/unit_tests/genesis_workbench/test_dom_read.py
  - tests/unit_tests/genesis_workbench/test_dom_resume.py
  - tests/unit_tests/genesis_workbench/test_automation_pagination_failures.py
  - tests/unit_tests/genesis_workbench/test_workbench_execution_acceptance.py
designs: [D-20270101-2025-workbench-dom-table-evidence]
---

# 应用助理分页计数与共享列交付保护（BS-1、BS-2b）

依照[局部设计 §5.2～§5.4](../designs/active/D-20270101-2025-workbench-dom-table-evidence/design.md)，承接 [BS-2a 行身份](F_20270101_2049_workbench-row-layout.md)。基线为 `006b88e89` 及本地已有的 A5、BS-2a 和续采改动。有效规则见 [S_02](../specs/jiuwenswarm/genesis_workbench/S_02_session_datasets.md) 与 [S_05](../specs/jiuwenswarm/genesis_workbench/S_05_write_effect_recovery.md)。

## 实施与取舍

- 同一次浏览器采样内核对表、分页区、当前页、声明页数和声明条数。每个声明限定在自己的文本块内。单独总条数可做预算预判、遍历核对与页面声明查询。三项证据齐备且相容时才允许生成严格单页合并的页证据。页面摘要中来源不明的计数留空。自动化表循环独立检查分页控件归属、禁用态及已确认的唯一行键数。
- 内部保留纵向合并的展示语义，逐行处理活跃跨度，输出列号扣除选择列。宿主在生成指纹和追加记录前核对共享列。明细遇共享列拒绝。投影和计数均要求独立键，并复核所有请求列、必需列。计数不交付记录。共享值可用于检测整页内容变化，不能用于键、明细、金额汇总或批量定位。
- 页序、声明、列及布局校验通过后才接纳数据。后页结构失败仅保留已验前缀和中断原因。总量矛盾、布局变化和证据丢失均不发可用断点。Python 对失败回执只读取受控类别，结果卡片复用中英文原因。生产 v1 恢复要求范围摘要与前驱一致，拒绝旧端首页重启拼接，保留原数据集。解析规则升级后，旧范围摘要失配时需主动重采。历史数据保留原证据等级。
- 复审修正了临时分页候选刷新时的范围复核、歧义按钮下有效前缀的保留、原生表格显式 ARIA 位置与物理跨度冲突、指向其他表的计数归属，以及结构或分页错误经回合出口丢失原因的问题。

## 验证与限制

- Node 24 串行运行 `node --test --test-concurrency=1`，覆盖宿主策略、通用分页、采集集成、DOM 卡片及 workbench_automation 系列，最终 132 项通过，零跳过。真实 Chromium 覆盖页尾合计、归属、数字格式、零值、异常跨度、独立投影、无键拒绝、弱页证据、跨页布局漂移及拒绝生成断点。最后一次 200 页 × 50 行约 18.4 秒，100 页 JSP 遍历通过。DOM 30 次采样中位 383 ms、P95 590 ms，结束时存活浏览器上下文为 0。
- 虚拟环境运行 `python -B -m pytest -q --no-cov`，选择 DOM 读取、恢复、自动化分页失败、数据集与执行验收中的相关场景。最终 87 项通过，另外 216 项未选中。真实 Chromium、MCP 0.0.78、stdio 与 HTTP 使用本地夹具，三页两次人工解除弹窗。普通表交付 3 行，共享列样本交付 6 行，页脚 180 未进入总数。验证每次回执排除共享值、两份前驱保留、重放未重复翻页。另验恢复前后来源变化、前端状态、结果卡片、文件和历史。模型使用受控响应。
- 前端 `npm run test:i18n-locales` 8 项通过。审查修复后复查表格采样、模式授权、翻页、断点、数据集发布和原因提示。过程中的环境内存不足通过分组串行重跑排除。
- 当前规则要求可核实的表格布局。缺证据、多控件争用、跨度不明时可能要求改选独立列或授权导出。验证使用本地站点与模拟业务写入。200 页测试为当前版本的预算回归，未做同机旧版峰值内存与 IPC 字节差异对照。浏览器侧可观察的列和声明相同仍无法证明第三方数据具备事务快照语义。
