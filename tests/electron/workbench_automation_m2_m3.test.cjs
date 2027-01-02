'use strict';

const assert = require('node:assert/strict');
const test = require('node:test');
const vm = require('node:vm');
const http = require('node:http');

const {
  induceSimilarLocator,
  scanTablePageDom,
  automationScript,
  execAutomationStepDom,
} = require('../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs');
const { createTargetHandler } = require('../../jiuwenswarm/channels/desktop/electron/browser_panels.cjs');

test('induceSimilarLocator strips diverging row indices and dynamic IDs while preserving column & relative strategies', () => {
  const sampleRow1 = {
    tag: 'button',
    role: 'button',
    text: '提交',
    pathDirs: [
      { tag: 'table', id: 'apply-table', classes: ['el-table__body'], nth: 1 },
      { tag: 'tbody', id: '', classes: [], nth: 1 },
      { tag: 'tr', id: 'row-987654321', classes: ['el-table__row', 'css-a1b2c3d4'], nth: 1 },
      { tag: 'td', id: '', classes: ['el-table_col_ops'], nth: 9 },
      { tag: 'button', id: 'btn-1111111', classes: ['el-button', 'el-button--primary'], nth: 1 },
    ],
  };
  const sampleRow2 = {
    tag: 'button',
    role: 'button',
    text: '提交',
    pathDirs: [
      { tag: 'table', id: 'apply-table', classes: ['el-table__body'], nth: 1 },
      { tag: 'tbody', id: '', classes: [], nth: 1 },
      { tag: 'tr', id: 'row-987654322', classes: ['el-table__row', 'css-deadbeef'], nth: 2 },
      { tag: 'td', id: '', classes: ['el-table_col_ops'], nth: 9 },
      { tag: 'button', id: 'btn-2222222', classes: ['el-button', 'el-button--primary'], nth: 1 },
    ],
  };

  const result = induceSimilarLocator(sampleRow1, sampleRow2);
  assert.ok(result);
  assert.equal(result.inTable, true);
  assert.equal(result.rowSelector, 'table#apply-table > tbody > tr.el-table__row');
  assert.doesNotMatch(result.cssSelector, /98765432|1111111|nth-of-type\(1\)|css-a1b2c3d4/);
  assert.equal(result.strategies[0].by, 'role');
  assert.equal(result.strategies[0].name, '提交');
  assert.ok(result.rowRelativeStrategies.some((s) => s.by === 'css_safe' && s.selector.includes('td.el-table_col_ops')));
});

