import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Select, Switch, Tag, toast, type TagVariant } from '../../../../components/ui';
import { SettingRow } from '../../components';
import { useSettingsServices } from '../../services/SettingsServicesProvider';
import { isEnterprise } from '../../../../edition';

export function VersionSetting() {
  const { t } = useTranslation();
  const { appVersion } = useSettingsServices();
  return (
    <SettingRow title={<span data-testid="settings-version-label">{t('updatePanel.currentVersion')}</span>}>
      <span data-testid="settings-version-value">{appVersion || '-'}</span>
    </SettingRow>
  );
}

export function ConnectionStatusSetting() {
  const { t } = useTranslation();
  const { connectionState } = useSettingsServices();
  const connectionKey =
    connectionState === 'ready'
      ? 'connected'
      : connectionState === 'connecting' || connectionState === 'reconnecting'
        ? 'connecting'
        : 'disconnected';
  const connectionVariant: TagVariant =
    connectionKey === 'connected' ? 'success' : connectionKey === 'connecting' ? 'warning' : 'danger';
  return (
    <>
      {!isEnterprise() && <DesktopAutoLaunchSetting />}
      {!isEnterprise() && <DesktopCloseBehaviorSetting />}
      <SettingRow
        title={t('settingsPanel.general.connection')}
        description={t('settingsPanel.general.connectionDescription')}
        meta={
          <Tag
            variant={connectionVariant}
            role="status"
            data-testid="settings-connection-status-tag"
            data-variant={connectionKey}
          >
            {t(`settingsPanel.general.connectionStatus.${connectionKey}`)}
          </Tag>
        }
      />
    </>
  );
}

function DesktopAutoLaunchSetting() {
  const { t } = useTranslation();
  const [supported, setSupported] = useState(false);
  const [enabled, setEnabled] = useState(false);
  const [systemBlocked, setSystemBlocked] = useState(false);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    const desktop = window.jiuwenDesktop;
    if (!desktop?.getAutoLaunch || !desktop.setAutoLaunch) return;
    let active = true;
    void desktop.getAutoLaunch()
      .then((state) => {
        if (!active || !state?.supported) return;
        setSupported(true);
        setEnabled(Boolean(state.enabled));
        setSystemBlocked(Boolean(state.systemBlocked));
      })
      .catch(() => {
        if (active) setSupported(false);
      });
    return () => {
      active = false;
    };
  }, []);

  if (!supported) return null;

  const description = systemBlocked
    ? t('genesis.desktop.autoLaunchSystemBlocked')
    : t('genesis.desktop.autoLaunchDescription');

  return (
    <SettingRow
      title={t('genesis.desktop.autoLaunchTitle')}
      description={description}
    >
      <Switch
        aria-label={t('genesis.desktop.autoLaunchTitle')}
        checked={enabled}
        disabled={saving}
        onChange={(next) => {
          const desktop = window.jiuwenDesktop;
          if (!desktop?.setAutoLaunch) return;
          const previous = enabled;
          const previousBlocked = systemBlocked;
          setEnabled(next);
          setSaving(true);
          void desktop.setAutoLaunch(next)
            .then((result) => {
              if (!result?.ok) {
                setEnabled(typeof result?.enabled === 'boolean' ? result.enabled : previous);
                setSystemBlocked(Boolean(result?.systemBlocked ?? previousBlocked));
                toast.open({
                  content: t('genesis.desktop.autoLaunchSaveFailed'),
                  variant: 'error',
                });
                return;
              }
              setEnabled(Boolean(result.enabled));
              setSystemBlocked(Boolean(result.systemBlocked));
            })
            .catch(() => {
              setEnabled(previous);
              setSystemBlocked(previousBlocked);
              toast.open({
                content: t('genesis.desktop.autoLaunchSaveFailed'),
                variant: 'error',
              });
            })
            .finally(() => setSaving(false));
        }}
        data-testid="settings-desktop-auto-launch"
      />
    </SettingRow>
  );
}

type CloseAction = 'ask' | 'hide' | 'quit';

function isCloseAction(value: unknown): value is CloseAction {
  return value === 'ask' || value === 'hide' || value === 'quit';
}

function closeActionApi() {
  const api = window.pywebview?.api;
  if (!api?.get_close_action || !api.set_close_action) return null;
  return { get: api.get_close_action, set: api.set_close_action };
}

function DesktopCloseBehaviorSetting() {
  const { t } = useTranslation();
  const [action, setAction] = useState<CloseAction>('ask');
  const [available, setAvailable] = useState(false);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    const load = () => {
      const api = closeActionApi();
      if (!api) return;
      void Promise.resolve(api.get())
        .then((loaded) => {
          setAvailable(isCloseAction(loaded));
          if (isCloseAction(loaded)) setAction(loaded);
        })
        .catch(() => setAvailable(false));
    };
    load();
    window.addEventListener('pywebviewready', load);
    return () => window.removeEventListener('pywebviewready', load);
  }, []);

  if (!available) return null;
  return (
    <SettingRow
      title={t('settingsPanel.general.closeBehavior')}
      description={t('settingsPanel.general.closeBehaviorDescription')}
    >
      <Select
        aria-label={t('settingsPanel.general.closeBehavior')}
        value={action}
        disabled={saving}
        options={(
          [
            ['ask', t('settingsPanel.general.closeBehaviorOptions.ask')],
            ['hide', t('settingsPanel.general.closeBehaviorOptions.hide')],
            ['quit', t('settingsPanel.general.closeBehaviorOptions.quit')],
          ] as const
        ).map(([value, label]) => ({ value, label }))}
        onChange={(next) => {
          const api = closeActionApi();
          if (!api) return;
          const previous = action;
          const selected = next as CloseAction;
          setAction(selected);
          setSaving(true);
          void Promise.resolve(api.set(selected))
            .then((saved) => {
              if (!saved) setAction(previous);
            })
            .catch(() => setAction(previous))
            .finally(() => setSaving(false));
        }}
        data-testid="settings-desktop-close-behavior"
      />
    </SettingRow>
  );
}
