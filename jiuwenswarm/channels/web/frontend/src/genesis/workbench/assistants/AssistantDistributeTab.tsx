/**
 * Distribute Tab (P7.0 - P7.3):
 * - C7 connection & storage quota strip
 * - P7.0 candidate ZIP export preview, round-trip self-check, local download & C5 sync
 * - Tier 2: C6 peer share composer (colleague search, idempotency key, sent list & revoke)
 * - Tier 3: C6 enterprise review submission composer (self-reported evidence, resubmit link, withdraw)
 * - Portability preflight report
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  CloudUpload,
  Download,
  FileArchive,
  Lock,
  RefreshCw,
  Search,
  Send,
  Share2,
  ShieldCheck,
  Undo2,
  X,
} from 'lucide-react';
import { useTranslation } from 'react-i18next';
import {
  AssistantApiError,
  createShareApi,
  createSubmissionApi,
  exportBundleApi,
  exportPreviewApi,
  fetchDistributionOverviewApi,
  refreshDistributionPolicyApi,
  revokeShareApi,
  searchRecipientCandidatesApi,
  syncAssistantRevisionApi,
  withdrawSubmissionApi,
} from './assistantsApi';
import {
  computeStorageUsageRatio,
  formatByteSize,
  getInstallStatusTone,
  getPlatformErrorKey,
  isOwnLocalAppAssistant,
  shortDigest,
} from './assistantUxHelpers';
import type {
  AssistantDetailPayload,
  DistributionOverviewPayload,
  ExportPreviewPayload,
  RecipientCandidate,
  ShareSentItem,
  SubmissionItem,
} from './types';

interface AssistantDistributeTabProps {
  detail: AssistantDetailPayload;
  onPolicyRefreshed?: () => void;
}

function makeIdempotencyKey(prefix: string): string {
  const rand = Math.random().toString(36).slice(2, 10);
  return `${prefix}-${Date.now().toString(36)}-${rand}`;
}

function triggerZipDownload(filename: string, zipBase64: string): void {
  const binary = window.atob(zipBase64);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) {
    bytes[i] = binary.charCodeAt(i);
  }
  const blob = new Blob([bytes], { type: 'application/zip' });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function AssistantDistributeTab({
  detail,
  onPolicyRefreshed,
}: AssistantDistributeTabProps) {
  const { t } = useTranslation();
  const { gates, portability, policy, workspace } = detail;
  const packageKey = workspace.package_key;
  const latestRevNo = workspace.latest_revision_no;
  const ownApp = isOwnLocalAppAssistant(workspace);

  const [overview, setOverview] = useState<DistributionOverviewPayload | null>(null);
  const [loadingOverview, setLoadingOverview] = useState(false);
  const [preview, setPreview] = useState<ExportPreviewPayload | null>(null);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<{ tone: 'safe' | 'warn' | 'danger'; text: string } | null>(null);

  // Tier 2: Share composer state
  const [shareQuery, setShareQuery] = useState('');
  const [candidates, setCandidates] = useState<RecipientCandidate[]>([]);
  const [searchingRecipients, setSearchingRecipients] = useState(false);
  const [selectedRecipients, setSelectedRecipients] = useState<RecipientCandidate[]>([]);
  const [shareTermDays, setShareTermDays] = useState<string>(
    String(Math.min(30, policy.limits.share_max_term_days ?? 90)),
  );
  const [shareNote, setShareNote] = useState('');
  const [confirmRevokeId, setConfirmRevokeId] = useState<string | null>(null);
  const shareIdemRef = useRef<string>(makeIdempotencyKey('share'));
  const overviewGenRef = useRef<number>(0);

  // Tier 3: Review submission composer state
  const [subSummary, setSubSummary] = useState('');
  const [subReason, setSubReason] = useState('');
  const [subAudienceNote, setSubAudienceNote] = useState('');
  const [prevSubmissionId, setPrevSubmissionId] = useState('');
  const subIdemRef = useRef<string>(makeIdempotencyKey('sub'));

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
    const gen = ++overviewGenRef.current;
    setLoadingOverview(true);
    try {
      const data = await fetchDistributionOverviewApi(packageKey);
      if (gen !== overviewGenRef.current) return;
      setOverview(data);
    } catch (err) {
      if (gen !== overviewGenRef.current) return;
      showError(err);
    } finally {
      if (gen === overviewGenRef.current) {
        setLoadingOverview(false);
      }
    }
  }, [packageKey, showError]);

  useEffect(() => {
    setPreview(null);
    setFeedback(null);
    setSelectedRecipients([]);
    setCandidates([]);
    setShareQuery('');
    setConfirmRevokeId(null);
    shareIdemRef.current = makeIdempotencyKey('share');
    subIdemRef.current = makeIdempotencyKey('sub');
    void loadOverview();
  }, [packageKey, latestRevNo, loadOverview]);

  const effectivePolicy = overview?.policy ?? policy;
  const auth = overview?.auth;
  const syncedRevision = useMemo(() => {
    if (preview?.synced_revision) return preview.synced_revision;
    return (
      overview?.synced_revisions.find(
        (item) => item.package_key === packageKey && item.local_revision_no === latestRevNo,
      ) ?? null
    );
  }, [overview, preview, packageKey, latestRevNo]);

  const storageUsage = useMemo(
    () =>
      computeStorageUsageRatio(
        effectivePolicy.limits.storage_used_bytes,
        effectivePolicy.limits.storage_bytes_per_user,
      ),
    [effectivePolicy.limits.storage_used_bytes, effectivePolicy.limits.storage_bytes_per_user],
  );

  const resubmittableSubmissions = useMemo(
    () =>
      (overview?.submissions ?? []).filter(
        (item) => item.status === 'returned' || item.status === 'rejected',
      ),
    [overview?.submissions],
  );

  const hasPendingSubmission = useMemo(
    () => (overview?.submissions ?? []).some((item) => item.status === 'pending_review'),
    [overview?.submissions],
  );

  const canSyncRemote =
    !ownApp &&
    latestRevNo > 0 &&
    Boolean(auth?.authenticated) &&
    Boolean(auth?.has_assist_scope) &&
    !effectivePolicy.offline_expired &&
    portability.exportable_to_platform &&
    Boolean(effectivePolicy.capabilities.personal.allowed || effectivePolicy.capabilities.enterprise_dev.allowed);

  const handleRefreshPolicy = async () => {
    setBusyAction('refresh-policy');
    setFeedback(null);
    try {
      await refreshDistributionPolicyApi();
      await loadOverview();
      onPolicyRefreshed?.();
      setFeedback({ tone: 'safe', text: t('workbenchAssistants.distribute.policyRefreshed') });
    } catch (err) {
      showError(err);
    } finally {
      setBusyAction(null);
    }
  };

  const handleExportPreview = async () => {
    setBusyAction('export-preview');
    setFeedback(null);
    try {
      const data = await exportPreviewApi(packageKey, latestRevNo || undefined);
      setPreview(data);
      setFeedback({
        tone: data.scan.pii_found ? 'warn' : 'safe',
        text: data.scan.pii_found
          ? t('workbenchAssistants.distribute.previewReadyWithPii')
          : t('workbenchAssistants.distribute.previewReady'),
      });
    } catch (err) {
      showError(err);
    } finally {
      setBusyAction(null);
    }
  };

  const handleDownloadZip = async () => {
    setBusyAction('download-zip');
    setFeedback(null);
    try {
      const bundle = await exportBundleApi(packageKey, latestRevNo || undefined);
      triggerZipDownload(bundle.filename, bundle.zip_base64);
      setFeedback({
        tone: 'safe',
        text: t('workbenchAssistants.distribute.downloadedZip', {
          filename: bundle.filename,
          size: formatByteSize(bundle.size_bytes),
        }),
      });
    } catch (err) {
      showError(err);
    } finally {
      setBusyAction(null);
    }
  };

  const handleSyncToPlatform = async () => {
    setBusyAction('sync');
    setFeedback(null);
    try {
      const res = await syncAssistantRevisionApi(packageKey, latestRevNo || undefined);
      await loadOverview();
      setFeedback({
        tone: 'safe',
        text: t('workbenchAssistants.distribute.syncedSuccess', {
          rev: res.synced_revision.remote_revision_no,
          digest: shortDigest(res.synced_revision.content_digest),
        }),
      });
    } catch (err) {
      showError(err);
    } finally {
      setBusyAction(null);
    }
  };

  const handleSearchRecipients = async () => {
    const q = shareQuery.trim();
    if (q.length < 2) {
      setCandidates([]);
      return;
    }
    setSearchingRecipients(true);
    try {
      const res = await searchRecipientCandidatesApi(q);
      setCandidates(res.data || []);
    } catch (err) {
      showError(err);
    } finally {
      setSearchingRecipients(false);
    }
  };

  const toggleRecipient = (candidate: RecipientCandidate) => {
    const exists = selectedRecipients.some((r) => r.user_id === candidate.user_id);
    if (exists) {
      setSelectedRecipients((prev) => prev.filter((r) => r.user_id !== candidate.user_id));
      shareIdemRef.current = makeIdempotencyKey('share');
      return;
    }
    const maxCount = effectivePolicy.limits.share_max_recipients;
    if (selectedRecipients.length >= maxCount) {
      setFeedback({
        tone: 'warn',
        text: t('workbenchAssistants.distribute.maxRecipientsReached', { max: maxCount }),
      });
      return;
    }
    setSelectedRecipients((prev) => [...prev, candidate]);
    shareIdemRef.current = makeIdempotencyKey('share');
  };

  const handleSendShare = async () => {
    if (!syncedRevision || selectedRecipients.length === 0) return;
    setBusyAction('create-share');
    setFeedback(null);
    try {
      const parsedDays = shareTermDays.trim() ? Number(shareTermDays) : undefined;
      await createShareApi({
        package_id: syncedRevision.remote_package_id,
        revision_no: syncedRevision.remote_revision_no,
        recipient_user_ids: selectedRecipients.map((r) => r.user_id),
        term_days: parsedDays && Number.isFinite(parsedDays) ? parsedDays : undefined,
        note: shareNote.trim(),
        idempotency_key: shareIdemRef.current,
      });
      setSelectedRecipients([]);
      setShareNote('');
      setCandidates([]);
      setShareQuery('');
      shareIdemRef.current = makeIdempotencyKey('share');
      await loadOverview();
      setFeedback({ tone: 'safe', text: t('workbenchAssistants.distribute.shareCreated') });
    } catch (err) {
      showError(err);
    } finally {
      setBusyAction(null);
    }
  };

  const handleRevokeShare = async (shareId: string) => {
    setBusyAction(`revoke-${shareId}`);
    setFeedback(null);
    try {
      await revokeShareApi(shareId);
      setConfirmRevokeId(null);
      await loadOverview();
      setFeedback({ tone: 'safe', text: t('workbenchAssistants.distribute.shareRevoked') });
    } catch (err) {
      showError(err);
    } finally {
      setBusyAction(null);
    }
  };

  const handleCreateSubmission = async () => {
    if (!syncedRevision || !subSummary.trim()) return;
    setBusyAction('create-submission');
    setFeedback(null);
    try {
      await createSubmissionApi({
        package_id: syncedRevision.remote_package_id,
        revision_no: syncedRevision.remote_revision_no,
        package_key: packageKey,
        local_revision_no: latestRevNo,
        summary: subSummary.trim(),
        submit_reason: subReason.trim(),
        suggested_audience_note: subAudienceNote.trim(),
        previous_submission_id: prevSubmissionId || undefined,
        idempotency_key: subIdemRef.current,
      });
      setSubSummary('');
      setSubReason('');
      setSubAudienceNote('');
      setPrevSubmissionId('');
      subIdemRef.current = makeIdempotencyKey('sub');
      await loadOverview();
      setFeedback({ tone: 'safe', text: t('workbenchAssistants.distribute.submissionCreated') });
    } catch (err) {
      showError(err);
    } finally {
      setBusyAction(null);
    }
  };

  const handleWithdrawSubmission = async (submissionId: string) => {
    setBusyAction(`withdraw-${submissionId}`);
    setFeedback(null);
    try {
      await withdrawSubmissionApi(submissionId);
      await loadOverview();
      setFeedback({ tone: 'safe', text: t('workbenchAssistants.distribute.submissionWithdrawn') });
    } catch (err) {
      showError(err);
    } finally {
      setBusyAction(null);
    }
  };

  const sentShares: ShareSentItem[] = overview?.sent_shares ?? [];
  const submissions: SubmissionItem[] = overview?.submissions ?? [];

  return (
    <div className="aw-stack">
      {/* Connection, C7 Policy & Quota Strip */}
      <section className="aw-card">
        <header className="aw-card__head">
          <div className="aw-inline-status">
            {gates.transport_enabled ? (
              <ShieldCheck size={16} aria-hidden className="aw-tone-safe" />
            ) : (
              <Lock size={16} aria-hidden />
            )}
            <h3>{t('workbenchAssistants.distribute.channelTitle')}</h3>
            <span
              className={`aw-pill aw-pill--${
                gates.transport_enabled ? 'safe' : effectivePolicy.offline_expired ? 'danger' : 'warn'
              }`}
            >
              {gates.transport_enabled
                ? t('workbenchAssistants.distribute.channelConnected')
                : effectivePolicy.offline_expired
                  ? t('workbenchAssistants.policy.offlineExpired')
                  : auth && auth.authenticated && !auth.has_assist_scope
                    ? t('workbenchAssistants.distribute.scopeMissingBadge')
                    : t('workbenchAssistants.distribute.channelLocalOnly')}
            </span>
          </div>
          <button
            type="button"
            className="aw-btn aw-btn--secondary aw-btn--sm"
            disabled={busyAction !== null || loadingOverview}
            onClick={() => void handleRefreshPolicy()}
          >
            <RefreshCw size={13} aria-hidden />
            {t('workbenchAssistants.distribute.refreshPolicy')}
          </button>
        </header>

        <p className="aw-muted">{t(gates.transport_note_key)}</p>

        {effectivePolicy.authenticated && effectivePolicy.limits.storage_bytes_per_user != null && (
          <div className="aw-quota-box">
            <div className="aw-quota-box__head">
              <span>{t('workbenchAssistants.distribute.storageQuota')}</span>
              <span className="aw-tabular">
                {formatByteSize(effectivePolicy.limits.storage_used_bytes)} /{' '}
                {formatByteSize(effectivePolicy.limits.storage_bytes_per_user)} ({storageUsage.percent}%)
              </span>
            </div>
            <div className="aw-quota-bar" aria-hidden>
              <span
                className={`aw-quota-bar__fill${
                  storageUsage.exceeded
                    ? ' is-danger'
                    : storageUsage.nearLimit
                      ? ' is-warn'
                      : ''
                }`}
                style={{ width: `${storageUsage.percent}%` }}
              />
            </div>
          </div>
        )}
      </section>

      {feedback && (
        <div
          className={`aw-banner aw-banner--${
            feedback.tone === 'safe' ? 'info' : feedback.tone
          }`}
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

      {ownApp && (
        <div className="aw-banner aw-banner--warn">
          <AlertTriangle size={15} aria-hidden />
          <span>{t('workbenchAssistants.distribute.ownAppBlocked')}</span>
        </div>
      )}

      {/* P7.0 Candidate Package Export, Round-Trip Self-Check & C5 Sync */}
      {!ownApp && (
        <section className="aw-card">
          <header className="aw-card__head">
            <div className="aw-inline-status">
              <FileArchive size={16} aria-hidden />
              <h3>{t('workbenchAssistants.distribute.packageTitle')}</h3>
              {syncedRevision && (
                <span className="aw-pill aw-pill--safe aw-tabular">
                  {t('workbenchAssistants.distribute.syncedBadge', {
                    rev: syncedRevision.remote_revision_no,
                  })}
                </span>
              )}
            </div>
            <span className="aw-muted aw-tabular">
              {latestRevNo > 0
                ? t('workbenchAssistants.distribute.targetRevision', { rev: latestRevNo })
                : t('workbenchAssistants.gates.needFrozenRevision')}
            </span>
          </header>

          <p className="aw-muted">{t('workbenchAssistants.distribute.outboundBoundaryNote')}</p>

          <div className="aw-tier__actions">
            <button
              type="button"
              className="aw-btn aw-btn--secondary aw-btn--sm"
              disabled={latestRevNo <= 0 || busyAction !== null}
              onClick={() => void handleExportPreview()}
            >
              <ShieldCheck size={14} aria-hidden />
              {busyAction === 'export-preview'
                ? t('common.loading')
                : t('workbenchAssistants.distribute.runExportPreview')}
            </button>
            <button
              type="button"
              className="aw-btn aw-btn--secondary aw-btn--sm"
              disabled={latestRevNo <= 0 || !portability.exportable_to_platform || busyAction !== null}
              onClick={() => void handleDownloadZip()}
            >
              <Download size={14} aria-hidden />
              {t('workbenchAssistants.distribute.downloadZip')}
            </button>
            <button
              type="button"
              className="aw-btn aw-btn--primary aw-btn--sm"
              disabled={!canSyncRemote || busyAction !== null}
              onClick={() => void handleSyncToPlatform()}
            >
              <CloudUpload size={14} aria-hidden />
              {busyAction === 'sync'
                ? t('common.loading')
                : syncedRevision
                  ? t('workbenchAssistants.distribute.resyncToPlatform')
                  : t('workbenchAssistants.distribute.syncToPlatform')}
            </button>
          </div>

          {preview && (
            <div className="aw-preview-panel">
              <div className="aw-kv-grid">
                <div>
                  <span className="aw-muted">{t('workbenchAssistants.distribute.bundleSha')}</span>
                  <code className="aw-mono">{shortDigest(preview.bundle_sha256, 16)}</code>
                </div>
                <div>
                  <span className="aw-muted">{t('workbenchAssistants.distribute.contentDigest')}</span>
                  <code className="aw-mono">{shortDigest(preview.content_digest, 16)}</code>
                </div>
                <div>
                  <span className="aw-muted">{t('workbenchAssistants.distribute.packageSize')}</span>
                  <span className="aw-tabular">
                    {formatByteSize(preview.size_bytes)} / {formatByteSize(preview.max_bytes)}
                  </span>
                </div>
                <div>
                  <span className="aw-muted">{t('workbenchAssistants.distribute.roundtripCheck')}</span>
                  <span
                    className={`aw-pill aw-pill--${
                      preview.roundtrip_verified ? 'safe' : 'danger'
                    }`}
                  >
                    {preview.roundtrip_verified
                      ? t('workbenchAssistants.distribute.roundtripPassed')
                      : t('workbenchAssistants.distribute.roundtripFailed')}
                  </span>
                </div>
                <div>
                  <span className="aw-muted">{t('workbenchAssistants.distribute.scanStatus')}</span>
                  <span
                    className={`aw-pill aw-pill--${preview.scan.pii_found ? 'warn' : 'safe'}`}
                  >
                    {preview.scan.pii_found
                      ? t('workbenchAssistants.distribute.scanWarnings', {
                          count: preview.scan.pii.length,
                        })
                      : t('workbenchAssistants.distribute.scanClean')}
                  </span>
                </div>
                <div>
                  <span className="aw-muted">{t('workbenchAssistants.distribute.installability')}</span>
                  <span
                    className={`aw-pill aw-pill--${getInstallStatusTone(preview.install_report.status)}`}
                  >
                    {t(`workbenchAssistants.installReport.status.${preview.install_report.status}`)}
                  </span>
                </div>
              </div>
              {preview.exceeds_quota && (
                <div className="aw-banner aw-banner--danger">
                  <AlertTriangle size={14} aria-hidden />
                  <span>{t('workbenchAssistants.errors.quotaExceeded')}</span>
                </div>
              )}
            </div>
          )}
        </section>
      )}

      {/* Tier 1: Local Personal */}
      <section className="aw-tier aw-tier--active">
        <span className="aw-tier__badge aw-tabular">1</span>
        <div className="aw-tier__body">
          <div className="aw-inline-status">
            <h3>{t('workbenchAssistants.distribute.tier1Title')}</h3>
            <span className="aw-pill aw-pill--safe">{t('workbenchAssistants.distribute.currentTier')}</span>
          </div>
          <p className="aw-muted">{t('workbenchAssistants.distribute.tier1Desc')}</p>
        </div>
      </section>

      {/* Tier 2: Peer Share (C6) */}
      {!ownApp && (
        <section className="aw-tier">
          <span className="aw-tier__badge aw-tabular">2</span>
          <div className="aw-tier__body">
            <div className="aw-inline-status">
              <h3>{t('workbenchAssistants.distribute.tier2Title')}</h3>
              <span className={`aw-pill aw-pill--${gates.share.eligible ? 'safe' : 'warn'}`}>
                {gates.share.eligible
                  ? t('workbenchAssistants.distribute.gatePassed')
                  : t('workbenchAssistants.distribute.gateBlocked')}
              </span>
            </div>
            <p className="aw-muted">
              {t('workbenchAssistants.distribute.tier2Desc', {
                days: effectivePolicy.limits.share_max_term_days ?? 90,
                maxRecipients: effectivePolicy.limits.share_max_recipients,
              })}
            </p>
            {gates.share.blockers.length > 0 && (
              <ul className="aw-blocker-list">
                {gates.share.blockers.map((b) => (
                  <li key={b.code}>
                    <AlertTriangle size={13} aria-hidden />
                    <span>{t(b.detail_key)}</span>
                  </li>
                ))}
              </ul>
            )}

            {gates.transport_enabled && gates.share.eligible && (
              <div className="aw-subform">
                {!syncedRevision ? (
                  <p className="aw-muted">{t('workbenchAssistants.distribute.syncFirstToShare')}</p>
                ) : (
                  <>
                    <div className="aw-inline-form">
                      <div className="aw-search-box aw-grow">
                        <Search size={14} aria-hidden />
                        <input
                          type="search"
                          value={shareQuery}
                          onChange={(e) => setShareQuery(e.target.value)}
                          onKeyDown={(e) => {
                            if (e.key === 'Enter') {
                              e.preventDefault();
                              void handleSearchRecipients();
                            }
                          }}
                          placeholder={t('workbenchAssistants.distribute.searchColleaguePlaceholder')}
                          aria-label={t('workbenchAssistants.distribute.searchColleaguePlaceholder')}
                        />
                      </div>
                      <button
                        type="button"
                        className="aw-btn aw-btn--secondary aw-btn--sm"
                        disabled={shareQuery.trim().length < 2 || searchingRecipients}
                        onClick={() => void handleSearchRecipients()}
                      >
                        {searchingRecipients
                          ? t('common.loading')
                          : t('workbenchAssistants.distribute.searchColleagueBtn')}
                      </button>
                    </div>

                    {candidates.length > 0 && (
                      <div className="aw-chip-picker">
                        {candidates.map((cand) => {
                          const picked = selectedRecipients.some((r) => r.user_id === cand.user_id);
                          return (
                            <button
                              key={cand.user_id}
                              type="button"
                              className={`aw-chip${picked ? ' is-active' : ''}`}
                              aria-pressed={picked}
                              onClick={() => toggleRecipient(cand)}
                            >
                              {cand.display_name} ({cand.username})
                            </button>
                          );
                        })}
                      </div>
                    )}

                    {selectedRecipients.length > 0 && (
                      <div className="aw-selected-pills">
                        {selectedRecipients.map((r) => (
                          <span key={r.user_id} className="aw-pill aw-pill--safe">
                            {r.display_name}
                            <button
                              type="button"
                              className="aw-pill-remove"
                              aria-label={t('common.delete')}
                              onClick={() => toggleRecipient(r)}
                            >
                              <X size={11} aria-hidden />
                            </button>
                          </span>
                        ))}
                      </div>
                    )}

                    <div className="aw-form-row">
                      <label className="aw-field">
                        <span>{t('workbenchAssistants.distribute.shareTermLabel')}</span>
                        <input
                          type="number"
                          min={1}
                          max={effectivePolicy.limits.share_max_term_days ?? 365}
                          value={shareTermDays}
                          onChange={(e) => {
                            setShareTermDays(e.target.value);
                            shareIdemRef.current = makeIdempotencyKey('share');
                          }}
                        />
                      </label>
                      <label className="aw-field aw-grow">
                        <span>{t('workbenchAssistants.distribute.shareNoteLabel')}</span>
                        <input
                          type="text"
                          maxLength={200}
                          value={shareNote}
                          onChange={(e) => {
                            setShareNote(e.target.value);
                            shareIdemRef.current = makeIdempotencyKey('share');
                          }}
                          placeholder={t('workbenchAssistants.distribute.shareNotePlaceholder')}
                        />
                      </label>
                    </div>

                    <div className="aw-tier__actions">
                      <button
                        type="button"
                        className="aw-btn aw-btn--primary aw-btn--sm"
                        disabled={selectedRecipients.length === 0 || busyAction !== null}
                        onClick={() => void handleSendShare()}
                      >
                        <Share2 size={14} aria-hidden />
                        {busyAction === 'create-share'
                          ? t('common.loading')
                          : t('workbenchAssistants.distribute.sendShareBtn')}
                      </button>
                    </div>
                  </>
                )}
              </div>
            )}

            {sentShares.length > 0 && (
              <div className="aw-history-block">
                <h4>{t('workbenchAssistants.distribute.sentSharesTitle')}</h4>
                <ul className="aw-record-list">
                  {sentShares.map((item) => (
                    <li key={item.share_id} className="aw-record-item">
                      <div className="aw-record-item__head">
                        <div className="aw-inline-status">
                          <span className="aw-pill aw-pill--neutral aw-tabular">r{item.revision_no}</span>
                          <span
                            className={`aw-pill aw-pill--${
                              item.state === 'active' ? 'safe' : item.state === 'paused' ? 'warn' : 'danger'
                            }`}
                          >
                            {t(`workbenchAssistants.distribute.shareState.${item.state}`)}
                          </span>
                          <span className="aw-muted">
                            {item.recipients
                              .map(
                                (r) =>
                                  `${r.display_name} (${t(`workbenchAssistants.distribute.recipientStatus.${r.status}`)})`,
                              )
                              .join('、')}
                          </span>
                        </div>
                        {item.state === 'active' && (
                          confirmRevokeId === item.share_id ? (
                            <div className="aw-row-actions">
                              <button
                                type="button"
                                className="aw-btn aw-btn--secondary aw-btn--sm"
                                onClick={() => setConfirmRevokeId(null)}
                              >
                                {t('common.cancel')}
                              </button>
                              <button
                                type="button"
                                className="aw-btn aw-btn--primary aw-btn--sm"
                                disabled={busyAction !== null}
                                onClick={() => void handleRevokeShare(item.share_id)}
                              >
                                {t('workbenchAssistants.distribute.confirmRevokeBtn')}
                              </button>
                            </div>
                          ) : (
                            <button
                              type="button"
                              className="aw-btn aw-btn--ghost aw-btn--sm"
                              onClick={() => setConfirmRevokeId(item.share_id)}
                            >
                              <Undo2 size={13} aria-hidden />
                              {t('workbenchAssistants.distribute.revokeShareBtn')}
                            </button>
                          )
                        )}
                      </div>
                      {item.note && <small className="aw-muted">{item.note}</small>}
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        </section>
      )}

      {/* Tier 3: Enterprise Review Submission (C6) */}
      {!ownApp && (
        <section className="aw-tier">
          <span className="aw-tier__badge aw-tabular">3</span>
          <div className="aw-tier__body">
            <div className="aw-inline-status">
              <h3>{t('workbenchAssistants.distribute.tier3Title')}</h3>
              <span className={`aw-pill aw-pill--${gates.submit_review.eligible ? 'safe' : 'warn'}`}>
                {gates.submit_review.eligible
                  ? t('workbenchAssistants.distribute.gatePassed')
                  : t('workbenchAssistants.distribute.gateBlocked')}
              </span>
            </div>
            <p className="aw-muted">{t('workbenchAssistants.distribute.tier3Desc')}</p>
            {gates.submit_review.blockers.length > 0 && (
              <ul className="aw-blocker-list">
                {gates.submit_review.blockers.map((b) => (
                  <li key={b.code}>
                    <AlertTriangle size={13} aria-hidden />
                    <span>{t(b.detail_key)}</span>
                  </li>
                ))}
              </ul>
            )}

            {gates.transport_enabled && gates.submit_review.eligible && (
              <div className="aw-subform">
                {!syncedRevision ? (
                  <p className="aw-muted">{t('workbenchAssistants.distribute.syncFirstToSubmit')}</p>
                ) : hasPendingSubmission ? (
                  <p className="aw-muted">{t('workbenchAssistants.distribute.pendingSubmissionExists')}</p>
                ) : (
                  <>
                    <label className="aw-field">
                      <span>{t('workbenchAssistants.distribute.subSummaryLabel')}</span>
                      <textarea
                        rows={2}
                        maxLength={500}
                        value={subSummary}
                        onChange={(e) => {
                          setSubSummary(e.target.value);
                          subIdemRef.current = makeIdempotencyKey('sub');
                        }}
                        placeholder={t('workbenchAssistants.distribute.subSummaryPlaceholder')}
                      />
                    </label>
                    <div className="aw-form-row">
                      <label className="aw-field aw-grow">
                        <span>{t('workbenchAssistants.distribute.subReasonLabel')}</span>
                        <input
                          type="text"
                          maxLength={500}
                          value={subReason}
                          onChange={(e) => {
                            setSubReason(e.target.value);
                            subIdemRef.current = makeIdempotencyKey('sub');
                          }}
                          placeholder={t('workbenchAssistants.distribute.subReasonPlaceholder')}
                        />
                      </label>
                      <label className="aw-field aw-grow">
                        <span>{t('workbenchAssistants.distribute.subAudienceLabel')}</span>
                        <input
                          type="text"
                          maxLength={200}
                          value={subAudienceNote}
                          onChange={(e) => {
                            setSubAudienceNote(e.target.value);
                            subIdemRef.current = makeIdempotencyKey('sub');
                          }}
                          placeholder={t('workbenchAssistants.distribute.subAudiencePlaceholder')}
                        />
                      </label>
                    </div>
                    {resubmittableSubmissions.length > 0 && (
                      <label className="aw-field">
                        <span>{t('workbenchAssistants.distribute.previousSubmissionLabel')}</span>
                        <select
                          value={prevSubmissionId}
                          onChange={(e) => {
                            setPrevSubmissionId(e.target.value);
                            subIdemRef.current = makeIdempotencyKey('sub');
                          }}
                        >
                          <option value="">{t('workbenchAssistants.distribute.previousSubmissionNone')}</option>
                          {resubmittableSubmissions.map((item) => (
                            <option key={item.submission_id} value={item.submission_id}>
                              r{item.revision_no} · {t(`workbenchAssistants.distribute.submissionState.${item.status}`)}
                            </option>
                          ))}
                        </select>
                      </label>
                    )}
                    <p className="aw-muted">
                      {t('workbenchAssistants.distribute.selfReportedEvidenceNote')}
                    </p>
                    <div className="aw-tier__actions">
                      <button
                        type="button"
                        className="aw-btn aw-btn--primary aw-btn--sm"
                        disabled={!subSummary.trim() || busyAction !== null}
                        onClick={() => void handleCreateSubmission()}
                      >
                        <Send size={14} aria-hidden />
                        {busyAction === 'create-submission'
                          ? t('common.loading')
                          : t('workbenchAssistants.distribute.submitReviewBtn')}
                      </button>
                    </div>
                  </>
                )}
              </div>
            )}

            {submissions.length > 0 && (
              <div className="aw-history-block">
                <h4>{t('workbenchAssistants.distribute.mySubmissionsTitle')}</h4>
                <ul className="aw-record-list">
                  {submissions.map((item) => (
                    <li key={item.submission_id} className="aw-record-item">
                      <div className="aw-record-item__head">
                        <div className="aw-inline-status">
                          <span className="aw-pill aw-pill--neutral aw-tabular">r{item.revision_no}</span>
                          <span
                            className={`aw-pill aw-pill--${
                              item.status === 'approved'
                                ? 'safe'
                                : item.status === 'pending_review'
                                  ? 'warn'
                                  : 'danger'
                            }`}
                          >
                            {t(`workbenchAssistants.distribute.submissionState.${item.status}`)}
                          </span>
                          <span className="aw-pill aw-pill--neutral">
                            {t('workbenchAssistants.distribute.riskTierBadge', { tier: item.risk_tier })}
                          </span>
                        </div>
                        {item.status === 'pending_review' && (
                          <button
                            type="button"
                            className="aw-btn aw-btn--ghost aw-btn--sm"
                            disabled={busyAction !== null}
                            onClick={() => void handleWithdrawSubmission(item.submission_id)}
                          >
                            <Undo2 size={13} aria-hidden />
                            {t('workbenchAssistants.distribute.withdrawSubmissionBtn')}
                          </button>
                        )}
                      </div>
                      <p className="aw-muted">{item.summary}</p>
                      {item.status === 'approved' && (
                        <small className="aw-tone-safe">
                          {t('workbenchAssistants.distribute.approvedNotPublishedHint')}
                        </small>
                      )}
                      {item.decision?.comment && (
                        <small className="aw-muted">
                          {t('workbenchAssistants.distribute.reviewCommentPrefix')}
                          {item.decision.comment}
                        </small>
                      )}
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        </section>
      )}

      {/* Portability Preflight Report */}
      <section className="aw-card">
        <header className="aw-card__head">
          <h3>
            <ShieldCheck size={16} aria-hidden />
            {t('workbenchAssistants.distribute.portabilityTitle')}
          </h3>
          <span className={`aw-pill aw-pill--${portability.exportable_to_platform ? 'safe' : 'warn'}`}>
            {portability.exportable_to_platform
              ? t('workbenchAssistants.distribute.portabilityOk')
              : t('workbenchAssistants.distribute.portabilityBlocked')}
          </span>
        </header>
        {portability.issues.length === 0 ? (
          <p className="aw-inline-status aw-tone-safe">
            <CheckCircle2 size={14} aria-hidden />
            {t('workbenchAssistants.distribute.portabilityClean')}
          </p>
        ) : (
          <ul className="aw-blocker-list">
            {portability.issues.map((issue, idx) => (
              <li key={`${issue.code}-${idx}`}>
                <AlertTriangle size={13} aria-hidden />
                <span>
                  {t(issue.detail_key)} ({issue.code})
                </span>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}
