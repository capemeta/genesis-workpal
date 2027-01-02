'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { EventEmitter, once } = require('node:events');
const http = require('node:http');
const {
  createNetworkRingCollector, executeBoundSource,
} = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');

function syntheticPage() {
  const frame = {};
  return Object.assign(new EventEmitter(), {
    url: () => 'https://example.test/main', mainFrame: () => frame, isClosed: () => false,
  });
}

function fixture(page = syntheticPage()) {
  const target = 'b';
  const origin = new URL(page.url()).origin;
  const origins = new Set([origin]);
  const ring = createNetworkRingCollector(origins);
  ring.attachPage(page, target);
  const state = ring.observationFor(target);
  const ctx = {
    page, origins, ring, target, current: () => state === ring.observationFor(target), policy: 'guided_auto',
    profile: async apis => ({ apis, page_state: 'ready' }), taps: async () => [],
  };

  async function catalog(options = {}) {
    const args = { observation_version: 1, ...options };
    const profile = await state.read('workbench_page_profile', args, ctx);
    return state.read('workbench_list_apis', { ...args, observation_id: profile.observation.observation_id }, ctx);
  }
  function begin(body, { type = 'application/json', path = '/orders', frame = page.mainFrame() } = {}) {
    const request = {
      method: () => 'POST', url: () => origin + path, frame: () => frame, resourceType: () => 'fetch',
      postData: () => typeof body === 'string' ? body : JSON.stringify(body),
      headers: () => ({ 'content-type': type }),
    };
    page.emit('request', request);
    return request;
  }
  async function respond(request, body) {
    await page.listeners('response')[0]({
      request: () => request, url: request.url, status: () => 200,
      headers: () => ({ 'content-type': 'application/json' }), text: async () => JSON.stringify(body),
    });
    return ring.getAllRecords(target).at(-1)?.reqId;
  }
  function read([head, ...rest], extra = {}) {
    const rec = ring.getApiRecord(target, head);
    return executeBoundSource('workbench_capture_api', {
      observation_version: 1, routeKey: state.routeKey, bindingId: state.bindingId, req_id: head,
      expected_path: '/orders', expected_method: 'POST', expected_document_generation: rec?.documentGeneration,
      expected_start_seq: rec?.startSeq, expected_query_generation: rec?.queryGeneration,
      expected_query_scope_digest: rec?.queryScopeDigest, items_path: rec?.itemsPath,
      scope_filters: { team: 'A' }, record_key: 'id', fetch_all_pages: false,
      ...(rest.length ? { observed_page_ids: rest } : {}), ...extra,
    }, ctx);
  }
  return { page, ring, ctx, begin, respond, read, catalog };
}

const body = page => ({ page, team: 'A' });
const rows = (id, total = 2) => ({ rows: [{ id }], total });
const chains = catalog => catalog.candidates.filter(c => c.observed_ids).map(c => c.observed_ids);

test('a late first response stays stale alone, while the full sequence is read in start order', async () => {
  const f = fixture();
  const first = f.begin(body(1));
  const second = f.begin(body(2));
  const b = await f.respond(second, rows(2));
  const a = await f.respond(first, rows(1));
  const catalog = await f.catalog();
  assert.deepEqual(chains(catalog), [[a, b]]);
  assert.equal(catalog.candidates.find(c => c.reqId === a).currentQuery, false);
  assert.deepEqual(catalog.apis.map(c => c.reqId), [b]);
  assert.equal((await f.read([a])).ok, false);
  assert.equal((await f.read([b, a])).ok, false);
  const read = await f.read([a, b]);
  assert.deepEqual(read.records, [{ id: 1 }, { id: 2 }], JSON.stringify(read));
  assert.equal(read.pages_fetched, 2);
  for (const opts of [
    { page_param: 'offset' }, { scope_filters: { team: 'B' } }, { fetch_all_pages: true },
    { max_records: 1 }, { max_pages: 1 }, { observed_page_ids: [b, b] }, { stream_pages: true },
  ]) assert.equal((await f.read([a, b], opts)).ok, false, JSON.stringify(opts));
  // A failed latest start invalidates all previous tails, even at the final identity checkpoint.
  let checks = 0;
  f.ctx.identity = async () => {
    if (++checks === 2) f.page.emit('requestfailed', f.begin(body(3)));
    return true;
  };
  assert.equal((await f.read([a, b])).ok, false);
  assert.deepEqual(chains(await f.catalog()), []);
});

