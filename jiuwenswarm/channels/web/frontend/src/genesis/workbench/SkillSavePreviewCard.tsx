/**
 * Unified skill precipitation & recording preview/confirmation modal.
 * Renders as a spacious, standardized full-viewport studio dialog with:
 * - Real-time SSE-driven AI refinement progress, liveness heartbeat & background mode
 * - Collapsible single-line review notes strip (never crowds out the authoring canvas)
 * - Wide two-column authoring + execution blueprint studio (Steps / Parameters segmented switcher)
 * - SKILL.md body editing + optional one-click handoff to Task Space `skill-creator`
 */

import { useEffect, useId, useMemo, useState, type KeyboardEvent } from 'react';
import {
  AlertTriangle,
  ArrowUpRight,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  ListChecks,
  Loader2,
  Minimize2,
  RefreshCw,
  ShieldAlert,
  SlidersHorizontal,
  Sparkles,
  Variable,
  X,
} from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { Button, Select, Tag, type SelectOption } from '../../components/ui';
import { AutoGrowTextarea, Modal } from '../components';
import { useWorkbenchStore } from './useWorkbenchStore';
import type {
  WorkbenchCompiledSkill,
  WorkbenchSkillDraft,
  WorkbenchSkillParamSchema,
  WorkbenchSkillRefineProgress,
  WorkbenchSkillRefineStage,
} from './types';
import './SkillSavePreviewModal.css';

export const SKILL_NAME_ZH_MAX_LENGTH = 64;
export const SKILL_DESC_ZH_MAX_LENGTH = 1000;
export const SKILL_AGENT_DESC_MAX_LENGTH = 1000;
export const SKILL_MD_BODY_MAX_LENGTH = 6000;
export const SKILL_NAME_EN_MAX_LENGTH = 80;
export const SKILL_DESC_EN_MAX_LENGTH = 600;

export interface SkillSaveConfirmPayload {
  name: string;
  display_name_zh: string;
  description: string;
  description_zh: string;
  display_name_en: string;
  description_en: string;
  agent_description: string;
  skill_md_body: string;
  slug_base: string;
  overwrite_slug?: string;
  trigger_policy: 'auto' | 'manual_only';
  scope_policy: 'workbench_auto_main_explicit' | 'global_auto';
  params_schema: WorkbenchSkillParamSchema[];
  steps: Array<Record<string, unknown>>;
}

export interface SkillSavePreviewCardProps {
  open?: boolean;
  appName?: string;
  sourceType: 'chat_trace' | 'recording';
  loading: boolean;
  saving: boolean;
  handoffBusy?: boolean;
  draft: WorkbenchSkillDraft | null;
  refinedBy: 'llm' | 'fallback' | 'failed';
  repaired?: boolean;
  errorMessage?: string | null;
  hasFallbackDraft?: boolean;
  refineProgress?: WorkbenchSkillRefineProgress | null;
  refineStartedAt?: number;
  existingAppSkills: WorkbenchCompiledSkill[];
  onConfirm: (payload: SkillSaveConfirmPayload) => Promise<void>;
  onCancel: () => void;
  onMinimizeLoading?: () => void;
  onRetryRefine?: (customInstruction?: string, previousDraft?: Partial<WorkbenchSkillDraft>) => void;
  onUseFallbackDraft?: () => void;
  onHandoffToSkillCreator?: (payload: Partial<SkillSaveConfirmPayload> & { custom_instruction?: string }) => Promise<void>;
}

function formatElapsed(seconds: number): string {
  const safe = Math.max(0, Math.floor(seconds));
  const mins = Math.floor(safe / 60);
  const secs = safe % 60;
  return `${String(mins).padStart(2, '0')}:${String(secs).padStart(2, '0')}`;
}

const STAGE_ORDER: Record<WorkbenchSkillRefineStage, number> = {
  cleaning: 0,
  authoring: 1,
  validating: 2,
  repairing: 3,
};

function resolveStepOpMeta(op: string, t: (key: string) => string): { label: string; tone: 'ui' | 'api' | 'data' | 'neutral' } {
  const normalized = op.trim().toLowerCase();
  switch (normalized) {
    case 'click':
      return { label: t('workbenchSkillSave.stepOpClick'), tone: 'ui' };
    case 'fill':
      return { label: t('workbenchSkillSave.stepOpFill'), tone: 'ui' };
    case 'select':
      return { label: t('workbenchSkillSave.stepOpSelect'), tone: 'ui' };
    case 'navigate':
      return { label: t('workbenchSkillSave.stepOpNavigate'), tone: 'ui' };
    case 'capture_api':
      return { label: t('workbenchSkillSave.stepOpCaptureApi'), tone: 'api' };
    case 'read_api_data':
      return { label: t('workbenchSkillSave.stepOpReadApi'), tone: 'api' };
    case 'fetch_paginated':
      return { label: t('workbenchSkillSave.stepOpFetchPaginated'), tone: 'api' };
    case 'run_transform':
    case 'export_excel':
      return { label: t('workbenchSkillSave.stepOpTransform'), tone: 'data' };
    case 'capture_screenshot':
      return { label: t('workbenchSkillSave.stepOpScreenshot'), tone: 'neutral' };
    case 'wait':
      return { label: t('workbenchSkillSave.stepOpWait'), tone: 'neutral' };
    case 'scroll':
      return { label: t('workbenchSkillSave.stepOpScroll'), tone: 'neutral' };
    case 'foreach_row':
      return { label: t('workbenchSkillSave.stepOpLoop'), tone: 'data' };
    default:
      return { label: normalized || t('workbenchSkillSave.stepOpDefault'), tone: 'neutral' };
  }
}

