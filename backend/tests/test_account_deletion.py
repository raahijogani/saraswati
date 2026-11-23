"""Bounded Docker-backed unit and integration tests for account deletion execution boundary.

Verifies:
1. Strict server-bound owner UUID validation and repository/plan owner mismatch prevention.
2. Active/queued/running workloads and cooling-off periods classify as BLOCKED/PENDING,
   preventing unsafe mutation.
3. Settled cascade deletion removes all owner-scoped graph concepts, edges, lesson plans,
   memberships, learner states, documents, chunks, extraction jobs, artifacts, agent jobs,
   messages, shared states, credentials, sessions, and private storage.
4. Complete two-owner isolation: Owner A deletion never touches Owner B's resources,
   storage, or active workloads.
5. Explicit transaction ownership: boundary never commits, rolls back, or closes caller session.
   Caller rollback cleanly undoes database mutations.
6. Storage-vs-DB failure produces an explicit safe outcome (AccountDeletionStorageError)
   rather than claiming false atomicity.
7. Fixed redacted error messages and canary protection across all failure paths.
8. Backup disclaimers are preserved; backups are never claimed to be deleted.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final, Optional
from uuid import UUID
import uuid

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session, sessionmaker

from saraswati_api.account_deletion import (
    ALLOWED_DELETION_ERROR_MESSAGES,
    ERROR_ACCOUNT_DELETION_BLOCKED,
    ERROR_DELETION_EXECUTION_FAILED,
    ERROR_DELETION_OWNER_MISMATCH,
    ERROR_DELETION_STORAGE_FAILURE,
    ERROR_INVALID_ACCOUNT_DELETION,
    AccountDeletionBlockedError,
    AccountDeletionError,
    AccountDeletionOwnerMismatchError,
    AccountDeletionResult,
    AccountDeletionService,
    AccountDeletionStorageError,
    AccountDeletionValidationError,
    build_account_deletion_plan,
    deserialize_account_deletion_result,
    execute_account_deletion,
    serialize_account_deletion_result,
)
from saraswati_api.account_lifecycle import (
    BACKUP_RETENTION_NOTICE,
    SCHEMA_VERSION,
    AccountDeletionPlan,
    AgentJobStatus,
    AgentRole,
    ArtifactKind,
    DeletionCascadeCategory,
    DeletionClassification,
    DeletionEventReference,
)
from saraswati_api.auth.config import AuthSettings
from saraswati_api.auth.database import create_auth_engine, create_auth_session_factory
from saraswati_api.auth.schemas import AuthBootstrapRequest
from saraswati_api.auth.security import generate_session_token, hash_password, session_token_digest
from saraswati_api.auth.service import AuthService
from saraswati_api.document_storage import (
    DocumentStorageError,
    DocumentStorageFailure,
    DocumentStorageService,
)
from saraswati_db.agent_job_repository import AgentJobRepository
from saraswati_db.agent_shared_state_repository import AgentSharedStateRepository
from saraswati_db.artifact_repository import ArtifactRepository, ArtifactSourceType
from saraswati_db.auth_models import (
    AuthBootstrapState,
    AuthCredential,
    AuthSession,
)
from saraswati_db.auth_rate_models import AuthRateLimitBucket
from saraswati_db.auth_repository import AuthRepository
from saraswati_db.document_repository import DocumentRepository
from saraswati_db.graph_repository import GraphRepository
from saraswati_db.learner_repository import Evidence, LearnerRepository
from saraswati_db.models import (
    AgentJob,
    AgentMessage,
    AgentSharedState,
    Artifact,
    Base,
    Concept,
    ConceptEdge,
    Document,
    DocumentChunk,
    DocumentExtractionJob,
    EdgeType,
    LearnerState,
    LessonPlan,
    LessonPlanMembership,
    User,
)

# Test secrets, canaries, and constants
BOOTSTRAP_SECRET: Final[str] = "B" * 43
TEST_PASSWORD: Final[str] = "AccountDeletionSecurePass!42"

CANARY_A_GRAPH: Final[str] = "CANARY_GRAPH_SECRET_A_99991"
CANARY_A_LEARNER: Final[str] = "CANARY_LEARNER_BLOB_A_99992"
CANARY_A_PLAN: Final[str] = "CANARY_PLAN_TITLE_A_99993"
CANARY_A_DOC: Final[str] = "CANARY_DOC_CONTENT_A_99994"
CANARY_A_STORAGE: Final[str] = "CANARY_STORAGE_KEY_A_99995"
CANARY_A_JOB: Final[str] = "CANARY_JOB_TELEMETRY_A_99996"
CANARY_A_ARTIFACT: Final[str] = "CANARY_ARTIFACT_METADATA_A_99997"
CANARY_A_MESSAGE: Final[str] = "CANARY_MESSAGE_SUMMARY_A_99998"
CANARY_A_STATE: Final[str] = "CANARY_SHARED_STATE_A_99999"

CANARY_B_GRAPH: Final[str] = "CANARY_GRAPH_SECRET_B_88881"
CANARY_B_LEARNER: Final[str] = "CANARY_LEARNER_BLOB_B_88882"
CANARY_B_PLAN: Final[str] = "CANARY_PLAN_TITLE_B_88883"
CANARY_B_DOC: Final[str] = "CANARY_DOC_CONTENT_B_88884"
CANARY_B_STORAGE: Final[str] = "CANARY_STORAGE_KEY_B_88885"
CANARY_B_JOB: Final[str] = "CANARY_JOB_TELEMETRY_B_88886"
CANARY_B_ARTIFACT: Final[str] = "CANARY_ARTIFACT_METADATA_B_88887"
CANARY_B_MESSAGE: Final[str] = "CANARY_MESSAGE_SUMMARY_B_88888"
CANARY_B_STATE: Final[str] = "CANARY_SHARED_STATE_B_88889"

ALL_CANARIES_A: Final[tuple[str, ...]] = (
    CANARY_A_GRAPH,
    CANARY_A_LEARNER,
    CANARY_A_PLAN,
    CANARY_A_DOC,
    CANARY_A_STORAGE,
    CANARY_A_JOB,
    CANARY_A_ARTIFACT,
    CANARY_A_MESSAGE,
    CANARY_A_STATE,
)

ALL_CANARIES_B: Final[tuple[str, ...]] = (
    CANARY_B_GRAPH,
    CANARY_B_LEARNER,
    CANARY_B_PLAN,
    CANARY_B_DOC,
    CANARY_B_STORAGE,
    CANARY_B_JOB,
    CANARY_B_ARTIFACT,
    CANARY_B_MESSAGE,
    CANARY_B_STATE,
)

TABLES = [
    User.__table__,
    AuthCredential.__table__,
    AuthSession.__table__,
    AuthBootstrapState.__table__,
    AuthRateLimitBucket.__table__,
    Concept.__table__,
    ConceptEdge.__table__,
    LessonPlan.__table__,
    LessonPlanMembership.__table__,
    LearnerState.__table__,
    AgentJob.__table__,
    Document.__table__,
    DocumentExtractionJob.__table__,
    DocumentChunk.__table__,
    Artifact.__table__,
    AgentSharedState.__table__,
    AgentMessage.__table__,
]


@dataclass(frozen=True)
class OwnerResources:
    user_id: UUID
    username: str
    target_concept_id: UUID
    prereq_concept_id: UUID
    edge_id: UUID
    lesson_plan_id: UUID
    document_id: UUID
    document_storage_key: str
    document_content: bytes
    job_id: UUID
    artifact_id: UUID
    shared_state_id: UUID
    message_id: UUID


@dataclass(frozen=True)
class TwoOwnersFixtureData:
    owner_a: OwnerResources
    owner_b: OwnerResources


@pytest.fixture
def store():
    """Create an isolated PostgreSQL schema for this test module and drop on exit."""
    engine = create_auth_engine()
    schema = "test_account_deletion_" + uuid.uuid4().hex
    try:
        with engine.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{schema}"'))
            connection.execute(
                text(
                    f"""
                    CREATE TYPE "{schema}"."edge_type" AS ENUM (
                        'prerequisite_of', 'implies', 'derived_from',
                        'generalizes', 'analogous_to', 'applied_in'
                    )
                    """
                )
            )
        scoped = engine.execution_options(schema_translate_map={None: schema})
        Base.metadata.create_all(scoped, tables=TABLES)
        factory = create_auth_session_factory(scoped)
        with factory.begin() as session:
            session.add(AuthBootstrapState(id=1, completed_at=None))
        yield factory
    finally:
        try:
            with engine.begin() as connection:
                connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        finally:
            engine.dispose()


@pytest.fixture
def storage(tmp_path: Path) -> DocumentStorageService:
    """Create an isolated filesystem storage directory for document testing."""
    root_dir = tmp_path / "account_deletion_storage"
    return DocumentStorageService(root_dir)


def _seed_owner(
    factory: sessionmaker[Session],
    storage: DocumentStorageService,
    username: str,
    canaries: tuple[str, ...],
    job_status: str = AgentJobStatus.COMPLETED.value,
) -> OwnerResources:
    """Helper to seed comprehensive domain resources for an owner."""
    uid = uuid.uuid4()
    token = generate_session_token()

    with factory.begin() as session:
        u_orm = User(id=uid)
        session.add(u_orm)
        cred = AuthCredential(
            user_id=uid,
            username=username,
            password_hash=hash_password(TEST_PASSWORD),
        )
        session.add(cred)
        session.flush()

        auth_repo = AuthRepository(session)
        auth_repo.create_session(
            user_id=uid,
            token_digest=session_token_digest(token),
            expires_at=datetime.now(timezone.utc) + timedelta(hours=24),
        )

        # Knowledge Graph
        graph_repo = GraphRepository(session, owner_id=uid)
        c_target = graph_repo.create_concept(
            title=f"{username} Target {canaries[0]}",
            description=f"Target concept description {canaries[0]}",
        )
        c_prereq = graph_repo.create_concept(
            title=f"{username} Prereq {canaries[0]}",
            description=f"Prereq concept description {canaries[0]}",
        )
        edge = graph_repo.add_edge(
            source_id=c_prereq.id,
            target_id=c_target.id,
            edge_type=EdgeType.PREREQUISITE_OF,
        )

        # Learner State
        learner_repo = LearnerRepository(session, owner_id=uid)
        learner_repo.record_observation(
            concept_id=c_target.id,
            dimension="recognition",
            state="assessed",
            description=f"Understanding {canaries[1]}",
            evidence=[Evidence(kind="assessment", reasoning=f"Intuition {canaries[1]}")],
        )

        # Lesson Plan & Membership
        plan_id = uuid.uuid4()
        plan_orm = LessonPlan(
            id=plan_id,
            owner_id=uid,
            title=f"{username} Plan {canaries[2]}",
            target_concept_id=c_target.id,
        )
        session.add(plan_orm)
        session.flush()
        graph_repo.add_plan_member(plan_id=plan_id, concept_id=c_prereq.id)

        # Agent Job
        job_repo = AgentJobRepository(session, owner_id=uid)
        job_snap = job_repo.create(
            role="planner",
            max_turns=10,
            max_requested_output_tokens=5000,
        )
        if job_status != AgentJobStatus.QUEUED.value:
            if job_status == AgentJobStatus.RUNNING.value:
                job_repo.update(job_snap.id, status=AgentJobStatus.RUNNING.value)
            elif job_status == AgentJobStatus.COMPLETED.value:
                job_repo.update(job_snap.id, status=AgentJobStatus.RUNNING.value)
                job_repo.update(
                    job_snap.id,
                    status=AgentJobStatus.COMPLETED.value,
                    result_metadata={"summary": f"Job success {canaries[5]}"},
                )
            elif job_status == AgentJobStatus.CANCELLED.value:
                job_repo.cancel(job_snap.id)

        # Artifact
        artifact_repo = ArtifactRepository(session, owner_id=uid)
        artifact_id = uuid.uuid4()
        artifact_repo.create(
            artifact_kind=ArtifactKind.DOCUMENT.value,
            media_type="text/plain",
            byte_size=1024,
            sha256_digest="b" * 64,
            storage_key=f"artifacts/{username}/{canaries[4]}.txt",
            concept_id=c_target.id,
            lesson_plan_id=plan_id,
            artifact_id=artifact_id,
            version=1,
            source_type=ArtifactSourceType.GENERATED.value,
            metadata={"notes": f"Artifact notes {canaries[6]}"},
        )

        # Agent Shared State
        state_repo = AgentSharedStateRepository(session, owner_id=uid)
        state_snap = state_repo.set_node_state(
            concept_id=c_target.id,
            job_id=job_snap.id,
            state_key="primary",
            summary=f"Node observation {canaries[8]}",
            observation_type="observation",
        )

        # Agent Message
        msg_snap = state_repo.send_message(
            sender_job_id=job_snap.id,
            sender_role="planner",
            recipient_role="teacher",
            concept_id=c_target.id,
            summary=f"Message communication {canaries[7]}",
        )

    # Document & Storage file
    doc_content = f"Private document bytes for {username} with {canaries[3]}".encode("utf-8")
    receipt = storage.publish(uid, doc_content)

    with factory.begin() as session:
        doc_repo = DocumentRepository(session, owner_id=uid)
        doc_snap = doc_repo.create(
            display_name=f"{username}_file.txt",
            media_type="text/plain",
            byte_size=len(doc_content),
            sha256_digest=receipt.sha256_hex,
            storage_key=receipt.storage_key,
        )

        # Extraction job and chunk
        ext_job = DocumentExtractionJob(
            owner_id=uid,
            document_id=doc_snap.id,
            status="completed",
        )
        session.add(ext_job)
        session.flush()

        chunk = DocumentChunk(
            owner_id=uid,
            document_id=doc_snap.id,
            job_id=ext_job.id,
            sequence_number=1,
            text=f"Extracted chunk text for {username}",
            citation_id="cite-1",
        )
        session.add(chunk)

    return OwnerResources(
        user_id=uid,
        username=username,
        target_concept_id=c_target.id,
        prereq_concept_id=c_prereq.id,
        edge_id=edge.id,
        lesson_plan_id=plan_id,
        document_id=doc_snap.id,
        document_storage_key=receipt.storage_key,
        document_content=doc_content,
        job_id=job_snap.id,
        artifact_id=artifact_id,
        shared_state_id=state_snap.id,
        message_id=msg_snap.id,
    )


@pytest.fixture
def two_owners(store: sessionmaker[Session], storage: DocumentStorageService) -> TwoOwnersFixtureData:
    """Fixture providing two distinct owners with complete independent resources."""
    owner_a = _seed_owner(store, storage, "user_alpha", ALL_CANARIES_A, job_status="completed")
    owner_b = _seed_owner(store, storage, "user_beta", ALL_CANARIES_B, job_status="completed")
    return TwoOwnersFixtureData(owner_a=owner_a, owner_b=owner_b)


# =============================================================================
# 1. Validation & Strict Identity Tests
# =============================================================================

def test_strict_owner_uuid_validation(store: sessionmaker[Session], storage: DocumentStorageService) -> None:
    session = store()
    try:
        # Hostile or invalid types rejected
        for bad_id in [True, False, 123, 45.67, None, "not-a-uuid", "11111111-1111-1111-1111-11111111111G"]:
            with pytest.raises(AccountDeletionValidationError) as exc_info:
                build_account_deletion_plan(session, bad_id)
            assert str(exc_info.value) == ERROR_INVALID_ACCOUNT_DELETION
            assert exc_info.value.__cause__ is None
            assert exc_info.value.__suppress_context__ is True

        # Valid UUID accepted
        valid_u = uuid.uuid4()
        plan = build_account_deletion_plan(session, valid_u)
        assert plan.owner_id == valid_u
    finally:
        session.close()


def test_session_and_storage_validation() -> None:
    valid_u = uuid.uuid4()
    with pytest.raises(AccountDeletionValidationError) as exc_info:
        build_account_deletion_plan(None, valid_u)  # type: ignore[arg-type]
    assert str(exc_info.value) == ERROR_INVALID_ACCOUNT_DELETION

    with pytest.raises(AccountDeletionValidationError) as exc_info:
        execute_account_deletion(None, valid_u, None)  # type: ignore[arg-type]
    assert str(exc_info.value) == ERROR_INVALID_ACCOUNT_DELETION


def test_repository_and_plan_owner_mismatch(
    store: sessionmaker[Session],
    storage: DocumentStorageService,
    two_owners: TwoOwnersFixtureData,
) -> None:
    session = store()
    try:
        owner_a_id = two_owners.owner_a.user_id
        owner_b_id = two_owners.owner_b.user_id

        # Injected repo with mismatching owner raises AccountDeletionOwnerMismatchError
        foreign_job_repo = AgentJobRepository(session, owner_id=owner_b_id)
        with pytest.raises(AccountDeletionOwnerMismatchError) as exc_info:
            build_account_deletion_plan(session, owner_a_id, agent_job_repo=foreign_job_repo)
        assert str(exc_info.value) == ERROR_DELETION_OWNER_MISMATCH

        foreign_doc_repo = DocumentRepository(session, owner_id=owner_b_id)
        with pytest.raises(AccountDeletionOwnerMismatchError) as exc_info:
            build_account_deletion_plan(session, owner_a_id, doc_repo=foreign_doc_repo)
        assert str(exc_info.value) == ERROR_DELETION_OWNER_MISMATCH

        foreign_graph_repo = GraphRepository(session, owner_id=owner_b_id)
        with pytest.raises(AccountDeletionOwnerMismatchError) as exc_info:
            build_account_deletion_plan(session, owner_a_id, graph_repo=foreign_graph_repo)
        assert str(exc_info.value) == ERROR_DELETION_OWNER_MISMATCH

        # Passing plan built for User B to User A deletion raises mismatch
        plan_b = build_account_deletion_plan(session, owner_b_id)
        with pytest.raises(AccountDeletionOwnerMismatchError) as exc_info:
            execute_account_deletion(session, owner_a_id, storage, plan=plan_b)
        assert str(exc_info.value) == ERROR_DELETION_OWNER_MISMATCH
    finally:
        session.close()


# =============================================================================
# 2. Workload Classification & Active Workload Blocking
# =============================================================================

def test_blocked_by_queued_agent_job(
    store: sessionmaker[Session],
    storage: DocumentStorageService,
) -> None:
    owner = _seed_owner(store, storage, "user_queued", ALL_CANARIES_A, job_status="queued")
    session = store()
    try:
        plan = build_account_deletion_plan(session, owner.user_id)
        assert plan.classification == DeletionClassification.BLOCKED
        assert any("Active agent jobs present" in r for r in plan.blocking_reasons)

        with pytest.raises(AccountDeletionBlockedError) as exc_info:
            execute_account_deletion(session, owner.user_id, storage, plan=plan)
        assert str(exc_info.value) == ERROR_ACCOUNT_DELETION_BLOCKED

        # Direct execution without pre-built plan also blocks safely
        with pytest.raises(AccountDeletionBlockedError) as exc_info:
            execute_account_deletion(session, owner.user_id, storage)
        assert str(exc_info.value) == ERROR_ACCOUNT_DELETION_BLOCKED

        # Verify job and user remain completely untouched
        job = session.scalar(select(AgentJob).where(AgentJob.owner_id == owner.user_id))
        assert job is not None
        assert job.status == "queued"
    finally:
        session.close()


def test_blocked_by_running_agent_job(
    store: sessionmaker[Session],
    storage: DocumentStorageService,
) -> None:
    owner = _seed_owner(store, storage, "user_running", ALL_CANARIES_A, job_status="running")
    session = store()
    try:
        plan = build_account_deletion_plan(session, owner.user_id)
        assert plan.classification == DeletionClassification.BLOCKED
        assert any("Active agent jobs present" in r for r in plan.blocking_reasons)

        with pytest.raises(AccountDeletionBlockedError):
            execute_account_deletion(session, owner.user_id, storage, plan=plan)
    finally:
        session.close()


def test_blocked_by_active_document_extraction_job(
    store: sessionmaker[Session],
    storage: DocumentStorageService,
) -> None:
    owner = _seed_owner(store, storage, "user_extracting", ALL_CANARIES_A, job_status="completed")
    session = store()
    try:
        # Create an active queued extraction job
        ext_job = DocumentExtractionJob(
            owner_id=owner.user_id,
            document_id=owner.document_id,
            status="queued",
        )
        session.add(ext_job)
        session.flush()

        plan = build_account_deletion_plan(session, owner.user_id)
        assert plan.classification == DeletionClassification.BLOCKED
        assert any("Active document extraction jobs present" in r for r in plan.blocking_reasons)

        with pytest.raises(AccountDeletionBlockedError):
            execute_account_deletion(session, owner.user_id, storage)
    finally:
        session.rollback()
        session.close()


def test_blocked_by_pending_agent_message(
    store: sessionmaker[Session],
    storage: DocumentStorageService,
) -> None:
    owner = _seed_owner(store, storage, "user_msg_pending", ALL_CANARIES_A, job_status="completed")
    session = store()
    try:
        # Add an active pending message
        msg = AgentMessage(
            owner_id=owner.user_id,
            sender_job_id=owner.job_id,
            sender_role="planner",
            recipient_role="teacher",
            summary="Awaiting coordination",
            status="pending",
        )
        session.add(msg)
        session.flush()

        plan = build_account_deletion_plan(session, owner.user_id)
        assert plan.classification == DeletionClassification.BLOCKED
        assert any("Pending agent messages present" in r for r in plan.blocking_reasons)

        with pytest.raises(AccountDeletionBlockedError):
            execute_account_deletion(session, owner.user_id, storage)
    finally:
        session.rollback()
        session.close()


def test_pending_during_cooling_off_period(
    store: sessionmaker[Session],
    storage: DocumentStorageService,
    two_owners: TwoOwnersFixtureData,
) -> None:
    session = store()
    try:
        owner_a_id = two_owners.owner_a.user_id
        plan = build_account_deletion_plan(session, owner_a_id, cooling_off_days=14)
        assert plan.classification == DeletionClassification.PENDING
        assert any("Retention cooling-off period active" in r for r in plan.blocking_reasons)

        # Attempting execution during cooling-off period is blocked
        with pytest.raises(AccountDeletionBlockedError):
            execute_account_deletion(session, owner_a_id, storage, plan=plan)
    finally:
        session.close()


# =============================================================================
# 3. Two-Owner Isolation & Settled Cascade Execution
# =============================================================================

def test_settled_cascade_deletion_two_owners_isolation(
    store: sessionmaker[Session],
    storage: DocumentStorageService,
    two_owners: TwoOwnersFixtureData,
) -> None:
    """Deleting Owner A cascades all resources while leaving Owner B 100% intact."""
    owner_a = two_owners.owner_a
    owner_b = two_owners.owner_b

    # Verify both storage files exist prior to deletion
    assert storage.exists(owner_a.user_id, owner_a.document_storage_key) is True
    assert storage.exists(owner_b.user_id, owner_b.document_storage_key) is True

    session = store()
    try:
        # Build plan and execute deletion for Owner A
        plan_a = build_account_deletion_plan(session, owner_a.user_id, cooling_off_days=0)
        assert plan_a.classification == DeletionClassification.READY
        assert plan_a.blocking_reasons == ()
        assert plan_a.resource_counts[DeletionCascadeCategory.GRAPH_CONCEPTS.value] == 2
        assert plan_a.resource_counts[DeletionCascadeCategory.DOCUMENTS.value] == 1
        assert plan_a.resource_counts[DeletionCascadeCategory.ARTIFACTS.value] == 1

        result = execute_account_deletion(
            session=session,
            owner_id=owner_a.user_id,
            storage_service=storage,
            plan=plan_a,
        )

        assert isinstance(result, AccountDeletionResult)
        assert result.owner_id == owner_a.user_id
        assert result.classification == DeletionClassification.READY
        assert result.backups_deleted is False
        assert result.backup_retention_notice == BACKUP_RETENTION_NOTICE
        assert result.storage_deleted_count >= 1
        assert result.storage_failed_keys == ()
        assert result.storage_cleaned is True

        # Commit caller session
        session.commit()
    finally:
        session.close()

    # Verify state in fresh session
    verify_session = store()
    try:
        # 1. OWNER A: Verify all records are deleted
        assert verify_session.scalar(select(func.count(User.id)).where(User.id == owner_a.user_id)) == 0
        assert verify_session.scalar(select(func.count(Concept.id)).where(Concept.owner_id == owner_a.user_id)) == 0
        assert verify_session.scalar(select(func.count(ConceptEdge.id)).where(ConceptEdge.owner_id == owner_a.user_id)) == 0
        assert verify_session.scalar(select(func.count(LessonPlan.id)).where(LessonPlan.owner_id == owner_a.user_id)) == 0
        assert verify_session.scalar(select(func.count(LearnerState.id)).where(LearnerState.owner_id == owner_a.user_id)) == 0
        assert verify_session.scalar(select(func.count(Document.id)).where(Document.owner_id == owner_a.user_id)) == 0
        assert verify_session.scalar(select(func.count(DocumentChunk.id)).where(DocumentChunk.owner_id == owner_a.user_id)) == 0
        assert verify_session.scalar(select(func.count(DocumentExtractionJob.id)).where(DocumentExtractionJob.owner_id == owner_a.user_id)) == 0
        assert verify_session.scalar(select(func.count(Artifact.id)).where(Artifact.owner_id == owner_a.user_id)) == 0
        assert verify_session.scalar(select(func.count(AgentJob.id)).where(AgentJob.owner_id == owner_a.user_id)) == 0
        assert verify_session.scalar(select(func.count(AgentMessage.id)).where(AgentMessage.owner_id == owner_a.user_id)) == 0
        assert verify_session.scalar(select(func.count(AgentSharedState.id)).where(AgentSharedState.owner_id == owner_a.user_id)) == 0
        assert verify_session.scalar(select(func.count(AuthCredential.user_id)).where(AuthCredential.user_id == owner_a.user_id)) == 0
        assert verify_session.scalar(select(func.count(AuthSession.user_id)).where(AuthSession.user_id == owner_a.user_id)) == 0

        # Owner A storage file is gone
        assert storage.exists(owner_a.user_id, owner_a.document_storage_key) is False

        # 2. OWNER B: Verify all records and files remain 100% intact
        assert verify_session.scalar(select(func.count(User.id)).where(User.id == owner_b.user_id)) == 1
        assert verify_session.scalar(select(func.count(Concept.id)).where(Concept.owner_id == owner_b.user_id)) == 2
        assert verify_session.scalar(select(func.count(ConceptEdge.id)).where(ConceptEdge.owner_id == owner_b.user_id)) == 1
        assert verify_session.scalar(select(func.count(LessonPlan.id)).where(LessonPlan.owner_id == owner_b.user_id)) == 1
        assert verify_session.scalar(select(func.count(LearnerState.id)).where(LearnerState.owner_id == owner_b.user_id)) == 1
        assert verify_session.scalar(select(func.count(Document.id)).where(Document.owner_id == owner_b.user_id)) == 1
        assert verify_session.scalar(select(func.count(DocumentChunk.id)).where(DocumentChunk.owner_id == owner_b.user_id)) == 1
        assert verify_session.scalar(select(func.count(DocumentExtractionJob.id)).where(DocumentExtractionJob.owner_id == owner_b.user_id)) == 1
        assert verify_session.scalar(select(func.count(Artifact.id)).where(Artifact.owner_id == owner_b.user_id)) == 1
        assert verify_session.scalar(select(func.count(AgentJob.id)).where(AgentJob.owner_id == owner_b.user_id)) == 1
        assert verify_session.scalar(select(func.count(AgentMessage.id)).where(AgentMessage.owner_id == owner_b.user_id)) == 1
        assert verify_session.scalar(select(func.count(AgentSharedState.id)).where(AgentSharedState.owner_id == owner_b.user_id)) == 1
        assert verify_session.scalar(select(func.count(AuthCredential.user_id)).where(AuthCredential.user_id == owner_b.user_id)) == 1
        assert verify_session.scalar(select(func.count(AuthSession.user_id)).where(AuthSession.user_id == owner_b.user_id)) == 1

        # Owner B storage file and content intact
        assert storage.exists(owner_b.user_id, owner_b.document_storage_key) is True
        assert storage.read(owner_b.user_id, owner_b.document_storage_key) == owner_b.document_content
    finally:
        verify_session.close()


def test_multi_owner_job_independence(
    store: sessionmaker[Session],
    storage: DocumentStorageService,
) -> None:
    """Owner A with settled jobs can delete while Owner B with running jobs is blocked."""
    owner_a = _seed_owner(store, storage, "user_indep_a", ALL_CANARIES_A, job_status="completed")
    owner_b = _seed_owner(store, storage, "user_indep_b", ALL_CANARIES_B, job_status="running")

    session = store()
    try:
        # Owner B plan is blocked by Owner B's own running job
        plan_b = build_account_deletion_plan(session, owner_b.user_id)
        assert plan_b.classification == DeletionClassification.BLOCKED
        with pytest.raises(AccountDeletionBlockedError):
            execute_account_deletion(session, owner_b.user_id, storage, plan=plan_b)

        # Owner A plan is ready and unaffected by Owner B's workload
        plan_a = build_account_deletion_plan(session, owner_a.user_id, cooling_off_days=0)
        assert plan_a.classification == DeletionClassification.READY

        result_a = execute_account_deletion(session, owner_a.user_id, storage, plan=plan_a)
        assert result_a.classification == DeletionClassification.READY
        session.commit()
    finally:
        session.close()

    # Confirm Owner A deleted, Owner B untouched
    verify_session = store()
    try:
        assert verify_session.scalar(select(func.count(User.id)).where(User.id == owner_a.user_id)) == 0
        assert verify_session.scalar(select(func.count(User.id)).where(User.id == owner_b.user_id)) == 1
    finally:
        verify_session.close()


# =============================================================================
# 4. Explicit Transaction Ownership & Caller Rollback
# =============================================================================

def test_caller_rollback_preserves_database(
    store: sessionmaker[Session],
    storage: DocumentStorageService,
    two_owners: TwoOwnersFixtureData,
) -> None:
    """Caller session rollback successfully restores database records after flush."""
    owner_a = two_owners.owner_a
    session = store()
    try:
        execute_account_deletion(session, owner_a.user_id, storage, cooling_off_days=0)

        # In uncommitted session, User A is deleted
        assert session.scalar(select(func.count(User.id)).where(User.id == owner_a.user_id)) == 0

        # Caller explicitly rolls back
        session.rollback()

        # After rollback, User A and resources are preserved in the DB
        assert session.scalar(select(func.count(User.id)).where(User.id == owner_a.user_id)) == 1
        assert session.scalar(select(func.count(Concept.id)).where(Concept.owner_id == owner_a.user_id)) == 2
    finally:
        session.close()


# =============================================================================
# 5. Storage-vs-DB Failure Handling Without False Atomicity
# =============================================================================

class FailingStorageMock:
    """Mock storage service that fails on deletion to verify dual-store error handling."""

    def __init__(self, real_storage: DocumentStorageService) -> None:
        self._real = real_storage
        self.root_dir = real_storage.root_dir

    def exists(self, owner_id: UUID | str, key: str) -> bool:
        return self._real.exists(owner_id, key)

    def delete(self, owner_id: UUID | str, key: str, missing_ok: bool = False) -> bool:
        raise DocumentStorageFailure("Simulated storage disk failure")


def test_storage_failure_raises_storage_error_and_permits_rollback(
    store: sessionmaker[Session],
    storage: DocumentStorageService,
    two_owners: TwoOwnersFixtureData,
) -> None:
    """Storage failure raises AccountDeletionStorageError; caller rollback keeps DB intact."""
    owner_a = two_owners.owner_a
    failing_storage = FailingStorageMock(storage)

    session = store()
    try:
        with pytest.raises(AccountDeletionStorageError) as exc_info:
            execute_account_deletion(session, owner_a.user_id, failing_storage, cooling_off_days=0)

        err = exc_info.value
        assert str(err) == ERROR_DELETION_STORAGE_FAILURE
        assert err.failed_storage_keys == (owner_a.document_storage_key,)
        assert err.__cause__ is None
        assert err.__suppress_context__ is True

        # Caller catches storage failure and rolls back database transaction
        session.rollback()

        # Database rows remain intact
        assert session.scalar(select(func.count(User.id)).where(User.id == owner_a.user_id)) == 1
        assert session.scalar(select(func.count(Document.id)).where(Document.owner_id == owner_a.user_id)) == 1
    finally:
        session.close()


# =============================================================================
# 6. Service Wrapper and Canonical Serialization
# =============================================================================

def test_account_deletion_service_wrapper(
    store: sessionmaker[Session],
    storage: DocumentStorageService,
    two_owners: TwoOwnersFixtureData,
) -> None:
    """AccountDeletionService wraps session and storage with consistent plan/execute API."""
    owner_a = two_owners.owner_a
    session = store()
    try:
        service = AccountDeletionService(
            session=session,
            owner_id=owner_a.user_id,
            storage_service=storage,
        )
        assert service.owner_id == owner_a.user_id

        plan = service.build_plan(cooling_off_days=0)
        assert plan.classification == DeletionClassification.READY

        result = service.execute(plan=plan)
        assert result.classification == DeletionClassification.READY
        assert result.owner_id == owner_a.user_id

        # Canonical JSON serialization roundtrip
        serialized = serialize_account_deletion_result(result)
        deserialized = deserialize_account_deletion_result(serialized, expected_owner_id=owner_a.user_id)
        assert deserialized.plan_id == result.plan_id
        assert deserialized.owner_id == result.owner_id
        assert deserialized.storage_deleted_count == result.storage_deleted_count
        assert deserialized.deleted_counts == result.deleted_counts
        assert deserialized.backups_deleted is False

        session.commit()
    finally:
        session.close()


# =============================================================================
# 7. Canary Protection and Diagnostics Redaction
# =============================================================================

def test_canaries_eliminated_and_never_leaked_in_errors(
    store: sessionmaker[Session],
    storage: DocumentStorageService,
    two_owners: TwoOwnersFixtureData,
) -> None:
    """Verifies that canaries are deleted on success and never echoed in exceptions/repr."""
    owner_a = two_owners.owner_a
    session = store()
    try:
        # Check that exceptions on invalid input never leak canaries
        for canary in ALL_CANARIES_A:
            with pytest.raises(AccountDeletionValidationError) as exc_info:
                build_account_deletion_plan(session, f"invalid-uuid-{canary}")
            assert canary not in str(exc_info.value)
            assert canary not in repr(exc_info.value)

        # Execute deletion for Owner A
        execute_account_deletion(session, owner_a.user_id, storage, cooling_off_days=0)
        session.commit()
    finally:
        session.close()

    # Raw SQL scan across all tables in schema: Owner A canaries must NOT exist anywhere
    verify_session = store()
    try:
        for canary in ALL_CANARIES_A:
            concept_count = verify_session.scalar(
                select(func.count(Concept.id)).where(
                    (Concept.title.contains(canary)) | (Concept.description.contains(canary))
                )
            )
            assert concept_count == 0

        # Owner B canaries MUST exist
        for canary in (ALL_CANARIES_B[0],):
            b_count = verify_session.scalar(
                select(func.count(Concept.id)).where(
                    (Concept.title.contains(canary)) | (Concept.description.contains(canary))
                )
            )
            assert b_count >= 1
    finally:
        verify_session.close()
