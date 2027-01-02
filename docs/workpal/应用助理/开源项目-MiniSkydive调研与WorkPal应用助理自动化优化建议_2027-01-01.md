---
title: MiniSkydive 调研与 WorkPal 应用助理自动化优化建议
date: 2027-01-01
status: draft
author: caoshouling
author_email: 1046757614@qq.com
---

# MiniSkydive 调研与 WorkPal 应用助理自动化优化建议

> **调研性质与研究草案，尚未评审、尚未实施。** 本文记录对开源项目 MiniSkydive 的源码级调研结论，以及与 WorkPal 应用助理现有浏览器自动化 / 轻量 RPA 实现的客观对比和优化建议，供评审与拆分开发任务使用。
>
> **WorkPal 基线**：2027-01-01 工作区，Git HEAD `006b88e89`，包含工作区中正在进行的采集恢复、页面观测与 DOM 断点续采改动（见 [collection-recovery](../../../.agents/agent-docs/features/F_20270101_1036_workbench-collection-recovery.md)、[dom-resume](../../../.agents/agent-docs/features/F_20270101_1108_workbench-dom-resume-acceptance.md) 等 F 记录）。现状口径以 [WorkPal 应用助理浏览器自动化与轻量 RPA 设计实现现状](./WorkPal应用助理浏览器自动化与轻量RPA设计实现现状_2027-01-01.md) 为准。
>
> **参考仓**：`D:/Work/workspace/python/ai-coding-refererce/AI办公参考/浏览器自动化与RPA/MiniSkydive`，基线 `ea82529`，Apache-2.0。本文仅做只读源码阅读与**行为层借鉴**，不复制代码、不引入其运行时、模型协议或语音/视觉流依赖。
>
> **与既有调研文档的关系**：同批已完成 [Skyvern](./开源项目-Skyvern调研与WorkPal应用助理自动化优化建议_2027-01-01.md)、[Stagehand](./开源项目-Stagehand调研与WorkPal应用助理自动化优化建议_2027-01-01.md)、[Midscene](./开源项目-Midscene调研与WorkPal应用助理自动化优化建议_2027-01-01.md)、[qz-browser-agent](./开源项目-qz-browser-agent调研与WorkPal应用助理自动化优化建议_2027-01-01.md)、[workflow-use](./开源项目-workflow-use调研与WorkPal应用助理自动化优化建议_2027-01-01.md)、[page-agent](./开源项目-page-agent调研与WorkPal应用助理自动化优化建议_2027-01-01.md) 调研。MiniSkydive 与上述项目的类别差异最大（实时桌面 GUI Agent，不是浏览器 RPA），本文只保留**未被上述文档覆盖、且经核对确实存在缺口**的建议，并在 §6.4 给出逐项去重表；若与既有设计、[S_01～S_05 契约](../../../.agents/agent-docs/specs/jiuwenswarm/genesis_workbench/)或评审结论冲突，以后者为准。

---

## 1. 结论摘要

