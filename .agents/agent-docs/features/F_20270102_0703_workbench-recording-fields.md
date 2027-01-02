---
id: F_20270102_0703_workbench-recording-fields
title: 应用助理原生录制、复合选择与批次参数
type: F
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/channels/desktop/electron, jiuwenswarm/channels/web/frontend/src/genesis/workbench, tests/unit_tests/genesis_workbench, tests/electron, jiuwenswarm/channels/web/frontend/tests]
files:
  - jiuwenswarm/genesis_workbench/skills_recorder.py
  - jiuwenswarm/genesis_workbench/automation_flow.py
  - jiuwenswarm/genesis_workbench/automation_runner.py
  - jiuwenswarm/channels/desktop/electron/workbench_recording.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_targets.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_views.cjs
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TeachingPanel.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TaskMaintenance.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TaskDraftCards.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchApi.ts
  - jiuwenswarm/channels/web/frontend/src/types/electron.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/AutomationBatchModal.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/automationAdmission.ts
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - tests/electron/workbench_automation_a2.test.cjs
  - tests/electron/workbench_recording.integration.cjs
  - tests/electron/workbench_teaching_m1.test.cjs
  - tests/unit_tests/genesis_workbench/test_teaching_automation_m1.py
  - jiuwenswarm/channels/web/frontend/tests/workbenchTeachingBrowser.test.mjs
designs: [D-20261231-1327-workbench-browser-reliability]
---

# C5～C7 原生录制、复合选择与批次参数

## 实施边界

以 [浏览器可靠性设计](../designs/active/D-20261231-1327-workbench-browser-reliability/design.md) §5.8、§5.9 和 V18、V20、V21 为依据。承接 [C1～C4](F_20270102_0607_workbench-recording-identity.md) 的主文档证据和复核阻断。工作区已有其它开发变更，按入口和受影响的调用链审查。本批沿用原阶段编号，联合开发与验收。

- C5 在 DOM 现场归并同一编辑过程。标签通过 `label.control` 关联原生控件，转发点击与 change 归并，最终 checked 经核对后生成一次目标状态动作。再次独立点击保留。仅凭点击、被取消、控件脱离文档和不确定状态产生缺口。
- C6 原生选择和复合选择声明 `mode`、`option_by` 和 `option_binding`。原生默认按值，可显式切换为按标签。复合选择要求单个可确认归属的列表和唯一业务值，核对收起后的值与显示内容。数据未齐、异属弹层、重复业务值、禁用项及回读变化停止。录制不传递候选值和显示文本。回放前已满足的状态须有充分回读依据。
- C7 录制与手工拾取写入同一结构，参数名称是展示信息，引用保持稳定。显式选定连续顶层范围后允许逐步映射，未映射字段保留运行参数。表格批次默认只处理当前页，未知分页模式拒绝。动态上传锁定列序号、数据集和草稿。共享目标改为表格行作用域时隔离范围外引用。教学只提供定位预演，实际试跑在工作台走受信预检。单步检查表单和点击只接收未派发的定位回执。
- 开发期使用 `recording_contract: 2` 和 `recording_identity_v2`。旧定义拒绝加载，不迁移。暂不开放静态选项常量、未知组件推断及任意线性写入。单页或数据集写入仍依赖注册的业务核对与字段规则。

## 复审和验证

首轮跟踪从录制事件到审批前的参数验证，修正匹配方式冲突过晚拒绝、范围外映射、复用目标带入行作用域及预演结果过期。复查真实宿主和中英文界面时补齐缺参、截断、预览阶段提示及手工拾取脱敏。隐藏宿主测试等待无副作用的指针移动证据后开始录制。录制期间产生的测试提交与回放计数分开统计。

真实 Electron 使用本地隔离页面、CDP 输入、工作台桥和 Python Runner。两条 CSV 数据分别驱动同名异值选项，另有一个手工插入的公共输入。预演和预检零提交，第四行空值阻断整个样本，重复请求复用原运行。测试服务器独立核验两条提交的字段及数量。仅测试夹具有业务合同。

完整后端回归 1497 项通过、1 项跳过。分页默认值与选区调整后重跑相关后端 89 项，含新增分页测试，全部通过。Electron 测试 197 项、前端与双语测试 164 项全部通过。真实 Electron 单独复验通过。最后一轮复查覆盖字段契约、批次和回执链，未发现待修复的实质问题。

验证入口见 `tests/electron/workbench_recording.integration.cjs`、`tests/electron/workbench*.test.cjs`、`tests/unit_tests/genesis_workbench`、前端 `tests/workbench*test.mjs` 和 `tests/i18nLocales.test.mjs`。生产站点的业务效果及特殊组件需单独取证。

## English summary

Teaching groups verified native changes and linked popup selections without storing the selected data. Recorded and manually picked fields use the same locked workflow contract. A preview confirms locator matches only. Actual writes require a verified batch, explicit field rules, approval and independent business receipts. The isolated Electron fixture exercises two data rows and an idempotent retry.
