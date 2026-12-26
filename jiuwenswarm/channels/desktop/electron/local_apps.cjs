// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
'use strict';

const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { execFile, spawn } = require('node:child_process');

const ALLOWED_LOCAL_APP_IDS = Object.freeze({
  wps: 'WPS Office',
});

const WINDOWS_REGISTRY_KEYS = Object.freeze([
  'HKCU\\SOFTWARE\\Kingsoft\\Office\\6.0\\Common',
  'HKLM\\SOFTWARE\\Kingsoft\\Office\\6.0\\Common',
  'HKLM\\SOFTWARE\\WOW6432Node\\Kingsoft\\Office\\6.0\\Common',
]);

const WINDOWS_LAUNCHER_CANDIDATES = Object.freeze([
  path.join('office6', 'ksolaunch.exe'),
  path.join('office6', 'wps.exe'),
  path.join('office6', 'wpsoffice.exe'),
  'ksolaunch.exe',
]);

const MACOS_APP_NAMES = Object.freeze(['wpsoffice.app', 'WPS Office.app']);

const LINUX_CANDIDATES = Object.freeze([
  '/usr/bin/wps',
  '/usr/local/bin/wps',
  '/opt/kingsoft/wps-office/office6/wps',
]);

function compareVersionNamesDesc(a, b) {
  const partsA = String(a).split('.').map((n) => Number.parseInt(n, 10) || 0);
  const partsB = String(b).split('.').map((n) => Number.parseInt(n, 10) || 0);
  const len = Math.max(partsA.length, partsB.length);
  for (let i = 0; i < len; i += 1) {
    const diff = (partsB[i] || 0) - (partsA[i] || 0);
    if (diff !== 0) return diff;
  }
  return String(b).localeCompare(String(a));
}

function defaultExists(targetPath, statKind = 'file') {
  try {
    const stat = fs.statSync(targetPath);
    return statKind === 'dir' ? stat.isDirectory() : stat.isFile();
  } catch {
    return false;
  }
}

function defaultListDir(dirPath) {
  try {
    return fs.readdirSync(dirPath, { withFileTypes: true });
  } catch {
    return [];
  }
}

function parseRegInstallRoot(stdout) {
  const lines = String(stdout || '').split(/\r?\n/);
  for (const line of lines) {
    const match = line.match(/^\s*InstallRoot\s+REG_\w+\s+(.+?)\s*$/i);
    if (match && match[1]) {
      return match[1].trim().replace(/^"|"$/g, '');
    }
  }
  return null;
}

function queryWindowsRegistryInstallRoots() {
  const queryOne = (key) => new Promise((resolve) => {
    execFile(
      'reg',
      ['query', key, '/v', 'InstallRoot'],
      { timeout: 3000, windowsHide: true },
      (error, stdout) => {
        if (error) {
          resolve(null);
          return;
        }
        resolve(parseRegInstallRoot(stdout));
      },
    );
  });
  return Promise.all(WINDOWS_REGISTRY_KEYS.map(queryOne))
    .then((roots) => roots.filter((item) => typeof item === 'string' && item.length > 0));
}

function pickLauncherUnderRoot(rootDir, existsFn) {
  for (const rel of WINDOWS_LAUNCHER_CANDIDATES) {
    const candidate = path.join(rootDir, rel);
    if (existsFn(candidate, 'file')) return candidate;
  }
  return null;
}

async function resolveWindowsWpsExecutable(deps = {}) {
  const env = deps.env || process.env;
  const existsFn = deps.exists || defaultExists;
  const listDirFn = deps.listDir || defaultListDir;
  const queryRootsFn = deps.queryRegistryInstallRoots || queryWindowsRegistryInstallRoots;

  const baseDirs = [
    env.LOCALAPPDATA && path.join(env.LOCALAPPDATA, 'Kingsoft', 'WPS Office'),
    env.ProgramFiles && path.join(env.ProgramFiles, 'Kingsoft', 'WPS Office'),
    env['ProgramFiles(x86)'] && path.join(env['ProgramFiles(x86)'], 'Kingsoft', 'WPS Office'),
  ].filter(Boolean);

  // Prefer the version-agnostic top-level launcher when available.
  for (const baseDir of baseDirs) {
    const topLevelLauncher = path.join(baseDir, 'ksolaunch.exe');
    if (existsFn(topLevelLauncher, 'file')) {
      return topLevelLauncher;
    }
  }

  // Next check registry InstallRoot entries (handles custom installation drives/paths).
  const registryRoots = await queryRootsFn();
  for (const rootDir of registryRoots) {
    const found = pickLauncherUnderRoot(rootDir, existsFn);
    if (found) return found;
  }

  // Fallback: inspect versioned subdirectories under standard WPS roots (newest first).
  for (const baseDir of baseDirs) {
    const versionDirs = listDirFn(baseDir)
      .filter((entry) => entry && typeof entry.isDirectory === 'function' && entry.isDirectory() && /^\d+(?:\.\d+)+$/.test(entry.name))
      .map((entry) => entry.name)
      .sort(compareVersionNamesDesc);
    for (const versionName of versionDirs) {
      const found = pickLauncherUnderRoot(path.join(baseDir, versionName), existsFn);
      if (found) return found;
    }
  }

  return null;
}

