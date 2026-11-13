"""SQLAlchemy models for Saraswati schema foundation."""

import enum
import uuid
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import ENUM, JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    """Declarative base class for Saraswati database models."""
    pass


class EdgeType(str, enum.Enum):
    """Supported directed edge types between concepts."""
    PREREQUISITE_OF = "prerequisite_of"
    IMPLIES = "implies"
    DERIVED_FROM = "derived_from"
    GENERALIZES = "generalizes"
    ANALOGOUS_TO = "analogous_to"
    APPLIED_IN = "applied_in"


LEARNER_DIMENSIONS = (
    "recognition",
    "conceptual_intuition",
    "formal_derivation",
    "problem_solving",
    "retention",
)


def default_learner_dimensions() -> dict[str, dict[str, Any]]:
    """Return initial scaffold for five-dimensional learner state.

    Preserves unknown/not-applicable description and evidence states,
    avoiding single correctness/mastery scores.
    """
    return {
        dim: {
            "state": "unknown",  # "unknown", "not_applicable", "assessed"
            "description": None,
            "evidence": [],
            "last_assessed_at": None,
        }
        for dim in LEARNER_DIMENSIONS
    }


class User(Base):
    """Identity stub model for concept/plan ownership."""
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    concepts: Mapped[list["Concept"]] = relationship(
        "Concept", back_populates="owner", cascade="all, delete-orphan"
    )
    edges: Mapped[list["ConceptEdge"]] = relationship(
        "ConceptEdge", back_populates="owner", cascade="all, delete-orphan"
    )
    lesson_plans: Mapped[list["LessonPlan"]] = relationship(
        "LessonPlan", back_populates="owner", cascade="all, delete-orphan"
    )


class Concept(Base):
    """Core knowledge node owned by a user."""
    __tablename__ = "concepts"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    owner_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    owner: Mapped["User"] = relationship("User", back_populates="concepts")

    __table_args__ = (
        UniqueConstraint("owner_id", "id", name="uq_concepts_owner_id_id"),
        Index("ix_concepts_owner_id", "owner_id"),
    )


class ConceptEdge(Base):
    """Directed edge between two concepts belonging to the same owner."""
    __tablename__ = "concept_edges"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    owner_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    source_concept_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    target_concept_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    edge_type: Mapped[EdgeType] = mapped_column(
        ENUM(
            EdgeType,
            name="edge_type",
            values_callable=lambda obj: [e.value for e in obj],
            create_type=False,
        ),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    owner: Mapped["User"] = relationship("User", back_populates="edges")

    __table_args__ = (
        ForeignKeyConstraint(
            ["owner_id", "source_concept_id"],
            ["concepts.owner_id", "concepts.id"],
            name="fk_concept_edges_source_concept",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["owner_id", "target_concept_id"],
            ["concepts.owner_id", "concepts.id"],
            name="fk_concept_edges_target_concept",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "source_concept_id != target_concept_id",
            name="ck_concept_edges_no_self_loop",
        ),
        UniqueConstraint(
            "owner_id",
            "source_concept_id",
            "target_concept_id",
            "edge_type",
            name="uq_concept_edges_unique_directed",
        ),
        Index("ix_concept_edges_owner_id", "owner_id"),
        Index("ix_concept_edges_traversal_source", "owner_id", "source_concept_id"),
        Index("ix_concept_edges_traversal_target", "owner_id", "target_concept_id"),
    )


class LessonPlan(Base):
    """Lesson plan with an owner and exactly one target concept."""
    __tablename__ = "lesson_plans"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    owner_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    target_concept_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    owner: Mapped["User"] = relationship("User", back_populates="lesson_plans")
    memberships: Mapped[list["LessonPlanMembership"]] = relationship(
        "LessonPlanMembership", cascade="all, delete-orphan"
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["owner_id", "target_concept_id"],
            ["concepts.owner_id", "concepts.id"],
            name="fk_lesson_plans_target_concept",
            ondelete="CASCADE",
        ),
        UniqueConstraint("owner_id", "id", name="uq_lesson_plans_owner_id_id"),
        Index("ix_lesson_plans_owner_id", "owner_id"),
        Index("ix_lesson_plans_owner_target", "owner_id", "target_concept_id"),
    )


class LessonPlanMembership(Base):
    """Membership linking existing concepts into lesson plans.

    A concept may be a member of multiple plans (no 1-plan restriction).
    Each (plan, concept) membership pair is unique.
    """
    __tablename__ = "lesson_plan_memberships"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    owner_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    plan_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    concept_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["owner_id", "plan_id"],
            ["lesson_plans.owner_id", "lesson_plans.id"],
            name="fk_lesson_plan_memberships_plan",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["owner_id", "concept_id"],
            ["concepts.owner_id", "concepts.id"],
            name="fk_lesson_plan_memberships_concept",
            ondelete="CASCADE",
        ),
        UniqueConstraint("plan_id", "concept_id", name="uq_lesson_plan_memberships_plan_concept"),
        Index("ix_lesson_plan_memberships_owner_id", "owner_id"),
        Index("ix_lesson_plan_memberships_plan_id", "plan_id"),
        Index("ix_lesson_plan_memberships_concept_id", "concept_id"),
    )


class LearnerState(Base):
    """Multidimensional understanding model for a concept.

    Stored separately from concepts to allow lightweight graph projection
    without eagerly loading large learner payloads and evidence history.
    """
    __tablename__ = "learner_states"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    owner_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    concept_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    dimensions: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=default_learner_dimensions,
    )
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    history: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["owner_id", "concept_id"],
            ["concepts.owner_id", "concepts.id"],
            name="fk_learner_states_concept",
            ondelete="CASCADE",
        ),
        UniqueConstraint("owner_id", "concept_id", name="uq_learner_states_owner_concept"),
        CheckConstraint(
            "jsonb_typeof(dimensions) = 'object' AND "
            "(dimensions -> 'recognition') IS NOT NULL AND "
            "(dimensions -> 'conceptual_intuition') IS NOT NULL AND "
            "(dimensions -> 'formal_derivation') IS NOT NULL AND "
            "(dimensions -> 'problem_solving') IS NOT NULL AND "
            "(dimensions -> 'retention') IS NOT NULL",
            name="ck_learner_states_dimensions_keys",
        ),
        Index("ix_learner_states_owner_id", "owner_id"),
        Index("ix_learner_states_concept_id", "concept_id"),
    )
