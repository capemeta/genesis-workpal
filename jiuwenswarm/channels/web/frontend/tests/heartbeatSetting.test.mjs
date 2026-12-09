import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { build } from 'esbuild';

await build({
  stdin: {
    contents: [
      "export * from './src/genesis/heartbeatSetting';",
      "export { isSettingsSource, isSettingsSourceKey, isSettingsSourceComponent } from './src/features/settings/services/settingsSourceContract';",
    ].join('\n'),
    resolveDir: process.cwd(),
    loader: 'ts',
  },
  bundle: true,
  packages: 'external',
  platform: 'node',
  format: 'esm',
  outfile: 'node_modules/.cache/heartbeat-setting/heartbeatSetting.mjs',
});

const {
  HEARTBEAT_PANEL_STORAGE_KEY,
  readHeartbeatPanelEnabled,
  writeHeartbeatPanelEnabled,
  isHeartbeatPanelEnabled,
  setHeartbeatPanelEnabled,
  syncHeartbeatPanelEnabledFromStorage,
  subscribeHeartbeatPanelEnabled,
  isSettingsSource,
  isSettingsSourceKey,
  isSettingsSourceComponent,
} = await import('../node_modules/.cache/heartbeat-setting/heartbeatSetting.mjs');

const root = new URL('../', import.meta.url);
const readSource = (relativePath) => readFileSync(new URL(relativePath, root), 'utf8');

function memoryStorage(initial = new Map()) {
  return {
    getItem: (key) => (initial.has(key) ? initial.get(key) : null),
    setItem: (key, value) => void initial.set(key, String(value)),
    removeItem: (key) => void initial.delete(key),
  };
}

test('heartbeat panel setting defaults to false when storage is missing, empty, invalid, or throws', () => {
  assert.equal(readHeartbeatPanelEnabled(null), false);
  assert.equal(readHeartbeatPanelEnabled(memoryStorage()), false);
  assert.equal(readHeartbeatPanelEnabled(memoryStorage(new Map([[HEARTBEAT_PANEL_STORAGE_KEY, 'false']]))), false);
  assert.equal(readHeartbeatPanelEnabled(memoryStorage(new Map([[HEARTBEAT_PANEL_STORAGE_KEY, '0']]))), false);
  assert.equal(readHeartbeatPanelEnabled(memoryStorage(new Map([[HEARTBEAT_PANEL_STORAGE_KEY, 'invalid']]))), false);
  assert.equal(
    readHeartbeatPanelEnabled({
      getItem: () => {
        throw new Error('denied');
      },
      setItem: () => undefined,
    }),
    false,
  );
});

test('readHeartbeatPanelEnabled and writeHeartbeatPanelEnabled round-trip boolean values safely', () => {
  const store = memoryStorage();
  writeHeartbeatPanelEnabled(store, true);
  assert.equal(store.getItem(HEARTBEAT_PANEL_STORAGE_KEY), 'true');
  assert.equal(readHeartbeatPanelEnabled(store), true);

  writeHeartbeatPanelEnabled(store, false);
  assert.equal(store.getItem(HEARTBEAT_PANEL_STORAGE_KEY), 'false');
  assert.equal(readHeartbeatPanelEnabled(store), false);

  assert.equal(readHeartbeatPanelEnabled(memoryStorage(new Map([[HEARTBEAT_PANEL_STORAGE_KEY, '1']]))), true);
  assert.doesNotThrow(() =>
    writeHeartbeatPanelEnabled(
      {
        getItem: () => null,
        setItem: () => {
          throw new Error('quota exceeded');
        },
      },
      true,
    ),
  );
});

test('reactive heartbeat setting store defaults to false, notifies on changes, and syncs from storage', () => {
  syncHeartbeatPanelEnabledFromStorage(memoryStorage());
  assert.equal(isHeartbeatPanelEnabled(), false);

  const notifications = [];
  const unsubscribe = subscribeHeartbeatPanelEnabled(() => notifications.push(isHeartbeatPanelEnabled()));

  setHeartbeatPanelEnabled(false);
  assert.deepEqual(notifications, []);

  setHeartbeatPanelEnabled(true);
  assert.equal(isHeartbeatPanelEnabled(), true);
  assert.deepEqual(notifications, [true]);

  const externalStore = memoryStorage(new Map([[HEARTBEAT_PANEL_STORAGE_KEY, 'false']]));
  assert.equal(syncHeartbeatPanelEnabledFromStorage(externalStore), false);
  assert.deepEqual(notifications, [true, false]);

  unsubscribe();
  setHeartbeatPanelEnabled(true);
  assert.deepEqual(notifications, [true, false]);
  syncHeartbeatPanelEnabledFromStorage(memoryStorage());
});

test('settings source contract registers heartbeat_panel_enabled as a local switch', () => {
  assert.equal(isSettingsSource('local'), true);
  assert.equal(isSettingsSourceKey('local', 'heartbeat_panel_enabled'), true);
  assert.equal(isSettingsSourceComponent('local', 'heartbeat_panel_enabled', 'switch'), true);
  assert.equal(isSettingsSourceComponent('local', 'heartbeat_panel_enabled', 'input'), false);
  assert.equal(isSettingsSourceComponent('local', 'heartbeat_panel_enabled', 'select'), false);
});

test('general settings declares heartbeat switch with hover helpCard, zh/en copy, and gates chat header entry', () => {
  const generalDefinition = readSource('src/features/settings/modules/general/definition.ts');
  assert.match(generalDefinition, /id:\s*'heartbeat-panel-enabled'/);
  assert.match(generalDefinition, /key:\s*'heartbeat_panel_enabled'/);
  assert.match(generalDefinition, /helpCard:\s*\{/);

  const zh = JSON.parse(readSource('src/i18n/locales/zh.json'));
  const en = JSON.parse(readSource('src/i18n/locales/en.json'));
  const zhField = zh.settingsPanel.fields.heartbeat_panel_enabled;
  const enField = en.settingsPanel.fields.heartbeat_panel_enabled;
  assert.equal(zhField.title, '心跳任务');
  assert.equal(enField.title, 'Heartbeat tasks');
  assert.match(zhField.description, /默认关闭/);
  assert.match(enField.description, /Off by default/);
  assert.ok(zhField.helpCard.title && zhField.helpCard.summary && zhField.helpCard.example);
  assert.ok(enField.helpCard.title && enField.helpCard.summary && enField.helpCard.example);

  const chatPanel = readSource('src/components/ChatPanel/index.tsx');
  assert.match(chatPanel, /useHeartbeatPanelEnabled/);
  const app = readSource('src/App.tsx');
  assert.match(app, /useHeartbeatPanelEnabled/);
});