1. **MiniSkydive 与 WorkPal 不在同一产品类别**：MiniSkydive 是面向个人电脑的**实时全双工桌面 Agent**（语音 + 屏幕流 + 像素坐标鼠标键盘 + 覆盖层绘制 + 跨软件电脑记忆），源码 34 个 Python 文件、约 1.67 万行；项目内**不存在** DOM 语义、流程/步骤资产、分页、循环/条件判断、录制回放、写账本、经验沉淀或自愈补丁链路（全仓 grep `pagination|workflow|replay|macro|learn` 无命中）。它的强项在实时交互延迟与视觉闭环，**对 WorkPal 的"Agentic RPA 主干"——确定性流程、复杂分页、条件判断、流程沉淀、写入安全、数据准确性——没有可借鉴项**，也不应因其实时效果或自报 benchmark 分数而动摇 WorkPal 的定位。
2. **WorkPal 在业务自动化的几乎全部关键维度上更强**：12 个确定性 op + 0-LLM 解释器、Kleene 三值条件、分页连续性证明链、两阶段 WAL 行账本、业务回查 `WriteContract`、一次性确认票据、试跑证据门禁、抽取 value/gap 契约、多策略定位求交、隔离世界执行与凭据零出站。MiniSkydive 的写入仅有"看下一张截图确认"和一句"陈旧截图时不要重试 toggle"的提示词约束，没有任何幂等/审计/回查机制。
3. **真正值得借鉴的很少，且集中在"外围工程质量"**，共 3 个可落地项 + 2 个设计参考：
   - **P0（小型安全补丁，唯一优先项）：本地回环 API 的统一跨站/Host 守卫**。MiniSkydive 的 [`LocalOriginGuard`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/MiniSkydive/src/skydive_agent/api/security.py#L90) 是纯 ASGI 中间件，同时校验 `Host`（阻断 DNS rebinding）、`Origin`（拒绝 `null` 与跨站）、`Sec-Fetch-Site`，且不影响不带这些头的原生客户端。WorkPal 的 Electron 桥（[`browser_panels.cjs:47`](../../../jiuwenswarm/channels/desktop/electron/browser_panels.cjs#L47) bearer + 拒绝任意 Origin）和 web 通道 HTTP 处理器（[`router.py:62`](../../../jiuwenswarm/genesis_workbench/router.py#L62)）已有防护，但 **FastAPI workbench 路由层的 GET 端点没有同源检查，也没有 `Host` 校验**（[`runtime_bridge.py:8202-8206`](../../../jiuwenswarm/genesis_workbench/runtime_bridge.py#L8202)），agent server 绑定 `127.0.0.1` 且无登录（[`agent_http_server.py:27`](../../../jiuwenswarm/server/agent_http_server.py#L27)），存在 DNS rebinding 读取 GET 数据（历史、数据集、导出）的真实缺口。
   - **P1（小修，Windows 兼容）：`transform.py` 子进程输出编码契约**。WorkPal 的 [`execute_unprivileged_transform`](../../../jiuwenswarm/genesis_automation/runner.py#L58) 用 `subprocess.run(..., text=True)` 未固定编码（[`runner.py:78-81`](../../../jiuwenswarm/genesis_automation/runner.py#L78)），子进程环境剥离白名单也未固定 `PYTHONUTF8/PYTHONIOENCODING`（[`runner.py:44`](../../../jiuwenswarm/genesis_automation/runner.py#L44)）。这与仓内 [`lock.py:338-350`](../../../jiuwenswarm/instance_manager/lock.py#L338) 已记录并修复过的 `io.text_encoding(None)` 陷阱同类；MiniSkydive 的 [`decode_process_output`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/MiniSkydive/src/skydive_agent/actions/bash_tool.py#L112) 给出了 UTF-8 → OEM → ANSI 回退的参考实现。
   - **P2（可选，扩展既有 `storage_manager` 而非另造）：自动化运行产物（`workbench/runs/<run_id>/data|artifacts`）的滞回低水位留存**。MiniSkydive 的 [`FrameRetentionPolicy`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/MiniSkydive/src/skydive_agent/context/history_store.py#L33) 用 85% 低水位滞回、`min_keep≥1`、O(1) 热路径计数，且读取端容忍证据已被清理。WorkPal 现有 [`storage_manager.py:157`](../../../jiuwenswarm/genesis_workbench/storage_manager.py#L157) 只覆盖会话目录，`workbench/runs` 下的 `data/` 与 `artifacts/`（[`run_state.py:127-128`](../../../jiuwenswarm/genesis_automation/run_state.py#L127)）会随定时运行长期增长，且 `genesis_automation` 路由无运行清理入口。仅在定时自动化成为常态前有意义，且必须只清可再生大文件、不碰账本与未决运行。
   - **设计参考（并入既有路线，不独立立项）**：失败 episode / 证据时间轴的存储与召回形态（补 [Skyvern 调研 P0-2](./开源项目-Skyvern调研与WorkPal应用助理自动化优化建议_2027-01-01.md) 的落点细节：append-only 双格式事件流 + 时间/序号/关键词召回 + 均匀采样证据帧 + 证据被清理后的降级读取）；以及**仅当未来** AI 探索链需要独立"低思考严格 JSON 复核者"时，参考其 3 键 schema、fail-closed 解析与 `loop_note`（当前不立项）。
4. **明确不借鉴**：实时语音/ASR/TTS/VAD/Realtime 桥、主动屏幕监听与半句预执行、像素坐标点击、多屏 DPI / Windows UIPI 注入、自由文本命令语法、正则 denylist 的 shell 安全、跨软件桌面 Computer Memory、把 fast/slow 双模型或"低思考裁判"引入 v2.1 确定性执行。逐项理由见 §5.6。
5. **关于未来实时交互**：语音只适合作为"触发已保存流程"的**薄入口**（命中既有 v2.1 草稿 / `wb-*` 技能并走既有预检与确认），**不建议引入实时屏幕流、逐帧视觉推理或半句预执行**：token 消耗巨大、过程不可审计、与"确定性执行 + 证据门禁 + 未知不重试"的业务自动化契约冲突。
6. **如果只做一件事**：做 §5.1 的本地回环 API 守卫（约半天含测试）；其余不做也不影响 WorkPal 自动化主干。

---

## 2. WorkPal 现状基线（与 MiniSkydive 对照的切片）

> 完整基线见 [现状文档](./WorkPal应用助理浏览器自动化与轻量RPA设计实现现状_2027-01-01.md)。本节只列与 MiniSkydive 候选借鉴点直接相关的实证，以及需要去重的已有能力。

### 2.1 定位与三条并行执行链

| 链 | 职责 | 模型 | 关键证据 |
|---|---|---|---|
| ① v2.1 确定性流程 | 0-LLM 解释 12 个 op 的 `purpose:"automation"` 文档 | 0（仅人确认自愈） | [`ALLOWED_AUTOMATION_OPS`](../../../jiuwenswarm/genesis_workbench/automation_flow.py#L51)、[`UnifiedAutomationRunner`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L907) |
| ② `wb-*` 编译型技能 | 录制/编译为技能包并回放，含 `transform.py` 隔离 | 回放 0，仅定位失败有界自愈 | [`ALLOWED_STEP_PRIMITIVES`](../../../jiuwenswarm/genesis_automation/validator.py#L13)、[`execute_unprivileged_transform`](../../../jiuwenswarm/genesis_automation/runner.py#L58) |
| ③ AI 探索与采集 | DeepAgent ReAct + `workbench_browser` MCP | LLM 主导 | [`runtime_bridge.py`](../../../jiuwenswarm/genesis_workbench/runtime_bridge.py)、[`workbench_toolset.py`](../../../jiuwenswarm/genesis_workbench/workbench_toolset.py) |

WorkPal 的三条链共享同一套不变量：单一 CDP 所有者、DOM 语义定位（无 XPath/坐标/视觉点击）、读写分治、凭据零出站、未知结果永不自动重派。MiniSkydive 与这三条链的交集仅在第 ③ 条的会话/验证哲学与本地服务工程上。

### 2.2 与本文建议直接相关的实证

| 主题 | WorkPal 现状（实证） | 与 MiniSkydive 对照后的判定 |
|---|---|---|
| FastAPI workbench 路由安全 | agent server 仅 `127.0.0.1`、无登录（[`agent_http_server.py:27`](../../../jiuwenswarm/server/agent_http_server.py#L27)、[`:176`](../../../jiuwenswarm/server/agent_http_server.py#L176)）；路由级依赖只有 loopback 客户端检查（[`_require_local_personal_runtime`](../../../jiuwenswarm/genesis_workbench/runtime_bridge.py#L8202)）与"仅当 Origin 存在时比对"的 POST 守卫（[`_require_same_origin`](../../../jiuwenswarm/genesis_workbench/runtime_bridge.py#L8206)）；**GET 端点无同源依赖**，如 `/run-definition`、[`/history-artifact`](../../../jiuwenswarm/genesis_workbench/runtime_bridge.py#L8319)、[`extracted/export`](../../../jiuwenswarm/genesis_workbench/runtime_bridge.py#L9098)、[`/task-drafts`](../../../jiuwenswarm/genesis_workbench/runtime_bridge.py#L9230)、[`/observed-recipes`](../../../jiuwenswarm/genesis_workbench/runtime_bridge.py#L9266)；无 `Host` 校验、无 `Sec-Fetch-Site` 校验 | **有缺口**：浏览器/DNS rebinding 页面可直接访问 127.0.0.1；借 MiniSkydive 的 Host+Origin+Sec-Fetch-Site 统一守卫补齐（§5.1）。Electron 桥已强（bearer token + 拒绝任何带 Origin 的请求，[`browser_panels.cjs:47`](../../../jiuwenswarm/channels/desktop/electron/browser_panels.cjs#L47)），保持不动 |
| web 通道处理器同源规则 | [`_is_same_origin`](../../../jiuwenswarm/genesis_workbench/router.py#L62) 检查 `Sec-Fetch-Site`（允许 `same-site/none`）与 Origin/Host；仅对写方法生效（[`:152`](../../../jiuwenswarm/genesis_workbench/router.py#L152)）；`/api/genesis/workbench/runtime/*` 由 [`app_web.py:3546`](../../../jiuwenswarm/channels/web/app_web.py#L3546) 代理到 agent server，代理转发 Origin 且把 `Host` 设为浏览器外部 Host | 守卫设计需与本代理拓扑兼容：Host 为 loopback、Origin 与外部 Host 一致时须放行；保留 localhost↔127.0.0.1 等价与 Vite 开发代理 |
| `transform.py` 子进程编码 | [`execute_unprivileged_transform`](../../../jiuwenswarm/genesis_automation/runner.py#L58) 以 `subprocess.run([...], text=True)` 读取 stdout/stderr（[`:78-81`](../../../jiuwenswarm/genesis_automation/runner.py#L78)），没有 `encoding`/`errors`；env 剥离仅去掉 CDP/模型/密钥（[`:44`](../../../jiuwenswarm/genesis_automation/runner.py#L44)），不重设 `PYTHONUTF8/PYTHONIOENCODING`。仓内 [`lock.py:338-350`](../../../jiuwenswarm/instance_manager/lock.py#L338) 已记录同类陷阱（`tasklist` 在 `PYTHONUTF8=1` 下解码失败）并显式固定了 codec | **小修**：固定 UTF-8 契约或回退解码（§5.2），避免中文 stderr 触发解码异常/乱码 |
| 运行产物留存 | `RunStateStore` 以 `get_workspace_root_dir()/workbench/runs` 为根（[`run_state.py:66-71`](../../../jiuwenswarm/genesis_automation/run_state.py#L66)），每次运行创建 `data/` 与 `artifacts/`（[`:127-128`](../../../jiuwenswarm/genesis_automation/run_state.py#L127)）；`genesis_automation` 路由只有导出/归档/下载/运行，无清理（[`router.py:295-645`](../../../jiuwenswarm/genesis_automation/router.py#L295)）；[`storage_manager.py`](../../../jiuwenswarm/genesis_workbench/storage_manager.py#L157) 只遍历会话目录，不覆盖 `workbench/runs` | **中等缺口（条件性）**：长期定时运行会持续累积；参考滞回低水位留存，仅清可再生 `data/artifacts`（§5.3） |
| 等待与观测新鲜度 | `browser.wait_for` 只允许可验证的可见性状态，`network_idle` 直接判 `WAIT_NETWORK_IDLE_UNVERIFIABLE`（[`automation_runner.py:3388-3389`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L3388)）；观测有 `bindingId/seq/queryGeneration/documentGeneration` 票据；抽取回执用 `correlationId` 防陈旧（[`validate_extract_receipt`](../../../jiuwenswarm/genesis_workbench/extraction_contract.py#L261)） | WorkPal 已更严格；MiniSkydive 的"动作后新鲜帧 + 陈旧告警"仅作印证，不新增机制 |
| 验证门禁与循环 | `TurnEvidence` 为确定性证据核对（[`verification.py:240`](../../../jiuwenswarm/genesis_workbench/verification.py#L240)，无 LLM 裁判）；`ActionLoopGuard`、`RecoveryBudget` 限制循环与重试（[`recovery_policy.py`](../../../jiuwenswarm/genesis_workbench/recovery_policy.py)）；自愈票据 TTL 120s、作用域受限（[`issue_active_heal`](../../../jiuwenswarm/genesis_workbench/heal_protocol.py#L84)） | WorkPal 更严格；不引入 LLM 复核者进 v2.1 |
| 安全隔离 | `transform.py` 凭据剥离 + SHA-256 完整性校验 + 独立子进程（[`runner.py:58`](../../../jiuwenswarm/genesis_automation/runner.py#L58)）；Electron 桥 bearer + 拒绝浏览器 Origin | WorkPal 强于 MiniSkydive 的正则 denylist bash（[`bash_tool.py:195`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/MiniSkydive/src/skydive_agent/actions/bash_tool.py#L195)），保持不借鉴 |
| 失败经验沉淀 | 自愈票据仅当场生效，无 episode 持久化/聚合/修订提案（现状文档 §9.3） | 已有 Skyvern 调研 P0-2 立项方向；MiniSkydive 仅补充证据时间轴/召回形态（§5.4.1），不另立项目 |

### 2.3 与本文直接相关的现状缺口（去重后）

- **G-A（本文新增，P0）**：FastAPI workbench 路由缺统一 `Host`/`Origin`/`Sec-Fetch-Site` 守卫，GET 数据面暴露于 DNS rebinding。
- **G-B（本文新增，P1）**：`transform.py` 子进程输出编码未做跨平台固定，Windows 中文环境/环境变量组合下有解码风险。
- **G-C（本文新增，P2 条件性）**：`workbench/runs` 运行产物无留存策略。
- 其余涉及分页、自愈分档、episode 沉淀、资产台账、回归基线、输出契约等缺口均已被 Skyvern / Stagehand / Midscene / qz-browser-agent / workflow-use / page-agent 调研覆盖，本文不重复。

---

## 3. MiniSkydive 调研结果

### 3.1 项目定位、规模与基线

- **定位**：开源的 Skydive 风格"You Speak, I Act"桌面 Agent——7×24 常驻，监听语音（本地 VAD + SenseVoice ASR）与屏幕变化（ScreenCaptureKit / GDI / X11），用**有视觉能力的 LLM**输出逐行文本命令，直接注入 OS 鼠标键盘事件；主打实时全双工交互（话未说完先动手）、快执行 + 慢思考、跨软件电脑记忆。README 自报在 OSWorld-Verified / Skydive-Arena / OmniInteract 上取得领先，但本文未复现、不将其作为选型依据。
- **平台**：macOS 原生体验最佳（SwiftUI + ScreenCaptureKit + Metal 覆盖层）；Windows/Linux/Android 为 preview（README 明示）。
- **规模**：`src/skydive_agent/` 34 个 Python 文件、16,684 行（`wc -l`）；测试 21 个文件、约 170 个用例；`git HEAD ea82529`。
- **与 WorkPal 相关的能力面核查**：无 DOM、无选择器、无流程/步骤定义、无分页/循环/条件、无录制回放、无经验沉淀/自愈补丁、无写账本/幂等、无数据抽取契约（`grep -rni "pagination|paginate|next_page|workflow|replay|record.*macro|learn.*task" src/skydive_agent/` 无结果）。
- **运行形态**：本地 daemon（FastAPI/Starlette，`127.0.0.1:8790`，无登录，靠 [`LocalOriginGuard`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/MiniSkydive/src/skydive_agent/api/security.py#L90) 拦浏览器跨站请求）+ 桌面原生客户端（WebSocket）+ MCP stdio 服务（4 个粗粒度工具）+ 通用 Skill 包。

### 3.2 模块结构与两条数据流

```text
src/skydive_agent/
├── agent/
│   ├── runtime.py        1862 行：主循环（fast 流式执行 → post-burst 低思考复核 → 工具召回/bash）
│   ├── reflector.py       305 行：严格 3 键 JSON 复核器（task_completed / should_continue / next_action_plan）
│   └── prompts.py         172 行：FAST_ACTION / LOW_THINK_REFLECT 双模式共享不可变 system prompt
├── context/
│   ├── memory.py          482 行：共享 append-only 多轮 KV-Cache 记忆（钉住前缀 + 滞回块压缩 + 预填充）
│   └── history_store.py  1086 行：history.txt + events.jsonl + frames/ 时间轴，时间窗/序号/关键词召回，帧留存
├── llm/
│   ├── client.py          512 行：OpenAI 兼容视觉模型双模调用（关闭/开启思考、JSON、图去重、救援、预填充）
│   └── realtime_bridge.py 801 行：OpenAI Realtime / Gemini Live 双向音视频（本文不涉及）
├── actions/
│   ├── parser.py          562 行：逐行自由文本命令语法 + 零 LLM 快路径
│   ├── executor.py        914 行：macOS Quartz 执行器 + 坐标/多屏换算 + DryRun
│   ├── windows_executor.py 1439 行：Win32 SendInput + DPI + UIPI 完整性校验
│   ├── linux_executor.py / android_executor.py：X11 / ADB
│   └── bash_tool.py       260 行：慢思考模型的受控 bash（危险命令正则 + 超时 + 输出解码回退）
├── audio/                 VAD / ASR / TTS / mic（本文不涉及）
├── api/
│   ├── server.py          815 行：Starlette HTTP/WS + 多会话管理 + 配置热切
│   ├── skydive_session.py 1862 行：App 会话、TTS/打断、任务记录、早期预执行、屏幕监听
│   └── security.py        208 行：LocalOriginGuard（纯 ASGI，HTTP+WS 跨站/DNS rebinding 守卫）
├── mcp_server.py          455 行：stdio MCP（截图/动作/打开/委派），含 Windows 管道修复
└── config.py / cli.py / types.py
```

两条主数据流：

1. **实时任务流**：语音/文本 → VAD+ASR（或直接文本）→ `submit_text` → `_run_goal`：
   - **Fast 阶段**（[`runtime.py:1018-1567`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/MiniSkydive/src/skydive_agent/agent/runtime.py#L1018)）：`stream_fast_action` 无思考流式输出，[`LineActionParser`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/MiniSkydive/src/skydive_agent/actions/parser.py#L384) 逐行产出命令并**边流式边执行**；每步只允许一个 UI 动作；动作后捕获**晚于动作时间**的新帧（[`_capture_post_action_frame`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/MiniSkydive/src/skydive_agent/agent/runtime.py#L479)）并画红叉落点，再继续；直到 `done/escalate/循环/无动作/突发上限`。
   - **Slow 阶段**（[`runtime.py:1569-1825`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/MiniSkydive/src/skydive_agent/agent/runtime.py#L1569)）：`PostActionReflector` 低思考严格 JSON 复核任务是否真正完成、是否继续、下一步计划；必要时在 `next_action_plan` 中发出 `recall_history ...` / `run_bash ...` 工具指令，把历史操作 + 均匀采样截图或命令输出作为证据再次复核（最多 `slow_max_tool_rounds=12` 轮），然后回到 Fast 执行计划。
2. **记忆/历史流**：每次截图、用户输入、动作结果、复核 JSON、召回、bash 全部按毫秒时间戳追加到 `runs/<session>/history.txt`（人读）与 `events.jsonl`（结构化，带事件序号与 writer_id），截图落 `frames/`；长会话按窗口阈值做**只追加 + 滞回压缩 + 后台预填充**；慢思考可按时间窗/轮次/截图序号/关键词召回并附上均匀采样截图；重启后由 `build_startup_digest` 注入最近交互摘要（`persistent_desktop_memory`）。

### 3.3 核心机制一：快执行 + 低思考严格 JSON 复核（双模共享不可变前缀）

**设计要点**：

- 同一部署模型、同一份不可变 system prompt（[`prompts.py:70-145`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/MiniSkydive/src/skydive_agent/agent/prompts.py#L70)），用请求参数切换两种模式：Fast 关思考流式输出（[`build_fast_action_payload`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/MiniSkydive/src/skydive_agent/llm/client.py#L243)），Slow 低思考 + `response_format=json_object`（[`build_low_reflect_payload`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/MiniSkydive/src/skydive_agent/llm/client.py#L265)）。
- 复核输出是严格 3 键 schema（[`ReflectionDecision`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/MiniSkydive/src/skydive_agent/types.py#L76)）：`task_completed / should_continue / next_action_plan`；解析器容忍 Markdown 围栏与旧键别名，但**失败即 fail-closed**：有内容但非法 → `should_continue=false`（暂停而非盲重试）；空内容但有 reasoning → 继续看当前画面（[`reflector.py:277-291`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/MiniSkydive/src/skydive_agent/agent/reflector.py#L277)）。
- 复核提示强调"**不允许橡皮图章**"：必须从最新截图验证全部目标真的发生；刚通过 `run_bash`/`recall_history` 得到答案但尚未 `say` 给用户时必须继续输出。`loop_note` 会把循环检测（1/2/3 步周期，[`_detect_cycle`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/MiniSkydive/src/skydive_agent/agent/runtime.py#L1011)）、连续 wait、fast 放弃 `noop` 等异常显式告知复核者，要求换策略。
- 复核模型思考期间后台仍在录制画面变化（[`runtime.py:1599-1637`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/MiniSkydive/src/skydive_agent/agent/runtime.py#L1599)），思考结束后把期间新增帧附给下一轮 Fast，避免动态页面"想完就过期"。
- KV-cache 工程（供参考，不建议 WorkPal 照搬）：system prompt 字节稳定 + 严格 user/assistant 交替 + 只追加；窗口超 90% 时仅驱逐钉住前缀之后、最新的前 `(user,assistant)` 对到 50%，插入一条压缩摘要对；空闲时后台 `prefill_cache` 预热 fast/slow 两棵前缀树；静默监听 `noop` 用 `messages_with_ephemeral_user` 构造临时探针，不污染滚动历史（[`memory.py:81-482`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/MiniSkydive/src/skydive_agent/context/memory.py#L81)）；公网 WAN API 在任务结束后 `prune_old_images(keep_recent_frames=3)` 只剥离旧图字节、保留 `history.txt` 中的序号引用（[`memory.py:326`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/MiniSkydive/src/skydive_agent/context/memory.py#L326)）。

**客观评价**：对"实时、单用户、自建 vLLM/SGLang 前缀缓存、视觉闭环"场景是很优雅的设计；但它的前提是**每一步都依赖模型判断与截图**，与 WorkPal "重复业务零 LLM、写路径证据契约、模型不提升可信等级"的原则相反。可借鉴的是**协议纪律**（严格 schema、fail-closed、把循环/异常注记给复核者），不是双模架构本身。

### 3.4 核心机制二：共享 append-only 记忆与历史时间轴召回

**设计要点**（[`history_store.py`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/MiniSkydive/src/skydive_agent/context/history_store.py)）：

- **双格式归档**：`history.txt`（人读时间轴，带毫秒时间戳）+ `events.jsonl`（结构化：`idx`、`event_id`、`writer_id`、`ts`、`kind` 及字段）；截图独立文件 `frames/seq_XXXX_label_timestamp.jpg`，不把大图塞进事件流。
- **时间/索引/关键词三种召回**（[`recall_window`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/MiniSkydive/src/skydive_agent/context/history_store.py#L976)，[`parse_recall_directive`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/MiniSkydive/src/skydive_agent/context/history_store.py#L291)）：支持 `HH:MM:SS HH:MM:SS`、`last 5m`、`turns A-B`、`seq A-B`、日期与关键词；解析时间窗时处理**跨午夜与多日锚点**（[`_resolve_time_window`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/MiniSkydive/src/skydive_agent/context/history_store.py#L196)，测试见 `tests/test_recall_time_window.py`）。
- **均匀采样证据帧**（[`_sample_evenly`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/MiniSkydive/src/skydive_agent/context/history_store.py#L275)）：多帧召回默认最多 4 张、按时间轴均匀取样，文本最多 80 行并给出截断提示，兼顾证据覆盖与 token 预算。
- **跨重启摘要**（[`build_startup_digest`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/MiniSkydive/src/skydive_agent/context/history_store.py#L844)）：只取最近 12 轮、2400 字符的文本摘要注入启动；`session_index` 给出时间范围、条目数与最近用户目标。
- **有界帧留存**（[`FrameRetentionPolicy`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/MiniSkydive/src/skydive_agent/context/history_store.py#L33)、[`prune_frames`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/MiniSkydive/src/skydive_agent/context/history_store.py#L537)、[`_maybe_prune_frames`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/MiniSkydive/src/skydive_agent/context/history_store.py#L622)）：按文件数（默认 4000）、总字节（1 GiB）、年龄三个维度；最低保留 `min_keep`（≥1，保证刚保存的帧不删）；超限后清理到 85% 低水位避免每次采集都扫描目录；热路径用计数的摊销 O(1) 判断；读取端对已被清理的帧**优雅降级**（`_load_frame_from_line` 返回 None，召回跳过，见 `tests/test_frame_retention.py:142`）。

**对 WorkPal 的适配性**：WorkPal 不应引入"7×24 屏幕时间轴"或跨软件记忆（定位不同），但**存储与召回形态**对两处有参考价值：(a) Skyvern P0-2 的失败 episode 存储；(b) 未来若做运行证据回放。见 §5.4.1。

### 3.5 核心机制三：本地回环服务的跨站与 Host 守卫（LocalOriginGuard）

**设计要点**（[`security.py:1-208`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/MiniSkydive/src/skydive_agent/api/security.py#L1)）：本地服务监听 `127.0.0.1` 且无登录，任何浏览器页面都能访问，因此用**纯 ASGI 中间件**在路由前拦截（同时覆盖 HTTP 与 WebSocket）：

- `Host` 必须是 `localhost`、IP 字面量或显式白名单，**阻断 DNS rebinding**（请求带攻击者域名 Host）；
- `Origin` 存在时必须等于自身来源或显式 `allowed_origins`，**`Origin: null` 一律拒绝**（sandboxed iframe / `file://` / 不透明重定向）；
- `Sec-Fetch-Site` 非 `same-origin/none` 一律拒绝（覆盖不带 Origin 的跨站子资源 GET），但放行顶层 GET 导航；
- 原生客户端（macOS/Windows/Linux 客户端、MCP、curl、Python 脚本）不发 `Origin`/`Sec-Fetch-*`，不受影响；
- 拒绝时返回 403 JSON（WS 在 `accept` 前关闭为 1008），日志最多记 50 条防止刷屏；允许列表可用环境变量扩展。
- 测试见 `tests/test_security_guard.py`（跨站 POST、跨站命令/关机、跨站 WS、DNS rebinding Host、跨站子资源 GET、原生与内置 console 放行、allowed_origins 配置）与 `tests/test_local_api_attack_chain.py`（"改配置指向攻击者 → 窃取 API key"整链被拦截）。

**客观评价**：这是本次调研中**对 WorkPal 最有直接价值的片段**——小而完整、无依赖、安全边界清晰，且恰好命中 WorkPal FastAPI workbench 路由的现状缺口。

### 3.6 其他机制速览（含局部片段价值）

| 机制 | 源码位置（相对 `src/skydive_agent/`） | 要点 | 对 WorkPal 的用途 |
|---|---|---|---|
| 动作后新鲜帧不变式 | `agent/runtime.py:479-538`、`:1427-1432` | 验证帧必须晚于动作时间；取不到新帧返回 `is_fresh=False` 并在下一轮提示"不要盲目重试 toggle，先 wait"；期间变化帧另行附上 | 与 WorkPal 观测票据/抽取 `correlationId` 同构，属**印证**，不需新增 |
| 带屏蔽区域的视觉像素差 | `agent/runtime.py:897-914` | 下采样 64×36 灰度，屏蔽菜单栏时钟与悬浮栏后计变化 tile 比例，阈值 0.015 触发监听/记录 | 仅适用于非 DOM 内容（canvas/PDF/跨域 iframe）的辅助变化率；当前**暂缓** |
| 循环检测 | `agent/runtime.py:1011-1016` | 最近动作签名 1/2/3 周期重复即触发复核 | WorkPal [`ActionLoopGuard`](../../../jiuwenswarm/genesis_workbench/recovery_policy.py) 更强（预算+分类+防循环），**不借鉴** |
| 零 LLM 快路径 | `actions/parser.py:540-562` | 明确清屏/打开固定站点/应用可零模型直接执行；半句预执行前有破坏性动词黑名单拦截，不安全动作延迟到最终语音 | "确定性优先 + 可逆动作才允许抢先"与 WorkPal 既有确定性选源/配方方向一致，**印证** |
| 严格交替的救援指令拼接 | `llm/client.py:52-71` | 复核思考耗尽 `max_tokens` 未产出 JSON 时，把"只输出 JSON"指令**合并进最后一条 user 消息**而不是新加一条 user（Qwen 等模板会 400）；`tests/test_llm_rescue_alternation.py` | 模型网关适配小贴士：任何"重试/纠偏追加提示"都应合并到末条 user，避免连续 user 报错（按需参考） |
| 图像去重代理 + 故障切换 | `llm/client.py:154-196`、`:299-363` | 检测 `_dedup_health` 后把已上传 base64 图替换为 `cache://<sha256>`；502/503/504 与连接错误自动切备用 base_url；固定温度模型 400 自动省略 `temperature` 重试一次 | 属模型调用韧性层，已由 [Midscene 调研 §6.2](./开源项目-Midscene调研与WorkPal应用助理自动化优化建议_2027-01-01.md) 覆盖；WorkPal 走企业网关，不另做 |
| 受控 bash | `actions/bash_tool.py:17-22`、`:195-260` | 危险命令正则（含 Windows `rd /s`、PowerShell `Remove-Item -Recurse` 引号展开视图）+ 超时 + 输出限长 | WorkPal `transform.py` 子进程隔离（剥离凭据 + 哈希校验 + 无浏览器特权）**更强**；但 `decode_process_output`（`:112-137`，UTF-8→OEM→ANSI）可借（§5.2） |
| Windows 平台适配 | `actions/windows_executor.py:112-139`、`:1004-1058` | Win32 ABSOLUTE 归一化、多显示器虚拟桌面边界、Per-Monitor DPI、UIPI 完整性标签检查与提示（拒绝给高完整性窗口注入） | WorkPal 明确不做坐标点击/OS 注入，**不借鉴**；仅说明像素方案的平台成本 |
| 自由文本命令语法 | `actions/parser.py:223-346`、`:384-429` | 面向流式输出的容错行语法（含 DSML/折叠坐标/引号/选项），`LineActionParser` 增量消费 | WorkPal 使用结构化工具/JSON ABI，比自由文本语法更可靠，**不借鉴** |
| 任务记录与终态枚举 | `api/skydive_session.py:965-1097` | `completed/max_steps/paused/error/cancelled/superseded` 区分"被新输入取代"与取消，任务记录带 notes | WorkPal `decide_run_status` 已覆盖；"superseded 单列"可作未来 UI 文案参考（不立项） |
| MCP 服务与插件包 | `mcp_server.py:36-154`、`:382-438`；`plugin/skydive-computer-use/` | 4 个粗粒度工具（截图/动作/打开/委派），`dry_run` 参数，动作后默认回截图；Windows stdin 用线程读避免 Proactor 阻塞 | WorkPal MCP 工具面更细且带策略闸门；Windows stdio 修复仅在未来新增 Python MCP stdio 服务时参考 |
| 评测基建 | `skydive-arena/` | 13 个受控任务、非阻塞世界时钟、程序化千分制判分 | 评测方法可参考；WorkPal 回归夹具已在其他调研中立项，不重复 |
| 实时语音/视觉流 | `audio/*`、`llm/realtime_bridge.py`、`api/skydive_session.py:1624-1790` | VAD/ASR/TTS、OpenAI Realtime/Gemini Live 双工、主动屏幕监听、打断/半句预执行 | 当前定位明确排除；未来仅考虑语音触发入口（见 §6.5） |

### 3.7 强项（客观）

1. **实时交互工程完成度高**：流式边生成边执行、可打断等待、语音打断软暂停、半句安全预执行、思考期间后台录帧、动作后新鲜帧校验——围绕"低延迟且不误操作"的细节非常完整。
2. **本地回环安全守卫扎实**：Host/Origin/Sec-Fetch-Site 三位一体 + HTTP/WS 同路径 + 原生客户端零影响，测试覆盖攻防链。
3. **上下文与记忆纪律**：不可变 system prompt、严格交替、只追加、钉住前缀、滞回压缩、静默探针不落历史、公网 API 旧图字节剥离——在自建前缀缓存模型上是教科书式优化；且测试直接断言 `100%` 前缀命中、`0` 驱逐、中断保留前缀（`tests/test_memory_and_history.py:59/98/206`）。
4. **异常语义清晰**：复核 JSON fail-closed、陈旧帧显式告警、任务终态区分 cancelled/superseded；不过度自信。
5. **代码小、注释解释"为什么"**：34 个文件、1.67 万行即可实现完整桌面多端 Agent；模块边界清楚（actions/agent/context/llm/api/audio）。
6. **可测试性好**：大量纯函数与注入点（`executor`、`frame_provider`、`llm` 可注入），不变式测试命名直接写结论。

### 3.8 弱项与风险（附证据）

1. **无确定性、无业务数据准确性保障**：纯截图坐标定位（`executor.py:302-520`、`windows_executor.py:1198+`），无 DOM 语义、无多策略求交、无坐标校准兜底；页面缩放/DPI/多屏/滚动动画都会影响命中；README 自认 Windows/Linux/Android 仅 preview。
2. **无流程资产与经验沉淀**：任务是一次性循环（`max_steps_per_task=36`），没有可复用步骤定义、变量/参数化、分页/循环/条件、录制回放、版本与回滚；"记忆"只是历史时间轴，不是可执行能力。
3. **无写入安全与审计**：没有账本、幂等键、业务回查、确认票据、试跑门禁；写操作是否成功只靠下一张截图和 LLM 判断；中断/崩溃后无法证明副作用是否发生；`Recovery` 仅"提示模型不要重试 toggle"。
4. **LLM 成本高且不可审计**：每个动作都要一张截图 + 一次前向，每个突发结束还要低思考复核（可能再带多轮 recall/bash 复核）；7×24 主动监听持续消耗；对公网 API 还要靠剥离旧图字节缓解成本（`memory.py:326`、`runtime.py:1827-1838`）。业务批处理场景完全不可接受。
5. **安全边界弱于 WorkPal**：本地 API 无登录（文档明示需保持 loopback）；bash 安全靠正则 denylist（可被编码/脚本绕过，只做尽力防护）；无凭据零出站/外发分区/同源写审批；权限依赖 OS 辅助功能/屏幕录制。
6. **历史存储无界增长**：`history.txt`/`events.jsonl` 只追加、无压缩/清理（仅 `frames/` 有留存）；单文件索引解析使用 mtime+size 缓存但每次召回仍全量读文本；7×24 会话后段性能与体积会退化。
7. **平台与实时强耦合**：架构与提示词大量为实时语音/连续屏幕设计（`prompts.py` 长模板、`skydive_session` 1862 行），Windows/Linux 端维护成本高（`windows_executor.py` 1439 行），且与浏览器业务系统无关。
8. **可移植性差**：KV-cache 优化、救援、温度兼容等深度绑定自建 vLLM 式部署与特定模型模板；公网/网关代理下收益与稳定性都打折。

### 3.9 值得精读的局部源码片段

| # | 片段 | 位置 | 为什么值得看 | WorkPal 是否可用 |
|---|---|---|---|---|
| 1 | `LocalOriginGuard` 纯 ASGI 守卫 | `src/skydive_agent/api/security.py:90-208` | Host/Origin/Sec-Fetch-Site 三检查 + WS 同路径 + 原生客户端零影响 + 日志限流；配套 `tests/test_security_guard.py`、`tests/test_local_api_attack_chain.py` | **是（P0，适配后移植，§5.1）** |
| 2 | Windows 子进程输出解码回退 | `src/skydive_agent/actions/bash_tool.py:112-137` | UTF-8 优先、再按 OEM/ANSI 回退，避免中文 Windows 管道乱码/解码异常 | **是（P1，小修，§5.2）** |
| 3 | 有界留存策略与低水位滞回 | `src/skydive_agent/context/history_store.py:33-69`、`:537-632` | count/bytes/age 三维 + `min_keep` + 85% 低水位 + O(1) 热路径计数；读取端容忍已清理证据（`tests/test_frame_retention.py:142`） | **部分（P2，只借算法与约束，§5.3）** |
| 4 | 均匀采样证据帧 + 窗口召回 | `src/skydive_agent/context/history_store.py:275-288`、`:976-1066`、`_resolve_time_window :196-272` | 给复核/诊断提供"有覆盖、有上限"的证据集；跨午夜/多日时间窗解析有完整测试 | **设计参考（§5.4.1，并入 episode）** |
| 5 | 双格式 append-only 时间轴 | `src/skydive_agent/context/history_store.py:494-511`、`:634-761`、`HISTORY_RECALL` 日志 | 人读文本 + 结构化 JSONL 各司其职；事件带稳定 `idx` 与 `writer_id` 便于多写者与回溯 | 设计参考（同上） |
| 6 | 严格 3 键复核 schema 与 fail-closed 解析 | `src/skydive_agent/types.py:76-85`、`src/skydive_agent/agent/reflector.py:18-40`、`:277-291` | 低思考裁判的 schema 纪律；非法 JSON 有内容→停、空内容→看画面；`loop_note` 注入 | 参考（未来可选，不立项） |
| 7 | 不可变前缀 + 滞回块压缩 + 静默探针 | `src/skydive_agent/context/memory.py:81-482` | append-only 与窗口预算的细致权衡；`messages_with_ephemeral_user` 让轮询不污染历史 | 理念参考；不改造 WorkPal 探索链 |
| 8 | 动作后新鲜帧 + 陈旧告警 | `src/skydive_agent/agent/runtime.py:479-538`、`:1427-1432` | 把"证据必须晚于动作"做成硬不变式并在取不到时显式告知模型 | 印证 WorkPal 现有观测票据方向 |
| 9 | 带屏蔽区域的视觉差 | `src/skydive_agent/agent/runtime.py:897-914` | 64×36 缩略图 + 屏蔽固定 UI 区域 + tile 比例阈值，成本极低 | 暂缓（仅非 DOM 内容兜底） |
| 10 | 严格交替的救援拼接 | `src/skydive_agent/llm/client.py:52-71` | 防止严格模板下追加纠偏消息触发 user/user 400 | 可选小贴士 |
| 11 | 不变式测试组织方式 | `tests/test_memory_and_history.py:59-342`、`tests/test_runtime_and_watch.py:792-879`、`tests/test_security_guard.py:56-160` | 测试名直接写业务不变式（100% 前缀命中、零驱逐、中断保留、陈旧帧告警、DNS rebinding） | 方法论参考 |

---

## 4. 逐项对比：WorkPal vs MiniSkydive

| 维度 | WorkPal 应用助理 | MiniSkydive | 结论 |
|---|---|---|---|
| 定位 | 政企浏览器业务自动化引擎（探索 + 确定性 + 经验沉淀） | 个人实时全双工桌面 Agent（语音+屏幕+坐标） | 类别不同；不交集 |
| 执行确定性 | v2.1 0-LLM 解释器 + `wb-*` 回放；模型预算为 0 | 每步依赖 VLM 截图判断，无确定性路径 | **WorkPal 明显更强** |
| 定位方式 | DOM 多策略集合求交 + 遮挡/可达性检测；禁坐标/XPath | 像素坐标 + 截图视觉校准 | **WorkPal 对业务系统更稳**；MiniSkydive 仅适合任意桌面 GUI |
| 等待/同步 | `wait_for` 仅可验证状态；拒绝 `network_idle`；页切换靠页码+行键证明 | 固定 `post_action_settle_ms` + 新鲜帧等待 + 事件驱动 wait（依赖实时流） | WorkPal 更严格；实时事件等待不适用 |
| 分页 | `next_button` + 页码/行键/总量连续性证明链 | 无 | **WorkPal 独有，远强** |
| 循环/条件 | `table.for_each_row`、`dataset.for_each`、三值 `flow.if` | 仅 `while step < max_steps` 的 Agent 循环 | **WorkPal 远强** |
| 数据抽取 | `FieldReading` value/gap 契约、required、correlationId、导出防注入 | 无抽取契约（仅视觉读屏） | **WorkPal 远强** |
| 写入安全/审计 | RowLedger 两阶段 WAL、WriteContract、确认票据、试跑证据、未知不重派 | 无（截图目视确认 + 提示词约束） | **WorkPal 远强** |
| 恢复/自愈 | 行级续跑、heal 票据、作用域策略、历史修订恢复 | 无任务级恢复；仅断线重连/会话续接 | **WorkPal 远强** |
| 经验沉淀 | 示教→v2.1 草稿、ObservedRecipe、wb-* 技能、callable flows | 无；历史仅记忆不可执行 | **WorkPal 远强** |
| 安全隔离 | 单 CDP、域名白名单、凭据零出站、transform 剥离+哈希、外发分区、Electron 桥 token+拒 Origin | 本地 API 有跨站/Host 守卫（强于 WorkPal FastAPI 路由层）；bash 仅正则 denylist | **各有亮点**：WorkPal 隔离更强；**本地 API 守卫 WorkPal 需补**（§5.1） |
| 观测/诊断 | 回执 counters、账本/抽取导出、运行态、诊断日志 | history.txt/events.jsonl + 任务记录，但无账本/回执/回放 | **WorkPal 更强** |
| 上下文/成本工程 | 探索链有观测票据/预算；v2.1 无模型调用 | 共享前缀缓存 + 压缩 + 预填充 + 静默探针 + 公网旧图剥离，为自建 VLM 深度优化 | 各有侧重；**不照搬** |
| 实时交互 | 明确不做实时语音/屏幕流 | 核心卖点：流式边生成边执行、打断、半句预执行、双工音视频 | MiniSkydive 强，但**不在 WorkPal 当前范围** |
| 评测 | 82+70+3 测试文件（合成夹具）、G 批契约测试；无真实站点端到端 | 170 用例 + Skydive-Arena/OSWorld；偏研究评测 | 方法论互参；不迁移 benchmark |

**一句话**：MiniSkydive 的"实时性"与"视觉通用性"是 WorkPal 主动放弃的权衡；WorkPal 的"确定性/证据/写安全/沉淀"是 MiniSkydive 的结构性缺失。除 §5 列出的外围补丁与设计参考外，**没有需要在自动化主干上向 MiniSkydive 学习的内容**。

---

## 5. 优化建议（按功能定位与最佳实践排序）

### 5.1 P0-1 本地回环 API 统一跨站/Host 守卫（借 MiniSkydive `LocalOriginGuard`）

**问题与证据**：

- agent server 监听 `127.0.0.1`、无登录（[`agent_http_server.py:27`](../../../jiuwenswarm/server/agent_http_server.py#L27)、[`:176`](../../../jiuwenswarm/server/agent_http_server.py#L176)），workbench 路由的准入只有"客户端是 loopback"（[`_require_local_personal_runtime`](../../../jiuwenswarm/genesis_workbench/runtime_bridge.py#L8202)，DNS rebinding 页面同样以 loopback 客户端身份到达）和"POST 且带跨站 Origin 时拒绝"（[`_require_same_origin`](../../../jiuwenswarm/genesis_workbench/runtime_bridge.py#L8206)，只在 `Origin` 存在时比对，且无 `Host` 检查）。
- **GET 任务/数据面没有同源依赖**：`/run-definition`、`/history-artifact`、`runs/{run_id}`、`ledger`、`extracted/export`、`ledger/export`、`/task-drafts`、`/observed-recipes` 等（例：[`runtime_bridge.py:8319`](../../../jiuwenswarm/genesis_workbench/runtime_bridge.py#L8319)、[`:9098`](../../../jiuwenswarm/genesis_workbench/runtime_bridge.py#L9098)、[`:9230`](../../../jiuwenswarm/genesis_workbench/runtime_bridge.py#L9230)、[`:9266`](../../../jiuwenswarm/genesis_workbench/runtime_bridge.py#L9266)）。恶意网页只需把自己的域名 DNS 重绑定到 `127.0.0.1`，即可用 `fetch(http://自己的域名:端口/api/v1/genesis/workbench/...)` 读取响应（Host 是攻击者域名，服务端不校验），获取会话历史、任务草稿、抽取导出的业务数据。
- 对照：Electron 的非公开目标解析/自动化桥已校验 `Origin` 必须不存在且携带 bearer token（[`browser_panels.cjs:47`](../../../jiuwenswarm/channels/desktop/electron/browser_panels.cjs#L47)），保持；web 通道处理器已有同源函数（[`router.py:62`](../../../jiuwenswarm/genesis_workbench/router.py#L62)），但只用于 HTTP handler 且允许 `same-site`，不能覆盖 FastAPI 路由。

**建议做法**（改动小、无契约变化）：

1. 新增一个纯 ASGI 中间件（建议放 `jiuwenswarm/genesis_workbench/local_origin_guard.py`，遵循 `genesis_*` 隔离约定），只在 workbench 本地个人版路由挂载（或在 `register_workbench_http_routes` 处对 `/api/v1/genesis/workbench` 前缀生效）；按 MiniSkydive 的三检查实现，并做以下**WorkPal 适配**：
   - `Host`：必须为 `localhost`、`127.0.0.1`、`[::1]`、IP 字面量或配置白名单；保留端口校验；否则 403。这是阻断 DNS rebinding 的关键。
   - `Origin`：存在时必须与请求自身 origin 一致（含自管环境变量/配置允许列表）；`Origin: null` 拒绝；**保留现有 `localhost ↔ 127.0.0.1` 等价放行**（对应 [`router.py:62-80`](../../../jiuwenswarm/genesis_workbench/router.py#L62) 与桌面/开发代理拓扑）。
   - `Sec-Fetch-Site`：非 `same-origin`/`none` 拒绝；顶层 GET 导航放行（避免用户直接粘链接/刷新受影响）；原生客户端无这些头自然放行。
   - 拒绝统一 `403`，`detail` 用稳定错误码（如 `FORBIDDEN_ORIGIN` / `UNTRUSTED_HOST`），与既有错误风格一致；日志限流。
2. **代理拓扑核对**（重要）：`/api/genesis/workbench/runtime/*` 由 [`app_web.py:3546`](../../../jiuwenswarm/channels/web/app_web.py#L3546) 代理到 agent server，[`_proxy_http`](../../../jiuwenswarm/channels/web/app_web.py#L940) 会转发浏览器 `Origin` 并把 `Host` 设为外部 Host（loopback）。因此正常浏览器经代理访问时 `Host` 为 `127.0.0.1:5173`、`Origin` 为 `http://127.0.0.1:5173`，守卫应放行；Vite 开发代理与 `localhost` 混用场景需用例覆盖。
3. **不动** Electron 桥的 bearer + 拒绝 Origin 机制；不改变 web 通道处理器现有 `_is_same_origin` 的写方法检查（可后续统一调用同一策略函数，但不强制）。
4. **测试**（照 `tests/test_security_guard.py` 与 `tests/test_local_api_attack_chain.py` 的场景清单）：
   - 跨站 `POST`/`PUT` 被拒（已由路由器覆盖，中间件回归）；
   - **跨站/rebinding `GET` 被拒**（新增覆盖，当前缺口）；
   - `Host: evil.example` 被拒（DNS rebinding）、`Origin: null` 被拒；
   - 跨站 WebSocket/SSE 被拒（若未来挂 WS）；
   - 原生客户端（无 Origin/Sec-Fetch-*）、`app_web` 代理、Electron 渲染调用、本地开发 `localhost/127.0.0.1` 互访保持可用。

**为什么不重做 `_require_same_origin`**：路由级依赖需要逐个路由维护、容易漏（现在 GET 就漏了）；统一中间件一次覆盖 HTTP+WS，新增路由自动生效，符合最佳实践。**折中**：若不想加中间件，至少给所有 GET 路由补同源依赖 + 增加 `Host` 校验；但那仍然容易漏，不推荐。

### 5.2 P1-1 Windows 下 `transform.py` 子进程输出编码契约（小修）

**问题与证据**：

- [`execute_unprivileged_transform`](../../../jiuwenswarm/genesis_automation/runner.py#L58) 用 `subprocess.run([...], capture_output=True, text=True)`（[`:78-81`](../../../jiuwenswarm/genesis_automation/runner.py#L78)）读子进程 stdout/stderr，没有固定 `encoding/errors`；[`build_unprivileged_transform_env`](../../../jiuwenswarm/genesis_automation/runner.py#L44) 只剥离 CDP/模型/密钥前缀，不设定子进程的 `PYTHONUTF8/PYTHONIOENCODING`。
- 仓内 [`lock.py:338-350`](../../../jiuwenswarm/instance_manager/lock.py#L338) 已经踩过并注释了同类陷阱：`text=True` 的编码来自 `io.text_encoding(None)`（未开 UTF-8 模式时是本地代码页，开启后是 UTF-8），当父/子编码不一致时读取线程抛 `UnicodeDecodeError`，对外表现可能只是空输出或崩溃。`transform.py` 的运行环境同样受 Windows 代码页、`PYTHONUTF8/PYTHONIOENCODING`（CLI 和 Linux 启动脚本都会设置）、技能脚本自身 `print` 非 ASCII 内容影响；失败时 `err_tail` 取 `proc.stderr or proc.stdout`（含中文报错）正需要可靠解码。
- MiniSkydive 的 [`decode_process_output`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/MiniSkydive/src/skydive_agent/actions/bash_tool.py#L112) 给出可直接借鉴的模式：先严格 UTF-8，失败后依次尝试 OEM 代码页与系统首选编码，最后 `errors="replace"` 兜底。

**建议做法**（3 行级改动）：

- 给 `subprocess.run` 显式加 `encoding="utf-8", errors="replace"`（若担心技能脚本输出非 UTF-8，则改为 `capture_output` 字节输出，复用仓内/新建一个 `decode_process_output` 同款 UTF-8→OEM→ANSI 解码函数）；
- 在 `build_unprivileged_transform_env()` 中为子进程设定 `PYTHONIOENCODING="utf-8"` 与 `PYTHONUTF8="1"`，把"transform 输出 UTF-8"变成**显式契约**（同步到技能模板/文档中的 `transform.py` 编写约定）；
- 单测夹具：模拟 `PYTHONIOENCODING=utf-8` 环境，脚本向 stderr 写中文并退出非零、向 stdout 打印含中文的 JSON 末行，断言不抛解码异常、`err_tail` 可读、返回字典正确。

**评估**：成本极小，纯 Windows 兼容与跨平台确定性提升；建议随最近一个 `genesis_automation` 批次顺带完成，不单独立项。

### 5.3 P2-1 运行产物滞回低水位留存（扩展 `storage_manager`，条件性）

**问题与证据**：

- 每次 `wb-*` 运行在 `get_workspace_root_dir()/workbench/runs/<run_id>/` 下创建 `data/`、`artifacts/`（[`run_state.py:66-71`](../../../jiuwenswarm/genesis_automation/run_state.py#L66)、[`:127-128`](../../../jiuwenswarm/genesis_automation/run_state.py#L127)），其中包含原始记录、Excel/报告交付物、下载文件等大文件；`genesis_automation` 路由没有删除/清理运行的入口（[`router.py:295-645`](../../../jiuwenswarm/genesis_automation/router.py#L295) 仅导出/归档/下载/查询）。
- WorkPal 现有 [`storage_manager.py`](../../../jiuwenswarm/genesis_workbench/storage_manager.py#L157) 只遍历并清理**会话目录**；`workbench/runs` 不归它管理。当前 `auto_cleanup` 默认关闭（[`:18`](../../../jiuwenswarm/genesis_workbench/storage_manager.py#L18)），说明团队倾向于"用户显式治理"；如果定时自动化长期运行，这个问题会显现。

**建议做法**（只借算法与保护性约束，不新造第二套策略/UI）：

1. 把自动化运行目录的可再生大文件（`data/`、`artifacts/`；**排除** `state.json`、`ledger*`、`extracted*`、回执与锁文件）纳入既有 `storage_manager` 策略维度（与现有 `limit_gib`/`retention_days` 同源），默认关闭或仅在超限时清理。
2. 采用 MiniSkydive 的低水位滞回算法思路（[`FrameRetentionPolicy`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/MiniSkydive/src/skydive_agent/context/history_store.py#L33)、[`prune_frames`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/MiniSkydive/src/skydive_agent/context/history_store.py#L537)）：超过上限后一次清理到 85%，`min_keep` 至少保留最新若干运行，热路径仅做 O(1) 计数判断，不在每次运行时扫描目录。
3. **不可清理清单**（业务红线）：存在 `unknown_outcome` / 待人工 `resolve-row` / `heal` 未决 / 正在运行（`.execution.lock`）的运行一律跳过；不删除账本与抽取记录（审计证据，体积小）；清理记录写入诊断日志，必要时在 UI 的存储管理中可见。
4. 读取端容忍：任何引用已清理 `artifacts/` 的旧回执/链接应返回明确 `ARTIFACT_EXPIRED` 而不是崩溃（对齐 MiniSkydive `recall_window` 对缺失帧的降级语义，`tests/test_frame_retention.py:142`）。

**评估**：价值中等但**取决于定时/长期自动化是否成为主用法**；若当前以内网手动/半自动使用为主，可延后到定时任务放量前再做，避免为假设需求增加代码。

### 5.4 设计参考（并入既有路线，不独立立项）

#### 5.4.1 失败 episode / 证据时间轴形态（补 Skyvern 调研 P0-2 的存储与召回细节）

Skyvern 调研 P0-2 已提出"失败 episode 落盘 → 聚合 → 修订提案"，但未规定存储与召回形态。MiniSkydive 的 [`HistoryStore`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/MiniSkydive/src/skydive_agent/context/history_store.py#L430) 有四点可直接作为 episode 存储的设计参考：

1. **双格式 append-only**：`events.jsonl` 存结构化事件（`idx`、`event_id`、`writer_id`、`ts`、`kind`、payload），`history.txt` 存人读时间轴；两者都由同一写入路径追加。episode 也应有"机器可聚合 + 人可读诊断"两层，且只追加不改写。
2. **按时间/序号/关键词召回**：[`recall_window`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/MiniSkydive/src/skydive_agent/context/history_store.py#L976) 与 [`parse_recall_directive`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/MiniSkydive/src/skydive_agent/context/history_store.py#L291) 的模式可简化为 episode 查询接口（按时间窗、最近 N 条、关键词过滤），而不是只按 `flow_ref+target_ref` 聚合；跨午夜/多日时间窗解析有现成测试思路（`tests/test_recall_time_window.py`）可借鉴。
3. **证据附件均匀采样且有上限**：[`_sample_evenly`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/MiniSkydive/src/skydive_agent/context/history_store.py#L275) 默认最多 4 张证据帧、文本 80 行并显式提示截断；episode 附 DOM 候选摘要/证据截图/路由摘要时同样应"有覆盖、有硬上限、可追溯到完整源"，避免 episode 自身成为 token/磁盘负担。
4. **留存与降级**：证据文件可被留存策略清理，查询接口容忍缺失并返回已清理标记；episode 摘要与聚合键保留。

**不搬的部分**：跨软件 7×24 屏幕记忆、`build_startup_digest` 启动注入、`history.txt` 无界文本日志。episode 落点、保留周期、脱敏字段清单按 Skyvern P0-2 的评审结论执行，本文只补充上述存储/召回形态。

#### 5.4.2 低思考严格 JSON 复核者（仅作为未来可选参考，当前不立项）

MiniSkydive 的 [`PostActionReflector`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/MiniSkydive/src/skydive_agent/agent/reflector.py#L71)、[`ReflectionDecision`](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/MiniSkydive/src/skydive_agent/types.py#L76) 与 `loop_note` 有三点协议纪律值得记录：

- 复核输出严格 3 键 JSON，解析失败 fail-closed（有内容 → 停；空内容 → 继续看证据），绝不把解析失败当完成；
- 把循环/连续等待/放弃等异常显式写进提示（`loop_note`），让复核者明确"换策略"；
- 复核者可按需在同一个计划字段里要求"召回证据/运行工具"，不扩展 schema（`parse_recall_directive`/`parse_bash_directive` 从 `next_action_plan` 解析工具指令）。

**但当前不引入 WorkPal**：(a) v2.1 是 0-LLM 确定性执行，[`TurnEvidence`](../../../jiuwenswarm/genesis_workbench/verification.py#L240) 已做确定性证据核对；(b) 探索链的反思/观测注入已在 [page-agent 调研 §5.3](./开源项目-page-agent调研与WorkPal应用助理自动化优化建议_2027-01-01.md) 讨论，模型调用韧性在 [Midscene 调研 §6.2](./开源项目-Midscene调研与WorkPal应用助理自动化优化建议_2027-01-01.md) 讨论；(c) 引入"LLM 裁判"会扩大信任面与成本，与"模型不提高可信等级"冲突。仅当未来在探索链出现明确的"结果复核"需求且经过评审（默认关闭、受预算约束）时，再把这组协议纪律作为参考。

#### 5.4.3 可选小贴士（不排期）

- **严格 user/assistant 交替**：任何在失败后追加纠偏/重试提示的模型调用，都应把新指令合并进最后一条 user 消息（参考 `llm/client.py:52-71` 与 `tests/test_llm_rescue_alternation.py`），避免 Qwen 等严格模板返回 400。仅当 WorkPal 现有网关调用出现此类重试时顺手采用。
- **`NO_PROXY` 环回保护**：MiniSkydive 显式把 `127.0.0.1/localhost/::1` 写入 `NO_PROXY`（`llm/client.py:38-49`）；WorkPal 现有 Electron 桥与本地视觉多已 `trust_env=False`（[`automation_runner.py:678`](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L678)、[`vision_ocr.py:222`](../../../jiuwenswarm/genesis_workbench/vision_ocr.py#L222)），无需重复处理，仅在未来新增走环境代理的本地 HTTP 客户端时注意。

### 5.5 暂缓 / 仅观察（记录判断，不改代码）

| 项 | 为什么不现在做 |
|---|---|
| 带屏蔽区域的视觉像素差（`runtime.py:897-914`） | WorkPal 页面变化有 `documentGeneration`、MutationObserver、观测票据与 DOM 断点续采；像素差只对 canvas/PDF/跨域 iframe 等无 DOM 可观测内容有辅助价值，且阈值/屏蔽区域需按业务站点调参，引入后易变成不可审计信号。留待确有此类页面且现有手段不足时再评估，仅作"辅助变化率"，不作执行门禁 |
| 动作后新鲜帧 + 陈旧告警（`runtime.py:479-538`、`:1427-1432`） | WorkPal 的观测票据/抽取 `correlationId`/字段读回协议已覆盖"证据必须晚于动作"，且 v2.1 不使用截图验证；属**方向印证**，不改 |
| 跨重启桌面 Computer Memory（`history_store.py:844`、`runtime.py:95-102`） | 与 WorkPal 业务资产链（草稿/配方/wb-*）定位不同；业务经验应沉淀为可验证资产而非屏幕时间轴 |
| 任务终态区分 `superseded` vs `cancelled`（`skydive_session.py:1078-1086`） | 仅前端文案/统计口径展示优化候选，不涉及执行语义；如有 UI 需求再看 |

### 5.6 明确不借鉴（附理由）

| 机制 | 为什么优秀 / 为什么不适合 |
|---|---|
| 实时语音（VAD/ASR/TTS）、OpenAI Realtime/Gemini Live 双工、实时屏幕流 | 用户明确定位不做；token 消耗巨大（每步截图 + 复核），过程不可审计，且与"写入确认/证据门禁"冲突 |
| 主动屏幕监听、半句预执行（`early_action_on_partial`）、打断式 wait | 面向 7×24 个人助理；业务自动化场景应在流程内确定性等待（`wait_for`/显式条件），而非靠模型监听屏幕变化猜意图 |
| 虚拟 AI 鼠标光标、渲染覆盖层绘画（pen/marker/circle/ellipse） | 纯 UX/演示能力，无业务自动化价值 |
| 像素坐标点击、多屏 DPI 换算、Windows SendInput/UIPI 注入（`executor.py`、`windows_executor.py`） | WorkPal 用 DOM 隔离世界语义执行；坐标方案在政企响应式/缩放/多屏页面上不稳定且无法做 DOM 二次校验。若未来扩展到非浏览器桌面应用，作为独立课题评估，不进入当前浏览器 RPA 主干 |
| 自由文本行命令语法与解析器（`parser.py`） | WorkPal 已用结构化工具调用 + 12 op 白名单 + JSON ABI；自由文本语法是流式实时交互的妥协，可靠性与可校验性都更低 |
| 正则 denylist 的受控 bash（`bash_tool.py`） | 仅"尽力拦截"，无法覆盖脚本/编码绕过；WorkPal 的凭据剥离子进程 + 哈希完整性 + 无浏览器特权已是更强模型，只需借鉴其输出解码回退（§5.2） |
| 把 fast/slow 双模型或 LLM 复核者引入 v2.1 确定性执行 | 违背 0-LLM、模型不提高可信等级、未知不重试；[`TurnEvidence`](../../../jiuwenswarm/genesis_workbench/verification.py#L240) 已确定性覆盖；复核对模型调用属于新增权限/成本，需独立评审 |
| 共享 KV-Cache 记忆/预填充/图去重代理（`memory.py`、`client.py`） | 深度绑定自建 vLLM 前缀缓存与特定模型模板；WorkPal 探索链走企业模型网关（`genesis_models/proxy.py` 顶层白名单），上下文预算已由 [Midscene 调研 §6.1](./开源项目-Midscene调研与WorkPal应用助理自动化优化建议_2027-01-01.md) 覆盖；仅记录"系统提示/工具 schema 字节稳定 + 只追加"理念，不改造 |
| 跨软件 7×24 桌面记忆 / 启动摘要注入 | 不是 WorkPal 的产品形态；业务资产链更合适 |
| MCP 4 个粗粒度计算机工具与插件包形态 | WorkPal 已有更细粒度、带策略档位与观测票据的 `workbench_*` 工具面；不倒退 |
| Skydive-Arena / OSWorld 指标与评测集 | 面向实时交互/桌面 GUI，不映射政企浏览器业务；仅"程序化判分 + 受控计时"的方法论可参考，回归夹具已在其他调研中立项 |

---

## 6. 反思一轮：适不适合、是否优雅、是否真有提升

### 6.1 逐项自审与裁决

| 项 | 初判 | 反思问题 | 裁决与修正 |
|---|---|---|---|
| §5.1 本地回环 API 守卫 | P0 | 已有 web 通道同源检查、Electron token 守卫、代理转发，是否多此一举？ | **保留 P0，但明确为"小型安全补丁"而非架构改造**。代理只保护经 web 的流量，不阻止浏览器直接访问 `127.0.0.1` 的 agent server；GET 端点确实缺同源且无 Host 校验（DNS rebinding 可读）。必须保留 loopback 等价与代理拓扑兼容，不能照抄 MiniSkydive 的更严格规则导致开发/桌面代理误伤 |
| §5.2 transform 编码契约 | P1 | 是否只是理论风险？ | **保留 P1 小修**。父/子环境变量不一致时 `text=True` 会按本地代码页 strict 解码；仓内 `lock.py` 已记录同类事故；修复仅几行且有明确单测。改写为"显式 UTF-8 契约 + 可选 OEM/ANSI 回退"，避免过度工程 |
| §5.3 运行产物留存 | P2 | WorkPal 已有 `storage_manager` 且默认关闭清理，是否引入第二套机制？ | **降级为条件性 P2**：不新造配置/UI，扩展既有 `storage_manager`；只清 `data/artifacts`、跳过未决/活跃运行、不碰账本；若定时自动化未放量则**暂不做**，避免为假设需求加代码 |
| §5.4.1 episode 证据时间轴 | 设计参考 | 是否与 Skyvern P0-2 重复立项？ | **保留为设计参考，不独立立项**：只贡献"双格式只追加 + 时间/序号/关键词召回 + 均匀采样证据帧 + 证据清理降级"四点形态，供 Skyvern P0-2 的 episode schema/存储实现引用 |
| §5.4.2 低思考严格 JSON 复核 | 设计参考 | WorkPal 是否需要 LLM 复核者？ | **收敛为不立项**。TurnEvidence 是确定性门禁，探索链反思已在 page-agent/Midscene 调研中讨论；无当前需求，仅记录协议纪律（fail-closed、loop_note、不扩 schema 的工具指令）供未来可选参考 |
| §5.5 视觉差/新鲜帧/电脑记忆 | 暂缓 | 是否掩盖真实需求？ | **维持暂缓**：现有 DOM 观测票据/续采/验证已覆盖；像素差作为不可审计信号风险大于收益 |
| §5.6 不借鉴清单 | 排除 | 是否有遗漏的"看似可借"点？ | 已核对 MiniSkydive 全部 34 个源文件模块；实时/语音/坐标/自由文本/正则 bash/双模复核/KV-cache 均与 WorkPal 定位或不变量冲突，**确认不借鉴** |

### 6.2 是否优雅、是否符合最佳实践

- **LocalOriginGuard 移植**：单一纯 ASGI 中间件、无第三方依赖、HTTP/WS 同路径、原生客户端零影响、拒绝日志限流——符合"在系统边界统一校验"的最佳实践；放在 `genesis_workbench` 隔离目录、不碰 Electron token 机制、不动 `_require_same_origin` 路由语义（或统一委托同一策略函数），改动面可控。**需要注意的优雅性陷阱**：不能把 MiniSkydive 的"只允许严格 same-origin"直接照搬——WorkPal 有 `app_web` 代理（Host 被改写为外部 Host）与 `localhost↔127.0.0.1` 开发等价，必须在允许列表/等价规则里显式表达，否则会变成"安全但不可用"。
- **transform 编码契约**：显式固定子进程 IO 编码是跨平台 CLI 的标准最佳实践，且把契约写进 `transform.py` 模板/文档比"打补丁容忍乱码"更干净；OEM/ANSI 回退只在无法控制子进程输出时作为兜底。
- **运行产物留存**：复用 `storage_manager` 的既有策略与 UI，而不是复制一份 `FrameRetentionPolicy` 成第二套配置；低水位滞回避免热路径扫描，`min_keep` 与未决运行保护避免"清理导致审计/恢复能力受损"——这是把 MiniSkydive 的"有界留存"正确映射到 WorkPal 审计边界的方式。
- **不做**：任何"为了像实时 Agent 而加流式模型/截图循环"的改动都违背 WorkPal 的确定性、证据与合规原则；克制本身就是最佳实践。

### 6.3 是否有真实提升（可度量验收）

- **安全**：新增测试能复现"DNS rebinding Host + 跨站 GET 读取 /history-artifact 返回 403"，同时现有 Electron/代理/原生客户端/开发代理用例保持通过——这是可证明的增量（当前状态下该 GET 会返回 200）。
- **编码**：在 `PYTHONIOENCODING=utf-8`（父进程未开 UTF-8 模式）夹具下，transform 输出中文 stderr 不再触发 `UnicodeDecodeError` 或乱码，返回可读 `TRANSFORM_FAILED` 尾部与正确 JSON 解析。
- **留存**：模拟超过上限的运行目录后，只清理最旧运行的 `data/artifacts`、保留 `min_keep` 与未决运行，`ledger.jsonl`/`state.json` 完整，读取过期产物返回明确错误——可证明"只删可再生数据"。
- **设计参考**：若被 Skyvern P0-2 采纳，episode 查询能在固定 token 预算内返回均匀采样证据且不因证据被清理而失败。

### 6.4 与既有调研建议的边界与去重

| 本文建议 | 已有文档/工作包 | 关系声明 |
|---|---|---|
| §5.1 本地 API 守卫 | 无（其他调研未涉及本地服务安全） | **本文新增，独立小补丁**；与 Electron 桥/路由守卫互补 |
| §5.2 transform 编码 | 无（Stagehand/Skyvern 调研未涉及）；仓内 `lock.py` 同类问题记录 | **本文新增，独立小修** |
| §5.3 运行产物留存 | WorkPal 既有 `storage_manager`；无其他调研覆盖 | **本文新增，条件性**；扩展既有策略不新造 |
| §5.4.1 episode 形态 | [Skyvern 调研 §5.2 P0-2](./开源项目-Skyvern调研与WorkPal应用助理自动化优化建议_2027-01-01.md) | **并入 Skyvern P0-2**，只补存储/召回形态 |
| §5.4.2 LLM 复核协议 | [page-agent 调研 §5.3/§5.7](./开源项目-page-agent调研与WorkPal应用助理自动化优化建议_2027-01-01.md)、[Midscene 调研 §6.2](./开源项目-Midscene调研与WorkPal应用助理自动化优化建议_2027-01-01.md)、[Stagehand 调研 §5.1](./开源项目-Stagehand调研与WorkPal应用助理自动化优化建议_2027-01-01.md) | **不重复**；仅作未来可选参考 |
| §5.5 新鲜帧/视觉差 | [qz-browser-agent 调研 §5.1](./开源项目-qz-browser-agent调研与WorkPal应用助理自动化优化建议_2027-01-01.md)、现状文档 DOM 续采/观测票据 | **不新增**，属印证/暂缓 |

### 6.5 关于未来实时交互与语音（回应"未来可以，但 token 巨大且不成熟"）

- **只建议"薄语音入口"**：未来可用本地语音识别把一句指令转成 `task_intent`，用于**发起**已保存的 v2.1 流程 / `wb-*` 技能 / `callable_flows`，沿用既有预检、确认票据与运行账本；识别不确定时走澄清，不直接触发写操作。
- **不建议**：实时屏幕视频流、逐帧/定时视觉推理（MiniSkydive 的连续 watch / 半句预执行 / 思考期间录帧）、实时语音双工驱动执行。原因：(1) token 消耗随画面变化与步数线性上升，MiniSkydive 自己也要靠旧图字节剥离与 KV 前缀缓存压成本；(2) 每一步依赖模型判断，无法满足业务写入的审计、幂等与"未知不重试"；(3) 主动监听需要常驻权限与隐私边界，与政企桌面合规要求冲突。
- 若未来确需"跨桌面应用"自动化（非浏览器业务系统），MiniSkydive 的坐标执行/DPI/UIPI/虚拟光标可作为独立专题素材，**不进入** WorkPal 当前浏览器 RPA 契约。

---

## 7. 最终借鉴方案（反思后定稿）

### 7.1 最终清单

| 编号 | 级别 | 内容 | 落点 / 动作 | 验收 | 是否需评审 |
|---|---|---|---|---|---|
| **MS-1** | **P0（小型安全补丁）** | 移植 `LocalOriginGuard` 为纯 ASGI 中间件，统一校验 workbench 本地路由的 `Host`/`Origin`/`Sec-Fetch-Site`，阻断 DNS rebinding 与跨站 GET | 新增 `jiuwenswarm/genesis_workbench/local_origin_guard.py`（或等价模块），在 agent HTTP app 对 workbench 路由挂载；保留 `Host` 解析、localhost↔127.0.0.1 等价、代理转发与原生客户端放行；统一 403 错误码；日志限流 | 新增测试覆盖跨站 GET/POST、DNS rebinding Host、`Origin: null`、WS/SSE；现有 Electron/代理/开发用例全绿 | 否（不改契约/权限），实现前核对代理 Host/Origin 行为 |
| **MS-2** | **P1（Windows 小修）** | `transform.py` 子进程输出编码契约：`subprocess.run` 显式 UTF-8 + `errors` 策略；子进程 env 固定 `PYTHONIOENCODING=utf-8`/`PYTHONUTF8=1`（或加 OEM/ANSI 回退解码函数） | [`genesis_automation/runner.py:58-99`](../../../jiuwenswarm/genesis_automation/runner.py#L58)、[`:44-54`](../../../jiuwenswarm/genesis_automation/runner.py#L44)；同步技能模板中的 transform 输出约定 | 中文 stderr/非 ASCII JSON 夹具在模拟环境变量下通过；现有 transform 测试不回归 | 否 |
| **MS-3** | **P2（条件性、可选）** | 自动化运行产物 `data/artifacts` 滞回低水位留存，扩展既有 `storage_manager`，保护未决/活跃运行与审计账本 | `storage_manager.py` 增加运行产物维度（默认关闭/超限清理到 85%、`min_keep`≥1）；读取端返回明确过期错误；不新增独立配置/UI | 超限只清最旧可再生文件；未决/活跃运行与账本不动；热路径 O(1) | 是（策略与默认值） |
| **MS-4** | **设计参考（不独立立项）** | episode/证据时间轴形态：双格式 append-only + 时间/序号/关键词召回 + 均匀采样证据帧 + 证据清理降级 | 并入 [Skyvern 调研 P0-2](./开源项目-Skyvern调研与WorkPal应用助理自动化优化建议_2027-01-01.md) 的 episode schema 与存储实现 | 随 Skyvern P0-2 验收 | 是（随 Skyvern P0-2） |
| **MS-5** | **参考不立项** | 低思考严格 JSON 复核协议（fail-closed、loop_note、不扩 schema 的工具指令）、严格 user/assistant 交替救援拼接 | 仅记录；未来若有探索结果复核/模型重试纠偏需求，经评审且默认关闭/受预算约束时参考 | 无（不排期） | 是（若未来启动） |

### 7.2 如果只做一件事

做 **MS-1**（本地回环 API 守卫）。它独立、成本低、可测试、直接关闭一个真实存在的本地数据暴露面；其余项不做不影响 WorkPal 自动化主干。

### 7.3 落地顺序建议

1. **MS-1**（约半天含测试）→ 2. **MS-2**（小时级）→ 3. **MS-3** 待定时自动化放量/评审后决定 → 4. **MS-4** 随 Skyvern P0-2 设计一并细化 → **MS-5** 仅记录。

### 7.4 不可突破的边界

- 不改 v2.1 契约、不新增模型调用、不新增持续截图/常驻监听/实时流、不引入坐标点击或自由文本命令；
- MS-1 不改 Electron 桥既有 token+拒绝 Origin 机制，不改变 `_require_same_origin` 的写路由语义（可委托同一策略函数），不误伤 `app_web` 代理、Vite 开发代理与原生客户端；
- MS-2 保持 `transform.py` 无凭据、无浏览器特权与哈希校验等既有隔离；编码契约需同步技能模板/文档；
- MS-3 只清可再生 `data/artifacts`，未决运行/活跃运行/账本/抽取记录不可触碰；默认关闭；
- 测试使用临时工作区与合成数据，不操作真实业务系统。

---

## 8. 调研边界与待核实事项

1. 本文为**源码走读结论**，未在真实政企业务站点实测，未改动任何运行时契约；MiniSkydive 行号基于参考仓 `ea82529`，WorkPal 行号基于 2027-01-01 工作区（写作期间 `runtime_bridge.py` 有并发改动，行号可能漂移，请按符号检索核对）。
2. MiniSkydive README 自报的 OSWorld-Verified / Skydive-Arena / OmniInteract 数值**未复现**，不作为本文结论依据；其 `src/` 中未发现 RPA 流程/分页/循环/条件/沉淀机制（grep 无命中）。
3. 需评审确认的事项：
   - MS-1 的 `Host`/`Origin` 规则在桌面 Electron、`app_web` 代理、Vite 开发代理、CLI/TUI 与未来反向代理场景下的白名单/等价策略与配置入口；
   - MS-1 是否统一吸收 `router.py:_is_same_origin`（HTTP handler）为同一策略实现，或暂保持两处独立；
   - MS-2 的 transform 输出契约（是否强制 UTF-8，是否保留 OEM/ANSI 回退）及技能模板/文档同步范围；
   - MS-3 是否纳入 `storage_manager` 现有策略 UI、默认阈值与清理触发时机（仅手动/任务间维护/启动时）；
   - MS-4 如何与 Skyvern P0-2 的 episode schema、保留周期、脱敏字段清单合并。
4. 未来若启动"语音入口"或"非浏览器桌面扩展"，需单独立项并重新评审 token 成本、权限与审计边界；本文不视为批准。

---

## 9. 参考资料

**MiniSkydive（参考仓 `D:/Work/workspace/python/ai-coding-refererce/AI办公参考/浏览器自动化与RPA/MiniSkydive`，`ea82529`）**

- `README.zh-CN.md`、`config.toml`
- `src/skydive_agent/api/security.py`（LocalOriginGuard）
- `src/skydive_agent/actions/bash_tool.py`（decode_process_output / run_safe_bash）
- `src/skydive_agent/context/history_store.py`（FrameRetentionPolicy / recall_window / _sample_evenly / build_startup_digest）
- `src/skydive_agent/context/memory.py`（SharedKVCacheMemory32K / ephemeral probe / prune_old_images）
- `src/skydive_agent/agent/reflector.py`、`agent/runtime.py`、`agent/prompts.py`
- `src/skydive_agent/llm/client.py`（双模 payload / rescue alternation / prefill）
- `src/skydive_agent/actions/parser.py`、`executor.py`、`windows_executor.py`
- `src/skydive_agent/api/skydive_session.py`、`api/server.py`、`mcp_server.py`
- `tests/test_security_guard.py`、`test_local_api_attack_chain.py`、`test_frame_retention.py`、`test_recall_time_window.py`、`test_memory_and_history.py`、`test_runtime_and_watch.py`、`test_llm_rescue_alternation.py`

**WorkPal（本仓，HEAD `006b88e89`）**

- [`jiuwenswarm/genesis_workbench/runtime_bridge.py`](../../../jiuwenswarm/genesis_workbench/runtime_bridge.py)（workbench FastAPI 路由与 `_require_local_personal_runtime`/`_require_same_origin`）
- [`jiuwenswarm/server/agent_http_server.py`](../../../jiuwenswarm/server/agent_http_server.py)（loopback 绑定）
- [`jiuwenswarm/channels/web/app_web.py`](../../../jiuwenswarm/channels/web/app_web.py)（workbench runtime 代理 `_dispatch_genesis_workbench_runtime_proxy`、`_proxy_http`）
- [`jiuwenswarm/genesis_workbench/router.py`](../../../jiuwenswarm/genesis_workbench/router.py)（HTTP handler `_is_same_origin`）
- [`jiuwenswarm/channels/desktop/electron/browser_panels.cjs`](../../../jiuwenswarm/channels/desktop/electron/browser_panels.cjs)（`createTargetHandler` token + Origin 拒绝）
- [`jiuwenswarm/genesis_automation/runner.py`](../../../jiuwenswarm/genesis_automation/runner.py)（`build_unprivileged_transform_env` / `execute_unprivileged_transform`）、[`run_state.py`](../../../jiuwenswarm/genesis_automation/run_state.py)、[`router.py`](../../../jiuwenswarm/genesis_automation/router.py)
- [`jiuwenswarm/instance_manager/lock.py`](../../../jiuwenswarm/instance_manager/lock.py)（`io.text_encoding(None)` 同类编码陷阱记录）
- [`jiuwenswarm/genesis_workbench/storage_manager.py`](../../../jiuwenswarm/genesis_workbench/storage_manager.py)
- [`jiuwenswarm/genesis_workbench/automation_runner.py`](../../../jiuwenswarm/genesis_workbench/automation_runner.py)、[`verification.py`](../../../jiuwenswarm/genesis_workbench/verification.py)、[`heal_protocol.py`](../../../jiuwenswarm/genesis_workbench/heal_protocol.py)、[`recovery_policy.py`](../../../jiuwenswarm/genesis_workbench/recovery_policy.py)

**同批调研文档**

- [Skyvern 调研与优化建议](./开源项目-Skyvern调研与WorkPal应用助理自动化优化建议_2027-01-01.md)（P0-2 episode 沉淀）
- [Stagehand 调研与优化建议](./开源项目-Stagehand调研与WorkPal应用助理自动化优化建议_2027-01-01.md)
- [Midscene 调研与优化建议](./开源项目-Midscene调研与WorkPal应用助理自动化优化建议_2027-01-01.md)
- [qz-browser-agent 调研与优化建议](./开源项目-qz-browser-agent调研与WorkPal应用助理自动化优化建议_2027-01-01.md)
- [workflow-use 调研与优化建议](./开源项目-workflow-use调研与WorkPal应用助理自动化优化建议_2027-01-01.md)
- [page-agent 调研与优化建议](./开源项目-page-agent调研与WorkPal应用助理自动化优化建议_2027-01-01.md)
- [WorkPal 应用助理浏览器自动化与轻量 RPA 设计实现现状](./WorkPal应用助理浏览器自动化与轻量RPA设计实现现状_2027-01-01.md)

---

## 10. 维护说明

- 本文为调研快照；WorkPal 行号漂移时优先按 §9 的符号名（`_require_local_personal_runtime`、`_require_same_origin`、`createTargetHandler`、`execute_unprivileged_transform` 等）检索并同步。
- MiniSkydive 仅作为本地服务守卫、子进程解码、有界留存与时间轴召回的行为参考；若后续再次调研其版本，重点复核 `api/security.py` 与 `actions/bash_tool.py` 是否变化，其余实时/坐标/语音模块默认不进入 WorkPal 范围。
