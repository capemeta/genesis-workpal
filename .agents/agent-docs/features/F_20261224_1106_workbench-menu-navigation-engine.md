---
id: F_20261224_1106_workbench-menu-navigation-engine
type: F
title: Workbench 菜单导航引擎 M1–M4 实施记录
author: caoshouling
author_email: 1046757614@qq.com
updated: 2026-12-25
modules: [jiuwenswarm/genesis_workbench, jiuwenswarm/channels/desktop/electron, jiuwenswarm/channels/web/frontend]
files:
  - jiuwenswarm/genesis_workbench/navigation/__init__.py
  - jiuwenswarm/genesis_workbench/navigation/ask.py
  - jiuwenswarm/genesis_workbench/navigation/config.py
  - jiuwenswarm/genesis_workbench/navigation/memory.py
  - jiuwenswarm/genesis_workbench/navigation/models.py
  - jiuwenswarm/genesis_workbench/navigation/matching.py
  - jiuwenswarm/genesis_workbench/navigation/policy.py
  - jiuwenswarm/genesis_workbench/navigation/primitives.py
  - jiuwenswarm/genesis_workbench/navigation/diag.py
  - jiuwenswarm/genesis_workbench/navigation/landing.py
  - jiuwenswarm/genesis_workbench/navigation/engine.py
  - jiuwenswarm/genesis_workbench/navigation/adapter.py
  - jiuwenswarm/genesis_workbench/navigation/strategies/__init__.py
  - jiuwenswarm/genesis_workbench/navigation/strategies/llm.py
  - jiuwenswarm/genesis_workbench/navigation/strategies/vision.py
  - jiuwenswarm/genesis_workbench/observed_recipes.py
  - jiuwenswarm/genesis_workbench/task_planning.py
  - jiuwenswarm/genesis_workbench/runtime_bridge.py
  - jiuwenswarm/channels/desktop/electron/workbench_nav/index.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_nav/scan.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_nav/scan_dom.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_nav/act.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_nav/verify.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_nav/shot.cjs
  - jiuwenswarm/channels/desktop/electron/workbench_nav/safety.cjs
  - jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs
  - jiuwenswarm/channels/desktop/electron/package.json
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/types.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchApi.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/useWorkbenchStore.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/verification.ts
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchNavChoiceCard.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/WorkbenchAiDrawer.tsx
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbench.css
  - jiuwenswarm/channels/web/frontend/src/genesis/workbench/workbenchDiagnostics.ts
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/tests/workbenchDiagnostics.test.mjs
  - scripts/build-electron-exe.ps1
  - scripts/build-electron-exe.sh
  - packaging/linux/common/build-payload.sh
  - tests/electron/workbench_nav/fixtures.cjs
  - tests/electron/workbench_nav/workbench_nav.test.cjs
  - tests/electron/target_mcp_wrapper_policy.test.cjs
  - tests/unit_tests/genesis_workbench/test_workbench_navigation_engine.py
  - tests/unit_tests/genesis_workbench/test_workbench_staged_planning.py
  - tests/unit_tests/genesis_workbench/test_observed_recipes.py
  - tests/unit_tests/genesis_workbench/test_workbench_loop2_matrix.py
designs: [D-20261224-0905-workbench-menu-navigation-engine]
---

# Workbench 菜单导航引擎 M1–M4 实施记录

## 范围

按 [D-20261224-0905-workbench-menu-navigation-engine](../designs/archive/D-20261224-0905-workbench-menu-navigation-engine/design.md) 完成全部四个里程碑（I-00 至 I-09）：M1（浏览器导航原语、wrapper 注册与打包、Python 导航引擎与适配层、`_run_guided_navigation` 接入）、M1.5（SPA 浮层收起与冷启动竞态修复）、M2（I-06：Tier A–D 置信分级、一次性 `nav_token`、`choose_menu`/`confirm_menu` 确认卡、双语文案与多标签页前向钩子 `tab_id`/`target_tab_id`）、M3（I-07：用户确认持久化记忆、指纹漂移检测、`WORKPAL_NAV_MEMORY` 与 recipe `nav_fingerprint` 绑定）、M4（I-08：候选 ID 协议的 LLM 有界循环；I-09：基于 `WORKPAL_PAGE_VISION` 与 `_page_vision_caller` 的视觉兜底）以及后续通用化演进（① 前置规划文案泛化；② 非数据路由复用导航引擎）。设计文档已于 2026-12-25 收口归档为 `archive / shipped`，真机验收与安全复核留存本记录遗留项跟踪。

## 实施内容

