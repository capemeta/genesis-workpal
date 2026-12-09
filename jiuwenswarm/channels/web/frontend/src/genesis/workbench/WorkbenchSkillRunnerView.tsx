import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import {
  AlertTriangle,
  ArrowLeft,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Code2,
  CopyPlus,
  Crosshair,
  FolderPlus,
  Hand,
  Loader2,
  Play,
  Rocket,
  RotateCcw,
  Save,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Square,
  Table2,
  Wrench,
  Zap,
} from 'lucide-react';
import type { WorkbenchCompiledSkillDetail, WorkbenchExcelArtifact } from './types';
import type { ElectronWorkbenchActionPayload } from '../../types/electron';
import {
  applySkillLocatorPatchApi,
  archiveAutomationArtifactToLibraryApi,
  compileAutomationSkillApi,
  exportAutomationExcelApi,
  fetchCompiledSkillDetailApi,
  healAutomationStepApi,
  rollbackSkillLocatorsApi,
  updateCompiledSkillApi,
} from './workbenchApi';
import { registerSkillAbortHandler, useWorkbenchStore } from './useWorkbenchStore';
import { toast } from '../../components/ui/Toast/toastStore';

interface WorkbenchSkillRunnerViewProps {
  slug: string;
  tabId: string;
  appName: string;
  onBack: () => void;
  onHandoverToAi?: (prompt: string) => void;
}

interface StepRunRecord {
  stepId: string;
  op: string;
  intent: string;
  friendlyTitle: string;
  techDetail: string;
  status: 'pending' | 'running' | 'done' | 'healed' | 'waiting_human' | 'manual_done' | 'paused' | 'error';
  detail?: string;
}

interface PendingFlowEdit {
  replaceIndex: number;
  originalTitle: string;
  recordedSteps: Array<Record<string, unknown>>;
}

interface PendingBrowserOutcome {
  index: number;
  workflowVersion: string;
}

const MAX_HEALS_PER_RUN = 3;

function substituteParams(raw: unknown, params: Record<string, string>): string {
  let out = String(raw ?? '');
  for (const [k, v] of Object.entries(params)) {
    out = out.replaceAll(`{{${k}}}`, v);
  }
  return out;
}

function extractItemsByPath(data: unknown, itemsPath: string): Array<Record<string, unknown>> {
  if (!itemsPath || itemsPath === '$') {
    return Array.isArray(data) ? (data as Array<Record<string, unknown>>) : [];
  }
  let cur: unknown = data;
  for (const seg of itemsPath.split('.')) {
    if (!cur || typeof cur !== 'object') return [];
    cur = (cur as Record<string, unknown>)[seg];
  }
  return Array.isArray(cur) ? (cur as Array<Record<string, unknown>>) : [];
}

function formatFriendlyStep(
  op: string,
  intent: string,
  rawStep: Record<string, unknown>,
  locator: Record<string, unknown>,
): { friendlyTitle: string; techDetail: string } {
  const cleanIntent = intent.trim();
  const apiPattern = String(locator.url_pattern || rawStep.api_url_pattern || '').trim();

  if (op === 'click') {
    const alreadyVerbed = /^(点击|进入|打开|切换|展开|选择|查看)/.test(cleanIntent);
    const friendlyTitle = alreadyVerbed ? cleanIntent : `点击「${cleanIntent}」`;
    const parts = [
      `[click] ${String(locator.name || cleanIntent)}`,
      locator.aria_label ? `aria="${String(locator.aria_label)}"` : '',
      locator.container_text ? `卡片="${String(locator.container_text)}"` : '',
      locator.css_hint ? `css=${String(locator.css_hint)}` : '',
    ].filter(Boolean);
    return {
      friendlyTitle,
      techDetail: parts.join(' · '),
    };
  }
  if (op === 'navigate') {
    const target = String(rawStep.url || cleanIntent);
    return {
      friendlyTitle: cleanIntent.startsWith('打开') ? cleanIntent : `前往页面「${cleanIntent}」`,
      techDetail: `[navigate] ${target}`,
    };
  }
  if (op === 'fill' || op === 'select') {
    const label = String(locator.name || cleanIntent);
    return {
      friendlyTitle: `填写「${label}」`,
      techDetail: `[${op}] ${label}`,
    };
  }
  if (op === 'capture_api' || op === 'read_api_data' || op === 'fetch_paginated') {
    const shortSeg = apiPattern.split('?')[0].split('/').filter(Boolean).slice(-2).join('/');
    return {
      friendlyTitle: op === 'fetch_paginated' ? '批量读取分页数据' : '读取结构化接口数据',
      techDetail: `[${op}] ${apiPattern || shortSeg || cleanIntent}`,
    };
  }
  if (op === 'capture_screenshot') {
    return {
      friendlyTitle: cleanIntent || '截取当前页面',
      techDetail: `[capture_screenshot] ${cleanIntent}`,
    };
  }
  if (op === 'run_transform') {
    return {
      friendlyTitle: '汇总数据并生成 Excel',
      techDetail: `[run_transform] ${cleanIntent}`,
    };
  }
  if (op === 'wait_for') {
    return {
      friendlyTitle: '等待页面加载完成',
      techDetail: `[wait_for] ${Number(rawStep.ms || 600)}ms`,
    };
  }
  if (op === 'human_checkpoint') {
    return {
      friendlyTitle: `人工确认「${cleanIntent}」`,
      techDetail: `[human_checkpoint] ${cleanIntent}`,
    };
  }
  return {
    friendlyTitle: cleanIntent || op,
    techDetail: `[${op}] ${cleanIntent}`,
  };
}

function buildMergedRawSteps(
  skill: WorkbenchCompiledSkillDetail,
  pendingPatch: Record<string, Record<string, unknown>>,
  flowEdits: PendingFlowEdit[],
): Array<Record<string, unknown>> {
  const editByIdx = new Map<number, PendingFlowEdit>();
  for (const edit of flowEdits) {
    editByIdx.set(edit.replaceIndex, edit);
  }
  const merged: Array<Record<string, unknown>> = [];
  for (let idx = 0; idx < skill.steps.length; idx += 1) {
    const edit = editByIdx.get(idx);
    if (edit) {
      merged.push(...edit.recordedSteps);
      continue;
    }
    const raw = skill.steps[idx];
    const stepId = String(raw.step_id || `step_${idx + 1}`);
    const loc = { ...(skill.locators[stepId] || {}), ...(pendingPatch[stepId] || {}) };
    const { step_id: _omitStepId, ...restRaw } = raw;
    void _omitStepId;
    merged.push({
      ...restRaw,
      label: String(loc.name || raw.intent || `步骤 ${idx + 1}`),
      ...(loc.role ? { role: loc.role } : {}),
      ...(loc.text ? { text: loc.text } : {}),
      ...(loc.aria_label ? { aria_label: loc.aria_label } : {}),
      ...(loc.test_id ? { test_id: loc.test_id } : {}),
      ...(loc.css_hint ? { css_hint: loc.css_hint } : {}),
      ...(loc.href ? { href: loc.href } : {}),
      ...(loc.container_text ? { container_text: loc.container_text } : {}),
      ...(loc.element_id ? { element_id: loc.element_id } : {}),
      ...(loc.method ? { method: loc.method } : {}),
      ...(loc.url_pattern ? { api_url_pattern: loc.url_pattern } : {}),
      ...(loc.items_path ? { items_path: loc.items_path } : {}),
      ...(loc.page_param ? { page_param: loc.page_param } : {}),
    });
  }
  return merged;
}

