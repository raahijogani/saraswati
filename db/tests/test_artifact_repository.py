"""PostgreSQL integration tests for ArtifactRepository and artifact schema foundation."""

from dataclasses import FrozenInstanceError
from datetime import datetime, timedelta, timezone, tzinfo
from unittest.mock import patch
import uuid
import pytest
from sqlalchemy import func, inspect, select, text
from sqlalchemy.exc import IntegrityError

from saraswati_db.artifact_repository import (
    DEFAULT_LIST_LIMIT,
    ArtifactConceptNotFoundError,
    ArtifactDuplicateVersionError,
    ArtifactKind,
    ArtifactNotFoundError,
    ArtifactRepository,
    ArtifactRepositoryError,
    ArtifactSnapshot,
    ArtifactSourceType,
    ArtifactValidationError,
    ERROR_ARTIFACT_NOT_FOUND,
    ERROR_CONCEPT_NOT_FOUND,
    ERROR_DUPLICATE_VERSION,
    ERROR_INVALID_ARTIFACT_ID,
    ERROR_INVALID_BYTE_SIZE,
    ERROR_INVALID_CONCEPT_ID,
    ERROR_INVALID_KIND,
    ERROR_INVALID_LESSON_PLAN_ID,
    ERROR_INVALID_LIMIT,
    ERROR_INVALID_MEDIA_TYPE,
    ERROR_INVALID_METADATA,
    ERROR_INVALID_OWNER_ID,
    ERROR_INVALID_PROVENANCE,
    ERROR_INVALID_SESSION_ID,
    ERROR_INVALID_SHA256_DIGEST,
    ERROR_INVALID_SOURCE_TYPE,
    ERROR_INVALID_STORAGE_KEY,
    ERROR_INVALID_TIMESTAMP,
    ERROR_INVALID_VERSION,
    ERROR_LESSON_PLAN_NOT_FOUND,
    VALID_ARTIFACT_KINDS,
    VALID_MEDIA_TYPES,
    VALID_SOURCE_TYPES,
)
from saraswati_db.models import (
    Artifact,
    Concept,
    LessonPlan,
    User,
)

VALID_DIGEST = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
VALID_STORAGE_KEY = "artifacts/cas/e3/b0c44298fc1c149afbf4c8996fb924"


def create_user(db_session) -> User:
    """Helper to create a user in the test database."""
    user = User(id=uuid.uuid4())
    db_session.add(user)
    db_session.flush()
    return user


def create_concept(db_session, owner_id: uuid.UUID, title: str = "Test Concept") -> Concept:
    """Helper to create a concept in the test database."""
    concept = Concept(id=uuid.uuid4(), owner_id=owner_id, title=title)
    db_session.add(concept)
    db_session.flush()
    return concept


def create_lesson_plan(db_session, owner_id: uuid.UUID, target_concept_id: uuid.UUID, title: str = "Plan") -> LessonPlan:
    """Helper to create a lesson plan in the test database."""
    plan = LessonPlan(id=uuid.uuid4(), owner_id=owner_id, target_concept_id=target_concept_id, title=title)
    db_session.add(plan)
    db_session.flush()
    return plan


# =============================================================================
# 1. Basic CRUD and Creation Defaults
# =============================================================================

def test_create_artifact_defaults_and_snapshot_immutability(db_session):
    """Test artifact creation assigns defaults and returns immutable projection."""
    user = create_user(db_session)
    repo = ArtifactRepository(db_session, user.id)

    snapshot = repo.create(
        artifact_kind="diagram",
        media_type="image/svg+xml",
        byte_size=2048,
        sha256_digest=VALID_DIGEST,
        storage_key=VALID_STORAGE_KEY,
    )

    assert isinstance(snapshot, ArtifactSnapshot)
    assert snapshot.owner_id == user.id
    assert snapshot.artifact_id == snapshot.id
    assert snapshot.version == 1
    assert snapshot.artifact_kind == "diagram"
    assert snapshot.kind == "diagram"
    assert snapshot.media_type == "image/svg+xml"
    assert snapshot.byte_size == 2048
    assert snapshot.sha256_digest == VALID_DIGEST
    assert snapshot.digest == VALID_DIGEST
    assert snapshot.storage_key == VALID_STORAGE_KEY
    assert snapshot.source_type == "generated"
    assert snapshot.is_generated is True
    assert snapshot.is_uploaded is False
    assert snapshot.concept_id is None
    assert snapshot.session_id is None
    assert snapshot.lesson_plan_id is None
    assert snapshot.source_citation_ids == ()
    assert snapshot.citation_ids == []
    assert snapshot.provenance == []
    assert snapshot.metadata is None
    assert snapshot.created_at.tzinfo == timezone.utc
    assert snapshot.updated_at.tzinfo == timezone.utc