- 浏览器原语位于 `jiuwenswarm/channels/desktop/electron/workbench_nav/`：`scan_dom.cjs` 按标签与可点击根识别候选（支持折叠项、同源 iframe、open shadow root），`scan.cjs` 维护 `generation` 并复制 wrapper 的 `listSameOriginFrames` 编号，`act.cjs` 执行单步展开/点击/悬停/同源 `goto` 并在导航窗口内安装 CDP `Fetch` 写请求拦截，`verify.cjs` 只报告到达信号与矛盾，`shot.cjs` 提供视口级截图并遮罩密码类输入，`safety.cjs` 收口写分类、操作动词、敏感标签与同源校验。
- `target_mcp_wrapper.cjs` 注册 `workbench_nav_scan/act/verify/shot`：`read_only` 仅暴露 scan/verify/shot，`guided_auto` 暴露全部，`unrestricted` 不暴露；四个构建脚本与 `package.json check` 纳入新目录。
- Python 引擎位于 `jiuwenswarm/genesis_workbench/navigation/`：`engine.py` 实现状态推进（scan → resolve → act → verify/重新 scan）、对比词守卫、到达分级、`NOT_PRESENT`/`PERCEPTION_EMPTY` 区分、无人值守仅精确匹配、总预算与轮次上限；`adapter.py` 复用原导航的权限前置检查、`browser_read_lock`、工具 span 事件与超时，成功后按叶子实际动作设置 `collector.evidence.navigation_via_spa_click`（点击为真、`goto` 兜底为假），`unsafe_effect` 记录 `pending_operations`。
- `runtime_bridge.py` 的 `_run_guided_navigation` 保留签名并直接调用导航引擎；`callable flow` 与 `active recipe` 两处回放导航显式标记 `mode="unattended"`。旧实现 `_run_guided_navigation_legacy`、`WORKPAL_NAV_ENGINE` 开关、legacy/shadow 路径及旧 `workbench_navigate_menu` 工具与 wrapper `navigateMenu` 均已删除，不再保留兼容路径。新工具登记进 `_INTERNAL_BROWSER_TOOLS` 与 `_TOOL_FRIENDLY_LABELS`。

## 决策与偏差

- I-00 结论通过夹具测试核实：CDP `Fetch` 拦截与 `networkRing` 并存且 `POST /listUsers` 查询可继续采集（NAV-V-07）；`workbench_nav` 的 frame 标识与 wrapper `listSameOriginFrames` 完全对齐；`target=_blank` 在当前页以 `goto` 打开、`window.open` 报告 `NEW_PAGE_OPENED`。
- 需求方确认当前为开发阶段，不保留 legacy/shadow 兼容：导航唯一经 `workbench_nav_*` 原语与 Python 引擎；既有导航用例的假浏览器已迁移为新协议，旧 `navigateMenu` 包装测试与旧 L2 自愈用例已移除。`WORKPAL_NAV_LLM` 开关保留用于关闭模型修复。
- M1 的精确与结构化策略在 `engine.py` 内以解析阶段实现（`strategy` 记为 `exact`/`structural`/`llm_repair`），未单建 `strategies/` 包；待 M2/M4 引入记忆、候选 ID 的 LLM 与视觉策略时再抽分。
- M1 保留既有一次性模型修复作为过渡：仅在交互模式、`WORKPAL_NAV_LLM != 0` 且存在模型时启用，仍复用 `task_planning.repair_navigation_path`，但要求结果命中一个安全候选且与目标不存在对比词差异（例如“待审核/已审核”“统计/列表”会被拒绝）。完整候选 ID 协议与先开后确认属于 I-06/I-08，确认卡上线前仅此受限自动修复可用。
- 引擎预算为无模型修复 30 秒、启用模型修复 45 秒，最多 8 轮；适配层单工具调用超时 2–12 秒，每次交互前检查运行时访问权限。`via_click` 取最后一次叶子动作的实际通道，避免“展开父级用点击、叶子用 `goto` 兜底”被误记为点击导航。扫描上限按设计取 3000 节点、200 候选、单 frame 1.5 秒。
- 确认卡尚未落地（I-06）：遇到同名歧义时返回 `AMBIGUOUS` 与 `options`，到达证据不足时返回 `LANDING_MISMATCH(LANDING_UNCONFIRMED)`，不在 M1 自动放行也不弹卡；M2 再接入 `choose_menu`/`confirm_menu`。

## 真实系统故障修复（2026-12-24）

