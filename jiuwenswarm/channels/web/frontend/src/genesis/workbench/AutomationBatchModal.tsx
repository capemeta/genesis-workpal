import { useState } from 'react';
import { FileSpreadsheet, GitBranch, Hand, Layers, ShieldAlert, Table2, X } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import type { AutomationDatasetMeta, AutomationPreflightResult } from './workbenchApi';
import {
  buildDatasetColumnOptions,
  shortKeyFingerprint,
  suggestDatasetColumnMapping,
  validateDatasetMappingBeforeSubmit,
} from './automationAdmission';

type BatchItem = {
  id: string;
  label: string;
  op: string;
  blocked: boolean;
  parameter?: { source?: string; ref?: string };
};

function useBatchRange(steps: BatchItem[]) {
  const [start, setStart] = useState(-1);
  const [end, setEnd] = useState(-1);
  const items = start >= 0 && end >= start ? steps.slice(start, end + 1) : [];
  const valid = !!items.length && items.every(item => item.id && !item.blocked);
  return { start, end, setStart, setEnd, items, valid };
}

function BatchRange({ steps, range }: { steps: BatchItem[]; range: ReturnType<typeof useBatchRange> }) {
  const { t } = useTranslation();
  return (
    <fieldset className="wfs-field" data-testid="workbench-batch-range">
      <legend>{t('workbenchFlow.studio.repeatRange')}</legend>
      <div className="wfs-field-row">
        {(['start', 'end'] as const).map(side => (
          <label key={side}>
            {t(side === 'start' ? 'workbenchFlow.studio.rangeStart' : 'workbenchFlow.studio.rangeEnd')}
            <select value={range[side]} onChange={event => {
              const idx = Number(event.target.value);
              if (side === 'start') range.setStart(idx);
              else range.setEnd(idx);
            }}>
              <option value={-1} disabled>{t('workbenchFlow.studio.chooseStep')}</option>
              {steps.map((step, index) => (
                <option key={step.id} value={index} disabled={step.blocked}>{index + 1}. {step.label}</option>
              ))}
            </select>
          </label>
        ))}
      </div>
      {range.valid ? (
        <>
          <p>{t('workbenchFlow.studio.repeatScope', {
            onceBefore: range.start, count: range.items.length, onceAfter: steps.length - range.end - 1,
          })}</p>
          <ol start={range.start + 1}>
            {range.items.map(step => <li key={step.id}>{step.label}</li>)}
          </ol>
        </>
      ) : <p role="status">{t('workbenchFlow.studio.invalidRange')}</p>}
    </fieldset>
  );
}

interface UpgradeBatchModalProps {
  steps: BatchItem[];
  open: boolean;
  busy: boolean;
  onClose: () => void;
  onConfirm: (payload: Record<string, unknown>) => Promise<void>;
}

