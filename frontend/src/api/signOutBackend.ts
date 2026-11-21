import type { SignedInBackend } from './signedInBackend';

export type SignOutResult = 'confirmed' | 'unconfirmed';

/**
 * Attempt server revocation once, then clear the supplied handle even if the
 * outcome is unconfirmed. A failed or aborted request does not prove whether
 * the server revoked the session. Disable signed-in UI while pending, then
 * detach this exact handle. Clearing access does not cancel in-flight requests.
 */
export async function signOutBackend(
  backend: Pick<SignedInBackend, 'auth' | 'clearAccess'>,
  signal?: AbortSignal,
): Promise<SignOutResult> {
  try {
    await backend.auth.logout(signal);
    return 'confirmed';
  } catch {
    return 'unconfirmed';
  } finally {
    backend.clearAccess();
  }
}