- JSP 回归（`WORKBENCH_PLAN_UNRESOLVED / navigationBlocked`）：metismenu 外层 `mm-show` 被 `scan_dom.stateOf` 误判为子菜单已展开；隐藏叶子下引擎因 `opener.expanded` 跳过点击、连续两次 hover，点击计数为 0 后 `LEAF_NOT_REVEALED`。修复：`expanded` 以实际子项可见性为准，仅检查元素自身/直接 `li` 的明确状态；隐藏叶子按 click → hover → 同源 `goto` 兜底顺序尝试。
- Vue/ElementUI 回归：折叠侧栏（`.el-menu--collapse`）通过 hover 弹出子菜单，Playwright 高层 `element.click()/hover()` 在运行中 3.5s actionability 超时；旧实现依赖 `page.mouse.click` 与父级 `NO_EFFECT` 容忍。修复：动作超时后在校验元素仍在视口且 `elementFromPoint` 命中自身或后代后，降级为 `page.mouse` 坐标 click/hover，并在结果中披露具体失败原因（`intercepted/unstable/covered/...`）；同时清理深层后代 anchor 被外层子菜单冒用的问题并跳过含嵌套菜单的外层包装候选。
- 效果检测补充：toggle 类动作按前后可见候选 ID 集合计算 `visible_items_increased`（覆盖 hover 弹层/teleport 菜单挂载与其他位置切换），首次交互动作显式传 `kind_hint=toggle`；`verify` 的 active 判定跳过 `ul/ol/nav/aside` 容器，避免 `mm-active` 容器造成假 active。
- 复审补充：展开父级与展开叶子遇到 `STALE_SCAN/CANDIDATE_GONE` 时不消耗点击/悬停尝试次数，下一轮保持同一动作重试；补充两者的 Python 单测。
- 新增回归夹具 NAV-V-22（metismenu `mm-show` 包装）、NAV-V-23（ElementUI 折叠侧栏 + hover 弹层 + 候选去重）、NAV-V-24（动画目标触发坐标点击兜底）；Python 单测新增“stale expanded 仍先 click”“stale-scan 重试不消耗尝试次数”“reveal 耗尽后 link goto 兜底”。
- 真实系统端到端复核（复用本机运行中的应用页面）：JSP 云视频从 `…/cloudvideo/admin/home` 点击「云视频预约」展开（`children_visible=true`）后点击「云视频预约待审核」到达 `…/cloudvideoappointlist`，`verify` 返回 `url_match:strong` + `active_menu:medium`；Vue 云证明工作台重新加载折叠侧栏后点击「云证明工作台」展开弹层（`expanded_changed/children_visible/visible_items_increased=true`），再点击「证明申请」到达 `/staging/proofApply`，`verify` 返回 `url_match:strong` + `active_menu:medium` + `heading_match:weak`。

## 真实系统故障修复（2026-12-25 · M1.5 SPA 浮层收起与冷启动竞态）

- 故障现象（会话 `wb_5634d984…` / `wbt_bc5dffec8a4e`）：ElementUI 折叠侧栏浮层在 `expand → scan → click` 间隔收起导致 `NOT_CLICKABLE (not_visible)`，引擎直接降级 `via="goto"` 触发 Vue/RuoYi SPA 冷启动；`act.cjs` 将 `/cloudcertify/getRouters` 误认作目标页业务列表 API 短路等待，`discovering` 在 109ms 拍到 `apis=1(/getRouters), tables=0` 送给 `binding` 导致假 `workbenchPlan.clarify`，且前端因 `clarify` 属于引导类隐藏了底部“复制排查码”按钮。
- 修复：
  1. **浮层重展优先于 `goto` 降级**（`navigation/engine.py`）：`_open_leaf` 遇 `NOT_CLICKABLE/CANDIDATE_GONE`（`not_visible/out_of_viewport/detached/covered`）时，通过 `_find_reopen_parent`（支持祖先链与 teleport 浮层父级回溯）执行一次 `hover → click → rescan → click`；遇到 `unsafe_effect` / 安全错误 / 预算超时立即终止绝不降级 `goto`。
  2. **区分框架元接口与业务列表 API**（`workbench_nav/safety.cjs`、`navigation/policy.py`、`workbench_nav/act.cjs`）：新增对称规则 `isFrameworkMetaApi` / `is_framework_meta_api`，识别 `/getRouters`、`/getInfo`、`/dict/data/type/...`、`/meta/enums` 等元接口（不误伤 `/system/dict/type/list`、`/system/menu/list`）；`act.cjs` 在 `expect_list_api` 下不因元接口短路，硬导航（`goto`/`doc_replaced`）给予最长 3.5s（总上限 7s）冷启动窗口，并检查所有同源 frame 的 SSR 表格行以加速纯 JSP 页面放行。
  3. **`discovering` 有界 settle 重试与元接口兜底**（`runtime_bridge.py`）：导航后若 `tables=0` 且无业务接口（仅有元接口或经 `goto` 冷启动），有界重试 2 次（间隔 1s）等待视图挂载；重试后仍无业务数据源时直接以 `workbenchPlan.sourceNotFound` + `continue_on_current_page` 结束（自带排查码按钮），不再把 `/getRouters` 送进 `binding` 产生假澄清。
  4. **异常澄清排查码可见性**（`workbenchDiagnostics.ts`）：`shouldOfferUserDiagnosticCopy` 在 `GUIDANCE_DETAIL_KEYS` 下，若回合 `timeline` 中存在 `status === 'error'` 步骤仍展示底部“复制排查码”按钮；正常无报错澄清保持隐藏。