export function UpgradeBatchModal({ steps, open, busy, onClose, onConfirm }: UpgradeBatchModalProps) {
  const range = useBatchRange(steps);
  const { t } = useTranslation();
  const [filterHeader, setFilterHeader] = useState('');
  const [filterComparator, setFilterComparator] = useState('eq');
  const [filterValue, setFilterValue] = useState('');
  const [parameter, setParameter] = useState(false);
  const canParameterize = range.valid && range.items.length === 1 && steps.length === 1 &&
    range.items[0].op === 'data.extract_fields';
  const useParameter = canParameterize && parameter;
  const [keyHeader, setKeyHeader] = useState('');
  const [rowCss, setRowCss] = useState('tbody > tr');
  const [scope, setScope] = useState<'next_button' | 'current_page' | 'read_next' | 'read_append'>('current_page');
  const paging = useParameter && (scope === 'read_next' || scope === 'read_append');
  const paginationMode = paging || (!useParameter && scope === 'next_button') ? scope : 'current_page';
  const [maxPages, setMaxPages] = useState(500);
  const [maxRows, setMaxRows] = useState(5000);
  const [handleConfirmDialog, setHandleConfirmDialog] = useState(false);
  const [confirmButtonText, setConfirmButtonText] = useState('');
  const [error, setError] = useState<string | null>(null);

  if (!open) return null;

  const submit = async () => {
    setError(null);
    try {
      if (!range.valid) return setError(t('workbenchFlow.studio.invalidRange'));
      await onConfirm({
        step_ids: range.items.map(item => item.id),
        filter_header: filterHeader.trim(),
        filter_comparator: filterComparator,
        ...(useParameter ? { filter_parameter: true } : { filter_value: filterValue }),
        key_header: keyHeader.trim(),
        row_strategies: [{ by: 'css_safe', selector: rowCss.trim() || 'tbody > tr' }],
        pagination_mode: paginationMode,
        max_pages: paginationMode === 'current_page' ? 1 : Math.max(1, Math.min(paging ? 50 : 2000, Number(maxPages) || 1)),
        max_rows: Math.max(1, Math.min(paging ? 5000 : 20000, Number(maxRows) || 5000)),
        handle_confirm_dialog: handleConfirmDialog,
        confirm_button_text: confirmButtonText.trim() || '确定',
      });
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : t('workbenchFlow.studio.actionFailed'));
    }
  };

  return (
    <div
      className="aw-modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="wfs-batch-modal-title"
      onClick={onClose}
    >
      <div className="aw-modal" onClick={(e) => e.stopPropagation()}>
        <header className="aw-modal__header">
          <div>
            <h2 id="wfs-batch-modal-title">
              <Layers size={16} aria-hidden style={{ marginRight: '6px', verticalAlign: '-2px' }} />
              {t('workbenchFlow.studio.upgradeBatchTitle')}
            </h2>
            <p className="aw-muted">{t('workbenchFlow.studio.upgradeBatchDesc')}</p>
          </div>
          <button type="button" className="aw-icon-btn" aria-label={t('common.close')} onClick={onClose}>
            <X size={16} aria-hidden />
          </button>
        </header>

        <div className="aw-modal__body">
          <BatchRange steps={steps} range={range} />
          {error && (
            <div className="aw-banner aw-banner--danger" role="alert">
              <span>{error}</span>
            </div>
          )}

          <div className="wfs-field-row">
            <div className="wfs-field">
              <label>{t('workbenchFlow.studio.filterColumnLabel')}</label>
              <input
                type="text"
                value={filterHeader}
                placeholder={t('workbenchFlow.studio.filterColumnLabel')}
                onChange={(e) => setFilterHeader(e.target.value)}
              />
            </div>
            <div className="wfs-field">
              <label>{t('workbenchFlow.studio.filterOpLabel')}</label>
              <select value={filterComparator} onChange={(e) => setFilterComparator(e.target.value)}>
                <option value="eq">{t('workbenchFlow.studio.comp_eq')}</option>
                <option value="neq">{t('workbenchFlow.studio.comp_neq')}</option>
                <option value="contains">{t('workbenchFlow.studio.comp_contains')}</option>
                <option value="not_contains">{t('workbenchFlow.studio.comp_not_contains')}</option>
                <option value="is_empty">{t('workbenchFlow.studio.comp_is_empty')}</option>
                <option value="not_empty">{t('workbenchFlow.studio.comp_not_empty')}</option>
                <option value="gt">{t('workbenchFlow.studio.comp_gt')}</option>
                <option value="lt">{t('workbenchFlow.studio.comp_lt')}</option>
              </select>
            </div>
            {filterComparator !== 'is_empty' && filterComparator !== 'not_empty' && (
              <div className="wfs-field">
                {canParameterize && (
                  <label>
                    <input type="checkbox" checked={useParameter} onChange={event => {
                      setParameter(event.currentTarget.checked);
                      setScope('current_page');
                      setHandleConfirmDialog(false);
                    }} />
                    {t('workbenchFlow.studio.filterParameter')}
                  </label>
                )}
                {!useParameter && <label>{t('workbenchFlow.studio.filterValueLabel')}</label>}
                <input
                  type="text"
                  value={useParameter ? '' : filterValue}
                  disabled={useParameter}
                  placeholder={t('workbenchFlow.studio.filterValueLabel')}
                  onChange={(e) => setFilterValue(e.target.value)}
                />
              </div>
            )}
          </div>

          <div className="wfs-field-row">
            <div className="wfs-field">
              <label>{t('workbenchFlow.studio.keyColumnLabel')}</label>
              <input
                type="text"
                value={keyHeader}
                placeholder={t('workbenchFlow.studio.keyColumnPlaceholder')}
                onChange={(e) => setKeyHeader(e.target.value)}
              />
            </div>
            <div className="wfs-field">
              <label>{t('workbenchFlow.studio.rowSelectorLabel')}</label>
              <input
                type="text"
                className="aw-mono"
                value={rowCss}
                onChange={(e) => setRowCss(e.target.value)}
              />
            </div>
          </div>

          <div className="wfs-field-row">
            <div className="wfs-field">
              <label>{t('workbenchFlow.studio.paginationScopeLabel')}</label>
              <select
                value={paginationMode}
                onChange={e => {
                  setScope(e.target.value as typeof scope);
                  if (useParameter && e.target.value !== 'current_page') {
                    setMaxPages(20);
                    setMaxRows(rows => Math.min(5000, rows));
                  }
                }}
              >
                {useParameter ? <>
                  <option value="read_next">{t('workbenchFlow.studio.readNext')}</option>
                  <option value="read_append">{t('workbenchFlow.studio.readAppend')}</option>
                </> : <option value="next_button">{t('workbenchFlow.studio.paginationNextBtn')}</option>}
                <option value="current_page">{t('workbenchFlow.studio.paginationCurrentOnly')}</option>
              </select>
            </div>
            <div className="wfs-field">
              <label>{t('workbenchFlow.studio.maxPagesLabel')}</label>
              <input
                type="number"
                min={1}
                max={paging ? 50 : 2000}
                value={paginationMode === 'current_page' ? 1 : maxPages}
                disabled={paginationMode === 'current_page'}
                onChange={(e) => setMaxPages(Number(e.target.value))}
              />
            </div>
            <div className="wfs-field">
              <label>{t('workbenchFlow.studio.maxRowsLabel')}</label>
              <input
                type="number"
                min={1}
                max={paging ? 5000 : 20000}
                value={maxRows}
                onChange={(e) => setMaxRows(Number(e.target.value))}
              />
            </div>
          </div>

          <label className="wfs-checkbox-line">
            <input
              type="checkbox"
              disabled={useParameter}
              checked={handleConfirmDialog}
              onChange={(e) => setHandleConfirmDialog(e.target.checked)}
            />
            <span>{t('workbenchFlow.studio.autoConfirmDialogLabel')}</span>
            {handleConfirmDialog && (
              <input
                type="text"
                style={{ width: '96px', marginLeft: '8px' }}
                value={confirmButtonText}
                onChange={(e) => setConfirmButtonText(e.target.value)}
              />
            )}
          </label>

          <footer className="aw-modal__footer">
            <button type="button" className="aw-btn aw-btn--secondary" disabled={busy} onClick={onClose}>
              {t('common.cancel')}
            </button>
            <button
              type="button"
              className="aw-btn aw-btn--primary"
              disabled={busy || !range.valid || (useParameter && (
                !filterHeader.trim() || !keyHeader.trim() || (paging && (
                  !Number.isInteger(maxPages) || maxPages < 1 || maxPages > 50 ||
                  !Number.isInteger(maxRows) || maxRows < 1 || maxRows > 5000
                )) ||
                handleConfirmDialog || !['eq', 'neq'].includes(filterComparator)
              ))}
              data-testid="workbench-upgrade-batch-submit"
              onClick={() => void submit()}
            >
              {t('workbenchFlow.studio.upgradeBatchConfirmBtn')}
            </button>
          </footer>
        </div>
      </div>
    </div>
  );
}

