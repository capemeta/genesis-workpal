'use strict';

const { createHash } = require('node:crypto');

// Only fixed classifications and a local comparison key leave the isolated world.
function inspectAuthentication(checkBusiness = true) {
  const visible = node => (typeof node.checkVisibility === 'function'
    ? node.checkVisibility({ opacityProperty: true, visibilityProperty: true })
    : getComputedStyle(node).visibility === 'visible' && Number(getComputedStyle(node).opacity) > 0)
    && node.getBoundingClientRect().width > 0 && node.getBoundingClientRect().height > 0;
  const present = selector => Array.from(document.querySelectorAll(selector)).some(visible);
  const loginRoute = /(?:^|[/#])(?:login|log-in|signin|sign-in|sso)(?:[/#?]|$)/i.test(location.pathname + location.hash);
  const signIn = Array.from(document.querySelectorAll('button,[role=button],input[type=submit]')).some(node =>
    visible(node) && /^(?:登录|登陆|立即登录|扫码登录|sign in|log in)$/i.test((node.innerText || node.value || '').trim()));
  const password = present('input[type=password]');
  const qr = present('img[alt*="扫码"],img[alt*="登录"],[data-login-qr],canvas[aria-label*="login" i]');
  const challenge = present('input[autocomplete="one-time-code"],[data-captcha],iframe[src*="captcha" i],input[name="captcha"]');
  if (challenge) return { state: 'verification' };
  if (loginRoute || (signIn && password) || qr) return { state: 'sign_in' };
  if (!checkBusiness) return { state: password ? 'sensitive' : 'clear' };
  if (password || document.readyState !== 'complete' || present('[aria-busy=true]')) return { state: 'not_ready' };
  const areas = Array.from(document.querySelectorAll('[data-account-id][data-org-id]')).filter(visible);
  const area = areas[0];
  if (areas.length !== 1 || !area.dataset.accountId?.trim() || !area.dataset.orgId?.trim()
      || !Array.from(area.querySelectorAll('table, [role=grid], [role=table], [data-business-region]')).some(visible)) {
    return { state: 'not_ready' };
  }
  return {
    state: 'ready',
    identity: [area.dataset.accountId, area.dataset.orgId],
    route: location.href,
  };
}

async function observe(contents) {
  const url = contents.getURL();
  const frame = contents.mainFrame;
  const result = await contents.executeJavaScriptInIsolatedWorld(1007, [{ code: '(' + inspectAuthentication + ')()' }]);
  if (contents.isDestroyed() || contents.getURL() !== url || contents.mainFrame !== frame || contents.isLoadingMainFrame()) {
    return { state: 'not_ready' };
  }
  if (result.state !== 'ready') return result;
  return {
    state: 'ready',
    identity: createHash('sha256').update(JSON.stringify(result.identity)).digest('hex'),
    route: createHash('sha256').update(result.route).digest('hex'),
  };
}

function interactionAvailability(entry, owner, clip) {
  const view = entry.view;
  const window = entry.embedded ? owner : entry.window;
  if (!window || window.isDestroyed() || !window.isVisible() || window.isMinimized()
      || !view || view.webContents.isDestroyed() || entry.sandbox || entry.automation || entry.recording || entry.picker) {
    return 'unavailable';
  }
  const parent = entry.embedded ? clip : window.contentView;
  if (!parent || !window.contentView.children.includes(entry.embedded ? parent : view)
      || !parent.children.includes(view)) return 'unavailable';
  if (!entry.visible || !view.getVisible() || !parent.getVisible()) return entry.embedded ? 'switchable' : 'unavailable';
  const bounds = (entry.embedded ? parent : view).getBounds();
  const client = window.getContentBounds();
  return bounds.width > 0 && bounds.height > 0 && bounds.x < client.width && bounds.y < client.height
    && bounds.x + bounds.width > 0 && bounds.y + bounds.height > 0 ? 'visible' : 'unavailable';
}

module.exports = { observe, interactionAvailability, inspectAuthentication };
