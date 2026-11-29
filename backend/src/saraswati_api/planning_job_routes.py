"""Versioned control-plane router for Saraswati planning jobs."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable, Coroutine, Mapping, Sequence
from dataclasses import replace
from datetime import datetime
import inspect
import logging
import math
import re
from typing import Any, Final, Literal
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, StrictInt
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker
from starlette.responses import JSONResponse

from saraswati_api.ai.exceptions import (
    ChatAdapterError,
    ProviderUnavailableError,
    TimeoutError as ChatTimeoutError,
)
from saraswati_api.auth.schemas import AuthPrincipalResponse
from saraswati_api.auth.service import AuthServiceError
from saraswati_api.graph_cursors import (
    GraphCursorError,
    decode_graph_cursor,
    encode_graph_cursor,
)
from saraswati_api.planning_job_contract import (
    CLOSED_JOB_STATUSES,
    CLOSED_PLANNING_STAGES,
    ERROR_PLANNING_JOB_CANCELLED,
    MAX_COUNT,
    MAX_SEQUENCE_NUMBER,
    MIN_TITLE_CHARS,
    MAX_TITLE_CHARS,
    MIN_TOPIC_CHARS,
    MAX_TOPIC_CHARS,
    PlanningJobCancellationError,
    PlanningJobCheckpoint,
    PlanningJobError,
    PlanningJobErrorCode,
    PlanningJobEvent,
    PlanningJobEventKind,
    PlanningJobSecurityError,
    PlanningJobState,
    PlanningJobStateError,
    PlanningJobStatus,
    PlanningJobValidationError,
    PlanningStage,
    PlanningStopReason,
    SafePlanningEventPayload,
    SafeProbeDescriptor,
    SafeProgressSnapshot,
    STAGE_ORDER_INDEX,
    STAGE_SEQUENCE,
    TERMINAL_STATUSES,
    cancel_planning_job,
    start_planning_job,
    transition_to_stage,
    create_checkpoint,
    create_planning_job,
    deserialize_checkpoint,
    deserialize_planning_state,
    normalize_concept_key,
    pause_planning_job,
    replay_planning_events,
    resume_planning_job,
    complete_planning_job,
    fail_planning_job,
    _check_safe_text,
)
from saraswati_api.planning_job_runner import (
    PlanningExecutionPaused,
    PlanningExecutor,
    PlanningProviderValidationError,
    PlanningRequest,
    PlanningRunResult,
    ProviderPlanningService,
    run_bounded_planning,
)
from saraswati_db.agent_job_repository import (
    AgentJobNotFoundError,
    AgentJobRepository,
    AgentJobSnapshot,
    AgentJobStateError,
    AgentJobValidationError,
)
from saraswati_db.planning_job_state_repository import (
    FORBIDDEN_EXACT_KEYS,
    FORBIDDEN_KEY_SUBSTRINGS,
    FORBIDDEN_KEY_SUFFIXES,
    PlanningJobStateConflictError,
    PlanningJobStateNotFoundError,
    PlanningJobStateRepository,
    PlanningJobStateRepositoryError,
    PlanningJobStateSecurityError,
    PlanningJobStateSnapshot,
    PlanningJobStateValidationError,
)
from saraswati_db.graph_repository import GraphRepository
from saraswati_db.models import EdgeType, LessonPlan

_INVALID_REQUEST_MESSAGE: Final[str] = "Invalid planning-job request"
_AUTH_REQUIRED_MESSAGE: Final[str] = "Authentication required"
_AUTH_UNAVAILABLE_MESSAGE: Final[str] = "Authentication unavailable"
_NOT_FOUND_MESSAGE: Final[str] = "Planning job not found"
_CONFLICT_MESSAGE: Final[str] = "Planning job conflict"
_UNAVAILABLE_MESSAGE: Final[str] = "Planning jobs unavailable"
_CONFIG_ERROR_MESSAGE: Final[str] = "Invalid planning job router configuration"
_LOCAL_EXECUTION_ERROR_MESSAGE: Final[str] = "Local planning execution failed"
_PROVIDER_EXECUTION_ERROR_MESSAGE: Final[str] = "AI planning execution failed"
_logger = logging.getLogger(__name__)

_NO_CACHE: Final[dict[str, str]] = {
    "Cache-Control": "no-store",
    "Pragma": "no-cache",
}

_LIMIT_RE: Final[re.Pattern[str]] = re.compile(r"^[1-9][0-9]{0,2}\Z", re.ASCII)
_CANONICAL_UUID_RE: Final[re.Pattern[str]] = re.compile(
    r"\A[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z"
)
_CURSOR_PREFIX: Final[str] = "c1."
_CURSOR_PREFIX_LEN: Final[int] = 3

def _coerce_uuid_input(value: UUID | str | None) -> UUID | None:
    if value is None:
        return None
    if isinstance(value, UUID):
        return value
    try:
        parsed = UUID(value)
    except (TypeError, ValueError):
        raise PlanningJobValidationError() from None
    if str(parsed) != value:
        raise PlanningJobValidationError()
    return parsed


PlanningStageLiteral = Literal[
    "target_resolution",
    "frontier_expansion",
    "knowledge_boundary",
    "pruning",
    "finalization",
]

PlanningJobStatusLiteral = Literal[
    "queued",
    "running",
    "paused",
    "completed",
    "failed",
    "cancelled",
]

PlanningJobEventKindLiteral = Literal[
    "queued",
    "started",
    "stage_started",
    "progress",
    "stage_completed",
    "paused",
    "resumed",
    "completed",
    "failed",
    "cancelled",
]

_ALLOWED_LIST_QUERY_KEYS: Final[frozenset[str]] = frozenset(
    {"limit", "cursor", "after_id", "after_job_id", "status", "stage", "current_stage"}
)

_ALLOWED_EVENTS_QUERY_KEYS: Final[frozenset[str]] = frozenset(
    {"limit", "cursor", "after_sequence", "stage", "status"}
)

PlanningJobErrorDetail = Literal[
    "Invalid planning-job request",
    "Authentication required",
    "Authentication unavailable",
    "Planning job not found",
    "Planning job conflict",
    "Planning jobs unavailable",
]


class PlanningJobErrorResponse(BaseModel):
    """Structured error response for planning job endpoints."""

    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    detail: PlanningJobErrorDetail


class CreatePlanningJobRequest(BaseModel):
    """Strict request payload for creating a planning job."""

    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    topic: str = Field(..., min_length=3, max_length=MAX_TOPIC_CHARS)
    max_turns: StrictInt | None = Field(default=None, ge=1, le=10000)
    max_requested_output_tokens: StrictInt | None = Field(
        default=None, ge=1, le=10000000
    )
    target_concept_id: UUID | str | None = None
    target_concept_key: str | None = Field(default=None, max_length=128)
    target_concept_title: str | None = Field(
        default=None, min_length=3, max_length=MAX_TITLE_CHARS
    )
    planning_metadata: dict[str, Any] | None = None
    job_id: UUID | str | None = None


class CancelPlanningJobRequest(BaseModel):
    """Strict request payload for cancelling a planning job."""

    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    expected_version: StrictInt | None = Field(default=None, ge=1)
    reason: str | None = Field(default=None, max_length=64)


class PausePlanningJobRequest(BaseModel):
    """Strict request payload for pausing a running planning job."""

    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    expected_version: StrictInt | None = Field(default=None, ge=1)
    reason: str | None = Field(default=None, max_length=64)


class ResumePlanningJobRequest(BaseModel):
    """Strict request payload for resuming a paused planning job."""

    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    expected_version: StrictInt | None = Field(default=None, ge=1)
    progress: dict[str, Any] | None = None


class CheckpointPlanningJobRequest(BaseModel):
    """Strict request payload for recording a versioned checkpoint snapshot."""

    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    expected_version: StrictInt | None = Field(default=None, ge=1)
    checkpoint_data: dict[str, Any] | None = None
    checkpoint: dict[str, Any] | None = None
    progress: dict[str, Any] | None = None
    current_stage: PlanningStageLiteral | None = None
    status: PlanningJobStatusLiteral | None = None
    stop_reason: str | None = Field(default=None, max_length=64)


class SafeProgressResponse(BaseModel):
    """Strict projection of bounded numeric planning progress and stop reason."""

    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    iterations: int = 0
    discovered_nodes_count: int = 0
    prerequisite_edges_count: int = 0
    frontier_nodes_count: int = 0
    known_nodes_count: int = 0
    unknown_nodes_count: int = 0
    uncertain_nodes_count: int = 0
    pending_probes_count: int = 0
    completed_probes_count: int = 0
    pruned_nodes_count: int = 0
    merged_nodes_count: int = 0
    final_nodes_count: int = 0
    final_edges_count: int = 0
    stage_progress_percent: int = 0
    overall_progress_percent: int = 0
    stop_reason: str | None = None


class PlanningJobResponse(BaseModel):
    """Safe projection of a durable planning job state record."""

    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    id: UUID
    job_id: UUID
    status: PlanningJobStatusLiteral
    current_stage: PlanningStageLiteral
    topic: str
    target_concept_id: UUID | None = None
    target_concept_key: str | None = None
    target_concept_title: str | None = None
    progress: SafeProgressResponse
    checkpoint_data: dict[str, Any] | None = None
    checkpoint: dict[str, Any] | None = None
    planning_metadata: dict[str, Any] | None = None
    metadata: dict[str, Any] | None = None
    stop_reason: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    version: int
    schema_version: int
    created_at: datetime
    updated_at: datetime


class PlanningJobPageResponse(BaseModel):
    """Paginated collection of planning job projections."""

    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    items: tuple[PlanningJobResponse, ...]
    next_cursor: str | None = None

    @property
    def jobs(self) -> tuple[PlanningJobResponse, ...]:
        return self.items


class SafeProbeResponse(BaseModel):
    """Safe descriptor of a diagnostic probe for frontend presentation."""

    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    probe_id: str
    node_id: UUID
    format: str
    requires_reasoning: bool = False
    target_dimension: str | None = None


class SafeEventPayloadResponse(BaseModel):
    """Strict projection of a safe, bounded planning event payload."""

    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    stage: PlanningStageLiteral
    status: PlanningJobStatusLiteral
    progress: SafeProgressResponse
    stop_reason: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    pending_probes: tuple[SafeProbeResponse, ...] = ()
    metadata: dict[str, str | int | float | bool] = {}


class PlanningJobEventResponse(BaseModel):
    """Strict projection of an ordered lifecycle event in a planning job."""

    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    event_id: UUID
    job_id: UUID
    sequence_number: int
    stage: PlanningStageLiteral
    event_kind: PlanningJobEventKindLiteral
    status: PlanningJobStatusLiteral
    payload: SafeEventPayloadResponse
    created_at_utc: str
    schema_version: int = 1

    @property
    def sequence(self) -> int:
        return self.sequence_number


class PlanningJobEventPageResponse(BaseModel):
    """Paginated collection of planning job lifecycle event projections."""

    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    items: tuple[PlanningJobEventResponse, ...]
    next_cursor: str | None = None

    @property
    def events(self) -> tuple[PlanningJobEventResponse, ...]:
        return self.items


PlanningJobsResponse = PlanningJobPageResponse
PlanningJobEventsPageResponse = PlanningJobEventPageResponse
PlanningJobEventsResponse = PlanningJobEventPageResponse
PlanningJobEventDTO = PlanningJobEventResponse


def _to_progress_response(prog: Any) -> SafeProgressResponse:
    """Project a dictionary or SafeProgressSnapshot into SafeProgressResponse."""
    if prog is None:
        return SafeProgressResponse()
    if hasattr(prog, "to_dict") and callable(prog.to_dict):
        d = prog.to_dict()
    elif isinstance(prog, Mapping):
        d = dict(prog)
    else:
        return SafeProgressResponse()

    stop_val = d.get("stop_reason")
    stop_str = str(stop_val.value if hasattr(stop_val, "value") else stop_val) if stop_val is not None else None

    return SafeProgressResponse(
        iterations=d.get("iterations", 0),
        discovered_nodes_count=d.get("discovered_nodes_count", 0),
        prerequisite_edges_count=d.get("prerequisite_edges_count", 0),
        frontier_nodes_count=d.get("frontier_nodes_count", 0),
        known_nodes_count=d.get("known_nodes_count", 0),
        unknown_nodes_count=d.get("unknown_nodes_count", 0),
        uncertain_nodes_count=d.get("uncertain_nodes_count", 0),
        pending_probes_count=d.get("pending_probes_count", 0),
        completed_probes_count=d.get("completed_probes_count", 0),
        pruned_nodes_count=d.get("pruned_nodes_count", 0),
        merged_nodes_count=d.get("merged_nodes_count", 0),
        final_nodes_count=d.get("final_nodes_count", 0),
        final_edges_count=d.get("final_edges_count", 0),
        stage_progress_percent=d.get("stage_progress_percent", 0),
        overall_progress_percent=d.get("overall_progress_percent", 0),
        stop_reason=stop_str,
    )


def _to_projection(snapshot: PlanningJobStateSnapshot) -> PlanningJobResponse:
    """Project a repository snapshot into a strict public response model."""
    progress = _to_progress_response(snapshot.progress)
    return PlanningJobResponse(
        id=snapshot.id,
        job_id=snapshot.job_id,
        status=snapshot.status,  # type: ignore[arg-type]
        current_stage=snapshot.current_stage,  # type: ignore[arg-type]
        topic=snapshot.topic,
        target_concept_id=snapshot.target_concept_id,
        target_concept_key=snapshot.target_concept_key,
        target_concept_title=snapshot.target_concept_title,
        progress=progress,
        checkpoint_data=snapshot.checkpoint_data,
        checkpoint=snapshot.checkpoint_data,
        planning_metadata=snapshot.planning_metadata,
        metadata=snapshot.planning_metadata,
        stop_reason=snapshot.stop_reason,
        error_code=snapshot.error_code,
        error_message=snapshot.error_message,
        version=snapshot.version,
        schema_version=snapshot.schema_version,
        created_at=snapshot.created_at,
        updated_at=snapshot.updated_at,
    )


def _check_forbidden_event_content(data: Any, depth: int = 0) -> None:
    """Inspect event payload structures recursively for secrets, prompts, and raw blobs."""
    if depth > 20:
        raise PlanningJobSecurityError()

    if data is None or isinstance(data, (bool, int, float)):
        return

    if isinstance(data, str):
        _check_safe_text(data)
        normalized = data.lower()
        if "bearer " in normalized or "eyJ" in data or "traceback (" in normalized:
            raise PlanningJobSecurityError()
        return

    if isinstance(data, (list, tuple, set, frozenset)):
        for item in data:
            _check_forbidden_event_content(item, depth + 1)
        return

    if isinstance(data, Mapping):
        for k, v in data.items():
            if not isinstance(k, str):
                raise PlanningJobSecurityError()
            k_lower = k.strip().lower()
            if k_lower in FORBIDDEN_EXACT_KEYS:
                raise PlanningJobSecurityError()
            for sub in FORBIDDEN_KEY_SUBSTRINGS:
                if sub in k_lower:
                    raise PlanningJobSecurityError()
            for sfx in FORBIDDEN_KEY_SUFFIXES:
                if k_lower.endswith(sfx):
                    raise PlanningJobSecurityError()
            _check_safe_text(k)
            _check_forbidden_event_content(v, depth + 1)
        return

    raise PlanningJobSecurityError()


def _to_event_projection(event: Any) -> PlanningJobEventResponse:
    """Project a contract event into a strict public response model with leak protection."""
    if isinstance(event, PlanningJobEvent):
        ev_id = event.event_id
        j_id = event.job_id
        seq = event.sequence_number
        stg = str(event.stage.value if hasattr(event.stage, "value") else event.stage)
        knd = str(event.event_kind.value if hasattr(event.event_kind, "value") else event.event_kind)
        sts = str(event.status.value if hasattr(event.status, "value") else event.status)
        created = event.created_at_utc
        p_dict = event.payload.to_dict()
    elif isinstance(event, Mapping):
        ev_id = UUID(str(event["event_id"]))
        j_id = UUID(str(event["job_id"]))
        seq = int(event["sequence_number"])
        stg = str(event["stage"])
        knd = str(event["event_kind"])
        sts = str(event["status"])
        created = str(event["created_at_utc"])
        raw_payload = event.get("payload", {})
        p_dict = raw_payload.to_dict() if hasattr(raw_payload, "to_dict") else dict(raw_payload)
    else:
        raise PlanningJobValidationError()

    # Security check on entire payload structure
    _check_forbidden_event_content(p_dict)

    prog_resp = _to_progress_response(p_dict.get("progress"))

    raw_probes = p_dict.get("pending_probes", ())
    clean_probes: list[SafeProbeResponse] = []
    for pr in raw_probes:
        if isinstance(pr, SafeProbeDescriptor):
            clean_probes.append(
                SafeProbeResponse(
                    probe_id=pr.probe_id,
                    node_id=pr.node_id,
                    format=pr.format,
                    requires_reasoning=pr.requires_reasoning,
                    target_dimension=pr.target_dimension,
                )
            )
        elif isinstance(pr, Mapping):
            clean_probes.append(
                SafeProbeResponse(
                    probe_id=str(pr["probe_id"]),
                    node_id=UUID(str(pr["node_id"])),
                    format=str(pr["format"]),
                    requires_reasoning=bool(pr.get("requires_reasoning", False)),
                    target_dimension=pr.get("target_dimension"),
                )
            )

    meta_raw = p_dict.get("metadata", {})
    clean_meta: dict[str, str | int | float | bool] = {}
    if isinstance(meta_raw, Mapping):
        for mk, mv in meta_raw.items():
            if isinstance(mv, (str, int, float, bool)) and not isinstance(mv, type(None)):
                clean_meta[str(mk)] = mv

    payload_resp = SafeEventPayloadResponse(
        stage=stg,  # type: ignore[arg-type]
        status=sts,  # type: ignore[arg-type]
        progress=prog_resp,
        stop_reason=p_dict.get("stop_reason"),
        error_code=p_dict.get("error_code"),
        error_message=p_dict.get("error_message"),
        pending_probes=tuple(clean_probes),
        metadata=clean_meta,
    )

    return PlanningJobEventResponse(
        event_id=ev_id,
        job_id=j_id,
        sequence_number=seq,
        stage=stg,  # type: ignore[arg-type]
        event_kind=knd,  # type: ignore[arg-type]
        status=sts,  # type: ignore[arg-type]
        payload=payload_resp,
        created_at_utc=created,
        schema_version=1,
    )


class PlanningJobRoute(APIRoute):
    """Route handler wrapping endpoints with strict error sanitization and headers."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        original_handler = super().get_route_handler()

        async def custom_handler(request: Request) -> Response:
            try:
                response: Response = await original_handler(request)
                for header, value in _NO_CACHE.items():
                    response.headers[header] = value
                return response
            except AuthServiceError:
                return JSONResponse(
                    status_code=503,
                    content={"detail": _AUTH_UNAVAILABLE_MESSAGE},
                    headers=_NO_CACHE,
                )
            except RequestValidationError:
                return JSONResponse(
                    status_code=400,
                    content={"detail": _INVALID_REQUEST_MESSAGE},
                    headers=_NO_CACHE,
                )
            except HTTPException as exc:
                headers = dict(_NO_CACHE)
                if exc.headers:
                    headers.update(exc.headers)
                detail = exc.detail
                if detail not in (
                    _INVALID_REQUEST_MESSAGE,
                    _AUTH_REQUIRED_MESSAGE,
                    _AUTH_UNAVAILABLE_MESSAGE,
                    _NOT_FOUND_MESSAGE,
                    _CONFLICT_MESSAGE,
                    _UNAVAILABLE_MESSAGE,
                ):
                    detail = (
                        _INVALID_REQUEST_MESSAGE
                        if exc.status_code == 400
                        else _UNAVAILABLE_MESSAGE
                    )
                return JSONResponse(
                    status_code=exc.status_code,
                    content={"detail": detail},
                    headers=headers,
                )
            except asyncio.CancelledError:
                raise
            except Exception:
                return JSONResponse(
                    status_code=503,
                    content={"detail": _UNAVAILABLE_MESSAGE},
                    headers=_NO_CACHE,
                )

        return custom_handler


