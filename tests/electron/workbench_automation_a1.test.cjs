'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { loadPlaywright, launchBrowser } = require('./workbench_nav/fixtures.cjs');
const dom = require('../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs');

const css = selector => [{ by: 'css_safe', selector }];
const binding = {
  tableStrategies: css('.orders'), rowStrategies: css('tbody > tr'), domIndex: 0,
  columns: {
    id: { by: 'header_match', header: 'ID' }, version: { by: 'header_match', header: 'Revision' },
  },
  keyColumnRefs: ['id'], expectedKeyParts: ['001'], expectedCells: { id: '001', version: '1' },
};
const row = key => `<tr><td>${key}</td><td>1</td><td><button>Save</button></td></tr>`;
const table = `<table class="orders"><thead><tr><th>ID</th><th>Revision</th><th>Action</th></tr></thead>
  <tbody>${row('001')}${row('002')}</tbody></table>`;
const playwright = loadPlaywright();

test('BS-2a validates the entire grid before binding even a filtered row', { skip: !playwright }, async t => {
  const browser = await launchBrowser(playwright);
  t.after(() => browser.close());
  const page = await browser.newPage();
  const scan = payload => page.evaluate(dom.automationScript(dom.scanTablePageDom, payload));
  const input = {
    ...binding, rowStrategies: css('tbody > tr:last-child'),
    columns: { id: { by: 'header_match', header: 'ID' } },
    expectedKeyParts: ['80'], expectedCells: { id: '80' },
  };
  const shifted = '<table class="orders"><thead><tr><th>Dept</th><th>ID</th><th>Amount</th></tr></thead>' +
    '<tbody><tr><td rowspan="2">X</td><td>A</td><td>100</td></tr><tr><td>B</td><td>80</td></tr></tbody></table>';
  for (const html of [
    shifted, shifted.replace('rowspan="2"', 'hidden rowspan="2"'),
    shifted.replace('<tr>', '<tr class="el-table__fixed">'),
    table.replace('<th>Action', '<th>ID'),
    table.replace('<th>ID', '<th colspan="0">ID'),
    table.replace('<td>1', '<td rowspan="bad">1'),
    table.replace('<td>1', '<td hidden>1'),
    table.replace('<td>1', '<td><table></table>1'),
    table.replace('</thead>', '<tr><th>ID</th><th>Revision</th><th>Action</th></tr></thead>'),
    table.replace('<tbody>', '<tbody><tr class="summary-row"><td>A</td><td>1</td><td>0</td></tr>'),
    table.replace('<td>1</td>', ''),
    table.replace('<td>1', '<td aria-colindex="3">1'),
    table.replace('<table', '<table aria-rowcount="100"'),
    table.replace('<tr><td>001', '<tr aria-rowindex="50"><td>001'),
    table.replace('<td>1', '<td aria-rowspan="2">1'),
    table.replace('<td>1', '<td><input type="checkbox">1'),
    table.replace('<td>1', '<td data-column-key="other">1'),
  ]) {
    await page.setContent(html);
    const result = await scan(input);
    assert.equal(result.status, 'scope_ambiguous', html);
    assert.deepEqual(result.rows, []);
  }
  await page.setContent(shifted);
  const action = { op: 'browser.click', strategies: css('td'), withinRow: input };
  const result = await page.evaluate(dom.automationScript(dom.execAutomationStepDom, action));
  assert.equal(result.observed.dispatch, 'not_dispatched');
  assert.equal(result.status, 'precondition_changed');
  const mixed = await page.evaluate(dom.automationScript(dom.execAutomationStepDom, {
    op: 'data.extract_fields',
    fields: [
      { alias: 'global', strategies: css('table') },
      { alias: 'id', strategies: css('td'), scope: { withinRow: input } },
    ],
  }));
  assert.equal(mixed.ok, false);
  assert.equal(mixed.status, 'precondition_changed');
  assert.equal(mixed.extracted, undefined);
  await page.setContent('<div class="el-table"><table><thead><tr><th>ID</th><th>Revision</th><th>Action</th></tr></thead></table>' +
    table.replace(/<thead>.*?<\/thead>/, '') + '</div>');
  assert.deepEqual((await scan(binding)).rows.map(r => r.rawKey), ['001', '002']);
  await page.setContent('<div class="orders" role="grid" aria-colcount="1" aria-rowcount="2">' +
    '<div role="row" aria-rowindex="1"><span role="columnheader">ID</span></div>' +
    '<div role="row" aria-rowindex="2"><span role="gridcell" aria-colindex="1">B</span></div></div>');
  await page.setContent(table + '<nav class="pager"><span aria-current="page">3</span>' +
    '<span class="number">5</span><span class="el-pagination__total">Total 100 USD</span><button id="next">Next</button></nav>');
  const pager = () => scan({ ...binding, nextStrategies: css('#next') });
  const windowOnly = await pager();
  assert.equal(windowOnly.pager.pageCount, null);
  assert.equal(windowOnly.pager.totalRows, null);
  await page.evaluate(() => document.querySelector('.el-pagination__total').textContent = '共 20 页，共 93 条');
  const declared = await pager();
  assert.equal(declared.pager.pageCount, 20);
  assert.equal(declared.pager.totalRows, 93);
  await page.evaluate(() => document.querySelector('nav').setAttribute('data-for-table', 'elsewhere'));
  assert.equal((await pager()).pager.nextState, 'ambiguous');
  await page.setContent('<div class="orders" role="grid" aria-colcount="1" aria-rowcount="2">' +
    '<div role="row" aria-rowindex="1"><span role="columnheader">ID</span></div>' +
    '<div role="row" aria-rowindex="2"><span role="gridcell" aria-colindex="1">B</span></div></div>');
  const grid = { ...input, rowStrategies: css('[role="row"]:last-child') };
  assert.equal((await scan(grid)).rows[0].rawKey, 'B');
  await page.evaluate(() => document.querySelector('[role=gridcell]').setAttribute('aria-colindex', '2'));
  assert.equal((await scan(grid)).status, 'scope_ambiguous');
});