def test_create_artifact_with_all_fields(db_session):
    """Test artifact creation with all optional fields and aliases."""
    user = create_user(db_session)
    concept = create_concept(db_session, user.id)
    plan = create_lesson_plan(db_session, user.id, concept.id)
    session_id = uuid.uuid4()
    repo = ArtifactRepository(db_session, user.id)

    snapshot = repo.create(
        kind="visualization",
        media_type="text/html",
        byte_size=4096,
        digest=VALID_DIGEST,
        storage_key="vis/demo-1",
        concept_id=concept.id,
        session_id=session_id,
        lesson_id=plan.id,
        source_type="generated",
        citation_ids=["chunk-1", "chunk-2"],
        metadata={"title": "Interactive demo", "dimensions": {"w": 800, "h": 600}},
    )

    assert snapshot.concept_id == concept.id
    assert snapshot.session_id == session_id
    assert snapshot.lesson_plan_id == plan.id
    assert snapshot.lesson_id == plan.id
    assert snapshot.kind == "visualization"
    assert snapshot.source_citation_ids == ("chunk-1", "chunk-2")
    assert snapshot.citation_ids == ["chunk-1", "chunk-2"]
    assert snapshot.provenance == ["chunk-1", "chunk-2"]
    assert snapshot.metadata == {"title": "Interactive demo", "dimensions": {"w": 800, "h": 600}}


def test_get_and_get_by_id(db_session):
    """Test retrieving artifact by artifact_id and row id."""
    user = create_user(db_session)
    repo = ArtifactRepository(db_session, user.id)

    created = repo.create(
        kind="exercise",
        media_type="application/json",
        byte_size=1024,
        digest=VALID_DIGEST,
        storage_key=VALID_STORAGE_KEY,
    )

    fetched_by_artifact = repo.get(created.artifact_id)
    assert fetched_by_artifact.id == created.id

    fetched_by_row = repo.get_by_id(created.id)
    assert fetched_by_row.id == created.id


def test_delete_artifact_single_version_and_all_versions(db_session):
    """Test deleting specific artifact version vs all versions."""
    user = create_user(db_session)
    repo = ArtifactRepository(db_session, user.id)

    v1 = repo.create(
        kind="notes",
        media_type="text/markdown",
        byte_size=512,
        digest=VALID_DIGEST,
        storage_key="notes/v1",
    )
    v2 = repo.create_version(
        v1.artifact_id,
        byte_size=1024,
        storage_key="notes/v2",
        digest=VALID_DIGEST,
    )

    # Delete v1 only
    repo.delete(v1.artifact_id, version=1)
    with pytest.raises(ArtifactNotFoundError):
        repo.get_version(v1.artifact_id, 1)

    # v2 still accessible
    assert repo.get_version(v1.artifact_id, 2).id == v2.id

    # Delete remaining versions
    repo.delete(v1.artifact_id)
    with pytest.raises(ArtifactNotFoundError):
        repo.get(v1.artifact_id)


# =============================================================================
# 2. Owner Isolation
# =============================================================================

def test_owner_isolation_across_users(db_session):
    """Ensure User A and User B cannot read or modify each other's artifacts."""
    user_a = create_user(db_session)
    user_b = create_user(db_session)

    repo_a = ArtifactRepository(db_session, user_a.id)
    repo_b = ArtifactRepository(db_session, user_b.id)

    art_a = repo_a.create(
        kind="diagram",
        media_type="image/svg+xml",
        byte_size=1000,
        digest=VALID_DIGEST,
        storage_key="user_a/diag",
    )

    # User B cannot get, get_version, list_versions, or delete User A's artifact
    with pytest.raises(ArtifactNotFoundError) as exc_get:
        repo_b.get(art_a.artifact_id)
    assert str(exc_get.value) == ERROR_ARTIFACT_NOT_FOUND

    with pytest.raises(ArtifactNotFoundError) as exc_v:
        repo_b.get_version(art_a.artifact_id, 1)
    assert str(exc_v.value) == ERROR_ARTIFACT_NOT_FOUND

    with pytest.raises(ArtifactNotFoundError) as exc_lv:
        repo_b.list_versions(art_a.artifact_id)
    assert str(exc_lv.value) == ERROR_ARTIFACT_NOT_FOUND

    with pytest.raises(ArtifactNotFoundError) as exc_del:
        repo_b.delete(art_a.artifact_id)
    assert str(exc_del.value) == ERROR_ARTIFACT_NOT_FOUND

    # User B's list does not include User A's artifact
    list_b = repo_b.list()
    assert len(list_b) == 0


