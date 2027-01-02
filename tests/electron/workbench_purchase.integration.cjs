'use strict';

const assert = require('node:assert/strict');
const { DatabaseSync } = require('node:sqlite');
const { randomUUID } = require('node:crypto');
const { spawn } = require('node:child_process');
const { once } = require('node:events');
const { mkdtempSync, writeFileSync } = require('node:fs');
const http = require('node:http');
const os = require('node:os');
const path = require('node:path');
const { app, BrowserWindow, BaseWindow, WebContentsView, session, shell, webContents } = require('electron');
const { createWorkbenchViews } = require('../../jiuwenswarm/channels/desktop/electron/workbench_views.cjs');
const { createTargetHandler } = require('../../jiuwenswarm/channels/desktop/electron/browser_panels.cjs');

const root = mkdtempSync(path.join(os.tmpdir(), 'workpal-purchase-'));
app.setPath('userData', path.join(root, 'electron'));
const db = new DatabaseSync(':memory:');
db.exec('CREATE TABLE orders (org TEXT, id TEXT, amount TEXT, op TEXT UNIQUE, PRIMARY KEY(org,id))');
const insert = db.prepare('INSERT INTO orders VALUES(?,?,?,?)');
const find = db.prepare('SELECT * FROM orders WHERE org=? AND id=?');
const audit = [];
const secret = randomUUID();
let hide = false;
let slow = false;
let writable = true;
let autosave = false;
let race = false;
let revoke = false;
let reject = false;
const rejected = new Map();
const sessionId = randomUUID();

const site = http.createServer(async (req, res) => {
  if (req.url === '/entry' && req.method === 'GET') {
    res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8',
      'Set-Cookie': 'procurement=' + sessionId + '; HttpOnly; SameSite=Strict; Path=/' });
    return res.end(`<form id="purchase" data-organization="HQ" data-currency="CNY" data-principal="buyer" data-grant="grant1">
      <input id="order" required><input id="amount" required>
      <input name="operation_id" type="hidden">
      <button id="submitOrder" type="button">Save</button>
    </form><script>
      const form = document.querySelector('form');
      const submit = document.querySelector('button');
      submit.onclick = () => {
        const request = new XMLHttpRequest();
        request.open('POST', '/commit', false);
        request.send(JSON.stringify({org:form.dataset.organization, principal:form.dataset.principal,
          grant:form.dataset.grant, id:order.value,
          amount:amount.value, op:form.elements.operation_id.value}));
        if (request.status === 201 || request.status === 422) {
          form.elements.operation_id.value = '';
          form.reset();
        }
      };
    </script>`);
  }
  if (req.method !== 'POST' || req.url !== '/commit') return res.writeHead(404).end();
  let raw = '';
  for await (const chunk of req) raw += chunk;
  const row = JSON.parse(raw);
  if (req.headers.cookie !== 'procurement=' + sessionId || row.org !== 'HQ' || row.principal !== 'buyer' ||
      row.grant !== 'grant1' || !writable) return res.writeHead(403).end();
  audit.push(row);
  if (reject) {
    reject = false;
    rejected.set(row.op, row);
    hide = true;
    res.writeHead(422).end();
    return;
  }
  if (race) {
    race = false;
    insert.run(row.org, row.id, row.amount, 'external');
  }
  try {
    insert.run(row.org, row.id, row.amount, row.op);
    if (revoke) {
      revoke = false;
      writable = false;
    }
    res.writeHead(201).end();
  } catch {
    res.writeHead(409).end();
  }
});

