'use strict';

// Run with SWARM_TEST_MODULES pointing to node_modules containing Playwright.
const assert = require('node:assert/strict');
const http = require('node:http');
const { once } = require('node:events');
const path = require('node:path');
const { test } = require('node:test');
const {
  followVisibleLink,
  readVisibleTable,
} = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');

test('a real browser verifies the business view after navigation and rejects redirects and wrong objects', async () => {
  const { chromium } = require(path.join(process.env.SWARM_TEST_MODULES, 'playwright'));
  const server = http.createServer((req, res) => {
    res.setHeader('Content-Type', 'text/html; charset=utf-8');
    if (req.url === '/expired') {
      res.writeHead(302, { Location: '/sign-in' });
      res.end();
    } else if (req.url === '/home') {
      res.end('<nav><a href="/orders?team=A">Orders</a> <a href="/expired">Warehouse</a></nav>');
    } else if (req.url === '/orders?team=A') {
      res.end('<table><thead><tr><th>Order</th><th>Status</th></tr></thead><tbody><tr><td>001</td><td>Open</td></tr></tbody></table>');
    } else {
      res.end('<h1>Sign in</h1>');
    }
  });
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  const origin = `http://127.0.0.1:${server.address().port}`;
  const allowed = new Set([origin]);
  let browser;
  try {
    browser = await chromium.launch({ executablePath: process.env.WORKPAL_TEST_CHROMIUM || undefined });
    const page = await browser.newPage();
    const secondTab = await browser.newPage();
    await Promise.all([page.goto(origin + '/home'), secondTab.goto(origin + '/sign-in')]);

    const orderView = origin + '/orders?team=A';
    const selection = { column: 'Order', value: '001' };
    assert.deepEqual(await followVisibleLink(page, '/orders?team=A', allowed), { ok: true });
    const observed = await readVisibleTable(page, undefined, allowed, ['Order', 'Status'], '', orderView, selection);
    assert.deepEqual(observed.records, [{ Order: '001', Status: 'Open' }]);
    const wrongObject = await readVisibleTable(page, undefined, allowed, ['Order'], '', orderView, { ...selection, value: '1' });
    assert.equal(wrongObject.error, 'WORKBENCH_ROW_UNVERIFIED');
    const wrongTab = await readVisibleTable(secondTab, undefined, allowed, ['Order'], '', orderView, selection);
    assert.equal(wrongTab.error, 'WORKBENCH_PAGE_MISMATCH');
    await page.goto(origin + '/home');
    assert.equal((await followVisibleLink(page, '/expired', allowed)).error, 'WORKBENCH_PAGE_MISMATCH');
  } finally {
    await browser?.close();
    server.close();
  }
});
