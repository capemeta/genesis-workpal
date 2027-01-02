---
id: F_20270101_0927_workbench-observation-acceptance
type: F
title: 应用助理目标页观测与执行来源联合验收（A3d）
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/channels/desktop/electron, scripts, packaging/linux/common, tests/unit_tests/genesis_workbench, tests/electron]
files:
  - jiuwenswarm/channels/desktop/electron/workbench_observation.cjs
  - jiuwenswarm/genesis_workbench/page_observation.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/automation_flow.py
  - jiuwenswarm/genesis_workbench/reconciliation.py
  - scripts/build-electron-exe.ps1
  - scripts/build-electron-exe.sh
  - packaging/linux/common/build-payload.sh
  - tests/unit_tests/genesis_workbench/test_observation_acceptance.py
  - tests/unit_tests/genesis_workbench/test_browser_observation_matrix.py
  - tests/electron/workbench_observation.test.cjs
  - tests/unit_tests/genesis_workbench/test_workbench_execution_acceptance.py
  - tests/unit_tests/genesis_workbench/test_workbench_reconciliation.py
designs: [D-20261231-1327-workbench-browser-reliability]
---

# A3d 联合验收

延续 [A3c](F_20270101_0718_workbench-source-binding.md)，按[设计 §5.3.7 与 V05–V06](../designs/active/D-20261231-1327-workbench-browser-reliability/design.md) 核对现有入口。现行契约见 [S_01](../specs/jiuwenswarm/genesis_workbench/S_01_read_only_execution.md) 和 [S_05](../specs/jiuwenswarm/genesis_workbench/S_05_write_effect_recovery.md)。

## 复现和修正

- 对端能返回画像但缺少采集参数时，原实现可能先派发第一页。现在对实际槽的工具卡核对本次实参和所需控制字段，流式读取预检续读、复验和释放。缺请求号、筛选、分页或续读声明时，测试只观察到能力发现、画像、列表，站点采集未发起。
- 列表失败会清除可执行索引，原先这个动作也会清掉等待依据。现在就绪画像通过校验即固定本窗口的路由、文档与查询。首次列表失败和已有成功后再失败均覆盖。连接换成旧包装器后拒绝借用旧槽能力。
- 已知全量 GET 配方的目标可能排在展示目录之外。画像和列表都声明支持时才传同一精确路径。索引完整、无在途且路径唯一时前移展示，原始候选顺序不变。仍按标签、页面、筛选和字段校验。第 31 条淘汰、读取超限或正文截断不能据此证明唯一。普通调用不带提示。
- 录制的严格模型本已拒绝额外参数。补上普通工具入口和人工流程结构校验，重算摘要后仍拒绝临时绑定、观测头和候选。保留输入名、列名及业务字面值的命名空间。没有引入新的录制步骤或回放授权。
- 三端发布脚本漏复制宿主依赖。补齐 `workbench_observation.cjs`、`workbench_source.cjs`、`workbench_observed_post.cjs` 和必需文件校验。Linux 同步校验包装器入口。按脚本清单把根模块与现有导航目录复制到隔离目录，用 Node 加载包装器并对照实际加载的根模块。

## 本地新旧对照

Windows 上使用本地 HTTP 站点、同一 Chromium 目标、两条独立的真实 BrowserMoveStdioClient 连接。旧包装器及其依赖从 `006b88e8958a5f1a4a1793a3cbde9d22a065f447` 读取到临时目录。新客户端连旧端时保留展示，无法证明的全量读取被拒绝。旧调用形状直连新端时未返回私有头和索引。未修改 openJiuwen。

向 30 个路径分批发起请求，每 5 次等到宿主计入响应。浏览器完成 fetch 时正文读取可能尚未结算，暖页比较排除此阶段。并发上限另用挂起 8 个读取再发起第 9 个的确定性用例验证，旧窗口保持缺口，新窗口不继承。交替执行新旧读取，各预热 1 次后取 20 次样本。下表是一次本地运行，锁无竞争，字节按池返回的两段 UTF-8 文本合计，不包括协议封装。

| 包装器 | 获取锁 p50 / p95（ms） | 持锁 p50 / p95（ms） | 回执字节 p50 / p95 | 每对 MCP / 新增站点 GET |
|---|---|---|---|---|
| 旧 | 0.002 / 0.002 | 11.613 / 14.575 | 17187 / 17187 | 2 / 0 |
| 当前 | 0.002 / 0.003 | 10.628 / 12.299 | 32614 / 32614 | 2 / 0 |