def test_foreign_and_missing_artifacts_raise_identical_error(db_session):
    """Missing and foreign artifact IDs must raise indistinguishable error."""
    user_a = create_user(db_session)
    user_b = create_user(db_session)
    repo_a = ArtifactRepository(db_session, user_a.id)
    repo_b = ArtifactRepository(db_session, user_b.id)

    art_b = repo_b.create(
        kind="code",
        media_type="text/plain",
        byte_size=500,
        digest=VALID_DIGEST,
        storage_key="b/code",
    )
    missing_id = uuid.uuid4()

    with pytest.raises(ArtifactNotFoundError) as exc_missing:
        repo_a.get(missing_id)
    with pytest.raises(ArtifactNotFoundError) as exc_foreign:
        repo_a.get(art_b.artifact_id)

    assert str(exc_missing.value) == ERROR_ARTIFACT_NOT_FOUND
    assert str(exc_foreign.value) == ERROR_ARTIFACT_NOT_FOUND
    assert str(missing_id) not in str(exc_missing.value)
    assert str(art_b.artifact_id) not in str(exc_foreign.value)


# =============================================================================
# 3. Concept and Session Linkage
# =============================================================================

def test_concept_linkage_and_filtering(db_session):
    """Verify artifacts can be linked to owned concepts and filtered by concept_id."""
    user = create_user(db_session)
    c1 = create_concept(db_session, user.id, "Concept 1")
    c2 = create_concept(db_session, user.id, "Concept 2")
    repo = ArtifactRepository(db_session, user.id)

    art_c1 = repo.create(
        kind="diagram",
        media_type="image/svg+xml",
        byte_size=1024,
        digest=VALID_DIGEST,
        storage_key="c1/diag",
        concept_id=c1.id,
    )
    art_c2 = repo.create(
        kind="diagram",
        media_type="image/svg+xml",
        byte_size=1024,
        digest=VALID_DIGEST,
        storage_key="c2/diag",
        concept_id=c2.id,
    )
    art_unlinked = repo.create(
        kind="diagram",
        media_type="image/svg+xml",
        byte_size=1024,
        digest=VALID_DIGEST,
        storage_key="unlinked/diag",
    )

    # Filter by c1
    results_c1 = repo.list(concept_id=c1.id)
    assert len(results_c1) == 1
    assert results_c1[0].id == art_c1.id

    # Filter by c2
    results_c2 = repo.list(concept_id=c2.id)
    assert len(results_c2) == 1
    assert results_c2[0].id == art_c2.id


def test_session_linkage_and_filtering(db_session):
    """Verify artifacts can be linked to session_id and filtered."""
    user = create_user(db_session)
    repo = ArtifactRepository(db_session, user.id)
    session1 = uuid.uuid4()
    session2 = uuid.uuid4()

    art1 = repo.create(
        kind="exercise",
        media_type="application/json",
        byte_size=100,
        digest=VALID_DIGEST,
        storage_key="s1/ex",
        session_id=session1,
    )
    art2 = repo.create(
        kind="exercise",
        media_type="application/json",
        byte_size=100,
        digest=VALID_DIGEST,
        storage_key="s2/ex",
        session_id=session2,
    )

    list_s1 = repo.list(session_id=session1)
    assert len(list_s1) == 1
    assert list_s1[0].id == art1.id

    list_s2 = repo.list(session_id=session2)
    assert len(list_s2) == 1
    assert list_s2[0].id == art2.id


def test_concept_and_session_combined(db_session):
    """Verify artifacts with both concept_id and session_id linkage."""
    user = create_user(db_session)
    concept = create_concept(db_session, user.id)
    session_id = uuid.uuid4()
    repo = ArtifactRepository(db_session, user.id)

    art = repo.create(
        kind="notes",
        media_type="text/markdown",
        byte_size=300,
        digest=VALID_DIGEST,
        storage_key="cs/notes",
        concept_id=concept.id,
        session_id=session_id,
    )

    results = repo.list(concept_id=concept.id, session_id=session_id)
    assert len(results) == 1
    assert results[0].id == art.id


# =============================================================================
# 4. Provenance and Citation IDs
# =============================================================================

