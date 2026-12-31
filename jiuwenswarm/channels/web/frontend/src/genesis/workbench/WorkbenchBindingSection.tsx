/**
 * Converged Workbench reference card for Capability Hub's AgentEditor (P6.2b §5.3).
 *
 * Legacy many-to-many app binding and default-agent writes are intentionally retired here;
 * app/scene bindings are managed exclusively in Capability Hub -> App Assistants Workbench.
 */

import { useEffect, useState } from 'react';
import { ArrowUpRight, ChevronDown, ChevronUp, ShieldCheck, Sparkles } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { FEATURE_APP_ASSISTANTS_UI } from '../../featureFlags';
import type { AgentDraft } from '../../features/agentManagement';
import { fetchAssistantsList } from './assistants/assistantsApi';
import { resolveLocalized } from './assistants/assistantUxHelpers';
import type { AssistantSummary } from './assistants/types';
import type { WorkbenchExpertLaunchRequest } from './workbenchExpertBridge';

export const OPEN_ASSISTANTS_WORKBENCH_EVENT = 'workpal:open-assistants-workbench';

interface WorkbenchEditorNoticeProps {
  ctx: WorkbenchExpertLaunchRequest;
  mode: 'create' | 'edit';
}

export function WorkbenchEditorNotice({ ctx, mode }: WorkbenchEditorNoticeProps) {
  const { t } = useTranslation();
  const appName = ctx.app?.name || t('workbenchAssistants.bindingSection.defaultAppName');
  return (
    <div
      className="mb-5 flex items-start gap-2.5 rounded-xl border px-3.5 py-3 text-[12.5px] leading-[1.6]"
      style={{
        borderColor: 'var(--color-border-accent)',
        background: 'var(--color-feedback-info-subtle)',
        color: 'var(--color-tag-info-text)',
      }}
    >
      <Sparkles size={15} className="mt-0.5 shrink-0" aria-hidden />
      <div className="min-w-0">
        <div className="font-semibold">
          {mode === 'edit'
            ? t('workbenchAssistants.bindingSection.noticeEditTitle', { appName })
            : t('workbenchAssistants.bindingSection.noticeCreateTitle', { appName })}
        </div>
        <div className="mt-0.5 text-[12px]" style={{ color: 'var(--color-text-secondary)' }}>
          {t('workbenchAssistants.bindingSection.noticeDesc')}
        </div>
      </div>
    </div>
  );
}

interface WorkbenchBindingSectionProps {
  draft: AgentDraft;
  onChange: (draft: AgentDraft) => void;
  launchCtx: WorkbenchExpertLaunchRequest | null;
  bindAsDefault: boolean;
  onBindAsDefaultChange: (checked: boolean) => void;
}

export function WorkbenchBindingSection({
  draft,
  launchCtx,
}: WorkbenchBindingSectionProps) {
  const { t, i18n } = useTranslation();
  const [open, setOpen] = useState(Boolean(launchCtx));
  const [referencing, setReferencing] = useState<AssistantSummary[]>([]);
  const [loadingRefs, setLoadingRefs] = useState(false);

  const execMode =
    draft.workbenchAutomation?.defaultExecMode === 'read_only' ? 'read_only' : 'guided_auto';
  const legacyBoundApps = draft.workbenchAutomation?.boundAppIds ?? [];

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    setLoadingRefs(true);
    void fetchAssistantsList()
      .then((res) => {
        if (cancelled) return;
        const targetId = (draft.id || '').trim();
        const all = res.assistants || [];
        setReferencing(
          targetId
            ? all.filter((item) => (item.expert_id || '').trim() === targetId)
            : [],
        );
      })
      .catch(() => {
        if (!cancelled) setReferencing([]);
      })
      .finally(() => {
        if (!cancelled) setLoadingRefs(false);
      });
    return () => {
      cancelled = true;
    };
  }, [open, draft.id]);

  const handleOpenWorkbench = () => {
    window.dispatchEvent(new CustomEvent(OPEN_ASSISTANTS_WORKBENCH_EVENT));
  };

  return (
    <div className="mb-6">
      <div className="mb-3 flex items-center justify-between">
        <div className="flex items-center gap-2">
          <button
            type="button"
            className="shrink-0 text-text-muted hover:text-text"
            onClick={() => setOpen((v) => !v)}
            aria-expanded={open}
          >
            {open ? <ChevronUp size={16} aria-hidden /> : <ChevronDown size={16} aria-hidden />}
          </button>
          <h2 className="text-[14px] font-semibold leading-[22px] text-text">
            {t('workbenchAssistants.bindingSection.title')}
          </h2>
        </div>
        <span
          className="inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-[11px] font-medium"
          style={{
            background: 'var(--color-surface-page-accent)',
            color: 'var(--color-text-secondary)',
          }}
        >
          <ShieldCheck size={12} aria-hidden />
          {execMode === 'read_only'
            ? t('workbenchAssistants.bindingSection.modeReadOnly')
            : t('workbenchAssistants.bindingSection.modeGuidedAuto')}
        </span>
      </div>

      {open ? (
        <div
          className="rounded-xl border p-4 space-y-3"
          style={{
            borderColor: 'var(--color-border-default)',
            background: 'var(--color-surface-page-accent)',
          }}
        >
          <p className="text-[12.5px] leading-[1.6]" style={{ color: 'var(--color-text-secondary)' }}>
            {t('workbenchAssistants.bindingSection.convergedHint')}
          </p>

          <div>
            <div className="mb-1.5 text-[12px] font-medium text-text">
              {t('workbenchAssistants.bindingSection.referencedByTitle')}
            </div>
            {loadingRefs ? (
              <p className="text-[12px]" style={{ color: 'var(--color-text-secondary)' }}>
                {t('common.loading')}
              </p>
            ) : referencing.length === 0 ? (
              <p className="text-[12px]" style={{ color: 'var(--color-text-secondary)' }}>
                {t('workbenchAssistants.bindingSection.noReferences')}
              </p>
            ) : (
              <div className="flex flex-wrap gap-1.5">
                {referencing.slice(0, 8).map((item) => (
                  <span
                    key={item.package_key}
                    className="inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5 text-[11.5px] font-medium"
                    style={{
                      borderColor: 'var(--color-border-default)',
                      background: 'var(--color-surface-card)',
                      color: 'var(--color-text-primary)',
                    }}
                  >
                    {resolveLocalized(item.name, i18n.language)}
                  </span>
                ))}
              </div>
            )}
          </div>

          {legacyBoundApps.length > 0 && (
            <p className="text-[11.5px]" style={{ color: 'var(--color-text-secondary)' }}>
              {t('workbenchAssistants.bindingSection.legacyAppsReadonly', {
                apps: legacyBoundApps.join('、'),
              })}
            </p>
          )}

          {FEATURE_APP_ASSISTANTS_UI ? (
            <div>
              <button
                type="button"
                className="inline-flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-[12.5px] font-medium transition"
                style={{
                  borderColor: 'var(--color-border-accent)',
                  background: 'var(--color-surface-card)',
                  color: 'var(--color-brand-primary)',
                }}
                onClick={handleOpenWorkbench}
              >
                <span>{t('workbenchAssistants.bindingSection.openWorkbenchBtn')}</span>
                <ArrowUpRight size={13} aria-hidden />
              </button>
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
