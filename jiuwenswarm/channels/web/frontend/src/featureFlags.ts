/**
 * 前端功能开关（集中管理，便于按构建裁剪 UI）
 */
export const FEATURE_APP_UPDATER_UI = true;

/**
 * 个人上下文（主动上下文）UI 开关。
 * 上下文图谱 + 上下文内容 + 上下文设置三个面板的统一可插拔门控；
 * false 时从侧边栏与主区移除全部个人上下文入口。
 */
export const FEATURE_PERSONAL_CONTEXT_UI = true;

/**
 * 上游华为免费模型活动入口开关。
 * false 时隐藏华为账号免费模型横幅与登录引导，由启元 AI 账号与企业模型入口替代。
 */
export const FEATURE_UPSTREAM_FREE_MODELS = false;

/**
 * 能力中心「应用助理」组装工作台入口开关。
 * false 时隐藏能力中心顶部「应用助理」标签及相关直达入口，保留已有实现以便验证完成后重新开启。
 */
export const FEATURE_APP_ASSISTANTS_UI = false;

/**
 * 应用中心右侧助理下拉框中的通用分组开关（能力中心 · 专家 / 能力中心 · 专家团 / 数字员工）。
 * false 时下拉框不再展示这三个分组，保留内置默认通用 AI 助手。
 */
export const FEATURE_WORKBENCH_GENERAL_AGENT_GROUPS = false;