export function WorkbenchSkillRunnerView({
  slug,
  tabId,
  appName,
  onBack,
  onHandoverToAi,
}: WorkbenchSkillRunnerViewProps) {
  const { t } = useTranslation();
  const setSkillRunBanner = useWorkbenchStore((s) => s.setSkillRunBanner);
  const loadRecordedSkills = useWorkbenchStore((s) => s.loadRecordedSkills);
  const handoffArtifactToTaskSpace = useWorkbenchStore((s) => s.handoffArtifactToTaskSpace);

  const [loading, setLoading] = useState(false);
  const [skill, setSkill] = useState<WorkbenchCompiledSkillDetail | null>(null);
  const [paramValues, setParamValues] = useState<Record<string, string>>({});
  const [stepStates, setStepStates] = useState<StepRunRecord[]>([]);
  const [running, setRunning] = useState(false);
  const [completed, setCompleted] = useState(false);
  const [pausedIndex, setPausedIndex] = useState<number | null>(null);
  const [failedIndex, setFailedIndex] = useState<number | null>(null);
  const [showTechDetails, setShowTechDetails] = useState(false);
  const [pendingCheckpoint, setPendingCheckpoint] = useState<{
    index: number;
    stepId: string;
    intent: string;
    reason: string;
    approvalGuard?: string;
  } | null>(null);
  const [pendingPatch, setPendingPatch] = useState<Record<string, Record<string, unknown>>>({});
  const [pendingFlowEdits, setPendingFlowEdits] = useState<PendingFlowEdit[]>([]);
  const [teachMode, setTeachMode] = useState<'idle' | 'picking' | 'takeover'>('idle');
  const [teachTargetIndex, setTeachTargetIndex] = useState<number | null>(null);
  const [takeoverRecordEnabled, setTakeoverRecordEnabled] = useState(true);
  const [takeoverStepCount, setTakeoverStepCount] = useState(0);
  const [saveAsMode, setSaveAsMode] = useState(false);
  const [saveAsName, setSaveAsName] = useState('');
  const [savingOptimization, setSavingOptimization] = useState(false);
  const [healCount, setHealCount] = useState(0);
  const [artifact, setArtifact] = useState<WorkbenchExcelArtifact | null>(null);
  const [capturedPreview, setCapturedPreview] = useState<{
    kind: 'list' | 'object';
    count: number;
    sourceUrl: string;
    columns: string[];
    sampleRows: Array<Record<string, unknown>>;
    detailObj?: Record<string, unknown>;
  } | null>(null);
  const [exportingOnDemand, setExportingOnDemand] = useState(false);
  const [runError, setRunError] = useState<string | null>(null);
  const [backupAvailable, setBackupAvailable] = useState(false);
  const [pendingOutcome, setPendingOutcome] = useState<PendingBrowserOutcome | null>(null);
  const unverifiedAction = useRef<PendingBrowserOutcome | null>(null);
  const unverifiedStorageKey = `workpal.workbench.skill-outcome.${tabId}.${slug}`;
  const workflowVersion = skill
    ? [skill.manifest.updated_at, skill.manifest.integrity?.steps_sha256, skill.manifest.integrity?.locators_sha256].join('/')
    : '';

  useEffect(() => {
    let marker: PendingBrowserOutcome | null = null;
    try {
      const saved = window.localStorage.getItem(unverifiedStorageKey);
      const parsed = saved ? JSON.parse(saved) as Partial<PendingBrowserOutcome> | null : null;
      if (parsed && typeof parsed.index === 'number' && Number.isSafeInteger(parsed.index) && parsed.index >= 0
          && typeof parsed.workflowVersion === 'string') {
        marker = { index: parsed.index, workflowVersion: parsed.workflowVersion };
      }
    } catch {
      // Keep the in-memory guard when browser storage is unavailable.
    }
    unverifiedAction.current = marker;
    setPendingOutcome(marker);
  }, [unverifiedStorageKey]);

  const trackUnverifiedAction = (index: number | null) => {
    const marker = index === null ? null : { index, workflowVersion };
    unverifiedAction.current = marker;
    setPendingOutcome(marker);
    try {
      if (index === null) window.localStorage.removeItem(unverifiedStorageKey);
      else window.localStorage.setItem(unverifiedStorageKey, JSON.stringify(marker));
    } catch {
      // The current view still keeps the action blocked in memory.
    }
  };

  const abortRef = useRef(false);
  const activeStepIdxRef = useRef<number>(0);
  const pendingPatchRef = useRef<Record<string, Record<string, unknown>>>({});
  const takeoverPollRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const teachModeRef = useRef<'idle' | 'picking' | 'takeover'>('idle');
  const stepItemRefs = useRef<Array<HTMLDivElement | null>>([]);
  const capturedDatasetRef = useRef<{
    records: Array<Record<string, unknown>>;
    rawJsonPath?: string;
    runId?: string;
    pagesFetched: number;
    sourceUrl: string;
  } | null>(null);

  useEffect(() => {
    teachModeRef.current = teachMode;
  }, [teachMode]);

  // Allow Esc key even when focus is inside the right drawer while in point-to-teach mode.
  useEffect(() => {
    if (teachMode !== 'picking') return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        const wb = window.jiuwenDesktop?.workbench;
        void wb?.cancelPickTarget?.(tabId).catch(() => {});
        setTeachMode('idle');
        setTeachTargetIndex(null);
        setSkillRunBanner(tabId, null);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [teachMode, tabId, setSkillRunBanner]);

  const buildInitialSteps = useCallback((detail: WorkbenchCompiledSkillDetail): StepRunRecord[] => {
    return detail.steps.map((s, idx) => {
      const stepId = String(s.step_id || `step_${idx + 1}`);
      const op = String(s.op || 'click');
      const intent = String(s.intent || `步骤 ${idx + 1}`);
      const locator = detail.locators[stepId] || {};
      const { friendlyTitle, techDetail } = formatFriendlyStep(op, intent, s, locator);
      return {
        stepId,
        op,
        intent,
        friendlyTitle,
        techDetail,
        status: 'pending',
      };
    });
  }, []);

  const clearTakeoverTimer = useCallback(() => {
    if (takeoverPollRef.current) {
      clearInterval(takeoverPollRef.current);
      takeoverPollRef.current = null;
    }
  }, []);

  useEffect(() => {
    setLoading(true);
    setSkill(null);
    setRunError(null);
    setArtifact(null);
    setPendingCheckpoint(null);
    setPendingPatch({});
    pendingPatchRef.current = {};
    setPendingFlowEdits([]);
    setTeachMode('idle');
    setTeachTargetIndex(null);
    setSaveAsMode(false);
    setHealCount(0);
    setPausedIndex(null);
    setFailedIndex(null);
    setCompleted(false);
    setBackupAvailable(false);
    abortRef.current = false;
    capturedDatasetRef.current = null;

    let cancelled = false;
    void fetchCompiledSkillDetailApi(slug)
      .then((res) => {
        if (cancelled) return;
        const detail = res.skill;
        setSkill(detail);
        setSaveAsName(`${detail.manifest.name}（优化版）`);
        const initParams: Record<string, string> = {};
        for (const p of detail.manifest.params_schema || []) {
          initParams[p.name] = String(p.default ?? '');
        }
        setParamValues(initParams);
        setStepStates(buildInitialSteps(detail));
      })
      .catch((err) => {
        if (!cancelled) {
          setRunError(err instanceof Error ? err.message : '加载技能定义失败');
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });

    return () => {
      cancelled = true;
      abortRef.current = true;
      clearTakeoverTimer();
      const wb = window.jiuwenDesktop?.workbench;
      if (teachModeRef.current === 'picking') {
        void wb?.cancelPickTarget?.(tabId).catch(() => {});
      }
      if (teachModeRef.current === 'takeover') {
        void wb?.stopRecording?.(tabId).catch(() => {});
      }
      registerSkillAbortHandler(tabId, null);
      setSkillRunBanner(tabId, null);
    };
  }, [slug, tabId, buildInitialSteps, clearTakeoverTimer, setSkillRunBanner]);

  const updateStep = useCallback((index: number, patch: Partial<StepRunRecord>) => {
    setStepStates((prev) => prev.map((item, i) => (i === index ? { ...item, ...patch } : item)));
  }, []);

  const stopCurrentRun = useCallback(() => {
    abortRef.current = true;
  }, []);

  const executeFromIndex = async (
    startIdx: number,
    options: { approveCurrent?: boolean; manualDoneCurrent?: boolean; resetAll?: boolean; approvalGuard?: string } = {},
  ) => {
    if (!skill) return;
    if (unverifiedAction.current !== null) {
      if (!options.manualDoneCurrent || startIdx !== unverifiedAction.current.index
          || unverifiedAction.current.workflowVersion !== workflowVersion) return;
    }
    const wb = window.jiuwenDesktop?.workbench;
    if (!wb?.executeAction) {
      setRunError('技能回放需在启元桌面客户端内置标签中运行');
      return;
    }

    abortRef.current = false;
    setRunning(true);
    setCompleted(false);
    setRunError(null);
    setPendingCheckpoint(null);
    setPausedIndex(null);
    setFailedIndex(null);

    if (options.resetAll || startIdx === 0) {
      capturedDatasetRef.current = null;
      setArtifact(null);
      setCapturedPreview(null);
      setStepStates(buildInitialSteps(skill));
    }

    registerSkillAbortHandler(tabId, () => {
      abortRef.current = true;
    });

    const totalSteps = skill.steps.length;
    const allowedOrigins = skill.manifest.allowed_origins || [];
    const leaseId = `wb-skill-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;
    let localHealCount = options.resetAll || startIdx === 0 ? 0 : healCount;
    if (options.resetAll || startIdx === 0) {
      setHealCount(0);
    }
    // Preserve unsaved taught locators across re-runs so users can verify before committing to disk.
    const localPatch: Record<string, Record<string, unknown>> = { ...pendingPatchRef.current };

    const dispatchMutation = async (index: number, action: ElectronWorkbenchActionPayload) => {
      trackUnverifiedAction(index);
      const result = await wb.executeAction!(tabId, action, 'guided_auto');
      if (result.status === 'outcome_unknown') throw new Error(t('workbenchWriteSafety.verifyOutcome'));
      trackUnverifiedAction(null);
      return result;
    };

    try {
      const leaseRes = await wb.acquireLease?.(tabId, { leaseId, mode: 'exclusive', ownerType: 'skill_runner' });
      if (leaseRes && !leaseRes.ok) {
        throw new Error('当前页面正被其他自动化或录制任务占用，请稍后再试');
      }
      await wb.setAiActive?.(tabId, true).catch(() => {});

      let approveNext = Boolean(options.approveCurrent);
      let skipManualNext = Boolean(options.manualDoneCurrent);

      for (let idx = startIdx; idx < totalSteps; idx += 1) {
        activeStepIdxRef.current = idx;
        const rawStep = skill.steps[idx];
        const stepId = String(rawStep.step_id || `step_${idx + 1}`);
        const op = String(rawStep.op || 'click');
        const intent = String(rawStep.intent || `步骤 ${idx + 1}`);
        const locator = { ...(skill.locators[stepId] || {}), ...(localPatch[stepId] || {}) };
        const { friendlyTitle } = formatFriendlyStep(op, intent, rawStep, locator);

        if (abortRef.current) {
          updateStep(idx, { status: 'paused', detail: '已暂停，可手动操作页面后继续' });
          setPausedIndex(idx);
          setSkillRunBanner(tabId, null);
          return;
        }

        stepItemRefs.current[idx]?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });

        if (skipManualNext) {
          skipManualNext = false;
          updateStep(idx, { status: 'manual_done', detail: '已由人工手动完成' });
          if (unverifiedAction.current?.index === idx) trackUnverifiedAction(null);
          continue;
        }

        if ((op === 'human_checkpoint' || Boolean(rawStep.high_risk)) && !approveNext) {
          updateStep(idx, { status: 'waiting_human', detail: '涉及高危操作，请确认后继续' });
          setPausedIndex(idx);
          setPendingCheckpoint({
            index: idx,
            stepId,
            intent: friendlyTitle,
            reason: '该步骤涉及提交、审批或不可逆操作，请核对左侧页面后确认放行',
          });
          setSkillRunBanner(tabId, {
            slug: skill.slug,
            skillName: skill.manifest.name,
            status: 'waiting_human',
            currentStep: idx + 1,
            totalSteps,
            label: `等待人工确认：${friendlyTitle}`,
          });
          return;
        }
        const humanApprovedThisStep = approveNext;
        approveNext = false;

        updateStep(idx, { status: 'running', detail: '正在执行…' });
        setSkillRunBanner(tabId, {
          slug: skill.slug,
          skillName: skill.manifest.name,
          status: 'running',
          currentStep: idx + 1,
          totalSteps,
          label: friendlyTitle,
        });

        if (op === 'wait_for') {
          await wb.executeAction(tabId, { type: 'wait', ms: Number(rawStep.ms || 600) }, 'guided_auto');
          updateStep(idx, { status: 'done', detail: '页面已就绪' });
          continue;
        }

        if (op === 'navigate') {
          const targetUrl = substituteParams(rawStep.url || skill.manifest.target_url, paramValues);
          const res = await wb.executeAction(
            tabId,
            { type: 'navigate', url: targetUrl, ...(allowedOrigins.length ? { allowedOrigins } : {}) },
            'guided_auto',
          );
          if (!res.ok) throw new Error(`未能打开目标页面：${targetUrl}`);
          updateStep(idx, { status: 'done', detail: '已进入目标页面' });
          continue;
        }

        if (op === 'click') {
          let clickRes = await dispatchMutation(
            idx,
            {
              type: 'click',
              elementId: String(locator.element_id || ''),
              label: String(locator.name || intent),
              ariaLabel: String(locator.aria_label || ''),
              text: String(locator.text || ''),
              testId: String(locator.test_id || ''),
              cssHint: String(locator.css_hint || ''),
              href: String(locator.href || ''),
              containerText: String(locator.container_text || ''),
              humanApproved: humanApprovedThisStep,
              requireApprovalGuard: true,
              approvalGuard: idx === startIdx ? options.approvalGuard : undefined,
            },
          );

          if (abortRef.current) {
            updateStep(idx, { status: 'paused', detail: '已停止，控制权已交还' });
            setPausedIndex(idx);
            setSkillRunBanner(tabId, null);
            return;
          }

          if (clickRes.status === 'requires_human_confirmation') {
            updateStep(idx, { status: 'waiting_human', detail: '命中高危提交控件，等待确认' });
            setPausedIndex(idx);
            setPendingCheckpoint({
              index: idx,
              stepId,
              intent: clickRes.targetText || friendlyTitle,
              reason: '左侧页面已用琥珀框标出该高危按钮，请复核后决定是否放行',
              approvalGuard: clickRes.approvalGuard,
            });
            setSkillRunBanner(tabId, {
              slug: skill.slug,
              skillName: skill.manifest.name,
              status: 'waiting_human',
              currentStep: idx + 1,
              totalSteps,
              label: `高危确认：${clickRes.targetText || intent}`,
            });
            return;
          }

          if (!clickRes.ok && clickRes.status === 'not_found') {
            if (localHealCount >= MAX_HEALS_PER_RUN) {
              throw new Error(`未在当前页面找到「${intent}」，已达自动适配上限，可直接点选示教或接管`);
            }
            updateStep(idx, {
              status: 'running',
              detail: `未直接命中，正在尝试智能重新定位 (${localHealCount + 1}/${MAX_HEALS_PER_RUN})…`,
            });
            const snap = await wb.inspectPage?.(tabId, { includeVisualFallback: false, disableAutoVisual: true }).catch(() => null);
            if (abortRef.current) {
              updateStep(idx, { status: 'paused', detail: '已停止定位尝试' });
              setPausedIndex(idx);
              setSkillRunBanner(tabId, null);
              return;
            }
            const healRes = await healAutomationStepApi({
              skill_slug: skill.slug,
              step: rawStep,
              page_snapshot: snap as unknown as Record<string, unknown> | null,
            });
            const healed = healRes.healed_locator;
            if (!healed) {
              throw new Error(`当前页面未找到「${intent}」，你可以直接在左侧点选正确控件教它学会`);
            }
            localHealCount += 1;
            setHealCount(localHealCount);
            clickRes = await dispatchMutation(
              idx,
              {
                type: 'click',
                elementId: healed.element_id || '',
                label: healed.name || intent,
                ariaLabel: healed.aria_label || '',
                text: healed.text || '',
                testId: healed.test_id || '',
                cssHint: healed.css_hint || '',
                href: healed.href || '',
                containerText: healed.container_text || '',
                humanApproved: humanApprovedThisStep,
                requireApprovalGuard: true,
              },
            );
            if (clickRes.status === 'requires_human_confirmation') {
              localPatch[stepId] = { ...locator, ...healed };
              pendingPatchRef.current = { ...localPatch };
              setPausedIndex(idx);
              setPendingCheckpoint({
                index: idx, stepId, intent: clickRes.targetText || friendlyTitle,
                reason: t('workbenchWriteSafety.reviewRelocated'), approvalGuard: clickRes.approvalGuard,
              });
              return;
            }
            if (!clickRes.ok) {
              throw new Error(`智能定位后仍未能点击「${intent}」，请点选左侧目标控件示教`);
            }
            const richHealed: Record<string, unknown> = {
              ...locator,
              ...healed,
              ...(clickRes.locator?.ariaLabel ? { aria_label: clickRes.locator.ariaLabel } : {}),
              ...(clickRes.locator?.text ? { text: clickRes.locator.text } : {}),
              ...(clickRes.locator?.containerText ? { container_text: clickRes.locator.containerText } : {}),
              ...(clickRes.locator?.href ? { href: clickRes.locator.href } : {}),
              ...(clickRes.locator?.cssHint ? { css_hint: clickRes.locator.cssHint } : {}),
              ...(clickRes.locator?.testId ? { test_id: clickRes.locator.testId } : {}),
            };
            localPatch[stepId] = richHealed;
            pendingPatchRef.current = { ...localPatch };
            setPendingPatch({ ...localPatch });
            updateStep(idx, { status: 'healed', detail: '已自动适配新版页面控件并点击成功' });
            continue;
          }

          if (!clickRes.ok) {
            throw new Error(`点击「${intent}」未成功（${clickRes.status}）`);
          }
          updateStep(idx, { status: 'done', detail: `已完成点击「${clickRes.targetText || intent}」` });
          continue;
        }

        if (op === 'fill' || op === 'select') {
          const val = substituteParams(
            rawStep.param_name ? paramValues[String(rawStep.param_name)] : rawStep.value,
            paramValues,
          );
          const snap = await wb.inspectPage?.(tabId, { includeVisualFallback: false, disableAutoVisual: true }).catch(() => null);
          const labelTarget = String(locator.name || intent).toLowerCase();
          const matchedField = (snap?.forms || []).find(
            (f) => f.label.toLowerCase() === labelTarget || f.label.toLowerCase().includes(labelTarget),
          );
          if (!matchedField) {
            throw new Error(`未在当前页面找到表单项「${locator.name || intent}」`);
          }
          if (snap?.fillGuard === null) throw new Error(t('workbenchWriteSafety.staleForm'));
          const fillRes = await dispatchMutation(
            idx,
            {
              type: 'fill',
              fillItems: [{ fieldId: matchedField.fieldId, value: val, sourceReason: `技能 ${skill.manifest.name}` }],
              fillGuard: snap?.fillGuard ?? undefined,
            },
          );
          if (!fillRes.ok) throw new Error(`填报字段「${matchedField.label}」失败`);
          updateStep(idx, { status: 'done', detail: `已填入「${matchedField.label}」` });
          continue;
        }

        if (op === 'capture_api' || op === 'read_api_data' || op === 'fetch_paginated') {
          const pattern = String(locator.url_pattern || rawStep.api_url_pattern || '');
          const listed = await wb.listApis?.(tabId, pattern.split('?')[0]).catch(() => ({ apis: [] }));
          const matched = (listed?.apis || [])[0];
          if (!matched) {
            updateStep(idx, { status: 'done', detail: '沿用当前页面已有数据' });
            continue;
          }
          if (op === 'fetch_paginated' && wb.fetchPaginatedApi) {
            const paged = await wb.fetchPaginatedApi(tabId, {
              templateReqId: matched.reqId,
              pageParam: String(locator.page_param || rawStep.page_param || 'page'),
              maxPages: Number(rawStep.max_pages || 20),
              postApproved: humanApprovedThisStep,
            });
            if (paged.status === 'requires_post_approval') {
              updateStep(idx, { status: 'waiting_human', detail: '批量查询需人工确认放行' });
              setPausedIndex(idx);
              setPendingCheckpoint({
                index: idx,
                stepId,
                intent: '批量读取分页列表数据',
                reason: '该列表使用 POST 查询接口，首次批量拉取需您确认放行',
              });
              setSkillRunBanner(tabId, {
                slug: skill.slug,
                skillName: skill.manifest.name,
                status: 'waiting_human',
                currentStep: idx + 1,
                totalSteps,
                label: '等待确认分页数据读取',
              });
              return;
            }
            if (!paged.ok) throw new Error(`分页数据拉取失败（${paged.status}）`);
            const previewRows = Array.isArray(paged.items) ? paged.items.slice(0, 4) : [];
            const cols = previewRows[0] ? Object.keys(previewRows[0]).slice(0, 5) : [];
            capturedDatasetRef.current = {
              records: paged.offloaded ? [] : (paged.items || []),
              rawJsonPath: paged.rawJsonPath,
              runId: paged.runId,
              pagesFetched: paged.pagesFetched || 1,
              sourceUrl: paged.urlPath || matched.urlPath,
            };
            setCapturedPreview({
              kind: 'list',
              count: paged.itemCount ?? paged.items.length,
              sourceUrl: paged.urlPath || matched.urlPath,
              columns: cols,
              sampleRows: previewRows,
            });
            updateStep(idx, {
              status: 'done',
              detail: `已精准读取 ${paged.itemCount ?? paged.items.length} 条记录（共 ${paged.pagesFetched} 页）`,
            });
          } else {
            const apiData = await wb.getApiData?.(tabId, matched.reqId).catch(() => null);
            const rawPayload = (apiData as { data?: unknown })?.data;
            const rawItems = extractItemsByPath(
              rawPayload,
              String(matched.itemsPath || locator.items_path || ''),
            );
            if (rawItems.length > 0) {
              capturedDatasetRef.current = {
                records: rawItems,
                pagesFetched: 1,
                sourceUrl: matched.urlPath,
              };
              const sampleRows = rawItems.slice(0, 4);
              setCapturedPreview({
                kind: 'list',
                count: rawItems.length,
                sourceUrl: matched.urlPath,
                columns: sampleRows[0] ? Object.keys(sampleRows[0]).slice(0, 5) : [],
                sampleRows,
              });
              updateStep(idx, { status: 'done', detail: `已获取 ${rawItems.length} 条结构化数据` });
            } else if (rawPayload && typeof rawPayload === 'object' && !Array.isArray(rawPayload)) {
              const obj = rawPayload as Record<string, unknown>;
              const detailObj =
                obj.data && typeof obj.data === 'object' && !Array.isArray(obj.data)
                  ? (obj.data as Record<string, unknown>)
                  : obj;
              setCapturedPreview({
                kind: 'object',
                count: Object.keys(detailObj).length,
                sourceUrl: matched.urlPath,
                columns: Object.keys(detailObj).slice(0, 6),
                sampleRows: [],
                detailObj,
              });
              updateStep(idx, { status: 'done', detail: `已获取详情对象（${Object.keys(detailObj).length} 个字段）` });
            } else {
              updateStep(idx, { status: 'done', detail: '已读取接口响应' });
            }
          }
          continue;
        }

        if (op === 'capture_screenshot') {
          await wb.inspectPage?.(tabId, { includeVisualFallback: true, disableAutoVisual: false }).catch(() => null);
          updateStep(idx, { status: 'done', detail: '已捕获当前页面视觉快照' });
          continue;
        }

        if (op === 'run_transform') {
          const ds = capturedDatasetRef.current;
          if (!ds || (!ds.rawJsonPath && ds.records.length === 0)) {
            updateStep(idx, { status: 'done', detail: '当前无可导出记录，已跳过' });
            continue;
          }
          const exported = await exportAutomationExcelApi({
            ...(ds.rawJsonPath
              ? { raw_json_path: ds.rawJsonPath, run_id: ds.runId }
              : { records: ds.records }),
            filename: `${skill.manifest.name}.xlsx`,
            title: skill.manifest.name,
            source_channel: 'api',
            source_url: ds.sourceUrl,
            pages_fetched: ds.pagesFetched,
            app_id: tabId,
          });
          setArtifact(exported.artifact);
          updateStep(idx, { status: 'done', detail: `已生成 ${exported.artifact.filename}` });
          continue;
        }

        updateStep(idx, { status: 'done', detail: '已完成' });
      }

      setCompleted(true);
      setSkillRunBanner(tabId, null);
      toast.open({ content: `技能「${skill.manifest.name}」已完成全部步骤`, variant: 'success' });
    } catch (err) {
      const msg = err instanceof Error ? err.message : '技能执行中断';
      const errIdx = activeStepIdxRef.current;
      updateStep(errIdx, { status: 'error', detail: msg });
      setFailedIndex(errIdx);
      setPausedIndex(errIdx);
      setRunError(msg);
      setSkillRunBanner(tabId, {
        slug: skill.slug,
        skillName: skill.manifest.name,
        status: 'error',
        currentStep: errIdx + 1,
        totalSteps,
        label: '执行中断，可点选示教或在左侧接管',
      });
    } finally {
      setRunning(false);
      registerSkillAbortHandler(tabId, null);
      await wb.releaseLease?.(tabId, leaseId).catch(() => {});
      await wb.setAiActive?.(tabId, false).catch(() => {});
    }
  };

  // Mode 1: Single-click Point-to-Teach on the live left page.
  const startPointToTeach = async (targetIdx: number) => {
    if (!skill || running || teachMode !== 'idle') return;
    const wb = window.jiuwenDesktop?.workbench;
    if (!wb?.pickTargetElement) {
      toast.open({ content: '点选示教需在桌面客户端内置标签中运行', variant: 'warning' });
      return;
    }
    const targetStep = stepStates[targetIdx];
    const rawStep = skill.steps[targetIdx];
    if (!targetStep || !rawStep) return;

    setTeachMode('picking');
    setTeachTargetIndex(targetIdx);
    setSkillRunBanner(tabId, {
      slug: skill.slug,
      skillName: skill.manifest.name,
      status: 'teaching',
      currentStep: targetIdx + 1,
      totalSteps: skill.steps.length,
      label: `教学模式：请在左侧直接点击「${targetStep.friendlyTitle}」对应的控件（Esc 取消）`,
    });

    try {
      const picked = await wb.pickTargetElement(tabId, { stepLabel: targetStep.friendlyTitle });
      setTeachMode('idle');
      setTeachTargetIndex(null);

      if (!picked?.ok || !picked.picked || !picked.locator) {
        setSkillRunBanner(tabId, null);
        return;
      }

      const stepId = String(rawStep.step_id || `step_${targetIdx + 1}`);
      const nextPatch = {
        ...pendingPatchRef.current,
        [stepId]: {
          ...(skill.locators[stepId] || {}),
          ...picked.locator,
        },
      };
      pendingPatchRef.current = nextPatch;
      setPendingPatch(nextPatch);
      setFailedIndex(null);
      setRunError(null);
      updateStep(targetIdx, {
        status: 'healed',
        detail: `已通过点选示教命中「${picked.label || picked.locator.name}」，新定位待保存`,
      });
      toast.open({ content: '已学会该步骤新定位，正在继续执行后续步骤', variant: 'success' });

      if (targetIdx + 1 < skill.steps.length) {
        await executeFromIndex(targetIdx + 1);
      } else {
        setPausedIndex(null);
        setCompleted(true);
        setSkillRunBanner(tabId, null);
      }
    } catch (err) {
      setTeachMode('idle');
      setTeachTargetIndex(null);
      setSkillRunBanner(tabId, null);
      toast.open({ content: err instanceof Error ? err.message : '启动点选示教失败', variant: 'error' });
    }
  };

  const cancelPointToTeach = async () => {
    const wb = window.jiuwenDesktop?.workbench;
    await wb?.cancelPickTarget?.(tabId).catch(() => {});
    setTeachMode('idle');
    setTeachTargetIndex(null);
    setSkillRunBanner(tabId, null);
  };

  // Mode 2: Multi-step Human Takeover (optionally records user steps to patch the skill flow).
  const startManualTakeover = async (targetIdx: number) => {
    if (!skill || running || teachMode !== 'idle') return;
    if (useWorkbenchStore.getState().recordingByTab[tabId]) {
      toast.open({ content: '当前页面正在进行独立操作录制，请先停止顶栏录制后再接管', variant: 'warning' });
      return;
    }
    const wb = window.jiuwenDesktop?.workbench;
    setTeachMode('takeover');
    setTeachTargetIndex(targetIdx);
    setTakeoverRecordEnabled(true);
    setTakeoverStepCount(0);
    setSkillRunBanner(tabId, {
      slug: skill.slug,
      skillName: skill.manifest.name,
      status: 'takeover',
      currentStep: targetIdx + 1,
      totalSteps: skill.steps.length,
      label: '人工接管中：请在左侧自由操作，完成后在右侧点击继续',
    });

    if (wb?.startRecording) {
      try {
        await wb.startRecording(tabId);
        clearTakeoverTimer();
        takeoverPollRef.current = setInterval(() => {
          void wb.getRecordingStatus?.(tabId).then((st) => {
            if (st?.recording) {
              setTakeoverStepCount(st.stepCount || 0);
            }
          }).catch(() => {});
        }, 800);
      } catch {
        // Non-fatal: user can still manually operate and resume without recording.
      }
    }
  };

  const finishManualTakeover = async () => {
    if (!skill || teachMode !== 'takeover' || teachTargetIndex === null) return;
    const targetIdx = teachTargetIndex;
    clearTakeoverTimer();
    const wb = window.jiuwenDesktop?.workbench;

    let recordedSteps: Array<Record<string, unknown>> = [];
    if (wb?.stopRecording) {
      try {
        const stopped = await wb.stopRecording(tabId);
        if (takeoverRecordEnabled && stopped?.steps?.length) {
          for (const s of stopped.steps) {
            recordedSteps.push({
              op: s.kind === 'input' ? 'fill' : s.kind,
              label: s.label,
              role: s.role || '',
              test_id: s.testId || '',
              css_hint: s.cssHint || '',
              aria_label: s.ariaLabel || '',
              text: s.text || '',
              href: s.href || '',
              container_text: s.containerText || '',
              value: s.valuePreview || '',
              url: s.frameUrl || '',
            });
          }
        }
      } catch {
        // Continue gracefully even if recorder returned empty.
      }
    }

    setTeachMode('idle');
    setTeachTargetIndex(null);
    setFailedIndex(null);
    setRunError(null);

    if (recordedSteps.length > 0) {
      const origTitle = stepStates[targetIdx]?.friendlyTitle || `第 ${targetIdx + 1} 步`;
      setPendingFlowEdits((prev) => [
        ...prev.filter((e) => e.replaceIndex !== targetIdx),
        { replaceIndex: targetIdx, originalTitle: origTitle, recordedSteps },
      ]);
      updateStep(targetIdx, {
        status: 'manual_done',
        detail: `已人工接管完成（记录 ${recordedSteps.length} 步补充操作，待保存优化）`,
      });
    } else {
      updateStep(targetIdx, {
        status: 'manual_done',
        detail: '已人工接管完成',
      });
    }

    if (targetIdx + 1 < skill.steps.length) {
      await executeFromIndex(targetIdx + 1);
    } else {
      setPausedIndex(null);
      setCompleted(true);
      setSkillRunBanner(tabId, null);
    }
  };

  const cancelManualTakeover = async () => {
    clearTakeoverTimer();
    const wb = window.jiuwenDesktop?.workbench;
    await wb?.stopRecording?.(tabId).catch(() => {});
    setTeachMode('idle');
    setTeachTargetIndex(null);
    setTakeoverStepCount(0);
    setSkillRunBanner(tabId, null);
  };

  const handleSaveToCurrentSkill = async () => {
    if (!skill || savingOptimization) return;
    setSavingOptimization(true);
    try {
      if (pendingFlowEdits.length > 0) {
        const mergedSteps = buildMergedRawSteps(skill, pendingPatch, pendingFlowEdits);
        const res = await updateCompiledSkillApi(skill.slug, { steps: mergedSteps });
        const refreshed: WorkbenchCompiledSkillDetail = {
          ...skill,
          manifest: { ...skill.manifest, ...res.skill.manifest },
          steps: res.skill.steps,
          locators: res.skill.locators,
        };
        setSkill(refreshed);
        setStepStates(buildInitialSteps(refreshed));
        setPendingFlowEdits([]);
        setPendingPatch({});
        pendingPatchRef.current = {};
        setBackupAvailable(true);
        void loadRecordedSkills();
        toast.open({ content: '已将人工优化写回当前技能（保留旧版可一键回滚）', variant: 'success' });
      } else if (Object.keys(pendingPatch).length > 0) {
        const res = await applySkillLocatorPatchApi(skill.slug, pendingPatch);
        setSkill({ ...skill, locators: res.locators });
        setPendingPatch({});
        pendingPatchRef.current = {};
        setBackupAvailable(true);
        void loadRecordedSkills();
        toast.open({ content: '已保存新定位到当前技能（已备份旧版可一键回滚）', variant: 'success' });
      }
    } catch (err) {
      toast.open({ content: err instanceof Error ? err.message : '保存技能优化失败', variant: 'error' });
    } finally {
      setSavingOptimization(false);
    }
  };

  const handleSaveAsNewSkill = async () => {
    if (!skill || !saveAsName.trim() || savingOptimization) return;
    setSavingOptimization(true);
    try {
      const mergedSteps = buildMergedRawSteps(skill, pendingPatch, pendingFlowEdits);
      const res = await compileAutomationSkillApi({
        name: saveAsName.trim(),
        description: `基于「${skill.manifest.name}」人工示教优化生成，共 ${mergedSteps.length} 个步骤`,
        app_id: skill.manifest.app_id || tabId,
        app_name: skill.manifest.app_name || appName,
        page_url: skill.manifest.target_url,
        steps: mergedSteps,
      });
      setSaveAsMode(false);
      setPendingFlowEdits([]);
      setPendingPatch({});
      pendingPatchRef.current = {};
      void loadRecordedSkills();
      toast.open({ content: `已另存为新技能「${res.skill.manifest.name}」`, variant: 'success' });
    } catch (err) {
      toast.open({ content: err instanceof Error ? err.message : '另存为新技能失败', variant: 'error' });
    } finally {
      setSavingOptimization(false);
    }
  };

  const handleRollback = async () => {
    if (!skill) return;
    try {
      const res = await rollbackSkillLocatorsApi(skill.slug);
      const restored: WorkbenchCompiledSkillDetail = {
        ...skill,
        locators: res.locators || skill.locators,
        steps: res.steps || skill.steps,
        manifest: res.manifest ? { ...skill.manifest, ...res.manifest } : skill.manifest,
      };
      setSkill(restored);
      setStepStates(buildInitialSteps(restored));
      setBackupAvailable(false);
      void loadRecordedSkills();
      toast.open({ content: '已回滚至上一版本技能快照', variant: 'success' });
    } catch (err) {
      toast.open({ content: err instanceof Error ? err.message : '回滚失败', variant: 'error' });
    }
  };

  const progressStats = useMemo(() => {
    const total = stepStates.length;
    const finished = stepStates.filter(
      (s) => s.status === 'done' || s.status === 'healed' || s.status === 'manual_done',
    ).length;
    const runningIdx = stepStates.findIndex((s) => s.status === 'running');
    const percent = total > 0 ? Math.round((finished / total) * 100) : 0;
    return { total, finished, runningIdx, percent };
  }, [stepStates]);

  const progressTone =
    teachMode !== 'idle'
      ? 'running'
      : failedIndex !== null
        ? 'error'
        : pendingCheckpoint
          ? 'amber'
          : completed
            ? 'success'
            : running
              ? 'running'
              : 'idle';

  const progressLabel =
    teachMode === 'picking'
      ? `点选示教中 · 请在左侧点击第 ${(teachTargetIndex ?? 0) + 1} 步对应控件`
      : teachMode === 'takeover'
        ? `人工接管中 · 操作左侧后点下方按钮继续`
        : running
          ? `正在执行第 ${Math.min(progressStats.runningIdx >= 0 ? progressStats.runningIdx + 1 : progressStats.finished + 1, progressStats.total)}/${progressStats.total} 步`
          : pendingCheckpoint
            ? `第 ${pendingCheckpoint.index + 1}/${progressStats.total} 步等待人工确认`
            : failedIndex !== null
              ? `第 ${failedIndex + 1}/${progressStats.total} 步未找到目标 · 可直接示教或接管`
              : pausedIndex !== null
                ? `已暂停于第 ${pausedIndex + 1}/${progressStats.total} 步`
                : completed
                  ? `全部 ${progressStats.total} 步执行完成`
                  : `准备就绪 · 共 ${progressStats.total} 步`;

  const patchCount = Object.keys(pendingPatch).length;
  const hasOptimizations = patchCount > 0 || pendingFlowEdits.length > 0;
  const failedStep = failedIndex !== null ? stepStates[failedIndex] ?? null : null;

  return (
    <div className="gwb-runner-view">
      {/* Inline Runner Sub-Header */}
      <div className="gwb-runner-view__head">
        <button
          type="button"
          className="gwb-runner-back-btn"
          disabled={running || teachMode !== 'idle'}
          title={running || teachMode !== 'idle' ? '请先完成或取消当前操作再返回' : '返回技能列表'}
          onClick={() => {
            setSkillRunBanner(tabId, null);
            onBack();
          }}
        >
          <ArrowLeft size={14} />
        </button>
        <div className="gwb-runner-view__title-wrap">
          <div className="gwb-runner-view__title">
            {skill ? skill.manifest.name : '加载技能…'}
          </div>
          {skill ? (
            <div className="gwb-runner-view__badges">
              <span className="gwb-runner-badge" title="按录制轨迹确定性回放，正常执行不消耗大模型 Token">
                <Zap size={10} />
                极速回放
              </span>
              {skill.manifest.allowed_origins.length > 0 ? (
                <span
                  className="gwb-runner-badge gwb-runner-badge--safe"
                  title={`仅允许在安全域执行：${skill.manifest.allowed_origins.join(', ')}`}
                >
                  <ShieldCheck size={10} />
                  安全域锁定
                </span>
              ) : null}
            </div>
          ) : null}
        </div>
      </div>

      {/* Scrollable Body */}
      <div className="gwb-runner-view__body">
        {loading ? (
          <div className="gwb-ai-msg gwb-ai-msg--loading">正在载入技能步骤…</div>
        ) : skill ? (
          <>
            {/* Live Progress Summary Card */}
            <div className={`gwb-runner-progress gwb-runner-progress--${progressTone}`}>
              <div className="gwb-runner-progress__row">
                <span className="gwb-runner-progress__label">{progressLabel}</span>
                <span className="gwb-runner-progress__pct">{progressStats.percent}%</span>
              </div>
              <div className="gwb-runner-progress__track">
                <div
                  className="gwb-runner-progress__fill"
                  style={{ width: `${completed ? 100 : Math.max(progressStats.percent, running ? 8 : 0)}%` }}
                />
              </div>
            </div>

            {/* Active Teaching / Takeover Banner Card (top of body for immediate clarity) */}
            {teachMode === 'picking' ? (
              <div className="gwb-runner-teach-card">
                <div className="gwb-runner-teach-card__head">
                  <Crosshair size={14} />
                  <span>点选示教模式已激活</span>
                </div>
                <div className="gwb-runner-teach-card__desc">
                  请直接移动鼠标到左侧页面，<strong>点击「{stepStates[teachTargetIndex ?? 0]?.friendlyTitle}」对应的按钮</strong>。点击后页面会同步跳转，系统会自动学会该控件的新定位并继续执行。
                </div>
                <div className="gwb-ai-plan-actions">
                  <button type="button" className="gwb-btn-secondary gwb-btn-sm" onClick={() => void cancelPointToTeach()}>
                    取消点选 (Esc)
                  </button>
                </div>
              </div>
            ) : teachMode === 'takeover' ? (
              <div className="gwb-runner-teach-card">
                <div className="gwb-runner-teach-card__head">
                  <Hand size={14} />
                  <span>人工接管中 · 左侧页面完全开放</span>
                </div>
                <div className="gwb-runner-teach-card__desc">
                  请直接在左侧页面完成需要的操作（如筛选、关闭弹窗或点进目标页面），完成后点击下方继续。
                </div>
                <label className="gwb-runner-teach-check">
                  <input
                    type="checkbox"
                    checked={takeoverRecordEnabled}
                    onChange={(e) => setTakeoverRecordEnabled(e.target.checked)}
                  />
                  <span>
                    同步记录本次操作用于优化技能
                    {takeoverRecordEnabled && takeoverStepCount > 0 ? `（已记录 ${takeoverStepCount} 步）` : ''}
                  </span>
                </label>
                <div className="gwb-ai-plan-actions gwb-ai-plan-actions--wrap">
                  <button
                    type="button"
                    className="gwb-btn-primary gwb-btn-sm"
                    onClick={() => void finishManualTakeover()}
                  >
                    <Play size={12} />
                    接管完成，继续后续步骤
                  </button>
                  <button
                    type="button"
                    className="gwb-btn-secondary gwb-btn-sm"
                    onClick={() => void cancelManualTakeover()}
                  >
                    取消接管
                  </button>
                </div>
              </div>
            ) : null}

            {/* Optional Parameter Inputs */}
            {(skill.manifest.params_schema || []).length > 0 ? (
              <div className="gwb-runner-params">
                <div className="gwb-runner-section-head">运行参数</div>
                {(skill.manifest.params_schema || []).map((p) => (
                  <label key={p.name} className="gwb-runner-param-field">
                    <span>
                      {p.label}
                      {p.required ? ' *' : ''}
                    </span>
                    <input
                      className="gwb-input"
                      disabled={running || teachMode !== 'idle'}
                      value={paramValues[p.name] || ''}
                      onChange={(e) => setParamValues((prev) => ({ ...prev, [p.name]: e.target.value }))}
                      placeholder={`请输入${p.label}`}
                    />
                  </label>
                ))}
              </div>
            ) : null}

            {/* Step Checklist Header */}
            <div className="gwb-runner-section-bar">
              <span className="gwb-runner-section-head">执行步骤</span>
              <button
                type="button"
                className="gwb-runner-tech-toggle"
                onClick={() => setShowTechDetails((v) => !v)}
              >
                <Code2 size={11} />
                {showTechDetails ? '隐藏技术细节' : '技术细节'}
                {showTechDetails ? <ChevronDown size={11} /> : <ChevronRight size={11} />}
              </button>
            </div>

            {/* Step Timeline */}
            <div className="gwb-runner-steps">
              {stepStates.map((st, idx) => {
                const isDone = st.status === 'done' || st.status === 'healed' || st.status === 'manual_done';
                return (
                  <div
                    key={st.stepId}
                    ref={(el) => {
                      stepItemRefs.current[idx] = el;
                    }}
                    className={`gwb-runner-step gwb-runner-step--${st.status}`}
                  >
                    <span className="gwb-runner-step__dot">
                      {st.status === 'running' ? (
                        <Loader2 size={13} className="gwb-spin" />
                      ) : st.status === 'waiting_human' ? (
                        <ShieldAlert size={13} />
                      ) : st.status === 'error' ? (
                        <AlertTriangle size={13} />
                      ) : isDone ? (
                        <CheckCircle2 size={13} />
                      ) : (
                        <span>{idx + 1}</span>
                      )}
                    </span>
                    <div className="gwb-runner-step__body">
                      <div className="gwb-runner-step__title">{st.friendlyTitle}</div>
                      {st.detail ? <div className="gwb-runner-step__detail">{st.detail}</div> : null}
                      {showTechDetails ? (
                        <div className="gwb-runner-step__tech">{st.techDetail}</div>
                      ) : null}
                    </div>
                  </div>
                );
              })}
            </div>

            {/* High-Risk Human Approval Card */}
            {pendingCheckpoint ? (
              <div className="gwb-ai-approval-card" role="alertdialog">
                <div className="gwb-ai-approval-card__head">
                  <ShieldAlert size={14} />
                  <span>高危操作暂停 · 请核对左侧页面</span>
                </div>
                <div className="gwb-ai-approval-card__detail">
                  <div>
                    <strong>待执行步骤：</strong>
                    {pendingCheckpoint.intent}
                  </div>
                  <div>
                    <strong>说明：</strong>
                    {pendingCheckpoint.reason}
                  </div>
                </div>
                <div className="gwb-ai-plan-actions gwb-ai-plan-actions--wrap">
                  <button
                    type="button"
                    className="gwb-btn-primary gwb-btn-sm"
                    onClick={() => void executeFromIndex(pendingCheckpoint.index, {
                      approveCurrent: true, approvalGuard: pendingCheckpoint.approvalGuard,
                    })}
                  >
                    仅本次授权执行
                  </button>
                  <button
                    type="button"
                    className="gwb-btn-secondary gwb-btn-sm"
                    onClick={() => void executeFromIndex(pendingCheckpoint.index, { manualDoneCurrent: true })}
                  >
                    我已手动点完，继续
                  </button>
                  <button
                    type="button"
                    className="gwb-btn-secondary gwb-btn-sm"
                    onClick={() => {
                      setPendingCheckpoint(null);
                      setSkillRunBanner(tabId, null);
                    }}
                  >
                    中止
                  </button>
                </div>
              </div>
            ) : null}

            {/* Failure Recovery Card: Point-to-Teach (Primary) + Multi-Step Takeover + Retry / AI Handover */}
            {runError && failedIndex !== null && pendingOutcome === null && teachMode === 'idle' ? (
              <div className="gwb-runner-recover-card">
                <div className="gwb-runner-recover-card__head">
                  <AlertTriangle size={14} />
                  <span>第 {failedIndex + 1} 步未找到目标控件</span>
                </div>
                <div className="gwb-runner-recover-card__msg">{runError}</div>
                <div className="gwb-runner-recover-actions">
                  {failedStep?.op === 'click' ? (
                    <button
                      type="button"
                      className="gwb-btn-primary gwb-btn-sm gwb-runner-recover-primary"
                      disabled={running}
                      onClick={() => void startPointToTeach(failedIndex)}
                    >
                      <Crosshair size={13} />
                      在左侧点选目标控件（自动学习）
                    </button>
                  ) : null}
                  <div className="gwb-ai-plan-actions gwb-ai-plan-actions--wrap">
                    <button
                      type="button"
                      className="gwb-btn-secondary gwb-btn-sm"
                      disabled={running}
                      onClick={() => void startManualTakeover(failedIndex)}
                    >
                      <Hand size={12} />
                      接管多步操作
                    </button>
                    <button
                      type="button"
                      className="gwb-btn-secondary gwb-btn-sm"
                      disabled={running}
                      onClick={() => void executeFromIndex(failedIndex)}
                    >
                      <RotateCcw size={12} />
                      重试此步
                    </button>
                    {onHandoverToAi ? (
                      <button
                        type="button"
                        className="gwb-btn-secondary gwb-btn-sm"
                        disabled={running}
                        onClick={() => {
                          const remaining = stepStates
                            .slice(failedIndex)
                            .map((s, i) => `${failedIndex + i + 1}. ${s.friendlyTitle}`)
                            .join('；');
                          setSkillRunBanner(tabId, null);
                          onHandoverToAi(
                            `技能「${skill.manifest.name}」执行到第 ${failedIndex + 1} 步（${failedStep?.friendlyTitle || ''}）时未命中控件，请你接管并完成剩余步骤：${remaining}`,
                          );
                        }}
                      >
                        <Sparkles size={12} />
                        交由 AI 接管
                      </button>
                    ) : null}
                  </div>
                </div>
              </div>
            ) : runError && teachMode === 'idle' ? (
              <div className="gwb-ai-risk-card gwb-ai-risk-card--high">
                <div className="gwb-ai-risk-card__head">
                  <AlertTriangle size={13} />
                  <span>加载失败</span>
                </div>
                <div className="gwb-ai-risk-card__detail">{runError}</div>
              </div>
            ) : null}

            {/* General-Purpose Captured Structured Data Card (No Excel-only Assumption) */}
            {!artifact && capturedPreview && completed ? (
              <div className="gwb-ai-artifact-card">
                <div className="gwb-ai-artifact-card__head">
                  <span className="gwb-ai-artifact-card__title">
                    <Table2 size={13} />
                    已捕获结构化数据
                  </span>
                  <span className="gwb-ai-source-badge gwb-ai-source-badge--api">
                    {capturedPreview.kind === 'list'
                      ? `共 ${capturedPreview.count} 条记录`
                      : `详情对象 · ${capturedPreview.count} 字段`}
                  </span>
                </div>
                {capturedPreview.kind === 'list' && capturedPreview.sampleRows.length > 0 ? (
                  <div className="gwb-ai-artifact-table-wrap">
                    <table className="gwb-ai-artifact-table">
                      <thead>
                        <tr>
                          {capturedPreview.columns.slice(0, 4).map((col) => (
                            <th key={col}>{col}</th>
                          ))}
                        </tr>
                      </thead>
                      <tbody>
                        {capturedPreview.sampleRows.slice(0, 3).map((row, rIdx) => (
                          <tr key={rIdx}>
                            {capturedPreview.columns.slice(0, 4).map((col) => (
                              <td key={col}>{String(row[col] ?? '').slice(0, 60)}</td>
                            ))}
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                ) : capturedPreview.detailObj ? (
                  <div className="gwb-ai-artifact-card__kpi">
                    <span>核心字段：{capturedPreview.columns.join('、')}</span>
                  </div>
                ) : null}
                <div className="gwb-ai-plan-actions gwb-ai-plan-actions--wrap">
                  <button
                    type="button"
                    className="gwb-btn-primary gwb-btn-sm"
                    onClick={() => {
                      const summaryJson = JSON.stringify(
                        capturedPreview.kind === 'list'
                          ? capturedPreview.sampleRows.slice(0, 8)
                          : capturedPreview.detailObj,
                      ).slice(0, 1400);
                      setSkillRunBanner(tabId, null);
                      onHandoverToAi?.(
                        `技能「${skill.manifest.name}」刚捕获到结构化数据（来源：${capturedPreview.sourceUrl || appName}，${
                          capturedPreview.kind === 'list'
                            ? `共 ${capturedPreview.count} 条记录`
                            : `${capturedPreview.count} 个字段`
                        }）。数据摘录：${summaryJson}\n请帮我梳理关键信息并告诉我下一步可以做什么处理（总结、对比、填表或生成文档）。`,
                      );
                    }}
                  >
                    <Sparkles size={12} />
                    交给 AI 分析处理
                  </button>
                  {capturedDatasetRef.current &&
                  (capturedDatasetRef.current.rawJsonPath || capturedDatasetRef.current.records.length > 0) ? (
                    <button
                      type="button"
                      className="gwb-btn-secondary gwb-btn-sm"
                      disabled={exportingOnDemand}
                      onClick={async () => {
                        const ds = capturedDatasetRef.current;
                        if (!ds) return;
                        setExportingOnDemand(true);
                        try {
                          const exported = await exportAutomationExcelApi({
                            ...(ds.rawJsonPath
                              ? { raw_json_path: ds.rawJsonPath, run_id: ds.runId }
                              : { records: ds.records }),
                            filename: `${skill.manifest.name}.xlsx`,
                            title: skill.manifest.name,
                            source_channel: 'api',
                            source_url: ds.sourceUrl,
                            pages_fetched: ds.pagesFetched,
                            app_id: tabId,
                          });
                          setArtifact(exported.artifact);
                          toast.open({ content: `已导出 ${exported.artifact.filename}`, variant: 'success' });
                        } catch (err) {
                          toast.open({ content: err instanceof Error ? err.message : '导出失败', variant: 'error' });
                        } finally {
                          setExportingOnDemand(false);
                        }
                      }}
                    >
                      {exportingOnDemand ? '导出中…' : '按需导出 Excel'}
                    </button>
                  ) : null}
                </div>
              </div>
            ) : null}

            {/* Excel Data Artifact Card */}
            {artifact ? (
              <div className="gwb-ai-artifact-card">
                <div className="gwb-ai-artifact-card__head">
                  <span className="gwb-ai-artifact-card__title">
                    <Table2 size={13} />
                    {artifact.filename}
                  </span>
                  <span className="gwb-ai-source-badge gwb-ai-source-badge--api">
                    共 {artifact.summary.total_records} 条
                  </span>
                </div>
                <div className="gwb-ai-plan-actions gwb-ai-plan-actions--wrap">
                  <button
                    type="button"
                    className="gwb-btn-primary gwb-btn-sm"
                    onClick={() => void window.jiuwenDesktop?.openLocalFile?.(artifact.file_path)}
                  >
                    打开 Excel
                  </button>
                  <button
                    type="button"
                    className="gwb-btn-secondary gwb-btn-sm"
                    onClick={async () => {
                      try {
                        const res = await archiveAutomationArtifactToLibraryApi({
                          file_path: artifact.file_path,
                          app_name: appName,
                        });
                        toast.open({ content: `已归档至资料库：${res.item.path}`, variant: 'success' });
                      } catch (err) {
                        toast.open({ content: err instanceof Error ? err.message : '归档失败', variant: 'error' });
                      }
                    }}
                  >
                    <FolderPlus size={12} />
                    存入资料库
                  </button>
                  <button
                    type="button"
                    className="gwb-btn-secondary gwb-btn-sm"
                    onClick={() => handoffArtifactToTaskSpace(artifact, appName)}
                  >
                    <Rocket size={12} />
                    转任务空间生成 PPT / 报告
                  </button>
                </div>
              </div>
            ) : null}

            {/* Unified Optimization Diff & Save Card (Point-to-Teach / Takeover / AI Heal) */}
            {hasOptimizations && !running && teachMode === 'idle' ? (
              <div className="gwb-runner-opt-card">
                <div className="gwb-runner-opt-card__head">
                  <Wrench size={14} />
                  <span>技能已学到新优化 · 可保存回写</span>
                </div>
                <div className="gwb-runner-opt-card__diff">
                  {Object.entries(pendingPatch).map(([sid, loc]) => (
                    <div key={sid} className="gwb-runner-opt-card__line">
                      更新定位：{String(loc.name || loc.aria_label || loc.text || sid)}
                      {loc.container_text ? `（卡片：${String(loc.container_text)}）` : ''}
                    </div>
                  ))}
                  {pendingFlowEdits.map((edit) => (
                    <div key={edit.replaceIndex} className="gwb-runner-opt-card__line">
                      替换第 {edit.replaceIndex + 1} 步「{edit.originalTitle}」→ 新录制 {edit.recordedSteps.length} 个步骤
                    </div>
                  ))}
                </div>

                {saveAsMode ? (
                  <div className="gwb-runner-opt-card__saveas">
                    <input
                      className="gwb-input"
                      value={saveAsName}
                      onChange={(e) => setSaveAsName(e.target.value)}
                      placeholder="输入新技能名称"
                    />
                    <div className="gwb-ai-plan-actions">
                      <button
                        type="button"
                        className="gwb-btn-primary gwb-btn-sm"
                        disabled={savingOptimization || !saveAsName.trim()}
                        onClick={() => void handleSaveAsNewSkill()}
                      >
                        {savingOptimization ? '保存中…' : '确认另存'}
                      </button>
                      <button
                        type="button"
                        className="gwb-btn-secondary gwb-btn-sm"
                        onClick={() => setSaveAsMode(false)}
                      >
                        取消
                      </button>
                    </div>
                  </div>
                ) : (
                  <div className="gwb-ai-plan-actions gwb-ai-plan-actions--wrap">
                    <button
                      type="button"
                      className="gwb-btn-primary gwb-btn-sm"
                      disabled={savingOptimization}
                      onClick={() => void handleSaveToCurrentSkill()}
                    >
                      <Save size={12} />
                      {savingOptimization ? '保存中…' : '保存到当前技能'}
                    </button>
                    <button
                      type="button"
                      className="gwb-btn-secondary gwb-btn-sm"
                      disabled={savingOptimization}
                      onClick={() => setSaveAsMode(true)}
                    >
                      <CopyPlus size={12} />
                      另存为新技能
                    </button>
                    <button
                      type="button"
                      className="gwb-btn-secondary gwb-btn-sm"
                      disabled={savingOptimization}
                      onClick={() => {
                        setPendingPatch({});
                        pendingPatchRef.current = {};
                        setPendingFlowEdits([]);
                      }}
                    >
                      仅本次生效
                    </button>
                  </div>
                )}
              </div>
            ) : backupAvailable ? (
              <div className="gwb-ai-undo-banner">
                <span>已更新技能并备份旧版</span>
                <button type="button" className="gwb-ai-undo-btn" onClick={() => void handleRollback()}>
                  <RotateCcw size={12} />
                  一键回滚
                </button>
              </div>
            ) : null}
          </>
        ) : null}
      </div>

      {/* Sticky Bottom Action Footer */}
      <div className="gwb-runner-view__foot">
        {running ? (
          <button
            type="button"
            className="gwb-btn-secondary gwb-runner-foot-full"
            onClick={stopCurrentRun}
          >
            <Square size={12} />
            停止执行 (Esc)
          </button>
        ) : teachMode === 'picking' ? (
          <button
            type="button"
            className="gwb-btn-secondary gwb-runner-foot-full"
            onClick={() => void cancelPointToTeach()}
          >
            取消点选示教
          </button>
        ) : teachMode === 'takeover' ? (
          <>
            <button
              type="button"
              className="gwb-btn-secondary"
              onClick={() => void cancelManualTakeover()}
            >
              取消
            </button>
            <button
              type="button"
              className="gwb-btn-primary gwb-runner-foot-grow"
              onClick={() => void finishManualTakeover()}
            >
              <Play size={13} />
              接管完成，继续执行
            </button>
          </>
        ) : pendingOutcome !== null ? (
          <button
            type="button"
            className="gwb-btn-secondary gwb-runner-foot-grow"
            data-testid="workbench-runner-confirm-outcome"
            disabled={!skill || pendingOutcome.workflowVersion !== workflowVersion}
            onClick={() => void executeFromIndex(pendingOutcome.index, { manualDoneCurrent: true })}
          >
            {t(pendingOutcome.workflowVersion === workflowVersion
              ? 'workbenchWriteSafety.confirmCompleted' : 'workbenchWriteSafety.reviewOriginalVersion')}
          </button>
        ) : pausedIndex !== null ? (
          <>
            <button
              type="button"
              className="gwb-btn-secondary"
              disabled={loading || !skill}
              onClick={() => void executeFromIndex(0, { resetAll: true })}
            >
              重新开始
            </button>
            <button
              type="button"
              className="gwb-btn-primary gwb-runner-foot-grow"
              disabled={loading || !skill}
              onClick={() => void executeFromIndex(pausedIndex)}
            >
              <Play size={13} />
              从第 {pausedIndex + 1} 步继续
            </button>
          </>
        ) : completed ? (
          <>
            <button
              type="button"
              className="gwb-btn-secondary"
              onClick={() => {
                setSkillRunBanner(tabId, null);
                onBack();
              }}
            >
              返回列表
            </button>
            <button
              type="button"
              className="gwb-btn-primary gwb-runner-foot-grow"
              disabled={loading || !skill}
              onClick={() => void executeFromIndex(0, { resetAll: true })}
            >
              <RotateCcw size={13} />
              再次运行
            </button>
          </>
        ) : (
          <>
            <button
              type="button"
              className="gwb-btn-secondary"
              onClick={() => {
                setSkillRunBanner(tabId, null);
                onBack();
              }}
            >
              返回
            </button>
            <button
              type="button"
              className="gwb-btn-primary gwb-runner-foot-grow"
              disabled={loading || !skill}
              onClick={() => void executeFromIndex(0, { resetAll: true })}
            >
              <Play size={13} />
              开始运行
            </button>
          </>
        )}
      </div>
    </div>
  );
}
