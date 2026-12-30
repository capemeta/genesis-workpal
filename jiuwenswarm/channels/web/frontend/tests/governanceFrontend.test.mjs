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

test('workbenchApi verifies HTTP 200 plus business confirmation on receipt and app-open with bounded retry', () => {
  const src = fs.readFileSync(path.join(frontendRoot, 'src/genesis/workbench/workbenchApi.ts'), 'utf8');
  assert.match(src, /data\?\.ok === true && data\?\.result === result/);
  assert.match(src, /data\?\.recorded === true/);
  assert.match(src, /_RECEIPT_TERMINAL_REJECT_CODES/);
  assert.match(src, /maxRetries\s*\?\?\s*2/);
});

test('useWorkbenchStore.openApp does not await beginGovernanceAppOpen on critical path', () => {
  const src = fs.readFileSync(path.join(frontendRoot, 'src/genesis/workbench/useWorkbenchStore.ts'), 'utf8');
  assert.doesNotMatch(src, /await\s+beginGovernanceAppOpen/);
  assert.match(src, /flushGovernanceOpen/);
  assert.match(src, /registerPendingGovernanceReceipt/);
  // Store must not fire reportGovernanceReceipt directly via requestAnimationFrame without bubble mount verification.
  assert.doesNotMatch(src, /window\.requestAnimationFrame\(report\)/);
});

test('main chat and workbench render GovernanceReceiptObserver on final bubble components', () => {
  const msgItemSrc = fs.readFileSync(path.join(frontendRoot, 'src/components/ChatPanel/MessageItem.tsx'), 'utf8');
  const drawerSrc = fs.readFileSync(path.join(frontendRoot, 'src/genesis/workbench/WorkbenchAiDrawer.tsx'), 'utf8');
  const wsSrc = fs.readFileSync(path.join(frontendRoot, 'src/hooks/useWebSocket.ts'), 'utf8');
  assert.match(msgItemSrc, /<GovernanceReceiptObserver[\s\S]*surface="main_chat"/);
  assert.match(drawerSrc, /<GovernanceReceiptObserver[\s\S]*surface="workbench"/);
  assert.match(wsSrc, /governance_receipt_handle/);
  assert.match(wsSrc, /registerPendingGovernanceReceipt/);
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

test('receipt registration is synchronous before store update and auth triggers governance refresh', () => {
  const wsSrc = fs.readFileSync(path.join(frontendRoot, 'src/hooks/useWebSocket.ts'), 'utf8');
  const wbSrc = fs.readFileSync(path.join(frontendRoot, 'src/genesis/workbench/useWorkbenchStore.ts'), 'utf8');
  const authSrc = fs.readFileSync(path.join(frontendRoot, 'src/genesis/auth/useGenesisAuthStore.ts'), 'utf8');
  const trackerSrc = fs.readFileSync(path.join(frontendRoot, 'src/genesis/governance/receiptTracker.ts'), 'utf8');
  const gateSrc = fs.readFileSync(path.join(frontendRoot, 'src/genesis/governance/GovernanceNoticeGate.tsx'), 'utf8');

  // Synchronous static imports (no dynamic import race on initial bubble mount).
  assert.doesNotMatch(wsSrc, /import\(['"]\.\.\/genesis\/governance\/receiptTracker['"]\)/);
  assert.doesNotMatch(wbSrc, /import\(['"]\.\.\/governance\/receiptTracker['"]\)/);
  // Auth store notifies governance on login/logout/expiry.
  assert.match(authSrc, /notifyGovernanceRefreshNeeded\(\)/);
  // Hidden document mount waits for visibilitychange before reporting rendered.
  assert.match(trackerSrc, /visibilitychange/);
  // Transient login handshake uses short bounded check while steady state stays event-driven + 45s.
  assert.match(gateSrc, /isTransientHandshake/);
});
