"""Isolated sync router for selected-concept qualitative learner reads."""

from __future__ import annotations

from collections.abc import Callable
from typing import Final, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session, sessionmaker

from saraswati_api.auth.schemas import AuthPrincipalResponse
from saraswati_api.learner_schemas import (
    LearnerDimensionResponse,
    LearnerDimensionsResponse,
    LearnerQualitativeResponse,
)
from saraswati_db.learner_repository import (
    LearnerDimensionSummary,
    LearnerNotFoundError,
    LearnerQualitativeSummary,
    LearnerRepository,
)
from saraswati_db.models import LEARNER_DIMENSIONS

_INVALID_REQUEST_MESSAGE: Final[str] = "Invalid learner request"
_NOT_FOUND_MESSAGE: Final[str] = "Learner concept not found"
_UNAVAILABLE_MESSAGE: Final[str] = "Learner state unavailable"
_CONFIG_ERROR_MESSAGE: Final[str] = "Invalid learner router configuration"

_NO_CACHE: Final[dict[str, str]] = {
    "Cache-Control": "no-store",
    "Pragma": "no-cache",
}

_LearnerErrorDetail = Literal[
    "Invalid learner request",
    "Authentication required",
    "Learner concept not found",
    "Learner state unavailable",
    "Authentication unavailable",
]


class LearnerErrorResponse(BaseModel):
    """Structured error response for learner qualitative read endpoint."""

    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    detail: _LearnerErrorDetail


_ERROR_RESPONSES: Final[dict[int | str, dict[str, type[BaseModel]]]] = {
    400: {"model": LearnerErrorResponse},
    401: {"model": LearnerErrorResponse},
    404: {"model": LearnerErrorResponse},
    503: {"model": LearnerErrorResponse},
    "default": {"model": LearnerErrorResponse},
}


def _map_qualitative_summary(
    summary: LearnerQualitativeSummary, concept_id: UUID,
) -> LearnerQualitativeResponse:
    if not isinstance(summary, LearnerQualitativeSummary) or summary.concept_id != concept_id:
        raise ValueError("Invalid learner projection")
    mapped = {}
    for name, item in zip(LEARNER_DIMENSIONS, summary.dimensions, strict=True):
        if not isinstance(item, LearnerDimensionSummary) or item.dimension != name:
            raise ValueError("Invalid learner dimensions")
        mapped[name] = LearnerDimensionResponse.model_validate(
            {"state": item.state, "description": item.description},
        )
    return LearnerQualitativeResponse(
        concept_id=concept_id,
        dimensions=LearnerDimensionsResponse.model_validate(mapped),
    )


def create_learner_read_router(
    *,
    require_principal: Callable[[Request], AuthPrincipalResponse],
    get_session_factory: Callable[[], sessionmaker[Session]],
) -> APIRouter:
    """Create isolated sync router for selected-concept qualitative learner reads."""
    if not callable(require_principal) or not callable(get_session_factory):
        raise ValueError(_CONFIG_ERROR_MESSAGE) from None

    router = APIRouter(
        prefix="/api/v1/graph",
        tags=["graph"],
        responses=_ERROR_RESPONSES,
    )

    @router.get(
        "/concepts/{concept_id}/learner",
        response_model=LearnerQualitativeResponse,
        summary="Get concept learner qualitative state",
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
    def get_learner_concept(
        request: Request,
        response: Response,
        principal: AuthPrincipalResponse = Depends(require_principal),
    ) -> LearnerQualitativeResponse:
        # Validate only after authentication, before acquiring a learner session.
        if request.scope.get("query_string", b""):
            raise HTTPException(
                status_code=400,
                detail=_INVALID_REQUEST_MESSAGE,
                headers=_NO_CACHE,
            )

        raw_concept_id = request.path_params.get("concept_id")
        if not isinstance(raw_concept_id, str) or len(raw_concept_id) != 36:
            raise HTTPException(
                status_code=400,
                detail=_INVALID_REQUEST_MESSAGE,
                headers=_NO_CACHE,
            )

        try:
            parsed_id = UUID(raw_concept_id)
        except ValueError:
            raise HTTPException(
                status_code=400,
                detail=_INVALID_REQUEST_MESSAGE,
                headers=_NO_CACHE,
            ) from None

        if str(parsed_id) != raw_concept_id:
            raise HTTPException(
                status_code=400,
                detail=_INVALID_REQUEST_MESSAGE,
                headers=_NO_CACHE,
            )

        response.headers.update(_NO_CACHE)
        try:
            factory = get_session_factory()
            with factory() as session:
                repo = LearnerRepository(session, owner_id=principal.user_id)
                try:
                    summary = repo.get_qualitative_summary(parsed_id)
                except LearnerNotFoundError:
                    result = None
                else:
                    result = _map_qualitative_summary(summary, parsed_id)
        except Exception:
            raise HTTPException(
                status_code=503,
                detail=_UNAVAILABLE_MESSAGE,
                headers=_NO_CACHE,
            ) from None

        if result is None:
            raise HTTPException(
                status_code=404,
                detail=_NOT_FOUND_MESSAGE,
                headers=_NO_CACHE,
            )
        return result

    return router


__all__ = [
    "LearnerErrorResponse",
    "create_learner_read_router",
]
