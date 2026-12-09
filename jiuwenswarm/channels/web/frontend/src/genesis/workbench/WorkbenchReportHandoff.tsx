import { useState } from 'react';
import { useTranslation } from 'react-i18next';

import { toast } from '../../components/ui/Toast/toastStore';
import { dispatchLibraryToChat } from '../library/libraryChatBridge';
import type { WorkbenchGenericArtifact } from './types';
import { prepareWorkbenchReportHandoff, saveWorkbenchReportSkill } from './workbenchApi';

interface WorkbenchReportHandoffProps {
  artifacts: WorkbenchGenericArtifact[];
  hideWorkbench: () => Promise<void>;
}

export function WorkbenchReportHandoff({ artifacts, hideWorkbench }: WorkbenchReportHandoffProps) {
  const { t } = useTranslation();
  const [checked, setChecked] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const reports = artifacts.flatMap(({ filename, report_ref }) => report_ref ? [{ filename, ...report_ref }] : []);
  const rows = [...new Map(reports.map((report) => [`${report.session_id}:${report.dataset_id}:${report.format}`, report]))];
  const selection = rows.filter(([key]) => checked.includes(key));
  const sessionId = selection[0]?.[1].session_id;
  const datasetId = selection[0]?.[1].dataset_id;
  const canSaveSkill = Boolean(datasetId && selection.every(([, report]) => report.dataset_id === datasetId));

  const handoff = async () => {
    if (!sessionId) return;
    setBusy(true);
    try {
      const reportsToSend = selection.map(([, { dataset_id, format }]) => ({ dataset_id, format }));
      const result = await prepareWorkbenchReportHandoff(sessionId, reportsToSend);
      const accepted = dispatchLibraryToChat({
        mode: 'new',
        requireNewDraft: true,
        picks: result.picks,
        initialPrompt: t('workbenchReport.draft', { references: result.dataset_ids.join(', ') }),
      });
      if (!accepted) {
        toast.open({ content: t('workbenchReport.unavailable'), variant: 'warning' });
        return;
      }
      setChecked([]);
      void hideWorkbench().catch(() => {});
      toast.open({ content: t('workbenchReport.checkDraft'), variant: 'info' });
    } catch (error) {
      toast.open({ content: error instanceof Error ? error.message : t('workbenchReport.unavailable'), variant: 'error' });
    } finally {
      setBusy(false);
    }
  };

  const saveSkill = async () => {
    if (!sessionId || !datasetId || !canSaveSkill) return;
    setBusy(true);
    try {
      const { skill } = await saveWorkbenchReportSkill(sessionId, datasetId);
      toast.open({ content: t('workbenchReport.skillSaved', { name: skill.name, id: skill.skill_id }), variant: 'success' });
    } catch (error) {
      toast.open({ content: error instanceof Error ? error.message : t('workbenchReport.skillUnavailable'), variant: 'error' });
    } finally {
      setBusy(false);
    }
  };

  if (!rows.length) return null;

  return (
    <details className="gwb-ai-generic-artifacts" data-testid="workbench-report-handoff">
      <summary>{t('workbenchReport.choose')}</summary>
      {rows.map(([key, report]) => {
        const selected = checked.includes(key);
        return (
          <label key={key} className="gwb-ai-inline-label">
            <input
              type="checkbox"
              data-testid="workbench-report-handoff-file"
              data-variant={`${report.dataset_id}:${report.format}`}
              checked={selected}
              disabled={busy || Boolean(sessionId && sessionId !== report.session_id) || (!selected && selection.length >= 5)}
              onChange={(event) => {
                const next = event.currentTarget.checked;
                setChecked((previous) => next ? [...previous, key] : previous.filter((item) => item !== key));
              }}
            />
            {report.filename} · {report.dataset_id.slice(-8)}
          </label>
        );
      })}
      <button
        type="button"
        className="gwb-btn-secondary gwb-btn-sm"
        data-testid="workbench-report-handoff-open-draft"
        disabled={selection.length === 0 || busy}
        onClick={() => void handoff()}
      >
        {t('workbenchReport.openDraft')}
      </button>
      <button
        type="button"
        className="gwb-btn-secondary gwb-btn-sm"
        data-testid="workbench-report-save-skill"
        disabled={!canSaveSkill || busy}
        onClick={() => void saveSkill()}
      >
        {t('workbenchReport.saveSkill')}
      </button>
    </details>
  );
}
