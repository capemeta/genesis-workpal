'use strict';

const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const { createNetworkRingCollector } = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');

const origin = 'https://example.test';
const version = { observation_version: 1 };

function fixture(ring = createNetworkRingCollector(new Set([origin])), target = 'b') {
  const page = new EventEmitter();
  const frame = {};
  page.mainFrame = () => frame;
  page.isClosed = () => false;
  page.url = () => origin + '/main';
  ring.attachPage(page, target);
  const state = ring.observationFor(target);
  const ctx = {
    target, ring, current: () => state === ring.observationFor(target),
    profile: async apis => ({ apis, page_state: 'ready' }), taps: async () => [],
  };
  const list = args => state.read('workbench_list_apis', { ...version, ...args }, ctx);
  const profile = args => state.read('workbench_page_profile', { ...version, ...args }, ctx);
  const pair = async args => {
    const p = await profile(args);
    const result = await list({ ...args, observation_id: p.observation.observation_id });
    assert.deepEqual(result.observation, p.observation);
    return result;
  };
  function begin(path, root = frame, method = 'GET') {
    const request = { method: () => method, url: () => origin + path, frame: () => root, resourceType: () => 'xhr' };
    page.emit('request', request);
    return request;
  }
  async function respond(request, body = { rows: [{ id: 1 }], total: 1 }) {
    await page.listeners('response')[0]({
      request: () => request, url: request.url, status: () => 200,
      headers: () => ({ 'content-type': 'application/json' }),
      text: async () => JSON.stringify(await body),
    });
  }
  return { page, ctx, frame, list, profile, pair, begin, respond, ring };
}

module.exports = { fixture, origin, version };