- 审查闭环（`review-fix-rereview` 2 轮）：第 1 轮查出并修复 3 项实质问题——`reopen` 遇 `unsafe_effect` 被吞并继续 `goto`、`act.cjs` 仅在 `via="goto"` 放宽总 deadline 且 `hasRenderedDataTable` 漏查同源子 frame、`META_API_PATH_RE` 中 `dict/type/` 误伤 `/system/dict/type/list`；第 2 轮全链路复审无新增实质问题。

## M2 实施内容（2026-12-25 · I-06 置信分级、确认卡与 `nav_token`）

- **一次性防篡改令牌与会话级决策状态**（`navigation/ask.py`）：新增 `NavOption`、`ResolvedNavChoice`、`build_option_dicts_from_candidates`、`NavTokenStore`。令牌格式为 `navt_<24hex>`，绑定 `session_id`、30 分钟过期、最多保留 16 个、消费后立即销毁（重放/过期/跨会话均拒绝）；同时维护同会话内用户已确认别名（`confirmed_aliases`）与已否认候选（`rejected_targets`），并支持透传多标签页前向字段 `target_tab_id`。
- **Tier A–D 置信分级与对比词识别**（`navigation/policy.py`、`navigation/engine.py`）：
  - Tier A（`exact` 或用户本会话已确认别名）：全路径/精确安全命中且到达验证通过后直接放行。
  - Tier B（`structural` 唯一唯一词项/单候选回退）：跳过用户已否认项，强/中/弱到达时放行并在 `disclosed_match` 披露 `{requested, actual}`，仅 `effect_only` 时在交互模式发 `confirmMenu`。
  - Tier C（`llm_repair` 语义近似）：先打开候选页并校验到达，随后以 `confirmMenu` 暂停，附带已打开主项 `options` 及备选菜单 `alternatives`，不在未确认的近似页静默取数。
  - Tier D（同名 `AMBIGUOUS`、对比词冲突或 `NOT_PRESENT` 但识别出菜单结构）：以 `chooseMenu` 返回按对比词近邻优先排序的安全选项清单；`PERCEPTION_EMPTY` 仍维持 `navigationBlocked`。
  - 无人值守模式（`mode="unattended"`）严格维持 Tier A 精确匹配，不触发 `chooseMenu`/`confirmMenu`（不变量 I-3）。
- **Runtime 令牌闭环与多标签页前向钩子**（`navigation/adapter.py`、`runtime_bridge.py`）：
  - `navigate_in_workbench` / `_run_guided_navigation` 新增可选 `tab_id: str | None = None`（指定次标签页时经 `collector.read_secondary_browser` 透传 `tab_id`）、`session_decisions`、`authorized_override`。
  - `stream_turn` 校验请求体 `nav_choice: {token, option_id}` 并计入回合幂等指纹；消费后若 `already_open=True`（用户点击“是，继续执行”）直接以 `resume_on_current_page=True` 复用当前页，否则以 `authorized_nav_override` 锁定所选全路径按 Tier A 导航；无效/过期/重放令牌返回 `workbenchPlan.expired` + `retry` 恢复动作。
  - 导航返回 `chooseMenu`/`confirmMenu` 时通过 `recovery` 下发 `choose_menu`/`confirm_menu`、`nav_token`、`options`、`alternatives` 与 `target_tab_id`。
- **前端内联确认卡与双语文案**（`WorkbenchNavChoiceCard.tsx`、`WorkbenchAiDrawer.tsx`、`useWorkbenchStore.ts`、`workbenchApi.ts`、`types.ts`、`workbench.css`、`workbenchDiagnostics.ts`、`zh.json`、`en.json`）：
  - `confirm_menu` 展示“是，继续执行”与“不是，换一个”（展开备选菜单路径筹码）；`choose_menu` 展示可点菜单路径筹码，超过 6 项自动出现本地过滤框，保留“我已手动打开，继续执行”兜底。
  - 样式全部使用主题语义 CSS 变量（`--color-surface-*` / `--color-border-*` / `--color-text-*`），兼容 Chrome 107；`zh.json` / `en.json` 对称新增 `workbenchPlan.{chooseMenu,confirmMenu,confirmOpenedMenu,chooseAnotherMenu,filterMenuPlaceholder,noMatchingMenuOption}`；`workbenchDiagnostics.ts` 将两项引导键纳入 `GUIDANCE_DETAIL_KEYS`。

