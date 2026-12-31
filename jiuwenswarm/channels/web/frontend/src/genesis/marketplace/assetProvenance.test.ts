import test from 'node:test';
import assert from 'node:assert/strict';

import {
  countItemsByOrigin,
  extractRawProvenance,
  matchesOriginFilter,
  normalizeOriginType,
  resolveAssetProvenance,
  shouldShowProvenanceBadge,
} from './assetProvenance.ts';

test('normalizeOriginType accepts the 4 canonical values and rejects removed/unknown', () => {
  assert.equal(normalizeOriginType('OFFICIAL'), 'official');
  assert.equal(normalizeOriginType('synced'), 'synced');
  assert.equal(normalizeOriginType(' org '), 'org');
  assert.equal(normalizeOriginType('vendor'), 'vendor');
  assert.equal(normalizeOriginType('community'), null);
  assert.equal(normalizeOriginType('unknown'), null);
  assert.equal(normalizeOriginType(''), null);
});

test('resolveAssetProvenance respects explicit snake_case and camelCase payloads', () => {
  const synced = resolveAssetProvenance({
    origin_type: 'synced',
    origin_label: '生态精选 · OpenJiuwen 生态',
    origin_source_key: 'openjiuwen-official',
    publisher_name: '启元官方',
    publisher_type: 'platform',
    publisher_official: true,
    publisher_verified: true,
    upstream_author: 'alice',
    latest_version: '1.3.0',
    updated_at: 1735459200,
  });

  assert.equal(synced.originType, 'synced');
  assert.equal(synced.originLabel, '生态精选 · OpenJiuwen 生态');
  assert.equal(synced.publisherName, '启元官方');
  assert.equal(synced.publisherVerified, true);
  assert.equal(synced.upstreamAuthor, 'alice');
  assert.equal(synced.version, '1.3.0');
  assert.equal(synced.updateTime, 1735459200000);
  assert.equal(synced.isLocalOnly, false);
});

test('resolveAssetProvenance derives clean fallbacks for local, curated, tenant-upload, and legacy Hub items', () => {
  const localItem = resolveAssetProvenance({ source: 'local' });
  assert.equal(localItem.isLocalOnly, true);
  assert.equal(shouldShowProvenanceBadge({ source: 'local' }), false);

  const curated = resolveAssetProvenance({ source: 'curated_local', author: '启元团队' });
  assert.equal(curated.originType, 'official');
  assert.equal(curated.publisherVerified, true);
  assert.equal(shouldShowProvenanceBadge({ source: 'curated_local' }), true);

  const tenantUpload = resolveAssetProvenance({
    source: 'hub',
    origin_source_key: 'tenant-upload',
    publisher_name: '李四',
  });
  assert.equal(tenantUpload.originType, 'org');
  assert.equal(tenantUpload.publisherName, '李四');
  assert.equal(tenantUpload.publisherVerified, true);

  // Stale/legacy Hub payloads missing origin_type (even with publisher_official=false) stay synced, not community.
  const legacyHubWithPublisher = resolveAssetProvenance({
    source: 'hub',
    publisher_name: '启元官方',
    publisher_official: false,
  });
  assert.equal(legacyHubWithPublisher.originType, 'synced');

  const legacyHub = resolveAssetProvenance({ source: 'teamskillshub' });
  assert.equal(legacyHub.originType, 'synced');
});

test('extractRawProvenance extracts snake_case Hub fields into camelCase', () => {
  const extracted = extractRawProvenance({
    origin_type: 'org',
    origin_label: '组织内部发布',
    origin_source_key: 'tenant-upload',
    publisher_display_name: '启元法务',
    publisher_type: 'tenant',
    publisher_official: false,
    publisher_verified: true,
    upstream_author: '',
    badges: ['official_pick', '  '],
  });

  assert.deepEqual(extracted, {
    originType: 'org',
    originLabel: '组织内部发布',
    originSourceKey: 'tenant-upload',
    publisherName: '启元法务',
    publisherType: 'tenant',
    publisherOfficial: false,
    publisherVerified: true,
    badges: ['official_pick'],
  });
});

test('matchesOriginFilter and countItemsByOrigin filter and tally consistently', () => {
  const catalog = [
    { origin_type: 'official', source: 'hub' },
    { origin_type: 'synced', source: 'hub' },
    { origin_type: 'synced', source: 'hub' },
    { origin_type: 'org', source: 'hub' },
    { origin_type: 'vendor', source: 'hub' },
    { source: 'local' },
  ];

  const counts = countItemsByOrigin(catalog);
  assert.deepEqual(counts, {
    official: 1,
    synced: 2,
    org: 1,
    vendor: 1,
  });

  assert.equal(catalog.filter((item) => matchesOriginFilter(item, 'all')).length, 6);
  assert.equal(catalog.filter((item) => matchesOriginFilter(item, 'synced')).length, 2);
  assert.equal(catalog.filter((item) => matchesOriginFilter(item, 'org')).length, 2);
  assert.equal(catalog.filter((item) => matchesOriginFilter(item, 'vendor')).length, 1);
});
