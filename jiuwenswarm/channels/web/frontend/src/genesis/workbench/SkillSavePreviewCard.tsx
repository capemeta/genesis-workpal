/**
 * Unified skill precipitation & recording preview/confirmation modal.
 * Renders as a centered, standardized full-viewport dialog with:
 * - Quality-first AI refinement (5-minute timeout, staged progress, explicit retry — no silent fallback)
 * - Two-column authoring + execution blueprint studio with auto-growing long-text editors
 * - SKILL.md body editing + optional one-click handoff to Task Space `skill-creator`
 */

import { useEffect, useId, useMemo, useState, type KeyboardEvent } from 'react';
import {
  AlertTriangle,
  ArrowUpRight,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  ListChecks,
  Loader2,
  RefreshCw,
  ShieldAlert,
  SlidersHorizontal,
  Sparkles,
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
  existingAppSkills: WorkbenchCompiledSkill[];
  onConfirm: (payload: SkillSaveConfirmPayload) => Promise<void>;
  onCancel: () => void;
  onRetryRefine?: (customInstruction?: string, previousDraft?: Partial<WorkbenchSkillDraft>) => void;
  onUseFallbackDraft?: () => void;
  onHandoffToSkillCreator?: (payload: Partial<SkillSaveConfirmPayload> & { custom_instruction?: string }) => Promise<void>;
}

