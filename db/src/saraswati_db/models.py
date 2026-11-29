"""SQLAlchemy models for Saraswati schema foundation."""

import enum
import uuid
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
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
    agent_jobs: Mapped[list["AgentJob"]] = relationship(
        "AgentJob", back_populates="owner", cascade="all, delete-orphan"
    )
    documents: Mapped[list["Document"]] = relationship(
        "Document", back_populates="owner", cascade="all, delete-orphan"
    )
    document_extraction_jobs: Mapped[list["DocumentExtractionJob"]] = relationship(
        "DocumentExtractionJob",
        back_populates="owner",
        cascade="all, delete-orphan",
        foreign_keys="[DocumentExtractionJob.owner_id]",
    )
    document_chunks: Mapped[list["DocumentChunk"]] = relationship(
        "DocumentChunk",
        back_populates="owner",
        cascade="all, delete-orphan",
        foreign_keys="[DocumentChunk.owner_id]",
    )
    artifacts: Mapped[list["Artifact"]] = relationship(
        "Artifact",
        back_populates="owner",
        cascade="all, delete-orphan",
        foreign_keys="[Artifact.owner_id]",
    )
    agent_shared_states: Mapped[list["AgentSharedState"]] = relationship(
        "AgentSharedState",
        back_populates="owner",
        cascade="all, delete-orphan",
        foreign_keys="[AgentSharedState.owner_id]",
    )
    agent_messages: Mapped[list["AgentMessage"]] = relationship(
        "AgentMessage",
        back_populates="owner",
        cascade="all, delete-orphan",
        foreign_keys="[AgentMessage.owner_id]",
    )
    planning_job_states: Mapped[list["PlanningJobState"]] = relationship(
        "PlanningJobState",
        back_populates="owner",
        cascade="all, delete-orphan",
        foreign_keys="[PlanningJobState.owner_id]",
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


class AgentRole(str, enum.Enum):
    """Supported learning agent roles."""
    PLANNER = "planner"
    PROBER = "prober"
    TEACHER = "teacher"
    ASSESSOR = "assessor"


class AgentJobStatus(str, enum.Enum):
    """Lifecycle statuses for learning agent jobs."""
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class AgentJob(Base):
    """Owner-scoped bounded learning agent job record."""
    __tablename__ = "agent_jobs"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    owner_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=AgentJobStatus.QUEUED.value,
        server_default=text("'queued'"),
    )
    max_turns: Mapped[int] = mapped_column(Integer, nullable=False)
    max_requested_output_tokens: Mapped[int] = mapped_column(Integer, nullable=False)
    turns_reserved: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    requested_output_tokens_reserved: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    cancel_requested: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    result_metadata: Mapped[Optional[dict[str, Any]]] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )
    error_code: Mapped[Optional[str]] = mapped_column(
        String(64), nullable=True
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
    started_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    finished_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    owner: Mapped["User"] = relationship("User", back_populates="agent_jobs")
    planning_state: Mapped[Optional["PlanningJobState"]] = relationship(
        "PlanningJobState",
        back_populates="job",
        uselist=False,
        cascade="all, delete-orphan",
        foreign_keys="[PlanningJobState.job_id]",
        primaryjoin="PlanningJobState.job_id == AgentJob.id",
    )

    __table_args__ = (
        UniqueConstraint("owner_id", "id", name="uq_agent_jobs_owner_id_id"),
        CheckConstraint(
            "role IN ('planner', 'prober', 'teacher', 'assessor')",
            name="ck_agent_jobs_role",
        ),
        CheckConstraint(
            "status IN ('queued', 'running', 'completed', 'failed', 'cancelled')",
            name="ck_agent_jobs_status",
        ),
        CheckConstraint(
            "max_turns >= 1 AND max_turns <= 10000",
            name="ck_agent_jobs_max_turns_range",
        ),
        CheckConstraint(
            "max_requested_output_tokens >= 1 AND max_requested_output_tokens <= 10000000",
            name="ck_agent_jobs_max_requested_output_tokens_range",
        ),
        CheckConstraint(
            "turns_reserved >= 0 AND turns_reserved <= max_turns",
            name="ck_agent_jobs_turns_reserved_range",
        ),
        CheckConstraint(
            "requested_output_tokens_reserved >= turns_reserved AND requested_output_tokens_reserved <= max_requested_output_tokens",
            name="ck_agent_jobs_requested_output_tokens_reserved_range",
        ),
        CheckConstraint(
            "finished_at IS NULL OR started_at IS NULL OR finished_at >= started_at",
            name="ck_agent_jobs_finished_at_after_started_at",
        ),
        CheckConstraint(
            "error_code IS NULL OR error_code ~ '^[a-z0-9_.-]{1,64}$'",
            name="ck_agent_jobs_error_code_format",
        ),
        CheckConstraint(
            "result_metadata IS NULL OR jsonb_typeof(result_metadata) IN ('object', 'null')",
            name="ck_agent_jobs_result_metadata_object",
        ),
        Index("ix_agent_jobs_owner_id", "owner_id"),
        Index("ix_agent_jobs_owner_status", "owner_id", "status"),
        Index("ix_agent_jobs_owner_created_at", "owner_id", "created_at"),
    )

    @property
    def result(self) -> Optional[dict[str, Any]]:
        return self.result_metadata


class Document(Base):
    """Owner-scoped uploaded-document metadata record."""
    __tablename__ = "documents"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    owner_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    display_name: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )
    media_type: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
    )
    byte_size: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
    )
    sha256_digest: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
    )
    storage_key: Mapped[str] = mapped_column(
        String(1024),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    owner: Mapped["User"] = relationship("User", back_populates="documents")
    extraction_jobs: Mapped[list["DocumentExtractionJob"]] = relationship(
        "DocumentExtractionJob",
        back_populates="document",
        cascade="all, delete-orphan",
        foreign_keys="[DocumentExtractionJob.document_id]",
    )
    chunks: Mapped[list["DocumentChunk"]] = relationship(
        "DocumentChunk",
        back_populates="document",
        cascade="all, delete-orphan",
        foreign_keys="[DocumentChunk.document_id]",
    )

    __table_args__ = (
        UniqueConstraint("owner_id", "id", name="uq_documents_owner_id_id"),
        UniqueConstraint("owner_id", "display_name", name="uq_documents_owner_id_display_name"),
        CheckConstraint(
            "media_type IN ('application/pdf', 'text/plain', 'text/markdown')",
            name="ck_documents_media_type",
        ),
        CheckConstraint(
            "byte_size >= 1 AND byte_size <= 9223372036854775807",
            name="ck_documents_byte_size_range",
        ),
        CheckConstraint(
            "sha256_digest ~ '^[a-f0-9]{64}$'",
            name="ck_documents_sha256_digest_format",
        ),
        CheckConstraint(
            "length(display_name) >= 1 AND length(display_name) <= 255",
            name="ck_documents_display_name_length",
        ),
        CheckConstraint(
            "length(storage_key) >= 1 AND length(storage_key) <= 1024",
            name="ck_documents_storage_key_length",
        ),
        CheckConstraint(
            "display_name !~ '[[:cntrl:]]' "
            "AND display_name !~ '[[:space:]]$' "
            "AND display_name !~ '^[[:space:]]' "
            "AND display_name !~ '^[.]' "
            "AND display_name !~ '[.]$' "
            "AND display_name !~ '[/\\\\:*?\"<>|]'",
            name="ck_documents_display_name_safe",
        ),
        CheckConstraint(
            "storage_key !~ '[[:cntrl:][:space:]]' "
            "AND storage_key !~ '(^|/|\\\\)[.][.]($|/|\\\\)' "
            "AND storage_key !~ '(^[/\\\\])|([/\\\\]$)'",
            name="ck_documents_storage_key_safe",
        ),
        Index("ix_documents_owner_id", "owner_id"),
        Index("ix_documents_owner_created_at", "owner_id", "created_at"),
    )


class DocumentExtractionJobStatus(str, enum.Enum):
    """Lifecycle statuses for document extraction jobs."""
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class DocumentExtractionJob(Base):
    """Owner-scoped bounded document extraction job record."""
    __tablename__ = "document_extraction_jobs"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    owner_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("documents.id", ondelete="CASCADE"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=DocumentExtractionJobStatus.QUEUED.value,
        server_default=text("'queued'"),
    )
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    max_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=3, server_default=text("3")
    )
    total_chunks: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    job_metadata: Mapped[Optional[dict[str, Any]]] = mapped_column(
        "metadata", JSONB(none_as_null=True), nullable=True
    )
    error_code: Mapped[Optional[str]] = mapped_column(
        String(64), nullable=True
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
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    started_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    completed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    owner: Mapped["User"] = relationship(
        "User",
        back_populates="document_extraction_jobs",
        foreign_keys=[owner_id],
    )
    document: Mapped["Document"] = relationship(
        "Document",
        back_populates="extraction_jobs",
        foreign_keys=[document_id],
    )
    chunks: Mapped[list["DocumentChunk"]] = relationship(
        "DocumentChunk",
        back_populates="job",
        cascade="all, delete-orphan",
        foreign_keys="[DocumentChunk.job_id]",
    )

    __table_args__ = (
        UniqueConstraint("owner_id", "id", name="uq_document_extraction_jobs_owner_id_id"),
        CheckConstraint(
            "status IN ('queued', 'running', 'completed', 'failed', 'cancelled')",
            name="ck_document_extraction_jobs_status",
        ),
        CheckConstraint(
            "attempts >= 0 AND attempts <= max_attempts",
            name="ck_document_extraction_jobs_attempts_range",
        ),
        CheckConstraint(
            "max_attempts >= 1 AND max_attempts <= 100",
            name="ck_document_extraction_jobs_max_attempts_range",
        ),
        CheckConstraint(
            "total_chunks >= 0 AND total_chunks <= 100000",
            name="ck_document_extraction_jobs_total_chunks_range",
        ),
        CheckConstraint(
            "started_at IS NULL OR started_at >= requested_at",
            name="ck_document_extraction_jobs_started_at_after_requested_at",
        ),
        CheckConstraint(
            "completed_at IS NULL OR completed_at >= requested_at",
            name="ck_document_extraction_jobs_completed_at_after_requested_at",
        ),
        CheckConstraint(
            "completed_at IS NULL OR started_at IS NULL OR completed_at >= started_at",
            name="ck_document_extraction_jobs_completed_at_after_started_at",
        ),
        CheckConstraint(
            "error_code IS NULL OR error_code ~ '^[a-z0-9_.-]{1,64}$'",
            name="ck_document_extraction_jobs_error_code_format",
        ),
        CheckConstraint(
            "metadata IS NULL OR jsonb_typeof(metadata) IN ('object', 'null')",
            name="ck_document_extraction_jobs_metadata_object",
        ),
        Index("ix_document_extraction_jobs_owner_id", "owner_id"),
        Index("ix_document_extraction_jobs_document_id", "document_id"),
        Index("ix_document_extraction_jobs_owner_doc", "owner_id", "document_id"),
        Index("ix_document_extraction_jobs_owner_status", "owner_id", "status"),
        Index("ix_document_extraction_jobs_owner_created_at", "owner_id", "created_at"),
        Index("ix_document_extraction_jobs_owner_requested_at", "owner_id", "requested_at"),
    )

    @property
    def chunk_count(self) -> int:
        return self.total_chunks


class DocumentChunk(Base):
    """Owner-scoped immutable extracted document chunk record."""
    __tablename__ = "document_chunks"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    owner_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("documents.id", ondelete="CASCADE"),
        nullable=False,
    )
    job_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("document_extraction_jobs.id", ondelete="CASCADE"),
        nullable=False,
    )
    sequence_number: Mapped[int] = mapped_column(
        Integer, nullable=False
    )
    text: Mapped[str] = mapped_column(
        Text, nullable=False
    )
    page_number: Mapped[Optional[int]] = mapped_column(
        Integer, nullable=True
    )
    section: Mapped[Optional[str]] = mapped_column(
        String(500), nullable=True
    )
    start_char: Mapped[Optional[int]] = mapped_column(
        Integer, nullable=True
    )
    end_char: Mapped[Optional[int]] = mapped_column(
        Integer, nullable=True
    )
    citation_id: Mapped[str] = mapped_column(
        String(255), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    job: Mapped["DocumentExtractionJob"] = relationship(
        "DocumentExtractionJob",
        back_populates="chunks",
        foreign_keys=[job_id],
    )
    document: Mapped["Document"] = relationship(
        "Document",
        back_populates="chunks",
        foreign_keys=[document_id],
    )
    owner: Mapped["User"] = relationship(
        "User",
        back_populates="document_chunks",
        foreign_keys=[owner_id],
    )

    __table_args__ = (
        UniqueConstraint("owner_id", "id", name="uq_document_chunks_owner_id_id"),
        UniqueConstraint("job_id", "sequence_number", name="uq_document_chunks_job_sequence"),
        UniqueConstraint("job_id", "citation_id", name="uq_document_chunks_job_citation_id"),
        CheckConstraint(
            "sequence_number >= 0 AND sequence_number <= 1000000",
            name="ck_document_chunks_sequence_range",
        ),
        CheckConstraint(
            "length(text) >= 1 AND length(text) <= 65536",
            name="ck_document_chunks_text_length",
        ),
        CheckConstraint(
            "text !~ '^[[:space:]]*$'",
            name="ck_document_chunks_text_non_empty",
        ),
        CheckConstraint(
            "page_number IS NULL OR (page_number >= 1 AND page_number <= 100000)",
            name="ck_document_chunks_page_number",
        ),
        CheckConstraint(
            "section IS NULL OR (length(section) >= 1 AND length(section) <= 500)",
            name="ck_document_chunks_section_length",
        ),
        CheckConstraint(
            "(start_char IS NULL AND end_char IS NULL) OR (start_char >= 0 AND end_char >= start_char)",
            name="ck_document_chunks_char_locators",
        ),
        CheckConstraint(
            "length(citation_id) >= 1 AND length(citation_id) <= 255 AND citation_id !~ '[[:cntrl:][:space:]]'",
            name="ck_document_chunks_citation_id_format",
        ),
        Index("ix_document_chunks_owner_id", "owner_id"),
        Index("ix_document_chunks_document_id", "document_id"),
        Index("ix_document_chunks_job_id", "job_id"),
        Index("ix_document_chunks_job_seq", "job_id", "sequence_number"),
        Index("ix_document_chunks_job_citation", "job_id", "citation_id"),
        Index("ix_document_chunks_owner_doc", "owner_id", "document_id"),
    )

    @property
    def chunk_index(self) -> int:
        return self.sequence_number

    @property
    def sequence(self) -> int:
        return self.sequence_number

    @property
    def text_content(self) -> str:
        return self.text


ExtractedDocumentChunk = DocumentChunk


class ArtifactSourceType(str, enum.Enum):
    """Artifact origin discriminator."""
    GENERATED = "generated"
    UPLOADED = "uploaded"


class ArtifactKind(str, enum.Enum):
    """Supported artifact categories."""
    DOCUMENT = "document"
    DIAGRAM = "diagram"
    DEMONSTRATION = "demonstration"
    VISUALIZATION = "visualization"
    EXERCISE = "exercise"
    NOTES = "notes"
    INTERACTIVE_DEMONSTRATION = "interactive_demonstration"
    ANIMATED_VISUALIZATION = "animated_visualization"
    CODE = "code"


class Artifact(Base):
    """Owner-scoped versioned learning artifact metadata record."""
    __tablename__ = "artifacts"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    owner_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    artifact_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
        default=uuid.uuid4,
    )
    version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default=text("1"),
    )
    concept_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        nullable=True,
    )
    session_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        nullable=True,
    )
    lesson_plan_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        nullable=True,
    )
    artifact_kind: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
    )
    media_type: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
    )
    byte_size: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
    )
    sha256_digest: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
    )
    storage_key: Mapped[str] = mapped_column(
        String(1024),
        nullable=False,
    )
    source_type: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=ArtifactSourceType.GENERATED.value,
        server_default=text("'generated'"),
    )
    source_citation_ids: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'"),
    )
    artifact_metadata: Mapped[Optional[dict[str, Any]]] = mapped_column(
        "metadata",
        JSONB(none_as_null=True),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    owner: Mapped["User"] = relationship(
        "User",
        back_populates="artifacts",
        foreign_keys=[owner_id],
    )
    concept: Mapped[Optional["Concept"]] = relationship(
        "Concept",
        foreign_keys=[concept_id],
    )
    lesson_plan: Mapped[Optional["LessonPlan"]] = relationship(
        "LessonPlan",
        foreign_keys=[lesson_plan_id],
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["owner_id", "concept_id"],
            ["concepts.owner_id", "concepts.id"],
            name="fk_artifacts_concept",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["owner_id", "lesson_plan_id"],
            ["lesson_plans.owner_id", "lesson_plans.id"],
            name="fk_artifacts_lesson_plan",
            ondelete="CASCADE",
        ),
        UniqueConstraint("owner_id", "id", name="uq_artifacts_owner_id_id"),
        UniqueConstraint("owner_id", "artifact_id", "version", name="uq_artifacts_owner_artifact_version"),
        CheckConstraint(
            "version >= 1 AND version <= 1000000",
            name="ck_artifacts_version_range",
        ),
        CheckConstraint(
            "artifact_kind IN ('document', 'diagram', 'demonstration', 'visualization', 'exercise', 'notes', 'interactive_demonstration', 'animated_visualization', 'code')",
            name="ck_artifacts_artifact_kind",
        ),
        CheckConstraint(
            "media_type IN ('application/pdf', 'text/plain', 'text/markdown', 'text/html', 'application/json', 'image/svg+xml', 'image/png', 'image/jpeg', 'image/webp')",
            name="ck_artifacts_media_type",
        ),
        CheckConstraint(
            "byte_size >= 1 AND byte_size <= 9223372036854775807",
            name="ck_artifacts_byte_size_range",
        ),
        CheckConstraint(
            "sha256_digest ~ '^[a-f0-9]{64}$'",
            name="ck_artifacts_sha256_digest_format",
        ),
        CheckConstraint(
            "length(storage_key) >= 1 AND length(storage_key) <= 1024",
            name="ck_artifacts_storage_key_length",
        ),
        CheckConstraint(
            "storage_key !~ '[[:cntrl:][:space:]]' "
            "AND storage_key !~ '(^|/|\\\\)[.][.]($|/|\\\\)' "
            "AND storage_key !~ '(^[/\\\\])|([/\\\\]$)'",
            name="ck_artifacts_storage_key_safe",
        ),
        CheckConstraint(
            "source_type IN ('generated', 'uploaded')",
            name="ck_artifacts_source_type",
        ),
        CheckConstraint(
            "jsonb_typeof(source_citation_ids) = 'array'",
            name="ck_artifacts_source_citation_ids_array",
        ),
        CheckConstraint(
            "metadata IS NULL OR jsonb_typeof(metadata) IN ('object', 'null')",
            name="ck_artifacts_metadata_object",
        ),
        Index("ix_artifacts_owner_id", "owner_id"),
        Index("ix_artifacts_owner_artifact_id", "owner_id", "artifact_id"),
        Index("ix_artifacts_owner_artifact_version", "owner_id", "artifact_id", "version"),
        Index("ix_artifacts_owner_concept_id", "owner_id", "concept_id"),
        Index("ix_artifacts_owner_session_id", "owner_id", "session_id"),
        Index("ix_artifacts_owner_created_at", "owner_id", "created_at"),
        Index("ix_artifacts_owner_kind", "owner_id", "artifact_kind"),
    )

    @property
    def kind(self) -> str:
        return self.artifact_kind

    @property
    def digest(self) -> str:
        return self.sha256_digest

    @property
    def citation_ids(self) -> list[str]:
        return self.source_citation_ids

    @property
    def provenance(self) -> list[str]:
        return self.source_citation_ids

    @property
    def is_generated(self) -> bool:
        return self.source_type == ArtifactSourceType.GENERATED.value

    @property
    def is_uploaded(self) -> bool:
        return self.source_type == ArtifactSourceType.UPLOADED.value

    @property
    def lesson_id(self) -> Optional[uuid.UUID]:
        return self.lesson_plan_id


