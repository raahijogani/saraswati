"""PostgreSQL integration tests for DocumentExtractionRepository and extraction schema foundation."""

from dataclasses import FrozenInstanceError
from datetime import datetime, timedelta, timezone, tzinfo
from unittest.mock import patch
import uuid
import pytest
from sqlalchemy import delete, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from saraswati_db.document_extraction_repository import (
    DEFAULT_LIST_LIMIT,
    DocumentChunkInput,
    DocumentChunkSnapshot,
    DocumentExtractionDuplicateError,
    DocumentExtractionJobSnapshot,
    DocumentExtractionJobStatus,
    DocumentExtractionNotFoundError,
    DocumentExtractionRepository,
    DocumentExtractionRepositoryError,
    DocumentExtractionStateError,
    DocumentExtractionValidationError,
    ERROR_CHUNK_NOT_FOUND,
    ERROR_DOCUMENT_NOT_FOUND,
    ERROR_DUPLICATE_CITATION,
    ERROR_DUPLICATE_JOB,
    ERROR_DUPLICATE_SEQUENCE,
    ERROR_INVALID_ATTEMPTS,
    ERROR_INVALID_CHAR_LOCATORS,
    ERROR_INVALID_CHUNK_TEXT,
    ERROR_INVALID_CITATION_ID,
    ERROR_INVALID_DOCUMENT_ID,
    ERROR_INVALID_LIMIT,
    ERROR_INVALID_METADATA,
    ERROR_INVALID_OWNER_ID,
    ERROR_INVALID_PAGE_NUMBER,
    ERROR_INVALID_SECTION,
    ERROR_INVALID_SEQUENCE_NUMBER,
    ERROR_INVALID_STATE_TRANSITION,
    ERROR_INVALID_TIMESTAMP,
    ERROR_JOB_NOT_FOUND,
    ERROR_TERMINAL_JOB_IMMUTABLE,
    LEGAL_TRANSITIONS,
    TERMINAL_STATUSES,
)
from saraswati_db.document_repository import DocumentRepository
from saraswati_db.models import (
    Base,
    Document,
    DocumentChunk,
    DocumentExtractionJob,
    User,
)

VALID_SHA256 = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
VALID_STORAGE_KEY = "cas/sha256/e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"


EXTRACTION_TABLES = [
    User.__table__,
    Document.__table__,
    DocumentExtractionJob.__table__,
    DocumentChunk.__table__,
]


# =============================================================================
# Isolated Schema Fixtures
# =============================================================================

@pytest.fixture
def isolated_schema(engine):
    """Provide an isolated private PostgreSQL schema per test."""
    schema_name = f"test_doc_ext_{uuid.uuid4().hex[:16]}"
    with engine.connect() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema_name}"'))
        conn.commit()

    translated_engine = engine.execution_options(
        schema_translate_map={None: schema_name}
    )
    Base.metadata.create_all(bind=translated_engine, tables=EXTRACTION_TABLES)
    SessionLocal = sessionmaker(bind=translated_engine)
    try:
        yield translated_engine, SessionLocal, schema_name
    finally:
        with engine.connect() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema_name}" CASCADE'))
            conn.commit()


@pytest.fixture
def db_session(isolated_schema):
    """Provide a database session bound to the isolated private schema."""
    _, SessionLocal, _ = isolated_schema
    session = SessionLocal()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


def create_user(db_session) -> User:
    """Helper to create a user in the isolated schema."""
    user = User(id=uuid.uuid4())
    db_session.add(user)
    db_session.flush()
    return user


def create_document(db_session, owner_id: uuid.UUID, name: str = "test.txt") -> Document:
    """Helper to create an uploaded document metadata record."""
    repo = DocumentRepository(db_session, owner_id)
    snapshot = repo.create(
        display_name=name,
        media_type="text/plain",
        byte_size=1024,
        sha256_digest=VALID_SHA256,
        storage_key=f"cas/{owner_id}/{name}",
    )
    doc = db_session.execute(
        select(Document).where(Document.id == snapshot.id)
    ).scalar_one()
    return doc


# =============================================================================
# 1. Migration and Schema Verification
# =============================================================================

