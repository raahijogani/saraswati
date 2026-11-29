"""Versioned owner-scoped router for artifact metadata reads."""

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
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session, sessionmaker
from starlette.responses import JSONResponse

from saraswati_api.auth.schemas import AuthPrincipalResponse
from saraswati_api.graph_cursors import (
    GraphCursorError,
    decode_graph_cursor,
    encode_graph_cursor,
)
from saraswati_db.artifact_repository import (
    DEFAULT_LIST_LIMIT,
    MAX_LIST_LIMIT,
    VALID_ARTIFACT_KINDS,
    VALID_MEDIA_TYPES,
    VALID_SOURCE_TYPES,
    ArtifactNotFoundError,
    ArtifactRepository,
    ArtifactSnapshot,
)

_INVALID_REQUEST_MESSAGE: Final[str] = "Invalid artifact request"
_AUTH_REQUIRED_MESSAGE: Final[str] = "Authentication required"
_AUTH_UNAVAILABLE_MESSAGE: Final[str] = "Authentication unavailable"
_NOT_FOUND_MESSAGE: Final[str] = "Artifact not found"
_UNAVAILABLE_MESSAGE: Final[str] = "Artifact unavailable"
_NO_CACHE: Final[dict[str, str]] = {
    "Cache-Control": "no-store",
    "Pragma": "no-cache",
}
_LIMIT_RE: Final[re.Pattern[str]] = re.compile(r"^[1-9][0-9]{0,2}\Z", re.ASCII)
_QUERY_KEYS: Final[frozenset[str]] = frozenset(
    {
        "limit",
        "cursor",
        "after_id",
        "artifact_id",
        "concept_id",
        "session_id",
        "lesson_plan_id",
        "kind",
        "media_type",
        "source_type",
    }
)

ARTIFACT_ERROR_DETAIL = Literal[
    "Invalid artifact request",
    "Authentication required",
    "Authentication unavailable",
    "Artifact not found",
    "Artifact unavailable",
]

__all__ = [
    "ARTIFACT_ERROR_DETAIL",
    "ArtifactErrorResponse",
    "ArtifactMetadataResponse",
    "ArtifactPageResponse",
    "ArtifactRoute",
    "create_artifact_router",
]


class ArtifactErrorResponse(BaseModel):
    """Structured error response for artifact endpoints."""

    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    detail: ARTIFACT_ERROR_DETAIL


class ArtifactMetadataResponse(BaseModel):
    """Safe public projection of one artifact version."""

    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    id: UUID
    artifact_id: UUID
    version: int
    kind: str
    media_type: str
    byte_size: int
    source_type: str
    concept_id: UUID | None
    session_id: UUID | None
    lesson_plan_id: UUID | None
    created_at: datetime
    updated_at: datetime


class ArtifactPageResponse(BaseModel):
    """Paginated collection of artifact metadata projections."""

    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    items: tuple[ArtifactMetadataResponse, ...]
    next_cursor: str | None = None


def _to_projection(snapshot: ArtifactSnapshot) -> ArtifactMetadataResponse:
    return ArtifactMetadataResponse(
        id=snapshot.id,
        artifact_id=snapshot.artifact_id,
        version=snapshot.version,
        kind=snapshot.artifact_kind,
        media_type=snapshot.media_type,
        byte_size=snapshot.byte_size,
        source_type=snapshot.source_type,
        concept_id=snapshot.concept_id,
        session_id=snapshot.session_id,
        lesson_plan_id=snapshot.lesson_plan_id,
        created_at=snapshot.created_at,
        updated_at=snapshot.updated_at,
    )


def _bad_request() -> HTTPException:
    return HTTPException(
        status_code=400,
        detail=_INVALID_REQUEST_MESSAGE,
        headers=_NO_CACHE,
    )


def _parse_canonical_uuid(value: str) -> UUID:
    if not isinstance(value, str) or len(value) != 36:
        raise _bad_request()
    try:
        parsed = UUID(value)
    except (ValueError, AttributeError):
        raise _bad_request() from None
    if str(parsed) != value:
        raise _bad_request()
    return parsed


def _parse_list_query(request: Request) -> tuple[int, UUID | None, dict[str, Any]]:
    raw_query = request.scope.get("query_string", b"")
    if isinstance(raw_query, (bytes, bytearray)):
        query_size = len(raw_query)
    elif isinstance(raw_query, str):
        query_size = len(raw_query.encode("latin1", "replace"))
    else:
        raise _bad_request()
    if query_size > 256:
        raise _bad_request()

    values: dict[str, str] = {}
    for key, value in request.query_params.multi_items():
        if key not in _QUERY_KEYS or key in values:
            raise _bad_request()
        values[key] = value
    if "cursor" in values and "after_id" in values:
        raise _bad_request()
    if raw_query and not values:
        raise _bad_request()

    limit = DEFAULT_LIST_LIMIT
    raw_limit = values.get("limit")
    if raw_limit is not None:
        if not _LIMIT_RE.fullmatch(raw_limit):
            raise _bad_request()
        limit = int(raw_limit)
        if not 1 <= limit <= MAX_LIST_LIMIT:
            raise _bad_request()

    after_id: UUID | None = None
    raw_cursor = values.get("cursor")
    if raw_cursor is not None:
        try:
            after_id = (
                decode_graph_cursor(raw_cursor)
                if raw_cursor.startswith("v1.")
                else _parse_canonical_uuid(raw_cursor)
            )
        except GraphCursorError:
            raise _bad_request() from None
    elif "after_id" in values:
        after_id = _parse_canonical_uuid(values["after_id"])

    filters: dict[str, Any] = {}
    for key in ("artifact_id", "concept_id", "session_id", "lesson_plan_id"):
        if key in values:
            filters[key] = _parse_canonical_uuid(values[key])

    kind = values.get("kind")
    if kind is not None:
        if kind not in VALID_ARTIFACT_KINDS:
            raise _bad_request()
        filters["kind"] = kind

    media_type = values.get("media_type")
    if media_type is not None:
        if media_type not in VALID_MEDIA_TYPES:
            raise _bad_request()
        filters["media_type"] = media_type

    source_type = values.get("source_type")
    if source_type is not None:
        if source_type not in VALID_SOURCE_TYPES:
            raise _bad_request()
        filters["source_type"] = source_type

    return limit, after_id, filters


