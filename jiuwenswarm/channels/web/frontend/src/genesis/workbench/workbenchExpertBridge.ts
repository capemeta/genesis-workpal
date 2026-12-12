/**
 * Decoupled bridge connecting Genesis Personal Workbench with Capability Hub's
 * full AgentEditor (create/edit expert or expert group) + seamless return loop.
 */

import type { AgentDraft, SkillOption } from '../../features/agentManagement';
import type { WorkbenchApp } from './types';

export const DEFAULT_WORKBENCH_BROWSER_SKILL_ID = 'workbench-browser-automation';
export const DEFAULT_WORKBENCH_OFFICE_SKILL_ID = 'workswarm-builtin';

export interface WorkbenchExpertLaunchRequest {
  requestId: number;
  mode: 'create' | 'edit';
  /** Package directory id when mode === 'edit' (without 'expert:' prefix). */
  editPkgId?: string;
  returnTabId: string;
  app: WorkbenchApp | null;
  currentTabUrl: string;
  initialSkillSlug?: string | null;
  /** Compiled/recorded skill slugs associated with the current workbench app. */
  appSkillSlugs: string[];
  /** Declarative default skill IDs loaded from default_workbench_agent.yaml. */
  defaultSkillIds?: string[];
  bindAsDefault: boolean;
}

export interface WorkbenchExpertLaunchCompletion {
  ctx: WorkbenchExpertLaunchRequest;
  cancelled?: boolean;
  savedAgentId?: string;
  bindAsDefault?: boolean;
}

type WorkbenchExpertLauncher = (req: WorkbenchExpertLaunchRequest) => void;
type WorkbenchExpertReturnHandler = (result: WorkbenchExpertLaunchCompletion) => void | Promise<void>;

let nextLaunchId = 1;
let launcherHandler: WorkbenchExpertLauncher | null = null;
let returnHandler: WorkbenchExpertReturnHandler | null = null;

export function extractOriginSafe(rawUrl: string): string {
  try {
    const parsed = new URL(rawUrl);
    if (parsed.protocol === 'http:' || parsed.protocol === 'https:') {
      return `${parsed.protocol}//${parsed.host}`.toLowerCase();
    }
  } catch {
    // Ignore malformed URLs.
  }
  return '';
}

export function registerWorkbenchExpertLauncher(handler: WorkbenchExpertLauncher): () => void {
  launcherHandler = handler;
  return () => {
    if (launcherHandler === handler) launcherHandler = null;
  };
}

export function registerWorkbenchExpertReturnHandler(handler: WorkbenchExpertReturnHandler): () => void {
  returnHandler = handler;
  return () => {
    if (returnHandler === handler) returnHandler = null;
  };
}

export function launchCapabilityHubForWorkbenchExpert(
  input: Omit<WorkbenchExpertLaunchRequest, 'requestId'>,
): boolean {
  if (!launcherHandler) return false;
  const req: WorkbenchExpertLaunchRequest = {
    ...input,
    requestId: nextLaunchId++,
  };
  launcherHandler(req);
  return true;
}

export async function completeWorkbenchExpertLaunch(
  result: WorkbenchExpertLaunchCompletion,
): Promise<void> {
  if (returnHandler) {
    await returnHandler(result);
  }
}

/**
 * Compute sensible, guaranteed-installed, user-removable default skill IDs
 * when creating a dedicated Workbench expert in Capability Hub.
 */
export function resolveDefaultWorkbenchSkillRefs(
  skillOptions: SkillOption[],
  req: WorkbenchExpertLaunchRequest,
): string[] {
  const installedIds = new Set(
    skillOptions
      .filter((skill) => skill.installed === true && skill.enabled !== false)
      .map((skill) => skill.id),
  );
  if (installedIds.size === 0) return [];

  const orderedCandidates: string[] = [];
  if (req.initialSkillSlug) {
    orderedCandidates.push(req.initialSkillSlug);
  }
  orderedCandidates.push(DEFAULT_WORKBENCH_BROWSER_SKILL_ID);
  for (const slug of req.appSkillSlugs.slice(0, 3)) {
    if (slug) orderedCandidates.push(slug);
  }
  const declarativeDefaults =
    Array.isArray(req.defaultSkillIds) && req.defaultSkillIds.length > 0
      ? req.defaultSkillIds
      : [DEFAULT_WORKBENCH_OFFICE_SKILL_ID];
  for (const id of declarativeDefaults) {
    if (id) orderedCandidates.push(id);
  }

  const selected: string[] = [];
  for (const id of orderedCandidates) {
    if (installedIds.has(id) && !selected.includes(id)) {
      selected.push(id);
    }
  }
  return selected;
}

/**
 * Build an initial Capability Hub AgentDraft pre-populated with Workbench context.
 */
export function buildWorkbenchExpertInitialDraft(
  req: WorkbenchExpertLaunchRequest,
  skillOptions: SkillOption[],
): AgentDraft {
  const appName = req.app?.name || '业务系统';
  const origin = extractOriginSafe(req.currentTabUrl || req.app?.url || '');
  const boundAppIds = req.app ? [req.app.app_id] : [];
  const allowedOrigins = origin ? [origin] : [];

  return {
    id: '',
    name: `${appName}专属助手`,
    description: `面向「${appName}」的专属业务协同专家，支持页面理解、精准取数、表单预填与高危动作人工确认。`,
    persona: [
      `你是「${appName}」的专属业务协同专家。`,
      '',
      '## 核心职责',
      `1. 协助用户在「${appName}」中完成跨页面信息检索、精准统计汇总、合规风险核查与规范表单填报。`,
      '2. 统计类任务优先通过只读接口分页抓数并做确定性汇总，避免遗漏与估算。',
      '3. 涉及表单写入时严格核对业务口径与附件来源，密码及敏感口令字段零读取。',
      '4. 遇到提交、审批通过、付款、发布或删除等高危不可逆操作时，必须暂停交由人工复核确认。',
    ].join('\n'),
    tagIds: [],
    customTags: ['应用中心专属'],
    skillRefs: resolveDefaultWorkbenchSkillRefs(skillOptions, req),
    mcpRefs: [],
    suggestedPrompts: [],
    useExternalHarness: false,
    externalHarnessProvider: 'claudecode',
    workbenchAutomation: {
      boundAppIds,
      allowedOrigins,
      defaultExecMode: 'guided_auto',
    },
  };
}