def test_migration_schema_and_indexes_exist(engine):
    """Verify tables, columns, indexes, and constraints exist on the migrated schema."""
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    assert "document_extraction_jobs" in tables
    assert "document_chunks" in tables

    # Verify document_extraction_jobs columns
    job_cols = {col["name"]: col for col in inspector.get_columns("document_extraction_jobs")}
    expected_job_cols = {
        "id", "owner_id", "document_id", "status", "attempts", "max_attempts",
        "total_chunks", "metadata", "error_code", "created_at", "updated_at",
        "requested_at", "started_at", "completed_at",
    }
    assert expected_job_cols.issubset(set(job_cols.keys()))

    # Verify document_chunks columns (no storage paths or bytes)
    chunk_cols = {col["name"]: col for col in inspector.get_columns("document_chunks")}
    expected_chunk_cols = {
        "id", "owner_id", "document_id", "job_id", "sequence_number", "text",
        "page_number", "section", "start_char", "end_char", "citation_id", "created_at",
    }
    assert expected_chunk_cols.issubset(set(chunk_cols.keys()))
    assert "storage_key" not in chunk_cols
    assert "storage_path" not in chunk_cols
    assert "raw_bytes" not in chunk_cols

    # Verify indexes on document_extraction_jobs
    job_indexes = {ix["name"] for ix in inspector.get_indexes("document_extraction_jobs")}
    assert "ix_document_extraction_jobs_owner_id" in job_indexes
    assert "ix_document_extraction_jobs_document_id" in job_indexes
    assert "ix_document_extraction_jobs_owner_doc" in job_indexes
    assert "ix_document_extraction_jobs_owner_status" in job_indexes

    # Verify indexes on document_chunks
    chunk_indexes = {ix["name"] for ix in inspector.get_indexes("document_chunks")}
    assert "ix_document_chunks_owner_id" in chunk_indexes
    assert "ix_document_chunks_document_id" in chunk_indexes
    assert "ix_document_chunks_job_id" in chunk_indexes
    assert "ix_document_chunks_job_seq" in chunk_indexes
    assert "ix_document_chunks_job_citation" in chunk_indexes


# =============================================================================
# 2. Basic CRUD, Defaults, and Snapshot Immutability
# =============================================================================

def test_create_and_get_job_success(db_session):
    """Verify job creation assigns defaults and returns immutable snapshot."""
    user = create_user(db_session)
    doc = create_document(db_session, user.id, "sample.txt")
    repo = DocumentExtractionRepository(db_session, user.id, doc.id)

    job_id = uuid.uuid4()
    job = repo.create_job(
        job_id=job_id,
        max_attempts=5,
        metadata={"step": "initial"},
    )

    assert job.id == job_id
    assert job.owner_id == user.id
    assert job.document_id == doc.id
    assert job.status == "queued"
    assert job.attempts == 0
    assert job.max_attempts == 5
    assert job.total_chunks == 0
    assert job.metadata == {"step": "initial"}
    assert job.job_metadata == {"step": "initial"}
    assert job.error_code is None
    assert job.started_at is None
    assert job.completed_at is None
    assert isinstance(job.created_at, datetime)
    assert job.created_at.tzinfo == timezone.utc
    assert isinstance(job.requested_at, datetime)
    assert job.is_terminal is False

    # Immutability
    with pytest.raises((FrozenInstanceError, AttributeError)):
        job.status = "running"  # type: ignore[misc]

    # Retrieve through get_job
    fetched = repo.get_job(job_id)
    assert fetched.id == job_id
    assert fetched.owner_id == user.id
    assert fetched.document_id == doc.id


