'use strict';

/**
 * Isolated Electron WebContentsView manager for Genesis WorkPal personal workbench.
 *
 * Supports:
 * - Multi-tab embedded WebContentsView lifecycle with shared SSO partition
 * - Seamless zero-reload popout <-> embedded migration (same WebContentsView)
 * - Overlay-safe viewport suspension + capturePage thumbnail to prevent native z-index occlusion
 * - LRU hibernation beyond MAX_LIVE_VIEWS to bound desktop memory
 * - Full partition storage cleanup on Genesis logout / organization switch
 */

const fs = require('node:fs');
const { inspectPager, inspectTargets, validTarget, validLayout } = require('./workbench_targets.cjs');
const {
  induceSimilarLocator,
  collectSimilarCandidatesDom,
  automationScript,
  scanTablePageDom,
  execAutomationStepDom,
  observeCandidatesDom,
  setExecutionMaskDom,
  readMaskControlDom,
} = require('./workbench_automation_dom.cjs');
const { observe, interactionAvailability } = require('./workbench_handoff.cjs');
const { createRecorder } = require('./workbench_recording.cjs');
const os = require('node:os');
const path = require('node:path');
const { randomUUID } = require('node:crypto');
const {
  hasLiveLease,
  webContentsCanGoBack,
  webContentsCanGoForward,
  webContentsGoBack,
  webContentsGoForward,
  getCachedDevToolsTargetId,
  resolveDevToolsTargetId,
} = require('./browser_panels.cjs');

const WORKBENCH_PARTITION = 'persist:genesis-workbench';
const SESSION_COOKIE_TTL_SECONDS = 30 * 24 * 60 * 60;
const COOKIE_FLUSH_DEBOUNCE_MS = 800;
const SESSION_STORAGE_FILENAME = 'workbench-session-storage.enc';
const SESSION_STORAGE_SAVE_DEBOUNCE_MS = 1000;
const MAX_SESSION_STORAGE_ORIGINS = 100;
const MAX_SESSION_STORAGE_ORIGIN_CHARS = 256 * 1024;
const MAX_SESSION_STORAGE_TOTAL_CHARS = 2 * 1024 * 1024;
const MAX_LIVE_VIEWS = 5;
const MAX_UNDO_SNAPSHOTS = 10;
const MAX_FILL_ITEMS = 60;
const MAX_INTERACTIVE_ELEMENTS = 80;
const MAX_FRAMES_PER_PAGE = 12;
const MAX_SCREENSHOT_DATA_URL_CHARS = 700_000;
const MAX_WAIT_ACTION_MS = 3000;
const MAX_CAPTURED_APIS = 30;
const MAX_SINGLE_API_BYTES = 2 * 1024 * 1024;
const MAX_PAGINATED_PAGES = 50;
const MAX_PAGINATED_ITEMS = 10000;
const MIN_PAGINATED_DELAY_MS = 200;
const ALLOWED_PAGE_PARAM_KEYS = new Set([
  'page',
  'pagenum',
  'page_num',
  'pageno',
  'page_no',
  'current',
  'currentpage',
  'current_page',
  'pageindex',
  'page_index',
  'offset',
  'cursor',
]);

function listTargetFrames(contents) {
  if (!contents || (typeof contents.isDestroyed === 'function' && contents.isDestroyed())) {
    return [];
  }
  const subtree = contents.mainFrame && Array.isArray(contents.mainFrame.framesInSubtree)
    ? contents.mainFrame.framesInSubtree.filter(f => f && typeof f.executeJavaScript === 'function')
    : [];
  if (subtree.length > 0) {
    return subtree.slice(0, MAX_FRAMES_PER_PAGE);
  }
  return typeof contents.executeJavaScript === 'function' ? [contents] : [];
}

async function captureVisualScreenshot(contents) {
  if (!contents || typeof contents.capturePage !== 'function') return null;
  try {
    let image = await contents.capturePage();
    if (!image || (typeof image.isEmpty === 'function' && image.isEmpty())) return null;
    if (typeof image.getSize === 'function' && typeof image.resize === 'function') {
      const size = image.getSize();
      if (size && size.width > 1280) {
        image = image.resize({ width: 1280, quality: 'good' });
      }
    }
    let dataUrl = '';
    if (typeof image.toJPEG === 'function') {
      dataUrl = `data:image/jpeg;base64,${image.toJPEG(72).toString('base64')}`;
    } else if (typeof image.toDataURL === 'function') {
      dataUrl = image.toDataURL();
    }
    if (!dataUrl || dataUrl.length > MAX_SCREENSHOT_DATA_URL_CHARS) return null;
    return dataUrl;
  } catch {
    return null;
  }
}

function safeJsonArg(value) {
  return JSON.stringify(value)
    .replace(/\u2028/g, '\\u2028')
    .replace(/\u2029/g, '\\u2029');
}

function parseSafeWebUrl(rawUrl) {
  let parsed;
  try {
    parsed = new URL(String(rawUrl || '').trim());
  } catch {
    throw new Error('Invalid workbench URL');
  }
  if (!['http:', 'https:'].includes(parsed.protocol)) {
    throw new Error('Only http and https URLs are allowed in workbench');
  }
  if (!parsed.hostname || parsed.username || parsed.password) {
    throw new Error('Workbench URL must have a valid host without embedded credentials');
  }
  return parsed;
}

function isCompatiblePinnedOrigin(rawUrl, pinnedOrigin) {
  if (!pinnedOrigin) return true;
  try {
    const parsed = parseSafeWebUrl(rawUrl);
    if (parsed.origin === pinnedOrigin) return true;
    const pinned = new URL(pinnedOrigin);
    if (parsed.protocol === 'http:' && pinned.protocol === 'https:') return false;
    const parsedPort = parsed.port || (parsed.protocol === 'https:' ? '443' : '80');
    const pinnedPort = pinned.port || (pinned.protocol === 'https:' ? '443' : '80');
    const defaultPortUpgrade = parsed.protocol === 'https:' && pinned.protocol === 'http:'
      && parsedPort === '443' && pinnedPort === '80';
    if (parsedPort !== pinnedPort && !defaultPortUpgrade) return false;
    const stripWww = host => (host.startsWith('www.') ? host.slice(4) : host);
    return stripWww(parsed.hostname.toLowerCase()) === stripWww(pinned.hostname.toLowerCase());
  } catch {
    return false;
  }
}

function normalizeBounds(bounds) {
  if (!bounds || typeof bounds !== 'object') return null;
  const x = Math.max(0, Math.round(Number(bounds.x) || 0));
  const y = Math.max(0, Math.round(Number(bounds.y) || 0));
  const width = Math.max(0, Math.round(Number(bounds.width) || 0));
  const height = Math.max(0, Math.round(Number(bounds.height) || 0));
  if (width < 20 || height < 20) return null;
  return { x, y, width, height };
}

function buildPersistentCookieDetails(
  cookie,
  ttlSeconds = SESSION_COOKIE_TTL_SECONDS,
  nowSeconds = Math.floor(Date.now() / 1000),
) {
  if (!cookie || !cookie.session || !cookie.domain || !cookie.name) return null;
  const rawDomain = String(cookie.domain);
  const cleanHost = rawDomain.replace(/^\./, '');
  if (!cleanHost) return null;
  const urlHost = cleanHost.includes(':') && !cleanHost.startsWith('[') ? `[${cleanHost}]` : cleanHost;
  const cookiePath = cookie.path && String(cookie.path).startsWith('/') ? String(cookie.path) : '/';
  const secure = Boolean(cookie.secure);
  const details = {
    url: `${secure ? 'https' : 'http'}://${urlHost}${cookiePath}`,
    name: String(cookie.name),
    value: String(cookie.value ?? ''),
    path: cookiePath,
    secure,
    httpOnly: Boolean(cookie.httpOnly),
    expirationDate: nowSeconds + ttlSeconds,
  };
  // Preserve host-only cookies (including __Host-* cookies) by omitting `domain` when hostOnly is true.
  if (!cookie.hostOnly) {
    details.domain = rawDomain;
  }
  if (
    cookie.sameSite === 'lax'
    || cookie.sameSite === 'strict'
    || cookie.sameSite === 'unspecified'
    || (cookie.sameSite === 'no_restriction' && secure)
  ) {
    details.sameSite = cookie.sameSite;
  }
  return details;
}

function normalizeHttpOrigin(rawOrigin) {
  try {
    const parsed = new URL(String(rawOrigin || '').trim());
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return '';
    return parsed.origin && parsed.origin !== 'null' ? parsed.origin : '';
  } catch {
    return '';
  }
}

