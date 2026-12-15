import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

import ExcelJS from 'exceljs';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, '..', '..', '..', '..', '..');
const pythonExe = path.join(repoRoot, '.venv', 'Scripts', 'python.exe');

test('Fixture 10: exported hero XLSX opens cleanly in independent ExcelJS parser with intact formulas & styles', async () => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'workpal-office-rt-'));
  const outXlsx = path.join(tmpDir, 'hero_roundtrip.xlsx');
  try {
    const script = [
      'import io, openpyxl',
      'from pathlib import Path',
      'from jiuwenswarm.genesis_office.xlsx_package import patch_xlsx_bytes',
      'wb = openpyxl.Workbook()',
      'ws = wb.active',
      'ws.title = "华东区"',
      'ws["C4"], ws["D4"], ws["E4"] = 400, 480, None',
      'ws["C5"], ws["D5"], ws["E5"] = 320, 368, None',
      'ws["C6"], ws["D6"], ws["E6"] = 280, 294, None',
      'ws["C7"], ws["D7"], ws["E7"] = 0, 150, None',
      'for r in range(4, 8):',
      '    ws[f"C{r}"].number_format = "¥#,##0"',
      '    ws[f"D{r}"].number_format = "¥#,##0"',
      '    ws[f"E{r}"].number_format = "0.0%"',
      'buf = io.BytesIO(); wb.save(buf)',
      'changes = [',
      '  {"action": "xlsx.set_values", "range": {"sheetId": "华东区", "rowStart": 3, "rowEnd": 4, "colStart": 3, "colEnd": 4}, "values": [[440]]},',
      '  {"action": "xlsx.set_formula", "range": {"sheetId": "华东区", "rowStart": 3, "rowEnd": 4, "colStart": 4, "colEnd": 5}, "formula": "=IF(C4=0,\\"\\",(D4-C4)/C4)"},',
      '  {"action": "xlsx.set_formula", "range": {"sheetId": "华东区", "rowStart": 4, "rowEnd": 5, "colStart": 4, "colEnd": 5}, "formula": "=IF(C5=0,\\"\\",(D5-C5)/C5)"},',
      '  {"action": "xlsx.set_formula", "range": {"sheetId": "华东区", "rowStart": 5, "rowEnd": 6, "colStart": 4, "colEnd": 5}, "formula": "=IF(C6=0,\\"\\",(D6-C6)/C6)"},',
      '  {"action": "xlsx.set_formula", "range": {"sheetId": "华东区", "rowStart": 6, "rowEnd": 7, "colStart": 4, "colEnd": 5}, "formula": "=IF(C7=0,\\"\\",(D7-C7)/C7)"},',
      ']',
      'exported = patch_xlsx_bytes(buf.getvalue(), changes)',
      `Path(${JSON.stringify(outXlsx)}).write_bytes(exported)`,
    ].join('\n');

    execFileSync(pythonExe, ['-c', script], { cwd: repoRoot, stdio: 'pipe' });

    const workbook = new ExcelJS.Workbook();
    await workbook.xlsx.readFile(outXlsx);

    const sheet = workbook.getWorksheet('华东区');
    assert.ok(sheet, 'Expected worksheet 华东区');
    assert.equal(sheet.getCell('D4').value, 440);
    assert.equal(sheet.getCell('D4').numFmt, '¥#,##0');

    const e4Val = sheet.getCell('E4').value;
    assert.equal(typeof e4Val, 'object');
    assert.equal(e4Val.formula, 'IF(C4=0,"",(D4-C4)/C4)');
    assert.equal(sheet.getCell('E4').numFmt, '0.0%');

    const e7Val = sheet.getCell('E7').value;
    assert.equal(e7Val.formula, 'IF(C7=0,"",(D7-C7)/C7)');
    assert.equal(sheet.getCell('E7').numFmt, '0.0%');
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});
