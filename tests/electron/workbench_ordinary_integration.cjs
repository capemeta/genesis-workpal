'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { resolve } = require('node:path');
const { once } = require('node:events');
const { createServer } = require('node:http');
const {
  captureApiDataset, collectPaginatedTable, createNetworkRingCollector,
} = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');

const hits = new Map();
const pagination = { zero: 'pageIndex=0', offset: 'offset=0', cursor: 'limit=2', graphql: 'limit=2' };

function serve(req, res) {
  const url = new URL(req.url, 'http://test');
  const params = url.searchParams;
  const type = params.get('case');
  if (!type) return res.end();
  if (url.pathname === '/') {
    const api = '/api?case=' + type + '&team=A&' + (pagination[type] || 'page=1');
    const method = type === 'post' ? 'POST' : 'GET';
    res.setHeader('Content-Type', 'text/html');
    return res.end('<script>fetch(' + JSON.stringify(api) + ',{method:"' + method + '"})</script>');
  }
  hits.set(type, (hits.get(type) || 0) + 1);
  const repeat = hits.get(type) > 3;
  let pos = Number(params.get('pageIndex') ?? params.get('page')) - (type === 'zero' ? 0 : 1);
  if (type === 'offset') pos = Number(params.get('offset')) / 2;
  if (type === 'cursor' || type === 'graphql') pos = Number(params.has('cursor') || params.has('after'));
  const step = type === 'bulk' ? 1500 : type === 'big' ? 1500 : type === 'widepage' ? 2200 : 2;
  const total = type === 'bulk' ? 10001 : step * 2;
  const start = pos * step;
  const rows = Array.from({ length: Math.min(step, Math.max(0, total - start)) }, (_, i) => ({
    id: i + start + 1, team: 'A',
  }));
  let body = { total, rows };
  if (type === 'localcount') body = { count: rows.length, rows, hasMore: pos === 0 };
  if (type === 'drift' && pos > 0) body = { total: 6, rows, hasMore: true };
  if (type === 'replace' && repeat && pos === 1) body = { total, rows: [{ id: 4 }, { id: 5 }] };
  if (type === 'denied') {
    body.total = 6;
    if (pos === 1) body.rows = [{ id: 2 }, { id: 3 }];
    if (pos === 2) res.statusCode = 403;
  }
  if (type === 'offline' && pos === 1) return req.socket.destroy();
  if (type === 'businessError' && pos === 1) body = { success: false, error: 'expired', rows: [] };
  res.setHeader('Content-Type', 'application/json');
  if (type === 'fields') {
    return res.end('{"total":2,"rows":[{"id":9007199254740992,"shippingRegion":"North","pin":"sensitive",' +
      '"net":0.123456789012345678},{"id":9007199254740993,"shippingRegion":"South"}]}');
  }
  if (type === 'duplicateFields' && pos === 1) {
    return res.end('{"total":4,"rows":[{"id":3,"qty":9,"qty":2},{"id":4}]}');
  }
  if (type === 'values' && repeat && pos === 1) rows[0].team = 'B';
  if (type === 'composite') rows.forEach((row, i) => { row.id = i; row.batch = pos; });
  if (type === 'cursor') body = { rows, nextCursor: pos === 0 ? 'abc' : null };
  if (type === 'graphql') {
    body = { data: { orders: { nodes: rows, pageInfo: { hasNextPage: pos === 0, endCursor: pos === 0 ? 'abc' : null } } } };
  }
  res.end(JSON.stringify(body));
}

