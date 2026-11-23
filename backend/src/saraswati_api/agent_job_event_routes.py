"""Versioned control-plane router for Saraswati agent job events."""

from __future__ import annotations

import base64
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
import inspect
import re
from typing import Any, Final, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, StrictInt
from sqlalchemy.orm import Session, sessionmaker

from saraswati_api.agent_job_routes import (
    _CONFIG_ERROR_MESSAGE,
    _ERROR_RESPONSES,
    _INVALID_REQUEST_MESSAGE,
    _NO_CACHE,
    _NOT_FOUND_MESSAGE,
    _UNAVAILABLE_MESSAGE,
    AgentJobErrorResponse,
    AgentJobRole,
    AgentJobRoute,
    _parse_job_id_param,
)
from saraswati_api.ai.agent_telemetry import (
    MAX_AGENT_COUNT,
    MAX_SEQUENCE,
    TERMINAL_KINDS,
    AgentJobEvent,
    AgentTelemetryValidationError,
    normalize_agent_job_event,
    replay_events,
)
from saraswati_api.auth.schemas import AuthPrincipalResponse
from saraswati_db.agent_job_repository import (
    AgentJobNotFoundError,
    AgentJobRepository,
)

__all__ = [
    "AgentJobErrorResponse",
    "AgentJobEventDTO",
    "AgentJobEventPageResponse",
    "AgentJobEventResponse",
    "AgentJobEventsPageResponse",
    "AgentJobEventsResponse",
    "AgentJobEventRoute",
    "AgentJobEventSource",
    "AgentTelemetryDTO",
    "AgentTelemetryResponse",
    "create_agent_job_event_router",
    "decode_event_cursor",
    "encode_event_cursor",
]

# Alias AgentJobEventRoute to AgentJobRoute
AgentJobEventRoute = AgentJobRoute

_LIMIT_RE: Final[re.Pattern[str]] = re.compile(r"^[1-9][0-9]{0,2}\Z", re.ASCII)
_CURSOR_PREFIX: Final[str] = "c1."
_CURSOR_PREFIX_LEN: Final[int] = 3

AgentJobEventKindLiteral = Literal[
    "queued", "running", "progress", "completed", "failed", "cancelled"
]
AgentJobStatusLiteral = Literal[
    "queued", "running", "completed", "failed", "cancelled"
]
AgentJobEventSource = Callable[..., Sequence[AgentJobEvent]]


class AgentTelemetryResponse(BaseModel):
    """Strict projection of per-agent telemetry counters and bounds."""

    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    context_tokens: int | None = None
    context_limit: int | None = None
    agent_count: int | None = None
    error_code: str | None = None


class AgentJobEventResponse(BaseModel):
    """Strict projection of an agent job event record."""

    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    sequence: StrictInt
    job_id: UUID
    role: AgentJobRole
    kind: AgentJobEventKindLiteral
    status: AgentJobStatusLiteral
    timestamp: datetime
    observed_at: datetime
    telemetry: AgentTelemetryResponse | None = None
    error_code: str | None = None


class AgentJobEventPageResponse(BaseModel):
    """Paginated collection of agent job event projections."""

    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    items: tuple[AgentJobEventResponse, ...]
    next_cursor: str | None

    @property
    def events(self) -> tuple[AgentJobEventResponse, ...]:
        return self.items


AgentJobEventsPageResponse = AgentJobEventPageResponse
AgentJobEventsResponse = AgentJobEventPageResponse
AgentJobEventDTO = AgentJobEventResponse
AgentTelemetryDTO = AgentTelemetryResponse


def encode_event_cursor(sequence: int) -> str:
    """Encode an ascending event sequence number into an opaque cursor."""
    if type(sequence) is not int or isinstance(sequence, bool) or not (0 <= sequence <= MAX_SEQUENCE):
        raise ValueError("Invalid sequence")
    raw_bytes = sequence.to_bytes(8, byteorder="big", signed=False)
    encoded = base64.urlsafe_b64encode(raw_bytes).decode("ascii").rstrip("=")
    return f"{_CURSOR_PREFIX}{encoded}"


