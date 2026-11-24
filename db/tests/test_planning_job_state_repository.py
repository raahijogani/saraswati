"""Integration and security tests for PlanningJobStateRepository and schema foundation."""

import copy
from dataclasses import FrozenInstanceError
from datetime import datetime, timezone
import json
import subprocess
import uuid
import pytest
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from saraswati_db.agent_job_repository import AgentJobRepository
from saraswati_db.models import AgentJob, AgentRole, PlanningJobState, User
from saraswati_db.planning_job_state_repository import (
    CLOSED_JOB_STATUSES,
    CLOSED_PLANNING_STAGES,
    CLOSED_STOP_REASONS,
    DEFAULT_LIST_LIMIT,
    ERROR_AGENT_JOB_NOT_FOUND,
    ERROR_FORBIDDEN_CONTENT,
    ERROR_INVALID_LIMIT,
    ERROR_INVALID_PLANNING_DATA,
    ERROR_INVALID_ROLE,
    ERROR_PLANNING_STATE_NOT_FOUND,
    ERROR_SCHEMA_VERSION_MISMATCH,
    ERROR_SECURITY_VIOLATION,
    ERROR_STALE_WRITE_CONFLICT,
    MAX_LIST_LIMIT,
    MAX_METADATA_ENTRIES,
    MAX_PAYLOAD_SIZE_BYTES,
    MAX_SERIALIZED_STATE_CHARS,
    MAX_TITLE_CHARS,
    MAX_TOPIC_CHARS,
    MIN_TOPIC_CHARS,
    PlanningJobStateConflictError,
    PlanningJobStateNotFoundError,
    PlanningJobStateRepository,
    PlanningJobStateRepositoryError,
    PlanningJobStateSecurityError,
    PlanningJobStateSnapshot,
    PlanningJobStateValidationError,
    SCHEMA_VERSION,
)


def create_user(db_session) -> User:
    """Helper to create a test user."""
    user = User(id=uuid.uuid4())
    db_session.add(user)
    db_session.flush()
    return user


def create_job(
    db_session,
    owner_id: uuid.UUID,
    role: str = "planner",
    job_id: uuid.UUID | None = None,
) -> AgentJob:
    """Helper to create a test agent job."""
    jid = job_id or uuid.uuid4()
    job = AgentJob(
        id=jid,
        owner_id=owner_id,
        role=role,
        status="queued",
        max_turns=10,
        max_requested_output_tokens=2048,
        result_metadata=None,
    )
    db_session.add(job)
    db_session.flush()
    return job


# =============================================================================
# 1. Schema, Table, Constraints, and Indexes Verification
# =============================================================================

def test_schema_table_and_indexes(engine):
    """Verify planning_job_states table, columns, and indexes exist in PostgreSQL."""
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    assert "planning_job_states" in tables

    columns = {col["name"]: col for col in inspector.get_columns("planning_job_states")}
    expected_cols = {
        "id",
        "owner_id",
        "job_id",
        "version",
        "schema_version",
        "status",
        "current_stage",
        "topic",
        "target_concept_id",
        "target_concept_key",
        "target_concept_title",
        "stop_reason",
        "error_code",
        "error_message",
        "progress",
        "checkpoint_data",
        "serialized_state",
        "planning_metadata",
        "created_at",
        "updated_at",
    }
    assert expected_cols.issubset(set(columns.keys()))

    # Check indexes
    indexes = {ix["name"] for ix in inspector.get_indexes("planning_job_states")}
    assert "ix_planning_job_states_owner_id" in indexes
    assert "ix_planning_job_states_owner_job" in indexes
    assert "ix_planning_job_states_owner_status" in indexes
    assert "ix_planning_job_states_owner_created_at" in indexes
    assert "ix_planning_job_states_owner_updated_at" in indexes