interface ExecuteConfirmModalProps {
  preflight: AutomationPreflightResult | null;
  tabTitle?: string;
  isResume?: boolean;
  busy: boolean;
  onClose: () => void;
  onConfirm: (preflight: AutomationPreflightResult) => Promise<void>;
}

export function ExecuteConfirmModal({
  preflight,
  tabTitle,
  isResume = false,
  busy,
  onClose,
  onConfirm,
}: ExecuteConfirmModalProps) {
  const { t } = useTranslation();
  if (!preflight) return null;

  const dryCount = preflight.trial_evidence?.dry_run_count ?? 0;
  const trialCount = preflight.trial_evidence?.sample_trial_count ?? 0;
  const isTrial = preflight.execution_mode === 'sample_trial';
  const approvedKeys = preflight.approved_keys ?? [];
  const totalCount = preflight.total ?? approvedKeys.length;
  const priorConfirmed = preflight.prior_confirmed ?? 0;
  const hasApproved = approvedKeys.length > 0;
  const titleKey = isResume
    ? 'workbenchFlow.studio.resumeConfirmTitle'
    : isTrial
      ? 'workbenchFlow.studio.trialConfirmTitle'
      : 'workbenchFlow.studio.executeConfirmTitle';
  const descKey = isResume
    ? 'workbenchFlow.studio.resumeConfirmDesc'
    : isTrial
      ? 'workbenchFlow.studio.trialConfirmDesc'
      : 'workbenchFlow.studio.executeConfirmDesc';
  const submitKey = isResume
    ? 'workbenchFlow.studio.resumeConfirmSubmitBtn'
    : isTrial
      ? 'workbenchFlow.studio.trialConfirmSubmitBtn'
      : 'workbenchFlow.studio.executeConfirmSubmitBtn';

  return (
    <div
      className="aw-modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="wfs-exec-confirm-title"
      onClick={onClose}
    >
      <div className="aw-modal" onClick={(e) => e.stopPropagation()}>
        <header className="aw-modal__header">
          <div>
            <h2 id="wfs-exec-confirm-title">
              <ShieldAlert size={16} aria-hidden style={{ marginRight: '6px', verticalAlign: '-2px' }} />
              {t(titleKey)}
            </h2>
            <p className="aw-muted">{t(descKey)}</p>
          </div>
          <button type="button" className="aw-icon-btn" aria-label={t('common.close')} onClick={onClose}>
            <X size={16} aria-hidden />
          </button>
        </header>

        <div className="aw-modal__body">
          <div className="wfs-kv">
            <span className="wfs-kv__k">{t('workbenchFlow.studio.stepNameLabel')}</span>
            <span className="wfs-kv__v">
              {preflight.name} · r{preflight.revision}
            </span>
          </div>
          <div className="wfs-kv">
            <span className="wfs-kv__k">{t('workbenchFlow.app')}</span>
            <span className="wfs-kv__v">
              {tabTitle || preflight.expected_origin || '-'}
            </span>
          </div>
          <div className="wfs-kv">
            <span className="wfs-kv__k">{t('workbenchFlow.studio.executeScopeLabel')}</span>
            <span className="wfs-kv__v aw-tabular" data-testid="workbench-preflight-scope-summary">
              {t('workbenchFlow.studio.executeScopeSummary', {
                total: totalCount,
                prior: priorConfirmed,
                approved: approvedKeys.length,
              })}
            </span>
          </div>
          <div className="wfs-kv">
            <span className="wfs-kv__k">{t('workbenchFlow.studio.approvedKeysLabel')}</span>
            <span className="wfs-kv__v aw-mono" data-testid="workbench-preflight-approved-keys">
              {hasApproved
                ? `${approvedKeys.slice(0, 6).map(shortKeyFingerprint).join(', ')}${
                    approvedKeys.length > 6
                      ? ` ${t('workbenchFlow.studio.approvedKeysMore', { count: approvedKeys.length - 6 })}`
                      : ''
                  }`
                : t('workbenchFlow.studio.approvedKeysEmpty')}
            </span>
          </div>
          <div className="wfs-kv">
            <span className="wfs-kv__k">{t('workbenchFlow.studio.executeLimitsLabel')}</span>
            <span className="wfs-kv__v aw-tabular">
              ≤ {preflight.max_pages} / {preflight.max_rows}
            </span>
          </div>
          <div className="wfs-kv">
            <span className="wfs-kv__k">{t('workbenchFlow.studio.trialEvidenceLabel')}</span>
            <span className="wfs-kv__v aw-tabular">
              {t('workbenchFlow.studio.trialEvidenceSummary', { dry: dryCount, trial: trialCount })}
            </span>
          </div>

          <div className="aw-banner aw-banner--warn" role="status">
            <span>{t(isTrial ? 'workbenchFlow.studio.trialMaskNotice' : 'workbenchFlow.studio.executeMaskNotice')}</span>
          </div>

          <footer className="aw-modal__footer">
            <button type="button" className="aw-btn aw-btn--secondary" disabled={busy} onClick={onClose}>
              {t('common.cancel')}
            </button>
            <button
              type="button"
              className="aw-btn aw-btn--primary"
              disabled={busy || !hasApproved}
              data-testid="workbench-execute-confirm-submit"
              onClick={() => void onConfirm(preflight)}
            >
              {busy ? t('workbenchFlow.studio.runningBatchBtn') : t(submitKey)}
            </button>
          </footer>
        </div>
      </div>
    </div>
  );
}

