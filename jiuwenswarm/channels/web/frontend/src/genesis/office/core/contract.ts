/**
 * Shared Office Editing Core Message Contract (v1) for WorkPal Web Frontend.
 *
 * Mirrors `jiuwenswarm/genesis_office/schemas/office_messages_v1.json` and
 * `jiuwenswarm/genesis_office/contract.py`, including domain invariants and
 * RFC 8785 canonical JSON serialization.
 */

export const OFFICE_SCHEMA_VERSION = 1 as const;
export const MAX_BATCH_OPERATIONS = 100;
export const MAX_BATCH_CELLS = 10_000;
export const MAX_BATCH_BYTES = 1_048_576;
export const MAX_SAFE_REVISION = 9_007_199_254_740_991;

export type OfficeFormat = 'xlsx' | 'docx' | 'pptx' | 'pdf';

export type OfficeScope =
  | 'read'
  | 'propose'
  | 'apply'
  | 'save'
  | 'save_copy'
  | 'undo'
  | 'render';

export type OfficeAction =
  | 'xlsx.set_values'
  | 'xlsx.set_formula'
  | 'docx.replace_text'
  | 'pptx.set_text';

export type OfficeErrorCode =
  | 'STALE_REVISION'
  | 'STALE_BINDING'
  | 'SOURCE_CHANGED'
  | 'NOT_ALLOWED'
  | 'UNSUPPORTED'
  | 'LIMIT_EXCEEDED'
  | 'OPERATION_MISMATCH'
  | 'EDITOR_GONE'
  | 'FILE_BUSY'
  | 'EXPORT_FAILED'
  | 'UNKNOWN_OUTCOME'
  | 'INVALID_REQUEST'
  | 'UPGRADE_REQUIRED'
  | 'APPROVAL_EXPIRED';

export type OfficeLimitUnit = 'operations' | 'cells' | 'bytes';

export interface OfficeBinding {
  documentId: string;
  editSessionId: string;
  bindingEpoch: number;
}

export interface OfficeRect {
  sheetId: string;
  rowStart: number;
  rowEnd: number;
  colStart: number;
  colEnd: number;
}

export interface OfficeSpan {
  partId: string;
  paragraphId: string;
  startUtf16: number;
  endUtf16: number;
  textDigest: string;
}

export interface OfficeShape {
  slideId: string;
  shapeId: string;
  textDigest: string;
}

export type OfficeSelection =
  | { kind: 'xlsx.range'; range: OfficeRect }
  | { kind: 'docx.span'; span: OfficeSpan }
  | { kind: 'pptx.shape'; shape: OfficeShape }
  | { kind: 'pdf.region'; page: number; box: [number, number, number, number] };

export type OfficeCellValue = string | number | boolean | null;

export type OfficeChange =
  | { action: 'xlsx.set_values'; range: OfficeRect; values: OfficeCellValue[][] }
  | { action: 'xlsx.set_formula'; range: OfficeRect; formula: string }
  | { action: 'docx.replace_text'; span: OfficeSpan; text: string }
  | { action: 'pptx.set_text'; shape: OfficeShape; text: string };

export interface OfficeDetailParams {
  limit?: number;
  unit?: OfficeLimitUnit;
}

export interface OfficeProblem {
  code: OfficeErrorCode;
  detail_key: string;
  retryable: boolean;
  detail_params?: OfficeDetailParams;
}

export interface OfficeSessionMessage {
  schemaVersion: 1;
  type: 'office.session';
  binding: OfficeBinding;
  format: OfficeFormat;
  revision: number;
  fileVersion: string;
  scopes: OfficeScope[];
  actions: OfficeAction[];
  savedRevision: number;
}

export interface OfficeSelectionMessage {
  schemaVersion: 1;
  type: 'office.selection';
  binding: OfficeBinding;
  revision: number;
  selection: OfficeSelection;
}

export interface OfficeProposeMessage {
  schemaVersion: 1;
  type: 'office.propose';
  binding: OfficeBinding;
  operationId: string;
  expectedRevision: number;
  changes: OfficeChange[];
}

export interface OfficeProposedMessage {
  schemaVersion: 1;
  type: 'office.proposed';
  binding: OfficeBinding;
  operationId: string;
  expectedRevision: number;
  proposalId: string;
  proposalDigest: string;
  expiresAt: string;
}