function formatElapsed(seconds: number): string {
  const mins = Math.floor(seconds / 60);
  const secs = seconds % 60;
  return `${String(mins).padStart(2, '0')}:${String(secs).padStart(2, '0')}`;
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
  existingAppSkills,
  onConfirm,
  onCancel,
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
    setElapsedSeconds(0);
    const timer = window.setInterval(() => {
      setElapsedSeconds((prev) => prev + 1);
    }, 1000);
    return () => window.clearInterval(timer);
  }, [loading]);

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
  }, [draft]);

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

  const headerBadge =
    !loading && !isFailedState ? (
      <Tag variant={refinedBy === 'llm' ? 'info' : 'warning'}>
        {refinedBy === 'llm'
          ? repaired
            ? t('workbenchSkillSave.badgeAiRepaired')
            : t('workbenchSkillSave.badgeAi')
          : t('workbenchSkillSave.badgeFallback')}
      </Tag>
    ) : null;

  const nameCountNear = nameZh.length >= Math.floor(SKILL_NAME_ZH_MAX_LENGTH * 0.9);
  const nameCountLimit = nameZh.length >= SKILL_NAME_ZH_MAX_LENGTH;
  const nameEnCountNear = nameEn.length >= Math.floor(SKILL_NAME_EN_MAX_LENGTH * 0.9);
  const nameEnCountLimit = nameEn.length >= SKILL_NAME_EN_MAX_LENGTH;

  const footerLeading =
    loading || isFailedState ? null : trimmedName.length === 0 ? (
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
    <Button variant="secondary" size="md" onClick={onCancel} data-testid="skill-save-modal-cancel">
      {t('workbenchSkillSave.cancelLoading')}
    </Button>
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

  return (
    <Modal
      open={open && overlayReady}
      onClose={onCancel}
      size="lg"
      bodyFlush
      closeDisabled={saving || handoffBusy}
      closeOnBackdrop={false}
      title={modalTitle}
      subtitle={modalSubtitle}
      icon={<Sparkles size={18} />}
      headerExtra={headerBadge}
      footerLeading={footerLeading}
      footer={footerContent}
      testId="skill-save-modal"
    >
      {loading ? (
        <div className="gwb-skill-save__loading" data-testid="skill-save-modal-loading">
          <div className="gwb-skill-save__loading-orb" aria-hidden="true">
            <Loader2 size={22} className="gwb-spin" />
          </div>
          <h3 className="gwb-skill-save__loading-title">{t('workbenchSkillSave.loadingHeading')}</h3>
          <p className="gwb-skill-save__loading-desc">{t('workbenchSkillSave.loadingDetail')}</p>
          <div className="gwb-skill-save__stages">
            <div className="gwb-skill-save__stage-row is-done">
              <CheckCircle2 size={14} aria-hidden="true" />
              <span>{t('workbenchSkillSave.loadingStageClean')}</span>
            </div>
            <div className="gwb-skill-save__stage-row is-active">
              <Loader2 size={14} className="gwb-spin" aria-hidden="true" />
              <span>{t('workbenchSkillSave.loadingStageAuthor')}</span>
            </div>
            <div className="gwb-skill-save__stage-row">
              <ShieldAlert size={14} aria-hidden="true" />
              <span>{t('workbenchSkillSave.loadingStageQuality')}</span>
            </div>
          </div>
          <div className="gwb-skill-save__elapsed">
            {t('workbenchSkillSave.loadingElapsed', { elapsed: formatElapsed(elapsedSeconds) })}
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
          {draft?.warnings && draft.warnings.length > 0 ? (
            <div className="gwb-skill-save__warnings" role="status" data-testid="skill-save-modal-warnings">
              {draft.warnings.map((warning, idx) => (
                <div key={idx} className="gwb-skill-save__warning-row">
                  <AlertTriangle size={14} className="gwb-skill-save__warning-icon" aria-hidden="true" />
                  <span>{warning}</span>
                </div>
              ))}
            </div>
          ) : null}

          <div className="gwb-skill-save__layout">
            {/* Left pane: Skill naming, rich long-text descriptions, trigger & save rules */}
            <div className="gwb-skill-save__main">
              {onRetryRefine ? (
                <div className="gwb-skill-save__refine-bar">
                  <div className="gwb-skill-save__refine-bar-head">
                    <button
                      type="button"
                      className="gwb-skill-save__refine-trigger"
                      disabled={saving || handoffBusy}
                      onClick={() => setShowRefineAgain((prev) => !prev)}
                      data-testid="skill-save-rerefine-toggle"
                    >
                      <RefreshCw size={12} aria-hidden="true" />
                      <span>{t('workbenchSkillSave.refineAgainToggle')}</span>
                    </button>
                  </div>
                  {showRefineAgain ? (
                    <>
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
                    </>
                  ) : null}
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
                maxHeight={200}
                expandedMaxHeight={440}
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

            {/* Right pane: Execution steps checklist & extracted dynamic parameters */}
            <aside className="gwb-skill-save__aside" aria-label={t('workbenchSkillSave.stepsHeading')}>
              <section className="gwb-skill-save__aside-section">
                <div className="gwb-skill-save__aside-head">
                  <h3 className="gwb-skill-save__aside-title">
                    <ListChecks size={15} aria-hidden="true" />
                    <span>{t('workbenchSkillSave.stepsHeading')}</span>
                  </h3>
                  <div className="gwb-skill-save__aside-meta">
                    <span>
                      {t('workbenchSkillSave.stepsCount', {
                        selected: activeSteps.length,
                        total: steps.length,
                      })}
                    </span>
                    {!allStepsIncluded && steps.length > 0 ? (
                      <button
                        type="button"
                        className="gwb-skill-save__text-btn"
                        disabled={saving || handoffBusy}
                        onClick={() => setSteps((prev) => prev.map((it) => ({ ...it, _included: true })))}
                      >
                        {t('workbenchSkillSave.selectAllSteps')}
                      </button>
                    ) : null}
                  </div>
                </div>

                {activeSteps.length === 0 ? (
                  <div className="gwb-skill-save__steps-empty" role="alert">
                    <AlertTriangle size={14} className="gwb-skill-save__warning-icon" aria-hidden="true" />
                    <span>{t('workbenchSkillSave.stepsEmptyWarning')}</span>
                  </div>
                ) : null}

                <div className="gwb-skill-save__steps-list">
                  {steps.map((step, idx) => {
                    const isHighRisk = Boolean(step.high_risk);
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
                              <span className="gwb-skill-save__step-op">{String(step.op || 'click')}</span>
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

              {params.length > 0 ? (
                <section className="gwb-skill-save__aside-section">
                  <div className="gwb-skill-save__aside-head">
                    <h3 className="gwb-skill-save__aside-title">{t('workbenchSkillSave.paramsHeading')}</h3>
                    <span className="gwb-skill-save__aside-meta">
                      {t('workbenchSkillSave.paramsCount', { count: params.length })}
                    </span>
                  </div>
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
              ) : null}
            </aside>
          </div>
        </>
      )}
    </Modal>
  );
}

export const SkillSavePreviewModal = SkillSavePreviewCard;