def test_create_and_get_chunks_success(db_session):
    """Verify chunk creation returns immutable snapshots with separated locators."""
    user = create_user(db_session)
    doc = create_document(db_session, user.id, "sample.md")
    repo = DocumentExtractionRepository(db_session, user.id, doc.id)

    job = repo.create_job()
    running_job = repo.start_job(job.id)
    assert running_job.status == "running"
    assert running_job.attempts == 1

    chunks = repo.create_chunks(
        job.id,
        [
            DocumentChunkInput(
                sequence_number=0,
                text="Introduction to graph algorithms.",
                citation_id="doc:sample:0",
                page_number=1,
                section="Introduction",
                start_char=0,
                end_char=32,
            ),
            {
                "sequence_number": 1,
                "text": "Depth-first search traversals.",
                "citation_id": "doc:sample:1",
                "page_number": 1,
                "section": "DFS",
                "start_char": 33,
                "end_char": 63,
            },
        ],
    )

    assert len(chunks) == 2
    c0, c1 = chunks

    assert c0.sequence_number == 0
    assert c0.chunk_index == 0
    assert c0.text == "Introduction to graph algorithms."
    assert c0.text_content == "Introduction to graph algorithms."
    assert c0.citation_id == "doc:sample:0"
    assert c0.page_number == 1
    assert c0.section == "Introduction"
    assert c0.start_char == 0
    assert c0.end_char == 32
    assert c0.created_at.tzinfo == timezone.utc

    assert c1.sequence_number == 1
    assert c1.citation_id == "doc:sample:1"

    # Snapshot immutability
    with pytest.raises((FrozenInstanceError, AttributeError)):
        c0.text = "mutated"  # type: ignore[misc]

    # Verify retrieval by id and by citation_id
    f0 = repo.get_chunk(c0.id)
    assert f0.id == c0.id
    assert f0.text == c0.text

    f0_cit = repo.get_chunk_by_citation_id(job.id, "doc:sample:0")
    assert f0_cit.id == c0.id

    # Verify job total_chunks was incremented
    updated_job = repo.get_job(job.id)
    assert updated_job.total_chunks == 2
    assert updated_job.chunk_count == 2


# =============================================================================
# 3. Owner and Document Isolation
# =============================================================================

def test_complete_owner_isolation(db_session):
    """Jobs and chunks owned by User A must never be accessible to User B."""
    user_a = create_user(db_session)
    user_b = create_user(db_session)
    doc_a = create_document(db_session, user_a.id, "doc-a.txt")
    doc_b = create_document(db_session, user_b.id, "doc-b.txt")

    repo_a = DocumentExtractionRepository(db_session, user_a.id, doc_a.id)
    repo_b = DocumentExtractionRepository(db_session, user_b.id, doc_b.id)

    job_a = repo_a.create_job()
    repo_a.start_job(job_a.id)
    chunk_a = repo_a.create_chunk(
        job_a.id,
        sequence_number=0,
        text="Confidential data for user A.",
        citation_id="doc:a:0",
    )

    # User B cannot access User A's job
    with pytest.raises(DocumentExtractionNotFoundError) as exc_info:
        repo_b.get_job(job_a.id)
    assert str(exc_info.value) == ERROR_JOB_NOT_FOUND

    # User B cannot transition User A's job
    with pytest.raises(DocumentExtractionNotFoundError):
        repo_b.cancel_job(job_a.id)

    # User B cannot access User A's chunks
    with pytest.raises(DocumentExtractionNotFoundError) as exc_info:
        repo_b.get_chunk(chunk_a.id)
    assert str(exc_info.value) == ERROR_CHUNK_NOT_FOUND

    with pytest.raises(DocumentExtractionNotFoundError):
        repo_b.get_chunk_by_citation_id(job_a.id, "doc:a:0")

    # User B list_jobs and list_chunks return empty or error
    assert repo_b.list_jobs() == ()
    with pytest.raises(DocumentExtractionNotFoundError):
        repo_b.list_chunks(job_a.id)

    # User B cannot create a job for User A's document
    repo_b_cross = DocumentExtractionRepository(db_session, user_b.id)
    with pytest.raises(DocumentExtractionNotFoundError) as exc_info:
        repo_b_cross.create_job(document_id=doc_a.id)
    assert str(exc_info.value) == ERROR_DOCUMENT_NOT_FOUND


# =============================================================================
# 4. Document and User Cascade
# =============================================================================

