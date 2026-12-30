'use strict';

/**
 * Cross-platform Launch-at-Login (auto-start) manager for WorkPal Electron shell.
 *
 * Supported platforms & architectures:
 * - Windows (x64 / arm64): Electron app.setLoginItemSettings (HKCU\...\Run) with --autostart
 * - macOS (arm64 / x64): Electron app.setLoginItemSettings (Login Items / SMAppService)
 * - Linux (x86_64 / arm64 / loongarch64 ABI1 & ABI2, Kylin UKUI / UOS DDE / GNOME / KDE):
 *   Standard Freedesktop XDG Autostart (~/.config/autostart/workpal.desktop) invoking
 *   workpal-launcher.sh so LoongArch/Kylin runtime flags, IME, and KySec paths are preserved.
 *
 * Installation defaults come from workpal-defaults.json["desktop"]["auto_launch"] (default true).
 * Applied once on fresh install; subsequent user disable choices are strictly preserved.
 */

const { randomBytes } = require('node:crypto');
const fsSync = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const AUTOSTART_FLAG = '--autostart';
const LINUX_AUTOSTART_FILENAME = 'workpal.desktop';
const LINUX_LAUNCHER_FILENAME = 'workpal-launcher.sh';

/**
 * Safely read a JSON preference object from disk without throwing on ENOENT/corruption.
 */
function readJsonPreferences(filePath, fs = fsSync) {
  try {
    const raw = fs.readFileSync(filePath, 'utf8');
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed : {};
  } catch (error) {
    if (error?.code !== 'ENOENT') {
      console.error('[electron] failed to read desktop preferences', error);
    }
    return {};
  }
}

/**
 * Atomically merge *patch* into an existing JSON preference file (preserves sibling keys).
 */
function updateJsonPreferences(filePath, patch, fs = fsSync) {
  const current = readJsonPreferences(filePath, fs);
  const merged = { ...current, ...patch };
  const dir = path.dirname(filePath);
  fs.mkdirSync(dir, { recursive: true });
  const tmpPath = `${filePath}.${process.pid}.${Date.now()}.${randomBytes(4).toString('hex')}.tmp`;
  try {
    fs.writeFileSync(tmpPath, `${JSON.stringify(merged, null, 2)}\n`, 'utf8');
    fs.renameSync(tmpPath, filePath);
    return merged;
  } catch (error) {
    try {
      if (fs.existsSync(tmpPath)) fs.unlinkSync(tmpPath);
    } catch {
      // ignore cleanup failure
    }
    throw error;
  }
}

/**
 * Escape an executable path for the Freedesktop Desktop Entry Exec= field.
 * Rejects control characters (CR/LF/NUL) to prevent .desktop injection.
 */
