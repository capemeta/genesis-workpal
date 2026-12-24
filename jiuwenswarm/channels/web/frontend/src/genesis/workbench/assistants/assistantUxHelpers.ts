/**
 * Pure presentation, filtering, readiness, and risk-delta helpers for the App Assistant Workbench.
 * Tested directly in Node via esbuild without DOM dependencies.
 */

import type {
  AssemblyBody,
  AssistantDetailPayload,
  AssistantSummary,
  DerivedDeclaration,
  LocalizedText,
  PartsCatalogApp,
  PartsCatalogExpert,
  ShareReceivedItem,
} from './types';

export type AssistantFilterKey = 'all' | 'mine' | 'general' | 'dev';

export interface ReadinessCheckItem {
  id: string;
  status: 'pass' | 'warn' | 'blocked';
  labelKey: string;
  detailKey: string;
}

export interface RiskDeltaNotice {
  ceilingIncreased: boolean;
  newEgressTags: string[];
  shareLockedByRisk: boolean;
}

export function resolveLocalized(text: LocalizedText | string | undefined, language: string): string {
  if (!text) return '';
  if (typeof text === 'string') return text;
  const preferEn = language.toLowerCase().startsWith('en');
  if (preferEn && text.en && text.en.trim()) return text.en.trim();
  return (text.zh || text.en || '').trim();
}

export function sanitizeKebabKey(raw: string, fallback = 'my-assistant'): string {
  const lowered = raw
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9-]+/g, '-')
    .replace(/-+/g, '-')
    .replace(/^-+|-+$/g, '');
  if (lowered.length >= 3) {
    return lowered.slice(0, 64).replace(/-+$/g, '') || fallback;
  }
  return fallback;
}

export function isOwnLocalAppAssistant(summary: Pick<AssistantSummary, 'local_target_bindings'>): boolean {
  return (summary.local_target_bindings || []).some(
    (b) => b.app_origin === 'local_own' || b.app_instance_id.startsWith('local:'),
  );
}

export function filterAssistantSummaries(
  items: AssistantSummary[],
  filter: AssistantFilterKey,
  query: string,
  language = 'zh',
): AssistantSummary[] {
  const q = query.trim().toLowerCase();
  return items.filter((item) => {
    if (filter === 'mine' && item.origin !== 'mine') return false;
    if (filter === 'general' && item.scope !== 'general') return false;
    if (filter === 'dev' && item.origin !== 'dev') return false;
    if (!q) return true;
    const name = resolveLocalized(item.name, language).toLowerCase();
    const desc = resolveLocalized(item.description, language).toLowerCase();
    return name.includes(q) || desc.includes(q) || item.package_key.toLowerCase().includes(q);
  });
}

export function computeRiskDeltaNotice(
  previous: DerivedDeclaration | null | undefined,
  current: DerivedDeclaration,
): RiskDeltaNotice {
  if (!previous) {
    return {
      ceilingIncreased: false,
      newEgressTags: [],
      shareLockedByRisk: current.ceiling > 0 || current.egress.length > 0,
    };
  }
  const prevEgress = new Set(previous.egress);
  const newEgressTags = current.egress.filter((tag) => !prevEgress.has(tag));
  return {
    ceilingIncreased: current.ceiling > previous.ceiling,
    newEgressTags,
    shareLockedByRisk: current.ceiling > 0 || current.egress.length > 0,
  };
}

