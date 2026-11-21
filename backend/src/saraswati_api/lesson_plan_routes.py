"""Versioned read router for Saraswati lesson-plan catalog."""

from __future__ import annotations

from collections.abc import Callable
import re
from typing import Final, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session, sessionmaker

from saraswati_api.auth.schemas import AuthPrincipalResponse
from saraswati_api.graph_cursors import GraphCursorError, decode_graph_cursor, encode_graph_cursor
from saraswati_db.graph_repository import GraphRepository, LessonPlanSummary

_INVALID_REQUEST_MESSAGE: Final[str] = "Invalid lesson-plan request"
_UNAVAILABLE_MESSAGE: Final[str] = "Lesson plans unavailable"
_CONFIG_ERROR_MESSAGE: Final[str] = "Invalid lesson-plan router configuration"

_NO_CACHE: Final[dict[str, str]] = {
    "Cache-Control": "no-store",
    "Pragma": "no-cache",
}

_LIMIT_RE: Final[re.Pattern[str]] = re.compile(r"[1-9][0-9]{0,2}")

class LessonPlanErrorResponse(BaseModel):
    """Structured error response for lesson plan read endpoints."""

    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    detail: Literal[
        "Invalid lesson-plan request",
        "Authentication required",
        "Lesson plans unavailable",
        "Authentication unavailable",
    ]


class LessonPlanSummaryResponse(BaseModel):
    """Lightweight lesson-plan catalog projection response model."""

    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    id: UUID
    title: str
    target_concept_id: UUID


class LessonPlanPageResponse(BaseModel):
    """Paginated collection of lightweight lesson plan summaries."""

    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    items: tuple[LessonPlanSummaryResponse, ...]
    next_cursor: str | None


def _summary_response(plan: LessonPlanSummary) -> LessonPlanSummaryResponse:
    """Map a LessonPlanSummary repository projection to LessonPlanSummaryResponse."""
    return LessonPlanSummaryResponse(
        id=plan.id,
        title=plan.title,
        target_concept_id=plan.target_concept_id,
    )


_ERROR_RESPONSES: Final[dict[int | str, dict[str, type[BaseModel]]]] = {
    400: {"model": LessonPlanErrorResponse},
    401: {"model": LessonPlanErrorResponse},
    503: {"model": LessonPlanErrorResponse},
    "default": {"model": LessonPlanErrorResponse},
}


def _invalid_request() -> HTTPException:
    return HTTPException(400, _INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)


def _page_query(request: Request) -> tuple[int, UUID | None]:
    raw = request.scope.get("query_string", b"")
    if type(raw) is not bytes or len(raw) > 256:
        raise _invalid_request()

    values: dict[str, str] = {}
    for key, value in request.query_params.multi_items():
        if key not in ("limit", "cursor") or key in values:
            raise _invalid_request()
        values[key] = value
    if raw and not values:
        raise _invalid_request()

    limit = 100
    if "limit" in values:
        if not _LIMIT_RE.fullmatch(values["limit"]):
            raise _invalid_request()
        limit = int(values["limit"])
        if limit > 500:
            raise _invalid_request()
    try:
        cursor = decode_graph_cursor(values["cursor"]) if "cursor" in values else None
    except GraphCursorError:
        raise _invalid_request() from None
    return limit, cursor


def create_lesson_plan_read_router(
    *,
    require_principal: Callable[[Request], AuthPrincipalResponse],
    get_session_factory: Callable[[], sessionmaker[Session]],
) -> APIRouter:
    """Create lesson plan read router with sync endpoint for catalog listing."""
    if not callable(require_principal) or not callable(get_session_factory):
        raise ValueError(_CONFIG_ERROR_MESSAGE) from None

    router = APIRouter(
        prefix="/api/v1",
        tags=["lesson-plans"],
        responses=_ERROR_RESPONSES,
    )

    @router.get(
        "/lesson-plans",
        response_model=LessonPlanPageResponse,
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
                    "description": "Maximum number of lesson plan summaries to return.",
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
    def list_lesson_plans(
        request: Request,
        response: Response,
        principal: AuthPrincipalResponse = Depends(require_principal),
    ) -> LessonPlanPageResponse:
        limit, after_id = _page_query(request)
        response.headers.update(_NO_CACHE)

        try:
            factory = get_session_factory()
            with factory() as session:
                repo = GraphRepository(session, owner_id=principal.user_id)
                page = repo.list_lesson_plans(limit=limit, after_id=after_id)
                items = tuple(_summary_response(item) for item in page.items)
                next_cursor = encode_graph_cursor(page.next_cursor) if page.next_cursor is not None else None
                return LessonPlanPageResponse(items=items, next_cursor=next_cursor)
        except Exception:
            raise HTTPException(status_code=503, detail=_UNAVAILABLE_MESSAGE, headers=_NO_CACHE) from None

    return router


__all__ = [
    "LessonPlanErrorResponse",
    "LessonPlanPageResponse",
    "LessonPlanSummaryResponse",
    "create_lesson_plan_read_router",
]
