import { useId, type ReactNode } from 'react';
import { X } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { Button } from '../../../components/ui/Button/Button';
import { Dialog } from '../../../components/ui/Dialog/Dialog';
import './Modal.css';

export type ModalSize = 'sm' | 'md' | 'lg' | 'xl';

export interface ModalProps {
  open: boolean;
  onClose: () => void;
  title: ReactNode;
  subtitle?: ReactNode;
  icon?: ReactNode;
  headerExtra?: ReactNode;
  size?: ModalSize;
  closeDisabled?: boolean;
  /** Whether clicking on the dimmed backdrop closes the modal. Defaults to true. */
  closeOnBackdrop?: boolean;
  /** Remove default padding on the body container for custom split/flush layouts. */
  bodyFlush?: boolean;
  className?: string;
  bodyClassName?: string;
  /** Custom footer element. When omitted, renders standard cancel/confirm buttons if onConfirm is provided. */
  footer?: ReactNode;
  footerLeading?: ReactNode;
  cancelLabel?: string;
  confirmLabel?: string;
  confirmVariant?: 'primary' | 'danger' | 'warning';
  confirmDisabled?: boolean;
  confirmLoading?: boolean;
  onConfirm?: () => void;
  testId?: string;
  children: ReactNode;
}

/**
 * Standardized centered full-viewport modal dialog built on top of `components/ui/Dialog`.
 * Provides unified size presets, sticky header/footer, smooth scrollable body,
 * keyboard ESC support, and semantic-token styling for reuse across Genesis modules.
 */
export function Modal({
  open,
  onClose,
  title,
  subtitle,
  icon,
  headerExtra,
  size = 'md',
  closeDisabled = false,
  closeOnBackdrop = true,
  bodyFlush = false,
  className,
  bodyClassName,
  footer,
  footerLeading,
  cancelLabel,
  confirmLabel,
  confirmVariant = 'primary',
  confirmDisabled = false,
  confirmLoading = false,
  onConfirm,
  testId = 'genesis-modal',
  children,
}: ModalProps) {
  const { t } = useTranslation();
  const titleId = useId();
  const showDefaultFooter = footer === undefined && Boolean(onConfirm);
  const hasFooter = footer !== undefined ? footer !== null : showDefaultFooter;

  return (
    <Dialog
      open={open}
      titleId={titleId}
      className={`genesis-modal genesis-modal--${size}${className ? ` ${className}` : ''}`}
      closeDisabled={closeDisabled}
      onCancel={onClose}
      onBackdropClick={closeOnBackdrop ? onClose : undefined}
    >
      {open ? (
        <div className="genesis-modal__surface" data-testid={testId}>
          <header className="genesis-modal__header" data-testid={`${testId}-header`}>
            <div className="genesis-modal__heading">
              {icon ? (
                <div className="genesis-modal__icon" aria-hidden="true">
                  {icon}
                </div>
              ) : null}
              <div className="genesis-modal__heading-copy">
                <div className="genesis-modal__title-row">
                  <h2 id={titleId} className="genesis-modal__title" data-testid={`${testId}-title`}>
                    {title}
                  </h2>
                  {headerExtra ? <div className="genesis-modal__header-extra">{headerExtra}</div> : null}
                </div>
                {subtitle ? (
                  <p className="genesis-modal__subtitle" data-testid={`${testId}-subtitle`}>
                    {subtitle}
                  </p>
                ) : null}
              </div>
            </div>
            <button
              type="button"
              className="genesis-modal__close"
              aria-label={t('common.close')}
              disabled={closeDisabled}
              onClick={onClose}
              data-testid={`${testId}-close`}
            >
              <X size={18} aria-hidden="true" />
            </button>
          </header>

          <div
            className={`genesis-modal__body${bodyFlush ? ' genesis-modal__body--flush' : ''}${
              bodyClassName ? ` ${bodyClassName}` : ''
            }`}
            data-testid={`${testId}-body`}
          >
            {children}
          </div>

          {hasFooter ? (
            <footer className="genesis-modal__footer" data-testid={`${testId}-footer`}>
              <div className="genesis-modal__footer-leading">{footerLeading}</div>
              <div className="genesis-modal__footer-actions">
                {footer !== undefined ? (
                  footer
                ) : (
                  <>
                    <Button
                      variant="secondary"
                      size="md"
                      disabled={closeDisabled || confirmLoading}
                      onClick={onClose}
                      data-testid={`${testId}-cancel`}
                    >
                      {cancelLabel ?? t('common.cancel')}
                    </Button>
                    <Button
                      variant={confirmVariant}
                      size="md"
                      loading={confirmLoading}
                      disabled={confirmDisabled}
                      onClick={onConfirm}
                      data-testid={`${testId}-confirm`}
                    >
                      {confirmLabel ?? t('common.confirm')}
                    </Button>
                  </>
                )}
              </div>
            </footer>
          ) : null}
        </div>
      ) : null}
    </Dialog>
  );
}
