---
id: F_20261221_0655_workbench-integrated-acceptance
type: F
title: WorkPal P5.11 综合验收与多标签隔离
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-21
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/channels/desktop/electron, jiuwenswarm/channels/web/frontend]
files:
  - jiuwenswarm/genesis_workbench/datasets.py
  - jiuwenswarm/genesis_workbench/batch_store.py
  - jiuwenswarm/genesis_workbench/page_stream.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/genesis_workbench/task_execution.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchSkillRunnerView.tsx
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/tests/workbenchVerificationBrowser.test.mjs
  - tests/electron/workbench_run_view_integration.cjs
  - tests/unit_tests/genesis_workbench/test_workbench_field_integrity.py
  - tests/unit_tests/genesis_workbench/test_workbench_universal_automation.py
  - tests/unit_tests/genesis_workbench/test_workbench_execution_acceptance.py
designs: [D-20261220-0810-workbench-web-workflows]
---

# WorkPal P5.11 综合验收与多标签隔离

## 判定与边界

本机受控回归通过，生产不放行。按[专项设计 §9](../../../docs/workpal/应用助理/轻量级Web工作流设计器与浏览器自动化设计_2026-12-20.md#accept)复核。业务预期来自固定记录清单、预设计数器、独立输入和文件读回。测试中的本地账本不能证明真实系统。无生产账号、安装包升级回滚、正式模型和人员签收。不得据此开放外部写入、Computer Use、跨空间导入或无人值守。

[缺陷记录](../bugfix/workbench/B_20261221_0655_workbench-scope-and-recovery.md)记录了明细错批和恢复回执问题。验收以实际网络、运行状态、数据目录、资格、渲染内容为准，未把 HTTP 200、结束事件或文件存在当成成功。

## 矩阵

下表覆盖本阶段适用部分。多层测试各自给证据，不把模拟上游、分段联测或同一用例重复计为新增真实用户任务。

| 编号 | 实测入口及判断 | 边界 |
|---|---|---|
| W01 | test_p58_business_calendar_frozen_query_and_replay、bound_query 验证换词、跨月、重复确认、旧响应、同键错行。二月只计 ID 1、2 | 固定时钟与受控业务接口 |
| W02 | 字段完整性、编译及任务原文检查。重复字段、口径或来源冲突不得通过 | 同名字段可能非等值，保守拒绝 |
| W03 | Electron picker 对照页面事件与副作用，纯拾取不激活 | 真 Electron 进程，非安装包 |
| W04 | page_control 与 ordinary_integration 检查分页区域、延迟重绘、图片、链接、未知写入 | 定位或副作用不明转人工 |
| W05 | dom_records 检查卡片漏列、错行、布局变化，Chromium 检查虚拟列表 | 无连续性不报全量 |
| W06 | collection_integration 一次调用访问 100 页 JSP，另测 200 页、万行、时间、字节和缺页 | 到限停读，建议拆范围或导入 |
| W07 | HTTP + Chromium + MCP、calculation_evidence、scale 核对异构账本、替换键、改值、图表与 Word/Excel 篡改 | 两次读一致不等于可信快照 |
| W08 | 运行受理、编辑冲突、双标签同请求号、重启恢复、同版本重放、乱序状态 | 检查实际执行调用，不能保证网络只发送一遍 |
| W09 | 被撤权、错标签、断流、磁盘与清理锁竞争；拒绝恢复后不自动重显按钮 | 未模拟物理断电 |
| W10 | 七类断点错证、任务取消、输入变化、步骤前缀断档 | 有副作用且回执不明先人工核对 |
| W11 | 真实浏览器窄侧栏、操作反馈、双语资源和恢复 | 未做用户复述及无障碍人工验收 |
| W12 | 禁用模型、错误建议、工具诱导、局部遮挡、外发字段与屏幕工具隔离 | 模拟或回环模型，未证明真实模型准确率 |
| W13 | 同一定义经试跑、示教、手工、技能入口，身份和资格独立，引用不跟随升级 | 跨空间包另验 |
| W14 | 3 份定义、冻结修订、引用、28 个变异。另用临时 Ajv 8.20.0 复核结构，前端 contractDigest 与固定摘要一致。15 个结构拒绝、余 13 个由 Python 编译或受理拒绝 | Ajv 是验收工具，未加入客户端依赖 |
| W15 | 收藏、启动、独立入口、受限权限及普通问答分流 | 收藏不授予权限 |
| W16 | teaching、verification、p59 编辑器经注册 API 检查暂停、重定位、简明与专业往返、修订冲突 | 按已支持控件集合验收 |
| W17 | 历史、取件、资格和消费检查；错批任务无完成、无合格试跑，确认重放零新增查询 | 未证明任意来源真实完整 |
| W18 | 版本、权限、引用漂移、停用及重试 | 企业真实投放和环境切换另验 |

## 运行证据

- 后端执行 pytest，范围 tests/unit_tests/genesis_workbench、genesis_automation 与 test_desktop_electron_contract.py。异步模式 auto，关闭默认附加参数。首轮 609 通过。补测期间 634 通过、1 失败，旧样例漏发 scope_values。对照 target_mcp_wrapper.cjs 将缺证拒绝和显式空条件成功拆测。最终 638 通过，耗时 193.83 秒。包含两项双标签并发测试。工作区同时有其他模块开发，采用本次实际收集数，不把前后数量差值当作本次新增用例数。
- Node 桌面 132 通过，无跳过或取消。包括 dom_records、page_control、views、target_mcp_wrapper_policy、collection、ordinary、observation 与 run_view。Electron 真进程 W03 另过。恢复测试通过真实 React 入口和本机 HTTP 故障服务，覆盖截断回执和 13 类异常各三遍，另测拒绝后手动刷新。
- 前端工作台 89 项与 i18n-locales 8 项通过。后端聚合套件中包含其他既有工作台模块，不等于对应后续阶段验收。
- 另置 WORKPAL_SCALE_TEST_ROWS=200000 单跑 test_large_profile_recompute_from_file。测试内部使用 large 档，20 万行、10 组、每笔 0.01，复算合计 2000，Word 读回 1 表 1 图，无来源证明保留未核验。用例主体 28.49 秒，包含导入、计算、复核和生成文件，非查询基准或性能达标证据。
- 编号、游标、DOM、虚拟列表在独立浏览器上下文各 30 次，对照键序列及覆盖等级。末轮 p50/p95 分别 115/137、124/160、122/157、94/107 ms，结束时上下文均为零。接口通道断网、撤权各三遍，恢复另起完整读。MCP 受控适配器 30 次正常及 29 类故障各 3 次，117 次通过。重复样本不与套件总数相加。未对所有机型、文件格式和所有故障排列完成统计保证。
- 源码复核基线为 Astron RPA 21737748b、OpenRPA da885a99a、Page Agent d8dd33448、Midscene f15734f80、Stagehand ac32c0fec。见专项设计源码清单。仅比较作用域、候选和执行边界，未引入第三方引擎。

## 两个标签与本地数据

- test_p511_two_live_tabs_keep_runs_and_query_data_separate 分别选择同应用和异应用。用注册 HTTP 路由与受控页面执行器让 A 等待、B 完成。两边使用相同请求号、相同数据集名和主键。B 运行号不能经 A 读取。独立 SQLite 查询得到 11 与 29，跨目录读失败。持有进程数据锁时另一线程写入收到 DATASET_BUSY。不同标签均可开助理，不表示重任务可无限并发。
- 会话与标签、应用、所有者、实例和策略绑定。普通内嵌页共享 persist:genesis-workbench。共享登录、站点存储、同一来源切换账号及同一目标页被两个任务使用仍可能影响业务结果。不要用两个普通标签隔离不同账号。跨标签需显式指定。建议后续加账号上下文变更检测、按目标标签互斥、可取消的资源队列，先验证再开放。
- 默认个人工作区为 ~/.jiuwenswarm/profile，应用助理数据在 workbench_sessions/<会话号>/work/datasets，旁边有 artifacts、uploads 等。使用 get_workspace_root_dir()，租户绑定及环境变量可改变路径。运行中请勿直接清目录。按所有者和应用保存最近 5 个已保存历史会话，保存时尝试淘汰旧目录，活动锁、无历史元数据等可导致额外保留。多个同应用标签共享该历史额度。重要文件需另存。
- 会话内数据集为 JSON 或分块加清单，支持复算与历史核验。中断暂存仅在可续且有进度时保留。超过 24 小时的符合条件暂存可在历史中手动清理，并非定时清空。SQL 查询用独立内存 SQLite，验键、翻页和对账使用系统临时目录中的专用 SQLite 文件，正常退出上下文即清理。强杀残留不由会话暂存清理覆盖。
- 正式指标采用受控十进制与分数计算。默认 standard 分块预算 20 万行、128 MiB、会话 1 GiB。SQL 探索另限 5 万行、20 MiB 输入。无需仅为多标签引入 DuckDB。若真实负载证明重复大表分析成为瓶颈，再用同一账本比较耗时、峰值内存、临时盘、精度、取消和安装体积，保持现有核验与交付边界。

## 复查与回退

首轮按实际入口复查，处理恢复拒绝提示、错批明细与快照证据。第二轮重新核查写入、读取、复算、历史和动作权限，修复旧夹具，复核中英文提示。最终检查以本地可复现范围为限。若出现错目标、重复副作用或错误成功，停止对应入口，保留已受理运行的只读查询，不降级到无核验执行。正式放行仍需按实施计划在每个真实试点系统预列至少 20 个任务，首次至少 19 个通过，其余在允许的恢复后完成，另需至少 5 人风险理解验证、安装包和模型证据。
