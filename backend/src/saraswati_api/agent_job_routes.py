"""Versioned control-plane router for Saraswati learning agent jobs."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from datetime import datetime
import re
from typing import Any, Final, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, StrictInt
from sqlalchemy.orm import Session, sessionmaker
from starlette.responses import JSONResponse

from saraswati_api.auth.schemas import AuthPrincipalResponse
from saraswati_api.graph_cursors import GraphCursorError, decode_graph_cursor, encode_graph_cursor
from saraswati_db.agent_job_repository import (
    AgentJobNotFoundError,
    AgentJobRepository,
    AgentJobSnapshot,
    AgentJobStateError,
    AgentJobValidationError,
)

_INVALID_REQUEST_MESSAGE: Final[str] = "Invalid agent-job request"
_AUTH_REQUIRED_MESSAGE: Final[str] = "Authentication required"
_AUTH_UNAVAILABLE_MESSAGE: Final[str] = "Authentication unavailable"
_NOT_FOUND_MESSAGE: Final[str] = "Agent job not found"
_CONFLICT_MESSAGE: Final[str] = "Agent job conflict"
_UNAVAILABLE_MESSAGE: Final[str] = "Agent jobs unavailable"
_CONFIG_ERROR_MESSAGE: Final[str] = "Invalid agent job router configuration"

_NO_CACHE: Final[dict[str, str]] = {
    "Cache-Control": "no-store",
    "Pragma": "no-cache",
}

_LIMIT_RE: Final[re.Pattern[str]] = re.compile(r"^[1-9][0-9]{0,2}\Z", re.ASCII)

AgentJobRole = Literal["planner", "prober", "teacher", "assessor"]
AgentJobStatusLiteral = Literal["queued", "running", "completed", "failed", "cancelled"]

VALID_ROLES: Final[frozenset[str]] = frozenset(
    {"planner", "prober", "teacher", "assessor"}
)
VALID_STATUSES: Final[frozenset[str]] = frozenset(
    {"queued", "running", "completed", "failed", "cancelled"}
)

_ALLOWED_LIST_QUERY_KEYS: Final[frozenset[str]] = frozenset(
    {"limit", "cursor", "after_id", "status", "role"}
)

AgentJobErrorDetail = Literal[
    "Invalid agent-job request",
    "Authentication required",
    "Authentication unavailable",
    "Agent job not found",
    "Agent job conflict",
    "Agent jobs unavailable",
]


class AgentJobErrorResponse(BaseModel):
    """Structured error response for agent job endpoints."""

    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    detail: AgentJobErrorDetail


class CreateAgentJobRequest(BaseModel):
    """Strict request payload for creating an agent job."""

    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    role: AgentJobRole
    max_turns: StrictInt = Field(..., ge=1, le=10000)
    max_requested_output_tokens: StrictInt = Field(..., ge=1, le=10000000)


class AgentJobResponse(BaseModel):
    """Strict projection of an agent job record."""

    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    id: UUID
    role: AgentJobRole
    status: AgentJobStatusLiteral
    max_turns: int
    max_requested_output_tokens: int
    turns_reserved: int
    requested_output_tokens_reserved: int
    remaining_turns: int
    remaining_requested_output_tokens: int
    cancel_requested: bool
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    error_code: str | None = None


class AgentJobPageResponse(BaseModel):
    """Paginated collection of agent job projections."""

    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    items: tuple[AgentJobResponse, ...]
    next_cursor: str | None


def _to_projection(snapshot: AgentJobSnapshot) -> AgentJobResponse:
    """Project a repository snapshot into a strict public response model."""
    return AgentJobResponse(
        id=snapshot.id,
        role=snapshot.role,  # type: ignore[arg-type]
        status=snapshot.status,  # type: ignore[arg-type]
        max_turns=snapshot.max_turns,
        max_requested_output_tokens=snapshot.max_requested_output_tokens,
        turns_reserved=snapshot.turns_reserved,
        requested_output_tokens_reserved=snapshot.requested_output_tokens_reserved,
        remaining_turns=snapshot.remaining_turns,
        remaining_requested_output_tokens=snapshot.remaining_requested_output_tokens,
        cancel_requested=snapshot.cancel_requested,
        created_at=snapshot.created_at,
        updated_at=snapshot.updated_at,
        started_at=snapshot.started_at,
        finished_at=snapshot.finished_at,
        error_code=snapshot.error_code,
    )


class AgentJobRoute(APIRoute):
    """Route handler wrapping endpoints with strict error sanitation and headers."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        original_handler = super().get_route_handler()

        async def custom_handler(request: Request) -> Response:
            try:
                response: Response = await original_handler(request)
                for header, value in _NO_CACHE.items():
                    response.headers[header] = value
                return response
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
                    detail = _INVALID_REQUEST_MESSAGE if exc.status_code == 400 else _UNAVAILABLE_MESSAGE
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
    400: {"model": AgentJobErrorResponse},
    401: {"model": AgentJobErrorResponse},
    404: {"model": AgentJobErrorResponse},
    409: {"model": AgentJobErrorResponse},
    503: {"model": AgentJobErrorResponse},
    "default": {"model": AgentJobErrorResponse},
}


