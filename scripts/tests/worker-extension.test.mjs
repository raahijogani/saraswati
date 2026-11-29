import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, rmSync, statSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import extension from '../../.pi/extensions/worker-completions.ts';
import { QUOTA_EVENT } from '../../.pi/extensions/lib/worker-quota.mjs';
import { readJson, writeJson } from '../../.pi/extensions/lib/worker-state.mjs';

// Unit tests preserve the explicit-claim behavior; production defaults to
// automatic ownership so detached completions wake the active coordinator.
process.env.SARASWATI_AUTO_CLAIM_WORKERS = '0';

function coordinator(t, owner = 'this-session') {
  const cwd = mkdtempSync(join(tmpdir(), 'saraswati-extension-'));
  const state = join(cwd, '.pi/worker-state');
  const pausePath = join(state, 'quota-pause.json');
  const manifestPath = join(state, 'manifest.json');
  const notifiedPath = join(state, 'notified.json');
  mkdirSync(join(state, 'results'), { recursive: true });
  writeJson(manifestPath, { version: 1, coordinatorSessionId: owner, jobs: [] });
  function complete(id, reviewed = false) {
    const manifest = readJson(manifestPath, null);
    manifest.jobs.push({ id, bead: 'test-1', reviewed });
    writeJson(manifestPath, manifest);
    writeJson(join(state, 'results', `${id}.json`), { runId: id, exitCode: 0, status: 'needs_review' });
  }
  const handlers = new Map();
  const listeners = new Set();
  const commands = new Map();
  const messages = [];
  const notifications = [];
  const runtime = { idle: true, pending: false, aborts: 0, sendError: false, now: 1_800_000_000_000 };
  t.mock.method(Date, 'now', () => runtime.now);
  extension({
    on: (event, fn) => handlers.set(event, fn),
    events: { on: (name, fn) => {
      assert.equal(name, QUOTA_EVENT);
      listeners.add(fn);
      return () => listeners.delete(fn);
    } },
    registerCommand: (name, cmd) => commands.set(name, cmd),
    sendMessage: (message, options) => {
      if (runtime.sendError) throw new Error('queue unavailable');
      messages.push({ message, options });
    },
  });
  const ctx = {
    cwd, hasUI: true, sessionManager: { getSessionId: () => 'this-session' },
    isIdle: () => runtime.idle,
    hasPendingMessages: () => runtime.pending,
    abort: () => runtime.aborts++,
    ui: { notify: msg => notifications.push(msg) },
  };
  const event = name => handlers.get(name)({}, ctx);
  const emit = (changes = {}) => {
    for (const fn of listeners) fn({ sessionId: 'this-session', observedAt: runtime.now,
      fiveHourUsed: 10, weeklyUsed: 18, fiveHourResetAt: runtime.now + 600_000, ...changes });
  };
  const command = args => commands.get('worker-monitor').handler(args, ctx);
  t.after(() => {
    event('session_shutdown');
    rmSync(cwd, { recursive: true });
  });
  event('session_start');
  return { event, emit, command, complete, messages, notifications, runtime, pausePath, manifestPath, notifiedPath, listeners };
}

test('new coordinator automatically claims worker ownership and wakes on completion', t => {
  const previous = process.env.SARASWATI_AUTO_CLAIM_WORKERS;
  delete process.env.SARASWATI_AUTO_CLAIM_WORKERS;
  try {
    const c = coordinator(t, 'old-session');
    assert.equal(readJson(c.manifestPath, null).coordinatorSessionId, 'this-session');
    c.complete('run-auto-claim');
    c.emit();
    assert.equal(c.messages[0].message.details.completed[0].runId, 'run-auto-claim');
  } finally {
    process.env.SARASWATI_AUTO_CLAIM_WORKERS = previous ?? '0';
  }
});

test('ordinary recovery waits for fresh owned telemetry and idle, then acknowledges only once', async t => {
  const c = coordinator(t);
  c.complete('run-1');
  await c.command('status');
  assert.equal(c.messages.length, 0);
  c.emit({ sessionId: 'other' });
  assert.equal(c.messages.length, 0);
  c.runtime.idle = false;
  c.emit();
  c.runtime.idle = true;
  c.runtime.pending = true;
  c.event('agent_settled');
  assert.equal(c.messages.length, 0);
  c.runtime.pending = false;
  c.event('agent_settled');
  assert.equal(c.messages[0].message.customType, 'saraswati-worker-completions');
  assert.deepEqual(c.messages[0].options, { triggerTurn: true, deliverAs: 'followUp' });
  assert.deepEqual(readJson(c.notifiedPath, []), ['run-1']);
  c.event('session_shutdown');
  assert.equal(c.listeners.size, 0);
  c.event('session_start');
  c.emit();
  assert.equal(c.messages.length, 1);
});

test('98% latches before model/tool boundaries but does not interrupt active work from the ticker', t => {
  const c = coordinator(t);
  c.complete('run-1');
  c.runtime.idle = false;
  c.emit({ fiveHourUsed: 97.99 });
  assert.equal(c.event('tool_call'), undefined);
  const resetAt = c.runtime.now + 1000;
  c.emit({ fiveHourUsed: 98, fiveHourResetAt: resetAt });
  assert.equal(c.runtime.aborts, 0);
  assert.equal(c.messages.length, 0);
  assert.equal(readJson(c.pausePath, null).fiveHour.resetAt, resetAt);
  assert.equal(statSync(c.pausePath).mode & 0o777, 0o600);
  assert.deepEqual(c.event('tool_call'), { block: true, reason: 'Worker coordinator paused: five-hour guard.' });
  c.event('turn_end');
  assert.equal(c.runtime.aborts, 1);
  c.event('turn_start');
  assert.equal(c.runtime.aborts, 2);
  c.event('before_agent_start');
  assert.equal(c.runtime.aborts, 3);
});

