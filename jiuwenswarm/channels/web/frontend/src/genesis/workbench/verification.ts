import i18n from '../../i18n';
import {
  DEFAULT_PERCENT_DECIMALS,
  compareExactDecimal,
  computeRowShares,
  isPercentDecimals,
  parseExactDecimal,
  scalarCodepointOrder,
  type ExactDecimal,
} from './percentMath';
import type { DraftTrial, FlowRef, TaskDraft, VerifiedInput } from './workbenchApi';

type Binding = {
  app_id: string;
  tab_id: string;
  url: string;
  scope_digest: string;
  scope_values: Record<string, string>;
  grain: string;
  key_path: string;
};

export type MetricDefinition = Record<string, string | number>;

export type TaskContract = {
  version: 2;
  sources: Binding[];
  metrics: Array<MetricDefinition>;
  comparisons: Array<Record<string, string>>;
  formats: string[];
  charts: boolean;
  detail_schema?: string;
};

type Verdict = {
  outcome: 'completed' | 'observed' | 'reply' | 'incomplete';
  text: string;
  candidate?: TaskContract;
  collections?: import('./collectionPresentation').ReceiptCollections;
};
type Context = {
  turnId?: string;
  digest?: string;
  files: Map<string, string>;
  charts: string[];
  hasActivity: boolean;
  artifactCount: number;
};

const digest = /^[a-f0-9]{64}$/;
const dataset = /^ds_[a-f0-9]{32}$/;
const record = (value: unknown): value is Record<string, unknown> =>
  !!value && typeof value === 'object' && !Array.isArray(value);
const strings = (value: unknown): value is Record<string, string> =>
  record(value) && Object.values(value).every((v) => typeof v === 'string');
const metricRecord = (value: unknown): value is MetricDefinition =>
  record(value) && Object.entries(value).every(([k, v]) =>
    k === 'percent_decimals' ? isPercentDecimals(v) : typeof v === 'string');
export type TaskPlan = {
  version: 3;
  intent_digest: string;
  draft_id?: string;
  pin?: { flow_ref: FlowRef; entry_id: string | null; entry_digest: string; activation_id: string | null;
    calendar?: { time_zone: string; business_date: string;
      ranges: Record<string, { period: 'previous_month' | 'previous_day'; start: string; end_exclusive: string }> };
    coverage: Array<{ goal_id: string; kind: string; step_ids: string[]; evidence: string }> };
  activation_id?: string;
  read_contract?: TaskContract;
  token: string;
  original: string;
  intent: {
    context?: string[];
    goals: Array<{ kind?: string; quote: string; metric?: MetricDefinition }>;
    exclusions: string[];
    sources: Array<{ kind: string; tab_id?: string; server?: string; tool?: string; arguments?: Record<string, unknown>; path?: string[] }>;
  };
};

function validFlowRef(value: unknown): value is FlowRef {
  return record(value) && validDigest(value.namespace) && validDigest(value.definition_digest) &&
    typeof value.task_id === 'string' && /^task_[a-f0-9]{48}$/.test(value.task_id) &&
    typeof value.revision === 'number' && Number.isSafeInteger(value.revision) && value.revision > 0;
}

export function pinnedRead(draft: TaskDraft) {
  return validFlowRef(draft.flow_ref) && draft.definition?.schema_version === 2 &&
    draft.definition.purpose === 'verified' && Array.isArray(draft.definition.steps) && draft.definition.steps.length > 0;
}

