import assert from 'node:assert/strict';
import test from 'node:test';

import { LatestSessionRestoreQueue } from '../node_modules/.cache/session-restore-queue/latestSessionRestoreQueue.mjs';

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

test('keeps only the latest queued target while one restore is in flight', async () => {
  const queue = new LatestSessionRestoreQueue();
  const firstStarted = deferred();
  const firstFinish = deferred();
  const calls = [];

  const first = queue.enqueue(async (isCurrent) => {
    calls.push('A:start');
    firstStarted.resolve();
    await firstFinish.promise;
    calls.push(`A:${isCurrent()}`);
    return isCurrent() ? 'applied' : 'superseded';
  });
  await firstStarted.promise;

  const queuedB = queue.enqueue(async () => {
    calls.push('B');
    return 'applied';
  });
  const queuedC = queue.enqueue(async () => {
    calls.push('C');
    return 'applied';
  });
  assert.equal(await queuedB, 'superseded', 'B must be dropped before it ever runs');

  firstFinish.resolve();
  assert.equal(await first, 'superseded');
  assert.equal(await queuedC, 'applied');
  assert.deepEqual(calls, ['A:start', 'A:false', 'C']);
});

test('invalidate cancels the queued target and stops an in-flight commit', async () => {
  const queue = new LatestSessionRestoreQueue();
  const release = deferred();
  const started = deferred();

  const running = queue.enqueue(async (isCurrent) => {
    started.resolve();
    await release.promise;
    return isCurrent() ? 'applied' : 'superseded';
  });
  await started.promise;
  const queued = queue.enqueue(async () => 'applied');
  queue.invalidate();
  assert.equal(await queued, 'superseded');

  release.resolve();
  assert.equal(await running, 'superseded');
  assert.equal(await queue.enqueue(async () => 'applied'), 'applied');
});

test('only the latest failure rejects; superseded failures resolve', async () => {
  const queue = new LatestSessionRestoreQueue();
  const release = deferred();
  const started = deferred();

  const running = queue.enqueue(async () => {
    started.resolve();
    await release.promise;
    throw new Error('stale failure');
  });
  await started.promise;
  const latest = queue.enqueue(async () => {
    throw new Error('latest failure');
  });
  release.resolve();

  assert.equal(await running, 'superseded');
  await assert.rejects(latest, /latest failure/);
  assert.equal(await queue.enqueue(async () => 'rejected'), 'rejected');
  assert.equal(await queue.enqueue(async () => 'applied'), 'applied');
});
