'use strict';

const { listFrames, currentScan, withAction, issueReceipt } = require('./scan.cjs');
const { captureLanding, expectedFrom } = require('./verify.cjs');
const { collectNavCandidates } = require('./scan_dom.cjs');
const {
  hasSecretQueryKey, installWriteGuard, isFrameworkMetaApi, isOperationLabel, isUrlAllowed, isWriteRequest,
} = require('./safety.cjs');

const POLL_INTERVAL_MS = 250;
const EFFECT_DEADLINE_MS = 6000;
const COLD_BOOT_DEADLINE_MS = 9500;
const LIST_API_EXTRA_WAIT_MS = 5500;
const SPA_COLD_BOOT_WAIT_MS = 5500;
const SSR_TABLE_SETTLE_MS = 700;
const ACTION_TIMEOUT_MS = 3500;

const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

function actionFailureDetail(error) {
  const message = String(error?.message || '');
  if (/intercepts pointer events/i.test(message)) return 'intercepted';
  if (/not stable/i.test(message)) return 'unstable';
  if (/not visible/i.test(message)) return 'not_visible';
  if (/not attached|detached/i.test(message)) return 'detached';
  if (/outside of the viewport/i.test(message)) return 'outside_viewport';
  if (error?.name === 'TimeoutError') return 'timeout';
  return 'action_failed';
}

// ---- in-page helpers (serialized by Playwright; keep self-contained) ----

async function lookupCandidate(frame, check) {
  try {
    return await frame.evaluate(collectNavCandidates, { check });
  } catch {
    return { status: 'stale' };
  }
}

function elementOf({ generation, id }) {
  const registry = window[Symbol.for('workpal.nav.registry')];
  if (!registry || registry.generation !== generation) return null;
  const item = registry.items.get(id);
  return item && item.el && item.el.isConnected ? item.el : null;
}

function scrollOffsets(element) {
  const offsets = [window.scrollX, window.scrollY, window.visualViewport?.offsetLeft, window.visualViewport?.offsetTop];
  for (let node = element; node; node = node.parentElement || node.getRootNode()?.host) {
    offsets.push(node.scrollLeft, node.scrollTop);
  }
  return offsets;
}

async function trialInput(element, via, inFrame) {
  const previous = await element.evaluate(scrollOffsets);
  await element[via]({ trial: true, timeout: ACTION_TIMEOUT_MS });
  const current = await element.evaluate(scrollOffsets);
  // A static trial already passed Playwright's stability check. Wait for queued scroll
  // handlers only when an offset moved or an enclosing frame could have scrolled.
  if (!inFrame && previous.length === current.length && current.every((value, i) => value === previous[i])) {
    return true;
  }
  return element.evaluate(() => new Promise(resolve => {
    const timer = setTimeout(() => resolve(false), 500);
    requestAnimationFrame(() => {
      clearTimeout(timer);
      resolve(true);
    });
  }));
}

