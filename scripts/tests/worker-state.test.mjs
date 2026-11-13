import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pendingCompletions, acknowledge, writeJson } from '../../.pi/extensions/lib/worker-state.mjs';

function fixture(t, jobs = [{ id: 'test-1', bead: 'example-1', branch: 'example', worktree: '/tmp/example' }]) {
  const dir = mkdtempSync(join(tmpdir(), 'saraswati-monitor-'));
  t.after(() => rmSync(dir, { recursive: true }));
  mkdirSync(join(dir, 'results'));
  writeJson(join(dir, 'manifest.json'), { version: 1, coordinatorSessionId: 'owner', jobs });
  return dir;
}

test('only owning coordinator receives existing completions, once', t => {
  const dir = fixture(t);
  assert.deepEqual(pendingCompletions(dir, 'owner'), []);
  writeJson(join(dir, 'results/test-1.json'), { runId: 'test-1', exitCode: 0, status: 'needs_review' });
  assert.deepEqual(pendingCompletions(dir, 'other'), []);
  const results = pendingCompletions(dir, 'owner');
  assert.equal(results.length, 1);
  assert.equal(results[0].status, 'needs_review');
  acknowledge(dir, results);
  assert.deepEqual(pendingCompletions(dir, 'owner'), []);
});

test('failures are completion events, not success', t => {
  const dir = fixture(t);
  writeJson(join(dir, 'results/test-1.json'), { runId: 'test-1', exitCode: 124, status: 'failed' });
  assert.equal(pendingCompletions(dir, 'owner')[0].exitCode, 124);
});

test('reviewed jobs do not replay after restart', t => {
  const dir = fixture(t, [{ id: 'test-1', reviewed: true }]);
  writeJson(join(dir, 'results/test-1.json'), { runId: 'test-1', exitCode: 0 });
  assert.deepEqual(pendingCompletions(dir, 'owner'), []);
});

test('reject traversal and malformed result data', t => {
  const dir = fixture(t, [{ id: '../escape' }]);
  assert.throws(() => pendingCompletions(dir, 'owner'), /Invalid worker run ID/);
  writeJson(join(dir, 'manifest.json'), { version: 1, coordinatorSessionId: 'owner', jobs: [{ id: 'test-1' }] });
  writeJson(join(dir, 'results/test-1.json'), { runId: 'wrong', exitCode: 0 });
  assert.throws(() => pendingCompletions(dir, 'owner'), /Invalid worker result/);
});

test('missing result after deadline wakes coordinator instead of hanging forever', t => {
  const dir = fixture(t, [{ id: 'test-1', deadlineMs: 100 }]);
  assert.deepEqual(pendingCompletions(dir, 'owner', 99), []);
  assert.equal(pendingCompletions(dir, 'owner', 101)[0].status, 'missing_result_after_deadline');
});

test('missing manifest is safe; partial JSON is retried, not acknowledged', t => {
  const dir = fixture(t);
  writeFileSync(join(dir, 'results/test-1.json'), '{');
  assert.throws(() => pendingCompletions(dir, 'owner'), SyntaxError);
  writeJson(join(dir, 'results/test-1.json'), { runId: 'test-1', exitCode: 0 });
  assert.equal(pendingCompletions(dir, 'owner').length, 1);
  assert.deepEqual(pendingCompletions(join(dir, 'missing'), 'owner'), []);
});