class AgentMessageStatus(str, enum.Enum):
    """Lifecycle statuses for inter-agent messages."""
    PENDING = "pending"
    UNREAD = "unread"
    READ = "read"
    ACKNOWLEDGED = "acknowledged"
    ARCHIVED = "archived"


class AgentSharedState(Base):
    """Owner-scoped versioned runtime agent shared state and node observations."""
    __tablename__ = "agent_shared_states"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    owner_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    concept_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    job_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    state_key: Mapped[str] = mapped_column(
        String(64), nullable=False, default="default", server_default=text("'default'")
    )
    version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
    observation_type: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="observation",
        server_default=text("'observation'"),
    )
    summary: Mapped[str] = mapped_column(String(1024), nullable=False)
    state_reference: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'")
    )
    state_metadata: Mapped[Optional[dict[str, Any]]] = mapped_column(
        "metadata", JSONB(none_as_null=True), nullable=True
    )
    history: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'")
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

    owner: Mapped["User"] = relationship(
        "User", back_populates="agent_shared_states", foreign_keys=[owner_id]
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["owner_id", "concept_id"],
            ["concepts.owner_id", "concepts.id"],
            name="fk_agent_shared_states_concept",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["owner_id", "job_id"],
            ["agent_jobs.owner_id", "agent_jobs.id"],
            name="fk_agent_shared_states_job",
            ondelete="CASCADE",
        ),
        UniqueConstraint("owner_id", "id", name="uq_agent_shared_states_owner_id_id"),
        UniqueConstraint(
            "owner_id",
            "concept_id",
            "state_key",
            name="uq_agent_shared_states_owner_concept_key",
        ),
        CheckConstraint(
            "version >= 1 AND version <= 1000000",
            name="ck_agent_shared_states_version_range",
        ),
        CheckConstraint(
            "observation_type IN ('observation', 'misconception', 'prerequisite_gap', 'mastery_signal', 'reasoning_summary', 'recommendation')",
            name="ck_agent_shared_states_observation_type",
        ),
        CheckConstraint(
            "length(summary) >= 1 AND length(summary) <= 1024",
            name="ck_agent_shared_states_summary_length",
        ),
        CheckConstraint(
            "length(state_key) >= 1 AND length(state_key) <= 64 AND state_key ~ '^[a-z0-9_.-]+$'",
            name="ck_agent_shared_states_state_key_format",
        ),
        CheckConstraint(
            "jsonb_typeof(state_reference) = 'object'",
            name="ck_agent_shared_states_state_reference_object",
        ),
        CheckConstraint(
            "jsonb_typeof(history) = 'array'",
            name="ck_agent_shared_states_history_array",
        ),
        CheckConstraint(
            "metadata IS NULL OR jsonb_typeof(metadata) IN ('object', 'null')",
            name="ck_agent_shared_states_metadata_object",
        ),
        Index("ix_agent_shared_states_owner_id", "owner_id"),
        Index("ix_agent_shared_states_owner_concept", "owner_id", "concept_id"),
        Index("ix_agent_shared_states_owner_job", "owner_id", "job_id"),
        Index("ix_agent_shared_states_owner_updated_at", "owner_id", "updated_at"),
    )


