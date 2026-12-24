/**
 * Received Shares, Local Package Import & Managed Installed Packages Panel (P7.0 - P7.3).
 *
 * Security invariants enforced in UI (backed by server):
 * - Received shares NEVER expose manifest or download button before explicit acceptance.
 * - Local ZIP import runs inspect-local first and displays structured InstallReport before installation.
 * - Batch C4 verification updates revocation status immediately without altering personal drafts.
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  Download,
  FileArchive,
  Inbox,
  RefreshCw,
  ShieldCheck,
  Trash2,
  Upload,
  X,
} from 'lucide-react';
import { useTranslation } from 'react-i18next';
import {
  AssistantApiError,
  acceptShareApi,
  declineShareApi,
  fetchDistributionOverviewApi,
  inspectLocalPackageApi,
  installLocalPackageApi,
  installShareApi,
  uninstallPackageApi,
  verifyInstalledPackagesApi,
} from './assistantsApi';
import {
  formatByteSize,
  getInstallStatusTone,
  getPlatformErrorKey,
  shortDigest,
} from './assistantUxHelpers';
import type {
  DistributionOverviewPayload,
  InstallReport,
  InstalledPackageEntry,
  ShareReceivedItem,
  VerifyBatchSummary,
} from './types';

interface AssistantInboxPanelProps {
  onPendingCountChange?: (count: number) => void;
}

function fileToBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const result = typeof reader.result === 'string' ? reader.result : '';
      const comma = result.indexOf(',');
      resolve(comma >= 0 ? result.slice(comma + 1) : result);
    };
    reader.onerror = () => reject(new Error('Failed to read ZIP file'));
    reader.readAsDataURL(file);
  });
}

function InstallReportCard({ report }: { report: InstallReport }) {
  const { t } = useTranslation();
  const tone = getInstallStatusTone(report.status);
  return (
    <div className="aw-preview-panel">
      <div className="aw-inline-status">
        <strong>{report.package_key}</strong>
        <span className={`aw-pill aw-pill--${tone}`}>
          {t(`workbenchAssistants.installReport.status.${report.status}`)}
        </span>
        <span className="aw-muted aw-tabular">{formatByteSize(report.size_bytes)}</span>
        <code className="aw-mono">{shortDigest(report.content_digest, 12)}</code>
      </div>

      {report.reasons.length > 0 && (
        <ul className="aw-blocker-list">
          {report.reasons.map((r, idx) => (
            <li key={`${r.code}-${idx}`}>
              <AlertTriangle size={13} aria-hidden />
              <span>
                {t(r.detail_key)} ({r.code}
                {r.target ? `: ${r.target}` : ''})
              </span>
            </li>
          ))}
        </ul>
      )}

      {report.tasks.length > 0 && (
        <div className="aw-task-report-list">
          {report.tasks.map((task) => (
            <div key={task.task_key} className="aw-inline-status">
              <code className="aw-mono">{task.task_key}</code>
              <span className={`aw-pill aw-pill--${getInstallStatusTone(task.status)}`}>
                {t(`workbenchAssistants.installReport.taskStatus.${task.status}`)}
              </span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

export function AssistantInboxPanel({ onPendingCountChange }: AssistantInboxPanelProps) {
  const { t } = useTranslation();
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const [overview, setOverview] = useState<DistributionOverviewPayload | null>(null);
  const [loading, setLoading] = useState(false);
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<{ tone: 'safe' | 'warn' | 'danger'; text: string } | null>(null);
  const [verifySummary, setVerifySummary] = useState<VerifyBatchSummary | null>(null);
  const [lastInstallReport, setLastInstallReport] = useState<InstallReport | null>(null);

  // Local ZIP inspection state
  const [localZipBase64, setLocalZipBase64] = useState<string | null>(null);
  const [localZipFilename, setLocalZipFilename] = useState<string>('');
  const [localInspectReport, setLocalInspectReport] = useState<InstallReport | null>(null);

  const showError = useCallback(
    (err: unknown) => {
      if (err instanceof AssistantApiError) {
        const key = err.detailKey || getPlatformErrorKey(err.code);
        setFeedback({ tone: 'danger', text: `${t(key)} (${err.code})` });
        return;
      }
      setFeedback({
        tone: 'danger',
        text: err instanceof Error ? err.message : t('workbenchAssistants.errors.platformRequestFailed'),
      });
    },
    [t],
  );

  const loadOverview = useCallback(async () => {
    setLoading(true);
    try {
      const data = await fetchDistributionOverviewApi();
      setOverview(data);
      const pending = data.received_shares.filter(
        (s) => s.state === 'active' && s.my_status === 'pending',
      ).length;
      onPendingCountChange?.(pending);
    } catch (err) {
      showError(err);
    } finally {
      setLoading(false);
    }
  }, [onPendingCountChange, showError]);

  useEffect(() => {
    void loadOverview();
  }, [loadOverview]);

  const handleAcceptShare = async (shareId: string) => {
    setBusyKey(`accept-${shareId}`);
    setFeedback(null);
    try {
      await acceptShareApi(shareId);
      await loadOverview();
      setFeedback({ tone: 'safe', text: t('workbenchAssistants.inbox.shareAccepted') });
    } catch (err) {
      showError(err);
    } finally {
      setBusyKey(null);
    }
  };

  const handleDeclineShare = async (shareId: string) => {
    setBusyKey(`decline-${shareId}`);
    setFeedback(null);
    try {
      await declineShareApi(shareId);
      await loadOverview();
      setFeedback({ tone: 'safe', text: t('workbenchAssistants.inbox.shareDeclined') });
    } catch (err) {
      showError(err);
    } finally {
      setBusyKey(null);
    }
  };

  const handleInstallShare = async (shareId: string) => {
    setBusyKey(`install-${shareId}`);
    setFeedback(null);
    try {
      const res = await installShareApi(shareId);
      setLastInstallReport(res.install_report);
      await loadOverview();
      setFeedback({
        tone: res.install_report.status === 'installable' ? 'safe' : 'warn',
        text: t('workbenchAssistants.inbox.shareInstalled'),
      });
    } catch (err) {
      showError(err);
    } finally {
      setBusyKey(null);
    }
  };

  const handleLocalFileSelected = async (file: File | null) => {
    if (!file) return;
    setBusyKey('inspect-local');
    setFeedback(null);
    setLocalInspectReport(null);
    try {
      const b64 = await fileToBase64(file);
      const res = await inspectLocalPackageApi(b64);
      setLocalZipBase64(b64);
      setLocalZipFilename(file.name);
      setLocalInspectReport(res.install_report);
    } catch (err) {
      setLocalZipBase64(null);
      setLocalZipFilename('');
      showError(err);
    } finally {
      setBusyKey(null);
    }
  };

  const handleInstallLocal = async () => {
    if (!localZipBase64) return;
    setBusyKey('install-local');
    setFeedback(null);
    try {
      const res = await installLocalPackageApi(localZipBase64, localZipFilename || 'local.zip');
      setLastInstallReport(res.install_report);
      setLocalZipBase64(null);
      setLocalZipFilename('');
      setLocalInspectReport(null);
      await loadOverview();
      setFeedback({ tone: 'safe', text: t('workbenchAssistants.inbox.localInstalled') });
    } catch (err) {
      showError(err);
    } finally {
      setBusyKey(null);
    }
  };

  const handleVerifyAll = async () => {
    setBusyKey('verify-all');
    setFeedback(null);
    try {
      const summary = await verifyInstalledPackagesApi();
      setVerifySummary(summary);
      await loadOverview();
      setFeedback({
        tone: summary.disabled_count > 0 ? 'warn' : 'safe',
        text: t('workbenchAssistants.inbox.verifyCompleted', {
          checked: summary.checked_count,
          allowed: summary.allowed_count,
          disabled: summary.disabled_count,
        }),
      });
    } catch (err) {
      showError(err);
    } finally {
      setBusyKey(null);
    }
  };

  const handleUninstall = async (installId: string) => {
    setBusyKey(`uninstall-${installId}`);
    setFeedback(null);
    try {
      await uninstallPackageApi(installId);
      await loadOverview();
      setFeedback({ tone: 'safe', text: t('workbenchAssistants.inbox.uninstalled') });
    } catch (err) {
      showError(err);
    } finally {
      setBusyKey(null);
    }
  };

  const receivedShares: ShareReceivedItem[] = overview?.received_shares ?? [];
  const installedPackages: InstalledPackageEntry[] = overview?.installed_packages ?? [];

  return (
    <div className="aw-inbox-wrap">
      <header className="aw-center__head">
        <div className="aw-center__title-row">
          <div className="aw-grow">
            <div className="aw-inline-status">
              <Inbox size={18} aria-hidden />
              <h1>{t('workbenchAssistants.inbox.title')}</h1>
            </div>
            <p className="aw-muted">{t('workbenchAssistants.inbox.subtitle')}</p>
          </div>
          <div className="aw-row-actions">
            <button
              type="button"
              className="aw-btn aw-btn--secondary aw-btn--sm"
              disabled={loading || busyKey !== null}
              onClick={() => void loadOverview()}
            >
              <RefreshCw size={13} aria-hidden />
              {t('workbenchAssistants.inbox.refreshBtn')}
            </button>
            <button
              type="button"
              className="aw-btn aw-btn--primary aw-btn--sm"
              disabled={!overview?.auth.authenticated || !overview?.auth.has_assist_scope || busyKey !== null}
              onClick={() => void handleVerifyAll()}
            >
              <ShieldCheck size={14} aria-hidden />
              {busyKey === 'verify-all'
                ? t('common.loading')
                : t('workbenchAssistants.inbox.verifyAllBtn')}
            </button>
          </div>
        </div>
      </header>

      <div className="aw-center__body">
        <div className="aw-stack">
          {feedback && (
            <div
              className={`aw-banner aw-banner--${feedback.tone === 'safe' ? 'info' : feedback.tone}`}
              role="status"
              aria-live="polite"
            >
              {feedback.tone === 'safe' ? (
                <CheckCircle2 size={15} aria-hidden />
              ) : (
                <AlertTriangle size={15} aria-hidden />
              )}
              <span className="aw-grow">{feedback.text}</span>
              <button
                type="button"
                className="aw-btn aw-btn--ghost aw-btn--sm"
                onClick={() => setFeedback(null)}
              >
                <X size={13} aria-hidden />
              </button>
            </div>
          )}

          {overview && overview.remote_errors.length > 0 && (
            <div className="aw-banner aw-banner--warn" role="status">
              <AlertTriangle size={15} aria-hidden />
              <span>
                {t('workbenchAssistants.distribute.partialRemoteError', {
                  codes: overview.remote_errors.map((e) => `${e.section}:${e.code}`).join(', '),
                })}
              </span>
            </div>
          )}

          {lastInstallReport && (
            <section className="aw-card">
              <header className="aw-card__head">
                <h3>{t('workbenchAssistants.inbox.latestInstallReport')}</h3>
                <button
                  type="button"
                  className="aw-btn aw-btn--ghost aw-btn--sm"
                  onClick={() => setLastInstallReport(null)}
                >
                  {t('common.close')}
                </button>
              </header>
              <InstallReportCard report={lastInstallReport} />
            </section>
          )}

          {/* Section 1: Received Peer Shares (C6) */}
          <section className="aw-card">
            <header className="aw-card__head">
              <h3>{t('workbenchAssistants.inbox.receivedSharesTitle')}</h3>
              <span className="aw-pill aw-pill--neutral aw-tabular">{receivedShares.length}</span>
            </header>

            {!overview?.auth.authenticated ? (
              <p className="aw-muted">{t('workbenchAssistants.inbox.loginForShares')}</p>
            ) : receivedShares.length === 0 ? (
              <p className="aw-muted">{t('workbenchAssistants.inbox.noReceivedShares')}</p>
            ) : (
              <ul className="aw-record-list">
                {receivedShares.map((item) => (
                  <li key={item.share_id} className="aw-record-item">
                    <div className="aw-record-item__head">
                      <div className="aw-inline-status">
                        <strong>{item.name}</strong>
                        <span className="aw-pill aw-pill--neutral aw-mono">{item.package_key}</span>
                        <span className="aw-pill aw-pill--neutral aw-tabular">r{item.revision_no}</span>
                        <span
                          className={`aw-pill aw-pill--${
                            item.state === 'active' ? 'safe' : item.state === 'paused' ? 'warn' : 'danger'
                          }`}
                        >
                          {t(`workbenchAssistants.distribute.shareState.${item.state}`)}
                        </span>
                      </div>
                      <div className="aw-row-actions">
                        {item.state === 'active' && item.my_status === 'pending' && (
                          <>
                            <button
                              type="button"
                              className="aw-btn aw-btn--primary aw-btn--sm"
                              disabled={busyKey !== null}
                              onClick={() => void handleAcceptShare(item.share_id)}
                            >
                              {t('workbenchAssistants.inbox.acceptBtn')}
                            </button>
                            <button
                              type="button"
                              className="aw-btn aw-btn--secondary aw-btn--sm"
                              disabled={busyKey !== null}
                              onClick={() => void handleDeclineShare(item.share_id)}
                            >
                              {t('workbenchAssistants.inbox.declineBtn')}
                            </button>
                          </>
                        )}
                        {item.my_status === 'accepted' && item.downloadable && (
                          <button
                            type="button"
                            className="aw-btn aw-btn--primary aw-btn--sm"
                            disabled={busyKey !== null}
                            onClick={() => void handleInstallShare(item.share_id)}
                          >
                            <Download size={13} aria-hidden />
                            {busyKey === `install-${item.share_id}`
                              ? t('common.loading')
                              : t('workbenchAssistants.inbox.downloadInstallBtn')}
                          </button>
                        )}
                      </div>
                    </div>
                    <p className="aw-muted">
                      {t('workbenchAssistants.inbox.shareMeta', {
                        sender: item.sender_name,
                        ceiling: t(`workbenchAssistants.ceiling.level${item.ceiling}`),
                        size: formatByteSize(item.size_bytes),
                      })}
                    </p>
                    {item.my_status === 'pending' && (
                      <small className="aw-muted">{t('workbenchAssistants.inbox.acceptBeforeDownloadHint')}</small>
                    )}
                    {item.note && <small className="aw-muted">{item.note}</small>}
                  </li>
                ))}
              </ul>
            )}
          </section>

          {/* Section 2: Local ZIP Inspect & Install (P7.0) */}
          <section className="aw-card">
            <header className="aw-card__head">
              <div className="aw-inline-status">
                <FileArchive size={16} aria-hidden />
                <h3>{t('workbenchAssistants.inbox.localImportTitle')}</h3>
              </div>
              <div>
                <input
                  ref={fileInputRef}
                  type="file"
                  accept=".zip,application/zip"
                  className="aw-sr-only"
                  onChange={(e) => {
                    const file = e.target.files?.[0] ?? null;
                    void handleLocalFileSelected(file);
                    e.target.value = '';
                  }}
                />
                <button
                  type="button"
                  className="aw-btn aw-btn--secondary aw-btn--sm"
                  disabled={busyKey !== null}
                  onClick={() => fileInputRef.current?.click()}
                >
                  <Upload size={13} aria-hidden />
                  {busyKey === 'inspect-local'
                    ? t('common.loading')
                    : t('workbenchAssistants.inbox.chooseZipBtn')}
                </button>
              </div>
            </header>
            <p className="aw-muted">{t('workbenchAssistants.inbox.localImportDesc')}</p>

            {localInspectReport && (
              <div className="aw-stack">
                <InstallReportCard report={localInspectReport} />
                <div className="aw-tier__actions">
                  <button
                    type="button"
                    className="aw-btn aw-btn--primary aw-btn--sm"
                    disabled={localInspectReport.status === 'blocked' || busyKey !== null}
                    onClick={() => void handleInstallLocal()}
                  >
                    {busyKey === 'install-local'
                      ? t('common.loading')
                      : t('workbenchAssistants.inbox.confirmInstallBtn')}
                  </button>
                  <button
                    type="button"
                    className="aw-btn aw-btn--ghost aw-btn--sm"
                    onClick={() => {
                      setLocalInspectReport(null);
                      setLocalZipBase64(null);
                      setLocalZipFilename('');
                    }}
                  >
                    {t('common.cancel')}
                  </button>
                </div>
              </div>
            )}
          </section>

          {/* Section 3: Installed Managed Packages & C4 Status */}
          <section className="aw-card">
            <header className="aw-card__head">
              <h3>{t('workbenchAssistants.inbox.installedTitle')}</h3>
              <span className="aw-pill aw-pill--neutral aw-tabular">{installedPackages.length}</span>
            </header>

            {verifySummary && (
              <p className="aw-muted">
                {t('workbenchAssistants.inbox.verifyCompleted', {
                  checked: verifySummary.checked_count,
                  allowed: verifySummary.allowed_count,
                  disabled: verifySummary.disabled_count,
                })}
              </p>
            )}

            {installedPackages.length === 0 ? (
              <p className="aw-muted">{t('workbenchAssistants.inbox.noInstalled')}</p>
            ) : (
              <ul className="aw-record-list">
                {installedPackages.map((pkg) => (
                  <li key={pkg.install_id} className="aw-record-item">
                    <div className="aw-record-item__head">
                      <div className="aw-inline-status">
                        <strong className="aw-mono">{pkg.package_key}</strong>
                        <span className="aw-pill aw-pill--neutral">
                          {t(`workbenchAssistants.inbox.source.${pkg.source}`)}
                        </span>
                        <span className={`aw-pill aw-pill--${getInstallStatusTone(pkg.status)}`}>
                          {t(`workbenchAssistants.inbox.pkgStatus.${pkg.status}`)}
                        </span>
                        <code className="aw-mono">{shortDigest(pkg.content_digest, 10)}</code>
                      </div>
                      <button
                        type="button"
                        className="aw-icon-btn"
                        disabled={busyKey !== null}
                        title={t('workbenchAssistants.inbox.uninstallBtn')}
                        aria-label={t('workbenchAssistants.inbox.uninstallBtn')}
                        onClick={() => void handleUninstall(pkg.install_id)}
                      >
                        <Trash2 size={14} aria-hidden />
                      </button>
                    </div>
                    {pkg.reason_code && (
                      <small className="aw-tone-warn">
                        {t('workbenchAssistants.inbox.reasonPrefix')}
                        {pkg.reason_code}
                      </small>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </section>
        </div>
      </div>
    </div>
  );
}
