import { useEffect, useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { UnifiedModelSelect, type UnifiedModelExtraOption } from '../../../../genesis/models/UnifiedModelSelect';
import { useGenesisModelsStore } from '../../../../genesis/models/useGenesisModelsStore';
import { useSessionStore } from '../../../../stores/sessionStore';
import { SettingRow } from '../../components';
import type { SettingItemDefinition, SettingsCustomItemProps } from '../../registry/types';
import { multimodalProviderLabel, type MultimodalCapability } from '../../services/multimodalSettings';
import { useMultimodalSettings } from '../../services/useMultimodalSettings';
import { useSettingsServices } from '../../services/SettingsServicesProvider';
import { useSettingsSource } from '../../services/SettingsSourceProvider';
import { MultimodalModelDialog } from '../models/MultimodalModelDialog';
import { MultimodalSettingsFeedback } from '../models/MultimodalSettingsFeedback';

function configurationFor(tool: MultimodalCapability, { enableToolOnSave = false } = {}) {
  return function ConfigureModel({ onClose }: { onClose: () => void }) {
    const { snapshot } = useMultimodalSettings();
    return snapshot ? (
      <MultimodalModelDialog defaultCapability={tool} enableToolOnSave={enableToolOnSave} onClose={onClose} />
    ) : null;
  };
}

function createToolModelPicker(tool: MultimodalCapability) {
  return function MultimodalToolModelPicker({ disabled, onEditingChange }: SettingsCustomItemProps) {
    const { t } = useTranslation();
    const { isConnected } = useSettingsServices();
    const { snapshot } = useMultimodalSettings();
    const source = useSettingsSource();
    const availableModels = useSessionStore((state) => state.availableModels);
    const genesisCatalogModels = useGenesisModelsStore((state) => state.models);
    const [configuring, setConfiguring] = useState(false);

    useEffect(() => {
      onEditingChange?.(configuring);
      return () => onEditingChange?.(false);
    }, [configuring, onEditingChange]);

    const title = t(`settingsPanel.fields.${tool}_model_id.title`);
    const description = t(`settingsPanel.fields.${tool}_model_id.description`);
    const toolSaving = source.savingKeys.has(`${tool}_model_id`);

    const knownSourceIds = useMemo(() => {
      const ids = new Set<string>();
      for (const item of availableModels) {
        if (item.model_id) ids.add(item.model_id);
      }
      for (const gm of genesisCatalogModels) {
        ids.add(`genesis_${gm.id}`);
      }
      return ids;
    }, [availableModels, genesisCatalogModels]);

    const boundModelId = snapshot?.tools[tool].model_id ?? '';
    const extraOptions = useMemo<UnifiedModelExtraOption[]>(() => {
      if (!snapshot) return [];
      const items: UnifiedModelExtraOption[] = snapshot.models
        .filter((model) => !model.auto_managed && model.capabilities.includes(tool))
        .map((model) => ({
          id: model.model_id,
          label: model.display_name,
          subtitle: [multimodalProviderLabel(model), model.model_name].filter(Boolean).join(' · '),
          title: [model.model_name, model.api_base, model.model_id].filter(Boolean).join('\n'),
          badge: t('settingsPanel.multimodal.tab'),
          isDedicated: true,
        }));
      // Preserve a human-readable fallback option if an auto-managed bound source model went offline.
      if (boundModelId) {
        const boundEntry = snapshot.models.find((m) => m.model_id === boundModelId);
        if (boundEntry?.auto_managed && boundEntry.source_model_id && !knownSourceIds.has(boundEntry.source_model_id)) {
          items.push({
            id: boundEntry.model_id,
            label: boundEntry.display_name,
            subtitle: t('genesis.models.sourceUnavailableHint'),
            isDedicated: true,
          });
        }
      }
      return items;
    }, [boundModelId, knownSourceIds, snapshot, t]);

    const selectedValue = useMemo(() => {
      if (!boundModelId || !snapshot) return '';
      const boundEntry = snapshot.models.find((m) => m.model_id === boundModelId);
      if (boundEntry?.auto_managed && boundEntry.source_model_id && knownSourceIds.has(boundEntry.source_model_id)) {
        return boundEntry.source_model_id;
      }
      if (boundEntry?.source_model_id && !extraOptions.some((o) => o.id === boundEntry.model_id) && knownSourceIds.has(boundEntry.source_model_id)) {
        return boundEntry.source_model_id;
      }
      return boundModelId;
    }, [boundModelId, extraOptions, knownSourceIds, snapshot]);

    const handleSelect = (pickedId: string, _model: unknown, extra?: UnifiedModelExtraOption | null) => {
      if (!pickedId || toolSaving) return;
      if (extra?.isDedicated) {
        void source.save({ [`${tool}_model_id`]: pickedId }, `${tool}-model`).catch(() => undefined);
        return;
      }
      void source.save({ [`${tool}_source_model_id`]: pickedId }, `${tool}-model`).catch(() => undefined);
    };

    return (
      <>
        <SettingRow title={title} description={description} className="setting-row--select">
          <UnifiedModelSelect
            value={selectedValue}
            onChange={handleSelect}
            capabilityFilter={tool}
            includeGenesisMediaModels
            extraOptions={extraOptions}
            onAddCustomModel={() => setConfiguring(true)}
            disabled={disabled || !isConnected || toolSaving || !snapshot}
            size="sm"
            testId={`settings-multimodal-tool-select-${tool}`}
            ariaLabel={title}
          />
        </SettingRow>
        {configuring && snapshot ? (
          <MultimodalModelDialog
            defaultCapability={tool}
            onSaved={async (savedModelId) => {
              await source.save({ [`${tool}_model_id`]: savedModelId }, `${tool}-model`);
            }}
            onClose={() => setConfiguring(false)}
          />
        ) : null}
      </>
    );
  };
}

export function multimodalToolItems(tool: MultimodalCapability): SettingItemDefinition[] {
  return [
    {
      id: `${tool}-enabled`,
      component: 'switch',
      key: `${tool}_enabled`,
      source: 'multimodal',
      configure: configurationFor(tool, { enableToolOnSave: true }),
      subItems: {
        show: 'when-parent-checked',
        disabled: 'never',
        items: [
          {
            id: `${tool}-model`,
            component: 'custom',
            render: createToolModelPicker(tool),
          },
        ],
      },
    },
  ];
}

export { MultimodalSettingsFeedback };
