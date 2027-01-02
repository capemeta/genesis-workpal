'use strict';

// SWARM_TEST_MODULES points to the installed Playwright dependency.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const http = require('node:http');
const { once } = require('node:events');
const { resolve } = require('node:path');
const { createHash } = require('node:crypto');
const { setTimeout: sleep } = require('node:timers/promises');
const {
  captureApiDataset, captureScopedScreenshotData, collectPaginatedTable, createNetworkRingCollector, readVisibleTable,
} = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');

async function startSystem(handler) {
  const server = http.createServer(handler);
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  return { server, origin: `http://127.0.0.1:${server.address().port}` };
}

function serveSnapshot(req, res, kind) {
  const url = new URL(req.url, 'http://test');
  const cursor = kind === 'cursor';
  const arg = cursor ? 'cursor' : 'page';
  const scenario = url.searchParams.get('team') || 'normal';
  const number = cursor ? (url.searchParams.has('cursor') ? 2 : 1) : Number(url.searchParams.get('page') || 1);
  if (url.pathname === '/') {
    const query = new URLSearchParams({ team: scenario, ...(!cursor ? { page: '1' } : {}) });
    res.setHeader('Content-Type', 'text/html; charset=utf-8');
    res.end(`<main>${kind}</main><script>fetch(${JSON.stringify('/api?' + query)}).then(r => r.json())</script>`);
    return;
  }
  if (url.pathname !== '/api') { res.writeHead(404); res.end(); return; }
  const second = number === 2;
  if (second && scenario === 'offline') {
    req.socket.destroy();
    return;
  }
  if (second && scenario === 'revoke') {
    res.writeHead(403);
    res.end();
    return;
  }
  if (second && scenario === 'login') {
    res.setHeader('Content-Type', 'text/html');
    res.end('<main>Sign in</main>');
    return;
  }
  let ids = second ? ['003'] : ['001', '002'];
  if (second && scenario === 'repeat') ids = ['002'];
  if (second && ['swap', 'same-version-swap'].includes(scenario)) ids = ['004'];
  if (scenario === 'empty') ids = [];
  const items = ids.map(id => cursor ? { ticket: { id }, state: 'open' } : { id, count: 1 });
  const evidence = {
    snapshot: second && scenario === 'swap' ? 'different-version-with-same-total' : 'ledger-v1',
    items_path: cursor ? 'result.nodes' : 'data.rows',
    key: cursor ? 'ticket.id' : 'id',
    grain: cursor ? 'ticket' : 'order',
    key_digest: createHash('sha256').update(JSON.stringify(scenario === 'empty' ? [] : ['001', '002', '003'])).digest('hex'),
    filters: { team: scenario === 'hidden' ? 'other-team' : scenario },
    start_row: second ? (scenario === 'gap' ? 3 : 2) : 0,
    next: scenario === 'empty' ? null : second ? (scenario === 'loop' ? 'c2' : null) : (cursor ? 'c2' : '2'),
    total: cursor ? null : scenario === 'empty' ? 0 : 3,
  };
  const body = cursor ? { result: { nodes: items } } : { data: { rows: items, total: evidence.total } };
  if (scenario === 'drift') body.total = second ? 3 : 20;
  if (scenario === 'vanished' && !second) body.totalCount = 20;
  if (scenario === 'first-only' && !second) body.totalCount = 3;
  if (scenario === 'next-terminal' && second) body.nextCursor = 'more';
  if (scenario === 'next-wrong') body.next_cursor = second ? null : 'wrong-key';
  if (scenario === 'relay') body.result.pageInfo = { hasNextPage: !second, endCursor: second ? 'last' : 'c2' };
  if (scenario === 'envelope-mix' && second) body.pageInfo = { hasNextPage: true };
  if (scenario === 'lost-key' && second) items[0] = { ...items[0], ['__proto__']: 'business field' };
  if (second && scenario === 'business-error') body.errors = [{ message: 'partial' }];
  if (second && scenario === 'total-disagrees') body.data.total = 4;
  if (second && scenario === 'nested-error') body.data.success = false;
  if (scenario !== 'legacy') res.setHeader('X-WorkPal-Collection', '1');
  res.setHeader('Content-Type', 'application/json');
  res.end(JSON.stringify({ ...body, workpal_collection: evidence }));
}

