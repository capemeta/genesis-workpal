import { create } from 'zustand';
import { notifyGenesisAuthStale } from '../auth/genesisAuthEvents';
import {
  fetchGenesisInstalledSkillsStatus,
  fetchGenesisSkillsCatalog,
  installGenesisOrgSkill,
  verifyGenesisInstalledSkills,
  type GenesisInstallSkillResponse,
  type GenesisInstalledSkillStatus,
  type GenesisOrgSkillItem,
  type GenesisSkillErrorInfo,
} from './genesisSkillsApi';

interface GenesisSkillsStoreState {
  initialized: boolean;
  loading: boolean;
  verifying: boolean;
  installingKey: string | null;
  distributionEnabled: boolean;
  orgId: string;
  orgName: string;
  items: GenesisOrgSkillItem[];
  total: number;
  syncedAt: number | null;
  error: GenesisSkillErrorInfo | null;
  installedStatus: Record<string, GenesisInstalledSkillStatus>;
  verifiedAt: number | null;

  fetchCatalog: (options?: { keyword?: string; forceRefresh?: boolean }) => Promise<void>;
  fetchInstalledStatus: () => Promise<void>;
  verifyInstalled: () => Promise<void>;
  installSkill: (resourceId: string, versionId: string) => Promise<GenesisInstallSkillResponse>;
  clear: () => void;
}

let catalogSeq = 0;

export const useGenesisSkillsStore = create<GenesisSkillsStoreState>((set, get) => ({
  initialized: false,
  loading: false,
  verifying: false,
  installingKey: null,
  distributionEnabled: true,
  orgId: '',
  orgName: '',
  items: [],
  total: 0,
  syncedAt: null,
  error: null,
  installedStatus: {},
  verifiedAt: null,

  fetchCatalog: async (options) => {
    const seq = ++catalogSeq;
    set({ loading: true });
    const res = await fetchGenesisSkillsCatalog({
      keyword: options?.keyword,
      forceRefresh: options?.forceRefresh,
    });
    if (seq !== catalogSeq) return;
    set({
      initialized: true,
      loading: false,
      distributionEnabled: res.distribution_enabled,
      orgId: res.org_id,
      orgName: res.org_name,
      items: res.items,
      total: res.total,
      syncedAt: res.synced_at,
      error: res.error,
    });
    if (res.error?.code === 'SESSION_EXPIRED') {
      notifyGenesisAuthStale();
    }
  },

  fetchInstalledStatus: async () => {
    const res = await fetchGenesisInstalledSkillsStatus();
    set({
      installedStatus: res.skills,
      verifiedAt: res.verified_at,
    });
  },

  verifyInstalled: async () => {
    set({ verifying: true });
    try {
      const res = await verifyGenesisInstalledSkills();
      set({
        verifying: false,
        installedStatus: res.skills,
        verifiedAt: res.verified_at,
      });
    } catch {
      set({ verifying: false });
      await get().fetchInstalledStatus();
    }
  },

  installSkill: async (resourceId, versionId) => {
    const key = `${resourceId}:${versionId}`;
    set({ installingKey: key });
    try {
      const result = await installGenesisOrgSkill(resourceId, versionId);
      await Promise.all([
        get().fetchCatalog({ forceRefresh: false }),
        get().fetchInstalledStatus(),
      ]);
      return result;
    } finally {
      set({ installingKey: null });
    }
  },

  clear: () => {
    catalogSeq += 1;
    set({
      initialized: false,
      loading: false,
      verifying: false,
      installingKey: null,
      distributionEnabled: true,
      orgId: '',
      orgName: '',
      items: [],
      total: 0,
      syncedAt: null,
      error: null,
      installedStatus: {},
      verifiedAt: null,
    });
  },
}));