test('unseen or omitted starts, a restart, and a baseline inside the series cannot be spliced', async () => {
  for (const mode of ['pending', 'failed', 'wrong team', 'restart', 'duplicate', 'unsupported']) {
    const f = fixture();
    const a = await f.respond(f.begin(body(1)), rows(1));
    const gap = f.begin(mode === 'restart' ? body(1) : mode === 'wrong team' ? { page: 2, team: 'B' } :
      mode === 'unsupported' ? { team: 'A' } : body(2));
    if (mode === 'failed') f.page.emit('requestfailed', gap);
    if (!['pending', 'failed'].includes(mode)) await f.respond(gap, rows(1));
    const b = await f.respond(f.begin(body(2)), rows(2));
    assert.equal((await f.read([a, b])).ok, false, mode);
    if (mode !== 'restart') assert.deepEqual(chains(await f.catalog()), [], mode);
  }
  const f = fixture();
  const a = await f.respond(f.begin(body(1)), rows(1, 4));
  const base = f.ring.cursors();
  const b = await f.respond(f.begin(body(2)), rows(2, 4));
  const c = await f.respond(f.begin(body(3)), rows(3, 4));
  assert.deepEqual(chains(await f.catalog()), [[a, b, c]]);
  assert.deepEqual(chains(await f.catalog({
    bindingId: f.ring.observationFor('b').bindingId, since_seq: base.seq, since_start_seq: base.startSeq,
  })), []);
  for (const ids of [[a, b], [a, c], [b, c]]) assert.equal((await f.read(ids)).ok, false);
  assert.equal((await f.read([a, b, c])).coverage.traversal, 'interrupted');
});

test('fixed structure, typed positions, response totals and terminal signals must agree', async () => {
  const form = { type: 'application/x-www-form-urlencoded; charset=UTF-8' };
  for (const [head, tail, opts, first, second] of [
    [body(1), body(3)], [body(1), body('2')], [body(1), { page: 2, team: 'B' }],
    [{ ...body(1), size: 1 }, { ...body(2), size: 2 }],
    [{ ...body(1), sort: 'asc' }, { ...body(2), sort: 'desc' }],
    [{ ...body(1), offset: 0 }, { ...body(2), offset: 1 }],
    ['{"pa\\u0067e":0,"page":1,"team":"A"}', body(2)],
    ['page=1&team=B&team=A', 'page=2&team=A', form], ['page=1&team=%ZZ', 'page=2&team=%ZZ', form],
    [body(1), body(2), { path: '/orders?page=1' }], [body(1), body(2), { type: 'text/plain' }],
    [body(1), body(2), {}, rows(1, 1)], [body(1), body(2), {}, rows(1, 3)],
    [body(1), body(2), {}, rows(1), { ...rows(2), hasMore: true }],
    [body(1), body(2), {}, rows(1), { ...rows(2), errors: [{ code: 1 }] }],
    [body(1), body(2), {}, { rows: [], total: 2 }],
  ]) {
    const f = fixture();
    const a = await f.respond(f.begin(head, opts), first || rows(1));
    const b = await f.respond(f.begin(tail, opts), second || rows(2));
    assert.deepEqual(chains(await f.catalog()), [], JSON.stringify([head, tail, opts, first, second]));
    assert.equal((await f.read([a, b])).ok, false);
  }
  const f = fixture();
  const a = await f.respond(f.begin('offset=0&team=A', form), { rows: [{ id: 1 }, { id: 2 }], total: 3 });
  const b = await f.respond(f.begin('team=A&offset=2', form), rows(3, 3));
  assert.deepEqual(chains(await f.catalog()), [[a, b]]);
  assert.equal((await f.read([a, b])).records.length, 3);
});

