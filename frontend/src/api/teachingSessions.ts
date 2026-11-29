import { ApiTransportError, type ApiTransport, type ApiRequestOptions } from './transport';
import { validatePlotPayload, type ValidatedSafePlotPayload } from '../artifacts/SafePlotRenderer';

export type TeachingTurnKind = 'teaching' | 'probe' | 'quiz';
export type TeachingOutcomeStatus =
  | 'completed'
  | 'sources_needed'
  | 'grounding_pause'
  | 'provider_failure'
  | 'cancelled';
export type TeachingSessionStatus = 'active' | 'paused' | 'completed' | 'cancelled' | 'failed';
export type TeachingAssessmentFormat = 'multiple_choice' | 'free_response';

export interface TeachingCitation {
  readonly citation_id: string;
  readonly source_kind: 'document_chunks' | 'web_evidence';
  readonly source_id: string;
  readonly locator: string;
  readonly text: string;
  readonly provenance: string;
  readonly untrusted: boolean;
  readonly is_approved: boolean;
}

export interface TeachingTurn {
  readonly turn_id: string;
  readonly turn_number: number;
  readonly turn_kind: TeachingTurnKind;
  readonly content: string;
  readonly dimension_focus: string;
  readonly citations: readonly TeachingCitation[];
  readonly format: TeachingAssessmentFormat | null;
  readonly mcq_options: readonly string[];
}

export interface TeachingSession {
  readonly session_id: string;
  readonly version: number;
  readonly plan_id: string;
  readonly status: TeachingSessionStatus;
  readonly current_node_id: string;
  readonly planned_node_sequence: readonly string[];
  readonly turns: readonly TeachingTurn[];
  readonly last_outcome: TeachingOutcome | null;
}

export interface TeachingOutcome {
  readonly status: TeachingOutcomeStatus;
  readonly sources_needed: boolean;
  readonly grounding_paused: boolean;
  readonly contradiction_detected: boolean;
  readonly is_resumable: boolean;
  readonly error_code: string | null;
  readonly error_message: string | null;
}

export interface TeachingOperation {
  readonly session: TeachingSession;
  readonly outcome: TeachingOutcome;
}

export interface TeachingLearnerUpdate {
  readonly summary: string;
  readonly dimensions: readonly { readonly dimension: string; readonly observation: string }[];
  readonly is_correct: boolean;
}

export interface TeachingArtifactMetadata {
  readonly id: string;
  readonly artifact_id: string;
  readonly version: number;
  readonly kind: string;
  readonly media_type: string;
  readonly byte_size: number;
  readonly source_type: string;
  readonly concept_id: string | null;
  readonly session_id: string | null;
  readonly lesson_plan_id: string | null;
  readonly created_at: string;
  readonly updated_at: string;
}

export interface TeachingArtifactResult {
  readonly status: 'completed' | 'paused' | 'unavailable' | 'cancelled';
  readonly reason:
    | 'none'
    | 'executor_disabled'
    | 'sources_needed'
    | 'provider_unavailable'
    | 'invalid_provider_output'
    | 'render_cancelled';
  readonly render_status:
    | 'not_requested'
    | 'unavailable'
    | 'completed'
    | 'timed_out'
    | 'cancelled'
    | 'failed';
  readonly artifact: TeachingArtifactMetadata | null;
  readonly plot: ValidatedSafePlotPayload | null;
  readonly provenance: readonly string[];
}

export interface TeachingSessionApi {
  create(planId: string, signal?: AbortSignal): Promise<TeachingSession>;
  read(sessionId: string, signal?: AbortSignal): Promise<TeachingSession>;
  next(
    sessionId: string,
    turnKind: TeachingTurnKind,
    format?: TeachingAssessmentFormat,
    signal?: AbortSignal,
  ): Promise<TeachingOperation>;
  answer(
    sessionId: string,
    answer: string,
    reasoning?: string,
    signal?: AbortSignal,
  ): Promise<{ readonly session: TeachingSession; readonly learner_update: TeachingLearnerUpdate }>;
  cancel(sessionId: string, signal?: AbortSignal): Promise<TeachingOperation>;
  resume(sessionId: string, signal?: AbortSignal): Promise<TeachingSession>;
  generateArtifact?(
    sessionId: string,
    turnId: string,
    expectedSessionVersion: number,
    renderAnimation?: boolean,
    signal?: AbortSignal,
  ): Promise<TeachingArtifactResult>;
}

