/**
 * Exact BigInt rational arithmetic and Largest Remainder (Hamilton) percentage
 * allocation shared by Workbench verification tables and chart cards.
 *
 * Guarantees exact conservation (sum === 100 * 10^decimals base units),
 * zero-value invariance, monotonicity, and deterministic Unicode codepoint
 * tie-breaking matching backend `measurement.allocate_percentages`.
 */

export const DEFAULT_PERCENT_DECIMALS = 2;
export const MIN_PERCENT_DECIMALS = 0;
export const MAX_PERCENT_DECIMALS = 6;

export interface ExactDecimal {
  num: bigint;
  den: bigint;
}

export function isPercentDecimals(value: unknown): value is number {
  return (
    typeof value === 'number' &&
    Number.isSafeInteger(value) &&
    value >= MIN_PERCENT_DECIMALS &&
    value <= MAX_PERCENT_DECIMALS
  );
}

export function scalarCodepointOrder(a: string, b: string): number {
  const left = Array.from(a);
  const right = Array.from(b);
  for (let i = 0; i < Math.min(left.length, right.length); i++) {
    const difference = left[i].codePointAt(0)! - right[i].codePointAt(0)!;
    if (difference) return difference;
  }
  return left.length - right.length;
}

export function parseExactDecimal(raw: string | number): ExactDecimal | null {
  if (typeof raw === 'number') {
    if (!Number.isFinite(raw)) return null;
    raw = Object.is(raw, -0) ? '0' : String(raw);
  }
  if (typeof raw !== 'string') return null;
  const trimmed = raw.trim();
  if (!trimmed || trimmed.length > 80) return null;
  const match = /^([+-]?)(\d+)(?:\.(\d+))?(?:[eE]([+-]?\d+))?$/.exec(trimmed);
  if (!match) return null;
  const sign = match[1] === '-' ? -1n : 1n;
  const intPart = match[2];
  const fracPart = match[3] || '';
  const exp = match[4] ? Number.parseInt(match[4], 10) : 0;
  if (!Number.isSafeInteger(exp) || Math.abs(exp) > 60) return null;
  const digits = BigInt(intPart + fracPart);
  if (digits === 0n) return { num: 0n, den: 1n };
  const shift = exp - fracPart.length;
  if (Math.abs(shift) > 80) return null;
  if (shift >= 0) return { num: sign * digits * (10n ** BigInt(shift)), den: 1n };
  return { num: sign * digits, den: 10n ** BigInt(-shift) };
}

export function compareExactDecimal(a: ExactDecimal, b: ExactDecimal): number {
  const lhs = a.num * b.den;
  const rhs = b.num * a.den;
  if (lhs === rhs) return 0;
  return lhs > rhs ? 1 : -1;
}

export function formatScaledPercent(units: bigint, decimals: number): string {
  const prec = isPercentDecimals(decimals) ? decimals : DEFAULT_PERCENT_DECIMALS;
  const neg = units < 0n;
  const abs = neg ? -units : units;
  if (prec === 0) return `${neg && abs > 0n ? '-' : ''}${abs.toString()}%`;
  const scale = 10n ** BigInt(prec);
  const whole = abs / scale;
  const frac = (abs % scale).toString().padStart(prec, '0');
  return `${neg && abs > 0n ? '-' : ''}${whole.toString()}.${frac}%`;
}