function serveUi(req, res) {
  const url = new URL(req.url, 'http://test');
  res.setHeader('Content-Type', 'text/html; charset=utf-8');
  if (url.pathname === '/virtual') {
    res.end(`<div role="grid" aria-rowcount="500"><div role="row" aria-rowindex="1"><div role="columnheader">SKU</div></div>
      <div role="row" aria-rowindex="201"><div role="gridcell">A</div></div>
      <div role="row" aria-rowindex="202"><div role="gridcell">B</div></div></div>`);
    return;
  }
  const second = url.searchParams.get('page') === '2';
  const jump = url.searchParams.has('jump');
  const current = second ? (jump ? 3 : 2) : 1;
  const key = second ? (url.searchParams.has('overlap') ? '002' : '003') : '001';
  const next = new URL(url);
  next.searchParams.set('page', '2');
  res.end(`<table><thead><tr><th>Order</th><th>Status</th></tr></thead><tbody>
    <tr><td>${key}</td><td>Open</td></tr>${second ? '' : '<tr><td>002</td><td>Open</td></tr>'}</tbody></table>
    <p>Page ${current} of ${jump ? 3 : 2}, 3 records</p><nav class="pagination"><span aria-current="page">${current}</span>
    ${second ? '' : `<a rel="next" href="${next.pathname + next.search}">Next</a>`}
    ${url.searchParams.has('ambiguous') ? '<a rel="next" href="/other">Next other table</a>' : ''}</nav>`);
}

async function observedApi(page, ring, start, team) {
  await page.goto(start + '/?team=' + team);
  for (let count = 0; count < 80; count++) {
    const match = ring.listApis('fixture', '/api?').find(item => item.urlPath.includes('team=' + team));
    if (match) return match.reqId;
    await sleep(25);
  }
  throw new Error('The fixture did not expose its JSON response');
}