const SESSION_PATH = '/api/v1/teaching-sessions';
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const own = Object.prototype.hasOwnProperty;

function isRecord(value: unknown): value is Record<string, unknown> {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return false;
  const prototype = Object.getPrototypeOf(value);
  return prototype === Object.prototype || prototype === null;
}

function isUuid(value: unknown): value is string {
  return typeof value === 'string' && UUID.test(value);
}

function isString(value: unknown, min = 0, max = 16384): value is string {
  return typeof value === 'string' && value.length >= min && value.length <= max;
}

function exactKeys(value: Record<string, unknown>, keys: readonly string[]): boolean {
  const actual = Reflect.ownKeys(value);
  return actual.length === keys.length && keys.every((key) => own.call(value, key));
}

function validateCitation(value: unknown): TeachingCitation {
  if (
    !isRecord(value) ||
    !exactKeys(value, [
      'citation_id', 'source_kind', 'source_id', 'locator', 'text', 'provenance',
      'untrusted', 'is_approved',
    ]) ||
    !isString(value.citation_id, 1, 512) ||
    (value.source_kind !== 'document_chunks' && value.source_kind !== 'web_evidence') ||
    !isString(value.source_id, 1, 512) ||
    !isString(value.locator, 0, 1024) ||
    !isString(value.text, 1, 8192) ||
    !isString(value.provenance, 0, 1024) ||
    value.untrusted !== true ||
    value.is_approved !== true
  ) {
    throw new ApiTransportError('protocol');
  }
  return {
    citation_id: value.citation_id,
    source_kind: value.source_kind,
    source_id: value.source_id,
    locator: value.locator,
    text: value.text,
    provenance: value.provenance,
    untrusted: true,
    is_approved: true,
  };
}

function validateTurn(value: unknown): TeachingTurn {
  if (
    !isRecord(value) ||
    !exactKeys(value, [
      'citations', 'content', 'dimension_focus', 'format', 'learner_answer',
      'learner_reasoning', 'mcq_options', 'telemetry', 'turn_id', 'turn_kind', 'turn_number',
    ]) ||
    !isUuid(value.turn_id) ||
    typeof value.turn_number !== 'number' ||
    !Number.isInteger(value.turn_number) ||
    value.turn_number < 1 ||
    (value.turn_kind !== 'teaching' && value.turn_kind !== 'probe' && value.turn_kind !== 'quiz') ||
    !isString(value.content, 1, 8192) ||
    !isString(value.dimension_focus, 1, 64) ||
    !Array.isArray(value.citations) ||
    value.citations.length > 32 ||
    !Array.isArray(value.mcq_options) ||
    value.mcq_options.length > 10 ||
    value.mcq_options.some((option) => !isString(option, 1, 512)) ||
    (value.format !== null && value.format !== 'multiple_choice' && value.format !== 'free_response') ||
    value.learner_answer !== null ||
    value.learner_reasoning !== null ||
    value.telemetry !== null
  ) {
    throw new ApiTransportError('protocol');
  }
  return {
    turn_id: value.turn_id,
    turn_number: value.turn_number,
    turn_kind: value.turn_kind,
    content: value.content,
    dimension_focus: value.dimension_focus,
    citations: value.citations.map(validateCitation),
    format: value.format,
    mcq_options: [...value.mcq_options],
  };
}

function validateOutcome(value: unknown): TeachingOutcome {
  if (
    !isRecord(value) ||
    !exactKeys(value, [
      'status', 'sources_needed', 'grounding_paused', 'contradiction_detected',
      'is_resumable', 'error_code', 'error_message',
    ]) ||
    !['completed', 'sources_needed', 'grounding_pause', 'provider_failure', 'cancelled'].includes(
      String(value.status),
    ) ||
    typeof value.sources_needed !== 'boolean' ||
    typeof value.grounding_paused !== 'boolean' ||
    typeof value.contradiction_detected !== 'boolean' ||
    typeof value.is_resumable !== 'boolean' ||
    (value.error_code !== null && !isString(value.error_code, 1, 128)) ||
    (value.error_message !== null && !isString(value.error_message, 1, 256))
  ) {
    throw new ApiTransportError('protocol');
  }
  return {
    status: value.status as TeachingOutcomeStatus,
    sources_needed: value.sources_needed,
    grounding_paused: value.grounding_paused,
    contradiction_detected: value.contradiction_detected,
    is_resumable: value.is_resumable,
    error_code: value.error_code,
    error_message: value.error_message,
  };
}

