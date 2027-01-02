import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { buildSync } from 'esbuild';
import { JSDOM } from 'jsdom';

const front = fileURLToPath(new URL('../', import.meta.url));

test('portable React handoff supports keyboard controls, local reveal, verification and stop', async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'handoff-ui-'));
  const dom = new JSDOM('<main></main>', { runScripts: 'outside-only' });
  try {
    fs.cpSync(path.join(front, 'src/genesis/interaction'), path.join(dir, 'copy'), { recursive: true });
    const result = buildSync({
      stdin: {
        contents: `
          import { createRoot } from 'react-dom/client';
          import { flushSync } from 'react-dom';
          import { HandoffCard } from './copy';
          const root = createRoot(document.querySelector('main'));
          const events = window.events = [];
          window.paint = phase => flushSync(() => root.render(
            <HandoffCard title="Login" phase={phase} targetLabel={'<b>untrusted title</b>'}
              instruction="Sign in on the page" status={phase} verifyLabel="Verify" endLabel="End"
              reveal={{label:'Page',onClick:()=>events.push('reveal')}}
              onVerify={phase==='waiting'?()=>events.push('verify'):undefined}
              onEnd={()=>events.push('end')} />
          ));
        `,
        resolveDir: dir, loader: 'tsx',
      },
      nodePaths: [path.join(front, 'node_modules')],
      bundle: true, write: false, outfile: 'card.js', jsx: 'automatic', metafile: true,
    });
    for (const input of Object.keys(result.metafile.inputs)) {
      const normalized = input.replaceAll('\\', '/');
      if (normalized.includes('node_modules/')) {
        assert.match(normalized, /node_modules\/(?:react|react-dom|scheduler)\//);
      } else {
        assert.ok(normalized.includes('copy/') || input === '<stdin>', input);
      }
    }
    assert.ok(result.outputFiles.some(item => item.path.endsWith('.css') && item.text.includes('.wp-interaction')));
    const { window } = dom;
    const root = window.document;
    window.eval(result.outputFiles.find(item => item.path.endsWith('.js')).text);
    const verify = () => root.querySelector('[data-testid=interaction-verify]');
    const end = () => root.querySelector('[data-testid=interaction-end]');
    window.paint('unavailable');
    verify().click();
    root.querySelector('[data-testid=interaction-reveal]').click();
    window.paint('waiting');
    assert.equal(root.querySelector('b'), null);
    verify().focus();
    assert.equal(root.activeElement, verify());
    verify().click();
    window.paint('checking');
    verify().click();
    end().click();
    window.paint('ending');
    end().click();
    assert.equal(root.querySelector('[role=status]').textContent, 'ending');
    assert.deepEqual(Array.from(window.events), ['reveal', 'verify', 'end']);
  } finally {
    dom.window.close();
    fs.rmSync(dir, { recursive: true, force: true });
  }
});
