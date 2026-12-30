'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');

const {
  AUTOSTART_FLAG,
  LINUX_AUTOSTART_FILENAME,
  createAutoLaunchManager,
  escapeDesktopExecArg,
  readJsonPreferences,
  updateJsonPreferences,
} = require('../../jiuwenswarm/channels/desktop/electron/auto_launch.cjs');

function makeTempDir(prefix) {
  return fs.mkdtempSync(path.join(os.tmpdir(), prefix));
}

function createFakeElectronApp(initial = {}) {
  let state = {
    openAtLogin: false,
    executableWillLaunchAtLogin: true,
    status: 'enabled',
    ...initial,
  };
  const calls = [];
  return {
    isPackaged: true,
    calls,
    getLoginItemSettings(opts) {
      calls.push({ fn: 'get', opts });
      return { ...state };
    },
    setLoginItemSettings(opts) {
      calls.push({ fn: 'set', opts });
      state = {
        ...state,
        openAtLogin: Boolean(opts.openAtLogin),
        executableWillLaunchAtLogin: Boolean(opts.openAtLogin),
        lastPath: opts.path,
        lastArgs: opts.args,
      };
    },
    setOsRawState(patch) {
      state = { ...state, ...patch };
    },
  };
}

test('Windows packaged first launch enables auto-launch from workpal-defaults.json and respects later disable', () => {
  const dir = makeTempDir('workpal-autolaunch-win-');
  try {
    const prefPath = path.join(dir, 'config', 'desktop-window-preferences.json');
    const defaultsPath = path.join(dir, 'workpal-defaults.json');
    fs.writeFileSync(defaultsPath, JSON.stringify({ desktop: { auto_launch: true } }), 'utf8');

    const fakeApp = createFakeElectronApp();
    const mgr = createAutoLaunchManager({
      app: fakeApp,
      platform: 'win32',
      arch: 'x64',
      preferencesPath: prefPath,
      defaultsCandidatePaths: [defaultsPath],
      execPath: 'C:\\Program Files\\WorkPal\\WorkPal.exe',
      isPackaged: true,
      argv: ['C:\\Program Files\\WorkPal\\WorkPal.exe', AUTOSTART_FLAG],
    });

    assert.equal(mgr.isAutostartLaunch(), true);
    const first = mgr.reconcileOnStartup();
    assert.equal(first.action, 'initialized');
    assert.equal(first.enabled, true);
    assert.equal(mgr.getState().enabled, true);

    // User explicitly turns off auto-launch
    const disabled = mgr.setEnabled(false);
    assert.equal(disabled.ok, true);
    assert.equal(disabled.enabled, false);
    assert.equal(readJsonPreferences(prefPath).auto_launch, false);

    // Next startup must NOT re-enable
    const second = mgr.reconcileOnStartup();
    assert.equal(second.action, 'preserved');
    assert.equal(second.enabled, false);
    assert.equal(mgr.getState().enabled, false);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test('Windows detects Task Manager disabled startup entry as systemBlocked', () => {
  const dir = makeTempDir('workpal-autolaunch-win-blocked-');
  try {
    const prefPath = path.join(dir, 'desktop-window-preferences.json');
    updateJsonPreferences(prefPath, { auto_launch: true });

    const fakeApp = createFakeElectronApp({
      openAtLogin: true,
      executableWillLaunchAtLogin: false,
    });
    const mgr = createAutoLaunchManager({
      app: fakeApp,
      platform: 'win32',
      preferencesPath: prefPath,
      execPath: 'C:\\WorkPal\\WorkPal.exe',
      isPackaged: true,
    });

    const state = mgr.getState();
    assert.equal(state.supported, true);
    assert.equal(state.enabled, false);
    assert.equal(state.systemBlocked, true);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test('Linux LoongArch64 / Kylin / UOS writes XDG autostart using workpal-launcher.sh and self-heals moved paths', () => {
  const dir = makeTempDir('workpal-autolaunch-loong64-');
  try {
    const installDirV1 = path.join(dir, 'opt', 'workpal-v1');
    const installDirV2 = path.join(dir, 'opt', 'workpal-v2');
    fs.mkdirSync(installDirV1, { recursive: true });
    fs.mkdirSync(installDirV2, { recursive: true });
    const launcherV1 = path.join(installDirV1, 'workpal-launcher.sh');
    const launcherV2 = path.join(installDirV2, 'workpal-launcher.sh');
    fs.writeFileSync(launcherV1, '#!/usr/bin/env bash\n', 'utf8');
    fs.writeFileSync(launcherV2, '#!/usr/bin/env bash\n', 'utf8');

    const xdgConfigHome = path.join(dir, 'xdg-config');
    const prefPath = path.join(dir, 'config', 'desktop-window-preferences.json');
    const defaultsPath = path.join(dir, 'workpal-defaults.json');
    fs.writeFileSync(defaultsPath, JSON.stringify({ desktop: { auto_launch: true } }), 'utf8');

    const mgrV1 = createAutoLaunchManager({
      platform: 'linux',
      arch: 'loong64',
      env: { XDG_CONFIG_HOME: xdgConfigHome },
      homeDir: dir,
      preferencesPath: prefPath,
      defaultsCandidatePaths: [defaultsPath],
      execPath: path.join(installDirV1, 'workpal'),
      isPackaged: true,
    });

    const init = mgrV1.reconcileOnStartup();
    assert.equal(init.action, 'initialized');
    assert.equal(init.enabled, true);

    const desktopFile = path.join(xdgConfigHome, 'autostart', LINUX_AUTOSTART_FILENAME);
    assert.equal(fs.existsSync(desktopFile), true);
    const contentV1 = fs.readFileSync(desktopFile, 'utf8');
    assert.match(contentV1, /workpal-launcher\.sh"\s+--autostart/);
    assert.match(contentV1, /X-UKUI-Autostart-enabled=true/);
    assert.match(contentV1, /X-DDE-Autostart-enabled=true/);
    assert.match(contentV1, /X-GNOME-Autostart-Delay=5/);
    assert.equal(mgrV1.getState().enabled, true);

    // Upgrade moves install directory -> startup heals .desktop Exec path automatically
    const mgrV2 = createAutoLaunchManager({
      platform: 'linux',
      arch: 'loong64',
      env: { XDG_CONFIG_HOME: xdgConfigHome },
      homeDir: dir,
      preferencesPath: prefPath,
      defaultsCandidatePaths: [defaultsPath],
      execPath: path.join(installDirV2, 'workpal'),
      isPackaged: true,
    });
    const healed = mgrV2.reconcileOnStartup();
    assert.equal(healed.action, 'healed');
    const contentV2 = fs.readFileSync(desktopFile, 'utf8');
    assert.ok(contentV2.includes('workpal-v2'));

    // System startup manager marks Hidden=true -> surfaced as systemBlocked and not overwritten
    fs.writeFileSync(desktopFile, `${contentV2}\nHidden=true\n`, 'utf8');
    const blockedState = mgrV2.getState();
    assert.equal(blockedState.enabled, false);
    assert.equal(blockedState.systemBlocked, true);
    assert.equal(mgrV2.reconcileOnStartup().action, 'preserved');

    // User turns off auto-launch -> deletes .desktop cleanly (and second call is idempotent)
    assert.equal(mgrV2.setEnabled(false).ok, true);
    assert.equal(fs.existsSync(desktopFile), false);
    assert.equal(mgrV2.setEnabled(false).ok, true);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test('Dev mode never mutates OS login items and preferences merge preserves close_action', () => {
  const dir = makeTempDir('workpal-autolaunch-dev-');
  try {
    const prefPath = path.join(dir, 'desktop-window-preferences.json');
    updateJsonPreferences(prefPath, { close_action: 'hide' });

    const fakeApp = createFakeElectronApp();
    fakeApp.isPackaged = false;

    const mgr = createAutoLaunchManager({
      app: fakeApp,
      platform: 'win32',
      preferencesPath: prefPath,
      execPath: 'D:\\dev\\electron.exe',
      isPackaged: false,
    });

    mgr.reconcileOnStartup();
    assert.equal(fakeApp.calls.length, 0);
    assert.equal(mgr.getState().devMode, true);
    assert.equal(mgr.getState().enabled, true);

    // close_action must remain intact after auto_launch writes
    const stored = readJsonPreferences(prefPath);
    assert.equal(stored.close_action, 'hide');
    assert.equal(stored.auto_launch, true);

    // Subsequent close_action update must not erase auto_launch
    updateJsonPreferences(prefPath, { close_action: 'quit' });
    const afterCloseUpdate = readJsonPreferences(prefPath);
    assert.equal(afterCloseUpdate.close_action, 'quit');
    assert.equal(afterCloseUpdate.auto_launch, true);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test('escapeDesktopExecArg rejects control characters to prevent .desktop injection', () => {
  assert.throws(() => escapeDesktopExecArg('/opt/workpal\nHidden=false'), /Invalid executable path/);
  assert.equal(escapeDesktopExecArg('/opt/my workpal/workpal-launcher.sh'), '"/opt/my workpal/workpal-launcher.sh"');
});
