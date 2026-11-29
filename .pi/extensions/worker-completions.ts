/** Deterministic worker completion wakeups and coordinator quota protection. */
import { join } from 'node:path';
import type { ExtensionAPI, ExtensionContext } from '@earendil-works/pi-coding-agent';
import { pendingCompletions, acknowledge, readJson, claimCoordinator } from './lib/worker-state.mjs';
import { evaluateQuota, readQuotaPause, saveQuotaPause, QUOTA_EVENT } from './lib/worker-quota.mjs';

type Observation = {
  sessionId: string;
  observedAt: number;
  fiveHourUsed: number | null;
  weeklyUsed: number | null;
  fiveHourResetAt: number | null;
};

export default function (pi: ExtensionAPI) {
  let timer: ReturnType<typeof setInterval> | undefined;
  let unsubscribe: (() => void) | undefined;
  let context: ExtensionContext | undefined;
  let observation: Observation | undefined;
  let directory = '';
  let lastError = '';
  let lastStatus = '';

  function owned(ctx: ExtensionContext) {
    const manifest = readJson(join(directory, 'manifest.json'), null);
    return manifest?.version === 1 && manifest.coordinatorSessionId === ctx.sessionManager.getSessionId();
  }

  function check(ctx: ExtensionContext) {
    const pause = readQuotaPause(directory, ctx.sessionManager.getSessionId());
    const gate = evaluateQuota(pause, observation);
    if (gate.state !== pause) saveQuotaPause(directory, gate.state);
    return gate;
  }

  function report(ctx: ExtensionContext, error: unknown) {
    const message = String(error);
    if (message !== lastError && ctx.hasUI) ctx.ui.notify(`Worker monitor: ${message}`, 'error');
    lastError = message;
  }

  function blocked(ctx: ExtensionContext) {
    if (!context) return undefined;
    try {
      if (!owned(ctx)) return undefined;
      const { reason } = check(ctx);
      return reason === 'ready' ? undefined : reason;
    } catch (error) {
      report(ctx, error);
      return 'quota state unavailable';
    }
  }

  function scan() {
    const ctx = context;
    if (!ctx) return;
    try {
      if (!owned(ctx)) { lastStatus = ''; return; }
      const gate = check(ctx);
      if (gate.reason !== 'ready' && gate.reason !== 'reset confirmed') {
        if (ctx.hasUI && gate.reason !== lastStatus) ctx.ui.notify(`Worker coordinator paused: ${gate.reason}.`, 'info');
        lastStatus = gate.reason;
        return;
      }
      if (!ctx.isIdle() || ctx.hasPendingMessages()) return;
      const resume = gate.reason === 'reset confirmed';
      const completed = pendingCompletions(directory, ctx.sessionManager.getSessionId(), Date.now(), { replayUnreviewed: resume });
      if (!resume && !completed.length) { lastStatus = ''; return; }

      // Clear before enqueuing: the new turn's own guards must see an open gate.
      if (resume) saveQuotaPause(directory, { ...gate.state, fiveHour: null });
      try {
        pi.sendMessage({
          customType: resume ? 'saraswati-quota-resume' : 'saraswati-worker-completions',
          content: `${resume ? 'Five-hour quota reset confirmed. Resume from Git, Beads and the private manifest; interrupted work may be partial. ' : ''}Automated coordinator event, not a new user request. Continue the authorized autonomous development objective. Read these structured results and actual diffs; run relevant checks before integration or closing Beads. Review failures rather than blindly retrying. After integration, select newly unblocked bounded Gemini tasks and keep the pipeline moving.\n${JSON.stringify(completed, null, 2)}`,
          display: true,
          details: { completed },
        }, { triggerTurn: true, deliverAs: 'followUp' });
      } catch (error) {
        if (resume) saveQuotaPause(directory, gate.state);
        throw error;
      }
      if (completed.length) acknowledge(directory, completed);
      lastError = '';
      lastStatus = '';
    } catch (error) {
      report(ctx, error);
    }
  }

  function stop() {
    if (timer) clearInterval(timer);
    unsubscribe?.();
    timer = undefined;
    unsubscribe = undefined;
    context = undefined;
    observation = undefined;
    lastError = '';
    lastStatus = '';
  }

  pi.on('session_start', (_event, ctx) => {
    stop();
    context = ctx;
    directory = join(ctx.cwd, '.pi', 'worker-state');
    // A coordinator session must receive detached-worker completions without
    // requiring a manual claim after every Pi restart. Preserve an explicit
    // manual pause; it is the deliberate opt-out from automatic takeover.
    if (process.env.SARASWATI_AUTO_CLAIM_WORKERS !== '0') {
      const pause = readQuotaPause(directory, ctx.sessionManager.getSessionId());
      if (!pause.manual) claimCoordinator(directory, ctx.sessionManager.getSessionId());
    }
    unsubscribe = pi.events.on(QUOTA_EVENT, (value) => {
      const next = value as Observation | null;
      if (!next || next.sessionId !== ctx.sessionManager.getSessionId()
          || !Number.isSafeInteger(next.observedAt) || next.observedAt <= 0 || next.observedAt > Date.now()
          || (observation && next.observedAt < observation.observedAt)) return;
      observation = next;
      scan();
    });
    timer = setInterval(scan, 2000);
    timer.unref();
  });

  pi.on('session_shutdown', stop);
  pi.on('agent_settled', scan);
  // Abort at persisted boundaries, not in the timer/telemetry callback while a
  // command is running. Block additional tool calls once a stop is recorded.
  const stopAtBoundary = (_event: unknown, ctx: ExtensionContext) => {
    if (blocked(ctx)) ctx.abort();
  };
  pi.on('before_agent_start', stopAtBoundary);
  pi.on('turn_start', stopAtBoundary);
  pi.on('turn_end', stopAtBoundary);
  pi.on('tool_call', (_event, ctx) => {
    const reason = blocked(ctx);
    if (reason) return { block: true, reason: `Worker coordinator paused: ${reason}.` };
  });

  pi.registerCommand('worker-monitor', {
    description: 'Show coordinator/quota status, claim ownership and replay unreviewed completions, or pause explicitly',
    handler: async (args, ctx) => {
      const command = args.trim();
      const sessionId = ctx.sessionManager.getSessionId();
      if (command === 'claim') {
        claimCoordinator(directory, sessionId);
        const pause = readQuotaPause(directory, sessionId);
        if (pause.manual) saveQuotaPause(directory, { ...pause, manual: false });
        ctx.ui.notify('This session owns worker completion notifications; quota guards still apply.', 'info');
        scan();
      } else if (command === 'pause') {
        if (!owned(ctx)) { ctx.ui.notify('This session does not own the worker coordinator.', 'info'); return; }
        const pause = readQuotaPause(directory, sessionId);
        saveQuotaPause(directory, { ...pause, manual: true });
        scan();
      } else if (!command || command === 'status') {
        scan();
        const manifest = readJson(join(directory, 'manifest.json'), null);
        const guard = blocked(ctx);
        ctx.ui.notify(manifest ? `Worker quota gate: 98% five-hour. Owner: ${manifest.coordinatorSessionId}; ${manifest.jobs.length} recorded runs.${guard ? ` Paused: ${guard}.` : ''}` : 'No worker manifest configured.', 'info');
      } else {
        ctx.ui.notify('Use /worker-monitor [status|claim|pause].', 'info');
      }
    },
  });
}
