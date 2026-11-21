"""Versioned read router for Saraswati lesson-plan subgraph views."""

from __future__ import annotations

from collections.abc import Callable
import re
from typing import Final, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session, sessionmaker

from saraswati_api.auth.schemas import AuthPrincipalResponse
from saraswati_api.graph_schemas import (
    ConceptSummaryResponse,
    EdgeSummaryResponse,
    concept_summary_response,
    edge_summary_response,
)
from saraswati_api.lesson_plan_routes import (
    LessonPlanErrorResponse,
    LessonPlanSummaryResponse,
)
from saraswati_db.graph_repository import (
    GraphNotFoundError,
    GraphRepository,
    LessonPlanSubgraph,
)

_INVALID_REQUEST_MESSAGE: Final[str] = "Invalid lesson-plan request"
_NOT_FOUND_MESSAGE: Final[str] = "Lesson plan not found"
_UNAVAILABLE_MESSAGE: Final[str] = "Lesson plans unavailable"
_CONFIG_ERROR_MESSAGE: Final[str] = "Invalid lesson-plan router configuration"

_NO_CACHE: Final[dict[str, str]] = {
    "Cache-Control": "no-store",
    "Pragma": "no-cache",
}

_DIGITS_RE: Final[re.Pattern[str]] = re.compile(r"^[1-9][0-9]{0,3}\Z", re.ASCII)


class LessonPlanNotFoundErrorResponse(BaseModel):
    """Structured error response when a lesson plan is not found."""

    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    detail: Literal["Lesson plan not found"]


class LessonPlanSubgraphResponse(BaseModel):
    """Induced subgraph projection response model."""

    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    plan: LessonPlanSummaryResponse
    nodes: tuple[ConceptSummaryResponse, ...]
    edges: tuple[EdgeSummaryResponse, ...]
    truncated: bool


_ERROR_RESPONSES: Final[dict[int | str, dict[str, type[BaseModel]]]] = {
    400: {"model": LessonPlanErrorResponse},
    401: {"model": LessonPlanErrorResponse},
    404: {"model": LessonPlanNotFoundErrorResponse},
    503: {"model": LessonPlanErrorResponse},
    "default": {"model": LessonPlanErrorResponse},
}


def _invalid_request() -> HTTPException:
    return HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)


def _subgraph_query(request: Request) -> tuple[int, int]:
    raw = request.scope.get("query_string", b"")
    if not isinstance(raw, (bytes, bytearray)) or len(raw) > 256:
        raise _invalid_request()

    values: dict[str, str] = {}
    for key, value in request.query_params.multi_items():
        if key not in ("max_nodes", "max_edges") or key in values:
            raise _invalid_request()
        values[key] = value

    if raw and not values:
        raise _invalid_request()

    def bound(key: str, default: int, maximum: int) -> int:
        value = values.get(key)
        if value is None:
            return default
        if not _DIGITS_RE.fullmatch(value) or int(value) > maximum:
            raise _invalid_request()
        return int(value)

    return bound("max_nodes", 100, 500), bound("max_edges", 200, 2000)


def _subgraph_response(
    subgraph: LessonPlanSubgraph | None,
    *,
    expected_plan_id: UUID,
    max_nodes: int,
    max_edges: int,
) -> LessonPlanSubgraphResponse:
    if (
        type(subgraph) is not LessonPlanSubgraph
        or type(subgraph.nodes) is not tuple
        or type(subgraph.edges) is not tuple
        or not 1 <= len(subgraph.nodes) <= max_nodes
        or len(subgraph.edges) > max_edges
    ):
        raise ValueError("Invalid subgraph projection")

    response = LessonPlanSubgraphResponse(
        plan=LessonPlanSummaryResponse(
            id=subgraph.plan.id,
            title=subgraph.plan.title,
            target_concept_id=subgraph.plan.target_concept_id,
        ),
        nodes=tuple(concept_summary_response(node) for node in subgraph.nodes),
        edges=tuple(edge_summary_response(edge) for edge in subgraph.edges),
        truncated=subgraph.truncated,
    )
    node_ids = {node.id for node in response.nodes}
    if (
        response.plan.id != expected_plan_id
        or response.nodes[0].id != response.plan.target_concept_id
        or len(node_ids) != len(response.nodes)
        or len({edge.id for edge in response.edges}) != len(response.edges)
        or any(edge.source_concept_id not in node_ids or edge.target_concept_id not in node_ids
               for edge in response.edges)
    ):
        raise ValueError("Invalid subgraph topology")
    return response