test('confirmed rollover wakes once after reload and replays previously notified unreviewed results', t => {
  const c = coordinator(t);
  c.complete('replay');
  c.complete('already-reviewed', true);
  writeJson(c.notifiedPath, ['replay', 'already-reviewed', 'historical']);
  const resetAt = c.runtime.now + 1000;
  c.emit({ fiveHourUsed: 99, fiveHourResetAt: resetAt });
  c.complete('new-result');
  c.emit({ fiveHourUsed: 0, fiveHourResetAt: resetAt + 600_000 });
  assert.equal(c.messages.length, 0, 'a drop before the old reset is not a rollover');
  c.event('session_shutdown');
  c.event('session_start');
  c.runtime.now = resetAt + 1;
  c.emit({ fiveHourUsed: 0, fiveHourResetAt: resetAt });
  c.emit({ fiveHourUsed: 0, fiveHourResetAt: null });
  c.emit({ fiveHourUsed: 0, weeklyUsed: 49 });
  c.emit({ fiveHourUsed: 0, weeklyUsed: null });
  assert.equal(c.messages.length, 1);
  assert.equal(c.messages[0].message.customType, 'saraswati-quota-resume');
  assert.deepEqual(c.messages[0].message.details.completed.map(result => result.runId), ['replay', 'new-result']);
  assert.deepEqual(readJson(c.notifiedPath, []), ['replay', 'already-reviewed', 'historical', 'new-result']);
  assert.equal(readJson(c.pausePath, null).fiveHour, null);
  c.emit();
  c.event('session_shutdown');
  c.event('session_start');
  c.emit();
  assert.equal(c.messages.length, 1);
});

test('rollover with no Gemini result still wakes, and a failed enqueue retains the pause', t => {
  const c = coordinator(t);
  c.emit({ fiveHourUsed: 98, fiveHourResetAt: c.runtime.now + 1 });
  c.runtime.now += 2;
  c.runtime.sendError = true;
  c.emit({ fiveHourUsed: 0 });
  assert.equal(c.messages.length, 0);
  assert.ok(readJson(c.pausePath, null).fiveHour);
  c.runtime.sendError = false;
  c.event('agent_settled');
  assert.equal(c.messages[0].message.customType, 'saraswati-quota-resume');
  assert.deepEqual(c.messages[0].message.details.completed, []);
});

test('a manual pause survives reset and reload until explicit claim', async t => {
  const c = coordinator(t);
  const resetAt = c.runtime.now + 1;
  c.emit({ fiveHourUsed: 98, fiveHourResetAt: resetAt });
  await c.command('pause');
  c.event('session_shutdown');
  c.event('session_start');
  c.runtime.now = resetAt + 1;
  c.emit({ fiveHourUsed: 0 });
  assert.equal(c.messages.length, 0);
  assert.equal(c.event('tool_call').reason, 'Worker coordinator paused: manual.');
  await c.command('claim');
  assert.equal(c.messages[0].message.customType, 'saraswati-quota-resume');
  assert.equal(readJson(c.pausePath, null).manual, false);
});

test('claim replays acked work, but a non-owner cannot pause or wake it and is not tool-gated', async t => {
  const c = coordinator(t, 'old-session');
  c.complete('run-recovery');
  writeJson(c.notifiedPath, ['run-recovery']);
  c.emit({ fiveHourUsed: 99 });
  await c.command('pause');
  c.event('turn_start');
  assert.equal(c.runtime.aborts, 0);
  assert.equal(c.event('tool_call'), undefined);
  assert.equal(readJson(c.pausePath, null), null);
  assert.equal(c.messages.length, 0);
  c.emit();
  await c.command('claim');
  assert.equal(readJson(c.manifestPath, null).coordinatorSessionId, 'this-session');
  assert.match(c.notifications.at(-1), /This session owns/);
  assert.equal(c.messages[0].message.details.completed[0].runId, 'run-recovery');
  await c.command('status');
  assert.match(c.notifications.at(-1), /Worker quota gate: 98% five-hour\./);
  assert.equal(c.messages.length, 1);
});

test('missing, stale, future, or out-of-order usage cannot unlock protected boundaries', t => {
  const c = coordinator(t);
  c.emit();
  const old = c.runtime.now;
  c.runtime.now += 90_000;
  assert.equal(c.event('tool_call'), undefined);
  c.runtime.now++;
  assert.match(c.event('tool_call').reason, /telemetry unavailable/);
  c.emit({ observedAt: c.runtime.now + 1 });
  assert.match(c.event('tool_call').reason, /telemetry unavailable/);
  c.emit({ fiveHourUsed: null, weeklyUsed: null });
  c.emit({ observedAt: old });
  assert.match(c.event('tool_call').reason, /telemetry unavailable/);
  c.emit({ weeklyUsed: 49 });
  assert.equal(c.event('tool_call'), undefined);
  c.emit({ weeklyUsed: null });
  assert.equal(c.event('tool_call'), undefined);
});

test('missing reset telemetry fails closed; later complete high telemetry can establish the window', t => {
  const c = coordinator(t);
  c.emit({ fiveHourUsed: 98, fiveHourResetAt: null, weeklyUsed: null });
  assert.equal(readJson(c.pausePath, null).fiveHour.resetAt, null);
  c.emit({ fiveHourUsed: 0 });
  assert.equal(c.messages.length, 0);
  c.runtime.now++;
  c.emit({ fiveHourUsed: 99, fiveHourResetAt: c.runtime.now + 1 });
  c.runtime.now += 2;
  c.emit({ fiveHourUsed: 0 });
  assert.equal(c.messages[0].message.customType, 'saraswati-quota-resume');
});
