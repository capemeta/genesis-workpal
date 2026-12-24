const { createHash } = require('node:crypto');

const SHARED_BROWSER_PARTITION = 'persist:jiuwenswarm-browser';

function panelIdentity(sessionId, memberId = '', label = '') {
  const sid = String(sessionId || '').trim() || 'default';
  const member = String(memberId || '').trim();
  const panelId = member
    ? `member:${createHash('sha256').update(JSON.stringify([sid, member])).digest('hex')}`
    : sid;
  return { panelId, sessionId: sid, memberId: member, label: String(label || member).trim() };
}

function processAlive(pid) {
  try {
    process.kill(pid, 0);
    return true;
  } catch (error) {
    // Permission errors must not turn a live owner's page into an eviction candidate.
    return error.code !== 'ESRCH';
  }
}

function hasLiveLease(entry, isAlive = processAlive) {
  for (const [id, pid] of entry.leases) {
    if (!isAlive(pid)) entry.leases.delete(id);
  }
  return entry.leases.size > 0;
}

function evictionCandidates(views, preserveId, activeId, isAlive = processAlive) {
  return [...views.entries()]
    .filter(([id, entry]) => id !== preserveId && id !== activeId && !entry.visible
      && !entry.creating && !hasLiveLease(entry, isAlive))
    .sort(([, a], [, b]) => a.lastActive - b.lastActive);
}

function createTargetHandler({ token, ensureView, getView, changed, handleAutomation }) {
  return async (req, res) => {
    res.setHeader('Content-Type', 'application/json; charset=utf-8');
    res.setHeader('Cache-Control', 'no-store');
    const reply = (status, body) => {
      res.statusCode = status;
      res.end(JSON.stringify(body));
    };
    // This endpoint is for local MCP / automation runtime clients, never browser-origin requests.
    if (req.headers.origin || req.headers.authorization !== `Bearer ${token}`) {
      reply(403, { error: 'browser target authorization required' });
      return;
    }
    try {
      const url = new URL(req.url || '/', 'http://127.0.0.1');
      if (url.pathname.startsWith('/automation/')) {
        if (req.method !== 'POST') return reply(405, { error: 'POST required' });
        if (typeof handleAutomation !== 'function') return reply(404, { error: 'automation bridge disabled' });
        const chunks = [];
        let total = 0;
        for await (const chunk of req) {
          total += chunk.length;
          if (total > 512 * 1024) return reply(413, { error: 'payload too large' });
          chunks.push(chunk);
        }
        let body = {};
        try {
          body = chunks.length ? JSON.parse(Buffer.concat(chunks).toString('utf8')) : {};
        } catch {
          return reply(400, { error: 'invalid json body' });
        }
        const out = await handleAutomation(url.pathname, body);
        return reply(out?.statusCode || 200, out?.body ?? out);
      }
      const sessionId = decodeURIComponent(url.pathname.replace(/^\/+/, ''));
      if (!sessionId) return reply(400, { error: 'session id required' });
      const identity = panelIdentity(sessionId, url.searchParams.get('member'), url.searchParams.get('label'));
      const leaseId = url.searchParams.get('lease');
      const ownerPid = Number(url.searchParams.get('pid'));
      if (!leaseId || !Number.isSafeInteger(ownerPid) || ownerPid <= 0) {
        return reply(400, { error: 'MCP lease and owner pid required' });
      }
      if (req.method === 'DELETE') {
        const entry = getView(identity.panelId, leaseId);
        if (entry?.leases.get(leaseId) === ownerPid) {
          entry.leases.delete(leaseId);
          changed();
        }
        return reply(200, { released: true });
      }
      if (req.method !== 'POST') return reply(405, { error: 'POST or DELETE required' });
      const autoOpen = url.searchParams.get('auto_open') === '1';
      const expectedAppId = sessionId.startsWith('workbench:') ? url.searchParams.get('app_id') : null;
      const entry = await ensureView(identity, {
        leaseId, ownerPid, autoOpen, ...(expectedAppId !== null && { expectedAppId }),
      });
      if (!entry) return reply(503, { error: 'browser sideview disabled' });
      changed();
      return reply(200, { ...identity, targetId: entry.targetId });
    } catch (error) {
      return reply(500, { error: String(error?.message || error) });
    }
  };
}