def test_document_deletion_cascades_jobs_and_chunks(db_session):
    """Deleting a document must cascade delete its extraction jobs and chunks."""
    user = create_user(db_session)
    doc = create_document(db_session, user.id, "cascade-test.txt")
    repo = DocumentExtractionRepository(db_session, user.id, doc.id)

    job = repo.create_job()
    repo.start_job(job.id)
    chunk = repo.create_chunk(
        job.id,
        sequence_number=0,
        text="Chunk content before cascade.",
        citation_id="doc:cascade:0",
    )

    # Delete the document
    doc_repo = DocumentRepository(db_session, user.id)
    doc_repo.delete(doc.id)
    db_session.flush()

    # Extraction job and chunk should now be gone
    with pytest.raises(DocumentExtractionNotFoundError):
        repo.get_job(job.id)

    with pytest.raises(DocumentExtractionNotFoundError):
        repo.get_chunk(chunk.id)


def test_user_deletion_cascades_all_extraction_records(db_session):
    """Deleting a user cascades all extraction jobs and chunks at the schema level."""
    user = create_user(db_session)
    doc = create_document(db_session, user.id, "user-cascade.txt")
    repo = DocumentExtractionRepository(db_session, user.id, doc.id)

    job = repo.create_job()
    repo.start_job(job.id)
    chunk = repo.create_chunk(
        job.id,
        sequence_number=0,
        text="User cascade chunk.",
        citation_id="doc:user:0",
    )

    db_session.execute(delete(User).where(User.id == user.id))
    db_session.flush()
    db_session.expire_all()

    # Query directly to verify cascade
    assert db_session.execute(
        select(DocumentExtractionJob).where(DocumentExtractionJob.id == job.id)
    ).scalar_one_or_none() is None

    assert db_session.execute(
        select(DocumentChunk).where(DocumentChunk.id == chunk.id)
    ).scalar_one_or_none() is None


# =============================================================================
# 5. Legal Lifecycle Transitions and Terminal Immutability
# =============================================================================

def test_legal_lifecycle_transitions(db_session):
    """Test standard legal transitions: queued -> running -> completed."""
    user = create_user(db_session)
    doc = create_document(db_session, user.id, "lifecycle.txt")
    repo = DocumentExtractionRepository(db_session, user.id, doc.id)

    job = repo.create_job()
    assert job.status == "queued"

    running = repo.start_job(job.id)
    assert running.status == "running"
    assert running.started_at is not None
    assert running.attempts == 1

    completed = repo.complete_job(job.id, metadata={"summary": "all done"})
    assert completed.status == "completed"
    assert completed.completed_at is not None
    assert completed.is_terminal is True
    assert completed.metadata == {"summary": "all done"}


def test_lifecycle_cancellation_and_failure(db_session):
    """Test transitions to cancelled and failed terminal statuses."""
    user = create_user(db_session)
    doc = create_document(db_session, user.id, "fail-cancel.txt")
    repo = DocumentExtractionRepository(db_session, user.id, doc.id)

    # Queued -> cancelled
    job1 = repo.create_job()
    cancelled = repo.cancel_job(job1.id)
    assert cancelled.status == "cancelled"
    assert cancelled.is_terminal is True

    # Running -> failed
    job2 = repo.create_job()
    repo.start_job(job2.id)
    failed = repo.fail_job(job2.id, error_code="timeout_error")
    assert failed.status == "failed"
    assert failed.error_code == "timeout_error"
    assert failed.is_terminal is True


def test_illegal_lifecycle_transitions(db_session):
    """Test that illegal transitions raise DocumentExtractionStateError."""
    user = create_user(db_session)
    doc = create_document(db_session, user.id, "illegal.txt")
    repo = DocumentExtractionRepository(db_session, user.id, doc.id)

    job = repo.create_job()

    # queued -> completed is illegal
    with pytest.raises(DocumentExtractionStateError) as exc_info:
        repo.complete_job(job.id)
    assert str(exc_info.value) == ERROR_INVALID_STATE_TRANSITION

    # queued -> failed is illegal
    with pytest.raises(DocumentExtractionStateError):
        repo.fail_job(job.id, error_code="premature_fail")