def test_migration_roundtrip_downgrade_and_upgrade(engine):
    """Test Alembic migration downgrade to 20261123_0008 and re-upgrade to head."""
    # 1. Downgrade to 20261123_0008
    subprocess.run(
        ["alembic", "downgrade", "20261123_0008"],
        check=True,
        timeout=30,
        capture_output=True,
        text=True,
    )

    try:
        inspector = inspect(engine)
        tables = set(inspector.get_table_names())
        assert "planning_job_states" not in tables
        # Prior tables remain intact
        assert "agent_messages" in tables
        assert "agent_shared_states" in tables
        assert "artifacts" in tables
        assert "agent_jobs" in tables
        assert "users" in tables

        # 2. Re-upgrade to head (20261123_0009)
        subprocess.run(
            ["alembic", "upgrade", "head"],
            check=True,
            timeout=30,
            capture_output=True,
            text=True,
        )

        inspector_after = inspect(engine)
        tables_after = set(inspector_after.get_table_names())
        assert "planning_job_states" in tables_after
        indexes_after = {ix["name"] for ix in inspector_after.get_indexes("planning_job_states")}
        assert "ix_planning_job_states_owner_id" in indexes_after
        assert "ix_planning_job_states_owner_job" in indexes_after
    finally:
        # Guarantee migration remains at head
        subprocess.run(["alembic", "upgrade", "head"], check=False)


# =============================================================================
# 2. Basic CRUD, Creation Defaults, and Keyset Pagination
# =============================================================================

def test_create_and_get_defaults(db_session):
    """Test creating planning job state assigns safe defaults and get retrieves it."""
    user = create_user(db_session)
    job = create_job(db_session, user.id, role="planner")
    repo = PlanningJobStateRepository(db_session, user.id)

    snapshot = repo.create(
        job_id=job.id,
        topic="Introduction to Neural Network Foundations",
    )

    assert snapshot.owner_id == user.id
    assert snapshot.job_id == job.id
    assert snapshot.topic == "Introduction to Neural Network Foundations"
    assert snapshot.status == "queued"
    assert snapshot.current_stage == "target_resolution"
    assert snapshot.version == 1
    assert snapshot.schema_version == SCHEMA_VERSION
    assert snapshot.progress == {}
    assert snapshot.checkpoint_data is None
    assert snapshot.serialized_state is None
    assert snapshot.planning_metadata is None
    assert snapshot.stop_reason is None
    assert snapshot.error_code is None
    assert snapshot.error_message is None
    assert isinstance(snapshot.created_at, datetime)
    assert isinstance(snapshot.updated_at, datetime)

    # Retrieval through get
    retrieved = repo.get(job.id)
    assert retrieved.id == snapshot.id
    assert retrieved.topic == snapshot.topic
    assert retrieved.status == "queued"
    assert retrieved.version == 1

    # Retrieval through get_by_id
    by_id = repo.get_by_id(snapshot.id)
    assert by_id.id == snapshot.id
    assert by_id.job_id == job.id


def test_one_to_one_constraint_duplicate_job_id(db_session):
    """Verify one-to-one constraint: duplicate planning state for same job raises conflict."""
    user = create_user(db_session)
    job = create_job(db_session, user.id, role="planner")
    repo = PlanningJobStateRepository(db_session, user.id)

    repo.create(job_id=job.id, topic="Initial Planning State")

    # Duplicate create for the same job raises ConflictError
    with pytest.raises(PlanningJobStateConflictError):
        repo.create(job_id=job.id, topic="Second Planning State")

    # Direct database insertion also fails unique constraint
    direct_dup = PlanningJobState(
        id=uuid.uuid4(),
        owner_id=user.id,
        job_id=job.id,
        topic="Direct Duplicate",
    )
    db_session.add(direct_dup)
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()