_ERROR_RESPONSES: Final[dict[int | str, dict[str, type[BaseModel]]]] = {
    400: {"model": PlanningJobErrorResponse},
    401: {"model": PlanningJobErrorResponse},
    404: {"model": PlanningJobErrorResponse},
    409: {"model": PlanningJobErrorResponse},
    503: {"model": PlanningJobErrorResponse},
    "default": {"model": PlanningJobErrorResponse},
}


def _parse_job_id_param(raw_id: str) -> UUID:
    """Validate 36-character lowercase hyphenated UUID job_id path parameter."""
    if not isinstance(raw_id, str) or isinstance(raw_id, bool):
        raise HTTPException(
            status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE
        )
    if len(raw_id) != 36 or not _CANONICAL_UUID_RE.fullmatch(raw_id):
        raise HTTPException(
            status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE
        )
    try:
        parsed = UUID(raw_id)
        if str(parsed) != raw_id:
            raise HTTPException(
                status_code=400,
                detail=_INVALID_REQUEST_MESSAGE,
                headers=_NO_CACHE,
            )
        return parsed
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(
            status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE
        ) from None


def encode_event_cursor(sequence: int) -> str:
    """Encode an ascending event sequence number into an opaque cursor."""
    if (
        type(sequence) is not int
        or isinstance(sequence, bool)
        or not (0 <= sequence <= MAX_SEQUENCE_NUMBER)
    ):
        raise ValueError("Invalid sequence")
    raw_bytes = sequence.to_bytes(8, byteorder="big", signed=False)
    encoded = base64.urlsafe_b64encode(raw_bytes).decode("ascii").rstrip("=")
    return f"{_CURSOR_PREFIX}{encoded}"


