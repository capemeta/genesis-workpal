'use strict';

/**
 * C-3 incremental (load-more & infinite-scroll) and virtual grid tests in real Chromium Playwright.
 * Covers:
 * - C07: Unauthorized incremental refused (0 clicks); load-more append succeeds; full-table replacement rejected;
 *        infinite-scroll without termination proof returns unknown (never publishes full scope).
 * - C08: 20 DOM nodes hosting 500 rows with overlap & fixed-column clones -> exact 500 unique keys & contiguous indices;
 *        middle-window missing gap detected with COLLECTION_PAGE_GAP.
 * - C14: Virtual grid without aria-rowindex rejected with VIRTUAL_INDEX_UNVERIFIED (never publishes full scope).
 * - C16: Variable-height rows (anchor backtrack closes gap), recycled row mutation detected as COLLECTION_DATA_CHANGED,
 *        and live ticking countdown timer never fabricates progress while business status change remains visible.
 */

const assert = require('node:assert/strict');
const http = require('node:http');
const path = require('node:path');
const test = require('node:test');

const wrapper = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');

const PLAYWRIGHT_DIR = process.env.SWARM_TEST_MODULES;
const CHROMIUM_EXE = process.env.WORKPAL_TEST_CHROMIUM || process.env.SWARM_TEST_BROWSER;

function loadPlaywright() {
  if (!PLAYWRIGHT_DIR) return null;
  return require(path.resolve(PLAYWRIGHT_DIR, 'playwright'));
}

async function startServer(handler) {
  const server = http.createServer(handler);
  await new Promise((r) => server.listen(0, '127.0.0.1', r));
  return { server, origin: `http://127.0.0.1:${server.address().port}` };
}