def test_create_with_full_safe_payload(db_session):
    """Test creating planning state with comprehensive safe progress and checkpoint."""
    user = create_user(db_session)
    job = create_job(db_session, user.id, role="planner")
    repo = PlanningJobStateRepository(db_session, user.id)

    target_id = uuid.uuid4()
    progress_data = {
        "iterations": 3,
        "node_count": 12,
        "edge_count": 15,
        "frontier_count": 4,
        "boundary_count": 2,
        "percent_complete": 35,
    }
    checkpoint_data = {
        "checkpoint_id": str(uuid.uuid4()),
        "stage": "frontier_expansion",
        "step": 3,
    }
    metadata = {
        "pause_reason": "diagnostic_probe",
        "active_probe_id": "probe_01",
    }

    serialized = json.dumps({
        "schema_version": 1,
        "owner_id": str(user.id),
        "job_id": str(job.id),
        "topic": "Graph Algorithms",
        "status": "running",
        "current_stage": "frontier_expansion",
    })

    snapshot = repo.create(
        job_id=job.id,
        topic="Graph Algorithms",
        status="running",
        current_stage="frontier_expansion",
        target_concept_id=target_id,
        target_concept_key="graph_algo_basics",
        target_concept_title="Graph Algorithm Basics",
        progress=progress_data,
        checkpoint_data=checkpoint_data,
        serialized_state=serialized,
        planning_metadata=metadata,
    )

    assert snapshot.status == "running"
    assert snapshot.current_stage == "frontier_expansion"
    assert snapshot.target_concept_id == target_id
    assert snapshot.target_concept_key == "graph_algo_basics"
    assert snapshot.target_concept_title == "Graph Algorithm Basics"
    assert snapshot.progress == progress_data
    assert snapshot.checkpoint_data == checkpoint_data
    assert snapshot.planning_metadata == metadata
    assert snapshot.checkpoint == checkpoint_data
    assert snapshot.metadata == metadata


def test_update_and_update_checkpoint(db_session):
    """Test updating planning state and checkpoint advances version."""
    user = create_user(db_session)
    job = create_job(db_session, user.id, role="planner")
    repo = PlanningJobStateRepository(db_session, user.id)

    created = repo.create(job_id=job.id, topic="Calculus Derivatives")
    assert created.version == 1

    # Update state fields
    updated = repo.update(
        job_id=job.id,
        status="running",
        current_stage="frontier_expansion",
        progress={"iterations": 1, "percent_complete": 10},
        expected_version=1,
    )
    assert updated.version == 2
    assert updated.status == "running"
    assert updated.current_stage == "frontier_expansion"
    assert updated.progress == {"iterations": 1, "percent_complete": 10}

    # Update checkpoint
    checkpoint_payload = {"step": 2, "frontier_nodes": ["node_1", "node_2"]}
    cp_updated = repo.update_checkpoint(
        job_id=job.id,
        checkpoint=checkpoint_payload,
        status="paused",
        stop_reason="target_resolved",
        expected_version=2,
    )
    assert cp_updated.version == 3
    assert cp_updated.status == "paused"
    assert cp_updated.stop_reason == "target_resolved"
    assert cp_updated.checkpoint_data == checkpoint_payload


def test_upsert(db_session):
    """Test upsert creates when missing and updates when existing."""
    user = create_user(db_session)
    job = create_job(db_session, user.id, role="planner")
    repo = PlanningJobStateRepository(db_session, user.id)

    # First upsert creates record
    snap1 = repo.upsert(
        job_id=job.id,
        topic="Linear Algebra",
        status="queued",
    )
    assert snap1.version == 1
    assert snap1.topic == "Linear Algebra"
    assert snap1.status == "queued"

    # Second upsert updates existing record
    snap2 = repo.upsert(
        job_id=job.id,
        topic="Linear Algebra - Matrices",
        status="running",
        current_stage="frontier_expansion",
        expected_version=1,
    )
    assert snap2.version == 2
    assert snap2.topic == "Linear Algebra - Matrices"
    assert snap2.status == "running"
    assert snap2.current_stage == "frontier_expansion"


