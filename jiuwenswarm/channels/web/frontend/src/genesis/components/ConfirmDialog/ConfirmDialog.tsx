import type { ReactNode } from 'react';
import { AlertTriangle, Trash2 } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { Button } from '../../../components/ui/Button/Button';
import { Modal } from '../Modal/Modal';
import './ConfirmDialog.css';

export type ConfirmDialogTone = 'danger' | 'warning' | 'primary';

export interface ConfirmDialogProps {
  open: boolean;
  onClose: () => void;
  onConfirm: () => void | Promise<void>;
  title: ReactNode;
  description?: ReactNode;
  targetName?: ReactNode;
  targetBadge?: ReactNode;
  targetMeta?: ReactNode;
  note?: ReactNode;
  error?: string | null;
  tone?: ConfirmDialogTone;
  icon?: ReactNode;
  confirmLabel?: string;
  confirmLoadingLabel?: string;
  cancelLabel?: string;
  loading?: boolean;
  confirmDisabled?: boolean;
  testId?: string;
}

/**
 * Standardized confirmation dialog for destructive or high-impact actions.
 * Built on top of `genesis/components/Modal` (`<dialog>` top layer) with:
 * - Semantic tone icon badge (danger / warning / primary)
 * - Unambiguous target summary card (name + badge + metadata)
 * - Explicit consequence description + reassurance note
 * - Inline error banner on failure so the user can retry without losing context
 * - High-contrast solid danger CTA with locked backdrop/ESC while in flight
 */
export function ConfirmDialog({
  open,
  onClose,
  onConfirm,
  title,
  description,
  targetName,
  targetBadge,
  targetMeta,
  note,
  error,
  tone = 'danger',
  icon,
  confirmLabel,
  confirmLoadingLabel,
  cancelLabel,
  loading = false,
  confirmDisabled = false,
  testId = 'genesis-confirm-dialog',
}: ConfirmDialogProps) {
  const { t } = useTranslation();

  const resolvedIcon =
    icon ??
    (tone === 'danger' ? (
      <Trash2 size={18} aria-hidden="true" />
    ) : (
      <AlertTriangle size={18} aria-hidden="true" />
    ));

  const resolvedConfirmLabel =
    loading && confirmLoadingLabel
      ? confirmLoadingLabel
      : (confirmLabel ?? t('common.confirm'));

  const resolvedCancelLabel = cancelLabel ?? t('common.cancel');

  return (
    <Modal
      open={open}
      onClose={onClose}
      title={title}
      icon={resolvedIcon}
      size="sm"
      closeDisabled={loading}
      closeOnBackdrop={!loading}
      className={`genesis-confirm genesis-confirm--${tone}`}
      testId={testId}
      footer={
        <>
          <Button
            variant="secondary"
            size="md"
            disabled={loading}
            onClick={onClose}
            data-testid={`${testId}-cancel`}
          >
            {resolvedCancelLabel}
          </Button>
          <button
            type="button"
            className={`genesis-confirm__cta genesis-confirm__cta--${tone}`}
            disabled={loading || confirmDisabled}
            onClick={() => void onConfirm()}
            data-testid={`${testId}-confirm`}
          >
            {loading ? (
              <span className="genesis-confirm__spinner" aria-hidden="true" />
            ) : tone === 'danger' ? (
              <Trash2 size={14} aria-hidden="true" />
            ) : null}
            <span>{resolvedConfirmLabel}</span>
          </button>
        </>
      }
    >
      <div className="genesis-confirm__content">
        {targetName ? (
          <div className="genesis-confirm__target" data-testid={`${testId}-target`}>
            <div className="genesis-confirm__target-head">
              <strong className="genesis-confirm__target-name">
                <bdi>{targetName}</bdi>
              </strong>
              {targetBadge ? <span className="genesis-confirm__target-badge">{targetBadge}</span> : null}
            </div>
            {targetMeta ? <div className="genesis-confirm__target-meta">{targetMeta}</div> : null}
          </div>
        ) : null}

        {description ? <p className="genesis-confirm__desc">{description}</p> : null}

        {note ? <p className="genesis-confirm__note">{note}</p> : null}

        {error ? (
          <div className="genesis-confirm__error" role="alert" data-testid={`${testId}-error`}>
            <AlertTriangle size={14} aria-hidden="true" />
            <span>{error}</span>
          </div>
        ) : null}
      </div>
    </Modal>
  );
}