class AgentMessage(Base):
    """Owner-scoped bounded inter-agent communication message."""
    __tablename__ = "agent_messages"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    owner_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    sender_job_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    sender_role: Mapped[str] = mapped_column(String(32), nullable=False)
    recipient_role: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    recipient_job_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), nullable=True)
    concept_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), nullable=True)
    state_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), nullable=True)
    message_type: Mapped[str] = mapped_column(
        String(32), nullable=False, default="observation", server_default=text("'observation'")
    )
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="unread", server_default=text("'unread'")
    )
    summary: Mapped[str] = mapped_column(String(1024), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'")
    )
    message_metadata: Mapped[Optional[dict[str, Any]]] = mapped_column(
        "metadata", JSONB(none_as_null=True), nullable=True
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

    owner: Mapped["User"] = relationship(
        "User", back_populates="agent_messages", foreign_keys=[owner_id]
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["owner_id", "sender_job_id"],
            ["agent_jobs.owner_id", "agent_jobs.id"],
            name="fk_agent_messages_sender_job",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["owner_id", "recipient_job_id"],
            ["agent_jobs.owner_id", "agent_jobs.id"],
            name="fk_agent_messages_recipient_job",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["owner_id", "concept_id"],
            ["concepts.owner_id", "concepts.id"],
            name="fk_agent_messages_concept",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["owner_id", "state_id"],
            ["agent_shared_states.owner_id", "agent_shared_states.id"],
            name="fk_agent_messages_state",
            ondelete="CASCADE",
        ),
        UniqueConstraint("owner_id", "id", name="uq_agent_messages_owner_id_id"),
        CheckConstraint(
            "sender_role IN ('planner', 'prober', 'teacher', 'assessor')",
            name="ck_agent_messages_sender_role",
        ),
        CheckConstraint(
            "recipient_role IS NULL OR recipient_role IN ('planner', 'prober', 'teacher', 'assessor', 'all')",
            name="ck_agent_messages_recipient_role",
        ),
        CheckConstraint(
            "recipient_role IS NOT NULL OR recipient_job_id IS NOT NULL",
            name="ck_agent_messages_has_recipient",
        ),
        CheckConstraint(
            "status IN ('pending', 'unread', 'read', 'acknowledged', 'archived')",
            name="ck_agent_messages_status",
        ),
        CheckConstraint(
            "message_type IN ('observation', 'query', 'response', 'handoff', 'coordination')",
            name="ck_agent_messages_message_type",
        ),
        CheckConstraint(
            "length(summary) >= 1 AND length(summary) <= 1024",
            name="ck_agent_messages_summary_length",
        ),
        CheckConstraint(
            "jsonb_typeof(payload) = 'object'",
            name="ck_agent_messages_payload_object",
        ),
        CheckConstraint(
            "metadata IS NULL OR jsonb_typeof(metadata) IN ('object', 'null')",
            name="ck_agent_messages_metadata_object",
        ),
        Index("ix_agent_messages_owner_id", "owner_id"),
        Index("ix_agent_messages_owner_recipient_role", "owner_id", "recipient_role"),
        Index("ix_agent_messages_owner_recipient_job", "owner_id", "recipient_job_id"),
        Index("ix_agent_messages_owner_sender_job", "owner_id", "sender_job_id"),
        Index("ix_agent_messages_owner_status", "owner_id", "status"),
        Index("ix_agent_messages_owner_concept_id", "owner_id", "concept_id"),
        Index("ix_agent_messages_owner_created_at", "owner_id", "created_at"),
    )


