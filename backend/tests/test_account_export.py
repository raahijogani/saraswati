"""Comprehensive Docker-backed integration tests for account export assembly service.

Verifies:
1. Two distinct owners (Owner A and Owner B) and an empty owner (Owner C).
2. Complete owner isolation with zero cross-owner inference or data leakage.
3. Sensitive canaries protection: passwords, session tokens, storage keys, document
   content, prompts, provider payloads, and learner evidence/history blobs are never exported.
4. Redaction and sanitized error messages with traceback canary protection.
5. Transaction ownership: caller-owned session is never committed, rolled back, or closed.
6. Preservation of distinct semantics for unknown versus numeric zero (0).
7. Deterministic ordering and JSON roundtripping.
8. Graceful omission of unreadable/unscoped resource families with bounded category counts.
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from datetime import datetime, timezone
import json
import traceback
from typing import Any, Final
from uuid import UUID
import uuid

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker

from saraswati_api.account_export import (
    DEFAULT_EXPORT_PAGE_SIZE,
    AccountExportService,
    assemble_account_export,
)
from saraswati_api.account_lifecycle import (
    ALLOWED_ERROR_MESSAGES,
    ERROR_INVALID_ACCOUNT_LIFECYCLE,
    ERROR_LIFECYCLE_LIMIT_EXCEEDED,
    ERROR_LIFECYCLE_OWNER_MISMATCH,
    ERROR_LIFECYCLE_SECURITY_VIOLATION,
    AccountExportManifest,
    AccountLifecycleError,
    AccountLifecycleLimitExceededError,
    AccountLifecycleOwnerMismatchError,
    AccountLifecycleSecurityError,
    AccountLifecycleValidationError,
    AgentEventExport,
    AgentJobExport,
    AgentRole,
    ArtifactKind,
    ArtifactMetadataExport,
    DocumentChunkCitationExport,
    DocumentMetadataExport,
    ExportResourceKind,
    GraphConceptExport,
    GraphEdgeExport,
    LearnerDimension,
    LearnerQualitativeStateExport,
    LearnerQualitativeStateKind,
    QualitativeDimensionState,
    deserialize_export_manifest,
    serialize_export_manifest,
)
from saraswati_api.ai.agent_telemetry import (
    AgentJobEvent,
    AgentJobEventKind,
    create_agent_job_event,
)
from saraswati_api.auth.database import create_auth_engine, create_auth_session_factory
from saraswati_db.agent_job_repository import AgentJobRepository
from saraswati_db.artifact_repository import ArtifactRepository
from saraswati_db.auth_models import (
    AuthBootstrapState,
    AuthCredential,
    AuthSession,
)
from saraswati_db.auth_rate_models import AuthRateLimitBucket
from saraswati_db.document_extraction_repository import DocumentExtractionRepository
from saraswati_db.document_repository import DocumentRepository
from saraswati_db.graph_repository import GraphRepository
from saraswati_db.learner_repository import Evidence, LearnerRepository
from saraswati_db.models import (
    AgentJob,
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

# =============================================================================
# Sensitive Canaries and Test Constants
# =============================================================================

CANARY_AUTH_PASSWORD: Final[str] = "CANARY_SECRET_PASSWORD_HASH_A_11111"
CANARY_AUTH_TOKEN: Final[str] = "CANARY_SECRET_SESSION_TOKEN_A_22222"
CANARY_DOC_CONTENT: Final[str] = "CANARY_SECRET_DOCUMENT_CONTENT_A_33333"
CANARY_DOC_STORAGE: Final[str] = "CANARY_SECRET_DOC_STORAGE_KEY_A_44444"
CANARY_ART_STORAGE: Final[str] = "CANARY_SECRET_ART_STORAGE_KEY_A_55555"
CANARY_LEARNER_EVIDENCE: Final[str] = "CANARY_SECRET_LEARNER_EVIDENCE_A_66666"
CANARY_LEARNER_HISTORY: Final[str] = "CANARY_SECRET_LEARNER_HISTORY_A_77777"
CANARY_JOB_PROMPT: Final[str] = "CANARY_SECRET_JOB_PROMPT_A_88888"
CANARY_JOB_PAYLOAD: Final[str] = "CANARY_SECRET_PROVIDER_PAYLOAD_A_99999"

ALL_CANARIES: Final[tuple[str, ...]] = (
    CANARY_AUTH_PASSWORD,
    CANARY_AUTH_TOKEN,
    CANARY_DOC_CONTENT,
    CANARY_DOC_STORAGE,
    CANARY_ART_STORAGE,
    CANARY_LEARNER_EVIDENCE,
    CANARY_LEARNER_HISTORY,
    CANARY_JOB_PROMPT,
    CANARY_JOB_PAYLOAD,
)

VALID_DIGEST: Final[str] = (
    "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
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
]


class UUIDSubclass(UUID):
    """Hostile UUID subclass to verify strict exact type enforcement."""
    pass


# =============================================================================
# Database Fixtures
# =============================================================================


@pytest.fixture
def store():
    """Create an isolated PostgreSQL schema for tests and drop on teardown."""
    engine = create_auth_engine()
    schema = "test_account_export_" + uuid.uuid4().hex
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
        yield factory
    finally:
        try:
            with engine.begin() as connection:
                connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        finally:
            engine.dispose()


@pytest.fixture
def seeded_db(store: sessionmaker[Session]):
    """Seed Owner A, Owner B, and Owner C (empty) with domain entities and canaries."""
    owner_a_id = uuid.uuid4()
    owner_b_id = uuid.uuid4()
    owner_c_empty_id = uuid.uuid4()

    events_map: dict[tuple[UUID, UUID], tuple[AgentJobEvent, ...]] = {}

    with store.begin() as session:
        # 1. Users
        session.add_all([
            User(id=owner_a_id),
            User(id=owner_b_id),
            User(id=owner_c_empty_id),
        ])

        # 2. Auth Credentials and Sessions with canaries
        session.add_all([
            AuthCredential(
                user_id=owner_a_id,
                username="owner_a",
                password_hash=CANARY_AUTH_PASSWORD,
            ),
            AuthSession(
                id=uuid.uuid4(),
                user_id=owner_a_id,
                token_digest=VALID_DIGEST,
                created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
                expires_at=datetime(2027, 1, 1, tzinfo=timezone.utc),
            ),
            AuthCredential(
                user_id=owner_b_id,
                username="owner_b",
                password_hash="B" * 32,
            ),
        ])

        # 3. Owner A Graph Concepts and Edge
        concept_a1 = Concept(
            id=uuid.uuid4(),
            owner_id=owner_a_id,
            title="Owner A Calculus",
            description="Fundamental theorem of calculus",
        )
        concept_a2 = Concept(
            id=uuid.uuid4(),
            owner_id=owner_a_id,
            title="Owner A Limits",
            description="Epsilon-delta definitions",
        )
        session.add_all([concept_a1, concept_a2])
        session.flush()

        edge_a = ConceptEdge(
            id=uuid.uuid4(),
            owner_id=owner_a_id,
            source_concept_id=concept_a2.id,
            target_concept_id=concept_a1.id,
            edge_type=EdgeType.PREREQUISITE_OF,
        )
        session.add(edge_a)

        # 4. Owner A Learner State with canaries and zero vs unknown preservation
        learner_dims_a = {
            "recognition": {
                "state": "assessed",
                "description": "Recognizes calculus notation",
                "score": 85,
                "last_assessed_at": "2026-11-20T10:00:00+00:00",
                "evidence": [
                    {
                        "kind": "observation",
                        "reasoning": f"Evidence reasoning containing {CANARY_LEARNER_EVIDENCE}",
                        "source_ref": "test_ref",
                    }
                ],
            },
            "formal_derivation": {
                "state": "assessed",
                "description": "Scored zero on derivation assessment",
                "score": 0,  # Exact integer 0 must be preserved!
                "last_assessed_at": "2026-11-21T10:00:00+00:00",
                "evidence": [],
            },
            "conceptual_intuition": {
                "state": "unknown",
                "description": None,
                "score": None,  # None (unknown) must be preserved!
                "last_assessed_at": None,
                "evidence": [],
            },
            "problem_solving": {
                "state": "not_applicable",
                "description": None,
                "score": None,
                "last_assessed_at": None,
                "evidence": [],
            },
            "retention": {
                "state": "unknown",
                "description": None,
                "score": None,
                "last_assessed_at": None,
                "evidence": [],
            },
        }
        learner_state_a = LearnerState(
            id=uuid.uuid4(),
            owner_id=owner_a_id,
            concept_id=concept_a1.id,
            dimensions=learner_dims_a,
            notes="Calculus understanding notes for Owner A",
            history=[
                {
                    "id": str(uuid.uuid4()),
                    "dimension": "recognition",
                    "state": "assessed",
                    "description": f"History blob with {CANARY_LEARNER_HISTORY}",
                    "observed_at": "2026-11-20T10:00:00+00:00",
                }
            ],
        )
        session.add(learner_state_a)

        # 5. Owner A Document and Chunk with canaries
        doc_a = Document(
            id=uuid.uuid4(),
            owner_id=owner_a_id,
            display_name="calculus_syllabus.pdf",
            media_type="application/pdf",
            byte_size=10240,
            sha256_digest=VALID_DIGEST,
            storage_key=CANARY_DOC_STORAGE,
        )
        session.add(doc_a)
        session.flush()

        ext_job_a = DocumentExtractionJob(
            id=uuid.uuid4(),
            owner_id=owner_a_id,
            document_id=doc_a.id,
            status="completed",
            total_chunks=1,
        )
        session.add(ext_job_a)
        session.flush()

        chunk_a = DocumentChunk(
            id=uuid.uuid4(),
            owner_id=owner_a_id,
            document_id=doc_a.id,
            job_id=ext_job_a.id,
            sequence_number=0,  # Exact integer 0 preserved
            citation_id="cite-calc-0",
            page_number=1,
            section="Introduction",
            start_char=0,  # Exact integer 0 preserved
            end_char=120,
            text=f"Raw text content with canary {CANARY_DOC_CONTENT}",
        )
        session.add(chunk_a)

        # 6. Owner A AgentJob and Event Telemetry with canaries
        job_a = AgentJob(
            id=uuid.uuid4(),
            owner_id=owner_a_id,
            role="planner",
            status="completed",
            max_turns=10,
            max_requested_output_tokens=2000,
            turns_reserved=0,  # Exact 0 preserved
            requested_output_tokens_reserved=0,
            error_code=None,
            result_metadata={
                "safe_summary": "Calculus plan generation completed safely",
                "prompt": CANARY_JOB_PROMPT,
                "provider_payload": CANARY_JOB_PAYLOAD,
            },
        )
        session.add(job_a)
        session.flush()

        now = datetime.now(timezone.utc)
        ev_a1 = create_agent_job_event(
            sequence=1,
            job_id=job_a.id,
            role="planner",
            kind=AgentJobEventKind.QUEUED,
            observed_at=now,
        )
        ev_a2 = create_agent_job_event(
            sequence=2,
            job_id=job_a.id,
            role="planner",
            kind=AgentJobEventKind.COMPLETED,
            observed_at=now,
        )
        events_map[(job_a.id, owner_a_id)] = (ev_a1, ev_a2)

        # 7. Owner A Artifact with canary
        art_a = Artifact(
            id=uuid.uuid4(),
            owner_id=owner_a_id,
            artifact_id=uuid.uuid4(),
            version=1,
            concept_id=concept_a1.id,
            artifact_kind="diagram",
            media_type="image/svg+xml",
            byte_size=2048,
            sha256_digest=VALID_DIGEST,
            storage_key=CANARY_ART_STORAGE,
            source_type="generated",
            source_citation_ids=["cite-calc-0"],
        )
        session.add(art_a)

        # =====================================================================
        # Owner B Resources (Distinct and Isolated)
        # =====================================================================

        concept_b1 = Concept(
            id=uuid.uuid4(),
            owner_id=owner_b_id,
            title="Owner B Quantum Mechanics",
            description="Schroedinger wave equation",
        )
        concept_b2 = Concept(
            id=uuid.uuid4(),
            owner_id=owner_b_id,
            title="Owner B Linear Algebra",
            description="Hilbert spaces and eigenvalues",
        )
        session.add_all([concept_b1, concept_b2])
        session.flush()

        edge_b = ConceptEdge(
            id=uuid.uuid4(),
            owner_id=owner_b_id,
            source_concept_id=concept_b2.id,
            target_concept_id=concept_b1.id,
            edge_type=EdgeType.PREREQUISITE_OF,
        )
        session.add(edge_b)

        doc_b = Document(
            id=uuid.uuid4(),
            owner_id=owner_b_id,
            display_name="quantum_notes.pdf",
            media_type="application/pdf",
            byte_size=8192,
            sha256_digest=VALID_DIGEST,
            storage_key="safe_storage_key_b",
        )
        session.add(doc_b)
        session.flush()

        ext_job_b = DocumentExtractionJob(
            id=uuid.uuid4(),
            owner_id=owner_b_id,
            document_id=doc_b.id,
            status="completed",
            total_chunks=1,
        )
        session.add(ext_job_b)
        session.flush()

        chunk_b = DocumentChunk(
            id=uuid.uuid4(),
            owner_id=owner_b_id,
            document_id=doc_b.id,
            job_id=ext_job_b.id,
            sequence_number=1,
            citation_id="cite-quant-1",
            page_number=1,
            section="Wave mechanics",
            start_char=0,
            end_char=80,
            text="Quantum wave equation text",
        )
        session.add(chunk_b)

        job_b = AgentJob(
            id=uuid.uuid4(),
            owner_id=owner_b_id,
            role="teacher",
            status="completed",
            max_turns=5,
            max_requested_output_tokens=1500,
            turns_reserved=1,
            requested_output_tokens_reserved=500,
        )
        session.add(job_b)
        session.flush()

        ev_b1 = create_agent_job_event(
            sequence=1,
            job_id=job_b.id,
            role="teacher",
            kind=AgentJobEventKind.QUEUED,
            observed_at=now,
        )
        events_map[(job_b.id, owner_b_id)] = (ev_b1,)

        art_b = Artifact(
            id=uuid.uuid4(),
            owner_id=owner_b_id,
            artifact_id=uuid.uuid4(),
            version=1,
            concept_id=concept_b1.id,
            artifact_kind="visualization",
            media_type="image/png",
            byte_size=4096,
            sha256_digest=VALID_DIGEST,
            storage_key="safe_storage_key_b_art",
            source_type="generated",
        )
        session.add(art_b)

    def event_source(jid: UUID, uid: UUID):
        return events_map.get((jid, uid), ())

    return {
        "owner_a_id": owner_a_id,
        "owner_b_id": owner_b_id,
        "owner_c_empty_id": owner_c_empty_id,
        "concept_a1_id": concept_a1.id,
        "concept_b1_id": concept_b1.id,
        "event_source": event_source,
    }


# =============================================================================
# 1. Public Service Contract and Basic Assembly
# =============================================================================


def test_service_initialization_and_validation(store: sessionmaker[Session], seeded_db):
    owner_a = seeded_db["owner_a_id"]

    with store() as session:
        # Successful service instantiation
        service = AccountExportService(session, owner_a)
        assert service.page_size == DEFAULT_EXPORT_PAGE_SIZE
        assert service.max_entries > 0

        # Functional convenience interface
        manifest = assemble_account_export(session, owner_a)
        assert isinstance(manifest, AccountExportManifest)
        assert manifest.owner_id == owner_a
        assert manifest.entry_count > 0

        # Subclasses and invalid owner UUIDs rejected
        with pytest.raises(AccountLifecycleValidationError):
            AccountExportService(session, UUIDSubclass(str(owner_a)))

        with pytest.raises(AccountLifecycleValidationError):
            AccountExportService(session, "not-a-valid-uuid")

        with pytest.raises(AccountLifecycleValidationError):
            AccountExportService(session, owner_a, page_size=0)

        with pytest.raises(AccountLifecycleValidationError):
            AccountExportService(session, owner_a, page_size=1000)


# =============================================================================
# 2. Complete Owner Isolation Between Two Owners and Empty Owner
# =============================================================================


def test_two_owners_and_empty_owner_complete_isolation(
    store: sessionmaker[Session], seeded_db
):
    owner_a = seeded_db["owner_a_id"]
    owner_b = seeded_db["owner_b_id"]
    owner_c_empty = seeded_db["owner_c_empty_id"]
    event_source = seeded_db["event_source"]

    with store() as session:
        # --- 1. Owner A Export ---
        manifest_a = assemble_account_export(
            session, owner_a, event_source=event_source
        )
        assert manifest_a.owner_id == owner_a
        assert manifest_a.entry_count > 0

        for entry in manifest_a.entries:
            assert entry.owner_id == owner_a

        json_a = serialize_export_manifest(manifest_a)
        # Verify no Owner B identifiers or titles leak into Owner A export
        assert str(owner_b) not in json_a
        assert "Quantum Mechanics" not in json_a
        assert "quantum_notes.pdf" not in json_a
        assert "cite-quant-1" not in json_a

        # --- 2. Owner B Export ---
        manifest_b = assemble_account_export(
            session, owner_b, event_source=event_source
        )
        assert manifest_b.owner_id == owner_b
        assert manifest_b.entry_count > 0

        for entry in manifest_b.entries:
            assert entry.owner_id == owner_b

        json_b = serialize_export_manifest(manifest_b)
        # Verify no Owner A identifiers or titles leak into Owner B export
        assert str(owner_a) not in json_b
        assert "Calculus" not in json_b
        assert "calculus_syllabus.pdf" not in json_b
        assert "cite-calc-0" not in json_b

        # --- 3. Owner C (Empty User) Export ---
        manifest_c = assemble_account_export(
            session, owner_c_empty, event_source=event_source
        )
        assert manifest_c.owner_id == owner_c_empty
        assert manifest_c.entry_count == 0
        assert len(manifest_c.entries) == 0

        # Safe category counts are all 0
        meta_c = dict(manifest_c.safe_metadata or {})
        assert meta_c["graph_concept_count"] == 0
        assert meta_c["graph_edge_count"] == 0
        assert meta_c["document_metadata_count"] == 0
        assert meta_c["agent_job_count"] == 0
        assert meta_c["artifact_metadata_count"] == 0

        json_c = serialize_export_manifest(manifest_c)
        assert str(owner_a) not in json_c
        assert str(owner_b) not in json_c


# =============================================================================
# 3. Sensitive Canaries Protection and Complete Secret Redaction
# =============================================================================


def test_sensitive_canaries_and_secret_exclusion(
    store: sessionmaker[Session], seeded_db
):
    owner_a = seeded_db["owner_a_id"]
    event_source = seeded_db["event_source"]

    with store() as session:
        manifest_a = assemble_account_export(
            session, owner_a, event_source=event_source
        )
        json_a = serialize_export_manifest(manifest_a)

        # Strictly assert EVERY sensitive canary is absent from the serialized export
        for canary in ALL_CANARIES:
            assert canary not in json_a, f"Sensitive canary leaked: {canary}"

        # Strictly assert secret/forbidden field names never appear in the export
        forbidden_keys = (
            "storage_key",
            "password",
            "password_hash",
            "raw_content",
            "prompt",
            "provider_payload",
            "evidence",
            "history",
        )
        for key in forbidden_keys:
            assert f'"{key}"' not in json_a, f"Forbidden key name leaked: {key}"


# =============================================================================
# 4. Transaction Ownership (Never Commits, Rolls Back, or Closes)
# =============================================================================


def test_transaction_ownership_preserved(
    store: sessionmaker[Session], seeded_db
):
    owner_a = seeded_db["owner_a_id"]

    with store() as session:
        # Add an uncommitted concept into the active session
        uncommitted_concept = Concept(
            id=uuid.uuid4(),
            owner_id=owner_a,
            title="Uncommitted Concept Pending In Session",
            description="Should not be flushed or committed by export service",
        )
        session.add(uncommitted_concept)

        assert session.is_active is True
        assert uncommitted_concept in session.new

        # Execute export assembly
        manifest = assemble_account_export(session, owner_a)
        assert manifest is not None

        # Verify transaction state remains caller-owned
        assert session.is_active is True
        # The uncommitted concept is still present in session.new or pending
        assert uncommitted_concept in session

        # The caller can explicitly roll back without side-effects
        session.rollback()

        # Concept was never persisted
        persisted = session.scalar(
            select(Concept.id).where(Concept.id == uncommitted_concept.id)
        )
        assert persisted is None


# =============================================================================
# 5. Preservation of Unknown versus Numeric Zero
# =============================================================================


def test_preservation_of_unknown_versus_numeric_zero(
    store: sessionmaker[Session], seeded_db
):
    owner_a = seeded_db["owner_a_id"]

    with store() as session:
        manifest_a = assemble_account_export(session, owner_a)

        # 1. Learner state dimension score: exact 0 preserved vs None
        learner_entries = manifest_a.entries_for_kind(
            ExportResourceKind.LEARNER_QUALITATIVE_STATE
        )
        assert len(learner_entries) >= 1
        learner_entry = learner_entries[0]
        dims = {d["dimension"]: d for d in learner_entry.data["dimensions"]}

        # Assessed zero preserved
        assert dims["formal_derivation"]["score"] == 0
        assert dims["formal_derivation"]["state"] == "assessed"

        # Unknown / None preserved
        assert dims["conceptual_intuition"]["score"] is None
        assert dims["conceptual_intuition"]["state"] == "unknown"

        # Assessed non-zero preserved
        assert dims["recognition"]["score"] == 85

        # 2. Document chunk citation locators: exact 0 preserved vs None
        chunk_entries = manifest_a.entries_for_kind(
            ExportResourceKind.DOCUMENT_CHUNK_CITATION
        )
        assert len(chunk_entries) >= 1
        chunk_entry = chunk_entries[0]
        assert chunk_entry.data["sequence_number"] == 0
        assert chunk_entry.data["start_char"] == 0
        assert chunk_entry.data["end_char"] == 120
        assert chunk_entry.data["snippet"] is None  # Content omitted

        # 3. Agent job reserved turns: exact 0 preserved
        job_entries = manifest_a.entries_for_kind(ExportResourceKind.AGENT_JOB)
        assert len(job_entries) >= 1
        job_entry = job_entries[0]
        assert job_entry.data["turns_reserved"] == 0
        assert job_entry.data["requested_output_tokens_reserved"] == 0


# =============================================================================
# 6. Failure Redaction and Canary Non-leakage
# =============================================================================


def test_cross_owner_repository_injection_rejected(
    store: sessionmaker[Session], seeded_db
):
    owner_a = seeded_db["owner_a_id"]
    owner_b = seeded_db["owner_b_id"]

    with store() as session:
        # Injected repository configured with Owner B
        repo_owner_b = GraphRepository(session, owner_b)

        # Attempt to export Owner A using Owner B's repo
        with pytest.raises(AccountLifecycleOwnerMismatchError) as exc_info:
            assemble_account_export(session, owner_a, graph_repo=repo_owner_b)

        err_msg = str(exc_info.value)
        assert err_msg in ALLOWED_ERROR_MESSAGES
        assert err_msg == ERROR_LIFECYCLE_OWNER_MISMATCH

        # Check traceback sanitization
        tb_text = traceback.format_exc()
        for canary in ALL_CANARIES:
            assert canary not in tb_text


def test_limit_exceeded_error_sanitization(
    store: sessionmaker[Session], seeded_db
):
    owner_a = seeded_db["owner_a_id"]

    with store() as session:
        # Artificially set max_entries lower than seeded count
        with pytest.raises(AccountLifecycleLimitExceededError) as exc_info:
            assemble_account_export(session, owner_a, max_entries=1)

        err_msg = str(exc_info.value)
        assert err_msg in ALLOWED_ERROR_MESSAGES
        assert err_msg == ERROR_LIFECYCLE_LIMIT_EXCEEDED


def test_invalid_owner_type_redaction(store: sessionmaker[Session]):
    with store() as session:
        for bad_owner in (
            "not-a-uuid",
            12345,
            True,
            False,
            None,
            "11111111-1111-1111-1111-111111111111\x00",
            UUIDSubclass("11111111-1111-1111-1111-111111111111"),
        ):
            with pytest.raises(AccountLifecycleValidationError) as exc_info:
                assemble_account_export(session, bad_owner)

            assert str(exc_info.value) in ALLOWED_ERROR_MESSAGES


# =============================================================================
# 7. Deterministic Ordering and JSON Roundtripping
# =============================================================================


def test_manifest_deterministic_ordering_and_roundtrip(
    store: sessionmaker[Session], seeded_db
):
    owner_a = seeded_db["owner_a_id"]
    event_source = seeded_db["event_source"]

    with store() as session:
        manifest_1 = assemble_account_export(
            session, owner_a, event_source=event_source
        )
        manifest_2 = assemble_account_export(
            session, owner_a, event_source=event_source
        )

        json_1 = serialize_export_manifest(manifest_1)
        json_2 = serialize_export_manifest(manifest_2)

        # Identical manifests produce exact same serialized JSON
        # (ignoring random manifest_id / generated_at if defaulted)
        parsed_1 = json.loads(json_1)
        parsed_2 = json.loads(json_2)
        assert parsed_1["entries"] == parsed_2["entries"]
        assert parsed_1["safe_metadata"] == parsed_2["safe_metadata"]

        # Roundtrip deserialization
        roundtripped = deserialize_export_manifest(
            json_1, expected_owner_id=owner_a
        )
        assert roundtripped.owner_id == owner_a
        assert roundtripped.entry_count == manifest_1.entry_count

        # Foreign expected owner raises mismatch
        with pytest.raises(AccountLifecycleOwnerMismatchError):
            deserialize_export_manifest(
                json_1, expected_owner_id=seeded_db["owner_b_id"]
            )


# =============================================================================
# 8. Omission of Unreadable Families and Safe Category Counts
# =============================================================================


def test_omission_of_unreadable_families_and_category_counts(
    store: sessionmaker[Session], seeded_db
):
    owner_a = seeded_db["owner_a_id"]

    with store() as session:
        # 1. Event source omitted -> agent_events omitted cleanly without errors
        manifest_no_events = assemble_account_export(
            session, owner_a, event_source=None
        )
        events = manifest_no_events.entries_for_kind(ExportResourceKind.AGENT_EVENT)
        assert len(events) == 0
        meta = dict(manifest_no_events.safe_metadata or {})
        assert meta["agent_event_count"] == 0

        # 2. Exclude specific resource kind
        manifest_no_chunks = assemble_account_export(
            session,
            owner_a,
            exclude_kinds=[ExportResourceKind.DOCUMENT_CHUNK_CITATION],
        )
        chunks = manifest_no_chunks.entries_for_kind(
            ExportResourceKind.DOCUMENT_CHUNK_CITATION
        )
        assert len(chunks) == 0
        meta_no_chunks = dict(manifest_no_chunks.safe_metadata or {})
        assert meta_no_chunks["document_chunk_citation_count"] == 0

        # Other kinds remain present
        assert meta_no_chunks["document_metadata_count"] >= 1
        assert meta_no_chunks["graph_concept_count"] >= 1

        # 3. Caller-provided safe_metadata merged without breaking bounds
        custom_manifest = assemble_account_export(
            session,
            owner_a,
            safe_metadata={"export_reason": "account_migration"},
        )
        c_meta = dict(custom_manifest.safe_metadata or {})
        assert c_meta["export_reason"] == "account_migration"
        assert c_meta["graph_concept_count"] >= 1
