'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { fixture, origin, version } = require('./workbench_observation.fixture.cjs');

test('both cursors are inclusive, pre-navigation starts never reappear, old callers are unchanged', async () => {
  const f = fixture();
  const old = f.begin('/old');
  const base = await f.list({ baseline_only: true });
  const args = { bindingId: base.bindingId, since_seq: base.seq, since_start_seq: base.startSeq };
  await f.respond(old);
  assert.equal(f.ring.listApis('b', '', base.seq).length, 1);
  assert.deepEqual((await f.pair(args)).apis, []);
  await f.respond(f.begin('/new?secret=123'));
  const { candidates } = await f.pair(args);
  assert.equal(candidates.length, 1);
  assert.equal(candidates[0].startSeq, base.startSeq);
  assert.equal(candidates[0].urlPath, '/new');
  assert.ok(!JSON.stringify(candidates).includes('secret'));
  for (const bad of [{ since_seq: 1 }, { ...args, since_start_seq: true }, { ...args, since_seq: 100 },
    { bindingId: base.bindingId }, { ...args, keyword: '' }, { observation_version: 2 }]) {
    await assert.rejects(f.profile(bad));
  }
  await assert.rejects(f.list({ baseline_only: true, expected_url: origin }));
});

test('failed, superseded and expired tickets cannot be replayed, independent tabs do not invalidate them', async () => {
  const f = fixture();
  const c = fixture(f.ring, 'c');
  const next = async () => ({ observation_id: (await f.profile()).observation.observation_id });
  const id = await next();
  await c.respond(c.begin('/orders'));
  await f.list(id);
  await assert.rejects(f.list(id));
  const stale = await next();
  f.begin('/orders');
  await assert.rejects(f.list(stale));
  const wrong = await next();
  await assert.rejects(f.list({ ...wrong, since_seq: 1 }));
  await assert.rejects(f.list(wrong));
  const expired = await next();
  f.ring.observationFor('b').ticket.time -= 12001;
  await assert.rejects(f.list(expired));
  const replaced = await next();
  await next();
  await assert.rejects(f.list(replaced));
  f.ctx.profile = async () => {
    f.page.emit('framenavigated', f.frame);
    return {};
  };
  await assert.rejects(f.profile());
});

test('bounded native index survives display clipping, records loss and ignores pre-window gaps', async () => {
  const f = fixture();
  for (let i = 1; i <= 30; i++) await f.respond(f.begin('/orders' + i));
  const snapshot = await f.pair();
  assert.equal(snapshot.apis.length, 20);
  assert.equal(snapshot.observation.truncated, true);
  assert.equal(snapshot.candidates.length, 30);
  for (const path of ['/orders1', '/orders10']) {
    const preferred = await f.pair({ preferred_get_path: path });
    assert.equal(preferred.apis.length, 20);
    assert.equal(preferred.apis[0].urlPath, path);
    assert.deepEqual(preferred.candidates, snapshot.candidates);
  }
  await assert.rejects(f.profile({ preferred_get_path: '/orders1?filter=secret' }));
  const profile = await f.profile({ preferred_get_path: '/orders1' });
  await assert.rejects(f.list({ preferred_get_path: '/orders10', observation_id: profile.observation.observation_id }));
  assert.equal(snapshot.observation.incomplete, false);
  const base = await f.list({ baseline_only: true });
  await f.respond(f.begin('/orders31'));
  const missing = await f.pair({ preferred_get_path: '/orders2' });
  assert.equal(missing.observation.incomplete, true);
  assert.ok(missing.candidates.some(api => api.urlPath === '/orders2'));
  assert.ok(!missing.apis.some(api => api.urlPath === '/orders2'));
  const newer = await f.pair({ bindingId: base.bindingId, since_seq: base.seq, since_start_seq: base.startSeq });
  assert.equal(newer.observation.incomplete, false);
  assert.equal(newer.candidates.length, 1);
});

test('reattachment and close retire all old listeners and pending tickets', async () => {
  const f = fixture();
  const counts = () => Object.fromEntries(f.page.eventNames().map(name => [name, f.page.listenerCount(name)]));
  const initial = counts();
  for (let i = 0; i < 100; ++i) {
    const previous = f.ring.observationFor('b');
    await previous.read('workbench_page_profile', version, { ...f.ctx, current: () => true });
    f.ring.attachPage(f.page, 'b');
    assert.equal(previous.ticket, null);
    assert.deepEqual(counts(), initial);
  }
  f.page.emit('close');
  assert.deepEqual(counts(), {});
  assert.ok(!f.ring.observationFor('b'));
});