def test_provenance_citations_persistence_and_immutability(db_session):
    """Verify source citation IDs are safely persisted and exposed as immutable projections."""
    user = create_user(db_session)
    repo = ArtifactRepository(db_session, user.id)

    citations = ["chunk-doc-001", "chunk-doc-002", "web-source-abc"]
    snapshot = repo.create(
        kind="document",
        media_type="text/markdown",
        byte_size=1500,
        digest=VALID_DIGEST,
        storage_key="docs/summary",
        source_citation_ids=citations,
    )

    assert snapshot.source_citation_ids == tuple(citations)
    assert snapshot.citation_ids == citations
    assert snapshot.provenance == citations

    # Ensure mutating the returned list does not affect snapshot tuple
    snapshot.citation_ids.append("injected-chunk")
    assert snapshot.source_citation_ids == tuple(citations)


def test_provenance_validation_rejects_malformed_entries(db_session):
    """Verify malformed citation IDs (whitespace, control chars, types) are rejected."""
    user = create_user(db_session)
    repo = ArtifactRepository(db_session, user.id)

    # Boolean in citations list
    with pytest.raises(ArtifactValidationError) as exc:
        repo.create(
            kind="notes",
            media_type="text/plain",
            byte_size=10,
            digest=VALID_DIGEST,
            storage_key="bad/cite1",
            citation_ids=["valid-cite", True],
        )
    assert str(exc.value) == ERROR_INVALID_PROVENANCE

    # Citation with whitespace
    with pytest.raises(ArtifactValidationError) as exc:
        repo.create(
            kind="notes",
            media_type="text/plain",
            byte_size=10,
            digest=VALID_DIGEST,
            storage_key="bad/cite2",
            citation_ids=["has space in id"],
        )
    assert str(exc.value) == ERROR_INVALID_PROVENANCE

    # Citation with control character
    with pytest.raises(ArtifactValidationError) as exc:
        repo.create(
            kind="notes",
            media_type="text/plain",
            byte_size=10,
            digest=VALID_DIGEST,
            storage_key="bad/cite3",
            citation_ids=["ctrl\x00id"],
        )
    assert str(exc.value) == ERROR_INVALID_PROVENANCE


# =============================================================================
# 5. Version Lookup and History
# =============================================================================

def test_version_creation_and_history_lookup(db_session):
    """Verify artifact version sequence, get_version, and list_versions."""
    user = create_user(db_session)
    repo = ArtifactRepository(db_session, user.id)

    v1 = repo.create(
        kind="diagram",
        media_type="image/svg+xml",
        byte_size=1000,
        digest=VALID_DIGEST,
        storage_key="v1/svg",
    )
    v2 = repo.create_version(
        v1.artifact_id,
        byte_size=1200,
        digest=VALID_DIGEST,
        storage_key="v2/svg",
    )
    v3 = repo.create_version(
        v1.artifact_id,
        byte_size=1400,
        digest=VALID_DIGEST,
        storage_key="v3/svg",
    )

    assert v1.version == 1
    assert v2.version == 2
    assert v3.version == 3

    # get_version checks
    fetched_v1 = repo.get_version(v1.artifact_id, 1)
    fetched_v2 = repo.get_version(v1.artifact_id, 2)
    fetched_v3 = repo.get_version(v1.artifact_id, 3)

    assert fetched_v1.id == v1.id
    assert fetched_v2.id == v2.id
    assert fetched_v3.id == v3.id

    # get_latest_version check
    latest = repo.get_latest_version(v1.artifact_id)
    assert latest.version == 3
    assert latest.id == v3.id

    # list_versions check (deterministic ascending order)
    history = repo.list_versions(v1.artifact_id)
    assert [h.version for h in history] == [1, 2, 3]
    assert [h.id for h in history] == [v1.id, v2.id, v3.id]


def test_duplicate_version_rejected(db_session):
    """Verify duplicate version for same owner and artifact_id is rejected."""
    user = create_user(db_session)
    repo = ArtifactRepository(db_session, user.id)

    v1 = repo.create(
        kind="document",
        media_type="text/markdown",
        byte_size=500,
        digest=VALID_DIGEST,
        storage_key="dup/v1",
    )

    # Attempt to insert version 1 again
    with pytest.raises(ArtifactDuplicateVersionError) as exc:
        repo.create(
            artifact_id=v1.artifact_id,
            version=1,
            kind="document",
            media_type="text/markdown",
            byte_size=600,
            digest=VALID_DIGEST,
            storage_key="dup/v1_again",
        )
    assert str(exc.value) == ERROR_DUPLICATE_VERSION


# =============================================================================
# 6. Generated vs Uploaded Discriminator
# =============================================================================

