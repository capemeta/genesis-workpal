'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const http = require('node:http');
const vm = require('node:vm');

const {
  observeCandidatesDom,
  execAutomationStepDom,
  setExecutionMaskDom,
} = require('../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs');
const { createTargetHandler } = require('../../jiuwenswarm/channels/desktop/electron/browser_panels.cjs');

function createDomContext() {
  const nodesById = new Map();
  const layout = [];

  class FakeElement {
    constructor(tag, opts = {}) {
      this.top = layout.length * 36;
      layout.push(this);
      this.tagName = tag.toUpperCase();
      this._id = '';
      this._attrs = {};
      this.children = [];
      this.parent = null;
      this.style = { cssText: '', display: '' };
      this.textContent = opts.text || '';
      this.innerText = opts.text || '';
      this.disabled = Boolean(opts.disabled);
      this.checked = Boolean(opts.checked);
      this.value = opts.value || '';
      this.isConnected = true;
      this.classList = Array.isArray(opts.classes) ? [...opts.classes] : [];
      this._listeners = new Map();
      if (opts.id) this.id = opts.id;
      if (opts.attrs) {
        for (const [k, v] of Object.entries(opts.attrs)) this.setAttribute(k, v);
      }
    }
    get id() { return this._id; }
    set id(v) {
      if (this._id) nodesById.delete(this._id);
      this._id = String(v || '');
      if (this._id) {
        this._attrs.id = this._id;
        nodesById.set(this._id, this);
      }
    }
    setAttribute(k, v) {
      this._attrs[k] = String(v);
      if (k === 'id') this.id = v;
    }
    getAttribute(k) { return this._attrs[k] ?? null; }
    appendChild(child) { child.parent = this; child.parentElement = this; this.children.push(child); return child; }
    contains(target) {
      let cur = target;
      while (cur) {
        if (cur === this) return true;
        cur = cur.parent;
      }
      return false;
    }
    addEventListener(type, fn) { this._listeners.set(type, fn); }
    scrollIntoView() {}
    getBoundingClientRect() { return { left: 10, top: this.top, width: 100, height: 32, right: 110, bottom: this.top + 32 }; }
    click() {
      const fn = this._listeners.get('click');
      if (fn) fn({ stopPropagation() {} });
    }
    closest(sel) {
      const parts = sel.split(',').map((s) => s.trim());
      let cur = this;
      while (cur) {
        for (const p of parts) {
          if (p.startsWith('#') && cur.id === p.slice(1)) return cur;
          if (p.startsWith('.') && cur.classList.includes(p.slice(1))) return cur;
        }
        cur = cur.parent;
      }
      return null;
    }
    matchesOne(sel) {
      const s = sel.trim();
      if (s === '*') return true;
      if (s.startsWith('.')) return this.classList.includes(s.slice(1));
      if (/^[a-z0-9]+$/i.test(s)) return this.tagName === s.toUpperCase();
      const attrMatch = s.match(/^\[([a-z0-9_-]+)(?:="([^"]*)")?\]$/i);
      if (attrMatch) {
        const val = this.getAttribute(attrMatch[1]);
        if (val === null) return false;
        return attrMatch[2] === undefined ? true : val === attrMatch[2].replace(/\\(.)/g, '$1');
      }
      const tagAttr = s.match(/^([a-z0-9]+)\[([a-z0-9_-]+)(?:="([^"]*)")?\]$/i);
      if (tagAttr) {
        if (this.tagName !== tagAttr[1].toUpperCase()) return false;
        const val = this.getAttribute(tagAttr[2]);
        if (val === null) return false;
        return tagAttr[3] === undefined ? true : val === tagAttr[3].replace(/\\(.)/g, '$1');
      }
      return false;
    }
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
    querySelectorAll(sel) {
      const parts = sel.split(',').map((s) => s.trim()).filter(Boolean);
      const out = [];
      const walk = (node) => {
        for (const c of node.children) {
          if (parts.some((p) => c.matchesOne(p))) out.push(c);
          walk(c);
        }
      };
      walk(this);
      return out;
    }
    remove() {
      if (this._id) nodesById.delete(this._id);
      if (this.parent) this.parent.children = this.parent.children.filter((x) => x !== this);
      this.isConnected = false;
    }
  }

  const root = new FakeElement('html');
  const document = {
    documentElement: root,
    elementsFromPoint: (x, y) => layout.filter(el => el.isConnected && y >= el.top && y < el.top + 32),
    getElementById: (id) => nodesById.get(id) || null,
    createElement: (tag) => new FakeElement(tag),
    querySelector: (sel) => root.querySelector(sel),
    querySelectorAll: (sel) => root.querySelectorAll(sel),
  };

  const sandbox = {
    document,
    window: { innerWidth: 900, innerHeight: 800 },
    Element: FakeElement,
    Event: class { constructor(type, opts = {}) { this.type = type; this.bubbles = Boolean(opts.bubbles); } },
    MouseEvent: class { constructor(type, opts = {}) { this.type = type; this.bubbles = Boolean(opts.bubbles); } },
    CSS: { escape: (s) => String(s) },
    getComputedStyle: (el) => ({
      display: el?.style?.display || 'block',
      visibility: el?.style?.visibility || 'visible',
      opacity: el?.style?.opacity || '1',
      zIndex: el?.style?.zIndex || 'auto',
    }),
    setTimeout: (fn) => { if (typeof fn === 'function') fn(); return 0; },
    Promise,
  };
  const ctx = vm.createContext(sandbox);
  return { ctx, root, FakeElement, document };
}

test('observeCandidatesDom ranks drifted button top-1, masks sensitive numbers, and ignores execution mask', () => {
  const { ctx, root, FakeElement } = createDomContext();
  root.appendChild(new FakeElement('button', { text: '取消', classes: ['btn-cancel'] }));
  root.appendChild(new FakeElement('button', {
    text: '提交申请 360724199002034112',
    classes: ['btn-submit-v2', 'primary'],
    attrs: { 'data-testid': 'submit-apply-v2' },
  }));
  root.appendChild(new FakeElement('a', { text: '帮助说明', classes: ['link-help'] }));

  // Mount execution mask first to verify its buttons are excluded from heal candidates
  vm.runInContext(`(${setExecutionMaskDom.toString()})({ mode: 'active', statusText: 'Running' })`, ctx);

  const res = vm.runInContext(
    `(${observeCandidatesDom.toString()})(${JSON.stringify({
      targetLabel: '提交申请',
      failedStrategies: [
        { by: 'test_id', value: 'submit-apply-v1' },
        { by: 'role', role: 'button', name: '提交申请', exact: true },
        { by: 'class_tokens', tag: 'button', tokens: ['btn-submit-v1', 'primary'] },
      ],
    })})`,
    ctx,
  );
  assert.equal(res.ok, true);
  assert.ok(res.candidates.length >= 1);
  assert.equal(res.candidates[0].tag, 'button');
  assert.equal(res.candidates[0].role, 'button');
  assert.ok(!res.candidates[0].maskedText.includes('360724199002034112'));
  assert.ok(res.candidates[0].maskedText.includes('360****4112'));
  assert.equal(res.candidates[0].strategies[0].by, 'test_id');
  assert.equal(res.candidates[0].strategies[0].value, 'submit-apply-v2');
  assert.ok(res.candidates.every((c) => !['暂停', '人工接管', '急停'].includes(c.maskedText)));

  vm.runInContext(`(${setExecutionMaskDom.toString()})({ mode: 'off' })`, ctx);
});

test('execAutomationStepDom browser.download enforces unique match, disabled check, and dryRun guard', async () => {
  const { ctx, root, FakeElement } = createDomContext();
  let clicked = 0;
  const okLink = new FakeElement('a', { id: 'dl-ok', text: '下载证明', attrs: { download: 'cert.pdf' } });
  okLink.addEventListener('click', () => { clicked += 1; });
  root.appendChild(okLink);
  root.appendChild(new FakeElement('button', { id: 'dl-disabled', text: '禁用下载', disabled: true }));

  const runExec = (req) => vm.runInContext(`(${execAutomationStepDom.toString()})(${JSON.stringify(req)})`, ctx);

  const dry = await runExec({
    op: 'browser.download',
    dryRun: true,
    strategies: [{ by: 'id', value: 'dl-ok' }],
  });
  assert.equal(dry.ok, true);
  assert.equal(dry.status, 'dry_run_matched');
  assert.equal(clicked, 0);

  const applied = await runExec({
    op: 'browser.download',
    dryRun: false,
    strategies: [{ by: 'id', value: 'dl-ok' }],
  });
  assert.equal(applied.ok, true);
  assert.equal(applied.observed.downloadTriggered, true);
  assert.equal(applied.observed.filenameHint, 'cert.pdf');
  assert.equal(clicked, 1);

  const disabled = await runExec({
    op: 'browser.download',
    dryRun: false,
    strategies: [{ by: 'id', value: 'dl-disabled' }],
  });
  assert.equal(disabled.ok, false);
  assert.equal(disabled.status, 'disabled');
});

test('local HTTP bridge routes POST /automation/observe-candidates with Bearer auth and rejects Origin', async () => {
  const seen = [];
  const handler = createTargetHandler({
    token: 'm5-secret-token',
    ensureView: async () => null,
    getView: () => null,
    changed: () => {},
    handleAutomation: async (pathname, body) => {
      seen.push({ pathname, body });
      return { statusCode: 200, body: { ok: true, ticket: 'heal_1234', candidates: [] } };
    },
  });
  const server = http.createServer(handler);
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  const { port } = server.address();
  try {
    const okResp = await fetch(`http://127.0.0.1:${port}/automation/observe-candidates`, {
      method: 'POST',
      headers: { Authorization: 'Bearer m5-secret-token', 'Content-Type': 'application/json' },
      body: JSON.stringify({ tabId: 'tab_m5', targetLabel: '提交' }),
    });
    assert.equal(okResp.status, 200);
    const data = await okResp.json();
    assert.equal(data.ok, true);
    assert.equal(seen[0].pathname, '/automation/observe-candidates');

    const csrfResp = await fetch(`http://127.0.0.1:${port}/automation/observe-candidates`, {
      method: 'POST',
      headers: {
        Authorization: 'Bearer m5-secret-token',
        Origin: 'https://evil.example',
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({ tabId: 'tab_m5' }),
    });
    assert.equal(csrfResp.status, 403);
  } finally {
    await new Promise((resolve) => server.close(resolve));
  }
});

test('active modal dialog isolates observeCandidatesDom and execAutomationStepDom from occluded background search inputs', async () => {
  const { ctx, FakeElement, root } = createDomContext();
  const run = (fn, req) => vm.runInContext(`(${fn.toString()})(${JSON.stringify(req)})`, ctx);

  // Background main-page search form (occluded behind open modal!)
  const bgFormItem = new FakeElement('div', { classes: ['el-form-item'] });
  bgFormItem.appendChild(new FakeElement('label', { classes: ['el-form-item__label'], text: '证明名称' }));
  const bgInput = new FakeElement('input', {
    classes: ['el-input__inner'],
    attrs: { placeholder: '请输入证明名称' },
  });
  bgFormItem.appendChild(bgInput);
  root.appendChild(bgFormItem);

  // Foreground active modal dialog (z-index: 2001)
  const dialogWrap = new FakeElement('div', { classes: ['el-dialog__wrapper'] });
  dialogWrap.style.zIndex = '2001';
  const dialog = new FakeElement('div', { classes: ['el-dialog'] });
  const modalFormItem = new FakeElement('div', { classes: ['el-form-item'] });
  modalFormItem.appendChild(new FakeElement('label', { classes: ['el-form-item__label'], text: '证明名称' }));
  let modalClicked = 0;
  const modalInput = new FakeElement('input', {
    classes: ['el-input__inner'],
    attrs: { placeholder: '请选择证明名称' },
  });
  modalInput.addEventListener('click', () => { modalClicked += 1; });
  modalFormItem.appendChild(modalInput);
  dialog.appendChild(modalFormItem);
  dialogWrap.appendChild(dialog);
  root.appendChild(dialogWrap);

  // Floating dropdown popper rendered on <body> above modal (z-index: 2005)
  const popper = new FakeElement('div', { classes: ['el-select-dropdown'] });
  popper.style.zIndex = '2005';
  let optClicked = 0;
  const optLi = new FakeElement('li', { classes: ['el-select-dropdown__item'], text: '公共场所卫生许可承诺书' });
  optLi.addEventListener('click', () => { optClicked += 1; popper.style.display = 'none'; });
  popper.appendChild(optLi);
  root.appendChild(popper);

  // 1. observeCandidatesDom MUST ONLY return the foreground modal input, NEVER the occluded background input
  const observed = run(observeCandidatesDom, {
    targetLabel: '证明名称',
    failedStrategies: [{ by: 'label', value: '证明名称' }],
  });
  assert.equal(observed.ok, true);
  assert.equal(observed.candidates.length, 1);
  assert.match(observed.candidates[0].maskedText, /请选择证明名称/);
  assert.ok(observed.candidates.every((c) => !c.maskedText.includes('请输入证明名称')));

  // A unique modal trigger is locatable. A detached list without a verified owner is never clicked.
  const execRes = await run(execAutomationStepDom, {
    op: 'browser.select',
    strategies: [{ by: 'label', value: '证明名称' }],
    value: '公共场所卫生许可承诺书',
  });
  assert.equal(execRes.ok, false);
  assert.equal(execRes.observed.reason, 'FIELD_EFFECT_UNKNOWN');
  assert.equal(modalClicked, 0);
  assert.equal(optClicked, 0);
});

test('actionability auto-wait handles delayed SPA mount and filters leaving-transition ghost buttons', async () => {
  const { ctx, FakeElement, root } = createDomContext();
  ctx.setTimeout = setTimeout;
  const run = (fn, req) => vm.runInContext(`(${fn.toString()})(${JSON.stringify(req)})`, ctx);

  // Old Dashboard page in Vue <transition class="fade-transform-leave-active"> (still in DOM briefly!)
  const leavingView = new FakeElement('div', { classes: ['dashboard-container', 'fade-transform-leave-active'] });
  const ghostBtn = new FakeElement('button', { classes: ['el-button'], text: '处理' });
  leavingView.appendChild(ghostBtn);
  root.appendChild(leavingView);

  // Hidden ancestor container (v-show="false" on parent)
  const hiddenWrap = new FakeElement('div', {});
  hiddenWrap.style.display = 'none';
  const hiddenBtn = new FakeElement('button', { classes: ['el-button'], text: '证明申请' });
  hiddenWrap.appendChild(hiddenBtn);
  root.appendChild(hiddenWrap);

  // 1. observeCandidatesDom MUST ignore both the leaving-transition ghost button and the hidden-ancestor button
  const obsDuringTransition = run(observeCandidatesDom, {
    targetLabel: '处理',
    failedStrategies: [{ by: 'role', role: 'button', name: '处理', exact: true }],
  });
  assert.equal(obsDuringTransition.ok, true);
  assert.equal(obsDuringTransition.candidates.length, 0);

  // 2. execAutomationStepDom with actionWaitMs waits for the new SPA route's "+ 证明申请" button to mount
  //    (even inside a domain class name ending in "-leave" like "page-annual-leave"!).
  let applyClicked = 0;
  setTimeout(() => {
    const newRoute = new FakeElement('div', { classes: ['app-container', 'page-annual-leave'] });
    const applyBtn = new FakeElement('button', {
      classes: ['el-button', 'el-button--primary'],
      text: '证明申请',
    });
    applyBtn.addEventListener('click', () => { applyClicked += 1; });
    newRoute.appendChild(applyBtn);
    root.appendChild(newRoute);
  }, 160);

  const execRes = await run(execAutomationStepDom, {
    op: 'browser.click',
    strategies: [{ by: 'role', role: 'button', name: '证明申请', exact: true }],
    actionWaitMs: 900,
    dryRun: false,
  });
  assert.equal(execRes.ok, true);
  assert.equal(execRes.status, 'applied');
  assert.equal(applyClicked, 1);
  assert.ok(execRes.durationMs >= 100);
});
