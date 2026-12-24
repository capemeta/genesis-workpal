# 启元 AI WorkPal RPA 技术选型调研与集成方案

> **调研日期：** 2026-12-20  
> **适用产品：** 启元 AI WorkPal / 启元 AI Platform  
> **文档性质：** 技术调研、开源与商业授权盘点、架构选型建议  
> **核心结论：** 建议采用“WorkPal 自有统一执行与治理层 + 开源桌面自动化组件 + 可插拔商业 RPA 连接器”。Astron RPA 值得优先做源码级 PoC，但在许可证、模块解耦、跨平台和真实业务客户端验证完成前，不应直接确定为生产底座。

---

## 1. 调研目标与口径

本报告汇总此前讨论过的 RPA 产品、开源项目、桌面自动化库、视觉自动化和浏览器自动化方案，重点回答：

1. WorkPal 是否需要自研一套完整 RPA？
2. UiPath、UiBot、影刀等商业 RPA 是否值得集成？
3. 哪些项目免费开源，哪些免费版有限制，哪些需要商业授权？
4. 哪些适合复用录制器、元素拾取、定位器、动作库或执行引擎？
5. 如何与 WorkPal 现有 Runner、技能格式、Agent Harness 和 Platform 治理体系衔接？
6. Windows、Linux、国产操作系统及 LoongArch 环境如何分层支持？

### 1.1 授权判断必须区分四件事

- **代码是否开源：** 看仓库实际 LICENSE，不能以“GitHub 有源码”代替。
- **软件是否免费：** 免费社区版、个人版、试用版与永久免费企业版不是一回事。
- **是否允许商业使用：** Apache/MIT/BSD 等宽松许可证通常允许，但仍需履行声明等义务；GPL/AGPL 有 Copyleft 条件。
- **是否允许嵌入、OEM、随包分发或转售：** 商业产品即使有免费开发者计划，也不代表可以把运行时打包进 WorkPal 商业发行版。

表格中的“免费商业使用”仅针对开源许可证通常允许的代码使用，不等于免除第三方依赖、商标、模型、云服务或厂商服务的限制。商业集成前应固定版本和 commit，生成 SBOM，并由法务/开源合规流程复核。

## 2. WorkPal 现有设计约束与 RPA 定位

### 2.1 产品边界

WorkPal 是桌面智能体平台，不应退化为传统 RPA 流程设计器。它需要承载：

- JiuwenSwarm 智能体执行与多智能体协作；
- 应用助理、技能、专家、连接器及任务空间；
- 本地文件、桌面应用、浏览器和企业系统的受控操作；
- 任务分解、计划、执行、观察、纠错和结果核验；
- 人工确认、权限控制、审计和可信执行。

RPA 是应用助理可调用的一种确定性执行能力，不是 WorkPal 的全部执行架构。

### 2.2 与现有设计的衔接

结合应用助理工作台与分发治理、统一执行与可信数据、组织配置与自动化交互设计：

- 用户主要看到业务任务和应用助理，不必直接感知底层 RPA。
- API、系统连接器或稳定的浏览器自动化能解决问题时，优先使用这些方式。
- 传统 Windows C/S 客户端、无 API 桌面软件或遗留业务系统无法通过更可靠方式完成时，再使用桌面 RPA。
- 流程可以作为技能的一种实现形态，沿用现有技能组织方式，例如 `SKILL.md`、`workflow/steps.json`、`meta/manifest.json`、`meta/locators.json`；正式字段以项目真实 Schema 为准。
- 工具保持原子化、可审计、可复用，不把整套第三方 RPA 引擎或大量隐式状态直接塞进技能包。
- 涉及桌面机器人、写操作或高风险业务动作的流程，应声明所需桌面能力（例如 `desktop.robot`），并经过对应审核和授权。
- 本地执行、企业分发、撤销、权限和审计由 WorkPal / Platform 负责，不能把治理职责完全交给外部 RPA 厂商。
- 现有 Runner、状态管理、编译、录制、MCP 执行器等能力应先做职责盘点，避免新引擎重复建设。

### 2.3 自动化执行优先级

1. **业务 API / 系统连接器：** 稳定、可验证、权限边界清楚时优先。
2. **浏览器 DOM / Accessibility 自动化：** 网页元素可稳定定位时优先。
3. **桌面 UI Automation / 原生控件：** 传统桌面应用暴露可访问控件树时使用。
4. **视觉定位 / OCR / 图像匹配：** 语义定位不可用时作为后备。
5. **坐标点击：** 仅用于无法语义定位的窄场景，必须增加窗口绑定、截图、状态断言和人工确认。

Computer Use 与 RPA 不应视为同义词：Computer Use 更适合动态观察和决策；RPA 更适合重复、确定、可测试的步骤。二者可以共用底层桌面 Provider，但上层策略和风险控制应区分。

---

## 3. 完整 RPA 产品与平台

> 商业价格和免费政策会随地区、版本、账号资格、机器人数量及部署方式变化。无法确认的项目标记为“需询价/核实”，不臆测报价。

