import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import test from 'node:test';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');

function flattenKeys(value, prefix = '', out = new Set()) {
  for (const [key, child] of Object.entries(value)) {
    const full = prefix ? `${prefix}.${key}` : key;
    out.add(full);
    if (child && typeof child === 'object' && !Array.isArray(child)) {
      flattenKeys(child, full, out);
    }
  }
  return out;
}

const zhOverrides = JSON.parse(
  readFileSync(path.join(ROOT, 'src', 'i18n', 'overrides', 'genesis.zh.json'), 'utf8'),
);
const enOverrides = JSON.parse(
  readFileSync(path.join(ROOT, 'src', 'i18n', 'overrides', 'genesis.en.json'), 'utf8'),
);

test('workbenchSkillSave and genesis.editor i18n keys have exact zh/en parity', () => {
  const zhKeys = [...flattenKeys(zhOverrides.workbenchSkillSave, 'workbenchSkillSave')].sort();
  const enKeys = [...flattenKeys(enOverrides.workbenchSkillSave, 'workbenchSkillSave')].sort();
  assert.deepEqual(zhKeys, enKeys);
  assert.ok(zhKeys.length >= 30, 'Expected full workbenchSkillSave copy set');

  const zhEditor = [...flattenKeys(zhOverrides.genesis.editor, 'genesis.editor')].sort();
  const enEditor = [...flattenKeys(enOverrides.genesis.editor, 'genesis.editor')].sort();
  assert.deepEqual(zhEditor, enEditor);
});

test('all static i18n keys referenced by Modal, AutoGrowTextarea, and SkillSavePreviewCard exist in zh/en overrides', () => {
  const zhAll = flattenKeys(zhOverrides);
  const enAll = flattenKeys(enOverrides);
  const files = [
    path.join(ROOT, 'src', 'genesis', 'components', 'AutoGrowTextarea', 'AutoGrowTextarea.tsx'),
    path.join(ROOT, 'src', 'genesis', 'workbench', 'SkillSavePreviewCard.tsx'),
  ];

  const missing = [];
  for (const file of files) {
    const src = readFileSync(file, 'utf8');
    for (const match of src.matchAll(/\bt\(\s*'(workbenchSkillSave\.[A-Za-z0-9_]+|genesis\.editor\.[A-Za-z0-9_]+)'/g)) {
      const key = match[1];
      if (!zhAll.has(key) || !enAll.has(key)) {
        missing.push(`${path.relative(ROOT, file)}: ${key}`);
      }
    }
  }
  assert.deepEqual(missing, []);
});

test('standardized Modal and SkillSavePreviewModal CSS use semantic tokens without hardcoded colors', () => {
  const cssFiles = [
    path.join(ROOT, 'src', 'genesis', 'components', 'Modal', 'Modal.css'),
    path.join(ROOT, 'src', 'genesis', 'components', 'AutoGrowTextarea', 'AutoGrowTextarea.css'),
    path.join(ROOT, 'src', 'genesis', 'workbench', 'SkillSavePreviewModal.css'),
  ];
  const colorLiteralRe = /#[0-9a-fA-F]{3,8}\b|\brgba?\s*\(/;

  for (const file of cssFiles) {
    const css = readFileSync(file, 'utf8');
    assert.equal(
      colorLiteralRe.test(css),
      false,
      `${path.relative(ROOT, file)} should use semantic CSS variables instead of hardcoded color literals`,
    );
  }
});

test('SkillSavePreviewCard renders via standardized Modal with Electron overlay lock and AutoGrowTextarea', () => {
  const modalSrc = readFileSync(
    path.join(ROOT, 'src', 'genesis', 'components', 'Modal', 'Modal.tsx'),
    'utf8',
  );
  assert.match(modalSrc, /import\s+\{[^}]*\bDialog\b[^}]*\}\s+from\s+'\.\.\/\.\.\/\.\.\/components\/ui\/Dialog\/Dialog'/);

  const skillCardSrc = readFileSync(
    path.join(ROOT, 'src', 'genesis', 'workbench', 'SkillSavePreviewCard.tsx'),
    'utf8',
  );
  assert.match(skillCardSrc, /<Modal\b/);
  assert.match(skillCardSrc, /pushOverlay/);
  assert.match(skillCardSrc, /popOverlay/);
  assert.match(skillCardSrc, /<AutoGrowTextarea\b/);
  assert.match(skillCardSrc, /SKILL_DESC_ZH_MAX_LENGTH\s*=\s*1000/);
  assert.match(skillCardSrc, /SKILL_AGENT_DESC_MAX_LENGTH\s*=\s*1000/);
  assert.match(skillCardSrc, /SKILL_MD_BODY_MAX_LENGTH\s*=\s*6000/);
  assert.match(skillCardSrc, /skill-save-modal-failed/);
  assert.match(skillCardSrc, /skill-save-retry-ai/);
  assert.match(skillCardSrc, /skill-save-modal-handoff/);

  const drawerSrc = readFileSync(
    path.join(ROOT, 'src', 'genesis', 'workbench', 'WorkbenchAiDrawer.tsx'),
    'utf8',
  );
  assert.match(drawerSrc, /prepareSkillCreatorHandoffApi/);
  assert.match(drawerSrc, /jiuwen:new-conversation/);
  assert.match(drawerSrc, /scene:\s*'create_skill'/);
});