function stateOf({ generation, id }) {
  const registry = window[Symbol.for('workpal.nav.registry')];
  if (!registry || registry.generation !== generation) return { alive: false };
  const item = registry.items.get(id);
  if (!item) return { alive: true, sig: '', childrenVisible: 0, visibleItems: 0, visibleIds: [], heading: '', domSize: 0 };
  const isVisibleNode = el => {
    if (!el || !el.isConnected) return false;
    const rect = el.getBoundingClientRect();
    if (!rect || rect.width < 8 || rect.height < 8 || rect.right <= 0) return false;
    const style = getComputedStyle(el);
    if (style.visibility === 'hidden' || style.display === 'none' || Number(style.opacity) === 0) return false;
    let anc = el.parentElement;
    for (let d = 0; anc && d < 6 && anc !== document.body; d += 1, anc = anc.parentElement) {
      const aStyle = getComputedStyle(anc);
      if (aStyle.display === 'none' || aStyle.visibility === 'hidden' || Number(aStyle.opacity) === 0) return false;
      const ov = `${aStyle.overflow || ''} ${aStyle.overflowY || ''} ${aStyle.overflowX || ''}`;
      if (/(?:hidden|clip)/i.test(ov)) {
        const aRect = anc.getBoundingClientRect();
        if (aRect.height < 8 || aRect.width < 8) return false;
      }
    }
    return true;
  };
  const parts = [];
  let cursor = item.el;
  for (let i = 0; i < 5 && cursor && cursor !== document.body; i += 1, cursor = cursor.parentElement) {
    parts.push(`${cursor.getAttribute('aria-expanded') || ''}|${cursor.getAttribute('class') || ''}`);
  }
  let childrenVisible = 0;
  let visibleItems = 0;
  const visibleIds = [];
  for (const [otherId, other] of registry.items) {
    const visible = isVisibleNode(other.el);
    if (visible) {
      visibleItems += 1;
      visibleIds.push(otherId);
    }
    if (other.parentId === id && visible) childrenVisible += 1;
  }
  const headingParts = [];
  for (const h of document.querySelectorAll('h1, h2, .breadcrumb, .el-breadcrumb, .ant-breadcrumb')) {
    if (!isVisibleNode(h)) continue;
    const txt = String(h.innerText || h.textContent || '').replace(/\s+/g, ' ').trim();
    if (txt) headingParts.push(txt);
    if (headingParts.length >= 6) break;
  }
  const heading = headingParts.join(' | ').slice(0, 300);
  return {
    alive: true, sig: parts.join('>'), childrenVisible, visibleItems, visibleIds, heading,
    domSize: document.getElementsByTagName('*').length,
  };
}

// ---- host-side logic ----

function frameUrls(page, allowedOrigins) {
  return listFrames(page, allowedOrigins).map(({ frameId, url }) => `${frameId}=${url}`).join('\n');
}

function anyOutOfScope(page, allowedOrigins) {
  const urls = [String(page.url?.() || '')];
  for (const frame of (typeof page.frames === 'function' ? page.frames() : [])) {
    const url = String(frame.url?.() || '');
    if (url && url !== 'about:blank' && url !== 'about:srcdoc') urls.push(url);
  }
  return urls.find(url => !isUrlAllowed(url, allowedOrigins)) || null;
}

async function safeState(frame, args) {
  try {
    return await frame.evaluate(stateOf, args);
  } catch {
    return { alive: false };
  }
}

async function hasRenderedDataTable(page, allowedOrigins, listFramesFn) {
  const frames = (listFramesFn || listFrames)(page, allowedOrigins);
  for (const { frame } of frames) {
    try {
      const found = await frame.evaluate(() => {
        for (const table of document.querySelectorAll('table')) {
          const rect = table.getBoundingClientRect();
          if (!rect || rect.width < 40 || rect.height < 20) continue;
          if (table.querySelector('tbody tr')) return true;
          if (table.querySelectorAll('tr').length >= 2) return true;
        }
        return false;
      });
      if (found) return true;
    } catch { /* frame may be navigating */ }
  }
  return false;
}

async function waitForLoad(page, changedFrames = []) {
  try { await page.waitForLoadState('domcontentloaded', { timeout: 3500 }); } catch { /* best effort */ }
  try { await page.waitForLoadState('load', { timeout: 2500 }); } catch { /* best effort */ }
  for (const frame of changedFrames) {
    if (typeof frame?.waitForLoadState === 'function') {
      try { await frame.waitForLoadState('domcontentloaded', { timeout: 2500 }); } catch { /* best effort */ }
    }
  }
}

function targetFrame(page, frames, entry, info) {
  const name = info.target.trim();
  if (['_blank', '_new', '_top'].includes(name.toLowerCase())) return page.mainFrame();
  if (name.toLowerCase() === '_parent') return entry.frame.parentFrame() || entry.frame;
  if (!name || name.toLowerCase() === '_self') return entry.frame;
  return frames.find(f => f.frame.name() === name)?.frame;
}