test('scanTablePageDom extracts header-matched columns, detects duplicate keys, skips fixed clones, and paints dry-run highlights', () => {
  const appended = [];
  class FakeNode {
    constructor(tag, { attrs = {}, classes = [], text = '', children = [], disabled = false, fixedClone = false } = {}) {
      this.tagName = tag.toUpperCase();
      this._attrs = attrs;
      this.classList = {
        _list: classes,
        contains: (c) => classes.includes(c),
        [Symbol.iterator]: () => classes[Symbol.iterator](),
      };
      this.innerText = text;
      this.textContent = text;
      this.children = children;
      this.disabled = disabled;
      this.isConnected = true;
      this._fixedClone = fixedClone;
      this.style = { cssText: '' };
    }
    getAttribute(name) { return Object.prototype.hasOwnProperty.call(this._attrs, name) ? this._attrs[name] : null; }
    setAttribute(name, val) { this._attrs[name] = val; }
    getBoundingClientRect() { return { left: 10, top: 20, width: 300, height: 32 }; }
    closest(sel) {
      if (sel.includes('.el-table__fixed') && this._fixedClone) return this;
      return null;
    }
    remove() {}
  }

  const th1 = new FakeNode('th', { text: '申请编号' });
  const th2 = new FakeNode('th', { text: '状态' });
  const headerRow = new FakeNode('tr', { children: [th1, th2] });

  const row1 = new FakeNode('tr', {
    classes: ['el-table__row'],
    children: [new FakeNode('td', { text: 'APP-001' }), new FakeNode('td', { text: '待提交' })],
  });
  const row2 = new FakeNode('tr', {
    classes: ['el-table__row'],
    children: [new FakeNode('td', { text: 'APP-002' }), new FakeNode('td', { text: '已回执' })],
  });
  const clonedRow = new FakeNode('tr', {
    classes: ['el-table__row'],
    fixedClone: true,
    children: [new FakeNode('td', { text: 'APP-001' }), new FakeNode('td', { text: '待提交' })],
  });
  const nextBtn = new FakeNode('button', { classes: ['btn-next'], text: '下一页' });

  const tableEl = new FakeNode('table', { classes: ['el-table__body'] });
  tableEl.matches = sel => sel.startsWith('table,');
  tableEl.hasAttribute = () => false;
  tableEl.querySelector = () => null;
  tableEl.querySelectorAll = sel => sel === 'tbody > tr' ? [row1, row2, clonedRow] :
    sel.includes('tr') ? [headerRow, row1, row2] : [];
  for (const row of [headerRow, row1, row2]) {
    row.matches = () => false;
    row.hasAttribute = () => false;
    row.querySelector = () => null;
    for (const cell of row.children) {
      cell.matches = sel => sel.startsWith('td,th');
      cell.hasAttribute = () => false;
      cell.querySelector = () => null;
    }
  }
  headerRow.closest = sel => sel === 'thead' ? tableEl : null;

  const sandbox = {
    Element: FakeNode,
    CSS: { escape: (v) => String(v) },
    location: { href: 'https://demo.local/list' },
    setTimeout: () => 1,
    document: {
      documentElement: { appendChild: (n) => appended.push(n) },
      createElement: (tag) => new FakeNode(tag),
      querySelector: (sel) => (sel.includes('thead') ? headerRow : null),
      querySelectorAll(sel) {
        if (sel === 'table') return [tableEl];
        if (sel.includes('btn-next')) return [nextBtn];
        if (sel.includes('tr')) return [row1, row2, clonedRow];
        return [];
      },
    },
  };
  const ctx = vm.createContext(sandbox);
  const runScan = (req) => vm.runInContext(automationScript(scanTablePageDom, req), ctx);

  const res = runScan({
    tableStrategies: [{ by: 'css_safe', selector: 'table' }],
    rowStrategies: [{ by: 'css_safe', selector: 'tbody > tr' }],
    columns: {
      col_key: { by: 'header_match', header: '申请编号' },
      col_status: { by: 'header_match', header: '状态' },
    },
    keyColumnRefs: ['col_key'],
    nextStrategies: [{ by: 'class_tokens', tag: 'button', tokens: ['btn-next'] }],
    highlightPlan: { matchedDomIndices: [0], uncertainDomIndices: [] },
  });

  assert.equal(res.ok, true);
  assert.equal(res.rowCount, 2);
  assert.equal(res.duplicateKeysDetected, false);
  assert.equal(res.nextButtonState, 'enabled');
  assert.equal(res.pager.nextState, 'enabled');
  assert.equal(res.pager.candidateCount, 1);
  assert.equal(res.pager.busy, false);
  assert.equal(res.rows[0].cells.col_key, 'APP-001');
  assert.equal(res.rows[0].cells.col_status, '待提交');
  assert.equal(appended.length, 1);

  // Duplicate key detection
  row2.children[0].innerText = 'APP-001';
  const dupRes = runScan({
    tableStrategies: [{ by: 'css_safe', selector: 'table' }],
    rowStrategies: [{ by: 'css_safe', selector: 'tbody > tr' }],
    columns: { col_key: { by: 'header_match', header: '申请编号' } },
    keyColumnRefs: ['col_key'],
  });
  assert.equal(dupRes.duplicateKeysDetected, true);
});

test('execAutomationStepDom enforces strict unique clicks and forbids field events without a verified plan', async () => {
  let clickCount = 0;
  const firedEvents = [];
  class FakeEl {
    constructor(tag, text = '', attrs = {}) {
      this.tagName = tag.toUpperCase();
      this.innerText = text;
      this.textContent = text;
      this._attrs = attrs;
      this.value = '';
      this.isConnected = true;
      this.disabled = false;
    }
    getAttribute(n) { return this._attrs[n] ?? null; }
    getBoundingClientRect() { return { left: 1, top: 1, width: 60, height: 24 }; }
    scrollIntoView() {}
    click() { clickCount += 1; }
    dispatchEvent(evt) { firedEvents.push(evt.type); }
    querySelectorAll() { return []; }
  }

  const btnA = new FakeEl('button', '提交', { 'data-testid': 'submit' });
  const btnB = new FakeEl('button', '提交', { 'data-testid': 'submit' });
  const inputA = new FakeEl('input', '', { id: 'title-input' });

  const sandbox = {
    Element: FakeEl,
    Event: class { constructor(type) { this.type = type; } },
    CSS: { escape: (v) => String(v) },
    setTimeout,
    document: {
      querySelectorAll(sel) {
        if (sel === '[data-testid="submit"]') return [btnA, btnB];
        if (sel === '[id="title-input"]') return [inputA];
        return [];
      },
    },
  };
  const ctx = vm.createContext(sandbox);
  const runExec = (req) => vm.runInContext(automationScript(execAutomationStepDom, req), ctx);

  // Ambiguous click MUST be blocked with zero side effects
  const ambig = await runExec({
    op: 'browser.click',
    strategies: [{ by: 'test_id', value: 'submit' }],
  });
  assert.equal(ambig.ok, false);
  assert.equal(ambig.status, 'ambiguous');
  assert.equal(clickCount, 0);

  // Unguarded legacy requests must not dispatch any field events.
  const filled = await runExec({
    op: 'browser.fill',
    strategies: [{ by: 'id', value: 'title-input' }],
    value: '政务证明',
  });
  assert.equal(filled.ok, false);
  assert.equal(filled.observed.reason, 'FIELD_EFFECT_UNKNOWN');
  assert.equal(inputA.value, '');
  assert.deepEqual(firedEvents, []);
});