test('SkillSavePreviewModal two-column panes scroll independently without flex-shrinking advanced settings', () => {
  const css = readFileSync(
    path.join(ROOT, 'src', 'genesis', 'workbench', 'SkillSavePreviewModal.css'),
    'utf8',
  );
  assert.match(css, /\.gwb-skill-save__layout\s*\{[^}]*grid-template-rows:\s*minmax\(0,\s*1fr\)/s);
  assert.match(css, /\.gwb-skill-save__main\s*\{[^}]*min-height:\s*0;[^}]*overflow-y:\s*auto;/s);
  assert.match(css, /\.gwb-skill-save__aside\s*\{[^}]*min-height:\s*0;[^}]*overflow-y:\s*auto;/s);
  assert.match(css, /\.gwb-skill-save__advanced-wrap\s*\{[^}]*flex-shrink:\s*0;/s);
  assert.match(css, /\.gwb-skill-save-modal\s*\{[^}]*width:\s*min\(1160px/s);
});

test('Workbench AI drawer UX safeguards: no auto-hide on send, history preview, copy icon, live refine & collapsible warnings', () => {
  const storeSrc = readFileSync(
    path.join(ROOT, 'src', 'genesis', 'workbench', 'useWorkbenchStore.ts'),
    'utf8',
  );
  assert.match(storeSrc, /autoYieldOnRun:\s*false/);
  assert.match(storeSrc, /historyListNonceByTab\s*=\s*new Map/);
  assert.match(storeSrc, /previewHistorySessionByTab/);

  const drawerSrc = readFileSync(
    path.join(ROOT, 'src', 'genesis', 'workbench', 'WorkbenchAiDrawer.tsx'),
    'utf8',
  );
  assert.match(drawerSrc, /workbench-user-msg-copy/);
  assert.match(drawerSrc, /workbench-history-preview-banner/);
  assert.match(drawerSrc, /workbench-skillize-live-card/);
  assert.match(drawerSrc, /streamRefineAutomationSkillApi/);

  const cardSrc = readFileSync(
    path.join(ROOT, 'src', 'genesis', 'workbench', 'SkillSavePreviewCard.tsx'),
    'utf8',
  );
  assert.match(cardSrc, /skill-save-warnings-toggle/);
  assert.match(cardSrc, /skill-save-modal-minimize/);
  assert.match(cardSrc, /skill-save-tab-steps/);
  assert.match(cardSrc, /skill-save-tab-params/);
});