def decode_event_cursor(cursor: str) -> int:
    """Decode an event cursor or sequence string into an ascending sequence number."""
    if not isinstance(cursor, str) or not cursor or len(cursor) > 64:
        raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)

    if cursor.startswith(_CURSOR_PREFIX):
        encoded = cursor[_CURSOR_PREFIX_LEN:]
        padding = (4 - len(encoded) % 4) % 4
        try:
            raw_bytes = base64.urlsafe_b64decode(encoded + "=" * padding)
            if len(raw_bytes) != 8:
                raise ValueError
            seq = int.from_bytes(raw_bytes, byteorder="big", signed=False)
            if not (0 <= seq <= MAX_SEQUENCE):
                raise ValueError
            if encode_event_cursor(seq) != cursor:
                raise ValueError
            return seq
        except Exception:
            raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE) from None

    if re.fullmatch(r"^[0-9]{1,19}\Z", cursor):
        try:
            seq = int(cursor)
            if 0 <= seq <= MAX_SEQUENCE:
                return seq
        except Exception:
            pass
    raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)


def _parse_after_sequence(raw: str) -> int:
    if not isinstance(raw, str) or not re.fullmatch(r"^[0-9]{1,19}\Z", raw):
        raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)
    try:
        val = int(raw)
        if not (0 <= val <= MAX_SEQUENCE):
            raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)
        return val
    except Exception:
        raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE) from None


def _parse_bool_query(raw: str | None) -> bool | None:
    if raw is None:
        return None
    if raw.lower() in ("true", "1"):
        return True
    if raw.lower() in ("false", "0"):
        return False
    raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)


def _call_event_source(
    source: Any,
    *,
    job_id: UUID,
    owner_id: UUID,
) -> Sequence[Any]:
    if callable(source):
        try:
            sig = inspect.signature(source)
            params = list(sig.parameters.values())
            has_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params)
            has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params)
            pos_count = sum(
                1 for p in params
                if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
            )
            if pos_count >= 2 or has_varargs or has_varkw:
                return source(job_id, owner_id)
            elif pos_count == 1:
                return source(job_id)
            else:
                return source()
        except TypeError:
            try:
                return source(job_id, owner_id)
            except TypeError:
                return source(job_id)
    if isinstance(source, Mapping):
        return source.get(job_id, ())
    if isinstance(source, Sequence):
        return source
    return ()


def _to_event_projection(event: AgentJobEvent) -> AgentJobEventResponse:
    telemetry_dto: AgentTelemetryResponse | None = None
    if event.telemetry is not None:
        telemetry_dto = AgentTelemetryResponse(
            input_tokens=event.telemetry.input_tokens,
            output_tokens=event.telemetry.output_tokens,
            total_tokens=event.telemetry.total_tokens,
            context_tokens=event.telemetry.context_tokens,
            context_limit=event.telemetry.context_limit,
            agent_count=event.telemetry.agent_count,
            error_code=event.telemetry.error_code,
        )
    return AgentJobEventResponse(
        sequence=event.sequence,
        job_id=event.job_id,
        role=event.role,  # type: ignore[arg-type]
        kind=event.kind.value if hasattr(event.kind, "value") else str(event.kind),  # type: ignore[arg-type]
        status=event.status.value if hasattr(event.status, "value") else str(event.status),  # type: ignore[arg-type]
        timestamp=event.observed_at,
        observed_at=event.observed_at,
        telemetry=telemetry_dto,
        error_code=event.error_code,
    )


_ALLOWED_QUERY_KEYS: Final[frozenset[str]] = frozenset(
    {"limit", "cursor", "after_sequence", "terminal", "replay"}
)


