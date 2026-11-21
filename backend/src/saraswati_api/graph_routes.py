"""Versioned read router for Saraswati knowledge graph concepts."""

from __future__ import annotations

from collections.abc import Callable
import re
from typing import Final, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session, sessionmaker

from saraswati_api.auth.schemas import AuthPrincipalResponse
from saraswati_api.graph_cursors import decode_graph_cursor, encode_graph_cursor
from saraswati_api.graph_schemas import (
    ConceptDetailResponse,
    ConceptSummaryResponse,
    concept_detail_response,
    concept_summary_response,
)
from saraswati_db.graph_repository import GraphNotFoundError, GraphRepository

_INVALID_REQUEST_MESSAGE: Final[str] = "Invalid graph request"
_NOT_FOUND_MESSAGE: Final[str] = "Graph concept not found"
_UNAVAILABLE_MESSAGE: Final[str] = "Graph unavailable"
_CONFIG_ERROR_MESSAGE: Final[str] = "Invalid graph router configuration"

_NO_CACHE: Final[dict[str, str]] = {
    "Cache-Control": "no-store",
    "Pragma": "no-cache",
}

_LIMIT_RE: Final[re.Pattern[str]] = re.compile(r"^[1-9][0-9]{0,2}\Z", re.ASCII)

GRAPH_ERROR_DETAIL = Literal[
    "Invalid graph request",
    "Authentication required",
    "Graph concept not found",
    "Graph unavailable",
    "Authentication unavailable",
]


class GraphErrorResponse(BaseModel):
    """Structured error response for graph read endpoints."""

    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    detail: GRAPH_ERROR_DETAIL


class ConceptPageResponse(BaseModel):
    """Paginated collection of lightweight concept summaries."""

    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    items: tuple[ConceptSummaryResponse, ...]
    next_cursor: str | None


_ERROR_RESPONSES: Final[dict[int | str, dict[str, type[BaseModel]]]] = {
    400: {"model": GraphErrorResponse},
    401: {"model": GraphErrorResponse},
    404: {"model": GraphErrorResponse},
    503: {"model": GraphErrorResponse},
    "default": {"model": GraphErrorResponse},
}


def create_graph_read_router(
    *,
    require_principal: Callable[[Request], AuthPrincipalResponse],
    get_session_factory: Callable[[], sessionmaker[Session]],
) -> APIRouter:
    """Create graph read router with sync endpoints for concept listing and retrieval."""
    if not callable(require_principal) or not callable(get_session_factory):
        raise ValueError(_CONFIG_ERROR_MESSAGE) from None

    router = APIRouter(
        prefix="/api/v1/graph",
        tags=["graph"],
        responses=_ERROR_RESPONSES,
    )

    @router.get(
        "/concepts",
        response_model=ConceptPageResponse,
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
                        "default": 100,
                    },
                    "description": "Maximum number of concept summaries to return.",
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
            ]
        },
    )
    def list_concepts(
        request: Request,
        response: Response,
        principal: AuthPrincipalResponse = Depends(require_principal),
    ) -> ConceptPageResponse:
        # Request validation happens after the dependency and before opening a graph session.
        # 1. Raw query string length check <= 256 bytes before parsing
        raw_query = request.scope.get("query_string", b"")
        if isinstance(raw_query, (bytes, bytearray)):
            if len(raw_query) > 256:
                raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)
        elif isinstance(raw_query, str):
            if len(raw_query.encode("latin1", "replace")) > 256:
                raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)

        # 2. Strict query keys check directly via request.query_params
        seen_keys: set[str] = set()
        raw_limit: str | None = None
        raw_cursor: str | None = None

        for key, val in request.query_params.multi_items():
            if key not in ("limit", "cursor"):
                raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)
            if key in seen_keys:
                raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)
            seen_keys.add(key)
            if key == "limit":
                raw_limit = val
            elif key == "cursor":
                raw_cursor = val

        if raw_query and not seen_keys:
            raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)

        # 3. Parse limit
        if raw_limit is not None:
            if not _LIMIT_RE.match(raw_limit):
                raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)
            limit = int(raw_limit)
            if not 1 <= limit <= 500:
                raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)
        else:
            limit = 100

        # 4. Parse cursor
        after_id: UUID | None = None
        if raw_cursor is not None:
            if not raw_cursor:
                raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)
            try:
                after_id = decode_graph_cursor(raw_cursor)
            except Exception:
                raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE) from None

        # 5. Success headers
        response.headers["Cache-Control"] = "no-store"
        response.headers["Pragma"] = "no-cache"

        # 6. Read boundary
        try:
            factory = get_session_factory()
            with factory() as session:
                repo = GraphRepository(session, owner_id=principal.user_id)
                page = repo.list_concepts(limit=limit, after_id=after_id)
                items = tuple(concept_summary_response(item) for item in page.items)
                next_cursor = encode_graph_cursor(page.next_cursor) if page.next_cursor is not None else None
                return ConceptPageResponse(items=items, next_cursor=next_cursor)
        except Exception:
            raise HTTPException(status_code=503, detail=_UNAVAILABLE_MESSAGE, headers=_NO_CACHE) from None

    @router.get(
        "/concepts/{concept_id}",
        response_model=ConceptDetailResponse,
        openapi_extra={
            "parameters": [
                {
                    "name": "concept_id",
                    "in": "path",
                    "required": True,
                    "schema": {
                        "type": "string",
                    },
                    "description": "Canonical 36-character lowercase hyphenated UUID concept identifier.",
                }
            ]
        },
    )
    def get_concept(
        request: Request,
        response: Response,
        principal: AuthPrincipalResponse = Depends(require_principal),
    ) -> ConceptDetailResponse:
        # Request validation happens after the dependency and before opening a graph session.
        # 1. Reject any nonempty query string
        raw_query = request.scope.get("query_string", b"")
        if raw_query or len(request.query_params) > 0:
            raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)

        # 2. Path validation: canonical 36-char lowercase hyphenated UUID
        raw_concept_id = request.path_params.get("concept_id")
        if not isinstance(raw_concept_id, str) or len(raw_concept_id) != 36:
            raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)

        try:
            parsed_id = UUID(raw_concept_id)
        except Exception:
            raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE) from None

        if str(parsed_id) != raw_concept_id:
            raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)

        # 3. Success headers
        response.headers["Cache-Control"] = "no-store"
        response.headers["Pragma"] = "no-cache"

        # 4. Read boundary
        try:
            factory = get_session_factory()
            with factory() as session:
                repo = GraphRepository(session, owner_id=principal.user_id)
                try:
                    detail = repo.get_concept(parsed_id)
                except GraphNotFoundError:
                    pass  # Let session cleanup finish before returning the absence response.
                else:
                    return concept_detail_response(detail)
        except Exception:
            raise HTTPException(status_code=503, detail=_UNAVAILABLE_MESSAGE, headers=_NO_CACHE) from None
        raise HTTPException(status_code=404, detail=_NOT_FOUND_MESSAGE, headers=_NO_CACHE)

    return router


__all__ = [
    "ConceptPageResponse",
    "GraphErrorResponse",
    "create_graph_read_router",
]
