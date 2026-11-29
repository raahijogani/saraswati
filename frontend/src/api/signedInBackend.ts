import { normalizeBackendOrigin, ApiTransportError } from './transport';
import { createBackendTransport } from './backendTransport';
import { createAuthApi, type AuthApi, type AuthSession, type AuthPrincipal } from './auth';
import { createGraphApi, type GraphApi } from './graph';
import { createGraphNeighborhoodApi, type GraphNeighborhoodApi } from './graphNeighborhood';
import { createLearnerApi, type LearnerApi } from './learner';
import { createLessonPlanApi, type LessonPlanApi } from './lessonPlans';
import { createPlanningJobApi, type PlanningJobApi } from './planningJobs';
import { createLessonPlanSubgraphApi, type LessonPlanSubgraphApi } from './lessonPlanSubgraph';
import { createDocumentApi, type DocumentApi } from './documents';
import { createArtifactApi, type ArtifactApi } from './artifacts';
import { createTeachingSessionApi, type TeachingSessionApi } from './teachingSessions';

export interface SignedInBackendOptions {
  readonly fetch?: typeof globalThis.fetch;
}

export interface SignedInBackend {
  readonly origin: string;
  readonly principal: Readonly<AuthPrincipal>;
  readonly expiresAtMs: number;
  readonly conceptApi: GraphApi;
  readonly neighborhoodApi: GraphNeighborhoodApi;
  readonly learnerApi: LearnerApi;
  readonly lessonPlanApi: LessonPlanApi;
  readonly planningJobApi?: PlanningJobApi;
  readonly lessonPlanSubgraphApi: LessonPlanSubgraphApi;
  readonly documentApi?: DocumentApi;
  readonly artifactApi?: ArtifactApi;
  readonly teachingSessionApi: TeachingSessionApi;
  readonly auth: Readonly<Pick<AuthApi, 'me' | 'logout'>>;
  clearAccess(): void;
}

function createTokenHolder(token: string | null, expiresAtMs: number) {
  if (Date.now() >= expiresAtMs) token = null;
  return {
    getAccessToken: async (): Promise<string | null> => {
      if (token !== null && Date.now() >= expiresAtMs) token = null;
      return token;
    },
    clearAccess: (): void => {
      token = null;
    },
  };
}

/**
 * Bind a validated session to the origin that issued it. Expiry and clearAccess
 * permanently disable future token reads; neither cancels an in-flight request
 * nor revokes the server session. auth.logout is a separate server operation.
 */
export function createSignedInBackend(
  origin: string,
  session: AuthSession,
  options?: SignedInBackendOptions,
): SignedInBackend {
  const pinnedOrigin = normalizeBackendOrigin(origin);
  const expiresAtMs = Date.parse(session.expires_at);
  if (!Number.isFinite(expiresAtMs)) throw new ApiTransportError('configuration');

  const tokenHolder = createTokenHolder(session.access_token, expiresAtMs);
  const transport = createBackendTransport({
    baseUrl: pinnedOrigin,
    fetch: options?.fetch,
    getAccessToken: tokenHolder.getAccessToken,
  });

  const authApi = createAuthApi(transport);
  return Object.freeze({
    origin: pinnedOrigin,
    principal: Object.freeze({ user_id: session.user.user_id, username: session.user.username }),
    expiresAtMs,
    conceptApi: createGraphApi(transport),
    neighborhoodApi: createGraphNeighborhoodApi(transport),
    learnerApi: createLearnerApi(transport),
    lessonPlanApi: createLessonPlanApi(transport),
    planningJobApi: createPlanningJobApi(transport),
    lessonPlanSubgraphApi: createLessonPlanSubgraphApi(transport),
    documentApi: createDocumentApi(transport),
    artifactApi: createArtifactApi(transport),
    teachingSessionApi: createTeachingSessionApi(transport),
    auth: Object.freeze({ me: authApi.me, logout: authApi.logout }),
    clearAccess: tokenHolder.clearAccess,
  });
}
