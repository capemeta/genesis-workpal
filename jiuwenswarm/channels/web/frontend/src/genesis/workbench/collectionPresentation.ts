import type { WorkbenchAssistantMessage } from './types';

type Card = NonNullable<WorkbenchAssistantMessage['collections']>[number];
type Coverage = Card['coverage'];
type View = NonNullable<WorkbenchAssistantMessage['collectionView']>;
export type ReceiptCollections = Omit<View, 'recovered'>;

const MAX_CARDS = 12;
const isDataset = (value: unknown): value is string => typeof value === 'string' && /^ds_[a-f0-9]{32}$/.test(value);
const interruptions = new Set(['COLLECTION_INTERRUPTED', 'COLLECTION_TIMEOUT', 'PAGE_LIMIT_REACHED', 'ROW_LIMIT_REACHED']);

function contradicts(left: Coverage, right: Coverage) {
  // Provenance is additive. Compare the evidence shared by both frames, including zero and false.
  return Object.keys(left).some((key) => {
    if (key === 'provenance') return false;
    const field = key as keyof Coverage;
    return left[field] !== undefined && right[field] !== undefined &&
      left[field] !== right[field] && JSON.stringify(left[field]) !== JSON.stringify(right[field]);
  });
}

export function mergeCollectionCoverage(previous: Coverage, incoming: Coverage): Coverage {
  if (contradicts(previous, incoming)) {
    // A later success cannot erase a failure. A calculation conflict always invalidates previews.
    const priority = (c: Coverage) => c.reason === 'CALCULATION_CONFLICT' ? 4 :
      c.status === 'partial' ? 3 : c.status === 'complete' ? 0 :
        c.reason === 'CALCULATION_UNVERIFIED' ? 1 : 2;
    const { preview, total, metric, unit, ...safe } = priority(previous) >= priority(incoming) ? previous : incoming;
    return safe;
  }
  if (previous.reason === 'CALCULATION_UNVERIFIED') {
    if (incoming.issues?.length || incoming.issue || incoming.preview) return incoming;
    return { ...incoming, preview: previous.preview, unit: previous.unit, total: previous.total, metric: previous.metric };
  }
  return { ...previous, ...incoming };
}

/** Owned by one SSE consumer. Never infer a link from labels, ordering or a successful receipt alone. */
export class CollectionStream {
  readonly cards: Card[] = [];
  private readonly links = new Map<string, string>();
  private readonly retired = new Set<string>();
  private ambiguous = false;

  accept(data: Record<string, unknown>) {
    const coverage = data.coverage as Coverage | undefined;
    const id = isDataset(data.dataset_id) ? data.dataset_id : undefined;
    if (!coverage || !['complete', 'partial', 'unknown'].includes(coverage.status)) {
      this.ambiguous = true;
      return;
    }
    if (data.dataset_id !== undefined && !id) this.ambiguous = true;
    const prior = data.recovered_dataset_id;
    if (prior !== undefined && !this.ambiguous) {
      if (!id || !isDataset(prior) || id === prior || this.links.has(id) ||
          [...this.links.values()].includes(prior) ||
          (this.links.has(prior) ? this.links.get(prior) !== id :
            this.links.size >= MAX_CARDS || [...this.links.values()].includes(id))) {
        this.ambiguous = true;
      } else {
        this.links.set(prior, id);
      }
    }
    if (id && this.retired.has(id)) {
      // We no longer hold the first frame to compare it with a delayed update.
      this.ambiguous = true;
      return;
    }
    const index = id ? this.cards.findIndex((item) => item.dataset_id === id) : -1;
    if (index >= 0) {
      const previous = this.cards[index];
      if (!this.ambiguous && contradicts(previous.coverage, coverage)) this.ambiguous = true;
      this.cards[index] = { ...previous, coverage: mergeCollectionCoverage(previous.coverage, coverage) };
      return;
    }
    this.cards.push({
      coverage,
      ...(id ? { dataset_id: id } : {}),
      ...(typeof data.name === 'string' ? { name: data.name } : {}),
    });
    if (this.cards.length > MAX_CARDS) {
      const evicted = this.cards.shift()?.dataset_id;
      if (evicted) {
        if (this.retired.size < MAX_CARDS) this.retired.add(evicted);
        else this.ambiguous = true;
      }
    }
  }

  /** Called only after asynchronous receipt, plan, cancellation and stream ownership checks. */
  finish(receipt: ReceiptCollections): View {
    const recovered: string[] = [];
    if (!this.ambiguous) {
      for (const [prior, next] of this.links) {
        const before = this.cards.find((card) => card.dataset_id === prior)?.coverage;
        const after = this.cards.find((card) => card.dataset_id === next)?.coverage;
        const source = receipt.sources.find((item) => item.id === next);
        if (!before || !after || !source || receipt.sources.some((item) => item.id === prior) ||
            receipt.facts.includes(prior) || before.channel !== 'api_capture' ||
            !interruptions.has(before.reason || '') || before.status !== 'partial' ||
            before.consistency === 'changed' || before.previous_rows === 'changed' ||
            after.channel !== 'api_capture' || after.status !== 'unknown' || after.traversal !== 'exhausted' ||
            after.previous_rows !== 'matched' || after.consistency !== 'matched' || after.passes !== 2 ||
            after.missing_keys !== 0 || after.duplicate_keys !== 0 || after.distinct_keys !== source.rows ||
            after.captured_rows !== source.rows || !/^[a-f0-9]{64}$/.test(before.scope_digest || '') ||
            before.scope_digest !== after.scope_digest) continue;
        recovered.push(prior);
      }
    }
    // Keep only the first row count, active visible IDs and confirmed annotations after stream teardown.
    const visible = new Set(this.cards.map((card) => card.dataset_id));
    return {
      sources: receipt.sources.filter((source, index) => index === 0 || visible.has(source.id)),
      facts: this.ambiguous ? [] : receipt.facts.filter((id) => visible.has(id)),
      recovered,
    };
  }
}

type PresentationInput = Pick<WorkbenchAssistantMessage,
  'collections' | 'collectionView' | 'historyVerification' | 'continuedFromSessionId' | 'turnOutcome' | 'error'>;

export function collectionPresentation(message: PresentationInput, historical = false) {
  const success = !historical && !message.historyVerification && !message.continuedFromSessionId &&
    !message.error && (message.turnOutcome === 'completed' || message.turnOutcome === 'observed');
  const view = success ? message.collectionView : undefined;
  const recovered = new Set(view?.recovered);
  const cards = (Array.isArray(message.collections) ? message.collections : []).filter((card) =>
    card?.coverage && ['complete', 'partial', 'unknown'].includes(card.coverage.status),
  ).map((card) => {
    if (!card.coverage.preview || (card.dataset_id && view?.facts.includes(card.dataset_id) &&
        card.coverage.reason === 'CALCULATION_UNVERIFIED' && !card.coverage.issues?.length && !card.coverage.issue)) return card;
    const { preview, total, metric, unit, ...coverage } = card.coverage;
    return { ...card, coverage };
  });
  const pending = cards.filter((card) => !card.dataset_id || !recovered.has(card.dataset_id));
  const rows = view ? view.sources[0]?.rows :
    pending.find((card) => typeof card.coverage.captured_rows === 'number')?.coverage.captured_rows;
  return { cards, pending, recovered, rows, view };
}
