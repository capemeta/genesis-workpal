import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Check } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { FormDialog } from '../../../../components/form';
import { Button, Loading } from '../../../../components/ui';
import { settingsActionIcons } from '../../../../assets/settings';
import { UnifiedModelSelect } from '../../../../genesis/models/UnifiedModelSelect';
import { useSessionStore } from '../../../../stores/sessionStore';
import { SettingsConfirmDialog } from '../../components';
import type { SettingsCustomItemProps } from '../../registry/types';
import { useSettingsServices } from '../../services/SettingsServicesProvider';
import { useSettingsSource } from '../../services/SettingsSourceProvider';
import { MediaModelConfigDialog } from '../agent/MediaModelConfigDialog';
import { buildSavedTopicModelValidationPayload } from '../agent/mediaModelConfig';
import '../agent/AgentSettings.css';

type TopicModelConfig = Record<string, string | boolean>;
type ValidationToast = { success: boolean; message: string };

function useTopicModel(revision?: unknown, includeApiKey = false) {
  const { t } = useTranslation();
  const { request, isConnected } = useSettingsServices();
  const [config, setConfig] = useState<TopicModelConfig>({});
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const sequence = useRef(0);
  const load = useCallback(async () => {
    const current = ++sequence.current;
    if (!isConnected) {
      setLoading(false);
      setError(t('settingsPanel.general.topicModelDisconnected'));
      return;
    }
    setLoading(true);
    setError('');
    try {
      const status = await request<{ model_config?: TopicModelConfig }>('topic_starters.status',
        includeApiKey ? { include_api_key: true } : {});
      if (current === sequence.current) setConfig(status.model_config ?? {});
    } catch (failure) {
      if (current === sequence.current) setError(failure instanceof Error ? failure.message : String(failure));
    } finally {
      if (current === sequence.current) setLoading(false);
    }
  }, [isConnected, request, t, includeApiKey]);
  useEffect(() => { void load(); return () => { sequence.current += 1; }; }, [load, revision]);
  return { config, error, loading, load, clear: () => setConfig({}) };
}

export function TopicModelConfiguration({ onSave, onClose, enableOnSave = true }: {
  onSave: () => Promise<void>;
  onClose: () => void;
  enableOnSave?: boolean;
}) {
  const { t } = useTranslation();
  const { request } = useSettingsServices();
  const availableModels = useSessionStore((state) => state.availableModels);
  const usableModels = useMemo(
    () => availableModels.filter((item) => Boolean(item.model_id?.trim() && item.model_name?.trim())),
    [availableModels],
  );
  const { config, error, loading, load } = useTopicModel(undefined, !enableOnSave);
  const enabling = useRef(false);
  const [enableError, setEnableError] = useState('');
  const [sourceMode, setSourceMode] = useState<'existing' | 'manual'>(() => (
    enableOnSave && usableModels.length > 0 ? 'existing' : 'manual'
  ));
  const [selectedModelId, setSelectedModelId] = useState('');
  const [submittingExisting, setSubmittingExisting] = useState(false);
  const [existingError, setExistingError] = useState('');
  const reuseModel = enableOnSave && Boolean(config.model);

  useEffect(() => {
    const existingSourceId = typeof config.source_model_id === 'string' ? config.source_model_id.trim() : '';
    if (existingSourceId) {
      setSelectedModelId(existingSourceId);
      setSourceMode('existing');
    } else if (!selectedModelId && usableModels.length > 0) {
      const preferred = usableModels.find((item) => item.is_default === true) ?? usableModels[0];
      if (preferred?.model_id) setSelectedModelId(preferred.model_id);
    }
  }, [config.source_model_id, selectedModelId, usableModels]);

  useEffect(() => {
    if (loading || error || enableError || !reuseModel || enabling.current) return;
    enabling.current = true;
    void onSave().then(onClose).catch(failure => {
      setEnableError(failure instanceof Error ? failure.message : String(failure));
    });
  }, [loading, error, enableError, reuseModel, onSave, onClose]);

  if (loading || (reuseModel && !error && !enableError)) return <Loading aria-label={t('common.loading')} />;
  if (error || enableError) return (
    <SettingsConfirmDialog open title={t('settingsPanel.general.topicModelTitle')}
      message={error || enableError} onCancel={onClose} onConfirm={() => {
        enabling.current = false;
        setEnableError('');
        void load();
      }} />
  );

  const handleSaveExisting = async () => {
    if (!selectedModelId || submittingExisting) return;
    setSubmittingExisting(true);
    setExistingError('');
    try {
      await request('topic_starters.select_model', { model: selectedModelId });
      await onSave();
      onClose();
    } catch (failure) {
      setExistingError(failure instanceof Error ? failure.message : String(failure));
    } finally {
      setSubmittingExisting(false);
    }
  };

  if (sourceMode === 'existing' && usableModels.length > 0) {
    return (
      <FormDialog
        open
        title={t('settingsPanel.general.topicModelTitle')}
        confirmLabel={t('common.save')}
        cancelLabel={t('common.cancel')}
        confirmLoading={submittingExisting}
        confirmDisabled={!selectedModelId || submittingExisting}
        onConfirm={() => void handleSaveExisting()}
        onCancel={onClose}
        testIdPrefix="settings-topic-model-existing"
      >
        <div className="genesis-model-source-tabs" role="tablist">
          <button
            type="button"
            role="tab"
            aria-selected
            className="genesis-model-source-tabs__btn genesis-model-source-tabs__btn--active"
            onClick={() => setSourceMode('existing')}
          >
            {t('genesis.models.sourceModeExisting')}
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={false}
            className="genesis-model-source-tabs__btn"
            onClick={() => setSourceMode('manual')}
          >
            {t('genesis.models.sourceModeManual')}
          </button>
        </div>
        <div className="genesis-model-existing-picker">
          <label className="genesis-model-existing-picker__label">
            {t('genesis.models.selectExistingModel')}
          </label>
          <UnifiedModelSelect
            value={selectedModelId}
            capabilityFilter="topic"
            onChange={(id) => {
              setSelectedModelId(id);
              setExistingError('');
            }}
            disabled={submittingExisting}
            testId="settings-topic-model-existing-select"
            ariaLabel={t('genesis.models.selectExistingModel')}
          />
          <p className="genesis-model-existing-picker__hint">
            {t('genesis.models.existingModelNoKeyHint')}
          </p>
          {existingError ? (
            <p className="settings-page__error" role="alert">{existingError}</p>
          ) : null}
        </div>
      </FormDialog>
    );
  }

  return (
    <MediaModelConfigDialog
      modality="topic"
      titleKey="settingsPanel.general.topicModelTitle"
      config={Object.fromEntries(Object.entries(config).map(([key, value]) => ['topic_' + key, value]))}
      enableOnSave={enableOnSave}
      save={async updates => {
        const configuration = Object.fromEntries(Object.entries(updates)
          .filter(([key]) => key !== 'topic_enabled')
          .map(([key, value]) => [key.replace(/^topic_/, ''), value]));
        await request('topic_starters.select_model', { configuration });
        await onSave();
      }}
      onSaved={() => undefined}
      onClose={onClose}
    />
  );
}