interface InsertHumanPauseModalProps {
  open: boolean;
  busy: boolean;
  parentLoopId?: string;
  onClose: () => void;
  onConfirm: (payload: Record<string, unknown>) => Promise<void>;
}

export function InsertHumanPauseModal({ open, busy, parentLoopId, onClose, onConfirm }: InsertHumanPauseModalProps) {
  const { t } = useTranslation();
  const [instruction, setInstruction] = useState('请手动完成图形验证码或 UKey 签章，完成后点击「我已完成，继续执行」');
  const [error, setError] = useState<string | null>(null);

  if (!open) return null;

  const submit = async () => {
    setError(null);
    try {
      await onConfirm({
        ...(parentLoopId ? { parent_loop_id: parentLoopId } : {}),
        instruction: instruction.trim(),
        reason_code: 'manual_verification',
      });
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : t('workbenchFlow.studio.actionFailed'));
    }
  };

  return (
    <div
      className="aw-modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="wfs-human-pause-title"
      onClick={onClose}
    >
      <div className="aw-modal" onClick={(e) => e.stopPropagation()}>
        <header className="aw-modal__header">
          <div>
            <h2 id="wfs-human-pause-title">
              <Hand size={16} aria-hidden style={{ marginRight: '6px', verticalAlign: '-2px' }} />
              {t('workbenchFlow.studio.insertHumanPauseTitle')}
            </h2>
            <p className="aw-muted">{t('workbenchFlow.studio.insertHumanPauseDesc')}</p>
          </div>
          <button type="button" className="aw-icon-btn" aria-label={t('common.close')} onClick={onClose}>
            <X size={16} aria-hidden />
          </button>
        </header>

        <div className="aw-modal__body">
          {error && (
            <div className="aw-banner aw-banner--danger" role="alert">
              <span>{error}</span>
            </div>
          )}
          <div className="wfs-field">
            <label>{t('workbenchFlow.studio.humanPauseInstructionLabel')}</label>
            <input
              type="text"
              maxLength={200}
              value={instruction}
              onChange={(e) => setInstruction(e.target.value)}
            />
          </div>
          <footer className="aw-modal__footer">
            <button type="button" className="aw-btn aw-btn--secondary" disabled={busy} onClick={onClose}>
              {t('common.cancel')}
            </button>
            <button
              type="button"
              className="aw-btn aw-btn--primary"
              disabled={busy || !instruction.trim()}
              data-testid="workbench-insert-human-pause-submit"
              onClick={() => void submit()}
            >
              {t('workbenchFlow.studio.insertHumanPauseConfirmBtn')}
            </button>
          </footer>
        </div>
      </div>
    </div>
  );
}

