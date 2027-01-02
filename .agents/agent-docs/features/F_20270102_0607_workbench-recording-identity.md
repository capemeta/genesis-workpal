---
id: F_20270102_0607_workbench-recording-identity
title: 应用助理录制来源、控件定位和流程准入
type: F
author: caoshouling
author_email: 1046757614@qq.com
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/channels/desktop/electron, jiuwenswarm/channels/web/frontend/src/genesis/workbench, tests/unit_tests/genesis_workbench, tests/electron, jiuwenswarm/channels/web/frontend/tests]
files:
  - jiuwenswarm/genesis_workbench/skills_recorder.py
  - jiuwenswarm/genesis_workbench/task_drafts.py
  - jiuwenswarm/genesis_workbench/automation_flow.py
  - jiuwenswarm/genesis_workbench/automation_runner.py
  - jiuwenswarm/genesis_workbench/callable_flows.py
  - jiuwenswarm/channels/desktop/electron/workbench_recording.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_element_evidence.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_targets.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_views.cjs
  - jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TeachingPanel.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TaskMaintenance.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/TaskDraftCards.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchApi.ts
  - jiuwenswarm/channels/web/frontend/src/types/electron.ts
  - tests/electron/workbench_recording.integration.cjs
  - tests/electron/workbench_teaching_m1.test.cjs
  - tests/electron/workbench_views.test.cjs
  - tests/unit_tests/genesis_workbench/test_teaching_automation_m1.py
  - jiuwenswarm/channels/web/frontend/tests/workbenchTeachingBrowser.test.mjs
designs: [D-20261231-1327-workbench-browser-reliability]
---

# C1～C4 录制和流程准入

开发阶段采用统一新契约。对当前工作空间只读盘点发现 3 份在用自动化定义和 1 份示教笔记。3 份定义都有点击且缺少主页面证明，其中 1 份存在缺口。样本没有 Enter、混合测试属性或非空 frame 链。按用户最新决定，取消原设计 §7 的旧流程兼容和迁移。目录跳过旧记录，禁止旧版本执行，原文件保留。另行建立的新定义走正常封版和审批。

## 实施与约束

- 新录制使用 Teaching v3。宿主在异步调用前后核对主 frame，动作携带 `frame_origin: main`。frame 数字只用于分组和重映射。子框架、失联和跨文档只留下缺口，主页面信息不能借用子框架的控件。片段拼接核对控制引用、容量和缺口，保留同一控件的重复动作。
- `data-testid` 独立映射到 `test_id`，`data-test` 映射到 `attr`。长度上限分别为 80 和 64。拒绝敏感、截断、归一化后变值或同一控件在录制中身份变化的证据。执行、拾取和高亮使用同一策略交集，先限定范围，再确认身份。同名控件无法替代丢失的测试属性。
- Enter、缺口、来源不明和缺少可用定位器的动作进入阻断复核。录制原稿保存实际事件，键盘产生的零点击计数事件只记缺口。编译以 `human.pause` 和 `recording_*` 原因保存待处理位置。手动替换时先插入明确动作，再删除对应待处理节点。批量转换仅处理普通 `manual_step_review`。
- 自动化定义要求 `recording_contract: 1` 和 `recording_identity_v1` 资源锁。预检、单步、预演、试跑、正式执行及续跑同样检查完整步骤树。编辑器提示阻断，模型调用目录排除待复核定义。非空 frame 链在定义和宿主脚本入口拒绝。用户授权、业务验证和写入票据沿用原准入条件。

## 审查修复

- 原高亮可能在属性缺失后找到同名控件。统一策略匹配并通过真实 Electron 验证移除属性后返回无匹配。人工拾取保留同时出现的两种属性。
- 原分页回归中末页的指定按钮消失会连带丢弃独立总量证据。只在有明确页码、页数、指定按钮已消失且没有下一页时保留末页证据。主链仍核对范围、推进、去重和总量，缺少按钮本身不能证明结束。
- 隐藏宿主样本在执行面板遮挡按钮时拒绝派发。将测试表单放在可见区域，保留宿主命中检查。夹具仅使用本地 HTTP 和临时目录，模拟业务验证器仅适用于测试。

## 验证

真实 Electron 录制两组动作，使用 Python 草稿库、编译器、人工编辑、批量参数绑定、桌面 HTTP 桥、预演、预检票据和样本回放。确认同名输入框只有一个写入，目标按钮只收到一次点击，子框架和 Enter 流程零回放。另有 Python 入口及锁校验、Chromium 片段拼接、跨框架来源和人工定位测试。运行证据如下。

- `python -B -m pytest tests/unit_tests/genesis_workbench` 使用隔离的临时目录，1492 项通过。设置 `WORKPAL_TEST_A3_BASE=1` 后单独运行历史基线对照，1 项通过。
- `node --test --test-concurrency=1` 覆盖 Electron 的 `workbench*.test.cjs` 197 项，前端 `workbench*test.mjs` 155 项，双语资源 8 项。通过环境变量提供本地 Playwright 与 Chromium。
- 使用桌面安装的 Electron 运行 `tests/electron/workbench_recording.integration.cjs`。设置 `SWARM_TEST_PYTHON` 指向本仓虚拟环境解释器，临时存储和本地页面独立于业务数据。最终版本含人工拾取断言，连续两次通过。

下一批合并 C5～C7，先统一参数和阶段反馈，再处理原生事件与复合选择。未验证的复杂键盘和跨 frame 操作继续阻断。
