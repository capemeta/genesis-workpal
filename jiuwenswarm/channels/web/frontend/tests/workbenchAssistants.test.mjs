import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import {
  buildInitialAssemblyDraft,
  buildReadinessChecklist,
  computeRiskDeltaNotice,
  computeStorageUsageRatio,
  filterAssistantSummaries,
  formatByteSize,
  getInstallStatusTone,
  getPlatformErrorKey,
  groupAssistantsByApp,
  isOwnLocalAppAssistant,
  mapReadinessCheckToTab,
  resolveBindingSourceLabelKey,
  sanitizeKebabKey,
  shortDigest,
  shouldDropStaleGenerationFrame,
  summarizeReceivedShareCounts,
} from '../node_modules/.cache/workbench-assistants/assistantUxHelpers.mjs';
import {
  consumePendingAssistantsIntent,
  consumePendingWorkbenchIntent,
  consumePendingWorkflowsIntent,
  dispatchOpenAssistantsWorkbench,
  dispatchOpenWorkbenchApp,
  dispatchOpenWorkflowsStudio,
} from '../node_modules/.cache/workbench-assistants/workbenchBridgeEvents.mjs';

test('sanitizeKebabKey normalizes arbitrary names into valid kebab-case keys', () => {
  assert.equal(sanitizeKebabKey('  Gov Proof_Stats!! '), 'gov-proof-stats');
  assert.equal(sanitizeKebabKey('a', 'fallback-key'), 'fallback-key');
});

test('filterAssistantSummaries filters by origin, general scope, and bilingual search query', () => {
  const items = [
    {
      package_key: 'my-writer',
      origin: 'mine',
      scope: 'general',
      name: { zh: '我的写作助手', en: 'My Writer' },
      description: { zh: '本机润色与总结，不离机处理。' },
      local_target_bindings: [],
    },
    {
      package_key: 'ent-fee',
      origin: 'dev',
      scope: 'page_bound',
      name: { zh: '费用审核专员', en: 'Fee Auditor' },
      description: { zh: '审核报销单与制度一致性。' },
      local_target_bindings: [{ app_key: 'fee', app_instance_id: 'uuid-1', app_origin: 'enterprise' }],
    },
  ];
  assert.equal(filterAssistantSummaries(items, 'all', '', 'zh').length, 2);
  assert.equal(filterAssistantSummaries(items, 'general', '', 'zh').length, 1);
  assert.equal(filterAssistantSummaries(items, 'dev', '', 'zh')[0].package_key, 'ent-fee');
  assert.equal(filterAssistantSummaries(items, 'all', 'writer', 'en')[0].package_key, 'my-writer');
});

test('computeRiskDeltaNotice flags ceiling elevation and newly added external egress', () => {
  const prev = { ceiling: 0, egress: [], model_zone: 'intranet', requires_capabilities: [], vocab_version: '1.1' };
  const next = {
    ceiling: 2,
    egress: ['model:external_cloud'],
    model_zone: 'external',
    requires_capabilities: [],
    vocab_version: '1.1',
  };
  const delta = computeRiskDeltaNotice(prev, next);
  assert.equal(delta.ceilingIncreased, true);
  assert.deepEqual(delta.newEgressTags, ['model:external_cloud']);
  assert.equal(delta.shareLockedByRisk, true);
});

test('buildInitialAssemblyDraft separates local_target_bindings from portable targets', () => {
  const result = buildInitialAssemblyDraft({
    packageKey: 'intra-stats',
    nameZh: '内部报表助手',
    descriptionZh: '用于本机汇总内部报表页面的指标，仅限个人使用。',
    scope: 'page_bound',
    selectedApp: {
      app_id: 'intra-1',
      app_instance_id: 'local:intra-1',
      app_key: 'intra-report',
      name: '内部报表站',
      url: 'https://intra.local',
      source: 'personal',
      app_origin: 'local_own',
      scenes: [{ scene_key: 'report-home', name: '首页', url_patterns: ['*'] }],
    },
    expert: {
      expert_id: 'default-general',
      kind: 'builtin',
      name: '通用',
      description: '',
      revision_digest: 'a'.repeat(64),
      default_egress_zone: 'local',
      skills: [],
    },
  });
  assert.equal(result.draft_body.targets.length, 1);
  assert.equal('app_instance_id' in result.draft_body.targets[0], false);
  assert.equal(isOwnLocalAppAssistant({ local_target_bindings: result.local_target_bindings }), true);
});