test('latest main-frame start fences an earlier body through failures, frames and conflicts', async () => {
  const f = fixture();
  const a = f.begin('/orders?q=a');
  await f.respond(f.begin('/orders?q=b'));
  await f.respond(a);
  await f.respond(f.begin('/orders?q=c', {}));
  assert.deepEqual((await f.pair()).candidates.map(x => x.currentQuery), [false, true]);
  const failed = f.begin('/orders?q=a');
  const pending = await f.pair();
  assert.equal(pending.observation.pending, true);
  assert.ok(pending.candidates.every(x => !x.currentQuery));
  f.page.emit('requestfailed', failed);
  const lost = await f.pair();
  assert.equal(lost.observation.pending, false);
  assert.equal(lost.observation.incomplete, true);
  await f.respond(f.begin('/empty'), { total: 0, rows: [] });
  await f.respond(f.begin('/bad'), { total: 1, data: { rows: [], total: 0 } });
  const { candidates } = await f.pair();
  assert.equal(candidates[0].verifiedEmpty, false);
  assert.equal(candidates[0].totalConflict, true);
  assert.equal(candidates[1].verifiedEmpty, true);
});

test('same URL POST changes, GET size and repeated filters invalidate without exposing request bodies', async () => {
  const f = fixture();
  for (const filter of ['department-A', 'department-B', 'department-A']) {
    const request = { method: () => 'POST', url: () => origin + '/reports', frame: () => f.frame,
      postData: () => JSON.stringify({ filter, page: 1 }) };
    f.page.emit('request', request);
    await f.respond(request);
  }
  for (const q of ['page=1&rows=10', 'page=2&rows=10', 'page=2&rows=20', 'page=2&rows=20&rows=10']) {
    await f.respond(f.begin('/orders?' + q));
  }
  const snapshot = await f.pair();
  assert.deepEqual(snapshot.candidates.map(c => c.queryGeneration), [5, 4, 3, 3, 3, 2, 1]);
  assert.ok(!JSON.stringify(snapshot).includes('department-'));
});

test('old document or attachment cannot write a delayed body into a new page', async () => {
  const f = fixture();
  for (const reattach of [false, true]) {
    let resolve;
    const body = new Promise(done => { resolve = done; });
    const delayed = f.respond(f.begin('/orders'), body);
    const base = await f.list({ baseline_only: true });
    if (reattach) {
      const g = fixture(f.ring);
      assert.equal(f.page.listenerCount('response'), 0);
      assert.equal(g.page.listenerCount('response'), 1);
      assert.notEqual((await g.list({ baseline_only: true })).bindingId, base.bindingId);
      await assert.rejects(f.profile());
    } else {
      f.page.emit('framenavigated', f.frame);
    }
    resolve({ rows: [{ id: 123 }] });
    await delayed;
    assert.equal(f.ring.listApis('b').length, 0);
  }
});

test('overloaded response readers retain a gap after draining and isolate the next window', async () => {
  const f = fixture();
  const held = Promise.withResolvers();
  const reading = Array.from({ length: 8 }, (_, i) => f.respond(f.begin('/busy/' + i), held.promise));
  await f.respond(f.begin('/overflow'));
  const during = await f.pair();
  assert.ok(during.observation.pending && during.observation.incomplete);
  held.resolve({ rows: [{ id: 1 }], total: 1 });
  await Promise.all(reading);
  const drained = await f.pair();
  assert.equal(drained.candidates.length, 8);
  assert.ok(!drained.observation.pending && drained.observation.incomplete);
  const base = await f.list({ baseline_only: true });
  await f.respond(f.begin('/new'));
  const fresh = await f.pair({ bindingId: base.bindingId, since_seq: base.seq, since_start_seq: base.startSeq });
  assert.deepEqual(fresh.candidates.map(c => c.urlPath), ['/new']);
  assert.equal(fresh.observation.incomplete, false);
});

test('a failed body, path-map reset and byte eviction never produce a complete negative', async () => {
  const f = fixture();
  await f.respond(f.begin('/large'), { rows: [{ value: 'x'.repeat(2 * 1024 * 1024) }] });
  assert.equal((await f.pair()).observation.incomplete, true);
  f.page.emit('framenavigated', f.frame);
  for (let i = 0; i < 257; i++) f.begin('/api/' + i);
  assert.equal((await f.pair()).observation.incomplete, true);
  f.page.emit('framenavigated', f.frame);
  for (let i = 0; i < 9; i++) {
    await f.respond(f.begin('/large/' + i), { rows: [{ value: 'x'.repeat(1900000) }] });
  }
  assert.equal(f.ring.getAllRecords('b').length, 8);
  assert.equal((await f.pair()).observation.incomplete, true);
  f.page.emit('close');
  assert.equal(f.page.listenerCount('request'), 0);
  assert.equal(f.ring.getAllRecords('b').length, 0);
});

test('page claims cannot mint native IDs and cross-origin or redirected responses are not candidates', async () => {
  const f = fixture();
  f.ctx.taps = async () => [{ reqId: 'cdp-api-1' }, { reqId: 'tap', urlPath: '/orders', paginatable: true }];
  const redirected = f.begin('/orders');
  redirected.redirectedFrom = () => ({ url: () => 'https://outside.test/start' });
  await f.respond(redirected);
  const snapshot = await f.pair();
  assert.deepEqual(snapshot.candidates, []);
  assert.equal(snapshot.observation.incomplete, true);
  assert.deepEqual(snapshot.apis.map(x => [x.reqId, x.source, x.paginatable]), [['tap', 'page_tap', false]]);
});