def test_generated_vs_uploaded_discriminator_and_filtering(db_session):
    """Verify source_type discriminator distinguishes generated and uploaded artifacts."""
    user = create_user(db_session)
    repo = ArtifactRepository(db_session, user.id)

    gen_art = repo.create(
        kind="diagram",
        media_type="image/svg+xml",
        byte_size=1000,
        digest=VALID_DIGEST,
        storage_key="gen/diag",
        source_type="generated",
    )
    upl_art = repo.create(
        kind="document",
        media_type="application/pdf",
        byte_size=5000,
        digest=VALID_DIGEST,
        storage_key="upl/doc",
        source_type="uploaded",
    )

    assert gen_art.source_type == "generated"
    assert gen_art.is_generated is True
    assert gen_art.is_uploaded is False

    assert upl_art.source_type == "uploaded"
    assert upl_art.is_generated is False
    assert upl_art.is_uploaded is True

    # Filter list by source_type
    gen_list = repo.list(source_type="generated")
    assert any(a.id == gen_art.id for a in gen_list)
    assert not any(a.id == upl_art.id for a in gen_list)

    upl_list = repo.list(source_type="uploaded")
    assert any(a.id == upl_art.id for a in upl_list)
    assert not any(a.id == gen_art.id for a in upl_list)


def test_invalid_source_type_rejected(db_session):
    """Verify non-supported source_type values are rejected."""
    user = create_user(db_session)
    repo = ArtifactRepository(db_session, user.id)

    with pytest.raises(ArtifactValidationError) as exc:
        repo.create(
            kind="diagram",
            media_type="image/svg+xml",
            byte_size=1000,
            digest=VALID_DIGEST,
            storage_key="bad/type",
            source_type="external",
        )
    assert str(exc.value) == ERROR_INVALID_SOURCE_TYPE


# =============================================================================
# 7. Cascade and Foreign Denial
# =============================================================================

def test_foreign_concept_denial_pre_sql_and_db_constraint(db_session):
    """Referencing another user's concept is denied by repository and DB constraint."""
    user1 = create_user(db_session)
    user2 = create_user(db_session)
    concept2 = create_concept(db_session, user2.id, "User 2 Concept")
    repo1 = ArtifactRepository(db_session, user1.id)

    # Repository pre-SQL check denies foreign concept
    with pytest.raises(ArtifactConceptNotFoundError) as exc:
        repo1.create(
            kind="diagram",
            media_type="image/svg+xml",
            byte_size=1000,
            digest=VALID_DIGEST,
            storage_key="denial/diag",
            concept_id=concept2.id,
        )
    assert str(exc.value) == ERROR_CONCEPT_NOT_FOUND

    # Direct SQL check verifies composite foreign key constraint rejects mismatch
    hostile_artifact = Artifact(
        id=uuid.uuid4(),
        owner_id=user1.id,
        artifact_id=uuid.uuid4(),
        version=1,
        concept_id=concept2.id,
        artifact_kind="diagram",
        media_type="image/svg+xml",
        byte_size=1000,
        sha256_digest=VALID_DIGEST,
        storage_key="direct_sql/foreign",
        source_type="generated",
        source_citation_ids=[],
    )
    db_session.add(hostile_artifact)
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()


def test_foreign_lesson_plan_denial(db_session):
    """Referencing another user's lesson plan is denied."""
    user1 = create_user(db_session)
    user2 = create_user(db_session)
    c2 = create_concept(db_session, user2.id)
    plan2 = create_lesson_plan(db_session, user2.id, c2.id)
    repo1 = ArtifactRepository(db_session, user1.id)

    with pytest.raises(ArtifactNotFoundError) as exc:
        repo1.create(
            kind="exercise",
            media_type="application/json",
            byte_size=100,
            digest=VALID_DIGEST,
            storage_key="plan_denial/ex",
            lesson_plan_id=plan2.id,
        )
    assert str(exc.value) == ERROR_LESSON_PLAN_NOT_FOUND


def test_cascade_delete_user_deletes_artifacts(db_session):
    """Deleting a user cascade-deletes all associated artifacts."""
    user = create_user(db_session)
    repo = ArtifactRepository(db_session, user.id)

    art = repo.create(
        kind="notes",
        media_type="text/markdown",
        byte_size=100,
        digest=VALID_DIGEST,
        storage_key="cascade/user",
    )

    db_session.delete(user)
    db_session.flush()

    count = db_session.execute(
        select(func.count()).select_from(Artifact).where(Artifact.id == art.id)
    ).scalar()
    assert count == 0