export function parseTaskPlan(raw: unknown, original: string): TaskPlan | undefined {
  if (!record(raw) || raw.version !== 3 || !validDigest(raw.intent_digest) || typeof raw.token !== 'string' || !/^[a-f0-9]{32}$/.test(raw.token) ||
    raw.original !== original || !record(raw.intent) || raw.intent.route !== 'data') return;
  const { goals, exclusions, sources } = raw.intent;
  if (!Array.isArray(goals) || !goals.length || goals.length > 16 ||
    !goals.every((g) => record(g) && typeof g.quote === 'string' && g.quote && original.includes(g.quote) &&
      (g.metric === undefined || metricRecord(g.metric))) ||
    !Array.isArray(exclusions) || !exclusions.every((x) => typeof x === 'string' && original.includes(x)) ||
    !Array.isArray(sources) || !sources.length || sources.length > 2 ||
    !sources.every((s) => record(s) && (s.kind === 'mcp'
      ? sources.length === 1 && typeof s.server === 'string' && typeof s.tool === 'string' && record(s.arguments) &&
        Array.isArray(s.path) && s.path.every((part) => typeof part === 'string')
      : s.kind === 'api' && typeof s.tab_id === 'string'))) return;
  const plan = raw.read_contract;
  if (raw.activation_id !== undefined && (!raw.draft_id || typeof raw.activation_id !== 'string' ||
      !/^[a-f0-9]{32}$/.test(raw.activation_id))) return;
  if (raw.draft_id !== undefined && (typeof raw.draft_id !== 'string' || !/^wbd_[a-f0-9]{64}$/.test(raw.draft_id) ||
      !validPlan(plan) || raw.intent.full_scope !== true)) return;
  if (raw.draft_id ? !record(raw.pin) || !validFlowRef(raw.pin.flow_ref) || !validDigest(raw.pin.entry_digest) ||
      raw.pin.activation_id !== (raw.activation_id ?? null) || (raw.pin.entry_id !== null && (!raw.activation_id ||
        typeof raw.pin.entry_id !== 'string' || !/^[a-z][a-z0-9_]{0,62}$/.test(raw.pin.entry_id))) : raw.pin !== undefined) return;
  if (record(raw.pin)) {
    const calendar = raw.pin.calendar;
    if (calendar !== undefined) {
      const date = /^\d{4}-\d{2}-\d{2}$/;
      if (!record(calendar) || typeof calendar.time_zone !== 'string' || !calendar.time_zone.trim() ||
          typeof calendar.business_date !== 'string' || !date.test(calendar.business_date) ||
          !record(calendar.ranges) || !Object.keys(calendar.ranges).length) return;
      for (const [id, range] of Object.entries(calendar.ranges)) {
        const metric = goals[Number(id.slice(1)) - 1]?.metric;
        if (!/^g[1-9]\d?$/.test(id) || !metric || !record(range) ||
            (range.period !== 'previous_day' && range.period !== 'previous_month') ||
            typeof range.start !== 'string' || typeof range.end_exclusive !== 'string' ||
            !date.test(range.start) || !date.test(range.end_exclusive) || range.start >= range.end_exclusive ||
            metric.from_date !== range.start || metric.until_date !== range.end_exclusive) return;
      }
    }
    const rows = raw.pin.coverage;
    if (!Array.isArray(rows) || rows.length !== goals.length || !rows.every((row, i) =>
      record(row) && row.goal_id === 'g' + (i + 1) && typeof row.kind === 'string' && row.kind === goals[i].kind &&
      row.evidence === row.goal_id + '.' + row.kind && Array.isArray(row.step_ids) && row.step_ids.length > 0 &&
      row.step_ids.every((step) => typeof step === 'string' && /^[a-z][a-z0-9_]{0,62}$/.test(step)))) return;
  }
  if (raw.draft_id && sources[0].kind === 'api') {
    if (!validPlan(plan) || sources.length !== plan.sources.length ||
        !sources.every((item, i) => item.kind === 'api' && item.tab_id === plan.sources[i].tab_id &&
          item.record_key === plan.sources[i].key_path && canonical(item.scope_filters) === canonical(plan.sources[i].scope_values)) ||
        canonical(goals.filter((g) => g.metric).map((g) => g.metric)) !==
          canonical(plan.metrics.map(({ input_unit, measure_unit, field_paths, ...m }) => m)) ||
        canonical(goals.flatMap((g) => g.comparisons ?? [])) !== canonical(plan.comparisons.map(({ field_paths, ...c }) => c)) ||
        canonical(goals.map((g) => g.kind).filter((k) => ['docx','xlsx','pptx'].includes(k)).sort()) !== canonical(plan.formats) ||
        plan.charts !== goals.some((g) => g.kind === 'chart')) return;
  } else if (plan !== undefined) {
    const source = sources[0];
    if (source.kind !== 'mcp' || raw.intent.full_scope !== true || canonical(source.path) !== '["items"]' ||
        !validPlan(plan) || plan.sources.length !== 1 || plan.comparisons.length || plan.detail_schema !== undefined) return;
    const binding = plan.sources[0];
    const prefix = 'mcp://' + source.server + '/' + source.tool + '/';
    const scope = Object.fromEntries(Object.entries(source.arguments).map(([k, v]) => [k, String(v)]));
    const metrics = goals.filter((g) => g.kind === 'metric').map((g) => g.metric);
    const formats = goals.map((g) => g.kind).filter((kind) => kind === 'xlsx' || kind === 'docx').sort();
    if (!binding.url.startsWith(prefix) || !validDigest(binding.url.slice(prefix.length)) ||
        canonical(binding.scope_values) !== canonical(scope) || !metrics.length ||
        canonical(formats) !== canonical(plan.formats) || plan.charts !== goals.some((g) => g.kind === 'chart') ||
        canonical(metrics) !== canonical(plan.metrics.map(({ input_unit, measure_unit, ...metric }) => metric))) return;
  }
  return raw as TaskPlan;
}

