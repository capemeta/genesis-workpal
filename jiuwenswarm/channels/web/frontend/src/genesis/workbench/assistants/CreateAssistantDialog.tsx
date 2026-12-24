/**
 * Lightweight guided creation dialog for a new page-bound or general App Assistant.
 */

import { useEffect, useState } from 'react';
import { Globe, Layers, Sparkles, X } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { buildInitialAssemblyDraft, sanitizeKebabKey } from './assistantUxHelpers';
import type {
  AssistantOrigin,
  AssemblyBody,
  LocalSlotBinding,
  LocalTargetBinding,
  PartsCatalogPayload,
} from './types';

interface CreateAssistantDialogProps {
  open: boolean;
  saving: boolean;
  canDevEnterprise: boolean;
  partsCatalog: PartsCatalogPayload | null;
  onClose: () => void;
  onSubmit: (payload: {
    origin: AssistantOrigin;
    draft_body: AssemblyBody;
    local_target_bindings: LocalTargetBinding[];
    local_slot_bindings: LocalSlotBinding[];
    initial_freeze_note?: string;
  }) => Promise<void>;
}

export function CreateAssistantDialog({
  open,
  saving,
  canDevEnterprise,
  partsCatalog,
  onClose,
  onSubmit,
}: CreateAssistantDialogProps) {
  const { t } = useTranslation();
  const apps = partsCatalog?.apps ?? [];
  const experts = partsCatalog?.experts ?? [];

  const [scope, setScope] = useState<'page_bound' | 'general'>('general');
  const [starterTemplate, setStarterTemplate] = useState<'blank' | 'stats' | 'weekly'>('blank');
  const [origin, setOrigin] = useState<AssistantOrigin>('mine');
  const [nameZh, setNameZh] = useState('');
  const [packageKey, setPackageKey] = useState('');
  const [keyTouched, setKeyTouched] = useState(false);
  const [descriptionZh, setDescriptionZh] = useState('');
  const [selectedAppId, setSelectedAppId] = useState('');
  const [selectedSceneKey, setSelectedSceneKey] = useState('');
  const [selectedExpertId, setSelectedExpertId] = useState('');
  const [formError, setFormError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setFormError(null);
    if (!selectedAppId && apps.length > 0) {
      setSelectedAppId(apps[0].app_instance_id);
      setSelectedSceneKey(apps[0].scenes[0]?.scene_key ?? 'default-page');
    }
    if (!selectedExpertId && experts.length > 0) {
      setSelectedExpertId(experts[0].expert_id);
    }
    const onKeyDown = (evt: KeyboardEvent) => {
      if (evt.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, apps, experts, selectedAppId, selectedExpertId, onClose]);

  if (!open) return null;

  const selectedApp = apps.find((a) => a.app_instance_id === selectedAppId) ?? apps[0] ?? null;
  const selectedExpert = experts.find((e) => e.expert_id === selectedExpertId) ?? experts[0] ?? {
    expert_id: 'default-general',
    kind: 'builtin' as const,
    name: t('workbenchAssistants.defaults.generalExpert'),
    description: '',
    revision_digest: '0'.repeat(64),
    default_egress_zone: 'local' as const,
    skills: [],
  };

  const handleNameChange = (value: string) => {
    setNameZh(value);
    if (!keyTouched) {
      const asciiSlug = sanitizeKebabKey(value, '');
      if (asciiSlug) setPackageKey(asciiSlug);
    }
  };

  const handleSelectStarter = (tpl: 'blank' | 'stats' | 'weekly') => {
    setStarterTemplate(tpl);
    if (tpl === 'stats') {
      if (!descriptionZh.trim()) setDescriptionZh(t('workbenchAssistants.create.tplStatsDesc'));
    } else if (tpl === 'weekly') {
      if (!descriptionZh.trim()) setDescriptionZh(t('workbenchAssistants.create.tplWeeklyDesc'));
    }
  };

  const handleSubmit = async (evt: React.FormEvent) => {
    evt.preventDefault();
    const trimmedName = nameZh.trim();
    const trimmedDesc = descriptionZh.trim();
    const finalKey = sanitizeKebabKey(packageKey || `assistant-${Date.now().toString(36).slice(-5)}`);
    if (!trimmedName) {
      setFormError(t('workbenchAssistants.create.errorNameRequired'));
      return;
    }
    if (trimmedDesc.length < 10) {
      setFormError(t('workbenchAssistants.create.errorDescTooShort'));
      return;
    }
    if (scope === 'page_bound' && !selectedApp) {
      setFormError(t('workbenchAssistants.create.errorAppRequired'));
      return;
    }
    setFormError(null);
    const { draft_body, local_target_bindings } = buildInitialAssemblyDraft({
      packageKey: finalKey,
      nameZh: trimmedName,
      descriptionZh: trimmedDesc,
      scope,
      selectedApp: scope === 'page_bound' ? selectedApp : null,
      selectedSceneKey: selectedSceneKey || selectedApp?.scenes[0]?.scene_key || 'default-page',
      expert: selectedExpert,
    });
    const enrichedBody: AssemblyBody =
      starterTemplate === 'stats'
        ? {
            ...draft_body,
            tasks: [
              {
                task_key: 'verified-summary',
                title: { zh: t('workbenchAssistants.create.tplStatsTaskTitle') },
                entry: { prompt: t('workbenchAssistants.create.tplStatsTaskPrompt') },
                confirm: 'none',
              },
            ],
          }
        : starterTemplate === 'weekly'
          ? {
              ...draft_body,
              tasks: [
                {
                  task_key: 'weekly-brief',
                  title: { zh: t('workbenchAssistants.create.tplWeeklyTaskTitle') },
                  entry: { prompt: t('workbenchAssistants.create.tplWeeklyTaskPrompt') },
                  confirm: 'none',
                },
              ],
            }
          : draft_body;
    try {
      await onSubmit({
        origin: canDevEnterprise ? origin : 'mine',
        draft_body: enrichedBody,
        local_target_bindings,
        local_slot_bindings: [],
      });
      setNameZh('');
      setPackageKey('');
      setKeyTouched(false);
      setDescriptionZh('');
      setStarterTemplate('blank');
      onClose();
    } catch (err) {
      setFormError(err instanceof Error ? err.message : t('workbenchAssistants.create.errorFailed'));
    }
  };

  return (
    <div
      className="aw-modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="aw-create-title"
    >
      <div className="aw-modal">
        <header className="aw-modal__header">
          <div>
            <h2 id="aw-create-title">{t('workbenchAssistants.create.title')}</h2>
            <p className="aw-muted">{t('workbenchAssistants.create.subtitle')}</p>
          </div>
          <button
            type="button"
            className="aw-icon-btn"
            onClick={onClose}
            aria-label={t('common.close')}
          >
            <X size={16} aria-hidden />
          </button>
        </header>

        <form className="aw-modal__body" onSubmit={handleSubmit}>
          <div className="aw-field-group">
            <span className="aw-field-label">{t('workbenchAssistants.create.scopeLabel')}</span>
            <div className="aw-choice-row">
              <button
                type="button"
                className={`aw-choice-card${scope === 'general' ? ' is-selected' : ''}`}
                onClick={() => setScope('general')}
                aria-pressed={scope === 'general'}
              >
                <Sparkles size={16} aria-hidden />
                <div>
                  <strong>{t('workbenchAssistants.scope.general')}</strong>
                  <small>{t('workbenchAssistants.create.scopeGeneralHint')}</small>
                </div>
              </button>
              <button
                type="button"
                className={`aw-choice-card${scope === 'page_bound' ? ' is-selected' : ''}`}
                onClick={() => setScope('page_bound')}
                aria-pressed={scope === 'page_bound'}
                disabled={apps.length === 0}
              >
                <Globe size={16} aria-hidden />
                <div>
                  <strong>{t('workbenchAssistants.scope.pageBound')}</strong>
                  <small>
                    {apps.length === 0
                      ? t('workbenchAssistants.create.noAppsHint')
                      : t('workbenchAssistants.create.scopePageBoundHint')}
                  </small>
                </div>
              </button>
            </div>
          </div>

          {scope === 'page_bound' && selectedApp && (
            <div className="aw-form-grid">
              <label className="aw-field">
                <span>{t('workbenchAssistants.create.appLabel')}</span>
                <select
                  value={selectedApp.app_instance_id}
                  onChange={(e) => {
                    const next = apps.find((a) => a.app_instance_id === e.target.value);
                    setSelectedAppId(e.target.value);
                    setSelectedSceneKey(next?.scenes[0]?.scene_key ?? 'default-page');
                  }}
                >
                  {apps.map((app) => (
                    <option key={app.app_instance_id} value={app.app_instance_id}>
                      {app.name} ({app.app_origin === 'local_own' ? t('workbenchAssistants.origin.localApp') : t('workbenchAssistants.origin.enterpriseApp')})
                    </option>
                  ))}
                </select>
              </label>
              <label className="aw-field">
                <span>{t('workbenchAssistants.create.sceneLabel')}</span>
                <select
                  value={selectedSceneKey}
                  onChange={(e) => setSelectedSceneKey(e.target.value)}
                >
                  {selectedApp.scenes.map((sc) => (
                    <option key={sc.scene_key} value={sc.scene_key}>
                      {sc.name} ({sc.scene_key})
                    </option>
                  ))}
                </select>
              </label>
            </div>
          )}

          <label className="aw-field">
            <span>{t('workbenchAssistants.create.starterLabel')}</span>
            <select
              value={starterTemplate}
              onChange={(e) => handleSelectStarter(e.target.value as 'blank' | 'stats' | 'weekly')}
            >
              <option value="blank">{t('workbenchAssistants.create.starterBlank')}</option>
              <option value="stats">{t('workbenchAssistants.create.starterStats')}</option>
              <option value="weekly">{t('workbenchAssistants.create.starterWeekly')}</option>
            </select>
          </label>

          <div className="aw-form-grid">
            <label className="aw-field">
              <span>{t('workbenchAssistants.create.nameLabel')}</span>
              <input
                type="text"
                maxLength={64}
                placeholder={t('workbenchAssistants.create.namePlaceholder')}
                value={nameZh}
                onChange={(e) => handleNameChange(e.target.value)}
                required
              />
            </label>
            <label className="aw-field">
              <span>{t('workbenchAssistants.create.keyLabel')}</span>
              <input
                type="text"
                maxLength={64}
                placeholder="gov-proof-stats"
                value={packageKey}
                onChange={(e) => {
                  setKeyTouched(true);
                  setPackageKey(e.target.value);
                }}
              />
            </label>
          </div>

          <label className="aw-field">
            <span>{t('workbenchAssistants.create.descLabel')}</span>
            <textarea
              rows={3}
              maxLength={500}
              placeholder={t('workbenchAssistants.create.descPlaceholder')}
              value={descriptionZh}
              onChange={(e) => setDescriptionZh(e.target.value)}
              required
            />
          </label>

          <div className="aw-form-grid">
            <label className="aw-field">
              <span>{t('workbenchAssistants.create.expertLabel')}</span>
              <select
                value={selectedExpert.expert_id}
                onChange={(e) => setSelectedExpertId(e.target.value)}
              >
                {experts.map((exp) => (
                  <option key={exp.expert_id} value={exp.expert_id}>
                    {exp.name} · {t(`workbenchAssistants.modelZone.${exp.default_egress_zone}`)}
                  </option>
                ))}
              </select>
            </label>
            {canDevEnterprise && (
              <label className="aw-field">
                <span>{t('workbenchAssistants.create.originLabel')}</span>
                <select value={origin} onChange={(e) => setOrigin(e.target.value as AssistantOrigin)}>
                  <option value="mine">{t('workbenchAssistants.origin.mine')}</option>
                  <option value="dev">{t('workbenchAssistants.origin.dev')}</option>
                </select>
              </label>
            )}
          </div>

          {formError && (
            <div className="aw-banner aw-banner--danger" role="alert">
              {formError}
            </div>
          )}

          <footer className="aw-modal__footer">
            <button type="button" className="aw-btn aw-btn--secondary" onClick={onClose}>
              {t('common.cancel')}
            </button>
            <button type="submit" className="aw-btn aw-btn--primary" disabled={saving}>
              <Layers size={14} aria-hidden />
              {saving ? t('workbenchAssistants.actions.creating') : t('workbenchAssistants.create.submit')}
            </button>
          </footer>
        </form>
      </div>
    </div>
  );
}
