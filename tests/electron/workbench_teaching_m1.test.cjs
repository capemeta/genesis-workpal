'use strict';

const assert = require('node:assert/strict');
const test = require('node:test');
const vm = require('node:vm');

const { createRecorder } = require('../../jiuwenswarm/channels/desktop/electron/workbench_recording.cjs');
const { inspectTargets } = require('../../jiuwenswarm/channels/desktop/electron/workbench_targets.cjs');

test('workbench_recording captures sanitized control hints without leaking raw input values', async () => {
  const listeners = new Map();
  class FakeElement {
    constructor({ tag, type = '', id = '', attrs = {}, classes = [], text = '', value = '', labels = [] }) {
      this.tagName = tag.toUpperCase();
      this.isConnected = true;
      this.type = type;
      this.id = id;
      this._attrs = attrs;
      this.classList = classes;
      this.innerText = text;
      this.value = value;
      this.labels = labels;
      this.parentElement = null;
      this.previousElementSibling = null;
    }
    getAttribute(name) {
      return Object.prototype.hasOwnProperty.call(this._attrs, name) ? this._attrs[name] : null;
    }
    matches(sel) {
      if (sel.includes('type=password')) return this.type === 'password';
      if (sel.includes('type=file')) return this.type === 'file';
      if (sel.includes('input:not')) return this.tagName === 'INPUT' && this.type !== 'button' && this.type !== 'submit';
      if (sel.includes('input,textarea')) return this.tagName === 'INPUT' || this.tagName === 'TEXTAREA';
      if (sel.includes('select,input[type=checkbox]')) return this.tagName === 'SELECT' || this.type === 'checkbox' || this.type === 'radio';
      return false;
    }
    closest(sel) {
      if (sel.includes('button') && this.tagName === 'BUTTON') return this;
      return null;
    }
  }

  const inputEl = new FakeElement({
    tag: 'input',
    type: 'text',
    id: 'matter-name',
    attrs: { placeholder: '请输入事项名称', name: 'matterName' },
    classes: ['el-input__inner', 'css-1a2b3c4d'],
    value: 'private-raw-secret-value',
  });
  const submitBtn = new FakeElement({
    tag: 'button',
    attrs: { 'data-testid': 'btn-submit-row', 'aria-label': '提交' },
    classes: ['el-button', 'el-button--primary'],
    text: '提交',
  });
  const pwdEl = new FakeElement({
    tag: 'input',
    type: 'password',
    id: 'user-pwd',
    value: 'super-secret-password',
  });

  const sandbox = {
    window: {},
    Element: FakeElement,
    crypto: {
      getRandomValues(arr) {
        for (let i = 0; i < arr.length; i++) arr[i] = (i * 17 + 5) & 255;
        return arr;
      },
    },
    performance: { timeOrigin: 1000, now: () => 50 },
    location: { pathname: '/staging/proofApply' },
    document: {
      body: {},
      documentElement: {},
      addEventListener(type, fn) { listeners.set(type, fn); },
      removeEventListener(type) { listeners.delete(type); },
      querySelector() { return null; },
    },
  };
  const ctx = vm.createContext(sandbox);
  const frame = {
    executeJavaScript: async (code) => vm.runInContext(code, ctx),
  };

  const recorder = createRecorder({ isDestroyed: () => false, mainFrame: frame }, () => [frame], 4);
  await recorder.tick();

  // Simulate trusted user actions: fill input, blur, click submit, fill password
  listeners.get('input')({ isTrusted: true, type: 'input', composedPath: () => [inputEl] });
  listeners.get('blur')({ isTrusted: true, type: 'blur', composedPath: () => [inputEl] });
  listeners.get('click')({ isTrusted: true, type: 'click', composedPath: () => [submitBtn] });
  listeners.get('input')({ isTrusted: true, type: 'input', composedPath: () => [pwdEl] });
  listeners.get('blur')({ isTrusted: true, type: 'blur', composedPath: () => [pwdEl] });

  const final = await recorder.stop();
  assert.equal(final.recording, false);
  assert.equal(final.pagePath, '/staging/proofApply');
  assert.equal(final.steps.length, 2);
  assert.equal(final.gaps.some((g) => g.reason === 'sensitive'), true);

  const serialized = JSON.stringify(final);
  assert.doesNotMatch(serialized, /private-raw-secret-value|super-secret-password/);

  const firstRef = final.steps[0].controlRef;
  const secondRef = final.steps[1].controlRef;
  assert.ok(firstRef && final.controls[firstRef]);
  assert.ok(secondRef && final.controls[secondRef]);
  assert.equal(final.controls[firstRef].idAttr, 'matter-name');
  assert.equal(final.controls[firstRef].labelText, '请输入事项名称');
  assert.deepEqual(Array.from(final.controls[firstRef].stableClasses), ['el-input__inner']);
  assert.equal(final.controls[secondRef].testId, 'btn-submit-row');
  assert.equal(final.controls[secondRef].accessibleName, '提交');
});