export interface OfficeApplyMessage {
  schemaVersion: 1;
  type: 'office.apply';
  binding: OfficeBinding;
  operationId: string;
  expectedRevision: number;
  proposalId: string;
  proposalDigest: string;
}

export interface OfficeGrantedMessage {
  schemaVersion: 1;
  type: 'office.granted';
  binding: OfficeBinding;
  operationId: string;
  expectedRevision: number;
  proposalId: string;
  proposalDigest: string;
  associationId: string;
  changes: OfficeChange[];
  ticket: string;
  executeBefore: string;
}

export interface OfficeAppliedMessage {
  schemaVersion: 1;
  type: 'office.applied';
  binding: OfficeBinding;
  operationId: string;
  revision: number;
  undoable: boolean;
}

export interface OfficeSaveMessage {
  schemaVersion: 1;
  type: 'office.save';
  binding: OfficeBinding;
  operationId: string;
  snapshotRevision: number;
  baseFileVersion: string;
  contentDigest: string;
}

export interface OfficeSavedMessage {
  schemaVersion: 1;
  type: 'office.saved';
  binding: OfficeBinding;
  operationId: string;
  savedRevision: number;
  fileVersion: string;
}

export interface OfficeFailedMessage {
  schemaVersion: 1;
  type: 'office.failed';
  binding: OfficeBinding;
  operationId: string;
  error: OfficeProblem;
}

export type OfficeMessage =
  | OfficeSessionMessage
  | OfficeSelectionMessage
  | OfficeProposeMessage
  | OfficeProposedMessage
  | OfficeApplyMessage
  | OfficeGrantedMessage
  | OfficeAppliedMessage
  | OfficeSaveMessage
  | OfficeSavedMessage
  | OfficeFailedMessage;

export class OfficeContractError extends Error {
  readonly problem: OfficeProblem;

  constructor(message: string, problem: OfficeProblem) {
    super(message);
    this.name = 'OfficeContractError';
    this.problem = problem;
  }
}

const ID_RE = /^[A-Za-z0-9_-]{1,128}$/;
const TICKET_RE = /^[A-Za-z0-9_-]{24,256}$/;
const DETAIL_KEY_RE = /^office\.[A-Za-z0-9_.]+$/;
const FORMULA_RE = /^=[^\r\n\u0000]+$/;
const UTC_DATETIME_RE =
  /^([0-9]{4})-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])T([01][0-9]|2[0-3]):([0-5][0-9]):([0-5][0-9])(?:\.([0-9]{1,9}))?Z$/;

const VALID_FORMATS = new Set<OfficeFormat>(['xlsx', 'docx', 'pptx', 'pdf']);
const VALID_SCOPES = new Set<OfficeScope>(['read', 'propose', 'apply', 'save', 'save_copy', 'undo', 'render']);
const PDF_SCOPES = new Set<OfficeScope>(['read', 'save_copy', 'render']);
const VALID_ACTIONS = new Set<OfficeAction>([
  'xlsx.set_values',
  'xlsx.set_formula',
  'docx.replace_text',
  'pptx.set_text',
]);
const VALID_ERROR_CODES = new Set<OfficeErrorCode>([
  'STALE_REVISION',
  'STALE_BINDING',
  'SOURCE_CHANGED',
  'NOT_ALLOWED',
  'UNSUPPORTED',
  'LIMIT_EXCEEDED',
  'OPERATION_MISMATCH',
  'EDITOR_GONE',
  'FILE_BUSY',
  'EXPORT_FAILED',
  'UNKNOWN_OUTCOME',
  'INVALID_REQUEST',
  'UPGRADE_REQUIRED',
  'APPROVAL_EXPIRED',
]);
const VALID_LIMIT_UNITS = new Set<OfficeLimitUnit>(['operations', 'cells', 'bytes']);

