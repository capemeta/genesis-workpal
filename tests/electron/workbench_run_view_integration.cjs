'use strict';

// Run with SWARM_TEST_MODULES pointing to installed Playwright modules.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const http = require('node:http');
const { once } = require('node:events');
const path = require('node:path');
const frontend = path.resolve(__dirname, '../../jiuwenswarm/channels/web/frontend');
const { build } = require(path.join(frontend, 'node_modules/esbuild'));

test('the real WorkPal skill view recovers the existing run after a reload and resumes that run', { timeout: 45000 }, async () => {
  const { chromium } = require(path.join(process.env.SWARM_TEST_MODULES, 'playwright'));
  const { outputFiles } = await build({
    absWorkingDir: frontend, bundle: true, write: false, jsx: 'automatic',
    define: { 'import.meta.env': '{}' },
    stdin: {
      resolveDir: frontend, loader: 'tsx', contents: `
        import { createRoot } from 'react-dom/client';
        import i18n from 'i18next';
        import { initReactI18next } from 'react-i18next';
        import base from './src/i18n/locales/en.json';
        import strings from './src/i18n/overrides/genesis.en.json';
        import { WorkbenchSkillRunnerView } from './src/genesis/workbench/WorkbenchSkillRunnerView';
        i18n.use(initReactI18next).init({ lng: 'en', resources: { en: { translation: { workbenchRuntime: { ...base.workbenchRuntime, ...strings.workbenchRuntime } } } } }).then(() => {
          createRoot(document.getElementById('root')).render(
            <WorkbenchSkillRunnerView slug="fixture" tabId={'tab_' + 'a'.repeat(32)}
              existingRun={{ sessionId: 'wb_fixture', instanceId: 'wbi_fixture', runId: 'run_fixture' }}
              appId="orders" agentId="default-general" execMode="guided_auto" onBack={() => {}} />,
          );
        });
      `,
    },
  });
  const routeBase = '/api/genesis/workbench/runtime/runs/run_fixture';
  const session = { wb_session_id: 'wb_fixture', session_instance_id: 'wbi_fixture' };
  const writes = [];
  const reads = [];
  const paused = {
    run_id: 'run_fixture', state_version: 2, status: 'paused', step_index: 1, goal_count: 2,
    verification: 'unknown', actions: ['resume'], reason_key: null, observed_rows: null,
  };
  const completed = { ...paused, status: 'completed', step_index: 2, state_version: 3, actions: [] };
  let current = paused;
  let denied = false;
  let queue = [];
  const host = http.createServer(async (req, res) => {
    const route = new URL(req.url, 'http://localhost').pathname;
    if (route === '/') {
      res.setHeader('Content-Type', 'text/html; charset=utf-8');
      res.end('<div id="root"></div><script src="/ui.js"></script>');
      return;
    }
    if (route === '/ui.js') {
      res.setHeader('Content-Type', 'application/javascript');
      res.end(outputFiles[0].contents);
      return;
    }
    if (req.method !== 'GET') {
      const parts = [];
      for await (const part of req) parts.push(part);
      writes.push([route, JSON.parse(Buffer.concat(parts).toString('utf8'))]);
      if (denied) {
        res.writeHead(403, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ error: { code: 'WORKBENCH_PERMISSION_CHANGED' } }));
        return;
      }
      current = completed;
      // Simulate a committed resume whose response was lost.
      res.writeHead(200, { 'Content-Type': 'application/json', 'Content-Length': '512' });
      res.write('{"run_id":', () => res.destroy());
      return;
    }
    if (route !== routeBase) {
      res.writeHead(404).end();
      return;
    }
    reads.push(Object.fromEntries(new URL(req.url, 'http://localhost').searchParams));
    const data = queue.shift() ?? current;
    if (data.error) res.statusCode = data.error;
    res.setHeader('Content-Type', 'application/json');
    res.end(JSON.stringify(data.error ? { error: { code: data.code } } : data));
  });
  host.listen(0, '127.0.0.1');
  await once(host, 'listening');
  let browser;
  try {
    browser = await chromium.launch({ executablePath: process.env.WORKPAL_TEST_CHROMIUM || undefined });
    const page = await browser.newPage();
    page.setDefaultTimeout(4000);
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    const resume = page.getByRole('button', { name: 'Resume from checkpoint' });
    const refresh = page.getByRole('button', { name: 'Check original run again' });
    const ended = page.getByText('Verifiable steps ended. Full data coverage is unverified.');
    await page.goto('http://127.0.0.1:' + host.address().port);
    await resume.waitFor();
    await page.reload();
    await resume.click();
    await ended.waitFor();
    assert.deepEqual(writes, [[routeBase + '/resume', {
      ...session, context_tab_id: 'tab_' + 'a'.repeat(32), app_id: 'orders',
      agent_id: 'default-general', mode: 'guided_auto', expected_state_version: 2,
    }]]);
    assert.ok(reads.length >= 3);
    const running = { ...paused, status: 'running', state_version: 4, actions: ['stop'] };
    const faults = [
      [{ ...paused, run_id: 'run_other' }],
      [{ ...completed, step_index: 1 }],
      [{ ...completed, actions: ['resume'] }],
      [{ ...completed, verification: 'verified', goal_count: 0, step_index: 0 }],
      [{ ...paused, actions: 'resume' }],
      [{ ...paused, observed_rows: undefined }],
      [{ ...completed, verification: 'verified', intent_digest: 'e'.repeat(64) }],
      [running, { ...completed, state_version: 5, step_index: 3, goal_count: 3 }],
      [running, { ...paused, state_version: 5, step_index: 0 }],
      [running, completed],
      [running, { ...completed, state_version: 4 }],
      [running, { error: 403 }],
      [running, { error: 409, code: 'WORKBENCH_EVIDENCE_CHANGED' }],
    ];
    for (let repeat = 0; repeat < 3; repeat++) {
      for (const samples of faults) {
        queue = samples.slice();
        await page.reload();
        await refresh.waitFor();
        assert.equal(queue.length, 0);
        assert.equal(await resume.count(), 0);
        assert.equal(await ended.count(), 0);
        assert.equal(await page.getByTestId('workbench-step-progress').count(), 0);
        if (samples[0] === running) current = { ...completed, state_version: 5 };
        await refresh.click();
        await ended.waitFor();
      }
    }
    for (const query of reads) assert.deepEqual(query, session);
    assert.equal(writes.length, 1);
    // A status read may still be available while action permission has been revoked.
    current = paused;
    denied = true;
    await page.reload();
    await resume.click();
    await refresh.waitFor();
    await page.getByText(/permissions changed/).waitFor();
    assert.equal(await resume.count(), 0);
    current = { ...paused, actions: [] };
    await refresh.click();
    await page.getByText(/workflow version changed/).waitFor();
    current = { ...paused, state_version: 3, actions: [] };
    await refresh.click();
    await page.getByText(/can’t be resumed/).waitFor();
    assert.equal(await resume.count(), 0);
    assert.equal(writes.length, 2);
    assert.deepEqual(errors, []);
  } finally {
    await browser?.close();
    host.close();
  }
});

