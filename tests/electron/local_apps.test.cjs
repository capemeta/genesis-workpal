'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const { EventEmitter } = require('node:events');

const {
  detectLocalApp,
  openLocalApp,
  parseRegInstallRoot,
  resolveLocalAppTarget,
} = require('../../jiuwenswarm/channels/desktop/electron/local_apps.cjs');

test('parseRegInstallRoot extracts quoted and unquoted values', () => {
  const sample = [
    '',
    'HKEY_LOCAL_MACHINE\\SOFTWARE\\Kingsoft\\Office\\6.0\\Common',
    '    InstallRoot    REG_SZ    C:\\Users\\Alice\\AppData\\Local\\Kingsoft\\WPS Office\\12.1.0.30323',
    '',
  ].join('\r\n');
  assert.equal(
    parseRegInstallRoot(sample),
    'C:\\Users\\Alice\\AppData\\Local\\Kingsoft\\WPS Office\\12.1.0.30323',
  );
  assert.equal(parseRegInstallRoot('    InstallRoot    REG_SZ    "D:\\WPS Office"'), 'D:\\WPS Office');
  assert.equal(parseRegInstallRoot('ERROR: The system was unable to find the specified registry key.'), null);
});

test('detectLocalApp rejects unsupported app ids without touching filesystem', async () => {
  let called = false;
  const result = await detectLocalApp('notepad', {
    exists: () => {
      called = true;
      return true;
    },
  });
  assert.deepEqual(result, { app_id: 'notepad', installed: false, name: '' });
  assert.equal(called, false);
});

test('resolveLocalAppTarget finds windows top-level launcher first', async () => {
  const topLauncher = path.join('C:\\Users\\Test\\AppData\\Local', 'Kingsoft', 'WPS Office', 'ksolaunch.exe');
  const resolved = await resolveLocalAppTarget('wps', {
    platform: 'win32',
    env: { LOCALAPPDATA: 'C:\\Users\\Test\\AppData\\Local' },
    exists: (p, kind) => kind === 'file' && p === topLauncher,
    queryRegistryInstallRoots: async () => [],
  });
  assert.equal(resolved, topLauncher);
});

test('resolveLocalAppTarget falls back to windows registry InstallRoot', async () => {
  const regRoot = 'D:\\Apps\\WPS\\12.1.0.30323';
  const expected = path.join(regRoot, 'office6', 'ksolaunch.exe');
  const resolved = await resolveLocalAppTarget('wps', {
    platform: 'win32',
    env: { LOCALAPPDATA: 'C:\\Missing' },
    exists: (p, kind) => kind === 'file' && p === expected,
    queryRegistryInstallRoots: async () => [regRoot],
    listDir: () => [],
  });
  assert.equal(resolved, expected);
});

test('resolveLocalAppTarget picks newest version directory when registry misses', async () => {
  const base = path.join('C:\\Users\\Test\\AppData\\Local', 'Kingsoft', 'WPS Office');
  const older = path.join(base, '11.1.0.1000', 'office6', 'wps.exe');
  const newer = path.join(base, '12.1.0.2000', 'office6', 'wps.exe');
  const resolved = await resolveLocalAppTarget('wps', {
    platform: 'win32',
    env: { LOCALAPPDATA: 'C:\\Users\\Test\\AppData\\Local' },
    exists: (p, kind) => kind === 'file' && (p === older || p === newer),
    queryRegistryInstallRoots: async () => [],
    listDir: (dir) => (dir === base ? [
      { name: '11.1.0.1000', isDirectory: () => true },
      { name: '12.1.0.2000', isDirectory: () => true },
      { name: 'logs', isDirectory: () => true },
    ] : []),
  });
  assert.equal(resolved, newer);
});

test('detectLocalApp omits absolute paths from response payload', async () => {
  const macApp = path.join('/Applications', 'wpsoffice.app');
  const result = await detectLocalApp('wps', {
    platform: 'darwin',
    homeDir: '/Users/alice',
    exists: (p, kind) => kind === 'dir' && p === macApp,
  });
  assert.deepEqual(result, { app_id: 'wps', installed: true, name: 'WPS Office' });
});

test('openLocalApp launches macOS bundle via open -a and unrefs process', async () => {
  const macApp = path.join('/Applications', 'wpsoffice.app');
  const calls = [];
  let unreffed = false;
  const result = await openLocalApp('wps', {
    platform: 'darwin',
    homeDir: '/Users/alice',
    exists: (p, kind) => kind === 'dir' && p === macApp,
    spawn: (cmd, args, options) => {
      calls.push({ cmd, args, options });
      const emitter = new EventEmitter();
      emitter.unref = () => { unreffed = true; };
      process.nextTick(() => emitter.emit('spawn'));
      return emitter;
    },
  });
  assert.deepEqual(result, { ok: true });
  assert.equal(unreffed, true);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].cmd, 'open');
  assert.deepEqual(calls[0].args, ['-a', macApp]);
  assert.equal(calls[0].options.detached, true);
});

test('openLocalApp returns not_installed when target is missing', async () => {
  const result = await openLocalApp('wps', {
    platform: 'linux',
    env: { PATH: '' },
    exists: () => false,
  });
  assert.deepEqual(result, { ok: false, error: 'not_installed' });
});

test('openLocalApp returns launch_failed on spawn error', async () => {
  const result = await openLocalApp('wps', {
    platform: 'linux',
    env: { PATH: '/opt/bin' },
    exists: (p, kind) => kind === 'file' && p === '/usr/bin/wps',
    spawn: () => {
      const emitter = new EventEmitter();
      process.nextTick(() => emitter.emit('error', Object.assign(new Error('boom'), { code: 'EACCES' })));
      return emitter;
    },
  });
  assert.deepEqual(result, { ok: false, error: 'EACCES' });
});

test('openLocalApp rejects non-whitelisted app ids', async () => {
  const result = await openLocalApp('cmd', {});
  assert.deepEqual(result, { ok: false, error: 'unsupported_app' });
});
