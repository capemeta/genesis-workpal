import { useRef, useState } from 'react';
import { HardDrive, X } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { manageStorage, WorkbenchApiError, type StorageOverview, type StoragePolicy } from './workbenchApi';
import { size } from './WorkbenchStorage';
import './storageManager.css';

export function StorageManager() {
  const { t } = useTranslation();
  const dialog = useRef<HTMLDialogElement>(null);
  const epoch = useRef(0);
  const [view, setView] = useState<StorageOverview>();
  const [draft, edit] = useState<StoragePolicy>();
  const [pending, setPending] = useState(false);
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');
  const [confirm, ask] = useState<'configure' | 'cleanup'>();
  const dirty = draft && view && (draft.limit_gib !== view.policy.limit_gib ||
    draft.auto_cleanup !== view.policy.auto_cleanup || draft.retention_days !== view.policy.retention_days);

  async function refresh(action?: 'configure' | 'cleanup') {
    if (action && (!view || !draft || !confirm)) return;
    const ticket = ++epoch.current;
    setPending(true);
    ask(undefined);
    setNotice('');
    setError('');
    try {
      const result = await manageStorage(action === 'configure'
        ? { ...draft!, revision: view!.revision, action }
        : action === 'cleanup' ? { revision: view!.revision, action } : undefined);
      if (ticket !== epoch.current) return;
      if (!result?.revision || !result.policy || !Array.isArray(result.sessions)
        || !Number.isSafeInteger(result.total_bytes) || !Number.isSafeInteger(result.reclaimable_bytes)
        || (action === 'cleanup' && (!Number.isSafeInteger(result.removed_bytes) || result.removed_bytes !== view?.reclaimable_bytes))
        || (action === 'configure' && (!draft || result.policy.limit_gib !== draft.limit_gib
          || result.policy.auto_cleanup !== draft.auto_cleanup || result.policy.retention_days !== draft.retention_days))) {
        throw Error();
      }
      setView(result);
      edit(result.policy);
      if (action === 'configure') setNotice(t('workbenchStorage.saved'));
      if (action === 'cleanup') setNotice(t('workbenchStorage.done', { size: size(result.removed_bytes!) }));
    } catch (err) {
      if (ticket !== epoch.current) return;
      setView(undefined);
      setError(t(err instanceof WorkbenchApiError && err.code === 'STORAGE_CHANGED'
        ? 'workbenchStorage.changed' : 'workbenchStorage.failed'));
    } finally {
      if (ticket === epoch.current) setPending(false);
    }
  }

  return <>
    <button type="button" className="gwb-btn-secondary" data-testid="workbench-storage-manage"
      onClick={() => { dialog.current?.showModal(); void refresh(); }}>
      <HardDrive size={15} />{t('workbenchStorage.manage')}
    </button>
    <dialog ref={dialog} className="gwb-storage-dialog" aria-labelledby="gwb-storage-title"
      onClose={() => { ++epoch.current; setView(undefined); ask(undefined); }}>
      <header>
        <h2 id="gwb-storage-title">{t('workbenchStorage.manage')}</h2>
        <button type="button" className="gwb-btn-secondary" onClick={() => dialog.current?.close()}
          aria-label={t('workbenchStorage.close')}><X size={16} /></button>
      </header>
      {error && <div role="alert">{error} <button type="button" className="gwb-btn-secondary"
        onClick={() => void refresh()}>{t('workbenchStorage.retry')}</button></div>}
      {pending && <div role="status">{t('workbenchStorage.loading')}</div>}
      {notice && <p role="status" data-testid="workbench-storage-notice">{notice}</p>}
      {view && draft && !pending && <>
        <strong>{t('workbenchStorage.total', { used: size(view.total_bytes), limit: size(view.policy.limit_gib * 2 ** 30) })}</strong>
        <progress value={Math.min(view.total_bytes, view.policy.limit_gib * 2 ** 30)} max={view.policy.limit_gib * 2 ** 30}
          aria-label={t('workbenchStorage.manage')} />
        <p>{t('workbenchStorage.scope')}</p>
        <details open>
          <summary>{t('workbenchStorage.byApp', { count: view.sessions.length })}</summary>
          {view.sessions.map(row => <section key={row.id}>
            <div><strong>{row.app}</strong><small>{row.updated ? new Date(row.updated).toLocaleString() : ''}</small></div>
            <div><b>{size(row.total_bytes)}</b><small>{t('workbenchStorage.datasets')} {size(row.datasets_bytes)}
              {' · '}{t('workbenchStorage.artifacts')} {size(row.artifacts_bytes)}</small></div>
          </section>)}
        </details>
        {!confirm ? <>
          <section>
            <span>{t('workbenchStorage.auto')}</span>
            <input type="checkbox" aria-label={t('workbenchStorage.auto')} checked={draft.auto_cleanup}
              onChange={e => edit({ ...draft, auto_cleanup: e.target.checked })} />
          </section>
          <label>{t('workbenchStorage.limit')}
            <select value={draft.limit_gib} onChange={e => edit({ ...draft, limit_gib: Number(e.target.value) })}>
              {[1, 2, 5, 10].map(n => <option value={n} key={n}>{n} GiB</option>)}
            </select>
          </label>
          <label>{t('workbenchStorage.retention')}
            <select data-testid="workbench-storage-retention" value={draft.retention_days ?? ''}
              onChange={e => edit({ ...draft, retention_days: Number(e.target.value) || null })}>
              <option value="">{t('workbenchStorage.keep')}</option>
              {[7, 30, 90].map(n => <option value={n} key={n}>{t('workbenchStorage.days', { days: n })}</option>)}
            </select>
          </label>
          <p>{t('workbenchStorage.policyNote')}</p>
          <footer>
            <button type="button" className="gwb-btn-secondary" data-testid="workbench-storage-preview"
              disabled={dirty || !view.reclaimable_bytes} onClick={() => ask('cleanup')}>
              {t('workbenchStorage.cleanup', { size: size(view.reclaimable_bytes) })}
            </button>
            <button type="button" className="gwb-btn-primary" disabled={!dirty} data-testid="workbench-storage-save"
              onClick={() => ask('configure')}>{t('workbenchStorage.save')}</button>
          </footer>
        </> : <>
          <p role="alert">{confirm === 'cleanup' ? t('workbenchStorage.cleanupNote', { size: size(view.reclaimable_bytes) })
            : t(draft.retention_days ? 'workbenchStorage.expireNote' : 'workbenchStorage.saveNote',
              { days: draft.retention_days, limit: draft.limit_gib })}</p>
          <footer>
            <button type="button" className="gwb-btn-secondary" onClick={() => ask(undefined)}>{t('workbenchStorage.cancel')}</button>
            <button type="button" className="gwb-btn-primary" data-testid="workbench-storage-confirm"
              onClick={() => void refresh(confirm)}>{t(confirm === 'cleanup' ? 'workbenchStorage.remove' : 'workbenchStorage.save')}</button>
          </footer>
        </>}
      </>}
    </dialog>
  </>;
}
