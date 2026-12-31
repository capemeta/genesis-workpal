---
name: jw-session-debug
description: "JiuwenSwarm 会话只读根因调试技能（覆盖应用助手 Workbench 与任务 Agent/Team 的故障排查与慢响应/首 Token 延迟分析）。Use when 用户粘贴 workpal-diag 排查码，提及 wb_*/wbt_*/run_req_*/web_*/u-*/workbenchPlan.*/WORKBENCH_*/[workbench.diag]，或询问「仍然失败」「报错了帮我分析」「为什么这么慢/首token慢/没执行/卡住/超时/导航失败/找不到数据源」「查一下刚才的会话」等任意会话异常或性能排障场景。遇到上述场景必须先加载本技能，禁止绕过采集直接凭单条报错或源码猜测下结论。"
---

# JiuwenSwarm 会话只读根因调试（第一性原理 + 全链路）

本技能用于对 **应用助手（Genesis Workbench）** 与 **任务（主对话 Agent / 团队 Team）** 会话执行**严格只读、白名单脱敏、第一性原理驱动的全链路故障与性能根因分析**（覆盖报错、卡死、未执行，以及慢响应 / 首 Token 延迟 TTFT 排查）。

---

## 核心铁律（严禁违背）

1. **禁止看表象下结论**：报错点（Proximal Cause）往往不是根因（Root Cause）。必须沿上下游时间窗日志、元信息与源码调用链回溯到**第一个偏离系统不变量的源头**。
2. **禁止跳过采集直接猜源码**：先跑单命令采集脚本拿到实证，再对照源码逐环核验。
3. **严格只读与隐私白名单**：绝不修改 `~/.jiuwenswarm` 下任何运行态文件（包括 `turns.jsonl`、`messages.json`、`team.db`）；绝不读取或输出 `work/datasets/`、`uploads/`、`screenshots/` 中的业务明细、客户数据或凭据。
4. **不编造缺失证据**：日志被轮转、stdout 独占或权限受限时，如实标注证据缺口。

---

## Step 1：单命令采集全链路证据包

优先执行本技能内置的只读采集脚本（纯标准库，一次获取元数据、时间线、精确锚点日志、**时间窗口跨组件上游异常**、`target_mcp_wrapper` 浏览器活动及环境事实）：

```bash
# 按排查码或任意 ID 采集（自动识别应用助手 / 任务会话，含时间窗上游异常）
python -B .agents/skills/jw-session-debug/scripts/inspect_session.py "<排查码或ID>"

# 未提供 ID 时，列出最近 5 条应用助手与任务会话
python -B .agents/skills/jw-session-debug/scripts/inspect_session.py --recent 5

# 仅在需要核对指令语义时显式追加（仍会脱敏并截断）
python -B .agents/skills/jw-session-debug/scripts/inspect_session.py "<ID>" --include-prompt
```

常用参数：
- `--window-sec <N>`：围绕目标回合前推的时间窗秒数（默认 `35` 秒，用于捕捉无 `turn_id` 的上游超时/重连/平台失败日志）。
- `--data-dir <path>`：覆盖数据根（默认按 `JIUWENSWARM_DATA_DIR` → `JIUWENSWARM_HOME/.jiuwenswarm` → `~/.jiuwenswarm` 解析）。
- `--scope workbench|agent|auto`：强制指定排查范围。
- `--log-lines <N>`：精确匹配日志与时间窗异常各最多返回条数（默认 `40`）。
- `--json`：输出紧凑 JSON。

### 沙箱权限自检（关键）

- 脚本读取的通常在工作区之外（`~/.jiuwenswarm`）。先在标准沙箱尝试运行。
- 若输出包含 **`access_warnings.permission_denied_count > 0`**（或进程返回退出码 `2`），说明标准沙箱拦截了读取工作区外文件——**切勿把空结果误判为“没有日志/空会话”**，必须**仅对这一条只读 `inspect_session.py` 命令**使用 `BypassSandbox: true` 重新执行。

---

## Step 2：第一性原理与全链路因果剖析

拿到证据包后，按以下四步分析，**不要停留在“哪行抛错就修哪行”**：

### 2.1 四层因果剥离（5-Why 穿透）

强制把问题拆成四层，逐层拿证据（日志行 / 元数据 / 源码行号）支撑：

1. **用户表象（Symptom）**：界面展示了什么文案/状态，耗时多少，用户感受如何。
2. **直接触发点（Proximal Cause）**：`logs.matched_lines`（如 `[workbench.diag]`）或错误帧指向的直接报错代码行。
3. **上游本质根因（Root Cause）**：结合 `logs.window_anomalies`、`browser_mcp_window`、`session_meta` 与 `environment_facts`，沿控制流和数据流逆向追问：
   - *为什么该条件为假/该句柄为 `None`/该阶段超时？*
   - *是哪一环的哪条不变量最先被打破？*
   - 典型反例警示：看到 `nav_failed=BROWSER_UNAVAILABLE` 不能直接怪浏览器崩溃——若 `browser_mcp_window` 显示该时段根本没启动 MCP，而 `window_anomalies` 显示此前 30 秒组织应用目录连续 `timed out`，本质根因是「目录超时 → `allowed_origins=[]` → 浏览器连接被短路跳过」。