| 产品 | 厂商/来源 | 开源情况 | 免费情况 | 商业收费/授权 | 优点 | 缺点与 WorkPal 定位 |
|---|---|---|---|---|---|---|
| **Astron RPA（星辰 RPA）** | 科大讯飞 | GitHub 开源项目；仓库页面标注 Open Source License，但采用前必须读取当前根目录 LICENSE 和依赖许可证，不能未经核验写成 Apache-2.0 | 源码可自行部署；无按机器人订阅费这一点需以项目许可证和部署依赖为准 | 厂商商业服务、托管产品或额外组件可能另计；开源代码商业使用按实际许可证履行义务 | 有流程设计、元素拾取、定位、原子动作、执行器等完整 RPA 形态；Electron + Python 方向与 WorkPal 有一定技术相似性；有 Agent-ready 定位 | 需验证模块能否脱离原服务端；依赖、许可证和跨平台能力要逐项审查；Fork 全项目会产生维护成本。**优先源码 PoC 候选** |
| **UiPath** | UiPath | 核心产品非开源 | 有 Community 免费计划，面向符合资格的个人和小型组织；官方说明包含一个 Licensed user、一个 Unattended Robot 和月度 Credits，具体受 Community Agreement 约束 | 商业计划按用户、机器人、Credits、产品能力和部署方式授权；OEM/嵌入/转售须单独确认 | 国际成熟生态；Studio、Robot、Orchestrator、Activities 分工清晰；流程、调度、监控成熟 | 不适合默认作为 WorkPal 内置依赖；许可、机器人费用、厂商依赖及国产系统适配需评估。适合作为外部连接器 |
| **UiBot / 来也 RPA / APA** | 来也科技 | 商业产品非开源 | 历史社区版政策发生变化；UiBot 5.X 社区版停止服务公告日期为 2026-10-26，旧版不能视为长期免费路线 | 商业产品、企业功能、API 和机器人授权按当前产品线及合同确认 | 国产厂商；Creator/Worker/Commander/Mage 产品分工；流程录制、控件抓取、插件扩展等能力值得参考 | 社区版生命周期和产品线迁移需关注；Commander API、企业功能可能受版本和许可限制。定位为客户既有商业环境连接器或商务合作 |
| **影刀 RPA** | 影刀 | 核心产品非开源 | 官网当前价格页说明社区版免费，但仅适用于个人、公益组织等非商业使用；创业版/企业版另收费 | 官网公开企业标准套餐曾列 59,800 元/5 个账号/年；创业版参考 5,988 元/账号/年，最终以官网实时页面和正式报价为准；OEM/嵌入/再分发需单独确认 | 国内业务软件适配和低代码体验；录制、元素捕获、流程调试、机器人管理值得研究 | 社区版不能用于 WorkPal 商业发行的默认内置依赖；企业 API、私有化和分发权限需书面确认。适合作为体验参考及外部连接器 |
| **Microsoft Power Automate Desktop** | Microsoft | 非开源 | Windows 用户可获得部分本地有人值守桌面流能力；云端、无人值守、Premium 连接器等可能需付费许可 | Power Automate Premium、Process、Hosted Process 等计划按地区和租户收费 | Windows 集成好；Office、Microsoft 365、Windows 桌面场景方便；有录制和流程设计 | Windows 生态绑定；许可和租户策略复杂；不适合作为跨平台 WorkPal 内置引擎。适合作为微软客户外部连接器 |
| **Automation Anywhere** | Automation Anywhere | 非开源 | 有 Community Edition，官方页面对个人、开发者和符合条件的小型企业开放；存在组织规模、机器数和功能额度限制 | 企业机器人、Control Room、AI 能力及超出免费条件的用量商业授权 | 企业级流程管理、机器人编排和云端自动化能力 | Community Edition 不是无条件企业免费；商业集成、机器人部署和 OEM 需核实。适合作为外部连接器 |
| **Blue Prism** | SS&C Blue Prism | 非开源 | 以商业产品为主，试用/教育政策需向厂商核实 | 企业商业授权 | 企业级治理、流程控制和大型组织实践成熟 | 产品体系偏企业 RPA；WorkPal 只需外部集成，不建议内置 |
| **实在 RPA** | 实在智能 | 商业产品非开源（以厂商当前条款为准） | 试用政策需询价 | 企业版、私有化及机器人授权需询价 | 国内企业自动化、AI 视觉等方向值得评估 | 需验证开放 API、离线部署、OEM、信创兼容和机器人授权 |
| **弘玑 Cyclone / 知行平台** | 弘玑 | 商业产品非开源 | 试用政策需询价 | 企业平台及私有化部署需询价 | 企业级自动化产品演进至 APA/行动智能体方向；官网强调本地化/私有化部署 | 需确认当前产品边界、API、机器人运行时、OEM 和授权方式；更适合商务评估与外部集成 |
| **艺赛旗 RPA** | 艺赛旗 | 商业产品非开源 | 试用政策需询价 | 企业授权需询价 | 企业流程自动化、金融和政企市场经验 | 需验证桌面端兼容、接口开放和嵌入授权 |
| **金智维 RPA** | 金智维 | 商业产品非开源 | 试用政策需询价 | 企业授权需询价 | 金融、政企和信创场景值得关注 | 需验证具体 CPU/OS 支持、机器人许可及 OEM |
| **容智 iBot** | 容智信息 | 商业产品非开源 | 试用政策需询价 | 企业授权需询价 | 国内企业流程自动化候选 | 需核验产品当前状态、API、私有化、OEM 和运行时依赖 |
| **OpenRPA** | 开源社区 | 不同仓库/分支许可证可能不同：`open-rpa/openrpa` 当前 LICENSE 页面显示 MPL-2.0；另一个 `RPAAlliance/OpenRPA` 仓库显示 MIT。必须锁定具体仓库和 commit | 开源版本可自部署，通常无机器人订阅费 | MPL-2.0 对修改文件有文件级披露要求；MIT 较宽松；商业支持或相关生态服务另计 | 完整开源 RPA 参考，包含流程设计和执行形态 | 不同 fork 不能混为一谈；与 WorkPal Runner、流程设计和治理能力重叠；需选定具体仓库并做许可证审查 |
| **Robot Framework** | 开源社区 | Apache-2.0 | 免费开源，可按许可证商业使用 | 无软件许可费；企业支持/托管服务可收费 | 通用自动化测试框架，生态丰富，可扩展关键字 | 不是完整 RPA 产品；录制器、企业机器人管理和桌面治理需自行建设。适合测试和执行辅助 |
| **TagUI** | AI Singapore 发起，社区维护 | Apache-2.0 | 官方仓库称开源免费；可按许可证商业使用 | 无软件许可费；第三方服务另计 | 简单 DSL，支持网页、桌面和命令行自动化；跨 Windows/macOS/Linux | AI Singapore 已停止维护与支持，项目由社区继续维护；不建议作为核心长期底座 |
| **UI.Vision RPA** | UI.Vision / a9t9 | AGPL-3.0 与商业双许可 | 有免费开源版本 | 若修改、嵌入核心代码且不希望项目受 AGPL 约束，需商业许可；官方 FAQ 对未修改、保持独立的分发有特定说明 | 浏览器与视觉桌面自动化，OCR/图像识别方向丰富 | AGPL 对闭源集成影响大；应逐项阅读官方许可 FAQ，不能简单标记为“免费可嵌入” |