## M3 实施内容（2026-12-25 · I-07 持久化记忆与 recipe `nav_fingerprint`）

- **用户确认持久化记忆与指纹校验**（`navigation/memory.py`、`navigation/config.py`、`navigation/models.py`）：
  - 新增 `NavFingerprint`（`label`、`path`、`href_path`、`kind`、`frame`，`normalize_href_path` 剔除 host/query/fragment 并拒绝非 HTTP(S) scheme）、`fingerprint_matches_candidate`、`PendingNavMemory` 与 `NavMemoryStore`。
  - 沿用 `ObservedRecipeStore` 隔离与落盘约定：存储于 `<workspace>/workbench_skills/nav_memory/<sha256(owner,app_id)[:32]>/memory.json`，使用 `portalocker` 文件锁、原子写与 SHA-256 文档完整性摘要；受 `WORKPAL_NAV_MEMORY` 开关控制（设为 `0`/`false`/`off`/`no` 时不读不写）。
  - 严格执行 D-06 与 §5.11 规则：仅允许 `confirmed_by="user"` 且在当前回合取数核验（`verified`/`observed`）成功后由 `PendingNavMemory` 转正落盘（模型猜测永不写入）；用户点「不是，换一个」立即删除对应记忆并按 `(origin, phrase_key)` 持久化否决记录；记忆命中仍必须过指纹校验与到达验证（不变量 I-4），连续 2 次到达验证失败自动删除，90 天未命中过期清理，每应用上限 128 条。
- **引擎漂移降级与无人值守硬校验**（`navigation/engine.py`、`navigation/adapter.py`、`navigation/ask.py`）：
  - `NavigationEngine` 接入 `memory`、`origin`、`expected_fingerprint` 并在 `[workbench.diag]` 输出 `memory=hit|miss|drift|disabled`，成功返回携带 `nav_fingerprint` 与 `memory_hit` 披露信息。
  - 指纹漂移或记忆候选缺失时：交互模式降级为 `Tier C/D` 重新确认（不静默放行）；无人值守模式（recipe / callable flow 回放）直接以 `FailureClass.FINGERPRINT_DRIFT` 失败，零弹卡、零 LLM。
- **Recipe `nav_fingerprint` 向后兼容接入**（`observed_recipes.py`、`runtime_bridge.py`、`types.ts`）：
  - `SaveObservedRecipeRequest`、`ObservedRecipe`、`build_observed_recipe_candidate` 及前端 `types.ts` 新增可选 `nav_fingerprint`；`blueprint_payload()` 仅在 `nav_fingerprint` 非空时纳入摘要，保证所有既有无指纹 recipe 摘要 100% 兼容且回放行为不变。
  - `runtime_bridge.py` 在 `active_recipe` 与 `callable_flow` 两处回放传入 `expected_fingerprint`；交互确认回合通过 `PendingNavMemory` 在取数核验成功后落盘，并在记忆命中完成时刷新 `ok_count`/`last_ok_at`。
- **M2+M3 审查闭环（`review-fix-rereview` 2 轮）**：
  - 第 1 轮查出并修复 4 项问题：① `authorized_nav_override` 回合（如「不是，换一个」选备选菜单）清空 Stage-1 旧页 `apis`/`tables`/`prior_turn_summary` 并附带 `nav_target_override`，防止模型绑定到被否决页面；同时将 `already_open` 的 `PendingNavMemory` 原点计算移至 `page_snapshot` 刷新之后；② `active_fingerprint` 激活期间禁止 Tier B 模糊匹配抢在懒加载父级展开前绕过指纹校验；③ `normalize_href_path` 拒绝 `javascript:` 等非 HTTP(S) scheme，且持久否决严格按 `(origin, phrase_key)` 隔离避免跨父菜单污染；④ `WorkbenchNavChoiceCard` 芯片路径复用末段去重并在备选列表保留「已打开页面，继续执行」兜底。
  - 第 2 轮全链路复审无新增实质问题。

## M4 实施内容（2026-12-25 · I-08 候选 ID 协议 LLM 有界循环 + I-09 视觉兜底）

- **S3 候选 ID 协议 LLM 有界循环**（`navigation/strategies/llm.py`、`task_planning.py`、`navigation/engine.py`、`navigation/adapter.py`）：
  - 升级 `task_planning.repair_navigation_path` 为纯候选 ID 协议（移除旧版“证明申请统计 → 证明申请”错误提示示例），仅接收脱敏候选树并返回 `{"action": "open"|"expand"|"none", "candidate_id": ..., "confidence": ...}`。
  - `LlmStrategy` 严格执行设计预算与安全不变量：至多 3 轮、至多 30 秒、至多 120 候选；剔除 `unsafe`/敏感字段/PII/已否决候选且不传 `href_path` 查询串（不变量 I-6）；宿主侧校验返回的 `candidate_id` 必须属于当前扫描安全白名单（不变量 I-2），严禁跨对比词（D-05）；支持多轮先展开懒加载父菜单再打开语义叶子，语义叶子经到达验证后统一走 Tier C `confirmMenu` 先开后确认。