test('real Chromium collects numbered orders and cursor tickets, with separate controls for unstable or uncertain sources',
  { timeout: 55000 }, async () => {
    const { chromium } = require(resolve(process.env.SWARM_TEST_MODULES, 'playwright'));
    const orders = await startSystem((req, res) => serveSnapshot(req, res, 'numbered'));
    const tickets = await startSystem((req, res) => serveSnapshot(req, res, 'cursor'));
    let browser;
    try {
      browser = await chromium.launch({ executablePath: process.env.WORKPAL_TEST_CHROMIUM || undefined });
      async function collect(system, scenario, options = {}) {
        const context = await browser.newContext();
        const page = await context.newPage();
        const origins = new Set([system.origin]);
        const ring = createNetworkRingCollector(origins);
        ring.attachPage(page, 'fixture');
        try {
          const reqId = await observedApi(page, ring, system.origin, scenario);
          const args = {
            req_id: reqId, fetch_all_pages: true,
            items_path: system === tickets ? 'result.nodes' : 'data.rows',
            page_param: system === tickets ? 'cursor' : 'page',
            scope_filters: { team: scenario }, ...options,
          };
          for (let step = 0; step < 5; step++) {
            const result = await captureApiDataset(page, ring, 'fixture', args, origins, 'guided_auto');
            if (!result.continuation) return result;
            args.continuation = result.continuation;
          }
          assert.fail('Unexpected extra continuation');
        } finally {
          await context.close();
        }
      }
      const numbered = await collect(orders, 'normal');
      assert.deepEqual(numbered.records.map(x => x.id), ['001', '002', '003']);
      assert.equal(numbered.coverage.status, 'complete');
      assert.deepEqual(numbered.collection.page_rows, [2, 1]);
      const paged = await collect(tickets, 'normal');
      assert.deepEqual(paged.records.map(x => x.ticket.id), ['001', '002', '003']);
      assert.equal(paged.coverage.status, 'complete');
      assert.equal(paged.coverage.expected_rows, undefined);
      for (const stream_pages of [false, true]) {
        for (const scenario of ['drift', 'vanished', 'next-terminal', 'next-wrong', 'envelope-mix']) {
          const result = await collect(tickets, scenario, { stream_pages });
          assert.equal(result.error || result.coverage.reason, 'COLLECTION_TOTAL_CONFLICT', scenario);
          assert.notEqual(result.coverage?.status, 'complete');
          if (result.collection) assert.equal(result.collection.terminated, false);
          if (scenario === 'drift') {
            assert.equal(result.coverage.expected_rows, 20);
            assert.equal(result.coverage.conflicting_rows, 3);
            assert.equal(result.coverage.conflicting_page, 2);
          }
        }
        const control = await collect(tickets, 'first-only', { stream_pages });
        assert.equal(control.coverage.status, 'complete');
        assert.equal(control.coverage.expected_rows, 3);
        assert.deepEqual(control.collection.scope_values, { team: 'first-only' });
        assert.equal(control.collection.items_path, 'result.nodes');
        assert.equal(control.collection.scope_digest, createHash('sha256').update(
          JSON.stringify([tickets.origin, '/api', 'result.nodes', [['team', 'first-only']]])
        ).digest('hex'));
        assert.equal((await collect(tickets, 'relay', { stream_pages })).coverage.status, 'complete');
        assert.equal((await collect(tickets, 'lost-key', { stream_pages })).coverage.status, 'partial');
        assert.equal((await collect(tickets, 'same-version-swap', { stream_pages })).coverage.reason,
          'COLLECTION_KEY_SET_CONFLICT');
        assert.equal((await collect(orders, 'next-terminal', { stream_pages })).coverage.reason,
          'COLLECTION_TOTAL_CONFLICT');
      }
      for (const team of ['Bearer-test-authentication', '123456789012345678', 'a'.repeat(81)]) {
        const filtered = await collect(orders, team);
        assert.deepEqual(filtered.collection.scope_fields, ['team']);
        assert.equal(filtered.collection.scope_values, undefined);
      }
      const empty = await collect(orders, 'empty');
      assert.deepEqual(empty.records, []);
      assert.equal(empty.coverage.status, 'complete');
      assert.equal(empty.coverage.expected_rows, 0);
      for (const [scenario, reason] of [
        ['business-error', 'COLLECTION_RESPONSE_INVALID'], ['nested-error', 'COLLECTION_RESPONSE_INVALID'],
        ['total-disagrees', 'COLLECTION_TOTAL_CONFLICT'],
        ['swap', 'COLLECTION_SNAPSHOT_CHANGED'], ['gap', 'COLLECTION_PAGE_GAP'],
        ['repeat', 'COLLECTION_DUPLICATE_KEY'], ['login', 'COLLECTION_SOURCE_REJECTED'],
      ]) {
        const partial = await collect(orders, scenario);
        assert.equal(partial.coverage.status, 'partial', scenario);
        assert.equal(partial.coverage.reason, reason, scenario);
        assert.deepEqual(partial.records.map(x => x.id), ['001', '002'], scenario);
      }
      const loop = await collect(tickets, 'loop');
      assert.equal(loop.coverage.reason, 'CURSOR_LOOP');
      assert.equal(loop.coverage.status, 'partial');
      const sameVersion = await collect(orders, 'same-version-swap');
      assert.equal(sameVersion.coverage.status, 'partial');
      assert.equal(sameVersion.coverage.reason, 'COLLECTION_KEY_SET_CONFLICT');
      assert.equal((await collect(orders, 'normal', { scope_filters: {} })).error, 'COLLECTION_SCOPE_MISMATCH');
      assert.equal((await collect(orders, 'hidden')).error, 'COLLECTION_SCOPE_MISMATCH');
      assert.equal((await collect(orders, 'normal', { max_pages: 1 })).coverage.reason, 'PAGE_LIMIT_REACHED');
      assert.equal((await collect(orders, 'normal', { max_records: 2 })).coverage.reason, 'ROW_LIMIT_REACHED');
      const legacy = await collect(orders, 'legacy');
      assert.equal(legacy.records.length, 3);
      assert.equal(legacy.coverage.status, 'unknown');
    } finally {
      await browser?.close();
      orders.server.close();
      tickets.server.close();
    }
  });

test('real Chromium separates DOM pagination, skipped pages and a virtual viewport', { timeout: 25000 }, async () => {
  const { chromium } = require(resolve(process.env.SWARM_TEST_MODULES, 'playwright'));
  const ui = await startSystem(serveUi);
  let browser;
  try {
    browser = await chromium.launch({ executablePath: process.env.WORKPAL_TEST_CHROMIUM || undefined });
    const page = await browser.newPage();
    const allowed = new Set([ui.origin]);
    await page.goto(ui.origin + '/orders');
    const dom = await collectPaginatedTable(page, { record_key: 'Order' }, allowed);
    assert.deepEqual(dom.records.map(row => row.Order), ['001', '002', '003']);
    assert.notEqual(dom.coverage.status, 'complete');
    await page.goto(ui.origin + '/orders?jump=1');
    const gap = await collectPaginatedTable(page, {}, allowed);
    assert.equal(gap.coverage.reason, 'COLLECTION_PAGE_GAP');
    assert.equal(gap.records.length, 2);
    await page.goto(ui.origin + '/orders?ambiguous=1');
    const ambiguous = await collectPaginatedTable(page, {}, allowed);
    assert.equal(ambiguous.coverage.reason, 'COLLECTION_NEXT_AMBIGUOUS');
    assert.equal(ambiguous.pages_fetched, 1);
    await page.goto(ui.origin + '/orders?overlap=1');
    const dup = await collectPaginatedTable(page, { record_key: 'Order' }, allowed);
    assert.equal(dup.coverage.reason, 'COLLECTION_DUPLICATE_KEY');
    assert.equal(dup.coverage.distinct_keys, 2);
    await page.goto(ui.origin + '/virtual');
    const view = await readVisibleTable(page, 1, allowed, ['SKU']);
    assert.equal(view.virtual, true);
    const collected = await collectPaginatedTable(page, { required_headers: ['SKU'] }, allowed);
    assert.deepEqual(collected.records.map(row => row.SKU), ['A', 'B']);
    assert.equal(collected.coverage.reason, 'VIRTUAL_VIEWPORT_ONLY');
    assert.equal(collected.coverage.status, 'partial');
  } finally {
    await browser?.close();
    ui.server.close();
  }
});

