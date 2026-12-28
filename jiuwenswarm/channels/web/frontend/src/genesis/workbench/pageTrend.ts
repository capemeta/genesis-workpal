export type WorkbenchChartType = 'line' | 'bar' | 'horizontal_bar' | 'donut' | 'pie' | 'stacked_bar';
export type WorkbenchChartView = WorkbenchChartType | 'table';

export interface WorkbenchChartCoverage {
  status: 'complete' | 'partial' | 'unknown';
  channel: string;
  sourceKind: string;
  capturedPages: number;
  capturedRows: number;
  expectedRows?: number;
  reason?: string;
}

export interface WorkbenchChartCategory {
  label: string | null;
  value: number;
  count: number;
  percent?: number;
}

export interface WorkbenchPageTrend {
  chartType?: WorkbenchChartType;
  title?: string;
  dateColumn?: string;
  unit?: 'day' | 'week' | 'month' | 'quarter';
  groupColumn?: string;
  metric?: 'count' | 'sum' | 'avg' | 'min' | 'max' | 'ratio';
  valueColumn?: string;
  rowCount: number;
  excludedCount: number;
  total?: number;
  percentDecimals?: number;
  coverage?: WorkbenchChartCoverage;
  supportedViews?: WorkbenchChartView[];
  points?: Array<{ period: string; count: number }>;
  grouping?: {
    column: string;
    series: Array<{ label: string | null; counts: Array<number | null> }>;
  };
  categories?: WorkbenchChartCategory[];
}
