'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { createWorkbenchViews } = require('../../jiuwenswarm/channels/desktop/electron/workbench_views.cjs');

test('workbench view disables background throttling while leased or aiActive and restores on release', async () => {
  const throttleCalls = [];

  class FakeBaseWindow {
    constructor() {
      this.destroyed = false;
      this.contentView = { addChildView() {}, removeChildView() {} };
    }
    isDestroyed() { return this.destroyed; }
    setMenuBarVisibility() {}
    show() {}
    hide() {}
    focus() {}
    getContentBounds() { return { width: 1200, height: 800 }; }
    on() {}
    destroy() { this.destroyed = true; }
  }

  class FakeWebContentsView {
    constructor() {
      this._url = '';
      this._closed = false;
      this.bounds = null;
      this.visible = false;
      this.webContents = {
        isDestroyed: () => this._closed,
        getURL: () => this._url,
        isLoadingMainFrame: () => false,
        getTitle: () => 'Proof',
        loadURL: async (u) => { this._url = u; },
        reload: () => {},
        focus: () => {},
        close: () => { this._closed = true; },
        setWindowOpenHandler: () => {},
        executeJavaScript: async () => true,
        executeJavaScriptInIsolatedWorld: async () => true,
        insertCSS: async () => 'css-key',
        removeInsertedCSS: async () => {},
        navigationHistory: { canGoBack: () => false, canGoForward: () => false, goBack: () => {}, goForward: () => {} },
        on: () => {},
        setBackgroundThrottling: (enabled) => {
          throttleCalls.push(Boolean(enabled));
        },
      };
    }
    setVisible(v) { this.visible = v; }
    setBounds(rect) { this.bounds = rect; }
    getBounds() { return this.bounds; }
  }

  class FakeView {
    addChildView() {}
    removeChildView() {}
    setVisible() {}
    setBounds() {}
  }

  const owner = {
    isDestroyed: () => false,
    contentView: new FakeView(),
    once: () => {},
  };

  const manager = createWorkbenchViews({
    BaseWindow: FakeBaseWindow,
    View: FakeView,
    WebContentsView: FakeWebContentsView,
    Menu: { buildFromTemplate: () => ({ popup() {} }) },
    session: {
      fromPartition: () => ({
        clearStorageData: async () => {},
        clearCache: async () => {},
      }),
    },
    shell: { openExternal: async () => {} },
    getOwner: () => owner,
    getIcon: () => null,
    onStateChanged: () => {},
  });

  await manager.open('tab_throttle', 'https://gov.internal.example/proof', 'Proof');

  // Initial attach has no active lease or aiActive -> throttling stays enabled (true).
  assert.equal(throttleCalls.at(-1), true);

  // Acquiring a lease disables background throttling so hidden tabs keep running DOM automation.
  const acquired = manager.acquireLease('tab_throttle', { leaseId: 'lease-1', ownerPid: process.pid });
  assert.equal(acquired.ok, true);
  assert.equal(throttleCalls.at(-1), false);

  // Setting aiActive while leased keeps throttling disabled.
  await manager.setAiActiveVisual('tab_throttle', true);
  assert.equal(throttleCalls.at(-1), false);

  // Releasing lease while aiActive is still true must keep throttling disabled.
  assert.equal(manager.releaseLease('tab_throttle', 'lease-1'), true);
  assert.equal(throttleCalls.at(-1), false);

  // Clearing aiActive restores background throttling to true.
  await manager.setAiActiveVisual('tab_throttle', false);
  assert.equal(throttleCalls.at(-1), true);
});

test('MCP target release via leases.delete restores background throttling', async () => {
  const throttleCalls = [];

  class FakeBaseWindow {
    constructor() {
      this.destroyed = false;
      this.contentView = { addChildView() {}, removeChildView() {} };
    }
    isDestroyed() { return this.destroyed; }
    setMenuBarVisibility() {}
    show() {}
    hide() {}
    focus() {}
    getContentBounds() { return { width: 1200, height: 800 }; }
    on() {}
    destroy() { this.destroyed = true; }
  }

  class FakeWebContentsView {
    constructor() {
      this._url = '';
      this._closed = false;
      this.webContents = {
        isDestroyed: () => this._closed,
        getURL: () => this._url,
        isLoadingMainFrame: () => false,
        getTitle: () => 'MCP Proof',
        getOrCreateDevToolsTargetId: () => 'cdp-target-1',
        loadURL: async (u) => { this._url = u; },
        reload: () => {},
        focus: () => {},
        close: () => { this._closed = true; },
        setWindowOpenHandler: () => {},
        executeJavaScript: async () => true,
        executeJavaScriptInIsolatedWorld: async () => true,
        navigationHistory: { canGoBack: () => false, canGoForward: () => false, goBack: () => {}, goForward: () => {} },
        on: () => {},
        setBackgroundThrottling: (enabled) => {
          throttleCalls.push(Boolean(enabled));
        },
      };
    }
    setVisible() {}
    setBounds() {}
    getBounds() { return null; }
  }

  class FakeView {
    addChildView() {}
    removeChildView() {}
    setVisible() {}
    setBounds() {}
  }

  const owner = {
    isDestroyed: () => false,
    contentView: new FakeView(),
    once: () => {},
  };

  const manager = createWorkbenchViews({
    BaseWindow: FakeBaseWindow,
    View: FakeView,
    WebContentsView: FakeWebContentsView,
    Menu: { buildFromTemplate: () => ({ popup() {} }) },
    session: {
      fromPartition: () => ({
        clearStorageData: async () => {},
        clearCache: async () => {},
      }),
    },
    shell: { openExternal: async () => {} },
    getOwner: () => owner,
    getIcon: () => null,
    onStateChanged: () => {},
  });

  await manager.open('tab_mcp', 'https://gov.internal.example/mcp', 'MCP Proof');
  assert.equal(throttleCalls.at(-1), true);

  const acquired = await manager.acquireMcpTarget('tab_mcp', { leaseId: 'mcp-1', ownerPid: process.pid });
  assert.ok(acquired);
  assert.equal(throttleCalls.at(-1), false);

  const target = manager.getMcpTarget('tab_mcp', 'mcp-1');
  assert.equal(target.leases.get('mcp-1'), process.pid);
  assert.equal(target.leases.delete('mcp-1'), true);
  assert.equal(throttleCalls.at(-1), true);
});
