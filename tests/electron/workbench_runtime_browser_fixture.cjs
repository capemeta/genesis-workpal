'use strict';

const http = require('node:http');
const net = require('node:net');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { once } = require('node:events');
const { createHash } = require('node:crypto');
const { chromium } = require(path.join(process.env.SWARM_TEST_MODULES, 'playwright'));

async function main() {
  const portProbe = net.createServer();
  portProbe.listen(0, '127.0.0.1');
  await once(portProbe, 'listening');
  const debugPort = portProbe.address().port;
  await new Promise((resolve) => portProbe.close(resolve));
  const profile = fs.mkdtempSync(path.join(fs.realpathSync.native(os.tmpdir()), 'workpal-e2e-'));
  let context;
  try {
    context = await chromium.launchPersistentContext(profile, {
    executablePath: process.env.WORKPAL_TEST_CHROMIUM || undefined,
    args: [`--remote-debugging-port=${debugPort}`],
    });
  } catch (error) {
    fs.rmSync(profile, { recursive: true, force: true, maxRetries: 5 });
    throw error;
  }
  const targets = new Map();
  const tabs = [];
  const links = route => ['match', 'conflict', 'different-time', 'live', 'offline-0', 'offline-1', 'offline-2']
    .map(period => `<a href="/${route}?period=${period}">${period}</a>`).join('');
  const timestamp = (route, period) =>
    route.endsWith('ledger') && period === 'different-time' ? '2026-12-17T09:00:00Z' : '2026-12-17T08:00:00Z';
  const hits = { orders: 0, signIn: 0, interruptedPage: 0, hundred: [] };
  const serve = (req, res) => {
    const url = new URL(req.url, 'http://127.0.0.1');
    const tab = decodeURIComponent(url.pathname.slice(1));
    if (tab.startsWith('workbench:')) {
      const target = targets.get(tab);
      const requestedApp = url.searchParams.get('app_id');
      res.writeHead(target && (
        (requestedApp === 'orders' && !tab.endsWith('c')) || (requestedApp === 'ledger' && tab.endsWith('b'))
        || (requestedApp === 'warehouse' && tab.endsWith('c'))
      ) ? 200 : 404,
        { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ targetId: target }));
      return;
    }
    if (url.pathname === '/hits') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify(hits));
      return;
    }
    if (url.pathname === '/open-cards' && req.method === 'POST') {
      tabs[0].goto(`http://127.0.0.1:${host.address().port}/cards`).then(
        () => { res.writeHead(204); res.end(); },
        () => { res.writeHead(500); res.end(); },
      );
      return;
    }
    if (url.pathname === '/cards') {
      res.setHeader('Content-Type', 'text/html;charset=utf-8');
      res.end(`<section id="orders"><article><b id="first" class="code">A</b><span class="note">A1</span></article>
        <article><b class="code">B</b></article>
        <article><b id="last" class="code">C</b><span class="note">C1</span></article></section>
        <nav><span aria-current="page">1</span>共1页，共3条</nav>`);
      return;
    }
    if (url.pathname === '/open-hundred' && req.method === 'POST') {
      hits.hundred.length = 0;
      tabs[0].goto(`http://127.0.0.1:${host.address().port}/hundred.jsp`).then(
        () => { res.writeHead(204); res.end(); },
        () => { res.writeHead(500); res.end(); },
      );
      return;
    }
    if (url.pathname === '/hundred.jsp') {
      const n = Number(url.searchParams.get('p') || 1);
      hits.hundred.push(n);
      res.setHeader('Content-Type', 'text/html;charset=utf-8');
      const link = n < 100 ? `<a rel="next" href="?p=${n + 1}">下一页</a>` : '';
      res.end(`<table><tr><th>ID</th><th>Amount</th><th>Status</th></tr>
        <tr><td>${n}</td><td><input readonly value="${n}.05"></td><td>open</td></tr></table>
        <nav><span aria-current="page">${n}</span>共100页，共100条 ${link}</nav><a href="/snapshot">Snapshot</a>`);
      return;
    }
    if (url.pathname === '/open-ledger' && req.method === 'POST') {
      tabs[1].goto(`http://127.0.0.1:${ledgerHost.address().port}/home`).then(
        () => { res.writeHead(204); res.end(); },
        () => { res.writeHead(500); res.end(); },
      );
      return;
    }
    if (url.pathname === '/api/orders') {
      res.setHeader('Content-Type', 'application/json');
      res.end(JSON.stringify({ items: [{ id: '001' }], total: 1 }));
      return;
    }
    if (url.pathname === '/quality') {
      res.setHeader('Content-Type', 'text/html; charset=utf-8');
      res.end('<table><thead><tr><th>Batch</th><th>Accepted</th><th>Checked</th><th>Unit</th></tr></thead>'
        + '<tbody><tr><td>B001</td><td>1</td><td>2</td><td>pieces</td></tr>'
        + '<tr><td>B002</td><td>9</td><td>10</td><td>pieces</td></tr></tbody></table>'
        + '<a href="/quality.csv" download>Download CSV</a>');
      return;
    }
    if (url.pathname === '/quality.csv') {
      res.writeHead(200, { 'Content-Type': 'text/csv; charset=utf-8', 'Content-Disposition': 'attachment; filename=quality.csv' });
      res.end('batch,accepted,checked,unit\nB001,1,2,pieces\nB002,9,10,pieces\n');
      return;
    }
    if (url.pathname === '/snapshot') {
      res.setHeader('Content-Type', 'text/html; charset=utf-8');
      res.end(`<main>Snapshot${links('retail')}</main><script>fetch("/api/snapshot?team=A&page=1")</script>`);
      return;
    }
    if (['/retail', '/ledger'].includes(url.pathname)) {
      const period = url.searchParams.get('period');
      const query = new URLSearchParams({ as_of: timestamp(url.pathname, period), period });
      const route = '/api' + url.pathname + '?' + query;
      res.setHeader('Content-Type', 'text/html; charset=utf-8');
      res.end(`<main>Daily records${links(url.pathname.slice(1))}</main><script>fetch(${JSON.stringify(route)})</script>`);
      return;
    }
    if (['/api/retail', '/api/ledger'].includes(url.pathname)) {
      const ledger = url.pathname.endsWith('ledger');
      const period = url.searchParams.get('period');
      const keys = !ledger || period !== 'conflict' ? ['001', '002', '003'] : ['001', '003', '004'];
      const amounts = !ledger || period !== 'conflict' ? ['10.10', '20.20', '-5.05'] : ['11.10', '-5.05', '19.20'];
      const index = ledger ? Number(url.searchParams.get('cursor') || 0) : Number(url.searchParams.get('page') || 1) - 1;
      if (period.startsWith('offline-') && index === 1) {
        hits.interruptedPage++;
        req.socket.destroy();
        return;
      }
      const items = [
        ledger ? { document: { ref: keys[index] }, value: { posted: amounts[index], unit: 'CNY' } }
          : { order: keys[index], amount: amounts[index], currency: 'CNY', group: index === 2 ? 'refund' : 'sales' },
      ];
      res.setHeader('Content-Type', 'application/json');
      if (period === 'live') {
        res.end(JSON.stringify(ledger
          ? { data: { rows: items, nextCursor: index < 2 ? String(index + 1) : null } }
          : { items, total: 3 }));
        return;
      }
      res.setHeader('X-WorkPal-Collection', '1');
      res.end(JSON.stringify({
        ...(ledger ? { data: { rows: items } } : { items }),
        workpal_collection: {
          snapshot: (ledger ? 'ledger-' : 'retail-') + period, grain: 'order',
          key: ledger ? 'document.ref' : 'order', items_path: ledger ? 'data.rows' : 'items',
          key_digest: createHash('sha256').update(JSON.stringify(keys)).digest('hex'),
          filters: { as_of: timestamp(url.pathname, period), period }, start_row: index,
          next: index === 2 ? null : String(index + (ledger ? 1 : 2)), total: ledger ? null : 3,
        },
      }));
      return;
    }
    if (url.pathname === '/api/snapshot') {
      const second = url.searchParams.get('page') === '2';
      res.setHeader('Content-Type', 'application/json');
      res.setHeader('X-WorkPal-Collection', '1');
      res.end(JSON.stringify({
        items: [{ id: second ? '002' : '001' }],
        workpal_collection: {
          snapshot: 'orders-release-a', grain: 'order', key: 'id', items_path: 'items',
          key_digest: createHash('sha256').update('["001","002"]').digest('hex'),
          filters: { team: 'A' }, start_row: second ? 1 : 0, next: second ? null : '2', total: 2,
        },
      }));
      return;
    }
    if (url.pathname === '/expired') {
      res.writeHead(302, { Location: '/sign-in' });
      res.end();
      return;
    }
    res.setHeader('Content-Type', 'text/html; charset=utf-8');
    if (url.pathname === '/orders') {
      hits.orders++;
      res.end('<main>Orders<a href="/snapshot">Snapshot</a></main><script>fetch("/api/orders")</script>');
    } else if (url.pathname === '/sign-in') {
      hits.signIn++;
      res.end('<main>Sign in</main>');
    } else {
      res.end(`<nav><a href="/orders">Orders</a><a href="/expired">Warehouse</a>${links('ledger')}</nav>`);
    }
  };
  const host = http.createServer(serve);
  const ledgerHost = http.createServer(serve);
  const warehouseHost = http.createServer(serve);
  try {
    host.listen(0, '127.0.0.1');
    ledgerHost.listen(0, '127.0.0.1');
    warehouseHost.listen(0, '127.0.0.1');
    await Promise.all([once(host, 'listening'), once(ledgerHost, 'listening'), once(warehouseHost, 'listening')]);
    const origin = `http://127.0.0.1:${host.address().port}`;
    const warehouseOrigin = `http://127.0.0.1:${warehouseHost.address().port}`;
    for (const suffix of ['a', 'b', 'c']) {
      const page = await context.newPage();
      tabs.push(page);
      await page.goto(suffix === 'c' ? warehouseOrigin + '/quality' : origin + '/home');
      const client = await context.newCDPSession(page);
      const { targetInfo } = await client.send('Target.getTargetInfo');
      targets.set(`workbench:tab_${suffix.repeat(32)}`, targetInfo.targetId);
      await client.detach();
    }
    process.stdout.write(JSON.stringify({
      origin, warehouseOrigin, ledgerOrigin: `http://127.0.0.1:${ledgerHost.address().port}`, cdp: `http://127.0.0.1:${debugPort}`,
    }) + '\n');
    process.stdin.resume();
    await once(process.stdin, 'end');
  } finally {
    host.close();
    ledgerHost.close();
    warehouseHost.close();
    await context.close();
    fs.rmSync(profile, { recursive: true, force: true, maxRetries: 5 });
  }
}

main().catch((error) => {
  process.stderr.write(String(error) + '\n');
  process.exitCode = 1;
});
