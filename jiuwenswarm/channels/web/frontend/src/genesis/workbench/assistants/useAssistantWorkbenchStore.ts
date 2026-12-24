/**
 * Isolated Zustand store for the P6 App Assistant Assembly Workbench.
 * Intentionally decoupled from useWorkbenchStore.ts to avoid bloating it or conflicting with P5.
 */

import { create } from 'zustand';
import {
  AssistantApiError,
  createAssistantApi,
  deleteAssistantApi,
  fetchAssistantDetail,
  fetchAssistantsList,
  fetchPartsCatalog,
  fetchRevisionDiffApi,
  freezeAssistantRevisionApi,
  rollbackAssistantRevisionApi,
  runAssistantTestsApi,
  saveAssistantDraftApi,
  saveAssistantTestsApi,
} from './assistantsApi';
import type { AssistantFilterKey } from './assistantUxHelpers';
import type {
  AssemblyBody,
  AssistantDetailPayload,
  AssistantOrigin,
  AssistantSummary,
  AssistantTestSuite,
  AssistantTestTarget,
  AssistantWorkbenchTab,
  DerivedDeclaration,
  EffectiveCapabilityPolicy,
  LocalSlotBinding,
  LocalTargetBinding,
  PartsCatalogPayload,
  RevisionDiffPayload,
} from './types';

interface AssistantWorkbenchState {
  loadingList: boolean;
  loadingDetail: boolean;
  saving: boolean;
  runningTests: boolean;
  error: string | null;
  errorCode: string | null;
  conflictDetected: boolean;

  assistants: AssistantSummary[];
  policy: EffectiveCapabilityPolicy | null;
  partsCatalog: PartsCatalogPayload | null;

  selectedKey: string | null;
  detail: AssistantDetailPayload | null;
  previousDerived: DerivedDeclaration | null;
  activeTab: AssistantWorkbenchTab;
  testTarget: AssistantTestTarget;
  filter: AssistantFilterKey;
  searchQuery: string;
  diffPayload: RevisionDiffPayload | null;

  loadInitial: () => Promise<void>;
  refreshList: () => Promise<void>;
  selectAssistant: (packageKey: string, target?: AssistantTestTarget) => Promise<void>;
  setActiveTab: (tab: AssistantWorkbenchTab) => void;
  setTestTarget: (target: AssistantTestTarget) => Promise<void>;
  setFilter: (filter: AssistantFilterKey) => void;
  setSearchQuery: (query: string) => void;
  clearError: () => void;

  createAssistant: (payload: {
    origin: AssistantOrigin;
    draft_body: AssemblyBody;
    local_target_bindings: LocalTargetBinding[];
    local_slot_bindings: LocalSlotBinding[];
    initial_freeze_note?: string;
  }) => Promise<AssistantDetailPayload>;
  saveDraft: (payload: {
    draft_body: AssemblyBody;
    local_target_bindings: LocalTargetBinding[];
    local_slot_bindings: LocalSlotBinding[];
  }) => Promise<AssistantDetailPayload | null>;
  freezeRevision: (note: string) => Promise<AssistantDetailPayload | null>;
  loadDiff: (fromRev: number, toRev: number) => Promise<RevisionDiffPayload | null>;
  rollbackToRevision: (targetRev: number) => Promise<AssistantDetailPayload | null>;
  saveTests: (suite: AssistantTestSuite) => Promise<AssistantDetailPayload | null>;
  runTests: (revisionNo?: number) => Promise<AssistantDetailPayload | null>;
  deleteAssistant: (packageKey: string) => Promise<boolean>;
}

function extractError(err: unknown): { message: string; code: string | null; conflict: boolean } {
  if (err instanceof AssistantApiError) {
    return {
      message: err.message,
      code: err.code,
      conflict: err.status === 409,
    };
  }
  return {
    message: err instanceof Error ? err.message : 'Unexpected error',
    code: null,
    conflict: false,
  };
}

