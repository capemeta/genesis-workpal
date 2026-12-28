'use strict';

/**
 * C-1 numbered & API pagination continuity, coverage and cross-end vector fixtures.
 * Covers shared pagination_cases.json vectors (JS parity), C01, C02 (10/10/3 & 10/8/5),
 * C03 (duplicate/missing & 1->2->1 loop), C04 (offset, zero-based page, cursor loop, snapshot drift),
 * C12 (empty, fake-empty, predicted limit, exact limit), C15 (redirect & frame replacement), and X10 (summary row exclusion).
 */

const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const test = require('node:test');

const wrapper = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');

const PLAYWRIGHT_DIR = process.env.SWARM_TEST_MODULES;
const CHROMIUM_EXE = process.env.WORKPAL_TEST_CHROMIUM || process.env.SWARM_TEST_BROWSER;
const FIXTURE_PATH = path.resolve(__dirname, '../fixtures/genesis_workbench/pagination_cases.json');

function loadPlaywright() {
  if (!PLAYWRIGHT_DIR) return null;
  return require(path.resolve(PLAYWRIGHT_DIR, 'playwright'));
}

async function startServer(handler) {
  const server = http.createServer(handler);
  await new Promise((r) => server.listen(0, '127.0.0.1', r));
  return { server, origin: `http://127.0.0.1:${server.address().port}` };
}

test('C-1 shared pagination vectors match JS classifyPageTransition 100%', () => {
  const data = JSON.parse(fs.readFileSync(FIXTURE_PATH, 'utf8'));
  for (const c of data.cases) {
    const state = {};
    const outcomes = [];
    let lastReason = null;
    for (const obs of c.observations) {
      const res = wrapper.classifyPageTransition(c.before, obs, state);
      outcomes.push(res.decision);
      lastReason = res.reason;
    }
    assert.deepEqual(outcomes, c.expected, `Case ${c.id} mismatch`);
    if (c.expectedReason !== null) {
      assert.equal(lastReason, c.expectedReason, `Case ${c.id} reason mismatch`);
    }
  }
});