export function buildReadinessChecklist(detail: AssistantDetailPayload): ReadinessCheckItem[] {
  const { workspace, draft_derived, test_freshness, portability } = detail;
  const boundSlotSet = new Set(
    workspace.local_slot_bindings.filter((s) => Boolean(s.resource_id)).map((s) => s.slot),
  );
  const missingRequiredSlots = workspace.draft_body.slots.filter(
    (slot) => slot.required && !boundSlotSet.has(slot.slot),
  );
  const hasSensitive = portability.issues.some((i) => i.code === 'SENSITIVE_CONTENT_DETECTED');

  return [
    {
      id: 'slots',
      status: missingRequiredSlots.length === 0 ? 'pass' : 'blocked',
      labelKey: 'workbenchAssistants.readiness.slotsLabel',
      detailKey:
        missingRequiredSlots.length === 0
          ? 'workbenchAssistants.readiness.slotsReady'
          : 'workbenchAssistants.readiness.slotsMissing',
    },
    {
      id: 'frozen',
      status:
        workspace.latest_revision_no > 0 && !detail.has_unfrozen_changes
          ? 'pass'
          : 'warn',
      labelKey: 'workbenchAssistants.readiness.frozenLabel',
      detailKey:
        workspace.latest_revision_no === 0
          ? 'workbenchAssistants.readiness.notFrozenYet'
          : detail.has_unfrozen_changes
            ? 'workbenchAssistants.readiness.hasUnfrozenChanges'
            : 'workbenchAssistants.readiness.frozenUpToDate',
    },
    {
      id: 'tests',
      status: test_freshness.valid ? 'pass' : test_freshness.status === 'failed' ? 'blocked' : 'warn',
      labelKey: 'workbenchAssistants.readiness.testsLabel',
      detailKey: test_freshness.valid
        ? test_freshness.inherited_from_rename
          ? 'workbenchAssistants.readiness.testsInherited'
          : 'workbenchAssistants.readiness.testsFresh'
        : test_freshness.status === 'failed'
          ? 'workbenchAssistants.readiness.testsFailed'
          : test_freshness.status === 'stale'
            ? 'workbenchAssistants.readiness.testsStale'
            : 'workbenchAssistants.readiness.testsPending',
    },
    {
      id: 'sensitive',
      status: hasSensitive ? 'blocked' : 'pass',
      labelKey: 'workbenchAssistants.readiness.sensitiveLabel',
      detailKey: hasSensitive
        ? 'workbenchAssistants.readiness.sensitiveFound'
        : 'workbenchAssistants.readiness.sensitiveClean',
    },
    {
      id: 'risk',
      status: draft_derived.ceiling === 0 && draft_derived.egress.length === 0 ? 'pass' : 'warn',
      labelKey: 'workbenchAssistants.readiness.riskLabel',
      detailKey:
        draft_derived.ceiling === 0 && draft_derived.egress.length === 0
          ? 'workbenchAssistants.readiness.riskReadonly'
          : draft_derived.ceiling >= 2
            ? 'workbenchAssistants.readiness.riskWriteReviewOnly'
            : 'workbenchAssistants.readiness.riskElevated',
    },
  ];
}

export function buildInitialAssemblyDraft(params: {
  packageKey: string;
  nameZh: string;
  descriptionZh: string;
  scope: 'page_bound' | 'general';
  selectedApp?: PartsCatalogApp | null;
  selectedSceneKey?: string;
  expert: PartsCatalogExpert;
}): {
  draft_body: AssemblyBody;
  local_target_bindings: Array<{ app_key: string; app_instance_id: string; app_origin: 'enterprise' | 'local_own' }>;
} {
  const safeZone: 'local' | 'intranet' | 'external' =
    params.expert.default_egress_zone === 'local'
      ? 'local'
      : params.expert.default_egress_zone === 'intranet'
        ? 'intranet'
        : 'external';
  const sceneKey =
    params.selectedSceneKey || params.selectedApp?.scenes[0]?.scene_key || 'default-page';

  const body: AssemblyBody = {
    schema_version: 1,
    package_key: sanitizeKebabKey(params.packageKey),
    name: { zh: params.nameZh.trim() },
    description: { zh: params.descriptionZh.trim() },
    scope: params.scope,
    ...(params.scope === 'page_bound' && params.selectedApp
      ? {
          targets: [
            {
              app_key: params.selectedApp.app_key,
              scene_keys: [sceneKey],
            },
          ],
        }
      : {}),
    expert: {
      kind: params.expert.kind,
      expert_id: params.expert.expert_id,
      revision_digest: params.expert.revision_digest,
      model_policy: { max_egress_zone: safeZone },
    },
    capabilities: [{ key: 'page-read', kind: 'builtin_tool', id: 'inspect_page' }],
    tasks: [
      {
        task_key: 'quick-summary',
        title: { zh: '解读当前页面' },
        entry: { prompt: '读取当前页面主要信息并按要点说明，不修改业务数据。' },
        confirm: 'none',
      },
    ],
    slots: [],
    hosts: ['workpal_local'],
  };

  const localTargets =
    params.scope === 'page_bound' && params.selectedApp
      ? [
          {
            app_key: params.selectedApp.app_key,
            app_instance_id: params.selectedApp.app_instance_id,
            app_origin: params.selectedApp.app_origin,
          },
        ]
      : [];

  return { draft_body: body, local_target_bindings: localTargets };
}

