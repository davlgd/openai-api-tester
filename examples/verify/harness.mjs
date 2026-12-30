// This harness uses only process input, output and exit codes.
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const cwd = fileURLToPath(new URL('.', import.meta.url));
const cli = process.argv[2] || 'openai-api-tester';
const python = process.argv[3] || 'python';

function invoke(binary, args, input, status) {
  const result = spawnSync(binary, args, { cwd, input, timeout: 15000 });
  if (result.error) throw result.error;
  assert.equal(result.status, status);
  return result.stdout;
}

function read(operation, args, bytes, code, outcome) {
  const data = invoke(cli, [operation, ...args, '--json'], bytes, code);
  const report = JSON.parse(data.toString('utf8'));
  assert.equal(report.operation, operation);
  assert.equal(report.outcome, outcome);
  assert.equal(report.profile, 'responses-sse/1');
  assert.equal(report.ruleset, 'responses/1');
  return report;
}

const archive = read('replay', ['archive.json'], '', 0, 'pass');
assert.equal(archive.schema, 'oat.report/1');
assert.equal(archive.finding.rule, 'index.collision');
console.log('archive', archive.outcome);
for (const [variant, code, outcome] of [
  ['collision', 1, 'fail'], ['lost', 1, 'fail'], ['swapped', 1, 'fail'],
  ['cut', 3, 'inconclusive'], ['ambiguous', 3, 'inconclusive'],
  ['final', 1, 'fail'], ['fixed', 0, 'pass'],
]) {
  const bytes = invoke(python, ['convert.py', variant], '', 0);
  const report = read('verify', ['-', '--expect', 'expected.json'], bytes, code, outcome);
  assert.equal(report.schema, 'oat.verification/1');
  assert.equal(report.definition, 'oat.expect/1');
  assert.deepEqual(Object.keys(report.checks).sort(), ['arguments', 'completed-output', 'mapping', 'structure']);
  if (code === 0) assert.ok(Object.values(report.checks).every(row => row.outcome === 'pass'));
  console.log(variant, report.outcome);
}
