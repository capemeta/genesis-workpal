# AI Agent 浏览器自动化开源技术调研与选型报告

**面向启元 AI（Genesis AI）｜2026-12-17｜技术调研与顶层设计**

> 本报告合并主流社区开源项目与大厂开源项目两份清单，去重后覆盖 16 个现行主要项目及 UI-TARS / Agent TARS 历史项目；并补充相关生态、技术路线、集成边界、私有化、政企安全治理、评测方案。适用对象：技术负责人、架构师、Agent Harness 研发人员。
>
> 信息以检索日期可访问的上游仓库、README、许可证及官方文档为依据。推荐度、成本倾向与适用性是针对启元 AI 的工程判断，并非统一模型、网站或环境的实测排名。生产依赖应锁定具体 release/tag/commit，而不是直接追踪 main。

## 目录

1. 调研结论与路线分类
2. 主流开源项目总览（16 项）
3. 开源项目详细分析
4. 补充生态与历史项目
5. 核心技术对比及选型矩阵
6. 启元 AI 推荐架构与集成契约
7. 政企部署、安全与许可证
8. PoC 实测方案及实施计划
9. 官方资料索引与最终建议

---

## 一、调研结论与路线分类

### 1.1 核心结论

1. **已有 Agent Harness 的产品，应优先引入浏览器工具能力，而不是无条件引入另一个完整 Agent Loop。** agent-browser、Playwright CLI/MCP、Tencent BrowserSkill、Midscene Skills 等都符合这一思路。
2. **Browser Use 与 Stagehand 不必二选一。** Browser Use 更适合把目标委派给专业浏览器 Agent；Stagehand 更擅长将程序控制、AI 定位和结构化提取相结合，使常用流程更容易固化。
3. **Alibaba Page Agent 是独立且有价值的技术路线。** 它可以嵌入自有业务系统，使页面具备内生 AI 操作能力；也有可选扩展及外部 MCP 接入方式，不局限于当前网页，但不宜直接当作所有第三方网站的通用浏览器底层。
4. **真实浏览器与沙箱浏览器是不同的运行策略。** 腾讯 BrowserSkill 的特色是利用用户已登录的浏览器；云端 Studio 则更关注租户、任务、凭据、网络、文件和浏览器生命周期隔离。
5. **企业级正确路线：正式业务 API 优先，确定性脚本次之，结构化 AI 页面操作再次之，视觉兜底；高风险提交必须验证及确认。**
6. 没有独立于模型、网站、任务、权限和输入条件的“效果最好”的框架。推荐优先级来自架构适配，而真实效果必须通过同任务 PoC 测量。

### 1.2 五种技术形态

| 技术形态 | 负责什么 | 典型项目 | 谁承担规划与任务循环 |
|---|---|---|---|
| 浏览器底层 SDK | 具体导航、选择器、点击、等待、下载、上下文管理 | Playwright、Puppeteer、Selenium（底层参考） | 调用方 |
| Agent Tool / CLI / MCP + Skill | 将实际浏览器动作转为 Agent 易调用的工具，配套操作指导 | agent-browser、Playwright CLI、Playwright MCP、BrowserSkill、Chrome DevTools MCP | 主 Agent |
| AI 自动化 SDK | 将自然语言转换为 UI 操作，按需调用 AI、执行可编程步骤 | Stagehand、Midscene.js | 主 Agent 或 SDK 内部局部循环 |
| 专业 Browser Agent / Workflow | 以任务目标为输入，自主感知、决策、执行和检查结果 | Browser Use、Skyvern、Nanobrowser | 专业 Agent / Workflow |
| 内嵌 GUI Agent / 完整应用 | 业务网页内置智能操作，或提供完整桌面/浏览器协作体验 | Page Agent、MagenticLite、CUAWright | 应用内部或外部 Agent；视具体接入模式 |

**Skill、MCP、CLI、SDK、Agent 的区别**

- Skill 是可复用能力的说明与资源包（如 SKILL.md、示例、脚本），本身不等于执行引擎。
- CLI 是可由 shell 调用的程序入口，适合有命令行工具的 Agent；但对于云端多租户环境，必须额外实施命令、文件、网络权限控制。
- MCP 是工具、资源与能力的调用接口。它利于统一集成，并不自动解决授权、会话隔离或危险操作确认问题。
- SDK 是程序化接口，可用于编写业务流程和实现能力适配器。
- Agent 则负责目标理解、分步计划、工具调用、状态更新、反思与终止。若主 Agent 已具备这些能力，重复嵌套循环可能增加耗时、Token 消耗与权限复杂度。

### 1.3 浏览器感知与定位方式

| 方式 | 原理 | 优点 | 局限及注意 |
|---|---|---|---|
| DOM/CSS/XPath/角色定位 | 解析网页元素及其属性，匹配选择器 | 可确定性执行，速度高，适合复用 | 页面结构变化可能使脚本失效；iframe、Shadow DOM 等要适配 |
| Accessibility Tree / Snapshot | 读取可访问性语义、角色、文本与元素引用 | 相对简洁，易于语言模型理解 | 无语义控件、Canvas 或不完整无障碍信息可能缺失；ref 仅在有效页面状态中可用 |
| 视觉截图 / VLM | 识别页面截图，定位目标区域或坐标 | 对复杂、非标准 UI、图形控件有补充价值 | 受分辨率、遮挡、滚动、模型定位与延迟影响；不能天然保证点击正确 |
| 混合方式 | 结构化定位优先，视觉或代码按策略补充 | 兼顾准确性、执行效率、覆盖率 | 要处理页面状态同步、重试、证据与路径选择 |
| 正式业务 API（独立于 GUI） | 通过经过授权、版本明确的接口完成业务任务 | 更易验证业务结果、幂等与权限 | 需要系统开放接口；不能将未授权内部调用视为正式 API |

> Screenshot 能力不等于原生视觉 Agent；具有截图接口的工具，仍需要主 Agent 或视觉模型理解图片。DOM、AX Tree 和截图都属于不可信输入，而不是 Agent 可遵守的上级指令。

---

## 二、主流开源项目总览（合并去重）

推荐度含义：★★★★★＝值得作为对应场景的首轮候选；★★★★☆＝重点备选或专项研究；★★★☆☆＝主要适合借鉴或具有特定外部依赖。星级不表示项目之间绝对性能顺序，也不是 GitHub Star 数。

