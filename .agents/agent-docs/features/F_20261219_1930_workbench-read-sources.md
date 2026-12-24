---
id: F_20261219_1930_workbench-read-sources
title: WorkPal P5.1 只读来源与 MCP 快照适配
type: F
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/channels/web/frontend]
files:
  - jiuwenswarm/genesis_workbench/read_sources.py
  - jiuwenswarm/genesis_workbench/runtime_execution.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/task_planning.py
  - jiuwenswarm/genesis_workbench/task_execution.py
  - jiuwenswarm/genesis_workbench/datasets.py
  - jiuwenswarm/genesis_workbench/analysis.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/genesis_workbench/verification.py
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/verification.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/useWorkbenchStore.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchAiDrawer.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchScopeCard.tsx
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/tests/workbenchBudgetResume.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/workbenchVerificationBrowser.test.mjs
  - tests/unit_tests/genesis_workbench/test_workbench_execution_acceptance.py
designs: []
design_note: 用户按 docs/workpal/应用助理 下修订后的设计与实施计划授权本地 P5.1，真实业务正式验收另行开展。无独立 D。
---

# WorkPal P5.1 只读来源与 MCP 快照适配

## 范围与决策

接续 [P5.0](F_20261219_1546_workbench-local-admission.md)，执行[实施计划 §9](../../../docs/workpal/应用助理/应用助理开发实施与验收计划_2026-12-17.md) 的只读来源部分。保留 P4 真实环境放行条件。本轮只用本地测试源，不启用生产适配器。实现边界见 [S_01](../specs/jiuwenswarm/genesis_workbench/S_01_read_only_execution.md) 与 [S_02](../specs/jiuwenswarm/genesis_workbench/S_02_session_datasets.md)。

- ReadResult 标注数据集证据所能覆盖的范围。文件、普通页面与临时试算沿用自身限制。新增来源复用批存储、唯一键索引、确定性计算、文件核验和持久回执。关闭新入口只需撤下本地注册。首次登记及撤销都会改变对应应用和助理的会话绑定。
- 适配器绑定连接和工具声明、精确字段类型、键、范围和度量单位。范围先检查能否留作证据，再检验每行。快照源只接受显式等值约束。约定之外的区间、复合键、跨 MCP 对账及零行查询均不认定全量。
- 预览和核验均在确认前发现元数据。令牌与原文、目标及来源绑定。快照卡回传同一份 v2 清单。确认后由程序逐页读取，复核连接、权限和声明。达到限制且仍需读取或预判容量不足时终止，不把前缀统计交给用户。取消时中止等待并清理暂存，重新查询须重新确认。
- 本地 SDK 适配依赖 Jiuwen 客户端提供的原生 MCP 会话。通用工具卡及渲染文本会丢失输出声明或结构化内容。正式读取缺少原生会话即阻断。SDK 升级时必须重跑本地 stdio 验收。4 MiB 限制发生在 SDK 返回后，不能用作传输层内存隔离保证。

## 验收证据

先写回归，首次定向运行有 25 项失败，覆盖旧预览误收错误或未结束响应、尚未接入的快照适配器。后续反例复现了筛选回显正确但明细越界、精确小数被静默改型、超限未提前停止、筛选值无法安全记录等问题。

- 同一组脱敏记录经本地 MCP stdio 两页、模拟浏览器采集桥和 CSV 导入，逐键核对数量、单位和区域。接口与 MCP 均通过 HTTP/SSE 确认、计算与交付，回读 Word 和 Excel 中的合计 10，回执单位 kg。CSV 可复算，保留 FILE_SCOPE_ONLY。模型使用受控提案，另有真实 Chromium 浏览器回归。
- 异常覆盖声明漂移、连接停用、服务报错、文本与结构化内容冲突、缺字段、重复键、错范围、快照变化、跳页、提前结束、截断、空页、改动交付项、重复请求、上限与撤权。10001 行验证跨批、等待时取消、暂存清理。前端覆盖中英文窄屏、确认前无读取、清单变动及上限提示。
- 仍需独立验证业务权限的实际覆盖、模型理解、生产安装包、真实系统与独立台账。服务端自洽却遗漏的数据不能靠同一响应证明完整。

## 复查和结果

按 review-fix-rereview 对本轮增量做三轮审查和复测。第一轮补齐原生工具声明、响应双重表示与连接撤销。第二轮将可记录范围和可预判限额检查前移，并区分单次读取与逐页核验按钮。第三轮校正普通试算的数值比较，0.10 与数值 0.1 可相等，与字符串不相等。正式快照仍采用登记的精确类型。最终沿原始意图、确认、授权、分页、暂存、发布、复算、交付、回执、历史和中断逐段复核。

- 隔离数据目录运行 uv run --no-sync python -B -m pytest --asyncio-mode=auto -o addopts="" -o log_cli=false -p no:cacheprovider tests/unit_tests/genesis_workbench tests/unit_tests/genesis_automation，435 项通过。普通小数修复后再用同一环境执行 test_workbench_execution_acceptance.py -k "p51 or task_mcp"，55 项通过，包含新增数值类型及空响应回归，两个集合重叠。
- 前端 node --test tests/workbench*.test.mjs 通过 79 项，npm run test:i18n-locales 通过 8 项。根目录 node --test tests/electron/workbench_views.test.cjs tests/electron/target_mcp_wrapper_policy.test.cjs 通过 37 项。
- 本次 F 与两份 S 的限定同步成功。全仓文档检查另受 F_20261209_1122_mcp-api-v2 缺少 design_note 阻断，未修改该资料。
