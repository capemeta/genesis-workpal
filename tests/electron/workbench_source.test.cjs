'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { fixture, origin, version } = require('./workbench_observation.fixture.cjs');
const { executeBoundSource } = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');

async function setup() {
  const f = fixture();
  await f.respond(f.begin('/orders?filter=A%20B&page=1&size=1'));
  const { observation, candidates: [item] } = await f.pair();
  const args = {
    ...version, req_id: item.reqId, bindingId: observation.bindingId, routeKey: observation.routeKey,
    expected_method: item.method, expected_path: item.urlPath, expected_start_seq: item.startSeq,
    expected_document_generation: item.documentGeneration, expected_query_generation: item.queryGeneration,
    expected_query_scope_digest: item.queryScopeDigest, items_path: item.itemsPath, fetch_all_pages: true,
    scope_filters: { filter: 'A B' }, record_key: 'id', page_param: 'page',
  };
  const gets = [];
  const ctx = { ...f.ctx, page: f.page, origins: new Set([origin]), policy: 'guided_auto' };
  const read = extra => executeBoundSource('workbench_capture_api', { ...args, ...extra }, ctx);
  f.page.request = { get: async url => {
    gets.push(url);
    f.onGet?.(gets.length);
    return {
      status: () => 200, ok: () => true, headers: () => ({ 'content-type': 'application/json' }),
      body: async () => Buffer.from(JSON.stringify({ rows: [{ id: Number(new URL(url).searchParams.get('page')) }], total: 2 })),
      dispose: async () => {},
    };
  } };
  return { f, read, gets, ctx };
}

test('ordinary GET pins unrelated query bytes through both passes and checks retry scope', async () => {
  const { f, read, gets } = await setup();
  f.onGet = () => f.begin('/other');
  const data = await read();
  assert.equal(data.ok, true, JSON.stringify(data));
  assert.equal(data.coverage.consistency, 'matched');
  assert.equal(gets.length, 4);
  assert.ok(gets.every(url => url.includes('filter=A%20B')));
  assert.equal((await read({ expected_scope_digest: 'a'.repeat(64) })).ok, false);
  assert.equal(gets.length, 4);
});

test('checks before first dispatch, after each GET, on reread and after identity waits', async () => {
  for (const at of [0, 1, 2, 3, 4]) {
    const { f, read, gets, ctx } = await setup();
    const move = () => f.begin('/orders?filter=C&page=1');
    if (!at) ctx.identity = async () => { move(); return true; };
    f.onGet = n => { if (n === at) move(); };
    assert.equal((await read()).ok, false);
    assert.equal(gets.length, at);
    assert.equal((await read({ verify_only: true })).ok, false);
    assert.equal((await read({ fetch_all_pages: false })).ok, false);
  }
});

test('rejects forged binding, path, source, method and wrong filters before network I/O', async () => {
  const { read, gets } = await setup();
  for (const patch of [{ bindingId: '0'.repeat(32) }, { routeKey: 'a'.repeat(32) }, { expected_path: '/other' },
    { req_id: 'api-1' }, { expected_method: 'POST' }, { expected_start_seq: true }, { items_path: 'data' },
    { scope_filters: {} }, { expected_url: origin + '/other' }]) {
    assert.equal((await read({ ...patch, verify_only: true })).ok, false);
  }
  assert.equal(gets.length, 0);
});

test('continuations are single-use and old cleanup cannot close another stream', async () => {
  const { f, read, gets } = await setup();
  const a = { stream_id: 'a'.repeat(32), stream_pages: true };
  const b = { stream_id: 'b'.repeat(32), stream_pages: true };
  const first = await read(a);
  assert.ok(first.continuation);
  const next = { ...a, continuation: first.continuation };
  assert.equal((await read({ ...next, max_pages: 3 })).ok, false);
  assert.equal((await read(next)).ok, true);
  assert.equal((await read(next)).ok, false);
  assert.equal(gets.length, 2);
  assert.equal((await read({ ...a, release_stream: true })).released, true);
  const other = await read(b);
  await read({ ...a, release_stream: true });
  assert.equal((await read({ ...b, continuation: other.continuation })).ok, true);
  f.begin('/orders?filter=changed');
  assert.equal((await read({ ...b, continuation: other.continuation })).ok, false);
  assert.equal(gets.length, 4);
});

test('a main-frame change retires the iterator without waiting for another pull', async () => {
  const { f, read, gets } = await setup();
  const before = f.page.listenerCount('framenavigated');
  const stream = { stream_id: 'f'.repeat(32), stream_pages: true };
  const { continuation } = await read(stream);
  assert.ok(continuation);
  assert.equal(f.page.listenerCount('framenavigated'), before + 1);
  f.page.emit('framenavigated', f.frame);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(f.page.listenerCount('framenavigated'), before);
  assert.equal((await read({ ...stream, continuation })).ok, false);
  assert.equal(gets.length, 1);
});
