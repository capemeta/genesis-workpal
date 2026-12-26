'use strict';

// Safety kernel for the Workbench menu-navigation primitives (design D-08).
// Strategy-agnostic: every scan/act/verify call goes through these rules.

const WRITE_HTTP_METHODS = new Set(['DELETE', 'PUT', 'PATCH']);

// Tokens in a POST path that mean "this request writes". The path is split on
// non-alphanumerics and camelCase boundaries, so `/api/addressList` is not a write
// (tokens: address, list) while `/user/saveUser` and `/doDelete.do` are.
const WRITE_PATH_TOKENS = new Set([
  'save', 'delete', 'del', 'remove', 'update', 'submit', 'approve', 'insert',
  'create', 'add', 'edit', 'modify', 'upload', 'import', 'reject', 'audit', 'pay',
  'logout', 'signout', 'cancel', 'revoke', 'reset', 'destroy', 'disable', 'void',
  'refund', 'transfer', 'publish',
]);

// Hard write verbs that remain writes even if a read-like suffix appears elsewhere.
const HARD_WRITE_PATH_TOKENS = new Set([
  'save', 'delete', 'del', 'remove', 'update', 'submit', 'insert', 'modify',
  'logout', 'signout', 'revoke', 'reset', 'destroy', 'void', 'refund', 'transfer', 'publish',
]);

// Tail path segments that indicate a read-only POST list/query endpoint
// (e.g. POST /workflow/approve/list, POST /api/audit/logs, POST /api/pay/records).
const READ_POST_TAIL_TOKENS = new Set([
  'list', 'query', 'search', 'page', 'pages', 'logs', 'log', 'records', 'record',
  'history', 'pending', 'detail', 'details', 'get', 'count', 'stats', 'stat',
  'summary', 'tree', 'options', 'dict', 'info', 'view', 'preview',
]);

// Query parameter names used by legacy JSP/Struts/PHP dispatchers for actions.
const DISPATCH_QUERY_KEYS = new Set(['action', 'op', 'method', 'cmd']);

// Hard operation phrases: NEVER a safe read-only menu label even with noun suffixes.
const HARD_OPERATION_LABEL_RE = new RegExp(
  '(彻底删除|批量删除|删除|清空|退出登录|退出|注销|登出|审批通过|批准通过|确认支付|立即支付|确认付款|确认报送|发起转账|提交审批|立即提交|驳回申请|撤销申请'
  + '|\\b(?:delete|remove|checkout|logout|sign\\s*out|pay\\s*now|confirm\\s*payment)\\b)',
  'i',
);

// Context-sensitive operation words: blocked unless clearly framed as a read-only
// business menu noun (e.g. "付款管理", "支付流水", "转账记录", "发布管理", "我的提交").
const OPERATION_LABEL_RE = new RegExp(
  '(提交|驳回|删除|作废|撤销|付款|支付|打款|转账|发布|导出全部|退出|注销|登出|审批通过|批准通过|确认支付|立即支付|确认付款|确认报送|彻底删除'
  + '|\\b(?:submit|delete|remove|checkout|transfer|logout|publish|pay\\s*now|sign\\s*out|confirm\\s*payment)\\b)',
  'i',
);

const READ_ONLY_MENU_NOUN_RE = /^(?:我的(?:提交|申请|付款|支付|转账|发布|作废|驳回|撤销|审批)|.{1,28}(?:管理|列表|记录|流水|明细|统计|查询|台账|报表|中心|单据|单|历史|日志|设置|配置|详情|监控|看板|汇总|总览|概览|目录|档案))$/;

// Words that are fine inside a longer menu label ("待审批", "已通过", "确认单")
// but mean an action when they are the entire label.
const AMBIGUOUS_ACTION_WORDS = new Set([
  '审批', '通过', '拒绝', '确认', '确定', '保存', '取消', '重置', '查询', '搜索', '提交',
  'approve', 'reject', 'confirm', 'save', 'cancel', 'reset', 'ok', 'search',
]);

const SECRET_LABEL_RE = /(password|passwd|pwd|secret|token|passcode|cvv|密码|口令)/i;
// Digits runs, e-mail and URLs: personal data rendered inside a menu-like element.
const PII_LABEL_RE = /(?:\d{6,}|@|https?:\/\/)/i;
const SECRET_QUERY_KEY_RE = /(password|passwd|pwd|secret|token|cookie|authorization|apikey|api_key|private_key|cvv|passcode|credential|access[_-]?key|口令|密码)/i;

