import type { ReactNode } from 'react';
import type { TFunction } from 'i18next';
import type { WorkbenchAssistantMessage } from './types';

interface Props {
  item: NonNullable<WorkbenchAssistantMessage['collections']>[number];
  history: boolean;
  recovered?: boolean;
  t: TFunction;
  onPage?: () => void;
  onDraft?: (text: string) => void;
  headerAction?: ReactNode;
  turnId?: string;
  diagCopyAction?: ReactNode;
}

export function isCollectionItemVerified(
  item: NonNullable<WorkbenchAssistantMessage['collections']>[number],
  history: boolean,
): boolean {
  const c = item.coverage;
  const issues = Array.isArray(c.issues) ? c.issues.filter((v) => typeof v === 'string').slice(0, 12) : [];
  const reasons = [...new Set([c.reason || '', ...issues].filter((code) => /^[A-Z][A-Z_0-9]{0,63}$/.test(code)))];
  const countsAgree =
    Number.isSafeInteger(c.captured_rows) &&
    (c.captured_rows ?? -1) >= 0 &&
    c.distinct_keys === c.captured_rows &&
    !c.duplicate_keys &&
    !c.missing_keys &&
    (c.expected_rows === undefined || c.expected_rows === c.captured_rows);
  const fieldsLost = Boolean(c.fields && c.fields.status !== 'complete');
  return Boolean(
    !history &&
    !c.limits &&
    !c.preview &&
    c.recovery !== 'split' &&
    c.status === 'complete' &&
    c.snapshot_verified === true &&
    c.channel === 'api_capture' &&
    !reasons.length &&
    !c.consistency &&
    !fieldsLost &&
    countsAgree &&
    c.duplicate_keys === 0 &&
    c.missing_keys === 0 &&
    (c.captured_pages ?? 0) > 0,
  );
}

const CLEAN_OBSERVED_REASONS = new Set([
  'FULL_SCOPE_UNVERIFIED',
  'COLLECTION_KEY_REQUIRED',
  'COLLECTION_SCOPE_REQUIRED',
]);

export function isCollectionItemCleanObserved(
  item: NonNullable<WorkbenchAssistantMessage['collections']>[number],
  history: boolean,
): boolean {
  if (history) return false;
  const c = item.coverage;
  if (c.status !== 'unknown' || c.limits || c.issue || c.mode || c.conflicting_page !== undefined ||
      (c.recovery && ['access', 'manual', 'split', 'retry', 'space', 'wait'].includes(c.recovery)) ||
      (c.issues != null && !Array.isArray(c.issues)) ||
      c.conflicting_rows !== undefined || c.duplicate_keys || c.missing_keys ||
      c.consistency === 'changed' || c.previous_rows === 'changed' ||
      (c.issues || []).some((code) => !CLEAN_OBSERVED_REASONS.has(code))) return false;
  if (c.reason === 'CALCULATION_UNVERIFIED') {
    return c.observed_calculation === true && !c.issues?.length && !c.channel &&
      !c.fields && c.traversal !== 'interrupted';
  }
  const issues = Array.isArray(c.issues) ? c.issues.filter((v) => typeof v === 'string').slice(0, 12) : [];
  const reasons = [...new Set([c.reason || '', ...issues].filter((code) => /^[A-Z][A-Z_0-9]{0,63}$/.test(code)))];
  const fieldsRemovedOrMasked = Boolean(
    c.fields && (
      (c.fields.removed_fields ?? 0) > 0 ||
      (c.fields.masked_fields ?? 0) > 0 ||
      c.fields.status === 'unknown'
    ),
  );
  return Boolean(
    (!c.reason || CLEAN_OBSERVED_REASONS.has(c.reason)) &&
    (c.channel === 'api_capture' ||
      (c.observed_source === true && ['ui_pagination', 'url_pagination'].includes(c.channel ?? '') &&
        (c.captured_pages ?? 0) > 0 && (c.distinct_keys === undefined || c.distinct_keys === c.captured_rows))) &&
    c.traversal === 'exhausted' &&
    !fieldsRemovedOrMasked &&
    Number.isSafeInteger(c.captured_rows) &&
    (c.captured_rows ?? -1) >= 0 &&
    (c.expected_rows === undefined || c.expected_rows === c.captured_rows) &&
    reasons.every((code) => CLEAN_OBSERVED_REASONS.has(code)),
  );
}

