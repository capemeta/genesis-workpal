import { useMemo } from 'react';
import { useTranslation } from 'react-i18next';
import { UnifiedModelSelect, type UnifiedModelExtraOption } from '../../../../genesis/models/UnifiedModelSelect';
import { useGenesisModelsStore } from '../../../../genesis/models/useGenesisModelsStore';
import { useSessionStore } from '../../../../stores/sessionStore';
import { SettingRow } from '../../components';
import type { SettingsCustomItemProps } from '../../registry/types';
import { useSettingsServices } from '../../services/SettingsServicesProvider';
import { useSettingsSource } from '../../services/SettingsSourceProvider';
import { useMultimodalSettings } from '../../services/useMultimodalSettings';
import { multimodalProviderLabel } from '../../services/multimodalSettings';

export function PersonalContextVisionModelSetting({ disabled }: SettingsCustomItemProps) {
  const { t } = useTranslation();
  const { isConnected } = useSettingsServices();
  const source = useSettingsSource();
  const { snapshot: multimodalSnapshot } = useMultimodalSettings();
  const chatAvailableModels = useSessionStore((state) => state.chatAvailableModels);
  const genesisCatalogModels = useGenesisModelsStore((state) => state.models);

  const nonFreeModels = useMemo(
    () => chatAvailableModels.filter((model) => model.is_free !== true),
    [chatAvailableModels],
  );

  const currentValue = typeof source.values.vision_model_ref === 'string' ? source.values.vision_model_ref : '';
  const feedback = source.feedbackFor?.('vision_model_ref');
  const title = t('settingsPanel.fields.vision_model_ref.title');
  const description = t('settingsPanel.fields.vision_model_ref.description');

  const extraOptions = useMemo<UnifiedModelExtraOption[]>(() => {
    const items: UnifiedModelExtraOption[] = [];
    if (multimodalSnapshot) {
      for (const model of multimodalSnapshot.models) {
        if (model.auto_managed || !model.capabilities.includes('vision')) continue;
        items.push({
          id: model.model_id,
          label: model.display_name,
          subtitle: [multimodalProviderLabel(model), model.model_name].filter(Boolean).join(' · '),
          badge: t('settingsPanel.multimodal.tab'),
          isDedicated: true,
        });
      }
    }
    if (currentValue) {
      const inMain = nonFreeModels.some((m) => (m.model_id || m.model_name) === currentValue);
      const inGenesis = genesisCatalogModels.some((m) => `genesis_${m.id}` === currentValue);
      const inExtras = items.some((m) => m.id === currentValue);
      if (!inMain && !inGenesis && !inExtras) {
        items.push({
          id: currentValue,
          label: t('personalContext.vision.unavailable'),
          isDedicated: true,
        });
      }
    }
    return items;
  }, [currentValue, genesisCatalogModels, multimodalSnapshot, nonFreeModels, t]);

  return (
    <SettingRow
      title={title}
      description={
        feedback ? (
          <>
            {description}
            <span
              className={feedback.error ? 'setting-row__error' : undefined}
              role={feedback.error ? 'alert' : 'status'}
              data-testid="settings-source-feedback"
            >
              <br />
              {feedback.message}
            </span>
          </>
        ) : (
          description
        )
      }
      className="setting-row--select"
    >
      <UnifiedModelSelect
        value={currentValue}
        models={nonFreeModels}
        extraOptions={extraOptions}
        capabilityFilter="vision"
        includeGenesisMediaModels
        emptyOptionLabel={t('personalContext.vision.none')}
        onChange={(modelId) => {
          void source.save({ vision_model_ref: modelId }, 'pcs-vision-model').catch(() => undefined);
        }}
        disabled={disabled || !isConnected}
        size="sm"
        testId="settings-pcs-vision-model-select"
        ariaLabel={title}
      />
    </SettingRow>
  );
}