let render;
const verifier = http.createServer(async (req, res) => {
  const url = new URL(req.url, 'http://localhost');
  if (url.pathname === '/v1/purchase/verify' && req.method === 'POST') {
    if (req.headers.authorization !== 'Bearer ' + secret) return res.writeHead(403).end();
    let raw = '';
    for await (const chunk of req) raw += chunk;
    const { org, id, op, nonce, principal, grant } = JSON.parse(raw);
    if (org !== 'HQ' || principal !== 'buyer' || grant !== 'grant1') return res.writeHead(403).end();
    if (hide) return res.writeHead(503).end();
    if (slow) await new Promise(resolve => setTimeout(resolve, 2300));
    const row = op ? db.prepare('SELECT * FROM orders WHERE op=? AND org=?').get(op, org) : find.get(org, id);
    let data = row ? { ...row, status:'committed', proof:'receipt-' + row.op } :
      { org, id, status:id || op ? 'absent' : 'ready', proof:'absent-' + id };
    if (rejected.has(op)) data = { ...rejected.get(op), status:'rejected', no_effect:true, proof:'rejection-' + op };
    res.setHeader('Content-Type', 'application/json');
    return res.end(JSON.stringify({
      ...data, nonce, principal, grant, contract:'purchase.v1', unique_key:'org,id', can_read:true,
      can_write:writable, field_effect:autosave ? 'autosave' : 'local', version:row ? row.op : 'absent', currency:'CNY',
    }));
  }
  if (req.headers.authorization === secret && req.method === 'POST' && url.pathname === '/ui') {
    let raw = '';
    for await (const chunk of req) raw += chunk;
    try {
      return res.end(JSON.stringify(await render(JSON.parse(raw))));
    } catch (error) {
      console.error(error);
      return res.writeHead(500).end();
    }
  }
  if (req.headers.authorization !== secret || req.method !== 'GET') return res.writeHead(403).end();
  if (url.pathname === '/audit') return res.end(JSON.stringify(audit));
  if (url.pathname === '/orders') return res.end(JSON.stringify(db.prepare('SELECT * FROM orders').all()));
  if (url.pathname === '/hide') hide = true;
  else if (url.pathname === '/show') hide = false;
  else if (url.pathname === '/slow') slow = true;
  else if (url.pathname === '/fast') slow = false;
  else if (url.pathname === '/revoke') revoke = true;
  else if (url.pathname === '/deny') writable = false;
  else if (url.pathname === '/allow') writable = true;
  else if (url.pathname === '/race') race = true;
  else if (url.pathname === '/reject') reject = true;
  else if (url.pathname === '/autosave') autosave = true;
  else if (url.pathname === '/local') autosave = false;
  else return res.writeHead(404).end();
  res.end('ok');
});

async function listen(server) {
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  return 'http://127.0.0.1:' + server.address().port;
}

