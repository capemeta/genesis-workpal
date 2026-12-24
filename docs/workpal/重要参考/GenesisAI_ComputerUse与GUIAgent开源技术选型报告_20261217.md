# 启元 AI Computer Use 与 GUI Agent 开源技术选型报告

> 更新时间：2026-12-17  
> 适用对象：启元 AI WorkPal、启元 AI Studio 的产品、架构与研发团队  
> 研究范围：桌面 GUI Agent、Computer Use 执行引擎、浏览器自动化、专用模型、MCP 集成，以及 openJiuwen / JiuwenSwarm 原生能力。  
> 说明：本文基于公开仓库、官方文档、发布说明及项目方评测整理。推荐度属于工程选型判断，并非实际部署或统一环境实测排名；各开源组件、模型权重和第三方依赖的许可证需分别核验。

---

## 1. 核心结论

1. **通用 Computer Use Agent 框架**：以 Agent S 为重点研究对象，借鉴复杂任务规划、GUI 感知、执行反馈与工具接口自演进机制。
2. **桌面执行引擎**：优先研究 openJiuwen Computer Use、Cua Driver；Windows 深度办公自动化重点参考 Microsoft UFO。
3. **浏览器自动化**：JiuwenSwarm 原生方案为 Playwright MCP + Chrome/CDP + openJiuwen 自研 Browser Agent 和运行时封装，并非 Browser Use 或 agent-browser。
4. **WorkPal 现有技术栈**：已经基于 openJiuwen / JiuwenSwarm，不建议重复建设一套完整 GUI Agent Harness。首选复用其原生 Computer Use 与 Browser Agent，再按实际测试结果补充或替换执行引擎。
5. **Studio 云端场景**：采用独立的多租户 Agent Loop、沙箱/虚拟桌面与统一工具执行接口，避免直接复用 WorkPal 的本地桌面运行假设。
6. **国产化模型候选**：重点研究腾讯 UI-Mate、蚂蚁 UI-Venus-2、阿里 GUI-Owl / Mobile-Agent、MAI-UI 与 Qwen-UI-Agent 路线；模型权重开放状态、商用条款和部署成本必须按具体版本核查。
7. **最佳实践是混合执行**：优先使用确定性的 API、MCP、CLI、浏览器 DOM 和系统原生控件，必要时再使用视觉坐标与模拟输入。

## 2. 概念与技术分层

Computer Use Agent（CUA）指智能体通过观察和操作真实电脑，执行网页、桌面软件、文件与跨应用任务。GUI Agent 是其中侧重图形界面交互的技术路线；Browser Use 则专注浏览器。

| 技术层 | 职责 | 典型项目 |
|---|---|---|
| Agent Harness / CUA Agent | 任务理解、规划、模型路由、循环、重试、状态、终止 | Agent S、UFO、Agent TARS、JiuwenSwarm |
| Computer Use Engine / Driver | 观察桌面、读取控件、定位目标、输入操作、执行反馈 | openJiuwen Computer Use、Cua Driver、Windows-MCP |
| Browser Use Engine | 浏览器连接、DOM/Accessibility Snapshot、操作网页 | Playwright MCP、Playwright CLI、agent-browser、Browser Use |
| GUI 感知与专用模型 | 屏幕理解、控件定位、动作决策 | OmniParser、GUI-Actor、UI-TARS、UI-Mate、GUI-Owl、UI-Venus-2、OpenCUA、Holo4 |
| 运行环境 | 本地 OS、隔离桌面、容器、虚拟机、沙箱 | Cua Sandbox、OpenSandbox 等运行环境（按需求适配） |
| 评估与训练环境 | 测试任务、环境初始化、结果验证、轨迹评估 | OSWorld、OSWorld-Verified、OSWorld 2.0、WindowsAgentArena、OSWorkerBench、AndroidWorld |

不能将框架、模型、执行工具和评测环境直接当成同一种产品横向排名。例如，Cua Driver 本身不负责全部任务规划，OmniParser 本身不负责完整 GUI Agent Loop。

### 2.1 三种 GUI 自动化路线

| 技术路线 | 工作机制 | 优点 | 局限 |
|---|---|---|---|
| 纯视觉 | 截图 → VLM 识别 → 坐标 → 鼠标键盘 | 不依赖应用程序开放接口，适合自绘界面 | 截图成本、定位精度、分辨率和长任务误差累积 |
| 结构化控件 | Accessibility Tree / OS API → 元素引用 → 原生调用 | 低 Token、速度快、可验证性更强 | 自绘/跨平台应用可能没有完整控件树 |
| 混合式 | API/CLI/DOM/控件树优先，视觉兜底 | 兼顾可靠性、通用性、效率 | 工程实现和能力路由复杂度更高 |

对政企应用，建议采用混合式设计，而非只让视觉模型不断点击截图。

## 3. 主流开源 Computer Use 项目总表

推荐度是针对启元 AI 现有架构及后续二次开发的综合判断。