def test_cascade_delete_concept_deletes_linked_artifacts(db_session):
    """Deleting a concept cascade-deletes artifacts linked to that concept."""
    user = create_user(db_session)
    concept = create_concept(db_session, user.id)
    repo = ArtifactRepository(db_session, user.id)

    art = repo.create(
        kind="diagram",
        media_type="image/svg+xml",
        byte_size=500,
        digest=VALID_DIGEST,
        storage_key="cascade/concept",
        concept_id=concept.id,
    )

    db_session.delete(concept)
    db_session.flush()

    count = db_session.execute(
        select(func.count()).select_from(Artifact).where(Artifact.id == art.id)
    ).scalar()
    assert count == 0


# =============================================================================
# 8. Transaction Ownership and Rollback
# =============================================================================

def test_caller_transaction_ownership_commit_rollback_close_not_called(db_session):
    """Repository flushes changes but never commits, rolls back, or closes session."""
    user = create_user(db_session)
    repo = ArtifactRepository(db_session, user.id)

    with patch.object(db_session, "commit") as mock_commit, \
         patch.object(db_session, "rollback") as mock_rollback, \
         patch.object(db_session, "close") as mock_close:

        art = repo.create(
            kind="diagram",
            media_type="image/svg+xml",
            byte_size=1000,
            digest=VALID_DIGEST,
            storage_key="tx/test",
        )
        repo.create_version(
            art.artifact_id,
            byte_size=1200,
            digest=VALID_DIGEST,
            storage_key="tx/test_v2",
        )
        repo.delete(art.artifact_id, version=2)

        mock_commit.assert_not_called()
        mock_rollback.assert_not_called()
        mock_close.assert_not_called()


def test_caller_rollback_discards_uncommitted_artifacts(db_session):
    """Uncommitted artifacts are cleanly rolled back by the caller."""
    user = create_user(db_session)
    repo = ArtifactRepository(db_session, user.id)

    art = repo.create(
        kind="notes",
        media_type="text/markdown",
        byte_size=200,
        digest=VALID_DIGEST,
        storage_key="rb/notes",
    )
    assert repo.get(art.id).id == art.id

    db_session.rollback()

    with pytest.raises(ArtifactNotFoundError):
        repo.get(art.id)


# =============================================================================
# 9. Snapshot Immutability and Projection
# =============================================================================

def test_snapshot_frozen_instance_error_on_mutation(db_session):
    """ArtifactSnapshot is frozen; direct attribute assignment raises FrozenInstanceError."""
    user = create_user(db_session)
    repo = ArtifactRepository(db_session, user.id)

    snap = repo.create(
        kind="diagram",
        media_type="image/svg+xml",
        byte_size=1000,
        digest=VALID_DIGEST,
        storage_key="snap/immutable",
    )

    with pytest.raises(FrozenInstanceError):
        snap.byte_size = 9999

    with pytest.raises(FrozenInstanceError):
        snap.version = 2


def test_nested_metadata_mutation_does_not_mutate_snapshot_or_db(db_session):
    """Mutating returned metadata dictionary does not affect stored state."""
    user = create_user(db_session)
    repo = ArtifactRepository(db_session, user.id)

    snap = repo.create(
        kind="notes",
        media_type="text/markdown",
        byte_size=100,
        digest=VALID_DIGEST,
        storage_key="snap/meta",
        metadata={"tags": ["intro", "math"]},
    )

    meta = snap.artifact_metadata
    meta["tags"].append("hacked")

    refetched = repo.get(snap.id)
    assert refetched.metadata == {"tags": ["intro", "math"]}


# =============================================================================
# 10. Direct SQL Checks (Table, Columns, Constraints)
# =============================================================================

def test_sql_schema_table_and_indexes_exist(engine):
    """Verify table, columns, and indexes created by migration."""
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    assert "artifacts" in tables

    columns = {col["name"]: col for col in inspector.get_columns("artifacts")}
    expected_cols = {
        "id",
        "owner_id",
        "artifact_id",
        "version",
        "concept_id",
        "session_id",
        "lesson_plan_id",
        "artifact_kind",
        "media_type",
        "byte_size",
        "sha256_digest",
        "storage_key",
        "source_type",
        "source_citation_ids",
        "metadata",
        "created_at",
        "updated_at",
    }
    assert expected_cols.issubset(set(columns.keys()))
    assert columns["created_at"]["type"].timezone is True
    assert columns["updated_at"]["type"].timezone is True

    indexes = {ix["name"] for ix in inspector.get_indexes("artifacts")}
    assert "ix_artifacts_owner_id" in indexes
    assert "ix_artifacts_owner_artifact_id" in indexes
    assert "ix_artifacts_owner_artifact_version" in indexes
    assert "ix_artifacts_owner_concept_id" in indexes
    assert "ix_artifacts_owner_session_id" in indexes
    assert "ix_artifacts_owner_kind" in indexes