### 3.1 商业 RPA 厂商采购与接入核对清单

对 UiPath、UiBot、影刀、实在、弘玑、艺赛旗、金智维、容智等厂商，统一要求书面答复：

1. 是否允许 WorkPal 通过 API/CLI 启动客户已授权的机器人流程？
2. 是否允许 WorkPal 将机器人流程注册为应用助理的工具/技能？
3. 是否允许随 WorkPal 安装客户端运行时？
4. 是否允许 OEM、白标、嵌入式分发或二次销售？
5. 是否按终端、用户、机器人、并发数、执行次数或流程数计费？
6. 是否支持完全离线、内网和私有化部署？
7. API、SDK、CLI、回调、运行状态和结果下载是否包含在基础许可中？
8. 机器人运行时是否必须连接厂商云或中心控制台？
9. 是否支持国产 OS、CPU、浏览器和 WPS/Office？
10. 升级、补丁、长期支持版本和漏洞响应如何提供？

---

## 4. 开源底层自动化组件与框架

这类项目通常不是开箱即用的企业 RPA 产品，但更适合拆分成 WorkPal Provider、原子动作或平台能力。

| 项目/技术 | 主要用途 | 开源/许可证 | 免费与商业使用 | 优点 | 缺点与适用位置 |
|---|---|---|---|---|---|
| **RPA Framework** | Python RPA 库，桌面/浏览器/文件/Office 自动化 | Apache-2.0（按仓库和版本核对） | 免费开源，可按许可证商业使用 | Python 生态；模块化；关键字和库较丰富；适合封装 Provider | 不提供 WorkPal 所需完整企业工作台和治理；旧版 `RPA.Desktop.Windows` 与新版本组件迁移需核实，Windows 自动化重点评估 `RPA.Windows` |
| **pywinauto** | Windows 原生 GUI 自动化 | BSD-3-Clause（0.6.0+；更早版本许可证不同） | 免费开源，可商业使用并保留声明 | Python 直接操作 Win32/UIA 控件；轻量、易集成 | 对自绘控件、复杂 Electron/远程桌面场景可能有限；录制器和流程管理需自研 |
| **FlaUI** | Windows UI Automation / Win32 自动化 | MIT | 免费开源，可商业使用并保留许可声明 | .NET 技术成熟；UIA2/UIA3；适合独立 C# Host | 需要 .NET 运行时及跨进程桥接；与 Python Agent 之间需设计 IPC |
| **PyAutoGUI** | 鼠标、键盘、截图、坐标操作 | BSD（按当前仓库 LICENSE 核对） | 免费开源，可商业使用并保留声明 | 简单、跨平台入门门槛低 | 坐标型操作脆弱；窗口切换、缩放、分辨率变化易出错；不能作为唯一定位方案 |
| **SikuliX** | 基于图像匹配的桌面自动化 | MIT（按当前版本核对） | 免费开源，可商业使用并保留声明 | 对没有控件树的传统软件可用图像匹配 | 图像相似度和屏幕环境敏感；不适合单独承担高风险业务操作 |
| **dogtail** | Linux GNOME 桌面 Accessibility 自动化 | GPL-2.0（按当前仓库核对） | 免费开源；商业分发需履行 GPL 义务 | Linux AT-SPI 辅助功能树；适合 GNOME 桌面 | GNOME/AT-SPI 生态依赖；GPL 对分发方式有影响；需验证麒麟桌面环境 |
| **AT-SPI** | Linux Accessibility 接口 | GNOME/FreeDesktop 生态；具体库分别核对许可证 | 通常可免费使用，按依赖许可证履行义务 | Linux 原生可访问性语义；比纯坐标更可靠 | 不同桌面环境和应用暴露的可访问性信息差异较大 |
| **OpenCV** | 图像处理、模板匹配、视觉定位 | Apache-2.0（主项目） | 免费开源，可商业使用 | 视觉定位基础组件成熟 | 不是 RPA；需与截图、窗口、状态机和 OCR 组合 |
| **Tesseract OCR** | OCR 文字识别 | Apache-2.0 | 免费开源，可商业使用 | 本地离线 OCR；生态成熟 | 中文效果取决于模型、分辨率和界面；不提供控件交互 |
| **PaddleOCR** | OCR、版面和文字识别 | 主项目 Apache-2.0；模型、数据和依赖需另核对 | 免费开源，可商业使用，遵守各组件许可 | 中文 OCR 能力强；适合本地视觉辅助 | 模型体积、推理环境和硬件依赖需控制；不能代替原生 UIA |
| **Robot Framework** | 自动化测试/关键字编排 | Apache-2.0 | 免费开源，可商业使用 | 关键字扩展、测试报告、生态广 | 不是桌面 RPA 产品；与 WorkPal 自有流程模型可能重复 |
| **TagUI** | RPA DSL 与自动化执行 | Apache-2.0 | 免费开源，可商业使用 | DSL 简单，跨平台，支持网页、桌面和命令行 | 原发起机构已停止维护支持；社区维护状态需持续关注 |
| **UI.Vision RPA** | 浏览器扩展、宏和视觉桌面自动化 | AGPL-3.0 / 商业双许可 | 免费开源版本存在；闭源嵌入或修改分发需审查商业许可 | 可视化宏、浏览器和视觉自动化 | AGPL 对闭源产品集成影响大；官方对未修改、独立分发有特定说明，需按实际集成形态判断 |
| **Playwright** | 浏览器 DOM 自动化 | Apache-2.0 | 免费开源，可商业使用 | 稳定、现代浏览器自动化；适合网页任务 | 不负责原生 Windows 桌面客户端；浏览器自动化优先于 RPA，但不是桌面 RPA 替代品 |
| **Selenium** | 浏览器 WebDriver 自动化 | Apache-2.0 | 免费开源，可商业使用 | 标准化、生态成熟、浏览器覆盖广 | 复杂现代 Web 场景的工程体验需按需求评估；不是桌面 RPA |
| **agent-browser** | Agent 驱动的浏览器自动化 CLI/Skill | 以 Vercel Labs 仓库当前 LICENSE 为准 | 需核对仓库许可证及依赖 | 适合 Agent 调用浏览器操作；CLI/Skill 形态易于集成 | 只解决浏览器，不解决完整桌面 RPA；版本和许可证需锁定 |
| **Computer Use / Vision Agent** | 模型观察屏幕并决定操作 | 取决于具体模型、框架和服务条款 | 开源模型可本地部署；闭源模型/云 API 可能按量收费 | 适合动态界面和非结构化操作；补足控件树不足 | 视觉动作不确定；成本、延迟和安全风险较高；高风险操作必须确认和核验 |