| 项目 | 开发方 | 定位 | 核心特点 | 推荐度 |
|---|---|---|---|---|
| [openJiuwen Computer Use](https://github.com/openJiuwen-ai/computer-use) | openJiuwen 社区 | 跨平台桌面执行引擎 | 控件树、截图、原生驱动、MCP、Python SDK、DeepAgent；与 JiuwenSwarm 原生集成 | ★★★★★ |
| [Cua / Cua Driver](https://github.com/trycua/cua) | Cua | CUA SDK、执行及沙箱基础设施 | 后台窗口操作、Accessibility Tree、截图、CLI/MCP/SDK、跨平台 | ★★★★★ |
| [Agent S](https://github.com/simular-ai/Agent-S) | Simular | 完整 Computer Use Agent 框架 | 复杂任务规划、跨应用操作、多模型、工具接口演进 | ★★★★★ |
| [UFO² / UFO³](https://github.com/microsoft/UFO) | 微软 | Desktop AgentOS、跨设备 Agent | Windows UIA/Win32/COM 原生集成、GUI/API 混合执行 | ★★★★★ |
| [UI-TARS Desktop / Agent TARS](https://github.com/bytedance/UI-TARS-desktop) | 字节跳动 | GUI Agent 桌面产品与多模态 Agent Stack | 视觉驱动、桌面和浏览器操作、GUI SDK、MCP 工具；仓库已归档 | ★★★☆☆ |
| [Windows-MCP](https://github.com/CursorTouch/Windows-MCP) | CursorTouch | Windows MCP 桌面工具 | 窗口操作、截图、鼠标、键盘和控件信息 | ★★★★☆ |
| [open-computer-use](https://github.com/opensymph/open-computer-use) | 开源社区 | 本地跨平台 MCP | Accessibility-first、桌面观察与操作，部分 Linux 窗口能力仍需核验 | ★★★★☆ |
| [OmniParser](https://github.com/microsoft/OmniParser) | 微软 | GUI 感知与屏幕解析 | 将截图中的可交互元素及语义转换为结构化感知信息 | ★★★★☆ |
| [GUI-Actor](https://github.com/microsoft/GUI-Actor) | 微软研究院等 | GUI Grounding 研究与模型 | 可参考其非坐标形式的视觉定位方案 | ★★★☆☆ |
| [OpenCUA](https://github.com/xlang-ai/OpenCUA) | XLANG Lab | CUA 模型与研究体系 | 专用模型、训练数据与评估方法 | ★★★★☆ |

注意：UI-TARS Desktop 和 UI-TARS 官方仓库在 2026-11-09 归档。仍具备源码参考价值，但不宜在缺乏活跃维护或可靠继任项目的情况下直接设为企业产品的长期基础依赖。

## 4. 大厂与国内主流 GUI Agent 方案补充

上一轮初步选型容易遗漏 openJiuwen、腾讯、阿里、蚂蚁等近期 GUI Agent 研究。以下补充将完整运行框架、研究代码、开权重模型和闭源 API 示例明确分开。

| 开发方 | 项目 | 公开形态 | PC 桌面相关价值 |
|---|---|---|---|
| openJiuwen 社区 | [Computer Use](https://github.com/openJiuwen-ai/computer-use)；[JiuwenSwarm](https://github.com/openJiuwen-ai/jiuwenswarm) | 框架、Driver、SDK、MCP、Agent 产品 | 与 WorkPal 技术底座一致，优先集成 |
| 微软 | [UFO](https://github.com/microsoft/UFO) | 完整 Agent 框架 | Windows 原生控件及 Office 桌面应用 |
| 微软 | [OmniParser](https://github.com/microsoft/OmniParser)、[GUI-Actor](https://github.com/microsoft/GUI-Actor) | 感知组件、模型、研究代码 | 识别 GUI 控件和目标定位 |
| 字节跳动 | [UI-TARS](https://github.com/bytedance/UI-TARS)、[UI-TARS Desktop / Agent TARS](https://github.com/bytedance/UI-TARS-desktop) | 研究模型、SDK、桌面与多模态 Agent 源码 | 视觉 GUI Agent 的经典方案；仓库已归档 |
| 腾讯混元 | [UI-Mate](https://github.com/Tencent/UI-Mate) | 开权重模型、研究代码、桌面应用及评测 | 9B/27B 桌面操作与演示引导执行，值得重点测试 |
| 阿里通义 | [Mobile-Agent / GUI-Owl](https://github.com/X-PLUG/MobileAgent) | GUI Agent 家族、模型权重及运行/评测代码 | Mobile-Agent-v3/v3.5、GUI-Owl-1.5 支持桌面、网页与移动端 |
| 阿里通义 | [MAI-UI / Qwen-UI-Agent](https://github.com/Tongyi-MAI/MAI-UI) | 专用模型与研究项目 | GUI + CLI 混合执行、批量动作、长任务能力；较新 Qwen-UI-Agent 27B 的实际权重交付状态仍需核验 |
| 阿里通义 | [ToolCUA](https://github.com/X-PLUG/ToolCUA) | 开权重研究模型与评估代码 | 研究何时使用 GUI、工具调用及两者切换 |
| 蚂蚁集团 inclusionAI | [UI-Venus](https://github.com/inclusionAI/UI-Venus) | UI-Venus-2 9B/27B、研究代码、移动与网页框架 | 提供桌面推理示例；完整宿主桌面执行需另接 Driver |
| OpenAI | [Computer Use Sample Apps](https://github.com/openai/openai-cua-sample-app) | 开源示例代码 | 浏览器 Playwright 与桌面 PyAutoGUI 示例；OpenAI 专用模型本身不因示例开源而开放 |
| Anthropic | [Computer Use Demo](https://github.com/anthropics/claude-quickstarts/tree/main/computer-use-demo)；[Computer Toolset](https://github.com/anthropics/claude-quickstarts/tree/main/computer-toolset) | Quickstart 与运行示例 | 可参考 Docker 桌面、工具定义和模型交互模式；Claude 模型仍依赖其服务 |
| Google | [ADK Computer Use 示例](https://github.com/google/adk-python/tree/main/contributing/samples/multimodal/computer_use) | SDK 示例、模型 API | Gemini Computer Use 模型/工具接入参考；不能将闭源模型称为开源 |
| Google Research | [AndroidWorld](https://github.com/google-research/android_world) | Android 评测环境 | 适合移动 GUI Agent 训练和评估，非桌面执行引擎 |
| 智谱 AI | [Open-AutoGLM](https://github.com/zai-org/Open-AutoGLM) | 开源手机 Agent 与模型生态 | 主要面向手机操作，Android 常用 ADB；不是 PC 桌面首选 |

### 4.1 大厂方案关注顺序

- **原生桌面框架**：openJiuwen Computer Use、Microsoft UFO。
- **国产桌面专用模型**：腾讯 UI-Mate、蚂蚁 UI-Venus-2、阿里 GUI-Owl / MAI-UI。
- **视觉定位**：Microsoft OmniParser、GUI-Actor。
- **混合工具策略**：阿里 ToolCUA、Qwen-UI-Agent。
- **产品交互参考**：UI-TARS Desktop、UI-Mate 桌面应用。
- **云端沙箱参考**：Anthropic Computer Use Demo、Cua Sandbox；不能将演示环境等同于生产级多租户沙箱。

## 5. 核心项目深入分析

### 5.1 Agent S：完整 Computer Use Agent 框架

项目地址：https://github.com/simular-ai/Agent-S

Agent S3 是通用电脑操作框架的重要参考；支持 Windows、Linux 与 macOS，重点解决任务分解、视觉和 GUI 操作、长流程执行与应用之间协作。Agent S4 进一步研究由任务经验驱动的工具接口演进。

- S3 项目方公布 OSWorld 成绩 72.60%。
- S4 项目方公布 Qwen3.8-27B 在 OSWorld 2.0 的严格二元完成指标为 21.3%。
- S3 和 S4 的测试版本、指标与任务难度不同，二者不应直接比较。
- 价值：参考 CUA 专用 Harness，不建议 WorkPal 再把它作为另一套主 Harness 嵌入。

### 5.2 Cua / Cua Driver：跨平台电脑执行基础设施

项目地址：https://github.com/trycua/cua

Cua 是较完整的 Computer Use 基础设施生态，涵盖 Driver、CLI、SDK、Sandbox、Benchmark 等组件。Driver 将 Agent 决定的动作落实为桌面操作。

主要能力：

- Windows、macOS、Linux 桌面控制。
- 窗口 Accessibility Tree 和截图的联合获取。
- 通过元素 Token 或图像坐标定位，而不是只依赖全屏坐标。
- 后台输入优先，必要时切换前台；具体应用是否支持后台操作取决于操作系统和控件实现。
- MCP、CLI、SDK 接入现有 Harness。
- Python / Node 等 SDK 以及沙箱组件。
- 动作效果和可验证性反馈（例如已确认、不可验证、疑似未执行等）。

许可：核心 Driver、SDK、CLI 等采用 MIT；部分 Spaces 组件采用 FSL-1.1-MIT，不能将整个仓库简单视为同一种许可证。

适用性：适合既有 Agent Harness 的通用桌面执行能力扩展，也值得在 Studio 的独立虚拟桌面环境中测试。

### 5.3 Microsoft UFO² / UFO³：Windows 办公软件与跨应用自动化

项目地址：https://github.com/microsoft/UFO

UFO² 面向 Windows 桌面，通过 HostAgent 和 AppAgent 协作完成跨应用任务。UFO³ Galaxy 扩展到多设备 Agent 协同。

- Windows UI Automation（UIA）、Win32、WinCOM。
- GUI、视觉、API、MCP 混合执行。
- 对 Word、Excel、PowerPoint 等原生应用具备可研究的深度集成方式。
- Windows 适配是其核心强项；UFO³ 的 Linux 设备支持不应被误写成与 Windows GUI 控制能力完全相同。
- MIT 许可证。

建议参考其 OS 原生语义、宿主/应用级 Agent 分层和 API 优先执行策略。

### 5.4 UI-TARS Desktop / Agent TARS：视觉 GUI Agent 桌面产品

项目地址：https://github.com/bytedance/UI-TARS-desktop

UI-TARS Desktop 以多模态模型理解屏幕并执行鼠标键盘操作；Agent TARS 扩展到 CLI、Web UI 与 MCP 工具。提供 GUI SDK 及相应的视觉执行设计。

代码仓库采用 Apache 2.0，但 2026-11-09 已归档，建议以产品交互、视觉动作协议、操作器设计为参考，而非直接选作持续维护基础。

### 5.5 Windows-MCP 与 open-computer-use

- Windows-MCP：[项目地址](https://github.com/CursorTouch/Windows-MCP)。Windows 平台的轻量 MCP 接入，适合快速验证主 Agent 能否读取桌面并完成操作；实际安装要求、后台能力及动作验证需按版本检查。
- open-computer-use：[项目地址](https://github.com/opensymph/open-computer-use)。跨平台本地 MCP，倾向于无障碍控件优先与后台操作；Linux 窗口级 API 的实现进度和能力覆盖需实测。

### 5.6 OmniParser / GUI-Actor：专用感知与定位

- OmniParser：将屏幕中的按钮、输入框及可操作对象解析成可供模型处理的结构化信息。
- GUI-Actor：研究借助视觉模型更准确地定位界面目标。

它们需要与规划模型、Agent Loop 和输入 Driver 配合，不能单独替代完整 Computer Use Agent。

## 6. 专用模型与效果参考

下表列出公开资料中的部分成绩，以方便建立候选模型清单；不是统一测试排行。测试时间、任务集合、步数、框架、是否允许工具、指标和模型版本可能不同。

| 模型或 Agent | 公开成绩 | 说明 |
|---|---:|---|
| Holo4-27B | 85.2% | H Company 公布 OSWorld 成绩；权重仅限非商业研究 |
| Holo4-35B-A3B | 80.8% | H Company 公布 OSWorld 成绩；模型权重 Apache 2.0 |
| UI-Venus-2-27B | 80.5% | 蚂蚁集团公开 OSWorld-Verified 评测 |
| Qwen-UI-Agent-27B | 79.5% | 阿里公开 OSWorld-Verified 评测；最新权重或交付状态需再核验 |
| UI-Mate-27B | 77.0% | 腾讯公开 OSWorld-Verified 平均成绩 |
| Agent S3 | 72.6% | 框架及其评测配置的结果，而非独立模型 |
| UI-Mate-9B | 66.2% | 腾讯公开 OSWorld-Verified 平均成绩 |
| GUI-Owl-1.5-32B-Instruct | 56.5% | UI-Venus-2 官方项目表格中的 OSWorld-Verified 参考成绩 |
| OpenCUA-32B | 34.8% | OpenCUA 项目公开、100 步平均成绩（较早研究配置） |
| UI-TARS-1.5-7B | 27.4% | OpenCUA 项目对照表中的 100 步成绩（较早研究配置） |

重要：OSWorld 是公开电脑操作基准，OSWorld-Verified 和 OSWorld 2.0 的内容及计分方式存在差异。OSWorld 2.0 侧重长流程任务，对持续状态管理、隐含状态推断、任务恢复的要求更高，不应把 2.0 的严格二元完成分数与上一代 OSWorld 分数直接比较。

### 6.1 国内优先候选

| 模型 / 方案 | 重点研究 |
|---|---|
| 腾讯 UI-Mate-9B / 27B | 可私有化部署的 GUI Agent 模型、WindowsAgentArena 能力、演示引导执行 |
| 蚂蚁 UI-Venus-2-9B / 27B | 通用桌面、网页、移动 GUI，已公布桌面推理接口示例 |
| 阿里 GUI-Owl-1.5 | 2B/4B/8B/32B/235B 模型系列、跨平台 GUI 及工具/MCP 能力 |
| 阿里 MAI-UI / Qwen-UI-Agent | GUI Grounding、CLI 与 GUI 混合操作及长流程执行 |
| 阿里 ToolCUA-8B | GUI 与工具之间的路由与切换 |
| 字节 UI-TARS | 经典 GUI 动作模型与视觉协议；原仓库归档 |
| Holo4-35B-A3B | 可商用开放权重候选，适合与国内模型在同一 Harness 下实测 |
| OpenCUA | 模型、数据、研究与训练方法参考 |

模型上线前需单独验证权重许可证、模型输出动作格式、视觉输入分辨率、推理延迟、显存与多并发。框架许可证不能替代模型权重许可证；供应商公开成绩也不能替代实际业务测试。

## 7. 浏览器自动化技术选型补充

| 项目 | 开发方 | 技术形态 | 适用性 |
|---|---|---|---|
| [Playwright MCP](https://github.com/microsoft/playwright-mcp) | 微软 | MCP 自动化服务器 | JiuwenSwarm 原生方案；结构化网页感知和动作 |
| [Playwright CLI](https://github.com/microsoft/playwright-cli) | 微软 | Skill + CLI | 可直接由具备命令执行能力的 Agent 调用 |
| [agent-browser](https://github.com/vercel-labs/agent-browser) | Vercel | CLI / Skill | 轻量接入现有 Harness；适合按需加载浏览器能力 |
| [Browser Use](https://github.com/browser-use/browser-use) | Browser Use | Agent 框架与浏览器基础设施 | 适合独立浏览器子任务、浏览器会话及专用 Agent 栈 |
| [Midscene.js](https://github.com/web-infra-dev/midscene) | 开源社区、字节跳动相关团队 | 视觉 UI 自动化 | 可研究视觉定位和较复杂网页/界面操作 |

对于 WorkPal，已有 Playwright MCP 可先继续使用；轻量 CLI 方案可以在低成本、确定性重复任务或特定执行模式下作为独立能力补充。不能为了增加工具数量而重复暴露全部浏览器底层操作，导致模型工具选择混乱。

## 8. openJiuwen / JiuwenSwarm 实际技术栈核查

### 8.1 浏览器自动化

公开 develop 分支官方文档明确说明，JiuwenSwarm 内置 `@playwright/mcp@0.0.78` 运行时（不包含 Chrome 浏览器二进制）。Chrome 由 Browser Agent 统一管理，按需自动启动。默认配置支持 Headless 与显示模式、会话复用、CDP、独立的运行时 wrapper。

**真实技术链路：**

```mermaid
flowchart TD
    A[JiuwenSwarm / Agent Harness] --> B[Browser Agent / WebAgent]
    B --> C[Playwright Runtime Wrapper]
    C --> D[Playwright MCP]
    C --> E[BrowserService / ManagedBrowserDriver]
    E --> F[Chrome 实例]
    D -->|CDP| F
    F --> G[网页 DOM / Accessibility / 截图]
```

- Agent 层：openJiuwen 自研 Browser Agent / WebAgent。
- 工具协议：Playwright MCP，外加 openJiuwen 自身运行时封装。
- 浏览器执行：Chrome 与 CDP。
- 生命周期：端口分配、进程启动、健康检查、Profile 复用、超时及会话管理。
- 可选决策能力：文档还提供 Jev 模型路由配置（OpenRouter / TypeSafe），不等于把浏览器底层替换成另一个 Agent。
- develop 依赖声明包含 `playwright>=1.40,<2`，说明还依赖 Python Playwright 能力；它不改变已确认的 Browser Agent 主执行路径使用 Playwright MCP 的结论。

核心源码路径（以官方文档为准，位于 agent-core）：

| 路径 | 职责 |
|---|---|
| `openjiuwen.harness.subagents.browser_agent` | 浏览器子智能体配置与生命周期接入 |
| `openjiuwen.harness.tools.browser_move.drivers.managed_browser` | Chrome 进程、端口、Profile 管理 |
| `openjiuwen.harness.tools.browser_move.playwright_runtime.runtime` | 浏览器运行时编排 |
| `openjiuwen.harness.tools.browser_move.playwright_runtime.service` | 浏览器任务执行、会话复用、超时 |
| `openjiuwen.harness.tools.browser_move.playwright_runtime.config` | Playwright MCP 与运行时配置 |
| `jiuwenswarm/channels/web/frontend/src/components/BrowserPanel/index.tsx` | WorkSwarm 前端浏览器设置 |

因此，当前文档所述原生方案是 Playwright MCP，不是 Browser Use、agent-browser 或 Playwright CLI；较新版本的嵌入式浏览器产品形态与传统托管浏览器文档可能并存，具体版本的运行路径应检查锁定提交及前端/后端配置。

### 8.2 电脑使用（Computer Use）

项目：

- GitHub：https://github.com/openJiuwen-ai/computer-use
- AtomGit：https://gitcode.com/openJiuwen/computer-use
- 许可证：Apache 2.0。

JiuwenSwarm develop 分支的 `pyproject.toml` 明确声明了独立的 Computer Use 依赖。2026-12-17 检索到的公开文件片段如下：

```toml
"openjiuwen @ git+https://gitcode.com/openJiuwen/agent-core.git@e6a3ba71c96318babaa9cf34a52434a6bf7febe1",
"openjiuwen-computeruse @ git+https://gitcode.com/openJiuwen/computer-use.git@c0e29a0fa0e1026934589b68564ac67c38a4c4e3",
"playwright>=1.40,<2",
```

这说明 Computer Use 是直接集成的独立组件，而非只有一个预留功能名称。具体提交哈希可能随 develop 更新，必须以实际构建锁文件为准。

上游发布记录：

- agent-core v0.1.20（2026-10-29）：新增 `computer_use` GUI 自动化工具。
- WorkSwarm v0.2.8（2026-10-31）：引入 Computer Use 子智能体与跨应用桌面操作、内置浏览器等能力。
- 用户现有 WorkPal 基于 develop 继续合并；是否已实际接通上述组件，取决于本地分支、依赖版本、配置和打包情况。

**真实技术链路：**

```mermaid
flowchart TD
    A[JiuwenSwarm / Agent Harness] --> B[Computer Use Subagent]
    B --> E[ComputerUseEngine]
    M[MCP 接入] --> E
    P[Python SDK] --> E
    E --> O[观察: Accessibility Tree + Screenshot]
    E --> T[目标解析与执行]
    T --> W[Windows: UI Automation / 原生驱动]
    T --> L[Linux: AT-SPI / X11]
    T --> MAC[macOS: Accessibility API]
    W --> APP[真实桌面应用]
    L --> APP
    MAC --> APP
    APP --> R[操作结果与状态反馈]
    R --> B
```

公开仓库模块：

| 模块 | 职责 |
|---|---|
| `computer_use_engine/` | 观察、目标解析、动作执行 |
| `os_adapter/` | 原生系统驱动和资源 |
| `interface_adapter/mcp/` | MCP 工具、Python 会话、结果交付 |
| `computer_use_agent/` | DeepAgent、模型配置、CLI |
| `tests/` / `scripts/` | 验证、构建、平台环境设置 |

特点：

- 操作系统原生控件树与截图并用。
- 支持按控件名称、观察引用或截图坐标执行。
- 支持点击、输入、滚动、拖动、应用级操作。
- macOS 应用/元素操作优先尝试后台或定向输入。
- MCP 返回文本差异以减少重复上下文，同时支持图片输入。
- 可以独立作为 MCP 工具或 SDK 接入其他 Agent。

### 8.3 与 Cua Driver 对比

| 维度 | openJiuwen Computer Use | Cua Driver |
|---|---|---|
| 定位 | 电脑操作引擎 + 适配层 + DeepAgent | 电脑操作引擎及 CUA 基础设施 |
| 平台 | Windows、macOS、Linux（明确支持架构见文档） | Windows、macOS、Linux |
| 结构化控件 | 原生 Accessibility Tree / 元素引用 | 原生 Accessibility Tree / 元素 Token |
| 视觉 | 截图及坐标 | 截图及坐标 |
| 后台操作 | macOS 优先后台；其他平台能力需验证 | 跨平台背景优先逐级降级，受应用和平台约束 |
| 接入 | MCP、Python SDK、DeepAgent | MCP、CLI、SDK |
| 开源许可 | Apache 2.0 | 核心 MIT；部分 Spaces 组件 FSL |
| 沙箱生态 | 需按产品场景另行集成 | 具有专门的 Sandbox 等生态能力 |
| JiuwenSwarm 接入 | 已在上游 develop 声明依赖 | 需要自行封装和适配 |
| WorkPal 推荐 | P0，先复用原生能力 | P1，根据实测作为备选 Driver |
| Studio 推荐 | P0/P1 候选，需适配独立桌面沙箱 | P0/P1 候选，需验证沙箱与部署边界 |

不能仅凭功能列表断言哪一个动作成功率一定更高，建议对同一任务、同一模型、同一操作系统进行 A/B 测试。

### 8.4 信创 Linux 与龙芯风险

openJiuwen Computer Use 文档目前明确列出 Linux glibc x86_64 / ARM64，依赖 PyGObject、AT-SPI 2、图形会话 D-Bus 与 X11/xkbcommon。Wayland 下的截图、模拟鼠标键盘能力并不等同于 X11。Debian 12 的 AT-SPI 版本可能在应用枚举时超时，而文档描述 Debian 13 已验证。

针对此前设备：龙芯 3A6000、LoongArch64、银河麒麟桌面 V10(SP1)、glibc 2.28，不应承诺原生可用。应单独验证：

- Python 版本、依赖包及原生模块是否可编译。
- 预编译 Wheel 是否提供 LoongArch64 架构，glibc 是否满足构建要求。
- X11/Wayland、AT-SPI、D-Bus 和图形会话能力。
- WPS、国产浏览器以及信创应用的无障碍控件暴露程度。
- 对老版本桌面组件的截图、键盘、中文输入及窗口管理。

## 9. 启元 AI 的建议架构

### 9.1 WorkPal：复用原生 Harness，统一执行能力

```mermaid
flowchart TB
   U[用户 / AI 同事 / 任务空间] --> H[WorkPal Agent Harness]
   H --> R[统一执行能力路由 + 权限与确认]
   R --> API[API / MCP / 连接器]
   R --> CODE[CLI / 代码 / 文件技能]
   R --> BR[Browser Use]
   R --> CU[Computer Use]
   BR --> BP[Playwright MCP]
   BR -.按需补充.-> BC[agent-browser / Playwright CLI]
   CU --> OJ[openJiuwen Computer Use]
   CU -.备选.-> CD[Cua Driver]
   CU -.Windows 专项.-> WM[Windows-MCP / 原生 UIA]
   API --> S[业务系统/API]
   BP --> WEB[Web 与政务应用]
   OJ --> DESK[本地桌面软件 / WPS / Windows / Linux / macOS]
```

设计原则：

1. **保留 openJiuwen / JiuwenSwarm 作为主 Harness**，不要让多个完整 Agent 框架重复承担任务规划、上下文、权限和状态管理。
2. 把 Browser Use、Computer Use 作为独立的可调度子智能体或工具能力；对复杂任务可以进行闭环子任务执行。
3. 建立统一操作契约，便于替换不同 Driver；例如观察、目标、动作、结果及验证状态。
4. API、CLI、结构化控件优先。视觉路线适用于无接口、自绘界面、控件树缺失或降级场景。
5. 明确本地与企业公共能力边界，不将 WorkPal 本地桌面权限误认为 Studio 平台资源授权。
6. 本地设备需处理操作系统权限、焦点冲突、用户接管、敏感应用过滤及执行中断。后台操作不等同于沙箱隔离。
7. 对涉及提交、支付、删除、外发等不可逆或高影响操作，应通过用户确认与最小权限保护。

### 9.2 Studio：云端多租户 Agent Loop

Studio 与 WorkPal 的区别：Studio 面向云端多租户任务运行，不能简单把某个用户的真实本地桌面当成平台执行环境。

```mermaid
flowchart TB
    T[启元 AI Studio 多租户智能体] --> H[云端 Agent Runtime / Loop]
    H --> G[执行权限与沙箱调度]
    G --> S[租户/任务隔离的工作目录与沙箱]
    S --> CLI[CLI / Office 文件技能 / MCP]
    S --> B[Headless Browser / Playwright]
    S --> D[可选 GUI Desktop 环境]
    D --> DRIVER[Computer Use Driver]
    DRIVER --> APPS[桌面办公/业务应用]
    CLI --> ART[真实文件与任务产物]
    B --> ART
    D --> ART
    ART --> STORE[租户隔离的持久化存储]
```

- 浏览器任务优先使用 Playwright；无 UI 需求不为每个任务启动完整桌面。
- 对需要多步文件操作、Office 应用、无接口业务系统的任务，可按需创建带图形桌面的沙箱或虚拟机。
- Driver 可以选 openJiuwen Computer Use 或 Cua Driver，评估 Linux 图形环境兼容性与运行成本。
- 将 Workspace 持久化、上传下载、超时回收、快照恢复、资源配额、网络白名单、密钥隔离与租户状态隔离交给平台调度层。
- GUI Driver 的后台输入、容器隔离、虚拟机隔离属于不同机制；生产级沙箱安全需单独测试。
- OpenSandbox 等沙箱技术应作为运行环境候选评估，不等同于 GUI 执行框架；也不能未经验证就认定其开箱即用支持完整 GUI 桌面。

### 9.3 推荐的确定性能力路由

| 优先级 | 技术 | 典型任务 |
|---|---|---|
| 1 | 业务 API、授权 MCP | 信息查询、提交、审批、结构化数据读写 |
| 2 | CLI、代码、文件技能 | 文件生成、批处理、数据分析、Office 文档处理 |
| 3 | Browser DOM / Playwright | 网页填报、信息抽取、OA、政务应用 |
| 4 | OS Accessibility / 原生控件 | WPS、桌面软件、原生控件操作 |
| 5 | 视觉 GUI / 坐标操作 | 无控件树、自绘界面、其他难以结构化的 UI |

不是强制所有任务按该顺序尝试，而是在有等价能力时优先选择更确定、更可验证的途径。也可根据预设策略选择正确的浏览器或应用执行器。

### 9.4 统一执行契约（顶层设计建议）

统一 Browser Use / Computer Use 的逻辑契约有利于引擎替换，而不是直接暴露所有第三方工具细节。以下只是概念示例，非任何上游框架的既有接口：

```yaml
ExecutionRequest:
  task_id: string
  workspace_id: string
  environment_id: string
  capability: browser | desktop | cli | api
  action:
    type: observe | click | type | scroll | drag | invoke | navigate
    target:
      kind: element | coordinates | selector | window | endpoint
      ref: string
      observation_id: string
    parameters: {}
  policy:
    confirmation_required: boolean
    timeout_ms: integer

ExecutionResult:
  action_id: string
  status: succeeded | failed | partial | refused
  effect: confirmed | unverified | noop | unknown
  observation:
    id: string
    text: string
    artifacts: []
  error: null
```

目标引用应与观察快照及环境绑定，避免控件变化后使用旧坐标；模型声称成功应与实际产物验证区分。

## 10. 推荐优先级与 PoC 计划

| 优先级 | 项目 | WorkPal | Studio |
|---|---|---|---|
| P0 | openJiuwen Computer Use | 优先复用，验证上游集成与打包 | Linux GUI 沙箱运行候选 |
| P0 | Playwright MCP | 保留原生 Browser Agent | Web 自动化主方案候选 |
| P0 | Microsoft UFO² | 专项研究 Windows / Office | 借鉴 GUI + API 混合执行 |
| P1 | Cua Driver | 与原生 Computer Use A/B 测试 | CUA 执行与沙箱生态候选 |
| P1 | agent-browser / Playwright CLI | 补充低成本、可组合浏览器操作 | 轻量 CLI 能力候选 |
| P1 | Agent S | 借鉴 CUA Harness 规划与反馈 | 研究长任务工具接口演进 |
| P1 | UI-Mate、UI-Venus-2、GUI-Owl、Holo4 | 专用模型测试 | 私有化模型与成本评估 |
| P2 | OmniParser / GUI-Actor | 感知能力增强 | 视觉定位专项 |
| P2 | Windows-MCP | 轻量 Windows 快速验证 | 特定 Windows 桌面环境 |
| P2 | UI-TARS | 参考源码及产品交互 | 视觉 Agent 架构参考 |

### 10.1 PoC 测试场景

| 场景 | 验证重点 |
|---|---|
| 网页信息抽取、多页面流程 | DOM 感知、稳定定位、会话复用 |
| 政务系统表单填报 | 登录态、弹窗、中文表单、用户确认 |
| WPS/Office 桌面操作 | 控件树覆盖、打开保存、跨应用交互 |
| 多步文件任务 | 工作目录、产物真实存在、失败重试 |
| 后台窗口 | 不抢占用户鼠标、不误操作其他应用、前后台降级 |
| 信创 Linux | 安装架构、运行依赖、输入法、自绘 UI、兼容性 |
| 云端沙箱 | 租户隔离、资源限制、生命周期、会话与文件恢复 |
| 长流程 | 断点恢复、操作验证、误差累积、终止条件 |

建议记录：

- 端到端任务成功率（结果验证优先于 Agent 自述）。
- 单次任务中位耗时、P95 耗时、动作次数、Token 用量及成本。
- 控件定位成功率、操作无效比例、截图次数与视觉兜底比例。
- 失败恢复成功率、用户接管频率、错误提交与越权动作数。
- 并发时资源消耗、会话隔离和跨租户数据访问测试结果。

比较同类组件时固定模型版本、平台、任务、初始状态、预算、步数及评估条件；至少重复多轮而不是只展示一次成功案例。

## 11. 最终选型建议

- **如果从零构建独立通用 Computer Use Agent**：优先研究 Agent S，另选执行 Driver，结合专用模型测试。
- **如果为现有 Agent Harness 添加跨平台桌面操作**：优先比较 openJiuwen Computer Use 与 Cua Driver。
- **如果主要面向 Windows 办公和存量桌面系统**：研究 UFO 的原生系统及 Office 能力，再结合轻量 Windows-MCP 验证实际场景。
- **如果是启元 AI WorkPal**：由于事实上已使用 openJiuwen / JiuwenSwarm，优先复用原生 Playwright MCP 与 openJiuwen Computer Use；再依据业务 PoC 结果决定 Cua Driver、CLI 浏览器或视觉感知组件是否值得增加。
- **如果是启元 AI Studio**：坚持多租户、独立沙箱、持久化 Workspace 与统一工具契约的总体设计；按需提供 Headless Browser 或 GUI 桌面运行环境，不能把 Driver 自身当作完整安全隔离系统。

## 12. 主要公开资料与参考链接

以下均为项目或评测方的公开资料入口。仓库、分支、授权及模型权重会变化，正式引入时应锁定版本并复核许可证。

### 12.1 openJiuwen 一手资料

- [openJiuwen agent-core](https://github.com/openJiuwen-ai/agent-core)
- [agent-core 发布记录](https://github.com/openJiuwen-ai/agent-core/releases)
- [JiuwenSwarm develop 分支](https://github.com/openJiuwen-ai/jiuwenswarm/tree/develop)
- [JiuwenSwarm develop 依赖配置](https://github.com/openJiuwen-ai/jiuwenswarm/blob/develop/pyproject.toml)
- [JiuwenSwarm 官方浏览器文档](https://github.com/openJiuwen-ai/jiuwenswarm/blob/develop/docs/zh/%E6%B5%8F%E8%A7%88%E5%99%A8.md)
- [JiuwenSwarm 发布记录](https://github.com/openJiuwen-ai/jiuwenswarm/releases)
- [openJiuwen Computer Use 独立仓库](https://github.com/openJiuwen-ai/computer-use)

### 12.2 Computer Use 框架与工具

- [Agent S](https://github.com/simular-ai/Agent-S)
- [Cua](https://github.com/trycua/cua)
- [Cua Driver 架构与后台动作机制](https://github.com/trycua/cua/blob/main/docs/content/docs/cua-driver/concepts/how-cua-driver-works.mdx)
- [Cua 分组件许可证](https://github.com/trycua/cua/blob/main/LICENSING.md)
- [Microsoft UFO](https://github.com/microsoft/UFO)
- [UFO² README](https://github.com/microsoft/UFO/blob/main/ufo/README.md)
- [UI-TARS Desktop](https://github.com/bytedance/UI-TARS-desktop)
- [Windows-MCP](https://github.com/CursorTouch/Windows-MCP)
- [open-computer-use](https://github.com/opensymph/open-computer-use)

### 12.3 模型、视觉及评测

- [Microsoft OmniParser](https://github.com/microsoft/OmniParser)
- [Microsoft GUI-Actor](https://github.com/microsoft/GUI-Actor)
- [OpenCUA](https://github.com/xlang-ai/OpenCUA)
- [Tencent UI-Mate](https://github.com/Tencent/UI-Mate)
- [Mobile-Agent / GUI-Owl](https://github.com/X-PLUG/MobileAgent)
- [MAI-UI / Qwen-UI-Agent](https://github.com/Tongyi-MAI/MAI-UI)
- [ToolCUA](https://github.com/X-PLUG/ToolCUA)
- [inclusionAI UI-Venus](https://github.com/inclusionAI/UI-Venus)
- [H Company Holo 模型与协议](https://hcompany.ai/research/models)
- [Holo4 公开报告](https://hcompany.ai/blog/holo4)
- [Holo4-35B-A3B 许可证](https://huggingface.co/Hcompany/Holo4-35B-A3B/blob/main/LICENSE)
- [OSWorld](https://os-world.github.io/)
- [OSWorld 2.0](https://osworld-v2.xlang.ai/)
- [AndroidWorld](https://github.com/google-research/android_world)

### 12.4 官方示例及浏览器技术

- [OpenAI Computer Use Sample Apps](https://github.com/openai/openai-cua-sample-app)
- [Anthropic Claude Quickstarts](https://github.com/anthropics/claude-quickstarts)
- [Google ADK Computer Use 示例](https://github.com/google/adk-python/tree/main/contributing/samples/multimodal/computer_use)
- [Google Gemini Computer Use 文档](https://docs.cloud.google.com/gemini/platform/models/tools/computer-use)
- [Open-AutoGLM](https://github.com/zai-org/Open-AutoGLM)
- [Playwright MCP](https://github.com/microsoft/playwright-mcp)
- [Playwright CLI](https://github.com/microsoft/playwright-cli)
- [agent-browser](https://github.com/vercel-labs/agent-browser)
- [Browser Use](https://github.com/browser-use/browser-use)
- [Midscene.js](https://github.com/web-infra-dev/midscene)

---

**报告边界**：本文对 JiuwenSwarm 原生技术栈的结论来自上游公开 develop 文件及发布记录，不代表已核验 WorkPal 私有分支的实际构建结果；对于不同平台的桌面兼容性和模型成功率，未执行真实部署测试。推荐优先级为当前架构下的工程判断。
