import { join } from 'node:path';
import { readJson, writeJson } from './worker-state.mjs';

export const QUOTA_EVENT = 'codex-usage:snapshot';
const FIVE_HOUR_GUARD = 98;
const WEEKLY_GUARD = 49;
const MAX_AGE_MS = 90_000;

const timestamp = value => Number.isSafeInteger(value) && value > 0;
const percent = value => Number.isFinite(value) && value >= 0;

export function readQuotaPause(directory, sessionId) {
  const value = readJson(join(directory, 'quota-pause.json'), null);
  if (value === null) return { sessionId, manual: false, fiveHour: null };
  if (value.version !== 1 || typeof value.sessionId !== 'string' || typeof value.manual !== 'boolean'
      || (value.fiveHour !== null && (!value.fiveHour || !timestamp(value.fiveHour.observedAt)
        || !(value.fiveHour.resetAt === null || timestamp(value.fiveHour.resetAt))))) {
    throw new Error('Invalid worker quota pause');
  }
  return value.sessionId === sessionId ? value : { sessionId, manual: false, fiveHour: null };
}

export function saveQuotaPause(directory, pause) {
  writeJson(join(directory, 'quota-pause.json'), { ...pause, version: 1 });
}

export function evaluateQuota(pause, observation, now = Date.now()) {
  const fresh = observation?.sessionId === pause.sessionId && timestamp(observation.observedAt)
    && now >= observation.observedAt && now - observation.observedAt <= MAX_AGE_MS;
  let fiveHour = pause.fiveHour;
  // Latch the five-hour limit even if the weekly reading or reset time is absent.
  if (fresh && percent(observation.fiveHourUsed) && observation.fiveHourUsed >= FIVE_HOUR_GUARD) {
    const resetAt = timestamp(observation.fiveHourResetAt) ? observation.fiveHourResetAt : null;
    if (!fiveHour || (resetAt !== null && (fiveHour.resetAt === null || resetAt > fiveHour.resetAt))) {
      fiveHour = { observedAt: observation.observedAt, resetAt };
    }
  }
  const state = fiveHour === pause.fiveHour ? pause : { ...pause, fiveHour };
  if (pause.manual) return { state, reason: 'manual' };
  if (!fresh || !percent(observation.fiveHourUsed) || !percent(observation.weeklyUsed)) {
    return { state, reason: 'telemetry unavailable' };
  }
  if (observation.weeklyUsed >= WEEKLY_GUARD) return { state, reason: 'weekly guard' };
  if (!fiveHour) return { state, reason: 'ready' };

  // A lower percentage alone could be out-of-order or adjusted usage. Require a
  // fresh low reading after the old deadline, with a later reported window.
  if (fiveHour.resetAt !== null && observation.fiveHourUsed < FIVE_HOUR_GUARD
      && observation.observedAt > fiveHour.observedAt && observation.observedAt >= fiveHour.resetAt
      && timestamp(observation.fiveHourResetAt) && observation.fiveHourResetAt > observation.observedAt
      && observation.fiveHourResetAt > fiveHour.resetAt) {
    return { state, reason: 'reset confirmed' };
  }
  return { state, reason: 'five-hour guard' };
}