def create_lesson_plan_subgraph_router(
    *,
    require_principal: Callable[[Request], AuthPrincipalResponse],
    get_session_factory: Callable[[], sessionmaker[Session]],
) -> APIRouter:
    """Create lesson plan subgraph router with sync endpoint for bounded induced view."""
    if not callable(require_principal) or not callable(get_session_factory):
        raise ValueError(_CONFIG_ERROR_MESSAGE) from None

    router = APIRouter(
        prefix="/api/v1",
        tags=["lesson-plans"],
        responses=_ERROR_RESPONSES,
    )

    @router.get(
        "/lesson-plans/{plan_id}/subgraph",
        response_model=LessonPlanSubgraphResponse,
        description="Deterministic bounded induced view of target and explicitly registered plan members, not a prerequisite traversal or full plan.",
        openapi_extra={
            "parameters": [
                {
                    "name": "plan_id",
                    "in": "path",
                    "required": True,
                    "schema": {
                        "type": "string",
                    },
                    "description": "Canonical 36-character lowercase hyphenated UUID lesson plan identifier.",
                },
                {
                    "name": "max_nodes",
                    "in": "query",
                    "required": False,
                    "schema": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 500,
                        "default": 100,
                    },
                    "description": "Maximum number of unique nodes to return (1 to 500).",
                },
                {
                    "name": "max_edges",
                    "in": "query",
                    "required": False,
                    "schema": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 2000,
                        "default": 200,
                    },
                    "description": "Maximum number of edges to return (1 to 2000).",
                },
            ]
        },
    )
    def get_lesson_plan_subgraph(
        request: Request,
        response: Response,
        principal: AuthPrincipalResponse = Depends(require_principal),
    ) -> LessonPlanSubgraphResponse:
        # Auth dependency runs first; handler body runs only after successful auth
        # 1. Path param validation: canonical 36-char lowercase hyphenated UUID
        raw_plan_id = request.path_params.get("plan_id")
        if not isinstance(raw_plan_id, str) or len(raw_plan_id) != 36:
            raise _invalid_request()

        try:
            parsed_plan_id = UUID(raw_plan_id)
        except ValueError:
            raise _invalid_request() from None

        if str(parsed_plan_id) != raw_plan_id:
            raise _invalid_request()

        # 2. Query param validation
        max_nodes, max_edges = _subgraph_query(request)

        # 3. Response headers
        response.headers.update(_NO_CACHE)

        # 4. Read boundary
        is_not_found = False
        subgraph_projection = None

        try:
            factory = get_session_factory()
            with factory() as session:
                repo = GraphRepository(session, owner_id=principal.user_id)
                try:
                    subgraph_projection = repo.get_lesson_plan_subgraph(
                        parsed_plan_id,
                        max_nodes=max_nodes,
                        max_edges=max_edges,
                    )
                except GraphNotFoundError:
                    is_not_found = True
        except Exception:
            raise HTTPException(
                status_code=503,
                detail=_UNAVAILABLE_MESSAGE,
                headers=_NO_CACHE,
            ) from None

        if is_not_found:
            raise HTTPException(
                status_code=404,
                detail=_NOT_FOUND_MESSAGE,
                headers=_NO_CACHE,
            )

        try:
            return _subgraph_response(
                subgraph_projection,
                expected_plan_id=parsed_plan_id,
                max_nodes=max_nodes,
                max_edges=max_edges,
            )
        except Exception:
            raise HTTPException(
                status_code=503,
                detail=_UNAVAILABLE_MESSAGE,
                headers=_NO_CACHE,
            ) from None

    return router


__all__ = [
    "LessonPlanNotFoundErrorResponse",
    "LessonPlanSubgraphResponse",
    "create_lesson_plan_subgraph_router",
]