def test_list_with_keyset_pagination(db_session):
    """Test listing owned jobs with deterministic keyset pagination."""
    user = create_user(db_session)
    repo = PlanningJobStateRepository(db_session, user.id)

    snapshots = []
    for i in range(5):
        job = create_job(db_session, user.id, role="planner")
        snap = repo.create(
            job_id=job.id,
            topic=f"Topic {i:02d}",
            status="running" if i % 2 == 0 else "paused",
            current_stage="frontier_expansion" if i < 3 else "pruning",
        )
        snapshots.append(snap)

    # Ascending ID order
    snapshots.sort(key=lambda s: s.id)

    # Page 1: limit 2
    page1 = repo.list(limit=2)
    assert len(page1) == 2
    assert page1[0].id == snapshots[0].id
    assert page1[1].id == snapshots[1].id

    # Page 2: after_id
    page2 = repo.list(limit=2, after_id=page1[-1].id)
    assert len(page2) == 2
    assert page2[0].id == snapshots[2].id
    assert page2[1].id == snapshots[3].id

    # Page 3: last item
    page3 = repo.list(limit=2, after_id=page2[-1].id)
    assert len(page3) == 1
    assert page3[0].id == snapshots[4].id

    # Filter by status
    running_jobs = repo.list(status="running")
    assert len(running_jobs) == 3
    assert all(j.status == "running" for j in running_jobs)

    # Filter by current_stage
    pruning_jobs = repo.list(current_stage="pruning")
    assert len(pruning_jobs) == 2
    assert all(j.current_stage == "pruning" for j in pruning_jobs)


def test_delete(db_session):
    """Test deleting planning state record."""
    user = create_user(db_session)
    job = create_job(db_session, user.id, role="planner")
    repo = PlanningJobStateRepository(db_session, user.id)

    repo.create(job_id=job.id, topic="To Delete")
    assert repo.get(job.id) is not None

    deleted = repo.delete(job.id)
    assert deleted is True

    with pytest.raises(PlanningJobStateNotFoundError):
        repo.get(job.id)

    # Deleting again raises NotFound
    with pytest.raises(PlanningJobStateNotFoundError):
        repo.delete(job.id)


# =============================================================================
# 3. Restart-Safe Reads (New Session / Server Restart Simulation)
# =============================================================================

def test_restart_safe_reads(engine):
    """Verify that persisted state is accurately read by a new session after commit."""
    SessionLocal = sessionmaker(bind=engine)
    session1 = SessionLocal()

    user = create_user(session1)
    user_id = user.id
    job = create_job(session1, user_id, role="planner")
    job_id = job.id
    repo1 = PlanningJobStateRepository(session1, user_id)

    target_concept_id = uuid.uuid4()
    progress_val = {"iterations": 5, "node_count": 20, "percent_complete": 50}
    checkpoint_val = {"checkpoint_id": str(uuid.uuid4()), "stage": "pruning"}
    metadata_val = {"diagnostic": "ready"}
    serialized = json.dumps({
        "schema_version": 1,
        "owner_id": str(user_id),
        "job_id": str(job_id),
        "topic": "Restart Resilience Test",
        "status": "paused",
        "current_stage": "pruning",
    })

    repo1.create(
        job_id=job_id,
        topic="Restart Resilience Test",
        status="paused",
        current_stage="pruning",
        target_concept_id=target_concept_id,
        target_concept_key="resilience_key",
        target_concept_title="Resilience Concept",
        progress=progress_val,
        checkpoint_data=checkpoint_val,
        serialized_state=serialized,
        planning_metadata=metadata_val,
        stop_reason="target_resolved",
    )
    session1.commit()
    session1.close()

    # Simulate restart by reading in a brand new session
    session2 = SessionLocal()
    try:
        repo2 = PlanningJobStateRepository(session2, user_id)
        snap = repo2.get(job_id)

        assert snap.owner_id == user_id
        assert snap.job_id == job_id
        assert snap.topic == "Restart Resilience Test"
        assert snap.status == "paused"
        assert snap.current_stage == "pruning"
        assert snap.target_concept_id == target_concept_id
        assert snap.target_concept_key == "resilience_key"
        assert snap.target_concept_title == "Resilience Concept"
        assert snap.progress == progress_val
        assert snap.checkpoint_data == checkpoint_val
        assert snap.planning_metadata == metadata_val
        assert snap.stop_reason == "target_resolved"
        assert snap.version == 1
        assert snap.schema_version == 1
    finally:
        session2.close()


# =============================================================================
# 4. Complete Owner Isolation
# =============================================================================

