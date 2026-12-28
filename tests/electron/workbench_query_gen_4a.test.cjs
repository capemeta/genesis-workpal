/**
 * Round 4A host tests for target_mcp_wrapper.cjs:
 * - G4-03 / G4-12: request-start startSeq & queryGeneration, out-of-order late response isolation,
 *   page-turn preserving queryGeneration while filter/sort changes advance queryGeneration.
 * - G4-02 / G4-08: verifiedEmpty attribution and captureApiDataset generation/scope re-verification.
 */

'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const {
  createNetworkRingCollector,
  captureApiDataset,
} = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');

test('G4-03 / G4-02 / G4-12: queryGeneration advances on filter/sort change, stays stable on page turn, and tags late/unattributed responses', async () => {
  const origin = 'https://erp.example';
  const docUrl = origin + '/index#/orders';
  const hooks = new Map();
  const frame = {};
  const page = {
    url: () => docUrl,
    mainFrame: () => frame,
    on: (ev, fn) => hooks.set(ev, fn),
    evaluate: async () => null,
  };
  const ring = createNetworkRingCollector(new Set([origin]));
  ring.attachPage(page, 'tab_4a');

  // 1. Start Query A (status=all, page=1) — slow response
  const reqA1 = { method: () => 'GET', url: () => origin + '/api/orders?status=all&page=1', frame: () => frame, headers: () => ({}) };
  hooks.get('request')(reqA1);

  // 2. Same Query A page 2 — keeps SAME queryGeneration!
  const reqA2 = { method: () => 'GET', url: () => origin + '/api/orders?status=all&page=2', frame: () => frame, headers: () => ({}) };
  hooks.get('request')(reqA2);

  // 3. User switches filter to Query B (status=refunded, page=1) — advances queryGeneration!
  const reqB = { method: () => 'GET', url: () => origin + '/api/orders?status=refunded&page=1', frame: () => frame, headers: () => ({}) };
  hooks.get('request')(reqB);

  // 4. Query B finishes FIRST with verified 0 rows!
  await hooks.get('response')({
    request: () => reqB,
    url: () => origin + '/api/orders?status=refunded&page=1',
    status: () => 200,
    headers: () => ({ 'content-type': 'application/json' }),
    text: async () => JSON.stringify({ rows: [], total: 0 }),
  });

  // 5. Query A page 1 & page 2 finish LATER (higher response seq, lower startSeq & queryGeneration!)
  await hooks.get('response')({
    request: () => reqA1,
    url: () => origin + '/api/orders?status=all&page=1',
    status: () => 200,
    headers: () => ({ 'content-type': 'application/json' }),
    text: async () => JSON.stringify({ rows: [{ id: '1' }], total: 20 }),
  });
  await hooks.get('response')({
    request: () => reqA2,
    url: () => origin + '/api/orders?status=all&page=2',
    status: () => 200,
    headers: () => ({ 'content-type': 'application/json' }),
    text: async () => JSON.stringify({ rows: [{ id: '2' }], total: 20 }),
  });

  // 6. Unattributed response (never seen in page.on('request')) -> initiationVerified === false
  const reqUnattr = { method: () => 'GET', url: () => origin + '/api/orders?status=orphan', frame: () => frame, headers: () => ({}) };
  await hooks.get('response')({
    request: () => reqUnattr,
    url: () => origin + '/api/orders?status=orphan',
    status: () => 200,
    headers: () => ({ 'content-type': 'application/json' }),
    text: async () => JSON.stringify({ rows: [{ id: '99' }], total: 1 }),
  });

  const listed = ring.listApis('tab_4a', '/api/orders');
  const recB = listed.find((r) => r.urlPath.includes('refunded'));
  const recA1 = listed.find((r) => r.urlPath.includes('page=1') && r.urlPath.includes('all'));
  const recA2 = listed.find((r) => r.urlPath.includes('page=2') && r.urlPath.includes('all'));
  const recOrphan = listed.find((r) => r.urlPath.includes('orphan'));

  assert.ok(recB && recA1 && recA2 && recOrphan);
  // Page turn kept same queryGeneration; filter change incremented it!
  assert.equal(recA1.queryGeneration, recA2.queryGeneration);
  assert.ok(recB.queryGeneration > recA1.queryGeneration);
  // Late A has HIGHER response seq, but B has HIGHER startSeq & queryGeneration!
  assert.ok(recA1.seq > recB.seq);
  assert.ok(recB.startSeq > recA1.startSeq);
  assert.equal(recB.verifiedEmpty, true);
  assert.equal(recB.initiationVerified, true);
  assert.equal(recOrphan.initiationVerified, false);

  // G4-08 / G4-12: captureApiDataset enforces expected_query_generation & rejects unattributed responses
  const mismatch = await captureApiDataset(
    page,
    ring,
    'tab_4a',
    { req_id: recA1.reqId, expected_query_generation: recB.queryGeneration },
    new Set([origin]),
    'read_only',
  );
  assert.equal(mismatch.error, 'WORKBENCH_QUERY_SCOPE_CHANGED');

  const unattrCap = await captureApiDataset(
    page,
    ring,
    'tab_4a',
    { req_id: recOrphan.reqId, expected_query_generation: recB.queryGeneration },
    new Set([origin]),
    'read_only',
  );
  assert.equal(unattrCap.error, 'WORKBENCH_QUERY_SCOPE_CHANGED');

  const okCap = await captureApiDataset(
    page,
    ring,
    'tab_4a',
    {
      req_id: recB.reqId,
      expected_query_generation: recB.queryGeneration,
      expected_query_scope_digest: recB.queryScopeDigest,
    },
    new Set([origin]),
    'read_only',
  );
  assert.equal(okCap.ok, true);
  assert.deepEqual(okCap.records, []);

  // An independent endpoint changing filters must not invalidate the orders query.
  for (const mode of ['one', 'two']) {
    hooks.get('request')({ ...reqA1, url: () => origin + '/api/notifications?mode=' + mode });
  }
  assert.equal(ring.isCurrentQuery('tab_4a', ring.getApiRecord('tab_4a', recB.reqId)), true);

  // A new request invalidates the old receipt before its response arrives.
  hooks.get('request')(reqA1);
  for (const args of [{}, { expected_query_generation: recB.queryGeneration }]) {
    const stale = await captureApiDataset(page, ring, 'tab_4a', { req_id: recB.reqId, ...args },
      new Set([origin]), 'read_only');
    assert.equal(stale.error, 'WORKBENCH_QUERY_SCOPE_CHANGED');
  }

  // Fail-closed: if caller requires expected_query_generation, a record missing queryGeneration MUST be rejected!
  const fakeMissingGenRing = {
    getApiRecord: () => ({
      reqId: 'req_missing_gen',
      url: `${origin}/api/orders?status=all`,
      method: 'GET',
      status: 200,
      documentUrl: page.url(),
      data: { items: [{ id: 1 }] },
    }),
  };
  const missingGenCap = await captureApiDataset(
    page,
    fakeMissingGenRing,
    'tab_4a',
    { req_id: 'req_missing_gen', expected_query_generation: 2 },
    new Set([origin]),
    'read_only',
  );
  assert.equal(missingGenCap.error, 'WORKBENCH_QUERY_SCOPE_CHANGED');
});
