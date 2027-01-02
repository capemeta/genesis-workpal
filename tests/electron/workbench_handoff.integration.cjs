'use strict';

const assert = require('node:assert/strict');
const { once } = require('node:events');
const { mkdtempSync } = require('node:fs');
const http = require('node:http');
const os = require('node:os');
const path = require('node:path');
const { app, BrowserWindow, BaseWindow, View, WebContentsView, session, shell, webContents } = require('electron');
const { createTargetHandler } = require('../../jiuwenswarm/channels/desktop/electron/browser_panels.cjs');
const { createWorkbenchViews } = require('../../jiuwenswarm/channels/desktop/electron/workbench_views.cjs');

if (process.env.WORKPAL_HANDOFF_PORT) app.commandLine.appendSwitch('remote-debugging-port', process.env.WORKPAL_HANDOFF_PORT);
app.setPath('userData', mkdtempSync(path.join(process.env.WORKPAL_HANDOFF_FILE
  ? path.dirname(process.env.WORKPAL_HANDOFF_FILE) : os.tmpdir(), 'workpal-handoff-')));
const site = http.createServer((req, res) => {
  if (req.url === '/login-challenge') {
    res.writeHead(200, { 'Content-Type': 'application/json' });
    return res.end(JSON.stringify({ list: [{ key: 'fixture-private-46' }] }));
  }
  res.setHeader('Content-Type', 'text/html');
  res.end(req.url === '/login'
    ? '<form><input type=password><button type="button" onclick="location.href=&quot;/orders&quot;">Sign in</button></form>'
    : '<main data-account-id="a" data-org-id="b"><table><tr><td>Order 1</td></tr></table></main>');
});

