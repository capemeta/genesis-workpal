/**
 * Assemble Tab: edits basic metadata, expert core + model zone, pinned capabilities,
 * task entries, logical slots + isolated local test mappings, and freezes revisions.
 */

import { useEffect, useState } from 'react';
import {
  AlertTriangle,
  Bot,
  Database,
  ExternalLink,
  Layers,
  ListChecks,
  Lock,
  Plus,
  Save,
  Sparkles,
  Trash2,
  Workflow,
  Wrench,
} from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { dispatchOpenWorkflowsStudio } from '../workbenchBridgeEvents';
import { computeRiskDeltaNotice, sanitizeKebabKey } from './assistantUxHelpers';
import { TrustEgressStrip } from './TrustEgressStrip';
import type {
  AssemblyBody,
  AssistantDetailPayload,
  CapabilityItem,
  DerivedDeclaration,
  LocalSlotBinding,
  LocalTargetBinding,
  PartsCatalogPayload,
  SlotDeclaration,
  TaskEntry,
} from './types';

interface AssistantAssembleTabProps {
  detail: AssistantDetailPayload;
  previousDerived: DerivedDeclaration | null;
  partsCatalog: PartsCatalogPayload | null;
  canEdit: boolean;
  saving: boolean;
  onSaveDraft: (payload: {
    draft_body: AssemblyBody;
    local_target_bindings: LocalTargetBinding[];
    local_slot_bindings: LocalSlotBinding[];
  }) => Promise<unknown>;
  onFreezeRevision: (note: string) => Promise<unknown>;
}