export const useAssistantWorkbenchStore = create<AssistantWorkbenchState>((set, get) => ({
  loadingList: false,
  loadingDetail: false,
  saving: false,
  runningTests: false,
  error: null,
  errorCode: null,
  conflictDetected: false,

  assistants: [],
  policy: null,
  partsCatalog: null,

  selectedKey: null,
  detail: null,
  previousDerived: null,
  activeTab: 'assemble',
  testTarget: 'local_fixture',
  filter: 'all',
  searchQuery: '',
  diffPayload: null,

  clearError: () => set({ error: null, errorCode: null, conflictDetected: false }),
  setActiveTab: (tab) => set({ activeTab: tab }),
  setFilter: (filter) => set({ filter }),
  setSearchQuery: (searchQuery) => set({ searchQuery }),

  loadInitial: async () => {
    set({ loadingList: true, error: null, errorCode: null, conflictDetected: false });
    try {
      const [listRes, partsRes] = await Promise.all([fetchAssistantsList(), fetchPartsCatalog()]);
      const prevSelected = get().selectedKey;
      const nextSelected =
        prevSelected && listRes.assistants.some((a) => a.package_key === prevSelected)
          ? prevSelected
          : listRes.assistants[0]?.package_key ?? null;
      set({
        assistants: listRes.assistants,
        policy: listRes.policy,
        partsCatalog: partsRes,
        selectedKey: nextSelected,
        loadingList: false,
      });
      if (nextSelected) {
        await get().selectAssistant(nextSelected);
      } else {
        set({ detail: null, previousDerived: null, diffPayload: null });
      }
    } catch (err) {
      const info = extractError(err);
      set({ loadingList: false, error: info.message, errorCode: info.code, conflictDetected: info.conflict });
    }
  },

  refreshList: async () => {
    try {
      const listRes = await fetchAssistantsList();
      set({ assistants: listRes.assistants, policy: listRes.policy });
    } catch (err) {
      const info = extractError(err);
      set({ error: info.message, errorCode: info.code, conflictDetected: info.conflict });
    }
  },

  selectAssistant: async (packageKey, target) => {
    const resolvedTarget = target ?? get().testTarget;
    set({
      selectedKey: packageKey,
      loadingDetail: true,
      diffPayload: null,
      error: null,
      errorCode: null,
      conflictDetected: false,
    });
    try {
      const detail = await fetchAssistantDetail(packageKey, resolvedTarget);
      set({
        detail,
        previousDerived: detail.draft_derived,
        testTarget: resolvedTarget,
        loadingDetail: false,
      });
    } catch (err) {
      const info = extractError(err);
      set({ loadingDetail: false, error: info.message, errorCode: info.code, conflictDetected: info.conflict });
    }
  },

  setTestTarget: async (target) => {
    set({ testTarget: target });
    const key = get().selectedKey;
    if (key) {
      await get().selectAssistant(key, target);
    }
  },

  createAssistant: async (payload) => {
    set({ saving: true, error: null, errorCode: null, conflictDetected: false });
    try {
      const detail = await createAssistantApi(payload);
      await get().refreshList();
      set({
        selectedKey: detail.workspace.package_key,
        detail,
        previousDerived: detail.draft_derived,
        activeTab: 'assemble',
        saving: false,
      });
      return detail;
    } catch (err) {
      const info = extractError(err);
      set({ saving: false, error: info.message, errorCode: info.code, conflictDetected: info.conflict });
      throw err;
    }
  },

  saveDraft: async ({ draft_body, local_target_bindings, local_slot_bindings }) => {
    const current = get().detail;
    if (!current) return null;
    set({ saving: true, error: null, errorCode: null, conflictDetected: false });
    try {
      const prevDerived = current.draft_derived;
      const updated = await saveAssistantDraftApi(current.workspace.package_key, {
        expected_edit_version: current.workspace.edit_version,
        draft_body,
        local_target_bindings,
        local_slot_bindings,
      });
      set({ detail: updated, previousDerived: prevDerived, saving: false });
      await get().refreshList();
      return updated;
    } catch (err) {
      const info = extractError(err);
      set({ saving: false, error: info.message, errorCode: info.code, conflictDetected: info.conflict });
      return null;
    }
  },

  freezeRevision: async (note) => {
    const current = get().detail;
    if (!current) return null;
    set({ saving: true, error: null, errorCode: null, conflictDetected: false });
    try {
      const updated = await freezeAssistantRevisionApi(current.workspace.package_key, {
        expected_edit_version: current.workspace.edit_version,
        note,
      });
      set({ detail: updated, previousDerived: updated.draft_derived, saving: false });
      await get().refreshList();
      return updated;
    } catch (err) {
      const info = extractError(err);
      set({ saving: false, error: info.message, errorCode: info.code, conflictDetected: info.conflict });
      return null;
    }
  },

  loadDiff: async (fromRev, toRev) => {
    const current = get().detail;
    if (!current) return null;
    try {
      const diff = await fetchRevisionDiffApi(current.workspace.package_key, fromRev, toRev);
      set({ diffPayload: diff });
      return diff;
    } catch (err) {
      const info = extractError(err);
      set({ error: info.message, errorCode: info.code, conflictDetected: info.conflict });
      return null;
    }
  },

  rollbackToRevision: async (targetRev) => {
    const current = get().detail;
    if (!current) return null;
    set({ saving: true, error: null, errorCode: null, conflictDetected: false });
    try {
      const updated = await rollbackAssistantRevisionApi(current.workspace.package_key, {
        target_revision_no: targetRev,
        expected_edit_version: current.workspace.edit_version,
      });
      set({ detail: updated, previousDerived: current.draft_derived, saving: false });
      await get().refreshList();
      return updated;
    } catch (err) {
      const info = extractError(err);
      set({ saving: false, error: info.message, errorCode: info.code, conflictDetected: info.conflict });
      return null;
    }
  },

  saveTests: async (suite) => {
    const current = get().detail;
    if (!current) return null;
    set({ saving: true, error: null, errorCode: null, conflictDetected: false });
    try {
      const updated = await saveAssistantTestsApi(current.workspace.package_key, suite);
      set({ detail: updated, saving: false });
      return updated;
    } catch (err) {
      const info = extractError(err);
      set({ saving: false, error: info.message, errorCode: info.code, conflictDetected: info.conflict });
      return null;
    }
  },

  runTests: async (revisionNo) => {
    const current = get().detail;
    if (!current) return null;
    set({ runningTests: true, error: null, errorCode: null, conflictDetected: false });
    try {
      const updated = await runAssistantTestsApi(current.workspace.package_key, {
        revision_no: revisionNo,
        test_target: get().testTarget,
      });
      set({ detail: updated, runningTests: false });
      await get().refreshList();
      return updated;
    } catch (err) {
      const info = extractError(err);
      set({ runningTests: false, error: info.message, errorCode: info.code, conflictDetected: info.conflict });
      return null;
    }
  },

  deleteAssistant: async (packageKey) => {
    const current = get().detail;
    if (!current || current.workspace.package_key !== packageKey) return false;
    set({ saving: true, error: null, errorCode: null, conflictDetected: false });
    try {
      await deleteAssistantApi(packageKey, current.workspace.edit_version);
      set({ saving: false, detail: null, selectedKey: null, diffPayload: null });
      await get().loadInitial();
      return true;
    } catch (err) {
      const info = extractError(err);
      set({ saving: false, error: info.message, errorCode: info.code, conflictDetected: info.conflict });
      return false;
    }
  },
}));