export function draftFields(intent: TaskPlan['intent'], contract: TaskContract) {
  const resolved = new Map<string, unknown>();
  intent.sources.forEach((source, index) => {
    const scope = source.arguments ?? contract.sources[index].scope_values;
    for (const [key, value] of Object.entries(scope)) resolved.set('s' + (index + 1) + '.' + key, value);
  });
  intent.goals.forEach(({ metric }, index) => {
    for (const key of ['from_date', 'until_date']) {
      if (metric?.[key]) resolved.set('g' + (index + 1) + '.' + key, metric[key]);
    }
  });
  return resolved;
}

export function matchesSavedDraft(saved: TaskDraft, source: VerifiedInput, name: string, fixed: string[],
  periods: Record<string, string> = {}, zone = 'UTC') {
  const d = saved.summary;
  if ((d.time_zone ?? 'UTC') !== zone) return false;
  const { intent, contract } = source;
  if (saved.status !== 'draft' || saved.runnable !== false || !/^wbd_[a-f0-9]{64}$/.test(saved.draft_id) ||
      !pinnedRead(saved) || d.destination !== 'local' || d.name !== name || d.detail_schema !== contract.detail_schema ||
      canonical(d.context) !== canonical(intent.context ?? []) || canonical(d.exclusions) !== canonical(intent.exclusions) ||
      d.sources.length !== contract.sources.length || !d.sources.every((s, i) => {
        const binding = contract.sources[i];
        const reader = intent.sources[i];
        return s.kind === reader.kind && s.server === reader.server && s.tool === reader.tool &&
          s.app_id === binding.app_id && s.grain === binding.grain && s.key_path === binding.key_path;
      })) return false;
  const fields = draftFields(intent, contract);
  for (const p of d.parameters) {
    const value = fields.get(p.target);
    const type = p.target.startsWith('g') ? 'date' : typeof value === 'number' ? 'integer' : typeof value;
    const period = periods[p.target.split('.')[0]];
    const mode = period ? 'relative_date' : fixed.includes(p.target) ? 'fixed' : 'ask';
    if (!fields.delete(p.target) || p.type !== type || p.mode !== mode || p.period !== period || p.choices ||
        p.value !== (p.mode === 'fixed' ? value : undefined)) return false;
  }
  let index = 0;
  return !fields.size && d.goals.length === intent.goals.length && d.goals.every((goal, i) => {
    if (goal.kind !== intent.goals[i].kind) return false;
    if (goal.kind === 'compare') return canonical(goal.comparisons) === canonical(contract.comparisons);
    if (goal.kind !== 'metric') return true;
    const { from_date, until_date, ...metric } = contract.metrics[index++];
    return canonical(goal.metric) === canonical(metric);
  });
}

export function matchesDraftTrial(plan: TaskPlan | undefined, trial?: DraftTrial) {
  if (!trial) return !plan?.draft_id;
  if (!plan?.read_contract || plan.draft_id !== trial.draft_id || plan.activation_id !== trial.activation_id ||
      !plan.pin || canonical(plan.pin.flow_ref) !== canonical(trial.flow_ref) ||
      plan.pin.entry_id !== (trial.entry_id ?? null) ||
      (trial.entry_id ? plan.pin.entry_digest !== trial.entry_key : trial.entry_key !== undefined)) return false;
  const resolved = draftFields(plan.intent, plan.read_contract);
  return Object.entries(trial.values).every(([key, value]) => resolved.has(key) && resolved.get(key) === value);
}

const validDigest = (value: unknown) => typeof value === 'string' && digest.test(value);

function canonical(value: unknown): string {
  if (Array.isArray(value)) return '[' + value.map(canonical).join(',') + ']';
  if (!record(value)) return JSON.stringify(value);
  return '{' + Object.keys(value).sort(scalarCodepointOrder).map((k) => JSON.stringify(k) + ':' + canonical(value[k])).join(',') + '}';
}

