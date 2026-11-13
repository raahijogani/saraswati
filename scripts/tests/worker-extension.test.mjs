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
