"""Data transfer objects (schemas) and mapping functions for knowledge graph concepts and traversals.

Defines Pydantic response models and explicit mapping functions for
ConceptSummary, ConceptDetail, EdgeSummary, and TraversalResult repository projections.
"""

from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel, ConfigDict

from saraswati_db.graph_repository import (
    ConceptDetail,
    ConceptSummary,
    EdgeSummary,
    TraversalResult,
)
from saraswati_db.models import EdgeType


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


class EdgeSummaryResponse(BaseModel):
    """Lightweight directed graph edge projection response model."""

    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    id: UUID
    source_concept_id: UUID
    target_concept_id: UUID
    edge_type: EdgeType


class GraphTraversalResponse(BaseModel):
    """Bounded graph traversal projection response model."""

    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    nodes: tuple[ConceptSummaryResponse, ...]
    edges: tuple[EdgeSummaryResponse, ...]
    truncated: bool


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


def edge_summary_response(edge: EdgeSummary) -> EdgeSummaryResponse:
    """Map an EdgeSummary repository projection to EdgeSummaryResponse."""
    return EdgeSummaryResponse(
        id=edge.id,
        source_concept_id=edge.source_concept_id,
        target_concept_id=edge.target_concept_id,
        edge_type=edge.edge_type,
    )


def graph_traversal_response(result: TraversalResult) -> GraphTraversalResponse:
    """Snapshot an already bounded, owner-scoped traversal as response data.

    This mapping does not enforce ownership or traversal limits.
    """
    return GraphTraversalResponse(
        nodes=tuple(concept_summary_response(node) for node in result.nodes),
        edges=tuple(edge_summary_response(edge) for edge in result.edges),
        truncated=result.truncated,
    )


__all__ = [
    "ConceptDetailResponse",
    "ConceptSummaryResponse",
    "EdgeSummaryResponse",
    "GraphTraversalResponse",
    "concept_detail_response",
    "concept_summary_response",
    "edge_summary_response",
    "graph_traversal_response",
]