function escapeDesktopExecArg(rawPath) {
  const text = String(rawPath || '').trim();
  if (!text || /[\r\n\0]/.test(text)) {
    throw new Error('Invalid executable path for XDG autostart entry');
  }
  const escaped = text.replace(/([\\"`$])/g, '\\$1');
  return `"${escaped}"`;
}

/**
 * Resolve the best Linux launcher executable so LoongArch64 / Kylin / UOS runtime env
 * (WORKPAL_ELECTRON_EXTRA_FLAGS, bundled Node, IME, KySec tasks dir) is always loaded.
 */
function resolveLinuxExecPath(execPath, fs = fsSync, pathMod = path) {
  const normalized = String(execPath || '').trim();
  const candidates = [];
  if (normalized) {
    candidates.push(pathMod.join(pathMod.dirname(normalized), LINUX_LAUNCHER_FILENAME));
  }
  candidates.push('/usr/bin/workpal');
  for (const candidate of candidates) {
    try {
      if (fs.existsSync(candidate)) {
        const stat = fs.statSync(candidate);
        if (stat.isFile()) return candidate;
      }
    } catch {
      // try next candidate
    }
  }
  return normalized;
}

function linuxAutostartDir(env, homeDir, pathMod = path) {
  const xdg = String(env?.XDG_CONFIG_HOME || '').trim();
  const configBase = xdg || (homeDir ? pathMod.join(homeDir, '.config') : '');
  if (!configBase) return '';
  return pathMod.join(configBase, 'autostart');
}

function buildLinuxDesktopEntry(launcherPath) {
  const execQuoted = escapeDesktopExecArg(launcherPath);
  return [
    '[Desktop Entry]',
    'Type=Application',
    'Version=1.0',
    'Name=启元AI WorkPal',
    'Name[en]=WorkPal',
    'Comment=多智能体协同办公桌面应用',
    'Comment[en]=Multi-agent collaborative desktop workspace',
    `Exec=${execQuoted} ${AUTOSTART_FLAG}`,
    'Icon=workpal',
    'Terminal=false',
    'Categories=Office;Utility;Development;',
    'StartupNotify=false',
    'StartupWMClass=workpal',
    'X-GNOME-Autostart-enabled=true',
    'X-GNOME-Autostart-Delay=5',
    'X-KDE-autostart-after=panel',
    'X-UKUI-Autostart-enabled=true',
    'X-DDE-Autostart-enabled=true',
    '',
  ].join('\n');
}

function parseLinuxDesktopEntry(content) {
  const lines = String(content || '').split(/\r?\n/);
  let execLine = '';
  let hidden = false;
  let gnomeDisabled = false;
  let ukuiDisabled = false;
  let ddeDisabled = false;
  for (const line of lines) {
    const trimmed = line.trim();
    if (!trimmed || trimmed.startsWith('#')) continue;
    const eq = trimmed.indexOf('=');
    if (eq <= 0) continue;
    const key = trimmed.slice(0, eq).trim();
    const val = trimmed.slice(eq + 1).trim();
    if (key === 'Exec') execLine = val;
    else if (key === 'Hidden' && val.toLowerCase() === 'true') hidden = true;
    else if (key === 'X-GNOME-Autostart-enabled' && val.toLowerCase() === 'false') gnomeDisabled = true;
    else if (key === 'X-UKUI-Autostart-enabled' && val.toLowerCase() === 'false') ukuiDisabled = true;
    else if (key === 'X-DDE-Autostart-enabled' && val.toLowerCase() === 'false') ddeDisabled = true;
  }
  const systemBlocked = hidden || gnomeDisabled || ukuiDisabled || ddeDisabled;
  return { execLine, systemBlocked };
}

function createAutoLaunchManager(options = {}) {
  const app = options.app;
  const fs = options.fs || fsSync;
  const pathMod = options.path || path;
  const platform = options.platform || process.platform;
  const arch = options.arch || process.arch;
  const env = options.env || process.env;
  const homeDir = options.homeDir !== undefined ? options.homeDir : os.homedir();
  const argv = Array.isArray(options.argv) ? options.argv : process.argv;
  const getPreferencesPath = typeof options.preferencesPath === 'function'
    ? options.preferencesPath
    : () => String(options.preferencesPath || '');
  const defaultsCandidatePaths = Array.isArray(options.defaultsCandidatePaths)
    ? options.defaultsCandidatePaths
    : [];
  const execPath = options.execPath !== undefined ? options.execPath : process.execPath;
  const isPackaged = options.isPackaged !== undefined
    ? Boolean(options.isPackaged)
    : Boolean(app?.isPackaged);
  const forceOsRegistration = Boolean(
    options.forceOsRegistration || env?.WORKPAL_FORCE_AUTO_LAUNCH_TEST === '1',
  );

  function isSupportedPlatform() {
    return platform === 'win32' || platform === 'darwin' || platform === 'linux';
  }

  function canTouchOsRegistration() {
    if (!isSupportedPlatform()) return false;
    return isPackaged || forceOsRegistration;
  }

  function isAutostartLaunch() {
    return argv.includes(AUTOSTART_FLAG);
  }

  function loadDefaultAutoLaunch() {
    for (const candidate of defaultsCandidatePaths) {
      if (!candidate) continue;
      try {
        if (!fs.existsSync(candidate)) continue;
        const parsed = JSON.parse(fs.readFileSync(candidate, 'utf8'));
        const value = parsed?.desktop?.auto_launch;
        if (typeof value === 'boolean') return value;
      } catch {
        // ignore invalid candidate and fall through
      }
    }
    return true;
  }

  function readLinuxOsStatus() {
    const dir = linuxAutostartDir(env, homeDir, pathMod);
    if (!dir) return { registered: false, systemBlocked: false, needsPathHeal: false };
    const desktopPath = pathMod.join(dir, LINUX_AUTOSTART_FILENAME);
    try {
      if (!fs.existsSync(desktopPath)) {
        return { registered: false, systemBlocked: false, needsPathHeal: false };
      }
      const content = fs.readFileSync(desktopPath, 'utf8');
      const { execLine, systemBlocked } = parseLinuxDesktopEntry(content);
      const expectedLauncher = resolveLinuxExecPath(execPath, fs, pathMod);
      const expectedExec = `${escapeDesktopExecArg(expectedLauncher)} ${AUTOSTART_FLAG}`;
      return {
        registered: !systemBlocked,
        systemBlocked,
        needsPathHeal: !systemBlocked && Boolean(expectedLauncher) && execLine !== expectedExec,
      };
    } catch {
      return { registered: false, systemBlocked: false, needsPathHeal: false };
    }
  }

  function applyLinuxOsSetting(enabled) {
    const dir = linuxAutostartDir(env, homeDir, pathMod);
    if (!dir) {
      return { ok: false, error: 'HOME / XDG_CONFIG_HOME is unavailable' };
    }
    const desktopPath = pathMod.join(dir, LINUX_AUTOSTART_FILENAME);
    try {
      if (!enabled) {
        if (fs.existsSync(desktopPath)) {
          fs.unlinkSync(desktopPath);
        }
        return { ok: true };
      }
      const launcher = resolveLinuxExecPath(execPath, fs, pathMod);
      if (!launcher) {
        return { ok: false, error: 'Executable path is unavailable' };
      }
      const content = buildLinuxDesktopEntry(launcher);
      fs.mkdirSync(dir, { recursive: true });
      const tmpPath = `${desktopPath}.${process.pid}.${Date.now()}.${randomBytes(4).toString('hex')}.tmp`;
      try {
        fs.writeFileSync(tmpPath, content, { encoding: 'utf8', mode: 0o644 });
        fs.renameSync(tmpPath, desktopPath);
      } catch (writeErr) {
        try {
          if (fs.existsSync(tmpPath)) fs.unlinkSync(tmpPath);
        } catch {
          // ignore cleanup failure
        }
        throw writeErr;
      }
      return { ok: true };
    } catch (error) {
      return { ok: false, error: error instanceof Error ? error.message : String(error) };
    }
  }

  function readElectronOsStatus() {
    if (!app || typeof app.getLoginItemSettings !== 'function') {
      return { registered: false, systemBlocked: false, needsPathHeal: false };
    }
    try {
      if (platform === 'win32') {
        const settings = app.getLoginItemSettings({
          path: execPath,
          args: [AUTOSTART_FLAG],
        });
        const openAtLogin = Boolean(settings?.openAtLogin);
        // Windows Task Manager Startup tab disables an entry without removing the Run key,
        // surfaced by Electron as openAtLogin=true + executableWillLaunchAtLogin=false.
        const systemBlocked = openAtLogin && settings?.executableWillLaunchAtLogin === false;
        return {
          registered: openAtLogin && !systemBlocked,
          systemBlocked,
          needsPathHeal: false,
        };
      }
      if (platform === 'darwin') {
        const settings = app.getLoginItemSettings();
        const openAtLogin = Boolean(settings?.openAtLogin);
        const systemBlocked = settings?.status === 'requires-approval';
        return {
          registered: openAtLogin && !systemBlocked,
          systemBlocked,
          needsPathHeal: false,
        };
      }
    } catch {
      // fall through
    }
    return { registered: false, systemBlocked: false, needsPathHeal: false };
  }

  function applyElectronOsSetting(enabled) {
    if (!app || typeof app.setLoginItemSettings !== 'function') {
      return { ok: false, error: 'Login item API unavailable' };
    }
    try {
      if (platform === 'win32') {
        app.setLoginItemSettings({
          openAtLogin: Boolean(enabled),
          path: execPath,
          args: [AUTOSTART_FLAG],
        });
        return { ok: true };
      }
      if (platform === 'darwin') {
        app.setLoginItemSettings({
          openAtLogin: Boolean(enabled),
          openAsHidden: false,
        });
        return { ok: true };
      }
      return { ok: false, error: `Unsupported platform: ${platform}` };
    } catch (error) {
      return { ok: false, error: error instanceof Error ? error.message : String(error) };
    }
  }

  function readOsStatus() {
    if (!canTouchOsRegistration()) {
      return { registered: false, systemBlocked: false, needsPathHeal: false };
    }
    return platform === 'linux' ? readLinuxOsStatus() : readElectronOsStatus();
  }

  function applyOsSetting(enabled) {
    if (!canTouchOsRegistration()) {
      // Development mode: persist preference only without polluting OS startup entries.
      return { ok: true, skippedDev: true };
    }
    return platform === 'linux' ? applyLinuxOsSetting(enabled) : applyElectronOsSetting(enabled);
  }

  function getState() {
    if (!isSupportedPlatform()) {
      return { supported: false, enabled: false, systemBlocked: false, platform, arch };
    }
    const prefs = readJsonPreferences(getPreferencesPath(), fs);
    const hasSavedPref = typeof prefs.auto_launch === 'boolean';
    const desired = hasSavedPref ? prefs.auto_launch : loadDefaultAutoLaunch();
    if (!canTouchOsRegistration()) {
      return {
        supported: true,
        enabled: desired,
        systemBlocked: false,
        devMode: true,
        platform,
        arch,
      };
    }
    const osStatus = readOsStatus();
    return {
      supported: true,
      enabled: osStatus.systemBlocked ? false : (desired ? osStatus.registered : false),
      systemBlocked: osStatus.systemBlocked,
      devMode: false,
      platform,
      arch,
    };
  }

  function setEnabled(enabled) {
    if (!isSupportedPlatform()) {
      return { ok: false, enabled: false, error: `Unsupported platform: ${platform}` };
    }
    const target = Boolean(enabled);
    const applied = applyOsSetting(target);
    if (!applied.ok) {
      const current = getState();
      return { ok: false, enabled: current.enabled, error: applied.error || 'Failed to update auto-launch' };
    }
    try {
      updateJsonPreferences(
        getPreferencesPath(),
        { auto_launch: target, auto_launch_initialized: true },
        fs,
      );
    } catch (error) {
      return {
        ok: false,
        enabled: target,
        error: error instanceof Error ? error.message : String(error),
      };
    }
    const next = getState();
    return {
      ok: true,
      enabled: next.enabled,
      systemBlocked: next.systemBlocked,
      devMode: next.devMode,
    };
  }

  /**
   * Reconcile launch-at-login once during app startup:
   * 1. Fresh install (auto_launch unset in preferences): apply workpal-defaults.json (default true)
   *    and persist the choice so subsequent user disable actions are never overridden on upgrade.
   * 2. Existing install with auto_launch === true: heal executable/launcher path after upgrades
   *    (unless the user explicitly disabled the entry in OS startup manager).
   * 3. Existing install with auto_launch === false: never re-enable.
   */
  function reconcileOnStartup() {
    if (!isSupportedPlatform()) {
      return { action: 'unsupported', enabled: false };
    }
    const prefPath = getPreferencesPath();
    const prefs = readJsonPreferences(prefPath, fs);
    const hasSavedPref = typeof prefs.auto_launch === 'boolean';

    if (!hasSavedPref) {
      const defaultEnabled = loadDefaultAutoLaunch();
      const applied = applyOsSetting(defaultEnabled);
      try {
        updateJsonPreferences(
          prefPath,
          { auto_launch: defaultEnabled, auto_launch_initialized: true },
          fs,
        );
      } catch (error) {
        console.error('[electron] failed to persist initial auto_launch preference', error);
      }
      return {
        action: applied.ok ? 'initialized' : 'init_failed',
        enabled: defaultEnabled,
        error: applied.error,
      };
    }

    if (prefs.auto_launch === true && canTouchOsRegistration()) {
      const osStatus = readOsStatus();
      if (!osStatus.systemBlocked && (!osStatus.registered || osStatus.needsPathHeal)) {
        const healed = applyOsSetting(true);
        return {
          action: healed.ok ? 'healed' : 'heal_failed',
          enabled: healed.ok,
          error: healed.error,
        };
      }
    }

    return { action: 'preserved', enabled: prefs.auto_launch };
  }

  return {
    AUTOSTART_FLAG,
    isSupportedPlatform,
    isAutostartLaunch,
    loadDefaultAutoLaunch,
    getState,
    setEnabled,
    reconcileOnStartup,
  };
}

module.exports = {
  AUTOSTART_FLAG,
  LINUX_AUTOSTART_FILENAME,
  LINUX_LAUNCHER_FILENAME,
  createAutoLaunchManager,
  readJsonPreferences,
  updateJsonPreferences,
  escapeDesktopExecArg,
  resolveLinuxExecPath,
  buildLinuxDesktopEntry,
  parseLinuxDesktopEntry,
};
