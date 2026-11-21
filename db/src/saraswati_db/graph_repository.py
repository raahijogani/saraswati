"""Bounded, owner-scoped repository component for Saraswati knowledge graphs.

Enforces:
- Strict single-owner boundary across all entity reads and mutations.
- Generic GraphNotFoundError for missing or foreign entities (foreign indistinguishable from nonexistent).
- Caller owns transactions: repository flushes but never commits, rolls back, or closes the session.
- Keyset pagination with deterministic ascending UUID order.
- Cycle-safe, batched BFS traversal using indexed compound foreign keys without N+1 queries.
- Plain frozen dataclass returns with zero ORM leakage.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, Optional, Sequence
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from saraswati_db.models import (
    Concept,
    ConceptEdge,
    EdgeType,
    LessonPlan,
    LessonPlanMembership,
)


class GraphNotFoundError(Exception):
    """Raised when an entity is not found or belongs to another owner."""
    pass


@dataclass(frozen=True)
class ConceptSummary:
    """Lightweight projection of a concept node with UUID and title only."""
    id: UUID
    title: str


@dataclass(frozen=True)
class ConceptDetail:
    """Detailed concept projection including title and description."""
    id: UUID
    title: str
    description: str


@dataclass(frozen=True)
class EdgeSummary:
    """Summary of a directed edge between two concepts."""
    id: UUID
    source_concept_id: UUID
    target_concept_id: UUID
    edge_type: EdgeType


@dataclass(frozen=True)
class LessonPlanSummary:
    """Summary projection of an owned lesson plan."""

    id: UUID
    title: str
    target_concept_id: UUID


@dataclass(frozen=True)
class LessonPlanSubgraph:
    """Induced subgraph projection for an owned lesson plan."""

    plan: LessonPlanSummary
    nodes: tuple[ConceptSummary, ...]
    edges: tuple[EdgeSummary, ...]
    truncated: bool


@dataclass(frozen=True)
class Page:
    """Keyset-paginated slice of items with next cursor."""
    items: list[Any]
    next_cursor: Optional[UUID] = None


@dataclass(frozen=True)
class TraversalResult:
    """Result of a bounded graph traversal."""
    nodes: list[ConceptSummary]
    edges: list[EdgeSummary]
    truncated: bool


class GraphRepository:
    """Owner-scoped graph data access repository."""

    def __init__(self, session: Session, owner_id: UUID) -> None:
        if session is None:
            raise ValueError("session must not be None")
        if not isinstance(owner_id, UUID):
            try:
                owner_id = UUID(str(owner_id))
            except Exception as e:
                raise ValueError(f"Invalid owner_id: {owner_id}") from e
        self.session = session
        self.owner_id = owner_id

    # -------------------------------------------------------------------------
    # Concept operations
    # -------------------------------------------------------------------------

    def create_concept(self, title: str, description: str = "") -> ConceptDetail:
        """Create a new concept owned by the bound owner.

        The title must be non-empty when trimmed and <= 255 characters.
        Description must be a string. Caller owns the transaction; changes are flushed.
        """
        if title is None or not isinstance(title, str):
            raise ValueError("title must be a non-empty string")
        trimmed_title = title.strip()
        if not trimmed_title or len(trimmed_title) > 255:
            raise ValueError("title must be non-empty when trimmed and <= 255 characters")
        if description is None or not isinstance(description, str):
            raise ValueError("description must be a string")

        concept = Concept(
            id=uuid.uuid4(),
            owner_id=self.owner_id,
            title=trimmed_title,
            description=description,
        )
        self.session.add(concept)
        self.session.flush()
        return ConceptDetail(id=concept.id, title=concept.title, description=concept.description)

    def get_concept(self, concept_id: UUID) -> ConceptDetail:
        """Look up concept detail by ID.

        Raises GraphNotFoundError if nonexistent or owned by another user.
        """
        if not isinstance(concept_id, UUID):
            try:
                concept_id = UUID(str(concept_id))
            except Exception:
                raise GraphNotFoundError(f"Concept {concept_id} not found")

        stmt = (
            select(Concept.id, Concept.title, Concept.description)
            .where(Concept.owner_id == self.owner_id, Concept.id == concept_id)
        )
        row = self.session.execute(stmt).one_or_none()
        if row is None:
            raise GraphNotFoundError(f"Concept {concept_id} not found")
        return ConceptDetail(id=row.id, title=row.title, description=row.description)

    def update_concept(
        self,
        concept_id: UUID,
        title: Optional[str] = None,
        description: Optional[str] = None,
    ) -> ConceptDetail:
        """Update an owned concept's title and/or description.

        Raises GraphNotFoundError if nonexistent or owned by another user.
        """
        if not isinstance(concept_id, UUID):
            try:
                concept_id = UUID(str(concept_id))
            except Exception:
                raise GraphNotFoundError(f"Concept {concept_id} not found")

        trimmed_title: Optional[str] = None
        if title is not None:
            if not isinstance(title, str):
                raise ValueError("title must be a string")
            trimmed_title = title.strip()
            if not trimmed_title or len(trimmed_title) > 255:
                raise ValueError("title must be non-empty when trimmed and <= 255 characters")
        if description is not None and not isinstance(description, str):
            raise ValueError("description must be a string")

        stmt = select(Concept).where(
            Concept.owner_id == self.owner_id,
            Concept.id == concept_id,
        )
        concept = self.session.execute(stmt).scalar_one_or_none()
        if concept is None:
            raise GraphNotFoundError(f"Concept {concept_id} not found")

        if trimmed_title is not None:
            concept.title = trimmed_title
        if description is not None:
            concept.description = description

        self.session.flush()
        return ConceptDetail(id=concept.id, title=concept.title, description=concept.description)

    def delete_concept(self, concept_id: UUID) -> None:
        """Delete an owned concept by ID.

        PostgreSQL foreign key constraints with ON DELETE CASCADE automatically cascade
        deletion across dependent records in concept_edges (both source and target),
        lesson_plans (as target concept), lesson_plan_memberships, and learner_states.

        Raises GraphNotFoundError if nonexistent or owned by another user.
        """
        if not isinstance(concept_id, UUID):
            try:
                concept_id = UUID(str(concept_id))
            except Exception:
                raise GraphNotFoundError(f"Concept {concept_id} not found")

        stmt = select(Concept).where(
            Concept.owner_id == self.owner_id,
            Concept.id == concept_id,
        )
        concept = self.session.execute(stmt).scalar_one_or_none()
        if concept is None:
            raise GraphNotFoundError(f"Concept {concept_id} not found")

        self.session.delete(concept)
        self.session.flush()

    def list_concepts(
        self,
        *,
        limit: int = 100,
        after_id: Optional[UUID] = None,
    ) -> Page:
        """List owned concepts using deterministic keyset pagination (ascending UUID).

        Fetches limit + 1 rows to compute next_cursor. Projects id and title only;
        does not load description or join learner states.
        """
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 or limit > 500:
            raise ValueError("limit must be an integer between 1 and 500")
        if after_id is not None and not isinstance(after_id, UUID):
            try:
                after_id = UUID(str(after_id))
            except Exception as e:
                raise ValueError(f"Invalid after_id: {after_id}") from e

        stmt = (
            select(Concept.id, Concept.title)
            .where(Concept.owner_id == self.owner_id)
        )
        if after_id is not None:
            stmt = stmt.where(Concept.id > after_id)

        stmt = stmt.order_by(Concept.id.asc()).limit(limit + 1)
        rows = self.session.execute(stmt).all()

        if len(rows) > limit:
            items_rows = rows[:limit]
            next_cursor: Optional[UUID] = items_rows[-1].id
        else:
            items_rows = rows
            next_cursor = None

        items = [ConceptSummary(id=r.id, title=r.title) for r in items_rows]
        return Page(items=items, next_cursor=next_cursor)

    # -------------------------------------------------------------------------
    # Edge operations
    # -------------------------------------------------------------------------

    def add_edge(
        self,
        source_id: UUID,
        target_id: UUID,
        edge_type: EdgeType,
    ) -> EdgeSummary:
        """Add a directed edge between two owned concepts.

        Validates both endpoints belong to the bound owner, rejects self-loops,
        and enforces exact EdgeType enum values.
        Duplicate directed edges raise IntegrityError upon flush and propagate to caller.
        """
        if not isinstance(source_id, UUID):
            try:
                source_id = UUID(str(source_id))
            except Exception as e:
                raise ValueError(f"Invalid source_id: {source_id}") from e
        if not isinstance(target_id, UUID):
            try:
                target_id = UUID(str(target_id))
            except Exception as e:
                raise ValueError(f"Invalid target_id: {target_id}") from e

        if source_id == target_id:
            raise ValueError("Self-loops are not allowed (source_id cannot equal target_id)")

        if not isinstance(edge_type, EdgeType):
            try:
                edge_type = EdgeType(edge_type)
            except Exception as e:
                raise ValueError(f"Invalid edge_type: {edge_type}") from e

        # Ensure both concepts exist and belong to the bound owner
        stmt = (
            select(Concept.id)
            .where(
                Concept.owner_id == self.owner_id,
                Concept.id.in_([source_id, target_id]),
            )
        )
        found_ids = set(self.session.execute(stmt).scalars().all())
        if source_id not in found_ids:
            raise GraphNotFoundError(f"Source concept {source_id} not found")
        if target_id not in found_ids:
            raise GraphNotFoundError(f"Target concept {target_id} not found")

        edge = ConceptEdge(
            id=uuid.uuid4(),
            owner_id=self.owner_id,
            source_concept_id=source_id,
            target_concept_id=target_id,
            edge_type=edge_type,
        )
        self.session.add(edge)
        self.session.flush()
        return EdgeSummary(
            id=edge.id,
            source_concept_id=edge.source_concept_id,
            target_concept_id=edge.target_concept_id,
            edge_type=edge.edge_type,
        )

    def remove_edge(self, edge_id: UUID) -> None:
        """Remove an owned directed edge by its ID.

        Raises GraphNotFoundError if nonexistent or owned by another user.
        """
        if not isinstance(edge_id, UUID):
            try:
                edge_id = UUID(str(edge_id))
            except Exception:
                raise GraphNotFoundError(f"Edge {edge_id} not found")

        stmt = select(ConceptEdge).where(
            ConceptEdge.owner_id == self.owner_id,
            ConceptEdge.id == edge_id,
        )
        edge = self.session.execute(stmt).scalar_one_or_none()
        if edge is None:
            raise GraphNotFoundError(f"Edge {edge_id} not found")

        self.session.delete(edge)
        self.session.flush()

    def list_edges(
        self,
        *,
        limit: int = 100,
        after_id: Optional[UUID] = None,
        edge_type: Optional[EdgeType] = None,
    ) -> Page:
        """List owned directed edges using deterministic keyset pagination."""
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 or limit > 500:
            raise ValueError("limit must be an integer between 1 and 500")
        if after_id is not None and not isinstance(after_id, UUID):
            try:
                after_id = UUID(str(after_id))
            except Exception as e:
                raise ValueError(f"Invalid after_id: {after_id}") from e

        if edge_type is not None and not isinstance(edge_type, EdgeType):
            try:
                edge_type = EdgeType(edge_type)
            except Exception as e:
                raise ValueError(f"Invalid edge_type: {edge_type}") from e

        stmt = select(
            ConceptEdge.id,
            ConceptEdge.source_concept_id,
            ConceptEdge.target_concept_id,
            ConceptEdge.edge_type,
        ).where(ConceptEdge.owner_id == self.owner_id)

        if edge_type is not None:
            stmt = stmt.where(ConceptEdge.edge_type == edge_type)

        if after_id is not None:
            stmt = stmt.where(ConceptEdge.id > after_id)

        stmt = stmt.order_by(ConceptEdge.id.asc()).limit(limit + 1)
        rows = self.session.execute(stmt).all()

        if len(rows) > limit:
            items_rows = rows[:limit]
            next_cursor: Optional[UUID] = items_rows[-1].id
        else:
            items_rows = rows
            next_cursor = None

        items = [
            EdgeSummary(
                id=r.id,
                source_concept_id=r.source_concept_id,
                target_concept_id=r.target_concept_id,
                edge_type=r.edge_type,
            )
            for r in items_rows
        ]
        return Page(items=items, next_cursor=next_cursor)

    # -------------------------------------------------------------------------
    # Plan membership operations
    # -------------------------------------------------------------------------

    def add_plan_member(self, plan_id: UUID, concept_id: UUID) -> None:
        """Add an owned concept as a member of an owned lesson plan.

        Verifies that both plan and concept exist and belong to the bound owner.
        Duplicate membership raises IntegrityError from DB unique constraint.
        """
        if not isinstance(plan_id, UUID):
            try:
                plan_id = UUID(str(plan_id))
            except Exception as e:
                raise ValueError(f"Invalid plan_id: {plan_id}") from e
        if not isinstance(concept_id, UUID):
            try:
                concept_id = UUID(str(concept_id))
            except Exception as e:
                raise ValueError(f"Invalid concept_id: {concept_id}") from e

        plan_exists = self.session.execute(
            select(LessonPlan.id).where(
                LessonPlan.owner_id == self.owner_id,
                LessonPlan.id == plan_id,
            )
        ).scalar_one_or_none()
        if plan_exists is None:
            raise GraphNotFoundError(f"Lesson plan {plan_id} not found")

        concept_exists = self.session.execute(
            select(Concept.id).where(
                Concept.owner_id == self.owner_id,
                Concept.id == concept_id,
            )
        ).scalar_one_or_none()
        if concept_exists is None:
            raise GraphNotFoundError(f"Concept {concept_id} not found")

        membership = LessonPlanMembership(
            id=uuid.uuid4(),
            owner_id=self.owner_id,
            plan_id=plan_id,
            concept_id=concept_id,
        )
        self.session.add(membership)
        self.session.flush()

    def remove_plan_member(self, plan_id: UUID, concept_id: UUID) -> None:
        """Remove a concept from a lesson plan.

        Raises GraphNotFoundError if nonexistent or owned by another user.
        """
        if not isinstance(plan_id, UUID):
            try:
                plan_id = UUID(str(plan_id))
            except Exception:
                raise GraphNotFoundError(f"Lesson plan membership not found")
        if not isinstance(concept_id, UUID):
            try:
                concept_id = UUID(str(concept_id))
            except Exception:
                raise GraphNotFoundError(f"Lesson plan membership not found")

        stmt = select(LessonPlanMembership).where(
            LessonPlanMembership.owner_id == self.owner_id,
            LessonPlanMembership.plan_id == plan_id,
            LessonPlanMembership.concept_id == concept_id,
        )
        membership = self.session.execute(stmt).scalar_one_or_none()
        if membership is None:
            raise GraphNotFoundError(
                f"Lesson plan membership for plan {plan_id} and concept {concept_id} not found"
            )

        self.session.delete(membership)
        self.session.flush()

    def list_plan_concepts(
        self,
        plan_id: UUID,
        *,
        limit: int = 100,
        after_id: Optional[UUID] = None,
    ) -> Page:
        """List concepts belonging to an owned lesson plan via keyset pagination."""
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 or limit > 500:
            raise ValueError("limit must be an integer between 1 and 500")
        if not isinstance(plan_id, UUID):
            try:
                plan_id = UUID(str(plan_id))
            except Exception:
                raise GraphNotFoundError(f"Lesson plan {plan_id} not found")
        if after_id is not None and not isinstance(after_id, UUID):
            try:
                after_id = UUID(str(after_id))
            except Exception as e:
                raise ValueError(f"Invalid after_id: {after_id}") from e

        plan_exists = self.session.execute(
            select(LessonPlan.id).where(
                LessonPlan.owner_id == self.owner_id,
                LessonPlan.id == plan_id,
            )
        ).scalar_one_or_none()
        if plan_exists is None:
            raise GraphNotFoundError(f"Lesson plan {plan_id} not found")

        stmt = (
            select(Concept.id, Concept.title)
            .join(
                LessonPlanMembership,
                (LessonPlanMembership.concept_id == Concept.id)
                & (LessonPlanMembership.owner_id == self.owner_id),
            )
            .where(
                LessonPlanMembership.plan_id == plan_id,
                Concept.owner_id == self.owner_id,
            )
        )
        if after_id is not None:
            stmt = stmt.where(Concept.id > after_id)

        stmt = stmt.order_by(Concept.id.asc()).limit(limit + 1)
        rows = self.session.execute(stmt).all()

        if len(rows) > limit:
            items_rows = rows[:limit]
            next_cursor: Optional[UUID] = items_rows[-1].id
        else:
            items_rows = rows
            next_cursor = None

        items = [ConceptSummary(id=r.id, title=r.title) for r in items_rows]
        return Page(items=items, next_cursor=next_cursor)

    # -------------------------------------------------------------------------
    # Lesson plan operations
    # -------------------------------------------------------------------------

    def list_lesson_plans(
        self,
        *,
        limit: int = 100,
        after_id: UUID | None = None,
    ) -> Page:
        """List owned lesson plans using deterministic keyset pagination (ascending UUID).

        The cursor is a UUID boundary, not a plan lookup. Fetches limit + 1
        projected rows without joins, locks, autoflush, or writes.
        """
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("limit must be an integer between 1 and 500")
        if after_id is not None and not isinstance(after_id, UUID):
            raise ValueError("after_id must be a UUID or None")

        stmt = (
            select(
                LessonPlan.id,
                LessonPlan.title,
                LessonPlan.target_concept_id,
            )
            .where(LessonPlan.owner_id == self.owner_id)
        )
        if after_id is not None:
            stmt = stmt.where(LessonPlan.id > after_id)

        stmt = (
            stmt.order_by(LessonPlan.id.asc())
            .limit(limit + 1)
            .execution_options(autoflush=False)
        )
        rows = self.session.execute(stmt).all()

        if len(rows) > limit:
            items_rows = rows[:limit]
            next_cursor: UUID | None = items_rows[-1].id
        else:
            items_rows = rows
            next_cursor = None

        items = [
            LessonPlanSummary(
                id=r.id,
                title=r.title,
                target_concept_id=r.target_concept_id,
            )
            for r in items_rows
        ]
        return Page(items=items, next_cursor=next_cursor)

    def get_lesson_plan_subgraph(
        self,
        plan_id: UUID,
        *,
        max_nodes: int = 100,
        max_edges: int = 200,
    ) -> LessonPlanSubgraph:
        """Read the target first, then bounded members and their induced edges.

        This display projection uses up to three no-autoflush SELECTs in the
        caller's transaction, not necessarily one snapshot under READ COMMITTED.
        """
        if type(plan_id) is not UUID:
            raise ValueError("plan_id must be a UUID")
        if type(max_nodes) is not int or not 1 <= max_nodes <= 500:
            raise ValueError("max_nodes must be an integer between 1 and 500")
        if type(max_edges) is not int or not 1 <= max_edges <= 2000:
            raise ValueError("max_edges must be an integer between 1 and 2000")

        plan_stmt = (
            select(
                LessonPlan.id,
                LessonPlan.title,
                LessonPlan.target_concept_id,
                Concept.title,
            )
            .join(
                Concept,
                (Concept.id == LessonPlan.target_concept_id)
                & (Concept.owner_id == LessonPlan.owner_id),
            )
            .where(
                LessonPlan.owner_id == self.owner_id,
                LessonPlan.id == plan_id,
            )
            .execution_options(autoflush=False)
        )
        plan_row = self.session.execute(plan_stmt).one_or_none()
        if plan_row is None:
            raise GraphNotFoundError("Lesson plan not found")

        owned_plan_id, plan_title, target_id, target_title = plan_row
        plan = LessonPlanSummary(owned_plan_id, plan_title, target_id)

        # The target occupies one slot; the last SQL row can serve as a sentinel.
        member_limit = max_nodes - 1
        member_stmt = (
            select(Concept.id, Concept.title)
            .join(
                LessonPlanMembership,
                (LessonPlanMembership.concept_id == Concept.id)
                & (LessonPlanMembership.owner_id == Concept.owner_id),
            )
            .where(
                LessonPlanMembership.owner_id == self.owner_id,
                LessonPlanMembership.plan_id == owned_plan_id,
                Concept.id != target_id,
            )
            .order_by(Concept.id.asc())
            .limit(max_nodes)
            .execution_options(autoflush=False)
        )
        member_rows = self.session.execute(member_stmt).all()
        nodes = (
            ConceptSummary(target_id, target_title),
            *(ConceptSummary(concept_id, title) for concept_id, title in member_rows[:member_limit]),
        )

        # Edges touching an omitted node are not part of this projection.
        returned_node_ids = [node.id for node in nodes]
        edge_stmt = (
            select(
                ConceptEdge.id,
                ConceptEdge.source_concept_id,
                ConceptEdge.target_concept_id,
                ConceptEdge.edge_type,
            )
            .where(
                ConceptEdge.owner_id == self.owner_id,
                ConceptEdge.source_concept_id.in_(returned_node_ids),
                ConceptEdge.target_concept_id.in_(returned_node_ids),
            )
            .order_by(ConceptEdge.id.asc())
            .limit(max_edges + 1)
            .execution_options(autoflush=False)
        )
        edge_rows = self.session.execute(edge_stmt).all()
        return LessonPlanSubgraph(
            plan=plan,
            nodes=nodes,
            edges=tuple(EdgeSummary(*row) for row in edge_rows[:max_edges]),
            truncated=len(member_rows) > member_limit or len(edge_rows) > max_edges,
        )

    # -------------------------------------------------------------------------
    # Traversal operations
    # -------------------------------------------------------------------------

    def traverse(
        self,
        start_id: UUID,
        *,
        direction: str = "predecessors",
        edge_types: Sequence[EdgeType] = (EdgeType.PREREQUISITE_OF,),
        max_depth: int = 3,
        max_nodes: int = 100,
        max_edges: int = 1000,
    ) -> TraversalResult:
        """Traverse the knowledge graph starting at start_id with strict bounds.

        - direction: 'predecessors' (target -> source) or 'successors' (source -> target).
        - edge_types: subset of EdgeType enums; empty sequence yields only start.
        - max_depth: depth limit (0..20).
        - max_nodes: maximum node count to return (1..500).
        - max_edges: maximum edge count to return (1..2000).

        Cycle-safe via visited sets. Queries are batched per frontier depth level
        using (owner_id, source_concept_id) or (owner_id, target_concept_id) indexes.
        SQL fetches are bounded by remaining edge budget + 1.
        Returned edges reference returned nodes only.
        truncated is True when eligible unseen work was excluded by bounds.
        """
        # Validate inputs before any queries
        if not isinstance(start_id, UUID):
            try:
                start_id = UUID(str(start_id))
            except Exception as e:
                raise ValueError(f"Invalid start_id: {start_id}") from e

        if direction not in ("predecessors", "successors"):
            raise ValueError(
                f"Invalid direction: {direction!r}. Must be 'predecessors' or 'successors'"
            )

        if isinstance(max_depth, bool) or not isinstance(max_depth, int) or max_depth < 0 or max_depth > 20:
            raise ValueError("max_depth must be an integer between 0 and 20")

        if isinstance(max_nodes, bool) or not isinstance(max_nodes, int) or max_nodes < 1 or max_nodes > 500:
            raise ValueError("max_nodes must be an integer between 1 and 500")

        if isinstance(max_edges, bool) or not isinstance(max_edges, int) or max_edges < 1 or max_edges > 2000:
            raise ValueError("max_edges must be an integer between 1 and 2000")

        validated_edge_types: list[EdgeType] = []
        for et in edge_types:
            if not isinstance(et, EdgeType):
                try:
                    et = EdgeType(et)
                except Exception as e:
                    raise ValueError(f"Invalid edge_type in edge_types: {et!r}") from e
            validated_edge_types.append(et)

        # Retrieve start node (foreign start raises GraphNotFoundError)
        stmt = (
            select(Concept.id, Concept.title)
            .where(Concept.owner_id == self.owner_id, Concept.id == start_id)
        )
        start_row = self.session.execute(stmt).one_or_none()
        if start_row is None:
            raise GraphNotFoundError(f"Start concept {start_id} not found")

        start_summary = ConceptSummary(id=start_row.id, title=start_row.title)

        visited_nodes: dict[UUID, ConceptSummary] = {start_summary.id: start_summary}
        visited_edges: dict[UUID, EdgeSummary] = {}
        truncated = False

        # If edge types filter is empty, return only start node with no edges
        if not validated_edge_types:
            return TraversalResult(nodes=[start_summary], edges=[], truncated=False)

        # Set up directional column references
        if direction == "predecessors":
            frontier_col = ConceptEdge.target_concept_id
            neighbor_col = ConceptEdge.source_concept_id
        else:
            frontier_col = ConceptEdge.source_concept_id
            neighbor_col = ConceptEdge.target_concept_id

        # If max_depth == 0, check if start node has eligible outgoing edges
        if max_depth == 0:
            check_stmt = (
                select(neighbor_col)
                .where(
                    ConceptEdge.owner_id == self.owner_id,
                    frontier_col == start_id,
                    ConceptEdge.edge_type.in_(validated_edge_types),
                    neighbor_col != start_id,
                )
                .limit(1)
            )
            if self.session.execute(check_stmt).first() is not None:
                truncated = True
            return TraversalResult(nodes=[start_summary], edges=[], truncated=truncated)

        # If max_nodes == 1, start node exhausts the node budget
        if max_nodes == 1:
            check_stmt = (
                select(neighbor_col)
                .where(
                    ConceptEdge.owner_id == self.owner_id,
                    frontier_col == start_id,
                    ConceptEdge.edge_type.in_(validated_edge_types),
                    neighbor_col != start_id,
                )
                .limit(1)
            )
            if self.session.execute(check_stmt).first() is not None:
                truncated = True
            return TraversalResult(nodes=[start_summary], edges=[], truncated=truncated)

        current_frontier: list[UUID] = [start_id]
        current_depth = 0

        while current_frontier and current_depth < max_depth:
            remaining_edge_budget = max_edges - len(visited_edges)
            if remaining_edge_budget <= 0:
                # No edge budget left; check if any eligible edges exist from frontier
                check_stmt = (
                    select(neighbor_col)
                    .where(
                        ConceptEdge.owner_id == self.owner_id,
                        frontier_col.in_(current_frontier),
                        ConceptEdge.edge_type.in_(validated_edge_types),
                    )
                    .limit(1)
                )
                if self.session.execute(check_stmt).first() is not None:
                    truncated = True
                break

            # Batched edge query bounded by remaining edge budget + 1
            fetch_limit = remaining_edge_budget + 1
            edge_stmt = (
                select(
                    ConceptEdge.id,
                    ConceptEdge.source_concept_id,
                    ConceptEdge.target_concept_id,
                    ConceptEdge.edge_type,
                )
                .where(
                    ConceptEdge.owner_id == self.owner_id,
                    frontier_col.in_(current_frontier),
                    ConceptEdge.edge_type.in_(validated_edge_types),
                )
                .order_by(
                    frontier_col.asc(),
                    neighbor_col.asc(),
                    ConceptEdge.edge_type.asc(),
                    ConceptEdge.id.asc(),
                )
                .limit(fetch_limit)
            )
            edge_rows = self.session.execute(edge_stmt).all()

            if len(edge_rows) > remaining_edge_budget:
                truncated = True
                usable_edge_rows = edge_rows[:remaining_edge_budget]
            else:
                usable_edge_rows = edge_rows

            if not usable_edge_rows:
                # No edges found from current frontier
                break

            # Identify unseen neighbor nodes from usable edges
            candidate_unseen_neighbors: set[UUID] = set()
            for r in usable_edge_rows:
                nbr = r.source_concept_id if direction == "predecessors" else r.target_concept_id
                if nbr not in visited_nodes:
                    candidate_unseen_neighbors.add(nbr)

            sorted_candidates = sorted(candidate_unseen_neighbors)
            remaining_node_budget = max_nodes - len(visited_nodes)

            if len(sorted_candidates) > remaining_node_budget:
                truncated = True
                admitted_new_neighbors = sorted_candidates[:remaining_node_budget]
                excluded_neighbors = set(sorted_candidates[remaining_node_budget:])
            else:
                admitted_new_neighbors = sorted_candidates
                excluded_neighbors = set()

            # Batch fetch concept details for admitted new neighbors
            if admitted_new_neighbors:
                concept_stmt = (
                    select(Concept.id, Concept.title)
                    .where(
                        Concept.owner_id == self.owner_id,
                        Concept.id.in_(admitted_new_neighbors),
                    )
                    .order_by(Concept.id.asc())
                )
                for cr in self.session.execute(concept_stmt).all():
                    visited_nodes[cr.id] = ConceptSummary(id=cr.id, title=cr.title)

            # Record usable edges, ensuring returned edges only reference returned nodes
            for r in usable_edge_rows:
                nbr = r.source_concept_id if direction == "predecessors" else r.target_concept_id
                if nbr in excluded_neighbors or nbr not in visited_nodes:
                    truncated = True
                    continue
                if r.id not in visited_edges:
                    if len(visited_edges) < max_edges:
                        visited_edges[r.id] = EdgeSummary(
                            id=r.id,
                            source_concept_id=r.source_concept_id,
                            target_concept_id=r.target_concept_id,
                            edge_type=r.edge_type,
                        )
                    else:
                        truncated = True

            # Advance BFS frontier to newly admitted nodes
            current_frontier = [nid for nid in admitted_new_neighbors if nid in visited_nodes]
            current_depth += 1

            # When reaching max_depth, check if eligible unseen work is excluded by depth bound
            if current_depth == max_depth and current_frontier and not truncated:
                check_stmt = (
                    select(neighbor_col)
                    .where(
                        ConceptEdge.owner_id == self.owner_id,
                        frontier_col.in_(current_frontier),
                        ConceptEdge.edge_type.in_(validated_edge_types),
                    )
                    .limit(1)
                )
                if self.session.execute(check_stmt).first() is not None:
                    truncated = True
                break

        return TraversalResult(
            nodes=list(visited_nodes.values()),
            edges=list(visited_edges.values()),
            truncated=truncated,
        )
