/**
 * P6.3 / P6.4 Post-Run Bounded Supplement & Advisory Sub-Card rendered beneath verified main results.
 *
 * Enforces layered consent UX (Design §6.2 & §6.4):
 * - local_formatter -> inline_quick_apply (zero model call, zero data egress)
 * - local_subagent -> explicit_consent_card (lists projected fields, model_egress_zone, purpose)
 * - Output renders as an isolated secondary card labeled advisory_supplement; never mutates main report.
 */

import { useEffect, useRef, useState } from 'react';
import {
  AlertTriangle,
  Check,
  Copy,
  FileText,
  Lock,
  ShieldCheck,
  Sparkles,
  X,
} from 'lucide-react';
import { useTranslation } from 'react-i18next';
import {
  confirmExtensionRunApi,
  createExtensionPreviewApi,
  fetchExtensionDelegateConfigApi,
  type ExtensionPreviewRecord,
  type ExtensionRunRecord,
} from '../workbenchApi';
import { formatByteSize } from './assistantUxHelpers';

interface WorkbenchExtensionSupplementCardProps {
  sourceSessionId: string;
  sourceRunId: string;
  disabled?: boolean;
}

const FORMATTER_OPTIONS: Array<{ id: string; labelKey: string }> = [
  { id: 'summary_bullets@1', labelKey: 'workbenchAssistants.supplement.fmtBullets' },
  { id: 'markdown_brief@1', labelKey: 'workbenchAssistants.supplement.fmtBrief' },
  { id: 'table_highlight@1', labelKey: 'workbenchAssistants.supplement.fmtTable' },
];

const LOCAL_FORMATTER_DIGEST = '1'.repeat(64);
const LOCAL_SUBAGENT_DIGEST = '2'.repeat(64);

function makeRequestId(prefix: string): string {
  return `${prefix}_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 10)}`;
}