export function sameReadDefinition(base: TaskDraft, saved: TaskDraft) {
  const { name, teaching, ...definition } = saved.summary;
  const { name: previousName, ...original } = base.summary;
  return !!teaching && pinnedRead(saved) && saved.draft_id !== base.draft_id &&
    saved.flow_ref.definition_digest === base.flow_ref.definition_digest &&
    canonical(saved.definition) === canonical(base.definition) && canonical(definition) === canonical(original);
}

export async function contractDigest(plan: unknown): Promise<string> {
  const bytes = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(canonical(plan)));
  return [...new Uint8Array(bytes)].map((v) => v.toString(16).padStart(2, '0')).join('');
}

function validPlan(plan: unknown): plan is TaskContract {
  return record(plan) && plan.version === 2 && typeof plan.charts === 'boolean' &&
    Array.isArray(plan.sources) && plan.sources.length > 0 && plan.sources.length <= 2 &&
    plan.sources.every((s) => record(s) && strings(s.scope_values) && validDigest(s.scope_digest) &&
      [s.app_id, s.tab_id, s.url, s.grain, s.key_path].every((v) => typeof v === 'string' && v.length > 0)) &&
    Array.isArray(plan.metrics) && plan.metrics.every(metricRecord) && Array.isArray(plan.comparisons) &&
    plan.comparisons.every(strings) && Array.isArray(plan.formats) &&
    plan.formats.every((v) => ['docx', 'xlsx', 'pptx'].includes(v));
}

function matches(
  data: Record<string, unknown>, plan: TaskContract, ctx: Context,
  sources: Record<string, unknown>[], facts: Record<string, unknown>[],
): boolean {
  if (!validPlan(plan) || sources.length !== plan.sources.length ||
      facts.length !== (plan.comparisons.length ? 1 : plan.metrics.length)) return false;
  const ordered = plan.sources.map((s) => sources.find((r) => canonical(r.binding) === canonical(s)));
  if (ordered.some((s) => !s || !validDigest(s.digest)) || new Set(ordered).size !== ordered.length) return false;
  const ids = ordered.map((r) => r?.dataset_id);
  const hashes = ordered.map((r) => r?.digest);
  if (!facts.length && (!validDigest(plan.detail_schema) ||
      sources.some((s) => s.field_status !== 'complete' || s.schema_digest !== plan.detail_schema))) return false;
  const definitions = plan.comparisons.length ? [plan.comparisons] : plan.metrics;
  const expected = new Set(definitions.map(canonical));
  for (const fact of facts) {
    if (!expected.delete(canonical(fact.definition)) || !validDigest(fact.digest) ||
        canonical(fact.inputs) !== canonical(ids) || canonical(fact.input_digests) !== canonical(hashes)) return false;
    if (plan.comparisons.length) {
      if (fact.metric !== 'reconciliation' ||
          canonical(fact.comparisons) !== canonical(plan.comparisons.map((v) => v.left))) return false;
    } else {
      const def = fact.definition;
      if (!metricRecord(def) || def.metric !== fact.metric || def.value_column !== (fact.field ?? undefined) ||
          def.group_column !== (fact.group ?? undefined) || def.measure_unit !== (fact.unit ?? undefined) ||
          typeof fact.total !== 'string' || !/^-?\d+(?:\.\d+)?(?:e[+-]?\d+)?$/i.test(fact.total)) return false;
    }
  }
  const results = facts.length ? facts.map((r) => r.dataset_id) : ids;
  if (!Array.isArray(data.charts) || !Array.isArray(data.deliveries) ||
      ctx.artifactCount !== data.deliveries.length || ctx.files.size !== ctx.artifactCount ||
      canonical([...ctx.charts].sort()) !== canonical(data.charts) ||
      data.charts.some((id) => !results.includes(id))) return false;
  const files = new Map(ctx.files);
  const plotted = new Set(plan.formats.includes('docx') ? [] : ctx.charts);
  const pending = new Set(plan.formats.flatMap((fmt) => results.map((id) => fmt + '/' + id)));
  for (const item of data.deliveries) {
    if (!item || !plan.formats.includes(item.format) || typeof item.ref !== 'string' ||
        !item.ref.toLowerCase().endsWith('.' + item.format) || !validDigest(item.sha256) ||
        files.get(item.ref) !== item.sha256 || !files.delete(item.ref) ||
        !Array.isArray(item.dataset_ids) || !item.dataset_ids.length || !Array.isArray(item.embedded)) return false;
    for (const id of item.dataset_ids) {
      if (!results.includes(id)) return false;
      pending.delete(item.format + '/' + id);
    }
    for (const id of item.embedded) {
      if (item.format !== 'docx' || !item.dataset_ids.includes(id)) return false;
      plotted.add(id);
    }
  }
  const chartable = facts
    .filter((fact) => {
      const def = record(fact.definition) ? fact.definition : null;
      return Boolean(fact.group || (def && typeof def.time_bucket === 'string' && def.time_bucket));
    })
    .map((fact) => fact.dataset_id);
  const expectedCharts = chartable.length ? chartable : results;
  return !pending.size && (plan.charts ? expectedCharts.every((id) => plotted.has(String(id))) : plotted.size === 0);
}

