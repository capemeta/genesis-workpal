import { useEffect, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { useTranslation } from 'react-i18next';
import { Maximize2, Minimize2, X } from 'lucide-react';

interface WorkbenchArtifactLightboxProps {
  open: boolean;
  title: string;
  subtitle?: string;
  leadingIcon?: ReactNode;
  headerActions?: ReactNode;
  variant?: 'default' | 'file';
  allowFullscreen?: boolean;
  overlayReady?: boolean;
  onClose: () => void;
  children: ReactNode;
}

export function WorkbenchArtifactLightbox({
  open,
  title,
  subtitle,
  leadingIcon,
  headerActions,
  variant = 'default',
  allowFullscreen = false,
  overlayReady = true,
  onClose,
  children,
}: WorkbenchArtifactLightboxProps) {
  const { t } = useTranslation();
  const [fullscreen, setFullscreen] = useState(false);

  useEffect(() => {
    if (!open) {
      setFullscreen(false);
      return;
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        onClose();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, onClose]);

  if (!open) return null;

  const isFile = variant === 'file';
  const dialog = (
    <div
      className={`gwb-lightbox-mask${isFile && fullscreen ? ' gwb-lightbox-mask--fullscreen' : ''}`}
      role="dialog"
      aria-modal="true"
      aria-label={title}
      data-testid="workbench-artifact-lightbox"
      data-variant={variant}
      data-overlay-ready={overlayReady ? '1' : '0'}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div
        className={`gwb-lightbox-card${isFile ? ' gwb-lightbox-card--file' : ''}${fullscreen ? ' is-fullscreen' : ''}`}
      >
        <div className="gwb-lightbox-head">
          <div className="gwb-lightbox-head__main">
            {leadingIcon ? <span className="gwb-lightbox-head__icon">{leadingIcon}</span> : null}
            <div className="gwb-lightbox-head__text">
              <h3 className="gwb-lightbox-head__title" title={title}>
                {title}
              </h3>
              {subtitle ? (
                <span className="gwb-lightbox-head__sub" title={subtitle}>
                  {subtitle}
                </span>
              ) : null}
            </div>
          </div>
          <div className="gwb-lightbox-head__actions">
            {headerActions}
            {allowFullscreen ? (
              <button
                type="button"
                className="gwb-icon-btn"
                data-testid="workbench-artifact-lightbox-fullscreen"
                title={fullscreen ? t('workbenchLightbox.exitFullscreen') : t('workbenchLightbox.fullscreen')}
                aria-label={fullscreen ? t('workbenchLightbox.exitFullscreen') : t('workbenchLightbox.fullscreen')}
                onClick={() => setFullscreen((prev) => !prev)}
              >
                {fullscreen ? <Minimize2 size={15} /> : <Maximize2 size={15} />}
              </button>
            ) : null}
            <button
              type="button"
              className="gwb-icon-btn"
              data-testid="workbench-artifact-lightbox-close"
              title={t('workbenchLightbox.close')}
              aria-label={t('workbenchLightbox.close')}
              onClick={onClose}
            >
              <X size={16} />
            </button>
          </div>
        </div>
        <div className={`gwb-lightbox-body${isFile ? ' gwb-lightbox-body--file' : ''}`}>{children}</div>
      </div>
    </div>
  );

  return typeof document !== 'undefined' ? createPortal(dialog, document.body) : dialog;
}