def test_complete_owner_isolation(db_session):
    """Verify that foreign records are completely invisible across owners."""
    user_a = create_user(db_session)
    user_b = create_user(db_session)

    job_a = create_job(db_session, user_a.id, role="planner")
    repo_a = PlanningJobStateRepository(db_session, user_a.id)
    repo_b = PlanningJobStateRepository(db_session, user_b.id)

    snap_a = repo_a.create(job_id=job_a.id, topic="User A Planning Topic")

    # User B cannot get User A's planning state
    with pytest.raises(PlanningJobStateNotFoundError):
        repo_b.get(job_a.id)

    # User B cannot get by id
    with pytest.raises(PlanningJobStateNotFoundError):
        repo_b.get_by_id(snap_a.id)

    # User B cannot update User A's planning state
    with pytest.raises(PlanningJobStateNotFoundError):
        repo_b.update(job_a.id, status="running")

    # User B cannot update checkpoint on User A's planning state
    with pytest.raises(PlanningJobStateNotFoundError):
        repo_b.update_checkpoint(job_a.id, checkpoint={"step": 2})

    # User B cannot delete User A's planning state
    with pytest.raises(PlanningJobStateNotFoundError):
        repo_b.delete(job_a.id)

    # User B cannot attach planning state to User A's job
    with pytest.raises(PlanningJobStateNotFoundError):
        repo_b.create(job_id=job_a.id, topic="Malicious Hijack")

    # User B's list is completely empty
    b_list = repo_b.list()
    assert len(b_list) == 0


# =============================================================================
# 5. Planner-Job Role Enforcement
# =============================================================================

def test_planner_role_enforcement(db_session):
    """Verify only jobs with role 'planner' can have planning state attached."""
    user = create_user(db_session)
    repo = PlanningJobStateRepository(db_session, user.id)

    for invalid_role in ("prober", "teacher", "assessor"):
        job = create_job(db_session, user.id, role=invalid_role)
        with pytest.raises(PlanningJobStateValidationError) as exc_info:
            repo.create(job_id=job.id, topic=f"Invalid {invalid_role} job")
        assert exc_info.value.args[0] == ERROR_INVALID_PLANNING_DATA


# =============================================================================
# 6. Optimistic Stale-Version Conflict Detection
# =============================================================================

def test_optimistic_stale_version_conflict(db_session):
    """Verify optimistic version conflict prevents stale overwrites."""
    user = create_user(db_session)
    job = create_job(db_session, user.id, role="planner")
    repo = PlanningJobStateRepository(db_session, user.id)

    snap = repo.create(job_id=job.id, topic="Concurrency Test")
    assert snap.version == 1

    # First update with expected_version=1 succeeds
    up1 = repo.update(job.id, status="running", expected_version=1)
    assert up1.version == 2

    # Concurrent stale update with expected_version=1 fails
    with pytest.raises(PlanningJobStateConflictError) as exc_info:
        repo.update(job.id, status="paused", expected_version=1)
    assert exc_info.value.args[0] == ERROR_STALE_WRITE_CONFLICT

    # Update with wildly wrong version fails
    with pytest.raises(PlanningJobStateConflictError):
        repo.update(job.id, status="paused", expected_version=99)

    # State in database remains at version 2 with status running
    current = repo.get(job.id)
    assert current.version == 2
    assert current.status == "running"


# =============================================================================
# 7. Bounds and Security Protection
# =============================================================================

def test_security_rejection_forbidden_exact_keys(db_session):
    """Verify metadata and checkpoint dictionaries reject forbidden exact keys."""
    user = create_user(db_session)
    job = create_job(db_session, user.id, role="planner")
    repo = PlanningJobStateRepository(db_session, user.id)

    forbidden_keys = (
        "prompt",
        "system_prompt",
        "user_prompt",
        "token",
        "bearer",
        "password",
        "secret",
        "credentials",
        "storage_key",
        "learner_blob",
        "learner_evidence",
        "raw_source_text",
    )

    for bad_key in forbidden_keys:
        with pytest.raises(PlanningJobStateSecurityError):
            repo.create(
                job_id=job.id,
                topic="Test Security",
                planning_metadata={bad_key: "forbidden_value"},
            )

        with pytest.raises(PlanningJobStateSecurityError):
            repo.create(
                job_id=job.id,
                topic="Test Security",
                checkpoint_data={bad_key: "forbidden_value"},
            )


