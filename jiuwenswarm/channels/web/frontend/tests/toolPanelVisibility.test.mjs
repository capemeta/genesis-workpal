import assert from 'node:assert/strict';
import test from 'node:test';

import {
  DEFAULT_FLOATING_CARD_HIDDEN,
  resolveFloatingCardHiddenOnToggle,
  resolveToolPanelDisplayState,
} from '../node_modules/.cache/tool-panel-visibility/toolPanelVisibility.mjs';

const baseInput = {
  mode: 'agent',
  panelExpanded: false,
  toolPanelHasContent: true,
  trajectoryTaskPanelAvailable: true,
  heartbeatPanelOpen: false,
  floatingCardHidden: DEFAULT_FLOATING_CARD_HIDDEN,
};

test('sending a message does not auto-open the floating overview card by default', () => {
  assert.equal(DEFAULT_FLOATING_CARD_HIDDEN, true);

  const initialEmptyState = resolveToolPanelDisplayState({
    ...baseInput,
    toolPanelHasContent: false,
    trajectoryTaskPanelAvailable: false,
  });
  assert.deepEqual(initialEmptyState, {
    isExpanded: false,
    shouldRenderPanel: false,
    chatHeaderPanelState: null,
  });

  // After sending a message, toolPanelHasContent becomes true, but the floating card stays hidden.
  const afterMessageSentState = resolveToolPanelDisplayState({
    ...baseInput,
    toolPanelHasContent: true,
    trajectoryTaskPanelAvailable: true,
  });
  assert.deepEqual(afterMessageSentState, {
    isExpanded: false,
    shouldRenderPanel: false,
    chatHeaderPanelState: null,
  });
});

test('collapsing the expanded detail panel keeps the floating overview card closed when it was originally closed', () => {
  let floatingCardHidden = true;

  // Open detail panel from header toggle while floating card is closed.
  floatingCardHidden = resolveFloatingCardHiddenOnToggle(floatingCardHidden, true, 'agent');
  assert.equal(floatingCardHidden, true);

  const expandedState = resolveToolPanelDisplayState({
    ...baseInput,
    panelExpanded: true,
    floatingCardHidden,
  });
  assert.deepEqual(expandedState, {
    isExpanded: true,
    shouldRenderPanel: true,
    chatHeaderPanelState: true,
  });

  // Collapse detail panel via ExpandedPanel collapse button.
  const collapsedState = resolveToolPanelDisplayState({
    ...baseInput,
    panelExpanded: false,
    floatingCardHidden,
  });
  assert.deepEqual(collapsedState, {
    isExpanded: false,
    shouldRenderPanel: false,
    chatHeaderPanelState: null,
  });
});

test('collapsing the expanded detail panel restores the floating overview card when it was originally open', () => {
  let floatingCardHidden = false;

  // Open detail panel while floating card is open.
  floatingCardHidden = resolveFloatingCardHiddenOnToggle(floatingCardHidden, true, 'team');
  assert.equal(floatingCardHidden, false);

  const expandedState = resolveToolPanelDisplayState({
    ...baseInput,
    mode: 'team',
    panelExpanded: true,
    floatingCardHidden,
  });
  assert.deepEqual(expandedState, {
    isExpanded: true,
    shouldRenderPanel: true,
    chatHeaderPanelState: true,
  });

  // Collapse detail panel -> floating card re-opens.
  const collapsedState = resolveToolPanelDisplayState({
    ...baseInput,
    mode: 'team',
    panelExpanded: false,
    floatingCardHidden,
  });
  assert.deepEqual(collapsedState, {
    isExpanded: false,
    shouldRenderPanel: true,
    chatHeaderPanelState: false,
  });
});

test('toggling overview explicitly opens or hides the floating card', () => {
  // From expanded panel with floating card previously closed -> click overview button (false).
  const afterShowOverview = resolveFloatingCardHiddenOnToggle(true, false, 'agent');
  assert.equal(afterShowOverview, false);
  assert.deepEqual(
    resolveToolPanelDisplayState({
      ...baseInput,
      panelExpanded: false,
      floatingCardHidden: afterShowOverview,
    }),
    {
      isExpanded: false,
      shouldRenderPanel: true,
      chatHeaderPanelState: false,
    },
  );

  // Click overview button again (null) -> hide floating card.
  const afterHideOverview = resolveFloatingCardHiddenOnToggle(afterShowOverview, null, 'agent');
  assert.equal(afterHideOverview, true);
  assert.deepEqual(
    resolveToolPanelDisplayState({
      ...baseInput,
      panelExpanded: false,
      floatingCardHidden: afterHideOverview,
    }),
    {
      isExpanded: false,
      shouldRenderPanel: false,
      chatHeaderPanelState: null,
    },
  );
});

test('auto_harness mode keeps floating-only toggle semantics and never expands', () => {
  const hiddenAfterToggle = resolveFloatingCardHiddenOnToggle(true, true, 'auto_harness');
  assert.equal(hiddenAfterToggle, false);
  assert.deepEqual(
    resolveToolPanelDisplayState({
      ...baseInput,
      mode: 'auto_harness',
      panelExpanded: true,
      floatingCardHidden: hiddenAfterToggle,
    }),
    {
      isExpanded: false,
      shouldRenderPanel: true,
      chatHeaderPanelState: false,
    },
  );
});

test('heartbeat panel suppresses both expanded and floating tool panel views', () => {
  assert.deepEqual(
    resolveToolPanelDisplayState({
      ...baseInput,
      panelExpanded: true,
      heartbeatPanelOpen: true,
      floatingCardHidden: true,
    }),
    {
      isExpanded: false,
      shouldRenderPanel: false,
      chatHeaderPanelState: null,
    },
  );
});