export function WorkbenchCollectionCard({
  item,
  history,
  recovered = false,
  t,
  onDraft,
  onPage,
  headerAction,
  turnId,
  diagCopyAction,
}: Props) {
  const { name, coverage: c } = item;
  const replaced = !history && recovered;
  const issues = Array.isArray(c.issues) ? c.issues.filter((v) => typeof v === 'string').slice(0, 12) : [];
  const reasons = [...new Set([c.reason || '', ...issues].filter((code) => /^[A-Z][A-Z_0-9]{0,63}$/.test(code)))];
  const countsAgree = Number.isSafeInteger(c.captured_rows) && (c.captured_rows ?? -1) >= 0 &&
    c.distinct_keys === c.captured_rows && !c.duplicate_keys && !c.missing_keys &&
    (c.expected_rows === undefined || c.expected_rows === c.captured_rows);
  const complete = !history && !c.limits && c.recovery !== 'split' && c.status === 'complete' && c.snapshot_verified === true &&
    c.channel === 'api_capture' && !reasons.length && !c.consistency && countsAgree &&
    c.duplicate_keys === 0 && c.missing_keys === 0 && (c.captured_pages ?? 0) > 0;
  const repeated = !history && c.status === 'unknown' && c.consistency === 'matched' && c.passes === 2 &&
    c.traversal === 'exhausted' && /^[a-f0-9]{64}$/.test(c.scope_digest || '') && countsAgree &&
    (c.captured_rows ?? 0) > 0 && !issues.length && c.reason === 'FULL_SCOPE_UNVERIFIED';
  const fieldsLost = c.fields && c.fields.status !== 'complete';
  const fieldsHardLost = Boolean(
    c.fields && (
      (c.fields.removed_fields ?? 0) > 0 ||
      (c.fields.masked_fields ?? 0) > 0 ||
      c.fields.status === 'unknown'
    ),
  );
  const observed = isCollectionItemCleanObserved(item, history);
  const calculated = observed && c.reason === 'CALCULATION_UNVERIFIED';
  const paged = observed && !calculated && c.channel !== 'api_capture';
  const inconsistent = Boolean(c.duplicate_keys || c.missing_keys || c.previous_rows === 'changed' ||
    c.consistency === 'changed' || (c.traversal === 'exhausted' && c.expected_rows !== undefined &&
      c.captured_rows !== c.expected_rows));
  const conflictReason = reasons.find((code) => /CONFLICT|CHANGED|DUPLICATE|MISMATCH|GAP|DIFFERENCES/.test(code));
  const conflict = inconsistent || Boolean(conflictReason);
  const action = c.limits ? 'split' : c.recovery ?? (c.reason === 'COLLECTION_INTERRUPTED' ? 'retry' : 'inspect');
  const denied = action === 'access' || reasons.some((code) => /AUTH|ACCESS|POLICY|NOT_ALLOWED|OUTSIDE_SCOPE/.test(code));
  const limited = action === 'split';
  const title = history ? 'history' : c.limits ? c.reason === 'DOM_LIMIT_PREDICTED' ? 'predicted' : 'stopped' :
    action === 'manual' ? 'manual' : c.mode === 'page_total' ? 'reported' :
    c.channel === 'vision_extract' ? 'vision' : fieldsLost && complete ? 'fieldsLost' : complete ? 'complete' :
    denied ? 'access' : limited ? 'budget' : conflict ? 'conflict' : repeated && !fieldsLost ? 'repeated' :
    calculated ? 'calculated' : paged ? 'paged' : observed ? 'liveObserved' :
    c.status === 'partial' ? 'partial' : 'unknown';
  const issue = !history && c.issue && Number.isSafeInteger(c.issue.page) && c.issue.page > 0 &&
    c.issue.page <= 200 && Number.isSafeInteger(c.issue.position) && c.issue.position > 0 &&
    c.issue.position <= 2000 ? c.issue : undefined;
  const high = !history && (denied || limited || conflict || (observed ? fieldsHardLost : Boolean(fieldsLost)) || Boolean(issue) ||
    c.reason === 'TABLE_ROWS_UNSUPPORTED');
  const retryId = item.dataset_id && /^ds_[a-f0-9]{32}$/.test(item.dataset_id) && c.scope_digest &&
    ['COLLECTION_INTERRUPTED', 'COLLECTION_TIMEOUT'].includes(c.reason || '') ? item.dataset_id : undefined;
  const draft = fieldsLost && complete ? 'compare' : action;
  const canDraft = !history && !replaced && !denied && !observed && c.reason !== 'CALCULATION_UNVERIFIED' &&
    (!complete || fieldsLost) && onDraft &&
    ['retry', 'split', 'compare', 'export', 'file'].includes(draft);
  const describe = (code: string) => t(`workbenchCollection.reason.${code}`, {
    defaultValue: t('workbenchCollection.reason.FULL_SCOPE_UNVERIFIED'),
  });
  const provenance = c.provenance;
  const provenanceDims = Array.isArray(provenance?.dimensions)
    ? provenance.dimensions.filter((d) => d && typeof d.label === 'string' && typeof d.field === 'string').slice(0, 8)
    : [];
  const cleanTurnId = typeof turnId === 'string' ? turnId.trim() : '';
  const hasTechnicalProvenance = Boolean(provenance?.endpoint || provenanceDims.length > 0 || cleanTurnId);
  const hasDetailsSection = Boolean(
    hasTechnicalProvenance ||
    (!history && (c.distinct_keys !== undefined || reasons.length > 1 || c.captured_pages !== undefined)),
  );
  const describeAlignment = (dim: NonNullable<NonNullable<typeof provenance>['dimensions']>[number]) => {
    const base = t(`workbenchCollection.provenanceAlign.${dim.alignment}`, {
      defaultValue: t('workbenchCollection.provenanceAlign.semantic'),
    });
    return dim.dict_translated ? t('workbenchCollection.provenanceWithDict', { base }) : base;
  };
  const tone = high ? 'high' : complete || observed ? 'complete' : history ? 'neutral' : 'caution';
  const hasActions = !replaced && Boolean(canDraft || (!history && (denied || action === 'manual') && onPage));

  return (
    <div
      className={`gwb-ai-risk-card gwb-collection-card gwb-collection-card--${tone}${high ? ' gwb-ai-risk-card--high' : complete || observed ? ' gwb-ai-risk-card--low' : ''}`}
      role={history || replaced ? undefined : high ? 'alert' : 'status'}
    >
      <div className="gwb-collection-card__head">
        <div className="gwb-collection-card__title-wrap">
          {name ? <span className="gwb-collection-card__name">{name}</span> : null}
          <strong className={`gwb-collection-card__badge gwb-collection-card__badge--${tone}`}>
            {t(`workbenchCollection.${title}`)}
          </strong>
          {replaced && (
            <span className="gwb-collection-card__note" data-testid="genesis-collection-recovered">
              {t('workbenchCollection.recovered')}
            </span>
          )}
        </div>
        {headerAction ? <div className="gwb-collection-card__head-action">{headerAction}</div> : null}
      </div>

      <div className="gwb-collection-card__body">
        {!history && c.limits && (
          <div className="gwb-collection-card__group">
            {c.expected_pages !== undefined && <div>{t('workbenchCollection.reportedPages', { pages: c.expected_pages })}</div>}
            {c.expected_rows !== undefined && <div>{t('workbenchCollection.reportedCount', { expected: c.expected_rows })}</div>}
            {c.captured_rows !== undefined && <div>{t('workbenchCollection.readOnlyCount', { rows: c.captured_rows })}</div>}
            <div className="gwb-collection-card__note">{t('workbenchCollection.domLimits', c.limits)}</div>
            <div className="gwb-collection-card__note">{t('workbenchCollection.domNext')}</div>
          </div>
        )}
        {!history && c.mode === 'page_total' && (
          <div className="gwb-collection-card__metric">{t('workbenchCollection.reportedValue', { rows: c.expected_rows })}</div>
        )}
        {!history && c.mode === 'count' && (
          <div className="gwb-collection-card__metric">{t('workbenchCollection.countOnly', { rows: c.captured_rows })}</div>
        )}
        {!history && c.mode === 'count' && c.expected_rows !== undefined && (
          <div className="gwb-collection-card__note">{t('workbenchCollection.reportedCount', { expected: c.expected_rows })}</div>
        )}
        {!history && Boolean(c.projected?.length) && c.projected && (
          <div className="gwb-collection-card__note">{t('workbenchCollection.project', { fields: c.projected.join('、') })}</div>
        )}
        {!history && c.preview && Array.isArray(c.preview.items) && (
          <div className="gwb-result-preview">
            <div className="gwb-result-preview__total">
              <span>{t('workbenchVerification.metric.' + c.metric)}</span>
              <strong>{c.total} {c.unit}</strong>
            </div>
            <details className="gwb-collection-card__details">
              <summary>{t('workbenchCollection.parts', { count: c.preview.count })}</summary>
              <div className="gwb-result-preview__rows">
                {c.preview.items.slice(0, 100).map((row) => (
                  <div key={JSON.stringify([row.period, row.label])} className="gwb-result-preview__row">
                    <span>{row.period} {row.label ?? (row.period ? '' : t('workbenchVerification.blank'))}</span>
                    <b>{row.value} {c.unit}</b>
                  </div>
                ))}
              </div>
            </details>
          </div>
        )}
        {!c.limits && !c.mode && c.captured_rows !== undefined && (
          <div className="gwb-collection-card__metric">
            {t(paged ? 'workbenchCollection.pagedRows' :
              c.expected_rows === undefined || conflict ? 'workbenchCollection.rows' : 'workbenchCollection.rowsOf', {
              rows: c.captured_rows, expected: c.expected_rows, pages: c.captured_pages,
            })}
          </div>
        )}
        {!history && c.conflicting_page !== undefined && c.conflicting_rows !== undefined && c.expected_rows !== undefined && (
          <div className="gwb-collection-card__note">{t('workbenchCollection.drift', { before: c.expected_rows, page: c.conflicting_page, after: c.conflicting_rows })}</div>
        )}
        {issue && (
          <div className="gwb-collection-card__note" data-testid="workbench-record-issue">
            {t('workbenchCollection.recordPosition', { page: issue.page, position: issue.position })}
          </div>
        )}
        {!history && fieldsLost && c.fields && (
          <div className="gwb-collection-card__note">{t('workbenchCollection.fieldDetail', {
            observed: c.fields.observed_fields, removed: c.fields.removed_fields,
            masked: c.fields.masked_fields, missing: c.fields.missing_fields,
          })}</div>
        )}
        {!complete && !calculated && !paged && (history || c.reason !== 'DOM_LIMIT_PREDICTED') && c.mode !== 'page_total' && (
          <div className="gwb-collection-card__reason">
            {history ? describe('HISTORICAL_COLLECTION') :
              observed ? t('workbenchCollection.liveObservedNote') :
                repeated && !fieldsLost ? t('workbenchCollection.noSnapshot') :
                  inconsistent && !conflictReason ? t('workbenchCollection.inconsistent') : describe(reasons[0] || 'FULL_SCOPE_UNVERIFIED')}
          </div>
        )}
        {provenanceDims.length > 0 && (
          <div className="gwb-provenance" data-testid="workbench-provenance-business">
            <div className="gwb-provenance__head">{t('workbenchCollection.provenanceTitle')}</div>
            <ul className="gwb-provenance__list">
              {provenanceDims.map((dim) => (
                <li key={`${dim.role}:${dim.field}`} className="gwb-provenance__row">
                  <span className="gwb-provenance__label">{dim.label}</span>
                  <span className="gwb-provenance__method">
                    {dim.all_empty ? (
                      <span className="gwb-provenance__warn" data-testid="workbench-provenance-all-empty">
                        {t('workbenchCollection.provenanceAllEmpty')}
                      </span>
                    ) : (
                      describeAlignment(dim)
                    )}
                  </span>
                </li>
              ))}
            </ul>
            {!history && (
              <div className="gwb-provenance__hint">{t('workbenchCollection.provenanceAdjustHint')}</div>
            )}
          </div>
        )}
        {hasDetailsSection && (
          <details className="gwb-collection-card__details">
            <summary>
              {t('workbenchCollection.captureDetails')}
            </summary>
            <div className="gwb-collection-card__details-body">
              {hasTechnicalProvenance && (
                <div className="gwb-provenance-tech__group" data-testid="workbench-provenance-fields">
                  {cleanTurnId && (
                    <div className="gwb-provenance-tech__row" data-testid="workbench-provenance-turn-id">
                      <span className="gwb-provenance-tech__key">{t('workbenchCollection.provenanceTurnId')}</span>
                      <span className="gwb-provenance-tech__val">
                        <code className="gwb-provenance-tech__code">{cleanTurnId}</code>
                        {diagCopyAction}
                      </span>
                    </div>
                  )}
                  {provenance?.endpoint && (
                    <div className="gwb-provenance-tech__row" data-testid="workbench-provenance-endpoint">
                      <span className="gwb-provenance-tech__key">{t('workbenchCollection.provenanceEndpoint')}</span>
                      <code className="gwb-provenance-tech__code">{provenance.endpoint}</code>
                    </div>
                  )}
                  {provenanceDims.map((dim) => (
                    <div key={`tech:${dim.role}:${dim.field}`} className="gwb-provenance-tech__row">
                      <span className="gwb-provenance-tech__key">{dim.label}</span>
                      <span className="gwb-provenance-tech__val">
                        <code className="gwb-provenance-tech__code">{dim.field}</code>
                        {dim.dict_translated && (
                          <span className="gwb-provenance-tech__tag">
                            {t('workbenchCollection.provenanceDictTag')}
                          </span>
                        )}
                        {dim.all_empty && (
                          <span className="gwb-provenance-tech__tag gwb-provenance-tech__tag--warn">
                            {t('workbenchCollection.provenanceAllEmptyShort')}
                          </span>
                        )}
                      </span>
                    </div>
                  ))}
                </div>
              )}
              {!history && c.captured_pages !== undefined && <div>{t(c.mode || c.limits ? 'workbenchCollection.readBatches' : 'workbenchCollection.batches', {
                pages: c.captured_pages,
              })}</div>}
              {!history && c.distinct_keys !== undefined && <div>{t('workbenchCollection.keys', {
                keys: c.distinct_keys, duplicates: c.duplicate_keys || 0, missing: c.missing_keys || 0,
              })}</div>}
              {!history && c.previous_rows === 'matched' && <div>{t('workbenchCollection.previous')}</div>}
              {!history && reasons.slice(1).map((code) => <div key={code}>{describe(code)}</div>)}
            </div>
          </details>
        )}
      </div>

      {hasActions ? (
        <div className="gwb-collection-card__actions">
          {canDraft && c.limits && (
            <button type="button" className="gwb-btn-secondary gwb-btn-xs" data-testid="workbench-dom-export"
              onClick={() => onDraft(t('workbenchCollection.domExportDraft'))}>
              {t('workbenchCollection.export')}
            </button>
          )}
          {canDraft && (
            <button type="button" className="gwb-btn-secondary gwb-btn-xs" data-testid={'workbench-recovery-' + draft}
              onClick={() => onDraft(retryId && draft === 'retry' ? t('workbenchCollection.restart', { id: retryId }) :
                c.mode && draft === 'export' ? t('workbenchCollection.countExportDraft') :
                  t('workbenchCollection.' + draft + 'Draft'))}>
              {t('workbenchCollection.' + draft)}
            </button>
          )}
          {!history && (denied || action === 'manual') && onPage && (
            <button type="button" className="gwb-btn-secondary gwb-btn-xs" onClick={onPage} data-testid="workbench-recovery-page">
              {t('workbenchCollection.openPage')}
            </button>
          )}
        </div>
      ) : null}
    </div>
  );
}