export function computeRowShares(
  rawValues: Array<string | number>,
  rawTotal: string | number,
  decimals: number,
  isCompletePartition: boolean,
  tieKeys?: string[],
): string[] | null {
  const prec = isPercentDecimals(decimals) ? decimals : DEFAULT_PERCENT_DECIMALS;
  const totalFrac = parseExactDecimal(rawTotal);
  if (!rawValues.length || !totalFrac || totalFrac.num <= 0n) return null;
  const parsed = rawValues.map(parseExactDecimal);
  if (parsed.some((p) => !p || p.num < 0n)) return null;
  const items = parsed as ExactDecimal[];

  let maxDen = totalFrac.den;
  for (const item of items) {
    if (item.den > maxDen) maxDen = item.den;
  }
  const scaled = items.map((item) => item.num * (maxDen / item.den));
  const scaledTotal = totalFrac.num * (maxDen / totalFrac.den);
  const scaledSum = scaled.reduce((acc, v) => acc + v, 0n);
  const totalUnits = 100n * (10n ** BigInt(prec));

  if (isCompletePartition && scaledSum === scaledTotal) {
    const floors: bigint[] = [];
    const remainders: bigint[] = [];
    let floorSum = 0n;
    for (const val of scaled) {
      const prod = val * totalUnits;
      const fl = prod / scaledTotal;
      floors.push(fl);
      remainders.push(prod % scaledTotal);
      floorSum += fl;
    }
    const remaining = Number(totalUnits - floorSum);
    if (remaining > 0) {
      const order = scaled.map((_, idx) => idx).sort((a, b) => {
        if (remainders[b] !== remainders[a]) return remainders[b] > remainders[a] ? 1 : -1;
        if (scaled[b] !== scaled[a]) return scaled[b] > scaled[a] ? 1 : -1;
        const ka = tieKeys?.[a] ?? '';
        const kb = tieKeys?.[b] ?? '';
        if (ka !== kb) return scalarCodepointOrder(ka, kb);
        return a - b;
      });
      let given = 0;
      for (let i = 0; i < order.length && given < remaining; i++) {
        const idx = order[i];
        if (scaled[idx] > 0n) {
          floors[idx] += 1n;
          given += 1;
        }
      }
    }
    return floors.map((u) => formatScaledPercent(u, prec));
  }

  return scaled.map((val) => {
    const num = val * totalUnits;
    const rounded = (2n * num + scaledTotal) / (2n * scaledTotal);
    return formatScaledPercent(rounded, prec);
  });
}

export function allocateExactPercents(
  rawValues: Array<string | number>,
  decimals: number = DEFAULT_PERCENT_DECIMALS,
  tieKeys?: string[],
): string[] | null {
  const prec = isPercentDecimals(decimals) ? decimals : DEFAULT_PERCENT_DECIMALS;
  if (!rawValues.length) return null;
  const parsed = rawValues.map(parseExactDecimal);
  if (parsed.some((p) => !p || p.num < 0n)) return null;
  const items = parsed as ExactDecimal[];

  let maxDen = 1n;
  for (const item of items) {
    if (item.den > maxDen) maxDen = item.den;
  }
  const scaled = items.map((item) => item.num * (maxDen / item.den));
  const total = scaled.reduce((acc, v) => acc + v, 0n);
  if (total <= 0n) return null;

  const totalUnits = 100n * (10n ** BigInt(prec));
  const floors: bigint[] = [];
  const remainders: bigint[] = [];
  let floorSum = 0n;
  for (const val of scaled) {
    const prod = val * totalUnits;
    const fl = prod / total;
    floors.push(fl);
    remainders.push(prod % total);
    floorSum += fl;
  }
  const remaining = Number(totalUnits - floorSum);
  if (remaining > 0) {
    const order = scaled.map((_, idx) => idx).sort((a, b) => {
      if (remainders[b] !== remainders[a]) return remainders[b] > remainders[a] ? 1 : -1;
      if (scaled[b] !== scaled[a]) return scaled[b] > scaled[a] ? 1 : -1;
      const ka = tieKeys?.[a] ?? '';
      const kb = tieKeys?.[b] ?? '';
      if (ka !== kb) return scalarCodepointOrder(ka, kb);
      return a - b;
    });
    let given = 0;
    for (let i = 0; i < order.length && given < remaining; i++) {
      const idx = order[i];
      if (scaled[idx] > 0n) {
        floors[idx] += 1n;
        given += 1;
      }
    }
  }
  return floors.map((u) => formatScaledPercent(u, prec));
}