class PlanningJobState(Base):
    """Owner-scoped durable planning job state and checkpoint record."""
    __tablename__ = "planning_job_states"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    owner_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    job_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
    )
    version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
    schema_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="queued",
        server_default=text("'queued'"),
    )
    current_stage: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="target_resolution",
        server_default=text("'target_resolution'"),
    )
    topic: Mapped[str] = mapped_column(String(512), nullable=False)
    target_concept_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), nullable=True
    )
    target_concept_key: Mapped[Optional[str]] = mapped_column(
        String(128), nullable=True
    )
    target_concept_title: Mapped[Optional[str]] = mapped_column(
        String(256), nullable=True
    )
    stop_reason: Mapped[Optional[str]] = mapped_column(
        String(64), nullable=True
    )
    error_code: Mapped[Optional[str]] = mapped_column(
        String(64), nullable=True
    )
    error_message: Mapped[Optional[str]] = mapped_column(
        String(256), nullable=True
    )
    progress: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'")
    )
    checkpoint_data: Mapped[Optional[dict[str, Any]]] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )
    serialized_state: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True
    )
    planning_metadata: Mapped[Optional[dict[str, Any]]] = mapped_column(
        JSONB(none_as_null=True), nullable=True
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

    owner: Mapped["User"] = relationship(
        "User",
        back_populates="planning_job_states",
        foreign_keys=[owner_id],
    )
    job: Mapped["AgentJob"] = relationship(
        "AgentJob",
        back_populates="planning_state",
        foreign_keys=[job_id],
        primaryjoin="PlanningJobState.job_id == AgentJob.id",
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["owner_id", "job_id"],
            ["agent_jobs.owner_id", "agent_jobs.id"],
            name="fk_planning_job_states_job",
            ondelete="CASCADE",
        ),
        UniqueConstraint("owner_id", "id", name="uq_planning_job_states_owner_id_id"),
        UniqueConstraint("owner_id", "job_id", name="uq_planning_job_states_owner_job"),
        UniqueConstraint("job_id", name="uq_planning_job_states_job_id"),
        CheckConstraint(
            "version >= 1 AND version <= 1000000",
            name="ck_planning_job_states_version_range",
        ),
        CheckConstraint(
            "schema_version = 1",
            name="ck_planning_job_states_schema_version",
        ),
        CheckConstraint(
            "status IN ('queued', 'running', 'paused', 'completed', 'failed', 'cancelled')",
            name="ck_planning_job_states_status",
        ),
        CheckConstraint(
            "current_stage IN ('target_resolution', 'frontier_expansion', 'knowledge_boundary', 'pruning', 'finalization')",
            name="ck_planning_job_states_stage",
        ),
        CheckConstraint(
            "length(topic) >= 1 AND length(topic) <= 512",
            name="ck_planning_job_states_topic_length",
        ),
        CheckConstraint(
            "target_concept_title IS NULL OR (length(target_concept_title) >= 1 AND length(target_concept_title) <= 256)",
            name="ck_planning_job_states_title_length",
        ),
        CheckConstraint(
            "error_code IS NULL OR error_code ~ '^[a-z0-9_.-]{1,64}$'",
            name="ck_planning_job_states_error_code",
        ),
        CheckConstraint(
            "error_message IS NULL OR length(error_message) <= 256",
            name="ck_planning_job_states_error_msg",
        ),
        CheckConstraint(
            "jsonb_typeof(progress) = 'object'",
            name="ck_planning_job_states_progress_object",
        ),
        CheckConstraint(
            "checkpoint_data IS NULL OR jsonb_typeof(checkpoint_data) IN ('object', 'null')",
            name="ck_planning_job_states_checkpoint_object",
        ),
        CheckConstraint(
            "planning_metadata IS NULL OR jsonb_typeof(planning_metadata) IN ('object', 'null')",
            name="ck_planning_job_states_metadata_object",
        ),
        CheckConstraint(
            "serialized_state IS NULL OR length(serialized_state) <= 65536",
            name="ck_planning_job_states_serialized_length",
        ),
        Index("ix_planning_job_states_owner_id", "owner_id"),
        Index("ix_planning_job_states_owner_job", "owner_id", "job_id"),
        Index("ix_planning_job_states_owner_status", "owner_id", "status"),
        Index("ix_planning_job_states_owner_created_at", "owner_id", "created_at"),
        Index("ix_planning_job_states_owner_updated_at", "owner_id", "updated_at"),
    )


