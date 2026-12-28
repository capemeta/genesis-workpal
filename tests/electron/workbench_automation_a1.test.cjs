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