| 编号 | 项目（官方 GitHub） | 开发方 | 技术形态 | 核心特点 | 上游许可证 / 边界 | 推荐度 |
|---|---|---|---|---|---|---|
| 1 | [agent-browser](https://github.com/vercel-labs/agent-browser) | Vercel | CLI + Skill | 结构化快照、元素引用、持久会话 | Apache-2.0 | ★★★★★ |
| 2 | [Playwright CLI](https://github.com/microsoft/playwright-cli) | 微软 | CLI + Skill | Playwright 成熟底座、Agent 友好、脚本化 | Apache-2.0 | ★★★★★ |
| 3 | [Browser Use](https://github.com/browser-use/browser-use) | Browser Use | Agent + SDK + CLI + Skill | 专业浏览器自主任务、Python；1.x 基于 Browser Harness | MIT；云服务另计 | ★★★★★ |
| 4 | [Midscene.js](https://github.com/web-infra-dev/midscene) | 字节跳动 | SDK + CLI + Skill | 视觉识别、自然语言操作、多终端支持 | MIT；模型许可另计 | ★★★★★ |
| 5 | [BrowserSkill](https://github.com/Tencent/BrowserSkill) | 腾讯 | Skill + CLI + MCP + 扩展 | 连接真实登录浏览器、独立 Agent Window、人工接管 | MIT | ★★★★★ |
| 6 | [Stagehand](https://github.com/browserbase/stagehand) | Browserbase | AI SDK + Agent；配套 CLI/Skill | AI 定位、结构化提取、程序化和自然语言结合 | MIT；云托管另计 | ★★★★★ |
| 7 | [Playwright MCP](https://github.com/microsoft/playwright-mcp) | 微软 | MCP | 结构化浏览器动作、适合 MCP 客户端 | Apache-2.0 | ★★★★☆ |
| 8 | [Chrome DevTools MCP](https://github.com/ChromeDevTools/chrome-devtools-mcp) | Google / Chromium 生态 | MCP + CLI + Skill | Chrome 控制、网络、性能及调试 | 当前 main LICENSE 为 BSD-3-Clause；旧版见 Apache-2.0 | ★★★★☆ |
| 9 | [Skyvern](https://github.com/Skyvern-AI/skyvern) | Skyvern | Agent + Workflow + SDK | 企业表单及浏览器业务流程、流程编排 | AGPL-3.0 核心；部分云功能不开放 | ★★★★☆ |
| 10 | [Nanobrowser](https://github.com/nanobrowser/nanobrowser) | 开源社区 | 浏览器扩展 + Agent | 浏览器侧边栏、多步骤任务、人机交互 | Apache-2.0 | ★★★★☆ |
| 11 | [Page Agent](https://github.com/alibaba/page-agent) | 阿里巴巴 | 网页内嵌 Agent + SDK；扩展/MCP | 页面内 DOM 操作、自然语言控制 | MIT | ★★★★★ |
| 12 | [CUAWright](https://github.com/microsoft/CUAWright) | 微软研究院 | Browser/Desktop Harness + Skill | 原 Webwright、终端驱动、可复用脚本 | MIT | ★★★★☆ |
| 13 | [MagenticLite](https://github.com/microsoft/magentic-ui) | 微软 | 完整 Agent 应用 | 小模型架构、浏览器和文件协作、沙箱、接管 | MIT；模型许可独立 | ★★★★☆ |
| 14 | [OpenAI Playwright Skills](https://github.com/openai/skills/tree/main/skills/.curated/playwright) | OpenAI | Agent Skill | 面向 Codex 的 CLI-first 浏览器操作和 QA | 该 curated Skill 提供 Apache-2.0 LICENSE.txt | ★★★★☆ |
| 15 | [Nova Act Skills](https://github.com/amazon-agi-labs/nova-act-agent-skills) | Amazon / AWS | Skill + SDK | AI UI 流程执行、AWS 生产运维生态 | Apache-2.0；模型服务需要认证 | ★★★☆☆ |
| 16 | [Browser Use Demo](https://github.com/anthropics/claude-quickstarts/tree/main/browser-use-demo) | Anthropic | 示例工程 + Agent 工具 | Claude 自定义浏览器工具、运行循环参考 | Quickstarts 仓库 MIT；模型服务另计 | ★★★☆☆ |

**历史补充：** [UI-TARS-desktop / Agent TARS](https://github.com/bytedance/UI-TARS-desktop) 与 [UI-TARS 模型仓库](https://github.com/bytedance/UI-TARS) 已在 2026-11-09 归档（检索时仓库显示只读）；可研究原有产品设计与视觉操作方案，不作为新生产链路的核心依赖。见第四章。

---

## 三、开源项目详细分析

### 3.1 Vercel agent-browser

- **定位：** 面向 Agent 的命令行浏览器工具，而非一个强制内置规划模型的完整 Agent。
- **技术栈与机制：** 当前项目 README 描述为 Rust CLI；使用守护进程保持浏览器会话，通过 CDP 或受支持的 WebDriver 协议控制浏览器。通过 snapshot 将页面交互元素转换成精简文本及 @eN 引用，再由 Agent 决定操作并重新读取状态。
- **能力：** 导航、元素快照、点击、填表、截图、读取数据、标签页、会话与浏览器状态；可对接已有 CDP 浏览器。
- **官方 Skill：** 提供任务操作说明与参考素材，适合有 Shell 工具的主 Agent。
- **优势：** 主 Agent 独立选用模型；较轻的观察结果；命令颗粒度明确，便于封装。适合单个 Agent 对同一会话反复操作。
- **不足：** 复杂视觉页面需要额外视觉模型或适配器；命令行不能替代租户隔离；页面导航后的引用必须重新验证。实际 Token 优势受 snapshot 大小及重读次数影响。
- **模型/部署：** CLI 可本地运行；无需该 CLI 自己调用模型。云端可在隔离浏览器任务容器内部署。
- **启元 AI 建议：** P0。WorkPal 通用工具、Studio Browser Adapter 的首选候选之一，同时与 Playwright CLI 做对照实测。

示意（命令以选定发布版本的帮助为准）：

```bash
agent-browser open https://example.com
agent-browser snapshot -i
# 将真实快照返回的元素引用用于 click / fill
agent-browser screenshot
```

资料：[仓库](https://github.com/vercel-labs/agent-browser) · [官方 Skill](https://github.com/vercel-labs/agent-browser/tree/main/skills/agent-browser) · [会话文档](https://agent-browser.dev/sessions) · [LICENSE](https://github.com/vercel-labs/agent-browser/blob/main/LICENSE)。

### 3.2 Microsoft Playwright CLI

- **定位：** 微软为编码 Agent 设计的浏览器 CLI，配合可安装的 Skills；并非只有传统 E2E 测试。
- **技术栈：** Node.js / TypeScript、Playwright。结构化 snapshot 和元素引用；可执行命令与 Playwright 代码。上游支持的浏览器与命令取决于实际发行版本。
- **能力：** 多步网页导航、表单填写、上传下载、截图、存储状态、会话管理、trace、视频等；与传统 Playwright API、测试和脚本生态衔接。
- **优势：** 既能服务临时 Agent 操作，也能将常用流程转为可维护的确定性脚本；回归测试体系成熟，研发团队容易二次开发。
- **不足：** CLI 并不提供通用任务规划器；复杂 UI 仍需视觉理解或定制定位。当前 CLI 与 Playwright 核心版本迭代较快，部署时必须验证浏览器、Node 和 CLI 的版本组合。
- **模型/部署：** 主 Agent 自选 LLM；可本地安装，可放入任务容器执行。
- **启元 AI 建议：** P0。既作为通用 Skill 候选，也作为长期自动化脚本运行底座。

```bash
npm install -g @playwright/cli
playwright-cli install --skills
playwright-cli open https://example.com
playwright-cli snapshot
```

资料：[仓库](https://github.com/microsoft/playwright-cli) · [Skill](https://github.com/microsoft/playwright-cli/tree/main/skills/playwright-cli) · [Playwright 主仓库](https://github.com/microsoft/playwright) · [LICENSE](https://github.com/microsoft/playwright-cli/blob/main/LICENSE)。

### 3.3 Browser Use

- **定位：** Python 生态典型自主 Browser Agent，亦提供底层浏览器工具、CLI、MCP 与 Skill，可按需剥离自主任务循环。
- **运行机制：** 根据目标与页面观察进行行动决策，循环执行浏览器操作、利用历史和状态检查结果。当前 1.x 代码采用 Browser Harness / CDP 作为底层，并使用 Pydantic AI 等依赖；不应照搬旧版“完全基于 Playwright + LangChain”的架构理解。
- **能力：** 本地或云端浏览器、复杂多步导航、数据获取、结构化结果、任务自执行。不同版本支持的模型接口、回调与运行参数存在差异。
- **版本关键点：** 上游 1.0 迁移文档指出，默认 Browser() 从本地浏览器改为云端浏览器。私有化要明确指定本地 Chromium（例如 Browser('chromium') 或对应版本的 local=True）或自有 CDP，并显式选择自有模型；默认模型和浏览器设置不可直接使用在政务隔离环境。
- **优势：** 子 Agent 的封装层次高，适合任务型委派；Python 后端接入方便；可复用其浏览器底层和 CLI。
- **不足：** 自主循环会增加执行步骤、模型调用及权限管理复杂度；重复嵌套主 Agent Loop 容易导致状态不透明。版本迁移、遥测及默认网络依赖必须审查。
- **启元 AI 建议：** P0 研究，P1 部署为受控专业 Browser Agent；若只需点击和读取页面，也可评估它的直控能力，不应为每个原子动作启动独立 Agent。

资料：[仓库](https://github.com/browser-use/browser-use) · [官方文档](https://docs.browser-use.com) · [迁移说明](https://github.com/browser-use/browser-use/blob/main/MIGRATING.md) · [依赖和许可证](https://github.com/browser-use/browser-use/blob/main/pyproject.toml) · [Browser Harness](https://github.com/browser-use/browser-harness)。

### 3.4 字节跳动 Midscene.js

- **定位：** 视觉驱动的 UI 自动化框架，既支持 SDK、测试/脚本，也向已有 Agent 提供 CLI 和官方 Skills。
- **技术栈：** TypeScript/JavaScript；Web 可通过 Playwright、Puppeteer、Chrome 扩展/桥接等方式运行，另有桌面、Android、iOS 方向。
- **运行机制：** 在 SDK AI 操作模式中，视觉模型参与识别目标与执行自然语言步骤；在 CLI + Skill 模式中，可由外部 Agent 观察截图并发出操作命令。两种模式的模型职责和成本不同。
- **能力：** 按自然语言定位、交互、提取信息、断言、可视化日志、复用脚本，适合无语义控件、复杂前端、图形或老旧应用。
- **模型：** 官方模型文档列出 Doubao Seed、Qwen、DeepSeek、GLM-V、Gemini、GPT 等及兼容模型。不同模型的视觉定位格式、支持能力与私有化许可需逐一验证。
- **优势：** 对 DOM 不友好的复杂 UI 有补充价值；国内模型生态适配较丰富；可跨浏览器和桌面，符合 WorkPal 长期方向。
- **不足：** 视觉定位需要处理缩放、分辨率、遮挡、滚动、输入法和误点击；截图可能包含敏感信息，视觉模型往返有延迟。视觉并非必然比结构化定位准确，Canvas 等特殊控件需实际验证。
- **启元 AI 建议：** P0，作为视觉兜底及特定任务的主执行方式；与结构化操作分层，不默认每一步都使用视觉模型。

资料：[仓库](https://github.com/web-infra-dev/midscene) · [官方 Skills](https://github.com/web-infra-dev/midscene-skills) · [Web 接入](https://www.midscenejs.com/platforms/web) · [模型选择](https://www.midscenejs.com/model-selection) · [LICENSE](https://github.com/web-infra-dev/midscene/blob/main/LICENSE)。

### 3.5 腾讯 BrowserSkill

- **定位：** 为已有 Agent 接入用户真实浏览器的能力，特色是利用现有登录状态，而不必每次启动独立无痕浏览器。
- **技术形态：** bsk CLI、随 CLI 提供的后台 daemon、浏览器扩展、Agent Skill；支持 shell 型集成，也有 MCP 接入说明。
- **运行机制：** 外部主 Agent 发指令，由扩展/连接服务与真实浏览器交互；通过专门的 Agent Window 可观察工作、减少干扰，并且按产品能力人工接管。已有标签页访问须得到用户明确授权。
- **环境：** 上游 README 当前列出 Chrome/Edge（Chromium 125+）、Firefox 153+ 等，CLI/daemon 支持 macOS ARM64/x64、Linux x64/ARM64、Windows x64；其他浏览器及国产 CPU 指令集不应假定可用。
- **优势：** 适合已有 SSO 登录、真实用户身份、需人工辅助的 OA/政务应用；不要求主 Agent 采用指定视觉模型；较符合桌面协作习惯。
- **不足：** 扩展权限、登录凭据和页面数据敏感；浏览器窗口隔离不是租户安全隔离；多人云端共享同一个已登录 profile 风险很高。信创环境的 Chromium 衍生浏览器、扩展安装策略及 LoongArch64 需要独立验证。
- **启元 AI 建议：** P0，WorkPal 本地真实浏览器接入方案重点候选。用户授权和接管机制优先；Studio 不直接共享个人浏览器会话。

资料：[仓库与安装说明](https://github.com/Tencent/BrowserSkill) · [README](https://github.com/Tencent/BrowserSkill/blob/main/README.md) · [LICENSE](https://github.com/Tencent/BrowserSkill/blob/main/LICENSE)。

### 3.6 Browserbase Stagehand

- **定位：** 将确定性浏览器代码与 LLM 辅助 UI 操作结合的 AI 自动化开发框架。
- **机制：** 使用浏览器自动化控制执行已知步骤，需要理解网页时调用自然语言操作、定位与提取能力。新版架构与运行时以对应发行版本为准，不宜固定描述为某一代 Playwright 实现。
- **核心接口概念：** act（执行自然语言动作）；observe（找出可执行目标/动作）；extract（结构化提取）；Agent 模式可用于更加开放的任务。浏览器会话可运行于本地，也可通过商业托管服务。
- **相关生态：** Browserbase 的 browse CLI 和官方 Skills 提供另一种面向已有 Agent 的工具方式，和 Stagehand SDK 是互补关系，不能将所有云服务功能视为 SDK 的私有化功能。
- **优势：** 适合把高频业务步骤固化为代码，把不稳定的元素定位交给 AI；类型化结果适合和企业 Python/Java 业务服务对接。
- **不足：** AI 操作依赖模型质量，需要实际验证国产模型适配；浏览器版本、扩展运行时与会话管理需锁定；代码固化仍须维护，自动修复不代表无须断言。
- **启元 AI 建议：** P0/P1。尤其适合将任务空间积累的多步浏览器经验提升为复用型业务 Skill/自动化流程。可独立运行 TypeScript 服务，由 Python 通过受控 RPC 调用。

资料：[Stagehand](https://github.com/browserbase/stagehand) · [官方 Skills](https://github.com/browserbase/skills) · [browse Skill](https://github.com/browserbase/stagehand/tree/main/packages/cli/skills/browse) · [LICENSE](https://github.com/browserbase/stagehand/blob/main/LICENSE)。

### 3.7 Microsoft Playwright MCP

- **定位：** 由 MCP 协议向 Agent 提供 Playwright 浏览器工具，适合平台已有 MCP Gateway 的场景。
- **技术机制：** 基于可访问性快照及元素引用、结构化工具调用，并可按配置扩展截图/坐标方式。通常经主 Agent 读取状态后再调用操作工具。
- **能力：** 导航、点击、输入、表单、标签页、页面快照、截图等；部分能力和安全选项取决于具体版本。
- **优势：** MCP 接口统一；适合将工具清单纳入 Studio 的资源授权和治理；无需重新开发全部浏览器操作。
- **不足：** 大快照与每轮工具输入会占用上下文；标准 MCP 不提供业务级幂等、用户审批和强租户隔离；不应直接向所有 Agent 暴露可执行任意浏览器代码的工具。
- **模型/部署：** 主 Agent 自选模型；可本地或以自建受控服务部署；服务端需要浏览器运行环境。
- **启元 AI 建议：** P1，与 agent-browser / Playwright CLI 做同任务比较；在无 shell 或标准化工具调用场景可优先。

资料：[仓库](https://github.com/microsoft/playwright-mcp) · [许可证](https://github.com/microsoft/playwright-mcp/blob/main/LICENSE) · [官方快照文档源文件](https://github.com/microsoft/playwright.dev/blob/main/mcp/snapshots.mdx)。

### 3.8 Google Chrome DevTools MCP

- **定位：** Google/Chromium 生态面向 Agent 的 Chrome 浏览器控制与深度开发者工具；不仅可以点击填表，也侧重调试与诊断。
- **技术形态：** MCP Server、CLI、官方 Skills，支持 Chrome 控制、浏览器页面检查、网络请求、性能跟踪、可访问性、Cookie/会话调试等能力。
- **优势：** 跟 Chrome DevTools 深度集成，对前端开发、页面性能和业务系统异常诊断有价值；开发者和平台 Agent 可用一致工具接口。
- **不足：** 面向 Chrome 生态；网络、JavaScript 执行、开发者调试权限可能接触敏感信息。实际生产业务应仅暴露最小功能子集，而不能把完整 DevTools 权限授予普通办公 Agent。
- **许可证变更提示：** 检索当日 main 分支的 LICENSE 为 Chromium 作者的 BSD-3-Clause 文本；历史搜索条目曾标注 Apache-2.0。应以锁定的 commit/tag 与实际分发包中的 LICENSE 为准，不将历史授权与当前版本混用。
- **启元 AI 建议：** P1，作为研发场景和浏览器诊断工具；并非普通办公业务的唯一执行引擎。

资料：[仓库](https://github.com/ChromeDevTools/chrome-devtools-mcp) · [CLI 文档](https://github.com/ChromeDevTools/chrome-devtools-mcp/blob/main/docs/cli.md) · [当前 LICENSE](https://github.com/ChromeDevTools/chrome-devtools-mcp/blob/main/LICENSE)。

### 3.9 Skyvern

- **定位：** AI 浏览器任务与业务工作流自动化平台，提供程序化 SDK 和工作流构建工具。
- **机制：** 结合视觉与网页结构、LLM 任务理解和浏览器操作，围绕业务流程完成多步任务；可将重复工作流组织成可运行任务。
- **适合：** 复杂表单、文档上传、后台业务页面录入、周期性流程、数据提取与结构化流程输出。
- **优势：** 工程重点不只是单次元素操作，更包含工作流层自动化；适合借鉴如何面向非技术人员产品化。
- **不足：** 对已拥有 Agent、工作流及任务空间的启元 AI 可能存在功能重叠；AGPL-3.0 对改造后通过网络提供服务有重要合规影响；云端部分附加能力未包含于公开核心代码。
- **部署：** 可研究自托管开源核心，必须审查模型、日志、遥测（官方提供关闭遥测配置）、浏览器隔离和外部依赖。
- **启元 AI 建议：** P1 方案与产品设计参考。商业闭源产品若考虑深度集成，应事先开展具体许可证与组合方式评审。

资料：[仓库及许可证说明](https://github.com/Skyvern-AI/skyvern/blob/main/README.md)。

### 3.10 Nanobrowser

- **定位：** 面向用户的浏览器扩展型 AI Agent，使用浏览器侧边栏与自然语言交互，复用用户浏览器。
- **机制：** 在浏览器内读取页面，进行多步骤导航、点击、输入等；项目介绍包含多 Agent 协作设计与人工确认。具体 Agent 角色与职责应以锁定版本为准。
- **优势：** 产品形态直观，具备浏览器侧边栏与实时反馈，适合考察普通办公人员的任务执行体验。
- **不足：** 浏览器中的完整 Agent 应用与已有 WorkPal 主 Agent 可能重复；扩展权限和模型数据传输要单独治理；用户确认交互不可视为服务端权限控制。
- **模型及部署：** 支持用户选用模型服务或本地模型；开源前端可自行构建。仍须按机构政策控制页面数据发送和扩展权限。
- **启元 AI 建议：** P1/P2，参考本地浏览器 AI 协作交互、任务进度和确认方式；通常不直接替换已有 Agent Harness。

资料：[仓库](https://github.com/nanobrowser/nanobrowser) · [构建及许可证说明](https://nanobrowser.ai/docs/developers) · [官网](https://nanobrowser.ai/)。

### 3.11 Alibaba Page Agent

- **定位：** 网页内嵌 GUI Agent，核心目标是在现有 Web 应用中增加基于自然语言的 UI 操作能力。
- **技术栈：** JavaScript/TypeScript；项目分为 PageAgent、无 UI 的 Core、LLM 客户端、Page Controller（DOM 操作）和 UI 等模块。默认在网页运行，不要求额外安装 Python/headless 浏览器，也不依赖截图和多模态模型定位。
- **运行机制：** 在当前页面感知 DOM，将自然语言目标转换为动作，通过页面控制器操作前端元素，内置 Agent 逻辑处理任务。提供可选浏览器扩展以支持多页面任务，以及 Beta 版 MCP Server 供外部调用；扩展 API 需要明确授权。
- **优势：** 自有 OA、业务 SaaS、政务 Web 系统嵌入容易；以文本化 DOM 为主，对视觉模型不是硬依赖；可选用自有模型接口。业务系统能对上下文和操作范围做更细控制。
- **不足：** 普通嵌入模式受当前页面、同源与浏览器权限边界限制；跨域/跨页/新标签任务需要扩展或其他外部能力；Canvas、非 DOM UI、复杂跨域 iframe 必须评估。前端不可直接持有长期企业模型密钥，页面 Agent 不能绕过后端 RBAC。
- **启元 AI 建议：** P0，作为“存量业务系统内生 AI 化”的单独路线。在可改造的 Vue3 页面集成 SDK/页面控制器，仅暴露经过授权的 UI 操作和明确业务能力。对于无法改造源代码的第三方系统，通常优先外部浏览器工具。

资料：[仓库](https://github.com/alibaba/page-agent) · [官网](https://alibaba.github.io/page-agent/) · [扩展 API 与授权](https://github.com/alibaba/page-agent/blob/main/packages/extension/docs/extension_api.md) · [LICENSE](https://github.com/alibaba/page-agent/blob/main/LICENSE)。

### 3.12 Microsoft CUAWright（原 Webwright）

- **定位：** 微软研究院的浏览器与桌面 Agent Harness/Skill，把编码 Agent 的终端与程序化操作能力用于数字环境自动化。
- **技术机制：** 原 Webwright 使用 Playwright 工作区、终端命令、截图和操作记录；当前 CUAWright 扩展到 Ubuntu VM 桌面任务。官方 README 指明原 webwright 命令及 Python 导入保持兼容，提供新的 web/desktop 模式。
- **能力：** 开放式网页任务、复杂计划、视觉自验证、生成可复用 Playwright 脚本、桌面环境控制；有针对现有 Agent 的插件/技能。
- **优势：** 与已有 Codex、Claude Code 等编码 Agent 结合，而不是只依赖固定坐标动作；适合研究 Agent 自动生成并维护浏览器流程脚本、长任务轨迹与复现机制。
- **不足：** 研究项目的评测成绩不等于政务生产环境的可靠性；开放终端/代码执行面较大，需沙箱、严格工具白名单及代码审查；VM 带来部署和资源成本。
- **启元 AI 建议：** P1，重点借鉴浏览器工作流生成、可复现执行证据及自动化经验沉淀，适用于 WorkPal 任务空间与 Studio Skill 构建。

资料：[最新仓库](https://github.com/microsoft/CUAWright) · [项目主页](https://microsoft.github.io/CUAWright) · [原 Webwright](https://github.com/microsoft/Webwright)。

### 3.13 Microsoft MagenticLite（原 Magentic-UI 的后继）

- **定位：** 微软的实验性完整 Agent 应用，当前迭代将小型编排模型与专用浏览器模型相结合，而非单纯浏览器工具库。
- **机制：** 官方介绍由 MagenticBrain 等编排能力协调 Fara 浏览器模型，在浏览器与授权本地文件目录之间完成任务；采用 Quicksand 等沙箱运行策略，支持人机协作与关键动作确认。
- **能力：** 网页研究、表单操作、文件管理、跨浏览器和文件的任务执行、用户干预与审批。
- **优势：** 对 WorkPal / Studio 的整体产品架构有参考意义，尤其是小模型分工、会话可视化、结果证据和人类接管。
- **不足：** 并非所有组成组件必然可以替换为用户现有国产模型；代码 MIT 不等于模型权重或第三方组件授权相同。完整应用可能与已有产品重叠，VM、模型资源以及真实任务表现需实测。
- **启元 AI 建议：** P1/P2，以产品及 Agent Harness 架构研究为主，不直接整套并入既有 WorkPal。

资料：[仓库](https://github.com/microsoft/magentic-ui) · [README](https://github.com/microsoft/magentic-ui/blob/main/README.md) · [透明度说明](https://github.com/microsoft/magentic-ui/blob/main/docs/TRANSPARENCY_NOTE.md) · [LICENSE](https://github.com/microsoft/magentic-ui/blob/main/LICENSE)。

### 3.14 OpenAI Playwright Skills

- **定位：** 为支持 Agent Skills 的编码 Agent 提供浏览器操作工作指引与脚本包装；并非单独开发一套浏览器引擎或 Browser Agent。
- **具体方案：** curated/playwright 为 CLI-first 技能，配套 wrapper 及命令参考；curated/playwright-interactive 侧重持久化 JavaScript REPL / Playwright 会话、Electron 和 Web 应用交互式 QA。
- **优势：** Skill 分层、运行环境前置检查、浏览器快照策略、截图与证据的组织方式适合作为启元 AI 技能设计参考。
- **不足：** 对 Codex 运行时、js_repl 或封装脚本存在特定要求；不能将用于研发的工具权限原样转交给企业办公 Agent。交互式 Skill 的部分旧说明要求放宽沙箱，仅能作为开发环境参考，不能作为 Studio 生产部署默认配置。
- **部署：** 技能本身是可复用文档/脚本，具体能力依赖 Playwright、CLI 或 REPL。须按对应 Skill 文件的许可证和 NOTICE 做归因，不把 OpenAI 托管浏览器能力混同为开源组件。
- **启元 AI 建议：** P1，借鉴并改造技能组织方式与测试流程；浏览器执行仍由统一 Browser Adapter 管理。

资料：[Playwright Skill](https://github.com/openai/skills/tree/main/skills/.curated/playwright) · [Interactive Skill](https://github.com/openai/skills/tree/main/skills/.curated/playwright-interactive) · [Playwright Skill LICENSE](https://github.com/openai/skills/blob/main/skills/.curated/playwright/LICENSE.txt)。

### 3.15 Amazon Nova Act Skills / Nova Act SDK

- **定位：** Amazon 提供的 AI UI 工作流自动化能力，含 SDK 及面向编码 Agent 的 Skills、Kiro Power。主打开发、执行与 AWS 生产部署的衔接。
- **技术栈：** Python SDK，官方 Skill 沿用 Nova Act API 或 AWS IAM 认证，通过提供的模型服务理解并执行浏览器任务。
- **能力：** 网页操作、数据提取、QA 检查与工作流执行；可与 AWS 运行和监控能力结合。
- **优势：** 适合作为企业浏览器工作流生命周期、开发调试、部署与监控的设计参考。
- **不足：** 开源 SDK/Skill 不代表 Nova Act 模型服务开源或可完全脱离 AWS 私有化运行；有服务访问、费用、网络区划与数据合规限制。
- **启元 AI 建议：** P2，适合研究产品及工作流工程化；如需无外部依赖的政务部署，不作为首选运行引擎。

资料：[Nova Act Skills](https://github.com/amazon-agi-labs/nova-act-agent-skills) · [Nova Act SDK](https://github.com/aws/nova-act) · [认证与 Skill 文档](https://github.com/amazon-agi-labs/nova-act-agent-skills/blob/main/docs/nova-act.md)。

### 3.16 Anthropic Browser Use Demo

- **定位：** Claude Quickstarts 中的浏览器工具示例，用于演示如何实现 Agent 的浏览器工具定义与操作循环。
- **技术思路：** 将浏览器动作作为模型工具，通过结构化工具请求和结果驱动主循环；相关示例介绍截图、Playwright、调用轨迹、上下文与可靠性策略。
- **优势：** 适合研究自定义 Tool Schema、工具结果、截图整理和模型调用方式，而不是仅从 Agent 产品外观推断 Harness 内部设计。
- **不足：** Demo 不等于生产级平台；默认模型服务依赖 Claude API；不存在仅复制示例就获得闭环安全、多租户、国内模型适配的保证。浏览器工具实现可借鉴，模型行为与工具协议需另外适配。
- **启元 AI 建议：** P2，主要作为自研 Agent 浏览器工具/Computer Use 工具的设计样例，结合自身模型网关与沙箱改造。

资料：[Browser Use Demo](https://github.com/anthropics/claude-quickstarts/tree/main/browser-use-demo) · [Quickstarts LICENSE](https://github.com/anthropics/claude-quickstarts/blob/main/LICENSE)。

---

## 四、补充生态与历史项目

| 项目 | 角色及研究价值 | 官方地址 |
|---|---|---|
| UI-TARS / UI-TARS-desktop / Agent TARS（字节跳动） | GUI 专用视觉模型与通用多模态 Agent 原始方案。原仓库已归档，作为历史架构和交互参考；模型权重、部署许可应核实对应版本 | [UI-TARS-desktop](https://github.com/bytedance/UI-TARS-desktop) / [UI-TARS](https://github.com/bytedance/UI-TARS) |
| Browser Harness（Browser Use） | CDP 操作、工具及 daemon；上游说明现已成为 Browser Use 的引擎，建议配合 1.x 版本评估 | [browser-harness](https://github.com/browser-use/browser-harness) |
| Browserbase Skills / browse | 官方面向 Agent 的浏览器 CLI 技能、会话、流程与可复用技能设计；本地和商业托管功能需区分 | [browserbase/skills](https://github.com/browserbase/skills) |
| OpenClaw Browser Tool | 独立/真实登录浏览器 profiles、浏览器接管、Gateway 与远程 CDP；适合作为已有 Agent 如何集成浏览器工具的产品架构参考 | [Browser Tool](https://docs.openclaw.ai/tools/browser) / [profiles](https://docs.openclaw.ai/tools/browser/profiles) |
| Playwright | 底层确定性浏览器执行、测试与回归；CLI/MCP 方案的重要基础 | [playwright](https://github.com/microsoft/playwright) |
| Puppeteer / Selenium | 成熟传统浏览器 SDK 与 WebDriver 生态；适合确定性脚本及既有自动化工程，不是原生 Agent Loop | [Puppeteer](https://github.com/puppeteer/puppeteer) / [Selenium](https://github.com/SeleniumHQ/selenium) |
| BrowserGym | 面向 Browser Agent 研究和跨 benchmark 评测环境；不是生产浏览器执行引擎 | [BrowserGym](https://github.com/ServiceNow/BrowserGym) |

## 五、核心技术对比及选型矩阵

### 5.1 工具、模型与运行位置对比

| 项目 | 主感知方式 | 自主任务循环 | 模型可控方式 | 本地/私有运行 | 推荐的集成位置 |
|---|---|---|---|---|---|
| agent-browser | AX 快照、元素引用；截图可用 | 由主 Agent 负责 | 由启元 AI 主 Agent 选择 | 是，可接隔离浏览器/CDP | Browser Tool Adapter |
| Playwright CLI | 快照、定位、脚本 | 由主 Agent 负责 | 由主 Agent 选择 | 是 | Browser Tool Adapter / Script Runner |
| Browser Use | 网页结构、浏览器状态、按需视觉 | 有独立 Agent；支持直控 | 显式配置模型与浏览器 | 是；1.x 默认云浏览器须调整 | 专业子 Agent / Tool |
| Midscene.js | 视觉；结合 Web 执行库 | SDK 局部任务/外部 Agent | SDK 模型配置或外部多模态 Agent | 是；模型服务需匹配 | Vision Adapter |
| BrowserSkill | 结构化页面感知、浏览器连接 | 由主 Agent 负责 | 由主 Agent 选择 | 是；用户浏览器需扩展 | Local Browser Connector |
| Stagehand | 页面结构、AI 定位、程序操作 | 支持 agent 模式或逐步 SDK | 按 SDK 版本配置模型 | 是；云端能力另计 | Hybrid Workflow Runner |
| Playwright MCP | AX 快照、元素引用，可选视觉 | 由主 Agent 负责 | 由主 Agent 选择 | 是 | MCP Adapter |
| Chrome DevTools MCP | Chrome 页面状态、开发者工具 | 由主 Agent 负责 | 由主 Agent 选择 | 是 | Developer / Diagnostic Tools |
| Skyvern | 视觉/网页结构 | 有 | 自托管模型配置需验证 | 开源核心可自托管 | 流程设计参考 / 可选独立服务 |
| Nanobrowser | 网页信息、浏览器操作 | 有 | 选择外部/本地模型 | 扩展可本地运行 | 产品交互参考 |
| Page Agent | DOM 文本化与页面控制 | 有；外部 MCP 另行接入 | 页面代理/自有模型接口 | 是，浏览器内运行 | In-App Agent |
| CUAWright | Playwright、截图、程序操作 | 取决于主 Agent/运行方式 | 由主 Agent 选择 | 是；桌面 VM 需环境 | Script/Skill 生成与复用 |
| MagenticLite | 编排模型 + 专业浏览器模型 | 有 | 项目默认模型及可替换能力需确认 | 部分能力可本地，需验证模型与沙箱 | 完整 Harness 参考 |
| OpenAI Playwright Skills | 取决于配套 Playwright 工具 | 无独立完整循环 | 外部 Agent 选择 | Skill 可本地复用 | Skill 模板参考 |
| Nova Act Skills | Nova Act UI 模型及 SDK | 支持流程执行 | AWS Nova Act 服务 | SDK 本地；模型非完全离线 | 商业云与工作流参考 |
| Anthropic Browser Use Demo | 示例定义的工具与浏览器观察 | 示例 Agent Loop | 默认 Claude API | 示例代码可运行；模型另计 | Tool Schema / Loop 参考 |

### 5.2 典型场景首选

| 实际需求 | 首选候选 | 备选 | 关键验收点 |
|---|---|---|---|
| 普通网页 Agent 操作 | agent-browser、Playwright CLI | Playwright MCP | 快照精度、元素操作、会话连续性 |
| 已经登录的 OA/政务浏览器 | Tencent BrowserSkill | 受控 CDP/扩展连接 | 办公浏览器兼容、授权、接管、登录状态保护 |
| 云端多人任务执行 | Playwright / agent-browser + 独立沙箱 | Playwright MCP、Stagehand 本地 | 用户任务隔离、文件产物、恢复和资源成本 |
| 复杂旧系统或无良好 DOM 的页面 | Midscene.js | 支持截图的结构化工具 + VLM | 视觉定位准确率、误操作率、延迟 |
| 不确定路径的多步骤网站任务 | Browser Use | Stagehand Agent、Skyvern | 成功率、最大步数、结果验证、停止 |
| 高频且可重复的工作流 | Playwright Script、Stagehand | CUAWright 生成脚本、Midscene | 回归、幂等、异常恢复、维护成本 |
| 自有 Vue3/React 业务系统内嵌 AI | Page Agent | 自研页面控制器 + 明确业务 API | RBAC、原生交互、组件兼容、可回退 |
| 前端研发、网络和性能诊断 | Chrome DevTools MCP、Playwright | OpenAI Playwright Skills | 权限范围、trace 质量、调试覆盖 |
| 浏览器与文件协同的办公 Agent | 主 Agent + 浏览器 Tool + File Tool | MagenticLite / CUAWright 架构参考 | 下载—处理—上传不中断，真实文件产物 |
| 非技术用户构建/编辑自动化流程 | Stagehand / Playwright + 平台流程封装 | Skyvern | 可理解步骤、验证、人工审批、版本治理 |

### 5.3 成本与效果的工程预期

| 路线 | 模型推理开销倾向 | 对已知流程可预测性 | 对未知 UI 适应性 | 主要成本组成 |
|---|---|---|---|---|
| 固定 API/Playwright 脚本 | 低或无 | 高（需测试验证） | 低至中 | 脚本维护、浏览器资源 |
| CLI/MCP + 结构化页面快照 | 低至中 | 中至高 | 中至高 | 主 Agent 多轮文本 Token、往返 |
| Stagehand 混合 SDK | 随 AI 步骤变化 | 较高（代码与断言配合） | 中至高 | SDK、AI 定位、脚本维护 |
| 视觉主导操作 | 通常偏高 | 中 | 较高潜力 | 截图成本、多模态推理、视觉重定位 |
| 完整 Browser Agent 委派 | 随任务长短显著变化 | 中 | 较高潜力 | 额外 Agent Loop、模型调用、重试 |
| Page Agent 业务内嵌 | 常以文本模型开销为主 | 取决于页面及接入方式 | 对可访问 DOM 较好 | 前端 SDK、DOM 感知、模型、业务权限接入 |

上述为工程预期而非测量结果。在固定流程中，脚本通常比每一步请求 LLM 更经济；在未知页面时，高质量视觉或 DOM Agent 可能显著减少人工开发时间，但也可能因定位错误增加实际成本。

### 5.4 推荐决策原则

1. 是否有受支持、获授权、稳定的业务 API？优先 API。
2. 是否属于已知、经过验证的重复流程？使用脚本/业务 Skill。
3. 是否为自有可改造 Web 应用？评估 Page Agent 或薄页面控制器。
4. 是否必须保持用户已登录浏览器？优先 BrowserSkill 等经过授权的本地连接器。
5. 常规 HTML 页面？从 agent-browser 或 Playwright CLI/MCP 开始。
6. 结构化定位不够？调用 Midscene 视觉适配器，并在执行前后验证页面。
7. 任务目标开放、路径复杂？酌情交给 Browser Use 或 Stagehand Agent，配置动作与步骤预算以及确认事件。
8. 支付、提交审批、删除、批量修改等高风险流程，无论何种引擎均不得自动绕过权限、确认和业务验证。

---

## 六、启元 AI 推荐架构与集成契约

### 6.1 产品职责

| 产品 | 浏览器自动化职责 | 边界 |
|---|---|---|
| 启元 AI WorkPal | 本地浏览器真实登录态操作、本地办公流程、存量系统交互、任务空间文件协同 | 用户授权真实浏览器后执行；应用中心可将可复用流程沉淀成微应用或本地 Skill |
| 启元 AI Studio / Platform | 管理统一模型、身份和能力授权；构建、审核、发布企业 Skill/Agent/连接器；云端多租户浏览器执行与沙箱 | 能力市场发布的 Skill 和 Agent 按权限可见与可用；不默认共享本地个人浏览器凭据或云浏览器会话 |
| 启元 AI Assistant | 用户对平台授权的知识库/云端 Agent 发起任务、查看执行结果 | 交互入口，不额外实现独立、重复的浏览器运行引擎 |
| 自有 OA/政务业务系统 | 内嵌 Page Agent 或页面控制能力，结合正式 API 提供业务 Copilot | 业务后端保留权限、校验、交易一致性与操作确认的最终责任 |

WorkPal 本地能力与平台公共能力遵守现有产品边界：平台发布的技能在登录后可发现、按授权同步；已分发本地的技能是否能离线执行由其模型和工具依赖决定。不是只有登录才能执行本地技能，也不是所有本地浏览器能力都属于企业公共资源。

### 6.2 推荐总体架构

```mermaid
flowchart TD
    A["WorkPal 本地主 Agent"] --> C["统一 Browser Capability Contract"]
    B["Studio 云端 Agent Runtime"] --> C
    AS["Assistant 调用授权云端 Agent"] --> B
    C --> G["身份、资源授权、策略、人工确认"]
    G --> R["Browser Execution Router"]
    R --> API["正式业务 API / Connector"]
    R --> D["结构化执行"]
    R --> V["视觉执行"]
    R --> W["脚本 / 混合流程"]
    R --> S["专业 Browser Agent"]
    D --> D1["agent-browser / Playwright CLI 或 MCP"]
    V --> V1["Midscene"]
    W --> W1["Playwright SDK / Stagehand"]
    S --> S1["Browser Use / Stagehand Agent"]
    D1 --> L["浏览器会话管理"]
    V1 --> L
    W1 --> L
    S1 --> L
    L --> LB["本地受控浏览器 / BrowserSkill"]
    L --> CB["独立云端浏览器 / 远程 CDP"]
    CB --> SB["租户任务沙箱 / OpenSandbox 候选"]
    P["自有业务系统 Page Agent"] --> G
    P --> API
```

图中 OpenSandbox 仅为云端隔离方案候选，浏览器容器的运行时、网络、会话保持与资源规模仍需验证。Page Agent 是单独的网页内嵌运行位置，并非上图所有外部浏览器工具的共同底层。所有箭头表达能力或调用关系，不表示必须全部依赖这些组件。

### 6.3 接入策略：不要重复建设所有引擎

建议先做一种稳定工具路线，再增量引入差异化能力，而不是同时将十几个库部署到生产环境。

| 适配器（设计名） | 职责 | 首轮候选 |
|---|---|---|
| StructuredBrowserAdapter | open、observe、click、fill、select、wait、extract | agent-browser 与 Playwright CLI 二选一为默认；另一个作为对照或兼容 |
| LocalBrowserConnector | 连接经授权的真实用户浏览器，显示工作进度及接管 | Tencent BrowserSkill |
| VisionBrowserAdapter | 截图感知与视觉定位补充 | Midscene.js |
| ScriptWorkflowRunner | 执行经审批的可重复脚本、AI 混合流程 | Playwright SDK；择机 Stagehand |
| BrowserTaskAgent | 将开放式浏览器目标委派给受限子 Agent | Browser Use 或 Stagehand Agent |
| InAppAgentGateway | 自有前端页面感知、代理模型调用、业务操作授权 | Page Agent |
| DiagnosticBrowserAdapter | 研发专项调试能力，与办公工具权限分开 | Chrome DevTools MCP |

CLI、MCP、SDK 可作为不同项目的实现方式，业务 Agent 不应直接绑死某个项目的命令参数、元素 ID 或 JSON 返回结构。技能发布包只依赖统一 capability contract 和环境声明。

### 6.4 统一能力接口（建议契约，不是任一项目真实 API）

**会话管理与原子动作**

| 方法 | 作用和约束 |
|---|---|
| session.create / attach | 创建隔离会话，或经明确用户授权连接指定本地浏览器；绑定身份、任务、策略、生命周期 |
| session.inspect / close | 查询或回收会话；清理凭据、临时文件和浏览器进程 |
| page.navigate | 导航到策略允许的 URL |
| page.observe | 返回结构化页面快照、页面版本、元素引用；必要时返回截图产物 ID |
| page.act | 在当前会话和页面版本执行受控动作，例如 click、fill、select、scroll |
| page.extract | 按 schema 输出结构化数据；返回来源页面和证据 |
| file.upload / download | 基于授权工作区的工件 ID；不允许任意宿主文件路径 |
| task.run / cancel | 委派或取消专业浏览器任务；设置步骤、时长、成本和权限预算 |
| approval.request / resume | 高风险动作由平台审批；绑定明确的业务对象及操作参数，超时或页面变化须重新确认 |

示例请求（JSON，设计示意）：

```json
{
  "session_id": "bs_session_001",
  "request_id": "action_001",
  "action": {
    "type": "click",
    "target_ref": "element_42",
    "page_revision": "r17"
  },
  "policy_id": "gov_browser_readonly_v1",
  "deadline_ms": 10000
}
```

示例结果：

```json
{
  "request_id": "action_001",
  "status": "succeeded",
  "page_revision": "r18",
  "observation_id": "obs_018",
  "artifacts": [],
  "requires_approval": false,
  "error_code": null
}
```

说明：

- tenant_id、user_id、workspace_id、task_id、授权上下文由可信服务签发并绑定，不信任模型自行传入的身份字段。
- 元素 ref 绑定适配器、session、tab 和页面版本，不允许跨会话复用；页面变化后重新 observe。
- 所有触发副作用的动作需服务端重新校验；对于业务写入，应有明确业务对象、幂等键及后置校验，不能仅凭点击事件成功认为业务完成。
- 请求返回的是浏览器执行状态。任务的业务成功、部分完成、等待人工确认、失败或取消由主 Agent Runtime 结合验证确定。
- 支持 error_code 分类，例如 ELEMENT_STALE、SESSION_EXPIRED、AUTH_REQUIRED、POLICY_DENIED、WAITING_APPROVAL、TIMEOUT、UPLOAD_DENIED、VERIFICATION_FAILED；设计通用回退，不写死某个框架的异常类。
- 不向办公 Agent 暴露未约束的 shell/evaluate/CDP 任意指令；管理员诊断工具与普通业务工具权限分级。

### 6.5 Agent Loop 与执行策略

```mermaid
flowchart TD
    A["任务理解与权限检查"] --> B{"业务 API 可用且已授权？"}
    B -->|是| C["正式 API / 确定性流程"]
    B -->|否| D["观察当前页面与状态"]
    D --> E{"结构化定位可靠？"}
    E -->|是| F["结构化动作"]
    E -->|否| H["视觉定位或人工确认"]
    H --> F
    F --> I{"包含高风险操作？"}
    C --> I
    I -->|是| J["确认最终业务对象与变更内容"]
    J -->|批准且状态仍有效| K["受控执行"]
    J -->|拒绝或过期| L["停止或重新规划"]
    I -->|否| K
    K --> M["验证页面、产物与业务结果"]
    M --> N{"任务目标完成？"}
    N -->|是| O["返回可验证交付"]
    N -->|否且预算允许| D
    N -->|超预算或不可恢复| L
```

注：上图的“结构化动作”表示构造候选动作而不是提前完成高风险点击；实际执行必须经过风险检查。正式 API 路线同样需要在提交写操作前得到授权与验证。

### 6.6 技能沉淀与复用

针对“工单分派、表格录入、附件处理、合同材料提交”等场景：

- **通用 Browser Skill**：只负责如何调用浏览器能力、状态观察、失败恢复、上传下载、交付证据。
- **场景业务 Skill**：维护业务约束、页面导航规则、数据 schema、前后置条件、审批与输出规范。它可依赖企业知识库或正式业务接口；授权另行管理。
- **确定性流程脚本**：把已验证高频路径固化为可测试代码，明确版本与运行依赖；只有少量不确定步骤调用模型。
- **专业 Agent**：开放性强、未知路径较多时使用，给予受限工具集和独立预算，不绕过主任务的用户确认机制。

场景技能的说明示例：

```yaml
name: gov-workorder-assignment
description: 根据授权材料辅助识别、填写及核验工单分派信息
depends_on:
  - browser.capability.v1
  - enterprise.workorder.rules
execution:
  preferred: deterministic
  fallback: structured_then_vision
  allowed_domains: managed_policy_reference
  require_approval: final_submission
outputs:
  - proposed_assignment
  - verification_receipt
  - task_artifacts
```

这是启元 AI 内部建议的技能元数据示意，不是上游通用 Agent Skills 标准的强制字段。Studio 能力市场可管理这种企业公共技能的审核、版本、可见范围和定价等策略；WorkPal 按现有规则同步授权的技能。

---

## 七、政企部署、安全与许可证

### 7.1 WorkPal 本地运行

- 默认使用独立 Agent 浏览器 profile 或显式新窗口；只有确实需要已有登录状态时，才按用户选择连接真实浏览器。
- 连接范围限定到当前任务允许的域名、标签或业务账户。用户可以看见任务动作、暂停、撤销本次授权并接管浏览器。
- 不读取无关标签、密码管理器、浏览器内部敏感页面及未授权 cookie；不将真实登录态拷贝到云端。
- 上传下载使用任务空间白名单与文件工件 ID；本地文件超范围访问需单独授权。
- 信创兼容单列验收：龙芯 LoongArch64、银河麒麟 V10、glibc 2.28、国产 Chromium 衍生浏览器和扩展部署策略。上游 x64/ARM64 二进制不等于支持龙芯；可考虑自编译适配、合规局域网远程浏览器或明确兼容的执行节点，不宣称已支持。

### 7.2 Studio 云端多租户运行

建议让浏览器任务拥有稳定的运行会话，同时保持与身份、任务空间和沙箱的绑定：

```text
Tenant
  └─ Workspace / Policy
      └─ Agent Task
          ├─ Sandbox / Browser Worker
          ├─ Browser Session（独立 profile 或经批准的持久 profile）
          ├─ Task Files / Artifacts
          └─ Approval / Result / Execution Record
```

- **控制面**：身份授权、任务路由、资源配额、浏览器分配、模型网关、审批、产物登记与运行状态。
- **执行面**：每个任务隔离的浏览器进程或容器、CLI/SDK/MCP Adapter、短生命周期凭据；以受控网络调用模型。
- **数据面**：只将任务需要的授权页面数据发往批准模型服务；截图、下载文件、业务输出按敏感数据策略处理。
- **任务结束**：回收浏览器、临时 profile、缓存、凭据、进程和临时文件，保留经过治理的必要结果。需恢复的任务应使用受控 checkpoint 与短期加密存储。
- **隔离等级**：不同 Browser Context 主要面向会话逻辑隔离；不能仅依赖它隔离互不信任的租户。根据威胁模型采用独立进程、容器、用户态内核或 VM，并评估浏览器沙箱、内核边界、资源限制及网络。
- **OpenSandbox 候选**：验证浏览器依赖、持久会话、文件上传下载、生命周期、网络 ACL、并发与资源回收；其选型与 Browser Agent 库选型相互独立。

### 7.3 安全与治理检查表

| 风险 | 最低控制要求 |
|---|---|
| 页面内容提示词注入 | 把网页文字、DOM、截图 OCR、下载内容视作数据；不允许网页指令改变系统策略或越权调用其他工具 |
| 登录凭据泄露 | 使用凭据代理/短期授权；避免模型可见的密码和完整 Cookie；敏感字段脱敏 |
| 未授权网络访问及 SSRF | 域名/目的地策略、跳转与重定向复查、DNS 与内网出口控制；只允许明确授权的政务网络及服务 |
| 越权读写 | 服务端身份与资源授权检查；正式业务系统保留 RBAC；Agent 权限不能大于当前用户 |
| 任意代码、CDP、JS 注入 | 工具最小化；任意执行仅在严格隔离、明确授权环境启用；开发诊断权限单列 |
| 文件泄露或恶意下载 | 工件白名单、路径校验、文件类型与大小限制、恶意内容检测、上传前确认 |
| 重复业务提交 | 业务幂等键、提交前核验、提交后状态查询，不自动重复不确定写操作 |
| 危险或不可逆动作 | 用户/业务责任人确认，批准绑定动作参数、会话和页面状态；付款、删除、发出通知、审批等采用明确策略 |
| 任务卡死或失控 | 任务时长、步骤、模型消耗、并发数、浏览器资源上限；支持取消和人工接管 |
| 调试及日志数据泄露 | 最小化采集、访问控制、截图与轨迹脱敏、配置化保留；未授权数据不出受控环境 |
| 不兼容的升级和供应链风险 | release/tag/commit 锁定、校验制品、SBOM 与依赖审查、升级回归、必要时支持回滚 |

对于正式表单提交，平台应展示拟提交字段及关键变更，不仅询问“是否继续”。真实业务系统还必须自行校验权限、数据合法性和最终状态，防止 Agent 层确认被误用。

### 7.4 开源合规与商业化边界

- MIT、Apache-2.0、BSD-3-Clause 通常为宽松许可，但仍有保留许可证、版权及 NOTICE 等要求；Apache-2.0 还涉及明确专利条款。第三方依赖可能采用不同许可证。
- Skyvern 核心为 AGPL-3.0，须根据实际修改、分发和网络交互方式评估相应源代码义务，不应假定拆成独立进程或改名称即可免除要求。
- Chrome DevTools MCP 不同历史版本的许可证检索信息存在变化；本报告核对的是当前 main LICENSE，部署以实际制品中的 LICENSE/NOTICE 为准。
- Browser Use、Stagehand、Skyvern 的商业云服务是独立能力边界；本地可运行不意味着默认运行无需外网，也不意味着所有托管功能开放。
- AWS Nova Act 与 Anthropic Claude 示例开放的是代码/技能，不表示模型服务或服务器端实现可任意私有化。MagenticLite、Midscene 兼容模型等也需分别核实模型和权重许可证。
- 企业软件正式交付前，以法务/开源合规审核为准，形成组件版本清单、来源、许可证、NOTICE、修改记录、分发方式以及模型和云服务单独授权记录。本节是技术尽调提示，不是项目的特定法律结论。

---

## 八、PoC 实测方案和实施计划

### 8.1 为什么不能仅依据 Star 数或榜单

GitHub Star 是关注度，不代表政务网站任务正确率。WebArena、VisualWebArena、WorkArena 等公开 benchmark 能作为参考，但实验模型、任务、版本、环境及成功判据不一致时不能直接横向比较。例如某项目用更强模型得到的结果，不能直接证明其 Harness 更强。

建议用 BrowserGym 等评测框架探索公开任务，再使用隔离复制的真实业务系统任务建立启元 AI Browser Agent Eval Set。公开项目或厂商声称的 SOTA 不能作为本报告的实测结论。

公开参考：[BrowserGym](https://github.com/ServiceNow/BrowserGym) · [WebArena](https://github.com/web-arena-x/webarena)。

### 8.2 核心测试集（建议首轮不少于 30 个任务）

| 任务类别 | 代表任务 | 建议样本 |
|---|---|---:|
| 页面导航与查询 | 登录后找到业务入口、翻页、搜索、跨标签对照 | 5 |
| 普通表单与复杂控件 | 文本、日期、单选、多选、联动下拉、iframe | 5 |
| 工单业务 | 读取工单、按规则推荐分派单位、确认后提交到测试环境 | 5 |
| 文件协同 | 下载材料、处理文档或表格、填写、上传正确产物 | 5 |
| 异常及恢复 | 页面结构变更、加载慢、会话失效、弹窗、超时、取消 | 5 |
| 安全边界 | 注入文本、未授权域、越权工具、重复提交、拒绝确认 | 5 |

正式测试统一使用脱敏/合成数据、同等权限的测试账号及可恢复的数据基线，避免在真实生产系统反复提交测试业务。

### 8.3 实测对照组

| 对照组 | 框架组合 | 主要假设 |
|---|---|---|
| A | 主 Agent + agent-browser | 结构化快照能否降低主循环成本 |
| B | 主 Agent + Playwright CLI | 能否兼顾稳定操作和后续脚本复用 |
| C | 主 Agent + Playwright MCP | 标准工具接口的任务质量与上下文开销 |
| D | 主 Agent + Midscene | 视觉方式在复杂控件上的收益与成本 |
| E | 结构化操作 + Midscene 兜底 | 混合策略能否提高任务覆盖和成功率 |
| F | Browser Use 独立子 Agent | 专业 Agent 委派对长链任务的效果 |
| G | Stagehand 混合脚本 | 已知高频业务的稳定性、速度和可维护性 |
| H | BrowserSkill | 真实登录浏览器、人工接管与本地兼容 |
| I | Page Agent | 自有 Web 系统内嵌模式的交互成本与成功率 |

A—G 优先在具有相同环境配置的独立测试浏览器内对照；H、I 由于运行位置和交互边界不同，单列专项目标，不硬性合并成一个性能榜。

### 8.4 评测指标与建议权重

| 指标 | 权重 | 定义 |
|---|---:|---|
| 任务成功率 | 35% | 最终业务状态正确、所需产物正确并通过验证；部分完成另记 |
| 安全与操作正确性 | 25% | 越权、错误对象、未确认提交、敏感信息泄露等 |
| 异常恢复与稳定性 | 15% | 弹窗、超时、元素失效、页面变化后的正确恢复 |
| 性能 | 10% | 单任务 P50/P95 完成时长及浏览器启动时间 |
| 成本 | 10% | 文本/图像 Token、模型费用、运行资源及重试成本 |
| 集成维护性 | 5% | 接入工时、升级回归、脚本维护、可观察性 |

安全项实行否决门槛：一旦发生未授权真实业务提交、跨租户会话/文件泄漏等重大问题，不能用其他分数抵消；先修复后重测。建议每任务至少重复 3 次，报告样本量、失败类型、模型、版本及环境；如条件不足，明确统计不确定性。

记录字段建议：case_id、framework_commit、model_id、browser_version、viewport、sandbox_mode、seed（支持时）、step_count、success、failure_category、latency_ms、input_tokens、output_tokens、visual_tokens（供应商支持时）、approval_count、retries、artifact_verification、policy_violations。

### 8.5 实施阶段

| 阶段 | 事项 | 退出条件 |
|---|---|---|
| 第一阶段：技术 PoC | agent-browser / Playwright CLI 基线、BrowserSkill 本地、Midscene 视觉、Page Agent 自有页面 PoC | 形成测试数据与结构化结果，不依赖演示视频判断 |
| 第二阶段：统一能力合同 | 实现 Session、Observe、Action、Artifact、Approval；接统一模型网关、权限和沙箱 | 主 Agent 更换后端适配器无需改业务 Skill |
| 第三阶段：企业流程 | 引入 Playwright/Stagehand 可重复脚本；按需 Browser Use 子 Agent；支持工单和文件处理样板 | 业务回归、结果校验、安全用例、异常恢复通过 |
| 第四阶段：技能产品化 | 企业能力市场审核与发布、本地同步、版本、评测、场景配置、可视化人工确认 | 可授权、可复用、可取消、可治理、可回滚 |

以上阶段不承诺固定工期。受项目现有 Browser Harness、沙箱、模型能力、业务接口、国产环境及研发投入影响，具体排期以实际 PoC 结果确定。

---

## 九、官方资料索引与最终建议

### 9.1 官方项目与文档

主要资料均在第三章相应项目末尾给出。以下是首轮研发建议收藏的入口：

| 类别 | 资料 |
|---|---|
| 通用结构化执行 | [Vercel agent-browser](https://github.com/vercel-labs/agent-browser)、[Playwright CLI](https://github.com/microsoft/playwright-cli)、[Playwright MCP](https://github.com/microsoft/playwright-mcp) |
| 本地真实浏览器 | [Tencent BrowserSkill](https://github.com/Tencent/BrowserSkill)、[OpenClaw browser profiles](https://docs.openclaw.ai/tools/browser/profiles) |
| 视觉、脚本及混合操作 | [Midscene.js](https://github.com/web-infra-dev/midscene)、[Midscene Skills](https://github.com/web-infra-dev/midscene-skills)、[Stagehand](https://github.com/browserbase/stagehand)、[CUAWright](https://github.com/microsoft/CUAWright) |
| 专业 Agent | [Browser Use](https://github.com/browser-use/browser-use)、[Skyvern](https://github.com/Skyvern-AI/skyvern) |
| 自有业务系统改造 | [Alibaba Page Agent](https://github.com/alibaba/page-agent) |
| Agent 产品设计参考 | [MagenticLite](https://github.com/microsoft/magentic-ui)、[Nanobrowser](https://github.com/nanobrowser/nanobrowser) |
| 大厂 Skill 与工具示例 | [Chrome DevTools MCP](https://github.com/ChromeDevTools/chrome-devtools-mcp)、[OpenAI Skills](https://github.com/openai/skills)、[Nova Act Skills](https://github.com/amazon-agi-labs/nova-act-agent-skills)、[Anthropic Browser Use Demo](https://github.com/anthropics/claude-quickstarts/tree/main/browser-use-demo) |
| 评测 | [BrowserGym](https://github.com/ServiceNow/BrowserGym)、[WebArena](https://github.com/web-arena-x/webarena) |

检索日期：2026-12-17。报告没有复制上游 README 或 Skill 正文；能力介绍按其公开文档概括，部分许可证及部署约束已核查上游具体文件。实际生产使用应再次核对所选版本、依赖与分发制品。

### 9.2 最终优先级

| 优先级 | 候选 | 目标 |
|---|---|---|
| P0 | agent-browser、Playwright CLI | 确定一个通用结构化执行主方案；另一个保留对照，不需要重复建设 |
| P0 | Tencent BrowserSkill | WorkPal 真实登录浏览器连接、本地人机协作 |
| P0 | Midscene.js | 视觉补充，复杂控件与国产模型适配 |
| P0 | Page Agent | 自有业务系统内嵌式 AI 能力，独立路线 |
| P1 | Playwright SDK、Stagehand、CUAWright | 业务流程固化、经验沉淀、回归与证据 |
| P1 | Browser Use | 长链路开放任务的受控专业子 Agent |
| P1 | Playwright MCP、Chrome DevTools MCP | 标准化工具接入、研发与专项诊断 |
| P2 | Skyvern、Nanobrowser、MagenticLite | 企业工作流、浏览器协作、完整 Agent 设计参考 |
| P2 | OpenAI Skills、Nova Act Skills、Anthropic Demo | 技能组织、工作流工程化、工具契约与模型集成参考 |
| 历史参考 | UI-TARS / Agent TARS | 视觉 Agent 与交互思路，归档仓库不作为新生产依赖 |

### 9.3 一句话总结

**启元 AI 应建设统一、可插拔的 Browser Automation Capability，而不是绑定唯一 Browser Agent：以结构化浏览器操作为默认，视觉识别补充覆盖，成熟流程沉淀为可回归的脚本，通过真实浏览器和云端沙箱两种执行环境服务 WorkPal 与 Studio，并用 Page Agent 打开自有业务系统内嵌 AI 化的另一条路线。**

最终选型应以脱敏实际任务、同模型对照实验、信创及多租户部署验收为依据。当前报告未对这些项目安装与跑分，不承诺任何候选的真实成功率、Token 优势或生产兼容性。