### 4.1 组件选择建议

- Windows 控件自动化：优先验证 Astron RPA 的 picker、locator、GUI 和 actionlib；不适配时评估 RPA.Windows、pywinauto 或 FlaUI。
- Windows 视觉兜底：OpenCV + OCR + 截图 + 明确状态断言；PyAutoGUI 仅作为输入设备动作层。
- Linux 桌面：优先评估 AT-SPI；dogtail 可作为参考实现，但需关注 GPL 和 GNOME 依赖。
- 浏览器：优先 Playwright 或现有 browser skill / agent-browser，不要为了浏览器自动化引入完整桌面 RPA。
- 文档、Excel、PDF：优先确定性文档处理库/API，不要无必要地模拟鼠标操作。
- Agent Computer Use：作为动态补充，不作为确定性批处理的唯一执行方案。

---

## 5. 重点候选深度分析

### 5.1 Astron RPA：完整开源产品优先验证

项目：<https://github.com/iflytek/astron-rpa>

优先研究原因：

- 项目以开源方式发布，公开仓库列出执行框架、元素拾取、定位技术和动作库等模块。
- 有完整 RPA 产品形态，不只是单个 Python 自动化库。
- Electron 桌面端与 Python 自动化组件的技术方向，与 WorkPal 有一定相似性。
- 有元素拾取、定位、GUI 动作、流程执行等值得复用或借鉴的模块。
- 项目定位为 Agent-ready RPA，理念与 WorkPal 的 Agent + 自动化组合接近。

**重要许可提示：** 本报告不把 Astron RPA 武断标成 Apache-2.0。GitHub 页面检索结果展示的是笼统的 Open Source License 描述。正式集成前必须打开目标 commit 的 LICENSE、NOTICE、子目录许可证和全部依赖清单，确认具体许可证及商业分发义务。

#### 5.1.1 重点模块（源码核查清单）

| 模块/包名（按项目公开结构线索） | 关注能力 | WorkPal 可能用途 | 必须验证 |
|---|---|---|---|
| `astronverse.picker` | 元素拾取 | WorkPal 元素捕获 | 是否可独立运行、是否绑定原 UI |
| `astronverse.locator` | 定位器 | 转换或适配 `locators.json` | 定位器格式、匹配策略、稳定性 |
| `astronverse.actionlib` | 原子动作定义与执行 | WorkPal 原子动作库 | 参数协议、错误模型、依赖 |
| `astronverse.executor` | 流程执行引擎 | 参考或复用执行器 | 与现有 Runner 职责重叠程度 |
| `astronverse.scheduler` | 引擎调度 | 参考任务调度 | 不建议替代 Platform 调度 |
| `astronverse.trigger` | 触发器 | 参考事件触发 | 与 WorkPal/Platform 触发模型重叠 |
| `astronverse.baseline` | RPA 框架核心 | 基础运行能力 | 依赖和可拆分程度 |
| `astronverse.websocketserver` / `websocketclient` | WebSocket 通信 | 参考进程通信 | 是否可替换为 WorkPal IPC/JSON-RPC |
| `astronverse.vision` / GUI 相关能力 | 视觉与桌面操作 | 视觉和 GUI Provider | 依赖、平台支持、准确率 |
| `astronverse.browser` | 浏览器自动化 | 可选浏览器能力 | 是否与 Playwright/现有 Skill 重叠 |
| `astronverse.excel` / `docx` / `pdf` | Office 与文档操作 | 文档能力参考 | 是否有更轻量的库可替代 |

上述模块名称是源码审查清单，不代表已完成独立性、稳定性或 API 兼容性验证。应锁定具体 commit 后逐个检查。

#### 5.1.2 三种集成深度

| 方案 | 实现 | 优点 | 风险 | 建议 |
|---|---|---|---|---|
| C1：独立服务/进程调用 | 保留 Astron RPA 运行环境，WorkPal 通过本机 IPC/API 调用 | 最快验证、隔离依赖 | 可能保留较多原产品结构 | 第一阶段 PoC |
| C2：拆分核心组件 | 复用 picker、locator、GUI、actionlib，接入 WorkPal Provider | 可控、较轻、避免完整产品重复 | 需要处理依赖和接口改造 | 验证成功后的优先方向 |
| C3：Fork 整个项目 | 将完整 Astron RPA 改造为 WorkPal 子系统 | 功能完整、初期可能省部分工作 | 与 WorkPal UI/Runner/治理重复，长期合并成本高 | 不建议一开始采用 |