test('A13-A16 A23 X01 X02 actual dispatch stays inside the approved record', { skip: !playwright }, async t => {
  const browser = await launchBrowser(playwright);
  t.after(() => browser.close());
  const page = await browser.newPage();
  const run = (fn, payload) => page.evaluate(dom.automationScript(fn, payload));
  const click = { op: 'browser.click', strategies: css('button'), withinRow: binding };
  const reset = async () => {
    await page.setContent(table);
    await page.evaluate(() => {
      window.clicked = [];
      document.onclick = event => window.clicked.push(event.target.closest('tr')?.cells[0].textContent || 'outside');
    });
  };
  const clicks = () => page.evaluate(() => window.clicked);
  for (const [name, change, expected] of [
    ['A13 missing table', () => document.querySelector('table').className = 'other', []],
    ['A14 two tables', () => document.body.append(document.querySelector('table').cloneNode(true)), []],
    ['A15 reorder', () => document.querySelector('tbody').prepend(document.querySelector('tbody').lastElementChild), ['001']],
    ['A15 recycled row', () => document.querySelector('tbody tr').remove(), []],
    ['X02 version', () => document.querySelector('td:nth-child(2)').textContent = '2', []],
    ['A16 collision', () => document.querySelector('tbody tr:last-child td').textContent = '001', []],
    ['A16 duplicate header', () => document.querySelector('th:last-child').textContent = 'ID', []],
    ['X02 scroll', () => document.querySelector('button').scrollIntoView = () => document.querySelector('td').textContent = '003', []],
    ['BS-2a span after scroll', () => document.querySelector('button').scrollIntoView = () => document.querySelector('td').rowSpan = 2, []],
  ]) {
    await t.test(name, async () => {
      await reset();
      await page.evaluate(change);
      const result = await run(dom.execAutomationStepDom, click);
      assert.deepEqual(await clicks(), expected);
      assert.equal(result.ok, expected.length === 1);
      if (!expected.length) {
        const heal = await run(dom.observeCandidatesDom, { withinRow: binding });
        assert.deepEqual(heal.candidates, []);
      }
    });
  }
  await t.test('A13 scan and static scopes never fall back', async () => {
    await reset();
    const missing = css('.missing');
    assert.equal((await run(dom.scanTablePageDom, { ...binding, tableStrategies: missing })).ok, false);
    assert.deepEqual((await run(dom.observeCandidatesDom, { withinStrategies: missing })).candidates, []);
  });
  await t.test('A16 composite keys require every exact component', async () => {
    await reset();
    const combined = { ...binding, keyColumnRefs: ['id', 'version'], expectedKeyParts: ['001', '1'] };
    for (const bad of ['', '00*', '001|002']) {
      await page.evaluate(value => { document.querySelector('tbody tr td').innerText = value; }, bad);
      assert.equal((await run(dom.execAutomationStepDom, { ...click, withinRow: combined })).ok, false);
    }
    assert.deepEqual(await clicks(), []);
    await reset();
    assert.ok((await run(dom.execAutomationStepDom, { ...click, withinRow: combined })).ok);
    assert.deepEqual(await clicks(), ['001']);
  });

  await t.test('A16 binding is invalidated while waiting for the control', async () => {
    await reset();
    await page.evaluate(() => {
      document.querySelector('button').disabled = true;
      setTimeout(() => {
        document.querySelector('table').outerHTML = document.querySelector('table').outerHTML;
        document.querySelector('button').disabled = false;
        document.querySelector('td').textContent = '005';
      }, 40);
    });
    assert.equal((await run(dom.execAutomationStepDom, { ...click, actionWaitMs: 450 })).ok, false);
    assert.deepEqual(await clicks(), []);
  });

  await t.test('A23 healing refuses an incomplete root and handles a unique local control', async () => {
    await reset();
    const observed = await run(dom.observeCandidatesDom, { withinRow: binding, targetLabel: 'Save' });
    assert.equal(observed.ok, true);
    assert.equal(observed.candidates.length, 1);
    await page.evaluate(() => {
      document.body.innerHTML = '<button>Save</button>' + '<button>Other</button>'.repeat(399) + '<button>Save</button>';
    });
    const capped = await run(dom.observeCandidatesDom, { targetLabel: 'Save' });
    assert.equal(capped.status, 'scan_incomplete');
    assert.deepEqual(capped.candidates, []);
  });
  for (const count of [20, 3000, 3001, 3100]) {
    await t.test('A23 ' + count, async () => {
      await reset();
      await page.evaluate(n => {
        document.body.innerHTML = '<button>Save</button>' + '<button>Other</button>'.repeat(n - 2) + '<button>Save</button>';
      }, count);
      const req = { op: 'browser.click', strategies: [{ by: 'text', tag: 'button', value: 'Save' }] };
      assert.equal((await run(dom.execAutomationStepDom, req)).ok, false);
      assert.deepEqual(await clicks(), []);
      await page.evaluate(() => document.body.lastChild.remove());
      assert.equal((await run(dom.execAutomationStepDom, req)).ok, true);
      assert.equal((await clicks()).length, 1);
    });
  }
});