function validateSession(value: unknown): TeachingSession {
  if (
    !isRecord(value) ||
    !exactKeys(value, [
      'session_id', 'version', 'plan_id', 'status', 'current_node_id',
      'planned_node_sequence', 'turns', 'last_outcome',
    ]) ||
    !isUuid(value.session_id) ||
    !isUuid(value.plan_id) ||
    !isUuid(value.current_node_id) ||
    typeof value.version !== 'number' ||
    !Number.isInteger(value.version) ||
    value.version < 1 ||
    !['active', 'paused', 'completed', 'cancelled', 'failed'].includes(String(value.status)) ||
    !Array.isArray(value.planned_node_sequence) ||
    value.planned_node_sequence.length < 1 ||
    value.planned_node_sequence.length > 200 ||
    value.planned_node_sequence.some((id) => !isUuid(id)) ||
    !Array.isArray(value.turns) ||
    value.turns.length > 100 ||
    (value.last_outcome !== null && !isRecord(value.last_outcome))
  ) {
    throw new ApiTransportError('protocol');
  }
  return {
    session_id: value.session_id,
    version: value.version,
    plan_id: value.plan_id,
    status: value.status as TeachingSessionStatus,
    current_node_id: value.current_node_id,
    planned_node_sequence: [...value.planned_node_sequence],
    turns: value.turns.map(validateTurn),
    last_outcome: value.last_outcome === null ? null : validateOutcome(value.last_outcome),
  };
}

function validateOperation(value: unknown): TeachingOperation {
  if (!isRecord(value) || !exactKeys(value, ['session', 'outcome'])) {
    throw new ApiTransportError('protocol');
  }
  return { session: validateSession(value.session), outcome: validateOutcome(value.outcome) };
}

function validateAnswerResult(value: unknown): {
  readonly session: TeachingSession;
  readonly learner_update: TeachingLearnerUpdate;
} {
  if (
    !isRecord(value) ||
    !exactKeys(value, ['session', 'learner_update']) ||
    !isRecord(value.learner_update) ||
    !exactKeys(value.learner_update, ['summary', 'dimensions', 'is_correct']) ||
    !isString(value.learner_update.summary, 1, 256) ||
    typeof value.learner_update.is_correct !== 'boolean' ||
    !Array.isArray(value.learner_update.dimensions) ||
    value.learner_update.dimensions.length > 5
  ) {
    throw new ApiTransportError('protocol');
  }
  const dimensions = value.learner_update.dimensions.map((item) => {
    if (
      !isRecord(item) ||
      !exactKeys(item, ['dimension', 'observation']) ||
      !isString(item.dimension, 1, 64) ||
      !isString(item.observation, 1, 512)
    ) {
      throw new ApiTransportError('protocol');
    }
    return { dimension: item.dimension, observation: item.observation };
  });
  return {
    session: validateSession(value.session),
    learner_update: {
      summary: value.learner_update.summary,
      dimensions,
      is_correct: value.learner_update.is_correct,
    },
  };
}

function validateId(value: unknown): string {
  if (!isUuid(value)) throw new ApiTransportError('configuration');
  return value;
}