test('execAutomationStepDom clicks SVGElement via bubbling MouseEvent and targets .el-submenu__title for ElementUI submenus', async () => {
  const svgDispatched = [];
  let submenuTitleClicked = 0;

  class FakeBase {
    constructor(tag, classes = []) {
      this.tagName = tag.toUpperCase();
      this.isConnected = true;
      this.disabled = false;
      this._classes = classes;
      this.classList = { contains: (c) => this._classes.includes(c) };
    }
    getAttribute() { return null; }
    getBoundingClientRect() {
      const left = this.tagName === 'SVG' ? 10 : 50;
      return { left, right: left + 20, top: 10, width: 20, height: 20, bottom: 30 };
    }
    scrollIntoView() {}
  }

  class FakeSvgEl extends FakeBase {
    constructor() { super('svg', ['hamburger']); }
    // Intentionally NO .click() method (mirrors real W3C SVGElement!)
    dispatchEvent(evt) { svgDispatched.push({ type: evt.type, bubbles: evt.bubbles }); }
  }

  class FakeHtmlEl extends FakeBase {
    constructor(tag, classes = [], onClick = null) {
      super(tag, classes);
      this._onClick = onClick;
      this._children = {};
    }
    click() { if (this._onClick) this._onClick(); }
    querySelector(sel) { return this._children[sel] || null; }
  }

  const svgHamburger = new FakeSvgEl();
  const submenuTitle = new FakeHtmlEl('div', ['el-submenu__title'], () => { submenuTitleClicked += 1; });
  const submenuLi = new FakeHtmlEl('li', ['el-submenu']);
  submenuLi._children[':scope > .el-submenu__title, :scope > .ant-menu-submenu-title'] = submenuTitle;

  const sandbox = {
    window: { innerWidth: 900, innerHeight: 600 },
    Element: FakeBase,
    Event: class { constructor(type, opts = {}) { this.type = type; this.bubbles = Boolean(opts.bubbles); } },
    MouseEvent: class { constructor(type, opts = {}) { this.type = type; this.bubbles = Boolean(opts.bubbles); } },
    CSS: { escape: (v) => String(v) },
    setTimeout,
    document: {
      elementsFromPoint: x => [x < 40 ? svgHamburger : submenuTitle],
      querySelectorAll(sel) {
        if (sel === 'svg.hamburger') return [svgHamburger];
        if (sel === 'li.el-submenu') return [submenuLi];
        return [];
      },
    },
  };
  const ctx = vm.createContext(sandbox);
  const runExec = (req) => vm.runInContext(automationScript(execAutomationStepDom, req), ctx);

  // 1. Clicking <svg class="hamburger"> must NOT throw TypeError: el.click is not a function
  const svgRes = await runExec({
    op: 'browser.click',
    strategies: [{ by: 'class_tokens', tag: 'svg', tokens: ['hamburger'] }],
  });
  assert.equal(svgRes.ok, true);
  assert.equal(svgRes.status, 'applied');
  assert.ok(svgDispatched.some((e) => e.type === 'click' && e.bubbles === true));

  // 2. Clicking li.el-submenu delegates to its direct .el-submenu__title child
  const subRes = await runExec({
    op: 'browser.click',
    strategies: [{ by: 'class_tokens', tag: 'li', tokens: ['el-submenu'] }],
  });
  assert.equal(subRes.ok, true);
  assert.equal(submenuTitleClicked, 1);

  // Legacy page-wide popups without an owner cannot be selected safely.
  let triggerOpened = false;
  let optionPicked = 0;
  const formItemLabel = { innerText: '事项名称 *', contains: () => false };
  const formItemWrap = { querySelector: () => formItemLabel };
  const dropdownTrigger = new FakeHtmlEl('input', ['el-input__inner'], () => { triggerOpened = true; });
  dropdownTrigger.closest = (sel) => (sel.includes('.el-form-item') ? formItemWrap : null);
  const dropdownOpt = new FakeHtmlEl('li', ['el-select-dropdown__item'], () => { optionPicked += 1; });
  dropdownOpt.innerText = '公共场所卫生许可';
  dropdownOpt.textContent = '公共场所卫生许可';
  sandbox.document.querySelectorAll = (sel) => {
    if (sel.includes('input,textarea,select')) return [dropdownTrigger];
    if (sel.includes('.el-select-dropdown__item')) return triggerOpened ? [dropdownOpt] : [];
    return [];
  };
  const selRes = await runExec({
    op: 'browser.select',
    strategies: [{ by: 'label', value: '事项名称' }],
    value: '公共场所卫生许可',
  });
  assert.equal(selRes.ok, false);
  assert.equal(selRes.observed.reason, 'FIELD_EFFECT_UNKNOWN');
  assert.equal(triggerOpened, false);
  assert.equal(optionPicked, 0);

  // 4. Disambiguation fallback: if strategy #1 (label) matches 2 inputs (search bar + modal),
  // strategy #2 (attr placeholder) uniquely selects the modal dropdown instead of failing ambiguous!
  const bgSearchInput = new FakeHtmlEl('input', ['el-input__inner']);
  bgSearchInput.closest = (sel) => (sel.includes('.el-form-item') ? formItemWrap : null);
  bgSearchInput.getAttribute = (k) => (k === 'placeholder' ? '请输入事项名称' : null);
  dropdownTrigger.getAttribute = (k) => (k === 'placeholder' ? '请选择事项名称' : null);
  triggerOpened = false;
  optionPicked = 0;
  sandbox.document.querySelectorAll = (sel) => {
    if (sel === '[placeholder="请选择事项名称"]') return [dropdownTrigger];
    if (sel.includes('input,textarea,select')) return [bgSearchInput, dropdownTrigger];
    if (sel.includes('.el-select-dropdown__item')) return triggerOpened ? [dropdownOpt] : [];
    return [];
  };
  const disambigRes = await runExec({
    op: 'browser.select',
    strategies: [
      { by: 'label', value: '事项名称' },
      { by: 'attr', name: 'placeholder', value: '请选择事项名称' },
    ],
    value: '公共场所卫生许可',
  });
  assert.equal(disambigRes.ok, false);
  assert.equal(disambigRes.observed.reason, 'FIELD_EFFECT_UNKNOWN');
  assert.equal(triggerOpened, false);
  assert.equal(optionPicked, 0);
});

