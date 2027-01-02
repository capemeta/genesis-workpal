---
title: astron-rpa 调研与 WorkPal 应用助理自动化优化建议
date: 2027-01-01
status: draft
author: caoshouling
author_email: 1046757614@qq.com
---

# astron-rpa 调研与 WorkPal 应用助理自动化优化建议

> **调研性质与研究草案，尚未评审、尚未实施。** 本文记录对开源项目 astron-rpa 的源码级调研结论，以及与 WorkPal 应用助理现有浏览器自动化 / 轻量 RPA 实现的客观对比和优化建议，供评审与拆分开发任务使用。
>
> **WorkPal 基线**：2027-01-01 工作区，Git HEAD `006b88e89`。实现现状以 [WorkPal 应用助理浏览器自动化与轻量 RPA 设计实现现状](./WorkPal应用助理浏览器自动化与轻量RPA设计实现现状_2027-01-01.md) 为准，本文不重复其源码走读，只引用与本调研直接相关的入口与边界。
>
> **参考仓**：`D:/Work/workspace/python/ai-coding-refererce/AI办公参考/浏览器自动化与RPA/astron-rpa`，基线 `21737748`（2026-12-16），**Apache-2.0**。本文只做只读源码阅读与**行为层借鉴**，不复制代码、不引入其运行时、服务或依赖。
>
> **与既有设计的关系**：[自动化流程与 RPA 能力升级方案](./应用助理自动化流程与RPA能力升级方案_2026-12-22.md) §3 已经把 astron-rpa 的 `similar.ts` 双点相似元素归纳列为借鉴对象，WorkPal 的 `induceSimilarLocator` 也已在源码头注释注明 "Astron-inspired"（[`workbench_automation_dom.cjs:5`](../../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs#L5)）；[Skyvern 调研](./开源项目-Skyvern调研与WorkPal应用助理自动化优化建议_2027-01-01.md)、[workflow-use 调研](./开源项目-workflow-use调研与WorkPal应用助理自动化优化建议_2027-01-01.md) 已覆盖分页形态扩展、自愈闭环、探索→草稿编译、抽取类型校验、迭代下载隔离等。本文**不重复**这些结论；与既有设计重合的建议只说明与哪份设计合并推进，并明确给出"哪些机制优秀但不适合 WorkPal"。若与既有设计、[S_01～S_05 契约](../../../.agents/agent-docs/specs/jiuwenswarm/genesis_workbench/)或评审结论冲突，以后者为准。

---

## 1. 结论摘要

1. **astron-rpa 是典型的"传统企业级 RPA 全家桶"**（讯飞星辰 RPA，桌面客户端 + Docker 服务端）：Vue 线性步骤设计器、300+ 原子组件、Java 多服务 + MySQL + Casdoor 的多租户/市场/审核/调度治理，以及"流程 JSON 编译为 Python 源码后由 `bdb` 执行"的引擎。它覆盖 Windows 桌面、Office COM、浏览器扩展、视觉/OCR/CUA 等全场景，但**浏览器自动化、定位严格性、分页正确性、数据抽取、写入安全这些 WorkPal 最关心的运行时质量，整体弱于 WorkPal**，不是可照搬的"更强的轻量 RPA"。
2. **它最值得看的不是执行引擎，而是两处"确实落地了的机制"**：
   - **表格合并单元格（rowspan/colspan）与多行合并表头的矩形展开**（[`tableDataFormatterProcure`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/astron-rpa/frontend/packages/browser-plugin/src/content/dataBatch.ts#L311)）：这是本次调研**唯一确认的实质性缺口**——WorkPal read 链（[`target_mcp_wrapper.cjs`](../../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs#L1395)）已有严格的 B11 网格展开，但 **v2.1 确定性表循环的 `scanTablePageDom` 尚未对齐**（全文无 `rowSpan`/`colSpan` 处理，列映射按子节点原始下标），政企遗留 JSP 合并表/合并单元格会静默错列，直接威胁"数据准确"。
   - **元素定位失败时的"断在哪一层"诊断**（[`watcher.ts`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/astron-rpa/frontend/packages/browser-plugin/src/content/watcher.ts#L18)）：astron 按 XPath/CSS 分段回放给出 `lastMatchedStep/notFoundStep`。WorkPal 定位模型是**多策略集合求交**而非路径链，不能直接照搬；等价物是"每个策略的命中计数与冲突点"回传，作为失败诊断/自愈展示的小改。
3. **astron 的"智能组件（Smart Component）"不是 WorkPal 需要的"自主学习"**：它是"选元素 + 自然语言 → LLM 生成一个带 docstring GUI 契约的 Python 函数 → 同进程 `import` 执行 → 报错堆栈回传修复 → 运行时 `pip install` 依赖"的**AI 代码生成组件**，不是"验证过的流程沉淀"，且无沙箱、模型名硬编码、靠正则解析中文 docstring 生成表单（[`web_auto_prompt.md`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/astron-rpa/backend/ai-service/app/prompts/smart/web_auto_prompt.md)、[`tools.py:505`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/astron-rpa/engine/servers/astronverse-scheduler/src/astronverse/scheduler/apis/connector/tools.py#L505)）。它与 WorkPal"非图灵完备 12 ops、能力分离、无特权 `transform.py`"的不变量正面冲突，**明确不借鉴**。
4. **astron 的"语义选择（Semantic Choice）"是受控模型步骤的优秀契约样板**：默认关闭、能力发现门控、strict `json_schema`、显式 `abstain`、无静默回退、错误进正常异常处理、未校准 `confidence=null`、凭据服务端保管（[`SEMANTIC_CHOICE.md`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/astron-rpa/docs/SEMANTIC_CHOICE.md)、[`decision.py`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/astron-rpa/backend/ai-service/app/services/decision.py)）。**设计优秀但不进 WorkPal v2.1 确定性流程**（与零模型 Runner、三值条件及 Skyvern 调研 P2 结论一致），只作为"未来探索层若做语义分类"的原则参照，不排期。
5. **已吸收 / 已被覆盖，不重复建设**：`similar.ts` 双点归纳已吸收并在 12-22 设计落点；非表格重复记录采集在 WorkPal read 链已有结构化实现 [`DomReadPlan.record_layout`](../../../jiuwenswarm/genesis_workbench/dom_read.py#L33)（`row` 或双 `samples`、`cardinality`、`check_receipt`），比 astron 的无结构"相似元素选择器"更严格；分页证明链、写入安全、自愈、探索沉淀等由 WorkPal 既有设计与 Skyvern/workflow-use 调研覆盖。
6. **明确不借鉴清单**（详见 §6.5）：流程编译成 Python 源码执行与表达式字符串拼接/`eval`；单路径 `xpath→css` 回退、多匹配静默取最上层、`onlyPosition` 位置放宽、坐标模拟点击进入写路径；`data_batch` 固定次数/固定 sleep/吞点击异常/列拼接无行键；`table_filter` 的 `eval`；AI 生成 Python 组件与运行时 `pip install`；企业多服务租户/市场/调度轮询；拖拽式设计器与断点调试 UI；CUA/OCR/第三方付费打码/图像模板匹配。
7. **净增量收敛为两件事 + 一项验收补充**：A-1 表循环合并单元格/多行表头与 read 链对齐（含"检测即阻断"的安全折中，可立即做）；A-2 定位失败按策略命中诊断（小改）；A-4 把非表格 `RecordLayout` 纳入 Skyvern P0-1 `data.collect_paged` 验收范围。其余均不采纳或仅作参照。**本文不改变任何运行时契约**；涉及 ABI/失败码/草稿兼容的事项需先评审。

---

## 2. 调研范围与基线

| 项 | 说明 |
|---|---|
| 参考仓 | `ai-coding-refererce/AI办公参考/浏览器自动化与RPA/astron-rpa`，commit `21737748`（2026-12-16） |
| 许可证 | Apache-2.0（`LICENSE`）；仅作只读行为借鉴，不复制源码、不引入依赖/镜像/服务 |
| 规模 | 约 2419 个源码文件（`.py/.ts/.vue/.java`，`find` 粗计）；`engine/components/` 26 个组件包；`engine/shared/` 7 个共享库；`engine/servers/` 6 个服务端进程；`backend/` 3 个 Java 服务 + 2 个 Python 服务；`frontend/packages/` 7 个包 |
| 技术栈 | 客户端：Electron + Vue 3 + TypeScript + Python 3.13（RPA 引擎）+ Chrome MV3 扩展；服务端：Java Spring Boot + MySQL + Redis + Casdoor + OpenResty + Python FastAPI；Windows 优先 |
| 文献与边界 | 本文基于子目录级源码走读与测试文件盘点，未做端到端实测，未部署其 Docker 服务端；行号基于上述基线，漂移时按符号检索 |
| WorkPal 基线 | 2027-01-01 工作区，HEAD `006b88e89`；三链（v2.1 解释器 / `wb-*` 技能 / AI 探索）、12 ops、`RowLedger`、`WriteContract`、heal 协议、`RecordLayout` 等均按现状文档与源码核对 |

---

## 3. astron-rpa 全面分析

以下路径均相对 astron-rpa 仓库根；为便于阅读，子调研整理时的别名如下（首次出现给出完整路径，后续用别名）：`BR`=`engine/components/astronverse-browser/src/astronverse/browser/`、`PL`=`frontend/packages/browser-plugin/src/`、`EX`=`engine/servers/astronverse-executor/src/astronverse/executor/`、`AL`=`engine/shared/astronverse-actionlib/src/astronverse/actionlib/`、`WL`=`engine/shared/astronverse-workflowlib/src/astronverse/workflowlib/`、`SC`=`engine/servers/astronverse-scheduler/src/astronverse/scheduler/`、`WA`=`frontend/packages/web-app/src/`。

### 3.1 定位、仓库结构与技术栈

astron-rpa 的产品叙事是"首个完整开源的企业级 RPA 桌面应用"：可视化低代码设计器 + 多端自动化（浏览器、桌面软件、Office/Excel、数据库、邮件、网络、AI）+ 企业级中心（团队市场、调度、终端监控、租户权限），并支持与 Astron Agent 双向调用、API/MCP 触发（`README.zh.md:32-39`）。

| 目录 | 职责 | 关键入口 |
|---|---|---|
| `engine/components/` | 26 个原子组件包：browser/control/dataprocess/datatable/excel/word/pdf/database/email/network/input/software/window/winelement/system/dialog/script/smart/ai/cua/vision/verifycode/encrypt/report/enterprise/openapi | 各包 `*/*.py`、`meta.py`、`config.yaml`、`locale/` |
| `engine/shared/` | `astronverse-actionlib`（原子注册/参数元数据/类型/风险契约）、`baseline`（日志/基础）、`browser-plugin`（插件发布物）、`locator`（UIA/MSAA/WEB 定位）、`workflowlib`（条件/参数/打印）、`websocket-*` | `AL/atomic.py`、`AL/managed_risk.py`、`WL/params.py` |
| `engine/servers/` | `executor`（流程执行与调试）、`scheduler`（客户端调度/网关/执行管理）、`trigger`（定时/文件/热键/邮件）、`picker`（元素拾取服务）、`browser-bridge`（插件 WS 桥）、`vision-picker`（图像拾取） | `EX/start.py`、`SC/core/executor/`、`SC/apis/connector/` |
| `backend/robot-service` | Java 核心业务：流程 JSON、版本/发布/回滚、市场/审核、调度、任务分发、执行记录 | `c_process`、`RobotVersionServiceImpl`、`DispatchTaskController` |
| `backend/{resource-service,rpa-auth}` | 资源/文件、认证权限（Casdoor + 租户/角色/数据权限） | `rpa-auth/core/controller/*` |
| `backend/ai-service` | Python AI：`/smart/chat`（生成 Python 组件）、`/v1/decision/choice`（语义选择）、`/ocr`、`/jfbym`（打码）、`/cua/chat` | `routers/`、`services/`、`prompts/smart/` |
| `backend/openapi-service` | 企业外部 API/MCP 与执行管理（幂等、租约、取消、unknown） | `EXECUTION_MANAGEMENT.md`、`app/services/execution_routing.py` |
| `frontend/packages/web-app` | Vue 3 设计器与运行控制台 | `WA/views/Arrange/`、`WA/stores/useRunningStore.ts` |
| `frontend/packages/electron-app` | 桌面壳：解压 Python 核心、拉起 `astronverse.scheduler`、更新 | `electron-app/src/main/server.ts:37-115` |
| `frontend/packages/browser-plugin` | Chrome MV3 扩展（见 §3.5） | `PL/content/`、`PL/background/` |

### 3.2 总体架构与执行链路

```text
Vue 3 设计器（线性步骤表 + 缩进起止哨兵 + 参数表单；无画布 DAG）
    │ REST（经本地网关 127.0.0.1:GATEWAY_PORT=13159，默认 13159）
    ▼
Java robot-service（MySQL：c_process 整段 JSON、c_element、版本快照、市场、调度）
    ▲
    │ 终端主动轮询 │ 终端主动轮询 /dispatch-task/poll-task-update（不是服务端 WS 下发）
    │
客户端 scheduler（astronverse-trigger：APScheduler 定时/文件/热键/邮件 + 本地 deque 队列）
    │ spawn python -m astronverse.executor
    ▼
executor：流程 JSON → 词法/语法解析(AST) → 生成 Python 源码(main.py/processN.py/moduleN.py/smartN.py)
    │ 自定义 bdb.Bdb 运行 + 断点/单步经 WS 控制
    ▼
原子组件（@atomicMg.atomic）：browser / system / office / excel / datatable / database / network / email ...
    ├─ browser：browser_bridge（本地 WS 9082 + HTTP 网关 13159）──► Chrome MV3 扩展（ISOLATED content script）
    ├─ system/window/input：UIA / MSAA / Win32 / pyautogui 坐标键鼠
    ├─ smart/script：同进程 import 执行 AI 生成/用户 Python 模块
    └─ ai/ocr/jfbym/cua：经本地网关调 ai-service → 外部模型/付费服务
    │
    ▼
结果写回 robot-service（robot_execute_record / 调度器 SQLite managed 收据 / 本地日志与录屏）
```

关键观察：

- **前后端强耦合、客户端工具链 Windows 优先**：设计器、拾取、执行都依赖本地网关与本地 Python 引擎；脱离服务端（MySQL/Casdoor）无法完整运行（`AGENTS.md`、`docker/`）。与 WorkPal"个人桌面本地优先 + 单一 Python 后端 + 平台按需鉴权"是两种产品形态。
- **浏览器自动化走"Chrome 扩展 + 本地桥 + 按需 CDP"**，而 WorkPal 确定性执行是 Electron 宿主 `WebContentsView` 的 isolated world DOM 函数（不经 Playwright 与扩展）；两种架构不可互换，只对机制做对照。

### 3.3 工作流模型、执行引擎与可靠性边界

**文档模型（扁平节点列表 + 起止哨兵）**

- 流程体整段存 `c_process.process_content` mediumtext（`docker/volumes/mysql/schema.sql:457-474`），元素存 `c_element.element_data`（`:343-372`）；接口 `/api/robot/process/process-json` 返回节点行数组，与 `/core/meta/list` 的原子元数据在前端合并（`EX/flow/storage.py:204-269`）。每个节点形如 `{key: "Code.If"/"ForStep"/..., src, inputList, outputList, disabled, breakpoint, advanced, exception, ...}`（`WA/corobot/type.ts:22-36`）。
- 嵌套/分支用**成对起止哨兵节点**表达：`Code.If/IfEnd`、`ForStep/ForEnd`、`While/ForEnd`、`Try/Catch/Finally`、`Group/GroupEnd`（`EX/flow/syntax/token.py:7-50`、`engine/components/astronverse-control/src/astronverse/control/control.py:24-217`）。前端 `ast/` 只负责算 `level` 层级与父子树，不是可执行 AST（`WA/ast/IncrementalASTParser.ts:16-98`、`WA/ast/ASTNode.ts:134-141`）。
- **主流程/子流程/模块**：`process_list` 中 category=process 生成 `processN.py`，主流程 `main.py`；用户 Python 脚本为 `moduleN.py`；智能组件 `smartN.py`；外部组件 `c{id}`（`EX/flow/flow.py:71-182,249-271`）。
- **变量与参数**：`variName/varType/varValue/varDirection(0 入参/1 出参)`；生成的 `def main(args)` 按 `args.get("x", 默认值)` 读、`finally` 写回（`EX/flow/syntax/ast.py:53-80`、`EX/run_params.py:5-26`）。参数值是**分段数组** `[{type: python|var|p_var|g_var|str|other|element, value/data}]`，由 `_param_to_eval` 拼成 Python 源串再执行；全局变量通过 AST 重写为 `gv["x"]`；复杂参数（元素）在运行期由 `ComplexParamParser` 内省调用栈 `main` 帧 locals 求值（`EX/flow/params.py:10-18,89-222`、`WL/params.py:26-68,76-217`）。`_inject_params_to_module` 未被调用，是死代码（`EX/flow/flow.py:273-356`）。
- 类型系统 `AL/types.py:16-417` 提供 `__validate__` 与 `Int/Float/Bool/Str/List/Dict/PATH/Date/Pick/Password/Ciphertext` 等；`TypesManager` 注册快捷类型（`AL/types_manager.py:9-111`）。

**执行、调试与错误处理**

- **不是逐节点解释器**：流程先编译为 Python 源码（`.py` + `.map` 行映射 + `package.json`），再用自定义 `bdb.Bdb` 运行（`EX/start.py:23-48,100-106`、`EX/flow/flow.py:126-131,197-205`、`EX/debug/bdb.py:117-167`）。
- **调试**：流程 JSON 的 `breakpoint` 写入 `package.json` 并映射为 Python 行断点；WS 事件 `close/add_break/clear_break/continue/next`；`user_line` 把 Python 行映射回流程行并推送 `gv+locals` 快照，靠 `Event.wait()` 阻塞；只有 next/continue/强制停止，**无 step-in、不能改变量**（`EX/debug/debug.py:120-151`、`EX/debug/bdb.py:102-115,169-238`、`EX/debug/apis/apis.py:11-54`）。
- **无工作流级检查点/断点续跑/事务/并发**：只持久化生成代码、`.map`、断点、报告日志 `logs/report/{project}/{exec_id}.txt`、managed 收据；执行单线程同步，`Script.process/module/component` 动态 import 子流程 `main`（`EX/debug/report.py:27-32`、`EX/external_values.py:24-43`、`engine/components/astronverse-script/src/astronverse/script/script.py:12-84,128-231`）。
- **错误处理**：生成的 `main` 外层 `try/finally`；顶层异常在 `EX/start.py:238-259` 转 FAIL；节点高级选项 `__skip_err__(exit|skip|retry)` + `__retry_time__/__retry_interval__` 被展开为 `try/except` 或 `while` 重试（`EX/flow/syntax/ast.py:70-80,124-140,167-176,189-310`、`EX/error.py:44-151`）。问题：重试**不区分异常类型**、**固定间隔无退避**、**无幂等控制**；debug 模式禁用重试；`skip` 分支有输出变量时可能留下未绑定变量。
- **Try 节点**：仅允许一个 Catch，编译为 `try/except Exception as e/finally`，异常对象不暴露给流程变量（`EX/flow/syntax/parser.py:194-211`、`EX/flow/syntax/ast.py:544-582`）。
- **循环**：`ForStep/ForList/ForDict` 编译为 `range/enumerate/dict.items`；`Excel.loop_excel_content`、`DataTable.loop_data_table` 等特殊循环原子编译为 `for ... in atomic(...)`；`While` 编译为 `while consequence(...)`；break/continue 仅 parser 计数校验（`EX/flow/syntax/ast.py:411-444,585-675`、`WL/consequence.py:38-121`）。
- 诊断：`python_base_error` 把 Python 异常消息中文化（`EX/error.py:44-151`）；录屏 mp4（`EX/debug/recording.py:19-234`）。

**managed 执行契约（2026 年新增，强于纯进程内状态，但不是沙箱）**

- 由 CLI 开关 `--managed_execution/--managed_risk/--managed_receipt` 启用（`EX/start.py:137-142,176-228`）。
- **`managed_risk`**（`AL/managed_risk.py:1-180`，文件头自述 "this is an execution contract and audit mechanism, not a sandbox for untrusted code"）：加载契约 `{operations{op:{risk, argumentHashes}}, maxOperations, codeHashes, approval}`；每次原子调用校验操作白名单、**参数 SHA256 摘要白名单**、调用次数上限；命中/拒绝追加 `.audit.jsonl` 并 `fsync`，写审计失败即 fail-closed（`RISK_AUDIT_FAILED`）；`check_code/import_reviewed_module` 先校验脚本源码哈希再执行已审字节（`AL/atomic.py:118-123,176-179`）。
- **`managed_office`**：managed 文件执行通过 `DispatchEx` 起私有 Office 实例，校验为空实例且 PID 为新进程，禁用宏（`AutomationSecurity=3`），写 `office-{pid}.json` 归属文件并 `atexit` 退出（`AL/managed_office.py:9-84`）。
- **任务级持久收据**：`ManagedExecution` 以 SQLite 记 `runs(owner, id, fingerprint, receipt)`，**收据不可变终态、unknown 永不重放**、CAS 更新、按 `pid + process_create_time` 识别进程复用；崩溃后未终态收据标 `unknown`（`SC/core/executor/managed_execution.py:55-210`）。
- **openapi-service 外部执行管理**：`idempotencyKey`、`executionTimeout`、`NEW→SENT` 原子认领、30s 超时/租约、`unknown` 状态、跨副本 Redis lease（`backend/openapi-service/EXECUTION_MANAGEMENT.md`、`app/services/execution_routing.py:17-18`）。

**评价**：这套引擎的表达力接近"Python 代码生成器"，条件/循环/子流程/异常都完整，但代价是**任意 Python 执行、字符串拼接表达式、多处 `eval`**（`EX/run_params.py:25`、`script.py:60`、`WL/params.py:179-217`、`datatable`/`table_filter` 亦有 `eval`），且缺少 WorkPal 式的"定义指纹 + 运行前准入 + 逐行账本 + 未知不重派"。WorkPal 的 12 ops 非图灵完备 JSON 解释器在"稳定执行 + 写安全 + 可审计"目标下是更合适的选择，**不应向代码生成演进**。

### 3.4 组件体系与参数元数据

- `@atomicMg.atomic("Group", inputList=[atomicMg.param(...)], outputList=[...])` 把 `AtomicMeta` 以 `key="group.func"` 注册到 `atomic_dict`；wrapper 标记 `__tag_key__="atomic"` 并转 `atomic_run`（`AL/atomic.py:88-104,289-315,317-426`）。
- `atomic_run` 无 `__info__` 时直接调用；有 `__info__=[flow_line, process_id]` 时先上报 START，经 `ParamModel` 按签名注解转换/校验，再执行 `__delay_before__/__delay_after__/__res_print__` 并上报 RES（`AL/atomic.py:113-195`、`AL/utils.py:128-234`）。
- 参数元数据 `AtomicParamMeta`：30+ `formType` 控件、`options`、`dynamics`（前端 JS 表达式控制显隐/下拉，如 `$this.simulate_flag.value == true` 控制 `assistive_key` 显示）、`limitLength`、`level`（`AL/__init__.py:6-200`、`AL/atomic.py:197-244`、`BR/browser_element.py:134-164`）。
- `meta.py` + `config.yaml`（path/sort/hidden/title）合成 `meta.json` / `tree.json`，按 locale 输出（`engine/README.zh.md`、`AL/tree.py:187-312`）；前端 `constants/atom.ts:4-38` 共 38 种 formType，字段级 i18n (`WA/plugins/i18next.ts:15-44`)。
- 评价：组件目录 → 设计器表单/树/i18n/联动是它的工程亮点，但这是"300+ 通用低代码组件"路线的产物；WorkPal 刻意收窄为 12 个白名单 op + 录制/修订，不需要引入这套元数据驱动体系（与 workflow-use 调研 W-4 同结论）。

### 3.5 浏览器自动化与元素定位

**通信与扩展架构**

- Python 原子 → `POST http://127.0.0.1:{GATEWAY_PORT}/browser_connector/browser/transition`（`{browser_type,data,key}`，同步等 WS 回包，错误码 5001~5004；`BR/browser.py:44-102`、`engine/servers/astronverse-browser-bridge/src/astronverse/browser_bridge/apis/browser/v1/browser.py:13-60`）。
- 扩展经本地 WS `ws://127.0.0.1:9082/ws?token=btoa(agent)` 连接，服务端连上后热注入 `backgroundInject.js`/`contentInject.js`；`background.ts:70-80` 按 `key` 分发（`browser-bridge/apis/ws_route.py:67-105`、`PL/background/backgroundInject.ts:742-785`）。
- 扩展权限 `debugger/tabs/webNavigation/cookies/scripting/nativeMessaging`；content script `all_frames:true, run_at:document_start, world:ISOLATED`（`frontend/packages/browser-plugin/manifest.ts:42-66`）。
- 等待加载：轮询 `activeTab.status==='complete'`，0.3s 一次（`BR/browser_software.py:377-398`）；切换标签按 url/title/id（`PL/background/tab.ts:295-315`）。

**元素模型与定位运行时**

- `ElementInfo{xpath, cssSelector, pathDirs:[{tag, attrs:[{name,value,checked,type}]}], shadowRoot, checkType:'visualization'|'customization', matchTypes:['onlyPosition'|'scrollPosition'], iframeXpath, iframePathDirs, rect, ...}`（`PL/types/index.d.ts:37-115`、`PL/content/contentInject.ts:80-102`）。
- `getElementDirectory` 对每层生成属性勾选集，`type` 0=等值、1=contains、2=正则；`rebuildDirectory` 在**拾取当时**尝试取消 index/class 的勾选并重新查询，若仍唯一命中原元素则保持取消（`PL/content/element.ts:459-558`）。这是"最小充分定位器"——但依赖当场文档验证。
- 运行时解析：shadowRoot→CSS；visualization→`directoryFindElement(pathDirs)`（生成 XPath 后再按 type=2 正则二次过滤）；customization→先 XPath，**仅一级回退** CSS（`PL/content/element.ts:931-945,587-640`）。
- 宽松模式：`onlyPosition` 把条件裁成仅 index/id（`PL/common/utils.ts:323-339`、`PL/content/element.ts:286-301,387-401`）；`scrollPosition` 最多下滚 20 次找元素（`PL/content/contentInject.ts:110-125`）；两者在拾取配置 UI 可勾选（`WA/views/Arrange/config/pick.ts:58-70`）。
- **歧义处理弱**：JS 点击/输入路径在多匹配时用 `elementFromPoint` 取最上层元素，不报错、不校验唯一（`PL/content/element.ts:993-1010`、`PL/content/contentInject.ts:656-679`）；只有"模拟人工"分支在 `rect()` 返回 list 时抛"定位不唯一"（`BR/browser_element.py:200-201`）。
- 等待元素：Python 循环 0.3s 调 `elementIsReady`（内容脚本能找到 && tab complete）直到超时（`BR/browser_element.py:86-132`、`PL/background/backgroundInject.ts:456-470`），无 MutationObserver。
- **断链诊断**：`elementChangeWatcher` 把 XPath/CSS 按段回放，返回 `found/lastMatchedNode/lastMatchedStep/notFoundStep/notFoundIndex`（`PL/content/watcher.ts:18-181`、`PL/content/contentInject.ts:127-141`），仅用于失败诊断，不用于重试。

**动作、相似元素与批量**

- 默认 `simulate_flag=false`：内容脚本派发**合成 DOM 事件**（mousedown/up/click/contextmenu/dblclick），输入用原生 value setter + input/change 触发 React/Vue（`PL/content/contentInject.ts:153-168,656-713`）；`simulate_flag=true` 走 locator 取屏幕 rect → `smooth_move` + `Mouse.click`/`Keyboard` 坐标操作（`BR/browser_element.py:183-218,340-385`、`engine/shared/astronverse-locator/src/astronverse/locator/core/web_locator.py:50-120`）。
- **相似元素是一等公民**：`similar.ts` 双点 `pathDirs` 合并（同 tag、相同属性保留、分歧的 `:nth-child`/class/id 剥离、text 清空；`PL/background/similar.ts:7-148`），拾取器 `SIMILAR`/`BATCH` 模式（`engine/servers/astronverse-picker/src/astronverse/picker/engines/web_picker.py:67-131`）；插件 `similarElement`/`simalarListBatch`/`tableDataBatch`/`getSimilarIterator`（`PL/background/backgroundInject.ts:391-435,482-593`）；Python 原子 `similar`/`loop_similar`（批量 20 个一取，支持 start/end/按属性取；`BR/browser_element.py:671-803`）。
- iframe：支持多层，`/$iframe$/` 路径 + `webNavigation.getAllFrames` 逐帧消息 + 坐标逐层累加；跨域用 `chrome.tabs.sendMessage(frameId)` 与 `postMessage('*')` 同步 iframeXpath/transform（`PL/background/iframe.ts:29-77,99-129,332-357`、`PL/content/iframe.ts:14-47`）。Shadow DOM 用 `$shadow$` 分段 + `queryDeepShadow`（`PL/content/element.ts:414-448`）。
- 其它：JS 注入要求 `function main` + `managed_risk.check_code`，Chromium 走 CDP `Runtime.evaluate`（`BR/browser_script.py:67-109`、`PL/background/tab.ts:153-198`）；原生 alert/confirm 用 UIA 读 Chrome 的 MessageBoxView 按按钮文本点（`BR/browser_dialog.py:14-61`、`BR/core/dialog.py:1-120`）；上传/下载用 win32 找 `#32770` 窗口写路径（硬编码中文按钮文本）（`BR/core/core_win.py:88-216`、`BR/browser_software.py:637-756`）；cookie 走 `chrome.cookies`；整页截图 CDP `captureScreenshot`（`PL/background/full_page_shot.ts:6-95,139-162`）。
- **未接线/未实现**：`network_monitor.ts`（CDP `Network` 域监听）代码存在但 `backgroundInject.ts` 未注册任何 network key、Python 无引用；`userScript.ts` 为 0 字节、manifest 的 `userScripts` 权限被注释；无验证码识别（仅 `slider_hover` 鼠标拖拽）；无新窗口/popup 句柄切换原子。

**明显弱点（需与 WorkPal 强项对照）**

1. 强依赖扩展安装与端口连通，且端口写法不一致（locator 硬编码 `9082`：`web_locator.py:77`；bridge 默认 `19082`：`browser-bridge/start.py:20`，config 为 `9082`）。
2. 定位是**单路径顺序回退**，非多策略求交；多匹配静默取最上层；无强策略冲突检测；动态属性仅靠启发式与当场验证。
3. 点击/输入默认合成事件（`isTrusted=false`），依赖真实交互的站点易失效；坐标点击需窗口前置、受缩放/分辨率影响。
4. 无写入安全台账、无确认票据、无业务回查；JS 仅粗粒度 `check_code`。
5. 分页只支持"点击翻页 + 固定 sleep"（见 §3.6）；网络/API 捕获仅存在未接入代码。

### 3.6 数据抓取、表格与数据处理

- **`data_batch`（网页数据抓取）**（`BR/browser_element.py:1408-1556`）：`for i in range(1, page_count + 1)` 固定次数翻页；翻页点击失败被 `except Exception: pass` 吞掉；之后 `time.sleep(page_interval)` 固定等待；插件 `tableDataBatch`/`simalarListBatch` 抓取（`BR/browser_element.py:1433-1482`）；多页合并 `page_values_merge` 只是按列 `+=`（`BR/utils/table_filter.py:549-572`），`table_json_merge_values` 按下标覆盖，**无行键去重、无页码/行集连续性证明、无总量核对**；输出 `head` / 导出 xlsx / 可选写 DataTable（`BR/browser_element.py:1519-1556`）。
- **表格解析**（插件）：`tableDataFormatterProcure` 用 `rowSpan`/`colSpan` 把表体展开为二维矩形数组，`getTableMaxTr` 按 colSpan 计最大列数，合并区域**重复填同一文本**，不足补 `''`（`PL/content/dataBatch.ts:255-355`）；`similarBatch` 按 text/src/href 抽相似元素列（`PL/content/dataBatch.ts:125-204`）；表头/列模式（`:358-500`）；拾取 `BATCH` 模式自动判表并组合 `tableData`/`tableColumnData`（`engine/servers/astronverse-picker/src/astronverse/picker/engines/web_picker.py:67-131`）。
- **表格过滤与清洗**：`DataFilter` 用 pandas 做列筛选/整表过滤（`== != > < contains startswith ... regular time_between` 等），支持中文日期解析；**通过拼接条件字符串再 `eval(filter_condition)` 执行**（`BR/utils/table_filter.py:116-231`），存在注入与脆弱性风险；另提供 trim/replace/prefix/suffix/formatTime/regular/ExtractNum 等列级处理（`:170-401`）。
- **内置数据表**：单个全局 xlsx（openpyxl），行号+字母列，写后落盘；16 个原子（读写/复制/删除/遍历/公式/查找替换/筛选/导入导出），**无排序、去重、分组原子，筛选仅单条件**（`engine/components/astronverse-datatable/src/astronverse/datatable/datatable.py:43-68,1341`）。
- **dataprocess**：46 个原子（文本正则/拆合、列表 CRUD/排序/集合/去重、字典、日期、数学、JSON/强制类型转换），二元运算用 `eval`（`engine/components/astronverse-dataprocess/src/astronverse/dataprocess/list.py:276`、`math.py:133`）；**无分组、JSONPath、条件过滤**。
- 数据库/Excel：DB 组件 6 类 + execute/query 分离 + SQLite 只读（`engine/components/astronverse-database/src/astronverse/database/core_win.py:26-137`）；Excel 走 Office COM（独立组件，`excel/excel.py:37`）。

**评价**：广度足够但准确性/安全性契约薄弱。`data_batch` 与 `similar` 的"抓取"形态本身可作为"相似元素列表可批量采集"的产品化证明；多页合并与 `eval` 过滤是反面对照，直接印证 WorkPal 分页证明链与只读 SQL/数据集设计的价值。

### 3.7 视觉、桌面与 CUA（与 WorkPal 边界外，只作参考与反面对照）

- **视觉**：OpenCV 模板匹配（灰度、按屏幕比例缩放、`TM_CCOEFF_NORMED`，默认阈值 0.95、Canny 0.4），支持锚点 ROI 与全局兜底，无多尺度/旋转；等待点击以 0.1–0.5s 重试（`engine/components/astronverse-vision/src/astronverse/vision/cv_match.py:82-234`、`cv.py:180`）。无本地 OCR，OCR 转讯飞云 OpenAPI；验证码仅浏览器侧调本机 `jfbym` 网关（滑块 22222、点选 30332），依赖第三方付费（`engine/components/astronverse-verifycode/src/astronverse/verifycode/__init__.py:6`、`backend/ai-service/app/utils/jfbym.py:21-42`）。
- **CUA（computer use）**：客户端循环"截图 → 本机 `/cua/chat` → 外部视觉 LLM（`doubao-seed-1-8-251228`，temperature 0）→ 解析 `<point>x y</point>` 动作 → `pyautogui` 执行"，动作含点击/输入/拖拽/热键/等待/finished，`max_steps` 默认 20（`engine/components/astronverse-cua/src/astronverse/cua/computer_use.py:341-520`、`backend/ai-service/app/routers/computer_use.py:16-45`）。
- **桌面**：UIA + MSAA + Win32，元素/窗口/UI 树/键鼠/软件控制（`engine/shared/astronverse-locator/src/astronverse/locator/core/msaa_locator.py:1`、`engine/components/astronverse-winelement/src/astronverse/winelement/winele.py:33`、`window/core_win.py:14`、`input/gui_key.py:62`）；HTTP 组件封装 9 种方法无统一重试鉴权；SMTP/IMAP 邮件；Dialog 普通走 WS、托管仅 4 类 tkinter 表单（`engine/components/astronverse-network/src/astronverse/network/network.py:82`、`dialog/managed.py:22-114`）。
- **结论**：全部在 WorkPal 的边界之外。视觉模板匹配/坐标操作/第三方打码/CUA 外部模型与 WorkPal"无坐标、无视觉、能力分离、凭据零出站、可审计"的定位冲突，**不借鉴**。

### 3.8 流程设计器与调试体验

- **形态**：虚拟滚动**线性步骤表** + 左侧缩进竖线（按 `item.level`）+ 右侧参数表单 + 底部日志/变量面板；无画布 DAG 库，`package.json` 只有 `vuedraggable/sortablejs`（`WA/views/Arrange/components/flow/FlowList.vue:105-120`、`ItemContent.vue:79-83,135,151-155`、`WA/views/Arrange/components/atomForm/hooks/useBaseConfig.ts:20-58`、`WA/constants/atom.ts:4-38`）。
- **编辑体验**：命令式撤销/重做栈 `insert/delete/update/move`、**限 50 步**且每次参数键入即入栈无合并（`WA/corobot/legacy/UndoManager.ts:21-73`、`WA/stores/useFlowStore.ts:114-145`）；复制/剪切/粘贴（重生成 id 与变量名）、编组 Ctrl+G、右键菜单（从此处运行/调试/启停/复制/编组/删除）（`WA/views/Arrange/utils/contextMenu.ts:18-100`、`generatePasteData.ts:8-70`、`useFlow.ts:101-113,222-266`）；变量面板与变量树插入；子流程/模块（模块即 Monaco Python 编辑器）；防抖 5s 自动保存；**未发现流程 JSON 导入/导出**（`WA/stores/useProjectDocStore.ts:45-49`）。
- **调试**：`startExecutor` 取 WS 地址后连接，日志/调试经 WS 推送；单步/继续/断点 `channel:'flow', key: next/continue/add_break`；断点自动滚动高亮、运行中禁存禁撤销；**从选中行运行**（限 level=1）、区间运行（`line/end_line`）；底部日志表带行号点击跳转、调试时追加变量表（`WA/stores/useRunningStore.ts:240-348`、`WA/views/Arrange/components/flow/hooks/useRunDebug.ts:12-19`、`WA/components/RunLog/index.vue:40-97,125-153`、`DebugLog.vue:14-48`、`contextMenu.ts:19-26`、`useFlow.ts:267-293`）；**未发现每步截图查看面板**。
- `ast/` 仅增量层级解析；`worker/` 只做元素引用扫描（元素重命名/删除时批量改 inputList）；`corobot/` 是数据层"工程即文档"（Actor+Emitter，`crdt/YProjectDocument.ts` 只有 TODO），**与 AI 无关**。
- **AI 落地只有两处**：① SmartComponent 对话生成 Python 组件（SSE + `codeToMeta` + 版本管理 + 可视化/代码双模式预览与测试运行，见 §3.9）；② 参数类型 `AIWorkFlow` 选 AI 工作流。另有多聊 SSE 与语义能力探测接口；**未发现自然语言生成整条流程或智能推荐组件**（`WA/components/SmartComponent/`、`WA/views/Arrange/components/atomForm/`）。

**对 WorkPal 的参考价值有限**：WorkPal 是"录制/修订 + 预检 + 运行/账本/自愈/历史"的修订式工作台（`TeachingPanel`、`TaskMaintenance`），不是拖拽 IDE；`single_step_id`、预检、回执投影已覆盖"运行—定位"；astron 的 50 步撤销、逐键入栈、5s 自动保存、断点调试协议都与 WorkPal 的 CAS 修订 + 审批模型不相容。**不借鉴设计器与调试器**。

### 3.9 AI 能力：Smart Component、Semantic Choice、CUA/OCR

**（1）Smart Component：AI 生成"可编排的 Python 组件"**

- 入口：`POST /smart/chat[/stream]`（`backend/ai-service/app/routers/smart_component.py:78-105`），**模型硬编码** `maas/deepseek-v3.2`、temperature 0.15。
- 提示词 [`web_auto_prompt.md`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/astron-rpa/backend/ai-service/app/prompts/smart/web_auto_prompt.md#L15)：向模型暴露内置 `smart` 库 API（`WebBrowser`/`WebElement` 的 `click/input/get_text/wait_element_exist/...`，`:15-226`），要求输出单个顶层 Python 函数，docstring 必须按约定写 `title/description/inputs/outputs` 与 GUI 类型标记（`(str-textbox)`、`(str-select)`、`(list-select)`、`(bool-checkbox)`、`(str-file)`、`(str-folder)`，`:277-337`），并给出元素 ID/XPath/截图/outerHTML 作为上下文。
- 落库与执行：前端正则抽取 ` ```smart_code ` 块（`WA/components/SmartComponent/config/constants.ts:5-6`），scheduler `/smart/code-to-meta` **用正则解析 docstring** 生成 `inputList/outputList` 表单元数据（`SC/apis/connector/tools.py:505-640`，中文书名号 `「」` 契约极脆弱）；从 `# pip install` 注释提取包名，前端检查缺失并经 SSE 触发本机 `pip install --mirror` 安装（`WA/components/SmartComponent/hooks/usePackageCheck.ts`）；内容存 `c_smart_version.content`（按 `robot_id + robot_version` 快照，`schema.sql:510-527`）；执行时 executor 生成 `smartN.py`，`Smart.run_code` 同进程 `import` 后调用 `main`（`EX/flow/flow.py:171-181`、`engine/components/astronverse-smart/src/astronverse/smart/smart.py:14-31,77-116`）。
- 修复闭环：请求带 `needFix + traceback + currentCode` 让模型重写（`smart_component.py:57-64`），属于"运行报错回传改代码"，不是"经验沉淀/验证发布"。
- 安全：**无沙箱**，生成代码与引擎同权限执行；`managed_risk` 只是托管审批路径的哈希白名单契约（自述非沙箱），且默认路径未启用（`AL/managed_risk.py:1-5`、`EX/config.py:6-57` 未声明相关字段）。

**（2）Semantic Choice：受控语义分类步骤**

- `/v1/decision/choice`：输入 `instruction + text + 1..254 个 {id,label}`，输出 `{status: matched|abstain, selected_id, confidence}`；provider 可选 OpenAI 兼容（要求 `response_format.type=json_schema`，否则明确失败，无自由文本回退、不换 provider、不重复付费调用）或 typesafe.ai JEV；**默认关闭**（`backend/ai-service/app/config.py:33`），经能力发现接口 `/v1/decision/capabilities` 门控；上游错误不透传正文、超时 504、无效输入 422、积分在推理后扣、provider 失败不扣费（`backend/ai-service/app/services/decision.py:18-180`、`docs/SEMANTIC_CHOICE.md`）。
- 约束：`confidence` 对 OpenAI 兼容 provider **一律返回 null**（模型自评不算校准置信度）；错误传播到流程正常异常处理，**不把失败静默转为 abstain**；网关校验身份、凭据服务端保管；不可用时组件树隐藏该节点，但**已保存流程仍可打开并给出警告**。
- 引擎原子 `SemanticAI.choose` 做严格入参/出参校验并调本地网关（`engine/components/astronverse-ai/src/astronverse/ai/semantic.py:12-69`）。

**（3）CUA / OCR / 打码**：见 §3.7；均为外部模型/付费服务薄封装，且模型名多处硬编码。

**评价**：Smart Component 是"AI 写代码组件"而不是 WorkPal 需要的"成功探索 → 验证 → 可复用资产"；其依赖安装、同进程执行、正则契约都与 WorkPal 的安全与确定性红线冲突。Semantic Choice 的契约设计非常克制、值得作为"若未来允许受控模型步骤"的唯一参照样式，但**与 WorkPal 现行 v2.1 Runner 模型预算为 0 的决策冲突**，本期不进确定性流程。

### 3.10 企业级后端、调度与治理

- **存储**：流程整段 `c_process.process_content`（`schema.sql:457-474`）；`robot_design` 设计态（`transform_status: editing/published/shared/locked`，`:1044-1065`）、`robot_execute` 运行态、`robot_version`（含 `param_detail`，`:1125-1148`）；`app_application` 上架/使用审核（pending/approved/rejected/canceled、密级 red/green/yellow、`allowed_dept`、`expire_time`，`:70-96`、`:98-107`）；团队市场 `app_market*`（owner/admin/acquirer/author，`:110-263`）；`schedule_task`/`schedule_task_robot`/`trigger_task`（cron、queue、多对多、`param_json`；类型 schedule/mail/file/hotKey；`:1185,:1254,:1602`）；`dispatch_task`（失败处理 `exceptional(retry_stop|jump)` + `retry_num`、超时、排队、录屏、虚拟桌面；`:726-749`）。
- **版本生命周期**：发布 `/robot-version/publish`、启用 `enable-version`、回滚 `recover-version` 真实可用（`backend/robot-service/src/main/java/com/iflytek/rpa/robot/controller/RobotVersionController.java:49,85,97`、`service/impl/RobotVersionServiceImpl.java:156+,530-580`）。
- **调度与分发**：客户端 `astronverse-trigger` 用 APScheduler 建本地任务（`engine/servers/astronverse-trigger/src/astronverse/trigger/trigger.py:22-170`）+ 本地 deque 队列（去重、max_wait、过期丢弃、重试；`trigger/core/queue_manager.py:46-125`）；手动任务从 Redis list pop；**终端主动轮询 REST** `/dispatch-task/poll-task-update`（`DispatchTaskController.java:33,45`），**无服务端分布式队列/租约**；并发靠客户端本机 `ExecutorManager` 锁（`SC/core/executor/executor.py:254-262`）。
- **权限/租户**：全表带 `tenant_id`；`rpa-auth` 管角色/数据权限/部门/租户；`audit_record`、`user_entitlement`。
- **openapi-service**：WS 握手 header `user_id` 绑定，帧 `BaseMsg{channel,key,uuid,send_uuid,event_id,need_reply,data}`，`channel="execution",key="control",protocol=1` 承载 run/stop/cancel；另有 MCP 工具与 API Key（`backend/openapi-service/app/services/websocket_manager.py:32-56`、`EXECUTION_MANAGEMENT.md`）。

**评价**：企业治理闭环完整（版本回滚、市场审核、租户权限、触发器、录屏、执行留痕），但需要 Java 多服务 + MySQL + Redis + Casdoor + OpenResty，且**无导出包、无数据集/SQL/对账/报告类个人工作台能力**。WorkPal 桌面本地优先、已有草稿修订链与分发治理设计（12-19 文档），不引入这套重型服务。

### 3.11 强项

1. **组件广度与元数据驱动设计器**：26 个组件包、约 300 原子；`@atomicMg.atomic` + `formType`/`dynamics`/`tree.json`/字段级 i18n 能把组件目录直接变设计器表单与联动（`AL/atomic.py:88-244`、`AL/tree.py:187-312`）。
2. **企业生命周期闭环**：版本快照/发布/启用/回滚、审核与团队市场、租户/角色/部门权限、定时/文件/热键/邮件触发、执行记录与录屏真实落地（`schema.sql`、`RobotVersionServiceImpl`）。
3. **近期补齐的几类工程契约**：`managed_risk` 操作/参数哈希白名单 + fsync 审计；`managed_office` 私有实例禁宏；任务级 SQLite 收据（终态不可变、unknown 永不重放、CAS、`pid+create_time` 进程身份）；openapi 执行管理（幂等键/超时/取消/租约）；Semantic Choice 严格契约。
4. **浏览器可达性广**：真实用户浏览器 + 扩展，多层 iframe 跨域坐标累加、Shadow DOM、原生弹窗/文件窗 UIA+Win32 补齐、表格+相似元素批量抓取、完整拾取-编辑-调试-运行链路。
5. **调试与运行定位**：断点映射回流程行、单步/继续、从选中行/区间运行、日志行号点击跳转、变量表。
6. **桌面与 Office 能力**（UIA/MSAA、Excel/Word COM、PDF、邮箱、数据库）真实覆盖——虽非 WorkPal 范围。

### 3.12 弱项与风险（附证据）

1. **执行架构与表达式安全**：流程编译为 Python 源码 + `bdb` 执行；参数经字符串拼接成 Python 源串求值，多处 `eval`（`EX/flow/params.py:89-222`、`EX/run_params.py:25`、`script.py:60`、`WL/params.py:179-217`、`table_filter.py:195-216`、`dataprocess/math.py:133`）；`skip` 可能留未绑定变量；无检查点/续跑/并发/取消（仅 managed 调度器杀进程）；重试不区分异常、固定间隔、无幂等；debug 模式禁用重试。
2. **定位严格性不足**：单 XPath→CSS 一级回退；多匹配静默取最上层；`onlyPosition` 位置放宽；无强策略冲突判定；默认合成事件 `isTrusted=false`；坐标点击依赖前台窗口与缩放；端口硬编码不一致（`web_locator.py:77` vs `browser-bridge/start.py:20`）。
3. **分页与表格正确性弱**：`data_batch` 固定 `page_count` + 固定 `sleep` + 吞点击异常 + 列拼接无行键去重/无连续性证明；`DataFilter` 用 `eval`；DataTable 无排序/去重/分组。
4. **AI 薄且风险高**：模型名多处硬编码（`deepseek-v3.2`、`doubao-seed-1-8-251228`）；AI 生成代码同权限执行 + 运行时 `pip install`；中文 docstring 正则作为 GUI 契约；无通用 ReAct 探索 Agent；CUA/OCR/打码依赖外部付费服务且固定模型。
5. **部署重、平台侧重**：Java 多服务 + MySQL + Redis + Casdoor + OpenResty；Windows 客户端优先；无离线单机完整形态（服务端不可缺）。
6. **个人工作台能力缺位**：无数据集/只读 SQL/对账/报告生成/多源协同；无探索→资产编译闭环与运行期漂移自愈（`managed` 仅是审批执行契约）。

---

## 4. 逐项对比：WorkPal vs astron-rpa

> 对照维度沿用现状文档 §8 的 13 项索引，并补充"已有借鉴溯源"。

| # | 维度 | WorkPal 现行（基线） | astron-rpa 现状（证据见 §3） | 结论 |
|---|---|---|---|---|
| 1 | 页面感知 / 快照 | 观测票据（bindingId/seq/queryGeneration/documentGeneration）、候选证据（role/name、hitTest、occlusion、forgedRef、shadowRoot）、视觉兜底截图、无坐标点击（`page_observation.py`、`workbench_element_evidence.cjs`、`target_mcp_wrapper.cjs`） | `ElementInfo` + `pathDirs` 属性勾选（type 0/1/2 正则）+ rect + 截图；`onlyPosition`/`scrollPosition` 宽松模式；无观察票据/代次（`PL/content/element.ts:497-558`、`PL/types/index.d.ts:37-115`） | **WorkPal 强**（票据/抗伪造/严格性）；astron 的 `rebuildDirectory` 最小化依赖当场验证，不适用 WorkPal 离线编译 |
| 2 | 动作执行 / 定位 | 12 ops + `TargetLocator` 多策略**求交**、强策略冲突即 `conflict`、零命中策略跳过、遮挡/命中分类、受控输入事件、无 XPath/坐标回退（`automation_flow.py:126`、`workbench_element_evidence.cjs:574-679`、`workbench_automation_dom.cjs:663-695`） | 单路径 XPath→CSS 一级回退；多匹配静默取最上层；`onlyPosition` 位置放宽；默认合成事件（`isTrusted=false`）或坐标模拟；`similar.ts` 双点归纳（`PL/content/element.ts:931-945,993-1010`、`BR/browser_element.py:183-218`） | **WorkPal 强**（严谨度与安全性）；`similar.ts` 已吸收（`induceSimilarLocator`），"相似元素作为一等对象"的产品化值得在采集验收中对齐（见 A-4） |
| 3 | 等待 / 页面同步 | `browser.wait_for` 状态/超时；页切换靠页码+行键稳定；观测 POST 分页链；`queryGeneration/documentGeneration`（`automation_runner.py:370`、`workbench_observed_post.cjs`、`recipe_freshness.py:256`） | 0.3s 轮询 `elementIsReady`（元素存在 && tab complete）；无 MutationObserver；`watcher.ts` 仅失败诊断（`BR/browser_element.py:86-132`、`PL/content/watcher.ts:18-181`） | **WorkPal 强**；仅借"失败诊断"思想 → A-2 |
| 4 | 循环 / 条件 / 分页 | 三值 `flow.if`；`table.for_each_row` / `dataset.for_each` 仅顶层；分页仅 `next_button` 且从第 1 页起 + 证明链；无通用 while/变量赋值（`automation_flow.py:51,262`、`automation_runner.py:3780`） | 编译为 Python 的 if/for/while/Try + 节点级 `skip/retry`；子流程/模块；`data_batch` 固定 `page_count`/`sleep`/吞点击异常/列拼接无行键（`EX/flow/syntax/ast.py`、`BR/browser_element.py:1408-1556`、`table_filter.py:549-572`） | **表达力 astron 全（图灵完备）；正确性 WorkPal 强**。只借"分页形态/表网格"有限扩展（与 Skyvern P0-1 合并）；不学其循环与错误语义 |
| 5 | 数据抽取与准确性 | `FieldReading` 真值/gap 判别、精确 key 划分、`correlationId`、`required` 缺失即失败；严格 JSONL；数据集/SQL/对账在分析与报告链（`extraction_contract.py:48,261`） | 插件表格/相似元素批量抓取 + pandas 过滤/清洗（`eval` 条件）→ xlsx/DataTable；DataTable 为单 xlsx，无排序/去重/分组；dataprocess 46 原子无分组/JSONPath（`PL/content/dataBatch.ts:311-355`、`BR/utils/table_filter.py:116-231`、`datatable.py:43-68`） | **契约 WorkPal 强**；astron 的**合并单元格矩形展开**与"表格+相似列表双形态抓取"是真实可借鉴点 → A-1；类型/格式归一化由 Skyvern P0-3 覆盖，不重复 |
| 6 | 写入安全与恢复 | 两阶段 WAL `RowLedger`、未知永不重派、`WriteContract` 业务回查、一次性确认票据、试跑证据、字段读回协议、回执投影（`automation_runner.py:724,831`、`automation_safety.py:37,196`） | 无逐行账本/无确认票据/无业务回查；节点 retry 无幂等；只有 managed 路径的任务级 SQLite 收据（终态不可变/unknown 不重放）与 openapi 执行管理（`SC/core/executor/managed_execution.py:55-210`、`EXECUTION_MANAGEMENT.md`） | **WorkPal 明显强**；managed 收据思想与 WorkPal 同源但粒度更粗；仅记录"pid+create_time 进程身份"为可选细节，不排期 |
| 7 | 自主探索与规划 | ReAct + 规划/选源/多源/配方新鲜度/可调用流程（`task_planning.py`、`multi_source.py`、`observed_recipes.py`、`callable_flows.py`） | **无通用探索 Agent**；只有 Smart Component"NL+元素→生成 Python 代码"与元素拾取器（`web_auto_prompt.md`、`smart_component.py`） | **WorkPal 明显强**；不借鉴 Smart Component（见 §6.5） |
| 8 | 经验沉淀与自愈 | 录制→编译（`compile_teaching_note`）、修订链/历史恢复、`ObservedRecipe`+新鲜度、`wb-*` 编译+有界 LLM 定位自愈、`heal_protocol` 作用域自愈（人工确认） | 录制为步骤 + 子流程/模块 + 智能组件版本快照；**无运行期漂移自愈、无失败 episode、无探索→资产编译**；Smart Component 为"AI 写新代码"而非"沉淀已验证操作"（`schema.sql:510-527`、`WA/components/SmartComponent/`） | **WorkPal 强**；Skyvern P0-2/P1-1 与 workflow-use W-1 已覆盖改进方向，本文不新增 |
| 9 | 浏览器 / 会话管理 | Electron `WebContentsView` + 租约/身份守卫/单一 CDP 所有者/主副标签池/持久化登录态（`workbench_views.cjs`、`browser_pool.py`） | Chrome MV3 扩展 + 本地 WS/HTTP 桥 + 按需 CDP；真实用户浏览器 profile；iframe 跨域逐帧坐标累加；`network_monitor`/`userScript` 未接线（`PL/background/iframe.ts:29-129`、`PL/background/network_monitor.ts:1-115`） | 场景不同；WorkPal 宿主管控更强更安全；不引入扩展形态 |
| 10 | 安全与合规 | 单一 CDP、页签白名单、凭据零出站、读写分治、外发分区、能力分离（无特权 `transform.py`）、DOM 二次高危校验、same-origin 写入（`target_mcp_wrapper.cjs:19-105`、`egress_policy.py`） | 普通模式**无沙箱**：AI 代码同权限执行 + 运行时 `pip install` + 表达式 `eval`；`managed_risk`/`managed_office`/Semantic Choice 仅托管/受控路径有严格契约（`AL/managed_risk.py:1-5`、`AL/managed_office.py:9-84`、`docs/SEMANTIC_CHOICE.md`） | **WorkPal 强**（默认即安全）；只把 Semantic Choice 的受控契约当"若未来放开模型步骤"的参照（A-3） |
| 11 | 编排与调度 | 复用主 Agent `runtime/cron` + `run_workbench_automation_skill`/`workbench_invoke_saved_flow`；无独立设计器/通用 DAG/并行批处理（现状 doc §2.2、§4.3） | APScheduler 本地定时/文件/热键/邮件 + 本地队列 + 服务端调度 + 终端 REST 轮询 + 市场分享；无服务端租约/分布式队列（`trigger.py:22-170`、`DispatchTaskController.java:33,45`、`schema.sql:1185,1602`） | 企业侧 astron 完整但重型；WorkPal 定位不需要；不借鉴 |
| 12 | 可观测与诊断 | `RunStateStore`、`RowLedger`、回执/投影、账本导出、history、`[workbench.diag]`、F 记录；缺资产级成功率/漂移指标（现状 doc §9） | 报告 JSONL + 录屏 mp4 + 断点单步 + 日志跳行 + 拾取断链诊断 + managed 收据/审计 jsonl（`EX/debug/report.py:57-156`、`PL/content/watcher.ts:18-181`、`AL/managed_risk.py:98-107`） | WorkPal 机制强；astron 仅"定位失败断链诊断"可作类比补充 → A-2 |
| 13 | 前端交互与可编辑性 | 录制示教、草稿修订（13 actions）、预览/预检/运行/自愈/历史/账本、批量、常用任务；非拖拽设计器（`TaskMaintenance.tsx`、`TeachingPanel.tsx`、`automation_flow.py:83`） | 线性虚拟滚动步骤表 + 缩进块 + 参数表单 + 撤销 50 步 + 断点/单步/从选中行运行/日志跳行；AI 仅用于生成 Python 组件，无 NL→整条流程（`WA/views/Arrange/`、`WA/stores/useRunningStore.ts:240-348`） | 形态不同；WorkPal 修订式更合定位；不借鉴设计器/调试器 |

**已有借鉴溯源**：12-22 方案 §3 已将 astron `similar.ts`（`getSimilarElement`/`generateSimilarPathDirs`/`generateSimilarSelector`）列为借鉴对象，明确"舍弃任意深度全局 CSS/XPath 裸串直接存库；归纳结果必须过安全白名单校验并优先转为结构化定位器"；WorkPal 已落地 `induceSimilarLocator`（`workbench_automation_dom.cjs:12-99`，还额外做了 `safeClass`、`nth` 双样本一致、安全标签/长度校验，比 astron 更严格）。本文不重复该结论，只补充尚未覆盖的 A-1/A-2。

---

## 5. 值得精读的局部源码片段

> 行号基于 astron-rpa `21737748`；路径相对 astron-rpa 仓库根。WorkPal 落点路径相对本仓根。

| # | 片段 | 位置 | 价值 | 是否适合 WorkPal / 落点 |
|---|---|---|---|---|
| 1 | 双点相似元素归纳 `getSimilarElement` / `generateSimilarPathDirs` / `generateSimilarSelector` | `frontend/packages/browser-plugin/src/background/similar.ts:7-148`；`backgroundInject.ts:391-435` | 两次拾取 `pathDirs` 比对：保留相同 tag/属性，剥离分歧的 nth-child/class/id，清空 text | **已吸收**（12-22；`induceSimilarLocator`，且 WorkPal 增加了安全白名单与双样本 nth 一致规则）。无需再借，对照验收即可 |
| 2 | 拾取期"最小充分"定位器重建 `rebuildDirectory` | `frontend/packages/browser-plugin/src/content/element.ts:459-487` | 依次取消 index/class 勾选并 `getElementsByXpath` 回验唯一性（`length===1 && el===origin`） | **不采纳**：WorkPal 编译不连浏览器；运行时 `intersectStrategyResults` 已做到"零命中策略跳过、强策略冲突报 `conflict`"（`workbench_element_evidence.cjs:574-608`），编译期剪枝反而削弱约束（详见 §7） |
| 3 | 定位失败逐段断链诊断 `elementChangeWatcher` | `frontend/packages/browser-plugin/src/content/watcher.ts:18-181`；`contentInject.ts:127-141` | 路径分段回放，报告 `lastMatchedStep/notFoundStep/notFoundIndex` | **部分借鉴**：WorkPal 是属性策略求交而非路径链，等价物是"每策略命中计数/冲突点"→ A-2 |
| 4 | 相似元素一等公民：`similar` / `loop_similar` / `simalarListBatch` / `produceType=similar` / `similarBatch` | `engine/components/astronverse-browser/src/astronverse/browser/browser_element.py:671-803,1408-1556`；`frontend/packages/browser-plugin/src/content/dataBatch.ts:125-204`；`contentInject.ts:341-394`；`engine/servers/astronverse-picker/src/astronverse/picker/engines/web_picker.py:67-131` | 任意重复 DOM（非 `<table>`）可批量/循环/抽取，分块迭代（batch 20） | **思想借鉴 → A-4**：WorkPal read 链已有更结构化的 `DomReadPlan.record_layout`（`dom_read.py:33-52`）；把"非表格重复记录"纳入 Skyvern P0-1 `data.collect_paged` 验收，不照搬无结构选择器字符串 |
| 5 | 表格合并单元格矩形展开 `tableDataFormatterProcure` / `getTableMaxTr` | `frontend/packages/browser-plugin/src/content/dataBatch.ts:255-355` | `rowSpan`/`colSpan` 跨行跨列展开成等宽二维数组，合并区重复填文本 | **借鉴（核心）→ A-1**：WorkPal read 链已有更严格的 B11（`target_mcp_wrapper.cjs:1395-1459,2032-2100`），v2.1 `scanTablePageDom` 缺失；只借"展开 + 重复填值"语义，错误处理沿用 WorkPal fail-closed（astron 填 `null→''` 不借） |
| 6 | `data_batch` 多页抓取合并 | `engine/components/astronverse-browser/src/astronverse/browser/browser_element.py:1408-1556`；`utils/table_filter.py:549-572` | 反面参照：固定 `page_count`、固定 `sleep`、吞翻页点击异常、列拼接无行键/无连续性证明 | **不借鉴**；反证 WorkPal 分页证明链与 Skyvern P0-1 "扩形态不降判据"方向正确 |
| 7 | `DataFilter` 以 `eval` 执行过滤条件 | `engine/components/astronverse-browser/src/astronverse/browser/utils/table_filter.py:170-231` | 反面参照：条件字符串拼接 + `eval(filter_condition)` | **不借鉴**：WorkPal 用只读 SQL/白名单比较符（`sql_query.py`、`evaluate_condition`），禁止 eval |
| 8 | Smart Component 契约：docstring GUI schema、`code-to-meta`、`needFix` traceback 修复、`# pip install` 依赖检查 | `backend/ai-service/app/prompts/smart/web_auto_prompt.md:15-337`；`engine/servers/astronverse-scheduler/src/astronverse/scheduler/apis/connector/tools.py:505-640`；`frontend/packages/web-app/src/components/SmartComponent/hooks/usePackageCheck.ts`；`smart.py:14-116` | "AI 生成可编排组件（参数化 Python 函数 + docstring 声明表单）"而非整条流程；运行错误堆栈回传修复 | **不借鉴**：生成任意 Python、同进程 import、运行时 `pip install`、正则解析中文 docstring、模型硬编码；违反 WorkPal 非图灵完备/能力分离/试跑证据不变量。若未来确有 AI 代码类产物，先要沙箱+审计契约（astron `managed_risk` 也自述非沙箱） |
| 9 | `managed_risk` 预批准执行契约 + fsync 审计 | `engine/shared/astronverse-actionlib/src/astronverse/actionlib/managed_risk.py:1-180` | 操作/参数 SHA256 白名单、`maxOperations`、`codeHashes`、fail-closed 审计 jsonl | **对照确认不引入**：WorkPal 已有确认票据（绑定 digest/inputs/tab/origin）+ 无特权 `transform.py` 子进程 + `RowLedger`，隔离更强；`argument_digest` 思路可作参考但无增量 |
| 10 | 任务级持久收据 `ManagedExecution` | `engine/servers/astronverse-scheduler/src/astronverse/scheduler/core/executor/managed_execution.py:55-210` | 终态不可变、unknown 永不重放、CAS 更新、`pid + create_time` 进程身份防 PID 复用 | **对照确认不引入**：WorkPal `RowLedger` 已在行级做到更强；`pid+create_time` 可作为宿主进程清理的可选细节，不排期 |
| 11 | Semantic Choice 受控语义步骤 | `backend/ai-service/app/services/decision.py:18-180`；`docs/SEMANTIC_CHOICE.md`；`engine/components/astronverse-ai/src/astronverse/ai/semantic.py:12-69` | 默认关闭、能力发现门控、strict `json_schema`、显式 `abstain`、无静默回退/重试、错误进正常异常、未校准 `confidence=null`、凭据服务端 | **条件性参照 → A-3**：不进 v2.1 条件（与零模型 Runner/三值条件冲突）；若未来探索层做语义分类，照其契约 |
| 12 | 组件元数据 `dynamics` / 38 formType / `tree.json`；断点单步/从选中行运行/日志跳行 | `AL/__init__.py:6-200`、`AL/atomic.py:197-244`、`AL/tree.py:187-312`、`WA/constants/atom.ts:4-38`；`EX/debug/bdb.py:102-238`、`WA/stores/useRunningStore.ts:240-348`、`WA/components/RunLog/index.vue:40-97` | 低代码组件表单与调试体验 | **不采纳**：WorkPal 固定 12 ops + 修订式工作台 + 预检/账本/自愈/历史；无拖拽设计器需求（与 workflow-use W-4 同结论） |

---

## 6. WorkPal 可优化点与落点建议

> 排序依据是"对 Agentic RPA 定位（自主探索 / 稳定执行 / 自主学习 + 政企安全与数据准确）的收益与最佳实践"，不是实现复杂度。每条注明与既有 12-26 / 12-28 设计、Skyvern/workflow-use 调研的关系。

### 6.1 A-1（P0，实质补强，直接关系数据准确）v2.1 表循环：合并单元格与多行合并表头对齐 read 链

**现状（源码实证）**

- v2.1 表扫描 `scanTablePageDom`（[`workbench_automation_dom.cjs:181`](../../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs#L181) 起）：
  - 表头：`findHeaders` 取 `thead tr,[role="row"]:has([role="columnheader"]),tr:has(th)` 的**第一行**，按 `ths.forEach((th, idx) => ...)` **原始子节点下标**建 `headerMap`（`:280-290`）。
  - 行单元格：`cellNodes = [...rowEl.children].filter(TD/TH/role=cell/gridcell)`，`header_match` 用 `headerMap.get(label)` 直接下标取 `cellNodes[idx]`，`col_index` 直接取 `cellNodes[spec.index]`（`:310-324`）。
  - 整个文件**无 `rowSpan`/`colSpan` 处理**（`grep rowSpan|colSpan` 仅命中同目录 `target_mcp_wrapper.cjs`）。
- 后果：政企遗留 JSP/后台表格常见的**合并表头（colspan/多行）与合并单元格（rowspan）**会让列下标左移/错位；`header_match`、`col_index`、`strategies` 三种列规则都会**静默取到错误列**（若表头行内已存在重名表头，现有 `duplicateHeaders` 才可能以 `scope_ambiguous` 阻断），直接违背"数据准确、来源可核验"。
- WorkPal read 链已有严格实现可对齐（不是新能力发明）：
  - [`resolveHeaderGrid`](../../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs#L1395)（`target_mcp_wrapper.cjs:1395-1459`，B11）：单行表头要求全部 `colSpan===1 && rowSpan===1`，否则 `TABLE_HEADERS_UNSUPPORTED`；2–3 行合并表头按矩形展开、父路径 ` / ` 拼接叶子列名；重叠/缺格/重复/超限/选择列一并显式拒绝（`TABLE_HEADERS_UNSUPPORTED`）。
  - body 行网格展开（`:2032-2100`）：`activeSpans` 跨行保留文本，`colSpan` 横向复制，非矩形/悬空/超限显式 `TABLE_ROWS_UNSUPPORTED`；合并区重复填值（与 astron 同样的语义）。
  - 注意：read 链基于 Playwright `table.rows/cells`；v2.1 在 isolated world 里把函数 `toString()` 拼成脚本（`workbench_automation_dom.cjs:175-179`），必须是**自包含函数**，不能 `require` 或复用 Playwright 代码，需要按同语义移植。

**借鉴 astron 的部分**

- [`tableDataFormatterProcure`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/astron-rpa/frontend/packages/browser-plugin/src/content/dataBatch.ts#L311)（`dataBatch.ts:311-355`）给出紧凑的展开实现：按 `rowSpan/colSpan` 在二维数组占位，`getTableMaxTr`（`:255-286`）按 `colSpan` 计最大列数，合并区域重复填文本。**只借展开语义**；astron 遇到 `null` 补 `''`、不做严格阻断，这一点不借，WorkPal 保持 fail-closed。

**建议**

1. 在 `scanTablePageDom` 内新增自包含的 `resolveHeaderGrid` / `expandBodyGrid` 语义（对齐 read 链 B11 的规则与错误语义），`header_match` / `col_index` / `strategies` 列规则统一作用于**展开后的等宽 grid**；`resolveRow` 的 `expectedCells` / `recordVersion` 预检同样基于 grid，保证扫描与行解析列语义一致。
2. 表头：
   - 单行且含 `colSpan/rowSpan` → 显式 `TABLE_HEADERS_UNSUPPORTED`（或按 read 链同规则处理）；
   - 2–3 行矩形合并 → 展开 + 父路径 ` / ` 拼接列名（与 read 链一致）；重叠/缺格/重复/超限/空名 → 显式失败；
   - 无显式表头的 `td`-only 表格保持现有 `col_index`/`strategies` 方案，不引入"猜表头"。
3. 表体：矩形展开（`activeSpans` 跨行、colSpan 复制、合并文本重复填）；非矩形/缺格/悬空 span/单列合并包裹行 → 显式失败；`keyColumnRefs` 从 grid 取值，合并导致键重复/缺失沿用 `row_key_collision` / `row_key_missing` 阻断。
4. 扫描/执行回执增加只读证据（如 `gridNormalized: true`、`mergedHeaderRows: n`），供预检/自愈/UI 显示；**不进定义、lock、JCS 指纹**。
5. 失败码命名：优先复用 read 链语义名称（`TABLE_HEADERS_UNSUPPORTED` / `TABLE_ROWS_UNSUPPORTED`）并在 v2.1 错误码表中登记；具体码值需核对现有 `classify_failure_evidence` / `precondition_changed` 等枚举后决定（不凭空新造）。

**折中（可立即先做的最小安全版）**

- 若短期不想一次性做完整 grid 展开：先在 `scanTablePageDom` 检测 `headerRow` 或任一行的 `rowSpan !== 1 || colSpan !== 1`，**在扫描阶段直接显式失败**（`TABLE_ROWS_UNSUPPORTED` / `TABLE_HEADERS_UNSUPPORTED`），让预检/运行在"可能错列"的表格上**宁可阻断不取错数**；再把"完整 grid 展开"排入下一批。这是成本最小、风险最低、立刻产生收益的切法。

**兼容与边界（评审关注）**

- 多行表头展开后列名会从单层名变为 `父 / 子`；既有草稿里 `columns[].header` 若写的是旧单层名可能匹配不到。需评审：①先在 `header_match` 做"完全匹配单层名 → 再匹配 `父 / 子` 路径"的兼容；②或把旧草稿在预检阶段标为需修订（`update_target`）。**不得**静默回退到 `col_index`。
- 不改 12 ops、不改 `TargetLocator` 白名单、不改 `compile_teaching_note` 的编译策略（录制阶段的 `column_header` 读取若从单层变为路径需同步说明）；不新增页面/网络/模型调用；不存单元格原文到日志/账本（只按既有抽取契约写值/ gap）。

**验收建议（合成页面夹具，纯本地）**

1. 单行表头 `colspan=2` + 正常数据行：要么按 grid 展开后列映射正确，要么显式阻断；**绝不错列**（断言抽取值属于正确列）。
2. 2 行合并表头 + 正常 body：列名按父路径拼接且与列一一对应；重复/缺格显式失败。
3. body `rowspan=2` 跨行 + `colspan=2`：第二行占位列与重复值语义一致；`resolveRow` 的 `expectedCells` 校验通过/失败均符合预期。
4. 不规则表格（某行少格/多格/悬空 rowspan/单列汇总行）：显式 `*_UNSUPPORTED`，不写账本、不派发点击。
5. 无合并表格：与现有 c1/c2/c3、`test_automation_c1_pagination.py`、`test_automation_a2/a3` 行为完全一致（回归零变化）。
6. 失败路径：`ROW_KEY_COLLISION`/`PRECONDITION_CHANGED` 既有语义不变；新增失败码在 `classify_failure_evidence` 中归类为 `missing_or_ambiguous`/`precondition` 等既有类别（不导致自愈卡在不确定写时生成）。

**与既有设计的关系**：直接补强 12-28 G-1 / 12-26 C 组"表格连续性与数据正确性"；与 Skyvern P0-3（抽取类型校验）互补——这里是**取数前**的列对齐，P0-3 是**取数后**的值校验；不是新工作包，建议并入 C 组/G 组实施。

### 6.2 A-2（P1，小改，并入 12-28 G-2）定位失败按策略命中诊断

**现状**

- `selectStrategyMatches`（[`workbench_automation_dom.cjs:164-172`](../../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs#L164)）与 `intersectStrategyResults`（[`workbench_element_evidence.cjs:574-608`](../../../jiuwenswarm/channels/desktop/electron/workbench_element_evidence.cjs#L574)）只在内部按策略集合求交，失败返回 `{ok:false, status, observed:{dispatch, matchCount}}`（`workbench_automation_dom.cjs:1095-1166`），**不告诉调用方每条策略各自命中多少**。
- `maybe_trigger_heal`（[`automation_runner.py:2624-2649`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L2624)）把整包 `failed_strategies` 传给 `observeCandidatesDom`，但失败卡/修订预览/`classify_failure_evidence`（`recovery_policy.py:43`）没有"哪条策略失效/哪两条强策略冲突"的结构化信息。

**借鉴 astron**：[`elementChangeWatcher`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/astron-rpa/frontend/packages/browser-plugin/src/content/watcher.ts#L18) 在失败时按段回放并给出断在哪一层；WorkPal 是属性策略集合而非路径链，等价对象是"每条策略的命中计数与强/弱分类"。

**建议**

1. `selectStrategyMatches` / `intersectStrategyResults` 增加可选的只读返回 `strategyEvidence: [{by, strong, matchCount}]`（最多 5 条，**只有 by/strong/计数**，不含任何元素文本、属性值、row key、输入值）；判定结果（`unique/ambiguous/conflict/not_found/scan_incomplete`）与现有语义完全不变。
2. Electron 失败回执把它放进 `observed.strategyEvidence`（`scanTruncated` 时仍 `scan_incomplete`）；成功回执可不带或带（建议仅失败路径附带，避免成功路径开销与回执膨胀）。
3. 后端把 `strategyEvidence` 写入失败上下文/诊断日志，并由 heal 卡与修订预览展示（例如"`text`: 0 命中（可能文案已变）；`class_tokens`: 3 命中（偏弱，不夺权）"）；`classify_failure_evidence` 仅把它作为说明字段，不改变 `category` 判定。
4. **不进**定义、`lock`、JCS 指纹、`messages.json` 持久化原文；不新增模型调用。

**折中**：若暂不想改 Electron→后端回执协议，可先在 runner 侧对 `failed_strategies` 做"存在/数量"展示（价值有限）；推荐一次做完整但保持字段可选。

**验收建议**：单测覆盖"全策略 0 命中 / 一强一弱冲突 / 两强冲突 / 截断扫描"四类 evidence 与 status；既有 `workbench_element_evidence`、`test_3c_*`、`test_automation_pagination_failures.py` 保持通过；定义摘要与 lock 不变（构造前后对比）；诊断字段无文本/值泄漏。

### 6.3 A-3（P2，条件性、不排期）受控语义步骤契约参照（Semantic Choice）

- **是什么**：astron 把"模型做选项分类"做成**显式可发现、默认关闭的独立原子**，既不是条件表达式也不是隐式 LLM 判定：`1..254` 个 `{id,label}`，输出 `matched|abstain + selected_id + confidence`；strict `json_schema` 不满足即显式失败、无自由文本回退/不换 provider/不重复付费；错误进入流程正常异常处理，**失败绝不静默变成 abstain**；OpenAI 兼容 provider 的 `confidence` 一律 `null`；凭据与积分在服务端；不可用时组件树隐藏但旧流程仍可打开并警告（`docs/SEMANTIC_CHOICE.md`、`services/decision.py:18-180`、`ai/semantic.py:12-69`）。
- **为什么本期不进 WorkPal v2.1**：WorkPal 明确"模型不提高可信等级、v2.1 Runner 模型预算为 0、条件只做 Kleene 三值规则"（现状 doc §3.9、§6.2；Skyvern 调研 P2 已明确不借 LLM 语义分支）。引入任何 LLM 步骤都会破坏定义指纹可复现性、试跑证据与写路径预算约束。
- **什么时候可参照**：若未来在**探索/规划层**（`task_planning` / `multi_source` / 助手工具）增加"语义分类/归并"辅助能力，应照此契约设计：显式 abstain、严格结构校验、无静默回退、未校准置信度置空、能力可发现/可降级、凭据不出站。**不排期、不写入 v2.1**。

### 6.4 A-4（并入 Skyvern P0-1 验收，不单独立项）非表格重复记录的采集闭环对齐

- **事实**：WorkPal read 链已有 [`DomReadPlan.record_layout`](../../../jiuwenswarm/genesis_workbench/dom_read.py#L33)（`RecordLayout{region, row|samples(2), exclude, fields[{name, cardinality: one|optional|many}]}`）+ 双样本锚点 + `check_receipt` 强校验（`dom_read.py:33-165`）；astron 把"相似元素列表"作为一等对象提供 pick SIMILAR/BATCH、`similar`/`loop_similar`、`simalarListBatch`（§3.5）。这说明"非表格重复列表"是政企页面的高频形态，但 WorkPal 在**探索读链已支持**，缺的是"流程步骤复用 read 链"（与 Skyvern P0-1 `data.collect_paged` 同根因）。
- **建议**：**不新增"相似元素选择器字符串"新概念**，也不新增独立 op；在 Skyvern P0-1 的 `data.collect_paged` / 采集复用设计中，把"`record_layout` 非表格列表（卡片/`li`/div 网格）采集 + 分页/断点续采"列为**验收用例**；同时借鉴 astron 产品化时明确的边界——对"非表格列表的**写循环**"暂缓，除非有稳定 item key、唯一性证明与账本语义（否则重复写/漏写风险高于收益）。

### 6.5 明确不借鉴清单

| 项 | astron 做法 | 不借鉴原因 | WorkPal 已有替代 / 边界 |
|---|---|---|---|
| 流程编译为 Python 源码 + `bdb` 执行、表达式字符串拼接 | `EX/flow/params.py:89-222`、`EX/flow/syntax/ast.py`、`EX/debug/bdb.py` | 图灵完备任意代码、多处 `eval`、无检查点/续跑/幂等；与"非图灵完备 12 ops、可指纹、可审计"红线冲突 | v2.1 声明式解释器 + `lock`/JCS + 修订 CAS |
| Smart Component：AI 生成 Python 组件、docstring GUI 契约、运行时 `pip install` | `web_auto_prompt.md`、`tools.py:505-640`、`usePackageCheck.ts`、`smart.py` | 同进程任意代码、供应链/环境漂移、正则契约脆弱、模型硬编码；不是"验证过的经验沉淀" | `wb-*` 编译（`compiler.py:404`）+ 无特权 `transform.py`；探索→草稿提案走 Skyvern P1-1 / workflow-use W-1 |
| 单路径 `xpath→css` 一级回退；多匹配取最上层；`onlyPosition` 位置放宽；`scrollPosition` 盲滚 | `PL/content/element.ts:931-945,993-1010`、`PL/common/utils.ts:323-339` | 静默误点歧义、位置放宽在动态列表/写路径不可接受的错点风险；WorkPal 强策略冲突必须阻断 | 多策略求交 + `conflict` 阻断 + 人确认作用域 heal；无 XPath/坐标/视觉进写路径 |
| 坐标模拟点击 / Win32 文件框 / UIA 弹窗跨界 | `BR/browser_element.py:183-218`、`core_win.py:88-216`、`browser_dialog.py:14-61` | 非浏览器边界、受前台窗口/缩放影响、绕过 DOM 证据与遮罩/读回 | Electron 宿主统一 DOM 执行 + 执行遮罩 + 拒绝外发/写门禁 |
| `data_batch` 固定次数/固定 sleep/吞点击异常/列拼接无去重 | `BR/browser_element.py:1425-1501`、`table_filter.py:549-572` | 无页码/行键连续性证明、无总量核对、翻页失败被吞；会静默漏页/重页 | `run_table_loop` 证明链 + `classify_page_transition` + `_check_pager_conflicts`；Skyvern P0-1 只扩形态不改判据 |
| `DataFilter` 的 `eval(filter_condition)` | `BR/utils/table_filter.py:170-231` | 代码注入/脆弱 | 只读 SQL/白名单比较符（`sql_query.py`、`evaluate_condition`） |
| 企业多服务（Java/MySQL/Casdoor/Redis/网关）、租户/市场/审核、终端轮询调度、本地队列 | `backend/robot-service`、`schema.sql`、`DispatchTaskController.java:33,45`、`trigger.py:22-170` | 重型部署与个人桌面定位不符；WorkPal 已有分发治理设计与主 Agent 调度 | `genesis_automation`/runtime cron + 12-19 分发治理设计 |
| 拖拽式流程设计器、38 formType 元数据 `dynamics`、断点/单步/从选中行运行 UI | `WA/views/Arrange/`、`AL/__init__.py:6-200`、`EX/debug/bdb.py:102-238` | WorkPal 固定 12 ops + 修订式工作台（预检/运行/账本/自愈/历史）更合定位；完整 IDE 复杂度与 CAS 修订/审批模型冲突 | `TaskMaintenance` / `TeachingPanel` / 13 修订 action / `single_step_id` |
| 编译期定位器剪枝 `rebuildDirectory` | `PL/content/element.ts:459-487` | 依赖拾取当场文档验证；WorkPal 编译不连浏览器；运行时求交已"零命中跳过 + 冲突阻断"，剪枝反而减少约束增加歧义 | 保持现状（运行时求交） |
| `managed_risk` / `managed_office` / managed 收据 / openapi 执行管理 | `AL/managed_risk.py`、`AL/managed_office.py`、`SC/core/executor/managed_execution.py`、`EXECUTION_MANAGEMENT.md` | WorkPal 已有确认票据 + 试跑证据 + 无特权 transform + 行级 WAL + 回执投影，粒度更细更强；仅记 `pid+create_time` 细节备查 | 现 `automation_safety.py`、`automation_runner.py:724,831`、`genesis_automation/runner.py:58` |
| LLM 语义分支/语义分类进确定性流程 | `docs/SEMANTIC_CHOICE.md`、`services/decision.py` | 与零模型 Runner/三值条件/复现性冲突 | 仅探索/助手层；若未来需要按 A-3 契约参照 |
| CUA / OCR / 第三方付费打码 / OpenCV 模板匹配 | `cua/computer_use.py`、`ai-service/routers/{computer_use,ocr,jfbym}.py`、`vision/cv_match.py` | 外部付费与不确定性、凭据/数据出站与合规风险、坐标/视觉盲点 | 不越界；验证码/安全门按 `security_gate` 分类暂停人接管 |

---

## 7. 反思一轮：逐条自审与收敛

> 按用户要求，对上面给出的意见再做一轮反思：**是否真正适合 WorkPal 的功能定位、是否优雅/符合最佳实践、是否真的有提升**；能撤回的撤回，能合并的合并，能降级的降级。

### 7.1 逐条自审记录

| 初判 | 核对后的事实（源码证据） | 是否适合定位 | 是否优雅/最佳实践 | 是否真有提升 | 收敛结论 |
|---|---|---|---|---|---|
| "astron 的分页/批量抓取有可取之处" | `data_batch` 固定 `page_count` + 固定 `sleep` + `except: pass` 吞翻页异常 + 列拼接无行键（`BR/browser_element.py:1425-1501`、`table_filter.py:549-572`） | 否 | 否（反模式） | 负向 | **撤回**；仅作反面对照，验证 WorkPal 证明链 + Skyvern P0-1"扩形态不降判据"正确 |
| "相似元素列表是 WorkPal 的缺口" | `similar.ts` 已吸收（12-22 §3；`induceSimilarLocator`）；WorkPal read 链已有 `DomReadPlan.record_layout`（`row` 或双 `samples`、`cardinality`、`check_receipt`，`dom_read.py:33-165`），比 astron 无结构选择器更严格；缺的是"流程复用 read 链"（= Skyvern P0-1 同根因） | 部分（流程侧） | 合并进 P0-1 最优雅，不新造选择器概念 | 有但非新增 | **降级为 A-4 验收补充**，与 Skyvern P0-1 合并，不独立立项 |
| "astron 的定位/等待机制可学" | 单路径 xpath→css 回退、多匹配取最上层不报错、`onlyPosition` 位置放宽、0.3s 纯轮询无 MutationObserver（`PL/content/element.ts:931-945,993-1010`、`BR/browser_element.py:86-132`） | 否 | 否 | 负向 | **撤回**；WorkPal 多策略求交 + 冲突阻断 + 观测票据更严格 |
| "astron 的表格解析可学" | `tableDataFormatterProcure` 用 `rowSpan/colSpan` 矩形展开（`dataBatch.ts:311-355`）；WorkPal v2.1 `scanTablePageDom` 全文无 span 处理、按子节点原始下标取列（`workbench_automation_dom.cjs:280-324`），read 链已有更严 B11（`target_mcp_wrapper.cjs:1395-1459,2032-2100`） | **是**（直接命中"数据准确/步骤可靠"） | 是（fail-closed、与 read 链同语义、不改 ABI/指纹、证据只读） | **是**（避免合并表静默错列；兼"检测即阻断"最小版） | **保留为 A-1（唯一实质性新增）**；astron 只借展开语义，不借其宽松错误处理 |
| "astron 的断链诊断可学" | `watcher.ts:18-181` 按路径段回放报告断点；WorkPal 是属性策略求交，非路径链，无法直接照搬 | 部分（等价物不同） | 把诊断与判定分离、只读字段、不泄露文本/值，是优雅做法 | 中（显著缩短定位失效原因判断、辅助 heal/修订） | **保留为 A-2（小改，并入 G-2）** |
| "Smart Component 是自主学习亮点" | 实质是"元素+NL → LLM 生成 Python 函数（docstring GUI 契约）→ 同进程 import 执行 → traceback 回传重写 → 运行时 pip install"（`web_auto_prompt.md`、`tools.py:505-640`、`usePackageCheck.ts`、`smart.py:14-116`）；无沙箱、模型硬编码、中文正则契约 | **否**（与 WorkPal 不变量正面冲突） | 否（无沙箱/无试跑证据/环境漂移） | 负向风险 | **撤回**；明确列入不借鉴；若未来要 AI 代码产物须先有沙箱+审计契约 |
| "Semantic Choice 可学" | 契约优秀（`docs/SEMANTIC_CHOICE.md`、`decision.py:18-180`、`semantic.py:12-69`），但它是"模型步骤进入流程" | 否（当前 v2.1 零模型 Runner） | 契约本身优雅：默认关闭、能力门控、显式 abstain、无回退、未校准 confidence=null | 条件性（仅在探索层语义分类场景） | **降级为 A-3 原则参照，不排期** |
| "`managed_risk` / managed 收据可学" | WorkPal 已有确认票据（绑定 digest/inputs/tab/origin）+ 试跑证据 + 无特权 `transform.py` + `RowLedger` 两阶段 WAL + 未知不重派；astron `managed_risk` 自述非沙箱（`AL/managed_risk.py:1-5`） | 否（WorkPal 更强） | WorkPal 现有设计已符合最佳实践 | 无实质增量 | **撤回**；仅把 `pid + create_time` 进程身份检查记为可选细节（不排期） |
| "编译期定位器剪枝可学" | `rebuildDirectory` 依赖拾取当场文档验证唯一性（`PL/content/element.ts:459-487`）；WorkPal 运行时 `intersectStrategyResults` 已做到"零命中策略跳过、强策略冲突阻断"（`workbench_element_evidence.cjs:574-608`） | 否 | 剪枝会减少策略约束、增加歧义面 | 负向 | **撤回**；另行在 §3/§6 说明理由，避免后续误提 |
| "astron 的组件元数据/设计器/调试器可学" | `atomicMg`/38 formType/`dynamics`/树/断点单步（`AL/atomic.py:197-244`、`WA/constants/atom.ts:4-38`、`EX/debug/bdb.py:102-238`） | 否（固定 12 ops、修订式工作台） | 成熟但重，与 CAS 修订/审批模型冲突 | 负向（复杂度） | **撤回**；同 workflow-use W-4 结论 |

### 7.2 优雅性与最佳实践检查

- **A-1 是最佳实践吗？** 是：①**fail-closed**——宁可显式失败也不静默错列，符合 WorkPal"未知不当成功、冲突要阻断"的一贯原则；②**语义对齐而非另造体系**——与 read 链 B11 同名错误语义、同"父路径拼接 + 合并区重复填值"规则，避免三条链（v2.1 / read / `wb-*`）继续分叉；③**只加证据不加契约面**——证据字段不进定义/lock/JCS；④**可分级落地**——"检测即阻断"最小版可立即合入，完整 grid 展开随后，不阻塞。需要评审的唯一兼容点是旧草稿中 `header` 单层名与展开后 `父 / 子` 的匹配策略——这是"可观察行为变化"，必须在验收清单中明确，而不是隐含。
- **A-2 是真需求还是过度设计？** 是真需求但不是大改：它落在一个现有痛点（自愈/修订时运维不知道哪条策略坏了），用最小只读字段换来确定性诊断，不改变任何判定。它**不应**扩展成"策略自动降级/自动移除"——那会触碰 `validate_automation_document` 与写安全边界，必须经由修订与确认，因此仅做诊断展示。
- **A-4 为什么不单独做？** 因为 WorkPal read 链的 `RecordLayout` 模型比 astron 的"泛化选择器"更结构化（锚点 region、双样本、`exclude`、`cardinality`、`check_receipt` 证据），重复造"相似元素"概念反而降低严格性；把它纳入 Skyvern P0-1 的 `data.collect_paged`/采集复用验收，是最少概念的路径。**写循环暂缓**是克制的：没有稳定 item key 与账本语义的写循环，是"数据准确/写安全"的倒退。
- **A-3 保持不排期正确吗？** 正确。WorkPal 的差异化优势正是"模型不提高可信等级、v2.1 零模型、三值条件 fail-closed"；astron 的 Semantic Choice 再优雅，一旦进入确定性流程就会牺牲可复现性与试跑/指纹语义。把它留作"如果未来探索层需要语义分类"的契约模板，而不是为对标而引入。

### 7.3 被撤回 / 降级的建议

- 撤回：分页/批量抓取、定位/等待、`data_batch`、`eval` 过滤、Smart Component、`managed_risk`/managed 收据、编译期剪枝、组件元数据/设计器/断点调试器、Com/Windows/桌面/视觉/CUA/验证码、企业多服务与调度市场。
- 降级：A-3 改为"条件性参照、不排期"；A-4 改为"并入 Skyvern P0-1 验收，不单独立项"。
- 保留：A-1（含最小安全折中）、A-2（小改）。

### 7.4 最终借鉴方案（定稿）

1. **A-1 先做（可立即落地最小安全版）**：`scanTablePageDom` 检测合并单元格/多行合并表头 → 显式阻断；随后对齐 read 链 B11 做完整矩形 grid 展开（header 2–3 行 + body activeSpans + 父路径列名 + fail-closed + 证据字段），并处理旧草稿 `header` 名称兼容。落点：`jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs`；相关错误分类核对 `automation_runner.py` / `recovery_policy.py`。归属：12-26 C 组 / 12-28 G-1 补丁。
2. **A-2 小改随 G-2 顺带做**：`strategyEvidence`（by/strong/matchCount，最多 5 条）进入失败 `observed`，heal 卡/修订预览/诊断日志展示；不改判定、不改 ABI、不存文本。
3. **A-4 并入 Skyvern P0-1 验收**：`data.collect_paged`/采集复用验收覆盖 `RecordLayout` 非表格列表 + 分页/断点续采；**不**新增"相似元素选择器"概念，**不**做非表格列表写循环。
4. **A-3 存档为参照，不排期、不进 v2.1**。
5. 其余全部明确不借鉴（§6.5），不做。

---

## 8. 最终借鉴方案与落地顺序

### 8.1 推荐落地顺序（如果只做两件事）

1. **A-1 最小安全版（很小）**：`scanTablePageDom` 发现 header/行存在 `rowSpan/colSpan !== 1` 时显式失败（含表头单行 span），预检与运行都阻断并提示"表格含合并单元格，当前版本不支持"；配 3 个夹具测试。— 立即消除"静默错列"风险。
2. **A-2 策略命中诊断（小）**：Electron 失败回执增加 `strategyEvidence`，后端展示。— 提升自愈/修订可操作性。
3. **A-1 完整版（中）**：对齐 read 链 B11 实现 header/body grid 展开与列名父路径拼接，处理旧草稿兼容；配 §6.1 六组验收用例。— 让政企合并表从"可阻断"变为"可正确执行"。

### 8.2 交付物与边界一览

| 项 | 落点文件（WorkPal） | 改动面 | 是否改 ABI/lock | 风险与回退 |
|---|---|---|---|---|
| A-1 最小安全版 | `channels/desktop/electron/workbench_automation_dom.cjs`（`scanTablePageDom`） | 仅扫描检测 + 显式失败 | 否 | 极低；旧表格（无合并）零变化；失败码需在既有错误分类中登记 |
| A-1 完整版 | 同上 + 必要时 `automation_runner.py` 错误分类/回执证据字段 | 自包含 grid 解析 + resolveRow 对齐 + 只读证据 | 否（证据不进定义） | 中；兼容"旧草稿 header 名"需评审；可分批开关/按失败码回退 |
| A-2 | `workbench_automation_dom.cjs:164-172`、`workbench_element_evidence.cjs:574-608`、`automation_runner.py:2624-2649` + 前端 heal/修订展示 | 只读诊断字段 | 否 | 低；字段可选，旧端忽略即可 |
| A-4 | 无代码改动，验收用例补充（Skyvern P0-1 工作包内） | 文档/测试 | 否 | 无 |
| A-3 | 无代码改动（参照存档） | 文档 | 否 | 无 |

### 8.3 与现有工作包的对应关系（避免重复设计与冲突）

| 本文建议 | 关联既有工作包 | 说明 |
|---|---|---|
| A-1 合并单元格/多行表头 | 12-26 C 组（分页/进度/覆盖核验）、12-28 G-1（操作结果与进展判断） | 新增点为 v2.1 scanner 与 read 链 B11 对齐；不替换任何既有证明链 |
| A-2 策略命中诊断 | 12-28 G-2（失败分流与局部恢复）、heal 票据 | 只补诊断字段与展示；不改 heal 作用域/票据/预算 |
| A-4 非表格 `RecordLayout` | Skyvern 调研 P0-1（`data.collect_paged` 复用 read 链）、12-26 C 组 | 作为 P0-1 验收用例；不新立 op |
| A-3 受控语义契约 | 无（明确不进 v2.1） | 与 WorkPal 零模型 Runner、Skyvern P2 一致；仅存档 |

### 8.4 不可突破的边界

- 遵守 12-07 五条不变量（宿主隔离、凭据零出站、读写分治、浏览器特权与数据脚本分离、单一 CDP 所有者）。
- 遵守 12-28 约束：不新增持续截图、常驻感知、额外模型调用、全局拦截或新权限；A-1/A-2 均不涉及模型调用。
- **不向代码生成/图灵完备 DSL 演进**；不引入 astron 的 Python 执行、`eval` 表达式、Smart Component、自定义选择器字符串、坐标/视觉进写路径。
- 不修改既有 JSONL 严格语义、不得把 `unknown`/`dispatching` 当成功；任何新增失败码必须显式分类且不误触发自愈卡（存在未决写时仍禁止生成自愈卡）。
- 任何实施前必须先读目标文件核对当前行号与契约；测试使用合成页面夹具与临时工作区，不操作真实业务系统；不复制 astron 代码（其错误处理策略也不同）。

---

## 9. 调研边界与待核实事项

1. 本文为**源码走读结论**，未在真实政企业务站点实测，未部署 astron-rpa 服务端，未改动任何运行时契约；行号基于 2027-01-01 工作区与 astron-rpa `21737748`，后续按符号检索。
2. astron-rpa 仓库体量大（约 2419 个源文件、26 个组件包、3 个 Java 服务），本文重点覆盖与 WorkPal 定位相关的执行/浏览器/数据/AI/设计器/治理面，未穷举全部组件与实验开关；部分子文件（如 `network_monitor.ts`、`userScript.ts`）明确为未接线/未实现。
3. 需评审决定的事项：
   - A-1 先落"检测即阻断"还是直接做完整 grid 展开；以及 v2.1 新增失败码的命名与在 `classify_failure_evidence` / UI 中的错误文案/i18n（zh+en）；
   - 多行合并表头展开后的列名 `父 / 子` 与既有草稿 `columns[].header` 的兼容策略（优先单层 → 回退父路径，还是标需修订）；`compile_teaching_note` 录制态 `column_header` 是否同步；
   - A-2 的 `strategyEvidence` 是否仅失败路径携带、前端展示文案与是否进入 `history`/诊断日志（注意隐私口径）；
   - A-4 在 Skyvern P0-1 中 `data.collect_paged` 的 `record_layout` 支持范围（是否仅只读，非表格列表写循环暂缓）。
4. 本文结论可能涉及错误码/契约字段/前端展示，须先完成设计评审与契约同步（S 文档、测试），不在本文内视为已批准或已实施。

---

## 10. 参考资料

- 参考仓：`D:/Work/workspace/python/ai-coding-refererce/AI办公参考/浏览器自动化与RPA/astron-rpa`（`21737748`，2026-12-16，Apache-2.0，仅行为借鉴）。
- astron 关键文件：
  - `frontend/packages/browser-plugin/src/background/similar.ts`、`src/content/element.ts`、`src/content/watcher.ts`、`src/content/dataBatch.ts`、`src/content/contentInject.ts`、`src/background/backgroundInject.ts`、`src/background/iframe.ts`、`src/background/network_monitor.ts`
  - `engine/components/astronverse-browser/src/astronverse/browser/browser_element.py`、`utils/table_filter.py`、`browser_script.py`、`browser_dialog.py`、`core/core_win.py`
  - `engine/components/astronverse-smart/src/astronverse/smart/smart.py`、`browser_ai/web_browser.py`、`web_element.py`
  - `engine/components/astronverse-ai/src/astronverse/ai/semantic.py`
  - `engine/shared/astronverse-actionlib/src/astronverse/actionlib/{atomic.py,managed_risk.py,managed_office.py,tree.py}`、`engine/shared/astronverse-workflowlib/src/astronverse/workflowlib/params.py`
  - `engine/servers/astronverse-executor/src/astronverse/executor/{flow/flow.py,flow/params.py,flow/syntax/ast.py,flow/syntax/parser.py,debug/bdb.py,debug/debug.py,debug/report.py,start.py,error.py}`
  - `engine/servers/astronverse-scheduler/src/astronverse/scheduler/core/executor/managed_execution.py`、`apis/connector/tools.py`
  - `backend/robot-service/src/main/java/com/iflytek/rpa/{robot/controller/RobotVersionController.java,robot/service/impl/RobotVersionServiceImpl.java,dispatch/controller/DispatchTaskController.java,base/entity/CSmartComponent.java}`
  - `backend/ai-service/app/{routers/smart_component.py,services/decision.py,prompts/smart/web_auto_prompt.md,config.py}`、`backend/openapi-service/EXECUTION_MANAGEMENT.md`
  - `docker/volumes/mysql/schema.sql`、`docs/SEMANTIC_CHOICE.md`、`docs/JEV_SEMANTIC_CHOICE.md`
  - `frontend/packages/web-app/src/{views/Arrange/,corobot/legacy/UndoManager.ts,ast/IncrementalASTParser.ts,components/SmartComponent/,stores/useRunningStore.ts}`、`frontend/packages/browser-plugin/manifest.ts`
- WorkPal 现行设计与契约：
  - [WorkPal 应用助理浏览器自动化与轻量 RPA 设计实现现状](./WorkPal应用助理浏览器自动化与轻量RPA设计实现现状_2027-01-01.md)
  - [自动化流程与 RPA 能力升级方案](./应用助理自动化流程与RPA能力升级方案_2026-12-22.md)（已吸收 `similar.ts`）
  - [可信执行架构优化设计](./应用助理浏览器自动化与可信执行架构优化设计_2026-12-26.md)（A～F 组）
  - [操作结果核验与局部恢复优化设计](./应用助理操作结果核验与局部恢复优化设计_2026-12-28.md)（G-1～G-5）
  - [Skyvern 调研](./开源项目-Skyvern调研与WorkPal应用助理自动化优化建议_2027-01-01.md)、[workflow-use 调研](./开源项目-workflow-use调研与WorkPal应用助理自动化优化建议_2027-01-01.md)
  - `.agents/agent-docs/specs/jiuwenswarm/genesis_workbench/S_01_read_only_execution.md`～`S_05_write_effect_recovery.md`
- WorkPal 关键源码：`jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs`（`scanTablePageDom`、`selectStrategyMatches`、`induceSimilarLocator`、`execAutomationStepDom`）、`workbench_element_evidence.cjs`（`intersectStrategyResults`、`classifyHitOutcome`）、`target_mcp_wrapper.cjs`（`resolveHeaderGrid`、body grid B11）、`jiuwenswarm/genesis_workbench/{automation_flow.py,automation_runner.py,recovery_policy.py,dom_read.py,heal_protocol.py,extraction_contract.py}`。