// Frontend framework boot/auth/router/dictionary endpoints that return JSON arrays
// during SPA cold start (e.g. RuoYi /getRouters) and must NOT short-circuit waiting
// for the target page's actual business list API.
const META_API_TAIL_SEGMENTS = new Set([
  'getrouters', 'getroutes', 'routers', 'routetree',
  'getmenus', 'usermenus', 'navmenus', 'menutree',
  'getinfo', 'userinfo', 'getuserinfo', 'currentuser', 'authinfo',
  'permissions', 'getpermissions', 'captcha', 'captchaimage',
  'heartbeat', 'health', 'healthz', 'dictdata', 'enumdict', 'configkey',
]);
const META_API_PATH_RE = /(?:^|\/)(?:dict\/data\/type\/|meta\/enums(?:\/|$)|system\/config\/configkey(?:\/|$))/i;

function isFrameworkMetaApi(urlPath) {
  const raw = String(urlPath || '').trim();
  if (!raw) return false;
  let pathname = raw;
  try {
    pathname = /^https?:\/\//i.test(raw) ? new URL(raw).pathname : raw.split('?')[0].split('#')[0];
  } catch {
    pathname = raw.split('?')[0].split('#')[0];
  }
  const clean = pathname.replace(/\/+$/, '');
  if (!clean) return false;
  if (META_API_PATH_RE.test(clean)) return true;
  const segments = clean.split('/').filter(Boolean);
  if (!segments.length) return false;
  const tail = segments[segments.length - 1].replace(/\.(?:do|action|json)$/i, '').toLowerCase();
  return META_API_TAIL_SEGMENTS.has(tail);
}

function stripIconGlyphs(value) {
  return String(value || '').replace(/[\uE000-\uF8FF]+/g, '').trim();
}

function normalizeLabel(value) {
  return stripIconGlyphs(value).replace(/\s+/g, ' ').trim().toLowerCase();
}

function isOperationLabel(label) {
  const text = stripIconGlyphs(label);
  if (!text) return false;
  if (HARD_OPERATION_LABEL_RE.test(text)) return true;
  if (AMBIGUOUS_ACTION_WORDS.has(normalizeLabel(text))) return true;
  if (OPERATION_LABEL_RE.test(text)) {
    return !READ_ONLY_MENU_NOUN_RE.test(text);
  }
  return false;
}

function isSensitiveLabel(label) {
  const text = String(label || '');
  return SECRET_LABEL_RE.test(text) || PII_LABEL_RE.test(text);
}

function pathTokens(pathname) {
  return String(pathname || '')
    .replace(/([a-z0-9])([A-Z])/g, '$1 $2')
    .split(/[^A-Za-z0-9]+/)
    .map(token => token.toLowerCase())
    .filter(Boolean);
}

/**
 * Decide whether an outgoing request is a write that navigation must never cause.
 * `POST` is treated as a read unless its path carries a write verb, because legacy
 * systems routinely query lists with POST and the later data capture depends on them.
 */
function isWriteRequest(method, url) {
  const upper = String(method || 'GET').toUpperCase();
  if (WRITE_HTTP_METHODS.has(upper)) return true;
  if (upper !== 'POST') return false;
  let parsed;
  try { parsed = new URL(url); } catch { return false; }
  for (const [key, val] of parsed.searchParams.entries()) {
    if (DISPATCH_QUERY_KEYS.has(String(key || '').toLowerCase())) {
      if (pathTokens(val).some(token => WRITE_PATH_TOKENS.has(token))) return true;
    }
  }
  const tokens = pathTokens(parsed.pathname);
  if (!tokens.length) return false;
  const tail = tokens[tokens.length - 1];
  if (READ_POST_TAIL_TOKENS.has(tail) && !tokens.some(token => HARD_WRITE_PATH_TOKENS.has(token))) {
    return false;
  }
  return tokens.some(token => WRITE_PATH_TOKENS.has(token));
}