function createWorkbenchViews({
  BaseWindow,
  View = null,
  WebContentsView,
  session,
  shell,
  screen = null,
  Menu = null,
  safeStorage = null,
  getUserDataDir = null,
  sessionPreloadPath = '',
  getOwner,
  getIcon,
  onStateChanged,
  onSelectionAction = null,
  onAutomationInterrupt = null,
  onViewFocused = null,
  onToggleDrawerShortcut = null,
}) {
  /** @type {Map<string, any>} */
  const entries = new Map();
  /** @type {Map<string, { url: string, title: string }>} */
  const registeredCatalogApps = new Map();
  let ownerCloseBound = false;
  // Native clipping host for embedded tabs so the overlay AI drawer can float over
  // the right edge without shrinking the business page's layout width (window.innerWidth).
  let embeddedClipHost = null;
  let embeddedClipHostOwner = null;

  // Persistent session cookie & encrypted origin sessionStorage state for WORKBENCH_PARTITION.
  let partitionGeneration = 0;
  let partitionBlocked = false;
  let clearingPartition = null;
  const cookieWrites = new Set();
  let cookiePersistenceInstalled = false;
  let cookieFlushTimer = null;
  const promotingCookies = new Set();
  /** @type {Map<string, Record<string, string>>} */
  const originSessionStorage = new Map();
  let sessionStorageLoaded = false;
  let sessionStorageDirty = false;
  let sessionStorageSaveTimer = null;

  const canEncryptSessionStorage = () => {
    try {
      return Boolean(
        safeStorage
        && typeof safeStorage.isEncryptionAvailable === 'function'
        && safeStorage.isEncryptionAvailable()
        && typeof safeStorage.encryptString === 'function'
        && typeof safeStorage.decryptString === 'function',
      );
    } catch {
      return false;
    }
  };

  const resolveSessionStorageFilePath = () => {
    if (typeof getUserDataDir !== 'function') return '';
    try {
      const dir = String(getUserDataDir() || '').trim();
      return dir ? path.join(dir, SESSION_STORAGE_FILENAME) : '';
    } catch {
      return '';
    }
  };

  const ensureSessionStorageLoaded = () => {
    if (sessionStorageLoaded) return;
    sessionStorageLoaded = true;
    const filePath = resolveSessionStorageFilePath();
    if (!filePath || !canEncryptSessionStorage()) return;
    try {
      if (!fs.existsSync(filePath)) return;
      const encrypted = fs.readFileSync(filePath);
      if (!encrypted || encrypted.length === 0) return;
      const plain = safeStorage.decryptString(encrypted);
      const parsed = JSON.parse(plain);
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return;
      for (const [rawOrigin, rawEntries] of Object.entries(parsed)) {
        const origin = normalizeHttpOrigin(rawOrigin);
        if (!origin || !rawEntries || typeof rawEntries !== 'object' || Array.isArray(rawEntries)) continue;
        const cleanEntries = {};
        for (const [k, v] of Object.entries(rawEntries)) {
          if (typeof k === 'string' && typeof v === 'string') {
            cleanEntries[k] = v;
          }
        }
        if (Object.keys(cleanEntries).length > 0) {
          originSessionStorage.set(origin, cleanEntries);
        }
      }
    } catch {
      // Ignore corrupt or undecryptable snapshot; start clean.
    }
  };

  const persistSessionStorageSync = () => {
    if (sessionStorageSaveTimer) {
      clearTimeout(sessionStorageSaveTimer);
      sessionStorageSaveTimer = null;
    }
    if (!sessionStorageDirty) return;
    sessionStorageDirty = false;
    const filePath = resolveSessionStorageFilePath();
    if (!filePath || !canEncryptSessionStorage()) return;
    try {
      if (originSessionStorage.size === 0) {
        if (fs.existsSync(filePath)) fs.unlinkSync(filePath);
        return;
      }
      const payload = Object.fromEntries(originSessionStorage.entries());
      const encrypted = safeStorage.encryptString(JSON.stringify(payload));
      fs.mkdirSync(path.dirname(filePath), { recursive: true });
      const tmpPath = `${filePath}.tmp`;
      fs.writeFileSync(tmpPath, encrypted);
      fs.renameSync(tmpPath, filePath);
    } catch {
      // Best-effort persistence; never crash main process.
    }
  };

  const scheduleSessionStorageSave = () => {
    sessionStorageDirty = true;
    if (sessionStorageSaveTimer) clearTimeout(sessionStorageSaveTimer);
    sessionStorageSaveTimer = setTimeout(() => {
      sessionStorageSaveTimer = null;
      persistSessionStorageSync();
    }, SESSION_STORAGE_SAVE_DEBOUNCE_MS);
    if (typeof sessionStorageSaveTimer.unref === 'function') {
      sessionStorageSaveTimer.unref();
    }
  };

  const enforceSessionStorageQuota = () => {
    while (originSessionStorage.size > MAX_SESSION_STORAGE_ORIGINS) {
      const oldestKey = originSessionStorage.keys().next().value;
      if (!oldestKey) break;
      originSessionStorage.delete(oldestKey);
    }
    let totalChars = 0;
    for (const entriesObj of originSessionStorage.values()) {
      totalChars += JSON.stringify(entriesObj).length;
    }
    while (totalChars > MAX_SESSION_STORAGE_TOTAL_CHARS && originSessionStorage.size > 1) {
      const oldestKey = originSessionStorage.keys().next().value;
      if (!oldestKey) break;
      const removed = originSessionStorage.get(oldestKey);
      originSessionStorage.delete(oldestKey);
      totalChars -= JSON.stringify(removed || {}).length;
    }
  };

  const isNonSandboxWorkbenchSender = webContents => {
    if (!webContents) return false;
    for (const entry of entries.values()) {
      if (!entry.sandbox && entry.view && entry.view.webContents === webContents) {
        return true;
      }
    }
    return false;
  };

  const handleSessionStorageLoad = (sender, rawOrigin) => {
    if (!isNonSandboxWorkbenchSender(sender)) return {};
    const origin = normalizeHttpOrigin(rawOrigin);
    if (!origin) return {};
    const senderUrl = typeof sender.getURL === 'function' ? sender.getURL() : '';
    const senderOrigin = normalizeHttpOrigin(senderUrl);
    if (senderOrigin && senderOrigin !== origin) return {};
    ensureSessionStorageLoaded();
    const saved = originSessionStorage.get(origin);
    return saved ? { ...saved } : {};
  };

  const handleSessionStorageSave = (sender, payload) => {
    if (!isNonSandboxWorkbenchSender(sender)) return false;
    const origin = normalizeHttpOrigin(payload && payload.origin);
    if (!origin) return false;
    const senderUrl = typeof sender.getURL === 'function' ? sender.getURL() : '';
    const senderOrigin = normalizeHttpOrigin(senderUrl);
    if (senderOrigin && senderOrigin !== origin) return false;
    ensureSessionStorageLoaded();
    const rawEntries = payload && payload.entries;
    if (!rawEntries || typeof rawEntries !== 'object' || Array.isArray(rawEntries)) return false;
    const cleanEntries = {};
    let originChars = 0;
    for (const [k, v] of Object.entries(rawEntries)) {
      if (typeof k !== 'string' || typeof v !== 'string') continue;
      if (originChars + k.length + v.length > MAX_SESSION_STORAGE_ORIGIN_CHARS) break;
      cleanEntries[k] = v;
      originChars += k.length + v.length;
    }
    if (Object.keys(cleanEntries).length === 0) {
      if (originSessionStorage.delete(origin)) {
        scheduleSessionStorageSave();
      }
      return true;
    }
    // Refresh LRU order by re-inserting at map tail.
    originSessionStorage.delete(origin);
    originSessionStorage.set(origin, cleanEntries);
    enforceSessionStorageQuota();
    scheduleSessionStorageSave();
    return true;
  };

  const scheduleCookieFlush = targetSession => {
    if (!targetSession?.cookies || typeof targetSession.cookies.flushStore !== 'function') return;
    if (cookieFlushTimer) clearTimeout(cookieFlushTimer);
    cookieFlushTimer = setTimeout(() => {
      cookieFlushTimer = null;
      void Promise.resolve(targetSession.cookies.flushStore()).catch(() => {});
    }, COOKIE_FLUSH_DEBOUNCE_MS);
    if (typeof cookieFlushTimer.unref === 'function') {
      cookieFlushTimer.unref();
    }
  };

  const promoteSessionCookie = (targetSession, cookie) => {
    if (!targetSession?.cookies || typeof targetSession.cookies.set !== 'function') return;
    const details = buildPersistentCookieDetails(cookie);
    if (!details) return;
    const dedupKey = `${cookie.domain}|${cookie.path || '/'}|${cookie.name}|${cookie.value ?? ''}`;
    if (promotingCookies.has(dedupKey)) return;
    promotingCookies.add(dedupKey);
    const pending = Promise.resolve(targetSession.cookies.set(details))
      .then(() => {
        scheduleCookieFlush(targetSession);
      })
      .catch(() => {
        // Ignore cookies rejected by Chromium policy or racing navigation teardown.
      })
      .finally(() => {
        promotingCookies.delete(dedupKey);
        cookieWrites.delete(pending);
      });
    cookieWrites.add(pending);
  };

  const ensureSessionPersistence = () => {
    ensureSessionStorageLoaded();
    if (cookiePersistenceInstalled) return true;
    const targetSession = session.fromPartition(WORKBENCH_PARTITION);
    if (!targetSession?.cookies || typeof targetSession.cookies.on !== 'function') return false;
    cookiePersistenceInstalled = true;
    targetSession.cookies.on('changed', (_event, cookie, _cause, removed) => {
      scheduleCookieFlush(targetSession);
      if (partitionBlocked || removed || !cookie || !cookie.session) return;
      promoteSessionCookie(targetSession, cookie);
    });
    if (typeof targetSession.cookies.get === 'function') {
      const generation = partitionGeneration;
      void Promise.resolve(targetSession.cookies.get({}))
        .then(allCookies => {
          if (partitionBlocked || generation !== partitionGeneration || !Array.isArray(allCookies)) return;
          for (const cookie of allCookies) {
            if (cookie && cookie.session) {
              promoteSessionCookie(targetSession, cookie);
            }
          }
        })
        .catch(() => {});
    }
    return true;
  };

  const flushSessionPersistence = async () => {
    // Capture live sessionStorage from open non-sandbox views before app exit.
    const liveCaptures = [];
    for (const entry of entries.values()) {
      if (entry.sandbox || !entry.view || entry.view.webContents.isDestroyed()) continue;
      const contents = entry.view.webContents;
      if (typeof contents.isLoadingMainFrame === 'function' && contents.isLoadingMainFrame()) continue;
      const url = typeof contents.getURL === 'function' ? contents.getURL() : '';
      const origin = normalizeHttpOrigin(url);
      if (!origin || typeof contents.executeJavaScript !== 'function') continue;
      liveCaptures.push(
        Promise.race([
          contents.executeJavaScript(`(() => {
            const out = {};
            for (let i = 0; i < window.sessionStorage.length; i += 1) {
              const k = window.sessionStorage.key(i);
              if (typeof k === 'string') {
                const v = window.sessionStorage.getItem(k);
                if (typeof v === 'string') out[k] = v;
              }
            }
            return out;
          })()`),
          new Promise(resolve => setTimeout(() => resolve(null), 350)),
        ])
          .then(captured => {
            if (captured && typeof captured === 'object' && !Array.isArray(captured)) {
              handleSessionStorageSave(contents, { origin, entries: captured });
            }
          })
          .catch(() => {}),
      );
    }
    if (liveCaptures.length > 0) {
      await Promise.allSettled(liveCaptures);
    }
    persistSessionStorageSync();
    if (cookieFlushTimer) {
      clearTimeout(cookieFlushTimer);
      cookieFlushTimer = null;
    }
    const targetSession = session.fromPartition(WORKBENCH_PARTITION);
    try {
      if (targetSession?.cookies && typeof targetSession.cookies.flushStore === 'function') {
        await targetSession.cookies.flushStore();
      }
    } catch {
      // Ignore flush error during shutdown.
    }
    try {
      if (targetSession && typeof targetSession.flushStorageData === 'function') {
        targetSession.flushStorageData();
      }
    } catch {
      // Ignore storage flush error during shutdown.
    }
    return true;
  };

  const resolveRunsBaseDir = () => {
    const dataDir = String(process.env.JIUWENSWARM_DATA_DIR || '').trim();
    const homeDir = String(process.env.JIUWENSWARM_HOME || '').trim() || os.homedir();
    const root = dataDir ? path.resolve(dataDir) : path.join(homeDir, '.jiuwenswarm');
    return path.join(root, 'profile', 'workbench', 'runs');
  };

  const registerCatalogApps = apps => {
    if (!Array.isArray(apps)) return 0;
    let count = 0;
    for (const item of apps) {
      if (!item || typeof item !== 'object') continue;
      const appId = String(item.app_id || item.appId || '').trim();
      const rawUrl = String(item.url || '').trim();
      if (!appId || !rawUrl) continue;
      try {
        const parsed = parseSafeWebUrl(rawUrl);
        registeredCatalogApps.set(appId, {
          url: parsed.href,
          title: String(item.name || item.title || '').trim(),
        });
        count += 1;
      } catch {
        // Ignore invalid catalog URLs.
      }
    }
    return count;
  };

  const serializeEntry = (tabId, entry) => {
    const contents = entry.view && !entry.view.webContents.isDestroyed() ? entry.view.webContents : null;
    return {
      tabId,
      appId: entry.appId,
      title: entry.title || '',
      url: (contents ? contents.getURL() : '') || entry.lastUrl || '',
      loading: Boolean(entry.loading),
      embedded: Boolean(entry.embedded),
      visible: Boolean(entry.visible),
      alwaysOnTop: Boolean(entry.alwaysOnTop && !entry.embedded),
      hibernated: !contents,
      sandbox: Boolean(entry.sandbox),
      pinnedOrigin: entry.pinnedOrigin || null,
      source: entry.source || 'personal',
      canGoBack: webContentsCanGoBack(contents),
      canGoForward: webContentsCanGoForward(contents),
      lastActiveAt: entry.lastActiveAt || 0,
    };
  };

  const emitState = (tabId, entry) => {
    if (typeof onStateChanged === 'function') {
      try {
        onStateChanged(serializeEntry(tabId, entry));
      } catch {
        // Ignore renderer teardown races.
      }
    }
  };

  const resizeStandaloneWindow = entry => {
    if (entry.embedded || !entry.window || entry.window.isDestroyed() || !entry.view) return;
    const { width, height } = entry.window.getContentBounds();
    entry.view.setBounds({ x: 0, y: 0, width: Math.max(0, width), height: Math.max(0, height) });
  };

  const ensureEmbeddedHost = owner => {
    if (!owner || owner.isDestroyed()) return null;
    if (typeof View !== 'function') return owner.contentView;
    if (embeddedClipHost && embeddedClipHostOwner === owner) {
      return embeddedClipHost;
    }
    embeddedClipHost = new View();
    embeddedClipHostOwner = owner;
    owner.contentView.addChildView(embeddedClipHost);
    embeddedClipHost.setVisible(false);
    return embeddedClipHost;
  };

  const detachViewFromContainers = entry => {
    if (!entry.view) return;
    const owner = getOwner();
    try {
      if (embeddedClipHost) {
        embeddedClipHost.removeChildView(entry.view);
      }
    } catch {
      // View may not be attached to embedded clip host.
    }
    try {
      if (owner && !owner.isDestroyed()) {
        owner.contentView.removeChildView(entry.view);
      }
    } catch {
      // View may not be attached to owner.
    }
    try {
      if (entry.window && !entry.window.isDestroyed()) {
        entry.window.contentView.removeChildView(entry.view);
      }
    } catch {
      // View may not be attached to standalone window.
    }
  };

  const hibernateEntry = (tabId, entry) => {
    if (!entry.view) return;
    const contents = entry.view.webContents;
    if (contents && !contents.isDestroyed()) {
      const currentUrl = contents.getURL();
      if (currentUrl) {
        try {
          if (['http:', 'https:'].includes(new URL(currentUrl).protocol)) {
            entry.lastUrl = currentUrl;
          }
        } catch {
          // Ignore malformed transient URLs during hibernation.
        }
      }
    }
    detachViewFromContainers(entry);
    if (contents && !contents.isDestroyed()) {
      try {
        contents.close({ waitForBeforeUnload: false });
      } catch {
        // Ignore close errors during eviction.
      }
    }
    entry.view = null;
    entry.visible = false;
    entry.loading = false;
    emitState(tabId, entry);
  };

  const pruneDeadLeases = entry => {
    if (!entry || !entry.leases) return false;
    const alive = hasLiveLease(entry);
    if (entry.leaseMeta) {
      for (const id of [...entry.leaseMeta.keys()]) {
        if (!entry.leases.has(id)) {
          entry.leaseMeta.delete(id);
        }
      }
    }
    return alive;
  };

  const enforceLiveViewBudget = preserveTabId => {
    const live = [...entries.entries()]
      .filter(
        ([id, item]) =>
          id !== preserveTabId
          && item.view
          && item.embedded
          && !item.visible
          && !item.recording
          && !item.aiActive
          && !pruneDeadLeases(item),
      )
      .sort(([, a], [, b]) => (a.lastActiveAt || 0) - (b.lastActiveAt || 0));
    let totalLive = [...entries.values()].filter(item => Boolean(item.view)).length;
    for (const [candidateId, candidate] of live) {
      if (totalLive <= MAX_LIVE_VIEWS) break;
      hibernateEntry(candidateId, candidate);
      totalLive -= 1;
    }
  };

  const attachViewListeners = (tabId, entry, view) => {
    const contents = view.webContents;
    const allowPinnedNavigation = rawUrl => isCompatiblePinnedOrigin(rawUrl, entry.pinnedOrigin);
    const enforcePinnedNavigation = (event, url) => {
      if (!allowPinnedNavigation(url)) event.preventDefault();
    };
    if (entry.pinnedOrigin) {
      contents.on('will-navigate', enforcePinnedNavigation);
      contents.on('will-redirect', enforcePinnedNavigation);
    }
    contents.setWindowOpenHandler(({ url }) => {
      if (entry.recording) entry.recording.gap('popup');
      try {
        const parsed = parseSafeWebUrl(url);
        if (!allowPinnedNavigation(parsed.href)) return { action: 'deny' };
        // Same-site popups stay inside the tab; external oauth/docs can load smoothly.
        void contents.loadURL(parsed.href).catch(() => {});
      } catch {
        // Block non-http(s) popup protocols.
      }
      return { action: 'deny' };
    });

    contents.on('did-start-loading', () => {
      entry.loading = true;
      emitState(tabId, entry);
    });
    contents.on('did-stop-loading', () => {
      entry.loading = false;
      const current = contents.getURL();
      if (current) entry.lastUrl = current;
      const pageTitle = contents.getTitle();
      if (pageTitle && !entry.explicitTitle) {
        entry.title = pageTitle;
      }
      emitState(tabId, entry);
    });
    contents.on('will-navigate', () => {
      if (entry.recording) void entry.recording.tick();
    });
    contents.on('render-process-gone', () => {
      if (entry.recording) entry.recording.gap('closed');
    });
    function invalidateFillGuards() {
      entry.picker?.cancel();
      entry.fillNavigationRevision = (entry.fillNavigationRevision || 0) + 1;
      entry.fillGuards?.clear();
      entry.clickApproval?.clear();
    }
    contents.on('did-start-navigation', invalidateFillGuards);
    contents.on('dom-ready', () => {
      void injectNetworkTapIntoEntry(entry).catch(() => {});
      if (entry.recording) {
        void entry.recording.tick();
      }
    });
    contents.on('did-navigate', (_event, url) => {
      invalidateFillGuards();
      if (url) entry.lastUrl = url;
      entry.undoStack = [];
      emitState(tabId, entry);
    });
    contents.on('did-finish-load', () => {
      if (entry.handoffOrigin && contents.getURL().startsWith(entry.handoffOrigin + '/')) {
        void observe(contents).then(proof => {
          if (entry.view !== view || contents.isDestroyed()) return;
          if (['sign_in', 'verification'].includes(proof.state)) {
            void contents.executeJavaScript(`(() => {
              window.__genesisApiPaused = true;
              window.__genesisApiRing = [];
              window.__genesisApiReplayTemplates?.clear();
            })()`).catch(() => {});
          }
          if (entry.handoff) return;
          if (proof.state === 'ready') entry.lastBusinessPage = proof;
          else if (proof.state === 'not_ready') entry.lastBusinessPage = null;
        }).catch(() => {});
      }
      void injectNetworkTapIntoEntry(entry).catch(() => {});
      if (entry.recording) {
        void entry.recording.tick();
      }
      if (entry.aiActive) {
        void injectAiActiveFrameStyle(entry, true).catch(() => {});
      }
    });
    contents.on('did-navigate-in-page', (_event, url) => {
      invalidateFillGuards();
      if (url) entry.lastUrl = url;
      emitState(tabId, entry);
    });
    if (typeof contents.on === 'function') {
      contents.on('focus', () => {
        if (entry.embedded && entry.visible && typeof onViewFocused === 'function') {
          try {
            onViewFocused({ tabId, timestamp: Date.now() });
          } catch {
            // Ignore renderer teardown races.
          }
        }
      });
      contents.on('before-input-event', (event, input) => {
        const key = String(input?.key || '');
        const type = String(input?.type || '');
        if (type === 'mouseDown' && entry.embedded && entry.visible && typeof onViewFocused === 'function') {
          try {
            onViewFocused({ tabId, timestamp: Date.now() });
          } catch {
            // Ignore renderer teardown races.
          }
        }
        if (
          type === 'keyDown'
          && input?.alt
          && !input?.control
          && !input?.meta
          && key.toLowerCase() === 'k'
          && typeof onToggleDrawerShortcut === 'function'
        ) {
          if (event && typeof event.preventDefault === 'function') {
            event.preventDefault();
          }
          try {
            onToggleDrawerShortcut({ tabId, timestamp: Date.now() });
          } catch {
            // Ignore renderer teardown races.
          }
          return;
        }
        if (!entry.aiActive) return;
        if (type === 'keyDown' && key === 'Escape') {
          entry.aiActive = false;
          void injectAiActiveFrameStyle(entry, false).catch(() => {});
          if (typeof onAutomationInterrupt === 'function') {
            try {
              onAutomationInterrupt({ tabId, reason: 'escape_key', timestamp: Date.now() });
            } catch {
              // Ignore renderer teardown races.
            }
          }
        }
      });
    }
    contents.on('page-title-updated', (_event, title) => {
      if (title && !entry.explicitTitle) {
        entry.title = title;
        emitState(tabId, entry);
      }
    });
    if (Menu && typeof Menu.buildFromTemplate === 'function') {
      contents.on('context-menu', (_event, params) => {
        const selectionText = String(params?.selectionText || '').trim();
        const pageUrl = contents.getURL() || entry.lastUrl || '';
        const template = [];
        if (selectionText && typeof onSelectionAction === 'function') {
          template.push(
            {
              label: '✨ 问 WorkPal AI 助手（审阅 / 解读）',
              click: () => onSelectionAction({ tabId, action: 'ask_ai', selectionText: selectionText.slice(0, 3000), pageUrl }),
            },
            {
              label: '⚡ 用选中内容辅助填表',
              click: () => onSelectionAction({ tabId, action: 'fill_with_selection', selectionText: selectionText.slice(0, 3000), pageUrl }),
            },
            {
              label: '🚀 升级为多智能体任务',
              click: () => onSelectionAction({ tabId, action: 'escalate_task', selectionText: selectionText.slice(0, 3000), pageUrl }),
            },
            { type: 'separator' },
            { label: '复制', role: 'copy' },
          );
        } else {
          template.push(
            { label: '刷新页面', click: () => contents.reload() },
            { label: '返回', enabled: webContentsCanGoBack(contents), click: () => webContentsGoBack(contents) },
          );
        }
        try {
          const menu = Menu.buildFromTemplate(template);
          const owner = entry.embedded ? getOwner() : entry.window;
          menu.popup({ window: owner && !owner.isDestroyed() ? owner : undefined });
        } catch {
          // Ignore popup race on destroyed window.
        }
      });
    }
  };

  const ensureViewAttached = (tabId, entry) => {
    if (entry.view && !entry.view.webContents.isDestroyed()) return entry.view;
    if (!entry.sandbox) {
      ensureSessionPersistence();
    }
    const partition = entry.sandbox ? `workbench-sandbox-${encodeURIComponent(tabId)}` : WORKBENCH_PARTITION;
    const webPreferences = {
      partition,
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    };
    if (!entry.sandbox && sessionPreloadPath && fs.existsSync(sessionPreloadPath)) {
      webPreferences.preload = sessionPreloadPath;
    }
    const view = new WebContentsView({ webPreferences });
    entry.view = view;
    entry.handoff = null;
    entry.lastBusinessPage = null;
    attachViewListeners(tabId, entry, view);
    syncBackgroundThrottling(entry);
    if (typeof view.webContents.getOrCreateDevToolsTargetId !== 'function') {
      void resolveDevToolsTargetId(view.webContents);
    }
    const owner = getOwner();
    if (entry.embedded) {
      const host = ensureEmbeddedHost(owner);
      if (host) {
        host.addChildView(view);
        view.setVisible(false);
      }
    } else if (entry.window && !entry.window.isDestroyed()) {
      entry.window.contentView.addChildView(view);
      resizeStandaloneWindow(entry);
    }
    return view;
  };

  const reembedFromStandaloneWindow = (tabId, entry, win) => {
    if (entries.get(tabId) !== entry) return false;
    const owner = getOwner();
    if (!owner || owner.isDestroyed()) return false;
    if (entry.embedded) return true;
    const liveView = entry.view && !entry.view.webContents.isDestroyed() ? entry.view : null;
    if (liveView) {
      liveView.setVisible(false);
      try {
        if (win && !win.isDestroyed()) {
          win.contentView.removeChildView(liveView);
        }
      } catch {
        // View may already be detached from the closing standalone window.
      }
      detachViewFromContainers(entry);
      const host = ensureEmbeddedHost(owner);
      if (host) {
        host.addChildView(liveView);
      }
    } else {
      entry.view = null;
    }
    entry.embedded = true;
    entry.visible = false;
    entry.alwaysOnTop = false;
    entry.lastActiveAt = Date.now();
    emitState(tabId, entry);
    return true;
  };

  const resolveStandalonePlacement = owner => {
    let initialBounds = { width: 1240, height: 820 };
    let shouldMaximize = false;
    let defaultPinned = false;
    try {
      if (
        screen
        && typeof screen.getAllDisplays === 'function'
        && typeof screen.getDisplayMatching === 'function'
        && typeof owner.getBounds === 'function'
      ) {
        const ownerDisplay = screen.getDisplayMatching(owner.getBounds());
        const displays = screen.getAllDisplays() || [];
        const secondary = displays.find(d => d && ownerDisplay && d.id !== ownerDisplay.id);
        if (secondary?.workArea) {
          const wa = secondary.workArea;
          initialBounds = { x: wa.x, y: wa.y, width: Math.max(800, wa.width), height: Math.max(600, wa.height) };
          shouldMaximize = true;
          defaultPinned = false;
        } else if (ownerDisplay?.workArea) {
          const wa = ownerDisplay.workArea;
          const w = Math.max(640, Math.min(1100, Math.round(wa.width * 0.52)));
          initialBounds = { x: wa.x, y: wa.y, width: w, height: Math.max(600, wa.height) };
          defaultPinned = true;
        }
      }
    } catch {
      // Fallback to default window dimensions.
    }
    return { initialBounds, shouldMaximize, defaultPinned };
  };

  const presentMode = (tabId, entry, embedded) => {
    const owner = getOwner();
    if (!owner || owner.isDestroyed()) throw new Error('Main window unavailable');
    const view = ensureViewAttached(tabId, entry);
    if (entry.embedded !== embedded || (!embedded && (!entry.window || entry.window.isDestroyed()))) {
      detachViewFromContainers(entry);
      if (embedded) {
        view.setVisible(false);
        entry.visible = false;
        entry.embedded = true;
        entry.alwaysOnTop = false;
        const host = ensureEmbeddedHost(owner);
        if (host) {
          host.addChildView(view);
        }
        if (entry.window && !entry.window.isDestroyed()) {
          try {
            if (typeof entry.window.setAlwaysOnTop === 'function') {
              entry.window.setAlwaysOnTop(false);
            }
          } catch {
            // Ignore platform restriction.
          }
          entry.window.hide();
        }
      } else {
        const placement = resolveStandalonePlacement(owner);
        const isNewWindow = !entry.window || entry.window.isDestroyed();
        if (isNewWindow) {
          const win = new BaseWindow({
            title: entry.title ? `${entry.title} · 启元AI WorkPal` : '启元AI WorkPal',
            icon: getIcon ? getIcon() : undefined,
            ...placement.initialBounds,
            show: false,
          });
          win.setMenuBarVisibility(false);
          const onBoundsEvent = () => resizeStandaloneWindow(entry);
          win.on('resize', onBoundsEvent);
          win.on('resized', onBoundsEvent);
          win.on('maximize', onBoundsEvent);
          win.on('unmaximize', onBoundsEvent);
          win.on('enter-full-screen', onBoundsEvent);
          win.on('leave-full-screen', onBoundsEvent);
          win.on('show', onBoundsEvent);
          win.on('close', () => {
            // Closing a standalone window returns the live page to its main-window tab
            // instead of closing the tab; detach the view before the native window tears down.
            reembedFromStandaloneWindow(tabId, entry, win);
          });
          win.on('closed', () => {
            if (entry.window === win) {
              entry.window = null;
            }
            if (entries.get(tabId) === entry && !entry.embedded) {
              if (!reembedFromStandaloneWindow(tabId, entry, win)) {
                close(tabId);
              }
            }
          });
          entry.window = win;
        }
        entry.embedded = false;
        entry.visible = true;
        entry.alwaysOnTop = placement.defaultPinned;
        entry.window.contentView.addChildView(view);
        view.setVisible(true);
        resizeStandaloneWindow(entry);
        entry.window.show();
        if (isNewWindow && placement.shouldMaximize && typeof entry.window.maximize === 'function') {
          try {
            entry.window.maximize();
          } catch {
            // Ignore maximize restriction.
          }
        }
        resizeStandaloneWindow(entry);
        setImmediate(() => resizeStandaloneWindow(entry));
        try {
          if (typeof entry.window.setAlwaysOnTop === 'function') {
            entry.window.setAlwaysOnTop(Boolean(entry.alwaysOnTop), 'floating');
          }
        } catch {
          // Ignore platform restriction.
        }
        entry.window.focus();
      }
    } else if (!embedded && entry.window && !entry.window.isDestroyed()) {
      if (entry.window.isMinimized()) entry.window.restore();
      entry.window.show();
      resizeStandaloneWindow(entry);
      entry.window.focus();
    }
    emitState(tabId, entry);
  };

  const loadUrlSafely = async (tabId, entry, view, href) => {
    try {
      await view.webContents.loadURL(href);
    } catch (err) {
      const code = String(err?.code || '');
      const errno = Number(err?.errno);
      // Closing a loading tab or triggering a reload aborts the in-flight navigation;
      // treat that as a benign cancellation instead of surfacing an uncaught IPC error.
      if (
        code === 'ERR_ABORTED'
        || errno === -3
        || ((code === 'ERR_FAILED' || errno === -2) && (!entries.has(tabId) || view.webContents.isDestroyed()))
      ) {
        return { aborted: true };
      }
      if (
        ['ERR_NAME_NOT_RESOLVED', 'ERR_CONNECTION_REFUSED', 'ERR_TIMED_OUT', 'ERR_INTERNET_DISCONNECTED', 'ERR_CONNECTION_RESET'].includes(code)
      ) {
        return {
          aborted: false,
          loadError: '无法连接目标站点，请检查网络或 VPN 连接后点击刷新重试。',
          loadErrorCode: code,
        };
      }
      throw err;
    }
    return { aborted: false };
  };

  const open = async (tabId, rawUrl, title = '', options = {}) => {
    if (partitionBlocked) throw new Error('WORKBENCH_IDENTITY_UNAVAILABLE');
    const id = String(tabId || '').trim();
    if (!id) throw new Error('Invalid tabId');
    const parsed = parseSafeWebUrl(rawUrl);
    const embedded = options.embedded !== false;
    const owner = getOwner();
    if (!owner || owner.isDestroyed()) throw new Error('Workbench host unavailable');

    if (!ownerCloseBound) {
      owner.once('closed', () => {
        embeddedClipHost = null;
        embeddedClipHostOwner = null;
        for (const key of [...entries.keys()]) {
          close(key);
        }
      });
      ownerCloseBound = true;
    }

    const appId = options.appId === null ? null : String(options.appId || id).trim();
    if (!appId && !options.sandbox) throw new Error('Unregistered pages require an isolated session');
    if (options.pinOrigin && (appId !== null || !options.sandbox)) throw new Error('Invalid temporary tab scope');
    let entry = entries.get(id);
    if (!entry) {
      entry = {
        appId,
        window: null,
        view: null,
        title: String(title || '').trim(),
        explicitTitle: Boolean(String(title || '').trim()),
        lastUrl: parsed.href,
        embedded,
        visible: false,
        loading: false,
        sandbox: Boolean(options.sandbox),
        pinnedOrigin: options.pinOrigin ? parsed.origin : null,
        handoffOrigin: parsed.origin,
        source: options.source === 'org' ? 'org' : 'personal',
        lastActiveAt: Date.now(),
        undoStack: [],
        leases: new Map(),
        leaseMeta: new Map(),
        recording: false,
        aiActive: false,
      };
      entries.set(id, entry);
    } else {
      if (entry.appId !== appId || entry.sandbox !== Boolean(options.sandbox)) {
        throw new Error('Workbench tab identity cannot be changed');
      }
      if (entry.pinnedOrigin && !isCompatiblePinnedOrigin(parsed.href, entry.pinnedOrigin)) {
        throw new Error('Tab origin cannot be changed');
      }
      entry.lastActiveAt = Date.now();
      if (title) {
        entry.title = String(title).trim();
        entry.explicitTitle = true;
      }
    }

    enforceLiveViewBudget(id);
    const view = ensureViewAttached(id, entry);
    presentMode(id, entry, embedded);

    let loadOutcome = { aborted: false };
    const currentUrl = view.webContents.getURL();
    if (!currentUrl || options.forceReload || (options.navigateIfDifferent && currentUrl !== parsed.href)) {
      loadOutcome = await loadUrlSafely(id, entry, view, parsed.href);
      if (loadOutcome.aborted && (!entries.has(id) || view.webContents.isDestroyed())) {
        return serializeEntry(id, entry);
      }
    }
    emitState(id, entry);
    return {
      ...serializeEntry(id, entry),
      ...(loadOutcome.loadError ? { loadError: loadOutcome.loadError, loadErrorCode: loadOutcome.loadErrorCode } : {}),
    };
  };

  const setViewport = (tabId, bounds, focus = false, options = {}) => {
    const id = String(tabId || '').trim();
    const entry = entries.get(id);
    if (!entry || !entry.embedded) return false;
    const wasVisible = Boolean(entry.visible);
    const rect = normalizeBounds(bounds);
    if (!rect) {
      if (entry.view && !entry.view.webContents.isDestroyed()) {
        entry.view.setVisible(false);
      }
      if (embeddedClipHost) {
        embeddedClipHost.setVisible(false);
      }
      entry.visible = false;
      if (wasVisible) {
        emitState(id, entry);
      }
      return true;
    }
    entry.lastActiveAt = Date.now();
    // Hide all other embedded views so only the active tab occupies the viewport.
    for (const [otherId, other] of entries.entries()) {
      if (otherId !== id && other.embedded && other.view && !other.view.webContents.isDestroyed()) {
        other.view.setVisible(false);
        other.picker?.cancel();
        other.visible = false;
      }
    }
    const wasHibernated = !entry.view || entry.view.webContents.isDestroyed();
    const view = ensureViewAttached(id, entry);
    if (wasHibernated && entry.lastUrl) {
      void view.webContents.loadURL(entry.lastUrl).catch(() => {});
    }
    const owner = getOwner();
    const host = ensureEmbeddedHost(owner);
    const rawLayout = options && typeof options === 'object' ? options.layoutBounds : null;
    const layoutWidth = rawLayout && Number(rawLayout.width) >= rect.width
      ? Math.round(Number(rawLayout.width))
      : rect.width;
    const layoutHeight = rawLayout && Number(rawLayout.height) >= rect.height
      ? Math.round(Number(rawLayout.height))
      : rect.height;
    if (embeddedClipHost && host === embeddedClipHost) {
      embeddedClipHost.setBounds(rect);
      embeddedClipHost.setVisible(true);
      view.setBounds({ x: 0, y: 0, width: layoutWidth, height: layoutHeight });
    } else {
      view.setBounds(rect);
    }
    view.setVisible(true);
    entry.visible = true;
    if (focus) {
      try {
        view.webContents.focus();
      } catch {
        // Ignore focus restriction.
      }
    }
    enforceLiveViewBudget(id);
    // Avoid emitting redundant tab-state IPC when bounds change on an already visible live view;
    // redundant state broadcasts can trigger a renderer syncBounds <-> setViewport feedback loop.
    if (wasHibernated || !wasVisible) {
      emitState(id, entry);
    }
    return true;
  };

  const hideAllEmbedded = () => {
    if (embeddedClipHost) {
      embeddedClipHost.setVisible(false);
    }
    for (const [id, entry] of entries.entries()) {
      if (entry.embedded && entry.view && !entry.view.webContents.isDestroyed()) {
        entry.view.setVisible(false);
        syncBackgroundThrottling(entry);
        if (entry.visible) {
          entry.picker?.cancel();
          entry.visible = false;
          emitState(id, entry);
        }
      }
    }
    return true;
  };

  const captureThumbnail = async tabId => {
    const entry = entries.get(String(tabId || '').trim());
    if (!entry || entry.handoff || entry.recording || entry.picker || !entry.view || entry.view.webContents.isDestroyed()) return null;
    try {
      let captureBounds;
      if (entry.embedded && entry.visible && embeddedClipHost) {
        const { width, height } = embeddedClipHost.getBounds();
        const layoutBounds = entry.view.getBounds();
        if (width < layoutBounds.width || height < layoutBounds.height) {
          // The thumbnail replaces the clipped viewport while a modal is open.
          captureBounds = { x: 0, y: 0, width, height };
        }
      }
      const image = await entry.view.webContents.capturePage(captureBounds);
      if (!image || image.isEmpty()) return null;
      return image.toDataURL();
    } catch {
      return null;
    }
  };

  const navigate = async (tabId, rawUrl) => {
    const id = String(tabId || '').trim();
    const entry = entries.get(id);
    if (!entry) throw new Error('Workbench tab not found');
    const parsed = parseSafeWebUrl(rawUrl);
    if (entry.pinnedOrigin && !isCompatiblePinnedOrigin(parsed.href, entry.pinnedOrigin)) {
      throw new Error('Open this address in a new temporary tab');
    }
    if (entry.appId && new URL(entry.lastUrl).origin !== parsed.origin) {
      throw new Error('Open this address in a new temporary tab');
    }
    const view = ensureViewAttached(id, entry);
    closeControlledDownloadAttempt(entry, 'tab_navigated');
    entry.lastUrl = parsed.href;
    const navOutcome = await loadUrlSafely(id, entry, view, parsed.href);
    if (navOutcome.loadError) {
      const friendly = new Error(navOutcome.loadError);
      friendly.code = navOutcome.loadErrorCode;
      throw friendly;
    }
    return serializeEntry(id, entry);
  };

  const goBack = tabId => {
    const entry = entries.get(String(tabId || '').trim());
    return Boolean(entry?.view && webContentsGoBack(entry.view.webContents));
  };

  const goForward = tabId => {
    const entry = entries.get(String(tabId || '').trim());
    return Boolean(entry?.view && webContentsGoForward(entry.view.webContents));
  };

  const reload = tabId => {
    const entry = entries.get(String(tabId || '').trim());
    if (entry?.view && !entry.view.webContents.isDestroyed()) {
      entry.view.webContents.reload();
      return true;
    }
    return false;
  };

  const popout = tabId => {
    const id = String(tabId || '').trim();
    const entry = entries.get(id);
    if (!entry) return false;
    presentMode(id, entry, false);
    return true;
  };

  const dock = tabId => {
    const id = String(tabId || '').trim();
    const entry = entries.get(id);
    if (!entry) return false;
    presentMode(id, entry, true);
    return true;
  };

  const setAlwaysOnTop = (tabId, pinned) => {
    const id = String(tabId || '').trim();
    const entry = entries.get(id);
    if (!entry || entry.embedded || !entry.window || entry.window.isDestroyed()) return false;
    entry.alwaysOnTop = Boolean(pinned);
    try {
      if (typeof entry.window.setAlwaysOnTop === 'function') {
        entry.window.setAlwaysOnTop(entry.alwaysOnTop, 'floating');
      }
    } catch {
      return false;
    }
    emitState(id, entry);
    return entry.alwaysOnTop;
  };

  const openExternal = async rawUrl => {
    const parsed = parseSafeWebUrl(rawUrl);
    await shell.openExternal(parsed.href);
    return true;
  };

  const close = tabId => {
    const id = String(tabId || '').trim();
    const entry = entries.get(id);
    if (!entry) return false;
    if (entry.recording) {
      entry.recording.gap('closed');
      void entry.recording.stop();
      entry.recording = false;
    }
    if (entry.automation) {
      entry.automation.closing = true;
      clearTimeout(entry.automation.timer);
    }
    closeControlledDownloadAttempt(entry, 'tab_closed');
    entry.leases?.clear?.();
    entry.leaseMeta?.clear?.();
    entries.delete(id);
    detachViewFromContainers(entry);
    if (entry.view && !entry.view.webContents.isDestroyed()) {
      try {
        entry.view.webContents.close({ waitForBeforeUnload: false });
      } catch {
        // Ignore teardown errors.
      }
    }
    if (entry.window && !entry.window.isDestroyed()) {
      entry.window.destroy();
    }
    if (typeof onStateChanged === 'function') {
      try {
        onStateChanged({
          tabId: id,
          appId: entry.appId,
          title: entry.title || '',
          url: entry.lastUrl || '',
          loading: false,
          embedded: Boolean(entry.embedded),
          visible: false,
          hibernated: false,
          sandbox: Boolean(entry.sandbox),
          source: entry.source || 'personal',
          canGoBack: false,
          canGoForward: false,
          lastActiveAt: entry.lastActiveAt || 0,
          closed: true,
        });
      } catch {
        // Ignore renderer teardown races.
      }
    }
    return true;
  };

  const resetPartition = async () => {
    partitionBlocked = true;
    partitionGeneration += 1;
    for (const id of [...entries.keys()]) close(id);
    await Promise.allSettled([...cookieWrites]);
    if (cookieFlushTimer) {
      clearTimeout(cookieFlushTimer);
      cookieFlushTimer = null;
    }
    if (sessionStorageSaveTimer) {
      clearTimeout(sessionStorageSaveTimer);
      sessionStorageSaveTimer = null;
    }
    originSessionStorage.clear();
    sessionStorageDirty = false;
    const snapshotPath = resolveSessionStorageFilePath();
    if (snapshotPath && fs.existsSync(snapshotPath)) fs.unlinkSync(snapshotPath);
    const targetSession = session.fromPartition(WORKBENCH_PARTITION);
    await targetSession.clearStorageData();
    await targetSession.clearCache();
    if (targetSession?.cookies && typeof targetSession.cookies.flushStore === 'function') {
      await targetSession.cookies.flushStore();
    }
    partitionBlocked = false;
    return true;
  };

  const clearSessionData = () => {
    if (!clearingPartition) {
      clearingPartition = resetPartition().finally(() => { clearingPartition = null; });
    }
    return clearingPartition;
  };

  const getCdpTargetId = tabId => {
    const id = String(tabId || '').trim();
    const entry = entries.get(id);
    if (!entry || entry.recording || entry.picker || !entry.view || entry.view.webContents.isDestroyed()) return null;
    const contents = entry.view.webContents;
    const targetId = getCachedDevToolsTargetId(contents);
    if (!targetId) return null;
    return {
      tabId: id,
      targetId: String(targetId),
      url: contents.getURL() || entry.lastUrl || '',
      title: entry.title || contents.getTitle() || '',
    };
  };

  const canGrantLease = (entry, mode = 'exclusive') => {
    pruneDeadLeases(entry);
    if ([...entries.values()].some(other => other !== entry && (other.picker || other.recording))) {
      return { ok: false, reason: 'TAB_BUSY_WITH_AI' };
    }
    if (entry.picker) return { ok: false, reason: 'TAB_BUSY_WITH_AI' };
    if (entry.recording) {
      return { ok: false, reason: 'TAB_RECORDING_IN_PROGRESS' };
    }
    if (entry.automation) return { ok: false, reason: 'TAB_LEASE_CONFLICT' };
    if (!entry.leases || entry.leases.size === 0) return { ok: true };
    if (mode === 'exclusive') {
      return { ok: false, reason: 'TAB_LEASE_CONFLICT' };
    }
    // shared_read is allowed only when no existing exclusive lease is active.
    if (entry.leaseMeta) {
      for (const meta of entry.leaseMeta.values()) {
        if (meta && meta.mode === 'exclusive') {
          return { ok: false, reason: 'TAB_EXCLUSIVE_LEASE_ACTIVE' };
        }
      }
    }
    return { ok: true };
  };

  const syncBackgroundThrottling = entry => {
    const contents = entry?.view?.webContents;
    if (!contents || contents.isDestroyed() || typeof contents.setBackgroundThrottling !== 'function') {
      return;
    }
    const keepAwake = Boolean(entry.aiActive || pruneDeadLeases(entry));
    try {
      contents.setBackgroundThrottling(!keepAwake);
    } catch {
      // Ignore Electron throttling restriction when view is detaching.
    }
  };

  const acquireLease = (
    tabId,
    { leaseId, ownerPid = process.pid, mode = 'exclusive', ownerType = 'agent' } = {},
  ) => {
    const id = String(tabId || '').trim();
    const entry = entries.get(id);
    if (!entry) return { ok: false, reason: 'TAB_NOT_FOUND', tabId: id };
    const cleanLease = String(leaseId || '').trim();
    const pidNum = Number(ownerPid) || process.pid;
    if (!cleanLease) return { ok: false, reason: 'INVALID_LEASE_ID', tabId: id };
    if (!entry.leases) entry.leases = new Map();
    if (!entry.leaseMeta) entry.leaseMeta = new Map();
    if (entry.automation) return { ok: false, reason: 'TAB_LEASE_CONFLICT', tabId: id };
    if (entry.leases.has(cleanLease) && entry.leases.get(cleanLease) === pidNum) {
      syncBackgroundThrottling(entry);
      return { ok: true, tabId: id, leaseId: cleanLease, mode };
    }
    const check = canGrantLease(entry, mode);
    if (!check.ok) {
      return { ok: false, reason: check.reason, tabId: id };
    }
    entry.leases.set(cleanLease, pidNum);
    entry.leaseMeta.set(cleanLease, {
      mode: mode === 'shared_read' ? 'shared_read' : 'exclusive',
      ownerType: String(ownerType || 'agent'),
      acquiredAt: Date.now(),
    });
    syncBackgroundThrottling(entry);
    return { ok: true, tabId: id, leaseId: cleanLease, mode };
  };

  const releaseLease = (tabId, leaseId) => {
    const id = String(tabId || '').trim();
    const entry = entries.get(id);
    if (!entry) return false;
    const cleanLease = String(leaseId || '').trim();
    if (entry.automation?.id === cleanLease) return false;
    if (entry.handoff?.leaseId === cleanLease) entry.handoff = null;
    const removed = Boolean(entry.leases?.delete(cleanLease));
    entry.leaseMeta?.delete(cleanLease);
    syncBackgroundThrottling(entry);
    return removed;
  };

  // Atomic multi-tab lock sorted lexicographically by tabId to prevent deadlocks.
  const acquireMultiLease = (requests, { leaseId, ownerPid = process.pid, ownerType = 'agent' } = {}) => {
    if (!Array.isArray(requests) || requests.length === 0) {
      return { ok: false, reason: 'EMPTY_REQUESTS', acquired: [] };
    }
    const normalized = [...requests]
      .map(req => ({
        tabId: String(req?.tabId || '').trim(),
        mode: req?.mode === 'shared_read' ? 'shared_read' : 'exclusive',
      }))
      .filter(req => req.tabId)
      .sort((a, b) => a.tabId.localeCompare(b.tabId));
    const acquired = [];
    for (const item of normalized) {
      const res = acquireLease(item.tabId, { leaseId, ownerPid, mode: item.mode, ownerType });
      if (!res.ok) {
        for (const prev of acquired) {
          releaseLease(prev.tabId, leaseId);
        }
        return { ok: false, reason: res.reason, failedTabId: item.tabId, acquired: [] };
      }
      acquired.push(res);
    }
    return { ok: true, acquired };
  };

  const createLeaseMapProxy = entry => new Proxy(entry.leases, {
    get(target, prop) {
      if (prop === 'delete') {
        return key => {
          if (entry.automation?.id === key) return false;
          if (entry.handoff?.leaseId === key) entry.handoff = null;
          const removed = target.delete(key);
          entry.leaseMeta?.delete(key);
          syncBackgroundThrottling(entry);
          return removed;
        };
      }
      const val = Reflect.get(target, prop, target);
      return typeof val === 'function' ? val.bind(target) : val;
    },
  });

  const acquireMcpTarget = (tabId, { leaseId, ownerPid, autoOpen = false, url = '', title = '', expectedAppId } = {}) => {
    let id = String(tabId || '').trim();
    if (!String(leaseId || '').trim() || !Number.isSafeInteger(Number(ownerPid)) || Number(ownerPid) <= 0) return null;
    let entry = entries.get(id);
    if (!entry && expectedAppId === undefined) {
      const matches = [...entries].filter(([, candidate]) => candidate.appId === id && !candidate.sandbox);
      if (matches.length > 1) return null;
      if (matches.length === 1) [id, entry] = matches[0];
    }
    if (expectedAppId !== undefined && (!entry || (expectedAppId === ''
      ? entry.appId !== null || !entry.sandbox || !entry.pinnedOrigin
      : entry.appId !== expectedAppId))) return null;
    if (!entry) {
      if (!autoOpen) return null;
      const registered = registeredCatalogApps.get(id);
      const targetUrl = registered?.url || url;
      const targetTitle = registered?.title || title;
      if (!targetUrl) return null;
      let parsed;
      try {
        parsed = parseSafeWebUrl(targetUrl);
      } catch {
        return null;
      }
      entry = {
        appId: id,
        window: null,
        view: null,
        title: String(targetTitle || '').trim(),
        explicitTitle: Boolean(String(targetTitle || '').trim()),
        lastUrl: parsed.href,
        embedded: true,
        visible: false,
        loading: false,
        sandbox: false,
        source: 'personal',
        lastActiveAt: Date.now(),
        undoStack: [],
        leases: new Map(),
        leaseMeta: new Map(),
        recording: false,
        aiActive: false,
      };
      entries.set(id, entry);
      const createdView = ensureViewAttached(id, entry);
      void createdView.webContents.loadURL(parsed.href).catch(() => {});
    }
    if (!acquireLease(id, { leaseId, ownerPid, ownerType: 'mcp' }).ok) return null;
    const view = ensureViewAttached(id, entry);
    const contents = view.webContents;
    const targetId = getCachedDevToolsTargetId(contents);
    if (!targetId) {
      if (typeof contents?.getOrCreateDevToolsTargetId !== 'function' && contents?.debugger) {
        return resolveDevToolsTargetId(contents).then(resolvedId => {
          if (!resolvedId) {
            releaseLease(id, leaseId);
            return null;
          }
          return {
            targetId: String(resolvedId),
            leases: createLeaseMapProxy(entry),
          };
        });
      }
      releaseLease(id, leaseId);
      return null;
    }
    return {
      targetId: String(targetId),
      leases: createLeaseMapProxy(entry),
    };
  };

  const authenticationHandoff = async ({ tabId, leaseId, targetId, action }) => {
    const entry = entries.get(tabId);
    const contents = entry?.view?.webContents;
    const bound = () => entries.get(tabId) === entry && entry?.view?.webContents === contents
      && contents && !contents.isDestroyed() && entry.leaseMeta?.get(leaseId)?.ownerType === 'mcp'
      && typeof targetId === 'string' && targetId && getCachedDevToolsTargetId(contents) === targetId
      && !entry.sandbox && !entry.automation
      && !entry.recording && !entry.picker;
    const unavailable = { state: 'unavailable' };
    if (!bound() || !['begin', 'verify', 'finish'].includes(action)) return unavailable;
    const availability = () => interactionAvailability(entry, getOwner(), embeddedClipHost);
    if (availability() === 'unavailable' || !entry.handoffOrigin ||
        new URL(contents.getURL()).origin !== entry.handoffOrigin) return unavailable;
    if (action === 'begin') {
      if (entry.handoff) return unavailable;
      entry.handoff = { leaseId, baseline: entry.lastBusinessPage };
      entry.lastBusinessPage = null;
      entry.undoStack = [];
      entry.fillGuards?.clear();
      entry.clickApproval?.clear();
      await contents.executeJavaScript(`(() => {
        window.__genesisApiPaused = true;
        window.__genesisTapGeneration = (window.__genesisTapGeneration || 0) + 1;
        window.__genesisApiRing = [];
        window.__genesisApiReplayTemplates?.clear();
      })()`);
    }
    const pending = entry.handoff;
    if (!pending || pending.leaseId !== leaseId) return unavailable;
    if (action === 'finish' && !pending.verified) return unavailable;
    pending.verified = false;
    const proof = await observe(contents);
    if (!bound() || entry.handoff !== pending || availability() === 'unavailable' ||
        new URL(contents.getURL()).origin !== entry.handoffOrigin) return unavailable;
    if (action === 'begin' && !['sign_in', 'verification'].includes(proof.state)) return unavailable;
    if (proof.state !== 'ready') return { state: proof.state, availability: availability() };
    if (!pending.baseline || pending.baseline.identity !== proof.identity) return { state: 'identity_unverified' };
    if (pending.baseline.route !== proof.route || availability() !== 'visible') {
      return { state: 'not_ready', availability: availability() };
    }
    if (action === 'finish') {
      await contents.executeJavaScript('window.__genesisApiPaused = false');
      if (!bound() || entry.handoff !== pending || availability() !== 'visible' || contents.isLoadingMainFrame()) {
        return unavailable;
      }
      entry.handoff = null;
      entry.lastBusinessPage = proof;
      await injectNetworkTapIntoEntry(entry);
      return bound() ? { state: 'closed' } : unavailable;
    }
    pending.verified = true;
    return { state: 'ready', availability: 'visible' };
  };

  const getMcpTarget = (tabId, leaseId) => {
    const id = String(tabId || '').trim();
    const entry = entries.get(id) || (leaseId && [...entries.values()].find(
      candidate => candidate.appId === id && candidate.leases?.has(leaseId),
    ));
    if (!entry) return null;
    if (entry.automation) return null;
    if (!entry.leases) entry.leases = new Map();
    return { leases: createLeaseMapProxy(entry) };
  };

  const inspectPage = async (tabId, options = {}) => {
    const id = String(tabId || '').trim();
    const entry = entries.get(id);
    if (entry?.recording) throw Error('TAB_RECORDING_IN_PROGRESS');
    if (entry?.picker || entry?.automation || entry?.handoff) throw Error('TAB_BUSY_WITH_AI');
    if (!entry || !entry.view || entry.view.webContents.isDestroyed()) {
      throw new Error('当前工作台页面尚未激活或已休眠，请先打开对应页面');
    }
    const contents = entry.view.webContents;
    // Newly background-opened embedded views start with 0x0 bounds before their first setViewport;
    // grant an offscreen layout viewport while keeping them hidden so getBoundingClientRect() works.
    if (entry.embedded && typeof entry.view.getBounds === 'function' && typeof entry.view.setBounds === 'function') {
      try {
        const curBounds = entry.view.getBounds();
        if (!curBounds || curBounds.width <= 0 || curBounds.height <= 0) {
          entry.view.setBounds({ x: 0, y: 0, width: 1280, height: 800 });
          if (typeof entry.view.setVisible === 'function') {
            entry.view.setVisible(false);
          }
        }
      } catch {
        // Ignore bounds adjustment failures on closing views.
      }
    }
    const navigationRevision = entry.fillNavigationRevision || 0;
    const inspectedUrl = contents.getURL();
    let frames = listTargetFrames(contents);
    if (options.sameOriginOnly) {
      const origin = parseSafeWebUrl(inspectedUrl).origin;
      frames = frames.filter(frame => {
        if (frame === contents.mainFrame || frame === contents) return true;
        try { return parseSafeWebUrl(frame.url).origin === origin; } catch { return false; }
      });
    }
    const buildFrameScript = framePrefix => `((framePrefix) => {
      const HIGH_RISK_RE = /(提交|审批通过|批准|确认支付|立即支付|确认付款|付款|打款|转账|删除|彻底删除|驳回|作废|注销|submit|approve|pay\\s*now|checkout|delete|confirm\\s*payment|reject)/i;
      const SECRET_FIELD_RE = /(password|passwd|pwd|secret|token|pin|cvv|passcode|密码|口令)/i;
      const isVisible = el => {
        if (!el || !(el instanceof HTMLElement)) return false;
        const style = window.getComputedStyle(el);
        if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') return false;
        const rect = el.getBoundingClientRect();
        return rect.width > 0 && rect.height > 0;
      };
      if (document.body) { void document.body.offsetHeight; }
      const cleanText = str => String(str || '').replace(/\\s+/g, ' ').trim();
      const resolveLabel = el => {
        if (el.id) {
          const byFor = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
          if (byFor) {
            const t = cleanText(byFor.innerText || byFor.textContent);
            if (t) return t.slice(0, 80);
          }
        }
        const wrapped = el.closest('label');
        if (wrapped) {
          const clone = wrapped.cloneNode(true);
          clone.querySelectorAll('input,textarea,select').forEach(n => n.remove());
          const t = cleanText(clone.textContent);
          if (t) return t.slice(0, 80);
        }
        const aria = cleanText(el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.getAttribute('data-placeholder') || el.getAttribute('title'));
        if (aria) return aria.slice(0, 80);
        const container = el.closest('.form-item,.ant-form-item,.el-form-item,.field,tr,div');
        if (container) {
          const lbl = container.querySelector('label,.label,.ant-form-item-label,.el-form-item__label,th');
          if (lbl && !lbl.contains(el)) {
            const t = cleanText(lbl.innerText || lbl.textContent);
            if (t) return t.slice(0, 80);
          }
        }
        return cleanText(el.getAttribute('name') || el.id || el.tagName.toLowerCase()).slice(0, 80);
      };
      const fields = [];
      let passwordFieldCount = 0;
      let hasRichText = false;
      const usedFieldIds = new Set(
        Array.from(document.querySelectorAll('[data-genesis-field-id]'))
          .map(n => n.getAttribute('data-genesis-field-id'))
          .filter(Boolean),
      );
      let seq = typeof window.__genesisFieldSeq === 'number' ? window.__genesisFieldSeq : 1;
      const nextFieldId = () => {
        while (usedFieldIds.has('gf-' + framePrefix + '-' + seq)) seq += 1;
        const candidate = 'gf-' + framePrefix + '-' + seq;
        usedFieldIds.add(candidate);
        seq += 1;
        window.__genesisFieldSeq = seq;
        return candidate;
      };
      const nodes = document.querySelectorAll('input, textarea, select, [contenteditable="true"], [contenteditable=""], [role="textbox"]');
      for (const el of nodes) {
        if (fields.length >= 60) break;
        if (!isVisible(el)) continue;
        const tag = el.tagName.toLowerCase();
        const isEditableRich = !['input', 'textarea', 'select'].includes(tag);
        if (isEditableRich) {
          // Skip nested elements inside an already-editable root.
          const parentEditable = el.parentElement && el.parentElement.closest('[contenteditable="true"], [contenteditable=""], [role="textbox"]');
          if (parentEditable) continue;
        }
        const inputType = isEditableRich
          ? 'richtext'
          : (tag === 'input' ? String(el.getAttribute('type') || 'text').toLowerCase() : tag);
        if (['hidden', 'submit', 'button', 'reset', 'image', 'file'].includes(inputType)) continue;
        const nameAttr = cleanText(el.getAttribute('name') || '');
        const idAttr = cleanText(el.id || '');
        const autoAttr = cleanText(el.getAttribute('autocomplete') || '');
        const label = resolveLabel(el);
        const isPassword = inputType === 'password'
          || autoAttr.toLowerCase().includes('password')
          || SECRET_FIELD_RE.test(nameAttr + ' ' + idAttr + ' ' + label);
        if (isPassword) {
          passwordFieldCount += 1;
          continue;
        }
        if (isEditableRich) hasRichText = true;
        let fieldId = el.getAttribute('data-genesis-field-id');
        if (!fieldId) {
          fieldId = nextFieldId();
          el.setAttribute('data-genesis-field-id', fieldId);
        }
        let options = [];
        if (tag === 'select') {
          options = Array.from(el.options).slice(0, 40).map(opt => ({
            value: String(opt.value || '').slice(0, 100),
            text: cleanText(opt.textContent).slice(0, 100),
          }));
        }
        let currentValue = '';
        if (isEditableRich) {
          currentValue = cleanText(el.innerText || el.textContent || '').slice(0, 300);
        } else if (inputType === 'checkbox' || inputType === 'radio') {
          currentValue = el.checked ? 'true' : 'false';
        } else {
          currentValue = String(el.value ?? '').slice(0, 300);
        }
        fields.push({
          fieldId,
          tag: isEditableRich ? 'contenteditable' : tag,
          inputType,
          name: nameAttr.slice(0, 80),
          label,
          placeholder: cleanText(el.getAttribute('placeholder') || el.getAttribute('data-placeholder') || '').slice(0, 120),
          required: Boolean(el.required || el.getAttribute('aria-required') === 'true'),
          disabled: Boolean(el.disabled || el.readOnly || el.getAttribute('aria-disabled') === 'true'),
          currentValue,
          previewLossy: isEditableRich
            ? currentValue !== String(el.innerText ?? el.textContent ?? '')
            : !['checkbox', 'radio'].includes(inputType) && currentValue !== String(el.value ?? ''),
          options,
        });
      }
      const submitButtons = [];
      const SAFE_FORM_BTN_RE = /^(搜索|查询|检索|筛选|重置|刷新|取消|返回|关闭|展开|收起|search|filter|reset|cancel|back|close)$/i;
      const isRealSubmitControl = (el, labelText) => {
        if (!el || !(el instanceof HTMLElement)) return false;
        if (el.closest('nav, header, aside, [role="navigation"], [role="tablist"], [role="menubar"]')) return false;
        if (el.closest('form[role="search"]')) return false;
        if (SAFE_FORM_BTN_RE.test(cleanText(labelText))) return false;
        const tag = el.tagName.toLowerCase();
        const explicitType = String(el.getAttribute('type') || '').trim().toLowerCase();
        if (tag === 'input' && explicitType === 'submit') return true;
        const inForm = Boolean(el.closest('form'));
        if (!inForm) return false;
        return explicitType === 'submit' || (tag === 'button' && !explicitType);
      };
      const btnNodes = document.querySelectorAll('button, input[type="submit"], input[type="button"], [role="button"], a.btn, a[class*="button"]');
      const usedBtnIds = new Set(
        Array.from(document.querySelectorAll('[data-genesis-submit-id]'))
          .map(n => n.getAttribute('data-genesis-submit-id'))
          .filter(Boolean),
      );
      let btnSeq = typeof window.__genesisBtnSeq === 'number' ? window.__genesisBtnSeq : 1;
      const nextBtnId = () => {
        while (usedBtnIds.has('gs-' + framePrefix + '-' + btnSeq)) btnSeq += 1;
        const candidate = 'gs-' + framePrefix + '-' + btnSeq;
        usedBtnIds.add(candidate);
        btnSeq += 1;
        window.__genesisBtnSeq = btnSeq;
        return candidate;
      };
      for (const btn of btnNodes) {
        if (submitButtons.length >= 20) break;
        if (!isVisible(btn)) continue;
        const text = cleanText(btn.innerText || btn.value || btn.getAttribute('aria-label') || btn.getAttribute('title') || '');
        if (!text) continue;
        const highRisk = HIGH_RISK_RE.test(text) || isRealSubmitControl(btn, text);
        if (highRisk) {
          let btnId = btn.getAttribute('data-genesis-submit-id');
          if (!btnId) {
            btnId = nextBtnId();
            btn.setAttribute('data-genesis-submit-id', btnId);
          }
          submitButtons.push({
            buttonId: btnId,
            text: text.slice(0, 80),
            highRisk: true,
          });
        }
      }
      const interactiveElements = [];
      const DIALOG_SEL = '[role="dialog"], [role="alertdialog"], [aria-modal="true"], dialog[open], .ant-modal, .ant-drawer, .el-dialog, .el-drawer, .ant-popover, .el-popover, .ant-dropdown';
      const NAV_SEL = 'nav, header, aside, [role="navigation"], [role="tablist"], [role="menubar"]';
      const ACTION_NODE_SEL =
        'a, button, [role="button"], [role="tab"], [role="menuitem"], [role="link"], [role="option"], input[type="submit"], input[type="button"], .ant-menu-item, .el-menu-item, .ant-pagination-item, .el-pager li';
      const vwW = window.innerWidth || (document.documentElement && document.documentElement.clientWidth) || 1280;
      const vwH = window.innerHeight || (document.documentElement && document.documentElement.clientHeight) || 900;
      const actionNodes = document.querySelectorAll(ACTION_NODE_SEL);
      const usedActionIds = new Set(
        Array.from(document.querySelectorAll('[data-genesis-action-id]'))
          .map(n => n.getAttribute('data-genesis-action-id'))
          .filter(Boolean),
      );
      let actionSeq = typeof window.__genesisActionSeq === 'number' ? window.__genesisActionSeq : 1;
      const nextActionId = () => {
        while (usedActionIds.has('ga-' + framePrefix + '-' + actionSeq)) actionSeq += 1;
        const candidate = 'ga-' + framePrefix + '-' + actionSeq;
        usedActionIds.add(candidate);
        actionSeq += 1;
        window.__genesisActionSeq = actionSeq;
        return candidate;
      };
      const rankedCandidates = [];
      const seenActionNodes = new Set();
      const MAX_VIEWPORT_CANDIDATES = 240;
      const MAX_OFFSCREEN_CANDIDATES = ${MAX_INTERACTIVE_ELEMENTS};
      const MAX_RAW_DOM_SCAN = 2000;
      let inViewportCount = 0;
      let offscreenCount = 0;
      let rawScanned = 0;
      const tryCollectActionNode = (node, forceDialog) => {
        if (!node || !(node instanceof HTMLElement) || seenActionNodes.has(node)) return;
        seenActionNodes.add(node);
        if (node.disabled || node.getAttribute('aria-disabled') === 'true') return;
        const rect = node.getBoundingClientRect();
        if (rect.width <= 0 || rect.height <= 0) return;
        const inViewport = rect.bottom > 0 && rect.top < vwH && rect.right > 0 && rect.left < vwW;
        if (inViewport) {
          if (inViewportCount >= MAX_VIEWPORT_CANDIDATES) return;
        } else if (offscreenCount >= MAX_OFFSCREEN_CANDIDATES) {
          return;
        }
        const style = window.getComputedStyle(node);
        if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') return;
        const text = cleanText(node.innerText || node.value || node.getAttribute('aria-label') || node.getAttribute('title') || '');
        const ariaLabel = cleanText(node.getAttribute('aria-label') || '');
        if (!text && !ariaLabel) return;
        const inDialog = forceDialog || Boolean(node.closest(DIALOG_SEL));
        const inNav = !inDialog && Boolean(node.closest(NAV_SEL));
        let tier = 4;
        if (inDialog && inViewport) tier = 0;
        else if (!inNav && inViewport) tier = 1;
        else if (inNav && inViewport) tier = 2;
        else if (inDialog) tier = 3;
        else if (!inNav) tier = 4;
        else tier = 5;
        if (inViewport) inViewportCount += 1;
        else offscreenCount += 1;
        rankedCandidates.push({
          node,
          text,
          ariaLabel,
          inNav,
          tier,
          domIdx: rankedCandidates.length,
        });
      };
      // Harvest open portal dialogs/drawers/popovers first so huge background tables never starve modal controls.
      const dialogContainers = document.querySelectorAll(DIALOG_SEL);
      for (const dlg of dialogContainers) {
        if (!dlg || typeof dlg.querySelectorAll !== 'function') continue;
        const dlgActions = dlg.querySelectorAll(ACTION_NODE_SEL);
        for (const dNode of dlgActions) {
          if (inViewportCount >= MAX_VIEWPORT_CANDIDATES && offscreenCount >= MAX_OFFSCREEN_CANDIDATES) break;
          tryCollectActionNode(dNode, true);
        }
      }
      for (const node of actionNodes) {
        if (rawScanned >= MAX_RAW_DOM_SCAN) break;
        if (inViewportCount >= MAX_VIEWPORT_CANDIDATES && offscreenCount >= MAX_OFFSCREEN_CANDIDATES) break;
        rawScanned += 1;
        tryCollectActionNode(node, false);
      }
      rankedCandidates.sort((a, b) => (a.tier - b.tier) || (a.domIdx - b.domIdx));
      for (const item of rankedCandidates.slice(0, ${MAX_INTERACTIVE_ELEMENTS})) {
        const { node, text, ariaLabel, inNav, tier } = item;
        let actionId = node.getAttribute('data-genesis-action-id');
        if (!actionId) {
          actionId = nextActionId();
          node.setAttribute('data-genesis-action-id', actionId);
        }
        const tag = node.tagName.toLowerCase();
        const role = cleanText(node.getAttribute('role') || (tag === 'a' ? 'link' : tag === 'button' ? 'button' : ''));
        const href = tag === 'a' ? String(node.getAttribute('href') || '').slice(0, 240) : '';
        const highRisk = HIGH_RISK_RE.test(text + ' ' + ariaLabel) || isRealSubmitControl(node, text || ariaLabel);
        let containerText = '';
        if (!inNav) {
          let cur = node.parentElement;
          for (let d = 0; cur && d < 6; d += 1, cur = cur.parentElement) {
            const cTag = cur.tagName.toLowerCase();
            if (cTag === 'body' || cTag === 'main' || cTag === 'html') break;
            const cls = typeof cur.className === 'string' ? cur.className.toLowerCase() : '';
            const cRole = (cur.getAttribute('role') || '').toLowerCase();
            const isCardOrRow = cTag === 'tr' || cTag === 'li' || cTag === 'article' || cRole === 'row' || cRole === 'listitem'
              || /(card|item|row|tile|panel)/.test(cls);
            if (!isCardOrRow) continue;
            const heading = cur.querySelector('h1, h2, h3, h4, h5, [class*="title"], [class*="name"], strong, td:first-child');
            const cand = cleanText(heading ? heading.innerText : '');
            if (cand && cand.length <= 80 && cand !== text && !SECRET_FIELD_RE.test(cand)) {
              containerText = cand.slice(0, 60);
              break;
            }
          }
        }
        interactiveElements.push({
          elementId: actionId,
          tag,
          role,
          text: text.slice(0, 80),
          ariaLabel: ariaLabel.slice(0, 80),
          href,
          highRisk,
          inNav,
          _priorityTier: tier,
          ...(containerText ? { containerText } : {}),
        });
      }
      const canvases = Array.from(document.querySelectorAll('canvas'));
      const canvasCount = canvases.length;
      const largeCanvasCount = canvases.filter((c) => {
        try {
          const r = c.getBoundingClientRect();
          return r.width >= 200 && r.height >= 120;
        } catch {
          return false;
        }
      }).length;
      const hasEmbeddedPdf = Boolean(
        document.querySelector('embed[type*="pdf"], object[type*="pdf"], iframe[src*=".pdf"]'),
      );
      const rawBodyText = cleanText(document.body ? document.body.innerText : '');
      return {
        url: window.location.href,
        documentTimeOrigin: window.performance?.timeOrigin,
        title: document.title || '',
        textExcerpt: rawBodyText.slice(0, 4500),
        forms: fields,
        submitButtons,
        interactiveElements,
        passwordFieldCount,
        canvasCount,
        largeCanvasCount,
        hasEmbeddedPdf,
        hasRichText,
      };
    })(${safeJsonArg(framePrefix)})`;

    const frameResults = [];
    for (let idx = 0; idx < frames.length; idx += 1) {
      try {
        const res = await frames[idx].executeJavaScript(buildFrameScript(`f${idx}`), true);
        if (res && typeof res === 'object') {
          frameResults.push(res);
        }
      } catch {
        // Ignore detached/sandboxed frames that refuse script execution.
      }
    }

    const primary = frameResults[0] || {
      url: contents.getURL() || entry.lastUrl || '',
      title: entry.title || contents.getTitle() || '',
      textExcerpt: '',
      forms: [],
      submitButtons: [],
      passwordFieldCount: 0,
      canvasCount: 0,
      hasRichText: false,
    };

    const mergedForms = [];
    const mergedButtons = [];
    const rawInteractivePool = [];
    const textParts = [];
    let passwordFieldCount = 0;
    let canvasCount = 0;
    let largeCanvasCount = 0;
    let hasEmbeddedPdf = false;
    let hasRichText = false;

    for (let i = 0; i < frameResults.length; i += 1) {
      const fr = frameResults[i];
      if (Array.isArray(fr.forms)) {
        for (const f of fr.forms) {
          if (mergedForms.length < 100) mergedForms.push(f);
        }
      }
      if (Array.isArray(fr.submitButtons)) {
        for (const b of fr.submitButtons) {
          if (mergedButtons.length < 30) mergedButtons.push(b);
        }
      }
      if (Array.isArray(fr.interactiveElements)) {
        for (const item of fr.interactiveElements) {
          if (!item || typeof item !== 'object') continue;
          rawInteractivePool.push({
            item,
            tier: typeof item._priorityTier === 'number' ? item._priorityTier : (item.inNav ? 2 : 1),
            seq: rawInteractivePool.length,
          });
        }
      }
      if (fr.textExcerpt) {
        textParts.push(i === 0 ? fr.textExcerpt : `[iframe#${i} ${fr.url || ''}] ${fr.textExcerpt}`);
      }
      passwordFieldCount += Number(fr.passwordFieldCount || 0);
      canvasCount += Number(fr.canvasCount || 0);
      largeCanvasCount += Number(fr.largeCanvasCount || 0);
      if (fr.hasEmbeddedPdf) hasEmbeddedPdf = true;
      if (fr.hasRichText) hasRichText = true;
    }

    rawInteractivePool.sort((a, b) => (a.tier - b.tier) || (a.seq - b.seq));
    const mergedInteractive = rawInteractivePool
      .slice(0, MAX_INTERACTIVE_ELEMENTS)
      .map(({ item }) => {
        if (!('_priorityTier' in item)) return item;
        const cleaned = { ...item };
        delete cleaned._priorityTier;
        return cleaned;
      });

    const mergedText = textParts.join('\n\n').slice(0, 9000);
    const autoVisualNeeded = !options?.disableAutoVisual && (
      largeCanvasCount > 0
      || hasEmbeddedPdf
      || (mergedForms.length === 0 && mergedInteractive.length === 0 && (canvasCount > 0 || mergedText.length < 300))
      || (canvasCount > 0 && mergedText.length < 600)
    );
    const shouldCaptureVisual = Boolean(options?.includeVisualFallback || autoVisualNeeded);
    const screenshotDataUrl = shouldCaptureVisual ? await captureVisualScreenshot(contents) : null;

    let fillGuard;
    if (mergedForms.length && entry.view?.webContents === contents && !contents.isDestroyed()
        && contents.getURL() === inspectedUrl && (entry.fillNavigationRevision || 0) === navigationRevision) {
      fillGuard = randomUUID();
      const guardedFields = Object.create(null);
      for (const frame of frameResults) {
        for (const field of frame.forms || []) {
          guardedFields[field.fieldId] = Object.hasOwn(guardedFields, field.fieldId) ? null : {
            frameUrl: frame.url || inspectedUrl,
            documentTimeOrigin: frame.documentTimeOrigin,
            name: field.name,
            inputType: field.inputType,
            value: field.currentValue,
            previewLossy: field.previewLossy,
          };
        }
      }
      if (!entry.fillGuards) entry.fillGuards = new Map();
      entry.fillGuards.set(fillGuard, { contents, url: inspectedUrl, navigationRevision, fields: guardedFields });
      if (entry.fillGuards.size > MAX_UNDO_SNAPSHOTS) entry.fillGuards.delete(entry.fillGuards.keys().next().value);
    }

    return {
      url: primary.url || contents.getURL() || entry.lastUrl || '',
      title: primary.title || entry.title || contents.getTitle() || '',
      textExcerpt: mergedText,
      forms: mergedForms,
      submitButtons: mergedButtons,
      interactiveElements: mergedInteractive,
      passwordFieldCount,
      frameCount: frameResults.length || 1,
      canvasCount,
      hasRichText,
      screenshotDataUrl,
      fillGuard: fillGuard || null,
    };
  };

  const applyFillPlan = async (tabId, rawItems, policy, guardId) => {
    if (String(policy || '').trim().toLowerCase() !== 'guided_auto') {
      throw new Error('READ_ONLY_POLICY_BLOCKED: 自动填表仅在「自动操作」模式下允许');
    }
    const id = String(tabId || '').trim();
    const entry = entries.get(id);
    if (entry?.recording) throw Error('TAB_RECORDING_IN_PROGRESS');
    if (entry?.picker || entry?.automation || entry?.handoff) throw Error('TAB_BUSY_WITH_AI');
    if (!entry || !entry.view || entry.view.webContents.isDestroyed()) {
      throw new Error('当前工作台页面尚未激活，无法执行自动填表');
    }
    if (!Array.isArray(rawItems) || rawItems.length === 0) {
      return { appliedCount: 0, skipped: [], undoAvailable: Boolean(entry.undoStack?.length), submitGuardHighlighted: 0 };
    }
    if (rawItems.length > MAX_FILL_ITEMS || rawItems.some(item => !item || typeof item.fieldId !== 'string' ||
        !item.fieldId.trim() || item.fieldId.length > 64 || String(item.value ?? '').length > 4000) ||
        new Set(rawItems.map(item => item.fieldId.trim())).size !== rawItems.length) {
      throw Error('FILL_PLAN_STALE');
    }
    const items = rawItems.map(item => ({
      fieldId: item.fieldId.trim(),
      value: String(item.value ?? ''),
      sourceReason: String(item.sourceReason || item.source_reason || 'AI 智能提取').slice(0, 160),
    }));

    const guard = guardId === undefined ? null : entry.fillGuards?.get(guardId);
    const isGuardCurrent = () => !guard || (
      entry.view?.webContents === guard.contents && !guard.contents.isDestroyed()
      && guard.contents.getURL() === guard.url && (entry.fillNavigationRevision || 0) === guard.navigationRevision
    );
    if (guardId !== undefined) {
      if (!guard || !isGuardCurrent()) throw new Error('FILL_PLAN_STALE: 页面已变化，请重新检查表单并生成建议');
      const fieldIds = items.map(item => item.fieldId);
      if (new Set(fieldIds).size !== fieldIds.length || fieldIds.some(fieldId => !guard.fields[fieldId])) {
        throw new Error('FILL_PLAN_STALE: 字段与已复核的表单不一致');
      }
      entry.fillGuards.delete(guardId);
    }

    const buildFillScript = preflight => `(async (items, guardedFields, preflight) => {
      const SECRET_FIELD_RE = /(password|passwd|pwd|secret|token|pin|cvv|passcode|密码|口令)/i;
      const STYLE_ID = '__genesis_workbench_ai_style__';
      if (!preflight && !document.getElementById(STYLE_ID)) {
        const style = document.createElement('style');
        style.id = STYLE_ID;
        style.textContent = [
          '.genesis-ai-filled {',
          '  outline: 2px solid #2563EB !important;',
          '  outline-offset: 1px !important;',
          '  background-color: rgba(239, 246, 255, 0.82) !important;',
          '  box-shadow: 0 0 0 4px rgba(37, 99, 235, 0.14) !important;',
          '  transition: box-shadow 0.2s ease, outline-color 0.2s ease !important;',
          '}',
          '.genesis-ai-submit-guard {',
          '  outline: 2px dashed #D97706 !important;',
          '  outline-offset: 2px !important;',
          '  box-shadow: 0 0 0 4px rgba(217, 119, 6, 0.18) !important;',
          '}',
        ].join('\\n');
        (document.head || document.documentElement).appendChild(style);
      }

      const setNativeValue = (el, val) => {
        const proto = el.tagName === 'TEXTAREA'
          ? window.HTMLTextAreaElement.prototype
          : el.tagName === 'SELECT'
            ? window.HTMLSelectElement.prototype
            : window.HTMLInputElement.prototype;
        const desc = Object.getOwnPropertyDescriptor(proto, 'value');
        if (desc && typeof desc.set === 'function') {
          desc.set.call(el, val);
        } else {
          el.value = val;
        }
      };

      const snapshot = [];
      const skipped = [];
      const matchedIds = [];
      let appliedCount = 0;
      const applied = [];
      const valuesMatch = () => applied.every(check => check());

      for (const item of items) {
        if (!valuesMatch()) break;
        const selector = '[data-genesis-field-id="' + CSS.escape(item.fieldId) + '"]';
        const el = document.querySelector(selector);
        if (!el) continue;
        matchedIds.push(item.fieldId);
        const tag = el.tagName.toLowerCase();
        const isEditableRich = !['input', 'textarea', 'select'].includes(tag)
          && (el.isContentEditable || el.getAttribute('role') === 'textbox');
        const inputType = isEditableRich
          ? 'richtext'
          : (tag === 'input' ? String(el.getAttribute('type') || 'text').toLowerCase() : tag);
        const nameText = (el.getAttribute('name') || '') + ' ' + (el.id || '') + ' ' + (el.getAttribute('autocomplete') || '');
        if (!guardedFields) {
          // Older manual clients have no reviewed snapshot. Never overwrite an existing value.
          const occupied = isEditableRich ? el.textContent : ['checkbox','radio'].includes(inputType)
            ? el.checked || el.indeterminate : el.value;
          if (occupied || document.querySelectorAll(selector).length !== 1) {
            skipped.push({ fieldId: item.fieldId, reason: navigator.language.startsWith('zh')
              ? '请先检查当前值并重新生成建议' : 'Review the current value and generate a new suggestion.' });
            continue;
          }
        } else {
          const expected = guardedFields[item.fieldId];
          const name = (el.getAttribute('name') || '').replace(/\\s+/g, ' ').trim().slice(0, 80);
          const current = isEditableRich
            ? String(el.innerText ?? el.textContent ?? '')
            : (inputType === 'checkbox' || inputType === 'radio' ? String(Boolean(el.checked)) : String(el.value ?? ''));
          if (!expected || expected.previewLossy || expected.frameUrl !== window.location.href || expected.name !== name || expected.inputType !== inputType
              || (Number.isFinite(expected.documentTimeOrigin) && expected.documentTimeOrigin !== window.performance?.timeOrigin)
              || expected.value !== current || document.querySelectorAll(selector).length !== 1) {
            skipped.push({ fieldId: item.fieldId, reason: '字段、页面或原始值已变化，请重新复核' });
            continue;
          }
        }
        if (inputType === 'password' || SECRET_FIELD_RE.test(nameText)) {
          skipped.push({ fieldId: item.fieldId, reason: '出于安全限制，禁止自动填写密码或凭据字段' });
          continue;
        }
        if (el.disabled || el.readOnly || el.getAttribute('aria-disabled') === 'true') {
          skipped.push({ fieldId: item.fieldId, reason: '字段为只读或禁用状态' });
          continue;
        }

        const unverified = () => skipped.push({fieldId:item.fieldId, reason:navigator.language.startsWith('zh')
          ? '未能核实字段或填写结果，请在页面中检查' : 'Field or value could not be verified. Check it on the page.'});
        if (document.querySelectorAll(selector).length !== 1) { unverified(); continue; }
        if (el.closest('[data-autosave]:not([data-autosave="false"]),[data-auto-save]:not([data-auto-save="false"])')) {
          unverified();
          continue;
        }
        if (tag === 'select') {
          const choices = Array.from(el.options).filter(opt =>
            opt.value === item.value || opt.textContent.trim() === item.value.trim());
          const [choice] = choices;
          if (choices.length !== 1 || el.multiple || choice.matches(':disabled') ||
              Array.from(el.options).filter(opt => opt.value === choice.value).length !== 1) {
            unverified();
            continue;
          }
        }
        if (preflight) continue;
        let expectedValue = item.value;
        const prevTitle = el.getAttribute('title');
        if (isEditableRich) {
          snapshot.push({ fieldId: item.fieldId, isContentEditable: true, prevValue: String(el.innerText ?? ''), prevTitle });
          el.focus();
          el.innerText = item.value;
          el.dispatchEvent(new Event('input', { bubbles: true }));
          el.dispatchEvent(new Event('change', { bubbles: true }));
          el.dispatchEvent(new Event('blur', { bubbles: true }));
        } else if (inputType === 'checkbox' || inputType === 'radio') {
          if (!['true','1','yes','on','是','勾选','false','0','no','off','否','取消勾选'].includes(item.value.trim().toLowerCase())) {
            unverified();
            continue;
          }
          snapshot.push({ fieldId: item.fieldId, isChecked: true, prevChecked: Boolean(el.checked), prevTitle });
          const nextChecked = ['true', '1', 'yes', 'on', '是', '勾选'].includes(item.value.trim().toLowerCase());
          expectedValue = nextChecked;
          el.checked = nextChecked;
          el.dispatchEvent(new Event('input', { bubbles: true }));
          el.dispatchEvent(new Event('change', { bubbles: true }));
        } else if (tag === 'select') {
          snapshot.push({ fieldId: item.fieldId, isChecked: false, prevValue: String(el.value ?? ''), prevTitle });
          const choices = Array.from(el.options).filter(opt =>
            opt.value === item.value || opt.textContent.trim() === item.value.trim());
          const [matched] = choices;
          if (choices.length !== 1 || el.multiple || matched.matches(':disabled') ||
              Array.from(el.options).filter(opt => opt.value === matched.value).length !== 1) {
            snapshot.pop();
            unverified();
            continue;
          }
          expectedValue = matched.value;
          setNativeValue(el, matched.value);
          el.dispatchEvent(new Event('input', { bubbles: true }));
          el.dispatchEvent(new Event('change', { bubbles: true }));
        } else {
          snapshot.push({ fieldId: item.fieldId, isChecked: false, prevValue: String(el.value ?? ''), prevTitle });
          setNativeValue(el, item.value);
          el.dispatchEvent(new Event('input', { bubbles: true }));
          el.dispatchEvent(new Event('change', { bubbles: true }));
          el.dispatchEvent(new Event('blur', { bubbles: true }));
        }

        await new Promise(resolve => setTimeout(resolve, 160));
        const check = () => {
          const actual = isEditableRich ? el.innerText :
            ['checkbox','radio'].includes(inputType) ? el.checked : el.value;
          return el.isConnected && document.querySelector(selector) === el && actual === expectedValue &&
            el.validity?.valid !== false && el.getAttribute('aria-invalid') !== 'true';
        };
        if (!check() || !valuesMatch()) {
          unverified();
          break;
        }
        applied.push(check);
        el.classList.add('genesis-ai-filled');
        el.setAttribute('title', '✨ AI 自动填报 · 来源: ' + item.sourceReason);
        appliedCount += 1;
      }

      if (preflight) return { matchedIds, skipped };
      if (!valuesMatch()) {
        appliedCount = 0;
        for (const fieldId of matchedIds) {
          if (!skipped.some(item => item.fieldId === fieldId)) skipped.push({
            fieldId, reason: navigator.language.startsWith('zh')
              ? '关联字段已变化，请重新检查表单' : 'A dependent field changed. Review the form again.',
          });
        }
      }
      // Highlight high-risk submit buttons in amber so human confirms manually (never auto-clicked).
      let submitGuardHighlighted = 0;
      document.querySelectorAll('[data-genesis-submit-id]').forEach(btn => {
        btn.classList.add('genesis-ai-submit-guard');
        btn.setAttribute('title', '⚠️ 高危提交按钮已由 WorkPal AI 拦截，请人工复核后手动点击');
        submitGuardHighlighted += 1;
      });

      return { appliedCount, skipped, snapshot, matchedIds, submitGuardHighlighted };
    })(${safeJsonArg(items)}, ${safeJsonArg(guard?.fields || null)}, ${preflight})`;

    const frames = listTargetFrames(entry.view.webContents);
    // Validate every referenced frame before dispatching the first input.
    {
      const checked = new Set();
      const preview = buildFillScript(true);
      for (const frame of frames) {
        const result = await frame.executeJavaScript(preview, false).catch(() => null);
        if (!result || result.skipped?.length || !isGuardCurrent()) throw Error('FILL_PLAN_STALE');
        for (const fieldId of result.matchedIds || []) {
          if (checked.has(fieldId)) throw Error('FILL_PLAN_STALE');
          checked.add(fieldId);
        }
      }
      if (items.some(item => !checked.has(item.fieldId))) throw Error('FILL_PLAN_STALE');
    }
    const script = buildFillScript(false);
    const mergedSnapshot = [];
    const mergedSkipped = [];
    const matchedIds = new Set();
    let totalApplied = 0;
    let totalSubmitGuards = 0;

    for (const frame of frames) {
      if (!isGuardCurrent()) {
        if (!totalApplied) throw new Error('FILL_PLAN_STALE: 页面已变化，请重新检查表单并生成建议');
        break;
      }
      try {
        const res = await frame.executeJavaScript(script, true);
        if (!res || typeof res !== 'object') continue;
        totalApplied += Number(res.appliedCount || 0);
        totalSubmitGuards += Number(res.submitGuardHighlighted || 0);
        if (Array.isArray(res.snapshot)) mergedSnapshot.push(...res.snapshot);
        if (Array.isArray(res.skipped)) mergedSkipped.push(...res.skipped);
        if (Array.isArray(res.matchedIds)) {
          for (const mid of res.matchedIds) matchedIds.add(mid);
        }
      } catch {
        // Skip detached/inaccessible frames.
      }
    }

    for (const item of items) {
      if (!matchedIds.has(item.fieldId) && !mergedSkipped.some(s => s.fieldId === item.fieldId)) {
        mergedSkipped.push({ fieldId: item.fieldId, reason: '未在当前页面及子框架中找到该字段' });
      }
    }

    if (mergedSnapshot.length > 0) {
      if (!entry.undoStack) entry.undoStack = [];
      entry.undoStack.push(mergedSnapshot);
      if (entry.undoStack.length > MAX_UNDO_SNAPSHOTS) {
        entry.undoStack.shift();
      }
    }
    return {
      appliedCount: totalApplied,
      skipped: mergedSkipped,
      undoAvailable: Boolean(entry.undoStack?.length),
      submitGuardHighlighted: totalSubmitGuards,
    };
  };

  const undoLastFill = async tabId => {
    const id = String(tabId || '').trim();
    const entry = entries.get(id);
    if (entry?.recording) throw Error('TAB_RECORDING_IN_PROGRESS');
    if (entry?.picker || entry?.automation || entry?.handoff) throw Error('TAB_BUSY_WITH_AI');
    if (!entry || !entry.view || entry.view.webContents.isDestroyed()) {
      return { restoredCount: 0, undoAvailable: false };
    }
    if (!Array.isArray(entry.undoStack) || entry.undoStack.length === 0) {
      return { restoredCount: 0, undoAvailable: false };
    }
    const snapshot = entry.undoStack.pop();
    const script = `((snapshot) => {
      const setNativeValue = (el, val) => {
        const proto = el.tagName === 'TEXTAREA'
          ? window.HTMLTextAreaElement.prototype
          : el.tagName === 'SELECT'
            ? window.HTMLSelectElement.prototype
            : window.HTMLInputElement.prototype;
        const desc = Object.getOwnPropertyDescriptor(proto, 'value');
        if (desc && typeof desc.set === 'function') {
          desc.set.call(el, val);
        } else {
          el.value = val;
        }
      };
      let restoredCount = 0;
      for (const item of snapshot) {
        const el = document.querySelector('[data-genesis-field-id="' + CSS.escape(item.fieldId) + '"]');
        if (!el) continue;
        if (item.isContentEditable) {
          el.innerText = String(item.prevValue ?? '');
        } else if (item.isChecked) {
          el.checked = Boolean(item.prevChecked);
        } else {
          setNativeValue(el, String(item.prevValue ?? ''));
        }
        el.dispatchEvent(new Event('input', { bubbles: true }));
        el.dispatchEvent(new Event('change', { bubbles: true }));
        el.classList.remove('genesis-ai-filled');
        if (item.prevTitle === null || item.prevTitle === undefined) {
          el.removeAttribute('title');
        } else {
          el.setAttribute('title', item.prevTitle);
        }
        restoredCount += 1;
      }
      document.querySelectorAll('.genesis-ai-submit-guard').forEach(btn => {
        btn.classList.remove('genesis-ai-submit-guard');
      });
      return restoredCount;
    })(${safeJsonArg(snapshot)})`;
    let restoredCount = 0;
    for (const frame of listTargetFrames(entry.view.webContents)) {
      try {
        restoredCount += Number((await frame.executeJavaScript(script, true)) || 0);
      } catch {
        // Ignore detached frame.
      }
    }
    return {
      restoredCount,
      undoAvailable: entry.undoStack.length > 0,
    };
  };

  const clearHighlights = async tabId => {
    const id = String(tabId || '').trim();
    const entry = entries.get(id);
    if (!entry || !entry.view || entry.view.webContents.isDestroyed()) return false;
    const script = `(() => {
      document.querySelectorAll('.genesis-ai-filled').forEach(el => el.classList.remove('genesis-ai-filled'));
      document.querySelectorAll('.genesis-ai-submit-guard').forEach(el => el.classList.remove('genesis-ai-submit-guard'));
      document.querySelectorAll('.genesis-ai-badge').forEach(el => el.remove());
      return true;
    })()`;
    for (const frame of listTargetFrames(entry.view.webContents)) {
      try {
        await frame.executeJavaScript(script, true);
      } catch {
        // Ignore detached frame.
      }
    }
    return true;
  };

  const injectNetworkTapIntoEntry = async entry => {
    if (entry?.handoff) return false;
    if (!entry || !entry.view || entry.view.webContents.isDestroyed()) return false;
    const script = `((maxItems, maxSingleBytes) => {
      if (window.__genesisApiTapInstalled) return true;
      window.__genesisApiTapInstalled = true;
      window.__genesisApiRing = [];
      window.__genesisApiReplayTemplates = new Map();
      window.__genesisApiSeq = 1;
      const SECRET_KEY_RE = /(password|passwd|pwd|secret|token|cookie|authorization|apikey|api_key|private_key|cvv|(?:^|[^a-z0-9])pin(?:$|[^a-z0-9])|passcode|credentials?|access[_-]?key|口令|密码)/i;
      const SAFE_REPLAY_HEADERS = new Set([
        'accept',
        'accept-language',
        'content-type',
        'x-requested-with',
        'x-tenant-id',
        'x-org-id',
        'x-workspace-id',
        'x-csrf-token',
        'x-xsrf-token',
      ]);
      const MULTI_PART_TLDS = new Set(['com.cn', 'gov.cn', 'org.cn', 'net.cn', 'edu.cn', 'ac.cn', 'co.uk', 'com.hk', 'com.tw']);
      const getBaseDomain = hostname => {
        const clean = String(hostname || '').toLowerCase();
        if (!clean || clean === 'localhost' || /^\\d+\\.\\d+\\.\\d+\\.\\d+$/.test(clean)) return clean;
        const parts = clean.split('.').filter(Boolean);
        if (parts.length >= 3 && MULTI_PART_TLDS.has(parts.slice(-2).join('.'))) {
          return parts.slice(-3).join('.');
        }
        return parts.length >= 2 ? parts.slice(-2).join('.') : clean;
      };
      const isSameSiteOrLocal = (reqUrlObj, pageUrlObj) => {
        if (reqUrlObj.origin === pageUrlObj.origin) return true;
        if (reqUrlObj.protocol !== pageUrlObj.protocol) return false;
        const reqHost = reqUrlObj.hostname.toLowerCase();
        const pageHost = pageUrlObj.hostname.toLowerCase();
        const localHosts = new Set(['localhost', '127.0.0.1', '[::1]']);
        if (localHosts.has(reqHost) && localHosts.has(pageHost)) return true;
        return getBaseDomain(reqHost) === getBaseDomain(pageHost);
      };
      const extractSafeHeaders = rawHeaders => {
        const out = {};
        if (!rawHeaders) return out;
        try {
          if (typeof rawHeaders.forEach === 'function') {
            rawHeaders.forEach((v, k) => {
              const lower = String(k || '').toLowerCase();
              if (SAFE_REPLAY_HEADERS.has(lower)) out[lower] = String(v || '').slice(0, 256);
            });
          } else if (Array.isArray(rawHeaders)) {
            for (const pair of rawHeaders) {
              if (!Array.isArray(pair) || pair.length < 2) continue;
              const lower = String(pair[0] || '').toLowerCase();
              if (SAFE_REPLAY_HEADERS.has(lower)) out[lower] = String(pair[1] || '').slice(0, 256);
            }
          } else if (typeof rawHeaders === 'object') {
            for (const [k, v] of Object.entries(rawHeaders)) {
              const lower = String(k || '').toLowerCase();
              if (SAFE_REPLAY_HEADERS.has(lower)) out[lower] = String(v || '').slice(0, 256);
            }
          }
        } catch {}
        return out;
      };
      const redact = (val, depth = 0, limits = {}) => {
        if (val === null || typeof val !== 'object') return val;
        if (depth > 6) {
          limits.truncated = true;
          return null;
        }
        if (Array.isArray(val)) {
          if (val.length > 2000) limits.truncated = true;
          return val.slice(0, 2000).map(item => redact(item, depth + 1, limits));
        }
        if (typeof val === 'object') {
          const out = {};
          for (const [k, v] of Object.entries(val)) {
            if (k === '__proto__') continue;
            out[k] = SECRET_KEY_RE.test(k.replace(/([a-z0-9])([A-Z])/g, '$1_$2')) ? '[REDACTED]' : redact(v, depth + 1, limits);
          }
          return out;
        }
        return val;
      };
      const extractSampleKeysMeta = (items, maxKeys = 120, maxDepth = 2) => {
        const empty = { sampleKeys: [], populatedKeyCount: 0, observedKeyCount: 0, schemaTruncated: false, nonScalarKeys: [] };
        if (!Array.isArray(items) || items.length === 0) return empty;
        const rows = [];
        for (let i = 0; i < items.length && rows.length < 8; i += 1) {
          const item = items[i];
          if (item && typeof item === 'object' && !Array.isArray(item)) rows.push(item);
        }
        if (rows.length === 0) return empty;
        const isSecretSeg = seg => SECRET_KEY_RE.test(String(seg || '').replace(/([a-z0-9])([A-Z])/g, '$1_$2'));
        const pathOrder = [];
        const pathStats = new Map();
        const topLevelKeys = new Set();
        const touch = (p, depth) => {
          let st = pathStats.get(p);
          if (!st) {
            st = { depth, hasObject: false, hasArray: false, hasScalar: false };
            pathStats.set(p, st);
            pathOrder.push(p);
          }
          return st;
        };
        const walk = (obj, prefix, depth) => {
          for (const [k, v] of Object.entries(obj)) {
            if (!k || k === '__proto__' || k.length > 120 || isSecretSeg(k)) continue;
            if (depth > 0 && k.includes('.')) continue;
            const p = prefix ? prefix + '.' + k : k;
            if (p.length > 120) continue;
            if (depth > 0 && topLevelKeys.has(p)) continue;
            const st = touch(p, depth);
            if (v === null || v === undefined) continue;
            if (Array.isArray(v)) {
              st.hasArray = true;
            } else if (typeof v === 'object') {
              st.hasObject = true;
              if (depth < maxDepth) walk(v, p, depth + 1);
            } else {
              st.hasScalar = true;
            }
          }
        };
        for (const row of rows) {
          for (const k of Object.keys(row)) {
            if (k && k !== '__proto__' && k.length <= 120) topLevelKeys.add(k);
          }
        }
        for (const row of rows) walk(row, '', 0);
        const tier1 = [];
        const tier2 = [];
        const tier3 = [];
        const nonScalarKeys = [];
        for (const p of pathOrder) {
          const st = pathStats.get(p);
          if (!st) continue;
          if (st.hasObject || st.hasArray) {
            if (st.depth === 0 && nonScalarKeys.length < 20) nonScalarKeys.push(p);
            continue;
          }
          if (st.hasScalar) {
            if (st.depth === 0) tier1.push(p);
            else tier2.push({ p, depth: st.depth });
          } else {
            tier3.push({ p, depth: st.depth });
          }
        }
        tier2.sort((a, b) => a.depth - b.depth);
        tier3.sort((a, b) => a.depth - b.depth);
        const ordered = tier1.concat(tier2.map(item => item.p), tier3.map(item => item.p));
        const sampleKeys = ordered.slice(0, maxKeys);
        return {
          sampleKeys,
          populatedKeyCount: Math.min(tier1.length + tier2.length, sampleKeys.length),
          observedKeyCount: ordered.length,
          schemaTruncated: ordered.length > sampleKeys.length,
          nonScalarKeys,
        };
      };
      const inferPaginationMeta = data => {
        if (!data || typeof data !== 'object') {
          return { itemsPath: '', itemCount: 0, totalCount: null, sampleKeys: [], observedKeyCount: 0, schemaTruncated: false, nonScalarKeys: [] };
        }
        const candidates = [
          { path: '$', arr: Array.isArray(data) ? data : null, host: data },
          { path: 'items', arr: Array.isArray(data.items) ? data.items : null, host: data },
          { path: 'list', arr: Array.isArray(data.list) ? data.list : null, host: data },
          { path: 'records', arr: Array.isArray(data.records) ? data.records : null, host: data },
          { path: 'rows', arr: Array.isArray(data.rows) ? data.rows : null, host: data },
          { path: 'data', arr: Array.isArray(data.data) ? data.data : null, host: data },
          { path: 'data.items', arr: Array.isArray(data.data?.items) ? data.data.items : null, host: data.data },
          { path: 'data.list', arr: Array.isArray(data.data?.list) ? data.data.list : null, host: data.data },
          { path: 'data.records', arr: Array.isArray(data.data?.records) ? data.data.records : null, host: data.data },
          { path: 'data.rows', arr: Array.isArray(data.data?.rows) ? data.data.rows : null, host: data.data },
          { path: 'result.items', arr: Array.isArray(data.result?.items) ? data.result.items : null, host: data.result },
          { path: 'result.list', arr: Array.isArray(data.result?.list) ? data.result.list : null, host: data.result },
          { path: 'result.records', arr: Array.isArray(data.result?.records) ? data.result.records : null, host: data.result },
          { path: 'result.rows', arr: Array.isArray(data.result?.rows) ? data.result.rows : null, host: data.result },
        ];
        const hit = candidates.find(c => Array.isArray(c.arr));
        if (!hit) {
          const innerObj =
            data.data && typeof data.data === 'object' && !Array.isArray(data.data)
              ? data.data
              : data.result && typeof data.result === 'object' && !Array.isArray(data.result)
                ? data.result
                : data;
          const objMeta = extractSampleKeysMeta([innerObj], 24, 1);
          return {
            kind: 'object',
            itemsPath: '',
            itemCount: 0,
            totalCount: null,
            ...objMeta,
          };
        }
        const host = hit.host && typeof hit.host === 'object' ? hit.host : {};
        const rawTotal = host.total ?? host.totalCount ?? host.total_count ?? data.total ?? data.totalCount ?? null;
        const totalCount = typeof rawTotal === 'number' && Number.isFinite(rawTotal) ? rawTotal : null;
        const keyMeta = extractSampleKeysMeta(hit.arr, 120, 2);
        return { kind: 'list', itemsPath: hit.path, itemCount: hit.arr.length, totalCount, ...keyMeta };
      };
      const recordResponse = (method, rawUrl, status, rawText, reqBodyText, contentType, safeReqHeaders) => {
        try {
          if (window.__genesisApiPaused || document.querySelector('input[type=password],input[autocomplete="one-time-code"],[data-login-qr],[data-captcha]')) return;
          if (status < 200 || status >= 300) return;
          if (!rawText || rawText.length > maxSingleBytes) return;
          const trimmed = rawText.trim();
          const looksJson = (contentType || '').toLowerCase().includes('json') || trimmed.startsWith('{') || trimmed.startsWith('[');
          if (!looksJson) return;
          const parsedUrl = new URL(rawUrl, window.location.href);
          const pageUrlObj = new URL(window.location.href);
          if (!isSameSiteOrLocal(parsedUrl, pageUrlObj)) return;
          const parsedJson = JSON.parse(trimmed.replace(
            /"(?:[^"\\\\]|\\\\[\\s\\S])*"|-?(?:0|[1-9][0-9]*)(?:\\.[0-9]+)?(?:[eE][+-]?[0-9]+)?/g,
            token => token.startsWith('"') || /^-?(?:0|[1-9][0-9]{0,14})$/.test(token) ? token : JSON.stringify(token),
          ));
          const limits = {};
          const safeJson = redact(parsedJson, 0, limits);
          const meta = inferPaginationMeta(safeJson);
          const reqId = 'api-' + (window.__genesisApiSeq++);
          let safeBody = null;
          let rawBodyJson = null;
          if (reqBodyText && typeof reqBodyText === 'string' && reqBodyText.length <= 16384) {
            try {
              rawBodyJson = JSON.parse(reqBodyText);
              safeBody = redact(rawBodyJson);
            } catch {
              safeBody = null;
              rawBodyJson = null;
            }
          }
          const rec = {
            reqId,
            method: String(method || 'GET').toUpperCase(),
            origin: parsedUrl.origin,
            url: parsedUrl.href,
            urlPath: parsedUrl.pathname + parsedUrl.search,
            pathname: parsedUrl.pathname,
            status,
            ...meta,
            documentUrl: window.location.href,
            truncated: Boolean(limits.truncated),
            reqBodyJson: safeBody,
            data: safeJson,
            sizeBytes: rawText.length,
            capturedAt: Date.now(),
          };
          window.__genesisApiRing.push(rec);
          // Keep replay-only headers & unredacted body inside page-local map (never returned over IPC).
          window.__genesisApiReplayTemplates.set(reqId, {
            rawBodyJson,
            safeHeaders: safeReqHeaders || {},
            sameOrigin: parsedUrl.origin === pageUrlObj.origin,
          });
          let totalBytes = window.__genesisApiRing.reduce((s, r) => s + (r.sizeBytes || 0), 0);
          while (window.__genesisApiRing.length > maxItems || totalBytes > 16 * 1024 * 1024) {
            const dropped = window.__genesisApiRing.shift();
            if (!dropped) break;
            window.__genesisApiReplayTemplates.delete(dropped.reqId);
            totalBytes -= dropped.sizeBytes || 0;
          }
        } catch {
          // Never interfere with host page network lifecycle.
        }
      };

      const origFetch = window.fetch;
      if (typeof origFetch === 'function') {
        window.fetch = function (...args) {
          if (window.__genesisApiPaused) return origFetch.apply(this, args);
          const generation = window.__genesisTapGeneration;
          const input = args[0];
          const init = args[1] || {};
          const reqUrl = typeof input === 'string' ? input : (input && input.url) || '';
          const method = (init && init.method) || (input && input.method) || 'GET';
          const bodyText = typeof init?.body === 'string' ? init.body : '';
          const safeHeaders = extractSafeHeaders(init?.headers || (input && input.headers));
          return origFetch.apply(this, args).then(resp => {
            if (window.__genesisApiPaused || generation !== window.__genesisTapGeneration) return resp;
            try {
              const ct = resp.headers && resp.headers.get ? (resp.headers.get('content-type') || '') : '';
              if (resp.ok && (ct.toLowerCase().includes('json') || !ct)) {
                resp.clone().text().then(txt => {
                  if (generation === window.__genesisTapGeneration) {
                    recordResponse(method, resp.url || reqUrl, resp.status, txt, bodyText, ct, safeHeaders);
                  }
                }).catch(() => {});
              }
            } catch {}
            return resp;
          });
        };
      }

      const origOpen = XMLHttpRequest.prototype.open;
      const origSetHeader = XMLHttpRequest.prototype.setRequestHeader;
      const origSend = XMLHttpRequest.prototype.send;
      XMLHttpRequest.prototype.open = function (method, url, ...rest) {
        this.__genesisMethod = method;
        this.__genesisUrl = url;
        this.__genesisHeaders = {};
        return origOpen.call(this, method, url, ...rest);
      };
      XMLHttpRequest.prototype.setRequestHeader = function (name, value) {
        try {
          const lower = String(name || '').toLowerCase();
          if (SAFE_REPLAY_HEADERS.has(lower)) {
            if (!this.__genesisHeaders) this.__genesisHeaders = {};
            this.__genesisHeaders[lower] = String(value || '').slice(0, 256);
          }
        } catch {}
        return origSetHeader.call(this, name, value);
      };
      XMLHttpRequest.prototype.send = function (body) {
        if (window.__genesisApiPaused) return origSend.call(this, body);
        const generation = window.__genesisTapGeneration;
        const bodyText = typeof body === 'string' ? body : '';
        this.addEventListener('load', () => {
          try {
            if (generation !== window.__genesisTapGeneration) return;
            if (!this.responseType || this.responseType === 'text') {
              const ct = this.getResponseHeader('content-type') || '';
              recordResponse(
                this.__genesisMethod || 'GET',
                this.responseURL || this.__genesisUrl || '',
                this.status,
                this.responseText || '',
                bodyText,
                ct,
                this.__genesisHeaders || {},
              );
            }
          } catch {}
        });
        return origSend.call(this, body);
      };
      return true;
    })(${MAX_CAPTURED_APIS}, ${MAX_SINGLE_API_BYTES})`;
    try {
      await entry.view.webContents.executeJavaScript(script, true);
      return true;
    } catch {
      return false;
    }
  };

  const listCapturedApis = async (tabId, keyword = '') => {
    const id = String(tabId || '').trim();
    const entry = entries.get(id);
    if (entry?.recording || entry?.handoff) return { apis: [] };
    if (!entry || !entry.view || entry.view.webContents.isDestroyed()) {
      return { apis: [] };
    }
    await injectNetworkTapIntoEntry(entry);
    if (entry.handoff) return { apis: [] };
    const kw = String(keyword || '').trim().toLowerCase().slice(0, 80);
    const script = `((kw) => {
      const ring = Array.isArray(window.__genesisApiRing) ? window.__genesisApiRing : [];
      const vis = el => Boolean(el && el.getClientRects && el.getClientRects().length) && getComputedStyle(el).visibility === 'visible';
      const fixedSel = '.el-table__fixed, .el-table__fixed-right, .el-table__fixed-left, .ant-table-fixed-left, .ant-table-fixed-right';
      const domTables = [];
      try {
        const htmlTables = [...document.querySelectorAll('table')].filter(el => vis(el) && !el.closest(fixedSel));
        for (let i = 0; i < htmlTables.length && domTables.length < 4; i += 1) {
          const t = htmlTables[i];
          const hdrRow = t.tHead?.rows?.[0] || [...t.rows].find(r => vis(r) && [...r.cells].every(c => c.tagName === 'TH'));
          if (!hdrRow) continue;
          const visHdrCells = [...hdrRow.cells].filter(vis);
          const indexedHeaders = [];
          for (let ci = 0; ci < visHdrCells.length && indexedHeaders.length < 20; ci += 1) {
            const label = (visHdrCells[ci].innerText || '').trim();
            if (label) indexedHeaders.push({ idx: ci, label });
          }
          if (!indexedHeaders.length) continue;
          let dataRows = [];
          for (const b of t.tBodies) {
            const vRows = [...b.rows].filter(vis);
            if (dataRows.length < 8) dataRows.push(...vRows.slice(0, 8 - dataRows.length));
          }
          if (!dataRows.length) {
            const wrapper = t.closest('.ant-table-container, .ant-table, .el-table, .layui-table-box');
            const bodyT = htmlTables.find(c => c !== t && !c.tHead?.rows?.length && wrapper?.contains(c));
            if (bodyT) {
              for (const b of bodyT.tBodies) {
                const vRows = [...b.rows].filter(vis);
                if (dataRows.length < 8) dataRows.push(...vRows.slice(0, 8 - dataRows.length));
              }
            }
          }
          if (!dataRows.length) continue;
          const sampleColumns = {};
          for (const h of indexedHeaders) sampleColumns[h.label] = [];
          for (const r of dataRows) {
            const visCells = [...r.cells].filter(vis);
            const useCompact = visCells.length === indexedHeaders.length && visHdrCells.length !== visCells.length;
            for (let hi = 0; hi < indexedHeaders.length; hi += 1) {
              const h = indexedHeaders[hi];
              const cell = visCells[useCompact ? hi : h.idx];
              sampleColumns[h.label].push((cell?.innerText || '').trim().slice(0, 120));
            }
          }
          domTables.push({ table_index: domTables.length + 1, headers: indexedHeaders.map(h => h.label), sampleColumns });
        }
      } catch {}
      const SECRET_RE = /(password|passwd|pwd|secret|token|cookie|authorization|apikey|api_key|private_key|cvv|(?:^|[^a-z0-9])pin(?:$|[^a-z0-9])|passcode|credentials?|access[_-]?key|口令|密码)/i;
      const normCell = v => {
        if (v === null || v === undefined) return '';
        const s = String(v).replace(/[\\u200B-\\u200D\\uFEFF]/g, '').replace(/\\s+/g, ' ').trim();
        return s === '[REDACTED]' ? '' : s;
      };
      const readPath = (row, pathStr) => {
        if (!row || typeof row !== 'object' || !pathStr) return null;
        if (Object.prototype.hasOwnProperty.call(row, pathStr)) {
          const d = row[pathStr];
          return d !== null && typeof d === 'object' ? null : d;
        }
        let cur = row;
        for (const seg of String(pathStr).split('.')) {
          if (!cur || typeof cur !== 'object' || Array.isArray(cur) || !Object.prototype.hasOwnProperty.call(cur, seg)) return null;
          cur = cur[seg];
        }
        return cur !== null && typeof cur === 'object' ? null : cur;
      };
      const readItems = (data, itemsPath) => {
        if (!data || !itemsPath) return [];
        if (itemsPath === '$') return Array.isArray(data) ? data : [];
        let cur = data;
        for (const seg of String(itemsPath).split('.')) {
          if (!cur || typeof cur !== 'object') return [];
          cur = cur[seg];
        }
        return Array.isArray(cur) ? cur : [];
      };
      const valsMatch = (dv, av) => {
        if (!dv || !av) return false;
        if (dv === av) return true;
        if ((dv.endsWith('...') || dv.endsWith('…')) && dv.length >= 4) {
          const pref = dv.replace(/(?:\\.\\.\\.|…)+$/, '').trim();
          if (pref.length >= 3 && av.startsWith(pref)) return true;
        }
        if (/^\\d{4}-\\d{2}-\\d{2}$/.test(dv) && (av.startsWith(dv + ' ') || av.startsWith(dv + 'T'))) return true;
        if (dv.length <= 18 && av.length <= 18 && /^[-+]?[\\d,]+(?:\\.\\d+)?$/.test(dv) && /^[-+]?[\\d,]+(?:\\.\\d+)?$/.test(av)) {
          const dn = Number(dv.replace(/,/g, ''));
          const an = Number(av.replace(/,/g, ''));
          if (Number.isFinite(dn) && Number.isFinite(an) && Math.abs(dn) < 1e15 && dn === an) return true;
        }
        return false;
      };
      const computeAlign = (rec) => {
        if (!domTables.length || !rec.itemsPath || !rec.data) return null;
        const rows = readItems(rec.data, rec.itemsPath).filter(x => x && typeof x === 'object' && !Array.isArray(x)).slice(0, 20);
        if (!rows.length) return null;
        const keys = (Array.isArray(rec.sampleKeys) ? rec.sampleKeys : [])
          .filter(k => typeof k === 'string' && k && !SECRET_RE.test(k.replace(/([a-z0-9])([A-Z])/g, '$1_$2')))
          .slice(0, 120);
        const apiColVals = new Map();
        for (const key of keys) {
          const vals = rows.map(row => normCell(readPath(row, key)));
          if (vals.some(Boolean)) apiColVals.set(key, vals);
        }
        if (!apiColVals.size) return null;
        let best = null;
        for (const tbl of domTables) {
          const matchedCols = [];
          const unmatchedHeaders = [];
          for (const header of tbl.headers) {
            const domVals = (tbl.sampleColumns[header] || []).slice(0, 8).map(normCell);
            const nonEmpty = domVals.filter(Boolean);
            if (!nonEmpty.length) { unmatchedHeaders.push(header); continue; }
            const cands = [];
            for (const [key, apiVals] of apiColVals.entries()) {
              const pairLen = Math.min(domVals.length, apiVals.length);
              let posHits = 0;
              for (let i = 0; i < pairLen; i += 1) {
                if (domVals[i] && valsMatch(domVals[i], apiVals[i])) posHits += 1;
              }
              const pool = apiVals.filter(Boolean);
              const used = new Array(pool.length).fill(false);
              let setHits = 0;
              for (const dv of nonEmpty) {
                for (let j = 0; j < pool.length; j += 1) {
                  if (!used[j] && valsMatch(dv, pool[j])) { used[j] = true; setHits += 1; break; }
                }
              }
              const exactScore = Math.max(posHits / nonEmpty.length, (setHits / nonEmpty.length) * 0.92);
              const minOk = Math.max(posHits, setHits) >= 2 || (nonEmpty.length === 1 && nonEmpty[0].length >= 2 && posHits === 1);
              if (exactScore >= 0.6 && minOk) {
                cands.push({ key, match: 'exact_value', score: Math.round(exactScore * 100) / 100 });
                continue;
              }
              if (pairLen >= 4) {
                const pairs = [];
                for (let i = 0; i < pairLen; i += 1) {
                  if (domVals[i] && apiVals[i]) pairs.push([domVals[i], apiVals[i]]);
                }
                if (pairs.length >= 4) {
                  const d2a = new Map();
                  const a2d = new Map();
                  let ok = true;
                  for (const [dv, av] of pairs) {
                    if (d2a.has(dv) && d2a.get(dv) !== av) { ok = false; break; }
                    if (a2d.has(av) && a2d.get(av) !== dv) { ok = false; break; }
                    d2a.set(dv, av);
                    a2d.set(av, dv);
                  }
                  if (ok && d2a.size >= 2 && d2a.size < pairs.length && a2d.size === d2a.size) {
                    cands.push({ key, match: 'partition_match', score: 0.78 });
                  }
                }
              }
            }
            if (!cands.length) { unmatchedHeaders.push(header); continue; }
            cands.sort((a, b) => (a.match !== b.match ? (a.match === 'exact_value' ? -1 : 1) : b.score - a.score));
            const top = cands[0];
            const tied = cands.slice(1).filter(c => c.match === top.match && top.score - c.score <= 0.05).map(c => c.key).slice(0, 3);
            matchedCols.push({ header: String(header).slice(0, 80), field: top.key, match: top.match, score: top.score, ...(tied.length ? { ambiguousWith: tied } : {}) });
          }
          if (matchedCols.length > 0) {
            const exactCount = matchedCols.filter(c => c.match === 'exact_value').length;
            const res = {
              matchedColumns: matchedCols.length,
              exactColumns: exactCount,
              totalTableColumns: tbl.headers.length,
              tableIndex: tbl.table_index,
              columns: matchedCols.slice(0, 20),
              ...(unmatchedHeaders.length ? { unmatchedHeaders: unmatchedHeaders.slice(0, 12) } : {}),
            };
            if (!best || res.exactColumns > best.exactColumns || (res.exactColumns === best.exactColumns && res.matchedColumns > best.matchedColumns)) {
              best = res;
            }
          }
        }
        if (!best) return null;
        delete best.exactColumns;
        return best;
      };
      const curHref = (typeof window !== 'undefined' && window && window.location && window.location.href) || '';
      const routeKeyOf = (rawUrl) => {
        if (!rawUrl || typeof rawUrl !== 'string') return '';
        try {
          const u = curHref ? new URL(rawUrl, curHref) : new URL(rawUrl);
          const p = '/' + String(u.pathname || '').replace(/^\/+|\/+$/g, '');
          const h = String(u.hash || '');
          if (h.startsWith('#/') || h.startsWith('#!/')) {
            const hRoute = h.replace(/^#!?/, '').split('?')[0].replace(/^\/+|\/+$/g, '');
            return u.origin + p + '#/' + hRoute;
          }
          return u.origin + p;
        } catch {
          return '';
        }
      };
      const curRouteKey = routeKeyOf(curHref);
      return ring
        .filter(r => {
          if (r && r.documentUrl && curRouteKey) {
            const recRouteKey = routeKeyOf(r.documentUrl);
            if (recRouteKey && recRouteKey !== curRouteKey) return false;
          }
          return !kw || String(r.urlPath || '').toLowerCase().includes(kw) || (r.sampleKeys || []).some(k => k.toLowerCase().includes(kw));
        })
        .slice(-20)
        .reverse()
        .map(r => {
          const tableAlignment = computeAlign(r);
          return {
            reqId: r.reqId,
            method: r.method,
            urlPath: r.urlPath,
            status: r.status,
            kind: r.kind || (r.itemCount > 0 ? 'list' : 'object'),
            itemsPath: r.itemsPath,
            itemCount: r.itemCount,
            totalCount: r.totalCount,
            sampleKeys: r.sampleKeys,
            ...(typeof r.populatedKeyCount === 'number' ? { populatedKeyCount: r.populatedKeyCount } : {}),
            ...(typeof r.observedKeyCount === 'number' ? { observedKeyCount: r.observedKeyCount } : {}),
            ...(r.schemaTruncated ? { schemaTruncated: true } : {}),
            ...(Array.isArray(r.nonScalarKeys) && r.nonScalarKeys.length ? { nonScalarKeys: r.nonScalarKeys } : {}),
            ...(tableAlignment ? { tableAlignment } : {}),
            ...(r.documentUrl ? { documentUrl: r.documentUrl } : {}),
            source: 'page_tap',
            capturedAt: r.capturedAt,
          };
        });
    })(${safeJsonArg(kw)})`;
    try {
      const apis = await entry.view.webContents.executeJavaScript(script, true);
      return { apis: Array.isArray(apis) ? apis : [] };
    } catch {
      return { apis: [] };
    }
  };

  const getCapturedApiData = async (tabId, reqId) => {
    const id = String(tabId || '').trim();
    const cleanReqId = String(reqId || '').trim().slice(0, 40);
    const entry = entries.get(id);
    if (entry?.recording) throw Error('TAB_RECORDING_IN_PROGRESS');
    if (entry?.picker || entry?.automation || entry?.handoff) throw Error('TAB_BUSY_WITH_AI');
    if (!entry || !entry.view || entry.view.webContents.isDestroyed() || !cleanReqId) {
      return null;
    }
    const script = `((reqId) => {
      const ring = Array.isArray(window.__genesisApiRing) ? window.__genesisApiRing : [];
      const hit = ring.find(r => r.reqId === reqId);
      if (!hit) return null;
      return {
        reqId: hit.reqId,
        method: hit.method,
        urlPath: hit.urlPath,
        itemsPath: hit.itemsPath,
        itemCount: hit.itemCount,
        totalCount: hit.totalCount,
        truncated: hit.truncated === true,
        data: hit.data,
      };
    })(${safeJsonArg(cleanReqId)})`;
    try {
      return await entry.view.webContents.executeJavaScript(script, true);
    } catch {
      return null;
    }
  };

  const fetchPaginatedApi = async (tabId, options = {}) => {
    const id = String(tabId || '').trim();
    const entry = entries.get(id);
    if (entry?.recording) throw Error('TAB_RECORDING_IN_PROGRESS');
    if (entry?.picker || entry?.automation || entry?.handoff) throw Error('TAB_BUSY_WITH_AI');
    if (!entry || !entry.view || entry.view.webContents.isDestroyed()) {
      throw new Error('当前工作台页面尚未激活，无法执行接口分页抓取');
    }
    const templateReqId = String(options.templateReqId || options.template_req_id || '').trim().slice(0, 40);
    const pageParam = String(options.pageParam || options.page_param || 'page').trim().slice(0, 40);
    if (!templateReqId) {
      throw new Error('TEMPLATE_REQUIRED: 分页拉取必须引用同会话已捕获的只读接口 templateReqId');
    }
    if (!ALLOWED_PAGE_PARAM_KEYS.has(pageParam.toLowerCase())) {
      throw new Error(`INVALID_PAGE_PARAM: 仅允许替换白名单分页字段，拒绝字段 "${pageParam}"`);
    }
    const maxPages = Math.max(1, Math.min(MAX_PAGINATED_PAGES, Number(options.maxPages || options.max_pages) || 20));
    const delayMs = Math.max(MIN_PAGINATED_DELAY_MS, Math.min(2000, Number(options.delayMs || options.delay_ms) || 220));
    const postApproved = Boolean(options.postApproved || options.post_approved);
    const offloadToDisk = options.offloadToDisk !== false;

    const script = `((templateReqId, pageParam, maxPages, maxItems, delayMs, postApproved) => {
      const ring = Array.isArray(window.__genesisApiRing) ? window.__genesisApiRing : [];
      const tpl = ring.find(r => r.reqId === templateReqId);
      if (!tpl) {
        return { ok: false, status: 'template_not_found', items: [], pagesFetched: 0 };
      }
      if (tpl.method !== 'GET' && tpl.method !== 'POST') {
        return { ok: false, status: 'method_not_allowed', method: tpl.method, items: [], pagesFetched: 0 };
      }
      if (tpl.method === 'POST' && !postApproved) {
        return {
          ok: false,
          status: 'requires_post_approval',
          method: 'POST',
          urlPath: tpl.urlPath,
          pageParam,
          items: [],
          pagesFetched: 0,
        };
      }
      const replayMeta = window.__genesisApiReplayTemplates instanceof Map
        ? window.__genesisApiReplayTemplates.get(templateReqId)
        : null;
      const SECRET_KEY_RE = /(password|passwd|pwd|secret|token|cookie|authorization|apikey|api_key|private_key|cvv|(?:^|[^a-z0-9])pin(?:$|[^a-z0-9])|passcode|credentials?|access[_-]?key|口令|密码)/i;
      const redact = (val, depth = 0) => {
        if (depth > 6 || val === null || val === undefined) return val;
        if (Array.isArray(val)) return val.map(item => redact(item, depth + 1));
        if (typeof val === 'object') {
          const out = {};
          for (const [k, v] of Object.entries(val)) {
            out[k] = SECRET_KEY_RE.test(k.replace(/([a-z0-9])([A-Z])/g, '$1_$2')) ? '[REDACTED]' : redact(v, depth + 1);
          }
          return out;
        }
        return val;
      };
      const extractByPath = (obj, path) => {
        if (!path || path === '$') return Array.isArray(obj) ? obj : [];
        const segs = path.split('.');
        let cur = obj;
        for (const s of segs) {
          if (!cur || typeof cur !== 'object') return [];
          cur = cur[s];
        }
        return Array.isArray(cur) ? cur : [];
      };
      const extractNextCursor = obj => {
        if (!obj || typeof obj !== 'object') return null;
        const candidates = [
          obj.next_cursor,
          obj.nextCursor,
          obj.cursor,
          obj.data?.next_cursor,
          obj.data?.nextCursor,
          obj.data?.cursor,
          obj.result?.next_cursor,
          obj.result?.nextCursor,
        ];
        for (const c of candidates) {
          if (typeof c === 'string' && c.trim()) return c.trim();
          if (typeof c === 'number' && Number.isFinite(c)) return String(c);
        }
        return null;
      };
      const MULTI_PART_TLDS = new Set(['com.cn', 'gov.cn', 'org.cn', 'net.cn', 'edu.cn', 'ac.cn', 'co.uk', 'com.hk', 'com.tw']);
      const getBaseDomain = hostname => {
        const clean = String(hostname || '').toLowerCase();
        if (!clean || clean === 'localhost' || /^\\d+\\.\\d+\\.\\d+\\.\\d+$/.test(clean)) return clean;
        const parts = clean.split('.').filter(Boolean);
        if (parts.length >= 3 && MULTI_PART_TLDS.has(parts.slice(-2).join('.'))) {
          return parts.slice(-3).join('.');
        }
        return parts.length >= 2 ? parts.slice(-2).join('.') : clean;
      };
      const isSameSiteOrLocal = (reqUrlObj, pageUrlObj) => {
        if (reqUrlObj.origin === pageUrlObj.origin) return true;
        if (reqUrlObj.protocol !== pageUrlObj.protocol) return false;
        const localHosts = new Set(['localhost', '127.0.0.1', '[::1]']);
        if (localHosts.has(reqUrlObj.hostname.toLowerCase()) && localHosts.has(pageUrlObj.hostname.toLowerCase())) return true;
        return getBaseDomain(reqUrlObj.hostname) === getBaseDomain(pageUrlObj.hostname);
      };
      const sleep = ms => new Promise(r => setTimeout(r, ms));
      return (async () => {
        const collected = [];
        let pagesFetched = 0;
        const expectedTotal = tpl.totalCount;
        const baseUrl = new URL(tpl.url);
        const pageUrlObj = new URL(window.location.href);
        if (!isSameSiteOrLocal(baseUrl, pageUrlObj)) {
          return { ok: false, status: 'origin_mismatch', items: [], pagesFetched: 0 };
        }
        const firstPageItems = extractByPath(tpl.data, tpl.itemsPath);
        const isOffsetMode = pageParam.toLowerCase() === 'offset';
        const isCursorMode = pageParam.toLowerCase() === 'cursor';
        const pageSize = firstPageItems.length > 0 ? firstPageItems.length : 20;
        const baseBody = (replayMeta && replayMeta.rawBodyJson && typeof replayMeta.rawBodyJson === 'object')
          ? replayMeta.rawBodyJson
          : (tpl.reqBodyJson && typeof tpl.reqBodyJson === 'object' ? tpl.reqBodyJson : null);
        const rawStart = baseUrl.searchParams.get(pageParam) ?? (baseBody && baseBody[pageParam]);
        const startVal = rawStart !== null && rawStart !== undefined && rawStart !== '' ? Number(rawStart) : (isOffsetMode ? 0 : 1);
        const isFirstPageCaptured = isCursorMode
          ? firstPageItems.length > 0
          : (isOffsetMode ? startVal === 0 : startVal === 1);
        let nextCursor = isCursorMode ? extractNextCursor(tpl.data) : null;
        if (isFirstPageCaptured && firstPageItems.length > 0) {
          collected.push(...firstPageItems);
          pagesFetched = 1;
          if (expectedTotal !== null && collected.length >= expectedTotal) {
            return { ok: true, status: 'completed', method: tpl.method, urlPath: tpl.urlPath, pagesFetched, totalCount: expectedTotal, items: collected.slice(0, maxItems) };
          }
          if (isCursorMode && !nextCursor) {
            return { ok: true, status: 'completed', method: tpl.method, urlPath: tpl.urlPath, pagesFetched, totalCount: expectedTotal ?? collected.length, items: collected.slice(0, maxItems) };
          }
        }
        const firstFetchPage = pagesFetched === 1 ? 2 : 1;
        let lastCursor = null;
        for (let page = firstFetchPage; page <= maxPages; page += 1) {
          if (collected.length >= maxItems) break;
          if (isCursorMode) {
            if (!nextCursor || nextCursor === lastCursor) break;
            lastCursor = nextCursor;
          }
          await sleep(delayMs);
          const nextParamValue = isCursorMode ? nextCursor : (isOffsetMode ? (page - 1) * pageSize : page);
          const nextUrl = new URL(tpl.url);
          const replayHeaders = {
            ...(replayMeta?.safeHeaders || {}),
            Accept: 'application/json',
          };
          const fetchOpts = {
            method: tpl.method,
            credentials: baseUrl.origin === pageUrlObj.origin ? 'same-origin' : 'include',
            headers: replayHeaders,
          };
          if (tpl.method === 'GET') {
            nextUrl.searchParams.set(pageParam, String(nextParamValue));
          } else {
            const bodyClone = baseBody ? { ...baseBody } : {};
            bodyClone[pageParam] = nextParamValue;
            fetchOpts.headers['Content-Type'] = 'application/json';
            fetchOpts.body = JSON.stringify(bodyClone);
          }
          const resp = await window.fetch(nextUrl.href, fetchOpts);
          if (resp.status === 401 || resp.status === 403) {
            return { ok: false, status: 'SESSION_EXPIRED', httpStatus: resp.status, pagesFetched, items: collected };
          }
          if (resp.status === 429) {
            return { ok: false, status: 'RATE_LIMITED', httpStatus: resp.status, pagesFetched, items: collected };
          }
          if (!resp.ok) {
            return { ok: false, status: 'HTTP_ERROR', httpStatus: resp.status, pagesFetched, items: collected };
          }
          const json = redact(await resp.json());
          const pageItems = extractByPath(json, tpl.itemsPath);
          pagesFetched += 1;
          if (!pageItems.length) break;
          collected.push(...pageItems);
          if (isCursorMode) {
            nextCursor = extractNextCursor(json);
          }
          if (expectedTotal !== null && collected.length >= expectedTotal) break;
        }
        return {
          ok: true,
          status: 'completed',
          method: tpl.method,
          urlPath: tpl.urlPath,
          pagesFetched,
          totalCount: expectedTotal ?? collected.length,
          items: collected.slice(0, maxItems),
        };
      })();
    })(${safeJsonArg(templateReqId)}, ${safeJsonArg(pageParam)}, ${maxPages}, ${MAX_PAGINATED_ITEMS}, ${delayMs}, ${postApproved})`;

    const result = await entry.view.webContents.executeJavaScript(script, true);
    if (offloadToDisk && result && result.ok && Array.isArray(result.items) && result.items.length > 0) {
      try {
        const strippedRunId = String(options.runId || '').replace(/[^A-Za-z0-9_-]/g, '').slice(0, 64);
        const cleanRunId = strippedRunId || `api_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
        const runsBase = path.resolve(resolveRunsBaseDir());
        const dataDir = path.resolve(runsBase, cleanRunId, 'data');
        if (!dataDir.startsWith(runsBase + path.sep)) {
          throw new Error('Invalid offload path');
        }
        fs.mkdirSync(dataDir, { recursive: true });
        const rawJsonPath = path.join(dataDir, 'raw_records.json');
        fs.writeFileSync(rawJsonPath, JSON.stringify(result.items, null, 2), 'utf8');
        result.rawJsonPath = rawJsonPath;
        result.runId = cleanRunId;
        result.itemCount = result.items.length;
        // Avoid pushing huge multi-megabyte arrays into Renderer RAM when offloaded to disk.
        if (result.items.length > 200 || options.offloadOnly) {
          result.sampleItems = result.items.slice(0, 10);
          result.items = result.sampleItems;
          result.offloaded = true;
        }
      } catch {
        // Non-fatal: fall back to inline items if disk offload fails.
      }
    }
    if (result?.ok) {
      // The compatibility collector has no source snapshot or complete key proof.
      result.status = 'coverage_unverified';
    }
    return result;
  };

  const injectAiActiveFrameStyle = async (entry, active) => {
    if (!entry || !entry.view || entry.view.webContents.isDestroyed()) return false;
    const script = `((active) => {
      const OVERLAY_ID = '__genesis_workbench_ai_active_ring__';
      const existing = document.getElementById(OVERLAY_ID);
      if (!active) {
        if (existing) existing.remove();
        return true;
      }
      if (!existing) {
        const el = document.createElement('div');
        el.id = OVERLAY_ID;
        el.setAttribute('aria-hidden', 'true');
        el.style.cssText = [
          'position: fixed',
          'inset: 0',
          'pointer-events: none',
          'z-index: 2147483645',
          'box-shadow: inset 0 0 0 2px rgba(37, 99, 235, 0.52), inset 0 0 18px rgba(37, 99, 235, 0.14)',
          'transition: opacity 0.18s ease',
        ].join(';');
        (document.body || document.documentElement).appendChild(el);
      }
      return true;
    })(${Boolean(active)})`;
    try {
      await entry.view.webContents.executeJavaScript(script, true);
      return true;
    } catch {
      return false;
    }
  };

  const setAiActiveVisual = async (tabId, active) => {
    const id = String(tabId || '').trim();
    const entry = entries.get(id);
    if (!entry) return false;
    if (active && entry.automation) return false;
    entry.aiActive = Boolean(active);
    syncBackgroundThrottling(entry);
    return injectAiActiveFrameStyle(entry, entry.aiActive);
  };

  const executePageAction = async (tabId, rawAction, policy) => {
    const cleanPolicy = String(policy || 'read_only').trim().toLowerCase();
    const action = rawAction && typeof rawAction === 'object' ? rawAction : {};
    const actionType = String(action.type || '').trim().toLowerCase();
    const id = String(tabId || '').trim();
    const entry = entries.get(id);
    if (entry?.recording) throw Error('TAB_RECORDING_IN_PROGRESS');
    if (entry?.picker || entry?.automation || entry?.handoff) throw Error('TAB_BUSY_WITH_AI');
    if (!entry || !entry.view || entry.view.webContents.isDestroyed()) {
      throw new Error('当前工作台页面尚未激活，无法执行浏览器操作');
    }
    const allowedReadOnlyTypes = new Set(['scroll', 'wait']);
    if (cleanPolicy !== 'guided_auto' && !allowedReadOnlyTypes.has(actionType)) {
      throw new Error(`READ_ONLY_POLICY_BLOCKED: 当前处于「仅查看」模式，已阻止执行 ${actionType || 'write'} 操作`);
    }

    const contents = entry.view.webContents;

    if (actionType === 'wait') {
      const failed = {ok:false, status:'outcome_unknown', actionType};
      if (!validTarget(action.target) || !contents.executeJavaScriptInIsolatedWorld) return failed;
      const url = contents.getURL();
      const revision = entry.fillNavigationRevision;
      const deadline = Date.now() + Math.max(100, Math.min(MAX_WAIT_ACTION_MS, Number(action.ms) || 600));
      const current = () => entry.view?.webContents === contents && !contents.isDestroyed() && contents.getURL() === url &&
        entry.fillNavigationRevision === revision && !entry.picker && !entry.recording && Date.now() < deadline;
      const code = '(' + inspectTargets.toString() + ')(' + JSON.stringify({action:'visible',spec:action.target}) + ')';
      while (current()) {
        const visible = await contents.executeJavaScriptInIsolatedWorld(1007, [{code}], false).catch(() => false);
        if (visible === true && current()) return {ok:true, status:'executed', actionType, outcomeVerified:true};
        await new Promise(resolve => setTimeout(resolve, 60));
      }
      return failed;
    }

    if (actionType === 'go_back') {
      const moved = goBack(id);
      if (moved) await new Promise(resolve => setTimeout(resolve, 400));
      return { ok: moved, status: moved ? 'executed' : 'noop', actionType, url: contents.getURL() || entry.lastUrl || '' };
    }

    if (actionType === 'navigate') {
      const parsed = parseSafeWebUrl(action.url);
      if (Array.isArray(action.allowedOrigins) && action.allowedOrigins.length > 0) {
        const normalizedOrigins = action.allowedOrigins.map(o => String(o || '').trim().toLowerCase()).filter(Boolean);
        if (!normalizedOrigins.includes(parsed.origin.toLowerCase())) {
          throw new Error(`ORIGIN_NOT_ALLOWED: 禁止跳转至白名单之外的站点 (${parsed.origin})`);
        }
      }
      entry.lastUrl = parsed.href;
      await contents.loadURL(parsed.href);
      if (contents.isDestroyed() || entry.view?.webContents !== contents || contents.getURL() !== parsed.href) {
        return { ok:false, status:'outcome_unknown', actionType };
      }
      return {
        ok: true,
        status: 'executed',
        actionType,
        url: parsed.href,
        title: contents.getTitle() || entry.title || '',
      };
    }

    if (actionType === 'fill') {
      const fillItems = Array.isArray(action.fillItems || action.fill_items)
        ? (action.fillItems || action.fill_items)
        : [];
      if (!action.fillGuard) throw Error('FILL_PLAN_STALE');
      const fillResult = await applyFillPlan(id, fillItems, cleanPolicy, action.fillGuard);
      const verified = fillItems.length > 0 && fillItems.length === fillResult.appliedCount && !fillResult.skipped.length;
      return {
        ok: verified,
        status: verified ? 'executed' : 'outcome_unknown',
        actionType,
        appliedCount: fillResult.appliedCount,
        skipped: fillResult.skipped,
        undoAvailable: fillResult.undoAvailable,
        submitGuardHighlighted: fillResult.submitGuardHighlighted,
        url: contents.getURL() || entry.lastUrl || '',
      };
    }

    if (actionType === 'scroll') {
      const direction = String(action.direction || 'down').trim().toLowerCase();
      const amount = Math.max(120, Math.min(2400, Number(action.amount) || 560));
      const scrollScript = `((dir, amt) => {
        if (dir === 'top') window.scrollTo({ top: 0, behavior: 'smooth' });
        else if (dir === 'bottom') window.scrollTo({ top: document.body.scrollHeight, behavior: 'smooth' });
        else if (dir === 'up') window.scrollBy({ top: -amt, behavior: 'smooth' });
        else window.scrollBy({ top: amt, behavior: 'smooth' });
        return { scrollY: Math.round(window.scrollY || 0), scrollHeight: Math.round(document.body.scrollHeight || 0) };
      })(${safeJsonArg(direction)}, ${amount})`;
      const pos = await contents.executeJavaScript(scrollScript, true);
      await new Promise(resolve => setTimeout(resolve, 250));
      return { ok: true, status: 'executed', actionType, direction, ...pos, url: contents.getURL() || entry.lastUrl || '' };
    }

    if (actionType === 'click') {
      const elementId = String(action.elementId || action.element_id || '').trim().slice(0, 64);
      const labelHint = String(action.label || action.text || '').trim().slice(0, 100);
      const ariaLabelHint = String(action.ariaLabel || action.aria_label || '').trim().slice(0, 100);
      const textHint = String(action.text || '').trim().slice(0, 100);
      const testIdHint = String(action.testId || action.test_id || '').trim().slice(0, 80);
      const cssHint = String(action.cssHint || action.css_hint || '').trim().slice(0, 200);
      const hrefHint = String(action.href || '').trim().slice(0, 200);
      const containerTextHint = String(action.containerText || action.container_text || '').trim().slice(0, 80);
      const humanApproved = Boolean(action.humanApproved || action.human_approved);
      const guarded = cleanPolicy === 'guided_auto' || action.requireApprovalGuard === true;
      if (guarded && humanApproved && !action.approvalGuard) {
        return { ok: false, status: 'approval_stale', actionType, url: contents.getURL() };
      }
      const approvalId = guarded && humanApproved ? action.approvalGuard : null;
      const approval = approvalId ? entry.clickApproval?.get(approvalId) : null;
      const navigationRevision = entry.fillNavigationRevision || 0;
      const actionUrl = contents.getURL();
      if (approvalId) {
        entry.clickApproval?.delete(approvalId);
        if (!approval || Date.now() - approval.created > 120000 || approval.contents !== contents || approval.url !== actionUrl
            || approval.navigationRevision !== navigationRevision) {
          return { ok: false, status: 'approval_stale', actionType, url: actionUrl };
        }
      }
      const rawWait = action.waitTimeoutMs ?? action.wait_timeout_ms;
      const waitTimeoutMs = rawWait === undefined || rawWait === null
        ? 2500
        : Math.max(0, Math.min(6000, Number(rawWait) || 0));

      if (!elementId && !labelHint && !ariaLabelHint && !textHint && !testIdHint && !cssHint && !hrefHint) {
        throw new Error('点击操作缺少目标元素标识 (elementId / label / locator)');
      }

      const clickParams = {
        elementId,
        labelHint,
        ariaLabelHint,
        textHint,
        testIdHint,
        cssHint,
        hrefHint,
        containerTextHint,
        humanApproved: !guarded && humanApproved,
        forceReview: false,
        approvalId: approval ? approvalId : null,
        reviewId: guarded ? randomUUID() : null,
      };

      const clickScript = `((params) => {
        const {
          elementId,
          labelHint,
          ariaLabelHint,
          textHint,
          testIdHint,
          cssHint,
          hrefHint,
          containerTextHint,
          humanApproved,
          forceReview,
          approvalId,
          reviewId,
        } = params;
        const HIGH_RISK_RE = /(提交|审批通过|批准|确认支付|立即支付|确认付款|付款|打款|转账|删除|彻底删除|驳回|作废|注销|归档并关闭|确认报送|submit|approve|pay\\s*now|checkout|delete|remove\\s*permanently|confirm\\s*payment|reject)/i;
        const SECRET_RE = /(password|passwd|pwd|secret|token|pin|cvv|passcode|密码|口令)/i;
        const clean = s => String(s || '').replace(/\\s+/g, ' ').trim();
        const isVisible = el => {
          if (!el || !(el instanceof HTMLElement)) return false;
          const style = window.getComputedStyle(el);
          if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') return false;
          const rect = el.getBoundingClientRect();
          return rect.width > 0 && rect.height > 0;
        };
        const getOwnText = el => clean(el.innerText || el.value || '');
        const getAria = el => clean(el.getAttribute('aria-label') || el.getAttribute('title') || '');
        const SENSITIVE_QS_RE = /(token|ticket|secret|key|code|auth|pass|sig|session|cookie)/i;
        const getCleanHref = el => {
          const link = el.tagName.toLowerCase() === 'a' ? el : (el.closest ? el.closest('a[href]') : null);
          if (!link) return '';
          const raw = link.getAttribute('href') || '';
          if (!raw || raw.startsWith('javascript:') || raw === '#') return '';
          try {
            const u = new URL(raw, window.location.href);
            const safeParams = new URLSearchParams();
            for (const [k, v] of u.searchParams.entries()) {
              if (!SENSITIVE_QS_RE.test(k)) safeParams.append(k, v);
            }
            const qs = safeParams.toString();
            return (u.pathname + (qs ? '?' + qs : '')).slice(0, 200);
          } catch {
            return raw.split('?')[0].slice(0, 200);
          }
        };
        const getContainerText = el => {
          let cur = el.parentElement;
          for (let d = 0; cur && d < 6; d += 1, cur = cur.parentElement) {
            const cTag = cur.tagName.toLowerCase();
            if (cTag === 'body' || cTag === 'main' || cTag === 'html') break;
            const cls = typeof cur.className === 'string' ? cur.className.toLowerCase() : '';
            const cRole = (cur.getAttribute('role') || '').toLowerCase();
            const isCardOrRow = cTag === 'tr' || cTag === 'li' || cTag === 'article' || cRole === 'row' || cRole === 'listitem'
              || /(card|item|row|tile|panel)/.test(cls);
            if (!isCardOrRow) continue;
            const heading = cur.querySelector('h1, h2, h3, h4, h5, [class*="title"], [class*="name"], strong, td:first-child');
            const cand = clean(heading ? heading.innerText : '');
            if (cand && cand.length <= 80 && !SECRET_RE.test(cand)) return cand.slice(0, 60);
          }
          return '';
        };
        const buildStableCss = el => {
          if (!el || !(el instanceof HTMLElement)) return '';
          if (el.id) return '#' + CSS.escape(el.id);
          const dt = el.getAttribute('data-testid');
          if (dt) return '[data-testid="' + CSS.escape(dt) + '"]';
          const aria = clean(el.getAttribute('aria-label') || '');
          if (aria && aria.length <= 80) return el.tagName.toLowerCase() + '[aria-label="' + CSS.escape(aria) + '"]';
          const segs = [];
          let cur = el;
          for (let depth = 0; cur && cur.nodeType === 1 && depth < 4; depth += 1) {
            const tag = cur.tagName.toLowerCase();
            if (tag === 'body' || tag === 'html') break;
            if (cur.id) {
              segs.unshift('#' + CSS.escape(cur.id));
              break;
            }
            const parent = cur.parentElement;
            let seg = tag;
            if (parent) {
              const sameTag = Array.from(parent.children).filter(c => c.tagName === cur.tagName);
              if (sameTag.length > 1) {
                const pos = sameTag.indexOf(cur) + 1;
                seg += ':nth-of-type(' + pos + ')';
              }
            }
            segs.unshift(seg);
            cur = parent;
          }
          return segs.join(' > ').slice(0, 180);
        };

        const CANDIDATE_SEL = 'a, button, [role="button"], [role="tab"], [role="menuitem"], [role="link"], input[type="submit"], input[type="button"], .ant-menu-item, .el-menu-item';
        // Every supplied identifier is a constraint. Never select the first or a partial label.
        const resolveTarget = () => {
          let candidates = Array.from(document.querySelectorAll(CANDIDATE_SEL));
          for (const [attr, hint] of [['data-genesis-action-id', elementId], ['data-testid', testIdHint]]) {
            if (!hint) continue;
            const hits = document.querySelectorAll('[' + attr + '="' + CSS.escape(hint) + '"]');
            if (hits.length !== 1) return null;
            candidates = candidates.filter(node => node === hits[0]);
          }
          if (cssHint) {
            let matches;
            try { matches = document.querySelectorAll(cssHint); } catch { return null; }
            if (matches.length !== 1) return null;
            candidates = candidates.filter(node => node === matches[0]);
          }
          const hits = candidates.filter(node => {
            if (hrefHint && getCleanHref(node) !== hrefHint) return false;
            if (containerTextHint && clean(getContainerText(node)) !== clean(containerTextHint)) return false;
            if (ariaLabelHint && getAria(node) !== clean(ariaLabelHint)) return false;
            if (textHint && getOwnText(node) !== clean(textHint)) return false;
            if (labelHint && !textHint && !ariaLabelHint && !elementId && !testIdHint && !cssHint && !hrefHint &&
                ![getAria(node),getOwnText(node)].includes(clean(labelHint))) return false;
            return isVisible(node);
          });
          return hits.length === 1 ? hits[0] : null;
        };
        const target = resolveTarget();
        if (!target || !(target instanceof HTMLElement) || !isVisible(target)) {
          return { found: false };
        }
        if (target.disabled || target.getAttribute('aria-disabled') === 'true') {
          return { found: true, disabled: true };
        }
        // Secondary real-DOM high-risk verification before clicking.
        const ownText = getOwnText(target);
        const ownAria = getAria(target);
        const realText = clean(ownAria || ownText || '');
        const targetTag = target.tagName.toLowerCase();
        const explicitType = String(target.type || '').toLowerCase();
        const isRealSubmit = ['submit','image','reset'].includes(explicitType) &&
          Boolean(target.form || target.closest('form'));
        const isHighRisk = isRealSubmit
          || target.hasAttribute('data-genesis-submit-id')
          || HIGH_RISK_RE.test(ownText + ' ' + ownAria);

        const reviewFingerprint = () => {
          const form = target.form || target.closest('form');
          const reviewScope = form || target.closest('[role=dialog],dialog,[role=form],[data-form-id]') || document;
          const object = ['data-record-id','data-business-id','data-version','data-form-id','data-tenant-id','data-org-id'];
          const context = Array.from(document.querySelectorAll(object.map(attr => '[' + attr + ']').join(',')),
            node => [node.id, ...object.map(attr => node.getAttribute(attr))]);
          const custom = Array.from(reviewScope.querySelectorAll?.(
            '[data-value],[data-record-id],[data-business-id],[data-selected-id],[data-code],[role=combobox],[aria-checked],[aria-valuenow],[contenteditable=true]'
          ) || [], node => [node.id, node.getAttribute('name'), node.value, node.getAttribute('data-value'),
            node.getAttribute('data-record-id'), node.getAttribute('data-business-id'), node.getAttribute('data-selected-id'),
            node.getAttribute('data-code'), node.getAttribute('aria-expanded'),
            node.getAttribute('aria-checked'), node.getAttribute('aria-activedescendant'),
            node.getAttribute('aria-valuenow'), node.getAttribute('aria-valuetext'), node.textContent]);
          const fields = Array.from(form ? form.elements : reviewScope.querySelectorAll?.('input,textarea,select') || [], control => [
            control.id, control.name, control.type, control.value, control.checked, control.disabled, control.indeterminate,
            control.selectedOptions ? Array.from(control.selectedOptions, option => option.value) : null,
            control.files ? Array.from(control.files, file => [file.name, file.size, file.lastModified]) : null,
          ]);
          return JSON.stringify([context, custom, window.location.href, window.performance?.timeOrigin, targetTag, explicitType,
            getOwnText(target), target.getAttribute('aria-label'), target.getAttribute('href'),
            target.getAttribute('formaction'), target.getAttribute('formmethod'), form?.action, form?.method, fields]);
        };
        const reviewCache = '__genesisWorkbenchClickReview';
        let approvedFingerprint;
        if (approvalId) {
          const mark = target[reviewCache];
          if (!mark || mark.id !== approvalId || mark.fingerprint !== reviewFingerprint() ||
              mark.root !== (target.form || target.closest('form,[role=form],[role=dialog],dialog,[data-form-id]'))) {
            return { found: true, approvalStale: true };
          }
          approvedFingerprint = mark.fingerprint;
          delete target[reviewCache];
        }

        const STYLE_ID = '__genesis_workbench_ai_style__';
        if (!document.getElementById(STYLE_ID)) {
          const style = document.createElement('style');
          style.id = STYLE_ID;
          style.textContent = [
            '.genesis-ai-submit-guard { outline: 2px dashed #D97706 !important; outline-offset: 2px !important; box-shadow: 0 0 0 4px rgba(217, 119, 6, 0.22) !important; }',
            '.genesis-ai-click-aim { outline: 2px solid #2563EB !important; outline-offset: 2px !important; box-shadow: 0 0 0 6px rgba(37, 99, 235, 0.24) !important; transition: box-shadow 0.2s ease !important; }',
          ].join('\\n');
          (document.head || document.documentElement).appendChild(style);
        }

        target.scrollIntoView({ behavior: 'instant', block: 'center', inline: 'center' });
        if ((isHighRisk || forceReview) && !humanApproved && !approvalId) {
          if (reviewId) target[reviewCache] = {
            id: reviewId, fingerprint: reviewFingerprint(), root: target.form || target.closest('form,[role=form],[role=dialog],dialog,[data-form-id]'),
          };
          target.classList.add('genesis-ai-submit-guard');
          target.setAttribute('title', '高危操作已由 WorkPal AI 暂停拦截，请人工确认');
          return {
            found: true,
            highRiskBlocked: true,
            targetText: realText.slice(0, 80),
            elementId: target.getAttribute('data-genesis-action-id') || elementId,
          };
        }

        target.classList.add('genesis-ai-click-aim');
        const targetRole = clean(target.getAttribute('role') || (target.tagName.toLowerCase() === 'a' ? 'link' : 'button'));
        const targetTestId = clean(target.getAttribute('data-testid') || '').slice(0, 80);
        const targetCss = buildStableCss(target);
        const targetHref = getCleanHref(target);
        const targetContainer = getContainerText(target);
        const carryOutClick = () => {
            target.classList.remove('genesis-ai-click-aim');
            const rect = target.getBoundingClientRect();
            const hit = document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2);
            if (!hit || !target.contains(hit) || !target.isConnected || resolveTarget() !== target ||
                target.matches(':disabled') || target.closest('[inert],[aria-disabled="true"],[aria-hidden="true"]') ||
                !target.checkVisibility({opacityProperty:true,visibilityProperty:true}) ||
                (approvalId && approvedFingerprint !== reviewFingerprint())) {
              return { found:true, approvalStale:true };
            }
            target.click();
            return {
              found: true,
              clicked: true,
              targetText: realText.slice(0, 80),
              elementId: target.getAttribute('data-genesis-action-id') || elementId,
              locator: {
                role: targetRole,
                testId: targetTestId,
                cssHint: targetCss,
                ariaLabel: ownAria.slice(0, 100),
                text: ownText.slice(0, 80),
                href: targetHref,
                containerText: targetContainer,
              },
            };
        };
        return carryOutClick();
      })(${safeJsonArg(clickParams)})`;

      // Smart polling wait for async SPA route/list rendering (0ms penalty when element is immediately ready).
      const deadline = Date.now() + waitTimeoutMs;
      let clickRes = null;
      let matchedFrame = null;
      while (true) {
        if (entry.view?.webContents !== contents || contents.getURL() !== actionUrl || entry.picker || entry.recording ||
            (entry.fillNavigationRevision || 0) !== navigationRevision) {
          return { ok: false, status: 'approval_stale', actionType, url: contents.getURL() };
        }
        // Generic actions are scoped to the main document. Child frames require explicit authorization.
        const frames = approval ? [approval.frame] : listTargetFrames(contents).slice(0, 1);
        for (const frame of frames) {
          try {
            const res = guarded && frame.executeJavaScriptInIsolatedWorld
              ? await frame.executeJavaScriptInIsolatedWorld(1007, [{ code: clickScript }], true)
              : await frame.executeJavaScript(clickScript, true);
            if (res && res.found) {
              clickRes = res;
              matchedFrame = frame;
              break;
            }
          } catch {
            return { ok: false, status: 'outcome_unknown', actionType, url: contents.getURL() };
          }
        }
        if (clickRes || approval || Date.now() >= deadline) break;
        await new Promise(resolve => setTimeout(resolve, 250));
      }

      if (!clickRes) {
        return {
          ok: false,
          status: approval ? 'approval_stale' : 'not_found',
          actionType,
          elementId,
          targetText: labelHint || ariaLabelHint || textHint,
          url: contents.getURL() || entry.lastUrl || '',
        };
      }
      if (clickRes.approvalStale) return { ok: false, status: 'approval_stale', actionType, url: contents.getURL() };
      if (clickRes.disabled) {
        return {
          ok: false,
          status: 'disabled',
          actionType,
          elementId,
          url: contents.getURL() || entry.lastUrl || '',
        };
      }
      if (clickRes.highRiskBlocked) {
        if (guarded) {
          if (!entry.clickApproval) entry.clickApproval = new Map();
          entry.clickApproval.set(clickParams.reviewId, { contents, url: actionUrl, navigationRevision, frame: matchedFrame, created: Date.now() });
          if (entry.clickApproval.size > MAX_UNDO_SNAPSHOTS) entry.clickApproval.delete(entry.clickApproval.keys().next().value);
        }
        return {
          ok: false,
          status: 'requires_human_confirmation',
          actionType,
          highRisk: true,
          approvalGuard: clickParams.reviewId || undefined,
          elementId: clickRes.elementId || elementId,
          targetText: clickRes.targetText || labelHint,
          url: contents.getURL() || entry.lastUrl || '',
        };
      }
      if (clickRes.clicked !== true) return {ok:false, status:'outcome_unknown', actionType};
      // A dispatch receipt alone is never evidence that a business operation succeeded.
      return {
        ok: true,
        outcomeVerified: false,
        status: 'executed',
        actionType,
        elementId: clickRes.elementId || elementId,
        targetText: clickRes.targetText || labelHint,
        locator: clickRes.locator || null,
        url: contents.getURL() || entry.lastUrl || '',
        title: contents.getTitle() || entry.title || '',
      };
    }

    throw new Error(`UNSUPPORTED_ACTION: 不支持的页面操作类型 ${actionType}`);
  };

  const currentRecorder = (id, token) => {
    const entry = entries.get(id);
    if (!entry?.recording || token !== entry.recording.recordingId || entry.recording.busy) {
      throw Error('RECORDING_CHANGED');
    }
    return entry.recording;
  };
  const otherActivity = entry => [...entries.values()].some(other => other !== entry &&
    (other.recording || other.picker || other.aiActive || pruneDeadLeases(other)));

  const startRecording = async tabId => {
    const entry = entries.get(tabId);
    if (!entry?.view || entry.view.webContents.isDestroyed() || entry.recording || entry.picker ||
        pruneDeadLeases(entry) || entry.aiActive || otherActivity(entry)) throw Error('TAB_BUSY_WITH_AI');
    const session = createRecorder(entry.view.webContents, listTargetFrames, MAX_FRAMES_PER_PAGE);
    entry.recording = session;
    await session.tick();
    if (entry.recording !== session) throw Error('RECORDING_CHANGED');
    return { ...session.status(), tabId };
  };
  const pauseRecording = async (tabId, token, paused) => {
    const session = currentRecorder(tabId, token);
    session.busy = true;
    try { return await session.pause(paused); } finally { session.busy = false; }
  };
  const stopRecording = async (tabId, token) => {
    const session = currentRecorder(tabId, token);
    session.busy = true;
    try { return await session.stop(); } finally {
      const entry = entries.get(tabId);
      if (entry?.recording === session) entry.recording = false;
    }
  };
  const getRecordingStatus = async tabId => {
    const session = entries.get(tabId)?.recording;
    if (!session) return { recording: false, stepCount: 0 };
    await session.tick();
    return session.status();
  };

  const cancelPickTarget = async tabId => {
    const entry = entries.get(String(tabId || '').trim());
    entry?.picker?.cancel();
    return Boolean(entry);
  };

  // Input belongs to a native host menu. Never install event handlers or overlays in business content.
  const pickTargetElement = async (tabId, options = {}) => {
    const id = String(tabId || '').trim();
    const entry = entries.get(id);
    if (entry?.recording) throw Error('TAB_RECORDING_IN_PROGRESS');
    const contents = entry?.view?.webContents;
    const fail = reason => ({ ok: false, picked: false, reason });
    const highlightVerify = options.kind === 'highlight_verify';
    const allowStandalonePicker = highlightVerify || options.kind === 'control' || options.kind === 'similar_pair';
    if (!contents || contents.isDestroyed() || (!highlightVerify && !entry.visible) || (!allowStandalonePicker && !entry.embedded) ||
        (!highlightVerify && !Menu?.buildFromTemplate) || !contents.executeJavaScriptInIsolatedWorld) return fail('PICKER_UNAVAILABLE');
    if (entry.picker?.isHighlightVerify) {
      try {
        entry.picker.cancel();
      } catch {
        // Ignore previous highlight cancellation race.
      }
      entry.picker = null;
    }
    if (entry.picker || pruneDeadLeases(entry) || entry.aiActive || otherActivity(entry)) return fail('TAB_BUSY_WITH_AI');
    const token = randomUUID();
    const url = contents.getURL();
    const revision = entry.fillNavigationRevision;
    if (entry.pickDocument?.revision !== revision || entry.pickDocument?.contents !== contents ||
        entry.pickDocument?.url !== url) {
      entry.pickDocument = { revision, contents, url, key: randomUUID() };
    }
    const documentKey = entry.pickDocument.key;
    const advisory = ['candidates', 'review', 'confirm'].includes(options.kind);
    const similarPair = options.kind === 'similar_pair';
    if (options.kind !== undefined && !advisory && !highlightVerify && !similarPair && !['preview', 'anchor', 'control'].includes(options.kind)) {
      return fail('PICKER_INVALID');
    }
    if ((options.documentKey || options.kind === 'preview' || advisory) && options.documentKey !== documentKey) {
      return fail('PICKER_STALE');
    }
    const inspect = (action, index) => contents.executeJavaScriptInIsolatedWorld(1007, [{
      code: automationScript(inspectTargets, {
        action, token, index, anchor: options.kind === 'anchor', automation: options.kind === 'control',
      }),
    }], false);
    let menu, timer, cancel;
    const cancelled = new Promise(resolve => { cancel = resolve; });
    const picker = { cancel: () => cancel({ cancelled: true }), isHighlightVerify: highlightVerify };
    entry.picker = picker;
    const current = () => entries.get(id) === entry && entry.picker === picker && (highlightVerify || entry.visible) &&
      entry.view?.webContents === contents && !contents.isDestroyed() && contents.getURL() === url &&
      entry.fillNavigationRevision === revision && !entry.recording && !entry.aiActive && !pruneDeadLeases(entry);
    const run = async () => {
      if (similarPair) {
        const mode = options.mode === 'rows' ? 'rows' : 'controls';
        const collected = await contents.executeJavaScriptInIsolatedWorld(1007, [{
          code: '(' + collectSimilarCandidatesDom.toString() + ')(' + JSON.stringify({ mode }) + ')',
        }], false);
        if (!current()) return fail('PICKER_STALE');
        const list = Array.isArray(collected?.candidates) ? collected.candidates : [];
        if (list.length < 2) return fail('PICKER_NO_TARGET');

        const pickOne = async (headerLabel, excludeIndex = -1) => new Promise(resolve => {
          const items = [
            { label: headerLabel, enabled: false },
            { type: 'separator' },
            ...list
              .filter(c => c.index !== excludeIndex)
              .map(c => ({
                label: (c.label + '  ·  ' + c.tag).replaceAll('&', '&&'),
                click: () => resolve(c),
              })),
          ];
          menu = Menu.buildFromTemplate(items);
          menu.popup({ window: getOwner(), callback: () => setImmediate(() => resolve(null)) });
        });

        const firstSample = await pickOne('① 选择第 1 个同类元素（例如第 1 行的目标按钮/行）');
        if (!firstSample) return { ok: false, cancelled: true };
        if (!current()) return fail('PICKER_STALE');

        const secondSample = await pickOne('② 选择第 2 个同类元素（例如第 2 行的同类按钮/行）', firstSample.index);
        if (!secondSample) return { ok: false, cancelled: true };
        if (!current()) return fail('PICKER_STALE');

        const induced = induceSimilarLocator(firstSample, secondSample);
        if (!induced || !induced.strategies?.length) return fail('PICKER_AMBIGUOUS');

        const verified = await contents.executeJavaScriptInIsolatedWorld(1007, [{
          code: '(' + inspectTargets.toString() + ')(' + JSON.stringify({
            action: 'highlight_verify',
            strategies: induced.strategies,
            cardinality: 'many',
          }) + ')',
        }], false);
        if (!current() || !verified?.ok) return fail('PICKER_STALE');
        return {
          ok: true,
          picked: true,
          documentKey,
          inducedStrategies: induced.strategies,
          rowRelativeStrategies: induced.rowRelativeStrategies,
          rowSelector: induced.rowSelector,
          inTable: induced.inTable,
          matchCount: verified.matchCount,
          sampleTexts: verified.sampleTexts || [],
        };
      }
      if (highlightVerify) {
        const allowedBy = new Set(['id', 'test_id', 'role', 'label', 'alt', 'text', 'class_tokens', 'attr', 'css_safe']);
        const strategies = Array.isArray(options.strategies) ? options.strategies.slice(0, 5) : [];
        if (!strategies.length || strategies.some(s => !s || typeof s !== 'object' || !allowedBy.has(s.by))) {
          return fail('PICKER_INVALID');
        }
        const payload = {
          action: 'highlight_verify',
          strategies,
          within: options.within && typeof options.within === 'object' ? options.within : undefined,
          cardinality: options.cardinality === 'many' ? 'many' : 'one',
        };
        const verified = await contents.executeJavaScriptInIsolatedWorld(1007, [{
          code: automationScript(inspectTargets, payload),
        }], false);
        return current() && verified?.ok ? { ...verified, documentKey } : fail('PICKER_STALE');
      }
      if (advisory) {
        const { kind, within, layout, index } = options;
        const ticket = kind === 'candidates' ? token : options.ticket;
        if (!validLayout(layout, ['key']) || !layout.samples || layout.fields.length !== 1 ||
            !validTarget({locator:within}) || typeof ticket !== 'string' || ticket.length !== 36 ||
            (kind !== 'candidates' && (!Number.isInteger(index) || index < 0 || index >= 12))) return fail('PICKER_INVALID');
        const { extractVisibleTable } = require('./target_mcp_wrapper.cjs');
        const input = JSON.stringify({ kind, within, layout, index, ticket, documentKey, expectedUrl:url });
        const code = '(' + inspectPager.toString() + ')(' + input + ',' + inspectTargets.toString() + ',' +
          extractVisibleTable.toString() + ')';
        const advice = await contents.executeJavaScriptInIsolatedWorld(1007, [{ code }], false);
        return current() && advice ? {ok:true, ...advice} : fail('PICKER_STALE');
      }
      if (options.kind === 'preview') {
        const { layout, next } = options;
        const keys = ['key'];
        if (!validLayout(layout, keys) || !layout.samples || layout.fields.length !== 1 ||
            (next && (!next.within || !validTarget(next)))) return fail('PICKER_INVALID');
        // Reuse the collector in an isolated world. Only a count leaves the document.
        const { extractVisibleTable } = require('./target_mcp_wrapper.cjs');
        const args = JSON.stringify({ layout, keys, expectedUrl: url, expectedHeaders: keys });
        const resolve = next ? '(' + inspectTargets.toString() + ')(' +
          JSON.stringify({ action: 'resolve', spec: next }) + ')' : 'null';
        const code = '(() => {const nominated=' + resolve + ';' +
          'const data=(' + extractVisibleTable.toString() + ')({...'+ args + ',nominated});' +
          'if (data.error || (nominated && (!nominated.target || !data.pagination?.hasNext || ' +
          'data.pagination.invalid || data.pagination.ambiguous || !data.pagination.numbered))) return 0;' +
          'return data.record_evidence?.matched || 0;})()';
        const count = await contents.executeJavaScriptInIsolatedWorld(1007, [{ code }], false);
        return current() && Number.isSafeInteger(count) && count >= 2
          ? { ok: true, observed: count } : fail('PICKER_STALE');
      }
      const { candidates, reason } = await inspect('open');
      if (!current()) return fail('PICKER_STALE');
      if (!candidates?.length) return fail(reason || 'PICKER_NO_TARGET');
      const index = await new Promise(resolve => {
        const items = candidates.map(({label, locator}, i) => ({
          label: (label + '  ·  ' + locator.by + (locator.value ? ' = ' + locator.value : ' = ' + locator.role)).replaceAll('&', '&&'),
          click: () => resolve(i),
        }));
        menu = Menu.buildFromTemplate(items);
        menu.popup({ window: getOwner(), callback: () => setImmediate(() => resolve(-1)) });
      });
      if (index < 0) return { ok: false, cancelled: true };
      if (!current() || await inspect('verify', index) !== true || !current()) return fail('PICKER_STALE');
      const picked = candidates[index];
      if (options.kind === 'control') {
        return { ok: true, picked: true, label: picked.label, strategies: picked.strategies, fieldKind: picked.fieldKind, documentKey };
      }
      return { ok: true, picked: true, ...picked, documentKey };
    };
    try {
      timer = setTimeout(() => cancel({ cancelled: true, timeout: true }),
        Math.max(1000, Math.min(90000, Number(options.timeoutMs) || 30000)));
      return await Promise.race([run(), cancelled.then(result => ({ok:false, ...result}))]);
    } catch {
      return fail('PICKER_UNAVAILABLE');
    } finally {
      clearTimeout(timer);
      if (entry.picker === picker) entry.picker = null;
      try { menu?.closePopup(); } catch {}
      if (!highlightVerify && !contents.isDestroyed()) void inspect('close').catch(() => {});
    }
  };

  // One isolated-world guard per execution. Keep identity values inside that world.
  function installAutomationGuard(generation) {
    const snapshot = () => {
      const attrs = ['data-tenant-id', 'data-org-id', 'data-company-id', 'data-account-id',
        'data-fiscal-year', 'data-book-id', 'data-department-id', 'data-user-id'];
      const identity = [location.href];
      for (const control of document.querySelectorAll('select[name],input[type="hidden"][name],[data-workpal-identity]')) {
        if (control.hasAttribute('data-workpal-identity') ||
            /^(tenant|company|org|department|account|fiscalYear|book|user)([_-]?id)?$/i.test(control.name)) {
          identity.push([control.name, control.value ?? control.textContent]);
        }
      }
      for (const node of document.querySelectorAll(attrs.map(name => '[' + name + ']').join(','))) {
        identity.push(attrs.map(name => node.getAttribute(name)));
      }
      for (const storage of [localStorage, sessionStorage]) {
        const keys = Object.keys(storage).filter(key =>
          /tenant|company|organi[sz]ation|org[_-]?id|department|fiscalyear|account|user(info|name|id)|bookid|principal/i.test(key));
        identity.push(keys.sort().map(key => [key, storage.getItem(key)]));
      }
      return JSON.stringify(identity);
    };
    globalThis.__workpalAutomationGuard?.stop();
    const baseline = snapshot();
    const root = document.documentElement;
    const tables = new WeakMap();
    const turns = globalThis.__workpalReadTurns ??= new WeakMap();
    // A lease-local table sequence cannot prove identity across preview and execution.
    const pages = globalThis.__workpalReadPages ??= new WeakMap();
    const edits = new WeakSet();
    const trackEdit = event => {
      if (!event.isTrusted || event.target === globalThis.__workpalAutomationGuard?.activating) return;
      if (globalThis.__workpalAutomationGuard?.fields.size) invalid = true;
      const row = event.target?.closest?.('tr,[role="row"]');
      if (row) edits.add(row);
    };
    document.addEventListener('input', trackEdit, true);
    let tableSequence = 0;
    let invalid = false;
    globalThis.__workpalAutomationGuard = {
      generation,
      sentTurns: new Set(),
      pagerId(node, signature) {
        const old = turns.get(node);
        if (old?.signature === signature) return old.id;
        const id = crypto.randomUUID();
        turns.set(node, { id, signature });
        return id;
      },
      fields: new Map(),
      edited(node) { return edits.has(node); },
      pageId(node, layout) {
        const previous = pages.get(node);
        if (previous?.layout === layout && previous.identity === baseline) return previous.id;
        const id = crypto.randomUUID();
        pages.set(node, { id, layout, identity: baseline });
        return id;
      },
      tableId(node, layout) {
        const previous = tables.get(node);
        if (previous && previous.layout === layout) return previous.id;
        const id = ++tableSequence;
        tables.set(node, { id, layout });
        return id;
      },
      valid() {
        if (invalid) return false;
        try {
          if (root !== document.documentElement || baseline !== snapshot()) invalid = true;
        } catch {
          invalid = true;
        }
        return !invalid;
      },
      stop() {
        invalid = true;
        this.fields.clear();
        document.removeEventListener('input', trackEdit, true);
      },
    };
    return { ok: true, contextKey: globalThis.__workpalAutomationGuard.pageId(root, 'manual-checkpoint') };
  }

  const busy = { ok: false, status: 'tab_busy' };
  const lost = { ok: false, status: 'ownership_lost' };
  const ownsTab = (entry, owner) => entry?.automation === owner &&
    entry.leases.size === 1 && entry.leaseMeta.get(owner.id)?.mode === 'exclusive' &&
    entry.leaseMeta.get(owner.id)?.ownerType === 'automation' && !entry.aiActive &&
    !entry.picker && !entry.recording && entry.view?.webContents === owner.contents &&
    !owner.contents.isDestroyed() && owner.revision === (entry.fillNavigationRevision || 0) &&
    owner.url === owner.contents.getURL() && !owner.closing;

  const releaseAutomation = async (tabId, entry, owner) => {
    if (entry.automation !== owner || owner.releasing) return;
    // Fence an isolated-world wait immediately. Keep the exclusive lease until the in-flight call settles.
    const draining = owner.pending;
    if (!draining) {
      owner.releasing = true;
      clearTimeout(owner.timer);
    }
    try {
      if (!owner.contents.isDestroyed() && owner.revision === (entry.fillNavigationRevision || 0)) {
        await owner.contents.executeJavaScriptInIsolatedWorld(1007, [{
          code: 'if (globalThis.__workpalAutomationGuard?.generation === ' +
            JSON.stringify(owner.generation) + ') globalThis.__workpalAutomationGuard.stop()',
        }], false);
      }
    } catch {
      // The isolated world may already have been destroyed. Never free a pending lease here.
    } finally {
      if (!draining && entry.automation === owner) {
        try { owner.stopDialogs?.(); } catch {}
        delete entry.automation;
        closeControlledDownloadAttempt(entry, 'lease_released');
        delete entry.controlledDownload;
        if (entries.get(tabId) === entry) releaseLease(tabId, owner.id);
      }
    }
  };

  const renewAutomation = (tabId, entry, owner) => {
    clearTimeout(owner.timer);
    owner.timer = setTimeout(() => {
      owner.closing = true;
      void releaseAutomation(tabId, entry, owner).catch(() => {});
    }, 60000);
    owner.timer.unref?.();
  };

  const ensureAutomationDocumentKey = (entry, contents, url) => {
    const revision = entry.fillNavigationRevision || 0;
    if (
      entry.automationDocument?.revision !== revision ||
      entry.automationDocument?.contents !== contents ||
      entry.automationDocument?.url !== url
    ) {
      entry.automationDocument = { revision, contents, url, key: randomUUID() };
    }
    return entry.automationDocument.key;
  };

  const beginAutomation = async (tabId, request) => {
    const entry = entries.get(tabId);
    const contents = entry?.view?.webContents;
    if (!contents || contents.isDestroyed() || entry.sandbox || entry.aiActive || entry.automation ||
        typeof request.runId !== 'string' || !/^run_[A-Za-z0-9_-]{4,60}$/.test(request.runId) ||
        !Number.isSafeInteger(request.ownerPid) || request.ownerPid <= 0 ||
        (request.appId && request.appId !== entry.appId)) return busy;
    const url = contents.getURL();
    let origin;
    try { origin = new URL(url).origin; } catch { return lost; }
    if (origin === 'null' || (request.expectedOrigin && request.expectedOrigin !== origin)) return lost;
    const id = 'automation_' + randomUUID();
    if (!acquireLease(tabId, { leaseId: id, ownerType: 'automation' }).ok) return busy;
    const owner = {
      id, runId: request.runId, credential: randomUUID(), generation: randomUUID(),
      contents, url, revision: entry.fillNavigationRevision || 0, pending: true, closing: false,
    };
    entry.automation = owner;
    renewAutomation(tabId, entry, owner);
    try {
      // Observe only. The native UI retains both branches of a dialog.
      const protocol = contents.debugger;
      const interrupt = () => {
        if (owner.dialog) return;
        owner.dialog = true;
        // Invalidate pending asynchronous work even if the human later dismisses the dialog.
        if (!contents.isDestroyed()) {
          const code = 'if (globalThis.__workpalAutomationGuard?.generation === ' +
            JSON.stringify(owner.generation) + ') globalThis.__workpalAutomationGuard.stop()';
          void contents.executeJavaScriptInIsolatedWorld(1007, [{ code }], false).catch(() => {});
        }
      };
      const onMessage = (_event, method) => {
        if (method === 'Page.javascriptDialogOpening') interrupt();
      };
      let attached = false;
      const detached = () => {
        attached = false;
        interrupt();
      };
      contents.on('will-prevent-unload', interrupt);
      owner.stopDialogs = () => {
        contents.removeListener?.('will-prevent-unload', interrupt);
        protocol?.removeListener?.('message', onMessage);
        protocol?.removeListener?.('detach', detached);
        if (attached && protocol.isAttached()) protocol.detach();
      };
      if (protocol?.isAttached) {
        if (protocol.isAttached()) throw Error('dialog_monitor_busy');
        protocol.attach('1.3');
        attached = true;
        protocol.on('message', onMessage);
        protocol.on('detach', detached);
        await protocol.sendCommand('Page.enable');
      }
      const result = await contents.executeJavaScriptInIsolatedWorld(1007, [{
        code: '(' + installAutomationGuard.toString() + ')(' + JSON.stringify(owner.generation) + ')',
      }], false);
      if (!result?.ok || !ownsTab(entry, owner)) throw Error('stale');
      owner.documentKey = ensureAutomationDocumentKey(entry, contents, url);
      owner.pending = false;
      renewAutomation(tabId, entry, owner);
      return {
        ok: true, credential: owner.credential, fieldProtocol: 1, documentKey: owner.documentKey,
        contextKey: result.contextKey,
      };
    } catch {
      owner.pending = false;
      await releaseAutomation(tabId, entry, owner);
      return lost;
    }
  };

  const authenticated = (owner, payload) => owner && payload?.runId === owner.runId &&
    payload?.credential === owner.credential;

  const endAutomation = async (tabId, payload) => {
    const entry = entries.get(tabId);
    const owner = entry?.automation;
    if (!authenticated(owner, payload)) return lost;
    owner.closing = true;
    await releaseAutomation(tabId, entry, owner);
    return { ok: true };
  };

  const owned = fn => async (tabId, payload = {}) => {
    const entry = entries.get(tabId);
    const owner = entry?.automation;
    if (owner?.dialog && authenticated(owner, payload)) return { ok: false, status: 'dialog_outcome_unknown' };
    if (!authenticated(owner, payload) || owner.pending || !ownsTab(entry, owner)) return lost;
    const { credential, runId, ...request } = payload;
    owner.pending = true;
    renewAutomation(tabId, entry, owner);
    try {
      const result = await fn(tabId, { ...request, guardRequired: true }, owner);
      if (owner.dialog) {
        owner.closing = true;
        return { ok: false, status: 'dialog_outcome_unknown' };
      }
      if (!ownsTab(entry, owner)) return lost;
      if (result?.status === 'precondition_changed') owner.closing = true;
      return result;
    } finally {
      owner.pending = false;
      if (owner.closing) await releaseAutomation(tabId, entry, owner);
    }
  };

  // Recheck in world 1007 after the last host await, including document replacement races.
  const guardedScript = (owner, code) =>
    '(() => { const guard = globalThis.__workpalAutomationGuard; ' +
    'if (guard?.generation !== ' + JSON.stringify(owner.generation) +
    ' || !guard.valid()) return {ok:false,status:"precondition_changed"}; return ' + code + '; })()';

  const setExecutionMask = async (tabId, payload, owner) => {
    const id = String(tabId || '').trim();
    const entry = entries.get(id);
    const contents = entry?.view?.webContents;
    if (!contents || contents.isDestroyed()) {
      return { ok: false, status: 'tab_unavailable', maskControl: 'none' };
    }
    try {
      const res = await contents.executeJavaScriptInIsolatedWorld(1007, [{
        code: guardedScript(owner, automationScript(setExecutionMaskDom, { ...payload, generation: owner.generation })),
      }], false);
      return res && typeof res === 'object' ? res : { ok: false, status: 'mask_failed', maskControl: 'none' };
    } catch {
      return { ok: false, status: 'mask_failed', maskControl: 'none' };
    }
  };

  const runAutomationDom = async (tabId, payload, owner, fn) => {
    const entry = entries.get(tabId);
    if (!ownsTab(entry, owner)) return lost;
    const contents = owner.contents;
    if (payload.expectedOrigin && new URL(owner.url).origin !== payload.expectedOrigin) {
      return { ok: false, status: 'origin_mismatch' };
    }
    const maskControl = await contents.executeJavaScriptInIsolatedWorld(1007, [{
      code: '(' + readMaskControlDom.toString() + ')()',
    }], false).catch(() => 'pause_requested');
    if (!ownsTab(entry, owner)) return lost;
    if (maskControl && maskControl !== 'none') {
      return { ok: false, status: 'mask_interrupted', maskControl };
    }
    try {
      const res = await contents.executeJavaScriptInIsolatedWorld(1007, [{
        code: guardedScript(owner, automationScript(fn, payload)),
      }], false);
      if (!res || typeof res !== 'object') return { ok: false, status: 'invalid_response' };
      if (fn === observeCandidatesDom) {
        if (!res.ok) return { ok: false, status: res.status || 'observe_failed', candidates: [] };
        const ticket = 'heal_' + randomUUID().replace(/-/g, '').slice(0, 16);
        const docKey = ensureAutomationDocumentKey(entry, contents, owner.url);
        return {
          ok: true,
          ticket,
          documentKey: docKey,
          candidates: Array.isArray(res.candidates) ? res.candidates : [],
        };
      }
      const docKey = ensureAutomationDocumentKey(entry, contents, owner.url);
      return { maskControl: 'none', documentKey: docKey, ...res };
    } catch {
      return { ok: false, status: 'dom_exception' };
    }
  };

  const closeControlledDownloadAttempt = (entry, reason = 'closed') => {
    const cd = entry?.controlledDownload;
    if (!cd || cd.closed) return;
    // Electron has no attempt ID on will-download. Never reuse an ambiguous WebContents.
    if (!cd.downloadCaptured) entry.unattributedDownloadSource = entry.view?.webContents;
    cd.closed = true;
    cd.closedReason = String(reason || 'closed');
    if (cd.activeItem) {
      try {
        if (typeof cd.activeItem.cancel === 'function') cd.activeItem.cancel();
      } catch {}
      cd.activeItem = null;
    }
    if (!entry.closedDownloadBindings) entry.closedDownloadBindings = new Map();
    entry.closedDownloadBindings.set(cd.bindingId, cd.closedReason);
    if (entry.closedDownloadBindings.size > 64) {
      const oldest = entry.closedDownloadBindings.keys().next().value;
      if (oldest !== undefined) entry.closedDownloadBindings.delete(oldest);
    }
  };

  const listTabs = () => [...entries.entries()].map(([id, entry]) => serializeEntry(id, entry));

  return {
    WORKBENCH_PARTITION,
    ensureSessionPersistence,
    flushSessionPersistence,
    handleSessionStorageLoad,
    handleSessionStorageSave,
    open,
    setViewport,
    hideAllEmbedded,
    captureThumbnail,
    navigate,
    goBack,
    goForward,
    reload,
    popout,
    dock,
    setAlwaysOnTop,
    openExternal,
    close,
    clearSessionData,
    listTabs,
    registerCatalogApps,
    getCdpTargetId,
    acquireMcpTarget,
    getMcpTarget,
    authenticationHandoff,
    beginAutomation,
    endAutomation,
    acquireLease,
    releaseLease,
    acquireMultiLease,
    inspectPage,
    applyFillPlan,
    executePageAction,
    setAiActiveVisual,
    listCapturedApis,
    getCapturedApiData,
    fetchPaginatedApi,
    undoLastFill,
    clearHighlights,
    recordDownload(contents, item = null) {
      const forbiddenExt = /\.(?:exe|bat|cmd|ps1|vbs|vbe|js|jse|msi|msp|sh|scr|com|pif|hta|dll)$/i;
      for (const entry of entries.values()) {
        if (entry.view?.webContents !== contents) continue;
        if (entry.recording) entry.recording.gap('download');
        const cd = entry.controlledDownload;
        if (!cd || cd.closed || cd.consumed || !item) {
          // Late or unattributed download after attempt closed/consumed must NOT attach to any binding.
          if (cd && (cd.closed || cd.consumed) && item && typeof item.cancel === 'function') {
            try { item.cancel(); } catch {}
          }
          continue;
        }
        if (cd.downloadCaptured) {
          cd.duplicateCount = (cd.duplicateCount || 0) + 1;
          if (typeof item.cancel === 'function') item.cancel();
          continue;
        }
        const rawUrl = typeof contents?.getURL === 'function' ? String(contents.getURL() || '') : '';
        let liveOrigin = '';
        try { liveOrigin = rawUrl ? new URL(rawUrl).origin.toLowerCase() : ''; } catch { liveOrigin = ''; }
        const expectedOrigin = String(cd.origin || '').trim().replace(/\/+$/, '').toLowerCase();
        const chain = item.getURLChain?.() || (item.getURL?.() ? [item.getURL()] : []);
        const outside = chain.some((url) => {
          try { return new URL(url).origin.toLowerCase() !== expectedOrigin; } catch { return true; }
        });
        if (!expectedOrigin || liveOrigin !== expectedOrigin || outside) {
          if (typeof item.cancel === 'function') item.cancel();
          cd.receipt = {
            binding_id: cd.bindingId,
            download_id: `dl_${cd.bindingId}_${Date.now()}`,
            tab_id: cd.tabId,
            origin: liveOrigin,
            ...(cd.queryDigest ? { query_digest: cd.queryDigest } : {}),
            ...(cd.queryGeneration != null ? { query_generation: cd.queryGeneration } : {}),
            state: 'rejected',
            error: 'EXPORT_ORIGIN_MISMATCH',
          };
          cd.downloadCaptured = true;
          cd.phase = 'terminal';
          continue;
        }
        const rawName = typeof item.getFilename === 'function' ? String(item.getFilename() || 'export.csv') : 'export.csv';
        const safeName = path.basename(rawName).replace(/[^A-Za-z0-9._\-\u4e00-\u9fa5]/g, '_') || 'export.csv';
        if (forbiddenExt.test(safeName)) {
          if (typeof item.cancel === 'function') item.cancel();
          cd.receipt = {
            binding_id: cd.bindingId,
            download_id: `dl_${cd.bindingId}_${Date.now()}`,
            tab_id: cd.tabId,
            origin: liveOrigin || expectedOrigin,
            ...(cd.queryDigest ? { query_digest: cd.queryDigest } : {}),
            ...(cd.queryGeneration != null ? { query_generation: cd.queryGeneration } : {}),
            state: 'rejected',
            error: 'FORBIDDEN_FILE_TYPE',
          };
          cd.downloadCaptured = true;
          cd.phase = 'terminal';
          continue;
        }
        if (cd.allowedDir && typeof item.setSavePath === 'function') {
          const resolvedRoot = path.resolve(cd.allowedDir);
          const stagingDir = path.resolve(resolvedRoot, '.staging');
          const safeBindingPrefix = String(cd.bindingId || '').replace(/[^A-Za-z0-9_-]/g, '_');
          const targetPath = path.resolve(stagingDir, `${safeBindingPrefix}_${safeName}`);
          const rel = path.relative(resolvedRoot, targetPath);
          if (rel.startsWith('..') || path.isAbsolute(rel)) {
            if (typeof item.cancel === 'function') item.cancel();
            cd.receipt = {
              binding_id: cd.bindingId,
              download_id: `dl_${cd.bindingId}_${Date.now()}`,
              tab_id: cd.tabId,
              origin: liveOrigin || expectedOrigin,
              ...(cd.queryDigest ? { query_digest: cd.queryDigest } : {}),
              ...(cd.queryGeneration != null ? { query_generation: cd.queryGeneration } : {}),
              state: 'rejected',
              error: 'EXPORT_PATH_OUTSIDE_ROOT',
            };
            cd.downloadCaptured = true;
            cd.phase = 'terminal';
            continue;
          }
          try { fs.mkdirSync(stagingDir, { recursive: true }); } catch {}
          item.setSavePath(targetPath);
        }
        cd.downloadCaptured = true;
        cd.phase = 'downloading';
        cd.activeItem = item;
        const downloadId = `dl_${cd.bindingId}_${Date.now()}`;
        const finalize = (state) => {
          // G2-21: Late done callback after attempt close/timeout/tab-switch MUST NOT mutate receipt!
          if (cd.closed || cd.consumed) return;
          cd.activeItem = null;
          cd.phase = 'terminal';
          const savePath = typeof item.getSavePath === 'function' ? String(item.getSavePath() || '') : '';
          cd.receipt = {
            binding_id: cd.bindingId,
            download_id: downloadId,
            tab_id: cd.tabId,
            origin: liveOrigin || expectedOrigin,
            ...(cd.queryDigest ? { query_digest: cd.queryDigest } : {}),
            ...(cd.queryGeneration != null ? { query_generation: cd.queryGeneration } : {}),
            state: String(state || 'failed'),
            file_path: savePath,
            filename: safeName,
            total_bytes: typeof item.getTotalBytes === 'function' ? Number(item.getTotalBytes() || 0) : 0,
            received_bytes: typeof item.getReceivedBytes === 'function' ? Number(item.getReceivedBytes() || 0) : 0,
            mtime_ms: Date.now(),
            export_scope: cd.exportScope || 'all',
            ...(cd.expectedTotalRows != null ? { expected_total_rows: cd.expectedTotalRows } : {}),
          };
        };
        if (typeof item.once === 'function') {
          item.once('done', (_doneEvent, state) => finalize(state));
        } else {
          finalize('completed');
        }
      }
    },
    beginControlledDownload: owned((tabId, payload) => {
      const entry = entries.get(tabId);
      if (!entry) return { ok: false, error: 'TAB_NOT_FOUND' };
      if (payload?.exportAuthorized !== true) return { ok: false, error: 'EXPORT_NOT_AUTHORIZED' };
      // A caller-supplied digest is not independent evidence of the active browser query.
      if (payload.requireVerifiedQueryScope || payload.exportScope === 'current_filter' ||
          payload.queryGeneration != null) {
        return { ok: false, error: 'EXPORT_QUERY_UNVERIFIED' };
      }
      const bindingId = String(payload?.bindingId || '').trim();
      if (!bindingId) return { ok: false, error: 'EXPORT_BINDING_REQUIRED' };
      const allowedDir = payload?.allowedDir ? String(payload.allowedDir).trim() : '';
      if (allowedDir && !path.isAbsolute(allowedDir)) {
        return { ok: false, error: 'EXPORT_PATH_OUTSIDE_ROOT' };
      }
      // Close any previous open attempt so late callbacks can never bleed into the new binding!
      closeControlledDownloadAttempt(entry, 'superseded');
      if (entry.unattributedDownloadSource === entry.view?.webContents ||
          entry.closedDownloadBindings?.has(bindingId)) {
        return { ok: false, error: 'EXPORT_ATTEMPT_CLOSED' };
      }
      entry.controlledDownload = {
        bindingId,
        tabId,
        origin: String(payload?.origin || '').trim(),
        queryDigest: '',
        queryGeneration: null,
        startedAtMs: Number(payload?.startedAtMs || Date.now()),
        allowedDir,
        exportScope: String(payload?.exportScope || 'all').trim(),
        expectedTotalRows: Number.isInteger(payload?.expectedTotalRows) ? payload.expectedTotalRows : null,
        downloadCaptured: false,
        phase: 'awaiting_event',
        activeItem: null,
        closed: false,
        closedReason: null,
        consumed: false,
        duplicateCount: 0,
        receipt: null,
      };
      return { ok: true, bindingId };
    }),
    consumeControlledDownload: owned((tabId, payload) => {
      const entry = entries.get(tabId);
      if (!entry) return { ok: false, error: 'TAB_NOT_FOUND' };
      const cd = entry.controlledDownload;
      const bindingId = String(payload?.bindingId || '').trim();
      if (!cd || cd.bindingId !== bindingId) {
        const closedReason = entry.closedDownloadBindings?.get(bindingId);
        if (closedReason) {
          return {
            ok: false,
            error: closedReason === 'cancelled' ? 'EXPORT_CANCELLED' : 'EXPORT_ATTEMPT_CLOSED',
            closedReason,
          };
        }
        return { ok: false, error: 'EXPORT_ORIGIN_MISMATCH' };
      }
      if (cd.consumed) return { ok: false, error: 'EXPORT_DUPLICATE_ARRIVAL' };
      if (cd.closed) {
        return {
          ok: false,
          error: cd.closedReason === 'cancelled' ? 'EXPORT_CANCELLED' : 'EXPORT_ATTEMPT_CLOSED',
          closedReason: cd.closedReason,
        };
      }
      if (!cd.receipt) {
        return {
          ok: false,
          error: 'EXPORT_PENDING',
          phase: cd.downloadCaptured ? 'downloading' : 'awaiting_event',
          downloadCaptured: Boolean(cd.downloadCaptured),
        };
      }
      cd.consumed = true;
      cd.closed = true;
      cd.closedReason = 'consumed';
      return { ok: true, receipt: cd.receipt, duplicateCount: cd.duplicateCount || 0 };
    }),
    closeControlledDownload: owned((tabId, payload) => {
      const entry = entries.get(tabId);
      if (!entry) return { ok: false, error: 'TAB_NOT_FOUND' };
      const cd = entry.controlledDownload;
      const bindingId = String(payload?.bindingId || '').trim();
      if (cd && (!bindingId || cd.bindingId === bindingId)) {
        closeControlledDownloadAttempt(entry, String(payload?.reason || 'closed'));
      }
      return { ok: true };
    }),
    startRecording,
    pauseRecording,
    stopRecording,
    getRecordingStatus,
    pickTargetElement,
    cancelPickTarget,
    scanTablePage: owned((tabId, payload, owner) => runAutomationDom(tabId, payload, owner, scanTablePageDom)),
    execAutomationStep: owned((tabId, payload, owner) => runAutomationDom(tabId, payload, owner, execAutomationStepDom)),
    observeAutomationCandidates: owned((tabId, payload, owner) => runAutomationDom(tabId, payload, owner, observeCandidatesDom)),
    setExecutionMask: owned(setExecutionMask),
  };
}

module.exports = {
  WORKBENCH_PARTITION,
  SESSION_COOKIE_TTL_SECONDS,
  buildPersistentCookieDetails,
  createWorkbenchViews,
  isCompatiblePinnedOrigin,
  parseSafeWebUrl,
};