test('Relay links use the previous endCursor and preserve the operation, with no token in the catalog', async () => {
  const token = 'local-cursor';
  const gql = (after, operationName = 'Orders') => ({ operationName, variables: { after, team: 'A' } });
  const result = (id, endCursor, hasNextPage) => ({
    data: { orders: { nodes: [{ id }], totalCount: 2, pageInfo: { endCursor, hasNextPage } } },
  });
  for (const [next, ok] of [[gql(token), true], [gql('wrong'), false], [gql(token, 'Other'), false]]) {
    const f = fixture();
    const a = await f.respond(f.begin(gql(null)), result(1, token, true));
    const b = await f.respond(f.begin(next), result(2, 'last', false));
    const catalog = await f.catalog();
    assert.deepEqual(chains(catalog), ok ? [[a, b]] : []);
    assert.ok(!JSON.stringify(catalog).includes(token));
    const read = await f.read([a, b]);
    assert.equal(read.ok, ok);
    if (ok) {
      assert.equal(catalog.candidates[0].detectedPageParam, 'after');
      assert.equal(read.items_path, 'data.orders.nodes');
    }
  }
});

test('the ring retains at most 30 members and never guesses a missing first page', async () => {
  const f = fixture();
  const ids = [];
  for (let i = 1; i <= 30; ++i) ids.push(await f.respond(f.begin(body(i)), rows(i, 31)));
  assert.deepEqual(chains(await f.catalog()), [ids]);
  assert.equal((await f.read(ids)).records.length, 30);
  ids.push(await f.respond(f.begin(body(31)), rows(31, 31)));
  assert.deepEqual(chains(await f.catalog()), []);
  assert.equal((await f.read(ids)).ok, false);
  assert.equal((await f.read(ids.slice(1))).ok, false);
});

test('real Chromium observes only the two site POST requests and never replays either', {
  skip: !process.env.SWARM_TEST_PLAYWRIGHT, timeout: 30000,
}, async t => {
  const { chromium } = require(process.env.SWARM_TEST_PLAYWRIGHT);
  let hits = 0;
  const server = http.createServer((req, res) => {
    req.resume();
    if (req.method === 'POST') {
      res.setHeader('content-type', 'application/json');
      res.end(JSON.stringify(rows(++hits)));
    } else {
      res.setHeader('content-type', 'text/html');
      res.end('<title>orders</title>');
    }
  });
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  t.after(() => { server.close(); server.closeAllConnections(); });
  const browser = await chromium.launch({ executablePath: process.env.SWARM_TEST_BROWSER });
  t.after(() => browser.close());
  const page = await browser.newPage();
  await page.goto('http://127.0.0.1:' + server.address().port);
  const f = fixture(page);
  await page.evaluate(async requests => {
    for (const request of requests) {
      const response = await fetch('/orders', {
        method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(request),
      });
      await response.json();
    }
  }, [body(1), body(2)]);
  for (let i = 0; i < 100 && f.ring.getAllRecords('b').length < 2; ++i) await page.waitForTimeout(25);
  const catalog = await f.catalog();
  const ids = [...catalog.candidates].sort((x, y) => x.startSeq - y.startSeq).map(c => c.reqId);
  assert.equal(ids.length, 2);
  assert.deepEqual(chains(catalog), [ids]);
  assert.deepEqual((await f.read(ids)).records, [{ id: 1 }, { id: 2 }]);
  assert.equal((await f.read(ids, { fetch_all_pages: true })).ok, false);
  assert.equal(hits, 2);
});