export function SkillSavePreviewCard({
  open = true,
  appName,
  sourceType,
  loading,
  saving,
  handoffBusy = false,
  draft,
  refinedBy,
  repaired = false,
  errorMessage,
  hasFallbackDraft = false,
  refineProgress = null,
  refineStartedAt,
  existingAppSkills,
  onConfirm,
  onCancel,
  onMinimizeLoading,
  onRetryRefine,
  onUseFallbackDraft,
  onHandoffToSkillCreator,
}: SkillSavePreviewCardProps) {
  const { t } = useTranslation();
  const pushOverlay = useWorkbenchStore((s) => s.pushOverlay);
  const popOverlay = useWorkbenchStore((s) => s.popOverlay);
  const [overlayReady, setOverlayReady] = useState(false);

  const nameZhId = useId();
  const nameEnId = useId();
  const saveModeId = useId();
  const triggerGroupName = useId();

  const [nameZh, setNameZh] = useState('');
  const [nameTouched, setNameTouched] = useState(false);
  const [descZh, setDescZh] = useState('');
  const [nameEn, setNameEn] = useState('');
  const [descEn, setDescEn] = useState('');
  const [agentDesc, setAgentDesc] = useState('');
  const [skillMdBody, setSkillMdBody] = useState('');
  const [slugBase, setSlugBase] = useState('');
  const [triggerPolicy, setTriggerPolicy] = useState<'auto' | 'manual_only'>('auto');
  const [overwriteSlug, setOverwriteSlug] = useState('');
  const [params, setParams] = useState<WorkbenchSkillParamSchema[]>([]);
  const [steps, setSteps] = useState<Array<Record<string, unknown> & { _included: boolean }>>([]);
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [showRefineAgain, setShowRefineAgain] = useState(false);
  const [warningsExpanded, setWarningsExpanded] = useState(false);
  const [asideTab, setAsideTab] = useState<'steps' | 'params'>('steps');
  const [customInstruction, setCustomInstruction] = useState('');
  const [elapsedSeconds, setElapsedSeconds] = useState(0);

  // Suspend native Electron WebContentsView while the centered modal is visible.
  useEffect(() => {
    if (!open) {
      setOverlayReady(false);
      return;
    }
    let cancelled = false;
    setOverlayReady(false);
    void pushOverlay().finally(() => {
      if (!cancelled) setOverlayReady(true);
    });
    return () => {
      cancelled = true;
      setOverlayReady(false);
      popOverlay();
    };
  }, [open, pushOverlay, popOverlay]);

  useEffect(() => {
    if (!loading) {
      setElapsedSeconds(0);
      return;
    }
    const anchor = refineStartedAt || Date.now();
    const tick = () => setElapsedSeconds(Math.max(0, Math.floor((Date.now() - anchor) / 1000)));
    tick();
    const timer = window.setInterval(tick, 1000);
    return () => window.clearInterval(timer);
  }, [loading, refineStartedAt]);

  useEffect(() => {
    if (!draft) return;
    setNameZh(draft.display_name_zh || '');
    setNameTouched(false);
    setDescZh(draft.description_zh || '');
    setNameEn(draft.display_name_en || '');
    setDescEn(draft.description_en || '');
    setAgentDesc(draft.agent_description || '');
    setSkillMdBody(draft.skill_md_body || '');
    setSlugBase(draft.slug_base || '');
    setTriggerPolicy(draft.trigger_policy === 'manual_only' ? 'manual_only' : 'auto');
    setOverwriteSlug('');
    setParams(Array.isArray(draft.params_schema) ? draft.params_schema.map((p) => ({ ...p })) : []);
    setSteps(
      Array.isArray(draft.steps)
        ? draft.steps.map((s) => ({ ...s, _included: true }))
        : [],
    );
    setShowRefineAgain(false);
    setWarningsExpanded(false);
    setAsideTab('steps');
  }, [draft]);

  useEffect(() => {
    if (asideTab === 'params' && params.length === 0) {
      setAsideTab('steps');
    }
  }, [asideTab, params.length]);

  const isFailedState = !loading && (refinedBy === 'failed' || !draft);
  const activeSteps = useMemo(() => steps.filter((s) => s._included), [steps]);
  const highRiskCount = useMemo(
    () => activeSteps.filter((s) => Boolean(s.high_risk)).length,
    [activeSteps],
  );
  const allStepsIncluded = steps.length > 0 && activeSteps.length === steps.length;
  const trimmedName = nameZh.trim();
  const nameInvalid = nameTouched && trimmedName.length === 0;
  const canSubmit = !loading && !isFailedState && !saving && !handoffBusy && trimmedName.length > 0 && activeSteps.length > 0;
  const warnings = useMemo(() => (Array.isArray(draft?.warnings) ? draft.warnings.filter(Boolean) : []), [draft?.warnings]);

  const saveModeOptions = useMemo<SelectOption[]>(
    () => [
      { value: '', label: t('workbenchSkillSave.saveModeCreate') },
      ...existingAppSkills.map((sk) => ({
        value: sk.slug,
        label: t('workbenchSkillSave.saveModeOverwrite', {
          name: sk.display_name_zh || sk.name,
        }),
      })),
    ],
    [existingAppSkills, t],
  );

  const buildPayload = (): SkillSaveConfirmPayload => ({
    name: trimmedName,
    display_name_zh: trimmedName,
    description: descZh.trim(),
    description_zh: descZh.trim(),
    display_name_en: nameEn.trim(),
    description_en: descEn.trim(),
    agent_description: agentDesc.trim(),
    skill_md_body: skillMdBody.trim(),
    slug_base: slugBase.trim(),
    ...(overwriteSlug ? { overwrite_slug: overwriteSlug } : {}),
    trigger_policy: triggerPolicy,
    scope_policy: draft?.scope_policy || 'workbench_auto_main_explicit',
    params_schema: params,
    steps: activeSteps.map(({ _included: _omit, ...rest }) => rest),
  });

  const handleSubmit = () => {
    setNameTouched(true);
    if (!canSubmit) return;
    void onConfirm(buildPayload());
  };

  const handleShortcutKeyDown = (event: KeyboardEvent<HTMLInputElement | HTMLTextAreaElement>) => {
    if ((event.ctrlKey || event.metaKey) && event.key === 'Enter' && canSubmit) {
      event.preventDefault();
      handleSubmit();
    }
  };

  const handleHandoffClick = () => {
    if (!onHandoffToSkillCreator || handoffBusy || saving) return;
    if (draft) {
      void onHandoffToSkillCreator({
        ...buildPayload(),
        ...(customInstruction.trim() ? { custom_instruction: customInstruction.trim() } : {}),
      });
    } else {
      void onHandoffToSkillCreator({
        ...(customInstruction.trim() ? { custom_instruction: customInstruction.trim() } : {}),
      });
    }
  };

  const modalTitle = loading
    ? t('workbenchSkillSave.titleLoading')
    : isFailedState
      ? t('workbenchSkillSave.titleFailed')
      : sourceType === 'recording'
        ? t('workbenchSkillSave.titleRecording')
        : t('workbenchSkillSave.titleChatTrace');

  const modalSubtitle = loading
    ? t('workbenchSkillSave.subtitleLoading')
    : isFailedState
      ? t('workbenchSkillSave.subtitleFailed')
      : appName
        ? sourceType === 'recording'
          ? t('workbenchSkillSave.subtitleRecording', { app: appName })
          : t('workbenchSkillSave.subtitleChatTrace', { app: appName })
        : sourceType === 'recording'
          ? t('workbenchSkillSave.subtitleRecordingNoApp')
          : t('workbenchSkillSave.subtitleChatTraceNoApp');

  const headerExtra =
    !loading && !isFailedState ? (
      <div className="gwb-skill-save__header-meta">
        <Tag variant={refinedBy === 'llm' ? 'info' : 'warning'}>
          {refinedBy === 'llm'
            ? repaired
              ? t('workbenchSkillSave.badgeAiRepaired')
              : t('workbenchSkillSave.badgeAi')
            : t('workbenchSkillSave.badgeFallback')}
        </Tag>
        {onRetryRefine ? (
          <button
            type="button"
            className={`gwb-skill-save__header-refine-btn${showRefineAgain ? ' is-open' : ''}`}
            disabled={saving || handoffBusy}
            aria-expanded={showRefineAgain}
            onClick={() => setShowRefineAgain((prev) => !prev)}
            data-testid="skill-save-rerefine-toggle"
          >
            <RefreshCw size={12} aria-hidden="true" />
            <span>{t('workbenchSkillSave.refineAgainShort')}</span>
          </button>
        ) : null}
      </div>
    ) : null;

  const nameCountNear = nameZh.length >= Math.floor(SKILL_NAME_ZH_MAX_LENGTH * 0.9);
  const nameCountLimit = nameZh.length >= SKILL_NAME_ZH_MAX_LENGTH;
  const nameEnCountNear = nameEn.length >= Math.floor(SKILL_NAME_EN_MAX_LENGTH * 0.9);
  const nameEnCountLimit = nameEn.length >= SKILL_NAME_EN_MAX_LENGTH;

  // Resolve real-time loading stage progress from SSE stream.
  const activeStage: WorkbenchSkillRefineStage = refineProgress?.stage || (elapsedSeconds >= 2 ? 'authoring' : 'cleaning');
  const activeStageIdx = STAGE_ORDER[activeStage];
  const progressPercent = useMemo(() => {
    if (activeStage === 'cleaning') return 14;
    if (activeStage === 'authoring') {
      // Gently advance from 24% up to 74% with asymptotic curve while model generates.
      const curve = 1 - Math.exp(-Math.max(0, elapsedSeconds) / 38);
      return Math.round(24 + curve * 50);
    }
    if (activeStage === 'validating') return 82;
    return 91;
  }, [activeStage, elapsedSeconds]);

  const stageHintText = useMemo(() => {
    if (activeStage === 'cleaning') return t('workbenchSkillSave.loadingStageCleaningHint');
    if (activeStage === 'validating') return t('workbenchSkillSave.loadingStageValidatingHint');
    if (activeStage === 'repairing') {
      return t('workbenchSkillSave.loadingStageRepairingHint', {
        count: refineProgress?.issueCount ?? 1,
      });
    }
    return t('workbenchSkillSave.loadingStageAuthoringHint');
  }, [activeStage, refineProgress?.issueCount, t]);

  const loadingStages = useMemo(() => {
    const items: Array<{ key: WorkbenchSkillRefineStage; label: string }> = [
      { key: 'cleaning', label: t('workbenchSkillSave.loadingStageClean') },
      { key: 'authoring', label: t('workbenchSkillSave.loadingStageAuthor') },
      { key: 'validating', label: t('workbenchSkillSave.loadingStageQuality') },
    ];
    if (activeStage === 'repairing') {
      items.push({ key: 'repairing', label: t('workbenchSkillSave.loadingStageRepair') });
    }
    return items;
  }, [activeStage, t]);

  const footerLeading = loading ? (
    <div className="gwb-skill-save__loading-footer-meta">
      <span className="gwb-skill-save__live-dot" aria-hidden="true" />
      <span>{t('workbenchSkillSave.loadingHeartbeatLive')}</span>
      {refineProgress?.modelUsed ? (
        <span className="gwb-skill-save__footer-pill">{refineProgress.modelUsed}</span>
      ) : null}
    </div>
  ) : isFailedState ? null : trimmedName.length === 0 ? (
    <span className="gwb-skill-save__footer-status is-warning">
      <AlertTriangle size={14} aria-hidden="true" />
      <span>{t('workbenchSkillSave.footerNeedName')}</span>
    </span>
  ) : activeSteps.length === 0 ? (
    <span className="gwb-skill-save__footer-status is-warning">
      <AlertTriangle size={14} aria-hidden="true" />
      <span>{t('workbenchSkillSave.footerNeedSteps')}</span>
    </span>
  ) : (
    <div className="gwb-skill-save__footer-status">
      <span className="gwb-skill-save__footer-pill">
        {t('workbenchSkillSave.footerSummary', { steps: activeSteps.length })}
      </span>
      {highRiskCount > 0 ? (
        <span className="gwb-skill-save__footer-pill gwb-skill-save__footer-pill--warn">
          <ShieldAlert size={12} aria-hidden="true" />
          {t('workbenchSkillSave.footerHighRisk', { count: highRiskCount })}
        </span>
      ) : null}
      {params.length > 0 ? (
        <span className="gwb-skill-save__footer-pill">
          {t('workbenchSkillSave.footerParams', { count: params.length })}
        </span>
      ) : null}
    </div>
  );

  const footerContent = loading ? (
    <>
      {onMinimizeLoading ? (
        <Button
          variant="quiet"
          size="md"
          icon={<Minimize2 size={14} />}
          onClick={onMinimizeLoading}
          data-testid="skill-save-modal-minimize"
        >
          {t('workbenchSkillSave.minimizeLoading')}
        </Button>
      ) : null}
      <Button variant="secondary" size="md" onClick={onCancel} data-testid="skill-save-modal-cancel">
        {t('workbenchSkillSave.cancelLoading')}
      </Button>
    </>
  ) : isFailedState ? (
    <Button
      variant="secondary"
      size="md"
      disabled={handoffBusy}
      onClick={onCancel}
      data-testid="skill-save-modal-cancel"
    >
      {t('workbenchSkillSave.cancel')}
    </Button>
  ) : (
    <>
      {onHandoffToSkillCreator ? (
        <Button
          variant="quiet"
          size="md"
          icon={<ArrowUpRight size={14} />}
          loading={handoffBusy}
          disabled={saving || activeSteps.length === 0}
          onClick={handleHandoffClick}
          data-testid="skill-save-modal-handoff"
        >
          {handoffBusy ? t('workbenchSkillSave.handoffBusy') : t('workbenchSkillSave.handoffToCreatorShort')}
        </Button>
      ) : null}
      <Button
        variant="secondary"
        size="md"
        disabled={saving || handoffBusy}
        onClick={onCancel}
        data-testid="skill-save-modal-cancel"
      >
        {t('workbenchSkillSave.cancel')}
      </Button>
      <Button
        variant="primary"
        size="md"
        loading={saving}
        disabled={!canSubmit}
        onClick={handleSubmit}
        data-testid="skill-save-modal-confirm"
      >
        {saving ? t('workbenchSkillSave.saving') : t('workbenchSkillSave.save')}
      </Button>
    </>
  );

  const buildPreviousDraftForRefine = (): Partial<WorkbenchSkillDraft> => ({
    display_name_zh: nameZh.trim(),
    description_zh: descZh.trim(),
    display_name_en: nameEn.trim(),
    description_en: descEn.trim(),
    agent_description: agentDesc.trim(),
    skill_md_body: skillMdBody.trim(),
    trigger_policy: triggerPolicy,
  });

  const handleModalClose = () => {
    if (loading && onMinimizeLoading) {
      onMinimizeLoading();
      return;
    }
    onCancel();
  };

  return (
    <Modal
      open={open && overlayReady}
      onClose={handleModalClose}
      size="xl"
      className={loading || isFailedState ? 'gwb-skill-save-modal gwb-skill-save-modal--compact' : 'gwb-skill-save-modal'}
      bodyFlush
      closeDisabled={saving || handoffBusy}
      closeOnBackdrop={false}
      title={modalTitle}
      subtitle={modalSubtitle}
      icon={<Sparkles size={18} />}
      headerExtra={headerExtra}
      footerLeading={footerLeading}
      footer={footerContent}
      testId="skill-save-modal"
    >
      {loading ? (
        <div className="gwb-skill-save__loading" data-testid="skill-save-modal-loading">
          <div className="gwb-skill-save__loading-hero">
            <div className="gwb-skill-save__loading-orb" aria-hidden="true">
              <Sparkles size={20} className="gwb-skill-save__loading-spark" />
              <span className="gwb-skill-save__loading-ring" />
            </div>
            <div className="gwb-skill-save__loading-copy">
              <div className="gwb-skill-save__loading-head-row">
                <h3 className="gwb-skill-save__loading-title">{t('workbenchSkillSave.loadingHeading')}</h3>
                <span className="gwb-skill-save__elapsed-chip" data-testid="skill-save-loading-elapsed">
                  {formatElapsed(elapsedSeconds)}
                </span>
              </div>
              <p className="gwb-skill-save__loading-desc">{stageHintText}</p>
            </div>
          </div>

          <div className="gwb-skill-save__progress-track" aria-hidden="true">
            <div
              className="gwb-skill-save__progress-fill"
              style={{ width: `${progressPercent}%` }}
            />
          </div>

          <div className="gwb-skill-save__stages">
            {loadingStages.map((stageItem, idx) => {
              const stageIdx = STAGE_ORDER[stageItem.key];
              const status =
                stageIdx < activeStageIdx ? 'done' : stageIdx === activeStageIdx ? 'active' : 'pending';
              return (
                <div key={stageItem.key} className={`gwb-skill-save__stage-row is-${status}`}>
                  <span className="gwb-skill-save__stage-marker" aria-hidden="true">
                    {status === 'done' ? (
                      <Check size={12} strokeWidth={2.6} />
                    ) : status === 'active' ? (
                      <Loader2 size={12} className="gwb-spin" />
                    ) : (
                      <span>{idx + 1}</span>
                    )}
                  </span>
                  <span className="gwb-skill-save__stage-label">{stageItem.label}</span>
                  {status === 'done' ? (
                    <CheckCircle2 size={13} className="gwb-skill-save__stage-check" aria-hidden="true" />
                  ) : null}
                </div>
              );
            })}
          </div>

          <div className="gwb-skill-save__elapsed">
            {elapsedSeconds >= 45
              ? t('workbenchSkillSave.loadingLongWaitTip')
              : t('workbenchSkillSave.loadingElapsed', { elapsed: formatElapsed(elapsedSeconds) })}
          </div>
        </div>
      ) : isFailedState ? (
        <div className="gwb-skill-save__failed" data-testid="skill-save-modal-failed">
          <div className="gwb-skill-save__failed-head">
            <div className="gwb-skill-save__failed-icon" aria-hidden="true">
              <AlertTriangle size={20} />
            </div>
            <div className="gwb-skill-save__failed-copy">
              <h3 className="gwb-skill-save__failed-title">{t('workbenchSkillSave.failedHeading')}</h3>
              <p className="gwb-skill-save__failed-message">
                {errorMessage || t('workbenchSkillSave.failedDefaultReason')}
              </p>
            </div>
          </div>

          <AutoGrowTextarea
            label={t('workbenchSkillSave.failedGuideLabel')}
            value={customInstruction}
            onChange={setCustomInstruction}
            placeholder={t('workbenchSkillSave.failedGuidePlaceholder')}
            maxLength={1000}
            minRows={2}
            maxHeight={160}
            disabled={handoffBusy}
            testId="skill-save-failed-guidance"
          />

          <div className="gwb-skill-save__failed-actions">
            {onRetryRefine ? (
              <Button
                variant="primary"
                size="md"
                icon={<RefreshCw size={14} />}
                disabled={handoffBusy}
                onClick={() => onRetryRefine(customInstruction.trim() || undefined)}
                data-testid="skill-save-retry-ai"
              >
                {t('workbenchSkillSave.retryAi')}
              </Button>
            ) : null}
            {onHandoffToSkillCreator ? (
              <Button
                variant="secondary"
                size="md"
                icon={<ArrowUpRight size={14} />}
                loading={handoffBusy}
                onClick={handleHandoffClick}
                data-testid="skill-save-failed-handoff"
              >
                {handoffBusy ? t('workbenchSkillSave.handoffBusy') : t('workbenchSkillSave.handoffToCreator')}
              </Button>
            ) : null}
          </div>

          {hasFallbackDraft && onUseFallbackDraft ? (
            <div className="gwb-skill-save__failed-optin">
              <button
                type="button"
                className="gwb-skill-save__text-btn"
                disabled={handoffBusy}
                onClick={onUseFallbackDraft}
                data-testid="skill-save-use-fallback"
              >
                {t('workbenchSkillSave.useManualFallback')}
              </button>
            </div>
          ) : null}
        </div>
      ) : (
        <>
          {warnings.length > 0 ? (
            <div
              className={`gwb-skill-save__warnings-strip${warningsExpanded ? ' is-expanded' : ''}`}
              role="status"
              data-testid="skill-save-modal-warnings"
            >
              <button
                type="button"
                className="gwb-skill-save__warnings-toggle"
                aria-expanded={warningsExpanded}
                onClick={() => setWarningsExpanded((prev) => !prev)}
                data-testid="skill-save-warnings-toggle"
              >
                <span className="gwb-skill-save__warnings-pill">
                  <AlertTriangle size={12} aria-hidden="true" />
                  <span>{t('workbenchSkillSave.warningsCountLabel', { count: warnings.length })}</span>
                </span>
                <span className="gwb-skill-save__warnings-preview">{warnings[0]}</span>
                <span className="gwb-skill-save__warnings-action">
                  <span>
                    {warningsExpanded
                      ? t('workbenchSkillSave.warningsCollapse')
                      : t('workbenchSkillSave.warningsExpand')}
                  </span>
                  {warningsExpanded ? (
                    <ChevronDown size={13} aria-hidden="true" />
                  ) : (
                    <ChevronRight size={13} aria-hidden="true" />
                  )}
                </span>
              </button>

              {warningsExpanded ? (
                <ol className="gwb-skill-save__warnings-list">
                  {warnings.map((warning, idx) => (
                    <li key={idx} className="gwb-skill-save__warning-row">
                      <span className="gwb-skill-save__warning-num">{idx + 1}</span>
                      <span>{warning}</span>
                    </li>
                  ))}
                </ol>
              ) : null}
            </div>
          ) : null}

          <div className="gwb-skill-save__layout">
            {/* Left pane: Skill naming, rich long-text descriptions, trigger & save rules */}
            <div className="gwb-skill-save__main">
              {onRetryRefine && showRefineAgain ? (
                <div className="gwb-skill-save__refine-bar" data-testid="skill-save-rerefine-panel">
                  <div className="gwb-skill-save__refine-bar-head">
                    <span className="gwb-skill-save__refine-bar-title">
                      <Sparkles size={13} aria-hidden="true" />
                      <span>{t('workbenchSkillSave.refineAgainToggle')}</span>
                    </span>
                    <button
                      type="button"
                      className="gwb-skill-save__text-btn"
                      onClick={() => setShowRefineAgain(false)}
                    >
                      {t('workbenchSkillSave.refineAgainCancel')}
                    </button>
                  </div>
                  <AutoGrowTextarea
                    value={customInstruction}
                    onChange={setCustomInstruction}
                    placeholder={t('workbenchSkillSave.refineAgainPlaceholder')}
                    maxLength={1000}
                    minRows={2}
                    maxHeight={140}
                    disabled={saving || handoffBusy}
                    testId="skill-save-rerefine-input"
                  />
                  <div className="gwb-skill-save__refine-bar-actions">
                    <Button
                      variant="primary"
                      size="sm"
                      icon={<Sparkles size={13} />}
                      disabled={saving || handoffBusy}
                      onClick={() =>
                        onRetryRefine(customInstruction.trim() || undefined, buildPreviousDraftForRefine())
                      }
                      data-testid="skill-save-rerefine-submit"
                    >
                      {t('workbenchSkillSave.refineAgainSubmit')}
                    </Button>
                  </div>
                </div>
              ) : null}

              <div className="gwb-skill-save__field">
                <div className="gwb-skill-save__field-head">
                  <label className="gwb-skill-save__label" htmlFor={nameZhId}>
                    <span>{t('workbenchSkillSave.nameLabel')}</span>
                    <span className="gwb-skill-save__required" aria-hidden="true">
                      *
                    </span>
                  </label>
                  <span
                    className={`gwb-skill-save__counter${
                      nameCountLimit ? ' is-limit' : nameCountNear ? ' is-near' : ''
                    }`}
                  >
                    {nameZh.length} / {SKILL_NAME_ZH_MAX_LENGTH}
                  </span>
                </div>
                <input
                  id={nameZhId}
                  className={`gwb-skill-save__input${nameInvalid ? ' is-invalid' : ''}`}
                  value={nameZh}
                  onChange={(e) => setNameZh(e.target.value)}
                  onBlur={() => setNameTouched(true)}
                  onKeyDown={handleShortcutKeyDown}
                  placeholder={t('workbenchSkillSave.namePlaceholder')}
                  maxLength={SKILL_NAME_ZH_MAX_LENGTH}
                  disabled={saving || handoffBusy}
                  aria-invalid={nameInvalid || undefined}
                  data-testid="skill-save-name-input"
                />
                {nameInvalid ? (
                  <div className="gwb-skill-save__error" role="alert">
                    {t('workbenchSkillSave.nameRequiredHint')}
                  </div>
                ) : null}
              </div>

              <AutoGrowTextarea
                label={t('workbenchSkillSave.descLabel')}
                value={descZh}
                onChange={setDescZh}
                onKeyDown={handleShortcutKeyDown}
                placeholder={t('workbenchSkillSave.descPlaceholder')}
                hint={t('workbenchSkillSave.descHint')}
                maxLength={SKILL_DESC_ZH_MAX_LENGTH}
                minRows={3}
                maxHeight={220}
                expandedMaxHeight={460}
                disabled={saving || handoffBusy}
                testId="skill-save-desc-zh"
              />

              <div className="gwb-skill-save__field">
                <span className="gwb-skill-save__label">{t('workbenchSkillSave.triggerSection')}</span>
                <div
                  className="gwb-skill-save__policy-grid"
                  role="radiogroup"
                  aria-label={t('workbenchSkillSave.triggerSection')}
                >
                  <label
                    className={`gwb-skill-save__policy-card${triggerPolicy === 'auto' ? ' is-selected' : ''}`}
                  >
                    <input
                      type="radio"
                      name={triggerGroupName}
                      className="gwb-skill-save__policy-radio"
                      checked={triggerPolicy === 'auto'}
                      disabled={saving || handoffBusy}
                      onChange={() => setTriggerPolicy('auto')}
                    />
                    <span className="gwb-skill-save__policy-copy">
                      <span className="gwb-skill-save__policy-title">
                        {t('workbenchSkillSave.triggerAutoTitle')}
                      </span>
                      <span className="gwb-skill-save__policy-desc">
                        {t('workbenchSkillSave.triggerAutoDesc')}
                      </span>
                    </span>
                  </label>

                  <label
                    className={`gwb-skill-save__policy-card${
                      triggerPolicy === 'manual_only' ? ' is-selected' : ''
                    }`}
                  >
                    <input
                      type="radio"
                      name={triggerGroupName}
                      className="gwb-skill-save__policy-radio"
                      checked={triggerPolicy === 'manual_only'}
                      disabled={saving || handoffBusy}
                      onChange={() => setTriggerPolicy('manual_only')}
                    />
                    <span className="gwb-skill-save__policy-copy">
                      <span className="gwb-skill-save__policy-title">
                        {t('workbenchSkillSave.triggerManualTitle')}
                      </span>
                      <span className="gwb-skill-save__policy-desc">
                        {t('workbenchSkillSave.triggerManualDesc')}
                      </span>
                    </span>
                  </label>
                </div>
              </div>

              {existingAppSkills.length > 0 ? (
                <div className="gwb-skill-save__field">
                  <label className="gwb-skill-save__label" htmlFor={saveModeId}>
                    {t('workbenchSkillSave.saveModeLabel')}
                  </label>
                  <Select
                    id={saveModeId}
                    className="gwb-skill-save__select"
                    value={overwriteSlug}
                    options={saveModeOptions}
                    disabled={saving || handoffBusy}
                    showSelectedCheck
                    onChange={setOverwriteSlug}
                  />
                  <div className="gwb-skill-save__hint">{t('workbenchSkillSave.saveModeHint')}</div>
                </div>
              ) : null}

              <div className="gwb-skill-save__advanced-wrap">
                <button
                  type="button"
                  className="gwb-skill-save__adv-toggle"
                  aria-expanded={showAdvanced}
                  onClick={() => setShowAdvanced((v) => !v)}
                  data-testid="skill-save-advanced-toggle"
                >
                  <span className="gwb-skill-save__adv-toggle-left">
                    <SlidersHorizontal size={14} aria-hidden="true" />
                    <span>{t('workbenchSkillSave.advancedToggle')}</span>
                    {skillMdBody.trim() ? (
                      <Tag variant="info">{t('workbenchSkillSave.skillMdReadyBadge')}</Tag>
                    ) : null}
                  </span>
                  {showAdvanced ? (
                    <ChevronDown size={15} aria-hidden="true" />
                  ) : (
                    <ChevronRight size={15} aria-hidden="true" />
                  )}
                </button>

                {showAdvanced ? (
                  <div className="gwb-skill-save__adv-body" data-testid="skill-save-advanced-panel">
                    <AutoGrowTextarea
                      label={t('workbenchSkillSave.agentDescLabel')}
                      value={agentDesc}
                      onChange={setAgentDesc}
                      onKeyDown={handleShortcutKeyDown}
                      placeholder={t('workbenchSkillSave.agentDescPlaceholder')}
                      hint={t('workbenchSkillSave.agentDescHint')}
                      maxLength={SKILL_AGENT_DESC_MAX_LENGTH}
                      minRows={4}
                      maxHeight={220}
                      expandedMaxHeight={460}
                      disabled={saving || handoffBusy}
                      testId="skill-save-agent-desc"
                    />

                    <AutoGrowTextarea
                      label={t('workbenchSkillSave.skillMdBodyLabel')}
                      value={skillMdBody}
                      onChange={setSkillMdBody}
                      onKeyDown={handleShortcutKeyDown}
                      placeholder={t('workbenchSkillSave.skillMdBodyPlaceholder')}
                      hint={t('workbenchSkillSave.skillMdBodyHint')}
                      maxLength={SKILL_MD_BODY_MAX_LENGTH}
                      minRows={6}
                      maxHeight={260}
                      expandedMaxHeight={520}
                      disabled={saving || handoffBusy}
                      testId="skill-save-skill-md-body"
                    />

                    <div className="gwb-skill-save__field">
                      <div className="gwb-skill-save__field-head">
                        <label className="gwb-skill-save__label" htmlFor={nameEnId}>
                          {t('workbenchSkillSave.nameEnLabel')}
                        </label>
                        <span
                          className={`gwb-skill-save__counter${
                            nameEnCountLimit ? ' is-limit' : nameEnCountNear ? ' is-near' : ''
                          }`}
                        >
                          {nameEn.length} / {SKILL_NAME_EN_MAX_LENGTH}
                        </span>
                      </div>
                      <input
                        id={nameEnId}
                        className="gwb-skill-save__input"
                        value={nameEn}
                        onChange={(e) => setNameEn(e.target.value)}
                        onKeyDown={handleShortcutKeyDown}
                        placeholder={t('workbenchSkillSave.nameEnPlaceholder')}
                        maxLength={SKILL_NAME_EN_MAX_LENGTH}
                        disabled={saving || handoffBusy}
                        data-testid="skill-save-name-en"
                      />
                    </div>

                    <AutoGrowTextarea
                      label={t('workbenchSkillSave.descEnLabel')}
                      value={descEn}
                      onChange={setDescEn}
                      onKeyDown={handleShortcutKeyDown}
                      placeholder={t('workbenchSkillSave.descEnPlaceholder')}
                      maxLength={SKILL_DESC_EN_MAX_LENGTH}
                      minRows={2}
                      maxHeight={180}
                      expandedMaxHeight={360}
                      disabled={saving || handoffBusy}
                      testId="skill-save-desc-en"
                    />
                  </div>
                ) : null}
              </div>
            </div>

            {/* Right pane: Execution steps checklist & extracted dynamic parameters with segmented tabs */}
            <aside className="gwb-skill-save__aside" aria-label={t('workbenchSkillSave.stepsHeading')}>
              <div className="gwb-skill-save__aside-sticky">
                {params.length > 0 ? (
                  <div className="gwb-skill-save__aside-tabs" role="tablist">
                    <button
                      type="button"
                      role="tab"
                      aria-selected={asideTab === 'steps'}
                      className={`gwb-skill-save__aside-tab${asideTab === 'steps' ? ' is-active' : ''}`}
                      onClick={() => setAsideTab('steps')}
                      data-testid="skill-save-tab-steps"
                    >
                      <ListChecks size={14} aria-hidden="true" />
                      <span>{t('workbenchSkillSave.tabSteps')}</span>
                      <span className="gwb-skill-save__aside-tab-count">
                        {activeSteps.length}/{steps.length}
                      </span>
                    </button>
                    <button
                      type="button"
                      role="tab"
                      aria-selected={asideTab === 'params'}
                      className={`gwb-skill-save__aside-tab${asideTab === 'params' ? ' is-active' : ''}`}
                      onClick={() => setAsideTab('params')}
                      data-testid="skill-save-tab-params"
                    >
                      <Variable size={14} aria-hidden="true" />
                      <span>{t('workbenchSkillSave.tabParams')}</span>
                      <span className="gwb-skill-save__aside-tab-count">{params.length}</span>
                    </button>
                  </div>
                ) : (
                  <div className="gwb-skill-save__aside-head">
                    <h3 className="gwb-skill-save__aside-title">
                      <ListChecks size={15} aria-hidden="true" />
                      <span>{t('workbenchSkillSave.stepsHeading')}</span>
                    </h3>
                    <span className="gwb-skill-save__aside-meta">
                      {t('workbenchSkillSave.stepsCount', {
                        selected: activeSteps.length,
                        total: steps.length,
                      })}
                    </span>
                  </div>
                )}

                {asideTab === 'steps' && !allStepsIncluded && steps.length > 0 ? (
                  <div className="gwb-skill-save__aside-subbar">
                    <span className="gwb-skill-save__aside-meta">
                      {t('workbenchSkillSave.stepsCount', {
                        selected: activeSteps.length,
                        total: steps.length,
                      })}
                    </span>
                    <button
                      type="button"
                      className="gwb-skill-save__text-btn"
                      disabled={saving || handoffBusy}
                      onClick={() => setSteps((prev) => prev.map((it) => ({ ...it, _included: true })))}
                    >
                      {t('workbenchSkillSave.selectAllSteps')}
                    </button>
                  </div>
                ) : null}
              </div>

              {asideTab === 'steps' ? (
                <section className="gwb-skill-save__aside-section">
                  {activeSteps.length === 0 ? (
                    <div className="gwb-skill-save__steps-empty" role="alert">
                      <AlertTriangle size={14} className="gwb-skill-save__warning-icon" aria-hidden="true" />
                      <span>{t('workbenchSkillSave.stepsEmptyWarning')}</span>
                    </div>
                  ) : null}

                  <div className="gwb-skill-save__steps-list">
                    {steps.map((step, idx) => {
                      const isHighRisk = Boolean(step.high_risk);
                      const rawOp = String(step.op || 'click');
                      const opMeta = resolveStepOpMeta(rawOp, t);
                      const stepLabel = String(
                        step.label || t('workbenchSkillSave.stepFallbackLabel', { index: idx + 1 }),
                      );
                      return (
                        <label
                          key={idx}
                          className={`gwb-skill-save__step-item${!step._included ? ' is-excluded' : ''}${
                            isHighRisk ? ' is-high-risk' : ''
                          }`}
                        >
                          <input
                            type="checkbox"
                            className="gwb-skill-save__step-checkbox"
                            checked={step._included}
                            disabled={saving || handoffBusy}
                            onChange={(e) => {
                              const checked = e.target.checked;
                              setSteps((prev) =>
                                prev.map((it, i) => (i === idx ? { ...it, _included: checked } : it)),
                              );
                            }}
                          />
                          <div className="gwb-skill-save__step-content">
                            <div className="gwb-skill-save__step-top">
                              <span className="gwb-skill-save__step-badges">
                                <span className="gwb-skill-save__step-index">
                                  {String(idx + 1).padStart(2, '0')}
                                </span>
                                <span
                                  className={`gwb-skill-save__step-op gwb-skill-save__step-op--${opMeta.tone}`}
                                  title={rawOp}
                                >
                                  {opMeta.label}
                                </span>
                              </span>
                              <button
                                type="button"
                                className={`gwb-skill-save__risk-btn${isHighRisk ? ' is-active' : ''}`}
                                disabled={saving || handoffBusy || !step._included}
                                title={
                                  isHighRisk
                                    ? t('workbenchSkillSave.highRiskActiveTitle')
                                    : t('workbenchSkillSave.highRiskInactiveTitle')
                                }
                                onClick={(e) => {
                                  e.preventDefault();
                                  setSteps((prev) =>
                                    prev.map((it, i) =>
                                      i === idx ? { ...it, high_risk: !it.high_risk } : it,
                                    ),
                                  );
                                }}
                              >
                                <ShieldAlert size={11} aria-hidden="true" />
                                <span>
                                  {isHighRisk
                                    ? t('workbenchSkillSave.highRiskActive')
                                    : t('workbenchSkillSave.highRiskInactive')}
                                </span>
                              </button>
                            </div>
                            <span className="gwb-skill-save__step-label">{stepLabel}</span>
                          </div>
                        </label>
                      );
                    })}
                  </div>
                </section>
              ) : (
                <section className="gwb-skill-save__aside-section" data-testid="skill-save-params-panel">
                  <div className="gwb-skill-save__params-list">
                    {params.map((p, idx) => (
                      <div key={p.name} className="gwb-skill-save__param-card">
                        <div className="gwb-skill-save__param-head">
                          <span className="gwb-skill-save__param-identity">
                            <span className="gwb-skill-save__param-label">{p.label}</span>
                            <code className="gwb-skill-save__param-code">{`{{${p.name}}}`}</code>
                          </span>
                          <button
                            type="button"
                            className="gwb-skill-save__param-remove"
                            disabled={saving || handoffBusy}
                            title={t('workbenchSkillSave.paramRemoveTitle')}
                            aria-label={t('workbenchSkillSave.paramRemoveTitle')}
                            onClick={() => setParams((prev) => prev.filter((_, i) => i !== idx))}
                          >
                            <X size={13} aria-hidden="true" />
                          </button>
                        </div>
                        <input
                          className="gwb-skill-save__input gwb-skill-save__input--sm"
                          value={p.default ?? ''}
                          disabled={saving || handoffBusy}
                          onChange={(e) => {
                            const val = e.target.value;
                            setParams((prev) =>
                              prev.map((it, i) => (i === idx ? { ...it, default: val } : it)),
                            );
                          }}
                          placeholder={t('workbenchSkillSave.paramDefaultPlaceholder')}
                        />
                      </div>
                    ))}
                  </div>
                </section>
              )}
            </aside>
          </div>
        </>
      )}
    </Modal>
  );
}

export const SkillSavePreviewModal = SkillSavePreviewCard;