test('C-3: C07, C08, C14 & C16 incremental & virtual grid in real Chromium', { skip: !PLAYWRIGHT_DIR }, async () => {
  const pw = loadPlaywright();

  const { server, origin } = await startServer((req, res) => {
    const u = new URL(req.url, 'http://127.0.0.1');
    const p = u.pathname;
    const sendHtml = (html) => {
      res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
      res.end(html);
    };

    // C07a: Load-more append (3 batches -> 9 rows total, explicit end signal)
    if (p === '/c07-load-more') {
      return sendHtml(`<!doctype html><html><body>
        <div id="lm-panel">
          <table id="lm-table">
            <thead><tr><th>订单号</th><th>金额</th></tr></thead>
            <tbody id="lm-body">
              <tr><td>LM-001</td><td>10</td></tr>
              <tr><td>LM-002</td><td>20</td></tr>
              <tr><td>LM-003</td><td>30</td></tr>
            </tbody>
          </table>
          <button id="btn-more" type="button" data-load-more="true">加载更多</button>
          <span id="lm-status" data-has-more="true">共 9 条</span>
        </div>
        <script>
          window.__lmClicks = 0;
          let batch = 1;
          document.getElementById('btn-more').addEventListener('click', () => {
            window.__lmClicks += 1;
            batch += 1;
            const start = (batch - 1) * 3 + 1;
            const tbody = document.getElementById('lm-body');
            for (let i = 0; i < 3; i++) {
              const id = start + i;
              const tr = document.createElement('tr');
              tr.innerHTML = '<td>LM-' + String(id).padStart(3, '0') + '</td><td>' + (id * 10) + '</td>';
              tbody.appendChild(tr);
            }
            if (batch >= 3) {
              const btn = document.getElementById('btn-more');
              btn.disabled = true;
              btn.style.display = 'none';
              document.getElementById('lm-status').setAttribute('data-has-more', 'false');
            }
          });
        </script>
      </body></html>`);
    }

    // C07b: Load-more that REPLACES the whole table instead of appending -> MUST reject!
    if (p === '/c07-replace') {
      return sendHtml(`<!doctype html><html><body>
        <div id="rep-panel">
          <table id="rep-table">
            <thead><tr><th>订单号</th><th>金额</th></tr></thead>
            <tbody id="rep-body">
              <tr><td>REP-001</td><td>10</td></tr>
              <tr><td>REP-002</td><td>20</td></tr>
            </tbody>
          </table>
          <button id="btn-more" type="button" data-load-more="true">加载更多</button>
        </div>
        <script>
          document.getElementById('btn-more').addEventListener('click', () => {
            document.getElementById('rep-body').innerHTML =
              '<tr><td>REP-003</td><td>30</td></tr><tr><td>REP-004</td><td>40</td></tr>';
          });
        </script>
      </body></html>`);
    }

    // C07c: Infinite scroll without any end/total proof -> reaches bottom, MUST return unknown!
    if (p === '/c07-infinite-unknown') {
      return sendHtml(`<!doctype html><html><head><style>
        #scroll-box { height: 120px; overflow-y: auto; border: 1px solid #ccc; }
        tr { height: 40px; }
      </style></head><body>
        <div id="scroll-box" data-infinite-scroll="true">
          <table id="inf-table">
            <thead><tr><th>订单号</th><th>金额</th></tr></thead>
            <tbody id="inf-body">
              <tr><td>INF-001</td><td>10</td></tr>
              <tr><td>INF-002</td><td>20</td></tr>
              <tr><td>INF-003</td><td>30</td></tr>
              <tr><td>INF-004</td><td>40</td></tr>
            </tbody>
          </table>
        </div>
        <script>
          let appended = false;
          const box = document.getElementById('scroll-box');
          box.addEventListener('scroll', () => {
            if (!appended && box.scrollTop + box.clientHeight >= box.scrollHeight - 2) {
              appended = true;
              const tbody = document.getElementById('inf-body');
              for (const n of [5, 6]) {
                const tr = document.createElement('tr');
                tr.innerHTML = '<td>INF-00' + n + '</td><td>' + (n * 10) + '</td>';
                tbody.appendChild(tr);
              }
            }
          });
        </script>
      </body></html>`);
    }

    // C08: 20 DOM nodes hosting 500 rows with overlap & fixed-column clones (+ optional middle gap)
    if (p === '/c08-virtual-500') {
      const injectGap = u.searchParams.get('gap') === '1';
      return sendHtml(`<!doctype html><html><head><style>
        #grid { height: 400px; overflow-y: auto; position: relative; border: 1px solid #999; }
        #spacer { height: 15000px; position: relative; }
        #viewport { position: sticky; top: 0; }
        .row { display: flex; height: 20px; }
        .cell { width: 140px; }
      </style></head><body>
        <div id="grid" role="grid" aria-rowcount="501">
          <div id="spacer">
            <div id="viewport">
              <div role="row" aria-rowindex="1" class="row">
                <div role="columnheader" class="cell">订单号</div>
                <div role="columnheader" class="cell">金额</div>
              </div>
              <div id="rows"></div>
              <div id="pinned-clones" class="fixed-column-clone" aria-hidden="true"></div>
            </div>
          </div>
        </div>
        <script>
          const TOTAL = 500;
          const WINDOW = 20;
          const ROW_H = 30;
          const INJECT_GAP = ${injectGap ? 'true' : 'false'};
          const grid = document.getElementById('grid');
          const rowsEl = document.getElementById('rows');
          const clonesEl = document.getElementById('pinned-clones');
          function render() {
            const maxScroll = Math.max(1, grid.scrollHeight - grid.clientHeight);
            const ratio = Math.min(1, Math.max(0, grid.scrollTop / maxScroll));
            let startIdx = Math.min(TOTAL - WINDOW, Math.floor(ratio * (TOTAL - WINDOW)));
            if (INJECT_GAP && startIdx >= 200 && startIdx < 240) {
              startIdx = 250; // Skip rows 200..249!
            }
            let html = '';
            let cloneHtml = '';
            for (let i = 0; i < WINDOW; i++) {
              const r = startIdx + i;
              const id = 'VG-' + String(r + 1).padStart(4, '0');
              const amt = String((r + 1) * 5);
              html += '<div role="row" aria-rowindex="' + (r + 2) + '" class="row">'
                + '<div role="gridcell" class="cell">' + id + '</div>'
                + '<div role="gridcell" class="cell">' + amt + '</div></div>';
              // Fixed-column visual clone (must not double-count!)
              cloneHtml += '<div role="row" aria-rowindex="' + (r + 2) + '" class="row">'
                + '<div role="gridcell" class="cell">' + id + '</div></div>';
            }
            rowsEl.innerHTML = html;
            clonesEl.innerHTML = cloneHtml;
          }
          grid.addEventListener('scroll', render);
          render();
        </script>
      </body></html>`);
    }

    // C14: Virtual grid WITHOUT aria-rowindex -> MUST reject with VIRTUAL_INDEX_UNVERIFIED!
    if (p === '/c14-virtual-noindex') {
      return sendHtml(`<!doctype html><html><head><style>
        #grid { height: 200px; overflow-y: auto; }
        #spacer { height: 2000px; }
      </style></head><body>
        <div id="grid" role="grid">
          <div id="spacer">
            <div role="row"><div role="columnheader">订单号</div><div role="columnheader">金额</div></div>
            <div role="row"><div role="gridcell">NI-001</div><div role="gridcell">10</div></div>
            <div role="row"><div role="gridcell">NI-002</div><div role="gridcell">20</div></div>
          </div>
        </div>
      </body></html>`);
    }

    // C16: Variable-height rows (jump recovers via backtrack), ticking countdown timer, and optional recycled row mutation
    if (p === '/c16-virtual-edge') {
      const mutate = u.searchParams.get('mutate') === '1';
      return sendHtml(`<!doctype html><html><head><style>
        #grid { height: 300px; overflow-y: auto; position: relative; }
        #spacer { height: 1500px; position: relative; }
        #viewport { position: sticky; top: 0; }
        .row { display: flex; }
        .cell { width: 120px; }
      </style></head><body>
        <div id="grid" role="grid" aria-rowcount="31">
          <div id="spacer">
            <div id="viewport">
              <div role="row" aria-rowindex="1" class="row">
                <div role="columnheader" class="cell">订单号</div>
                <div role="columnheader" class="cell">状态</div>
              </div>
              <div id="rows"></div>
            </div>
          </div>
        </div>
        <script>
          const TOTAL = 30;
          const MUTATE = ${mutate ? 'true' : 'false'};
          const grid = document.getElementById('grid');
          const rowsEl = document.getElementById('rows');
          let tick = 100;
          let passScrollCount = 0;
          // Non-linear variable row heights: top 0..200 -> start 0, 200..400 -> start 4, 400..600 -> start 16 (steep!), etc.
          // Standard half-height step (150px) from 200 -> 350 could jump past 4..10; backtrack finds the missing window!
          function startForScroll(st) {
            if (st < 140) return 0;
            if (st < 260) return 5;
            if (st < 360) return 11;
            if (st < 500) return 17;
            if (st < 800) return 21;
            return 22;
          }
          function render() {
            const st = grid.scrollTop;
            if (st > 200) passScrollCount += 1;
            const start = startForScroll(st);
            const winSize = 8;
            let html = '';
            for (let i = 0; i < winSize; i++) {
              const idx = start + i;
              if (idx >= TOTAL) break;
              const id = 'VH-' + String(idx + 1).padStart(3, '0');
              const status = (MUTATE && idx === 6 && passScrollCount >= 2) ? '已取消' : '正常';
              // Ticking countdown timer element inside cell (must NOT break stability or fake progress!)
              html += '<div role="row" aria-rowindex="' + (idx + 2) + '" class="row">'
                + '<div role="gridcell" class="cell">' + id + '</div>'
                + '<div role="gridcell" class="cell">' + status + '<span class="countdown-timer" role="timer">' + tick + 's</span></div></div>';
            }
            rowsEl.innerHTML = html;
          }
          grid.addEventListener('scroll', render);
          setInterval(() => {
            tick -= 1;
            document.querySelectorAll('.countdown-timer').forEach((el) => { el.textContent = tick + 's'; });
          }, 40);
          render();
        </script>
      </body></html>`);
    }

    res.writeHead(404);
    res.end('Not found');
  });

  const browser = await pw.chromium.launch({ executablePath: CHROMIUM_EXE || undefined, headless: true });
  try {
    const page = await browser.newPage({ viewport: { width: 1024, height: 768 } });
    const allowed = new Set([origin]);

    // 1. C07 Unauthorized load-more -> refused with REQUIRES_HUMAN_CONFIRMATION and 0 clicks!
    await page.goto(`${origin}/c07-load-more`, { waitUntil: 'load' });
    const lmUnauth = await wrapper.collectIncrementalList(page, {
      table_index: 1, record_key: '订单号', incremental_mode: 'load_more',
    }, allowed);
    assert.equal(lmUnauth.error, 'REQUIRES_HUMAN_CONFIRMATION');
    assert.equal(await page.evaluate(() => window.__lmClicks), 0);

    // 2. C07 Authorized load-more append -> exact 9 rows, 2 clicks, complete!
    const lmOk = await wrapper.collectIncrementalList(page, {
      table_index: 1, record_key: '订单号', incremental_mode: 'load_more',
      allow_incremental_collect: true,
    }, allowed);
    assert.equal(lmOk.ok, true, JSON.stringify(lmOk));
    assert.equal(lmOk.records.length, 9);
    assert.equal(lmOk.coverage.traversal, 'exhausted');
    assert.notEqual(lmOk.coverage.status, 'complete'); // Non-snapshot DOM observation never claims snapshot-complete
    assert.equal(await page.evaluate(() => window.__lmClicks), 2);

    // 3. C07 Load-more replacing whole table -> MUST reject with INCREMENTAL_PREFIX_REPLACED!
    await page.goto(`${origin}/c07-replace`, { waitUntil: 'load' });
    const lmRep = await wrapper.collectIncrementalList(page, {
      table_index: 1, record_key: '订单号', incremental_mode: 'load_more',
      allow_incremental_collect: true,
    }, allowed);
    assert.equal(lmRep.coverage.reason, 'INCREMENTAL_PREFIX_REPLACED');
    assert.notEqual(lmRep.coverage.status, 'complete');

    // 4. C07 Infinite scroll without termination proof -> MUST return unknown, never complete!
    await page.goto(`${origin}/c07-infinite-unknown`, { waitUntil: 'load' });
    const infRes = await wrapper.collectIncrementalList(page, {
      table_index: 1, record_key: '订单号', incremental_mode: 'infinite_scroll',
      allow_incremental_collect: true,
    }, allowed);
    assert.equal(infRes.ok, true, JSON.stringify(infRes));
    assert.equal(infRes.coverage.status, 'unknown');
    assert.equal(infRes.coverage.reason, 'INFINITE_SCROLL_END_UNVERIFIED');
    assert.equal(infRes.records.length, 6);

    // 5. C08 Virtual Grid: 20 DOM nodes hosting 500 rows + fixed-column clones -> exact 500 unique keys!
    await page.goto(`${origin}/c08-virtual-500`, { waitUntil: 'load' });
    const domNodes = await page.locator('#rows [role="row"]').count();
    assert.equal(domNodes, 20);
    const v500 = await wrapper.collectPaginatedTable(page, {
      record_key: '订单号', required_headers: ['订单号', '金额'], max_pages: 400, max_records: 1000,
    }, allowed);
    assert.equal(v500.ok, true, JSON.stringify(v500));
    assert.equal(v500.records.length, 500);
    assert.equal(new Set(v500.records.map((r) => r['订单号'])).size, 500);
    assert.equal(v500.records[0]['订单号'], 'VG-0001');
    assert.equal(v500.records[499]['订单号'], 'VG-0500');
    assert.equal(v500.coverage.traversal, 'exhausted');
    assert.equal(v500.coverage.consistency, 'matched');
    assert.equal(v500.coverage.passes, 2);
    assert.notEqual(v500.coverage.status, 'complete');

    // 6. C08 Virtual Grid with missing middle window -> detected with COLLECTION_PAGE_GAP!
    await page.goto(`${origin}/c08-virtual-500?gap=1`, { waitUntil: 'load' });
    const vGap = await wrapper.collectPaginatedTable(page, {
      record_key: '订单号', required_headers: ['订单号', '金额'], max_pages: 400, max_records: 1000,
    }, allowed);
    assert.ok(vGap.coverage?.reason === 'COLLECTION_PAGE_GAP' || vGap.error === 'COLLECTION_PAGE_GAP');
    assert.notEqual(vGap.coverage?.status, 'complete');

    // 7. C14 Virtual Grid WITHOUT aria-rowindex -> rejected with VIRTUAL_INDEX_UNVERIFIED!
    await page.goto(`${origin}/c14-virtual-noindex`, { waitUntil: 'load' });
    const vNoIdx = await wrapper.collectPaginatedTable(page, {
      record_key: '订单号', required_headers: ['订单号', '金额'],
    }, allowed);
    assert.equal(vNoIdx.error, 'VIRTUAL_INDEX_UNVERIFIED');

    // 8. C16 Variable-height rows + ticking countdown timer -> recovers gap cleanly via anchor backtrack, 30 unique rows!
    await page.goto(`${origin}/c16-virtual-edge`, { waitUntil: 'load' });
    const vVar = await wrapper.collectPaginatedTable(page, {
      record_key: '订单号', required_headers: ['订单号', '状态'], max_pages: 100, max_records: 200,
    }, allowed);
    assert.equal(vVar.ok, true, JSON.stringify(vVar));
    assert.equal(vVar.records.length, 30);
    assert.equal(vVar.coverage.traversal, 'exhausted');
    assert.equal(vVar.coverage.consistency, 'matched');
    assert.equal(vVar.coverage.passes, 2);

    // 9. C16 Business status mutation during scroll remains visible -> COLLECTION_DATA_CHANGED!
    await page.goto(`${origin}/c16-virtual-edge?mutate=1`, { waitUntil: 'load' });
    const vMut = await wrapper.collectPaginatedTable(page, {
      record_key: '订单号', required_headers: ['订单号', '状态'], max_pages: 100, max_records: 200,
    }, allowed);
    assert.ok(vMut.coverage?.reason === 'COLLECTION_DATA_CHANGED' || vMut.error === 'COLLECTION_DATA_CHANGED');
    assert.notEqual(vMut.coverage?.status, 'complete');
  } finally {
    await browser.close();
    server.close();
  }
});
