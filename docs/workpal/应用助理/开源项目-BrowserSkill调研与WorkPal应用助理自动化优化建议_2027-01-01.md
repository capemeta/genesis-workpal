# BrowserSkill 调研与 WorkPal 应用助理自动化优化建议

> 2027-01-01 · 本地源码核对与隔离 Chromium 对照实验 · 供分批评审  
> BrowserSkill `672d72a8`，WorkPal `006b88e89` 加本地未提交改动。衔接 [总体路线](./WorkPal应用助理浏览器自动化与轻量RPA后续开发总体设计与落地路线_2027-01-01.md) §5～§8、§10 与 [十项调研专项](./WorkPal应用助理十项调研取舍与分页录制批处理落地设计_2027-01-01.md) §4～§9。以下 BS 编号仅用于本次追踪。已确认的 A5 边界、运行权限与版本契约不变。

## 1. 决策摘要

**保留 WorkPal 的执行器和采集链。优先吸收 BrowserSkill 对数据来源、动作前提、录制步骤来源的处理。** 本次发现的两个具体数据问题都发生在通用 DOM 读取入口，不能只修 v2.1 的表循环。另一个有价值的增量是把“目标什么时候首次可见”用作编排提示，帮助用户理解为什么一个流程需要分段等待。

| 编号 | 建议 | 接入位置 | 取舍 |
|---|---|---|---|
| BS-1 | 区分业务汇总、分页器记录数和当前 DOM 行数 | 独立数据修复，复用 A5d 回归链 | 已复现，优先处理。保留页脚内真正的分页器 |
| BS-2 | 保留合并单元格起点、覆盖范围和缺列原因 | 先保护 v2.1 行身份，再修通用 DOM 读取，扩展放到原 D | 已复现值复制。先阻断未经证明的计算，再按需开放分组继承 |
| BS-3 | 派发前复核目标、业务前提与控制权 | B2、C7、写入试点 | 复用行校验和暂停机制，补跨入口缺口。人工接管先做专项验证 |
| BS-4 | 录制归并保留来源，按目标出现时机推荐切段 | C5～C7、经验转草稿 | 手工圈选优先，自动推断只作建议。与分页识别分开 |
| BS-5 | 参数绑定后重判，等待检查动作前后差异 | 单页复用、B3/B4、流程学习 | 沿用既有绑定、验证和发布机制，不增加通用模板和分段执行引擎 |
| BS-6 | 同位失败提示、观察差分与证据复用 | 总体 §8，按实测后置 | 不设自动修复或自动发布阈值。观察差分只用于展示和模型输入 |

**实施要求。** 实施上述借鉴项之前，必须打开对应章节链接的 BrowserSkill 原始实现和 WorkPal 实际消费者、回归测试，核对版本、拒绝条件及本仓反例，并在实施记录注明采纳与舍弃的部分。参考根目录为 `D:/Work/workspace/python/ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/`。本地相对链接依赖两仓目录布局。原项目不进入产品运行时。

## 2. 先分清四条链