def test_terminal_immutability(db_session):
    """Once terminal, jobs cannot transition, mutate metadata, or receive new chunks."""
    user = create_user(db_session)
    doc = create_document(db_session, user.id, "terminal.txt")
    repo = DocumentExtractionRepository(db_session, user.id, doc.id)

    job = repo.create_job()
    repo.start_job(job.id)
    repo.complete_job(job.id)

    # Cannot transition out of completed
    with pytest.raises(DocumentExtractionStateError) as exc_info:
        repo.start_job(job.id)
    assert str(exc_info.value) == ERROR_TERMINAL_JOB_IMMUTABLE

    with pytest.raises(DocumentExtractionStateError):
        repo.cancel_job(job.id)

    with pytest.raises(DocumentExtractionStateError):
        repo.fail_job(job.id, error_code="late_fail")

    # Cannot add chunks to completed job
    with pytest.raises(DocumentExtractionStateError) as exc_info:
        repo.create_chunk(
            job.id,
            sequence_number=0,
            text="Late chunk attempt.",
            citation_id="doc:late:0",
        )
    assert str(exc_info.value) == ERROR_TERMINAL_JOB_IMMUTABLE


# =============================================================================
# 6. Sequence and Citation Uniqueness Within a Job
# =============================================================================

def test_duplicate_sequence_number_within_job_rejected(db_session):
    """Duplicate sequence numbers within a job must be rejected deterministically."""
    user = create_user(db_session)
    doc = create_document(db_session, user.id, "unique-seq.txt")
    repo = DocumentExtractionRepository(db_session, user.id, doc.id)

    job = repo.create_job()
    repo.start_job(job.id)

    # In-batch duplicate
    with pytest.raises(DocumentExtractionDuplicateError) as exc_info:
        repo.create_chunks(
            job.id,
            [
                {"sequence_number": 0, "text": "Chunk 0a", "citation_id": "doc:s:0a"},
                {"sequence_number": 0, "text": "Chunk 0b", "citation_id": "doc:s:0b"},
            ],
        )
    assert str(exc_info.value) == ERROR_DUPLICATE_SEQUENCE

    # Consecutive call duplicate
    repo.create_chunk(job.id, sequence_number=1, text="Chunk 1", citation_id="doc:s:1")
    with pytest.raises(DocumentExtractionDuplicateError) as exc_info:
        repo.create_chunk(job.id, sequence_number=1, text="Chunk 1 again", citation_id="doc:s:1b")
    assert str(exc_info.value) == ERROR_DUPLICATE_SEQUENCE


def test_duplicate_citation_id_within_job_rejected(db_session):
    """Duplicate citation_ids within a job must be rejected deterministically."""
    user = create_user(db_session)
    doc = create_document(db_session, user.id, "unique-cit.txt")
    repo = DocumentExtractionRepository(db_session, user.id, doc.id)

    job = repo.create_job()
    repo.start_job(job.id)

    # In-batch duplicate citation
    with pytest.raises(DocumentExtractionDuplicateError) as exc_info:
        repo.create_chunks(
            job.id,
            [
                {"sequence_number": 0, "text": "Chunk 0", "citation_id": "doc:same:cit"},
                {"sequence_number": 1, "text": "Chunk 1", "citation_id": "doc:same:cit"},
            ],
        )
    assert str(exc_info.value) == ERROR_DUPLICATE_CITATION

    # Consecutive call duplicate citation
    repo.create_chunk(job.id, sequence_number=2, text="Chunk 2", citation_id="doc:reuse:cit")
    with pytest.raises(DocumentExtractionDuplicateError) as exc_info:
        repo.create_chunk(job.id, sequence_number=3, text="Chunk 3", citation_id="doc:reuse:cit")
    assert str(exc_info.value) == ERROR_DUPLICATE_CITATION


def test_same_sequence_allowed_in_different_jobs(db_session):
    """Sequence uniqueness is scoped per-job; different jobs can reuse sequence numbers."""
    user = create_user(db_session)
    doc = create_document(db_session, user.id, "multi-job.txt")
    repo = DocumentExtractionRepository(db_session, user.id, doc.id)

    job1 = repo.create_job()
    job2 = repo.create_job()
    repo.start_job(job1.id)
    repo.start_job(job2.id)

    c1 = repo.create_chunk(job1.id, sequence_number=0, text="Job 1 seq 0", citation_id="doc:j1:0")
    c2 = repo.create_chunk(job2.id, sequence_number=0, text="Job 2 seq 0", citation_id="doc:j2:0")

    assert c1.sequence_number == 0
    assert c2.sequence_number == 0
    assert c1.job_id != c2.job_id