test('BS-1 and BS-2b separate declarations, shared cells and page evidence', async t => {
  const { chromium } = require(resolve(process.env.SWARM_TEST_MODULES, 'playwright'));
  const browser = await chromium.launch({ executablePath: process.env.WORKPAL_TEST_CHROMIUM || undefined });
  t.after(() => browser.close());
  const page = await browser.newPage();
  const origin = 'https://orders.invalid';
  const allowed = new Set([origin]);
  const head = '<table><thead><tr><th>ID</th><th>Amount</th></tr></thead>';
  const rows = '<tbody><tr><td>A</td><td>100</td></tr><tr><td>B</td><td>80</td></tr></tbody>';
  const merged = '<tbody><tr><td>A</td><td rowspan="2">100</td></tr><tr><td>B</td></tr></tbody>';
  const pages = '<nav>Page 1 of 1, 2 records</nav>';
  const read = (args = {}) => collectPaginatedTable(page, { record_key: 'ID', ...args }, allowed);
  const single = () => readVisibleTable(page, 1, allowed, []);
  const total = () => read({ mode: 'page_total' });
  let html = head + rows + '</table>';
  await page.route('**/*', route => route.fulfill({ contentType: 'text/html', body: html }));
  await page.goto(origin + '/orders');
  for (const invalid of ['Total 100 USD', 'Total 1,23 records', 'Total 1.2 records', 'Total -2 records',
    'Total 9007199254740992 records', 'Total 0 records', '<span>Total</span><div>2 records</div>',
    '<span hidden>Total 2 records</span>', '<span>Total 2 records</span> USD']) {
    await page.setContent(html + '<div>' + invalid + '</div>');
    assert.equal((await total()).error, 'FULL_SCOPE_UNVERIFIED', invalid);
  }
  const footer = '<tfoot><tr><td>Total</td><td>180</td></tr></tfoot>';
  await page.setContent(head + rows + footer + '</table>');
  assert.equal((await read()).coverage.expected_rows, undefined);
  await page.setContent(head + rows + footer + '</table>' + pages);
  assert.equal((await read()).coverage.expected_rows, 2);
  await page.setContent(head + rows + '<tfoot><tr><td colspan="2">' + pages + '</td></tr></tfoot></table>');
  assert.equal((await total()).coverage.expected_rows, 2);
  await page.setContent(html + '<div class="pagination"><span aria-current="page">3</span>Total 22 records</div>');
  assert.equal((await single()).page_evidence, undefined);
  assert.equal((await total()).coverage.expected_rows, 22);
  await page.setContent(html + '<nav data-for-table="other">Total 99 records</nav>');
  assert.equal((await total()).error, 'FULL_SCOPE_UNVERIFIED');
  await page.setContent(html + '<div class="pager" aria-controls="other"><span>Total 99 records</span></div>' +
    '<nav aria-controls="other">Total 88 records</nav><p>Total 2 records</p>');
  assert.equal((await total()).coverage.expected_rows, 2);
  await page.setContent(html + '<span aria-controls="other">Total 99 records</span>');
  assert.equal((await total()).error, 'FULL_SCOPE_UNVERIFIED');
  await page.setContent(html + '<nav>Page 1 of 2, 2 records <a rel="next" href="?page=2">Next</a></nav>');
  assert.equal((await read()).error, 'COLLECTION_TOTAL_CONFLICT');
  await page.setContent(html + '<p>Total <strong>1,000</strong> records</p>');
  assert.equal((await total()).coverage.expected_rows, 1000);
  await page.setContent(html + pages + '<p>Total 99 records</p>');
  assert.equal((await read()).error, 'COLLECTION_TOTAL_CONFLICT');
  await page.setContent(head + merged + '</table>' + pages);
  assert.equal((await single()).error, 'TABLE_ROWS_UNSUPPORTED');
  assert.equal((await read()).error, 'TABLE_ROWS_UNSUPPORTED');
  assert.equal((await read({ mode: 'project', columns: ['Amount'] })).error, 'TABLE_ROWS_UNSUPPORTED');
  assert.equal((await read({ mode: 'project', columns: ['ID'], required_headers: ['Amount'] })).error, 'TABLE_ROWS_UNSUPPORTED');
  assert.equal((await read({ mode: 'count', record_key: 'Amount' })).error, 'TABLE_ROWS_UNSUPPORTED');
  assert.equal((await read({ mode: 'count', record_key: undefined })).error, 'TABLE_ROWS_UNSUPPORTED');
  const projected = await read({ mode: 'project', columns: ['ID'] });
  assert.deepEqual(projected.records, [{ ID: 'A' }, { ID: 'B' }]);
  assert.equal(JSON.stringify(projected).includes('sharedColumns'), false);
  const count = await read({ mode: 'count' });
  assert.deepEqual(count.records, []);
  assert.equal(count.coverage.distinct_keys, 2);
  for (const bad of [merged.replace('rowspan="2"', 'rowspan="0"'), merged.replace('rowspan="2"', 'rowspan="bad"'),
    rows.replace('<td>100', '<td hidden>100'), rows.replace('<td>100', '<td colspan="2">100'),
    rows.replace('<td>100', '<td aria-colindex="3">100'), rows.replace('<td>100', '<td aria-rowspan="2">100'),
    merged.replace('<tr><td>B', '<tr hidden><td>C</td></tr><tr><td>B')]) {
    await page.setContent(head + bad + '</table>');
    assert.equal((await read({ mode: 'count' })).error, 'TABLE_ROWS_UNSUPPORTED');
  }
  await page.setContent('<div role="grid" aria-colcount="3"><div role="row"><span role="columnheader">ID</span>' +
    '<span role="columnheader" aria-colindex="3">Amount</span></div><div role="row"><span role="gridcell">A</span>' +
    '<span role="gridcell" aria-colindex="3">100</span></div></div>');
  assert.equal((await single()).error, 'TABLE_HEADERS_UNSUPPORTED');
  html = head + rows + '</table><nav>Page 1 of 2, 4 records <a rel="next" href="?page=2">Next</a></nav>';
  await page.unroute('**/*');
  await page.route('**/*', route => route.fulfill({ contentType: 'text/html',
    body: route.request().url().includes('page=2') ? head + merged.replace('>A<', '>C<').replace('>B<', '>D<') +
      '</table><nav>Page 2 of 2, 4 records</nav>' : html }));
  await page.goto(origin + '/orders?page=1');
  const stopped = await read();
  assert.equal(stopped.coverage.reason, 'TABLE_ROWS_UNSUPPORTED');
  assert.equal(stopped.resume_checkpoint, undefined);
  assert.deepEqual(stopped.records.map(row => row.ID), ['A', 'B']);
});

