---
id: F_20261218_0747_workbench-release-gates
type: F
title: WorkPal P4 核心链路故障验收与修复
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/genesis_automation, jiuwenswarm/channels/desktop/electron, jiuwenswarm/channels/web/frontend/src/genesis/workbench]
files:
  - jiuwenswarm/genesis_workbench/task_planning.py
  - jiuwenswarm/genesis_workbench/task_execution.py
  - jiuwenswarm/genesis_workbench/session_storage.py
  - jiuwenswarm/genesis_workbench/router.py
  - jiuwenswarm/genesis_workbench/agents.py
  - jiuwenswarm/genesis_workbench/vision_ocr.py
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchStorage.tsx
  - tests/unit_tests/genesis_workbench/test_session_storage.py
  - tests/unit_tests/genesis_workbench/test_workbench_universal_automation.py
  - tests/electron/target_mcp_wrapper_policy.test.cjs
  - tests/electron/workbench_views.test.cjs
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchScopeCard.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbench.css
  - jiuwenswarm/channels/web/frontend/tests/workbenchVerificationBrowser.test.mjs
  - tests/unit_tests/genesis_workbench/test_workbench_raw_values.py
  - tests/unit_tests/genesis_workbench/test_workbench_field_integrity.py
  - jiuwenswarm/genesis_workbench/batch_store.py
  - jiuwenswarm/genesis_workbench/page_stream.py
  - jiuwenswarm/genesis_workbench/table_ingest.py
  - jiuwenswarm/genesis_workbench/sql_query.py
  - tests/unit_tests/genesis_workbench/test_workbench_scale.py
  - jiuwenswarm/genesis_workbench/file_parser.py
  - jiuwenswarm/channels/desktop/electron/workbench_views.cjs
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchCollectionCard.tsx
  - tests/electron/workbench_ordinary_integration.cjs
  - tests/unit_tests/genesis_workbench/test_workbench_observation.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/genesis_workbench/history_store.py
  - jiuwenswarm/genesis_workbench/datasets.py
  - jiuwenswarm/genesis_automation/excel_exporter.py
  - jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/useWorkbenchStore.ts
  - tests/electron/workbench_runtime_browser_fixture.cjs
  - tests/electron/workbench_collection_integration.cjs
  - tests/unit_tests/genesis_workbench/test_workbench_execution_acceptance.py
  - tests/unit_tests/genesis_automation/test_genesis_automation.py
  - jiuwenswarm/genesis_workbench/verification.py
  - jiuwenswarm/genesis_workbench/analysis.py
  - jiuwenswarm/genesis_workbench/reconciliation.py
  - jiuwenswarm/genesis_workbench/word_report.py
  - jiuwenswarm/genesis_workbench/workbench_context_rail.py
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/verification.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/types.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchApi.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchUxHelpers.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchAiDrawer.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchSpanTimeline.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchSkillRunnerView.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchPageTrendCard.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/pageTrend.ts
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/src/i18n/overrides/genesis.zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/overrides/genesis.en.json
  - jiuwenswarm/channels/web/frontend/tests/workbenchBudgetResume.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/workbenchChartAndChannel.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/workbenchOpenFeedback.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/workbenchUxHelpers.test.mjs
  - tests/unit_tests/genesis_workbench/test_workbench_calculation_evidence.py
  - tests/unit_tests/genesis_workbench/test_workbench_datasets.py
designs: []
design_note: 根据用户确认的 WorkPal 应用助理实施计划 P4 完成本地技术验收与修复。
---

# WorkPal P4 核心链路故障验收与修复

