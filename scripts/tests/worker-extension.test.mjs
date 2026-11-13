import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import extension from '../../.pi/extensions/worker-completions.ts';
import { writeJson } from '../../.pi/extensions/lib/worker-state.mjs';

test('extension queues an automatic follow-up on startup and cleans up on shutdown', async t => {
  const cwd = mkdtempSync(join(tmpdir(), 'saraswati-extension-'));
  t.after(() => rmSync(cwd, { recursive: true }));
  const state = join(cwd, '.pi/worker-state');
  mkdirSync(join(state, 'results'), { recursive: true });
  writeJson(join(state, 'manifest.json'), { version: 1, coordinatorSessionId: 'owner', jobs: [{ id: 'run-1', bead: 'test-1' }] });
  writeJson(join(state, 'results/run-1.json'), { runId: 'run-1', exitCode: 0, status: 'needs_review' });
  const handlers = new Map();
  const messages = [];
  extension({ on: (event, fn) => handlers.set(event, fn), registerCommand() {},
    sendMessage: (message, options) => messages.push({ message, options }) });
  const ctx = { cwd, sessionManager: { getSessionId: () => 'owner' }, hasUI: false };
  try {
    await handlers.get('session_start')({}, ctx);
    assert.equal(messages.length, 1);
    assert.equal(messages[0].options.triggerTurn, true);
    assert.equal(messages[0].options.deliverAs, 'followUp');
    assert.equal(messages[0].message.customType, 'saraswati-worker-completions');
    await handlers.get('session_shutdown')({});
    await handlers.get('session_start')({}, ctx);
    assert.equal(messages.length, 1, 'reload must not duplicate the completion');
  } finally {
    await handlers.get('session_shutdown')({});
  }
});

test('registered claim handler reclaims coordinator ownership, notifies UI, and replays unreviewed completions exactly once after ack', async t => {
  const cwd = mkdtempSync(join(tmpdir(), 'saraswati-extension-claim-'));
  t.after(() => rmSync(cwd, { recursive: true }));
  const state = join(cwd, '.pi/worker-state');
  mkdirSync(join(state, 'results'), { recursive: true });
  // Previously owned by 'old-session', job was acknowledged in notified.json, but unreviewed (reviewed: false)
  writeJson(join(state, 'manifest.json'), {
    version: 1,
    coordinatorSessionId: 'old-session',
    jobs: [{ id: 'run-recovery-1', bead: 'test-recovery' }]
  });
  writeJson(join(state, 'results/run-recovery-1.json'), {
    runId: 'run-recovery-1',
    exitCode: 0,
    status: 'needs_review'
  });
  writeJson(join(state, 'notified.json'), ['run-recovery-1']);

  const handlers = new Map();
  const commands = new Map();
  const messages = [];
  extension({
    on: (event, fn) => handlers.set(event, fn),
    registerCommand: (name, cmd) => commands.set(name, cmd),
    sendMessage: (message, options) => messages.push({ message, options })
  });

  const uiNotifications = [];
  const ctx = {
    cwd,
    sessionManager: { getSessionId: () => 'new-session' },
    hasUI: true,
    ui: { notify: (msg, level) => uiNotifications.push({ msg, level }) }
  };

  try {
    // Start session as 'new-session' - not owner yet, so no messages dispatched
    await handlers.get('session_start')({}, ctx);
    assert.equal(messages.length, 0, 'session_start before claim must not dispatch messages for other owner');

    // Execute registered claim handler
    const claimCmd = commands.get('worker-monitor');
    assert.ok(claimCmd, 'worker-monitor command must be registered');
    await claimCmd.handler('claim', ctx);

    // After claim, recovery triggers sendMessage followUp with triggerTurn
    assert.equal(messages.length, 1, 'claim must replay the unreviewed completion');
    assert.equal(messages[0].options.triggerTurn, true);
    assert.equal(messages[0].options.deliverAs, 'followUp');
    assert.equal(messages[0].message.customType, 'saraswati-worker-completions');
    assert.equal(messages[0].message.details.completed[0].runId, 'run-recovery-1');
    assert.ok(uiNotifications.some(n => n.msg.includes('This session owns worker completion notifications.')));

    // Second scan / status check: exactly once after ack
    await claimCmd.handler('', ctx);
    assert.equal(messages.length, 1, 'subsequent status/scan must not duplicate replayed event');

    // Simulate session reload: still exactly once
    await handlers.get('session_shutdown')({});
    await handlers.get('session_start')({}, ctx);
    assert.equal(messages.length, 1, 'reload after recovery must not duplicate completion');
  } finally {
    await handlers.get('session_shutdown')({});
  }
});
