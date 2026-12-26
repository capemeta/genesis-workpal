'use strict';

// Viewport-only screenshot for the visual fallback strategy (design S4).
// No full-page capture; password-like inputs are masked across same-origin frames.

const { isUrlAllowed } = require('./safety.cjs');

const MAX_SHOT_BYTES = 4 * 1024 * 1024;
const MAX_CLIP_SIDE = 4096;
const MASK_SELECTOR = 'input[type=password], input[autocomplete*="password"], '
  + 'input[autocomplete*="one-time-code"], input[autocomplete*="cc-csc"]';

function clipOf(raw) {
  if (raw === undefined || raw === null) return null;
  if (typeof raw !== 'object') return undefined;
  const clip = { x: Number(raw.x), y: Number(raw.y), width: Number(raw.width), height: Number(raw.height) };
  const valid = Object.values(clip).every(v => Number.isFinite(v))
    && clip.x >= 0 && clip.y >= 0
    && clip.width >= 1 && clip.height >= 1
    && clip.width <= MAX_CLIP_SIDE && clip.height <= MAX_CLIP_SIDE;
  return valid ? clip : undefined;
}

async function shot(page, args, ctx) {
  const allowedOrigins = ctx.allowedOrigins;
  const mainUrl = String(page.url?.() || '');
  if (!isUrlAllowed(mainUrl, allowedOrigins)) return { ok: false, error: 'WORKBENCH_PAGE_OUTSIDE_SCOPE' };
  const frames = typeof page.frames === 'function' ? page.frames() : [];
  for (const frame of frames) {
    const url = String(frame.url?.() || '');
    if (url && url !== 'about:blank' && url !== 'about:srcdoc' && !isUrlAllowed(url, allowedOrigins)) {
      return { ok: false, error: 'WORKBENCH_PAGE_OUTSIDE_SCOPE' };
    }
  }
  const clip = clipOf(args?.clip);
  if (clip === undefined) return { ok: false, error: 'INVALID_CLIP' };
  try {
    let vp = typeof page.viewportSize === 'function' ? page.viewportSize() : null;
    if (!vp && typeof page.evaluate === 'function') {
      vp = await page.evaluate(() => ({
        width: window.innerWidth || document.documentElement.clientWidth || 1280,
        height: window.innerHeight || document.documentElement.clientHeight || 800,
      })).catch(() => null);
    }
    const viewport = vp && Number.isFinite(vp.width) && Number.isFinite(vp.height)
      ? { width: Math.round(vp.width), height: Math.round(vp.height) }
      : { width: 1280, height: 800 };
    const mask = frames.map(frame => frame.locator(MASK_SELECTOR));
    const buf = await page.screenshot({
      type: 'jpeg', quality: 75, scale: 'css', mask, maskColor: '#333333', ...(clip ? { clip } : {}),
    });
    if (!buf || buf.length > MAX_SHOT_BYTES) return { ok: false, error: 'SHOT_TOO_LARGE' };
    if (String(page.url?.() || '') !== mainUrl) return { ok: false, error: 'WORKBENCH_PAGE_CHANGED' };
    return {
      ok: true,
      data_url: `data:image/jpeg;base64,${buf.toString('base64')}`,
      viewport,
      clip: clip || { x: 0, y: 0, width: viewport.width, height: viewport.height },
    };
  } catch {
    return { ok: false, error: 'SHOT_FAILED' };
  }
}

module.exports = { shot };