function fail(
  message: string,
  code: OfficeErrorCode = 'INVALID_REQUEST',
  detailKey = 'office.error.schemaViolation',
  detailParams?: OfficeDetailParams,
): never {
  const problem: OfficeProblem = {
    code,
    detail_key: detailKey,
    retryable: false,
  };
  if (detailParams !== undefined) {
    problem.detail_params = detailParams;
  }
  throw new OfficeContractError(message, problem);
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function assertExactKeys(obj: Record<string, unknown>, required: readonly string[], optional: readonly string[] = []): void {
  const allowed = new Set<string>([...required, ...optional]);
  for (const key of required) {
    if (!Object.prototype.hasOwnProperty.call(obj, key)) {
      fail(`Missing required property: ${key}`);
    }
  }
  for (const key of Object.keys(obj)) {
    if (!allowed.has(key)) {
      fail(`Unexpected property: ${key}`);
    }
  }
}

function assertIntRange(value: unknown, min: number, max: number, label: string): number {
  if (typeof value !== 'number' || !Number.isInteger(value) || value < min || value > max) {
    fail(`Invalid integer for ${label}`);
  }
  return value;
}

function assertId(value: unknown, label: string): string {
  if (typeof value !== 'string' || !ID_RE.test(value)) {
    fail(`Invalid identifier for ${label}`);
  }
  return value;
}

export function parseStrictUtcTimestamp(value: unknown): Date {
  if (typeof value !== 'string') {
    fail('Timestamp must be a string');
  }
  const match = UTC_DATETIME_RE.exec(value);
  if (!match) {
    fail(`Invalid UTC timestamp format: ${value}`);
  }
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  const hour = Number(match[4]);
  const minute = Number(match[5]);
  const second = Number(match[6]);
  const frac = match[7] ?? '';
  const ms = frac ? Number(frac.slice(0, 3).padEnd(3, '0')) : 0;

  const date = new Date(Date.UTC(year, month - 1, day, hour, minute, second, ms));
  if (
    date.getUTCFullYear() !== year ||
    date.getUTCMonth() !== month - 1 ||
    date.getUTCDate() !== day ||
    date.getUTCHours() !== hour ||
    date.getUTCMinutes() !== minute ||
    date.getUTCSeconds() !== second
  ) {
    fail(`Non-existent calendar date in timestamp: ${value}`);
  }
  return date;
}

function validateBinding(value: unknown): OfficeBinding {
  if (!isPlainObject(value)) {
    fail('binding must be an object');
  }
  assertExactKeys(value, ['documentId', 'editSessionId', 'bindingEpoch']);
  return {
    documentId: assertId(value.documentId, 'binding.documentId'),
    editSessionId: assertId(value.editSessionId, 'binding.editSessionId'),
    bindingEpoch: assertIntRange(value.bindingEpoch, 1, MAX_SAFE_REVISION, 'binding.bindingEpoch'),
  };
}

function validateRect(value: unknown): OfficeRect {
  if (!isPlainObject(value)) {
    fail('range must be an object');
  }
  assertExactKeys(value, ['sheetId', 'rowStart', 'rowEnd', 'colStart', 'colEnd']);
  const rect: OfficeRect = {
    sheetId: assertId(value.sheetId, 'range.sheetId'),
    rowStart: assertIntRange(value.rowStart, 0, 1_048_575, 'range.rowStart'),
    rowEnd: assertIntRange(value.rowEnd, 1, 1_048_576, 'range.rowEnd'),
    colStart: assertIntRange(value.colStart, 0, 16_383, 'range.colStart'),
    colEnd: assertIntRange(value.colEnd, 1, 16_384, 'range.colEnd'),
  };
  if (rect.rowStart >= rect.rowEnd || rect.colStart >= rect.colEnd) {
    fail('Rect must satisfy rowStart < rowEnd and colStart < colEnd', 'INVALID_REQUEST', 'office.error.invalidRange');
  }
  return rect;
}

function validateSpan(value: unknown): OfficeSpan {
  if (!isPlainObject(value)) {
    fail('span must be an object');
  }
  assertExactKeys(value, ['partId', 'paragraphId', 'startUtf16', 'endUtf16', 'textDigest']);
  const span: OfficeSpan = {
    partId: assertId(value.partId, 'span.partId'),
    paragraphId: assertId(value.paragraphId, 'span.paragraphId'),
    startUtf16: assertIntRange(value.startUtf16, 0, MAX_SAFE_REVISION, 'span.startUtf16'),
    endUtf16: assertIntRange(value.endUtf16, 0, MAX_SAFE_REVISION, 'span.endUtf16'),
    textDigest: assertId(value.textDigest, 'span.textDigest'),
  };
  if (span.startUtf16 > span.endUtf16) {
    fail('Span must satisfy startUtf16 <= endUtf16', 'INVALID_REQUEST', 'office.error.invalidSpan');
  }
  return span;
}

function validateShape(value: unknown): OfficeShape {
  if (!isPlainObject(value)) {
    fail('shape must be an object');
  }
  assertExactKeys(value, ['slideId', 'shapeId', 'textDigest']);
  return {
    slideId: assertId(value.slideId, 'shape.slideId'),
    shapeId: assertId(value.shapeId, 'shape.shapeId'),
    textDigest: assertId(value.textDigest, 'shape.textDigest'),
  };
}

function validateSelection(value: unknown): OfficeSelection {
  if (!isPlainObject(value)) {
    fail('selection must be an object');
  }
  switch (value.kind) {
    case 'xlsx.range':
      assertExactKeys(value, ['kind', 'range']);
      return { kind: 'xlsx.range', range: validateRect(value.range) };
    case 'docx.span':
      assertExactKeys(value, ['kind', 'span']);
      return { kind: 'docx.span', span: validateSpan(value.span) };
    case 'pptx.shape':
      assertExactKeys(value, ['kind', 'shape']);
      return { kind: 'pptx.shape', shape: validateShape(value.shape) };
    case 'pdf.region': {
      assertExactKeys(value, ['kind', 'page', 'box']);
      const page = assertIntRange(value.page, 1, 100_000, 'selection.page');
      if (!Array.isArray(value.box) || value.box.length !== 4) {
        fail('selection.box must be a 4-number tuple');
      }
      const coords = value.box.map((n, index) => {
        if (typeof n !== 'number' || !Number.isFinite(n) || n < 0 || n > 1) {
          fail(`selection.box[${index}] must be a finite number in [0, 1]`);
        }
        return n;
      }) as [number, number, number, number];
      if (coords[0] >= coords[2] || coords[1] >= coords[3]) {
        fail(
          'PDF region box must satisfy left < right and top < bottom',
          'INVALID_REQUEST',
          'office.error.invalidRegion',
        );
      }
      return { kind: 'pdf.region', page, box: coords };
    }
    default:
      fail('Unsupported selection kind');
  }
}

function validateCellValue(value: unknown): OfficeCellValue {
  if (value === null || typeof value === 'boolean') {
    return value;
  }
  if (typeof value === 'number') {
    if (!Number.isFinite(value)) {
      fail('Non-finite numbers are not allowed', 'INVALID_REQUEST', 'office.error.invalidNumber');
    }
    return value;
  }
  if (typeof value === 'string') {
    if (value.length > 32_767) {
      fail('Cell string exceeds 32767 characters');
    }
    return value;
  }
  fail('Invalid cell value type');
}

function validateChange(value: unknown): OfficeChange {
  if (!isPlainObject(value)) {
    fail('change item must be an object');
  }
  switch (value.action) {
    case 'xlsx.set_values': {
      assertExactKeys(value, ['action', 'range', 'values']);
      const range = validateRect(value.range);
      if (!Array.isArray(value.values) || value.values.length < 1 || value.values.length > 1000) {
        fail('xlsx.set_values.values must be a 1..1000 row array');
      }
      const expectedRows = range.rowEnd - range.rowStart;
      const expectedCols = range.colEnd - range.colStart;
      if (value.values.length !== expectedRows) {
        fail(
          'xlsx.set_values row count does not match range',
          'INVALID_REQUEST',
          'office.error.matrixShapeMismatch',
        );
      }
      const values: OfficeCellValue[][] = value.values.map((row) => {
        if (!Array.isArray(row) || row.length < 1 || row.length > 256) {
          fail('xlsx.set_values row must have 1..256 columns');
        }
        if (row.length !== expectedCols) {
          fail(
            'xlsx.set_values column count does not match range',
            'INVALID_REQUEST',
            'office.error.matrixShapeMismatch',
          );
        }
        return row.map((cell) => validateCellValue(cell));
      });
      return { action: 'xlsx.set_values', range, values };
    }
    case 'xlsx.set_formula': {
      assertExactKeys(value, ['action', 'range', 'formula']);
      const range = validateRect(value.range);
      if (range.rowEnd - range.rowStart !== 1 || range.colEnd - range.colStart !== 1) {
        fail(
          'xlsx.set_formula must target exactly one cell',
          'INVALID_REQUEST',
          'office.error.formulaTargetNotSingleCell',
        );
      }
      if (
        typeof value.formula !== 'string' ||
        value.formula.length < 1 ||
        value.formula.length > 8192 ||
        !FORMULA_RE.test(value.formula)
      ) {
        fail('Invalid xlsx.set_formula expression');
      }
      return { action: 'xlsx.set_formula', range, formula: value.formula };
    }
    case 'docx.replace_text': {
      assertExactKeys(value, ['action', 'span', 'text']);
      const span = validateSpan(value.span);
      if (typeof value.text !== 'string' || value.text.length > 16_384) {
        fail('Invalid docx.replace_text text');
      }
      return { action: 'docx.replace_text', span, text: value.text };
    }
    case 'pptx.set_text': {
      assertExactKeys(value, ['action', 'shape', 'text']);
      const shape = validateShape(value.shape);
      if (typeof value.text !== 'string' || value.text.length > 16_384) {
        fail('Invalid pptx.set_text text');
      }
      return { action: 'pptx.set_text', shape, text: value.text };
    }
    default:
      fail('Unsupported change action');
  }
}

function changeFamily(action: OfficeAction): 'xlsx' | 'docx' | 'pptx' {
  if (action === 'xlsx.set_values' || action === 'xlsx.set_formula') {
    return 'xlsx';
  }
  if (action === 'docx.replace_text') {
    return 'docx';
  }
  return 'pptx';
}

export function validateChangeBatch(value: unknown): OfficeChange[] {
  if (!Array.isArray(value) || value.length < 1) {
    fail('changes must be a non-empty array');
  }
  if (value.length > MAX_BATCH_OPERATIONS) {
    fail(
      `ChangeBatch exceeds maximum operations (${MAX_BATCH_OPERATIONS})`,
      'LIMIT_EXCEEDED',
      'office.error.batchOperationsExceeded',
      { limit: MAX_BATCH_OPERATIONS, unit: 'operations' },
    );
  }

  const parsed: OfficeChange[] = value.map((item) => validateChange(item));
  const family = changeFamily(parsed[0].action);
  let totalCells = 0;

  for (const change of parsed) {
    if (changeFamily(change.action) !== family) {
      fail('ChangeBatch must not mix actions across different document formats');
    }
    if (change.action === 'xlsx.set_values') {
      totalCells += (change.range.rowEnd - change.range.rowStart) * (change.range.colEnd - change.range.colStart);
    } else if (change.action === 'xlsx.set_formula') {
      totalCells += 1;
    }
    if (totalCells > MAX_BATCH_CELLS) {
      fail(
        `ChangeBatch exceeds maximum cells (${MAX_BATCH_CELLS})`,
        'LIMIT_EXCEEDED',
        'office.error.batchCellsExceeded',
        { limit: MAX_BATCH_CELLS, unit: 'cells' },
      );
    }
  }

  const encodedBytes = new TextEncoder().encode(canonicalJsonString(parsed)).byteLength;
  if (encodedBytes > MAX_BATCH_BYTES) {
    fail(
      `ChangeBatch exceeds maximum payload size (${MAX_BATCH_BYTES} bytes)`,
      'LIMIT_EXCEEDED',
      'office.error.batchSizeExceeded',
      { limit: MAX_BATCH_BYTES, unit: 'bytes' },
    );
  }

  return parsed;
}

function validateProblem(value: unknown): OfficeProblem {
  if (!isPlainObject(value)) {
    fail('error must be a Problem object');
  }
  assertExactKeys(value, ['code', 'detail_key', 'retryable'], ['detail_params']);
  if (typeof value.code !== 'string' || !VALID_ERROR_CODES.has(value.code as OfficeErrorCode)) {
    fail('Invalid Problem.code');
  }
  if (
    typeof value.detail_key !== 'string' ||
    value.detail_key.length < 1 ||
    value.detail_key.length > 128 ||
    !DETAIL_KEY_RE.test(value.detail_key)
  ) {
    fail('Invalid Problem.detail_key');
  }
  if (typeof value.retryable !== 'boolean') {
    fail('Problem.retryable must be a boolean');
  }

  const result: OfficeProblem = {
    code: value.code as OfficeErrorCode,
    detail_key: value.detail_key,
    retryable: value.retryable,
  };

  if (Object.prototype.hasOwnProperty.call(value, 'detail_params')) {
    if (!isPlainObject(value.detail_params)) {
      fail('Problem.detail_params must be an object');
    }
    const keys = Object.keys(value.detail_params);
    if (keys.length < 1) {
      fail('Problem.detail_params must contain at least one diagnostic field');
    }
    assertExactKeys(value.detail_params, [], ['limit', 'unit']);
    const params: OfficeDetailParams = {};
    if (Object.prototype.hasOwnProperty.call(value.detail_params, 'limit')) {
      params.limit = assertIntRange(value.detail_params.limit, 1, MAX_SAFE_REVISION, 'detail_params.limit');
    }
    if (Object.prototype.hasOwnProperty.call(value.detail_params, 'unit')) {
      const unit = value.detail_params.unit;
      if (typeof unit !== 'string' || !VALID_LIMIT_UNITS.has(unit as OfficeLimitUnit)) {
        fail('Invalid Problem.detail_params.unit');
      }
      params.unit = unit as OfficeLimitUnit;
    }
    result.detail_params = params;
  }

  return result;
}

export function validateOfficeMessage(value: unknown): OfficeMessage {
  if (!isPlainObject(value)) {
    fail('Office message must be a JSON object', 'INVALID_REQUEST', 'office.error.invalidMessage');
  }

  if (typeof value.schemaVersion === 'number' && Number.isInteger(value.schemaVersion) && value.schemaVersion !== 1) {
    fail(`Unsupported schemaVersion: ${value.schemaVersion}`, 'UPGRADE_REQUIRED', 'office.error.upgradeRequired');
  }
  if (value.schemaVersion !== 1) {
    fail('schemaVersion must be 1');
  }

  switch (value.type) {
    case 'office.session': {
      assertExactKeys(value, [
        'schemaVersion',
        'type',
        'binding',
        'format',
        'revision',
        'fileVersion',
        'scopes',
        'actions',
        'savedRevision',
      ]);
      const binding = validateBinding(value.binding);
      if (typeof value.format !== 'string' || !VALID_FORMATS.has(value.format as OfficeFormat)) {
        fail('Invalid format');
      }
      const format = value.format as OfficeFormat;
      const revision = assertIntRange(value.revision, 0, MAX_SAFE_REVISION, 'revision');
      const savedRevision = assertIntRange(value.savedRevision, 0, MAX_SAFE_REVISION, 'savedRevision');
      if (savedRevision > revision) {
        fail('savedRevision cannot exceed revision', 'INVALID_REQUEST', 'office.error.invalidRevision');
      }
      const fileVersion = assertId(value.fileVersion, 'fileVersion');

      if (!Array.isArray(value.scopes) || value.scopes.length > 7) {
        fail('scopes must be an array of at most 7 unique scopes');
      }
      const scopesSeen = new Set<OfficeScope>();
      const scopes: OfficeScope[] = value.scopes.map((s) => {
        if (typeof s !== 'string' || !VALID_SCOPES.has(s as OfficeScope)) {
          fail('Invalid scope entry');
        }
        const scope = s as OfficeScope;
        if (scopesSeen.has(scope)) {
          fail('scopes must not contain duplicates');
        }
        if (format === 'pdf' && !PDF_SCOPES.has(scope)) {
          fail(`Scope ${scope} is not allowed for pdf`);
        }
        scopesSeen.add(scope);
        return scope;
      });

      if (!Array.isArray(value.actions) || value.actions.length > 4) {
        fail('actions must be an array of at most 4 unique actions');
      }
      const actionsSeen = new Set<OfficeAction>();
      const actions: OfficeAction[] = value.actions.map((a) => {
        if (typeof a !== 'string' || !VALID_ACTIONS.has(a as OfficeAction)) {
          fail('Invalid action entry');
        }
        const action = a as OfficeAction;
        if (actionsSeen.has(action)) {
          fail('actions must not contain duplicates');
        }
        if (format === 'pdf') {
          fail('pdf format must not declare write actions');
        }
        if (changeFamily(action) !== format) {
          fail(`Action ${action} is incompatible with format ${format}`);
        }
        actionsSeen.add(action);
        return action;
      });

      return {
        schemaVersion: 1,
        type: 'office.session',
        binding,
        format,
        revision,
        fileVersion,
        scopes,
        actions,
        savedRevision,
      };
    }

    case 'office.selection': {
      assertExactKeys(value, ['schemaVersion', 'type', 'binding', 'revision', 'selection']);
      return {
        schemaVersion: 1,
        type: 'office.selection',
        binding: validateBinding(value.binding),
        revision: assertIntRange(value.revision, 0, MAX_SAFE_REVISION, 'revision'),
        selection: validateSelection(value.selection),
      };
    }

    case 'office.propose': {
      assertExactKeys(value, ['schemaVersion', 'type', 'binding', 'operationId', 'expectedRevision', 'changes']);
      return {
        schemaVersion: 1,
        type: 'office.propose',
        binding: validateBinding(value.binding),
        operationId: assertId(value.operationId, 'operationId'),
        expectedRevision: assertIntRange(value.expectedRevision, 0, MAX_SAFE_REVISION, 'expectedRevision'),
        changes: validateChangeBatch(value.changes),
      };
    }

    case 'office.proposed': {
      assertExactKeys(value, [
        'schemaVersion',
        'type',
        'binding',
        'operationId',
        'expectedRevision',
        'proposalId',
        'proposalDigest',
        'expiresAt',
      ]);
      parseStrictUtcTimestamp(value.expiresAt);
      return {
        schemaVersion: 1,
        type: 'office.proposed',
        binding: validateBinding(value.binding),
        operationId: assertId(value.operationId, 'operationId'),
        expectedRevision: assertIntRange(value.expectedRevision, 0, MAX_SAFE_REVISION, 'expectedRevision'),
        proposalId: assertId(value.proposalId, 'proposalId'),
        proposalDigest: assertId(value.proposalDigest, 'proposalDigest'),
        expiresAt: value.expiresAt as string,
      };
    }

    case 'office.apply': {
      assertExactKeys(value, [
        'schemaVersion',
        'type',
        'binding',
        'operationId',
        'expectedRevision',
        'proposalId',
        'proposalDigest',
      ]);
      return {
        schemaVersion: 1,
        type: 'office.apply',
        binding: validateBinding(value.binding),
        operationId: assertId(value.operationId, 'operationId'),
        expectedRevision: assertIntRange(value.expectedRevision, 0, MAX_SAFE_REVISION, 'expectedRevision'),
        proposalId: assertId(value.proposalId, 'proposalId'),
        proposalDigest: assertId(value.proposalDigest, 'proposalDigest'),
      };
    }

    case 'office.granted': {
      assertExactKeys(value, [
        'schemaVersion',
        'type',
        'binding',
        'operationId',
        'expectedRevision',
        'proposalId',
        'proposalDigest',
        'associationId',
        'changes',
        'ticket',
        'executeBefore',
      ]);
      if (typeof value.ticket !== 'string' || !TICKET_RE.test(value.ticket)) {
        fail('Invalid ticket format');
      }
      parseStrictUtcTimestamp(value.executeBefore);
      return {
        schemaVersion: 1,
        type: 'office.granted',
        binding: validateBinding(value.binding),
        operationId: assertId(value.operationId, 'operationId'),
        expectedRevision: assertIntRange(value.expectedRevision, 0, MAX_SAFE_REVISION, 'expectedRevision'),
        proposalId: assertId(value.proposalId, 'proposalId'),
        proposalDigest: assertId(value.proposalDigest, 'proposalDigest'),
        associationId: assertId(value.associationId, 'associationId'),
        changes: validateChangeBatch(value.changes),
        ticket: value.ticket,
        executeBefore: value.executeBefore as string,
      };
    }

    case 'office.applied': {
      assertExactKeys(value, ['schemaVersion', 'type', 'binding', 'operationId', 'revision', 'undoable']);
      if (typeof value.undoable !== 'boolean') {
        fail('undoable must be a boolean');
      }
      return {
        schemaVersion: 1,
        type: 'office.applied',
        binding: validateBinding(value.binding),
        operationId: assertId(value.operationId, 'operationId'),
        revision: assertIntRange(value.revision, 0, MAX_SAFE_REVISION, 'revision'),
        undoable: value.undoable,
      };
    }

    case 'office.save': {
      assertExactKeys(value, [
        'schemaVersion',
        'type',
        'binding',
        'operationId',
        'snapshotRevision',
        'baseFileVersion',
        'contentDigest',
      ]);
      return {
        schemaVersion: 1,
        type: 'office.save',
        binding: validateBinding(value.binding),
        operationId: assertId(value.operationId, 'operationId'),
        snapshotRevision: assertIntRange(value.snapshotRevision, 0, MAX_SAFE_REVISION, 'snapshotRevision'),
        baseFileVersion: assertId(value.baseFileVersion, 'baseFileVersion'),
        contentDigest: assertId(value.contentDigest, 'contentDigest'),
      };
    }

    case 'office.saved': {
      assertExactKeys(value, ['schemaVersion', 'type', 'binding', 'operationId', 'savedRevision', 'fileVersion']);
      return {
        schemaVersion: 1,
        type: 'office.saved',
        binding: validateBinding(value.binding),
        operationId: assertId(value.operationId, 'operationId'),
        savedRevision: assertIntRange(value.savedRevision, 0, MAX_SAFE_REVISION, 'savedRevision'),
        fileVersion: assertId(value.fileVersion, 'fileVersion'),
      };
    }

    case 'office.failed': {
      assertExactKeys(value, ['schemaVersion', 'type', 'binding', 'operationId', 'error']);
      return {
        schemaVersion: 1,
        type: 'office.failed',
        binding: validateBinding(value.binding),
        operationId: assertId(value.operationId, 'operationId'),
        error: validateProblem(value.error),
      };
    }

    default:
      fail('Unsupported Office message type');
  }
}

/**
 * Serialize a JSON-compatible value into RFC 8785 (JCS) canonical JSON.
 */
export function canonicalJsonString(value: unknown): string {
  if (value === null) {
    return 'null';
  }
  if (typeof value === 'boolean') {
    return value ? 'true' : 'false';
  }
  if (typeof value === 'number') {
    if (!Number.isFinite(value)) {
      throw new TypeError('Non-finite numbers are forbidden in canonical JSON');
    }
    return Object.is(value, -0) ? '0' : JSON.stringify(value);
  }
  if (typeof value === 'string') {
    return JSON.stringify(value);
  }
  if (Array.isArray(value)) {
    return `[${value.map((item) => canonicalJsonString(item)).join(',')}]`;
  }
  if (typeof value === 'object') {
    const record = value as Record<string, unknown>;
    // JS `<` / `>` compares strings by UTF-16 code units, matching RFC 8785.
    const keys = Object.keys(record).sort((a, b) => (a < b ? -1 : a > b ? 1 : 0));
    const entries = keys
      .filter((key) => record[key] !== undefined)
      .map((key) => `${JSON.stringify(key)}:${canonicalJsonString(record[key])}`);
    return `{${entries.join(',')}}`;
  }
  throw new TypeError(`Unsupported value type for canonical JSON: ${typeof value}`);
}

function bytesToBase64Url(bytes: Uint8Array): string {
  let binary = '';
  for (let i = 0; i < bytes.length; i += 1) {
    binary += String.fromCharCode(bytes[i]);
  }
  return btoa(binary).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/g, '');
}

/**
 * Compute deterministic SHA-256 base64url digest for a proposal matching Python backend.
 */
export async function computeProposalDigest(
  binding: OfficeBinding,
  expectedRevision: number,
  changes: OfficeChange[],
  schemaVersion: 1 = OFFICE_SCHEMA_VERSION,
): Promise<string> {
  const payload = {
    schemaVersion,
    binding: {
      documentId: binding.documentId,
      editSessionId: binding.editSessionId,
      bindingEpoch: binding.bindingEpoch,
    },
    expectedRevision,
    changes,
  };
  const data = new TextEncoder().encode(canonicalJsonString(payload));
  const hashBuffer = await crypto.subtle.digest('SHA-256', data);
  return bytesToBase64Url(new Uint8Array(hashBuffer));
}
