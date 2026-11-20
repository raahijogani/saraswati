"""Data transfer objects (schemas) and mapping functions for knowledge graph concepts.

Defines Pydantic response models and explicit mapping functions for
ConceptSummary and ConceptDetail repository projections.
"""

from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel, ConfigDict

from saraswati_db.graph_repository import ConceptDetail, ConceptSummary


class ConceptSummaryResponse(BaseModel):
    """Lightweight graph-node projection response model."""

    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    id: UUID
    title: str


class ConceptDetailResponse(ConceptSummaryResponse):
    """Detailed concept projection response model including description."""

    description: str


def concept_summary_response(concept: ConceptSummary) -> ConceptSummaryResponse:
    """Map a ConceptSummary repository projection to ConceptSummaryResponse."""
    return ConceptSummaryResponse(
        id=concept.id,
        title=concept.title,
    )


def concept_detail_response(concept: ConceptDetail) -> ConceptDetailResponse:
    """Map a ConceptDetail repository projection to ConceptDetailResponse."""
    return ConceptDetailResponse(
        id=concept.id,
        title=concept.title,
        description=concept.description,
    )


__all__ = [
    "ConceptDetailResponse",
    "ConceptSummaryResponse",
    "concept_detail_response",
    "concept_summary_response",
]
