import { useEffect, useId, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import {
  AlertTriangle,
  ExternalLink,
  LogOut,
  RefreshCw,
  ServerCog,
  UserRound,
} from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { GenesisDockHoverCard, useGenesisDockHoverCard } from '../GenesisDockHoverCard';
import { useGenesisAuthStore } from './useGenesisAuthStore';
import './GenesisAccountDock.css';

interface PopoverCoords {
  left: number;
  bottom: number;
}

function getUserInitial(name: string): string {
  const trimmed = name.trim();
  if (!trimmed) return 'G';
  return trimmed.slice(0, 1).toUpperCase();
}

export function GenesisAccountDock() {
  const { t } = useTranslation();
  const initialized = useGenesisAuthStore((s) => s.initialized);
  const authenticated = useGenesisAuthStore((s) => s.authenticated);
  const status = useGenesisAuthStore((s) => s.status);
  const session = useGenesisAuthStore((s) => s.session);
  const config = useGenesisAuthStore((s) => s.config);
  const error = useGenesisAuthStore((s) => s.error);
  const refreshing = useGenesisAuthStore((s) => s.refreshing);
  const loggingOut = useGenesisAuthStore((s) => s.loggingOut);
  const initialize = useGenesisAuthStore((s) => s.initialize);
  const openLoginDialog = useGenesisAuthStore((s) => s.openLoginDialog);
  const refreshSession = useGenesisAuthStore((s) => s.refreshSession);
  const logout = useGenesisAuthStore((s) => s.logout);
  const openEcosystemApp = useGenesisAuthStore((s) => s.openEcosystemApp);

  const [menuOpen, setMenuOpen] = useState(false);
  const [coords, setCoords] = useState<PopoverCoords>({ left: 74, bottom: 16 });
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const popoverRef = useRef<HTMLDivElement | null>(null);
  const hoverCardId = useId();
  const {
    open: hoverCardOpen,
    triggerProps: hoverTriggerProps,
    hideNow: hideHoverCard,
  } = useGenesisDockHoverCard({
    disabled: menuOpen,
    triggerRef,
  });

  useEffect(() => {
    if (!initialized) {
      void initialize();
    }
  }, [initialized, initialize]);

  useEffect(() => {
    if (!menuOpen) return undefined;
    const handleOutside = (event: MouseEvent) => {
      const target = event.target as Node | null;
      if (
        popoverRef.current?.contains(target) ||
        triggerRef.current?.contains(target)
      ) {
        return;
      }
      setMenuOpen(false);
    };
    const handleEsc = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setMenuOpen(false);
    };
    document.addEventListener('mousedown', handleOutside);
    window.addEventListener('keydown', handleEsc);
    return () => {
      document.removeEventListener('mousedown', handleOutside);
      window.removeEventListener('keydown', handleEsc);
    };
  }, [menuOpen]);

  const handleClick = () => {
    hideHoverCard();
    if (!authenticated || !session) {
      openLoginDialog('login');
      return;
    }
    if (!menuOpen && triggerRef.current) {
      const rect = triggerRef.current.getBoundingClientRect();
      setCoords({
        left: Math.round(rect.right + 10),
        bottom: Math.max(14, Math.round(window.innerHeight - rect.bottom)),
      });
    }
    setMenuOpen((prev) => !prev);
  };

  const assistantUrl = config?.assistant_web_url?.trim() || '';
  const studioUrl = config?.studio_web_url?.trim() || '';
  const displayName = session?.user.display_name || t('genesis.auth.defaultUser');
  const subtitle = session?.user.email || session?.user.username || session?.user.tenant_name || '';

  const authDegraded = Boolean(session?.platform_auth_degraded);
  const statusTone = !authenticated
    ? 'signed-out'
    : status === 'expired'
      ? 'error'
      : session?.platform_connected && !authDegraded
        ? 'online'
        : 'degraded';

  const healthMessage = authDegraded
    ? session?.platform_auth_message || session?.platform_status_message || t('genesis.auth.platformDegraded')
    : session?.platform_status_message ||
      (session?.platform_connected
        ? t('genesis.auth.platformOnline')
        : t('genesis.auth.platformDegraded'));

  const buttonLabel = authenticated ? displayName : t('genesis.auth.signInShort');
  const buttonTitle = authenticated
    ? `${displayName}${healthMessage ? ` · ${healthMessage}` : ''}`
    : t('genesis.auth.signInTooltip');
  const statusBadgeLabel =
    statusTone === 'error'
      ? t('genesis.auth.statusExpired')
      : statusTone === 'online'
        ? t('genesis.auth.statusConnected')
        : authDegraded
          ? t('genesis.auth.statusAuthDegraded')
          : t('genesis.auth.statusPlatformPending');
  const signedInDetailParts = [
    session?.user.email || session?.user.username || '',
    session?.user.tenant_name || '',
  ].filter((part, idx, arr) => Boolean(part) && arr.indexOf(part) === idx);
  const signedInHoverDesc = authDegraded
    ? healthMessage
    : signedInDetailParts.join(' · ') || healthMessage;

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        className={`genesis-account-dock${authenticated ? ' genesis-account-dock--signed-in' : ''}`}
        onClick={handleClick}
        aria-label={buttonTitle}
        aria-expanded={authenticated ? menuOpen : undefined}
        aria-describedby={hoverCardOpen ? hoverCardId : undefined}
        data-testid="genesis-account-dock"
        data-state={statusTone}
        {...hoverTriggerProps}
      >
        <span className="genesis-account-dock__avatar">
          {authenticated ? (
            session?.user.avatar_url ? (
              <img src={session.user.avatar_url} alt="" className="genesis-account-dock__avatar-img" />
            ) : (
              <span className="genesis-account-dock__initial">{getUserInitial(displayName)}</span>
            )
          ) : (
            <UserRound size={16} strokeWidth={1.85} aria-hidden />
          )}
          {authenticated ? (
            <span className={`genesis-account-dock__status-dot genesis-account-dock__status-dot--${statusTone}`} />
          ) : null}
        </span>
        <span className="genesis-account-dock__label">{buttonLabel}</span>
      </button>

      <GenesisDockHoverCard
        open={hoverCardOpen}
        triggerRef={triggerRef}
        id={hoverCardId}
        testId="genesis-account-hover-card"
      >
        {authenticated && session ? (
          <>
            <div className="genesis-dock-hover-card__head">
              <span className="genesis-dock-hover-card__title">{displayName}</span>
              <span className="genesis-dock-hover-card__tag">
                <span className={`genesis-dock-hover-card__dot genesis-dock-hover-card__dot--${statusTone}`} aria-hidden />
                <span>{statusBadgeLabel}</span>
              </span>
            </div>
            <div className="genesis-dock-hover-card__desc">{signedInHoverDesc}</div>
          </>
        ) : (
          <>
            <div className="genesis-dock-hover-card__head">
              <span className="genesis-dock-hover-card__title">{t('genesis.auth.signInTooltip')}</span>
              <span className="genesis-dock-hover-card__tag">{t('genesis.auth.hoverSignedOutBadge')}</span>
            </div>
            <div className="genesis-dock-hover-card__desc">{t('genesis.auth.hoverSignedOutDesc')}</div>
          </>
        )}
      </GenesisDockHoverCard>

      {menuOpen && authenticated && session && typeof document !== 'undefined'
        ? createPortal(
            <div
              ref={popoverRef}
              className="genesis-account-popover"
              style={{ left: `${coords.left}px`, bottom: `${coords.bottom}px` }}
              role="dialog"
              aria-label={t('genesis.auth.accountMenuLabel')}
              data-testid="genesis-account-popover"
            >
              <div className="genesis-account-popover__header">
                <div className="genesis-account-popover__avatar">
                  {session.user.avatar_url ? (
                    <img src={session.user.avatar_url} alt="" />
                  ) : (
                    <span>{getUserInitial(displayName)}</span>
                  )}
                </div>
                <div className="genesis-account-popover__identity">
                  <div className="genesis-account-popover__name">{displayName}</div>
                  {subtitle ? <div className="genesis-account-popover__meta">{subtitle}</div> : null}
                  {session.user.tenant_name ? (
                    <span className="genesis-account-popover__org">{session.user.tenant_name}</span>
                  ) : null}
                </div>
              </div>

              <div className={`genesis-account-popover__health genesis-account-popover__health--${statusTone}`}>
                <span className={`genesis-account-dock__status-dot genesis-account-dock__status-dot--${statusTone}`} />
                <span className="genesis-account-popover__health-text">
                  {healthMessage}
                </span>
                <button
                  type="button"
                  className="genesis-account-popover__refresh"
                  onClick={() => void refreshSession(true)}
                  disabled={refreshing}
                  title={t('genesis.auth.refreshSession')}
                >
                  <RefreshCw size={13} className={refreshing ? 'genesis-auth-spin' : ''} aria-hidden />
                </button>
              </div>

              {error ? (
                <div className="genesis-account-popover__error">
                  <AlertTriangle size={14} aria-hidden />
                  <span>{error.message}</span>
                </div>
              ) : null}

              <div className="genesis-account-popover__actions">
                {authDegraded || statusTone === 'error' ? (
                  <>
                    <button
                      type="button"
                      className="genesis-account-popover__item"
                      onClick={() => {
                        setMenuOpen(false);
                        openLoginDialog('login');
                      }}
                    >
                      <UserRound size={15} aria-hidden />
                      <span>{t('genesis.auth.switchAccount')}</span>
                    </button>
                    <div className="genesis-account-popover__divider" />
                  </>
                ) : null}

                {assistantUrl || studioUrl ? (
                  <div className="genesis-account-popover__section-label">
                    {t('genesis.auth.ecosystemSection')}
                  </div>
                ) : null}

                {assistantUrl ? (
                  <button
                    type="button"
                    className="genesis-account-popover__item genesis-account-popover__item--ecosystem"
                    onClick={() => {
                      setMenuOpen(false);
                      void openEcosystemApp('genesis-assistant', assistantUrl);
                    }}
                  >
                    <div className="genesis-account-popover__item-copy">
                      <span className="genesis-account-popover__item-title">{t('genesis.auth.openAssistant')}</span>
                      <span className="genesis-account-popover__item-sub">{t('genesis.auth.openAssistantDesc')}</span>
                    </div>
                    <ExternalLink size={14} className="genesis-account-popover__ext-icon" aria-hidden />
                  </button>
                ) : null}

                {studioUrl ? (
                  <button
                    type="button"
                    className="genesis-account-popover__item genesis-account-popover__item--ecosystem"
                    onClick={() => {
                      setMenuOpen(false);
                      void openEcosystemApp('genesis-studio', studioUrl);
                    }}
                  >
                    <div className="genesis-account-popover__item-copy">
                      <span className="genesis-account-popover__item-title">{t('genesis.auth.openStudio')}</span>
                      <span className="genesis-account-popover__item-sub">{t('genesis.auth.openStudioDesc')}</span>
                    </div>
                    <ExternalLink size={14} className="genesis-account-popover__ext-icon" aria-hidden />
                  </button>
                ) : null}

                {assistantUrl || studioUrl ? <div className="genesis-account-popover__divider" /> : null}

                <button
                  type="button"
                  className="genesis-account-popover__item"
                  onClick={() => {
                    setMenuOpen(false);
                    openLoginDialog('config');
                  }}
                >
                  <ServerCog size={15} aria-hidden />
                  <span>{t('genesis.auth.serverConfigEntry')}</span>
                </button>

                <div className="genesis-account-popover__divider" />

                <button
                  type="button"
                  className="genesis-account-popover__item genesis-account-popover__item--danger"
                  disabled={loggingOut}
                  onClick={() => {
                    setMenuOpen(false);
                    void logout(false);
                  }}
                >
                  <LogOut size={15} aria-hidden />
                  <span>{t('genesis.auth.signOutLocal')}</span>
                </button>

                <button
                  type="button"
                  className="genesis-account-popover__item genesis-account-popover__item--subtle"
                  disabled={loggingOut}
                  onClick={() => {
                    setMenuOpen(false);
                    void logout(true);
                  }}
                >
                  <ExternalLink size={14} aria-hidden />
                  <span>{t('genesis.auth.signOutUnified')}</span>
                </button>
              </div>
            </div>,
            document.body,
          )
        : null}
    </>
  );
}