test('createTargetHandler local HTTP bridge authenticates /automation/* and rejects browser-origin CSRF', async () => {
  const seen = [];
  const server = http.createServer(createTargetHandler({
    token: 'secret-token-xyz',
    ensureView: async () => null,
    getView: () => null,
    changed: () => {},
    handleAutomation: async (pathname, body) => {
      seen.push({ pathname, body });
      return { statusCode: 200, body: { ok: true, echoed: body.tabId } };
    },
  }));
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  const { port } = server.address();
  try {
    // 1. Valid Bearer token without Origin -> 200
    const okRes = await fetch(`http://127.0.0.1:${port}/automation/scan-table`, {
      method: 'POST',
      headers: { Authorization: 'Bearer secret-token-xyz', 'Content-Type': 'application/json' },
      body: JSON.stringify({ tabId: 'tab_1' }),
    });
    assert.equal(okRes.status, 200);
    assert.deepEqual(await okRes.json(), { ok: true, echoed: 'tab_1' });

    // 2. Browser Origin present -> 403
    const csrfRes = await fetch(`http://127.0.0.1:${port}/automation/scan-table`, {
      method: 'POST',
      headers: {
        Authorization: 'Bearer secret-token-xyz',
        Origin: 'https://evil.example.test',
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({ tabId: 'tab_1' }),
    });
    assert.equal(csrfRes.status, 403);

    // 3. Bad token -> 403
    const badRes = await fetch(`http://127.0.0.1:${port}/automation/exec-step`, {
      method: 'POST',
      headers: { Authorization: 'Bearer wrong', 'Content-Type': 'application/json' },
      body: JSON.stringify({ tabId: 'tab_1' }),
    });
    assert.equal(badRes.status, 403);
    assert.equal(seen.length, 1);
  } finally {
    await new Promise((resolve) => server.close(resolve));
  }
});