test('C01, C02, C03, C04, C12, C15 & X10 in real Chromium Playwright', { skip: !PLAYWRIGHT_DIR }, async () => {
  const pw = loadPlaywright();

  const renderPageHtml = ({ pageNum, totalPages, totalRows, rows, nextHref, extraRowsHtml = '', busy = false }) => {
    const trs = rows.map((r) => `<tr><td>${r.id}</td><td>${r.amt}</td></tr>`).join('');
    const nextLink = nextHref ? `<a id="next-link" rel="next" href="${nextHref}">下一页</a>` : '';
    const busyAttr = busy ? 'aria-busy="true"' : '';
    return `<!doctype html><html><body>
      <table id="orders" ${busyAttr}>
        <thead><tr><th>订单号</th><th>金额</th></tr></thead>
        <tbody>${trs}${extraRowsHtml}</tbody>
      </table>
      <div class="pagination">
        <span class="active" aria-current="page">${pageNum}</span>
        <span>共 ${totalPages} 页，共 ${totalRows} 条</span>
        ${nextLink}
      </div>
    </body></html>`;
  };

  const makeRows = (start, count) =>
    Array.from({ length: count }, (_, i) => ({ id: `ORD-${String(start + i).padStart(3, '0')}`, amt: String((start + i) * 10) }));

  const { server, origin } = await startServer((req, res) => {
    const u = new URL(req.url, 'http://127.0.0.1');
    const p = u.pathname;
    const sendHtml = (html) => {
      res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
      res.end(html);
    };
    const sendJson = (obj) => {
      res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' });
      res.end(JSON.stringify(obj));
    };

    // C01: start on page 4
    if (p === '/c01') {
      const pg = Number(u.searchParams.get('page') || '4');
      return sendHtml(renderPageHtml({
        pageNum: pg, totalPages: 4, totalRows: 40,
        rows: makeRows((pg - 1) * 10 + 1, 10), nextHref: null,
      }));
    }
    // C02a: 23 rows as 10/10/3
    if (p === '/c02-even') {
      const pg = Number(u.searchParams.get('page') || '1');
      const slices = { 1: makeRows(1, 10), 2: makeRows(11, 10), 3: makeRows(21, 3) };
      return sendHtml(renderPageHtml({
        pageNum: pg, totalPages: 3, totalRows: 23,
        rows: slices[pg] || [],
        nextHref: pg < 3 ? `/c02-even?page=${pg + 1}` : null,
      }));
    }
    // C02b: 23 rows as 10/8/5 (variable page sizes!)
    if (p === '/c02-var') {
      const pg = Number(u.searchParams.get('page') || '1');
      const slices = { 1: makeRows(1, 10), 2: makeRows(11, 8), 3: makeRows(19, 5) };
      return sendHtml(renderPageHtml({
        pageNum: pg, totalPages: 3, totalRows: 23,
        rows: slices[pg] || [],
        nextHref: pg < 3 ? `/c02-var?page=${pg + 1}` : null,
      }));
    }
    // C03a: Same total (6) but page 2 has 1 duplicate + 1 missing (ORD-003 repeated instead of ORD-004)
    if (p === '/c03-dup') {
      const pg = Number(u.searchParams.get('page') || '1');
      const slices = {
        1: [{ id: 'ORD-001', amt: '10' }, { id: 'ORD-002', amt: '20' }, { id: 'ORD-003', amt: '30' }],
        2: [{ id: 'ORD-003', amt: '30' }, { id: 'ORD-005', amt: '50' }, { id: 'ORD-006', amt: '60' }],
      };
      return sendHtml(renderPageHtml({
        pageNum: pg, totalPages: 2, totalRows: 6,
        rows: slices[pg] || [],
        nextHref: pg === 1 ? '/c03-dup?page=2' : null,
      }));
    }
    // C03b: 1 -> 2 -> 1 loop (page 2 next link points back to page=1)
    if (p === '/c03-loop') {
      const pg = Number(u.searchParams.get('page') || '1');
      const slices = { 1: makeRows(1, 3), 2: makeRows(4, 3) };
      return sendHtml(renderPageHtml({
        pageNum: pg, totalPages: 3, totalRows: 9,
        rows: slices[pg] || [],
        nextHref: pg === 1 ? '/c03-loop?page=2' : '/c03-loop?page=1',
      }));
    }
    // C12: Genuine empty (0 rows, non-busy), fake empty (busy table with 0 rows), exact limit, and over-budget predicted
    if (p === '/c12-empty') {
      return sendHtml(renderPageHtml({ pageNum: 1, totalPages: 1, totalRows: 0, rows: [], nextHref: null, busy: false }));
    }
    if (p === '/c12-busy') {
      return sendHtml(renderPageHtml({ pageNum: 1, totalPages: 1, totalRows: 0, rows: [], nextHref: null, busy: true }));
    }
    if (p === '/c12-exact') {
      return sendHtml(renderPageHtml({ pageNum: 1, totalPages: 1, totalRows: 10, rows: makeRows(1, 10), nextHref: null }));
    }
    if (p === '/c12-overbudget') {
      return sendHtml(renderPageHtml({ pageNum: 1, totalPages: 5000, totalRows: 50000, rows: makeRows(1, 10), nextHref: '/c12-overbudget?page=2' }));
    }
    // X10: Table containing an explicit summary row that must NOT be mixed into detail rows
    if (p === '/x10-summary') {
      return sendHtml(renderPageHtml({
        pageNum: 1, totalPages: 1, totalRows: 2,
        rows: [{ id: 'ORD-001', amt: '100' }, { id: 'ORD-002', amt: '200' }],
        extraRowsHtml: '<tr class="summary-row" data-row-type="summary"><td>合计</td><td>300</td></tr>',
        nextHref: null,
      }));
    }
    // C15: Redirect trap on page 2 link
    if (p === '/c15-redir') {
      const pg = Number(u.searchParams.get('page') || '1');
      if (pg === 2) {
        res.writeHead(302, { Location: '/c15-other' });
        res.end();
        return;
      }
      return sendHtml(renderPageHtml({ pageNum: 1, totalPages: 2, totalRows: 6, rows: makeRows(1, 3), nextHref: '/c15-redir?page=2' }));
    }
    if (p === '/c15-other') {
      return sendHtml('<!doctype html><html><body><h1>Redirected elsewhere</h1></body></html>');
    }

    // C04 API endpoints: offset, zero-based page, cursor loop, snapshot total drift
    if (p === '/api/offset') {
      const off = Number(u.searchParams.get('offset') || '0');
      const all = makeRows(1, 5);
      return sendJson({ items: all.slice(off, off + 2), total: 5 });
    }
    if (p === '/api/zero-page') {
      const pg = Number(u.searchParams.get('page') || '0');
      const all = makeRows(1, 5);
      return sendJson({ items: all.slice(pg * 2, pg * 2 + 2), total: 5 });
    }
    if (p === '/api/cursor-loop') {
      const cur = u.searchParams.get('cursor') || '';
      if (!cur) return sendJson({ items: makeRows(1, 2), nextCursor: 'c2' });
      if (cur === 'c2') return sendJson({ items: makeRows(3, 2), nextCursor: 'c2' }); // loop!
    }
    if (p === '/api/total-drift') {
      const pg = Number(u.searchParams.get('page') || '1');
      return sendJson({ items: makeRows((pg - 1) * 2 + 1, 2), total: pg === 1 ? 4 : 6 });
    }
    if (p === '/api-host') {
      return sendHtml('<!doctype html><html><body><h1>API Host</h1></body></html>');
    }

    res.writeHead(404);
    res.end('Not found');
  });

  const browser = await pw.chromium.launch({ executablePath: CHROMIUM_EXE || undefined, headless: true });
  try {
    const page = await browser.newPage({ viewport: { width: 1024, height: 768 } });
    const allowed = new Set([origin]);

    // C01: Opening on page 4 must stop with COLLECTION_START_REQUIRED (never treat page 4 as page 1!)
    await page.goto(`${origin}/c01?page=4`, { waitUntil: 'load' });
    const c01 = await wrapper.collectPaginatedTable(page, {
      table_index: 1, record_key: '订单号', required_headers: ['订单号', '金额'],
    }, allowed);
    assert.equal(c01.error, 'COLLECTION_START_REQUIRED');

    // C02: 23 rows as 10/10/3 and 10/8/5 -> exact 23 distinct keys, 3 pages
    for (const pathName of ['/c02-even', '/c02-var']) {
      await page.goto(`${origin}${pathName}?page=1`, { waitUntil: 'load' });
      const res = await wrapper.collectPaginatedTable(page, {
        table_index: 1, record_key: '订单号', required_headers: ['订单号', '金额'],
      }, allowed);
      assert.equal(res.ok, true, `${pathName} failed: ${JSON.stringify(res)}`);
      assert.equal(res.pages_fetched, 3);
      assert.equal(res.records.length, 23);
      assert.equal(new Set(res.records.map((r) => r['订单号'])).size, 23);
    }

    // C03a: Same total (6) but 1 duplicate + 1 missing -> MUST block with COLLECTION_DUPLICATE_KEY!
    await page.goto(`${origin}/c03-dup?page=1`, { waitUntil: 'load' });
    const c03Dup = await wrapper.collectPaginatedTable(page, {
      table_index: 1, record_key: '订单号', required_headers: ['订单号', '金额'],
    }, allowed);
    assert.equal(c03Dup.ok, true);
    assert.equal(c03Dup.coverage.reason, 'COLLECTION_DUPLICATE_KEY');
    assert.notEqual(c03Dup.coverage.status, 'complete');

    // C03b: 1 -> 2 -> 1 loop -> MUST block with COLLECTION_SCOPE_MISMATCH (refuses backward URL)!
    await page.goto(`${origin}/c03-loop?page=1`, { waitUntil: 'load' });
    const c03Loop = await wrapper.collectPaginatedTable(page, {
      table_index: 1, record_key: '订单号', required_headers: ['订单号', '金额'],
    }, allowed);
    assert.ok(c03Loop.coverage?.reason === 'COLLECTION_SCOPE_MISMATCH' || c03Loop.error === 'COLLECTION_SCOPE_MISMATCH');

    // C12: Genuine 0-row empty vs busy fake-empty vs exact limit vs over-budget predicted
    await page.goto(`${origin}/c12-empty`, { waitUntil: 'load' });
    const c12EmptyTotal = await wrapper.collectPaginatedTable(page, {
      table_index: 1, mode: 'page_total', required_headers: ['订单号', '金额'],
    }, allowed);
    assert.equal(c12EmptyTotal.ok, true);
    assert.equal(c12EmptyTotal.coverage.expected_rows, 0);

    await page.goto(`${origin}/c12-busy`, { waitUntil: 'load' });
    const c12Busy = await wrapper.collectPaginatedTable(page, {
      table_index: 1, record_key: '订单号', required_headers: ['订单号', '金额'],
    }, allowed);
    assert.equal(c12Busy.error, 'FULL_SCOPE_UNVERIFIED');

    await page.goto(`${origin}/c12-exact`, { waitUntil: 'load' });
    const c12Exact = await wrapper.collectPaginatedTable(page, {
      table_index: 1, record_key: '订单号', required_headers: ['订单号', '金额'], max_records: 10,
    }, allowed);
    assert.equal(c12Exact.error, 'DOM_LIMIT_PREDICTED');

    await page.goto(`${origin}/c12-overbudget`, { waitUntil: 'load' });
    const c12Cap = await wrapper.collectPaginatedTable(page, {
      table_index: 1, record_key: '订单号', required_headers: ['订单号', '金额'], max_records: 1000,
    }, allowed);
    assert.equal(c12Cap.error, 'DOM_LIMIT_PREDICTED');

    // X10: Summary row excluded from detail rows (only 2 real orders, total 300 NOT mixed in!)
    await page.goto(`${origin}/x10-summary`, { waitUntil: 'load' });
    const x10 = await wrapper.collectPaginatedTable(page, {
      table_index: 1, record_key: '订单号', required_headers: ['订单号', '金额'],
    }, allowed);
    assert.equal(x10.ok, true);
    assert.deepEqual(x10.records.map((r) => r['订单号']), ['ORD-001', 'ORD-002']);

    // C15: Same-origin redirect on next page link is refused (never accepts redirected page!)
    await page.goto(`${origin}/c15-redir?page=1`, { waitUntil: 'load' });
    const c15 = await wrapper.collectPaginatedTable(page, {
      table_index: 1, record_key: '订单号', required_headers: ['订单号', '金额'],
    }, allowed);
    assert.ok(c15.coverage?.reason === 'COLLECTION_SCOPE_MISMATCH' || c15.coverage?.reason === 'NEXT_CLICK_FAILED');
    assert.equal(c15.pages_fetched, 1);

    // C04: API offset, zero-based page, cursor loop, total drift via real scanOrdinary
    await page.goto(`${origin}/api-host`, { waitUntil: 'load' });
    const runOrdinary = async (urlStr, opts) => {
      const gen = wrapper.scanOrdinary(page, {
        start: new URL(urlStr),
        itemsPath: 'items',
        maxPages: 10,
        maxRecords: 100,
        deadline: Date.now() + 10000,
        headers: {},
        changed: () => false,
        ...opts,
      });
      return (await gen.next()).value;
    };

    const offRes = await runOrdinary(`${origin}/api/offset?offset=0`, { pageParam: 'offset', offset: true, cursor: false, base: 0 });
    assert.equal(offRes.reason, '');
    assert.equal(offRes.records.length, 5);

    const zeroRes = await runOrdinary(`${origin}/api/zero-page?page=0`, { pageParam: 'page', offset: false, cursor: false, base: 0 });
    assert.equal(zeroRes.reason, '');
    assert.equal(zeroRes.records.length, 5);

    const loopRes = await runOrdinary(`${origin}/api/cursor-loop`, { pageParam: 'cursor', offset: false, cursor: true, base: 1 });
    assert.equal(loopRes.reason, 'CURSOR_LOOP');

    const driftRes = await runOrdinary(`${origin}/api/total-drift?page=1`, { pageParam: 'page', offset: false, cursor: false, base: 1 });
    assert.equal(driftRes.reason, 'COLLECTION_TOTAL_CONFLICT');
  } finally {
    await browser.close();
    server.close();
  }
});
