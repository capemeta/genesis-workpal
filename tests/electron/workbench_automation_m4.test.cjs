'use strict';

const assert = require('node:assert/strict');
const test = require('node:test');
const vm = require('node:vm');
const http = require('node:http');

const {
  setExecutionMaskDom,
  readMaskControlDom,
} = require('../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs');
const { createTargetHandler } = require('../../jiuwenswarm/channels/desktop/electron/browser_panels.cjs');

test('setExecutionMaskDom mounts blocking mask, captures pause/human/abort clicks, releases on paused_human, and cleans up on off', () => {
  const nodesById = new Map();

  class FakeEl {
    constructor(tag) {
      this.tagName = tag.toUpperCase();
      this._id = '';
      this._attrs = {};
      this.children = [];
      this.parent = null;
      this.style = { cssText: '', display: '' };
      this.textContent = '';
      this._listeners = new Map();
    }
    get id() { return this._id; }
    set id(v) {
      if (this._id) nodesById.delete(this._id);
      this._id = v;
      if (v) nodesById.set(v, this);
    }
    setAttribute(k, v) { this._attrs[k] = String(v); }
    getAttribute(k) { return this._attrs[k] ?? null; }
    appendChild(child) { child.parent = this; this.children.push(child); return child; }
    addEventListener(type, fn) { this._listeners.set(type, fn); }
    click() {
      const fn = this._listeners.get('click');
      if (fn) fn({ stopPropagation() {} });
    }
    querySelector(sel) {
      return this.querySelectorAll(sel)[0] || null;
    }
    querySelectorAll(sel) {
      const out = [];
      const walk = (n) => {
        for (const c of n.children) {
          if (sel === '[data-workpal-mask-bar="1"]' && c.getAttribute('data-workpal-mask-bar') === '1') out.push(c);
          else if (sel === '[data-workpal-mask-text="1"]' && c.getAttribute('data-workpal-mask-text') === '1') out.push(c);
          else if (sel === 'button[data-workpal-mask-btn]' && c.tagName === 'BUTTON' && c.getAttribute('data-workpal-mask-btn')) out.push(c);
          walk(c);
        }
      };
      walk(this);
      return out;
    }
    remove() {
      if (this._id) nodesById.delete(this._id);
      if (this.parent) this.parent.children = this.parent.children.filter((x) => x !== this);
    }
  }

  const rootDocEl = new FakeEl('html');
  const sandbox = {
    document: {
      documentElement: rootDocEl,
      getElementById: (id) => nodesById.get(id) || null,
      createElement: (tag) => new FakeEl(tag),
    },
  };
  const ctx = vm.createContext(sandbox);
  const runMask = (req) => vm.runInContext(`(${setExecutionMaskDom.toString()})(${JSON.stringify(req)})`, ctx);
  const readCtrl = () => vm.runInContext(`(${readMaskControlDom.toString()})()`, ctx);

  // 1. Mount active blocking mask
  const r1 = runMask({
    mode: 'active',
    resetControl: true,
    statusText: '正在批量提交',
    progress: { page: 2, maxPages: 100, succeeded: 5, skipped: 12, issues: 0 },
  });
  assert.equal(r1.ok, true);
  assert.equal(r1.maskControl, 'none');
  const maskRoot = nodesById.get('__workpalExecutionMaskRoot');
  assert.ok(maskRoot);
  assert.match(maskRoot.style.cssText, /pointer-events:all/);
  const textEl = maskRoot.querySelector('[data-workpal-mask-text="1"]');
  assert.match(textEl.textContent, /第 2\/100 页/);

  // 2. User clicks Abort button on floating bar
  const btns = maskRoot.querySelectorAll('button[data-workpal-mask-btn]');
  assert.equal(btns.length, 3);
  const abortBtn = btns.find((b) => b.getAttribute('data-workpal-mask-btn') === 'abort_requested');
  abortBtn.click();
  assert.equal(readCtrl(), 'abort_requested');

  // 3. Switch to paused_human -> releases pointer-events:none so user can solve CAPTCHA
  const rHuman = runMask({ mode: 'paused_human', statusText: '请完成验证码' });
  assert.equal(rHuman.ok, true);
  assert.match(maskRoot.style.cssText, /pointer-events:none/);
  assert.equal(btns[0].style.display, 'none');

  // 4. Stale generation cannot remove a newer generation's mask (A24)
  runMask({ mode: 'active', generation: 'gen-2', statusText: '新运行' });
  const staleOff = runMask({ mode: 'off', generation: 'gen-1' });
  assert.equal(staleOff.ok, false);
  assert.equal(staleOff.status, 'ownership_lost');
  assert.ok(nodesById.get('__workpalExecutionMaskRoot'));

  // 5. Matching generation turns off cleanly -> removes DOM and clears control flag
  const rOff = runMask({ mode: 'off', generation: 'gen-2' });
  assert.equal(rOff.ok, true);
  assert.equal(nodesById.get('__workpalExecutionMaskRoot'), undefined);
  assert.equal(readCtrl(), 'none');
});

test('local HTTP bridge routes POST /automation/mask with Bearer auth and rejects Origin', async () => {
  const calls = [];
  const server = http.createServer(createTargetHandler({
    token: 'm4-token',
    ensureView: async () => null,
    getView: () => null,
    changed: () => {},
    handleAutomation: async (pathname, body) => {
      calls.push({ pathname, body });
      return { statusCode: 200, body: { ok: true, maskControl: 'none' } };
    },
  }));
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  const { port } = server.address();
  try {
    const ok = await fetch(`http://127.0.0.1:${port}/automation/mask`, {
      method: 'POST',
      headers: { Authorization: 'Bearer m4-token', 'Content-Type': 'application/json' },
      body: JSON.stringify({ tabId: 'tab_1', mode: 'active' }),
    });
    assert.equal(ok.status, 200);
    assert.equal(calls.length, 1);
    assert.equal(calls[0].pathname, '/automation/mask');

    const csrf = await fetch(`http://127.0.0.1:${port}/automation/mask`, {
      method: 'POST',
      headers: { Authorization: 'Bearer m4-token', Origin: 'https://evil.test', 'Content-Type': 'application/json' },
      body: JSON.stringify({ tabId: 'tab_1', mode: 'off' }),
    });
    assert.equal(csrf.status, 403);
  } finally {
    await new Promise((resolve) => server.close(resolve));
  }
});