export function AssistantAssembleTab({
  detail,
  previousDerived,
  partsCatalog,
  canEdit,
  saving,
  onSaveDraft,
  onFreezeRevision,
}: AssistantAssembleTabProps) {
  const { t } = useTranslation();
  const [body, setBody] = useState<AssemblyBody>(detail.workspace.draft_body);
  const [slotBindings, setSlotBindings] = useState<LocalSlotBinding[]>(detail.workspace.local_slot_bindings);
  const [dirty, setDirty] = useState(false);
  const [freezeNote, setFreezeNote] = useState('');
  const [addingCapKind, setAddingCapKind] = useState<'builtin_tool' | 'embedded_skill' | 'embedded_flow' | ''>('');
  const [selectedPartId, setSelectedPartId] = useState('');
  const [inlineNotice, setInlineNotice] = useState<string | null>(null);
  const [newTaskMode, setNewTaskMode] = useState<'prompt' | 'flow' | 'skill'>('prompt');
  const [newTaskTitle, setNewTaskTitle] = useState('');
  const [newTaskPrompt, setNewTaskPrompt] = useState('');
  const [newTaskTargetCap, setNewTaskTargetCap] = useState('');
  const [newSlotTitle, setNewSlotTitle] = useState('');
  const [newSlotKind, setNewSlotKind] = useState<'knowledge_base' | 'mcp' | 'file_template'>('knowledge_base');
  const [newSlotRequired, setNewSlotRequired] = useState(false);

  useEffect(() => {
    setBody(detail.workspace.draft_body);
    setSlotBindings(detail.workspace.local_slot_bindings);
    setDirty(false);
    setInlineNotice(null);
  }, [detail.workspace.package_key, detail.workspace.edit_version]);

  const flowCapabilities = body.capabilities.filter((c) => c.kind === 'embedded_flow');
  const skillCapabilities = body.capabilities.filter(
    (c) => c.kind === 'embedded_skill' || c.kind === 'org_skill',
  );

  const experts = partsCatalog?.experts ?? [];
  const tools = partsCatalog?.builtin_tools ?? [];
  const skills = partsCatalog?.skills ?? [];
  const flows = partsCatalog?.flows ?? [];
  const riskDelta = computeRiskDeltaNotice(previousDerived, detail.draft_derived);

  const patchBody = (updater: (prev: AssemblyBody) => AssemblyBody) => {
    setBody((prev) => updater(prev));
    setDirty(true);
  };

  const handleSave = async () => {
    await onSaveDraft({
      draft_body: body,
      local_target_bindings: detail.workspace.local_target_bindings,
      local_slot_bindings: slotBindings,
    });
  };

  const handleFreeze = async () => {
    if (dirty) {
      const saved = await onSaveDraft({
        draft_body: body,
        local_target_bindings: detail.workspace.local_target_bindings,
        local_slot_bindings: slotBindings,
      });
      if (!saved) return;
    }
    await onFreezeRevision(freezeNote.trim() || t('workbenchAssistants.versions.defaultFreezeNote'));
    setFreezeNote('');
  };

  const handleAddCapability = () => {
    if (!addingCapKind || !selectedPartId) return;
    let newItem: CapabilityItem | null = null;
    if (addingCapKind === 'builtin_tool') {
      const tool = tools.find((x) => x.id === selectedPartId);
      if (tool) {
        newItem = { key: sanitizeKebabKey(`tool-${tool.id}`, 'tool-item'), kind: 'builtin_tool', id: tool.id };
      }
    } else if (addingCapKind === 'embedded_skill') {
      const sk = skills.find((x) => x.skill_id === selectedPartId);
      if (sk) {
        newItem = {
          key: sanitizeKebabKey(`skill-${sk.skill_id}`, 'skill-item'),
          kind: 'embedded_skill',
          skill_id: sk.skill_id,
          revision_digest: sk.revision_digest,
        };
      }
    } else if (addingCapKind === 'embedded_flow') {
      const fl = flows.find((x) => `${x.flow_ref.task_id}@r${x.flow_ref.revision}` === selectedPartId);
      if (fl) {
        newItem = {
          key: sanitizeKebabKey(`flow-${fl.flow_ref.task_id}`, 'flow-item'),
          kind: 'embedded_flow',
          flow_ref: fl.flow_ref,
          uses: fl.uses.length > 0 ? fl.uses : ['page.api_read'],
        };
      }
    }
    if (!newItem) return;
    const itemToAdd = newItem;
    if (body.capabilities.some((c) => c.key === itemToAdd.key)) {
      setInlineNotice(t('workbenchAssistants.assemble.duplicateCapabilityNotice', { key: itemToAdd.key }));
      return;
    }
    setInlineNotice(null);
    patchBody((prev) => ({ ...prev, capabilities: [...prev.capabilities, itemToAdd] }));
    setAddingCapKind('');
    setSelectedPartId('');
  };

  const handleRemoveCapability = (capKey: string) => {
    const referencingTasks = body.tasks.filter(
      (task) => ('flow' in task.entry && task.entry.flow === capKey) || ('skill' in task.entry && task.entry.skill === capKey),
    );
    if (referencingTasks.length > 0) {
      setInlineNotice(
        t('workbenchAssistants.assemble.capabilityInUseNotice', {
          key: capKey,
          tasks: referencingTasks.map((item) => item.title.zh).join('、'),
        }),
      );
      return;
    }
    setInlineNotice(null);
    patchBody((prev) => ({
      ...prev,
      capabilities: prev.capabilities.filter((c) => c.key !== capKey),
    }));
  };

  const handleAddTask = () => {
    const title = newTaskTitle.trim();
    if (!title) return;
    const taskKey = sanitizeKebabKey(`task-${Date.now().toString(36).slice(-4)}`);
    let entry: TaskEntry | null = null;
    if (newTaskMode === 'prompt') {
      const prompt = newTaskPrompt.trim();
      if (!prompt) return;
      entry = { task_key: taskKey, title: { zh: title }, entry: { prompt }, confirm: 'none' };
    } else if (newTaskMode === 'flow') {
      if (!newTaskTargetCap) return;
      entry = {
        task_key: taskKey,
        title: { zh: title },
        entry: { flow: newTaskTargetCap, mapping_revision: 1 },
        confirm: 'required',
      };
    } else if (newTaskMode === 'skill') {
      if (!newTaskTargetCap) return;
      entry = { task_key: taskKey, title: { zh: title }, entry: { skill: newTaskTargetCap }, confirm: 'none' };
    }
    if (!entry) return;
    const taskToAdd = entry;
    setInlineNotice(null);
    patchBody((prev) => ({ ...prev, tasks: [...prev.tasks, taskToAdd] }));
    setNewTaskTitle('');
    setNewTaskPrompt('');
    setNewTaskTargetCap('');
  };

  const handleRemoveTask = (taskKey: string) => {
    if (body.tasks.length <= 1) return;
    patchBody((prev) => ({ ...prev, tasks: prev.tasks.filter((item) => item.task_key !== taskKey) }));
  };

  const handleAddSlot = () => {
    const title = newSlotTitle.trim();
    if (!title) return;
    const slotKey = sanitizeKebabKey(`slot-${Date.now().toString(36).slice(-4)}`);
    const decl: SlotDeclaration = {
      slot: slotKey,
      kind: newSlotKind,
      title: { zh: title },
      required: newSlotRequired,
    };
    patchBody((prev) => ({ ...prev, slots: [...prev.slots, decl] }));
    setNewSlotTitle('');
    setNewSlotRequired(false);
  };

  const handleRemoveSlot = (slotKey: string) => {
    patchBody((prev) => ({
      ...prev,
      slots: prev.slots.filter((s) => s.slot !== slotKey),
      capabilities: prev.capabilities.filter((c) => !(c.kind === 'mcp_tool' && c.slot === slotKey)),
    }));
    setSlotBindings((prev) => prev.filter((b) => b.slot !== slotKey));
  };

  const handleBindSlotResource = (slot: SlotDeclaration, resourceId: string) => {
    setDirty(true);
    setSlotBindings((prev) => {
      const rest = prev.filter((b) => b.slot !== slot.slot);
      if (!resourceId.trim()) return rest;
      return [...rest, { slot: slot.slot, kind: slot.kind, resource_id: resourceId.trim(), display_name: resourceId.trim() }];
    });
  };

  return (
    <div className="aw-stack">
      {!canEdit && (
        <div className="aw-banner aw-banner--warn" role="status">
          <Lock size={15} aria-hidden />
          <span>{t('workbenchAssistants.assemble.readonlyBanner')}</span>
        </div>
      )}

      {(riskDelta.ceilingIncreased || riskDelta.newEgressTags.length > 0) && (
        <div className="aw-banner aw-banner--warn" role="status">
          <AlertTriangle size={15} aria-hidden />
          <span>{t('workbenchAssistants.assemble.riskElevatedBanner')}</span>
        </div>
      )}

      {inlineNotice && (
        <div className="aw-banner aw-banner--warn" role="status">
          <AlertTriangle size={15} aria-hidden />
          <span>{inlineNotice}</span>
        </div>
      )}

      <TrustEgressStrip derived={detail.draft_derived} />

      {/* Basic metadata */}
      <section className={`aw-card${!canEdit ? ' aw-card--readonly' : ''}`}>
        <header className="aw-card__head">
          <h3>{t('workbenchAssistants.assemble.basicInfo')}</h3>
          <span className="aw-pill aw-pill--neutral">
            {body.scope === 'general'
              ? t('workbenchAssistants.scope.general')
              : t('workbenchAssistants.scope.pageBound')}
          </span>
        </header>
        {canEdit ? (
          <>
            <div className="aw-form-grid">
              <label className="aw-field">
                <span>{t('workbenchAssistants.assemble.nameLabel')}</span>
                <input
                  type="text"
                  maxLength={64}
                  value={body.name.zh}
                  onChange={(e) => patchBody((prev) => ({ ...prev, name: { ...prev.name, zh: e.target.value } }))}
                />
              </label>
              <label className="aw-field">
                <span>{t('workbenchAssistants.assemble.packageKeyLabel')}</span>
                <input type="text" value={body.package_key} disabled />
              </label>
            </div>
            <label className="aw-field">
              <span>{t('workbenchAssistants.assemble.descLabel')}</span>
              <textarea
                rows={2}
                maxLength={500}
                value={body.description.zh}
                onChange={(e) =>
                  patchBody((prev) => ({ ...prev, description: { ...prev.description, zh: e.target.value } }))
                }
              />
            </label>
          </>
        ) : (
          <dl className="aw-spec-list">
            <div>
              <dt>{t('workbenchAssistants.assemble.nameLabel')}</dt>
              <dd>{body.name.zh}</dd>
            </div>
            <div>
              <dt>{t('workbenchAssistants.assemble.packageKeyLabel')}</dt>
              <dd className="aw-mono">{body.package_key}</dd>
            </div>
            <div>
              <dt>{t('workbenchAssistants.assemble.descLabel')}</dt>
              <dd>{body.description.zh}</dd>
            </div>
          </dl>
        )}
      </section>

      {/* Expert core & model egress policy */}
      <section className={`aw-card${!canEdit ? ' aw-card--readonly' : ''}`}>
        <header className="aw-card__head">
          <h3>
            <Bot size={16} aria-hidden />
            {t('workbenchAssistants.assemble.expertCore')}
          </h3>
        </header>
        <div className="aw-form-grid">
          <label className="aw-field">
            <span>{t('workbenchAssistants.assemble.expertSelect')}</span>
            <select
              disabled={!canEdit}
              value={body.expert.expert_id}
              onChange={(e) => {
                const exp = experts.find((x) => x.expert_id === e.target.value);
                if (!exp) return;
                patchBody((prev) => ({
                  ...prev,
                  expert: {
                    ...prev.expert,
                    kind: exp.kind,
                    expert_id: exp.expert_id,
                    revision_digest: exp.revision_digest,
                  },
                }));
              }}
            >
              {experts.map((exp) => (
                <option key={exp.expert_id} value={exp.expert_id}>
                  {exp.name}
                </option>
              ))}
              {!experts.some((x) => x.expert_id === body.expert.expert_id) && (
                <option value={body.expert.expert_id}>{body.expert.expert_id}</option>
              )}
            </select>
          </label>
          <label className="aw-field">
            <span>{t('workbenchAssistants.assemble.modelZoneLabel')}</span>
            <select
              disabled={!canEdit}
              value={body.expert.model_policy.max_egress_zone}
              onChange={(e) =>
                patchBody((prev) => ({
                  ...prev,
                  expert: {
                    ...prev.expert,
                    model_policy: {
                      ...prev.expert.model_policy,
                      max_egress_zone: e.target.value as 'local' | 'intranet' | 'external',
                    },
                  },
                }))
              }
            >
              <option value="local">{t('workbenchAssistants.modelZone.local')}</option>
              <option value="intranet">{t('workbenchAssistants.modelZone.intranet')}</option>
              <option value="external">{t('workbenchAssistants.modelZone.external')}</option>
            </select>
          </label>
        </div>
      </section>

      {/* Capabilities */}
      <section className={`aw-card${!canEdit ? ' aw-card--readonly' : ''}`}>
        <header className="aw-card__head">
          <h3>
            <Layers size={16} aria-hidden />
            {t('workbenchAssistants.assemble.capabilities')}
          </h3>
          <div className="aw-row-actions">
            <span className="aw-pill aw-pill--neutral">{t('workbenchAssistants.assemble.pinnedRefTag')}</span>
            <button
              type="button"
              className="aw-btn aw-btn--secondary aw-btn--sm"
              onClick={() => {
                const firstBinding = detail.workspace.local_target_bindings[0];
                const matchedApp = firstBinding
                  ? (partsCatalog?.apps ?? []).find((a) => a.app_instance_id === firstBinding.app_instance_id)
                  : undefined;
                dispatchOpenWorkflowsStudio({ appId: matchedApp?.app_id });
              }}
            >
              <Workflow size={13} aria-hidden />
              {t('workbenchAssistants.assemble.openFlowStudioBtn')}
            </button>
          </div>
        </header>

        <ul className="aw-item-list">
          {body.capabilities.map((cap) => (
            <li key={cap.key} className="aw-item-row">
              <span className="aw-item-icon">
                {cap.kind === 'embedded_flow' ? (
                  <Workflow size={15} aria-hidden />
                ) : cap.kind === 'builtin_tool' ? (
                  <Wrench size={15} aria-hidden />
                ) : (
                  <Sparkles size={15} aria-hidden />
                )}
              </span>
              <div className="aw-item-row__main">
                <strong>{cap.key}</strong>
                <small>
                  {t(`workbenchAssistants.capKind.${cap.kind}`)}
                  {cap.kind === 'builtin_tool' && ` · ${cap.id}`}
                  {cap.kind === 'embedded_skill' && ` · ${cap.skill_id}`}
                  {cap.kind === 'embedded_flow' && ` · ${cap.flow_ref.task_id}@r${cap.flow_ref.revision}`}
                  {cap.kind === 'mcp_tool' && ` · ${cap.slot}/${cap.tool}`}
                </small>
              </div>
              <div className="aw-row-actions">
                {cap.kind === 'embedded_flow' && (
                  <button
                    type="button"
                    className="aw-btn aw-btn--ghost aw-btn--sm"
                    onClick={() => {
                      const firstBinding = detail.workspace.local_target_bindings[0];
                      const matchedApp = firstBinding
                        ? (partsCatalog?.apps ?? []).find((a) => a.app_instance_id === firstBinding.app_instance_id)
                        : undefined;
                      dispatchOpenWorkflowsStudio({
                        appId: matchedApp?.app_id,
                        taskId: cap.flow_ref.task_id,
                      });
                    }}
                  >
                    <ExternalLink size={12} aria-hidden />
                    {t('workbenchAssistants.assemble.editFlowBtn')}
                  </button>
                )}
                {canEdit && (
                  <button
                    type="button"
                    className="aw-icon-btn"
                    onClick={() => handleRemoveCapability(cap.key)}
                    aria-label={t('workbenchAssistants.actions.removeItem', { name: cap.key })}
                  >
                    <Trash2 size={14} aria-hidden />
                  </button>
                )}
              </div>
            </li>
          ))}
        </ul>

        {canEdit && (
          <div className="aw-inline-adder">
            <select
              aria-label={t('workbenchAssistants.assemble.addCapType')}
              value={addingCapKind}
              onChange={(e) => {
                setAddingCapKind(e.target.value as 'builtin_tool' | 'embedded_skill' | 'embedded_flow' | '');
                setSelectedPartId('');
              }}
            >
              <option value="">{t('workbenchAssistants.assemble.selectCapKind')}</option>
              <option value="builtin_tool">{t('workbenchAssistants.capKind.builtin_tool')}</option>
              <option value="embedded_skill">{t('workbenchAssistants.capKind.embedded_skill')}</option>
              <option value="embedded_flow">{t('workbenchAssistants.capKind.embedded_flow')}</option>
            </select>

            {addingCapKind && (
              <select
                aria-label={t('workbenchAssistants.assemble.selectCapPart')}
                value={selectedPartId}
                onChange={(e) => setSelectedPartId(e.target.value)}
              >
                <option value="">{t('workbenchAssistants.assemble.chooseItem')}</option>
                {addingCapKind === 'builtin_tool' &&
                  tools.map((tool) => (
                    <option key={tool.id} value={tool.id}>
                      {tool.id} ({tool.capability_id})
                    </option>
                  ))}
                {addingCapKind === 'embedded_skill' &&
                  skills.map((sk) => (
                    <option key={sk.skill_id} value={sk.skill_id}>
                      {sk.name}
                    </option>
                  ))}
                {addingCapKind === 'embedded_flow' &&
                  flows.map((fl) => {
                    const id = `${fl.flow_ref.task_id}@r${fl.flow_ref.revision}`;
                    return (
                      <option key={id} value={id}>
                        {fl.name} ({id})
                      </option>
                    );
                  })}
              </select>
            )}

            <button
              type="button"
              className="aw-btn aw-btn--secondary"
              disabled={!addingCapKind || !selectedPartId}
              onClick={handleAddCapability}
            >
              <Plus size={14} aria-hidden />
              {t('workbenchAssistants.actions.add')}
            </button>
          </div>
        )}
      </section>

      {/* Task entries */}
      <section className={`aw-card${!canEdit ? ' aw-card--readonly' : ''}`}>
        <header className="aw-card__head">
          <h3>
            <ListChecks size={16} aria-hidden />
            {t('workbenchAssistants.assemble.tasks')}
          </h3>
        </header>
        <ul className="aw-item-list">
          {body.tasks.map((task) => (
            <li key={task.task_key} className="aw-item-row">
              <div className="aw-item-row__main">
                <strong>{task.title.zh}</strong>
                <small>
                  {task.task_key} ·{' '}
                  {'flow' in task.entry
                    ? t('workbenchAssistants.taskEntry.flow', { ref: task.entry.flow })
                    : 'skill' in task.entry
                      ? t('workbenchAssistants.taskEntry.skill', { ref: task.entry.skill })
                      : t('workbenchAssistants.taskEntry.prompt')}
                </small>
              </div>
              {canEdit && body.tasks.length > 1 && (
                <button
                  type="button"
                  className="aw-icon-btn"
                  onClick={() => handleRemoveTask(task.task_key)}
                  aria-label={t('workbenchAssistants.actions.removeItem', { name: task.title.zh })}
                >
                  <Trash2 size={14} aria-hidden />
                </button>
              )}
            </li>
          ))}
        </ul>

        {canEdit && (
          <div className="aw-inline-adder">
            <select
              aria-label={t('workbenchAssistants.assemble.taskEntryMode')}
              value={newTaskMode}
              onChange={(e) => {
                setNewTaskMode(e.target.value as 'prompt' | 'flow' | 'skill');
                setNewTaskTargetCap('');
              }}
            >
              <option value="prompt">{t('workbenchAssistants.assemble.taskModePrompt')}</option>
              <option value="flow" disabled={flowCapabilities.length === 0}>
                {t('workbenchAssistants.assemble.taskModeFlow')}
              </option>
              <option value="skill" disabled={skillCapabilities.length === 0}>
                {t('workbenchAssistants.assemble.taskModeSkill')}
              </option>
            </select>
            <input
              type="text"
              maxLength={40}
              placeholder={t('workbenchAssistants.assemble.newTaskTitlePlaceholder')}
              value={newTaskTitle}
              onChange={(e) => setNewTaskTitle(e.target.value)}
            />
            {newTaskMode === 'prompt' ? (
              <input
                type="text"
                maxLength={300}
                placeholder={t('workbenchAssistants.assemble.newTaskPromptPlaceholder')}
                value={newTaskPrompt}
                onChange={(e) => setNewTaskPrompt(e.target.value)}
              />
            ) : (
              <select
                aria-label={t('workbenchAssistants.assemble.taskTargetCapability')}
                value={newTaskTargetCap}
                onChange={(e) => setNewTaskTargetCap(e.target.value)}
              >
                <option value="">{t('workbenchAssistants.assemble.chooseItem')}</option>
                {(newTaskMode === 'flow' ? flowCapabilities : skillCapabilities).map((cap) => (
                  <option key={cap.key} value={cap.key}>
                    {cap.key}
                  </option>
                ))}
              </select>
            )}
            <button
              type="button"
              className="aw-btn aw-btn--secondary"
              disabled={
                !newTaskTitle.trim()
                || (newTaskMode === 'prompt' ? !newTaskPrompt.trim() : !newTaskTargetCap)
              }
              onClick={handleAddTask}
            >
              <Plus size={14} aria-hidden />
              {t('workbenchAssistants.actions.addTask')}
            </button>
          </div>
        )}
      </section>

      {/* Resource Slots + isolated local test bindings */}
      <section className={`aw-card${!canEdit ? ' aw-card--readonly' : ''}`}>
        <header className="aw-card__head">
          <h3>
            <Database size={16} aria-hidden />
            {t('workbenchAssistants.assemble.slots')}
          </h3>
          <span className="aw-pill aw-pill--neutral">{t('workbenchAssistants.assemble.localOnlyMapping')}</span>
        </header>
        <p className="aw-muted">{t('workbenchAssistants.assemble.slotsHint')}</p>

        {body.slots.length > 0 && (
          <ul className="aw-item-list">
            {body.slots.map((slot) => {
              const bound = slotBindings.find((b) => b.slot === slot.slot);
              return (
                <li key={slot.slot} className="aw-item-row aw-item-row--wrap">
                  <div className="aw-item-row__main">
                    <strong>
                      {slot.title.zh}{' '}
                      {slot.required && (
                        <span className="aw-pill aw-pill--warn">{t('workbenchAssistants.assemble.required')}</span>
                      )}
                    </strong>
                    <small>
                      {slot.slot} · {t(`workbenchAssistants.slotKind.${slot.kind}`)}
                    </small>
                  </div>
                  <input
                    type="text"
                    className="aw-slot-input"
                    disabled={!canEdit}
                    placeholder={t('workbenchAssistants.assemble.localResourcePlaceholder')}
                    value={bound?.resource_id ?? ''}
                    onChange={(e) => handleBindSlotResource(slot, e.target.value)}
                    aria-label={t('workbenchAssistants.assemble.localResourceAria', { name: slot.title.zh })}
                  />
                  {canEdit && (
                    <button
                      type="button"
                      className="aw-icon-btn"
                      onClick={() => handleRemoveSlot(slot.slot)}
                      aria-label={t('workbenchAssistants.actions.removeItem', { name: slot.title.zh })}
                    >
                      <Trash2 size={14} aria-hidden />
                    </button>
                  )}
                </li>
              );
            })}
          </ul>
        )}

        {canEdit && (
          <div className="aw-inline-adder">
            <input
              type="text"
              maxLength={64}
              placeholder={t('workbenchAssistants.assemble.newSlotTitlePlaceholder')}
              value={newSlotTitle}
              onChange={(e) => setNewSlotTitle(e.target.value)}
            />
            <select
              value={newSlotKind}
              onChange={(e) => setNewSlotKind(e.target.value as 'knowledge_base' | 'mcp' | 'file_template')}
            >
              <option value="knowledge_base">{t('workbenchAssistants.slotKind.knowledge_base')}</option>
              <option value="mcp">{t('workbenchAssistants.slotKind.mcp')}</option>
              <option value="file_template">{t('workbenchAssistants.slotKind.file_template')}</option>
            </select>
            <label className="aw-checkbox">
              <input
                type="checkbox"
                checked={newSlotRequired}
                onChange={(e) => setNewSlotRequired(e.target.checked)}
              />
              <span>{t('workbenchAssistants.assemble.required')}</span>
            </label>
            <button
              type="button"
              className="aw-btn aw-btn--secondary"
              disabled={!newSlotTitle.trim()}
              onClick={handleAddSlot}
            >
              <Plus size={14} aria-hidden />
              {t('workbenchAssistants.actions.addSlot')}
            </button>
          </div>
        )}
      </section>

      {/* Sticky save & freeze action bar */}
      {canEdit && (
        <div className="aw-action-bar">
          <input
            type="text"
            className="aw-action-bar__note"
            maxLength={200}
            placeholder={t('workbenchAssistants.assemble.freezeNotePlaceholder')}
            value={freezeNote}
            onChange={(e) => setFreezeNote(e.target.value)}
          />
          <div className="aw-action-bar__buttons">
            <button
              type="button"
              className="aw-btn aw-btn--secondary"
              disabled={!dirty || saving}
              onClick={handleSave}
            >
              <Save size={14} aria-hidden />
              {t('workbenchAssistants.actions.saveDraft')}
            </button>
            <button
              type="button"
              className="aw-btn aw-btn--primary"
              disabled={saving}
              onClick={handleFreeze}
            >
              <Lock size={14} aria-hidden />
              {t('workbenchAssistants.actions.freezeRevision')}
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
