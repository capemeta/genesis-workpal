import assert from 'node:assert/strict';
import test from 'node:test';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const frontendRoot = path.resolve(__dirname, '..');

test('governanceStatus distinguishes unknown, ordinary, and managed modes', async () => {
  const src = fs.readFileSync(path.join(frontendRoot, 'src/genesis/governance/governanceStatus.ts'), 'utf8');
  assert.match(src, /type GovernanceReleaseMode = 'unknown' \| 'ordinary' \| 'managed'/);
  assert.match(src, /let releaseMode: GovernanceReleaseMode = 'unknown'/);
  assert.match(src, /subscribeGovernanceRefresh/);
  assert.match(src, /notifyGovernanceRefreshNeeded/);
});

test('GovernanceNoticeGate removes unconditional 5s polling and technical error banners', () => {
  const src = fs.readFileSync(path.join(frontendRoot, 'src/genesis/governance/GovernanceNoticeGate.tsx'), 'utf8');
  const css = fs.readFileSync(path.join(frontendRoot, 'src/genesis/governance/GovernanceNoticeGate.css'), 'utf8');
  assert.doesNotMatch(src, /POLL_MS\s*=\s*5000/);
  assert.doesNotMatch(src, /gov-gate-banner/);
  assert.match(src, /buildPreNoticeDismissKey/);
  assert.match(src, /genesis\.governance\.prelogin\./);
  assert.match(src, /Escape/);
  assert.match(src, /aria-modal="true"/);
  assert.match(src, /createPortal\(/);
  assert.match(css, /var\(--color-surface-elevated\)/);
  assert.match(css, /var\(--color-action-primary\)/);
  assert.match(css, /var\(--color-backdrop\)/);
  assert.doesNotMatch(css, /--color-bg-elevated|--color-border-primary|--color-accent\b/);
});

test('workbenchApi verifies HTTP 200 plus business confirmation on app-open with bounded retry', () => {
  const src = fs.readFileSync(path.join(frontendRoot, 'src/genesis/workbench/workbenchApi.ts'), 'utf8');
  assert.match(src, /data\?\.recorded === true/);
  assert.doesNotMatch(src, /export async function reportGovernanceReceipt/);
});

test('useWorkbenchStore.openApp does not await beginGovernanceAppOpen on critical path', () => {
  const src = fs.readFileSync(path.join(frontendRoot, 'src/genesis/workbench/useWorkbenchStore.ts'), 'utf8');
  assert.doesNotMatch(src, /await\s+beginGovernanceAppOpen/);
  assert.match(src, /flushGovernanceOpen/);
  assert.doesNotMatch(src, /registerPendingGovernanceReceipt/);
  assert.doesNotMatch(src, /reportGovernanceReceipt/);
});

test('main chat and workbench do not mount GovernanceReceiptObserver or receiptTracker', () => {
  const msgItemSrc = fs.readFileSync(path.join(frontendRoot, 'src/components/ChatPanel/MessageItem.tsx'), 'utf8');
  const drawerSrc = fs.readFileSync(path.join(frontendRoot, 'src/genesis/workbench/WorkbenchAiDrawer.tsx'), 'utf8');
  const wsSrc = fs.readFileSync(path.join(frontendRoot, 'src/hooks/useWebSocket.ts'), 'utf8');
  assert.doesNotMatch(msgItemSrc, /GovernanceReceiptObserver/);
  assert.doesNotMatch(drawerSrc, /GovernanceReceiptObserver/);
  assert.doesNotMatch(wsSrc, /governance_receipt_handle/);
  assert.doesNotMatch(wsSrc, /registerPendingGovernanceReceipt/);
  assert.equal(fs.existsSync(path.join(frontendRoot, 'src/genesis/governance/GovernanceReceiptObserver.tsx')), false);
  assert.equal(fs.existsSync(path.join(frontendRoot, 'src/genesis/governance/receiptTracker.ts')), false);
});

test('zh.json and en.json contain converged governance and workbenchRuntime keys', () => {
  const zh = JSON.parse(fs.readFileSync(path.join(frontendRoot, 'src/i18n/locales/zh.json'), 'utf8'));
  const en = JSON.parse(fs.readFileSync(path.join(frontendRoot, 'src/i18n/locales/en.json'), 'utf8'));
  const requiredWorkbenchKeys = [
    'governanceDeliveryDenied',
    'governanceNotExecuted',
    'governancePolicyDenied',
    'governanceAuthRequired',
    'governanceApplicationRequired',
    'governanceRequestConflict',
    'governanceRequestClosed',
    'governanceUpgradeRequired',
    'governanceResultUnknown',
  ];
  for (const key of requiredWorkbenchKeys) {
    assert.ok(zh.workbenchRuntime?.[key], `Missing zh workbenchRuntime.${key}`);
    assert.ok(en.workbenchRuntime?.[key], `Missing en workbenchRuntime.${key}`);
  }
  const requiredGovKeys = [
    'defer',
    'backOut',
    'taskNotExecuted',
    'taskPolicyDenied',
    'authRequired',
    'requestConflict',
    'requestDuplicate',
    'requestInProgress',
    'upgradeRequired',
    'surfaceNotCovered',
    'deliveryDenied',
    'resultUnknown',
  ];
  for (const key of requiredGovKeys) {
    assert.ok(zh.genesisGovernance?.[key], `Missing zh genesisGovernance.${key}`);
    assert.ok(en.genesisGovernance?.[key], `Missing en genesisGovernance.${key}`);
  }
});

test('auth triggers governance refresh and GovernanceNoticeGate stays event-driven', () => {
  const wsSrc = fs.readFileSync(path.join(frontendRoot, 'src/hooks/useWebSocket.ts'), 'utf8');
  const wbSrc = fs.readFileSync(path.join(frontendRoot, 'src/genesis/workbench/useWorkbenchStore.ts'), 'utf8');
  const authSrc = fs.readFileSync(path.join(frontendRoot, 'src/genesis/auth/useGenesisAuthStore.ts'), 'utf8');
  const gateSrc = fs.readFileSync(path.join(frontendRoot, 'src/genesis/governance/GovernanceNoticeGate.tsx'), 'utf8');

  assert.doesNotMatch(wsSrc, /receiptTracker/);
  assert.doesNotMatch(wbSrc, /receiptTracker/);
  // Auth store notifies governance on login/logout/expiry.
  assert.match(authSrc, /notifyGovernanceRefreshNeeded\(\)/);
  // Transient login handshake uses short bounded check while steady state stays event-driven + low-frequency fallback.
  assert.match(gateSrc, /isTransientHandshake/);
  // Startup 503 race retries with bounded backoff while status is unknown, and manual model sync refreshes governance.
  assert.match(gateSrc, /BOOTSTRAP_RETRY_DELAYS_MS/);
  const orgModelsSrc = fs.readFileSync(path.join(frontendRoot, 'src/genesis/models/GenesisOrgModelsSection.tsx'), 'utf8');
  assert.match(orgModelsSrc, /notifyGovernanceRefreshNeeded\(\)/);
  assert.match(orgModelsSrc, /GOVERNANCE_REAUTH_REQUIRED/);
  assert.match(orgModelsSrc, /GOVERNANCE_HANDSHAKING/);
  assert.match(orgModelsSrc, /GOVERNANCE_NOTICE_REQUIRED/);
  const loginDialogSrc = fs.readFileSync(path.join(frontendRoot, 'src/genesis/auth/GenesisLoginDialog.tsx'), 'utf8');
  assert.match(loginDialogSrc, /deriveEffectiveAccountState/);
  assert.match(loginDialogSrc, /genesis-auth-governance-reauth-banner/);
  assert.match(loginDialogSrc, /!authenticated \? \(/);
  const dockSrc = fs.readFileSync(path.join(frontendRoot, 'src/genesis/auth/GenesisAccountDock.tsx'), 'utf8');
  assert.match(dockSrc, /genesis-account-dock--expired/);
  assert.match(dockSrc, /genesis-account-popover__cta-btn/);
  assert.match(dockSrc, /genesis-account-popover__avatar--expired/);
});

test('genesis.zh.json and genesis.en.json define matching governance reauth and notice i18n keys', () => {
  const zh = JSON.parse(fs.readFileSync(path.join(frontendRoot, 'src/i18n/overrides/genesis.zh.json'), 'utf8'));
  const en = JSON.parse(fs.readFileSync(path.join(frontendRoot, 'src/i18n/overrides/genesis.en.json'), 'utf8'));
  const authKeys = [
    'statusReauthRequired',
    'statusNoticeRequired',
    'statusGovernanceBlocked',
    'governanceReauthRequiredDesc',
    'governanceNoticeRequiredDesc',
    'governanceBlockedDesc',
    'modelCardExpiredTitle',
    'reauthDialogTitle',
    'reauthDialogSubtitle',
    'reauthFooterNote',
  ];
  for (const key of authKeys) {
    assert.ok(zh.genesis?.auth?.[key], `Missing genesis.zh.json genesis.auth.${key}`);
    assert.ok(en.genesis?.auth?.[key], `Missing genesis.en.json genesis.auth.${key}`);
  }
  const modelKeys = [
    'reviewGovernanceNotice',
    'managedCustomModelsReauthNotice',
    'managedCustomModelsNoticeRequiredNotice',
  ];
  for (const key of modelKeys) {
    assert.ok(zh.genesis?.models?.[key], `Missing genesis.zh.json genesis.models.${key}`);
    assert.ok(en.genesis?.models?.[key], `Missing genesis.en.json genesis.models.${key}`);
  }
});