// ── P7.0 - P7.3 Formatting & Status Helpers ──────────────────────────────────

export function formatByteSize(bytes: number | null | undefined): string {
  const n = typeof bytes === 'number' && Number.isFinite(bytes) && bytes >= 0 ? bytes : 0;
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(2)} MB`;
}

export function computeStorageUsageRatio(
  usedBytes: number | null | undefined,
  limitBytes: number | null | undefined,
): { percent: number; nearLimit: boolean; exceeded: boolean } {
  const used = Math.max(0, Number(usedBytes || 0));
  if (limitBytes == null || limitBytes <= 0) {
    return { percent: 0, nearLimit: false, exceeded: false };
  }
  const raw = (used / limitBytes) * 100;
  return {
    percent: Math.min(100, Math.round(raw)),
    nearLimit: raw >= 80 && raw < 100,
    exceeded: used > limitBytes,
  };
}

export function shortDigest(digest: string | null | undefined, length = 12): string {
  const cleaned = String(digest || '').trim();
  if (!cleaned) return '—';
  return cleaned.length <= length ? cleaned : `${cleaned.slice(0, length)}…`;
}

export function getInstallStatusTone(status: string): 'safe' | 'warn' | 'danger' {
  if (status === 'installable' || status === 'active' || status === 'ready') return 'safe';
  if (status === 'installable_with_warnings' || status === 'needs_setup') return 'warn';
  return 'danger';
}

export function summarizeReceivedShareCounts(
  items: ShareReceivedItem[],
): { pending: number; accepted: number; inactive: number } {
  let pending = 0;
  let accepted = 0;
  let inactive = 0;
  for (const item of items) {
    if (item.state !== 'active') {
      inactive += 1;
    } else if (item.my_status === 'pending') {
      pending += 1;
    } else if (item.my_status === 'accepted') {
      accepted += 1;
    }
  }
  return { pending, accepted, inactive };
}

const _PLATFORM_ERROR_KEYS: Record<string, string> = {
  PAYLOAD_TOO_LARGE: 'workbenchAssistants.errors.payloadTooLarge',
  PACKAGE_SCHEMA_UNSUPPORTED: 'workbenchAssistants.errors.packageSchemaUnsupported',
  PACKAGE_INVALID: 'workbenchAssistants.errors.packageInvalid',
  PACKAGE_DIGEST_MISMATCH: 'workbenchAssistants.errors.packageDigestMismatch',
  PACKAGE_RISK_MISMATCH: 'workbenchAssistants.errors.packageRiskMismatch',
  PACKAGE_SENSITIVE_CONTENT: 'workbenchAssistants.errors.packageSensitiveContent',
  PACKAGE_REFERENCE_BROKEN: 'workbenchAssistants.errors.packageReferenceBroken',
  PACKAGE_NOT_FOUND: 'workbenchAssistants.errors.packageNotFound',
  QUOTA_EXCEEDED: 'workbenchAssistants.errors.quotaExceeded',
  PERMISSION_DENIED: 'workbenchAssistants.errors.permissionDenied',
  ASSIST_SCOPE_MISSING: 'workbenchAssistants.errors.assistScopeMissing',
  TENANT_DISABLED: 'workbenchAssistants.errors.tenantDisabled',
  UNAUTHORIZED: 'workbenchAssistants.errors.unauthorized',
  SHARE_CEILING_EXCEEDED: 'workbenchAssistants.errors.shareCeilingExceeded',
  SHARE_EGRESS_FORBIDDEN: 'workbenchAssistants.errors.shareEgressForbidden',
  SHARE_PII_FOUND: 'workbenchAssistants.errors.sharePiiFound',
  SHARE_TERM_EXCEEDED: 'workbenchAssistants.errors.shareTermExceeded',
  SHARE_RECIPIENTS_EXCEEDED: 'workbenchAssistants.errors.shareRecipientsExceeded',
  SHARE_RECIPIENT_INVALID: 'workbenchAssistants.errors.shareRecipientInvalid',
  SHARE_DUPLICATE: 'workbenchAssistants.errors.shareDuplicate',
  SHARE_NOT_FOUND: 'workbenchAssistants.errors.shareNotFound',
  SHARE_ENDED: 'workbenchAssistants.errors.shareEnded',
  IDEMPOTENCY_CONFLICT: 'workbenchAssistants.errors.idempotencyConflict',
  INVALID_REQUEST: 'workbenchAssistants.errors.invalidRequest',
  SUBMISSION_PENDING: 'workbenchAssistants.errors.submissionPending',
  SUBMISSION_REVISION_CLOSED: 'workbenchAssistants.errors.submissionRevisionClosed',
  SUBMISSION_PREVIOUS_INVALID: 'workbenchAssistants.errors.submissionPreviousInvalid',
  SUBMISSION_NOT_FOUND: 'workbenchAssistants.errors.submissionNotFound',
  APP_NOT_FOUND: 'workbenchAssistants.errors.appNotFound',
  SUBMISSION_CLOSED: 'workbenchAssistants.errors.submissionClosed',
  RATE_LIMITED: 'workbenchAssistants.errors.rateLimited',
  SERVICE_UNAVAILABLE: 'workbenchAssistants.errors.serviceUnavailable',
};

export function getPlatformErrorKey(code: string | null | undefined): string {
  if (!code) return 'workbenchAssistants.errors.platformRequestFailed';
  return _PLATFORM_ERROR_KEYS[code] || 'workbenchAssistants.errors.platformRequestFailed';
}

export function shouldDropStaleGenerationFrame(
  expectedGeneration: number,
  currentGeneration: number | undefined,
): boolean {
  return (currentGeneration ?? 0) !== expectedGeneration;
}

export function resolveBindingSourceLabelKey(
  source: 'official' | 'shared' | 'personal' | string | null | undefined,
): string {
  if (source === 'official') return 'workbenchAssistants.bindingSource.official';
  if (source === 'shared') return 'workbenchAssistants.bindingSource.shared';
  return 'workbenchAssistants.bindingSource.personal';
}

export interface GroupedAssistantBucket {
  groupKey: string;
  label: string;
  isOwnLocalApp: boolean;
  isGeneral: boolean;
  items: AssistantSummary[];
}

export function groupAssistantsByApp(
  items: AssistantSummary[],
  apps: PartsCatalogApp[],
  generalLabel: string,
): GroupedAssistantBucket[] {
  const appNameByKey = new Map<string, PartsCatalogApp>();
  for (const app of apps) {
    appNameByKey.set(app.app_key, app);
    appNameByKey.set(app.app_instance_id, app);
  }
  const buckets = new Map<string, GroupedAssistantBucket>();
  for (const item of items) {
    const firstTargetKey = item.targets?.[0]?.app_key;
    const firstBinding = item.local_target_bindings?.[0];
    const isGeneral = item.scope === 'general' || (!firstTargetKey && !firstBinding);
    const matchedApp: PartsCatalogApp | undefined =
      (firstBinding ? appNameByKey.get(firstBinding.app_instance_id) : undefined) ??
      (firstTargetKey ? appNameByKey.get(firstTargetKey) : undefined);
    const groupKey = isGeneral ? '__general__' : (matchedApp?.app_key || firstTargetKey || firstBinding?.app_key || '__other__');
    const label = isGeneral ? generalLabel : (matchedApp?.name || firstTargetKey || firstBinding?.app_key || generalLabel);
    const ownLocal = isOwnLocalAppAssistant(item);
    let bucket = buckets.get(groupKey);
    if (!bucket) {
      bucket = {
        groupKey,
        label,
        isOwnLocalApp: ownLocal,
        isGeneral,
        items: [],
      };
      buckets.set(groupKey, bucket);
    }
    bucket.items.push(item);
  }
  return Array.from(buckets.values()).sort((a, b) => {
    if (a.isGeneral !== b.isGeneral) return a.isGeneral ? 1 : -1;
    return a.label.localeCompare(b.label, 'zh-CN');
  });
}

export function mapReadinessCheckToTab(
  checkId: string,
): 'assemble' | 'test' | 'versions' | 'distribute' {
  if (checkId === 'tests') return 'test';
  if (checkId === 'frozen') return 'versions';
  if (checkId === 'risk') return 'distribute';
  return 'assemble';
}