def decode_event_cursor(cursor: str) -> int:
    """Decode an event cursor or sequence string into an ascending sequence number."""
    if not isinstance(cursor, str) or isinstance(cursor, bool) or not cursor:
        raise HTTPException(
            status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE
        )
    if cursor.startswith(_CURSOR_PREFIX):
        b64_part = cursor[_CURSOR_PREFIX_LEN:]
        padding = (4 - len(b64_part) % 4) % 4
        padded = b64_part + ("=" * padding)
        try:
            raw_bytes = base64.urlsafe_b64decode(padded)
            if len(raw_bytes) != 8:
                raise HTTPException(
                    status_code=400,
                    detail=_INVALID_REQUEST_MESSAGE,
                    headers=_NO_CACHE,
                )
            seq = int.from_bytes(raw_bytes, byteorder="big", signed=False)
            if not (0 <= seq <= MAX_SEQUENCE_NUMBER):
                raise HTTPException(
                    status_code=400,
                    detail=_INVALID_REQUEST_MESSAGE,
                    headers=_NO_CACHE,
                )
            return seq
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(
                status_code=400,
                detail=_INVALID_REQUEST_MESSAGE,
                headers=_NO_CACHE,
            ) from None

    if re.fullmatch(r"^(?:0|[1-9][0-9]{0,18})\Z", cursor):
        try:
            seq = int(cursor)
            if 0 <= seq <= MAX_SEQUENCE_NUMBER:
                return seq
        except Exception:
            pass

    raise HTTPException(
        status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE
    )


def _persist_local_contract_state(
    factory: sessionmaker[Session],
    owner_id: UUID,
    job_id: UUID,
    state: PlanningJobState,
    *,
    expected_status: str,
    planning_metadata: dict[str, Any] | None = None,
) -> bool:
    with factory() as session:
        repo = PlanningJobStateRepository(session, owner_id=owner_id)
        snapshot = repo.get(job_id)
        if snapshot.status != expected_status:
            return False
        repo.update(
            job_id=job_id,
            status=state.status.value,
            current_stage=state.current_stage.value,
            target_concept_id=state.target_concept_id,
            target_concept_key=state.target_concept_key,
            target_concept_title=state.target_concept_title,
            progress=state.progress.to_dict(),
            serialized_state=state.to_json(),
            planning_metadata=planning_metadata,
            stop_reason=state.stop_reason.value if state.stop_reason else None,
            clear_stop_reason=state.stop_reason is None,
            error_code=state.error_code.value if state.error_code else None,
            error_message=state.error_message,
            expected_version=snapshot.version,
        )
        session.commit()
        return True


def _complete_local_planning_job(
    factory: sessionmaker[Session],
    owner_id: UUID,
    job_id: UUID,
    state: PlanningJobState,
    run_result: PlanningRunResult,
) -> bool:
    with factory() as session:
        state_repo = PlanningJobStateRepository(session, owner_id=owner_id)
        snapshot = state_repo.get(job_id)
        if snapshot.status != "running":
            return False

        graph_repo = GraphRepository(session, owner_id=owner_id)
        target = graph_repo.create_concept(
            run_result.draft.target_concept_title,
            "Target concept for a local deterministic draft; no AI-generated teaching content.",
        )
        prerequisite = graph_repo.create_concept(
            "Prior knowledge check",
            "A placeholder for checking prerequisite understanding; no generated lesson content.",
        )
        graph_repo.add_edge(
            prerequisite.id,
            target.id,
            EdgeType.PREREQUISITE_OF,
        )

        plan = LessonPlan(
            owner_id=owner_id,
            target_concept_id=target.id,
            title=run_result.draft.lesson_plan_title,
            description=(
                "Local deterministic placeholder; not AI-generated or source-grounded "
                "instructional content."
            ),
        )
        session.add(plan)
        session.flush()
        graph_repo.add_plan_member(plan.id, prerequisite.id)
        graph_repo.add_plan_member(plan.id, target.id)

        final_progress = replace(
            state.progress,
            iterations=run_result.iterations,
            discovered_nodes_count=2,
            prerequisite_edges_count=1,
            final_nodes_count=2,
            final_edges_count=1,
        )
        state_with_target = replace(
            state,
            target_concept_id=target.id,
            target_concept_title=target.title,
        )
        completed, _ = complete_planning_job(
            state_with_target,
            final_progress=final_progress,
        )
        metadata = {
            **run_result.metadata,
            "lesson_plan_id": str(plan.id),
        }
        state_repo.update(
            job_id=job_id,
            status=completed.status.value,
            current_stage=completed.current_stage.value,
            target_concept_id=completed.target_concept_id,
            target_concept_title=completed.target_concept_title,
            progress=completed.progress.to_dict(),
            serialized_state=completed.to_json(),
            planning_metadata=metadata,
            stop_reason=completed.stop_reason.value if completed.stop_reason else None,
            error_code=None,
            error_message=None,
            expected_version=snapshot.version,
        )
        session.commit()
        return True


def _complete_provider_planning_job(
    factory: sessionmaker[Session],
    owner_id: UUID,
    job_id: UUID,
    state: PlanningJobState,
    run_result: PlanningRunResult,
) -> bool:
    with factory() as session:
        state_repo = PlanningJobStateRepository(session, owner_id=owner_id)
        snapshot = state_repo.get(job_id)
        if snapshot.status != "running":
            return False

        graph_repo = GraphRepository(session, owner_id=owner_id)
        target = graph_repo.create_concept(run_result.draft.target_concept_title)
        concept_ids = {target.title: target.id}
        for prerequisite in run_result.draft.prerequisites:
            concept = graph_repo.create_concept(prerequisite.title)
            concept_ids[concept.title] = concept.id
        for edge in run_result.draft.edges:
            graph_repo.add_edge(
                concept_ids[edge.prerequisite_title],
                concept_ids[edge.dependent_title],
                EdgeType.PREREQUISITE_OF,
            )

        plan = LessonPlan(
            owner_id=owner_id,
            target_concept_id=target.id,
            title=run_result.draft.lesson_plan_title,
            description=run_result.draft.lesson_plan_description,
        )
        session.add(plan)
        session.flush()
        for concept_id in concept_ids.values():
            graph_repo.add_plan_member(plan.id, concept_id)

        node_count = len(concept_ids)
        edge_count = len(run_result.draft.edges)
        final_progress = replace(
            state.progress,
            iterations=run_result.iterations,
            discovered_nodes_count=node_count,
            prerequisite_edges_count=edge_count,
            final_nodes_count=node_count,
            final_edges_count=edge_count,
        )
        state_with_target = replace(
            state,
            target_concept_id=target.id,
            target_concept_title=target.title,
        )
        completed, _ = complete_planning_job(
            state_with_target,
            final_progress=final_progress,
        )
        metadata = {
            **run_result.metadata,
            "lesson_plan_id": str(plan.id),
        }
        state_repo.update(
            job_id=job_id,
            status=completed.status.value,
            current_stage=completed.current_stage.value,
            target_concept_id=completed.target_concept_id,
            target_concept_title=completed.target_concept_title,
            progress=completed.progress.to_dict(),
            serialized_state=completed.to_json(),
            planning_metadata=metadata,
            stop_reason=completed.stop_reason.value if completed.stop_reason else None,
            error_code=None,
            error_message=None,
            expected_version=snapshot.version,
        )
        session.commit()
        return True


def _pause_local_planning_job(
    factory: sessionmaker[Session], owner_id: UUID, job_id: UUID
) -> None:
    with factory() as session:
        repo = PlanningJobStateRepository(session, owner_id=owner_id)
        snapshot = repo.get(job_id)
        if snapshot.status != "running" or not snapshot.serialized_state:
            return
        state = deserialize_planning_state(
            snapshot.serialized_state,
            expected_owner_id=owner_id,
        )
        paused, _ = pause_planning_job(state)
        repo.update(
            job_id=job_id,
            status=paused.status.value,
            stop_reason=paused.stop_reason.value if paused.stop_reason else None,
            progress=paused.progress.to_dict(),
            serialized_state=paused.to_json(),
            expected_version=snapshot.version,
        )
        session.commit()