def test_sql_check_constraints_enforced(db_session):
    """Direct SQL check that check constraints reject invalid values."""
    user = create_user(db_session)

    # 1. Invalid kind
    with pytest.raises(IntegrityError):
        db_session.execute(
            text(
                "INSERT INTO artifacts (id, owner_id, artifact_id, version, artifact_kind, media_type, "
                "byte_size, sha256_digest, storage_key, source_type, source_citation_ids) "
                "VALUES (gen_random_uuid(), :owner_id, gen_random_uuid(), 1, 'invalid_kind', 'text/plain', "
                "100, :digest, 'valid/key', 'generated', '[]'::jsonb)"
            ),
            {"owner_id": user.id, "digest": VALID_DIGEST},
        )
        db_session.flush()
    db_session.rollback()

    # 2. Invalid media_type
    with pytest.raises(IntegrityError):
        db_session.execute(
            text(
                "INSERT INTO artifacts (id, owner_id, artifact_id, version, artifact_kind, media_type, "
                "byte_size, sha256_digest, storage_key, source_type, source_citation_ids) "
                "VALUES (gen_random_uuid(), :owner_id, gen_random_uuid(), 1, 'diagram', 'invalid/mime', "
                "100, :digest, 'valid/key', 'generated', '[]'::jsonb)"
            ),
            {"owner_id": user.id, "digest": VALID_DIGEST},
        )
        db_session.flush()
    db_session.rollback()

    # 3. Invalid byte_size <= 0
    with pytest.raises(IntegrityError):
        db_session.execute(
            text(
                "INSERT INTO artifacts (id, owner_id, artifact_id, version, artifact_kind, media_type, "
                "byte_size, sha256_digest, storage_key, source_type, source_citation_ids) "
                "VALUES (gen_random_uuid(), :owner_id, gen_random_uuid(), 1, 'diagram', 'image/svg+xml', "
                "0, :digest, 'valid/key', 'generated', '[]'::jsonb)"
            ),
            {"owner_id": user.id, "digest": VALID_DIGEST},
        )
        db_session.flush()
    db_session.rollback()

    # 4. Invalid sha256 (uppercase)
    with pytest.raises(IntegrityError):
        db_session.execute(
            text(
                "INSERT INTO artifacts (id, owner_id, artifact_id, version, artifact_kind, media_type, "
                "byte_size, sha256_digest, storage_key, source_type, source_citation_ids) "
                "VALUES (gen_random_uuid(), :owner_id, gen_random_uuid(), 1, 'diagram', 'image/svg+xml', "
                "100, :digest, 'valid/key', 'generated', '[]'::jsonb)"
            ),
            {"owner_id": user.id, "digest": VALID_DIGEST.upper()},
        )
        db_session.flush()
    db_session.rollback()

    # 5. Invalid storage_key traversal
    with pytest.raises(IntegrityError):
        db_session.execute(
            text(
                "INSERT INTO artifacts (id, owner_id, artifact_id, version, artifact_kind, media_type, "
                "byte_size, sha256_digest, storage_key, source_type, source_citation_ids) "
                "VALUES (gen_random_uuid(), :owner_id, gen_random_uuid(), 1, 'diagram', 'image/svg+xml', "
                "100, :digest, '../traversal', 'generated', '[]'::jsonb)"
            ),
            {"owner_id": user.id, "digest": VALID_DIGEST},
        )
        db_session.flush()
    db_session.rollback()


# =============================================================================
# 11. Redaction and Input Validation
# =============================================================================

def test_redaction_hostile_strings_never_reflected_in_exceptions(db_session):
    """Untrusted input strings and canary secrets are never reflected in errors."""
    user = create_user(db_session)
    repo = ArtifactRepository(db_session, user.id)

    canary = "CANARY_SECRET_LEAK_TEST_123"

    with pytest.raises(ArtifactValidationError) as exc:
        repo.get(canary)
    assert canary not in str(exc.value)

    with pytest.raises(ArtifactValidationError) as exc:
        repo.create(
            kind=canary,
            media_type="image/svg+xml",
            byte_size=100,
            digest=VALID_DIGEST,
            storage_key=VALID_STORAGE_KEY,
        )
    assert canary not in str(exc.value)

    with pytest.raises(ArtifactValidationError) as exc:
        repo.create(
            kind="diagram",
            media_type=canary,
            byte_size=100,
            digest=VALID_DIGEST,
            storage_key=VALID_STORAGE_KEY,
        )
    assert canary not in str(exc.value)


