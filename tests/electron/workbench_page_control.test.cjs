'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { resolve } = require('node:path');
const http = require('node:http');
const { collectPaginatedTable, clickInSameOriginFrame } = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');

const id = value => ({ by: 'id', value });
const img = '<img alt="Next" width="20" height="20">';
const table = '<table><tr><th>ID</th><th>State</th></tr><tr><td id="row">A</td><td>ok</td></tr></table>';
const arrow = '<svg width="25" height="25"><rect width="24" height="24"/></svg>';
const link = '<a href="?page=2" id="advance" data-testid="go">' + arrow + '</a>';
const cases = {
  text: '<a href="?page=2">Next</a>',
  rel: '<a href="?page=2" rel="next">' + arrow + '</a>',
  title: '<a href="?page=2" title="下一页">' + arrow + '</a>',
  aria: '<button aria-label="Next">→</button>',
  alt: '<a href="?page=2">' + img + '</a>',
  svg: link,
  inline: '<img alt="Next" onclick="bad()">',
  form: '<form method="post"><input type="image" alt="Next"></form>',
  nested: link,
  language: '<a href="?page=2" id="advance">Weiter</a>',
  conflict: link + '<a href="?page=2" id="advance">Next</a>',
  twin: link + '</nav><nav><a href="?page=2" rel="next">Next</a>',
  script: '<button onclick="bad()">Next</button>',
  event: '<a href="?page=2" onclick="bad()">Next</a>',
  cross: '<a href="https://wrong.invalid/?page=2">Next</a>',
  unknown: '<a href="?delete=2">Next</a>',
  current: '<a href="?page=1">Next</a>',
  late: link,
  mixed: link,
  attachment: link,
  stale: link,
  httpError: link,
  redirect: link,
  rowTarget: '<a href="?page=2" id="other">→</a>',
  decorated: '<a href="?page=2"><img alt="Next" onclick="bad()"></a>',
  named: '<a href="?page=2" aria-label="Weiter">→</a>',
  repaint: link,
};
test('W04 scoped JSP navigation validates effects and fresh rows', {
  timeout: 40000, skip: !process.env.SWARM_TEST_MODULES && 'Set SWARM_TEST_MODULES to the installed Playwright directory',
}, async t => {
  const { chromium } = require(resolve(process.env.SWARM_TEST_MODULES, 'playwright'));
  const hits = [];
  const server = http.createServer((req, res) => {
    const url = new URL(req.url, 'http://local');
    const name = url.pathname.slice(1);
    const second = url.searchParams.get('page') === '2';
    if (name !== 'favicon.ico') hits.push(req.method + ' ' + req.url);
    if (name === 'attachment' && second) res.setHeader('Content-Disposition','attachment; filename="file.csv"');
    if (name === 'redirect' && second) {
      res.writeHead(302, {Location:'/other'}); res.end(); return;
    }
    if (name === 'frame') return res.end('<iframe src="/child"></iframe>');
    if (name === 'child') return res.end('<button id="save" onclick="fetch(\'/effect\')">Next</button><a id="home" href="/landing">Home</a>');
    if (name === 'landing') return res.end('Ready');
    res.writeHead(second && name === 'httpError' ? 500 : 200, {'Content-Type':'text/html;charset=utf-8'});
    const grid = name === 'mixed' && second ? table.replace('</table>', '<tr><td>B</td><td>ready</td></tr></table>') :
      second && !['late','stale'].includes(name) ? table.replace('>A<','>B<') : table;
    const nav = '<nav id="zone" aria-label="Pages"><span aria-current="page">' + (second ? 2 : 1) +
      '</span>共2页，共2条 ' + (second ? '' : cases[name]) + '</nav>';
    res.end((name === 'nested' ? '<table><tr><td>' + grid + '</td></tr><tr><td>' + nav + '</td></tr></table>' : grid + nav)
      + '<script>function bad(){localStorage.setItem("sideEffect","yes")}document.addEventListener("click",bad,true);'
      + (name === 'late' && second ? 'setTimeout(()=>row.textContent="B",400)' : '') + '</script>');
  });
  await new Promise(done => server.listen(0, '127.0.0.1', done));
  const origin = 'http://127.0.0.1:' + server.address().port;
  t.after(() => server.close());
  const browser = await chromium.launch({executablePath:process.env.WORKPAL_TEST_CHROMIUM});
  t.after(() => browser.close());
  const page = await browser.newPage();
  await t.test('iframe rejects script buttons and follows only the exact observed document', async () => {
    await page.goto(origin + '/frame');
    const call = selector => clickInSameOriginFrame(page, 'frame_1', selector, new Set([origin]));
    assert.equal((await call('#save')).error, 'REQUIRES_HUMAN_CONFIRMATION');
    assert.equal((await call('#home')).ok, true);
    assert.equal(page.frames()[1].url(), origin + '/landing');
    assert.equal(hits.includes('GET /effect'), false);
  });
  for (const [name, locator, expected, within] of [
    ['svg', id('advance')], ['language', id('advance')], ['text'], ['rel'], ['title'], ['alt'],
    ['mixed',id('advance'),'COLLECTION_DUPLICATE_KEY'], ['attachment',id('advance'),'COLLECTION_SCOPE_MISMATCH'],
    ['nested', {by:'test_id',value:'go'}], ['late',id('advance')],
    ['script', null, 'REQUIRES_HUMAN_CONFIRMATION'], ['event', null, 'REQUIRES_HUMAN_CONFIRMATION'],
    ['aria', null, 'REQUIRES_HUMAN_CONFIRMATION'], ['inline', null, 'REQUIRES_HUMAN_CONFIRMATION'],
    ['form', null, 'REQUIRES_HUMAN_CONFIRMATION'], ['cross', null, 'COLLECTION_SCOPE_MISMATCH'],
    ['current', null, 'COLLECTION_SCOPE_MISMATCH'], ['unknown', null, 'COLLECTION_SCOPE_MISMATCH'],
    ['conflict',id('advance'),'COLLECTION_NEXT_AMBIGUOUS'],
    ['named', {by:'role',role:'link',name:'Weiter'},null,{by:'role',role:'navigation',name:'Pages'}],
    ['twin',null,'COLLECTION_NEXT_AMBIGUOUS'], ['twin',id('advance'),null,id('zone')],
    ['svg',id('go'),'WORKBENCH_TARGET_UNVERIFIED'], ['svg',{by:'test_id',value:'advance'},'WORKBENCH_TARGET_UNVERIFIED'],
    ['named',{by:'role',role:'link',name:'Weiter'}], ['alt',{by:'alt',value:'Next'}],
    ['decorated',null,'REQUIRES_HUMAN_CONFIRMATION'], ['redirect',id('advance'),'COLLECTION_SCOPE_MISMATCH'],
    ['repaint',id('advance'),'WORKBENCH_TARGET_UNVERIFIED'], ['rowTarget',id('inside'),'WORKBENCH_TARGET_UNVERIFIED'],
    ['svg',{by:'id',value:'advance',css:'#other'},'WORKBENCH_TARGET_UNVERIFIED'],
    ['httpError',id('advance'),'NEXT_CLICK_FAILED'], ['stale',id('advance'),'NO_PAGE_PROGRESS'],
  ]) await t.test(name + ' ' + JSON.stringify(locator), async () => {
    hits.length = 0;
    await page.goto(origin + '/' + name + '?page=1');
    await page.evaluate(() => localStorage.clear());
    if (name === 'rowTarget') await page.evaluate(() => row.innerHTML = '<a id="inside" href="?page=2">A</a>');
    const realSession = page.context().newCDPSession.bind(page.context());
    if (name === 'repaint') page.context().newCDPSession = async target => {
      await page.evaluate(() => advance.replaceWith(advance.cloneNode(true)));
      return realSession(target);
    };
    const result = await collectPaginatedTable(page, {record_key:'ID',
      ...(locator && {next_target: {locator, ...(within && {within})}})}, new Set([origin]));
    page.context().newCDPSession = realSession;
    if (!['redirect','attachment'].includes(name)) assert.equal(await page.evaluate(() => localStorage.getItem('sideEffect')), null);
    else assert.equal(hits.length, 2);
    assert.notEqual(result.coverage?.status, 'complete');
    if (expected) {
      assert.equal(result.error || result.coverage.reason, expected);
      if (!['httpError','stale','redirect','mixed','attachment'].includes(name)) assert.equal(hits.length, 1);
      assert.ok(!result.pages_fetched || result.pages_fetched === 1);
    } else {
      assert.deepEqual(result.records?.map(r => r.ID), ['A','B'], JSON.stringify(result));
      assert.equal(hits.length, 2);
    }
  });
});