async function exercise(browser, url, type) {
  hits.delete(type);
  const page = await browser.newPage();
  const origins = new Set([url]);
  const ring = createNetworkRingCollector(origins);
  ring.attachPage(page, 'fixture');
  try {
    await page.goto(url + '/?case=' + type);
    for (let i = 0; i < 100 && !ring.listApis('fixture', '/api?').length; i++) await page.waitForTimeout(20);
    const rec = ring.listApis('fixture', '/api?')[0];
    if (type === 'bulk') {
      const args = { req_id: rec.reqId, record_key: 'id', stream_pages: true, max_records: 20000,
        scope_filters: { case: type, team: 'A' }, fetch_all_pages: true };
      const sizes = [0, 0];
      for (let i = 0; i <= 14; i++) {
        const part = await captureApiDataset(page, ring, 'fixture', args, origins, 'guided_auto');
        assert.equal(part.ok, true, part.error);
        assert.equal(part.sequence, i);
        if (part.done) {
          assert.equal(part.count, 10001);
          assert.deepEqual(sizes, [10001, 10001]);
          assert.equal(part.coverage, undefined);
          return;
        }
        if (i === 1) {
          const duplicate = await captureApiDataset(page, ring, 'fixture', args, origins, 'guided_auto');
          assert.equal(duplicate.error, 'COLLECTION_SCOPE_MISMATCH');
        }
        sizes[part.pass - 1] += part.records.length;
        args.continuation = part.continuation;
      }
      assert.fail('Missing final evidence');
    }
    const out = await captureApiDataset(page, ring, 'fixture', {
      req_id: rec.reqId, record_key: type === 'composite' ? ['batch', 'id'] : 'id',
      ...(type === 'graphql' ? { items_path: 'data.orders.nodes', page_param: 'after' } : {}),
      ...(type === 'cursor' ? { page_param: 'cursor' } : {}),
      scope_filters: { case: type, team: type === 'scope' ? 'B' : 'A' }, fetch_all_pages: true,
    }, origins, 'guided_auto');
    if (type === 'post') {
      assert.equal(hits.get(type), 1);
      return assert.equal(out.error, 'POST_PAGINATION_BLOCKED');
    }
    if (type === 'scope') return assert.equal(out.error, 'COLLECTION_SCOPE_MISMATCH');
    assert.equal(out.ok, true, out.error);
    const { coverage, records } = out;
    assert.notEqual(coverage.status, 'complete');
    if (type === 'denied') {
      assert.equal(coverage.reason, 'COLLECTION_AUTH_EXPIRED');
      return assert.ok(coverage.issues.includes('COLLECTION_DUPLICATE_KEY'));
    }
    if (type === 'offline') {
      const blocked = await captureApiDataset(page, ring, 'fixture', {
        req_id: rec.reqId, fetch_all_pages: true, scope_filters: { case: type, team: 'A' },
        record_key: 'team', expected_scope_digest: coverage.scope_digest,
      }, origins, 'guided_auto');
      assert.equal(blocked.error, 'COLLECTION_SCOPE_MISMATCH');
      assert.deepEqual(records.map(row => row.id), [1, 2]);
      return assert.equal(coverage.reason, 'COLLECTION_INTERRUPTED');
    }
    if (type === 'businessError' || type === 'duplicateFields') return assert.equal(coverage.reason, 'COLLECTION_RESPONSE_INVALID');
    if (type === 'fields') {
      assert.equal(records[0].shippingRegion, 'North');
      assert.ok(!JSON.stringify(out).includes('sensitive'));
      assert.notEqual(records[0].id, records[1].id);
      return assert.equal(records[0].net, '0.123456789012345678');
    }
    if (type === 'drift') return assert.equal(coverage.reason, 'COLLECTION_TOTAL_CONFLICT');
    if (['replace', 'values'].includes(type)) return assert.equal(coverage.reason, 'COLLECTION_DATA_CHANGED');
    assert.equal(records.length, type === 'big' ? 3000 : type === 'widepage' ? 4400 : 4);
    assert.equal(coverage.distinct_keys, records.length);
    assert.equal(coverage.consistency, 'matched');
    assert.equal(coverage.traversal, 'exhausted');
  } finally {
    await page.close();
  }
}

test('ordinary source controls', { timeout: 300000 }, async t => {
  const { chromium } = require(resolve(process.env.SWARM_TEST_MODULES, 'playwright'));
  const server = createServer(serve);
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  const url = 'http://127.0.0.1:' + server.address().port;
  let browser;
  try {
    browser = await chromium.launch({ executablePath: process.env.WORKPAL_TEST_CHROMIUM || undefined });
    const stress = process.env.WORKPAL_REPEAT_COLLECTION === '1';
    for (const type of ['control', 'zero', 'bulk', 'big', 'widepage', 'duplicateFields', 'localcount', 'fields', 'composite', 'offset', 'cursor', 'graphql',
      'drift', 'replace', 'denied', 'businessError', 'scope', 'values', 'offline', 'post']) {
      await t.test(type, async () => {
        const rounds = ['control', 'offset', 'cursor', 'graphql'].includes(type) ? 30 : 3;
        for (let n = 0; n < (stress ? rounds : 1); n++) {
          await exercise(browser, url, type);
          assert.equal(browser.contexts().length, 0);
        }
      });
    }
    await t.test('overlapping recycled grid windows in a same-origin iframe', async () => {
      const page = await browser.newPage();
      await page.goto(url + '/?case=grid');
      await page.setContent('<iframe src="/grid"></iframe>');
      const frame = page.frames()[1];
      await frame.setContent(`<div id="grid" role="grid" aria-rowcount="21" style="height:100px;overflow:auto">
        <div style="height:420px"><div role="row"><b role="columnheader">id</b></div><div id="rows"></div></div>
        </div><script>
        function render() {
          const n = Math.min(14, Math.floor(grid.scrollTop / 20));
          rows.style.marginTop = n * 20 + 'px';
          rows.innerHTML = Array.from({length:6}, (_, i) => '<div role="row" aria-rowindex="'+(n+i+2)+
            '"><span role="gridcell">'+(n+i)+'</span></div>').join('');
        }
        grid.onscroll = render;
        grid.scrollTop = 100;
        render();
        </script>`);
      const result = await collectPaginatedTable(page, {frame_id:'frame_1',record_key:'id'}, new Set([url]));
      assert.deepEqual(result.records?.map(r => Number(r.id)), Array.from({length:20}, (_, i) => i), result.error);
      assert.equal(result.coverage.status, 'unknown');
      assert.equal(await frame.evaluate(() => grid.scrollTop), 100);
      // A disjoint replacement viewport cannot prove continuity even with consecutive indices.
      await frame.evaluate(() => {
        grid.onscroll = () => {
          const n = grid.scrollTop > 0 ? 6 : 0;
          rows.innerHTML = Array.from({length:6}, (_, i) => '<div role="row" aria-rowindex="'+(n+i+2)+
            '"><span role="gridcell">'+(n+i)+'</span></div>').join('');
        };
      });
      const disjoint = await collectPaginatedTable(page, {frame_id:'frame_1',record_key:'id'}, new Set([url]));
      assert.equal(disjoint.coverage.reason, 'COLLECTION_PAGE_GAP');
      assert.equal(disjoint.coverage.captured_rows, 6);
      await page.close();
    });
  } finally {
    await browser?.close();
    server.close();
  }
});