def _fail_local_planning_job(
    factory: sessionmaker[Session], owner_id: UUID, job_id: UUID
) -> None:
    with factory() as session:
        repo = PlanningJobStateRepository(session, owner_id=owner_id)
        snapshot = repo.get(job_id)
        if snapshot.status not in ("queued", "running") or not snapshot.serialized_state:
            return
        state = deserialize_planning_state(
            snapshot.serialized_state,
            expected_owner_id=owner_id,
        )
        failed, _ = fail_planning_job(state, PlanningJobErrorCode.INTERNAL_ERROR)
        repo.update(
            job_id=job_id,
            status=failed.status.value,
            current_stage=failed.current_stage.value,
            progress=failed.progress.to_dict(),
            serialized_state=failed.to_json(),
            stop_reason=failed.stop_reason.value if failed.stop_reason else None,
            error_code=failed.error_code.value if failed.error_code else None,
            error_message=failed.error_message,
            expected_version=snapshot.version,
        )
        session.commit()


def _fail_provider_planning_job(
    factory: sessionmaker[Session],
    owner_id: UUID,
    job_id: UUID,
    error_code: PlanningJobErrorCode,
) -> None:
    with factory() as session:
        repo = PlanningJobStateRepository(session, owner_id=owner_id)
        snapshot = repo.get(job_id)
        if snapshot.status not in ("queued", "running") or not snapshot.serialized_state:
            return
        state = deserialize_planning_state(
            snapshot.serialized_state,
            expected_owner_id=owner_id,
        )
        failed, _ = fail_planning_job(state, error_code)
        repo.update(
            job_id=job_id,
            status=failed.status.value,
            current_stage=failed.current_stage.value,
            progress=failed.progress.to_dict(),
            serialized_state=failed.to_json(),
            stop_reason=failed.stop_reason.value if failed.stop_reason else None,
            error_code=failed.error_code.value if failed.error_code else None,
            error_message=failed.error_message,
            expected_version=snapshot.version,
        )
        session.commit()


def _run_local_planning_job(
    factory: sessionmaker[Session],
    owner_id: UUID,
    job_id: UUID,
    executor: PlanningExecutor,
) -> None:
    try:
        with factory() as session:
            repo = PlanningJobStateRepository(session, owner_id=owner_id)
            snapshot = repo.get(job_id)
            if snapshot.status != "queued" or not snapshot.serialized_state:
                return
            state = deserialize_planning_state(
                snapshot.serialized_state,
                expected_owner_id=owner_id,
            )
            state, _ = start_planning_job(state)
            repo.update(
                job_id=job_id,
                status=state.status.value,
                current_stage=state.current_stage.value,
                progress=state.progress.to_dict(),
                serialized_state=state.to_json(),
                clear_stop_reason=True,
                expected_version=snapshot.version,
            )
            session.commit()

        run_result = run_bounded_planning(
            PlanningRequest(
                topic=snapshot.topic,
                target_concept_title=snapshot.target_concept_title,
                target_concept_key=snapshot.target_concept_key,
            ),
            executor,
        )
        for stage in STAGE_SEQUENCE[1:]:
            state, _ = transition_to_stage(state, stage)
            if not _persist_local_contract_state(
                factory,
                owner_id,
                job_id,
                state,
                expected_status="running",
            ):
                return
        _complete_local_planning_job(factory, owner_id, job_id, state, run_result)
    except PlanningExecutionPaused:
        try:
            _pause_local_planning_job(factory, owner_id, job_id)
        except Exception:
            _logger.error(_LOCAL_EXECUTION_ERROR_MESSAGE)
    except Exception:
        _logger.error(_LOCAL_EXECUTION_ERROR_MESSAGE)
        try:
            _fail_local_planning_job(factory, owner_id, job_id)
        except Exception:
            _logger.error(_LOCAL_EXECUTION_ERROR_MESSAGE)


async def _run_provider_planning_job(
    factory: sessionmaker[Session],
    owner_id: UUID,
    job_id: UUID,
    service: ProviderPlanningService,
) -> None:
    try:
        with factory() as session:
            repo = PlanningJobStateRepository(session, owner_id=owner_id)
            snapshot = repo.get(job_id)
            if snapshot.status != "queued" or not snapshot.serialized_state:
                return
            state = deserialize_planning_state(
                snapshot.serialized_state,
                expected_owner_id=owner_id,
            )
            state, _ = start_planning_job(state)
            repo.update(
                job_id=job_id,
                status=state.status.value,
                current_stage=state.current_stage.value,
                progress=state.progress.to_dict(),
                serialized_state=state.to_json(),
                clear_stop_reason=True,
                expected_version=snapshot.version,
            )
            session.commit()

        try:
            run_result = await service.plan(
                PlanningRequest(
                    topic=snapshot.topic,
                    target_concept_title=snapshot.target_concept_title,
                    target_concept_key=snapshot.target_concept_key,
                )
            )
        except (ChatTimeoutError, TimeoutError):
            _fail_provider_planning_job(
                factory, owner_id, job_id, PlanningJobErrorCode.TIMEOUT
            )
            return
        except ProviderUnavailableError:
            _fail_provider_planning_job(
                factory,
                owner_id,
                job_id,
                PlanningJobErrorCode.PROVIDER_UNAVAILABLE,
            )
            return
        except (PlanningProviderValidationError, ChatAdapterError):
            _fail_provider_planning_job(
                factory, owner_id, job_id, PlanningJobErrorCode.PROVIDER_FAILURE
            )
            return
        except Exception:
            _logger.error(_PROVIDER_EXECUTION_ERROR_MESSAGE)
            _fail_provider_planning_job(
                factory, owner_id, job_id, PlanningJobErrorCode.PROVIDER_FAILURE
            )
            return

        if (
            type(run_result) is not PlanningRunResult
            or run_result.iterations != 1
            or run_result.metadata.get("execution_mode") != "ai_provider"
            or run_result.metadata.get("source_grounding_status")
            != "required_unavailable"
        ):
            _fail_provider_planning_job(
                factory, owner_id, job_id, PlanningJobErrorCode.PROVIDER_FAILURE
            )
            return

        for stage in STAGE_SEQUENCE[1:]:
            state, _ = transition_to_stage(state, stage)
            if not _persist_local_contract_state(
                factory,
                owner_id,
                job_id,
                state,
                expected_status="running",
            ):
                return
        _complete_provider_planning_job(factory, owner_id, job_id, state, run_result)
    except asyncio.CancelledError:
        raise
    except Exception:
        _logger.error(_PROVIDER_EXECUTION_ERROR_MESSAGE)
        try:
            _fail_provider_planning_job(
                factory, owner_id, job_id, PlanningJobErrorCode.INTERNAL_ERROR
            )
        except Exception:
            _logger.error(_PROVIDER_EXECUTION_ERROR_MESSAGE)