### 5.2 UiPath：外部机器人生态连接器

建议映射：

| UiPath | WorkPal 对应概念 |
|---|---|
| Studio | 外部流程开发工具 |
| Robot | 外部执行器 |
| Orchestrator | 外部机器人控制平面 |
| Activities | 外部动作能力 |
| Process | 外部流程/可调用技能 |

WorkPal 不必复制 UiPath Studio，也不应把 Orchestrator 职责全部引入本地客户端。可以通过 Robot CLI 或 Orchestrator API 启动已授权流程、传递输入、查询状态和读取输出。具体 CLI/API 能力和许可随 UiPath 版本而异，应以对应版本官方文档为准。

### 5.3 UiBot：客户既有资产连接器

定位为“已有 UiBot 商业环境的兼容连接器”，而非 WorkPal 的免费默认引擎。重点核验：

- 当前 UiBot/APA 产品线及社区版支持状态；
- Commander OpenAPI 对应版本和授权；
- 是否允许第三方应用触发流程；
- 是否允许 WorkPal 随包分发机器人运行时；
- 离线部署、国产系统、OEM 和并发授权。

### 5.4 影刀：交互体验参考与外部连接器

重点研究元素拾取和定位体验、录制与流程调试、变量/参数/异常处理、机器人执行和团队管理，以及 API、私有化和 OEM 商业条款。社区版免费不代表可以在 WorkPal 商业产品中嵌入、打包或再分发。

### 5.5 RPA Framework、pywinauto、FlaUI

如果 Astron RPA 模块不能独立拆分，可用以下组合实现自主路线：

- `RPA.Windows` / RPA Framework：Python 自动化关键字和封装。
- pywinauto：Windows Win32/UIA 控件访问。
- FlaUI：.NET 独立 Host，处理 pywinauto 难以覆盖的控件或 UIA 场景。

不建议三套都变成产品必需依赖。应选一个主 Provider，其他作为按需适配或专项补充。

---

## 6. 推荐 WorkPal RPA 架构

### 6.1 总体结构

```text
启元 AI WorkPal
├── Agent Harness / JiuwenSwarm
│   ├── 任务理解与规划
│   ├── 技能选择
│   ├── 工具调用
│   └── 结果总结
│
├── 应用助理 / Skill
│   ├── SKILL.md
│   ├── workflow/steps.json
│   └── meta/
│       ├── manifest.json
│       └── locators.json
│
├── Automation Gateway（统一执行入口）
│   ├── 权限与能力检查
│   ├── 用户确认 / 风险策略
│   ├── 任务状态与取消
│   ├── 超时、重试与幂等
│   ├── 证据采集与结果核验
│   └── 审计与事件
│
├── Desktop Provider
│   ├── Astron Provider（PoC）
│   ├── Windows UIA Provider
│   │   ├── RPA.Windows / pywinauto
│   │   └── FlaUI Host（可选）
│   ├── Linux AT-SPI Provider
│   │   └── dogtail（可选）
│   ├── Vision Provider
│   │   ├── Screenshot
│   │   ├── OpenCV
│   │   └── OCR
│   └── External RPA Provider
│       ├── UiPath
│       ├── UiBot / APA
│       ├── 影刀
│       └── 其他厂商
│
└── Local Execution Host
    ├── IPC / JSON-RPC
    ├── 独立进程与依赖隔离
    ├── 权限最小化
    └── 运行日志与崩溃恢复
```

### 6.2 统一桌面动作 API（建议草案）

```typescript
interface DesktopAutomationProvider {
  listWindows(): Promise<WindowInfo[]>;
  bindWindow(target: WindowSelector): Promise<WindowHandle>;
  getUiTree(window: WindowHandle): Promise<UiNode[]>;
  screenshot(window?: WindowHandle): Promise<Screenshot>;
  findElement(locator: Locator): Promise<ElementMatch[]>;
  readElement(element: ElementRef): Promise<ElementValue>;
  click(element: ElementRef): Promise<ActionReceipt>;
  setValue(element: ElementRef, value: string): Promise<ActionReceipt>;
  select(element: ElementRef, value: string): Promise<ActionReceipt>;
  toggle(element: ElementRef, value: boolean): Promise<ActionReceipt>;
  pressKey(keys: string[]): Promise<ActionReceipt>;
  waitFor(condition: WaitCondition): Promise<ActionReceipt>;
  assertState(assertion: StateAssertion): Promise<VerificationResult>;
  cancel(runId: string): Promise<void>;
}
```

该接口是建议草案，不代表 WorkPal 已实现。正式 Schema 应与现有 Runner、MCP Wrapper 和技能定义协调。

### 6.3 为什么保留独立 Host

不要把 Python RPA 库直接塞入 Electron 主进程或 TypeScript Agent Core：

- RPA 依赖可能包含 Python、.NET、原生 DLL、OCR 模型等；
- 独立进程更容易隔离崩溃、权限和依赖；
- 可以按 OS/CPU 加载不同 Provider；
- 可通过 IPC/JSON-RPC 做统一协议；
- 后续替换 Astron、pywinauto 或其他实现时，不必改动 Agent Core。

MCP 可以作为 Agent 可见的受控工具接口，但内部 Runner 与 Provider 之间建议保留稳定的类型化协议，不要让 MCP 成为唯一内部通信机制。

---

## 7. 录制器与流程技能设计

### 7.1 录制器不能只录坐标

录制事件优先级：

1. 控件语义：控件类型、名称、AutomationId、父子层级；
2. 窗口上下文：进程、标题、窗口句柄、应用标识；
3. 操作意图：点击、输入、选择、勾选、快捷键；
4. 视觉后备：截图区域、图像特征、OCR 文本；
5. 坐标信息：仅作为最后后备。

