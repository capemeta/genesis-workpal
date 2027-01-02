'use strict';

/**
 * Shared read-only element evidence observation and host-side disambiguation rules (Group B / B-1).
 *
 * Design boundary (Section 6.1):
 * - `observeElementEvidenceDom` is strictly self-contained (zero module-scope closure references)
 *   so it works identically via Playwright `frame.evaluate(observeElementEvidenceDom, req)` and
 *   Electron `executeJavaScript('(' + observeElementEvidenceDom.toString() + ')(...)')`.
 * - Host-side pure helpers (`classifyCandidateSet`, `intersectStrategyResults`, `classifyHitOutcome`,
 *   `sanitizeCandidateForModel`, `extractSafeJsActionHint`) handle disambiguation without touching DOM.
 */

function observeElementEvidenceDom(request) {
  const req = request && typeof request === 'object' ? request : {};
  const purpose = String(req.purpose || 'general');
  const frameId = String(req.frameId || 'main');
  const allowedFrames = Array.isArray(req.allowedFrameIds) ? req.allowedFrameIds.map(String) : null;
  if (allowedFrames && !allowedFrames.includes(frameId)) {
    return { ok: false, status: 'unauthorized_frame', frameId, candidates: [], excluded: [], alerts: [] };
  }
  if (req.expectedOrigin) {
    try {
      if (String(location.origin || '').toLowerCase() !== String(req.expectedOrigin).toLowerCase()) {
        return { ok: false, status: 'origin_mismatch', frameId, candidates: [], excluded: [], alerts: [] };
      }
    } catch {
      return { ok: false, status: 'origin_mismatch', frameId, candidates: [], excluded: [], alerts: [] };
    }
  }
  if (req.expectedGeneration !== undefined && req.generation !== undefined && req.expectedGeneration !== req.generation) {
    return { ok: false, status: 'stale_generation', frameId, candidates: [], excluded: [], alerts: [] };
  }

  const scanLimit = Number.isInteger(req.scanLimit) && req.scanLimit > 0 ? req.scanLimit : 3000;
  const outputLimit = Number.isInteger(req.outputLimit) && req.outputLimit > 0 ? req.outputLimit : 80;
  const includeOpenShadow = Boolean(req.includeOpenShadow);
  const generation = req.generation ?? 0;

  const collapseWs = (s) => String(s || '').replace(/[\s\u0085]+/gu, ' ').trim();
  const stripPua = (s) => collapseWs(String(s || '').replace(/[\uE000-\uF8FF]+/gu, ' '));
  const maskDigits = (s) => String(s || '').replace(/\d{7,}/g, (m) => `${m.slice(0, 2)}***${m.slice(-2)}`);
  const escapeDisplay = (s) =>
    maskDigits(String(s || ''))
      .replace(/[\r\n\u0085\u2028\u2029]+/gu, ' ')
      .replace(/\s+/g, ' ')
      .trim()
      .slice(0, 120);
  const hasForgedRef = (s) => /(?:^|[\s\r\n\u0085\u2028\u2029\[])ref\s*=/iu.test(String(s || ''));
  const extractJsHint = (href) => {
    const raw = String(href || '').trim();
    if (!/^javascript:/i.test(raw)) return '';
    let payload = raw.slice('javascript:'.length).trim().replace(/;+$/, '').trim();
    if (/^void\s*\(/i.test(payload) && payload.endsWith(')')) {
      payload = payload.replace(/^void\s*\(/i, '').slice(0, -1).trim();
    }
    if (!payload || /^(?:0|null|undefined|false|true)$/i.test(payload)) return '';
    const m = payload.match(/^([A-Za-z_$][A-Za-z0-9_$.]{0,47})\s*\(/);
    return m ? m[1] : '';
  };

  const inferRole = (el) => {
    const explicit = String(el.getAttribute?.('role') || '').trim().toLowerCase().split(/\s+/)[0];
    if (explicit) return { role: explicit, source: 'aria' };
    const tag = String(el.tagName || '').toUpperCase();
    const map = {
      NAV: 'navigation', FORM: 'form', TABLE: 'table', A: 'link', BUTTON: 'button',
      TEXTAREA: 'textbox', SELECT: 'combobox',
      INPUT: ['submit', 'button', 'image'].includes(el.type) ? 'button'
        : ['checkbox', 'radio'].includes(el.type) ? el.type : 'textbox',
    };
    return { role: map[tag] || '', source: map[tag] ? 'dom_inferred' : 'none' };
  };

  const effectiveZIndex = (el) => {
    let cur = el;
    let best = 0;
    for (let d = 0; cur && cur !== document.documentElement && d < 10; d++, cur = cur.parentElement) {
      try {
        const z = parseInt(getComputedStyle(cur).zIndex, 10);
        if (Number.isFinite(z) && z > best) best = z;
      } catch {}
    }
    return best;
  };

  const getTopActiveModal = () => {
    const modalSel = '.el-dialog__wrapper,.ant-modal-wrap,.el-drawer__wrapper,.ant-drawer-open,dialog[open],[role="dialog"][aria-modal="true"],[aria-modal="true"]';
    let nodes = [];
    try { nodes = [...document.querySelectorAll(modalSel)]; } catch { return null; }
    let best = null;
    let bestZ = -1;
    for (const m of nodes) {
      if (!(m instanceof Element) || !m.isConnected) continue;
      if (m.id === '__workpalExecutionMaskRoot' || m.id === '__workpalHealOverlay') continue;
      try {
        const st = getComputedStyle(m);
        if (st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') continue;
        const r = m.getBoundingClientRect();
        if (r.width <= 0 && r.height <= 0) continue;
      } catch {}
      const z = effectiveZIndex(m);
      if (z >= bestZ) {
        bestZ = z;
        best = { root: m.querySelector?.('.el-dialog,.ant-modal,.el-drawer,.ant-drawer-content') || m, wrapper: m, zIndex: z };
      }
    }
    return best;
  };
  const activeModal = getTopActiveModal();

  const isHiddenTree = (el) => {
    let cur = el;
    for (let d = 0; cur && cur !== document.documentElement && d < 16; d++) {
      if (cur.hidden === true) return true;
      if (cur.getAttribute?.('aria-hidden') === 'true') return true;
      if (cur.classList && (
        cur.classList.contains('el-table__fixed') || cur.classList.contains('el-table__fixed-right') ||
        cur.classList.contains('ant-table-fixed-left') || cur.classList.contains('ant-table-fixed-right')
      )) return true;
      try {
        const st = getComputedStyle(cur);
        if (st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') return true;
      } catch {}
      cur = cur.parentElement || cur.getRootNode?.()?.host || null;
    }
    return false;
  };

  const isDisabledTree = (el) => {
    try {
      if (el.matches?.(':disabled')) return true;
    } catch {}
    let cur = el;
    for (let d = 0; cur && cur !== document.documentElement && d < 14; d++) {
      if (cur.disabled === true) return true;
      if (cur.getAttribute?.('aria-disabled') === 'true') return true;
      if (cur.hasAttribute?.('inert')) return true;
      if (cur.classList && (cur.classList.contains('disabled') || cur.classList.contains('is-disabled'))) return true;
      cur = cur.parentElement || cur.getRootNode?.()?.host || null;
    }
    return false;
  };

  const getNameEvidence = (el) => {
    const labelledBy = el.getAttribute?.('aria-labelledby');
    if (labelledBy) {
      const rootNode = el.getRootNode?.() || document;
      const ids = labelledBy.trim().split(/\s+/).filter(Boolean);
      const parts = [];
      let valid = ids.length > 0;
      for (const id of ids) {
        const matches = rootNode.querySelectorAll ? rootNode.querySelectorAll('#' + CSS.escape(id)) : [];
        if (matches.length !== 1) { valid = false; break; }
        parts.push(matches[0].innerText || matches[0].textContent || '');
      }
      const txt = collapseWs(parts.join(' '));
      if (valid && txt) return { raw: parts.join(' '), match: stripPua(txt), source: 'aria_labelledby' };
    }
    const ariaLabel = el.getAttribute?.('aria-label');
    if (collapseWs(ariaLabel)) {
      return { raw: ariaLabel, match: stripPua(ariaLabel), source: 'aria_label' };
    }
    if (el.labels?.length === 1) {
      const lbl = el.labels[0].innerText || el.labels[0].textContent || '';
      if (collapseWs(lbl)) return { raw: lbl, match: stripPua(lbl), source: 'label' };
    }
    const rawVisible = typeof el.innerText === 'string' ? el.innerText : (el.textContent || '');
    if (stripPua(rawVisible)) {
      return { raw: rawVisible, match: stripPua(rawVisible), source: 'visible_text' };
    }
    const img = el.tagName === 'IMG' ? el : (el.querySelectorAll?.('img[alt]').length === 1 ? el.querySelector('img[alt]') : null);
    const alt = img?.getAttribute?.('alt') || '';
    if (collapseWs(alt)) return { raw: alt, match: stripPua(alt), source: 'img_alt' };
    const svgTitle = el.querySelector?.('svg title');
    if (svgTitle && collapseWs(svgTitle.textContent)) {
      return { raw: svgTitle.textContent, match: stripPua(svgTitle.textContent), source: 'svg_title' };
    }
    const titleAttr = el.getAttribute?.('title') || '';
    if (collapseWs(titleAttr)) return { raw: titleAttr, match: stripPua(titleAttr), source: 'title_attr' };
    const svgUse = el.querySelector?.('svg use');
    const useHref = svgUse?.getAttribute?.('href') || svgUse?.getAttribute?.('xlink:href') || '';
    if (useHref) {
      return { raw: useHref, match: '', source: 'svg_use_only', iconSymbol: String(useHref).replace(/^#/, '') };
    }
    if (el.querySelector?.('svg,img,i')) {
      return { raw: '', match: '', source: 'unlabeled_icon', iconOnly: true };
    }
    return { raw: rawVisible, match: stripPua(rawVisible), source: 'none' };
  };

  // Pure read-only fragment hit-test (Stagehand getClientRects mechanism, ZERO clicks).
  const probeHitTest = (el) => {
    const rootNode = el.getRootNode?.() || document;
    const labels = Array.from(el.labels || []);
    const reaches = (hit) => {
      if (!hit) return false;
      for (let n = hit; n;) {
        if (n === el) return true;
        n = n.parentNode || n.host || null;
      }
      return labels.some((l) => l === hit || l.contains(hit));
    };
    const bounds = el.getBoundingClientRect();
    if (!(bounds.width > 0 && bounds.height > 0)) {
      return { reachable: false, reason: 'zero_bounds', fragmentCount: 0, point: null };
    }
    // Compute visible clipping box from viewport and scrollable ancestors.
    let clipLeft = 0;
    let clipTop = 0;
    let clipRight = window.innerWidth || 1024;
    let clipBottom = window.innerHeight || 768;
    let anc = el.parentElement;
    for (let d = 0; anc && anc !== document.documentElement && d < 12; d++, anc = anc.parentElement) {
      try {
        const st = getComputedStyle(anc);
        if (/(?:auto|scroll|hidden|clip)/.test(`${st.overflowX} ${st.overflowY}`)) {
          const ar = anc.getBoundingClientRect();
          clipLeft = Math.max(clipLeft, ar.left);
          clipTop = Math.max(clipTop, ar.top);
          clipRight = Math.min(clipRight, ar.right);
          clipBottom = Math.min(clipBottom, ar.bottom);
        }
      } catch {}
    }

    const rawRects = typeof el.getClientRects === 'function' ? Array.from(el.getClientRects()) : [bounds];
    const validFragments = rawRects.filter((r) => r.width > 0 && r.height > 0);
    const fragments = validFragments.length ? validFragments : [bounds];
    const clippedFragments = [];
    for (const f of fragments) {
      const l = Math.max(f.left, clipLeft);
      const t = Math.max(f.top, clipTop);
      const r = Math.min(f.right, clipRight);
      const b = Math.min(f.bottom, clipBottom);
      if (r - l >= 1 && b - t >= 1) {
        clippedFragments.push({ left: l, top: t, width: r - l, height: b - t });
      }
    }
    const probeRects = clippedFragments.length ? clippedFragments : fragments;
    const offsets = [[0.5, 0.5], [0.25, 0.5], [0.75, 0.5], [0.5, 0.25], [0.5, 0.75]];
    let firstBlocker = null;
    if (typeof rootNode.elementFromPoint === 'function') {
      for (const rect of probeRects) {
        for (const [fx, fy] of offsets) {
          const x = rect.left + rect.width * fx;
          const y = rect.top + rect.height * fy;
          const hit = rootNode.elementFromPoint(x, y);
          if (reaches(hit)) {
            const hitIsIconChild = Boolean(hit && hit !== el && el.contains(hit) && hit.closest?.('svg,img,i,span'));
            return {
              reachable: true,
              reason: hitIsIconChild ? 'icon_child_reachable' : 'reachable',
              fragmentCount: fragments.length,
              point: { x: Math.round(x * 10) / 10, y: Math.round(y * 10) / 10 },
            };
          }
          if (!firstBlocker && hit) firstBlocker = hit;
        }
      }
    }
    return {
      reachable: false,
      reason: firstBlocker ? 'occluded' : 'offscreen_or_unreachable',
      blockerTag: firstBlocker?.tagName?.toLowerCase() || null,
      blockerId: firstBlocker?.id || null,
      fragmentCount: fragments.length,
      point: null,
    };
  };

  const detectRegion = (el) => {
    const hasMatch = (sel) => {
      try { return Boolean(el.closest?.(sel)); } catch { return false; }
    };
    if (hasMatch('.calendar,.el-picker-panel,.ant-picker-dropdown,.datepicker,[aria-label*="日历"],[aria-label*="calendar" i]')) {
      return 'calendar';
    }
    if (hasMatch('.carousel,.el-carousel,.ant-carousel,.swiper,[aria-roledescription="carousel"],[aria-label*="轮播"]')) {
      return 'carousel';
    }
    if (hasMatch('tbody tr, [role="row"]')) return 'table_row';
    if (hasMatch('.pagination,.pager,.el-pagination,.ant-pagination,[role="navigation"][aria-label*="页"],[data-for-table]')) {
      return 'pager';
    }
    if (hasMatch('form')) return 'form';
    if (hasMatch('nav,[role="navigation"],.sidebar,.el-menu,.ant-menu')) return 'nav';
    if (hasMatch('[role="dialog"],.el-dialog,.ant-modal,dialog[open]')) return 'modal';
    return 'main';
  };

  // Resolve scope root(s)
  let scopeRoot = document;
  if (req.scopeSelector) {
    let roots = [];
    try { roots = [...document.querySelectorAll(req.scopeSelector)]; } catch { roots = []; }
    if (roots.length === 0) {
      return { ok: false, status: 'scope_missing', frameId, candidates: [], excluded: [], alerts: [] };
    }
    if (roots.length > 1) {
      return { ok: false, status: 'scope_ambiguous', frameId, candidates: [], excluded: [], alerts: [] };
    }
    scopeRoot = roots[0];
  }

  // Collect elements across scopeRoot (and open Shadow DOMs when enabled) without touching closed roots.
  const interactiveSelector = 'a,button,input,textarea,select,[role="button"],[role="link"],[role="menuitem"],[role="tab"],[onclick],li[class*="next"],li[class*="prev"]';
  const clickableRootSelector = 'a,button,[role="button"],[role="link"],[role="menuitem"],[role="tab"],input,textarea,select,[onclick]';

  const collectedRoots = new Map(); // rootEl -> { inShadowRoot, shadowHostTag }
  let scannedCount = 0;
  let scanTruncated = false;

  const visitTree = (root, inShadowRoot, shadowHostTag) => {
    if (scanTruncated) return;
    let nodes = [];
    try { nodes = [...root.querySelectorAll(interactiveSelector)]; } catch { nodes = []; }
    for (const node of nodes) {
      scannedCount += 1;
      if (scannedCount > scanLimit) {
        scanTruncated = true;
        return;
      }
      if (!(node instanceof Element) || !node.isConnected) continue;
      if (node.id === '__workpalExecutionMaskRoot' || node.id === '__workpalHealOverlay') continue;
      // Merge nested span/svg/path/div inside an interactive root without crossing independent controls.
      let rootEl = node;
      try {
        const parentControl = node.parentElement?.closest?.(clickableRootSelector);
        if (parentControl && parentControl !== node && root.contains(parentControl)) {
          // Do not merge across distinct independent interactive tags.
          const isIndependent = /^(A|BUTTON|INPUT|SELECT|TEXTAREA)$/.test(node.tagName);
          if (!isIndependent) rootEl = parentControl;
        }
      } catch {}
      if (!collectedRoots.has(rootEl)) {
        collectedRoots.set(rootEl, { inShadowRoot, shadowHostTag });
      }
    }
    if (includeOpenShadow) {
      let all = [];
      try { all = [...root.querySelectorAll('*')]; } catch { all = []; }
      for (const host of all) {
        if (scanTruncated) return;
        if (host.shadowRoot && host.shadowRoot.mode === 'open') {
          visitTree(host.shadowRoot, true, host.tagName.toLowerCase());
        }
      }
    }
  };
  visitTree(scopeRoot, false, null);

  // Collect visible alerts / error messages in scope (preserved under B14 budget truncation).
  const alerts = [];
  try {
    const alertNodes = [...scopeRoot.querySelectorAll('[role="alert"],.el-form-item__error,.ant-form-item-explain-error,.error-message')];
    for (const a of alertNodes) {
      if (isHiddenTree(a)) continue;
      const txt = escapeDisplay(a.innerText || a.textContent || '');
      if (txt) alerts.push({ domId: a.id || null, text: txt, role: a.getAttribute('role') || 'alert' });
    }
  } catch {}

  const NEXT_EXACT = /^(?:下一页|下页|next|next\s+page)$/i;
  const PREV_RE = /(?:上一页|上页|prev|previous|上个月|上一张)/i;
  const LAST_RE = /(?:末页|尾页|最后一页|last\s*page|^last$)/i;
  const JUMP_RE = /(?:跳\s*(?:\d+|[一二三四五六七八九十两]+)\s*页|向前\s*(?:\d+|[一二三四五六七八九十两]+)|向后\s*(?:\d+|[一二三四五六七八九十两]+)|next\s+\d+\s+pages|jump)/i;

  const candidates = [];
  const excluded = [];
  let seq = 0;

  const expectedRowKey = typeof req.expectedRowKey === 'string' && req.expectedRowKey.trim()
    ? req.expectedRowKey.trim()
    : null;
  const keyColumnSelector = typeof req.keyColumnSelector === 'string' && req.keyColumnSelector.trim()
    ? req.keyColumnSelector.trim()
    : null;

  for (const [el, meta] of collectedRoots.entries()) {
    if (isHiddenTree(el)) continue;
    if (activeModal && !activeModal.wrapper.contains(el) && !activeModal.root.contains(el)) {
      excluded.push({ domId: el.id || null, tag: el.tagName.toLowerCase(), excludeReason: 'behind_modal' });
      continue;
    }

    if (expectedRowKey) {
      const hostRow = el.closest?.('tr,[role="row"],[data-row-key]');
      let liveKey = '';
      if (hostRow) {
        if (keyColumnSelector) {
          const kCell = hostRow.querySelector?.(keyColumnSelector);
          liveKey = collapseWs(kCell?.innerText || kCell?.textContent || '');
        } else {
          liveKey = collapseWs(hostRow.getAttribute?.('data-row-key') || '');
        }
      }
      if (!liveKey || liveKey !== expectedRowKey) {
        excluded.push({
          domId: el.id || null,
          tag: el.tagName.toLowerCase(),
          observedRowKey: liveKey || null,
          excludeReason: 'row_key_reused_mismatch',
        });
        continue;
      }
    }

    seq += 1;
    const region = detectRegion(el);
    const roleInfo = inferRole(el);
    const nameEv = getNameEvidence(el);
    const disabled = isDisabledTree(el);
    const hitTest = probeHitTest(el);
    const href = el.getAttribute?.('href') || '';
    const jsActionHint = extractJsHint(href);
    const rawText = String(nameEv.raw || '');
    const matchText = String(nameEv.match || '');
    const displayName = escapeDisplay(rawText || nameEv.iconSymbol || '');
    const forgedRefDetected = hasForgedRef(rawText);
    const iconOnly = Boolean(nameEv.iconOnly || nameEv.source === 'svg_use_only' || nameEv.source === 'svg_title' || nameEv.source === 'img_alt');

    // Priority tier for B14 summary budgeting: active form/selected/alert/icon preserved ahead of noise.
    const inActiveForm = Boolean(el.closest?.('form'));
    const hasSelectedState = Boolean(
      el.tagName === 'SELECT' || el.checked === true ||
      el.getAttribute?.('aria-selected') === 'true' || el.getAttribute?.('aria-current') === 'page'
    );
    const priority = inActiveForm ? 100 : (hasSelectedState ? 90 : (disabled ? 70 : (iconOnly ? 60 : 10)));

    const entry = {
      candidateId: `${frameId}:${seq}`,
      generation,
      frameId,
      domId: el.id || null,
      testId: el.getAttribute?.('data-testid') || null,
      tag: el.tagName.toLowerCase(),
      role: roleInfo.role,
      roleSource: roleInfo.source,
      region,
      rawText: rawText.slice(0, 120),
      matchText,
      displayName,
      nameSource: nameEv.source,
      iconOnly,
      jsActionHint,
      forgedRefDetected,
      disabled,
      inShadowRoot: meta.inShadowRoot,
      shadowHostTag: meta.shadowHostTag,
      fragmentCount: hitTest.fragmentCount,
      hitTest,
      priority,
    };

    if (purpose === 'pagination.next') {
      if (region === 'calendar') {
        excluded.push({ ...entry, excludeReason: 'calendar_region' });
        continue;
      }
      if (region === 'carousel') {
        excluded.push({ ...entry, excludeReason: 'carousel_region' });
        continue;
      }
      if (region === 'table_row') {
        excluded.push({ ...entry, excludeReason: 'table_row_action' });
        continue;
      }
      if (PREV_RE.test(matchText)) {
        excluded.push({ ...entry, excludeReason: 'direction_prev' });
        continue;
      }
      if (LAST_RE.test(matchText)) {
        excluded.push({ ...entry, excludeReason: 'direction_last' });
        continue;
      }
      if (JUMP_RE.test(matchText)) {
        excluded.push({ ...entry, excludeReason: 'direction_jump' });
        continue;
      }
      if (disabled) {
        excluded.push({ ...entry, excludeReason: 'disabled' });
        continue;
      }
      if (!hitTest.reachable) {
        excluded.push({ ...entry, excludeReason: hitTest.reason === 'occluded' ? 'occluded' : 'not_reachable' });
        continue;
      }
      const isNamedNext = NEXT_EXACT.test(matchText) || String(el.getAttribute?.('rel') || '').split(/\s+/).includes('next');
      if (!isNamedNext) {
        if (nameEv.source === 'unlabeled_icon' || nameEv.source === 'svg_use_only') {
          excluded.push({ ...entry, excludeReason: 'insufficient_evidence' });
        } else {
          excluded.push({ ...entry, excludeReason: 'name_mismatch' });
        }
        continue;
      }
    }

    candidates.push(entry);
  }

  let outputCandidates = candidates;
  let summaryTruncated = false;
  let omittedCount = 0;
  const truncatedRegions = [];
  if (candidates.length > outputLimit) {
    summaryTruncated = true;
    omittedCount = candidates.length - outputLimit;
    const prioritized = [...candidates].sort((a, b) => b.priority - a.priority);
    const kept = new Set(prioritized.slice(0, outputLimit));
    outputCandidates = candidates.filter((c) => kept.has(c));
    const omittedRegions = new Set(candidates.filter((c) => !kept.has(c)).map((c) => c.region));
    truncatedRegions.push(...omittedRegions);
  }

  return {
    ok: !scanTruncated,
    status: scanTruncated ? 'scan_incomplete' : 'ok',
    frameId,
    generation,
    purpose,
    scannedCount,
    scanLimit,
    scanTruncated,
    totalCandidates: candidates.length,
    outputLimit,
    summaryTruncated,
    omittedCount,
    truncatedRegions,
    candidates: outputCandidates,
    excluded,
    alerts,
  };
}

function classifyCandidateSet(observation) {
  if (!observation || observation.ok === false || observation.scanTruncated) {
    return {
      status: observation?.status || 'scan_incomplete',
      allowDirectExecute: false,
      selected: null,
      reason: observation?.scanTruncated ? 'SCAN_INCOMPLETE' : String(observation?.status || 'OBSERVATION_FAILED').toUpperCase(),
    };
  }
  const cands = Array.isArray(observation.candidates) ? observation.candidates : [];
  if (observation.summaryTruncated) {
    return {
      status: cands.length > 1 ? 'ambiguous' : 'truncated',
      allowDirectExecute: false,
      selected: null,
      reason: 'SUMMARY_TRUNCATED',
    };
  }
  if (cands.length === 0) {
    const hasBlocked = (observation.excluded || []).some((e) => e.excludeReason === 'disabled' || e.excludeReason === 'occluded');
    return {
      status: hasBlocked ? 'blocked' : 'not_found',
      allowDirectExecute: false,
      selected: null,
      reason: hasBlocked ? 'TARGET_BLOCKED' : 'TARGET_NOT_FOUND',
    };
  }
  if (cands.length === 1) {
    const only = cands[0];
    if (only.disabled || !only.hitTest?.reachable) {
      return { status: 'blocked', allowDirectExecute: false, selected: null, reason: 'TARGET_BLOCKED' };
    }
    return { status: 'unique', allowDirectExecute: true, selected: only, reason: 'UNIQUE_MATCH' };
  }
  return { status: 'ambiguous', allowDirectExecute: false, selected: null, reason: 'MULTIPLE_CANDIDATES' };
}

function testAttributes(el) {
  const testId = el.getAttribute('data-testid');
  const dataTest = el.getAttribute('data-test');
  for (const [value, limit] of [[testId, 80], [dataTest, 64]]) {
    if (value !== null && (!value || value.length > limit || value.replace(/\s+/g, ' ').trim() !== value ||
        /[\x00-\x1f\u202a-\u202e\u2066-\u2069]|:\/\/|@|\d{7,}|[a-f0-9]{20}|password|passcode|secret|credential|captcha|token|otp|验证码|密码|口令|密钥/i.test(value))) {
      return null;
    }
  }
  return { testId, dataTest };
}

function intersectStrategyResults(strategySets, { scanTruncated = false } = {}) {
  if (scanTruncated) {
    return { status: 'scan_incomplete', ids: [], reason: 'SCAN_INCOMPLETE' };
  }
  let current = null;
  let strongMatched = false;
  for (const entry of (Array.isArray(strategySets) ? strategySets : [])) {
    const ids = Array.isArray(entry?.ids) ? Array.from(new Set(entry.ids)) : [];
    if (!ids.length) continue;
    const isStrong = Boolean(entry.strong);
    if (current === null) {
      current = ids;
      strongMatched = isStrong;
      continue;
    }
    const allowed = new Set(current);
    const common = ids.filter((id) => allowed.has(id));
    if (!common.length) {
      if (isStrong && strongMatched) {
        return { status: 'conflict', ids: [], reason: 'STRONG_STRATEGY_CONFLICT' };
      }
      // Weak strategy disagreement does not switch objects away from an earlier set.
      continue;
    }
    current = common;
    if (isStrong) strongMatched = true;
  }
  if (!current || current.length === 0) {
    return { status: 'not_found', ids: [], reason: 'NOT_FOUND' };
  }
  if (current.length === 1) {
    return { status: 'unique', ids: current, reason: 'UNIQUE_INTERSECTION' };
  }
  return { status: 'ambiguous', ids: current, reason: 'MULTIPLE_CANDIDATES' };
}

function classifyHitOutcome({ dispatchMethod = 'native', trustedEventTarget = null, expectedTargetId = null, occludedReason = null, dispatched = false }) {
  if (occludedReason && !dispatched) {
    return {
      allowDispatch: false,
      dispatched: false,
      replaysAllowed: false,
      hitClass: 'occluded',
      reason: `OCCLUDED_${String(occludedReason).toUpperCase()}`,
      canInferNotDispatchedFromMissingTrustedEvent: false,
    };
  }
  if (dispatchMethod === 'synthetic_dom') {
    return {
      allowDispatch: true,
      dispatched: Boolean(dispatched),
      replaysAllowed: false,
      hitClass: 'synthetic_unobservable_landing',
      reason: 'SYNTHETIC_EVENT_DISPATCHED',
      canInferNotDispatchedFromMissingTrustedEvent: false,
    };
  }
  if (!dispatched) {
    return {
      allowDispatch: true,
      dispatched: false,
      replaysAllowed: true,
      hitClass: 'not_dispatched',
      reason: 'NOT_DISPATCHED',
      canInferNotDispatchedFromMissingTrustedEvent: false,
    };
  }
  if (!trustedEventTarget) {
    return {
      allowDispatch: true,
      dispatched: true,
      replaysAllowed: false,
      hitClass: 'unobservable',
      reason: 'TRUSTED_TARGET_UNOBSERVED',
      canInferNotDispatchedFromMissingTrustedEvent: false,
    };
  }
  if (trustedEventTarget === expectedTargetId) {
    return {
      allowDispatch: true,
      dispatched: true,
      replaysAllowed: false,
      hitClass: 'target_hit',
      reason: 'TARGET_HIT',
      canInferNotDispatchedFromMissingTrustedEvent: false,
    };
  }
  if (trustedEventTarget === '__outer_document__') {
    return {
      allowDispatch: true,
      dispatched: true,
      replaysAllowed: false,
      hitClass: 'outer_document',
      reason: 'OUTER_DOCUMENT_INTERCEPTED',
      canInferNotDispatchedFromMissingTrustedEvent: false,
    };
  }
  return {
    allowDispatch: true,
    dispatched: true,
    replaysAllowed: false,
    hitClass: 'same_document_other_element',
    reason: 'WRONG_ELEMENT_HIT',
    canInferNotDispatchedFromMissingTrustedEvent: false,
  };
}

function extractSafeJsActionHint(href) {
  const raw = String(href || '').trim();
  if (!/^javascript:/i.test(raw)) return '';
  let payload = raw.slice('javascript:'.length).trim().replace(/;+$/, '').trim();
  if (/^void\s*\(/i.test(payload) && payload.endsWith(')')) {
    payload = payload.replace(/^void\s*\(/i, '').slice(0, -1).trim();
  }
  if (!payload || /^(?:0|null|undefined|false|true)$/i.test(payload)) return '';
  const m = payload.match(/^([A-Za-z_$][A-Za-z0-9_$.]{0,47})\s*\(/);
  return m ? m[1] : '';
}

function sanitizeCandidateForModel(candidate) {
  const raw = String(candidate?.rawText || '');
  const match = String(candidate?.matchText || raw.replace(/[\uE000-\uF8FF]+/gu, ' ')).replace(/[\s\u0085]+/gu, ' ').trim();
  const forgedRefDetected = /(?:^|[\s\r\n\u0085\u2028\u2029\[])ref\s*=/iu.test(raw);
  const displayName = raw
    .replace(/\d{7,}/g, (m) => `${m.slice(0, 2)}***${m.slice(-2)}`)
    .replace(/[\uE000-\uF8FF]+/gu, '')
    .replace(/[\r\n\u0085\u2028\u2029]+/gu, ' ')
    .replace(/\s+/g, ' ')
    .trim()
    .slice(0, 120);
  return {
    candidateId: String(candidate?.candidateId || ''),
    role: String(candidate?.role || ''),
    displayName,
    matchText: match,
    jsActionHint: extractSafeJsActionHint(candidate?.href || ''),
    forgedRefDetected,
    rawBusinessTextPreserved: raw.length > 0,
  };
}

module.exports = {
  observeElementEvidenceDom,
  classifyCandidateSet,
  intersectStrategyResults,
  testAttributes,
  classifyHitOutcome,
  sanitizeCandidateForModel,
  extractSafeJsActionHint,
};