export function WorkbenchExtensionSupplementCard({
  sourceSessionId,
  sourceRunId,
  disabled = false,
}: WorkbenchExtensionSupplementCardProps) {
  const { t } = useTranslation();
  const [delegateEnabled, setDelegateEnabled] = useState(false);
  const [formatterId, setFormatterId] = useState<string>('summary_bullets@1');
  const [busy, setBusy] = useState(false);
  const [preview, setPreview] = useState<ExtensionPreviewRecord | null>(null);
  const [runs, setRuns] = useState<ExtensionRunRecord[]>([]);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [copiedId, setCopiedId] = useState<string | null>(null);
  const confirmReqIdRef = useRef<string>(makeRequestId('extreq'));
  const opSeqRef = useRef<number>(0);
  const mountedRef = useRef<boolean>(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    opSeqRef.current += 1;
    setPreview(null);
    setRuns([]);
    setErrorMsg(null);
    setBusy(false);
    confirmReqIdRef.current = makeRequestId('extreq');
  }, [sourceSessionId, sourceRunId]);

  useEffect(() => {
    let cancelled = false;
    void fetchExtensionDelegateConfigApi()
      .then((res) => {
        if (!cancelled) setDelegateEnabled(Boolean(res.delegate_config?.enabled));
      })
      .catch(() => {
        if (!cancelled) setDelegateEnabled(false);
      });
    return () => {
      cancelled = true;
    };
  }, [sourceSessionId, sourceRunId]);

  const handleRequestPreview = async (mode: 'formatter' | 'subagent') => {
    const seq = ++opSeqRef.current;
    setBusy(true);
    setErrorMsg(null);
    setPreview(null);
    confirmReqIdRef.current = makeRequestId('extreq');
    try {
      const isFormatter = mode === 'formatter';
      const contractId =
        isFormatter && formatterId === 'table_highlight@1'
          ? 'verified_summary_table@1'
          : 'status_counts@1';
      const res = await createExtensionPreviewApi({
        source_session_id: sourceSessionId,
        source_run_id: sourceRunId,
        extension_id: isFormatter ? `fmt-${formatterId}` : 'subagent-readonly-review',
        slot: isFormatter ? 'format_summary' : 'review_check',
        input_contract: contractId,
        receiver_kind: isFormatter ? 'local_formatter' : 'local_subagent',
        receiver_id: isFormatter ? formatterId : 'local-readonly-reviewer',
        receiver_revision_digest: isFormatter ? LOCAL_FORMATTER_DIGEST : LOCAL_SUBAGENT_DIGEST,
        purpose: isFormatter ? 'format' : 'review',
        model_egress_zone: 'local',
      });
      if (!mountedRef.current || opSeqRef.current !== seq) return;
      setPreview(res.preview);
    } catch (err) {
      if (!mountedRef.current || opSeqRef.current !== seq) return;
      setErrorMsg(
        err instanceof Error ? err.message : t('workbenchAssistants.extensions.errors.executionFailed'),
      );
    } finally {
      if (mountedRef.current && opSeqRef.current === seq) {
        setBusy(false);
      }
    }
  };

  const handleConfirmPreview = async () => {
    if (!preview) return;
    const seq = ++opSeqRef.current;
    setBusy(true);
    setErrorMsg(null);
    try {
      const res = await confirmExtensionRunApi({
        request_id: confirmReqIdRef.current,
        preview_id: preview.preview_id,
        preview_digest: preview.preview_digest,
        expected_source_state_version: preview.source_run_ref.source_state_version,
        required_by_parent_request: false,
      });
      if (!mountedRef.current || opSeqRef.current !== seq) return;
      setRuns((prev) => [res.run, ...prev.filter((r) => r.ext_run_id !== res.run.ext_run_id)]);
      setPreview(null);
      confirmReqIdRef.current = makeRequestId('extreq');
    } catch (err) {
      if (!mountedRef.current || opSeqRef.current !== seq) return;
      setErrorMsg(
        err instanceof Error ? err.message : t('workbenchAssistants.extensions.errors.executionFailed'),
      );
    } finally {
      if (mountedRef.current && opSeqRef.current === seq) {
        setBusy(false);
      }
    }
  };

  const handleCopyMarkdown = async (run: ExtensionRunRecord) => {
    const text =
      run.output?.formatted_markdown ||
      [run.output?.summary, ...(run.output?.highlights || [])].filter(Boolean).join('\n');
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
      setCopiedId(run.ext_run_id);
      window.setTimeout(() => setCopiedId((cur) => (cur === run.ext_run_id ? null : cur)), 1600);
    } catch {
      // Clipboard API unavailable in restricted webview
    }
  };

  return (
    <div
      className="mt-2.5 rounded-xl border p-3 text-[12px] space-y-2.5"
      style={{
        borderColor: 'var(--color-border-default)',
        background: 'var(--color-surface-page-accent)',
      }}
      data-testid="workbench-extension-supplement-card"
    >
      {/* Compact Trigger Bar */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-1.5 font-medium" style={{ color: 'var(--color-text-primary)' }}>
          <FileText size={13} aria-hidden />
          <span>{t('workbenchAssistants.supplement.barTitle')}</span>
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          <select
            className="rounded-md border px-2 py-1 text-[11.5px]"
            style={{
              borderColor: 'var(--color-border-default)',
              background: 'var(--color-surface-card)',
              color: 'var(--color-text-primary)',
            }}
            value={formatterId}
            disabled={disabled || busy}
            aria-label={t('workbenchAssistants.supplement.templateSelectAria')}
            onChange={(e) => setFormatterId(e.target.value)}
          >
            {FORMATTER_OPTIONS.map((opt) => (
              <option key={opt.id} value={opt.id}>
                {t(opt.labelKey)}
              </option>
            ))}
          </select>

          <button
            type="button"
            className="inline-flex items-center gap-1 rounded-md border px-2.5 py-1 text-[11.5px] font-medium transition"
            style={{
              borderColor: 'var(--color-border-accent)',
              background: 'var(--color-surface-card)',
              color: 'var(--color-brand-primary)',
            }}
            disabled={disabled || busy}
            onClick={() => void handleRequestPreview('formatter')}
          >
            <Sparkles size={12} aria-hidden />
            <span>{t('workbenchAssistants.supplement.formatBtn')}</span>
          </button>

          <button
            type="button"
            className="inline-flex items-center gap-1 rounded-md border px-2.5 py-1 text-[11.5px] font-medium transition"
            style={{
              borderColor: 'var(--color-border-default)',
              background: 'var(--color-surface-card)',
              color: delegateEnabled ? 'var(--color-text-primary)' : 'var(--color-text-secondary)',
              opacity: delegateEnabled ? 1 : 0.7,
            }}
            disabled={disabled || busy || !delegateEnabled}
            title={
              delegateEnabled
                ? t('workbenchAssistants.supplement.delegateBtn')
                : t('workbenchAssistants.extensions.errors.delegateDisabled')
            }
            onClick={() => void handleRequestPreview('subagent')}
          >
            {delegateEnabled ? <ShieldCheck size={12} aria-hidden /> : <Lock size={12} aria-hidden />}
            <span>{t('workbenchAssistants.supplement.delegateBtn')}</span>
          </button>
        </div>
      </div>

      {/* Inline Error Notice (Always confirms main report is preserved) */}
      {errorMsg && (
        <div
          className="flex items-start gap-2 rounded-lg px-2.5 py-2 text-[11.5px]"
          style={{
            background: 'var(--color-feedback-warning-subtle)',
            color: 'var(--color-feedback-warning)',
          }}
          role="status"
        >
          <AlertTriangle size={13} className="mt-0.5 shrink-0" aria-hidden />
          <span className="flex-1">
            {errorMsg} {t('workbenchAssistants.supplement.mainReportPreserved')}
          </span>
          <button type="button" onClick={() => setErrorMsg(null)} aria-label={t('common.close')}>
            <X size={12} aria-hidden />
          </button>
        </div>
      )}

      {/* Layered Confirmation Card */}
      {preview && (
        <div
          className="rounded-lg border p-2.5 space-y-2"
          style={{
            borderColor: 'var(--color-border-accent)',
            background: 'var(--color-surface-card)',
          }}
        >
          <div className="flex items-center justify-between gap-2">
            <strong className="text-[12px]" style={{ color: 'var(--color-text-strong)' }}>
              {preview.confirmation_mode === 'inline_quick_apply'
                ? t('workbenchAssistants.supplement.inlineConfirmTitle')
                : t('workbenchAssistants.supplement.explicitConsentTitle')}
            </strong>
            <span
              className="rounded-full px-2 py-0.5 text-[10.5px] font-medium"
              style={{
                background: 'var(--color-feedback-success-subtle)',
                color: 'var(--color-feedback-success-text)',
              }}
            >
              {preview.receiver.model_egress_zone === 'local'
                ? t('workbenchAssistants.supplement.localZeroEgress')
                : preview.receiver.model_egress_zone}
            </span>
          </div>

          <div className="text-[11.5px] space-y-0.5" style={{ color: 'var(--color-text-secondary)' }}>
            <div>
              {t('workbenchAssistants.supplement.projectedFieldsMeta', {
                contract: preview.input_contract,
                fields: preview.projected_field_names.join(', '),
                size: formatByteSize(preview.byte_size),
              })}
            </div>
            {preview.confirmation_mode === 'explicit_consent_card' && (
              <div>
                {t('workbenchAssistants.supplement.delegateConsentMeta', {
                  receiver: preview.receiver.id,
                  purpose: preview.receiver.purpose,
                })}
              </div>
            )}
          </div>

          <div className="flex items-center justify-end gap-2">
            <button
              type="button"
              className="rounded-md border px-2.5 py-1 text-[11.5px]"
              style={{
                borderColor: 'var(--color-border-default)',
                color: 'var(--color-text-secondary)',
              }}
              disabled={busy}
              onClick={() => setPreview(null)}
            >
              {t('common.cancel')}
            </button>
            <button
              type="button"
              className="rounded-md px-2.5 py-1 text-[11.5px] font-medium"
              style={{
                background: 'var(--color-brand-primary)',
                color: 'var(--color-text-on-brand)',
              }}
              disabled={busy}
              onClick={() => void handleConfirmPreview()}
            >
              {busy
                ? t('common.loading')
                : preview.confirmation_mode === 'inline_quick_apply'
                  ? t('workbenchAssistants.supplement.applyNowBtn')
                  : t('workbenchAssistants.supplement.confirmDelegateBtn')}
            </button>
          </div>
        </div>
      )}

      {/* Isolated Secondary Result Sub-Cards */}
      {runs.map((run) => (
        <article
          key={run.ext_run_id}
          className="rounded-lg border p-2.5 space-y-1.5"
          style={{
            borderColor: 'var(--color-border-default)',
            background: 'var(--color-surface-card)',
          }}
        >
          <header className="flex items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-1.5">
              <span
                className="rounded-full px-2 py-0.5 text-[10.5px] font-medium"
                style={{
                  background:
                    run.status === 'completed'
                      ? 'var(--color-feedback-info-subtle)'
                      : 'var(--color-feedback-warning-subtle)',
                  color:
                    run.status === 'completed'
                      ? 'var(--color-tag-info-text)'
                      : 'var(--color-feedback-warning)',
                }}
              >
                {run.result_kind === 'deterministic_format'
                  ? t('workbenchAssistants.supplement.badgeDeterministic')
                  : t('workbenchAssistants.supplement.badgeAdvisory')}
              </span>
              <span className="text-[11px]" style={{ color: 'var(--color-text-secondary)' }}>
                {t('workbenchAssistants.supplement.noUpgradeNote')}
              </span>
            </div>
            {run.status === 'completed' && (
              <button
                type="button"
                className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[11px]"
                style={{ color: 'var(--color-text-secondary)' }}
                onClick={() => void handleCopyMarkdown(run)}
              >
                {copiedId === run.ext_run_id ? <Check size={11} aria-hidden /> : <Copy size={11} aria-hidden />}
                <span>
                  {copiedId === run.ext_run_id
                    ? t('workbenchAssistants.supplement.copiedBtn')
                    : t('workbenchAssistants.supplement.copyBtn')}
                </span>
              </button>
            )}
          </header>

          {run.status === 'completed' && run.output ? (
            <div className="space-y-1 text-[12px]" style={{ color: 'var(--color-text-primary)' }}>
              {run.output.formatted_markdown ? (
                <pre className="whitespace-pre-wrap font-sans text-[12px] leading-[1.6] m-0">
                  {run.output.formatted_markdown}
                </pre>
              ) : (
                <>
                  {run.output.summary && <p className="m-0 font-medium">{run.output.summary}</p>}
                  {run.output.highlights && run.output.highlights.length > 0 && (
                    <ul className="my-1 pl-4 space-y-0.5">
                      {run.output.highlights.map((h, i) => (
                        <li key={i}>{h}</li>
                      ))}
                    </ul>
                  )}
                </>
              )}
              {run.output.caveats && run.output.caveats.length > 0 && (
                <p className="m-0 text-[11px]" style={{ color: 'var(--color-text-secondary)' }}>
                  {run.output.caveats.join(' ')}
                </p>
              )}
            </div>
          ) : (
            <p className="m-0 text-[11.5px]" style={{ color: 'var(--color-feedback-warning)' }}>
              {run.error?.message || t('workbenchAssistants.extensions.errors.executionFailed')}{' '}
              {t('workbenchAssistants.supplement.mainReportPreserved')}
            </p>
          )}
        </article>
      ))}
    </div>
  );
}
