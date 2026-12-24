import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { resolve } from 'node:path';
import test from 'node:test';
import { build } from 'esbuild';

test('manager previews and confirms cleanup, rejects stale policy and keeps reports visible', async () => {
  const { chromium } = createRequire(import.meta.url)(resolve(process.env.SWARM_TEST_MODULES, 'playwright'));
  const { outputFiles } = await build({
    bundle: true, write: false, outfile: 'bundle.js', jsx: 'automatic', define: { 'import.meta.env': '{}' },
    stdin: { resolveDir: process.cwd(), loader: 'tsx', contents: `
      import './src/styles/themes/genesis/light.css';
      import './src/genesis/workbench/workbench.css';
      import { createRoot } from 'react-dom/client';
      import i18n from './src/i18n';
      import { StorageManager } from './src/genesis/workbench/StorageManager';
      i18n.changeLanguage('en').then(() => createRoot(document.querySelector('main')).render(<StorageManager />));
    ` },
  });
  const browser = await chromium.launch({ executablePath: process.env.WORKPAL_TEST_CHROMIUM });
  try {
    const page = await browser.newPage({ viewport: { width: 390, height: 700 } });
    page.setDefaultTimeout(5000);
    const calls = [];
    await page.route('http://localhost/**', async route => {
      const req = route.request();
      if (req.url() === 'http://localhost/') return route.fulfill({ contentType: 'text/html', body: '<html data-theme="genesis" data-color-mode="light"><main></main></html>' });
      if (!req.url().endsWith('/workbench/storage')) return route.abort();
      const command = req.postDataJSON();
      if (command) calls.push(command);
      if (command?.action === 'configure') return route.fulfill({ status: 409, json: { error: { code: 'STORAGE_CHANGED' } } });
      const cleaned = calls.some(item => item.action === 'cleanup');
      return route.fulfill({ json: {
        policy: { limit_gib: 5, auto_cleanup: false, retention_days: null }, revision: cleaned ? 'v2' : 'v1',
        sessions: [{ app: 'Orders', id: 'a', total_bytes: 512, datasets_bytes: 300, artifacts_bytes: 212 }],
        total_bytes: 512, reclaimable_bytes: cleaned ? 0 : 67, removed_bytes: cleaned ? 67 : 0,
      } });
    });
    await page.goto('http://localhost/');
    await page.addStyleTag({ content: outputFiles.find(file => file.path.endsWith('.css')).text });
    await page.addScriptTag({ content: outputFiles.find(file => file.path.endsWith('.js')).text });
    const by = name => page.getByTestId('workbench-storage-' + name);
    await by('manage').click();
    await page.getByText('Orders', { exact: true }).waitFor();
    await by('preview').click();
    assert.deepEqual(calls, []);
    await by('confirm').click();
    await by('notice').waitFor();
    assert.deepEqual(calls, [{ action: 'cleanup', revision: 'v1' }]);
    await by('retention').selectOption('7');
    await by('save').click();
    assert.equal(calls.length, 1);
    await by('confirm').click();
    await page.getByRole('alert').waitFor();
    assert.equal(calls[1].revision, 'v2');
    assert.equal(await page.locator('dialog').evaluate(el => el.scrollWidth > el.clientWidth), false);
    await page.keyboard.press('Escape');
    assert.equal(await page.locator('dialog[open]').count(), 0);
  } finally {
    await browser.close();
  }
});