interface InsertIfModalProps {
  open: boolean;
  busy: boolean;
  parentLoopId?: string;
  onClose: () => void;
  onConfirm: (payload: Record<string, unknown>) => Promise<void>;
}

export function InsertIfModal({ open, busy, parentLoopId, onClose, onConfirm }: InsertIfModalProps) {
  const { t } = useTranslation();
  const [condKind, setCondKind] = useState<'element_exists' | 'cell_compare'>('element_exists');
  const [targetLabel, setTargetLabel] = useState('确认弹窗');
  const [colHeader, setColHeader] = useState('状态');
  const [comparator, setComparator] = useState('eq');
  const [val, setVal] = useState('待提交');
  const [actionLabel, setActionLabel] = useState('确定');
  const [error, setError] = useState<string | null>(null);

  if (!open) return null;

  const submit = async () => {
    setError(null);
    try {
      await onConfirm({
        ...(parentLoopId ? { parent_loop_id: parentLoopId } : {}),
        condition_kind: condKind,
        target_label: targetLabel.trim(),
        column_header: colHeader.trim(),
        comparator,
        value: val,
        action_label: actionLabel.trim() || '确定',
      });
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : t('workbenchFlow.studio.actionFailed'));
    }
  };

  return (
    <div
      className="aw-modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="wfs-if-modal-title"
      onClick={onClose}
    >
      <div className="aw-modal" onClick={(e) => e.stopPropagation()}>
        <header className="aw-modal__header">
          <div>
            <h2 id="wfs-if-modal-title">
              <GitBranch size={16} aria-hidden style={{ marginRight: '6px', verticalAlign: '-2px' }} />
              {t('workbenchFlow.studio.insertIfTitle')}
            </h2>
            <p className="aw-muted">{t('workbenchFlow.studio.insertIfDesc')}</p>
          </div>
          <button type="button" className="aw-icon-btn" aria-label={t('common.close')} onClick={onClose}>
            <X size={16} aria-hidden />
          </button>
        </header>

        <div className="aw-modal__body">
          {error && (
            <div className="aw-banner aw-banner--danger" role="alert">
              <span>{error}</span>
            </div>
          )}

          <div className="wfs-field">
            <label>{t('workbenchFlow.studio.condTypeLabel')}</label>
            <select
              value={condKind}
              onChange={(e) => setCondKind(e.target.value as 'element_exists' | 'cell_compare')}
            >
              <option value="element_exists">{t('workbenchFlow.studio.condTypeElementExists')}</option>
              <option value="cell_compare">{t('workbenchFlow.studio.condTypeCellCompare')}</option>
            </select>
          </div>

          {condKind === 'element_exists' ? (
            <div className="wfs-field">
              <label>{t('workbenchFlow.studio.condElementLabel')}</label>
              <input type="text" value={targetLabel} onChange={(e) => setTargetLabel(e.target.value)} />
            </div>
          ) : (
            <div className="wfs-field-row">
              <div className="wfs-field">
                <label>{t('workbenchFlow.studio.filterColumnLabel')}</label>
                <input type="text" value={colHeader} onChange={(e) => setColHeader(e.target.value)} />
              </div>
              <div className="wfs-field">
                <label>{t('workbenchFlow.studio.filterOpLabel')}</label>
                <select value={comparator} onChange={(e) => setComparator(e.target.value)}>
                  <option value="eq">{t('workbenchFlow.studio.comp_eq')}</option>
                  <option value="neq">{t('workbenchFlow.studio.comp_neq')}</option>
                  <option value="contains">{t('workbenchFlow.studio.comp_contains')}</option>
                </select>
              </div>
              <div className="wfs-field">
                <label>{t('workbenchFlow.studio.filterValueLabel')}</label>
                <input type="text" value={val} onChange={(e) => setVal(e.target.value)} />
              </div>
            </div>
          )}

          <div className="wfs-field">
            <label>{t('workbenchFlow.studio.thenClickLabel')}</label>
            <input type="text" value={actionLabel} onChange={(e) => setActionLabel(e.target.value)} />
          </div>

          <footer className="aw-modal__footer">
            <button type="button" className="aw-btn aw-btn--secondary" disabled={busy} onClick={onClose}>
              {t('common.cancel')}
            </button>
            <button
              type="button"
              className="aw-btn aw-btn--primary"
              disabled={busy}
              data-testid="workbench-insert-if-submit"
              onClick={() => void submit()}
            >
              {t('workbenchFlow.studio.insertIfConfirmBtn')}
            </button>
          </footer>
        </div>
      </div>
    </div>
  );
}