def _parse_job_id_param(raw_id: str) -> UUID:
    """Validate 36-character hyphenated UUID job_id path parameter."""
    if not isinstance(raw_id, str) or len(raw_id) != 36:
        raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)
    try:
        parsed = UUID(raw_id)
    except Exception:
        raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE) from None
    if str(parsed) != raw_id.lower():
        raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)
    return parsed


def create_agent_job_router(
    *,
    require_principal: Callable[[Request], AuthPrincipalResponse],
    get_session_factory: Callable[[], sessionmaker[Session]],
) -> APIRouter:
    """Create agent job control plane router."""
    if not callable(require_principal) or not callable(get_session_factory):
        raise ValueError(_CONFIG_ERROR_MESSAGE) from None

    router = APIRouter(
        prefix="/api/v1",
        tags=["agent-jobs"],
        route_class=AgentJobRoute,
        responses=_ERROR_RESPONSES,
    )

    @router.post(
        "/agent-jobs",
        status_code=201,
        response_model=AgentJobResponse,
    )
    def create_agent_job(
        body: CreateAgentJobRequest,
        request: Request,
        response: Response,
        principal: AuthPrincipalResponse = Depends(require_principal),
    ) -> AgentJobResponse:
        raw_query = request.scope.get("query_string", b"")
        if raw_query or len(request.query_params) > 0:
            raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)

        factory = get_session_factory()
        session = factory()
        try:
            repo = AgentJobRepository(session, owner_id=principal.user_id)
            snapshot = repo.create(
                role=body.role,
                max_turns=body.max_turns,
                max_requested_output_tokens=body.max_requested_output_tokens,
            )
            session.commit()
            return _to_projection(snapshot)
        except AgentJobValidationError:
            session.rollback()
            raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE) from None
        except HTTPException:
            session.rollback()
            raise
        except Exception:
            session.rollback()
            raise HTTPException(status_code=503, detail=_UNAVAILABLE_MESSAGE, headers=_NO_CACHE) from None
        finally:
            session.close()

    @router.get(
        "/agent-jobs",
        response_model=AgentJobPageResponse,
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
                    "description": "Maximum number of agent job projections to return (1 to 500).",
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
                        "enum": sorted(VALID_STATUSES),
                    },
                    "description": "Optional exact status filter.",
                },
                {
                    "name": "role",
                    "in": "query",
                    "required": False,
                    "schema": {
                        "type": "string",
                        "enum": sorted(VALID_ROLES),
                    },
                    "description": "Optional exact role filter.",
                },
            ]
        },
    )
    def list_agent_jobs(
        request: Request,
        response: Response,
        principal: AuthPrincipalResponse = Depends(require_principal),
    ) -> AgentJobPageResponse:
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
        raw_status: str | None = None
        raw_role: str | None = None

        for key, val in request.query_params.multi_items():
            if key not in _ALLOWED_LIST_QUERY_KEYS:
                raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)
            if key in seen_keys:
                raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)
            seen_keys.add(key)
            if key == "limit":
                raw_limit = val
            elif key in ("cursor", "after_id"):
                raw_cursor = val
            elif key == "status":
                raw_status = val
            elif key == "role":
                raw_role = val

        if "cursor" in seen_keys and "after_id" in seen_keys:
            raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)

        if raw_query and not seen_keys:
            raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)

        limit = 50
        if raw_limit is not None:
            if not _LIMIT_RE.fullmatch(raw_limit):
                raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)
            limit = int(raw_limit)
            if not 1 <= limit <= 500:
                raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)

        status_filter: str | None = None
        if raw_status is not None:
            if raw_status not in VALID_STATUSES:
                raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)
            status_filter = raw_status

        role_filter: str | None = None
        if raw_role is not None:
            if raw_role not in VALID_ROLES:
                raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)
            role_filter = raw_role

        after_id: UUID | None = None
        if raw_cursor is not None:
            if not raw_cursor:
                raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)
            if raw_cursor.startswith("v1."):
                try:
                    after_id = decode_graph_cursor(raw_cursor)
                except GraphCursorError:
                    raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE) from None
            else:
                try:
                    after_id = UUID(raw_cursor)
                except Exception:
                    raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE) from None

        try:
            factory = get_session_factory()
            with factory() as session:
                repo = AgentJobRepository(session, owner_id=principal.user_id)
                if limit < 500:
                    fetch_limit = limit + 1
                    snapshots = repo.list(
                        status=status_filter,
                        role=role_filter,
                        limit=fetch_limit,
                        after_id=after_id,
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
                        role=role_filter,
                        limit=limit,
                        after_id=after_id,
                    )
                    items_snaps = snapshots
                    if len(snapshots) == 500:
                        more = repo.list(
                            status=status_filter,
                            role=role_filter,
                            limit=1,
                            after_id=snapshots[-1].id,
                        )
                        next_cursor = encode_graph_cursor(snapshots[-1].id) if more else None
                    else:
                        next_cursor = None

                items = tuple(_to_projection(s) for s in items_snaps)
                return AgentJobPageResponse(items=items, next_cursor=next_cursor)
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(status_code=503, detail=_UNAVAILABLE_MESSAGE, headers=_NO_CACHE) from None

    @router.get(
        "/agent-jobs/{job_id}",
        response_model=AgentJobResponse,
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
    def get_agent_job(
        job_id: str,
        request: Request,
        response: Response,
        principal: AuthPrincipalResponse = Depends(require_principal),
    ) -> AgentJobResponse:
        raw_query = request.scope.get("query_string", b"")
        if raw_query or len(request.query_params) > 0:
            raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)

        parsed_id = _parse_job_id_param(job_id)

        try:
            factory = get_session_factory()
            with factory() as session:
                repo = AgentJobRepository(session, owner_id=principal.user_id)
                try:
                    snapshot = repo.get(parsed_id)
                except AgentJobNotFoundError:
                    raise HTTPException(status_code=404, detail=_NOT_FOUND_MESSAGE, headers=_NO_CACHE) from None
                return _to_projection(snapshot)
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(status_code=503, detail=_UNAVAILABLE_MESSAGE, headers=_NO_CACHE) from None

    @router.post(
        "/agent-jobs/{job_id}/cancel",
        response_model=AgentJobResponse,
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
    def cancel_agent_job(
        job_id: str,
        request: Request,
        response: Response,
        principal: AuthPrincipalResponse = Depends(require_principal),
    ) -> AgentJobResponse:
        raw_query = request.scope.get("query_string", b"")
        if raw_query or len(request.query_params) > 0:
            raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)

        parsed_id = _parse_job_id_param(job_id)

        factory = get_session_factory()
        session = factory()
        try:
            repo = AgentJobRepository(session, owner_id=principal.user_id)
            snapshot = repo.cancel(parsed_id)
            session.commit()
            return _to_projection(snapshot)
        except AgentJobNotFoundError:
            session.rollback()
            raise HTTPException(status_code=404, detail=_NOT_FOUND_MESSAGE, headers=_NO_CACHE) from None
        except AgentJobStateError:
            session.rollback()
            raise HTTPException(status_code=409, detail=_CONFLICT_MESSAGE, headers=_NO_CACHE) from None
        except AgentJobValidationError:
            session.rollback()
            raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE) from None
        except HTTPException:
            session.rollback()
            raise
        except Exception:
            session.rollback()
            raise HTTPException(status_code=503, detail=_UNAVAILABLE_MESSAGE, headers=_NO_CACHE) from None
        finally:
            session.close()

    return router


__all__ = [
    "AgentJobErrorResponse",
    "AgentJobPageResponse",
    "AgentJobResponse",
    "CreateAgentJobRequest",
    "create_agent_job_router",
]