app.whenReady().then(async () => {
  site.listen(0, '127.0.0.1');
  await once(site, 'listening');
  const origin = 'http://127.0.0.1:' + site.address().port;
  const owner = new BrowserWindow({ width: 960, height: 720, show: true });
  await owner.loadURL('data:text/html,<title>Workbench fixture</title>');
  const wb = createWorkbenchViews({ BaseWindow, View, WebContentsView, session, shell, getOwner: () => owner });
  const { tabId } = await wb.open('tab_' + 'a'.repeat(32), origin + '/orders', 'Orders', { embedded: true, appId: 'orders' });
  const contents = webContents.getAllWebContents().find(c => c.getURL() === origin + '/orders');
  if (process.env.WORKPAL_HANDOFF_PORT) {
    wb.setViewport(tabId, { x: 0, y: 0, width: 700, height: 600 });
    const front = path.resolve(__dirname, '../../jiuwenswarm/channels/web/frontend');
    const { outputFiles } = require(path.join(front, 'node_modules/esbuild')).buildSync({
      stdin: { contents: `
        import { createRoot } from 'react-dom/client';
        import { WorkbenchHandoffSlot } from './src/genesis/workbench/WorkbenchHandoffSlot';
        import { useWorkbenchStore as store } from './src/genesis/workbench/useWorkbenchStore';
        import i18n from './src/i18n';
        const root = createRoot(document.querySelector('main'));
        window.showPrompt = async data => {
          await i18n.changeLanguage('zh');
          const id = data.tab_id;
          window.approval = undefined;
          window.fetch = async (url, opts) => {
            if (!String(url).endsWith('/runtime/approval')) throw Error('Unexpected API');
            window.approval = JSON.parse(opts.body);
            return Response.json({ok:true});
          };
          store.setState({ activeTabId:id, openTabs:[{tabId:id, appId:'orders', embedded:true}],
            automationRunByTab:{[id]:{ status:'waiting_approval', pendingApproval:{
              tabId:id, targetTabId:id, runtimeTurnId:data.turn_id, runtimeSessionId:data.wb_session_id,
              action:{type:data.action_type}, runtimeApprovalId:data.approval_id,
              handoff:{reason:data.reason_code,checking:false},
            }}} });
          root.render(<WorkbenchHandoffSlot apps={new Map([['orders',{name:'Orders'}]])}/>);
        };
      `, resolveDir: front, loader: 'tsx' },
      bundle: true, jsx: 'automatic', platform: 'browser', write: false, outfile: 'ui.js',
      loader: { '.svg':'dataurl','.png':'dataurl','.jpg':'dataurl','.woff':'empty','.woff2':'empty','.ttf':'empty' },
      define: { 'import.meta.env':'{}' },
    });
    await owner.loadURL('data:text/html,<main></main>');
    await owner.webContents.executeJavaScript(outputFiles[0].text);
    const resolver = createTargetHandler({
      token: 'fixture',
      ensureView: (identity, lease) => wb.acquireMcpTarget(identity.sessionId.slice(10), lease),
      getView: (id, lease) => wb.getMcpTarget(id.slice(10), lease),
      changed: () => {},
      handleAutomation: (route, body) => route === '/automation/handoff' && wb.authenticationHandoff(body),
    });
    const server = http.createServer((req, res) => {
      if (req.url === '/enter-login-code') {
        return contents.executeJavaScript(`(async () => {
          const input = document.querySelector('input');
          input.value = 'fixture-private-46';
          await fetch('/login-challenge', { method: 'POST', body: input.value });
          return window.__genesisApiRing?.length || 0;
        })()`).then(total => res.end(String(total)));
      }
      if (req.url === '/change-org') {
        return contents.executeJavaScript('document.querySelector("main").dataset.orgId = "other"')
          .then(() => res.end('ok'));
      }
      if (req.url === '/card') {
        let raw = '';
        req.on('data', chunk => { raw += chunk; });
        req.on('end', async () => {
          try {
            await owner.webContents.executeJavaScript('window.showPrompt(' + JSON.stringify(JSON.parse(raw)) + ')');
            const proof = await owner.webContents.executeJavaScript(`(async () => {
              const button = () => document.querySelector('[data-testid=interaction-verify]');
              for (let i = 0; i < 100 && !button(); i++) await new Promise(r => setTimeout(r, 20));
              button().click();
              button().click();
              for (let i = 0; i < 80 && !button().disabled; i++) await new Promise(r => setTimeout(r, 15));
              return { request: window.approval, checking: button().disabled,
                cards: document.querySelectorAll('[data-testid=interaction-card]').length };
            })()`);
            res.end(JSON.stringify(proof));
          } catch (err) {
            res.writeHead(500).end(String(err));
          }
        });
        return;
      }
      if (req.url === '/login' || req.url === '/complete') {
        const operation = req.url === '/login' ? contents.loadURL(origin + '/login')
          : contents.executeJavaScript('document.querySelector("button").click()').then(async () => {
            for (let i = 0; i < 100 && contents.getURL() !== origin + '/orders'; i++) {
              await new Promise(resolve => setTimeout(resolve, 20));
            }
          });
        return operation.then(() => res.end('ok'));
      }
      return resolver(req, res);
    });
    server.listen(0, '127.0.0.1');
    await once(server, 'listening');
    await new Promise(resolve => setTimeout(resolve, 150));
    require('node:fs').writeFileSync(process.env.WORKPAL_HANDOFF_FILE,
      JSON.stringify({ origin, tabId, resolver: 'http://127.0.0.1:' + server.address().port }));
    const monitor = setInterval(() => {
      if (!require('node:fs').existsSync(process.env.WORKPAL_HANDOFF_FILE)) {
        clearInterval(monitor);
        app.exit(0);
      }
    }, 100);
    setTimeout(() => app.exit(1), 90000);
    return;
  }
  const lease = { leaseId: 'fixture', ownerPid: process.pid };
  const target = await wb.acquireMcpTarget(tabId, lease);
  assert.ok(target.targetId);
  const show = () => wb.setViewport(tabId, { x: 0, y: 0, width: 700, height: 600 });
  show();
  const clip = owner.contentView.children.find(c => c.children?.some(v => v.webContents === contents));
  assert.ok(clip && clip.getVisible());
  assert.ok(owner.isVisible() && !owner.isMinimized());
  wb.hideAllEmbedded();
  assert.equal(clip.getVisible(), false);
  assert.ok(await contents.executeJavaScript('innerWidth > 0'));
  show();
  const request = action => wb.authenticationHandoff({ tabId, ...lease, targetId: target.targetId, action });
  await new Promise(resolve => setTimeout(resolve, 100));
  await contents.loadURL(origin + '/login');
  assert.equal((await wb.authenticationHandoff({ tabId, ...lease, targetId: 'wrong', action: 'begin' })).state, 'unavailable');
  assert.equal((await wb.authenticationHandoff({ tabId, ...lease, leaseId: 'wrong', targetId: target.targetId,
    action: 'begin' })).state, 'unavailable');
  assert.equal(wb.getCdpTargetId(tabId).targetId, target.targetId);
  assert.ok(await contents.executeJavaScript('document.querySelector("input").checkVisibility()'));
  owner.hide();
  assert.equal((await request('begin')).state, 'unavailable');
  owner.show();
  assert.deepEqual(await request('begin'), { state: 'sign_in', availability: 'visible' });
  assert.equal(await wb.captureThumbnail(tabId), null);
  assert.deepEqual(await wb.listCapturedApis(tabId), { apis: [] });
  assert.equal((await request('finish')).state, 'unavailable');
  wb.hideAllEmbedded();
  assert.equal((await request('verify')).availability, 'switchable');
  show();
  await contents.loadURL(origin + '/orders?filter=other');
  assert.equal((await request('verify')).state, 'not_ready');
  await contents.loadURL(origin + '/orders');
  assert.equal((await request('verify')).state, 'ready');
  await contents.executeJavaScript('document.querySelector("main").dataset.orgId = "other"');
  assert.equal((await request('verify')).state, 'identity_unverified');
  assert.equal((await request('finish')).state, 'unavailable');
  owner.hide();
  assert.equal((await request('verify')).state, 'unavailable');
  assert.equal(wb.getCdpTargetId(tabId).targetId, target.targetId);
  wb.releaseLease(tabId, lease.leaseId);
  assert.equal((await request('verify')).state, 'unavailable');
  console.log('Electron: visible, hidden with layout, same target after login');
  app.exit(0);
}).catch(error => {
  console.error(error);
  app.exit(1);
});