test('DOM budget preflight and exact boundaries never certify a full read', { timeout: 120000 }, async () => {
  const { chromium } = require(resolve(process.env.SWARM_TEST_MODULES, 'playwright'));
  const hits = [];
  const ui = await startSystem((req, res) => {
    const url = new URL(req.url, 'http://local');
    if (url.pathname !== '/report.jsp') return res.end();
    const n = Number(url.searchParams.get('p') || 1);
    hits.push(n);
    const pages = Number(url.searchParams.get('pages'));
    const rows = Number(url.searchParams.get('rows'));
    // Distribute extra rows across the first pages to exercise variable page lengths.
    const extra = Math.max(0, Math.min(pages, rows - pages * 50));
    const length = n <= extra ? 51 : 50;
    const offset = (n - 1) * 50 + Math.min(extra, n - 1);
    const body = Array.from({ length }, (_, i) => `<tr><td>${offset+i}</td><td>East</td></tr>`).join('');
    url.searchParams.set('p', String(n + 1));
    res.setHeader('Content-Type', 'text/html;charset=utf-8');
    res.end(`<table><tr><th>ID</th><th>Dept</th></tr>${body}</table>
      <nav><span aria-current="page">${n}</span>${pages ? 'Page '+n+' of '+pages+', '+rows+' records' : ''}
      ${!pages || n < pages ? '<a rel="next" href="'+url.search+'">Next</a>' : ''}</nav>`);
  });
  const browser = await chromium.launch({ executablePath: process.env.WORKPAL_TEST_CHROMIUM || undefined });
  try {
    const page = await browser.newPage();
    const run = async (pages, rows, options = {}) => {
      hits.length = 0;
      await page.goto(ui.origin + '/report.jsp?pages=' + pages + '&rows=' + rows);
      return collectPaginatedTable(page, { mode: 'count', record_key: 'ID', ...options }, new Set([ui.origin]));
    };
    for (const [pages, rows] of [[201, 9000], [200, 10001], [1000, 1000000], [200, 9000], [199, 10000], [200, 10000]]) {
      const result = await run(pages, rows);
      assert.equal(result.error, 'DOM_LIMIT_PREDICTED');
      assert.equal(result.expected_rows, rows);
      assert.equal(result.expected_pages, pages);
      assert.deepEqual(hits, [1]);
    }
    assert.equal((await run(1000, 1000000, { mode: 'page_total' })).coverage.expected_rows, 1000000);
    const within = await run(199, 9999);
    assert.equal(within.coverage.status, 'unknown');
    assert.equal(within.coverage.reason, 'FULL_SCOPE_UNVERIFIED');
    assert.equal(within.coverage.distinct_keys, 9999);
    assert.deepEqual(hits, Array.from({length: 199}, (_, i) => i+1));
    const unknown = await run(0, 0, { max_records: 75 });
    assert.equal(unknown.coverage.reason, 'ROW_LIMIT_REACHED');
    assert.equal(unknown.coverage.captured_rows, 75);
    assert.deepEqual(hits, [1, 2]);
    const start = Date.now();
    const exact = await run(0, 0);
    assert.equal(exact.coverage.status, 'partial');
    assert.equal(exact.coverage.reason, 'ROW_LIMIT_REACHED');
    assert.equal(exact.coverage.distinct_keys, 10000);
    assert.deepEqual(hits, Array.from({length: 200}, (_, i) => i+1));
    console.log('DOM 200 pages x 50 rows ms', Date.now() - start);
  } finally {
    await browser.close();
    ui.server.close();
  }
});