[实施计划 P4](../../../docs/workpal/应用助理/应用助理开发实施与验收计划_2026-12-17.md#p4) · [本机统一执行](../specs/jiuwenswarm/genesis_workbench/S_01_read_only_execution.md) · [交付与取件](../specs/jiuwenswarm/genesis_workbench/S_04_report_handoff_and_skills.md)

## 修复与契约

- 成功正文等终态日志写入后再发出。浏览器遇到没有终态的断连或执行错误时清除未确认正文。原请求已接收后重新提交只返回原回执。新版回执校验打开标签上下文，旧回执继续按旧字段校验和恢复。
- 浏览器来源权限随保存数据的输入关系追溯。已撤权的明细无法通过省略标签重新读、算或生成报表。报表卡和移交查验实际来源，便于长期保留同一工作台会话中已获授权的数据。旧核验报表缺少来源权限版本时，需用仍有权限的数据集重新生成。
- 错误标签和已关闭页面的采集不能通过完整性校验。只读流程的 OS 进程退出后可恢复到已持久化的检查点，已完成的步骤不再派发。中断的只读批次重新从头读取，未确认外部动作的状态仍由既有检查点保护。

## 验收范围

- 独立订单、账本和仓储测试系统分别使用页码 API、游标 API、HTML 表格与 CSV 导出。通过真实 Chromium、MCP 和 WorkPal HTTP 路由核对取数、金额、比率、逐键差异和 Word/Excel 数字。三源具有独立测试答案。
- 页码、游标、HTML 分页和虚拟列表分别独立开上下文回放 30 次，数据和范围状态符合各自观察证据。对两类 API 分别注入第二批断网和 HTTP 403，各故障三次。恢复结果重新对照业务键。
- HTTP 响应断开、终态 ENOSPC、独立执行进程退出各重复三次。验证终态、原请求回执、已完成步骤次数和恢复位置。另查错标签、撤权后的二次生成与移交，以及原文件被改写后的下载。失败样本没有正式成功标记。
- 复审另测文件已独立提交后，回合流中断。重新加载历史时文件仍可通过原回执校验取回，回合显示未完成。旧请求回执仍可恢复，旧报表缺少来源权限版本时提示用原数据重新生成。
- 旧版按绝对路径取件也验证了拒绝运行时受管的 Excel、原始记录及数据集。通用非报告产物仍按原有会话归属规则取件。

前一批候选通过 160 项 Python、41 项桌面与浏览器、24 项前端测试，前端生产构建通过。验收后执行三轮 `review-fix-rereview`，依次核查回执升级及来源授权、断开后的历史文件证据、旧按路径取件入口。修复后重新验证受影响用例，复查受理、真实来源、数据集、计算与文件、终态及取件。

本次验收限 Windows 本地候选、合成业务数据和固定模型工具序列。已测目录、回合及产物执行契约。客户环境、独立业务签字、实装版本切换和代表用户实测仍是正式发布前的验证项。

## P4-A 至 P4-H 追加实施与复审

本批在工作区既有 P0–P4 上继续，Git 参考点为 `d118bcef3`。字母分项记录本次本地加固，不替代实施计划 P4.1–P4.4 的发布条件。

| 阶段 | 实施与验收依据 |
| --- | --- |
| A　先复现 | 在修复前确认后端 12 项、前端 1 组反例失败，包括空回合、无文件、错标签、丢弃摘要残留、旧凭据、嵌套计算和自比。后续复审另行追加反例。 |
| B　终态 | 统一 TaskContract 与 TurnEvidence。成功需要用户独立确认清单、本轮重新采集以及逐项证据。普通回答、已观察、缺证分开显示。定向回放 11 项。 |
| C　身份和恢复 | 原请求指纹包含清单及打开标签，操作待核实状态不被无关读取冲销。受管文件依赖发布凭据和可重验权限。断流、进程退出、历史等定向 11 项。 |
| D　数据和复算 | 从原始记录独立扫描，核对输入、范围、单位、分组和分母，阻断派生结果自证。定向 18 项。双源按键、字段对、类型、单位和新批次身份核验。 |
| E　图表和文件 | 汇总只走聚合。Word 概览要求所有章节引用该来源，允许章节额外关联字典。文件卡显示宿主计数，嵌图逐结果确认。回读与摘要核验覆盖文件被替换。 |
| F　体验 | 独立的「确认清单并重新取数」入口，不把上轮口径带入新问题。普通回答明示未经核验，历史只读。丢失回执可刷新，解除本机跟踪需要确认。实测前端状态、请求体及图表渲染。 |
| G　跨系统 | 通过本机 HTTP、真实 Chromium 与 MCP 读取页码、游标、HTML 和文件样本。结构化清单在一轮内完成取数、计数、图表、Word 与 Excel，核对宿主事实和文件数。独立测试字段映射互换、旧批次替换和多语言。 |
| H　复审 | 完成三轮审查、修复、复测及全链路复查。现有技术验收没有发现未处理的样本误报。未进入 P5。 |

### 核验规则与取舍

- 来源提供的快照证明只覆盖该查询。范围摘要含接口记录数组路径，旧摘要不能与新采集混用。展示筛选字段和摘要以减少敏感信息暴露，用户需回到来源核对实际筛选值。没有可信协议的站点保留可见结果，不以页数、行数或出现“最后一页”为全量凭据。
- 过滤词只提供否决提示，可能漏掉语言变体或误拦语义不同的提问。即使命中任何词也不能生成已核验状态。没有清单的问答不具有正式业务结论。优先扩展具备正反样本的来源适配与任务契约，避免以关键词清单表示授权、单位、日期或业务含义。
- v1 仅支持单源采集或指标、双源一对一逐值核对。混合计算和对账可以执行，但须拆成单独确认的清单才可核发各自结论。不同查询时点需要可比时点证据。未证明后置状态的点击与填写按待核实处理，即使页面随后发生变化也不推断动作成功。
- 旧派生证据如无法与当前算法逐项复算一致，需要重算。已发布文件在取件时单独校验，不能据此还原整轮核验。签名台账、实际客户数据准确率及模型工具选择质量未由本批证明。

### review-fix-rereview

1. 回放未提供分组字段、分母引用自身、文件在终态落盘前变化等失败。修复计算资格、最终摘要检查和清单专用工具集，独立复核不与任意新问题混用。
2. Chromium 正向验收把错误标题传入 Word。文件已正确但卡片仍显示伪造的 399。修复卡片和清单生成的文件名，追加两来源错配和新旧批次测试。
3. 通过实际 React 渲染复现小数显示为零、负柱方向错误，通过文本测试复现 password 触发 Word。修复后复核受理、授权、采集、计算、对账、交付、终态、历史、下载和恢复。核对清单不自动继承及旧证据降级行为。

最终本机结果为 176 项 Python、41 项桌面与浏览器、80 项前端及双语资源测试全部通过。Vite 生产打包通过，仍有大分块提示。未执行格式化或静态检查。验证命令如下，浏览器测试需要 WORKPAL_TEST_CHROMIUM 和 SWARM_TEST_MODULES 指向本机 Chromium 与 MCP 依赖。

```powershell
uv run --no-sync python -B -m pytest --no-cov -p no:cacheprovider -q tests/unit_tests/genesis_workbench tests/unit_tests/genesis_automation
node --test tests/electron/workbench_views.test.cjs tests/electron/target_mcp_wrapper_policy.test.cjs tests/electron/workbench_collection_integration.cjs tests/electron/workbench_observation_integration.cjs tests/electron/workbench_run_view_integration.cjs
Set-Location jiuwenswarm/channels/web/frontend
npm run test:workbench-history-mentions
npm run test:workbench-sso-badge
npm run test:workbench-ux-helpers
npm run test:i18n-locales
node --test --test-timeout=7000 --test-force-exit tests/workbenchBudgetResume.test.mjs tests/workbenchStepChannel.test.mjs tests/workbenchChartAndChannel.test.mjs tests/workbenchOpenFeedback.test.mjs tests/workbenchSkillSaveModal.test.mjs
./node_modules/.bin/vite.cmd build --outDir node_modules/.cache/p4-workbench-build
```

本次验收不涉及真实业务环境。模型按固定工具序列驱动，未进行安装包升级回滚、代表用户试用或现场性能签字，正式放行保持关闭。

## P4-I 至 P4-P 普通业务系统

范围为 WorkPal 桌面端、宿主工具和会话数据集。仅使用本地模拟系统。没有改变 Studio 或 P5。先运行失败用例，再实现相应路径。普通系统新增浏览器场景首轮 15 例失败，POST 拒绝重发的对照通过。另复现旧脱敏标记导致错误分组、宽表丢列、跨窗口漏读、证据丢失、读权限越界翻页、对账缺少可解释结果和恢复范围不明确。

| 阶段 | 实现与验收依据 |
| --- | --- |
| P4-I 字段保真 | 修复 shippingRegion 被 pin 误伤。旧占位符影响的分组和文档降为未核验，独立行数仍可核验。检查长 ID、精确小数、41 列文件及累计 3000 行。 |
| P4-J 证据模型 | 在 coverage 内单列终止、复读、范围、键数量和多项异常。矛盾字段不能显示复读相符。普通观察不生成快照凭据。 |
| P4-K 接口遍历 | 页号、偏移、游标、嵌套 GraphQL 响应使用同一校验过程。只读缓存与协同翻页分权，POST 只使用真实已观察的连续请求。验证 403、HTTP 200 业务错误、重复与撤权同时发生、总数变化、每页 count 及错筛选。 |
| P4-L 表格和导出 | 同源 iframe 的可定位 ARIA 网格从头滚动，两遍检查重叠行、行号和内容，结束恢复原位置。无可靠索引保留可见范围。导入绑定实际文件字节和选定工作表。 |
| P4-M 复读和对账 | 测试同总量换键和同键换值。已采明细与文件同键逐值对比单独提示观察相符或差异。两个独立模拟系统经 Chromium、MCP、宿主及 HTTP 回合算得 25.25，逐值相符仍保持 incomplete，拦截虚假成功文案和正式 Word、Excel。 |
| P4-N 存储和恢复 | 3001 行分批落盘后篡改一批，加载失败。中断后同应用、同标签、同查询重新读取并校验旧行，新旧 ID 隔离，错标签不发起采集。无快照不从任意断点拼接。 |
| P4-O 恢复界面 | 应用助理卡片展示风险、批次数、不同键、重复和缺键。用户可以起草重采或导出核对请求，保留发送前确认。历史和权限失效时不出现执行按钮。中英文及静态渲染验收。 |
| P4-P 综合验收 | 复用 P4-A 至 H 的验证命令，另运行下列普通系统用例。页号、偏移量、游标和 GraphQL 各 30 次全新浏览器上下文。其余表驱动场景各 3 次。虚拟网格和被动 POST 另有专项用例，不计入上述轮数。 |

```powershell
$env:WORKPAL_REPEAT_COLLECTION='1'
node --test tests/electron/workbench_ordinary_integration.cjs
```

边界包括受限容量、授权来源、可识别的列表结构和稳定业务键。没有可信快照时，两遍都看不到的行、缓存副本和读取间短暂变化均不能排除。未发布批次在进程被终止时无法找回，恢复需重新读取。正式放行仍需真实业务对照、真实模型和安装包验收。

### review-fix-rereview 工作区复审

比较基线为 d118bcef3 上的既有工作区及本轮新增文件。判断依据为实施计划、会话数据集契约及“缺证不放行”的产品要求。执行审查与修复两轮，无提交。未把其它工作区修改计入本轮成果。

| 轮次与程度 | 位置和触发条件 | 复现结果与修复 |
| --- | --- | --- |
| 1 阻塞，相关既有 | target_mcp_wrapper.cjs 的 captureSnapshotPages 收到业务错误和完整快照清单 | 第二页 errors 仍能得到 complete。现统一检查响应、嵌套容器和总数，拒绝矛盾页，只保留前一页。 |
| 1 重要，本轮引入 | datasets.py 的 save_dataset 与 workbench_register_records 在 2001 行时返回 raw_json_path | 读回得到元数据对象。保留手工登记的原始 JSON 数组契约，采集数据继续分批。 |
| 1 重要，本轮引入 | WorkbenchCollectionCard 收到孤立 complete 或与预期行数矛盾的 matched | 旧渲染未要求独立证据。宿主只在核实来源后发 snapshot_verified，界面交叉检查行数、键数、异常和历史状态。用静态渲染和实际 Chromium 点击验证。 |
| 2 重要，本轮引入 | captureOrdinaryPages 恢复时切换业务键 | 旧摘要未绑定键定义，切换后仍会发起读取。现绑定键路径和分页参数，在请求前拒绝不匹配的摘要。 |
| 2 重要，相关既有 | parseSnapshotJson 解析重复字段，主动读取每页 2200 条 | 重复字段被后值覆盖且可能两遍相符，缓存的 2000 行限制也会阻止主动读取。现对新鲜响应拒绝重复字段，主动读取受 10000 行和字节预算限制，缓存的截断必须明示。 |

最终复审从输入和授权追踪到来源选择、响应解析、采集终止、重新授权、批次加载、复算、逐值核对、回合终态、历史与重采交互。双遍仅检查可观察到的记录。测试中的用户助手由固定序列驱动，原生 POST 通过受控响应环夹具验证，恢复按钮在独立 React 组件浏览器环境验证。没有在真实站点重放或提交请求。

最终版本验证沿用上一节的后端、前端和 Vite 命令。后端应用助理与自动化共 194 项通过。桌面端在原命令追加 workbench_ordinary_integration.cjs，并启用 WORKPAL_REPEAT_COLLECTION=1，共 64 项通过。前端 81 项通过，Vite 构建通过并提示部分包超过 500 kB。曾有一次与桌面套件并行的后端执行异常退出，保留输出不足以定因，随后独立全量及最终版本全量均通过。四份受管文档定向同步通过。全仓 --check 在未修改的 F_20261209_1122_mcp-api-v2.md 因空 designs 缺少 design_note 阻断。

## P4-Q 至 P4-X 桌面批处理

范围为 WorkPal 进程内的采集、存储、复算、对账、结果回读和限制提示。保留 P4-I 至 P4-P 的覆盖判定与手工登记接口。详见[存储预算](../specs/jiuwenswarm/genesis_workbench/S_02_session_datasets.md#桌面批处理与恢复)和[跨系统核对](../specs/jiuwenswarm/genesis_workbench/S_03_cross_system_reconciliation.md#大数据对账及页面读取)。

- Q 初始五个失败用例确认 2,200 行快照证据丢失、5,001 对 5,001 个不相交键无法落盘、Excel 明细遗漏 shippingRegion、第 41 列及第 201 行才出现的字段。Excel 先取全表列并集，再与输入逐行核对。显式超过预算时不给出截断报表。
- R/S 存储改为版本化清单、有限大小的块和一次目录发布。已授权文件、合并、对账及大批量 GET 使用同一写入器。模型只得到摘要和受限样例。原手工登记和小批量调用不要求迁移。
- T/U 不变 CSV/TSV 按已提交的逻辑行边界恢复。浏览器续读绑定当前页面和参数，连接丢失后重采。普通接口重复读时用本机 SQLite 按业务键核对全部可观察字段，不用行数相等替代内容相符。所有普通来源仍缺少时点证明。
- V/W 分组状态按键累计，使用精确分数和第二次扫描校验纳入集合与指标。跨表按键计数和比较，报告复算时比对完整结果摘要。大表 Excel 采用只写和只读工作簿。临时行数仅用于进度，超限卡片只生成可编辑草稿。
- X 采用宿主三档配置及独立输出上限，模型不能调高预算。默认 20 万行、128 MiB，达到任一限制停止。保守档 5 万行、32 MiB，大表档 100 万行、512 MiB。档位不自动跟随可用内存变化，避免相同任务在不同时间得到不可预测的范围。人工降低预算后旧大表可能需要恢复原档位再访问。没有配置 Studio 或用户设置页面。

### 实测范围与复跑

Windows 隔离 Python 进程，临时生成 id、group、amount、unit 四列 CSV，十个分组，金额 0.01 CNY。首轮导入及求和含对照扫描，未计入报告另行重放开销。进程基线 68 MiB，表中为同一进程累计峰值工作集，包含上一步的分配，不含 Chromium、桌面壳和模型。该数据只用于说明容量边界，不能用来保证其他设备、宽表和真实接口的吞吐或内存。

| 行数 | 规范化字节 | 导入秒 | 分组求和及对照秒 | Python 峰值 MiB |
|---:|---:|---:|---:|---:|
| 10,000 | 548,891 | 1.38 | 0.11 | 74 |
| 100,000 | 5,588,891 | 9.80 | 1.42 | 76 |
| 1,000,000 | 56,888,891 | 48.47 | 15.14 | 83 |

10 万行双表按 id 逐值核对及报告数据复算合计 8.69 秒，预期匹配 10 万，仍标为未核验来源。普通同源 GET 的 Chromium 夹具每遍 10,001 行、7 页，按两遍验证拉取序号与重放拒绝。大表 API 不支持浏览器进程重启后跳过前缀，XLSX 不支持跨进程续读。单次响应仍受浏览器请求实现的缓冲行为影响。部署前仍需在目标机器上测最大响应、并发进程、系统临时空间和实际业务宽度。没有真实站点、安装包和升级回滚的放行证据。

```powershell
$env:WORKPAL_SCALE_TEST_ROWS='1000000'
uv run --no-sync python -B -m pytest --no-cov -p no:cacheprovider -o log_cli=false --durations=4 -q tests/unit_tests/genesis_workbench tests/unit_tests/genesis_automation
```

### review-fix-rereview 大数据复审

以 d118bcef3 上已有 P4 工作区及本轮新增文件为入口，对照 P4 核验约束执行审查和修复。首轮开发验收后端 210 项、桌面 65 项、前端 81 项通过。

| 轮次及影响 | 触发、证据与处理 |
|---|---|
| 1 重要 | 工作线程在文件导入后才复核权限，撤权测试报失败后仍能找到数据集。增加发布前取消和权限检查。底层直接保存重复快照键未被拒绝，现对持久块独立校验键唯一性和有序摘要。宽表 100 行约 9 MB 的目录预览读满整表，改按字节与行数双限。SQL 逐步读取结果并提前拒绝过量字节。三例先失败后通过。 |
| 2 重要 | 将完整进度目录移到另一来源后，原进度摘要不能发现来源错配。断点内部增加会话、应用、文件及格式的绑定摘要和记录数。百万行首次求和正确，重新打开结果时仍用内联上限验证来源行数，导致不可复用。分开校验来源行数和聚合结果大小，新增关闭后复算与生成 Word 检查。 |
| 3 重要 | Word 在工作线程生成文件之后才复核权限。模拟撤权看到错误回执但仍发现结果目录中的 docx。现将 Word 与 Excel、核对报告和受控数据集接入同一发布前检查，拒绝已取消或权限复核失败的操作。补充来源业务键计数矛盾与缺字段检查。 |

本地大表测试通过后再次检查宿主授权、工具参数、GET 页面与续读、暂存断点、脱敏、预算、清单读取、双遍计算及对账、报告回读、回合证据与历史授权。桌面端按原测试入口追加普通系统场景，覆盖逐页 10,001 条、旧续读标识重用和 Chromium 中的超限草稿操作。前端通过 81 项，覆盖进度消息不构成完成凭据、未核验与历史提示。Vite 构建通过，仍有较大产物。百万行测试复跑指令使用上述环境变量，未设置时同一用例以 10,001 行进入持续回归。

### 本地验收结论

最后一轮复审按同一入口检查发布路径和测试断言，未发现新的阻断问题。标准数据量的后端定向套件 220 项、桌面 65 项、前端 81 项通过。百万行选项在扩展的后端回归中跑通重新载入、精确复算及 Word 图表回读。文件输入的结果仍为未核验来源。达到上限、断点错配、取消、撤权、缺页和重复键有单独的拒绝路径。文档定向同步通过，全仓索引检查仍由既有 F_20261209_1122_mcp-api-v2.md 缺少 design_note 阻断。

本地技术验收结论仅适用于上述夹具和预算。没有对百万行在线接口、任意宽度工作簿或多进程的合计内存做保证。跨版本恢复时应使用支持 v2 的读取器，旧读取器不能继续 v2 断点。未进入 P5。

## P4-Y 至 P4-AF · 来源、字段与任务终态

本轮在 d118bcef3 已有工作区上继续开发。此前的定向验收不覆盖总数跨页变化和整列丢失，不能据此判断完整业务链路已放行。继续限定 WorkPal 本地执行与本机受控测试环境。

| 阶段 | 失败证据、实现和验收 |
|---|---|
| Y | 清单未给总数时，第一页报 20、终页改报 3 曾被视作完整。普通及流式路径固定已见总数，检查显式后续游标、连续位置和业务键序列。首尾不一致停止。Relay 末页的 endCursor 有单独对照。 |
| Z | secretaryDepartment 会被数据保护规则过滤。按原始路径限量统计，独立封存字段证据。缺字段阻断完整明细，未受影响的金额仍可按清单复算。 |
| AA | CSV 等导入过去去掉原值空格，导致对账漏差异。四种文件格式均验证原文、前导零和错误输入。旧断点不能与新规则拼接。无法证明同一时点的文件保留已观察差异，整体仍未核验。 |
| AB | 候选清单显示本账号查询条件、业务键、指标、单位与文件。受限筛选值无法安全还原时无确认入口。原始明细锁定字段路径摘要。 |
| AC | 受管核验升级为 v2，检查请求、会话、回合、清单及终态摘要，逐项匹配指标、输入、交付与图表。旧回包不恢复成功。 |
| AD | 受管模型增量不进入业务结论或过程备注。无证据的提交、交付及明确成功宣称有负向测试，模型咨询内容单独折叠。自然语言规则只用于追加拦截，不能授予成功。 |
| AE | 结果卡片区分未核验、冲突、失败和已核验。主机给出恢复类型，重读、差异复核及重新导入先填草稿。权限问题返回业务页，连接或业务状态未知不重放写入。 |
| AF | 本地浏览器、MCP、HTTP、分块数据、实际 Word 与 Excel、文件凭证和前端核验函数联合验收。真实系统、真实模型及安装包不在本轮范围。 |

### 复审记录

1. 已复现整列替换但字段数相同仍通过、回包筛选名与查询值不一致仍通过。增加结构摘要及筛选名复核，反例转绿。
2. 已复现单改合计值仍可通过，增加请求标识和完整回包摘要。摘要只能检测不一致，不能替代可信主机、来源授权或独立台账。
3. 复查最终版授权、采集、文件导入、计算、交付、终态与历史消费。将实际 HTTP 测试中两份文件的凭证交给前端，核对主机与前端摘要相同，结果为 2，清空交付凭证后前端拒绝完成。未发现新的已证实阻塞项。

本地验证共 397 项。沿用本文件的 Python 和 Electron 命令，Electron 加入 workbench_ordinary_integration.cjs。后端 248 项，Electron 65 项。前端四组 npm 脚本 32 项，Node 五组工作台测试及 workbenchVerificationBrowser.test.mjs 52 项，配置 SWARM_TEST_MODULES 与 WORKPAL_TEST_CHROMIUM 后实际运行 Chromium，344 像素宽度下中英双语确认和恢复均通过。Vite 构建通过。未运行仓库禁止的静态检查或格式化。

English summary. The local WorkPal evidence chain now pins comparable totals, protects raw field coverage, preserves imported identifiers and decimal values, and binds task receipts to the confirmed scope and delivered files. The client rejects unknown versions, stale requests and changed evidence. A real browser and a scripted agent were used against local fixtures. This does not establish production accuracy or release readiness.

## P4-AG 至 P4-AO · 无快照页面与本地资源

本轮仅调整 WorkPal。复用 [S_02 的留存规则](../specs/jiuwenswarm/genesis_workbench/S_02_session_datasets.md#普通页面采集与留存) 和 [S_03 跨源口径](../specs/jiuwenswarm/genesis_workbench/S_03_cross_system_reconciliation.md)。真实系统、真实模型选型和安装包不作为本轮已验证结论。

| 工作 | 结果与回归依据 |
|---|---|
| AG、AH 字段与核对 | 固定字段解析路径，拒绝点号列与嵌套路径混用、空组展示名冲突。键按类型区分，比较时间独立解析并重建范围，不能仅凭两份相同摘要通过。见 test_workbench_calculation_evidence.py。 |
| AI 终态和交互 | 将咨询、已观察、缺证据、已核验分开。解释类措辞不提供执行证据。未核验试算与正式数字分开，展开可核对每组。卡片展示声明总数、实际读取数和留存范围，恢复先填可编辑草稿。 |
| AJ、AK 页面采集 | 一个工具调用委托本地浏览器循环。普通表格支持传统表头、只读控件、页码链接、同源帧和有界滚动。停止时保留原因。根据任务查总数、只计数、投影字段或保留明细。普通页面不能自动升格为可信快照。 |
| AL 视觉 | 截图校验页面和帧，限制像素、遮蔽敏感控件。仅明确许可的目的地可接收截图，不因视觉模型失败切换供应商。视觉不产生快照证据或坐标点击授权。 |
| AM、AN 性能和清理 | 分块清单不再为列目录扫描全部记录，使用内容时仍复核。统一会话占用，写入超限不交付。历史入口提供当前会话用量与过期暂存清理。接口校验账号、任务占用及目录结构。 |
| AO 回归 | 本地 HTTP、真实 Chromium、桌面 MCP 客户端、脚本化智能体、文件回读及 344 像素双语卡片。对 100 页服务端渲染夹具核对实际请求顺序、一次工具调用、未存明细、拦截虚假成功。另在翻页途中取消，观察服务器不再收到请求。 |

### 修复与复审

1. 多标签环境下，后台页等待动画帧使百页任务超时。普通链接在核对地址、文字、目标和遮挡后激活固定节点，继续校验页序和记录进展。测试页面恢复后续业务所需的可见导航链接。补齐历史归属、双语清理和草稿恢复场景。
2. 两种总数声明不一致时曾选中其中之一。改为停止并保留不可信状态。企业截图模型曾按名称猜选，改为显式匹配企业目录。纯计数卡片不称已保存，也不要求核对不存在的旧明细。
3. 桌面客户端默认等待 60 秒，取消等待可能留下浏览器循环。统一分页超时，取消时关闭对应连接。用真实 BrowserMoveStdioClient 替换百页测试中的简化调用。复查工具入口、读权限、翻页、留存、复算、正式交付、会话历史与清理。

性能样本只作本机观察。相同四列 10 万行 CSV 测试导入从 4.691 秒降至 3.85 秒，列清单从 0.118 秒降至约 0.003 秒。large 档百万行导入样本约 40.5 秒。这些数字不代表百万行网页、报表或生产系统的吞吐能力。

### 验收结果

本轮共 440 项通过。使用测试环境的 SWARM_TEST_MODULES 和 WORKPAL_TEST_CHROMIUM 指向本机 Playwright、MCP 和 Chromium。应用助理使用脚本化模型输出，含故意宣称成功的反例。

| 范围 | 命令或复跑入口 | 结果 |
|---|---|---|
| 后端与 HTTP | `uv run --no-sync python -B -m pytest --no-cov -p no:cacheprovider -o log_cli=false -q --tb=short tests/unit_tests/genesis_workbench tests/unit_tests/genesis_automation` | 289 通过，含真实客户端取消、撤权、数据回读、对账、报告和清理 |
| 桌面 | `node --test --test-concurrency=1` 顺序执行 tests/electron 中 target_mcp_wrapper_policy.test.cjs、workbench_collection_integration.cjs、workbench_observation_integration.cjs、workbench_ordinary_integration.cjs、workbench_run_view_integration.cjs、workbench_views.test.cjs | 67 通过，含错误总数、遮挡、重复、断网及中断 |
| 前端 | 在 Web 前端目录用 npm run 执行 test:workbench-history-mentions、test:workbench-sso-badge、test:workbench-ux-helpers 准备对应测试入口，再执行 `node --test tests/workbench*.test.mjs` 和 `npm run test:i18n-locales` | 76 + 8 通过，重复运行项不再计入。Vite build 使用 write=false 验证打包通过 |

文档定向同步通过。全仓 sync_documents.py --check 报已有 F_20261209_1122_mcp-api-v2.md 缺少 design_note，未修改无关文档。

English summary. WorkPal can traverse 100 server-rendered fixture pages with one host call. The real desktop MCP client stopped navigating on cancellation. A count retains no row dataset, a projection keeps selected columns and keys, and observations remain unverified without source proof. The 440 passing local tests and in-memory Vite build do not establish production readiness.

## P4 追加验收 · 分页上限与语言误判

本轮复现了首页已知超限仍继续翻页、达到精确边界没有专门警告、只计数仍返回工具成功等问题。另有操作咨询、反问、全角文件名、混合任务和否定指令的误判。原先中英文问句开头能屏蔽整段要求。现将分句后的语言提示集中在 verification.request_hints，主机独立校验预算，触顶直接阻断。文本仍可能漏判，不能据此证明成功。详见 [S_02](../specs/jiuwenswarm/genesis_workbench/S_02_session_datasets.md#普通页面采集与留存)。

真实 Chromium 访问本地生成的服务端渲染表格，200 页 × 50 条逐页计数与键查重耗时约 35 秒。测试检查服务端恰好收到 1 到 200 页请求，回执为 partial。对于 201 页、10,001 条、1,000 页且 100 万条三种声明，分别只访问第一页。无总量时另测 75 条的自定义上限。HTTP 测试注入不含范围关键词的指令和伪成功回执，验证无 text.final、无 turn.done，前端以双语高优先级警告展示恢复入口。

维持 200 页和 10,000 行。按上述样本线性外推，1,000 页约 175 秒，慢于每页 270 毫秒就会耗尽普通循环预算。每页 50 行的百万行查询需要 20,000 页，样本速度下约 58 分钟。这些是估算，不是生产环境承诺。增加内存不能保证读取期间业务数据静止。批量任务优先使用有授权的接口或正式导出，并依照桌面容量档位处理。

English summary. The host independently checks DOM budgets and withholds completion even when the reported total equals the limit. The local browser test traversed 200 pages in about 35 seconds. This measurement does not establish real-world throughput or snapshot consistency.

### 规则审查与取舍

| 判断 | 使用的依据 | 风险及处理 |
|---|---|---|
| 预算和终态 | 任务实际预算、采集计数、来源凭证、任务契约 | 不依赖用户说出“所有”。同一轮同一标签停止重复批采，单独查页面声明仍可用。 |
| 接口可否重放 | 网络记录来源、方法和运行权限 | 已删除按路径中的增删改关键词猜测 POST 是否只读的逻辑。名称中有 list 且返回数组也不能说明请求无副作用。 |
| 任务提示 | 规范化后的语句、查询与操作的区分、排除项及指标线索 | 已覆盖全角字符、中英文提问、否定、混合要求、“分别统计”等反例。上下文省略、其他语言、复杂否定及业务别名仍可能误判。不得让这些提示独立决定核验通过。 |
| 页面、控件和敏感字段 | DOM 结构、页面状态及文字风险提示 | 自定义分页、图标按钮、表单和业务缩写仍可能被保守拦截。保留危险动作及敏感字段保护。对误拦场景，应先核对控件身份和实际业务含义，不应按名称全局放宽。 |

如果以后扩大 DOM 规模，优先评估专用的后台长任务、频率限制、可取消的分块处理、基于可信来源的断点与重新核对。未经这些验证不提供随意提高硬上限的界面。

最终按前文后端、桌面和前端测试入口复跑，分别为 pytest 309 项、Electron 68 项、前端 76 项、语言资源 8 项，共 461 项通过。两次 Chromium 的 200 页边界样本分别耗时 35.003 秒和 35.474 秒。覆盖本地夹具与脚本化回答，不含实际业务系统、真实模型或安装包放行。

Final local regression runs passed 461 tests. The browser no longer advertises POST pagination based on URL keywords. Language rules remain advisory and cannot certify execution.

## P4-AP 至 P4-AW · 工作台本地任务理解与核验

本轮以工作区已有 P4 采集、计算、交付和历史核验为基线。保留原有 v2 证据契约，新增 v3 会话计划。详见 [本机执行契约](../specs/jiuwenswarm/genesis_workbench/S_01_read_only_execution.md#p4-ap-至-p4-aw--原始要求与执行计划)。

| 阶段 | 改动与本地验收 |
| --- | --- |
| AP 回归 | 先复现 11 项未满足断言。其中 4 项无凭证答复、2 项咨询被误拦、4 项不合法计算契约，另 1 项约束多目标遗漏，初始缺少新意图结构。 |
| AQ 理解 | 模型以无工具调用返回结构化意图，再用单独调用复核原文。测试覆盖咨询、错读、遗漏、混合任务、排除项、无法证明的回答。 |
| AR 绑定 | 当前标签和关联标签分别提供接口摘要。宿主验证目录、模式、精确标签和权限。测试覆盖错标签、已撤权、同名服务换端点。 |
| AS 契约 | 本机会话保存原始要求、任务清单和摘要，一次性引用在终态落盘后发给当前会话。确认测试覆盖删减指标、修改原话、重复确认和来源变化。 |
| AT 执行 | 程序编排 API、DOM、对账、分析和交付。确认回合不调用模型。跨 100 页计数测试验证只派发一次分页任务，使用合成分页回执；实际 Chromium 分页测试另走已有浏览器验收夹具。 |
| AU 核验 | 逐目标比较字段、分组、计算定义与交付范围。两个不同字段结构的订单和财务系统夹具分别检查值相同、差异、错时间和错标签。多指标交付校验 Word 及两份 Excel 证明。 |
| AV 交互 | 展示原始要求、排除项和目标，支持修改原文。MCP 提示服务、工具、参数和数组路径，明确只有预览。浏览器在 344 像素侧栏验证中文和英文交互。 |
| AW 兼容与复查 | 咨询、只读页面任务、导航、操作、技能和外部工具分流。通过本地 stdio MCP 服务实际传输两条库存记录，复算件数与 11 kg 合计，不授予全量状态。使用脚本模型控制意图和复核响应，覆盖错误分支。 |

复审修复了无数据集 ID 的多张试算卡被互相覆盖、确认未绑定意图摘要、确认时服务地址变化、浏览器只读解释可进入其他工具、确认卡先于终态日志发出以及测试误搜随机 ID 中数字的问题。核验规则仅允许有证据的指标进入成功态。浏览器观察、建议和 MCP 试算均不能取得正式结果。未测试真实业务源、独立生产台账、在线模型理解准确率或安装包，不作为生产放行依据。

English summary. WorkPal now separates tool-free planning and review from host-controlled data execution. The tests exercise original request retention, independent goals, receipt and source binding, report generation, local MCP reads, and bilingual confirmation and recovery. Scripted model outputs test protocol behavior only. The evaluation does not measure production intent accuracy.

本地验证使用 uv run --no-sync python -B -m pytest 对 tests/unit_tests/genesis_workbench 和 tests/unit_tests/genesis_automation 执行回归，354 项通过。补强 100 页计数成功读取与未核实状态的断言后，定向复跑 DOM、工具限制和本地 MCP 共 3 项通过。前端 node --test tests/workbench*.test.mjs 共 78 项通过，npm run test:i18n-locales 共 8 项通过。Vite 在 write=false 下打包通过。
