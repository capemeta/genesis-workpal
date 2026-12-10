import type { WorkbenchStepChannel, WorkbenchStepTraceItem } from './types';

const API_STEP_TYPES = new Set([
  'list_apis',
  'read_api_data',
  'fetch_paginated',
  'capture_api',
  'workbench_list_apis',
  'workbench_export_api_data',
  'workbench_capture_api_dataset',
  'workbench_capture_api',
  'workbench_fetch_paginated_api',
]);

const PYTHON_STEP_TYPES = new Set([
  'aggregate_dataset',
  'render_chart',
  'generate_report',
  'export_excel',
  'run_transform',
  'workbench_analyze_dataset',
  'workbench_inspect_dataset',
  'workbench_query_datasets',
  'workbench_render_chart',
  'workbench_generate_word_report',
  'workbench_import_downloaded_file',
  'workbench_export_excel',
  'workbench_reconcile_datasets',
  'workbench_generate_reconciliation_reports',
]);

const BROWSER_UI_STEP_TYPES = new Set([
  // Client-side step planner & automation primitives
  'click',
  'navigate',
  'fill',
  'select',
  'scroll',
  'switch_tab',
  'go_back',
  'capture_screenshot',
  'inspect_page',
  'extract_table',
  // Playwright / Workbench browser MCP tools
  'browser_click',
  'browser_navigate',
  'browser_navigate_back',
  'browser_type',
  'browser_fill_form',
  'browser_select_option',
  'browser_press_key',
  'browser_hover',
  'browser_drag',
  'browser_file_upload',
  'browser_handle_dialog',
  'browser_take_screenshot',
  'browser_snapshot',
  'browser_tabs',
  'browser_resize',
  'browser_mouse_click_xy',
  'browser_mouse_move_xy',
  'browser_mouse_drag_xy',
  'browser_mouse_wheel',
  'workbench_switch_target',
  'workbench_browser_snapshot',
  'workbench_inspect_page',
  'workbench_visual_inspect',
  'workbench_frame_click',
  'workbench_capture_visible_table',
  'workbench_read_visible_table',
]);

function normalizeStepType(stepType?: string | null): string {
  const clean = String(stepType || '').trim().toLowerCase();
  if (!clean) return '';
  const sepIndex = clean.lastIndexOf('__');
  return sepIndex >= 0 ? clean.slice(sepIndex + 2) : clean;
}

/**
 * Resolve the execution channel badge strictly from a known step/tool type.
 * Returns undefined for ambiguous, wait/control-flow, or non-browser tools
 * so we never mislabel them as browser UI operations.
 */
export function resolveWorkbenchStepChannel(stepType?: string | null): WorkbenchStepChannel | undefined {
  const normalized = normalizeStepType(stepType);
  if (!normalized) return undefined;
  if (API_STEP_TYPES.has(normalized)) return 'API';
  if (PYTHON_STEP_TYPES.has(normalized)) return 'Python';
  if (BROWSER_UI_STEP_TYPES.has(normalized)) return 'UI';
  return undefined;
}

/**
 * Resolve the channel pill to display for a trace item, ensuring historical or
 * fallback-tagged items only show a UI badge when their step type is a verified
 * browser UI operation.
 */
export function resolveWorkbenchTraceDisplayChannel(
  item: Pick<WorkbenchStepTraceItem, 'type' | 'channel'>,
): WorkbenchStepChannel | undefined {
  const normalizedType = normalizeStepType(item.type);
  if (normalizedType) {
    return resolveWorkbenchStepChannel(normalizedType);
  }
  return item.channel === 'API' || item.channel === 'Python' ? item.channel : undefined;
}
