import { create } from 'zustand';
import type { GenesisAuthErrorInfo } from '../auth/genesisAuthApi';
import { notifyGenesisAuthStale } from '../auth/genesisAuthEvents';
import { notifyGovernanceRefreshNeeded } from '../governance/governanceStatus';
import {
  fetchGenesisModelCatalog,
  refreshGenesisQuotaOnly,
  syncGenesisModelCatalog,
  type GenesisEnterpriseModel,
  type GenesisQuotaSummary,
} from './genesisModelsApi';

export const GENESIS_MODELS_SYNCED_EVENT = 'genesis:models-synced';

export interface GenesisQuotaErrorNotice {
  message: string;
  occurredAt: number;
}

export type GenesisUsageDialogTab = 'overview' | 'requests';

interface GenesisModelsStoreState {
  initialized: boolean;
  loading: boolean;
  syncing: boolean;
  quotaRefreshing: boolean;
  quotaRefreshedAt: number | null;
  lastQuotaError: GenesisQuotaErrorNotice | null;
  usageDialogOpen: boolean;
  usageDialogTab: GenesisUsageDialogTab;
  gatewayReady: boolean;
  tenantName: string;
  models: GenesisEnterpriseModel[];
  quota: GenesisQuotaSummary | null;
  syncedAt: number | null;
  error: GenesisAuthErrorInfo | null;

  fetchCatalog: () => Promise<void>;
  syncCatalog: () => Promise<void>;
  refreshQuota: (options?: { force?: boolean; minIntervalMs?: number }) => Promise<void>;
  reportQuotaExceeded: (message: string) => void;
  clearQuotaExceeded: () => void;
  openUsageDialog: (tab?: GenesisUsageDialogTab) => void;
  setUsageDialogTab: (tab: GenesisUsageDialogTab) => void;
  closeUsageDialog: () => void;
  clear: () => void;
}

function emitModelsSynced(): void {
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new CustomEvent(GENESIS_MODELS_SYNCED_EVENT));
  }
}

let catalogGeneration = 0;

export const useGenesisModelsStore = create<GenesisModelsStoreState>((set, get) => ({
  initialized: false,
  loading: false,
  syncing: false,
  quotaRefreshing: false,
  quotaRefreshedAt: null,
  lastQuotaError: null,
  usageDialogOpen: false,
  usageDialogTab: 'overview',
  gatewayReady: false,
  tenantName: '',
  models: [],
  quota: null,
  syncedAt: null,
  error: null,

  fetchCatalog: async () => {
    const generation = catalogGeneration;
    const prevIds = get().models.map((m) => m.id).join(',');
    set({ loading: true });
    const res = await fetchGenesisModelCatalog();
    if (generation !== catalogGeneration) return;
    const nextIds = res.models.map((m) => m.id).join(',');
    set({
      initialized: true,
      loading: false,
      gatewayReady: res.gateway_ready,
      tenantName: res.tenant_name,
      models: res.models,
      quota: res.quota,
      quotaRefreshedAt: res.quota ? Date.now() : get().quotaRefreshedAt,
      syncedAt: res.synced_at,
      error: res.error,
    });
    if (res.error?.code === 'SESSION_EXPIRED') {
      notifyGenesisAuthStale();
    } else if (res.error?.code === 'GOVERNANCE_NOT_READY') {
      notifyGovernanceRefreshNeeded();
    }
    if (prevIds !== nextIds) {
      emitModelsSynced();
    }
  },

  syncCatalog: async () => {
    const generation = catalogGeneration;
    set({ syncing: true });
    const res = await syncGenesisModelCatalog();
    if (generation !== catalogGeneration) return;
    set({
      initialized: true,
      syncing: false,
      gatewayReady: res.gateway_ready,
      tenantName: res.tenant_name,
      models: res.models,
      quota: res.quota,
      quotaRefreshedAt: res.quota ? Date.now() : get().quotaRefreshedAt,
      syncedAt: res.synced_at,
      error: res.error,
    });
    if (res.error?.code === 'SESSION_EXPIRED') {
      notifyGenesisAuthStale();
    } else if (res.error?.code === 'GOVERNANCE_NOT_READY') {
      notifyGovernanceRefreshNeeded();
    }
    emitModelsSynced();
  },

  refreshQuota: async (options) => {
    const state = get();
    const force = Boolean(options?.force);
    const minIntervalMs = options?.minIntervalMs ?? 3_000;
    if (state.quotaRefreshing) return;
    const now = Date.now();
    if (!force && state.quotaRefreshedAt != null && now - state.quotaRefreshedAt < minIntervalMs) {
      return;
    }
    const generation = catalogGeneration;
    set({ quotaRefreshing: true });
    const res = await refreshGenesisQuotaOnly();
    if (generation !== catalogGeneration) return;
    set((prev) => ({
      quotaRefreshing: false,
      quotaRefreshedAt: Date.now(),
      quota: res.quota ?? prev.quota,
    }));
  },

  reportQuotaExceeded: (message) => {
    set({
      lastQuotaError: {
        message: message.trim() || '当前周期企业模型额度已达上限',
        occurredAt: Date.now(),
      },
    });
  },

  clearQuotaExceeded: () => {
    set({ lastQuotaError: null });
  },

  openUsageDialog: (tab = 'overview') => {
    set({ usageDialogOpen: true, usageDialogTab: tab });
  },

  setUsageDialogTab: (tab) => {
    set({ usageDialogTab: tab });
  },

  closeUsageDialog: () => {
    set({ usageDialogOpen: false });
  },

  clear: () => {
    catalogGeneration += 1;
    const hadModels = get().models.length > 0;
    set({
      initialized: false,
      loading: false,
      syncing: false,
      quotaRefreshing: false,
      quotaRefreshedAt: null,
      lastQuotaError: null,
      usageDialogOpen: false,
      usageDialogTab: 'overview',
      gatewayReady: false,
      tenantName: '',
      models: [],
      quota: null,
      syncedAt: null,
      error: null,
    });
    if (hadModels) {
      emitModelsSynced();
    }
  },
}));