function plotShapeIsAllowlisted(value: unknown): boolean {
  if (!isRecord(value)) return false;
  const allowedTop = value.type === 'diagram'
    ? ['type', 'title', 'description', 'altText', 'ariaLabel', 'nodes', 'edges', 'provenance']
    : ['type', 'title', 'description', 'altText', 'ariaLabel', 'xAxis', 'yAxis', 'series', 'provenance'];
  if (Reflect.ownKeys(value).some((key) => typeof key !== 'string' || !allowedTop.includes(key))) return false;
  const only = (item: unknown, keys: readonly string[]) =>
    isRecord(item) && Reflect.ownKeys(item).every((key) => typeof key === 'string' && keys.includes(key));
  const provenance = value.provenance;
  if (
    provenance !== undefined &&
    (!Array.isArray(provenance) ||
      provenance.some((item) => !only(item, ['id', 'label', 'url', 'title', 'description'])))
  ) return false;
  if (value.type === 'diagram') {
    return (
      Array.isArray(value.nodes) &&
      value.nodes.every((node) => only(node, ['id', 'label', 'x', 'y', 'color', 'shape'])) &&
      (value.edges === undefined ||
        (Array.isArray(value.edges) &&
          value.edges.every((edge) => only(edge, ['id', 'from', 'to', 'label', 'color', 'directed']))))
    );
  }
  return (
    Array.isArray(value.series) &&
    value.series.every((series) =>
      only(series, ['id', 'name', 'type', 'color', 'points']) &&
      Array.isArray(series.points) &&
      series.points.every((point: unknown) => only(point, ['x', 'y', 'label'])),
    ) &&
    (value.xAxis === undefined || only(value.xAxis, ['title', 'min', 'max', 'unit'])) &&
    (value.yAxis === undefined || only(value.yAxis, ['title', 'min', 'max', 'unit']))
  );
}

function validateTeachingArtifact(value: unknown, sessionId: string): TeachingArtifactResult {
  try {
    if (
      !isRecord(value) ||
      !exactKeys(value, ['status', 'reason', 'render_status', 'artifact', 'plot', 'provenance']) ||
      !['completed', 'paused', 'unavailable', 'cancelled'].includes(String(value.status)) ||
      !['none', 'executor_disabled', 'sources_needed', 'provider_unavailable', 'invalid_provider_output', 'render_cancelled'].includes(String(value.reason)) ||
      !['not_requested', 'unavailable', 'completed', 'timed_out', 'cancelled', 'failed'].includes(String(value.render_status)) ||
      !Array.isArray(value.provenance) ||
      value.provenance.length > 8 ||
      value.provenance.some((id: unknown) => !isString(id, 1, 255))
    ) {
      throw new ApiTransportError('protocol');
    }

    if (value.status !== 'completed') {
      if (value.artifact !== null || value.plot !== null || value.provenance.length !== 0) {
        throw new ApiTransportError('protocol');
      }
      return {
        status: value.status as TeachingArtifactResult['status'],
        reason: value.reason as TeachingArtifactResult['reason'],
        render_status: value.render_status as TeachingArtifactResult['render_status'],
        artifact: null,
        plot: null,
        provenance: [],
      };
    }

    const rawArtifact = value.artifact;
    if (
      !isRecord(rawArtifact) ||
      !exactKeys(rawArtifact, [
        'id', 'artifact_id', 'version', 'kind', 'media_type', 'byte_size',
        'source_type', 'concept_id', 'session_id', 'lesson_plan_id',
        'created_at', 'updated_at',
      ]) ||
      !isUuid(rawArtifact.id) ||
      !isUuid(rawArtifact.artifact_id) ||
      rawArtifact.kind !== 'visualization' ||
      rawArtifact.media_type !== 'application/json' ||
      rawArtifact.source_type !== 'generated' ||
      rawArtifact.session_id !== sessionId ||
      typeof rawArtifact.version !== 'number' ||
      !Number.isSafeInteger(rawArtifact.version) ||
      rawArtifact.version < 1 ||
      typeof rawArtifact.byte_size !== 'number' ||
      !Number.isSafeInteger(rawArtifact.byte_size) ||
      rawArtifact.byte_size < 1 ||
      (rawArtifact.concept_id !== null && !isUuid(rawArtifact.concept_id)) ||
      (rawArtifact.lesson_plan_id !== null && !isUuid(rawArtifact.lesson_plan_id)) ||
      typeof rawArtifact.created_at !== 'string' ||
      !Number.isFinite(Date.parse(rawArtifact.created_at)) ||
      typeof rawArtifact.updated_at !== 'string' ||
      !Number.isFinite(Date.parse(rawArtifact.updated_at))
    ) {
      throw new ApiTransportError('protocol');
    }
    if (!plotShapeIsAllowlisted(value.plot)) throw new ApiTransportError('protocol');
    const validatedPlot = validatePlotPayload(value.plot);
    if (!validatedPlot.isValid || validatedPlot.payload.type === undefined) {
      throw new ApiTransportError('protocol');
    }
    const plotCitationIds = validatedPlot.payload.provenance.map((item) => item.id);
    const provenanceIds = value.provenance as readonly unknown[];
    if (
      plotCitationIds.length !== provenanceIds.length ||
      plotCitationIds.some((id, index) => id !== provenanceIds[index])
    ) {
      throw new ApiTransportError('protocol');
    }
    return {
      status: 'completed',
      reason: value.reason as TeachingArtifactResult['reason'],
      render_status: value.render_status as TeachingArtifactResult['render_status'],
      artifact: {
        id: rawArtifact.id,
        artifact_id: rawArtifact.artifact_id,
        version: rawArtifact.version,
        kind: rawArtifact.kind,
        media_type: rawArtifact.media_type,
        byte_size: rawArtifact.byte_size,
        source_type: rawArtifact.source_type,
        concept_id: rawArtifact.concept_id,
        session_id: rawArtifact.session_id,
        lesson_plan_id: rawArtifact.lesson_plan_id,
        created_at: rawArtifact.created_at,
        updated_at: rawArtifact.updated_at,
      },
      plot: validatedPlot.payload,
      provenance: [...value.provenance],
    };
  } catch (error) {
    if (error instanceof ApiTransportError) throw error;
    throw new ApiTransportError('protocol');
  }
}

