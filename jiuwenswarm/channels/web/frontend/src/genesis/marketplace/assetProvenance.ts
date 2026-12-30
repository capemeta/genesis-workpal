/**
 * Unified marketplace asset provenance contract & pure resolvers.
 *
 * Shared across all 6 WorkPal marketplace surfaces:
 * Skills, Experts, Expert Groups, Connectors (MCP), Plugins (Agent & System), and Apps.
 */

export type AssetOriginType = 'official' | 'org' | 'community' | 'synced' | 'vendor';
export type AssetOriginFilterValue = 'all' | AssetOriginType;
export type AssetPublisherType = 'platform' | 'tenant' | 'user' | 'vendor';

export const ASSET_ORIGIN_TYPES: readonly AssetOriginType[] = [
  'official',
  'org',
  'community',
  'synced',
  'vendor',
] as const;

const ORIGIN_TYPE_SET: ReadonlySet<string> = new Set(ASSET_ORIGIN_TYPES);

export interface ExtractedAssetProvenance {
  originType?: string;
  originLabel?: string;
  originSourceKey?: string;
  publisherName?: string;
  publisherType?: string;
  publisherOfficial?: boolean;
  publisherVerified?: boolean;
  upstreamAuthor?: string;
  badges?: string[];
}

export interface AssetProvenanceFields {
  originType?: AssetOriginType | string | null;
  originLabel?: string | null;
  originSourceKey?: string | null;
  publisherName?: string | null;
  publisherType?: AssetPublisherType | string | null;
  publisherOfficial?: boolean | null;
  publisherVerified?: boolean | null;
  upstreamAuthor?: string | null;
  badges?: string[] | null;
}

export interface AssetProvenanceInput extends AssetProvenanceFields {
  /** Snake-case aliases from raw Hub / Skills / AppMarket payloads. */
  origin_type?: string | null;
  origin_label?: string | null;
  origin_source_key?: string | null;
  publisher_name?: string | null;
  publisher_display_name?: string | null;
  publisher_type?: string | null;
  publisher_official?: boolean | null;
  publisher_verified?: boolean | null;
  upstream_author?: string | null;
  author?: string | null;
  /** Surface source hint, e.g. 'hub' | 'builtin' | 'built_in' | 'local' | 'customize' | 'curated_local' | 'teamskillshub'. */
  source?: string | null;
  sourceId?: string | null;
  source_id?: string | null;
  version?: string | null;
  latest_version?: string | null;
  public_latest_version?: string | null;
  updateTime?: number | null;
  update_time?: number | null;
  updated_at?: number | null;
}

export interface ResolvedAssetProvenance {
  originType: AssetOriginType;
  originLabel: string;
  originSourceKey: string;
  publisherName: string;
  publisherType: AssetPublisherType;
  publisherOfficial: boolean;
  publisherVerified: boolean;
  upstreamAuthor: string;
  badges: string[];
  version: string;
  updateTime: number;
  /** True when the asset is purely local/user-created (not from Hub or curated marketplace). */
  isLocalOnly: boolean;
}

function cleanText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : '';
}

function cleanTimestamp(value: unknown): number {
  if (typeof value !== 'number' || !Number.isFinite(value) || value <= 0) {
    return 0;
  }
  return value < 1_000_000_000_000 ? Math.trunc(value * 1000) : Math.trunc(value);
}

export function normalizeOriginType(raw: unknown): AssetOriginType | null {
  const value = cleanText(raw).toLowerCase();
  if (ORIGIN_TYPE_SET.has(value)) {
    return value as AssetOriginType;
  }
  return null;
}

export function normalizePublisherType(raw: unknown, originType: AssetOriginType): AssetPublisherType {
  const value = cleanText(raw).toLowerCase();
  if (value === 'platform' || value === 'tenant' || value === 'user' || value === 'vendor') {
    return value;
  }
  switch (originType) {
    case 'official':
    case 'synced':
      return 'platform';
    case 'org':
      return 'tenant';
    case 'vendor':
      return 'vendor';
    case 'community':
    default:
      return 'user';
  }
}

export function extractRawProvenance(raw: Record<string, unknown> | null | undefined): ExtractedAssetProvenance {
  if (!raw || typeof raw !== 'object') {
    return {};
  }
  const result: ExtractedAssetProvenance = {};
  const originType = cleanText(raw.origin_type ?? raw.originType);
  if (originType) result.originType = originType;
  const originLabel = cleanText(raw.origin_label ?? raw.originLabel);
  if (originLabel) result.originLabel = originLabel;
  const originSourceKey = cleanText(raw.origin_source_key ?? raw.originSourceKey);
  if (originSourceKey) result.originSourceKey = originSourceKey;
  const publisherName = cleanText(raw.publisher_name ?? raw.publisher_display_name ?? raw.publisherName);
  if (publisherName) result.publisherName = publisherName;
  const publisherType = cleanText(raw.publisher_type ?? raw.publisherType);
  if (publisherType) result.publisherType = publisherType;
  if (typeof raw.publisher_official === 'boolean') {
    result.publisherOfficial = raw.publisher_official;
  } else if (typeof raw.publisherOfficial === 'boolean') {
    result.publisherOfficial = raw.publisherOfficial;
  }
  if (typeof raw.publisher_verified === 'boolean') {
    result.publisherVerified = raw.publisher_verified;
  } else if (typeof raw.publisherVerified === 'boolean') {
    result.publisherVerified = raw.publisherVerified;
  }
  const upstreamAuthor = cleanText(raw.upstream_author ?? raw.upstreamAuthor);
  if (upstreamAuthor) result.upstreamAuthor = upstreamAuthor;
  const rawBadges = raw.badges;
  if (Array.isArray(rawBadges)) {
    const cleaned = rawBadges.map((entry) => cleanText(entry)).filter(Boolean);
    if (cleaned.length > 0) result.badges = cleaned;
  }
  return result;
}

