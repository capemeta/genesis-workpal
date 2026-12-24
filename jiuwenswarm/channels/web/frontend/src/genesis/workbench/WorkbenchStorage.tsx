import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { fetchSessionStorage, type SessionStorageUsage } from './workbenchApi';

export function size(bytes: number) {
  const units = ['B', 'KiB', 'MiB', 'GiB'];
  const index = Math.min(3, Math.floor(Math.log2(Math.max(1, bytes)) / 10));
  return (bytes / 1024 ** index).toLocaleString(undefined, { maximumFractionDigits: 1 }) + ' ' + units[index];
}

export function WorkbenchStorage({ sessionId, busy }: { sessionId: string; busy: boolean }) {
  const { t } = useTranslation();
  const [usage, setUsage] = useState<SessionStorageUsage>();
  const [pending, setPending] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const [failed, setFailed] = useState(false);
  const refresh = async (cleanup = false) => {
    if (pending || (cleanup && (busy || !confirm || !usage?.preview))) return;
    setConfirm(false);
    setPending(true);
    setFailed(false);
    try {
      const result = await fetchSessionStorage(sessionId, cleanup ? usage?.preview : undefined);
      if (!result.preview || (cleanup && (result.removed_count !== usage?.reclaimable_count
        || result.removed_bytes !== usage?.reclaimable_bytes))) throw Error();
      setUsage(result);
    } catch {
      setUsage(undefined);
      setFailed(true);
    } finally {
      setPending(false);
    }
  };
  return (
    <details className="gwb-storage" onToggle={(e) => { if (e.currentTarget.open) void refresh(); }}>
      <summary data-testid="workbench-storage-toggle">{t('workbenchStorage.title')}</summary>
      {pending && <div role="status">{t('workbenchStorage.loading')}</div>}
      {failed && (
        <div role="alert">
          {t('workbenchStorage.failed')}
          <button type="button" data-testid="workbench-storage-retry" onClick={() => void refresh()}>
            {t('workbenchStorage.retry')}
          </button>
        </div>
      )}
      {usage && !pending && (
        <>
          <strong>{t('workbenchStorage.total', { used: size(usage.total_bytes), limit: size(usage.limit_bytes) })}</strong>
          <progress value={Math.min(usage.total_bytes, usage.limit_bytes)} max={usage.limit_bytes}
            aria-label={t('workbenchStorage.title')} />
          {(['datasets', 'artifacts', 'uploads', 'history', 'checkpoints'] as const).map((key) => (
            <div key={key}><span>{t('workbenchStorage.' + key)}</span><b>{size(usage[`${key}_bytes`])}</b></div>
          ))}
          {usage.removed_count > 0 && <div role="status">{t('workbenchStorage.done', { size: size(usage.removed_bytes) })}</div>}
          {usage.reclaimable_count > 0 ? (
            <>
              <p>{t('workbenchStorage.note')}</p>
              {confirm ? <>
                <button type="button" className="gwb-btn-secondary" onClick={() => setConfirm(false)}>
                  {t('workbenchStorage.cancel')}
                </button>
                <button type="button" className="gwb-btn-secondary" data-testid="workbench-storage-apply"
                  disabled={busy} onClick={() => void refresh(true)}>{t('workbenchStorage.remove')}</button>
              </> : <button type="button" className="gwb-btn-secondary" data-testid="workbench-storage-clean"
                disabled={busy} onClick={() => setConfirm(true)}>
                {t('workbenchStorage.cleanup', { size: size(usage.reclaimable_bytes) })}
              </button>}
            </>
          ) : <span>{t('workbenchStorage.none')}</span>}
        </>
      )}
    </details>
  );
}
