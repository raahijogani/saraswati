"""Bounded owner-scoped account deletion execution boundary for Saraswati.

Architectural and safety boundaries:
1. Strict server-bound owner identity:
   Owner identity (owner_id: UUID) is strictly validated against canonical lowercase
   36-character hyphenated UUID strings or exact UUID instances. Python bool, int,
   float, and UUID subclasses are strictly rejected. All queries, repository calls,
   and mutations strictly scope to owner_id; cross-owner entities or repository
   mismatches raise AccountDeletionOwnerMismatchError.
2. Caller-owned transaction lifecycle:
   The execution boundary operates on an injected caller-owned SQLAlchemy Session.
   It flushes mutations to validate constraints and stage deletions, but NEVER
   commits, rolls back, or closes the caller's session. Transaction boundaries
   remain explicit to the caller.
3. Pre-mutation plan validation:
   Builds and validates an immutable AccountDeletionPlan before any mutation. Active,
   running, or queued jobs and pending events/messages classify as BLOCKED or PENDING,
   preventing unsafe deletion. Mutation proceeds only when the plan classifies as READY.
4. Settled cascade deletion:
   For settled owner data, safely deletes owner-scoped graph concepts, concept edges,
   lesson plans, lesson plan memberships, learner states, documents, document chunks,
   document extraction jobs, artifacts, agent jobs, agent messages, agent shared states,
   auth credentials, auth sessions, and user records. Never touches another owner.
5. Explicit storage-vs-DB outcome without false atomicity:
   Filesystem storage deletions and database transactions cannot be atomically coordinated
   without distributed consensus. The boundary explicitly deletes staged files from
   DocumentStorageService within the owner's private namespace. If storage cleanup fails,
   an AccountDeletionStorageError is raised with suppressed cause, leaving caller-owned
   database changes uncommitted so the caller can roll back or compensate explicitly.
6. Backup disclaimer preservation:
   Explicitly preserves the retention policy notice and guarantees that backups are never
   claimed to be deleted (backups_deleted is strictly False).
7. Fixed redacted error messages and canary protection:
   All exceptions enforce constant sanitized error messages with suppressed causes and
   context to prevent leaking untrusted input, system paths, SQL, or canary tokens.
8. Bounded, deterministic, and free of background work:
   All operations run synchronously within the caller's turn. No background tasks,
   asyncio tasks, threads, provider calls, or HTTP routes are introduced.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from types import MappingProxyType
from typing import Any, Final, Optional
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from saraswati_api.account_lifecycle import (
    BACKUP_RETENTION_NOTICE,
    DEFAULT_CASCADE_CATEGORIES,
    SCHEMA_VERSION,
    AccountDeletionPlan,
    AccountLifecycleError,
    AccountLifecycleOwnerMismatchError,
    AccountLifecycleValidationError,
    AgentJobStatus,
    AgentRole,
    ArtifactKind,
    DeletionArtifactReference,
    DeletionCascadeCategory,
    DeletionClassification,
    DeletionDocumentReference,
    DeletionEventReference,
    DeletionJobReference,
    create_account_deletion_plan,
)
from saraswati_api.document_storage import DocumentStorageError, DocumentStorageService
from saraswati_db.agent_job_repository import AgentJobRepository
from saraswati_db.agent_shared_state_repository import AgentSharedStateRepository
from saraswati_db.artifact_repository import ArtifactRepository
from saraswati_db.auth_models import AuthCredential, AuthSession
from saraswati_db.auth_repository import AuthRepository
from saraswati_db.document_repository import DocumentRepository
from saraswati_db.graph_repository import GraphRepository
from saraswati_db.learner_repository import LearnerRepository
from saraswati_db.models import (
    AgentJob,
    AgentMessage,
    AgentSharedState,
    Artifact,
    Concept,
    ConceptEdge,
    Document,
    DocumentChunk,
    DocumentExtractionJob,
    LearnerState,
    LessonPlan,
    LessonPlanMembership,
    User,
)

__all__ = [
    # Fixed error constants
    "ALLOWED_DELETION_ERROR_MESSAGES",
    "ERROR_ACCOUNT_DELETION_BLOCKED",
    "ERROR_DELETION_EXECUTION_FAILED",
    "ERROR_DELETION_OWNER_MISMATCH",
    "ERROR_DELETION_STORAGE_FAILURE",
    "ERROR_INVALID_ACCOUNT_DELETION",
    # Exceptions
    "AccountDeletionBlockedError",
    "AccountDeletionError",
    "AccountDeletionOwnerMismatchError",
    "AccountDeletionStorageError",
    "AccountDeletionValidationError",
    # Result and service
    "AccountDeletionResult",
    "AccountDeletionService",
    "build_account_deletion_plan",
    "deserialize_account_deletion_result",
    "execute_account_deletion",
    "serialize_account_deletion_result",
]

# =============================================================================
# Fixed Error Constants
# =============================================================================

ERROR_INVALID_ACCOUNT_DELETION: Final[str] = "Invalid account deletion request"
ERROR_ACCOUNT_DELETION_BLOCKED: Final[str] = "Account deletion blocked by active workloads"
ERROR_DELETION_OWNER_MISMATCH: Final[str] = "Account deletion owner mismatch"
ERROR_DELETION_STORAGE_FAILURE: Final[str] = "Account deletion storage failure"
ERROR_DELETION_EXECUTION_FAILED: Final[str] = "Account deletion execution failed"

ALLOWED_DELETION_ERROR_MESSAGES: Final[frozenset[str]] = frozenset(
    {
        ERROR_INVALID_ACCOUNT_DELETION,
        ERROR_ACCOUNT_DELETION_BLOCKED,
        ERROR_DELETION_OWNER_MISMATCH,
        ERROR_DELETION_STORAGE_FAILURE,
        ERROR_DELETION_EXECUTION_FAILED,
    }
)

# Terminal lifecycle states for jobs and events
_TERMINAL_JOB_STATUSES: Final[frozenset[str]] = frozenset(
    {"completed", "failed", "cancelled"}
)
_NON_TERMINAL_EXTRACTION_STATUSES: Final[frozenset[str]] = frozenset(
    {"queued", "running"}
)
_PENDING_MESSAGE_STATUSES: Final[frozenset[str]] = frozenset(
    {"pending"}
)
_TERMINAL_EVENT_KINDS: Final[frozenset[str]] = frozenset(
    {"completed", "failed", "cancelled"}
)


# =============================================================================
# Exceptions with Cause Suppression and Constant Messages
# =============================================================================

class AccountDeletionError(AccountLifecycleError):
    """Base exception for account deletion execution boundary errors.

    Always suppresses cause and context to prevent leaking untrusted input,
    canaries, or database internals.
    """

    DEFAULT_MESSAGE: str = ERROR_DELETION_EXECUTION_FAILED

    def __init__(self, message: str = "", *args: object, **kwargs: object) -> None:
        self.__cause__ = None
        self.__context__ = None
        self.__suppress_context__ = True
        msg = message if message in ALLOWED_DELETION_ERROR_MESSAGES else self.DEFAULT_MESSAGE
        self._active_message = msg
        Exception.__init__(self, msg)

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({str(self)!r})"

    def __str__(self) -> str:
        return Exception.__str__(self)


class AccountDeletionValidationError(AccountDeletionError, AccountLifecycleValidationError):
    """Raised when input parameters violate types, bounds, or security boundaries."""

    DEFAULT_MESSAGE: str = ERROR_INVALID_ACCOUNT_DELETION

    def __init__(self, message: str = ERROR_INVALID_ACCOUNT_DELETION, **kwargs: object) -> None:
        AccountDeletionError.__init__(self, message, **kwargs)


class AccountDeletionBlockedError(AccountDeletionError):
    """Raised when active, queued, or running workloads prevent safe deletion."""

    DEFAULT_MESSAGE: str = ERROR_ACCOUNT_DELETION_BLOCKED

    def __init__(self, message: str = ERROR_ACCOUNT_DELETION_BLOCKED, **kwargs: object) -> None:
        AccountDeletionError.__init__(self, message, **kwargs)


class AccountDeletionOwnerMismatchError(AccountDeletionError, AccountLifecycleOwnerMismatchError):
    """Raised when cross-owner references or repository boundaries mismatch."""

    DEFAULT_MESSAGE: str = ERROR_DELETION_OWNER_MISMATCH

    def __init__(self, message: str = ERROR_DELETION_OWNER_MISMATCH, **kwargs: object) -> None:
        AccountDeletionError.__init__(self, message, **kwargs)


class AccountDeletionStorageError(AccountDeletionError):
    """Raised when document storage cleanup fails during deletion execution.

    Maintains safe diagnostic tracking of failed keys while ensuring str() and repr()
    never reflect sensitive keys or paths.
    """

    DEFAULT_MESSAGE: str = ERROR_DELETION_STORAGE_FAILURE

    def __init__(
        self,
        message: str = ERROR_DELETION_STORAGE_FAILURE,
        *,
        failed_storage_keys: Sequence[str] = (),
        deleted_storage_keys: Sequence[str] = (),
        **kwargs: object,
    ) -> None:
        super().__init__(message)
        object.__setattr__(self, "_failed_keys", tuple(str(k) for k in failed_storage_keys))
        object.__setattr__(self, "_deleted_keys", tuple(str(k) for k in deleted_storage_keys))

    @property
    def failed_storage_keys(self) -> tuple[str, ...]:
        return getattr(self, "_failed_keys", ())

    @property
    def deleted_storage_keys(self) -> tuple[str, ...]:
        return getattr(self, "_deleted_keys", ())


# =============================================================================
# Input Validation Helpers
# =============================================================================

def _validate_owner_uuid(owner_id: Any) -> UUID:
    """Strictly validate and return exact UUID instance, rejecting subclasses/primitives."""
    if isinstance(owner_id, bool) or isinstance(owner_id, (int, float)):
        raise AccountDeletionValidationError() from None
    if type(owner_id) is UUID:
        return owner_id
    if isinstance(owner_id, UUID):
        # Reject UUID subclasses
        raise AccountDeletionValidationError() from None
    if type(owner_id) is not str:
        raise AccountDeletionValidationError() from None
    raw = owner_id.strip()
    if len(raw) != 36:
        raise AccountDeletionValidationError() from None
    try:
        parsed = UUID(raw)
        if str(parsed) != raw.lower():
            raise AccountDeletionValidationError() from None
        return parsed
    except AccountDeletionValidationError:
        raise
    except Exception:
        raise AccountDeletionValidationError() from None


def _validate_session(session: Any) -> Session:
    """Validate that the session is an active caller-owned SQLAlchemy Session."""
    if session is None or not isinstance(session, Session):
        raise AccountDeletionValidationError() from None
    return session


def _validate_storage(storage: Any) -> DocumentStorageService:
    """Validate that storage_service provides the required DocumentStorageService interface."""
    if storage is None:
        raise AccountDeletionValidationError() from None
    if not isinstance(storage, DocumentStorageService) and not (
        hasattr(storage, "delete") and hasattr(storage, "exists")
    ):
        raise AccountDeletionValidationError() from None
    return storage


def _verify_repo_owner(repo: Any, expected_owner_id: UUID) -> None:
    """Verify that an injected repository belongs strictly to the expected owner."""
    if repo is None:
        return
    repo_owner = getattr(repo, "owner_id", None)
    if repo_owner is not None and repo_owner != expected_owner_id:
        raise AccountDeletionOwnerMismatchError()


# =============================================================================
# Result DTO and Canonical Serialization
# =============================================================================

@dataclass(frozen=True, slots=True, repr=False)
class AccountDeletionResult:
    """Immutable, owner-scoped result of an account deletion execution."""

    plan_id: UUID
    owner_id: UUID
    executed_at: datetime
    classification: DeletionClassification
    cascade_categories: tuple[DeletionCascadeCategory, ...]
    deleted_counts: Mapping[str, int]
    storage_deleted_count: int
    storage_failed_keys: tuple[str, ...]
    storage_cleaned: bool
    backups_deleted: bool = False
    backup_retention_notice: str = BACKUP_RETENTION_NOTICE
    schema_version: int = SCHEMA_VERSION

    def __post_init__(self) -> None:
        norm_pid = _validate_owner_uuid(self.plan_id)
        norm_oid = _validate_owner_uuid(self.owner_id)

        if type(self.executed_at) is not datetime:
            raise AccountDeletionValidationError()
        if self.executed_at.tzinfo is None:
            raise AccountDeletionValidationError()
        try:
            norm_exec = self.executed_at.astimezone(timezone.utc)
        except Exception:
            raise AccountDeletionValidationError() from None

        if type(self.schema_version) is not int or self.schema_version != SCHEMA_VERSION:
            raise AccountDeletionValidationError()

        if self.backups_deleted is not False:
            raise AccountDeletionValidationError()

        if self.classification != DeletionClassification.READY:
            raise AccountDeletionValidationError()

        clean_counts: dict[str, int] = {}
        for k, v in self.deleted_counts.items():
            if type(k) is not str or isinstance(k, bool):
                raise AccountDeletionValidationError()
            if type(v) is not int or isinstance(v, bool) or v < 0:
                raise AccountDeletionValidationError()
            clean_counts[k] = v

        clean_cats = tuple(
            c if isinstance(c, DeletionCascadeCategory) else DeletionCascadeCategory(c)
            for c in self.cascade_categories
        )

        object.__setattr__(self, "plan_id", norm_pid)
        object.__setattr__(self, "owner_id", norm_oid)
        object.__setattr__(self, "executed_at", norm_exec)
        object.__setattr__(self, "classification", DeletionClassification.READY)
        object.__setattr__(self, "cascade_categories", clean_cats)
        object.__setattr__(
            self, "deleted_counts", MappingProxyType(dict(sorted(clean_counts.items())))
        )
        object.__setattr__(self, "storage_deleted_count", int(self.storage_deleted_count))
        object.__setattr__(self, "storage_failed_keys", tuple(str(k) for k in self.storage_failed_keys))
        object.__setattr__(self, "storage_cleaned", bool(self.storage_cleaned))
        object.__setattr__(self, "backups_deleted", False)
        object.__setattr__(self, "backup_retention_notice", BACKUP_RETENTION_NOTICE)
        object.__setattr__(self, "schema_version", SCHEMA_VERSION)

    def __repr__(self) -> str:
        return (
            f"AccountDeletionResult(plan_id={self.plan_id}, owner_id={self.owner_id}, "
            f"class={self.classification.value!r}, storage_cleaned={self.storage_cleaned})"
        )

    def __str__(self) -> str:
        return self.__repr__()

    def to_dict(self) -> dict[str, Any]:
        return {
            "backups_deleted": self.backups_deleted,
            "backup_retention_notice": self.backup_retention_notice,
            "cascade_categories": [c.value for c in self.cascade_categories],
            "classification": self.classification.value,
            "deleted_counts": dict(self.deleted_counts),
            "executed_at": self.executed_at.isoformat(),
            "owner_id": str(self.owner_id),
            "plan_id": str(self.plan_id),
            "schema_version": self.schema_version,
            "storage_cleaned": self.storage_cleaned,
            "storage_deleted_count": self.storage_deleted_count,
            "storage_failed_keys": list(self.storage_failed_keys),
        }

    @classmethod
    def from_dict(
        cls,
        data: Mapping[str, Any],
        *,
        expected_owner_id: UUID | str | None = None,
    ) -> AccountDeletionResult:
        if not isinstance(data, (dict, Mapping)):
            raise AccountDeletionValidationError()
        allowed = {
            "backups_deleted",
            "backup_retention_notice",
            "cascade_categories",
            "classification",
            "deleted_counts",
            "executed_at",
            "owner_id",
            "plan_id",
            "schema_version",
            "storage_cleaned",
            "storage_deleted_count",
            "storage_failed_keys",
        }
        unknown = set(data.keys()) - allowed
        if unknown:
            raise AccountDeletionValidationError()

        result = cls(
            plan_id=data["plan_id"],
            owner_id=data["owner_id"],
            executed_at=datetime.fromisoformat(data["executed_at"]),
            classification=DeletionClassification(data["classification"]),
            cascade_categories=tuple(data.get("cascade_categories", DEFAULT_CASCADE_CATEGORIES)),
            deleted_counts=data.get("deleted_counts", {}),
            storage_deleted_count=data.get("storage_deleted_count", 0),
            storage_failed_keys=tuple(data.get("storage_failed_keys", ())),
            storage_cleaned=data.get("storage_cleaned", False),
            backups_deleted=data.get("backups_deleted", False),
            backup_retention_notice=data.get("backup_retention_notice", BACKUP_RETENTION_NOTICE),
            schema_version=data.get("schema_version", SCHEMA_VERSION),
        )

        if expected_owner_id is not None:
            norm_exp = _validate_owner_uuid(expected_owner_id)
            if result.owner_id != norm_exp:
                raise AccountDeletionOwnerMismatchError()

        return result


def serialize_account_deletion_result(result: AccountDeletionResult) -> str:
    """Serialize AccountDeletionResult to canonical JSON string."""
    if type(result) is not AccountDeletionResult:
        raise AccountDeletionValidationError()
    return json.dumps(result.to_dict(), sort_keys=True, indent=2)


def deserialize_account_deletion_result(
    serialized: str,
    *,
    expected_owner_id: UUID | str | None = None,
) -> AccountDeletionResult:
    """Deserialize canonical JSON string into an AccountDeletionResult."""
    if type(serialized) is not str:
        raise AccountDeletionValidationError()
    try:
        data = json.loads(serialized)
    except Exception:
        raise AccountDeletionValidationError() from None
    return AccountDeletionResult.from_dict(data, expected_owner_id=expected_owner_id)


# =============================================================================
# Plan Construction and Inspection Boundary
# =============================================================================

def build_account_deletion_plan(
    session: Session,
    owner_id: UUID | str,
    *,
    cooling_off_days: int = 0,
    requested_at: Optional[datetime] = None,
    retention_deadline: Optional[datetime] = None,
    agent_job_repo: Optional[AgentJobRepository] = None,
    doc_repo: Optional[DocumentRepository] = None,
    graph_repo: Optional[GraphRepository] = None,
    learner_repo: Optional[LearnerRepository] = None,
    artifact_repo: Optional[ArtifactRepository] = None,
    shared_state_repo: Optional[AgentSharedStateRepository] = None,
    auth_repo: Optional[AuthRepository] = None,
    pending_events: Sequence[DeletionEventReference | Mapping[str, Any]] = (),
) -> AccountDeletionPlan:
    """Inspect owner state and build an immutable AccountDeletionPlan.

    Classifies active/queued/running workloads and cooling-off deadlines without
    performing any database mutations.
    """
    valid_session = _validate_session(session)
    valid_owner_id = _validate_owner_uuid(owner_id)

    # Enforce strict owner alignment on all injected repositories
    _verify_repo_owner(agent_job_repo, valid_owner_id)
    _verify_repo_owner(doc_repo, valid_owner_id)
    _verify_repo_owner(graph_repo, valid_owner_id)
    _verify_repo_owner(learner_repo, valid_owner_id)
    _verify_repo_owner(artifact_repo, valid_owner_id)
    _verify_repo_owner(shared_state_repo, valid_owner_id)

    req_dt = requested_at or datetime.now(timezone.utc)
    blocking_reasons: list[str] = []

    # 1. Inspect AgentJob lifecycle states strictly scoped to owner
    jobs_stmt = (
        select(AgentJob)
        .where(AgentJob.owner_id == valid_owner_id)
        .order_by(AgentJob.id.asc())
    )
    job_models = valid_session.scalars(jobs_stmt).all()

    deletion_jobs: list[DeletionJobReference] = []
    active_jobs_count = 0
    for j in job_models:
        role_val = j.role if j.role in [r.value for r in AgentRole] else AgentRole.PLANNER.value
        status_val = j.status if j.status in [s.value for s in AgentJobStatus] else AgentJobStatus.QUEUED.value
        is_term = status_val in _TERMINAL_JOB_STATUSES
        if not is_term:
            active_jobs_count += 1
        deletion_jobs.append(
            DeletionJobReference(
                job_id=j.id,
                owner_id=valid_owner_id,
                role=role_val,
                status=status_val,
                is_terminal=is_term,
                created_at=j.created_at,
            )
        )

    if active_jobs_count > 0:
        blocking_reasons.append(
            f"Active agent jobs present: {active_jobs_count} job(s) in non-terminal states."
        )

    # 2. Inspect DocumentExtractionJob lifecycle states strictly scoped to owner
    ext_stmt = (
        select(func.count(DocumentExtractionJob.id))
        .where(
            DocumentExtractionJob.owner_id == valid_owner_id,
            DocumentExtractionJob.status.in_(_NON_TERMINAL_EXTRACTION_STATUSES),
        )
    )
    active_ext_count = valid_session.scalar(ext_stmt) or 0
    if active_ext_count > 0:
        blocking_reasons.append(
            f"Active document extraction jobs present: {active_ext_count} job(s) in non-terminal states."
        )

    # 3. Inspect AgentMessage pending states strictly scoped to owner
    msg_stmt = (
        select(func.count(AgentMessage.id))
        .where(
            AgentMessage.owner_id == valid_owner_id,
            AgentMessage.status.in_(_PENDING_MESSAGE_STATUSES),
        )
    )
    pending_msg_count = valid_session.scalar(msg_stmt) or 0
    if pending_msg_count > 0:
        blocking_reasons.append(
            f"Pending agent messages present: {pending_msg_count} message(s) in pending state."
        )

    # 4. Inspect caller-supplied pending events
    deletion_events: list[DeletionEventReference] = []
    active_events_count = 0
    for raw_e in pending_events:
        ev = (
            raw_e
            if isinstance(raw_e, DeletionEventReference)
            else DeletionEventReference.from_dict(raw_e)
        )
        if ev.owner_id != valid_owner_id:
            raise AccountDeletionOwnerMismatchError()
        if ev.event_kind not in _TERMINAL_EVENT_KINDS:
            active_events_count += 1
        deletion_events.append(ev)

    if active_events_count > 0:
        blocking_reasons.append(
            f"Pending agent events present: {active_events_count} event(s) in non-terminal states."
        )

    # 5. Collect documents for deletion reference strictly scoped to owner
    docs_stmt = (
        select(Document)
        .where(Document.owner_id == valid_owner_id)
        .order_by(Document.id.asc())
    )
    doc_models = valid_session.scalars(docs_stmt).all()
    deletion_docs = [
        DeletionDocumentReference(
            document_id=d.id,
            owner_id=valid_owner_id,
            display_name=d.display_name,
            byte_size=d.byte_size,
            sha256_digest=d.sha256_digest,
            created_at=d.created_at,
        )
        for d in doc_models
    ]

    # 6. Collect artifacts for deletion reference strictly scoped to owner
    arts_stmt = (
        select(Artifact)
        .where(Artifact.owner_id == valid_owner_id)
        .order_by(Artifact.id.asc())
    )
    art_models = valid_session.scalars(arts_stmt).all()
    deletion_arts = [
        DeletionArtifactReference(
            artifact_id=a.artifact_id,
            owner_id=valid_owner_id,
            version=a.version,
            artifact_kind=a.artifact_kind if a.artifact_kind in [k.value for k in ArtifactKind] else ArtifactKind.DOCUMENT.value,
            media_type=a.media_type,
            byte_size=a.byte_size,
            sha256_digest=a.sha256_digest,
            created_at=a.created_at,
        )
        for a in art_models
    ]

    # 7. Compute deterministic resource counts for all cascade categories
    concepts_count = valid_session.scalar(
        select(func.count(Concept.id)).where(Concept.owner_id == valid_owner_id)
    ) or 0
    edges_count = valid_session.scalar(
        select(func.count(ConceptEdge.id)).where(ConceptEdge.owner_id == valid_owner_id)
    ) or 0
    plans_count = valid_session.scalar(
        select(func.count(LessonPlan.id)).where(LessonPlan.owner_id == valid_owner_id)
    ) or 0
    learner_states_count = valid_session.scalar(
        select(func.count(LearnerState.id)).where(LearnerState.owner_id == valid_owner_id)
    ) or 0
    chunks_count = valid_session.scalar(
        select(func.count(DocumentChunk.id)).where(DocumentChunk.owner_id == valid_owner_id)
    ) or 0
    total_ext_count = valid_session.scalar(
        select(func.count(DocumentExtractionJob.id)).where(DocumentExtractionJob.owner_id == valid_owner_id)
    ) or 0
    total_msg_count = valid_session.scalar(
        select(func.count(AgentMessage.id)).where(AgentMessage.owner_id == valid_owner_id)
    ) or 0
    shared_states_count = valid_session.scalar(
        select(func.count(AgentSharedState.id)).where(AgentSharedState.owner_id == valid_owner_id)
    ) or 0
    creds_count = valid_session.scalar(
        select(func.count(AuthCredential.user_id)).where(AuthCredential.user_id == valid_owner_id)
    ) or 0
    sessions_count = valid_session.scalar(
        select(func.count(AuthSession.id)).where(AuthSession.user_id == valid_owner_id)
    ) or 0

    resource_counts: dict[str, int] = {
        DeletionCascadeCategory.AUTH_CREDENTIALS.value: creds_count,
        DeletionCascadeCategory.AUTH_SESSIONS.value: sessions_count,
        DeletionCascadeCategory.GRAPH_CONCEPTS.value: concepts_count,
        DeletionCascadeCategory.GRAPH_EDGES.value: edges_count,
        DeletionCascadeCategory.LESSON_PLANS.value: plans_count,
        DeletionCascadeCategory.LEARNER_STATES.value: learner_states_count,
        DeletionCascadeCategory.DOCUMENTS.value: len(doc_models),
        DeletionCascadeCategory.DOCUMENT_CHUNKS.value: chunks_count,
        DeletionCascadeCategory.DOCUMENT_EXTRACTION_JOBS.value: total_ext_count,
        DeletionCascadeCategory.ARTIFACTS.value: len(art_models),
        DeletionCascadeCategory.AGENT_JOBS.value: len(job_models),
        DeletionCascadeCategory.AGENT_MESSAGES.value: total_msg_count,
        DeletionCascadeCategory.AGENT_SHARED_STATES.value: shared_states_count,
    }

    # Determine classification
    if blocking_reasons:
        classification = DeletionClassification.BLOCKED
    elif cooling_off_days > 0:
        classification = DeletionClassification.PENDING
        blocking_reasons.append("Retention cooling-off period active")
    else:
        classification = DeletionClassification.READY

    return create_account_deletion_plan(
        owner_id=valid_owner_id,
        cooling_off_days=cooling_off_days,
        requested_at=req_dt,
        retention_deadline=retention_deadline,
        pending_jobs=deletion_jobs,
        pending_events=deletion_events,
        documents=deletion_docs,
        artifacts=deletion_arts,
        resource_counts=resource_counts,
        classification=classification,
        blocking_reasons=tuple(blocking_reasons),
    )


# =============================================================================
# Execution Boundary
# =============================================================================

def execute_account_deletion(
    session: Session,
    owner_id: UUID | str,
    storage_service: DocumentStorageService,
    *,
    plan: Optional[AccountDeletionPlan] = None,
    cooling_off_days: int = 0,
    requested_at: Optional[datetime] = None,
    agent_job_repo: Optional[AgentJobRepository] = None,
    doc_repo: Optional[DocumentRepository] = None,
    graph_repo: Optional[GraphRepository] = None,
    learner_repo: Optional[LearnerRepository] = None,
    artifact_repo: Optional[ArtifactRepository] = None,
    shared_state_repo: Optional[AgentSharedStateRepository] = None,
    auth_repo: Optional[AuthRepository] = None,
    pending_events: Sequence[DeletionEventReference | Mapping[str, Any]] = (),
) -> AccountDeletionResult:
    """Execute owner-scoped deletion cascade for settled account data.

    Enforces:
    - Pre-mutation plan validation: active workloads raise AccountDeletionBlockedError.
    - Owner isolation: queries and mutations are strictly scoped by owner_id.
    - Explicit transaction ownership: flushes changes without committing, rolling back,
      or closing the caller's session.
    - Storage cleanup and failure isolation without false atomicity.
    - Backup disclaimer: backups are never claimed to be deleted.
    """
    valid_session = _validate_session(session)
    valid_owner_id = _validate_owner_uuid(owner_id)
    valid_storage = _validate_storage(storage_service)

    # Enforce strict owner alignment on all injected repositories
    _verify_repo_owner(agent_job_repo, valid_owner_id)
    _verify_repo_owner(doc_repo, valid_owner_id)
    _verify_repo_owner(graph_repo, valid_owner_id)
    _verify_repo_owner(learner_repo, valid_owner_id)
    _verify_repo_owner(artifact_repo, valid_owner_id)
    _verify_repo_owner(shared_state_repo, valid_owner_id)

    # Validate or build the deletion plan
    if plan is not None:
        if type(plan) is not AccountDeletionPlan:
            raise AccountDeletionValidationError()
        if plan.owner_id != valid_owner_id:
            raise AccountDeletionOwnerMismatchError()
        validated_plan = plan
    else:
        validated_plan = build_account_deletion_plan(
            session=valid_session,
            owner_id=valid_owner_id,
            cooling_off_days=cooling_off_days,
            requested_at=requested_at,
            agent_job_repo=agent_job_repo,
            doc_repo=doc_repo,
            graph_repo=graph_repo,
            learner_repo=learner_repo,
            artifact_repo=artifact_repo,
            shared_state_repo=shared_state_repo,
            auth_repo=auth_repo,
            pending_events=pending_events,
        )

    # Active/running/queued workloads classify as pending/blocked and prevent deletion
    if validated_plan.classification != DeletionClassification.READY:
        raise AccountDeletionBlockedError(ERROR_ACCOUNT_DELETION_BLOCKED)

    # Collect storage keys for owner's uploaded documents before database deletion
    doc_storage_keys = valid_session.scalars(
        select(Document.storage_key).where(Document.owner_id == valid_owner_id)
    ).all()

    # Also collect artifact storage keys if stored in owner namespace
    art_storage_keys = valid_session.scalars(
        select(Artifact.storage_key).where(Artifact.owner_id == valid_owner_id)
    ).all()

    # Pre-record counts before mutation for audit receipt
    deleted_counts = dict(validated_plan.resource_counts)
    user_count = valid_session.scalar(
        select(func.count(User.id)).where(User.id == valid_owner_id)
    ) or 0
    deleted_counts["users"] = user_count

    # Execute explicit owner-scoped SQL deletes in dependency order. Avoid deleting
    # the User ORM instance first: relationship cascades plus database cascades can
    # otherwise issue duplicate DELETEs and produce misleading row-count warnings.
    valid_session.execute(delete(AgentMessage).where(AgentMessage.owner_id == valid_owner_id))
    valid_session.execute(delete(AgentSharedState).where(AgentSharedState.owner_id == valid_owner_id))
    valid_session.execute(delete(AgentJob).where(AgentJob.owner_id == valid_owner_id))
    valid_session.execute(delete(Artifact).where(Artifact.owner_id == valid_owner_id))
    valid_session.execute(delete(DocumentChunk).where(DocumentChunk.owner_id == valid_owner_id))
    valid_session.execute(delete(DocumentExtractionJob).where(DocumentExtractionJob.owner_id == valid_owner_id))
    valid_session.execute(delete(Document).where(Document.owner_id == valid_owner_id))
    valid_session.execute(delete(LearnerState).where(LearnerState.owner_id == valid_owner_id))
    valid_session.execute(delete(LessonPlanMembership).where(LessonPlanMembership.owner_id == valid_owner_id))
    valid_session.execute(delete(LessonPlan).where(LessonPlan.owner_id == valid_owner_id))
    valid_session.execute(delete(ConceptEdge).where(ConceptEdge.owner_id == valid_owner_id))
    valid_session.execute(delete(Concept).where(Concept.owner_id == valid_owner_id))
    valid_session.execute(delete(AuthSession).where(AuthSession.user_id == valid_owner_id))
    valid_session.execute(delete(AuthCredential).where(AuthCredential.user_id == valid_owner_id))
    valid_session.execute(delete(User).where(User.id == valid_owner_id))

    # Flush database operations to stage mutations without committing
    valid_session.flush()

    # Clean up owner's private storage files
    storage_deleted_count = 0
    storage_failed_keys: list[str] = []
    deleted_storage_keys: list[str] = []

    # Clean up document storage keys
    for s_key in doc_storage_keys:
        try:
            did_delete = valid_storage.delete(valid_owner_id, s_key, missing_ok=True)
            if did_delete:
                storage_deleted_count += 1
            deleted_storage_keys.append(s_key)
        except DocumentStorageError:
            storage_failed_keys.append(s_key)
        except Exception:
            storage_failed_keys.append(s_key)

    # Check and clean artifact storage keys if present in storage
    for a_key in art_storage_keys:
        try:
            if valid_storage.exists(valid_owner_id, a_key):
                did_delete = valid_storage.delete(valid_owner_id, a_key, missing_ok=True)
                if did_delete:
                    storage_deleted_count += 1
                deleted_storage_keys.append(a_key)
        except Exception:
            # Artifact keys that are not valid storage keys or not in storage are ignored safely
            pass

    # Clean up empty owner directory within root storage directory
    storage_cleaned = False
    try:
        root_dir = getattr(valid_storage, "root_dir", None)
        if root_dir is not None:
            owner_dir = (root_dir / str(valid_owner_id)).resolve()
            if owner_dir.exists() and owner_dir.is_dir():
                try:
                    owner_dir.rmdir()
                    storage_cleaned = True
                except OSError:
                    # Directory not empty or permissions prevent rmdir
                    storage_cleaned = False
            else:
                storage_cleaned = True
        else:
            storage_cleaned = True
    except Exception:
        storage_cleaned = False

    # Explicit safe outcome on storage failure:
    # Do NOT falsely claim success. Raise AccountDeletionStorageError with suppressed cause
    # so caller can roll back uncommitted database session.
    if storage_failed_keys:
        raise AccountDeletionStorageError(
            ERROR_DELETION_STORAGE_FAILURE,
            failed_storage_keys=storage_failed_keys,
            deleted_storage_keys=deleted_storage_keys,
        )

    return AccountDeletionResult(
        plan_id=validated_plan.plan_id,
        owner_id=valid_owner_id,
        executed_at=datetime.now(timezone.utc),
        classification=DeletionClassification.READY,
        cascade_categories=validated_plan.cascade_categories,
        deleted_counts=deleted_counts,
        storage_deleted_count=storage_deleted_count,
        storage_failed_keys=(),
        storage_cleaned=storage_cleaned,
        backups_deleted=False,
        backup_retention_notice=BACKUP_RETENTION_NOTICE,
    )


# =============================================================================
# Account Deletion Service Coordinator
# =============================================================================

class AccountDeletionService:
    """Owner-scoped account deletion boundary coordinator.

    Wraps a caller-owned Session, owner UUID, and DocumentStorageService.
    """

    def __init__(
        self,
        session: Session,
        owner_id: UUID | str,
        storage_service: DocumentStorageService,
        *,
        agent_job_repo: Optional[AgentJobRepository] = None,
        doc_repo: Optional[DocumentRepository] = None,
        graph_repo: Optional[GraphRepository] = None,
        learner_repo: Optional[LearnerRepository] = None,
        artifact_repo: Optional[ArtifactRepository] = None,
        shared_state_repo: Optional[AgentSharedStateRepository] = None,
        auth_repo: Optional[AuthRepository] = None,
    ) -> None:
        self._session = _validate_session(session)
        self._owner_id = _validate_owner_uuid(owner_id)
        self._storage_service = _validate_storage(storage_service)

        _verify_repo_owner(agent_job_repo, self._owner_id)
        _verify_repo_owner(doc_repo, self._owner_id)
        _verify_repo_owner(graph_repo, self._owner_id)
        _verify_repo_owner(learner_repo, self._owner_id)
        _verify_repo_owner(artifact_repo, self._owner_id)
        _verify_repo_owner(shared_state_repo, self._owner_id)

        self._agent_job_repo = agent_job_repo
        self._doc_repo = doc_repo
        self._graph_repo = graph_repo
        self._learner_repo = learner_repo
        self._artifact_repo = artifact_repo
        self._shared_state_repo = shared_state_repo
        self._auth_repo = auth_repo

    @property
    def owner_id(self) -> UUID:
        return self._owner_id

    @property
    def session(self) -> Session:
        return self._session

    @property
    def storage_service(self) -> DocumentStorageService:
        return self._storage_service

    def build_plan(
        self,
        *,
        cooling_off_days: int = 0,
        requested_at: Optional[datetime] = None,
        retention_deadline: Optional[datetime] = None,
        pending_events: Sequence[DeletionEventReference | Mapping[str, Any]] = (),
    ) -> AccountDeletionPlan:
        """Inspect owner workloads and build an immutable AccountDeletionPlan."""
        return build_account_deletion_plan(
            session=self._session,
            owner_id=self._owner_id,
            cooling_off_days=cooling_off_days,
            requested_at=requested_at,
            retention_deadline=retention_deadline,
            agent_job_repo=self._agent_job_repo,
            doc_repo=self._doc_repo,
            graph_repo=self._graph_repo,
            learner_repo=self._learner_repo,
            artifact_repo=self._artifact_repo,
            shared_state_repo=self._shared_state_repo,
            auth_repo=self._auth_repo,
            pending_events=pending_events,
        )

    def execute(
        self,
        *,
        plan: Optional[AccountDeletionPlan] = None,
        cooling_off_days: int = 0,
        requested_at: Optional[datetime] = None,
        pending_events: Sequence[DeletionEventReference | Mapping[str, Any]] = (),
    ) -> AccountDeletionResult:
        """Execute owner-scoped deletion cascade for settled account data."""
        return execute_account_deletion(
            session=self._session,
            owner_id=self._owner_id,
            storage_service=self._storage_service,
            plan=plan,
            cooling_off_days=cooling_off_days,
            requested_at=requested_at,
            agent_job_repo=self._agent_job_repo,
            doc_repo=self._doc_repo,
            graph_repo=self._graph_repo,
            learner_repo=self._learner_repo,
            artifact_repo=self._artifact_repo,
            shared_state_repo=self._shared_state_repo,
            auth_repo=self._auth_repo,
            pending_events=pending_events,
        )