function hasSecretQueryKey(url) {
  try {
    const parsed = new URL(url);
    if ([...parsed.searchParams.keys()].some(key => SECRET_QUERY_KEY_RE.test(key))) return true;
    const hash = String(parsed.hash || '');
    const qIdx = hash.indexOf('?');
    if (qIdx >= 0) {
      const hashParams = new URLSearchParams(hash.slice(qIdx + 1));
      if ([...hashParams.keys()].some(key => SECRET_QUERY_KEY_RE.test(key))) return true;
    }
    return false;
  } catch {
    return true;
  }
}

function normalizeRoutePath(url, keepSearch) {
  try {
    const parsed = new URL(url);
    const search = keepSearch && !hasSecretQueryKey(url) ? parsed.search : '';
    let hashPart = '';
    const rawHash = String(parsed.hash || '');
    if (/^#(?:\/|!)/.test(rawHash)) {
      const qIdx = rawHash.indexOf('?');
      if (qIdx >= 0) {
        const hashPath = rawHash.slice(0, qIdx).replace(/\/+$/, '') || '#/';
        const hashQuery = rawHash.slice(qIdx + 1);
        const hashParams = new URLSearchParams(hashQuery);
        const hasSecret = [...hashParams.keys()].some(key => SECRET_QUERY_KEY_RE.test(key));
        hashPart = keepSearch && !hasSecret ? `${hashPath}?${hashQuery}` : hashPath;
      } else {
        hashPart = rawHash.replace(/\/+$/, '') || '#/';
      }
    }
    const basePath = parsed.pathname.length > 1 ? parsed.pathname.replace(/\/+$/, '') : parsed.pathname;
    return `${basePath}${search}${hashPart}`;
  } catch {
    return '';
  }
}

function isUrlAllowed(url, allowedOrigins) {
  try {
    const parsed = new URL(url);
    return ['http:', 'https:'].includes(parsed.protocol) && !parsed.username && !parsed.password
      && Boolean(allowedOrigins) && allowedOrigins.has(parsed.origin);
  } catch {
    return false;
  }
}

/**
 * Install a pre-emptive guard for the duration of one navigation step.
 * Writes are failed before they leave the browser; top-level document requests to
 * origins outside the Workbench scope are failed as well. Reads (including POST
 * queries) are continued untouched so the network ring still observes them.
 */
async function installWriteGuard(context, page, allowedOrigins) {
  const state = { blocked: [], outOfScope: [], active: false };
  let session = null;
  try {
    session = await context.newCDPSession(page);
    session.on('Fetch.requestPaused', ({ requestId, request, resourceType }) => {
      let verdict = 'continue';
      try {
        if (isWriteRequest(request.method, request.url)) {
          verdict = 'write';
          state.blocked.push({ method: String(request.method || '').toUpperCase(), path: new URL(request.url).pathname.slice(0, 160) });
        } else if (resourceType === 'Document' && !isUrlAllowed(request.url, allowedOrigins)) {
          verdict = 'scope';
          state.outOfScope.push(String(request.url || '').slice(0, 200));
        }
      } catch {
        verdict = 'continue';
      }
      const command = verdict === 'continue'
        ? session.send('Fetch.continueRequest', { requestId })
        : session.send('Fetch.failRequest', { requestId, errorReason: 'BlockedByClient' });
      void command.catch(() => {});
    });
    await session.send('Fetch.enable', {
      patterns: ['XHR', 'Fetch', 'Document', 'Ping'].map(resourceType => ({ resourceType, requestStage: 'Request' })),
    });
    state.active = true;
  } catch {
    // Guard unavailable: callers fall back to the networkRing post-hoc write check.
    state.active = false;
  }
  state.stop = async () => {
    if (!session) return;
    try { await session.send('Fetch.disable'); } catch { /* page may be gone */ }
    try { await session.detach(); } catch { /* already detached */ }
    session = null;
  };
  return state;
}

module.exports = {
  AMBIGUOUS_ACTION_WORDS,
  HARD_OPERATION_LABEL_RE,
  OPERATION_LABEL_RE,
  PII_LABEL_RE,
  READ_ONLY_MENU_NOUN_RE,
  SECRET_LABEL_RE,
  WRITE_HTTP_METHODS,
  WRITE_PATH_TOKENS,
  hasSecretQueryKey,
  installWriteGuard,
  isFrameworkMetaApi,
  isOperationLabel,
  isSensitiveLabel,
  isUrlAllowed,
  isWriteRequest,
  normalizeLabel,
  normalizeRoutePath,
  pathTokens,
  stripIconGlyphs,
};
