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
    void Promise.resolve(targetSession.cookies.set(details))
      .then(() => {
        scheduleCookieFlush(targetSession);
      })
      .catch(() => {
        // Ignore cookies rejected by Chromium policy or racing navigation teardown.
      })
      .finally(() => {
        promotingCookies.delete(dedupKey);
      });
  };

  const ensureSessionPersistence = () => {
    ensureSessionStorageLoaded();
    if (cookiePersistenceInstalled) return true;
    const targetSession = session.fromPartition(WORKBENCH_PARTITION);
    if (!targetSession?.cookies || typeof targetSession.cookies.on !== 'function') return false;
    cookiePersistenceInstalled = true;
    targetSession.cookies.on('changed', (_event, cookie, _cause, removed) => {
      scheduleCookieFlush(targetSession);
      if (removed || !cookie || !cookie.session) return;
      promoteSessionCookie(targetSession, cookie);
    });
    if (typeof targetSession.cookies.get === 'function') {
      void Promise.resolve(targetSession.cookies.get({}))
        .then(allCookies => {
          if (!Array.isArray(allCookies)) return;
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
      if (entry.recording) {
        void harvestRecordedStepsFromEntry(entry, false)
          .then(steps => {
            if (Array.isArray(steps) && steps.length > 0) {
              entry.recordedSteps = mergeUniqueSteps(entry.recordedSteps, steps);
            }
          })
          .catch(() => {});
      }
    });
    function invalidateFillGuards() {
      entry.fillNavigationRevision = (entry.fillNavigationRevision || 0) + 1;
      entry.fillGuards?.clear();
      entry.clickApproval?.clear();
    }
    contents.on('did-start-navigation', invalidateFillGuards);
    contents.on('dom-ready', () => {
      void injectNetworkTapIntoEntry(entry).catch(() => {});
      if (entry.recording) {
        void injectRecorderIntoEntry(entry).catch(() => {});
      }
    });
    contents.on('did-navigate', (_event, url) => {
      invalidateFillGuards();
      if (url) entry.lastUrl = url;
      entry.undoStack = [];
      emitState(tabId, entry);
    });
    contents.on('did-finish-load', () => {
      void injectNetworkTapIntoEntry(entry).catch(() => {});
      if (entry.recording) {
        void injectRecorderIntoEntry(entry).catch(() => {});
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
    attachViewListeners(tabId, entry, view);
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
    entry.lastActiveAt = Date.now();
    emitState(tabId, entry);
    return true;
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
        const host = ensureEmbeddedHost(owner);
        if (host) {
          host.addChildView(view);
        }
        if (entry.window && !entry.window.isDestroyed()) {
          entry.window.hide();
        }
      } else {
        if (!entry.window || entry.window.isDestroyed()) {
          const win = new BaseWindow({
            title: entry.title ? `${entry.title} · 启元AI WorkPal` : '启元AI WorkPal',
            icon: getIcon ? getIcon() : undefined,
            width: 1240,
            height: 820,
            show: false,
          });
          win.setMenuBarVisibility(false);
          win.on('resize', () => resizeStandaloneWindow(entry));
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
        entry.window.contentView.addChildView(view);
        view.setVisible(true);
        resizeStandaloneWindow(entry);
        entry.window.show();
        entry.window.focus();
      }
      entry.embedded = embedded;
    } else if (!embedded && entry.window && !entry.window.isDestroyed()) {
      if (entry.window.isMinimized()) entry.window.restore();
      entry.window.show();
      entry.window.focus();
    }
    emitState(tabId, entry);
  };

  const open = async (tabId, rawUrl, title = '', options = {}) => {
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
        source: options.source === 'org' ? 'org' : 'personal',
        lastActiveAt: Date.now(),
        undoStack: [],
        leases: new Map(),
        leaseMeta: new Map(),
        recordedSteps: [],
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

    const currentUrl = view.webContents.getURL();
    if (!currentUrl || options.forceReload || (options.navigateIfDifferent && currentUrl !== parsed.href)) {
      await view.webContents.loadURL(parsed.href);
    }
    emitState(id, entry);
    return serializeEntry(id, entry);
  };

  const setViewport = (tabId, bounds, focus = false, options = {}) => {
    const id = String(tabId || '').trim();
    const entry = entries.get(id);
    if (!entry || !entry.embedded) return false;
    const rect = normalizeBounds(bounds);
    if (!rect) {
      if (entry.view && !entry.view.webContents.isDestroyed()) {
        entry.view.setVisible(false);
      }
      if (embeddedClipHost) {
        embeddedClipHost.setVisible(false);
      }
      entry.visible = false;
      emitState(id, entry);
      return true;
    }
    entry.lastActiveAt = Date.now();
    // Hide all other embedded views so only the active tab occupies the viewport.
    for (const [otherId, other] of entries.entries()) {
      if (otherId !== id && other.embedded && other.view && !other.view.webContents.isDestroyed()) {
        other.view.setVisible(false);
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
    emitState(id, entry);
    return true;
  };

  const hideAllEmbedded = () => {
    if (embeddedClipHost) {
      embeddedClipHost.setVisible(false);
    }
    for (const [id, entry] of entries.entries()) {
      if (entry.embedded && entry.view && !entry.view.webContents.isDestroyed()) {
        entry.view.setVisible(false);
        if (entry.visible) {
          entry.visible = false;
          emitState(id, entry);
        }
      }
    }
    return true;
  };

  const captureThumbnail = async tabId => {
    const entry = entries.get(String(tabId || '').trim());
    if (!entry || !entry.view || entry.view.webContents.isDestroyed()) return null;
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
    entry.lastUrl = parsed.href;
    await view.webContents.loadURL(parsed.href);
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

  const openExternal = async rawUrl => {
    const parsed = parseSafeWebUrl(rawUrl);
    await shell.openExternal(parsed.href);
    return true;
  };

  const close = tabId => {
    const id = String(tabId || '').trim();
    const entry = entries.get(id);
    if (!entry) return false;
    if (entry.recordPollTimer) {
      clearInterval(entry.recordPollTimer);
      entry.recordPollTimer = null;
    }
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

  const clearSessionData = async () => {
    // Revoke all active automation leases, timers, and visual states across every tab on logout/org switch.
    for (const [id, entry] of [...entries.entries()]) {
      if (entry.recordPollTimer) {
        clearInterval(entry.recordPollTimer);
        entry.recordPollTimer = null;
      }
      entry.recording = false;
      entry.recordedSteps = [];
      entry.leases?.clear?.();
      entry.leaseMeta?.clear?.();
      if (entry.aiActive) {
        entry.aiActive = false;
        void injectAiActiveFrameStyle(entry, false).catch(() => {});
      }
      if (entry.source === 'org') {
        close(id);
      }
    }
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
    if (snapshotPath) {
      try {
        if (fs.existsSync(snapshotPath)) fs.unlinkSync(snapshotPath);
      } catch {
        // Ignore cleanup failure on missing/locked file.
      }
    }
    const targetSession = session.fromPartition(WORKBENCH_PARTITION);
    await targetSession.clearStorageData();
    await targetSession.clearCache();
    if (targetSession?.cookies && typeof targetSession.cookies.flushStore === 'function') {
      await targetSession.cookies.flushStore();
    }
    return true;
  };

  const getCdpTargetId = tabId => {
    const id = String(tabId || '').trim();
    const entry = entries.get(id);
    if (!entry || !entry.view || entry.view.webContents.isDestroyed()) return null;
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

  const canGrantLease = (entry, mode = 'exclusive', ownerType = 'agent') => {
    pruneDeadLeases(entry);
    if (entry.recording && ownerType !== 'recorder') {
      return { ok: false, reason: 'TAB_RECORDING_IN_PROGRESS' };
    }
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
    if (entry.leases.has(cleanLease) && entry.leases.get(cleanLease) === pidNum) {
      return { ok: true, tabId: id, leaseId: cleanLease, mode };
    }
    const check = canGrantLease(entry, mode, ownerType);
    if (!check.ok) {
      return { ok: false, reason: check.reason, tabId: id };
    }
    entry.leases.set(cleanLease, pidNum);
    entry.leaseMeta.set(cleanLease, {
      mode: mode === 'shared_read' ? 'shared_read' : 'exclusive',
      ownerType: String(ownerType || 'agent'),
      acquiredAt: Date.now(),
    });
    return { ok: true, tabId: id, leaseId: cleanLease, mode };
  };

  const releaseLease = (tabId, leaseId) => {
    const id = String(tabId || '').trim();
    const entry = entries.get(id);
    if (!entry) return false;
    const cleanLease = String(leaseId || '').trim();
    const removed = Boolean(entry.leases?.delete(cleanLease));
    entry.leaseMeta?.delete(cleanLease);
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
        recordedSteps: [],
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
            leases: entry.leases,
          };
        });
      }
      releaseLease(id, leaseId);
      return null;
    }
    return {
      targetId: String(targetId),
      leases: entry.leases,
    };
  };

  const getMcpTarget = (tabId, leaseId) => {
    const id = String(tabId || '').trim();
    const entry = entries.get(id) || (leaseId && [...entries.values()].find(
      candidate => candidate.appId === id && candidate.leases?.has(leaseId),
    ));
    if (!entry) return null;
    if (!entry.leases) entry.leases = new Map();
    return { leases: entry.leases };
  };

  const inspectPage = async (tabId, options = {}) => {
    const id = String(tabId || '').trim();
    const entry = entries.get(id);
    if (!entry || !entry.view || entry.view.webContents.isDestroyed()) {
      throw new Error('当前工作台页面尚未激活或已休眠，请先打开对应页面');
    }
    const contents = entry.view.webContents;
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
    if (!entry || !entry.view || entry.view.webContents.isDestroyed()) {
      throw new Error('当前工作台页面尚未激活，无法执行自动填表');
    }
    if (!Array.isArray(rawItems) || rawItems.length === 0) {
      return { appliedCount: 0, skipped: [], undoAvailable: Boolean(entry.undoStack?.length), submitGuardHighlighted: 0 };
    }
    const items = rawItems
      .slice(0, MAX_FILL_ITEMS)
      .filter(item => item && typeof item === 'object' && typeof item.fieldId === 'string' && item.fieldId.trim())
      .map(item => ({
        fieldId: String(item.fieldId).trim().slice(0, 64),
        value: String(item.value ?? '').slice(0, 4000),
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

    const script = `((items, guardedFields) => {
      const SECRET_FIELD_RE = /(password|passwd|pwd|secret|token|pin|cvv|passcode|密码|口令)/i;
      const STYLE_ID = '__genesis_workbench_ai_style__';
      if (!document.getElementById(STYLE_ID)) {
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

      for (const item of items) {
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
        if (guardedFields) {
          const expected = guardedFields[item.fieldId];
          const name = (el.getAttribute('name') || '').replace(/\\s+/g, ' ').trim().slice(0, 80);
          const current = isEditableRich
            ? String(el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim().slice(0, 300)
            : (inputType === 'checkbox' || inputType === 'radio' ? String(Boolean(el.checked)) : String(el.value ?? '').slice(0, 300));
          if (!expected || expected.frameUrl !== window.location.href || expected.name !== name || expected.inputType !== inputType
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

        const prevTitle = el.getAttribute('title');
        if (isEditableRich) {
          snapshot.push({ fieldId: item.fieldId, isContentEditable: true, prevValue: String(el.innerText ?? ''), prevTitle });
          el.focus();
          el.innerText = item.value;
          el.dispatchEvent(new Event('input', { bubbles: true }));
          el.dispatchEvent(new Event('change', { bubbles: true }));
          el.dispatchEvent(new Event('blur', { bubbles: true }));
        } else if (inputType === 'checkbox' || inputType === 'radio') {
          snapshot.push({ fieldId: item.fieldId, isChecked: true, prevChecked: Boolean(el.checked), prevTitle });
          const nextChecked = ['true', '1', 'yes', 'on', '是', '勾选'].includes(item.value.trim().toLowerCase());
          el.checked = nextChecked;
          el.dispatchEvent(new Event('input', { bubbles: true }));
          el.dispatchEvent(new Event('change', { bubbles: true }));
        } else if (tag === 'select') {
          snapshot.push({ fieldId: item.fieldId, isChecked: false, prevValue: String(el.value ?? ''), prevTitle });
          const targetLower = item.value.trim().toLowerCase();
          const matched = Array.from(el.options).find(
            opt => opt.value.trim().toLowerCase() === targetLower
              || opt.textContent.trim().toLowerCase() === targetLower
              || opt.textContent.trim().toLowerCase().includes(targetLower),
          );
          if (!matched) {
            snapshot.pop();
            skipped.push({ fieldId: item.fieldId, reason: '下拉框中无匹配选项' });
            continue;
          }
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

        el.classList.add('genesis-ai-filled');
        el.setAttribute('title', '✨ AI 自动填报 · 来源: ' + item.sourceReason);
        appliedCount += 1;
      }

      // Highlight high-risk submit buttons in amber so human confirms manually (never auto-clicked).
      let submitGuardHighlighted = 0;
      document.querySelectorAll('[data-genesis-submit-id]').forEach(btn => {
        btn.classList.add('genesis-ai-submit-guard');
        btn.setAttribute('title', '⚠️ 高危提交按钮已由 WorkPal AI 拦截，请人工复核后手动点击');
        submitGuardHighlighted += 1;
      });

      return { appliedCount, skipped, snapshot, matchedIds, submitGuardHighlighted };
    })(${safeJsonArg(items)}, ${safeJsonArg(guard?.fields || null)})`;

    const frames = listTargetFrames(entry.view.webContents);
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
    if (!entry || !entry.view || entry.view.webContents.isDestroyed()) return false;
    const script = `((maxItems, maxSingleBytes) => {
      if (window.__genesisApiTapInstalled) return true;
      window.__genesisApiTapInstalled = true;
      window.__genesisApiRing = [];
      window.__genesisApiReplayTemplates = new Map();
      window.__genesisApiSeq = 1;
      const SECRET_KEY_RE = /(password|passwd|pwd|secret|token|cookie|authorization|apikey|api_key|private_key|cvv|pin|口令|密码)/i;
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
      const redact = (val, depth = 0) => {
        if (depth > 6 || val === null || val === undefined) return val;
        if (Array.isArray(val)) return val.slice(0, 2000).map(item => redact(item, depth + 1));
        if (typeof val === 'object') {
          const out = {};
          for (const [k, v] of Object.entries(val)) {
            out[k] = SECRET_KEY_RE.test(k) ? '[REDACTED]' : redact(v, depth + 1);
          }
          return out;
        }
        return val;
      };
      const inferPaginationMeta = data => {
        if (!data || typeof data !== 'object') return { itemsPath: '', itemCount: 0, totalCount: null, sampleKeys: [] };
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
        ];
        const hit = candidates.find(c => Array.isArray(c.arr));
        if (!hit) {
          const innerObj =
            data.data && typeof data.data === 'object' && !Array.isArray(data.data)
              ? data.data
              : data.result && typeof data.result === 'object' && !Array.isArray(data.result)
                ? data.result
                : data;
          return {
            kind: 'object',
            itemsPath: '',
            itemCount: 0,
            totalCount: null,
            sampleKeys: Object.keys(innerObj).slice(0, 16),
          };
        }
        const host = hit.host && typeof hit.host === 'object' ? hit.host : {};
        const rawTotal = host.total ?? host.totalCount ?? host.total_count ?? host.count ?? data.total ?? data.totalCount ?? null;
        const totalCount = typeof rawTotal === 'number' && Number.isFinite(rawTotal) ? rawTotal : null;
        const firstObj = hit.arr.find(item => item && typeof item === 'object' && !Array.isArray(item));
        const sampleKeys = firstObj ? Object.keys(firstObj).slice(0, 16) : [];
        return { kind: 'list', itemsPath: hit.path, itemCount: hit.arr.length, totalCount, sampleKeys };
      };
      const recordResponse = (method, rawUrl, status, rawText, reqBodyText, contentType, safeReqHeaders) => {
        try {
          if (status < 200 || status >= 300) return;
          if (!rawText || rawText.length > maxSingleBytes) return;
          const trimmed = rawText.trim();
          const looksJson = (contentType || '').toLowerCase().includes('json') || trimmed.startsWith('{') || trimmed.startsWith('[');
          if (!looksJson) return;
          const parsedUrl = new URL(rawUrl, window.location.href);
          const pageUrlObj = new URL(window.location.href);
          if (!isSameSiteOrLocal(parsedUrl, pageUrlObj)) return;
          const parsedJson = JSON.parse(trimmed);
          const safeJson = redact(parsedJson);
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
          const input = args[0];
          const init = args[1] || {};
          const reqUrl = typeof input === 'string' ? input : (input && input.url) || '';
          const method = (init && init.method) || (input && input.method) || 'GET';
          const bodyText = typeof init?.body === 'string' ? init.body : '';
          const safeHeaders = extractSafeHeaders(init?.headers || (input && input.headers));
          return origFetch.apply(this, args).then(resp => {
            try {
              const ct = resp.headers && resp.headers.get ? (resp.headers.get('content-type') || '') : '';
              if (resp.ok && (ct.toLowerCase().includes('json') || !ct)) {
                resp.clone().text().then(txt => recordResponse(method, resp.url || reqUrl, resp.status, txt, bodyText, ct, safeHeaders)).catch(() => {});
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
        const bodyText = typeof body === 'string' ? body : '';
        this.addEventListener('load', () => {
          try {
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
    if (!entry || !entry.view || entry.view.webContents.isDestroyed()) {
      return { apis: [] };
    }
    await injectNetworkTapIntoEntry(entry);
    const kw = String(keyword || '').trim().toLowerCase().slice(0, 80);
    const script = `((kw) => {
      const ring = Array.isArray(window.__genesisApiRing) ? window.__genesisApiRing : [];
      return ring
        .filter(r => !kw || String(r.urlPath || '').toLowerCase().includes(kw) || (r.sampleKeys || []).some(k => k.toLowerCase().includes(kw)))
        .slice(-20)
        .reverse()
        .map(r => ({
          reqId: r.reqId,
          method: r.method,
          urlPath: r.urlPath,
          status: r.status,
          kind: r.kind || (r.itemCount > 0 ? 'list' : 'object'),
          itemsPath: r.itemsPath,
          itemCount: r.itemCount,
          totalCount: r.totalCount,
          sampleKeys: r.sampleKeys,
          capturedAt: r.capturedAt,
        }));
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
      const SECRET_KEY_RE = /(password|passwd|pwd|secret|token|cookie|authorization|apikey|api_key|private_key|cvv|pin|口令|密码)/i;
      const redact = (val, depth = 0) => {
        if (depth > 6 || val === null || val === undefined) return val;
        if (Array.isArray(val)) return val.map(item => redact(item, depth + 1));
        if (typeof val === 'object') {
          const out = {};
          for (const [k, v] of Object.entries(val)) {
            out[k] = SECRET_KEY_RE.test(k) ? '[REDACTED]' : redact(v, depth + 1);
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
    entry.aiActive = Boolean(active);
    return injectAiActiveFrameStyle(entry, entry.aiActive);
  };

  const executePageAction = async (tabId, rawAction, policy) => {
    const cleanPolicy = String(policy || 'read_only').trim().toLowerCase();
    const action = rawAction && typeof rawAction === 'object' ? rawAction : {};
    const actionType = String(action.type || '').trim().toLowerCase();
    const id = String(tabId || '').trim();
    const entry = entries.get(id);
    if (!entry || !entry.view || entry.view.webContents.isDestroyed()) {
      throw new Error('当前工作台页面尚未激活，无法执行浏览器操作');
    }
    const allowedReadOnlyTypes = new Set(['scroll', 'wait']);
    if (cleanPolicy !== 'guided_auto' && !allowedReadOnlyTypes.has(actionType)) {
      throw new Error(`READ_ONLY_POLICY_BLOCKED: 当前处于「仅查看」模式，已阻止执行 ${actionType || 'write'} 操作`);
    }

    const contents = entry.view.webContents;

    if (actionType === 'wait') {
      const ms = Math.max(100, Math.min(MAX_WAIT_ACTION_MS, Number(action.ms) || 600));
      await new Promise(resolve => setTimeout(resolve, ms));
      return { ok: true, status: 'executed', actionType, url: contents.getURL() || entry.lastUrl || '' };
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
      await new Promise(resolve => setTimeout(resolve, 450));
      return {
        ok: true,
        status: 'executed',
        actionType,
        url: contents.getURL() || parsed.href,
        title: contents.getTitle() || entry.title || '',
      };
    }

    if (actionType === 'fill') {
      const fillItems = Array.isArray(action.fillItems || action.fill_items)
        ? (action.fillItems || action.fill_items)
        : [];
      const fillResult = await applyFillPlan(id, fillItems, cleanPolicy, action.fillGuard);
      return {
        ok: fillResult.appliedCount > 0,
        status: 'executed',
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
      const guarded = action.requireApprovalGuard === true;
      const approvalId = guarded && humanApproved ? action.approvalGuard : null;
      const approval = approvalId ? entry.clickApproval?.get(approvalId) : null;
      const navigationRevision = entry.fillNavigationRevision || 0;
      const actionUrl = contents.getURL();
      if (approvalId) {
        entry.clickApproval?.delete(approvalId);
        if (!approval || approval.contents !== contents || approval.url !== actionUrl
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
        forceReview: guarded && humanApproved && !approval,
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
        const norm = s => clean(s).toLowerCase();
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
        const ancestorContainsText = (el, needle) => {
          const n = norm(needle);
          if (!n) return false;
          let cur = el.parentElement;
          for (let d = 0; cur && d < 6; d += 1, cur = cur.parentElement) {
            const cTag = cur.tagName.toLowerCase();
            if (cTag === 'body' || cTag === 'main' || cTag === 'html') break;
            const t = norm(cur.innerText || '');
            if (t.length > 0 && t.length <= 900 && t.includes(n)) return true;
          }
          return false;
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
        const candidates = Array.from(document.querySelectorAll(CANDIDATE_SEL)).filter(isVisible);

        let target = null;

        // 1) Ephemeral runtime action ID (from inspectPage)
        if (elementId) {
          const byId = document.querySelector('[data-genesis-action-id="' + CSS.escape(elementId) + '"]');
          if (byId && isVisible(byId)) target = byId;
        }

        // 2) Stable testId / DOM id
        if (!target && testIdHint) {
          const byTestId = document.querySelector('[data-testid="' + CSS.escape(testIdHint) + '"]')
            || document.getElementById(testIdHint);
          if (byTestId && isVisible(byTestId)) target = byTestId;
        }

        // 3) Card/Row container anchor + action label/text joint match (exact pass first, then fuzzy pass)
        if (!target && containerTextHint) {
          const inContainer = candidates.filter(node => ancestorContainsText(node, containerTextHint));
          const exactDesired = [norm(textHint), norm(ariaLabelHint), norm(labelHint)].filter(Boolean);
          if (exactDesired.length > 0) {
            target = inContainer.find(node => {
              const nText = norm(getOwnText(node));
              const nAria = norm(getAria(node));
              return exactDesired.some(d => (nText && nText === d) || (nAria && nAria === d));
            }) || null;
            if (!target) {
              target = inContainer.find(node => {
                const nText = norm(getOwnText(node));
                const nAria = norm(getAria(node));
                return exactDesired.some(d => (nAria && nAria.includes(d)) || (nText && nText.includes(d)));
              }) || null;
            }
          } else if (inContainer.length === 1) {
            target = inContainer[0];
          }
        }

        // 4) Exact aria-label / title match (critical when aria-label is richer than innerText)
        const ariaTargets = [norm(ariaLabelHint), norm(labelHint)].filter(Boolean);
        if (!target && ariaTargets.length > 0) {
          for (const node of candidates) {
            const nAria = norm(getAria(node));
            if (nAria && ariaTargets.includes(nAria)) {
              target = node;
              break;
            }
          }
        }

        // 5) Exact href pathname match
        if (!target && hrefHint) {
          const normHref = norm(hrefHint);
          for (const node of candidates) {
            const nHref = norm(getCleanHref(node));
            if (nHref && nHref === normHref) {
              target = node;
              break;
            }
          }
        }

        // 6) Exact visible text match
        const textTargets = [norm(textHint), norm(labelHint)].filter(Boolean);
        if (!target && textTargets.length > 0) {
          for (const node of candidates) {
            const nText = norm(getOwnText(node));
            if (nText && textTargets.includes(nText)) {
              target = node;
              break;
            }
          }
        }

        // 7) Substring match across BOTH aria-label/title AND innerText (never short-circuiting aria-label)
        const fuzzyTargets = [norm(ariaLabelHint), norm(labelHint), norm(textHint)].filter(Boolean);
        if (!target && fuzzyTargets.length > 0) {
          for (const node of candidates) {
            const nText = norm(getOwnText(node));
            const nAria = norm(getAria(node));
            if (fuzzyTargets.some(f => (nAria && nAria.includes(f)) || (nText && nText.includes(f)))) {
              target = node;
              break;
            }
          }
        }

        // 8) Structured cssHint fallback (only if selector is specific, never bare tag name like "button")
        if (!target && cssHint && !/^[a-z]+$/i.test(cssHint)) {
          try {
            const matched = Array.from(document.querySelectorAll(cssHint)).filter(isVisible);
            if (matched.length === 1) {
              target = matched[0];
            } else if (matched.length > 1 && fuzzyTargets.length > 0) {
              target = matched.find(n => {
                const nText = norm(getOwnText(n));
                const nAria = norm(getAria(n));
                return fuzzyTargets.some(f => nAria === f || nText === f || (nAria && nAria.includes(f)) || (nText && nText.includes(f)));
              }) || null;
            }
          } catch {}
        }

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
        const SAFE_FORM_BTN_RE = /^(搜索|查询|检索|筛选|重置|刷新|取消|返回|关闭|展开|收起|search|filter|reset|cancel|back|close)$/i;
        const targetTag = target.tagName.toLowerCase();
        const explicitType = String(target.getAttribute('type') || '').trim().toLowerCase();
        const inNavArea = Boolean(target.closest('nav, header, aside, [role="navigation"], [role="tablist"], [role="menubar"]'));
        const inRealForm = Boolean(target.closest('form')) && !target.closest('form[role="search"]');
        const isRealSubmit = !inNavArea
          && !SAFE_FORM_BTN_RE.test(realText)
          && (
            (targetTag === 'input' && explicitType === 'submit')
            || (inRealForm && (explicitType === 'submit' || (targetTag === 'button' && !explicitType)))
          );
        const isHighRisk = isRealSubmit
          || target.hasAttribute('data-genesis-submit-id')
          || HIGH_RISK_RE.test(ownText + ' ' + ownAria);

        const reviewFingerprint = () => {
          const form = target.closest('form');
          const fields = form ? Array.from(form.elements, control => [
            control.name, control.value, control.checked, control.disabled,
            control.selectedOptions ? Array.from(control.selectedOptions, option => option.value) : null,
            control.files ? Array.from(control.files, file => [file.name, file.size, file.lastModified]) : null,
          ]) : [];
          return JSON.stringify([window.location.href, window.performance?.timeOrigin, targetTag, explicitType,
            getOwnText(target), target.getAttribute('aria-label'), target.getAttribute('href'),
            target.getAttribute('formaction'), target.getAttribute('formmethod'), form?.action, form?.method, fields]);
        };
        const reviewCache = '__genesisWorkbenchClickReview';
        let approvedFingerprint;
        if (approvalId) {
          const mark = target[reviewCache];
          if (!mark || mark.id !== approvalId || mark.fingerprint !== reviewFingerprint()) {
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
          if (reviewId) target[reviewCache] = { id: reviewId, fingerprint: reviewFingerprint() };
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
        const targetTestId = clean(target.getAttribute('data-testid') || target.id || '').slice(0, 80);
        const targetCss = buildStableCss(target);
        const targetHref = getCleanHref(target);
        const targetContainer = getContainerText(target);
        const carryOutClick = () => {
            target.classList.remove('genesis-ai-click-aim');
            try {
              target.focus();
            } catch {}
            if (approvalId && (!target.isConnected || approvedFingerprint !== reviewFingerprint())) {
              return { found: true, approvalStale: true };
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
        if (reviewId) return carryOutClick();
        return new Promise(resolve => { setTimeout(() => resolve(carryOutClick()), 260); });
      })(${safeJsonArg(clickParams)})`;

      // Smart polling wait for async SPA route/list rendering (0ms penalty when element is immediately ready).
      const deadline = Date.now() + waitTimeoutMs;
      let clickRes = null;
      let matchedFrame = null;
      while (true) {
        if (guarded && (entry.view?.webContents !== contents || contents.getURL() !== actionUrl
            || (entry.fillNavigationRevision || 0) !== navigationRevision)) {
          return { ok: false, status: 'approval_stale', actionType, url: contents.getURL() };
        }
        const frames = approval ? [approval.frame] : listTargetFrames(contents);
        for (const frame of frames) {
          try {
            const res = await frame.executeJavaScript(clickScript, true);
            if (res && res.found) {
              clickRes = res;
              matchedFrame = frame;
              break;
            }
          } catch {
            if (guarded) return { ok: false, status: 'outcome_unknown', actionType, url: contents.getURL() };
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
          entry.clickApproval.set(clickParams.reviewId, { contents, url: actionUrl, navigationRevision, frame: matchedFrame });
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
      // Wait briefly for SPA route transition or XHR load after click.
      await new Promise(resolve => setTimeout(resolve, 450));
      return {
        ok: true,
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

  const buildRecorderInjectScript = () => `(() => {
      const SECRET_RE = /(password|passwd|pwd|secret|token|pin|cvv|passcode|密码|口令)/i;
      const clean = s => String(s || '').replace(/\\s+/g, ' ').trim();
      const getLabel = el => {
        if (!el) return '';
        if (el.id) {
          const lbl = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
          if (lbl) return clean(lbl.innerText || lbl.textContent).slice(0, 80);
        }
        return clean(
          el.getAttribute('aria-label')
          || el.getAttribute('placeholder')
          || el.getAttribute('name')
          || el.innerText
          || el.value
          || el.tagName,
        ).slice(0, 80);
      };
      if (window.__genesisRecorderCleanup) {
        try { window.__genesisRecorderCleanup(); } catch {}
      }
      if (!Array.isArray(window.__genesisRecorderSteps)) {
        window.__genesisRecorderSteps = [];
      }
      const pushStep = step => {
        if (window.__genesisRecorderSteps.length >= 60) return;
        const prev = window.__genesisRecorderSteps[window.__genesisRecorderSteps.length - 1];
        if (
          prev
          && prev.kind === step.kind
          && prev.label === step.label
          && prev.valuePreview === step.valuePreview
          && (Date.now() - prev.timestamp) < 1500
        ) {
          return;
        }
        window.__genesisRecorderSteps.push({ ...step, frameUrl: window.location.href, timestamp: Date.now() });
      };
      const buildCssHint = el => {
        if (!el || !(el instanceof HTMLElement)) return '';
        if (el.id) return '#' + CSS.escape(el.id);
        const dt = el.getAttribute('data-testid');
        if (dt) return '[data-testid="' + CSS.escape(dt) + '"]';
        const nm = el.getAttribute('name');
        if (nm) return el.tagName.toLowerCase() + '[name="' + CSS.escape(nm) + '"]';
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
              seg += ':nth-of-type(' + (sameTag.indexOf(cur) + 1) + ')';
            }
          }
          segs.unshift(seg);
          cur = parent;
        }
        return segs.join(' > ').slice(0, 180);
      };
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
      const GENERIC_BTN_RE = /^(进入|编辑|详情|查看|删除|打开|下载|操作|管理|配置|复制|启用|停用|更多|运行|edit|view|open|delete|more|details?)$/i;
      const getRecentApiMeta = () => {
        const ring = Array.isArray(window.__genesisApiRing) ? window.__genesisApiRing : [];
        if (!ring.length) return null;
        const latest = ring[ring.length - 1];
        if (!latest || (Date.now() - Number(latest.capturedAt || 0)) > 2500) return null;
        return {
          method: latest.method,
          urlPath: latest.urlPath,
          itemsPath: latest.itemsPath,
          totalCount: latest.totalCount,
        };
      };
      const onClick = ev => {
        const target = ev.target && ev.target.closest ? ev.target.closest('button, a, [role="button"], [role="tab"], [role="menuitem"], input[type="submit"], input[type="button"], .ant-menu-item, .el-menu-item') : null;
        if (!target) return;
        const ariaLabel = clean(target.getAttribute('aria-label') || target.getAttribute('title') || '').slice(0, 100);
        const ownText = clean(target.innerText || target.value || '').slice(0, 80);
        const containerText = getContainerText(target);
        const href = getCleanHref(target);
        let label = ariaLabel || ownText || getLabel(target);
        if (!ariaLabel && ownText && containerText && GENERIC_BTN_RE.test(ownText) && ownText !== containerText) {
          label = ownText + '「' + containerText + '」';
        }
        if (!label) return;
        const role = clean(target.getAttribute('role') || (target.tagName.toLowerCase() === 'a' ? 'link' : 'button'));
        const testId = clean(target.getAttribute('data-testid') || target.id || '').slice(0, 60);
        const cssHint = buildCssHint(target).slice(0, 180);
        pushStep({
          kind: 'click',
          tag: target.tagName.toLowerCase(),
          role,
          testId,
          cssHint,
          ariaLabel,
          text: ownText,
          href,
          containerText,
          label: label.slice(0, 100),
          valuePreview: '',
          recentApi: getRecentApiMeta(),
        });
      };
      const recordField = (el, isBlurEvent) => {
        if (!el || !(el instanceof HTMLElement)) return;
        const tag = el.tagName.toLowerCase();
        const isRich = !['input', 'textarea', 'select'].includes(tag) && (el.isContentEditable || el.getAttribute('role') === 'textbox');
        if (isBlurEvent && !isRich) return;
        if (!['input', 'textarea', 'select'].includes(tag) && !isRich) return;
        const inputType = tag === 'input' ? String(el.getAttribute('type') || 'text').toLowerCase() : (isRich ? 'richtext' : tag);
        const label = getLabel(el);
        const nameMeta = (el.getAttribute('name') || '') + ' ' + (el.id || '') + ' ' + label;
        if (inputType === 'password' || SECRET_RE.test(nameMeta)) return;
        const rawVal = isRich
          ? clean(el.innerText || '')
          : (tag === 'select' && el.selectedOptions?.[0] ? clean(el.selectedOptions[0].textContent || el.value) : String(el.value ?? ''));
        pushStep({
          kind: tag === 'select' ? 'select' : 'input',
          tag: isRich ? 'contenteditable' : tag,
          role: clean(el.getAttribute('role') || ''),
          testId: clean(el.getAttribute('data-testid') || el.id || '').slice(0, 60),
          cssHint: buildCssHint(el).slice(0, 140),
          label: label || tag,
          valuePreview: rawVal.slice(0, 120),
        });
      };
      const onChange = ev => recordField(ev.target, false);
      const onBlur = ev => recordField(ev.target, true);
      document.addEventListener('click', onClick, true);
      document.addEventListener('change', onChange, true);
      document.addEventListener('blur', onBlur, true);
      window.__genesisRecorderCleanup = () => {
        document.removeEventListener('click', onClick, true);
        document.removeEventListener('change', onChange, true);
        document.removeEventListener('blur', onBlur, true);
      };
      return true;
    })()`;

  const injectRecorderIntoEntry = async entry => {
    if (!entry || !entry.view || entry.view.webContents.isDestroyed()) return;
    const script = buildRecorderInjectScript();
    for (const frame of listTargetFrames(entry.view.webContents)) {
      try {
        await frame.executeJavaScript(script, true);
      } catch {
        // Ignore inaccessible frame.
      }
    }
  };

  const harvestRecordedStepsFromEntry = async (entry, clearRemote = false) => {
    if (!entry || !entry.view || entry.view.webContents.isDestroyed()) return [];
    const script = `((clearRemote) => {
      const steps = Array.isArray(window.__genesisRecorderSteps) ? window.__genesisRecorderSteps.slice() : [];
      if (clearRemote) {
        if (window.__genesisRecorderCleanup) {
          try { window.__genesisRecorderCleanup(); } catch {}
          window.__genesisRecorderCleanup = null;
        }
        window.__genesisRecorderSteps = [];
      }
      return steps;
    })(${Boolean(clearRemote)})`;
    const collected = [];
    for (const frame of listTargetFrames(entry.view.webContents)) {
      try {
        const steps = await frame.executeJavaScript(script, true);
        if (Array.isArray(steps)) collected.push(...steps);
      } catch {
        // Ignore detached frame.
      }
    }
    return collected;
  };

  const mergeUniqueSteps = (existing, incoming) => {
    const combined = [...(existing || []), ...(incoming || [])];
    combined.sort((a, b) => (Number(a.timestamp) || 0) - (Number(b.timestamp) || 0));
    const deduped = [];
    const seen = new Set();
    for (const step of combined) {
      const key = `${step.timestamp || 0}|${step.kind}|${step.label}|${step.valuePreview || ''}`;
      if (seen.has(key)) continue;
      seen.add(key);
      deduped.push(step);
      if (deduped.length >= 60) break;
    }
    return deduped;
  };

  const startRecording = async tabId => {
    const id = String(tabId || '').trim();
    const entry = entries.get(id);
    if (!entry || !entry.view || entry.view.webContents.isDestroyed()) {
      throw new Error('当前工作台页面尚未激活，无法开始录制操作');
    }
    if (pruneDeadLeases(entry) || entry.aiActive) {
      throw new Error('TAB_BUSY_WITH_AI: 当前页面正在执行 AI 自动化任务，请暂停后再开始录制');
    }
    if (entry.recordPollTimer) {
      clearInterval(entry.recordPollTimer);
      entry.recordPollTimer = null;
    }
    entry.recordedSteps = [];
    entry.recording = true;
    await injectRecorderIntoEntry(entry);
    // Periodically harvest recorded steps into main process so full-page reloads never lose prior steps.
    entry.recordPollTimer = setInterval(() => {
      if (!entry.recording || !entry.view || entry.view.webContents.isDestroyed()) {
        if (entry.recordPollTimer) {
          clearInterval(entry.recordPollTimer);
          entry.recordPollTimer = null;
        }
        return;
      }
      void harvestRecordedStepsFromEntry(entry, false)
        .then(steps => {
          if (Array.isArray(steps) && steps.length > 0) {
            entry.recordedSteps = mergeUniqueSteps(entry.recordedSteps, steps);
          }
        })
        .catch(() => {});
    }, 900);
    if (typeof entry.recordPollTimer.unref === 'function') {
      entry.recordPollTimer.unref();
    }
    return { recording: true, tabId: id };
  };

  const stopRecording = async tabId => {
    const id = String(tabId || '').trim();
    const entry = entries.get(id);
    if (entry?.recordPollTimer) {
      clearInterval(entry.recordPollTimer);
      entry.recordPollTimer = null;
    }
    if (!entry || !entry.view || entry.view.webContents.isDestroyed()) {
      return { recording: false, steps: [], pageUrl: entry?.lastUrl || '', pageTitle: entry?.title || '' };
    }
    const freshSteps = await harvestRecordedStepsFromEntry(entry, true);
    const allSteps = mergeUniqueSteps(entry.recordedSteps, freshSteps);
    entry.recordedSteps = [];
    entry.recording = false;
    const contents = entry.view.webContents;
    return {
      recording: false,
      steps: allSteps,
      pageUrl: contents.getURL() || entry.lastUrl || '',
      pageTitle: entry.title || contents.getTitle() || '',
    };
  };

  const getRecordingStatus = async tabId => {
    const id = String(tabId || '').trim();
    const entry = entries.get(id);
    if (!entry || !entry.recording || !entry.view || entry.view.webContents.isDestroyed()) {
      return { recording: false, stepCount: 0 };
    }
    const freshSteps = await harvestRecordedStepsFromEntry(entry, false);
    const merged = mergeUniqueSteps(entry.recordedSteps, freshSteps);
    entry.recordedSteps = merged;
    return { recording: true, stepCount: merged.length };
  };

  const cleanupPickerInEntry = async entry => {
    if (!entry || !entry.view || entry.view.webContents.isDestroyed()) return;
    const cleanupScript = `(() => {
      if (window.__genesisPickerCleanup) {
        try { window.__genesisPickerCleanup(); } catch {}
        window.__genesisPickerCleanup = null;
      }
      window.__genesisPickerResult = null;
      window.__genesisPickerReplay = null;
      return true;
    })()`;
    for (const frame of listTargetFrames(entry.view.webContents)) {
      try {
        await frame.executeJavaScript(cleanupScript, true);
      } catch {}
    }
  };

  const cancelPickTarget = async tabId => {
    const id = String(tabId || '').trim();
    const entry = entries.get(id);
    if (!entry) return false;
    entry.pickToken = (entry.pickToken || 0) + 1;
    await cleanupPickerInEntry(entry);
    return true;
  };

  const pickTargetElement = async (tabId, options = {}) => {
    const id = String(tabId || '').trim();
    const entry = entries.get(id);
    if (!entry || !entry.view || entry.view.webContents.isDestroyed()) {
      throw new Error('当前工作台页面尚未激活，无法启动点选示教');
    }
    const stepLabel = String(options.stepLabel || '当前步骤').trim().slice(0, 60);
    const timeoutMs = Math.max(5000, Math.min(180000, Number(options.timeoutMs) || 90000));
    const myToken = (entry.pickToken || 0) + 1;
    entry.pickToken = myToken;

    await cleanupPickerInEntry(entry);

    const injectPickerScript = `((hintLabel) => {
      const SECRET_RE = /(password|passwd|pwd|secret|token|pin|cvv|passcode|密码|口令)/i;
      const GENERIC_BTN_RE = /^(进入|编辑|详情|查看|删除|打开|下载|操作|管理|配置|复制|启用|停用|更多|运行|edit|view|open|delete|more|details?)$/i;
      const clean = s => String(s || '').replace(/\\s+/g, ' ').trim();
      const INTERACTIVE_SEL = 'button, a, [role="button"], [role="tab"], [role="menuitem"], [role="link"], input[type="submit"], input[type="button"], .ant-menu-item, .el-menu-item';
      const resolveTarget = raw => {
        if (!raw || !(raw instanceof HTMLElement)) return null;
        return raw.closest ? (raw.closest(INTERACTIVE_SEL) || raw) : raw;
      };
      const buildCss = el => {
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
          if (cur.id) { segs.unshift('#' + CSS.escape(cur.id)); break; }
          const parent = cur.parentElement;
          let seg = tag;
          if (parent) {
            const sameTag = Array.from(parent.children).filter(c => c.tagName === cur.tagName);
            if (sameTag.length > 1) seg += ':nth-of-type(' + (sameTag.indexOf(cur) + 1) + ')';
          }
          segs.unshift(seg);
          cur = parent;
        }
        return segs.join(' > ').slice(0, 180);
      };
      const SENSITIVE_QS_RE = /(token|ticket|secret|key|code|auth|pass|sig|session|cookie)/i;
      const getHref = el => {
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
      const getContainer = el => {
        let cur = el.parentElement;
        for (let d = 0; cur && d < 6; d += 1, cur = cur.parentElement) {
          const cTag = cur.tagName.toLowerCase();
          if (cTag === 'body' || cTag === 'main' || cTag === 'html') break;
          const cls = typeof cur.className === 'string' ? cur.className.toLowerCase() : '';
          const cRole = (cur.getAttribute('role') || '').toLowerCase();
          const isCardOrRow = cTag === 'tr' || cTag === 'li' || cTag === 'article' || cRole === 'row' || cRole === 'listitem' || /(card|item|row|tile|panel)/.test(cls);
          if (!isCardOrRow) continue;
          const heading = cur.querySelector('h1, h2, h3, h4, h5, [class*="title"], [class*="name"], strong, td:first-child');
          const cand = clean(heading ? heading.innerText : '');
          if (cand && cand.length <= 80 && !SECRET_RE.test(cand)) return cand.slice(0, 60);
        }
        return '';
      };

      const box = document.createElement('div');
      box.id = '__genesis_picker_box__';
      box.style.cssText = 'position:fixed;pointer-events:none;z-index:2147483646;border:2px solid #2563EB;border-radius:6px;background:rgba(37,99,235,0.08);box-shadow:0 0 0 4px rgba(37,99,235,0.16);transition:all 60ms ease;display:none;';
      const badge = document.createElement('div');
      badge.id = '__genesis_picker_badge__';
      badge.style.cssText = 'position:fixed;pointer-events:none;z-index:2147483647;padding:4px 9px;border-radius:999px;background:#1D4ED8;color:#fff;font-size:11.5px;font-weight:600;font-family:system-ui,-apple-system,sans-serif;box-shadow:0 4px 12px rgba(29,78,216,0.28);display:none;white-space:nowrap;';
      (document.body || document.documentElement).appendChild(box);
      (document.body || document.documentElement).appendChild(badge);

      window.__genesisPickerResult = null;
      const cleanup = () => {
        document.removeEventListener('mousemove', onMove, true);
        document.removeEventListener('click', onPickClick, true);
        document.removeEventListener('keydown', onKey, true);
        try { box.remove(); badge.remove(); } catch {}
      };
      const onMove = ev => {
        const el = resolveTarget(ev.target);
        if (!el || el === box || el === badge) return;
        const r = el.getBoundingClientRect();
        if (r.width <= 0 || r.height <= 0) return;
        box.style.display = 'block';
        box.style.left = Math.max(0, r.left - 2) + 'px';
        box.style.top = Math.max(0, r.top - 2) + 'px';
        box.style.width = (r.width + 4) + 'px';
        box.style.height = (r.height + 4) + 'px';
        const own = clean(el.getAttribute('aria-label') || el.innerText || el.value || el.tagName).slice(0, 28);
        badge.textContent = '点选更新「' + hintLabel + '」' + (own ? ' → ' + own : '') + ' · Esc 取消';
        badge.style.display = 'block';
        const topPos = r.top > 34 ? (r.top - 30) : (r.bottom + 6);
        badge.style.top = Math.max(6, Math.min(window.innerHeight - 30, topPos)) + 'px';
        badge.style.left = Math.max(8, Math.min(window.innerWidth - 260, r.left)) + 'px';
      };
      const onPickClick = ev => {
        const el = resolveTarget(ev.target);
        if (!el) return;
        // Intercept briefly so host reads the 5D locator reliably even before full-page <a href> navigation,
        // then host invokes __genesisPickerReplay() immediately to perform the user's real click!
        ev.preventDefault();
        ev.stopPropagation();
        const ariaLabel = clean(el.getAttribute('aria-label') || el.getAttribute('title') || '').slice(0, 100);
        const ownText = clean(el.innerText || el.value || '').slice(0, 80);
        const containerText = getContainer(el);
        const href = getHref(el);
        let label = ariaLabel || ownText || el.tagName.toLowerCase();
        if (!ariaLabel && ownText && containerText && GENERIC_BTN_RE.test(ownText) && ownText !== containerText) {
          label = ownText + '「' + containerText + '」';
        }
        window.__genesisPickerReplay = () => {
          try { el.focus(); } catch {}
          el.click();
        };
        window.__genesisPickerResult = {
          picked: true,
          locator: {
            role: clean(el.getAttribute('role') || (el.tagName.toLowerCase() === 'a' ? 'link' : 'button')),
            name: label.slice(0, 100),
            text: ownText,
            aria_label: ariaLabel,
            test_id: clean(el.getAttribute('data-testid') || el.id || '').slice(0, 80),
            css_hint: buildCss(el),
            href,
            container_text: containerText,
          },
          label: label.slice(0, 100),
        };
        cleanup();
      };
      const onKey = ev => {
        if (ev.key === 'Escape') {
          ev.preventDefault();
          ev.stopPropagation();
          window.__genesisPickerResult = { cancelled: true };
          cleanup();
        }
      };
      document.addEventListener('mousemove', onMove, true);
      document.addEventListener('click', onPickClick, true);
      document.addEventListener('keydown', onKey, true);
      window.__genesisPickerCleanup = cleanup;
      return true;
    })(${safeJsonArg(stepLabel)})`;

    for (const frame of listTargetFrames(entry.view.webContents)) {
      try {
        await frame.executeJavaScript(injectPickerScript, true);
      } catch {}
    }

    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      if (entry.pickToken !== myToken || !entry.view || entry.view.webContents.isDestroyed()) {
        return { ok: false, cancelled: true };
      }
      for (const frame of listTargetFrames(entry.view.webContents)) {
        try {
          const result = await frame.executeJavaScript('window.__genesisPickerResult || null', true);
          if (result && result.picked) {
            // Execute the deferred native click in the target frame now that we safely hold the 5D locator.
            try {
              await frame.executeJavaScript(
                '(() => { const fn = window.__genesisPickerReplay; window.__genesisPickerReplay = null; if (typeof fn === "function") fn(); return true; })()',
                true,
              );
            } catch {}
            await cleanupPickerInEntry(entry);
            // Allow native click SPA/full navigation to settle briefly.
            await new Promise(resolve => setTimeout(resolve, 450));
            return {
              ok: true,
              picked: true,
              label: result.label || stepLabel,
              locator: result.locator,
              url: entry.view.webContents.getURL() || entry.lastUrl || '',
            };
          }
          if (result && result.cancelled) {
            await cleanupPickerInEntry(entry);
            return { ok: false, cancelled: true };
          }
        } catch {
          // Frame may have navigated — continue polling safely.
        }
      }
      await new Promise(resolve => setTimeout(resolve, 50));
    }

    await cleanupPickerInEntry(entry);
    return { ok: false, cancelled: true, timeout: true };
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
    openExternal,
    close,
    clearSessionData,
    listTabs,
    registerCatalogApps,
    getCdpTargetId,
    acquireMcpTarget,
    getMcpTarget,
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
    startRecording,
    stopRecording,
    getRecordingStatus,
    pickTargetElement,
    cancelPickTarget,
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