def test_security_rejection_bearer_jwt_traceback(db_session):
    """Verify values containing bearer tokens, JWTs, or stack traces are rejected."""
    user = create_user(db_session)
    job = create_job(db_session, user.id, role="planner")
    repo = PlanningJobStateRepository(db_session, user.id)

    hostile_values = [
        "Bearer secret_token_12345",
        "bearer ghp_fakegithubtoken1234567890",
        "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.test",
        "Traceback (most recent call last):\n  File 'test.py', line 1, in <module>",
        "password: super_secret_pass",
    ]

    for hostile in hostile_values:
        with pytest.raises(PlanningJobStateSecurityError):
            repo.create(
                job_id=job.id,
                topic="Hostile Value Test",
                planning_metadata={"note": hostile},
            )

        with pytest.raises(PlanningJobStateSecurityError):
            repo.create(
                job_id=job.id,
                topic="Hostile Value Test",
                checkpoint_data={"note": hostile},
            )


def test_bounds_rejection(db_session):
    """Verify length bounds on topic, title, metadata size, and limit."""
    user = create_user(db_session)
    job = create_job(db_session, user.id, role="planner")
    repo = PlanningJobStateRepository(db_session, user.id)

    # Empty topic rejected
    with pytest.raises(PlanningJobStateValidationError):
        repo.create(job_id=job.id, topic="")

    # Oversized topic (> 512 chars) rejected
    with pytest.raises(PlanningJobStateValidationError):
        repo.create(job_id=job.id, topic="a" * (MAX_TOPIC_CHARS + 1))

    # Oversized title (> 256 chars) rejected
    with pytest.raises(PlanningJobStateValidationError):
        repo.create(
            job_id=job.id,
            topic="Valid Topic",
            target_concept_title="b" * (MAX_TITLE_CHARS + 1),
        )

    # Oversized metadata (> 65536 bytes) rejected
    huge_metadata = {"huge": "x" * 66000}
    with pytest.raises(PlanningJobStateValidationError):
        repo.create(
            job_id=job.id,
            topic="Valid Topic",
            planning_metadata=huge_metadata,
        )

    # Invalid list limit
    with pytest.raises(PlanningJobStateValidationError):
        repo.list(limit=0)

    with pytest.raises(PlanningJobStateValidationError):
        repo.list(limit=501)

    with pytest.raises(PlanningJobStateValidationError):
        repo.list(limit=True)  # type: ignore[arg-type]


def test_invalid_status_and_stage_rejected(db_session):
    """Verify non-closed status and stage values are strictly rejected."""
    user = create_user(db_session)
    job = create_job(db_session, user.id, role="planner")
    repo = PlanningJobStateRepository(db_session, user.id)

    with pytest.raises(PlanningJobStateValidationError):
        repo.create(job_id=job.id, topic="Valid Topic", status="unknown_status")

    with pytest.raises(PlanningJobStateValidationError):
        repo.create(
            job_id=job.id,
            topic="Valid Topic",
            current_stage="unknown_stage",
        )


def test_strict_uuid_validation(db_session):
    """Verify non-canonical UUIDs, booleans, and floats are rejected."""
    user = create_user(db_session)
    repo = PlanningJobStateRepository(db_session, user.id)

    for invalid_jid in (True, False, 123, 4.56, "not-a-uuid", "12345678-1234-1234-1234-12345678901"):
        with pytest.raises(PlanningJobStateValidationError):
            repo.create(job_id=invalid_jid, topic="Test")  # type: ignore[arg-type]


# =============================================================================
# 8. Snapshot Immutability and Error Redaction
# =============================================================================

def test_snapshot_immutability(db_session):
    """Verify snapshots are frozen and nested mutation does not leak."""
    user = create_user(db_session)
    job = create_job(db_session, user.id, role="planner")
    repo = PlanningJobStateRepository(db_session, user.id)

    snap = repo.create(
        job_id=job.id,
        topic="Immutability Test",
        progress={"iterations": 1},
    )

    with pytest.raises((FrozenInstanceError, AttributeError)):
        snap.status = "completed"  # type: ignore[misc]

    # Mutating returned dictionary does not mutate database or repo
    snap.progress["iterations"] = 999
    refetched = repo.get(job.id)
    assert refetched.progress["iterations"] == 1


