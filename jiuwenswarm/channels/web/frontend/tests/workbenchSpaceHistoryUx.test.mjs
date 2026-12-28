import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import test from 'node:test';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');

function flattenKeys(value, prefix = '', out = new Set()) {
  if (!value || typeof value !== 'object') return out;
  for (const [key, child] of Object.entries(value)) {
    const full = prefix ? `${prefix}.${key}` : key;
    if (child && typeof child === 'object' && !Array.isArray(child)) {
      flattenKeys(child, full, out);
    } else {
      out.add(full);
    }
  }
  return out;
}

const zhLocale = JSON.parse(readFileSync(path.join(ROOT, 'src', 'i18n', 'locales', 'zh.json'), 'utf8'));
const enLocale = JSON.parse(readFileSync(path.join(ROOT, 'src', 'i18n', 'locales', 'en.json'), 'utf8'));

test('workbenchHistory, workbenchSpace, workbenchLightbox, workbenchFileCard i18n keys have exact zh/en parity', () => {
  for (const ns of ['workbenchHistory', 'workbenchSpace', 'workbenchLightbox', 'workbenchFileCard']) {
    assert.ok(zhLocale[ns], `Missing zh namespace ${ns}`);
    assert.ok(enLocale[ns], `Missing en namespace ${ns}`);
    const zhKeys = [...flattenKeys(zhLocale[ns], ns)].sort();
    const enKeys = [...flattenKeys(enLocale[ns], ns)].sort();
    assert.deepEqual(zhKeys, enKeys, `Mismatched zh/en keys in ${ns}`);
    assert.ok(zhKeys.length > 0, `Namespace ${ns} must not be empty`);
  }
});

