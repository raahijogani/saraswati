/** Deterministic worker completion wakeups. No model polling or task auto-approval. */
import { join } from 'node:path';
import { mkdirSync } from 'node:fs';
import type { ExtensionAPI, ExtensionContext } from '@earendil-works/pi-coding-agent';
import { pendingCompletions, acknowledge, readJson, writeJson } from './lib/worker-state.mjs';

export default function (pi: ExtensionAPI) {
  let timer: ReturnType<typeof setInterval> | undefined;
  let lastError = '';
  let context: ExtensionContext | undefined;
  let directory = '';

  function scan() {
    if (!context) return;
    try {
      const completed = pendingCompletions(directory, context.sessionManager.getSessionId());
      if (!completed.length) return;
      pi.sendMessage({
        customType: 'saraswati-worker-completions',
        content: `Automated worker completion event, not a new user request. Continue the authorized autonomous development objective. Read these structured results and actual diffs; run relevant checks before integration or closing Beads. Review failures rather than blindly retrying. After integration, select newly unblocked bounded Gemini tasks and keep the pipeline moving.\n${JSON.stringify(completed, null, 2)}`,
        display: true,
        details: { completed },
      }, { triggerTurn: true, deliverAs: 'followUp' });
      acknowledge(directory, completed);
      lastError = '';
    } catch (error) {
      const message = String(error);
      if (message !== lastError && context.hasUI) context.ui.notify(`Worker monitor: ${message}`, 'error');
      lastError = message;
    }
  }

  pi.on('session_start', async (_event, ctx) => {
    if (timer) clearInterval(timer);
    context = ctx;
    directory = join(ctx.cwd, '.pi', 'worker-state');
    scan(); // Recover completions produced while Pi was offline.
    timer = setInterval(scan, 2000);
    timer.unref();
  });

  pi.on('session_shutdown', async () => {
    if (timer) clearInterval(timer);
    timer = undefined;
    context = undefined;
  });

  pi.registerCommand('worker-monitor', {
    description: 'Worker completion monitor: claim this coordinator session, scan, or show status',
    handler: async (args, ctx) => {
      const state = join(ctx.cwd, '.pi', 'worker-state');
      const path = join(state, 'manifest.json');
      if (args.trim() === 'claim') {
        mkdirSync(state, { recursive: true });
        const manifest = readJson(path, { version: 1, jobs: [] });
        manifest.coordinatorSessionId = ctx.sessionManager.getSessionId();
        writeJson(path, manifest);
        context = ctx;
        directory = state;
        scan();
        ctx.ui.notify('This session owns worker completion notifications.', 'info');
      } else {
        scan();
        const manifest = readJson(path, null);
        ctx.ui.notify(manifest ? `Worker monitor owner: ${manifest.coordinatorSessionId}; ${manifest.jobs.length} recorded runs.` : 'No worker manifest configured.', 'info');
      }
    },
  });
}