const cachedDevToolsTargetIds = new WeakMap();
const pendingDevToolsTargetLookups = new WeakMap();

function isLiveWebContents(contents) {
  return Boolean(contents && (typeof contents.isDestroyed !== 'function' || !contents.isDestroyed()));
}

function webContentsCanGoBack(contents) {
  if (!isLiveWebContents(contents)) return false;
  if (typeof contents.navigationHistory?.canGoBack === 'function') {
    return Boolean(contents.navigationHistory.canGoBack());
  }
  return typeof contents.canGoBack === 'function' ? Boolean(contents.canGoBack()) : false;
}

function webContentsCanGoForward(contents) {
  if (!isLiveWebContents(contents)) return false;
  if (typeof contents.navigationHistory?.canGoForward === 'function') {
    return Boolean(contents.navigationHistory.canGoForward());
  }
  return typeof contents.canGoForward === 'function' ? Boolean(contents.canGoForward()) : false;
}

function webContentsGoBack(contents) {
  if (!webContentsCanGoBack(contents)) return false;
  if (typeof contents.navigationHistory?.goBack === 'function') {
    contents.navigationHistory.goBack();
    return true;
  }
  if (typeof contents.goBack === 'function') {
    contents.goBack();
    return true;
  }
  return false;
}

function webContentsGoForward(contents) {
  if (!webContentsCanGoForward(contents)) return false;
  if (typeof contents.navigationHistory?.goForward === 'function') {
    contents.navigationHistory.goForward();
    return true;
  }
  if (typeof contents.goForward === 'function') {
    contents.goForward();
    return true;
  }
  return false;
}

function getCachedDevToolsTargetId(contents) {
  if (!isLiveWebContents(contents)) return null;
  if (typeof contents.getOrCreateDevToolsTargetId === 'function') {
    const id = contents.getOrCreateDevToolsTargetId();
    return id ? String(id) : null;
  }
  return cachedDevToolsTargetIds.get(contents) || null;
}

async function resolveDevToolsTargetId(contents) {
  const existing = getCachedDevToolsTargetId(contents);
  if (existing) return existing;
  if (!isLiveWebContents(contents)) return null;
  const dbg = contents.debugger;
  if (!dbg || typeof dbg.attach !== 'function' || typeof dbg.sendCommand !== 'function') {
    return null;
  }
  const inflight = pendingDevToolsTargetLookups.get(contents);
  if (inflight) return inflight;

  const lookup = (async () => {
    let attachedByUs = false;
    try {
      const alreadyAttached = typeof dbg.isAttached === 'function' ? dbg.isAttached() : false;
      if (!alreadyAttached) {
        dbg.attach('1.3');
        attachedByUs = true;
      }
      const result = await dbg.sendCommand('Target.getTargetInfo');
      const targetId = result?.targetInfo?.targetId ? String(result.targetInfo.targetId) : null;
      if (targetId) cachedDevToolsTargetIds.set(contents, targetId);
      return targetId;
    } catch {
      return null;
    } finally {
      if (attachedByUs && isLiveWebContents(contents) && typeof dbg.detach === 'function') {
        try {
          if (typeof dbg.isAttached !== 'function' || dbg.isAttached()) dbg.detach();
        } catch {
          // Ignore detach races on teardown.
        }
      }
      pendingDevToolsTargetLookups.delete(contents);
    }
  })();

  pendingDevToolsTargetLookups.set(contents, lookup);
  return lookup;
}

module.exports = {
  SHARED_BROWSER_PARTITION,
  panelIdentity,
  hasLiveLease,
  evictionCandidates,
  createTargetHandler,
  webContentsCanGoBack,
  webContentsCanGoForward,
  webContentsGoBack,
  webContentsGoForward,
  getCachedDevToolsTargetId,
  resolveDevToolsTargetId,
};
