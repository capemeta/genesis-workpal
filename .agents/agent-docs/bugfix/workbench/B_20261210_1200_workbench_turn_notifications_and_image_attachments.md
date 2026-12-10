---
id: B_20261210_1200_workbench_turn_notifications_and_image_attachments
title: 工作台隐藏时的回合结果提示与图片附件按需识别
type: B
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-10
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/channels/web/frontend/src/genesis/workbench]
files:
  - jiuwenswarm/genesis_workbench/file_parser.py
  - jiuwenswarm/genesis_workbench/history_store.py
  - jiuwenswarm/genesis_workbench/router.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/genesis_workbench/workbench_context_rail.py
  - jiuwenswarm/genesis_workbench/workbench_toolset.py
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/useWorkbenchStore.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchAiDrawer.tsx
designs: []
design_note: 沿用工作台回合终态、历史附件和通用 Toast，调整图片识别调用时机与输入区生命周期。
---

# 工作台隐藏时的回合结果提示与图片附件按需识别

透视模式下，原回合仅在隐藏的对话抽屉更新结果。同时，图片添加接口在返回附件卡片前同步执行 OCR，发送后附件仍留在输入区并会随下一轮发送。

回合结束时根据结果可见性调用全局 Toast。发送时将已使用的附件从输入区移入消息并清理预览资源。对话客户端在提交图片时要求暂缓 OCR，服务器把原图保存到已绑定会话。执行期间助手按需要传入本轮附件 ID 调用识别工具，宿主只读取当前会话中匹配的已附图片。没有请求延迟识别的原有解析客户端继续使用其约定。当前契约见 [S_01](../../specs/jiuwenswarm/genesis_workbench/S_01_read_only_execution.md)。

91 项工作台后端测试与 38 项前端测试通过。使用合成图片及模拟视觉服务验证上传、回合开始和未选择识别工具的执行均不调用 OCR，识别仅在工具派发时进行。前端回归验证已发送附件保留在消息内，下一轮输入区为空，且仅在结果隐藏时发出终态提示。

用 Playwright 在实际抽屉及 Toast 组件上回放合成附件和模拟回合。成功提示显示后自动消失，失败提示的「查看结果」打开原抽屉，图片仍在已发送消息中，输入区附件栏已清空。
