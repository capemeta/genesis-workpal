> **项目说明**：**genesis WorkPal** 是基于 [openJiuwen-ai/jiuwenswarm](https://github.com/openJiuwen-ai/jiuwenswarm)（Apache-2.0）Fork 并长期独立演进的衍生项目。
> 协作与分支规范见：[Git 协作与官方同步指南](docs/workpal/Git协作与官方同步指南_2026-11-30.md)。
> 启元服务配置、剩余联网入口和上线验证见 [私有化部署与剩余外联清单](docs/workpal/私有化部署与剩余外联清单_2026-12-29.md)。
> 本地执行、企业工具与远程 Run 的边界见 [genesis WorkPal 与 Platform 能力接入设计](docs/workpal/顶层设计/工作台与平台能力接入设计_2026-12-04.md)。
> [应用助理统一执行与可信数据设计](docs/workpal/应用助理/应用助理统一执行与可信数据设计_2026-12-17.md) 涵盖统计核验、常用任务、录制示教与执行恢复。
> [应用助理开发实施与验收计划](docs/workpal/应用助理/应用助理开发实施与验收计划_2026-12-17.md) 按阶段拆解 WorkPal 本地自动化、跨系统数据核验与助理配置的开发和放行条件。
> [轻量级 Web 工作流设计提案](docs/workpal/应用助理/轻量级Web工作流设计器与浏览器自动化设计_2026-12-20.md)说明如何从示教生成可编辑步骤、配置翻页并核验结果。
> [应用助理工作台与分发治理设计](docs/workpal/应用助理/应用助理工作台与分发治理设计_2026-12-19.md)及[分享发布原型](docs/workpal/应用助理/应用助理工作台与分享发布交互原型_2026-12-19.html)说明本机组装、同事分享与企业发布的边界。
> 在[WorkPal 原型](docs/workpal/应用助理/应用助理与自动化工作台交互原型_2026-12-17.html)体验应用助理，查看 [Studio 管理预览](docs/workpal/应用助理/应用助理与自动化工作台交互原型_2026-12-17.html#studio) 和[组织配置与自动化交互设计](docs/workpal/应用助理/应用助理组织配置与自动化交互设计_2026-12-17.md)了解企业自建、受托交付与 RPA 接入。
> [WorkPal 在线办公编辑与人机协同架构设计](docs/workpal/顶层设计/WorkPal在线办公编辑与人机协同架构设计_2026-12-13.md) 包含交互原型、消息契约和分阶段验收方案。
> 产品化与界面视觉升级方案见：[启元AI WorkPal 产品化与 UI 视觉升级设计方案](docs/workpal/产品化与UI视觉升级设计方案_2026-12-01.md)。
> Platform 技能接入落地设计见：[Genesis Platform 技能接入 WorkPal 落地设计方案](docs/workpal/Platform技能接入落地设计方案_2026-12-03.md)。
> 国产电脑 / 银河麒麟 V10 开发环境搭建与跨平台适配指南见：[国产电脑与麒麟V10开发及跨平台适配最佳实践](docs/workpal/国产电脑适配/国产电脑与麒麟V10开发及跨平台适配最佳实践_2026-12-15.md)，龙芯样机实测台账与 AI 交接见：[龙芯3A6000麒麟V10适配实操台账与AI交接手册](docs/workpal/国产电脑适配/龙芯3A6000麒麟V10适配进展与实操台账_2026-12-16.md)。
> WorkPal 客户端下载、分发与安全更新现行架构（基于独立 Admin + Portal 拓扑）、跨平台契约及收口计划见 [WorkPal 客户端分发与更新架构定稿](docs/workpal/统一市场%20发布设计/WorkPal客户端分发与更新架构定稿_2026-12-29.md)（替代 2026-12-12 至 12-17 历史草案）。
> Skyvern 调研与 WorkPal 应用助理自动化优化建议（补充 12-26 / 12-28 设计的源码级对比、边界与优先级建议）见 [Skyvern 调研与 WorkPal 应用助理自动化优化建议](docs/workpal/应用助理/开源项目-Skyvern调研与WorkPal应用助理自动化优化建议_2027-01-01.md)。
> Stagehand 调研与 WorkPal 应用助理自动化优化建议（受限决策协议、候选上下文树、有界自愈，含反思一轮与最终方案）见 [Stagehand 调研与 WorkPal 应用助理自动化优化建议](docs/workpal/应用助理/开源项目-Stagehand调研与WorkPal应用助理自动化优化建议_2027-01-01.md)。
> WorkPal 应用助理浏览器自动化与轻量 RPA 的设计实现现状（现行架构、契约、存储布局与开源对标维度索引）见 [WorkPal 应用助理浏览器自动化与轻量 RPA 设计实现现状](docs/workpal/应用助理/WorkPal应用助理浏览器自动化与轻量RPA设计实现现状_2027-01-01.md)。
> [WorkPal 应用助理浏览器自动化与轻量 RPA 后续开发总体设计与落地路线](docs/workpal/应用助理/WorkPal应用助理浏览器自动化与轻量RPA后续开发总体设计与落地路线_2027-01-01.md)涵盖 A5 回归、分页计数与合并单元格保护、导航与录制安全、流程复用、受控写入和分批验收。
> 配套的 [十项调研取舍与分页、录制、批处理落地设计](docs/workpal/应用助理/WorkPal应用助理十项调研取舍与分页录制批处理落地设计_2027-01-01.md) 覆盖源码对照、参数绑定、执行边界和验收反例。
> [BrowserSkill 补充调研与应用助理优化建议](docs/workpal/应用助理/开源项目-BrowserSkill调研与WorkPal应用助理自动化优化建议_2027-01-01.md) 包含 Chromium 表格对照实验、录制转草稿与动作前核验。
> Windows x64 与龙芯麒麟（`loongarch64-abi1`）发布打包、版本号与后端地址配置说明见：[WorkPal 发布打包指南](PACKAGING.md)。

---

<p align="center">
  <img src="docs/assets/images/logo.svg" alt="JiuwenSwarm Logo" width="160" />
</p>

<h1 align="center">JiuwenSwarm</h1>

<p align="center">
  <strong>懂你所想自主演进，蜂群协作完成复杂任务</strong>
</p>

<p align="center">
  <a href="README_CN.md">中文</a>
  ·
  <a href="README.md">English</a>
  ·
  <a href="docs/README.md">文档</a>
  ·
  <a href="docs/README_EN.md">Docs</a>
  ·
  <a href="https://openjiuwen.com">官网</a>
  ·
  <a href="https://gitcode.com/openJiuwen/jiuwenswarm">GitCode</a>
</p>

<p align="center">
  <a href="LICENSE">
    <img src="https://img.shields.io/badge/license-Apache--2.0-green.svg" alt="License" />
  </a>
  <a href="https://gitcode.com/openJiuwen/jiuwenswarm/releases">
    <img src="https://img.shields.io/pypi/v/workswarm.svg" alt="Release" />
  </a>
  <img src="https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13%20%7C%203.14-blue.svg" alt="Python 3.11, 3.12, 3.13, 3.14" />
  <img src="https://img.shields.io/badge/os-Windows%20%7C%20macOS%20%7C%20Linux-lightgrey.svg" alt="OS Support" />
  <img src="https://img.shields.io/badge/agent-coordination--engineering-purple.svg" alt="Coordination Engineering" />
  <img src="https://img.shields.io/badge/skill-self--evolution-teal.svg" alt="Skill Self-Evolution" />
</p>

<p align="center">
  <img src="docs/assets/images/jiuwenswarm布局概览.png" alt="JiuwenSwarm 产品界面预览" />
</p>

---

## 简介

**JiuwenSwarm** 是一款让多智能体真正协作起来的 Agent 系统，面向需要自动化处理复杂任务的开发者和团队，帮助用户通过自然语言驱动多 Agent 协作、Skill 自演进和工具调用，实现从意图到结果的端到端交付。与同类项目相比，JiuwenSwarm 的核心差异在于：Skill 自演进让能力越用越强、蜂群协作让多 Agent 专业分工、协同完成复杂任务、多端接入覆盖主流 IM 平台。

### 为什么选择 JiuwenSwarm

| 能力 | 价值 |
| --- | --- |
| 多智能体协作 | 复杂任务不再是一个 Agent 的战场：Leader 自动拆解任务、组建团队，多个 Agent 专业分工、动态协商 |
| 分布式 Agent Swarm | 突破单机算力瓶颈：Leader/Teammate 跨进程、跨机器部署，多机协同处理大规模任务 |
| Swarmflow | 用 Python 工作流脚本做确定性多阶段编排：Leader 驱动各阶段 Agent 衔接；支持 **HITL**（`human` / `human_session`）、**Team token 预算**、TUI **`/swarmflows`** 运行树监控，以及 worker 可选开启的**渐进式工具暴露**（`swarmflow_progressive_tool`） |
| Skill 自演进 | 能力越用越强而非越跑越僵：执行出错或用户不满时自动检测信号、优化 Skill 定义 |
| Skill Hub 流通 | 能力资产一次沉淀、处处复用：Skill 在开发者之间搜索、安装、组合与二次创作 |
| App Hub | 在应用市场安装应用。分享本地应用时，从应用卡片点击 **发布到 Hub**，登录并预览待上传文件后提交。 |
| Auto Harness | 评测驱动、端到端自动优化 Harness：不是训练模型权重，而是让 Harness 在实战中自动学习、自动优化 |
| AI 基础设施亲和 | 一套系统适配多种推理后端：兼容华为云 MaaS 等主流平台，支持 OpenAI 兼容接口与本地模型 |
| 工具权限与安全防护 | 每一步操作都在你的掌控中：工具执行前审批、文件访问白名单、敏感操作拦截 |

## 最新动态

- **2026-05-18**：`v0.2.0` 发布，JiuwenClaw 正式升级为 JiuwenSwarm，桌面端发布与自动更新、Swarm 模式与演进能力增强、CLI/TUI 命令扩展。
- **2026-05-21**：openJiuwen 圆桌派直播，开放式分享 Swarm Skills Hub 生态共建与 Skills 自演进。
- **2026-06-02**：`v0.2.1` 发布，Swarm 集群模式前端显示优化、TUI 接入 Auto Harness 新指令、自动化演进与定时任务体系完善。
- **2026-06-12**：受邀参加新加坡 Lorong AI 社区活动。

## 安装与启动

### 桌面版

| 系统 | 下载链接 | 说明 |
| --- | --- | --- |
| Windows | [下载 Windows 版本](https://openjiuwen.com/jiuwenswarm) | 适用于 Windows 10 / 11 |
| macOS | [下载 macOS 版本](https://openjiuwen.com/jiuwenswarm) | 仅支持 Apple Silicon（ARM64），不支持 Intel |

下载后按照提示安装使用。

### 命令行版

环境要求：Python `>=3.11,<3.15`。

```bash
# 安装 JiuwenSwarm
## 方式一：默认安装
pip install workswarm

## 方式二：使用国内镜像源（推荐）
# 清华源
pip install workswarm -i https://pypi.tuna.tsinghua.edu.cn/simple

# 初始化 JiuwenSwarm（首次启动）
jiuwenswarm-init

# 启动 JiuwenSwarm
jiuwenswarm-start
```

启动后访问 http://localhost:5173 打开前端页面即可使用。


> 详细安装指导请见：[安装指南](docs/zh/安装指南.md)

## 快速上手

### 配置模型

JiuwenSwarm 支持多种模型平台：华为云 MaaS、OpenAI、DeepSeek、DashScope、SiliconFlow、OpenRouter 等 OpenAI 兼容接口，也支持本地模型部署。

![JiuwenSwarm 模型配置](docs/assets/images/jiuwenswarm配置模型.png)

### 执行对话

JiuwenSwarm 支持三种执行模式，按需切换：

| 模式 | 说明 | 适用场景 |
| --- | --- | --- |
| 规划模式 | 将需求分解为具体步骤，按计划逐步执行 | 复杂任务、需确认每步结果 |
| 性能模式 | 灵活处理，支持并行任务 | 简单任务、快速响应 |
| 集群模式 | Leader 编排多个专业 Agent 分工协同 | 大型复杂任务、需多角色协作 |

**集群模式**（默认）

示例输入：

```text
帮我深度调研新能源汽车行业，并生成一份分析报告。
```

![JiuwenSwarm 集群模式](docs/assets/images/jiuwenswarm集群模式.png)

**规划模式**

示例输入：

```text
帮我开发一个个人博客网站，从技术选型、页面设计、前后端开发到部署上线，制定完整的开发计划并逐步执行。
```

![JiuwenSwarm 规划模式](docs/assets/images/jiuwenswarm规划模式.png)

**性能模式**

示例输入：

```text
帮我查看下北京今天的天气。
```

![JiuwenSwarm 性能模式](docs/assets/images/jiuwenswarm性能模式.png)

### TUI 界面

在终端中体验 JiuwenSwarm，适合无 GUI 环境或偏好命令行的用户。

示例输入：

```text
帮我写一个冒泡排序算法代码。
```

![JiuwenSwarm TUI 界面](docs/assets/images/jiuwenswarm_tui.png)

> 详细操作指南请见：[Quick Start](docs/zh/Quickstart.md)

## 文档导航

如需了解查看JiuwenSwarm 的常用使用说明与功能文档，请见：[文档导航](docs/README.md)

## 常见问题

如需查询使用 JiuwenSwarm 中常见问题的解决方案，请见：[FAQ](docs/zh/FAQ.md)。

## 参与贡献

欢迎开发者参与 JiuwenSwarm 的建设。你可以通过以下方式贡献：

- 提交 Bug、功能建议或使用问题：[Issues](https://gitcode.com/openJiuwen/jiuwenswarm/issues)
- 提交代码、文档或示例：[Pull Requests](https://gitcode.com/openJiuwen/jiuwenswarm/pulls)
- 分享 Skill：[Swarm Skills Hub](https://swarmskills.openjiuwen.com/)

贡献前请阅读 [贡献指南](docs/zh/贡献指南.md)，了解调试流程、代码风格和提交规范。贡献路径地图见 [openJiuwen 贡献页面](https://openjiuwen.com/contribute)。

### 贡献者

感谢所有为 JiuwenSwarm 做出贡献的开发者：[查看贡献者列表](https://openjiuwen.com/community/contributors)

## 加入社区

| 入口 | 用途 | 链接 |
| --- | --- | --- |
| 官网 | 产品介绍、动态与生态建设 | [访问官网](https://openjiuwen.com) |
| SIG | 技术路线、工程实践、生态共建 | [加入 SIG](https://openjiuwen.com/community/sig-center) |
| Swarm Skills Hub | 浏览、发布和复用 JiuwenSwarm Skill | [访问 Swarm Skills Hub](https://swarmskills.openjiuwen.com/) |
    
## License  

本项目基于 [Apache License 2.0](LICENSE) 开源。

本产品仅作为流程编排工具，不包含 AI 模型能力；用户在连接 AI 模型用于特定业务场景时，需自行承担欧盟 AI 法案等相关合规义务。