### 7.2 录制到技能的过程

```text
用户选择目标应用
  ↓
启动录制 / 元素拾取
  ↓
捕获控件语义和操作事件
  ↓
敏感输入暂停录制或脱敏
  ↓
生成初始步骤和 Locator
  ↓
AI 辅助参数化、命名、补充等待与断言
  ↓
用户编辑、回放和测试
  ↓
编译为现有 Skill / Workflow 格式
  ↓
本地测试与权限声明
  ↓
审核后发布到 Platform 能力市场
```

### 7.3 流程步骤示例

```json
{
  "id": "step-001",
  "type": "desktop.click",
  "target": {
    "window": {
      "process": "legacy-app.exe",
      "title": "业务办理系统"
    },
    "locator": {
      "strategy": "automation_id",
      "value": "btnSearch"
    }
  },
  "timeout_ms": 5000,
  "retry": {
    "max_attempts": 1,
    "verify_before_retry": true
  },
  "evidence": {
    "capture_screenshot": true,
    "verify_after_action": true
  }
}
```

该示例为概念格式，正式格式需要与当前 `workflow/steps.json` 和 `meta/locators.json` 的真实结构对齐。

---

## 8. 可信执行与安全要求

桌面自动化可能操作真实业务系统，不能只依赖模型“判断执行成功”。

### 8.1 必须具备的保护

- **目标窗口绑定：** 操作前确认目标进程和窗口，禁止无上下文全局点击。
- **唯一匹配：** 定位器命中多个元素时不得盲目选择第一个。
- **危险动作确认：** 提交、删除、付款、审批、归档、对外发送等操作按风险策略要求人工确认。
- **敏感信息保护：** 密码、身份证号、手机号等不得写入普通录制日志；截图和 OCR 结果按数据分级脱敏。
- **幂等控制：** 不确定动作是否已产生业务效果时，先查询业务状态，不得直接重试造成重复提交。
- **动作后核验：** 读取页面状态、业务回执、编号或目标文件，独立验证执行结果。
- **取消和恢复：** 支持用户中止、超时、异常恢复及可追溯运行记录。
- **权限隔离：** 仅授予完成任务所需的窗口、文件、进程和系统权限。
- **证据链：** 保存步骤、输入摘要、输出摘要、状态、截图引用及业务回执；按策略限制原始截图留存。
- **外部机器人边界：** 外部 RPA 返回成功状态不等于业务成功，WorkPal 仍须做独立核验。

### 8.2 失败重试原则

1. 第一次执行返回超时或连接中断；
2. WorkPal 将结果标记为 `unknown`，而不是直接标记为 `failed`；
3. 查询业务系统当前状态；
4. 如果业务已完成，记录成功回执，不再执行；
5. 如果业务明确未执行，才允许按策略重试；
6. 如果状态无法确认，暂停并请求人工处理。

---

## 9. Windows、Linux 与信创适配策略

| 平台 | 首选技术路径 | 备用技术 | 重点验证 |
|---|---|---|---|
| Windows 10/11 | Astron RPA 组件 / Windows UIA | RPA.Windows、pywinauto、FlaUI | Win32、WPF、WinForms、Electron、自绘控件、管理员权限 |
| 国产 Windows 兼容环境 | 同 Windows Provider | 视觉/OCR | 具体操作系统版本和应用兼容性 |
| Linux GNOME | AT-SPI | dogtail、视觉/OCR | Accessibility 树、权限、桌面会话 |
| 银河麒麟 / 统信 UOS | 先验证 AT-SPI 和系统可访问性接口 | 视觉/OCR | 发行版版本、桌面环境、国产 CPU |
| LoongArch64 / 龙芯 3A6000 | 原生可用组件优先，必要时独立构建 | 视觉自动化 | Python wheel、原生依赖、浏览器、OCR、桌面 API |
| ARM64 | 对应架构原生依赖和模型 | 远程执行/外部机器人 | Electron、Python、OCR、浏览器和驱动支持 |

针对龙芯 3A6000、LoongArch64、银河麒麟 V10 SP1、glibc 2.28 环境，不要假设 Windows RPA 方案可以直接移植。建议把 Linux 信创适配作为独立 Provider 项目，先做可访问性能力探测，再决定是否使用视觉自动化。

---

## 10. 商业许可与分发风险

### 10.1 常见许可证的工程含义

| 许可证 | 一般特征 | WorkPal 关注点 |
|---|---|---|
| Apache-2.0 | 宽松许可，允许商业使用、修改和分发；需保留声明、NOTICE 等要求 | RPA Framework、Robot Framework、TagUI、Playwright 等项目需核对当前版本和依赖 |
| MIT | 宽松许可，保留版权和许可声明 | FlaUI、部分 OpenRPA 仓库可按对应许可证商业集成 |
| BSD-2/3-Clause | 宽松许可，保留声明及免责声明 | pywinauto、PyAutoGUI |
| GPL-2.0 / GPL-3.0 | Copyleft；分发衍生作品时可能触发源码提供等义务 | dogtail 等需做开源合规审查 |
| AGPL-3.0 | 网络服务场景也可能触发源码提供义务 | UI.Vision 核心需特别谨慎；其另有商业许可 |
| MPL-2.0 | 文件级 Copyleft，修改 MPL 文件通常需按 MPL 提供源代码；更大作品可在条件下采用不同许可 | OpenRPA 某些仓库/分支使用 MPL-2.0，必须锁定来源 |
| 商业专有许可 | 使用范围由 EULA/合同确定 | UiPath、UiBot、影刀等必须核实嵌入、分发和转售授权 |

### 10.2 WorkPal 第三方软件清单（SBOM）

每个依赖至少登记：

