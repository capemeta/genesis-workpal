---
id: F_20261219_1546_workbench-local-admission
title: WorkPal P5.0 本地任务统一受理与核验
type: F
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/genesis_automation, jiuwenswarm/channels/web/frontend]
files:
  - jiuwenswarm/genesis_workbench/execution_contract.py
  - jiuwenswarm/genesis_workbench/agents.py
  - jiuwenswarm/genesis_workbench/runtime_execution.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/task_planning.py
  - jiuwenswarm/genesis_workbench/task_execution.py
  - jiuwenswarm/genesis_workbench/verification.py
  - jiuwenswarm/genesis_workbench/workbench_context_rail.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/genesis_automation/compiler.py
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchApi.ts
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - tests/unit_tests/genesis_workbench/test_workbench_execution_acceptance.py
  - tests/unit_tests/genesis_workbench/test_workbench_calculation_evidence.py
designs: []
design_note: 用户已确认 docs/workpal/应用助理 下修订后的设计与分阶段实施计划，本次只实现 P5.0，无独立 D。
---

# WorkPal P5.0 本地受理与核验

## 关联依据与范围

2026-12-19 按[实施计划 §9](../../../docs/workpal/应用助理/应用助理开发实施与验收计划_2026-12-17.md)落实 [T17–T20](../../../docs/workpal/应用助理/应用助理统一执行与可信数据设计_2026-12-17.md) 的本地分支。当前契约见 [S_01](../specs/jiuwenswarm/genesis_workbench/S_01_read_only_execution.md)。延续 [P4 验收](F_20261218_0747_workbench-release-gates.md) 的数据证明与桌面边界。没有新增生产入口或跨设备承诺。

## 实现与决策

- 对话保留原文。数据任务在原有两次无工具调用预算内分别解释请求，再对照操作数、来源、范围、交付、背景与排除项。仅要求模型对第一份提案回答是否忠实，会漏掉被大段引用掩盖的子目标。两个版本不一致即提示具体类别，要求用户重述。普通对话沿用原来的答案审阅。
- 复用会话绑定、单次计划、核验契约、RunStateStore 和执行器。运行时定义保留摘要，不复制原文、明细和外部连接配置。先受理再读取。数据任务与流程共用受理和查询，分别按数据证据和受保护的步骤记录判定。核验回查按日志偏移读取一条记录，随后按权限重查数据集和交付文件。预览、日志丢失、过期证据、旧 completed 均不能给出核验成功。
- 公共目录、对话与直接运行按同一应用、步骤权限和实际修订过滤。新旧目录同名优先工作台目录。动作权限收窄到挂载、上下文、派发、结果重查。未声明的参数与接收人拒绝。审批期内 MCP 仅发现选定工具的元数据，不发送业务查询。确认后重新校验只读声明、配置、工具签名和参数，当前仍仅试算。
- 对话仅在已有的正式数据核验链路显示核验结果。普通历史消息不从本地显示文本恢复成功状态，文件取件沿用独立校验。步骤结束和业务核验分开回显。

## 实际执行与证据

先复现遗漏文件、权限回填、跨应用撤权、非授权目录、同名旧定义、终态日志缺失、MCP 参数漂移和无核验成功标记，再分别修复。后端使用隔离工作区和 HTTP/SSE、真实本地 Chromium、MCP stdio、脚本化模型响应。前端覆盖窄侧栏、核验摘要与恢复，Electron 覆盖标签与浏览器工具策略。详见上述测试文件。

### 2026-12-19 最终回归

| 范围 | 命令或方法 | 结果 |
| --- | --- | --- |
| 工作台和自动化 | uv run --no-sync python -B -m pytest --asyncio-mode=auto -o addopts="" tests/unit_tests/genesis_workbench tests/unit_tests/genesis_automation | 391 通过，含 Chromium、真实本地 MCP、进程中断、损坏流程、跨系统撤权、Word 与 Excel 文件改动 |
| 终态提示与受理复测 | 对 test_workbench_execution_acceptance.py 选取 P5.0、数据计划、MCP、重复请求、对话、日志和权限用例 | 新增错误提示断言后先见 5 项失败，修复后定向 77 通过，与全套有重叠 |
| 前端和桌面 | node --test 运行 workbench*.test.mjs、workbench_views.test.cjs 和 target_mcp_wrapper_policy.test.cjs，另跑 npm run test:i18n-locales | 前端 78、Electron 37、双语资源 8 通过 |
| 错误提示 | 真实 Chromium 加载前端请求模块与中英文词典，注入 HTTP 409 错误 | 7 类提示各 2 种语言均正确解析。此项为独立浏览器探针，未连接真实业务后台 |

已复核应用绑定、内容与工具发现、确认、受理、执行、取消与恢复、结果投影、取件及错误提示。可选流程定义损坏时跳过该项，原流程直接请求返回拒绝。重复请求不会重新派发。当前范围通过本地验收。两份文档的定向同步成功，全仓检查仍受既有 F_20261209_1122_mcp-api-v2 缺少 design_note 影响。

## 边界与遗留

两次解释可能一致误读。工具声明不能证明外部实现。未对接真实生产模型、业务系统、独立台账和安装包，仍须执行 P4 正式验收。未启用跨设备写入、技能发布、子智能体委派、Studio 或 P5.1。
