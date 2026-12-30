/** The collapsed floating overview card stays hidden until the user explicitly opens it. */
export const DEFAULT_FLOATING_CARD_HIDDEN = true;

export interface ToolPanelDisplayStateInput {
  mode: string;
  panelExpanded: boolean;
  toolPanelHasContent: boolean;
  trajectoryTaskPanelAvailable: boolean;
  heartbeatPanelOpen: boolean;
  /** Whether the collapsed floating overview card is hidden. */
  floatingCardHidden: boolean;
}

export interface ToolPanelDisplayState {
  /** Whether the full split-pane detail panel is expanded. */
  isExpanded: boolean;
  /** Whether `<ToolPanel />` should mount (for either the expanded panel or the floating card). */
  shouldRenderPanel: boolean;
  /**
   * Tri-state value consumed by ChatPanel header controls:
   * - `true`: expanded detail panel is open
   * - `false`: floating overview card is open
   * - `null`: both expanded detail panel and floating overview card are closed
   */
  chatHeaderPanelState: boolean | null;
}

/**
 * Resolves right-side ToolPanel visibility so expanding or collapsing the detail
 * panel does not overwrite whether the floating overview card was open or closed.
 */
export function resolveToolPanelDisplayState(
  input: ToolPanelDisplayStateInput,
): ToolPanelDisplayState {
  const isExpanded =
    input.mode !== 'auto_harness' &&
    input.panelExpanded &&
    input.toolPanelHasContent &&
    !input.heartbeatPanelOpen;

  const shouldRenderPanel =
    (isExpanded || !input.floatingCardHidden) &&
    input.trajectoryTaskPanelAvailable &&
    !input.heartbeatPanelOpen;

  const chatHeaderPanelState: boolean | null = isExpanded
    ? true
    : input.floatingCardHidden
      ? null
      : false;

  return {
    isExpanded,
    shouldRenderPanel,
    chatHeaderPanelState,
  };
}

/**
 * Resolves the next `floatingCardHidden` flag for a right-panel toggle request.
 *
 * - `null`: hide both the expanded panel and the floating overview card.
 * - `false`: explicitly open the floating overview card.
 * - `true`: open the expanded detail panel while preserving the previous
 *   floating overview card state (except in `auto_harness`, which only has the
 *   floating card).
 */
export function resolveFloatingCardHiddenOnToggle(
  currentHidden: boolean,
  requestedExpanded: boolean | null,
  mode: string,
): boolean {
  if (requestedExpanded === null) return true;
  if (requestedExpanded === false) return false;
  return mode === 'auto_harness' ? false : currentHidden;
}