- 项目名称、仓库地址、版本和 commit；
- SPDX License Identifier；
- 直接依赖和传递依赖；
- 修改情况；
- 是否随安装包分发；
- 是否作为独立进程调用；
- 是否涉及模型、浏览器驱动或字体；
- NOTICE、版权声明和源码提供义务；
- 商业授权、OEM 或再分发证明；
- 安全漏洞和升级负责人。

### 10.3 “免费”判定口径

| 说法 | 是否足以认定 WorkPal 可免费商用 |
|---|---|
| GitHub 有源码 | 否，必须检查 LICENSE |
| Apache/MIT/BSD 开源 | 通常可以按许可证商用，但仍需履行义务 |
| 有免费社区版 | 否，需检查用途、组织规模和分发限制 |
| 免费个人版 | 否，通常不能推导出企业商业使用权 |
| 免费本地执行 | 否，云端、无人值守、API 或机器人可能另收费 |
| 免费开发者计划 | 否，不能推导出嵌入、OEM 或再分发权 |
| 商业版支持 API | 否，需确认 API 是否包含在购买许可中 |
| 可调用客户自有机器人 | 仍需确认第三方调用及集成是否允许 |

---

## 11. 选型结论与推荐路线

### 11.1 最终推荐

**不建议自研一整套完整 RPA，也不建议把 WorkPal 绑定到某一家商业 RPA。**

建议采用：

> **WorkPal 自有 Automation Gateway / Runner + 开源桌面自动化 Provider + 可插拔商业 RPA Connector。**

具体优先级：

1. **Astron RPA：** 第一优先源码 PoC，重点验证 picker、locator、GUI、actionlib 是否可拆分；许可证需专项确认。
2. **RPA Framework / RPA.Windows：** Python 侧底层能力补充。
3. **pywinauto：** Windows 原生控件自动化备选。
4. **FlaUI：** 需要更强 .NET/UIA 能力时作为独立 Host。
5. **AT-SPI / dogtail：** Linux 桌面专项适配，先确认许可证和桌面环境。
6. **OpenCV + OCR：** 视觉兜底，不作为唯一主路径。
7. **UiPath / UiBot / 影刀 / 其他商业 RPA：** 外部连接器，服务于已有商业 RPA 资产的客户。
8. **OpenRPA：** 完整开源 RPA 参考和备选，先核对具体仓库、许可证与架构耦合。
9. **TagUI：** 可研究 DSL 和跨平台执行思路，但因原发起机构已停止维护支持，不建议作为核心长期底座。
10. **UI.Vision：** 可研究浏览器/视觉宏，但 AGPL/商业双许可要结合实际分发方式审查。

### 11.2 分阶段实施建议

| 阶段 | 工作内容 | 产出 | 建议时间（粗估） |
|---|---|---|---|
| P0：源码与许可审查 | 固定 Astron commit；梳理模块依赖、许可证、服务端依赖 | 技术审查报告、SBOM 初稿 | 2–4 天 |
| P1：最小 PoC | 启动独立 Host；枚举窗口、截图、拾取元素、点击、输入、读取状态 | 可运行 Demo | 3–5 天 |
| P2：Provider 适配 | 定义统一接口；对接现有 Runner；完成状态、取消和异常协议 | Desktop Provider | 1–2 周 |
| P3：技能流程接入 | 将录制/编辑结果映射到当前 Skill/Workflow Schema | 可执行自动化技能 | 1–2 周 |
| P4：可信执行 | 权限、人工确认、幂等、动作核验、证据和审计 | 安全执行闭环 | 1–2 周 |
| P5：外部 RPA Connector | 选择一家客户实际使用的商业 RPA 做 API/CLI 接入 | 外部机器人连接器 | 1–2 周 |
| P6：信创适配 | 麒麟/统信/龙芯环境探测和 AT-SPI/OCR 验证 | Linux Provider 可行性报告 | 单独评估 |

以上是工程量级估算，不是承诺排期；实际工作量取决于 Astron 组件耦合、现有 Runner 状态和测试应用复杂度。

### 11.3 PoC 验收标准

至少选取真实业务客户端，验证：

- 能正确识别并绑定目标窗口；
- 能读取控件树及关键控件属性；
- 能稳定拾取并定位按钮、输入框、下拉框和表格；
- 中文输入后可读取并核验实际值；
- 窗口切换、分辨率变化、弹窗和应用重启时行为可控；
- 多匹配、零匹配、超时、进程退出均能安全失败；
- 提交类动作不因超时而重复执行；
- 用户可以中止任务；
- 运行结果有独立业务回执或状态证据；
- 离线环境可运行；
- 代表性流程重复测试不少于 100 次，记录成功率、失败类型和恢复方式。

“100 次通过”只是初步稳定性验证，不等于生产可靠性证明。高风险流程仍需更长周期、更多样本和人工验收。

---

## 12. 下一步必须完成的核查事项

### 12.1 Astron RPA 源码核查

- [ ] 锁定 GitHub 当前 release、commit 和许可证文件。
- [ ] 检查根目录及所有子目录 LICENSE。
- [ ] 生成依赖 SBOM，检查 GPL/AGPL 等传递依赖。
- [ ] 确认 `picker`、`locator`、`actionlib`、GUI 能力是否可独立安装。
- [ ] 确认是否必须依赖 Astron RPA 服务端、数据库、认证或消息服务。
- [ ] 检查 Python 版本、Electron 版本及原生依赖。
- [ ] 验证 Windows 传统桌面应用、WPF、WinForms、Electron 和自绘控件。
- [ ] 验证 Linux、麒麟、统信和 LoongArch 支持情况。
- [ ] 评估定位器格式到 WorkPal `locators.json` 的映射成本。

### 12.2 商业厂商核查