| BrowserSkill 原始链路 | 实际边界 | WorkPal 对应 |
|---|---|---|
| [人工事件投递](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/apps/extension/src/content/record-step-delivery.ts#L11) → [录制缓冲](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/apps/extension/src/lib/recording/step-buffer.ts#L131) → [轨迹构建](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/apps/extension/src/lib/recording/trace-builder-v3.ts#L34) | 形成含前后状态引用的 Trace v3，保留过程供理解。录屏视频又是独立能力 | [宿主录制](../../../jiuwenswarm/channels/desktop/electron/workbench_recording.cjs#L267) → [Teaching](../../../jiuwenswarm/genesis_workbench/skills_recorder.py#L48) → [编译](../../../jiuwenswarm/genesis_workbench/automation_flow.py#L1753)。只借鉴来源关系，不保存完整网页轨迹 |
| [会话动作日志](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/crates/bsk-cli/src/daemon/run_log.rs#L123) → [草稿入口](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/crates/bsk-cli/src/cli/recipe.rs#L469) → [草稿构造](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/crates/bsk-cli/src/cli/recipe/draft.rs#L250) | recipe draft 消费会话动作日志。填值自动转参数，有不支持动作、未决效果或日志截断会产生错误 | 获准的探索回执可生成待审阅 v2.1 候选，不假造人工事件。没有找到人工 Trace 直接编译为分页或文件循环的完整链 |
| [定义与步骤](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/crates/bsk-cli/src/cli/recipe/model.rs#L253) → [执行](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/crates/bsk-cli/src/cli/recipe/runner.rs#L972) → [结果记账](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/crates/bsk-cli/src/cli/recipe.rs#L407) | 以片段表达入口条件、顺序动作、完成条件。当前拒绝判为 commit 的步骤，支持运行中交还控制 | 普通网页动作归 v2.1。[ObservedRecipe](../../../jiuwenswarm/genesis_workbench/observed_recipes.py#L209) 是受范围约束的读取配方，不能因名字相似塞入相同模型 |
| [被动读取](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/docs/structured-extraction.md#L3) → [DOM 采样](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/apps/extension/src/tools/extract/collector.ts#L8) → [归一化](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/apps/extension/src/tools/extract/normalize.ts#L13) | 只读已加载结构，不点下一页。覆盖只能是未知或不完整。没有用这条链解决跨页去重、断点或业务写入 | 复用 [现有分页入口](../../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs#L5455)、[虚拟网格分流](../../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs#L5644)、[数据集覆盖处理](../../../jiuwenswarm/genesis_workbench/datasets.py#L705)。局部改进单次读取的输入质量 |

因此，无需迁入 CLI、daemon、扩展、VOM 文本协议、第二套 MCP 或配方注册中心，也不修改 openJiuwen 的 MCP。可借鉴的是每个转换点保留哪些证据，以及信息不足时如何停止。

## 3. BS-1、BS-2 · 用同一页面验证数据差异

### 3.1 实验范围和复现方式

本机 Playwright 默认期待的浏览器版本未安装，显式使用已有 Chromium Headless Shell 145.0.7632.6。页面在内存创建，不访问外站或业务账号。第一组对 14 种夹具分别调用本仓原函数 [extractVisibleTable](../../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs#L1356)（第 1 表、要求唯一、不指定列）和 BrowserSkill 的 `collectExtractDom`、`normalizeExtract`。后者用 Node 去除 TypeScript 类型，连同异常类放入同一测试页执行，固定表选择器，未经过扩展授权、参数校验与 CDP 隔离世界。第二组通过浏览器路由完全拦截合成源，直接调用本仓导出的 `collectPaginatedTable(page, {record_key: 'ID'}, allowedOrigins)` 验证 6 个场景。

最小夹具如下。基准页用 A 金额 100、B 金额 80，外加 `Page 1 of 1, 2 records`。合并用例把 A 的金额设为 `rowspan="2"` 并移除 B 的金额格。表尾用例保持两行原值，单独增删外部分页文本。

```html
<table id="o">
  <thead><tr><th>ID</th><th>Amount</th></tr></thead>
  <tbody>
    <tr><td>A</td><td>100</td></tr>
    <tr><td>B</td><td>80</td></tr>
  </tbody>
  <tfoot><tr><td>Total</td><td>180</td></tr></tfoot>
</table>
```

| 第一组夹具 | WorkPal 当前结果 | BrowserSkill 当前结果 | 判断 |
|---|---|---|---|
| 普通表、单独带正确页数 | A=100、B=80。带页数时识别 1 页 2 条 | 两行，覆盖 unknown | 本仓分页判断保留 |
| 一个金额格跨两行 | A=100、B=100 | A=100、B=null，另存起点和跨度 | 复制会丢失“一格”这一事实。两边都不能据此自动断言每笔金额 |
| `rowspan=0` | 拒绝表体 | 延伸到本行组末尾 | 首期可以保守拒绝。不要把 0 强行解释成 1 |
| 两个 tbody，第一组正跨度越界 | 拒绝表体 | 第二行留空，输出仍有原跨度 2 | 不能直接复制它的 spans。核对行组和实际范围 |
| 同一行跨状态和金额两列 | 拒绝表体 | 起点有值，另一列为空，有跨列描述 | 不得猜值属于哪一列 |
| 两层表头、重复叶名无父级 | 前者用 `Group / Amount`，后者拒绝 | 路径分段，重名项按位置分别存储 | 展示与身份分开，位置 ID 不能跨次复用 |
| ARIA 窗口仅有第 51、52 行，缺第 3 列 | 识别虚拟窗口，业务索引 50、51，总量 100，返回三列 | 保留源索引 51、52 和第 3 列空槽，声明 101 行含表头，覆盖 incomplete | 两者单位不同。保留原坐标和换算依据，不能把位置当业务键 |
| 仅表头 | `FULL_SCOPE_UNVERIFIED` | 空数组，覆盖 unknown | 均不能证明查询为空 |
| 英文表尾 180、同时出现真实页数、英文表尾 2、中文“合计 180” | 分别为声明 180、歧义、声明 2、无声明 | 均保留独立 footer 行 | 汇总和分页文案需要分区识别。中文样例无误判不代表所有文案安全 |

第二组确认影响到采集结果。普通页与合并页均为 `traversal=exhausted`、`status=unknown`、两条唯一键。合并页返回两个 100。单独英文表尾 180 得到 `expected_rows=180` 和 `PAGES_MISSING`。与真实页数并存得到 `COLLECTION_NEXT_AMBIGUOUS`。表尾 2 恰与当前行数相同时为 `exhausted` 且仍为 `unknown`。仅表头拒绝。**证实的是数据表示和分页证据问题，未证明报表已重复求和或全量核验已被绕过。**

### 3.2 BS-1 · 分页器应独立辨认计数来源

- **根因。** 本仓 [inRow](../../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs#L1494) 特意给 tfoot 留出分页空间。[计数解析](../../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs#L1598) 将同区的文本节点拼起来，英文 `Total` 后的记录单位可省略。于是两个格子的“Total”和“180”也可成为记录数。经 [声明总数](../../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs#L1802)、[对账](../../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs#L5790) 到 [断点和覆盖](../../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs#L6047)，错误可以延续到下次恢复。另查 [页面摘要](../../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs#L2514)，不要让弱线索在另一个入口重新成为权威。
- **参考。** BrowserSkill [行组识别](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/apps/extension/src/tools/extract/collector.ts#L858)、[原始行角色](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/apps/extension/src/tools/extract/types.ts#L39)、[输出](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/apps/extension/src/tools/extract/normalize.ts#L215)。把业务行、表尾和分页区分别识别。它仍会把 footer 放入 rows，若消费端不看 row_kind 仍可能重复求和。WorkPal 保持汇总行不进明细。
- **最小改动。** 保留 tfoot 内可定位的合法分页按钮与独立分页文本。计数先关联目标列表和同一分页区域，再就地解析具有明确记录单位或受支持组件语义的文本。禁止跨两个汇总单元格拼数。普通金额、页数、页大小和当前选中数不参与。单独的 `Total N` 缺关联时仅为候选，不入 expected_rows、预计上限、续采断点或完整性判定。多处可信来源一致可合并，可信冲突明确停止。未知不能补成 0。
- **反例。** 回归上述 6 项，补真分页器位于 tfoot、跨 span 的 `Total 180 records`、同页两张表、嵌套布局表、当前页小计与总额相同、语言切换和过滤后数量变化。旧断点含无来源总数时走现有重验，不能直接删掉旧约束继续拼接。只发现展示候选时不变更持久协议。

### 3.3 BS-2 · 结构、展示、业务值分开

**本仓已有必须保留的正例。** [既有回归](../../../tests/electron/target_mcp_wrapper_policy.test.cjs#L660) 明确要求跨两行的“市场监管”在两行均可见。[表头解析](../../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs#L1412) 已有多层支持，[表体展开](../../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs#L2032) 将跨行或跨列值复制进扁平记录。[v2.1 扫描](../../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs#L310) 另按物理单元格匹配。前者可能重复数据，后者可能移列。对二者分别修复，共享反例。

**原项目必读。** [原始结构](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/apps/extension/src/tools/extract/types.ts#L98)、[按源行归并](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/apps/extension/src/tools/extract/normalize.ts#L80)、[二维槽位、显式表头与跨度](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/apps/extension/src/tools/extract/normalize.ts#L115)、[整行预算](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/apps/extension/src/tools/extract/normalize.ts#L243)、[结构测试](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/apps/extension/src/tools/extract/extract.test.ts#L236)。同索引行片段必须声明列并且不能覆盖。附加检查同一列表、行组、数据版本和行身份，禁止凭索引跨表拼接固定列。原实现遇到同列 headers 关联不一致会告警取首项，WorkPal 精确用途应拒绝该绑定。

**推荐内部结构。** 下表是目标语义，先用函数内部判定和共享测试向量实现。不存在消费需求时不新增整个 IPC 对象或数据库表。

| 内容 | 约束 |
|---|---|
| 来源位置 | 绑定本次文档、目标表、行组和采样代次。源逻辑行列明确从 1 开始，业务序号单独记录是否排除了表头。无法换算时保持未知 |
| 列 | 有序表头路径、逻辑列号、来源类型。保留缺口。路径相同且无其他稳定区分时允许只看，不允许自动绑定。显示拼接符不得作为身份编码 |
| 单元格 | 互斥为起点、被覆盖、未读。起点保留原读数、正整数行列跨度。覆盖仅引用同一区间的起点。未读带原因。真实空串、数字零、被覆盖、被截断不能都落成无解释的 null |
| 字段用途 | 明确允许按行组继承的维度可以展开显示。计量值、业务键、操作控件、单位不明的数值和跨列混合内容默认不能继承。不能靠“金额”或“部门”字样自动推断用途 |
| 总量与边界 | 先校验跨度、冲突、行组结束和逻辑矩形预算，再输出。保留列缺失、行声明不足、采样截断等原因。仅当起点和覆盖范围均可验证时允许解释跨度 |

**分阶段接入。**

1. 当下先做保护。v2.1 发现不支持结构，在预检、扫描、行内解析与派发前统一拒绝。通用读取若尚不能带出共享单元格语义，禁止把有歧义的值作为可精确计算的普通字段交付。优先复用已有“不支持”返回或已有受限观察能力。不能仅给 UI 加警告后仍让导出、助手或聚合取到无标记的重复值。保留合法部门展示正例。
2. 必须跨层时才增加受版本约束的稀疏来源信息，覆盖 [工具入口](../../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs#L7518)、[数据集保存](../../../jiuwenswarm/genesis_workbench/datasets.py#L894)、投影、拼接、核验、导出、历史与恢复。来源未经承认的旧消费者不得接收会误读的扁平值。排序、裁剪、投影会让原数组下标失效，需改用不可变来源坐标或重映射并验证，不能遗留悬空引用。旧结果无法证明粒度时重新采集。
3. 共享金额场景若业务明确是组总额，应按组键单独输出一次，不能默认给每单分摊、默认只给首行，或用金额去重。两个不同组恰好都是 100 仍是两个合法事实。有效的独立业务键计数可按实际字段依赖单独判断。遵守 [会话数据集契约](../../../.agents/agent-docs/specs/jiuwenswarm/genesis_workbench/S_02_session_datasets.md#L57)。
4. 预算要覆盖 DOM 遍历、展开后逻辑格数、元数据和 UTF-8 序列化体积。参考 [采集预算](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/apps/extension/src/tools/extract/collector.ts#L43)，不要用不受限的大矩阵。截断只能取可解释的行组边界，若跨度穿过切点则退回前一完整组或明确拒绝。BrowserSkill 的按行裁剪保留起点跨度本身，不能单靠它证明跨行结构完整。

## 4. BS-3 · 动作前最后一次核验与人工接管

### 4.1 把几种失效分开

| 条件 | BrowserSkill 必查源码 | WorkPal 处理 |
|---|---|---|
| 人和自动化争用 | [控制权检查](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/apps/extension/src/cooperation/controller.ts#L474)、[版本化接管](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/apps/extension/src/cooperation/controller.ts#L870)、[事件归因](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/apps/extension/src/content/cooperation-capture.ts#L934) | 复用任务、目标租约和暂停。显式接管即时阻止新动作，过期恢复请求无效。只在有实际争用证据时验证自动识别人工输入 |
| 业务前提改变 | [expect 解析](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/apps/extension/src/cooperation/action-checks.ts#L44)、[逐项核验](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/apps/extension/src/cooperation/action-checks.ts#L273)、[派发准备](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/apps/extension/src/cooperation/controller.ts#L2833) | 扫描仍有效也要看本次决策依赖的筛选状态、订单键、业务版本、选中集合等。只读无关时钟刷新不应整页重启 |
| 同一 DOM 节点改绑另一行 | [行锚推导](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/apps/extension/src/tools/vom/row-anchor-spec.ts#L242)、[重用检查](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/apps/extension/src/cooperation/action-checks.ts#L193)、[输入前重查](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/apps/extension/src/cooperation/controller.ts#L3214)、[回归](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/apps/extension/src/cooperation/target-policy.test.ts#L158) | 锚文本可提示漂移，不能证明业务身份。优先用本仓明确的键、原字段与目标容器，不将客户名等行值放进错误信息 |
| 取消时动作到了哪一步 | [输入守卫](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/apps/extension/src/cooperation/action-guard.ts#L146)、[真实输入标记](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/apps/extension/src/cooperation/controller.ts#L2382)、[执行分类](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/crates/bsk-cli/src/cli/recipe/runner.rs#L894) | 分清准备、真实输入、业务生效和结果核验。未按下鼠标不证明之前的失焦、滚动或自动保存没有效果 |
| 候选不全 | [唯一性检查](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/crates/bsk-cli/src/cli/recipe/runner.rs#L747) | 模型投影中只剩一个候选不能证明唯一。若宿主可在完整目标范围独立重验，则按现场证据裁决。真正缺少证据时弃权 |

**先看现有代码，避免重复。** [绑定行](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L3802) → [重扫业务键及字段](../../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs#L364) → [滚动后 stillBound](../../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs#L1174) → [表单依赖](../../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs#L1210) 已覆盖重要保护。优先检查 [导航候选](../../../jiuwenswarm/channels/desktop/electron/workbench_nav/act.cjs#L32)、[坐标与滚动路径](../../../jiuwenswarm/channels/desktop/electron/workbench_nav/act.cjs#L204)、[Playwright 动作](../../../jiuwenswarm/channels/desktop/electron/workbench_nav/act.cjs#L319) 是否覆盖相同语义，不能断言所有动作都缺校验。

### 4.2 最小实现建议

1. 在 B2 已有扫描结果和计划中明确本步依赖。稳定事实来自受信定义、受控查询或本次批准对象。用现有条件表达式可表达时复用其比较语义。**分支条件与执行前提用途不同**，前者可筛掉一行，后者失效必须阻止相关动作。没有业务证据时不准模型补“预期值”来降低风险。
2. 定位时锁定本次真实目标，滚动、聚焦、等待对话框或异步准备后，紧靠派发点重验控制权、文档、目标、行键、必要字段与遮挡。在同一 DOM 同步步骤内可检查后立即操作。跨进程鼠标输入仍有时间窗，未能保证一致时停止高风险操作。不要为防漂移开放任意 JS 或降低现有字段校验。
3. 人工接管先复用 [遮罩控制](../../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs#L1896)、[中断检查](../../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs#L724)、[人工恢复](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L2058)。UI 点暂停后服务端和宿主共同拒绝后续派发。旧控制代次的排队动作作废，已发出的仍要结算。恢复时重新检查主体、版本、文件、目标、业务状态、未决账本与剩余授权。接管本身不等于某个 `human.pause` 已完成。
4. 自动检测人工输入仅在受控页面、必要时限内做专项验证。区分自动化输入、真人输入、输入法组合、页面脚本变化和无法归因事件。`isTrusted`、安静若干秒或焦点切换都不足以证明控制权。只保留必要的事件类别、代次与时间，不采集输入内容。[原项目空闲恢复](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/apps/extension/src/cooperation/controller.ts#L666) 不适用于 WorkPal 显式暂停和写入。不得全局监听用户行为。
5. 明确未派发且准备过程不可能产生外部效果，才可在原预算内重新定位。其余按 [原写入恢复契约](../../../.agents/agent-docs/specs/jiuwenswarm/genesis_workbench/S_05_write_effect_recovery.md#L46) 核对。保留已确认成功前缀，不能仅凭执行进度从下一步继续。覆盖点击前后暂停、滚动换行、旧标签回执、失焦已保存、切账号、重复恢复、重启和撤权。

## 5. BS-4 · 录制、人工编排和分页怎样融合

### 5.1 保留“这一步从哪里来”

- **事件可靠投递。** BrowserSkill [待确认队列](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/apps/extension/src/content/record-step-delivery.ts#L11) 用 producerId 和 sequence 串行投递，未获确认不移除。WorkPal [队列和确认](../../../jiuwenswarm/channels/desktop/electron/workbench_recording.cjs#L267)、[宿主接收](../../../jiuwenswarm/channels/desktop/electron/workbench_recording.cjs#L313) 已有 documentId、seq、缺口处理。保留现有协议，补测确认丢失、同序不同内容、换文档重号、暂停末尾输入、迟到 frame。缺口必须保留位置。
- **归并可追溯。** [重定向归并](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/apps/extension/src/lib/recording/trace-reducer-v3.ts#L28) 及 [多对一映射](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/apps/extension/src/lib/recording/trace-reducer-v3.ts#L138) 保留原草稿编号，[状态重映射](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/apps/extension/src/lib/recording/trace-builder-v3.ts#L48) 只发布被引用的状态。WorkPal 需要的是“多个原事件 → 一个候选步骤 → 经修订的稳定步骤”的映射。教学原稿、草稿版本与执行记录分别管理。只读预览可派生就不新增永久表。
- **限制。** [导航归因](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/apps/extension/src/lib/recording/step-buffer.ts#L87) 在没有明确归因时可用时间窗，[目标匹配](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/apps/extension/src/lib/recording/target-matcher.ts#L56) 允许几何与名称启发式，[轨迹](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/apps/extension/src/lib/recording/trace-reducer-v3.ts#L102) 按条件保留填值。这些仅可给出候选。WorkPal 不用时间接近、矩形重合、同名或重定向连续性确定业务对象，不把完整输入、原始 URL、整页快照或请求体存入草稿。影响业务的中间跳转不得折叠消失。

**最小来源关系（拟议，编辑阶段）。** 以不可变来源版本和来源类型确定原序列，原事件引用只在该版本内有意义。每段标明源引用集合、处理结果、产出的候选步骤引用和必要原因。处理结果只能是保留、归并、转换为控制信息、经确认排除、缺口阻断之一。同一原操作只能贡献一次实际派发，辅助等待可引用同一依据但不能再次触发它。未知或缺失来源必须可见。人工新建步骤不要求来源事件。编辑器在预览中显示原片段与结果，提交沿用 [预览、修订](../../../jiuwenswarm/genesis_workbench/automation_flow.py#L1685) 和 [依赖分析](../../../jiuwenswarm/genesis_workbench/automation_dependencies.py#L221)。影响执行的部分必须进入定义、校验和锁，来源提示不增加权限。

### 5.2 第一次看到控件，用来建议等待

BrowserSkill [日志](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/crates/bsk-cli/src/daemon/run_log.rs#L150) 为观察到的引用记录首次出现次序，角色或名称变化会更新判断。[草稿](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/crates/bsk-cli/src/cli/recipe/draft.rs#L143) 遇到比当前片段基线更晚出现的目标时切段，[前段 until](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/crates/bsk-cli/src/cli/recipe/draft.rs#L67) 以新目标为候选。记录中的 wait 没有明确条件时提示人工补齐。[回放准备](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/crates/bsk-cli/src/cli/recipe/runner.rs#L762) 基于当前观察解析该段所需目标。这能减少“上一步还没生效就找下一项”的错误。

**本仓不能直接复制 first_seen。** 人工示范中第一次操作某个控件的时刻，不等于控件第一次出现。工具观察还可能受裁剪、滚动、延迟与过滤影响。只有同一文档、同一业务区、同一可比观察范围且前后均完整，才能将“之前不存在、现在出现”列为较强的等待建议。证据不足时保留手工插入等待。换页、换用户、换表、录制断点和目标歧义均重置基线。无需额外录制整页或定期截图。

### 5.3 从示范“筛选 → 查一行 → 下一页”得到三种候选

| 用户动作 | 预览应问清的含义 | 生成约束 |
|---|---|---|
| 选择月份，点击查询 | 月份是常量还是每次询问，查询是否纯读取 | 放在循环外。当前严格只读流程先由用户准备页面，等待和核对筛选值，不能把查询点击偷偷归为只读 |
| 展开订单，再选择明细 | 明细是弹层、同页区域或新标签，是否只要表内字段 | 初次观察到明细时提示等待。需验证所属订单。若仅取表内字段，经确认转换为行内抽取。详情与返回前提不明则保持待补全 |
| 点击下一页，列表刷新 | 仅处理当前页、采集全部、保留普通点击 | 只圈选行内操作。把来源点击独立显示为控制信息。仅当前页须确认排除。全量读取交给现有采集计划。保留点击不生成循环 |
| 第二页重复查看 | 是否同一表、同一工作模板 | 可做对比样本，不重复编入循环。第二页相同文字不能证明翻页成功，页位置、查询、行键和稳定性按专项 §4 核验 |
| 汇总或提交 | 页面小计、全量汇总或对匹配对象写入 | 去掉翻页可能改变后续页面前提，必须重新审阅。全量汇总只用已核验记录。写入须另建批准清单，不把翻页动作下放给每一行 |

**与原设计保持一致。** 用户只示范一行就能手工圈选，无须真实提交两次。没有完整观察轨迹仍可手工设计。采用专项 §5.3 的显式连续选区、来源点击、共享目标隔离、原子修订和旧端拒绝。没有引入一个“自动循环所有相似动作”的新操作。跨页写入保持关闭。

## 6. BS-5 · 参数化、等待和失败交还

### 6.1 两次验证，中间只做受限绑定

[参数草拟](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/crates/bsk-cli/src/cli/recipe/draft.rs#L134) 将填值与选择转为参数，遇敏感目标会报告错误。[参数检查](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/crates/bsk-cli/src/cli/recipe/model.rs#L1017) 校验输入，[绑定](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/crates/bsk-cli/src/cli/recipe/model.rs#L1039) 对由参数决定名称的控件清除旧风险标注并重判。[测试](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/crates/bsk-cli/src/cli/recipe/model.rs#L1655) 可作为“参数改变了原动作含义”的反例。WorkPal 已有 [输入编译](../../../jiuwenswarm/genesis_workbench/automation_flow.py#L1872)、[比较条件](../../../jiuwenswarm/genesis_workbench/automation_flow.py#L176)、[文件绑定](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L1791)，无需加入自由文本插值。

| 时点 | 要求 |
|---|---|
| 编辑和封版 | 参数引用稳定且类型明确。常量、每次运行输入、每行字段分开。一个控件多次输入是否共用参数由用户确认。控件标签仅建议显示名，不从填值推断默认值。缺键、额外字段、枚举歧义、跨作用域引用在保存前提示 |
| 运行绑定 | 先验证参数和本次文件，再对具体业务对象重新检查操作、权限、风险、选择范围和后置条件。参数只能出现在受支持的值位置。不能控制 op、原始 URL、CSS、权限、风险级别、任意快捷键或提交方式。改变组织、枚举业务值、模板和批准范围均需重新确认 |
| 正式派发 | 执行器按当时页面复核目标和前提。风险只可加严。不能因为模板曾经执行成功，就认定这次输入对应的操作也安全。自动保存按写入处理，不能照搬“输入可逆”的假设 |

**Excel 场景。** 月份为每次输入，订单号和金额绑定本次文件两列，站点状态从行内读出。保留 `dataset.for_each` 与 `runtime_upload` 的既有列绑定及全批预检。业务键映射、金额精度和实际操作对象都要验证。若需对网页全量与文件对账，先分别采集和核对，再生成独立获准清单。拒绝把文件循环嵌进自动翻页循环。BrowserSkill 不提供可直接替换这部分的批次执行机制。

### 6.2 等待分为“已满足”和“本次新发生”

[执行片段](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/crates/bsk-cli/src/cli/recipe/runner.rs#L972) 在动作前保存相关匹配行，[等待](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/crates/bsk-cli/src/cli/recipe/runner.rs#L935) 在同一上下文要求新匹配，切换上下文后按新观察处理。[输出](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/crates/bsk-cli/src/cli/recipe/runner.rs#L1013) 使用正则与匹配集合。思路适合防止旧成功提示被复用。新文本可能来自无关请求，两个对象也可能产生同一字符串，因此不能直接用集合差或正则代替业务证明。

- **状态等待。** 例如“筛选面板已展开”，前提已满足可以立即通过。原有显隐等待保持原语义。不能一律要求发生变化。
- **事件或结果验证。** 点击查询前记录同一操作要验证的查询、来源代次及已有结果。先建立观察，再允许一次触发。相同筛选产生完全相同的列表时，可用关联的完成响应与当前筛选、结果范围一起证明重新读取。文字变化、旧 toast、另一个标签的同接口响应均不够。页面 ID 变化须重新关联。若无独立证据，显示不可验证。
- **写入。** 只能依赖批准业务键的独立后查。若前查已满足则按受信规则认定已存在，不将其归功于当前动作。超时只允许有界读回，不再触发。[业务核验](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L2031) 和 [行账本](../../../jiuwenswarm/genesis_workbench/automation_runner.py#L821) 保持权威。
- **接入位置。** 先把这两类断言放入 B3/B4、分页与自动保存的测试，不改旧 `browser.wait_for` 语义。未来有明确站点需要、现有验证器不能表达时再扩受锁定的后置条件。先做消费者拒绝未知语义，再开放生产端。

## 7. BS-6 · 复用、失败与观察成本

| 原机制与必读源码 | 融入判断 |
|---|---|
| [执行记录](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/crates/bsk-cli/src/cli/recipe.rs#L407)、[连续失败与未结算运行](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/crates/bsk-cli/src/cli/recipe/store.rs#L593)、[同位失败测试](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/crates/bsk-cli/src/cli/recipe/store.rs#L919) | 沿用现有历史。同一资产版本、同一目标语义、同一步骤及同类漂移按独立运行计数，排除用户取消、权限不足、站点暂时不可用和重复请求。向用户提示复核，不自动禁用所有版本，更不能自动更新 |
| [审批摘要](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/crates/bsk-cli/src/cli/recipe/store.rs#L116)、[锁和未决释放](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/crates/bsk-cli/src/cli/recipe/store.rs#L653)、[未决测试](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/crates/bsk-cli/src/cli/recipe/store.rs#L992) | 保留定义锁、批准对象和行账本，不按配方名或会话锁替代业务防重。不能靠知道 run_id 解除未决。先恢复真实行结果，再放行剩余对象。成功一次只证明该次输入，不能自动获得生产权限 |
| [文本差分](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/apps/extension/src/cooperation/text-delta.ts#L224)、[同步与基线](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/crates/bsk-cli/src/cli/step.rs#L625) | 只有重复大观察确有成本时才验证。差分只作为展示或模型输入优化，绑定同一受信基线、文档、可见范围和预算。控件、结构、人工操作、字段或文档改变、截断、历史断档或多 frame 证据不足时丢弃差分。预算允许且有权才重新观察 |
| [重试与交还](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/crates/bsk-cli/src/cli/recipe/runner.rs#L883)、[运行日志错误归类](../../../../ai-coding-refererce/AI办公参考/浏览器自动化与RPA/BrowserSkill/crates/bsk-cli/src/daemon/run_log.rs#L434) | 保留失败位置、未执行后缀和未知效果，不重跑整段。准备动作可能已经改变外部状态，不能把 `press_sent=false` 直接映射成“安全可重试” |

不建设第二份页面快照缓存，不把基线当授权或恢复点。旧观察只可帮助解释决策，不能代替实际派发前核验。若没有实际成本或失败样本，BS-6 不启动开发。

## 8. 如何安排实施与验收

[A5c、A5d 实施与验收记录](../../../.agents/agent-docs/features/F_20270101_1714_workbench-collection-feedback.md)已完成。按 [BS-1、BS-2 局部详设](../../../.agents/agent-docs/designs/active/D-20270101-2025-workbench-dom-table-evidence/design.md) 收紧 §3 的展示与交付边界。部门等共享列仍可在源页面与内部展示样例展开，缺少明确用途证明时不输出为机器明细。BS-2a 已实施，分页与共享列的实际保护见[BS-1、BS-2b 实施记录](../../../.agents/agent-docs/features/F_20270101_2126_workbench-dom-table-evidence.md)。项目后续顺序以总体路线 §10.2 为准。

| 先后关系 | 核心用例与验收结果 |
|---|---|
| BS-2a 行身份 → BS-1 计数与 BS-2b 共享值 | 复用 [Chromium 采集](../../../tests/electron/workbench_collection_integration.cjs#L231)、[现有 JSP 正例](../../../tests/electron/target_mcp_wrapper_policy.test.cjs#L641)、[宿主分页](../../../tests/electron/workbench_universal_pagination.test.cjs#L751)。将 §3 反例固化，核对采集、元信息、断点、历史、交付。表尾不污染数量，共享金额不变成两笔，正常维度展示不倒退。新增现状反例单独记录，不把 BS 全部设为 V07～V10 新前置 |
| B2 与 C 安全批次 | 同一 DOM 改绑订单、目标滚动后被覆盖、父对话框变化、页面接管、旧实例晚到。对错误目标零派发。未知效果零补发。区分 v2.1 和导航两个入口，分别实测 |
| B3/B4、C5～C7 | 旧结果已出现、相同结果真实刷新、另一标签同时完成、页面有无关时钟、同名控件、录制停顿、缺事件、页面跳转、归并撤销。等待不接受错误关联。点击来源可追溯且不会执行两次 |
| 单页复用与经验转草稿 | 严格只读走草稿预演及用户明确执行，提案仍零派发。绑定两组参数逐键对照。日志截断、敏感值、缺目标及未决效果禁止自动发布。录制、手工、获准探索共用同一修订校验 |
| 后置专项 | 真实站点验证接管归因、复杂表格扩展和模型输入优化。比较误停、漏停、扫描次数、峰值内存、字节和取消释放时间，无收益不扩大范围 |

**兼容与回退。** 不改已发布定义的等待和权限含义。展示型来源提示可独立关闭。若新增字段影响数据解释、执行或恢复，需先确认跨端版本和旧端拒绝规则。停用增强功能后，证据不足的来源保持受限，不能退回错误总量、重复金额或不受控重放。UI 与错误文案按仓库规则同步中英文。

**复核结论。** 用三条链交叉检查了上述建议。英文页脚经读取、分页、断点和交付时不得改变可信分母。归并、分页点击移出和换参数之后，原始步骤与实际对象必须能重新对应。人工接管或断线后，已派发未决的行业务记录优先于流程进度。已运行的证据限于 §3 的隔离实验。未运行 BrowserSkill 扩展、daemon 或 Rust 回放，未执行真实登录、跨进程争用、生产写入、完整报告链和全仓回归。涉及这些环节的内容是源码判断与验收要求。
