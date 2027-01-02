'use strict';

// Node --require probe. Delegate to the real MCP navigation functions and compare references
// inside the wrapper process, where a URL or a target ID alone cannot prove Page continuity.
const fs = require('node:fs');
const nav = require('../../../jiuwenswarm/channels/desktop/electron/workbench_nav/index.cjs');
const trace = process.env.WORKPAL_NAV_TEST_PROOF;
if (!trace) throw new Error('Missing isolated proof path');
let first;
let action;
for (const name of ['scan', 'act', 'verify']) {
  const original = nav[name];
  nav[name] = async (page, args, ctx) => {
    const context = page.context();
    const browser = context.browser();
    const frame = page.mainFrame();
    first ||= { page, context, browser, frame, target: ctx.targetKey };
    const before = page.url();
    const result = await original(page, args, ctx);
    if (name === 'act') action = { id: result.action_id, expected: JSON.stringify(args.expected) };
    fs.appendFileSync(trace, JSON.stringify({
      name, samePage: first.page === page, sameFrame: first.frame === frame,
      sameConnection: first.context === context && first.browser === browser && browser?.isConnected(),
      sameTarget: first.target === ctx.targetKey, before, after: page.url(),
      replaced: result.effect?.doc_replaced === true,
      via: result.via,
      bound: name !== 'verify' || Boolean(action?.id && action.id === args.action_id && result.action_id === action.id &&
        action.expected === JSON.stringify(args.expected)),
      error: result.error, reason: result.reason,
    }) + '\n');
    return result;
  };
}