test('frame order and main-frame replacement cannot authorize a child action', async () => {
  const frame = (kind, id) => ({
    async executeJavaScript(script) {
      const recording = JSON.parse(script.slice(script.lastIndexOf('(...[') + 4, script.lastIndexOf(', function testAttributes')))[0];
      return {
        recording, documentId: id.repeat(32), seq: 1, hints: { 1: { tag: 'button', testId: id } },
        events: [{ seq: 1, control: 1, kind, time: 1 }],
      };
    },
  });
  const child = frame('click', 'a');
  const main = frame('input', 'b');
  const contents = { mainFrame: main, isDestroyed: () => false };
  const recorder = createRecorder(contents, () => [child, main], 4);
  await recorder.tick();
  const result = await recorder.stop();
  assert.deepEqual(result.steps.map(s => [s.frame, s.frame_origin, s.kind]), [[2, 'main', 'input']]);
  assert.deepEqual(result.gaps, [{ after: 0, reason: 'frame' }]);
  assert.deepEqual(Object.keys(result.controls), ['c_2_1']);

  const original = main.executeJavaScript;
  main.executeJavaScript = async code => {
    contents.mainFrame = child;
    return original(code);
  };
  const changed = await createRecorder(contents, () => [main], 4).stop();
  assert.deepEqual(changed.steps, []);
  assert.equal(changed.gaps[0].reason, 'frame');
});

test('automation script refuses nested unsupported frame chains before evaluation', () => {
  const { automationScript, execAutomationStepDom } = require('../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs');
  const payload = { op: 'browser.click', fields: [{ scope: { frame_chain: ['child'] } }] };
  const result = vm.runInNewContext(automationScript(execAutomationStepDom, payload));
  assert.equal(result.ok, false);
  assert.equal(result.status, 'unsupported_frame_chain');
});