def create_planning_job_router(
    *,
    require_principal: Callable[[Request], AuthPrincipalResponse],
    get_session_factory: Callable[[], sessionmaker[Session]],
    event_source: Callable[..., Sequence[Any]] | None = None,
    local_executor: PlanningExecutor | None = None,
    provider_planning_service: ProviderPlanningService | None = None,
) -> APIRouter:
    """Create versioned owner-scoped planning job router."""
    if not callable(require_principal) or not callable(get_session_factory):
        raise ValueError(_CONFIG_ERROR_MESSAGE) from None
    if local_executor is not None and not callable(getattr(local_executor, "step", None)):
        raise ValueError(_CONFIG_ERROR_MESSAGE) from None
    if provider_planning_service is not None and not isinstance(
        provider_planning_service, ProviderPlanningService
    ):
        raise ValueError(_CONFIG_ERROR_MESSAGE) from None
    if local_executor is not None and provider_planning_service is not None:
        raise ValueError(_CONFIG_ERROR_MESSAGE) from None

    router = APIRouter(
        prefix="/api/v1",
        tags=["planning-jobs"],
        route_class=PlanningJobRoute,
        responses=_ERROR_RESPONSES,
    )

    @router.post(
        "/planning-jobs",
        status_code=201,
        response_model=PlanningJobResponse,
    )
    def create_job_endpoint(
        body: CreatePlanningJobRequest,
        request: Request,
        response: Response,
        background_tasks: BackgroundTasks,
        principal: AuthPrincipalResponse = Depends(require_principal),
    ) -> PlanningJobResponse:
        raw_query = request.scope.get("query_string", b"")
        if raw_query or len(request.query_params) > 0:
            raise HTTPException(
                status_code=400,
                detail=_INVALID_REQUEST_MESSAGE,
                headers=_NO_CACHE,
            )

        if "\n" in body.topic or "\r" in body.topic:
            raise HTTPException(
                status_code=400,
                detail=_INVALID_REQUEST_MESSAGE,
                headers=_NO_CACHE,
            )

        try:
            _check_safe_text(body.topic)
            if body.target_concept_title is not None:
                if "\n" in body.target_concept_title or "\r" in body.target_concept_title:
                    raise HTTPException(
                        status_code=400,
                        detail=_INVALID_REQUEST_MESSAGE,
                        headers=_NO_CACHE,
                    )
                _check_safe_text(body.target_concept_title)
            if body.target_concept_key is not None:
                normalize_concept_key(body.target_concept_key)
        except PlanningJobError:
            raise HTTPException(
                status_code=400,
                detail=_INVALID_REQUEST_MESSAGE,
                headers=_NO_CACHE,
            ) from None

        max_turns = body.max_turns if body.max_turns is not None else 100
        max_tokens = (
            body.max_requested_output_tokens
            if body.max_requested_output_tokens is not None
            else 32000
        )

        factory = get_session_factory()
        session = factory()
        try:
            # 1. Create planner AgentJob with result_metadata NULL
            agent_repo = AgentJobRepository(session, owner_id=principal.user_id)
            agent_job = agent_repo.create(
                role="planner",
                max_turns=max_turns,
                max_requested_output_tokens=max_tokens,
                job_id=_coerce_uuid_input(body.job_id),
            )

            # 2. Create durable planning state and checkpoint separately
            contract_state, initial_event = create_planning_job(
                owner_id=principal.user_id,
                topic=body.topic,
                job_id=agent_job.id,
            )
            checkpoint = create_checkpoint(contract_state)

            contract_state = PlanningJobState(
                job_id=contract_state.job_id,
                owner_id=contract_state.owner_id,
                topic=contract_state.topic,
                status=contract_state.status,
                current_stage=contract_state.current_stage,
                target_concept_id=_coerce_uuid_input(body.target_concept_id),
                target_concept_key=body.target_concept_key,
                target_concept_title=body.target_concept_title,
                progress=contract_state.progress,
                events=contract_state.events,
                checkpoint_ids=(checkpoint.checkpoint_id,),
                created_at_utc=contract_state.created_at_utc,
                updated_at_utc=contract_state.updated_at_utc,
            )

            state_repo = PlanningJobStateRepository(
                session, owner_id=principal.user_id
            )
            state_snapshot = state_repo.create(
                job_id=agent_job.id,
                topic=body.topic,
                status="queued",
                current_stage="target_resolution",
                target_concept_id=_coerce_uuid_input(body.target_concept_id),
                target_concept_key=body.target_concept_key,
                target_concept_title=body.target_concept_title,
                progress=contract_state.progress.to_dict(),
                checkpoint_data=checkpoint.to_dict(),
                serialized_state=contract_state.to_json(),
                planning_metadata=body.planning_metadata,
            )
            session.commit()
            if provider_planning_service is not None:
                background_tasks.add_task(
                    _run_provider_planning_job,
                    factory,
                    principal.user_id,
                    agent_job.id,
                    provider_planning_service,
                )
            elif local_executor is not None:
                background_tasks.add_task(
                    _run_local_planning_job,
                    factory,
                    principal.user_id,
                    agent_job.id,
                    local_executor,
                )
            return _to_projection(state_snapshot)
        except (
            PlanningJobValidationError,
            PlanningJobStateValidationError,
            PlanningJobSecurityError,
            PlanningJobStateSecurityError,
            AgentJobValidationError,
        ):
            session.rollback()
            raise HTTPException(
                status_code=400,
                detail=_INVALID_REQUEST_MESSAGE,
                headers=_NO_CACHE,
            ) from None
        except (PlanningJobStateConflictError, IntegrityError):
            session.rollback()
            raise HTTPException(
                status_code=409, detail=_CONFLICT_MESSAGE, headers=_NO_CACHE
            ) from None
        except HTTPException:
            session.rollback()
            raise
        except Exception:
            session.rollback()
            raise HTTPException(
                status_code=503, detail=_UNAVAILABLE_MESSAGE, headers=_NO_CACHE
            ) from None
        finally:
            session.close()

    @router.get(
        "/planning-jobs",
        response_model=PlanningJobPageResponse,
        openapi_extra={
            "parameters": [
                {
                    "name": "limit",
                    "in": "query",
                    "required": False,
                    "schema": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 500,
                        "default": 50,
                    },
                    "description": "Maximum number of planning job projections to return (1 to 500).",
                },
                {
                    "name": "cursor",
                    "in": "query",
                    "required": False,
                    "schema": {
                        "type": "string",
                    },
                    "description": "Opaque pagination cursor from a previous page.",
                },
                {
                    "name": "status",
                    "in": "query",
                    "required": False,
                    "schema": {
                        "type": "string",
                        "enum": sorted(CLOSED_JOB_STATUSES),
                    },
                    "description": "Optional exact status filter.",
                },
                {
                    "name": "stage",
                    "in": "query",
                    "required": False,
                    "schema": {
                        "type": "string",
                        "enum": sorted(CLOSED_PLANNING_STAGES),
                    },
                    "description": "Optional exact stage filter.",
                },
            ]
        },
    )
    def list_jobs_endpoint(
        request: Request,
        response: Response,
        principal: AuthPrincipalResponse = Depends(require_principal),
    ) -> PlanningJobPageResponse:
        raw_query = request.scope.get("query_string", b"")
        if isinstance(raw_query, (bytes, bytearray)):
            if len(raw_query) > 256:
                raise HTTPException(
                    status_code=400,
                    detail=_INVALID_REQUEST_MESSAGE,
                    headers=_NO_CACHE,
                )
        elif isinstance(raw_query, str):
            if len(raw_query.encode("latin1", "replace")) > 256:
                raise HTTPException(
                    status_code=400,
                    detail=_INVALID_REQUEST_MESSAGE,
                    headers=_NO_CACHE,
                )

        seen_keys: set[str] = set()
        raw_limit: str | None = None
        raw_cursor: str | None = None
        raw_after_job_id: str | None = None
        raw_status: str | None = None
        raw_stage: str | None = None

        for key, val in request.query_params.multi_items():
            if key not in _ALLOWED_LIST_QUERY_KEYS:
                raise HTTPException(
                    status_code=400,
                    detail=_INVALID_REQUEST_MESSAGE,
                    headers=_NO_CACHE,
                )
            if key in seen_keys:
                raise HTTPException(
                    status_code=400,
                    detail=_INVALID_REQUEST_MESSAGE,
                    headers=_NO_CACHE,
                )
            seen_keys.add(key)
            if key == "limit":
                raw_limit = val
            elif key in ("cursor", "after_id"):
                raw_cursor = val
            elif key == "after_job_id":
                raw_after_job_id = val
            elif key == "status":
                raw_status = val
            elif key in ("stage", "current_stage"):
                raw_stage = val

        if "cursor" in seen_keys and "after_id" in seen_keys:
            raise HTTPException(
                status_code=400,
                detail=_INVALID_REQUEST_MESSAGE,
                headers=_NO_CACHE,
            )
        if "stage" in seen_keys and "current_stage" in seen_keys:
            raise HTTPException(
                status_code=400,
                detail=_INVALID_REQUEST_MESSAGE,
                headers=_NO_CACHE,
            )

        if raw_query and not seen_keys:
            raise HTTPException(
                status_code=400,
                detail=_INVALID_REQUEST_MESSAGE,
                headers=_NO_CACHE,
            )

        limit = 50
        if raw_limit is not None:
            if not _LIMIT_RE.fullmatch(raw_limit):
                raise HTTPException(
                    status_code=400,
                    detail=_INVALID_REQUEST_MESSAGE,
                    headers=_NO_CACHE,
                )
            limit = int(raw_limit)
            if not 1 <= limit <= 500:
                raise HTTPException(
                    status_code=400,
                    detail=_INVALID_REQUEST_MESSAGE,
                    headers=_NO_CACHE,
                )

        status_filter: str | None = None
        if raw_status is not None:
            if raw_status not in CLOSED_JOB_STATUSES:
                raise HTTPException(
                    status_code=400,
                    detail=_INVALID_REQUEST_MESSAGE,
                    headers=_NO_CACHE,
                )
            status_filter = raw_status

        stage_filter: str | None = None
        if raw_stage is not None:
            if raw_stage not in CLOSED_PLANNING_STAGES:
                raise HTTPException(
                    status_code=400,
                    detail=_INVALID_REQUEST_MESSAGE,
                    headers=_NO_CACHE,
                )
            stage_filter = raw_stage

        after_id: UUID | None = None
        if raw_cursor is not None:
            if not raw_cursor:
                raise HTTPException(
                    status_code=400,
                    detail=_INVALID_REQUEST_MESSAGE,
                    headers=_NO_CACHE,
                )
            if raw_cursor.startswith("v1."):
                try:
                    after_id = decode_graph_cursor(raw_cursor)
                except GraphCursorError:
                    raise HTTPException(
                        status_code=400,
                        detail=_INVALID_REQUEST_MESSAGE,
                        headers=_NO_CACHE,
                    ) from None
            else:
                try:
                    after_id = UUID(raw_cursor)
                    if str(after_id) != raw_cursor.lower():
                        raise HTTPException(
                            status_code=400,
                            detail=_INVALID_REQUEST_MESSAGE,
                            headers=_NO_CACHE,
                        )
                except HTTPException:
                    raise
                except Exception:
                    raise HTTPException(
                        status_code=400,
                        detail=_INVALID_REQUEST_MESSAGE,
                        headers=_NO_CACHE,
                    ) from None

        after_job_id: UUID | None = None
        if raw_after_job_id is not None:
            try:
                after_job_id = _parse_job_id_param(raw_after_job_id)
            except Exception:
                raise HTTPException(
                    status_code=400,
                    detail=_INVALID_REQUEST_MESSAGE,
                    headers=_NO_CACHE,
                ) from None

        try:
            factory = get_session_factory()
            with factory() as session:
                repo = PlanningJobStateRepository(
                    session, owner_id=principal.user_id
                )
                if limit < 500:
                    fetch_limit = limit + 1
                    snapshots = repo.list(
                        status=status_filter,
                        current_stage=stage_filter,
                        limit=fetch_limit,
                        after_id=after_id,
                        after_job_id=after_job_id,
                    )
                    if len(snapshots) > limit:
                        items_snaps = snapshots[:limit]
                        next_cursor = encode_graph_cursor(items_snaps[-1].id)
                    else:
                        items_snaps = snapshots
                        next_cursor = None
                else:
                    snapshots = repo.list(
                        status=status_filter,
                        current_stage=stage_filter,
                        limit=limit,
                        after_id=after_id,
                        after_job_id=after_job_id,
                    )
                    items_snaps = snapshots
                    if len(snapshots) == 500:
                        more = repo.list(
                            status=status_filter,
                            current_stage=stage_filter,
                            limit=1,
                            after_id=snapshots[-1].id,
                        )
                        next_cursor = (
                            encode_graph_cursor(snapshots[-1].id)
                            if more
                            else None
                        )
                    else:
                        next_cursor = None

                items = tuple(_to_projection(s) for s in items_snaps)
                return PlanningJobPageResponse(
                    items=items, next_cursor=next_cursor
                )
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(
                status_code=503, detail=_UNAVAILABLE_MESSAGE, headers=_NO_CACHE
            ) from None

    @router.get(
        "/planning-jobs/{job_id}",
        response_model=PlanningJobResponse,
        openapi_extra={
            "parameters": [
                {
                    "name": "job_id",
                    "in": "path",
                    "required": True,
                    "schema": {
                        "type": "string",
                    },
                    "description": "UUID job identifier.",
                }
            ]
        },
    )
    def get_job_endpoint(
        job_id: str,
        request: Request,
        response: Response,
        principal: AuthPrincipalResponse = Depends(require_principal),
    ) -> PlanningJobResponse:
        raw_query = request.scope.get("query_string", b"")
        if raw_query or len(request.query_params) > 0:
            raise HTTPException(
                status_code=400,
                detail=_INVALID_REQUEST_MESSAGE,
                headers=_NO_CACHE,
            )

        parsed_id = _parse_job_id_param(job_id)

        try:
            factory = get_session_factory()
            with factory() as session:
                repo = PlanningJobStateRepository(
                    session, owner_id=principal.user_id
                )
                try:
                    snapshot = repo.get(parsed_id)
                except PlanningJobStateNotFoundError:
                    raise HTTPException(
                        status_code=404,
                        detail=_NOT_FOUND_MESSAGE,
                        headers=_NO_CACHE,
                    ) from None
                return _to_projection(snapshot)
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(
                status_code=503, detail=_UNAVAILABLE_MESSAGE, headers=_NO_CACHE
            ) from None

    @router.post(
        "/planning-jobs/{job_id}/cancel",
        response_model=PlanningJobResponse,
        openapi_extra={
            "parameters": [
                {
                    "name": "job_id",
                    "in": "path",
                    "required": True,
                    "schema": {
                        "type": "string",
                    },
                    "description": "UUID job identifier to cancel.",
                }
            ]
        },
    )
    def cancel_job_endpoint(
        job_id: str,
        request: Request,
        response: Response,
        body: CancelPlanningJobRequest | None = None,
        principal: AuthPrincipalResponse = Depends(require_principal),
    ) -> PlanningJobResponse:
        raw_query = request.scope.get("query_string", b"")
        if raw_query or len(request.query_params) > 0:
            raise HTTPException(
                status_code=400,
                detail=_INVALID_REQUEST_MESSAGE,
                headers=_NO_CACHE,
            )

        parsed_id = _parse_job_id_param(job_id)

        factory = get_session_factory()
        session = factory()
        try:
            state_repo = PlanningJobStateRepository(
                session, owner_id=principal.user_id
            )
            agent_repo = AgentJobRepository(session, owner_id=principal.user_id)

            try:
                snapshot = state_repo.get(parsed_id)
            except PlanningJobStateNotFoundError:
                raise HTTPException(
                    status_code=404,
                    detail=_NOT_FOUND_MESSAGE,
                    headers=_NO_CACHE,
                ) from None

            if (
                body is not None
                and body.expected_version is not None
                and snapshot.version != body.expected_version
            ):
                raise HTTPException(
                    status_code=409, detail=_CONFLICT_MESSAGE, headers=_NO_CACHE
                )

            # Idempotent return if already cancelled
            if snapshot.status == "cancelled":
                return _to_projection(snapshot)

            # If terminal (completed or failed), cancellation is illegal
            if snapshot.status in ("completed", "failed"):
                raise HTTPException(
                    status_code=409, detail=_CONFLICT_MESSAGE, headers=_NO_CACHE
                )

            # Cancel underlying AgentJob
            try:
                agent_repo.cancel(parsed_id)
            except AgentJobNotFoundError:
                raise HTTPException(
                    status_code=404,
                    detail=_NOT_FOUND_MESSAGE,
                    headers=_NO_CACHE,
                ) from None
            except AgentJobStateError:
                raise HTTPException(
                    status_code=409, detail=_CONFLICT_MESSAGE, headers=_NO_CACHE
                ) from None

            # Contract cancellation
            serialized_state = None
            if snapshot.serialized_state:
                try:
                    contract_state = deserialize_planning_state(
                        snapshot.serialized_state,
                        expected_owner_id=principal.user_id,
                    )
                    cancel_reason = (
                        PlanningStopReason(body.reason)
                        if body and body.reason in PlanningStopReason
                        else PlanningStopReason.USER_CANCELLED
                    )
                    contract_state, cancel_ev = cancel_planning_job(
                        contract_state,
                        reason=cancel_reason,
                    )
                    serialized_state = contract_state.to_json()
                except PlanningJobStateError:
                    raise HTTPException(
                        status_code=409,
                        detail=_CONFLICT_MESSAGE,
                        headers=_NO_CACHE,
                    ) from None

            updated_snapshot = state_repo.update(
                job_id=parsed_id,
                status="cancelled",
                stop_reason=body.reason if (body and body.reason) else "user_cancelled",
                error_code="cancelled",
                error_message=ERROR_PLANNING_JOB_CANCELLED,
                serialized_state=serialized_state,
                expected_version=body.expected_version
                if (body and body.expected_version is not None)
                else None,
            )
            session.commit()
            return _to_projection(updated_snapshot)
        except PlanningJobStateNotFoundError:
            session.rollback()
            raise HTTPException(
                status_code=404, detail=_NOT_FOUND_MESSAGE, headers=_NO_CACHE
            ) from None
        except (PlanningJobStateConflictError, PlanningJobStateError):
            session.rollback()
            raise HTTPException(
                status_code=409, detail=_CONFLICT_MESSAGE, headers=_NO_CACHE
            ) from None
        except (PlanningJobStateValidationError, PlanningJobValidationError):
            session.rollback()
            raise HTTPException(
                status_code=400,
                detail=_INVALID_REQUEST_MESSAGE,
                headers=_NO_CACHE,
            ) from None
        except HTTPException:
            session.rollback()
            raise
        except Exception:
            session.rollback()
            raise HTTPException(
                status_code=503, detail=_UNAVAILABLE_MESSAGE, headers=_NO_CACHE
            ) from None
        finally:
            session.close()

    @router.post(
        "/planning-jobs/{job_id}/pause",
        response_model=PlanningJobResponse,
        openapi_extra={
            "parameters": [
                {
                    "name": "job_id",
                    "in": "path",
                    "required": True,
                    "schema": {
                        "type": "string",
                    },
                    "description": "UUID job identifier to pause.",
                }
            ]
        },
    )
    def pause_job_endpoint(
        job_id: str,
        request: Request,
        response: Response,
        body: PausePlanningJobRequest | None = None,
        principal: AuthPrincipalResponse = Depends(require_principal),
    ) -> PlanningJobResponse:
        raw_query = request.scope.get("query_string", b"")
        if raw_query or len(request.query_params) > 0:
            raise HTTPException(
                status_code=400,
                detail=_INVALID_REQUEST_MESSAGE,
                headers=_NO_CACHE,
            )

        parsed_id = _parse_job_id_param(job_id)

        factory = get_session_factory()
        session = factory()
        try:
            state_repo = PlanningJobStateRepository(
                session, owner_id=principal.user_id
            )

            try:
                snapshot = state_repo.get(parsed_id)
            except PlanningJobStateNotFoundError:
                raise HTTPException(
                    status_code=404,
                    detail=_NOT_FOUND_MESSAGE,
                    headers=_NO_CACHE,
                ) from None

            if (
                body is not None
                and body.expected_version is not None
                and snapshot.version != body.expected_version
            ):
                raise HTTPException(
                    status_code=409, detail=_CONFLICT_MESSAGE, headers=_NO_CACHE
                )

            if snapshot.status != "running":
                raise HTTPException(
                    status_code=409, detail=_CONFLICT_MESSAGE, headers=_NO_CACHE
                )

            checkpoint_data = snapshot.checkpoint_data
            serialized_state = None
            if snapshot.serialized_state:
                try:
                    contract_state = deserialize_planning_state(
                        snapshot.serialized_state,
                        expected_owner_id=principal.user_id,
                    )
                    contract_state, pause_ev = pause_planning_job(
                        contract_state,
                        reason=PlanningStopReason(body.reason)
                        if (body and body.reason and body.reason in PlanningStopReason)
                        else PlanningStopReason.DIAGNOSTIC_PROBE_REQUIRED,
                    )
                    cp = create_checkpoint(contract_state)
                    checkpoint_data = cp.to_dict()
                    serialized_state = contract_state.to_json()
                except PlanningJobStateError:
                    raise HTTPException(
                        status_code=409,
                        detail=_CONFLICT_MESSAGE,
                        headers=_NO_CACHE,
                    ) from None

            updated_snapshot = state_repo.update(
                job_id=parsed_id,
                status="paused",
                stop_reason=body.reason
                if (body and body.reason)
                else "diagnostic_probe_required",
                checkpoint_data=checkpoint_data,
                serialized_state=serialized_state,
                expected_version=body.expected_version
                if (body and body.expected_version is not None)
                else None,
            )
            session.commit()
            return _to_projection(updated_snapshot)
        except PlanningJobStateNotFoundError:
            session.rollback()
            raise HTTPException(
                status_code=404, detail=_NOT_FOUND_MESSAGE, headers=_NO_CACHE
            ) from None
        except (PlanningJobStateConflictError, PlanningJobStateError):
            session.rollback()
            raise HTTPException(
                status_code=409, detail=_CONFLICT_MESSAGE, headers=_NO_CACHE
            ) from None
        except (PlanningJobStateValidationError, PlanningJobValidationError):
            session.rollback()
            raise HTTPException(
                status_code=400,
                detail=_INVALID_REQUEST_MESSAGE,
                headers=_NO_CACHE,
            ) from None
        except HTTPException:
            session.rollback()
            raise
        except Exception:
            session.rollback()
            raise HTTPException(
                status_code=503, detail=_UNAVAILABLE_MESSAGE, headers=_NO_CACHE
            ) from None
        finally:
            session.close()

    @router.post(
        "/planning-jobs/{job_id}/resume",
        response_model=PlanningJobResponse,
        openapi_extra={
            "parameters": [
                {
                    "name": "job_id",
                    "in": "path",
                    "required": True,
                    "schema": {
                        "type": "string",
                    },
                    "description": "UUID job identifier to resume.",
                }
            ]
        },
    )
    def resume_job_endpoint(
        job_id: str,
        request: Request,
        response: Response,
        body: ResumePlanningJobRequest | None = None,
        principal: AuthPrincipalResponse = Depends(require_principal),
    ) -> PlanningJobResponse:
        raw_query = request.scope.get("query_string", b"")
        if raw_query or len(request.query_params) > 0:
            raise HTTPException(
                status_code=400,
                detail=_INVALID_REQUEST_MESSAGE,
                headers=_NO_CACHE,
            )

        parsed_id = _parse_job_id_param(job_id)

        factory = get_session_factory()
        session = factory()
        try:
            state_repo = PlanningJobStateRepository(
                session, owner_id=principal.user_id
            )

            try:
                snapshot = state_repo.get(parsed_id)
            except PlanningJobStateNotFoundError:
                raise HTTPException(
                    status_code=404,
                    detail=_NOT_FOUND_MESSAGE,
                    headers=_NO_CACHE,
                ) from None

            if (
                body is not None
                and body.expected_version is not None
                and snapshot.version != body.expected_version
            ):
                raise HTTPException(
                    status_code=409, detail=_CONFLICT_MESSAGE, headers=_NO_CACHE
                )

            if snapshot.status != "paused":
                raise HTTPException(
                    status_code=409, detail=_CONFLICT_MESSAGE, headers=_NO_CACHE
                )

            serialized_state = None
            if snapshot.serialized_state:
                try:
                    contract_state = deserialize_planning_state(
                        snapshot.serialized_state,
                        expected_owner_id=principal.user_id,
                    )
                    contract_state, resume_ev = resume_planning_job(
                        contract_state,
                        expected_owner_id=principal.user_id,
                        progress=body.progress if (body and body.progress) else None,
                    )
                    serialized_state = contract_state.to_json()
                except PlanningJobStateError:
                    raise HTTPException(
                        status_code=409,
                        detail=_CONFLICT_MESSAGE,
                        headers=_NO_CACHE,
                    ) from None

            updated_snapshot = state_repo.update(
                job_id=parsed_id,
                status="running",
                stop_reason=None,
                clear_stop_reason=True,
                progress=body.progress if (body and body.progress) else None,
                serialized_state=serialized_state,
                expected_version=body.expected_version
                if (body and body.expected_version is not None)
                else None,
            )
            session.commit()
            return _to_projection(updated_snapshot)
        except PlanningJobStateNotFoundError:
            session.rollback()
            raise HTTPException(
                status_code=404, detail=_NOT_FOUND_MESSAGE, headers=_NO_CACHE
            ) from None
        except (PlanningJobStateConflictError, PlanningJobStateError):
            session.rollback()
            raise HTTPException(
                status_code=409, detail=_CONFLICT_MESSAGE, headers=_NO_CACHE
            ) from None
        except (PlanningJobStateValidationError, PlanningJobValidationError):
            session.rollback()
            raise HTTPException(
                status_code=400,
                detail=_INVALID_REQUEST_MESSAGE,
                headers=_NO_CACHE,
            ) from None
        except HTTPException:
            session.rollback()
            raise
        except Exception:
            session.rollback()
            raise HTTPException(
                status_code=503, detail=_UNAVAILABLE_MESSAGE, headers=_NO_CACHE
            ) from None
        finally:
            session.close()

    @router.post(
        "/planning-jobs/{job_id}/checkpoint",
        response_model=PlanningJobResponse,
        openapi_extra={
            "parameters": [
                {
                    "name": "job_id",
                    "in": "path",
                    "required": True,
                    "schema": {
                        "type": "string",
                    },
                    "description": "UUID job identifier to checkpoint.",
                }
            ]
        },
    )
    @router.post(
        "/planning-jobs/{job_id}/checkpoints",
        response_model=PlanningJobResponse,
        include_in_schema=False,
    )
    def checkpoint_job_endpoint(
        job_id: str,
        request: Request,
        response: Response,
        body: CheckpointPlanningJobRequest | None = None,
        principal: AuthPrincipalResponse = Depends(require_principal),
    ) -> PlanningJobResponse:
        raw_query = request.scope.get("query_string", b"")
        if raw_query or len(request.query_params) > 0:
            raise HTTPException(
                status_code=400,
                detail=_INVALID_REQUEST_MESSAGE,
                headers=_NO_CACHE,
            )

        parsed_id = _parse_job_id_param(job_id)

        factory = get_session_factory()
        session = factory()
        try:
            state_repo = PlanningJobStateRepository(
                session, owner_id=principal.user_id
            )

            try:
                snapshot = state_repo.get(parsed_id)
            except PlanningJobStateNotFoundError:
                raise HTTPException(
                    status_code=404,
                    detail=_NOT_FOUND_MESSAGE,
                    headers=_NO_CACHE,
                ) from None

            if (
                body is not None
                and body.expected_version is not None
                and snapshot.version != body.expected_version
            ):
                raise HTTPException(
                    status_code=409, detail=_CONFLICT_MESSAGE, headers=_NO_CACHE
                )

            # Check legal stage transition if current_stage is requested
            if body and body.current_stage and body.current_stage != snapshot.current_stage:
                if snapshot.status != "running":
                    raise HTTPException(
                        status_code=409,
                        detail=_CONFLICT_MESSAGE,
                        headers=_NO_CACHE,
                    )
                curr_idx = STAGE_ORDER_INDEX.get(PlanningStage(snapshot.current_stage))
                target_idx = STAGE_ORDER_INDEX.get(PlanningStage(body.current_stage))
                if curr_idx is None or target_idx is None or target_idx != curr_idx + 1:
                    raise HTTPException(
                        status_code=409,
                        detail=_CONFLICT_MESSAGE,
                        headers=_NO_CACHE,
                    )

            # Check legal status transition if status is requested
            if body and body.status and body.status != snapshot.status:
                if snapshot.status in TERMINAL_STATUSES:
                    raise HTTPException(
                        status_code=409,
                        detail=_CONFLICT_MESSAGE,
                        headers=_NO_CACHE,
                    )

            cp_dict = body.checkpoint_data or body.checkpoint if body else None
            serialized_state = None

            if cp_dict is None and snapshot.serialized_state:
                try:
                    contract_state = deserialize_planning_state(
                        snapshot.serialized_state,
                        expected_owner_id=principal.user_id,
                    )
                    cp = create_checkpoint(contract_state)
                    cp_dict = cp.to_dict()
                    contract_state = PlanningJobState(
                        job_id=contract_state.job_id,
                        owner_id=contract_state.owner_id,
                        topic=contract_state.topic,
                        status=PlanningJobStatus(body.status)
                        if (body and body.status)
                        else contract_state.status,
                        current_stage=PlanningStage(body.current_stage)
                        if (body and body.current_stage)
                        else contract_state.current_stage,
                        target_concept_id=contract_state.target_concept_id,
                        target_concept_key=contract_state.target_concept_key,
                        target_concept_title=contract_state.target_concept_title,
                        progress=SafeProgressSnapshot.from_dict(body.progress)
                        if (body and body.progress)
                        else contract_state.progress,
                        events=contract_state.events,
                        checkpoint_ids=(
                            *contract_state.checkpoint_ids,
                            cp.checkpoint_id,
                        )
                        if cp.checkpoint_id not in contract_state.checkpoint_ids
                        else contract_state.checkpoint_ids,
                        stop_reason=PlanningStopReason(body.stop_reason)
                        if (body and body.stop_reason and body.stop_reason in PlanningStopReason)
                        else contract_state.stop_reason,
                        created_at_utc=contract_state.created_at_utc,
                        updated_at_utc=contract_state.updated_at_utc,
                    )
                    serialized_state = contract_state.to_json()
                except PlanningJobStateError:
                    raise HTTPException(
                        status_code=409,
                        detail=_CONFLICT_MESSAGE,
                        headers=_NO_CACHE,
                    ) from None

            updated_snapshot = state_repo.update(
                job_id=parsed_id,
                checkpoint_data=cp_dict,
                status=body.status if (body and body.status) else None,
                current_stage=body.current_stage if (body and body.current_stage) else None,
                progress=body.progress if (body and body.progress) else None,
                stop_reason=body.stop_reason if (body and body.stop_reason) else None,
                serialized_state=serialized_state,
                expected_version=body.expected_version
                if (body and body.expected_version is not None)
                else None,
            )
            session.commit()
            return _to_projection(updated_snapshot)
        except PlanningJobStateNotFoundError:
            session.rollback()
            raise HTTPException(
                status_code=404, detail=_NOT_FOUND_MESSAGE, headers=_NO_CACHE
            ) from None
        except (PlanningJobStateConflictError, PlanningJobStateError):
            session.rollback()
            raise HTTPException(
                status_code=409, detail=_CONFLICT_MESSAGE, headers=_NO_CACHE
            ) from None
        except (PlanningJobStateValidationError, PlanningJobValidationError):
            session.rollback()
            raise HTTPException(
                status_code=400,
                detail=_INVALID_REQUEST_MESSAGE,
                headers=_NO_CACHE,
            ) from None
        except HTTPException:
            session.rollback()
            raise
        except Exception:
            session.rollback()
            raise HTTPException(
                status_code=503, detail=_UNAVAILABLE_MESSAGE, headers=_NO_CACHE
            ) from None
        finally:
            session.close()

    @router.get(
        "/planning-jobs/{job_id}/events",
        response_model=PlanningJobEventPageResponse,
        openapi_extra={
            "parameters": [
                {
                    "name": "job_id",
                    "in": "path",
                    "required": True,
                    "schema": {
                        "type": "string",
                    },
                    "description": "UUID job identifier.",
                },
                {
                    "name": "limit",
                    "in": "query",
                    "required": False,
                    "schema": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 500,
                        "default": 50,
                    },
                    "description": "Maximum number of event projections to return (1 to 500).",
                },
                {
                    "name": "cursor",
                    "in": "query",
                    "required": False,
                    "schema": {
                        "type": "string",
                    },
                    "description": "Opaque pagination cursor from a previous page.",
                },
                {
                    "name": "after_sequence",
                    "in": "query",
                    "required": False,
                    "schema": {
                        "type": "integer",
                        "minimum": 0,
                    },
                    "description": "Optional lower bound sequence number filter.",
                },
                {
                    "name": "stage",
                    "in": "query",
                    "required": False,
                    "schema": {
                        "type": "string",
                        "enum": sorted(CLOSED_PLANNING_STAGES),
                    },
                    "description": "Optional exact stage filter.",
                },
                {
                    "name": "status",
                    "in": "query",
                    "required": False,
                    "schema": {
                        "type": "string",
                        "enum": sorted(CLOSED_JOB_STATUSES),
                    },
                    "description": "Optional exact status filter.",
                },
            ]
        },
    )
    def get_events_endpoint(
        job_id: str,
        request: Request,
        response: Response,
        principal: AuthPrincipalResponse = Depends(require_principal),
    ) -> PlanningJobEventPageResponse:
        raw_query = request.scope.get("query_string", b"")
        if isinstance(raw_query, (bytes, bytearray)):
            if len(raw_query) > 256:
                raise HTTPException(
                    status_code=400,
                    detail=_INVALID_REQUEST_MESSAGE,
                    headers=_NO_CACHE,
                )
        elif isinstance(raw_query, str):
            if len(raw_query.encode("latin1", "replace")) > 256:
                raise HTTPException(
                    status_code=400,
                    detail=_INVALID_REQUEST_MESSAGE,
                    headers=_NO_CACHE,
                )

        seen_keys: set[str] = set()
        raw_limit: str | None = None
        raw_cursor: str | None = None
        raw_after_sequence: str | None = None
        raw_stage: str | None = None
        raw_status: str | None = None

        for key, val in request.query_params.multi_items():
            if key not in _ALLOWED_EVENTS_QUERY_KEYS:
                raise HTTPException(
                    status_code=400,
                    detail=_INVALID_REQUEST_MESSAGE,
                    headers=_NO_CACHE,
                )
            if key in seen_keys:
                raise HTTPException(
                    status_code=400,
                    detail=_INVALID_REQUEST_MESSAGE,
                    headers=_NO_CACHE,
                )
            seen_keys.add(key)
            if key == "limit":
                raw_limit = val
            elif key == "cursor":
                raw_cursor = val
            elif key == "after_sequence":
                raw_after_sequence = val
            elif key == "stage":
                raw_stage = val
            elif key == "status":
                raw_status = val

        if "cursor" in seen_keys and "after_sequence" in seen_keys:
            raise HTTPException(
                status_code=400,
                detail=_INVALID_REQUEST_MESSAGE,
                headers=_NO_CACHE,
            )

        if raw_query and not seen_keys:
            raise HTTPException(
                status_code=400,
                detail=_INVALID_REQUEST_MESSAGE,
                headers=_NO_CACHE,
            )

        limit = 50
        if raw_limit is not None:
            if not _LIMIT_RE.fullmatch(raw_limit):
                raise HTTPException(
                    status_code=400,
                    detail=_INVALID_REQUEST_MESSAGE,
                    headers=_NO_CACHE,
                )
            limit = int(raw_limit)
            if not 1 <= limit <= 500:
                raise HTTPException(
                    status_code=400,
                    detail=_INVALID_REQUEST_MESSAGE,
                    headers=_NO_CACHE,
                )

        after_sequence: int | None = None
        if raw_cursor is not None:
            after_sequence = decode_event_cursor(raw_cursor)
        elif raw_after_sequence is not None:
            if not re.fullmatch(r"^(?:0|[1-9][0-9]{0,18})\Z", raw_after_sequence):
                raise HTTPException(
                    status_code=400,
                    detail=_INVALID_REQUEST_MESSAGE,
                    headers=_NO_CACHE,
                )
            try:
                after_sequence = int(raw_after_sequence)
                if not (0 <= after_sequence <= MAX_SEQUENCE_NUMBER):
                    raise HTTPException(
                        status_code=400,
                        detail=_INVALID_REQUEST_MESSAGE,
                        headers=_NO_CACHE,
                    )
            except HTTPException:
                raise
            except Exception:
                raise HTTPException(
                    status_code=400,
                    detail=_INVALID_REQUEST_MESSAGE,
                    headers=_NO_CACHE,
                ) from None

        stage_filter: str | None = None
        if raw_stage is not None:
            if raw_stage not in CLOSED_PLANNING_STAGES:
                raise HTTPException(
                    status_code=400,
                    detail=_INVALID_REQUEST_MESSAGE,
                    headers=_NO_CACHE,
                )
            stage_filter = raw_stage

        status_filter: str | None = None
        if raw_status is not None:
            if raw_status not in CLOSED_JOB_STATUSES:
                raise HTTPException(
                    status_code=400,
                    detail=_INVALID_REQUEST_MESSAGE,
                    headers=_NO_CACHE,
                )
            status_filter = raw_status

        parsed_job_id = _parse_job_id_param(job_id)

        # 1. Verify planning job ownership and existence
        try:
            factory = get_session_factory()
            with factory() as session:
                state_repo = PlanningJobStateRepository(
                    session, owner_id=principal.user_id
                )
                try:
                    snapshot = state_repo.get(parsed_job_id)
                except PlanningJobStateNotFoundError:
                    raise HTTPException(
                        status_code=404,
                        detail=_NOT_FOUND_MESSAGE,
                        headers=_NO_CACHE,
                    ) from None
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(
                status_code=503, detail=_UNAVAILABLE_MESSAGE, headers=_NO_CACHE
            ) from None

        # 2. Injected event source or default boundary
        app_source = getattr(request.app.state, "planning_job_event_source", None)
        active_source = app_source if app_source is not None else event_source

        raw_events: Sequence[Any] = ()
        if active_source is not None:
            try:
                sig = inspect.signature(active_source)
                kwargs: dict[str, Any] = {}
                if "job_id" in sig.parameters:
                    kwargs["job_id"] = parsed_job_id
                if "owner_id" in sig.parameters:
                    kwargs["owner_id"] = principal.user_id
                if kwargs:
                    raw_events = active_source(**kwargs)
                else:
                    raw_events = active_source(parsed_job_id)
            except HTTPException:
                raise
            except Exception:
                raise HTTPException(
                    status_code=503,
                    detail=_UNAVAILABLE_MESSAGE,
                    headers=_NO_CACHE,
                ) from None
        elif snapshot.serialized_state:
            try:
                contract_state = deserialize_planning_state(
                    snapshot.serialized_state,
                    expected_owner_id=principal.user_id,
                )
                raw_events = contract_state.events
            except Exception:
                raw_events = ()
        else:
            raw_events = ()

        try:
            if not isinstance(raw_events, (list, tuple)):
                raw_events = tuple(raw_events)

            # Replay and owner/job scope filtering
            clean_events: list[PlanningJobEvent] = []
            for item in raw_events:
                if isinstance(item, PlanningJobEvent):
                    ev_obj = item
                elif isinstance(item, Mapping):
                    ev_obj = PlanningJobEvent.from_dict(
                        item,
                        expected_owner_id=principal.user_id,
                        expected_job_id=parsed_job_id,
                    )
                else:
                    raise PlanningJobValidationError()

                if (
                    ev_obj.owner_id != principal.user_id
                    or ev_obj.job_id != parsed_job_id
                ):
                    raise PlanningJobValidationError()

                if stage_filter and ev_obj.stage != stage_filter:
                    continue
                if status_filter and ev_obj.status != status_filter:
                    continue
                clean_events.append(ev_obj)

            replayed = replay_planning_events(
                clean_events,
                expected_job_id=parsed_job_id,
                expected_owner_id=principal.user_id,
                after_sequence=after_sequence,
            )
        except (PlanningJobValidationError, PlanningJobSecurityError):
            raise HTTPException(
                status_code=503, detail=_UNAVAILABLE_MESSAGE, headers=_NO_CACHE
            ) from None
        except Exception:
            raise HTTPException(
                status_code=503, detail=_UNAVAILABLE_MESSAGE, headers=_NO_CACHE
            ) from None

        if limit < len(replayed):
            page_events = replayed[:limit]
            last_ev = page_events[-1]
            if last_ev.event_kind in (
                PlanningJobEventKind.COMPLETED,
                PlanningJobEventKind.FAILED,
                PlanningJobEventKind.CANCELLED,
            ):
                next_cursor = None
            else:
                next_cursor = encode_event_cursor(last_ev.sequence_number)
        else:
            page_events = replayed
            next_cursor = None

        try:
            items = tuple(_to_event_projection(e) for e in page_events)
        except (PlanningJobSecurityError, PlanningJobValidationError):
            raise HTTPException(
                status_code=503, detail=_UNAVAILABLE_MESSAGE, headers=_NO_CACHE
            ) from None

        return PlanningJobEventPageResponse(items=items, next_cursor=next_cursor)

    return router


__all__ = [
    "CancelPlanningJobRequest",
    "CheckpointPlanningJobRequest",
    "CreatePlanningJobRequest",
    "PausePlanningJobRequest",
    "PlanningJobErrorDetail",
    "PlanningJobErrorResponse",
    "PlanningJobEventDTO",
    "PlanningJobEventPageResponse",
    "PlanningJobEventResponse",
    "PlanningJobEventsPageResponse",
    "PlanningJobEventsResponse",
    "PlanningJobPageResponse",
    "PlanningJobResponse",
    "PlanningJobRoute",
    "PlanningJobsResponse",
    "ResumePlanningJobRequest",
    "SafeEventPayloadResponse",
    "SafeProbeResponse",
    "SafeProgressResponse",
    "create_planning_job_router",
    "decode_event_cursor",
    "encode_event_cursor",
]
