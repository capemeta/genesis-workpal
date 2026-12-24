/**
 * Genesis startup boot curtain controller.
 *
 * Bridges the blank gap between Electron's loading screen navigation and
 * React / WebUISplashGate readiness with a zero-layout-shift white-toned veil.
 */

export const GENESIS_BOOT_CURTAIN_ID = 'genesis-boot-curtain';
export const GENESIS_BOOT_STATUS_ID = 'genesis-boot-status';
export const GENESIS_BOOT_STEP_UI_ID = 'genesis-boot-step-ui';

const COMPLETE_HOLD_MS = 110;
const FADE_OUT_MS = 300;

export interface BootCurtainDismissOptions {
  immediate?: boolean;
}

export interface BootCurtainRouteInput {
  pathname: string;
  search: string;
  hasPresentationBridge: boolean;
}

/**
 * Auxiliary windows (presentation popup, share image export runner) do not
 * mount the main workspace and must bypass the startup curtain immediately.
 */
export function shouldSkipBootCurtain(input: BootCurtainRouteInput): boolean {
  const params = new URLSearchParams(input.search || '');
  if (params.get('application-presentation') === '1' && input.hasPresentationBridge) {
    return true;
  }
  if (input.pathname === '/share-export-runner') {
    const client = params.get('client') === '1';
    const sessionId = (params.get('session_id') || '').trim();
    const jobId = (params.get('job_id') || '').trim();
    if (client || sessionId || jobId) return true;
  }
  return false;
}

export function updateBootCurtainStatus(
  message: string,
  doc: Document | null = typeof document !== 'undefined' ? document : null,
): void {
  if (!doc) return;
  const curtain = doc.getElementById(GENESIS_BOOT_CURTAIN_ID);
  if (!curtain || curtain.dataset.dismissed === '1') return;
  const statusEl = doc.getElementById(GENESIS_BOOT_STATUS_ID);
  if (!statusEl || statusEl.textContent === message) return;
  statusEl.classList.add('is-swapping');
  globalThis.setTimeout(() => {
    if (!statusEl.isConnected) return;
    statusEl.textContent = message;
    statusEl.classList.remove('is-swapping');
  }, 140);
}

export function markBootCurtainReactMounted(
  doc: Document | null = typeof document !== 'undefined' ? document : null,
): void {
  if (!doc) return;
  const curtain = doc.getElementById(GENESIS_BOOT_CURTAIN_ID);
  if (curtain) curtain.classList.add('is-managed');
  const stepEl = doc.getElementById(GENESIS_BOOT_STEP_UI_ID);
  if (stepEl) stepEl.dataset.state = 'ready';
}

export function dismissBootCurtain(
  options: BootCurtainDismissOptions = {},
  doc: Document | null = typeof document !== 'undefined' ? document : null,
): void {
  if (!doc) return;
  const curtain = doc.getElementById(GENESIS_BOOT_CURTAIN_ID);
  if (!curtain) return;

  if (options.immediate) {
    curtain.dataset.dismissed = '1';
    curtain.remove();
    return;
  }

  if (curtain.dataset.dismissed === '1') return;
  curtain.dataset.dismissed = '1';
  curtain.classList.add('is-completing');

  const reducedMotion =
    typeof window !== 'undefined' &&
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  if (reducedMotion) {
    curtain.remove();
    return;
  }

  globalThis.setTimeout(() => {
    if (!curtain.isConnected) return;
    curtain.classList.add('is-leaving');
    globalThis.setTimeout(() => {
      curtain.remove();
    }, FADE_OUT_MS);
  }, COMPLETE_HOLD_MS);
}
