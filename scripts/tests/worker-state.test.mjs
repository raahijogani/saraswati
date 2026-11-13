import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pendingCompletions, acknowledge, writeJson, claimCoordinator, readJson } from '../../.pi/extensions/lib/worker-state.mjs';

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

test('acknowledge-before-review then explicit claim same owner and new owner replays unreviewed jobs with dedup', t => {
  const dir = fixture(t, [{ id: 'test-1', bead: 'example-1', branch: 'example', worktree: '/tmp/example' }]);
  writeJson(join(dir, 'results/test-1.json'), { runId: 'test-1', exitCode: 0, status: 'needs_review' });

  // Initial scan finds pending completion and acknowledges it
  const initial = pendingCompletions(dir, 'owner');
  assert.equal(initial.length, 1);
  assert.equal(initial[0].runId, 'test-1');
  acknowledge(dir, initial);

  // Ordinary scan/reload dedup: nothing pending
  assert.deepEqual(pendingCompletions(dir, 'owner'), []);

  // Explicit claim with same owner replays the unreviewed completed job
  claimCoordinator(dir, 'owner');
  const replayedSameOwner = pendingCompletions(dir, 'owner');
  assert.equal(replayedSameOwner.length, 1);
  assert.equal(replayedSameOwner[0].runId, 'test-1');
  acknowledge(dir, replayedSameOwner);

  // Ordinary scan dedup after acknowledgment
  assert.deepEqual(pendingCompletions(dir, 'owner'), []);

  // Explicit claim with new owner transfers ownership and replays unreviewed completed job
  claimCoordinator(dir, 'new-owner');
  const replayedNewOwner = pendingCompletions(dir, 'new-owner');
  assert.equal(replayedNewOwner.length, 1);
  assert.equal(replayedNewOwner[0].runId, 'test-1');

  // Old owner cannot consume after ownership transfer
  assert.deepEqual(pendingCompletions(dir, 'owner'), []);

  // Acknowledge new owner, subsequent ordinary scan dedup
  acknowledge(dir, replayedNewOwner);
  assert.deepEqual(pendingCompletions(dir, 'new-owner'), []);
});

test('reviewed jobs never replay, old owner cannot consume, and historical notifications preserved', t => {
  const dir = fixture(t, [
    { id: 'reviewed-1', reviewed: true },
    { id: 'unreviewed-1', reviewed: false },
  ]);
  writeJson(join(dir, 'results/reviewed-1.json'), { runId: 'reviewed-1', exitCode: 0, status: 'ok' });
  writeJson(join(dir, 'results/unreviewed-1.json'), { runId: 'unreviewed-1', exitCode: 0, status: 'needs_review' });
  // Seed notified.json with historical unknown job, reviewed job, and unreviewed job
  writeJson(join(dir, 'notified.json'), ['historical-archived', 'reviewed-1', 'unreviewed-1']);

  // Before claim, unreviewed-1 is already acknowledged so 0 pending
  assert.deepEqual(pendingCompletions(dir, 'owner'), []);

  // Explicit claim with new owner
  claimCoordinator(dir, 'new-owner');

  // Old owner cannot consume
  assert.deepEqual(pendingCompletions(dir, 'owner'), []);

  // New owner receives ONLY unreviewed job; reviewed job is never replayed
  const pending = pendingCompletions(dir, 'new-owner');
  assert.equal(pending.length, 1);
  assert.equal(pending[0].runId, 'unreviewed-1');

  // Verify notified.json still contains historical-archived and reviewed-1
  const notified = readJson(join(dir, 'notified.json'), []);
  assert.ok(notified.includes('historical-archived'), 'historical notification must be preserved');
  assert.ok(notified.includes('reviewed-1'), 'reviewed job notification must be preserved');
  assert.ok(!notified.includes('unreviewed-1'), 'unreviewed job must be removed from notified');
});

test('invalid manifest/IDs cause validation without partial ownership or ledger change', t => {
  const dir = fixture(t, [{ id: 'test-1' }]);
  writeJson(join(dir, 'notified.json'), ['test-1', 'keep-me']);

  // 1. Invalid version
  writeJson(join(dir, 'manifest.json'), { version: 2, coordinatorSessionId: 'owner', jobs: [{ id: 'test-1' }] });
  assert.throws(() => claimCoordinator(dir, 'new-owner'), /Invalid worker manifest version/);
  // Ownership and notified ledger unchanged
  assert.equal(readJson(join(dir, 'manifest.json')).coordinatorSessionId, 'owner');
  assert.deepEqual(readJson(join(dir, 'notified.json')), ['test-1', 'keep-me']);

  // 2. Invalid jobs array
  writeJson(join(dir, 'manifest.json'), { version: 1, coordinatorSessionId: 'owner', jobs: 'not-an-array' });
  assert.throws(() => claimCoordinator(dir, 'new-owner'), /Invalid worker manifest jobs/);
  assert.equal(readJson(join(dir, 'manifest.json')).coordinatorSessionId, 'owner');
  assert.deepEqual(readJson(join(dir, 'notified.json')), ['test-1', 'keep-me']);

  // 3. Invalid job ID
  writeJson(join(dir, 'manifest.json'), { version: 1, coordinatorSessionId: 'owner', jobs: [{ id: '../traversal-attack' }] });
  assert.throws(() => claimCoordinator(dir, 'new-owner'), /Invalid worker run ID/);
  assert.equal(readJson(join(dir, 'manifest.json')).coordinatorSessionId, 'owner');
  assert.deepEqual(readJson(join(dir, 'notified.json')), ['test-1', 'keep-me']);
});
