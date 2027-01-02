import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';

import {
  checkOrders,
  downloadOrderCheck,
  type AutomationRunResult,
  type CatalogScope,
  type OrderSummary,
} from './workbenchApi';

export function OrderCheckResult({ result, scope }: { result: AutomationRunResult; scope: CatalogScope }) {
  const { t, i18n } = useTranslation();
  const [report, setReport] = useState<OrderSummary>();
  const [failure, setFailure] = useState('');
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState(false);
  const binding = result.read_page?.check;
  const id = result.run_id;
  const [controller, setController] = useState<AbortController>();
  useEffect(() => () => controller?.abort(), [controller]);

  if (!binding || result.status !== 'completed') return null;
  if (result.execution_mode === 'dry_run') {
    return binding.orders ? <p>{t('workbenchFlow.studio.checkPreview', {
      ...binding.orders, month: binding.month, run: binding.order_run,
    })}</p> : null;
  }
  if (result.execution_mode !== 'execute') return null;
  if (!result.read_page?.matched) return <p role="status">{t('workbenchFlow.studio.checkEmpty')}</p>;
  if (binding.role === 'orders') return (
    <div className="wfs-field">
      <label>{t('workbenchFlow.studio.checkHandoff', { month: binding.month })}
        <input className="aw-mono" readOnly value={id} onFocus={e => e.target.select()} />
      </label>
      <button type="button" className="aw-btn aw-btn--secondary" onClick={async () => {
        try {
          await navigator.clipboard.writeText(id);
          setCopied(true);
        } catch {
          setFailure(t('workbenchFlow.studio.checkCopyFallback'));
        }
      }}>{t(copied ? 'workbenchFlow.studio.checkCopied' : 'workbenchFlow.studio.checkCopy')}</button>
      {failure && <p role="alert">{failure}</p>}
    </div>
  );

  const read = async (download: boolean) => {
    if (busy) return;
    const request = new AbortController();
    setController(request);
    setBusy(true);
    setFailure('');
    try {
      if (!download) {
        const next = await checkOrders(scope, id, request.signal);
        if (next.finance_run !== id || next.order_run !== binding.order_run || next.month !== binding.month ||
            next.finance_app !== scope.app_id || next.order_app !== binding.orders?.app) {
          throw new Error('ORDER_CHECK_SOURCE_CHANGED');
        }
        setReport(next);
      } else {
        if (!report) return;
        const file = await downloadOrderCheck(scope, id, report.result_digest, request.signal);
        if (request.signal.aborted) return;
        const url = URL.createObjectURL(file);
        const link = document.createElement('a');
        link.href = url;
        link.download = `orders-finance-${id}.xlsx`;
        link.click();
        window.setTimeout(() => URL.revokeObjectURL(url), 30000);
      }
    } catch (error) {
      setReport(undefined);
      const code = error && typeof error === 'object' && 'code' in error ? String(error.code) : '';
      const key = `workbenchSkills.fieldStops.${code}`;
      setFailure(/^ORDER_CHECK_[A-Z_]+$/.test(code) && i18n.exists(key)
        ? t(key) : t('workbenchSkills.fieldStops.ORDER_CHECK_SOURCE_CHANGED'));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="wfs-field" aria-busy={busy}>
      <strong>{t('workbenchFlow.studio.checkPair', { month: binding.month, left: binding.order_run, right: id })}</strong>
      {report && <>
        <p role="status">{t('workbenchFlow.studio.checkSummary', report)}</p>
        <p>{t('workbenchFlow.studio.checkTotals', report)}</p>
        <small className="aw-muted">{t('workbenchFlow.studio.checkBoundary')}</small>
      </>}
      {failure && <p role="alert">{failure}</p>}
      <div className="aw-row-actions">
        <button type="button" className="aw-btn aw-btn--primary" disabled={busy}
          onClick={() => void read(false)}>{t('workbenchFlow.studio.checkNow')}</button>
        {report && <button type="button" className="aw-btn aw-btn--secondary" disabled={busy}
          onClick={() => void read(true)}>{t('workbenchFlow.studio.checkDownload')}</button>}
      </div>
    </section>
  );
}