def create_agent_job_event_router(
    *,
    require_principal: Callable[[Request], AuthPrincipalResponse],
    get_session_factory: Callable[[], sessionmaker[Session]],
    event_source: AgentJobEventSource | None = None,
) -> APIRouter:
    """Create router for owner-scoped agent job event polling and replay."""
    if not callable(require_principal) or not callable(get_session_factory):
        raise ValueError(_CONFIG_ERROR_MESSAGE) from None

    router = APIRouter(
        prefix="/api/v1",
        tags=["agent-jobs"],
        route_class=AgentJobRoute,
        responses=_ERROR_RESPONSES,
    )

    @router.get(
        "/agent-jobs/{job_id}/events",
        response_model=AgentJobEventPageResponse,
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
                    "name": "terminal",
                    "in": "query",
                    "required": False,
                    "schema": {
                        "type": "boolean",
                    },
                    "description": "Optional terminal event filter.",
                },
                {
                    "name": "replay",
                    "in": "query",
                    "required": False,
                    "schema": {
                        "type": "boolean",
                    },
                    "description": "Optional replay mode flag.",
                },
            ]
        },
    )
    def get_agent_job_events(
        job_id: str,
        request: Request,
        response: Response,
        principal: AuthPrincipalResponse = Depends(require_principal),
    ) -> AgentJobEventPageResponse:
        raw_query = request.scope.get("query_string", b"")
        if isinstance(raw_query, (bytes, bytearray)):
            if len(raw_query) > 256:
                raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)
        elif isinstance(raw_query, str):
            if len(raw_query.encode("latin1", "replace")) > 256:
                raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)

        seen_keys: set[str] = set()
        raw_limit: str | None = None
        raw_cursor: str | None = None
        raw_after_sequence: str | None = None
        raw_terminal: str | None = None
        raw_replay: str | None = None

        for key, val in request.query_params.multi_items():
            if key not in _ALLOWED_QUERY_KEYS:
                raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)
            if key in seen_keys:
                raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)
            seen_keys.add(key)
            if key == "limit":
                raw_limit = val
            elif key == "cursor":
                raw_cursor = val
            elif key == "after_sequence":
                raw_after_sequence = val
            elif key == "terminal":
                raw_terminal = val
            elif key == "replay":
                raw_replay = val

        if raw_query and not seen_keys:
            raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)

        if "cursor" in seen_keys and "after_sequence" in seen_keys:
            raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)

        limit = 50
        if raw_limit is not None:
            if not _LIMIT_RE.fullmatch(raw_limit):
                raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)
            limit = int(raw_limit)
            if not 1 <= limit <= 500:
                raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)

        after_sequence: int | None = None
        if raw_cursor is not None:
            after_sequence = decode_event_cursor(raw_cursor)
        elif raw_after_sequence is not None:
            after_sequence = _parse_after_sequence(raw_after_sequence)

        terminal_filter = _parse_bool_query(raw_terminal)
        replay_mode = _parse_bool_query(raw_replay)

        parsed_job_id = _parse_job_id_param(job_id)

        try:
            factory = get_session_factory()
            with factory() as session:
                repo = AgentJobRepository(session, owner_id=principal.user_id)
                try:
                    snapshot = repo.get(parsed_job_id)
                except AgentJobNotFoundError:
                    raise HTTPException(status_code=404, detail=_NOT_FOUND_MESSAGE, headers=_NO_CACHE) from None
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(status_code=503, detail=_UNAVAILABLE_MESSAGE, headers=_NO_CACHE) from None

        app_source = getattr(request.app.state, "agent_job_event_source", None)
        active_source = app_source if app_source is not None else event_source

        if active_source is None:
            raw_events: Sequence[Any] = ()
        else:
            try:
                raw_events = _call_event_source(
                    active_source,
                    job_id=parsed_job_id,
                    owner_id=principal.user_id,
                )
            except AgentTelemetryValidationError:
                raise HTTPException(status_code=503, detail=_UNAVAILABLE_MESSAGE, headers=_NO_CACHE) from None
            except HTTPException:
                raise
            except Exception:
                raise HTTPException(status_code=503, detail=_UNAVAILABLE_MESSAGE, headers=_NO_CACHE) from None

        try:
            if not isinstance(raw_events, (list, tuple)):
                raw_events = tuple(raw_events)
            if len(raw_events) > MAX_AGENT_COUNT:
                raise AgentTelemetryValidationError()
            normalized_events = tuple(normalize_agent_job_event(e) for e in raw_events)
        except AgentTelemetryValidationError:
            raise HTTPException(status_code=503, detail=_UNAVAILABLE_MESSAGE, headers=_NO_CACHE) from None
        except Exception:
            raise HTTPException(status_code=503, detail=_UNAVAILABLE_MESSAGE, headers=_NO_CACHE) from None

        try:
            replayed = replay_events(
                normalized_events,
                after_sequence=after_sequence,
                expected_job_id=parsed_job_id,
                allow_gaps=False,
            )
        except AgentTelemetryValidationError:
            raise HTTPException(status_code=503, detail=_UNAVAILABLE_MESSAGE, headers=_NO_CACHE) from None

        if terminal_filter:
            replayed = tuple(e for e in replayed if e.kind in TERMINAL_KINDS)

        if limit < len(replayed):
            page_events = replayed[:limit]
            if page_events and page_events[-1].kind in TERMINAL_KINDS:
                next_cursor = None
            else:
                next_cursor = encode_event_cursor(page_events[-1].sequence)
        else:
            page_events = replayed
            next_cursor = None

        items = tuple(_to_event_projection(e) for e in page_events)
        return AgentJobEventPageResponse(items=items, next_cursor=next_cursor)

    return router