test('one local tool call traverses 100 server-rendered JSP pages and stops on unsafe transitions',
  { timeout: 120000 }, async () => {
    const { chromium } = require(resolve(process.env.SWARM_TEST_MODULES, 'playwright'));
    const hits = [];
    const abort = new AbortController();
    const ui = await startSystem((req, res) => {
      const url = new URL(req.url, 'http://local');
      const scenario = url.pathname.slice(1).split('.')[0];
      const n = Number(url.searchParams.get('p') || 1);
      if (url.pathname.endsWith('.jsp')) hits.push([req.method, scenario, n]);
      if (scenario === 'cancel' && n === 2) abort.abort();
      const next = n + 1;
      const link = scenario === 'post' ? '<form method="post"><input type="submit" value="下一页"></form>'
        : `<a rel="next" href="?team=${scenario === 'scope' ? 'B' : 'A'}&p=${next}">下一页</a>`;
      const cell = scenario === 'private' ? '<input type="password" value="never">'
        : `<input readonly value="${n}.05">`;
      res.setHeader('Content-Type', 'text/html;charset=utf-8');
      res.end(`
        ${scenario === 'covered' ? '<div style="position:fixed;inset:0;z-index:10"></div>' : ''}
        <aside><table><tr><th>Other</th></tr></table><a rel="next" href="/wrong.jsp">Next</a></aside>
        <section><table><tr><th>ID</th><th>Amount</th><th>Status</th></tr>
        <tr><td>${scenario === 'repeat' ? 1 : n}</td><td>${cell}</td>
        <td><select disabled><option>closed</option><option selected>open</option></select></td></tr></table>
        <nav><span ${scenario === 'plain' ? '' : 'aria-current="page"'}>${scenario === 'skip' && n === 2 ? 3 : n}</span>
        ${scenario === 'unknown' ? '' : '共100页，共100条'} ${n < 100 ? link : ''}</nav></section>`);
    });
    let browser;
    try {
      browser = await chromium.launch({ executablePath: process.env.WORKPAL_TEST_CHROMIUM || undefined });
      const page = await browser.newPage();
      const run = async (scenario, options = {}) => {
        hits.length = 0;
        await page.goto(ui.origin + '/' + scenario + '.jsp?team=A');
        return collectPaginatedTable(page, { record_key: 'ID', required_headers: ['Amount'], ...options },
          new Set([ui.origin]), scenario === 'cancel' ? abort.signal : undefined);
      };
      const result = await run('normal');
      assert.equal(result.pages_fetched, 100, JSON.stringify(result.coverage));
      assert.deepEqual(hits, Array.from({ length: 100 }, (_, i) => ['GET', 'normal', i + 1]));
      assert.equal(result.coverage.status, 'unknown');
      assert.equal(result.coverage.distinct_keys, 100);
      assert.deepEqual(result.records, Array.from({ length: 100 }, (_, i) => ({
        ID: String(i + 1), Amount: (i + 1) + '.05', Status: 'open',
      })));
      const total = await run('normal', { mode: 'page_total' });
      assert.equal(hits.length, 1);
      assert.deepEqual(total.records, []);
      assert.equal(total.coverage.expected_rows, 100);
      assert.equal(total.coverage.captured_rows, 0);
      await page.setContent('<table><tr><th>Order</th><th>Notes</th></tr>'
        + '<tr><td>1</td><td>Total 99 records</td></tr></table><p>Total 1,000 records</p>');
      const declared = await collectPaginatedTable(page, { mode: 'page_total' }, new Set([ui.origin]));
      assert.equal(declared.coverage.expected_rows, 1000);
      await page.setContent('<table><tr><th>Order</th><th>Notes</th></tr><tr><td>1</td><td>x</td></tr></table>'
        + '<nav>Page 1 of 2, 20 records</nav><p>Total 100 records</p>');
      const disputed = await collectPaginatedTable(page, { mode: 'page_total' }, new Set([ui.origin]));
      assert.equal(disputed.error, 'FULL_SCOPE_UNVERIFIED');
      const count = await run('repeat', { mode: 'count' });
      assert.deepEqual(count.records, []);
      assert.equal(count.coverage.reason, 'COLLECTION_DUPLICATE_KEY');
      // A page without fresh keys was observed but never admitted into the result.
      assert.equal(count.coverage.captured_rows, 1);
      assert.equal(count.pages_fetched, 1);
      assert.equal(count.coverage.status, 'partial');
      const projection = await run('unknown', { mode: 'project', columns: ['Amount'], max_pages: 2 });
      assert.deepEqual(projection.columns, ['Amount', 'ID']);
      assert.deepEqual(projection.records, [{ Amount: '1.05', ID: '1' }, { Amount: '2.05', ID: '2' }]);
      assert.equal(projection.coverage.reason, 'PAGE_LIMIT_REACHED');
      const plain = await run('plain', { mode: 'count', max_pages: 3 });
      assert.equal(plain.error, 'DOM_LIMIT_PREDICTED');
      assert.equal(plain.expected_rows, 100);
      assert.equal(hits.length, 1);
      assert.equal((await run('normal', { mode: 'project', columns: ['Count'] })).error, 'TABLE_HEADERS_UNSUPPORTED');
      assert.equal(hits.length, 1);
      const origins = new Set([ui.origin]);
      await page.setContent('<input type="password" value="secret">');
      const first = await captureScopedScreenshotData(page, {}, origins);
      assert.equal(first.ok, true);
      assert.equal((await captureScopedScreenshotData(page, { full_page: true }, origins)).ok, true);
      await page.fill('input', 'different sample');
      await page.locator('input').blur();
      assert.equal((await captureScopedScreenshotData(page, {}, origins)).data_url, first.data_url);
      await page.setContent('<main style="height:100000px">large</main>');
      assert.equal((await captureScopedScreenshotData(page, { full_page: true }, origins)).error, 'SCREENSHOT_TOO_LARGE');
      const original = page.screenshot.bind(page);
      page.screenshot = async options => {
        const bytes = await original(options);
        await page.evaluate(() => history.pushState(null, '', '?changed'));
        return bytes;
      };
      assert.equal((await captureScopedScreenshotData(page, {}, origins)).error, 'WORKBENCH_PAGE_CHANGED');
      page.screenshot = original;
      for (const [scenario, reason, maxHits] of [
        ['covered', 'WORKBENCH_TARGET_UNVERIFIED', 1],
        ['post', 'REQUIRES_HUMAN_CONFIRMATION', 1], ['skip', 'COLLECTION_PAGE_GAP', 2],
        ['scope', 'COLLECTION_SCOPE_MISMATCH', 2], ['repeat', 'COLLECTION_DUPLICATE_KEY', 2],
        ['cancel', 'COLLECTION_INTERRUPTED', 2], ['private', 'TABLE_ROWS_UNSUPPORTED', 1],
      ]) {
        const sample = await run(scenario);
        assert.equal(sample.error || sample.coverage.reason, reason, scenario);
        assert.ok(hits.length <= maxHits && hits.every(([method, name]) => method === 'GET' && name === scenario));
        assert.notEqual(sample.coverage?.status, 'complete');
        assert.ok(!JSON.stringify(sample).includes('never'));
      }
    } finally {
      await browser?.close();
      ui.server.close();
    }
  });

