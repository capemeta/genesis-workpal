import { create } from 'zustand';
import type { GenesisAuthErrorInfo } from '../auth/genesisAuthApi';
import { notifyGenesisAuthStale } from '../auth/genesisAuthEvents';
import { notifyGovernanceRefreshNeeded } from '../governance/governanceStatus';
import {
  fetchGenesisModelCatalog,
  syncGenesisModelCatalog,
  type GenesisEnterpriseModel,
  type GenesisQuotaSummary,
} from './genesisModelsApi';

export const GENESIS_MODELS_SYNCED_EVENT = 'genesis:models-synced';

interface GenesisModelsStoreState {
  initialized: boolean;
  loading: boolean;
  syncing: boolean;
  gatewayReady: boolean;
  tenantName: string;
  models: GenesisEnterpriseModel[];
  quota: GenesisQuotaSummary | null;
  syncedAt: number | null;
  error: GenesisAuthErrorInfo | null;

  fetchCatalog: () => Promise<void>;
  syncCatalog: () => Promise<void>;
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

  clear: () => {
    catalogGeneration += 1;
    const hadModels = get().models.length > 0;
    set({
      initialized: false,
      loading: false,
      syncing: false,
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
