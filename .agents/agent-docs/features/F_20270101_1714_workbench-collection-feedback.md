---
id: F_20270101_1714_workbench-collection-feedback
type: F
title: 应用助理重采反馈与交付联合验收（A5c、A5d）
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/channels/web/frontend, tests/unit_tests/genesis_workbench]
files:
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/history_store.py
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/collectionPresentation.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/useWorkbenchStore.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/verification.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/types.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchUxHelpers.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchCollectionCard.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchAiDrawer.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchReviewNotice.tsx
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/tests/workbenchBudgetResume.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/workbenchUxHelpers.test.mjs
  - tests/unit_tests/genesis_workbench/test_collection_state.py
  - tests/unit_tests/genesis_workbench/test_workbench_execution_acceptance.py
designs: [D-20261231-1327-workbench-browser-reliability]
---

# 应用助理重采反馈与交付联合验收

按[已确认设计第 5.5.5 节及 V10](../designs/active/D-20261231-1327-workbench-browser-reliability/design.md)接续 [A5a、A5b](F_20270101_1536_workbench-delivery-recomputation.md)。基线为 `006b88e89` 上的现有工作区。当前契约见 [S_02](../specs/jiuwenswarm/genesis_workbench/S_02_session_datasets.md)。

## 实现与边界

- 普通 API 重采只有在同任务前驱 P 已发卡、后继 Q 获得宿主认可后才携带 `recovered_dataset_id`。来源补充沿用相同关系，结束时释放回合缓存。无有效 ID、历史重采和 DOM 续采不推断替代关系。未修改 openJiuwen MCP，也未增加模型或站点调用。
- `collectionPresentation.ts` 集中处理重复、乱序、同名、冲突与淘汰。卡片、关系、淘汰 ID 各限 12。失去可靠判别条件时宁可少标记。原始覆盖与字段警告保留，计数和卡片共享同一判定。中英文界面只对已确认恢复的前驱收起重复重试提示。
- 摘要核验完成后再次确认请求、回合及取消状态。只有终态与有效来源证据一致、两卡可见且选中 Q 而未选中 P 时才展示。拒收的结果不恢复旧计算预览。`collectionView` 只在当前消息内存中存在，历史读写过滤临时字段。录制及人工流程不能将展示关系当作下次迭代的定位、分页、审批或重试依据。
- 可独立回退展示或停发可选关系。旧端忽略新字段，旧事件不产生恢复提示。宿主交付核验仍按 A5a、A5b 执行。

## 检视与验证

1. 第一轮沿事件、核验、展示和历史检查。修正旧卡缺少覆盖时的异常、遗失回合标识时的降级、补充帧覆盖风险提示和结束后引用滞留。补充旧卡、乱序和冲突重发测试。
2. 第二轮检查取消与迟到帧、摘要等待期间切换、历史注入和预览残留。增加 HTTP 取消后的释放断言、长链与宽图、两轮同名别名及中英文键盘路径。复查未发现阻断本批的缺陷。

- Windows Python 3.12 下 `python -B -m pytest` 分组运行 `tests/unit_tests/genesis_workbench`，普通组 1226 项、验收文件 221 项通过。修正后定向复跑 76 项和 80 项通过。按最终用例去重 1449 项，原图测试由两个参数用例替代。
- 前端 `npm run test:workbench-ux-helpers` 27 项、`npm run test:i18n-locales` 8 项，构建测试卡片后 `node --test` 执行 workbenchBudgetResume、workbenchChartAndChannel、workbenchCollectionProvenance 共 49 项通过。Electron 的 workbench_universal_pagination、target_mcp_wrapper_policy 共 40 项通过。
- `test_recovery_stdio_http_to_workbench_store_and_history` 用隔离 Chromium、本地分页服务、真实 stdio 包装器及工具、ASGI、生产 SSE 消费与消息状态、React 卡片和历史读写验证。第二页连续返回 503 后重采成功，P 保留 1 行，Q 为 2 行，核对 Excel 两行与文件 SHA-256。若前页已变化，阻断交付、不出文件、不显示恢复。`test_http_cancel_releases_collection_links_and_rejects_late_provenance` 覆盖取消与迟到来源。
- 本机采样 5000 次重复帧两种顺序约 14.5 / 9.6 ms，1200 节点规模长链、宽图约 132 / 130 ms。仅为本机回归参考。智能体使用脚本，未覆盖真实企业站点、生产反向代理、远端模型、完整 Electron 桌面壳、读屏器实测及多机长稳。
