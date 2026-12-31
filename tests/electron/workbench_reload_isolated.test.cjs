'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { spawnSync } = require('node:child_process');
const { mkdtempSync, rmSync } = require('node:fs');
const { tmpdir } = require('node:os');
const path = require('node:path');

test('isolated Electron host admits one controlled reload and closes every view', () => {
  const electron = require('../../jiuwenswarm/channels/desktop/electron/node_modules/electron');
  const profile = mkdtempSync(path.join(tmpdir(), 'workpal-isolated-reload-'));
  try {
    const env = { ...process.env, SWARM_TEST_PROFILE: profile };
    delete env.ELECTRON_RUN_AS_NODE;
    const child = spawnSync(electron, [path.join(__dirname, 'workbench_reload_isolated.fixture.cjs')], {
      env, timeout: 60000, windowsHide: true, encoding: 'utf8',
    });
    if (child.error) throw child.error;
    assert.equal(child.status, 0, child.stdout + child.stderr);
    assert.match(child.stdout, /isolated reload complete/);
    console.log(child.stdout.trim());
  } finally {
    rmSync(profile, { recursive: true, force: true, maxRetries: 5, retryDelay: 100 });
  }
});