export function resolveAssetProvenance(input: AssetProvenanceInput | null | undefined): ResolvedAssetProvenance {
  const item = input ?? {};
  const sourceHint = cleanText(item.source).toLowerCase();
  const sourceKey = cleanText(item.originSourceKey ?? item.origin_source_key);
  const explicitOrigin = normalizeOriginType(item.originType ?? item.origin_type);
  const explicitLabel = cleanText(item.originLabel ?? item.origin_label);
  const explicitPublisher = cleanText(
    item.publisherName ?? item.publisher_name ?? item.publisher_display_name ?? item.author,
  );
  const upstreamAuthor = cleanText(item.upstreamAuthor ?? item.upstream_author);
  const explicitOfficial =
    typeof item.publisherOfficial === 'boolean'
      ? item.publisherOfficial
      : typeof item.publisher_official === 'boolean'
        ? item.publisher_official
        : null;
  const explicitVerified =
    typeof item.publisherVerified === 'boolean'
      ? item.publisherVerified
      : typeof item.publisher_verified === 'boolean'
        ? item.publisher_verified
        : null;

  const isLocalOnly =
    !explicitOrigin &&
    (sourceHint === 'local' || sourceHint === 'customize');

  let originType: AssetOriginType;
  if (explicitOrigin) {
    originType = explicitOrigin;
  } else if (sourceHint === 'curated_local' || sourceHint === 'builtin' || sourceHint === 'built_in') {
    originType = 'official';
  } else if (sourceHint === 'preset' || sourceHint === 'genesis_org') {
    originType = 'org';
  } else if (sourceHint === 'local' || sourceHint === 'customize') {
    originType = 'community';
  } else if (sourceKey.startsWith('tenant-upload')) {
    originType = 'community';
  } else if (sourceKey && sourceKey.toLowerCase().includes('openjiuwen')) {
    originType = 'synced';
  } else if (explicitOfficial === true) {
    originType = 'official';
  } else if (explicitOfficial === false && explicitPublisher) {
    originType = 'community';
  } else {
    // Default for Hub assets when older backends do not send origin_type yet.
    originType = 'synced';
  }

  const publisherType = normalizePublisherType(item.publisherType ?? item.publisher_type, originType);
  const publisherOfficial =
    explicitOfficial !== null ? explicitOfficial : originType === 'official' || originType === 'synced';
  const publisherVerified =
    explicitVerified !== null
      ? explicitVerified
      : originType === 'official' || originType === 'synced' || originType === 'org' || originType === 'vendor';

  const badges = Array.isArray(item.badges)
    ? item.badges.map((b) => cleanText(b)).filter(Boolean)
    : [];

  const version = cleanText(item.version ?? item.latest_version ?? item.public_latest_version);
  const updateTime = cleanTimestamp(item.updateTime ?? item.update_time ?? item.updated_at);

  return {
    originType,
    originLabel: explicitLabel,
    originSourceKey: sourceKey,
    publisherName: explicitPublisher,
    publisherType,
    publisherOfficial,
    publisherVerified,
    upstreamAuthor,
    badges,
    version,
    updateTime,
    isLocalOnly,
  };
}

export function shouldShowProvenanceBadge(input: AssetProvenanceInput | null | undefined): boolean {
  if (!input) return false;
  const resolved = resolveAssetProvenance(input);
  return !resolved.isLocalOnly;
}

export function originBadgeI18nKey(originType: AssetOriginType): string {
  return `genesis.marketplace.origin.${originType}`;
}

export function originDescriptionI18nKey(originType: AssetOriginType): string {
  return `genesis.marketplace.originDesc.${originType}`;
}

export function originDefaultPublisherI18nKey(originType: AssetOriginType): string {
  return `genesis.marketplace.defaultPublisher.${originType}`;
}

export function matchesOriginFilter(
  input: AssetProvenanceInput | null | undefined,
  filter: AssetOriginFilterValue,
): boolean {
  if (filter === 'all') return true;
  if (!input) return false;
  return resolveAssetProvenance(input).originType === filter;
}

export function countItemsByOrigin(
  items: ReadonlyArray<AssetProvenanceInput | null | undefined>,
): Record<AssetOriginType, number> {
  const counts: Record<AssetOriginType, number> = {
    official: 0,
    org: 0,
    community: 0,
    synced: 0,
    vendor: 0,
  };
  for (const item of items) {
    if (!item) continue;
    const prov = resolveAssetProvenance(item);
    if (!prov.isLocalOnly) {
      counts[prov.originType] += 1;
    }
  }
  return counts;
}
