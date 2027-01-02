import type { GenesisAuthSessionStatus, GenesisSessionSummary } from './genesisAuthApi';
import type { GovernanceStatusSnapshot } from '../governance/governanceStatus';

export type EffectiveAccountTone = 'signed-out' | 'online' | 'degraded' | 'error';

export interface EffectiveAccountState {
  tone: EffectiveAccountTone;
  reauthRequired: boolean;
  governanceReauthRequired: boolean;
  governanceNoticeRequired: boolean;
  governanceHandshaking: boolean;
  governanceBlocked: boolean;
  authDegraded: boolean;
  sessionExpired: boolean;
}

const HANDSHAKING_STATES = new Set(['', 'verifying', 'login_pending', 'context_pending']);
const NON_BLOCKING_MANAGED_STATES = new Set(['ready', 'ordinary', 'unauthenticated', 'observe_only']);

export function deriveEffectiveAccountState(
  auth: {
    authenticated: boolean;
    status: GenesisAuthSessionStatus;
    session: GenesisSessionSummary | null;
  },
  governance: GovernanceStatusSnapshot,
): EffectiveAccountState {
  const sessionExpired = !auth.authenticated && auth.status === 'expired';
  const authDegraded = Boolean(auth.session?.platform_auth_degraded);
  const managedSignedIn = Boolean(auth.authenticated && governance.managed);
  const governanceReauthRequired = managedSignedIn && governance.actionRequired === 'reauth_required';
  const governanceNoticeRequired =
    managedSignedIn &&
    (governance.actionRequired === 'notice_required' || governance.state === 'notice_required');
  const governanceHandshaking =
    managedSignedIn &&
    !governanceReauthRequired &&
    !governanceNoticeRequired &&
    HANDSHAKING_STATES.has(governance.state);
  const governanceBlocked =
    managedSignedIn &&
    !governanceReauthRequired &&
    !governanceNoticeRequired &&
    !governanceHandshaking &&
    !NON_BLOCKING_MANAGED_STATES.has(governance.state);

  const reauthRequired =
    sessionExpired || governanceReauthRequired || (auth.authenticated && auth.status === 'expired');

  let tone: EffectiveAccountTone;
  if (!auth.authenticated) {
    tone = sessionExpired ? 'error' : 'signed-out';
  } else if (auth.status === 'expired' || governanceReauthRequired) {
    tone = 'error';
  } else if (
    governanceNoticeRequired ||
    governanceBlocked ||
    authDegraded ||
    !auth.session?.platform_connected
  ) {
    tone = 'degraded';
  } else {
    tone = 'online';
  }

  return {
    tone,
    reauthRequired,
    governanceReauthRequired,
    governanceNoticeRequired,
    governanceHandshaking,
    governanceBlocked,
    authDegraded,
    sessionExpired,
  };
}