# =============================================================================
# 7. Input Boundaries, Pagination, and Validation
# =============================================================================

def test_validation_input_bounds_and_types(db_session):
    """Verify strict type and boundary checking for all fields before SQL."""
    user = create_user(db_session)
    doc = create_document(db_session, user.id, "bounds.txt")
    repo = DocumentExtractionRepository(db_session, user.id, doc.id)

    job = repo.create_job()
    repo.start_job(job.id)

    # Boolean rejected as integer
    with pytest.raises(DocumentExtractionValidationError):
        repo.create_job(max_attempts=True)  # type: ignore[arg-type]

    # Negative max_attempts rejected
    with pytest.raises(DocumentExtractionValidationError) as exc_info:
        repo.create_job(max_attempts=0)
    assert str(exc_info.value) == ERROR_INVALID_ATTEMPTS

    # Empty chunk text rejected
    with pytest.raises(DocumentExtractionValidationError) as exc_info:
        repo.create_chunk(job.id, sequence_number=0, text="", citation_id="doc:b:0")
    assert str(exc_info.value) == ERROR_INVALID_CHUNK_TEXT

    # Whitespace-only chunk text rejected
    with pytest.raises(DocumentExtractionValidationError) as exc_info:
        repo.create_chunk(job.id, sequence_number=0, text="   \t\n  ", citation_id="doc:b:0")
    assert str(exc_info.value) == ERROR_INVALID_CHUNK_TEXT

    # Null byte in chunk text rejected
    with pytest.raises(DocumentExtractionValidationError) as exc_info:
        repo.create_chunk(job.id, sequence_number=0, text="hello\x00world", citation_id="doc:b:0")
    assert str(exc_info.value) == ERROR_INVALID_CHUNK_TEXT

    # Invalid page number rejected
    with pytest.raises(DocumentExtractionValidationError) as exc_info:
        repo.create_chunk(job.id, sequence_number=0, text="Valid text", citation_id="doc:b:0", page_number=0)
    assert str(exc_info.value) == ERROR_INVALID_PAGE_NUMBER

    # Invalid character locators rejected (end < start)
    with pytest.raises(DocumentExtractionValidationError) as exc_info:
        repo.create_chunk(job.id, sequence_number=0, text="Valid text", citation_id="doc:b:0", start_char=50, end_char=10)
    assert str(exc_info.value) == ERROR_INVALID_CHAR_LOCATORS

    # Whitespace in citation_id rejected
    with pytest.raises(DocumentExtractionValidationError) as exc_info:
        repo.create_chunk(job.id, sequence_number=0, text="Valid text", citation_id="doc with spaces:0")
    assert str(exc_info.value) == ERROR_INVALID_CITATION_ID


def test_keyset_pagination_and_limits(db_session):
    """Test deterministic keyset pagination for listing jobs and chunks."""
    user = create_user(db_session)
    doc = create_document(db_session, user.id, "pagination.txt")
    repo = DocumentExtractionRepository(db_session, user.id, doc.id)

    # Invalid limit rejected
    with pytest.raises(DocumentExtractionValidationError) as exc_info:
        repo.list_jobs(limit=0)
    assert str(exc_info.value) == ERROR_INVALID_LIMIT

    with pytest.raises(DocumentExtractionValidationError):
        repo.list_jobs(limit=501)

    # Create 5 jobs
    jobs = [repo.create_job() for _ in range(5)]
    sorted_jobs = sorted(jobs, key=lambda j: j.id)

    page1 = repo.list_jobs(limit=2)
    assert len(page1) == 2
    assert page1[0].id == sorted_jobs[0].id
    assert page1[1].id == sorted_jobs[1].id

    page2 = repo.list_jobs(limit=2, after_id=page1[-1].id)
    assert len(page2) == 2
    assert page2[0].id == sorted_jobs[2].id
    assert page2[1].id == sorted_jobs[3].id

    page3 = repo.list_jobs(limit=2, after_id=page2[-1].id)
    assert len(page3) == 1
    assert page3[0].id == sorted_jobs[4].id

    page4 = repo.list_jobs(limit=2, after_id=page3[-1].id)
    assert len(page4) == 0

    # Create 5 chunks in job 0
    active_job = jobs[0]
    repo.start_job(active_job.id)
    for i in range(5):
        repo.create_chunk(
            active_job.id,
            sequence_number=i,
            text=f"Chunk paragraph {i}",
            citation_id=f"doc:p:{i}",
        )

    chunk_page1 = repo.list_chunks(active_job.id, limit=3)
    assert len(chunk_page1) == 3
    assert [c.sequence_number for c in chunk_page1] == [0, 1, 2]

    chunk_page2 = repo.list_chunks(active_job.id, limit=3, after_sequence=2)
    assert len(chunk_page2) == 2
    assert [c.sequence_number for c in chunk_page2] == [3, 4]