test('all static workbenchHistory/workbenchSpace/workbenchLightbox keys referenced in components exist in zh and en locales', () => {
  const zhAll = flattenKeys(zhLocale);
  const enAll = flattenKeys(enLocale);
  const files = [
    'src/genesis/workbench/WorkbenchHistoryView.tsx',
    'src/genesis/workbench/WorkbenchDrawerHeader.tsx',
    'src/genesis/workbench/WorkbenchArtifactLightbox.tsx',
    'src/genesis/workbench/WorkbenchFileCard.tsx',
    'src/genesis/workbench/WorkbenchAiDrawer.tsx',
    'src/genesis/workbench/WorkbenchEmbeddedView.tsx',
  ];

  const missing = [];
  for (const rel of files) {
    const src = readFileSync(path.join(ROOT, rel), 'utf8');
    for (const match of src.matchAll(/\bt\(\s*'(workbench(?:History|Space|Lightbox|FileCard)\.[A-Za-z0-9_.]+)'/g)) {
      const key = match[1];
      if (!zhAll.has(key) || !enAll.has(key)) {
        missing.push(`${rel}: ${key}`);
      }
    }
  }
  assert.deepEqual(missing, []);
});

test('new workbench space/history/lightbox CSS block uses semantic CSS tokens without hardcoded color literals', () => {
  const css = readFileSync(path.join(ROOT, 'src', 'genesis', 'workbench', 'workbench.css'), 'utf8');
  const marker = '/* ===== App Assistant Space Modes (Sidecar / Split / Focus), Unified 2-Row Header, Full History & Artifact Lightbox ===== */';
  const idx = css.indexOf(marker);
  assert.ok(idx >= 0, 'Expected new CSS marker section in workbench.css');
  const nextSectionIdx = css.indexOf('/* Observed recurring task blueprints', idx);
  const appendedCss = nextSectionIdx >= 0 ? css.slice(idx, nextSectionIdx) : css.slice(idx);
  const colorLiteralRe = /#[0-9a-fA-F]{3,8}\b|\brgba?\s*\(/;
  assert.equal(
    colorLiteralRe.test(appendedCss),
    false,
    'Appended workbench space/history/lightbox CSS must use semantic var(--color-*) tokens only',
  );
});

test('workbench space modes, full history, and lightbox contracts are wired cleanly', () => {
  const storeSrc = readFileSync(path.join(ROOT, 'src', 'genesis', 'workbench', 'useWorkbenchStore.ts'), 'utf8');
  assert.match(storeSrc, /WORKBENCH_HISTORY_LIMIT\s*=\s*20/);
  assert.match(storeSrc, /aiDrawerSpaceMode:\s*AiDrawerSpaceMode/);
  assert.match(storeSrc, /setAiDrawerSpaceMode:/);
  assert.match(storeSrc, /exitFocusModeIfActive:/);
  assert.match(storeSrc, /patchAppSessionMeta:/);
  assert.match(storeSrc, /sessionHistoryHasMoreByApp:/);
  assert.match(storeSrc, /loadAppSessionHistory\(tabId,\s*\{\s*autoLoadLatest:\s*false\s*\}\)/);

  const embeddedSrc = readFileSync(path.join(ROOT, 'src', 'genesis', 'workbench', 'WorkbenchEmbeddedView.tsx'), 'utf8');
  assert.match(embeddedSrc, /aiDrawerSpaceMode === 'focus'/);
  assert.match(embeddedSrc, /releaseLiveViewport\('workbench'\)/);
  assert.match(storeSrc, /releaseLiveViewport: async[\s\S]*?\.hideAll\(\)/);
  assert.match(embeddedSrc, /exitFocusModeIfActive\(\)/);

  const drawerSrc = readFileSync(path.join(ROOT, 'src', 'genesis', 'workbench', 'WorkbenchAiDrawer.tsx'), 'utf8');
  assert.match(drawerSrc, /<WorkbenchDrawerHeader\b/);
  assert.match(drawerSrc, /<WorkbenchHistoryView\b/);
  assert.match(drawerSrc, /<WorkbenchArtifactLightbox\b/);
  assert.match(drawerSrc, /<FilePreview\b/);
  assert.match(drawerSrc, /onPreview=\{openFilePreview\}/);
  assert.match(drawerSrc, /appendInlinePreviewParam/);
  assert.match(drawerSrc, /lightboxOverlayReady/);

  const fileCardSrc = readFileSync(path.join(ROOT, 'src', 'genesis', 'workbench', 'WorkbenchFileCard.tsx'), 'utf8');
  assert.match(fileCardSrc, /appendInlinePreviewParam/);
  assert.match(fileCardSrc, /workbench-file-card-preview/);
  assert.match(fileCardSrc, /workbench-file-card-more/);
  assert.match(fileCardSrc, /workbench-file-card-menu/);
  assert.match(drawerSrc, /guardrail-composer/);
  assert.doesNotMatch(drawerSrc, /workbench-history-readonly-bar/);
  assert.match(drawerSrc, /workbench-history-continuation-divider/);
  assert.match(drawerSrc, /gwb-ai-welcome-clean/);
  assert.match(drawerSrc, /sessions=\{sessionHistory\}/);
  assert.match(storeSrc, /prepareContinuedHistoryMessages/);
  assert.match(storeSrc, /continue_from_session_id/);
  assert.match(drawerSrc, /shouldSnapToSplit/);
  assert.match(drawerSrc, /event\.key === 'Escape'/);
  assert.match(drawerSrc, /gwb-hist-rename-input/);

  const historySrc = readFileSync(path.join(ROOT, 'src', 'genesis', 'workbench', 'WorkbenchHistoryView.tsx'), 'utf8');
  assert.match(historySrc, /fetchWorkbenchDeliverablesApi/);
  assert.match(historySrc, /<WorkbenchStorage\b/);
  assert.match(historySrc, /workbench-history-search/);
  assert.match(historySrc, /workbench-history-load-more/);
  assert.match(historySrc, /workbench-deliverable-preview/);
  assert.match(historySrc, /workbench-deliverable-open/);
  assert.match(drawerSrc, /onPreviewDeliverable=\{handlePreviewDeliverable\}/);
  assert.match(drawerSrc, /onOpenDeliverableLocal=\{handleOpenDeliverableLocal\}/);
});