class TeachingSession(Base):
    """Owner-scoped bounded teaching session and its validated checkpoint."""
    __tablename__ = "teaching_sessions"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    owner_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    plan_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
    schema_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    state_json: Mapped[str] = mapped_column(Text, nullable=False)
    checkpoint_data: Mapped[Optional[dict[str, Any]]] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )
    session_metadata: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'")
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
            ["owner_id", "plan_id"],
            ["lesson_plans.owner_id", "lesson_plans.id"],
            name="fk_teaching_sessions_plan",
            ondelete="CASCADE",
        ),
        UniqueConstraint("owner_id", "id", name="uq_teaching_sessions_owner_id_id"),
        CheckConstraint(
            "version >= 1 AND version <= 1000000",
            name="ck_teaching_sessions_version_range",
        ),
        CheckConstraint(
            "schema_version = 1",
            name="ck_teaching_sessions_schema_version",
        ),
        CheckConstraint(
            "status IN ('active', 'paused', 'completed', 'cancelled', 'failed')",
            name="ck_teaching_sessions_status",
        ),
        CheckConstraint(
            "length(state_json) >= 1 AND length(state_json) <= 262144",
            name="ck_teaching_sessions_state_size",
        ),
        CheckConstraint(
            "checkpoint_data IS NULL OR jsonb_typeof(checkpoint_data) = 'object'",
            name="ck_teaching_sessions_checkpoint_object",
        ),
        CheckConstraint(
            "jsonb_typeof(session_metadata) = 'object'",
            name="ck_teaching_sessions_metadata_object",
        ),
        Index("ix_teaching_sessions_owner_id", "owner_id"),
        Index("ix_teaching_sessions_owner_plan", "owner_id", "plan_id"),
        Index("ix_teaching_sessions_owner_status", "owner_id", "status"),
        Index("ix_teaching_sessions_owner_updated_at", "owner_id", "updated_at"),
    )