- **S4 视觉兜底与安全元素映射**（`navigation/strategies/vision.py`、`navigation/primitives.py`、`navigation/models.py`、`workbench_nav/scan_dom.cjs`、`workbench_nav/scan.cjs`、`workbench_nav/shot.cjs`、`target_mcp_wrapper.cjs`）：
  - `VisionStrategy` 严格受 `WORKPAL_PAGE_VISION` 与 `vision_ocr._page_vision_caller` 管控（默认仅本机回环模型、不故障转移）；`is_page_vision_available` 预检禁用或无可用端点时直接零截图零请求静默跳过（NAV-V-21）；`unattended` 模式永不启用（不变量 I-3）。
  - 优先按 `scan.stats.by_region` 与视口尺寸裁剪侧栏/顶栏导航区带（`workbench_nav_shot` 仅视口级 JPEG 并遮罩密码框，返回 `viewport` 与 `clip`）。
  - 严禁盲点坐标：VLM 返回的归一化坐标或标签经候选 `rect` 命中或 `workbench_nav_scan(point={x,y})`（浏览器内 `document.elementFromPoint` 穿透 open shadow root 与同源 iframe，并完整执行排除区/表格/小表单/操作动词/PII 安全检查）映射回注册表安全候选（含无文字汉堡图标合成安全 `toggle`），所有动作仍走 `workbench_nav_act` + CDP 写拦截 + `verify` + Tier C 确认。
- **M4 审查闭环（`review-fix-rereview` 2 轮）**：
  - 第 1 轮查出并修复 4 项问题：① LLM/VLM 误对折叠父级 `toggle` 或合成无文字汉堡按钮返回 `action="open"` 时自动纠偏为 `expand`，避免对父菜单误停 `confirmMenu`；② `engine.py` 在达到 `llm_rounds`/`llm_elapsed_s` 上限或 `vision.is_available()==False` 时前置短路，防止诊断计数虚增；③ `scan_dom.cjs` 的 `point` 解析穿透 open shadow root、兼容 SVG `parentNode` 且对 `unsafe` 元素绝不返回 `point_candidate_id`；④ 补齐 `test_m2_choose_menu` 缺失的 `user_txt` 变量使 `discarded_contrast` 路径真实覆盖并修复 `NAV-V-26` 路由表格式。
  - 第 2 轮全链路复审无新增实质问题。

## 通用化演进（2026-12-25 · ① 前置规划文案泛化 + ② 非数据路由复用独立导航引擎）

- **① 前置阶段文案与非数据完成态去“统计”硬编码**（`task_planning.py`、`runtime_bridge.py`、`verification.ts`、`WorkbenchAiDrawer.tsx`、`zh.json`、`en.json`）：
  - 路由未识别前，`planning` 阶段默认文案由“正在拆解任务目标、统计维度与交付要求”泛化为“正在理解任务意图、目标页面与执行方式”。
  - 前端 `verificationSummary` 新增无数据源 `observed` 分支（优先展示宿主签名的 `verification.host_summary`，否则回退到新增双语 `workbenchVerification.actionObservedDetail`，避免回退为“统计明细摘要：”或 `workbenchVerification.unmet`）；`WorkbenchAiDrawer` 在非数据 `observed` 回合展示 `workbenchVerification.outcome.actionObserved`（“已完成页面操作” / `"Page action completed"`）并隐藏“实时采集 · 建议核对”数据徽章。
- **② 非数据路由复用 `NavigationEngine`**（`task_planning.py`、`runtime_bridge.py`）：
  - `TaskIntent.parse` 放行 `navigation`/`action`/`general` 路由携带可选 `navigation`（`data`/`answer`/`skill`/`mcp` 仍严格拒绝，`deferred_goals` 仍仅限 `staged_data`），规划器提示与进度摘要 `summarize_intent_for_progress` 同步支持。
  - `runtime_bridge.py` 抽取共享 `_execute_guided_nav_stage` 与 `_sync_turn_context_rail`：
    - `route == "navigation"`：直接走 `NavigationEngine`（含 M1–M4 策略、Tier A–D 确认卡、一次性 `nav_token` 与 `NavMemoryStore` 转正/复用），**0 轮 DeepAgent** 直接输出宿主生成的 `completed_direct_nav_reply`（写入 `verification["host_summary"]` 纳入 `receipt_digest` 签名，且跳过 `claims_execution` 避免菜单含“审批通过”等词时误拦截）。
    - `route in {"action", "general"}`：先走 `NavigationEngine` 打开目标页，刷新 `page_snapshot`、`binding` 与 `entry.context_rail`，附带到达提示后无缝交接给 DeepAgent；其中 `action` 不在导航阶段预增 `collector.step_counter`，确保仅导航不能伪造“页面操作已完成”，而 `general` 可直接基于刷新后的页面快照作答。