test('buildReadinessChecklist detects missing required slots and inherited rename receipts', () => {
  const detail = {
    workspace: {
      latest_revision_no: 2,
      draft_body: {
        slots: [{ slot: 'manual', kind: 'knowledge_base', title: { zh: '手册' }, required: true }],
      },
      local_slot_bindings: [],
      local_target_bindings: [],
    },
    draft_derived: { ceiling: 0, egress: [], model_zone: 'local', requires_capabilities: [], vocab_version: '1.1' },
    has_unfrozen_changes: false,
    test_freshness: { status: 'fresh', valid: true, inherited_from_rename: true, reason_key: null },
    portability: { exportable_to_platform: true, shareable_on_platform: true, issues: [] },
  };
  const checks = buildReadinessChecklist(detail);
  assert.equal(checks.find((c) => c.id === 'slots').status, 'blocked');
  assert.equal(checks.find((c) => c.id === 'tests').detailKey, 'workbenchAssistants.readiness.testsInherited');
});

test('assistantWorkbench.css uses semantic theme variables exclusively (no hardcoded colors)', () => {
  const cssPath = path.resolve(import.meta.dirname, '../src/genesis/workbench/assistants/assistantWorkbench.css');
  const css = fs.readFileSync(cssPath, 'utf-8');
  assert.equal(/#[0-9a-fA-F]{3,8}\b/.test(css), false, 'Hardcoded hex color found in assistantWorkbench.css');
  assert.equal(/\brgba?\s*\(/.test(css), false, 'Hardcoded rgb/rgba color found in assistantWorkbench.css');
});

test('P6.2b/P6.3 components use semantic theme variables exclusively (no hardcoded hex/rgb colors)', () => {
  const targets = [
    path.resolve(import.meta.dirname, '../src/genesis/CapabilityHubBar.css'),
    path.resolve(import.meta.dirname, '../src/genesis/workbench/workflowStudio.css'),
    path.resolve(import.meta.dirname, '../src/genesis/workbench/TaskMaintenance.tsx'),
    path.resolve(import.meta.dirname, '../src/genesis/workbench/WorkbenchBindingSection.tsx'),
    path.resolve(import.meta.dirname, '../src/genesis/workbench/assistants/WorkbenchExtensionSupplementCard.tsx'),
  ];
  for (const filePath of targets) {
    const src = fs.readFileSync(filePath, 'utf-8');
    assert.equal(/#[0-9a-fA-F]{3,8}\b/.test(src), false, `Hardcoded hex color found in ${path.basename(filePath)}`);
    assert.equal(/\brgba?\s*\(/.test(src), false, `Hardcoded rgb/rgba color found in ${path.basename(filePath)}`);
  }
});

test('groupAssistantsByApp groups page-bound assistants by app and places general bucket last', () => {
  const apps = [
    { app_id: 'a1', app_instance_id: 'uuid-1', app_key: 'gov-proof', name: '政务数据协同平台', app_origin: 'enterprise', scenes: [] },
    { app_id: 'a2', app_instance_id: 'local:a2', app_key: 'dept-board', name: '部门看板', app_origin: 'local_own', scenes: [] },
  ];
  const items = [
    { package_key: 'gen-1', origin: 'mine', scope: 'general', targets: [], local_target_bindings: [] },
    { package_key: 'gov-1', origin: 'mine', scope: 'page_bound', targets: [{ app_key: 'gov-proof', scene_keys: ['list'] }], local_target_bindings: [{ app_key: 'gov-proof', app_instance_id: 'uuid-1', app_origin: 'enterprise' }] },
    { package_key: 'loc-1', origin: 'mine', scope: 'page_bound', targets: [{ app_key: 'dept-board', scene_keys: ['home'] }], local_target_bindings: [{ app_key: 'dept-board', app_instance_id: 'local:a2', app_origin: 'local_own' }] },
  ];
  const groups = groupAssistantsByApp(items, apps, '通用');
  assert.equal(groups.length, 3);
  assert.equal(groups[groups.length - 1].isGeneral, true);
  assert.equal(groups.find((g) => g.groupKey === 'dept-board').isOwnLocalApp, true);
  assert.equal(groups.find((g) => g.groupKey === 'gov-proof').label, '政务数据协同平台');
});

test('mapReadinessCheckToTab routes readiness items to the right workbench tab', () => {
  assert.equal(mapReadinessCheckToTab('slots'), 'assemble');
  assert.equal(mapReadinessCheckToTab('sensitive'), 'assemble');
  assert.equal(mapReadinessCheckToTab('frozen'), 'versions');
  assert.equal(mapReadinessCheckToTab('tests'), 'test');
  assert.equal(mapReadinessCheckToTab('risk'), 'distribute');
});

test('P6.2b stale generation guard and binding source label resolver work deterministically', () => {
  assert.equal(shouldDropStaleGenerationFrame(2, 2), false);
  assert.equal(shouldDropStaleGenerationFrame(2, 3), true);
  assert.equal(shouldDropStaleGenerationFrame(1, undefined), true);
  assert.equal(resolveBindingSourceLabelKey('official'), 'workbenchAssistants.bindingSource.official');
  assert.equal(resolveBindingSourceLabelKey('shared'), 'workbenchAssistants.bindingSource.shared');
  assert.equal(resolveBindingSourceLabelKey('personal'), 'workbenchAssistants.bindingSource.personal');
  assert.equal(resolveBindingSourceLabelKey(undefined), 'workbenchAssistants.bindingSource.personal');
});

test('P7 distribution helpers format sizes, storage ratios, error codes, and share counts accurately', () => {
  assert.equal(formatByteSize(512), '512 B');
  assert.equal(formatByteSize(2048), '2.0 KB');
  assert.equal(formatByteSize(2 * 1024 * 1024), '2.00 MB');

  assert.deepEqual(computeStorageUsageRatio(85, 100), { percent: 85, nearLimit: true, exceeded: false });
  assert.deepEqual(computeStorageUsageRatio(120, 100), { percent: 100, nearLimit: false, exceeded: true });

  assert.equal(shortDigest('abcdef0123456789', 8), 'abcdef01…');
  assert.equal(getInstallStatusTone('installable'), 'safe');
  assert.equal(getInstallStatusTone('installable_with_warnings'), 'warn');
  assert.equal(getInstallStatusTone('disabled_revoked'), 'danger');

  assert.equal(getPlatformErrorKey('ASSIST_SCOPE_MISSING'), 'workbenchAssistants.errors.assistScopeMissing');
  assert.equal(getPlatformErrorKey('SHARE_PII_FOUND'), 'workbenchAssistants.errors.sharePiiFound');
  assert.equal(getPlatformErrorKey('UNKNOWN_CODE'), 'workbenchAssistants.errors.platformRequestFailed');

  const counts = summarizeReceivedShareCounts([
    { state: 'active', my_status: 'pending' },
    { state: 'active', my_status: 'accepted' },
    { state: 'revoked', my_status: 'accepted' },
  ]);
  assert.deepEqual(counts, { pending: 1, accepted: 1, inactive: 1 });
});

test('workbenchBridgeEvents queues and consumes pending intents once across mount boundaries', () => {
  dispatchOpenAssistantsWorkbench({ packageKey: 'gov-stats', tab: 'versions' });
  assert.deepEqual(consumePendingAssistantsIntent(), { packageKey: 'gov-stats', tab: 'versions' });
  assert.equal(consumePendingAssistantsIntent(), null);

  dispatchOpenWorkflowsStudio({ appId: 'app-gov', taskId: 'flow-1' });
  assert.deepEqual(consumePendingWorkflowsIntent(), { appId: 'app-gov', taskId: 'flow-1' });
  assert.equal(consumePendingWorkflowsIntent(), null);

  dispatchOpenWorkbenchApp({ appId: 'app-gov', drawerIntent: 'teach' });
  assert.equal(consumePendingWorkbenchIntent('other-app'), null);
  assert.deepEqual(consumePendingWorkbenchIntent('app-gov'), { appId: 'app-gov', drawerIntent: 'teach' });
  assert.equal(consumePendingWorkbenchIntent('app-gov'), null);
});