function resolveMacosWpsBundle(deps = {}) {
  const homeDir = deps.homeDir || os.homedir();
  const existsFn = deps.exists || defaultExists;
  const searchDirs = ['/Applications', path.join(homeDir, 'Applications')];
  for (const dir of searchDirs) {
    for (const appName of MACOS_APP_NAMES) {
      const candidate = path.join(dir, appName);
      if (existsFn(candidate, 'dir')) {
        return candidate;
      }
    }
  }
  return null;
}

function resolveLinuxWpsExecutable(deps = {}) {
  const env = deps.env || process.env;
  const existsFn = deps.exists || defaultExists;
  for (const candidate of LINUX_CANDIDATES) {
    if (existsFn(candidate, 'file')) return candidate;
  }
  const pathEnv = String(env.PATH || '');
  for (const dir of pathEnv.split(path.delimiter)) {
    if (!dir) continue;
    const candidate = path.join(dir, 'wps');
    if (existsFn(candidate, 'file')) return candidate;
  }
  return null;
}

async function resolveLocalAppTarget(appId, deps = {}) {
  if (!Object.prototype.hasOwnProperty.call(ALLOWED_LOCAL_APP_IDS, appId)) {
    return null;
  }
  const platform = deps.platform || process.platform;
  if (appId === 'wps') {
    if (platform === 'win32') return resolveWindowsWpsExecutable(deps);
    if (platform === 'darwin') return resolveMacosWpsBundle(deps);
    return resolveLinuxWpsExecutable(deps);
  }
  return null;
}

async function detectLocalApp(appId, deps = {}) {
  const normalizedId = typeof appId === 'string' ? appId.trim().toLowerCase() : '';
  if (!Object.prototype.hasOwnProperty.call(ALLOWED_LOCAL_APP_IDS, normalizedId)) {
    return { app_id: normalizedId, installed: false, name: '' };
  }
  const target = await resolveLocalAppTarget(normalizedId, deps);
  return {
    app_id: normalizedId,
    installed: Boolean(target),
    name: ALLOWED_LOCAL_APP_IDS[normalizedId],
  };
}

function spawnDetached(command, args, spawnFn, options = {}) {
  return new Promise((resolve) => {
    let settled = false;
    const finish = (result) => {
      if (settled) return;
      settled = true;
      resolve(result);
    };
    try {
      const child = spawnFn(command, args, {
        detached: true,
        stdio: 'ignore',
        ...options,
      });
      if (child && typeof child.once === 'function') {
        child.once('error', (error) => {
          finish({ ok: false, error: error?.code || 'launch_failed' });
        });
        child.once('spawn', () => {
          if (typeof child.unref === 'function') child.unref();
          finish({ ok: true });
        });
      } else {
        if (child && typeof child.unref === 'function') child.unref();
        finish({ ok: true });
      }
    } catch (error) {
      finish({ ok: false, error: error?.code || 'launch_failed' });
    }
  });
}

async function openLocalApp(appId, deps = {}) {
  const normalizedId = typeof appId === 'string' ? appId.trim().toLowerCase() : '';
  if (!Object.prototype.hasOwnProperty.call(ALLOWED_LOCAL_APP_IDS, normalizedId)) {
    return { ok: false, error: 'unsupported_app' };
  }
  const target = await resolveLocalAppTarget(normalizedId, deps);
  if (!target) {
    return { ok: false, error: 'not_installed' };
  }
  const platform = deps.platform || process.platform;
  const spawnFn = deps.spawn || spawn;
  if (platform === 'darwin') {
    return spawnDetached('open', ['-a', target], spawnFn);
  }
  return spawnDetached(target, [], spawnFn, { windowsHide: false });
}

module.exports = {
  ALLOWED_LOCAL_APP_IDS,
  detectLocalApp,
  openLocalApp,
  parseRegInstallRoot,
  resolveLocalAppTarget,
};
