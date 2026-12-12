/**
 * Optional Workbench context banner & binding section injected into Capability Hub's
 * AgentEditor when creating or editing a Workbench-linked expert.
 */

import { useEffect, useMemo, useState } from 'react';
import { ChevronDown, ChevronUp, Eye, Globe, ShieldCheck, Sparkles, Zap } from 'lucide-react';
import type { AgentDraft } from '../../features/agentManagement';
import { useWorkbenchStore } from './useWorkbenchStore';
import { extractOriginSafe, type WorkbenchExpertLaunchRequest } from './workbenchExpertBridge';

interface WorkbenchEditorNoticeProps {
  ctx: WorkbenchExpertLaunchRequest;
  mode: 'create' | 'edit';
}

export function WorkbenchEditorNotice({ ctx, mode }: WorkbenchEditorNoticeProps) {
  const appName = ctx.app?.name || '当前业务系统';
  return (
    <div className="mb-5 flex items-start gap-2.5 rounded-xl border border-[#dbeafe] bg-[#f8fbff] px-3.5 py-3 text-[12.5px] leading-[1.6] text-[#1e3a8a]">
      <Sparkles size={15} className="mt-0.5 shrink-0 text-[#2563eb]" />
      <div className="min-w-0">
        <div className="font-semibold text-[#1e40af]">
          {mode === 'edit'
            ? `正在编辑应用中心专家 · 保存后自动返回「${appName}」`
            : `正在为「${appName}」打造专属专家 · 保存后自动返回应用中心并启用`}
        </div>
        <div className="mt-0.5 text-[12px] text-[#475569]">
          {mode === 'create'
            ? '已默认预装应用中心浏览器协同自动化及本系统已沉淀技能（可在下方技能区自由增删，并补充 MCP 连接器与快捷指令）。'
            : '修改将同步生效于应用中心与能力中心；点击「取消」或「返回」将直接回到原应用中心标签页。'}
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
  onChange,
  launchCtx,
  bindAsDefault,
  onBindAsDefaultChange,
}: WorkbenchBindingSectionProps) {
  const orgApps = useWorkbenchStore((s) => s.orgApps);
  const personalApps = useWorkbenchStore((s) => s.personalApps);
  const initialized = useWorkbenchStore((s) => s.initialized);
  const loading = useWorkbenchStore((s) => s.loading);
  const loadCatalog = useWorkbenchStore((s) => s.loadCatalog);
  const [open, setOpen] = useState(Boolean(launchCtx));

  useEffect(() => {
    if (!initialized && !loading) {
      void loadCatalog(true);
    }
  }, [initialized, loadCatalog, loading]);

  const allApps = useMemo(() => {
    const merged = [...orgApps, ...personalApps];
    const seen = new Set<string>();
    return merged.filter((item) => {
      if (seen.has(item.app_id)) return false;
      seen.add(item.app_id);
      return true;
    });
  }, [orgApps, personalApps]);

  const wb = draft.workbenchAutomation ?? {
    boundAppIds: launchCtx?.app ? [launchCtx.app.app_id] : [],
    allowedOrigins: [],
    defaultExecMode: 'guided_auto' as const,
  };

  const updateWb = (
    patch: Partial<{
      boundAppIds: string[];
      allowedOrigins: string[];
      defaultExecMode: 'read_only' | 'guided_auto';
    }>,
  ) => {
    onChange({
      ...draft,
      workbenchAutomation: {
        boundAppIds: patch.boundAppIds ?? wb.boundAppIds,
        allowedOrigins: patch.allowedOrigins ?? wb.allowedOrigins,
        defaultExecMode: patch.defaultExecMode ?? wb.defaultExecMode ?? 'guided_auto',
        ...(wb.templateLibraryPath ? { templateLibraryPath: wb.templateLibraryPath } : {}),
      },
    });
  };

  const toggleBoundApp = (appId: string) => {
    const nextIds = wb.boundAppIds.includes(appId)
      ? wb.boundAppIds.filter((id) => id !== appId)
      : [...wb.boundAppIds, appId];

    // Derive allowedOrigins cleanly from selected apps + current launch URL if bound.
    const origins: string[] = [];
    for (const id of nextIds) {
      const matched = allApps.find((item) => item.app_id === id);
      const ori = matched ? extractOriginSafe(matched.url) : '';
      if (ori && !origins.includes(ori)) origins.push(ori);
    }
    if (launchCtx?.app && nextIds.includes(launchCtx.app.app_id)) {
      const tabOri = extractOriginSafe(launchCtx.currentTabUrl);
      if (tabOri && !origins.includes(tabOri)) origins.push(tabOri);
    }

    updateWb({
      boundAppIds: nextIds,
      allowedOrigins: origins,
    });
  };

  const execMode = wb.defaultExecMode === 'read_only' ? 'read_only' : 'guided_auto';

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
            {open ? <ChevronUp size={16} /> : <ChevronDown size={16} />}
          </button>
          <h2 className="text-[14px] font-semibold leading-[22px] text-text">
            应用中心协同绑定（可选）
          </h2>
        </div>
        <span className="inline-flex items-center gap-1 rounded-full bg-[#f1f5f9] px-2.5 py-0.5 text-[11px] font-medium text-[#475569]">
          <ShieldCheck size={12} />
          {execMode === 'read_only' ? '默认只读护栏' : '默认协同护栏'}
        </span>
      </div>

      {open ? (
        <div className="rounded-xl border border-[#e2e8f0] bg-[#fbfcfe] p-4 space-y-4">
          <div>
            <div className="mb-1.5 text-[13px] font-medium text-text">应用中心默认安全护栏</div>
            <div className="grid grid-cols-2 gap-2">
              <button
                type="button"
                className={`flex items-center justify-center gap-1.5 rounded-lg border px-3 py-2 text-[12.5px] font-medium transition ${
                  execMode === 'guided_auto'
                    ? 'border-[#3b82f6] bg-[#eff6ff] text-[#1d4ed8]'
                    : 'border-[#e2e8f0] bg-white text-[#475569] hover:border-[#cbd5e1]'
                }`}
                onClick={() => updateWb({ defaultExecMode: 'guided_auto' })}
              >
                <Zap size={13} />
                协同操作（高危强拦 · 推荐）
              </button>
              <button
                type="button"
                className={`flex items-center justify-center gap-1.5 rounded-lg border px-3 py-2 text-[12.5px] font-medium transition ${
                  execMode === 'read_only'
                    ? 'border-[#3b82f6] bg-[#eff6ff] text-[#1d4ed8]'
                    : 'border-[#e2e8f0] bg-white text-[#475569] hover:border-[#cbd5e1]'
                }`}
                onClick={() => updateWb({ defaultExecMode: 'read_only' })}
              >
                <Eye size={13} />
                仅查看（物理禁写）
              </button>
            </div>
          </div>

          {allApps.length > 0 ? (
            <div>
              <div className="mb-1.5 text-[13px] font-medium text-text">
                关联业务系统（自动推导允许域名白名单）
              </div>
              <div className="flex flex-wrap gap-1.5">
                {allApps.map((item) => {
                  const selected = wb.boundAppIds.includes(item.app_id);
                  return (
                    <button
                      key={item.app_id}
                      type="button"
                      className={`inline-flex items-center gap-1 rounded-full border px-2.5 py-1 text-[12px] font-medium transition ${
                        selected
                          ? 'border-[#3b82f6] bg-[#eff6ff] text-[#1d4ed8]'
                          : 'border-[#e2e8f0] bg-white text-[#475569] hover:border-[#cbd5e1]'
                      }`}
                      onClick={() => toggleBoundApp(item.app_id)}
                    >
                      <Globe size={11} />
                      {item.name}
                    </button>
                  );
                })}
              </div>
              {wb.allowedOrigins.length > 0 ? (
                <div className="mt-2 text-[11.5px] text-text-muted">
                  已锁定安全域：{wb.allowedOrigins.join('、')}
                </div>
              ) : null}
            </div>
          ) : null}

          {launchCtx?.app ? (
            <label className="flex cursor-pointer items-center gap-2 text-[12.5px] text-[#334155]">
              <input
                type="checkbox"
                className="h-3.5 w-3.5 rounded border-[#cbd5e1] accent-[#2563eb]"
                checked={bindAsDefault}
                onChange={(e) => onBindAsDefaultChange(e.target.checked)}
              />
              <span>保存后立即设为「{launchCtx.app.name}」的默认绑定助手</span>
            </label>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
