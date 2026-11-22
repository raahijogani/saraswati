import { readFileSync, existsSync, writeFileSync, renameSync, mkdirSync } from 'node:fs';
import { join } from 'node:path';

export function readJson(path, fallback) {
  if (!existsSync(path)) return fallback;
  return JSON.parse(readFileSync(path, 'utf8'));
}

export function writeJson(path, value) {
  const temporary = `${path}.${process.pid}.tmp`;
  writeFileSync(temporary, `${JSON.stringify(value, null, 2)}\n`, { mode: 0o600 });
  renameSync(temporary, path);
}

// Only structured local status is exposed to the model, never worker log text.
export function pendingCompletions(directory, sessionId, now = Date.now(), { replayUnreviewed = false } = {}) {
  const manifest = readJson(join(directory, 'manifest.json'), null);
  if (!manifest || manifest.version !== 1 || manifest.coordinatorSessionId !== sessionId) return [];
  if (!Array.isArray(manifest.jobs)) throw new Error('Invalid worker manifest jobs');
  const notified = new Set(replayUnreviewed ? [] : readJson(join(directory, 'notified.json'), []));
  const pending = [];
  for (const job of manifest.jobs) {
    if (!/^[a-z0-9][a-z0-9.-]{0,80}$/.test(job.id)) throw new Error('Invalid worker run ID');
    if (job.reviewed || notified.has(job.id)) continue;
    const resultPath = join(directory, 'results', `${job.id}.json`);
    let result = readJson(resultPath, null);
    if (!result && Number.isFinite(job.deadlineMs) && now > job.deadlineMs) {
      result = { runId: job.id, exitCode: 124, status: 'missing_result_after_deadline' };
    }
    if (!result) continue;
    if (result.runId !== job.id || !Number.isInteger(result.exitCode)) throw new Error('Invalid worker result');
    pending.push({ runId: job.id, bead: job.bead, branch: job.branch, worktree: job.worktree,
      exitCode: result.exitCode, status: result.status, resultPath,
      logPath: join(directory, 'logs', `${job.id}.jsonl`) });
  }
  return pending;
}

export function acknowledge(directory, completions) {
  mkdirSync(directory, { recursive: true });
  const path = join(directory, 'notified.json');
  const ids = new Set(readJson(path, []));
  for (const completion of completions) ids.add(completion.runId);
  writeJson(path, [...ids]);
}

export function claimCoordinator(directory, sessionId) {
  const manifestPath = join(directory, 'manifest.json');
  const notifiedPath = join(directory, 'notified.json');

  const manifest = readJson(manifestPath, { version: 1, jobs: [] });
  if (!manifest || manifest.version !== 1) {
    throw new Error('Invalid worker manifest version');
  }
  if (!Array.isArray(manifest.jobs)) {
    throw new Error('Invalid worker manifest jobs');
  }
  for (const job of manifest.jobs) {
    if (!job || typeof job.id !== 'string' || !/^[a-z0-9][a-z0-9.-]{0,80}$/.test(job.id)) {
      throw new Error('Invalid worker run ID');
    }
  }

  manifest.coordinatorSessionId = sessionId;

  const unreviewedIds = new Set(
    manifest.jobs.filter(job => !job.reviewed).map(job => job.id)
  );

  const rawNotified = readJson(notifiedPath, []);
  const notified = new Set(Array.isArray(rawNotified) ? rawNotified : []);
  for (const id of unreviewedIds) {
    notified.delete(id);
  }

  mkdirSync(directory, { recursive: true });
  writeJson(notifiedPath, [...notified]);
  writeJson(manifestPath, manifest);

  return manifest;
}