- **审查闭环（`review-fix-rereview` 2 轮）**：
  - 第 1 轮查出并修复 6 项问题：① `_run_agent` 补齐 `nonlocal completed_direct_nav_reply` 及顶层 `non_data_nav_handled = False`，消除 `UnboundLocalError`；② 修复 `staged_data` `sourceNotFound` 恢复处遗留的 `nav_target` `NameError`；③ `action`/`general` 到达目标页与 `resume_on_current_page` 后同步刷新 `entry.context_rail` 避免 DeepAgent 看到旧页快照；④ 菜单名含“审批通过”等词时宿主直返导航回复不受 `claims_execution` 误伤，`action` 路由预导航不虚增 `step_counter` 防止无工具调用伪造完成；⑤ 打通 `verification["host_summary"]` + SSE `allow_text` + 前端 `verification.ts` / `WorkbenchAiDrawer.tsx` 端到端展示，修复纯导航被误标“统计已完成”且正文被静默丢弃的问题；⑥ 保留 `chosen_nav_choice.requested_menu_path` 防止二次消歧丢失用户原始请求路径。
  - 第 2 轮全链路复审查出并修复 2 项前端边界问题：① 空数据源无 `host_summary` 的 `action` `observed` 回合返回空串会在 `useWorkbenchStore.ts:4273` 触发 `workbenchVerification.unmet` 误报，改为返回非空双语 `workbenchVerification.actionObservedDetail`；② 修正 `WorkbenchAiDrawer.tsx` 对 `WorkbenchAssistantMessage` 的字段引用（`analysisCharts` / `pageTrend` / `recipeCandidate` 替代不存在的 `charts`）。二次复审后无新增实质问题。

## 全链路深度审计与 P0+P1 加固（2026-12-25）

- **Batch 1 — 浏览器原语与 Electron 接入层加固**（`safety.cjs`、`scan_dom.cjs`、`scan.cjs`、`act.cjs`、`verify.cjs`、`shot.cjs`、`target_mcp_wrapper.cjs`）：
  - **平级菜单树修正（P0-1）**：`parentToggleOf` 跳过 `LI/DD/DT/TR` 同级项，消除 `javascript:void(0)` 平级菜单被串成假父子链的问题。
  - **Hash 路由 SPA 全链路保真（P0-2）**：`normalizeRoutePath` 在 `scan_dom.cjs`、`verify.cjs` 与 Python `memory.py` 统一保留 `#/...`/`#!...` 路由并过滤 Hash 查询串中的敏感键，修复 Hash SPA 误报 `url_match` 与漏判 `landed_on_other_menu`。
  - **iframe 坐标兜底偏移（P0-3）**：`act.cjs` `coordinateFallback` 叠加 `frame.frameElement().boundingBox()` 偏移，并等待变更子框架加载；允许同源 `about:srcdoc`。
  - **DFS 截断、嵌套布局表、可见性与标题验证（P0-7/P0-8）**：跳过数据表 `<tbody>` 遍历并优先扫描 `body` 顶层弹出菜单；数据表判定收窄至直属 `:scope > thead/th` 避免嵌套 JSP 布局表误抹侧栏；`isVisible` 检测祖先 `max-height:0;overflow:hidden` 与 `opacity:0`；`verify.cjs` 聚合全部可见标题与面包屑、收紧 `activeRe` 避免静态 Logo `<h1>` 和 `hover-on` 类名干扰。
  - **安全双向校准与取消联动（P1）**：`safety.cjs` 放行中文只读业务菜单名词（付款管理/支付流水/转账记录/发布管理/我的提交）与读后缀 POST（`/workflow/approve/list`、`/api/audit/logs`），同时收紧图标字体删除按钮（剥离 PUA 并核对 `title`/`aria-label`）、`<form>` 内无 `type` 的 `<button>`、`?action=delete` 分发参数、CDP `Fetch` 增加 `Ping`；`networkRing` 独立递增 `writeSeq` 并统一按 `isWriteRequest` 记录含 POST 写请求，消除旧 `seq` 误报；`target_mcp_wrapper.cjs` 接入 `workbench_nav_act` 取消信号、放行 `workbench_switch_target` 从失域标签恢复并补齐异常诊断日志。