test('local Chromium detects changed storage, cookies and a new wrapper in the same session', async () => {
  const { createIdentityGuard } = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');
  const { chromium } = require(path.join(process.env.SWARM_TEST_MODULES, 'playwright'));
  const fs = require('node:fs');
  const root = fs.mkdtempSync(path.join(require('node:os').tmpdir(), 'wp-guard-'));
  const browser = await chromium.launch({ executablePath: process.env.WORKPAL_TEST_CHROMIUM });
  try {
    const page = await browser.newPage();
    await page.route('http://localhost/**', route => route.fulfill({ body: '<main>Orders</main>' }));
    await page.goto('http://localhost/orders');
    await page.evaluate(() => localStorage.setItem('current', 'first-account'));
    const guard = createIdentityGuard([page], root, 'a');
    assert.equal(await guard(), true);
    assert.equal(await guard(), true);
    await page.evaluate(() => localStorage.setItem('current', 'other-account'));
    assert.equal(await guard(), false);
    assert.equal(await createIdentityGuard([page], root, 'a')(), false);
    const other = createIdentityGuard([page], root, 'b');
    assert.equal(await other(), true);
    await page.context().addCookies([{ name: 'auth', value: 'test-account', url: 'http://localhost/', httpOnly: true }]);
    assert.equal(await other(), false);
    const scoped = createIdentityGuard([page], root, 'scoped');
    assert.equal(await scoped(), true);
    await page.context().addCookies([{ name: 'auth', value: 'changed', domain: 'localhost', path: '/orders', httpOnly: true }]);
    assert.equal(await scoped(), false);
    for (const file of fs.readdirSync(root)) {
      assert.match(fs.readFileSync(path.join(root, file), 'utf8'), /^[a-f0-9]{64}$/);
    }
  } finally {
    await browser.close();
    for (const file of fs.readdirSync(root)) fs.unlinkSync(path.join(root, file));
    fs.rmdirSync(root);
  }
});
