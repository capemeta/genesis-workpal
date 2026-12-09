import { settingsNavigationIcons } from '../../../../assets/settings';
import type { SettingsModuleDefinition } from '../../registry/types';
import { ConnectionStatusSetting } from './GeneralSettings';
import { TopicModelConfiguration, TopicModelSummary } from './TopicModelSettings';

export const generalModule: SettingsModuleDefinition = {
  id: 'general',
  titleKey: 'settingsPanel.categories.general',
  icon: settingsNavigationIcons.general,
  source: 'locale',
  sections: [
    {
      id: 'general',
      items: [
        {
          id: 'preferred-language',
          component: 'select',
          key: 'preferred_language',
          options: [
            { value: 'zh', labelKey: 'settingsPanel.general.chinese' },
            { value: 'en', labelKey: 'settingsPanel.general.english' },
          ],
        },
        { id: 'connection-status', component: 'custom', render: ConnectionStatusSetting },
        {
          id: 'topic-recommendation-enabled', component: 'switch', key: 'topic_recommendation_enabled', source: 'config',
          rowClassName: 'settings-agent-media__row',
          configure: TopicModelConfiguration,
          subItems: { show: 'always', disabled: 'never', items: [{ id: 'topic-model', component: 'custom', render: TopicModelSummary }] },
        },
      ],
    },
    { id: 'display', titleKey: 'settingsPanel.general.display', items: [] },
    {
      id: 'developer',
      titleKey: 'settingsPanel.general.developer',
      items: [
        {
          id: 'developer-mode-enabled',
          component: 'switch',
          key: 'developer_mode_enabled',
          source: 'local',
        },
        {
          id: 'heartbeat-panel-enabled',
          component: 'switch',
          key: 'heartbeat_panel_enabled',
          source: 'local',
          helpCard: {
            titleKey: 'settingsPanel.fields.heartbeat_panel_enabled.helpCard.title',
            badgeKey: 'settingsPanel.fields.heartbeat_panel_enabled.helpCard.badge',
            summaryKey: 'settingsPanel.fields.heartbeat_panel_enabled.helpCard.summary',
            exampleTitleKey: 'settingsPanel.fields.heartbeat_panel_enabled.helpCard.exampleTitle',
            exampleKey: 'settingsPanel.fields.heartbeat_panel_enabled.helpCard.example',
            ariaLabelKey: 'settingsPanel.fields.heartbeat_panel_enabled.helpCard.ariaLabel',
          },
        },
      ],
    },
  ],
};
