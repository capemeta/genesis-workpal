import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import {
  GENESIS_BOOT_CURTAIN_ID,
  GENESIS_BOOT_STATUS_ID,
  GENESIS_BOOT_STEP_UI_ID,
  dismissBootCurtain,
  markBootCurtainReactMounted,
  shouldSkipBootCurtain,
  updateBootCurtainStatus,
} from '../node_modules/.cache/genesis-boot-curtain/bootCurtain.mjs';

const __dirname = path.dirname(fileURLToPath(import.meta.url));

function createFakeElement(id, textContent = '') {
  const classes = new Set();
  const element = {
    id,
    textContent,
    dataset: {},
    isConnected: true,
    classList: {
      add(name) {
        classes.add(name);
      },
      remove(name) {
        classes.delete(name);
      },
      contains(name) {
        return classes.has(name);
      },
    },
    remove() {
      element.isConnected = false;
    },
  };
  return element;
}

function createFakeDocument(elements) {
  const map = new Map(elements.map((el) => [el.id, el]));
  return {
    getElementById(id) {
      const el = map.get(id) ?? null;
      return el && el.isConnected ? el : null;
    },
  };
}

test('shouldSkipBootCurtain bypasses presentation and share export runners only', () => {
  assert.equal(
    shouldSkipBootCurtain({
      pathname: '/',
      search: '?application-presentation=1',
      hasPresentationBridge: true,
    }),
    true,
  );
  assert.equal(
    shouldSkipBootCurtain({
      pathname: '/',
      search: '?application-presentation=1',
      hasPresentationBridge: false,
    }),
    false,
  );
  assert.equal(
    shouldSkipBootCurtain({
      pathname: '/share-export-runner',
      search: '?session_id=abc',
      hasPresentationBridge: false,
    }),
    true,
  );
  assert.equal(
    shouldSkipBootCurtain({
      pathname: '/',
      search: '?dt=token123',
      hasPresentationBridge: false,
    }),
    false,
  );
});

test('dismissBootCurtain removes immediately when requested', () => {
  const curtain = createFakeElement(GENESIS_BOOT_CURTAIN_ID);
  const doc = createFakeDocument([curtain]);

  dismissBootCurtain({ immediate: true }, doc);
  assert.equal(curtain.isConnected, false);
  assert.equal(curtain.dataset.dismissed, '1');
});

test('dismissBootCurtain transitions through completing and leaving before removal', async () => {
  const curtain = createFakeElement(GENESIS_BOOT_CURTAIN_ID);
  const doc = createFakeDocument([curtain]);

  dismissBootCurtain({}, doc);
  assert.equal(curtain.classList.contains('is-completing'), true);
  assert.equal(curtain.classList.contains('is-leaving'), false);
  assert.equal(curtain.isConnected, true);

  await new Promise((resolve) => setTimeout(resolve, 160));
  assert.equal(curtain.classList.contains('is-leaving'), true);
  assert.equal(curtain.isConnected, true);

  await new Promise((resolve) => setTimeout(resolve, 340));
  assert.equal(curtain.isConnected, false);
});

test('updateBootCurtainStatus and markBootCurtainReactMounted update DOM cleanly', async () => {
  const curtain = createFakeElement(GENESIS_BOOT_CURTAIN_ID);
  const status = createFakeElement(GENESIS_BOOT_STATUS_ID, '正在装载工作台界面…');
  const step = createFakeElement(GENESIS_BOOT_STEP_UI_ID);
  const doc = createFakeDocument([curtain, status, step]);

  markBootCurtainReactMounted(doc);
  assert.equal(step.dataset.state, 'ready');

  updateBootCurtainStatus('正在准备智能工作区…', doc);
  assert.equal(status.classList.contains('is-swapping'), true);

  await new Promise((resolve) => setTimeout(resolve, 180));
  assert.equal(status.textContent, '正在准备智能工作区…');
  assert.equal(status.classList.contains('is-swapping'), false);
});

test('index.html embeds white-toned Genesis boot curtain with inline SVG logo and timeout fallback', () => {
  const indexHtmlPath = path.resolve(__dirname, '..', 'index.html');
  const html = fs.readFileSync(indexHtmlPath, 'utf-8');
  assert.match(html, /id="genesis-boot-curtain"/);
  assert.match(html, /id="genesis-boot-status"/);
  assert.match(html, /id="genesis-boot-step-ui"/);
  assert.match(html, /#f7fafe/i);
  assert.match(html, /g-boot-timeout/);
  assert.match(html, /prefers-reduced-motion/);
});