# =============================================================================
# 8. Malformed and Hostile Metadata
# =============================================================================

def test_malformed_metadata_rejected(db_session):
    """Verify metadata validation rejects disallowed types, keys, and patterns."""
    user = create_user(db_session)
    doc = create_document(db_session, user.id, "meta.txt")
    repo = DocumentExtractionRepository(db_session, user.id, doc.id)

    # Non-dict rejected
    with pytest.raises(DocumentExtractionValidationError) as exc_info:
        repo.create_job(metadata="not-a-dict")  # type: ignore[arg-type]
    assert str(exc_info.value) == ERROR_INVALID_METADATA

    # Forbidden exact keys
    forbidden_keys = [
        "prompt", "system_prompt", "token", "bearer", "api_key",
        "secret", "password", "credentials", "raw_error", "traceback",
        "learner_payload", "learner_state", "learner_blob", "storage_path",
    ]
    for key in forbidden_keys:
        with pytest.raises(DocumentExtractionValidationError) as exc_info:
            repo.create_job(metadata={key: "value"})
        assert str(exc_info.value) == ERROR_INVALID_METADATA

    # Bearer token pattern in value
    with pytest.raises(DocumentExtractionValidationError) as exc_info:
        repo.create_job(metadata={"note": "Bearer secret_token_xyz"})
    assert str(exc_info.value) == ERROR_INVALID_METADATA

    # Non-finite float
    with pytest.raises(DocumentExtractionValidationError):
        repo.create_job(metadata={"score": float("nan")})

    with pytest.raises(DocumentExtractionValidationError):
        repo.create_job(metadata={"score": float("inf")})

    # Excessive nesting depth (> 10)
    nested: dict[str, Any] = {"level": 1}
    curr = nested
    for i in range(12):
        curr["child"] = {"level": i + 2}
        curr = curr["child"]
    with pytest.raises(DocumentExtractionValidationError):
        repo.create_job(metadata=nested)


# =============================================================================
# 9. Hostile Timestamps and Error Redaction
# =============================================================================

def test_hostile_timestamp_redaction(db_session):
    """Hostile timestamp exceptions must be caught and redacted."""
    user = create_user(db_session)
    doc = create_document(db_session, user.id, "tz.txt")
    repo = DocumentExtractionRepository(db_session, user.id, doc.id)

    # Naive datetime rejected
    naive_dt = datetime.now()
    with pytest.raises(DocumentExtractionValidationError) as exc_info:
        repo.create_job(requested_at=naive_dt)
    assert str(exc_info.value) == ERROR_INVALID_TIMESTAMP

    # Hostile custom timezone that raises with sensitive data
    class HostileTz(tzinfo):
        def utcoffset(self, dt):
            raise RuntimeError("CRITICAL_DATABASE_SECRET_KEY_EXPOSURE")

        def dst(self, dt):
            return timedelta(0)

        def tzname(self, dt):
            return "Hostile"

    hostile_dt = datetime(2026, 11, 22, 12, 0, tzinfo=HostileTz())
    with pytest.raises(DocumentExtractionValidationError) as exc_info:
        repo.create_job(requested_at=hostile_dt)

    assert str(exc_info.value) == ERROR_INVALID_TIMESTAMP
    assert "CRITICAL_DATABASE_SECRET_KEY_EXPOSURE" not in str(exc_info.value)
    assert exc_info.value.__cause__ is None