app.whenReady().then(async () => {
  const origin = await listen(site);
  const query = await listen(verifier);
  const win = new BrowserWindow({ show: false });
  const wb = createWorkbenchViews({ BaseWindow, WebContentsView, session, shell, getOwner: () => win });
  const { tabId } = await wb.open('purchase', origin + '/entry', 'Purchase', { embedded:true });
  const contents = webContents.getAllWebContents().find(item => item.getURL() === origin + '/entry');
  wb.setViewport(tabId, {x:0,y:0,width:800,height:550});
  if (contents.isLoading()) await once(contents, 'did-stop-loading');
  contents.setBackgroundThrottling(false);
  const token = randomUUID();
  const routes = { begin: 'beginAutomation', end: 'endAutomation', 'exec-step': 'execAutomationStep',
    mask:'setExecutionMask', 'observe-candidates':'observeAutomationCandidates' };
  const bridge = http.createServer(createTargetHandler({
    token,
    handleAutomation: async (route, body) => wb[routes[route.split('/').pop()]](body.tabId, body),
  }));
  const resolver = await listen(bridge);
  writeFileSync(path.join(root, 'endpoint.json'), JSON.stringify({
    target_resolver: resolver, env_json: { PLAYWRIGHT_MCP_TARGET_RESOLVER_TOKEN: token },
  }));
  try {
    await contents.executeJavaScript(`(() => {
      for (const el of [order,amount]) {
        el.value = '123';
        for (const name of ['input','change','blur']) el.dispatchEvent(new Event(name,{bubbles:true}));
      }
      document.querySelector('form').reset();
    })()`);
    assert.equal(audit.length, 0);
    insert.run('HQ','P000','1.00','first');
    assert.throws(() => insert.run('HQ','P000','2.00','second'));
    insert.run('BR','P000','1.00','other');
    assert.equal(find.get('HQ','P000').amount,'1.00');
    const lookup = (org, principal) => fetch(query + '/v1/purchase/verify', {
      method:'POST', headers:{authorization:'Bearer ' + secret},
      body:JSON.stringify({org, principal, grant:'grant1', id:'P000', op:'', nonce:randomUUID()}),
    });
    assert.equal((await lookup('BR', 'buyer')).status, 403);
    assert.equal((await lookup('HQ', 'other')).status, 403);
    const independent = await lookup('HQ', 'buyer');
    assert.equal((await independent.json()).op, 'first');
    console.log('Purchase probe: composite uniqueness, independent lookup, no edit commits');
    if (process.env.WP_PURCHASE_PROBE === '1') return;
    const loadTest = process.env.WP_PURCHASE_LOAD === '1';
    let uiBundle;
    if (!loadTest) {
      const front = path.resolve(__dirname, '../../jiuwenswarm/channels/web/frontend');
      const { outputFiles } = require(path.join(front, 'node_modules/esbuild')).buildSync({
        stdin: { contents: `
          import { createRoot } from 'react-dom/client';
          import { TaskMaintenance } from './src/genesis/workbench/TaskMaintenance';
          import { dispatchOpenWorkflowsStudio } from './src/genesis/workbench/workbenchBridgeEvents';
          import { useWorkbenchStore as store } from './src/genesis/workbench/useWorkbenchStore';
          import { WorkbenchApprovalCard } from './src/genesis/workbench/WorkbenchApprovalCard';
          import { WorkbenchNavChoiceCard, WorkbenchTabChoiceCard } from './src/genesis/workbench/WorkbenchNavChoiceCard';
          import i18n from './src/i18n';
          const root = createRoot(document.querySelector('main'));
          const requests = [];
          let respond;
          window.fetch = (url, opts) => new Promise((resolve, reject) => {
            const path = String(url).split('/api/genesis/workbench/runtime/')[1];
            if (!path) throw Error('Unexpected request');
            requests.push({path, body: opts.body, resolve, reject});
          });
          const test = id => document.querySelector('[data-testid="' + id + '"]');
          const button = label => [...document.querySelectorAll('button')].find(b => b.textContent.trim() === label);
          const click = el => {
            if (!el || el.disabled) throw Error('Action unavailable: ' + document.body.innerText.slice(-300));
            el.click();
          };
          window.exercise = async data => {
            const words = i18n.t.bind(i18n);
            if (data.lost || data.reply) {
              if (data.lost) respond.reject(new TypeError('Connection lost'));
              else respond.resolve(Response.json(data.reply, {status:data.status || 200}));
              respond = undefined;
            }
            if (data.init) {
              await i18n.changeLanguage('zh');
              const {tabId, origin} = data.init;
              store.setState({openTabs:[{tabId, appId:'purchase', title:'Purchase', url:origin+'/entry'}],
                activeTabId:tabId, execModeByTab:{[tabId]:'guided_auto'}});
              dispatchOpenWorkflowsStudio({appId:'purchase', taskId:data.init.taskId});
              root.render(<TaskMaintenance key={data.init.key}/>);
            }
            if (data.action === 'history') click(button(words('workbenchFlow.studio.history')));
            if (data.action === 'open') click(test('workbench-batch-' + data.run));
            if (data.action === 'resolve') {
              if (!test('workbench-batch-resume')?.disabled) throw Error('Premature resume');
              const input = document.querySelector('input[autocomplete=off]');
              Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(input,data.evidence);
              input.dispatchEvent(new Event('input', {bubbles:true}));
              await new Promise(resolve => setTimeout(resolve, 40));
              click(button(words('workbenchFlow.studio.resolveMarkDoneBtn')));
            }
            if (data.action === 'resume') click(test('workbench-batch-resume'));
            if (data.action === 'confirm') {
              if (!/^#[a-f0-9]{8}$/.test(test('workbench-preflight-approved-keys')?.textContent)) throw Error('Wrong scope');
              click(test('workbench-execute-confirm-submit'));
            }
            if (data.action === 'checkpoint') click(test('workbench-human-continue-btn'));
            if (data.action === 'choices') {
              const option = {id:'one', label:'Purchases', title:'Orders', url_path:'/entry'};
              const pick = item => { window.picks.push(item); };
              window.picks = [];
              root.render(<>
                <WorkbenchNavChoiceCard recovery={{action:'choose_menu', nav_token:'nav', options:[option]}}
                  onSelect={pick} onContinueManual={()=>{}} t={words}/>
                <WorkbenchTabChoiceCard recovery={{tab_token:'tab', tab_options:[option]}} onSelect={pick} t={words}/>
              </>);
              await new Promise(resolve => setTimeout(resolve, 60));
              click(test('workbench-nav-option-one'));
              click(test('workbench-tab-option-one'));
              return {picks:window.picks};
            }
            if (data.action === 'approval') {
              const id = store.getState().activeTabId;
              const approval = {tabId:id, targetTabId:id, targetText:'External', reason:'Review',
                action:{type:'open_external_tab'}, runtimeApprovalId:data.approval, runtimeSessionId:'s', runtimeTurnId:'t'};
              store.setState({automationRunByTab:{[id]:{status:'waiting_approval', pendingApproval:approval}}});
              root.render(<WorkbenchApprovalCard approval={approval} tabUrl=""
                onResolve={decision => store.getState().resolveTabApproval(id,decision,data.approval)}/>);
              await new Promise(resolve => setTimeout(resolve, 60));
              const approve = test('workbench-approval-card').querySelector('button');
              click(approve);
              approve.click();
              if (requests.length !== 1) throw Error('Duplicate approval');
            }
            await new Promise(resolve => setTimeout(resolve, 100));
            const request = requests.shift();
            if (!request) return {text:document.body.innerText.slice(-450)};
            respond = request;
            return {path:request.path, body:request.body};
          };
        `, resolveDir: front, loader: 'tsx' },
        bundle: true, jsx: 'automatic', platform: 'browser', write: false, outfile: 'ui.js',
        loader: { '.svg':'dataurl','.png':'dataurl','.jpg':'dataurl','.woff':'empty','.woff2':'empty','.ttf':'empty' },
        define: { 'import.meta.env':'{}' },
      });
      await win.loadURL('data:text/html,<main></main>');
      uiBundle = outputFiles[0].text;
      await win.webContents.executeJavaScript(uiBundle);
      render = data => {
        if (data.closeTab) return {closed: wb.close(tabId)};
        if (data.organization) {
          return contents.executeJavaScript('document.querySelector("form").dataset.orgId = ' +
            JSON.stringify(data.organization));
        }
        return win.webContents.executeJavaScript('window.exercise(' + JSON.stringify(data) + ')');
      };
    }
    for (const restart of loadTest ? [false] : [false, true]) {
      if (restart) {
        await win.loadURL('data:text/html,<main></main>');
        await win.webContents.executeJavaScript(uiBundle);
      }
      const script = path.join(__dirname, 'workbench_purchase_replay.py');
      const child = spawn(process.env.SWARM_TEST_PYTHON || 'python', ['-B', script, ...(restart ? ['--restart'] : [])], {
        stdio:['pipe','inherit','inherit'], env:{...process.env, JIUWENSWARM_DATA_DIR:root},
      });
      child.stdin.end(JSON.stringify({root, origin, query, secret, tabId}));
      assert.equal((await once(child, 'exit'))[0], restart || loadTest ? 0 : 37);
    }
  } finally {
    wb.close(tabId);
    win.destroy();
    bridge.close();
    site.close();
    verifier.close();
    db.close();
  }
}).then(() => app.exit(0), error => {
  console.error(error);
  app.exit(1);
});