test('already observed POST pages require a continuous chain and never redispatch', async () => {
  const origin = 'https://orders.test';
  const page = { url: () => origin + '/orders' };
  const origins = new Set([origin]);
  const ring = createNetworkRingCollector(origins);
  for (const [reqId, after, endCursor, id, team] of [
    ['a', null, 'next', 1, 'one'], ['b', 'next', null, 2, 'one'],
    ['c', 'wrong', null, 3, 'one'], ['d', 'next', null, 2, 'two'],
  ]) {
    ring.pushEntry('grid', {
      reqId, documentUrl: page.url(), url: origin + '/graphql', method: 'POST', status: 200,
      reqBodyJson: { operationName: 'Orders', variables: { team, after } },
      data: { data: { orders: { nodes: [{ id }], pageInfo: { endCursor, hasNextPage: Boolean(endCursor) } } } },
    });
  }
  const read = (second) => captureApiDataset(page, ring, 'grid', {
    req_id: 'a', observed_page_ids: [second], items_path: 'data.orders.nodes', record_key: 'id',
    page_param: 'after', scope_filters: { team: 'one' },
  }, origins, 'read_only');
  const result = await read('b');
  assert.equal(result.records.length, 2);
  assert.equal(result.coverage.status, 'unknown');
  assert.equal(result.coverage.consistency, 'unchecked');
  assert.equal((await read('c')).error, 'COLLECTION_PAGE_GAP');
  assert.equal((await read('d')).error, 'COLLECTION_SCOPE_MISMATCH');
});

test('recovery drafts are editable and never dispatch an operation', { timeout: 25000 }, async () => {
  const { chromium } = require(resolve(process.env.SWARM_TEST_MODULES, 'playwright'));
  const frontend = resolve(__dirname, '../../jiuwenswarm/channels/web/frontend');
  const { build } = require(resolve(frontend, 'node_modules/esbuild'));
  const { outputFiles } = await build({
    absWorkingDir: frontend, bundle: true, write: false, jsx: 'automatic',
    stdin: { resolveDir: frontend, loader: 'tsx', contents: `
      import { createRoot } from 'react-dom/client';
      import i18n from 'i18next';
      import zh from './src/i18n/locales/zh.json';
      import { WorkbenchCollectionCard } from './src/genesis/workbench/WorkbenchCollectionCard';
      i18n.init({ lng: 'zh', resources: { zh: { translation: zh } } }).then(() => {
        const coverage = { status:'partial', captured_rows: 12, reason:'COLLECTION_INTERRUPTED',
          scope_digest:'a'.repeat(64), captured_pages:2 };
        const item = { dataset_id:'ds_'+'b'.repeat(32), coverage };
        createRoot(document.getElementById('root')).render(
          <>
            <WorkbenchCollectionCard item={item} history={false} t={i18n.t.bind(i18n)}
              onDraft={draft => document.querySelector('textarea').value = draft} />
            <WorkbenchCollectionCard item={{ coverage: { status: 'unknown', reason: 'DATASET_BUDGET_EXCEEDED', recovery: 'split' } }}
              history={false} t={i18n.t.bind(i18n)} onDraft={draft => document.querySelector('textarea').value = draft} />
          </>
        );
      });
    ` },
  });
  const browser = await chromium.launch({ executablePath: process.env.WORKPAL_TEST_CHROMIUM || undefined });
  try {
    const page = await browser.newPage({ viewport: { width: 390, height: 680 } });
    const requests = [];
    page.on('request', req => requests.push(req.method()));
    await page.setContent('<div id="root"></div><textarea></textarea>');
    await page.addScriptTag({ content: outputFiles[0].text });
    await page.getByRole('button', { name: '起草重新采集请求' }).click({ timeout: 3000 });
    assert.match(await page.locator('textarea').inputValue(), /retry_dataset_id=ds_b{32}/);
    assert.match(await page.getByRole('alert').innerText(), /已达桌面处理上限/);
    await page.getByRole('button', { name: '起草分批方案' }).click({ timeout: 3000 });
    assert.match(await page.locator('textarea').inputValue(), /不重叠.*确认前不要执行/);
    assert.deepEqual(requests, []);
  } finally {
    await browser.close();
  }
});