4. **放大与掩盖问题的设计缺陷（Systemic / Design Gaps）**：
   - 为什么上游失败没有被快速失败（Fail-Fast），反而白跑了几十秒才在下游暴露？
   - 为什么下游错误码被映射成了误导用户的通用文案？
   - 本次排查是否暴露了可观测性盲区？

### 2.2 端到端全链路核对（着眼全局）

将已收集的事实映射到对应业务拓扑，明确标出每一环的状态（`正常` / `首次偏离` / `连带失效` / `未到达` / `缺证据`）：

- **应用助手（Genesis Workbench）全链路**：
  1. **前端输入与上下文**：用户输入、当前页面 URL/快照、执行模式（`read_only` / `guided_auto`）、选中助理。
  2. **会话受理与目录/权限解析**：`stream_turn` 幂等受理（`turn_requests/`）、`binding.json`、个人/组织应用目录（`store.py` / `platform_client.py`）→ `allowed_origins` 解析。
  3. **浏览器与扩展连接**：`resolve_workbench_browser_launch` → `_build_browser_mcp_config` → `target_mcp_wrapper` / CDP 就绪与工具加载。
  4. **前置规划与路由**：`task_planning.py`（`interpret` / `staged_data` / `data` / `clarify`）。
  5. **引导导航 / 工具执行 / 数据采集**：`_run_guided_navigation`、`task_execution.py`、`workbench_toolset.py`、MCP 调用。
  6. **核验与持久化**：`verification.py`、`turns.jsonl` 防篡改账本、`messages.json`。
  7. **SSE 透传与前端呈现/恢复**：`useWorkbenchStore.ts`、`WorkbenchAiDrawer.tsx`、恢复动作与错误文案。

- **任务会话（Agent / Team）全链路**：
  1. **入口与路由**：渠道消息 / Web RPC → Gateway 分发（`gateway.log`、`ws-dev.log`）。
  2. **会话恢复与运行态**：`metadata.json`、`runtime_state/<id>.yaml`、模型与技能装配（`agent_server.log`、`environment_facts`）。
  3. **Rail 前置链路与模型调用（首 Token 延迟关键路径）**：
     - 先看 `trace_summary` 的 `pre_llm_wait_ms`（根 Span 到首次 LLM 调用前等待）与 `first_llm_span.duration_ms`，一刀切分「**模型前准备慢**」还是「**大模型推理慢**」；
     - 若 `pre_llm_wait_ms` 占大头，立即核对 `logs.performance_signals` 中的 `[RailChain] slow callback`、`BEFORE_INVOKE` / `BEFORE_MODEL_CALL` 逐 Rail 耗时拆解与 `runner streaming first chunk`（来自 `logs/runner.log` 与 `logs/runtime/openjiuwen_runtime_worker.log`），不要只看 `window_anomalies`（慢回调是 `INFO` 级别，不会出现在 `ERROR/WARNING` 中！）。
  4. **Agent / Team 执行**：`history.jsonl` 工具调用与返回、`.agent_teams/team.db` 任务与成员协作、沙箱执行、`logs/run/jiuwen.log` / `logs/core/jiuwen.log`。
  5. **上下文管理与结算**：压缩/预算、`chat.final` / `chat.error` 落盘与前端展示。

### 2.3 竞争假设证伪（防确认偏误）

在下最终结论前，**必须主动提出并检验至少 1 个最容易误判的替代假设**：
- 例：怀疑“浏览器连不上” → 查 `browser_mcp_window`（有没有启动记录/报错）与 `environment_facts`；
- 例：怀疑“规划模型抽风” → 查 `timeline` 耗时分布与 `[workbench.diag]` 中的 `stage`/`exc`；
- 例：怀疑“数据采集漏页” → 查 `turns.jsonl` 终态事件、API/DOM 渠道与 `logs.window_anomalies` 是否有网络超时或限流。

---

## Step 3：结构化交付格式

向用户输出清晰、高信噪比、可直接指导决策的诊断报告（未经用户授权不直接修改业务代码）：

1. **定位标识与时间线**：会话类型、关键 ID、耗时断点（精确到毫秒/秒）。
2. **全链路因果链**：用清晰链路写出 `上游本质根因 → 中间传导 → 直接触发点 → 用户表象`，每个环节附真实日志/元数据证据及精确源码链接（`file:///...#L...`）。
3. **已排除的干扰假设**：简述排除了哪些常见误判及排除依据。
4. **分层治理建议（着眼全局）**：
   - **环境 / 临时止血**：用户当下可立即验证或绕过的做法；
   - **单点根因修复**：直接修复本次缺陷的最小改动；
   - **全局机制优化**：从第一性原理出发，如何防止同类问题再次被掩盖或放大（快速失败、错误语义分层、可观测性补强）。