test('workbench_targets highlight_verify reports unique, ambiguous, multiple, none and blocks unsafe css', () => {
  const appended = [];
  class FakeEl {
    constructor(tag, attrs = {}, text = '') {
      this.tagName = tag.toUpperCase();
      this._attrs = attrs;
      this.innerText = text;
      this.textContent = text;
      this.isConnected = true;
      this.style = { cssText: '' };
    }
    getAttribute(name) { return this._attrs[name] ?? null; }
    setAttribute(name, val) { this._attrs[name] = val; }
    getBoundingClientRect() { return { left: 10, top: 20, width: 80, height: 30 }; }
    scrollIntoView() {}
    remove() {}
  }

  const btn1 = new FakeEl('button', { 'data-testid': 'btn-unique', 'aria-label': '提交申请' }, '提交申请');
  const row1 = new FakeEl('tr', { class: 'el-table__row' }, '行1');
  const row2 = new FakeEl('tr', { class: 'el-table__row' }, '行2');

  const sandbox = {
    Element: FakeEl,
    CSS: { escape: (v) => String(v).replace(/"/g, '\\"') },
    setTimeout: () => 1,
    document: {
      documentElement: { appendChild: (node) => appended.push(node) },
      createElement: (tag) => new FakeEl(tag),
      querySelectorAll(sel) {
        if (sel === '[data-testid="btn-unique"]') return [btn1];
        if (sel === 'tr.el-table__row') return [row1, row2];
        return [];
      },
    },
  };
  const ctx = vm.createContext(sandbox);
  const { automationScript } = require('../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs');
  const runInspect = (req) => vm.runInContext(automationScript(inspectTargets, req), ctx);

  // 1. Unique match
  const rUnique = runInspect({
    action: 'highlight_verify',
    cardinality: 'one',
    strategies: [{ by: 'test_id', value: 'btn-unique' }],
  });
  assert.equal(rUnique.ok, true);
  assert.equal(rUnique.status, 'unique');
  assert.equal(rUnique.matchCount, 1);
  assert.equal(appended.length, 1);

  // 2. Ambiguous when cardinality=one and 2 matches
  const rAmbig = runInspect({
    action: 'highlight_verify',
    cardinality: 'one',
    strategies: [{ by: 'css_safe', selector: 'tr.el-table__row' }],
  });
  assert.equal(rAmbig.status, 'ambiguous');
  assert.equal(rAmbig.matchCount, 2);

  // 3. Multiple when cardinality=many and 2 matches
  const rMany = runInspect({
    action: 'highlight_verify',
    cardinality: 'many',
    strategies: [{ by: 'css_safe', selector: 'tr.el-table__row' }],
  });
  assert.equal(rMany.status, 'multiple');
  assert.equal(rMany.matchCount, 2);

  // 4. Unsafe CSS rejected (0 matches)
  const rUnsafe = runInspect({
    action: 'highlight_verify',
    cardinality: 'one',
    strategies: [{ by: 'css_safe', selector: 'button; alert(1)' }],
  });
  assert.equal(rUnsafe.status, 'none');
  assert.equal(rUnsafe.matchCount, 0);

  // 5. Hidden/zero-size clone elements are excluded so visible single button resolves as unique
  const hiddenClone = new FakeEl('button', { 'data-testid': 'btn-with-hidden-clone' }, '提交');
  hiddenClone.getBoundingClientRect = () => ({ left: 0, top: 0, width: 0, height: 0 });
  const visibleReal = new FakeEl('button', { 'data-testid': 'btn-with-hidden-clone' }, '提交');
  sandbox.document.querySelectorAll = (sel) => {
    if (sel === '[data-testid="btn-with-hidden-clone"]') return [hiddenClone, visibleReal];
    return [];
  };
  const rVisibleOnly = runInspect({
    action: 'highlight_verify',
    cardinality: 'one',
    strategies: [{ by: 'test_id', value: 'btn-with-hidden-clone' }],
  });
  assert.equal(rVisibleOnly.status, 'unique');
  assert.equal(rVisibleOnly.matchCount, 1);
});

test('workbench_recording recognizes ElementUI dropdowns, sidebar menus, and cursor:pointer items as click instead of manual', async () => {
  const listeners = new Map();

  class FakeEl {
    constructor(tag, attrs = {}, text = '', classes = [], cursor = 'auto') {
      this.tagName = tag.toUpperCase();
      this._attrs = attrs;
      this.innerText = text;
      this.value = '';
      this.type = attrs.type || '';
      this.id = attrs.id || '';
      this.classList = classes;
      this.parentElement = null;
      this.previousElementSibling = null;
      this._cursor = cursor;
    }
    getAttribute(name) { return this._attrs[name] ?? null; }
    hasAttribute(name) { return Object.prototype.hasOwnProperty.call(this._attrs, name); }
    matches(sel) {
      if (sel.startsWith('[role=option]')) return this.classList.includes('el-select-dropdown__item');
      if (sel.includes('.el-select-dropdown__item')) {
        return this.classList.some((c) => ['el-select-dropdown__item', 'el-menu-item'].includes(c));
      }
      return false;
    }
    closest(sel) {
      let cur = this;
      while (cur) {
        if (cur.matches(sel)) return cur;
        cur = cur.parentElement;
      }
      return null;
    }
  }

  const menuLi = new FakeEl('li', {}, '证明申请', ['el-menu-item']);
  const menuSpan = new FakeEl('span', {}, '证明申请', []);
  menuSpan.parentElement = menuLi;

  const dropdownLi = new FakeEl('li', {}, '行政审批局', ['el-select-dropdown__item']);
  const pointerDiv = new FakeEl('div', {}, '新建证明申请', ['card-trigger'], 'pointer');
  const hugePointerCard = new FakeEl('div', {}, '这是一个超过八十个字符的超长容器卡片文本内容'.repeat(5), ['huge-card'], 'pointer');
  const bareBgDiv = new FakeEl('div', {}, '', ['el-dialog__body'], 'auto');
  const elSelectWrap = new FakeEl('div', {}, '', ['el-select']);
  const readonlySelectInput = new FakeEl('input', { type: 'text', readonly: '', placeholder: '请选择事项名称' }, '', ['el-input__inner']);
  readonlySelectInput.parentElement = elSelectWrap;
  const origMatches = FakeEl.prototype.matches;
  FakeEl.prototype.matches = function (sel) {
    if (sel.includes('input[readonly]') && this.tagName === 'INPUT' && this.hasAttribute('readonly')) return true;
    if (sel.includes('.el-select,') && this.classList.includes('el-select')) return true;
    return origMatches.call(this, sel);
  };

  const sandbox = {
    window: {},
    Element: FakeEl,
    location: { pathname: '/staging/proofApply' },
    crypto: { getRandomValues: (arr) => arr.fill(9) },
    performance: { timeOrigin: 1000, now: () => 50 },
    getComputedStyle: (el) => ({ cursor: el._cursor || 'auto' }),
    document: {
      body: {},
      documentElement: {},
      addEventListener(type, fn) { listeners.set(type, fn); },
      removeEventListener(type) { listeners.delete(type); },
      querySelector() { return null; },
    },
  };
  const ctx = vm.createContext(sandbox);
  const frame = { executeJavaScript: async (code) => vm.runInContext(code, ctx) };
  const recorder = createRecorder({ isDestroyed: () => false, mainFrame: frame }, () => [frame], 4);
  await recorder.tick();

  listeners.get('click')({ isTrusted: true, type: 'click', composedPath: () => [menuSpan] });
  listeners.get('click')({ isTrusted: true, type: 'click', composedPath: () => [dropdownLi] });
  listeners.get('click')({ isTrusted: true, type: 'click', composedPath: () => [pointerDiv] });
  listeners.get('click')({ isTrusted: true, type: 'click', composedPath: () => [hugePointerCard] });
  listeners.get('click')({ isTrusted: true, type: 'click', composedPath: () => [bareBgDiv] });
  listeners.get('click')({ isTrusted: true, type: 'click', composedPath: () => [readonlySelectInput] });

  const final = await recorder.stop();
  assert.equal(final.steps.length, 4);
  assert.equal(final.steps[0].kind, 'click');
  assert.deepEqual(final.steps.map(s => s.kind), ['click', 'click', 'manual', 'manual']);
  assert.deepEqual(final.gaps.map(g => g.reason), ['unsupported', 'unsupported']);
  assert.doesNotMatch(JSON.stringify(final), /行政审批局/);
  assert.equal(final.controls[final.steps[0].controlRef].accessibleName, '证明申请');
  assert.equal(final.controls[final.steps[1].controlRef].accessibleName, '新建证明申请');
});