interface UpgradeDatasetModalProps {
  steps: BatchItem[];
  runtime?: boolean;
  open: boolean;
  busy: boolean;
  formFields: Array<{ stepId: string; label: string }>;
  onClose: () => void;
  onUpload: (file: { filename: string; content_base64: string; max_rows: number }) => Promise<AutomationDatasetMeta>;
  onConfirm: (payload: Record<string, unknown>, meta: AutomationDatasetMeta) => Promise<void>;
}

function arrayBufferToBase64(buffer: ArrayBuffer): string {
  const bytes = new Uint8Array(buffer);
  let binary = '';
  const chunkSize = 0x8000;
  for (let i = 0; i < bytes.length; i += chunkSize) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunkSize));
  }
  return btoa(binary);
}

export function UpgradeDatasetModal({
  runtime = false,
  steps,
  open,
  busy,
  formFields,
  onClose,
  onUpload,
  onConfirm,
}: UpgradeDatasetModalProps) {
  const { t } = useTranslation();
  const range = useBatchRange(steps);
  const selected = runtime ? formFields : range.items
    .filter(item => item.parameter?.source === 'input')
    .map(item => ({ stepId: item.id, label: item.label }));
  const [dataset, setDataset] = useState<AutomationDatasetMeta | null>(null);
  const [dynamic, setDynamic] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [mapping, setMapping] = useState<Record<string, string>>({});
  const [keyHeader, setKeyHeader] = useState('');
  const [maxRows, setMaxRows] = useState(5000);
  const [error, setError] = useState<string | null>(null);

  if (!open) return null;

  const handleFileChange = async (file: File | null) => {
    if (!file) return;
    setError(null);
    setDataset(null);
    setUploading(true);
    try {
      const buf = await file.arrayBuffer();
      const meta = await onUpload({
        filename: file.name,
        content_base64: arrayBufferToBase64(buf),
        max_rows: Math.max(1, Math.min(20000, maxRows)),
      });
      if (meta.truncated) {
        setError(t('workbenchFlow.studio.datasetIncomplete'));
        return;
      }
      setDataset(meta);
      // G5-07: Only pre-select unique exact-name matches; never auto-map substring/positional or default first key column.
      setMapping(suggestDatasetColumnMapping(runtime ? formFields : steps
        .filter(item => item.parameter?.source === 'input')
        .map(item => ({ stepId: item.id, label: item.label })), meta));
      setKeyHeader('');
    } catch (err) {
      setError(err instanceof Error ? err.message : t('workbenchFlow.studio.actionFailed'));
    } finally {
      setUploading(false);
    }
  };

  const columnOptions = dataset
    ? buildDatasetColumnOptions(dataset, (letter) => t('workbenchFlow.studio.datasetColLetterSuffix', { col: letter }))
    : [];

  const submit = async () => {
    if (!runtime && !range.valid) return setError(t('workbenchFlow.studio.invalidRange'));
    const scopedMapping = Object.fromEntries(selected
      .filter(field => mapping[field.stepId])
      .map(field => [field.stepId, mapping[field.stepId]]));
    const check = validateDatasetMappingBeforeSubmit(selected, scopedMapping, keyHeader, dataset);
    if (!check.ok) {
      if (check.code === 'DATASET_REQUIRED') {
        setError(t('workbenchFlow.studio.datasetUploadRequired'));
      } else if (check.code === 'KEY_COLUMN_REQUIRED') {
        setError(t('workbenchFlow.studio.datasetKeyRequired'));
      } else {
        setError(t('workbenchFlow.studio.datasetMappingInvalid'));
      }
      return;
    }
    if (!dataset) return;
    setError(null);
    try {
      await onConfirm({
        ...(!dynamic ? { dataset_id: dataset.dataset_id } : {}),
        dataset_filename: dataset.filename,
        ...(!runtime ? { step_ids: range.items.map(item => item.id) } : {}),
        field_mapping: scopedMapping,
        key_header: keyHeader.trim(),
        max_rows: Math.max(1, Math.min(20000, Number(maxRows) || 5000)),
      }, dataset);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : t('workbenchFlow.studio.actionFailed'));
    }
  };

  return (
    <div
      className="aw-modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="wfs-dataset-modal-title"
      onClick={onClose}
    >
      <div className="aw-modal" onClick={(e) => e.stopPropagation()}>
        <header className="aw-modal__header">
          <div>
            <h2 id="wfs-dataset-modal-title">
              <FileSpreadsheet size={16} aria-hidden style={{ marginRight: '6px', verticalAlign: '-2px' }} />
              {t(runtime ? 'workbenchFlow.studio.bindUpload' : 'workbenchFlow.studio.upgradeDatasetTitle')}
            </h2>
            <p className="aw-muted">{t('workbenchFlow.studio.upgradeDatasetDesc')}</p>
          </div>
          <button type="button" className="aw-icon-btn" aria-label={t('common.close')} onClick={onClose}>
            <X size={16} aria-hidden />
          </button>
        </header>

        <div className="aw-modal__body">
          {error && (
            <div className="aw-banner aw-banner--danger" role="alert">
              <span>{error}</span>
            </div>
          )}
          <div className="wfs-field">
            {!runtime && <BatchRange steps={steps} range={range} />}
            <label>{t('workbenchFlow.studio.datasetFileLabel')}</label>
            <input
              type="file"
              accept=".xlsx,.csv"
              disabled={uploading || busy}
              data-testid="workbench-dataset-file-input"
              onChange={(e) => void handleFileChange(e.target.files?.[0] ?? null)}
            />
          </div>

          {!runtime && (
            <label className="wfs-field-row">
              <input type="checkbox" checked={dynamic} onChange={event => setDynamic(event.target.checked)} />
              {t('workbenchFlow.studio.runtimeUpload')}
            </label>
          )}
          {dataset && (
            <>
              <div className="aw-banner aw-banner--info" role="status">
                <span>
                  {t('workbenchFlow.studio.datasetParsedSummary', {
                    filename: dataset.filename,
                    rows: dataset.row_count,
                    cols: dataset.headers.length,
                  })}
                </span>
              </div>

              {selected.length > 0 && (
                <div className="wfs-field">
                  <label>{t('workbenchFlow.studio.datasetMappingLabel')}</label>
                  <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
                    {selected.map((f) => (
                      <div key={f.stepId} className="wfs-field-row" style={{ alignItems: 'center' }}>
                        <span style={{ fontSize: '12px', flex: 1 }}>{f.label}</span>
                        <select
                          style={{ flex: 1 }}
                          value={mapping[f.stepId] ?? ''}
                          onChange={(e) => setMapping((prev) => ({ ...prev, [f.stepId]: e.target.value }))}
                        >
                          <option value="">{t(runtime ? 'workbenchFlow.studio.datasetRequiredColumn' : 'workbenchFlow.studio.datasetSkipCol')}</option>
                          {columnOptions.map((opt) => (
                            <option key={opt.storage_key} value={opt.storage_key}>
                              {opt.display_label}
                            </option>
                          ))}
                        </select>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              <div className="wfs-field-row">
                <div className="wfs-field">
                  <label>{t('workbenchFlow.studio.datasetKeyRequired')}</label>
                  <select data-testid="workbench-dataset-key" value={keyHeader} onChange={(e) => setKeyHeader(e.target.value)}>
                    <option value="">{t('workbenchFlow.studio.datasetKeySelectPlaceholder')}</option>
                    {columnOptions.map((opt) => (
                      <option key={opt.storage_key} value={opt.storage_key}>
                        {opt.display_label}
                      </option>
                    ))}
                  </select>
                </div>
                <div className="wfs-field">
                  <label>{t('workbenchFlow.studio.maxRowsLabel')}</label>
                  <input
                    type="number"
                    min={1}
                    max={20000}
                    value={maxRows}
                    onChange={(e) => setMaxRows(Number(e.target.value))}
                  />
                </div>
              </div>
            </>
          )}

          <footer className="aw-modal__footer">
            <button type="button" className="aw-btn aw-btn--secondary" disabled={busy || uploading} onClick={onClose}>
              {t('common.cancel')}
            </button>
            <button
              type="button"
              className="aw-btn aw-btn--primary"
              disabled={busy || uploading || !dataset || !keyHeader ||
                (runtime ? selected.some(field => !mapping[field.stepId]) : !range.valid)}
              data-testid="workbench-upgrade-dataset-submit"
              onClick={() => void submit()}
            >
              {t(runtime ? 'workbenchFlow.studio.bindUpload' : 'workbenchFlow.studio.upgradeDatasetConfirmBtn')}
            </button>
          </footer>
        </div>
      </div>
    </div>
  );
}

interface InsertExtractModalProps {
  open: boolean;
  busy: boolean;
  parentLoopId?: string;
  withinRow?: boolean;
  onClose: () => void;
  onConfirm: (payload: Record<string, unknown>) => Promise<void>;
}

export function InsertExtractModal({ open, busy, parentLoopId, withinRow, onClose, onConfirm }: InsertExtractModalProps) {
  const { t } = useTranslation();
  const [label, setLabel] = useState('受理编号');
  const [selector, setSelector] = useState('.detail-value');
  const [extractMode, setExtractMode] = useState<'text' | 'value'>('text');
  const [required, setRequired] = useState(false);
  const [rowScoped, setRowScoped] = useState(false);
  const [sourceRole, setSourceRole] = useState<'orders' | 'finance' | ''>('');
  const [selectors, setSelectors] = useState<Record<string, string>>({});
  const projection = sourceRole ? ['order_id', sourceRole === 'orders' ? 'order_amount' : 'posted_amount',
    'currency', 'as_of', 'entity'] : [];
  const mapped = projection.map(alias => selectors[alias]?.trim());
  const validProjection = mapped.every(Boolean) && new Set(mapped).size === mapped.length;
  const [error, setError] = useState<string | null>(null);

  if (!open) return null;

  const submit = async () => {
    setError(null);
    if (sourceRole ? !validProjection : !label.trim()) return;
    try {
      await onConfirm({
        ...(parentLoopId ? { parent_loop_id: parentLoopId } : {}),
        fields: sourceRole ? projection.map(alias => ({
          alias, label: t(`workbenchFlow.studio.checkFields.${alias}`), within_row: true,
          selector: selectors[alias].trim(), extract: 'text', required: true,
        })) : [
          {
            label: label.trim(),
            selector: selector.trim(),
            extract: extractMode,
            required,
            ...(withinRow || (!parentLoopId && rowScoped) ? { within_row: true } : {}),
          },
        ],
      });
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : t('workbenchFlow.studio.actionFailed'));
    }
  };

  return (
    <div
      className="aw-modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="wfs-extract-modal-title"
      onClick={onClose}
    >
      <div className="aw-modal" onClick={(e) => e.stopPropagation()}>
        <header className="aw-modal__header">
          <div>
            <h2 id="wfs-extract-modal-title">
              <Table2 size={16} aria-hidden style={{ marginRight: '6px', verticalAlign: '-2px' }} />
              {t('workbenchFlow.studio.insertExtractTitle')}
            </h2>
            <p className="aw-muted">{t('workbenchFlow.studio.insertExtractDesc')}</p>
          </div>
          <button type="button" className="aw-icon-btn" aria-label={t('common.close')} onClick={onClose}>
            <X size={16} aria-hidden />
          </button>
        </header>

        <div className="aw-modal__body">
          {error && (
            <div className="aw-banner aw-banner--danger" role="alert">
              <span>{error}</span>
            </div>
          )}
          {!parentLoopId && !withinRow && <label className="wfs-field">
            {t('workbenchFlow.studio.checkSource')}
            <select value={sourceRole} onChange={e => setSourceRole(e.target.value as typeof sourceRole)}>
              <option value="">{t('workbenchFlow.studio.extractFieldLabel')}</option>
              <option value="orders">{t('workbenchFlow.studio.checkOrders')}</option>
              <option value="finance">{t('workbenchFlow.studio.checkFinance')}</option>
            </select>
          </label>}
          {sourceRole ? <>
            <p className="aw-muted">{t('workbenchFlow.studio.checkAuthorHint')}</p>
            {projection.map(alias => <label className="wfs-field" key={alias}>
              {t(`workbenchFlow.studio.checkFields.${alias}`)}
              <input type="text" className="aw-mono" maxLength={200} value={selectors[alias] ?? ''}
                onChange={e => setSelectors({ ...selectors, [alias]: e.target.value })} />
            </label>)}
          </> : <>
          <div className="wfs-field">
            <label>{t('workbenchFlow.studio.extractFieldLabel')}</label>
            <input type="text" maxLength={48} value={label} onChange={(e) => setLabel(e.target.value)} />
          </div>
          <div className="wfs-field-row">
            <div className="wfs-field">
              <label>{t('workbenchFlow.studio.extractSelectorLabel')}</label>
              <input
                type="text"
                className="aw-mono"
                maxLength={200}
                value={selector}
                onChange={(e) => setSelector(e.target.value)}
              />
            </div>
            <div className="wfs-field">
              <label>{t('workbenchFlow.studio.extractModeLabel')}</label>
              <select value={extractMode} onChange={(e) => setExtractMode(e.target.value as 'text' | 'value')}>
                <option value="text">{t('workbenchFlow.studio.extractModeText')}</option>
                <option value="value">{t('workbenchFlow.studio.extractModeValue')}</option>
              </select>
            </div>
          </div>

          <div className="wfs-field">
            {!parentLoopId && (
              <label className="wfs-checkbox-label">
                <input type="checkbox" checked={rowScoped} onChange={event => setRowScoped(event.currentTarget.checked)} />
                {t('workbenchFlow.studio.extractRowScope')}
              </label>
            )}
            <label className="wfs-checkbox-label">
              <input
                type="checkbox"
                checked={required}
                data-testid="workbench-extract-required-checkbox"
                onChange={(e) => setRequired(e.target.checked)}
              />
              <span>{t('workbenchFlow.studio.extractRequiredLabel')}</span>
            </label>
            <p className="aw-muted">{t('workbenchFlow.studio.extractRequiredHint')}</p>
          </div>
          </>}

          <footer className="aw-modal__footer">
            <button type="button" className="aw-btn aw-btn--secondary" disabled={busy} onClick={onClose}>
              {t('common.cancel')}
            </button>
            <button
              type="button"
              className="aw-btn aw-btn--primary"
              disabled={busy || (sourceRole ? !validProjection : !label.trim())}
              data-testid="workbench-insert-extract-submit"
              onClick={() => void submit()}
            >
              {t('workbenchFlow.studio.insertExtractConfirmBtn')}
            </button>
          </footer>
        </div>
      </div>
    </div>
  );
}