def test_redaction_hostile_timezone_callback(db_session):
    """Hostile custom tzinfo raising sensitive exception is caught and redacted."""
    user = create_user(db_session)
    repo = ArtifactRepository(db_session, user.id)

    class HostileTz(tzinfo):
        def utcoffset(self, dt):
            raise RuntimeError("CRITICAL_DATABASE_SECRET_KEY_EXPOSURE")

        def dst(self, dt):
            return timedelta(0)

        def tzname(self, dt):
            return "Hostile"

    hostile_dt = datetime(2026, 11, 23, 12, 0, tzinfo=HostileTz())
    with pytest.raises(ArtifactValidationError) as exc:
        repo.create(
            kind="diagram",
            media_type="image/svg+xml",
            byte_size=100,
            digest=VALID_DIGEST,
            storage_key=VALID_STORAGE_KEY,
            created_at=hostile_dt,
        )

    assert str(exc.value) == ERROR_INVALID_TIMESTAMP
    assert "CRITICAL_DATABASE_SECRET_KEY_EXPOSURE" not in str(exc.value)
    assert exc.value.__cause__ is None


def test_metadata_security_validation_rejects_forbidden_keys(db_session):
    """Metadata keys with tokens, prompts, credentials, or secrets are rejected."""
    user = create_user(db_session)
    repo = ArtifactRepository(db_session, user.id)

    forbidden_keys = [
        "prompt",
        "system_prompt",
        "api_key",
        "auth_token",
        "learner_payload",
        "storage_path",
        "raw_bytes",
    ]

    for fkey in forbidden_keys:
        with pytest.raises(ArtifactValidationError) as exc:
            repo.create(
                kind="notes",
                media_type="text/markdown",
                byte_size=100,
                digest=VALID_DIGEST,
                storage_key=VALID_STORAGE_KEY,
                metadata={fkey: "val"},
            )
        assert str(exc.value) == ERROR_INVALID_METADATA


def test_metadata_security_validation_rejects_credentials_and_tracebacks(db_session):
    """Bearer tokens, JWTs, PEM keys, and tracebacks in metadata are rejected."""
    user = create_user(db_session)
    repo = ArtifactRepository(db_session, user.id)

    hostile_values = [
        "Bearer secret_token_value_xyz",
        "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0",
        "-----BEGIN RSA PRIVATE KEY-----",
        "Traceback (most recent call last):",
    ]

    for hval in hostile_values:
        with pytest.raises(ArtifactValidationError) as exc:
            repo.create(
                kind="notes",
                media_type="text/markdown",
                byte_size=100,
                digest=VALID_DIGEST,
                storage_key=VALID_STORAGE_KEY,
                metadata={"info": hval},
            )
        assert str(exc.value) == ERROR_INVALID_METADATA


def test_pre_sql_type_validation_rejects_bools_and_malformed_values(db_session):
    """Bools must be rejected where ints, strings, or UUIDs are expected."""
    user = create_user(db_session)
    repo = ArtifactRepository(db_session, user.id)

    # Boolean byte_size
    with pytest.raises(ArtifactValidationError) as exc:
        repo.create(
            kind="diagram",
            media_type="image/svg+xml",
            byte_size=True,
            digest=VALID_DIGEST,
            storage_key=VALID_STORAGE_KEY,
        )
    assert str(exc.value) == ERROR_INVALID_BYTE_SIZE

    # Boolean version
    with pytest.raises(ArtifactValidationError) as exc:
        repo.create(
            kind="diagram",
            media_type="image/svg+xml",
            byte_size=100,
            version=True,
            digest=VALID_DIGEST,
            storage_key=VALID_STORAGE_KEY,
        )
    assert str(exc.value) == ERROR_INVALID_VERSION

    # Boolean concept_id
    with pytest.raises(ArtifactValidationError) as exc:
        repo.create(
            kind="diagram",
            media_type="image/svg+xml",
            byte_size=100,
            digest=VALID_DIGEST,
            storage_key=VALID_STORAGE_KEY,
            concept_id=True,
        )
    assert str(exc.value) == ERROR_INVALID_CONCEPT_ID

    # Negative byte_size
    with pytest.raises(ArtifactValidationError) as exc:
        repo.create(
            kind="diagram",
            media_type="image/svg+xml",
            byte_size=-5,
            digest=VALID_DIGEST,
            storage_key=VALID_STORAGE_KEY,
        )
    assert str(exc.value) == ERROR_INVALID_BYTE_SIZE