def test_caller_controlled_values_never_reflected_in_errors(db_session):
    """Untrusted inputs must never be reflected in exception messages."""
    user = create_user(db_session)
    repo = DocumentExtractionRepository(db_session, user.id)

    hostile_string = "<script>alert('xss');</script>SECRET_TOKEN_12345"

    with pytest.raises(DocumentExtractionValidationError) as exc_info:
        repo.get_job(hostile_string)
    assert hostile_string not in str(exc_info.value)

    with pytest.raises(DocumentExtractionValidationError) as exc_info:
        repo.create_job(document_id=hostile_string)
    assert hostile_string not in str(exc_info.value)


# =============================================================================
# 10. Transaction Ownership and Rollback
# =============================================================================

def test_caller_transaction_ownership_and_rollback(db_session):
    """Repository flushes changes but never commits, rolls back, or closes."""
    user = create_user(db_session)
    doc = create_document(db_session, user.id, "tx.txt")
    repo = DocumentExtractionRepository(db_session, user.id, doc.id)

    with patch.object(db_session, "commit") as mock_commit, \
         patch.object(db_session, "rollback") as mock_rollback, \
         patch.object(db_session, "close") as mock_close:

        job = repo.create_job()
        repo.start_job(job.id)
        repo.create_chunk(job.id, sequence_number=0, text="Tx test", citation_id="doc:tx:0")

        mock_commit.assert_not_called()
        mock_rollback.assert_not_called()
        mock_close.assert_not_called()

    # Caller explicitly rolls back: job and chunks must not persist
    db_session.rollback()

    with pytest.raises(DocumentExtractionNotFoundError):
        repo.get_job(job.id)


# =============================================================================
# 11. No Content or Learner Blobs Beyond Bounded Chunk Text
# =============================================================================

def test_no_learner_or_storage_blobs_in_chunks(db_session):
    """Ensure chunk records do not store document bytes, storage paths, or learner payloads."""
    user = create_user(db_session)
    doc = create_document(db_session, user.id, "leak-check.txt")
    repo = DocumentExtractionRepository(db_session, user.id, doc.id)

    job = repo.create_job()
    repo.start_job(job.id)
    chunk = repo.create_chunk(
        job.id,
        sequence_number=0,
        text="Normal educational chunk.",
        citation_id="doc:leak:0",
        page_number=1,
        section="Chapter 1",
    )

    # Query the raw table row
    raw_row = db_session.execute(
        select(DocumentChunk.__table__).where(DocumentChunk.__table__.c.id == chunk.id)
    ).mappings().one()

    row_keys = set(raw_row.keys())
    # Verify exact allowed columns only
    assert "storage_key" not in row_keys
    assert "storage_path" not in row_keys
    assert "learner_state" not in row_keys
    assert "learner_blob" not in row_keys
    assert "learner_payload" not in row_keys
    assert "raw_bytes" not in row_keys
    assert "bytes" not in row_keys

    # Locators are stored in separate columns from text
    assert raw_row["text"] == "Normal educational chunk."
    assert raw_row["citation_id"] == "doc:leak:0"
    assert raw_row["page_number"] == 1
    assert raw_row["section"] == "Chapter 1"
    assert raw_row["start_char"] is None
    assert raw_row["end_char"] is None
    assert raw_row["sequence_number"] == 0

    # Ensure forbidden learner and storage payloads are rejected without depending on unrelated tables
    forbidden_payloads = [
        {"learner_payload": "learner_data"},
        {"learner_state": {"score": 100}},
        {"learner_blob": "blob"},
        {"storage_path": "/var/data/doc.pdf"},
        {"storage_key": "cas/sha256/abc"},
        {"raw_bytes": "raw_pdf_bytes"},
    ]
    for forbidden in forbidden_payloads:
        with pytest.raises(DocumentExtractionValidationError):
            repo.create_job(metadata=forbidden)

        with pytest.raises(DocumentExtractionValidationError):
            repo.create_chunks(
                job.id,
                [
                    {
                        "sequence_number": 99,
                        "text": "Valid text",
                        "citation_id": "doc:leak:99",
                        **forbidden,
                    }
                ],
            )