每对多 15427 字节，约增 90%。该样本仅反映满环小行夹具，不能据此承诺吞吐改善。8 次在画像和列表之间插入无关 GET 均使本次配对失效，已选独立端点仍可复验。同路径重复发起使人工流程精确响应不再唯一，旧来源失效。重新发现后换用新请求号，同址重载后旧凭据再次失效。

## 回归范围

- V05a–d 覆盖主次标签、试跑、宽表、导航窗口、能力不齐、身份和权限漂移、历史配方及旧版调用。协议故障采用可控客户端，实际传输另由 Chromium 和 stdio 覆盖。
- V06a–f 覆盖请求发起顺序、容量及字节淘汰、GET 续读与发布、POST 已观察序列、恢复和重复挂载。保留真实客户端对 GET 请求数和 POST 零补发的断言。100 次重新挂载与关闭后核对监听器。V03、V04 复跑隔离重载、预算与未决恢复。同步复验 S_02 数据集及 S_05 录制和执行保护。
- 复现入口为 `tests/unit_tests/genesis_workbench/test_browser_observation_matrix.py`、`test_observation_acceptance.py`、`test_page_observation.py` 和 `tests/electron/workbench_observation.test.cjs`。比较用例设置 `WORKPAL_TEST_A3_BASE=1`，提供 `SWARM_TEST_BROWSER`、`SWARM_TEST_MODULES`、Node、Playwright 和上述 Git 对象，pytest 使用 `--asyncio-mode=auto -s`。

## 稳定性观察

多组浏览器回归同时运行时，100 页 JSP 本地用例有一次只访问了前 42 页，工具返回 `WORKBENCH_IDENTITY_CHANGED`。当次没有返回区分身份变更和 CDP 取证失败的细分原因。测试原先在回合流里直接索引成功字段，异常被业务层处理，掩盖了原始错误。现将页号序列和计数结果断言移出回合，同时在夹具里保留可解析的错误码和原因。没有修改身份守卫、扩大权限或补发分页。

后续独立进程复跑 4 次均通过。此用例逐页核对 1 至 100 的请求顺序、计数 100、留存 0 行，仍拒绝把未证实的范围当作完整覆盖。触发身份保护的具体原因未复现，继续保留为稳定性观察项。

## 核对报告的本地发布

另一次回归在跨系统核对阶段成功生成 Excel，Word 文件仍留在 `.pending-` 暂存目录。原回执没有记录系统错误号，无法确认当次占用者或精确原因。使用 Windows 真实只读句柄稳定复现了原子替换失败（WinError 32）。按 [S_03](../specs/jiuwenswarm/genesis_workbench/S_03_cross_system_reconciliation.md) 限定处理本地文件替换的 32、33 两类错误。两次等待合计最多 200 毫秒，重新检查文件、容量和发布授权，禁止重取业务数据。权限拒绝不重试，持续占用到限后保留原有分格式失败语义。

## 最终复查

各批存在重叠，按执行批次报告。

| 批次 | 结果 |
|---|---|
| Node/Electron 28 个测试文件，串行执行 | 265 通过，无跳过 |
| Python 主回归，含隔离重载、主次标签、恢复、人工流程、权限和发布 | 595 通过 |
| Python 补充回归，含三端清单与新旧协议对照 | 两次各 335 通过，均有 1 个失败，分别为同一端到端用例的 JSP 身份保护和 Word 发布。另一次诊断运行出现 MCP 初始化超时，pytest 因内存不足中断，未计为通过 |
| 修正后单独串行复验 | 109 通过，包含上述完整 HTTP → Chromium → MCP 用例、观测及配对、报告重读、真实文件占用、永久拒绝、持续占用和等待中撤权 |

串行复验使用 `-p no:html` 关闭测试报告插件，运行 `test_workbench_reconciliation.py`、`test_workbench_execution_acceptance.py::test_runtime_http_with_real_chromium_and_mcp`、`test_api_publication.py`、`test_po_reconciliation_e1.py`、`test_workbench_analytics_and_report.py`、`test_workbench_followup_reuse_and_reports.py`、`test_observation_acceptance.py` 和 `test_page_observation.py`。保留原有业务超时和身份守卫。最终未在内存压力下再次重跑整组。

## 发布边界

测试覆盖本地受控站点、隔离 Electron 宿主、真实 Chromium 和脚本清单隔离加载。未访问第三方生产账户，未在三种系统分别构建、签名或安装整包，未实施生产热切换。上线前仍需授权站点的行为验证及各平台安装包冒烟。生产自动刷新保持关闭。后续 A4 先细化失败归属、替代关系和结果依赖，沿用本轮来源校验。