- [ ] UiPath：Community 资格、机器人额度、Robot CLI、Orchestrator API、OEM。
- [ ] UiBot/APA：当前社区版政策、Commander API、机器人许可、离线部署。
- [ ] 影刀：社区版用途边界、企业 API、私有化、OEM 和机器人计费。
- [ ] 实在/弘玑/艺赛旗/金智维/容智：统一发出接口与授权问卷。
- [ ] Power Automate Desktop：本地桌面流、无人值守和云端计划的许可边界。
- [ ] Automation Anywhere：Community Edition 组织资格、机器数和商业升级条件。

---

## 13. 官方参考资料与项目入口

> 官方价格、社区版政策和许可证会变化。以下入口用于复核；采购或分发前应重新检查页面、下载包和合同。

### 13.1 开源项目

- Astron RPA：<https://github.com/iflytek/astron-rpa>
- RPA Framework：<https://github.com/robocorp/rpaframework>
- pywinauto：<https://github.com/pywinauto/pywinauto>
- FlaUI：<https://github.com/FlaUI/FlaUI>
- OpenRPA（MPL-2.0 仓库）：<https://github.com/open-rpa/openrpa>
- OpenRPA（RPAAlliance 仓库，MIT）：<https://github.com/RPAAlliance/OpenRPA>
- Robot Framework：<https://github.com/robotframework/robotframework>
- TagUI：<https://github.com/aisingapore/TagUI>
- UI.Vision RPA：<https://github.com/nanox/UiVision-RPA>
- PyAutoGUI：<https://github.com/asweigart/pyautogui>
- SikuliX：<https://github.com/RaiMan/SikuliX1>
- dogtail：<https://github.com/dogtail/dogtail>
- OpenCV：<https://github.com/opencv/opencv>
- Tesseract OCR：<https://github.com/tesseract-ocr/tesseract>
- PaddleOCR：<https://github.com/PaddlePaddle/PaddleOCR>
- Playwright：<https://github.com/microsoft/playwright>
- Selenium：<https://github.com/SeleniumHQ/selenium>
- agent-browser：<https://github.com/vercel-labs/agent-browser>

### 13.2 商业产品

- UiPath：<https://www.uipath.com/>
- UiPath Developers / Community：<https://www.uipath.com/developers>
- UiPath Community 文档：<https://docs.uipath.com/overview/other/latest/overview/community>
- Automation Anywhere Community Edition：<https://www.automationanywhere.com/products/enterprise/community-edition>
- 来也科技：<https://laiye.com/>
- 来也文档：<https://documents.laiye.com/>
- 影刀 RPA 价格与版本：<https://www.yingdao.com/buy>
- 影刀 2026 价格说明：<https://www.yingdao.com/encyclopedia/detail?uuid=987893237067911168>
- Microsoft Power Automate：<https://www.microsoft.com/power-platform/products/power-automate>
- Automation Anywhere：<https://www.automationanywhere.com/>
- Blue Prism：<https://www.blueprism.com/>
- 实在智能：<https://www.ai-indeed.com/>
- 弘玑 Cyclone：<https://www.cyclone-robotics.com/>
- 艺赛旗：<https://www.i-search.com.cn/>
- 金智维：<https://www.kingwise.com/>
- 容智信息：<https://www.rpa-china.com/>

### 13.3 本轮已核验的重点事实来源

- UiPath Community 当前计划与额度：<https://docs.uipath.com/overview/other/latest/overview/community>；<https://docs.uipath.com/automation-cloud/automation-cloud/latest/admin-guide/community-plan>
- Automation Anywhere Community Edition 的资格和限制：<https://www.automationanywhere.com/products/enterprise/community-edition>
- 影刀当前社区版非商业使用边界和版本说明：<https://www.yingdao.com/buy>
- 影刀 2026 公开价格说明：<https://www.yingdao.com/encyclopedia/detail?uuid=987893237067911168>
- UiBot 产品模块及 5.X 社区版停止服务公告：<https://laiye.com/news/post/2260.html>
- Astron RPA 项目模块结构：<https://github.com/iflytek/astron-rpa>
- pywinauto 项目及 BSD-3-Clause 说明：<https://github.com/pywinauto/pywinauto>
- FlaUI MIT 许可证：<https://github.com/FlaUI/FlaUI/blob/main/LICENSE.txt>
- OpenRPA MPL-2.0 仓库：<https://github.com/open-rpa/openrpa/blob/master/LICENSE>
- OpenRPA MIT 仓库：<https://github.com/RPAAlliance/OpenRPA/blob/master/LICENSE>
- TagUI Apache-2.0 及原发起机构停止维护说明：<https://github.com/aisingapore/TagUI>
- UI.Vision AGPL/商业双许可说明：<https://github.com/nanox/UiVision-RPA/blob/master/LICENSE.txt>
- 弘玑产品演进及当前定位：<https://www.cyclone-robotics.com/>

---

## 14. 最终建议

WorkPal 的核心竞争力应该是 **Agent 对任务的理解与规划、统一执行入口、可复用技能、企业分发治理、可信数据与结果核验**，而不是重新做一套与 UiPath、影刀同类的完整 RPA 平台。

最务实的路线是：

1. 先用 Astron RPA 做源码级 PoC，优先验证元素拾取、定位器和原子动作；先查清许可证，不预设 Apache-2.0。
2. 让 WorkPal 自己掌握 Runner、Skill 格式、权限、审计、人工确认、幂等和结果核验。
3. 对 Astron 不适配的 Windows 控件场景，使用 RPA.Windows、pywinauto 或 FlaUI 补齐。
4. Linux 信创能力单独建设 AT-SPI/OCR Provider，不承诺未经测试的 LoongArch 支持。
5. UiPath、UiBot、影刀等只作为外部 RPA Connector，允许客户复用已有机器人资产。
6. 所有商业 RPA 的 OEM、运行时再分发、第三方触发和机器人计费均须取得厂商书面确认。

**最终架构方向：开源组件提供自动化执行能力，WorkPal 提供智能体和可信执行，Platform 提供企业级治理，商业 RPA 通过连接器接入。**