- **Batch 2 — Python 导航引擎、运行时桥接与前端加固**（`landing.py`、`engine.py`、`policy.py`、`memory.py`、`ask.py`、`strategies/llm.py`、`strategies/vision.py`、`task_planning.py`、`runtime_bridge.py`、`WorkbenchNavChoiceCard.tsx`、`useWorkbenchStore.ts`）：
  - **落地闸门与错误分离（P0-4）**：无人值守与记忆命中严禁通过 `effect_only`（防止同源重定向 `/login` 误判）；交互态 Tier A `effect_only` 降级 `confirmMenu`；`verify` 传输/超时错误归为 `verify_error` 不惩罚记忆失败计数。
  - **展开循环、同名跨父级与重开/视觉契约（P0-5/P0-6/P0-10）**：`expanded_parents` 按 `squash_label` 归一化且不折叠已展开父级；存在未展开目标父级时不误点其他父级下的同名叶子；对齐 `outside_viewport`/`detached`/`intercepted`/`timeout` 重开重试；S4 `scan(point)` 无论是否命中均采纳新代次避免 `STALE_SCAN`，`_find_rect_hit` 仅匹配 `main` 帧矩形且第 2 轮放开全视口回退。
  - **P1 准确度、并发与交互体验**：英文对比词加词边界（`install`/`firewall`/`mysql` 不再误判）、剥离菜单尾部数字角标（`待审核 12`）、中文字旁 PII 边界修复并脱敏 `target_menu_path`/`target_desc`、S3 增加不可信页面文本防注入提示并强制 `asyncio.wait_for(..., rem_llm_s)`；`engine.py` 全部 `NavMemoryStore` 调用移入 `asyncio.to_thread` 消除事件循环阻塞；`NavTokenStore` 延迟到导航成功后写入 `_confirmed_aliases` 且 `authorized_override` 绑定 `expected_fingerprint` 打破无父路径同名循环；修复 `runtime_bridge.py` 既有 saved-flow `match_live_api_for_recipe` 位置参数错位；`task_planning.py` 声明 `nav_target_override` 语义；前端补齐 `WorkbenchNavChoiceCard` 可访问性属性并修复 `turn.incomplete` 空 `missing` 覆盖 `detail_key` 问题。
- **审查闭环（`review-fix-rereview` 2 轮）**：
  - 第 1 轮发现并修复 2 项回归/边界：① `target_mcp_wrapper.cjs` 的 `framenavigated` 必须保持同址刷新无条件清空 `networkRing`/`starts`（安全不变量优先于 SPA `replaceState` 便利）；② `authorized_override` 在指纹不匹配且无未展开父级时返回 `FINGERPRINT_DRIFT` 而非静默误点另一同名菜单。第 2 轮全链路复审无新增实质问题。

## 验证

- Node 真实浏览器夹具与策略回归（2026-12-25）：`tests/electron/workbench_nav/workbench_nav.test.cjs` + `tests/electron/target_mcp_wrapper_policy.test.cjs` **56/56 通过**（含新增 NAV-V-27 至 NAV-V-31：平级 `javascript:void(0)` 菜单不串树、Hash 路由 SPA、`tbody` 400 行嵌套布局表与 body 弹出菜单、静态 Logo `<h1>`/`hover-on`/`max-height:0` 折叠态、iframe `coordinateFallback` 偏移与安全校准）；`jiuwenswarm/channels/desktop/electron` 下 `npm run check` 通过。
- 前端单测、契约核验与类型检查（2026-12-25）：`jiuwenswarm/channels/web/frontend` 下 `npm run test:workbench-diagnostics` **5/5 通过**、`npm run test:i18n-locales` **8/8 通过**、`npm run test:workbench-ux-helpers` **14/14 通过**、`verificationSummary` 导航/非数据动作契约脚本断言通过、`npx tsc --noEmit` **0 错误**。
- Python 全量导航、配方、分阶段规划与接收测试回归（2026-12-25）：
  - `test_workbench_navigation_engine.py`（52 项，含新增 P0+P1 加固 5 大用例组）+ `test_workbench_staged_planning.py`（38 项，排除既有无关失败 `test_platform_client_timeout_is_10s_and_logs_observability_fields`）**90/90 通过**。
  - `test_observed_recipes.py`（8 项）+ `test_workbench_loop2_matrix.py`（7 项）**15/15 通过**。
- 未执行：真实线上站点二次全链路验收（含本机 VLM 实测）、Electron 安装包实机构建验证。

## 遗留

- 真实站点（JSP 云视频 / Vue 云证明工作台）全链路验收与 Electron 打包验证。
- 远期跨系统多标签协同与助理委派专题已沉淀路线图文档至 `docs/workpal/应用助理/跨系统多标签协同与助理委派架构设计_2026-12-25.md`。
