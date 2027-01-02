/**
 * Typed custom event bridge linking Capability Hub (#workflows, #assistants) and Workbench (#appMarket).
 *
 * Uses a single-consumer pending-intent slot alongside CustomEvent dispatch so freshly mounted
 * target views (mounted on the next React render after activeNav switches) never drop payloads.
 */

import type { ProposalStudioTarget } from './workbenchApi';

export const OPEN_ASSISTANTS_WORKBENCH_EVENT = 'workpal:open-assistants-workbench';
export const OPEN_WORKFLOWS_STUDIO_EVENT = 'workpal:open-workflows-studio';
export const OPEN_WORKBENCH_APP_EVENT = 'workpal:open-workbench-app';
export const WORKBENCH_DRAWER_INTENT_EVENT = 'workpal:workbench-drawer-intent';

export interface OpenAssistantsWorkbenchDetail {
  packageKey?: string;
  tab?: 'assemble' | 'test' | 'versions' | 'distribute';
}

export interface OpenWorkflowsStudioDetail {
  proposalTarget?: ProposalStudioTarget;
  appId?: string;
  taskId?: string;
}

export interface OpenWorkbenchAppDetail {
  appId?: string;
  agentId?: string;
  drawerIntent?: 'chat' | 'tasks' | 'teach' | 'pick';
}

let pendingAssistantsIntent: OpenAssistantsWorkbenchDetail | null = null;
let pendingWorkflowsIntent: OpenWorkflowsStudioDetail | null = null;
let pendingWorkbenchIntent: OpenWorkbenchAppDetail | null = null;

export function consumePendingAssistantsIntent(): OpenAssistantsWorkbenchDetail | null {
  const next = pendingAssistantsIntent;
  pendingAssistantsIntent = null;
  return next;
}

export function consumePendingWorkflowsIntent(): OpenWorkflowsStudioDetail | null {
  const next = pendingWorkflowsIntent;
  pendingWorkflowsIntent = null;
  return next;
}

export function consumePendingWorkbenchIntent(appId?: string | null): OpenWorkbenchAppDetail | null {
  if (!pendingWorkbenchIntent) return null;
  if (pendingWorkbenchIntent.appId && appId && pendingWorkbenchIntent.appId !== appId) {
    return null;
  }
  const next = pendingWorkbenchIntent;
  pendingWorkbenchIntent = null;
  return next;
}

export function dispatchOpenAssistantsWorkbench(detail?: OpenAssistantsWorkbenchDetail): void {
  pendingAssistantsIntent = detail ? { ...detail } : null;
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new CustomEvent<OpenAssistantsWorkbenchDetail>(OPEN_ASSISTANTS_WORKBENCH_EVENT, { detail }));
  }
}

export function dispatchOpenWorkflowsStudio(detail?: OpenWorkflowsStudioDetail): void {
  pendingWorkflowsIntent = detail ? { ...detail } : null;
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new CustomEvent<OpenWorkflowsStudioDetail>(OPEN_WORKFLOWS_STUDIO_EVENT, { detail }));
  }
}

export function dispatchOpenWorkbenchApp(detail?: OpenWorkbenchAppDetail): void {
  pendingWorkbenchIntent = detail?.drawerIntent ? { ...detail } : null;
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new CustomEvent<OpenWorkbenchAppDetail>(OPEN_WORKBENCH_APP_EVENT, { detail }));
  }
}