def test_fixed_redacted_errors():
    """Verify exception classes return constant sanitized messages."""
    canary = "CANARY_SECRET_12345"

    err_not_found = PlanningJobStateNotFoundError(canary)
    assert str(err_not_found) == ERROR_PLANNING_STATE_NOT_FOUND
    assert canary not in repr(err_not_found)

    err_val = PlanningJobStateValidationError(canary)
    assert str(err_val) == ERROR_INVALID_PLANNING_DATA
    assert canary not in repr(err_val)

    err_conflict = PlanningJobStateConflictError(canary)
    assert str(err_conflict) == ERROR_STALE_WRITE_CONFLICT
    assert canary not in repr(err_conflict)

    err_sec = PlanningJobStateSecurityError(canary)
    assert str(err_sec) == ERROR_SECURITY_VIOLATION
    assert canary not in repr(err_sec)


# =============================================================================
# 9. Rollback and Caller Transaction Ownership
# =============================================================================

def test_caller_owns_transaction_lifecycle_and_rollback(db_session):
    """Verify repo flushes only, and caller session rollback clears uncommitted state."""
    user = create_user(db_session)
    job = create_job(db_session, user.id, role="planner")
    repo = PlanningJobStateRepository(db_session, user.id)

    repo.create(job_id=job.id, topic="Uncommitted Work")
    # Verify flushed
    flushed = repo.get(job.id)
    assert flushed.topic == "Uncommitted Work"

    # Roll back caller session
    db_session.rollback()

    # Record must be gone after rollback
    with pytest.raises(PlanningJobStateNotFoundError):
        repo.get(job.id)


# =============================================================================
# 10. Queued Jobs Remain Valid with AgentJob.result_metadata NULL
# =============================================================================

def test_queued_job_result_metadata_remains_null(db_session):
    """Verify planning state persistence keeps AgentJob.result_metadata NULL."""
    user = create_user(db_session)
    job = create_job(db_session, user.id, role="planner")
    repo = PlanningJobStateRepository(db_session, user.id)

    # Initial AgentJob has result_metadata NULL
    assert job.result_metadata is None

    # Create planning state with rich progress and checkpoints
    snapshot = repo.create(
        job_id=job.id,
        topic="Queued Planning Workflow",
        status="queued",
        current_stage="target_resolution",
        progress={"iterations": 0, "percent_complete": 0},
    )

    db_session.flush()

    # Refetch AgentJob directly from DB
    stmt = select(AgentJob).where(AgentJob.id == job.id)
    refetched_job = db_session.scalars(stmt).one()

    # Crucial assertion: AgentJob.result_metadata is STILL NULL
    assert refetched_job.result_metadata is None
    assert refetched_job.status == "queued"
    assert snapshot.status == "queued"


# =============================================================================
# 11. Foreign Key Cascades
# =============================================================================

def test_cascade_delete_on_agent_job(db_session):
    """Verify deleting the AgentJob cascades to delete its PlanningJobState."""
    user = create_user(db_session)
    job = create_job(db_session, user.id, role="planner")
    repo = PlanningJobStateRepository(db_session, user.id)

    repo.create(job_id=job.id, topic="Cascade Test")
    assert repo.get(job.id) is not None

    db_session.delete(job)
    db_session.flush()

    with pytest.raises(PlanningJobStateNotFoundError):
        repo.get(job.id)


def test_cascade_delete_on_user(db_session):
    """Verify deleting the User cascades to delete its PlanningJobState."""
    user = create_user(db_session)
    job = create_job(db_session, user.id, role="planner")
    repo = PlanningJobStateRepository(db_session, user.id)

    repo.create(job_id=job.id, topic="User Cascade Test")
    assert repo.get(job.id) is not None

    db_session.delete(user)
    db_session.flush()

    # Re-instantiating repo with user.id will fail to find anything
    stmt = select(PlanningJobState).where(PlanningJobState.job_id == job.id)
    assert db_session.scalars(stmt).first() is None