class ArtifactRoute(APIRoute):
    """Apply constant errors and cache policy to every artifact response."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        original_handler = super().get_route_handler()

        async def custom_handler(request: Request) -> Response:
            try:
                response = await original_handler(request)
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
                status_code = exc.status_code
                if status_code not in (400, 401, 404, 503):
                    status_code = 503
                detail = exc.detail
                if detail not in (
                    _INVALID_REQUEST_MESSAGE,
                    _AUTH_REQUIRED_MESSAGE,
                    _AUTH_UNAVAILABLE_MESSAGE,
                    _NOT_FOUND_MESSAGE,
                    _UNAVAILABLE_MESSAGE,
                ):
                    detail = _INVALID_REQUEST_MESSAGE if status_code == 400 else _UNAVAILABLE_MESSAGE
                headers = dict(_NO_CACHE)
                if exc.headers:
                    headers.update(exc.headers)
                return JSONResponse(
                    status_code=status_code,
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
    400: {"model": ArtifactErrorResponse},
    401: {"model": ArtifactErrorResponse},
    404: {"model": ArtifactErrorResponse},
    503: {"model": ArtifactErrorResponse},
    "default": {"model": ArtifactErrorResponse},
}


def create_artifact_router(
    *,
    require_principal: Callable[[Request], AuthPrincipalResponse],
    get_session_factory: Callable[[], sessionmaker[Session]],
) -> APIRouter:
    """Create authenticated metadata-only artifact routes."""
    if not callable(require_principal) or not callable(get_session_factory):
        raise ValueError("Invalid artifact router configuration") from None

    router = APIRouter(
        prefix="/api/v1/artifacts",
        tags=["artifacts"],
        route_class=ArtifactRoute,
        responses=_ERROR_RESPONSES,
    )

    @router.get(
        "",
        response_model=ArtifactPageResponse,
        openapi_extra={
            "parameters": [
                {
                    "name": "limit",
                    "in": "query",
                    "required": False,
                    "schema": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": MAX_LIST_LIMIT,
                        "default": DEFAULT_LIST_LIMIT,
                    },
                    "description": "Maximum number of artifact metadata rows to return.",
                },
                *[
                    {
                        "name": name,
                        "in": "query",
                        "required": False,
                        "schema": {"type": "string"},
                        "description": description,
                    }
                    for name, description in (
                        ("cursor", "Opaque keyset cursor from a previous page."),
                        ("after_id", "Canonical row UUID keyset boundary."),
                        ("artifact_id", "Filter by artifact series UUID."),
                        ("concept_id", "Filter by associated concept UUID."),
                        ("session_id", "Filter by associated session UUID."),
                        ("lesson_plan_id", "Filter by associated lesson-plan UUID."),
                        ("kind", "Filter by artifact kind."),
                        ("media_type", "Filter by media type."),
                        ("source_type", "Filter by source type."),
                    )
                ],
            ]
        },
    )
    def list_artifacts(
        request: Request,
        principal: AuthPrincipalResponse = Depends(require_principal),
    ) -> ArtifactPageResponse:
        limit, after_id, filters = _parse_list_query(request)
        try:
            with get_session_factory()() as session:
                repository = ArtifactRepository(session, owner_id=principal.user_id)
                query = dict(filters)
                if limit < MAX_LIST_LIMIT:
                    snapshots = repository.list(
                        limit=limit + 1,
                        after_id=after_id,
                        **query,
                    )
                    has_more = len(snapshots) > limit
                    page = snapshots[:limit]
                else:
                    page = repository.list(
                        limit=limit,
                        after_id=after_id,
                        **query,
                    )
                    has_more = bool(
                        page
                        and repository.list(
                            limit=1,
                            after_id=page[-1].id,
                            **query,
                        )
                    )
                next_cursor = encode_graph_cursor(page[-1].id) if page and has_more else None
                return ArtifactPageResponse(
                    items=tuple(_to_projection(snapshot) for snapshot in page),
                    next_cursor=next_cursor,
                )
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(
                status_code=503,
                detail=_UNAVAILABLE_MESSAGE,
                headers=_NO_CACHE,
            ) from None

    @router.get(
        "/{row_id}",
        response_model=ArtifactMetadataResponse,
        openapi_extra={
            "parameters": [
                {
                    "name": "row_id",
                    "in": "path",
                    "required": True,
                    "schema": {"type": "string"},
                    "description": "Canonical lowercase UUID of an exact artifact version row.",
                }
            ]
        },
    )
    def get_artifact(
        row_id: str,
        request: Request,
        principal: AuthPrincipalResponse = Depends(require_principal),
    ) -> ArtifactMetadataResponse:
        if request.scope.get("query_string", b"") or request.query_params:
            raise _bad_request()
        parsed_id = _parse_canonical_uuid(row_id)
        try:
            with get_session_factory()() as session:
                repository = ArtifactRepository(session, owner_id=principal.user_id)
                try:
                    snapshot = repository.get_by_id(parsed_id)
                except ArtifactNotFoundError:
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
                status_code=503,
                detail=_UNAVAILABLE_MESSAGE,
                headers=_NO_CACHE,
            ) from None

    return router