export function TopicModelSummary({ disabled, onEditingChange }: SettingsCustomItemProps) {
  const { t } = useTranslation();
  const { request, isConnected } = useSettingsServices();
  const source = useSettingsSource();
  const availableModels = useSessionStore((state) => state.availableModels);
  const usableModels = useMemo(
    () => availableModels.filter((item) => Boolean(item.model_id?.trim() && item.model_name?.trim())),
    [availableModels],
  );
  const { config, error, load, clear } = useTopicModel(source.values.topic_recommendation_enabled);
  const [editing, setEditing] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [busy, setBusy] = useState(false);
  const [testing, setTesting] = useState(false);
  const [saveError, setSaveError] = useState('');
  const [validationToast, setValidationToast] = useState<ValidationToast | null>(null);
  const validationRequestId = useRef(0);
  const toastTimer = useRef<number | null>(null);
  useEffect(() => {
    onEditingChange?.(editing || deleting);
    return () => onEditingChange?.(false);
  }, [editing, deleting, onEditingChange]);
  useEffect(() => () => {
    if (toastTimer.current !== null) window.clearTimeout(toastTimer.current);
  }, []);
  const showValidationToast = useCallback((toast: ValidationToast) => {
    if (toastTimer.current !== null) window.clearTimeout(toastTimer.current);
    setValidationToast(toast);
    toastTimer.current = window.setTimeout(() => setValidationToast(null), 4000);
  }, []);
  const testConnection = async () => {
    const requestId = ++validationRequestId.current;
    setTesting(true);
    try {
      const status = await request<{ model_config?: TopicModelConfig }>(
        'topic_starters.status',
        { include_api_key: true },
      );
      if (requestId !== validationRequestId.current) return;
      const payload = buildSavedTopicModelValidationPayload(status.model_config ?? {});
      if (!payload) {
        showValidationToast({
          success: false,
          message: t('settingsPanel.models.validationFailed'),
        });
        return;
      }
      await request('config.validate_model', payload, { timeoutMs: 60_000 });
      if (requestId !== validationRequestId.current) return;
      showValidationToast({
        success: true,
        message: t('settingsPanel.models.validationOk'),
      });
    } catch (failure) {
      if (requestId !== validationRequestId.current) return;
      const detail = failure instanceof Error ? failure.message.trim() : '';
      showValidationToast({
        success: false,
        message: detail
          ? t('settingsPanel.models.validationFailedWithDetail', { detail })
          : t('settingsPanel.models.validationFailed'),
      });
    } finally {
      if (requestId === validationRequestId.current) setTesting(false);
    }
  };
  const selectExistingModel = async (modelId: string) => {
    if (!modelId || busy) return;
    setBusy(true);
    setSaveError('');
    try {
      await request('topic_starters.select_model', { model: modelId });
      await load();
      showValidationToast({
        success: true,
        message: t('settingsPanel.feedback.saved'),
      });
    } catch (failure) {
      showValidationToast({
        success: false,
        message: failure instanceof Error ? failure.message : t('settingsPanel.feedback.saveFailed'),
      });
    } finally {
      setBusy(false);
    }
  };
  const remove = async () => {
    setBusy(true);
    setSaveError('');
    try {
      // The delete RPC persists both the cleared connection and the disabled topic switch atomically.
      await request('topic_starters.select_model', { model: '' });
      source.patchLocal({ topic_recommendation_enabled: 'false' });
      clear();
      setDeleting(false);
    } catch (failure) {
      setSaveError(failure instanceof Error ? failure.message : String(failure));
    } finally {
      setBusy(false);
    }
  };
  const activeSourceModelId = typeof config.source_model_id === 'string' ? config.source_model_id.trim() : '';
  const activeModelDisplay = (
    (typeof config.display_name === 'string' && config.display_name.trim())
    || (typeof config.model === 'string' && config.model.trim())
    || ''
  );
  return (
    <>
      {config.model ? (
        <div className="settings-agent-media__model-card"
          data-testid="settings-topic-model-summary">
          <div className="settings-topic-model__picker-wrap">
            {usableModels.length > 0 ? (
              <UnifiedModelSelect
                value={activeSourceModelId || activeModelDisplay}
                capabilityFilter="topic"
                onChange={(modelId) => void selectExistingModel(modelId)}
                onAddCustomModel={() => setEditing(true)}
                addCustomModelLabel={t('genesis.models.topicModelCustomConfig')}
                disabled={disabled || !isConnected || busy || testing}
                size="sm"
                testId="settings-topic-model-select"
                ariaLabel={t('settingsPanel.general.topicModelTitle')}
              />
            ) : (
              <strong className="settings-agent-media__model-name" data-testid="settings-topic-model-name">
                {activeModelDisplay}
              </strong>
            )}
            {usableModels.length > 0 ? (
              <span className="sr-only" data-testid="settings-topic-model-name">{activeModelDisplay}</span>
            ) : null}
          </div>
          <div className="settings-agent-media__actions" data-testid="settings-topic-model-actions">
            <Button variant="quiet" size="sm" icon={<settingsActionIcons.test aria-hidden />}
              title={t('settingsPanel.models.testConnection')}
              aria-label={t('settingsPanel.models.testConnection')}
              loading={testing}
              disabled={disabled || !isConnected || busy || testing}
              onClick={() => void testConnection()}
              data-testid="settings-topic-model-test-btn" />
            <Button variant="quiet" size="sm" icon={<settingsActionIcons.edit aria-hidden />}
              title={t('genesis.models.topicModelCustomConfig')} aria-label={t('common.modify')}
              disabled={disabled || !isConnected || busy || testing}
              onClick={() => setEditing(true)} data-testid="settings-topic-model-edit" />
            <Button variant="quiet" size="sm" icon={<settingsActionIcons.delete aria-hidden />}
              title={t('common.delete')} aria-label={t('common.delete')}
              disabled={disabled || !isConnected || busy || testing}
              onClick={() => { setSaveError(''); setDeleting(true); }} data-testid="settings-topic-model-delete" />
          </div>
        </div>
      ) : null}
      {error ? <p role="alert" data-testid="settings-topic-model-error">{error}</p> : null}
      {editing ? <TopicModelConfiguration enableOnSave={false} onSave={load} onClose={() => setEditing(false)} /> : null}
      {deleting ? (
        <SettingsConfirmDialog open={deleting} title={t('common.delete')}
          message={t('settingsPanel.general.topicModelDelete')} confirming={busy} error={saveError}
          onCancel={() => setDeleting(false)} onConfirm={() => void remove()} />
      ) : null}
      {validationToast ? (
        <div
          className={`settings-models__toast settings-models__toast--${validationToast.success ? 'success' : 'error'}`}
          role={validationToast.success ? 'status' : 'alert'}
          aria-live="polite"
          data-testid="settings-topic-model-toast"
          data-variant={validationToast.success ? 'success' : 'error'}
        >
          {validationToast.success ? <Check aria-hidden /> : null}
          <span>{validationToast.message}</span>
        </div>
      ) : null}
    </>
  );
}
