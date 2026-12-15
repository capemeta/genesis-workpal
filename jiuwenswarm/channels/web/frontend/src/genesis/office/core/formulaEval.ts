/**
 * Safe, zero-eval restricted Excel formula evaluator, dependency extractor,
 * and number formatter for the WorkPal Online Spreadsheet Studio.
 */

export type EvalScalar = string | number | boolean | null;

const CELL_REF_RE = /^\$?([A-Za-z]{1,3})\$?([1-9][0-9]{0,6})$/;
const NUMBER_RE = /^(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?/;

export function colLettersToIndex(letters: string): number {
  let result = 0;
  const upper = letters.toUpperCase();
  for (let i = 0; i < upper.length; i += 1) {
    result = result * 26 + (upper.charCodeAt(i) - 64);
  }
  return result - 1;
}

export function indexToColLetters(colIndex: number): string {
  let n = colIndex + 1;
  let out = '';
  while (n > 0) {
    const rem = (n - 1) % 26;
    out = String.fromCharCode(65 + rem) + out;
    n = Math.floor((n - 1) / 26);
  }
  return out;
}

export function toA1Ref(rowZero: number, colZero: number): string {
  return `${indexToColLetters(colZero)}${rowZero + 1}`;
}

export function parseA1Cell(ref: string): { row: number; col: number } | null {
  const match = CELL_REF_RE.exec(ref.trim());
  if (!match) return null;
  const col = colLettersToIndex(match[1]);
  const row = Number(match[2]) - 1;
  if (row < 0 || col < 0) return null;
  return { row, col };
}

export function formatCellDisplay(value: EvalScalar, numberFormat?: string | null): string {
  if (value === null || value === undefined) return '';
  if (typeof value === 'boolean') return value ? 'TRUE' : 'FALSE';
  if (typeof value === 'string') return value;
  if (!Number.isFinite(value)) return '#NUM!';

  const fmt = (numberFormat || 'General').split(';')[0];
  if (fmt.includes('%')) {
    let decimals = 0;
    const dotIdx = fmt.indexOf('.');
    if (dotIdx >= 0) {
      for (let i = dotIdx + 1; i < fmt.length; i += 1) {
        if (fmt[i] === '0' || fmt[i] === '#') decimals += 1;
        else if (fmt[i] === '%') break;
      }
    }
    return `${(value * 100).toFixed(decimals)}%`;
  }
  if (fmt.includes('¥') || fmt.includes('￥')) {
    const decimals = fmt.includes('.00') ? 2 : fmt.includes('.0') ? 1 : 0;
    return `¥${value.toLocaleString('en-US', { minimumFractionDigits: decimals, maximumFractionDigits: decimals })}`;
  }
  if (fmt.includes('$')) {
    const decimals = fmt.includes('.00') ? 2 : 0;
    return `$${value.toLocaleString('en-US', { minimumFractionDigits: decimals, maximumFractionDigits: decimals })}`;
  }
  if (fmt.includes('#,##0')) {
    const decimals = fmt.includes('.00') ? 2 : fmt.includes('.0') ? 1 : 0;
    return value.toLocaleString('en-US', { minimumFractionDigits: decimals, maximumFractionDigits: decimals });
  }
  if (Number.isInteger(value)) return String(value);
  return String(Number(value.toPrecision(12)));
}

interface Token {
  kind: string;
  value: string;
}

function tokenize(body: string): Token[] {
  const tokens: Token[] = [];
  let pos = 0;
  while (pos < body.length) {
    const ch = body[pos];
    if (ch === ' ' || ch === '\t') {
      pos += 1;
      continue;
    }
    if (ch === '"') {
      pos += 1;
      let str = '';
      let closed = false;
      while (pos < body.length) {
        if (body[pos] === '"') {
          if (body[pos + 1] === '"') {
            str += '"';
            pos += 2;
            continue;
          }
          pos += 1;
          closed = true;
          break;
        }
        str += body[pos];
        pos += 1;
      }
      if (!closed) throw new Error('#VALUE!');
      tokens.push({ kind: 'STRING', value: str });
      continue;
    }
    const two = body.slice(pos, pos + 2);
    if (two === '<>' || two === '<=' || two === '>=') {
      tokens.push({ kind: 'CMP', value: two });
      pos += 2;
      continue;
    }
    if (ch === '=' || ch === '<' || ch === '>') {
      tokens.push({ kind: 'CMP', value: ch });
      pos += 1;
      continue;
    }
    if ('+-*/^&%(),:'.includes(ch)) {
      tokens.push({ kind: ch, value: ch });
      pos += 1;
      continue;
    }
    if ((ch >= '0' && ch <= '9') || ch === '.') {
      const m = NUMBER_RE.exec(body.slice(pos));
      if (!m) throw new Error('#VALUE!');
      tokens.push({ kind: 'NUMBER', value: m[0] });
      pos += m[0].length;
      continue;
    }
    if (ch === '$' || (ch >= 'A' && ch <= 'Z') || (ch >= 'a' && ch <= 'z') || ch === '_') {
      let end = pos + 1;
      while (end < body.length && /[A-Za-z0-9_$.]/.test(body[end])) {
        end += 1;
      }
      const raw = body.slice(pos, end);
      const upper = raw.toUpperCase();
      let peek = end;
      while (peek < body.length && (body[peek] === ' ' || body[peek] === '\t')) peek += 1;
      if (body[peek] === '(') {
        tokens.push({ kind: 'FUNC', value: upper });
      } else if (upper === 'TRUE' || upper === 'FALSE') {
        tokens.push({ kind: 'BOOL', value: upper });
      } else if (CELL_REF_RE.test(raw)) {
        tokens.push({ kind: 'CELL', value: raw.replace(/\$/g, '').toUpperCase() });
      } else {
        throw new Error('#NAME?');
      }
      pos = end;
      continue;
    }
    throw new Error('#VALUE!');
  }
  tokens.push({ kind: 'EOF', value: '' });
  return tokens;
}

export function extractFormulaDependencies(formula: string): string[] {
  if (!formula.startsWith('=')) return [];
  try {
    const tokens = tokenize(formula.slice(1));
    const deps: string[] = [];
    for (let i = 0; i < tokens.length; i += 1) {
      const tok = tokens[i];
      if (tok.kind === 'CELL') {
        if (tokens[i + 1]?.kind === ':' && tokens[i + 2]?.kind === 'CELL') {
          const a = parseA1Cell(tok.value);
          const b = parseA1Cell(tokens[i + 2].value);
          if (a && b) {
            const r1 = Math.min(a.row, b.row);
            const r2 = Math.max(a.row, b.row);
            const c1 = Math.min(a.col, b.col);
            const c2 = Math.max(a.col, b.col);
            for (let r = r1; r <= r2 && deps.length < 500; r += 1) {
              for (let c = c1; c <= c2 && deps.length < 500; c += 1) {
                const ref = toA1Ref(r, c);
                if (!deps.includes(ref)) deps.push(ref);
              }
            }
          }
          i += 2;
        } else if (!deps.includes(tok.value)) {
          deps.push(tok.value);
        }
      }
    }
    return deps;
  } catch {
    return [];
  }
}

type EvalArg = { kind: 'scalar'; value: EvalScalar } | { kind: 'range'; values: EvalScalar[] };

function toNum(v: EvalScalar): number {
  if (v === null || v === '') return 0;
  if (typeof v === 'number') return v;
  if (typeof v === 'boolean') return v ? 1 : 0;
  const parsed = Number(v);
  if (!Number.isFinite(parsed)) throw new Error('#VALUE!');
  return parsed;
}

function toBool(v: EvalScalar): boolean {
  if (typeof v === 'boolean') return v;
  if (typeof v === 'number') return v !== 0;
  if (typeof v === 'string') return v.length > 0 && v.toUpperCase() !== 'FALSE';
  return false;
}

function flattenNumbers(args: EvalArg[]): number[] {
  const out: number[] = [];
  for (const arg of args) {
    if (arg.kind === 'scalar') {
      if (typeof arg.value === 'number' && Number.isFinite(arg.value)) out.push(arg.value);
    } else {
      for (const item of arg.values) {
        if (typeof item === 'number' && Number.isFinite(item)) out.push(item);
      }
    }
  }
  return out;
}

export function evaluateFormula(
  formula: string,
  resolveCell: (ref: string) => EvalScalar,
): EvalScalar {
  if (!formula.startsWith('=')) return formula;
  let tokens: Token[];
  try {
    tokens = tokenize(formula.slice(1));
  } catch (err) {
    return err instanceof Error ? err.message : '#VALUE!';
  }

  let pos = 0;
  const cur = () => tokens[pos];
  const next = () => tokens[pos++];

  const asScalar = (arg: EvalArg): EvalScalar => (arg.kind === 'scalar' ? arg.value : arg.values[0] ?? null);

  function parseComparison(): EvalArg {
    let left = parseConcat();
    while (cur().kind === 'CMP') {
      const op = next().value;
      const right = parseConcat();
      const lv = asScalar(left);
      const rv = asScalar(right);
      let res = false;
      if (op === '=') res = lv === rv || (lv === null && rv === 0) || (rv === null && lv === 0);
      else if (op === '<>') res = !(lv === rv || (lv === null && rv === 0) || (rv === null && lv === 0));
      else if (op === '<') res = toNum(lv) < toNum(rv);
      else if (op === '<=') res = toNum(lv) <= toNum(rv);
      else if (op === '>') res = toNum(lv) > toNum(rv);
      else if (op === '>=') res = toNum(lv) >= toNum(rv);
      left = { kind: 'scalar', value: res };
    }
    return left;
  }

  function parseConcat(): EvalArg {
    let left = parseAdd();
    while (cur().kind === '&') {
      next();
      const right = parseAdd();
      const lv = asScalar(left);
      const rv = asScalar(right);
      left = { kind: 'scalar', value: `${lv ?? ''}${rv ?? ''}` };
    }
    return left;
  }

  function parseAdd(): EvalArg {
    let left = parseMul();
    while (cur().kind === '+' || cur().kind === '-') {
      const op = next().value;
      const right = parseMul();
      const a = toNum(asScalar(left));
      const b = toNum(asScalar(right));
      left = { kind: 'scalar', value: op === '+' ? a + b : a - b };
    }
    return left;
  }

  function parseMul(): EvalArg {
    let left = parsePow();
    while (cur().kind === '*' || cur().kind === '/') {
      const op = next().value;
      const right = parsePow();
      const a = toNum(asScalar(left));
      const b = toNum(asScalar(right));
      if (op === '/' && b === 0) throw new Error('#DIV/0!');
      left = { kind: 'scalar', value: op === '*' ? a * b : a / b };
    }
    return left;
  }

  function parsePow(): EvalArg {
    let left = parseUnary();
    while (cur().kind === '^') {
      next();
      const right = parseUnary();
      left = { kind: 'scalar', value: Math.pow(toNum(asScalar(left)), toNum(asScalar(right))) };
    }
    return left;
  }

  function parseUnary(): EvalArg {
    if (cur().kind === '+') {
      next();
      return { kind: 'scalar', value: toNum(asScalar(parseUnary())) };
    }
    if (cur().kind === '-') {
      next();
      return { kind: 'scalar', value: -toNum(asScalar(parseUnary())) };
    }
    let val = parsePrimary();
    while (cur().kind === '%') {
      next();
      val = { kind: 'scalar', value: toNum(asScalar(val)) / 100 };
    }
    return val;
  }

  function evalFunc(name: string, args: EvalArg[]): EvalScalar {
    switch (name) {
      case 'IF': {
        const cond = toBool(asScalar(args[0] ?? { kind: 'scalar', value: false }));
        if (cond) return asScalar(args[1] ?? { kind: 'scalar', value: true });
        return args[2] ? asScalar(args[2]) : false;
      }
      case 'IFERROR': {
        const first = asScalar(args[0] ?? { kind: 'scalar', value: null });
        if (typeof first === 'string' && first.startsWith('#')) {
          return asScalar(args[1] ?? { kind: 'scalar', value: '' });
        }
        return first;
      }
      case 'SUM':
        return flattenNumbers(args).reduce((acc, n) => acc + n, 0);
      case 'AVERAGE': {
        const nums = flattenNumbers(args);
        if (nums.length === 0) throw new Error('#DIV/0!');
        return nums.reduce((acc, n) => acc + n, 0) / nums.length;
      }
      case 'MIN': {
        const nums = flattenNumbers(args);
        return nums.length ? Math.min(...nums) : 0;
      }
      case 'MAX': {
        const nums = flattenNumbers(args);
        return nums.length ? Math.max(...nums) : 0;
      }
      case 'COUNT':
        return flattenNumbers(args).length;
      case 'COUNTA': {
        let count = 0;
        for (const arg of args) {
          const items = arg.kind === 'scalar' ? [arg.value] : arg.values;
          for (const item of items) {
            if (item !== null && item !== '') count += 1;
          }
        }
        return count;
      }
      case 'ROUND': {
        const num = toNum(asScalar(args[0]));
        const digits = Math.trunc(toNum(asScalar(args[1])));
        const factor = Math.pow(10, digits);
        return Math.round(num * factor) / factor;
      }
      case 'ABS':
        return Math.abs(toNum(asScalar(args[0])));
      case 'INT':
        return Math.floor(toNum(asScalar(args[0])));
      case 'AND':
        return args.every((a) => toBool(asScalar(a)));
      case 'OR':
        return args.some((a) => toBool(asScalar(a)));
      case 'NOT':
        return !toBool(asScalar(args[0]));
      case 'LEN':
        return String(asScalar(args[0]) ?? '').length;
      case 'TRIM':
        return String(asScalar(args[0]) ?? '').trim();
      case 'CONCAT':
        return args
          .flatMap((a) => (a.kind === 'scalar' ? [a.value] : a.values))
          .map((v) => String(v ?? ''))
          .join('');
      default:
        throw new Error('#NAME?');
    }
  }

  function parsePrimary(): EvalArg {
    const tok = cur();
    if (tok.kind === 'NUMBER') {
      next();
      return { kind: 'scalar', value: Number(tok.value) };
    }
    if (tok.kind === 'STRING') {
      next();
      return { kind: 'scalar', value: tok.value };
    }
    if (tok.kind === 'BOOL') {
      next();
      return { kind: 'scalar', value: tok.value === 'TRUE' };
    }
    if (tok.kind === 'CELL') {
      next();
      if (cur().kind === ':') {
        next();
        const endTok = next();
        const a = parseA1Cell(tok.value);
        const b = parseA1Cell(endTok.value);
        if (!a || !b) throw new Error('#REF!');
        const values: EvalScalar[] = [];
        const r1 = Math.min(a.row, b.row);
        const r2 = Math.max(a.row, b.row);
        const c1 = Math.min(a.col, b.col);
        const c2 = Math.max(a.col, b.col);
        for (let r = r1; r <= r2; r += 1) {
          for (let c = c1; c <= c2; c += 1) {
            values.push(resolveCell(toA1Ref(r, c)));
          }
        }
        return { kind: 'range', values };
      }
      return { kind: 'scalar', value: resolveCell(tok.value) };
    }
    if (tok.kind === 'FUNC') {
      const fn = next().value;
      if (next().kind !== '(') throw new Error('#VALUE!');
      const args: EvalArg[] = [];
      if (cur().kind !== ')') {
        // Lazy-evaluate IF/IFERROR branches so dividing by zero in untaken branch does not error.
        if (fn === 'IF') {
          const cond = toBool(asScalar(parseComparison()));
          if (cur().kind !== ',') throw new Error('#VALUE!');
          next();
          if (cond) {
            const trueBranch = parseComparison();
            if (cur().kind === ',') {
              next();
              skipBalancedArg();
            }
            if (next().kind !== ')') throw new Error('#VALUE!');
            return trueBranch;
          }
          skipBalancedArg();
          if (cur().kind === ',') {
            next();
            const falseBranch = parseComparison();
            if (next().kind !== ')') throw new Error('#VALUE!');
            return falseBranch;
          }
          if (next().kind !== ')') throw new Error('#VALUE!');
          return { kind: 'scalar', value: false };
        }
        while (true) {
          if (fn === 'IFERROR' && args.length === 0) {
            try {
              args.push(parseComparison());
            } catch (err) {
              args.push({ kind: 'scalar', value: err instanceof Error ? err.message : '#VALUE!' });
              skipToCommaOrClose();
            }
          } else {
            args.push(parseComparison());
          }
          if (cur().kind === ',') {
            next();
            continue;
          }
          break;
        }
      }
      if (next().kind !== ')') throw new Error('#VALUE!');
      return { kind: 'scalar', value: evalFunc(fn, args) };
    }
    if (tok.kind === '(') {
      next();
      const inner = parseComparison();
      if (next().kind !== ')') throw new Error('#VALUE!');
      return inner;
    }
    throw new Error('#VALUE!');
  }

  function skipBalancedArg(): void {
    let depth = 0;
    while (cur().kind !== 'EOF') {
      if (cur().kind === '(') depth += 1;
      else if (cur().kind === ')') {
        if (depth === 0) return;
        depth -= 1;
      } else if (cur().kind === ',' && depth === 0) {
        return;
      }
      next();
    }
  }

  function skipToCommaOrClose(): void {
    skipBalancedArg();
  }

  try {
    const result = asScalar(parseComparison());
    if (cur().kind !== 'EOF') return '#VALUE!';
    return result;
  } catch (err) {
    return err instanceof Error ? err.message : '#VALUE!';
  }
}