function escapeMarkdownCell(value: string): string {
  return value.replace(/\r?\n/g, ' ').replace(/\|/g, '\\|').trim();
}

function parseFiniteNumber(value: unknown): number | null {
  if (typeof value !== 'string' && typeof value !== 'number') return null;
  const raw = String(value).trim();
  if (!/^-?\d+(?:\.\d+)?(?:e[+-]?\d+)?$/i.test(raw)) return null;
  const parsed = Number(raw);
  return Number.isFinite(parsed) ? parsed : null;
}

export function verificationSummary(raw: unknown, answer: string, requested?: TaskContract, ctx?: Context): Verdict {
  const invalid: Verdict = { outcome: 'incomplete', text: i18n.t('workbenchVerification.unmet') };
  if (!record(raw) || raw.version !== 2 || !Array.isArray(raw.missing) ||
      !Array.isArray(raw.facts) || !Array.isArray(raw.sources)) return invalid;
  if (raw.missing.length) {
    const gaps = raw.missing.filter((code) => ['scope', 'execution', 'chart', 'metric', 'docx', 'xlsx', 'pptx'].includes(code));
    const goals = raw.goals;
    const pending = Array.isArray(goals) ? raw.missing.flatMap((code) => {
      if (typeof code !== 'string' || !/^goal:[1-9]\d?$/.test(code)) return [];
      const quote = goals[Number(code.slice(5)) - 1];
      return typeof quote === 'string' ? [quote] : [];
    }) : [];
    return { ...invalid, text: [invalid.text, ...pending, ...gaps.map((code) => i18n.t(`workbenchVerification.missing.${code}`))].join(' · ') };
  }
  if (!ctx?.turnId || raw.turn_id !== ctx.turnId) return invalid;
  if (raw.status === 'reply' && !requested && (!ctx.hasActivity || raw.advice_only === true) && answer.trim() &&
      !raw.sources.length && !raw.facts.length && !ctx.artifactCount && !ctx.charts.length) {
    return { outcome: 'reply', text: answer.trim() };
  }
  const verified = raw.status === 'verified';
  if (verified !== !!requested || (!verified && raw.status !== 'observed')) return invalid;
  const rawSqlSummaries = Array.isArray(raw.sql_summaries) ? raw.sql_summaries : [];
  if (!verified && !raw.sources.length && !raw.facts.length && !rawSqlSummaries.length) {
    if (raw.verified_empty === true && raw.item_count === 0 && raw.total_count === 0 && !ctx.artifactCount) {
      return { outcome: 'observed', text: i18n.t('workbenchVerification.emptyScope') };
    }
    const hostSummary = typeof raw.host_summary === 'string' ? raw.host_summary.trim() : '';
    return {
      outcome: 'observed',
      text: hostSummary || i18n.t('workbenchVerification.actionObservedDetail'),
    };
  }
  const seen = new Set<string>();
  for (const item of [...raw.sources, ...raw.facts]) {
    if (!record(item) || typeof item.dataset_id !== 'string' || !dataset.test(item.dataset_id) ||
        seen.has(item.dataset_id)) return invalid;
    seen.add(item.dataset_id);
  }
  const heading = i18n.t(verified ? 'workbenchVerification.verified' : 'workbenchVerification.observed').replace(/[：:]\s*$/, '');
  const sections = [`### ${heading}`];
  const sourceBlocks: string[] = [];
  for (const source of raw.sources) {
    if (!Number.isSafeInteger(source.rows) || source.rows < 0 || !Array.isArray(source.filters) ||
        !record(source.binding) || source.app !== source.binding.app_id || source.url !== source.binding.url) return invalid;
    const values = source.binding.scope_values;
    if (strings(values) && canonical(Object.keys(values).sort()) !== canonical([...source.filters].sort())) return invalid;
    const filters = strings(values) ? Object.entries(values).map(([key, value]) => key + ' = ' + JSON.stringify(value)) : [];
    const appLabel = typeof source.app_name === 'string' && source.app_name.trim() ? source.app_name.trim() : source.app;
    const rowsLabel = i18n.t('workbenchVerification.rows', { count: source.rows });
    const scopeLabel = filters.length
      ? filters.join(' · ')
      : i18n.t(values ? 'workbenchVerification.noFilters' : 'workbenchVerification.hidden');
    sourceBlocks.push(`> **${escapeMarkdownCell(String(appLabel))}** · **${rowsLabel}**  \n> ${scopeLabel}`);
  }
  if (sourceBlocks.length) sections.push(sourceBlocks.join('\n\n'));
  for (const fact of raw.facts) {
    if (typeof fact.metric !== 'string' || !Array.isArray(fact.comparisons)) return invalid;
    const metricLabel = i18n.t(`workbenchVerification.metric.${fact.metric}`);
    const fieldLabel = typeof fact.field_label === 'string' && fact.field_label.trim() ? fact.field_label.trim() : fact.field;
    const groupLabel = typeof fact.group_label === 'string' && fact.group_label.trim() ? fact.group_label.trim() : fact.group;
    const unitLabel = typeof fact.unit === 'string' && fact.unit.trim() ? fact.unit.trim() : '';
    const valueText = [fact.total, unitLabel].filter(Boolean).join(' · ');
    const ratioDetail = fact.denominator != null ? ` (${fact.numerator} / ${fact.denominator})` : '';
    const hasTimeBucket = Boolean(record(fact.definition) && fact.definition.time_bucket);
    const hasBreakdown = Boolean(fact.group || hasTimeBucket);

    if (!hasBreakdown) {
      const titleParts = [metricLabel, fieldLabel, ...fact.comparisons].filter(Boolean).join(' · ');
      const suffix = valueText ? `：**${valueText}**${ratioDetail}` : ratioDetail;
      sections.push(`- **${titleParts}**${suffix}`);
      continue;
    }

    const breakdown = fact.breakdown;
    if (!record(breakdown) || !Array.isArray(breakdown.items) || typeof breakdown.count !== 'number' ||
        !Number.isSafeInteger(breakdown.count) || breakdown.count < 0 ||
        breakdown.items.length !== Math.min(100, breakdown.count) ||
        (breakdown.count > 100 && verified && !requested?.formats.includes('xlsx'))) return invalid;

    const headerMeta = [metricLabel, fieldLabel, groupLabel !== fieldLabel ? groupLabel : '', ...fact.comparisons].filter(Boolean).join(' · ');
    const totalBadge = valueText ? `（${valueText}${ratioDetail}）` : ratioDetail;
    const tableLines: string[] = [`#### ${headerMeta}${totalBadge}`];

    const rawShares = Array.isArray(fact.shares)
      && fact.shares.length === breakdown.items.length
      && fact.shares.every((s: unknown) => typeof s === 'string' && /^-?\d+(?:\.\d+)?%$/.test(s))
      ? (fact.shares as string[])
      : null;
    const defDecimals = record(fact.definition) && isPercentDecimals(fact.definition.percent_decimals)
      ? fact.definition.percent_decimals
      : undefined;
    const pctDecimals = isPercentDecimals(fact.percent_decimals)
      ? fact.percent_decimals
      : (defDecimals ?? DEFAULT_PERCENT_DECIMALS);

    const parsedRows: Array<{ period: string; group: string; value: string; exact: ExactDecimal | null; numeric: number | null; share: string | null }> = [];
    for (let idx = 0; idx < breakdown.items.length; idx++) {
      const row = breakdown.items[idx];
      if (!record(row) || typeof row.period !== 'string' || !(row.label === null || typeof row.label === 'string') ||
          typeof row.value !== 'string' || !/^-?\d+(?:\.\d+)?(?:e[+-]?\d+)?$/i.test(row.value)) return invalid;
      const group = fact.group ? row.label ?? i18n.t('workbenchVerification.blank') : '';
      parsedRows.push({
        period: row.period,
        group,
        value: row.value,
        exact: parseExactDecimal(row.value),
        numeric: parseFiniteNumber(row.value),
        share: rawShares ? rawShares[idx] : null,
      });
    }

    if (parsedRows.length) {
      // Sort categorical breakdowns descending by exact value when all rows are shown; keep chronological order for time series.
      const rows = !hasTimeBucket && breakdown.count <= 100
        ? [...parsedRows].sort((a, b) => {
            if (a.exact && b.exact) return compareExactDecimal(b.exact, a.exact);
            return (b.numeric ?? Number.NEGATIVE_INFINITY) - (a.numeric ?? Number.NEGATIVE_INFINITY);
          })
        : parsedRows;
      const totalExact = typeof fact.total === 'string' ? parseExactDecimal(fact.total) : null;
      const totalNumeric = parseFiniteNumber(fact.total);
      const showShare =
        (fact.metric === 'count' || fact.metric === 'sum') &&
        ((totalExact !== null && totalExact.num > 0n && rows.every((r) => r.exact !== null && r.exact.num >= 0n)) ||
          (totalNumeric !== null && totalNumeric > 0 && rows.every((r) => r.numeric !== null && r.numeric >= 0)));
      const fallbackShares = showShare && !rawShares && typeof fact.total === 'string'
        ? computeRowShares(
            rows.map((r) => r.value),
            fact.total,
            pctDecimals,
            breakdown.count <= 100,
            rows.map((r) => r.group || r.period),
          )
        : null;
      const showPeriod = hasTimeBucket || rows.some((r) => Boolean(r.period));
      const showGroup = Boolean(fact.group);
      const valueColLabel = unitLabel ? `${metricLabel} (${unitLabel})` : metricLabel;

      const headers: string[] = [];
      const aligns: string[] = [];
      if (showPeriod) {
        headers.push(escapeMarkdownCell(i18n.t('workbenchVerification.periodCol')));
        aligns.push('---');
      }
      if (showGroup) {
        headers.push(escapeMarkdownCell(String(groupLabel || i18n.t('workbenchVerification.groupCol'))));
        aligns.push('---');
      }
      headers.push(escapeMarkdownCell(valueColLabel));
      aligns.push('---:');
      if (showShare) {
        headers.push(escapeMarkdownCell(i18n.t('workbenchVerification.percentCol')));
        aligns.push('---:');
      }

      tableLines.push('');
      tableLines.push(`| ${headers.join(' | ')} |`);
      tableLines.push(`| ${aligns.join(' | ')} |`);
      for (let rowIdx = 0; rowIdx < rows.length; rowIdx++) {
        const row = rows[rowIdx];
        const cells: string[] = [];
        if (showPeriod) cells.push(escapeMarkdownCell(row.period));
        if (showGroup) cells.push(escapeMarkdownCell(row.group));
        cells.push(escapeMarkdownCell(row.value));
        if (showShare) {
          const shareText = row.share
            ?? fallbackShares?.[rowIdx]
            ?? (totalNumeric !== null && row.numeric !== null
              ? `${((row.numeric / totalNumeric) * 100).toFixed(pctDecimals)}%`
              : '—');
          cells.push(shareText);
        }
        tableLines.push(`| ${cells.join(' | ')} |`);
      }
    }
    if (breakdown.count > 100) {
      tableLines.push('');
      tableLines.push(`> ${i18n.t('workbenchVerification.preview', { count: breakdown.count })}`);
    }
    sections.push(tableLines.join('\n'));
  }
  if (!verified && rawSqlSummaries.length > 0) {
    for (const summary of rawSqlSummaries.slice(0, 4)) {
      if (!record(summary) || typeof summary.dataset_id !== 'string' || !dataset.test(summary.dataset_id)) {
        return invalid;
      }
      const totalRecords = typeof summary.total_records === 'number' && Number.isSafeInteger(summary.total_records) && summary.total_records >= 0
        ? summary.total_records
        : 0;
      const summaryName = typeof summary.name === 'string' && summary.name.trim()
        ? summary.name.trim()
        : i18n.t('workbenchVerification.sqlSummaryTitle');
      const cols = Array.isArray(summary.columns)
        ? summary.columns.filter((c): c is string => typeof c === 'string' && Boolean(c.trim())).slice(0, 20)
        : [];
      const previewRows = Array.isArray(summary.preview_rows)
        ? summary.preview_rows.filter((r): r is Record<string, unknown> => record(r)).slice(0, 20)
        : [];
      const sourceNotes = Array.isArray(summary.source_notes)
        ? summary.source_notes.filter((n): n is Record<string, unknown> => record(n))
        : [];

      const sqlLines: string[] = [
        `#### ${escapeMarkdownCell(summaryName)}（${i18n.t('workbenchVerification.sqlSummaryRows', { count: totalRecords })}）`,
      ];
      const partialNames: string[] = [];
      const singlePageCapNames: string[] = [];
      for (const note of sourceNotes) {
        const appLabel = typeof note.app_name === 'string' && note.app_name.trim() ? note.app_name.trim() : '-';
        const hasExplicitRows = typeof note.rows === 'number' && Number.isSafeInteger(note.rows) && note.rows >= 0;
        const rowDisplay = hasExplicitRows ? String(note.rows) : i18n.t('workbenchVerification.unknownCount');
        const capturedAt = typeof note.captured_at === 'string' ? note.captured_at.slice(0, 19).replace('T', ' ') : '';
        const covStatus = typeof note.coverage_status === 'string' ? note.coverage_status : 'unknown';
        const covReason = typeof note.coverage_reason === 'string' && note.coverage_reason.trim() ? note.coverage_reason.trim() : '';
        const menuParts = Array.isArray(note.menu_path)
          ? note.menu_path.filter((s): s is string => typeof s === 'string' && Boolean(s.trim()))
          : [];
        const menuSuffix = menuParts.length ? `（${menuParts.join(' › ')}）` : '';
        if (covStatus !== 'complete') {
          partialNames.push(covReason ? `${appLabel} (${covReason})` : appLabel);
        }
        if (note.suspected_single_page_cap === true) {
          singlePageCapNames.push(hasExplicitRows ? `${appLabel}（${note.rows} 条）` : `${appLabel}（${rowDisplay}）`);
        }
        sqlLines.push(
          `- ${i18n.t('workbenchVerification.sqlSummarySourceLine', {
            app: `${escapeMarkdownCell(appLabel)}${menuSuffix}`,
            count: rowDisplay,
            time: capturedAt || '-',
          })}`,
        );
      }
      if (partialNames.length > 0) {
        sqlLines.push(
          `> ${i18n.t('workbenchVerification.partialSourceWarning', {
            apps: Array.from(new Set(partialNames)).join('、'),
          })}`,
        );
      }
      if (singlePageCapNames.length > 0) {
        sqlLines.push(
          `> ${i18n.t('workbenchVerification.singlePageCapWarning', {
            apps: Array.from(new Set(singlePageCapNames)).join('、'),
          })}`,
        );
      }
      if (totalRecords === 0) {
        sqlLines.push(`> ${i18n.t('workbenchVerification.zeroRowSqlWarning')}`);
      }
      if (cols.length > 0 && previewRows.length > 0) {
        sqlLines.push('');
        sqlLines.push(`| ${cols.map((c) => escapeMarkdownCell(c)).join(' | ')} |`);
        sqlLines.push(`| ${cols.map(() => '---').join(' | ')} |`);
        for (const row of previewRows) {
          const cells = cols.map((col) => {
            const val = row[col];
            if (val === null || val === undefined) return '';
            return escapeMarkdownCell(String(val).slice(0, 120));
          });
          sqlLines.push(`| ${cells.join(' | ')} |`);
        }
        if (totalRecords > previewRows.length) {
          sqlLines.push('');
          sqlLines.push(
            `> ${i18n.t('workbenchVerification.sqlSummaryPreviewNote', {
              shown: previewRows.length,
              total: totalRecords,
            })}`,
          );
        }
      }
      sections.push(sqlLines.join('\n'));
    }
  }
  if (requested && (!validDigest(ctx.digest) || raw.contract_digest !== ctx.digest ||
      canonical(raw.contract) !== canonical(requested) || !matches(raw, requested, ctx, raw.sources, raw.facts))) return invalid;
  const candidate = raw.candidate;
  return {
    outcome: verified ? 'completed' : 'observed',
    collections: {
      sources: raw.sources.map((source) => ({ id: source.dataset_id, rows: source.rows })),
      facts: raw.facts.map((fact) => fact.dataset_id),
    },
    text: sections.join('\n\n'),
    candidate: !verified && validPlan(candidate) && matches(raw, candidate, ctx, raw.sources, raw.facts) ? candidate : undefined,
  };
}