async function gotoHref(page, frames, entry, info, allowedOrigins) {
  let url;
  try { url = new URL(info.href); } catch { return { error: 'LINK_REQUIRES_MANUAL_ACTION' }; }
  if (!isUrlAllowed(url.href, allowedOrigins)) return { error: 'WORKBENCH_PAGE_OUTSIDE_SCOPE' };
  if (hasSecretQueryKey(url.href)) return { error: 'LINK_REQUIRES_MANUAL_ACTION' };
  const frame = targetFrame(page, frames, entry, info);
  if (!frame) return { error: 'LINK_REQUIRES_MANUAL_ACTION' };
  try {
    const response = await frame.goto(url.href, { waitUntil: 'domcontentloaded', timeout: 10000 });
    if (response && !response.ok()) return { error: 'WORKBENCH_NAVIGATION_FAILED' };
  } catch (error) {
    return { error: error?.name === 'TimeoutError' ? 'NAVIGATION_TIMEOUT' : 'WORKBENCH_NAVIGATION_FAILED' };
  }
  return { ok: true };
}

function checkFailure(info) {
  if (info?.status === 'ok') return null;
  if (info?.status === 'unsafe') return 'UNSAFE_ACTION_TARGET';
  return 'STALE_SCAN';
}

/**
 * Perform ONE navigation step on a candidate from the latest scan.
 * `via`: click (default) | hover | goto. Decisions stay in the caller; this only
 * executes safely and reports observable effects.
 */
async function act(page, args, ctx) {
  const generation = args?.generation;
  const id = args?.candidate_id;
  if (!Number.isSafeInteger(generation) || typeof id !== 'string' || !id ||
      (args.via !== undefined && !['click', 'hover', 'goto'].includes(args.via))) {
    return { ok: false, error: 'INVALID_ARGS', dispatched: false };
  }
  return withAction(page, args, ctx, async (frames, candidate) => {
    const expected = expectedFrom(args.expected);
    if (args.expected !== undefined || ctx.requireBinding) {
      if (!expected || expected.labels.at(-1) !== candidate.label ||
          expected.href_path !== (candidate.href_path || '') || candidate.attempt_eligible === false) {
        return { ok: false, error: 'NAVIGATION_EXPECTED_MISMATCH', dispatched: false };
      }
    }
    const entry = frames.find(f => f.frameId === candidate.frame);
    const evidence = expected && {
      expected, source: entry.frame, candidateId: id, explicit: Boolean(candidate.target),
      target: targetFrame(page, frames, entry, candidate),
    };
    if (evidence) {
      try {
        evidence.before = await captureLanding(page, ctx, entry.frame, id, expected);
      } catch {
        return { ok: false, error: 'STALE_SCAN', dispatched: false };
      }
      if (!evidence.before.get(evidence.source)?.visible || !evidence.before.get(evidence.target)?.visible) {
        return { ok: false, error: 'STALE_SCAN', dispatched: false };
      }
    }
    const result = await performAction(page, args, ctx, frames, evidence);
    if (!evidence || !result.dispatched || result.unsafe_effect ||
        !(result.ok || ['NAVIGATION_NO_EFFECT', 'ACTION_FAILED', 'NOT_CLICKABLE'].includes(result.error))) return result;
    try {
      evidence.after = await captureLanding(page, ctx, entry.frame, id, expected);
      const actionId = issueReceipt(page, ctx, evidence);
      if (actionId) return { ...result, action_id: actionId };
    } catch {
      // The original input may have landed. Never repeat it to recover a missing receipt.
    }
    return { ok: false, error: 'NAVIGATION_RECEIPT_INVALID', dispatched: true };
  });
}