export function createTeachingSessionApi(transport: ApiTransport): TeachingSessionApi {
  if (transport === null || typeof transport !== 'object' || typeof transport.request !== 'function') {
    throw new ApiTransportError('configuration');
  }
  const request = Function.prototype.bind.call(transport.request, transport) as ApiTransport['request'];
  const send = async (path: string, method: 'GET' | 'POST', body?: unknown, signal?: AbortSignal) => {
    const options: ApiRequestOptions = { method, auth: 'required' };
    if (body !== undefined) options.body = body;
    if (signal !== undefined) options.signal = signal;
    return request(path, options);
  };
  return {
    async create(planId, signal) {
      validateId(planId);
      return validateSession(await send(SESSION_PATH, 'POST', { plan_id: planId }, signal));
    },
    async read(sessionId, signal) {
      validateId(sessionId);
      return validateSession(await send(`${SESSION_PATH}/${sessionId}`, 'GET', undefined, signal));
    },
    async next(sessionId, turnKind, format, signal) {
      validateId(sessionId);
      if (!['teaching', 'probe', 'quiz'].includes(turnKind)) {
        throw new ApiTransportError('configuration');
      }
      const body: Record<string, unknown> = { turn_kind: turnKind };
      if (format !== undefined) body.assessment_format = format;
      return validateOperation(
        await send(`${SESSION_PATH}/${sessionId}/turns`, 'POST', body, signal),
      );
    },
    async answer(sessionId, answer, reasoning, signal) {
      validateId(sessionId);
      if (
        typeof answer !== 'string' ||
        answer.length < 1 ||
        answer.length > 2048 ||
        (reasoning !== undefined && (typeof reasoning !== 'string' || reasoning.length > 4096))
      ) {
        throw new ApiTransportError('configuration');
      }
      const body: Record<string, unknown> = { answer };
      if (reasoning !== undefined) body.reasoning = reasoning;
      return validateAnswerResult(
        await send(`${SESSION_PATH}/${sessionId}/answers`, 'POST', body, signal),
      );
    },
    async cancel(sessionId, signal) {
      validateId(sessionId);
      return validateOperation(
        await send(`${SESSION_PATH}/${sessionId}/cancel`, 'POST', {}, signal),
      );
    },
    async resume(sessionId, signal) {
      validateId(sessionId);
      return validateSession(
        await send(`${SESSION_PATH}/${sessionId}/resume`, 'POST', {}, signal),
      );
    },
    async generateArtifact(sessionId, turnId, expectedSessionVersion, renderAnimation = false, signal) {
      validateId(sessionId);
      validateId(turnId);
      if (
        typeof expectedSessionVersion !== 'number' ||
        !Number.isSafeInteger(expectedSessionVersion) ||
        expectedSessionVersion < 1 ||
        typeof renderAnimation !== 'boolean'
      ) {
        throw new ApiTransportError('configuration');
      }
      return validateTeachingArtifact(
        await send(
          `${SESSION_PATH}/${sessionId}/turns/artifacts`,
          'POST',
          {
            turn_id: turnId,
            expected_session_version: expectedSessionVersion,
            render_animation: renderAnimation,
          },
          signal,
        ),
        sessionId,
      );
    },
  };
}
