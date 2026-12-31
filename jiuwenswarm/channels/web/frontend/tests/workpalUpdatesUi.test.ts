import test from 'node:test';
import assert from 'node:assert/strict';
import {
  deriveUpdateUiState,
  extractNotesSummary,
} from '../src/genesis/updates/useWorkpalUpdatesStore.ts';
import type { WorkpalUpdatesState } from '../src/types/electron.ts';

function basePayload(overrides: Partial<WorkpalUpdatesState> = {}): WorkpalUpdatesState {
  return {
    schemaVersion: 1,
    product: 'workpal',
    surface: 'workpal-desktop',
    isWorkpal: true,
    state: 'identity_ready',
    identity: {
      status: 'verified',
      product: 'workpal',
      is_workpal: true,
      reason: '',
      edition: 'personal',
      series: 'regular',
      target_key: 'wp-personal-win-x64-user-exe',
      app_id: 'com.genesis.workpal.personal',
      build_no: 1,
      display_version: '0.2.10',
      native_version: '0.2.10.1',
      package_type: 'exe',
      package_arch: 'x86_64',
      native_arch_tag: 'x64',
      install_scope: 'user',
      update_method: 'direct',
      source_id: 'workpal-official',
      trust_domain: 'workpal-production',
      fixture: false,
    },
    network: { online: true },
    updateService: { available: true, reason: '', portal_available: true },
    update: {
      status: 'available',
      decision: 'optional',
      action: 'download',
      reason: 'UPDATE_AVAILABLE',
      current: false,
      checked_at: '2026-12-30T08:00:00Z',
      deferred: false,
      allow_skip: true,
      auto_download: false,
      deadline: null,
      target: {
        target_key: 'wp-personal-win-x64-user-exe',
        artifact_id: 'art-2',
        build_no: 2,
        display_version: '0.2.11',
        native_version: '0.2.11.2',
        destination_ref: 'workpal-client-portal',
        release_notes: '### 新功能\n- **极速更新**\n- 支持 `Markdown` 说明',
        required_free_bytes: 700_000_000,
      },
      manual_portal_available: false,
      download_available: true,
      recovery_guide_ref: 'workpal-update-recovery',
    },
    recovery: { recommended: false, code: '', guideRef: 'workpal-update-recovery' },
    localState: {
      last_known_build_no: 1,
      last_attempt_stage: '',
      last_failure_category: '',
      skipped_build_no: 0,
      snooze_until: '',
      auto_download_enabled: false,
      install_on_quit_attempt_id: '',
      last_seen_changelog_build_no: 1,
    },
    capabilities: { check: true, download: true, install: true },
    ...overrides,
  };
}

test('deriveUpdateUiState classifies L1 optional, skipped, L2 recommended, L3 grace and L4 blocking', () => {
  const now = Date.parse('2026-12-30T10:00:00Z');

  // L1 optional
  const l1 = deriveUpdateUiState(basePayload(), now);
  assert.equal(l1.tier, 'optional');
  assert.equal(l1.badgeVariant, 'accent');
  assert.equal(l1.allowSkip, true);

  // Skipped build hides prompt and badge
  const skipped = deriveUpdateUiState(
    basePayload({
      localState: {
        last_known_build_no: 1,
        last_attempt_stage: '',
        last_failure_category: '',
        skipped_build_no: 2,
      },
    }),
    now,
  );
  assert.equal(skipped.tier, 'none');
  assert.equal(skipped.badgeVariant, 'none');
  assert.equal(skipped.isSkipped, true);

  // L2 recommended (allow_skip=false) cannot be skipped even if skipped_build_no matches
  const l2 = deriveUpdateUiState(
    basePayload({
      update: { ...basePayload().update!, allow_skip: false },
      localState: {
        last_known_build_no: 1,
        last_attempt_stage: '',
        last_failure_category: '',
        skipped_build_no: 2,
      },
    }),
    now,
  );
  assert.equal(l2.tier, 'recommended');
  assert.equal(l2.allowSkip, false);
  assert.equal(l2.isSkipped, false);

  // L3 required within deadline
  const l3 = deriveUpdateUiState(
    basePayload({
      update: {
        ...basePayload().update!,
        status: 'required',
        decision: 'required',
        allow_skip: false,
        deadline: '2026-12-31T10:00:00Z',
      },
    }),
    now,
  );
  assert.equal(l3.tier, 'required_grace');
  assert.equal(l3.badgeVariant, 'warn');
  assert.equal(l3.isDeadlineExpired, false);

  // L4 required past deadline -> blocking modal
  const l4 = deriveUpdateUiState(
    basePayload({
      update: {
        ...basePayload().update!,
        status: 'required',
        decision: 'required',
        allow_skip: false,
        deadline: '2026-12-30T09:00:00Z',
      },
    }),
    now,
  );
  assert.equal(l4.tier, 'required_blocking');
  assert.equal(l4.badgeVariant, 'danger');
  assert.equal(l4.isDeadlineExpired, true);
});

test('deriveUpdateUiState handles downloading, verified ready and post_upgrade states', () => {
  const now = Date.parse('2026-12-30T10:00:00Z');
  const dl = deriveUpdateUiState(
    basePayload({
      attempt: {
        attempt_id: 'att-1',
        stage: 'downloading',
        failure_category: '',
        progress: { downloaded: 100, total: 200, percent: 50, speed_bps: 50 },
      },
    }),
    now,
  );
  assert.equal(dl.tier, 'downloading');
  assert.equal(dl.badgePulsing, true);

  const ready = deriveUpdateUiState(
    basePayload({
      attempt: { attempt_id: 'att-1', stage: 'verified', failure_category: '' },
      localState: {
        last_known_build_no: 1,
        last_attempt_stage: '',
        last_failure_category: '',
        install_on_quit_attempt_id: 'att-1',
      },
    }),
    now,
  );
  assert.equal(ready.tier, 'ready');
  assert.equal(ready.badgeVariant, 'success');
  assert.equal(ready.installOnQuitScheduled, true);

  const post = deriveUpdateUiState(
    basePayload({
      update: { ...basePayload().update!, status: 'current', decision: 'current', action: 'none', target: null },
      startupHealth: { attempt_id: 'att-0', stage: 'healthy', failure_category: '', health_blockers: [], build_no: 2 },
      localState: {
        last_known_build_no: 2,
        last_attempt_stage: 'healthy',
        last_failure_category: '',
        last_seen_changelog_build_no: 1,
      },
    }),
    now,
  );
  assert.equal(post.tier, 'post_upgrade');
});

test('extractNotesSummary strips markdown punctuation into compact preview', () => {
  const summary = extractNotesSummary('### ✨ 新功能\n- **极速更新**\n- 支持 `Markdown` 说明\n- 第三条', 2);
  assert.equal(summary, '✨ 新功能 · 极速更新');
});