test('P4 repeats clean collection and injects transport loss and revocation across real browser sources',
  { timeout: 150000 }, async () => {
    const { chromium } = require(resolve(process.env.SWARM_TEST_MODULES, 'playwright'));
    const socketHits = [];
    const capture = (kind) => (req, res) => {
      const query = new URL(req.url, 'http://test');
      if (query.pathname === '/api') {
        socketHits.push([kind, query.searchParams.get('team'), query.searchParams.has('workpal_snapshot')]);
      }
      serveSnapshot(req, res, kind);
    };
    const orders = await startSystem(capture('numbered'));
    const tickets = await startSystem(capture('cursor'));
    const portal = await startSystem(serveUi);
    let browser;
    const suites = [
      { name: 'numbered', system: orders, expected: ['001', '002', '003'], status: 'complete' },
      { name: 'cursor', system: tickets, expected: ['001', '002', '003'], status: 'complete' },
      { name: 'DOM', system: portal, expected: ['001', '002', '003'], status: 'unknown' },
      { name: 'virtual', system: portal, expected: ['A', 'B'], status: 'partial' },
    ];
    async function exercise(suite, scenario = 'normal') {
      const allowed = new Set([suite.system.origin]);
      const context = await browser.newContext();
      const page = await context.newPage();
      try {
        if (suite.name === 'DOM' || suite.name === 'virtual') {
          await page.goto(suite.system.origin + (suite.name === 'virtual' ? '/virtual' : '/orders'));
          const result = await collectPaginatedTable(page, {}, allowed);
          return { result, keys: result.records.map(row => row.Order || row.SKU) };
        }
        const ring = createNetworkRingCollector(allowed);
        ring.attachPage(page, 'fixture');
        const reqId = await observedApi(page, ring, suite.system.origin, scenario);
        const cursor = suite.name === 'cursor';
        const result = await captureApiDataset(page, ring, 'fixture', {
          req_id: reqId, fetch_all_pages: true, page_param: cursor ? 'cursor' : 'page',
          items_path: cursor ? 'result.nodes' : 'data.rows', scope_filters: { team: scenario },
        }, allowed, 'guided_auto');
        return { result, keys: result.records.map(row => cursor ? row.ticket.id : row.id) };
      } finally {
        await context.close();
      }
    }

    try {
      for (const suite of suites) {
        const started = performance.now();
        browser = await chromium.launch({ executablePath: process.env.WORKPAL_TEST_CHROMIUM || undefined });
        const launch = Math.round(performance.now() - started);
        const measurements = [];
        for (let iteration = 0; iteration < 30; iteration++) {
          const before = performance.now();
          const { result, keys } = await exercise(suite);
          assert.deepEqual(keys, suite.expected, suite.name);
          assert.equal(result.coverage.status, suite.status, suite.name);
          assert.equal(browser.contexts().length, 0);
          measurements.push(Math.round(performance.now() - before));
        }
        if (suite.name === 'numbered' || suite.name === 'cursor') {
          for (const [fault, reason] of [
            ['offline', 'COLLECTION_RESPONSE_INVALID'], ['revoke', 'COLLECTION_AUTH_EXPIRED'],
          ]) {
            for (let attempt = 0; attempt < 3; attempt++) {
              const hitsBefore = socketHits.length;
              const { result, keys } = await exercise(suite, fault);
              assert.deepEqual(keys, ['001', '002'], fault);
              assert.equal(result.coverage.status, 'partial', fault);
              assert.equal(result.coverage.reason, reason, fault);
              assert.equal(result.collection.terminated, false);
              assert.deepEqual(socketHits.slice(hitsBefore), [
                [suite.name, fault, false], [suite.name, fault, false], [suite.name, fault, true],
              ]);
              const recovered = await exercise(suite);
              assert.equal(recovered.result.coverage.status, 'complete');
              assert.deepEqual(recovered.keys, suite.expected);
            }
          }
        }
        measurements.sort((a, b) => a - b);
        console.log(JSON.stringify({
          phase: 'P4', source: suite.name, n: measurements.length, launch_ms: launch,
          p50_ms: measurements[14], p95_ms: measurements[28], open_contexts: browser.contexts().length,
        }));
        await browser.close();
        browser = undefined;
      }
    } finally {
      await browser?.close();
      orders.server.close();
      tickets.server.close();
      portal.server.close();
    }
  });
