import test from 'node:test';
import assert from 'node:assert/strict';
import {
  collectAuthOrigins,
  isSsoUnsupportedReason,
  normalizeOrigin,
  resolveTabSessionBadge,
} from '../node_modules/.cache/workbench-sso-badge/ssoBadge.mjs';

const orgOidcApp = {
  source: 'org',
  auth_mode: 'oidc_sso',
  url: 'http://127.0.0.1:8101/genesis-assistant',
  sso_launch_url: null,
};

const orgMisconfiguredThirdPartyApp = {
  source: 'org',
  auth_mode: 'oidc_sso',
  url: 'https://poc.remoteinquest.com:9443/cloudvideo/admin/login.html',
  sso_launch_url: null,
};

const orgGatewayApp = {
  source: 'org',
  auth_mode: 'gateway_ticket',
  url: 'https://bi.company.corp/dashboard',
  sso_launch_url: 'https://gateway.company.corp/sso/launch?app=bi',
};

const personalApp = {
  source: 'personal',
  auth_mode: 'none',
  url: 'https://www.baidu.com/',
  sso_launch_url: null,
};

test('normalizeOrigin normalizes loopback aliases and default ports', () => {
  assert.equal(normalizeOrigin('http://localhost:8101/genesis-assistant'), 'http://127.0.0.1:8101');
  assert.equal(normalizeOrigin('http://127.0.0.1:8101/chat'), 'http://127.0.0.1:8101');
  assert.equal(normalizeOrigin('https://oa.example.com:443/home'), 'https://oa.example.com');
  assert.equal(normalizeOrigin('https://poc.remoteinquest.com:9443/cloudvideo'), 'https://poc.remoteinquest.com:9443');
  assert.equal(normalizeOrigin('javascript:alert(1)'), null);
  assert.equal(normalizeOrigin(''), null);
});

test('collectAuthOrigins deduplicates equivalent origins', () => {
  assert.deepEqual(
    collectAuthOrigins('http://localhost:8101/a', 'http://127.0.0.1:8101/b', null, 'https://idp.example.com/x'),
    ['http://127.0.0.1:8101', 'https://idp.example.com'],
  );
});

test('isSsoUnsupportedReason distinguishes unsupported errors from transient failures', () => {
  assert.equal(isSsoUnsupportedReason('endpoint_not_enabled'), true);
  assert.equal(isSsoUnsupportedReason('forbidden'), true);
  assert.equal(isSsoUnsupportedReason('http_400'), true);
  assert.equal(isSsoUnsupportedReason('untrusted_launch_origin'), true);
  assert.equal(isSsoUnsupportedReason('network_error'), false);
  assert.equal(isSsoUnsupportedReason('session_expired'), false);
  assert.equal(isSsoUnsupportedReason('reauth_required'), false);
  assert.equal(isSsoUnsupportedReason(null), false);
});

test('does not show OIDC SSO badge when tab fell back to persistent session (e.g. cloudvideo)', () => {
  const badge = resolveTabSessionBadge({
    tab: {
      url: 'https://poc.remoteinquest.com:9443/cloudvideo/admin/cloudvideoappointlist?1=1&page=3',
      authStatus: 'persistent',
      authOrigins: [],
    },
    app: orgMisconfiguredThirdPartyApp,
    authenticated: true,
  });
  assert.equal(badge.kind, 'persistent');
  assert.equal(badge.label, '持久会话');
  assert.equal(badge.isSsoActive, false);
});

test('does not show OIDC SSO badge when authStatus is missing/unverified', () => {
  const badge = resolveTabSessionBadge({
    tab: {
      url: 'http://127.0.0.1:8101/genesis-assistant',
    },
    app: orgOidcApp,
    authenticated: true,
  });
  assert.equal(badge.kind, 'persistent');
  assert.equal(badge.isSsoActive, false);
});

test('shows OIDC SSO badge only when SSO actually succeeded and current URL stays on app origin', () => {
  const sameOriginBadge = resolveTabSessionBadge({
    tab: {
      url: 'http://localhost:8101/genesis-assistant/chat/123',
      authStatus: 'oidc_sso',
      authOrigins: collectAuthOrigins(orgOidcApp.url),
    },
    app: orgOidcApp,
    authenticated: true,
  });
  assert.equal(sameOriginBadge.kind, 'oidc_sso');
  assert.equal(sameOriginBadge.label, '启元 SSO 免登');
  assert.equal(sameOriginBadge.isSsoActive, true);

  const crossOriginBadge = resolveTabSessionBadge({
    tab: {
      url: 'https://poc.remoteinquest.com:9443/cloudvideo/admin/login.html',
      authStatus: 'oidc_sso',
      authOrigins: collectAuthOrigins(orgOidcApp.url),
    },
    app: orgOidcApp,
    authenticated: true,
  });
  assert.equal(crossOriginBadge.kind, 'persistent');
  assert.equal(crossOriginBadge.label, '持久会话');
  assert.equal(crossOriginBadge.isSsoActive, false);
});

test('shows gateway ticket badge only when gateway_ticket succeeded with sso_launch_url and same origin', () => {
  const active = resolveTabSessionBadge({
    tab: {
      url: 'https://bi.company.corp/dashboard/sales',
      authStatus: 'gateway_ticket',
      authOrigins: collectAuthOrigins(orgGatewayApp.url, orgGatewayApp.sso_launch_url),
    },
    app: orgGatewayApp,
    authenticated: true,
  });
  assert.equal(active.kind, 'gateway_ticket');
  assert.equal(active.label, '网关令牌免登');
  assert.equal(active.isSsoActive, true);

  const missingLaunchUrl = resolveTabSessionBadge({
    tab: {
      url: 'https://bi.company.corp/dashboard/sales',
      authStatus: 'gateway_ticket',
      authOrigins: collectAuthOrigins(orgGatewayApp.url),
    },
    app: { ...orgGatewayApp, sso_launch_url: null },
    authenticated: true,
  });
  assert.equal(missingLaunchUrl.kind, 'persistent');
  assert.equal(missingLaunchUrl.isSsoActive, false);
});

test('handles unauthenticated, personal app, and sandbox tabs accurately', () => {
  const loggedOut = resolveTabSessionBadge({
    tab: {
      url: 'http://127.0.0.1:8101/genesis-assistant',
      authStatus: 'oidc_sso',
      authOrigins: collectAuthOrigins(orgOidcApp.url),
    },
    app: orgOidcApp,
    authenticated: false,
  });
  assert.equal(loggedOut.isSsoActive, false);
  assert.equal(loggedOut.label, '持久会话');

  const personal = resolveTabSessionBadge({
    tab: {
      url: 'https://www.baidu.com/',
      authStatus: 'persistent',
      authOrigins: [],
    },
    app: personalApp,
    authenticated: true,
  });
  assert.equal(personal.isSsoActive, false);
  assert.equal(personal.label, '持久会话');

  const sandbox = resolveTabSessionBadge({
    tab: {
      url: 'http://127.0.0.1:8101/genesis-assistant',
      authStatus: 'sandbox',
      authOrigins: [],
    },
    app: orgOidcApp,
    authenticated: true,
  });
  assert.equal(sandbox.kind, 'sandbox');
  assert.equal(sandbox.label, '临时会话');
  assert.equal(sandbox.isSsoActive, false);
});
