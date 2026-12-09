import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { build } from 'esbuild';

await build({
  stdin: {
    contents: [
      "export * from './src/genesis/channelSessions/syncTracker';",
      "export { fetchChannelSessionStatus } from './src/genesis/channelSessions/client';",
    ].join('\n'),
    resolveDir: process.cwd(),
    loader: 'ts',
  },
  bundle: true,
  packages: 'external',
  platform: 'node',
  format: 'esm',
  outfile: 'node_modules/.cache/channel-session-sync/syncTracker.mjs',
});

const {
  buildChannelSessionSyncSignature,
  shouldTriggerChannelHistorySync,
  fetchChannelSessionStatus,
} = await import('../node_modules/.cache/channel-session-sync/syncTracker.mjs');

const root = new URL('../', import.meta.url);
const readSource = (relativePath) => readFileSync(new URL(relativePath, root), 'utf8');

test('shouldTriggerChannelHistorySync skips initial baseline and fires on subsequent IM updates', () => {
  const initial = buildChannelSessionSyncSignature({
    history_size: 4096,
    message_count: 7,
    last_message_at: 1796607527,
    last_user_message_at: 1796607515,
    is_processing: false,
  });

  // Seeding baseline on mount should not cause redundant reload
  assert.equal(shouldTriggerChannelHistorySync(null, initial), false);
  // Manual sync always forces reload even before baseline or when unchanged
  assert.equal(shouldTriggerChannelHistorySync(null, initial, { forceSync: true }), true);
  assert.equal(shouldTriggerChannelHistorySync(initial, initial, { forceSync: true }), true);
  // Idle poll with no change must not reload
  assert.equal(shouldTriggerChannelHistorySync(initial, initial), false);

  // Second message written to history.jsonl triggers sync even before metadata catches up
  const afterSecondUserMsg = buildChannelSessionSyncSignature({
    history_size: 4512,
    message_count: 7,
    last_message_at: 1796607527,
    last_user_message_at: 1796607515,
    is_processing: true,
  });
  assert.equal(shouldTriggerChannelHistorySync(initial, afterSecondUserMsg), true);

  // Fallback mode (history_size=null) still detects message_count / last_message_at changes
  const fallbackBefore = buildChannelSessionSyncSignature({
    history_size: null,
    message_count: 7,
    last_message_at: 1796607527,
    last_user_message_at: 1796607515,
    is_processing: false,
  });
  const fallbackAfter = buildChannelSessionSyncSignature({
    history_size: null,
    message_count: 14,
    last_message_at: 1796607555,
    last_user_message_at: 1796607542,
    is_processing: false,
  });
  assert.equal(shouldTriggerChannelHistorySync(fallbackBefore, fallbackAfter), true);
});

test('fetchChannelSessionStatus uses single-session endpoint and falls back on older backend 404', async () => {
  const originalFetch = globalThis.fetch;
  try {
    // Direct 200 path
    globalThis.fetch = async (url) => {
      assert.equal(url, '/api/genesis/channels/sessions/feishu_abc');
      return new Response(
        JSON.stringify({
          session: { session_id: 'feishu_abc', channel_id: 'feishu', message_count: 12, is_processing: false },
          history_size: 9876,
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      );
    };
    const direct = await fetchChannelSessionStatus('feishu_abc');
    assert.equal(direct?.session.session_id, 'feishu_abc');
    assert.equal(direct?.history_size, 9876);

    // Fallback when un-restarted backend returns generic route 404
    const calls = [];
    globalThis.fetch = async (url) => {
      calls.push(String(url));
      if (String(url).includes('/sessions/feishu_abc')) {
        return new Response(
          JSON.stringify({ code: 'NOT_FOUND', error: 'not_found' }),
          { status: 404, headers: { 'Content-Type': 'application/json' } },
        );
      }
      return new Response(
        JSON.stringify({
          sessions: [{ session_id: 'feishu_abc', channel_id: 'feishu', message_count: 20 }],
          total: 1,
          limit: 200,
          offset: 0,
          channels: [],
          project_channel_counts: {},
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      );
    };
    const fallback = await fetchChannelSessionStatus('feishu_abc');
    assert.equal(calls.length, 2);
    assert.equal(fallback?.session.message_count, 20);
    assert.equal(fallback?.history_size, null);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('App.tsx forces history refresh for external channel sync and re-entry', () => {
  const app = readSource('src/App.tsx');
  assert.match(app, /onRefreshChannelSession=\{handleRefreshChannelSession\}/);
  assert.match(app, /isExternalChannelSession\(targetSession \?\? \{ session_id: targetSessionId \}\)/);
  assert.match(app, /forcedHistoryRefreshRef\.current\.add\(targetSessionId\)/);
});