async function performAction(page, args, ctx, frames, evidence) {
  const { allowedOrigins } = ctx;
  const { generation, candidate_id: id } = args;
  let via = args.via || 'click';
  const beforeUrl = String(page.url?.() || '');
  if (!isUrlAllowed(beforeUrl, allowedOrigins)) return { ok: false, error: 'WORKBENCH_PAGE_OUTSIDE_SCOPE' };
  const entry = frames.find(f => f.frameId === id.split(':')[0]);
  const reject = error => ({ ok: false, error, dispatched: false });
  if (!entry || ctx.signal?.aborted) return reject(entry ? 'NAVIGATION_CANCELLED' : 'STALE_SCAN');
  const info = await lookupCandidate(entry.frame, { generation, id });
  if (evidence) evidence.href = info.href;
  const failure = checkFailure(info);
  if (failure) return reject(failure);
  if (isOperationLabel(info.label)) return reject('UNSAFE_ACTION_TARGET');
  if (info.baseTarget && !info.target) return reject('LINK_REQUIRES_MANUAL_ACTION');
  const targetName = info.target.trim();
  if (targetName && !/^_(?:self|top|parent|new|blank)$/i.test(targetName) &&
      frames.filter(f => f.frame.name?.() === targetName).length !== 1) {
    return reject('LINK_REQUIRES_MANUAL_ACTION');
  }
  if (info.href && /^https?:/i.test(info.href) &&
      (!isUrlAllowed(info.href, allowedOrigins) || hasSecretQueryKey(info.href) || isWriteRequest('POST', info.href))) {
    return reject('LINK_REQUIRES_MANUAL_ACTION');
  }
  if (info.href && !/^https?:/i.test(info.href) && !/^javascript:\s*(?:void\s*\(?\s*0\s*\)?)?\s*;?\s*$/i.test(info.href)) {
    return reject('LINK_REQUIRES_MANUAL_ACTION');
  }
  // D-02: a target=_blank anchor with a real HTTP(S) href cannot be followed by click
  // (new windows are not adopted), so open its href in the current page instead.
  const blankTarget = ['_blank', '_new'].includes(String(info.target || '').toLowerCase());
  const hasNavigableHref = Boolean(info.href && !/^\s*(?:javascript:|mailto:|tel:|#$)/i.test(info.href));
  if (via === 'click' && blankTarget && hasNavigableHref) via = 'goto';

  if (via === 'goto' && info.kind !== 'link') return reject('LINK_REQUIRES_MANUAL_ACTION');
  if (via !== 'goto' && !info.visible) return reject('STALE_SCAN');
  const navStartSeq = ctx.networkRing ? ctx.networkRing.getSeq() : 0;
  const navWriteSeq = ctx.networkRing
    ? (typeof ctx.networkRing.getWriteSeq === 'function' ? ctx.networkRing.getWriteSeq() : navStartSeq)
    : 0;
  if (evidence) evidence.writeSeq = navWriteSeq;
  const before = await safeState(entry.frame, { generation, id });
  const beforeFrameEntries = (ctx.listFrames || listFrames)(page, allowedOrigins);
  const beforeFrameUrlMap = new Map(beforeFrameEntries.map(f => [f.frameId, f.url]));
  const beforeFrames = beforeFrameEntries.map(({ frameId, url }) => `${frameId}=${url}`).join('\n');
  const guard = await installWriteGuard(page.context(), page, allowedOrigins);
  const dialogs = [];
  const newPages = [];
  const onDialog = dialog => { dialogs.push(dialog.type()); void dialog.dismiss().catch(() => {}); };
  const onPage = opened => {
    const check = typeof opened?.opener === 'function'
      ? opened.opener().catch(() => null)
      : Promise.resolve(page);
    void check.then(op => {
      if (!op || op === page) newPages.push(opened);
    });
  };
  page.on('dialog', onDialog);
  page.context().on('page', onPage);

  let docReplaced = false;
  let actionError = null;
  let actionReason = '';
  let dispatched = false;
  let handle;
  try {
    if (!guard.active) return reject('NAVIGATION_GUARD_UNAVAILABLE');
    try {
      handle = await entry.frame.evaluateHandle(elementOf, { generation, id });
      const element = handle.asElement();
      if (!element) return stopBeforeDispatch('STALE_SCAN');
      if (via !== 'goto') {
        // Trial can scroll and run site handlers. A timeout is not proof the target is unchanged.
        try {
          const settled = await trialInput(element, via, entry.frame !== page.mainFrame());
          if (!settled) {
            actionReason = 'render_timeout';
            return stopBeforeDispatch('STALE_SCAN');
          }
        } catch (error) {
          const check = await lookupCandidate(entry.frame, { generation, id, element });
          if (checkFailure(check)) return stopBeforeDispatch('STALE_SCAN');
          throw error;
        }
      }
      const checked = await lookupCandidate(entry.frame, { generation, id, element, hit: true });
      const changed = checkFailure(checked);
      if (changed || !currentScan(page, ctx, generation, id)) return stopBeforeDispatch(changed || 'STALE_SCAN');
      if (ctx.signal?.aborted || dialogs.length || newPages.length || guard.blocked.length || guard.outOfScope.length) {
        return finish(null);
      }
      if (via === 'goto') {
        dispatched = true;
        const gone = await gotoHref(page, frames, entry, checked, allowedOrigins);
        if (gone.error) actionError = gone.error;
      } else {
        // Once native input is attempted, a timeout/detach is ambiguous. Never send a second action.
        dispatched = true;
        await element[via]({ timeout: ACTION_TIMEOUT_MS });
      }
    } catch (error) {
      actionError = error?.name === 'TimeoutError' ? 'NOT_CLICKABLE' : 'ACTION_FAILED';
      actionReason = actionFailureDetail(error);
    }

    if (!actionError) {
      const expectListApi = args?.expect_list_api === true;
      const pollStarted = Date.now();
      let deadline = pollStarted + (expectListApi && via === 'goto' ? COLD_BOOT_DEADLINE_MS : EFFECT_DEADLINE_MS);
      const maxHardDeadline = pollStarted + COLD_BOOT_DEADLINE_MS;
      let effect = null;
      let listApiDeadline = 0;
      let settledSince = 0;
      let loadedOnce = false;
      while (Date.now() < deadline && !ctx.signal?.aborted) {
        await sleep(POLL_INTERVAL_MS);
        if (ctx.signal?.aborted || anyOutOfScope(page, allowedOrigins) || guard.outOfScope.length || newPages.length || dialogs.length) break;
        const now = await safeState(entry.frame, { generation, id });
        const registryGone = !now.alive;
        if (registryGone) docReplaced = true;
        const nowFrameEntries = (ctx.listFrames || listFrames)(page, allowedOrigins);
        const nowFramesStr = nowFrameEntries.map(({ frameId, url }) => `${frameId}=${url}`).join('\n');
        const changedChildFrames = nowFrameEntries
          .filter(f => f.frameId !== 'main' && beforeFrameUrlMap.get(f.frameId) !== f.url)
          .map(f => f.frame);
        const allNewApis = ctx.networkRing ? ctx.networkRing.listNewListApisSince(ctx.targetKey, navStartSeq) : [];
        const businessApis = allNewApis.filter(api => !isFrameworkMetaApi(api?.urlPath));
        const expandedChanged = now.alive && before.alive && now.sig !== before.sig;
        const childrenVisible = now.alive && (now.childrenVisible || 0) > (before.childrenVisible || 0);
        const beforeVisible = new Set(Array.isArray(before.visibleIds) ? before.visibleIds : []);
        const newlyVisible = Array.isArray(now.visibleIds)
          ? now.visibleIds.filter(itemId => !beforeVisible.has(itemId)).length : 0;
        const isLeafExpectingList = expectListApi && args?.kind_hint !== 'toggle';
        const current = {
          url_changed: nowFramesStr !== beforeFrames,
          doc_replaced: docReplaced,
          // For leaf navigation expecting a list API (e.g. ElementUI menu item), toggling `.is-active`
          // alone without any route/heading/API change must NOT be treated as a completed navigation.
          expanded_changed: !isLeafExpectingList && expandedChanged,
          children_visible: !isLeafExpectingList && childrenVisible,
          // Hover popups or teleported menus can add newly visible items outside the owned subtree.
          visible_items_increased: args?.kind_hint === 'toggle' && now.alive && before.alive && newlyVisible > 0,
          heading_changed: now.alive && before.alive && now.heading !== before.heading,
          // AJAX-loaded subtrees only add DOM nodes; counted for expand-type steps only.
          dom_changed: args?.kind_hint === 'toggle' && now.alive && before.alive
            && Math.abs((now.domSize || 0) - (before.domSize || 0)) >= 2,
          new_list_api_count: businessApis.length,
        };
        const happened = Object.entries(current).some(([key, value]) => (key === 'new_list_api_count' ? value > 0 : value));
        if (!happened) continue;
        effect = current;
        if ((current.doc_replaced || current.url_changed) && !loadedOnce) {
          await waitForLoad(page, changedChildFrames);
          loadedOnce = true;
        }
        if (expectListApi && !businessApis.length) {
          const isHardNav = current.doc_replaced || via === 'goto' || changedChildFrames.length > 0;
          if (!listApiDeadline) {
            settledSince = Date.now();
            const extraWait = isHardNav ? SPA_COLD_BOOT_WAIT_MS : LIST_API_EXTRA_WAIT_MS;
            // Extend deadline up to maxHardDeadline for both hard loads and SPA async route chunks.
            deadline = Math.min(maxHardDeadline, Math.max(deadline, settledSince + extraWait));
            listApiDeadline = Math.min(deadline, settledSince + extraWait);
          }
          // SSR pages (e.g. JSP tables, including inside same-origin frames) already have rendered data rows right after load.
          if (isHardNav && Date.now() - settledSince >= SSR_TABLE_SETTLE_MS
              && await hasRenderedDataTable(page, allowedOrigins, ctx.listFrames)) {
            break;
          }
          if (Date.now() < listApiDeadline) continue;
        } else {
          await sleep(current.doc_replaced ? 350 : 500);
        }
        break;
      }
      if (ctx.signal?.aborted) return finish(null);
      if (effect) return finish(effect);
    }
    return finish(null);
  } finally {
    if (handle) await handle.dispose().catch(() => {});
    page.off('dialog', onDialog);
    page.context().off('page', onPage);
    await guard.stop();
  }

  function stopBeforeDispatch(error) {
    actionError = error;
    return finish(null);
  }

  function finish(effect) {
    const finalUrl = String(page.url?.() || '');
    const outside = anyOutOfScope(page, allowedOrigins);
    if (outside || guard.outOfScope.length) {
      return { ok: false, error: 'OUT_OF_SCOPE_NAVIGATION', unsafe_effect: true, url: finalUrl, nav_start_seq: navStartSeq };
    }
    const ringWrites = ctx.networkRing ? ctx.networkRing.listWriteRequestsSince(ctx.targetKey, navWriteSeq) : [];
    const blockedCount = guard.blocked.length;
    if (ringWrites.length > (guard.active ? blockedCount : 0)) {
      return {
        ok: false, error: 'UNSAFE_WRITE_REQUEST_DETECTED', unsafe_effect: true, url: finalUrl, nav_start_seq: navStartSeq,
        methods: [...new Set(ringWrites.map(item => item.method))],
      };
    }
    if (guard.blocked.length) {
      // Nothing left the browser, so there is no side effect to reconcile.
      return {
        ok: false, error: 'UNSAFE_WRITE_BLOCKED', unsafe_effect: false, url: finalUrl, nav_start_seq: navStartSeq,
        blocked: guard.blocked.slice(0, 4),
      };
    }
    if (dialogs.length) return { ok: false, error: 'UNSAFE_DIALOG', dispatched, url: finalUrl, nav_start_seq: navStartSeq, dialogs: dialogs.slice(0, 2) };
    if (newPages.length) return { ok: false, error: 'NEW_PAGE_OPENED', dispatched, url: finalUrl, nav_start_seq: navStartSeq };
    if (ctx.signal?.aborted) return { ok: false, error: 'NAVIGATION_CANCELLED', dispatched, url: finalUrl, nav_start_seq: navStartSeq };
    if (actionError) {
      return {
        ok: false, error: actionError, dispatched, url: finalUrl, nav_start_seq: navStartSeq,
        ...(actionReason ? { reason: actionReason } : {}),
      };
    }
    if (!effect) return { ok: false, error: 'NAVIGATION_NO_EFFECT', dispatched, url: finalUrl, nav_start_seq: navStartSeq };
    return {
      ok: true,
      via,
      url: finalUrl,
      nav_start_seq: navStartSeq,
      effect,
      dispatched,
      new_apis: ctx.networkRing ? ctx.networkRing.listNewListApisSince(ctx.targetKey, navStartSeq) : [],
    };
  }
}

module.exports = { act };
