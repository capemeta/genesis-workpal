import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

import {
  OfficeContractError,
  canonicalJsonString,
  computeProposalDigest,
  validateOfficeMessage,
} from '../node_modules/.cache/office-contract/contract.mjs';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const schemaPath = path.resolve(
  __dirname,
  '..',
  '..',
  '..',
  '..',
  'genesis_office',
  'schemas',
  'office_messages_v1.json',
);

const schema = JSON.parse(fs.readFileSync(schemaPath, 'utf-8'));

test('all 10 canonical examples in office_messages_v1.json pass TS validator', () => {
  assert.equal(schema.examples.length, 10);
  const types = schema.examples.map((example) => validateOfficeMessage(structuredClone(example)).type);
  assert.deepEqual(types, [
    'office.session',
    'office.selection',
    'office.propose',
    'office.proposed',
    'office.apply',
    'office.granted',
    'office.applied',
    'office.save',
    'office.saved',
    'office.failed',
  ]);
});

test('RFC 8785 canonical JSON and proposalDigest are deterministic and order-invariant', async () => {
  const a = { b: 1.0, a: -0, c: [true, null, '中文\n换行'] };
  const b = { c: [true, null, '中文\n换行'], a: 0, b: 1 };
  assert.equal(canonicalJsonString(a), '{"a":0,"b":1,"c":[true,null,"中文\\n换行"]}');
  assert.equal(canonicalJsonString(a), canonicalJsonString(b));

  const propose = schema.examples[2];
  const digest1 = await computeProposalDigest(propose.binding, propose.expectedRevision, propose.changes);
  const digest2 = await computeProposalDigest(
    { bindingEpoch: 3, editSessionId: 'ed_C', documentId: 'doc_A' },
    12,
    structuredClone(propose.changes),
  );
  assert.equal(digest1, digest2);
  assert.equal(digest1.length, 43);
  assert.ok(!digest1.includes('='));

  const repoRoot = path.resolve(__dirname, '..', '..', '..', '..', '..');
  const pythonExe = path.join(repoRoot, '.venv', 'Scripts', 'python.exe');
  const pyDigest = execFileSync(
    pythonExe,
    [
      '-c',
      'from jiuwenswarm.genesis_office.contract import load_message_schema, compute_proposal_digest; p = load_message_schema()["examples"][2]; print(compute_proposal_digest(p["binding"], p["expectedRevision"], p["changes"]), end="")',
    ],
    { cwd: repoRoot, encoding: 'utf-8' },
  );
  assert.equal(digest1, pyDigest, 'TS and Python RFC 8785 proposalDigest must match bit-for-bit');
});

test('rejects invalid schema and domain edge cases consistently with backend', () => {
  const binding = { documentId: 'doc_A', editSessionId: 'ed_C', bindingEpoch: 3 };

  // Upgrade required
  const futureMsg = structuredClone(schema.examples[0]);
  futureMsg.schemaVersion = 2;
  assert.throws(
    () => validateOfficeMessage(futureMsg),
    (err) => err instanceof OfficeContractError && err.problem.code === 'UPGRADE_REQUIRED',
  );

  // Mixed format batch
  const mixedBatch = {
    schemaVersion: 1,
    type: 'office.propose',
    binding,
    operationId: 'op_mix',
    expectedRevision: 12,
    changes: [
      {
        action: 'xlsx.set_formula',
        range: { sheetId: 's1', rowStart: 0, rowEnd: 1, colStart: 0, colEnd: 1 },
        formula: '=1+1',
      },
      {
        action: 'pptx.set_text',
        shape: { slideId: 'sl1', shapeId: 'sh1', textDigest: 'd1' },
        text: 'hello',
      },
    ],
  };
  assert.throws(
    () => validateOfficeMessage(mixedBatch),
    (err) => err instanceof OfficeContractError && err.problem.code === 'INVALID_REQUEST',
  );

  // Non-existent calendar date
  const badDate = structuredClone(schema.examples[3]);
  badDate.expiresAt = '2026-02-30T03:10:00Z';
  assert.throws(
    () => validateOfficeMessage(badDate),
    (err) => err instanceof OfficeContractError && err.problem.code === 'INVALID_REQUEST',
  );

  // Short ticket
  const shortTicket = structuredClone(schema.examples[5]);
  shortTicket.ticket = 'short_ticket';
  assert.throws(
    () => validateOfficeMessage(shortTicket),
    (err) => err instanceof OfficeContractError && err.problem.code === 'INVALID_REQUEST',
  );

  // Leaking field in detail_params
  const leakingError = structuredClone(schema.examples[9]);
  leakingError.error.detail_params = { path: '/etc/passwd' };
  assert.throws(
    () => validateOfficeMessage(leakingError),
    (err) => err instanceof OfficeContractError && err.problem.code === 'INVALID_REQUEST',
  );

  // Multi-cell formula
  const multiCellFormula = structuredClone(schema.examples[2]);
  multiCellFormula.changes[0].range.rowEnd = 5;
  assert.throws(
    () => validateOfficeMessage(multiCellFormula),
    (err) => err instanceof OfficeContractError && err.problem.code === 'INVALID_REQUEST',
  );

  // Exceeding 100 operations -> LIMIT_EXCEEDED with diagnostic params
  const tooManyOps = {
    schemaVersion: 1,
    type: 'office.propose',
    binding,
    operationId: 'op_many',
    expectedRevision: 1,
    changes: Array.from({ length: 101 }, (_, idx) => ({
      action: 'xlsx.set_formula',
      range: { sheetId: 's1', rowStart: idx, rowEnd: idx + 1, colStart: 0, colEnd: 1 },
      formula: '=1+1',
    })),
  };
  assert.throws(
    () => validateOfficeMessage(tooManyOps),
    (err) =>
      err instanceof OfficeContractError &&
      err.problem.code === 'LIMIT_EXCEEDED' &&
      err.problem.detail_params?.unit === 'operations' &&
      err.problem.detail_params?.limit === 100,
  );
});
